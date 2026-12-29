"""scripts/explain.py: the replay of a frames.json, of one run or of the union of two.

No ffmpeg here: the probe and the gray stream are simulated with the drawn editor of test_dedup.py and the scenes
of test_union.py, and the frames.json has what explain.py reads of it."""
import json
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

import explain
from test_dedup import AH, AW, EDITED, OFF, P, QUERY, run, selecting, ticking, with_webcam
from test_union import A as PAGE_A, B as PAGE_B, D as PAGE_D
from test_union import (backoff, beside_webcam, decisions, earlier_first, listing, mark, merged, moved_reference,
                        screens, smaller_pending)
from va import ALGO_VERSION
from va.dedup import CHANGE, effective_frame_params, frame_params_for_output
from va.union import MOVING_MAX, Engines


def document(an, params: dict, **changes) -> dict:
    """What a frames.json says of a finished run, as far as explain.py reads it."""
    frames = [{"id": f"F{d.n:04d}", "sample": d.sample, "start": 0.0 if d.n == 1 else d.start_sample / 2,
               "kind": d.kind, "change": {"frac": d.frac},
               "same_as": None if d.same_as is None else f"F{d.same_as:04d}"} for d in an.decisions]
    return {"algo_version": ALGO_VERSION, "video": {"path": "lesson.mp4", "key": "lesson-0000"},
            "range": [0.0, an.n / 2], "sample_fps": 2.0, "analysis_size": [AW, AH],
            "params": frame_params_for_output(params), "frames": frames, **changes}


def union_document(e: Engines, **changes) -> dict:
    """The same of a merged list: the frames that the union added have their ``origin``."""
    m = e.merge()
    doc = document(SimpleNamespace(decisions=m.decisions, n=e.a.n), e.a.p, **changes)
    for f, origin in zip(doc["frames"], m.origin):
        if origin:
            f["origin"] = origin
    assert doc["params"]["union"] is True
    return doc


def played(frames: list, params: dict) -> Engines:
    """The two runs over a stream, finished and merged."""
    e = Engines(params, (AW, AH), picture=frames.__getitem__)
    for g in frames:
        e.push(g)
    e.finish()
    e.merge()
    return e


@lru_cache(maxsize=4)          # a scene is 50 MB of screens and two engines: not all of them until the end
def scene(draw, **kw) -> tuple[list, Engines]:
    """A scene of test_union.py: its stream, and the two runs over it."""
    frames, params = draw(**kw)
    return frames, played(frames, params)


def beside_a_large_webcam():
    """moved_reference beside a webcam that is not in the timeline and moves a fifth of the screen."""
    frames, params = moved_reference()
    return with_webcam(frames, (424, 200, 632, 352)), params


def a_pointer_after_the_menu():
    """smaller_pending, and something the size of a pointer once the menu is closed and the added revisit is up."""
    frames, params = smaller_pending()
    for g in frames[165:175]:
        mark(g, 3)
    return frames, params


def a_page_that_came_back_before_the_added_frame():
    """moved_reference, with another page from sample 20 to 39: both runs keep that page and the return from it."""
    frames, params = moved_reference()
    other = screens(len(frames), page=lambda i: 1)
    for i in range(20, 40):
        frames[i] = other[i]
    return frames, params


def a_page_that_comes_back():
    return screens(60, sel=lambda i: 0, page=lambda i: int(20 <= i < 40)), {}


TWO_FLICKERS = {"off": 182, "flick": (152, 154), "new_page": 182}


def sections(out: str) -> dict[str, list[str]]:
    """What was printed for each item, by its label. Each one has a panel, which is taken away: the next call of
    the same test must write its own. Under the four pictures of a panel there is room for each line that was printed
    (18 px a line)."""
    found, lines = {}, []
    for line in out.splitlines():
        if line.startswith("  panel: "):
            panel = Path(line[len("  panel: "):])
            label = lines[0].split()[0]
            assert panel.name == f"explain_lesson-0000_{label}.png"
            with Image.open(panel) as image:
                image.load()                     # a whole picture, not only its header
                assert image.format == "PNG" and image.width > 4 * AW
                assert image.height >= 4 * AH + 18 * len(lines)
            panel.unlink()
            found[label], lines = lines, []
        elif not line.startswith("warning"):
            lines.append(line)
    assert lines == []
    return found


def union_lines(lines: list[str]) -> list[str]:
    return [ln[len("  union: "):] for ln in lines if ln.startswith("  union: ")]


