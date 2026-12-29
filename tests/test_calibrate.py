"""scripts/calibrate.py: whose stream --cache-stream gives back, the union of the two runs in the results of a
sweep, and how often a sweep runs the engine.

No ffmpeg here: the probe and the decoder are simulated. For the stream cache a "video" is a text file with its
duration and the seconds at which its screen changes, and it decodes to one pattern of bands per screen, so the
number of frames a sweep finds says which file its stream came from. For the union and the engine runs (from
"the union in a sweep" on) the video decodes to the drawn screens that the test gives, 2 samples a second."""
import gc
import json
import weakref
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import calibrate
from test_union import beside_webcam, earlier_first, engines, fed, moved_reference, smaller_pending, span
from va import dedup, extract, union
from va.common import slugify
from va.dedup import Analyzer, effective_frame_params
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
    one = slides(tmp_path / "class a" / "lesson.mp4")                    # a single screen: 1 frame
    four = slides(tmp_path / "class b" / "lesson.mp4", 5, 10, 15)        # the screen changes 3 times: 4 frames
    assert (sweep(one), sweep(four)) == (1, 4)                           # decoded on each sweep: the reference
    assert (sweep(one, "--cache-stream"), sweep(four, "--cache-stream")) == (1, 4)
    assert len(list(sweep.cache.glob("*.npy"))) == 2
    sweep.decoded.clear()                                                # later sweeps: each file reads its own
    assert (sweep(four, "--cache-stream"), sweep(one, "--cache-stream")) == (4, 1) and sweep.decoded == []


def test_cache_stream_tells_long_names_apart_and_sees_a_changed_file(sweep, tmp_path):
    """The slug is cut at 24 characters: two long names that begin alike have the same one. And a file written
    again under its name is another video: the stream of the old bytes is not replayed."""
    monday = slides(tmp_path / "a test lesson with a very long name, monday group.mp4")
    wednesday = slides(tmp_path / "a test lesson with a very long name, wednesday group.mp4", 4, 8, 12, 16)
    assert slugify(monday.stem) == slugify(wednesday.stem)
    assert (sweep(monday, "--cache-stream"), sweep(wednesday, "--cache-stream")) == (1, 5)
    slides(monday, 6, 12)                                               # edited: another size, another time
    sweep.decoded.clear()
    assert sweep(monday, "--cache-stream") == 3 and [p.name for p in sweep.decoded] == [monday.name]
    assert sweep(monday, "--cache-stream") == 3 and len(sweep.decoded) == 1    # and from then on, the cache


# --- the union in a sweep --------------------------------------------------------------------------

FOUR = "block_compare=false,true;union=false,true"       # the four lists of a recording, in this order:
FOUR_COMBOS = [{"block_compare": b, "union": u} for b in (False, True) for u in (False, True)]
NO_BLOCKS = " | union: not at work (no block_compare)"


def words(v):
    """The id of a test: its command-line arguments."""
    return " ".join(v) if isinstance(v, tuple) else ""


@lru_cache(maxsize=4)          # a scene is 50 MB of screens: not all of them until the end
def drawn(scene):
    """The screens of a scene of test_union.py, drawn once, and the parameters that it needs."""
    return scene()


