"""Unit tests for va.union (pure numpy, no ffmpeg). First the merge on drawn timelines: one test per clause of the
rule, the intervals, the masked blocks, and the invariants of every merged list (also on random timelines). Then
the two real runs side by side (``Engines``) on drawn screens: what makes the run with the block comparison let a
state go, and what the merge does with it."""
from functools import lru_cache

import numpy as np
import pytest

from test_dedup import AH, AW, EDITED, QUERY, editor, pixel_text, run, with_webcam
from va.dedup import CHANGE, CURSOR, HIGHLIGHT, LETTERS, SAME, Analyzer, Decision, pack_cells, unpack_cells
from va.union import MOVING_MAX, WEBCAM_MAX, Engines, Merged, Run, box_union_area, is_active, merge, merge_lists, plain

N = 200                    # samples of a drawn timeline (100 s at 2 samples a second)
SETTLE, MOTION = 2, 8      # the defaults in samples: settle_s 1 s, motion_interval_s 4 s


# --- helpers -------------------------------------------------------------------------------

def decisions(frames):
    """(sample, picture, start_sample, index of the frame it revisits or None[, kind[, hot_frac]]) -> Decisions."""
    out = []
    for i, f in enumerate(frames):
        k, _pic, start, same = f[:4]
        out.append(Decision(n=i + 1, sample=k, start_sample=0 if i == 0 else start,
                            kind="first" if i == 0 else (f[4] if len(f) > 4 else "settled"),
                            same_as=None if same is None else same + 1, frac=0.1, bbox=(0.0, 0.0, 1.0, 1.0), blobs=1,
                            hot_frac=f[5] if len(f) > 5 else 0.0, committed_at=k))
    return out


def merged(a, b, n=N, *, settle=SETTLE, motion=MOTION, hot=(), blocks=(), webcam=None, cursor=(), **kw):
    """Merge two drawn runs. A picture is a letter: two samples show the same screen when their letters are the
    same, and differ by a pointer when the pair of letters is in ``cursor``."""
    pic = {}
    for f in list(a) + list(b):
        assert pic.setdefault(f[0], f[1]) == f[1], f"sample {f[0]} has two pictures"
    pairs = {frozenset(c) for c in cursor}

    def verdict(k, ref):
        return SAME if pic[k] == pic[ref] else CURSOR if frozenset((pic[k], pic[ref])) in pairs else CHANGE

    m = merge_lists(decisions(a), decisions(b), n, settle=settle, motion=motion,
                    hot=list(hot), blocks=list(blocks), verdict=verdict,
                    webcam_area=webcam or (lambda k: 0.0), **kw)
    check(m, n, decisions(a), decisions(b), kw.get("revisit", True))
    return m, pic


def check(m: Merged, n: int, a: list, b: list, revisit: bool = True) -> None:
    """What every merged list keeps: numbers from 1, captures in order, each start after the capture before it
    and not after its own, a revisit of an earlier frame that has a picture, every block inside its frame."""
    ds = m.decisions
    assert [d.n for d in ds] == list(range(1, len(ds) + 1))
    assert len(m.origin) == len(m.source) == len(ds)
    prev = -1
    for i, d in enumerate(ds):
        assert prev < d.sample < n
        assert d.start_sample == 0 if i == 0 else prev < d.start_sample <= d.sample
        if d.same_as is not None:
            assert d.same_as < d.n and ds[d.same_as - 1].same_as is None
        src = m.source[i]
        assert (src.sample, src.hot_frac, src.committed_at) == (d.sample, d.hot_frac, d.committed_at)
        assert d.kind == ("first" if i == 0 else "settled" if src.kind == "first" else src.kind)     # one "first"
        assert (d.frac, d.bbox, d.blobs) == ((src.frac, src.bbox, src.blobs) if i or src.kind == "first"
                                             else (1.0, (0.0, 0.0, 1.0, 1.0), 0))
        assert src in (b if m.origin[i] else a) and m.origin[i] in ("", "plain")
        prev = d.sample
    ends = [d.start_sample for d in ds[1:]] + [n]
    for r in m.masked_blocks:
        d = ds[r["n"] - 1]
        assert d.start_sample <= r["k0"] < r["k1"] <= ends[r["n"] - 1]
    kept = {d.sample for d, o in zip(ds, m.origin) if not o}       # every picture of A is still there
    assert {d.sample for d in a if d.same_as is None} <= kept
    assert m.dropped == [d for d in a if d.sample not in kept]           # so only revisits of A are dropped
    on = {m.source[i].n: i + 1 for i in range(len(ds)) if m.origin[i]}
    assert [(x["n"], x["sample"]) for x in m.outcomes] == [(d.n, d.sample) for d in b]     # one word for each frame of B
    for x in m.outcomes:
        assert x["frame"] == on.get(x["n"])
        assert x["outcome"] in (("added", "returns", "closes") if x["frame"] else ("answered", "camera", "same", "revisit"))
        if x["frame"]:
            assert ds[x["frame"] - 1].same_as == (x["by"] if revisit else None)
            assert (x["by"] is None) == (x["outcome"] == "added")
        else:
            assert x["by"] is None or 1 <= x["by"] <= len(ds)
            assert (x["by"] is not None) or x["outcome"] not in ("answered", "same")


def show(m: Merged, pic: dict, n: int = N) -> str:
    """a@20[18,38)<B>: a frame of run A captured at sample 20 that stands from 18 to 38 and shows picture B;
    b@50[48,78)=20<B>: a frame of run B that is the picture of sample 20 again (no image of its own)."""
    ds = m.decisions
    ends = [d.start_sample for d in ds[1:]] + [n]
    out = []
    for d, o, e in zip(ds, m.origin, ends):
        same = None if d.same_as is None else ds[d.same_as - 1].sample
        out.append(f"{'b' if o else 'a'}@{d.sample}[{d.start_sample},{e}){'' if same is None else f'={same}'}"
                   f"<{pic[d.sample if same is None else same]}>")
    return " ".join(out)


def lines(m: Merged) -> list:
    return [(m.decisions[r["n"] - 1].sample, r["k0"], r["k1"], r["cls"]) for r in m.masked_blocks]


def outcomes(m: Merged) -> list:
    return [(x["sample"], x["outcome"]) for x in m.outcomes]


A, B, D = (2, "A", 0, None), (20, "B", 18, None), (80, "D", 78, None)
C = (40, "C", 38, None)


# --- the list when nothing is added ----------------------------------------------------------

def test_two_equal_runs_give_the_list_of_the_first():
    m, pic = merged([A, B, D], [A, B, D], blocks=[{"n": 2, "k0": 30, "k1": 60, "box": (1, 2, 3, 4), "cls": LETTERS}])
    assert m.decisions == decisions([A, B, D]) and m.origin == ["", "", ""] and m.added == 0
    assert m.masked_blocks == [{"n": 2, "k0": 30, "k1": 60, "box": (1, 2, 3, 4), "cls": LETTERS}]
    assert outcomes(m) == [(2, "answered"), (20, "answered"), (80, "answered")]


def test_a_run_without_frames_gives_an_empty_list():
    m, _pic = merged([], [])
    assert (m.decisions, m.origin, m.source, m.masked_blocks) == ([], [], [], [])


def test_revisits_of_the_first_run_keep_pointing_at_their_pictures_after_the_numbers_change():
    a = [A, B, (60, "A", 58, 0), D, (120, "B", 118, 1)]
    m, pic = merged(a, [A, B, C, (60, "A", 58, 0), D, (120, "B", 118, 1)])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@40[38,58)<C> a@60[58,78)=2<A> a@80[78,118)<D> a@120[118,200)=20<B>"
    assert [d.same_as for d in m.decisions] == [None, None, None, 1, None, 2]


# --- a frame of the plain run is added, and how its state ends ---------------------------------

def test_a_state_that_only_the_plain_run_kept_is_added_with_its_picture():
    m, pic = merged([A, B, D], [A, B, C, D])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@40[38,78)<C> a@80[78,200)<D>"
    assert m.origin == ["", "", "plain", ""] and m.added == 1
    assert m.decisions[2].same_as is None and m.source[2] == decisions([A, B, C, D])[2]
    assert outcomes(m)[2] == (40, "added")


def test_the_added_state_ends_with_the_return_to_the_picture_before_it():
    m, pic = merged([A, B, D], [A, B, C, (50, "B", 48, 1), D])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@40[38,48)<C> b@50[48,78)=20<B> a@80[78,200)<D>"
    assert outcomes(m)[2:4] == [(40, "added"), (50, "returns")]


def test_without_revisits_what_the_plain_run_adds_has_its_own_picture():
    """--no-revisit: no frame of the list is a revisit, whichever run it comes from. The return, and the camera
    view that ends an added state, stand where they stood, each with its own picture (which the run without
    revisits took). A record of changed text loses the time in which such a picture is up."""
    blocks = [{"n": 2, "k0": 30, "k1": 70, "box": (1, 2, 3, 4), "cls": LETTERS}]
    for revisit, last in ((True, "b@60[58,78)=20<B>"), (False, "b@60[58,78)<B>")):
        m, pic = merged([A, B, D], [A, B, C, (60, "B", 58, None), D], blocks=blocks, revisit=revisit)
        assert show(m, pic) == f"a@2[0,18)<A> a@20[18,38)<B> b@40[38,58)<C> {last} a@80[78,200)<D>"
        assert (m.outcomes[3]["outcome"], m.outcomes[3]["by"]) == ("returns", 2)
        assert lines(m) == [(20, 30, 38, LETTERS)] + ([(60, 58, 70, LETTERS)] if revisit else [])
    m, pic = merged([A, B, D], [A, B, C, (50, "CAM", 48, None), D], hot=[{"k0": 48, "k1": 76, "frac": 0.6}],
                    revisit=False)
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@40[38,48)<C> b@50[48,78)<CAM> a@80[78,200)<D>"
    assert (m.outcomes[3]["outcome"], m.outcomes[3]["by"]) == ("closes", 2)


def test_two_states_in_a_row_are_added_and_the_return_follows():
    m, pic = merged([A, B, D], [A, B, C, (50, "E", 48, None), (60, "B", 58, 1), D])
    assert show(m, pic) == ("a@2[0,18)<A> a@20[18,38)<B> b@40[38,48)<C> b@50[48,58)<E> b@60[58,78)=20<B> "
                            "a@80[78,200)<D>")


