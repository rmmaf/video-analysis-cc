"""check_environment.py (skill root): [OK]/[MISSING]/[WARN], --json, exit 0/1, --install-agents (roles
and the saved workflow) and --apply-permissions; --skill, the restricted mode that SKILL.md pre-approves, and
the central folders that no mode accepts. Always against a temporary Claude home (--claude-home /
VA_CLAUDE_HOME) and a temporary user folder (conftest's isolate_home): the real Claude Code folder is never
touched (checked below)."""
import functools
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import isolate_home, tree_snapshot
from va import environment

SKILL = Path(__file__).resolve().parent.parent
WORKFLOW_SRC = SKILL / "workflow" / "video-analysis.js"
# read before any test moves the homes: the folder the skill would write to on this machine (~/.claude, or
# the one in CLAUDE_CONFIG_DIR)
REAL_SETTINGS = environment.claude_home() / "settings.json"


def _load_cli():
    spec = importlib.util.spec_from_file_location("check_environment_cli", SKILL / "check_environment.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


CLI = _load_cli()
# the real ones, which transcription_ready (below) replaces in every test: the Intel Mac test runs them
REAL_TRANSCRIPTION_STATUS, REAL_DIARIZATION_STATUS = environment.transcription_status, environment.diarization_status


REAL_CLAUDE = REAL_SETTINGS.parent


def _inside_real_claude(path) -> bool:
    try:
        Path(os.path.abspath(path)).relative_to(os.path.abspath(REAL_CLAUDE))
        return True
    except ValueError:
        return False


@pytest.fixture(scope="module", autouse=True)
def real_settings_untouched():
    """No merge backup may appear in the real ~/.claude (Claude Code itself may rewrite its own
    settings.json at any time, so its bytes are not compared)."""
    before = set(REAL_CLAUDE.glob("settings.json.bak-*"))
    yield
    assert set(REAL_CLAUDE.glob("settings.json.bak-*")) == before, "a backup appeared in the real ~/.claude!"


@pytest.fixture(autouse=True)
def never_real_claude_home(monkeypatch):
    """In-process guard: the setup actions refuse any target inside the real ~/.claude."""
    merge, install, install_wf = environment.merge_permissions, environment.install_agents, environment.install_workflow

    def safe_merge(path, *a, **k):
        assert not _inside_real_claude(path), f"merge_permissions on the real settings: {path}"
        return merge(path, *a, **k)

    def safe_install(skill_dir, chome=None):
        target = chome if chome is not None else environment.claude_home()
        assert not _inside_real_claude(target), f"install_agents into the real ~/.claude: {target}"
        return install(skill_dir, chome)

    def safe_install_wf(skill_dir, chome=None):
        target = chome if chome is not None else environment.claude_home()
        assert not _inside_real_claude(target), f"install_workflow into the real ~/.claude: {target}"
        return install_wf(skill_dir, chome)

    monkeypatch.setattr(environment, "merge_permissions", safe_merge)
    monkeypatch.setattr(environment, "install_agents", safe_install)
    monkeypatch.setattr(environment, "install_workflow", safe_install_wf)
    # pip and uv must never run in the tests: a test of --install-deepface / --install-transcription replaces them
    monkeypatch.setattr(environment, "install_deepface",
                        lambda *a, **k: pytest.fail("install_deepface must be replaced in the tests"))
    monkeypatch.setattr(environment, "install_transcription",
                        lambda *a, **k: pytest.fail("install_transcription must be replaced in the tests"))


def _transcription(user, **fields) -> dict:
    env = (user / "whisperx-env").as_posix()
    st = {"id": "transcription", "ok": True, "ready": True, "state": "ok", "problem": None, "env": env,
          "python": env + "/Scripts/python.exe", "python_version": "3.12.11", "version": "3.8.6", "expected": "3.8.6",
          "torch": "2.8.0+cpu", "backend": "cpu", "device": "cpu", "gpu": None, "default_model": "large-v3-turbo",
          "token": True, "models": {"pyannote/speaker-diarization-community-1": True}, "punkt": True,
          "nltk_data": env + "/nltk_data", "login_command": f'& "{env}/Scripts/hf.exe" auth login',
          "detail": f"whisperx 3.8.6 in {env} (cpu; model large-v3-turbo)"}
    return {**st, **fields}


@pytest.fixture(autouse=True)
def transcription_ready(monkeypatch, tmp_path):
    """The transcription environment ready and the speakers separated, unless a test says otherwise: the other
    tests are about the other items (the real check would look for a WhisperX environment in the sandbox)."""
    user = tmp_path / "user"
    monkeypatch.delenv("VA_WHISPERX_ENV", raising=False)
    monkeypatch.setattr(environment, "transcription_status", lambda *a, **k: _transcription(user))
    monkeypatch.setattr(environment, "diarization_status", lambda st=None, **k: {
        "id": "speakers", "ok": True, "state": "ok", "model": "pyannote/speaker-diarization-community-1",
        "page": environment.DIARIZE_PAGE, "login_command": "hf auth login", "cached": True, "access": "ok",
        "detail": "token saved, access confirmed: the subtitles separate the speakers"})


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    user = tmp_path / "user"
    chome, home = user / ".claude", user / "video-analysis"
    chome.mkdir(parents=True)
    isolate_home(monkeypatch, user)
    monkeypatch.setenv("VA_CLAUDE_HOME", str(chome))
    monkeypatch.setenv("VIDEO_ANALYSIS_HOME", str(home))
    monkeypatch.delenv("VA_WHISPERX_ENV", raising=False)
    return user, chome, home


@pytest.fixture
def tools_ok(monkeypatch):
    monkeypatch.setattr(environment, "tool_status", lambda name, timeout=15.0: {
        "id": name, "ok": True, "version": f"{name} version 8.1.2", "path": f"C:/bin/{name}.exe", "detail": f"{name} 8.1.2"})
    monkeypatch.setattr(environment, "module_status", lambda key: {"id": key, "ok": True, "version": "1", "detail": f"{key} 1"})


def run(capsys, *argv):
    code = CLI.main([str(a) for a in argv])
    out = capsys.readouterr().out
    return code, out


def item_of(data: dict, ident: str) -> dict:
    return next(i for i in data["items"] if i["id"] == ident)


def line_of(out: str, ident: str) -> str:
    return next(l for l in out.splitlines() if l.startswith("[") and l.split("]", 1)[1].split()[0] == ident)


def absolute_rules(folder: Path) -> list[str]:
    """The rules for ``folder`` in Claude Code's absolute spelling on this system: //c/Users/x/** on Windows,
    //data/x/** on macOS and Linux."""
    path = folder.as_posix()
    if os.name == "nt":
        path = path[0].lower() + path[2:]                                      # C:/Users/x -> c/Users/x
    return [f"{tool}(//{path.lstrip('/')}/**)" for tool in environment.RULE_TOOLS]


def paths_of(out: str, home: Path) -> dict:
    """The JSON of --paths without its "request", once this one is seen to be a path of the generated
    pattern directly inside <home>/requests."""
    data = json.loads(out)
    assert list(data) == ["home", "claude_home", "request"]
    folder, _, name = data.pop("request").rpartition("/")
    assert folder == (home / "requests").as_posix()
    assert re.fullmatch(r"request-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}\.md", name), name
    return data


def test_not_ready_without_permissions(sandbox, tools_ok, capsys):
    user, chome, home = sandbox
    code, out = run(capsys)
    assert code == 1
    lines = out.splitlines()
    assert lines[-1] == "1 item(s) missing: run /video-analysis setup."      # the three WARNs do not count
    assert any(l.startswith("[OK]      python ") for l in lines)
    assert any(l.startswith("[OK]      central-folder ") for l in lines) and (home / "runs").is_dir()
    perm = line_of(out, "permissions")
    assert perm.startswith("[MISSING]") and "-> setup.md, step 5 (permissions)" in perm
    assert "--apply-permissions" in perm
    ag = line_of(out, "agents")
    assert ag.startswith("[WARN]") and "-> setup.md, step 4 (agents)" in ag
    wf = line_of(out, "workflow")
    assert wf.startswith("[WARN]") and "-> setup.md, step 4 (agents)" in wf
    assert "video-analysis.js missing in " + (chome / "workflows").as_posix() in wf and "--install-agents" in wf
    assert not (chome / "workflows").exists()                                  # the check only reads


def test_install_apply_then_ready(sandbox, tools_ok, capsys):
    user, chome, home = sandbox
    (chome / "settings.json").write_text(json.dumps({"enabledPlugins": {"p@m": True}}, indent=2) + "\n", encoding="utf-8")
    code, out = run(capsys, "--install-agents", "--apply-permissions")
    assert code == 0, out
    lines = out.splitlines()
    assert lines[-1] == "Ready."
    assert lines[0].startswith("[OK]      install-agents ") and "close and reopen Claude Code" in lines[0]
    assert lines[1].startswith("[OK]      install-workflow ") and "name video-analysis" in lines[1]
    assert (chome / "workflows" / "video-analysis.js").as_posix() in lines[1]
    # the workflow changed: the open session may keep the previous version in memory (a WARN, exit still 0)
    assert lines[2].startswith("[WARN]    install-workflow ") and "previous version" in lines[2]
    assert "close and reopen Claude Code" in lines[2] and "scriptPath" in lines[2]
    assert lines[2].endswith("-> setup.md, step 4 (agents)")
    assert lines[3].startswith("[OK]      apply-permissions ") and "backup at" in lines[3]
    data = json.loads((chome / "settings.json").read_text(encoding="utf-8"))
    assert data["enabledPlugins"] == {"p@m": True}
    assert data["permissions"]["allow"] == environment.workspace_rules(home)
    assert len(list(chome.glob("settings.json.bak-*"))) == 1
    for f in (SKILL / "agents").glob("*.md"):
        assert (chome / "agents" / f.name).read_bytes() == f.read_bytes()
    assert (chome / "workflows" / "video-analysis.js").read_bytes() == WORKFLOW_SRC.read_bytes()
    assert line_of(out, "agents").startswith("[OK]") and line_of(out, "workflow").startswith("[OK]")
    code, out = run(capsys, "--install-agents", "--apply-permissions")      # idempotent
    assert code == 0 and "were already" in out and len(list(chome.glob("settings.json.bak-*"))) == 1
    assert "the workflow was already identical in " in line_of(out, "install-workflow")
    # nothing changed: no warning, except the optional DeepFace environment, absent in the sandbox
    assert [l.split()[1] for l in out.splitlines() if l.startswith("[WARN]")] == ["deepface"]
    assert "previous version" not in out
    assert sorted(p.name for p in (chome / "workflows").iterdir()) == ["video-analysis.js"]


def test_outdated_workflow_is_warn_until_reinstalled(sandbox, tools_ok, capsys):
    user, chome, home = sandbox
    installed = chome / "workflows" / "video-analysis.js"
    installed.parent.mkdir()
    installed.write_text("export const meta = {name: 'video-analysis'}  // old version", encoding="utf-8")
    code, out = run(capsys, "--json")
    wf = item_of(json.loads(out), "workflow")
    assert wf["id"] == "workflow" and wf["state"] == "warn" and wf["copy"] == "different"
    assert wf["detail"].startswith("video-analysis.js different in ") and wf["step"] == "4-agents"
    code, out = run(capsys, "--install-agents", "--json")
    data = json.loads(out)
    action = next(a for a in data["actions"] if a["id"] == "install-workflow")
    assert action["state"] == "ok" and action["copied"] is True and action["path"] == installed.as_posix()
    assert item_of(data, "workflow")["state"] == "ok" and item_of(data, "workflow")["copy"] == "ok"
    assert installed.read_bytes() == WORKFLOW_SRC.read_bytes()
    # replaced with this session open: the note says the session may keep the old version in memory
    assert action["note"] == CLI.NOTE_WORKFLOW and "previous version" in action["note"]
    assert "close and reopen Claude Code" in action["note"] and "scriptPath" in action["note"]
    code, out = run(capsys, "--install-agents", "--json")                    # already identical: no note
    action = next(a for a in json.loads(out)["actions"] if a["id"] == "install-workflow")
    assert action["copied"] is False and action["note"] is None


def test_workflow_copy_failure_is_missing(sandbox, tools_ok, monkeypatch, capsys):
    user, chome, home = sandbox

    def refuse(skill_dir, chome=None):
        raise PermissionError("access denied")
    monkeypatch.setattr(environment, "install_workflow", refuse)
    code, out = run(capsys, "--install-agents")
    action = line_of(out, "install-workflow")
    assert code == 1 and action.startswith("[MISSING]") and "could not copy the workflow" in action and "access denied" in action
    assert "-> setup.md, step 4 (agents)" in action and line_of(out, "install-agents").startswith("[OK]")
    assert line_of(out, "workflow").startswith("[WARN]")
    assert out.splitlines()[-1] == "2 item(s) missing: run /video-analysis setup."   # the action and permissions


# The install commands shown next to a missing tool or library, by sys.platform; on Linux, the distribution's
# packages (here apt's, for its own Python). test_install_hints_per_system pins every case.
INSTALL_HINTS = {
    "win32": ("(winget install --id Gyan.FFmpeg -e)", "(python -m pip install numpy Pillow)"),
    "darwin": ("(brew install ffmpeg)",
               "(brew install numpy pillow, or python3 -m pip install numpy Pillow with python.org's Python)"),
    "linux": ("(sudo apt install ffmpeg)", "(sudo apt install python3-numpy python3-pil)"),
}


@pytest.mark.parametrize("platform", list(INSTALL_HINTS))
def test_missing_tools_fail_the_check(sandbox, monkeypatch, capsys, platform):
    monkeypatch.setattr(environment, "tool_status", lambda name, timeout=15.0: {
        "id": name, "ok": False, "old": False, "version": None, "path": None, "detail": f"{name} is not on PATH"})
    monkeypatch.setattr(environment, "module_status", lambda key: {
        "id": key, "ok": key == "numpy", "old": False, "version": None, "detail": f"{key}?"})
    # the commands of ``platform``, whatever system runs the test
    monkeypatch.setattr(environment, "linux_packager", lambda: "apt")
    monkeypatch.setattr(CLI, "ffmpeg_hint", functools.partial(CLI.ffmpeg_hint, system=platform))
    monkeypatch.setattr(CLI, "libs_hint", functools.partial(CLI.libs_hint, system=platform, own=True))
    code, out = run(capsys)
    assert code == 1
    ffmpeg, libraries = INSTALL_HINTS[platform]
    for ident, step, hint in (("ffmpeg", "1 (tools)", ffmpeg), ("ffprobe", "1 (tools)", ffmpeg),
                              ("pillow", "2 (libraries)", libraries)):
        line = next(l for l in out.splitlines() if f" {ident} " in l)
        assert line.startswith("[MISSING]") and f"step {step}" in line and f" {hint}  -> " in line
    others = {hint for hints in INSTALL_HINTS.values() for hint in hints} - {ffmpeg, libraries}
    assert not any(hint in out for hint in others)
    assert out.splitlines()[-1] == "4 item(s) missing: run /video-analysis setup."


def test_json_output(sandbox, tools_ok, capsys):
    user, chome, home = sandbox
    code, out = run(capsys, "--json", "--home", home)
    data = json.loads(out)
    assert code == 1 and data["ready"] is False and data["actions"] == []
    assert data["claude_home"] == chome.as_posix() and data["home"] == home.as_posix()
    ids = [i["id"] for i in data["items"]]
    assert ids == ["python", "ffmpeg", "ffprobe", "numpy", "pillow", "central-folder", "permissions", "agents", "workflow",
                   "transcription", "speakers", "deepface"]
    perm = data["items"][6]
    assert perm["state"] == "missing" and perm["step"] == "5-permissions" and perm["rules"] == environment.workspace_rules(home)
    assert data["items"][7]["state"] == "warn"
    wf = data["items"][8]
    assert wf["state"] == "warn" and wf["step"] == "4-agents" and wf["copy"] == "missing"
    assert wf["path"] == (chome / "workflows" / "video-analysis.js").as_posix()
    tx = data["items"][9]
    assert tx["state"] == "ok" and tx["step"] == "6-transcription" and tx["default_model"] == "large-v3-turbo"
    assert tx["env"] == (user / "whisperx-env").as_posix() and tx["expected"] == "3.8.6"
    assert data["items"][10]["state"] == "ok" and data["items"][10]["step"] == "7-speakers"
    df = data["items"][11]
    assert df["state"] == "warn" and df["step"] == "8-webcam timeline" and df["version"] is None
    assert df["env"] == (user / "deepface-env").as_posix() and df["expected"] == "0.0.104"
    assert df["weights_path"] == environment.yunet_weights().as_posix()     # where setup.md says the weights go


def test_paths_only_resolves_the_folders(sandbox, capsys, monkeypatch, tmp_path):
    """--paths, which SKILL.md step 3 runs to find <home> and the request file of the call: the two folders,
    a new request path, and nothing else. No check runs (the DeepFace detection can take minutes) and nothing
    is created."""
    user, chome, home = sandbox
    for name in ("checks", "action_install", "action_permissions", "action_install_deepface",
                 "action_install_transcription"):
        monkeypatch.setattr(CLI, name, lambda *a, **k: pytest.fail("--paths must not check or act"))
    code, out = run(capsys, "--paths")
    assert code == 0 and paths_of(out, home) == {"home": home.as_posix(), "claude_home": chome.as_posix()}
    assert not home.exists()
    monkeypatch.delenv("VIDEO_ANALYSIS_HOME")
    code, out = run(capsys, "--paths", "--claude-home", tmp_path / "other")
    assert paths_of(out, user / "video-analysis") == {"home": (user / "video-analysis").as_posix(),
                                                      "claude_home": (tmp_path / "other").as_posix()}
    with pytest.raises(SystemExit) as exc:
        run(capsys, "--paths", "--install-agents")
    assert exc.value.code == 2


def test_bad_settings_json_is_not_overwritten(sandbox, tools_ok, capsys):
    user, chome, home = sandbox
    (chome / "settings.json").write_text("{broken", encoding="utf-8")
    code, out = run(capsys, "--apply-permissions")
    assert code == 1 and "nothing was written" in out
    assert (chome / "settings.json").read_text(encoding="utf-8") == "{broken"


def test_apply_permissions_outside_the_home(sandbox, tools_ok, capsys, monkeypatch, tmp_path):
    """A central folder on another disk (VIDEO_ANALYSIS_HOME). On macOS and Linux no rule was written for it
    and the action still said [OK], so the setup could never end."""
    user, chome, home = sandbox
    outside = tmp_path / "disk" / "video-analysis"
    monkeypatch.setenv("VIDEO_ANALYSIS_HOME", str(outside))
    code, out = run(capsys, "--apply-permissions", "--install-agents")
    assert code == 0 and out.splitlines()[-1] == "Ready.", out
    action = line_of(out, "apply-permissions")
    assert action.startswith("[OK]") and "3 rule(s) added" in action and "(new file)" in action
    data = json.loads((chome / "settings.json").read_text(encoding="utf-8"))
    assert data == {"permissions": {"allow": absolute_rules(outside)}}
    assert line_of(out, "permissions").startswith("[OK]")
    code, out = run(capsys, "--apply-permissions", "--json")                  # and the check reads them back
    data = json.loads(out)
    assert code == 0 and data["actions"][0]["added"] == [] and data["actions"][0]["rules"] == absolute_rules(outside)
    assert item_of(data, "permissions")["covered"]["Read"] == absolute_rules(outside)[0]


def test_apply_permissions_without_a_rule_is_missing(sandbox, tools_ok, capsys, monkeypatch):
    """A folder no rule can name (a network path on Windows, the root of the disk): merging nothing must not
    read as "the rules were already in"."""
    user, chome, home = sandbox
    monkeypatch.setattr(environment, "workspace_rules", lambda *a, **k: [])
    code, out = run(capsys, "--apply-permissions", "--install-agents")
    action = line_of(out, "apply-permissions")
    assert code == 1 and action.startswith("[MISSING]") and "already" not in action
    assert f"no permission rule can name {home.as_posix()}" in action and "VIDEO_ANALYSIS_HOME" in action
    assert action.endswith("-> setup.md, step 5 (permissions)") and not (chome / "settings.json").exists()
    perm = line_of(out, "permissions")
    assert perm.startswith("[MISSING]") and "--apply-permissions merges" not in perm
    # rules written by hand already cover it (here, the bare tool names): nothing to add, and no error
    (chome / "settings.json").write_text('{"permissions": {"allow": ["Read", "Edit"]}}', encoding="utf-8")
    code, out = run(capsys, "--apply-permissions", "--install-agents")
    action = line_of(out, "apply-permissions")
    assert code == 0 and action.startswith("[OK]") and "nothing to add" in action
    assert (chome / "settings.json").read_text(encoding="utf-8") == '{"permissions": {"allow": ["Read", "Edit"]}}'
    assert not list(chome.glob("settings.json.bak-*"))


def test_claude_home_flag_wins_over_env(sandbox, tools_ok, capsys, tmp_path):
    other = tmp_path / "other-claude"
    code, out = run(capsys, "--claude-home", other, "--install-agents", "--json")
    data = json.loads(out)
    assert data["claude_home"] == other.as_posix() and (other / "agents").is_dir()
    assert (other / "workflows" / "video-analysis.js").read_bytes() == WORKFLOW_SRC.read_bytes()
    assert item_of(data, "workflow")["path"] == (other / "workflows" / "video-analysis.js").as_posix()
    assert not (sandbox[1] / "agents").exists() and not (sandbox[1] / "workflows").exists()


def test_claude_config_dir_moves_the_claude_home(sandbox, tools_ok, capsys, monkeypatch, tmp_path):
    """CLAUDE_CONFIG_DIR is where Claude Code reads its settings, agents and workflows: the setup must write
    there, not to ~/.claude. VA_CLAUDE_HOME and --claude-home still come first."""
    user, chome, home = sandbox
    config = tmp_path / "claude-config"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    code, out = run(capsys, "--paths")
    assert json.loads(out)["claude_home"] == chome.as_posix()                # VA_CLAUDE_HOME, set by the sandbox
    monkeypatch.delenv("VA_CLAUDE_HOME")
    code, out = run(capsys, "--paths")
    assert paths_of(out, home) == {"home": home.as_posix(), "claude_home": config.as_posix()}
    code, out = run(capsys, "--paths", "--claude-home", tmp_path / "other")
    assert json.loads(out)["claude_home"] == (tmp_path / "other").as_posix()
    code, out = run(capsys, "--install-agents", "--apply-permissions")
    assert code == 0 and out.splitlines()[-1] == "Ready.", out
    data = json.loads((config / "settings.json").read_text(encoding="utf-8"))
    assert data["permissions"]["allow"] == environment.workspace_rules(home)
    assert len(list((config / "agents").glob("*.md"))) == 2
    assert (config / "workflows" / "video-analysis.js").read_bytes() == WORKFLOW_SRC.read_bytes()
    assert sorted(p.name for p in user.iterdir()) == [".claude", "video-analysis"] and not list(chome.iterdir())


def test_subprocess_with_env_override(sandbox, tmp_path):
    """The real CLI as a process (real tool checks), with VA_CLAUDE_HOME pointing to the sandbox."""
    user, chome, home = sandbox
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    r = subprocess.run([sys.executable, "-B", str(SKILL / "check_environment.py"), "--install-agents",
                        "--apply-permissions", "--json"], capture_output=True, env=env, timeout=120)
    data = json.loads(r.stdout.decode("utf-8"))
    assert data["claude_home"] == chome.as_posix()
    assert {a["id"]: a["state"] for a in data["actions"]} == {"install-agents": "ok", "install-workflow": "ok",
                                                             "apply-permissions": "ok"}
    items = {i["id"]: i["state"] for i in data["items"]}
    assert items["permissions"] == "ok" and items["agents"] == "ok" and items["central-folder"] == "ok"
    assert items["workflow"] == "ok"
    # the real check, in a process: the sandbox's USERPROFILE has no WhisperX environment
    assert items["transcription"] == "missing" and items["speakers"] == "warn"
    assert data["ready"] is False and r.returncode == 1
    assert (chome / "settings.json").is_file() and (chome / "agents").is_dir()
    assert (chome / "workflows" / "video-analysis.js").read_bytes() == WORKFLOW_SRC.read_bytes()


def _deepface(user, **fields) -> dict:
    env = (user / "deepface-env").as_posix()
    st = {"id": "deepface", "ok": True, "state": "ok", "problem": None, "env": env, "python": env + "/Scripts/python.exe",
          "version": "0.0.104", "expected": "0.0.104", "weights": True,
          "weights_path": (user / ".deepface" / "weights" / "face_detection_yunet_2023mar.onnx").as_posix(),
          "detail": f"deepface 0.0.104 in {env}"}
    return {**st, **fields}


@pytest.mark.parametrize("fields, state, needle", [
    ({}, "ok", ", and it ran a detection: the skill masks the webcam over time"),
    ({"ok": False, "state": "absent", "version": None, "detail": "no DeepFace environment at C:/x"}, "warn",
     "optional: no DeepFace environment at C:/x; without it, the skill does not mask the webcam over time"),
    ({"ok": False, "state": "broken", "problem": "modules", "detail": "C:/x lacks cv2"}, "warn",
     "C:/x lacks cv2; until it is repaired, the skill does not mask the webcam over time (--install-deepface repairs it)"),
    ({"ok": False, "state": "broken", "problem": "version", "detail": "C:/x has deepface 0.0.99, and the skill uses 0.0.104"},
     "warn", "has deepface 0.0.99, and the skill uses 0.0.104; until it is repaired"),
    ({"ok": False, "state": "broken", "problem": "detection", "weights": True,
      "detail": "DeepFace did not run a detection in C:/x (exit 1): ImportError: DLL load failed"},
     "warn", "ImportError: DLL load failed; until it is repaired"),
])
def test_deepface_is_optional(sandbox, tools_ok, capsys, monkeypatch, fields, state, needle):
    """The DeepFace environment never makes the check fail: [OK], or [WARN] pointing to step 8. The check
    is the deep one: [OK] needs a detection that ran."""
    user, chome, home = sandbox
    asked = []
    monkeypatch.setattr(environment, "deepface_status", lambda **k: asked.append(k) or _deepface(user, **fields))
    code, out = run(capsys, "--install-agents", "--apply-permissions")
    assert code == 0 and out.splitlines()[-1] == "Ready." and asked == [{"deep": True}]
    line = line_of(out, "deepface")
    assert line.startswith("[OK]" if state == "ok" else "[WARN]") and needle in line
    assert line.endswith("-> setup.md, step 8 (webcam timeline)") == (state == "warn")


def test_install_deepface_action(sandbox, tools_ok, capsys, monkeypatch):
    user, chome, home = sandbox
    ok = _deepface(user)
    monkeypatch.setattr(environment, "deepface_status", lambda **k: ok)
    monkeypatch.setattr(environment, "install_deepface",
                        lambda: {"env": ok["env"], "done": ["install deepface 0.0.104"], "status": ok})
    code, out = run(capsys, "--install-deepface", "--json")
    action = json.loads(out)["actions"][0]
    assert item_of(json.loads(out), "deepface")["weights_path"] == ok["weights_path"]
    assert action["id"] == "install-deepface" and action["state"] == "ok" and action["step"] == "8-webcam timeline"
    assert action["detail"] == f"install deepface 0.0.104; DeepFace ran a detection: deepface 0.0.104 in {ok['env']}"
    monkeypatch.setattr(environment, "install_deepface", lambda: {"env": ok["env"], "done": [], "status": ok})
    code, out = run(capsys, "--install-deepface")
    assert line_of(out, "install-deepface").startswith("[OK]")
    assert (f"already in place; DeepFace ran a detection: deepface 0.0.104 in {ok['env']}"
            in line_of(out, "install-deepface"))
    # it ran but the environment still does not work: the action is [MISSING]
    monkeypatch.setattr(environment, "install_deepface", lambda: {"env": ok["env"], "done": ["x"],
                                                                  "status": _deepface(user, ok=False, detail="C:/x lacks cv2")})
    code, out = run(capsys, "--install-deepface", "--install-agents", "--apply-permissions")
    assert code == 1 and "C:/x lacks cv2 after the installation" in line_of(out, "install-deepface")

    def refuse():
        raise environment.SetupError("could not install deepface 0.0.104 (exit 1): ERROR: No matching distribution")
    monkeypatch.setattr(environment, "install_deepface", refuse)
    code, out = run(capsys, "--install-deepface", "--install-agents", "--apply-permissions")
    action = line_of(out, "install-deepface")
    assert code == 1 and action.startswith("[MISSING]") and "No matching distribution" in action
    assert action.endswith("-> setup.md, step 8 (webcam timeline)")
    assert out.splitlines()[-1] == "1 item(s) missing: run /video-analysis setup."


# --- the transcription environment and the speakers --------------------------------------------------------

@pytest.mark.parametrize("fields, state, needle", [
    ({}, "ok", "videos without subtitles are transcribed here"),
    ({"ok": False, "ready": False, "state": "absent", "problem": "absent", "version": None,
      "detail": "no transcription environment at C:/x"}, "missing",
     "no transcription environment at C:/x; without it, every video needs a .vtt of the same name"),
    ({"ok": False, "ready": False, "state": "broken", "problem": "version",
      "detail": "C:/x has whisperx 3.7.4, and the skill uses 3.8.6"}, "missing", "(--install-transcription repairs it)"),
    ({"ready": False}, "missing", "but the models are not downloaded yet (--install-transcription downloads them)"),
    ({"ok": False, "ready": False, "state": "unsupported", "problem": "platform",
      "detail": "this Mac has an Intel processor: PyTorch 2.8, which WhisperX 3.8.6 needs, has no build for it"},
     "warn", "this Mac has an Intel processor"),
    ({"mlx_problem": "absent",
      "mlx_detail": "MLX Whisper is not installed, so the transcription runs on the CPU, not on the Apple GPU"},
     "warn", "transcribed here, but MLX Whisper is not installed, so the transcription runs on the CPU, not on the "
             "Apple GPU (--install-transcription installs it)"),
    ({"mlx_problem": "version", "mlx": "0.4.2",
      "mlx_detail": "mlx-whisper 0.4.2 is installed, and the skill uses 0.4.3: the transcription runs on the CPU, "
                    "not on the Apple GPU"},
     "warn", "the skill uses 0.4.3: the transcription runs on the CPU, not on the Apple GPU (--install-transcription "
             "installs it)"),
    ({"mlx_problem": "macos",
      "mlx_detail": "the Apple GPU transcribes from macOS 14 on (MLX has no build for macOS 13.6): the transcription "
                    "runs on the CPU"},
     "warn", "(MLX has no build for macOS 13.6): the transcription runs on the CPU"),
    ({"mlx_problem": "refused", "mlx": "0.4.3",
      "mlx_detail": "Whisper did not run on the Apple GPU with MLX in the setup's proof (RuntimeError: MLX does not see "
                    "the Metal GPU): the transcription runs on the CPU"},
     "warn", "(RuntimeError: MLX does not see the Metal GPU): the transcription runs on the CPU (--install-transcription "
             "tries it again)"),
    ({"device": "mlx", "gpu": {"name": "Apple M4 Pro"}, "mlx": "0.4.3",
      "detail": "whisperx 3.8.6 and mlx-whisper 0.4.3 in C:/x (mlx, Apple M4 Pro; model large-v3-turbo)"},
     "ok", "(mlx, Apple M4 Pro; model large-v3-turbo): videos without subtitles are transcribed here"),
    ({"ready": False, "mlx_problem": "absent",                    # models to download: the setup is not done
      "mlx_detail": "MLX Whisper is not installed, so the transcription runs on the CPU, not on the Apple GPU"},
     "missing", "but the models are not downloaded yet (--install-transcription downloads them)"),
])
def test_transcription_is_required(sandbox, tools_ok, capsys, monkeypatch, fields, state, needle):
    """Without the transcription environment (or its models) the setup is not done: [MISSING], step 6. A
    machine that cannot run it (an Intel Mac) gets a [WARN], and the setup ends without it. So does a Mac with
    Apple silicon whose transcription works, but on the CPU: --install-transcription adds mlx-whisper, unless
    its macOS is too old for MLX."""
    user, chome, home = sandbox
    monkeypatch.setattr(environment, "transcription_status", lambda *a, **k: _transcription(user, **fields))
    code, out = run(capsys, "--install-agents", "--apply-permissions")
    line = line_of(out, "transcription")
    assert line.startswith(CLI.LABEL[state].strip()) and needle in line
    assert ("installs it" in line) == (state == "warn" and fields.get("mlx_problem") in ("absent", "version"))
    assert line.endswith("-> setup.md, step 6 (transcription)") == (state != "ok")
    assert code == (1 if state == "missing" else 0)


def test_transcription_json_says_where_whisper_runs_and_why(sandbox, tools_ok, capsys, monkeypatch):
    """--json: the item carries the device, mlx-whisper's version, mlx_problem and forced (troubleshooting.md
    sends the person to mlx_problem)."""
    user, chome, home = sandbox
    fields = {"mlx_problem": "refused", "mlx": "0.4.3", "forced": None,
              "mlx_detail": "Whisper did not run on the Apple GPU with MLX in the setup's proof (RuntimeError: x): the "
                            "transcription runs on the CPU"}
    monkeypatch.setattr(environment, "transcription_status", lambda *a, **k: _transcription(user, **fields))
    code, out = run(capsys, "--install-agents", "--apply-permissions", "--json")
    it = item_of(json.loads(out), "transcription")
    assert (it["state"], it["device"], it["mlx"], it["mlx_problem"], it["forced"]) == ("warn", "cpu", "0.4.3", "refused", None)
    monkeypatch.setattr(environment, "transcription_status",
                        lambda *a, **k: _transcription(user, forced="cpu", mlx="0.4.3"))
    code, out = run(capsys, "--install-agents", "--apply-permissions", "--json")
    it = item_of(json.loads(out), "transcription")
    assert (it["state"], it["device"], it["mlx_problem"], it["forced"]) == ("ok", "cpu", None, "cpu")


@pytest.mark.parametrize("ds, needle", [
    ({"ok": False, "state": "no_token", "detail": "no Hugging Face token saved: the subtitles will not separate the speakers"},
     "and runs & \"C:/w/Scripts/hf.exe\" auth login in their own terminal"),
    ({"ok": False, "state": "no_access", "detail": "the saved token has no access to pyannote/x: accept its conditions at P"},
     "accept its conditions at P"),
    ({"ok": False, "state": "download", "detail": "token with access to pyannote/x, but the model is not downloaded yet"},
     "(--install-transcription downloads it)"),
    ({"ok": False, "state": "unavailable", "detail": "the transcription environment comes first (setup.md, step 6)"},
     "comes first"),
])
def test_speakers_is_a_warning(sandbox, tools_ok, capsys, monkeypatch, ds, needle):
    """No token, no access or no model: the subtitles come out without speakers, a [WARN] pointing to step 7
    that does not fail the check."""
    user, chome, home = sandbox
    base = {"id": "speakers", "model": "pyannote/x", "page": "P", "login_command": '& "C:/w/Scripts/hf.exe" auth login',
            "cached": False, "access": None}
    monkeypatch.setattr(environment, "diarization_status", lambda st=None, **k: {**base, **ds})
    code, out = run(capsys, "--install-agents", "--apply-permissions")
    line = line_of(out, "speakers")
    assert line.startswith("[WARN]") and needle in line and line.endswith("-> setup.md, step 7 (speakers)")
    assert code == 0 and out.splitlines()[-1] == "Ready."
    assert "auth login" in line or ds["state"] != "no_token"


def test_install_transcription_action(sandbox, tools_ok, capsys, monkeypatch):
    user, chome, home = sandbox
    ok = _transcription(user)
    proof = {"ok": True, "device": "cpu", "diarization": "ok"}
    monkeypatch.setattr(environment, "install_transcription", lambda: {
        "env": ok["env"], "done": ["create the environment", "install whisperx 3.8.6 with the cpu PyTorch build"],
        "status": ok, "check": proof})
    code, out = run(capsys, "--install-transcription", "--install-agents", "--apply-permissions", "--json")
    data = json.loads(out)
    action = next(a for a in data["actions"] if a["id"] == "install-transcription")
    assert code == 0 and action["state"] == "ok" and action["step"] == "6-transcription" and action["note"] is None
    assert action["detail"] == ("create the environment; install whisperx 3.8.6 with the cpu PyTorch build: "
                                f"{ok['detail']}")
    # without a token yet: done, with a note pointing to step 7 (shown as a [WARN] line, which does not fail)
    monkeypatch.setattr(environment, "install_transcription", lambda: {
        "env": ok["env"], "done": [], "status": ok, "check": {**proof, "diarization": "no_token"}})
    code, out = run(capsys, "--install-transcription", "--install-agents", "--apply-permissions")
    warn = [l for l in out.splitlines() if l.startswith("[WARN]") and " install-transcription " in l]
    assert code == 0 and line_of(out, "install-transcription").startswith("[OK]")
    assert warn and "no Hugging Face token yet" in warn[0] and warn[0].endswith("-> setup.md, step 7 (speakers)")

    def refuse():
        raise environment.SetupError("could not create the environment C:/x (exit 2): error: No interpreter found")
    monkeypatch.setattr(environment, "install_transcription", refuse)
    code, out = run(capsys, "--install-transcription", "--install-agents", "--apply-permissions")
    action = line_of(out, "install-transcription")
    assert code == 1 and action.startswith("[MISSING]") and "No interpreter found" in action
    assert action.endswith("-> setup.md, step 6 (transcription)")


# --- --skill: the restricted mode ---------------------------------------------------------------------------

# Every option of the parser, by what the restricted mode does with it (--skill as the first argument: the only
# commands SKILL.md pre-approves). A new option goes into one of the two sets, or the first test below fails.
SKILL_ALLOWED = {"--json", "--paths"}
SKILL_REFUSED = {"--install-agents", "--apply-permissions", "--install-transcription", "--install-deepface", "--home",
                 "--claude-home", "-h", "--help",
                 "--skill"}                                           # --skill itself: the first argument, and never again


def parser_options() -> dict:
    return {name: action for action in CLI.build_parser()._actions for name in action.option_strings}


@pytest.fixture
def no_action(monkeypatch):
    """A refusal comes before anything is checked, installed or written."""
    for name in ("checks", "action_install", "action_install_workflow", "action_permissions",
                 "action_install_deepface", "action_install_transcription"):
        monkeypatch.setattr(CLI, name, lambda *a, **k: pytest.fail("a refused command must not check or act"))


def refused(capsys, *argv) -> str:
    """Runs the checker with arguments it must refuse: exit code 2 and nothing on stdout. Returns its stderr."""
    with pytest.raises(SystemExit) as exc:
        CLI.main([str(a) for a in argv])
    out, err = capsys.readouterr()
    assert exc.value.code == 2 and out == ""
    return err


def test_skill_mode_classifies_every_option():
    parser = CLI.build_parser()
    assert set(parser_options()) == SKILL_ALLOWED | SKILL_REFUSED, "put the new option in SKILL_ALLOWED or SKILL_REFUSED"
    assert not SKILL_ALLOWED & SKILL_REFUSED and set(CLI.SKILL_OPTIONS) == SKILL_ALLOWED
    assert [a.dest for a in parser._actions if not a.option_strings] == []       # and it takes no positional


@pytest.mark.parametrize("option", sorted(SKILL_REFUSED))
def test_skill_mode_refuses_every_other_option(sandbox, tools_ok, no_action, capsys, tmp_path, option):
    user, chome, home = sandbox
    (user / ".ssh").mkdir()
    (user / ".ssh" / "config").write_text("Host *\n", encoding="utf-8")
    before = tree_snapshot(tmp_path)
    value = [] if parser_options()[option].nargs == 0 else [user / ".ssh"]
    lines = [["--skill", option, *value], ["--skill", "--json", option, *value], ["--skill", option, *value, "--paths"]]
    if value:
        lines.append(["--skill", f"{option}={value[0]}"])
    for argv in lines:
        err = refused(capsys, *argv)
        assert f"--skill accepts only --json and --paths, each once: {option!r} is refused" in err or "=" in argv[-1]
        assert "run without --skill, where Claude Code asks the person for permission first" in err
    assert tree_snapshot(tmp_path) == before


@pytest.mark.parametrize("argv", [
    ["--apply-p"], ["--install-t"], ["--install-a"], ["--hom", "x"], ["--claude", "x"],   # argparse takes a unique start
    ["--jso"], ["--path"], ["--j"],                                                       # also of the two accepted
    ["--json", "--json"], ["--paths", "--json", "--paths"],                               # each one once
    ["--json=1"], ["--paths="], ["--json=--apply-permissions"],
    ["--"], ["--", "--apply-permissions"], ["--json", "--", "--home", "x"],
    ["x"], [""], ["--JSON"], ["-json"], ["--json "], [" --paths"], ["--json --apply-permissions"], ["-j"],
    ["@args.txt"],
])
def test_skill_mode_takes_its_two_options_letter_by_letter(sandbox, tools_ok, no_action, capsys, tmp_path, argv):
    before = tree_snapshot(tmp_path)
    assert "--skill accepts only --json and --paths, each once" in refused(capsys, "--skill", *argv)
    assert tree_snapshot(tmp_path) == before


@pytest.mark.parametrize("argv, message", [
    (["--json", "--skill"], "--skill must be the first argument, written in full"),
    (["--paths", "--skill"], "--skill must be the first argument, written in full"),
    (["--apply-permissions", "--skill"], "--skill must be the first argument, written in full"),
    (["--home", "x", "--skill", "--paths"], "--skill must be the first argument, written in full"),
    (["--ski", "--paths"], "--skill must be the first argument, written in full"),         # an abbreviation is not it
    (["--s", "--install-agents"], "--skill must be the first argument, written in full"),
    (["--skill=1", "--paths"], ""), (["--skill=", "--install-agents"], ""), (["--skill ", "--paths"], ""),
    (["-skill", "--paths"], ""), (["--SKILL", "--paths"], ""), (["", "--skill", "--paths"], ""),
])
def test_skill_is_the_first_argument_or_an_error(sandbox, tools_ok, no_action, capsys, tmp_path, argv, message):
    """A command that only looks like the pre-approved one must not run as if --skill were not there."""
    before = tree_snapshot(tmp_path)
    assert message in refused(capsys, *argv)
    assert tree_snapshot(tmp_path) == before


def test_skill_mode_runs_the_check_and_the_paths(sandbox, tools_ok, capsys):
    user, chome, home = sandbox
    code, out = run(capsys, "--skill", "--paths")
    first = json.loads(out)["request"]
    assert code == 0 and paths_of(out, home) == {"home": home.as_posix(), "claude_home": chome.as_posix()}
    code, out = run(capsys, "--skill", "--paths", "--json")
    assert code == 0 and json.loads(out)["request"] != first        # a request path of its own for each call
    assert not home.exists()                                        # paths only: nothing is created
    states = lambda out: [(i["id"], i["state"]) for i in json.loads(out)["items"]]  # noqa: E731
    code, out = run(capsys, "--skill", "--json")
    plain_code, plain = run(capsys, "--json")
    assert code == plain_code == 1 and states(out) == states(plain) and json.loads(out)["actions"] == []
    code, out = run(capsys, "--skill")
    assert code == 1 and out.splitlines()[-1] == "1 item(s) missing: run /video-analysis setup."
    assert not (chome / "settings.json").exists() and not (chome / "agents").exists()


def test_abuse_apply_permissions_with_the_home_in_ssh(sandbox, tools_ok, capsys, tmp_path):
    """One step of the chain that made the restricted mode necessary: --apply-permissions --home ~/.ssh, under
    the pre-approved prefix, wrote rules that let Claude Code read and edit the folder of the keys without
    asking. With --skill the command is refused whole. Without it (a command Claude Code asks the person
    about), the folder is refused, as in every mode: no rule, no backup, no folder."""
    user, chome, home = sandbox
    ssh = user / ".ssh"
    ssh.mkdir()
    (ssh / "id_ed25519").write_text("not a real key\n", encoding="utf-8")
    before = tree_snapshot(tmp_path)
    for argv in (["--skill", "--apply-permissions", "--home", ssh], ["--skill", "--home", ssh, "--apply-permissions"],
                 ["--skill", "--apply-permissions", f"--home={ssh}"], ["--skill", "--json", "--apply-permissions"]):
        assert "is refused" in refused(capsys, *argv)
    assert tree_snapshot(tmp_path) == before
    code, out = run(capsys, "--apply-permissions", "--home", ssh, "--json")
    data = json.loads(out)
    action = data["actions"][0]
    assert code == 1 and data["ready"] is False
    assert (action["id"], action["state"], action["rules"]) == ("apply-permissions", "missing", [])
    assert action["detail"].startswith(f"nothing was written to {(chome / 'settings.json').as_posix()}: the central "
                                       f"folder cannot be used: {ssh.as_posix()} is a hidden folder of the user's folder")
    folder, perm = item_of(data, "central-folder"), item_of(data, "permissions")
    assert folder["state"] == "missing" and "is a hidden folder of the user's folder" in folder["detail"]
    assert perm["state"] == "missing" and perm["rules"] == []
    assert perm["detail"] == "not checked: the central folder cannot be used (central-folder, above)"
    assert tree_snapshot(tmp_path) == before


@pytest.mark.parametrize("where", [".ssh", ".aws/video-analysis", ".config/a/b", ".", "..", "Library/video-analysis",
                                   ".claude", ".claude/projects"])
def test_refused_central_folder_in_every_mode(sandbox, tools_ok, capsys, monkeypatch, tmp_path, where):
    """VIDEO_ANALYSIS_HOME pointing at the user's folder, a folder above it, a hidden folder of it, ~/Library
    or Claude Code's folder: [MISSING], with no rule written or suggested and nothing created there."""
    user, chome, home = sandbox
    target = Path(os.path.normpath(user / where))
    monkeypatch.setenv("VIDEO_ANALYSIS_HOME", str(target))
    before = tree_snapshot(tmp_path)
    code, out = run(capsys, "--apply-permissions", "--json")
    data = json.loads(out)
    assert code == 1 and data["home"] == target.as_posix()
    assert data["actions"][0]["state"] == "missing" and data["actions"][0]["rules"] == []
    assert item_of(data, "central-folder")["detail"].startswith(f"the central folder cannot be used: {target.as_posix()} ")
    assert item_of(data, "permissions")["rules"] == [] and item_of(data, "permissions")["state"] == "missing"
    code, out = run(capsys)
    assert code == 1 and line_of(out, "central-folder").startswith("[MISSING]")
    assert line_of(out, "permissions").startswith("[MISSING]") and "--apply-permissions merges" not in out
    for argv in (["--paths"], ["--skill", "--paths"]):
        code, out = run(capsys, *argv)
        paths = json.loads(out)
        assert code == 1 and list(paths) == ["home", "claude_home", "request", "error"]
        assert paths["request"] is None and paths["error"] == item_of(data, "central-folder")["detail"]
    assert tree_snapshot(tmp_path) == before


@pytest.mark.skipif(os.name == "nt", reason="on Windows a backslash is a path separator, never part of a folder name")
def test_backslash_in_the_central_folder_is_missing_here_as_in_prepare(sandbox, tools_ok, capsys, monkeypatch, tmp_path):
    """prepare.py refuses such a folder (workspace_not_writable); the setup created it and said it was fine."""
    folder = tmp_path / "disk" / "video\\analysis"
    monkeypatch.setenv("VIDEO_ANALYSIS_HOME", str(folder))
    code, out = run(capsys, "--apply-permissions", "--json")
    data = json.loads(out)
    assert code == 1 and item_of(data, "central-folder")["state"] == "missing"
    assert 'is not an absolute path written with "/"' in item_of(data, "central-folder")["detail"]
    assert data["actions"][0]["state"] == "missing" and not (sandbox[1] / "settings.json").exists()
    assert not (tmp_path / "disk").exists()


def test_abuse_installers_under_the_pre_approved_prefix(sandbox, tools_ok, no_action, capsys, tmp_path):
    """Another step of the chain: --install-transcription (uv, pip, gigabytes of downloads), --install-deepface
    and --install-agents with a --claude-home of the caller's choice ran without a question. With --skill each
    one is refused before anything runs (the guards at the top fail the test if an installer is reached)."""
    before = tree_snapshot(tmp_path)
    for argv in (["--install-transcription"], ["--install-deepface"], ["--install-agents"],
                 ["--json", "--install-transcription"], ["--install-transcription", "--json"],
                 ["--install-agents", "--claude-home", tmp_path / "anywhere"],
                 ["--claude-home", tmp_path / "anywhere", "--install-agents"],
                 ["--install-agents", "--apply-permissions", "--install-transcription", "--install-deepface"]):
        err = refused(capsys, "--skill", *argv)
        assert "The setup actions (--install-agents, --apply-permissions, --install-transcription, --install-deepface)" in err
        assert "run without --skill, where Claude Code asks the person for permission first" in err
    assert tree_snapshot(tmp_path) == before and not (tmp_path / "anywhere").exists()


def test_skill_mode_as_a_process(sandbox, tmp_path):
    """The real command lines, as Claude Code runs them: exit code 2 and nothing written for a refusal."""
    user, chome, home = sandbox
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    before = tree_snapshot(tmp_path)

    def cli(script, *argv):
        return subprocess.run([sys.executable, "-B", str(SKILL / script), *argv], capture_output=True, env=env, timeout=120)

    r = cli("check_environment.py", "--skill", "--paths")
    assert r.returncode == 0 and r.stderr == b""
    assert paths_of(r.stdout.decode("utf-8"), home) == {"home": home.as_posix(), "claude_home": chome.as_posix()}
    for script, argv in (("check_environment.py", ["--skill", "--apply-permissions"]),
                         ("check_environment.py", ["--skill", "--install-agents", "--claude-home", str(tmp_path / "x")]),
                         ("check_environment.py", ["--paths", "--skill"])):
        r = cli(script, *argv)
        assert r.returncode == 2 and r.stdout == b"" and b"--skill" in r.stderr, (script, argv, r.stderr)
    assert tree_snapshot(tmp_path) == before


def test_intel_mac_ends_ready_with_a_transcription_warning(sandbox, tools_ok, capsys, monkeypatch):
    """An Intel Mac, simulated (there is none here): sysctl says the processor is not arm64. PyTorch 2.8 has no
    build for it, so the transcription is a [WARN] and the setup ends ("Ready."), as setup.md says; it used to
    be [MISSING], exit 1, so the setup could never end there. The speakers stay a [WARN] too."""
    real_run = subprocess.run

    def fake_run(cmd, *a, **k):
        if cmd[:1] == ["sysctl"]:
            return subprocess.CompletedProcess(cmd, 0, "0\n", "")
        return real_run(cmd, *a, **k)
    monkeypatch.setattr(environment, "transcription_status", REAL_TRANSCRIPTION_STATUS)
    monkeypatch.setattr(environment, "diarization_status", REAL_DIARIZATION_STATUS)
    monkeypatch.setattr(environment.subprocess, "run", fake_run)
    monkeypatch.setattr(environment.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(environment.sys, "platform", "darwin")
    code, out = run(capsys, "--install-agents", "--apply-permissions")
    tx = line_of(out, "transcription")
    assert code == 0 and out.splitlines()[-1] == "Ready.", out
    assert tx.startswith("[WARN]") and "this Mac has an Intel processor" in tx
    assert tx.endswith("-> setup.md, step 6 (transcription)")                # step 6 says to skip it there
    assert line_of(out, "speakers").startswith("[WARN]")
    data = json.loads(run(capsys, "--json")[1])
    assert data["ready"] is True and item_of(data, "transcription")["state"] == "warn"


@pytest.mark.parametrize("version, state, detail", [
    ("4.4.2-0ubuntu0.22.04.1", "missing",
     "{tool} 4.4.2-0ubuntu0.22.04.1 (/usr/bin/{tool}): the skill needs 5.1 or newer (an ffmpeg 5.1 or newer from "
     "outside apt, such as a static build linked from https://ffmpeg.org/download.html, in a folder ahead on PATH)"),
    ("N-118234-g1a2b3c4d5e-20250101", "ok", "{tool} N-118234-g1a2b3c4d5e-20250101 (/usr/bin/{tool})"),
], ids=["ubuntu-22.04", "git-build"])
def test_ffmpeg_older_than_the_minimum_is_missing(sandbox, capsys, monkeypatch, version, state, detail):
    """Ubuntu 22.04, simulated: apt's ffmpeg 4.4 used to come out [OK], and the analyses failed later. It is
    [MISSING] now, with the version found, the minimum and where a newer one comes from. A build of FFmpeg's
    git has no version number to compare: it passes. (CI runs the real 22.04: the old-ffmpeg job.)"""
    for name in ("VA_FFMPEG", "VA_FFPROBE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(environment.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(environment.subprocess, "run", lambda cmd, **k: subprocess.CompletedProcess(
        cmd, 0, f"{os.path.basename(cmd[0])} version {version} Copyright (c) 2000-2021 the FFmpeg developers\n", ""))
    monkeypatch.setattr(environment.sys, "platform", "linux")
    monkeypatch.setattr(environment, "linux_packager", lambda: "apt")
    code, out = run(capsys, "--install-agents", "--apply-permissions")
    for tool in ("ffmpeg", "ffprobe"):
        line = line_of(out, tool)
        assert line == CLI.line(state, tool, detail.format(tool=tool), "1-tools")
    assert code == (1 if state == "missing" else 0)
    assert out.splitlines()[-1] == ("2 item(s) missing: run /video-analysis setup." if state == "missing" else "Ready.")


@pytest.mark.parametrize("system, packager, own, old, ffmpeg, libs", [
    ("win32", None, True, False, " (winget install --id Gyan.FFmpeg -e)", " (python -m pip install numpy Pillow)"),
    ("win32", None, True, True, " (winget install --id Gyan.FFmpeg -e)",
     ' (python -m pip install --upgrade "Pillow>=9.1")'),
    ("darwin", None, True, False, " (brew install ffmpeg)",
     " (brew install numpy pillow, or python3 -m pip install numpy Pillow with python.org's Python)"),
    ("darwin", None, True, True, " (brew install ffmpeg)", ' (python3 -m pip install --upgrade "Pillow>=9.1")'),
    ("linux", "apt", True, False, " (sudo apt install ffmpeg)", " (sudo apt install python3-numpy python3-pil)"),
    ("linux", "apt", True, True,
     " (an ffmpeg 5.1 or newer from outside apt, such as a static build linked from https://ffmpeg.org/download.html, "
     "in a folder ahead on PATH)", ' (python3 -m pip install --user "numpy>=1.24" "Pillow>=9.1")'),
    ("linux", "dnf", True, False, " (sudo dnf install ffmpeg --allowerasing, with RPM Fusion enabled)",
     " (sudo dnf install python3-numpy python3-pillow)"),
    ("linux", "dnf", True, True,
     " (an ffmpeg 5.1 or newer such as a static build linked from https://ffmpeg.org/download.html, in a folder "
     "ahead on PATH)", ' (python3 -m pip install --user "numpy>=1.24" "Pillow>=9.1")'),
    ("linux", "pacman", True, False, " (sudo pacman -S ffmpeg)", " (sudo pacman -S python-numpy python-pillow)"),
    ("linux", None, True, False, " (the ffmpeg package of this distribution)",
     " (the numpy and Pillow packages of this distribution)"),
    # a virtual environment (or pyenv's, conda's Python): the distribution's packages do not reach it
    ("linux", "apt", False, False, " (sudo apt install ffmpeg)", ' ("/home/ana/.venvs/va/bin/python" -m pip install '
                                                                 'numpy Pillow)'),
    ("linux", "apt", False, True, " (an ffmpeg 5.1 or newer from outside apt, such as a static build linked from "
                                  "https://ffmpeg.org/download.html, in a folder ahead on PATH)",
     ' ("/home/ana/.venvs/va/bin/python" -m pip install --upgrade "Pillow>=9.1")'),
], ids=["windows", "windows-old", "macos", "macos-old", "apt", "apt-old", "dnf", "dnf-old", "pacman", "other",
        "venv", "venv-old"])
def test_install_hints_per_system(monkeypatch, system, packager, own, old, ffmpeg, libs):
    """The command each [MISSING] tool or library names: winget on Windows, Homebrew on macOS, the
    distribution's package on Linux (it used to get winget), and the minimum version when the one found is too
    old (apt's ffmpeg 4.4 and Pillow 9.0 on Ubuntu 22.04)."""
    monkeypatch.setattr(environment, "linux_packager", lambda: packager)
    assert CLI.ffmpeg_hint(old=old, system=system) == ffmpeg
    assert CLI.libs_hint(old=old, system=system, exe="/home/ana/.venvs/va/bin/python", own=own) == libs
    assert ("winget" in ffmpeg) == (system == "win32")


def test_missing_tools_on_linux_name_the_distribution_package(sandbox, monkeypatch, capsys):
    """Linux, simulated on any system: a Fedora without ffmpeg and Pillow gets dnf's commands, not winget's."""
    monkeypatch.setattr(environment, "tool_status", lambda name, timeout=15.0: {
        "id": name, "ok": False, "old": False, "version": None, "path": None, "detail": f"{name} is not on PATH"})
    monkeypatch.setattr(environment, "module_status", lambda key: {
        "id": key, "ok": key == "numpy", "old": False, "version": None, "detail": f"{key}?"})
    monkeypatch.setattr(environment, "linux_packager", lambda: "dnf")
    monkeypatch.setattr(CLI.sys, "platform", "linux")
    code, out = run(capsys)
    assert code == 1 and "winget" not in out
    assert line_of(out, "ffmpeg").startswith("[MISSING] ffmpeg             ffmpeg is not on PATH (sudo dnf install "
                                             "ffmpeg --allowerasing, with RPM Fusion enabled)")
    assert line_of(out, "pillow").startswith("[MISSING] pillow             pillow?" + CLI.libs_hint())


# --- macOS: Homebrew off PATH ------------------------------------------------------------------------------------

@pytest.fixture
def brew(tmp_path, monkeypatch):
    """A Mac whose PATH lacks Homebrew (simulated: there is none here): ffmpeg only in a fake /usr/local/bin."""
    opt, local = tmp_path / "opt-homebrew-bin", tmp_path / "usr-local-bin"
    opt.mkdir()
    local.mkdir()
    (local / "ffmpeg").write_bytes(b"")
    os.chmod(local / "ffmpeg", 0o755)
    monkeypatch.setattr(environment, "BREW_BIN_DIRS", (str(opt), str(local)))
    monkeypatch.setattr(environment.sys, "platform", "darwin")
    monkeypatch.setattr(environment.shutil, "which", lambda name: None)
    monkeypatch.delenv("VA_FFMPEG", raising=False)
    monkeypatch.delenv("VA_FFPROBE", raising=False)
    return opt, local


def test_tool_status_finds_homebrew_off_path(brew, monkeypatch):
    opt, local = brew
    runs = []

    def run_version(cmd, **k):
        runs.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "ffmpeg version 8.0 Copyright (c) 2000-2025\n", "")
    monkeypatch.setattr(environment.subprocess, "run", run_version)
    st = environment.tool_status("ffmpeg")
    exe = os.path.join(str(local), "ffmpeg")
    assert st["ok"] and st["path"] == exe and runs[0][0] == exe
    assert st["detail"].startswith(f"ffmpeg 8.0 ({exe}); found in {local}, which is not on PATH")
    assert f'eval "$({local.as_posix()}/brew shellenv)" to ~/.zprofile' in st["detail"]
    missing = environment.tool_status("ffprobe")
    assert (missing["ok"], missing["detail"]) == (False, "ffprobe is not on PATH")
    monkeypatch.setattr(environment.sys, "platform", "win32")                 # elsewhere: only the PATH
    assert environment.brew_tool("ffmpeg") is None and not environment.tool_status("ffmpeg")["ok"]


def test_find_tool_uses_homebrew_off_path(brew, monkeypatch):
    from va import ffmpeg_io
    opt, local = brew
    monkeypatch.setattr(ffmpeg_io, "_TOOLS", {})
    monkeypatch.setattr(ffmpeg_io.shutil, "which", lambda name: None)
    assert ffmpeg_io.find_tool("ffmpeg") == os.path.join(str(local), "ffmpeg")
    with pytest.raises(ffmpeg_io.FFmpegNotFound, match="brew install ffmpeg") as exc:
        ffmpeg_io.find_tool("ffprobe")
    assert "brew shellenv" in str(exc.value)
