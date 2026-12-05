"""Durations and the end of the extraction, on small clips made here (design-deterministic.md 3.1 and 3.4).

Every frame of a clip carries its own number as a barcode in a band at the top, so a test can tell which
source frame an image shows; below the band, a block moves at known instants (the "slides"). The band
changes on every frame and stays out of the comparison (``ignore_regions``).
"""
import io
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from va.contracts import check_frames
from va.extract import frame_range_ms, run_frames_stage
from va.ffmpeg_io import FFmpegError, seek_jpeg_cmd
from va.probe import VideoInfo, parse_probe, probe_video
from va.vtt import parse_vtt_bytes

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                                reason="needs ffmpeg and ffprobe on PATH")

W, H, FPS = 640, 360, 30
BITS, BAND_PX = 12, 40
CELL = W // (BITS + 2)                   # one empty cell on each side of the barcode
BAND = [0.0, 0.0, 1.0, 0.12]             # ignore_regions: the barcode band
CHANGES = (5.0, 12.0)                    # the block moves at these instants
X264 = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-g", "60", "-bf", "0", "-pix_fmt", "yuv420p"]
VP8 = ["-c:v", "libvpx", "-deadline", "realtime", "-cpu-used", "8", "-b:v", "400k", "-g", "60"]
FAST = ("-movflags", "+faststart")
LIVE_WEBM = ("-f", "webm", "-live", "1")         # what a browser writes: no duration in the header
LIVE_MKV = ("-f", "matroska", "-live", "1")
FFMPEG = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y"]

VTT = b"""WEBVTT

00:00:01.000 --> 00:00:03.000
Ana: primeira fala.

00:00:18.500 --> 00:00:20.300
Bruno: fala que passa um pouco do fim do video.

00:00:20.200 --> 00:00:20.350
Ana: tchau.

00:00:21.000 --> 00:00:24.000
Bruno: fala depois do fim do video, ainda com audio.
"""


def numbered_frame(i: int, changes=CHANGES, fps: float = FPS) -> np.ndarray:
    """Frame ``i``: its number in binary in the band (white = 1) and the block of the current "slide"."""
    n = sum(1 for c in changes if i / fps >= c) % 4
    b = np.full((H, W, 3), 60 + 40 * n, np.uint8)
    b[120:300, 60 + 130 * n:170 + 130 * n] = 250
    b[:BAND_PX] = 0
    for k in range(BITS):
        if (i >> k) & 1:
            b[4:BAND_PX - 4, (k + 1) * CELL + 4:(k + 2) * CELL - 4] = 255
    return b


