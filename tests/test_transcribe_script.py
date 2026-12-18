"""scripts/transcribe.py without WhisperX: the blocks of the ASR (cut where it is quiet, the same on a
resume), why a diarization did not run, the JSON-safe segments, the arguments, and the exit code 3 that tells
prepare.py the environment does not load (run here with this interpreter, which has no whisperx)."""
import json
import os
import subprocess
import sys

import numpy as np
import pytest

import transcribe as TX

SR = TX.SR


def speechy(seconds: float, quiet_at=(), rng=np.random.default_rng(7)) -> np.ndarray:
    """Noise standing for speech, with half-second silences at ``quiet_at`` (seconds)."""
    audio = (rng.standard_normal(int(seconds * SR)) * 0.3).astype(np.float32)
    for t in quiet_at:
        audio[int(t * SR):int((t + 0.5) * SR)] = 0.0
    return audio


def test_short_audio_is_one_block():
    audio = speechy(14 * 60)
    assert TX.plan_chunks(audio) == [(0, len(audio))]                        # up to 1.5 blocks: one block


def test_blocks_are_cut_in_the_quiet_and_cover_everything():
    audio = speechy(35 * 60, quiet_at=(612.3, 1188.8, 1830.0))
    chunks = TX.plan_chunks(audio)
    assert chunks[0][0] == 0 and chunks[-1][1] == len(audio)
    assert all(a[1] == b[0] for a, b in zip(chunks, chunks[1:]))           # contiguous, no gap, no overlap
    cuts = [c[1] / SR for c in chunks[:-1]]
    # 10-min blocks, each cut at the silence within 30 s of its target; the 1830 s silence is outside the third
    # search window (1789 ± 30 s), and the last block (about 5 min) is long enough to stand alone
    assert len(chunks) == 4 and abs(cuts[0] - 612.55) < 0.5 and abs(cuts[1] - 1189.05) < 0.5
    assert abs(cuts[2] - (cuts[1] + 600)) <= 30.5
    assert TX.plan_chunks(audio) == chunks                                   # the same blocks on a resume


def test_blocks_without_a_quiet_point_cut_near_the_target():
    audio = speechy(26 * 60)
    chunks = TX.plan_chunks(audio)
    cuts = [c[1] / SR for c in chunks[:-1]]
    assert len(chunks) == 3 and abs(cuts[0] - 600) <= 30.5 and abs(cuts[1] - (cuts[0] + 600)) <= 30.5
    assert (len(audio) - chunks[-1][0]) / SR > 300                         # no stub at the end


class GatedRepoError(Exception):
    pass


class HTTPError(Exception):
    """Like requests' and huggingface_hub's: the response, with its status code, rides on the exception."""

    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.response = type("Response", (), {"status_code": status_code})() if status_code else None


@pytest.mark.parametrize("exc, token, reason", [
    (RuntimeError("x"), False, "no_token"),
    (GatedRepoError("Access to model is restricted"), True, "no_access"),
    (OSError("401 Client Error: Unauthorized for url"), True, "no_access"),
    (OSError("403 Client Error: Forbidden for url"), True, "no_access"),
    (HTTPError("Client Error. (Request ID: Root=1-6a1b)", 403), True, "no_access"),
    (AttributeError("'NoneType' object has no attribute 'to'"), True, "no_access"),
    (RuntimeError("CUDA error: device-side assert"), True, "error: RuntimeError: CUDA error: device-side assert"),
    # the digits of a size or an id, "gated" inside a word, a proxy's authentication: failures to fix and retry
    (RuntimeError("CUDA out of memory. Tried to allocate 403.00 MiB"), True,
     "error: RuntimeError: CUDA out of memory. Tried to allocate 403.00 MiB"),
    (OSError("Max retries exceeded (Request ID: Root=1-4013ab)"), True,
     "error: OSError: Max retries exceeded (Request ID: Root=1-4013ab)"),
    (OSError("Tunnel connection failed: 407 Proxy Authentication Required"), True,
     "error: OSError: Tunnel connection failed: 407 Proxy Authentication Required"),
    (RuntimeError("the failure propagated from a worker"), True, "error: RuntimeError: the failure propagated from a worker"),
    (HTTPError("Server Error", 503), True, "error: HTTPError: Server Error"),
])
def test_classify_failure(exc, token, reason):
    assert TX.classify_failure(exc, token) == reason


def test_classify_failure_follows_the_cause():
    try:
        try:
            raise GatedRepoError("gated")
        except GatedRepoError as inner:
            raise RuntimeError("could not load the pipeline") from inner
    except RuntimeError as outer:
        assert TX.classify_failure(outer, True) == "no_access"


def test_clean_segments():
    segs = [{"start": np.float32(1.25), "end": np.float64("nan"), "text": " Hello ",
             "words": [{"word": "Hello", "start": np.float32(1.25), "end": 1.5, "score": np.float32(0.9)},
                       {"word": "2024", "start": None}, {"word": " "}], "chars": [1]},
            {"start": 3, "end": 4, "text": "  "}]
    out = TX.clean_segments(segs, offset_s=600.0)
    assert out == [{"text": "Hello", "start": 601.25, "words": [{"word": "Hello", "start": 601.25, "end": 601.5, "score": 0.9},
                                                                {"word": "2024"}]}]
    json.dumps(out, allow_nan=False)


def test_threads_and_oom():
    assert 1 <= TX.default_threads() <= 16
    assert TX.is_oom(RuntimeError("CUDA failed with error out of memory")) and not TX.is_oom(RuntimeError("other"))


def test_arguments(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        TX.main([str(tmp_path / "v.mp4")])                                  # no --work / --asr-out
    assert exc.value.code == 2
    with pytest.raises(SystemExit) as exc:
        TX.main(["v.mp4", "--work", "w", "--asr-out", "a.json", "--diar-out", "d.json"])   # no --diar-key
    assert exc.value.code == 2
    assert TX.main([str(tmp_path / "does not exist.mp4"), "--work", str(tmp_path), "--asr-out", str(tmp_path / "a.json")]) == 2
    assert "video not found" in capsys.readouterr().err


def test_no_safetensors_conversion_download(tmp_path, monkeypatch):
    """transformers would download the Hub bot's safetensors copy of the Portuguese aligner (1.2 GB, never
    loaded) in a background thread: the driver turns that off before anything imports transformers. Before torch
    loads too: an operation PyTorch has no Metal code for runs on the CPU instead of failing on the Apple GPU."""
    for name in ("DISABLE_SAFETENSORS_CONVERSION", "PYTORCH_ENABLE_MPS_FALLBACK"):
        monkeypatch.delenv(name, raising=False)
    assert TX.main([str(tmp_path / "x.mp4"), "--work", str(tmp_path), "--asr-out", str(tmp_path / "a.json")]) == 2
    assert os.environ.get("DISABLE_SAFETENSORS_CONVERSION") == "true"
    assert os.environ.get("PYTORCH_ENABLE_MPS_FALLBACK") == "1"


@pytest.mark.parametrize("wanted, capability, expected", [("auto", (6, 1), "cpu"), ("auto", (5, 2), "cpu"),
                                                         ("auto", (7, 0), "cuda"), ("auto", (8, 6), "cuda"),
                                                         ("cuda", (6, 1), "cuda")])
def test_pick_device_leaves_gpus_older_than_volta_to_the_cpu(wanted, capability, expected):
    """auto on a Pascal or Maxwell card that torch still sees: the CPU (CTranslate2's float16 needs 7.0, and
    cu128 has no kernels for it); --device cuda is obeyed."""
    from types import SimpleNamespace
    torch = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: True,
                                                 get_device_capability=lambda index=0: capability))
    assert TX.pick_device(torch, wanted) == expected
    from va import TRANSCRIBE_DEFAULTS                                  # the two thresholds stay in step
    assert TX.MIN_GPU_CAPABILITY == divmod(round(TRANSCRIBE_DEFAULTS["gpu_min_compute_cap"] * 10), 10)


@pytest.mark.parametrize("wanted, cuda_ok, expected", [("auto", False, "cpu"), ("cpu", True, "cpu"), ("auto", True, "cuda")])
def test_reused_asr_diarizes_on_the_device_of_this_run(tmp_path, monkeypatch, wanted, cuda_ok, expected):
    """A complete asr.json made on CUDA, reused to redo only the speakers: the diarization runs on the device
    this run picks (CUDA gone, or --device cpu), not on the one the ASR ran on; asr.json keeps its "device"."""
    from types import SimpleNamespace
    torch = SimpleNamespace(__version__="fake", cuda=SimpleNamespace(is_available=lambda: cuda_ok,
                                                                      get_device_capability=lambda index=0: (8, 6)))
    whisperx = SimpleNamespace(load_audio=lambda path: np.zeros(SR, dtype=np.float32))
    monkeypatch.setattr(TX, "load_libs", lambda: (torch, whisperx))
    seen = []

    def fake_diarization(args, torch, audio, device, progress, mark=None):
        seen.append(device)
        return {"schema": "va.diar/1", "complete": True, "diarized": False, "reason": "no_token", "turns": []}
    monkeypatch.setattr(TX, "run_diarization", fake_diarization)
    video = tmp_path / "v.mp4"
    video.write_bytes(b"")
    asr = tmp_path / "asr.json"
    saved = {"schema": TX.SCHEMA_ASR, "complete": True, "model": "large-v3", "language_requested": "auto",
             "language": "pt", "device": "cuda", "segments": []}
    asr.write_text(json.dumps(saved), encoding="utf-8")
    rc = TX.main([str(video), "--work", str(tmp_path), "--asr-out", str(asr), "--model", "large-v3",
                  "--diar-out", str(tmp_path / "diar.json"), "--diar-key", "d", "--min-speakers", "2",
                  "--max-speakers", "2", "--device", wanted])
    assert rc == 0 and seen == [expected]
    assert json.loads(asr.read_text(encoding="utf-8")) == saved         # the ASR's device stays as a record


