"""Frames stage: decode, dedup, write the kept JPEGs + frames.json + samples.csv.

``run_frames_stage(src, info, params, out_dir, progress)`` (design-deterministic.md 3.1, 6).

Decoding. The sampling grid is ``fps=fps=S:start_time=0:round=near`` (VFR-safe), with
``-skip_frame:v noref`` as an input option. Sample k stands for the instant range start + k/S, and
the intervals are cut there, but its image is the last source frame before range start +
(k + 0.5)/S (that is what round=near hands out): ``captured_at`` is that instant.
- lockstep (default): ONE ffmpeg decode split in two branches. Branch A (gray, area-scaled to
  the analysis size) goes to stdout as rawvideo and feeds the Analyzer; branch B (lanczos to
  the output size, MJPEG -q:v 3) is written by the same process as numbered spool JPEGs
  (image2, atomic writes) a few samples ahead of A. Measured on this machine, two concurrent
  decoders cost ~1.9x one decode on 1080p60 (both are CPU-bound), so one shared decode keeps
  the run within the section 9 limits. Python deletes the spool files that no frame shows, so the
  spool holds ~lookahead samples and the selected ones; at the end these get their final names (no
  re-encode), when every frame number is known.
- sequential (``params["sequential"]``, also the automatic fallback): pass A alone, then pass B
  alone through image2pipe; the JPEGs selected by pass A are written. Same bytes as lockstep.
- a selected sample still missing after that is repaired with ``-ss t -frames:v 1`` behind the same
  ``fps`` filter, which gives the same image (but for a source frame that falls exactly on the edge
  between two samples, when k/S is not a whole number of ms).

The end. The range ends with the timeline (``info.duration_s``), which a longer audio takes past the
video track (``info.video_duration_s``): the last frame covers that tail. A video that stops 1 s or
more before the end of its track is an error when the file is damaged or incomplete and a warning
when the track simply ends early (``_Run._early_end``). A file without a duration in its header that
grows while it is read is still being recorded: a warning too.

Ownership (section 7): this module writes content files only (JPEGs, frames.json,
samples.csv, ffmpeg_a.log, ffmpeg_b.log); cache.py writes stage.json.
"""
from __future__ import annotations

import io
import math
import os
import subprocess
import time
from pathlib import Path
from typing import Callable

import numpy as np

from . import ALGO_VERSION, SCHEMA_IDS, cache
from .common import as_posix, fmt_hms, frame_filename, frame_id, ms_to_s, s_to_ms, video_title, write_json, write_text
from .dedup import Decision, density_report, effective_frame_params, frame_params_for_output, suggest_ignore
from .ffmpeg_io import (CREATE_NO_WINDOW, FFmpegError, JpegStreamReader, RawFrameReader, gray_cmd, mjpeg_pipe_cmd, read_log_tail,
                        seek_jpeg_cmd, split_cmd, start, stop)
from .probe import VideoInfo, count_video_packets, probe_video
from .union import Engines, Merged, is_active

__all__ = [
    "run_frames_stage", "effective_frame_params", "probe_video", "VideoInfo", "analysis_size", "output_size",
    "image_tokens", "estimate_seconds", "frame_range_ms", "decode_gray", "gray_stream_cache",
    "SAMPLES_HEADER",
]

SAMPLES_HEADER = ("k,t,e,cut,local,small,hot_frac,act_frac,p_cls,p_px,p_blobs,r_cls,r_px,r_blobs,r_frac,r_bbox,"
                  "state,stable,event,frame,p_weak,r_weak")

ProgressFn = Callable[[dict], None]

EARLY_END_MIN_S = 1.0          # a video that stops this long before the end of its track is reported
DENSITY_MIN_SPAN_S = 60.0      # the "high density" warning needs a span of at least this long


# --- geometry ----------------------------------------------------------------------------

def _round_half_up(x: float) -> int:
    return int(math.floor(x + 0.5))


