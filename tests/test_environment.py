"""va.environment: permission-rule coverage, settings merge with backup, agents and saved-workflow copies,
runtime checks.
Everything runs against temporary homes: the real ~/.claude is never read or written here."""
import importlib.util
import json
import ntpath
import os
import posixpath
import re
import stat
import subprocess
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from conftest import isolate_home
from va import environment as A
from va.common import as_posix

PLAN_RULES = [
    "Read(~/video-analysis/**)", "Edit(~/video-analysis/**)", "Write(~/video-analysis/**)",
    "Read(//c/Users/joana/video-analysis/**)", "Edit(//c/Users/joana/video-analysis/**)", "Write(//c/Users/joana/video-analysis/**)",
]


@pytest.fixture
def homes(tmp_path, monkeypatch):
    user = tmp_path / "user"
    chome, ws = user / ".claude", user / "video-analysis"
    chome.mkdir(parents=True)
    isolate_home(monkeypatch, user)
    monkeypatch.setenv(A.CLAUDE_HOME_ENV, str(chome))
    return user, chome, ws


# The rules of each system, checked on any system: va.environment reads paths through ``_ospath``, so ntpath
# gives the rules of Windows on Linux, and posixpath those of macOS and Linux on Windows. The user's folder
# and the central folder are made up; only settings.json is a real file.

@pytest.fixture
def windows(tmp_path, monkeypatch):
    monkeypatch.setattr(A, "_ospath", ntpath)
    chome = tmp_path / "claude"
    chome.mkdir()
    user = PureWindowsPath(r"C:\Users\joana")
    return user, chome, user / "video-analysis"


@pytest.fixture
def posix(tmp_path, monkeypatch):
    monkeypatch.setattr(A, "_ospath", posixpath)
    chome = tmp_path / "claude"
    chome.mkdir()
    user = PurePosixPath("/home/joana")
    return user, chome, user / "video-analysis"


def settings(chome: Path, allow=None, deny=None, ask=None, extra=None):
    perms = {}
    if allow is not None:
        perms["allow"] = allow
    if deny is not None:
        perms["deny"] = deny
    if ask is not None:
        perms["ask"] = ask
    data = {**(extra or {}), "permissions": perms}
    (chome / "settings.json").write_text(json.dumps(data, indent=2), encoding="utf-8")


def slash_form(p) -> str:
    """Claude Code's absolute spelling: //c/Users/x for C:\\Users\\x, //home/x for /home/x."""
    drive, rest = ntpath.splitdrive(str(p))
    rest = rest.replace("\\", "/").strip("/")
    return f"//{drive[0].lower()}/{rest}" if drive else f"//{rest}"


# --- homes --------------------------------------------------------------------------------------

def test_claude_home_precedence(tmp_path, monkeypatch):
    """--claude-home > VA_CLAUDE_HOME > CLAUDE_CONFIG_DIR, where Claude Code itself looks when it is set >
    ~/.claude."""
    isolate_home(monkeypatch, tmp_path / "u")
    assert A.claude_home() == tmp_path / "u" / ".claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    assert A.claude_home() == tmp_path / "config"
    monkeypatch.setenv(A.CLAUDE_HOME_ENV, f'"{tmp_path / "env"}"')
    assert A.claude_home() == tmp_path / "env"
    assert A.claude_home(tmp_path / "cli") == tmp_path / "cli"
    assert A.claude_home("  ") == tmp_path / "env"
    monkeypatch.setenv(A.CLAUDE_HOME_ENV, " ")                        # a blank variable does not count
    assert A.claude_home() == tmp_path / "config"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "")
    assert A.claude_home() == tmp_path / "u" / ".claude"


def test_user_home_is_the_one_of_the_system(tmp_path, monkeypatch):
    """Claude Code's ``~``: HOME on macOS and Linux, where a USERPROFILE (WSL can export the one of Windows)
    must not move the skill's folders; %USERPROFILE% on Windows, where a HOME (Git Bash sets one) must not."""
    user = isolate_home(monkeypatch, tmp_path / "user")
    monkeypatch.setenv("HOME" if os.name == "nt" else "USERPROFILE", str(tmp_path / "outro"))
    for name in (A.WHISPERX_ENV, A.DEEPFACE_ENV):
        monkeypatch.delenv(name, raising=False)
    assert A.user_home() == user and A.claude_home() == user / ".claude"
    assert A.whisperx_env_dir() == user / "whisperx-env" and A.deepface_env_dir() == user / "deepface-env"
    assert A.workspace_rules(user / "video-analysis")[:3] == PLAN_RULES[:3]


# --- rules ---------------------------------------------------------------------------------------

def test_workspace_rules_for_the_plan_path(windows):
    assert A.workspace_rules(r"C:\Users\joana\video-analysis", r"C:\Users\joana") == PLAN_RULES


def test_workspace_rules_outside_home(windows):
    user, chome, ws = windows
    rules = A.workspace_rules(r"D:\dados\va", r"C:\Users\joana")
    assert rules == ["Read(//d/dados/va/**)", "Edit(//d/dados/va/**)", "Write(//d/dados/va/**)"]
    settings(chome, allow=rules)
    assert A.permissions_status(r"D:\dados\va", chome, user)["ok"]
    assert A.workspace_rules(r"\\server\share\va", user) == []        # no rule can name a network path


def test_workspace_rules_on_macos_and_linux(posix):
    user, chome, ws = posix
    assert A.workspace_rules(ws, user) == PLAN_RULES[:3]              # under the home: one spelling
    assert A.workspace_rules("/Volumes/SSD/video-analysis", user) == [
        "Read(//Volumes/SSD/video-analysis/**)", "Edit(//Volumes/SSD/video-analysis/**)",
        "Write(//Volumes/SSD/video-analysis/**)"]
    assert A.workspace_rules("/home/joana-2/va", user) == [           # a neighbour of the home is outside it
        "Read(//home/joana-2/va/**)", "Edit(//home/joana-2/va/**)", "Write(//home/joana-2/va/**)"]
    assert A.workspace_rules("/", user) == []                         # never the whole disk


