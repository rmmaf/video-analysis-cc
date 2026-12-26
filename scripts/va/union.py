"""Two runs of the engine over the same samples, merged into one list of frames (design-deterministic.md
section 3.7). Pure functions on sample indices: no I/O, no clock.

Run A is the engine as configured, with ``block_compare``: it keeps an edit that is made under a mask. A frame that
a masked block makes also becomes the reference of the whole screen, and beside a webcam of the ``ignore_timeline``
its mask is larger, so run A lets go some short states of the screen that the engine without the block comparison
keeps. Run B ("plain") is that engine: the same parameters with ``block_compare`` off, fed with the same samples.
The merge keeps every picture of A and adds the frames of B that show a state which A's pictures of that time do
not show.

A frame m of B that has a picture of its own is added unless one of these holds, asked in this order:

1. ANSWERED. A took a picture of its own of the same moment:
   a. after m and before B saw the next change, at most ``motion_interval_s`` later;
   b. at most ``settle_s`` from m, before or after;
   c. while B was still following the change that ends in m, at most ``motion_interval_s`` earlier.
   These are limits on how often one stretch of the screen is photographed, not proofs that two pictures are equal.
2. A CAMERA VIEW. m is a ``heartbeat``; or the moving area reaches MOVING_MAX of the screen: the largest of B's
   hot mask at m and of the hot segments of B that reach into the ``motion_interval_s`` after m while m is on the
   screen, each segment with all the cells that it had in its whole time; or the webcams of the
   ``ignore_timeline`` cover WEBCAM_MAX of it.
3. NOTHING NEW. The engine's own comparator says "same" for m against the picture that A shows before it or the
   one that A shows after it, over the px that B compared at m (no ignored region, no webcam of the timeline, no
   cell of B's hot mask at m). While a frame of B is up on the merged list and no frame of A is of the moment of
   m, "cursor" is enough against the picture before: that is the engine's own test for a screen that came back, and
   m goes in as a revisit of that picture, with no image (unless the list shows that picture there already).

A revisit of A does not answer for a picture that B took as new: within ``settle_s`` of m, m takes its place (no
image is lost). A revisit of B that is not a camera view goes in, with no image, only where no frame of A is of
that moment and the list shows another picture there. It names the picture that stood for its original, or the one
that A shows before it when the comparator says that the screen is that one ("same"; "cursor" too, unless an added
picture stood for its original: that one keeps its mark): B does not see an edit under its mask, and A's frame has
the newer text. A revisit whose original no picture of the list stands for (it was a camera view, or A had another
screen then) goes in only in that second way. (A camera view, new to B or a revisit of B, can end an added state:
below.)

With ``--no-revisit`` no frame of the list is a revisit. The runs make none, and what the merge would put on the
list as a return, or as the camera view that ends an added state, goes in at the same place with its own picture.

An added state ends where the next frame of the list starts: the next added frame, a return to a picture of the
list (a revisit), a camera view that B kept (the list goes back to the picture that A shows there, unless A's next
frame has begun), or the next frame of A. A frame of A that comes right after a frame of B on the list (an added
one, a return, or such a camera view) starts:
- where B first saw its screen, when the frame of B right after that one was captured before A's own start, A's
  frame stands for it (it is of the same moment, or question 3 found the two the same) and the comparator finds no
  change between the two;
- else where that frame of B ends in its run, when A dated its change from the capture of that frame or before and
  captured its own frame no earlier than that end;
- else where A dated it, and not before the sample after the capture of that frame of B.

Masked blocks are A's. A ``content`` record loses the time in which an added picture stands on the list. Records
are cut at the frame boundaries of the list, and a piece that such a cut leaves and that is not longer than the
settle time is dropped, as a run that short is in the engine.

Times are samples: a frame is captured at ``sample``, starts at ``start_sample`` (0 for the first frame of a run)
and ends where the next frame of its run starts. The settle time is the engine's ``settle_pairs``, the motion time
``motion_interval_s`` in samples. Everything is deterministic: fixed orders, whole samples, no randomness.
"""
from __future__ import annotations

import bisect
import zlib
from dataclasses import dataclass, field, replace
from typing import Any, Callable

import numpy as np

