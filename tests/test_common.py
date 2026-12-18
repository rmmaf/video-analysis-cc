"""Unit tests for va.common and the va package defaults (WP0)."""
import errno
import io
import json
import os
import random
import re
import sys
import unicodedata
from pathlib import Path

import pytest

import va
from conftest import isolate_home
from va import common as C

NFD = lambda s: unicodedata.normalize("NFD", s)  # noqa: E731

# A recording of a Teams set to Portuguese: Teams appends "Gravação de Reunião" ("Meeting Recording") after the
# stamp. Its accents are what the NFC/NFD tests below need; the curly apostrophe is for the quote folding.
TEAMS_STEM = "QA review - Lesson plan for the QA\u2019s-20260303_140517-Gravação de Reunião"


# --- slugify ---------------------------------------------------------------------------------

@pytest.mark.parametrize("stem, expected", [
    (TEAMS_STEM, "qa-review-lesson-plan-20260303-140517"),        # spec example (video_key prefix)
    (NFD(TEAMS_STEM), "qa-review-lesson-plan-20260303-140517"),   # NFD name on disk
    ("QA review - Lesson plan for the QA's-20260303_130254-Meeting Recording", "qa-review-lesson-plan-20260303-130254"),
    ("KPI Indicator-20260415_101233-Meeting Recording", "kpi-indicator-20260415-101233"),
    ("Acme  DE - Office Hours-Job Clusters-20251104_093021-Meeting Recording",
     "acme-de-office-hours-job-20251104-093021"),
    ("Agile Workshop Training - Prism Project And Admin Robot-20260114 083045-Meeting Recording",
     "agile-workshop-training-20260114-083045"),
    ("20260303_140517-Meeting Recording", "meeting-recording-20260303-140517"),       # nothing before the stamp
    ("20260303_140517-Gravação de Reunião", "gravacao-de-reuniao-20260303-140517"),   # the same, Teams in Portuguese
    ("20260303_140517", "20260303-140517"),
    ("Launching your first VM", "launching-your-first-vm"),
    ("delivery_deadline", "delivery-deadline"),
    ("[KPI] Q&A on the DELIVERY GOAL", "kpi-q-a-on-the-delivery"),
    ("Module Add+Sub+Mult - Rehearsal-20250212_151730-Meeting Recording", "module-add-sub-mult-20250212-151730"),
    ("Audit training plan review(0-1) Mod. 1_2-20241105", "audit-training-plan"),
    ("KPI — Table and formula of the monthly reports", "kpi-table-and-formula-of"),
    ("Café Résumé - ÉCLAIR Naïve Façade", "cafe-resume-eclair-naive"),              # accents, lower and upper case
    ("Supercalifragilisticexpialidocious", "supercalifragilisticexpi"),
    ("abcdefghij-klmnopqrst-uv", "abcdefghij-klmnopqrst-uv"),      # exactly 24
    ("abcdefghij-klmnopqrst-uvw", "abcdefghij-klmnopqrst"),        # 25 -> back to the last "-"
    ("abcdefghij-klmnopqrst-uv-x", "abcdefghij-klmnopqrst-uv"),    # char 25 is "-" -> keep 24
    ("“Quote” ‘single’ and \"plain\"", "quote-single-and-plain"),
    ("ﬁle Ⅻ ①", "file-xii-1"),                                    # NFKD compatibility forms
    ("", "video"),
    ("\u2019\u2019\u2019", "video"),
    ("!!! ???", "video"),
    ("漢字", "video"),                                     # CJK only: nothing slugify can keep
])
def test_slugify(stem, expected):
    assert C.slugify(stem) == expected


def test_slugify_shape():
    rx = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    rng = random.Random(7)
    alphabet = "aãçé’ _-.()[]!0123456789ÁÖ漢\u0301"     # accents, combining marks and CJK: what slugify folds or drops
    for _ in range(500):
        stem = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 60)))
        if rng.random() < 0.3:
            stem += "-20250101_123456-Meeting Recording"
        slug = C.slugify(stem)
        assert rx.match(slug), (stem, slug)
        assert slug.isascii() and len(slug) <= 40
        bare = "".join(ch for ch in unicodedata.normalize("NFKD", stem) if not unicodedata.combining(ch))
        if not re.search(r"[0-9]{8}[_ ][0-9]{6}", bare):
            assert len(slug) <= 24


# --- time --------------------------------------------------------------------------------------

@pytest.mark.parametrize("t, dec, expected", [
    (0, 1, "00:00:00.0"),
    (174.5, 1, "00:02:54.5"),
    (544.512, 1, "00:09:04.5"),
    (178.697, 1, "00:02:58.7"),        # rounds (spec batch example)
    (187.283, 1, "00:03:07.3"),
    (59.96, 1, "00:01:00.0"),          # carry
    (3600, 1, "01:00:00.0"),
    (359999.96, 1, "100:00:00.0"),     # hours never truncated
    (174.614, 3, "00:02:54.614"),
    (174.614, 2, "00:02:54.61"),
    (544.512, 0, "00:09:04"),          # dec=0 truncates (spec: duration "00:09:04")
    (441.2165, 0, "00:07:21"),
    (-1.5, 1, "-00:00:01.5"),
])
def test_fmt_hms(t, dec, expected):
    assert C.fmt_hms(t, dec) == expected


def test_fmt_hms_default_one_decimal():
    assert C.fmt_hms(2.034) == "00:00:02.0"


@pytest.mark.parametrize("t, expected", [(0.0, "000000"), (0.5, "000000"), (2.0, "000002"), (174.5, "000254"),
                                         (3725.9, "010205"), (59.9996, "000100"), (360000.0, "1000000")])
def test_fmt_hhmmss_compact(t, expected):
    assert C.fmt_hhmmss_compact(t) == expected


