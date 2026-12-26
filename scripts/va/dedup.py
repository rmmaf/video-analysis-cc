"""Frame dedup: pure numpy, no I/O (design-deterministic.md section 3.2-3.6).

``Analyzer(params, analysis_size).push(gray) -> list[Decision]`` receives the gray analysis
frames of the sampling grid in order (sample k = range start + k / sample_fps) and decides,
with a lookahead of ``hot_window_s`` (+ ``cut_calm_pairs``; the windowed hot mask needs it),
which samples become frames. ``finish()`` decides the remaining samples and commits a pending
change.

Pieces
- ``Comparator.classify(cur, ref, active)``: same | cursor | change, using two thresholds,
  connected components on a 4-px cell grid, a noise rule and a cursor-shape rule.
- ``Comparator.pair_cells``: per-pair activity on 8x8-px cells (noise and cursor-like
  components dropped); e_r = active cells / all cells (used for layout cuts).
- ``HotTracker``: windowed hot mask (+-hot_window_s, split at layout cuts; criteria duty_local,
  duty_all, recurrence of small activity and ticker, with hysteresis; dilation, fill of compact
  components). ``busy`` = the cells with a high duty (a webcam, a video), ``ticker`` = the cells that the
  ticker criterion keeps hot (a clock, a pointer that trembles).
- ``BlockComparator.classify(cur, ref, block)``: same | highlight | letters | other, for a masked
  block (a component of the hot mask without a busy cell), over the px that it compares.
- ``Analyzer``: the state machine of section 3.4, and what it follows in the masked blocks.
- ``density_report`` / ``suggest_ignore``: section 3.5.

Refinements over the spec text, all found on the synthetic scenarios or the real fixtures
(tests/data/calibration.md has the measurements):
- "small" (the recurrence criterion) is decided per pair as in the spec, on the active cells
  minus busy cells (active in >= busy_min of the previous busy_pairs pairs, e.g. a webcam:
  otherwise a gallery webcam makes every pair big), and thin components (filling <=
  thin_max of their bounding box: a speaker ring around a big gallery tile, the pulsing border
  of the Teams stage, 4-11 % of the cells) do not count toward the 3 % extent; all of it must
  still change <= small_max of the px. Per-component variants masked results tables, whose
  update splits into many small column components.
- a layout cut is a big pair followed by a calm pair within ``cut_calm_pairs`` (2 s), not only
  by the very next pair: screens that render progressively hid the cut and leaked the mask.
- noise also covers components whose strong px are below ``min_strong_ratio`` of their px
  (soft, low-contrast changes such as hover shading or camera grain).
- up to ``cursor_scatter_blobs`` cursor-sized blobs with at most ``cursor_scatter_px`` x the
  cursor budget in total count as cursor (pointer + taskbar/tab highlights).
- a settled frame is captured at the last sample of the stable run (the spec takes the first):
  the most complete state, e.g. it includes a glyph typed during the settle window.
- a sample is "quiet" only when the change vs the previous sample is cursor-like AND the change
  vs the first sample of the stable run passes the strict cursor test (pointer box or vertical
  merge only), so typing (2-3 glyphs per pair next to a tall caret) does not settle. A change
  of at most settle_noise_rel of the pending change (and at most the scatter budget) is quiet
  too: a 76 px flicker must not hide a 2 s dialog-closed state (32,800 px).
- a fourth hot criterion, "ticker": cursor-sized activity whose cell content differs from two
  samples earlier (a running timer, a spinner) in >= tick_on_duty of the window's pairs. The
  spec drops cursor-like components from the pair activity, so a per-second timer never got
  hot, and its digits accumulated vs the last kept frame into a false frame every ~10 s on a
  static screen. A blinking caret returns to the same state and is not a ticker.
- the revisit test uses the same mask as the commit and needs >= revisit_min_active of the
  frame unmasked (a camera-like frame is almost fully masked).
- masked blocks (``block_compare``): a text that is selected and unselected again and again recurs as a
  speaker ring does, so it is masked, and an edit made there waited for the mask to go away, or was lost
  when the page changed first. The mask stays. Each such block is also compared with the last kept frame
  and, when its letters are others, with the screens already kept. A selection, a ring and a version
  already seen give nothing; new letters that stay for the settle time give a frame. A text is other
  letters also where the last kept frame has a photo in its place. A photo that takes the place of a text
  is no letters and gives no frame, as before. The revisit test looks at these blocks as well: a screen
  that differs only there came out as "= F0001", with no image. There a text and a photo in its place are
  two screens, whichever of them is the new one. A frame kept while a block has letters that no kept screen
  shows, and that its image still has, is not a revisit.
  A text that never stops (a log, captions) gives ``block_burst`` frames in a row, then one at growing
  intervals. ``masked_blocks`` keeps, per frame, what was noted in a block while the frame was on the screen:
  the text of its image on another background, or a text that no kept frame shows, each once it has stayed for
  the settle time. A frame ends where the next one starts, which is known only when that one is committed: its
  entries are written then, without the texts that the image of that next frame shows, and what a block looked
  like after that start is in none (it was compared with the image before).
  A block with a cell of high duty (a webcam in it) is not compared. A webcam of ``ignore_timeline`` comes
  first: the blocks are those of the mask that the rest of the screen would have without it
  (``Analyzer._rest_cells``). No block has a cell of it, what only the webcam keeps hot around itself is
  none, and a text right next to it is a block of its own. A block with a ticker is compared: the cells that
  the ticker criterion keeps hot (a clock in the text, a pointer that trembles next to it) and
  ``block_tick_margin`` cells around them are left out, and the rest is compared as before. A clock alone
  that the ticker criterion sees leaves nothing to compare and is no block. When those cells change, the
  block is judged again at once, and an edit that was waiting for its settle time goes on waiting. An edit
  inside them is seen when the ticker ends (about 20 s after the pointer stops), if the block is still there
  and no frame was kept since the edit: a frame kept meanwhile has the edit in its image, or in none when it
  is a revisit (the cells left out are not asked), and the block is then compared with that screen. A
  pointer, a caret that blinks or a clock still takes its whole block out of the comparison when, in 30% or
  more of the sample pairs of the window, it changes in a pair that is on the fast path of the comparator (a
  webcam elsewhere that moves a lot and is not in ``ignore_timeline``): every changed px counts as activity
  there, and its cells get a high duty.
  The backoff of the frames of a change around a block counts from the last frame that no block made.
- ``ignore_timeline`` ([start, end, x, y, w, h], seconds of the video) adds a region to the
  comparison masks only for the samples in [start, end): a webcam window that exists only in one
  layout (camera only -> screen share -> gallery) is masked while it is there, and the same
  area is compared again after the layout changes (a fixed ignore region hid it for good). It
  only adds to the hot mask: the pair activity that feeds the hot tracker still sees the webcam
  (measured on a real call, masking it there too uncovered the name labels and speaking rings
  around the tiles, which the webcam's hot mask was covering: 19 more small frames). But with
  ``block_compare`` that webcam comes first (``Analyzer._pair``): outside its own cells the pair
  activity is that of the screen without it, so that whether a pair is large, local or small, and
  what counts as a cursor in it, does not depend on how much the webcam moves; and it is no part
  of a masked block. A text next to it then gets hot as it does on a screen without a webcam, and
  is compared as a block.

Everything is deterministic: integer pixel counts, fixed iteration orders, no randomness.
"""
from __future__ import annotations

import base64
import bisect
import math
from collections import deque
from dataclasses import dataclass, field
from typing import Any

import numpy as np

__all__ = [
    "SAME", "CURSOR", "CHANGE", "HIGHLIGHT", "LETTERS", "OTHER", "Classified", "Comparator", "BlockComparator",
    "Decision", "HotTracker", "Analyzer", "label8",
    "effective_frame_params", "frame_params_for_output", "static_mask_from_regions", "density_report",
    "suggest_ignore", "pack_cells", "unpack_cells", "match_events", "timeline_spans", "EXEC_KEYS",
]

SAME, CURSOR, CHANGE = "same", "cursor", "change"
HIGHLIGHT, LETTERS, OTHER = "highlight", "letters", "other"      # what BlockComparator sees in a masked block

# Parameters live in a numpy-free module (prepare.py hashes them without importing numpy).
from .frame_params import (EXEC_KEYS, _ALIASES, _norm_range, _norm_region, _norm_regions,  # noqa: E402,F401
                           _num, effective_frame_params, frame_params_for_output)


def static_mask_from_regions(regions: list, aw: int, ah: int) -> np.ndarray | None:
    """Pixel mask (True = ignored) at analysis size for [x, y, w, h] fraction regions."""
    if not regions:
        return None
    m = np.zeros((ah, aw), bool)
    for x, y, w, h in regions:
        x0, y0 = int(math.floor(x * aw)), int(math.floor(y * ah))
        x1, y1 = int(math.ceil((x + w) * aw)), int(math.ceil((y + h) * ah))
        m[max(0, y0):min(ah, y1), max(0, x0):min(aw, x1)] = True
    return m


# --- connected components ------------------------------------------------------------------

def timeline_spans(p: dict, sample_fps: float) -> list[tuple[int, int, list[float]]]:
    """``ignore_timeline`` on the sampling grid: (k0, k1, region) for each entry that holds a sample. The region
    is ignored at the samples k0 <= k < k1."""
    r0 = float((p["range"] or [0.0])[0] or 0.0)
    out = []
    for start, end, *region in p.get("ignore_timeline") or []:
        k0 = max(0, math.ceil((start - r0) * sample_fps - 1e-9))
        k1 = math.ceil((end - r0) * sample_fps - 1e-9)
        if k1 > k0:
            out.append((k0, k1, region))
    return out


def label8(mask: np.ndarray) -> tuple[np.ndarray, int]:
    """8-connected component labels of a 2-D bool array: (int32 labels 1..n, n).

    Run-length based: runs per row, union of overlapping runs between consecutive rows,
    labels numbered by first appearance in row-major order (deterministic)."""
    mask = np.asarray(mask, bool)
    h, w = mask.shape
    pad = np.zeros((h, w + 2), np.int8)
    pad[:, 1:-1] = mask
    dif = np.diff(pad, axis=1)
    sr, sc = np.nonzero(dif == 1)
    er, ec = np.nonzero(dif == -1)
    nr = len(sr)
    out = np.zeros((h, w), np.int32)
    if nr == 0:
        return out, 0
    w2 = w + 2
    key_s = sr.astype(np.int64) * w2 + sc
    key_e = er.astype(np.int64) * w2 + ec
    # runs of the previous row overlapping run i (8-connectivity): sc_j <= ec_i and ec_j >= sc_i
    q_lo = (sr.astype(np.int64) - 1) * w2 + sc
    q_hi = (sr.astype(np.int64) - 1) * w2 + ec
    lo = np.searchsorted(key_e, q_lo, side="left")
    hi = np.searchsorted(key_s, q_hi, side="right")
    cnt = np.maximum(hi - lo, 0)
    total = int(cnt.sum())
    parent = list(range(nr))

    def find(a: int) -> int:
        root = a
        while parent[root] != root:
            root = parent[root]
        while parent[a] != root:
            parent[a], a = root, parent[a]
        return root

    if total:
        ii = np.repeat(np.arange(nr), cnt)
        jj = np.repeat(lo, cnt) + (np.arange(total) - np.repeat(np.cumsum(cnt) - cnt, cnt))
        for a, b in zip(ii.tolist(), jj.tolist()):
            ra, rb = find(a), find(b)
            if ra != rb:
                if ra < rb:
                    parent[rb] = ra
                else:
                    parent[ra] = rb
    remap: dict[int, int] = {}
    lab = np.empty(nr, np.int32)
    for i in range(nr):
        r = find(i)
        if r not in remap:
            remap[r] = len(remap) + 1
        lab[i] = remap[r]
    delta = np.zeros((h, w + 1), np.int32)
    delta[sr, sc] = lab
    delta[er, ec] = -lab
    out[:] = np.cumsum(delta, axis=1)[:, :w]
    return out, len(remap)