from .dedup import (CHANGE, CURSOR, LETTERS, SAME, Analyzer, Decision, effective_frame_params, timeline_spans,
                    unpack_cells)

__all__ = ["MOVING_MAX", "WEBCAM_MAX", "Engines", "Merged", "Run", "box_union_area", "is_active", "merge",
           "merge_lists", "plain"]

# The two numbers of question 2. They are not parameters: nothing in a recording tells a user how to set them, and
# they were fixed on real recordings (tests/data/calibration.md, "The union of two runs").
MOVING_MAX = 0.20      # share of the screen in B's hot mask
WEBCAM_MAX = 0.50      # share of the screen under the webcams of the ignore_timeline


@dataclass
class Merged:
    """The frames of a run, or of two runs merged.

    ``decisions`` are numbered from 1 in the order of their capture: ``n``, ``same_as`` and ``start_sample`` are
    those of this list, the first frame is its only ``first`` (with the change of a first frame, the whole screen,
    when its own run had a frame before it), and every other field is the one of the run that kept the frame.
    ``outcomes`` has one record for each frame of B, in B's order: ``n`` and ``sample`` in B,
    ``outcome`` (``answered`` | ``camera`` | ``same`` | ``revisit``: not on the list; ``added``: on it with its
    picture; ``returns`` | ``closes``: on it as a revisit, or with its own picture under ``--no-revisit``),
    ``frame`` (its number on the list, or None), ``by`` (the frame of the list that answers for it, that it equals,
    or whose screen is up again), and what was measured:
    ``moving`` and ``webcam`` (question 2), ``before`` and ``after`` (the verdicts of question 3; None where A
    has no picture before or after it)."""
    decisions: list[Decision]
    origin: list[str]                    # per frame: "" (run A) or "plain" (run B)
    source: list[Decision]               # per frame: the decision as its own run made it (with its number there)
    masked_blocks: list[dict]            # {n, k0, k1, box, cls}, n in the numbers of this list
    outcomes: list[dict] = field(default_factory=list)
    dropped: list[Decision] = field(default_factory=list)    # the revisits of A that gave way to an added picture

    @property
    def added(self) -> int:
        return sum(1 for o in self.origin if o)


@dataclass
class Run:
    """The lists of a finished run, without its window of samples and the screens that it has seen: what a merge
    reads of it."""
    decisions: list[Decision]
    hot_segments: list[dict]
    masked_blocks: list[dict]
    n: int                               # samples
    hot_at: dict[int, str] = field(default_factory=dict)     # captured sample -> the hot mask there (pack_cells)

    @classmethod
    def of(cls, an: Analyzer) -> Run:
        return cls(list(an.decisions), list(an.hot_segments), list(an.masked_blocks), an.n, dict(an.hot_at))


def is_active(p: dict) -> bool:
    """Can the union add a frame with these parameters? Without the block comparison both runs are the same run."""
    return bool(p.get("union")) and bool(p.get("block_compare")) and p.get("hot_mode") == "windowed"


def plain(an: Analyzer | Run) -> Merged:
    """One finished run in the shape of a merge."""
    return Merged(list(an.decisions), [""] * len(an.decisions), list(an.decisions), list(an.masked_blocks))


def box_union_area(boxes: list) -> float:
    """The share of the screen that [x, y, w, h] boxes (fractions) cover together, exactly."""
    bs = [(max(0.0, x), max(0.0, y), min(1.0, x + w), min(1.0, y + h)) for x, y, w, h in boxes]
    xs = sorted({v for b in bs for v in (b[0], b[2])})
    area = 0.0
    for x0, x1 in zip(xs, xs[1:]):
        end = 0.0
        for y0, y1 in sorted((q[1], q[3]) for q in bs if q[0] <= x0 and q[2] >= x1):
            if y1 > end:
                area += (x1 - x0) * (y1 - max(y0, end))
                end = y1
    return area


@dataclass
class _Frame:
    """A frame of one run."""
    src: str                  # "a" | "b"
    d: Decision
    start: int                # where its interval begins in its own run
    end: int                  # where the next frame of its run begins (the number of samples for the last)
    img: int                  # the sample of the picture that it shows (a revisit: that of its original)

    @property
    def key(self) -> tuple[str, int]:
        return self.src, self.d.n

    @property
    def sample(self) -> int:
        return self.d.sample

    @property
    def own(self) -> bool:
        return self.d.same_as is None

    @property
    def shown(self) -> tuple[str, int]:      # the frame of its run whose picture it shows
        return self.src, self.d.same_as or self.d.n