def test_fmt_hhmmss_compact_rejects_negative():
    with pytest.raises(ValueError):
        C.fmt_hhmmss_compact(-0.5)


@pytest.mark.parametrize("text, expected_ms", [
    ("00:02:54.614", 174614),
    ("02:54.614", 174614),
    ("2:54", 174000),
    ("1:00:00.460", 3600460),
    ("01:00:00.460", 3600460),
    ("59:59.460", 3599460),
    ("100:00:00", 360000000),
    ("00:00:13,5", 13500),            # comma, fraction padded to the right
    ("00:00:01.5", 1500),
    ("00:00:01.05", 1050),
    ("90", 90000),
    ("90.5", 90500),
    ("1.2345", 1235),                 # more than 3 digits: rounded half-up
    ("0.0004", 0),
    ("  12:34  ", 754000),
    ("-1.5", -1500),
    ("+00:10", 10000),
])
def test_parse_time_ms(text, expected_ms):
    assert C.parse_time_ms(text) == expected_ms
    assert C.parse_time(text) == expected_ms / 1000


@pytest.mark.parametrize("bad", ["", " ", "abc", "-", "1:2:3:4", "00:61.000", "01:60:00", "60:00",
                                 "00:00:1e3", ":30", "12:", "1:30.", "1,2,3"])
def test_parse_time_rejects(bad):
    with pytest.raises(ValueError):
        C.parse_time(bad)


def test_parse_time_numbers_and_types():
    assert C.parse_time(12) == 12.0
    assert C.parse_time(1.2345) == 1.235
    with pytest.raises(TypeError):
        C.parse_time(True)
    with pytest.raises(TypeError):
        C.parse_time(None)


def test_time_round_trips():
    rng = random.Random(42)
    values = [0, 1, 999, 1000, 59999, 60000, 3599999, 3600000, 362439101] + [rng.randrange(0, 10 ** 8) for _ in range(2000)]
    for ms in values:
        t = C.ms_to_s(ms)
        assert C.s_to_ms(t) == ms
        assert C.parse_time_ms(C.fmt_hms(t, 3)) == ms
        assert C.parse_time(C.fmt_hms(t, 3)) == t
        assert C.parse_time_ms(C.fmt_hms(t, 1)) == (ms + 50) // 100 * 100
        assert C.parse_time_ms(C.fmt_hms(t, 0)) == ms // 1000 * 1000
        assert json.loads(json.dumps(t)) == t and len(repr(t).split(".")[-1]) <= 3


def test_ms_seconds_helpers():
    assert C.s_to_ms(2.034) == 2034
    assert C.s_to_ms(0.0005) == 1
    assert C.s_to_ms(-1.5) == -1500
    assert C.ms_to_s(2034) == 2.034
    assert C.ms_to_s(1500.7) == 1.501
    assert isinstance(C.s_to_ms(1.0), int)
    for bad in (float("nan"), float("inf")):
        with pytest.raises(ValueError):
            C.s_to_ms(bad)
    with pytest.raises(TypeError):
        C.s_to_ms("1.0")


# --- names ------------------------------------------------------------------------------------

def test_naming_helpers():
    assert C.frame_id(1) == "F0001"
    assert C.frame_id(9999, 9999) == "F9999"
    assert C.frame_id(5, 12000) == "F00005"
    assert C.frame_id(10000) == "F10000"
    assert C.frame_filename(1, 0.5) == "F0001_000000.jpg"
    assert C.frame_filename(41, 174.5) == "F0041_000254.jpg"
    assert C.frame_filename(7, 3725.9, 10001) == "F00007_010205.jpg"
    assert C.cue_id(61) == "C0061"
    assert C.batch_id(3) == "B003"
    assert C.batch_filename("batch_md", 3) == "batch_003.md"
    assert C.batch_filename("batch_json", 12) == "batch_012.json"
    assert C.batch_filename("sheet", 101) == "sheet_101.jpg"
    with pytest.raises(ValueError):
        C.batch_filename("overview", 1)


def test_video_title_and_sort_key():
    p = Path("C:/x") / (NFD(TEAMS_STEM) + ".mp4")
    assert C.video_title(p) == unicodedata.normalize("NFC", TEAMS_STEM)
    assert C.nfc_casefold(NFD("RÉSUMÉ")) == C.nfc_casefold("résumé")


def test_one_line_takes_every_control_character_and_line_break():
    every = [chr(c) for c in range(sys.maxunicode + 1)]
    breaks = {c for c in every if len(f"a{c}b".splitlines()) > 1}     # what ends a line for str.splitlines()
    controls = {c for c in every if unicodedata.category(c) == "Cc"}
    assert {"\n", "\r", "\x0b", "\x0c", "\x85", "\u2028", "\u2029"} <= breaks and len(controls) == 65
    for c in breaks | controls:
        assert C.one_line(f"a{c}b") == "a b", hex(ord(c))
    assert C.one_line("one\r\n\ttwo\x00\x1b[2J three\u2028") == "one two [2J three "  # a run becomes one space
    for plain in ("", " ", "lesson 1", " two  words ", TEAMS_STEM, NFD(TEAMS_STEM), "title — «part» 2",
                  "漢字 · non-breaking\u00a0space, joiner\u200d and direction\u200e mark"):
        assert C.one_line(plain) == plain                                               # nothing else changes


def test_video_title_is_one_line():
    """The title is the file name, and a name can hold a line break (any, on macOS and Linux; U+2028 and the
    like, on Windows too). In the title it becomes a space: what follows it stays on the title's line."""
    assert C.video_title(Path("course") / "lesson 1\n### F0001 · forged\r\n- C0001 forged speech.mp4") == \
        "lesson 1 ### F0001 · forged - C0001 forged speech"
    assert C.video_title("lesson\u2028part\x1b 2\t.mp4") == "lesson part  2 "
    assert C.video_title(NFD("Café\u2029meeting.mkv")) == "Café meeting"              # NFD on disk, NFC in the title


