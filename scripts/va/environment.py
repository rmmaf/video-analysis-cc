"""Environment checks shared by prepare.py and check_environment.py (design-agentic §7, DL-6,
DL-13; plan, "Permissions and setup").

- Runtime: Python >= 3.10, ffmpeg and ffprobe >= 5.1 (``VA_FFMPEG`` / ``VA_FFPROBE``, else PATH; on macOS,
  also Homebrew's folders off PATH), numpy and Pillow >= 9.1 importable. A version that cannot be read passes.
- Workspace: the central folder is one the skill may use (``workspace_refusal``: not the root of a disk,
  the user's folder, a hidden folder of it, the skill's folder or Claude Code's), and it and its subfolders
  exist (created on demand) and accept writes.
- Permissions: ``<claude home>/settings.json`` allow rules cover Read, Edit and Write for the
  workspace. Accepted spellings: ``Tool(~/video-analysis/**)`` and the absolute one, which is
  ``Tool(//c/Users/x/video-analysis/**)`` on Windows and ``Tool(//data/video-analysis/**)`` on macOS and
  Linux (also an ancestor folder with ``/**``, or the bare tool name). An ``Edit`` rule also covers
  ``Write`` (Claude Code applies Edit rules to every file-editing tool). A deny or ask rule that
  covers the workspace makes it not OK.
- Agents: ``<claude home>/agents/<role>.md`` byte-identical to ``<skill>/agents/<role>.md``.
- Saved workflow: ``<claude home>/workflows/video-analysis.js`` byte-identical to
  ``<skill>/workflow/video-analysis.js``, so the Workflow tool runs it by name (``name: "video-analysis"``)
  instead of receiving the script inline.
- DeepFace (optional, for the webcam timeline): a separate Python environment, ``VA_DEEPFACE_ENV`` or
  ``%USERPROFILE%\\deepface-env``, whose Python has deepface (the version the setup installs), cv2 and
  numpy, and the YuNet weights, checked by their SHA-256. ``install_deepface`` creates it (venv),
  installs ``deepface==0.0.104``, downloads the weights and proves it all with a detection, reinstalling
  deepface when the detection fails; the setup runs it only after the person's "yes".
- Transcription (videos without subtitles): another environment, ``VA_WHISPERX_ENV`` or
  ``%USERPROFILE%\\whisperx-env``, made with uv and its own Python 3.12, with whisperx (the version the setup
  installs), the PyTorch build of the machine (CUDA by the NVIDIA driver, else CPU) and NLTK's punkt; on a Mac
  with Apple silicon and macOS 14 or newer, also mlx-whisper, which runs Whisper on the GPU (device ``mlx``).
  ``transcription_status`` checks it offline in about a second; ``diarization_status`` checks the Hugging
  Face token and its access to the gated pyannote model (the person saves the token: it never goes through
  Claude); ``install_transcription`` creates or repairs it and proves it with scripts/transcribe.py --check,
  which downloads the models. ``VA_TRANSCRIBE_DEVICE=cpu`` keeps the transcriptions on the CPU.

The Claude home is ``--claude-home`` / env ``VA_CLAUDE_HOME`` / env ``CLAUDE_CONFIG_DIR`` (Claude Code's
own variable) / ``~/.claude``: tests must always point it somewhere else, so the real settings are never
touched.
"""
from __future__ import annotations

import fnmatch
import hashlib
import importlib.util
import json
import os
import platform
import posixpath
import re
import shutil
import stat
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from . import TRANSCRIBE_DEFAULTS, WEBCAM_DEFAULTS, WHISPER_MLX_MODELS, WHISPER_MODELS, WORKSPACE_DIRS
from .common import as_posix, atomic_write_bytes, before_crash_dump, crash_of, ended_by, is_appledouble, path_id

__all__ = [
    "CLAUDE_CONFIG_ENV", "CLAUDE_HOME_ENV", "DEEPFACE_ENV", "MIN_PYTHON", "RULE_TOOLS", "WORKFLOW_SCRIPT", "SetupError",
    "agents_status", "claude_home", "deepface_env_dir", "deepface_python", "deepface_status", "install_agents",
    "install_deepface", "install_workflow", "merge_permissions",
    "module_status", "permissions_status", "python_status", "role_files", "runtime_problems",
    "tool_status", "user_home", "workflow_source", "workflow_status", "workspace_refusal", "workspace_rules",
    "workspace_status", "yunet_weights",
    "TORCH_BACKEND_ENV", "WHISPERX_ENV", "diarization_status", "find_uv", "install_transcription", "login_command",
    "nltk_dir", "nvidia_info", "platform_supported", "prepare_punkt", "punkt_complete", "torch_backend",
    "transcription_status", "whisperx_env_dir", "whisperx_python", "BREW_BIN_DIRS", "MIN_VERSIONS", "brew_tool",
    "linux_packager", "DEVICE_ENV", "apple_chip", "apple_silicon", "device_label", "forced_device", "macos_version",
    "mlx_installable",
]

CLAUDE_CONFIG_ENV = "CLAUDE_CONFIG_DIR"      # Claude Code's own: where it keeps settings.json, agents and workflows
CLAUDE_HOME_ENV = "VA_CLAUDE_HOME"
MIN_PYTHON = (3, 10)
# the oldest the skill runs with: ffmpeg 5.1 brought the -fps_mode of the extraction, Pillow 9.1 Image.Resampling
MIN_VERSIONS = {"ffmpeg": (5, 1), "ffprobe": (5, 1), "pillow": (9, 1)}
# Homebrew's bin folders (Apple silicon, then Intel): a Mac whose shell never ran ``brew shellenv`` has
# ffmpeg there but not on the PATH Claude Code's shell gets
BREW_BIN_DIRS = ("/opt/homebrew/bin", "/usr/local/bin")
RULE_TOOLS = ("Read", "Edit", "Write")       # order of the 6 rules in the plan
WORKFLOW_SCRIPT = "video-analysis.js"        # <skill>/workflow/<this> -> <claude home>/workflows/<this>
MODULES = {"numpy": ("numpy", "numpy"), "pillow": ("PIL", "Pillow")}
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class SetupError(RuntimeError):
    """A setup action could not be done safely (nothing was written)."""


# --- homes ----------------------------------------------------------------------------------------

def user_home() -> Path:
    """The user's folder, the ``~`` of Claude Code's rules: HOME on macOS and Linux, %USERPROFILE% on Windows.
    A USERPROFILE on macOS or Linux (WSL can export the one of Windows) does not count."""
    return Path(os.path.abspath(os.path.expanduser("~")))


def claude_home(override: str | os.PathLike | None = None) -> Path:
    """``override`` (--claude-home) > env VA_CLAUDE_HOME > env CLAUDE_CONFIG_DIR (where Claude Code itself
    reads its settings, agents and workflows when it is set) > ~/.claude."""
    for value in (os.fspath(override) if override is not None else "", os.environ.get(CLAUDE_HOME_ENV, ""),
                  os.environ.get(CLAUDE_CONFIG_ENV, "")):
        value = value.strip().strip('"').strip()
        if value:
            return Path(os.path.abspath(os.path.expanduser(value)))
    return user_home() / ".claude"


# --- runtime --------------------------------------------------------------------------------------

def python_status() -> dict:
    v = sys.version_info
    ok = (v.major, v.minor) >= MIN_PYTHON
    version = f"{v.major}.{v.minor}.{v.micro}"
    return {"id": "python", "ok": ok, "version": version, "path": sys.executable,
            "detail": f"Python {version} ({sys.executable})" if ok else f"Python {version}: the skill needs 3.10 or newer"}


def _older(key: str, version: str | None) -> str | None:
    """The minimum of ``key`` in MIN_VERSIONS ("5.1") when ``version`` is below it; None when it is not, or when
    no version can be read from it: "4.4.2-0ubuntu0.22.04.1", "n4.4" and Pillow's "9.0.1" can, a build from
    FFmpeg's git ("N-118234-g…", or a date) cannot, and counts as unknown."""
    least = MIN_VERSIONS.get(key)
    m = re.match(r"n?(\d+)\.(\d+)", (version or "").strip())
    if least and m and (int(m.group(1)), int(m.group(2))) < least:
        return ".".join(str(n) for n in least)
    return None


def brew_tool(name: str) -> tuple[str, str] | None:
    """On macOS, ``(path, note)`` of a ``name`` that is in a Homebrew bin folder but not on PATH; ``note`` says
    how to put Homebrew on PATH. None elsewhere, or when it is not there either."""
    if sys.platform != "darwin":
        return None
    for folder in BREW_BIN_DIRS:
        cand = os.path.join(folder, name)
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            brew = posixpath.join(folder.replace("\\", "/"), "brew")
            return cand, (f"found in {folder}, which is not on PATH: add eval \"$({brew} shellenv)\" to ~/.zprofile "
                          "and reopen Claude Code")
    return None


def tool_status(name: str, timeout: float = 15.0) -> dict:
    """``ffmpeg`` / ``ffprobe``: the one prepare.py runs (``VA_FFMPEG`` / ``VA_FFPROBE`` when it names a file, as
    in ffmpeg_io.find_tool; else the PATH; on macOS, also Homebrew's folders off PATH), ``-version`` runs and
    its version is not older than MIN_VERSIONS (``old``: it is)."""
    env = os.environ.get("VA_" + name.upper(), "").strip().strip('"')
    path, note = (env if env and Path(env).is_file() else shutil.which(name)), ""
    if not path:
        found = brew_tool(name)
        if not found:
            return {"id": name, "ok": False, "old": False, "version": None, "path": None,
                    "detail": f"{name} is not on PATH"}
        path, note = found[0], f"; {found[1]}"
    try:
        r = subprocess.run([path, "-hide_banner", "-version"], stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=timeout, creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"id": name, "ok": False, "old": False, "version": None, "path": path,
                "detail": f"{name} did not run: {exc}{note}"}
    first = (r.stdout or r.stderr or "").strip().splitlines()[:1]
    version = first[0].strip() if first else ""
    if r.returncode != 0:
        return {"id": name, "ok": False, "old": False, "version": version or None, "path": path,
                "detail": f"{name} -version exited with {r.returncode}{note}"}
    short = re.search(r"version\s+(\S+)", version)
    least = _older(name, short.group(1)) if short else None
    if least:
        return {"id": name, "ok": False, "old": True, "version": version, "path": path,
                "detail": f"{name} {short.group(1)} ({path}): the skill needs {least} or newer{note}"}
    return {"id": name, "ok": True, "old": False, "version": version, "path": path,
            "detail": f"{name} {short.group(1) if short else version} ({path}){note}"}


def _source_version(spec) -> str | None:
    """A package's ``__version__`` read as text from its ``_version.py`` (Pillow has one), in a few ms: what
    importlib.metadata would find by scanning every folder of sys.path."""
    for folder in spec.submodule_search_locations or ():
        try:
            text = (Path(folder) / "_version.py").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        m = re.search(r"""^__version__\s*=\s*["']([^"']+)["']""", text, re.MULTILINE)
        if m:
            return m.group(1)
    return None