@pytest.mark.skipif(os.name != "nt", reason="the deadlock is in Windows' C runtime")
def test_watch_stdin_lets_imports_run_and_exits_when_the_pipe_closes(skill_dir):
    """--watch-stdin with prepare.py's pipe open (webcam.run_process): numpy imports normally, and closing the
    pipe ends the process with 130. On Windows, a thread blocked in os.read(0) holds the C runtime's lock on
    fd 0, and the first import that touches it (numpy's) waited forever: the first real transcription hung at
    the start, with 0 s of CPU."""
    import queue
    import threading as th
    code = ("import sys; sys.path.insert(0, %r); import transcribe; transcribe.watch_stdin(); "
            "import numpy; print('imported', flush=True); import time; time.sleep(60)") % str(skill_dir / "scripts")
    p = subprocess.Popen([sys.executable, "-B", "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, creationflags=0x08000000)
    lines: queue.Queue = queue.Queue()
    th.Thread(target=lambda: [lines.put(raw) for raw in iter(p.stdout.readline, b"")], daemon=True).start()
    try:
        first = lines.get(timeout=60).decode("utf-8", errors="replace").strip()
        assert first == "imported"                                   # numpy imported with the pipe open
        p.stdin.close()                                              # prepare.py gone
        assert p.wait(timeout=20) == 130
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()


def test_exit_3_when_whisperx_does_not_load(skill_dir):
    """This interpreter has no whisperx: the proof and a transcription both exit with 3, the code prepare.py
    turns into "run /video-analysis setup (step 6 repairs it)"."""
    try:
        import whisperx  # noqa: F401
        pytest.skip("whisperx is installed in this interpreter")
    except ImportError:
        pass
    r = subprocess.run([sys.executable, "-B", str(skill_dir / "scripts" / "transcribe.py"), "--check", "--model", "tiny"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    assert r.returncode == 3 and "the WhisperX environment does not load" in r.stdout


# --- the Mac's GPU: MLX for Whisper, MPS for the alignment and the speakers --------------------------------
# Neither MLX nor PyTorch is here: stand-ins of their modules, enough for the code that calls them.

import contextlib  # noqa: E402
import types  # noqa: E402
import weakref  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from va import environment  # noqa: E402


@pytest.mark.parametrize("platform, mlx_whisper, mlx, model, wanted, expected", [
    ("darwin", "0.4.3", "0.32.5", "large-v3-turbo", "auto", "mlx"),
    ("darwin", "0.4.3", "0.32.5", "large-v3", "auto", "mlx"),
    ("darwin", "0.4.3", "0.32.5", "distil-large-v2", "auto", "cpu"),       # no MLX conversion of it
    ("darwin", "0.4.2", "0.32.5", "large-v3-turbo", "auto", "cpu"),        # another mlx-whisper than the setup's
    ("darwin", "0.4.3", "0.29.3", "large-v3-turbo", "auto", "cpu"),        # another mlx (as the status says)
    ("darwin", None, None, "large-v3-turbo", "auto", "cpu"),
    ("linux", "0.4.3", "0.32.5", "large-v3-turbo", "auto", "cpu"),
    ("darwin", "0.4.3", "0.32.5", "large-v3-turbo", "cpu", "cpu"),
    ("linux", None, None, "large-v3-turbo", "mlx", "mlx"),                 # asked for: obeyed (its failure is the run's)
])
def test_whisper_runs_on_the_apple_gpu_when_mlx_is_ready(monkeypatch, tmp_path, platform, mlx_whisper, mlx, model,
                                                         wanted, expected):
    torch = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False))
    monkeypatch.setattr(TX.sys, "platform", platform)
    monkeypatch.setattr(TX, "version_of", lambda dist: {"mlx-whisper": mlx_whisper, "mlx": mlx}.get(dist))
    monkeypatch.setattr(TX, "mlx_refused_path", lambda: str(tmp_path / "va-mlx-refused.json"))
    assert TX.pick_device(torch, wanted, model) == expected


def test_alignment_and_speakers_run_on_mps_cuda_or_the_cpu(monkeypatch):
    """--device, and --torch-device cpu: the alignment and the speakers on the CPU, wherever Whisper runs (the
    run transcript.py starts again after they crashed on the GPU)."""
    monkeypatch.delenv("VA_TRANSCRIBE_DEVICE", raising=False)      # --device's default would be cpu

    def args(*argv):
        return TX.build_parser().parse_args(list(argv))

    mac = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False),
                          backends=SimpleNamespace(mps=SimpleNamespace(is_available=lambda: True)))
    assert [TX.pick_torch_device(mac, args("--device", w)) for w in ("auto", "mlx", "cpu")] == ["mps", "mps", "cpu"]
    assert TX.pick_torch_device(mac, args("--torch-device", "cpu")) == "cpu"
    assert TX.pick_torch_device(mac, args("--torch-device", "auto")) == "mps"
    old = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False))        # no torch.backends at all
    assert TX.pick_torch_device(old, args()) == "cpu"
    nvidia = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: True, get_device_capability=lambda i=0: (8, 6)),
                             backends=SimpleNamespace(mps=SimpleNamespace(is_available=lambda: False)))
    assert TX.pick_torch_device(nvidia, args()) == "cuda"
    assert TX.pick_torch_device(nvidia, args("--device", "cuda", "--torch-device", "cpu")) == "cpu"


def test_the_device_of_every_run_from_the_environment(monkeypatch):
    """VA_TRANSCRIBE_DEVICE gives the --device of the runs prepare.py starts (cpu: no GPU at all); the
    status reads the same variable."""
    assert TX.DEVICE_ENV == environment.DEVICE_ENV == "VA_TRANSCRIBE_DEVICE"
    monkeypatch.setenv("VA_TRANSCRIBE_DEVICE", " CPU ")
    assert TX.default_device() == "cpu" and TX.build_parser().parse_args([]).device == "cpu"
    for other in ("metal", "mlx", "cuda"):        # cpu alone, as the setup's status reads it: else auto
        monkeypatch.setenv("VA_TRANSCRIBE_DEVICE", other)
        assert TX.default_device() == "auto" and environment.forced_device() is None
    monkeypatch.delenv("VA_TRANSCRIBE_DEVICE")
    assert TX.build_parser().parse_args([]).device == "auto"


@pytest.mark.parametrize("message", [
    "[METAL] Command buffer execution failed: Insufficient Memory (00000008:kIOGPUCommandBufferCallbackErrorOutOfMemory)",
    "[metal::malloc] Attempting to allocate 21474836480 bytes which is greater than the maximum allowed buffer size "
    "of 17179869184 bytes.",
    "MPS backend out of memory (MPS allocated: 17.50 GB, other allocations: 1.20 GB, max allowed: 18.13 GB).",
    "[malloc] Unable to allocate 1073741824 bytes.",          # MLX's, when Metal creates no buffer
])
def test_out_of_memory_on_the_apple_gpu(message):
    assert TX.is_oom(RuntimeError(message))


