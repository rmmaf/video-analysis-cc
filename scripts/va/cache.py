"""Per-video cache: keys, stage folders, stage.json, heartbeat locks, GC (spec section 7).

Layout (``<home>/cache/<video_key>/``)::

    source.json  probe.json  last_used  .lock
    cues-<h8>/     cues.json  stage.json
    frames-<h8>/   F0001_000000.jpg ...  frames.json  samples.csv  stage.json
    batches-<h8>/  batch_001.md/.json  sheet_001.jpg ...  batches.json  timeline.json
                   transcript.md  summary.json  overview.jpg  stage.json
    webcam-<h8>/   timeline.json  webcam_mask.log  stage.json   (the webcam timeline: va/webcam.py)
    transcript-<h8>/  asr.json  diar-<h8>.json  *.vtt  stage.json  partial/   (local transcription: va/transcript.py)

Keys
- ``video_key`` = slug + "-" + fp8, fp8 = sha1(NFC.casefold(abs path) | size | mtime_ns)[:8].
- ``cues-<h8>``    = sha1(vtt bytes, VTT_VERSION, effective cue params).
- ``frames-<h8>``  = sha1(video_key, effective frame params (range included), ALGO_VERSION).
- ``batches-<h8>`` = sha1(frames key, cues key, effective batch params (the ``range``
  included), RENDER_VERSION, title and source paths rendered into the outputs).
  Changing the batch size never re-extracts frames; a ``range`` gets its own batches folder.

Ownership: stage functions write their content files only; this module writes ``stage.json``
last, atomically. A folder without a valid ``stage.json`` is deleted and rebuilt; a completed
folder is never overwritten (new parameters give a new folder). ``--force`` rebuilds the named
stage and everything downstream; a rebuilt upstream stage also rebuilds the batches.

Locks never signal a process (on Windows ``os.kill`` calls TerminateProcess): ``.lock`` is created
with O_CREAT|O_EXCL, its mtime is a heartbeat refreshed every 30 s, and a lock without a heartbeat
for 10 min is stale. A lock whose process has ended on this machine is taken at once (``owner_gone``:
``os.kill(pid, 0)``, which sends nothing, on macOS and Linux; OpenProcess on Windows). A second process
polls every 2 s for up to 30 min. The heartbeat renews only a lock that still carries its token, and a
stage calls ``VideoLock.check`` before it publishes: a lock taken by another process (after the computer
slept for more than 10 min) raises ``LockLost``.

SIGTERM and SIGHUP (SIGBREAK on Windows) stop prepare.py and its pool workers the way Ctrl+C does
(``handle_stop_signals``): the locks are released and the child processes killed on the way out.

``prepare_video`` is the top-level, plain-data worker run in-process or in a spawn
ProcessPool (spec section 8, item 9). Stage functions are resolved lazily with ``stage_fn``.
"""
from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import importlib
import importlib.util
import json
import math
import os
import re
import shutil
import signal
import socket
import stat
import sys
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from . import ALGO_VERSION, RENDER_VERSION, VERSION, VTT_VERSION
from .common import as_posix, nfc_casefold, read_json, slugify, write_json, write_text

__all__ = [
    "KEY_RE", "LOCK_FILES", "LOCK_HEARTBEAT_S", "LOCK_POLL_S", "LOCK_STALE_S", "LOCK_WAIT_S", "STAGES",
    "STAGE_OVERRIDES", "STOP_SIGNALS", "TRANSCRIPT_LOCK", "LockLost", "LockTimeout", "StageUnavailable", "VideoLock",
    "canonical_json", "child_init", "dir_size", "fresh_dir", "expand_force", "file_sha1", "frames_key", "gc_cache", "h8",
    "handle_stop_signals", "info_get", "iso_now", "mark_stopping", "owner_gone",
    "plain", "pool_job", "prepare_video", "process_state", "read_stage", "rmtree_robust", "stage_dir", "stage_fn",
    "stage_hits", "stage_keys", "stage_valid", "cached_probe", "touch_last_used", "video_fingerprint", "video_key",
    "write_stage_json",
]

STAGES = ("cues", "frames", "batches")
STAGE_SCHEMA = "va.stage/1"

LOCK_HEARTBEAT_S = 30.0
LOCK_STALE_S = 600.0
LOCK_WAIT_S = 1800.0
LOCK_POLL_S = 2.0
TRANSCRIPT_LOCK = ".transcript.lock"      # the local transcription's own lock (va/transcript.py), held for hours
LOCK_FILES = (".lock", TRANSCRIPT_LOCK)   # the locks of a video's folder: --gc takes both, or leaves the folder
KEY_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*-[0-9a-f]{8}")   # video_key: slugify(stem) + "-" + fp8
_GC_GRAVE_RE = re.compile(KEY_RE.pattern + r"\.gc-[0-9a-f]{8}")   # a folder --gc renamed and could not delete
STOP_SIGNALS = ("SIGTERM", "SIGHUP", "SIGBREAK")   # the end of a task, of its terminal; Ctrl+Break on Windows


# --- helpers ------------------------------------------------------------------------------------

def iso_now(t: float | None = None) -> str:
    """Local time, ISO 8601 to the second (only in non-deterministic files)."""
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() if t is None else t))


def _json_default(obj: Any) -> Any:
    if isinstance(obj, os.PathLike):
        return as_posix(os.fspath(obj))
    if isinstance(obj, (set, frozenset)):
        return sorted(obj, key=str)
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.asdict(obj)
    raise TypeError(f"not JSON-serializable: {type(obj).__name__}")


def canonical_json(obj: Any) -> str:
    """Key-sorted compact JSON used for hashing (equal content -> equal text)."""
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
                      default=_json_default)


def h8(obj: Any) -> str:
    return hashlib.sha1(canonical_json(obj).encode("utf-8")).hexdigest()[:8]