def test_an_added_state_that_comes_back_is_a_revisit_of_the_added_picture():
    b = [A, B, C, (50, "B", 48, 1), (60, "C", 58, 2), (66, "B", 64, 1), D]
    m, pic = merged([A, B, D], b)
    assert show(m, pic) == ("a@2[0,18)<A> a@20[18,38)<B> b@40[38,48)<C> b@50[48,58)=20<B> b@60[58,64)=40<C> "
                            "b@66[64,78)=20<B> a@80[78,200)<D>")
    assert [d.same_as for d in m.decisions] == [None, None, None, 2, 3, 2, None]


def test_a_return_that_differs_by_a_pointer_is_a_return_only_while_an_added_state_is_up():
    """Against the picture before it, "cursor" is enough right after an added frame (the engine's own test for a
    screen that came back); anywhere else a frame of the plain run that differs by a pointer is a state of its own."""
    m, pic = merged([A, B, D], [A, B, C, (50, "b", 48, None), D], cursor=["Bb"])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@40[38,48)<C> b@50[48,78)=20<B> a@80[78,200)<D>"
    m, pic = merged([A, B, D], [A, B, (50, "b", 48, None), D], cursor=["Bb"])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,48)<B> b@50[48,78)<b> a@80[78,200)<D>"


def test_next_to_a_frame_of_the_first_run_nothing_is_read_as_a_return():
    """A revisit of the first run of the same moment: the plain run's frame that differs from B by a pointer is
    a state of its own there, and takes the place of that revisit."""
    m, pic = merged([A, B, (51, "A", 50, 0), D], [A, B, C, (50, "b", 48, None), D], cursor=["Bb"])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@40[38,48)<C> b@50[48,78)<b> a@80[78,200)<D>"
    # and a revisit of the plain run next to a picture of the first run adds nothing: that picture ends the state,
    # at its own start (the plain run saw the screen change at 48, but to another picture than E)
    m, pic = merged([A, B, (52, "E", 51, None), D], [A, B, C, (50, "B", 48, 1), (52, "E", 51, None), D])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@40[38,51)<C> a@52[51,78)<E> a@80[78,200)<D>"


def test_a_camera_view_that_only_the_plain_run_kept_ends_the_added_state():
    """The list goes back to the picture that the first run shows there, with no image."""
    hot = [{"k0": 48, "k1": 76, "frac": 0.6}]
    m, pic = merged([A, B, D], [A, B, C, (50, "CAM", 48, None), D], hot=hot)
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@40[38,48)<C> b@50[48,78)=20<B> a@80[78,200)<D>"
    assert outcomes(m)[2:4] == [(40, "added"), (50, "closes")]
    # with no added state up, the camera view changes nothing
    m, pic = merged([A, B, D], [A, B, (50, "CAM", 48, None), D], hot=hot)
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,78)<B> a@80[78,200)<D>" and outcomes(m)[2] == (50, "camera")


def test_a_camera_view_ends_nothing_where_the_first_run_has_its_next_frame():
    """Next to a frame of the first run, and when that run's next frame has already begun, that frame ends the
    added state: no revisit is put before it."""
    hot = [{"k0": 8, "k1": 16, "frac": 0.6}, {"k0": 48, "k1": 56, "frac": 0.6}]
    b = [A, (10, "CAM", 8, None), B, C, (51, "CAM", 48, 1), (60, "D", 58, None)]
    m, pic = merged([A, B, (52, "D", 51, None)], b, hot=hot)
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@40[38,51)<C> a@52[51,200)<D>"
    b = [A, B, C, (50, "CAM", 48, None), (80, "D", 76, None)]
    m, pic = merged([A, B, (80, "D", 45, None)], b, hot=[{"k0": 48, "k1": 76, "frac": 0.6}])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@40[38,45)<C> a@80[45,200)<D>"


def test_a_camera_view_before_the_next_frame_of_the_first_run_ends_the_added_state_until_that_frame_starts():
    """The first run has a frame of the same moment, but dates it from after the camera view began (55): until
    then the list shows what that run alone shows there."""
    hot = [{"k0": 8, "k1": 16, "frac": 0.6}, {"k0": 48, "k1": 60, "frac": 0.6}]
    b = [A, (10, "CAM", 8, None), B, C, (50, "CAM", 48, 1), (62, "D", 60, None)]
    m, pic = merged([A, B, (56, "D", 55, None)], b, hot=hot)
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@40[38,48)<C> b@50[48,55)=20<B> a@56[55,200)<D>"


def test_after_a_camera_view_the_added_state_can_come_back():
    b = [A, B, C, (50, "CAM", 48, None), (60, "C", 58, 2), D]
    m, pic = merged([A, B, D], b, hot=[{"k0": 48, "k1": 56, "frac": 0.6}])
    assert show(m, pic) == ("a@2[0,18)<A> a@20[18,38)<B> b@40[38,48)<C> b@50[48,58)=20<B> b@60[58,78)=40<C> "
                            "a@80[78,200)<D>")


def test_a_return_to_a_camera_view_ends_nothing():
    """A known limit: the plain run goes back, on a shared screen, to a view that was refused as a camera view.
    The list has no picture of it, and the added state stands until the next frame of the first run."""
    b = [A, (10, "CAM", 8, None), B, C, (60, "CAM", 58, 1), (120, "E", 118, None)]
    m, pic = merged([A, B, (120, "E", 118, None)], b, hot=[{"k0": 8, "k1": 16, "frac": 0.6}])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@40[38,118)<C> a@120[118,200)<E>"


def test_a_revisit_of_the_plain_run_that_is_a_camera_view_ends_the_added_state_too():
    hot = [{"k0": 58, "k1": 76, "frac": 0.6}]
    b = [A, B, (30, "CAM", 28, None, "settled", 0.6), C, (60, "CAM", 58, 2), D]
    m, pic = merged([A, B, D], b, hot=hot)
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@40[38,58)<C> b@60[58,78)=20<B> a@80[78,200)<D>"


def test_the_next_frame_of_the_first_run_starts_where_the_plain_run_first_saw_its_screen():
    """The plain run captured D at sample 50, before the first run's own start of D (78): D begins at 48."""
    m, pic = merged([A, B, D], [A, B, C, (50, "D", 48, None), (82, "D", 80, 3)])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@40[38,48)<C> a@80[48,200)<D>"


def test_the_start_of_the_first_run_stands_when_the_plain_run_captured_the_screen_no_earlier():
    m, pic = merged([A, B, (80, "D", 50, None)], [A, B, C, (50, "D", 48, None), (82, "D", 81, 3)])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@40[38,50)<C> a@80[50,200)<D>"


def test_an_added_state_lasts_as_long_as_the_plain_run_saw_it():
    """The first run's next frame has a start of its own before the added capture (it followed one long change):
    the added state is not cut to its capture, it ends where the plain run saw the next change."""
    m, pic = merged([(10, "B", 0, None), D], [(3, "A", 0, None), (10, "B", 8, None), D])
    assert show(m, pic) == "b@3[0,8)<A> a@10[8,78)<B> a@80[78,200)<D>"
    m, pic = merged([(20, "B", 0, None), D], [(3, "A", 0, None), (20, "B", 16, None), D])
    assert show(m, pic) == "b@3[0,16)<A> a@20[16,78)<B> a@80[78,200)<D>"
    # a start of the first run that is after the added capture is that run's own word on a later change (an
    # edit under a mask, which the plain run sees late or not at all): it stands, after an image and after a return
    m, pic = merged([A, B, (80, "D", 60, None)], [A, B, C, (80, "D", 70, None)])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@40[38,60)<C> a@80[60,200)<D>"
    m, pic = merged([A, B, (80, "D", 60, None)], [A, B, C, (50, "B", 48, 1), (80, "D", 70, None)])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@40[38,48)<C> b@50[48,60)=20<B> a@80[60,200)<D>"
    m, pic = merged([A, B, (80, "D", 60, None)], [A, B, C, (50, "CAM", 48, None), (80, "D", 70, None)],
                    hot=[{"k0": 48, "k1": 70, "frac": 0.6}])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@40[38,48)<C> b@50[48,60)=20<B> a@80[60,200)<D>"
    # a known limit: the first run dated its frame from before the added capture and captured it before the
    # plain run saw the state end. The added state is cut to its capture
    m, pic = merged([A, B, (60, "D", 30, None)], [A, B, C, (72, "E", 70, None)])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@40[38,41)<C> a@60[41,70)<D> b@72[70,200)<E>"
    # the first run starts its frame before the plain run saw the state end, and captures it before that too:
    # its own start stands
    m, pic = merged([A, B, (46, "E", 44, None), D], [A, B, C, (60, "X", 50, None), D], motion=4)
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@40[38,44)<C> a@46[44,50)<E> b@60[50,78)<X> a@80[78,200)<D>"


def test_the_list_starts_at_the_first_sample_whatever_its_first_frame_is():
    """The first frame of the plain run is a camera view and its second one is added before the first run's first."""
    b = [(3, "X", 0, None, "first", 0.9), (6, "Y", 5, None), (10, "B", 8, None), D]
    m, pic = merged([(10, "B", 0, None), D], b)
    assert show(m, pic) == "b@6[0,8)<Y> a@10[8,78)<B> a@80[78,200)<D>"
    # and it is the list's "first", with the change of a first frame; the first frame of the other run is not
    assert [d.kind for d in m.decisions] == ["first", "settled", "settled"]
    assert (m.decisions[0].frac, m.decisions[0].bbox, m.decisions[0].blobs) == (1.0, (0.0, 0.0, 1.0, 1.0), 0)
    assert m.source[0].kind == "settled" and m.source[1].kind == "first"


def test_the_first_frame_of_the_plain_run_can_be_added_and_is_then_the_only_first():
    """The two runs can take their first frame at different samples (they read the pairs beside a webcam
    differently): the plain run's at 2, before a change at 5 that the other run's first, at 8, already shows."""
    m, pic = merged([(8, "B", 0, None), D], [(2, "A", 0, None), (7, "B", 5, None), D])
    assert show(m, pic) == "b@2[0,5)<A> a@8[5,78)<B> a@80[78,200)<D>"
    assert [d.kind for d in m.decisions] == ["first", "settled", "settled"] and m.origin == ["plain", "", ""]
    m, pic = merged([(0, "A", 0, None)], [(0, "A", 0, None)], n=1)
    assert show(m, pic, 1) == "a@0[0,1)<A>"