def module_status(key: str, version: bool = True) -> dict:
    """``numpy`` / ``pillow``: importable, with the installed version, not older than MIN_VERSIONS (``old``: it
    is). ``version=False`` skips the package-metadata lookup (a few hundred ms; prepare.py only needs ok / not
    ok): the minimum is then checked on the package's own _version.py."""
    import_name, dist = MODULES[key]
    try:
        spec = importlib.util.find_spec(import_name)
    except (ImportError, ValueError):
        spec = None
    if spec is None:
        return {"id": key, "ok": False, "old": False, "version": None,
                "detail": f"{dist} is not installed for {sys.executable}"}
    if version:
        from importlib import metadata  # lazy: only check_environment.py shows the versions
        try:
            found = metadata.version(dist)
        except metadata.PackageNotFoundError:
            found = "?"
    else:
        found = _source_version(spec) if key in MIN_VERSIONS else None
    least = _older(key, found)
    if least:
        return {"id": key, "ok": False, "old": True, "version": found,
                "detail": f"{dist} {found}: the skill needs {least} or newer"}
    if not version:
        return {"id": key, "ok": True, "old": False, "version": None, "detail": dist}
    return {"id": key, "ok": True, "old": False, "version": found, "detail": f"{dist} {found}"}


def runtime_problems(need: tuple[str, ...] = ("ffmpeg", "ffprobe", "numpy", "pillow")) -> list[dict]:
    """Failing runtime checks among ``need``, each with the prepare.py error code
    (``missing_ffmpeg`` or ``missing_dependency``)."""
    out = []
    for item in need:
        st = tool_status(item) if item in ("ffmpeg", "ffprobe") else module_status(item, version=False)
        if not st["ok"]:
            st["code"] = "missing_ffmpeg" if item in ("ffmpeg", "ffprobe") else "missing_dependency"
            out.append(st)
    return out


_PACKAGERS = (("apt", ("debian", "ubuntu")), ("dnf", ("fedora",)), ("pacman", ("arch",)))


def linux_packager() -> str | None:
    """The package manager of this Linux distribution, by /etc/os-release (its ID, then ID_LIKE): ``apt``
    (Debian, Ubuntu and their derivatives), ``dnf`` (Fedora's family) or ``pacman`` (Arch's); None on another
    system or distribution. The install hints of the setup name its packages."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        release = platform.freedesktop_os_release()
    except OSError:
        return None
    for ident in [release.get("ID", "")] + release.get("ID_LIKE", "").split():
        for packager, family in _PACKAGERS:
            if ident.strip().lower() in family:
                return packager
    return None


SKILL_DIR = Path(__file__).resolve().parent.parent.parent   # scripts/va/environment.py -> the skill's folder


def _above(path: str) -> list[str]:
    """``path`` and every folder above it, up to the root of its disk."""
    out = [path]
    while os.path.dirname(out[-1]) != out[-1]:
        out.append(os.path.dirname(out[-1]))
    return out


def _account_home() -> str | None:
    """The folder the system's user database gives this account (macOS and Linux; None on Windows). HOME may
    point somewhere else (a sandbox, a test), and the keys under the account's own folder are no less the
    user's for that."""
    try:
        import pwd   # here, not at the top: Windows has no such module
        return pwd.getpwuid(os.getuid()).pw_dir or None
    except (ImportError, KeyError, OSError):
        return None


