"""video-analysis, deterministic layer: versions and default parameters.

Pure data, plus ``old_python`` (a check, no side effects). Entry points must set
``sys.dont_write_bytecode = True`` *before* importing this package, so no ``__pycache__`` lands in the
skill folder.

Usage notes for the stage modules:
- Never mutate these dicts; build effective params with a copy, e.g.
  ``p = {**copy.deepcopy(DEDUP_DEFAULTS), **SENSITIVITY_PRESETS[s], "sensitivity": s, **overrides}``.
- Every value is JSON-serializable (lists, never tuples), so the effective params can be
  written to frames.json / stage.json and hashed into the cache keys (spec section 7).
- Times are seconds in these dicts; stage code works in integer milliseconds internally.
- This file must keep running on Pythons older than MIN_PYTHON (3.8, 3.9): the entry scripts import it to
  call ``old_python`` before anything written for 3.10. No annotations, no ``match``, no import from
  outside the standard library (tests/test_min_python.py).
"""
import sys

VERSION = "2.0.0"

MIN_PYTHON = (3, 10)


def old_python(version=None, executable=None, label=True):
    """The line an entry script prints before it exits when its Python is older than MIN_PYTHON; None when the
    Python is new enough. It is the ``python`` line of check_environment.py, as [MISSING]; ``label=False``
    gives the detail alone (the JSON of prepare.py). The other modules use what came with 3.10, so an older
    Python (Apple's /usr/bin/python3 is 3.9) would stop in an import with a traceback instead of saying
    what is wrong. ``version`` and ``executable`` replace sys's (tests). ASCII only: it must print on any
    console, before setup_console() runs."""
    v = tuple(sys.version_info if version is None else version)[:3]
    if v >= MIN_PYTHON:
        return None
    exe = sys.executable if executable is None else executable
    detail = "Python %s (%s): the skill needs %d.%d or newer" % (
        ".".join(str(n) for n in v), (exe or "?").encode("ascii", "backslashreplace").decode("ascii"),
        MIN_PYTHON[0], MIN_PYTHON[1])
    return "[MISSING] %-18s %s  -> setup.md, step 1 (tools)" % ("python", detail) if label else detail


# Bumped whenever the output of a stage changes for the same inputs (part of the cache keys).
ALGO_VERSION = "dedup-1.4"      # frames stage: dedup + extraction (frames-<h8>); 1.1 = calibrated defaults
                                # 1.2 = captured_at at the middle of the sample, cut files and early ends,
                                # the last frame up to the end of a longer audio
                                # 1.3 = masked blocks: an edit of a text that the recurrence rule masks is a
                                # frame, and frames.json says what was seen there (masked_blocks)
                                # 1.4 = the union of two runs: a frame that only the run without the block
                                # comparison keeps is added when the other has no image of its state then (origin)
PARSER_VERSION = "vtt-1.1"      # VTT parser and cue repairs (cues-<h8>)
                                # 1.1 = [SPEAKER_00]: prefixes, repeats merged per speaker, blank-looking
                                # lines, UTF-16 and line-by-line cp1252, cues past the end of the video
VTT_VERSION = PARSER_VERSION    # alias: spec section 7 calls it VTT_VERSION
RENDER_VERSION = "render-1.4"   # alignment, batching, batch_NNN.md/json, transcript, sheets (batches-<h8>)
                                # 1.1 = the revisit path marker is the same in every language
                                # 1.2 = the video title on one line; the sheets' font on every system
                                # 1.3 = English labels only; the path marker is " (revisit of Fxxxx)"
                                # 1.4 = the "Masked:" line of a frame
WEBCAM_VERSION = "webcam-1.1"   # webcam timeline of scripts/webcam_mask.py with DeepFace (webcam-<h8>)
TRANSCRIBE_VERSION = "transcript-1.0"   # local transcription of scripts/transcribe.py with WhisperX (transcript-<h8>)
SHOTS_VERSION = "shots-1.1"     # screenshots for the speaker-count agent of the form's "Not sure" (shots-<h8>)
                                # 1.1 = spread over the video track, not over a longer audio

SCHEMA_VERSION = 2              # workflow_args["schema_version"]; 2 = English-only (skill 2.0.0)