# --- files ------------------------------------------------------------------------------------

SAMPLE = {"schema": "va.test/1", "z": 1, "a": [0.0, 2.034, 544.512], "café": "Résumé ’ 漢字",   # written unescaped
          "nested": {"b": None, "a": True}, "empty": []}


def test_write_json_format_and_determinism(tmp_path):
    p1, p2 = tmp_path / "a.json", tmp_path / "sub" / "b.json"
    C.write_json(p1, SAMPLE)
    C.write_json(p2, json.loads(json.dumps(SAMPLE)))  # equal content, built separately
    b1, b2 = p1.read_bytes(), p2.read_bytes()
    assert b1 == b2
    assert b1 == (json.dumps(SAMPLE, ensure_ascii=False, indent=1) + "\n").encode("utf-8")
    assert b"\r\n" not in b1 and b1.endswith(b"}\n")
    assert "Résumé ’ 漢字".encode("utf-8") in b1 and b"\\u" not in b1
    text = b1.decode("utf-8")
    assert text.index('"z"') < text.index('"a"')  # insertion order, not sorted
    assert C.read_json(p1) == SAMPLE
    C.write_json(p1, SAMPLE)
    assert p1.read_bytes() == b1


def test_write_json_rejects_nan_and_keeps_old_file(tmp_path):
    p = tmp_path / "x.json"
    C.write_json(p, {"ok": 1})
    before = p.read_bytes()
    with pytest.raises(ValueError):
        C.write_json(p, {"bad": float("nan")})
    assert p.read_bytes() == before
    assert sorted(os.listdir(tmp_path)) == ["x.json"]


def test_dumps_json_line():
    assert C.dumps_json({"a": "ç", "b": [1, 2]}, line=True) == '{"a":"ç","b":[1,2]}'
    with pytest.raises(ValueError):
        C.dumps_json({"x": float("inf")}, line=True)


def test_read_json_tolerates_bom(tmp_path):
    p = tmp_path / "bom.json"
    p.write_bytes(b"\xef\xbb\xbf" + json.dumps({"a": "é"}, ensure_ascii=False).encode("utf-8"))
    assert C.read_json(p) == {"a": "é"}


def test_atomic_write_bytes_and_write_text(tmp_path):
    p = tmp_path / "deep" / "er" / "f.bin"
    C.atomic_write_bytes(p, b"\x00\x01first")
    C.atomic_write_bytes(p, b"second")
    assert p.read_bytes() == b"second"
    assert os.listdir(p.parent) == ["f.bin"]  # no temp files left
    t = tmp_path / "t.md"
    C.write_text(t, "line 1\nline 2 café\n")
    assert t.read_bytes() == "line 1\nline 2 café\n".encode("utf-8")


def test_atomic_write_cleans_up_on_failure(tmp_path, monkeypatch):
    p = tmp_path / "f.txt"

    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(C.os, "replace", boom)
    with pytest.raises(OSError):
        C.atomic_write_bytes(p, b"data")
    assert os.listdir(tmp_path) == []


_REAL_FDOPEN = os.fdopen


class _Cut:
    """A write that stops after 3 bytes: a full disk (ENOSPC) or Ctrl+C."""

    def __init__(self, fh, exc):
        self.fh, self.exc = fh, exc

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.fh.close()

    def write(self, data):
        self.fh.write(data[:3])
        self.fh.flush()
        raise self.exc


def _cut_write(monkeypatch, exc, nth):
    calls = []

    def fdopen(fd, *a, **k):
        calls.append(fd)
        fh = _REAL_FDOPEN(fd, *a, **k)
        return _Cut(fh, exc) if len(calls) == nth else fh
    monkeypatch.setattr(C.os, "fdopen", fdopen)


@pytest.fixture(params=["platform", "hard link", "no hard links"])
def publish(request, monkeypatch):
    """How atomic_create_bytes publishes: this platform's way (Windows: a rename that refuses an existing name;
    POSIX: a hard link), a hard link (forced on Windows too: NTFS has them), and a volume without hard links
    (exFAT, FAT, some shares), where an exclusive create stands in."""
    if request.param != "platform":
        monkeypatch.setattr(C, "_RENAME_REPLACES", True)
    if request.param == "no hard links":
        def no_links(src, dst):
            raise OSError(errno.EPERM, "Operation not permitted")
        monkeypatch.setattr(C.os, "link", no_links)
    return request.param


def test_atomic_create_bytes_never_replaces_a_file(tmp_path, publish):
    p = tmp_path / "f.vtt"
    assert C.atomic_create_bytes(p, b"WEBVTT\n\nfirst\n") == p and p.read_bytes() == b"WEBVTT\n\nfirst\n"
    with pytest.raises(FileExistsError):
        C.atomic_create_bytes(p, b"second")
    assert p.read_bytes() == b"WEBVTT\n\nfirst\n" and os.listdir(tmp_path) == ["f.vtt"]  # kept, no temp files left
    with pytest.raises(FileNotFoundError):
        C.atomic_create_bytes(tmp_path / "gone" / "f.vtt", b"x")                  # the folder is never created
    assert os.listdir(tmp_path) == ["f.vtt"]


@pytest.mark.parametrize("exc", [OSError(errno.ENOSPC, "No space left on device"), KeyboardInterrupt()],
                         ids=["full disk", "ctrl+c"])