def _dilate8(cells: np.ndarray, n: int = 1) -> np.ndarray:
    m = cells.copy()
    for _ in range(n):
        p = np.pad(m, 1)
        acc = p[1:-1, 1:-1].copy()
        for dy in (0, 1, 2):
            for dx in (0, 1, 2):
                if dy == 1 and dx == 1:
                    continue
                acc |= p[dy:dy + m.shape[0], dx:dx + m.shape[1]]
        m = acc
    return m


def pack_cells(cells: np.ndarray) -> str:
    """bool cell mask -> base64 of np.packbits (row-major), as written to frames.json."""
    return base64.b64encode(np.packbits(np.asarray(cells, bool).ravel()).tobytes()).decode("ascii")


def unpack_cells(text: str, shape: tuple[int, int]) -> np.ndarray:
    bits = np.unpackbits(np.frombuffer(base64.b64decode(text), np.uint8))
    return bits[: shape[0] * shape[1]].reshape(shape).astype(bool)


# --- comparison primitive ------------------------------------------------------------------

@dataclass
class Classified:
    cls: str                     # same | cursor | change (a masked block: same | highlight | letters | other)
    px: int = 0                  # counted px (see Comparator.classify)
    weak: int = 0                # raw weak px in the active area
    strong: int = 0              # raw strong px in the active area
    blobs: int = 0               # non-noise components (0 on the fast path)
    frac: float = 0.0            # px / active px
    bbox: tuple[int, int, int, int] | None = None   # x0, y0, x1, y1 (exclusive), analysis px
    fast: bool = False           # decided by the fast path (big change)
    comps: dict | None = None    # per-component arrays (detail=True), for explain.py and BlockComparator


FULL_CHANGE = Classified(CHANGE, frac=1.0, fast=True)


