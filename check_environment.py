"""Checks whether this machine is ready for the video-analysis skill (procedure in setup.md).

Read-only, except with the four action options, which the setup runs after the person's "yes":

    python check_environment.py                          # full check
    python check_environment.py --json                   # same thing, in machine format
    python check_environment.py --paths                  # only {"home", "claude_home", "request"} in JSON: no check, nothing created
    python check_environment.py --skill [--json|--paths] # the restricted mode, the one SKILL.md pre-approves: nothing else is accepted
    python check_environment.py --install-agents         # copies the 2 roles to ~/.claude/agents and the workflow to ~/.claude/workflows
    python check_environment.py --apply-permissions      # backup of settings.json and merge of the 6 Read/Edit/Write rules
    python check_environment.py --install-transcription  # the WhisperX environment of the videos without subtitles (GBs)
    python check_environment.py --install-deepface       # optional: the DeepFace environment of the webcam timeline (about 350 MB)
    python check_environment.py --home FOLDER            # another central folder (default: VIDEO_ANALYSIS_HOME or %USERPROFILE%\\video-analysis)
    python check_environment.py --claude-home FOLDER     # another Claude Code folder (default: VA_CLAUDE_HOME, CLAUDE_CONFIG_DIR or %USERPROFILE%\\.claude)

On macOS the command is ``python3``.

--skill must be the first argument. With it only --json and --paths are accepted: the four actions, --home
and --claude-home are refused (exit code 2). SKILL.md pre-approves only the commands that start with it, so
from Claude Code an action is always a command of its own, for which Claude Code asks the person first.

--paths also prints "request": a request path of its own for this call, <home>/requests/request-<UTC
date>T<time>Z-<6 hex>.md (the skill writes the request there and passes it to prepare.py --skill --request).

The central folder is refused, here and in prepare.py (va.environment.workspace_refusal), when it is the root
of a disk, the user's folder or a folder above it, a hidden folder directly inside the user's folder
(~/.ssh, ~/.aws, ~/.config...) or ~/Library, the skill's own folder or Claude Code's, or a folder inside or
above one of these two; and, on macOS and Linux, when a folder name in its path has a "\\". central-folder
and permissions then come out [MISSING], --apply-permissions writes nothing, and --paths prints "request":
null with the reason under "error" (exit code 1).

Items: python (3.10+), ffmpeg and ffprobe (5.1+), numpy, pillow (9.1+), central-folder, permissions and
transcription come out [OK] or [MISSING] (transcription [WARN] on an Intel Mac, which cannot run it, and on a
Mac with Apple silicon whose transcription runs on the CPU instead of the GPU; a
version that cannot be read counts as new enough); each [MISSING] tool or library names the command that
installs it on this system; agents and workflow come out [OK] or [WARN] (without the copies, the skill runs in
inline mode and passes the script inline to the Workflow); speakers comes out [OK] or [WARN] (without a
Hugging Face token with access to the pyannote model, the subtitles the skill makes do not separate the
speakers); deepface comes out [OK] or [WARN] (optional: without it, the skill does not mask the webcam over
time; [OK] only when DeepFace, in the version the setup installs and with intact YuNet weights, runs a
detection, a few seconds). Each [MISSING]/[WARN] points to the setup.md step that resolves it. When
--install-agents changes the saved workflow, a [WARN] (in --json, the action's note field) reminds that the
open Claude Code session may keep the previous version in memory.

--install-transcription creates %USERPROFILE%\\whisperx-env (or the folder in VA_WHISPERX_ENV) with uv and its
own Python 3.12, installs whisperx 3.8.6 and the PyTorch build of this machine (CUDA by the NVIDIA driver,
else CPU) and, on a Mac with Apple silicon and macOS 14 or newer, mlx-whisper 0.4.3 with MLX 0.32.5, which runs Whisper on the
GPU; downloads NLTK's punkt into it and proves it all with scripts/transcribe.py --check, which
downloads the Whisper model, the alignment model of each language in TRANSCRIBE_DEFAULTS["setup_languages"]
(today Portuguese's) and, with a token, pyannote's (to the Hugging Face cache). It skips what is already
there. It takes several GB and can take tens of minutes.

--install-deepface creates %USERPROFILE%\\deepface-env (or the folder in VA_DEEPFACE_ENV) with
``python -m venv``, installs deepface==0.0.104 in it and downloads the YuNet weights to
%USERPROFILE%\\.deepface\\weights (or DEEPFACE_HOME), skipping what is already there (damaged weights are
downloaded again). Then DeepFace runs a detection, always; if it fails, deepface itself is reinstalled
(its dependencies are not resolved again) and the detection runs again. Without ensurepip (Debian and
Ubuntu without python3-venv) nothing is created, a creation that fails halfway leaves nothing behind, and an
environment without pip is made again. The environment takes about 350 MB on disk, and pip can take several
minutes.

Exit code 0 = ready (a warning does not count), 1 = something is missing, 2 = arguments not accepted. A
Python older than 3.10 cannot run the checks: with any option, the output is then the python line alone, as
[MISSING], and the exit code 1.
"""
import sys