def test_a_frame_added_at_the_last_sample_keeps_its_kind():
    m, pic = merged([A, B], [A, B, (199, "C", 198, None, "final")])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,198)<B> b@199[198,200)<C>"
    assert [d.kind for d in m.decisions] == ["first", "settled", "final"]


# --- revisits of the first run near an added frame ---------------------------------------------

def test_a_revisit_of_the_first_run_within_the_settle_time_gives_way_to_the_added_picture():
    m, pic = merged([A, B, (40, "A", 38, 0), D], [A, B, (41, "C", 38, None), D])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@41[38,78)<C> a@80[78,200)<D>"
    # and when the plain run goes back to A for good, the list does too
    m, pic = merged([A, B, (40, "A", 38, 0), D], [A, B, (41, "C", 38, None), (52, "A", 48, 0), D])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@41[38,48)<C> b@52[48,78)=2<A> a@80[78,200)<D>"


@pytest.mark.parametrize("sample, gives_way", [(42, True), (43, False), (38, True), (37, False)])
def test_a_revisit_gives_way_up_to_the_settle_time(sample, gives_way):
    m, _pic = merged([A, B, (sample, "A", 37 if sample < 40 else 39, 0), D], [A, B, C, D])
    assert (sample in [d.sample for d in m.dropped]) is gives_way and m.origin.count("plain") == 1


def test_a_revisit_that_gave_way_does_not_answer_for_the_return():
    m, pic = merged([A, B, (41, "A", 38, 0), D], [A, B, C, (43, "A", 41, 0), D])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@40[38,41)<C> b@43[41,78)=2<A> a@80[78,200)<D>"


def test_a_revisit_of_the_first_run_at_the_last_sample_gives_way_too():
    m, pic = merged([A, B, (199, "C", 197, 0, "final")], [A, B, (199, "C", 198, None, "final")])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,198)<B> b@199[198,200)<C>" and m.decisions[-1].kind == "final"


def test_a_revisit_of_both_runs_at_one_sample_stays_as_it_is():
    a = [A, B, (40, "A", 38, 0), D]
    m, pic = merged(a, a)
    assert m.decisions == decisions(a) and m.added == 0


def test_two_frames_at_the_end_each_on_a_revisit_of_the_first_run():
    """The last frames of a recording: the plain run takes as new what the first run calls a revisit."""
    a = [A, B, (196, "C", 194, 0), (198, "X", 197, 0)]
    m, pic = merged(a, [A, B, (196, "C", 194, None), (198, "X", 197, None, "final")])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,194)<B> b@196[194,197)<C> b@198[197,200)<X>"


# --- question 1: the first run has a picture of its own of the same moment -----------------------

@pytest.mark.parametrize("sample, added", [(38, False), (42, False), (37, True), (43, True)],
                         ids=["1 s before", "1 s after", "1.5 s before", "1.5 s after"])
def test_a_picture_of_the_first_run_within_the_settle_time_answers(sample, added):
    """Clause b. The frame of the first run shows another screen (E): the limit is on time, not on the picture.
    The plain run's frame stands from 39 to 41 only, so the clauses a and c do not reach."""
    a = [A, B, (sample, "E", sample - 1, None), D]
    m, _pic = merged(a, [A, B, (40, "C", 39, None), (60, "X", 41, None, "settled", 0.9), D])
    assert (40 in [d.sample for d in m.decisions]) is added


@pytest.mark.parametrize("sample, end, added", [(48, 49, False), (49, 50, True), (44, 44, True), (44, 45, False)],
                         ids=["4 s after", "4.5 s after", "after the next change", "just before the next change"])
def test_a_picture_of_the_first_run_after_it_answers_while_the_state_is_up(sample, end, added):
    """Clause a: at most the motion time later, and before the plain run saw the next change."""
    a = [A, B, (sample, "E", sample - 1, None), D]
    m, _pic = merged(a, [A, B, (40, "C", 39, None), (70, "X", end, None, "settled", 0.9), D])
    assert (40 in [d.sample for d in m.decisions]) is added


@pytest.mark.parametrize("sample, start, added", [(32, 30, False), (31, 30, True), (36, 37, True), (36, 36, False)],
                         ids=["4 s before", "4.5 s before", "before the change began", "as the change began"])
def test_a_picture_of_the_first_run_before_it_answers_while_the_change_was_followed(sample, start, added):
    """Clause c: at most the motion time earlier, and not before the plain run first saw the change."""
    a = [A, B, (sample, "E", sample - 1, None), D]
    m, _pic = merged(a, [A, B, (40, "C", start, None), (70, "X", 68, None, "settled", 0.9), D])
    assert (40 in [d.sample for d in m.decisions]) is added


def test_a_revisit_of_the_first_run_does_not_answer_for_a_new_picture():
    m, pic = merged([A, B, (44, "A", 43, 0), D], [A, B, C, D])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@40[38,43)<C> a@44[43,78)=2<A> a@80[78,200)<D>"


# --- question 2: a camera view ----------------------------------------------------------------

@pytest.mark.parametrize("hot_frac, added", [(0.1999, True), (0.20, False)])
def test_the_moving_area_at_the_capture_refuses_a_camera_view(hot_frac, added):
    m, _pic = merged([A, B, D], [A, B, (40, "C", 38, None, "settled", hot_frac), D])
    assert (m.added == 1) is added


@pytest.mark.parametrize("k0, k1, added", [(41, 60, False), (30, 41, False), (30, 40, True), (48, 60, False),
                                           (49, 60, True), (46, 60, True)],
                         ids=["after the capture", "over the capture", "ends at the capture", "4 s after",
                              "4.5 s after", "after the state ended"])
def test_the_moving_area_is_read_from_the_capture_on_while_the_state_is_up(k0, k1, added):
    """The mask can still be empty in the first samples of a new layout (several layout cuts in a row, or a view that
    moves too much for a cut to be found): what counts is the largest hot segment of the plain run in the motion time
    after the capture, while its frame is on the screen."""
    end = 46 if k0 == 46 else 70
    m, _pic = merged([A, B, D], [A, B, C, (72, "X", end, None, "settled", 0.9), D], hot=[{"k0": k0, "k1": k1, "frac": 0.5}])
    assert (40 in [d.sample for d in m.decisions]) is added


@pytest.mark.parametrize("area, added", [(0.4999, True), (0.50, False)])
def test_the_webcams_of_the_timeline_refuse_a_camera_view(area, added):
    m, _pic = merged([A, B, D], [A, B, C, D], webcam=lambda k: area if k == 40 else 0.0)
    assert (m.added == 1) is added


# --- question 3: nothing new -------------------------------------------------------------------

def test_a_screen_that_the_first_run_shows_before_or_after_is_not_added():
    m, pic = merged([A, B, D], [A, B, (40, "B", 38, None), D])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,78)<B> a@80[78,200)<D>" and outcomes(m)[2] == (40, "same")
    m, pic = merged([A, B, D], [A, B, (40, "D", 38, None), (82, "D", 81, 2)])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,78)<B> a@80[78,200)<D>" and outcomes(m)[2] == (40, "same")


def test_against_the_picture_after_it_a_pointer_is_a_difference():
    m, pic = merged([A, B, D], [A, B, (40, "d", 38, None), (82, "D", 81, None)], cursor=["Dd"])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@40[38,78)<d> a@80[78,200)<D>"


def test_only_the_pictures_right_before_and_after_are_compared():
    """A screen that an older frame of the first run shows is added again, with an image (a known limit)."""
    m, pic = merged([A, B, D], [A, B, (40, "A", 38, None), D])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@40[38,78)<A> a@80[78,200)<D>"


def test_a_screen_equal_to_the_next_picture_of_the_first_run_comes_back_as_a_revisit_of_it():
    """The plain run sees D once before the first run's only picture of it and once after: the first time is not on
    the list (the picture comes later), the second is a revisit."""
    a = [A, B, D, (100, "E", 98, None), (160, "F", 158, None)]
    b = [A, B, (40, "D", 38, None), (70, "B", 68, 1), (100, "E", 98, None), (120, "D", 118, 2), (160, "F", 158, None)]
    m, pic = merged(a, b)
    assert show(m, pic) == ("a@2[0,18)<A> a@20[18,78)<B> a@80[78,98)<D> a@100[98,118)<E> b@120[118,158)=80<D> "
                            "a@160[158,200)<F>")
    # a return to D between the two, before the first run's picture, is left out too
    b = [A, B, (40, "D", 38, None), (50, "B", 48, 1), (60, "D", 58, 2), D]
    m, pic = merged([A, B, D], b)
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,78)<B> a@80[78,200)<D>"


# --- what a frame of the plain run that is not added stands for, when the plain run comes back to it ---------

def test_an_answered_frame_stands_for_the_nearest_picture_of_the_first_run():
    a = [A, B, (39, "E", 38, None), (46, "F", 45, None), D]
    b = [A, B, (40, "E", 38, None), (60, "X", 50, None, "settled", 0.9), (70, "E", 68, 2), D]
    m, pic = merged(a, b)
    assert show(m, pic) == ("a@2[0,18)<A> a@20[18,38)<B> a@39[38,45)<E> a@46[45,68)<F> b@70[68,78)=39<E> "
                            "a@80[78,200)<D>")


def test_an_answered_frame_stands_for_no_picture_that_the_comparator_calls_another_screen():
    """C at 40 is answered by the first run's D at 42 (the settle time), but the two differ: when the plain run
    comes back to C, the list does not say "= D"."""
    a = [A, B, (42, "D", 38, None), (60, "E", 58, None)]
    b = [A, B, (40, "C", 38, None), (44, "D", 42, None), (60, "E", 58, None), (90, "C", 88, 2)]
    m, pic = merged(a, b)
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> a@42[38,58)<D> a@60[58,200)<E>"
    # with a pointer of difference it does
    b = [A, B, (40, "d", 38, None), (44, "D", 42, None), (60, "E", 58, None), (90, "d", 88, 2)]
    m, pic = merged(a, b, cursor=["Dd"])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> a@42[38,58)<D> a@60[58,88)<E> b@90[88,200)=42<D>"


