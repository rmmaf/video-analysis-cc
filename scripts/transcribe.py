#!/usr/bin/env python
"""Local transcription for the video-analysis skill. It runs INSIDE the WhisperX environment
(%USERPROFILE%\\whisperx-env, or ~/whisperx-env on macOS; created by setup.md, step 6), never with the
skill's own Python.

prepare.py runs it, one video at a time, for a video without subtitles (scripts/va/transcript.py):

    <env python> -B transcribe.py VIDEO --work DIR --asr-out DIR/asr.json --model M --language auto|xx
        [--diar-out DIR/diar-<d8>.json --diar-key d8 --speakers S [--min-speakers N] [--max-speakers N]]
        [--device auto|cpu|cuda|mlx] [--torch-device auto|cpu] [--after-crash PART:DEVICE:CRASH ...]
        [--batch-size N] [--threads N] [--progress FILE --vid vN] [--watch-stdin]

and the setup proves the environment with it, downloading the models on the way:

    <env python> -B transcribe.py --check --model M [--align pt ...] [--diarize]

Steps: the audio (ffmpeg, 16 kHz mono, in memory) -> the language (auto: faster-whisper's detect_language
over speech windows of the first 15 minutes, not just the first 30 s, which in a call are often silence) ->
the ASR in blocks of about 10 minutes cut at the quietest point, each one a checkpoint in DIR/partial (an
interrupted run resumes from it) -> the word alignment (wav2vec2; without a model for the language, the
segments keep their own times) -> asr.json. With --diar-out: pyannote's speaker turns, with the token that
`hf auth login` saved -> diar-<d8>.json. Without access (no token, the model's conditions not accepted) or
when pyannote fails, it writes "diarized": false and the reason, and exits 0: the subtitles come out without
speakers. An asr.json already complete (same model and language) is kept: only the diarization runs.

Where it runs (--device, else auto, or cpu when the variable VA_TRANSCRIBE_DEVICE says cpu): on a Mac with
Apple silicon and the mlx-whisper of the setup, Whisper runs on the GPU with MLX (MlxAsr: whisperx's VAD chunks,
each decoded on its own, as the faster-whisper pipeline does), and the alignment and the speakers run on the
GPU too, with PyTorch's MPS: the alignment only when its model answers there as on the CPU (mps_agrees), the
speakers unless that alignment found MPS failing or answering unlike the CPU (asr.json's mps_refused), and both
go back to the CPU when MPS fails. On an NVIDIA GPU from Volta on, everything on CUDA; elsewhere, the CPU. When
MLX does not load or does not run, the transcription runs on the CPU and asr.json says why (its "warnings");
after a setup whose proof found MLX failing on this Mac, it runs there from the start (mlx_refused). --device
cpu keeps everything on the CPU; --torch-device cpu, the alignment and the speakers. While a part runs on a GPU,
DIR/partial/gpu.json names it (GpuMark): a crash in the GPU's own code kills the process past every except, and
prepare.py runs the video again with that part on the CPU (--after-crash: asr.json's "warnings" keep why, and an
alignment or speakers that crashed on MPS set its mps_refused). faulthandler writes the stacks of a crash in the
log.

Exit codes: 0 ok · 2 arguments · 3 the environment does not load, or its Python is older than 3.10 (then
the only output is the [MISSING] line of the verifier) · 4 a model download failed (--check) ·
5 out of memory even with the smallest batch · 1 other · 130 the standard input closed (prepare.py stopped).
"""
import argparse
import faulthandler
import gc
import json
import os
import re
import sys
import threading
import time
import warnings

sys.dont_write_bytecode = True      # for a run by hand without -B: no __pycache__ in the skill folder
if os.path.dirname(os.path.abspath(__file__)) not in sys.path:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import va  # noqa: E402  (the package's __init__ alone, plain data: its modules are for the skill's own Python)

if va.old_python():     # an environment someone made with an older Python: the line, and "does not load"
    print(va.old_python(), file=sys.stderr)
    sys.exit(3)

SR = 16000                    # whisperx.audio.SAMPLE_RATE
SCHEMA_ASR = "va.asr/1"
SCHEMA_DIAR = "va.diar/1"
MIN_GPU_CAPABILITY = (7, 0)   # TRANSCRIBE_DEFAULTS["gpu_min_compute_cap"]: older GPUs transcribe on the CPU
CHUNK_VERSION = 1             # the header of partial/chunk_NNN.json
DEVICES = ("auto", "cpu", "cuda", "mlx")
DEVICE_ENV = "VA_TRANSCRIBE_DEVICE"   # the --device of every run, when the command line gives none
DEFAULTS = {"chunk_s": 600.0, "chunk_search_s": 30.0, "detect_window_s": 900.0, "detect_segments": 6,
            "batch_cuda": 16, "batch_cpu": 8, "diarize_model": "pyannote/speaker-diarization-community-1",
            # faster-whisper's detect_language: a window whose most likely language passes this decides
            "detect_threshold": 0.5,
            # MLX (Apple silicon): whisperx's VAD and its merge into chunks of up to 30 s (load_model's defaults),
            # Whisper's temperature fallback sampling the best of 5, and MLX's buffer cache cleared every 20
            # chunks (chunks of every length leave buffers of every shape: memory that grows over a long video)
            "vad_onset": 0.500, "vad_offset": 0.363, "vad_chunk_s": 30, "mlx_best_of": 5, "mlx_clear_every": 20,
            # the alignment on the Apple GPU (MPS): kept there when the most likely character of 98% of the frames
            # is the CPU's, over one piece of this video's speech (the first segment of 2 s or more, up to 30 s)
            "mps_agreement": 0.98, "mps_piece_s": [2.0, 30.0]}


def _pipe_peek():
    """Windows: a function telling whether the stdin pipe's other end is gone (True), still open (False), or
    whether stdin is no pipe at all (None: nothing to watch). PeekNamedPipe never blocks and reads nothing."""
    import ctypes
    import msvcrt
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    peek = k32.PeekNamedPipe
    peek.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, wintypes.LPDWORD, wintypes.LPDWORD,
                     wintypes.LPDWORD]
    peek.restype = wintypes.BOOL
    handle = wintypes.HANDLE(msvcrt.get_osfhandle(0))

    def closed():
        avail = wintypes.DWORD(0)
        if peek(handle, None, 0, None, ctypes.byref(avail), None):
            return False
        # ERROR_BROKEN_PIPE, ERROR_NO_DATA, ERROR_PIPE_NOT_CONNECTED: the writer is gone
        return True if ctypes.get_last_error() in (109, 232, 233) else None
    return closed


def watch_stdin(interval_s: float = 1.0):
    """--watch-stdin: exit (130) when the standard input reaches its end. prepare.py keeps a pipe open on it
    while it waits; if prepare.py dies hard it does not take this process along, but the pipe closes, and the
    transcription stops instead of running on for nobody.

    On Windows the pipe is polled with PeekNamedPipe, never read: a thread blocked in os.read(0) holds the C
    runtime's lock on fd 0, and the first import that touches fd 0 (numpy's) then waits forever. Elsewhere a
    thread reads fd 0 with os.read (not sys.stdin, whose reader would hold its own lock and make the
    interpreter's shutdown fail) until the end of the pipe."""
    def stop():
        print("the standard input closed (prepare.py stopped): exiting", file=sys.stderr, flush=True)
        os._exit(130)

    if os.name == "nt":
        try:
            closed = _pipe_peek()
        except (OSError, ValueError, AttributeError):
            return                                   # no usable stdin handle: nothing to watch

        def wait():
            while True:
                state = closed()
                if state is None:
                    return                           # stdin is not a pipe (a console, NUL): nothing to watch
                if state:
                    stop()
                time.sleep(interval_s)
    else:
        def wait():
            try:
                while os.read(0, 4096):
                    pass
            except OSError:
                pass
            stop()

    threading.Thread(target=wait, name="watch-stdin", daemon=True).start()