def file_sha1(path: str | os.PathLike, chunk: int = 1 << 20) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def plain(obj: Any) -> Any:
    """Any probe/stage result -> JSON-ready data (dataclass, mapping, namedtuple, object)."""
    if obj is None or isinstance(obj, (str, bool, int)):
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, os.PathLike):
        return as_posix(os.fspath(obj))
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: plain(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, Mapping):
        return {str(k): plain(v) for k, v in obj.items()}
    if hasattr(obj, "_asdict"):
        return plain(obj._asdict())
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [plain(v) for v in obj]
    if hasattr(obj, "__dict__"):
        return {k: plain(v) for k, v in vars(obj).items() if not k.startswith("_")}
    return str(obj)


def info_get(info: Any, *keys: str, default: Any = None) -> Any:
    """First present field of a VideoInfo (attribute or mapping key)."""
    for key in keys:
        if isinstance(info, Mapping):
            if info.get(key) is not None:
                return info[key]
        elif getattr(info, key, None) is not None:
            return getattr(info, key)
    return default


def dir_size(path: str | os.PathLike) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


def _clear_readonly(func, path, exc):
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except FileNotFoundError:
        pass


def rmtree_robust(path: str | os.PathLike, attempts: int = 6) -> bool:
    """Delete a folder tree, clearing read-only bits and retrying with backoff (antivirus, the
    indexer or an open viewer can hold files for a moment on Windows). True when it is gone."""
    p = Path(path)
    delay = 0.05
    for _ in range(attempts):
        if not os.path.lexists(p):
            return True
        try:
            if sys.version_info >= (3, 12):
                shutil.rmtree(p, onexc=_clear_readonly)
            else:  # pragma: no cover - Python 3.10/3.11
                shutil.rmtree(p, onerror=lambda f, q, e: _clear_readonly(f, q, e[1]))
        except FileNotFoundError:
            return True
        except OSError:
            time.sleep(delay)
            delay *= 2
    return not os.path.lexists(p)


def fresh_dir(path: str | os.PathLike, attempts: int = 10) -> Path:
    """An empty folder at ``path`` (deleting what is there). On Windows a folder just deleted can
    linger in a delete-pending state while another process (antivirus, indexer, a viewer) still
    has a handle on it; creating it again then fails for a moment, so mkdir is retried."""
    p = Path(path)
    delay = 0.05
    for _ in range(attempts):
        rmtree_robust(p)
        try:
            p.mkdir(parents=True)
            return p
        except FileExistsError:
            if p.is_dir() and not any(p.iterdir()):
                return p
        except PermissionError:
            pass
        time.sleep(delay)
        delay = min(delay * 2, 1.0)
    p.mkdir(parents=True, exist_ok=True)
    return p


# --- stage functions (lazy imports; test hooks) -------------------------------------------------

STAGE_OVERRIDES: dict[str, Callable[..., Any]] = {}   # tests: in-process replacements by name
SHIM_ENV = "VA_STAGES_SHIM"   # tests: path of a .py file defining replacements (inherited by spawn children)

_STAGE_HOME = {   # name -> (module, attribute)
    "probe_video": ("va.probe", "probe_video"),
    "effective_frame_params": ("va.frame_params", "effective_frame_params"),   # numpy-free (warm runs)
    "run_frames_stage": ("va.extract", "run_frames_stage"),
    "estimate_frames_seconds": ("va.extract", "estimate_seconds"),
    "effective_cue_params": ("va.vtt", "effective_cue_params"),
    "run_cues_stage": ("va.vtt", "run_cues_stage"),
    "effective_batch_params": ("va.batching", "effective_batch_params"),
    "run_batches_stage": ("va.render", "run_batches_stage"),
    "run_webcam_mask": ("va.webcam", "run_process"),   # the webcam_mask.py subprocess (webcam-<h8>)
    "run_transcribe": ("va.webcam", "run_process"),    # the transcribe.py subprocess (transcript-<h8>), same runner
    "make_shots": ("va.shots", "make_shots"),          # screenshots for the speaker-count agent (shots-<h8>)
}
EXEC_ONLY_FRAME_KEYS = ("sequential",)   # execution choices with identical output: not in the frames key
_shim_cache: dict[str, Any] = {}


class StageUnavailable(RuntimeError):
    """A stage module is missing or broken (incomplete installation)."""


def _load_shim() -> Any:
    path = os.environ.get(SHIM_ENV, "").strip()
    if not path:
        return None
    if path not in _shim_cache:
        spec = importlib.util.spec_from_file_location("va_stages_shim", path)
        if spec is None or spec.loader is None:
            raise StageUnavailable(f"{SHIM_ENV}={path!r} is not a Python module")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _shim_cache[path] = module
    return _shim_cache[path]


def stage_fn(name: str) -> Callable[..., Any]:
    """The stage function ``name`` (see ``_STAGE_HOME``), imported on first use."""
    if name in STAGE_OVERRIDES:
        return STAGE_OVERRIDES[name]
    shim = _load_shim()
    if shim is not None and hasattr(shim, name):
        return getattr(shim, name)
    module_name, attr = _STAGE_HOME[name]
    try:
        module = importlib.import_module(module_name)
    except ImportError as exc:
        raise StageUnavailable(f"{module_name} could not be imported ({exc})") from exc
    fn = getattr(module, attr, None)
    if fn is None:
        raise StageUnavailable(f"{module_name} does not define {attr}()")
    return fn


# --- keys ---------------------------------------------------------------------------------------

def video_fingerprint(path: str | os.PathLike) -> str:
    """fp8 = sha1(NFC.casefold(absolute path) | size | mtime_ns)[:8]: a moved, renamed or edited
    video gets a new key (and is extracted again)."""
    absolute = os.path.normpath(os.path.abspath(os.fspath(path)))
    st = os.stat(absolute)
    return hashlib.sha1(f"{nfc_casefold(absolute)}|{st.st_size}|{st.st_mtime_ns}".encode("utf-8")).hexdigest()[:8]


def video_key(path: str | os.PathLike) -> str:
    return f"{slugify(Path(path).stem)}-{video_fingerprint(path)}"


def frames_key(vkey: str, frame_params: dict) -> str:
    """The frames key alone: it does not depend on the subtitles, so a video whose subtitles are still to be
    transcribed already knows whether its frames are in the cache."""
    params = {k: v for k, v in dict(frame_params).items() if k not in EXEC_ONLY_FRAME_KEYS}
    return h8({"stage": "frames", "version": ALGO_VERSION, "video_key": vkey, "params": params})