# "schema" identifiers written as the first key of each JSON document.
SCHEMA_IDS = {
    "frames": "va.frames/1",
    "cues": "va.cues/1",
    "timeline": "va.timeline/1",
    "batches": "va.batches/1",
    "batch": "va.batch/1",
    "summary": "va.summary/1",
}

# --- frames stage: dedup (spec 3.2-3.6) ---------------------------------------------

# Threshold presets for --sensitivity (spec 3.6). Everything else is shared by all presets.
SENSITIVITY_PRESETS = {
    "low": {"t_lo": 20, "t_hi": 50, "cursor_h_frac": 0.060, "cursor_w_frac": 0.040},
    "normal": {"t_lo": 16, "t_hi": 40, "cursor_h_frac": 0.045, "cursor_w_frac": 0.030},
    "high": {"t_lo": 12, "t_hi": 32, "cursor_h_frac": 0.035, "cursor_w_frac": 0.024},
}

DEDUP_DEFAULTS = {
    "sensitivity": "normal",
    # classify(): weak = d > t_lo, strong = d > t_hi (uint8 abs diff on the analysis gray frame)
    "t_lo": 16,
    "t_hi": 40,
    "fast_strong_frac": 0.003,     # strong px > 0.3% of active px -> change (fast path)
    "fast_weak_frac": 0.05,        # weak px > 5% of active px -> change (fast path)
    "cc_cell_px": 4,               # connected-components grid (90x160 cells at 640x360)
    # noise components: px < min_blob_px, or (strong px < max(min_strong_px, min_strong_ratio * px)
    # and px < weak_only_min_frac of the frame)
    "min_blob_px": 3,
    "min_strong_px": 2,
    "min_strong_ratio": 0.25,
    "weak_only_min_frac": 0.005,
    # cursor test: ch = ceil(cursor_h_frac*AH)+1, cw = ceil(cursor_w_frac*AH)+1, budget = factor*cw*ch
    "cursor_h_frac": 0.045,
    "cursor_w_frac": 0.030,
    "cursor_budget_factor": 0.6,
    "max_cursor_blobs": 3,
    "cursor_scatter_blobs": 6,     # up to 6 cursor-like blobs still count as cursor when their
    "cursor_scatter_px": 2.0,      # total px <= cursor_scatter_px * budget (pointer + UI highlights)
    # pair activity (spec 3.3): 8x8 cells, active with >= 4 counted weak px
    "cell_px": 8,
    "cell_active_px": 4,
    "cut_on": 0.5,                 # cut_r = e_r >= cut_on and min(e_{r+1..r+cut_calm_pairs}) < cut_after_max
    "cut_after_max": 0.2,
    "cut_calm_pairs": 4,
    "small_max": 0.03,             # small pair: dense non-busy activity spans <= 3% of the cells and all of it <= 3% of the px
    "thin_max": 0.25,              # components filling <= 25% of their bbox (rings, borders) are thin: no extent
    "busy_pairs": 6,               # cells active in >= busy_min of the last busy_pairs pairs (webcams)
    "busy_min": 3,                 # are left out of the "small" components
    "local_max": 0.25,             # local pair: e_r <= local_max
    # hot mask (windowed, split at cuts, hysteresis)
    "hot_mode": "windowed",        # windowed | off  (global only in calibrate.py)
    "hot_window_s": 30.0,          # pairs in [k-H, k+H]
    "hot_min_pairs": 20,
    "hot_on_duty_local": 0.5,
    "hot_on_duty_all": 0.85,
    "hot_on_recur_per_min": 8.0,
    "hot_keep_duty_local": 0.3,
    "hot_keep_duty_all": 0.6,
    "hot_keep_recur_per_min": 4.0,
    "tick_on_duty": 0.3,           # ticker (timer, spinner): cursor-sized new content in >= 30% of the pairs
    "tick_keep_duty": 0.15,
    "tick_tol": 4.0,               # "new content": cell differs from 2 samples ago by > 4 gray levels (mean)
    "hot_dilate_cells": 1,
    "hot_fill_ratio": 0.4,         # fill the bbox of compact hot components ...
    "hot_fill_max_area": 0.25,     # ... whose bbox is <= 25% of the frame
    "hot_segment_jaccard": 0.8,    # new hot segment when mask Jaccard drops below this
    # masked blocks: what the recurrence rule keeps hot (a text selected and unselected, a speaking ring), with no
    # cell of high duty in it (a webcam), stays masked, and its letters are still compared with the ones already
    # saved there. The cells of a ticker in it (a clock, a pointer that trembles) are left out, the rest is compared
    "block_compare": True,         # False: whatever changes in such a block waits for the mask to go away
    "block_tick_margin": 1,        # cells left out around those of the ticker too (0: the digits next to a clock count)
    "block_fit_px": 11,            # row window of the fit that takes an even background change out of the comparison
    "block_fit_gain": 2.5,         # what the fit leaves (RMS) x this gain is held against t_lo ...
    "block_fit_min": 0.25,         # ... when it is at least this share of the window's variance
    "block_step": 10,              # a stroke = the gray level goes up and down along the row by at least this per px
    "block_strokes": 4,            # letters: two rows running with >= 4 ups and downs (a ring has 3), twice that for a highlight ...
    "block_stroke_density": 0.2,   # ... and one every 5 px at least (half of that for a highlight)
    # the top of a ring of two lines has 7. So, for letters in a component that leaves the middle of its box alone (a
    # ring, a border), in two rows running of a stretch of changed px: each image must also go up and down over px that
    # changed, block_strokes times in the two rows together (a text in the place of another), or their difference must
    # do it twice block_strokes times in each row (a text in an empty place)
    "block_flat_min": 0.5,         # text sits on one or two gray levels that fill >= 50% of the area (a webcam does not)
    "block_highlight_left": 0.25,  # highlight: the fit leaves at most 25% of the changed px
    "block_burst": 8,              # frames that a block may give in a row (no calm of hot_window_s in between); then
    "block_max_interval_s": 300.0,  # it waits motion_interval_s, twice that ... up to this (a log, captions)
    # the union of two runs (va/union.py): with the block comparison on, the engine also runs without it over the
    # same samples, and a frame that only that run kept is added when the first has no image of its state then
    "union": True,                 # False: the frames of the run with the block comparison alone
    # camera-like segments: heartbeat
    "camera_hot_frac": 0.5,
    "heartbeat_s": 30.0,
    "heartbeat_min_frac": 0.10,
    # state machine (spec 3.4)
    "settle_s": 1.0,               # settle_pairs = max(1, round(settle_s * sample_fps))
    "max_settle_wait_s": 3.0,
    "settle_noise_rel": 0.02,      # a change <= 2% of the pending change (and <= scatter budget) keeps the settle
    "motion_interval_s": 4.0,      # motion backoff 4 -> 8 -> 16 -> 30 s
    "motion_max_interval_s": 30.0,
    # revisit
    "revisit": True,
    "revisit_frames": 16,
    "revisit_window_s": 600.0,
    "revisit_min_active": 0.25,    # no revisit test when more than 75% of the frame is masked
    # static ignore regions: list of [x, y, w, h] fractions of the displayed frame
    "ignore_regions": [],
    # density warnings and suggested ignore region (spec 3.5)
    "warn_frames_per_min": 12.0,
    "warn_window_frames": 30,      # > 30 frames in any 60 s window
    "warn_window_s": 60.0,
    "warn_frames_total": 600,
    "suggest_max_area": 0.25,
    "suggest_iou": 0.5,
    "suggest_min_share": 0.30,
    "suggest_min_frames": 10,
}