class Comparator:
    """classify(cur, ref, active) and pair_cells(cur, prev, active) for one analysis size."""

    def __init__(self, p: dict, aw: int, ah: int):
        self.aw, self.ah = int(aw), int(ah)
        self.npx = self.aw * self.ah
        self.t_lo, self.t_hi = int(p["t_lo"]), int(p["t_hi"])
        self.fast_strong = float(p["fast_strong_frac"])
        self.fast_weak = float(p["fast_weak_frac"])
        self.cc = int(p["cc_cell_px"])
        self.cell = int(p["cell_px"])
        if self.aw % self.cell or self.ah % self.cell or self.aw % self.cc or self.ah % self.cc:
            raise ValueError(f"analysis size {aw}x{ah} must be a multiple of the cell sizes")
        self.gh, self.gw = self.ah // self.cell, self.aw // self.cell
        self.ncells = self.gh * self.gw
        self.cell_active = int(p["cell_active_px"])
        self.min_blob = int(p["min_blob_px"])
        self.min_strong = int(p["min_strong_px"])
        self.min_strong_ratio = float(p["min_strong_ratio"])
        self.weak_only_max = float(p["weak_only_min_frac"]) * self.npx
        self.ch = int(math.ceil(float(p["cursor_h_frac"]) * self.ah - 1e-9)) + 1
        self.cw = int(math.ceil(float(p["cursor_w_frac"]) * self.ah - 1e-9)) + 1
        self.budget = float(p["cursor_budget_factor"]) * self.cw * self.ch
        self.max_cursor_blobs = int(p["max_cursor_blobs"])
        self.scatter_blobs = int(p["cursor_scatter_blobs"])
        self.scatter_px = float(p["cursor_scatter_px"]) * self.budget
        self.small_cells = float(p["small_max"]) * self.ncells
        self.small_px = float(p["small_max"]) * self.npx
        self.thin_max = float(p["thin_max"])
        self.local_max = float(p["local_max"])

    # -- primitives
    @staticmethod
    def absdiff(a: np.ndarray, b: np.ndarray) -> np.ndarray:
        return np.maximum(a, b) - np.minimum(a, b)       # uint8, no wrap-around

    def cursor_like(self, w: np.ndarray, h: np.ndarray, px: np.ndarray, strict: bool = False) -> np.ndarray:
        """Section 3.2 step 5. ``strict``: pointer box or vertical merge only (no horizontal or
        diagonal merge), used for the stability test over the settle window."""
        cw, ch = self.cw, self.ch
        ok = px <= 2 * self.budget
        c1 = (w <= cw) & (h <= ch)
        c3 = (w <= cw) & (h <= 2 * ch)
        if strict:
            return ok & (c1 | c3)
        c2 = (h >= 0.5 * ch) & (w <= 2 * cw) & (h <= ch)
        c4 = (h >= 0.5 * ch) & (w <= 1.6 * cw) & (h <= 1.6 * ch)
        return ok & (c1 | c2 | c3 | c4)

    def only_cursors(self, c: dict, sel: np.ndarray, strict: bool = False) -> bool:
        """Whether the components ``sel`` (bool per component) of ``c`` pass for the cursor: each one is
        cursor-like, and they are few or (not strict) small enough together."""
        n = int(np.count_nonzero(sel))
        return bool(c["cursor"][sel].all()) and (n <= self.max_cursor_blobs or (
            not strict and n <= self.scatter_blobs and int(c["px"][sel].sum()) <= self.scatter_px))

    def components(self, weak: np.ndarray, strong: np.ndarray, strict: bool = False) -> dict:
        """Components of the weak pixels on the cc-px cell grid: arrays x0, y0, x1, y1
        (exclusive), px, strong, noise, cursor, plus ys, xs, lab of every weak pixel. The arrays may
        be a crop of the frame whose corners are on the grid."""
        cc = self.cc
        h, w = weak.shape
        cells = weak.reshape(h // cc, cc, w // cc, cc).any(axis=(1, 3)) if cc > 1 else weak
        labels, n = label8(cells)
        ys, xs = np.nonzero(weak)
        lab = labels[ys // cc, xs // cc] if cc > 1 else labels[ys, xs]
        px = np.bincount(lab, minlength=n + 1)[1:]
        st = np.bincount(lab, weights=strong[ys, xs], minlength=n + 1)[1:].astype(np.int64)
        if n:
            order = np.argsort(lab, kind="stable")
            starts = np.searchsorted(lab[order], np.arange(1, n + 1))
            xo, yo = xs[order], ys[order]
            x0 = np.minimum.reduceat(xo, starts)
            x1 = np.maximum.reduceat(xo, starts) + 1
            y0 = np.minimum.reduceat(yo, starts)
            y1 = np.maximum.reduceat(yo, starts) + 1
        else:
            x0 = x1 = y0 = y1 = np.zeros(0, np.int64)
        weak_only = st < np.maximum(self.min_strong, self.min_strong_ratio * px)
        noise = (px < self.min_blob) | (weak_only & (px < self.weak_only_max))
        cursor = self.cursor_like(x1 - x0, y1 - y0, px, strict) & ~noise
        return {"n": n, "x0": x0, "y0": y0, "x1": x1, "y1": y1, "px": px, "strong": st,
                "noise": noise, "cursor": cursor, "ys": ys, "xs": xs, "lab": lab}

    def classify(self, cur: np.ndarray, ref: np.ndarray, active: np.ndarray | None = None,
                 n_active: int | None = None, *, strict: bool = False, detail: bool = False) -> Classified:
        """same | cursor | change of ``cur`` vs ``ref`` over the ``active`` pixels.

        cursor: every non-noise component is cursor-like and there are at most
        max_cursor_blobs of them, or (not strict) at most cursor_scatter_blobs with at most
        cursor_scatter_px x budget px in total. A change reports px / frac / bbox over its
        non-cursor-like components (all components when every one is cursor-like)."""
        if n_active is None:
            n_active = self.npx if active is None else int(np.count_nonzero(active))
        if n_active <= 0:
            return Classified(SAME)
        d = self.absdiff(cur, ref)
        weak = d > self.t_lo
        if active is not None:
            weak &= active
        nweak = int(np.count_nonzero(weak))
        if nweak == 0:
            return Classified(SAME)
        strong = d > self.t_hi
        if active is not None:
            strong &= active
        nstrong = int(np.count_nonzero(strong))
        if nstrong > self.fast_strong * n_active or nweak > self.fast_weak * n_active:
            rows = np.flatnonzero(weak.any(axis=1))
            cols = np.flatnonzero(weak.any(axis=0))
            bbox = (int(cols[0]), int(rows[0]), int(cols[-1]) + 1, int(rows[-1]) + 1)
            return Classified(CHANGE, px=nweak, weak=nweak, strong=nstrong, blobs=0,
                              frac=nweak / n_active, bbox=bbox, fast=True)
        c = self.components(weak, strong, strict)
        keep = ~c["noise"]
        nk = int(np.count_nonzero(keep))
        comps = c if detail else None
        if nk == 0:
            return Classified(SAME, weak=nweak, strong=nstrong, comps=comps)
        if self.only_cursors(c, keep, strict):
            sel, cls = keep, CURSOR
        else:
            cls = CHANGE
            noncur = keep & ~c["cursor"]
            sel = noncur if bool(noncur.any()) else keep
        px = int(c["px"][sel].sum())
        bbox = (int(c["x0"][sel].min()), int(c["y0"][sel].min()), int(c["x1"][sel].max()), int(c["y1"][sel].max()))
        return Classified(cls, px=px, weak=nweak, strong=nstrong, blobs=nk, frac=px / n_active,
                          bbox=bbox, comps=comps)

    def pair_cells(self, cur: np.ndarray, prev: np.ndarray, active: np.ndarray | None = None,
                   n_active: int | None = None) -> tuple[np.ndarray, float, np.ndarray, np.ndarray, np.ndarray]:
        """Pair activity (section 3.3): bool (gh, gw) cells with >= cell_active_px counted weak px
        (noise and cursor-like components dropped), e = active cells / all cells, the local
        cells (all active cells when e <= local_max, else none), the counted weak px per cell,
        and the cells with >= cell_active_px px of cursor-like components (for the ticker test;
        none on the fast path)."""
        if n_active is None:
            n_active = self.npx if active is None else int(np.count_nonzero(active))
        z = np.zeros((self.gh, self.gw), bool)
        zc = np.zeros((self.gh, self.gw), np.int32)
        if n_active <= 0:
            return z, 0.0, z, zc, z
        d = self.absdiff(cur, prev)
        weak = d > self.t_lo
        if active is not None:
            weak &= active
        nweak = int(np.count_nonzero(weak))
        if nweak == 0:
            return z, 0.0, z, zc, z
        g = self.cell
        big = nweak > self.fast_weak * n_active
        strong = None
        if not big:
            strong = d > self.t_hi
            if active is not None:
                strong &= active
            big = int(np.count_nonzero(strong)) > self.fast_strong * n_active
        cursor_cells = z
        if big:
            counts = weak.reshape(self.gh, g, self.gw, g).sum(axis=(1, 3), dtype=np.int32)
        else:
            c = self.components(weak, strong)
            if bool(c["cursor"].any()):
                mc = c["cursor"][c["lab"] - 1]
                ic = (c["ys"][mc] // g) * self.gw + (c["xs"][mc] // g)
                cursor_cells = np.bincount(ic, minlength=self.ncells).reshape(self.gh, self.gw) >= self.cell_active
            counted = ~c["noise"] & ~c["cursor"]
            if not bool(counted.any()):
                return z, 0.0, z, zc, cursor_cells
            mpx = counted[c["lab"] - 1]
            idx = (c["ys"][mpx] // g) * self.gw + (c["xs"][mpx] // g)
            counts = np.bincount(idx, minlength=self.ncells).reshape(self.gh, self.gw).astype(np.int32)
        cells = counts >= self.cell_active
        n_on = int(np.count_nonzero(cells))
        if n_on == 0:
            return z, 0.0, z, zc, cursor_cells
        e = n_on / self.ncells
        return cells, e, (cells if e <= self.local_max else z), counts, cursor_cells

    def small_activity(self, fresh: np.ndarray, counts: np.ndarray) -> np.ndarray:
        """Spec 3.3 "small" pair, refined: ``fresh`` (active minus busy cells) counts as small when
        its dense components span <= small_max of the cells in total and all of it changes
        <= small_max of the frame's px. A component is dense when it fills more than thin_max of
        its bounding box; thin ones (a ring, the pulsing border of the Teams stage) do not count
        toward the extent. Returns ``fresh`` when small, else no cells."""
        if not fresh.any():
            return fresh
        if float(counts[fresh].sum()) > self.small_px:
            return np.zeros_like(fresh)
        lab, n = label8(fresh)
        n_cells = np.bincount(lab.ravel(), minlength=n + 1)[1:]
        ys, xs = np.nonzero(lab)
        ls = lab[ys, xs]
        order = np.argsort(ls, kind="stable")
        starts = np.searchsorted(ls[order], np.arange(1, n + 1))
        yo, xo = ys[order], xs[order]
        area = ((np.maximum.reduceat(yo, starts) - np.minimum.reduceat(yo, starts) + 1) *
                (np.maximum.reduceat(xo, starts) - np.minimum.reduceat(xo, starts) + 1))
        dense = n_cells > self.thin_max * area
        if float(n_cells[dense].sum()) > self.small_cells:
            return np.zeros_like(fresh)
        return fresh


# --- hot mask ------------------------------------------------------------------------------

class HotTracker:
    """Windowed hot mask (section 3.3): per-cell counters over the pairs of [k-H, k+H], cut at
    the nearest layout cuts, with hysteresis that resets at each cut."""

    def __init__(self, p: dict, cmp: Comparator, sample_fps: float):
        self.cmp = cmp
        self.S = float(sample_fps)
        self.H = max(1, int(round(float(p["hot_window_s"]) * self.S)))
        self.m = max(1, int(p["cut_calm_pairs"]))
        self.R = 2 * self.H + self.m + 6
        self.nc = cmp.ncells
        self.cum = np.zeros((self.R, 4, self.nc), np.int32)
        self.cut_on, self.cut_after = float(p["cut_on"]), float(p["cut_after_max"])
        self.min_pairs = int(p["hot_min_pairs"])
        self.on = (float(p["hot_on_duty_local"]), float(p["hot_on_duty_all"]), float(p["hot_on_recur_per_min"]),
                   float(p["tick_on_duty"]))
        self.keep = (float(p["hot_keep_duty_local"]), float(p["hot_keep_duty_all"]), float(p["hot_keep_recur_per_min"]),
                     float(p["tick_keep_duty"]))
        self.dilate = int(p["hot_dilate_cells"])
        self.fill_ratio = float(p["hot_fill_ratio"])
        self.fill_max = float(p["hot_fill_max_area"]) * self.nc
        self.e: list[float] = [0.0]          # e[p] for pair p (pair 0 does not exist)
        self.cut: list[bool] = [False]
        self.cuts: list[int] = []
        self.finalized = 0
        self._pend: deque = deque()
        self.state = np.zeros(self.nc, bool)
        self.ticker = np.zeros(self.nc, bool)   # cells that the ticker rule keeps hot: a clock, a pointer that trembles
        self.busy = np.zeros(self.nc, bool)     # cells with a high duty: a webcam, a video
        self._raw_prev: np.ndarray | None = None
        self._proc_prev = np.zeros((cmp.gh, cmp.gw), bool)
        self.version = 0                     # bumped whenever the processed mask changes
        self.last_n_pairs = 0

    def add_pair(self, p: int, cells: np.ndarray, e: float, local: np.ndarray, small: np.ndarray,
                 tick: np.ndarray | None = None) -> None:
        self.e.append(e)
        self.cut.append(False)
        tk = np.zeros(self.nc, bool) if tick is None else tick.ravel()
        self._pend.append((p, cells.ravel(), local.ravel(), small.ravel(), tk, e))
        while len(self._pend) > self.m:
            self._finalize_first()

    def flush(self) -> None:
        while self._pend:
            self._finalize_first()

    def _finalize_first(self) -> None:
        q, cells, local, small, tick, e = self._pend.popleft()
        nxt = [x[5] for x in list(self._pend)[: self.m]]
        cut = e >= self.cut_on and bool(nxt) and min(nxt) < self.cut_after
        prev = self.cum[(q - 1) % self.R]
        cur = self.cum[q % self.R]
        if cut:
            cur[:] = prev
            self.cut[q] = True
            self.cuts.append(q)
        else:
            cur[0] = prev[0] + local
            cur[1] = prev[1] + cells
            cur[2] = prev[2] + small
            cur[3] = prev[3] + tick
        self.finalized = q

    def mask_for(self, k: int) -> np.ndarray:
        """Processed hot cells (bool gh x gw) for sample k; needs pairs up to k+H finalized."""
        i = bisect.bisect_right(self.cuts, k)
        cl = self.cuts[i - 1] if i > 0 else -1
        cr = self.cuts[i] if i < len(self.cuts) else 1 << 60
        if k < len(self.cut) and self.cut[k]:
            self.state[:] = False
            self.ticker[:] = False
        lo = max(1, k - self.H, cl + 1)
        hi = min(self.finalized, k + self.H, cr - 1)
        n = hi - lo + 1
        self.last_n_pairs = max(n, 0)
        if n < self.min_pairs:
            self.state[:] = False
            self.ticker[:] = False
            self.busy = np.zeros(self.nc, bool)
        else:
            s = self.cum[hi % self.R].astype(np.int64) - self.cum[(lo - 1) % self.R]
            loc, alll, small, tick = s[0], s[1], s[2], s[3]
            per_min = 60.0 * self.S / n            # small active pairs -> per minute
            on = ((loc >= self.on[0] * n) | (alll >= self.on[1] * n) | (small * per_min >= self.on[2])
                  | (tick >= self.on[3] * n))
            duty, ticks = (loc >= self.keep[0] * n) | (alll >= self.keep[1] * n), tick >= self.keep[3] * n
            keep = duty | (small * per_min >= self.keep[2]) | ticks
            self.state = on | (self.state & keep)
            self.ticker = (tick >= self.on[3] * n) | (self.ticker & ticks)
            self.busy = duty
        raw = self.state
        if self._raw_prev is not None and np.array_equal(raw, self._raw_prev):
            return self._proc_prev
        self._raw_prev = raw.copy()
        new = self._post(raw.reshape(self.cmp.gh, self.cmp.gw))
        if not np.array_equal(new, self._proc_prev):
            self._proc_prev = new
            self.version += 1
        return self._proc_prev

    def _post(self, cells: np.ndarray) -> np.ndarray:
        if not cells.any():
            return np.zeros_like(cells)
        m = _dilate8(cells, self.dilate) if self.dilate > 0 else cells.copy()
        lab, n = label8(m)
        out = m.copy()
        for i in range(1, n + 1):
            ys, xs = np.nonzero(lab == i)
            y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
            area = (y1 - y0) * (x1 - x0)
            if area <= self.fill_max and len(ys) >= self.fill_ratio * area:
                out[y0:y1, x0:x1] = True
        return out

    def pair_info(self, p: int) -> tuple[float, bool]:
        if 0 < p < len(self.e):
            return self.e[p], self.cut[p]
        return 0.0, False


# --- masked blocks -------------------------------------------------------------------------

BLOCK_TEXTS = 8        # how many times that a text which no kept frame shows came or went a block remembers


@dataclass(eq=False)
class Block:
    """A component of the hot mask, and what the Analyzer follows in it while no cell of it has a high duty (the
    recurrence rule keeps it hot, and the ticker rule some of its cells at most). Samples are indices on the grid;
    images are gray analysis frames."""
    cells: np.ndarray                             # bool (gh, gw)
    box: tuple[int, int, int, int]                # x0, y0, x1, y1 around its cells, in px, on the cc_cell_px grid too
    active: np.ndarray                            # its px inside the box, without the ignored regions and ``out``
    out: np.ndarray | None = None                 # its cells at a ticker or next to one (a clock, a pointer), if any
    seen: np.ndarray | None = None                # the box as it was when the verdict was given
    verdict: Classified | None = None             # its content against the last kept frame
    new_k: int | None = None                      # letters that no kept frame shows: since when they have not changed ...
    new_img: np.ndarray | None = None             # ... and the frame of that sample
    # each such text since the last kept frame, oldest first: (first sample, frame, the block as it was then: a
    # copy with its box, px and verdict only), and (sample, None, None) where the block stopped showing one; the
    # last BLOCK_TEXTS of them
    texts: list[tuple[int, np.ndarray | None, Block | None]] = field(default_factory=list)
    away_k: int | None = None                     # since when the letters are not those of the last kept frame
    notes: dict[str, list[list[int]]] = field(default_factory=dict)   # class -> runs [first k, last k, x0, y0, x1, y1]
    saved: int = 0                                # frames it gave in a row, without a calm period in between
    new_ms: int = 0                               # last sample with letters that no kept frame shows


class BlockComparator:
    """What changed inside a masked block, leaving out an even change of the background.

    A selection moves the background under a text and leaves its strokes where they were: along a row, the gray
    levels of one image are then an affine function of those of the other (the slope is the change of contrast, and
    it is negative when the selection inverts the letters). ``residual`` fits that function in every row window of
    ``block_fit_px`` and gives each px what the best of the windows that hold it leaves. Rows, because a selection
    begins and ends between two lines of text; the best window, because one that crosses the end of a selection
    fits neither side. What is left is then held to the ordinary thresholds, components and cursor rule.

    Only text counts as letters. A row of text goes up and down many times, on a background of one or two gray
    levels: a ring of one line, a tile border or a progress bar has no such row, and a webcam has no such
    background. A ring of two lines has such rows at its top and at its bottom: it is hollow, and what the other
    image shows there tells it from a text (``_is_hollow``, ``_differ_as_texts``; the side of a box with a short
    text at one end is not hollow). For letters, the image that has
    the text needs that background, and the other one may have a photo in that place (``classify`` says which of
    them may): a text against a photo is letters, a photo against another one or against an empty place is not."""

    FLAT_TOL = 6                 # gray levels around a mode that belong to it (codec noise)
    GAP = 4                      # px between two changed px of a row that still are the same stretch of text

    def __init__(self, p: dict, cmp: Comparator):
        self.cmp = cmp
        self.win = max(3, int(p["block_fit_px"]))
        self.gain, self.left_min = float(p["block_fit_gain"]), float(p["block_fit_min"])
        self.step = max(1, int(p["block_step"]))
        self.strokes, self.density = int(p["block_strokes"]), float(p["block_stroke_density"])
        self.flat_min = float(p["block_flat_min"])
        self.highlight_left = float(p["block_highlight_left"])

    def residual(self, cur: np.ndarray, ref: np.ndarray, box: tuple[int, int, int, int]) -> np.ndarray:
        """uint8 image of ``box``: what no affine function of the gray levels explains, on the scale of a
        difference (RMS of the row window x block_fit_gain)."""
        x0, y0, x1, y1 = box
        w, m = self.win, self.win - 1
        xa, xb = max(0, x0 - m), min(self.cmp.aw, x1 + m)

        def sums(a: np.ndarray) -> np.ndarray:                       # of each window of w px of a row
            t = np.pad(np.cumsum(a, axis=1), ((0, 0), (1, 0)))
            return t[:, w:] - t[:, :-w]

        r, c = ref[y0:y1, xa:xb].astype(np.int64), cur[y0:y1, xa:xb].astype(np.int64)
        sr, sc = sums(r), sums(c)
        vr, vc = w * sums(r * r) - sr * sr, w * sums(c * c) - sc * sc          # w^2 x the variances (exact)
        cv = w * sums(r * c) - sr * sc
        hi, lo = np.maximum(vr, vc).astype(np.float64), np.minimum(vr, vc)
        left = hi - np.divide(cv * cv, lo, out=np.zeros_like(hi), where=lo > 0)   # of the image with more contrast
        left[left < self.left_min * hi] = 0.0
        n = xb - xa
        ends = np.full((y1 - y0, n + m), np.inf)                     # by the last px of the window
        ends[:, m:m + left.shape[1]] = left
        best = ends[:, :n].copy()
        for j in range(1, w):
            np.minimum(best, ends[:, j:j + n], out=best)
        best[np.isinf(best)] = 0.0                                   # a box narrower than the window
        return np.minimum(np.sqrt(best) / w * self.gain, 255.0).astype(np.uint8)[:, x0 - xa:x1 - xa]

    def is_flat(self, img: np.ndarray, x0: int, y0: int, x1: int, y1: int) -> bool:
        """Whether one or two gray levels fill the box and a cell around it, as under a text."""
        g = self.cmp.cell
        return self._flat(img[max(0, y0 - g):y1 + g, max(0, x0 - g):x1 + g]) >= self.flat_min

    def _flat(self, a: np.ndarray) -> float:
        """Share of the px of ``a`` within FLAT_TOL of its two main gray levels."""
        tol = self.FLAT_TOL
        ones = np.ones(2 * tol + 1, np.int64)
        h = np.bincount(a.ravel(), minlength=256)
        n = np.convolve(h, ones, "same")
        i = int(n.argmax())
        h[max(0, i - tol):i + tol + 1] = 0
        return (int(n[i]) + int(np.convolve(h, ones, "same").max())) / max(1, a.size)

    def _has_strokes(self, img: np.ndarray, m: np.ndarray, strokes: float, density: float) -> bool:
        """Whether two rows of ``img`` in a row (the least that a small font has at 360 px of height) go up and
        down at least ``strokes`` times, and ``density`` times per px, along the px of ``m`` (gaps of up to GAP px
        included)."""
        h, w = m.shape
        x = np.arange(w)
        before = np.maximum.accumulate(np.where(m, x, -w - 99), axis=1)
        after = np.minimum.accumulate(np.where(m, x, 2 * w + 99)[:, ::-1], axis=1)[:, ::-1]
        inside = after - before <= self.GAP + 1
        d = np.diff(img.astype(np.int16), axis=1)
        ys, xs = np.nonzero((np.abs(d) >= self.step) & inside[:, 1:] & inside[:, :-1])
        up = d[ys, xs] > 0
        turns = np.bincount(ys[1:][(ys[1:] == ys[:-1]) & (up[1:] != up[:-1])], minlength=h)
        rows = (turns >= strokes) & (turns >= density * (before[:, -1] - after[:, 0] + 1))
        return bool((rows[1:] & rows[:-1]).any())

    def _stretches(self, m: np.ndarray) -> tuple:
        """The stretches of the rows of ``m``: runs of its px, gaps of up to GAP px included. Gives the steps (a px
        and the next one) that lie in a stretch, the number of the stretch of each px that has one, the length of
        each stretch, and the pairs of stretches of two rows running that share px: the upper ones, the lower ones."""
        h, w = m.shape
        x = np.arange(w)
        before = np.maximum.accumulate(np.where(m, x, -w - 99), axis=1)
        after = np.minimum.accumulate(np.where(m, x, 2 * w + 99)[:, ::-1], axis=1)[:, ::-1]
        inside = np.zeros((h + 2, w + 2), bool)                      # with a margin of 1 px: nothing is out of it
        inside[1:-1, 1:-1] = after - before <= self.GAP + 1
        first = inside[1:-1, 1:-1] & ~inside[1:-1, :-2]
        sy, sx = np.nonzero(first)
        length = np.nonzero(inside[1:-1, :-1] & ~inside[1:-1, 1:])[1] - sx
        nth = np.zeros((h + 2, w), np.int64)
        nth[1:-1] = np.cumsum(first).reshape(h, w) - 1
        k = np.arange(len(sy))                                       # two stretches share the first px of one of them
        up, down = inside[sy, sx + 1], inside[sy + 2, sx + 1]
        upper = np.concatenate((nth[sy[up], sx[up]], k[down]))
        lower = np.concatenate((k[up], nth[sy[down] + 2, sx[down]]))
        return inside[1:-1, 1:-2] & inside[1:-1, 2:-1], nth[1:-1], length, upper, lower

    def _turns(self, imgs: tuple, inside: np.ndarray, nth: np.ndarray, n: int,
               changed: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """For each of ``imgs`` (int16, of one size) and each of the ``n`` stretches (``_stretches``): how many
        times the image goes up and down along it, and how many of those times over a px of ``changed``. It goes
        up and down over the px between a step and the next one, when that one goes the other way."""
        h = len(nth)
        d = np.concatenate(imgs)                                     # one below the other
        d = d[:, 1:] - d[:, :-1]
        steps = (np.abs(d) >= self.step).reshape(len(imgs), h, -1)
        steps &= inside
        ks, ys, xs = np.nonzero(steps)
        up = d[ks * h + ys, xs] > 0
        s = ks * n + nth[ys, xs]
        over = np.cumsum(changed, axis=1)[ys, xs]
        turn = (s[1:] == s[:-1]) & (up[1:] != up[:-1])
        s = s[1:]
        return (np.bincount(s[turn], minlength=len(imgs) * n).reshape(len(imgs), n),
                np.bincount(s[turn & (over[1:] > over[:-1])], minlength=len(imgs) * n).reshape(len(imgs), n))

    def _differ_as_texts(self, cur: np.ndarray, ref: np.ndarray, m: np.ndarray) -> bool:
        """Whether two images differ along the px of ``m`` as two texts do, or as a text and an empty place do.
        Rows of strokes are not enough for that: the top of a ring drawn with two lines has them too (a row
        crosses the lines four times there, and the photo or the initials inside the ring add theirs).

        It is seen in two rows running, in stretches that share px, where one image goes up and down
        ``block_strokes`` times and ``block_stroke_density`` times per px. Two texts: each image goes up and down
        ``block_strokes`` times over px that changed, in the two rows together (the image without the ring does
        not: what it shows there did not change). A text and an empty place: the difference of the images goes
        up and down twice ``block_strokes`` times in each of the two rows (the four crossings make it 7 times)."""
        a, b = cur.astype(np.int16), ref.astype(np.int16)
        d = a - b
        inside, nth, length, upper, lower = self._stretches(m)
        t, o = self._turns((a, b, d), inside, nth, len(length), np.abs(d) > self.cmp.t_lo)
        dense = t[:2] * (t[:2] >= self.density * length)
        text = (np.minimum(dense[:, upper], dense[:, lower]) >= self.strokes).any(axis=0)
        alone = np.minimum(t[2, upper], t[2, lower]) >= 2 * self.strokes
        return bool((text & (alone | (o[:2, upper] + o[:2, lower] >= self.strokes).all(axis=0))).any())

    def _is_text(self, cur: np.ndarray, ref: np.ndarray, box: tuple[int, int, int, int], c: dict, i: int,
                 times: float = 1.0, photo: str = "") -> bool:
        """Whether component ``i`` of ``c`` (found in ``box``) covers text in one of the images, on a flat
        background in both. ``photo`` lets one of them have a photo in that place instead: "ref" the second one
        (the text is in ``cur``), "any" either of them. For letters (``times`` 1), in a component that is hollow as
        a ring is, the two images must also differ there as texts do."""
        x0, y0 = box[0] + int(c["x0"][i]), box[1] + int(c["y0"][i])
        x1, y1 = box[0] + int(c["x1"][i]), box[1] + int(c["y1"][i])
        is_flat = [self.is_flat(img, x0, y0, x1, y1) for img in (cur, ref)]
        if not (all(is_flat) or (photo == "ref" and is_flat[0]) or (photo == "any" and any(is_flat))):
            return False
        flat = [img for img, ok in zip((cur, ref), is_flat) if ok]
        own = c["lab"] == i + 1
        m = np.zeros((y1 - y0, x1 - x0), bool)
        m[c["ys"][own] + box[1] - y0, c["xs"][own] + box[0] - x0] = True
        if not any(self._has_strokes(img[y0:y1, x0:x1], m, times * self.strokes, self.density / times)
                   for img in flat):
            return False
        # asked of every component, that test costs short texts typed in an empty place (measured: a word of 4
        # characters is letters in 36 of 80 pairs instead of 64). A ring leaves the middle of its box alone
        return times != 1.0 or not self._is_hollow(m) or self._differ_as_texts(cur[y0:y1, x0:x1], ref[y0:y1, x0:x1], m)

    @staticmethod
    def _is_hollow(m: np.ndarray) -> bool:
        """Whether the px of a component leave the middle of its box alone, as a ring or the border of a tile does
        and a text does not: none of them is in the middle quarter of its height and of its width. The side of a
        box with a short text in its corner is not hollow either: a straight line over three quarters of the height
        of that box or more, with px on two sides of the middle only (a ring, whole or cut, has no such line)."""
        h, w = m.shape
        a, b = 3 * h // 8, 3 * w // 8
        if h < 9 or w < 9 or m[a:h - a, b:w - b].any():
            return False
        sides = m[:a, b:w - b], m[h - a:, b:w - b], m[a:h - a, :b], m[a:h - a, w - b:]
        return sum(bool(s.any()) for s in sides) >= 3 or 4 * int(m.sum(axis=0).max()) < 3 * h

    def classify(self, cur: np.ndarray, ref: np.ndarray, b: Block, either: bool = False,
                 soft: bool = False) -> Classified:
        """same (nothing beyond a cursor) | letters (a text that the other image does not have) | highlight (the
        same text on another background) | other (a ring, an image, a bar) of block ``b``; both images are whole
        frames. Letters are another text, a text and an empty place, and a text in ``cur`` where ``ref`` has a
        photo. A photo in ``cur`` where ``ref`` has a text is other: it is no text to keep. With ``either`` it is
        letters as well: asked whether two screens are one, the answer cannot depend on their order.

        What the comparison of two frames takes for nothing or for a cursor is the same here. With ``soft`` the
        letters are looked for in what it takes for nothing too, and the answer is letters or the same: a
        highlight of low contrast and the other letters under it are one component with few strong px, a soft
        change. A pointer somewhere in the block does not hide such a change (the answer of the two frames is
        then "cursor"): the letters are looked for when the block also has a soft change larger than a cursor,
        and not in the px of the cursor itself. A cursor alone stays nothing. It is for asking whether an image
        shows the text of another one. Asked whether the block changed, a soft change is none, as in the rest of
        the screen."""
        cmp, (x0, y0, x1, y1) = self.cmp, b.box
        cc, rr = cur[y0:y1, x0:x1], ref[y0:y1, x0:x1]
        first = cmp.classify(cc, rr, b.active, cmp.npx, detail=soft)
        low = soft and first.cls != CHANGE and first.weak > 0
        ptr = first.comps if low and first.cls == CURSOR else None
        if ptr is not None:                    # a cursor: only when the block also has a soft change larger than one
            size = ptr["x1"] - ptr["x0"], ptr["y1"] - ptr["y0"], ptr["px"]
            low = bool((ptr["noise"] & ~cmp.cursor_like(*size)).any())
        if first.cls != CHANGE and not low:
            return Classified(SAME)
        left = self.residual(cur, ref, b.box)
        m = (left > cmp.t_lo) & b.active
        if ptr is not None:                    # and what the two frames took for the cursor is none of the letters
            own = ptr["cursor"][ptr["lab"] - 1]
            m[ptr["ys"][own], ptr["xs"][own]] = False
        c = cmp.components(m, m)               # no strong px asked for: the fit already took the soft changes out
        text = np.zeros(c["n"], bool)
        for i in np.flatnonzero(~c["noise"]).tolist():
            text[i] = self._is_text(cur, ref, b.box, c, i, photo="any" if either else "ref")
        if text.any() and not cmp.only_cursors(c, text):
            return self._result(LETTERS, c, text, b.box)
        if low:
            return Classified(SAME)
        d = cmp.absdiff(cc, rr)
        c = cmp.components((d > cmp.t_lo) & b.active, (d > cmp.t_hi) & b.active)
        n_left = np.bincount(c["lab"], weights=left[c["ys"], c["xs"]] > cmp.t_lo, minlength=c["n"] + 1)[1:]
        even = ~c["noise"] & ~c["cursor"] & (n_left <= self.highlight_left * c["px"])
        for i in np.flatnonzero(even).tolist():
            even[i] = self._is_text(cur, ref, b.box, c, i, 2.0)
        return self._result(HIGHLIGHT, c, even, b.box) if even.any() else Classified(OTHER)

    def _result(self, cls: str, c: dict, sel: np.ndarray, box: tuple[int, int, int, int]) -> Classified:
        px = int(c["px"][sel].sum())
        return Classified(cls, px=px, blobs=int(np.count_nonzero(sel)), frac=px / self.cmp.npx,
                          bbox=(box[0] + int(c["x0"][sel].min()), box[1] + int(c["y0"][sel].min()),
                                box[0] + int(c["x1"][sel].max()), box[1] + int(c["y1"][sel].max())))


# --- analyzer ----------------------------------------------------------------------------------

@dataclass(frozen=True)
class Decision:
    """One kept frame. Times are sample indices on the grid (t = range start + k / fps)."""
    n: int                        # 1-based frame number
    sample: int                   # captured sample
    start_sample: int             # first detection of the change (frame 1: 0 = range start)
    kind: str                     # first | settled | motion | heartbeat | final
    same_as: int | None           # revisit: frame number of the original screen
    frac: float
    bbox: tuple[float, float, float, float]   # x, y, w, h fractions of the frame
    blobs: int
    hot_frac: float
    committed_at: int             # sample at which the decision was taken


@dataclass
class _Screen:
    n: int
    gray: np.ndarray
    t_ms: int


@dataclass
class _HotSeg:
    k0: int
    first: np.ndarray
    union: np.ndarray
    k1: int = 0


class Analyzer:
    """Section 3.4 state machine over the gray samples. See the module docstring."""

    def __init__(self, params: dict, analysis_size: tuple[int, int] | list[int], *,
                 static_mask: np.ndarray | None = None, record_rows: bool = True):
        p = effective_frame_params(params)
        self.p = p
        self.aw, self.ah = int(analysis_size[0]), int(analysis_size[1])
        self.S = float(p["sample_fps"])
        self.cmp = Comparator(p, self.aw, self.ah)
        static = static_mask_from_regions(p["ignore_regions"], self.aw, self.ah)
        if static_mask is not None:
            static = static_mask.copy() if static is None else (static | static_mask)
        self.static = static
        self.static_active = None if static is None else ~static
        self.n_static_active = self.cmp.npx if static is None else int(np.count_nonzero(~static))
        # ignore_timeline: regions added to the static mask only for the samples [k0, k1)
        self.spans: list[tuple[int, int, np.ndarray]] = [
            (k0, k1, static_mask_from_regions([region], self.aw, self.ah))
            for k0, k1, region in timeline_spans(p, self.S)]
        self._span_masks: dict[tuple[int, ...], tuple] = {}
        self._span_cut: dict[tuple[int, ...], tuple[np.ndarray, np.ndarray]] = {}
        self.windowed = p["hot_mode"] == "windowed"
        self.hot = HotTracker(p, self.cmp, self.S) if self.windowed else None
        self.lookahead = (self.hot.H + self.hot.m) if self.windowed else 0
        self.settle_pairs = max(1, int(round(float(p["settle_s"]) * self.S)))
        self.wait_ms = int(round(float(p["max_settle_wait_s"]) * 1000))
        self.mi_ms = float(p["motion_interval_s"]) * 1000
        self.mmax_ms = float(p["motion_max_interval_s"]) * 1000
        self.hb_ms = int(round(float(p["heartbeat_s"]) * 1000))
        self.hb_min = float(p["heartbeat_min_frac"])
        self.cam_hot = float(p["camera_hot_frac"])
        self.revisit = bool(p["revisit"])
        self.revisit_n = int(p["revisit_frames"])
        self.revisit_ms = int(round(float(p["revisit_window_s"]) * 1000))
        self.revisit_min_active = float(p["revisit_min_active"]) * self.cmp.npx
        self.local_max = float(p["local_max"])
        self.small_max = float(p["small_max"])
        self.L = self.lookahead + self.settle_pairs + 6
        self.ring = np.zeros((self.L, self.ah, self.aw), np.uint8)
        self.n = 0                    # samples pushed
        self.next_k = 0               # next sample to decide
        self.finished = False
        # state machine
        self.ref: np.ndarray | None = None
        self.pending: int | None = None
        self.pending_px = 0
        self.noise_rel = float(p["settle_noise_rel"])
        self.s0 = 0
        self.s0_img: np.ndarray | None = None
        self.stable = 0
        self.level = 0
        self.last_c = 0
        self.last_mc = 0              # the last kept frame that no masked block made: the clock of the motion backoff
        self.prev_screen = 0
        self.screens: list[_Screen] = []
        self._recent: dict[int, Classified] = {}
        self._hot_key: tuple[int, tuple[int, ...]] | None = None   # (hot version, timeline spans)
        self._hot_cells = np.zeros((self.cmp.gh, self.cmp.gw), bool)
        # masked blocks: every component of the hot mask, and those without a cell of high duty now (what the
        # recurrence rule keeps hot, with or without a ticker in it)
        self.blocks_on = self.windowed and bool(p["block_compare"])
        self.bcmp = BlockComparator(p, self.cmp)
        self.block_tick_margin = max(0, int(p["block_tick_margin"]))
        self._block_grid = math.lcm(self.cmp.cell, self.cmp.cc)    # a box goes to Comparator.components as a crop
        self.block_burst = int(p["block_burst"])
        self.block_max_ms = float(p["block_max_interval_s"]) * 1000
        self.block_calm_ms = float(p["hot_window_s"]) * 1000
        self.blocks: list[Block] = []
        self._all_blocks: list[Block] = []
        self._gone_blocks: list[Block] = []    # the ones that a layout cut (or a merge) took, for their backoff
        # of the blocks closed since the last kept frame: their notes, and the texts that no kept frame shows
        self._frame_notes: list[tuple[dict[str, list[list[int]]],
                                      list[tuple[int, np.ndarray | None, Block | None]]]] = []
        self._block_key: tuple | None = None               # what the blocks were made of: _hot_key, or with a webcam
        self._rest_key: tuple | None = None                # ... of the timeline the spans and the cells (_rest_cells)
        self._rest = self._hot_cells
        # busy cells (active in >= busy_min of the previous busy_pairs pairs: a webcam) are left
        # out of the "small" components, so a ring touching a webcam tile is judged on its own
        self._hist = np.zeros((max(1, int(p["busy_pairs"])), self.cmp.gh, self.cmp.gw), bool)
        self.busy_min = max(1, int(p["busy_min"]))
        self.tick_tol = float(p["tick_tol"]) * self.cmp.cell * self.cmp.cell
        self._hot_frac = 0.0
        self._active = self.static_active
        self._n_active = self.n_static_active
        # outputs
        self.decisions: list[Decision] = []
        self.record_rows = record_rows
        self.rows: list[list[Any]] = []
        self.frame_tags: dict[int, str] = {}   # captured sample -> "F0012" or "F0012=F0003"
        self.hot_segments: list[dict] = []
        self.hot_at: dict[int, str] = {}       # captured sample -> the hot mask there (pack_cells), where it has a cell
        self.masked_blocks: list[dict] = []    # what was seen in the masked blocks, per kept frame that has ended
        self._seg: _HotSeg | None = None
        self.camera_spans: list[list[int]] = []
        self.hot_fracs: list[float] = []
        self.inspect: dict[int, dict] = {}     # sample -> details, for samples in self.watch
        self.watch: set[int] = set()

    # -- time helpers
    def ms(self, k: int) -> int:
        """Time of sample k relative to the range start, in integer ms."""
        return int(math.floor(k * 1000.0 / self.S + 0.5))

    def gray(self, k: int) -> np.ndarray:
        if k < 0 or k >= self.n or k < self.n - self.L:
            raise IndexError(f"sample {k} not in the ring (have {max(0, self.n - self.L)}..{self.n - 1})")
        return self.ring[k % self.L]

    def min_capture_sample(self) -> int:
        """Smallest sample a future decision may capture (the JPEG spool can drop older ones):
        every commit captures the sample being decided, or the last one at EOF."""
        return self.next_k

    # -- public API
    def push(self, gray: np.ndarray) -> list[Decision]:
        if self.finished:
            raise RuntimeError("Analyzer.push after finish()")
        g = np.asarray(gray, np.uint8)
        if g.shape != (self.ah, self.aw):
            g = g.reshape(self.ah, self.aw)
        r = self.n
        self.ring[r % self.L] = g
        self.n += 1
        if self.windowed and r >= 1:
            cur, prev = self.ring[r % self.L], self.ring[(r - 1) % self.L]
            cells, e, local, small, cursor_cells = self._pair(r, cur, prev)
            tick = None
            if r >= 2 and cursor_cells.any():
                # ticker: cursor-sized activity whose content is new (differs from 2 samples
                # ago): a running timer or a spinner; a blinking caret returns to the same state
                g8 = self.cmp.cell
                d2 = Comparator.absdiff(cur, self.ring[(r - 2) % self.L]).reshape(
                    self.cmp.gh, g8, self.cmp.gw, g8).sum(axis=(1, 3), dtype=np.int32)
                tick = cursor_cells & (d2 > self.tick_tol)
            self.hot.add_pair(r, cells, e, local, small, tick)
        out: list[Decision] = []
        limit = (self.n - 1 - self.lookahead) if self.windowed else (self.n - 1)
        while self.next_k <= limit:
            out.extend(self._process(self.next_k))
            self.next_k += 1
        return out

    def finish(self) -> list[Decision]:
        if self.finished:
            return []
        self.finished = True
        out: list[Decision] = []
        if self.n == 0:
            return out
        if self.windowed:
            self.hot.flush()
        while self.next_k < self.n:
            out.extend(self._process(self.next_k))
            self.next_k += 1
        last = self.n - 1
        new = next((b for b in self.blocks if b.new_k is not None), None)
        if self.pending is not None:
            out.append(self._commit(last, self.pending, "final", self.gray(last), last))
        elif new is not None:
            out.append(self._commit(last, new.new_k, "final", self.gray(last), last, change=new.verdict))
        for b in self.blocks:
            self._close_block(b)
        self._end_frame(self.n)
        self.masked_blocks.sort(key=lambda r: (r["n"], r["k0"], r["box"]))
        if self._seg is not None:
            self._close_seg(self.n)
        return out

    # -- internals
    def _pair(self, r: int, cur: np.ndarray, prev: np.ndarray) -> tuple:
        """What the hot tracker gets for the pair of samples r - 1 and r: the active cells, their share e, those
        of them that count as local and as small activity, and the cells with something cursor-like.
        A webcam of ignore_timeline stays in it: the tracker keeps seeing it, so the hot mask still covers its
        neighbourhood (name labels, speaking rings). But with the masked blocks on (``block_compare``) the webcam
        comes first: the rest of the screen is read without it, as if it were not there. Read with it, a pair is
        big whenever the webcam moves a lot (the fast path of the comparator, on which the px of a pointer or a
        caret count too) and is neither local nor small, so that what goes on next to a webcam was not read as it
        is without one. Without a webcam, a text that is typed or selected again and again gets hot and is compared
        as a block; next to a webcam it now does the same. Only e, which finds the layout cuts, stays that of the
        whole screen. With ``block_compare`` false nothing is read apart: a text that got hot would only wait."""
        busy = self._hist.sum(axis=0, dtype=np.int16) >= self.busy_min
        cells, e, local, counts, cursor = self.cmp.pair_cells(cur, prev, self.static_active, self.n_static_active)
        small = self.cmp.small_activity(cells & ~busy, counts)
        key, _ignored, active, n_active = self._static(r) if self.blocks_on else ((), None, None, 0)
        if key:
            cam = self._span_cells(key)[0]                    # with a px of a webcam: read with it, as before
            rest, _e, rest_local, rest_counts, rest_cursor = self.cmp.pair_cells(cur, prev, active, n_active)
            rest_small = self.cmp.small_activity(rest & ~busy, rest_counts)
            cells, local = np.where(cam, cells, rest), np.where(cam, local, rest_local)
            small, cursor = np.where(cam, small, rest_small), np.where(cam, cursor, rest_cursor)
        self._hist[r % len(self._hist)] = cells
        return cells, e, local, small, cursor

    def _span_cells(self, key: tuple[int, ...]) -> tuple[np.ndarray, np.ndarray]:
        """The cells of the webcams of the ignore_timeline spans ``key`` (those with a px of their regions), and
        the cells right next to them."""
        hit = self._span_cut.get(key)
        if hit is None:
            g = self.cmp.cell
            m = np.zeros((self.ah, self.aw), bool)
            for i in key:
                m |= self.spans[i][2]
            cam = m.reshape(self.cmp.gh, g, self.cmp.gw, g).any(axis=(1, 3))
            hit = (cam, _dilate8(cam) & ~cam)
            if len(self._span_cut) >= 32:
                self._span_cut.clear()
            self._span_cut[key] = hit
        return hit

    def _static(self, k: int) -> tuple[tuple[int, ...], np.ndarray | None, np.ndarray | None, int]:
        """(key, ignored px, active px, active px count) at sample k: the ignore regions plus the
        ignore_timeline spans that contain k; key = the indices of those spans."""
        key = tuple(i for i, (k0, k1, _m) in enumerate(self.spans) if k0 <= k < k1)
        if not key:
            return key, self.static, self.static_active, self.n_static_active
        hit = self._span_masks.get(key)
        if hit is None:
            m = np.zeros((self.ah, self.aw), bool) if self.static is None else self.static.copy()
            for i in key:
                m |= self.spans[i][2]
            hit = (key, m, ~m, int(np.count_nonzero(~m)))
            if len(self._span_masks) >= 32:
                self._span_masks.clear()
            self._span_masks[key] = hit
        return hit

    def ignored_at(self, k: int) -> np.ndarray | None:
        """The px that the ignore regions and the ``ignore_timeline`` leave out at sample k (None: none)."""
        return self._static(k)[1]

    def _masks(self, k: int) -> tuple[np.ndarray | None, int, float]:
        skey, static, s_active, s_n = self._static(k)
        if not self.windowed:
            self._active, self._n_active = s_active, s_n
            return s_active, s_n, 0.0
        cells = self.hot.mask_for(k)
        if (self.hot.version, skey) != self._hot_key:
            self._hot_key = (self.hot.version, skey)
            if cells.any():
                g = self.cmp.cell
                hp = np.repeat(np.repeat(cells, g, axis=0), g, axis=1)
                if static is not None:
                    hp = hp | static
                self._active = ~hp
                self._n_active = int(np.count_nonzero(self._active))
            else:
                self._active = s_active
                self._n_active = s_n
            self._hot_frac = float(np.count_nonzero(cells)) / self.cmp.ncells
        self._hot_cells = cells
        self._track_seg(k, cells)
        return self._active, self._n_active, self._hot_frac

    def _track_seg(self, k: int, cells: np.ndarray) -> None:
        seg = self._seg
        if not cells.any():
            if seg is not None:
                self._close_seg(k)
            return
        if seg is not None:
            if seg.first is cells:
                seg.k1 = k
                return
            inter = np.count_nonzero(seg.first & cells)
            union = np.count_nonzero(seg.first | cells)
            if union and inter / union >= float(self.p["hot_segment_jaccard"]):
                seg.union |= cells
                seg.k1 = k
                return
            self._close_seg(k)
        self._seg = _HotSeg(k0=k, first=cells, union=cells.copy(), k1=k)

    def _close_seg(self, k_end: int) -> None:
        seg = self._seg
        self._seg = None
        if seg is None:
            return
        u = seg.union
        ys, xs = np.nonzero(u)
        gh, gw = u.shape
        x0, x1, y0, y1 = int(xs.min()), int(xs.max()) + 1, int(ys.min()), int(ys.max()) + 1
        bbox = [round(x0 / gw, 4), round(y0 / gh, 4), round((x1 - x0) / gw, 4), round((y1 - y0) / gh, 4)]
        self.hot_segments.append({"k0": seg.k0, "k1": k_end, "frac": round(float(u.mean()), 4),
                                  "bbox": bbox, "cells": pack_cells(u)})

    # -- masked blocks
    @staticmethod
    def _same_place(cells: np.ndarray, blocks: list[Block]) -> Block | None:
        """The block with most cells in common with ``cells``, if they are half of the smaller of the two."""
        best = max(blocks, key=lambda b: int(np.count_nonzero(b.cells & cells)), default=None)
        if best is None or 2 * int(np.count_nonzero(best.cells & cells)) < min(int(np.count_nonzero(best.cells)),
                                                                             int(np.count_nonzero(cells))):
            return None
        return best

    def _block_px(self, cells: np.ndarray, box: tuple[int, int, int, int], ignored: np.ndarray | None) -> np.ndarray:
        """The px of ``box`` that are in ``cells`` and in no ignored region."""
        g = self.cmp.cell
        x0, y0, x1, y1 = box
        active = np.repeat(np.repeat(cells[y0 // g:y1 // g, x0 // g:x1 // g], g, axis=0), g, axis=1)
        if ignored is not None:
            active &= ~ignored[y0:y1, x0:x1]
        return active

    def _rest_cells(self, key: tuple[int, ...], busy: np.ndarray) -> np.ndarray:
        """The cells that blocks are made of while the webcams of the ignore_timeline spans ``key`` are on the
        screen. A webcam comes first: the blocks are those of the hot mask that the rest of the screen would have
        without it, so that no block has a cell of a webcam, what only the webcam keeps hot around itself is none
        (the mask spreads), and a text right next to it is one like any other.
        The region can be some px short of the picture. The cells next to a webcam that have a high duty are then
        its edge: they are left out too, and turn no block off. Not when the high duty goes on beyond them: a
        picture much larger than its region is what it is without the timeline, and a block with such cells is not
        compared."""
        cam, ring = self._span_cells(key)
        own = self.hot.state.reshape(cam.shape) & ~cam
        edge = busy & ring
        if edge.any():
            lab, _n = label8(busy & ~cam)
            edge &= ~np.isin(lab, lab[~ring & ~cam])
            own &= ~edge
        if (key, own.tobytes(), self.hot.version) != self._rest_key:
            self._rest_key = (key, own.tobytes(), self.hot.version)
            self._rest = self.hot._post(own) & self._hot_cells & ~cam
        return self._rest & ~edge if edge.any() else self._rest

    def _find_blocks(self, k: int) -> None:
        """Set ``blocks``: the components of the hot mask that have no cell of high duty at sample k (with a webcam
        of ignore_timeline on the screen, the components of ``_rest_cells``). The recurrence
        rule keeps them hot, and the ticker rule may keep some of their cells hot too (a clock in the text, a
        pointer that trembles next to it): those cells and ``block_tick_margin`` cells around them are left out of
        what the block compares, and a block with nothing left is none (a clock alone).
        A block keeps what is known about it while its cells mostly stay the same, and its backoff also when a
        layout cut ends it and the mask comes back in the same place (live captions under the slides)."""
        key, ignored, _active, _n = self._static(k)
        busy = self.hot.busy.reshape(self.cmp.gh, self.cmp.gw)
        stamp, of = self._hot_key, self._hot_cells
        if key:
            of = self._rest_cells(key, busy)
            stamp = (key, of.tobytes())
        if self._block_key != stamp:
            self._block_key = stamp
            g, q = self.cmp.cell, self._block_grid
            lab, n = label8(of)
            old, self._all_blocks = self._all_blocks, []
            for i in range(1, n + 1):
                own = lab == i
                ys, xs = np.nonzero(own)
                x0, y0, x1, y1 = int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1
                # out to the grid of the components too (cc_cell_px may be bigger than a cell): the px added stay out
                box = (x0 * g // q * q, y0 * g // q * q, -(-x1 * g // q) * q, -(-y1 * g // q) * q)
                b = Block(cells=own, box=box, active=self._block_px(own, box, ignored))
                same = self._same_place(own, old)
                if same is not None:
                    old.remove(same)
                    b.new_k, b.new_img, b.away_k, b.notes = same.new_k, same.new_img, same.away_k, same.notes
                    b.texts = same.texts
                    if same in self.blocks:
                        self.blocks[self.blocks.index(same)] = b
                else:
                    same = self._same_place(own, self._gone_blocks)
                    if same is not None:
                        self._gone_blocks.remove(same)
                if same is not None:
                    b.saved, b.new_ms = same.saved, same.new_ms
                self._all_blocks.append(b)
            self._gone_blocks = [b for b in self._gone_blocks + old
                                 if b.saved and self.ms(k) - b.new_ms <= self.block_calm_ms]
        tick = self.hot.ticker.reshape(self.cmp.gh, self.cmp.gw)
        near = _dilate8(tick, self.block_tick_margin) if tick.any() else None
        for b in self._all_blocks:
            out = None if near is None else b.cells & near
            if out is not None and not out.any():
                out = None
            if out is b.out or (out is not None and b.out is not None and np.array_equal(out, b.out)):
                continue
            # other px are compared from now on: the block is judged again, and keeps what it was waiting for
            b.out = out
            b.active = self._block_px(b.cells if out is None else b.cells & ~out, b.box, ignored)
            b.seen = b.verdict = None
        now = [b for b in self._all_blocks if not (b.cells & busy).any() and b.active.any()]
        for b in self.blocks:
            if b not in now:
                self._close_block(b)
        self.blocks = now

    def _letters_seen(self, g: np.ndarray, b: Block) -> bool:
        """Whether a kept screen shows what the block has in ``g`` where its letters are not those of the last kept
        frame. With other letters it does not. With another change it does (a ring elsewhere in the block), unless
        one of the two has a photo or a webcam in that place: the comparison may find no letters there (a short
        text against a wide picture), but a photo does not show a text or the empty place that a text left."""
        for scr in self.screens:
            if scr.n != self.prev_screen:
                cls = self.bcmp.classify(g, scr.gray, b, soft=True).cls
                if cls != LETTERS and (cls != OTHER or all(
                        self.bcmp.is_flat(img, *b.verdict.bbox) for img in (g, scr.gray))):
                    return True
        return False

    def _watch_blocks(self, k: int, g: np.ndarray) -> Decision | None:
        """Compare the masked blocks at sample k with the last kept frame and, when their letters are others, with
        the screens already kept. Letters that no frame shows and that stay for the settle time make a frame."""
        ready = None
        for b in self.blocks:
            self._judge_block(b, k, g)
            self._note_block(b, k)
            if b.new_k is not None:
                if self.ms(k) - b.new_ms > self.block_calm_ms:
                    b.saved = 0
                b.new_ms = self.ms(k)
                if ready is None and k - b.new_k >= self.settle_pairs and self._block_may_save(b, k):
                    ready = b
        if ready is None or self.pending is not None:
            return None                        # pending: the frame of the change around it will show the block too
        ready.saved += 1
        return self._commit(k, ready.new_k, "settled", g, k, change=ready.verdict)

    def _judge_block(self, b: Block, k: int, g: np.ndarray) -> None:
        """Compare a block at sample k with the last kept frame, if it changed since it was last looked at:
        ``verdict``, and since when it shows letters that no kept screen shows (``new_k``, ``new_img``; ``texts``
        has each such text since the last kept frame, for ``_end_frame``)."""
        x0, y0, x1, y1 = b.box
        now = g[y0:y1, x0:x1]
        if b.verdict is None or b.seen is None or bool(
                ((Comparator.absdiff(now, b.seen) > self.cmp.t_lo) & b.active).any()):
            b.seen = now.copy()
            b.verdict = self.bcmp.classify(g, self.ref, b)
            if b.verdict.cls != LETTERS or self._letters_seen(g, b):
                if b.new_k is not None:
                    b.texts.append((k, None, None))
                b.new_k = b.new_img = None
            elif b.new_img is None or self.bcmp.classify(g, b.new_img, b).cls == LETTERS:
                b.new_k, b.new_img = k, g.copy()
                # a copy: by the end of the frame the component of the mask may be another one, and other px of
                # it may be left out (a pointer that came). Nothing else of the block: no frame stays alive for it
                then = Block(cells=b.cells, box=b.box, active=b.active.copy(), verdict=b.verdict)
                b.texts.append((k, b.new_img, then))
            del b.texts[:-BLOCK_TEXTS]

    def _shows(self, img: np.ndarray, text: np.ndarray, then: Block) -> bool:
        """Whether image ``img`` shows the text that a block had in frame ``text``; ``then`` is the block as it was
        at that sample, with its letters against the last kept frame as verdict. Not when the two differ by
        letters anywhere in the block: another text, or the same lines with one more. When they differ by
        something else (a ring, a bar that was in the same component of the mask and looks different now), the
        place of those letters decides: the image shows the text if it looks the same there, and does not if it
        has a photo or another page in that place."""
        cls = self.bcmp.classify(img, text, then, soft=True).cls
        if cls != OTHER:
            return cls != LETTERS
        q, (lx0, ly0, lx1, ly1), (bx0, by0, bx1, by1) = self._block_grid, then.verdict.bbox, then.box
        x0, y0 = max(bx0, lx0 // q * q), max(by0, ly0 // q * q)        # on the grid of the block, as its own box is
        x1, y1 = min(bx1, -(-lx1 // q) * q), min(by1, -(-ly1 // q) * q)
        active = np.zeros((y1 - y0, x1 - x0), bool)
        active[ly0 - y0:ly1 - y0, lx0 - x0:lx1 - x0] = then.active[ly0 - by0:ly1 - by0, lx0 - bx0:lx1 - bx0]
        letters = Block(cells=then.cells, box=(x0, y0, x1, y1), active=active)
        return self.bcmp.classify(img, text, letters, soft=True).cls in (SAME, HIGHLIGHT)

    def _block_may_save(self, b: Block, k: int) -> bool:
        """After ``block_burst`` frames in a row, a block whose text never stops (a log, captions) has to wait, like
        motion, but without its limit: 4 s after the last kept frame, then 8, 16... up to block_max_interval_s."""
        more = b.saved - self.block_burst
        return more < 0 or self.ms(k) - self.ms(self.last_c) >= min(self.mi_ms * 2 ** min(more, 16), self.block_max_ms)

    def _note_block(self, b: Block, k: int) -> None:
        """Remember that at sample k the block did not look as in the last kept frame: the same text on another
        background, or letters that no kept frame shows. Letters that a kept frame shows are no news (the name of
        who speaks, which comes and goes; a text that is back at an earlier version). Nor is anything while a
        change around the block is pending: the screen is not the one of the last kept frame then, and either it
        gets a frame of its own, which shows the block too, or it goes back."""
        v = b.verdict
        if self.pending is not None or (v.cls == LETTERS and b.new_k is None):
            b.away_k = None
            return
        first = k
        if v.cls == LETTERS:
            if b.away_k is None:
                b.away_k = k
            if k - b.away_k < self.settle_pairs:
                return                         # a passing state, as short as the ones the settle rule lets go
            first = b.away_k
        else:
            b.away_k = None
            if v.cls != HIGHLIGHT:
                return
        x0, y0, x1, y1 = v.bbox
        runs = b.notes.setdefault(v.cls, [])
        if not runs or runs[-1][1] < k - 1:    # it was not so at the sample before: another run
            runs.append([first, k, x0, y0, x1, y1])
        old = runs[-1]
        runs[-1] = [old[0], k, min(old[2], x0), min(old[3], y0), max(old[4], x1), max(old[5], y1)]

    def _close_block(self, b: Block) -> None:
        """Leave the notes of a block with the last kept frame, which turns them into entries of ``masked_blocks``
        when it ends (``_end_frame``), and forget everything that was relative to that frame."""
        if b.notes:
            self._frame_notes.append((b.notes, b.texts))
        b.seen = b.verdict = b.new_k = b.new_img = b.away_k = None
        b.notes, b.texts = {}, []

    def _end_frame(self, end: int, img: np.ndarray | None = None) -> None:
        """Turn the notes that the blocks left with the last kept frame into its entries of ``masked_blocks``. The
        frame ends at sample ``end`` (exclusive), where the next one starts. That is before the sample that commits
        the next frame, and it can be before the one at which a block was closed (the mask went away while a change
        around it was pending). So the notes are cut here, where the end is known, and run by run: a run counts
        when it stayed for the settle time before ``end`` (more samples than ``settle_pairs``), and an entry ends
        after the last sample of the last run that counts. That holds for letters and for the same text on another
        background alike: a highlight that does not stay for the settle time is as short as the states that the
        settle rule lets go, and on 29 recordings 14 of the 18 entries that this takes out were no selection of text
        (a pointer or a hover effect, icons, a control bar, a timer, a folder; ``tests/data/calibration.md``,
        section 10). A pending change that reverts ends no frame, and cuts nothing.

        ``img`` is the image that the next frame shows: its own, or the one of the kept screen that it is (a
        revisit has none of its own). Letters that it shows are no text that no image shows: a block that was
        waiting for its turn (a text that never stops, then stops) left them noted. The samples at which the block
        showed them go, also where they had come and gone before (``Block.texts``), and a run of letters counts
        when more samples than the settle time are left of it. Each text is looked for in the block as it was when
        it showed that text (``_shows``): the notes of a component of the mask that split are with one of its
        parts, and a ring or a bar that the block held may look different in the next image."""
        closed, self._frame_notes = self._frame_notes, []
        for notes, texts in closed:
            # the samples, from .. to before .., at which the block showed a text that the next image shows
            shown = [(k0, texts[i + 1][0] if i + 1 < len(texts) else end) for i, (k0, text, then) in enumerate(texts)
                     if img is not None and text is not None and LETTERS in notes and self._shows(img, text, then)]
            runs, letters = [], False
            for cls, of_cls in notes.items():
                for r in of_cls:
                    ks = [k for k in range(r[0], min(r[1] + 1, end))
                          if cls != LETTERS or not any(k0 <= k < k1 for k0, k1 in shown)]
                    if len(ks) > self.settle_pairs:
                        runs.append([ks[0], ks[-1] + 1, *r[2:]])
                        letters = letters or cls == LETTERS
            if not runs or not self.decisions:
                continue
            k0, k1, x0, y0, x1, y1 = zip(*runs)
            rec = {"n": len(self.decisions), "k0": min(k0), "k1": max(k1),
                   "box": (min(x0), min(y0), max(x1), max(y1)), "cls": LETTERS if letters else HIGHLIGHT}
            for r in self.masked_blocks:       # the same place again, in the same frame: one entry
                (a0, b0, a1, b1), (x0, y0, x1, y1) = r["box"], rec["box"]
                inter = max(0, min(a1, x1) - max(a0, x0)) * max(0, min(b1, y1) - max(b0, y0))
                if r["n"] == rec["n"] and 2 * inter >= min((a1 - a0) * (b1 - b0), (x1 - x0) * (y1 - y0)):
                    r.update(k0=min(r["k0"], rec["k0"]), k1=max(r["k1"], rec["k1"]),
                             box=(min(a0, x0), min(b0, y0), max(a1, x1), max(b1, y1)),
                             cls=LETTERS if LETTERS in (r["cls"], rec["cls"]) else HIGHLIGHT)
                    break
            else:
                self.masked_blocks.append(rec)

    def _track_camera(self, k: int, hot_frac: float) -> None:
        if hot_frac >= self.cam_hot:
            if self.camera_spans and self.camera_spans[-1][1] == k:
                self.camera_spans[-1][1] = k + 1
            else:
                self.camera_spans.append([k, k + 1])

    def _process(self, k: int) -> list[Decision]:
        active, n_active, hot_frac = self._masks(k)
        if self.blocks_on:
            self._find_blocks(k)
        self.hot_fracs.append(hot_frac)
        self._track_camera(k, hot_frac)
        g = self.gray(k)
        cmp = self.cmp
        ref0 = self.ref                        # the reference before any commit at this sample
        P = cmp.classify(g, self.gray(k - 1), active, n_active) if k > 0 else None
        R = FULL_CHANGE if self.ref is None else cmp.classify(g, self.ref, active, n_active)
        self._recent[k] = R
        self._recent.pop(k - self.settle_pairs - 4, None)
        event = ""
        if R.cls != CHANGE:
            if self.pending is not None:
                event = "revert"
            self.pending = None
        elif self.pending is None:
            self.pending = k
            self.pending_px = R.px if self.ref is not None else self.cmp.npx
            self.s0 = k
            self.s0_img = g.copy()
            self.stable = 0
            event = "pending"
        out: list[Decision] = []
        W = None
        if self.pending is not None and k > self.pending:
            # a change at most settle_noise_rel of the pending change (and <= the scatter budget)
            # does not break the settle: UI flicker next to a big change (a dialog closing)
            tol = min(self.noise_rel * self.pending_px, self.cmp.scatter_px)
            quiet = P is not None and (P.cls != CHANGE or P.px <= tol)
            if quiet and k - self.s0 >= 2:
                W = cmp.classify(g, self.s0_img, active, n_active, strict=True)
                quiet = W.cls != CHANGE or W.px <= tol
            if quiet:
                self.stable = k - self.s0
            else:
                self.s0 = k
                self.s0_img = g.copy()
                self.stable = 0
            if self.stable >= self.settle_pairs:
                out.append(self._commit(k, self.pending, "settled", g, k))
                self.level = 0
            else:
                since_pending = self.ms(k) - self.ms(self.pending)
                # counted from the last frame that no masked block made: a block's frame in between would
                # put off the frame of a change around it, and what that change shows meanwhile would be lost
                since_last = self.ms(k) - self.ms(self.last_mc)
                interval = min(self.mi_ms * (2 ** self.level), self.mmax_ms)
                if since_pending >= self.wait_ms and since_last >= interval:
                    out.append(self._commit(k, self.pending, "motion", g, k))
                    self.level = min(self.level + 1, 16)
        if not out and self.ref is not None and hot_frac >= self.cam_hot \
                and self.ms(k) - self.ms(self.last_c) >= self.hb_ms:
            _key, _ignored, s_active, s_n = self._static(k)
            hb = cmp.classify(g, self.ref, s_active, s_n)
            if hb.cls == CHANGE and hb.frac >= self.hb_min:
                start = self.pending if self.pending is not None else k
                out.append(self._commit(k, start, "heartbeat", g, k, change=hb, full=True))
        if out:
            self.last_mc = self.last_c
        kinds = [f"commit_{d.kind}" for d in out]
        if not out and self.ref is not None and self.blocks:
            d = self._watch_blocks(k, g)
            if any(b.new_k == k for b in self.blocks):
                kinds.append("block_new")
            if d is not None:
                out.append(d)
                kinds.append("commit_block")
        if k in self.watch:
            blocks = [] if ref0 is None else [(b.box, self.bcmp.classify(g, ref0, b)) for b in self.blocks]
            outs = [] if ref0 is None else [b.out for b in self.blocks if b.out is not None]
            self.inspect[k] = {"P": P, "R": R, "W": W, "active": None if active is None else active.copy(),
                               "n_active": n_active, "cur": g.copy(),
                               "prev": self.gray(k - 1).copy() if k > 0 else None,
                               "ref": None if ref0 is None else ref0.copy(), "hot_frac": hot_frac,
                               "hot_pairs": self.hot.last_n_pairs if self.windowed else 0, "blocks": blocks,
                               "left_out": np.logical_or.reduce(outs) if outs else None}   # cells, for explain.py
        if self.record_rows:
            e, cut = self.hot.pair_info(k) if self.windowed else (0.0, False)
            row = [k, self.ms(k), e, int(cut), int(e <= self.local_max), int(e <= self.small_max),
                   hot_frac, n_active / cmp.npx,
                   "" if P is None else P.cls, 0 if P is None else P.px, 0 if P is None else P.blobs,
                   R.cls, R.px, R.blobs, R.frac, self._bbox_frac(R.bbox) if R.bbox else None,
                   "pending" if self.pending is not None else "idle", self.stable, event, "",
                   0 if P is None else P.weak, R.weak]
            row[18] = ";".join(([event] if event else []) + kinds)
            self.rows.append(row)
        return out

    def _bbox_frac(self, bbox: tuple[int, int, int, int]) -> tuple[float, float, float, float]:
        x0, y0, x1, y1 = bbox
        return (round(x0 / self.aw, 4), round(y0 / self.ah, 4), round((x1 - x0) / self.aw, 4), round((y1 - y0) / self.ah, 4))

    def _commit(self, c: int, start: int, kind: str, img: np.ndarray, k: int,
                change: Classified | None = None, full: bool = False) -> Decision:
        n = len(self.decisions) + 1
        if full:
            _key, _ignored, active, n_active = self._static(c)
        else:
            active, n_active = self._active, self._n_active
        if n == 1:
            kind, start = "first", 0
            frac, bbox, blobs = 1.0, (0.0, 0.0, 1.0, 1.0), 0
        else:
            ch = change if change is not None else self._recent.get(c, FULL_CHANGE)
            frac = round(float(ch.frac), 4)
            bbox = self._bbox_frac(ch.bbox) if ch.bbox else (0.0, 0.0, 1.0, 1.0)
            blobs = int(ch.blobs)
        same_as, shown = None, img
        tc = self.ms(c)
        # a masked block has letters that no kept screen shows, and this image still has them: no kept screen is
        # this one. A frame of the state machine comes before the blocks of its sample are looked at, so they
        # are judged on this image first: letters that came or went with this very sample count as they are now
        if self.ref is not None and c == k and (change is None or full):
            for b in self.blocks:
                self._judge_block(b, k, img)
        new = any(b.new_k is not None and self.bcmp.classify(img, b.new_img, b, soft=True).cls != LETTERS
                  for b in self.blocks)
        if self.revisit and n > 1 and n_active >= self.revisit_min_active and not new:
            for scr in self.screens:
                if scr.n == self.prev_screen or tc - scr.t_ms > self.revisit_ms:
                    continue
                # the mask hides the text of a masked block: with other letters there, it is another screen
                if self.cmp.classify(img, scr.gray, active, n_active).cls != CHANGE and not any(
                        self.bcmp.classify(img, scr.gray, b, either=True, soft=True).cls == LETTERS
                        for b in self.blocks):
                    same_as, shown = scr.n, scr.gray       # what a block that is not compared has there may differ
                    break
        for b in self.blocks:
            self._close_block(b)
        self._end_frame(start, shown)
        hot_frac = self.hot_fracs[c] if c < len(self.hot_fracs) else 0.0
        d = Decision(n=n, sample=c, start_sample=start, kind=kind, same_as=same_as, frac=frac,
                     bbox=tuple(float(v) for v in bbox), blobs=blobs, hot_frac=round(hot_frac, 4), committed_at=k)
        self.decisions.append(d)
        self.frame_tags[c] = f"F{n:04d}" + (f"=F{same_as:04d}" if same_as else "")
        if self._hot_cells.any():              # every commit captures the sample that it decides: its mask
            self.hot_at[c] = pack_cells(self._hot_cells)
        if same_as is not None:
            for i, scr in enumerate(self.screens):
                if scr.n == same_as:
                    scr.t_ms = tc
                    self.screens.insert(0, self.screens.pop(i))
                    break
            self.prev_screen = same_as
        else:
            self.screens.insert(0, _Screen(n=n, gray=img.copy(), t_ms=tc))
            del self.screens[self.revisit_n:]
            self.prev_screen = n
        self.ref = img.copy()
        self.last_c = c
        self.pending = None
        self.stable = 0
        return d

    # -- reporting helpers
    def hot_segments_s(self, range_start_ms: int, range_end_ms: int) -> list[dict]:
        out = []
        for s in self.hot_segments:
            start = range_start_ms + self.ms(s["k0"])
            end = min(range_end_ms, range_start_ms + self.ms(s["k1"]))
            if end <= start:
                end = min(range_end_ms, start + 1)
            out.append({"start": round(start / 1000.0, 3), "end": round(end / 1000.0, 3), "frac": s["frac"],
                        "bbox": s["bbox"], "cells": s["cells"]})
        return out

    def masked_blocks_s(self, range_start_ms: int, range_end_ms: int, records: list[dict] | None = None) -> list[dict]:
        """``masked_blocks`` (or ``records`` in their place: the ones of a merged list, va/union.py) in seconds of
        the video and fractions of the frame. An entry that starts where the range ends would have no length and is
        left out: one of the last sample alone, when the time of that sample, rounded to ms, is the end of the
        range. ``_end_frame`` makes none that short; the check keeps what the contract asks for (start < end)
        whatever the entries are."""
        return [{"n": r["n"], "start": round((range_start_ms + self.ms(r["k0"])) / 1000.0, 3),
                 "end": round(min(range_end_ms, range_start_ms + self.ms(r["k1"])) / 1000.0, 3),
                 "bbox": list(self._bbox_frac(r["box"])),
                 "observed": "content" if r["cls"] == LETTERS else "highlight"}
                for r in (self.masked_blocks if records is None else records)
                if range_start_ms + self.ms(r["k0"]) < range_end_ms]


# --- density warnings and suggested ignore regions (section 3.5) --------------------------------

def density_report(captured_ms: list[int], range_ms: tuple[int, int], window_ms: int = 60000) -> dict:
    """frames/min over the range and the busiest window of ``window_ms`` (by captured time)."""
    r0, r1 = range_ms
    dur_min = max(r1 - r0, 1) / 60000.0
    n = len(captured_ms)
    best, best_t = 0, r0
    j = 0
    for i, t in enumerate(captured_ms):
        while j < n and captured_ms[j] < t + window_ms:
            j += 1
        if j - i > best:
            best, best_t = j - i, t
    return {"frames_per_min": round(n / dur_min, 1), "max_per_min": int(best),
            "max_window": [round(best_t / 1000.0, 3), round(max(best_t + 1, min(best_t + window_ms, r1)) / 1000.0, 3)]}


def _iou(a: list[float], b: list[float]) -> float:
    ax1, ay1, bx1, by1 = a[0] + a[2], a[1] + a[3], b[0] + b[2], b[1] + b[3]
    iw = max(0.0, min(ax1, bx1) - max(a[0], b[0]))
    ih = max(0.0, min(ay1, by1) - max(a[1], b[1]))
    inter = iw * ih
    union = a[2] * a[3] + b[2] * b[3] - inter
    return inter / union if union > 0 else 0.0


def suggest_ignore(bboxes: list[list[float] | None], n_frames: int, p: dict, cell: tuple[float, float]) -> list[dict]:
    """Cluster small change bboxes (area <= suggest_max_area) greedily in frame order (IoU vs the
    cluster's union >= suggest_iou). A cluster explaining >= suggest_min_share of the frames and
    >= suggest_min_frames frames becomes a region: union bbox + 1 cell, rounded to 2 decimals."""
    max_area = float(p["suggest_max_area"])
    clusters: list[dict] = []
    for b in bboxes:
        if not b or b[2] <= 0 or b[3] <= 0 or b[2] * b[3] > max_area:
            continue
        for cl in clusters:
            if _iou(cl["u"], b) >= float(p["suggest_iou"]):
                u = cl["u"]
                x0, y0 = min(u[0], b[0]), min(u[1], b[1])
                x1, y1 = max(u[0] + u[2], b[0] + b[2]), max(u[1] + u[3], b[1] + b[3])
                if (x1 - x0) * (y1 - y0) <= max_area:
                    cl["u"] = [x0, y0, x1 - x0, y1 - y0]
                cl["n"] += 1
                break
        else:
            clusters.append({"u": list(b), "n": 1})
    out = []
    if n_frames <= 0:
        return out
    cw, chh = cell
    for cl in clusters:
        share = cl["n"] / n_frames
        if cl["n"] >= int(p["suggest_min_frames"]) and share >= float(p["suggest_min_share"]):
            x, y, w, h = cl["u"]
            x0, y0 = max(0.0, x - cw), max(0.0, y - chh)
            x1, y1 = min(1.0, x + w + cw), min(1.0, y + h + chh)
            x0r, y0r = math.floor(x0 * 100) / 100, math.floor(y0 * 100) / 100
            x1r, y1r = min(1.0, math.ceil(x1 * 100) / 100), min(1.0, math.ceil(y1 * 100) / 100)
            out.append({"region": [round(x0r, 2), round(y0r, 2), round(x1r - x0r, 2), round(y1r - y0r, 2)],
                        "explains": round(share, 2)})
    out.sort(key=lambda s: -s["explains"])
    return out


def match_events(frames: list[tuple[float, float]], truth: list[float], tol: float) -> dict:
    """Match truth event times to frames given as (start, captured_at) seconds. A truth time t is
    found when some frame has |start - t| <= tol or |captured_at - t| <= tol (each frame matches
    at most one truth time, greedily in time order). Returns found/missed/extra and recall."""
    used: set[int] = set()
    found, missed = [], []
    for t in sorted(truth):
        best, best_d = None, None
        for i, (s0, c) in enumerate(frames):
            if i in used:
                continue
            dd = min(abs(s0 - t), abs(c - t))
            if dd <= tol + 1e-9 and (best_d is None or dd < best_d):
                best, best_d = i, dd
        if best is None:
            missed.append(t)
        else:
            used.add(best)
            found.append((t, frames[best][1]))
    extra = [frames[i][1] for i in range(len(frames)) if i not in used]
    return {"found": found, "missed": missed, "extra": extra, "recall": (len(found) / len(truth)) if truth else 1.0}
