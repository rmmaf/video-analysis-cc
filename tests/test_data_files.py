"""Integrity of the WP0 test data: September baseline, VTT snippets and tests/fixtures.json.
Also the rule that keeps real recordings out of git: only the synthetic snippets of the manifest
live in tests/data/vtt, and tests/local/ and tests/fixtures.local.json are ignored."""
import json
import shutil
import subprocess

import pytest

from conftest import DATA_DIR, FIXTURES_JSON, REAL_FIXTURE_IDS, SKILL_DIR, fixture_entry, load_local_fixtures
from va.common import slugify

BASELINE = DATA_DIR / "baseline"
VTT_DIR = DATA_DIR / "vtt"


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


# --- baseline --------------------------------------------------------------------------------

def test_qa_1405_baseline():
    b = load(BASELINE / "qa_1405.json")
    frames = b["frames"]
    assert b["n_frames"] == len(frames) == 128
    assert b["n_samples"] == 1089 and b["duration_s"] == 544.512
    assert b["n_sig"] == sum(f["sig"] for f in frames) and 0 < b["n_sig"] < 128
    assert "*" in b["source_glob"] and b["sig_rule"]["min_frac"] == 0.02 and b["sig_rule"]["x_cut"] == 0.83
    assert frames[0]["t"] == 0.0 and frames[0]["sig"] is True
    for i, f in enumerate(frames):
        assert f["n"] == i + 1
        assert f["sample"] == round(f["t"] * 2)
        assert f["file"].startswith(f"f{i:04d}_")
        assert 0.0 <= f["chg"] <= 1.0 and f["sig"] == (i == 0 or f["chg"] >= 0.02)
        nxt = frames[i + 1]["t"] if i + 1 < len(frames) else b["duration_s"]
        assert f["end"] == nxt and f["t"] < f["end"]


def test_baseline_summary():
    s = load(BASELINE / "summary.json")
    by_id = {v["id"]: v for v in s["videos"]}
    assert len(by_id) == 7
    da = by_id["qa_1405"]
    assert (da["duration_s"], da["samples"], da["kept"], da["runtime_s"]) == (544.512, 1089, 128, 15)
    for v in s["videos"]:
        assert 0 < v["kept"] < v["samples"] and v["runtime_s"] > 0
        assert 66.0 <= v["discarded_pct"] <= 92.0
        assert "\\" not in v["video"]


# --- VTT snippets ------------------------------------------------------------------------------

MANIFEST = load(VTT_DIR / "manifest.json")["snippets"]


def test_manifest_lists_every_vtt_file():
    """tests/data/vtt is committed and holds synthetic snippets only: a .vtt that the manifest
    does not list (a real excerpt copied here by mistake) fails. Real ones go to tests/local/."""
    listed = [e["file"] for e in MANIFEST]
    on_disk = {p.relative_to(VTT_DIR).as_posix() for p in VTT_DIR.rglob("*") if p.suffix.lower() == ".vtt"}
    assert len(listed) == len(set(listed)) and set(listed) == on_disk
    readme = (VTT_DIR / "README.md").read_text(encoding="utf-8")
    assert all(f"`{name}`" in readme for name in listed)


@pytest.mark.parametrize("entry", MANIFEST, ids=lambda e: e["file"])
def test_snippet_bytes(entry):
    data = (VTT_DIR / entry["file"]).read_bytes()
    assert len(data) == entry["bytes"]
    assert data.count(b"-->") == entry["timing_lines"]
    assert data.startswith(b"\xef\xbb\xbf") == entry["bom"]
    lone_lf = data.replace(b"\r\n", b"").count(b"\n")
    lone_cr = data.replace(b"\r\n", b"").count(b"\r")
    if entry["newline"] == "LF":
        assert b"\r" not in data
    elif entry["newline"] == "CRLF":
        assert lone_lf == 0 and lone_cr == 0 and b"\r\n" in data
    else:
        assert lone_lf and lone_cr and b"\r\n" in data
    if entry["encoding"] == "utf-8":
        text = data.decode("utf-8-sig")
        assert text.startswith("WEBVTT")
    else:
        with pytest.raises(UnicodeDecodeError):
            data.decode("utf-8")


def test_cp1252_copy_matches_utf8_snippet():
    raw = (VTT_DIR / "cp1252_accented.vtt").read_bytes()
    cp = raw.decode("cp1252")
    utf8 = (VTT_DIR / "whisperx_two_speakers.vtt").read_text(encoding="utf-8")
    assert utf8.startswith(cp) and "botão" in cp and "configurações" in cp
    assert b"\x85" in raw and "…" in cp  # the ellipsis: cp1252 only (latin-1 has a control character there)


def test_vtt_files_are_not_converted_by_git():
    """The snippets are read byte by byte (CRLF, bare CR, BOM, cp1252): .gitattributes turns the
    line-ending conversion off for them, so a Windows checkout has the same bytes."""
    rules = [line.split() for line in (SKILL_DIR / ".gitattributes").read_text(encoding="utf-8").splitlines()]
    assert ["*.vtt", "-text"] in rules


def _git_ignored(paths):
    """The paths (relative to the skill folder) that ``git check-ignore`` reports as ignored, or
    None when git cannot answer here: not installed, not a work tree, a folder it refuses."""
    git = shutil.which("git")
    if not git or not (SKILL_DIR / ".git").exists():
        return None
    proc = subprocess.run([git, "check-ignore", "--no-index", *paths], cwd=SKILL_DIR, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, encoding="utf-8")
    return set(proc.stdout.splitlines()) if proc.returncode in (0, 1) else None