def analysis_size(info: VideoInfo, params: dict | None = None) -> tuple[int, int]:
    """AH = min(360, floor(H/8)*8); AW = round(AH*W/H/8)*8 (1080p -> 640x360; 3024x1964 -> 552x360)."""
    p = effective_frame_params(params)
    align = int(p["analysis_align"])
    ah = min(int(p["analysis_height"]), (int(info.height) // align) * align)
    ah = max(align, ah)
    aw = max(align, _round_half_up(ah * info.width / info.height / align) * align)
    return aw, ah


def output_size(info: VideoInfo, params: dict | None = None) -> tuple[int, int]:
    """scale = min(1, max_edge / max(W, H)), both sides rounded to even (1080p -> 1568x882)."""
    p = effective_frame_params(params)
    scale = min(1.0, float(p["max_edge"]) / max(info.width, info.height))
    return (max(2, _round_half_up(info.width * scale / 2.0) * 2), max(2, _round_half_up(info.height * scale / 2.0) * 2))


def image_tokens(size: tuple[int, int] | list[int]) -> int:
    return math.ceil(size[0] / 28) * math.ceil(size[1] / 28)


def frame_range_ms(info: VideoInfo, params: dict | None = None) -> tuple[int, int]:
    """[start, end] of the analysed range in integer ms: end = min(duration, range end). The duration is
    the timeline's; the range must start inside the video track, which may end before it."""
    p = effective_frame_params(params)
    dur = s_to_ms(info.duration_s)
    rng = p.get("range")
    if not rng:
        return 0, dur
    a = s_to_ms(rng[0] or 0.0)
    b = dur if rng[1] is None else min(dur, s_to_ms(rng[1]))
    if b <= a:
        raise ValueError(f"empty range {rng} for a video of {info.duration_s:.3f} s")
    if a >= s_to_ms(info.video_duration_s):
        raise ValueError(f"range {rng} starts after the end of the video track ({info.video_duration_s:.3f} s): "
                         f"only the audio goes on")
    return a, b


def _captured_ms(r0: int, r1: int, sample: int, fps: float) -> int:
    """The instant of sample k's image, in ms: the grid hands out the last source frame before range start
    + (k + 0.5)/S (ffmpeg_io._fps_filter), so the image is what the screen showed up to there. Measured on
    a clip of numbered frames, the stamp is within one source frame of the image."""
    return min(r1, r0 + _round_half_up((sample + 0.5) * 1000.0 / fps))


def estimate_seconds(info: VideoInfo, params: dict | None = None) -> float:
    """Rough wall time of the frames stage (cold), from the decode cost of this machine:
    ~0.75 s per 10^9 decoded pixels (H.264, 8 threads) + ~6 ms per sample (Python + JPEG), and ~2 ms more per
    sample for the second run of the union."""
    p = effective_frame_params(params)
    r0, r1 = frame_range_ms(info, p)
    dur = (r1 - r0) / 1000.0
    pixels = float(info.width) * info.height * max(info.fps_avg, 1.0) * dur
    noref = 0.7 if info.has_b_frames and p.get("skip_noref", True) else 1.0
    per_sample = 0.008 if is_active(p) else 0.006
    return round(2.0 + pixels / 1e9 * 0.75 * noref + dur * float(p["sample_fps"]) * per_sample, 1)


# --- helpers -----------------------------------------------------------------------------

def _clean_out_dir(out_dir: Path) -> None:
    """Remove this stage's own content files left by an interrupted run (never stage.json)."""
    for f in out_dir.iterdir():
        name = f.name
        if f.is_file() and ((name.startswith("F") and name.endswith(".jpg")) or name in
                            ("frames.json", "samples.csv", "ffmpeg_a.log", "ffmpeg_b.log")):
            _unlink(f)
    sp = out_dir / "_spool"
    if sp.exists():
        cache.rmtree_robust(sp)


def _unlink(p: Path, tries: int = 6) -> bool:
    delay = 0.05
    for _ in range(tries):
        try:
            p.unlink()
            return True
        except FileNotFoundError:
            return True
        except PermissionError:
            time.sleep(delay)
            delay *= 2
    return False


def _reencode(data: bytes, quality: int) -> bytes:
    from PIL import Image
    with Image.open(io.BytesIO(data)) as im:
        im.load()
        out = io.BytesIO()
        im.convert("RGB").save(out, "JPEG", quality=int(quality))
    return out.getvalue()


class _Writer:
    """Writes the selected JPEGs (final names) and remembers their sizes."""

    def __init__(self, out_dir: Path, p: dict, r0_ms: int, r1_ms: int):
        self.out_dir = out_dir
        self.p = p
        self.r0, self.r1 = r0_ms, r1_ms
        self.total = 0                        # frames of the final list: the digits of the names
        self.files: dict[int, str] = {}       # frame number -> file name
        self.bytes: dict[int, int] = {}
        self.reenc: set[int] = set()

    def name(self, d: Decision) -> str:
        return frame_filename(d.n, ms_to_s(_captured_ms(self.r0, self.r1, d.sample, float(self.p["sample_fps"]))),
                              self.total)

    def put_bytes(self, d: Decision, data: bytes) -> None:
        limit = int(self.p["jpeg_reencode_above"])
        if len(data) > limit:
            data = _reencode(data, int(self.p["jpeg_reencode_quality"]))
            self.reenc.add(d.n)
        name = self.name(d)
        (self.out_dir / name).write_bytes(data)
        self.files[d.n] = name
        self.bytes[d.n] = len(data)

    def put_file(self, d: Decision, path: Path) -> None:
        size = path.stat().st_size
        if size > int(self.p["jpeg_reencode_above"]):
            self.put_bytes(d, path.read_bytes())
            _unlink(path)
            return
        name = self.name(d)
        dst = self.out_dir / name
        delay = 0.05
        for i in range(7):
            try:
                os.replace(path, dst)
                break
            except PermissionError:
                if i == 6:
                    raise
                time.sleep(delay)
                delay *= 2
        self.files[d.n] = name
        self.bytes[d.n] = size


# --- passes ------------------------------------------------------------------------------

class _Run:
    def __init__(self, src: Path, info: VideoInfo, p: dict, out_dir: Path, progress: ProgressFn | None):
        self.src, self.info, self.p, self.out_dir, self.progress = src, info, p, out_dir, progress
        self.aw, self.ah = analysis_size(info, p)
        self.ow, self.oh = output_size(info, p)
        self.r0, self.r1 = frame_range_ms(info, p)
        self.S = float(p["sample_fps"])
        rng = p.get("range")
        self.start_s = self.r0 / 1000.0 if self.r0 > 0 else None
        self.dur_s = (self.r1 - self.r0) / 1000.0 if rng else None
        self.max_samples = max(1, math.ceil((self.r1 - self.r0) * self.S / 1000.0 - 1e-9))
        self.v1 = min(self.r1, s_to_ms(info.video_duration_s))   # where the video track ends in the range
        self.log_a = out_dir / "ffmpeg_a.log"
        self.log_b = out_dir / "ffmpeg_b.log"
        self.eng = Engines(p, (self.aw, self.ah))
        self.an = self.eng.a                   # the run as configured: its rows, hot segments and camera spans
        self.w = _Writer(out_dir, p, self.r0, self.r1)
        self.merged: Merged | None = None      # the final list (_end_a): the one of ``an``, or it and the plain
        self.decisions: list[Decision] = []    # run's merged (va/union.py); its frames, in their final numbers
        self.a_count = 0                       # frames read from A (all, even past the range)
        self.used = 0                          # samples pushed into the analyzer
        self._t_prog = 0.0
        self.notes: list[str] = []

    def _report(self, force: bool = False) -> None:
        if self.progress is None:
            return
        now = time.monotonic()
        if not force and now - self._t_prog < 1.0:
            return
        self._t_prog = now
        try:
            self.progress({"stage": "frames", "done_s": round(min(self.used / self.S, (self.v1 - self.r0) / 1000.0), 1),
                           "total_s": round((self.v1 - self.r0) / 1000.0, 1),
                           "frames": len(self.decisions if self.merged is not None else self.an.decisions)})
        except Exception:
            pass

    def _push(self, g: np.ndarray) -> list[Decision]:
        self.a_count += 1
        if self.used >= self.max_samples:
            return []
        self.used += 1
        return self.eng.push(g)

    def _end_a(self, proc: subprocess.Popen) -> int | None:
        """After the last sample: the exit code of the decoder, its checks, then the final list."""
        self.eng.finish()
        try:
            rc = proc.wait(timeout=120)
        except subprocess.TimeoutExpired:
            rc = None
        self._check_a(proc, rc)                # first: nothing below has to cope with a video without samples
        self.merged = self.eng.merge()         # with the union on, the two runs are merged here
        self.decisions = self.merged.decisions
        self.w.total = len(self.decisions)
        return rc

    def _check_a(self, proc: subprocess.Popen, rc: int | None) -> None:
        if self.used == 0:
            raise FFmpegError(f"no frames decoded from {self.src}", read_log_tail(self.log_a))
        expected = (self.v1 - self.r0) * self.S / 1000.0      # samples of the video track in the range
        missing_s = (expected - self.used) / self.S
        if missing_s >= EARLY_END_MIN_S:
            self._early_end(rc, missing_s)
        elif rc not in (0, None):
            self.notes.append(f"ffmpeg A exited with code {rc}; {self.used} samples used")
        # A file measured by its packets has no duration in its header: it may still be growing. Without
        # a range end ffmpeg reads to the end of the file, so more samples than the probe saw give it away.
        if (self.info.duration_from == "packets" and self.dur_s is None
                and self.a_count - self.max_samples >= self.S * EARLY_END_MIN_S):
            self.notes.append(f"the file grew while it was being read (no duration in its header: it is probably "
                              f"still being recorded): only the first {fmt_hms(self.r1 / 1000.0)} were analysed; "
                              f"run again when the recording is finished")

    def _early_end(self, rc: int | None, missing_s: float) -> None:
        """The video stopped ``missing_s`` seconds before the end of its track. An error when the file is
        damaged or incomplete, which shows in two ways: ffmpeg says so (a non-zero exit code, or anything
        in its log, which only takes errors), or the file holds fewer video packets than its header
        announces (ffmpeg 6.1 reads a faststart MP4 cut exactly between two packets without a word and
        exits 0). Otherwise the track just ends before the duration that the file gives for it (a
        container whose streams have none of their own gives the audio's), and the last frame covers the
        rest, with a warning."""
        stop = fmt_hms((self.r0 + self.used * 1000.0 / self.S) / 1000.0)
        end = fmt_hms(self.v1 / 1000.0)
        log = read_log_tail(self.log_a)
        why = None
        if rc not in (0, None):
            why = f"ffmpeg exited with code {rc}"
        elif log.strip():
            why = "ffmpeg reported a read or decode error"
        else:
            announced, read = count_video_packets(self.src, self.info.stream_index)
            if announced is not None and read is not None and read < announced:
                why = f"the file holds {read} of the {announced} video packets that its header announces"
        if why:
            raise FFmpegError(f"the video stops at {stop} of {end}: {why} (a truncated, incomplete or damaged file)",
                              log)
        self.notes.append(f"the video track ends at {stop}, {missing_s:.1f} s before the end that the file announces "
                          f"({end}); the last frame covers the rest")

    # -- lockstep: one decode, A on stdout, B as spool files
    def lockstep(self) -> bool:
        spool = self.out_dir / "_spool"
        spool.mkdir(parents=True, exist_ok=True)
        pattern = as_posix(spool).replace("%", "%%") + "/%07d.jpg"
        p = self.p
        cmd = split_cmd(self.src, self.info.stream_index, self.S, self.aw, self.ah, self.ow, self.oh, int(p["jpeg_q"]),
                        pattern, gray_flags=p["analysis_scale_flags"], jpeg_flags=p["output_scale_flags"],
                        skip_noref=bool(p["skip_noref"]), start_s=self.start_s, dur_s=self.dur_s)
        cmd.insert(cmd.index("-start_number"), "-atomic_writing")
        cmd.insert(cmd.index("-start_number"), "1")
        proc = start(cmd, self.log_a)
        held: set[int] = set()                 # samples that a decision captured: the sweep leaves their files
        swept = 0
        try:
            reader = RawFrameReader(proc.stdout, self.aw, self.ah)
            while True:
                g = reader.read()
                if g is None:
                    break
                held.update(d.sample for d in self._push(g) if d.same_as is None)
                lo = min(self.eng.min_capture_sample(), self.used - 1) - 1
                while swept < lo:
                    if swept not in held:
                        _unlink(spool / f"{swept:07d}.jpg", tries=2)
                    swept += 1
                self._report()
            rc = self._end_a(proc)
        finally:
            stop(proc)
        # B must have produced exactly one JPEG per A frame; if not, none of its files can be trusted
        last = spool / f"{self.a_count - 1:07d}.jpg"
        extra = spool / f"{self.a_count:07d}.jpg"
        b_ok = rc == 0 and last.exists() and not extra.exists()
        if b_ok:
            for d in self.decisions:
                f = spool / f"{d.sample:07d}.jpg"
                if d.same_as is None and f.exists():
                    self.w.put_file(d, f)
        else:
            self.notes.append("spool JPEG out of sync; pass B repeated sequentially")
        cache.rmtree_robust(spool)             # before pass B: the files held in it may be what fills the disk
        self._redo_b()                         # what has no file yet: nothing, as a rule
        return b_ok

    # -- sequential: A alone, then B alone through image2pipe
    def sequential(self) -> None:
        p = self.p
        cmd = gray_cmd(self.src, self.info.stream_index, self.S, self.aw, self.ah, flags=p["analysis_scale_flags"],
                       skip_noref=bool(p["skip_noref"]), start_s=self.start_s, dur_s=self.dur_s)
        proc = start(cmd, self.log_a)
        try:
            reader = RawFrameReader(proc.stdout, self.aw, self.ah)
            while True:
                g = reader.read()
                if g is None:
                    break
                self._push(g)
                self._report()
            self._end_a(proc)
        finally:
            stop(proc)
        self._redo_b()

    def _redo_b(self) -> None:
        need = {d.sample: d for d in self.decisions if d.same_as is None and d.n not in self.w.files}
        if not need:
            return
        p = self.p
        cmd = mjpeg_pipe_cmd(self.src, self.info.stream_index, self.S, self.ow, self.oh, int(p["jpeg_q"]),
                             flags=p["output_scale_flags"], skip_noref=bool(p["skip_noref"]),
                             start_s=self.start_s, dur_s=self.dur_s)
        proc = start(cmd, self.log_b)
        count = 0
        try:
            reader = JpegStreamReader(proc.stdout)
            while need:
                j = reader.read()
                if j is None:
                    break
                d = need.pop(count, None)
                if d is not None:
                    self.w.put_bytes(d, j)
                count += 1
        except FFmpegError as exc:
            self.notes.append(f"pass B failed: {str(exc).splitlines()[0]}")
        finally:
            stop(proc)
        for k, d in sorted(need.items()):
            self._repair(d)

    def _repair(self, d: Decision) -> None:
        t = (self.r0 + self.an.ms(d.sample)) / 1000.0
        cmd = seek_jpeg_cmd(self.src, self.info.stream_index, t, self.ow, self.oh, int(self.p["jpeg_q"]),
                            flags=self.p["output_scale_flags"], grid_fps=self.S, skip_noref=bool(self.p["skip_noref"]))
        try:
            out = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=120,
                                 creationflags=CREATE_NO_WINDOW)
        except subprocess.TimeoutExpired as exc:
            raise FFmpegError(f"could not extract the JPEG of sample {d.sample} (t={t:.3f} s)") from exc
        data = out.stdout
        if out.returncode != 0 or not data.startswith(b"\xff\xd8"):
            raise FFmpegError(f"could not extract the JPEG of sample {d.sample} (t={t:.3f} s)",
                              out.stderr.decode("utf-8", "replace")[-1500:])
        self.notes.append(f"JPEG of {frame_id(d.n, self.w.total)} redone by seeking to {t:.3f} s")
        self.w.put_bytes(d, data)


# --- frames.json -------------------------------------------------------------------------

def _warnings(run: _Run, frames: list[dict], density: dict, suggestions: list[dict], hot_segments: list[dict]) -> list[str]:
    p = run.p
    out: list[str] = []
    dur_s = (run.r1 - run.r0) / 1000.0
    fpm, mx = density["frames_per_min"], density["max_per_min"]
    busy = []
    if dur_s >= DENSITY_MIN_SPAN_S:      # a rate per minute means nothing for less: one frame of a 4 s clip is 15/min
        if fpm > float(p["warn_frames_per_min"]):
            busy.append(f"{fpm:.1f} frames/min in the video (limit {float(p['warn_frames_per_min']):g})")
        if mx > int(p["warn_window_frames"]):
            busy.append(f"{mx} frames in 60 s starting at {fmt_hms(density['max_window'][0], 0)} "
                        f"(limit {int(p['warn_window_frames'])})")
    if busy:
        msg = "high density: " + " and ".join(busy)
        if suggestions:
            s = suggestions[0]
            reg = ",".join(f"{v:.2f}" for v in s["region"])
            msg += f"; suggested region to ignore: {reg} (explains {round(100 * s['explains'])}% of the frames)"
        else:
            msg += "; no recurring region to ignore (if there are redundant frames: sensitivity low)"
        out.append(msg)
    for a, b in run.an.camera_spans:
        if (b - a) / run.S >= 10.0:
            t0 = (run.r0 + run.an.ms(a)) / 1000.0
            t1 = min(run.r1, run.r0 + run.an.ms(b)) / 1000.0
            out.append(f"camera-like segment at {fmt_hms(t0, 0)}–{fmt_hms(t1, 0)}: everything moves; "
                       f"extraction drops to ~2 frames/min (heartbeat)")
    for seg in hot_segments:
        if 0.35 <= seg["frac"] < float(p["camera_hot_frac"]) and seg["end"] - seg["start"] >= 60.0:
            out.append(f"hot mask covered {round(100 * seg['frac'])}% of the frame at "
                       f"{fmt_hms(seg['start'], 0)}–{fmt_hms(seg['end'], 0)}; if a panel of the screen dropped out of the "
                       f"comparison, use --hot-mode off")
    if len(frames) > int(p["warn_frames_total"]):
        tok = sum(f["tokens"] for f in frames if f["same_as"] is None)
        out.append(f"{len(frames)} frames: high image cost (~{round(tok / 1000)}k tokens for images alone)")
    out.extend(run.notes)
    return out


def _samples_csv(run: _Run) -> str:
    """One row per sample, as the run as configured saw it. ``frame`` is the frame of the final list captured at
    the sample. With the union, a row can have a frame that this run did not make, or have made one that is not
    on the list: ``event`` then says so, ``plain_<kind>`` (a frame of the plain run, with the kind that it has
    there) and ``union_drop`` (a revisit that gave way to a frame of the plain run)."""
    lines = [SAMPLES_HEADER]
    m = run.merged
    tags = {d.sample: f"F{d.n:04d}" + (f"=F{d.same_as:04d}" if d.same_as else "") for d in m.decisions}
    words: dict[int, list[str]] = {d.sample: ["union_drop"] for d in m.dropped}
    for d, origin, src in zip(m.decisions, m.origin, m.source):
        if origin:
            words.setdefault(d.sample, []).append(f"{origin}_{src.kind}")
    for row in run.an.rows:
        (k, t_ms, e, cut, local, small, hot, act, pc, ppx, pbl, rc, rpx, rbl, rfr, rbb, state, stable, event, _f,
         pweak, rweak) = row
        if k in words:
            event = ";".join(([event] if event else []) + words[k])
        bb = "" if not rbb else ";".join(f"{v:.4f}" for v in rbb)
        lines.append(f"{k},{(run.r0 + t_ms) / 1000.0:.3f},{e:.4f},{cut},{local},{small},{hot:.4f},{act:.4f},{pc},{ppx},"
                     f"{pbl},{rc},{rpx},{rbl},{rfr:.4f},{bb},{state},{stable},{event},{tags.get(k, '')},{pweak},{rweak}")
    return "\n".join(lines) + "\n"


def run_frames_stage(src: str | os.PathLike, info: VideoInfo, params: dict, out_dir: str | os.PathLike,
                     progress: ProgressFn | None = None, *, video_key: str | None = None) -> dict:
    """Extract the unique frames of ``src`` into ``out_dir`` and return the frames.json dict.

    ``params`` may be raw overrides or the output of ``effective_frame_params`` (idempotent).
    ``progress`` receives ``{"stage": "frames", "done_s", "total_s", "frames"}`` about once per
    second. ``video_key`` defaults to the name of ``out_dir``'s parent (cache/<video_key>/frames-<h8>).
    Raises FFmpegNotFound, FFmpegError (decode failure) or ValueError (bad params/range).
    """
    p = effective_frame_params(params)
    src = Path(os.path.abspath(os.fspath(src)))
    out_dir = Path(os.path.abspath(os.fspath(out_dir)))
    out_dir.mkdir(parents=True, exist_ok=True)
    _clean_out_dir(out_dir)
    run = _Run(src, info, p, out_dir, progress)
    write_text(run.log_b, "")
    if p.get("sequential"):
        run.sequential()
    else:
        try:
            run.lockstep()
        except FFmpegError as exc:
            # the shared decode failed (e.g. the JPEG branch could not write): redo everything
            # with separate passes; a real decode problem fails again and is raised
            first = str(exc).splitlines()[0]
            _clean_out_dir(out_dir)
            run = _Run(src, info, p, out_dir, progress)
            write_text(run.log_b, "")
            run.notes.append(f"shared decode failed ({first}); redone in separate passes")
            run.sequential()
    run._report(force=True)
    an, merged = run.an, run.merged
    decisions = run.decisions
    missing = [d.n for d in decisions if d.same_as is None and d.n not in run.w.files]
    if missing:
        raise FFmpegError(f"{len(missing)} selected frames have no JPEG (first: {frame_id(missing[0], len(decisions))})")
    total = len(decisions)
    tokens = image_tokens((run.ow, run.oh))
    frames: list[dict] = []
    starts = [run.r0 if d.n == 1 else run.r0 + an.ms(d.start_sample) for d in decisions]
    for i, d in enumerate(decisions):
        orig = d.same_as if d.same_as is not None else d.n
        cap = _captured_ms(run.r0, run.r1, d.sample, run.S)
        end = starts[i + 1] if i + 1 < total else run.r1
        f = {"id": frame_id(d.n, total), "file": run.w.files[orig], "start": ms_to_s(starts[i]), "end": ms_to_s(end),
             "captured_at": ms_to_s(cap), "sample": d.sample, "kind": d.kind,
             "same_as": None if d.same_as is None else frame_id(d.same_as, total),
             "change": {"frac": d.frac, "bbox": [round(v, 4) for v in d.bbox], "blobs": d.blobs},
             "hot_frac": d.hot_frac, "bytes": run.w.bytes[orig], "tokens": tokens}
        if merged.origin[i]:
            f["origin"] = merged.origin[i]
        if orig in run.w.reenc:
            f["reencoded"] = True
        frames.append(f)
    density = density_report([s_to_ms(f["captured_at"]) for f in frames], (run.r0, run.r1),
                             int(round(float(p["warn_window_s"]) * 1000)))
    cell = (1.0 / an.cmp.gw, 1.0 / an.cmp.gh)
    suggestions = suggest_ignore([f["change"]["bbox"] for f in frames[1:]], total, p, cell)
    hot_segments = an.hot_segments_s(run.r0, run.r1)
    for seg in hot_segments:
        seg["start"], seg["end"] = round(seg["start"], 3), round(seg["end"], 3)
    masked_blocks = [{"frame": frame_id(b.pop("n"), total), **b}
                     for b in an.masked_blocks_s(run.r0, run.r1, merged.masked_blocks)]
    title = video_title(src)
    key = video_key or out_dir.parent.name
    doc = {
        "schema": SCHEMA_IDS["frames"],
        "algo_version": ALGO_VERSION,
        "video": info.meta(key, title) | {"path": as_posix(src)},
        "range": [ms_to_s(run.r0), ms_to_s(run.r1)],
        "sample_fps": run.S,
        "n_samples": run.used,
        "analysis_size": [run.aw, run.ah],
        "output_size": [run.ow, run.oh],
        "frames_dir": as_posix(out_dir),
        "params": frame_params_for_output(p),
        "frames": frames,
        "n_unique": sum(1 for f in frames if f["same_as"] is None),
        "hot_segments": hot_segments,
        "density": density,
        "suggested_ignore": suggestions,
        "warnings": [],
        "masked_blocks": masked_blocks,
    }
    doc["warnings"] = _warnings(run, frames, density, suggestions, hot_segments)
    write_text(out_dir / "samples.csv", _samples_csv(run))
    write_json(out_dir / "frames.json", doc)
    return doc


# --- calibration helpers -------------------------------------------------------------------

def decode_gray(src: str | os.PathLike, info: VideoInfo, params: dict | None = None, log_path: str | os.PathLike | None = None):
    """Yield the gray analysis samples (copies) of pass A, for calibrate.py / explain.py."""
    p = effective_frame_params(params)
    aw, ah = analysis_size(info, p)
    r0, r1 = frame_range_ms(info, p)
    rng = p.get("range")
    S = float(p["sample_fps"])
    max_samples = max(1, math.ceil((r1 - r0) * S / 1000.0 - 1e-9))
    cmd = gray_cmd(src, info.stream_index, S, aw, ah, flags=p["analysis_scale_flags"], skip_noref=bool(p["skip_noref"]),
                   start_s=r0 / 1000.0 if r0 > 0 else None, dur_s=(r1 - r0) / 1000.0 if rng else None)
    proc = start(cmd, log_path)
    try:
        reader = RawFrameReader(proc.stdout, aw, ah)
        n = 0
        while n < max_samples:
            g = reader.read()
            if g is None:
                break
            n += 1
            yield g.copy()
    finally:
        stop(proc)


def gray_stream_cache(src: str | os.PathLike, info: VideoInfo, params: dict | None, cache_dir: str | os.PathLike,
                      key: str) -> np.ndarray:
    """Pass A decoded once into ``cache_dir/<key>-<fps>-<range>-<aw>x<ah>.npy`` (a memmap) and
    reused by calibrate.py / explain.py to replay the Analyzer without decoding again. ``key``
    is all that ties the entry to the file: pass the video key of the cache (``cache.video_key``:
    slug + fingerprint), never the name alone."""
    import json as _json
    p = effective_frame_params(params)
    aw, ah = analysis_size(info, p)
    r0, r1 = frame_range_ms(info, p)
    tag = f"{key}-{fmt_fps_tag(p['sample_fps'])}-{r0}-{r1}-{aw}x{ah}-{p['analysis_scale_flags']}-{int(bool(p['skip_noref']))}"
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    npy, meta = cache_dir / f"{tag}.npy", cache_dir / f"{tag}.json"
    if npy.exists() and meta.exists():
        n = int(_json.loads(meta.read_text(encoding="utf-8"))["n"])
        mm = np.load(npy, mmap_mode="r")
        return mm[:n]
    S = float(p["sample_fps"])
    cap = max(1, math.ceil((r1 - r0) * S / 1000.0 - 1e-9)) + 2
    tmp = cache_dir / f"{tag}.tmp.npy"
    mm = np.lib.format.open_memmap(tmp, mode="w+", dtype=np.uint8, shape=(cap, ah, aw))
    n = 0
    for g in decode_gray(src, info, p):
        if n >= cap:
            break
        mm[n] = g
        n += 1
    mm.flush()
    del mm
    os.replace(tmp, npy)
    write_text(meta, _json.dumps({"n": n, "src": as_posix(src), "shape": [n, ah, aw]}) + chr(10))
    return np.load(npy, mmap_mode="r")[:n]


def fmt_fps_tag(fps: float) -> str:
    f = float(fps)
    return str(int(f)) if f == int(f) else str(f).replace(".", "p")