def test_a_return_goes_to_the_last_frame_of_the_first_run_when_the_screen_is_that_one():
    """The plain run does not see an edit under its mask: it calls the screen after the added state a revisit of
    its frame from before the edit. The first run has a frame with the edited text (B2 at 30), and under the
    plain run's mask the screen equals it: the return names that frame, not the older one."""
    a = [A, B, (30, "B2", 28, None), D]
    b = [A, B, C, (50, "B2", 48, 1), D]
    m, pic = merged(a, b)
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,28)<B> a@30[28,38)<B2> b@40[38,48)<C> b@50[48,78)=30<B2> a@80[78,200)<D>"
    # where the screen is not the last frame's, the return names what the plain run's original stood for
    a = [A, B, (30, "E", 28, None), D]
    b = [A, B, (30, "E", 28, None), C, (50, "B", 48, 1), D]
    m, pic = merged(a, b)
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,28)<B> a@30[28,38)<E> b@40[38,48)<C> b@50[48,78)=20<B> a@80[78,200)<D>"


def test_an_added_picture_that_comes_back_keeps_its_mark():
    """C is B plus a mark of the size of a pointer. When C comes back, the screen is a pointer away from the frame
    of the first run before it, and exactly the added picture: the return names the added picture."""
    b = [A, B, C, (60, "B", 58, 1), (90, "C", 88, 2), (120, "E", 118, None)]
    m, pic = merged([A, B, (120, "E", 118, None)], b, cursor=["BC"])
    assert show(m, pic) == ("a@2[0,18)<A> a@20[18,38)<B> b@40[38,58)<C> b@60[58,88)=20<B> b@90[88,118)=40<C> "
                            "a@120[118,200)<E>")
    # a pointer away from the last frame of the first run, when the original stood for an older picture of that
    # run: the engine's own test for a screen that came back says that it is the last frame
    a = [A, B, (30, "b", 28, None), (120, "E", 118, None)]
    b = [A, B, (30, "b", 28, None), C, (60, "B", 58, 1), (120, "E", 118, None)]
    m, pic = merged(a, b, cursor=["Bb"])
    assert show(m, pic) == ("a@2[0,18)<A> a@20[18,28)<B> a@30[28,38)<b> b@40[38,58)<C> b@60[58,118)=30<b> "
                            "a@120[118,200)<E>")


def test_a_heartbeat_of_the_plain_run_is_a_camera_view_whatever_its_moving_area():
    """A heartbeat is a frame of a camera segment by definition (``camera_hot_frac`` can be set under
    MOVING_MAX)."""
    m, pic = merged([A, B, D], [A, B, (40, "C", 38, None, "heartbeat", 0.15), D])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,78)<B> a@80[78,200)<D>" and outcomes(m)[2] == (40, "camera")
    m, pic = merged([A, B, D], [A, B, (40, "C", 38, None, "settled", 0.15), D])
    assert m.added == 1


def test_the_merge_says_what_it_did_with_each_frame_of_the_plain_run():
    hot = [{"k0": 100, "k1": 110, "frac": 0.6}]
    a = [A, B, (79, "A", 78, 0), (140, "E", 138, None)]
    b = [A, B, C, (60, "B", 58, 1), (80, "F", 78, None), (104, "CAM", 100, None), (120, "F", 118, 4),
         (140, "E", 138, None), (160, "B", 158, 1)]
    m, pic = merged(a, b, hot=hot)
    # (the camera view at 104 goes back to what the first run shows there: its revisit of A, which gave way to F)
    assert show(m, pic) == ("a@2[0,18)<A> a@20[18,38)<B> b@40[38,58)<C> b@60[58,78)=20<B> b@80[78,100)<F> "
                            "b@104[100,118)=2<A> b@120[118,138)=80<F> a@140[138,158)<E> b@160[158,200)=20<B>")
    assert [(x["sample"], x["outcome"], x["frame"], x["by"]) for x in m.outcomes] == [
        (2, "answered", None, 1), (20, "answered", None, 2), (40, "added", 3, None), (60, "returns", 4, 2),
        (80, "added", 5, None), (104, "closes", 6, 1), (120, "returns", 7, 5), (140, "answered", None, 8),
        (160, "returns", 9, 2)]
    assert m.outcomes[5]["moving"] == 0.6 and m.outcomes[2]["before"] == m.outcomes[2]["after"] == CHANGE
    assert [d.sample for d in m.dropped] == [79] and m.dropped[0].same_as == 1     # A's revisit gave way to F
    # nothing new: the frame of the list that shows the same screen
    m, pic = merged([A, B, D], [A, B, (40, "B", 38, None), D])
    assert [(x["outcome"], x["frame"], x["by"]) for x in m.outcomes] == [
        ("answered", None, 1), ("answered", None, 2), ("same", None, 2), ("answered", None, 3)]


def test_the_two_limits_of_a_camera_view():
    assert (MOVING_MAX, WEBCAM_MAX) == (0.20, 0.50)


def test_a_revisit_towards_a_picture_that_the_plain_run_added_earlier():
    b = [A, (10, "D", 8, None), B, C, (60, "D", 58, 1), (100, "D", 98, 1)]
    m, pic = merged([A, B, (100, "D", 98, None)], b)
    assert show(m, pic) == ("a@2[0,8)<A> b@10[8,18)<D> a@20[18,38)<B> b@40[38,58)<C> b@60[58,98)=10<D> "
                            "a@100[98,200)<D>")


def test_the_same_screen_kept_twice_by_the_plain_run_is_added_twice():
    """A known limit: question 3 looks at the pictures of the first run, not at the added ones."""
    m, pic = merged([A, B, D], [A, B, C, (60, "C", 50, None), D])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@40[38,50)<C> b@60[50,78)<C> a@80[78,200)<D>"


def test_a_camera_view_next_to_a_revisit_of_the_first_run_stands_for_the_picture_of_that_revisit():
    a = [A, B, (40, "A", 38, 0), (50, "E", 48, None), D]
    b = [A, B, (40, "A", 38, None, "settled", 0.6), (50, "E", 48, None), (60, "A", 58, 2), D]
    m, pic = merged(a, b)
    assert show(m, pic) == ("a@2[0,18)<A> a@20[18,38)<B> a@40[38,48)=2<A> a@50[48,58)<E> b@60[58,78)=2<A> "
                            "a@80[78,200)<D>")


def test_a_return_to_the_picture_that_is_up_adds_nothing():
    a = [A, B, (40, "A", 38, 0), D]
    m, pic = merged(a, [A, B, (40, "A", 38, None, "settled", 0.6), (60, "A", 58, 2), D])
    assert m.decisions == decisions(a)


def test_a_second_return_to_the_picture_that_the_list_went_back_to_adds_nothing():
    """After the return from an added state the list shows A's picture again, through a revisit. A frame that the
    plain run then takes of that screen, a pointer away, is the same return: one revisit, not two in a row."""
    m, pic = merged([A, B, D], [A, B, C, (50, "B", 48, 1), (60, "E", 58, None), D], cursor=["BE"])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> b@40[38,48)<C> b@50[48,78)=20<B> a@80[78,200)<D>"
    assert outcomes(m)[3:5] == [(50, "returns"), (60, "same")] and m.outcomes[4]["by"] == 2


@pytest.mark.parametrize("a, b, kw, want", [
    ([A, (80, "D", 40, None)], [A, C, (80, "D", 60, None)], {}, "a@2[0,38)<A> b@40[38,60)<C> a@80[60,200)<D>"),
    ([A, (80, "D", 30, None)], [A, C, (80, "D", 80, None)], {}, "a@2[0,38)<A> b@40[38,80)<C> a@80[80,200)<D>"),
    ([A, B, (80, "A", 70, 0)], [A, (40, "A", 38, 0), (60, "A", 58, 0)], {},
     "a@2[0,18)<A> a@20[18,38)<B> b@40[38,70)=2<A> a@80[70,200)=2<A>"),
    ([A, B, (80, "A", 78, 0)], [A, B, C, (60, "A", 58, None)], {},
     "a@2[0,18)<A> a@20[18,38)<B> b@40[38,58)<C> a@80[58,200)=2<A>"),
    ([A, B, (62, "A", 61, 0)], [A, B, C, (60, "B", 58, None)], {},
     "a@2[0,18)<A> a@20[18,38)<B> b@40[38,61)<C> a@62[61,200)=2<A>"),
    ([A, B, (80, "B", 78, None)], [A, B, C, (60, "B", 58, None)], {},
     "a@2[0,18)<A> a@20[18,38)<B> b@40[38,58)<C> b@60[58,78)=20<B> a@80[78,200)<B>"),
    ([A, B], [A, (28, "C", 26, None)], {"settle": 10, "motion": 4}, "a@2[0,18)<A> a@20[18,200)<B>"),
], ids=["A dated its next frame from the very sample of the added capture: it starts where B saw the state end",
        "B saw the added state end at the very sample of A's capture: A's frame starts there",
        "a later frame of B that does not stand for A's next frame does not move its start",
        "a frame of B that is the screen which A shows next is no return: A's next frame begins there",
        "the picture before it again, where A has a revisit of that moment: A's word stands, no return",
        "the same as the picture before it and as the one after it: a return to the one before",
        "with a settle time longer than the motion interval, a picture of A within it still answers"])
def test_the_clauses_at_their_edges(a, b, kw, want):
    m, pic = merged(a, b, **kw)
    assert show(m, pic) == want


def test_of_two_pictures_of_the_first_run_at_the_same_distance_the_earlier_one_answers():
    m, _pic = merged([A, (39, "B", 37, None), (41, "C", 40, None)], [A, (40, "D", 38, None)])
    assert (m.outcomes[1]["outcome"], m.outcomes[1]["by"]) == ("answered", 2)


def test_the_note_of_a_frame_says_where_the_first_run_has_no_picture_to_compare_with():
    """Before A's first frame and after its last one there is nothing to compare with: None, not a verdict."""
    m, pic = merged([B, D], [A, B, D, (120, "E", 118, None)])
    assert show(m, pic) == "b@2[0,18)<A> a@20[18,78)<B> a@80[78,118)<D> b@120[118,200)<E>"
    assert [(x["outcome"], x.get("before"), x.get("after")) for x in m.outcomes] == [
        ("added", None, CHANGE), ("answered", None, None), ("answered", None, None), ("added", CHANGE, None)]


