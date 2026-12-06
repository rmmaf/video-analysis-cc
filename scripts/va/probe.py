"""ffprobe -> VideoInfo (design-deterministic.md section 3.1, "Probe").

The displayed size accounts for the sample aspect ratio and the rotation (ffmpeg autorotates
when decoding, so the frames arrive in displayed orientation). ``stream_index`` is N in
``-map 0:v:N``: the position among the video streams, skipping cover art (attached_pic).

Two durations. ``video_duration_s`` is the video track's: the stream's own, else its DURATION tag
(Matroska), else the container's, else, when the header has none (a WebM or MKV that a browser or
a recorder wrote live), the end of its last packets (``duration_from`` says which). ``duration_s``
is the timeline's, the one the ranges, the frames and the cues follow: the same, unless the audio
goes on for AUDIO_TAIL_MIN_S or more after the video, and then it ends with the audio.
"""
from __future__ import annotations

import json
import math
import os
import subprocess
from dataclasses import asdict, dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

from .common import as_posix, ms_to_s, s_to_ms
from .ffmpeg_io import CREATE_NO_WINDOW, FFmpegError, find_tool

__all__ = ["VideoInfo", "ProbeError", "probe_video", "parse_probe", "count_video_packets", "AUDIO_TAIL_MIN_S"]

# The timeline goes past the video track only when the audio goes on for this long after it. In an
# ordinary recording the two end within a fraction of a second, and such a file keeps the video's duration.
AUDIO_TAIL_MIN_S = 1.0
SCAN_TIMEOUT_S = 600          # the packet passes read the whole file


class ProbeError(FFmpegError):
    """ffprobe failed or the file has no usable video stream."""


class _NoDuration(ProbeError):
    """The header gives no duration for the video: probe_video measures it from the packets."""


@dataclass(frozen=True)
class VideoInfo:
    path: Path
    duration_s: float             # of the timeline: the video's, or up to the end of a longer audio
    width: int                    # displayed (after SAR and rotation)
    height: int
    fps_avg: float
    vfr: bool
    codec: str
    has_b_frames: bool
    stream_index: int             # N in -map 0:v:N
    rotation: int                 # 0, 90, 180 or 270 (clockwise, as displayed)
    coded_width: int = 0
    coded_height: int = 0
    sar: str = "1:1"
    pix_fmt: str = ""
    profile: str = ""
    nb_frames: int | None = None
    start_time: float = 0.0
    bit_rate: int | None = None
    has_audio: bool = False
    format_name: str = ""
    video_duration_s: float | None = None   # of the video track alone (None when built: duration_s)
    duration_from: str = ""       # what gave video_duration_s: "stream", "tag", "format" or "packets"

    def __post_init__(self) -> None:
        if self.video_duration_s is None:   # built by hand, or read from a probe.json older than the field
            object.__setattr__(self, "video_duration_s", self.duration_s)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["path"] = as_posix(self.path)
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "VideoInfo":
        known = {f for f in cls.__dataclass_fields__}
        kw = {k: v for k, v in d.items() if k in known}
        kw["path"] = Path(kw["path"])
        return cls(**kw)

    def meta(self, key: str, title: str) -> dict[str, Any]:
        """The frames.json "video" object (spec section 6)."""
        return {"path": as_posix(self.path), "title": title, "key": key, "duration_s": ms_to_s(s_to_ms(self.duration_s)),
                "width": self.width, "height": self.height, "fps_avg": self.fps_avg, "vfr": self.vfr, "codec": self.codec}


def _frac(text: Any) -> Fraction | None:
    """"30000/1001" (a frame rate) or "4:3" (ffprobe writes the aspect ratios with a colon)."""
    sep = "/" if isinstance(text, str) and "/" in text else ":"
    if not isinstance(text, str) or sep not in text:
        return None
    a, b = text.split(sep, 1)
    try:
        num, den = int(a), int(b)
    except ValueError:
        return None
    if num <= 0 or den <= 0:
        return None
    return Fraction(num, den)


