"""va.discover: input expansion and the strict same-basename VTT rule, on tricky names created in
tmp_path (NFD, ’, double spaces, [KPI], the Teams name mismatch)."""
import os
import shutil
import subprocess
import types
import unicodedata
from pathlib import Path

import pytest

from va import discover as D

NFD = lambda s: unicodedata.normalize("NFD", s)  # noqa: E731
NFC = lambda s: unicodedata.normalize("NFC", s)  # noqa: E731
# A recording of a Teams set to Portuguese, whose suffix is "Gravação de Reunião" ("Meeting Recording"): its accents
# make the NFD name on disk; the ’ is for the quote folding and the PowerShell quoting.
TEAMS = "QA review - Lesson plan for the QA’s-20260303_140517-Gravação de Reunião"
KPI_VIDEO = "KPI Indicator-20260415_101233-Meeting Recording"


def touch(p: Path, data: bytes = b"x") -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


@pytest.fixture
def tree(tmp_path):
    base = tmp_path / "team  meetings" / "QA"
    v1 = touch(base / (NFD(TEAMS) + ".mp4"))
    t1 = touch(base / (NFD(TEAMS) + ".vtt"))
    kpi = tmp_path / "[KPI] Résumés"
    v2 = touch(kpi / f"{KPI_VIDEO}.mp4")
    c2 = touch(kpi / "KPI Indicator.vtt")
    v3 = touch(kpi / "[KPI] Résumé tips.mov")
    t3 = touch(kpi / "[kpi] RÉSUMÉ tips.VTT")          # another case, of accented letters too
    touch(kpi / "notes.txt")
    sub = touch(kpi / "sub" / "inside.mp4")
    return {"root": tmp_path, "base": base, "kpi": kpi, "v1": v1, "t1": t1, "v2": v2, "c2": c2, "v3": v3, "t3": t3, "sub": sub}


# --- expand_inputs ------------------------------------------------------------------------------

def test_expand_literal_file_and_nfc_input_for_nfd_name(tree):
    vids, problems = D.expand_inputs([str(tree["v1"])])
    assert vids == [tree["v1"]] and problems == []
    nfc = tree["base"] / (NFC(TEAMS) + ".mp4")   # not there on NTFS and ext4; APFS opens the file under this name too
    assert nfc.name != tree["v1"].name
    vids, problems = D.expand_inputs([str(nfc)])
    assert vids == [tree["v1"]] and vids[0].name == tree["v1"].name  # on-disk (NFD) name kept
    assert problems == []


def test_expand_double_space_typed_as_one_and_straight_quote(tree):
    typed = tree["root"] / "team meetings" / "QA" / (TEAMS.replace("’", "'") + ".mp4")
    vids, problems = D.expand_inputs([str(typed)])
    assert vids == [tree["v1"]] and problems == []


def test_expand_folder_non_recursive_sorted_and_recursive(tree):
    vids, problems = D.expand_inputs([str(tree["kpi"])])
    assert problems == []
    assert [v.name for v in vids] == ["[KPI] Résumé tips.mov", f"{KPI_VIDEO}.mp4"]  # NFC.casefold order
    vids, _ = D.expand_inputs([str(tree["kpi"])], recursive=True)
    assert tree["sub"] in vids and len(vids) == 3


def test_expand_brackets_are_literal_and_quotes_are_stripped(tree):
    folder = f'"{tree["kpi"]}"'
    vids, problems = D.expand_inputs([folder])
    assert len(vids) == 2 and problems == []
    vids, problems = D.expand_inputs([str(tree["kpi"] / "[KPI] Résumé tips.mov")])
    assert vids == [tree["v3"]]


def test_expand_glob_selects_videos_only(tree):
    vids, problems = D.expand_inputs([str(tree["kpi"] / "*")])
    assert [v.suffix for v in vids] == [".mov", ".mp4"] and problems == []
    vids, problems = D.expand_inputs([str(tree["base"] / "QA review*140517*.mp4")])
    assert vids == [tree["v1"]]
    vids, problems = D.expand_inputs([str(tree["kpi"] / "*.webm")])
    assert vids == [] and problems == [{"input": str(tree["kpi"] / "*.webm"), "reason": "not_found"}]