def _hidden(folder: str) -> bool:
    """A name that starts with "." or, on Windows, a folder with the hidden attribute (AppData, where the
    Startup folder and the programs' settings are)."""
    if os.path.basename(folder).startswith("."):
        return True
    try:
        return bool(getattr(os.stat(folder), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_HIDDEN)
    except (OSError, ValueError):
        return False


def _refused_place(real: str, chomes: list) -> str | None:
    """The rule of ``workspace_refusal`` that ``real``, a real path, breaks; None when it breaks none."""
    chain = _above(real)
    ids = [path_id(p) for p in chain]
    if len(chain) == 1:
        return "is the root of a disk"
    homes = [os.path.realpath(user_home())]
    account = _account_home()
    if account and path_id(os.path.realpath(account)) != path_id(homes[0]):
        homes.append(os.path.realpath(account))
    for uhome in homes:
        if ids[0] in [path_id(p) for p in _above(uhome)]:
            return f"is the user's folder ({as_posix(uhome)}) or a folder above it"
        if path_id(uhome) not in ids:
            continue
        top = chain[ids.index(path_id(uhome)) - 1]   # the folder directly inside the user's folder
        kind = ("a hidden folder of the user's folder, where other programs keep their settings and keys"
                if _hidden(top) else
                "the Library of the user's folder, where macOS and its applications keep their data"
                if path_id(top) == path_id(os.path.join(uhome, "Library")) else None)
        if kind:
            return f"is {kind}" if top == real else f"is inside {as_posix(top)}, {kind}"
    for label, folder in [("the skill's own folder", SKILL_DIR)] + [("Claude Code's folder", c) for c in chomes]:
        folder = os.path.realpath(os.fspath(folder))
        if path_id(folder) in ids:
            return f"is {label} ({as_posix(folder)}) or a folder inside it"
        if ids[0] in [path_id(p) for p in _above(folder)]:
            return f"has {label} ({as_posix(folder)}) inside it"
    return None


def workspace_refusal(home: str | os.PathLike, chome: str | os.PathLike | None = None) -> str | None:
    """Why ``home`` cannot be the central folder, or None when it can. One rule for prepare.py and
    check_environment.py, in every mode and before anything is created: the skill deletes and replaces whole
    folders of its cache there, and the setup lets Claude Code read and edit everything under it without
    asking. Refused:

    - a path the contract cannot write (outside Windows, one with a "\\" in a folder name);
    - the root of a disk;
    - the user's folder, or a folder above it;
    - a hidden folder directly inside the user's folder (``~/.ssh``, ``~/.aws``, ``~/.config``...; on
      Windows also one with the hidden attribute, ``AppData``) or ``~/Library``, and anything under them.
      The user's folder is ``user_home()`` and, on macOS and Linux,
      also the one of the system's user database, which a HOME pointing elsewhere does not move;
    - the skill's own folder and Claude Code's folder, with anything inside them, and a folder above one of
      them, whose permission rules would cover it. Claude Code's folder is the one of ``claude_home()``,
      ``chome`` when given (the checker's --claude-home) and the one in CLAUDE_CONFIG_DIR, which stays Claude
      Code's own when VA_CLAUDE_HOME points the skill elsewhere.

    What counts is the real path (a link to one of these folders is refused like the folder), and one
    folder is told from another by the file system (``path_id``), not by the spelling."""
    from . import contracts   # here, not at the top: only this check needs it

    home = os.path.abspath(os.fspath(home))
    shown = as_posix(home) if os.name == "nt" else home
    if not contracts.is_abs_posix(shown):
        # outside Windows a backslash belongs to a name: as_posix would turn it into "/", and every path in
        # the JSON would point to another folder
        why = 'is not an absolute path written with "/" (on macOS and Linux, a "\\" in a folder name is not supported)'
    else:
        try:
            real = os.path.realpath(home)
            config = os.environ.get(CLAUDE_CONFIG_ENV, "").strip().strip('"').strip()
            why = _refused_place(real, [claude_home()] + ([chome] if chome is not None else [])
                                 + ([os.path.expanduser(config)] if config else []))
        except (OSError, ValueError) as exc:   # a name the system cannot even look up
            real, why = home, f"is not a path this system accepts ({exc})"
        if why and os.path.normcase(real) != os.path.normcase(home):
            shown += f" (which is {as_posix(real)})"
    if not why:
        return None
    return (f"the central folder cannot be used: {shown} {why}. Choose another folder with VIDEO_ANALYSIS_HOME, "
            "or with --home")


def workspace_status(home: str | os.PathLike, create: bool = True, chome: str | os.PathLike | None = None) -> dict:
    """The central folder may be the one given (``workspace_refusal``; a refused one comes back with
    ``"refused": True`` and nothing is created), and it and its subfolders exist (created when ``create``)
    and accept writes."""
    home = Path(home)
    refused = workspace_refusal(home, chome)
    if refused:
        return {"id": "central-folder", "ok": False, "refused": True, "detail": refused}
    try:
        if create:
            for sub in WORKSPACE_DIRS.values():
                (home / sub).mkdir(parents=True, exist_ok=True)
        if not home.is_dir():
            return {"id": "central-folder", "ok": False, "detail": f"{as_posix(home)} does not exist (it is created on first use)"}
        probe = home / WORKSPACE_DIRS["tmp"] / f".write-test-{os.getpid()}"
        probe.parent.mkdir(parents=True, exist_ok=True)
        probe.write_bytes(b"ok")
        probe.unlink()
    except OSError as exc:
        return {"id": "central-folder", "ok": False, "detail": f"{as_posix(home)} does not accept writes: {exc}"}
    return {"id": "central-folder", "ok": True, "detail": f"{as_posix(home)} accepts writes"}


# --- permission rules -------------------------------------------------------------------------------

# the path rules of this system (ntpath on Windows, posixpath on macOS and Linux); the tests swap it to
# check the other system's rules
_ospath = os.path


def _posix() -> bool:
    return _ospath.sep == "/"


def _norm(p: str) -> str:
    """Comparable form: forward slashes, no trailing slash, case-folded (Windows paths)."""
    s = p.replace("\\", "/").rstrip("/")
    return s if _posix() else s.casefold()


def workspace_rules(home: str | os.PathLike, uhome: str | os.PathLike | None = None) -> list[str]:
    """The allow rules for the workspace, derived from its real path: ``Tool(~/<rel>/**)`` when it
    is under the user's home, and ``Tool(//<drive>/<path>/**)`` on Windows. For C:\\Users\\<user>\\video-analysis
    these are exactly the 6 rules of the plan. On macOS and Linux, a workspace outside the home (an external
    disk: /Volumes/SSD/video-analysis) gets Claude Code's absolute spelling, ``Tool(//Volumes/SSD/video-analysis/**)``
    (with a single slash it would be relative to the settings file). Empty when no rule can name the folder: a
    network path on Windows, ``/`` itself on macOS and Linux."""
    ws = _ospath.abspath(os.fspath(home))
    uh = _ospath.abspath(os.fspath(uhome)) if uhome is not None else str(user_home())
    rules = []
    ws_n, uh_n = _norm(ws), _norm(uh)
    under_home = ws_n.startswith(uh_n + "/")
    if under_home:
        rel = ws.replace("\\", "/")[len(uh.replace("\\", "/").rstrip("/")) + 1:]
        rules += [f"{t}(~/{rel}/**)" for t in RULE_TOOLS]
    if _posix():
        path = ws.strip("/")
        if path and not under_home:
            rules += [f"{t}(//{path}/**)" for t in RULE_TOOLS]
        return rules
    drive, rest = _ospath.splitdrive(ws)
    if re.fullmatch(r"[A-Za-z]:", drive):
        path = rest.replace("\\", "/").strip("/")
        rules += [f"{t}(//{drive[0].lower()}/{path}/**)" for t in RULE_TOOLS]
    return rules


_RULE_RE = re.compile(r"^\s*([A-Za-z][\w-]*)\s*(?:\((.*)\))?\s*$", re.DOTALL)


def _rule_base(pattern: str, uhome: Path, settings_dir: Path) -> str | None:
    """Absolute, comparable base of a ``…/**`` path pattern; None when it is not one.

    Claude Code's spellings only: ``~/…`` (user home), ``//…`` (absolute: ``//c/…`` on Windows, the drive
    as a folder; on macOS and Linux, ``//data/…`` is ``/data/…``) and ``/…`` (relative to the settings file:
    ``/**`` is the Claude folder, not the home). ``C:/…`` or ``//C:/…`` would be read as relative paths by
    Claude Code, so they do not count."""
    p = pattern.strip()
    if "\\" in p or not p.endswith("/**"):
        return None
    absolute = p.startswith("//")   # asked before the cut: "//**" is the root of the disk
    p = p[:-3]
    if p == "~" or p.startswith("~/"):
        base = str(uhome).replace("\\", "/").rstrip("/") + p[1:]
    elif absolute and _posix():
        base = "/" + p.lstrip("/")
    elif absolute:
        m = re.match(r"^//([A-Za-z])(?=/|$)", p)
        if not m:
            return None
        base = f"{m.group(1)}:{p[m.end():] or '/'}"
    elif p == "" or p.startswith("/"):
        base = str(settings_dir).replace("\\", "/").rstrip("/") + p  # relative to the settings file
    else:
        return None  # project-relative pattern: says nothing about the workspace
    return _norm(base)


def _covers(rule: str, tool: str, ws_n: str, uhome: Path, settings_dir: Path) -> bool:
    m = _RULE_RE.match(rule) if isinstance(rule, str) else None
    if not m or m.group(1) != tool:
        return False
    if m.group(2) is None:
        return True  # bare tool name: every path
    base = _rule_base(m.group(2), uhome, settings_dir)
    if base is None:
        return False
    if any(c in base for c in "*?["):
        parts = ws_n.split("/")
        return any(fnmatch.fnmatchcase("/".join(parts[:i]), base) for i in range(1, len(parts) + 1))
    return ws_n == base or ws_n.startswith(base.rstrip("/") + "/")


def _inside(rule: str, tool: str, ws_n: str, uhome: Path, settings_dir: Path) -> bool:
    m = _RULE_RE.match(rule) if isinstance(rule, str) else None
    if not m or m.group(1) != tool or m.group(2) is None:
        return False
    p = m.group(2).strip()
    base = _rule_base(p if p.endswith("/**") else p.rstrip("/") + "/**", uhome, settings_dir)
    return bool(base) and base.startswith(ws_n + "/")


def _load_settings(path: Path) -> tuple[dict | None, str | None]:
    if not path.is_file():
        return None, f"{as_posix(path)} does not exist"
    try:
        data = json.loads(path.read_bytes().decode("utf-8-sig"))
    except (OSError, ValueError) as exc:
        return None, f"{as_posix(path)} unreadable: {exc}"
    if not isinstance(data, dict):
        return None, f"{as_posix(path)} is not a JSON object"
    return data, None


def permissions_status(workspace: str | os.PathLike, chome: str | os.PathLike | None = None,
                       uhome: str | os.PathLike | None = None) -> dict:
    """Do the user settings allow Read, Edit and Write on the workspace without prompting?"""
    ch = Path(chome) if chome is not None else claude_home()
    uh = Path(_ospath.abspath(os.fspath(uhome))) if uhome is not None else user_home()
    path = ch / "settings.json"
    ws = _ospath.abspath(os.fspath(workspace))
    ws_n = _norm(ws)
    out = {"id": "permissions", "ok": False, "settings_path": as_posix(path), "covered": dict.fromkeys(RULE_TOOLS),
           "missing": list(RULE_TOOLS), "blocked": [], "notes": [], "detail": ""}
    data, err = _load_settings(path)
    if err:
        out["detail"] = err
        return out
    perms = data.get("permissions") if isinstance(data.get("permissions"), dict) else {}
    lists = {k: [r for r in (perms.get(k) or []) if isinstance(r, str)] if isinstance(perms.get(k), list) else []
             for k in ("allow", "deny", "ask")}
    for tool in RULE_TOOLS:
        hit = next((r for r in lists["allow"] if _covers(r, tool, ws_n, uh, ch)), None)
        if hit is None and tool == "Write":
            hit = next((r for r in lists["allow"] if _covers(r, "Edit", ws_n, uh, ch)), None)
        out["covered"][tool] = hit
        for kind in ("deny", "ask"):
            for r in lists[kind]:
                if _covers(r, tool, ws_n, uh, ch):
                    out["blocked"].append(f"{kind}: {r}")
                elif _inside(r, tool, ws_n, uh, ch):
                    out["notes"].append(f"{kind} inside the central folder: {r}")
    out["missing"] = [t for t in RULE_TOOLS if out["covered"][t] is None]
    out["ok"] = not out["missing"] and not out["blocked"]
    if out["ok"]:
        out["detail"] = "Read, Edit and Write allowed for " + as_posix(ws)
    elif out["blocked"]:
        out["detail"] = "rule that blocks the central folder: " + "; ".join(out["blocked"])
    else:
        out["detail"] = f"missing rules {', '.join(out['missing'])} for {as_posix(ws)} in {as_posix(path)}"
    return out


def _indent_of(text: str) -> int | str:
    for line in text.splitlines()[1:]:
        m = re.match(r"^([ \t]+)\S", line)
        if m:
            ws = m.group(1)
            return "\t" if ws.startswith("\t") else len(ws)
    return 2


def _keep_mode(path: Path, mode: int) -> None:
    """Give a file this module has just written the permission bits of the original. It was made for the
    owner only, so a disk that refuses the change (some network and external ones) leaves it closed to the
    other users, and the merge goes on."""
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def merge_permissions(settings_path: str | os.PathLike, rules: list[str], now: float | None = None) -> dict:
    """Add the missing ``rules`` to ``permissions.allow``, keeping every other key and the existing
    rules as they are. Idempotent: nothing is written (and no backup made) when all are present.
    Before writing an existing file, copies it to ``settings.json.bak-YYYYMMDD-HHMMSS``. A settings.json
    that is a symbolic link (kept in a dotfiles repository) stays one: the rules go into the file it points
    to, and the backup stays next to the link. The backup and the new file keep the permission bits of the
    original (a 0600 file may hold tokens).
    Raises SetupError (and writes nothing) when the file is not a valid JSON object."""
    path = Path(settings_path)
    raw = None
    if path.exists():
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-8-sig")
            data = json.loads(text)
        except (UnicodeDecodeError, ValueError) as exc:
            raise SetupError(f"{as_posix(path)} is not valid JSON ({exc}); nothing was written") from None
        if not isinstance(data, dict):
            raise SetupError(f"{as_posix(path)} is not a JSON object; nothing was written")
        indent, final_nl = _indent_of(text), text.endswith("\n")
    else:
        data, indent, final_nl = {}, 2, True
    perms = data.setdefault("permissions", {})
    if not isinstance(perms, dict):
        raise SetupError(f"'permissions' in {as_posix(path)} is not an object; nothing was written")
    allow = perms.setdefault("allow", [])
    if not isinstance(allow, list):
        raise SetupError(f"'permissions.allow' in {as_posix(path)} is not a list; nothing was written")
    added = [r for r in rules if r not in allow]
    if not added:
        return {"changed": False, "added": [], "backup": None, "path": as_posix(path)}
    allow.extend(added)
    backup, mode = None, None
    if raw is not None:
        mode = stat.S_IMODE(os.stat(path).st_mode)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(time.time() if now is None else now))
        candidate = path.with_name(f"{path.name}.bak-{stamp}")
        n = 2
        while candidate.exists():
            candidate = path.with_name(f"{path.name}.bak-{stamp}-{n}")
            n += 1
        atomic_write_bytes(candidate, raw)   # made for the owner only, then opened as far as the original
        _keep_mode(candidate, mode)
        backup = as_posix(candidate)
    out_text = json.dumps(data, ensure_ascii=False, indent=indent) + ("\n" if final_nl else "")
    # replacing the link itself would leave the file it points to out of date
    target = Path(os.path.realpath(path)) if path.is_symlink() else path
    atomic_write_bytes(target, out_text.encode("utf-8"))
    if mode is not None:
        _keep_mode(target, mode)
    return {"changed": True, "added": added, "backup": backup, "path": as_posix(path)}


# --- agents -----------------------------------------------------------------------------------------

def role_files(skill_dir: str | os.PathLike) -> list[Path]:
    """The skill's roles: ``<skill>/agents/*.md``, without the AppleDouble files that macOS leaves next to
    them on some disks (``._<name>.md``): those are not roles, and are neither checked nor installed."""
    return sorted((p for p in (Path(skill_dir) / "agents").glob("*.md") if not is_appledouble(p.name)),
                  key=lambda p: p.name.lower())


def agents_status(skill_dir: str | os.PathLike, chome: str | os.PathLike | None = None) -> dict:
    """``current``: every ``<skill>/agents/*.md`` has a byte-identical copy in ``<claude home>/agents``."""
    ch = Path(chome) if chome is not None else claude_home()
    dest = ch / "agents"
    files = []
    for src in role_files(skill_dir):
        target = dest / src.name
        try:
            state = "ok" if target.read_bytes() == src.read_bytes() else "different"
        except FileNotFoundError:
            state = "missing"
        except OSError:
            state = "unreadable"
        files.append({"name": src.name, "state": state})
    current = bool(files) and all(f["state"] == "ok" for f in files)
    if current:
        detail = f"{len(files)} roles identical to the skill's in {as_posix(dest)}"
    elif not files:
        detail = "the skill has no roles in agents/"
    else:
        detail = "; ".join(f"{f['name']} {f['state']}" for f in files if f["state"] != "ok") + f" in {as_posix(dest)}"
    return {"id": "agents", "current": current, "dir": as_posix(dest), "files": files, "detail": detail}


def install_agents(skill_dir: str | os.PathLike, chome: str | os.PathLike | None = None) -> dict:
    """Create ``<claude home>/agents`` and copy the role files (skipping identical ones)."""
    ch = Path(chome) if chome is not None else claude_home()
    dest = ch / "agents"
    dest.mkdir(parents=True, exist_ok=True)
    copied, unchanged = [], []
    for src in role_files(skill_dir):
        data = src.read_bytes()
        target = dest / src.name
        try:
            if target.read_bytes() == data:
                unchanged.append(src.name)
                continue
        except OSError:
            pass
        atomic_write_bytes(target, data)
        copied.append(src.name)
    return {"dir": as_posix(dest), "copied": copied, "unchanged": unchanged}