def cues_key(vtt_path: str | os.PathLike, cue_params: dict) -> str:
    """h8 key of the cues stage: the subtitles' bytes and the effective cue params."""
    return h8({"stage": "cues", "version": VTT_VERSION, "vtt_sha1": file_sha1(vtt_path), "params": cue_params})


def stage_keys(vkey: str, vtt_path: str | os.PathLike, params: dict, meta: dict | None = None) -> dict:
    """``{"cues", "frames", "batches"}`` h8 keys from the effective params of each stage.

    ``params`` = ``{"cues": {...}, "frames": {...}, "batches": {...}}`` (effective, JSON data).
    ``meta``: values rendered into the batch outputs (title, video_path, vtt_path).
    """
    cues = cues_key(vtt_path, params["cues"])
    frames = frames_key(vkey, params["frames"])
    batches = h8({"stage": "batches", "version": RENDER_VERSION, "cues": cues, "frames": frames,
                  "params": params["batches"], "meta": meta or {}})
    return {"cues": cues, "frames": frames, "batches": batches}


def stage_dir(video_dir: str | os.PathLike, stage: str, key: str) -> Path:
    if stage not in STAGES:
        raise ValueError(f"unknown stage {stage!r}")
    return Path(video_dir) / f"{stage}-{key}"


def expand_force(force: str | None) -> set[str]:
    """--force value -> stages to rebuild (the named one and everything downstream)."""
    if not force:
        return set()
    return {"all": set(STAGES), "cues": {"cues", "batches"}, "frames": {"frames", "batches"},
            "batches": {"batches"}}[force]


# --- stage.json -----------------------------------------------------------------------------------

def read_stage(sdir: str | os.PathLike) -> dict | None:
    try:
        doc = read_json(Path(sdir) / "stage.json")
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def write_stage_json(sdir: str | os.PathLike, stage: str, key: str, **fields: Any) -> dict:
    """Mark a stage folder complete: written last, atomically (temp file + os.replace)."""
    doc = {"schema": STAGE_SCHEMA, "stage": stage, "key": key, "status": "complete", "created": iso_now(),
           "version": VERSION, **{k: plain(v) for k, v in fields.items()}}
    write_json(Path(sdir) / "stage.json", doc)
    return doc


def _frames_files_ok(sdir: Path) -> bool:
    try:
        doc = read_json(sdir / "frames.json")
        files = {f["file"] for f in doc["frames"]}
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return bool(files) and all(os.path.isfile(sdir / name) for name in files)


def stage_valid(sdir: str | os.PathLike, stage: str, key: str) -> bool:
    """Complete ``stage.json`` with the same key, plus the stage's own files: cues.json; frames.json
    and every JPEG it lists; summary.json, batches.json and every batch_NNN.md."""
    sdir = Path(sdir)
    doc = read_stage(sdir)
    if not doc or doc.get("status") != "complete" or doc.get("key") != key or doc.get("stage") != stage:
        return False
    if stage == "cues":
        return (sdir / "cues.json").is_file()
    if stage == "frames":
        return _frames_files_ok(sdir)
    result = doc.get("result") or {}
    n = result.get("n_batches")
    if not isinstance(n, int) or n < 1 or not isinstance(result.get("batch_images"), list):
        return False
    if not ((sdir / "summary.json").is_file() and (sdir / "batches.json").is_file()):
        return False
    return all((sdir / f"batch_{i:03d}.md").is_file() for i in range(1, n + 1))


def stage_hits(video_dir: str | os.PathLike, keys: dict, force: set[str] | frozenset[str] | tuple = ()) -> dict:
    """``{"cues", "frames", "batches"}`` -> True when that stage is valid and not forced; a stage
    rebuilt upstream also rebuilds the batches (same rule as ``prepare_video``). Only ``stat``
    and small JSON reads: no subprocess, no frame engine import."""
    hits = {s: s not in force and stage_valid(stage_dir(video_dir, s, keys[s]), s, keys[s]) for s in STAGES}
    if not (hits["cues"] and hits["frames"]):
        hits["batches"] = False
    return hits


def cached_probe(video_dir: str | os.PathLike, video_path: str | os.PathLike) -> dict | None:
    """The ``probe.json`` that ``prepare_video`` keeps per video, as a plain dict, or None when it is
    missing, unreadable or not about this file. The ``video_key`` folder is already tied to the
    file's path, size and mtime, so a fully cached run needs no ffprobe."""
    try:
        doc = read_json(Path(video_dir) / "probe.json")
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict):
        return None
    try:
        usable = float(doc["duration_s"]) > 0 and int(doc["width"]) > 0 and int(doc["height"]) > 0
        same = nfc_casefold(os.path.normpath(str(doc["path"]))) == nfc_casefold(
            os.path.normpath(os.path.abspath(os.fspath(video_path))))
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    return doc if usable and same else None


def touch_last_used(video_dir: str | os.PathLike) -> None:
    write_text(Path(video_dir) / "last_used", iso_now() + "\n")


# --- lock -----------------------------------------------------------------------------------------

class LockTimeout(TimeoutError):
    def __init__(self, path: Path, waited_s: float, holder: str):
        self.path, self.waited_s, self.holder = path, waited_s, holder
        super().__init__(f"lock {as_posix(path)} busy for {waited_s:.0f} s ({holder or 'unknown owner'})")


class LockLost(RuntimeError):
    """The lock was taken by another process while this one worked (the computer slept for more than
    ``stale_s``, and the other one broke it): this process must not publish what it made."""

    def __init__(self, path: Path, holder: str):
        self.path, self.holder = path, holder
        super().__init__(f"lock {as_posix(path)} taken by another process ({holder or 'unknown owner'}) while this "
                         "one worked (the computer slept?): its result is not published")


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


# Is a process alive? Never a signal: on Windows os.kill calls TerminateProcess, so there it is OpenProcess.
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
_ERROR_ACCESS_DENIED = 5
_ERROR_INVALID_PARAMETER = 87      # OpenProcess of a pid that runs no process
_kernel32: list = []