def test_expand_problems_and_dedup(tree, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    entries = [str(tree["v2"]), str(tree["kpi"]), str(tmp_path / "missing.mp4"), str(empty), "  "]
    vids, problems = D.expand_inputs(entries)
    assert vids == [tree["v2"], tree["v3"]]  # v2 listed twice (file and folder): kept once, at its first position
    assert [p["reason"] for p in problems] == ["not_found", "folder_without_videos"]


def test_is_video_name():
    assert D.is_video_name("a.MP4") and D.is_video_name("b.webm") and D.is_video_name("c.mkv")
    assert not D.is_video_name("a.vtt") and not D.is_video_name("mp4")


def test_has_backslash_only_outside_windows():
    """macOS and Linux take a backslash in a name; the skill writes every path with "/" only and cannot
    name such a file. On Windows the backslash is a separator: nothing is refused there."""
    assert D.has_backslash("/home/ana/videos/lesson\\part1.mp4", posix=True)
    assert D.has_backslash("/home/ana/class\\b/lesson.mp4", posix=True)           # also in a folder above
    assert not D.has_backslash("/home/ana/videos/lesson part1.mp4", posix=True)
    assert not D.has_backslash("C:\\Users\\ana\\Videos\\lesson.mp4", posix=False)
    assert D.has_backslash("lesson\\part1.mp4") == (os.name != "nt")              # default: this system


@pytest.mark.skipif(os.name == "nt", reason="on Windows a backslash is a path separator: no name can have one")
def test_expand_refuses_a_backslash_in_the_path(tmp_path):
    good = touch(tmp_path / "lessons" / "lesson.mp4")
    bad = touch(tmp_path / "lessons" / "lesson\\part1.mp4")
    deep = touch(tmp_path / "class\\b" / "lesson.mp4")
    vids, problems = D.expand_inputs([str(tmp_path / "lessons"), str(bad), str(deep)])
    assert vids == [good]                                    # the others are reported, never renamed or rewritten
    assert problems == [{"input": str(bad), "reason": "backslash"}, {"input": str(deep), "reason": "backslash"}]
    vids, problems = D.expand_inputs([str(tmp_path / "lessons" / "*.mp4")])
    assert vids == [good] and problems == [{"input": str(bad), "reason": "backslash"}]
    vids, problems = D.expand_inputs([str(tmp_path / "class\\b")])
    assert vids == [] and problems == [{"input": str(deep), "reason": "backslash"}]
    vids, problems = D.expand_inputs([str(bad)], posix=False)   # the rule of Windows: nothing is refused
    assert vids == [bad] and problems == []


# --- metadata files of macOS, folders the system refuses to read, one file reached twice ------------

APPLEDOUBLE = b"\x00\x05\x16\x07\x00\x02\x00\x00Mac OS X        "   # how a "._<name>" file starts


def refuse_listing(monkeypatch, folder: Path) -> None:
    """From here on the system refuses to list ``folder``, and still lets its files be examined and opened
    by name: what the privacy protection of macOS does to an app that was not allowed there, and what a
    folder without the read permission does on any system."""
    real = os.scandir

    def scandir(path="."):
        if str(path) == str(folder):
            raise PermissionError(1, "Operation not permitted")   # EPERM, in the words of macOS
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)


def test_appledouble_files_are_not_videos(tmp_path):
    """macOS writes "._<name>" next to each file it copies to an exFAT, FAT or network disk: metadata under
    the name and the extension of the real file. A folder and a wildcard give the real videos only."""
    folder = tmp_path / "external disk"
    video = touch(folder / "lesson.mp4")
    touch(folder / "lesson.vtt")
    touch(folder / "._lesson.mp4", APPLEDOUBLE)
    touch(folder / "._lesson.vtt", APPLEDOUBLE)
    touch(folder / "__MACOSX" / "._other.mp4", APPLEDOUBLE)
    assert D.expand_inputs([str(folder)]) == ([video], [])
    assert D.expand_inputs([str(folder)], recursive=True) == ([video], [])
    assert D.expand_inputs([str(folder / "*.mp4")]) == ([video], [])
    assert D.expand_inputs([str(folder / "*")]) == ([video], [])
    only = tmp_path / "metadata only"
    touch(only / "._lesson.mp4", APPLEDOUBLE)
    vids, problems = D.expand_inputs([str(only), str(only / "*.mp4")])
    assert vids == [] and [p["reason"] for p in problems] == ["folder_without_videos", "not_found"]