def test_atomic_create_bytes_leaves_nothing_when_the_write_fails(tmp_path, monkeypatch, publish, exc):
    # in the middle of the write: no f.vtt, empty or cut (later runs would take it for a whole one), no temp file
    for nth in ((1, 2) if publish == "no hard links" else (1,)):                 # 2: the exclusive create's write
        _cut_write(monkeypatch, exc, nth)
        with pytest.raises(type(exc)):
            C.atomic_create_bytes(tmp_path / "f.vtt", b"WEBVTT\n" * 100)
        assert os.listdir(tmp_path) == []


def test_atomic_create_bytes_when_a_file_appears_meanwhile(tmp_path, monkeypatch, publish):
    # another program writes f.vtt while the bytes go to the temp file: its file is kept, the temp file removed
    p = tmp_path / "f.vtt"

    def fdopen(fd, *a, **k):
        p.write_bytes(b"the person's")
        return _REAL_FDOPEN(fd, *a, **k)
    monkeypatch.setattr(C.os, "fdopen", fdopen)
    with pytest.raises(FileExistsError):
        C.atomic_create_bytes(p, b"ours")
    assert p.read_bytes() == b"the person's" and os.listdir(tmp_path) == ["f.vtt"]


def test_atomic_create_bytes_waits_for_a_held_file(tmp_path, monkeypatch):
    # Windows: antivirus or the indexer holds the new file for a moment, and the rename is tried again
    monkeypatch.setattr(C, "_RENAME_REPLACES", False)
    monkeypatch.setattr(C, "_REPLACE_DELAYS", (0.0, 0.0, 0.0))
    real, tries = C.os.rename, []

    def held(src, dst):
        tries.append(dst)
        if len(tries) < 3:
            raise PermissionError(errno.EACCES, "held by another process")
        real(src, dst)
    monkeypatch.setattr(C.os, "rename", held)
    p = C.atomic_create_bytes(tmp_path / "f.vtt", b"x")
    assert p.read_bytes() == b"x" and len(tries) == 3 and os.listdir(tmp_path) == ["f.vtt"]


# --- paths ------------------------------------------------------------------------------------

@pytest.fixture
def tricky_tree(tmp_path):
    """team  meetings/QA/<NFD Teams name with ’>.mp4|.vtt, [KPI] files, NFD folder (accented names: NFC vs NFD
    and the case of accented letters)."""
    base = tmp_path / "team  meetings" / "QA"
    base.mkdir(parents=True)
    video = base / (NFD(TEAMS_STEM) + ".mp4")
    video.write_bytes(b"v")
    (base / (NFD(TEAMS_STEM) + ".vtt")).write_bytes(b"WEBVTT\n")
    kpi = tmp_path / NFD("Résumés")
    kpi.mkdir()
    (kpi / "[KPI] Résumé tips.vtt").write_bytes(b"x")
    (kpi / "P.vtt").write_bytes(b"x")
    (kpi / "E.vtt").write_bytes(b"x")
    return tmp_path, video


def spelling(path, root):
    """The names of ``path`` below ``root``, as text: two paths that differ only in case are equal on Windows,
    and these tests are about the spelling that comes back."""
    return Path(path).relative_to(root).parts


def open_other_spellings(monkeypatch, key):
    """Make ``os.lstat`` and ``os.path.lexists`` find a file under every spelling that has the ``key`` of a
    name in its folder, while the folders still list the names as they were created: what APFS does for case
    and Unicode normalization (``C.nfc_casefold``) and NTFS for case (``str.casefold``). A spelling that the
    file system of the test opens by itself is left to it."""
    real = os.lstat

    def stored(path):
        path = Path(os.path.abspath(path))
        found = Path(path.anchor)
        for part in path.parts[1:]:
            names = os.listdir(found)
            same = [part] if part in names else [n for n in names if key(n) == key(part)]
            if len(same) != 1:
                raise FileNotFoundError(errno.ENOENT, "no such file or folder", str(path))
            found = found / same[0]
        return found

    def lstat(path, *args, **kwargs):
        try:
            return real(path, *args, **kwargs)
        except FileNotFoundError:
            if args or kwargs:
                raise
            return real(stored(path))

    def lexists(path):
        try:
            lstat(path)
        except (OSError, ValueError):
            return False
        return True

    monkeypatch.setattr(C.os, "lstat", lstat)
    monkeypatch.setattr(C.os.path, "lexists", lexists)


def test_resolve_literal_path(tricky_tree):
    root, video = tricky_tree
    assert C.resolve_unicode_path(video) == video
    assert C.resolve_unicode_paths(str(video)) == [video]
    assert spelling(C.resolve_unicode_path(video), root) == spelling(video, root)


def test_resolve_nfc_input_finds_nfd_name(tricky_tree):
    """NTFS and ext4 keep NFC and NFD apart: the typed name is not there, and the folder is searched. APFS
    opens the file under both spellings. The name on disk comes back in both cases."""
    root, video = tricky_tree
    nfc = root / "team  meetings" / "QA" / (unicodedata.normalize("NFC", TEAMS_STEM) + ".mp4")
    assert nfc.name != video.name
    got = C.resolve_unicode_path(nfc)
    assert got == video and got.name == video.name  # on-disk (NFD) name returned


def test_resolve_case_quotes_and_spaces(tricky_tree):
    root, video = tricky_tree
    variants = [
        root / "TEAM  MEETINGS" / "qa" / (TEAMS_STEM.upper() + ".MP4"),
        root / "team  meetings" / "QA" / (TEAMS_STEM.replace("\u2019", "'") + ".mp4"),
        root / "team meetings" / "QA" / (TEAMS_STEM + ".mp4"),  # double space typed as one
    ]
    for v in variants:
        got = C.resolve_unicode_path(v)
        assert got == video and spelling(got, root) == spelling(video, root), v   # the folders too, as stored


