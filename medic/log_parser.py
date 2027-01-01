"""Turn a raw CI log into a small, structured Failure.

This part is plain code (regex), not an LLM. It is cheap, repeatable and easy to test.
"""

import re
from dataclasses import dataclass, field

# GitHub Actions puts a timestamp in front of every log line.
_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T[\d:.]+Z ?")
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

_MISSING_MODULE = re.compile(r"ModuleNotFoundError: No module named '([\w.]+)'")
_BAD_PIN = re.compile(r"No matching distribution found for (\S+)")
_FAILED_TEST = re.compile(r"^FAILED (\S+)", re.MULTILINE)
_SOURCE_PATH = re.compile(r'([\w./-]+\.(?:py|java))(?::\d+|:\[\d+,\d+\]|", line \d+)')
_MAVEN_COMPILATION_ERROR = re.compile(
    r"^\[ERROR\]\s+(.+?\.java):\[(\d+),(\d+)\]\s+(.+)$", re.MULTILINE
)
_MAVEN_TEST_FAILURE = re.compile(
    r"^\[ERROR\]\s+((?:[\w$]+\.)*[\w$]+(?:Test|Tests|TestCase|IT|ITCase))\.([\w$]+)(?::\d+)?(?:\s|$)",
    re.MULTILINE,
)
_MAVEN_LEGACY_TEST_FAILURE = re.compile(
    r"^\s*Failed tests:\s*([\w$]+)\(([\w$ .]+)\)\s*:",
    re.MULTILINE,
)

# Failures that are not caused by the code: the network or a service had a bad moment.
# The right response is to run the job again, not to change files.
_TRANSIENT = re.compile(
    r"Connection reset by peer|Read timed out|ReadTimeoutError|Temporary failure in name resolution"
    r"|Could not resolve host|429 Too Many Requests|503 Service Unavailable|502 Bad Gateway"
    r"|TLS handshake timeout|The runner has received a shutdown signal",
    re.IGNORECASE,
)

MISSING_MODULE = "missing_module"
BAD_PIN = "bad_pin"
TEST_FAILURE = "test_failure"
COMPILATION_FAILURE = "compilation_failure"
TRANSIENT = "transient"
UNKNOWN = "unknown"


@dataclass
class Failure:
    kind: str
    detail: str  # module name, bad requirement, or failed test id
    excerpt: str  # the part of the log around the error
    files: list[str] = field(default_factory=list)  # source files named in the log


def clean(log_text: str) -> str:
    """Remove timestamps and colour codes so the patterns below can match."""
    lines = []
    for line in log_text.splitlines():
        line = _ANSI.sub("", line.lstrip("﻿"))
        lines.append(_TIMESTAMP.sub("", line))
    return "\n".join(lines)


def _excerpt(text: str, position: int, before: int = 25, after: int = 15) -> str:
    lines = text.splitlines()
    line_no = text.count("\n", 0, position)
    start = max(0, line_no - before)
    return "\n".join(lines[start : line_no + after + 1])


def _files_in(text: str) -> list[str]:
    seen: list[str] = []
    for match in _SOURCE_PATH.finditer(text):
        path = match.group(1)
        if "site-packages" in path or path in seen:
            continue
        seen.append(path)
    return seen


def extract_failure(log_text: str) -> Failure:
    """Find the first known error in the log.

    Order matters: errors with a known code fix come first, network trouble comes last,
    because a log can contain a harmless retry warning and a real error at the same time."""
    text = clean(log_text)

    match = _BAD_PIN.search(text)
    if match:
        return Failure(BAD_PIN, match.group(1), _excerpt(text, match.start()))

    match = _MISSING_MODULE.search(text)
    if match:
        module = match.group(1).split(".")[0]
        return Failure(MISSING_MODULE, module, _excerpt(text, match.start()))

    match = _MAVEN_COMPILATION_ERROR.search(text)
    if match:
        path, line, column, message = match.groups()
        excerpt = _excerpt(text, match.start())
        detail = f"{path}:{line}:{column} {message}"
        return Failure(COMPILATION_FAILURE, detail, excerpt, _files_in(excerpt))

    match = _FAILED_TEST.search(text)
    if match:
        # For a test failure the useful part is the traceback, which pytest prints
        # above the "FAILED ..." summary line.
        excerpt = _excerpt(text, match.start(), before=60, after=5)
        return Failure(TEST_FAILURE, match.group(1), excerpt, _files_in(excerpt))

    match = _MAVEN_TEST_FAILURE.search(text)
    if match:
        # Newer Surefire output includes the class and method in the error summary.
        excerpt = _excerpt(text, match.start(), before=60, after=20)
        detail = f"{match.group(1)}.{match.group(2)}"
        return Failure(TEST_FAILURE, detail, excerpt, _files_in(excerpt))

    match = _MAVEN_LEGACY_TEST_FAILURE.search(text)
    if match:
        # Older Surefire output summarizes tests as method(fully.qualified.Class).
        # It has no stack frame, so derive the conventional Maven test source path.
        method, test_class = match.groups()
        excerpt = _excerpt(text, match.start(), before=60, after=20)
        test_path = f"src/test/java/{test_class.replace('.', '/')}.java"
        detail = f"{test_class}.{method}"
        return Failure(TEST_FAILURE, detail, excerpt, [*_files_in(excerpt), test_path])

    match = _TRANSIENT.search(text)
    if match:
        return Failure(TRANSIENT, match.group(0), _excerpt(text, match.start(), before=10, after=5))

    error_at = text.find("##[error]")
    position = error_at if error_at != -1 else max(0, len(text) - 1)
    return Failure(UNKNOWN, "", _excerpt(text, position, before=40, after=5))