def test_a_folder_the_system_refuses_to_list_is_not_an_empty_folder(tmp_path, monkeypatch):
    """It was "folder without videos", or "nothing at this path", and the person was asked to check a path
    that was right. The file itself, given by its name, needs no listing."""
    folder = tmp_path / "Downloads"
    video = touch(folder / "lesson.mp4")
    refuse_listing(monkeypatch, folder)
    for entry in (folder, folder / "*.mp4", folder / "another lesson.mp4"):
        assert D.expand_inputs([str(entry)]) == ([], [{"input": str(entry), "reason": "permission_denied",
                                                       "path": str(folder), "error": "Operation not permitted"}])
    assert D.expand_inputs([str(video)]) == ([video], [])


def test_a_folder_that_a_wildcard_or_recursive_selected_may_refuse(tmp_path, monkeypatch):
    """The system folders at the root of a disk always refuse. A folder that the person did not name is
    skipped: what the others hold is found, and nothing found is still "not found"."""
    disk = tmp_path / "disk"
    video = touch(disk / "lessons" / "lesson.mp4")
    system = disk / "System Volume Information"
    touch(system / "other.mp4")
    refuse_listing(monkeypatch, system)
    assert D.expand_inputs([str(disk)], recursive=True) == ([video], [])
    assert D.expand_inputs([str(disk / "*" / "*.mp4")]) == ([video], [])
    entry = str(disk / "*" / "*.webm")
    assert D.expand_inputs([entry]) == ([], [{"input": entry, "reason": "not_found"}])


@pytest.fixture
def chmod():
    """``folder.chmod(mode)``, undone at the end of the test (the temporary folder has to be removable)."""
    done = []

    def apply(folder: Path, mode: int) -> None:
        done.append((folder, folder.stat().st_mode & 0o777))
        folder.chmod(mode)

    yield apply
    for folder, mode in reversed(done):
        folder.chmod(mode)


def test_folders_without_permission_for_real(tmp_path, chmod):
    """The same with the permissions of the system, in the three ways a folder refuses: it gives nothing
    (---), it lists the names and keeps the files (r--), it gives each file by its name and keeps the
    list (--x)."""
    closed, listed, blind = tmp_path / "closed", tmp_path / "list only", tmp_path / "open only"
    for folder in (closed, listed, blind):
        touch(folder / "lesson.mp4")
        touch(folder / "lesson.vtt")
        touch(folder / "no subtitles.mp4")
    chmod(closed, 0o000)
    try:
        os.scandir(closed).close()
    except PermissionError:
        pass
    else:
        pytest.skip("Windows has no permission bits on folders: one without the read permission is listed all the "
                    "same" if os.name == "nt" else "run as root, which reads every folder whatever its permission bits")
    chmod(listed, 0o400)
    chmod(blind, 0o100)

    def refused(entry: Path) -> list:
        vids, problems = D.expand_inputs([str(entry)])
        return [vids, [(p["reason"], p.get("path")) for p in problems]]

    for folder in (closed, listed):
        for entry in (folder, folder / "*.mp4", folder / "lesson.mp4"):
            assert refused(entry) == [[], [("permission_denied", str(folder))]], entry
    assert refused(blind) == [[], [("permission_denied", str(blind))]]
    assert D.expand_inputs([str(blind / "lesson.mp4")]) == ([blind / "lesson.mp4"], [])   # by its name: no listing
    assert D.find_vtt(blind / "lesson.mp4") == blind / "lesson.vtt"
    with pytest.raises(PermissionError) as exc:
        D.find_vtt(blind / "no subtitles.mp4")
    assert exc.value.filename == str(blind)