# --- frames stage: decoding and output (spec 3.1) -------------------------------------

OUTPUT_DEFAULTS = {
    "sample_fps": 2.0,             # fps=fps=S:start_time=0:round=near
    "analysis_height": 360,        # AH = min(360, floor(H/8)*8); AW = round(AH*W/H/8)*8
    "analysis_align": 8,
    "analysis_scale_flags": "area",
    "max_edge": 1568,              # output scale = min(1, max_edge / max(W, H)), even sides
    "max_edge_cap": 2000,          # --max-edge is capped at this value
    "output_scale_flags": "lanczos",
    "jpeg_q": 3,                   # ffmpeg mjpeg -q:v
    "jpeg_q_min": 2,
    "jpeg_q_max": 5,
    "jpeg_reencode_above": 480000, # safety net: re-encode with Pillow above this size ...
    "jpeg_reencode_quality": 85,   # ... at this quality, marking "reencoded": true
    "jpeg_max_bytes": 500000,      # acceptance limit per frame JPEG
    "skip_noref": True,            # -skip_frame:v noref (input option of the decode)
}

# --- cues stage (spec 4) ---------------------------------------------------------------

CUES_DEFAULTS = {
    "offset_s": 0.0,               # --vtt-offset
    "speaker_names": {},           # --speaker-names, e.g. {"SPEAKER_01": "Alessandro"}
    "fallback_encoding": "cp1252", # when utf-8-sig decoding fails (with a warning)
    "min_duration_s": 0.1,
    "end_before_start_s": 0.5,     # end < start -> end = start + 0.5 s (warning)
    # merges: only with the cue right before, same speaker, gap <= merge_gap_s or overlapping
    "merge_gap_s": 0.5,
    "merge_identical": True,
    "merge_rolling": True,         # prefix growth (only cues without a speaker)
    "merge_scroll": True,          # 2-line scroll (only cues without a speaker)
    # repairs (approx: true)
    "long_min_s": 15.0,            # long cue: duration > 15 s and text > 200 chars -> split
    "long_min_chars": 200,
    "split_chunk_min_s": 6.0,
    "split_chunk_max_s": 10.0,
    "fast_max_cps": 30.0,          # too fast: > 30 chars/s ...
    "fast_target_cps": 15.0,       # ... end = min(next start, start + chars/15)
    # warnings
    "warn_coverage_below": 0.5,    # VTT covers < 50% of the duration
}