@pytest.fixture
def mlx(monkeypatch, tmp_path):
    """mlx, mlx_whisper and whisperx's VAD, as stand-ins: ``chunks`` is what the VAD finds (seconds: (start, end), or
    (start, end, turns) for a chunk of several turns), ``results`` what mlx_whisper.transcribe answers in turn (an
    exception is raised), ``probs`` the language probabilities of each 30-s piece, ``load_error`` what loading the
    weights raises; ``calls`` records the decoded lengths and options. The record of a proof that found MLX
    failing goes to ``refused`` (in tmp_path, not in this Python's folder)."""
    st = SimpleNamespace(chunks=[], results=[], probs=[], calls=[], mels=[], cleared=0, metal=True, vad_args=None,
                         load_error=None, refused=tmp_path / "env" / "va-mlx-refused.json")
    core = types.ModuleType("mlx.core")
    core.float16 = np.float16
    core.gpu, core.cpu = "gpu", "cpu"
    core.is_available = lambda device: st.metal if device == core.gpu else True     # opens the Metal device
    core.metal = SimpleNamespace(is_available=lambda: True)          # built with Metal: True even without a device
    core.device_info = lambda device=None: {"architecture": "applegpu_g16s", "device_name": "Apple M4 Pro"}

    def clear_cache():
        st.cleared += 1
    core.clear_cache = clear_cache
    pkg = types.ModuleType("mlx")
    pkg.core = core

    class Model:
        is_multilingual = True
        dims = SimpleNamespace(n_mels=128, n_text_ctx=448)

        def detect_language(self, mel):
            st.mels.append((mel.shape, mel.dtype))
            return None, st.probs.pop(0)

    class ModelHolder:
        model = model_path = None

        @classmethod
        def get_model(cls, path, dtype):
            if st.load_error is not None:
                raise st.load_error
            cls.model, cls.model_path = Model(), path
            return cls.model

    def transcribe(audio, **options):
        st.calls.append((len(audio), options))
        r = st.results.pop(0) if st.results else {"segments": [{"text": " hello "}]}
        if isinstance(r, Exception):
            raise r
        return r
    mw = types.ModuleType("mlx_whisper")
    mw.transcribe = transcribe
    mwt = types.ModuleType("mlx_whisper.transcribe")
    mwt.ModelHolder = ModelHolder
    audio = types.ModuleType("mlx_whisper.audio")
    audio.N_SAMPLES, audio.N_FRAMES = 30 * SR, 3000
    audio.log_mel_spectrogram = lambda a, n_mels, padding: np.zeros(((len(a) + padding) // 160, n_mels), np.float32)
    audio.pad_or_trim = lambda mel, length, axis: np.pad(mel, ((0, max(0, length - len(mel))), (0, 0)))[:length]

    class Pyannote:
        def __init__(self, device, token=None, vad_onset=None, vad_offset=None, chunk_size=None):
            st.vad_args = (device, token, vad_onset, vad_offset, chunk_size)

        def __call__(self, inputs):
            assert inputs["sample_rate"] == SR
            return len(inputs["waveform"])

        @staticmethod
        def preprocess_audio(a):
            return a

        @staticmethod
        def merge_chunks(scores, chunk_size, onset, offset):
            return [{"start": c[0], "end": c[1], "segments": list(c[2]) if len(c) > 2 else [(c[0], c[1])]}
                    for c in st.chunks]
    wx = types.ModuleType("whisperx")
    vads = types.ModuleType("whisperx.vads")
    vads.Pyannote = Pyannote
    wx.vads = vads
    for name, mod in {"mlx": pkg, "mlx.core": core, "mlx_whisper": mw, "mlx_whisper.transcribe": mwt,
                      "mlx_whisper.audio": audio, "whisperx": wx, "whisperx.vads": vads}.items():
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.setattr(TX, "mlx_model_path", lambda repo, weights: f"/hf/{repo}")
    monkeypatch.setattr(TX, "version_of", lambda dist: {"mlx-whisper": "0.4.3", "mlx": "0.32.5", "whisperx": "3.8.6"}.get(dist))
    st.refused.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(TX, "mlx_refused_path", lambda: str(st.refused))
    st.holder, st.whisperx = ModelHolder, wx
    return st


class Tensor:
    """Just enough of a torch tensor, over numpy."""

    def __init__(self, a, device="cpu"):
        self.a, self.device = np.asarray(a), device

    def to(self, device):
        return Tensor(self.a, device)

    def unsqueeze(self, i):
        return Tensor(np.expand_dims(self.a, i), self.device)

    def float(self):
        return Tensor(self.a.astype(np.float32), self.device)

    def cpu(self):
        return Tensor(self.a, "cpu")

    def __getitem__(self, i):
        return Tensor(self.a[i], self.device)

    @property
    def shape(self):
        return self.a.shape

    def argmax(self, dim):
        return Tensor(self.a.argmax(dim), self.device)

    def __eq__(self, other):
        return Tensor(self.a == other.a, self.device)

    def mean(self):
        return Tensor(self.a.mean(), self.device)

    def all(self):
        return Tensor(self.a.all(), self.device)

    def __float__(self):
        return float(self.a)

    def __bool__(self):
        return bool(self.a)


class FakeTorch:
    """torch on a Mac: MPS there, no CUDA; empty_cache calls are recorded."""

    def __init__(self, mps=True):
        self.emptied = []
        self.cuda = SimpleNamespace(is_available=lambda: False, empty_cache=lambda: self.emptied.append("cuda"))
        self.mps = SimpleNamespace(empty_cache=lambda: self.emptied.append("mps"))
        self.backends = SimpleNamespace(mps=SimpleNamespace(is_available=lambda: mps))
        self.__version__ = "2.8.0"

    @staticmethod
    def device(name):
        return f"torch.device({name})"

    @staticmethod
    def from_numpy(a):
        return Tensor(a)

    @staticmethod
    def inference_mode():
        return contextlib.nullcontext()

    @staticmethod
    def log_softmax(t, dim):
        a = t.a - t.a.max(axis=dim, keepdims=True)
        return Tensor(a - np.log(np.exp(a).sum(axis=dim, keepdims=True)), t.device)

    @staticmethod
    def isfinite(t):
        return Tensor(np.isfinite(t.a), t.device)

    def set_num_threads(self, n):
        pass


class Aligner:
    """A wav2vec2 stand-in: 50 frames a second over 32 characters; on MPS it answers ``on_mps`` of the CPU's
    logits. ``torchaudio``: it returns (emissions, lengths), as torchaudio's models do."""

    def __init__(self, on_mps=lambda x: x, torchaudio=False):
        self.device, self.on_mps, self.torchaudio, self.inputs = "cpu", on_mps, torchaudio, []

    def to(self, device):
        self.device = device
        return self

    def __call__(self, wave):
        assert wave.device == self.device
        self.inputs.append(wave.shape)
        n = wave.shape[-1] // 320
        logits = np.eye(32)[np.arange(n) % 32][None] * 5.0
        if self.device == "mps":
            logits = self.on_mps(logits)
        out = Tensor(logits, self.device)
        return (out, None) if self.torchaudio else SimpleNamespace(logits=out)


def test_mlx_decodes_each_speech_chunk_on_its_own(mlx):
    """As whisperx's pipeline: the VAD's chunks of up to 30 s, each decoded alone (no text carried over, no
    timestamps: the alignment times the words), a silent one dropped; out of memory: MLX's cache cleared and the
    chunk once more."""
    mlx.chunks = [(1.0, 4.0), (6.0, 9.5), (12.0, 13.0)]
    mlx.results = [{"segments": [{"text": " Hello, "}, {"text": "world."}]}, {"segments": []},
                   RuntimeError("[METAL] Command buffer execution failed: Insufficient Memory"),
                   {"segments": [{"text": "Again."}]}]
    asr = TX.MlxAsr(None, FakeTorch(), "large-v3-turbo", "auto", 4).load()
    assert (asr.device, asr.engine, asr.version, asr.gpu, asr.compute_type, asr.batch_size) == \
        ("mlx", "mlx-whisper", "0.4.3", "Apple M4 Pro", "float16", 1)
    assert mlx.holder.model_path == "/hf/mlx-community/whisper-large-v3-turbo"
    assert mlx.vad_args == ("torch.device(cpu)", None, 0.5, 0.363, 30)           # load_model's VAD, on the CPU
    pct = []
    res = asr.transcribe(np.zeros(20 * SR, np.float32), "pt", pct.append)
    assert res == {"language": "pt", "segments": [{"text": "Hello, world.", "start": 1.0, "end": 4.0},
                                                  {"text": "Again.", "start": 12.0, "end": 13.0}]}
    assert [n for n, _ in mlx.calls] == [3 * SR, int(3.5 * SR), SR, SR]
    assert mlx.calls[0][1] == {"path_or_hf_repo": "/hf/mlx-community/whisper-large-v3-turbo", "language": "pt",
                               "task": "transcribe", "verbose": None, "condition_on_previous_text": False,
                               "word_timestamps": False, "without_timestamps": True, "best_of": 5, "sample_len": 224}
    assert [round(p) for p in pct] == [33, 67, 100] and mlx.cleared == 2         # after the OOM, after the block
    asr.free()
    assert mlx.holder.model is None and asr.model is None


def test_mlx_clears_its_cache_along_a_long_block(mlx):
    """Chunks of every length leave MLX buffers of every shape: its cache is cleared every 20 chunks."""
    mlx.chunks = [(float(i), i + 0.5) for i in range(41)]
    asr = TX.MlxAsr(None, FakeTorch(), "small", "en", 4).load()
    asr.transcribe(np.zeros(45 * SR, np.float32), "en", lambda p: None)
    assert len(mlx.calls) == 41 and mlx.cleared == 3


def test_mlx_out_of_memory_twice_and_other_failures(mlx, capsys):
    """Out of memory again, MLX's cache emptied: exit 5, its ERROR line last in the log. Any other failure of the
    GPU (Metal's command buffer) is the run's own: it propagates, no exit 5 (a smaller batch fixes nothing)."""
    mlx.chunks = [(0.0, 2.0)]
    oom = RuntimeError("[metal::malloc] Attempting to allocate 21474836480 bytes")
    mlx.results = [oom, oom]
    asr = TX.MlxAsr(None, FakeTorch(), "large-v3", "en", 4).load()
    capsys.readouterr()
    with pytest.raises(SystemExit) as exc:
        asr.transcribe(np.zeros(3 * SR, np.float32), "en", lambda p: None)
    assert exc.value.code == 5
    assert capsys.readouterr().out.strip().splitlines()[-1].endswith(
        "ERROR: out of memory on the Apple GPU, even with MLX's cache cleared: [metal::malloc] Attempting to allocate "
        "21474836480 bytes")
    mlx.results = [RuntimeError("[METAL] Command buffer execution failed: Internal Error (0000000e:Internal Error)")]
    with pytest.raises(RuntimeError, match="Internal Error"):
        asr.transcribe(np.zeros(3 * SR, np.float32), "en", lambda p: None)
    mlx.results = [ValueError("a broken model")]
    with pytest.raises(ValueError, match="broken"):
        asr.transcribe(np.zeros(3 * SR, np.float32), "en", lambda p: None)
    calls, cleared = len(mlx.calls), mlx.cleared
    mlx.results = [MemoryError("Unable to allocate 2.00 GiB for an array with shape (1,) and data type float32")]
    with pytest.raises(MemoryError):                     # numpy's, the RAM: no retry with MLX's cache cleared
        asr.transcribe(np.zeros(3 * SR, np.float32), "en", lambda p: None)
    assert (len(mlx.calls), mlx.cleared) == (calls + 1, cleared)
    with pytest.raises(ValueError, match="distil-large-v2 has no MLX conversion"):
        TX.MlxAsr(None, FakeTorch(), "distil-large-v2", "en", 4)
    mlx.metal = False
    with pytest.raises(RuntimeError, match="MLX does not see the Metal GPU"):
        TX.MlxAsr(None, FakeTorch(), "large-v3", "en", 4).load()


def test_mlx_without_a_metal_device_fails_before_the_download(mlx, monkeypatch):
    """On a Mac without a Metal device (a virtual machine, a headless session) MLX still says it was built with
    Metal: the device itself is opened first, so such a Mac falls back before the model (1.6 GB) downloads."""
    fetched = []
    monkeypatch.setattr(TX, "mlx_model_path", lambda repo, weights: fetched.append(repo) or f"/hf/{repo}")
    mlx.metal = False
    with pytest.raises(RuntimeError, match="MLX does not see the Metal GPU"):
        TX.MlxAsr(None, FakeTorch(), "large-v3-turbo", "en", 4).load()
    assert fetched == [] and mlx.holder.model is None
    mlx.metal = True
    TX.MlxAsr(None, FakeTorch(), "large-v3-turbo", "en", 4).load()
    assert fetched == ["mlx-community/whisper-large-v3-turbo"]


def test_mlx_detects_the_language_over_the_turns_of_speech(mlx):
    """The VAD merges turns into chunks of up to 30 s, pauses included: the language is detected over the turns
    alone, joined (as faster-whisper joins Silero's), not over the pauses between them."""
    mlx.chunks = [(0.0, 30.0, [(0.0, 5.0), (20.0, 30.0)]), (40.0, 70.0)]
    asr = TX.MlxAsr(None, FakeTorch(), "large-v3-turbo", "auto", 4).load()
    window = np.arange(900 * SR, dtype=np.float32)
    seen = []
    asr._vote = lambda speech: seen.append(speech) or ("pt", 0.9)
    assert asr.detect(window) == ("pt", 0.9)
    speech = seen[0]
    assert len(speech) == 45 * SR                                  # 5 + 10 + 30 s: the 15 s pause left out
    assert (speech[5 * SR - 1], speech[5 * SR], speech[15 * SR]) == (5 * SR - 1, 20 * SR, 40 * SR)
    mlx.chunks = []                                                # no speech found: the window as it is
    asr.detect(window[: 10 * SR])
    assert len(seen[1]) == 10 * SR


def test_mlx_detects_the_language_over_speech(mlx):
    """faster-whisper's rule, on the GPU: the speech of the first 15 minutes in pieces of 30 s (up to 6); the
    first piece above 0.5 decides, else the language most pieces chose, with its best probability."""
    mlx.chunks = [(0.0, 50.0), (60.0, 200.0)]                     # 190 s of speech: the first 180 s
    asr = TX.MlxAsr(None, FakeTorch(), "large-v3-turbo", "auto", 4).load()
    window = np.zeros(900 * SR, np.float32)
    mlx.probs = [{"pt": 0.40, "es": 0.35}, {"es": 0.45}, {"pt": 0.42}, {"pt": 0.38}, {"gl": 0.30}, {"pt": 0.33}]
    assert asr.detect(window) == ("pt", 0.42)
    assert mlx.mels == [((3000, 128), np.float16)] * 6 and mlx.probs == []
    mlx.probs = [{"es": 0.20}, {"pt": 0.81}, {"es": 0.99}]
    assert asr.detect(window) == ("pt", 0.81) and len(mlx.probs) == 1
    mlx.probs = [{"en": 0.3}]
    assert asr.detect_first(window) == ("en", 0.3)                # the first 30 s: one piece
    asr.model.is_multilingual = False                             # an English-only model
    assert asr.detect(window) == asr.detect_first(window) == ("en", 1.0)


def cpu_whisper(mlx):
    """whisperx.load_model (faster-whisper), recording what it loads."""
    loaded = []

    def load_model(name, device, compute_type, language, threads):
        loaded.append((name, device, compute_type))
        return SimpleNamespace()
    mlx.whisperx.load_model = load_model
    return loaded


def test_mlx_that_does_not_load_transcribes_on_the_cpu(mlx, monkeypatch):
    """No Metal GPU, a model that does not download, a broken mlx: the run goes on with faster-whisper on the
    CPU and asr.json's warnings say why; with --device mlx the failure is the run's."""
    mlx.metal = False
    loaded = cpu_whisper(mlx)
    monkeypatch.setattr(TX, "pick_device", lambda torch, wanted, model=None: "mlx")
    args = SimpleNamespace(device="auto", model="large-v3-turbo", language="auto", threads=4, batch_size=None)
    notes = []
    asr = TX.load_asr(args, FakeTorch(), mlx.whisperx, notes)
    assert (asr.device, asr.engine, loaded) == ("cpu", None, [("large-v3-turbo", "cpu", "int8")])
    assert notes == ["transcribed on the CPU, not on the Apple GPU: Whisper did not run with MLX "
                     "(RuntimeError: MLX does not see the Metal GPU)"]
    args.device = "mlx"
    with pytest.raises(RuntimeError, match="Metal"):
        TX.load_asr(args, FakeTorch(), mlx.whisperx, [])


def test_mlx_that_loads_but_does_not_run_transcribes_on_the_cpu(mlx, monkeypatch):
    """Loading the weights runs nothing on the GPU: a GPU that fails would only show it at the first chunk, and
    the run would end with an error. The run decodes a second first (the setup's proof), and on the CPU when that
    fails, as the setup's proof does; MLX's memory is given back, also after a load that failed halfway."""
    loaded = cpu_whisper(mlx)
    monkeypatch.setattr(TX, "pick_device", lambda torch, wanted, model=None: "mlx")
    args = SimpleNamespace(device="auto", model="large-v3-turbo", language="pt", threads=4, batch_size=None)
    mlx.results = [RuntimeError("[METAL] Command buffer execution failed: Invalid Resource (00000009)")]
    notes = []
    asr = TX.load_asr(args, FakeTorch(), mlx.whisperx, notes)
    assert (asr.device, loaded) == ("cpu", [("large-v3-turbo", "cpu", "int8")])
    assert [n for n, _ in mlx.calls] == [SR] and mlx.calls[0][1]["temperature"] == 0.0    # the second of the proof
    assert notes == ["transcribed on the CPU, not on the Apple GPU: Whisper did not run with MLX (RuntimeError: "
                     "[METAL] Command buffer execution failed: Invalid Resource (00000009))"]
    assert mlx.holder.model is None and mlx.cleared >= 1                       # the GPU's model let go
    mlx.cleared, mlx.load_error = 0, RuntimeError("[metal::malloc] Attempting to allocate 1610612736 bytes")
    TX.load_asr(args, FakeTorch(), mlx.whisperx, [])
    assert mlx.cleared >= 1                                    # weights loaded halfway: MLX's cache emptied all the same
    mlx.load_error, mlx.results = None, []
    asr = TX.load_asr(args, FakeTorch(), mlx.whisperx, [])
    assert asr.device == "mlx" and len(mlx.calls) == 2         # the GPU answers: the run stays there


def oom_metal():
    """Metal's out of memory, as MLX raises it: a new exception each time (one raised keeps its traceback, and
    with it the frames of the attempt that raised it)."""
    return RuntimeError("[METAL] Command buffer execution failed: Insufficient Memory "
                        "(00000008:kIOGPUCommandBufferCallbackErrorOutOfMemory)")


def test_mlx_out_of_memory_in_the_proof_is_a_reason_it_does_not_run(mlx, monkeypatch, capsys):
    """Out of memory twice in the second that proves MLX: not the end of the setup (exit 5 is a chunk's), one more
    reason MLX does not run here. The setup's proof records it and proves the CPU's model; a run's falls back to
    the CPU."""
    loaded = cpu_whisper(mlx)
    monkeypatch.setattr(TX, "load_libs", lambda: (FakeTorch(), mlx.whisperx))
    monkeypatch.setattr(TX, "mlx_ready", lambda model=None, again=False: again)
    monkeypatch.delenv("VA_TRANSCRIBE_DEVICE", raising=False)
    mlx.results = [oom_metal(), oom_metal()]
    assert TX.check(TX.build_parser().parse_args(["--check", "--model", "large-v3-turbo"])) == 0
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert (out["ok"], out["device"], out["model_ok"]) == (True, "cpu", True)
    assert loaded == [("large-v3-turbo", "cpu", "int8")]
    assert out["gpu"] is None             # the chip MLX loaded on (Apple M4 Pro): Whisper does not run there
    assert out["mlx_error"].startswith("MlxOutOfMemory: out of memory on the Apple GPU, even with MLX's cache cleared: "
                                       "[METAL] Command buffer execution failed: Insufficient Memory")
    assert json.loads(mlx.refused.read_text(encoding="utf-8"))["error"] == out["mlx_error"]
    mlx.results = [oom_metal(), oom_metal()]
    monkeypatch.setattr(TX, "pick_device", lambda torch, wanted, model=None: "mlx")
    notes = []
    args = SimpleNamespace(device="auto", model="large-v3-turbo", language="pt", threads=4, batch_size=None)
    assert TX.load_asr(args, FakeTorch(), mlx.whisperx, notes).device == "cpu"
    assert notes[0].startswith("transcribed on the CPU, not on the Apple GPU: Whisper did not run with MLX "
                               "(MlxOutOfMemory: out of memory on the Apple GPU")


def test_mlx_empties_its_cache_once_the_failed_attempt_lets_it_go(mlx, monkeypatch):
    """As on MPS: until the except block ends, the traceback's frames hold the failed attempt's arrays, and MLX's
    cache emptied then would hand nothing back. decode's second try, and load_asr's fall back to the CPU, empty
    it once they are let go."""
    probes, alive = [], []
    core = sys.modules["mlx.core"]
    monkeypatch.setattr(core, "clear_cache", lambda: alive.append(any(p() is not None for p in probes)))
    failures = []

    def transcribe(audio, **options):
        held = Held()
        probes.append(weakref.ref(held))
        if failures:
            raise failures.pop(0)
        return {"segments": [{"text": "ok"}]}
    monkeypatch.setattr(sys.modules["mlx_whisper"], "transcribe", transcribe)
    mlx.chunks = [(0.0, 2.0)]
    asr = TX.MlxAsr(None, FakeTorch(), "large-v3-turbo", "en", 4).load()
    alive.clear()
    failures.append(oom_metal())
    assert asr.transcribe(np.zeros(3 * SR, np.float32), "en", lambda p: None)["segments"][0]["text"] == "ok"
    assert (len(probes), alive) == (2, [False, False])     # the second try's, and the block's end
    cpu_whisper(mlx)
    monkeypatch.setattr(TX, "pick_device", lambda torch, wanted, model=None: "mlx")
    args = SimpleNamespace(device="auto", model="large-v3-turbo", language="pt", threads=4, batch_size=None)
    alive.clear()
    failures.append(RuntimeError("[METAL] Command buffer execution failed: Internal Error (0000000e)"))
    assert TX.load_asr(args, FakeTorch(), mlx.whisperx, []).device == "cpu"
    assert alive[-1] is False                               # the proof that failed, let go before the cache emptied


SEGS = [{"text": "Oi.", "start": 0.5, "end": 1.2}, {"text": "Bom dia a todos.", "start": 2.0, "end": 40.0}]


@pytest.mark.parametrize("on_mps, agrees", [
    (lambda x: x, True),
    (lambda x: x + np.random.default_rng(0).normal(0.0, 1e-3, x.shape), True),     # float noise: the same characters
    (lambda x: np.roll(x, 1, axis=-1), False),                                       # other characters
    (lambda x: np.where(np.arange(x.shape[1])[None, :, None] == 3, np.nan, x), False),   # one frame NaN
    (lambda x: x[:, :-1], False),                                                    # another number of frames
])
def test_alignment_stays_on_the_apple_gpu_only_when_it_answers_as_the_cpu(on_mps, agrees):
    torch, model = FakeTorch(), Aligner(on_mps)
    assert TX.mps_agrees(torch, model, {"type": "huggingface"}, np.zeros(60 * SR, np.float32), SEGS) is agrees
    assert model.inputs == [(1, 30 * SR)] * 2              # the first segment of 2 s or more, up to 30 s: on both
    assert model.device == ("mps" if agrees else "cpu") and torch.emptied == ([] if agrees else ["mps"])


def test_alignment_on_the_apple_gpu_that_fails_or_has_no_speech_stays_on_the_cpu():
    def broken(x):
        raise RuntimeError("The operator 'aten::_ctc_loss' is not currently implemented for the MPS device")
    torch, model = FakeTorch(), Aligner(broken, torchaudio=True)
    assert TX.mps_agrees(torch, model, {"type": "torchaudio"}, np.zeros(5 * SR, np.float32), [{"start": 0.0, "end": 3.0}]) is False
    assert model.device == "cpu" and torch.emptied == ["mps"] and model.inputs == [(1, 3 * SR)] * 2
    assert TX.mps_agrees(torch, Aligner(torchaudio=True), {"type": "torchaudio"}, np.zeros(5 * SR, np.float32),
                         [{"start": 0.2, "end": 1.0}]) is True                 # torchaudio's (emissions, lengths)
    longest = Aligner()                                    # none of 2 s: the longest, on both
    pieces = [{"start": 0.0, "end": 0.3}, {"start": 1.0, "end": 2.5}, {"text": "x"}, {"start": 3.0, "end": 3.5}]
    assert TX.mps_agrees(torch, longest, {}, np.zeros(5 * SR, np.float32), pieces) is True
    assert longest.inputs == [(1, int(1.5 * SR))] * 2 and longest.device == "mps"
    torch = FakeTorch()                                    # nothing to compare: the CPU, and MPS not even tried
    for segs in ([{"text": "x"}], [{"start": 0.95, "end": 0.99}], []):
        idle = Aligner()
        assert TX.mps_agrees(torch, idle, {}, np.zeros(SR, np.float32), segs) is None
        assert idle.inputs == [] and idle.device != "mps" and torch.emptied == []
    assert TX.mps_runs(torch, Aligner(), {"type": "huggingface"}) is True
    nan = Aligner(lambda x: x * np.nan)
    assert TX.mps_runs(torch, nan, {"type": "huggingface"}) is False and nan.device == "cpu"


class AlignWhisperx:
    """whisperx.load_align_model and whisperx.align, recording the devices; ``fail_on``: devices where align
    fails; ``old``: a whisperx without progress_callback."""

    def __init__(self, fail_on=(), old=False):
        self.loaded, self.ran, self.fail_on, self.old, self.model = [], [], set(fail_on), old, Aligner()

    def load_align_model(self, language_code, device):
        self.loaded.append((language_code, device))
        self.model.device = device
        return self.model, {"type": "huggingface", "language": language_code}

    def align(self, segments, model, meta, audio, device, return_char_alignments=False, **kw):
        if self.old and "progress_callback" in kw:
            raise TypeError("align() got an unexpected keyword argument 'progress_callback'")
        self.ran.append(device)
        if device in self.fail_on:
            raise RuntimeError(f"{device}: broken")
        if "progress_callback" in kw:
            kw["progress_callback"](50.0)
        return {"segments": segments}


def test_word_alignment_on_the_apple_gpu(monkeypatch):
    torch, seen = FakeTorch(), []
    progress = lambda phase, done_s, force=False: seen.append((phase, done_s))    # noqa: E731
    audio = np.zeros(10 * SR, np.float32)
    monkeypatch.setattr(TX, "mps_agrees", lambda torch, model, meta, audio, segs: bool(model.to("mps")))
    wx = AlignWhisperx()
    assert TX.align_words(wx, torch, SEGS, "pt", audio, "mps", 10.0, progress) == ({"segments": SEGS}, "mps")
    assert (wx.loaded, wx.ran, seen) == ([("pt", "cpu")], ["mps"], [("align", 5.0)])   # loaded on the CPU, run on MPS
    wx, torch = AlignWhisperx(fail_on={"mps"}), FakeTorch()                    # fails there: again, on the CPU
    assert TX.align_words(wx, torch, SEGS, "pt", audio, "mps", 10.0, progress)[1] == "cpu"
    assert wx.ran == ["mps", "cpu"] and wx.model.device == "cpu"
    assert torch.emptied == ["mps"]       # before the CPU's attempt; not after it: nothing touches the GPU once left
    monkeypatch.setattr(TX, "mps_agrees", lambda *a: False)                    # answers otherwise: the CPU at once
    wx = AlignWhisperx()
    assert TX.align_words(wx, torch, SEGS, "pt", audio, "mps", 10.0, progress)[1] == "cpu" and wx.ran == ["cpu"]
    wx = AlignWhisperx(fail_on={"cuda"})                                       # CUDA: a failure is the alignment's
    with pytest.raises(RuntimeError, match="cuda: broken"):
        TX.align_words(wx, torch, SEGS, "pt", audio, "cuda", 10.0, progress)
    assert (wx.loaded, wx.ran) == ([("pt", "cuda")], ["cuda"])
    wx = AlignWhisperx(old=True)
    assert TX.align_words(wx, torch, SEGS, "pt", audio, "cpu", 10.0, progress)[1] == "cpu" and wx.ran == ["cpu"]


class Turns:
    """pyannote's turns as whisperx returns them (a DataFrame)."""

    def __init__(self, rows):
        self.rows = rows

    def __getitem__(self, columns):
        return self

    def itertuples(self, index=False):
        return iter(self.rows)


def test_speakers_on_the_apple_gpu_fall_back_to_the_cpu(monkeypatch):
    """pyannote on MPS that fails: the speakers again, on the CPU, and diar-<d8>.json says where they came from.
    A failure of access is not retried (the CPU would fail the same), nor one on CUDA."""
    tried = []

    def pipeline(args, dev):
        tried.append(dev)

        def run(audio, **kw):
            if dev != "cpu":
                raise RuntimeError(f"{dev}: unsupported operation")
            return Turns([(3.0, 4.0, "SPEAKER_01"), (0.5, 2.5, "SPEAKER_00")])
        return run
    monkeypatch.setattr(TX, "token_present", lambda: True)
    monkeypatch.setattr(TX, "diarization_pipeline", pipeline)
    args = SimpleNamespace(diar_key="d", speakers="2", diarize_model="pyannote/x", min_speakers=2, max_speakers=2)
    audio, progress = np.zeros(SR, np.float32), (lambda *a, **k: None)
    doc = TX.run_diarization(args, FakeTorch(), audio, "mps", progress)
    assert tried == ["mps", "cpu"]
    assert (doc["diarized"], doc["reason"], doc["device"], doc["speakers_found"]) == (True, None, "cpu", 2)
    assert doc["turns"] == [[0.5, 2.5, "SPEAKER_00"], [3.0, 4.0, "SPEAKER_01"]]
    tried.clear()
    doc = TX.run_diarization(args, FakeTorch(), audio, "cuda", progress)
    assert tried == ["cuda"] and doc["diarized"] is False and doc["reason"].startswith("error: RuntimeError: cuda")

    def gated(args, dev):
        tried.append(dev)
        raise GatedRepoError("Access to model pyannote/x is restricted")
    tried.clear()
    monkeypatch.setattr(TX, "diarization_pipeline", gated)
    doc = TX.run_diarization(args, FakeTorch(), audio, "mps", progress)
    assert tried == ["mps"] and (doc["diarized"], doc["reason"]) == (False, "no_access") and "device" not in doc


class Held:
    """What a failed attempt leaves in its traceback's frames: the GPU's tensors."""


def probing_torch():
    """FakeTorch whose MPS empty_cache records whether anything probed is still alive then."""
    torch, probes, alive = FakeTorch(), [], []
    torch.mps = SimpleNamespace(empty_cache=lambda: alive.append(any(p() is not None for p in probes)))
    return torch, probes, alive


def test_the_apple_gpus_memory_is_emptied_once_the_failed_attempt_lets_it_go(monkeypatch):
    """A failure on MPS: until its except block ends, the traceback's frames hold that attempt's tensors (and
    pyannote's pipeline, the variable that held it), and empty_cache could hand nothing back. Both retries on the
    CPU empty the cache once they are let go."""
    torch, probes, alive = probing_torch()

    class Failing(AlignWhisperx):
        def align(self, segments, model, meta, audio, device, return_char_alignments=False, **kw):
            held = Held()
            probes.append(weakref.ref(held))
            if device == "mps":
                raise RuntimeError("mps: Insufficient Memory")
            return {"segments": segments}
    monkeypatch.setattr(TX, "mps_agrees", lambda torch, model, meta, audio, segs: bool(model.to("mps")))
    audio = np.zeros(10 * SR, np.float32)
    assert TX.align_words(Failing(), torch, SEGS, "pt", audio, "mps", 10.0, lambda *a, **k: None)[1] == "cpu"
    assert alive == [False]                        # before the CPU's attempt

    torch, probes, alive = probing_torch()

    class Pipeline:
        def __init__(self, dev):
            self.dev = dev
            probes.append(weakref.ref(self))

        def __call__(self, audio, **kw):
            held = Held()
            probes.append(weakref.ref(held))
            if self.dev == "mps":
                raise RuntimeError("mps: Insufficient Memory")
            return Turns([(0.5, 2.5, "SPEAKER_00")])
    monkeypatch.setattr(TX, "token_present", lambda: True)
    monkeypatch.setattr(TX, "diarization_pipeline", lambda args, dev: Pipeline(dev))
    args = SimpleNamespace(diar_key="d", speakers="2", diarize_model="pyannote/x", min_speakers=2, max_speakers=2)
    doc = TX.run_diarization(args, torch, audio, "mps", lambda *a, **k: None)
    assert (doc["diarized"], doc["device"], alive) == (True, "cpu", [False])


@pytest.mark.parametrize("agrees, fail_on, reused, aligned_on, expected", [
    (True, (), False, "mps", "mps"),
    (False, (), False, "cpu", "cpu"),
    (False, (), True, "cpu", "cpu"),
    (False, ("cpu",), False, None, "cpu"),              # MPS refused, then the CPU's alignment failed too
    (True, ("mps", "cpu"), False, None, "cpu"),         # failed on MPS, then on the CPU
])
def test_speakers_on_the_cpu_when_the_apple_gpu_failed_the_alignment(mlx, monkeypatch, tmp_path, agrees, fail_on,
                                                                     reused, aligned_on, expected):
    """No answer of pyannote's can be checked against the CPU's: on a Mac whose GPU failed the alignment or gave
    it unlike the CPU (asr.json's mps_refused), the speakers run on the CPU, also when asr.json is reused, and also
    when the alignment then failed on the CPU too."""
    wx = mlx.whisperx
    wx.load_audio = lambda path: np.zeros(20 * SR, np.float32)
    aligner = AlignWhisperx(fail_on=fail_on)
    wx.load_align_model, wx.align = aligner.load_align_model, aligner.align
    monkeypatch.setattr(TX, "load_libs", lambda: (FakeTorch(), wx))
    monkeypatch.setattr(TX, "mlx_ready", lambda model=None, again=False: True)
    monkeypatch.setattr(TX, "mps_agrees", lambda torch, model, meta, audio, segs: agrees and bool(model.to("mps")))
    monkeypatch.delenv("VA_TRANSCRIBE_DEVICE", raising=False)
    seen = []

    def diarization(args, torch, audio, device, progress, mark=None):
        seen.append(device)
        return {"schema": TX.SCHEMA_DIAR, "complete": True, "diarized": False, "reason": "no_token", "turns": []}
    monkeypatch.setattr(TX, "run_diarization", diarization)
    mlx.chunks = [(1.0, 4.0)]
    video, asr_path = tmp_path / "v.mp4", tmp_path / "asr.json"
    video.write_bytes(b"")
    if reused:
        asr_path.write_text(json.dumps({"schema": TX.SCHEMA_ASR, "complete": True, "model": "large-v3-turbo",
                                        "language_requested": "pt", "language": "pt", "device": "mlx",
                                        "align_device": "cpu", "mps_refused": True, "segments": []}), encoding="utf-8")
    assert TX.main([str(video), "--work", str(tmp_path), "--asr-out", str(asr_path), "--model", "large-v3-turbo",
                    "--language", "pt", "--diar-out", str(tmp_path / "diar.json"), "--diar-key", "d"]) == 0
    doc = json.loads(asr_path.read_text(encoding="utf-8"))
    assert (doc.get("align_device"), doc.get("mps_refused"), seen) == \
        (aligned_on, None if expected == "mps" else True, [expected])
    assert doc.get("aligned", True) is (aligned_on is not None)
    assert (mlx.calls == []) is reused                             # reused: nothing transcribed again


@pytest.mark.parametrize("metal", [True, False])
def test_the_setups_proof_on_a_mac(mlx, monkeypatch, capsys, metal):
    """--check on Apple silicon: Whisper decodes a second on the GPU with MLX, the aligner runs on MPS, pyannote
    loads there or on the CPU. Without MLX, the proof is the CPU's model (downloaded then) and mlx_error says why."""
    mlx.metal = metal
    wx = mlx.whisperx
    aligner = AlignWhisperx()
    wx.load_align_model = aligner.load_align_model
    wx.load_model = lambda name, device, compute_type, language, threads: SimpleNamespace()
    monkeypatch.setattr(TX, "load_libs", lambda: (FakeTorch(), wx))
    monkeypatch.setattr(TX, "mlx_ready", lambda model=None, again=False: again)   # the setup's mlx-whisper, refused before
    monkeypatch.setattr(TX, "token_present", lambda: True)

    def pipeline(args, dev):
        if dev == "mps":
            raise RuntimeError("MPS does not support float64")
        return object()
    monkeypatch.setattr(TX, "diarization_pipeline", pipeline)
    monkeypatch.delenv("VA_TRANSCRIBE_DEVICE", raising=False)
    mlx.refused.write_text(json.dumps({"error": "an older failure", "mlx_whisper": "0.4.3", "mlx": "0.32.5"}),
                           encoding="utf-8")
    args = TX.build_parser().parse_args(["--check", "--model", "large-v3-turbo", "--align", "pt", "--diarize"])
    assert TX.check(args) == 0
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert (out["ok"], out["model_ok"], out["mlx_whisper"], out["torch_device"]) == (True, True, "0.4.3", "mps")
    assert (out["align"], out["align_device"], out["diarization"], out["diarization_device"]) == \
        ({"pt": "ok"}, "mps", "ok", "cpu")
    assert aligner.loaded == [("pt", "cpu")]                       # loaded on the CPU, then tried on MPS
    assert out["mlx_broken"] is False                              # no package's fault, either way
    if metal:
        assert (out["device"], out["gpu"], out["mlx_error"]) == ("mlx", "Apple M4 Pro", None)
        assert mlx.calls[0][1]["temperature"] == 0.0 and mlx.holder.model is None
        assert not mlx.refused.exists()                            # MLX works: the record of a failure goes
    else:
        assert (out["device"], out["gpu"], out["mlx_error"]) == ("cpu", None, "RuntimeError: MLX does not see the Metal GPU")
        saved = json.loads(mlx.refused.read_text(encoding="utf-8"))
        assert {k: saved[k] for k in ("error", "mlx_whisper", "mlx")} == \
            {"error": "RuntimeError: MLX does not see the Metal GPU", "mlx_whisper": "0.4.3", "mlx": "0.32.5"}
        assert environment.mlx_refused(mlx.refused.parent, {"mlx-whisper": "0.4.3", "mlx": "0.32.5"}) == saved["error"]


def test_the_proof_does_not_take_a_failed_download_for_a_gpu_that_fails(mlx, monkeypatch, capsys):
    """The MLX model that does not download is the network's failure, as on the CPU: exit 4 (the setup says a
    download failed and resumes it), no CPU model downloaded in its place, and MLX is not recorded as failing."""
    def offline(repo, weights):
        raise TX.ModelDownloadError(f"{repo} did not download (LocalEntryNotFoundError: connection reset)")
    monkeypatch.setattr(TX, "mlx_model_path", offline)
    loaded = cpu_whisper(mlx)
    monkeypatch.setattr(TX, "load_libs", lambda: (FakeTorch(), mlx.whisperx))
    monkeypatch.setattr(TX, "pick_device", lambda torch, wanted, model=None, again=False: "mlx")
    mlx.refused.write_text(json.dumps({"error": "an older failure", "mlx_whisper": "0.4.3", "mlx": "0.32.5"}),
                           encoding="utf-8")
    args = TX.build_parser().parse_args(["--check", "--model", "large-v3-turbo"])
    assert TX.check(args) == 4
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert (out["ok"], out["model_ok"], out["mlx_error"], loaded) == (False, False, None, [])
    assert out["error"] == ("large-v3-turbo: ModelDownloadError: mlx-community/whisper-large-v3-turbo did not download "
                            "(LocalEntryNotFoundError: connection reset)")
    assert "an older failure" in mlx.refused.read_text(encoding="utf-8")       # left as it was


def test_the_proof_with_device_mlx_fails_instead_of_proving_the_cpu(mlx, monkeypatch, capsys):
    """--device mlx asked for MLX: as a run does, the proof fails with it (exit 1) instead of proving the CPU."""
    mlx.metal = False
    loaded = cpu_whisper(mlx)
    monkeypatch.setattr(TX, "load_libs", lambda: (FakeTorch(), mlx.whisperx))
    args = TX.build_parser().parse_args(["--check", "--model", "large-v3-turbo", "--device", "mlx"])
    assert TX.check(args) == 1
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert (out["ok"], out["device"], out["model_ok"], loaded) == (False, "mlx", False, [])
    assert out["error"] == ("large-v3-turbo does not run on the Apple GPU with MLX: RuntimeError: MLX does not see "
                            "the Metal GPU")
    mlx.refused.unlink()
    mlx.metal = True
    args = TX.build_parser().parse_args(["--check", "--model", "distil-large-v2", "--device", "mlx"])
    assert TX.check(args) == 1           # a model MLX has no conversion of: the model's failure, not the GPU's
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert (out["ok"], out["model_ok"], out["mlx_error"], loaded) == (False, False, None, [])
    assert out["error"].startswith("NoMlxConversion: distil-large-v2 has no MLX conversion")
    assert not mlx.refused.exists()                  # nothing recorded: the models it has keep MLX


def test_runs_follow_the_proof_that_found_mlx_failing(mlx, monkeypatch):
    """After a proof that found MLX failing, auto transcribes on the CPU from the start (as the setup's status
    says), while mlx-whisper and mlx keep the versions the proof tried; the proof itself tries MLX again."""
    torch = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False))
    monkeypatch.setattr(TX.sys, "platform", "darwin")
    assert TX.mlx_refused() is None and TX.pick_device(torch, "auto", "large-v3-turbo") == "mlx"
    TX.remember_mlx_refused("RuntimeError: MLX does not see the Metal GPU")
    assert TX.mlx_refused() == "RuntimeError: MLX does not see the Metal GPU"
    assert TX.pick_device(torch, "auto", "large-v3-turbo") == "cpu"
    assert TX.pick_device(torch, "auto", "large-v3-turbo", again=True) == "mlx"     # the setup's proof
    assert TX.pick_device(torch, "mlx", "large-v3-turbo") == "mlx"                  # asked for by hand
    monkeypatch.setattr(TX, "version_of", lambda dist: {"mlx-whisper": "0.4.3", "mlx": "0.33.0"}.get(dist))
    assert TX.mlx_refused() is None                                # mlx changed since: MLX again
    TX.forget_mlx_refused()
    TX.forget_mlx_refused()                                        # already gone: nothing to do
    assert not mlx.refused.exists()