@pytest.fixture
def explained(monkeypatch, tmp_path, capsys):
    """``explained(doc, stream, *args)``: explain.py on that frames.json and gray stream -> what it printed."""
    def run_it(doc: dict, stream: list, *args: str) -> str:
        monkeypatch.setattr(explain, "probe_video", lambda path: SimpleNamespace(path=path))
        monkeypatch.setattr(explain, "gray_stream_cache", lambda *a: np.stack(stream))
        path = tmp_path / "frames.json"
        path.write_text(json.dumps(doc), encoding="utf-8")
        assert explain.main(["--frames-json", str(path), "--home", str(tmp_path / "home"),
                             "--out", str(tmp_path / "panels"), *args]) == 0
        return capsys.readouterr().out

    return run_it


def test_the_replay_uses_the_switches_that_the_frames_json_was_written_with(explained, tmp_path):
    """The text is selected again and again and edited under its mask: today's engine keeps the edit, an engine
    older than dedup-1.3 did not. A frames.json of that engine has no ``block_compare``; replayed with today's default
    it would get a frame that it does not have, and masked blocks that its engine never looked at."""
    stream = selecting(200, text=lambda i: EDITED if i >= 120 else QUERY)
    before, today = run(stream, OFF), run(stream, P)
    assert [d.sample for d in before.decisions] == [2] and [d.sample for d in today.decisions] == [2, 122]
    old = document(before, OFF, algo_version="dedup-1.2")
    old["params"] = {k: v for k, v in old["params"].items() if not k.startswith("block_") and k != "union"}
    out = explained(old, stream, "--sample", "122")
    assert "warning" not in out and "masked block" not in out and out.startswith("k122 k=122 t=61.0s: same ")
    assert (tmp_path / "panels" / "explain_lesson-0000_k122.png").is_file()
    out = explained(document(today, P), stream, "--frame", "F0002")       # written with the switch: as it says
    assert "warning" not in out and "masked block x=" in out and ": letters at " in out
    out = explained(document(before, P), stream, "--sample", "122")       # a list that the replay does not give
    assert out.startswith("warning: the replay kept 2 frames, frames.json has 1")


def test_a_masked_block_is_printed_with_its_verdict_and_the_cells_left_out(explained):
    """A clock ticks in the text that is selected again and again: its cell and the ones around it are left out of the
    block. With nothing selected the block is the same as in the image, and there is no place of a change to print."""
    stream = ticking(selecting(80), 312, 152)
    out = explained(document(run(stream, P), P), stream, "--sample", "60", "--sample", "66")
    same, left_out, selected, left_out_again = [ln for ln in out.splitlines()
                                                if ln.startswith(("  masked block ", "  left out "))]
    assert same == "  masked block x=184..336 y=136..192: same"
    assert selected.startswith("  masked block x=184..336 y=136..192: highlight at x=196..326 y=147..179 px=")
    assert left_out == left_out_again and left_out.endswith(": x=312..336 y=144..168")


# --- the union of two runs -------------------------------------------------------------------------

def test_a_frame_that_the_union_added_is_explained_by_the_plain_run(explained):
    """Against the reference of the plain run the frame is a change of four blobs. The run with the block
    comparison saw one of them, the size of a pointer: its panel would say why the frame is not there."""
    stream, e = scene(moved_reference)
    assert listing(e.merged) == "a@2[0] a@122[120] b@152[150] a@192[190]"
    lines = sections(explained(union_document(e), stream, "--frame", "f0003"))["F0003"]
    assert lines[0].startswith("F0003 k=152 t=76.0s: change px=480 blobs=4 ")
    assert not any("masked block" in ln for ln in lines)            # the plain run has none
    kept_by, compared, did = union_lines(lines)
    assert kept_by == ("explained by the plain run (block_compare off), which kept this frame; the run with the "
                       "block comparison kept nothing at this sample: cursor px=120 blobs=1")
    assert compared == ("compared with sample 2, the frame before it in its own run (F0001); F0002 comes before it "
                        "on the list")           # the first run took its first frame at that sample: the same picture
    note = e.merged.outcomes[1]
    assert did == (f"frame 2 of the plain run (settled) -> F0003, with its picture; moving area {note['moving']:.2f} "
                   f"of the screen (a camera view from 0.2), webcams 0.00 (from 0.5); against the picture of the "
                   f"first run before it: cursor, after it: change")