sys.dont_write_bytecode = True

import argparse  # noqa: E402
import json  # noqa: E402
from pathlib import Path  # noqa: E402

SKILL = Path(__file__).resolve().parent
if str(SKILL / "scripts") not in sys.path:
    sys.path.insert(0, str(SKILL / "scripts"))

import va  # noqa: E402

if va.old_python():     # before any other import of the skill: what follows (this file included) needs 3.10
    print(va.old_python())
    sys.exit(1)

from va import environment, runs  # noqa: E402
from va.common import as_posix, setup_console, workspace_home  # noqa: E402

SKILL_OPTIONS = ("--json", "--paths")   # all that the restricted mode (--skill first) accepts

STEPS = {
    "python": "1-tools", "ffmpeg": "1-tools", "ffprobe": "1-tools",
    "numpy": "2-libraries", "pillow": "2-libraries",
    "central-folder": "3-central folder",
    "agents": "4-agents", "install-agents": "4-agents",
    "workflow": "4-agents", "install-workflow": "4-agents",
    "permissions": "5-permissions", "apply-permissions": "5-permissions",
    "transcription": "6-transcription", "install-transcription": "6-transcription",
    "speakers": "7-speakers",
    "deepface": "8-webcam timeline", "install-deepface": "8-webcam timeline",
}
LABEL = {"ok": "[OK]     ", "missing": "[MISSING]", "warn": "[WARN]   "}
# The Workflow keeps in memory, per session, the saved workflow it has already read: once the file is
# replaced, the name keeps running the previous version until Claude Code reopens (step 6 of SKILL.md).
NOTE_WORKFLOW = ("this Claude Code session may keep the previous version of the workflow in memory (or not "
                 "even know the name): close and reopen Claude Code; until then, the skill passes the script "
                 "inline or in scriptPath, without using the name (step 6 of SKILL.md)")


def item(ident: str, state: str, detail: str, **extra) -> dict:
    return {"id": ident, "state": state, "detail": detail, "step": STEPS.get(ident), **extra}


def _least(key: str) -> str:
    return ".".join(str(n) for n in environment.MIN_VERSIONS[key])


def ffmpeg_hint(old: bool = False, system: str | None = None) -> str:
    """The command that installs ffmpeg and ffprobe on this system (``old``: the ones found are older than the
    minimum): winget on Windows, Homebrew on macOS, the distribution's package on Linux, except where that one
    is too old (apt's on Ubuntu 22.04 and Debian 11)."""
    system = system or sys.platform
    if system == "win32":
        return " (winget install --id Gyan.FFmpeg -e)"
    if system == "darwin":
        return " (brew install ffmpeg)"
    packager = environment.linux_packager()
    if old:
        where = "from outside apt, " if packager == "apt" else ""
        return (f" (an ffmpeg {_least('ffmpeg')} or newer {where}such as a static build linked from "
                "https://ffmpeg.org/download.html, in a folder ahead on PATH)")
    return {"apt": " (sudo apt install ffmpeg)",
            "dnf": " (sudo dnf install ffmpeg --allowerasing, with RPM Fusion enabled)",
            "pacman": " (sudo pacman -S ffmpeg)"}.get(packager, " (the ffmpeg package of this distribution)")