if __name__ == "__main__" and "--watch-stdin" in sys.argv[1:] and sys.stdin is not None:
    watch_stdin()


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def iso_now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def write_json(path, obj):
    """Atomic: a reader sees the old file or the new one, never half of one."""
    tmp = f"{path}.tmp-{os.getpid()}"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1, allow_nan=False)
        fh.write("\n")
    for delay in (0.0, 0.05, 0.1, 0.2, 0.4, 0.8, 1.6):   # an antivirus or the indexer may hold the target
        time.sleep(delay)
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            continue
    os.replace(tmp, path)


def read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


class Progress:
    """The video's progress file, the one prepare.py's status.json reads (stage "transcript")."""

    def __init__(self, path, vid, total_s):
        self.path, self.vid, self.total_s = path, vid, round(float(total_s), 1)
        self.last = 0.0

    def __call__(self, phase, done_s, force=False):
        now = time.monotonic()
        if not self.path or (not force and now - self.last < 2.0):
            return
        self.last = now
        info = {"phase": phase, "done_s": round(max(0.0, min(float(done_s), self.total_s)), 1), "total_s": self.total_s}
        try:
            write_json(self.path, {"vid": self.vid, "stage": "transcript", "state": "processing", "updated": iso_now(),
                                   "info": info})
        except (OSError, ValueError):
            pass


# --- pure helpers (numpy only: tested without whisperx) -------------------------------------------------

def plan_chunks(audio, sr=SR, chunk_s=DEFAULTS["chunk_s"], search_s=DEFAULTS["chunk_search_s"], win_s=0.5):
    """[(start, end)] sample ranges of about ``chunk_s`` seconds, each cut at the quietest ``win_s`` window
    within ``search_s`` of the target boundary, so a cut rarely falls in the middle of a word. A recording up
    to 1.5 blocks long is one block. Deterministic: a resumed run gets the same blocks."""
    import numpy as np
    n = int(len(audio))
    if n <= int(chunk_s * 1.5 * sr):
        return [(0, n)]
    win = max(1, int(win_s * sr))
    bounds = [0]
    target = chunk_s
    while n - int(target * sr) > int(chunk_s * 0.5 * sr):
        lo = max(int((target - search_s) * sr), bounds[-1] + sr)
        hi = min(int((target + search_s) * sr), n - sr)
        cut = int(target * sr)
        if hi - lo >= 2 * win:
            seg = np.asarray(audio[lo:hi], dtype=np.float32)
            k = len(seg) // win
            energy = (seg[:k * win].reshape(k, win) ** 2).mean(axis=1)
            cut = lo + int(np.argmin(energy)) * win + win // 2
        bounds.append(cut)
        target = cut / sr + chunk_s
    bounds.append(n)
    return list(zip(bounds[:-1], bounds[1:]))


# the words of a refused access in an error's text: an HTTP 401/403 ("401 Client Error: Unauthorized"), not those
# digits inside a number, a size or an id ("Tried to allocate 403.00 MiB"); "gated" as a word, not inside
# "propagated"; an authentication, but not a proxy's (407 Proxy Authentication Required is the network's: a cause
# to fix, not conditions to accept). va/environment.py's _ACCESS_PROBE reads the codes the same way.
_ACCESS_DENIED = re.compile(r"(?<![\w.])40[13](?![\w.])|\bgated\b|(?<!proxy )authenticat|accept the user conditions"
                            r"|access to model|'nonetype' object has no attribute")


def _status_code(exc):
    """The HTTP status of an exception that carries its response (requests' and huggingface_hub's), or None."""
    try:
        return getattr(getattr(exc, "response", None), "status_code", None)
    except Exception:
        return None


def classify_failure(exc, token_present):
    """Why the diarization did not run: no_token, no_access (gated model whose conditions this account has
    not accepted, a token without permission, pyannote returning no pipeline) or error: <detail>, any other
    failure (the network, a proxy, out of memory), which a call that gives the speaker count again retries."""
    if not token_present:
        return "no_token"
    chain, seen = [], set()
    e = exc
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        chain.append(e)
        e = e.__cause__ or e.__context__
    names = " ".join(type(x).__name__ for x in chain)
    text = " ".join(str(x) for x in chain).lower()
    if any(n in names for n in ("GatedRepoError", "RepositoryNotFoundError", "LocalTokenNotFoundError")):
        return "no_access"
    if any(_status_code(x) in (401, 403) for x in chain) or _ACCESS_DENIED.search(text):
        return "no_access"
    return f"error: {type(exc).__name__}: {' '.join(str(exc).split())[:300]}"