def test_an_added_frame_compared_with_the_picture_before_it_on_the_list_has_no_such_line(explained):
    """The frame before it on the list is of the other run, taken at the sample at which its own run took its own: one
    picture. A line that names a difference would send the reader after nothing."""
    stream, e = scene(beside_webcam)
    assert listing(e.merged).startswith("a@2[0] b@122[120] ") and e.b.decisions[0].sample == 2
    kept_by, did = union_lines(sections(explained(union_document(e), stream, "--frame", "F0002"))["F0002"])
    assert kept_by.startswith("explained by the plain run") and did.startswith("frame 2 of the plain run (settled) ->")


def test_the_frame_after_an_added_one_names_the_frame_that_it_was_compared_with(explained):
    stream, e = scene(moved_reference)
    out = sections(explained(union_document(e), stream, "--frame", "F0004", "--frame", "F0002"))
    assert out["F0004"][0].startswith("F0004 k=192 t=96.0s: change ")
    assert any("masked block" in ln for ln in out["F0004"])          # the run with the block comparison
    assert union_lines(out["F0004"]) == [
        "compared with sample 122, the frame before it in its own run (F0002); F0003 comes before it on the list",
        "frame 3 of the plain run (settled) -> not on the list: F0004 is the picture of the same moment"]
    assert union_lines(out["F0002"]) == []       # compared with the frame before it, and the plain run kept nothing


def test_a_frame_compared_with_a_return_that_both_runs_took_names_the_frame_of_the_list(explained):
    """The plain run compared its frame with its own return to the first page, at sample 42. The first run took that
    return too, at the same sample: the list has it, as F0003, though not right before the added frame."""
    stream, e = scene(a_page_that_came_back_before_the_added_frame)
    assert listing(e.merged) == "a@2[0] a@22[20] a@42[40]=F1 a@122[120] b@152[150] a@192[190]"
    lines = union_lines(sections(explained(union_document(e), stream, "--frame", "F0005"))["F0005"])
    assert lines[1] == ("compared with sample 42, the frame before it in its own run (F0003); F0004 comes before it "
                        "on the list")


def test_an_added_revisit_says_which_frame_it_is_again(explained):
    """For the plain run the screen is its first frame; the list names the frame that has the edited text."""
    stream, e = scene(smaller_pending)
    assert listing(e.merged) == "a@2[0] a@122[120] b@152[150] b@155[153]=F2 a@187[185]"
    lines = sections(explained(union_document(e), stream, "--frame", "F0004"))["F0004"]
    assert lines[0].startswith("F0004 k=155 t=77.5s: change ")
    kept_by, did = union_lines(lines)            # its own run compared it with F0003, the frame before it
    assert kept_by.endswith("kept nothing at this sample: same px=0 blobs=0")
    assert did.startswith("frame 3 of the plain run (settled) -> F0004: the screen of F0002 again, with no image of "
                          "its own; moving area ")


def test_a_start_that_the_list_moved_is_told_with_both_starts(explained):
    stream, e = scene(smaller_pending, **TWO_FLICKERS)
    assert listing(e.merged) == "a@2[0] a@122[120] b@152[150] a@156[154] a@184[182]"
    out = sections(explained(union_document(e), stream, "--frame", "F0004", "--frame", "F0003", "--frame", "F0005"))
    moved = "starts at sample 154 on the list; its own run dates it from sample 150"
    assert moved in union_lines(out["F0004"])
    assert not any("starts at" in ln for ln in out["F0003"] + out["F0005"])


def test_the_first_frame_of_the_first_run_after_a_frame_of_the_plain_run(explained):
    """It is not the first of the list any more, and there is nothing before it that it was compared with."""
    stream, e = scene(earlier_first)
    assert listing(e.merged).startswith("b@2[0] a@8[5]")
    out = sections(explained(union_document(e), stream, "--frame", "F0001", "--frame", "F0002"))
    assert union_lines(out["F0002"]) == [
        "it is the first frame of its own run; F0001 comes before it on the list",
        "starts at sample 5 on the list; its own run dates it from sample 0",
        "kind settled on the list, first in its own run"]
    kept_by, did = union_lines(out["F0001"])     # first on the list and in its own run
    assert kept_by.startswith("explained by the plain run")
    assert did.startswith("frame 1 of the plain run (first) -> F0001, with its picture; ")
    assert did.endswith("; against the picture of the first run before it: no picture, after it: change")