def test_permissions_outside_home_on_macos_and_linux(posix):
    """An external disk: the rules workspace_rules gives are the ones permissions_status accepts."""
    user, chome, ws = posix
    outside = "/Volumes/SSD/video-analysis"
    settings(chome, allow=A.workspace_rules(outside, user))
    st = A.permissions_status(outside, chome, user)
    assert st["ok"] and st["covered"]["Read"] == "Read(//Volumes/SSD/video-analysis/**)"
    assert st["detail"] == "Read, Edit and Write allowed for /Volumes/SSD/video-analysis"
    # the rules of the home do not reach it, and with one slash the path is not absolute
    settings(chome, allow=A.workspace_rules(ws, user) + ["Read(~/**)", "Edit(/Volumes/SSD/video-analysis/**)"])
    assert A.permissions_status(outside, chome, user)["missing"] == ["Read", "Edit", "Write"]
    settings(chome, allow=["Read(//Volumes/**)", "Edit(//Volumes/SSD/**)"], deny=["Edit(//Volumes/SSD/video-analysis/**)"])
    st = A.permissions_status(outside, chome, user)
    assert st["covered"]["Read"] == "Read(//Volumes/**)" and st["missing"] == []
    assert st["blocked"] == ["deny: Edit(//Volumes/SSD/video-analysis/**)"]
    settings(chome, allow=["Read(//d/va/**)", "Edit(//d/va/**)"])
    assert A.permissions_status("/d/va", chome, user)["ok"]           # a folder named d, not the drive D:


def test_rules_outside_home_are_accepted_on_this_system(homes, tmp_path):
    """The same round trip with real folders and the path rules of the system that runs the tests."""
    user, chome, ws = homes
    outside = tmp_path / "disco" / "va"
    rules = A.workspace_rules(outside)
    assert rules == [f"{t}({slash_form(outside)}/**)" for t in A.RULE_TOOLS]
    settings(chome, allow=rules)
    assert A.permissions_status(outside, chome)["ok"] and not A.permissions_status(ws, chome)["ok"]


def test_permissions_plan_rules_cover(homes):
    user, chome, ws = homes
    settings(chome, allow=A.workspace_rules(ws), extra={"enabledPlugins": {"x": True}})
    st = A.permissions_status(ws, chome)
    assert st["ok"] and st["missing"] == [] and st["blocked"] == []
    assert st["covered"]["Read"] == f"Read(~/{ws.name}/**)"


@pytest.mark.parametrize("make_allow, ok, missing", [
    (lambda ws: [f"Read(~/{ws.name}/**)", f"Edit(~/{ws.name}/**)", f"Write(~/{ws.name}/**)"], True, []),
    (lambda ws: [f"Read({slash_form(ws)}/**)", f"Edit({slash_form(ws)}/**)"], True, []),        # Edit covers Write
    (lambda ws: [f"Read({slash_form(ws).replace('//c/', '//C/')}/**)", f"Edit({slash_form(ws).upper()}/**)"], True, []),
    (lambda ws: [f"Read({slash_form(ws).replace('//c/', '//C:/')}/**)", f"Edit({as_posix(ws)}/**)"],
     False, ["Read", "Edit", "Write"]),                                                          # not Claude Code syntax
    (lambda ws: [f"Read({str(ws)}\\**)", "Edit(~\\video-analysis\\**)"], False, ["Read", "Edit", "Write"]),
    (lambda ws: ["Read(~/**)", "Edit(~/**)"], True, []),                                           # ancestor folder
    (lambda ws: ["Read", "Edit"], True, []),                                                       # bare tool names
    (lambda ws: [f"Read(~/{ws.name}/*)", f"Edit(~/{ws.name}/**)"], False, ["Read"]),               # one level only
    (lambda ws: [f"Read(~/{ws.name}/**)", f"Write(~/{ws.name}/**)"], False, ["Edit"]),             # Write does not cover Edit
    (lambda ws: [f"Read(~/outra/**)", "Edit(src/**)", "Bash(git *)"], False, ["Read", "Edit", "Write"]),
    (lambda ws: [f"Read(~/{ws.name[:5]}*/**)", f"Edit(~/{ws.name}/**)"], True, []),               # glob in the base
    (lambda ws: [], False, ["Read", "Edit", "Write"]),
    (lambda ws: ["Read(/**)", "Edit(/**)"], False, ["Read", "Edit", "Write"]),                     # the Claude folder, not the home
])
def test_permissions_coverage_variants(windows, make_allow, ok, missing):
    user, chome, ws = windows
    settings(chome, allow=make_allow(ws))
    st = A.permissions_status(ws, chome, user)
    assert st["ok"] is ok and st["missing"] == missing, st


@pytest.mark.parametrize("make_allow, ok, missing", [
    (lambda ws: [f"Read(~/{ws.name}/**)", f"Edit(~/{ws.name}/**)", f"Write(~/{ws.name}/**)"], True, []),
    (lambda ws: [f"Read({slash_form(ws)}/**)", f"Edit({slash_form(ws)}/**)"], True, []),         # //home/…: absolute
    (lambda ws: [f"Read({slash_form(ws).upper()}/**)", f"Edit({slash_form(ws)}/**)"], False, ["Read"]),   # the case counts
    (lambda ws: [f"Read({ws}/**)", f"Edit({ws}/**)"], False, ["Read", "Edit", "Write"]),         # /home/…: relative
    (lambda ws: ["Read(/**)", "Edit(/**)"], False, ["Read", "Edit", "Write"]),                     # the Claude folder, not the home
    (lambda ws: ["Read(~/**)", f"Edit({slash_form(ws.parent)}/**)"], True, []),                    # ancestor folders
    (lambda ws: ["Read(//**)", "Edit(//**)"], True, []),                                           # up to the root of the disk
    (lambda ws: [f"Read(//c{ws}/**)", f"Edit(//c{ws}/**)"], False, ["Read", "Edit", "Write"]),   # /c/home/…: no drives
])
def test_permissions_coverage_variants_on_macos_and_linux(posix, make_allow, ok, missing):
    user, chome, ws = posix
    settings(chome, allow=make_allow(ws))
    st = A.permissions_status(ws, chome, user)
    assert st["ok"] is ok and st["missing"] == missing, st