def test_resolve_glob(tricky_tree):
    root, video = tricky_tree
    pattern = (root / "team  meetings" / "QA"
               / "QA review - Lesson plan for the QA*-20260303_140517-Grava*o de Reuni*o.mp4")
    assert C.resolve_unicode_path(pattern) == video
    both = C.resolve_unicode_paths(root / "team  meetings" / "QA" / "*140517*")
    assert [p.suffix for p in both] == [".mp4", ".vtt"]
    with pytest.raises(C.AmbiguousPathError) as exc:
        C.resolve_unicode_path(root / "team  meetings" / "QA" / "*140517*")
    assert len(exc.value.matches) == 2
    assert C.resolve_unicode_paths(root / "*" / "QA" / "*.vtt") == [both[1]]


def test_resolve_brackets_are_literal(tricky_tree):
    root, _ = tricky_tree
    folder = root / NFD("Résumés")
    target = folder / "[KPI] Résumé tips.vtt"
    assert C.resolve_unicode_path(root / "Résumés" / "[KPI] Résumé tips.vtt") == target
    assert C.resolve_unicode_path(root / "Résumés" / NFD("[kpi] résumé tips.vtt")) == target
    assert C.resolve_unicode_paths(root / "Résumés" / "[KPI]*.vtt") == [target]
    assert C.resolve_unicode_paths(root / "Résumés" / "[PE]*") == []
    for typed in (root / "Résumés" / NFD("[kpi] résumé tips.vtt"), root / "RÉSUMÉS" / "[kpi]*.VTT"):
        assert [spelling(p, root) for p in C.resolve_unicode_paths(typed)] == [spelling(target, root)], typed


def test_resolve_missing(tricky_tree):
    root, _ = tricky_tree
    missing = root / "missing" / "x.mp4"
    assert C.resolve_unicode_paths(missing) == []
    with pytest.raises(FileNotFoundError):
        C.resolve_unicode_path(missing)
    assert C.resolve_unicode_paths(root / "team  meetings" / "*.mov") == []
    assert C.resolve_unicode_paths("") == [] and C.resolve_unicode_paths("  ") == []


def test_resolve_relative_path(tricky_tree, monkeypatch):
    root, video = tricky_tree
    monkeypatch.chdir(root)
    got = C.resolve_unicode_path(Path("team  meetings") / "QA" / (TEAMS_STEM + ".mp4"))
    assert got == video and got.is_absolute() and got.name == video.name


def test_resolve_returns_the_names_on_disk_when_other_spellings_open_the_file(tricky_tree, monkeypatch):
    """APFS opens a file typed in another case or Unicode normalization, and NTFS one typed in another case. The
    answer still has every folder and the file as their folders list them: that spelling goes into the titles
    and the JSON files, and a path typed in two ways is one video."""
    from va.cache import video_key
    root, video = tricky_tree
    open_other_spellings(monkeypatch, C.nfc_casefold)
    stem = unicodedata.normalize("NFC", TEAMS_STEM)
    typed = [
        root / "team  meetings" / "QA" / (stem + ".mp4"),                          # NFC for the NFD name
        root / "TEAM  MEETINGS" / "qa" / (stem.upper() + ".MP4"),                  # another case, folders too
        root / "Team  Meetings" / "qa" / video.name,                                # only the folders differ
        root / "TEAM  MEETINGS" / "qa" / (stem.replace("\u2019", "'") + ".mp4"),  # the file is searched for
        root / "TEAM  MEETINGS" / "Qa" / "*140517*.MP4",                           # so is a pattern
    ]
    for t in typed:
        assert spelling(t, root) != spelling(video, root)
        got = C.resolve_unicode_paths(t)
        assert [spelling(g, root) for g in got] == [spelling(video, root)], t
        assert video_key(got[0]) == video_key(video)                                # the same cache folder
    folder = root / NFD("Résumés")
    assert [spelling(g, root) for g in C.resolve_unicode_paths(root / "RÉSUMÉS")] == [spelling(folder, root)]
    monkeypatch.chdir(root / "team  meetings")
    assert spelling(C.resolve_unicode_path(Path("qa") / (stem + ".mp4")), root) == spelling(video, root)
    # typed as stored: the same path as before, so the same key and the same cache folder
    assert spelling(C.resolve_unicode_path(video), root) == spelling(video, root)
    assert C.resolve_unicode_paths(video) == [video] and C.resolve_unicode_paths(root / "qa") == []


def test_resolve_takes_the_entry_that_the_typed_name_opens(tmp_path, monkeypatch):
    """NTFS ignores case and keeps an NFC and an NFD name apart: typed in another case, each spelling opens one
    of the two files, and that one comes back. Where the two names are one file (APFS), it is that file."""
    nfc, nfd = "Café.mp4", NFD("Café.mp4")
    (tmp_path / nfc).write_bytes(b"c")
    (tmp_path / nfd).write_bytes(b"d")
    names = sorted(os.listdir(tmp_path))
    open_other_spellings(monkeypatch, str.casefold)
    for typed, stored in ((nfc.upper(), nfc), (nfd.upper(), nfd)):
        got = [p.name for p in C.resolve_unicode_paths(tmp_path / typed)]
        if len(names) == 2:
            assert got == [stored], typed
        else:   # the second name opened the first file: the answer is the one name the folder lists
            assert len(names) == 1 and got == names, typed


def test_resolve_keeps_the_typed_name_when_the_folder_cannot_be_listed(tricky_tree, monkeypatch):
    """A folder the user can enter but not list (no read permission): the path that exists is the answer."""
    root, video = tricky_tree
    monkeypatch.setattr(C, "_list_dir", lambda folder, denied=None: [])
    assert C.resolve_unicode_paths(video) == [video]
    assert spelling(C.resolve_unicode_path(video), root) == spelling(video, root)