# --- masked blocks ---------------------------------------------------------------------------

def block(k0, k1, cls, n=2):
    return {"n": n, "k0": k0, "k1": k1, "box": (8, 8, 64, 32), "cls": cls}


LIST = [A, B, C, (50, "B", 48, 1), D]       # C is added and stands from 38 to 48


@pytest.mark.parametrize("k0, k1, left", [
    (30, 60, [(20, 30, 38), (50, 48, 60)]),     # the time of the added picture is taken out
    (39, 60, [(50, 48, 60)]),
    (38, 42, []),                               # all of it is under the added picture
    (40, 44, []),
    (52, 56, [(50, 52, 56)]),                   # after the return: untouched, whatever its length
    (52, 54, [(50, 52, 54)]),                   # (1 s: as the engine made it)
    (30, 39, [(20, 30, 38)]),
    (36, 60, [(50, 48, 60)]),                   # the piece before the added picture is 1 s: dropped
    (30, 50, [(20, 30, 38)]),                   # the piece after it is 1 s: dropped
])
def test_a_text_changed_record_loses_the_time_of_an_added_picture(k0, k1, left):
    m, _pic = merged([A, B, D], LIST, blocks=[block(k0, k1, LETTERS)])
    assert lines(m) == [(k, s, e, LETTERS) for k, s, e in left]


@pytest.mark.parametrize("k0, k1, left", [
    (30, 60, [(20, 30, 38), (40, 38, 48), (50, 48, 60)]),   # cut at the frame boundaries, nothing taken out
    (39, 60, [(40, 39, 48), (50, 48, 60)]),
    (38, 42, [(40, 38, 42)]),                               # in one frame: as it was
    (52, 56, [(50, 52, 56)]),
    (52, 54, [(50, 52, 54)]),                               # (also when it is 1 s long)
    (36, 41, [(40, 38, 41)]),                               # a piece of 1 s that a boundary cut off is dropped
    (30, 39, [(20, 30, 38)]),
])
def test_a_highlight_record_is_cut_at_the_new_frame_boundaries(k0, k1, left):
    m, _pic = merged([A, B, D], LIST, blocks=[block(k0, k1, HIGHLIGHT)])
    assert lines(m) == [(k, s, e, HIGHLIGHT) for k, s, e in left]


def test_the_time_taken_out_is_the_time_that_the_added_picture_stands_on_the_list():
    """The plain run followed the change from 36 on, but on the list the added frame starts after the capture
    before it (40): a ``content`` record of the picture that is up until then stays whole."""
    a = [A, B, (39, "A", 38, 0), D]
    m, pic = merged(a, [A, B, (44, "C", 36, None), D], blocks=[block(30, 38, LETTERS), block(38, 60, LETTERS, n=3)])
    assert show(m, pic) == "a@2[0,18)<A> a@20[18,38)<B> a@39[38,40)=2<A> b@44[40,78)<C> a@80[78,200)<D>"
    assert lines(m) == [(20, 30, 38, LETTERS)]
    a = [A, (62, "B", 60, None), (160, "E", 158, None)]
    m, pic = merged(a, [A, (71, "C", 40, None), (160, "E", 158, None)], blocks=[block(42, 55, LETTERS, n=1)])
    assert show(m, pic) == "a@2[0,60)<A> a@62[60,63)<B> b@71[63,158)<C> a@160[158,200)<E>"
    assert lines(m) == [(2, 42, 55, LETTERS)]


def test_records_come_out_in_the_order_of_the_engine():
    """By frame, then by start, then by box: ``Analyzer.finish`` sorts its records so."""
    blocks = [block(100, 120, HIGHLIGHT, n=3), {**block(30, 60, HIGHLIGHT), "box": (9, 8, 64, 32)}, block(30, 36, LETTERS)]
    m, _pic = merged([A, B, D], LIST, blocks=blocks)
    assert [(r["n"], r["k0"], r["box"][0]) for r in m.masked_blocks] == [(2, 30, 8), (2, 30, 9), (3, 38, 9), (4, 48, 9),
                                                                         (5, 100, 8)]


# --- what the merge of two runs compares, and which webcams it counts ---------------------------