def _linux_stat(pid: int) -> tuple[str, str] | None:
    """(state, start time in clock ticks since boot) of a process, from /proc/<pid>/stat."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            data = fh.read()
        fields = data[data.rindex(b")") + 2:].split()   # the name, in parentheses, may hold spaces
        return fields[0].decode("ascii"), fields[19].decode("ascii")
    except (OSError, ValueError, IndexError, UnicodeDecodeError):
        return None


def _posix_process_state(pid: int) -> tuple[bool | None, str | None]:
    try:
        os.kill(pid, 0)   # signal 0 sends nothing: it only says whether the process exists
    except ProcessLookupError:
        return False, None
    except PermissionError:
        pass              # it exists, under another user
    except OSError:
        return None, None
    stat_ = _linux_stat(pid) if sys.platform.startswith("linux") else None
    if stat_ is None:     # macOS: no start time, so a reused pid counts as alive (the 10-minute rule decides)
        return True, None
    state, started = stat_
    return state not in ("Z", "X"), started   # a zombie has ended; its parent just did not collect it yet


def _win_kernel32() -> Any:
    if not _kernel32:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.OpenProcess.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32)
        k32.GetExitCodeProcess.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32))
        k32.GetProcessTimes.argtypes = (ctypes.c_void_p,) + (ctypes.POINTER(ctypes.c_uint64),) * 4   # FILETIMEs
        k32.CloseHandle.argtypes = (ctypes.c_void_p,)
        _kernel32.append((k32, ctypes.get_last_error))
    return _kernel32[0]


def _win_process_state(pid: int, api: tuple | None = None) -> tuple[bool | None, str | None]:
    """OpenProcess, GetExitCodeProcess and GetProcessTimes. ``api``: (kernel32, get_last_error), for the tests."""
    import ctypes
    k32, last_error = api or _win_kernel32()
    handle = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        err = last_error()
        if err == _ERROR_INVALID_PARAMETER:
            return False, None
        return (True if err == _ERROR_ACCESS_DENIED else None), None   # denied: it exists (another user, elevated)
    try:
        code = ctypes.c_uint32()
        if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return None, None
        if code.value != _STILL_ACTIVE:   # ended; someone still holds a handle on it
            return False, None
        created, times = ctypes.c_uint64(), [ctypes.c_uint64() for _ in range(3)]
        if not k32.GetProcessTimes(handle, ctypes.byref(created), *(ctypes.byref(t) for t in times)):
            return True, None
        return True, str(created.value)
    finally:
        k32.CloseHandle(handle)


def process_state(pid: int) -> tuple[bool | None, str | None]:
    """``(alive, started)`` of the process ``pid`` of this machine: ``alive`` is None when it cannot be told;
    ``started`` marks when it started (Linux: clock ticks since boot; Windows: its creation time), to tell it
    from a later process that reuses the pid, or None where it is not known (macOS)."""
    if os.name != "nt":
        return _posix_process_state(pid)
    try:
        return _win_process_state(pid)
    except Exception:   # ctypes trouble: a lock never fails for this check, it is left to the 10-minute rule
        return None, None


def _pid_namespace() -> str | None:
    """Linux: the pid namespace of this process (two containers may share a folder and a host name)."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        return os.readlink("/proc/self/ns/pid")
    except OSError:
        return None


def owner_gone(text: str | None) -> bool:
    """Whether a lock file's content names a process of this machine that has ended: the same host name
    (and, on Linux, the same pid namespace), and a pid that runs no process, or a later one (another start
    time). False when that cannot be told: another machine, a lock of an older version, an unreadable file."""
    try:
        doc = json.loads(text or "")
        pid, host = doc["pid"], doc["host"]
    except (ValueError, KeyError, TypeError):
        return False
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or host != socket.gethostname():
        return False
    if doc.get("pidns") != _pid_namespace():
        return False
    alive, started = process_state(pid)
    if alive is None:
        return False
    return not alive or (doc.get("started") is not None and started is not None and started != doc["started"])


