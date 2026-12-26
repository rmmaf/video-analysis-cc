"""Frame engine on synthetic videos with ground truth (design-deterministic.md section 9).

Every acceptance row of the section 9 table, the CRF 32 / -bf 2 / VFR variants, the
frames.json contract, files and revisits, the masked blocks up to the batch, range, the re-encode
safety net, static ignore regions, progress, errors, and determinism (two runs and lockstep vs
sequential must be byte-identical). Then the union of the two runs (va/union.py) as the stage writes it, and
the spool when it goes wrong. Videos are rendered once by tests/synth.py and cached in %TEMP%.
"""
import csv
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import types
from dataclasses import replace
from pathlib import Path

import pytest
from PIL import Image

import synth
from va import cache, extract
from va.contracts import check_frames
from va.dedup import effective_frame_params, frame_params_for_output
from va.extract import SAMPLES_HEADER, analysis_size, estimate_seconds, output_size, run_frames_stage
from va.probe import ProbeError, VideoInfo, probe_video
from va.render import run_batches_stage
from va.union import Merged

pytestmark = [
    pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                       reason="needs ffmpeg and ffprobe on PATH"),
    pytest.mark.skipif(not synth.has_x264(), reason=synth.X264_MISSING),   # Fedora's ffmpeg-free, for one
]

VARIANTS = [(name, 28, 0, False) for name in synth.SCENARIOS] + [
    ("static_text", 32, 0, False),     # zero false changes on static content at CRF 32
    ("typing", 32, 0, False),
    ("text_selection", 32, 0, False),  # nor is codec noise under a selection another text
    ("slides_cam", 28, 0, True),       # VFR variant: same times
    ("meeting_layouts", 28, 2, False), # -bf 2: exercises -skip_frame:v noref
]


@pytest.fixture(scope="session")
def rendered():
    cache: dict = {}

    def get(name, crf=28, bf=0, vfr=False):
        key = (name, crf, bf, vfr)
        if key not in cache:
            cache[key] = synth.render(name, crf=crf, bf=bf, vfr=vfr)
        return cache[key]

    return get


@pytest.fixture(scope="session")
def extracted(rendered, tmp_path_factory):
    cache: dict = {}

    def get(name, crf=28, bf=0, vfr=False):
        key = (name, crf, bf, vfr)
        if key not in cache:
            mp4, truth = rendered(name, crf, bf, vfr)
            info = probe_video(mp4)
            out = tmp_path_factory.mktemp(synth.variant_name(name, crf, bf, vfr)) / "frames-synth"
            doc = run_frames_stage(mp4, info, {}, out, video_key="synth-0000")
            cache[key] = (doc, truth, info, out)
        return cache[key]

    return get


def _digest(folder: Path) -> dict:
    return {f.name: hashlib.sha256(f.read_bytes()).hexdigest()
            for f in sorted(folder.iterdir()) if f.suffix in (".jpg", ".json", ".csv")}


# --- acceptance table ---------------------------------------------------------------------------

@pytest.mark.parametrize("variant", VARIANTS, ids=lambda v: synth.variant_name(*v))
def test_acceptance(variant, extracted):
    doc, truth, info, out = extracted(*variant)
    ok, msgs = synth.evaluate(doc, truth)
    kept = [(f["captured_at"], f["kind"], f["same_as"]) for f in doc["frames"]]
    assert ok, f"{msgs}; kept {kept}"
    assert check_frames(doc) == []


@pytest.mark.parametrize("crf", [28, 32])
def test_typing_last_frame_has_the_whole_text(crf, extracted):
    doc, truth, info, out = extracted("typing", crf)
    assert synth.final_text_diff(doc, truth) < 3.0


def test_meeting_mask_does_not_leak_into_the_next_layout(extracted):
    doc, truth, info, out = extracted("meeting_layouts")
    later = [f for f in doc["frames"] if f["captured_at"] >= 80.0]
    assert [round(f["start"]) for f in later] == [80, 90, 105]
    for f in later[1:]:                       # the changes inside the former webcam tile area
        x, y, w, h = f["change"]["bbox"]
        assert x >= 0.75 and y < 0.25
        assert f["hot_frac"] == 0.0
    assert all(seg["end"] <= 80.0 for seg in doc["hot_segments"])


def test_vfr_and_bframe_variants(extracted):
    doc, truth, info, out = extracted("slides_cam", 28, 0, True)
    assert info.vfr is True
    assert abs(doc["n_samples"] - math.floor(2 * truth["duration"])) <= 1
    doc2, _t, info2, _o = extracted("meeting_layouts", 28, 2, False)
    assert info2.has_b_frames is True
    base, *_ = extracted("meeting_layouts")
    assert [f["start"] for f in doc2["frames"]] == [f["start"] for f in base["frames"]]


def test_camera_heartbeat_and_warning(extracted):
    doc, truth, info, out = extracted("camera")
    assert [f["kind"] for f in doc["frames"]][1:] == ["heartbeat"] * (len(doc["frames"]) - 1)
    assert any(w.startswith("camera-like segment") for w in doc["warnings"])
    assert doc["hot_segments"] and doc["hot_segments"][0]["frac"] >= 0.5


# --- a text that is selected again and again -----------------------------------------------------