def _float(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _tag_duration(tags: dict) -> float | None:
    for k, v in (tags or {}).items():
        if k.upper() == "DURATION" and isinstance(v, str) and ":" in v:
            try:
                h, m, s = v.split(":")
                return int(h) * 3600 + int(m) * 60 + float(s)
            except ValueError:
                return None
    return None


def _rotation(stream: dict) -> int:
    rot = None
    for sd in stream.get("side_data_list") or []:
        if "rotation" in sd:
            rot = _float(sd.get("rotation"))
            break
    if rot is None:
        rot = _float((stream.get("tags") or {}).get("rotate"))
    if rot is None:
        return 0
    # ffprobe reports the display matrix rotation counter-clockwise (e.g. -90 for a phone
    # video shown rotated 90 degrees clockwise); normalize to 0/90/180/270.
    return int(round(-rot / 90.0)) % 4 * 90


def _even(x: float) -> int:
    return max(2, int(round(x / 2.0)) * 2)


def _audio_end(streams: list, t0: float, packet_ends: dict[int, float] | None) -> float | None:
    """Where the audio ends on the timeline, in seconds: the latest end among the audio tracks that tell
    theirs. A stream's own duration counts from where the stream starts (``t0``: where the file does); a
    DURATION tag and the packets give the instant of the end."""
    ends = [0.0]
    for a in streams:
        if a.get("codec_type") != "audio":
            continue
        own, start = _float(a.get("duration")), _float(a.get("start_time"))
        if own and own > 0:
            ends.append(own + (max(0.0, start - t0) if start is not None else 0.0))
        else:
            ends.append(_tag_duration(a.get("tags")) or (packet_ends or {}).get(a.get("index"), 0.0) - max(0.0, t0))
    return max(ends) or None


def parse_probe(data: dict, path: str | os.PathLike, packet_ends: dict[int, float] | None = None) -> VideoInfo:
    """Build VideoInfo from ``ffprobe -show_format -show_streams -of json`` output. ``packet_ends``
    (stream index -> end of its last packets, in seconds) stands in for the durations that the header of
    a file written live does not have; without it such a file raises ProbeError."""
    streams = data.get("streams") or []
    fmt = data.get("format") or {}
    videos = [s for s in streams if s.get("codec_type") == "video"]
    pick = None
    for n, s in enumerate(videos):
        if (s.get("disposition") or {}).get("attached_pic"):
            continue
        if not s.get("width") or not s.get("height"):
            continue
        pick = (n, s)
        break
    if pick is None:
        raise ProbeError(f"no video stream in {os.fspath(path)}")
    n, s = pick
    cw, chh = int(s["width"]), int(s["height"])
    sar = _frac(s.get("sample_aspect_ratio"))
    dw = cw * float(sar) if sar and sar != 1 else float(cw)
    width, height = (_even(dw) if sar and sar != 1 else cw), chh
    rotation = _rotation(s)
    if rotation in (90, 270):
        width, height = height, width
    avg = _frac(s.get("avg_frame_rate"))
    rfr = _frac(s.get("r_frame_rate"))
    t0 = _float(fmt.get("start_time")) or 0.0       # ffmpeg's timeline starts here
    duration, source = next(((v, name) for v, name in ((_float(s.get("duration")), "stream"),
                                                       (_tag_duration(s.get("tags")), "tag"),
                                                       (_float(fmt.get("duration")), "format")) if v), (None, ""))
    if (not duration or duration <= 0) and packet_ends:
        duration, source = packet_ends.get(s.get("index"), 0.0) - max(0.0, t0), "packets"
    if not duration or duration <= 0:
        raise _NoDuration(f"unknown duration for {os.fspath(path)}")
    audio_end = _audio_end(streams, t0, packet_ends)
    timeline = audio_end if audio_end is not None and audio_end - duration >= AUDIO_TAIL_MIN_S else duration
    nb = s.get("nb_frames")
    nb_frames = int(nb) if isinstance(nb, str) and nb.isdigit() else None
    fps = avg or rfr
    if fps is None and nb_frames:
        fps = Fraction(nb_frames) / Fraction(duration).limit_denominator(1000000)
    fps_avg = round(float(fps), 3) if fps else 0.0
    vfr = bool(avg and rfr and avg != rfr)
    br = s.get("bit_rate") or fmt.get("bit_rate")
    return VideoInfo(
        path=Path(os.path.abspath(os.fspath(path))), duration_s=round(float(timeline), 6), width=int(width),
        height=int(height), fps_avg=fps_avg, vfr=vfr, codec=str(s.get("codec_name") or ""),
        has_b_frames=int(s.get("has_b_frames") or 0) > 0, stream_index=n, rotation=rotation,
        coded_width=cw, coded_height=chh, sar=str(s.get("sample_aspect_ratio") or "1:1"),
        pix_fmt=str(s.get("pix_fmt") or ""), profile=str(s.get("profile") or ""), nb_frames=nb_frames,
        start_time=_float(s.get("start_time")) or 0.0, bit_rate=int(br) if isinstance(br, str) and br.isdigit() else None,
        has_audio=any(x.get("codec_type") == "audio" for x in streams), format_name=str(fmt.get("format_name") or ""),
        video_duration_s=round(float(duration), 6), duration_from=source)


def _packet_ends(path: str | os.PathLike, *, tail: bool) -> dict[int, float]:
    """Stream index -> end of its last packets, in seconds (the latest pts + duration), for a file whose
    header has no duration. ``tail``: only what follows the last keyframe, by seeking past the end: one
    pass over the file with a few lines of output (0.6 to 1.6 s on a 2 h, 1.9 GB WebM here, against
    2.4 to 3.3 s and 216,000 lines for every video packet). The exit code is not looked at: a file that
    is still being written ends in the middle of a packet, after everything that could be read."""
    cmd = [find_tool("ffprobe"), "-v", "error"]
    if tail:
        cmd += ["-read_intervals", "9999999%"]
    cmd += ["-show_entries", "packet=stream_index,pts_time,duration_time", "-of", "csv=p=0:nk=0", os.fspath(path)]
    try:
        out = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=SCAN_TIMEOUT_S,
                             creationflags=CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired as exc:
        raise ProbeError(f"ffprobe timed out measuring the duration of {os.fspath(path)}") from exc
    ends: dict[int, float] = {}
    for line in out.stdout.decode("utf-8", "replace").splitlines():
        row = dict(item.split("=", 1) for item in line.split(",") if "=" in item)
        pts = _float(row.get("pts_time"))
        if pts is None or not row.get("stream_index", "").isdigit():
            continue
        n = int(row["stream_index"])
        ends[n] = max(ends.get(n, 0.0), pts + max(0.0, _float(row.get("duration_time")) or 0.0))
    return ends


def count_video_packets(path: str | os.PathLike, stream_index: int) -> tuple[int | None, int | None]:
    """(packets the header announces, packets that can be read) for video stream N of ``path``; None for
    what ffprobe does not tell (Matroska announces none). One pass over the file, without decoding: the
    frames stage asks when the video stopped early and ffmpeg reported nothing, as it does for a file cut
    exactly between two packets."""
    cmd = [find_tool("ffprobe"), "-v", "error", "-select_streams", f"v:{int(stream_index)}", "-count_packets",
           "-show_entries", "stream=nb_frames,nb_read_packets", "-of", "json", os.fspath(path)]
    try:
        out = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=SCAN_TIMEOUT_S,
                             creationflags=CREATE_NO_WINDOW)
        doc = json.loads(out.stdout.decode("utf-8", "replace"))
        s = doc["streams"][0]
        announced, read = s.get("nb_frames"), s.get("nb_read_packets")
    except (subprocess.TimeoutExpired, ValueError, LookupError, TypeError, AttributeError):
        return None, None
    return (int(announced) if isinstance(announced, str) and announced.isdigit() else None,
            int(read) if isinstance(read, str) and read.isdigit() else None)