# --- batches stage (spec 5 and 6) -------------------------------------------------------

BATCH_DEFAULTS = {
    "max_frames": 20,
    "soft_min": 12,                # 0.6 x max_frames: first boundary candidate
    "max_text_chars": 8000,        # distinct cue text per batch
    "max_span_s": 900.0,
    "soft_cuts": True,             # --no-soft-cuts -> cut at j_limit
    # boundary scores
    "score_scene_frac": 0.5,       # +3 if frame b's change frac >= 0.5
    "score_scene": 3,
    "score_no_cue_span": 2,        # +2 if no cue spans frame b's start
    "score_quiet_s": 1.0,          # +1 if no cue overlaps +-1 s around it
    "score_quiet": 1,
    "score_long_prev_s": 30.0,     # +1 if frame b-1 lasts >= 30 s
    "score_long_prev": 1,
    # tail: last batch < tail_min_frames -> merge into the previous one when the total is
    # <= tail_merge_max, otherwise split both batches' frames evenly (ceil for the first half)
    "tail_min_frames": 8,
    "tail_merge_max": 25,
    # token estimates
    "image_token_px": 28,          # ceil(w/28) * ceil(h/28)
    "text_chars_per_token": 3.5,
    # transcript.md paragraphs: same speaker, gap <= 1.5 s, up to 600 chars or 60 s
    "transcript_gap_s": 1.5,
    "transcript_max_chars": 600,
    "transcript_max_s": 60.0,
    # contact sheets
    "sheet_width": 1600,
    "sheet_gap_px": 4,
    "sheet_cols_upto20": 5,
    "sheet_cols_upto30": 6,
    "sheet_cols_more": 8,
    "sheet_label_px": 20,
    "sheet_font": "C:/Windows/Fonts/consola.ttf",   # tried first; SHEET_FONTS below when it is not there
    "sheet_font_px": 14,
    "sheet_jpeg_quality": 80,
    "overview_max_batches": 40,    # overview.jpg samples batches above this count
    # range: None = the whole frames range; [t0, t1] seconds = batch only the frames that
    # overlap it (own batches stage over the whole-video cache, numbering restarts at 001)
    "range": None,
}

# The label font of the sheets is the first of these that loads, after the file in the "sheet_font"
# parameter: Consolas (Windows), Menlo (macOS), DejaVu Sans Mono (Linux). A path is used when the file is
# there; a bare file name is looked up in SHEET_FONT_DIRS and the folders inside them, by reading the
# folders only (no fc-list or other tool). When none loads, the labels use Pillow's own font. These lists
# are not in BATCH_DEFAULTS, whose values are hashed into the batches cache key.
SHEET_FONTS = ["C:/Windows/Fonts/consola.ttf", "/System/Library/Fonts/Menlo.ttc", "DejaVuSansMono.ttf"]
SHEET_FONT_DIRS = ["/usr/share/fonts", "/usr/local/share/fonts", "~/.local/share/fonts", "~/.fonts"]