# --- saved workflow -----------------------------------------------------------------------------------

def workflow_source(skill_dir: str | os.PathLike) -> Path:
    return Path(skill_dir) / "workflow" / WORKFLOW_SCRIPT


def workflow_status(skill_dir: str | os.PathLike, chome: str | os.PathLike | None = None) -> dict:
    """``current``: ``<claude home>/workflows/video-analysis.js`` is byte-identical to the skill's
    ``workflow/video-analysis.js``. ``state``: ok, missing, different, unreadable, or no-source (the
    skill itself has no script)."""
    ch = Path(chome) if chome is not None else claude_home()
    target = ch / "workflows" / WORKFLOW_SCRIPT
    out = {"id": "workflow", "current": False, "path": as_posix(target), "state": "no-source", "detail": ""}
    try:
        data = workflow_source(skill_dir).read_bytes()
    except OSError:
        out["detail"] = f"the skill has no workflow/{WORKFLOW_SCRIPT}"
        return out
    try:
        out["state"] = "ok" if target.read_bytes() == data else "different"
    except FileNotFoundError:
        out["state"] = "missing"
    except OSError:
        out["state"] = "unreadable"
    out["current"] = out["state"] == "ok"
    if out["current"]:
        out["detail"] = f"saved workflow identical to the skill's in {as_posix(target)}"
    else:
        out["detail"] = f"{WORKFLOW_SCRIPT} {out['state']} in {as_posix(target.parent)}"
    return out


def install_workflow(skill_dir: str | os.PathLike, chome: str | os.PathLike | None = None) -> dict:
    """Create ``<claude home>/workflows`` and copy the skill's workflow script there (skipped when the
    installed copy is already identical)."""
    ch = Path(chome) if chome is not None else claude_home()
    data = workflow_source(skill_dir).read_bytes()
    dest = ch / "workflows"
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / WORKFLOW_SCRIPT
    try:
        if target.read_bytes() == data:
            return {"path": as_posix(target), "copied": False}
    except OSError:
        pass
    atomic_write_bytes(target, data)
    return {"path": as_posix(target), "copied": True}


# --- DeepFace environment (optional: the webcam timeline) ----------------------------------------------

DEEPFACE_ENV = "VA_DEEPFACE_ENV"   # another folder for the DeepFace environment (tests, another machine)
DEEPFACE_CHECK_TIMEOUT_S = 300.0   # the detection below: DeepFace, ONNX Runtime and OpenCV load in seconds, more when cold
# run by the environment's Python: deepface's version (empty without it), then the modules
# webcam_mask.py imports that are missing (find_spec only: nothing heavy is imported)
_DEEPFACE_PROBE = ("import importlib.metadata as m, importlib.util as u\n"
                   "try:\n    print(m.version('deepface'))\nexcept m.PackageNotFoundError:\n    print('')\n"
                   "print(','.join(n for n in ('deepface', 'cv2', 'numpy') if u.find_spec(n) is None))\n")
# run by the environment's Python: a detection on a black image, the proof that DeepFace, what it loads
# and the YuNet weights work, which find_spec does not see (a native library that does not load, half an
# interrupted install). The weights must already be in place: DeepFace would download them otherwise.
_DEEPFACE_CHECK = ("import numpy as np\n"
                   "from deepface import DeepFace\n"
                   "DeepFace.extract_faces(img_path=np.zeros((64, 64, 3), np.uint8), detector_backend='yunet',"
                   " enforce_detection=False, align=False)\n")


def deepface_env_dir(override: str | os.PathLike | None = None) -> Path:
    """``override`` > env VA_DEEPFACE_ENV > %USERPROFILE%\\deepface-env."""
    for value in (os.fspath(override) if override is not None else "", os.environ.get(DEEPFACE_ENV, "")):
        value = value.strip().strip('"').strip()
        if value:
            return Path(os.path.abspath(os.path.expanduser(value)))
    return user_home() / WEBCAM_DEFAULTS["env_name"]


def deepface_python(env_dir: str | os.PathLike | None = None) -> Path:
    d = deepface_env_dir(env_dir)
    return d / "Scripts" / "python.exe" if os.name == "nt" else d / "bin" / "python"


def yunet_weights() -> Path:
    """Where DeepFace keeps the YuNet weights: <DEEPFACE_HOME, or the user folder>/.deepface/weights."""
    base = os.environ.get("DEEPFACE_HOME", "").strip() or os.path.expanduser("~")
    return Path(base) / ".deepface" / "weights" / WEBCAM_DEFAULTS["yunet_weights"]


def weights_state(path: str | os.PathLike | None = None) -> str:
    """The YuNet weights (``yunet_weights()`` by default): ``ok`` (the file the setup downloads, by its
    SHA-256), ``missing`` or ``damaged`` (another content: a cut download, a page instead of the file)."""
    p = Path(path) if path is not None else yunet_weights()
    try:
        data = p.read_bytes()
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "damaged"
    return "ok" if hashlib.sha256(data).hexdigest() == WEBCAM_DEFAULTS["yunet_sha256"] else "damaged"


def download_weights(opener=None, attempts: int = 8, pause_s: float = 2.0) -> int:
    """Download the YuNet weights (about 230 KB) to ``yunet_weights()``, checked by their SHA-256, so that an
    analysis needs no network. Up to ``attempts`` GETs, with a growing pause between them: DeepFace tries
    once, and a connection reset on the way fails it (seen on a network that reset 4 in 10 connections to
    GitHub). ``opener(url, timeout)`` replaces urllib's (tests). Returns the attempts it took; raises
    SetupError when all fail."""
    url, expected = WEBCAM_DEFAULTS["yunet_url"], WEBCAM_DEFAULTS["yunet_sha256"]
    fetch = opener or (lambda u, timeout: urllib.request.urlopen(u, timeout=timeout))
    last = ""
    for attempt in range(1, attempts + 1):
        try:
            with fetch(url, 60) as r:
                data = r.read()
            got = hashlib.sha256(data).hexdigest()
            if got != expected:
                raise ValueError(f"{len(data)} bytes with SHA-256 {got[:12]}..., not the YuNet weights")
            atomic_write_bytes(yunet_weights(), data)
            return attempt
        except Exception as exc:   # the network, the server or the content: try again
            last = f"{type(exc).__name__}: {exc}"
            if attempt < attempts:
                time.sleep(min(pause_s * attempt, 10.0))
    raise SetupError(f"could not download the YuNet weights from {url} ({attempts} attempts): {last}")


def _last_line(text: str | None) -> str:
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    return lines[-1][-300:] if lines else ""


def _error_line(text: str | None, crashed: bool = False) -> str:
    """What transcribe.py logged last as ``ERROR:`` (stdout, which _run_step puts before stderr, where a library's
    notice can come last), else the output's last line; after a crash (``crashed``), of what came before
    faulthandler's dump (the stacks of its threads)."""
    lines = (text or "").splitlines()
    if crashed:
        lines = before_crash_dump(lines)
    for line in reversed(lines):
        at = line.find("ERROR: ")
        if at >= 0 and line[at + 7:].strip():
            return line[at + 7:].strip()[-300:]
    return _last_line("\n".join(lines))


def deepface_status(env_dir: str | os.PathLike | None = None, python: str | os.PathLike | None = None,
                    timeout: float = 60.0, deep: bool = False) -> dict:
    """The DeepFace environment of the webcam timeline. ``ok``: its Python runs and has deepface in the
    version the setup installs, cv2 and numpy, and the YuNet weights are in place and intact (their
    SHA-256); with ``deep``, DeepFace also runs a detection (seconds: check_environment.py; prepare.py
    leaves that proof to webcam_mask.py itself). ``python`` replaces the environment's own (tests).
    ``state``: ok, absent (no Python in the folder) or broken, with ``problem`` (absent, python, modules,
    version, weights or detection; None when ok) for install_deepface; ``version`` of deepface,
    ``expected``, ``weights`` (intact) and ``weights_path`` (the YuNet file, under DEEPFACE_HOME or the
    user folder) are for check_environment.py."""
    d = deepface_env_dir(env_dir)
    py = Path(python) if python is not None else deepface_python(d)
    expected, w = WEBCAM_DEFAULTS["deepface_version"], yunet_weights()
    weights = weights_state(w)
    out = {"id": "deepface", "ok": False, "state": "absent", "problem": "absent", "env": as_posix(d),
           "python": as_posix(py), "version": None, "expected": expected, "weights": weights == "ok",
           "weights_path": as_posix(w), "detail": f"no DeepFace environment at {as_posix(d)}"}

    def broken(problem: str, detail: str) -> dict:
        out.update(state="broken", problem=problem, detail=detail)
        return out

    if not py.is_file():
        return out
    try:
        r = subprocess.run([str(py), "-B", "-c", _DEEPFACE_PROBE], stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=timeout, creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as exc:
        return broken("python", f"the Python of {as_posix(d)} did not run: {exc}")
    lines = (r.stdout or "").splitlines()
    if r.returncode != 0 or len(lines) < 2:
        tail = _last_line(r.stderr or r.stdout)
        return broken("python", f"the Python of {as_posix(d)} exited with {r.returncode}: {tail}".rstrip(": "))
    out["version"] = lines[0].strip() or None
    missing = [m for m in lines[1].strip().split(",") if m]
    if missing:
        return broken("modules", f"{as_posix(d)} lacks {', '.join(missing)}")
    if out["version"] != expected:
        return broken("version", f"{as_posix(d)} has deepface {out['version'] or 'of an unknown version'}, "
                                 f"and the skill uses {expected}")
    if weights == "missing":
        return broken("weights", f"the YuNet weights are not in {as_posix(w.parent)}")
    if weights == "damaged":
        return broken("weights", f"the YuNet weights in {as_posix(w)} are damaged (not the file the setup downloads)")
    if deep:
        try:
            r = subprocess.run([str(py), "-B", "-c", _DEEPFACE_CHECK], stdin=subprocess.DEVNULL, capture_output=True,
                               text=True, encoding="utf-8", errors="replace", creationflags=_NO_WINDOW,
                               timeout=max(timeout, DEEPFACE_CHECK_TIMEOUT_S),
                               env={**os.environ, "PYTHONIOENCODING": "utf-8"})   # DeepFace logs emojis
        except (OSError, subprocess.SubprocessError) as exc:
            return broken("detection", f"DeepFace did not run a detection in {as_posix(d)}: {exc}")
        if r.returncode != 0:
            return broken("detection", f"DeepFace did not run a detection in {as_posix(d)} (exit {r.returncode}): "
                                       f"{_last_line(r.stderr or r.stdout)}")
    out.update(ok=True, state="ok", problem=None, detail=f"deepface {out['version']} in {as_posix(d)}")
    return out


def _run_step(cmd: list[str], timeout: float, env: dict | None = None) -> tuple[int, str]:
    r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout, creationflags=_NO_WINDOW,
                       env=env or {**os.environ, "PYTHONIOENCODING": "utf-8"})   # DeepFace logs emojis
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def _remove_new(folder: Path, before: set[str] | None) -> None:
    """Remove what a failed step made in ``folder``: the folder itself when it did not exist before (``before``
    is None), else the entries that were not among ``before``."""
    if before is None:
        shutil.rmtree(folder, ignore_errors=True)
        return
    for entry in list(folder.iterdir()) if folder.is_dir() else []:
        if entry.name in before:
            continue
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry, ignore_errors=True)
        else:
            try:
                entry.unlink()
            except OSError:
                pass