def test_resolve_wildcards_leave_the_appledouble_files_out(tmp_path):
    """macOS writes "._<name>" next to each file it copies to an exFAT, FAT or network disk: metadata under
    the name and the extension of the real file. No wildcard selects one; its own name, typed, still does."""
    for name in ("lesson.mp4", "._lesson.mp4", "notes.md", "._notes.md"):
        (tmp_path / name).write_bytes(b"x")
    assert [p.name for p in C.resolve_unicode_paths(tmp_path / "*.mp4")] == ["lesson.mp4"]
    assert [p.name for p in C.resolve_unicode_paths(tmp_path / "*")] == ["lesson.mp4", "notes.md"]
    assert C.resolve_unicode_paths(tmp_path / "._*") == []
    assert C.resolve_unicode_paths(tmp_path / "._lesson.mp4") == [tmp_path / "._lesson.mp4"]
    assert C.is_appledouble("._lesson.mp4")
    assert not C.is_appledouble(".lesson.mp4") and not C.is_appledouble("lesson._mp4")


def test_resolve_tells_a_folder_it_could_not_list_from_an_empty_one(tmp_path, monkeypatch):
    """A folder that the system refuses to list (no read permission, the privacy protection of macOS) counts
    as empty, and ``denied`` says that nobody could look. Only for a folder that the path names: the ones a
    wildcard selected are left out (the system folders at the root of a disk always refuse)."""
    closed, opened = tmp_path / "closed", tmp_path / "open"
    for folder in (closed, opened):
        folder.mkdir()
        (folder / "lesson.mp4").write_bytes(b"x")
    real = os.scandir

    def scandir(path="."):
        if str(path) == str(closed):
            raise PermissionError(errno.EPERM, "Operation not permitted")
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    for pattern in (closed / "*.mp4", closed / "another lesson.mp4"):   # each one needs the names in the folder
        denied = []
        assert C.resolve_unicode_paths(pattern, denied=denied) == [] and C.resolve_unicode_paths(pattern) == []
        assert [(type(e), e.filename, e.strerror) for e in denied] == [
            (PermissionError, str(closed), "Operation not permitted")]
    denied = []
    assert C.resolve_unicode_paths(closed / "lesson.mp4", denied=denied) == [closed / "lesson.mp4"]  # no listing needed
    assert C.resolve_unicode_paths(tmp_path / "*" / "*.mp4", denied=denied) == [opened / "lesson.mp4"]
    assert C.resolve_unicode_paths(tmp_path / "*" / "*.webm", denied=denied) == []
    assert C.resolve_unicode_paths(opened / "*.webm", denied=denied) == [] and denied == []   # empty for real


def test_as_posix():
    assert C.as_posix("C:\\Users\\joana\\video-analysis\\runs\\x y") == "C:/Users/joana/video-analysis/runs/x y"
    assert C.as_posix(Path("C:/a") / "b c" / "d.json") == "C:/a/b c/d.json"
    assert C.as_posix("\\\\server\\share\\f.mp4") == "//server/share/f.mp4"
    assert C.as_posix("C:/café/résumé") == "C:/café/résumé"           # accents untouched


def test_path_id_is_the_place_not_its_spelling(tmp_path):
    """Two spellings of one folder, and a link to it, are the same place; a path that does not exist is
    compared by its text, without the case where the file system usually ignores it."""
    folder = tmp_path / "folder"
    folder.mkdir()
    assert C.path_id(folder) == C.path_id(str(folder) + os.sep) == C.path_id(tmp_path / "folder" / ".." / "folder")
    assert C.path_id(folder) != C.path_id(tmp_path) and isinstance(C.path_id(folder), tuple)
    link = tmp_path / "shortcut"
    try:
        link.symlink_to(folder, target_is_directory=True)
    except (OSError, NotImplementedError):      # Windows without the right to create links
        pass
    else:
        assert C.path_id(link) == C.path_id(folder)
    missing = tmp_path / "Missing Résumé"                  # an accented capital: NFC vs NFD and case folding
    assert C.path_id(missing) == C.path_id(NFD(str(missing))) and isinstance(C.path_id(missing), str)
    assert C.path_id(missing) != C.path_id(tmp_path / "Missing Résumé 2")
    folded = sys.platform in ("win32", "darwin")
    assert (C.path_id(tmp_path / "MISSING RÉSUMÉ") == C.path_id(missing)) is folded


# --- workspace ---------------------------------------------------------------------------------

def test_workspace_home_precedence(tmp_path, monkeypatch):
    """--home (cli_value) > env VIDEO_ANALYSIS_HOME > ~/video-analysis."""
    env_home, cli_home, profile = tmp_path / "env", tmp_path / "cli", tmp_path / "profile"
    isolate_home(monkeypatch, profile)
    assert C.workspace_home() == profile / "video-analysis"
    assert C.workspace_home(str(cli_home)) == cli_home
    assert C.workspace_home(cli_home) == cli_home
    assert C.workspace_home(f'"{cli_home}"') == cli_home       # quotes from a shell are tolerated
    monkeypatch.setenv("VIDEO_ANALYSIS_HOME", f'"{env_home}"')
    assert C.workspace_home(cli_home) == cli_home               # --home wins over the env var
    assert C.workspace_home() == env_home                       # env wins over the default
    assert C.workspace_home(None) == env_home
    assert C.workspace_home("   ") == env_home                  # blank --home is ignored
    monkeypatch.setenv("VIDEO_ANALYSIS_HOME", "   ")
    assert C.workspace_home(cli_home) == cli_home
    assert C.workspace_home() == profile / "video-analysis"     # blank env is ignored
    assert C.workspace_home().is_absolute()
    rel = C.workspace_home("rel-home")
    assert rel.is_absolute() and rel.name == "rel-home"