# --- webcam timeline (scripts/webcam_mask.py, in the DeepFace environment) -----------------

WEBCAM_MODES = ["auto", "on", "off"]   # auto: probe, then the full scan only if a face shows up
WEBCAM_DEFAULTS = {
    "mode": "auto",
    "env_name": "deepface-env",     # %USERPROFILE%\<this>, or the folder in VA_DEEPFACE_ENV
    "deepface_version": "0.0.104",  # what webcam_mask.py was measured with; the setup installs it, and
                                    # prepare.py runs no other (it is in the timeline's cache key)
    "yunet_weights": "face_detection_yunet_2023mar.onnx",   # in <DEEPFACE_HOME or ~>\.deepface\weights
    # where deepface 0.0.104 downloads them from, and their SHA-256 (the one opencv_zoo publishes for the file,
    # 232,589 bytes): a damaged copy is downloaded again, and the hash is in the timeline's cache key too
    "yunet_url": "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/"
                 "face_detection_yunet_2023mar.onnx",
    "yunet_sha256": "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
    "probe_samples": 60,            # the probe: up to 60 frames spread over the video,
    "probe_every_s": 10.0,          # one every 10 s in a video shorter than 10 min
    # Rough cost model, from the measurements on a 4-core laptop CPU (reference/parameters.md):
    # 640x540 tiles half overlapping (15 in a 1080p frame), one sample every 2 s in the full scan.
    "startup_s": 10.0,              # Python, DeepFace and YuNet loading (7 s measured)
    "detect_s_per_tile": 0.05,      # one YuNet call (0.04 idle, 0.06 with the machine busy)
    "decode_s_per_mpx": 0.0008,     # the full scan decodes every frame: 0.1 s per second of 1080p60
    "probe_seek_s": 0.35,           # one seek and read in the probe (0.13 to 0.40 s measured)
    "lock_wait_s": 4 * 3600.0,      # another prepare.py making the same timeline: wait up to this
}

# --- local transcription (scripts/transcribe.py, in the WhisperX environment) ----------------

