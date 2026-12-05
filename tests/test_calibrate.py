"""scripts/calibrate.py --cache-stream: whose stream the cache gives back.

No ffmpeg here: the probe and the decoder are simulated. A "video" is a text file with its duration and the
seconds at which its screen changes, and it decodes to one pattern of bands per screen, so the number of frames
a sweep finds says which file its stream came from."""
import json
from pathlib import Path

import numpy as np
import pytest

import calibrate
from va import extract
from va.common import slugify
from va.dedup import effective_frame_params
from va.probe import VideoInfo


def slides(path: Path, *changes_s: float, duration_s: float = 20.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"duration_s": duration_s, "changes_s": changes_s}), encoding="utf-8")
    return path


@pytest.fixture
def sweep(monkeypatch, tmp_path):
    """``sweep(video, *args)``: one run of calibrate.py on the central folder of the test -> the number of frames
    found. ``sweep.decoded`` lists the files decoded (not read from the cache); ``sweep.cache`` is the folder."""
    decoded: list[Path] = []

    def probe(path):
        spec = json.loads(Path(path).read_text(encoding="utf-8"))
        return VideoInfo(path=Path(path), duration_s=spec["duration_s"], width=160, height=96, fps_avg=10.0, vfr=False,
                         codec="h264", has_b_frames=False, stream_index=0, rotation=0)

    def decode(src, info, params=None, log_path=None):
        spec = json.loads(Path(src).read_text(encoding="utf-8"))
        decoded.append(Path(src))
        aw, ah = extract.analysis_size(info, params)
        fps = float(effective_frame_params(params)["sample_fps"])
        for k in range(int(info.duration_s * fps)):
            screen = sum(1 for t in spec["changes_s"] if t <= k / fps)
            rows = (np.arange(ah) // (4 * (screen + 1))) % 2       # dark and light bands, wider on each screen
            yield np.repeat((40 + 180 * rows).astype(np.uint8)[:, None], aw, axis=1)

    monkeypatch.setattr(calibrate, "probe_video", probe)
    monkeypatch.setattr(calibrate, "decode_gray", decode)          # a sweep without --cache-stream
    monkeypatch.setattr(extract, "decode_gray", decode)            # with it: gray_stream_cache decodes
    home = tmp_path / "central"

    def run(video, *args):
        out = tmp_path / "sweep.json"
        assert calibrate.main([str(video), "--home", str(home), "--json-out", str(out), *args]) == 0
        return json.loads(out.read_text(encoding="utf-8"))["results"][0]["n_frames"]

    run.decoded = decoded
    run.cache = home / "debug" / "calib"
    return run


def test_cache_stream_is_kept_per_file_not_per_name(sweep, tmp_path):
    """Two files with the same name in different folders are two videos. The stream was kept under the slug
    of the name alone, so the sweep of the second one replayed the first one's stream and reported its frames."""
    one = slides(tmp_path / "turma a" / "aula.mp4")                      # a single screen: 1 frame
    four = slides(tmp_path / "turma b" / "aula.mp4", 5, 10, 15)          # the screen changes 3 times: 4 frames
    assert (sweep(one), sweep(four)) == (1, 4)                           # decoded on each sweep: the reference
    assert (sweep(one, "--cache-stream"), sweep(four, "--cache-stream")) == (1, 4)
    assert len(list(sweep.cache.glob("*.npy"))) == 2
    sweep.decoded.clear()                                                # later sweeps: each file reads its own
    assert (sweep(four, "--cache-stream"), sweep(one, "--cache-stream")) == (4, 1) and sweep.decoded == []


def test_cache_stream_tells_long_names_apart_and_sees_a_changed_file(sweep, tmp_path):
    """The slug is cut at 24 characters: two long names that begin alike have the same one. And a file written
    again under its name is another video: the stream of the old bytes is not replayed."""
    monday = slides(tmp_path / "aula de teste com um nome bem comprido, turma de segunda.mp4")
    wednesday = slides(tmp_path / "aula de teste com um nome bem comprido, turma de quarta.mp4", 4, 8, 12, 16)
    assert slugify(monday.stem) == slugify(wednesday.stem)
    assert (sweep(monday, "--cache-stream"), sweep(wednesday, "--cache-stream")) == (1, 5)
    slides(monday, 6, 12)                                               # edited: another size, another time
    sweep.decoded.clear()
    assert sweep(monday, "--cache-stream") == 3 and [p.name for p in sweep.decoded] == [monday.name]
    assert sweep(monday, "--cache-stream") == 3 and len(sweep.decoded) == 1    # and from then on, the cache