def test_single_slash_rules_are_relative_to_the_settings_file(homes):
    """With one slash a path starts at the folder of settings.json: Read(/**) in the user settings used to
    count as the whole user's home."""
    user, chome, ws = homes
    settings(chome, allow=["Read(/**)", "Edit(/**)"])
    assert A.permissions_status(ws, chome)["missing"] == ["Read", "Edit", "Write"]
    settings(chome, allow=["Read(/projetos/**)", "Edit(/projetos/**)"])
    assert A.permissions_status(chome / "projetos" / "va", chome)["ok"]
    assert A.permissions_status(user / "projetos" / "va", chome)["missing"] == ["Read", "Edit", "Write"]


def test_permissions_deny_and_ask_block(homes):
    user, chome, ws = homes
    settings(chome, allow=A.workspace_rules(ws), deny=[f"Edit(~/{ws.name}/**)"])
    st = A.permissions_status(ws, chome)
    assert not st["ok"] and st["blocked"] == [f"deny: Edit(~/{ws.name}/**)"] and "blocks" in st["detail"]
    settings(chome, allow=A.workspace_rules(ws), ask=["Read(~/**)"])
    assert not A.permissions_status(ws, chome)["ok"]
    settings(chome, allow=A.workspace_rules(ws), deny=[f"Read(~/{ws.name}/tmp/**)"])
    st = A.permissions_status(ws, chome)
    assert st["ok"] and st["notes"]                                  # a deny inside the folder is only noted


def test_permissions_missing_or_bad_settings(homes):
    user, chome, ws = homes
    st = A.permissions_status(ws, chome)
    assert not st["ok"] and "does not exist" in st["detail"]
    (chome / "settings.json").write_text("{quebrado", encoding="utf-8")
    assert "unreadable" in A.permissions_status(ws, chome)["detail"]
    (chome / "settings.json").write_text("[]", encoding="utf-8")
    assert "object" in A.permissions_status(ws, chome)["detail"]
    (chome / "settings.json").write_text('{"permissions": {"allow": "Read"}}', encoding="utf-8")
    assert not A.permissions_status(ws, chome)["ok"]


def test_permissions_default_claude_home_from_env(homes):
    user, chome, ws = homes
    settings(chome, allow=A.workspace_rules(ws))
    assert A.permissions_status(ws)["ok"]                            # VA_CLAUDE_HOME and the user folder of the sandbox


# --- merge -----------------------------------------------------------------------------------------