# faster-whisper's model names and their CTranslate2 repositories on the Hugging Face Hub (faster_whisper.utils
# _MODELS): the accepted values of whisper_model, and where the setup and the status look for the weights
WHISPER_MODELS = {
    "tiny.en": "Systran/faster-whisper-tiny.en", "tiny": "Systran/faster-whisper-tiny",
    "base.en": "Systran/faster-whisper-base.en", "base": "Systran/faster-whisper-base",
    "small.en": "Systran/faster-whisper-small.en", "small": "Systran/faster-whisper-small",
    "medium.en": "Systran/faster-whisper-medium.en", "medium": "Systran/faster-whisper-medium",
    "large-v1": "Systran/faster-whisper-large-v1", "large-v2": "Systran/faster-whisper-large-v2",
    "large-v3": "Systran/faster-whisper-large-v3",
    "distil-large-v2": "Systran/faster-distil-whisper-large-v2",
    "distil-medium.en": "Systran/faster-distil-whisper-medium.en",
    "distil-small.en": "Systran/faster-distil-whisper-small.en",
    "distil-large-v3": "Systran/faster-distil-whisper-large-v3",
    "distil-large-v3.5": "distil-whisper/distil-large-v3.5-ct2",
    "large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
}
WHISPER_ALIASES = {"large": "large-v3", "turbo": "large-v3-turbo"}
# The same models converted for MLX (mlx-whisper, which runs Whisper on the GPU of Apple silicon): the repository of
# each on the Hugging Face Hub and the weights file it holds, beside its config.json (checked on the Hub: the
# mlx-community conversions, float16). A model without one (distil-large-v2, distil-small.en, distil-large-v3.5)
# runs with faster-whisper on the CPU, also on a Mac.
WHISPER_MLX_MODELS = {
    "tiny.en": ["mlx-community/whisper-tiny.en-mlx", "weights.npz"],
    "tiny": ["mlx-community/whisper-tiny-mlx", "weights.npz"],
    "base.en": ["mlx-community/whisper-base.en-mlx", "weights.npz"],
    "base": ["mlx-community/whisper-base-mlx", "weights.npz"],
    "small.en": ["mlx-community/whisper-small.en-mlx", "weights.npz"],
    "small": ["mlx-community/whisper-small-mlx", "weights.npz"],
    "medium.en": ["mlx-community/whisper-medium.en-mlx", "weights.npz"],
    "medium": ["mlx-community/whisper-medium-mlx", "weights.npz"],
    "large-v1": ["mlx-community/whisper-large-v1-mlx", "weights.npz"],
    "large-v2": ["mlx-community/whisper-large-v2-mlx", "weights.npz"],
    "large-v3": ["mlx-community/whisper-large-v3-mlx", "weights.npz"],
    "distil-medium.en": ["mlx-community/distil-whisper-medium.en", "weights.npz"],
    "distil-large-v3": ["mlx-community/distil-whisper-large-v3", "weights.npz"],
    "large-v3-turbo": ["mlx-community/whisper-large-v3-turbo", "weights.safetensors"],
}
# cpu: every part of the transcription on the CPU, on any machine (the default --device of scripts/transcribe.py,
# the setup's status); the variable knows no other device
TRANSCRIBE_DEVICE_ENV = "VA_TRANSCRIBE_DEVICE"
# how the warnings name the GPU a part of the transcription ran on, and the parts (partial/gpu.json's "part")
GPU_LABELS = {"mlx": "the Apple GPU (MLX)", "mps": "the Apple GPU (MPS)", "cuda": "the NVIDIA GPU (CUDA)"}
GPU_PART_LABELS = {"whisper": "Whisper", "torch": "the alignment or the speakers"}
# the warning of a crash of transcribe.py with a part on a GPU: transcript.make's, which asr.json keeps
CRASH_WARNING = "transcribe.py crashed ({crash}) with {what} on {where}: run again on the CPU"