def libs_hint(old: bool = False, system: str | None = None, exe: str | None = None, own: bool | None = None) -> str:
    """The command that installs numpy and Pillow (``old``: Pillow is older than the minimum) for the Python
    being checked: pip on Windows, Homebrew on macOS. On Linux, the distribution's packages when it is the
    distribution's own Python (``own``: /usr, not a virtual environment), else pip into this one (``exe``: a
    virtual environment, pyenv's, conda's), which the distribution's packages do not reach."""
    system = system or sys.platform
    pillow = f'"Pillow>={_least("pillow")}"'
    if system == "win32":
        return f" (python -m pip install --upgrade {pillow})" if old else " (python -m pip install numpy Pillow)"
    if system == "darwin":
        return (f" (python3 -m pip install --upgrade {pillow})" if old else
                " (brew install numpy pillow, or python3 -m pip install numpy Pillow with python.org's Python)")
    exe = exe or sys.executable or "python3"
    if own is None:
        own = sys.prefix == sys.base_prefix == "/usr"
    if not own:
        return f' ("{exe}" -m pip install --upgrade {pillow})' if old else f' ("{exe}" -m pip install numpy Pillow)'
    if old:   # apt's 9.0 on Ubuntu 22.04: pip puts a newer one in the user's folder, ahead of it (setup.md, step 2)
        return f' (python3 -m pip install --user "numpy>=1.24" {pillow})'
    return {"apt": " (sudo apt install python3-numpy python3-pil)",
            "dnf": " (sudo dnf install python3-numpy python3-pillow)",
            "pacman": " (sudo pacman -S python-numpy python-pillow)"}.get(
        environment.linux_packager(), " (the numpy and Pillow packages of this distribution)")


def line(state: str, ident: str, detail: str, step: str | None) -> str:
    suffix = ""
    if state in ("missing", "warn") and step:
        number, name = step.split("-", 1)
        suffix = f"  -> setup.md, step {number} ({name})"
    return f"{LABEL[state]} {ident:<18} {detail}{suffix}"


def action_install(chome: Path) -> dict:
    try:
        r = environment.install_agents(SKILL, chome)
    except OSError as exc:
        return item("install-agents", "missing", f"could not copy the roles to {as_posix(chome / 'agents')}: {exc}")
    if r["copied"]:
        txt = (f"{len(r['copied'])} role(s) copied to {r['dir']} ({', '.join(r['copied'])}); "
               "close and reopen Claude Code to load them (until then the skill runs in inline mode)")
    else:
        txt = f"the roles were already identical in {r['dir']}"
    return item("install-agents", "ok", txt, copied=r["copied"], unchanged=r["unchanged"])


def action_install_workflow(chome: Path) -> dict:
    try:
        r = environment.install_workflow(SKILL, chome)
    except OSError as exc:
        return item("install-workflow", "missing",
                    f"could not copy the workflow to {as_posix(chome / 'workflows')}: {exc}")
    if r["copied"]:
        txt = f"workflow copied to {r['path']}; in a new session, the Workflow calls it by the name video-analysis"
    else:
        txt = f"the workflow was already identical in {r['path']}"
    return item("install-workflow", "ok", txt, path=r["path"], copied=r["copied"],
                note=NOTE_WORKFLOW if r["copied"] else None)


def action_permissions(home: Path, chome: Path) -> dict:
    target = chome / "settings.json"
    refused = environment.workspace_refusal(home, chome)
    if refused:     # never a rule for the user's folder, ~/.ssh, the skill's folder...: the same rule as prepare.py
        return item("apply-permissions", "missing", f"nothing was written to {as_posix(target)}: {refused}", rules=[])
    rules = environment.workspace_rules(home)
    if not rules:   # an empty merge would read as "the rules were already in" while the prompts go on
        perm = environment.permissions_status(home, chome)
        if perm["ok"]:
            return item("apply-permissions", "ok", f"nothing to add: the rules in {as_posix(target)} already cover "
                        f"{as_posix(home)}; nothing was written", added=[], backup=None, rules=rules)
        return item("apply-permissions", "missing",
                    f"no permission rule can name {as_posix(home)} (a network path, or the root of the disk), so "
                    f"nothing was written to {as_posix(target)}: point VIDEO_ANALYSIS_HOME to a folder on a local "
                    "disk", rules=rules)
    try:
        r = environment.merge_permissions(target, rules)
    except (environment.SetupError, OSError) as exc:
        return item("apply-permissions", "missing", str(exc), rules=rules)
    if r["changed"]:
        bak = f"; backup at {r['backup']}" if r["backup"] else " (new file)"
        txt = (f"{len(r['added'])} rule(s) added to {r['path']}{bak}; "
               "if the permission prompts continue, close and reopen Claude Code")
    else:
        txt = f"the rules were already in {r['path']}; nothing was written"
    return item("apply-permissions", "ok", txt, added=r["added"], backup=r["backup"], rules=rules)