def test_a_run_kept_on_the_cpu_by_the_setups_proof_says_why(mlx, monkeypatch):
    """After a proof that found MLX failing, the run transcribes on the CPU from the start, and asr.json's warnings
    (the video's) say why, as when MLX fails in the run itself; with --device cpu, nothing to say."""
    loaded = cpu_whisper(mlx)
    monkeypatch.setattr(TX.sys, "platform", "darwin")
    TX.remember_mlx_refused("RuntimeError: MLX does not see the Metal GPU")
    args = SimpleNamespace(device="auto", model="large-v3-turbo", language="pt", threads=4, batch_size=None)
    notes = []
    assert TX.load_asr(args, FakeTorch(), mlx.whisperx, notes).device == "cpu" and mlx.calls == []
    assert notes == ["transcribed on the CPU, not on the Apple GPU: the setup's proof had found Whisper failing "
                     "with MLX (RuntimeError: MLX does not see the Metal GPU)"]
    args.device, notes = "cpu", []
    assert TX.load_asr(args, FakeTorch(), mlx.whisperx, notes).device == "cpu" and notes == []
    args.device, args.model = "auto", "distil-large-v2"          # a model MLX has none of: the CPU in any case
    assert TX.load_asr(args, FakeTorch(), mlx.whisperx, notes).device == "cpu" and notes == []
    assert [m for m, _, _ in loaded] == ["large-v3-turbo", "large-v3-turbo", "distil-large-v2"]