TRANSCRIBE_DEFAULTS = {
    "env_name": "whisperx-env",     # %USERPROFILE%\<this> (~/<this> on macOS), or the folder in VA_WHISPERX_ENV
    "python": "3.12",               # the environment's Python, which uv downloads when missing (whisperx needs < 3.14)
    "whisperx_version": "3.8.6",    # the only version prepare.py runs: it is in the transcript's cache key
    # what whisperx 3.8.6 pins; installed explicitly so that --torch-backend routes them to the PyTorch index
    "torch_packages": ["torch==2.8.0", "torchaudio==2.8.0", "torchvision==0.23.0"],
    # NVIDIA driver -> PyTorch index (the first whose minimum driver the machine meets), per system (CUDA 12.6 runs
    # from driver 528 on Windows and from 525 on Linux); below them, cpu
    "cuda_backends": {"win32": [[570, "cu128"], [528, "cu126"]], "linux": [[570, "cu128"], [525, "cu126"]]},
    # the uv that the setup installs with pip when the machine has none (one already there is used as it is)
    "uv_version": "0.13.13",
    # below this compute capability (Maxwell, Pascal: GTX 9xx/10xx) the GPU is not used: PyTorch 2.8's cu128
    # build has no kernels for sm_50-sm_61 and CTranslate2's float16 needs 7.0; keep transcribe.py's in step
    "gpu_min_compute_cap": 7.0,
    "model_gpu": "large-v3",        # CUDA with at least gpu_min_vram_mb of memory
    "model_cpu": "large-v3-turbo",  # CPU (also a Mac without MLX) and small GPUs
    "gpu_min_vram_mb": 7500,
    # Apple silicon: Whisper on the GPU with MLX (mlx-whisper and Apple's MLX, in these versions: the setup installs
    # them), over whisperx's VAD chunks; the alignment and the speakers on the GPU too, with PyTorch's MPS
    # (scripts/transcribe.py). MLX needs macOS 14 or newer (its wheels); an older macOS transcribes on the CPU.
    # VA_TRANSCRIBE_DEVICE=cpu keeps the whole transcription on the CPU, on any machine.
    "mlx_whisper_version": "0.4.3",
    "mlx_version": "0.32.5",
    "mlx_min_macos": [14, 0],
    "model_mlx": "large-v3-turbo",  # the GPU of every Apple silicon chip, from the M1 to the M5
    "mlx_files": ["config.json"],   # with the weights file that WHISPER_MLX_MODELS gives
    # in the environment's folder: the setup's proof found that Whisper does not run with MLX on this Mac (the
    # error and the versions of mlx-whisper and mlx it tried). While they stay the same, the status and the runs
    # use the CPU; the proof tries MLX again each time the setup runs it, and deletes the file when MLX works.
    "mlx_refused_file": "va-mlx-refused.json",
    # in a transcription's partial/: the part of the run on a GPU right now ({"part": whisper or torch, "device"}).
    # A crash in the GPU's own code (Metal's, a driver's) kills transcribe.py past every except and finally, and
    # leaves it: transcript.make then runs that part again on the CPU.
    "gpu_mark_file": "gpu.json",
    "diarize_model": "pyannote/speaker-diarization-community-1",   # gated: a token and its conditions accepted
    "diarize_files": ["config.yaml", "embedding/pytorch_model.bin", "segmentation/pytorch_model.bin"],
    # alignment models the setup downloads ahead (whisperx's DEFAULT_ALIGN_MODELS_HF); others come at first use
    "align_models": {"pt": "jonatasgrosman/wav2vec2-large-xlsr-53-portuguese"},
    "align_files": ["config.json", "pytorch_model.bin"],
    "whisper_files": ["model.bin"],
    "setup_languages": ["pt"],
    # NLTK's sentence tokenizer, which the alignment uses: downloaded straight from NLTK's repository (its own
    # downloader refuses to run behind some proxies), at a fixed commit and checked by its SHA-256 (4,319,076
    # bytes: punkt_tab/<language>/ for 19 languages), then per language
    "punkt_url": "https://raw.githubusercontent.com/nltk/nltk_data/550b6625bcef1f2abff2ff770a5a0d272c9c6b2a/"
                 "packages/tokenizers/punkt_tab.zip",
    "punkt_sha256": "e57f64187974277726a3417ca6f181ec5403676c717672eef6a748a7b20e0106",
    "punkt_languages": ["portuguese", "english"],
    "punkt_files": ["collocations.tab", "sent_starters.txt", "abbrev_types.txt", "ortho_context.tab"],
    "batch_size": {"cuda": 16, "cpu": 8},
    "chunk_s": 600.0,               # ASR in blocks of ~10 min, each one a checkpoint...
    "chunk_search_s": 30.0,         # ...cut at the quietest point within 30 s of the boundary
    "detect_window_s": 900.0,       # language detection: speech windows in the first 15 min...
    "detect_segments": 6,           # ...up to 6 windows of 30 s (faster-whisper's detect_language)
    "low_language_probability": 0.6,
    # cues of the rendered VTT: a new cue at each sentence (whisperx's alignment splits them), at a speaker
    # change, at a pause, and past the length limits
    "render_version": "r3",     # r2 = "&", "<" and ">" of the text escaped; r3 = English NOTE line, SPEAKER_?
    "cue_max_s": 8.0,
    "cue_max_chars": 160,
    "cue_pause_s": 0.8,
    "cue_min_s": 0.2,
    # rough cost model: "startup_s" (imports, the model load, the language detection) plus seconds of work per
    # second of audio. CPU measured on a 4-core 2017 laptop (i7-7700HQ, int8, 4 threads), a 9-min meeting:
    # 86 s + 1.17 + 0.39 + 1.0 per second (tests/data/calibration.md, section 9); the other CPU models scaled
    # from large-v3-turbo's; CUDA not measured; Apple silicon (mlx: MLX, and MPS for the alignment and the
    # speakers) not measured either: scaled from published MLX Whisper and pyannote-on-MPS figures for a base M4
    "cost": {
        "cpu": {"startup_s": 90.0, "asr": {"large-v3-turbo": 1.17, "large-v3": 2.9, "large-v2": 2.9, "medium": 1.4,
                                           "small": 0.6, "base": 0.26, "tiny": 0.16},
                "asr_other": 2.0, "align": 0.39, "diarize": 1.0},
        "cuda": {"startup_s": 40.0, "asr": {"large-v3-turbo": 0.03, "large-v3": 0.06, "large-v2": 0.06},
                 "asr_other": 0.05, "align": 0.02, "diarize": 0.03},
        "mlx": {"startup_s": 50.0, "asr": {"large-v3-turbo": 0.06, "large-v3": 0.15, "large-v2": 0.15, "large-v1": 0.15,
                                           "distil-large-v3": 0.05, "medium": 0.08, "small": 0.03, "base": 0.015,
                                           "tiny": 0.01},
                "asr_other": 0.15, "align": 0.05, "diarize": 0.05},
    },
    "lock_wait_s": 6 * 3600.0,      # another prepare.py transcribing the same video: wait up to this
    "check_timeout_s": 3600.0,      # the setup's proof, which downloads the models
    "install_timeout_s": 3600.0,    # uv pip install (the CUDA build of torch is ~3 GB)
}