def install_deepface(env_dir: str | os.PathLike | None = None, base_python: str | None = None, runner=None,
                     timeout: float = 1800.0, opener=None) -> dict:
    """Create the DeepFace environment with ``python -m venv`` (``base_python``: the Python that runs this,
    by default), install ``deepface==<WEBCAM_DEFAULTS version>`` in it and download the YuNet weights (a
    damaged copy goes away first), skipping each step already done; then prove it all with a detection,
    which always runs. When it fails, deepface itself is reinstalled (``--force-reinstall --no-deps``: a
    package that does not load, half an interrupted install; its dependencies are not resolved again) and the
    detection runs again.
    Before the environment is created, the base Python must have ensurepip, which venv needs to put pip in it
    (Debian and Ubuntu ship it apart, in python3-venv): without it, nothing is created. A creation that fails
    halfway leaves nothing behind (what it made in the folder is removed), and an environment whose Python
    does not run, or that has no pip (such a creation cut short by an older setup), is removed and created
    again.
    ``runner(cmd, timeout) -> (returncode, output)`` replaces the subprocess and ``opener`` the download
    (tests). Returns ``{"env", "done", "status"}``; raises SetupError with the end of the output of the
    step that failed."""
    d = deepface_env_dir(env_dir)
    run = runner or _run_step
    version = WEBCAM_DEFAULTS["deepface_version"]
    base, py = base_python or sys.executable, deepface_python(d)
    pip = [py, "-m", "pip", "install", "--disable-pip-version-check"]
    check = [py, "-B", "-c", _DEEPFACE_CHECK]
    done = []

    def attempt(cmd: list) -> tuple[int, str]:
        try:
            return run([str(c) for c in cmd], timeout)
        except (OSError, subprocess.SubprocessError) as exc:
            return -1, f"{type(exc).__name__}: {exc}"

    def step(cmd: list, what: str) -> None:
        code, output = attempt(cmd)
        if code != 0:
            tail = " | ".join([line.strip() for line in output.splitlines() if line.strip()][-3:])
            raise SetupError(f"could not {what} (exit {code}): {tail}")
        done.append(what)

    venv_cfg = d / "pyvenv.cfg"
    st = deepface_status(d) if py.is_file() else None
    if st is not None and st["problem"] in ("python", "modules", "version"):
        # pip is about to run: an environment without it (Debian's venv stops after making bin/python) or whose
        # Python does not run cannot be repaired in place
        no_pip = st["problem"] != "python" and venv_cfg.is_file() and attempt([py, "-m", "pip", "--version"])[0] != 0
        if st["problem"] == "python" or no_pip:
            if not venv_cfg.is_file():
                raise SetupError(f"{as_posix(d)} is not a Python environment: move it away, or point "
                                 f"{DEEPFACE_ENV} elsewhere")
            shutil.rmtree(d, ignore_errors=True)
            done.append(f"remove the environment {as_posix(d)}, "
                        + ("which had no pip" if no_pip else "whose Python did not run"))
            st = None
    if not py.is_file():
        if d.exists() and any(d.iterdir()) and not venv_cfg.is_file():
            raise SetupError(f"{as_posix(d)} exists and is not a Python environment: move it away, or point "
                             f"{DEEPFACE_ENV} elsewhere")
        if attempt([base, "-c", "import ensurepip"])[0] != 0:
            raise SetupError(f"{base} has no ensurepip, which python -m venv needs to put pip in the environment: on "
                             "Debian and Ubuntu it comes in the python3-venv package (sudo apt install python3-venv), "
                             f"then run it again; nothing was created in {as_posix(d)}")
        before = {p.name for p in d.iterdir()} if d.is_dir() else None
        try:
            step([base, "-m", "venv", d], f"create the environment {as_posix(d)}")
        except SetupError as exc:
            _remove_new(d, before)
            raise SetupError(f"{exc}; what it made in {as_posix(d)} was removed") from None
        st = None
    if (st or deepface_status(d))["problem"] in ("absent", "python", "modules", "version"):
        step(pip + [f"deepface=={version}"], f"install deepface {version}")
    weights = weights_state()
    if weights == "damaged":
        yunet_weights().unlink()
        done.append("remove the damaged YuNet weights")
    if weights != "ok":
        download_weights(opener=opener)
        done.append("download the YuNet weights")
    code, output = attempt(check)
    if code != 0:
        step(pip + ["--force-reinstall", "--no-deps", f"deepface=={version}"],
             f"reinstall deepface {version}, since DeepFace did not run a detection ({_last_line(output)})")
        step(check, "run a detection with DeepFace after the reinstall")
    return {"env": as_posix(d), "done": done, "status": deepface_status(d)}


# --- the transcription environment (WhisperX: videos without subtitles) ------------------------------------

WHISPERX_ENV = "VA_WHISPERX_ENV"         # another folder for the transcription environment (tests, another disk)
TORCH_BACKEND_ENV = "VA_TORCH_BACKEND"   # forces the PyTorch build of the setup: cpu, cu126, cu128...
TRANSCRIBE_SCRIPT = Path(__file__).resolve().parent.parent / "transcribe.py"
DIARIZE_PAGE = "https://huggingface.co/" + TRANSCRIBE_DEFAULTS["diarize_model"]
# run by the environment's Python, offline: the versions, the modules that are missing, whether a Hugging Face
# token is saved (never the token itself) and which models are already in the cache (argv[1]: repo -> files)
_WHISPERX_PROBE = r'''
import importlib.metadata as m, importlib.util as u, json, sys
out = {"python": "%d.%d.%d" % sys.version_info[:3], "versions": {}, "missing": [], "token": False, "cached": {},
       "mlx_module": False}
for d in ("whisperx", "torch", "ctranslate2", "faster-whisper", "pyannote.audio", "huggingface-hub", "nltk",
          "mlx-whisper", "mlx"):
    try:
        out["versions"][d] = m.version(d)
    except m.PackageNotFoundError:
        out["versions"][d] = None
for n in ("whisperx", "torch", "faster_whisper", "pyannote.audio", "nltk", "huggingface_hub"):
    try:
        if u.find_spec(n) is None:
            out["missing"].append(n)
    except (ImportError, ValueError):
        out["missing"].append(n)
try:
    out["mlx_module"] = u.find_spec("mlx_whisper") is not None
except (ImportError, ValueError):
    pass
try:
    import huggingface_hub as h
    out["token"] = h.get_token() is not None
    for repo, files in json.loads(sys.argv[1]).items():
        hits = []
        for f in files:
            try:
                r = h.try_to_load_from_cache(repo, f)
            except Exception:
                r = None
            hits.append(isinstance(r, str))
        out["cached"][repo] = all(hits)
except Exception as exc:
    out["hub_error"] = "%s: %s" % (type(exc).__name__, exc)
print(json.dumps(out))
'''
# run by the environment's Python, online: may this token download the gated diarization model?
# (an HTTP 401/403, from the response or as a code in the text, not those digits inside a number; "gated" as a
# word: the same reading as classify_failure in scripts/transcribe.py)
_ACCESS_PROBE = r'''
import re
import sys
try:
    from huggingface_hub import auth_check
    auth_check(sys.argv[1])
    print("ok")
except Exception as exc:
    name = type(exc).__name__
    text = str(exc).lower()
    try:
        status = getattr(getattr(exc, "response", None), "status_code", None)
    except Exception:
        status = None
    if (name in ("GatedRepoError", "RepositoryNotFoundError") or status in (401, 403)
            or re.search(r"(?<![\w.])40[13](?![\w.])|\bgated\b", text)):
        print("no_access")
    else:
        print("offline: %s: %s" % (name, " ".join(str(exc).split())[:200]))
'''


def whisperx_env_dir(override: str | os.PathLike | None = None) -> Path:
    """``override`` > env VA_WHISPERX_ENV > %USERPROFILE%\\whisperx-env (~/whisperx-env on macOS)."""
    for value in (os.fspath(override) if override is not None else "", os.environ.get(WHISPERX_ENV, "")):
        value = value.strip().strip('"').strip()
        if value:
            return Path(os.path.abspath(os.path.expanduser(value)))
    return user_home() / TRANSCRIBE_DEFAULTS["env_name"]


def _env_bin(env_dir: Path, name: str) -> Path:
    return env_dir / "Scripts" / f"{name}.exe" if os.name == "nt" else env_dir / "bin" / name


def whisperx_python(env_dir: str | os.PathLike | None = None) -> Path:
    return _env_bin(whisperx_env_dir(env_dir), "python")


def nltk_dir(env_dir: str | os.PathLike | None = None) -> Path:
    """Where the setup puts NLTK's sentence tokenizer (transcribe.py gets it through NLTK_DATA)."""
    return whisperx_env_dir(env_dir) / "nltk_data"


def login_command(env_dir: str | os.PathLike | None = None) -> str:
    """The command the person runs in their own terminal to save the Hugging Face token (setup.md, step 7):
    the token never goes through Claude."""
    hf = _env_bin(whisperx_env_dir(env_dir), "hf")
    return f'& "{hf}" auth login' if os.name == "nt" else f'"{hf}" auth login'