def frame_number(image) -> int:
    """The number in the barcode of a JPEG of a numbered clip (a path or the bytes)."""
    with Image.open(io.BytesIO(image) if isinstance(image, bytes) else image) as im:
        g = np.asarray(im.convert("L"))
    h, w = g.shape
    band = g[h * 8 // H:h * (BAND_PX - 8) // H]
    return sum(1 << k for k in range(BITS)
               if band[:, w * ((k + 1) * CELL + 10) // W:w * ((k + 2) * CELL - 10) // W].mean() > 127)


def encode(out: Path, seconds: float, *, audio_s: float | None = None, video=X264, tail=FAST, changes=CHANGES,
           fps: float = FPS) -> Path:
    """A numbered clip of ``seconds``, with a tone of ``audio_s`` seconds as its audio track."""
    cmd = FFMPEG + ["-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", f"{fps:g}", "-i", "-"]
    if audio_s:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=330:sample_rate=16000:duration={audio_s:g}",
                "-c:a", "aac", "-b:a", "48k"]
    proc = subprocess.Popen(cmd + [*video, *tail, str(out)], stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        for i in range(int(round(seconds * fps))):
            proc.stdin.write(numbered_frame(i, changes, fps).tobytes())
        proc.stdin.close()
        err = proc.stderr.read()
        rc = proc.wait()
    finally:
        if proc.poll() is None:
            proc.kill()
    assert rc == 0, err.decode("utf-8", "replace")[-800:]
    return out


def without_track_durations(src: Path, out: Path) -> Path:
    """A copy of a Matroska file whose tracks do not tell their duration (the muxer's DURATION tags renamed):
    only the container's, which is that of the longer track, is left."""
    out.write_bytes(src.read_bytes().replace(b"DURATION", b"DURATIOX"))
    return out


def packet_ends(src: Path) -> list[int]:
    """The byte offsets where the packets of ``src`` end."""
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "packet=pos,size", "-of", "csv=p=0", str(src)],
                         capture_output=True, check=True).stdout.decode()
    return sorted(int(pos) + int(size) for pos, size in (line.split(",")[:2] for line in out.split()) if pos.isdigit())


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    """``clip(name)`` -> the file, made on first use."""
    folder = tmp_path_factory.mktemp("clips")
    made: dict = {}
    recipes = {
        # audio that ends with the video (0.4 s later): what a recording normally looks like
        "ordinary": lambda: encode(folder / "ordinary.mp4", 20.0, audio_s=20.4),
        "long_audio": lambda: encode(folder / "long_audio.mp4", 20.0, audio_s=25.0),
        "live_webm": lambda: encode(folder / "live.webm", 10.0, video=VP8, tail=LIVE_WEBM),
        "live_mkv_long_audio": lambda: encode(folder / "live.mkv", 20.0, audio_s=25.0, tail=LIVE_MKV),
        "short_video_mkv": lambda: encode(folder / "short_video.mkv", 12.0, audio_s=20.0, tail=()),
    }

    def get(name: str) -> Path:
        if name not in made:
            made[name] = recipes[name]()
        return made[name]

    return get


def extract(src: Path, out: Path, params: dict | None = None, info=None):
    info = info or probe_video(src)
    return run_frames_stage(src, info, {"ignore_regions": [BAND], **(params or {})}, out), info


def rows(doc: dict) -> list[tuple]:
    return [(f["id"], f["start"], f["end"], f["sample"], f["kind"]) for f in doc["frames"]]


# --- an ordinary file -----------------------------------------------------------------------------

def test_ordinary_file_keeps_its_duration_frames_and_cues(clip, tmp_path):
    """Pinned before the probe learned the second duration: a file whose audio ends with the video (here
    0.4 s later) has the video's duration, the same samples, the same intervals and the same cues."""
    doc, info = extract(clip("ordinary"), tmp_path / "frames")
    assert info.duration_s == 20.0 and (info.width, info.height, info.fps_avg, info.has_audio) == (640, 360, 30.0, True)
    assert check_frames(doc) == []
    assert doc["video"]["duration_s"] == 20.0 and doc["range"] == [0.0, 20.0] and doc["n_samples"] == 40
    assert doc["warnings"] == []
    assert rows(doc) == [("F0001", 0.0, 5.0, 2, "first"), ("F0002", 5.0, 12.0, 12, "settled"),
                         ("F0003", 12.0, 20.0, 26, "settled")]
    assert [f["file"] for f in doc["frames"]] == ["F0001_000001.jpg", "F0002_000006.jpg", "F0003_000013.jpg"]
    # the images are the same as ever: sample k shows the last source frame before (k + 0.5) / 2 s
    assert [frame_number(tmp_path / "frames" / f["file"]) for f in doc["frames"]] == [37, 187, 397]
    cues = parse_vtt_bytes(VTT, {}, duration_s=info.duration_s)
    assert [(c["start"], c["end"]) for c in cues["cues"]] == [(1.0, 3.0), (18.5, 20.0)]
    assert sum("2 cue(s) start after the end of the video (00:00:20.0) and were dropped" in w
               for w in cues["warnings"]) == 1


def test_ordinary_file_has_one_duration(clip):
    info = probe_video(clip("ordinary"))
    assert (info.duration_s, info.video_duration_s, info.duration_from) == (20.0, 20.0, "stream")
    # built by hand or read from an older probe.json: the video's duration is the timeline's
    old = VideoInfo.from_dict({k: v for k, v in info.to_dict().items()
                               if k not in ("video_duration_s", "duration_from")})
    assert old.video_duration_s == old.duration_s == 20.0


# --- captured_at (B6) -----------------------------------------------------------------------------

@pytest.mark.parametrize("params, n", [({}, 3), ({"range": [5.3, 15.9]}, 2)], ids=["whole", "range-off-grid"])
def test_captured_at_is_within_a_source_frame_of_the_image(clip, tmp_path, params, n):
    """The barcode of each JPEG says which source frame it shows: captured_at is that frame's instant, or
    less than one source frame (1/30 s) after it, never before."""
    doc, _ = extract(clip("ordinary"), tmp_path / "frames", params)
    assert check_frames(doc) == [] and len(doc["frames"]) == n
    for f in doc["frames"]:
        shown = frame_number(tmp_path / "frames" / f["file"]) / FPS
        assert 0.0 <= f["captured_at"] - shown < 1.0 / FPS, (f["id"], f["captured_at"], shown)


def test_repair_jpeg_shows_the_same_frame_as_the_grid(clip):
    """The last-resort repair seeks to the sample's instant and keeps the grid's filter: same image."""
    src = clip("ordinary")
    for k in (0, 13, 39):
        cmd = seek_jpeg_cmd(src, 0, k / 2.0, W, H, 3, grid_fps=2.0, skip_noref=True)
        out = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, check=True).stdout
        assert frame_number(out) == 15 * k + 7, k