def test_names_that_differ_only_in_case_are_two_videos(tmp_path):
    """Linux: Lesson.mp4 and lesson.mp4 are two files, and they became one video (which of the two depended on
    the order of the listing). What repeats a video is the file on disk, not its name without case."""
    upper = touch(tmp_path / "Lesson.mp4", b"the recording")
    if (tmp_path / "lesson.mp4").exists():
        pytest.skip("this file system does not tell Lesson.mp4 from lesson.mp4 (Windows, macOS): one file, one video")
    lower = touch(tmp_path / "lesson.mp4", b"an edited cut")
    upper_vtt, lower_vtt = touch(tmp_path / "Lesson.vtt"), touch(tmp_path / "lesson.vtt")
    assert D.expand_inputs([str(tmp_path)]) == ([upper, lower], [])              # capitals first, in every listing
    assert D.expand_inputs([str(tmp_path / "*.mp4")]) == ([upper, lower], [])
    assert D.expand_inputs([str(lower), str(upper), str(lower)]) == ([lower, upper], [])
    assert D.match_vtts([upper, lower])[0] == [(upper, upper_vtt), (lower, lower_vtt)]


def test_one_file_reached_twice_is_one_video(tmp_path):
    """Listed again, typed in another case, found again in its folder: once, at its first position."""
    folder = tmp_path / "lessons"
    video, other = touch(folder / "Lesson 1.mp4"), touch(folder / "Lesson 2.mp4")
    entries = [str(video), str(folder / "LESSON 1.MP4"), str(folder), str(folder / "*.mp4"), str(video)]
    assert D.expand_inputs(entries) == ([video, other], [])


def test_a_hard_link_to_a_video_is_the_same_video(tmp_path):
    video = touch(tmp_path / "lesson.mp4")
    try:
        os.link(video, tmp_path / "other name.mp4")
    except (OSError, NotImplementedError):
        pytest.skip("this file system has no hard links")
    assert D.expand_inputs([str(tmp_path)]) == ([video], [])


def test_without_an_inode_the_path_tells_the_videos_apart(tmp_path, monkeypatch):
    """Where the system gives no inode (0 for every file, on some network shares), the identity is the
    normalised path: two videos are not taken for one, and a path listed twice still counts once."""
    first, second = touch(tmp_path / "a.mp4"), touch(tmp_path / "b.mp4")
    real = os.stat

    class NoInode:
        st_ino = 0

        def __init__(self, st):
            self._st = st

        def __getattr__(self, name):
            return getattr(self._st, name)

    monkeypatch.setattr(os, "stat", lambda *args, **kwargs: NoInode(real(*args, **kwargs)))
    assert D.expand_inputs([str(first), str(tmp_path), str(first)]) == ([first, second], [])


# --- find_vtt -----------------------------------------------------------------------------------

def test_find_vtt_exact_nfc_casefold(tree):
    assert D.find_vtt(tree["v1"]) == tree["t1"]
    assert D.find_vtt(tree["v3"]) == tree["t3"]      # case of stem and extension ignored
    assert D.find_vtt(tree["v2"]) is None            # Teams name mismatch: strict rule


def test_find_vtt_nfc_video_nfd_subtitle(tmp_path):
    v = touch(tmp_path / (NFC("Café ’x’") + ".mp4"))       # accents: NFC against NFD, and their case
    t = touch(tmp_path / (NFD("CAFÉ ’X’") + ".vtt"))
    assert D.find_vtt(v) == t


def test_find_vtt_prefers_byte_identical_stem(tmp_path):
    """NTFS and ext4 do not normalize: an NFC and an NFD copy of the same name can coexist, and the one spelled
    like the video wins. On APFS the two names are one file, and that file is the subtitle."""
    v = touch(tmp_path / (NFD("Café") + ".mp4"))
    touch(tmp_path / (NFC("Café") + ".vtt"))
    exact = touch(tmp_path / (NFD("Café") + ".vtt"))
    listed = sorted(p.name for p in tmp_path.glob("*.vtt"))
    if len(listed) == 2:
        assert D.find_vtt(v) == exact and D.find_vtt(v).name == exact.name
    else:   # the second name opened the first file
        assert len(listed) == 1 and D.find_vtt(v) == tmp_path / listed[0]