def test_an_ignored_sample_while_an_added_frame_is_up_says_so(explained):
    """The panel is the one of the run with the block comparison, whose reference is not what the list shows."""
    stream, e = scene(moved_reference)
    labels = [f"k{k}" for k in (149, 150, 160, 189, 210)]
    out = sections(explained(union_document(e), stream, *(a for lb in labels for a in ("--sample", lb[1:]))))
    up = ("F0003, a frame of the plain run, is up on the list at this sample; the panel compares with the last frame "
          "of the run with the block comparison")
    assert out["k160"][0].startswith("k160 k=160 t=80.0s: cursor px=120 blobs=1 ")
    assert {lb: union_lines(out[lb]) for lb in labels} == {"k149": [], "k150": [up], "k160": [up], "k189": [up],
                                                           "k210": []}


def largest_ignored(rows: list, n: int) -> list[str]:
    """The picks of --top-ignored: the largest differences that are no change, 3 samples or more apart."""
    picked: list[int] = []
    for r in sorted((r for r in rows if r[11] != CHANGE and r[-1] > 0), key=lambda r: (-r[-1], r[0])):
        if len(picked) < n and all(abs(r[0] - k) >= 3 for k in picked):
            picked.append(r[0])
    return [f"k{k}" for k in picked]


def test_top_ignored_leaves_out_the_samples_at_which_an_added_frame_is_up(explained):
    """The first run ignored them, and the list shows them: they are no miss. Without the union they are, and the
    picks are those of the run alone."""
    stream, e = scene(moved_reference)
    alone = run(stream, P)
    every = largest_ignored(alone.rows, 10)
    under = [k for k in every if 150 <= int(k[1:]) < 190]
    assert under and len(every) > len(under)
    picks = largest_ignored([r for r in alone.rows if not 150 <= r[0] < 190], 10)
    out = explained(union_document(e), stream, "--top-ignored", "10")
    assert "warning:" not in out and "union:" not in out and list(sections(out)) == picks
    out = explained(document(alone, {**P, "union": False}), stream, "--top-ignored", "10")
    assert "warning:" not in out and "union:" not in out and list(sections(out)) == every
    out = explained(document(alone, {**P, "union": False}), stream, "--top-ignored", "2")
    assert list(sections(out)) == every[:2]


def test_top_ignored_keeps_the_samples_under_the_return_to_a_picture_of_the_first_run(explained):
    """After the return the list shows the picture that the first run compares with. What that run ignored there
    is in no frame: it is what the option looks for. Only the samples under the added picture are left out."""
    stream, e = scene(a_pointer_after_the_menu)
    assert listing(e.merged) == "a@2[0] a@122[120] b@152[150] b@155[153]=F2 a@187[185]"
    rows = run(stream, P).rows
    under = [r[0] for r in rows if 153 <= r[0] < 185 and r[11] != CHANGE and r[-1] > 0]
    assert under == list(range(165, 175))
    picks = largest_ignored([r for r in rows if not 150 <= r[0] < 153], 30)
    assert {f"k{k}" for k in under} & set(picks)
    assert picks != largest_ignored([r for r in rows if not 150 <= r[0] < 185], 30)
    assert list(sections(explained(union_document(e), stream, "--top-ignored", "30"))) == picks


def test_smallest_and_kind_explain_each_frame_of_the_list_by_the_run_that_kept_it(explained):
    """The added revisit (F0004) has no picture of its own: --smallest passes it by, --kind does not."""
    stream, e = scene(smaller_pending)
    doc = union_document(e)
    pictures = [d for d in e.merged.decisions[1:] if d.same_as is None]
    order = [f"F{d.n:04d}" for d in sorted(pictures, key=lambda d: d.frac)]
    out = sections(explained(doc, stream, "--smallest", "9"))
    assert list(out) == order and sorted(order) == ["F0002", "F0003", "F0005"]
    out = sections(explained(doc, stream, "--kind", "settled"))
    by_plain = [lb for lb, lines in out.items() if any("explained by the plain run" in ln for ln in lines)]
    assert list(out) == ["F0002", "F0003", "F0004", "F0005"] and by_plain == ["F0003", "F0004"]


# --- what the merge did with the frames of the plain run that are not on the list ------------------

def test_a_frame_of_the_plain_run_refused_as_a_camera_view_is_told_as_one(explained):
    stream, e = scene(beside_a_large_webcam)
    note = e.merged.outcomes[1]
    assert e.merged.added == 0 and (note["sample"], note["outcome"]) == (152, "camera")
    assert note["moving"] >= MOVING_MAX
    lines = sections(explained(union_document(e), stream, "--sample", "152"))["k152"]
    assert lines[0].startswith("k152 k=152 t=76.0s: cursor px=120 blobs=1 ")            # the run that is on the list
    assert union_lines(lines) == [
        f"frame 2 of the plain run (settled) -> not on the list: a camera view; moving area {note['moving']:.2f} of "
        f"the screen (a camera view from 0.2), webcams 0.00 (from 0.5)"]


