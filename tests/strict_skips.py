"""Strict skips: with VA_STRICT_SKIPS=1 (the CI sets it), a run in which a test skipped for a reason that
is not declared below fails, and the offenders are listed at the end.

A skip hides a test that did not run. Some are expected: the tests of the real recordings and the slow
ones, which run only on request, and the tests of another system. Any other skip in the CI means that the
runner lacks something the suite needs (ffmpeg, ffprobe, the libx264 encoder, Node.js, numpy or Pillow)
and that tests which should have run did not: the run must not pass for green.

``DECLARED_SKIPS``: (category, pattern of the reason, the ``os.name`` values where it may happen, or None
for every system). A new skip needs a line here, with its category; the pattern matches the whole reason.
"""
from __future__ import annotations

import os
import re

STRICT_ENV = "VA_STRICT_SKIPS"

DECLARED_SKIPS: list[tuple[str, str, frozenset[str] | None]] = [
    # run only on request (conftest.py: --run-real, --run-slow)
    ("on request", r"(real|slow) test: use --run-(real|slow) or VA_RUN_(REAL|SLOW)=1", None),
    # with --run-real: the recordings of this machine, which never go into git
    ("real recordings absent", r"tests/fixtures\.local\.json not found: .*", None),
    ("real recordings absent", r"fixture \w+(: .*| not found)", None),
    ("real recordings absent", r"prazo_real_entregas not found", None),
    ("real recordings absent", r"no \.vtt in tests/local .*", None),
    # tests of another system
    ("another system", r"needs PowerShell on Windows", frozenset({"posix"})),
    ("another system", r"the deadlock is in Windows' C runtime", frozenset({"posix"})),
    ("another system", r"on Windows a backslash is a path separator.*", frozenset({"nt"})),
    ("another system", r"Windows asks for a privilege to create symbolic links.*", frozenset({"nt"})),
    ("another system", r"the hidden attribute of a folder is Windows'", frozenset({"posix"})),
    ("another system", r"Windows has no SIGTERM a program can catch.*", frozenset({"nt"})),
]


def declared(reason: str, os_name: str = os.name) -> str | None:
    """The category of a skip with this ``reason`` on the system ``os_name``, or None when it is not declared."""
    for category, pattern, systems in DECLARED_SKIPS:
        if (systems is None or os_name in systems) and re.fullmatch(pattern, reason, re.DOTALL):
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

    def __init__(self, os_name: str = os.name):
        self.os_name = os_name
        self.offenders: list[tuple[str, str]] = []

    def pytest_runtest_logreport(self, report):
        reason = skip_reason(report)
        if reason is not None and declared(reason, self.os_name) is None:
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
