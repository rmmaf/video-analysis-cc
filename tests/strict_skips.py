"""Strict skips: with VA_STRICT_SKIPS=1 (the CI sets it), a run in which a test skipped for a reason that
is not declared below fails, and the offenders are listed at the end.

A skip hides a test that did not run. Some are expected: the tests of the real recordings and the slow
ones, which run only on request, and the tests of another system. Any other skip in the CI means that the
runner lacks something the suite needs (ffmpeg, ffprobe, the libx264 encoder, Node.js, numpy or Pillow)
and that tests which should have run did not: the run must not pass for green.

``DECLARED_SKIPS``: (category, pattern of the reason, the ``sys.platform`` values where it may happen:
"win32", "darwin", "linux"; or None for every system). A new skip needs a line here, with its category; the
pattern matches the whole reason.
"""
from __future__ import annotations

import os
import re
import sys

STRICT_ENV = "VA_STRICT_SKIPS"

_WINDOWS = frozenset({"win32"})
_UNIX = frozenset({"darwin", "linux"})

DECLARED_SKIPS: list[tuple[str, str, frozenset[str] | None]] = [
    # run only on request (conftest.py: --run-real, --run-slow)
    ("on request", r"(real|slow) test: use --run-(real|slow) or VA_RUN_(REAL|SLOW)=1", None),
    # with --run-real: the recordings of this machine, which never go into git
    ("real recordings absent", r"tests/fixtures\.local\.json not found: .*", None),
    ("real recordings absent", r"fixture \w+(: .*| not found)", None),
    ("real recordings absent", r"delivery_deadline not found", None),
    ("real recordings absent", r"no \.vtt in tests/local .*", None),
    # tests of another system
    ("another system", r"needs PowerShell on Windows", _UNIX),
    ("another system", r"the deadlock is in Windows' C runtime", _UNIX),
    ("another system", r"on Windows a backslash is a path separator.*", _WINDOWS),
    ("another system", r"Windows asks for a privilege to create symbolic links.*", _WINDOWS),
    ("another system", r"the hidden attribute of a folder is Windows'", _UNIX),
    ("another system", r"Windows has no SIGTERM a program can catch.*", _WINDOWS),
    ("another system", r"Windows has no permission bits on folders: .*", _WINDOWS),
    ("another system", r"on Windows no file name can have a control character below U\+0020: .*", _WINDOWS),
    ("another system",
     r"this file system does not tell Lesson\.mp4 from lesson\.mp4 \(Windows, macOS\): one file, one video",
     frozenset({"win32", "darwin"})),
    # the suite run as root (never in the CI): the permission bits do not stop it
    ("privileges", r"run as root, which reads every folder whatever its permission bits", _UNIX),
]


def declared(reason: str, platform: str = sys.platform) -> str | None:
    """The category of a skip with this ``reason`` on the system ``platform`` (a ``sys.platform`` value), or None
    when it is not declared."""
    for category, pattern, systems in DECLARED_SKIPS:
        if (systems is None or platform in systems) and re.fullmatch(pattern, reason, re.DOTALL):
            return category
    return None


def skip_reason(report) -> str | None:
    """The reason of a skipped test report (pytest writes it as "Skipped: <reason>"), or None for a report
    that is not a skip (xfail included)."""
    if not report.skipped or hasattr(report, "wasxfail"):
        return None
    longrepr = report.longrepr
    reason = longrepr[2] if isinstance(longrepr, tuple) and len(longrepr) == 3 else str(longrepr)
    return reason[len("Skipped: "):] if reason.startswith("Skipped: ") else reason


def enabled() -> bool:
    return os.environ.get(STRICT_ENV, "").strip() == "1"


class StrictSkips:
    """The plugin: conftest.py registers it when VA_STRICT_SKIPS=1."""

    def __init__(self, platform: str = sys.platform):
        self.platform = platform
        self.offenders: list[tuple[str, str]] = []

    def pytest_runtest_logreport(self, report):
        reason = skip_reason(report)
        if reason is not None and declared(reason, self.platform) is None:
            self.offenders.append((report.nodeid, reason))

    def pytest_sessionfinish(self, session, exitstatus):
        if self.offenders and session.exitstatus == 0:
            session.exitstatus = 1

    def pytest_terminal_summary(self, terminalreporter):
        if not self.offenders:
            return
        terminalreporter.section(f"skips that {STRICT_ENV}=1 does not allow", sep="=", red=True, bold=True)
        for nodeid, reason in self.offenders:
            terminalreporter.line(f"{nodeid}: {reason}")
        terminalreporter.line(f"{len(self.offenders)} test(s) skipped for a reason that tests/strict_skips.py does "
                              "not declare: give this machine what they need, or declare the reason there.")