class VideoLock:
    """Heartbeat lock file (spec section 7). Use as a context manager.

    The holder's thread refreshes the file's mtime every ``heartbeat_s``, while the file still carries
    its token. Another process breaks it (rename to a unique name, verify, delete) when it is stale,
    after ``stale_s`` without a refresh, or at once when its process has ended on this machine
    (``owner_gone``); otherwise it polls every ``poll_s`` up to ``wait_s`` and then raises
    LockTimeout. Processes are never signalled. ``check()`` before publishing: LockLost when the
    lock was taken meanwhile.
    """

    def __init__(self, path: str | os.PathLike, *, wait_s: float = LOCK_WAIT_S, poll_s: float = LOCK_POLL_S,
                 stale_s: float = LOCK_STALE_S, heartbeat_s: float = LOCK_HEARTBEAT_S,
                 on_wait: Callable[[str], None] | None = None):
        self.path = Path(path)
        self.wait_s, self.poll_s, self.stale_s, self.heartbeat_s = wait_s, poll_s, stale_s, heartbeat_s
        self.on_wait = on_wait
        self.token = f"{os.getpid()}-{uuid.uuid4().hex[:12]}"
        self.broke_stale = False
        self.lost = False
        self.waited_s = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _holder(self) -> str:
        text = _read_text(self.path) or ""
        try:
            d = json.loads(text)
            return f"pid {d.get('pid')} on {d.get('host')}, since {d.get('created')}"
        except ValueError:
            return ""

    def _break_if_stale(self) -> bool:
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            return True
        except OSError:
            return False
        before = _read_text(self.path)
        stale = time.time() - st.st_mtime >= self.stale_s
        if not stale and not owner_gone(before):   # a process of this machine that ended: no need to wait
            return False
        grave = self.path.with_name(f"{self.path.name}.stale-{os.getpid()}-{uuid.uuid4().hex[:8]}")
        try:
            os.rename(self.path, grave)
        except FileNotFoundError:
            return True
        except OSError:
            return False
        try:
            fresh = time.time() - os.stat(grave).st_mtime < self.stale_s
        except OSError:
            fresh = False
        # someone re-created it in between, or (stale) its holder's heartbeat came back: put it back
        if (stale and fresh) or _read_text(grave) != before:
            with contextlib.suppress(OSError):
                os.rename(grave, self.path)
            return False
        with contextlib.suppress(OSError):
            os.remove(grave)
        self.broke_stale = True
        return True

    def acquire(self) -> "VideoLock":
        start = time.monotonic()
        announced = False
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            except FileExistsError:
                if self._break_if_stale():
                    continue
            except (PermissionError, FileNotFoundError) as exc:
                # Windows: the previous lock file is still being deleted; or the folder went away (--gc)
                if isinstance(exc, FileNotFoundError):
                    with contextlib.suppress(OSError):
                        self.path.parent.mkdir(parents=True, exist_ok=True)
                if time.monotonic() - start >= self.wait_s:
                    raise LockTimeout(self.path, time.monotonic() - start, self._holder()) from None
                time.sleep(0.05)
                continue
            else:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                    json.dump({"token": self.token, "pid": os.getpid(), "host": socket.gethostname(),
                               "started": process_state(os.getpid())[1], "pidns": _pid_namespace(),
                               "created": iso_now(), "argv": sys.argv[:3]}, fh, ensure_ascii=False)
                self.waited_s = time.monotonic() - start
                self._thread = threading.Thread(target=self._beat, name="va-lock-heartbeat", daemon=True)
                self._thread.start()
                return self
            waited = time.monotonic() - start
            if waited >= self.wait_s:
                raise LockTimeout(self.path, waited, self._holder())
            if not announced and self.on_wait is not None:
                self.on_wait(f"waiting for the lock {as_posix(self.path)} ({self._holder() or 'another process'})")
                announced = True
            time.sleep(min(self.poll_s, max(0.0, self.wait_s - waited)) or 0.01)

    def _mine(self) -> bool | None:
        """Whether the lock file still carries this lock's token; None when it cannot be read right now
        (Windows: an antivirus holds it for a moment)."""
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return False
        except OSError:
            return None
        except UnicodeDecodeError:
            return False
        try:
            doc = json.loads(text)
        except ValueError:
            return False
        return isinstance(doc, dict) and doc.get("token") == self.token

    def check(self) -> None:
        """Raise LockLost when this process no longer holds the lock: called right before a stage publishes
        its result (stage.json, the cache's subtitles, the webcam timeline)."""
        if self.lost or self._mine() is False:
            self.lost = True
            raise LockLost(self.path, self._holder())

    def _beat(self) -> None:
        while not self._stop.wait(self.heartbeat_s):
            if self._mine() is False:   # taken by another process meanwhile: its lock is not ours to renew
                self.lost = True
                return
            try:
                os.utime(self.path, None)
            except FileNotFoundError:
                self.lost = True
                return
            except OSError:
                pass

    def release(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
        for delay in (0, 0.05, 0.1, 0.2, 0.4, 0.8, 1.6):  # an antivirus may hold the new file briefly
            time.sleep(delay)
            text = _read_text(self.path)
            if text is None:
                return
            try:
                mine = json.loads(text).get("token") == self.token
            except ValueError:
                mine = False
            if not mine:
                return
            try:
                os.remove(self.path)
                return
            except FileNotFoundError:
                return
            except OSError:
                continue

    def __enter__(self) -> "VideoLock":
        return self.acquire()

    def __exit__(self, *exc) -> None:
        self.release()


# --- GC -------------------------------------------------------------------------------------------

def _last_used(entry: Path) -> float | None:
    try:
        return (entry / "last_used").stat().st_mtime
    except OSError:
        return None


def _gc_remove(entry: Path, attempts: int = 6) -> bool:
    """Rename the folder out of the way, in one step, then delete it: a prepare.py that starts on the video
    meanwhile finds no folder and makes a new one, never a half-deleted one. On Windows the rename fails
    while a file in the folder is open (a viewer, an analysis reading its batches): tried again for a moment,
    then the folder stays whole."""
    grave = entry.with_name(f"{entry.name}.gc-{uuid.uuid4().hex[:8]}")
    delay = 0.05
    for i in range(attempts):
        try:
            os.rename(entry, grave)
            break
        except FileNotFoundError:
            return False
        except OSError:
            if i == attempts - 1:
                return False
            time.sleep(delay)
            delay *= 2
    return rmtree_robust(grave)


def gc_cache(cache_dir: str | os.PathLike, days: float, *, now: float | None = None,
             stale_s: float = LOCK_STALE_S) -> dict:
    """Delete whole ``<video_key>`` folders whose ``last_used`` is older than ``days``. Only folders named
    like a video's key (``KEY_RE``) are considered: any other folder in ``cache/`` is listed in ``foreign``
    and kept. Each folder is deleted holding both its locks (``LOCK_FILES``), taken without waiting: a
    folder in use (a prepare, a webcam timeline, or a transcription, which holds only ``.transcript.lock``
    for hours) is skipped; a lock without a heartbeat for ``stale_s``, or of an ended process, is broken.
    Returns counts and the space freed."""
    now = time.time() if now is None else now
    cutoff = now - float(days) * 86400.0
    removed, skipped, failed, foreign = [], [], [], []
    kept = 0
    root = Path(cache_dir)
    entries = sorted((e for e in root.iterdir() if e.is_dir()), key=lambda p: nfc_casefold(p.name)) if root.is_dir() else []
    for entry in entries:
        if _GC_GRAVE_RE.fullmatch(entry.name) and not entry.is_symlink():   # an earlier --gc could not finish it
            if not rmtree_robust(entry):
                failed.append({"key": entry.name, "bytes": dir_size(entry), "last_used": None})
            continue
        if entry.is_symlink() or not KEY_RE.fullmatch(entry.name):   # not the skill's: never touched
            foreign.append(entry.name)
            continue
        last = _last_used(entry)
        if last is None:
            last = entry.stat().st_mtime
        if last >= cutoff:
            kept += 1
            continue
        held: list[VideoLock] = []
        try:
            try:
                for name in LOCK_FILES:
                    held.append(VideoLock(entry / name, wait_s=0, stale_s=stale_s).acquire())
            except LockTimeout:
                skipped.append({"key": entry.name, "reason": "in use (active lock)"})
                continue
            again = _last_used(entry)   # a prepare.py may have used the video before the locks were taken
            if again is not None and again >= cutoff:
                kept += 1
                continue
            item = {"key": entry.name, "bytes": dir_size(entry), "last_used": iso_now(last)}
            (removed if _gc_remove(entry) else failed).append(item)
        finally:
            for lock in reversed(held):
                lock.release()
    freed = sum(r["bytes"] for r in removed)
    return {"days": days, "removed": removed, "kept": kept, "skipped": skipped, "failed": failed,
            "foreign": foreign, "freed_bytes": freed, "freed_mb": round(freed / 1e6, 1)}


# --- stop signals ---------------------------------------------------------------------------------

_stop = {"asked": False, "worker": False, "busy": False}   # this process: told to stop; a pool worker; in a video


def _on_stop_signal(signum, frame) -> None:
    """The Ctrl+C path (KeyboardInterrupt), once: a second signal does not cut the way out short (the locks
    released, the child processes killed, the JSON written). A pool worker between two videos just exits."""
    if _stop["asked"]:
        return
    _stop["asked"] = True
    if _stop["worker"] and not _stop["busy"]:
        raise SystemExit(1)
    raise KeyboardInterrupt


def mark_stopping() -> None:
    """This process is on its way out after a Ctrl+C: a stop signal now does not cut that short."""
    _stop["asked"] = True


def handle_stop_signals(names: tuple[str, ...] = STOP_SIGNALS) -> list[str]:
    """Make the signals ``names`` stop this process the way Ctrl+C does (``_on_stop_signal``). Those this
    system lacks (SIGHUP on Windows, SIGBREAK elsewhere) are skipped; main thread only. Returns the ones set.
    On Windows a process ended from outside (TerminateProcess) runs no handler: its lock is then taken at
    once by the next prepare.py (``owner_gone``)."""
    done = []
    for name in names:
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, _on_stop_signal)
        except (ValueError, OSError, RuntimeError):   # not the main thread, or a signal that cannot be caught
            continue
        done.append(name)
    return done