# Screenshots for the agent that counts who speaks when the person does not know (the form's "Not sure";
# prepare.py --speaker-shots, va/shots.py, reference/speaker-count.md): a few instants spread over the video, at
# the size the analyst reads. On a 9-min meeting, 12 shots gave the same range as the 41 unique frames (4-12;
# pyannote found 6) in 13 s and about 90k agent tokens, against 60 s and 150k (tests/data/calibration.md, §9).
SHOTS_DEFAULTS = {
    "n": 12,                        # screenshots per video, at the middle of 12 equal parts
    "max_edge": 1568,               # the longer side, as the frames (OUTPUT_DEFAULTS)
    "jpeg_q": 3,
    "scale_flags": "lanczos",
    "timeout_s": 120.0,             # one ffmpeg seek
}

# --- agentic layer (plan, unified contract) ---------------------------------------------

EFFORT_LEVELS = ["low", "medium", "high", "xhigh", "max"]
ROLES_MODES = ["agents", "inline"]
CURATION_MODES = ["plan", "batches"]  # plan: no NEXT; batches: the NEXT before each batch after the 1st
# the model aliases that both the Workflow tool's agent({model}) and the Agent tool's model parameter accept
MODEL_ALIASES = ["opus", "sonnet", "haiku", "fable"]

WORKFLOW_DEFAULTS = {
    "roles_mode": "inline",
    "max_batches": None,           # None = all batches
    "max_parallel_videos": 3,      # the Workflow script clamps to 1..6
    "max_parallel_videos_cap": 6,
    "analyst_effort": "high",
    "curator_effort": "high",      # every curator call: plan, per-batch curation, reports, synthesis
    "curator_model": "opus",
    "analyst_model": "sonnet",
    "curation": "plan",
    "confirm_agents_above": 80,    # main agent asks the user above this estimate
    "max_agents": 800,             # refused above this (Workflow ceiling is 1000)
}

# --- workspace ----------------------------------------------------------------------------

WORKSPACE_ENV = "VIDEO_ANALYSIS_HOME"
WORKSPACE_DEFAULT_NAME = "video-analysis"   # %USERPROFILE%\video-analysis

WORKSPACE_DIRS = {
    "cache": "cache",
    "runs": "runs",
    "requests": "requests",          # the request being prepared
    "roles": "roles",
    "logs": "logs",
    "debug": "debug",
    "tmp": "tmp",
}

# File and id naming (spec 1). {NNN} = 3-digit batch number.
NAMES = {
    "frame_id": "F{n:04d}",            # 5 digits only above 9,999 frames
    "frame_file": "{id}_{hhmmss}.jpg", # hhmmss of captured_at, floored
    "cue_id": "C{n:04d}",
    "batch_id": "B{n:03d}",
    "frames_json": "frames.json",
    "samples_csv": "samples.csv",
    "cues_json": "cues.json",
    "batch_md": "batch_{NNN}.md",
    "batch_json": "batch_{NNN}.json",
    "sheet": "sheet_{NNN}.jpg",
    "overview": "overview.jpg",
    "transcript": "transcript.md",
    "summary": "summary.json",
    "timeline": "timeline.json",
    "batches_json": "batches.json",
    "stage_json": "stage.json",
}

# prepare.py exit codes (plan, unified contract item 3).
EXIT_CODES = {"ok": 0, "input": 2, "environment": 3, "video_failed": 4, "interrupted": 130}
