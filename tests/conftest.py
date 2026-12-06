"""Shared pytest setup for the video-analysis skill.

- Puts scripts/ on sys.path, so tests import ``va.*`` directly.
- Tests marked ``real`` or ``slow`` are skipped unless --run-real / --run-slow is given
  (or VA_RUN_REAL=1 / VA_RUN_SLOW=1).
- Fixtures: ``real_fixture`` (an entry of tests/fixtures.local.json with its globs resolved;
  skips when the file, the entry or a video is missing), ``va_home`` (isolated workspace via
  VIDEO_ANALYSIS_HOME), ``skill_dir``, ``data_dir``.
- Real recordings never go into git: tests/fixtures.json only shows the format, with made-up
  entries. The list of this machine's videos is tests/fixtures.local.json and the excerpts of
  real subtitles are in tests/local/; .gitignore covers both.
- ``isolate_home(monkeypatch, user)``: the one way to give a test its own user folder (HOME, USERPROFILE
  and the variables that move the skill's folders).
- ``tree_snapshot(root)``: everything under a folder, to assert that a refused command changed nothing.
- With VA_STRICT_SKIPS=1 (the CI sets it), a skip whose reason tests/strict_skips.py does not declare
  fails the run.
- A tests/fixtures.local.json that lists an id outside REAL_FIXTURE_IDS stops the session at collection,
  whatever tests were asked for: an entry under an id no test looks up would make its tests skip in silence.
"""
import sys

sys.dont_write_bytecode = True

import glob  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import shutil  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

TESTS_DIR = Path(__file__).resolve().parent
SKILL_DIR = TESTS_DIR.parent
SCRIPTS_DIR = SKILL_DIR / "scripts"
DATA_DIR = TESTS_DIR / "data"
FIXTURES_JSON = TESTS_DIR / "fixtures.json"               # committed: the format, with made-up entries
FIXTURES_LOCAL_JSON = TESTS_DIR / "fixtures.local.json"   # git-ignored: the real recordings of this machine
LOCAL_DIR = TESTS_DIR / "local"                           # git-ignored: excerpts of real subtitles
# The ids the tests look up in fixtures.local.json. "ids" in fixtures.json says which recording each one stands
# for and gives its acceptance limits; tests/data/baseline/qa_1405.json belongs to the first.
REAL_FIXTURE_IDS = ("qa_review_1405", "delivery_deadline", "delivery_goal", "first_vm_launch", "dashboard_demo",
                    "surveys_tab")

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

_MARKERS = {
    "real": ("--run-real", "VA_RUN_REAL", "needs the real videos/VTTs of tests/fixtures.local.json"),
    "slow": ("--run-slow", "VA_RUN_SLOW", "long performance test"),
}


def pytest_addoption(parser):
    for name, (option, env, what) in _MARKERS.items():
        parser.addoption(option, action="store_true", default=False,
                         help=f"run tests marked {name} ({what}); same as {env}=1")


def pytest_configure(config):
    for name, (option, env, what) in _MARKERS.items():
        config.addinivalue_line("markers", f"{name}: {what} (run with {option} or {env}=1)")
    import strict_skips   # tests/, which pytest puts on sys.path for this file

    if strict_skips.enabled():
        config.pluginmanager.register(strict_skips.StrictSkips(), "va-strict-skips")


def pytest_collection_modifyitems(config, items):
    check_local_fixture_ids()
    for name, (option, env, _what) in _MARKERS.items():
        if config.getoption(option) or os.environ.get(env, "").strip() == "1":
            continue
        skip = pytest.mark.skip(reason=f"{name} test: use {option} or {env}=1")
        for item in items:
            if name in item.keywords:
                item.add_marker(skip)


def pytest_sessionfinish(session, exitstatus):
    """Safety net for runs without -B: no bytecode caches may stay in the skill folder."""
    for cache in SKILL_DIR.rglob("__pycache__"):
        shutil.rmtree(cache, ignore_errors=True)


def resolve_fixture_glob(pattern: str) -> list[Path]:
    """Matches of a fixtures.json path: only the last component may use * or ?, so the
    folder part is escaped ("[" in folder names stays literal)."""
    folder, name = os.path.split(pattern)
    return [Path(p) for p in sorted(glob.glob(os.path.join(glob.escape(folder), name)))]


def isolate_home(monkeypatch, user: Path) -> Path:
    """Make ``user`` the user's folder for the test, on every system, so that nothing the skill resolves by
    default lands in the real home of whoever runs the suite: HOME (macOS and Linux) and USERPROFILE
    (Windows) point to it, and the variables that move the skill's folders (VIDEO_ANALYSIS_HOME,
    VA_CLAUDE_HOME, CLAUDE_CONFIG_DIR) are cleared; the test then sets the ones it wants. Returns ``user``;
    nothing is created."""
    import site  # here, not at the top: only this helper needs it

    # a child Python finds its user site-packages through HOME: keep the real one, where numpy may live
    monkeypatch.setenv("PYTHONUSERBASE", site.getuserbase())
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(user))
    for name in ("VIDEO_ANALYSIS_HOME", "VA_CLAUDE_HOME", "CLAUDE_CONFIG_DIR"):
        monkeypatch.delenv(name, raising=False)
    return user