def test_find_vtt_prefers_byte_identical_stem_in_any_listing(tmp_path, monkeypatch):
    """The same rule where the file system cannot hold both names (APFS): the folder listing is replaced by one
    that has them, in both orders."""
    names = [NFC("Café") + ".vtt", NFD("Café") + ".vtt", NFD("Café") + ".mp4", "other.vtt"]
    for order in (names, names[::-1]):
        entries = [types.SimpleNamespace(name=n, path=str(tmp_path / n), is_file=lambda: True) for n in order]
        monkeypatch.setattr(D, "_scan", lambda folder, entries=entries: entries)
        assert D.find_vtt(tmp_path / (NFD("Café") + ".mp4")).name == NFD("Café") + ".vtt"
        assert D.find_vtt(tmp_path / (NFC("Café") + ".mp4")).name == NFC("Café") + ".vtt"


def test_appledouble_files_are_not_subtitles(tmp_path):
    """The file "._lesson.vtt" is the metadata of lesson.vtt, not subtitles: it pairs with no video and is no
    candidate (as one, it brought the suggestion to rename the real subtitles to the name of a metadata file)."""
    folder = tmp_path / "external disk"
    video, vtt = touch(folder / "lesson.mp4"), touch(folder / "lesson.vtt")
    ghost = touch(folder / "._lesson.mp4", APPLEDOUBLE)
    touch(folder / "._lesson.vtt", APPLEDOUBLE)
    other = touch(folder / "lesson 2.mp4")
    touch(folder / "._lesson 2.vtt", APPLEDOUBLE)
    assert D.find_vtt(video) == vtt
    assert D.find_vtt(ghost) is None and D.find_vtt(other) is None
    assert [c["name"] for c in D.vtt_candidates(other)] == ["lesson.vtt"]
    pairs, skipped, missing = D.match_vtts([video, other])
    assert pairs == [(video, vtt)] and [[c["path"] for c in m["candidates"]] for m in missing] == [[vtt]]


def test_find_vtt_tries_the_name_of_the_video_before_listing_the_folder(tmp_path, monkeypatch):
    """A folder that lets its files be read and refuses to be listed: the subtitles are there, under the
    expected name, and were reported as absent (the video went on to be transcribed, or stopped the run).
    Without subtitles under that name nobody knows what the folder holds: an error, not "no subtitles"."""
    folder = tmp_path / "Downloads"
    video, vtt = touch(folder / "lesson.mp4"), touch(folder / "lesson.vtt")
    lone = touch(folder / "no subtitles.mp4")
    refuse_listing(monkeypatch, folder)
    assert D.find_vtt(video) == vtt
    assert D.match_vtts([video]) == ([(video, vtt)], [], [])
    for look in (lambda: D.find_vtt(lone), lambda: D.vtt_candidates(lone), lambda: D.match_vtts([video, lone]),
                 lambda: D.match_vtts([lone], skip_missing=True)):
        with pytest.raises(PermissionError) as exc:
            look()
        assert exc.value.filename == str(folder) and exc.value.strerror == "Operation not permitted"
    assert D.match_vtts([lone], explicit_vtt=vtt) == ([(lone, vtt)], [], [])   # --vtt: there is nothing to look for

    def no_open(path, *args, **kwargs):
        raise PermissionError(1, "Operation not permitted", str(path))

    monkeypatch.setattr(D, "open", no_open, raising=False)   # macOS: the file is seen, and reading it is refused
    with pytest.raises(PermissionError) as exc:
        D.find_vtt(video)
    assert exc.value.filename == str(folder)


def test_find_vtt_trusts_the_name_when_the_listing_leaves_it_out(tmp_path, monkeypatch):
    """The listing decides when it works (it has the name as stored on disk), but a listing without the file
    that is there under the expected name does not make the subtitles absent."""
    video, vtt = touch(tmp_path / "lesson.mp4"), touch(tmp_path / "lesson.vtt")
    lone = touch(tmp_path / "no subtitles.mp4")

    class Nothing:
        def __enter__(self):
            return iter(())

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(os, "scandir", lambda path=".": Nothing())
    assert D.find_vtt(video) == vtt and D.find_vtt(lone) is None