@pytest.mark.parametrize("crf", [28, 32])
def test_only_the_selected_text_is_a_masked_block(crf, extracted, tmp_path):
    """The webcam and the speaking ring are masked too, and nobody needs to know: the records, and the lines of the
    batch, are of the text alone."""
    doc, truth, info, out = extracted("text_selection", crf)
    assert [(b["frame"], b["observed"]) for b in doc["masked_blocks"]] == [("F0001", "highlight"), ("F0002", "highlight")]
    x, y, w, h = truth["block"]
    for b, (start, end) in zip(doc["masked_blocks"], ((4.0, 30.0), (30.0, 48.0))):
        bx, by, bw, bh = b["bbox"]
        assert abs(bx - x) < 0.02 and abs(bx + bw - x - w) < 0.02 and y - 0.04 < by and by + bh < y + h + 0.04
        assert start <= b["start"] < start + 6 and end - 6 < b["end"] <= end
    assert max(s["frac"] for s in doc["hot_segments"]) > 0.08                 # the webcam and the ring as well
    batches = run_batches_stage(doc, None, {}, tmp_path / "batches", {
        "title": "synth", "video_path": info.path, "vtt_path": None, "video_key": "synth-0000", "frames_dir": out,
        "frames_json": out / "frames.json", "cues_json": None})
    text = (tmp_path / "batches" / "batch_001.md").read_text(encoding="utf-8").splitlines()
    lines = [i for i, line in enumerate(text) if line.startswith("Masked: ")]
    assert [text[i - 2][:9] for i in lines] == ["### F0001", "### F0002"]      # header, path line, this line
    assert all(text[i - 1].endswith(".jpg") and text[i].endswith(" · highlight only") for i in lines)
    assert batches["summary"]["n_unique"] == 3


def test_without_the_comparison_the_edit_under_the_mask_is_lost(rendered, tmp_path):
    mp4, truth = rendered("text_selection")
    doc = run_frames_stage(mp4, probe_video(mp4), {"block_compare": False}, tmp_path / "frames-off")
    assert [round(f["start"]) for f in doc["frames"]] == [0, 48] and doc["masked_blocks"] == []
    assert check_frames(doc) == []


# --- frames.json, files, geometry ---------------------------------------------------------------

def test_frames_json_files_and_revisits(extracted):
    doc, truth, info, out = extracted("transient")
    assert doc["analysis_size"] == [640, 360] and doc["output_size"] == [1280, 720]
    assert doc["params"] == frame_params_for_output(effective_frame_params({}))
    assert doc["video"]["key"] == "synth-0000" and doc["frames_dir"] == out.as_posix()
    files = {f["file"] for f in doc["frames"]}
    on_disk = {p.name for p in out.glob("*.jpg")}
    assert on_disk == files                        # no stray spool files
    by_id = {f["id"]: f for f in doc["frames"]}
    for f in doc["frames"]:
        assert f["tokens"] == math.ceil(1280 / 28) * math.ceil(720 / 28)
        assert (out / f["file"]).stat().st_size == f["bytes"]
        if f["same_as"]:
            assert f["file"] == by_id[f["same_as"]]["file"]
    assert [f["same_as"] for f in doc["frames"]] == [None, None, "F0001"]   # the menu closes
    with Image.open(out / doc["frames"][1]["file"]) as im:
        assert im.size == (1280, 720) and im.format == "JPEG"
    rows = (out / "samples.csv").read_text(encoding="utf-8").splitlines()
    assert rows[0].startswith("k,t,e,cut,local,small,hot_frac,act_frac,p_cls")
    assert len(rows) == doc["n_samples"] + 1
    assert not (out / "_spool").exists() and (out / "ffmpeg_a.log").exists()


def test_geometry_helpers():
    from va.probe import VideoInfo
    hd = VideoInfo(path=Path("x.mp4"), duration_s=10, width=1920, height=1080, fps_avg=16, vfr=False, codec="h264",
                   has_b_frames=False, stream_index=0, rotation=0)
    retina = VideoInfo(path=Path("y.mov"), duration_s=10, width=3024, height=1964, fps_avg=60, vfr=True, codec="h264",
                       has_b_frames=True, stream_index=0, rotation=0)
    assert analysis_size(hd) == (640, 360) and output_size(hd) == (1568, 882)
    assert analysis_size(retina) == (552, 360) and output_size(retina) == (1568, 1018)
    assert output_size(hd, {"max_edge": 1000}) == (1000, 562)


def test_range_is_respected(rendered, tmp_path):
    mp4, truth = rendered("slides_cam")
    info = probe_video(mp4)
    doc = run_frames_stage(mp4, info, {"range": [15, 50]}, tmp_path / "frames-range")
    assert doc["range"] == [15.0, 50.0] and doc["frames"][0]["start"] == 15.0 and doc["frames"][-1]["end"] == 50.0
    assert check_frames(doc) == []
    assert abs(doc["n_samples"] - 70) <= 1
    starts = [round(f["start"]) for f in doc["frames"]]
    assert starts == [15, 20, 30, 45]


def test_reencode_safety_net(rendered, tmp_path):
    mp4, truth = rendered("small_changes")
    info = probe_video(mp4)
    doc = run_frames_stage(mp4, info, {"jpeg_reencode_above": 2000}, tmp_path / "frames-reenc")
    assert all(f.get("reencoded") for f in doc["frames"])
    for f in doc["frames"]:
        with Image.open(tmp_path / "frames-reenc" / f["file"]) as im:
            im.load()
        assert (tmp_path / "frames-reenc" / f["file"]).stat().st_size == f["bytes"]


def test_static_ignore_region_with_hot_mask_off(rendered, tmp_path):
    mp4, truth = rendered("transient")
    info = probe_video(mp4)
    clock = [0.86, 0.03, 0.1, 0.06]                 # the per-second clock in the title bar
    doc = run_frames_stage(mp4, info, {"hot_mode": "off", "ignore_regions": [clock]}, tmp_path / "frames-ign")
    ok, msgs = synth.evaluate(doc, truth)
    assert ok, msgs
    assert doc["params"]["ignore_regions"] == [clock] and doc["hot_segments"] == []