# --- worker ---------------------------------------------------------------------------------------

def child_init() -> None:
    """ProcessPool initializer: whatever a worker process writes to stdout (Python or a child
    program) goes to stderr, because stdout carries only prepare.py's JSON line. SIGTERM, SIGHUP,
    SIGBREAK and Ctrl+C stop the worker the Ctrl+C way, once (prepare.py sends it a SIGTERM when it is
    interrupted itself)."""
    with contextlib.suppress(Exception):
        sys.stdout.flush()
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    _stop["worker"] = True
    handle_stop_signals(STOP_SIGNALS + ("SIGINT",))


def pool_job(job: dict) -> dict:
    """``prepare_video`` in a ProcessPool worker. A worker already told to stop takes no new video (one may
    be queued for it already)."""
    if _stop["asked"]:
        raise KeyboardInterrupt
    _stop["busy"] = True
    try:
        return prepare_video(job)
    finally:
        _stop["busy"] = False


class _Log:
    """Progress for one video: log file (always) and stderr (unless quiet)."""

    def __init__(self, job: dict):
        self.path = job.get("log_path")
        self.quiet = bool(job.get("quiet"))
        self.prefix = job.get("slug") or job.get("vid") or "video"
        self.progress_path = job.get("progress_path")
        self.vid = job.get("vid")
        self._last_progress = 0.0
        self._last_echo = 0.0

    def __call__(self, msg: str, echo: bool = True) -> None:
        line = f"[{time.strftime('%H:%M:%S')}] {self.prefix}: {msg}"
        if self.path:
            with contextlib.suppress(OSError):
                with open(self.path, "a", encoding="utf-8", newline="\n") as fh:
                    fh.write(line + "\n")
        if echo and not self.quiet:
            print(line, file=sys.stderr, flush=True)

    def state(self, stage: str, state: str, info: Any = None) -> None:
        if not self.progress_path:
            return
        doc = {"vid": self.vid, "stage": stage, "state": state, "updated": iso_now(), "info": plain(info)}
        with contextlib.suppress(OSError, ValueError, TypeError):
            write_json(self.progress_path, doc)

    def progress(self, stage: str) -> Callable[[Any], None]:
        def cb(info: Any = None) -> None:
            now = time.monotonic()
            if now - self._last_progress >= 1.0:
                self._last_progress = now
                self.state(stage, "processing", info)
            if now - self._last_echo >= 15.0:
                self._last_echo = now
                self(f"{stage} {_progress_text(info)}".rstrip())
        return cb


def _progress_text(info: Any) -> str:
    if isinstance(info, Mapping):
        for key in ("pct", "percent", "progress"):
            v = info.get(key)
            if isinstance(v, (int, float)):
                return f"{v:.0f}%" if v > 1 else f"{100 * v:.0f}%"
        t = info.get("done_s", info.get("t"))
        d = info.get("total_s") or info.get("duration") or info.get("duration_s")
        if isinstance(t, (int, float)) and isinstance(d, (int, float)) and d > 0:
            extra = f", {info['frames']} frames" if isinstance(info.get("frames"), int) else ""
            return f"{min(100.0, 100 * t / d):.0f}%{extra}"
    return ""


def _batches_list(index: Any) -> list[dict]:
    if isinstance(index, Mapping):
        lst = index.get("batches")
    else:
        lst = index
    if not isinstance(lst, list) or not all(isinstance(b, Mapping) for b in lst):
        raise ValueError("run_batches_stage did not return the list of batches")
    return lst