# --- candidates and suggestion --------------------------------------------------------------------

def test_candidates_teams_prefix(tree):
    cands = D.vtt_candidates(tree["v2"])
    assert cands and cands[0]["path"] == tree["c2"] and cands[0]["reason"] == "prefix"


def test_candidates_language_suffix_similar_and_unrelated(tmp_path):
    v = touch(tmp_path / "final_project_meeting.mp4")
    lang = touch(tmp_path / "final_project_meeting.en.vtt")
    sim = touch(tmp_path / "final_projject_meeting.vtt")
    touch(tmp_path / "something else.vtt")
    cands = D.vtt_candidates(v)
    assert [c["path"] for c in cands] == [lang, sim]
    assert [c["reason"] for c in cands] == ["starts_with_video", "similar"]
    assert D.vtt_candidates(touch(tmp_path / "zzz.mp4")) == []


def test_candidates_limit_and_order(tmp_path):
    v = touch(tmp_path / "abc def ghi jkl.mp4")
    for stem in ("abc", "abc def", "abc def ghi", "abc def ghi jk", "abc def ghi jkx", "abc def ghi jkly"):
        touch(tmp_path / f"{stem}.vtt")
    cands = D.vtt_candidates(v)
    assert len(cands) == D.MAX_CANDIDATES
    assert cands[0]["name"] == "abc def ghi jk.vtt"  # longest prefix first


@pytest.mark.parametrize("text, expected", [
    ("plain", "'plain'"),
    ("it's", "'it''s'"),
    ("QA’s", "'QA’’s'"),
    ("‘quoted’", "'‘‘quoted’’'"),
    ("[KPI] $x `y`", "'[KPI] $x `y`'"),
    ("‚b‛", "'‚‚b‛‛'"),
])
def test_ps_quote(text, expected):
    assert D.ps_quote(text) == expected


def test_rename_suggestion_format(tree):
    """PowerShell on Windows (only the name changes), mv on macOS and Linux (to the video's name, in its folder).
    ``posix`` asks for one of them on any system; the paths are the ones of the system the test runs on."""
    vtt, video = tree["c2"], tree["v2"]
    powershell = f"Rename-Item -LiteralPath '{os.path.normpath(str(vtt))}' -NewName '{KPI_VIDEO}.vtt'"
    mv = f"mv -n '{vtt}' '{tree['kpi'] / (KPI_VIDEO + '.vtt')}'"
    assert D.rename_suggestion(vtt, video, posix=False) == powershell
    assert D.rename_suggestion(vtt, video, posix=True) == mv
    assert D.rename_suggestion(vtt, video) == (powershell if os.name == "nt" else mv)   # the shell of this system
    if os.name == "nt":   # PowerShell gets the separators of Windows, also for a path written with "/"
        s = D.rename_suggestion(vtt.as_posix(), video)
        assert s == powershell
        assert "\\" in s and "/" not in s.split("-LiteralPath", 1)[1].split("-NewName")[0].replace("//", "")


def test_rename_suggestion_doubles_curly_quotes(tmp_path):
    """PowerShell: a ’ closes a single-quoted string too, so it is doubled. In sh it is an ordinary character."""
    v = touch(tmp_path / f"{TEAMS}.mp4")
    c = touch(tmp_path / "QA review - Lesson plan for the QA’s.vtt")
    s = D.rename_suggestion(c, v, posix=False)
    assert "QA’’s.vtt'" in s and "QA’’s-20260303_140517" in s
    s = D.rename_suggestion(c, v, posix=True)
    assert s == f"mv -n '{c}' '{tmp_path / (TEAMS + '.vtt')}'" and "’’" not in s