def test_the_mlx_model_that_does_not_download(monkeypatch, tmp_path):
    """mlx_model_path: the cache first, offline; then the Hub. A download that fails, or a snapshot without the
    files (the Hub's client answers offline with what the cache has), is a ModelDownloadError."""
    snap = tmp_path / "snap"
    snap.mkdir()
    calls = []

    def snapshot_download(repo, allow_patterns, local_files_only=False):
        calls.append(local_files_only)
        if not local_files_only and fail:
            raise OSError("connection reset")
        return str(snap)
    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(snapshot_download=snapshot_download))
    fail = True
    with pytest.raises(TX.ModelDownloadError, match=r"mlx-community/x did not download \(OSError: connection reset\)"):
        TX.mlx_model_path("mlx-community/x", "weights.npz")
    fail = False
    with pytest.raises(TX.ModelDownloadError, match=r"\(config.json, weights.npz missing\)"):
        TX.mlx_model_path("mlx-community/x", "weights.npz")
    (snap / "config.json").write_text("{}", encoding="utf-8")
    (snap / "weights.npz").write_bytes(b"")
    calls.clear()
    assert TX.mlx_model_path("mlx-community/x", "weights.npz") == str(snap) and calls == [True]   # from the cache


def test_a_run_on_the_apple_gpu(mlx, monkeypatch, tmp_path):
    """A whole run with MLX: asr.json records the engine, its version, the chip and where the words were aligned;
    a block's checkpoint is reused by the same engine only (one written by faster-whisper is decoded again)."""
    wx = mlx.whisperx
    wx.load_audio = lambda path: np.zeros(20 * SR, np.float32)
    aligner = AlignWhisperx()
    wx.load_align_model, wx.align = aligner.load_align_model, aligner.align
    monkeypatch.setattr(TX, "load_libs", lambda: (FakeTorch(), wx))
    monkeypatch.setattr(TX, "mlx_ready", lambda model=None, again=False: True)
    monkeypatch.setattr(TX, "mps_agrees", lambda torch, model, meta, audio, segs: bool(model.to("mps")))
    monkeypatch.delenv("VA_TRANSCRIBE_DEVICE", raising=False)
    mlx.chunks = [(1.0, 4.0)]
    video, asr_path = tmp_path / "v.mp4", tmp_path / "asr.json"
    video.write_bytes(b"")
    argv = [str(video), "--work", str(tmp_path), "--asr-out", str(asr_path), "--model", "large-v3-turbo", "--language", "pt"]
    assert TX.main(argv) == 0
    assert [n for n, _ in mlx.calls] == [SR, 3 * SR]                # the second that proves the GPU, then the speech
    doc = json.loads(asr_path.read_text(encoding="utf-8"))
    assert {k: doc[k] for k in ("device", "compute_type", "batch_size", "engine", "engine_version", "gpu", "align_device",
                                "aligned", "warnings")} == \
        {"device": "mlx", "compute_type": "float16", "batch_size": 1, "engine": "mlx-whisper", "engine_version": "0.4.3",
         "gpu": "Apple M4 Pro", "align_device": "mps", "aligned": True, "warnings": []}
    assert doc["segments"] == [{"text": "hello", "start": 1.0, "end": 4.0}]
    assert not (tmp_path / "partial" / "gpu.json").exists()          # nothing left on a GPU once the run ends
    part = tmp_path / "partial" / "chunk_000.json"
    saved = json.loads(part.read_text(encoding="utf-8"))
    assert saved["header"]["engine"] == "mlx-whisper 0.4.3"
    asr_path.unlink()
    mlx.calls.clear()
    assert TX.main(argv) == 0 and [n for n, _ in mlx.calls] == [SR]   # the same engine: the block from the checkpoint
    del saved["header"]["engine"]                                    # a block faster-whisper decoded
    part.write_text(json.dumps(saved), encoding="utf-8")
    asr_path.unlink()
    mlx.calls.clear()
    assert TX.main(argv) == 0 and [n for n, _ in mlx.calls] == [SR, 3 * SR]


