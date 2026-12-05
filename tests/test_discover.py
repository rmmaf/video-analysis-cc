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
TEAMS = "Resenha - Plano de Aulas dos QA’s-20260303_140517-Gravação de Reunião"
KPI_VIDEO = "Indicador KPI-20260415_101233-Gravação de Reunião"


def touch(p: Path, data: bytes = b"x") -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


@pytest.fixture
def tree(tmp_path):
    base = tmp_path / "workfolder  shared" / "3.QA"
    v1 = touch(base / (NFD(TEAMS) + ".mp4"))
    t1 = touch(base / (NFD(TEAMS) + ".vtt"))
    kpi = tmp_path / "[KPI] Conclusão"
    v2 = touch(kpi / f"{KPI_VIDEO}.mp4")
    c2 = touch(kpi / "Indicador KPI.vtt")
    v3 = touch(kpi / "[KPI] Tira dúvidas.mov")
    t3 = touch(kpi / "[kpi] tira DÚVIDAS.VTT")
    touch(kpi / "notas.txt")
    sub = touch(kpi / "sub" / "dentro.mp4")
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
    typed = tree["root"] / "workfolder shared" / "3.QA" / (TEAMS.replace("’", "'") + ".mp4")
    vids, problems = D.expand_inputs([str(typed)])
    assert vids == [tree["v1"]] and problems == []


def test_expand_folder_non_recursive_sorted_and_recursive(tree):
    vids, problems = D.expand_inputs([str(tree["kpi"])])
    assert problems == []
    assert [v.name for v in vids] == ["[KPI] Tira dúvidas.mov", f"{KPI_VIDEO}.mp4"]  # NFC.casefold order
    vids, _ = D.expand_inputs([str(tree["kpi"])], recursive=True)
    assert tree["sub"] in vids and len(vids) == 3


def test_expand_brackets_are_literal_and_quotes_are_stripped(tree):
    folder = f'"{tree["kpi"]}"'
    vids, problems = D.expand_inputs([folder])
    assert len(vids) == 2 and problems == []
    vids, problems = D.expand_inputs([str(tree["kpi"] / "[KPI] Tira dúvidas.mov")])
    assert vids == [tree["v3"]]


def test_expand_glob_selects_videos_only(tree):
    vids, problems = D.expand_inputs([str(tree["kpi"] / "*")])
    assert [v.suffix for v in vids] == [".mov", ".mp4"] and problems == []
    vids, problems = D.expand_inputs([str(tree["base"] / "Resenha*140517*.mp4")])
    assert vids == [tree["v1"]]
    vids, problems = D.expand_inputs([str(tree["kpi"] / "*.webm")])
    assert vids == [] and problems == [{"input": str(tree["kpi"] / "*.webm"), "reason": "not_found"}]


def test_expand_problems_and_dedup(tree, tmp_path):
    empty = tmp_path / "vazia"
    empty.mkdir()
    entries = [str(tree["v2"]), str(tree["kpi"]), str(tmp_path / "nao existe.mp4"), str(empty), "  "]
    vids, problems = D.expand_inputs(entries)
    assert vids == [tree["v2"], tree["v3"]]  # v2 listed twice (file and folder): kept once, at its first position
    assert [p["reason"] for p in problems] == ["not_found", "folder_without_videos"]


def test_is_video_name():
    assert D.is_video_name("a.MP4") and D.is_video_name("b.webm") and D.is_video_name("c.mkv")
    assert not D.is_video_name("a.vtt") and not D.is_video_name("mp4")


def test_has_backslash_only_outside_windows():
    """macOS and Linux take a backslash in a name; the skill writes every path with "/" only and cannot
    name such a file. On Windows the backslash is a separator: nothing is refused there."""
    assert D.has_backslash("/home/ana/videos/aula\\parte1.mp4", posix=True)
    assert D.has_backslash("/home/ana/turma\\b/aula.mp4", posix=True)             # also in a folder above
    assert not D.has_backslash("/home/ana/videos/aula parte1.mp4", posix=True)
    assert not D.has_backslash("C:\\Users\\ana\\Videos\\aula.mp4", posix=False)
    assert D.has_backslash("aula\\parte1.mp4") == (os.name != "nt")               # default: this system


@pytest.mark.skipif(os.name == "nt", reason="on Windows a backslash is a path separator: no name can have one")
def test_expand_refuses_a_backslash_in_the_path(tmp_path):
    good = touch(tmp_path / "aulas" / "aula.mp4")
    bad = touch(tmp_path / "aulas" / "aula\\parte1.mp4")
    deep = touch(tmp_path / "turma\\b" / "aula.mp4")
    vids, problems = D.expand_inputs([str(tmp_path / "aulas"), str(bad), str(deep)])
    assert vids == [good]                                    # the others are reported, never renamed or rewritten
    assert problems == [{"input": str(bad), "reason": "backslash"}, {"input": str(deep), "reason": "backslash"}]
    vids, problems = D.expand_inputs([str(tmp_path / "aulas" / "*.mp4")])
    assert vids == [good] and problems == [{"input": str(bad), "reason": "backslash"}]
    vids, problems = D.expand_inputs([str(tmp_path / "turma\\b")])
    assert vids == [] and problems == [{"input": str(deep), "reason": "backslash"}]
    vids, problems = D.expand_inputs([str(bad)], posix=False)   # the rule of Windows: nothing is refused
    assert vids == [bad] and problems == []