def test_rename_suggestion_on_macos(tmp_path):
    """macOS: mv -n (never overwrites) to the video's name in its folder; a ' closes and reopens the quotes."""
    v = touch(tmp_path / "Ana's meeting-20260415_101233-Meeting Recording.mp4")
    c = touch(tmp_path / "Ana's meeting.vtt")
    s = D.rename_suggestion(c, v, posix=True)
    new = tmp_path / (v.stem + ".vtt")
    assert s == f"mv -n {D.sh_quote(str(c))} {D.sh_quote(str(new))}" and "Ana'\\''s meeting-2026" in s
    assert D.sh_quote("Ana's") == "'Ana'\\''s'"
    assert D.rename_suggestion(c, v, posix=False).startswith("Rename-Item -LiteralPath '")


def _powershell():
    for exe in ("pwsh", "powershell"):
        path = shutil.which(exe)
        if path:
            return path
    return None


@pytest.mark.skipif(os.name != "nt" or _powershell() is None, reason="needs PowerShell on Windows")
def test_rename_suggestion_runs_in_powershell(tmp_path):
    """The suggested command really renames the file (quotes, ’, brackets, double spaces)."""
    folder = tmp_path / "[KPI] double  space"
    v = touch(folder / f"{TEAMS}.mp4")
    c = touch(folder / "QA review - Lesson plan for the QA’s.vtt")
    cmd = D.rename_suggestion(c, v)
    r = subprocess.run([_powershell(), "-NoProfile", "-NonInteractive", "-Command", cmd], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=120)
    assert r.returncode == 0, r.stderr
    assert D.find_vtt(v) is not None and not c.exists()


# --- match_vtts and the error detail ----------------------------------------------------------------

def test_match_vtts_missing_skip_and_explicit(tree):
    pairs, skipped, missing = D.match_vtts([tree["v1"], tree["v2"]])
    assert pairs == [(tree["v1"], tree["t1"])] and skipped == []
    assert len(missing) == 1 and missing[0]["video"] == tree["v2"]
    assert missing[0]["candidates"][0]["path"] == tree["c2"]
    # the command of the shell of this system
    assert missing[0]["suggestion"] == D.rename_suggestion(tree["c2"], tree["v2"], posix=os.name != "nt")
    assert missing[0]["suggestion"].startswith("Rename-Item -LiteralPath '" if os.name == "nt" else "mv -n '")
    pairs, skipped, missing = D.match_vtts([tree["v1"], tree["v2"]], skip_missing=True)
    assert pairs == [(tree["v1"], tree["t1"])] and skipped == [tree["v2"]] and missing == []
    pairs, skipped, missing = D.match_vtts([tree["v2"]], explicit_vtt=tree["c2"])
    assert pairs == [(tree["v2"], tree["c2"])] and not skipped and not missing


def test_missing_vtt_detail(tree, tmp_path):
    lone = touch(tmp_path / "unpaired" / "xyz.mp4")
    _, _, missing = D.match_vtts([tree["v2"], lone])
    detail = D.missing_vtt_detail(missing, allow_vtt_flag=False)
    assert detail.startswith("No .vtt subtitles with the same name for 2 videos")
    assert "KPI Indicator.vtt (prefix of the video name)" in detail
    if os.name == "nt":
        assert "\n  suggestion (PowerShell): Rename-Item -LiteralPath '" in detail
        assert f"-NewName '{KPI_VIDEO}.vtt'\n" in detail
    else:
        assert f"\n  suggestion (Terminal): mv -n '{tree['c2']}' '{tree['kpi'] / (KPI_VIDEO + '.vtt')}'\n" in detail
    assert "no similar .vtt in the folder" in detail
    assert "--skip-missing" in detail and "--vtt" not in detail
    assert "--vtt" in D.missing_vtt_detail(missing[:1], allow_vtt_flag=True)
    # each command under the name of its shell, on any system
    for posix, shell in ((False, "PowerShell"), (True, "Terminal")):
        command = D.rename_suggestion(tree["c2"], tree["v2"], posix=posix)
        text = D.missing_vtt_detail([{**missing[0], "suggestion": command}], allow_vtt_flag=False)
        assert f"\n  suggestion ({shell}): {command}\n" in text