def test_ignore_timeline_follows_the_layout(rendered, tmp_path):
    """meeting_layouts: webcam at the top right in the screen share (0-40 s), in the top left tile of the
    gallery (40-80 s), then a document whose changes at 90/105 s fall in the former webcam area. The
    timeline masks each webcam only during its layout (with 1 s of slack, as webcam_mask.py pads): the
    changes at 90/105 s are kept, while the same areas as fixed ignore regions hide them."""
    mp4, truth = rendered("meeting_layouts")
    info = probe_video(mp4)
    share_cam, gallery_cam = [0.8, 0.0, 0.2, 0.2], [0.0, 0.0, 0.5, 0.5]
    timeline = [[0.0, 41.0, *share_cam], [39.0, 81.0, *gallery_cam]]
    doc = run_frames_stage(mp4, info, {"ignore_timeline": timeline}, tmp_path / "frames-tl", video_key="synth-0000")
    ok, msgs = synth.evaluate(doc, truth)
    assert ok, msgs
    assert check_frames(doc) == [] and doc["params"]["ignore_timeline"] == timeline
    assert [round(f["start"]) for f in doc["frames"] if f["captured_at"] >= 80.0] == [80, 90, 105]
    fixed = run_frames_stage(mp4, info, {"ignore_regions": [share_cam, gallery_cam]}, tmp_path / "frames-fixed",
                             video_key="synth-0000")
    assert [round(f["start"]) for f in fixed["frames"] if f["captured_at"] >= 80.0] == [80]


def test_progress_callback(rendered, tmp_path):
    mp4, truth = rendered("cursor_only")
    info = probe_video(mp4)
    seen = []
    run_frames_stage(mp4, info, {}, tmp_path / "frames-prog", progress=seen.append)
    assert seen and all(set(d) == {"stage", "done_s", "total_s", "frames"} and d["stage"] == "frames" for d in seen)
    assert seen[-1]["done_s"] == pytest.approx(seen[-1]["total_s"], abs=0.6)


def test_probe_synthetic(rendered):
    mp4, truth = rendered("cursor_only")
    info = probe_video(mp4)
    assert (info.width, info.height, info.codec, info.stream_index, info.rotation) == (1280, 720, "h264", 0, 0)
    assert info.fps_avg == 30.0 and info.vfr is False and abs(info.duration_s - 20.0) < 0.1
    assert type(info).from_dict(info.to_dict()) == info


def test_errors(tmp_path, rendered):
    bogus = tmp_path / "not_a_video.mp4"
    bogus.write_text("hello", encoding="utf-8")
    with pytest.raises(ProbeError):
        probe_video(bogus)
    mp4, truth = rendered("cursor_only")
    info = probe_video(mp4)
    with pytest.raises(ValueError):
        run_frames_stage(mp4, info, {"range": [30, 40]}, tmp_path / "frames-err")
    with pytest.raises(ValueError):
        run_frames_stage(mp4, info, {"bogus_param": 1}, tmp_path / "frames-err2")


def test_spool_is_removed_the_way_python_3_11_can(rendered, tmp_path, monkeypatch):
    """The spool folder goes away with cache.rmtree_robust: the one an interrupted run left (here with a
    read-only file in it, which Windows does not delete as it is) before the extraction starts, and its own
    when it ends. shutil.rmtree only got ``onexc`` with Python 3.12: here va.cache and va.extract see the
    rmtree of 3.10 and 3.11, which takes ``onerror``, and va.cache a sys.version_info that says 3.11,
    whatever Python runs the test."""
    import stat
    import sys
    from va import cache, extract

    class Seen:                             # a module as another one sees it, with some names replaced
        def __init__(self, module, **replaced):
            self.__dict__.update(replaced, module=module)

        def __getattr__(self, name):
            return getattr(self.module, name)

    calls = []

    def rmtree(path, ignore_errors=False, onerror=None):
        calls.append(Path(path))
        if sys.version_info >= (3, 12):     # the real one, which now wants the same handler as onexc
            handler = onerror and (lambda func, p, exc: onerror(func, p, (type(exc), exc, exc.__traceback__)))
            return shutil.rmtree(path, ignore_errors, onexc=handler)
        return shutil.rmtree(path, ignore_errors, onerror)

    monkeypatch.setattr(cache, "sys", Seen(sys, version_info=(3, 11, 9, "final", 0)))
    for module in (cache, extract):         # extract.py too, should it call shutil.rmtree itself again
        monkeypatch.setattr(module, "shutil", Seen(shutil, rmtree=rmtree), raising=False)
    out = tmp_path / "frames-spool"
    left = out / "_spool" / "0000007.jpg"
    left.parent.mkdir(parents=True)
    left.write_bytes(b"half a frame")
    left.chmod(stat.S_IREAD)
    mp4, truth = rendered("cursor_only")
    doc = run_frames_stage(mp4, probe_video(mp4), {}, out)
    assert not (out / "_spool").exists()
    assert doc["frames"] and {f.name for f in out.glob("*.jpg")} == {f["file"] for f in doc["frames"]}
    assert len(calls) >= 2 and set(calls) == {out / "_spool"}      # before the extraction and after it


# --- determinism ------------------------------------------------------------------------------

def test_determinism_two_runs_and_lockstep_vs_sequential(rendered, tmp_path):
    mp4, truth = rendered("meeting_layouts")
    info = probe_video(mp4)
    out = tmp_path / "frames-det"
    digests = []
    for params in ({}, {}, {"sequential": True}):
        if out.exists():
            shutil.rmtree(out)
        run_frames_stage(mp4, info, params, out, video_key="det")
        digests.append(_digest(out))
    assert digests[0] == digests[1]                 # frames.json, samples.csv, every JPEG
    assert digests[0] == digests[2]                 # lockstep (one shared decode) == two passes
    assert len([k for k in digests[0] if k.endswith(".jpg")]) == 7


# --- the union of the two runs --------------------------------------------------------------------

UNION_SCENES = ("moved_reference", "masked_by_webcam")
OUT_OF_SYNC = "spool JPEG out of sync; pass B repeated sequentially"


def _with_timeline(truth: dict, params: dict) -> dict:
    """``params``, and the webcam of the scenario (if it has one) as its ignore_timeline."""
    if "webcam" not in truth:
        return dict(params)
    return {"ignore_timeline": [[0.0, truth["duration"], *truth["webcam"]]], **params}