def test_a_run_where_mlx_does_not_run_says_why(mlx, monkeypatch, tmp_path):
    """MLX that does not run on this Mac: the run is faster-whisper's on the CPU, and asr.json's warnings (which
    the video's warnings repeat) say why."""
    wx = mlx.whisperx
    wx.load_audio = lambda path: np.zeros(20 * SR, np.float32)
    aligner = AlignWhisperx()
    wx.load_align_model, wx.align = aligner.load_align_model, aligner.align
    loaded = []

    def load_model(name, device, compute_type, language, threads):
        loaded.append((name, device, compute_type))
        return SimpleNamespace(transcribe=lambda audio, batch_size, language, progress_callback=None:
                               {"segments": [{"text": "olá", "start": 1.0, "end": 4.0}], "language": language})
    wx.load_model = load_model
    monkeypatch.setattr(TX, "load_libs", lambda: (FakeTorch(), wx))
    monkeypatch.setattr(TX, "mlx_ready", lambda model=None, again=False: True)
    monkeypatch.setattr(TX, "mps_agrees", lambda torch, model, meta, audio, segs: bool(model.to("mps")))
    monkeypatch.delenv("VA_TRANSCRIBE_DEVICE", raising=False)
    mlx.results = [RuntimeError("[METAL] Command buffer execution failed: Internal Error (0000000e)")]
    video, asr_path = tmp_path / "v.mp4", tmp_path / "asr.json"
    video.write_bytes(b"")
    assert TX.main([str(video), "--work", str(tmp_path), "--asr-out", str(asr_path), "--model", "large-v3-turbo",
                    "--language", "pt"]) == 0
    doc = json.loads(asr_path.read_text(encoding="utf-8"))
    assert {k: doc.get(k) for k in ("device", "compute_type", "engine", "align_device", "segments")} == \
        {"device": "cpu", "compute_type": "int8", "engine": None, "align_device": "mps",
         "segments": [{"text": "olá", "start": 1.0, "end": 4.0}]}
    assert loaded == [("large-v3-turbo", "cpu", "int8")]
    assert doc["warnings"] == ["transcribed on the CPU, not on the Apple GPU: Whisper did not run with MLX (RuntimeError: "
                               "[METAL] Command buffer execution failed: Internal Error (0000000e))"]
    saved = json.loads((tmp_path / "partial" / "chunk_000.json").read_text(encoding="utf-8"))
    assert "engine" not in saved["header"]                         # faster-whisper's block, as before MLX