def tree_snapshot(root: Path) -> dict:
    """Every folder, file and link under ``root``, by its path relative to it: a file with its bytes and the
    time it was last written, a link with its target. Two snapshots are equal only if nothing was created,
    moved, deleted or written in between."""
    out: dict = {}
    for folder, dirs, files in os.walk(root):
        for name in dirs + files:
            path = Path(folder) / name
            rel = path.relative_to(root).as_posix()
            if path.is_symlink():
                out[rel] = ("link", os.readlink(path))
            elif path.is_dir():
                out[rel] = ("folder",)
            else:
                out[rel] = ("file", path.read_bytes(), path.stat().st_mtime_ns)
    return out


def load_local_fixtures(path: Path = FIXTURES_LOCAL_JSON) -> dict:
    """tests/fixtures.local.json: the real videos and subtitles of this machine, in the format
    that tests/fixtures.json shows. Skips the test when the file does not exist."""
    if not path.is_file():
        pytest.skip(f"tests/{path.name} not found: copy tests/{FIXTURES_JSON.name} to it and list your own recordings")
    db = json.loads(path.read_text(encoding="utf-8"))
    if not (isinstance(db, dict) and isinstance(db.get("fixtures"), dict)):
        pytest.fail(f"tests/{path.name}: expected an object with a 'fixtures' object, as in tests/{FIXTURES_JSON.name}")
    return db


def unknown_local_fixture_ids(path: Path = FIXTURES_LOCAL_JSON) -> list[str]:
    """The ids of the ``fixtures`` object of tests/fixtures.local.json that are not in REAL_FIXTURE_IDS, sorted.
    Empty when the file does not exist, or is not the object of tests/fixtures.json's format with a
    ``fixtures`` object (load_local_fixtures fails the real tests on that)."""
    if not path.is_file():
        return []
    try:
        db = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return []
    if not (isinstance(db, dict) and isinstance(db.get("fixtures"), dict)):
        return []
    return sorted(set(db["fixtures"]) - set(REAL_FIXTURE_IDS))


def check_local_fixture_ids(path: Path = FIXTURES_LOCAL_JSON) -> None:
    """Stops the session (pytest.UsageError) when tests/fixtures.local.json lists an id that no test looks up:
    the tests of that recording would skip as if it were missing. The message lists the unknown ids and the
    expected ones."""
    unknown = unknown_local_fixture_ids(path)
    if unknown:
        raise pytest.UsageError(
            f"tests/{path.name} lists unknown fixture ids: {', '.join(unknown)}. The expected ids are "
            f"{', '.join(sorted(REAL_FIXTURE_IDS))} (\"ids\" in tests/{FIXTURES_JSON.name} says which recording "
            f"each one stands for): rename those entries, or remove the ones no test needs.")


def fixture_entry(db: dict, name: str) -> dict:
    """The entry ``name`` of tests/fixtures.local.json (``db`` is the ``fixtures_db`` fixture).
    Skips the test when the file does not list it; fails on an id outside REAL_FIXTURE_IDS."""
    if name not in REAL_FIXTURE_IDS:
        pytest.fail(f"unknown fixture {name!r}; known: {sorted(REAL_FIXTURE_IDS)}")
    entry = db["fixtures"].get(name)
    if entry is None:
        pytest.skip(f"fixture {name}: not listed in tests/{FIXTURES_LOCAL_JSON.name}")
    return entry


@pytest.fixture(scope="session")
def skill_dir() -> Path:
    return SKILL_DIR


@pytest.fixture(scope="session")
def data_dir() -> Path:
    return DATA_DIR


@pytest.fixture(scope="session")
def fixtures_db() -> dict:
    return load_local_fixtures()


@pytest.fixture
def real_fixture(fixtures_db):
    """``real_fixture(name)`` -> the fixture's dict from tests/fixtures.local.json with "name"
    added and "video"/"vtt" replaced by resolved Paths. Skips the test when the entry or a file
    is missing; fails when a glob matches more than one file."""

    def load(name: str) -> dict:
        entry = fixture_entry(fixtures_db, name)
        out = dict(entry, name=name)
        for key in ("video", "vtt"):
            pattern = entry.get(key)
            if not pattern:
                out[key] = None
                continue
            hits = resolve_fixture_glob(pattern)
            if not hits:
                pytest.skip(f"fixture {name}: {key} not found ({pattern})")
            if len(hits) > 1:
                pytest.fail(f"fixture {name}: {key} glob matches {len(hits)} files ({pattern})")
            out[key] = hits[0]
        return out

    return load


@pytest.fixture
def va_home(tmp_path, monkeypatch) -> Path:
    """Isolated, empty workspace: VIDEO_ANALYSIS_HOME points to a fresh folder in tmp_path."""
    home = tmp_path / "va-home"
    home.mkdir()
    monkeypatch.setenv("VIDEO_ANALYSIS_HOME", str(home))
    return home