def action_install_deepface() -> dict:
    try:
        r = environment.install_deepface()
    except (environment.SetupError, OSError) as exc:
        return item("install-deepface", "missing", str(exc))
    st = r["status"]
    if not st["ok"]:
        return item("install-deepface", "missing", f"{st['detail']} after the installation", done=r["done"])
    txt = ("; ".join(r["done"]) if r["done"] else "already in place") + f"; DeepFace ran a detection: {st['detail']}"
    return item("install-deepface", "ok", txt, done=r["done"], env=r["env"])


def action_install_transcription() -> dict:
    try:
        r = environment.install_transcription()
    except (environment.SetupError, OSError) as exc:
        return item("install-transcription", "missing", str(exc))
    st, proof = r["status"], r.get("check") or {}
    txt = ("; ".join(r["done"]) if r["done"] else "already in place") + f": {st['detail']}"
    diar = proof.get("diarization")
    note, note_step = None, None
    if diar in ("no_token", "no_access"):
        note_step = STEPS["speakers"]       # the token is step 7, not this one
    if diar and diar != "ok":
        note = {"no_token": "no Hugging Face token yet: the person saves it (setup.md, step 7), then this runs again",
                "no_access": f"the token has no access to {environment.DIARIZE_PAGE}: accept its conditions with the "
                             "same account (setup.md, step 7), then this runs again"}.get(
            diar, f"pyannote did not load ({diar}): the subtitles will not separate the speakers")
    return item("install-transcription", "ok", txt, done=r["done"], env=r["env"], check=proof, note=note,
                note_step=note_step)


def transcription_item() -> dict:
    """The transcription environment: [OK] when it works and the setup already downloaded the default Whisper
    model and the alignment models of the setup's languages; [WARN] on a machine that cannot run it (an Intel
    Mac: the setup ends without it) and on a Mac with Apple silicon whose transcription would not run on the GPU
    (no mlx-whisper, another version, a macOS older than 14, or MLX failing in the setup's proof: it works, on the
    CPU); [MISSING] otherwise (without it, every video needs its .vtt)."""
    st = environment.transcription_status()
    keys = ("env", "python", "python_version", "version", "expected", "torch", "backend", "device", "gpu",
            "default_model", "mlx", "mlx_problem", "forced", "token", "models", "nltk_data", "login_command")
    extra = {k: st.get(k) for k in keys}
    if st["state"] == "unsupported":
        return item("transcription", "warn", st["detail"], **extra), st
    if st["state"] == "absent":
        return item("transcription", "missing", f"{st['detail']}; without it, every video needs a .vtt of the same "
                    "name (--install-transcription creates it: about 6.5 GB)", **extra), st
    if not st["ok"]:
        return item("transcription", "missing", f"{st['detail']} (--install-transcription repairs it)", **extra), st
    if not st["ready"]:
        return item("transcription", "missing", f"{st['detail']}, but the models are not downloaded yet "
                    "(--install-transcription downloads them)", **extra), st
    if st.get("mlx_problem"):
        fix = {"absent": " (--install-transcription installs it)", "version": " (--install-transcription installs it)",
               "refused": " (--install-transcription tries it again)"}.get(st["mlx_problem"], "")
        return item("transcription", "warn", f"{st['detail']}: videos without subtitles are transcribed here, but "
                    f"{st['mlx_detail']}{fix}", **extra), st
    return item("transcription", "ok", f"{st['detail']}: videos without subtitles are transcribed here", **extra), st