# --- find_vtt -----------------------------------------------------------------------------------

def test_find_vtt_exact_nfc_casefold(tree):
    assert D.find_vtt(tree["v1"]) == tree["t1"]
    assert D.find_vtt(tree["v3"]) == tree["t3"]      # case of stem and extension ignored
    assert D.find_vtt(tree["v2"]) is None            # Teams name mismatch: strict rule


def test_find_vtt_nfc_video_nfd_subtitle(tmp_path):
    v = touch(tmp_path / (NFC("Gravação ’x’") + ".mp4"))
    t = touch(tmp_path / (NFD("GRAVAÇÃO ’X’") + ".vtt"))
    assert D.find_vtt(v) == t


def test_find_vtt_prefers_byte_identical_stem(tmp_path):
    """NTFS and ext4 do not normalize: an NFC and an NFD copy of the same name can coexist, and the one spelled
    like the video wins. On APFS the two names are one file, and that file is the subtitle."""
    v = touch(tmp_path / (NFD("Gravação") + ".mp4"))
    touch(tmp_path / (NFC("Gravação") + ".vtt"))
    exact = touch(tmp_path / (NFD("Gravação") + ".vtt"))
    listed = sorted(p.name for p in tmp_path.glob("*.vtt"))
    if len(listed) == 2:
        assert D.find_vtt(v) == exact and D.find_vtt(v).name == exact.name
    else:   # the second name opened the first file
        assert len(listed) == 1 and D.find_vtt(v) == tmp_path / listed[0]


def test_find_vtt_prefers_byte_identical_stem_in_any_listing(tmp_path, monkeypatch):
    """The same rule where the file system cannot hold both names (APFS): the folder listing is replaced by one
    that has them, in both orders."""
    names = [NFC("Gravação") + ".vtt", NFD("Gravação") + ".vtt", NFD("Gravação") + ".mp4", "outra.vtt"]
    for order in (names, names[::-1]):
        entries = [types.SimpleNamespace(name=n, path=str(tmp_path / n), is_file=lambda: True) for n in order]
        monkeypatch.setattr(D, "_scan", lambda folder, entries=entries: entries)
        assert D.find_vtt(tmp_path / (NFD("Gravação") + ".mp4")).name == NFD("Gravação") + ".vtt"
        assert D.find_vtt(tmp_path / (NFC("Gravação") + ".mp4")).name == NFC("Gravação") + ".vtt"


# --- candidates and suggestion --------------------------------------------------------------------

def test_candidates_teams_prefix(tree):
    cands = D.vtt_candidates(tree["v2"])
    assert cands and cands[0]["path"] == tree["c2"] and cands[0]["reason"] == "prefix"


def test_candidates_language_suffix_similar_and_unrelated(tmp_path):
    v = touch(tmp_path / "reuniao_final_do_projeto.mp4")
    lang = touch(tmp_path / "reuniao_final_do_projeto.pt-BR.vtt")
    sim = touch(tmp_path / "reuniao_finall_do_projeto.vtt")
    touch(tmp_path / "outra coisa.vtt")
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
    ("‘citado’", "'‘‘citado’’'"),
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
    c = touch(tmp_path / "Resenha - Plano de Aulas dos QA’s.vtt")
    s = D.rename_suggestion(c, v, posix=False)
    assert "QA’’s.vtt'" in s and "QA’’s-20260303_140517" in s
    s = D.rename_suggestion(c, v, posix=True)
    assert s == f"mv -n '{c}' '{tmp_path / (TEAMS + '.vtt')}'" and "’’" not in s


def test_rename_suggestion_on_macos(tmp_path):
    """macOS: mv -n (never overwrites) to the video's name in its folder; a ' closes and reopens the quotes."""
    v = touch(tmp_path / "Reunião d'Ana-20260415_101233-Gravação de Reunião.mp4")
    c = touch(tmp_path / "Reunião d'Ana.vtt")
    s = D.rename_suggestion(c, v, posix=True)
    new = tmp_path / (v.stem + ".vtt")
    assert s == f"mv -n {D.sh_quote(str(c))} {D.sh_quote(str(new))}" and "d'\\''Ana-2026" in s
    assert D.sh_quote("d'Ana") == "'d'\\''Ana'"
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
    folder = tmp_path / "[KPI] pasta  dupla"
    v = touch(folder / f"{TEAMS}.mp4")
    c = touch(folder / "Resenha - Plano de Aulas dos QA’s.vtt")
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
    lone = touch(tmp_path / "sem par" / "xyz.mp4")
    _, _, missing = D.match_vtts([tree["v2"], lone])
    detail = D.missing_vtt_detail(missing, allow_vtt_flag=False)
    assert detail.startswith("No .vtt subtitles with the same name for 2 videos")
    assert "Indicador KPI.vtt (prefix of the video name)" in detail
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