def test_a_run_marks_the_part_on_the_gpu(mlx, monkeypatch, tmp_path):
    """partial/gpu.json names the part of the run on a GPU while it runs (Whisper on MLX; the alignment and the
    speakers on MPS) and goes when it ends: a crash in the GPU's code kills the process and leaves it, and
    transcript.py runs that part again on the CPU. --torch-device cpu: the alignment and the speakers on the CPU,
    Whisper still on MLX (its blocks from their checkpoints); the CPU's Whisper, after MLX failed, marks nothing."""
    mark, seen = tmp_path / "partial" / "gpu.json", []

    def look(what):
        seen.append((what, json.loads(mark.read_text(encoding="utf-8")) if mark.exists() else None))
    wx = mlx.whisperx
    wx.load_audio = lambda path: np.zeros(20 * SR, np.float32)
    aligner = AlignWhisperx()
    wx.load_align_model = aligner.load_align_model

    def align(*a, **k):
        look("align")
        return aligner.align(*a, **k)
    wx.align = align

    def transcribe(audio, **options):
        look("whisper")
        return {"segments": [{"text": "hello"}]}
    monkeypatch.setattr(sys.modules["mlx_whisper"], "transcribe", transcribe)

    def diarization(args, torch, audio, device, progress, mark=None):
        look("speakers")
        return {"schema": TX.SCHEMA_DIAR, "complete": True, "diarized": False, "reason": "no_token", "turns": []}
    monkeypatch.setattr(TX, "run_diarization", diarization)
    monkeypatch.setattr(TX, "load_libs", lambda: (FakeTorch(), wx))
    monkeypatch.setattr(TX, "mlx_ready", lambda model=None, again=False: True)
    monkeypatch.setattr(TX, "mps_agrees", lambda torch, model, meta, audio, segs: bool(model.to("mps")))
    monkeypatch.delenv("VA_TRANSCRIBE_DEVICE", raising=False)
    mlx.chunks = [(1.0, 4.0)]
    video, asr_path = tmp_path / "v.mp4", tmp_path / "asr.json"
    video.write_bytes(b"")
    argv = [str(video), "--work", str(tmp_path), "--asr-out", str(asr_path), "--model", "large-v3-turbo",
            "--language", "pt", "--diar-out", str(tmp_path / "diar.json"), "--diar-key", "d"]
    on_mlx, on_mps = {"part": "whisper", "device": "mlx"}, {"part": "torch", "device": "mps"}
    assert TX.main(argv) == 0
    assert seen == [("whisper", on_mlx), ("whisper", on_mlx), ("align", on_mps), ("speakers", on_mps)]
    assert not mark.exists()
    asr_path.unlink()
    seen.clear()
    assert TX.main(argv + ["--torch-device", "cpu"]) == 0
    assert seen == [("whisper", on_mlx), ("align", None), ("speakers", None)]     # the block from its checkpoint
    assert json.loads(asr_path.read_text(encoding="utf-8"))["align_device"] == "cpu" and not mark.exists()
    asr_path.unlink()
    for part in (tmp_path / "partial").glob("chunk_*.json"):
        part.unlink()
    seen.clear()

    def failing(audio, **options):
        look("whisper")
        raise RuntimeError("[METAL] Command buffer execution failed: Internal Error (0000000e)")
    monkeypatch.setattr(sys.modules["mlx_whisper"], "transcribe", failing)

    def on_the_cpu(audio, batch_size, language, progress_callback=None):
        look("cpu")
        return {"segments": [{"text": "olá", "start": 1.0, "end": 4.0}], "language": language}
    wx.load_model = lambda name, device, compute_type, language, threads: SimpleNamespace(transcribe=on_the_cpu)
    assert TX.main(argv) == 0
    assert seen == [("whisper", on_mlx), ("cpu", None), ("align", on_mps), ("speakers", on_mps)]
    assert not mark.exists()


def test_numpys_memory_error_is_not_the_gpus():
    """numpy's MemoryError reads "Unable to allocate ...": the RAM, which a smaller batch does not help; MLX's own
    "[malloc] Unable to allocate" is (test_out_of_memory_on_the_apple_gpu)."""
    assert not TX.is_oom(MemoryError("Unable to allocate 36.4 TiB for an array with shape (100000, 100000, 1000) and "
                                     "data type float32"))


def test_mlx_says_why_it_does_not_see_the_metal_gpu(mlx, monkeypatch):
    """MLX opens the Metal device without saying why it could not; device_info rethrows the reason (no device: a
    virtual machine; its Metal library that does not load: a damaged mlx-metal). Only the packages themselves
    (mlx_broken: an import that fails, the metallib) are for the setup to install again."""
    fetched = []
    monkeypatch.setattr(TX, "mlx_model_path", lambda repo, weights: fetched.append(repo) or f"/hf/{repo}")

    def device_info(device=None):
        raise RuntimeError("[metal::Device] Failed to load the default metallib. library not found")
    monkeypatch.setattr(sys.modules["mlx.core"], "device_info", device_info)
    mlx.metal = False
    asr = TX.MlxAsr(None, FakeTorch(), "large-v3-turbo", "en", 4)
    with pytest.raises(RuntimeError) as exc:
        asr.load()
    assert str(exc.value) == ("MLX does not see the Metal GPU ([metal::Device] Failed to load the default metallib. "
                              "library not found)")
    assert fetched == [] and TX.mlx_broken(asr, exc.value) is True
    vm = RuntimeError("MLX does not see the Metal GPU ([metal::load_device] No Metal device available.)")
    assert TX.mlx_broken(asr, vm) is False
    assert TX.mlx_broken(asr, ImportError("dlopen(libmlx.dylib, 0x0002): no such file")) is True
    assert TX.mlx_broken(asr, TX.MlxOutOfMemory("out of memory on the Apple GPU")) is False
    assert TX.mlx_broken(TX.MlxAsr(None, FakeTorch(), "large-v3-turbo", "en", 4), RuntimeError("numba")) is True
    assert TX.mlx_broken(None, ImportError("x")) is False


def test_a_missing_file_of_mlx_whisper_is_its_packages_fault(mlx, monkeypatch, tmp_path):
    """mlx_whisper reads its mel filters and tokenizers at the first decode: a file of the package that is missing
    is for the setup to install again (mlx_broken), not a file of the run (the video, a model)."""
    pkg = tmp_path / "site-packages" / "mlx_whisper"
    (pkg / "assets").mkdir(parents=True)
    monkeypatch.setattr(sys.modules["mlx_whisper"], "__path__", [str(pkg)], raising=False)
    asr = TX.MlxAsr(None, FakeTorch(), "large-v3-turbo", "en", 4).load()          # its modules imported
    gone = FileNotFoundError(2, "No such file or directory", str(pkg / "assets" / "mel_filters.npz"))
    assert TX.mlx_broken(asr, gone) is True
    assert TX.mlx_broken(asr, FileNotFoundError(2, "No such file or directory", str(tmp_path / "v.wav"))) is False
    assert TX.mlx_broken(asr, FileNotFoundError("no file named")) is False          # no filename
    assert TX.package_file(pkg) and not TX.package_file(None) and not TX.package_file(tmp_path)


def test_the_proof_tells_the_setup_the_mlx_packages_fail(mlx, monkeypatch, capsys):
    """mlx_whisper that does not import: the proof proves the CPU and says the packages failed (mlx_broken), for
    the setup to install them again."""
    monkeypatch.setitem(sys.modules, "mlx_whisper", None)            # import mlx_whisper: ImportError
    cpu_whisper(mlx)
    monkeypatch.setattr(TX, "load_libs", lambda: (FakeTorch(mps=False), mlx.whisperx))
    monkeypatch.setattr(TX, "pick_device", lambda torch, wanted, model=None, again=False: "mlx")
    assert TX.check(TX.build_parser().parse_args(["--check", "--model", "large-v3-turbo"])) == 0
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert (out["device"], out["model_ok"], out["mlx_broken"]) == ("cpu", True, True)
    assert out["mlx_error"].startswith("ModuleNotFoundError: import of mlx_whisper halted")   # an ImportError


# --- after a crash: the parts on the CPU, and the mark that names the part on a GPU ----------------------

from va import transcript as T  # noqa: E402

ON_MLX, ON_MPS = {"part": "whisper", "device": "mlx"}, {"part": "torch", "device": "mps"}
MPS_CRASH = ("transcribe.py crashed (SIGABRT) with the alignment or the speakers on the Apple GPU (MPS): run again on "
             "the CPU")


class Turns2(list):
    """pyannote's turns as whisperx returns them (a DataFrame)."""

    def __getitem__(self, columns):
        return self

    def itertuples(self, index=False):
        return iter(list(self))


def a_run(mlx, monkeypatch, tmp_path, agrees=True, fail_on=(), diarize=True, fake_speakers=True):
    """A run of transcribe.main on the simulated Mac where each part looks at partial/gpu.json: MLX's decode and
    cache (``mlx``, ``mlx-clear``), faster-whisper's load and decode, the alignment (``align:<device>``), the
    speakers (``speakers:<device>``) and asr.json's writing (``written``). -> (seen, argv, asr.json's path)."""
    mark, seen = tmp_path / "partial" / "gpu.json", []

    def look(what):
        seen.append((what, json.loads(mark.read_text(encoding="utf-8")) if mark.exists() else None))
    wx = mlx.whisperx
    wx.load_audio = lambda path: np.zeros(20 * SR, np.float32)
    aligner = AlignWhisperx(fail_on=fail_on)
    wx.load_align_model = aligner.load_align_model

    def align(segments, model, meta, audio, device, **kw):
        look(f"align:{device}")
        return aligner.align(segments, model, meta, audio, device, **kw)
    wx.align = align

    def decode(audio, **options):
        look("mlx")
        r = mlx.results.pop(0) if mlx.results else {"segments": [{"text": "hello"}]}
        if isinstance(r, Exception):
            raise r
        return r
    monkeypatch.setattr(sys.modules["mlx_whisper"], "transcribe", decode)
    clear = TX.clear_mlx_cache
    monkeypatch.setattr(TX, "clear_mlx_cache", lambda mx: look("mlx-clear") or clear(mx))

    def cpu_decode(audio, batch_size, language, progress_callback=None):
        look("decode")
        return {"segments": [{"text": "olá", "start": 1.0, "end": 4.0}], "language": language}

    def load_model(name, device, compute_type, language, threads):
        look(f"load:{device}")
        return SimpleNamespace(transcribe=cpu_decode)
    wx.load_model = load_model
    if fake_speakers:
        def diarization(args, torch, audio, device, progress, mark=None):
            look(f"speakers:{device}")
            return {"schema": TX.SCHEMA_DIAR, "complete": True, "diarized": False, "reason": "no_token", "turns": []}
        monkeypatch.setattr(TX, "run_diarization", diarization)
    logged = TX.log
    monkeypatch.setattr(TX, "log", lambda msg: (look("written") if msg.startswith("asr.json:") else None)
                        or logged(msg))
    monkeypatch.setattr(TX, "load_libs", lambda: (FakeTorch(), wx))
    monkeypatch.setattr(TX, "mlx_ready", lambda model=None, again=False: True)
    monkeypatch.setattr(TX, "mps_agrees", lambda torch, model, meta, audio, segs: model.to("mps") is not None
                        if agrees else agrees)
    monkeypatch.delenv("VA_TRANSCRIBE_DEVICE", raising=False)
    mlx.chunks = [(1.0, 4.0)]
    video, asr_path = tmp_path / "v.mp4", tmp_path / "asr.json"
    video.write_bytes(b"")
    argv = [str(video), "--work", str(tmp_path), "--asr-out", str(asr_path), "--model", "large-v3-turbo",
            "--language", "pt"] + (["--diar-out", str(tmp_path / "diar.json"), "--diar-key", "d"] if diarize else [])
    return seen, argv, asr_path


def gpu_free(seen):
    return [(what, m) for what, m in seen if what not in ("mlx", "mlx-clear")]


def test_the_mark_stays_while_mlx_lets_go_and_goes_with_it(mlx, monkeypatch, tmp_path):
    """MLX lets its model go (its cache emptied) under the mark: a crash there is MLX's; and the mark goes once it
    has, before anything else runs (here no speech: no alignment comes after)."""
    seen, argv, asr_path = a_run(mlx, monkeypatch, tmp_path, diarize=False)
    mlx.chunks = []
    assert TX.main(argv) == 0
    clears = [m for what, m in seen if what == "mlx-clear"]
    assert clears and all(m == ON_MLX for m in clears) and seen[-1] == ("written", None)
    assert not (tmp_path / "partial" / "gpu.json").exists()