def speakers_item(st: dict) -> dict:
    """Separating the speakers: [OK] with a Hugging Face token that reaches the pyannote model (in the cache);
    [WARN] otherwise: the subtitles come out without speaker labels, which blocks nothing."""
    ds = environment.diarization_status(st)
    extra = {k: ds.get(k) for k in ("model", "page", "login_command", "cached", "access")}
    extra["diarization"] = ds["state"]
    if ds["ok"]:
        return item("speakers", "ok", ds["detail"], **extra)
    if ds["state"] == "unavailable":
        return item("speakers", "warn", ds["detail"], **extra)
    todo = {"no_token": f"; the person creates a Read token, accepts the conditions at {ds['page']} and runs "
                        f"{ds['login_command']} in their own terminal",
            "no_access": "",
            "download": " (--install-transcription downloads it)"}.get(ds["state"], "")
    return item("speakers", "warn", ds["detail"] + todo, **extra)


def deepface_item() -> dict:
    """The optional DeepFace environment: [OK] when it has the version the setup installs and intact YuNet
    weights, and runs a detection (a few seconds); [WARN] otherwise (it never makes the setup fail)."""
    df = environment.deepface_status(deep=True)
    extra = {k: df[k] for k in ("env", "python", "version", "expected", "weights", "weights_path")}
    if df["state"] == "absent":
        return item("deepface", "warn", f"optional: {df['detail']}; without it, the skill does not mask the webcam "
                                        "over time (--install-deepface creates it, about 350 MB)", **extra)
    if not df["ok"]:
        return item("deepface", "warn", f"{df['detail']}; until it is repaired, the skill does not mask the webcam "
                                        "over time (--install-deepface repairs it)", **extra)
    return item("deepface", "ok", f"{df['detail']}, and it ran a detection: the skill masks the webcam over time",
                **extra)


def checks(home: Path, chome: Path) -> list[dict]:
    items = []
    py = environment.python_status()
    items.append(item("python", "ok" if py["ok"] else "missing", py["detail"]))
    for name in ("ffmpeg", "ffprobe"):
        st = environment.tool_status(name)
        hint = "" if st["ok"] else ffmpeg_hint(old=bool(st.get("old")))
        items.append(item(name, "ok" if st["ok"] else "missing", st["detail"] + hint))
    for name in ("numpy", "pillow"):
        st = environment.module_status(name)
        hint = "" if st["ok"] else libs_hint(old=bool(st.get("old")))
        items.append(item(name, "ok" if st["ok"] else "missing", st["detail"] + hint))
    ws = environment.workspace_status(home, create=True, chome=chome)
    items.append(item("central-folder", "ok" if ws["ok"] else "missing", ws["detail"]))
    perm = environment.permissions_status(home, chome)
    refused = bool(ws.get("refused"))   # a folder the skill must not use gets no rule, and none is suggested
    rules = [] if refused else environment.workspace_rules(home)
    detail = perm["detail"]
    if refused:
        detail = "not checked: the central folder cannot be used (central-folder, above)"
    elif not perm["ok"] and not perm["blocked"] and rules:
        detail += " (--apply-permissions merges: " + ", ".join(rules) + ")"
    items.append(item("permissions", "ok" if perm["ok"] and not refused else "missing", detail, rules=rules,
                      covered=perm["covered"], blocked=perm["blocked"]))
    ag = environment.agents_status(SKILL, chome)
    det = ag["detail"] if ag["current"] else ag["detail"] + " (--install-agents copies them; without them the skill runs in inline mode)"
    items.append(item("agents", "ok" if ag["current"] else "warn", det, files=ag["files"]))
    wf = environment.workflow_status(SKILL, chome)
    det = wf["detail"] if wf["current"] else wf["detail"] + (
        " (--install-agents copies it; without it the skill passes the script inline to the Workflow, spending more tokens)")
    items.append(item("workflow", "ok" if wf["current"] else "warn", det, path=wf["path"], copy=wf["state"]))
    tx, st = transcription_item()
    items.append(tx)
    items.append(speakers_item(st))
    items.append(deepface_item())
    return items


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--skill", action="store_true",
                    help="the restricted mode, the one SKILL.md pre-approves: it must be the first argument, and "
                         "only --json and --paths are accepted with it (the action options, --home and "
                         "--claude-home are refused)")
    ap.add_argument("--json", action="store_true", help="output in JSON")
    ap.add_argument("--paths", action="store_true",
                    help="only print, in JSON, the resolved central folder and Claude Code folder and a new "
                         "request path for this call: no check (no DeepFace detection) and nothing created; the "
                         "action options are refused")
    ap.add_argument("--install-agents", dest="install_agents", action="store_true",
                    help="copies the 2 roles to <claude home>/agents and the workflow to <claude home>/workflows")
    ap.add_argument("--apply-permissions", dest="apply_permissions", action="store_true",
                    help="backup of settings.json and merge of the Read/Edit/Write rules of the central folder")
    ap.add_argument("--install-transcription", dest="install_transcription", action="store_true",
                    help="creates or repairs the WhisperX environment of the videos without subtitles (uv, Python 3.12, "
                         "whisperx 3.8.6, the PyTorch build of this machine, mlx-whisper on Apple silicon, the "
                         "models; several GB)")
    ap.add_argument("--install-deepface", dest="install_deepface", action="store_true",
                    help="optional: creates the DeepFace environment of the webcam timeline (python -m venv, "
                         "deepface==0.0.104, YuNet weights; about 350 MB)")
    ap.add_argument("--home", help="central folder (default: VIDEO_ANALYSIS_HOME or %%USERPROFILE%%\\video-analysis)")
    ap.add_argument("--claude-home", help="Claude Code folder (default: VA_CLAUDE_HOME, CLAUDE_CONFIG_DIR or %%USERPROFILE%%\\.claude)")
    return ap