def test_real_data_stays_out_of_git():
    """Real excerpts (tests/local/) and the list of real videos (tests/fixtures.local.json) are
    ignored by git, and no rule hides a file of tests/data/vtt: what is there gets committed."""
    rules = [line.strip() for line in (SKILL_DIR / ".gitignore").read_text(encoding="utf-8").splitlines()]
    rules = [rule for rule in rules if rule and not rule.startswith("#")]
    assert "tests/local/" in rules and "tests/fixtures.local.json" in rules
    assert not any("data/vtt" in rule or rule.lstrip("!/").startswith("*.vtt") for rule in rules)
    local = ["tests/local/excerpt.vtt", "tests/local/sub/excerpt.vtt", "tests/fixtures.local.json"]
    ignored = _git_ignored(local + [f"tests/data/vtt/{entry['file']}" for entry in MANIFEST])
    if ignored is not None:
        assert ignored == set(local)


# --- fixtures.json ------------------------------------------------------------------------------
# The committed file only shows the format: made-up entries in "fixtures", and in "ids" the ids the tests
# look up, with the acceptance limits of each one. The real videos of each machine are listed in
# tests/fixtures.local.json (same format), which git ignores.

FIXTURES = load(FIXTURES_JSON)["fixtures"]
FIXTURE_IDS = load(FIXTURES_JSON)["ids"]
REQUIRED_EXPECT = {"duration_s", "width", "height", "analysis_size", "output_size", "raw_cues", "cue_style", "slug",
                   "vtt_newline", "vtt_bom", "speakers"}


def check_fixture_entry(fx):
    assert {"video", "vtt", "optional", "expect"} <= set(fx)
    assert "\\" not in fx["video"] and "\\" not in fx["vtt"]
    for key in ("video", "vtt"):
        folder = fx[key].rsplit("/", 1)[0]
        assert "*" not in folder and "?" not in folder, "wildcards only in the last component"
    assert REQUIRED_EXPECT <= set(fx["expect"])
    exp = fx["expect"]
    stem = fx["video"].rsplit("/", 1)[1].rsplit(".", 1)[0]
    if "*" not in stem:
        assert slugify(stem) == exp["slug"]
    assert exp["cue_style"] in ("whisperx", "teams", "plain", "mixed")


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_fixture_entries(name):
    check_fixture_entry(FIXTURES[name])


def test_committed_fixtures_only_show_the_format():
    """The ids the tests look up belong to tests/fixtures.local.json: an entry for one of them in
    the committed file would put a real recording's paths in git. "ids" documents each of them
    with the kind of recording and its acceptance limits, and with no fact of a recording."""
    assert FIXTURES and not set(FIXTURES) & set(REAL_FIXTURE_IDS)
    assert set(FIXTURE_IDS) == set(REAL_FIXTURE_IDS)
    for name, info in FIXTURE_IDS.items():
        assert set(info) == {"recording", "expect"} and info["recording"] and info["expect"], name
        assert not set(info["expect"]) & REQUIRED_EXPECT, name
    assert load(BASELINE / "qa_1405.json")["fixture"] in REAL_FIXTURE_IDS


def test_real_tests_skip_without_the_local_file(tmp_path):
    """No tests/fixtures.local.json, or no entry for the id in it: the test is skipped and says why.
    A file in another shape and an id that no test knows are errors, not skips."""
    local = tmp_path / "fixtures.local.json"
    with pytest.raises(pytest.skip.Exception, match="tests/fixtures.local.json not found: copy tests/fixtures.json"):
        load_local_fixtures(local)
    local.write_text(json.dumps({"fixtures": {"painel_demo": FIXTURES["aula_exemplo"]}}), encoding="utf-8")
    db = load_local_fixtures(local)
    assert fixture_entry(db, "painel_demo") == FIXTURES["aula_exemplo"]
    with pytest.raises(pytest.skip.Exception, match="fixture meta_entrega: not listed in tests/fixtures.local.json"):
        fixture_entry(db, "meta_entrega")
    with pytest.raises(pytest.fail.Exception, match="unknown fixture 'aula_exemplo'"):
        fixture_entry(db, "aula_exemplo")
    local.write_text("[]", encoding="utf-8")
    with pytest.raises(pytest.fail.Exception, match="expected an object with a 'fixtures' object"):
        load_local_fixtures(local)


@pytest.mark.real
@pytest.mark.parametrize("name", sorted(REAL_FIXTURE_IDS))
def test_fixture_globs_resolve_to_one_file(name, real_fixture, fixtures_db):
    fx = real_fixture(name)
    check_fixture_entry(fixtures_db["fixtures"][name])
    missing = set(FIXTURE_IDS[name]["expect"]) - set(fx["expect"])
    assert not missing, f"copy from 'ids' in tests/{FIXTURES_JSON.name}: {sorted(missing)}"
    assert fx["video"].is_file() and fx["vtt"].is_file()
    assert fx["video"].stem == fx["vtt"].stem
    raw = fx["vtt"].read_bytes()
    assert raw.count(b"-->") == fx["expect"]["raw_cues"]
    assert raw.startswith(b"\xef\xbb\xbf") == fx["expect"]["vtt_bom"]
    assert (b"\r\n" in raw) == (fx["expect"]["vtt_newline"] == "CRLF")
    assert slugify(fx["video"].stem) == fx["expect"]["slug"]