@dataclass
class _Entry:
    """A frame on the merged list."""
    f: _Frame
    start: int | None = None                  # where its interval is asked to begin (default: where its run saw it)
    same_as: tuple[str, int] | None = None    # this screen is that entry's again: no image of its own


def _frames(src: str, decisions: list[Decision], n_samples: int) -> list[_Frame]:
    sample_of = {d.n: d.sample for d in decisions}
    out = []
    for i, d in enumerate(decisions):
        end = decisions[i + 1].start_sample if i + 1 < len(decisions) else n_samples
        out.append(_Frame(src, d, d.start_sample, end, d.sample if d.same_as is None else sample_of[d.same_as]))
    return out


def merge_lists(a: list[Decision], b: list[Decision], n_samples: int, *, settle: int, motion: int,
                hot: list[dict], blocks: list[dict], verdict: Callable[[int, int], str],
                webcam_area: Callable[[int], float], moving_max: float = MOVING_MAX,
                webcam_max: float = WEBCAM_MAX, revisit: bool = True) -> Merged:
    """The merge, on lists. ``a`` and ``b``: the decisions of the two runs; ``hot``: B's hot segments
    (``k0``, ``k1``, ``frac``); ``blocks``: A's masked blocks; ``verdict(k, ref)``: same | cursor | change of the
    screen at sample k against the picture taken at sample ``ref``, over the px that B compared at k (asked for the
    samples of B's frames against those of A's pictures); ``webcam_area(k)``: the share of the screen under the
    webcams of the timeline at sample k; ``revisit`` false (``--no-revisit``): what would go on the list as a
    revisit goes in with its own picture."""
    fa, fb = _frames("a", a, n_samples), _frames("b", b, n_samples)
    if not fa:
        return Merged([], [], [], [])
    frame = {f.key: f for f in fa + fb}
    ka = [f.sample for f in fa]
    reach = max(settle, motion)
    entries = {f.sample: _Entry(f) for f in fa}
    order = list(ka)                              # the samples of the entries, sorted
    shows: dict[int, tuple[str, int]] = {}        # number of a frame of B -> the entry that shows its screen
    added: dict[int, _Frame] = {}                 # sample -> the frame of B that is on the list there
    stands_for: dict[int, set[int]] = {}          # number of a frame of B -> the frames of A of that moment or screen
    gone: dict[int, Decision] = {}                # the revisits of A that gave way to an added picture, by number
    outcomes: list[dict] = []

    def put(k: int, e: _Entry) -> None:
        if k not in entries:
            bisect.insort(order, k)
        entries[k] = e

    def on_screen(k: int) -> _Entry:              # the entry before sample k (the first one when there is none)
        i = bisect.bisect_left(order, k)
        return entries[order[i - 1] if i else order[0]]

    def before(k: int) -> _Frame | None:          # the last frame of A captured at sample k or earlier
        i = bisect.bisect_right(ka, k) - 1
        return fa[i] if i >= 0 else None

    def after(k: int) -> _Frame | None:           # the first frame of A captured after sample k
        i = bisect.bisect_right(ka, k)
        return fa[i] if i < len(fa) else None

    def answering(m: _Frame) -> list[_Frame]:     # the frames of A of the same moment as m (question 1)
        out = []
        for p in fa[bisect.bisect_left(ka, m.sample - reach):bisect.bisect_right(ka, m.sample + reach)]:
            d = p.sample - m.sample
            if p.d.n not in gone and (abs(d) <= settle or (0 <= d <= motion and p.sample < m.end)
                                      or (-motion <= d < 0 and p.sample >= m.start)):
                out.append(p)
        return out

    def nearest(frames: list[_Frame], k: int) -> _Frame:
        return min(frames, key=lambda p: (abs(p.sample - k), p.sample))

    def moving(m: _Frame) -> float:               # B's hot mask at m, and its hot segments from the capture on
        return max([m.d.hot_frac] + [s["frac"] for s in hot
                                     if s["k1"] > m.sample and s["k0"] < m.end and s["k0"] <= m.sample + motion])

    def shared(m: _Frame, note: dict) -> bool:    # a shared screen, not a camera view (question 2)
        note["moving"], note["webcam"] = round(moving(m), 4), round(webcam_area(m.sample), 4)
        return m.d.kind != "heartbeat" and note["moving"] < moving_max and note["webcam"] < webcam_max

    def against(m: _Frame, p: _Frame | None) -> str | None:       # None: A has no picture there
        return None if p is None else verdict(m.sample, p.img)

    def add_revisit(m: _Frame, key: tuple[str, int]) -> bool:
        """m goes on the list as the picture of entry ``key`` again, unless a frame is there already, the list
        shows that picture there, or that picture comes later on the list."""
        on = on_screen(m.sample)
        if m.sample in entries or (on.same_as or on.f.key) == key:
            return False
        if (on.same_as is None and on.f.img == frame[key].img) or frame[key].sample >= m.sample:
            return False
        put(m.sample, _Entry(m, m.start, key))
        added[m.sample] = m
        return True

    def close_added(m: _Frame, note: dict) -> None:
        """A camera view that B kept ends the added state that is up: the list goes back to the picture that A
        shows there. When A's next frame has begun, that frame ends the state."""
        p, q = before(m.sample), after(m.sample)
        if p is None or on_screen(m.sample).f.src != "b" or (q is not None and q.start <= m.sample):
            return
        if add_revisit(m, p.shown):
            note["outcome"] = "closes"

    for m in fb:
        k = m.sample
        near = answering(m)
        stands_for[m.d.n] = {p.d.n for p in near}
        own = [p for p in near if p.own]
        note: dict[str, Any] = {"n": m.d.n, "sample": k, "outcome": "answered", "frame": None, "by": None}
        outcomes.append(note)
        if not m.own:                                 # a screen that B has seen before
            note["outcome"] = "revisit"
            if not shared(m, note):
                note["outcome"] = "camera"
                close_added(m, note)
            elif not near:
                key, p = shows.get(m.d.same_as), before(k)     # None: no picture of the list stood for its original
                v = against(m, p)
                if v == SAME or (v == CURSOR and (key is None or key[0] == "a")):     # an added picture that came
                    key = p.shown                                                     # back keeps its mark
                if key is not None and add_revisit(m, key):
                    note["outcome"] = "returns"
            continue
        if own:
            p = nearest(own, k)
            note["by"] = p.d.n
            if p.sample == k or against(m, p) != CHANGE:      # else the two are of one moment, not of one screen
                shows[m.d.n] = p.key
            continue
        if not shared(m, note):
            note["outcome"] = "camera"
            if near:                                  # there A's word stands: an older screen
                shows[m.d.n] = nearest(near, k).shown
            close_added(m, note)
            continue
        p, q = before(k), after(k)
        back = on_screen(k).f.src == "b" and not near          # an added state is up: may m be the return from it?
        note["before"], note["after"] = against(m, p), against(m, q)
        eq_before = note["before"] in ((SAME, CURSOR) if back else (SAME,))
        eq_after = note["after"] == SAME
        if eq_before or eq_after:
            p = p if eq_before else q
            if eq_after:
                stands_for[m.d.n].add(q.d.n)
            shows[m.d.n] = p.shown
            note["outcome"], note["by"] = "same", p.d.n
            if eq_before and back and add_revisit(m, p.shown):
                note["outcome"] = "returns"
            continue
        for p in near:                                # revisits of A: no image is lost
            if abs(p.sample - k) <= settle and p.sample in entries and entries[p.sample].f.src == "a":
                gone[p.d.n] = entries.pop(p.sample).f.d
                order.remove(p.sample)
        put(k, _Entry(m, m.start))
        shows[m.d.n] = m.key
        added[k] = m
        note["outcome"] = "added"

    # where the frame of A after an added one starts
    pos = {m.d.n: i for i, m in enumerate(fb)}
    for x, y in zip(order, order[1:]):
        e = entries[y]
        if x not in added or e.f.src != "a":
            continue
        m = added[x]
        nxt = fb[pos[m.d.n] + 1] if pos[m.d.n] + 1 < len(fb) else None
        if nxt is not None and e.f.d.n in stands_for[nxt.d.n] and nxt.sample < e.f.start \
                and against(nxt, e.f) != CHANGE:
            e.start = nxt.start                       # B captured that screen before A's own start
        elif e.f.start <= x and m.end <= e.f.sample:
            e.start = m.end                           # A dated its change from before the added capture: the added
                                                      # state lasts as long as B saw it

    # the list: numbers, intervals, who owns each picture
    es = [entries[k] for k in order]
    decisions, origin, source, starts = [], [], [], []
    owner_of: dict[tuple[str, int], int] = {}     # entry -> index of the entry that owns its picture
    by_img: dict[int, int] = {}                   # sample of a picture -> index of the entry that owns it
    prev = -1
    for i, e in enumerate(es):
        f = e.f
        start = 0 if i == 0 else max(f.start if e.start is None else e.start, prev + 1)
        owner = owner_of[e.same_as] if e.same_as is not None and revisit else by_img.setdefault(f.img, i)
        owner_of[f.key] = owner
        d = replace(f.d, n=i + 1, same_as=None if owner == i else owner + 1, start_sample=start)
        if i == 0 and d.kind != "first":              # the first frame of the list is its "first", as in a run
            d = replace(d, kind="first", frac=1.0, bbox=(0.0, 0.0, 1.0, 1.0), blobs=0)
        elif i > 0 and d.kind == "first":             # A's first frame, after a frame of B: an ordinary frame
            d = replace(d, kind="settled")
        decisions.append(d)
        origin.append("plain" if f.src == "b" else "")
        source.append(f.d)
        starts.append(start)
        prev = f.sample
    ends = starts[1:] + [n_samples]
    number = {e.f.key: i + 1 for i, e in enumerate(es)}
    for note in outcomes:                             # in the numbers of the list
        note["frame"] = number.get(("b", note["n"]))
        if note["frame"] is not None:
            e = es[note["frame"] - 1]
            note["by"] = None if e.same_as is None else owner_of[e.same_as] + 1
        elif note["by"] is not None:
            p = frame["a", note["by"]]
            note["by"] = number.get(p.key) or number[p.shown]

    # A's masked blocks on this list
    new = [(starts[i], ends[i]) for i, e in enumerate(es) if e.f.src == "b" and decisions[i].same_as is None]
    out = []
    for r in blocks:
        spans, touched = [(r["k0"], r["k1"])], False
        if r["cls"] == LETTERS:
            for s0, e0 in new:
                cut = [q for s, e in spans for q in ((s, min(e, s0)), (max(s, e0), e)) if q[1] > q[0]]
                touched, spans = touched or cut != spans, cut
        for s, e in spans:
            pieces = []
            for i in range(max(0, bisect.bisect_right(starts, s) - 1), len(starts)):
                if starts[i] >= e:
                    break
                ps, pe = max(s, starts[i]), min(e, ends[i])
                if pe > ps:
                    pieces.append((i + 1, ps, pe))
            for n, ps, pe in pieces:
                if (touched or len(pieces) > 1) and pe - ps <= settle:
                    continue
                out.append({**r, "n": n, "k0": ps, "k1": pe})
    out.sort(key=lambda r: (r["n"], r["k0"], r["box"]))
    return Merged(decisions, origin, source, out, outcomes, [gone[n] for n in sorted(gone)])