@lru_cache(maxsize=None)
def small_screens():
    """20 s of a small screen that changes at 10 s: the cheapest video where only the number of runs matters."""
    return [np.repeat((40 + 180 * (np.arange(96) // (4 + 4 * (k >= 20)) % 2)).astype(np.uint8)[:, None], 160, axis=1)
            for k in range(40)]


@pytest.fixture
def replay(monkeypatch, tmp_path, capsys):
    """``replay(frames, *args)``: a sweep over a video that decodes to ``frames`` (2 samples a second; with
    sample_fps=1 every other one) -> the results of --json-out. ``replay.lines``: the line printed for each
    combination. ``replay.finished``: the parameters of each run of the engine, in order (an Analyzer that is not
    finished ran nothing: the one that the merge reads masks from). ``replay.fed``: the samples that each Analyzer
    got, that one included. ``replay.alive()``: the Analyzers still in memory. ``replay.decoded``: how many times
    the video was decoded. The clock of the sweep moves on by one second each time that it is read, so a
    decode or one run of the engine takes 1 s."""
    shown: list = []
    made: list = []

    class Counted(Analyzer):
        def __init__(self, *args, **kw):
            super().__init__(*args, **kw)
            self.index = len(run.fed)
            run.fed.append(0)
            made.append(weakref.ref(self))

        def push(self, gray):
            run.fed[self.index] += 1
            return super().push(gray)

        def finish(self):
            run.finished.append(self.p)
            return super().finish()

    def probe(path):
        h, w = shown[0].shape
        return VideoInfo(path=Path(path), duration_s=len(shown) / 2, width=w, height=h, fps_avg=10.0, vfr=False,
                         codec="h264", has_b_frames=False, stream_index=0, rotation=0)

    def decode(src, info, params=None, log_path=None):
        run.decoded += 1
        assert extract.analysis_size(info, params) == (info.width, info.height)      # the screens as they are drawn
        fps = effective_frame_params(params)["sample_fps"]
        assert fps in (1.0, 2.0)
        r0, r1 = extract.frame_range_ms(info, params)
        yield from shown[r0 // 500:r1 // 500:int(2 / fps)]

    def alive():
        gc.collect()
        return sum(1 for r in made if r() is not None)

    def run(frames, *args):
        shown[:] = frames
        run.finished, run.fed, run.decoded = [], [], 0
        video, out = tmp_path / "drawn.mp4", tmp_path / "drawn.json"
        if not video.exists():              # written once: the cached stream belongs to this file at this time
            video.touch()
        capsys.readouterr()
        assert calibrate.main([str(video), "--home", str(tmp_path / "home"), "--json-out", str(out), *args]) == 0
        results = json.loads(out.read_text(encoding="utf-8"))["results"]
        run.lines = capsys.readouterr().out.splitlines()[1:]
        assert len(run.lines) == len(results)
        return results

    ticks = iter(range(10 ** 6))
    monkeypatch.setattr(calibrate, "time", SimpleNamespace(perf_counter=lambda: float(next(ticks))))
    monkeypatch.setattr(calibrate, "Analyzer", Counted)
    monkeypatch.setattr(calibrate, "probe_video", probe)
    monkeypatch.setattr(calibrate, "decode_gray", decode)
    monkeypatch.setattr(extract, "decode_gray", decode)
    run.alive = alive
    return run


def test_the_four_lists_of_a_recording_say_what_the_union_added(replay):
    """The run without the block comparison has the short state (76 s) and not the edit (61 s), the run with it the
    edit and not the state, their union both. Without the block comparison the union changes nothing."""
    frames, _ = drawn(moved_reference)
    results = replay(frames, "--grid", FOUR)
    assert [r["params"] for r in results] == FOUR_COMBOS and {r["n_samples"] for r in results} == {230}
    assert [r["captured"] for r in results] == [[1.0, 76.0, 96.0], [1.0, 76.0, 96.0], [1.0, 61.0, 96.0],
                                                [1.0, 61.0, 76.0, 96.0]]
    assert [(r["n_frames"], r["n_unique"]) for r in results] == [(3, 3), (3, 3), (3, 3), (4, 4)]
    assert [r["kinds"] for r in results] == [{"first": 1, "settled": n} for n in (2, 2, 2, 3)]
    # over 115 s; no minute has the frames of 1 and 61 s, so the busiest one of the union begins at 61 s
    assert [(r["frames_per_min"], r["max_per_min"]) for r in results] == [(1.6, 2), (1.6, 2), (1.6, 2), (2.1, 3)]
    assert [r["union"] for r in results] == [False, False, False, True]
    assert [r.get("added_by_union") for r in results] == [None, None, None, {
        "images": 1, "revisits": 0, "captured": [76.0], "n_plain": 3, "dropped": 0}]
    assert "| union" not in replay.lines[0]
    assert replay.lines[1].endswith(NO_BLOCKS)
    assert "| union" not in replay.lines[2]
    assert replay.lines[3].endswith(" | union +1 img +0 rev")
    assert "n=   4 uniq=   4 fpm=  2.1 max=  3 " in replay.lines[3]


def test_a_revisit_that_the_union_added_is_not_counted_as_an_image(replay):
    """A menu that opens and closes: the added picture of the menu, and the frame of the return, which has none."""
    [res] = replay(drawn(smaller_pending)[0])
    assert res["added_by_union"] == {"images": 1, "revisits": 1, "captured": [76.0, 77.5], "n_plain": 4, "dropped": 0}
    assert (res["n_frames"], res["n_unique"]) == (5, 4) and replay.lines[0].endswith(" | union +1 img +1 rev")
    assert "n=   5 uniq=   4 " in replay.lines[0]


def test_the_revisits_that_the_union_dropped_are_counted(replay, monkeypatch):
    """A frame of the first run that gave way to an added picture is not on the list: the result says how many."""
    def dropping(*args, merge=union.merge, **kw):
        m = merge(*args, **kw)
        m.dropped = m.decisions[:2]
        return m
    monkeypatch.setattr(union, "merge", dropping)
    [res] = replay(drawn(moved_reference)[0])
    assert res["added_by_union"]["dropped"] == 2


@pytest.mark.parametrize("args, note", [
    (("--set", "union=false"), None),
    (("--set", "union=false", "--set", "block_compare=false"), None),
    (("--set", "union=false", "--hot-mode", "off"), None),
    (("--set", "block_compare=false"), "no block_compare"),
    (("--hot-mode", "off"), "hot_mode off"),
    (("--hot-mode", "global"), "hot_mode global"),
    (("--set", "hot_mode=off"), "hot_mode off"),
], ids=words)
def test_a_line_says_why_the_union_is_not_at_work_unless_it_was_turned_off(replay, args, note):
    [res] = replay(small_screens(), *args)
    assert res["params"] == {}                       # those of the grid; what --set gives is the "base" of the sweep
    assert res["union"] is False and "added_by_union" not in res and len(replay.finished) == 1
    if note is None:
        assert "| union" not in replay.lines[0]
    else:
        assert replay.lines[0].endswith(f" | union: not at work ({note})")


def test_with_another_hot_mode_the_list_is_the_one_of_a_single_run(replay):
    """Off or global, the union on by default changes no number, and the two modes do not share a run (the engine
    is given hot_mode "off" in both: what differs is the static mask)."""
    grid = "hot_mode=off,global;union=true,false"
    results = replay(drawn(moved_reference)[0], "--grid", grid)
    off, off_alone, everywhere, everywhere_alone = [r["captured"] for r in results]
    assert off == off_alone and everywhere == everywhere_alone and off != everywhere
    assert [r["hot_mode"] for r in results] == ["off", "off", "global", "global"]
    assert [p["hot_mode"] for p in replay.finished] == ["off", "off"]


def between_large_webcams():
    """The short state of moved_reference, with webcams of the timeline over half of the screen."""
    return moved_reference(size=(8, 10))[0], {"ignore_timeline": [span((0, 0, 110, 360), 230),
                                                                  span((420, 0, 640, 360), 230)]}


@pytest.mark.parametrize("scene, over, added", [
    (moved_reference, {}, 1), (smaller_pending, {}, 2), (beside_webcam, {}, 2), (between_large_webcams, {}, 0),
    (earlier_first, {}, 1),
    (moved_reference, {"union": False}, 0), (moved_reference, {"block_compare": False}, 0),
    (moved_reference, {"hot_mode": "off"}, 0),
], ids=["a state", "a state and a return", "beside a webcam of the timeline", "between large webcams of the timeline",
        "the first frame", "no union", "no blocks", "no hot mask"])
def test_the_list_of_a_sweep_is_the_list_of_the_driver_of_the_stage(replay, scene, over, added):
    """calibrate.py merges the lists of its two runs with an Analyzer that saw no sample, the stage merges its two
    engines. The webcams of the timeline are read from that Analyzer: where they cover half of the screen nothing is
    added."""
    frames, params = drawn(scene)
    params = {**params, **over}
    e = fed(union.Engines(params, (640, 360)), frames)
    m = e.merge()
    [res] = replay(frames, *(x for k, v in params.items() for x in ("--set", f"{k}={json.dumps(v)}")))
    assert res["captured"] == [d.sample / 2 for d in m.decisions]
    assert res["n_unique"] == sum(1 for d in m.decisions if d.same_as is None)
    kinds = [d.kind for d in m.decisions]             # those of the list: its first frame is its only "first"
    assert kinds.count("first") == 1 and res["kinds"] == {k: kinds.count(k) for k in kinds}
    assert res["union"] is (e.b is not None) and m.added == added
    assert res.get("added_by_union", {}).get("captured", []) == [d.sample / 2
                                                                 for d, o in zip(m.decisions, m.origin) if o]


def test_the_merge_reads_the_pictures_of_a_cached_stream(replay):
    """With --cache-stream the samples come from the file on the disk, also in the sweep that writes it."""
    frames, _ = drawn(moved_reference)
    want = replay(frames)
    assert replay(frames, "--cache-stream") == want and replay.decoded == 1
    again = replay(frames, "--cache-stream")
    assert again == want and replay.decoded == 0


@pytest.mark.parametrize("args, first", [((), 0), (("--cache-stream",), 0), (("--start", "10"), 20)], ids=words)
def test_each_merge_gets_the_runs_the_samples_and_the_parameters_of_its_combination(replay, monkeypatch, args, first):
    """What the merge asks its Analyzer for (the comparator, the masks, the times) follows the parameters, so one
    that was made for another combination, or with the defaults, answers for another engine. And a picture that is
    one sample off is often the same picture: the lists of the drawn scenes do not show it."""
    frames, calls = drawn(moved_reference)[0], []

    def spying(a, b, picture, *, engine, merge=union.merge):
        calls.append((engine.p, a, b, [int(k) for k in range(a.n) if (picture(k) == frames[first + k]).all()]))
        return merge(a, b, picture, engine=engine)
    monkeypatch.setattr(union, "merge", spying)
    replay(frames, "--grid", "sensitivity=normal,high;ignore_regions=0,0,0.3,0.2|0,0,0.1,0.1", *args)
    asked = {"range": [10.0, None]} if first else {}
    assert [p for p, *_ in calls] == [effective_frame_params({**asked, "sensitivity": s, "ignore_regions": r})
                                      for s in ("normal", "high") for r in ("0,0,0.3,0.2", "0,0,0.1,0.1")]
    for _p, a, b, right in calls:
        assert a.n == b.n == len(frames) - first and right == list(range(a.n))
        assert [d.sample + first for d in a.decisions] == [first + 2, 122, 192]        # as configured
        assert [d.sample + first for d in b.decisions] == [first + 2, 152, 192]        # plain


def test_in_a_part_of_the_video_the_added_frame_has_its_time_in_the_video(replay, tmp_path):
    """Its start too: the tolerance of the truth is less than the second between the start and the capture."""
    truth = tmp_path / "truth.json"
    truth.write_text(json.dumps({"tol": 0.4, "events": [10.0, 60.0, 75.0, 95.0]}), encoding="utf-8")
    [res] = replay(drawn(moved_reference)[0], "--start", "10", "--end", "110", "--truth", str(truth))
    assert res["n_samples"] == 200 and res["captured"] == [11.0, 61.0, 76.0, 96.0]
    assert res["added_by_union"]["captured"] == [76.0] and res["frames_per_min"] == 2.4
    assert res["truth"] == {"missed": [], "extra": [], "recall": 1.0}


def test_another_sample_rate_is_another_stream_with_its_own_runs_and_times(replay):
    """One sample a second: half the samples, and the same times for what both rates keep. The run as configured
    does not keep the edit at that rate, so nothing hides the short state from it and the union adds nothing."""
    results = replay(drawn(moved_reference)[0], "--grid", "sample_fps=1,2")
    assert [r["n_samples"] for r in results] == [115, 230] and replay.decoded == 2 and len(replay.finished) == 4
    assert [r["captured"] for r in results] == [[1.0, 76.0, 96.0], [1.0, 61.0, 76.0, 96.0]]
    assert [r["added_by_union"]["captured"] for r in results] == [[], [76.0]]


def test_the_times_of_a_sweep_are_those_of_the_engine():
    """calibrate.py keeps the lists of a run, not its Analyzer, and dates the samples itself. At a rate where a
    sample falls between two ms (most of them at 0.7, 3 and 7 a second) both must round the same way."""
    for fps in (0.7, 2.0, 3.0, 7.0):
        an = Analyzer({"sample_fps": fps}, (160, 96))
        assert [calibrate.sample_ms(k, fps) for k in range(500)] == [an.ms(k) for k in range(500)]


@pytest.mark.parametrize("args, recall, missed, extra", [
    ((), 1.0, [], []), (("--set", "union=false"), 0.75, [75.0], []),
    (("--set", "block_compare=false"), 0.75, [60.0], []),
], ids=["union", "without the union", "plain run"])
def test_the_scores_are_those_of_the_merged_list(replay, tmp_path, args, recall, missed, extra):
    """Four events: the first screen, the edit, the short state, the new page. Only the union has them all."""
    truth, baseline = tmp_path / "truth.json", tmp_path / "baseline.json"
    truth.write_text(json.dumps({"tol": 0.4, "events": [0.0, 60.0, 75.0, 95.0]}), encoding="utf-8")
    baseline.write_text("[0.0, 60.0, 75.0, 95.0]", encoding="utf-8")
    [res] = replay(drawn(moved_reference)[0], "--truth", str(truth), "--baseline", str(baseline), *args)
    assert res["truth"] == {"missed": missed, "extra": extra, "recall": recall}
    assert res["baseline"] == {"recall": recall, "missed": missed, "n": 4}
    assert (f" | truth recall={recall:.2f} missed={missed} extra=0 | baseline recall={recall:.3f} "
            f"missed={len(missed)}") in replay.lines[0]
    assert ("| union +1 img +0 rev | truth" in replay.lines[0]) == (not args)


# --- one run of the engine for each set of the parameters that it reads ----------------------------

def runs(replay) -> list[bool]:
    """block_compare of each run of the engine: True a run as configured, False a plain one."""
    return [p["block_compare"] for p in replay.finished]


@pytest.mark.parametrize("args, configured, seconds", [
    # four results from two runs: the plain run of the union is the run of the combinations without the blocks
    (("--grid", FOUR), [False, True], [[1, 0], [0, 0], [1, 0], [0, 0]]),
    # and when the union comes first, its plain run serves the later ones
    (("--grid", "block_compare=true,false;union=true,false"), [True, False], [[1, 1], [0, 0], [0, 0], [0, 0]]),
    # what is written, and what is warned about: the two runs of the union, once
    (("--grid", "jpeg_q=2,3,4"), [True, False], [[1, 1], [0, 0], [0, 0]]),
    (("--grid", "warn_frames_per_min=6,12"), [True, False], [[1, 1], [0, 0]]),
    (("--grid", "suggest_iou=0.4,0.5"), [True, False], [[1, 1], [0, 0]]),
    (("--grid", "max_edge=800,1568"), [True, False], [[1, 1], [0, 0]]),
    (("--set", "union=false", "--grid", "max_edge=800,1568"), [True], [[1, 0], [0, 0]]),
    # the parameters of the blocks
    (("--set", "block_compare=false", "--grid", "block_burst=4,8,12"), [False], [[1, 0], [0, 0], [0, 0]]),
    (("--grid", "block_burst=4,8,12"), [True, False, True, True], [[1, 1], [1, 0], [1, 0]]),
    # what both runs read
    (("--grid", "hot_segment_jaccard=0.7,0.8"), [True, False, True, False], [[1, 1], [1, 1]]),
    (("--set", "union=false", "--grid", "settle=0.5,1"), [True, True], [[1, 0], [1, 0]]),
    # one value written in two ways
    (("--set", "union=false", "--grid", "settle=1.0,1"), [True], [[1, 0], [0, 0]]),
], ids=words)
def test_the_engine_runs_once_for_each_set_of_the_parameters_that_it_reads(replay, args, configured, seconds):
    results = replay(small_screens(), *args)
    assert runs(replay) == configured and [r["engine_s"] for r in results] == seconds
    assert all(r["analyze_s"] > sum(r["engine_s"]) for r in results)         # the runs made now, and the merge
    # each run got the whole stream, and the Analyzer that each merge reads masks from got nothing
    at_work = sum(r["union"] for r in results)
    assert sorted(replay.fed) == [0] * at_work + [40] * len(configured) and replay.decoded == 1


def test_a_shared_run_gives_the_results_of_a_run_of_its_own(replay):
    """The four lists of one sweep, in either order, are those of four sweeps: a merge changes nothing in the lists
    that the next combination reads."""
    frames, _ = drawn(smaller_pending)
    skip = ("engine_s", "decode_s", "analyze_s", "params")

    def told(results):
        return [{k: v for k, v in r.items() if k not in skip} for r in results]
    alone = [told(replay(frames, "--set", f"block_compare={json.dumps(c['block_compare'])}",
                         "--set", f"union={json.dumps(c['union'])}"))[0] for c in FOUR_COMBOS]
    assert told(replay(frames, "--grid", FOUR)) == alone
    assert told(replay(frames, "--grid", "block_compare=true,false;union=true,false")) == alone[::-1]


def test_between_the_combinations_the_lists_are_kept_and_no_analyzer(replay, monkeypatch):
    """An Analyzer holds its window of samples and the screens that it has seen: a long sweep would keep them all."""
    seen, caches = [], []

    def spying(done, *args, run_engine=calibrate.run_engine):
        seen.append(replay.alive())
        caches.append(done)
        out = run_engine(done, *args)
        assert out[0] is done[args[0]]
        return out
    monkeypatch.setattr(calibrate, "run_engine", spying)
    replay(small_screens(), "--grid", "block_burst=4,8,12")
    assert len(caches) == 6 and all(c is caches[0] for c in caches)
    assert len(caches[0]) == 4 and {type(v) for v in caches[0].values()} == {union.Run}
    assert seen == [0] * 6 and replay.alive() == 0


# --- the key of a run ------------------------------------------------------------------------------

NOT_READ = {"union", "max_edge", "max_edge_cap", "output_scale_flags", "jpeg_q", "jpeg_q_min", "jpeg_q_max",
            "jpeg_reencode_above", "jpeg_reencode_quality", "jpeg_max_bytes", "warn_frames_per_min",
            "warn_window_frames", "warn_window_s", "warn_frames_total", "suggest_max_area", "suggest_iou",
            "suggest_min_share", "suggest_min_frames"}


def other(v):
    """Another value of the same type."""
    if isinstance(v, bool):
        return not v
    if isinstance(v, (int, float)):
        return v * 2 + 1
    return v + "x" if isinstance(v, str) else [0.0, 1.0]


def blocks_of(p: dict) -> dict:
    return {k: v for k, v in p.items() if k.startswith("block_") and k != "block_compare"}


@pytest.mark.parametrize("blocks", [True, False], ids=["with the blocks", "without them"])
def test_the_key_leaves_out_what_no_run_reads_and_nothing_else(blocks):
    """Every parameter in turn. A new one is in the key until it is listed here as not read: that costs a run, and
    a parameter that is left out by mistake gives the list of another one."""
    p = {**effective_frame_params({"block_compare": blocks}), "ignore_timeline": []}
    assert NOT_READ < set(p) and len(blocks_of(p)) == 11
    same = {k for k, v in p.items() if calibrate.engine_key({**p, k: other(v)}) == calibrate.engine_key(p)}
    assert same == NOT_READ | (set() if blocks else set(blocks_of(p)))


def test_the_key_does_not_depend_on_the_order_of_the_parameters():
    p = effective_frame_params({})
    assert calibrate.engine_key(dict(reversed(list(p.items())))) == calibrate.engine_key(p)
    assert calibrate.engine_key(p) == calibrate.engine_key(effective_frame_params({"settle": 1.0, "union": False}))


@pytest.mark.parametrize("over", [{}, {"block_compare": False}, {"hot_mode": "off"}], ids=str)
def test_no_run_reads_what_the_key_leaves_out(monkeypatch, over):
    """The claim behind the key, on the engine itself: its parameters say which of them were asked for."""
    asked = set()

    class Recorded(dict):
        def __getitem__(self, k):
            asked.add(k)
            return super().__getitem__(k)

        def get(self, k, default=None):
            asked.add(k)
            return super().get(k, default)

    monkeypatch.setattr(dedup, "effective_frame_params", lambda *a, **kw: Recorded(effective_frame_params(*a, **kw)))
    frames, _ = drawn(moved_reference)
    an = fed(Analyzer(over, (640, 360), record_rows=False), frames)
    assert isinstance(an.p, Recorded) and {"t_lo", "settle_s", "hot_mode", "revisit"} <= asked
    assert asked & NOT_READ == set()


def run_with(over: dict) -> union.Run:
    return union.Run.of(fed(Analyzer(over, (640, 360), record_rows=False), drawn(moved_reference)[0]))


def test_without_the_block_comparison_its_parameters_change_nothing():
    """Each of them has another value, and the plain run is the same: decisions, hot segments and all. With the
    comparison on they are read: the edit of the masked text is not found any more."""
    changed = {k: other(v) for k, v in blocks_of(effective_frame_params({})).items()}
    e, _m = engines(moved_reference)
    assert run_with({"block_compare": False, **changed}) == union.Run.of(e.b)
    assert [d.sample for d in e.a.decisions] == [2, 122, 192]
    assert [d.sample for d in run_with(changed).decisions] != [2, 122, 192]