def probe_video(path: str | os.PathLike) -> VideoInfo:
    """Run ffprobe on ``path`` (argument list, no shell) and return its VideoInfo.

    Raises FFmpegNotFound when ffprobe is missing and ProbeError when the file cannot be read
    or has no video stream. A file without a duration in its header costs a second ffprobe pass,
    over its packets."""
    cmd = [find_tool("ffprobe"), "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
           os.fspath(path)]
    try:
        out = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=120,
                             creationflags=CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired as exc:
        raise ProbeError(f"ffprobe timed out on {os.fspath(path)}") from exc
    if out.returncode != 0:
        raise ProbeError(f"ffprobe failed on {os.fspath(path)}", out.stderr.decode("utf-8", "replace")[-1500:])
    try:
        data = json.loads(out.stdout.decode("utf-8", "replace"))
    except json.JSONDecodeError as exc:
        raise ProbeError(f"ffprobe returned invalid JSON for {os.fspath(path)}") from exc
    try:
        return parse_probe(data, path)
    except _NoDuration:
        pass
    for tail in (True, False):   # the whole list only when the seek to the end brought nothing of the video
        try:
            return parse_probe(data, path, _packet_ends(path, tail=tail))
        except _NoDuration:
            pass
    raise ProbeError(f"unknown duration for {os.fspath(path)}")