def test_workspace_home_default_is_in_the_user_home_of_the_system(tmp_path, monkeypatch):
    """~ is HOME on macOS and Linux, where a USERPROFILE (WSL can export the one of Windows) does not move the
    central folder, and %USERPROFILE% on Windows, where a HOME (Git Bash sets one) does not."""
    user = isolate_home(monkeypatch, tmp_path / "user")
    monkeypatch.setenv("HOME" if os.name == "nt" else "USERPROFILE", str(tmp_path / "other"))
    assert C.workspace_home() == user / "video-analysis"


def test_va_home_fixture(va_home):
    assert C.workspace_home() == va_home
    assert list(va_home.iterdir()) == []


# --- console ------------------------------------------------------------------------------------

def test_setup_console(monkeypatch):
    out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict")
    err = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict")
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    C.setup_console()
    C.setup_console()  # idempotent
    assert out.encoding == "utf-8" and err.encoding == "utf-8"
    print("Café ’ 漢\nok")                 # 漢 is not in cp1252, and é and ’ are other bytes there
    out.flush()
    assert out.buffer.getvalue() == "Café ’ 漢\nok\n".encode("utf-8")
    C.setup_console(ascii_only=True)
    print("ç")
    out.flush()
    assert out.buffer.getvalue().endswith(b"\\xe7\n")


def test_setup_console_tolerates_odd_streams(monkeypatch):
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    closed = io.TextIOWrapper(io.BytesIO())
    closed.close()
    monkeypatch.setattr(sys, "stderr", closed)
    C.setup_console()


# --- package defaults -----------------------------------------------------------------------------

def _walk(obj):
    yield obj
    if isinstance(obj, dict):
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from _walk(v)


DEFAULT_GROUPS = ["DEDUP_DEFAULTS", "SENSITIVITY_PRESETS", "OUTPUT_DEFAULTS", "CUES_DEFAULTS", "BATCH_DEFAULTS",
                  "WORKFLOW_DEFAULTS", "WORKSPACE_DIRS", "NAMES", "SCHEMA_IDS", "EXIT_CODES", "TRANSCRIBE_DEFAULTS",
                  "WHISPER_MODELS", "WEBCAM_DEFAULTS", "SHOTS_DEFAULTS"]


@pytest.mark.parametrize("name", DEFAULT_GROUPS)
def test_defaults_are_plain_json(name):
    group = getattr(va, name)
    assert isinstance(group, dict)
    assert not any(isinstance(x, tuple) for x in _walk(group)), "use lists, not tuples (JSON round trip)"
    assert json.loads(json.dumps(group, allow_nan=False)) == group


def test_versions():
    assert va.VERSION == "2.0.0"
    assert va.SCHEMA_VERSION == 2
    assert va.VTT_VERSION == va.PARSER_VERSION
    for v in (va.ALGO_VERSION, va.PARSER_VERSION, va.RENDER_VERSION, va.WEBCAM_VERSION, va.TRANSCRIBE_VERSION):
        assert isinstance(v, str) and v


def test_sensitivity_presets():
    presets = va.SENSITIVITY_PRESETS
    assert list(presets) == ["low", "normal", "high"]
    keys = {"t_lo", "t_hi", "cursor_h_frac", "cursor_w_frac"}
    assert all(set(p) == keys for p in presets.values())
    assert presets["normal"] == {"t_lo": 16, "t_hi": 40, "cursor_h_frac": 0.045, "cursor_w_frac": 0.030}
    assert presets["low"]["t_lo"] > presets["normal"]["t_lo"] > presets["high"]["t_lo"]
    d = va.DEDUP_DEFAULTS
    assert d["sensitivity"] == "normal" and all(d[k] == v for k, v in presets["normal"].items())
    assert (d["max_cursor_blobs"], d["min_blob_px"], d["min_strong_px"], d["cell_px"], d["cell_active_px"]) == (3, 3, 2, 8, 4)
    assert (d["settle_s"], d["max_settle_wait_s"], d["motion_interval_s"], d["motion_max_interval_s"]) == (1.0, 3.0, 4.0, 30.0)
    assert (d["revisit_frames"], d["revisit_window_s"], d["heartbeat_s"], d["heartbeat_min_frac"]) == (16, 600.0, 30.0, 0.10)


def test_output_cues_batch_defaults():
    o, c, b = va.OUTPUT_DEFAULTS, va.CUES_DEFAULTS, va.BATCH_DEFAULTS
    assert (o["sample_fps"], o["analysis_height"], o["max_edge"], o["jpeg_q"]) == (2.0, 360, 1568, 3)
    assert o["max_edge"] <= o["max_edge_cap"] == 2000
    assert o["jpeg_q_min"] <= o["jpeg_q"] <= o["jpeg_q_max"]
    assert (c["min_duration_s"], c["merge_gap_s"], c["long_min_s"], c["long_min_chars"]) == (0.1, 0.5, 15.0, 200)
    assert (c["fast_max_cps"], c["fast_target_cps"]) == (30.0, 15.0)
    assert (b["max_frames"], b["soft_min"], b["max_text_chars"], b["max_span_s"]) == (20, 12, 8000, 900.0)
    assert b["soft_min"] == round(0.6 * b["max_frames"])
    assert b["tail_merge_max"] == int(1.25 * b["max_frames"]) and b["tail_min_frames"] == 8