@pytest.mark.parametrize("draw, kw, sample, starts, ends", [
    (smaller_pending, {"off": 182, "new_page": 182}, 152,
     "frame 2 of the plain run (settled) -> not on the list: F0003 is the picture of the same moment", "moment"),
    (moved_reference, {"edits": (162,), "off": 180}, 152,
     "frame 2 of the plain run (settled) -> not on the list: nothing new against F0003; moving area ",
     "against the picture of the first run before it: cursor, after it: same"),
    (a_page_that_comes_back, {}, 42,
     "frame 3 of the plain run (settled) -> not on the list: a screen that the plain run had seen before, and the "
     "first run has a frame of that moment, the frame before it on the list shows that screen already, or no "
     "earlier frame of the list stands for the one that it repeats; moving area ", "webcams 0.00 (from 0.5)"),
], ids=["answered", "nothing new", "a revisit of both runs"])
def test_a_frame_of_the_plain_run_that_is_not_on_the_list_says_why(explained, draw, kw, sample, starts, ends):
    stream, e = scene(draw, **kw)
    assert e.merged.added == 0
    out = explained(union_document(e), stream, "--sample", str(sample))
    (did,) = union_lines(sections(out)[f"k{sample}"])
    assert "warning:" not in out and did.startswith(starts) and did.endswith(ends)


@pytest.fixture
def camera_at(monkeypatch):
    """``camera_at(k)``: a webcam of the timeline covers the screen at sample k, for the question of the merge only
    (the two runs are what they were)."""
    from va import union

    def set_it(k: int) -> None:
        real = union.merge_lists
        monkeypatch.setattr(union, "merge_lists",
                            lambda *a, **kw: real(*a, **{**kw, "webcam_area": lambda i: float(i == k)}))

    return set_it


def test_a_camera_view_that_ends_an_added_state_says_which_frame_the_list_shows_again(explained, camera_at):
    camera_at(155)
    stream, params = smaller_pending()
    e = played(stream, params)
    assert (e.merged.outcomes[2]["outcome"], listing(e.merged)) == (
        "closes", "a@2[0] a@122[120] b@152[150] b@155[153]=F2 a@187[185]")
    out = explained(union_document(e), stream, "--frame", "F0004")
    assert "warning:" not in out
    assert union_lines(sections(out)["F0004"])[-1].startswith(
        "frame 3 of the plain run (settled) -> F0004: a camera view that ends an added state; the list shows F0002 "
        "again; moving area ")


def test_without_revisits_the_return_and_the_closing_camera_view_are_told_with_their_own_image():
    """--no-revisit, on drawn timelines: what the merge would add as a revisit has its own picture."""
    a = [PAGE_A, PAGE_B, PAGE_D]
    for b, hot, want in (
            ([PAGE_A, PAGE_B, (40, "C", 38, None), (60, "B", 58, None), PAGE_D], [],
             "frame 4 of the plain run (settled) -> F0004: the screen of F0002 again, with its own image; "),
            ([PAGE_A, PAGE_B, (40, "C", 38, None), (50, "CAM", 48, None), PAGE_D], [{"k0": 48, "k1": 76, "frac": 0.6}],
             "frame 4 of the plain run (settled) -> F0004: a camera view that ends an added state; it has its own "
             "image; ")):
        m, _pic = merged(a, b, hot=hot, revisit=False)
        assert [d.same_as for d in m.decisions] == [None] * 5
        eng = SimpleNamespace(merged=m, a=SimpleNamespace(decisions=decisions(a), inspect={}, settle_pairs=2),
                              b=SimpleNamespace(decisions=decisions(b), inspect={}))
        assert union_lines(explain._union_notes(eng, b[3][0]))[-1].startswith(want)
        m, _pic = merged(a, b, hot=hot)                              # with revisits: no image of its own
        eng.merged = m
        assert m.decisions[3].same_as == 2 and "its own image" not in "".join(explain._union_notes(eng, b[3][0]))