def test_no_mark_on_the_cpu_and_cudas_on_an_nvidia_gpu(mlx, monkeypatch, tmp_path):
    seen, argv, asr_path = a_run(mlx, monkeypatch, tmp_path)
    assert TX.main(argv + ["--device", "cpu"]) == 0
    assert gpu_free(seen) == [("load:cpu", None), ("decode", None), ("align:cpu", None), ("written", None),
                              ("speakers:cpu", None)]
    asr_path.unlink()
    for part in (tmp_path / "partial").glob("chunk_*.json"):
        part.unlink()
    seen.clear()
    nvidia = FakeTorch(mps=False)
    nvidia.cuda = SimpleNamespace(is_available=lambda: True, get_device_capability=lambda i=0: (8, 6),
                                  empty_cache=lambda: nvidia.emptied.append("cuda"))
    monkeypatch.setattr(TX, "load_libs", lambda: (nvidia, mlx.whisperx))
    monkeypatch.setattr(TX, "mlx_ready", lambda model=None, again=False: False)
    assert TX.main(argv) == 0
    whisper, torch = {"part": "whisper", "device": "cuda"}, {"part": "torch", "device": "cuda"}
    assert seen == [("load:cuda", whisper), ("decode", whisper), ("align:cuda", torch), ("written", None),
                    ("speakers:cuda", torch)]


def test_whisper_that_leaves_mlx_loads_on_the_cpu_without_the_mark(mlx, monkeypatch, tmp_path):
    seen, argv, asr_path = a_run(mlx, monkeypatch, tmp_path)
    mlx.results = [RuntimeError("[METAL] Command buffer execution failed: Internal Error (0000000e)")]   # its proof
    assert TX.main(argv) == 0
    assert seen[0] == ("mlx", ON_MLX) and all(m == ON_MLX for what, m in seen if what == "mlx-clear")
    assert gpu_free(seen) == [("load:cpu", None), ("decode", None), ("align:mps", ON_MPS), ("written", None),
                              ("speakers:mps", ON_MPS)]


@pytest.mark.parametrize("agrees, fail_on, aligns, refused, speakers", [
    (False, (), [("align:cpu", None)], True, ("speakers:cpu", None)),           # answers unlike the CPU
    (None, (), [("align:cpu", None)], None, ("speakers:mps", ON_MPS)),          # nothing to compare: no verdict
    (True, ("mps",), [("align:mps", ON_MPS), ("align:cpu", None)], True, ("speakers:cpu", None)),   # fails there
])
def test_the_alignment_that_leaves_mps_leaves_the_mark(mlx, monkeypatch, tmp_path, agrees, fail_on, aligns,
                                                       refused, speakers):
    seen, argv, asr_path = a_run(mlx, monkeypatch, tmp_path, agrees=agrees, fail_on=fail_on)
    assert TX.main(argv) == 0
    assert gpu_free(seen) == aligns + [("written", None), speakers]
    doc = json.loads(asr_path.read_text(encoding="utf-8"))
    assert (doc["align_device"], doc.get("mps_refused")) == ("cpu", refused)


def test_the_speakers_that_leave_mps_leave_the_mark(mlx, monkeypatch, tmp_path):
    seen, argv, asr_path = a_run(mlx, monkeypatch, tmp_path, fake_speakers=False)
    monkeypatch.setattr(TX, "token_present", lambda: True)
    look = []

    def pipeline(args, dev):
        def run(audio, **kw):
            mark = tmp_path / "partial" / "gpu.json"
            look.append((dev, json.loads(mark.read_text(encoding="utf-8")) if mark.exists() else None))
            if dev == "mps":
                raise RuntimeError("MPS does not support float64")
            return Turns2([(0.5, 2.5, "SPEAKER_00")])
        return run
    monkeypatch.setattr(TX, "diarization_pipeline", pipeline)
    assert TX.main(argv) == 0
    assert look == [("mps", ON_MPS), ("cpu", None)]
    assert json.loads((tmp_path / "diar.json").read_text(encoding="utf-8"))["device"] == "cpu"


def test_after_crash_puts_the_parts_on_the_cpu(monkeypatch):
    """--after-crash PART:DEVICE:CRASH: that part on the CPU (whisper: every part), and the warning make() gives
    for the same crash, word for word (asr.json keeps it; make() shows it once)."""
    monkeypatch.delenv("VA_TRANSCRIBE_DEVICE", raising=False)
    args = TX.build_parser().parse_args(["--after-crash", "torch:mps:SIGABRT", "--after-crash",
                                         "whisper:cuda:0xC0000005, access violation", "--after-crash", "other:mps:X"])
    crashed = TX.after_crash(args)
    assert crashed == {
        "torch": ("mps", MPS_CRASH),
        "whisper": ("cuda", "transcribe.py crashed (0xC0000005, access violation) with Whisper on the NVIDIA GPU "
                            "(CUDA): run again on the CPU")}
    assert (args.device, args.torch_device) == ("cpu", "cpu")
    assert crashed["torch"][1] == T._crash_warning({"part": "torch", "device": "mps", "crash": "SIGABRT"})
    args = TX.build_parser().parse_args(["--after-crash", "torch::"])
    assert TX.after_crash(args) == {"torch": ("", "transcribe.py crashed (a signal) with the alignment or the speakers "
                                                  "on a GPU: run again on the CPU")}
    assert (args.device, args.torch_device) == ("auto", "cpu")
    assert TX.after_crash(TX.build_parser().parse_args([])) == {}


def test_a_run_after_a_crash_of_the_apple_gpus_alignment(mlx, monkeypatch, tmp_path):
    """MPS crashed under the alignment or the speakers: Whisper stays on MLX, the rest runs on the CPU, and
    asr.json keeps the warning and MPS's refusal (later counts of speakers run on the CPU too)."""
    seen, argv, asr_path = a_run(mlx, monkeypatch, tmp_path)
    assert TX.main(argv + ["--after-crash", "torch:mps:SIGABRT"]) == 0
    doc = json.loads(asr_path.read_text(encoding="utf-8"))
    assert (doc["device"], doc["align_device"], doc["mps_refused"]) == ("mlx", "cpu", True)
    assert doc["warnings"] == [MPS_CRASH]
    assert gpu_free(seen) == [("align:cpu", None), ("written", None), ("speakers:cpu", None)]


def test_a_run_after_a_crash_of_whisper(mlx, monkeypatch, tmp_path):
    """Whisper crashed on its GPU: every part on the CPU (all of Whisper again: MLX's blocks are another
    engine's)."""
    seen, argv, asr_path = a_run(mlx, monkeypatch, tmp_path)
    crash = "transcribe.py crashed (SIGSEGV) with Whisper on the Apple GPU (MLX): run again on the CPU"
    assert TX.main(argv + ["--after-crash", "whisper:mlx:SIGSEGV"]) == 0
    doc = json.loads(asr_path.read_text(encoding="utf-8"))
    assert (doc["device"], doc["align_device"], doc.get("engine"), doc["warnings"]) == ("cpu", "cpu", None, [crash])
    assert "mps_refused" not in doc
    assert seen == [("load:cpu", None), ("decode", None), ("align:cpu", None), ("written", None),
                    ("speakers:cpu", None)]


def test_a_kept_transcript_takes_the_crash_of_its_speakers(mlx, monkeypatch, tmp_path):
    """Only the speakers run (asr.json complete) and they crashed on a GPU the run before: asr.json takes the
    warning, once, and after the Apple GPU's crash its refusal; nothing else of it changes."""
    seen, argv, asr_path = a_run(mlx, monkeypatch, tmp_path)
    assert TX.main(argv) == 0
    before = json.loads(asr_path.read_text(encoding="utf-8"))
    assert before["warnings"] == [] and "mps_refused" not in before
    seen.clear()
    cuda = ("transcribe.py crashed (0xC0000005, access violation) with the alignment or the speakers on the NVIDIA GPU "
            "(CUDA): run again on the CPU")
    for _ in range(2):
        assert TX.main(argv + ["--after-crash", "torch:cuda:0xC0000005, access violation"]) == 0
    doc = json.loads(asr_path.read_text(encoding="utf-8"))
    assert doc["warnings"] == [cuda] and "mps_refused" not in doc
    assert TX.main(argv + ["--after-crash", "torch:mps:SIGABRT"]) == 0
    doc = json.loads(asr_path.read_text(encoding="utf-8"))
    assert doc["warnings"] == [cuda, MPS_CRASH] and doc["mps_refused"] is True
    assert {k: v for k, v in doc.items() if k not in ("warnings", "mps_refused")} == \
        {k: v for k, v in before.items() if k != "warnings"}
    assert seen == [("speakers:cpu", None)] * 3
    seen.clear()
    assert TX.main(argv) == 0                       # later: the speakers on the CPU, by the refusal
    assert seen == [("speakers:cpu", None)]


def test_a_run_after_a_crash_of_cudas_alignment(mlx, monkeypatch, tmp_path):
    """The alignment or the speakers crashed on CUDA: they run on the CPU, and no refusal of MPS is recorded (it
    is the Apple GPU's alone)."""
    seen, argv, asr_path = a_run(mlx, monkeypatch, tmp_path)
    assert TX.main(argv + ["--after-crash", "torch:cuda:SIGABRT"]) == 0
    doc = json.loads(asr_path.read_text(encoding="utf-8"))
    assert doc["align_device"] == "cpu" and "mps_refused" not in doc


@pytest.mark.parametrize("exc, code", [
    (MemoryError("Unable to allocate 36.4 TiB for an array with shape (100000, 100000, 1000) and data type float32"),
     1),                                                          # numpy's: the RAM, which no smaller batch helps
    (RuntimeError("[malloc] Unable to allocate 1073741824 bytes."), 5),             # MLX's: out of memory
])
def test_main_ends_a_run_that_fails_with_its_mark_cleared(tmp_path, monkeypatch, capsys, exc, code):
    """An error that reaches main(): exit 5 only for the GPU's memory (prepare suggests a smaller model), else exit 1
    with its ERROR line; either way partial/gpu.json goes (an error is no crash of the GPU), and faulthandler is on
    for a crash's stacks."""
    import faulthandler
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    mark = tmp_path / "work" / "partial" / "gpu.json"

    def transcribe(args):
        TX.GpuMark(args.work)("whisper", "mlx")
        assert mark.exists()
        raise exc
    monkeypatch.setattr(TX, "transcribe", transcribe)
    enabled = []
    monkeypatch.setattr(faulthandler, "enable", lambda **kw: enabled.append(kw))
    assert TX.main([str(video), "--work", str(tmp_path / "work"), "--asr-out", str(tmp_path / "a.json")]) == code
    assert not mark.exists() and enabled == [{"all_threads": True}]
    errors = [line.split("ERROR: ", 1)[1] for line in capsys.readouterr().out.splitlines() if "ERROR: " in line]
    assert errors == ([f"MemoryError: {exc}"] if code == 1 else [])


def test_the_mark_never_fails_the_run(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    TX.GpuMark(str(blocker))("whisper", "mlx")         # partial/ cannot be made under a file: no mark, no error
    TX.GpuMark(str(blocker))()
    odd = tmp_path / "work"
    (odd / "partial" / "gpu.json").mkdir(parents=True)  # a folder where the file goes: it cannot be removed
    TX.GpuMark(str(odd))()
    TX.GpuMark(None)("whisper", "mlx")
    assert (odd / "partial" / "gpu.json").is_dir()