def test_merge_permissions_backup_keeps_keys_and_is_idempotent(homes):
    user, chome, ws = homes
    original = {"enabledPlugins": {"a@b": True}, "effortLevel": "high",
                "permissions": {"allow": ["Bash(git status)"], "deny": ["Read(./.env)"]}, "theme": "dark"}
    path = chome / "settings.json"
    path.write_text(json.dumps(original, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    before = path.read_bytes()
    rules = A.workspace_rules(ws)
    r = A.merge_permissions(path, rules, now=1_700_000_000)
    assert r["changed"] and r["added"] == rules
    backups = list(chome.glob("settings.json.bak-*"))
    assert len(backups) == 1 and backups[0].read_bytes() == before
    assert re.fullmatch(r"settings\.json\.bak-\d{8}-\d{6}", backups[0].name)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert list(data) == list(original)
    assert data["permissions"]["allow"] == ["Bash(git status)", *rules]
    assert data["permissions"]["deny"] == ["Read(./.env)"] and data["enabledPlugins"] == {"a@b": True}
    assert path.read_text(encoding="utf-8").startswith('{\n  "enabledPlugins"')        # indentation kept
    assert A.permissions_status(ws, chome)["ok"]
    after = path.read_bytes()
    r2 = A.merge_permissions(path, rules, now=1_700_000_100)
    assert r2 == {"changed": False, "added": [], "backup": None, "path": as_posix(path)}
    assert path.read_bytes() == after and len(list(chome.glob("settings.json.bak-*"))) == 1


def test_merge_permissions_without_permissions_block_and_new_file(homes):
    user, chome, ws = homes
    path = chome / "settings.json"
    path.write_text('{"enabledPlugins": {}}', encoding="utf-8")
    r = A.merge_permissions(path, PLAN_RULES)
    assert r["changed"] and json.loads(path.read_text(encoding="utf-8")) == {"enabledPlugins": {}, "permissions": {"allow": PLAN_RULES}}
    new = chome / "sub" / "settings.json"
    r = A.merge_permissions(new, PLAN_RULES[:1])
    assert r["changed"] and r["backup"] is None and json.loads(new.read_text(encoding="utf-8"))["permissions"]["allow"] == PLAN_RULES[:1]


def test_merge_permissions_backup_name_collision(homes):
    user, chome, ws = homes
    path = chome / "settings.json"
    path.write_text("{}", encoding="utf-8")
    A.merge_permissions(path, ["Read(~/a/**)"], now=1_700_000_000)
    A.merge_permissions(path, ["Read(~/b/**)"], now=1_700_000_000)
    assert len(list(chome.glob("settings.json.bak-*"))) == 2


@pytest.mark.parametrize("content", ["{quebrado", "[]", '{"permissions": []}', '{"permissions": {"allow": "x"}}'])
def test_merge_permissions_refuses_bad_files(homes, content):
    user, chome, ws = homes
    path = chome / "settings.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(A.SetupError):
        A.merge_permissions(path, PLAN_RULES)
    assert path.read_text(encoding="utf-8") == content and not list(chome.glob("settings.json.bak-*"))


POSIX_FILES = pytest.mark.skipif(os.name == "nt", reason="Windows asks for a privilege to create symbolic links, "
                                                         "and its files have no permission bits")


@POSIX_FILES
def test_merge_permissions_writes_through_a_symbolic_link(homes, tmp_path):
    """A settings.json kept in a dotfiles repository: the link stays, and the file it points to gets the
    rules. Replacing the link would leave the repository's copy behind."""
    user, chome, ws = homes
    real = tmp_path / "configs-git" / "claude-code" / "settings.json"
    real.parent.mkdir(parents=True)
    real.write_text('{"permissions": {"allow": ["Bash(git status)"]}}\n', encoding="utf-8")
    before = real.read_bytes()
    link = chome / "settings.json"
    link.symlink_to(os.path.relpath(real, chome))                    # relative, as stow makes them
    rules = A.workspace_rules(ws)
    r = A.merge_permissions(link, rules, now=1_700_000_000)
    assert r["changed"] and r["path"] == as_posix(link)
    assert link.is_symlink() and os.readlink(link) == os.path.relpath(real, chome)
    assert json.loads(real.read_text(encoding="utf-8"))["permissions"]["allow"] == ["Bash(git status)", *rules]
    assert A.permissions_status(ws, chome)["ok"]
    backups = list(chome.glob("settings.json.bak-*"))                 # the backup: a plain file next to the link
    assert [as_posix(b) for b in backups] == [r["backup"]]
    assert not backups[0].is_symlink() and backups[0].read_bytes() == before
    assert sorted(p.name for p in real.parent.iterdir()) == ["settings.json"]


@POSIX_FILES
@pytest.mark.parametrize("mode", [0o600, 0o640], ids=["0600", "0640"])
def test_merge_permissions_keeps_the_file_mode(homes, mode):
    """A settings.json closed to other users (it may hold tokens in "env") stays closed, and so does its
    backup; a more open one is not narrowed either."""
    user, chome, ws = homes
    path = chome / "settings.json"
    path.write_text('{"env": {"EXEMPLO_TOKEN": "valor-de-teste"}}', encoding="utf-8")
    os.chmod(path, mode)
    old_umask = os.umask(0o022)                                       # the usual one: it made the backup 0644
    try:
        r = A.merge_permissions(path, A.workspace_rules(ws))
    finally:
        os.umask(old_umask)
    assert r["changed"] and stat.S_IMODE(os.stat(path).st_mode) == mode
    assert stat.S_IMODE(os.stat(r["backup"]).st_mode) == mode


def test_merge_permissions_goes_on_when_the_disk_refuses_the_mode(homes, monkeypatch):
    """Some network and external disks refuse a change of mode: keeping the mode must not stop the merge."""
    user, chome, ws = homes
    path = chome / "settings.json"
    path.write_text("{}", encoding="utf-8")

    def refuse(*args, **kwargs):
        raise PermissionError(1, "Operation not permitted")

    with monkeypatch.context() as patch:
        patch.setattr(A.os, "chmod", refuse)
        r = A.merge_permissions(path, A.workspace_rules(ws))
    assert r["changed"] and A.permissions_status(ws, chome)["ok"]
    assert Path(r["backup"]).read_text(encoding="utf-8") == "{}"


# --- agents ------------------------------------------------------------------------------------------

def test_agents_status_and_install(homes, skill_dir):
    user, chome, ws = homes
    st = A.agents_status(skill_dir, chome)
    assert not st["current"] and {f["state"] for f in st["files"]} == {"missing"} and len(st["files"]) == 2
    r = A.install_agents(skill_dir, chome)
    assert sorted(r["copied"]) == ["video-analysis-analyst.md", "video-analysis-curator.md"] and r["unchanged"] == []
    assert A.agents_status(skill_dir, chome)["current"]
    for f in (skill_dir / "agents").glob("*.md"):
        assert (chome / "agents" / f.name).read_bytes() == f.read_bytes()
    assert A.install_agents(skill_dir, chome)["copied"] == []
    (chome / "agents" / "video-analysis-analyst.md").write_text("antigo", encoding="utf-8")
    st = A.agents_status(skill_dir, chome)
    assert not st["current"] and "different" in st["detail"]
    assert A.install_agents(skill_dir, chome)["copied"] == ["video-analysis-analyst.md"]


def test_agents_leave_the_appledouble_files_out(homes, tmp_path):
    """A skill folder that went through an exFAT or network disk on a Mac has a "._<role>.md" next to each
    role: metadata of macOS, which is not a role. It is neither checked nor installed."""
    user, chome, ws = homes
    skill = tmp_path / "skill"
    (skill / "agents").mkdir(parents=True)
    (skill / "agents" / "analyst.md").write_text("# analyst\n", encoding="utf-8")
    (skill / "agents" / "._analyst.md").write_bytes(b"\x00\x05\x16\x07")
    assert [p.name for p in A.role_files(skill)] == ["analyst.md"]
    assert [f["name"] for f in A.agents_status(skill, chome)["files"]] == ["analyst.md"]
    assert A.install_agents(skill, chome)["copied"] == ["analyst.md"]
    assert [p.name for p in (chome / "agents").iterdir()] == ["analyst.md"]
    assert A.agents_status(skill, chome)["current"]


# --- saved workflow ------------------------------------------------------------------------------------

def test_workflow_status_and_install(homes, skill_dir):
    user, chome, ws = homes
    src = skill_dir / "workflow" / "video-analysis.js"
    target = chome / "workflows" / "video-analysis.js"
    st = A.workflow_status(skill_dir, chome)
    assert st == {"id": "workflow", "current": False, "path": as_posix(target), "state": "missing",
                  "detail": f"video-analysis.js missing in {as_posix(target.parent)}"}
    assert not (chome / "workflows").exists()                         # the status only reads
    assert A.install_workflow(skill_dir, chome) == {"path": as_posix(target), "copied": True}
    assert target.read_bytes() == src.read_bytes()
    st = A.workflow_status(skill_dir)                                 # default Claude home: VA_CLAUDE_HOME of the sandbox
    assert st["current"] and st["state"] == "ok" and st["path"] == as_posix(target) and "identical" in st["detail"]
    assert A.install_workflow(skill_dir, chome)["copied"] is False
    target.write_text("export const meta = {name: 'video-analysis'}  // antigo", encoding="utf-8")
    st = A.workflow_status(skill_dir, chome)
    assert not st["current"] and st["state"] == "different" and "different" in st["detail"]
    assert A.install_workflow(skill_dir, chome)["copied"] is True and target.read_bytes() == src.read_bytes()
    assert sorted(p.name for p in target.parent.iterdir()) == ["video-analysis.js"]   # no temp file left


def test_workflow_status_without_the_skill_script(homes, tmp_path):
    user, chome, ws = homes
    st = A.workflow_status(tmp_path / "skill-vazia", chome)
    assert not st["current"] and st["state"] == "no-source" and "workflow/video-analysis.js" in st["detail"]
    with pytest.raises(OSError):
        A.install_workflow(tmp_path / "skill-vazia", chome)
    assert not (chome / "workflows").exists()                         # nothing created when there is no source


# --- runtime --------------------------------------------------------------------------------------------

def test_python_status():
    st = A.python_status()
    assert st["ok"] and re.fullmatch(r"\d+\.\d+\.\d+", st["version"])


def test_tool_status_missing_and_failing(monkeypatch):
    monkeypatch.delenv("VA_FFMPEG", raising=False)
    monkeypatch.delenv("VA_FFPROBE", raising=False)
    monkeypatch.setattr(A.shutil, "which", lambda name: None)
    monkeypatch.setattr(A, "BREW_BIN_DIRS", ())          # nor Homebrew's folders, which a Mac may have
    st = A.tool_status("ffmpeg")
    assert not st["ok"] and "PATH" in st["detail"]
    monkeypatch.setattr(A.shutil, "which", lambda name: "C:/x/ffmpeg.exe")

    def run_fail(*a, **k):
        return subprocess.CompletedProcess(a, 1, stdout="", stderr="erro")
    monkeypatch.setattr(A.subprocess, "run", run_fail)
    assert not A.tool_status("ffmpeg")["ok"]

    def run_ok(*a, **k):
        return subprocess.CompletedProcess(a, 0, stdout="ffmpeg version 8.1.2-full Copyright\nmore", stderr="")
    monkeypatch.setattr(A.subprocess, "run", run_ok)
    st = A.tool_status("ffmpeg")
    assert st["ok"] and st["detail"].startswith("ffmpeg 8.1.2-full") and st["version"].startswith("ffmpeg version 8.1.2")

    def run_raise(*a, **k):
        raise OSError("acesso negado")
    monkeypatch.setattr(A.subprocess, "run", run_raise)
    assert "acesso negado" in A.tool_status("ffprobe")["detail"]


@pytest.mark.parametrize("first, ok, detail", [
    # apt's on Ubuntu 22.04 and Debian 11: no -fps_mode, which the extraction uses
    ("ffmpeg version 4.4.2-0ubuntu0.22.04.1 Copyright (c) 2000-2021 the FFmpeg developers", False,
     "ffmpeg 4.4.2-0ubuntu0.22.04.1 (/usr/bin/ffmpeg): the skill needs 5.1 or newer"),
    ("ffmpeg version n4.3.8 Copyright (c) 2000-2024 the FFmpeg developers", False,
     "ffmpeg n4.3.8 (/usr/bin/ffmpeg): the skill needs 5.1 or newer"),
    ("ffmpeg version 5.0.1 Copyright (c) 2000-2022 the FFmpeg developers", False,
     "ffmpeg 5.0.1 (/usr/bin/ffmpeg): the skill needs 5.1 or newer"),
    ("ffmpeg version 5.1.6-0+deb12u1 Copyright (c) 2000-2024 the FFmpeg developers", True,
     "ffmpeg 5.1.6-0+deb12u1 (/usr/bin/ffmpeg)"),
    ("ffmpeg version 10.0 Copyright (c) 2000-2027 the FFmpeg developers", True, "ffmpeg 10.0 (/usr/bin/ffmpeg)"),
    # builds from FFmpeg's git have no version number: unknown, so they pass
    ("ffmpeg version N-118234-g1a2b3c4d5e-20250101 Copyright (c) 2000-2025 the FFmpeg developers", True,
     "ffmpeg N-118234-g1a2b3c4d5e-20250101 (/usr/bin/ffmpeg)"),
    ("ffmpeg version 2025-01-02-git-0123456789-full_build-www.gyan.dev Copyright (c) 2000-2025", True,
     "ffmpeg 2025-01-02-git-0123456789-full_build-www.gyan.dev (/usr/bin/ffmpeg)"),
], ids=["ubuntu-22.04", "debian-11", "5.0", "debian-12", "10.0", "git-N", "git-date"])
def test_tool_status_checks_the_minimum_version(monkeypatch, first, ok, detail):
    """ffmpeg and ffprobe 5.1 or newer, as documented: an older one is not OK, in the check and in prepare.py
    (exit 3, missing_ffmpeg), instead of failing later on an option it lacks."""
    monkeypatch.delenv("VA_FFMPEG", raising=False)
    monkeypatch.setattr(A.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(A.subprocess, "run", lambda cmd, **k: subprocess.CompletedProcess(
        cmd, 0, stdout=first + "\nbuilt with gcc 11 (Ubuntu 11.2.0-19ubuntu1)\n", stderr=""))
    st = A.tool_status("ffmpeg")
    assert (st["ok"], st["old"], st["detail"], st["version"]) == (ok, not ok, detail, first)
    probs = A.runtime_problems(("ffmpeg",))
    assert [(p["code"], p["detail"]) for p in probs] == ([] if ok else [("missing_ffmpeg", detail)])


def test_tool_status_checks_the_ffmpeg_prepare_runs(tmp_path, monkeypatch):
    """VA_FFMPEG / VA_FFPROBE name the ffmpeg prepare.py runs (ffmpeg_io.find_tool): the check looks at that
    one, not at the one on PATH; a value that is not a file falls back to the PATH, as in find_tool."""
    from va import ffmpeg_io
    chosen = tmp_path / "ffmpeg 7" / "ffmpeg.exe"
    chosen.parent.mkdir()
    chosen.write_bytes(b"")
    versions = {str(chosen): "7.1.1", "/usr/bin/ffmpeg": "4.4.2-0ubuntu0.22.04.1"}
    ran = []

    def run(cmd, **k):
        ran.append(cmd[0])
        return subprocess.CompletedProcess(cmd, 0, stdout=f"ffmpeg version {versions[cmd[0]]} Copyright\n", stderr="")
    monkeypatch.setattr(A.subprocess, "run", run)
    monkeypatch.setattr(A.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setenv("VA_FFMPEG", f'"{chosen}"')
    st = A.tool_status("ffmpeg")
    assert st["ok"] and st["path"] == str(chosen) and ran == [str(chosen)]
    assert A.runtime_problems(("ffmpeg",)) == []
    monkeypatch.setattr(ffmpeg_io, "_TOOLS", {})
    assert ffmpeg_io.find_tool("ffmpeg") == str(chosen)                  # the same one
    monkeypatch.setenv("VA_FFMPEG", str(tmp_path / "nao-existe.exe"))
    st = A.tool_status("ffmpeg")
    assert not st["ok"] and st["path"] == "/usr/bin/ffmpeg" and st["detail"].endswith("the skill needs 5.1 or newer")
    monkeypatch.setattr(ffmpeg_io, "_TOOLS", {})
    assert ffmpeg_io.find_tool("ffmpeg") == "/usr/bin/ffmpeg"


def test_pillow_older_than_the_minimum(tmp_path, monkeypatch):
    """Pillow 9.1 or newer (Image.Resampling, in the contact sheets): apt's 9.0 on Ubuntu 22.04 is [MISSING] in
    the check, and prepare.py stops with exit 3. prepare.py reads the version from the package's _version.py,
    without the package-metadata scan; one it cannot read passes."""
    from importlib import metadata
    pkg = tmp_path / "site" / "pil_antigo"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "_version.py").write_text('# Master version for Pillow\n__version__ = "9.0.1"\n', encoding="utf-8")
    monkeypatch.syspath_prepend(str(pkg.parent))
    monkeypatch.setitem(A.MODULES, "pillow", ("pil_antigo", "Pillow"))
    monkeypatch.setattr(metadata, "version", lambda dist: "9.0.1")
    st = A.module_status("pillow")
    assert (st["ok"], st["old"], st["version"]) == (False, True, "9.0.1")
    assert st["detail"] == "Pillow 9.0.1: the skill needs 9.1 or newer"

    def boom(*a, **k):
        raise AssertionError("importlib.metadata.version must not be called by runtime_problems")
    monkeypatch.setattr(metadata, "version", boom)
    monkeypatch.setattr(A, "tool_status", lambda name, timeout=15.0: {"id": name, "ok": True, "detail": name})
    assert [(p["id"], p["code"], p["detail"]) for p in A.runtime_problems()] == [
        ("pillow", "missing_dependency", "Pillow 9.0.1: the skill needs 9.1 or newer")]
    (pkg / "_version.py").write_text('__version__ = "9.1.0"\n', encoding="utf-8")
    assert A.runtime_problems() == []
    (pkg / "_version.py").unlink()
    assert A.runtime_problems() == []


def test_the_installed_pillow_passes():
    """The real Pillow of this run (CI pins 9.1 in one job): both readings of its version agree."""
    assert A.module_status("pillow")["ok"] and A.module_status("pillow", version=False)["ok"]
    import PIL
    assert A._source_version(importlib.util.find_spec("PIL")) == PIL.__version__


@pytest.mark.parametrize("release, packager", [
    ({"ID": "ubuntu", "ID_LIKE": "debian"}, "apt"),
    ({"ID": "debian"}, "apt"),
    ({"ID": "linuxmint", "ID_LIKE": "ubuntu debian"}, "apt"),
    ({"ID": "fedora"}, "dnf"),
    ({"ID": "arch"}, "pacman"),
    ({"ID": "manjaro", "ID_LIKE": "arch"}, "pacman"),
    ({"ID": "opensuse-tumbleweed", "ID_LIKE": "opensuse suse"}, None),
    (OSError("no os-release"), None),
], ids=["ubuntu", "debian", "mint", "fedora", "arch", "manjaro", "opensuse", "none"])
def test_linux_packager(monkeypatch, release, packager):
    """The install hints name the packages of the distribution, read from /etc/os-release."""
    def read():
        if isinstance(release, Exception):
            raise release
        return release
    monkeypatch.setattr(A.platform, "freedesktop_os_release", read)
    monkeypatch.setattr(A.sys, "platform", "linux")
    assert A.linux_packager() == packager
    monkeypatch.setattr(A.sys, "platform", "win32")
    assert A.linux_packager() is None


def test_module_status_and_runtime_problems(monkeypatch):
    assert A.module_status("numpy")["ok"]
    monkeypatch.setitem(A.MODULES, "pillow", ("modulo_que_nao_existe_xyz", "Pillow"))
    st = A.module_status("pillow")
    assert not st["ok"] and "Pillow" in st["detail"]
    monkeypatch.setattr(A, "tool_status", lambda name, timeout=15.0: {"id": name, "ok": name != "ffprobe", "detail": f"{name}?"})
    probs = A.runtime_problems()
    assert [(p["id"], p["code"]) for p in probs] == [("ffprobe", "missing_ffmpeg"), ("pillow", "missing_dependency")]
    assert A.runtime_problems(("ffmpeg", "numpy")) == []



def test_runtime_problems_skips_the_package_metadata_scan(monkeypatch):
    """prepare.py only needs ok / not ok: importlib.metadata (hundreds of ms per run) is left to
    check_environment.py, which shows the versions."""
    from importlib import metadata

    def boom(*a, **k):
        raise AssertionError("importlib.metadata.version must not be called by runtime_problems")
    monkeypatch.setattr(metadata, "version", boom)
    monkeypatch.setattr(A, "tool_status", lambda name, timeout=15.0: {"id": name, "ok": True, "detail": name})
    assert A.runtime_problems() == []
    st = A.module_status("numpy", version=False)
    assert st["ok"] and st["version"] is None and st["detail"] == "numpy"

def test_workspace_status(tmp_path, monkeypatch):
    # the user's folder of the test: on Windows tmp_path is in the real one's AppData, which is refused
    isolate_home(monkeypatch, tmp_path / "user")
    ws = tmp_path / "ws"
    st = A.workspace_status(ws)
    assert st["ok"] and all((ws / d).is_dir() for d in ("cache", "runs", "requests", "roles", "logs", "tmp"))
    assert not list((ws / "tmp").iterdir())
    blocker = tmp_path / "arquivo"
    blocker.write_text("x", encoding="utf-8")
    assert not A.workspace_status(blocker)["ok"]
    assert not A.workspace_status(tmp_path / "nao", create=False)["ok"]


# --- where the central folder may not be -----------------------------------------------------------------

@pytest.fixture
def places(tmp_path, monkeypatch):
    """A user's folder with the folders other programs keep there, and Claude Code's folder somewhere else."""
    user = isolate_home(monkeypatch, tmp_path / "user")
    for name in (".ssh", ".aws", ".config", "Library", "Documents"):
        (user / name).mkdir(parents=True)
    claude = tmp_path / "claude" / "config"
    claude.mkdir(parents=True)
    monkeypatch.setenv(A.CLAUDE_HOME_ENV, str(claude))
    monkeypatch.setattr(A, "_account_home", lambda: None)       # its own test, below
    return user, claude


def _link(link: Path, target: Path) -> bool:
    """A symbolic link, where the system lets the tests create one (Windows may not)."""
    try:
        link.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError):
        return False
    return True


def test_workspace_refusal_places(places, tmp_path):
    """The central folder gets permission rules for everything under it, and the skill deletes whole folders
    there: it is never the root, the user's folder or one above it, a hidden folder of the user's folder or
    ~/Library, the skill's folder or Claude Code's."""
    user, claude = places
    refused = [
        (Path(user.anchor), "is the root of a disk"),
        (user, f"is the user's folder ({as_posix(user)}) or a folder above it"),
        (tmp_path, f"is the user's folder ({as_posix(user)}) or a folder above it"),
        (user / ".ssh", "is a hidden folder of the user's folder"),
        (user / ".aws" / "video-analysis", f"is inside {as_posix(user / '.aws')}, a hidden folder of the user's folder"),
        (user / ".config" / "a" / "b", f"is inside {as_posix(user / '.config')}, a hidden folder"),
        (user / ".video-analysis", "is a hidden folder of the user's folder"),           # it need not exist
        (user / "Documents" / ".." / ".ssh" / "x", f"is inside {as_posix(user / '.ssh')}, a hidden folder"),
        (user / "Library", "is the Library of the user's folder"),
        (user / "Library" / "Application Support" / "video-analysis",
         f"is inside {as_posix(user / 'Library')}, the Library of the user's folder"),
        (A.SKILL_DIR, f"is the skill's own folder ({as_posix(A.SKILL_DIR)}) or a folder inside it"),
        (A.SKILL_DIR / "scripts" / "va", "is the skill's own folder"),
        (A.SKILL_DIR / "tests" / "new-home", "is the skill's own folder"),
        (A.SKILL_DIR.parent, f"has the skill's own folder ({as_posix(A.SKILL_DIR)}) inside it"),
        (claude, f"is Claude Code's folder ({as_posix(claude)}) or a folder inside it"),
        (claude / "projects" / "video-analysis", "is Claude Code's folder"),
        (claude.parent, f"has Claude Code's folder ({as_posix(claude)}) inside it"),
    ]
    for folder, why in refused:
        got = A.workspace_refusal(folder)
        assert got and why in got, (folder, got)
        assert got.startswith("the central folder cannot be used: ")
        assert got.endswith(". Choose another folder with VIDEO_ANALYSIS_HOME, or with --home")
        st = A.workspace_status(folder, create=True)
        assert st == {"id": "central-folder", "ok": False, "refused": True, "detail": got}
    assert not (user / ".aws" / "video-analysis").exists() and not (user / ".video-analysis").exists()
    assert not (user / ".ssh" / "cache").exists() and not (claude / "cache").exists()      # nothing was created
    assert sorted(p.name for p in user.iterdir()) == [".aws", ".config", ".ssh", "Documents", "Library"]
    for folder in (user / "video-analysis", user / "Documents" / "video-analysis", user / "video.analysis",
                   user / "Documents" / ".hidden" / "video-analysis",      # only directly inside the user's folder
                   user / "Library of videos", user / "Libraries" / "x", tmp_path / "disk" / "video-analysis",
                   tmp_path / "claude-2", tmp_path / "user-2" / ".ssh"):
        assert A.workspace_refusal(folder) is None, folder
    st = A.workspace_status(user / "video-analysis")
    assert st["ok"] and "refused" not in st and (user / "video-analysis" / "requests").is_dir()


def test_workspace_refusal_tells_folders_apart_by_the_file_system(places, tmp_path):
    """Not by the spelling: ~/library is ~/Library where the file system ignores the case, and another folder
    where it does not; a link to a refused folder is that folder."""
    user, claude = places
    same_folder = (user / "LIBRARY").exists()                      # macOS and Windows, as a rule
    assert (A.workspace_refusal(user / "library" / "x") is not None) is same_folder
    assert (A.workspace_refusal(Path(str(user).swapcase()) / ".ssh") is not None) is Path(str(user).swapcase()).exists()
    if not _link(tmp_path / "keys", user / ".ssh"):
        return
    got = A.workspace_refusal(tmp_path / "keys")
    assert f"{as_posix(tmp_path / 'keys')} (which is {as_posix(user / '.ssh')}) is a hidden folder" in got
    assert "is inside" in A.workspace_refusal(tmp_path / "keys" / "video-analysis")
    assert _link(tmp_path / "door", user)
    assert "is the user's folder" in A.workspace_refusal(tmp_path / "door")
    assert "a hidden folder" in A.workspace_refusal(tmp_path / "door" / ".aws" / "x")
    assert A.workspace_refusal(tmp_path / "door" / "video-analysis") is None      # the same as ~/video-analysis
    assert _link(tmp_path / "skill", A.SKILL_DIR)
    assert "is the skill's own folder" in A.workspace_refusal(tmp_path / "skill" / "scripts")
    # a central folder that is itself a link to a folder that may be used: fine
    (tmp_path / "disk" / "video-analysis").mkdir(parents=True)
    assert _link(user / "video-analysis", tmp_path / "disk" / "video-analysis")
    assert A.workspace_refusal(user / "video-analysis") is None


def test_workspace_refusal_every_folder_that_may_be_claude_codes(places, tmp_path, monkeypatch):
    """--claude-home (``chome``), VA_CLAUDE_HOME and CLAUDE_CONFIG_DIR: each one is refused, also when another
    comes first for the skill."""
    user, claude = places
    given, config = tmp_path / "given", tmp_path / "moved" / "claude-config"
    assert A.workspace_refusal(given / "x") is None and A.workspace_refusal(config / "x") is None
    assert "is Claude Code's folder" in A.workspace_refusal(given / "x", chome=given)
    assert "is Claude Code's folder" in A.workspace_refusal(claude / "x", chome=given)      # the one of the variable too
    monkeypatch.setenv(A.CLAUDE_CONFIG_ENV, f'"{config}"')
    assert A.claude_home() == claude                                                       # VA_CLAUDE_HOME comes first
    assert f"is Claude Code's folder ({as_posix(config)})" in A.workspace_refusal(config / "x")
    assert f"has Claude Code's folder ({as_posix(config)}) inside it" in A.workspace_refusal(tmp_path / "moved")
    monkeypatch.delenv(A.CLAUDE_HOME_ENV)
    assert A.workspace_refusal(claude / "x") is None and A.workspace_refusal(config / "x")
    monkeypatch.delenv(A.CLAUDE_CONFIG_ENV)
    assert "a hidden folder" in A.workspace_refusal(user / ".claude" / "x")              # the default: ~/.claude


def test_workspace_refusal_with_home_pointing_elsewhere(places, tmp_path, monkeypatch):
    """HOME moved (a sandbox, a test): the folder the system gives the account is the user's all the same."""
    user, claude = places
    account = tmp_path / "account"
    (account / ".ssh").mkdir(parents=True)
    assert A.workspace_refusal(account / ".ssh") is None                    # no user database (Windows): only HOME
    monkeypatch.setattr(A, "_account_home", lambda: str(account))
    assert f"is the user's folder ({as_posix(account)})" in A.workspace_refusal(account)
    assert "is a hidden folder of the user's folder" in A.workspace_refusal(account / ".ssh")
    assert A.workspace_refusal(account / "video-analysis") is None
    assert "is a hidden folder of the user's folder" in A.workspace_refusal(user / ".ssh")     # and HOME's still


@pytest.mark.skipif(os.name != "nt", reason="the hidden attribute of a folder is Windows'")
def test_workspace_refusal_windows_hidden_folder(places):
    """AppData has no dot in its name, but it is hidden like ~/.config, and its Startup folder runs what is in it."""
    import ctypes

    user, claude = places
    startup = user / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    startup.mkdir(parents=True)
    assert A.workspace_refusal(startup) is None
    assert ctypes.windll.kernel32.SetFileAttributesW(str(user / "AppData"), 2)      # FILE_ATTRIBUTE_HIDDEN
    assert f"is inside {as_posix(user / 'AppData')}, a hidden folder" in A.workspace_refusal(startup)
    assert "is a hidden folder of the user's folder" in A.workspace_refusal(user / "AppData")
    assert A.workspace_refusal(user / "Documents" / "video-analysis") is None


def test_account_home_is_the_one_of_the_user_database():
    if os.name == "nt":
        assert A._account_home() is None
        return
    import pwd
    try:
        listed = pwd.getpwuid(os.getuid()).pw_dir
    except KeyError:                 # a container that runs under a user id the database does not list
        listed = None
    assert A._account_home() == (listed or None)


@pytest.mark.skipif(os.name == "nt", reason="on Windows a backslash is a path separator, never part of a folder name")
def test_workspace_refusal_backslash_in_a_folder_name(places, tmp_path):
    """The contract writes every path with "/": prepare.py refused such a central folder, and the setup said
    it was fine."""
    folder = tmp_path / "disk" / "video\\analysis"
    got = A.workspace_refusal(folder)
    assert got == (f'the central folder cannot be used: {folder} is not an absolute path written with "/" (on macOS '
                   'and Linux, a "\\" in a folder name is not supported). Choose another folder with '
                   'VIDEO_ANALYSIS_HOME, or with --home')
    assert A.workspace_status(folder)["refused"] is True and not folder.exists()