def test_an_added_frame_compared_with_a_frame_that_nothing_stands_for_says_so(explained, camera_at):
    """The plain run compared what is dragged with the frame before it, which was refused as a camera view."""
    camera_at(131)
    stream, params = backoff()
    e = played(stream, params)
    assert listing(e.merged).startswith("a@2[0] a@106[100] a@122[107] a@127[125] b@144[138] ")
    out = explained(union_document(e), stream, "--frame", "F0005")
    assert "warning:" not in out and union_lines(sections(out)["F0005"])[1] == (
        "compared with sample 131, the frame before it in its own run (not on the list); F0004 comes before it on "
        "the list")


def test_a_frame_compared_with_a_revisit_that_gave_way_says_that_it_is_not_on_the_list():
    """On drawn timelines: at 39 the first run took the screen for its first frame again, at 40 the plain run took it
    as new. The first run's next frame was compared with the one at 39. What the merge says of the plain run's frame
    of the same number (3, at 20: F0003 stands for it) is not about that one."""
    a = [PAGE_A, PAGE_B, (39, "C", 38, 0), PAGE_D]
    b = [PAGE_A, (10, "E", 8, None), PAGE_B, (40, "C", 38, None), PAGE_D]
    m, _pic = merged(a, b)
    assert listing(m) == "a@2[0] b@10[8] a@20[18] b@40[38] a@80[78]" and [d.sample for d in m.dropped] == [39]
    eng = SimpleNamespace(merged=m, a=SimpleNamespace(decisions=decisions(a), inspect={}, settle_pairs=2),
                          b=SimpleNamespace(decisions=decisions(b), inspect={}))
    assert union_lines(explain._union_notes(eng, 80))[0] == (
        "compared with sample 39, the frame before it in its own run (not on the list); F0004 comes before it on the "
        "list")
    assert not any("compared with" in ln for ln in explain._union_notes(eng, 40))      # its own run: the one at 20
    assert union_lines(explain._union_notes(eng, 40))[:2] == [
        "explained by the plain run (block_compare off), which kept this frame; the run with the block comparison "
        "kept nothing at this sample",
        "the revisit of F0001 that the run with the block comparison kept at sample 39 gave way to this picture"]


def test_a_frame_compared_with_a_frame_that_a_picture_of_another_sample_answers_names_that_picture():
    """On drawn timelines: the plain run took the second page one sample after the first run. Its frame is not on the
    list; the first run's picture of that moment stands for it."""
    a = [PAGE_A, PAGE_B, PAGE_D]
    b = [PAGE_A, (21, "B", 19, None), (40, "C", 38, None), PAGE_D]
    m, _pic = merged(a, b)
    assert listing(m) == "a@2[0] a@20[18] b@40[38] a@80[78]"
    eng = SimpleNamespace(merged=m, a=SimpleNamespace(decisions=decisions(a), inspect={}, settle_pairs=2),
                          b=SimpleNamespace(decisions=decisions(b), inspect={}))
    assert union_lines(explain._union_notes(eng, 40))[1] == (
        "compared with sample 21, the frame before it in its own run (F0002 stands for it on the list); F0002 comes "
        "before it on the list")


LEFT_OUT = ("not on the list: a screen that the plain run had seen before, and the first run has a frame of that "
            "moment, the frame before it on the list shows that screen already, or no earlier frame of the list stands "
            "for the one that it repeats; moving area ")


def test_a_revisit_of_the_plain_run_that_is_left_out_has_one_of_the_three_reasons_of_its_line():
    """On drawn timelines, one for each reason that the line gives."""
    def stub(a, b):
        m, _pic = merged(a, b)
        return m, SimpleNamespace(merged=m, a=SimpleNamespace(decisions=decisions(a), inspect={}, settle_pairs=2),
                                  b=SimpleNamespace(decisions=decisions(b), inspect={}))

    # the first run has a frame of that moment: the plain run goes back from an added state, and that frame ends it
    m, eng = stub([PAGE_A, PAGE_B, (52, "E", 51, None), PAGE_D],
                  [PAGE_A, PAGE_B, (40, "C", 38, None), (50, "B", 48, 1), (62, "X", 60, None), PAGE_D])
    assert listing(m) == "a@2[0] a@20[18] b@40[38] a@52[51] b@62[60] a@80[78]"
    up, did = union_lines(explain._union_notes(eng, 50))
    assert up.startswith("F0003, a frame of the plain run, is up on the list at this sample; ")
    assert did.startswith("frame 4 of the plain run (settled) -> " + LEFT_OUT)
    # the frame that the plain run kept next was compared with that revisit, which is not on the list
    assert union_lines(explain._union_notes(eng, 62))[1] == (
        "compared with sample 50, the frame before it in its own run (not on the list); F0004 comes before it on the "
        "list")

    # the frame before it on the list shows that screen already: no added state is up
    m, eng = stub([PAGE_A, PAGE_B, PAGE_D], [PAGE_A, PAGE_B, (40, "B", 38, 1), PAGE_D])
    assert listing(m) == "a@2[0] a@20[18] a@80[78]" and m.outcomes[2]["outcome"] == "revisit"
    [did] = union_lines(explain._union_notes(eng, 40))
    assert did.startswith("frame 3 of the plain run (settled) -> " + LEFT_OUT)

    # no earlier frame of the list stands for the one that it repeats: that one was refused as a camera view
    m, eng = stub([PAGE_A, PAGE_B, PAGE_D],
                  [PAGE_A, PAGE_B, (40, "C", 38, None, "heartbeat"), (50, "X", 48, None), (60, "C", 58, 2), PAGE_D])
    assert listing(m) == "a@2[0] a@20[18] b@50[48] a@80[78]"
    assert [o["outcome"] for o in m.outcomes[2:5]] == ["camera", "added", "revisit"]
    up, did = union_lines(explain._union_notes(eng, 60))
    assert up.startswith("F0003, a frame of the plain run, is up on the list at this sample; ")
    assert did.startswith("frame 5 of the plain run (settled) -> " + LEFT_OUT)