def merge(a: Analyzer | Run, b: Analyzer | Run, picture: Callable[[int], np.ndarray], *,
          engine: Analyzer | None = None, moving_max: float = MOVING_MAX, webcam_max: float = WEBCAM_MAX) -> Merged:
    """Merge two finished runs over the same samples: ``a`` as configured, ``b`` with ``block_compare`` off.
    ``picture(k)`` is the gray analysis sample k, for every sample at which B kept a frame or A took a picture.
    The runs can be given as their lists (``Run``): then ``engine`` is an Analyzer with the parameters of run A,
    of which the masks and the comparator are read, whatever it has seen. Nothing of the two runs is changed: the
    same runs can be merged again."""
    eng = a if engine is None else engine
    p, cmp = eng.p, eng.cmp
    spans = timeline_spans(p, eng.S)
    cell = cmp.cell

    def compared(k: int) -> np.ndarray | None:
        """The px that B compared at sample k, where it kept a frame: not the ignored ones, nor those of its hot
        mask at that sample. (Not the cells of the hot segment around it, which are those of its whole time: a
        place that gets hot later was compared.)"""
        ignored = eng.ignored_at(k)
        hot = b.hot_at.get(k)
        if hot is None:
            return None if ignored is None else ~ignored
        cells = unpack_cells(hot, (cmp.gh, cmp.gw))
        px = np.repeat(np.repeat(cells, cell, axis=0), cell, axis=1)
        return ~px if ignored is None else ~(px | ignored)

    def verdict(k: int, ref: int) -> str:
        return cmp.classify(picture(k), picture(ref), compared(k)).cls

    def webcam_area(k: int) -> float:
        return box_union_area([region for k0, k1, region in spans if k0 <= k < k1])

    return merge_lists(a.decisions, b.decisions, a.n, settle=eng.settle_pairs,
                       motion=max(1, int(round(float(p["motion_interval_s"]) * eng.S))), hot=b.hot_segments,
                       blocks=a.masked_blocks, verdict=verdict, webcam_area=webcam_area, moving_max=moving_max,
                       webcam_max=webcam_max, revisit=bool(p["revisit"]))


