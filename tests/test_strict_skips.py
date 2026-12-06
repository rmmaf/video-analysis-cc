"""VA_STRICT_SKIPS=1 (tests/strict_skips.py): in the CI, a test that skips for a reason that is not declared
fails the run. Without it, a runner without ffmpeg or x264 would skip the synthetic videos and pass."""
import os
import subprocess
import sys
import textwrap

import pytest

import strict_skips as S
import synth
from conftest import TESTS_DIR


@pytest.mark.parametrize("reason, platform, category", [
    ("real test: use --run-real or VA_RUN_REAL=1", "win32", "on request"),
    ("slow test: use --run-slow or VA_RUN_SLOW=1", "linux", "on request"),
    ("tests/fixtures.local.json not found: copy tests/fixtures.json to it and list your own recordings", "linux",
     "real recordings absent"),
    ("fixture delivery_goal: not listed in tests/fixtures.local.json", "win32", "real recordings absent"),
    ("fixture dashboard_demo not found", "linux", "real recordings absent"),
    ("delivery_deadline not found", "darwin", "real recordings absent"),
    ("needs PowerShell on Windows", "linux", "another system"),
    ("needs PowerShell on Windows", "win32", None),                    # Windows has PowerShell: it must run there
    ("the deadlock is in Windows' C runtime", "linux", "another system"),
    ("the deadlock is in Windows' C runtime", "win32", None),
    ("on Windows a backslash is a path separator: no name can have one", "win32", "another system"),
    ("on Windows a backslash is a path separator: no name can have one", "linux", None),
    ("the hidden attribute of a folder is Windows'", "linux", "another system"),
    ("the hidden attribute of a folder is Windows'", "win32", None),
    ("Windows has no SIGTERM a program can catch: TerminateProcess runs no handler", "win32", "another system"),
    ("Windows has no SIGTERM a program can catch: TerminateProcess runs no handler", "linux", None),
    ("Windows has no permission bits on folders: one without the read permission is listed all the same",
     "win32", "another system"),
    ("run as root, which reads every folder whatever its permission bits", "linux", "privileges"),
    ("run as root, which reads every folder whatever its permission bits", "win32", None),
    ("this file system does not tell Lesson.mp4 from lesson.mp4 (Windows, macOS): one file, one video", "darwin",
     "another system"),
    ("this file system does not tell Lesson.mp4 from lesson.mp4 (Windows, macOS): one file, one video", "linux", None),
    ("this file system has no hard links", "linux", None),
    ("on Windows no file name can have a control character below U+0020: the line and paragraph separators are "
     "tried", "win32", "another system"),
    # what the CI has, so a skip for it means tests that did not run
    ("needs ffmpeg and ffprobe on PATH", "linux", None),
    ("needs ffmpeg", "win32", None),
    (synth.X264_MISSING, "linux", None),
    ("node not on PATH", "linux", None),
    ("tests/synth.py needs numpy and Pillow", "win32", None),
    ("whisperx is installed in this interpreter", "linux", None),
    ("real test: use --run-real or VA_RUN_REAL=1 and something else", "linux", None),   # the whole reason
])
def test_declared_reasons(reason, platform, category):
    assert S.declared(reason, platform) == category


def test_every_declared_line_has_a_category_and_a_valid_pattern():
    import re
    for category, pattern, systems in S.DECLARED_SKIPS:
        assert category in ("on request", "real recordings absent", "another system", "privileges")
        re.compile(pattern)
        assert systems is None or systems <= {"win32", "darwin", "linux"}


def test_this_run_has_the_plugin_only_when_asked(request):
    assert request.config.pluginmanager.has_plugin("va-strict-skips") == S.enabled()


TESTS = '''
import pytest

def test_passes():
    pass

@pytest.mark.skip(reason="real test: use --run-real or VA_RUN_REAL=1")
def test_declared():
    pass

@pytest.mark.xfail(reason="an expected failure is not a skip")
def test_expected_failure():
    assert False

@pytest.mark.skipif(UNDECLARED, reason="needs ffmpeg and ffprobe on PATH")
def test_undeclared():
    pass
'''


def run_pytest(folder, *, strict: bool, undeclared: bool) -> tuple[int, str]:
    """A real pytest run in ``folder``, with a conftest that loads the plugin as tests/conftest.py does."""
    (folder / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (folder / "conftest.py").write_text(textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {str(TESTS_DIR)!r})
        import strict_skips

        def pytest_configure(config):
            if strict_skips.enabled():
                config.pluginmanager.register(strict_skips.StrictSkips(), "va-strict-skips")
        """), encoding="utf-8")
    (folder / "test_sample.py").write_text(TESTS.replace("UNDECLARED", str(undeclared)), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != S.STRICT_ENV}
    if strict:
        env[S.STRICT_ENV] = "1"
    proc = subprocess.run([sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rs",
                           str(folder)], cwd=folder, env=env, capture_output=True, text=True, timeout=120)
    return proc.returncode, proc.stdout


def test_an_undeclared_skip_fails_a_strict_run(tmp_path):
    code, out = run_pytest(tmp_path, strict=True, undeclared=True)
    assert code == 1, out
    assert "skips that VA_STRICT_SKIPS=1 does not allow" in out
    assert "test_sample.py::test_undeclared: needs ffmpeg and ffprobe on PATH" in out
    assert "test_declared" not in out.split("does not allow", 1)[1]
    assert "1 test(s) skipped for a reason that tests/strict_skips.py does not declare" in out


def test_declared_skips_pass_a_strict_run(tmp_path):
    code, out = run_pytest(tmp_path, strict=True, undeclared=False)
    assert code == 0 and "does not allow" not in out, out


def test_without_the_variable_a_skip_is_only_a_skip(tmp_path):
    code, out = run_pytest(tmp_path, strict=False, undeclared=True)
    assert code == 0 and "does not allow" not in out and "2 skipped" in out, out


def test_a_failing_run_keeps_its_own_exit_code(tmp_path):
    """The plugin adds a failure; it never turns a failing run into another code."""
    (tmp_path / "test_fails.py").write_text("def test_fails():\n    assert False\n", encoding="utf-8")
    code, out = run_pytest(tmp_path, strict=True, undeclared=True)
    assert code == 1 and "1 failed" in out and "test_undeclared: needs ffmpeg" in out, out