# --- a file cut short (B2) --------------------------------------------------------------------------

def test_mp4_cut_at_60_percent_is_an_error(clip, tmp_path):
    """A download stopped at 60%: the header still says 20 s, the video stops at ~12 s."""
    data = clip("ordinary").read_bytes()
    cut = tmp_path / "cut.mp4"
    cut.write_bytes(data[:len(data) * 6 // 10])
    assert probe_video(cut).duration_s == 20.0
    with pytest.raises(FFmpegError, match=r"the video stops at 00:00:1\d\.\d of 00:00:20\.0: .*"
                                          r"\(a truncated, incomplete or damaged file\)"):
        extract(cut, tmp_path / "frames")


def test_mp4_cut_between_two_packets_is_an_error(clip, tmp_path):
    """Cut exactly where a packet ends, ffmpeg 6.1 reads the file without a word and exits 0: the packets
    that the header announces and the file does not hold give it away."""
    src = clip("ordinary")
    data = src.read_bytes()
    end = min(packet_ends(src), key=lambda e: abs(e - len(data) * 6 // 10))
    cut = tmp_path / "cut.mp4"
    cut.write_bytes(data[:end])
    with pytest.raises(FFmpegError, match=r"the video stops at .*\(a truncated, incomplete or damaged file\)"):
        extract(cut, tmp_path / "frames")


def test_video_track_ending_cleanly_before_the_file_is_a_warning(clip, tmp_path):
    """12 s of video and 20 s of audio in a Matroska file whose tracks do not tell their duration: only the
    container's (the audio's) is known, and the video ends 8 s before it without any error."""
    src = without_track_durations(clip("short_video_mkv"), tmp_path / "short_video.mkv")
    info = probe_video(src)
    assert info.duration_from == "format" and info.video_duration_s == info.duration_s and info.duration_s > 19.9
    doc, _ = extract(src, tmp_path / "frames", info=info)
    assert check_frames(doc) == [] and doc["range"] == [0.0, info.duration_s]
    assert doc["n_samples"] == 24 and doc["frames"][-1]["end"] == info.duration_s
    early = [w for w in doc["warnings"] if w.startswith("the video track ends at 00:00:12.0, ")]
    assert len(early) == 1 and early[0].endswith("before the end that the file announces (00:00:20.1); "
                                                 "the last frame covers the rest"), doc["warnings"]


# --- audio longer than the video (B5) ---------------------------------------------------------------

def test_audio_longer_than_the_video_keeps_the_last_speech(clip, tmp_path):
    """Audio 5 s longer than the video: the timeline ends with the audio, the last frame covers the tail,
    and the speech after the end of the video stays."""
    doc, info = extract(clip("long_audio"), tmp_path / "frames")
    assert (info.duration_s, info.video_duration_s, info.duration_from) == (25.0, 20.0, "stream")
    assert check_frames(doc) == [] and doc["warnings"] == []
    assert doc["video"]["duration_s"] == 25.0 and doc["range"] == [0.0, 25.0] and doc["n_samples"] == 40
    assert rows(doc) == [("F0001", 0.0, 5.0, 2, "first"), ("F0002", 5.0, 12.0, 12, "settled"),
                         ("F0003", 12.0, 25.0, 26, "settled")]
    cues = parse_vtt_bytes(VTT, {}, duration_s=info.duration_s)
    assert [c["start"] for c in cues["cues"]] == [1.0, 18.5, 20.2, 21.0] and cues["cues"][1]["end"] == 20.3
    assert not [w for w in cues["warnings"] if "after the end" in w]
    with pytest.raises(ValueError, match="starts after the end of the video track"):
        frame_range_ms(info, {"range": [21.0, None]})


def test_cue_just_past_the_end_does_not_suggest_an_offset():
    """A cue that starts within the second after the end is the last speech of an audio a little longer
    than the video, not a sign of shifted subtitles; one well past the end still suggests --vtt-offset."""
    both = parse_vtt_bytes(VTT, {}, duration_s=20.0)
    assert [w for w in both["warnings"] if "after the end" in w] == [
        "subtitles: 2 cue(s) start after the end of the video (00:00:20.0) and were dropped; you may need "
        "--vtt-offset (e.g. #3 00:00:20.2, #4 00:00:21.0)"]
    only_near = parse_vtt_bytes(VTT.split(b"\n\n00:00:21.000")[0] + b"\n", {}, duration_s=20.0)
    assert [w for w in only_near["warnings"] if "after the end" in w] == [
        "subtitles: 1 cue(s) start after the end of the video (00:00:20.0) and were dropped (e.g. #3 00:00:20.2)"]


# --- no duration in the header (B9) -----------------------------------------------------------------

def test_webm_without_duration_is_accepted(clip, tmp_path):
    """A WebM written live, as a browser does: no duration in the header, measured from the packets."""
    src = clip("live_webm")
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(src)],
                         capture_output=True, check=True).stdout.decode().strip()
    assert out == "N/A"
    doc, info = extract(src, tmp_path / "frames")
    assert info.duration_from == "packets" and abs(info.duration_s - 10.0) < 0.05
    assert check_frames(doc) == [] and doc["warnings"] == [] and doc["n_samples"] == 20
    assert rows(doc)[:2] == [("F0001", 0.0, 5.0, 2, "first"), ("F0002", 5.0, info.duration_s, 12, "settled")]


def test_live_matroska_measures_the_audio_from_its_packets(clip):
    info = probe_video(clip("live_mkv_long_audio"))
    assert info.duration_from == "packets" and abs(info.video_duration_s - 20.0) < 0.05
    assert abs(info.duration_s - 25.0) < 0.1


def test_file_still_being_recorded_is_a_warning(clip, tmp_path):
    """Probed while the recording was at its middle, extracted after it went on: the frames stop at what
    the probe saw, with a warning."""
    data = clip("live_webm").read_bytes()
    src = tmp_path / "gravando.webm"
    src.write_bytes(data[:len(data) // 2])
    info = probe_video(src)
    assert info.duration_from == "packets" and 2.0 < info.duration_s < 8.0
    with src.open("ab") as f:
        f.write(data[len(data) // 2:])
    doc, _ = extract(src, tmp_path / "frames", info=info)
    assert check_frames(doc) == [] and doc["range"] == [0.0, info.duration_s]
    grew = [w for w in doc["warnings"] if w.startswith("the file grew while it was being read")]
    assert len(grew) == 1 and "run again when the recording is finished" in grew[0], doc["warnings"]


# --- pixel aspect ratio (B3) ------------------------------------------------------------------------

@pytest.mark.parametrize("sar, width", [("4:3", 1920), ("4/3", 1920), ("1:1", 1440), ("0:1", 1440), (None, 1440)])
def test_parse_probe_reads_the_sample_aspect_ratio(sar, width):
    stream = {"codec_type": "video", "codec_name": "h264", "width": 1440, "height": 1080, "avg_frame_rate": "25/1",
              "r_frame_rate": "25/1", "duration": "10.000000", "sample_aspect_ratio": sar}
    info = parse_probe({"streams": [stream], "format": {"duration": "10.000000"}}, "hdv.mp4")
    assert (info.width, info.height, info.coded_width) == (width, 1080, 1440)


# --- density (B10) ----------------------------------------------------------------------------------

def test_short_busy_clip_has_no_density_warning(tmp_path):
    """5 frames in 10 s is 30 a minute, but a rate per minute says nothing about a clip that short."""
    src = encode(tmp_path / "busy10.mp4", 10.0, changes=(2.0, 4.0, 6.0, 8.0), fps=10)
    doc, _ = extract(src, tmp_path / "frames")
    assert len(doc["frames"]) == 5 and doc["density"]["frames_per_min"] == 30.0
    assert not [w for w in doc["warnings"] if w.startswith("high density")]


def test_busy_minute_has_the_density_warning(tmp_path):
    src = encode(tmp_path / "busy60.mp4", 60.0, changes=tuple(2.5 * i for i in range(1, 24)), fps=5)
    doc, _ = extract(src, tmp_path / "frames")
    assert len(doc["frames"]) == 24
    assert [w for w in doc["warnings"] if w.startswith("high density: 24.0 frames/min in the video (limit 12)")]