class Engines:
    """The run as configured (``a``) and, where the union can add a frame, the plain run beside it (``b``, else
    None). Both take every sample, in the same order: ``push`` each one, ``finish``, then ``merge`` gives the
    list (the two runs merged, or the one of ``a``).

    ``picture(k)`` gives the gray sample k when the caller has the whole stream (explain.py). Without it the
    samples that the merge may compare (the frames of B and the pictures of A) are held here until the merge, in
    memory and deflated: about 60 KB for a screen of 640x360, 32 MB for the one of 29 recordings that held the
    most. Nothing is written to disk, so the merge cannot fail where the stage itself still can go on."""

    def __init__(self, params: dict, analysis_size: tuple[int, int] | list[int], *,
                 static_mask: np.ndarray | None = None, record_rows: bool = True,
                 picture: Callable[[int], np.ndarray] | None = None):
        p = effective_frame_params(params)
        self.a = Analyzer(p, analysis_size, static_mask=static_mask, record_rows=record_rows)
        self.b = Analyzer({**p, "block_compare": False}, analysis_size, static_mask=static_mask,
                          record_rows=False) if is_active(p) else None
        self._picture = picture
        self._held: dict[int, bytes] | None = {} if self.b is not None and picture is None else None
        self.merged: Merged | None = None

    def _found(self, a: list[Decision], b: list[Decision]) -> list[Decision]:
        if self._held is not None:               # right away: the ring of a run holds a sample only for a while
            for an, found in ((self.a, [d for d in a if d.same_as is None]), (self.b, b)):
                for d in found:                  # (a revisit of A shows the picture of its original)
                    if d.sample not in self._held:
                        self._held[d.sample] = zlib.compress(an.gray(d.sample).tobytes(), 1)
        return a + b

    def _held_picture(self, k: int) -> np.ndarray:
        return np.frombuffer(zlib.decompress(self._held[k]), np.uint8).reshape(self.a.ah, self.a.aw)

    def push(self, gray: np.ndarray) -> list[Decision]:
        """Give the next sample to the runs. Returns what they decided, each decision in the numbers of its own
        run: the samples of which the list may show the picture."""
        return self._found(self.a.push(gray), self.b.push(gray) if self.b is not None else [])

    def min_capture_sample(self) -> int:
        """The smallest sample that a later decision of either run may capture."""
        return self.a.min_capture_sample() if self.b is None else min(self.a.min_capture_sample(),
                                                                      self.b.min_capture_sample())

    def finish(self) -> list[Decision]:
        """No more samples. Returns what the runs still decided."""
        return self._found(self.a.finish(), self.b.finish() if self.b is not None else [])

    def merge(self) -> Merged:
        """The list of the finished runs. The samples held for it are let go."""
        if self.merged is None:
            self.merged = (plain(self.a) if self.b is None
                           else merge(self.a, self.b, self._picture or self._held_picture))
            self._held = None
        return self.merged