def test_workflow_and_workspace_defaults():
    w = va.WORKFLOW_DEFAULTS
    assert (w["analyst_effort"], w["curator_effort"], w["max_parallel_videos"]) == ("high", "high", 3)
    assert w["curation"] == "plan" and w["curation"] in va.CURATION_MODES
    assert w["analyst_effort"] in va.EFFORT_LEVELS and w["roles_mode"] in va.ROLES_MODES
    assert (w["curator_model"], w["analyst_model"]) == ("opus", "sonnet")
    assert va.MODEL_ALIASES == ["opus", "sonnet", "haiku", "fable"]
    assert set(va.WORKSPACE_DIRS) == {"cache", "runs", "requests", "roles", "logs", "debug", "tmp"}
    assert va.WORKSPACE_ENV == "VIDEO_ANALYSIS_HOME"
    assert va.EXIT_CODES == {"ok": 0, "input": 2, "environment": 3, "video_failed": 4, "interrupted": 130}


# --- child processes -------------------------------------------------------------------------

def test_how_a_child_process_ended_by_a_signal():
    """POSIX gives the signal that ended a process as a negative return code: a crash is a signal of
    CRASH_SIGNALS; SIGKILL is the system's (short of memory) or someone's; any other signal came from outside."""
    import signal
    crashes = ("SIGABRT", "SIGSEGV", "SIGBUS", "SIGILL", "SIGFPE", "SIGTRAP")
    assert C.CRASH_SIGNALS == frozenset(crashes)
    here = [name for name in crashes if hasattr(signal, name)]       # Windows: SIGABRT, SIGSEGV, SIGILL, SIGFPE
    assert {"SIGABRT", "SIGSEGV", "SIGILL", "SIGFPE"} <= set(here)
    for name in here:
        code = -int(getattr(signal, name))
        assert (C.signal_name(code), C.crash_name(code), C.ended_by(code)) == (name, name, f"crashed ({name})")
    term = -int(signal.SIGTERM)
    assert [C.signal_name(c) for c in (term, 0, 3, -250, True, None, 1.5)] == \
        ["SIGTERM", None, None, "signal 250", None, None, None]
    assert [C.crash_name(c) for c in (term, -250, 0, 3, True, None)] == [None] * 6
    assert (C.ended_by(term), C.ended_by(-250)) == \
        ("was stopped from outside (SIGTERM)", "was stopped from outside (signal 250)")
    if hasattr(signal, "SIGKILL"):
        assert C.ended_by(-int(signal.SIGKILL)) == \
            "was killed (SIGKILL: by the system, short of memory, or from outside)"
    assert (C.ended_by(0), C.ended_by(1), C.ended_by(3)) == (None, None, None)


def test_how_a_child_process_ended_by_a_crash_on_windows():
    """Windows has no signals: a crash ends a process with the NTSTATUS of its exception (Popen gives it unsigned;
    signed, it is the same), past any POSIX exit status; anything else is an exit code (abort()'s is 3, which only
    the caller can tell from another 3)."""
    assert C.crash_name(0xC0000005) == C.crash_name(-1073741819) == "0xC0000005, access violation"
    assert C.crash_name(0xC0000409) == "0xC0000409, fail-fast, as abort() can end"
    assert set(C.WINDOWS_CRASHES) == {0xC0000005, 0xC000001D, 0xC0000094, 0xC00000FD, 0xC0000374, 0xC0000409,
                                      0x80000003}
    assert [C.crash_name(c) for c in (3, 1, 0, 0xC0000135, 0xFFFFFFFF)] == [None] * 5     # 0xC0000135: a DLL missing
    assert C.ended_by(0xC00000FD) == "crashed (0xC00000FD, stack overflow)"
    assert [C.ended_by(c) for c in (3, 0xC0000135, 0xFFFFFFFF)] == [None] * 3


def test_an_abort_on_windows_is_read_in_the_output(monkeypatch):
    """Windows: abort() ends a process with exit 3, after faulthandler's dump (its SIGABRT handler); an exit 3
    without one is the process's own (transcribe.py's environment that does not load). Not on POSIX, where an
    abort is SIGABRT; crash_name's crashes everywhere."""
    import signal
    dump = "[10:00:00] loading\nFatal Python error: Aborted\n\nThread 0x1:\n"
    monkeypatch.setattr(C, "WINDOWS", True)
    assert C.crash_of(3, dump) == C.crash_of(3, dump.splitlines()) == "exit 3, an abort"
    assert C.crash_of(3, "  Windows fatal exception: code 0xc0000005") == "exit 3, an abort"
    assert [C.crash_of(3, out) for out in ("ERROR: the WhisperX environment does not load", "", None, [])] == [None] * 4
    assert (C.crash_of(1, dump), C.crash_of(0xC0000005, None)) == (None, "0xC0000005, access violation")
    assert C.ended_by(3, C.crash_of(3, dump)) == "crashed (exit 3, an abort)" and C.ended_by(3) is None
    monkeypatch.setattr(C, "WINDOWS", False)
    assert C.crash_of(3, dump) is None and C.crash_of(-int(signal.SIGSEGV), None) == "SIGSEGV"


def test_what_a_crashed_process_said_before_its_dump():
    """faulthandler's dump (its first line, then the stacks) is cut; what the process logged before it stays."""
    log = ["[10:00:00] loading", "[10:00:05] block 1/2", "Fatal Python error: Segmentation fault", "",
           "Current thread 0x00007f (most recent call first):", '  File "transcribe.py", line 900 in align_words']
    assert C.before_crash_dump(log) == log[:2]
    win = ["block 1/2", "Windows fatal exception: access violation", "", "Current thread 0x1 (most recent call first):"]
    assert C.before_crash_dump(win) == ["block 1/2"]
    assert C.before_crash_dump(log[:2]) == log[:2] and C.before_crash_dump([]) == []
    twice = ["a", "Windows fatal exception: code 0xc0000139", "b", "Fatal Python error: Aborted", "  File x"]
    assert C.before_crash_dump(twice) == twice[:3]                    # the last dump's: an earlier one went on