def _batch_result(index: Any, summary: Any, warnings: list[str]) -> dict:
    lst = _batches_list(index)
    if not lst:
        raise ValueError("no batch generated")
    images, frames = [], []
    for b in lst:
        nf = b.get("n_frames")
        ni = b.get("n_images")
        if ni is None:
            ni = nf
            if "without n_images" not in " ".join(warnings):
                warnings.append("batches without n_images: using n_frames (revisits count as an image)")
        if not isinstance(ni, int) or isinstance(ni, bool) or ni < 1:
            raise ValueError(f"batch {b.get('n') or b.get('id')}: invalid n_images ({ni!r})")
        images.append(ni)
        frames.append(nf if isinstance(nf, int) and not isinstance(nf, bool) else ni)
    n_frames = sum(frames)
    if isinstance(summary, Mapping) and isinstance(summary.get("n_frames"), int) and not any(
            isinstance(b.get("n_frames"), int) for b in lst):
        n_frames = summary["n_frames"]
    return {"n_batches": len(lst), "batch_images": images, "batch_frames": frames, "n_frames": n_frames}


def _summary_for_disk(summary: Any, index: Any, meta: dict, sdir: Path, result: dict) -> dict:
    """Fallback summary.json when the render stage did not write one (keeps known fields)."""
    doc = dict(summary) if isinstance(summary, Mapping) else {}
    for key in ("title", "video_path", "vtt_path", "video_key"):
        doc.setdefault(key, meta.get(key))
    doc.setdefault("n_frames", result["n_frames"])
    doc.setdefault("n_batches", result["n_batches"])
    paths = dict(doc.get("paths") or {})
    paths.setdefault("frames_dir", meta.get("frames_dir"))
    paths.setdefault("batches_dir", as_posix(sdir))
    paths.setdefault("frames_json", meta.get("frames_json"))
    paths.setdefault("cues_json", meta.get("cues_json"))
    paths.setdefault("timeline_json", as_posix(sdir / "timeline.json"))
    paths.setdefault("transcript_md", as_posix(sdir / "transcript.md"))
    paths.setdefault("batches_json", as_posix(sdir / "batches.json"))
    doc["paths"] = paths
    doc.setdefault("warnings", [])
    return doc


def _write_source(vdir: Path, video_path: str, vkey: str, title: str) -> None:
    try:
        st = os.stat(video_path)
    except OSError:
        return
    doc = {"path": as_posix(os.path.abspath(video_path)), "title": title, "video_key": vkey,
           "size": st.st_size, "mtime_ns": st.st_mtime_ns}
    target = vdir / "source.json"
    try:
        if read_json(target) == doc:
            return
    except (OSError, ValueError):
        pass
    write_json(target, doc)