def default_threads():
    """CPU threads for CTranslate2 and torch: the physical cores (half the logical ones where SMT is the
    rule; every core on Apple silicon, which has none)."""
    n = os.cpu_count() or 2
    return max(1, min(16, n if sys.platform == "darwin" else n // 2))


_OOM = ("out of memory", "insufficient memory", "outofmemory", "[metal::malloc]", "] unable to allocate")


def is_oom(exc):
    """Out of memory: CUDA's and PyTorch's ("out of memory", OutOfMemoryError, MPS's "MPS backend out of
    memory") and Metal's under MLX ("Insufficient Memory", kIOGPUCommandBufferCallbackErrorOutOfMemory, a
    buffer larger than [metal::malloc] allows, "[malloc] Unable to allocate": a buffer Metal did not create). Not
    numpy's MemoryError ("Unable to allocate 2.15 GiB for an array"): the RAM, which a smaller batch does not fix."""
    text = str(exc).lower()
    return any(k in text for k in _OOM) or type(exc).__name__ == "OutOfMemoryError"


def clean_number(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return round(v, 3) if v == v and v not in (float("inf"), float("-inf")) else None


def clean_segments(segments, offset_s=0.0):
    """JSON-safe segments: start/end/text and the words' word/start/end/score (numpy floats, NaN -> absent)."""
    out = []
    for s in segments or []:
        seg = {"text": str(s.get("text") or "").strip()}
        for k in ("start", "end"):
            v = clean_number(s.get(k))
            if v is not None:
                seg[k] = round(v + offset_s, 3)
        words = []
        for w in s.get("words") or []:
            item = {"word": str(w.get("word") or "").strip()}
            for k in ("start", "end"):
                v = clean_number(w.get(k))
                if v is not None:
                    item[k] = round(v + offset_s, 3)
            sc = clean_number(w.get("score"))
            if sc is not None:
                item["score"] = sc
            if item["word"]:
                words.append(item)
        if words:
            seg["words"] = words
        if seg["text"] or words:
            out.append(seg)
    return out


# --- the environment --------------------------------------------------------------------------------------

def load_libs():
    """torch first (on Windows it loads the CUDA DLLs that CTranslate2 also needs), then whisperx. Exit 3
    when they do not load."""
    try:
        import torch  # noqa: F401
        import whisperx  # noqa: F401
    except Exception as exc:   # ImportError, a DLL that does not load (OSError), a broken install
        log(f"ERROR: the WhisperX environment does not load: {type(exc).__name__}: {exc}")
        sys.exit(3)
    import torch
    import whisperx
    return torch, whisperx


def default_device():
    """The --device of a command line that gives none: cpu when VA_TRANSCRIBE_DEVICE says so (the whole
    transcription on the CPU, on any machine), else auto. The variable knows cpu alone, as the setup's status
    does (va/environment.py, forced_device); the other devices are for a command line written by hand."""
    return "cpu" if os.environ.get(DEVICE_ENV, "").strip().lower() == "cpu" else "auto"


def cuda_usable(torch):
    """CUDA only on a GPU from Volta on (TRANSCRIBE_DEFAULTS["gpu_min_compute_cap"]): torch still sees a Pascal
    or Maxwell card, but CTranslate2's float16 needs 7.0 and the cu128 build has no kernels for it."""
    try:
        return bool(torch.cuda.is_available()) and tuple(torch.cuda.get_device_capability(0)) >= MIN_GPU_CAPABILITY
    except Exception:
        return False


def mps_usable(torch):
    """PyTorch sees the GPU of Apple silicon (MPS)."""
    try:
        return bool(torch.backends.mps.is_available())
    except Exception:
        return False


def mlx_refused_path():
    """The file where the setup's proof records that MLX failed on this Mac: in the environment's folder (this
    script always runs with the environment's Python), where va/environment.py's status reads it too."""
    return os.path.join(sys.prefix, va.TRANSCRIBE_DEFAULTS["mlx_refused_file"])


def mlx_refused():
    """Why the setup's proof found that Whisper does not run with MLX here, while mlx-whisper and mlx keep the
    versions it tried; else None."""
    saved = read_json(mlx_refused_path())
    if not isinstance(saved, dict) or not saved.get("error"):
        return None
    same = saved.get("mlx_whisper") == version_of("mlx-whisper") and saved.get("mlx") == version_of("mlx")
    return str(saved["error"]) if same else None


def remember_mlx_refused(error):
    """The proof found that MLX fails here: the status and the runs use the CPU until a proof finds it working."""
    try:
        write_json(mlx_refused_path(), {"error": error, "mlx_whisper": version_of("mlx-whisper"),
                                        "mlx": version_of("mlx"), "created": iso_now()})
    except (OSError, ValueError) as exc:
        log(f"could not write {mlx_refused_path()}: {short(exc)}")


def forget_mlx_refused():
    try:
        os.remove(mlx_refused_path())
    except FileNotFoundError:
        pass
    except OSError as exc:
        log(f"could not delete {mlx_refused_path()}: {short(exc)}")


def mlx_ready(model=None, again=False):
    """Whisper can run on the GPU with MLX here: a Mac (MLX has no build for Intel Macs) whose environment has the
    mlx-whisper and mlx of the setup, and a model converted for it (va.WHISPER_MLX_MODELS), unless the setup's proof
    found MLX failing on this Mac (mlx_refused; ``again``: the proof itself, which tries it again). MlxAsr.load
    and its proof say whether the Metal GPU answers."""
    if sys.platform != "darwin" or (model is not None and model not in va.WHISPER_MLX_MODELS):
        return False
    if (version_of("mlx-whisper"), version_of("mlx")) != (va.TRANSCRIBE_DEFAULTS["mlx_whisper_version"],
                                                          va.TRANSCRIBE_DEFAULTS["mlx_version"]):
        return False
    return again or mlx_refused() is None


def pick_device(torch, wanted, model=None, again=False):
    """Where Whisper runs: ``mlx`` (the GPU of Apple silicon), ``cuda`` or ``cpu``. auto: MLX when mlx_ready
    (for ``model``, when given; ``again``: also after a proof that found MLX failing), else CUDA when
    cuda_usable, else the CPU."""
    if wanted in ("cpu", "cuda", "mlx"):
        return wanted
    if mlx_ready(model, again):
        return "mlx"
    return "cuda" if cuda_usable(torch) else "cpu"


def pick_torch_device(torch, args):
    """Where the alignment and the speakers run (PyTorch): the CPU with --torch-device cpu; ``cpu`` and ``cuda`` as
    --device asks; else CUDA when cuda_usable, the GPU of Apple silicon (``mps``) when PyTorch sees it, else the
    CPU."""
    wanted = "cpu" if getattr(args, "torch_device", "auto") == "cpu" else args.device
    if wanted in ("cpu", "cuda"):
        return wanted
    if cuda_usable(torch):
        return "cuda"
    return "mps" if mps_usable(torch) else "cpu"


class GpuMark:
    """partial/gpu.json while a part of the run is on a GPU: ``whisper`` (the ASR, on mlx or cuda) or ``torch`` (the
    alignment or the speakers, on mps or cuda). A crash in the GPU's own code (Metal's, a driver's) kills the
    process past every except and finally: the file left behind tells transcript.make which part to run again on
    the CPU (--after-crash). make deletes it before each run; a part that goes back to the CPU clears it first, and
    so does any other end of the run (main's finally)."""

    def __init__(self, work):
        self.path = os.path.join(work, "partial", va.TRANSCRIBE_DEFAULTS["gpu_mark_file"]) if work else None

    def __call__(self, part=None, device=None):
        """``part`` runs on ``device`` from now on; no part, or the CPU: nothing on a GPU."""
        if not self.path:
            return
        try:
            if part and device not in (None, "cpu"):
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                write_json(self.path, {"part": part, "device": device})
            elif os.path.exists(self.path):
                os.remove(self.path)
        except (OSError, ValueError):
            pass


def after_crash(args):
    """--after-crash PART:DEVICE:CRASH, as transcript.make runs a video again after transcribe.py crashed with PART
    on a GPU: that part on the CPU from now on (whisper: every part, as --device cpu; torch: the alignment and the
    speakers, as --torch-device cpu). -> {part: (device, warning)}: the warning is make's own
    (va.CRASH_WARNING), for asr.json's "warnings"."""
    out = {}
    for spec in args.after_crash or []:
        part, _, rest = str(spec).partition(":")
        device, _, crash = rest.partition(":")
        if part not in va.GPU_PART_LABELS:
            continue
        where = va.GPU_LABELS.get(device, device or "a GPU")
        out[part] = (device, va.CRASH_WARNING.format(crash=crash or "a signal", what=va.GPU_PART_LABELS[part],
                                                     where=where))
        if part == "whisper":
            args.device = "cpu"
        else:
            args.torch_device = "cpu"
    return out


def empty_cache(torch, device):
    """Hand the memory PyTorch keeps for a GPU back to the system."""
    try:
        if device == "cuda":
            torch.cuda.empty_cache()
        elif device == "mps":
            torch.mps.empty_cache()
    except Exception:
        pass


def version_of(dist):
    try:
        from importlib.metadata import version
        return version(dist)
    except Exception:
        return None


def short(exc, n=300):
    """``Name: message`` of an exception, on one line."""
    return f"{type(exc).__name__}: {' '.join(str(exc).split())[:n]}"


class Asr:
    """The Whisper model and its settings, reloaded with a lighter compute type when memory runs out
    (faster-whisper, through whisperx's pipeline: CUDA or the CPU)."""

    engine = None    # asr.json's "engine": faster-whisper's is the default, written as none

    def __init__(self, whisperx, torch, model, device, language, batch_size, threads):
        self.whisperx, self.torch = whisperx, torch
        self.name, self.device, self.language = model, device, language
        self.compute_type = "float16" if device == "cuda" else "int8"
        self.batch_size = batch_size or (DEFAULTS["batch_cuda"] if device == "cuda" else DEFAULTS["batch_cpu"])
        self.threads = threads or default_threads()
        self.model = None

    def load(self):
        self.free()
        log(f"loading {self.name} on {self.device} ({self.compute_type}, {self.threads} threads)")
        self.model = self.whisperx.load_model(self.name, self.device, compute_type=self.compute_type,
                                              language=None if self.language in (None, "auto") else self.language,
                                              threads=self.threads)
        return self

    def free(self):
        if self.model is not None:
            self.model = None
            gc.collect()
            if self.device == "cuda":
                try:
                    self.torch.cuda.empty_cache()
                except Exception:
                    pass

    def transcribe(self, audio, language, callback):
        """One block, with the batch halved (and then int8_float16 on a GPU) when memory runs out; exit 5
        when nothing fits."""
        while True:
            try:
                return self.model.transcribe(audio, batch_size=self.batch_size, language=language,
                                             progress_callback=callback)
            except TypeError:
                # a whisperx without progress_callback: the progress then moves block by block
                return self.model.transcribe(audio, batch_size=self.batch_size, language=language)
            except Exception as exc:
                if not is_oom(exc):
                    raise
                if self.batch_size > 1:
                    self.batch_size = max(1, self.batch_size // 2)
                    log(f"out of memory: batch {self.batch_size}")
                    self.free()
                    self.load()
                    continue
                if self.device == "cuda" and self.compute_type == "float16":
                    self.compute_type = "int8_float16"
                    log("out of memory: int8_float16")
                    self.load()
                    continue
                log(f"ERROR: out of memory even with batch 1: {exc}")
                sys.exit(5)

    def detect(self, window):
        """(language, probability): faster-whisper's detect_language over up to 6 speech windows (Silero VAD)."""
        lang, prob, _ = self.model.model.detect_language(audio=window, vad_filter=True,
                                                         language_detection_segments=DEFAULTS["detect_segments"])
        return lang, prob

    def detect_first(self, window):
        """whisperx's own detection: the first 30 s, without a probability."""
        return self.model.detect_language(window), None


def mlx_device_name(mx):
    """The name of the GPU MLX runs on ("Apple M4 Pro"), or None."""
    for get in (getattr(mx, "device_info", None), getattr(getattr(mx, "metal", None), "device_info", None)):
        try:
            name = (get() or {}).get("device_name") if get else None
        except Exception:
            name = None
        if name:
            return str(name)
    return None


def metal_reason(mx):
    """MLX's own reason for a Metal device it does not open (" (...)"; "" when it gives none): none on this Mac
    (a virtual machine without its GPU), or its Metal library that does not load (a damaged mlx-metal)."""
    try:
        mx.device_info(mx.gpu)
    except Exception as exc:
        return f" ({' '.join(str(exc).split())[:200]})"
    return ""


def mlx_broken(asr, exc):
    """The MLX packages themselves fail, not the GPU: mlx or mlx_whisper that do not import (a dependency moved
    since, a damaged file), MLX's Metal library that does not load, or a file of theirs missing or unreadable
    (mlx_whisper reads its mel filters and tokenizers at the first decode). The setup installs them again."""
    return asr is not None and (not asr.imported or isinstance(exc, ImportError) or "metallib" in str(exc).lower()
                                or (isinstance(exc, OSError) and package_file(getattr(exc, "filename", None))))


def package_file(path) -> bool:
    """Whether ``path`` lies in the folder of mlx_whisper or mlx (one of their own files), not the video's or a
    model's."""
    try:
        where = os.path.realpath(os.fspath(path))
    except (TypeError, ValueError):
        return False
    for name in ("mlx_whisper", "mlx"):
        for folder in list(getattr(sys.modules.get(name), "__path__", None) or []):
            folder = os.path.realpath(folder)
            try:
                if os.path.commonpath([where, folder]) == folder:
                    return True
            except ValueError:            # another drive (Windows)
                continue
    return False


def clear_mlx_cache(mx):
    """Free the buffers MLX keeps for reuse (it never frees what is still in use: the model stays)."""
    for clear in (getattr(mx, "clear_cache", None), getattr(getattr(mx, "metal", None), "clear_cache", None)):
        if clear is not None:
            try:
                clear()
                return
            except Exception:
                continue


class ModelDownloadError(RuntimeError):
    """A model that did not download (the network, the Hub): no sign that the GPU fails."""


def mlx_model_path(repo, weights):
    """The folder of an MLX model in the Hugging Face cache: its config.json and its weights, downloaded when they
    are not all there, so that mlx-whisper loads it from disk without asking the Hub at every run.
    ModelDownloadError when the download fails."""
    from huggingface_hub import snapshot_download
    files = [*va.TRANSCRIBE_DEFAULTS["mlx_files"], weights]
    try:
        path = snapshot_download(repo, allow_patterns=files, local_files_only=True)
        if all(os.path.isfile(os.path.join(path, f)) for f in files):
            return path
    except Exception:
        pass
    try:
        path = snapshot_download(repo, allow_patterns=files)
    except Exception as exc:
        raise ModelDownloadError(f"{repo} did not download ({short(exc)})") from exc
    missing = [f for f in files if not os.path.isfile(os.path.join(path, f))]
    if missing:          # offline, the Hub's client returns what the cache has, without an error
        raise ModelDownloadError(f"{repo} did not download ({', '.join(missing)} missing)")
    return path


def load_vad(torch):
    """whisperx's VAD (pyannote's segmentation, the model whisperx ships: no download), on the CPU, with the
    thresholds of whisperx.load_model: the same chunks the faster-whisper pipeline transcribes."""
    from whisperx.vads import Pyannote
    return Pyannote(torch.device("cpu"), token=None, vad_onset=DEFAULTS["vad_onset"],
                    vad_offset=DEFAULTS["vad_offset"], chunk_size=DEFAULTS["vad_chunk_s"])


class NoMlxConversion(ValueError):
    """A Whisper model with no MLX conversion (--device mlx asked for it): the model's, not the GPU's."""


class MlxOutOfMemory(RuntimeError):
    """MLX out of memory again, its cache emptied: a chunk's ends the run (exit 5); the proof's is one more reason
    MLX does not run here (the setup records it, a run falls back to the CPU)."""


class MlxAsr:
    """Whisper on the GPU of Apple silicon, with MLX (mlx-whisper). As whisperx's faster-whisper pipeline does,
    its VAD cuts each block into chunks of up to 30 s of speech, and each chunk is decoded on its own: no text
    carried over from the chunk before (which can turn one bad chunk into a loop), no timestamps (the alignment
    times the words), greedy, with Whisper's temperature fallback (the best of 5 samples). mlx-whisper has no beam
    search, the pipeline's 5 beams. A chunk Whisper finds silent is dropped. Same interface as Asr."""

    engine = "mlx-whisper"

    def __init__(self, whisperx, torch, model, language, threads):
        if model not in va.WHISPER_MLX_MODELS:
            raise NoMlxConversion(f"{model} has no MLX conversion (the models that have one: "
                                  f"{', '.join(sorted(va.WHISPER_MLX_MODELS))})")
        self.whisperx, self.torch = whisperx, torch
        self.name, self.device, self.language = model, "mlx", language
        self.compute_type, self.batch_size = "float16", 1
        self.threads = threads or default_threads()
        self.repo, self.weights = va.WHISPER_MLX_MODELS[model]
        self.version = version_of("mlx-whisper")
        self.mx = self.mlx_whisper = self.model = self.vad = self.path = self.gpu = None
        self.decoded, self.imported = 0, False

    def load(self):
        self.free()
        import mlx.core as mx
        import mlx_whisper
        from mlx_whisper.transcribe import ModelHolder
        self.imported = True
        # opens the Metal device, before the model downloads: False on a Mac without one (a virtual machine, a
        # headless session) or when MLX's Metal library does not load. mx.metal.is_available() would only say that
        # this MLX was built with Metal
        if not mx.is_available(mx.gpu):
            raise RuntimeError(f"MLX does not see the Metal GPU{metal_reason(mx)}")
        self.mx, self.mlx_whisper = mx, mlx_whisper
        self.gpu = mlx_device_name(mx)
        self.path = mlx_model_path(self.repo, self.weights)
        log(f"loading {self.name} on {self.gpu or 'the Apple GPU'} with MLX (mlx-whisper {self.version}, "
            f"{self.compute_type})")
        self.model = ModelHolder.get_model(self.path, mx.float16)   # the model mlx_whisper.transcribe reuses
        self.vad = load_vad(self.torch)
        return self

    def clear(self):
        gc.collect()
        if self.mx is not None:
            clear_mlx_cache(self.mx)

    def free(self):
        """The model let go, and MLX's cache emptied: also after a load that failed halfway, whose weights already
        loaded would otherwise stay in the memory the CPU then needs (the same memory, on Apple silicon)."""
        if self.model is not None or self.vad is not None:
            try:
                from mlx_whisper.transcribe import ModelHolder
                ModelHolder.model = ModelHolder.model_path = None
            except Exception:
                pass
            self.model = self.vad = None
        self.clear()

    def chunks(self, audio):
        """whisperx's VAD over ``audio`` and its merge into chunks of up to 30 s: [{"start", "end"}] in seconds
        ([] without speech)."""
        import numpy as np
        from whisperx.vads import Pyannote
        wave = Pyannote.preprocess_audio(np.ascontiguousarray(audio, dtype=np.float32))
        scores = self.vad({"waveform": wave, "sample_rate": SR})
        return Pyannote.merge_chunks(scores, DEFAULTS["vad_chunk_s"], onset=DEFAULTS["vad_onset"],
                                     offset=DEFAULTS["vad_offset"])

    def decode(self, piece, language, **options):
        """One chunk -> its text ("" when Whisper finds it silent). Up to 224 tokens, half the context, as on the
        CPU and CUDA: whisperx's pipeline asks CTranslate2 for max_length 448, which it caps at half, so the same
        chunk keeps the same text on every device (the transcript's key leaves the device out). Out of memory:
        MLX's cache cleared and the chunk tried once more; MlxOutOfMemory when it fails again."""
        import numpy as np
        kwargs = {"path_or_hf_repo": self.path, "language": language, "task": "transcribe", "verbose": None,
                  "condition_on_previous_text": False, "word_timestamps": False, "without_timestamps": True,
                  "best_of": DEFAULTS["mlx_best_of"], "sample_len": self.model.dims.n_text_ctx // 2, **options}
        piece = np.ascontiguousarray(piece, dtype=np.float32)
        res = None
        for attempt in (1, 2):
            failure = None
            try:
                res = self.mlx_whisper.transcribe(piece, **kwargs)
                break
            except Exception as exc:
                if not is_oom(exc):
                    raise
                failure = str(exc)
            # out of the except block: the failed attempt's arrays are let go before the cache is emptied
            if attempt == 2:
                raise MlxOutOfMemory(f"out of memory on the Apple GPU, even with MLX's cache cleared: {failure}")
            log("out of memory on the Apple GPU: MLX's cache cleared, the chunk again")
            self.clear()
        self.decoded += 1
        if self.decoded % DEFAULTS["mlx_clear_every"] == 0:
            self.clear()
        texts = (str(s.get("text") or "").strip() for s in res.get("segments") or [])
        return " ".join(t for t in texts if t)

    def transcribe(self, audio, language, callback):
        """One block -> {"segments": [{"text", "start", "end"}]}, times from the block's start (as whisperx's);
        exit 5 when a chunk does not fit in the GPU's memory."""
        chunks = self.chunks(audio)
        segments = []
        for i, c in enumerate(chunks):
            try:
                text = self.decode(audio[int(c["start"] * SR):int(c["end"] * SR)], language)
            except MlxOutOfMemory as exc:
                log(f"ERROR: {exc}")
                sys.exit(5)
            if text:
                segments.append({"text": text, "start": round(float(c["start"]), 3), "end": round(float(c["end"]), 3)})
            callback(100.0 * (i + 1) / len(chunks))
        self.clear()
        return {"segments": segments, "language": language}

    def detect(self, window):
        """faster-whisper's detect_language with vad_filter, on the GPU: the speech of ``window`` (the VAD's turns,
        joined without the pauses between them, as faster-whisper joins Silero's) cut into up to 6 pieces of 30 s;
        the first piece whose most likely language passes 0.5 decides, else the language most pieces chose, with
        its best probability. An English-only model: en."""
        import numpy as np
        if not self.model.is_multilingual:
            return "en", 1.0
        turns = [t for c in self.chunks(window) for t in (c.get("segments") or [(c["start"], c["end"])])]
        pieces = [window[int(a * SR):int(b * SR)] for a, b in turns]
        pieces = [p for p in pieces if len(p)]
        speech = np.concatenate(pieces) if pieces else window
        return self._vote(speech[: DEFAULTS["detect_segments"] * 30 * SR])

    def detect_first(self, window):
        """The first 30 s, as mlx-whisper's own transcribe detects it."""
        if not self.model.is_multilingual:
            return "en", 1.0
        return self._vote(window[: 30 * SR])

    def _vote(self, speech):
        import numpy as np
        from mlx_whisper.audio import N_FRAMES, N_SAMPLES, log_mel_spectrogram, pad_or_trim
        votes = {}
        for i in range(0, max(len(speech), 1), N_SAMPLES):
            mel = log_mel_spectrogram(np.ascontiguousarray(speech[i:i + N_SAMPLES], dtype=np.float32),
                                      n_mels=self.model.dims.n_mels, padding=N_SAMPLES)
            _, probs = self.model.detect_language(pad_or_trim(mel, N_FRAMES, axis=-2).astype(self.mx.float16))
            lang = max(probs, key=probs.get)
            if probs[lang] > DEFAULTS["detect_threshold"]:
                return lang, float(probs[lang])
            votes.setdefault(lang, []).append(float(probs[lang]))
        lang = max(votes, key=lambda k: len(votes[k]))
        return lang, max(votes[lang])

    def prove(self):
        """A second of silence through the GPU, as a chunk goes: MLX loads, runs and answers (the setup's proof)."""
        import numpy as np
        self.decode(np.zeros(SR, dtype=np.float32), "en", temperature=0.0)


def load_asr(args, torch, whisperx, notes, mark=None):
    """The Whisper of this run (pick_device): MLX on Apple silicon, once it decodes a second on the GPU (loading
    the weights runs nothing there: a GPU that fails would only show it at the first chunk); when MLX does not load
    or does not run (no Metal GPU, a model that does not download, a broken package, a GPU that fails),
    faster-whisper on the CPU, with the reason in ``notes``, unless --device mlx asked for MLX. On the CPU because
    the setup's proof found MLX failing (mlx_refused): ``notes`` says that too. ``mark`` (GpuMark) is cleared
    before the CPU's model loads: a crash there is not the GPU's."""
    device = pick_device(torch, args.device, args.model)
    refused = mlx_refused() if device != "mlx" and args.device == "auto" and mlx_ready(args.model, True) else None
    if refused:     # only the record of the setup's proof keeps Whisper off the GPU: the video's warnings say so
        notes.append(f"transcribed on the CPU, not on the Apple GPU: the setup's proof had found Whisper failing with "
                     f"MLX ({refused})")
    if device == "mlx":
        asr, failure = None, None
        try:
            asr = MlxAsr(whisperx, torch, args.model, args.language, args.threads)
            asr.load()
            asr.prove()
            return asr
        except Exception as exc:
            if args.device == "mlx":
                raise
            failure = short(exc)
        if asr is not None:   # out of the except block: what the failed attempt held is let go first
            asr.free()
        log(f"Whisper does not run on the Apple GPU with MLX ({failure}): transcribing on the CPU")
        notes.append(f"transcribed on the CPU, not on the Apple GPU: Whisper did not run with MLX ({failure})")
        device = "cpu"
        if mark is not None:
            mark()
    return Asr(whisperx, torch, args.model, device, args.language, args.batch_size, args.threads).load()


def detect_language(asr, audio, work, progress):
    """auto: faster-whisper's detect_language over up to 6 speech windows of the first 15 minutes (with MLX, the
    same rule on the GPU: MlxAsr.detect); the first 30 s only if that fails. Kept in partial/language.json, so a
    resumed run keeps the language of the blocks already done."""
    path = os.path.join(work, "partial", "language.json")
    saved = read_json(path)
    if isinstance(saved, dict) and saved.get("model") == asr.name and saved.get("language"):
        return saved["language"], saved.get("probability")
    progress("language", 0.0, force=True)
    window = audio[: int(DEFAULTS["detect_window_s"] * SR)]
    try:
        lang, prob = asr.detect(window)
    except Exception as exc:
        log(f"detection over speech windows failed ({type(exc).__name__}: {exc}); using the first 30 s")
        lang, prob = asr.detect_first(window)
    prob = clean_number(prob)
    log(f"language: {lang}" + (f" ({prob:.2f})" if prob is not None else ""))
    write_json(path, {"model": asr.name, "language": lang, "probability": prob})
    return lang, prob


def _emissions(torch, model, meta, wave, device):
    """The alignment model's log-probabilities over ``wave`` on ``device``, back on the CPU (as whisperx.align
    computes them: torchaudio's models return (emissions, lengths), Hugging Face's .logits)."""
    with torch.inference_mode():
        out = model(wave.to(device))
        em = out[0] if meta.get("type") == "torchaudio" else out.logits
        return torch.log_softmax(em.float(), dim=-1)[0].cpu()


def mps_agrees(torch, model, meta, audio, segments):
    """Whether the alignment model answers on the GPU of Apple silicon (MPS) as on the CPU, over a piece of this
    video's speech: the first segment of 2 s or more (the longest when none is), up to 30 s. The most likely
    character of each frame must be the CPU's in 98% of the frames, and every value finite: a wrong answer from
    the GPU would only misplace the words, silently. The model stays on MPS when it agrees, else on the CPU.
    None, with the model left on the CPU, when no piece of 0.1 s can be compared: MPS was not tried."""
    import numpy as np
    lo, hi = DEFAULTS["mps_piece_s"]
    timed = [s for s in segments if isinstance(s.get("start"), (int, float)) and isinstance(s.get("end"), (int, float))]
    seg = next((s for s in timed if s["end"] - s["start"] >= lo),
               max(timed, key=lambda s: s["end"] - s["start"]) if timed else None)
    piece = audio[int(seg["start"] * SR):int(min(seg["end"], seg["start"] + hi) * SR)] if seg is not None else []
    if len(piece) < SR // 10:
        log("alignment on the CPU: no piece of speech to compare the Apple GPU (MPS) with")
        return None
    wave = torch.from_numpy(np.ascontiguousarray(piece, dtype=np.float32)).unsqueeze(0)
    try:
        cpu = _emissions(torch, model, meta, wave, "cpu")
        model.to("mps")
        gpu = _emissions(torch, model, meta, wave, "mps")
        same = tuple(cpu.shape) == tuple(gpu.shape)
        agree = float((cpu.argmax(-1) == gpu.argmax(-1)).float().mean()) if same else 0.0
        ok = same and bool(torch.isfinite(gpu).all()) and agree >= DEFAULTS["mps_agreement"]
    except Exception as exc:
        log(f"alignment on the Apple GPU (MPS) failed ({short(exc)}): on the CPU")
        ok = False
    else:
        log(f"alignment on the Apple GPU (MPS): {agree:.1%} of the frames agree with the CPU"
            + ("" if ok else ": on the CPU"))
    if not ok:
        model.to("cpu")
        empty_cache(torch, "mps")
    return ok


def align_words(whisperx, torch, segments, lang, audio, device, duration, progress, refused=None, mark=None):
    """whisperx's word alignment -> (its result, the device it ran on). On the GPU of Apple silicon (MPS) only when
    mps_agrees; a failure there is retried on the CPU. ``refused`` (a dict) gets ``mps``: True once MPS is refused
    (it answered unlike the CPU, or failed), before the CPU's attempt, which may fail too. ``mark`` (GpuMark) is
    cleared once the work left MPS."""
    refused = {} if refused is None else refused
    model_a, meta = whisperx.load_align_model(language_code=lang, device="cpu" if device == "mps" else device)
    if device == "mps":
        agrees = mps_agrees(torch, model_a, meta, audio, segments)
        if agrees is not True:
            device = "cpu"
            if agrees is False:
                refused["mps"] = True
            if mark is not None:
                mark()

    def acb(*a, **k):
        pct = next((float(x) for x in list(a) + list(k.values()) if isinstance(x, (int, float))), None)
        if pct is not None:
            progress("align", duration * min(100.0, max(0.0, pct)) / 100.0)

    def run(model, dev):
        try:
            return whisperx.align(segments, model, meta, audio, dev, return_char_alignments=False,
                                  progress_callback=acb)
        except TypeError:
            return whisperx.align(segments, model, meta, audio, dev, return_char_alignments=False)

    used = {device}
    try:
        failure = None
        try:
            result = run(model_a, device)
        except Exception as exc:
            if device != "mps":
                raise
            failure = short(exc)
        if failure is not None:   # out of the except block: the failed attempt's tensors are let go first
            log(f"alignment on the Apple GPU (MPS) failed ({failure}): on the CPU")
            refused["mps"] = True
            model_a.to("cpu")
            gc.collect()
            empty_cache(torch, "mps")
            used.discard("mps")   # emptied: nothing on the GPU from here on
            if mark is not None:
                mark()
            device = "cpu"
            used.add(device)
            result = run(model_a, device)
    finally:
        model_a = None
        gc.collect()
        for dev in used:
            empty_cache(torch, dev)
    return result, device


def run_asr(args, torch, whisperx, audio, duration, progress, crashed=None):
    """ASR (in checkpointed blocks) and alignment -> the asr.json document. ``crashed``: after_crash's, the parts
    that crashed on a GPU in the run before, now on the CPU (their warnings go in the document)."""
    t0 = time.perf_counter()
    crashed = crashed or {}
    timing, notes = {}, [warning for _, warning in crashed.values()]
    mark = GpuMark(args.work)
    mark("whisper", pick_device(torch, args.device, args.model))
    asr = load_asr(args, torch, whisperx, notes, mark)
    device = asr.device
    mark("whisper", device)     # the CPU when MLX fell back
    if device != "cuda":     # the CPU's threads: faster-whisper's, and MLX's VAD
        try:
            torch.set_num_threads(asr.threads)
        except Exception:
            pass
    timing["load"] = round(time.perf_counter() - t0, 1)
    os.makedirs(os.path.join(args.work, "partial"), exist_ok=True)
    if args.language == "auto":
        lang, prob = detect_language(asr, audio, args.work, progress)
    else:
        lang, prob = args.language, None
    t1 = time.perf_counter()
    chunks = plan_chunks(audio)
    segments = []
    for i, (s, e) in enumerate(chunks):
        part = os.path.join(args.work, "partial", f"chunk_{i:03d}.json")
        header = {"version": CHUNK_VERSION, "model": args.model, "language": lang, "start": s, "end": e}
        if asr.engine:       # another engine's blocks are not reused (faster-whisper's header stays as it was)
            header["engine"] = f"{asr.engine} {asr.version}"
        saved = read_json(part)
        if isinstance(saved, dict) and saved.get("header") == header and isinstance(saved.get("segments"), list):
            segments += saved["segments"]
            log(f"block {i + 1}/{len(chunks)}: from the checkpoint")
            continue
        base = s / SR
        log(f"block {i + 1}/{len(chunks)}: {base / 60:.1f}-{e / SR / 60:.1f} min")

        def cb(*a, **k):
            pct = next((float(x) for x in list(a) + list(k.values()) if isinstance(x, (int, float))), None)
            if pct is not None:
                progress("asr", base + (e - s) / SR * min(100.0, max(0.0, pct)) / 100.0)

        progress("asr", base, force=True)
        res = asr.transcribe(audio[s:e], lang, cb)
        segs = clean_segments(res.get("segments"), offset_s=base)
        write_json(part, {"header": header, "segments": segs})
        segments += segs
        progress("asr", e / SR, force=True)
    timing["asr"] = round(time.perf_counter() - t1, 1)
    batch, compute = asr.batch_size, asr.compute_type
    asr.free()
    mark()
    t2 = time.perf_counter()
    aligned, align_device, tdev = False, None, pick_torch_device(torch, args)
    refused = {"mps": True} if crashed.get("torch", (None,))[0] == "mps" else {}   # MPS crashed the run before
    if segments:
        progress("align", 0.0, force=True)
        mark("torch", tdev)
        try:
            result, align_device = align_words(whisperx, torch, segments, lang, audio, tdev, duration, progress,
                                               refused, mark)
            segments = clean_segments(result.get("segments"))
            aligned = True
        except Exception as exc:
            msg = " ".join(str(exc).split())[:300]
            log(f"alignment skipped: {type(exc).__name__}: {msg}")
            notes.append(f"word alignment skipped ({type(exc).__name__}: {msg}): the cues keep the segments' times")
        mark()
    timing["align"] = round(time.perf_counter() - t2, 1)
    timing["total"] = round(time.perf_counter() - t0, 1)
    doc = {"schema": SCHEMA_ASR, "complete": True, "whisperx": version_of("whisperx"), "model": args.model,
           "device": device, "compute_type": compute, "batch_size": batch, "threads": asr.threads,
           "language": lang, "language_probability": prob, "language_requested": args.language,
           "aligned": aligned, "duration_s": round(duration, 3), "has_speech": bool(segments), "chunks": len(chunks),
           "timing_s": timing, "warnings": notes, "segments": segments, "created": iso_now()}
    if asr.engine:           # only another engine than faster-whisper's: asr.json stays as it was for those
        doc.update(engine=asr.engine, engine_version=asr.version, gpu=asr.gpu)
    if align_device is not None:
        doc["align_device"] = align_device
    if refused.get("mps"):
        # the Apple GPU failed the alignment (or crashed it, in the run before) or answered it unlike the CPU, also
        # when the CPU's alignment then failed too: see transcribe()
        doc["mps_refused"] = True
    return doc


def token_present():
    try:
        from huggingface_hub import get_token
        return get_token() is not None
    except Exception:
        return False


def diarization_pipeline(args, device):
    """whisperx's pyannote pipeline on ``device``, with the token `hf auth login` saved."""
    from whisperx.diarize import DiarizationPipeline
    pipe = DiarizationPipeline(model_name=args.diarize_model, token=None, device=device)
    if getattr(pipe, "model", None) is None:
        raise RuntimeError("pyannote returned no pipeline: 'NoneType' object has no attribute 'to'")
    return pipe


def run_diarization(args, torch, audio, device, progress, mark=None):
    """pyannote's turns -> the diar-<d8>.json document; never raises (diarized: false and the reason). On the GPU
    of Apple silicon (MPS), a failure that is not one of access is retried on the CPU, ``mark`` (GpuMark) cleared
    first; ``device`` records where the turns came from."""
    t0 = time.perf_counter()
    doc = {"schema": SCHEMA_DIAR, "complete": True, "key": args.diar_key, "speakers": args.speakers,
           "mode": "pyannote", "model": args.diarize_model, "min_speakers": args.min_speakers,
           "max_speakers": args.max_speakers, "diarized": False, "reason": None, "turns": [], "created": iso_now()}
    has_token = token_present()
    if not has_token:
        doc["reason"] = "no_token"
        log("diarization skipped: no Hugging Face token (hf auth login)")
        return doc
    progress("diarize", 0.0, force=True)
    kwargs = {}
    if args.min_speakers is not None and args.min_speakers == args.max_speakers:
        kwargs["num_speakers"] = args.min_speakers
    else:
        if args.min_speakers is not None:
            kwargs["min_speakers"] = args.min_speakers
        if args.max_speakers is not None:
            kwargs["max_speakers"] = args.max_speakers
    for dev in ([device, "cpu"] if device == "mps" else [device]):
        pipe, ran = None, False
        if dev != device:     # after MPS failed: its memory, now that the failed attempt's pipeline is let go
            gc.collect()
            empty_cache(torch, device)
            if mark is not None:
                mark()
        try:
            pipe = diarization_pipeline(args, dev)
            ran = True
            df = pipe(audio, **kwargs)
            if isinstance(df, tuple):
                df = df[0]
            turns = []
            for row in df[["start", "end", "speaker"]].itertuples(index=False):
                s, e = clean_number(row[0]), clean_number(row[1])
                if s is not None and e is not None and e >= s:
                    turns.append([s, e, str(row[2])])
            turns.sort(key=lambda t: (t[0], t[1]))
            doc.update(diarized=True, reason=None, turns=turns, speakers_found=len({t[2] for t in turns}), device=dev)
            log(f"diarization: {len(turns)} turns, {doc['speakers_found']} speakers ({dev})")
            break
        except Exception as exc:
            doc["reason"] = classify_failure(exc, has_token)
            if dev == "mps" and doc["reason"].startswith("error"):
                log(f"diarization on the Apple GPU (MPS) failed ({short(exc)}): on the CPU")
                continue
            if ran:
                log(f"diarization failed ({doc['reason']})")
            else:
                log(f"diarization skipped ({doc['reason']}): {type(exc).__name__}: {exc}")
            break
    doc["timing_s"] = round(time.perf_counter() - t0, 1)
    return doc


def transcribe(args):
    t0 = time.perf_counter()
    crashed = after_crash(args)
    torch, whisperx = load_libs()
    log(f"whisperx {version_of('whisperx')} · torch {torch.__version__} · {args.video}")
    audio = whisperx.load_audio(args.video)
    duration = len(audio) / SR
    progress = Progress(args.progress, args.vid, duration)
    log(f"audio: {duration / 60:.1f} min")
    saved = read_json(args.asr_out)
    keep = (isinstance(saved, dict) and saved.get("schema") == SCHEMA_ASR and saved.get("complete") is True
            and saved.get("model") == args.model and saved.get("language_requested") == args.language)
    device = pick_torch_device(torch, args)   # the diarization's; asr.json's "device" is only a record
    if keep:
        log("asr.json already complete: only the diarization runs")
        torch_crash = crashed.get("torch")
        if torch_crash:
            # the speakers crashed on a GPU in the run before: the transcript keeps the warning, and after the Apple
            # GPU's crash its refusal (mps_refused), so that every later count of speakers of this video runs on the
            # CPU too
            kept = dict(saved)
            if torch_crash[1] not in (saved.get("warnings") or []):
                saved["warnings"] = [*(saved.get("warnings") or []), torch_crash[1]]
            if torch_crash[0] == "mps":
                saved["mps_refused"] = True
            if saved != kept:
                write_json(args.asr_out, saved)
    else:
        saved = run_asr(args, torch, whisperx, audio, duration, progress, crashed)
        write_json(args.asr_out, saved)
        log(f"asr.json: {len(saved['segments'])} segments, {saved['language']}, {saved['timing_s']}")
    if args.diar_out:
        if device == "mps" and saved.get("mps_refused"):
            # no answer of pyannote's can be checked against the CPU's: on a Mac whose GPU failed the alignment's
            # comparison (or the alignment itself, or crashed), the speakers do not trust it either
            log("diarization on the CPU: the Apple GPU (MPS) failed this video's alignment or answered it unlike "
                "the CPU")
            device = "cpu"
        elif keep and saved.get("device") and saved.get("device") != device:
            log(f"ASR made on {saved.get('device')}; diarization on {device}")
        mark = GpuMark(args.work)
        mark("torch", device)
        doc = run_diarization(args, torch, audio, device, progress, mark)
        mark()
        write_json(args.diar_out, doc)
    progress("done", duration, force=True)
    log(f"done in {time.perf_counter() - t0:.0f} s")
    return 0


def mps_runs(torch, model, meta):
    """The alignment model runs on the GPU of Apple silicon (MPS) and answers finite values (the setup's proof,
    over a second of quiet noise: whether it answers as the CPU is mps_agrees' question, over real speech). The
    model goes back to the CPU."""
    import numpy as np
    wave = torch.from_numpy((np.random.default_rng(0).standard_normal(SR) * 0.01).astype(np.float32)).unsqueeze(0)
    try:
        model.to("mps")
        return bool(torch.isfinite(_emissions(torch, model, meta, wave, "mps")).all())
    except Exception as exc:
        log(f"the alignment model does not run on the Apple GPU (MPS): {short(exc)}")
        return False
    finally:
        model.to("cpu")
        empty_cache(torch, "mps")


def check(args):
    """The setup's proof: the libraries load, and the Whisper model, the alignment models and (with
    --diarize and a token) pyannote load too, which downloads them. The last line of stdout is a JSON.
    On Apple silicon, Whisper also decodes a second on the GPU with MLX, even after a proof that found it failing;
    when MLX fails, ``mlx_error`` says why (``mlx_broken``: the packages themselves, see mlx_broken), the
    environment's folder keeps it (mlx_refused: the status and the runs then use the CPU) and the CPU's model is
    proved instead (with --device mlx: exit 1); when it works, that record goes. A model that does not download is
    exit 4, as on the CPU: the network, not the GPU.
    ``torch_device``, ``align_device`` and ``diarization_device``: where the alignment and the speakers run
    (mps: the Apple GPU)."""
    torch, whisperx = load_libs()
    device = pick_device(torch, args.device, args.model, again=True)
    tdev = pick_torch_device(torch, args)
    out = {"ok": False, "python": sys.version.split()[0], "whisperx": version_of("whisperx"),
           "torch": getattr(torch, "__version__", None), "ctranslate2": version_of("ctranslate2"),
           "pyannote_audio": version_of("pyannote.audio"), "mlx_whisper": version_of("mlx-whisper"),
           "mlx": version_of("mlx"), "device": device, "torch_device": tdev, "gpu": None, "vram_mb": None,
           "model": args.model, "model_ok": False, "mlx_error": None, "mlx_broken": False, "align": {},
           "align_device": None,
           "diarization": None, "diarization_device": None, "error": None}
    code = 0
    if device == "mlx":
        asr = None
        try:
            asr = MlxAsr(whisperx, torch, args.model, None, args.threads)
            asr.load()
            out["gpu"] = asr.gpu
            asr.prove()
            out["model_ok"] = True
        except ModelDownloadError as exc:     # the network, not the GPU: exit 4, and MLX is tried again next time
            out["error"] = f"{args.model}: {short(exc)}"
            code = 4
        except NoMlxConversion as exc:        # --device mlx with a model MLX has none of: nothing to record
            out["error"] = short(exc)
            code = 1
        except Exception as exc:
            out["mlx_error"] = short(exc)
            out["mlx_broken"] = mlx_broken(asr, exc)   # the packages, not the GPU: the setup installs them again
        if asr is not None:
            asr.free()
        if out["model_ok"]:
            forget_mlx_refused()
        elif out["mlx_error"]:
            remember_mlx_refused(out["mlx_error"])   # the status and the runs: the CPU, until a proof finds MLX working
            if args.device == "mlx":
                out["error"] = f"{args.model} does not run on the Apple GPU with MLX: {out['mlx_error']}"
                code = 1
            else:
                log(f"Whisper does not run on the Apple GPU with MLX ({out['mlx_error']}): proving the CPU's model")
                device = out["device"] = "cpu"
                out["gpu"] = None                     # the chip MLX named: Whisper does not run there
    if device == "cuda":
        try:
            props = torch.cuda.get_device_properties(0)
            out["gpu"], out["vram_mb"] = props.name, int(props.total_memory / 2**20)
        except Exception:
            pass
    if not out["model_ok"] and code == 0:
        try:
            asr = Asr(whisperx, torch, args.model, device, None, None, args.threads).load()
            asr.free()
            out["model_ok"] = True
        except Exception as exc:
            out["error"] = f"{args.model}: {type(exc).__name__}: {' '.join(str(exc).split())[:300]}"
            code = 4
    for lang in args.align or []:
        try:
            model_a, meta = whisperx.load_align_model(language_code=lang, device="cpu" if tdev == "mps" else tdev)
            if tdev == "mps":
                adev = "mps" if mps_runs(torch, model_a, meta) else "cpu"
                out["align_device"] = adev if out["align_device"] in (None, adev) else "cpu"
            else:
                out["align_device"] = tdev
            del model_a
            gc.collect()
            out["align"][lang] = "ok"
        except Exception as exc:
            out["align"][lang] = f"{type(exc).__name__}: {' '.join(str(exc).split())[:200]}"
            code = code or 4
    if args.diarize:
        has_token = token_present()
        if not has_token:
            out["diarization"] = "no_token"
        else:
            for dev in ([tdev, "cpu"] if tdev == "mps" else [tdev]):
                try:
                    diarization_pipeline(args, dev)
                    out["diarization"], out["diarization_device"] = "ok", dev
                    break
                except Exception as exc:
                    out["diarization"] = classify_failure(exc, has_token)
                    if not (dev == "mps" and out["diarization"].startswith("error")):
                        break
                    log(f"pyannote does not load on the Apple GPU (MPS): {short(exc)}")
                finally:
                    gc.collect()
                    empty_cache(torch, dev)
    out["ok"] = code == 0
    print(json.dumps(out, ensure_ascii=False), flush=True)
    return code


def build_parser():
    ap = argparse.ArgumentParser(prog="transcribe.py", description=__doc__.splitlines()[0])
    ap.add_argument("video", nargs="?")
    ap.add_argument("--check", action="store_true", help="prove the environment and download the models")
    ap.add_argument("--work", help="the stage folder (checkpoints in partial/)")
    ap.add_argument("--asr-out")
    ap.add_argument("--model", default="large-v3-turbo")
    ap.add_argument("--language", default="auto")
    ap.add_argument("--diar-out")
    ap.add_argument("--diar-key")
    ap.add_argument("--speakers", default="auto")
    ap.add_argument("--min-speakers", type=int)
    ap.add_argument("--max-speakers", type=int)
    ap.add_argument("--diarize-model", default=DEFAULTS["diarize_model"])
    ap.add_argument("--diarize", action="store_true", help="--check: also load pyannote")
    ap.add_argument("--align", action="append", help="--check: an alignment model to load (language code)")
    ap.add_argument("--device", default=default_device(), choices=list(DEVICES),
                    help=f"where Whisper runs: mlx is the GPU of Apple silicon; cpu also keeps the alignment and the "
                         f"speakers on the CPU (default: auto, or cpu when {DEVICE_ENV}=cpu)")
    ap.add_argument("--torch-device", default="auto", choices=["auto", "cpu"],
                    help="cpu: the alignment and the speakers on the CPU, Whisper where --device puts it")
    ap.add_argument("--after-crash", action="append", default=[], metavar="PART:DEVICE:CRASH",
                    help="transcript.py, running a video again after transcribe.py crashed with PART (whisper or "
                         "torch) on DEVICE: that part on the CPU, and asr.json says why")
    ap.add_argument("--batch-size", type=int)
    ap.add_argument("--threads", type=int)
    ap.add_argument("--progress")
    ap.add_argument("--vid", default="v1")
    ap.add_argument("--watch-stdin", action="store_true")   # watch_stdin() already started, at the top
    return ap


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    # a crash in native code (Metal's, a driver's) ends the process past every except: the stacks of its threads
    # go to the log first, and the signal still ends it (the exit code transcript.make reads)
    try:
        faulthandler.enable(all_threads=True)
    except Exception:        # a stderr without a file (pytest's capture, pythonw): no dump, the rest the same
        pass
    warnings.filterwarnings("ignore")    # torchcodec (unused: the audio goes in memory), torch and pyannote notices
    # transformers, loading an alignment model published only as pytorch_model.bin (the Portuguese one), starts a
    # background thread that downloads the Hub bot's safetensors conversion: 1.2 GB that is never loaded
    os.environ.setdefault("DISABLE_SAFETENSORS_CONVERSION", "true")
    # before torch loads: on the Apple GPU (MPS), an operation PyTorch has no Metal code for runs on the CPU
    # instead of failing the alignment or the speakers
    os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")
    # pyannote 4 reports each use of its models to its own server (OpenTelemetry) unless told not to
    os.environ.setdefault("PYANNOTE_METRICS_ENABLED", "false")
    ap = build_parser()
    args = ap.parse_args(argv)
    if args.check:
        return check(args)
    if not (args.video and args.work and args.asr_out):
        ap.error("VIDEO, --work and --asr-out are required (or --check)")
    if args.diar_out and not args.diar_key:
        ap.error("--diar-out needs --diar-key")
    if not os.path.isfile(args.video):
        print(f"video not found: {args.video}", file=sys.stderr)
        return 2
    try:
        return transcribe(args)
    except SystemExit:
        raise
    except Exception as exc:
        import traceback
        traceback.print_exc()
        if is_oom(exc):
            return 5
        log(f"ERROR: {type(exc).__name__}: {exc}")
        return 1
    finally:
        GpuMark(args.work)()     # an exit or an error is no crash of a GPU: no mark (a crash skips this)


if __name__ == "__main__":
    sys.exit(main())