@pytest.fixture(scope="session")
def staged(rendered, tmp_path_factory):
    """``get(scenario, **params)`` -> (doc, folder) of one run of the stage; the same parameters run once."""
    done: dict = {}

    def get(name, **params):
        key = (name, json.dumps(params, sort_keys=True))
        if key not in done:
            mp4, truth = rendered(name)
            out = tmp_path_factory.mktemp(name) / "frames-union"
            done[key] = (run_frames_stage(mp4, probe_video(mp4), _with_timeline(truth, params), out,
                                          video_key="synth-0000"), out)
        return done[key]

    return get


def _files(folder: Path) -> dict:
    """What the stage wrote, file by file, with the folder's own path taken out of frames.json."""
    return {f.name: f.read_bytes().replace(folder.as_posix().encode(), b"<folder>")
            for f in folder.iterdir() if f.suffix in (".jpg", ".json", ".csv")}


def _jpegs(folder: Path) -> dict:
    return {name: data for name, data in _files(folder).items() if name.endswith(".jpg")}


def _rows(folder: Path) -> list[dict]:
    with open(folder / "samples.csv", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _short(doc: dict) -> list[tuple]:
    return [(f["id"], f["captured_at"], f["kind"], f["same_as"], f.get("origin")) for f in doc["frames"]]


def _assert_only_the_results(doc: dict, folder: Path) -> None:
    assert {p.name for p in folder.iterdir()} == {f["file"] for f in doc["frames"]} | {
        "frames.json", "samples.csv", "ffmpeg_a.log", "ffmpeg_b.log"}


def test_the_union_adds_the_change_that_the_reference_of_a_block_hides(staged, rendered, tmp_path):
    doc, out = staged("moved_reference")
    assert _short(doc) == [("F0001", 1.25, "first", None, None), ("F0002", 31.25, "settled", None, None),
                           ("F0003", 39.25, "settled", None, "plain"), ("F0004", 51.25, "settled", None, None)]
    assert [(f["start"], f["end"]) for f in doc["frames"]] == [(0, 30), (30, 38), (38, 50), (50, 60)]
    assert "origin" not in doc["frames"][1]                  # no key at all for a frame of the run as configured
    assert len({f["file"] for f in doc["frames"]}) == doc["n_unique"] == 4
    assert synth.evaluate(doc, rendered("moved_reference")[1]) == (True, [])
    assert check_frames(doc) == [] and doc["warnings"] == []
    # one block of the run as configured, cut where the list has a frame
    assert [(b["frame"], b["start"], b["end"], b["observed"]) for b in doc["masked_blocks"]] == [
        ("F0001", 4.0, 30.0, "highlight"), ("F0002", 34.0, 38.0, "highlight"), ("F0003", 38.0, 49.0, "highlight")]
    # in the batch the added frame is a frame like any other
    batches = run_batches_stage(doc, None, {}, tmp_path / "batches", {
        "title": "synth", "video_path": doc["video"]["path"], "vtt_path": None, "video_key": "synth-0000",
        "frames_dir": out, "frames_json": out / "frames.json", "cues_json": None})
    text = (tmp_path / "batches" / "batch_001.md").read_text(encoding="utf-8")
    parts = {part[:5]: part.splitlines() for part in text.split("\n### ")[1:]}
    assert list(parts) == ["F0001", "F0002", "F0003", "F0004"] and batches["summary"]["n_unique"] == 4
    for f in doc["frames"]:
        assert parts[f["id"]][1] == (out / f["file"]).as_posix()
        assert "00:00:%02d.0–" % f["start"] in parts[f["id"]][0]
        assert "plain" not in parts[f["id"]][0]
    masked = {fid: [line for line in lines if line.startswith("Masked: ")] for fid, lines in parts.items()}
    assert masked.pop("F0004") == []
    for b in doc["masked_blocks"]:
        [line] = masked.pop(b["frame"])
        assert line.endswith(" · 00:00:%04.1f–00:00:%04.1f · highlight only" % (b["start"], b["end"]))


def test_the_union_adds_what_a_webcam_of_the_timeline_masks_and_the_return_from_it(staged, rendered):
    doc, out = staged("masked_by_webcam")
    assert _short(doc) == [("F0001", 1.25, "first", None, None), ("F0002", 41.75, "settled", None, "plain"),
                           ("F0003", 50.75, "settled", "F0001", "plain"), ("F0004", 57.25, "settled", None, None)]
    first, added, back, last = doc["frames"]
    assert back["file"] == first["file"] and back["bytes"] == first["bytes"]      # a revisit has no file of its own
    assert len({first["file"], added["file"], last["file"]}) == doc["n_unique"] == 3
    assert synth.evaluate(doc, rendered("masked_by_webcam")[1]) == (True, [])
    assert check_frames(doc) == [] and doc["masked_blocks"] == []


def test_without_revisits_every_frame_that_the_union_adds_has_its_own_image(staged):
    doc, out = staged("masked_by_webcam", revisit=False)
    assert _short(doc) == [("F0001", 1.25, "first", None, None), ("F0002", 41.75, "settled", None, "plain"),
                           ("F0003", 50.75, "settled", None, "plain"), ("F0004", 57.25, "settled", None, None)]
    assert len({f["file"] for f in doc["frames"]}) == doc["n_unique"] == 4 and check_frames(doc) == []
    assert all((out / f["file"]).is_file() for f in doc["frames"])


@pytest.mark.parametrize("name", UNION_SCENES)
def test_without_the_union_the_list_is_the_one_without_the_added_frames(name, staged, rendered):
    both, both_out = staged(name)
    alone, out = staged(name, union=False)
    assert both["params"]["union"] is True and alone["params"]["union"] is False
    assert [(f["sample"], f["kind"]) for f in alone["frames"]] == [
        (f["sample"], f["kind"]) for f in both["frames"] if "origin" not in f]
    assert not any("origin" in f for f in alone["frames"]) and check_frames(alone) == []
    truth = rendered(name)[1]
    ok, msgs = synth.evaluate(alone, truth)
    assert not ok and f"event at {truth['added'][0]} s not detected" in msgs
    csv_text = (out / "samples.csv").read_text(encoding="utf-8")
    assert "plain_" not in csv_text and "union_drop" not in csv_text
    # what the first run saw of each sample is the same with the second one beside it: only the words and the
    # numbers of the added frames differ
    seen = [[{k: v for k, v in r.items() if k not in ("event", "frame")} for r in _rows(o)] for o in (both_out, out)]
    assert seen[0] == seen[1]
    assert both["hot_segments"] == alone["hot_segments"] and both["warnings"] == alone["warnings"]


@pytest.mark.parametrize("params", [{"block_compare": False}, {"hot_mode": "off"}], ids=lambda p: next(iter(p)))
def test_the_union_is_not_at_work_without_masked_blocks(params, staged):
    """One run and its list, although params.union stays true. That run keeps the picture by itself here: the
    frames of the union, with nothing said of an origin."""
    assert extract.Engines(params, (640, 360)).b is None and extract.Engines({}, (640, 360)).b is not None
    doc, out = staged("masked_by_webcam", **params)
    assert doc["params"]["union"] is True and check_frames(doc) == []
    assert not any("origin" in f for f in doc["frames"])
    assert "plain_" not in (out / "samples.csv").read_text(encoding="utf-8")
    assert [f[:4] for f in _short(doc)] == [f[:4] for f in _short(staged("masked_by_webcam")[0])]


def test_an_added_frame_has_the_measures_of_the_run_that_kept_it(staged):
    for name in UNION_SCENES:
        doc, _out = staged(name)
        plain = {f["sample"]: f for f in staged(name, block_compare=False)[0]["frames"]}
        added = [f for f in doc["frames"] if "origin" in f]
        assert added
        for f in added:
            for key in ("start", "kind", "change", "hot_frac"):
                assert f[key] == plain[f["sample"]][key], (name, f["id"], key)


def test_density_suggestions_and_the_frame_warning_are_of_the_merged_list(rendered, staged, tmp_path, monkeypatch):
    """The added frame counts in all that the document says of its frames. (With the union off the list has three
    frames, so a limit of three gives no warning.)"""
    asked, density, suggest = {}, extract.density_report, extract.suggest_ignore

    def density_of(times, *args):
        asked["times"] = list(times)
        return density(times, *args)

    def suggestions_of(boxes, total, *args):
        asked["boxes"], asked["total"] = list(boxes), total
        return suggest(boxes, total, *args)

    monkeypatch.setattr(extract, "density_report", density_of)
    monkeypatch.setattr(extract, "suggest_ignore", suggestions_of)
    mp4, _truth = rendered("moved_reference")
    doc = run_frames_stage(mp4, probe_video(mp4), {"warn_frames_total": 3}, tmp_path / "frames-count")
    assert asked == {"times": [1250, 31250, 39250, 51250], "total": 4,
                     "boxes": [f["change"]["bbox"] for f in doc["frames"][1:]]}
    assert doc["density"]["frames_per_min"] == 4.0                       # the video lasts one minute
    [warning] = doc["warnings"]
    assert warning.startswith("4 frames: high image cost")
    assert staged("moved_reference", warn_frames_total=3, union=False)[0]["warnings"] == []


@pytest.mark.parametrize("name", UNION_SCENES)
def test_the_union_is_the_same_in_lockstep_and_in_two_passes(name, staged):
    lockstep, two_passes = (_files(staged(name, **p)[1]) for p in ({}, {"sequential": True}))
    assert lockstep.keys() == two_passes.keys()
    assert [f for f in lockstep if lockstep[f] != two_passes[f]] == []
    assert b'"origin"' in lockstep["frames.json"] and b"plain_settled" in lockstep["samples.csv"]


@pytest.mark.parametrize("end, last", [(39.0, ("final", "plain")), (50.5, ("final", None))])
def test_a_range_that_ends_in_the_middle_of_a_change(end, last, staged):
    """The last frame is taken when the samples are over, by the plain run or by the one as configured."""
    doc, out = staged("moved_reference", range=[16.0, end])
    f = doc["frames"][-1]
    assert (f["kind"], f.get("origin")) == last and f["sample"] == doc["n_samples"] - 1 and f["end"] == end
    assert check_frames(doc) == [] and doc["warnings"] == []
    assert ("plain_final" in _rows(out)[-1]["event"]) == (last[1] == "plain")
    assert _files(out) == _files(staged("moved_reference", range=[16.0, end], sequential=True)[1])


# --- samples.csv ---------------------------------------------------------------------------------

CSV_RUNS = [(name, {}) for name in UNION_SCENES] + [(name, {"union": False}) for name in UNION_SCENES] + [
    ("moved_reference", {"range": [16.0, 39.0]}), ("moved_reference", {"range": [16.0, 50.5]})]


@pytest.mark.parametrize("name, params", CSV_RUNS, ids=lambda v: v if isinstance(v, str) else json.dumps(v))
def test_samples_csv_tells_which_run_kept_each_frame(name, params, staged):
    doc, out = staged(name, **params)
    header, *lines = (out / "samples.csv").read_text(encoding="utf-8").splitlines()
    assert header == SAMPLES_HEADER == (
        "k,t,e,cut,local,small,hot_frac,act_frac,p_cls,p_px,p_blobs,r_cls,r_px,r_blobs,r_frac,r_bbox,"
        "state,stable,event,frame,p_weak,r_weak")
    assert len(lines) == doc["n_samples"] and {line.count(",") for line in lines} == {21}
    rows = _rows(out)
    assert {int(r["k"]): r["frame"] for r in rows if r["frame"]} == {
        f["sample"]: f["id"] + (f"={f['same_as']}" if f["same_as"] else "") for f in doc["frames"]}
    origin = {f["sample"]: f.get("origin") for f in doc["frames"]}
    for r in rows:
        words, k = r["event"].split(";"), int(r["k"])
        committed = [w for w in words if w.startswith("commit_")]
        plain = [w for w in words if w.startswith("plain_")]
        assert bool(plain) == (origin.get(k) == "plain"), r
        if k in origin and not plain:
            assert committed or r is rows[-1], r             # a "final" is taken after the last row was made
        assert k in origin or not committed, r


def test_samples_csv_shows_the_added_frame_and_the_added_revisit(staged):
    rows = _rows(staged("moved_reference")[1])
    assert (rows[78]["frame"], rows[78]["event"]) == ("F0003", "plain_settled")
    rows = _rows(staged("masked_by_webcam")[1])
    assert (rows[83]["frame"], rows[83]["event"]) == ("F0002", "plain_settled")
    assert (rows[101]["frame"], rows[101]["event"]) == ("F0003=F0001", "plain_settled")


def test_samples_csv_names_a_revisit_that_gave_way():
    """A revisit of the run as configured that is not on the list keeps its word and gets another; its frame
    number, which the list gave to something else, is not on the row. The word of an added frame has the kind that
    the plain run gave it, which the list can change (only its first frame is a "first")."""
    def decision(n, sample, kind, same_as=None):
        return extract.Decision(n=n, sample=sample, start_sample=sample, kind=kind, same_as=same_as, frac=0.1,
                                bbox=(0.0, 0.0, 1.0, 1.0), blobs=1, hot_frac=0.0, committed_at=sample)

    def row(k, event):
        return [k, k * 500, 0.0, 0, 0, 0, 0.0, 0.0, "", 0, 0, "same", 0, 0, 0.0, None, "idle", 1, event, "", 0, 0]

    first, gone, new = decision(1, 0, "first"), decision(2, 1, "settled", 1), decision(2, 2, "motion")
    merged = Merged([first, new], ["", "plain"], [first, replace(new, n=7, kind="settled")], [], [],
                    [gone])
    run = types.SimpleNamespace(r0=10_000, merged=merged, an=types.SimpleNamespace(
        rows=[row(0, "commit_first"), row(1, "commit_settled"), row(2, "pending"), row(3, "")]))
    rows = list(csv.DictReader(extract._samples_csv(run).splitlines()))
    assert [(r["t"], r["event"], r["frame"]) for r in rows] == [
        ("10.000", "commit_first", "F0001"), ("10.500", "commit_settled;union_drop", ""),
        ("11.000", "pending;plain_settled", "F0002"), ("11.500", "", "")]


# --- the spool when it goes wrong -------------------------------------------------------------------

def test_the_sweep_of_the_spool_leaves_the_pictures_of_both_runs(staged, rendered, tmp_path, monkeypatch):
    """With a hot window of 10 s the added picture is decided 10 s after its sample, so the sweep of the spool goes
    past it while the samples still come in. Every picture is then taken from the spool: no second pass."""
    good = staged("moved_reference", sequential=True)[1]     # before the patches, as in every test below
    end_a, kept = extract._Run._end_a, []

    def ending(run, proc):
        rc = end_a(run, proc)
        kept.extend(sorted(int(f.stem) for f in (run.out_dir / "_spool").glob("*.jpg")))
        return rc

    monkeypatch.setattr(extract._Run, "_end_a", ending)
    monkeypatch.setattr(extract, "mjpeg_pipe_cmd", lambda *a, **k: pytest.fail("a second pass"))
    mp4, _truth = rendered("moved_reference")
    out = tmp_path / "frames-sweep"
    doc = run_frames_stage(mp4, probe_video(mp4), {"hot_window_s": 10}, out, video_key="synth-0000")
    assert [(f["sample"], f.get("origin")) for f in doc["frames"]] == [
        (2, None), (62, None), (78, "plain"), (102, None)]
    # and most of what no frame can show any more is gone (a file written after the sweep went by may be left)
    assert {2, 62, 78} <= set(kept) and len(kept) < doc["n_samples"] / 2
    assert _jpegs(out) == _jpegs(good)
    _assert_only_the_results(doc, out)


@pytest.mark.parametrize("fault", ["select='not(between(n\\,10\\,20))'", "tpad=start=11:start_mode=clone"],
                         ids=["frames lost", "frames too many"])
def test_no_file_of_a_spool_out_of_sync_is_used(fault, staged, rendered, tmp_path, monkeypatch):
    """The JPEG branch loses eleven frames, or has eleven too many, and ffmpeg still ends with 0: from there on each
    spool file is the picture of another sample. One missing file at the end, or one file more, gives it away, and
    none of them can be trusted."""
    good = staged("moved_reference", sequential=True)
    samples = {f["sample"]: f["file"] for f in good[0]["frames"]}
    split, rmtree, redo = extract.split_cmd, cache.rmtree_robust, extract._Run._redo_b
    wrong, passes = [], []

    def lossy(*args, **kwargs):
        cmd = split(*args, **kwargs)
        i = cmd.index("-filter_complex") + 1
        assert "[b]" in cmd[i]
        cmd[i] = cmd[i].replace(";[b]", f";[b]{fault},")
        return cmd

    def look(path, *args, **kwargs):                     # the spool, right before it goes
        wrong.extend(k for k, name in samples.items()
                     if (path / f"{k:07d}.jpg").exists()
                     and (path / f"{k:07d}.jpg").read_bytes() != (good[1] / name).read_bytes())
        return rmtree(path, *args, **kwargs)

    def second_pass(run):
        passes.append(((run.out_dir / "_spool").exists(), dict(run.w.files)))
        return redo(run)

    monkeypatch.setattr(extract, "split_cmd", lossy)
    monkeypatch.setattr(cache, "rmtree_robust", look)
    monkeypatch.setattr(extract._Run, "_redo_b", second_pass)
    mp4, _truth = rendered("moved_reference")
    out = tmp_path / "frames-shift"
    doc = run_frames_stage(mp4, probe_video(mp4), {}, out, video_key="synth-0000")
    assert {62, 78} <= set(wrong)                        # the fault is real: used as they were, two would be wrong
    assert passes == [(False, {})]                       # spool gone, no file named yet
    assert doc["warnings"] == [OUT_OF_SYNC]
    assert _jpegs(out) == _jpegs(good[1]) and _short(doc) == _short(good[0])
    _assert_only_the_results(doc, out)


def test_no_spool_file_of_a_decoder_that_failed_is_used(staged, rendered, tmp_path, monkeypatch):
    """Every sample came and as many spool files, but ffmpeg ends with an error (a full disk, for one): a file can be
    half a picture."""
    good, good_out = staged("moved_reference", sequential=True)
    end_a, put_file = extract._Run._end_a, []

    def ending(run, proc):
        assert end_a(run, proc) == 0
        return 228

    monkeypatch.setattr(extract._Run, "_end_a", ending)
    monkeypatch.setattr(extract._Writer, "put_file", lambda writer, d, path: put_file.append(path))
    mp4, _truth = rendered("moved_reference")
    out = tmp_path / "frames-failed"
    doc = run_frames_stage(mp4, probe_video(mp4), {}, out, video_key="synth-0000")
    assert put_file == [] and doc["warnings"] == [OUT_OF_SYNC]
    assert _jpegs(out) == _jpegs(good_out) and _short(doc) == _short(good)
    _assert_only_the_results(doc, out)


def test_an_added_picture_that_the_second_pass_does_not_give_is_taken_by_seeking(staged, rendered, tmp_path,
                                                                               monkeypatch):
    """The last resort works for a frame of the plain run too, and its note has the number of the final list."""
    good = staged("moved_reference", sequential=True)[1]
    read = extract.JpegStreamReader.read

    def short(reader):                                   # the pass ends before sample 78
        return None if reader.count == 78 else read(reader)

    monkeypatch.setattr(extract.JpegStreamReader, "read", short)
    mp4, _truth = rendered("moved_reference")
    out = tmp_path / "frames-seek"
    doc = run_frames_stage(mp4, probe_video(mp4), {"sequential": True}, out, video_key="synth-0000")
    assert doc["warnings"] == ["JPEG of F0003 redone by seeking to 39.000 s",
                               "JPEG of F0004 redone by seeking to 51.000 s"]
    assert _jpegs(out) == _jpegs(good)
    _assert_only_the_results(doc, out)


def test_a_missing_spool_file_costs_a_second_pass_and_no_waiting(staged, rendered, tmp_path, monkeypatch):
    """The spool files of the first frame (sample 2, decided while the samples still come in) and of the added one
    (sample 78, decided at the end) are deleted as soon as they show up. The stage goes on, and takes these two
    pictures alone from a second pass. (It used to wait up to 30 s for a file at every later sample: the clock
    here runs only while the stage sleeps.)"""
    good = staged("moved_reference")[1]
    out = tmp_path / "frames-lost"
    lost = [out / "_spool" / f"{k:07d}.jpg" for k in (2, 78)]
    push, end_a, put_bytes = extract._Run._push, extract._Run._end_a, extract._Writer.put_bytes
    slept, deleted, redone = [], set(), []

    def lose():
        for path in lost:
            if path.exists():
                path.unlink()
                deleted.add(path.name)

    def pushing(run, gray):
        lose()
        return push(run, gray)

    def ending(run, proc):
        rc = end_a(run, proc)                            # ffmpeg is over: the file cannot show up any more
        lose()
        return rc

    def putting(writer, d, data):
        redone.append(d.sample)
        return put_bytes(writer, d, data)

    def sleep(seconds):
        slept.append(seconds)                            # (Windows can hold a file for a moment: a short retry)
        assert sys.platform == "win32" and sum(slept) < 5.0, "the stage waits for a spool file that does not come"

    monkeypatch.setattr(extract._Run, "_push", pushing)
    monkeypatch.setattr(extract._Run, "_end_a", ending)
    monkeypatch.setattr(extract._Writer, "put_bytes", putting)
    monkeypatch.setattr(extract, "time", types.SimpleNamespace(monotonic=lambda: sum(slept), sleep=sleep))
    mp4, _truth = rendered("moved_reference")
    doc = run_frames_stage(mp4, probe_video(mp4), {}, out, video_key="synth-0000")
    assert len(deleted) == 2 and redone == [2, 78] and doc["warnings"] == []
    assert _files(out) == _files(good)
    _assert_only_the_results(doc, out)


def _kill_with_children(proc) -> None:
    """Kill a decoder and what it started. ``ffmpeg`` can be a launcher (the ffmpeg.exe that Chocolatey puts on the
    PATH is one): with the launcher alone killed, the real ffmpeg goes on writing into the pipe to the end of the
    video, and the stage sees a decode that reached the end, with a bad exit code."""
    cmd = (["taskkill", "/F", "/T", "/PID", str(proc.pid)] if os.name == "nt"
           else ["pkill", "-KILL", "-P", str(proc.pid)])
    try:
        subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        if proc.poll() is None:
            proc.kill()
    except OSError:                                      # it is on its way out already
        pass


def test_a_shared_decode_that_dies_is_redone_with_two_new_runs(staged, rendered, tmp_path, monkeypatch):
    """ffmpeg is killed when both runs have taken frames: what they had is dropped with them."""
    good, good_out = staged("moved_reference")
    push, start, procs = extract._Run._push, extract.start, []

    def starting(*args, **kwargs):
        procs.append(start(*args, **kwargs))
        return procs[-1]

    def pushing(run, gray):
        found = push(run, gray)
        if run.used == 85 and len(procs) == 1:
            assert run.eng.a.decisions and run.eng.b.decisions
            _kill_with_children(procs[0])
        return found

    monkeypatch.setattr(extract, "start", starting)
    monkeypatch.setattr(extract._Run, "_push", pushing)
    mp4, _truth = rendered("moved_reference")
    out = tmp_path / "frames-killed"
    doc = run_frames_stage(mp4, probe_video(mp4), {}, out, video_key="synth-0000")
    assert len(procs) == 3                               # the shared decode, then the two passes
    [note] = doc["warnings"]
    assert note.startswith("shared decode failed (") and note.endswith("; redone in separate passes")
    assert doc["frames"] == good["frames"] and doc["masked_blocks"] == good["masked_blocks"]
    assert _jpegs(out) == _jpegs(good_out)
    assert (out / "samples.csv").read_bytes() == (good_out / "samples.csv").read_bytes()
    _assert_only_the_results(doc, out)


@pytest.mark.parametrize("end", [12.5, 28.5])
def test_a_frame_at_the_last_sample_is_not_a_spool_out_of_sync(end, staged):
    """The spool file of the last sample is how the stage knows that both branches gave as many frames. It is also
    the picture of a frame here, and naming that one first used to give a false warning."""
    doc, out = staged("meeting_layouts", hot_mode="off", range=[0, end])
    assert doc["frames"][-1]["sample"] == doc["n_samples"] - 1 and doc["frames"][-1]["same_as"] is None
    assert not [w for w in doc["warnings"] if "spool" in w]
    _assert_only_the_results(doc, out)


@pytest.mark.parametrize("params", [{}, {"union": False}, {"sequential": True}], ids=json.dumps)
def test_nothing_temporary_is_left_in_the_folder(params, staged):
    for name in UNION_SCENES:
        _assert_only_the_results(*staged(name, **params))


def test_an_added_picture_over_the_size_limit_is_encoded_again_too(staged):
    doc, out = staged("masked_by_webcam", jpeg_reencode_above=2000)
    assert _short(doc) == _short(staged("masked_by_webcam")[0])
    assert all(f["reencoded"] is True and f["bytes"] == (out / f["file"]).stat().st_size for f in doc["frames"])
    _assert_only_the_results(doc, out)


# --- progress, estimate, names -----------------------------------------------------------------------

@pytest.mark.parametrize("name", UNION_SCENES)
def test_the_last_progress_event_counts_the_frames_of_the_list(name, staged, rendered, tmp_path, monkeypatch):
    """While the samples come in, the frames are those that the run as configured has so far; the list is known
    only at the end, and the last event counts it. (A clock that jumps gives an event per sample.)"""
    alone = len(staged(name, union=False)[0]["frames"])
    ticks = iter(range(2, 10 ** 6, 2))
    monkeypatch.setattr(extract, "time", types.SimpleNamespace(monotonic=lambda: next(ticks), sleep=lambda s: None))
    mp4, truth = rendered(name)
    seen = []
    doc = run_frames_stage(mp4, probe_video(mp4), _with_timeline(truth, {}), tmp_path / "frames-prog",
                           progress=seen.append)
    *during, last = [e["frames"] for e in seen]
    assert len(during) == doc["n_samples"] and during == sorted(during)
    assert during[0] == 0 and during[-1] <= alone < last == len(doc["frames"]) == 4
    assert seen[-1]["done_s"] == seen[-1]["total_s"]


def test_the_estimate_counts_the_second_run_only_where_there_is_one():
    info = VideoInfo(path=Path("x.mp4"), duration_s=1000, width=1920, height=1080, fps_avg=30, vfr=False, codec="h264",
                     has_b_frames=False, stream_index=0, rotation=0)
    one = estimate_seconds(info, {"union": False})
    assert estimate_seconds(info, {}) - one == pytest.approx(2000 * 0.002, abs=0.11)      # 2 samples per second
    assert estimate_seconds(info, {"sample_fps": 4}) - estimate_seconds(info, {"sample_fps": 4, "union": False}) == (
        pytest.approx(4000 * 0.002, abs=0.11))
    assert estimate_seconds(info, {"block_compare": False}) == estimate_seconds(info, {"hot_mode": "off"}) == one


def test_above_9999_frames_a_file_gets_its_long_name_at_once(rendered, tmp_path, monkeypatch):
    """The names have five digits when the list has more than 9999 frames, which is known before any file is named:
    each spool file is moved once, to its name. The list is the real one with 9997 revisits put in."""
    merge = extract.Engines.merge

    def long_merge(engines):
        m = merge(engines)
        if len(m.decisions) == 4:
            many = 9997
            again = [replace(m.decisions[0], n=i + 2, kind="settled", same_as=1) for i in range(many)]
            m.decisions[1:] = again + [replace(d, n=d.n + many) for d in m.decisions[1:]]
            m.origin[1:1] = [""] * many
            m.source[1:1] = again
            m.masked_blocks.clear()
        return m

    moves, move = [], extract.os.replace

    def moving(src, dst, *args, **kwargs):
        move(src, dst, *args, **kwargs)              # (on Windows a refused move is tried again: count it once)
        if str(dst).endswith(".jpg"):
            moves.append((Path(src).parent.name, Path(src).name, Path(dst).name))

    monkeypatch.setattr(extract.Engines, "merge", long_merge)
    monkeypatch.setattr(extract.os, "replace", moving)
    mp4, _truth = rendered("moved_reference")
    out = tmp_path / "frames-many"
    doc = run_frames_stage(mp4, probe_video(mp4), {}, out)
    assert len(doc["frames"]) == 10001
    assert moves == [("_spool", "0000002.jpg", "F00001_000001.jpg"), ("_spool", "0000062.jpg", "F09999_000031.jpg"),
                     ("_spool", "0000078.jpg", "F10000_000039.jpg"), ("_spool", "0000102.jpg", "F10001_000051.jpg")]
    assert [doc["frames"][i]["id"] for i in (0, 1, 9999)] == ["F00001", "F00002", "F10000"]
    _assert_only_the_results(doc, out)