def drawn_runs(*, ignored=True, cam_until=115.0, hot_at_40=True, in_cells=True):
    """Two runs of 200 samples as their lists. B has one frame more, at sample 40: the screen of sample 2 with
    something else in three places, an ignored region (``ignored``), a webcam that the timeline has until
    ``cam_until`` s, and (``in_cells``) some hot cells. B's hot segment always has those cells; its hot mask at
    sample 40 has them only with ``hot_at_40``. From 50 s on the timeline has a webcam over 60% of the screen."""
    page, other = editor(QUERY, 0), editor(EDITED, 0, page=1)
    x = page.copy()
    rng = np.random.default_rng(3)
    for y0, y1, x0, x1 in ((10, 80, 10, 150), (10, 80, 330, 470), (160, 200, 320, 408))[:2 + in_cells]:
        x[y0:y1, x0:x1] = rng.integers(0, 255, (y1 - y0, x1 - x0), dtype=np.uint8)
    static = np.zeros((AH, AW), bool)
    static[0:90, 0:160] = True
    eng = Analyzer({"ignore_timeline": [[0.0, cam_until, 0.5, 0.0, 0.25, 0.25], [50.0, 100.0, 0.0, 0.0, 1.0, 0.6]]},
                   (AW, AH), static_mask=static if ignored else None, record_rows=False)
    cells = np.zeros((eng.cmp.gh, eng.cmp.gw), bool)
    cells[160 // eng.cmp.cell:200 // eng.cmp.cell, 320 // eng.cmp.cell:408 // eng.cmp.cell] = True
    hot = [{"k0": 30, "k1": 60, "frac": 0.01, "bbox": [0.5, 0.44, 0.14, 0.12], "cells": pack_cells(cells)}]
    a = decisions([(2, "A", 0, None), (80, "D", 78, None)])
    b = decisions([(2, "A", 0, None), (40, "X", 38, None), (80, "D", 78, None)])
    m = merge(Run(a, [], [], 200), Run(b, hot, [], 200, {40: pack_cells(cells)} if hot_at_40 else {}),
              {2: page, 40: x, 80: other}.__getitem__, engine=eng)
    check(m, 200, a, b)
    return m


def test_the_merge_compares_the_px_that_the_plain_run_compared():
    """Not an ignored region, nor a webcam that the timeline has at that sample, nor the hot cells of the plain
    run there: a frame that differs from A's picture only in those shows nothing new."""
    for m in (drawn_runs(), drawn_runs(hot_at_40=False, in_cells=False)):      # with a hot mask of B there, and without
        assert m.added == 0
        assert (m.outcomes[1]["outcome"], m.outcomes[1]["before"], m.outcomes[1]["by"]) == ("same", SAME, 1)


@pytest.mark.parametrize("leak", [{"ignored": False}, {"cam_until": 15.0}, {"hot_at_40": False}],
                         ids=["no ignored region", "the webcam is gone at that sample",
                              "the mask of that sample has no cell there, the hot segment around it has"])
def test_what_the_plain_run_did_compare_makes_the_frame_another_screen(leak):
    m = drawn_runs(**leak)
    assert m.added == 1 and (m.outcomes[1]["outcome"], m.outcomes[1]["before"]) == ("added", CHANGE)
    assert m.origin == ["", "plain", ""]


def test_the_webcams_that_count_are_those_of_the_sample_of_the_frame():
    """The webcam over 60% of the screen is in the timeline from 50 s on: it does not make a camera view of a
    frame at 20 s."""
    assert drawn_runs().outcomes[1]["webcam"] == 0.0625
    assert drawn_runs(cam_until=15.0).outcomes[1]["webcam"] == 0.0
    assert drawn_runs(cam_until=20.0).outcomes[1]["webcam"] == 0.0       # it is gone at the sample where its time ends


@pytest.mark.parametrize("fps", [1, 2, 4, 5])
def test_the_times_of_the_merge_are_seconds_at_any_sample_rate(fps):
    """settle_s and motion_interval_s become samples: at each rate a picture of the first run 1 s after the frame of
    the plain run answers, and one 4 s after it while the state is up. One sample later neither does."""
    page, other, x = editor(QUERY, 0), editor(EDITED, 0, page=1), editor(QUERY, 0, page=2)
    n, k = 60 * fps, 20 * fps
    eng = Analyzer({"sample_fps": fps}, (AW, AH), record_rows=False)

    def added(gap, state_ends):
        a = decisions([(fps, "A", 0, None), (k + gap, "E", k + gap, None)])
        b = decisions([(fps, "A", 0, None), (k, "X", k, None), (n - 1, "E", state_ends, None)])
        pics = {fps: page, k: x, k + gap: other, n - 1: other}
        return "plain" in merge(Run(a, [], [], n), Run(b, [], [], n), pics.__getitem__, engine=eng).origin[:2]

    assert not added(fps, k + 1) and added(fps + 1, k + 1)                 # settle_s: 1 s
    assert not added(4 * fps, n - 1) and added(4 * fps + 1, n - 1)         # motion_interval_s: 4 s


@pytest.mark.parametrize("a, b, hot", [
    ([A, B, (42, "E", 40, None), (60, "X", 58, None), (180, "D", 178, None)],
     [A, B, (40, "X", 38, None), (43, "E", 41, None), (60, "X", 58, 2), (80, "C", 78, None), (90, "X", 88, 2),
      (180, "D", 178, None)], []),
    ([A, B, (60, "X", 58, None), (180, "D", 178, None)],
     [A, (10, "X", 8, None), B, (60, "X", 58, 1), (80, "C", 78, None), (90, "X", 88, 1), (180, "D", 178, None)],
     [{"k0": 8, "k1": 16, "frac": 0.6}]),
], ids=["its original was answered by another screen", "its original was a camera view"])
def test_a_return_to_a_picture_of_the_first_run_ends_the_added_state_whatever_became_of_its_original(a, b, hot):
    """B goes back at 90 to the screen X that it first kept when A had no picture of it. A kept X at 60: the
    comparator says that the screen is that picture, and the added C ends there."""
    m, pic = merged(a, b, hot=hot)
    assert show(m, pic).endswith("a@60[58,78)<X> b@80[78,88)<C> b@90[88,178)=60<X> a@180[178,200)<D>")
    assert outcomes(m)[-3:] == [(80, "added"), (90, "returns"), (180, "answered")]


def test_a_revisit_whose_original_nothing_stands_for_goes_in_only_as_a_return_to_the_picture_before():
    a = [A, B, (60, "X", 58, None), (180, "D", 178, None)]
    cam = [{"k0": 8, "k1": 16, "frac": 0.6}]
    # no added state is up: the list shows X already
    m, pic = merged(a, [A, (10, "X", 8, None), B, (60, "X", 58, 1), (90, "X", 88, 1), (180, "D", 178, None)], hot=cam)
    assert m.decisions == decisions(a) and outcomes(m)[3:5] == [(60, "revisit"), (90, "revisit")]
    # another screen than the picture before: the added state goes on (a return to a camera view ends nothing)
    b = [A, (10, "Y", 8, None), B, (60, "X", 58, None), (80, "C", 78, None), (90, "Y", 88, 1), (180, "D", 178, None)]
    m, pic = merged(a, b, hot=cam)
    assert show(m, pic).endswith("a@60[58,78)<X> b@80[78,178)<C> a@180[178,200)<D>")
    assert outcomes(m)[5] == (90, "revisit")
    # the picture before with a pointer on it: the screen is back, as for a new picture while an added state is up
    m, pic = merged(a, b, hot=cam, cursor=["XY"])
    assert show(m, pic).endswith("a@60[58,78)<X> b@80[78,88)<C> b@90[88,178)=60<X> a@180[178,200)<D>")
    assert outcomes(m)[5] == (90, "returns")


def test_an_added_frame_keeps_its_own_start_whatever_the_numbers_of_the_two_runs():
    """B's frame of 80 is the screen that A shows next, its fifth frame, and the added frame of 100 is the fifth of
    B: the same number in two runs is not the same frame, and the added frame starts where B dated it."""
    a = [A, (10, "B", 8, None), (20, "G", 18, None), (30, "H", 28, None), (150, "Q", 148, None)]
    b = [A, (10, "B", 8, None), (60, "C", 58, None), (80, "Q", 78, None), (100, "R", 98, None)]
    m, pic = merged(a, b, cursor=["QR"])
    assert show(m, pic).endswith("a@30[28,58)<H> b@60[58,98)<C> b@100[98,148)<R> a@150[148,200)<Q>")
    assert outcomes(m)[2:] == [(60, "added"), (80, "same"), (100, "added")]


def test_the_merge_reads_the_motion_interval_of_the_parameters():
    """A picture of A 3 s after B's frame, while B saw no new change: it answers within the 4 s of
    motion_interval_s, and with 2 s the frame is added."""
    a = decisions([(2, "A", 0, None), (46, "E", 44, None)])
    b = decisions([(2, "A", 0, None), (40, "X", 38, None)])
    pictures = {2: editor(QUERY, 0), 40: editor(EDITED, 0, page=1), 46: editor(QUERY, 0, page=2)}.__getitem__
    for seconds, outcome in ((4.0, "answered"), (2.0, "added")):
        eng = Analyzer({"motion_interval_s": seconds}, (AW, AH), record_rows=False)
        m = merge(Run(a, [], [], 200), Run(b, [], [], 200), pictures, engine=eng)
        check(m, 200, a, b)
        assert m.outcomes[1]["outcome"] == outcome


def test_the_moving_area_is_that_of_the_hot_segments_of_the_plain_run():
    a = decisions([(2, "A", 0, None)])
    b = decisions([(2, "A", 0, None), (40, "X", 38, None)])
    pictures = {2: editor(QUERY, 0), 40: editor(EDITED, 0, page=1)}.__getitem__
    eng = Analyzer({}, (AW, AH), record_rows=False)
    moving = [{"k0": 36, "k1": 60, "frac": 0.3}]
    m = merge(Run(a, [], [], 200), Run(b, moving, [], 200), pictures, engine=eng)
    assert (m.outcomes[1]["outcome"], m.outcomes[1]["moving"]) == ("camera", 0.3)
    m = merge(Run(a, moving, [], 200), Run(b, [], [], 200), pictures, engine=eng)      # A's mask is not B's
    assert (m.outcomes[1]["outcome"], m.outcomes[1]["moving"]) == ("added", 0.0)


# --- every merged list is a valid list ---------------------------------------------------------

def random_runs(rng):
    """Two runs over one screen that changes at random: each run captures some of the states, starts its frames
    somewhere after the capture before, and marks some returns as revisits."""
    n = int(rng.integers(40, 400))
    cuts = sorted({int(x) for x in rng.integers(1, n, int(rng.integers(2, 30)))})
    state, letters = [], "ABCDEFGH"
    for c0, c1 in zip([0] + cuts, cuts + [n]):
        state += [letters[int(rng.integers(0, len(letters)))]] * (c1 - c0)

    def run(density):
        ks = sorted({0} | {int(k) for k in rng.integers(0, n, max(1, int(n * density)))})
        out, own = [], {}
        prev = -1
        for i, k in enumerate(ks):
            pic = state[k]
            same = own.get(pic) if rng.random() < 0.7 else None
            if same is None:
                own.setdefault(pic, i)
            start = int(rng.integers(prev + 1, k + 1))
            hot = float(rng.choice([0.0, 0.05, 0.3]))
            out.append((k, pic, start, same, str(rng.choice(["settled", "motion", "heartbeat"], p=[0.48, 0.48, 0.04])), hot))
            prev = k
        return out

    hot = [{"k0": int(k), "k1": int(k) + int(rng.integers(1, 30)), "frac": float(rng.choice([0.1, 0.4]))}
           for k in sorted(rng.integers(0, n, int(rng.integers(0, 4))))]
    blocks = []
    a = run(float(rng.uniform(0.02, 0.2)))
    for i, f in enumerate(a):
        end = a[i + 1][2] if i + 1 < len(a) else n
        start = 0 if i == 0 else f[2]
        if end - start >= 2 and rng.random() < 0.3:
            k0 = int(rng.integers(start, end - 1))
            blocks.append({"n": i + 1, "k0": k0, "k1": int(rng.integers(k0 + 1, end + 1)), "box": (0, 0, 8, 8),
                           "cls": str(rng.choice([LETTERS, HIGHLIGHT]))})
    return n, a, run(float(rng.uniform(0.02, 0.2))), hot, blocks


@pytest.mark.parametrize("seed", range(40))
def test_random_runs_always_merge_into_a_valid_list(seed):
    rng = np.random.default_rng(seed)
    for _ in range(25):
        n, a, b, hot, blocks = random_runs(rng)
        area = float(rng.choice([0.0, 0.0, 0.6]))
        kw = dict(hot=hot, blocks=blocks, cursor=["AB", "CD"], webcam=lambda k: area if k % 7 == 0 else 0.0)
        m, _pic = merged(a, b, n, **kw)
        assert merged(a, b, n, **kw)[0] == m             # the same twice
        own_b = {d.sample for d in decisions(b) if d.same_as is None}
        assert all(d.sample in own_b or d.same_as is not None for d, o in zip(m.decisions, m.origin) if o)


# --- the pieces --------------------------------------------------------------------------------

def test_box_union_area_counts_an_overlap_once_and_stays_inside_the_screen():
    assert box_union_area([]) == 0.0
    assert box_union_area([[0.0, 0.0, 0.5, 0.5]]) == pytest.approx(0.25)
    assert box_union_area([[0.0, 0.0, 0.5, 0.5], [0.25, 0.25, 0.5, 0.5]]) == pytest.approx(0.4375)
    assert box_union_area([[0.0, 0.0, 0.5, 1.0], [0.5, 0.0, 0.5, 1.0]]) == pytest.approx(1.0)
    assert box_union_area([[-0.5, -0.5, 1.0, 1.0], [0.9, 0.9, 0.5, 0.5]]) == pytest.approx(0.26)
    assert box_union_area([[0.1, 0.1, 0.2, 0.2]] * 3) == pytest.approx(0.04)


@pytest.mark.parametrize("p, active", [
    ({"union": True, "block_compare": True, "hot_mode": "windowed"}, True),
    ({"union": False, "block_compare": True, "hot_mode": "windowed"}, False),
    ({"union": True, "block_compare": False, "hot_mode": "windowed"}, False),
    ({"union": True, "block_compare": True, "hot_mode": "off"}, False),
])
def test_the_union_is_on_only_where_the_two_runs_can_differ(p, active):
    assert is_active(p) is active


# --- two real runs on drawn screens ----------------------------------------------------------------
#
# The editor of test_dedup.py, 2 samples a second. Its text is selected and unselected every 3 s, so the hot mask
# takes it by recurrence: run A compares that block on its own, run B (plain) does not. What parts the two runs:
# 1. a frame that the block makes is A's new reference for the whole screen. Small changes around the block that
#    neither run has seen yet (each the size of a pointer) are in it, so the next one is a pointer against A's
#    reference and a change against B's, and a smaller pending change settles less easily;
# 2. beside a webcam of the ignore_timeline A reads the pairs without the webcam, and other places get hot: a text
#    beside it does in A only (beside_webcam), small marks that blink do in B only (earlier_first).

MARKS = ((350, 206), (350, 230), (350, 254), (350, 278))       # free places of editor(), 24 px apart
CAM = (420, 230, 630, 350)


def mark(g, j, w=10, h=12):
    x, y = MARKS[j]
    g[y:y + h, x:x + w] = 220


def screens(n, text=lambda i: QUERY, sel=lambda i: 4 * (i // 6 % 2), page=lambda i: 0):
    return [editor(text(i), sel(i), page=page(i)).copy() for i in range(n)]


def span(box, n):
    x0, y0, x1, y1 = box
    return [0.0, n / 2, x0 / AW, y0 / AH, (x1 - x0) / AW, (y1 - y0) / AH]


def moved_reference(n=230, on=100, edit=120, new=150, off=170, new_page=190, size=(10, 12), edits=()):
    """Three marks light up at ``on`` (each the size of a pointer: nothing for either run). The masked text is
    edited at ``edit``: only A makes a frame, and the marks are in it. A fourth mark from ``new`` to ``off``: four
    blobs against B's reference (a change), one against A's (a pointer)."""
    versions = [QUERY, EDITED, QUERY[:4] + ("ORDER BY PRICE, STORE",)]
    out = screens(n, lambda i: versions[(i >= edit) + sum(i >= e for e in edits)], page=lambda i: int(i >= new_page))
    for i, g in enumerate(out):
        for j in range(3):
            if i >= on:
                mark(g, j, *size)
        if new <= i < off:
            mark(g, 3, *size)
    return out, {}


def smaller_pending(n=220, new=150, off=153, flick=(152,), new_page=185):
    """As moved_reference, then a menu opens from ``new`` to ``off`` with a detail that flickers (44 px). B's
    pending change is larger by the three marks, so 2% of it covers the flicker and the menu settles; A's does
    not."""
    out = screens(n, lambda i: EDITED if i >= 120 else QUERY, page=lambda i: int(i >= new_page))
    lit = False
    for i, g in enumerate(out):
        if i >= 100:
            for j in range(3):
                mark(g, j)
        lit = lit != (i in flick)
        if new <= i < off:
            g[250:270, 200:300] = 100
            if lit:
                g[256:258, 210:232] = 220
    return out, {}


def backoff(n=260, off=136):
    """The list scrolls and stops on the sample of its second motion frame: the next motion frame of both runs
    is 16 s away. The fourth mark (129 to ``off``) settles in B only, which puts B's interval back to 4 s. Then
    something is dragged for 5 s: B keeps it, A does not."""
    out = screens(n, lambda i: EDITED if i >= 125 else QUERY, page=lambda i: 40 if i >= 200 else min(23, max(0, i - 99)))
    for i, g in enumerate(out):
        for j in range(3):
            if i >= 123:
                mark(g, j)
        if 129 <= i < off:
            mark(g, 3)
        if 138 <= i < 148:
            x = 200 + 8 * (i - 138)
            g[300:330, x:x + 60] = 160
            pixel_text(g, x + 4, 310, "TASK CARD 7", 20)
    return out, {}


def beside_webcam(n=260, shows=((120, 140, 1),), every_3s=False):
    """A webcam of the timeline whose picture is another one twice every 3 s, and a text that is selected for half
    a second then (``every_3s``: another picture once every 3 s, the text selected for 3 s, unselected for 3 s). A
    reads the screen without the webcam, and the text gets hot. B does not, and sees the picture that opens over the
    text from ``shows``."""
    out = screens(n, sel=lambda i: 4 * (i // 6 % 2 if every_3s else int(i % 6 == 3)), page=lambda i: int(i >= 200))
    for i, g in enumerate(out):
        for a, b, seed in shows:
            if a <= i < b:
                g[149:189, 200:262] = np.random.default_rng(seed).integers(0, 255, (40, 62), dtype=np.uint8)
    rng, pic = np.random.default_rng(5), None
    x0, y0, x1, y1 = CAM
    for i, g in enumerate(out):
        if pic is None or i % 6 in ((0,) if every_3s else (3, 4)):
            pic = rng.integers(0, 255, (y1 - y0, x1 - x0), dtype=np.uint8)
        g[y0:y1, x0:x1] = pic
    return out, {"ignore_timeline": [span(CAM, n)]}


def earlier_first(n=200):
    """A noisy webcam of the timeline and eight marks that blink: beside the webcam A reads the pairs without it, the
    marks never get hot there (in B they are from the start), so A's screen does not settle and its first frame comes
    only when the wait of a motion frame is over, 4 s after the start. The page changes at sample 5."""
    def page(seed):
        rng, g = np.random.default_rng(seed), np.full((AH, AW), 235, np.uint8)
        for y in range(20, 340, 16):
            for x in range(16, 230, 9):
                if rng.random() < .8:
                    g[y:y + 9, x:x + int(rng.integers(3, 8))] = 30
        return g
    pages, rng, out = (page(1), page(2)), np.random.default_rng(5), []
    for k in range(n):
        g = pages[k >= 5].copy()
        if k % 2:
            for i in range(8):
                x, y = 300 + (i % 5) * 60, 300 + (i // 5) * 30
                g[y:y + 7, x:x + 7] = 60
        g[80:200, 320:480] = rng.integers(0, 255, (120, 160))
        out.append(g)
    return out, {"ignore_timeline": [span((320, 80, 480, 200), n)]}


def fed(e, frames):
    """``e`` (an Engines or an Analyzer) with every frame pushed and the stream finished."""
    for g in frames:
        e.push(g)
    e.finish()
    return e


@lru_cache(maxsize=4)          # a scene is 50 MB of screens and two engines: not all of them until the end
def engines(scene, **kw):
    """The two runs of a scene, finished and merged."""
    frames, params = scene(**kw)
    e = Engines(params, (AW, AH))
    found = [d for g in frames for d in e.push(g)] + e.finish()
    m = e.merge()
    check(m, len(frames), e.a.decisions, e.b.decisions)
    assert sorted(found, key=lambda d: d.sample) == sorted(e.a.decisions + e.b.decisions, key=lambda d: d.sample)
    return e, m


def run_of(an) -> str:
    return " ".join(f"{d.sample}" + (f"=F{d.same_as}" if d.same_as else "") for d in an.decisions)


def listing(m: Merged) -> str:
    """a@122[120]: a frame of run A captured at sample 122 that starts at 120; b@155[153]=F2: a frame of run B that
    is frame 2 of the list again."""
    return " ".join(f"{'b' if o else 'a'}@{d.sample}[{d.start_sample}]" + (f"=F{d.same_as}" if d.same_as else "")
                    for d, o in zip(m.decisions, m.origin))


def test_a_state_that_the_frame_of_a_block_hid_from_the_first_run_is_added():
    """Cause 1, as it is: the fourth mark is a pointer away from the frame that the edit made, and a change away
    from B's reference."""
    e, m = engines(moved_reference)
    assert run_of(e.a) == "2 122 192" and run_of(e.b) == "2 152 192"
    assert listing(m) == "a@2[0] a@122[120] b@152[150] a@192[190]" and m.origin == ["", "", "plain", ""]
    note = m.outcomes[1]
    assert (note["outcome"], note["frame"], note["before"], note["after"]) == ("added", 3, CURSOR, CHANGE)
    assert note["moving"] < MOVING_MAX and note["webcam"] == 0
    # the notes of A's block: the one that ran over the added frame is cut there, and has an entry in each frame
    assert [(r["n"], r["k0"], r["k1"], r["cls"]) for r in e.a.masked_blocks] == [
        (1, 6, 120, HIGHLIGHT), (2, 126, 190, HIGHLIGHT), (3, 198, 228, HIGHLIGHT)]
    assert [(r["n"], r["k0"], r["k1"], r["cls"]) for r in m.masked_blocks] == [
        (1, 6, 120, HIGHLIGHT), (2, 126, 150, HIGHLIGHT), (3, 150, 190, HIGHLIGHT), (4, 198, 228, HIGHLIGHT)]
    assert m.decisions[2] == Decision(n=3, sample=152, start_sample=150, kind="settled", same_as=None,
                                      **{k: getattr(e.b.decisions[1], k) for k in ("frac", "bbox", "blobs", "hot_frac",
                                                                                     "committed_at")})


def test_a_return_names_the_frame_of_the_first_run_that_has_the_edited_text():
    """Cause 1, a smaller pending change: a menu that B keeps and A does not. When it closes, B says that the screen
    is its first frame again: it does not see the edit under its mask. The list names A's frame of the edit."""
    e, m = engines(smaller_pending)
    assert run_of(e.a) == "2 122 187" and run_of(e.b) == "2 152 155=F1 187"
    assert listing(m) == "a@2[0] a@122[120] b@152[150] b@155[153]=F2 a@187[185]"
    assert [(o["sample"], o["outcome"]) for o in m.outcomes] == [(2, "answered"), (152, "added"), (155, "returns"),
                                                                 (187, "answered")]


def test_a_return_by_a_pointer_ends_the_added_state():
    """The same menu, and when it closes a fourth mark is there: a new picture for B, a pointer away from A's
    frame before. With an added state up, that is the return to that frame."""
    def scene():
        frames, params = smaller_pending()
        for g in frames[153:185]:
            mark(g, 3)
        return frames, params
    e, m = engines(scene)
    assert run_of(e.b) == "2 152 155 187" and listing(m) == "a@2[0] a@122[120] b@152[150] b@155[153]=F2 a@187[185]"


def test_an_added_state_lasts_until_the_plain_run_saw_it_end_in_two_real_runs():
    """The detail of the menu flickers twice: B keeps 152 and 156, A settles at 156 on a change that it dates from
    150. The frame at 152 is added, and A's next frame starts at 154, where B saw the first state end."""
    e, m = engines(smaller_pending, off=182, flick=(152, 154), new_page=182)
    assert run_of(e.a) == "2 122 156 184" and [(d.sample, d.start_sample) for d in e.a.decisions][2] == (156, 150)
    assert run_of(e.b) == "2 152 156 184" and listing(m) == "a@2[0] a@122[120] b@152[150] a@156[154] a@184[182]"


def test_the_motion_interval_of_the_first_run_stays_long_after_a_settle_that_it_missed():
    """Cause 1, the motion backoff: B settles on the fourth mark and its motion interval is 4 s again, so it keeps
    something that is dragged, and A does not. When the dragging ends the screen is A's frame of the edit."""
    e, m = engines(backoff)
    assert run_of(e.a) == "2 106 122 127 202" and run_of(e.b) == "2 106 122 131 144 150=F4 202"
    assert listing(m) == "a@2[0] a@106[100] a@122[107] a@127[125] b@131[129] b@144[138] b@150[145]=F4 a@202[200]"
    # with the fourth mark still there, the screen that comes back is the added picture, not A's frame without it
    e, m = engines(backoff, off=200)
    assert listing(m) == "a@2[0] a@106[100] a@122[107] a@127[125] b@131[129] b@144[138] b@150[145]=F5 a@202[200]"


def test_a_state_that_the_first_run_masks_beside_a_webcam_is_added():
    """Cause 2: with a webcam of the timeline A's mask is larger, and a picture that opens over the text for 10 s
    is under it."""
    e, m = engines(beside_webcam)
    assert run_of(e.a) == "2 202" and run_of(e.b) == "2 122 144=F1 204"
    assert listing(m) == "a@2[0] b@122[120] b@144[140]=F1 a@202[200]" and m.masked_blocks == []
    e, m = engines(beside_webcam, shows=((120, 130, 1), (130, 140, 2)))             # two pictures in a row
    assert listing(m) == "a@2[0] b@122[120] b@132[129] b@144[140]=F1 a@202[200]"


def test_a_text_selected_every_3_s_beside_a_webcam_gives_a_frame_each_time():
    """A known limit, pinned: B keeps a frame at every selection (it has no block there), and the list takes them
    all. They are revisits: 44 frames, 4 images."""
    e, m = engines(beside_webcam, shows=(), every_3s=True)
    assert len(e.a.decisions) == 2 and len(e.b.decisions) == 44
    assert len(m.decisions) == 44 and sum(1 for d in m.decisions if d.same_as is None) == 4
    assert [d.sample for d, o in zip(m.decisions, m.origin) if not o] == [2, 202]


@pytest.mark.parametrize("scene, kw, a, b, want", [
    # the menu stays, and its detail flickers once: A settles 2 samples after B
    (smaller_pending, {"off": 182, "new_page": 182}, "2 122 154 184", "2 152 184",
     "a@2[0] a@122[120] a@154[150] a@184[182]"),
    # a second edit makes A's frame at 150, where the fourth mark comes
    (moved_reference, {"edits": (148,)}, "2 122 150 192", "2 152 192", "a@2[0] a@122[120] a@150[148] a@192[190]"),
], ids=["within the settle time", "at the start of the change"])
def test_a_frame_of_the_first_run_of_the_same_moment_answers(scene, kw, a, b, want):
    e, m = engines(scene, **kw)
    assert (run_of(e.a), run_of(e.b), listing(m)) == (a, b, want) and m.added == 0


def test_a_picture_that_the_first_run_shows_next_is_not_added():
    """A second edit while the fourth mark is still there: A's next picture shows it."""
    e, m = engines(moved_reference, edits=(162,), off=180)
    assert run_of(e.a) == "2 122 164 192" and run_of(e.b) == "2 152 192" and m.added == 0
    note = m.outcomes[1]
    assert (note["outcome"], note["by"], note["before"], note["after"]) == ("same", 3, CURSOR, SAME)


@pytest.mark.parametrize("box, added", [((424, 200, 632, 352), 0), ((424, 216, 616, 344), 1)],
                         ids=["a fifth of the screen moves", "less moves"])
def test_beside_a_large_webcam_that_is_not_in_the_timeline_nothing_is_added(box, added):
    def scene():
        frames, params = moved_reference()
        return with_webcam(frames, box), params
    e, m = engines(scene)
    assert run_of(e.a) == "2 122 192" and run_of(e.b) == "2 152 192" and m.added == added
    assert (m.outcomes[1]["moving"] >= MOVING_MAX) == (not added)


@pytest.mark.parametrize("left, added", [(110, 0), (90, 1)], ids=["half of the screen", "less"])
def test_where_the_webcams_of_the_timeline_cover_half_of_the_screen_nothing_is_added(left, added):
    def scene():
        frames, _params = moved_reference(size=(8, 10))
        return frames, {"ignore_timeline": [span((0, 0, left, 360), 230), span((420, 0, 640, 360), 230)]}
    e, m = engines(scene)
    assert run_of(e.a) == "2 122" and run_of(e.b) == "2 152" and m.added == added
    assert (m.outcomes[1]["webcam"] >= WEBCAM_MAX) == (not added)


def test_the_first_frame_of_the_plain_run_can_come_first_in_two_real_runs():
    e, m = engines(earlier_first)
    assert [(d.sample, d.kind) for d in e.a.decisions][:1] == [(8, "first")]
    assert [(d.sample, d.start_sample, d.kind) for d in e.b.decisions][:2] == [(2, 0, "first"), (7, 5, "settled")]
    assert listing(m).startswith("b@2[0] a@8[5]") and [d.kind for d in m.decisions][:2] == ["first", "settled"]
    assert (m.decisions[1].frac, m.decisions[1].bbox) == (1.0, (0.0, 0.0, 1.0, 1.0))      # as A's first frame has them


def later_hot(n=400, later=True):
    """As moved_reference, with no new page. From sample 240 on (``later``) a button at the place of the fourth
    mark is highlighted every 3 s: the place is in B's hot mask 41 s after B kept its frame, in the same hot
    segment."""
    out = screens(n, lambda i: EDITED if i >= 120 else QUERY)
    for i, g in enumerate(out):
        for j in range(3):
            if i >= 100:
                mark(g, j)
        if 150 <= i < 170:
            mark(g, 3)
        if later and i >= 240 and i // 6 % 2:
            g[274:294, 345:375] = 75
    return out, {}


def test_a_place_that_gets_hot_later_was_compared_when_the_frame_was_kept():
    """The cells of a hot segment are those of its whole time. What counts for a frame is the mask of its own
    sample: the fourth mark was compared at sample 152, although its place blinks from sample 240 on."""
    for later in (False, True):
        e, m = engines(later_hot, later=later)
        assert run_of(e.a) == "2 122" and run_of(e.b) == "2 152" and listing(m) == "a@2[0] a@122[120] b@152[150]"
        assert (m.outcomes[1]["outcome"], m.outcomes[1]["before"]) == ("added", CURSOR)
        x, y = MARKS[3][0] // e.a.cmp.cell, MARKS[3][1] // e.a.cmp.cell
        seg = next(s for s in e.b.hot_segments if s["k0"] <= 152 < s["k1"])
        assert bool(unpack_cells(seg["cells"], (e.a.cmp.gh, e.a.cmp.gw))[y, x]) is later       # in the segment's cells
        assert not unpack_cells(e.b.hot_at[152], (e.a.cmp.gh, e.a.cmp.gw))[y, x]              # not in the mask at 152


# --- the two runs side by side ---------------------------------------------------------------------

@pytest.mark.parametrize("params", [{"union": False}, {"block_compare": False}, {"hot_mode": "off"}])
def test_without_the_union_there_is_one_run_and_its_list(params):
    frames, _ = moved_reference()
    e, alone = fed(Engines(params, (AW, AH)), frames), run(frames, params)
    assert e.b is None and e.merge() == plain(alone) and e.a.rows == alone.rows
    assert e.merge().origin == [""] * len(alone.decisions) and e.merge().outcomes == []


def test_two_runs_as_their_lists_merge_as_the_engines_do():
    """What calibrate.py does: each run once, kept as a list, and an engine that saw no sample for the masks and
    the comparator. The list has the hot mask of each captured sample: without it the merge of smaller_pending is
    another one."""
    for scene in (moved_reference, smaller_pending, backoff, beside_webcam, earlier_first, later_hot):
        frames, params = scene()
        e, m = engines(scene)
        unfed = Analyzer(params, (AW, AH), record_rows=False)
        assert merge(Run.of(e.a), Run.of(e.b), frames.__getitem__, engine=unfed) == m, scene.__name__
    frames, params = smaller_pending()
    e, m = engines(smaller_pending)
    b = Run.of(e.b)
    assert sorted(b.hot_at) == [2, 152, 155, 187] and Run.of(e.a).hot_at == e.a.hot_at
    bare = merge(Run.of(e.a), Run(b.decisions, b.hot_segments, b.masked_blocks, b.n), frames.__getitem__, engine=e.a)
    assert bare.decisions != m.decisions


def test_without_revisits_the_engines_add_the_return_with_its_own_picture():
    """--no-revisit reaches the merge: neither run makes a revisit, and the return from the added state, which is
    a revisit on the default list, has the picture that the plain run took of it."""
    assert listing(engines(smaller_pending)[1]) == "a@2[0] a@122[120] b@152[150] b@155[153]=F2 a@187[185]"
    frames, params = smaller_pending()
    e = fed(Engines({**params, "revisit": False}, (AW, AH)), frames)
    m = e.merge()
    check(m, len(frames), e.a.decisions, e.b.decisions, False)
    assert listing(m) == "a@2[0] a@122[120] b@152[150] b@155[153] a@187[185]"
    assert (m.outcomes[2]["outcome"], m.outcomes[2]["by"]) == ("returns", 2)


def test_the_merge_reads_the_samples_that_were_held_or_the_stream_of_the_caller():
    frames, _ = moved_reference()
    _e, want = engines(moved_reference)
    e = fed(Engines({}, (AW, AH), picture=frames.__getitem__), frames)
    assert e._held is None                      # the caller has the stream: nothing is held
    assert e.merge() == want and e.a.rows and e.b.rows == []         # the rows of samples.csv are those of run A
    assert e.merge() is e.merge()                                             # merged once


def test_the_held_samples_are_the_ones_that_the_merge_may_read_and_go_with_it():
    """Of run A its pictures, of run B every frame; deflated, in memory, until the merge."""
    frames, _ = smaller_pending()
    e = fed(Engines({}, (AW, AH)), frames)
    assert run_of(e.a) == "2 122 187" and run_of(e.b) == "2 152 155=F1 187"
    assert sorted(e._held) == [2, 122, 152, 155, 187] and all(isinstance(v, bytes) for v in e._held.values())
    assert all((e._held_picture(k) == frames[k]).all() for k in e._held)
    assert all(len(v) < AW * AH // 20 for v in e._held.values())              # a drawn screen deflates well
    asked = []
    e._held_picture = lambda k, read=e._held_picture: asked.append(k) or read(k)
    assert e.merge() == engines(smaller_pending)[1]
    assert set(asked) == {122, 152, 155, 187}      # 2: both runs took it, and nothing else is compared with it
    assert e._held is None and e.merge() is e.merge()
    # an edit of the masked text is undone: a revisit of A alone, which is not held (the list shows its original)
    e = fed(Engines({}, (AW, AH)), screens(170, lambda i: EDITED if 60 <= i < 70 else QUERY,
                                           lambda i: 4 * (i // 6 % 2) if i < 70 else 0))
    assert run_of(e.a) == "2 62 111=F1" and run_of(e.b) == "2" and sorted(e._held) == [2, 62]


def test_the_spool_can_drop_what_neither_run_can_still_capture():
    frames, _ = moved_reference()
    e, low = Engines({}, (AW, AH)), 0
    for i, g in enumerate(frames):
        assert all(d.sample >= low for d in e.push(g))        # the spool may have dropped what is older
        low = e.min_capture_sample()
        assert low == min(e.a.next_k, e.b.next_k) <= i + 1
    assert all(d.sample >= low for d in e.finish())