def parse_args(ap: argparse.ArgumentParser, argv: list[str]) -> argparse.Namespace:
    """The parsed command line. With --skill first, the restricted mode: every other argument must be,
    letter by letter, one of SKILL_OPTIONS, at most once (checked here, before argparse, which would also
    take an abbreviation such as --apply-p). Anywhere else, or abbreviated, --skill is an error: a command
    that only looks pre-approved must not run. A refusal exits with 2, before anything is read or written."""
    if argv[:1] == ["--skill"]:
        bad = [t for t in argv[1:] if t not in SKILL_OPTIONS] or [t for t in SKILL_OPTIONS if argv.count(t) > 1]
        if bad:
            ap.error(f"--skill accepts only {' and '.join(SKILL_OPTIONS)}, each once: {bad[0]!r} is refused. The "
                     "setup actions (--install-agents, --apply-permissions, --install-transcription, "
                     "--install-deepface) and the other options run without --skill, where Claude Code asks "
                     "the person for permission first")
    a = ap.parse_args(argv)
    if a.skill and argv[:1] != ["--skill"]:
        ap.error("--skill must be the first argument, written in full")
    return a


def main(argv: list[str] | None = None) -> int:
    setup_console()
    ap = build_parser()
    a = parse_args(ap, list(sys.argv[1:] if argv is None else argv))
    home = workspace_home(a.home)
    chome = environment.claude_home(a.claude_home)
    if a.paths:
        if a.install_agents or a.apply_permissions or a.install_deepface or a.install_transcription:
            ap.error("--paths only prints the folders: run the action options without it")
        refused = environment.workspace_refusal(home, chome)
        out = {"home": as_posix(home), "claude_home": as_posix(chome),
               "request": None if refused else as_posix(runs.new_request_path(home))}
        if refused:   # the skill stops here, before writing a request there
            out["error"] = refused
        print(json.dumps(out, ensure_ascii=False))
        return 1 if refused else 0

    actions = []
    if a.install_agents:
        actions.append(action_install(chome))
        actions.append(action_install_workflow(chome))
    if a.apply_permissions:
        actions.append(action_permissions(home, chome))
    if a.install_transcription:
        actions.append(action_install_transcription())
    if a.install_deepface:
        actions.append(action_install_deepface())
    items = checks(home, chome)
    missing = [r for r in actions + items if r["state"] == "missing"]

    if a.json:
        print(json.dumps({"ready": not missing, "home": as_posix(home), "claude_home": as_posix(chome),
                          "actions": actions, "items": items}, ensure_ascii=False, indent=2))
    else:
        for r in actions + items:
            print(line(r["state"], r["id"], r["detail"], r["step"]))
            if r.get("note"):
                print(line("warn", r["id"], r["note"], r.get("note_step") or r["step"]))
        print()
        print("Ready." if not missing else f"{len(missing)} item(s) missing: run /video-analysis setup.")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