def test_an_added_frame_at_the_sample_of_a_revisit_that_gave_way_says_what_the_first_run_took_it_for():
    a = [PAGE_A, PAGE_B, (40, "C", 38, 0), PAGE_D]
    b = [PAGE_A, PAGE_B, (40, "C", 38, None), PAGE_D]
    m, _pic = merged(a, b)
    assert listing(m) == "a@2[0] a@20[18] b@40[38] a@80[78]" and [d.sample for d in m.dropped] == [40]
    eng = SimpleNamespace(merged=m, a=SimpleNamespace(decisions=decisions(a), inspect={}, settle_pairs=2),
                          b=SimpleNamespace(decisions=decisions(b), inspect={}))
    assert union_lines(explain._union_notes(eng, 40))[0] == (
        "explained by the plain run (block_compare off), which kept this frame; the run with the block comparison "
        "took this sample for F0001 again, a revisit that gave way to this picture")


# --- the replay against the document ---------------------------------------------------------------

@pytest.mark.parametrize("draw, kw", [(moved_reference, {}), (smaller_pending, {}), (smaller_pending, TWO_FLICKERS),
                                      (backoff, {}), (beside_webcam, {}), (earlier_first, {})],
                         ids=["added", "revisit", "moved start", "backoff", "webcam", "earlier first"])
def test_no_warning_when_the_replay_is_the_document(explained, draw, kw):
    stream, e = scene(draw, **kw)
    assert e.merged.added
    assert "warning:" not in explained(union_document(e), stream, "--sample", "20")
    alone = document(e.a, {**e.a.p, "union": False})
    out = explained(alone, stream, "--sample", "20", "--sample", "152")
    assert "warning:" not in out and "union:" not in out


def test_no_warning_when_the_document_is_of_a_range(explained):
    """The starts of a frames.json are times of the video, not of the range; so is the time of a panel."""
    stream, e = scene(moved_reference)
    doc = union_document(e, range=[60.3, 175.3])
    for f in doc["frames"]:
        f["start"] = round(f["start"] + 60.3, 3)
    out = explained(doc, stream, "--frame", "F0003")
    assert "warning:" not in out and out.startswith("F0003 k=152 t=136.3s: change ")


def warning(out: str) -> str:
    """The warning of a run of explain.py: one line, the first."""
    first, *others = out.splitlines()
    assert first.startswith("warning: ") and not any(ln.startswith("warning") for ln in others)
    return first


@pytest.mark.parametrize("i, change, sample", [
    (2, {"origin": None}, 152), (2, {"start": 75.5}, 152), (1, {"origin": "plain"}, 122), (3, {"same_as": None}, 155),
    (3, {"same_as": "F0001"}, 155), (4, {"kind": "motion"}, 187), (1, {"sample": 123}, 123)],
    ids=["no origin", "start", "origin", "no revisit", "revisit of another", "kind", "sample"])
def test_a_document_that_differs_in_one_field_gets_a_warning_that_names_the_frame(explained, i, change, sample):
    stream, e = scene(smaller_pending)
    doc = union_document(e)
    doc["frames"][i] = {k: v for k, v in {**doc["frames"][i], **change}.items() if k == "same_as" or v is not None}
    out = explained(doc, stream, "--sample", "20")
    assert warning(out) == (f"warning: the replay kept 5 frames, frames.json has 5; they differ from frame {i + 1} on "
                            f"(sample {sample}): params or decoder changed?. The panels explain the replay.")
    assert list(sections(out)) == ["k20"]