def prepare_video(job: dict) -> dict:
    """Build or reuse the cues, frames and batches stages of one video (plain data in and out).

    ``job`` keys: vid, slug, title, video_path, vtt_path, video_key, video_dir, keys{cues,frames,
    batches}, params{cues,frames,batches}, info (VideoInfo or None: probed on demand),
    info_from_cache (info is the cached probe.json dict: re-probed if a stage must be built), force
    (list of stages), meta (title/video_path/vtt_path for render), ffmpeg (version text),
    expected_fp (resume: refuse to rebuild from a changed source), log_path, progress_path,
    quiet, lock (optional VideoLock kwargs); warm / cost are scheduling hints of prepare.py.

    Returns ``{"vid", "ok", "error", "cache_hit", "timing_s", "warnings", "summary", "batches",
    "dirs", "info", "language"}``; ``error`` = ``{"code", "detail"}`` when ``ok`` is false.
    """
    log = _Log(job)
    out: dict[str, Any] = {"vid": job.get("vid"), "ok": False, "error": None,
                           "cache_hit": {s: False for s in STAGES}, "timing_s": {}, "warnings": [],
                           "summary": None, "batches": None, "dirs": {}, "info": None, "language": None}
    stage_now = "start"
    with contextlib.redirect_stdout(sys.stderr):  # stdout carries only prepare.py's JSON line
        try:
            vdir = Path(job["video_dir"])
            vdir.mkdir(parents=True, exist_ok=True)
            keys, params = job["keys"], job["params"]
            dirs = {s: stage_dir(vdir, s, keys[s]) for s in STAGES}
            out["dirs"] = {s: as_posix(d) for s, d in dirs.items()}
            lock_kw = dict(job.get("lock") or {})
            with VideoLock(vdir / ".lock", on_wait=lambda m: log(m), **lock_kw) as lock:
                touch_last_used(vdir)
                force = set(job.get("force") or ())
                info = job.get("info")
                # a cached probe.json (plain dict) is enough to report on a fully cached video; a stage
                # that has to be built after all gets a fresh VideoInfo from ffprobe
                fresh = not job.get("info_from_cache")
                video_path, vtt_path = job["video_path"], job["vtt_path"]

                def need_info() -> Any:
                    nonlocal info, fresh
                    if not os.path.isfile(video_path):
                        raise FileNotFoundError(f"video missing: {video_path} (the cache must be rebuilt)")
                    expected = job.get("expected_fp")
                    if expected and video_fingerprint(video_path) != expected:
                        raise RuntimeError(f"the video changed since the run (size or date): {video_path}")
                    if info is None or not fresh:
                        log("ffprobe")
                        info = stage_fn("probe_video")(Path(video_path))
                        fresh = True
                    return info

                rebuild = {s for s in STAGES if s in force or not stage_valid(dirs[s], s, keys[s])}
                if rebuild & {"cues", "frames"}:
                    rebuild.add("batches")
                cues_doc = frames_doc = None

                if "cues" in rebuild:
                    stage_now = "subtitles"
                    if not os.path.isfile(vtt_path):
                        raise FileNotFoundError(f"subtitles missing: {vtt_path}")
                    # --resume: keys stored by the run; other bytes would be cached under them (as for the video)
                    if job.get("verify_vtt") and cues_key(vtt_path, params["cues"]) != keys["cues"]:
                        raise RuntimeError(f"the subtitles changed since the run: {vtt_path}")
                    sdir = fresh_dir(dirs["cues"])
                    duration = info_get(need_info(), "duration_s", "duration")
                    log.state("cues", "processing")
                    t0 = time.perf_counter()
                    cues_doc = stage_fn("run_cues_stage")(Path(vtt_path), params["cues"], sdir, duration)
                    if not (sdir / "cues.json").is_file():
                        write_json(sdir / "cues.json", cues_doc)
                    out["timing_s"]["cues"] = round(time.perf_counter() - t0, 3)
                    lock.check()   # LockLost: the lock was taken meanwhile, nothing is published
                    write_stage_json(sdir, "cues", keys["cues"], video_key=job["video_key"], params=params["cues"],
                                     inputs={"vtt": as_posix(vtt_path)}, timing_s=out["timing_s"]["cues"],
                                     result={"n_cues": len(cues_doc.get("cues") or []) if isinstance(cues_doc, Mapping) else None})
                    log(f"subtitles ready ({out['timing_s']['cues']:.1f} s)")
                else:
                    out["cache_hit"]["cues"] = True

                if "frames" in rebuild:
                    stage_now = "frames"
                    sdir = fresh_dir(dirs["frames"])
                    vinfo = need_info()
                    log.state("frames", "processing")
                    log("extracting frames")
                    t0 = time.perf_counter()
                    frames_doc = stage_fn("run_frames_stage")(Path(video_path), vinfo, params["frames"], sdir,
                                                              log.progress("frames"))
                    if not (sdir / "frames.json").is_file():
                        write_json(sdir / "frames.json", frames_doc)
                    out["timing_s"]["frames"] = round(time.perf_counter() - t0, 3)
                    n = len(frames_doc.get("frames") or []) if isinstance(frames_doc, Mapping) else None
                    lock.check()
                    write_stage_json(sdir, "frames", keys["frames"], video_key=job["video_key"], params=params["frames"],
                                     inputs={"video": as_posix(video_path)}, ffmpeg=job.get("ffmpeg"),
                                     timing_s=out["timing_s"]["frames"],
                                     result={"n_frames": n, "n_unique": frames_doc.get("n_unique") if isinstance(frames_doc, Mapping) else None})
                    if not stage_valid(sdir, "frames", keys["frames"]):
                        raise RuntimeError("the frames stage finished without a valid frames.json or without the listed JPEGs")
                    log(f"{n} frames ({out['timing_s']['frames']:.1f} s)")
                else:
                    out["cache_hit"]["frames"] = True

                if "batches" in rebuild:
                    stage_now = "batches"
                    sdir = fresh_dir(dirs["batches"])
                    if cues_doc is None:
                        cues_doc = read_json(dirs["cues"] / "cues.json")
                    if frames_doc is None:
                        frames_doc = read_json(dirs["frames"] / "frames.json")
                    vtt_info = cues_doc.get("vtt") if isinstance(cues_doc, Mapping) else None
                    language = (vtt_info or {}).get("language") if isinstance(vtt_info, Mapping) else None
                    meta = {**(job.get("meta") or {}), "video_key": job["video_key"],
                            "frames_dir": as_posix(dirs["frames"]), "frames_json": as_posix(dirs["frames"] / "frames.json"),
                            "cues_json": as_posix(dirs["cues"] / "cues.json")}
                    if language:
                        meta["language"] = language  # the language detected in the subtitles, recorded by the render
                    log.state("batches", "processing")
                    t0 = time.perf_counter()
                    res = stage_fn("run_batches_stage")(frames_doc, cues_doc, params["batches"], sdir, meta)
                    if not isinstance(res, Mapping):
                        raise ValueError("run_batches_stage did not return a dictionary")
                    result = _batch_result(res.get("batches"), res.get("summary"), out["warnings"])
                    if not (sdir / "batches.json").is_file():
                        index = res.get("batches")
                        write_json(sdir / "batches.json", index if isinstance(index, Mapping) else
                                   {"n_batches": result["n_batches"], "params": params["batches"], "batches": index})
                    if not (sdir / "summary.json").is_file():
                        write_json(sdir / "summary.json", _summary_for_disk(res.get("summary"), res.get("batches"), meta, sdir, result))
                    out["timing_s"]["batches"] = round(time.perf_counter() - t0, 3)
                    lock.check()
                    write_stage_json(sdir, "batches", keys["batches"], video_key=job["video_key"], params=params["batches"],
                                     inputs={"cues": keys["cues"], "frames": keys["frames"]},
                                     timing_s=out["timing_s"]["batches"], result=result, language=language)
                    if not stage_valid(sdir, "batches", keys["batches"]):
                        raise RuntimeError("the batches stage finished without summary.json, batches.json or batch_NNN.md")
                    log(f"{result['n_batches']} batches ({out['timing_s']['batches']:.1f} s)")
                else:
                    out["cache_hit"]["batches"] = True

                stage_now = "summary"
                sdoc = read_stage(dirs["batches"]) or {}
                out["batches"] = sdoc.get("result")
                out["language"] = sdoc.get("language")
                summary = read_json(dirs["batches"] / "summary.json")
                out["summary"] = summary if isinstance(summary, dict) else {}
                if info is not None:
                    out["info"] = plain(info)
                    with contextlib.suppress(OSError, ValueError, TypeError):
                        write_json(vdir / "probe.json", out["info"])
                _write_source(vdir, video_path, job["video_key"], job.get("title") or Path(video_path).stem)
                out["ok"] = True
                log.state("batches", "ready")
        except KeyboardInterrupt:
            raise
        except LockTimeout as exc:
            out["error"] = {"code": "video_failed",
                            "detail": f"{exc}: another prepare.py is using this video; wait for it to finish or check whether it is stuck"}
        except LockLost as exc:
            out["error"] = {"code": "video_failed", "detail": f"{stage_now}: {exc}"}
        except StageUnavailable as exc:
            out["error"] = {"code": "incomplete_install", "detail": str(exc)}
        except Exception as exc:  # one video failing must not stop the others
            import traceback  # lazy: only on failures (keeps the warm path light)
            out["error"] = {"code": "video_failed", "detail": f"{stage_now}: {type(exc).__name__}: {exc}"}
            log("ERROR " + "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)).rstrip(), echo=False)
        if out["error"]:
            log(f"failed: {out['error']['detail']}")
            log.state(stage_now, "failed", out["error"])
    return out