def _sysctl(name: str) -> str:
    try:
        return subprocess.run(["sysctl", "-n", name], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def apple_silicon() -> bool:
    """A Mac with Apple silicon (M1 to M5...), also when this Python runs under Rosetta: sysctl then says the
    processor is arm64."""
    if sys.platform != "darwin":
        return False
    return platform.machine().lower() in ("arm64", "aarch64") or _sysctl("hw.optional.arm64") == "1"


def apple_chip() -> str | None:
    """The name of the Mac's chip ("Apple M4 Pro"), or None."""
    if sys.platform != "darwin":
        return None
    return _sysctl("machdep.cpu.brand_string") or None


def macos_version() -> tuple[int, int] | None:
    """(major, minor) of macOS; None elsewhere or when it cannot be read. A Python built for an old SDK reads
    10.16 on macOS 11 or newer: sw_vers then answers."""
    if sys.platform != "darwin":
        return None
    text = platform.mac_ver()[0]
    if not text or text.startswith("10.16"):
        try:
            text = subprocess.run(["sw_vers", "-productVersion"], capture_output=True, text=True,
                                  timeout=5).stdout.strip() or text
        except (OSError, subprocess.SubprocessError):
            pass
    m = re.match(r"(\d+)(?:\.(\d+))?", text or "")
    return (int(m.group(1)), int(m.group(2) or 0)) if m else None


def mlx_installable() -> bool:
    """MLX has a build for this machine: Apple silicon with macOS 14 or newer (a version that cannot be read
    counts as new, as in _mlx_problem)."""
    if not apple_silicon():
        return False
    mac = macos_version()
    return mac is None or mac >= tuple(TRANSCRIBE_DEFAULTS["mlx_min_macos"])


DEVICE_ENV = "VA_TRANSCRIBE_DEVICE"      # cpu: the whole transcription on the CPU (scripts/transcribe.py reads it too)
_DEVICE_LABELS = {"mlx": "the Apple GPU (MLX)", "mps": "the Apple GPU (MPS)"}


def forced_device() -> str | None:
    """``cpu`` when VA_TRANSCRIBE_DEVICE keeps the transcription on the CPU, else None: the variable knows no other
    device (scripts/transcribe.py's default_device reads it the same way)."""
    return "cpu" if os.environ.get(DEVICE_ENV, "").strip().lower() == "cpu" else None


def device_label(device: str | None) -> str:
    """How the setup and the estimate name a device: mlx and mps are the Apple GPU; cpu and cuda as they are."""
    return _DEVICE_LABELS.get(device or "", device or "cpu")


def platform_supported() -> tuple[bool, str]:
    """WhisperX 3.8.6 needs PyTorch 2.8, built for Windows and Linux x86-64 and for Apple silicon only."""
    if sys.platform == "darwin":
        if not apple_silicon():
            return False, ("this Mac has an Intel processor: PyTorch 2.8, which WhisperX 3.8.6 needs, has no "
                           "build for it, so every video needs its .vtt")
    elif sys.platform not in ("win32", "linux"):
        return False, f"local transcription is not supported on {sys.platform}"
    return True, ""


def mlx_refused(env_dir: str | os.PathLike, versions: dict) -> str | None:
    """Why the setup's proof found that Whisper does not run with MLX on this Mac (scripts/transcribe.py --check
    records it in the environment's folder), while mlx-whisper and mlx keep the versions it tried; else None."""
    try:
        saved = json.loads((Path(env_dir) / TRANSCRIBE_DEFAULTS["mlx_refused_file"]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(saved, dict) or not saved.get("error"):
        return None
    if saved.get("mlx_whisper") != versions.get("mlx-whisper") or saved.get("mlx") != versions.get("mlx"):
        return None
    return str(saved["error"])


def _mlx_problem(versions: dict, module: bool, refused: str | None = None) -> tuple[str | None, str | None]:
    """Why Whisper would not run on the GPU of this Mac with Apple silicon, as (problem, detail); (None, None) when
    it would. problem: ``macos`` (older than 14: MLX has no build for it; the setup cannot change that),
    ``absent`` or ``version`` (mlx-whisper or mlx missing, or another version of either than the setup's:
    --install-transcription installs it), ``refused`` (the setup's proof found MLX failing here: ``refused``
    says why; --install-transcription tries it again)."""
    least = tuple(TRANSCRIBE_DEFAULTS["mlx_min_macos"])
    mac = macos_version()
    if mac is not None and mac < least:
        return "macos", (f"the Apple GPU transcribes from macOS {least[0]} on (MLX has no build for macOS "
                         f"{mac[0]}.{mac[1]}): the transcription runs on the CPU")
    expected, found = TRANSCRIBE_DEFAULTS["mlx_whisper_version"], versions.get("mlx-whisper")
    if not found or not module or not versions.get("mlx"):
        return "absent", "MLX Whisper is not installed, so the transcription runs on the CPU, not on the Apple GPU"
    if found != expected:
        return "version", (f"mlx-whisper {found} is installed, and the skill uses {expected}: the transcription runs "
                           "on the CPU, not on the Apple GPU")
    expected, found = TRANSCRIBE_DEFAULTS["mlx_version"], versions["mlx"]
    if found != expected:     # what transcribe.py's mlx_ready asks too: the version the setup proved
        return "version", (f"mlx {found} is installed, and the skill uses {expected}: the transcription runs on the "
                           "CPU, not on the Apple GPU")
    if refused:
        return "refused", (f"Whisper did not run on the Apple GPU with MLX in the setup's proof ({refused}): the "
                           "transcription runs on the CPU")
    return None, None


def nvidia_info(timeout: float = 15.0) -> dict | None:
    """The first NVIDIA GPU by nvidia-smi: ``{"name", "driver", "driver_major", "vram_mb", "compute_cap"}``,
    or None without one (or without the driver)."""
    exe = shutil.which("nvidia-smi")
    if not exe and os.name == "nt":
        for cand in (Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "nvidia-smi.exe",
                     Path(r"C:\Program Files\NVIDIA Corporation\NVSMI\nvidia-smi.exe")):
            if cand.is_file():
                exe = str(cand)
                break
    if not exe:
        return None
    for fields in ("name,driver_version,memory.total,compute_cap", "name,driver_version,memory.total"):
        try:
            r = subprocess.run([exe, f"--query-gpu={fields}", "--format=csv,noheader,nounits"],
                               stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=timeout, creationflags=_NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            return None
        line = (r.stdout or "").strip().splitlines()[:1]
        if r.returncode == 0 and line:
            parts = [p.strip() for p in line[0].split(",")]
            try:
                major = int(parts[1].split(".")[0])
                vram = int(float(parts[2]))
            except (IndexError, ValueError):
                return None
            cc = None
            if len(parts) > 3:
                try:
                    cc = float(parts[3])
                except ValueError:
                    cc = None
            return {"name": parts[0], "driver": parts[1], "driver_major": major, "vram_mb": vram, "compute_cap": cc}
    return None


def gpu_usable(info: dict | None) -> bool:
    """Whether nvidia_info()'s GPU can transcribe: one older than Volta (compute capability below
    TRANSCRIBE_DEFAULTS["gpu_min_compute_cap"]) cannot; an unknown capability (an old nvidia-smi) counts."""
    if not info:
        return False
    cc = info.get("compute_cap")
    return cc is None or cc >= TRANSCRIBE_DEFAULTS["gpu_min_compute_cap"]


def torch_backend(gpu: dict | None | bool = False) -> str | None:
    """The PyTorch build to install: VA_TORCH_BACKEND when set; None on macOS (PyPI's build, CPU and Metal);
    else ``cu128``/``cu126`` by the NVIDIA driver and this system's minimums (TRANSCRIBE_DEFAULTS["cuda_backends"]:
    cu126 from 528 on Windows, from 525 on Linux), or ``cpu`` (also for a GPU older than Volta, see gpu_usable).
    ``gpu``: nvidia_info()'s answer (None: no GPU); left out, nvidia-smi is asked."""
    forced = os.environ.get(TORCH_BACKEND_ENV, "").strip()
    if forced:
        return forced
    if sys.platform == "darwin":
        return None
    info = nvidia_info() if gpu is False else gpu
    if not gpu_usable(info):
        return "cpu"
    for min_driver, backend in TRANSCRIBE_DEFAULTS["cuda_backends"].get(sys.platform, []):
        if info["driver_major"] >= min_driver:
            return backend
    return "cpu"


def _torch_build(version: str | None) -> str | None:
    """"2.8.0+cu128" -> "cu128"; "2.8.0+cpu" -> "cpu"; "2.8.0" (PyPI: macOS, or Linux CUDA) -> None."""
    if not version or "+" not in version:
        return None
    return version.split("+", 1)[1]


def find_uv() -> list[str] | None:
    """The uv command: the one on PATH, else ``python -m uv`` (pip's), else the installers' usual places."""
    exe = shutil.which("uv")
    if exe:
        return [exe]
    try:
        if importlib.util.find_spec("uv") is not None:
            return [sys.executable, "-m", "uv"]
    except (ImportError, ValueError):
        pass
    home = Path(os.path.expanduser("~"))
    names = ["uv.exe"] if os.name == "nt" else ["uv"]
    folders = [home / ".local" / "bin", home / ".cargo" / "bin"]
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA")
        if local:
            folders.append(Path(local) / "Microsoft" / "WinGet" / "Links")
    else:
        folders += [Path("/opt/homebrew/bin"), Path("/usr/local/bin")]
    for folder in folders:
        for name in names:
            if (folder / name).is_file():
                return [str(folder / name)]
    return None


def _model_files(model: str) -> dict[str, list[str]]:
    d = TRANSCRIBE_DEFAULTS
    out = {WHISPER_MODELS[model]: list(d["whisper_files"])} if model in WHISPER_MODELS else {}
    for repo in d["align_models"].values():
        out[repo] = list(d["align_files"])
    out[d["diarize_model"]] = list(d["diarize_files"])
    return out


def _mlx_files(model: str) -> dict[str, list[str]]:
    """The MLX conversion of ``model``: {repo: [config.json, its weights]} ({} without one)."""
    if model not in WHISPER_MLX_MODELS:
        return {}
    repo, weights = WHISPER_MLX_MODELS[model]
    return {repo: [*TRANSCRIBE_DEFAULTS["mlx_files"], weights]}


def punkt_complete(root: str | os.PathLike, languages: list[str] | None = None) -> bool:
    """The four files NLTK reads for each language (nltk/tokenize/punkt.py) are in ``root/<language>/``: a
    folder cut short by an interrupted extraction does not count."""
    root = Path(root)
    langs = languages or TRANSCRIBE_DEFAULTS["punkt_languages"]
    return all((root / lang / f).is_file() for lang in langs for f in TRANSCRIBE_DEFAULTS["punkt_files"])


def transcription_status(env_dir: str | os.PathLike | None = None, python: str | os.PathLike | None = None,
                         timeout: float = 90.0, gpu: dict | None | bool = False) -> dict:
    """The transcription environment, in about a second and offline. ``ok``: its Python runs and has whisperx
    in the version the setup installs, the modules it needs and NLTK's punkt; ``ready``: also the default
    Whisper model and the alignment models of TRANSCRIBE_DEFAULTS["align_models"] (today Portuguese's) in the
    Hugging Face cache (the setup downloads them, so the first analysis does not). ``state``: ok, absent,
    unsupported (an Intel Mac) or broken (``problem``: python, modules, version or punkt). ``device`` (mlx: the
    GPU of Apple silicon, with MLX; cuda; or cpu), ``default_model`` (large-v3 on an NVIDIA GPU with enough memory,
    large-v3-turbo otherwise), ``token`` (a Hugging Face token is saved: needed to separate the speakers) and
    ``models`` (repo -> in the cache). ``mlx`` is the version of mlx-whisper in the environment (on Apple silicon)
    and, when Whisper would not run on the GPU, ``mlx_problem`` (macos, absent, version or refused: _mlx_problem)
    and ``mlx_detail`` say why; ``forced`` is cpu when VA_TRANSCRIBE_DEVICE keeps the transcription on the CPU
    (no GPU, and no MLX problem either).
    ``python`` replaces the environment's (tests); ``gpu`` replaces nvidia-smi's answer (tests)."""
    d = whisperx_env_dir(env_dir)
    py = Path(python) if python is not None else whisperx_python(d)
    expected = TRANSCRIBE_DEFAULTS["whisperx_version"]
    out = {"id": "transcription", "ok": False, "ready": False, "state": "absent", "problem": "absent",
           "env": as_posix(d), "python": as_posix(py), "python_version": None, "version": None, "expected": expected,
           "torch": None, "backend": None, "device": "cpu", "gpu": None, "default_model": TRANSCRIBE_DEFAULTS["model_cpu"],
           "mlx": None, "mlx_problem": None, "mlx_detail": None, "forced": forced_device(),
           "token": False, "models": {}, "punkt": False, "nltk_data": as_posix(nltk_dir(d)),
           "login_command": login_command(d), "detail": f"no transcription environment at {as_posix(d)}"}

    def broken(problem: str, detail: str) -> dict:
        out.update(state="broken", problem=problem, detail=detail)
        return out

    supported, why = platform_supported()
    if not supported:
        out.update(state="unsupported", problem="platform", detail=why)
        return out
    if not py.is_file():
        return out
    apple = apple_silicon()
    files = _model_files(TRANSCRIBE_DEFAULTS["model_gpu"])
    files.update(_model_files(TRANSCRIBE_DEFAULTS["model_cpu"]))
    if apple:
        files.update(_mlx_files(TRANSCRIBE_DEFAULTS["model_mlx"]))
    try:
        r = subprocess.run([str(py), "-B", "-c", _WHISPERX_PROBE, json.dumps(files)], stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                           creationflags=_NO_WINDOW, env={**os.environ, "PYTHONIOENCODING": "utf-8", "HF_HUB_OFFLINE": "1"})
    except (OSError, subprocess.SubprocessError) as exc:
        return broken("python", f"the Python of {as_posix(d)} did not run: {exc}")
    try:
        probe = json.loads((r.stdout or "").strip().splitlines()[-1])
    except (IndexError, ValueError):
        tail = _last_line(r.stderr or r.stdout)
        return broken("python", f"the Python of {as_posix(d)} exited with {r.returncode}: {tail}".rstrip(": "))
    versions = probe.get("versions") or {}
    out.update(python_version=probe.get("python"), version=versions.get("whisperx"), torch=versions.get("torch"),
               mlx=versions.get("mlx-whisper"), token=bool(probe.get("token")), models=probe.get("cached") or {})
    out["backend"] = _torch_build(out["torch"])
    if probe.get("missing"):
        return broken("modules", f"{as_posix(d)} lacks {', '.join(probe['missing'])}")
    if out["version"] != expected:
        return broken("version", f"{as_posix(d)} has whisperx {out['version'] or 'of an unknown version'}, "
                                 f"and the skill uses {expected}")
    if out["forced"] == "cpu":
        pass                                                  # the person keeps the transcription on the CPU
    elif apple:
        out["mlx_problem"], out["mlx_detail"] = _mlx_problem(versions, bool(probe.get("mlx_module")),
                                                             mlx_refused(d, versions))
        if out["mlx_problem"] is None:
            out.update(device="mlx", gpu={"name": apple_chip() or "Apple silicon"},
                       default_model=TRANSCRIBE_DEFAULTS["model_mlx"])
    elif out["backend"] and out["backend"].startswith("cu"):
        info = nvidia_info() if gpu is False else gpu
        if gpu_usable(info):
            out["device"], out["gpu"] = "cuda", info
            if info["vram_mb"] >= TRANSCRIBE_DEFAULTS["gpu_min_vram_mb"]:
                out["default_model"] = TRANSCRIBE_DEFAULTS["model_gpu"]
    out["punkt"] = punkt_complete(nltk_dir(d) / "tokenizers" / "punkt_tab")
    if not out["punkt"]:
        return broken("punkt", f"NLTK's sentence tokenizer is missing in {as_posix(nltk_dir(d))}")
    whisper = (WHISPER_MLX_MODELS[out["default_model"]][0] if out["device"] == "mlx"
               else WHISPER_MODELS[out["default_model"]])
    want = [whisper, *TRANSCRIBE_DEFAULTS["align_models"].values()]
    out["ready"] = all(out["models"].get(repo) for repo in want)
    where = f"{out['device']}, {out['gpu']['name']}" if out["gpu"] else out["device"]
    what = f"whisperx {out['version']}" + (f" and mlx-whisper {out['mlx']}" if out["device"] == "mlx" else "")
    out.update(ok=True, state="ok", problem=None,
               detail=f"{what} in {as_posix(d)} ({where}; model {out['default_model']})")
    return out


def diarization_status(status: dict | None = None, online: bool = True, timeout: float = 30.0) -> dict:
    """Separating the speakers: a token saved, access to the gated pyannote model (online, when it can be
    checked) and the model in the cache. ``state``: ok, unavailable (no transcription environment),
    no_token, no_access or download (access, but the model is not downloaded yet). Offline, a model in the
    cache counts as ok."""
    st = status if status is not None else transcription_status()
    repo = TRANSCRIBE_DEFAULTS["diarize_model"]
    out = {"id": "speakers", "ok": False, "state": "unavailable", "model": repo, "page": DIARIZE_PAGE,
           "login_command": st.get("login_command"), "cached": bool((st.get("models") or {}).get(repo)),
           "access": None, "detail": "the transcription environment comes first (setup.md, step 6)"}
    if not st.get("ok"):
        return out
    if not st.get("token"):
        out.update(state="no_token", detail="no Hugging Face token saved: the subtitles will not separate the speakers")
        return out
    access = None
    if online:
        try:
            r = subprocess.run([st["python"], "-B", "-c", _ACCESS_PROBE, repo], stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                               creationflags=_NO_WINDOW, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            access = (r.stdout or "").strip().splitlines()[-1] if (r.stdout or "").strip() else f"offline: exit {r.returncode}"
        except (OSError, subprocess.SubprocessError) as exc:
            access = f"offline: {exc}"
    out["access"] = access
    if access == "no_access":
        out.update(state="no_access", detail=f"the saved token has no access to {repo}: accept its conditions at "
                                             f"{DIARIZE_PAGE}, signed in with the same account")
        return out
    if not out["cached"]:
        if access == "ok":
            out.update(state="download", detail=f"token with access to {repo}, but the model is not downloaded yet")
        else:
            out.update(state="download", detail=f"token saved; access to {repo} not confirmed ({access or 'not checked'}) "
                                                 "and the model is not in the cache")
        return out
    note = "access confirmed" if access == "ok" else "the model is in the cache (access not checked online)"
    out.update(ok=True, state="ok", detail=f"token saved, {note}: the subtitles separate the speakers")
    return out


def _fetch(url: str, opener=None, attempts: int = 6, pause_s: float = 2.0, timeout: float = 180.0) -> bytes:
    fetch = opener or (lambda u, t: urllib.request.urlopen(u, timeout=t))
    last = ""
    for attempt in range(1, attempts + 1):
        try:
            with fetch(url, timeout) as r:
                return r.read()
        except Exception as exc:   # the network or the server: try again, with a growing pause
            last = f"{type(exc).__name__}: {exc}"
            if attempt < attempts:
                time.sleep(min(pause_s * attempt, 10.0))
    raise SetupError(f"could not download {url} ({attempts} attempts): {last}")


def prepare_punkt(nltk_data: str | os.PathLike, languages: list[str] | None = None, opener=None,
                  force: bool = False) -> str:
    """NLTK's punkt_tab in ``<nltk_data>/tokenizers/punkt_tab``, whole for each language. NLTK's own downloader
    refuses to run behind some proxies, so the package comes straight from NLTK's repository, at the commit of
    TRANSCRIBE_DEFAULTS["punkt_url"], and nothing is written before its SHA-256 is the expected one. The rule
    is the languages being whole, not the folder existing: an extraction cut short stops in alphabetical order.
    Published by a rename, so the folder is never half there. Returns what it did; raises SetupError."""
    import io
    import zipfile
    tokenizers = Path(nltk_data) / "tokenizers"
    punkt = tokenizers / "punkt_tab"
    mark = punkt / ".complete"
    tmp = tokenizers / "punkt_tab.downloading"
    langs = languages or TRANSCRIBE_DEFAULTS["punkt_languages"]
    has_mark = mark.exists()
    if not force:
        if has_mark and punkt_complete(punkt, langs):
            return "already in place"
        if not has_mark and punkt_complete(punkt, langs):
            mark.touch()
            return "manual installation adopted"
    url, expected = TRANSCRIBE_DEFAULTS["punkt_url"], TRANSCRIBE_DEFAULTS["punkt_sha256"]
    by_hand = (f"download {url} by hand (that exact file, whose SHA-256 is {expected}) and extract it in "
               f"{as_posix(tokenizers)}")
    try:
        data = _fetch(url, opener)
        got = hashlib.sha256(data).hexdigest()
        if got != expected:
            raise SetupError(f"the download has SHA-256 {got}, not the expected {expected}")
    except SetupError as exc:
        raise SetupError(f"could not prepare NLTK's punkt ({exc}); {by_hand}") from None
    if has_mark:
        mark.unlink()
    shutil.rmtree(tmp, ignore_errors=True)
    tokenizers.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = z.namelist()
            if any(n.startswith(("/", "\\")) or ".." in Path(n).parts or ":" in n for n in names):
                raise SetupError("the package has paths outside its folder")
            z.extractall(tmp)
        missing = [n for n in names if not (tmp / n).exists()]
        root = tmp / "punkt_tab"
        if missing:
            raise SetupError(f"{len(missing)} file(s) did not extract (e.g. {missing[0]})")
        if not root.is_dir():
            raise SetupError("the package has no punkt_tab/ folder")
        if not punkt_complete(root, langs):
            raise SetupError(f"the package lacks {', '.join(langs)} whole")
        (root / ".complete").touch()
        shutil.rmtree(punkt, ignore_errors=True)
        os.replace(root, punkt)
    except SetupError as exc:
        raise SetupError(f"could not prepare NLTK's punkt ({exc}); {by_hand}") from None
    except (OSError, zipfile.BadZipFile) as exc:
        raise SetupError(f"could not prepare NLTK's punkt ({type(exc).__name__}: {exc}); {by_hand}") from None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return "downloaded"


def _uv_hint() -> str:
    """How to install uv on this system, for when pip could not (PEP 668 refuses it on Homebrew's Python and on
    most Linux distributions): never that same pip command again."""
    if sys.platform == "darwin":
        return "install uv with Homebrew (brew install uv) and run it again"
    if sys.platform == "win32":
        return "install uv (winget install --id=astral-sh.uv -e) and run it again"
    package = {"dnf": "sudo dnf install uv", "pacman": "sudo pacman -S uv"}.get(linux_packager())
    if package:
        return f"install uv ({package}) and run it again"
    return "install uv with its installer (curl -LsSf https://astral.sh/uv/install.sh | sh) and run it again"


def install_transcription(env_dir: str | os.PathLike | None = None, runner=None, opener=None, uv: list[str] | None = None,
                          backend: str | None | bool = False, base_python: str | None = None) -> dict:
    """Create or repair the transcription environment, skipping what is already done: uv (pip's, in the version
    of TRANSCRIBE_DEFAULTS["uv_version"], when it is missing), ``uv venv --python 3.12`` (uv downloads that
    Python when the machine lacks it: WhisperX needs one older than 3.14), ``uv pip install`` of whisperx and
    the PyTorch build of this machine
    (``torch_backend``), NLTK's punkt, and then the proof: transcribe.py --check loads the default Whisper
    model, the alignment models of the setup's languages and, with a token, pyannote, downloading them on the
    way. A proof that cannot import whisperx reinstalls it once, and so does one that finds the MLX packages
    failing (``mlx_broken``: a module that does not import, MLX's Metal library that does not load), before it
    proves the environment again. ``runner(cmd, timeout) -> (code, output)``,
    ``opener``, ``uv`` and ``backend`` replace the subprocess, the download, uv and the GPU detection (tests).
    Returns ``{"env", "done", "status", "check"}``; raises SetupError with the end of the failing step's output."""
    supported, why = platform_supported()
    if not supported:
        raise SetupError(why)
    d = whisperx_env_dir(env_dir)
    py = whisperx_python(d)
    done: list[str] = []
    timeouts = TRANSCRIBE_DEFAULTS

    def attempt(cmd: list, timeout: float, env: dict | None = None) -> tuple[int, str]:
        try:
            if runner is not None:
                return runner([str(c) for c in cmd], timeout)
            return _run_step([str(c) for c in cmd], timeout, env)
        except (OSError, subprocess.SubprocessError) as exc:
            return -1, f"{type(exc).__name__}: {exc}"

    def step(cmd: list, what: str, timeout: float, env: dict | None = None, hint: str = "") -> str:
        code, output = attempt(cmd, timeout, env)
        if code != 0:
            tail = " | ".join([line.strip() for line in output.splitlines() if line.strip()][-3:])
            raise SetupError(f"could not {what} (exit {code}): {tail}" + (f"; {hint}" if hint else ""))
        done.append(what)
        return output

    uvc = uv if uv is not None else find_uv()
    if uvc is None:
        uv_pin = f"uv=={TRANSCRIBE_DEFAULTS['uv_version']}"
        step([base_python or sys.executable, "-m", "pip", "install", "--user", "--disable-pip-version-check", uv_pin],
             f"install uv (python -m pip install --user {uv_pin})", 900.0, hint=_uv_hint())
        uvc = [base_python or sys.executable, "-m", "uv"]
    st = transcription_status(d) if py.is_file() else None
    if st is not None and st["problem"] == "python":       # a folder whose Python does not run: start over
        if not (d / "pyvenv.cfg").is_file():
            raise SetupError(f"{as_posix(d)} is not a Python environment: move it away, or point VA_WHISPERX_ENV elsewhere")
        shutil.rmtree(d, ignore_errors=True)
        done.append(f"remove the environment {as_posix(d)}, whose Python did not run")
        st = None
    if not py.is_file():
        if d.exists() and any(d.iterdir()) and not (d / "pyvenv.cfg").is_file():
            raise SetupError(f"{as_posix(d)} exists and is not a Python environment: move it away, or point "
                             "VA_WHISPERX_ENV elsewhere")
        step(uvc + ["venv", "--python", TRANSCRIBE_DEFAULTS["python"], str(d)],
             f"create the environment {as_posix(d)} (Python {TRANSCRIBE_DEFAULTS['python']})", 1800.0)
        st = None
    want = torch_backend() if backend is False else backend
    if st is None:
        st = transcription_status(d)
    pkgs = [f"whisperx=={TRANSCRIBE_DEFAULTS['whisperx_version']}", *TRANSCRIBE_DEFAULTS["torch_packages"]]
    install = uvc + ["pip", "install", "--python", str(py)] + (["--torch-backend", want] if want else [])
    mlx = [f"mlx-whisper=={TRANSCRIBE_DEFAULTS['mlx_whisper_version']}", f"mlx=={TRANSCRIBE_DEFAULTS['mlx_version']}"]

    def with_mlx(status: dict) -> list:
        """MLX Whisper's pins, in every command that resolves whisperx's dependencies once mlx-whisper is in the
        environment (or about to be): numba, which only mlx-whisper brings, caps numpy, and uv keeps that cap only
        when mlx-whisper is in the command (a --reinstall would otherwise take a numpy numba refuses). Only where
        the skill uses MLX (mlx_installable: Apple silicon, macOS 14 or newer): MLX never runs elsewhere, and some
        systems have no build of it (macOS 13, a Linux older than glibc 2.35), where the pins would fail the
        command."""
        if not mlx_installable():
            return []
        return mlx if status.get("mlx") or status.get("mlx_problem") in ("absent", "version") else []

    wrong_build = bool(want) and st.get("torch") is not None and _torch_build(st.get("torch")) != want
    if st["problem"] in ("absent", "modules", "version") or wrong_build:
        what = f"install whisperx {TRANSCRIBE_DEFAULTS['whisperx_version']} with the {want or 'default'} PyTorch build"
        step(install + (["--reinstall-package", "torch"] if wrong_build else []) + pkgs + with_mlx(st), what,
             timeouts["install_timeout_s"])
        st = transcription_status(d)
    # MLX installed again over what is there (their files put back: uv counts a package whose metadata is there as
    # installed); --reinstall-package also has uv read PyPI's index again, so only when something is missing
    mlx_again = ["--reinstall-package", "mlx-whisper", "--reinstall-package", "mlx", "--reinstall-package", "mlx-metal"]
    again = False
    if st.get("mlx_problem") in ("absent", "version"):   # Apple silicon, macOS 14 or newer: the GPU
        # with whisperx and torch in the same command, uv resolves mlx-whisper's dependencies without moving them.
        # absent with mlx-whisper's version known: its metadata without its files (an install cut short, a folder
        # removed), which only a reinstall puts back
        again = st["mlx_problem"] == "absent" and bool(st.get("mlx"))
        step(install + (mlx_again if again else []) + pkgs + mlx,
             f"install {mlx[0]} and {mlx[1]} " + ("again (their files were missing)" if again
                                                  else "(Whisper on the Apple GPU)"), timeouts["install_timeout_s"])
    result = prepare_punkt(nltk_dir(d), opener=opener)
    if result != "already in place":
        done.append(f"NLTK punkt: {result}")
    st = transcription_status(d)
    if not st["ok"]:
        raise SetupError(f"{st['detail']} after the installation")
    check = [str(py), "-B", str(TRANSCRIBE_SCRIPT), "--check", "--model", st["default_model"], "--diarize"]
    for lang in TRANSCRIBE_DEFAULTS["setup_languages"]:
        check += ["--align", lang]
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
           "NLTK_DATA": str(nltk_dir(d)), "PYTHONWARNINGS": "ignore"}
    env.pop("PYTHONPATH", None)

    def proved(code: int, output: str) -> dict:
        """The proof's JSON, its last line; SetupError with why it failed."""
        proof = None
        for line in reversed(output.splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    proof = json.loads(line)
                except ValueError:
                    proof = None
                break
        if code == 0 and isinstance(proof, dict):
            return proof
        crash = crash_of(code, output)    # on Windows also an abort's exit 3 (faulthandler's dump comes with it)
        detail = (proof or {}).get("error") or "; ".join(
            f"{k}: {v}" for k, v in ((proof or {}).get("align") or {}).items() if v != "ok") or _error_line(
            output, crashed=crash is not None) or "no output"
        if crash:     # killed past every except: native code, the GPU's own (Metal's, a driver's) where one runs
            # a CUDA build of PyTorch: the proof runs on the NVIDIA GPU when PyTorch sees it, nvidia-smi or not
            gpu = forced_device() != "cpu" and (apple_silicon() or str(st.get("backend") or "").startswith("cu"))
            raise SetupError(f"the proof of the environment {ended_by(code, crash)}: {detail}" + (
                f". A crash in the GPU's own code does this: with {DEVICE_ENV}=cpu the proof and the transcriptions "
                "run on the CPU" if gpu else ""))
        how = ended_by(code) if code != -1 else None     # -1: attempt's own (the time ran out, or no start)
        if how:       # a signal: the system's (SIGKILL: short of memory) or from outside
            raise SetupError(f"the proof of the environment {how}: {detail}")
        # exit 4: a model that did not download or load; -1: the time ran out (a slow download) or it did not start
        raise SetupError(f"the proof of the environment failed (exit {code}): {detail}" + (
            ". A download that failed resumes when you run it again" if code in (4, -1) else ""))

    code, output = attempt(check, timeouts["check_timeout_s"], env)
    if code == 3 and not crash_of(code, output):    # whisperx does not import: reinstall it, once (a Windows
        # abort's exit 3 comes with faulthandler's dump: a crash, which proved reports, not a package to reinstall)
        step(install + ["--reinstall"] + pkgs + with_mlx(st), "reinstall whisperx, which did not load "
             f"({_error_line(output)})", timeouts["install_timeout_s"])
        code, output = attempt(check, timeouts["check_timeout_s"], env)
    proof = proved(code, output)
    if proof.get("mlx_broken") and not again:
        # the MLX packages failed in the proof (a module that does not import, MLX's Metal library that does not
        # load: a damaged file, a dependency moved since): installed again, once, and the environment proved again.
        # Not for a Metal GPU MLX does not see (a virtual machine) or one short of memory: no package's fault
        try:
            step(install + mlx_again + pkgs + mlx, f"install {mlx[0]} and {mlx[1]} again (Whisper did not run with "
                 f"MLX: {proof['mlx_error']})", timeouts["install_timeout_s"])
        except SetupError as exc:    # offline, or PyPI out of reach: the proof stands, on the CPU
            done.append(f"{exc}: the next run of the setup tries it again")
        else:
            code, output = attempt(check, timeouts["check_timeout_s"], env)
            proof = proved(code, output)
    if proof.get("mlx_error"):
        done.append(f"Whisper did not run on the Apple GPU with MLX ({proof['mlx_error']}): the videos are "
                    "transcribed on the CPU")
    # each part where it runs: Whisper (MLX on the Apple GPU), the alignment and pyannote (MPS there, or the CPU)
    where = (f"downloaded and loaded {st['default_model']} on {device_label(proof.get('device'))} and the alignment "
             f"of {', '.join(TRANSCRIBE_DEFAULTS['setup_languages'])}")
    if proof.get("align_device"):
        where += f" on {device_label(proof['align_device'])}"
    if proof.get("diarization") == "ok" and proof.get("diarization_device"):
        where += f"; pyannote on {device_label(proof['diarization_device'])}"
    done.append(where)
    return {"env": as_posix(d), "done": done, "status": transcription_status(d), "check": proof}