def test_a_document_with_a_frame_less_or_more_at_the_end_gets_a_warning_that_names_it(explained):
    stream, e = scene(moved_reference)
    doc = union_document(e)
    last = doc["frames"].pop()
    assert "kept 4 frames, frames.json has 3; they differ from frame 4 on (sample 192)" in warning(
        explained(doc, stream, "--sample", "20"))
    doc["frames"] += [last, {**last, "id": "F0005", "sample": 220, "start": 109.0}]
    assert "kept 4 frames, frames.json has 5; they differ from frame 5 on (sample 220)" in warning(
        explained(doc, stream, "--sample", "20"))


def test_the_warning_for_a_document_of_another_version_says_which_wrote_it(explained):
    """Then the engine is what changed, and the hint about the parameters or the decoder would mislead."""
    stream, e = scene(moved_reference)
    doc = union_document(e, algo_version="dedup-1.3")
    doc["params"]["a_later_switch"] = True                                        # this engine does not know it
    assert "warning:" not in explained(doc, stream, "--sample", "20")             # another version, the same list
    del doc["frames"][2]
    line = warning(explained(doc, stream, "--sample", "20"))
    assert f"(sample 192): frames.json was written by dedup-1.3, this is {ALGO_VERSION}." in line
    assert "params or decoder" not in line


def test_a_document_of_before_the_union_is_replayed_without_it(explained):
    """dedup-1.3 had the block comparison and one run. Today's default would add a frame to its list."""
    stream, e = scene(moved_reference)
    old = document(run(stream, P), P, algo_version="dedup-1.3")
    assert old["params"].pop("union") is True and old["params"]["block_compare"] is True
    out = explained(old, stream, "--sample", "152", "--frame", "F0003")
    assert "warning:" not in out and "union:" not in out and "masked block" in out
    assert sections(out)["k152"][0].startswith("k152 k=152 t=76.0s: cursor px=120 blobs=1 ")
    old["params"]["union"] = True                                                # what the default would do
    assert "kept 4 frames, frames.json has 3; they differ from frame 3 on (sample 192)" in warning(
        explained(old, stream, "--sample", "152"))


# --- the items -------------------------------------------------------------------------------------

def test_a_sample_after_the_end_is_told_and_an_unknown_frame_or_no_item_is_refused(explained):
    stream, e = scene(moved_reference)
    doc = union_document(e)
    assert explained(doc, stream, "--sample", "230") == "k230: sample 230 not in the stream\n"
    with pytest.raises(SystemExit, match="unknown frame F0009"):
        explained(doc, stream, "--frame", "F0009")
    with pytest.raises(SystemExit, match="nothing to explain"):
        explained(doc, stream)


def test_the_stream_comes_from_the_cache_of_the_workspace_or_with_no_cache_from_the_video(monkeypatch, tmp_path):
    """The cache entry has the key of the video, and both ways get the parameters of the document: the span that was
    decoded is in them. Without --out the panels are in the debug folder of the workspace."""
    from va import extract
    stream, e = scene(moved_reference)
    doc = union_document(e)
    doc["params"]["range"] = [60.0, 175.0]
    path, home = tmp_path / "frames.json", tmp_path / "home"
    path.write_text(json.dumps(doc), encoding="utf-8")
    asked = []

    def cache(src, info, p, folder, key):
        asked.append(("cache", src, p["range"], Path(folder), key))
        return np.stack(stream)

    def decode(src, info, p):
        asked.append(("decode", src, p["range"]))
        return iter(stream)

    monkeypatch.setattr(explain, "probe_video", lambda path: SimpleNamespace(path=path))
    monkeypatch.setattr(explain, "gray_stream_cache", cache)
    monkeypatch.setattr(extract, "decode_gray", decode)
    panel = home / "debug" / "explain_lesson-0000_F0003.png"
    for option in ([], ["--no-cache"]):
        assert explain.main(["--frames-json", str(path), "--home", str(home), "--frame", "F0003", *option]) == 0
        panel.unlink()                           # each call wrote it
    assert asked == [("cache", "lesson.mp4", [60.0, 175.0], home / "debug" / "calib", "lesson-0000"),
                     ("decode", "lesson.mp4", [60.0, 175.0])]
