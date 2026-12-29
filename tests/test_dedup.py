"""Unit tests for va.dedup (pure numpy, no ffmpeg): classify paths, the cursor predicate,
components, pair activity, hot mask windows/hysteresis/cuts, the state machine (settle, motion
backoff, revert, revisit, heartbeat, final), the masked blocks of text, params, density and suggestions."""
import json
from functools import lru_cache

import numpy as np
import pytest

from synth import pixel_text
from va import DEDUP_DEFAULTS, OUTPUT_DEFAULTS, SENSITIVITY_PRESETS
from va.dedup import (CHANGE, CURSOR, HIGHLIGHT, LETTERS, OTHER, SAME, Analyzer, Block, BlockComparator, Comparator,
                      HotTracker, density_report, effective_frame_params, frame_params_for_output, label8,
                      match_events, pack_cells, static_mask_from_regions, suggest_ignore, unpack_cells)
from va.frame_params import stored_frame_params

AW, AH = 640, 360
P = effective_frame_params({})


# --- helpers -------------------------------------------------------------------------------

def screen(seed=1, bg=235):
    """A static 'document' screen: light background with rows of dark text-like dashes."""
    rng = np.random.default_rng(seed)
    g = np.full((AH, AW), bg, np.uint8)
    for y in range(30, AH - 30, 14):
        x = 40
        while x < AW - 80:
            w = int(rng.integers(6, 30))
            g[y:y + 6, x:x + w] = 40
            x += w + int(rng.integers(3, 8))
    return g


def pointer(g, x, y, v=0):
    """Arrow-like pointer, 7x11 px (cursor-sized at 640x360), of gray level ``v``."""
    out = g.copy()
    for i in range(11):
        out[y + i, x:x + max(1, min(7, i // 1 - 2) if i > 2 else 1)] = v
    out[y:y + 11, x] = v
    return out


def block(g, x, y, w, h, v=0):
    out = g.copy()
    out[y:y + h, x:x + w] = v
    return out


def run(frames, params=None, **kw):
    an = Analyzer(params if params is not None else P, (AW, AH), **kw)
    for f in frames:
        an.push(f)
    an.finish()
    return an


def kinds(an):
    return [(d.sample, d.kind, d.same_as) for d in an.decisions]


# --- label8 ----------------------------------------------------------------------------------

def _bfs_label(mask):
    h, w = mask.shape
    lab = np.zeros((h, w), np.int32)
    n = 0
    for y in range(h):
        for x in range(w):
            if mask[y, x] and not lab[y, x]:
                n += 1
                stack = [(y, x)]
                lab[y, x] = n
                while stack:
                    cy, cx = stack.pop()
                    for dy in (-1, 0, 1):
                        for dx in (-1, 0, 1):
                            ny, nx = cy + dy, cx + dx
                            if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not lab[ny, nx]:
                                lab[ny, nx] = n
                                stack.append((ny, nx))
    return lab, n


@pytest.mark.parametrize("seed,density", [(0, 0.1), (1, 0.3), (2, 0.5), (3, 0.02)])
def test_label8_matches_bfs(seed, density):
    rng = np.random.default_rng(seed)
    m = rng.random((45, 80)) < density
    lab, n = label8(m)
    ref, rn = _bfs_label(m)
    assert n == rn
    # same partition, labels numbered by first appearance in row-major order
    assert np.array_equal(lab > 0, m)
    assert np.array_equal(lab, ref)


def test_label8_long_snake_and_empty():
    m = np.zeros((20, 60), bool)
    m[1, 1:59] = True
    m[1:19, 58] = True
    m[18, 1:59] = True
    lab, n = label8(m)
    assert n == 1 and (lab[m] == 1).all()
    assert label8(np.zeros((5, 5), bool))[1] == 0


# --- cursor predicate and classify -------------------------------------------------------------

def test_cursor_box_sizes():
    c = Comparator(P, AW, AH)
    assert (c.cw, c.ch) == (12, 18)          # spec 3.2: ceil(0.030*360)+1, ceil(0.045*360)+1
    assert c.budget == pytest.approx(0.6 * 12 * 18)


@pytest.mark.parametrize("w,h,px,expected,strict_expected", [
    (7, 11, 40, True, True),      # pointer
    (2, 16, 20, True, True),      # I-beam / caret
    (12, 18, 120, True, True),    # box limit
    (22, 12, 120, True, False),   # old+new pointer merged horizontally (pointer tall)
    (22, 6, 60, False, False),    # a text line fragment: not pointer tall
    (12, 34, 150, True, True),    # merged vertically
    (18, 26, 200, True, False),   # merged diagonally
    (30, 18, 150, False, False),  # too wide
    (12, 18, 300, False, False),  # too many px for the budget
])
def test_cursor_predicate_table(w, h, px, expected, strict_expected):
    c = Comparator(P, AW, AH)
    a = lambda v: np.array([v])  # noqa: E731
    assert bool(c.cursor_like(a(w), a(h), a(px))[0]) is expected
    assert bool(c.cursor_like(a(w), a(h), a(px), strict=True)[0]) is strict_expected


def test_classify_same_noise_cursor_change():
    c = Comparator(P, AW, AH)
    g = screen()
    assert c.classify(g, g).cls == SAME
    # weak-only speckle (diff 20 < t_hi): noise -> same
    n = g.copy()
    n[100:102, 100:102] = np.clip(n[100:102, 100:102].astype(int) + 20, 0, 255)
    assert c.classify(n, g).cls == SAME
    # pointer moved: two pointer blobs -> cursor
    a, b = pointer(g, 200, 100), pointer(g, 300, 200)
    r = c.classify(b, a)
    assert r.cls == CURSOR and r.blobs == 2
    # a dark word appears on the background (40x6 px, strong change) -> change
    w = block(g, 300, 320, 40, 6, 0)
    r = c.classify(w, g)
    assert r.cls == CHANGE and not r.fast and r.bbox == (300, 320, 340, 326)
    # a soft, weak-only change of that size on the blank margin is noise
    assert c.classify(block(g, 0, 2, 38, 6, 255), g).cls == SAME
    assert c.classify(block(g, 0, 2, 38, 6, 0), g).cls == CHANGE
    # big change -> fast path
    r = c.classify(screen(seed=9), g)
    assert r.cls == CHANGE and r.fast and r.frac > 0.05


def test_classify_scatter_rule_and_strict():
    c = Comparator(P, AW, AH)
    g = np.full((AH, AW), 235, np.uint8)
    s = g.copy()
    for i in range(5):                      # 5 tiny strong blobs far apart, 16 px each
        s[20 + i * 60:24 + i * 60, 20 + i * 100:24 + i * 100] = 0
    r = c.classify(s, g)
    assert r.blobs == 5 and r.cls == CURSOR            # <= 6 blobs, total px <= 2 x budget
    assert c.classify(s, g, strict=True).cls == CHANGE  # strict: no scatter allowance
    t = s.copy()
    for i in range(3):                      # 8 blobs: over the scatter limit
        t[300:304, 400 + i * 60:404 + i * 60] = 0
    assert c.classify(t, g).cls == CHANGE


def test_classify_soft_low_contrast_blob_is_noise():
    c = Comparator(P, AW, AH)
    g = np.full((AH, AW), 200, np.uint8)
    s = g.copy()
    s[100:130, 100:130] = 225               # 900 px, all weak (diff 25), no strong px
    s[110, 110] = 255                       # 1 strong px only: below the 10% strong ratio
    assert c.classify(s, g).cls == SAME


def test_classify_respects_active_mask():
    c = Comparator(P, AW, AH)
    g = screen()
    w = block(g, 300, 300, 60, 10, 255)
    active = np.ones((AH, AW), bool)
    active[290:320, 290:370] = False
    assert c.classify(w, g, active).cls == SAME
    assert c.classify(w, g, np.zeros((AH, AW), bool)).cls == SAME


# --- pair activity and small activity ------------------------------------------------------------

def test_pair_cells_drops_cursor_and_flags_local():
    c = Comparator(P, AW, AH)
    g = screen()
    cells, e, local, counts, cur = c.pair_cells(pointer(g, 300, 152), g)
    assert e == 0.0 and not cells.any() and cur.any()   # the pointer only shows up as cursor cells
    w = block(g, 96, 96, 64, 32, 255)                # aligned to the 8-px cells: 8 x 4 cells
    cells, e, local, counts, cur = c.pair_cells(w, g)
    assert cells.sum() == 8 * 4 and np.array_equal(local, cells) and e == pytest.approx(32 / 3600)
    big = c.pair_cells(screen(seed=5), g)
    assert big[1] > 0.25 and not big[2].any()     # e > local_max: no local cells


def test_small_activity_thin_ring_vs_dense_area():
    c = Comparator(P, AW, AH)
    ring = np.zeros((45, 80), bool)
    ring[2, 2:60] = ring[30, 2:60] = True
    ring[2:31, 2] = ring[2:31, 59] = True          # thin outline: 172 cells (4.8% of the cells)
    counts = np.where(ring, 10, 0).astype(np.int32)
    assert c.small_activity(ring, counts).sum() == ring.sum()
    dense = np.zeros((45, 80), bool)
    dense[5:20, 5:20] = True                       # 225 dense cells (6.25%)
    assert not c.small_activity(dense, np.where(dense, 10, 0).astype(np.int32)).any()
    tiny = np.zeros((45, 80), bool)
    tiny[40:42, 70:74] = True
    assert c.small_activity(tiny, np.where(tiny, 10, 0).astype(np.int32)).sum() == 8


# --- hot tracker --------------------------------------------------------------------------------

def _tracker(p=None):
    p = p or P
    c = Comparator(p, AW, AH)
    return HotTracker(p, c, 2.0), c


def stream(t, pairs):
    """Feed pairs 1..n (cells, e, local, small) and query the masks in streaming order, as the
    Analyzer does (mask_for(k) once pairs up to k+H are final). Returns {k: mask}."""
    masks, k = {}, 0
    for p, (cells, e, local, small) in enumerate(pairs, start=1):
        t.add_pair(p, cells, e, local, small)
        while k + t.H <= t.finalized:
            masks[k] = t.mask_for(k).copy()
            k += 1
    t.flush()
    while k <= len(pairs):
        masks[k] = t.mask_for(k).copy()
        k += 1
    return masks


def test_hot_tracker_duty_on_and_release_with_hysteresis():
    t, c = _tracker()
    cell = np.zeros((45, 80), bool)
    cell[10, 10] = True
    z = np.zeros_like(cell)
    # active in every pair for pairs 1..80, then quiet
    pairs = [(cell, 0.0003, cell, z) if p <= 80 else (z, 0.0, z, z) for p in range(1, 200)]
    m = stream(t, pairs)
    assert m[0][10, 10] and m[40][10, 10]   # centered window: on from the start
    assert m[85][10, 10]                    # duty 0.46 < on (0.5) but >= keep (0.3): still on
    assert not m[150][10, 10]
    assert m[40][9, 9] and m[40][11, 11]    # dilated by one cell


def test_hot_tracker_window_split_at_cut_and_min_pairs():
    t, c = _tracker()
    cell = np.zeros((45, 80), bool)
    cell[5, 5] = True
    z = np.zeros_like(cell)
    full = np.ones_like(cell)
    pairs = [(cell, 0.0003, cell, z) if p <= 79 else (full, 0.95, z, z) if p == 80 else (z, 0.0, z, z)
             for p in range(1, 161)]                # layout change at pair 80, then calm -> cut
    m = stream(t, pairs)
    assert 80 in t.cuts
    assert m[70][5, 5]
    assert not any(m[k][5, 5] for k in range(80, 161))   # no leak into the new layout


def test_hot_tracker_cut_needs_calm_within_lookahead():
    p = effective_frame_params({"cut_calm_pairs": 4})
    t, c = _tracker(p)
    z = np.zeros((45, 80), bool)
    full = np.ones_like(z)
    es = [0.0] * 10 + [0.9, 0.4, 0.3, 0.1] + [0.0] * 10 + [0.9] + [0.4] * 10
    stream(t, [(full if e > 0.2 else z, e, z, z) for e in es])
    assert t.cuts == [11]                         # calm 3 pairs later; the last big pair never calms


def test_hot_tracker_recurrence_criterion():
    t, c = _tracker()
    cell = np.zeros((45, 80), bool)
    cell[20, 40] = True
    z = np.zeros_like(cell)
    pairs = [(cell, 0.0003, z, cell) if p % 6 == 0 else (z, 0.0, z, z) for p in range(1, 241)]
    m = stream(t, pairs)                          # one small hit every 3 s = 20/min
    assert m[120][20, 40]
    t2, _ = _tracker()
    m2 = stream(t2, [(cell, 0.0003, z, cell) if p % 30 == 0 else (z, 0.0, z, z) for p in range(1, 241)])
    assert not m2[120][20, 40]                    # 4/min: below the on threshold (8/min)


# --- analyzer: state machine ----------------------------------------------------------------------

def test_static_video_gives_one_first_frame():
    g = screen()
    an = run([g] * 40)
    assert kinds(an) == [(2, "first", None)] and an.decisions[0].start_sample == 0


def test_settled_change_and_capture_time():
    a, b = screen(1), screen(1)
    b = block(b, 100, 100, 200, 40, 255)
    an = run([a] * 20 + [b] * 20)
    # detected at 20, stable for 1 s (2 pairs), captured at the end of the stable run
    assert kinds(an) == [(2, "first", None), (22, "settled", None)]
    assert an.decisions[1].start_sample == 20


def test_fade_in_first_frame_captures_first_stable_sample():
    final = screen(3)
    frames = [(final.astype(np.float32) * f).astype(np.uint8) for f in (0.2, 0.4, 0.6, 0.8)] + [final] * 20
    an = run(frames)
    d = an.decisions[0]
    assert d.kind == "first" and d.start_sample == 0 and d.sample == 6   # after the fade-in


def test_transient_flash_is_ignored():
    a = screen(2)
    tip = block(a, 300, 200, 120, 30, 255)
    an = run([a] * 10 + [tip] + [a] * 10)
    assert kinds(an) == [(2, "first", None)]


def test_cursor_wandering_is_ignored():
    a = screen(4)
    frames = [pointer(a, 50 + 13 * i, 60 + 7 * i) for i in range(40)]
    assert kinds(run(frames)) == [(2, "first", None)]


def _scroll(seconds, base):
    frames = [base] * 4
    for i in range(int(seconds * 2)):
        frames.append(np.roll(base, -3 * (i + 1), axis=0))
    return frames + [frames[-1]] * 10


def test_scroll_gives_motion_frames_with_backoff():
    an = run(_scroll(40, screen(5)))              # 40 s scroll: duty_all stays below 0.85
    motion = [d.sample for d in an.decisions if d.kind == "motion"]
    assert len(motion) == 3
    assert list(np.diff(motion) / 2.0) == [8.0, 16.0]   # 4 -> 8 -> 16 s spacing
    assert an.decisions[-1].kind == "settled" and an.decisions[-1].sample == 83 + 2   # last scroll frame + 1 s


def test_motion_backoff_caps_at_max_interval():
    p = effective_frame_params({"hot_mode": "off"})
    an = run(_scroll(120, screen(5)), p)
    motion = [d.sample for d in an.decisions if d.kind == "motion"]
    gaps = list(np.diff(motion) / 2.0)
    assert gaps[:4] == [8.0, 16.0, 30.0, 30.0]


def test_long_continuous_change_counts_as_video():
    an = run(_scroll(90, screen(5)))              # continuous for 90 s: duty_all >= 0.85 -> hot
    assert max(an.hot_fracs) > 0.5 and an.camera_spans


def test_typing_does_not_settle_until_it_stops():
    g = np.full((AH, AW), 235, np.uint8)
    g[100:120, 50:52] = 0
    frames = [g] * 6
    text = g.copy()
    for i in range(30):                            # 5 glyphs per second next to a tall caret
        text = text.copy()
        x = 60 + i * 9
        text[104:112, x:x + 6] = 30
        f = text.copy()
        f[100:120, x + 8:x + 10] = 0
        frames.append(f)
    frames += [frames[-1]] * 12
    an = run(frames)
    settled = [d.sample for d in an.decisions if d.kind == "settled"]
    assert settled == [36]                        # only after typing stops (sample 36)
    assert len(an.decisions) <= 4


def test_revisit_reuses_the_original_frame():
    a = screen(6)
    b = block(a, 100, 80, 300, 150, 255)
    an = run([a] * 10 + [b] * 10 + [a] * 10)
    assert kinds(an) == [(2, "first", None), (12, "settled", None), (22, "settled", 1)]
    no = run([a] * 10 + [b] * 10 + [a] * 10, effective_frame_params({"revisit": False}))
    assert kinds(no)[-1] == (22, "settled", None)


def test_pending_change_at_eof_is_committed_as_final():
    a = screen(7)
    b = block(a, 50, 50, 300, 100, 255)
    an = run([a] * 10 + [b])
    assert kinds(an)[-1] == (10, "final", None) and an.decisions[-1].start_sample == 10


def test_single_sample_video():
    an = run([screen(8)])
    assert kinds(an) == [(0, "first", None)]


def test_webcam_region_is_masked_and_mask_does_not_leak_after_cut():
    rng = np.random.default_rng(11)
    base = screen(9)
    frames = []
    for i in range(120):                           # 60 s with a live webcam tile
        f = base.copy()
        f[250:350, 500:630] = rng.integers(0, 255, (100, 130), dtype=np.uint8)
        frames.append(f)
    other = np.full((AH, AW), 30, np.uint8)         # layout change: dark screen, no webcam
    frames += [other] * 30
    changed = block(other, 520, 280, 80, 30, 255)   # change inside the former webcam area
    frames += [changed] * 30
    an = run(frames)
    ks = kinds(an)
    assert ks[0] == (2, "first", None)
    assert [k for k in ks[1:] if k[0] < 120] == []  # webcam noise produces no frames
    assert (122, "settled", None) in ks              # the layout change
    assert (152, "settled", None) in ks              # detected: no mask leak from the webcam


def test_camera_like_segment_degrades_to_heartbeat():
    rng = np.random.default_rng(12)
    tex = rng.integers(0, 255, (AH + 40, AW + 400), dtype=np.uint8)
    frames = [tex[10 + (i % 7):10 + (i % 7) + AH, 3 * i:3 * i + AW] for i in range(130)]
    an = run(frames)
    assert an.decisions[0].kind == "first"
    assert all(d.kind == "heartbeat" for d in an.decisions[1:])
    assert 2 <= len(an.decisions) <= 4
    assert an.camera_spans and an.camera_spans[0][1] - an.camera_spans[0][0] >= 100


# The digits of the clock below, as the segments each one lights: a top, g middle, d bottom, f and b the upper
# left and right, e and c the lower left and right.
_SEGMENTS = {"0": "abcdef", "1": "bc", "2": "abdeg", "3": "abcdg", "4": "bcfg", "5": "acdfg", "6": "acdefg",
             "7": "abc", "8": "abcdefg", "9": "abcdfg"}
_SEGMENT_PX = {"a": (0, slice(1, 5)), "g": (3, slice(1, 5)), "d": (6, slice(1, 5)), "f": (slice(1, 3), 0),
               "b": (slice(1, 3), 5), "e": (slice(4, 6), 0), "c": (slice(4, 6), 5)}


def _timer_glyph(ch):
    """A character of the clock, 6 px wide and 7 px tall: a seven-segment digit, or the colon."""
    g = np.zeros((7, 6), bool)
    if ch == ":":
        g[2, 2:4] = g[4, 2:4] = True
    else:
        for seg in _SEGMENTS[ch]:
            g[_SEGMENT_PX[seg]] = True
    return g


def _timer_frames(seconds, caret=True):
    """A screen with a running HH:MM:SS clock in the top right corner and a blinking caret, 2 samples per
    second. The clock is drawn here, a digit every 7 px, instead of with a font file: the frames are the same
    on every system, one digit is smaller than the mouse pointer the engine ignores, and two digits that
    change together are wider than it."""
    base = screen(3)
    out = []
    for k in range(int(seconds * 2)):
        t = 50 + k / 2
        a = base.copy()
        s = int(t)
        for i, ch in enumerate(f"{s // 3600:02d}:{(s // 60) % 60:02d}:{s % 60:02d}"):
            a[8:15, 560 + 7 * i:566 + 7 * i][_timer_glyph(ch)] = 0
        if caret and int(t * 1000 / 530) % 2 == 0:
            a[200:212, 300:302] = 0
        out.append(a)
    return out


def test_running_timer_is_a_ticker_and_masked():
    an = run(_timer_frames(180))
    assert kinds(an) == [(2, "first", None)]        # no false frame from the accumulating digits
    assert 0 < max(an.hot_fracs) < 0.01
    off = run(_timer_frames(180), effective_frame_params({"tick_on_duty": 2.0, "tick_keep_duty": 2.0}))
    assert len(off.decisions) > 5                   # without the ticker criterion: a frame every ~10 s


def test_blinking_caret_is_not_masked():
    frames = _timer_frames(60, caret=True)
    an = Analyzer(P, (AW, AH))
    an.watch = {60}
    for f in frames:
        an.push(f)
    an.finish()
    active = an.inspect[60]["active"]
    assert active is None or active[200:212, 290:312].all()   # the caret area stays visible


def test_static_ignore_region():
    a = screen(13)
    b = block(a, 560, 10, 70, 30, 255)               # clock area in the top right corner
    p = effective_frame_params({"ignore_regions": [[0.85, 0.0, 0.15, 0.15]]})
    assert kinds(run([a] * 10 + [b] * 10, p)) == [(2, "first", None)]
    assert len(run([a] * 10 + [b] * 10).decisions) == 2


CORNER = [0.85, 0.0, 0.15, 0.15]
CAM = [0.6, 0.0, 0.4, 0.4]


def _slow_cam_then_change():
    """A webcam window in the top right area from 5 s to 30 s (samples 10-59 at 2 fps) whose picture
    changes every 10 s, too seldom for the hot mask; then the screen alone and, from sample 70
    (35 s), a real change in the same area."""
    a = screen(13)
    cam = [block(a, 400, 10, 200, 100, 60 + 60 * (i // 20)) for i in range(50)]
    return [a] * 10 + cam + [a] * 10 + [block(a, 400, 10, 200, 100, 255)] * 20


@pytest.mark.parametrize("hot_mode", ["windowed", "off"])
def test_ignore_timeline_masks_the_region_only_during_its_span(hot_mode):
    frames = _slow_cam_then_change()
    assert len(run(frames, effective_frame_params({"hot_mode": hot_mode})).decisions) > 3   # the webcam leaks
    span = effective_frame_params({"hot_mode": hot_mode, "ignore_timeline": [[5.0, 30.0, *CAM]]})
    k = kinds(run(frames, span))
    assert k[0] == (2, "first", None) and len(k) == 2 and k[1][0] >= 70      # only the change after the span
    fixed = effective_frame_params({"hot_mode": hot_mode, "ignore_regions": [CAM]})
    assert kinds(run(frames, fixed)) == [(2, "first", None)]                  # a fixed region hides it too
    # the spans are seconds of the video: with a range starting at 10 s, the same samples are 15-40 s
    shifted = effective_frame_params({"hot_mode": hot_mode, "range": [10.0, None],
                                      "ignore_timeline": [[15.0, 40.0, *CAM]]})
    assert kinds(run(frames, shifted)) == k


def test_ignore_timeline_only_adds_to_the_hot_mask():
    """The hot tracker still sees the webcam inside a span: its hot mask keeps covering what changes
    around the window (here, a speaking ring that blinks just under it, outside the span's region),
    as without the timeline."""
    a = screen(13)
    frames = []
    for i in range(120):
        f = block(a, 400, 10, 200, 100, 60 + 40 * (i % 4))                   # webcam: changes every sample
        frames.append(block(f, 400, 112, 200, 4, 0 if (i // 20) % 2 == 0 else 255))   # ring, every 10 s
    window = [0.625, 0.0278, 0.3125, 0.2778]                                  # the webcam alone: y 10-110
    plain = run(frames)
    span = run(frames, effective_frame_params({"ignore_timeline": [[0.0, 60.0, *window]]}))
    assert len(plain.decisions) == len(span.decisions) == 1
    assert span.hot_fracs == plain.hot_fracs                                  # the same hot mask
    # masked in the pair activity too (as a fixed ignore region is), the webcam is not hot and the ring shows
    assert len(run(frames, effective_frame_params({"ignore_regions": [window]})).decisions) > 1


def test_ignore_timeline_spans_overlap_and_outside_the_range():
    an = Analyzer(effective_frame_params({"range": [10.0, None], "ignore_regions": [[0.0, 0.0, 0.1, 0.1]],
                                          "ignore_timeline": [[0.0, 5.0, *CORNER], [12.0, 20.0, *CORNER],
                                                              [15.0, 30.0, 0.0, 0.9, 0.5, 0.1]]}), (AW, AH))
    assert [(k0, k1) for k0, k1, _m in an.spans] == [(4, 20), (10, 40)]       # 0-5 s is before the range
    key, ignored, active, n = an._static(3)
    assert key == () and active is an.static_active
    key, ignored, active, n = an._static(12)                                   # both spans at 16 s
    assert key == (0, 1) and ignored[0, 0] and ignored[5, 600] and ignored[350, 10] and not ignored[180, 320]
    assert n == int(np.count_nonzero(active)) and an._static(12)[2] is active   # cached
    assert an._static(30)[0] == (1,) and not an._static(30)[1][5, 600]


def test_decisions_are_deterministic_and_rows_recorded():
    rng = np.random.default_rng(3)
    base = screen(14)
    frames = []
    for i in range(90):
        f = base if (i // 20) % 2 == 0 else block(base, 100, 100, 200, 60, 255)
        f = f.copy()
        f[300:340, 20:80] = rng.integers(0, 255, (40, 60), dtype=np.uint8)
        frames.append(f)
    a, b = run(frames), run(frames)
    assert kinds(a) == kinds(b)
    assert [r[:20] for r in a.rows] == [r[:20] for r in b.rows]
    assert len(a.rows) == 90


def test_min_capture_sample_never_exceeds_future_captures():
    base = screen(15)
    frames = [base] * 5 + [block(base, 50, 50, 100, 100, 255)] * 3 + [block(base, 50, 50, 300, 200, 255)] * 20
    an = Analyzer(P, (AW, AH))
    mins = []
    for f in frames:
        for d in an.push(f):
            assert d.sample >= min(mins) if mins else True
        mins.append(an.min_capture_sample())
    for d in an.finish():
        assert d.sample >= mins[-1] - 1


# --- masked blocks: a text that is selected and unselected ----------------------------------------------

QUERY = ("SELECT REGION, SUM(TOTAL)", "FROM SALES AS S", "JOIN TARGET T ON T.ID = S.ID", "WHERE S.MONTH = 7",
         "GROUP BY REGION")
EDITED = QUERY[:2] + ("JOIN BUDGET B ON B.ID = S.ID", "WHERE S.MONTH BETWEEN 7 AND 9") + QUERY[4:]
WORDS = ("LOADED", "SKIPPED", "WAITING", "RETRIED", "MERGED", "CLOSED", "OPENED", "SORTED", "COPIED", "MOVED", "CHECKED")
LOG = tuple(f"{WORDS[n * n % 11]} {WORDS[(n // 11 + 3 * n) % 11]} {n * 37 % 997:03d}" for n in range(400))
# a log that goes on, a line at a time. With a new version every 3 s, the last one that a test uses gets the 8th frame
# in a row of its block, which waits from then on
VERSIONS = tuple(LOG[v:v + 5] for v in range(10))
GONE = VERSIONS[9][:2] + (LOG[45],) + VERSIONS[9][3:]     # the last version with another third line
DARK, LIGHT = (30, 200, 75, 200), (250, 40, 190, 40)     # background, text, and both of them where it is selected
INVERTED = (250, 40, 60, 250)
FAINT = (30, 200, 50, 200)                                # a highlight of 20 gray levels: weak px, none of them strong
# two texts that are QUERY with other words in the first line
RENAMED = ("SELECT REGION, AVG(PRICE)",) + QUERY[1:]
SPLIT = ("SELECT BRANCH, MAX(SCORE)",) + QUERY[1:]
OFF = effective_frame_params({"block_compare": False})
NO_MASK = effective_frame_params({"hot_mode": "off"})
TEXT_BOX = (196, 147, 326, 189)                           # where editor() puts the text and its selection


@lru_cache(maxsize=None)
def editor(text=QUERY, sel=0, theme=DARK, page=0, panel=False, ring=False, icon=False):
    """A code editor, 640x360: a menu, ``text`` with its first ``sel`` lines selected, a list on the right that is
    another one on each ``page``, and the initials of a participant. With ``panel`` a small panel is open under the
    text; with ``ring`` or ``icon`` the participant has a speaking ring or a small icon."""
    bg, fg, sel_bg, sel_fg = theme
    g = np.full((AH, AW), bg, np.uint8)
    for i in range(20):
        pixel_text(g, 12, 24 + 16 * i, f"MENU ENTRY {i}", fg)
        pixel_text(g, 420, 24 + 16 * i, LOG[(i + 41 * page) % 400], fg)
    if sel:
        g[TEXT_BOX[1]:TEXT_BOX[1] + 8 * sel, TEXT_BOX[0]:TEXT_BOX[2]] = sel_bg
    for i, line in enumerate(text):
        pixel_text(g, 200, 149 + 8 * i, line, sel_fg if i < sel else fg)
    if panel:
        g[250:310, 200:330] = 120
        pixel_text(g, 210, 260, "FIND IN FILES", 255)
    if ring:
        g[40:43, 540:630] = g[107:110, 540:630] = g[40:110, 540:543] = g[40:110, 627:630] = 150
    pixel_text(g, 570, 66, "AB", 255 - bg, 4)
    if icon:
        g[95:119, 541:565] = 160
        g[100:114, 551:555] = 30
    g.flags.writeable = False
    return g


def blink(i, half=6):
    """0 or 1, the other one every ``half`` samples (3 s)."""
    return i // half % 2


def selecting(n, text=lambda i: QUERY, lines=4, **kw):
    """n samples of the editor while someone selects and unselects ``lines`` lines, 20 changes a minute."""
    return [editor(text(i), lines * blink(i), **{k: v(i) if callable(v) else v for k, v in kw.items()})
            for i in range(n)]


def records(an):
    return [(r["n"], r["k0"], r["k1"], r["cls"]) for r in an.masked_blocks]


def inside(box, outer, slack=8):
    return (box[0] >= outer[0] - slack and box[1] >= outer[1] - slack
            and box[2] <= outer[2] + slack and box[3] <= outer[3] + slack)


def outside(an):
    """The records that are not inside the frame that they name, which ends where the next one starts."""
    starts = [d.start_sample for d in an.decisions] + [an.n]
    return [r for r in records(an) if not starts[r[0] - 1] <= r[1] < r[2] <= starts[r[0]]]


def watched(frames, *samples):
    """run(frames), with what explain.py asks about ``samples`` in ``Analyzer.inspect``."""
    an = Analyzer(P, (AW, AH))
    an.watch = set(samples)
    for f in frames:
        an.push(f)
    an.finish()
    return an


def trembling(frames, x, y, during=None):
    """A white pointer on the frames of ``during`` (all of them, if None), some px to the right and back all the
    time: at 2 fps it is never where it was two samples before."""
    return [pointer(g, x + (0, 3, 5, 2)[i % 4], y, 255) if during is None or i in during else g
            for i, g in enumerate(frames)]


FIRST = (2, "first", None)


@pytest.mark.parametrize("theme, lines", [(DARK, 4), (DARK, 1), (LIGHT, 4), (INVERTED, 4)],
                         ids=["dark", "one line", "light", "inverted letters"])
def test_a_text_selected_again_and_again_gives_no_frame(theme, lines):
    frames = selecting(200, lines=lines, theme=theme)
    an = run(frames)
    assert kinds(an) == kinds(run(frames, OFF)) == [FIRST]
    assert len(run(frames, NO_MASK).decisions) > 1             # it is the mask that hides the selection
    [rec] = an.masked_blocks
    assert (rec["n"], rec["cls"]) == (1, HIGHLIGHT) and rec["k0"] == 6 and rec["k1"] >= 190
    assert inside(rec["box"], TEXT_BOX, slack=1) and rec["box"][3] - rec["box"][1] <= 8 * lines + 2


def flashing(n, on, text=lambda i: QUERY):
    """n samples of the editor in which four lines are selected for ``on`` samples every 6 s, from sample 6 on: 20
    changes a minute, as in ``selecting``."""
    return [editor(text(i), 4 * int((i - 6) % 12 < on)) for i in range(n)]


@pytest.mark.parametrize("on, record", [(1, None), (2, None), (3, (1, 6, 237, HIGHLIGHT))],
                         ids=["0.5 s", "1 s", "1.5 s"])
def test_a_highlight_is_noted_when_it_stays_for_the_settle_time(on, record):
    """A selection that is gone within the settle time is as short as the states that the settle rule lets go:
    with no mask at all it makes no frame either, and it is not noted (measured: ``tests/data/calibration.md``,
    section 10). One that stays for three samples is noted."""
    frames = flashing(240, on)
    an = run(frames)
    assert kinds(an) == kinds(run(frames, OFF)) == [FIRST]
    assert [inside(b.box, TEXT_BOX, slack=16) for b in an._all_blocks] == [True]       # a block, and it is compared
    assert records(an) == ([record] if record else [])
    assert (len(run(frames, NO_MASK).decisions) > 1) == (on == 3)


@pytest.mark.parametrize("settle_s, on, record", [(0.5, 1, None), (0.5, 2, (1, 6, 236, HIGHLIGHT)),
                                                  (2.0, 4, None), (2.0, 5, (1, 6, 239, HIGHLIGHT))],
                         ids=["0.5 s of 0.5", "1 s of 0.5", "2 s of 2", "2.5 s of 2"])
def test_how_long_a_highlight_has_to_stay_follows_the_settle_time(settle_s, on, record):
    """The limit is ``settle_s``, not three samples: a highlight counts when it stays for one sample more than the
    settle time has pairs (two samples at 0.5 s, five at 2 s)."""
    frames = flashing(240, on)
    an = run(frames, effective_frame_params({"settle_s": settle_s}))
    assert [k[1:] for k in kinds(an)] == [FIRST[1:]] and len(an._all_blocks) == 1
    assert records(an) == ([record] if record else [])


def test_an_entry_goes_from_the_first_to_the_last_highlight_that_stayed():
    """Selections of 1 s every 6 s, and two of 3 s among them, at 129 and at 153: the entry is of those two, with
    the short ones between them inside it and the ones before and after left out."""
    frames = [editor(QUERY, 4 * int((i - 6) % 12 < 2 or 129 <= i < 135 or 153 <= i < 159))
              for i in range(240)]
    an = run(frames)
    assert kinds(an) == [FIRST] and records(an) == [(1, 129, 159, HIGHLIGHT)] and outside(an) == []


def test_highlights_that_do_not_stay_leave_the_edit_its_frame_and_no_entry():
    frames = flashing(260, 2, lambda i: EDITED if i >= 120 else QUERY)
    an = run(frames)
    assert kinds(an) == [FIRST, (122, "settled", None)] and an.decisions[1].start_sample == 120
    assert an.masked_blocks == [] and kinds(run(frames, OFF)) == [FIRST]


def test_an_edit_of_a_masked_text_gets_its_own_frame():
    frames = selecting(260, lambda i: EDITED if i >= 120 else QUERY)
    an = run(frames)
    assert kinds(an) == [FIRST, (122, "settled", None)] and an.decisions[1].start_sample == 120
    x, y, w, h = an.decisions[1].bbox                          # the change is the edited words, not the block
    assert inside((x * AW, y * AH, (x + w) * AW, (y + h) * AH), TEXT_BOX) and h * AH <= 16
    assert [r[:1] + r[3:] for r in records(an)] == [(1, HIGHLIGHT), (2, HIGHLIGHT)]
    assert kinds(run(frames, OFF)) == [FIRST]                  # masked to the end: the edit is in no image
    events = {r[0]: r[18] for r in an.rows if r[18]}
    assert events[120] == "block_new" and events[122] == "commit_block"


def test_the_edit_survives_when_the_page_changes_before_the_mask_goes_away():
    frames = selecting(260, lambda i: EDITED if i >= 120 else QUERY, page=lambda i: int(i >= 170))
    assert kinds(run(frames)) == [FIRST, (122, "settled", None), (172, "settled", None)]
    assert kinds(run(frames, OFF)) == [FIRST, (172, "settled", None)]


def test_each_version_of_a_text_gets_one_frame_and_a_known_one_none():
    versions = [QUERY[:3] + LOG[2 * v:2 * v + 2] for v in range(4)]
    frames = [editor(versions[i // 12 % 4]) for i in range(200)]              # another one every 6 s, in turns
    an = run(frames)
    assert kinds(an) == [FIRST] + [(12 * v + 2, "settled", None) for v in (1, 2, 3)]
    assert kinds(run(frames, OFF)) == [FIRST]
    # from 24 s on the screen often shows another version than the one of the last frame, and each is in a frame
    assert records(an) == []


@pytest.mark.parametrize("what", ["ring", "icon"])
def test_a_ring_or_an_icon_gives_no_frame_and_no_record(what):
    frames = [editor(**{what: bool(blink(i, 5))}) for i in range(200)]
    an = run(frames)
    assert kinds(an) == [FIRST] and an.masked_blocks == []
    assert max(an.hot_fracs) > 0 and len(run(frames, NO_MASK).decisions) > 1


def speaker(g, on, r=9):
    """``g`` with a participant in an empty place: a round avatar with initials and, when ``on``, a speaking ring
    of two lines around it."""
    g = g.copy()
    y, x = np.ogrid[:AH, :AW]
    d2 = (x - 264) ** 2 + (y - 80) ** 2
    g[d2 <= r * r] = 90
    pixel_text(g, 261, 78, "AB", 255)
    if on:
        g[(d2 > (r + 1) ** 2) & (d2 <= (r + 2) ** 2)] = 255
        g[(d2 > (r + 3) ** 2) & (d2 <= (r + 4) ** 2)] = 140
    return g


def test_a_ring_of_two_lines_gives_no_frame_and_no_record():
    """The rows at its top go up and down as often as a short word: four lines, and the initials under them."""
    on, off = speaker(editor(), True), speaker(editor(), False)
    frames = [on if blink(i, 5) else off for i in range(200)]
    an = run(frames)
    assert kinds(an) == [FIRST] and an.masked_blocks == []
    assert max(an.hot_fracs) > 0 and len(run(frames, NO_MASK).decisions) > 1


def test_rings_do_not_hide_what_happens_in_the_text():
    frames = selecting(200, lambda i: EDITED if i >= 120 else QUERY, ring=lambda i: bool(blink(i, 5)))
    an = run(frames)
    assert kinds(an) == [FIRST, (122, "settled", None)]
    assert len(records(an)) == 2 and all(inside(r["box"], TEXT_BOX, slack=1) for r in an.masked_blocks)


def test_a_screen_with_another_text_under_the_mask_is_not_a_revisit():
    """The panel closes and the text is edited at the same moment. Outside the mask the screen is the first one
    again, so without the comparison of the block the frame is "= F0001" and the edit is in no image."""
    frames = selecting(260, lambda i: EDITED if i >= 160 else QUERY, panel=lambda i: 100 <= i < 160)
    assert kinds(run(frames)) == [FIRST, (102, "settled", None), (162, "settled", None)]
    assert kinds(run(frames, OFF)) == [FIRST, (102, "settled", None), (162, "settled", 1)]
    same = selecting(260, panel=lambda i: 100 <= i < 160)      # the same text: the first screen is back
    assert kinds(run(same)) == kinds(run(same, OFF)) == [FIRST, (102, "settled", None), (162, "settled", 1)]


def edit_after_faint(i):
    """Sample i: SPLIT with its first line in a faint highlight, then QUERY selected again and again, edited at 132,
    and another page from 137 on."""
    return (editor(SPLIT, 1, FAINT) if i < 12 else
            editor(RENAMED if i >= 132 else QUERY, 4 * blink(i), page=int(i >= 137)))


def back_after_faint(i, words):
    """Sample i: SPLIT with its first line in a faint highlight, then selected again and again, with a panel from 100
    on, and from 168 on the screen without the panel, with the text ``words``."""
    return (editor(SPLIT, 1, FAINT) if i < 12 else
            editor(words if i >= 168 else SPLIT, 4 * blink(i), panel=100 <= i < 168))


def test_a_screen_with_other_words_under_a_faint_highlight_is_not_a_revisit():
    """As above, with a first screen that has the first line of the text in a faint highlight. With other words in
    that line, the two screens differ by a soft change, which the comparison of two frames takes for nothing."""
    def frames(text):
        return [back_after_faint(i, text) for i in range(260)]
    assert kinds(run(frames(RENAMED))) == [FIRST, (102, "settled", None), (170, "settled", None)]
    assert kinds(run(frames(RENAMED), OFF)) == [FIRST, (102, "settled", None), (170, "settled", 1)]
    assert kinds(run(frames(SPLIT))) == [FIRST, (102, "settled", None), (170, "settled", 1)]     # the same words
    # the faint highlight in the last screen, not in the first: it is too faint to make the block wait for a frame
    for words, same_as in ((RENAMED, None), (QUERY, 1)):
        last = editor(words, 1, FAINT)
        an = run(selecting(134, panel=lambda i: i >= 96) + [last] * 66)
        assert kinds(an) == [FIRST, (98, "settled", None), (136, "settled", same_as)]


def test_an_edit_is_not_in_a_kept_screen_that_has_other_words_under_a_faint_highlight():
    """The first screen has the first line in a faint highlight, with other words than the two versions that come
    after it. The edit comes while the text is not selected, and another page before it is selected again: for
    the comparison of two frames the edited text and the first screen are one (a soft change), and the edit
    would get no frame of its own: only the one of the next page would show it."""
    frames = [edit_after_faint(i) for i in range(260)]
    assert Comparator(P, AW, AH).classify(frames[132], frames[2]).cls == SAME
    an = run(frames)
    assert kinds(an) == [FIRST, (20, "settled", None), (134, "settled", None), (139, "settled", None)]
    assert an.decisions[2].start_sample == 132 and outside(an) == []
    assert kinds(run(frames, OFF)) == [FIRST, (139, "settled", None)]


@pytest.mark.parametrize("first, later", [((300, 168), None), (None, (300, 168)), ((230, 160), (300, 168))])
def test_a_pointer_over_the_text_does_not_hide_other_words_under_a_faint_highlight(first, later):
    """The two scenes above with a pointer lying over the text: in the first screen only, in the later ones only,
    or in both at two places. The comparison of two frames then answers "cursor" and not "the same": the other
    words must still be looked for, and the same words must still be found."""
    def with_pointer(g, i):
        at = first if i < 12 else later
        return pointer(g, *at, 255) if at else g

    def back(words):
        return [with_pointer(back_after_faint(i, words), i) for i in range(260)]
    frames = [with_pointer(edit_after_faint(i), i) for i in range(260)]
    assert Comparator(P, AW, AH).classify(frames[132], frames[2]).cls == CURSOR
    assert kinds(run(frames)) == [FIRST, (20, "settled", None), (134, "settled", None), (139, "settled", None)]
    assert kinds(run(back(RENAMED)))[-1] == (170, "settled", None)       # no revisit of the first
    assert kinds(run(back(SPLIT)))[-1] == (170, "settled", 1)            # the same words: one


def test_what_passes_for_a_cursor_is_no_other_text_in_a_kept_screen():
    """Asked whether an image shows the text of another one, what the comparison of two frames takes for a cursor
    is nothing, as when the block is asked whether it changed: two characters replaced near each other, a pointer
    that lies at another place in each image. What the fit leaves around them would join them into one piece
    larger than a cursor."""
    frames, plain = Comparator(P, AW, AH), editor()
    two = list(QUERY[2])
    two[10], two[13] = "K", "X"
    edited = editor(QUERY[:2] + ("".join(two),) + QUERY[3:])
    pairs = [(edited, plain)]
    pairs += [(pointer(plain, *p, 255), pointer(plain, *q, 255))
              for p, q in (((239, 151), (252, 160)), ((271, 168), (257, 160)), ((252, 158), (265, 167)))]
    # the two halves of the rule, one at a time. The px that pass for a cursor are never letters: the two characters,
    # with a faint highlight on another line. And letters are looked for next to a cursor only when the block also has
    # a soft change larger than one: not for the two characters and a pointer alone, nor with a faint dot of 6x6 px or
    # a faint patch of 20x10 px besides
    dot, patch = pointer(plain, 278, 150, 255), pointer(plain, 278, 150, 255)
    dot[182:188, 329:335] += 20
    patch[178:188, 300:320] += 20
    pairs += [(edited, editor(QUERY, 1, FAINT)), (pointer(plain, 278, 150, 255), pointer(edited, 233, 159, 255)),
              (dot, pointer(edited, 233, 159, 255)), (patch, pointer(edited, 233, 159, 255))]
    for a, b in pairs:
        assert frames.classify(a, b).cls == CURSOR
        assert {compare(x, y, soft=s).cls for x, y in ((a, b), (b, a)) for s in (False, True)} == {SAME}
    moved = [pointer(editor(QUERY, 4 * blink(i), panel=100 <= i < 168), *((239, 151) if i < 100 else (252, 160)), 255)
             for i in range(260)]
    assert kinds(run(moved))[-1] == (170, "settled", 1)              # the screen comes back: a revisit of the first


def test_an_edit_seen_before_makes_a_revisit_of_the_edited_screen():
    frames = selecting(300, lambda i: EDITED if i >= 120 else QUERY, page=lambda i: int(180 <= i < 220))
    assert kinds(run(frames)) == [FIRST, (122, "settled", None), (182, "settled", None), (222, "settled", 2)]
    # the text is back at the first version before the page changes: the same screen outside the mask, but not frame 2
    frames = selecting(300, lambda i: EDITED if 120 <= i < 150 else QUERY, page=lambda i: int(180 <= i < 220))
    assert kinds(run(frames)) == [FIRST, (122, "settled", None), (182, "settled", None), (222, "settled", 1)]


def with_photo(g):
    """``g`` with a photo in the place of the text of editor(): no letters there, and no flat background."""
    out = g.copy()
    out[144:192, 192:336] = np.kron(np.random.default_rng(8).integers(40, 200, (8, 24)), np.ones((6, 6)))
    return out


def test_an_edit_is_not_a_revisit_of_a_screen_with_a_photo_in_its_place():
    """The first screen has a photo where the text comes 10 s later. Outside the mask it is the screen of the edit,
    and it has no other letters to tell the two apart: the edit must not be taken for that screen ("= F0001"),
    or it would be in no image."""
    start = [with_photo(editor())] * 20 + [editor()] * 100
    frames = start + selecting(200, lambda i: EDITED if i >= 80 else QUERY)
    assert kinds(run(frames)) == [FIRST, (22, "settled", None), (202, "settled", None)]
    assert kinds(run(frames, OFF)) == [FIRST, (22, "settled", None)]
    # the same when another area makes the frame: a panel that closes at the moment of the edit
    frames = start + selecting(200, lambda i: EDITED if i >= 80 else QUERY, panel=lambda i: 20 <= i < 80)
    assert kinds(run(frames))[2:] == [(142, "settled", None), (202, "settled", None)]
    assert kinds(run(frames, OFF))[2:] == [(142, "settled", None), (202, "settled", 2)]
    # and when the edit comes at the very sample of that frame, before the block is looked at again
    frames = start + selecting(200, lambda i: EDITED if i >= 80 else QUERY, panel=lambda i: 20 <= i < 78)
    assert kinds(run(frames))[2:] == [(142, "settled", None), (200, "settled", None)]


def test_a_text_that_takes_the_place_of_a_photo_under_the_mask_gets_its_own_frame():
    # the text appears at 50 s and is selected from 53 s on: the hot window looks 30 s ahead, so the mask is there
    # before the text
    frames = [with_photo(editor())] * 100 + selecting(200)
    an = run(frames)
    assert kinds(an) == [FIRST, (102, "settled", None)] and an.decisions[1].start_sample == 100
    assert kinds(run(frames, OFF)) == [FIRST]


def test_a_frame_of_what_no_kept_screen_shows_is_not_a_revisit():
    """The text goes away under the mask. The first screen, with a photo in that place, does not show the empty
    place, and there are no letters to tell the two apart: the frame of the block must not be "= F0001"."""
    start = [with_photo(editor())] * 20 + [editor()] * 100
    frames = start + selecting(200, lambda i: () if i >= 80 else QUERY)
    assert kinds(run(frames)) == [FIRST, (22, "settled", None), (202, "settled", None)]


def test_a_photo_that_takes_the_place_of_a_text_waits_for_the_mask_to_go():
    """A photo is no text to keep: its frame comes when the mask goes away, as it does without the comparison, and
    one that is gone before that gets none. No record says that a text changed there."""
    frames = [editor(())] * 20 + [editor()] * 100 + selecting(80) + [with_photo(editor())] * 120
    an = run(frames)
    assert kinds(an) == kinds(run(frames, OFF)) == [FIRST, (22, "settled", None), (243, "settled", None)]
    assert records(an) == [(2, 126, 192, HIGHLIGHT)]           # selected again at 198, for 1 s: not noted
    short = frames[:200] + [with_photo(editor())] * 20 + selecting(100)       # 10 s of it, and the text again
    an = run(short)
    assert kinds(an) == kinds(run(short, OFF)) == [FIRST, (22, "settled", None)]
    assert records(an) == [(2, 126, 316, HIGHLIGHT)]
    # a panel that closes with the photo in the place of the text: not the first screen again, which has the text
    frames = selecting(118, panel=lambda i: i >= 106)
    frames = frames[:100] + [with_photo(g) for g in frames[100:]] + [with_photo(editor())] * 62
    assert kinds(run(frames)) == [FIRST, (108, "settled", None), (120, "settled", None)]
    assert kinds(run(frames, OFF)) == [FIRST, (108, "settled", None), (120, "settled", 1)]


def test_an_edit_next_to_a_change_around_it_makes_one_frame():
    # the panel opens 0.5 s after the edit: the frame of the panel shows the edit too
    frames = selecting(260, lambda i: EDITED if i >= 120 else QUERY, panel=lambda i: i >= 121)
    assert kinds(run(frames)) == [FIRST, (123, "settled", None)]
    # a list scrolls next to it from 50 s on, for 10 s or for 30 s: the frames are those of the scroll, and the one at
    # its end, or a motion frame before that, shows the edit. While the screen around a block changes, the block
    # gives no frame and nothing is noted
    for end, second in ((20, (121, "settled", None)), (60, (122, "motion", None))):
        frames = selecting(260, lambda i: EDITED if i >= 110 else QUERY, page=lambda i: min(end, max(0, i - 99)))
        an = run(frames)
        assert kinds(an) == kinds(run(frames, OFF)) and {r[3] for r in records(an)} == {HIGHLIGHT}
        assert kinds(an)[1:3] == [(106, "motion", None), second]


def test_the_frame_of_a_block_does_not_put_off_the_frame_of_a_change_around_it():
    # the backoff of the frames of a change counts from the last frame that no block made: with a frame of the
    # block in between, the change around it gets its frame when it would with the comparison off, and what the
    # block shows only meanwhile (one more line, for some seconds) is in that frame
    more = EDITED[:4] + ("ORDER BY TOTAL DESC, REGION",)

    def text(i, a, b):
        return QUERY if i < 140 else more if a <= i < b else EDITED

    # the list scrolls for 3 s (its last step is in the motion frame, so the next one would wait 8 s), the text is
    # edited at 70 s, and the list scrolls again from 72 s, for 6 s; the line is there from 73 to 78 s
    frames = selecting(300, lambda i: text(i, 146, 156), page=lambda i: min(7, max(0, i - 99)) + min(13, max(0, i - 143)))
    an, off = run(frames), run(frames, OFF)
    assert kinds(off) == [FIRST, (106, "motion", None), (150, "motion", None), (158, "settled", None)]
    assert kinds(an) == kinds(off)[:2] + [(142, "settled", None)] + kinds(off)[2:] and outside(an) == []
    # no motion before: a panel under the text changes at every sample from 71.5 s; the line is there for 2 s
    frames = []
    for i in range(200):
        g = editor(text(i, 146, 150), 4 * blink(i)).copy()
        if i >= 143:
            g[250:310, 200:330] = 120
            for r in range(5):
                pixel_text(g, 210, 256 + 10 * r, LOG[(7 * min(i, 158) + r) % 400][:26], 255)
        frames.append(g)
    an, off = run(frames), run(frames, OFF)
    assert kinds(off) == [FIRST, (149, "motion", None), (160, "settled", None)]
    assert kinds(an) == kinds(off)[:1] + [(142, "settled", None)] + kinds(off)[1:] and outside(an) == []


@lru_cache(maxsize=None)
def tile(content, lit=False, panel=False):
    """A page with the tile of a participant: a photo, a card of three lines ("card"), a short name ("name") or
    nothing in it, a border that is lit while the participant speaks, and a panel that opens elsewhere."""
    g = np.full((AH, AW), 30, np.uint8)
    for i in range(20):
        pixel_text(g, 12, 24 + 16 * i, f"MENU ENTRY {i}", 200)
        pixel_text(g, 440, 24 + 16 * i, LOG[i], 200)
    g[200:248, 152:232] = 45
    if content == "photo":
        g[204:244, 156:228] = np.kron(np.random.default_rng(11).integers(40, 200, (7, 12)), np.ones((6, 6)))[:40]
    for j, line in enumerate({"card": ("NORTH REGION", "SALES TEAM", "ROOM 12"), "name": ("AAA",)}.get(content, ())):
        pixel_text(g, 160, 210 + 10 * j, line, 200)
    if lit:
        g[200:202, 152:232] = g[246:248, 152:232] = g[200:248, 152:154] = g[200:248, 230:232] = 150
    if panel:
        g[110:170, 200:330] = 120
        pixel_text(g, 210, 120, "FIND IN FILES", 255)
    g.flags.writeable = False
    return g


def test_a_block_is_judged_on_the_image_of_a_frame_of_the_state_machine():
    # a frame of the state machine is kept before the blocks of its sample are looked at. What a block shows
    # in that very sample decides whether the frame is a screen already kept, not what it showed one sample before
    def frames(content, panel):
        return [tile(content(i), i // 5 % 2 == 1, panel(i)) for i in range(260)]

    # a photo in the tile; a panel is open from 20 to 50 s, and a card is in the tile for one sample, the one
    # before the frame of the panel that closes: that frame is the first screen again
    an = run(frames(lambda i: "card" if i == 101 else "photo", lambda i: 40 <= i < 100))
    assert kinds(an) == [FIRST, (42, "settled", None), (102, "settled", 1)] and records(an) == []
    # a card comes in the place of the photo (a frame of the block), the panel opens and closes, and on the
    # sample of the frame of that a short name takes the place of the card: no kept screen shows the name
    an = run(frames(lambda i: "photo" if i < 20 else "card" if i < 122 else "name", lambda i: 60 <= i < 120))
    assert kinds(an) == [FIRST, (22, "settled", None), (62, "settled", None), (122, "settled", None)]
    # one sample later the frame is the screen of the card again, and the name gets the frame of its block
    an = run(frames(lambda i: "photo" if i < 20 else "card" if i < 123 else "name", lambda i: 60 <= i < 120))
    assert kinds(an)[3:] == [(122, "settled", 2), (125, "settled", None)] and outside(an) == []


def test_a_text_that_changes_for_less_than_the_settle_time_is_let_go():
    frames = selecting(260, lambda i: EDITED if i == 120 else QUERY)
    an = run(frames)
    assert kinds(an) == [FIRST] and [r[3] for r in records(an)] == [HIGHLIGHT]


def test_an_edit_in_the_last_sample_makes_the_final_frame():
    an = run(selecting(200, lambda i: EDITED if i == 199 else QUERY))
    assert kinds(an) == [FIRST, (199, "final", None)] and an.decisions[1].start_sample == 199
    assert all(r[2] <= 199 for r in records(an))


def test_a_text_that_never_stops_changing_has_a_backoff():
    an = run([editor(LOG[i // 6:i // 6 + 5]) for i in range(800)])             # a new line every 3 s
    k = [d.sample / 2 for d in an.decisions if d.kind == "settled"]
    gaps = [b - a for a, b in zip(k, k[1:])]
    assert gaps[:7] == [3.0] * 7                               # 8 in a row, then 4 s after the last one, 8, 16 ...
    assert len(k) == 14 and all(4 * 2 ** i <= g < 4 * 2 ** i + 3 for i, g in enumerate(gaps[7:]))
    assert all(r[3] == LETTERS for r in records(an)[-3:])      # and the batch says that there was more text


def test_letters_that_the_next_image_shows_are_not_noted_as_text_in_no_image():
    # the log stops at a version while its block waits for its turn; the frame that follows shows that version
    def log(i, stop):
        return LOG[min(i, stop) // 6:min(i, stop) // 6 + 5]

    # a panel opens next to the text 10 s later: its frame shows the text too
    frames = [editor(log(i, 78), panel=i >= 98) for i in range(170)]
    an = run(frames)
    assert [(d.start_sample, d.sample) for d in an.decisions][-2:] == [(72, 74), (98, 100)]
    assert all(r[2] <= 78 for r in records(an)) and outside(an) == []
    # nothing else happens: the mask goes away, and the ordinary comparison makes the frame of that version
    an = run([editor(log(i, 174)) for i in range(344)])
    assert [(d.start_sample, d.sample) for d in an.decisions][-2:] == [(168, 170), (211, 213)]
    assert all(r[2] <= 174 for r in records(an)) and outside(an) == []
    # another page with another text instead: no image shows the text of those 10 s, and the frame before says so
    an = run([editor(QUERY if i >= 98 else log(i, 78), page=i >= 98) for i in range(170)])
    assert [(d.start_sample, d.sample) for d in an.decisions][-2:] == [(72, 74), (98, 100)]
    assert records(an)[-1] == (11, 78, 98, LETTERS) and outside(an) == []


def test_letters_that_came_and_went_before_they_came_to_stay_are_not_noted_either():
    # a version is there for 1.5 s, the text goes back to the one of the last frame, and that version comes back to
    # stay: the next image shows it
    other, blip = LOG[40:45], LOG[60:65]

    def text(i, back):
        return VERSIONS[i // 6] if i < 54 else other if i < 57 or i >= back else VERSIONS[8]

    an = run([editor(text(i, 80)) for i in range(200)])
    assert [(d.start_sample, d.sample) for d in an.decisions][-2:] == [(48, 50), (80, 82)]
    assert records(an) == [] and outside(an) == []
    # it never comes back: no image shows it, and the frame before says so
    an = run([editor(text(i, 10 ** 9)) for i in range(200)])
    assert (an.decisions[-1].start_sample, an.decisions[-1].sample) == (48, 50)
    assert records(an) == [(9, 54, 57, LETTERS)] and outside(an) == []
    # another text for one sample in between, and the version stays: nothing is left to note but that sample
    an = run([editor(blip if i == 56 else text(i, 57)) for i in range(200)])
    assert [(d.start_sample, d.sample) for d in an.decisions][-2:] == [(48, 50), (57, 59)]
    assert records(an) == [] and outside(an) == []


def test_a_text_that_only_a_revisit_has_again_stays_noted():
    # a version is there for 1.5 s and goes: noted. From sample 110 the text is another one at every sample: the
    # block has cells of high duty and is not compared any more. The list goes back to the page of the first frame at
    # a sample that has that version again, in a place that nothing compares now: the frame is the first screen again,
    # and the image of that screen has another text
    other, blip = LOG[40:45], LOG[60:65]

    def text(i):
        if i < 60:
            return VERSIONS[i // 6]
        return other if i < 63 or (i >= 110 and i % 2 == 0) else VERSIONS[9] if i < 110 else blip

    an = run([editor(text(i), page=int(i < 6 or i >= 150)) for i in range(270)])
    assert kinds(an)[-2:] == [(56, "settled", None), (152, "settled", 1)]
    assert records(an) == [(10, 60, 63, LETTERS)] and outside(an) == []


def test_the_texts_of_a_block_are_looked_for_where_the_block_was():
    # a bar above the text blinks all the time, and a second one, between that bar and the text, until sample 34. The
    # two bars and the text are one component of the mask, which splits only after the version that is there for 1.5 s
    # is gone: the part with the first bar, not the one with the text, keeps the notes. That version is in no image:
    # the next one has the first bar as it was then, and another text
    other = LOG[40:45]

    def frame(i):
        g = editor(VERSIONS[i // 6] if i < 60 else other if i < 63 else VERSIONS[9],
                   page=int(i < 6) + 2 * (i >= 200)).copy()
        if (i + 4) // 6 % 2:
            g[100:104, 196:326] = 150
        if (min(i, 34) + 2) // 6 % 2:
            g[124:128, 196:326] = 150
        return g

    frames = [frame(i) for i in range(280)]
    assert np.array_equal(frames[202][100:104, 196:326], frames[60][100:104, 196:326])
    an = run(frames)
    assert kinds(an)[-2:] == [(56, "settled", None), (202, "settled", None)]
    assert records(an) == [(10, 60, 63, LETTERS)] and outside(an) == []


@pytest.mark.parametrize("split", [34, 10 ** 9], ids=["the component splits", "one component"])
def test_a_bar_in_the_block_does_not_hide_that_the_next_image_shows_the_text(split):
    # as above, with the bar that lasts under the text: after the split the part with the text keeps the notes. The
    # version that was there for 1.5 s comes back with the next page, so the next image shows it and nothing is left
    # to note, although that image has the bar in its other state (the two images differ in the block as it was,
    # but by no letters, and where the letters of that version were they are the same)
    other = LOG[40:45]

    def frame(i):
        g = editor(VERSIONS[i // 6] if i < 60 else other if i < 63 or i >= 196 else VERSIONS[9],
                   page=int(i < 6) + 2 * (i >= 196)).copy()
        if (i + 4) // 6 % 2:
            g[228:232, 196:326] = 150
        if (min(i, split) + 2) // 6 % 2:
            g[206:210, 196:326] = 150
        return g

    frames = [frame(i) for i in range(276)]
    assert not np.array_equal(frames[198][228:232, 196:326], frames[60][228:232, 196:326])
    an = run(frames)
    assert kinds(an)[-2:] == [(56, "settled", None), (198, "settled", None)]
    assert records(an) == [] and outside(an) == []


def test_other_letters_in_the_block_mean_that_the_next_image_does_not_show_the_text():
    # a version that differs from the last kept frame in its third line only is there for 1.5 s. The next image, of
    # another page, has that very line in the same place between four other lines: the text as it was is in no
    # image, and stays noted (the place of its letters alone would look the same)
    later = LOG[70:72] + (LOG[45],) + LOG[73:75]
    an = run([editor(VERSIONS[i // 6] if i < 60 else GONE if i < 63 else VERSIONS[9] if i < 196 else later,
                     page=int(i < 6) + 2 * (i >= 196)) for i in range(276)])
    assert kinds(an)[-2:] == [(56, "settled", None), (198, "settled", None)]
    assert records(an) == [(10, 60, 63, LETTERS)] and outside(an) == []


@pytest.mark.parametrize("line, noted", [(LOG[70], [(10, 60, 63, LETTERS)]), (GONE[0], [])],
                         ids=["other words", "the same words"])
def test_other_words_under_a_faint_highlight_mean_that_the_next_image_does_not_show_the_text(line, noted):
    # a version is there for 1.5 s. The next image, of another page, has it with its first line in a faint
    # highlight: it shows that text, unless the line has other words (for two frames a soft change, like the
    # highlight alone)
    later = editor((line,) + GONE[1:], 1, FAINT, page=2)
    an = run([editor(VERSIONS[i // 6] if i < 60 else GONE if i < 63 else VERSIONS[9], page=int(i < 6)) if i < 196
              else later for i in range(276)])
    assert kinds(an)[-2:] == [(56, "settled", None), (198, "settled", None)]
    assert records(an) == noted and outside(an) == []


def test_a_text_is_looked_for_in_the_px_of_then(monkeypatch):
    # a version that differs from the last kept frame in one line is there for 1.5 s and never comes back: noted.
    # Then the text is selected again and again, and from sample 100 a pointer trembles on that line: its cells are
    # left out of what the block compares from sample 83 on (the hot window looks ahead). The version is still looked
    # for with the px that the block had when it showed it (without that line the next image, of another page, would
    # seem to show it)
    then, shows = [], Analyzer._shows
    monkeypatch.setattr(Analyzer, "_shows", lambda self, img, text, b: then.append((self, b)) or shows(self, img, text, b))
    frames = [editor(VERSIONS[i // 6] if i < 60 else GONE if i < 63 else VERSIONS[9], 5 * blink(i) if i >= 66 else 0,
                     page=int(i < 6) + 2 * (i >= 230)) for i in range(310)]
    for scene in (frames, trembling(frames, 215, 163, during=range(100, 310))):
        an = run(scene)
        assert records(an) == [(10, 60, 228, LETTERS), (11, 234, 310, HIGHLIGHT)] and outside(an) == []
    # what is remembered is a copy of the block with its px and its verdict, and nothing else of what the block
    # knows (the block itself would keep every frame of its texts alive after it is gone)
    assert then and all(b.verdict.cls == LETTERS and b.seen is None and b.new_img is None and b.texts == [] and b.notes == {}
                        and all(b is not live for live in an._all_blocks + an._gone_blocks) for an, b in then)


def test_the_backoff_of_a_place_outlives_a_new_page():
    # another screen every 20 s, with the log that never stops always in the same place
    an = run([editor(LOG[i // 6:i // 6 + 5], page=i // 40, theme=(DARK, LIGHT)[i // 40 % 2]) for i in range(480)])
    assert len(an.hot.cuts) == 11
    by_block = [r[0] / 2 for r in an.rows if "commit_block" in r[18]]
    assert 8 <= len(by_block) <= 12 and by_block[-1] < 100     # not 6 or 7 more on each page


def test_the_backoff_of_a_place_outlives_the_time_without_a_mask_between_two_pages():
    """A log that never stops, and five pages. The second and the fourth last 4 s, too short for a mask: the block
    is gone there, and comes back in the same place on the next page with the count that it had last."""
    cuts = [60, 68, 100, 108]
    page = [sum(i >= c for c in cuts) for i in range(180)]
    an = run([editor(LOG[i // 5:i // 5 + 5], page=n, theme=(DARK, LIGHT)[n % 2]) for i, n in enumerate(page)])
    assert an.hot.cuts == cuts and [bool(h) for h in an.hot_fracs] == [n % 2 == 0 for n in page]
    by_block = [r[0] for r in an.rows if "commit_block" in r[18]]
    assert by_block[:8] == list(range(7, 43, 5))               # block_burst frames, one for each text
    # then one when 4 s, 8 s and 16 s have gone by since the last kept frame: the count goes on from the first page
    # to the third, and from there to the fifth
    assert by_block[8:] == [52, 87, 142]


def with_webcam(frames, box, calm=False, caret=False):
    """A webcam in ``box`` (x0, y0, x1, y1) on every frame: a picture that is another one at every sample or, calm,
    one in which a small part changes 40 times a minute. With ``caret``, a caret that blinks at the end of the first
    line of the text of editor()."""
    rng = np.random.default_rng(5)
    x0, y0, x1, y1 = box
    still = rng.integers(60, 180, (y1 - y0, x1 - x0), dtype=np.uint8)
    out = []
    for i, f in enumerate(frames):
        g = f.copy()
        g[y0:y1, x0:x1] = still if calm else rng.integers(0, 255, still.shape, dtype=np.uint8)
        if calm:
            g[y0 + 4:y0 + 10, x0 + 4:x0 + 30] = 250 if i // 3 % 2 else 20
        if caret and i % 2 == 0:
            g[148:156, 302:304] = 200
        out.append(g)
    return out


def with_timeline(box, **kw):
    """The params with ``box`` (x0, y0, x1, y1), in px, as a region of ignore_timeline for 200 s."""
    x0, y0, x1, y1 = box
    region = [x0 / AW, y0 / AH, (x1 - x0) / AW, (y1 - y0) / AH]
    return effective_frame_params({"ignore_timeline": [[0.0, 200.0, *region]], **kw})


def test_a_block_with_a_webcam_is_not_compared():
    frames = with_webcam(selecting(240, lambda i: EDITED if i >= 120 else QUERY), (250, 150, 330, 190))
    an = run(frames)
    assert kinds(an) == kinds(run(frames, OFF)) and an.masked_blocks == [] and an.blocks == []
    assert max(an.hot_fracs) > 0


def test_a_block_that_a_webcam_interrupts_has_one_entry_in_the_frame():
    """A webcam opens on the text from 75 to 100 s. The hot window looks 30 s to both sides, so the block is not
    compared for longer than that. Two lines are selected again and again before it, and four after it."""
    rng = np.random.default_rng(1)
    frames = [editor(sel=(2 if i < 200 else 4) * blink(i)).copy() for i in range(420)]
    for g in frames[150:200]:
        g[148:162, 210:300] = rng.integers(0, 255, (14, 90), dtype=np.uint8)
    an = watched(frames, 50, 170, 300)
    assert [len(an.inspect[k]["blocks"]) for k in (50, 170, 300)] == [1, 0, 1]
    assert kinds(an) == [FIRST] and records(an) == [(1, 6, 420, HIGHLIGHT)]
    assert an.masked_blocks[0]["box"] == (196, 147, 326, 179)  # around the four lines: the entry of the two grew


@pytest.mark.parametrize("box, kw", [((336, 150, 416, 190), {}), ((336, 150, 416, 190), {"calm": True}),
                                     ((10, 300, 110, 350), {"caret": True})],
                         ids=["next to the text", "calm, next to the text", "far away, with a caret in the text"])
def test_a_webcam_of_the_timeline_comes_first(box, kw):
    """A webcam next to a text that is selected again and again is in one hot component with it, and one that moves
    a lot puts every pair on the fast path, on which a caret that blinks in the text counts as activity: either way
    the block is not compared. With the region of the webcam in ignore_timeline (what DeepFace found), the webcam
    comes first: it is no part of the block and does not decide how the rest of the screen is read. The text is
    compared, the edit gets its frame, and nothing is noted on the webcam."""
    frames = with_webcam(selecting(260, lambda i: EDITED if i >= 120 else QUERY), box, **kw)
    x0, y0, x1, y1 = box
    alone = run(frames)
    assert kinds(alone) == [FIRST] and alone.masked_blocks == []           # not compared: the edit waits
    an = run(frames, with_timeline(box))
    assert kinds(an) == [FIRST, (122, "settled", None)]
    assert records(an) == [(1, 6, 120, HIGHLIGHT), (2, 126, 252, HIGHLIGHT)] and outside(an) == []
    assert all(inside(r["box"], TEXT_BOX) for r in an.masked_blocks)
    assert all(b.box[2] <= x0 or b.box[0] >= x1 or b.box[3] <= y0 or b.box[1] >= y1 for b in an._all_blocks)
    off = run(frames, with_timeline(box, block_compare=False))
    assert kinds(off) == [FIRST] and off.hot_fracs == alone.hot_fracs      # the same hot mask, with or without it


def test_the_webcam_is_read_first_only_with_the_masked_blocks():
    """What the hot tracker is given for a pair in which a webcam of ignore_timeline is another picture and a caret
    goes off in the text. With block_compare the rest of the screen is read without the webcam: the pair is not on
    the fast path of the comparator, and the caret, which is cursor-like, is no activity. With block_compare false
    the pair is read whole: on the fast path every px that changed counts, the caret too."""
    box = (10, 300, 110, 350)
    prev, cur = with_webcam([editor(QUERY, 0)] * 2, box, caret=True)
    caret = np.zeros((AH // 8, AW // 8), bool)
    caret[148 // 8:-(-156 // 8), 302 // 8:-(-304 // 8)] = True
    for on in (True, False):
        an = Analyzer(with_timeline(box, block_compare=on), (AW, AH))
        whole = an.cmp.pair_cells(cur, prev, an.static_active, an.n_static_active)
        assert whole[0][caret].all() and not whole[4].any()                    # the fast path: nothing is a cursor
        cells, e, local, small, cursor = an._pair(1, cur, prev)
        cam = an._span_cells((0,))[0]
        assert cam.sum() == 13 * 7 and np.array_equal(cells[cam], whole[0][cam]) and e == whole[1]
        if on:
            assert not cells[~cam].any() and not local[~cam].any() and not small[~cam].any()
            assert np.array_equal(cursor, caret)
        else:
            assert np.array_equal(cells, whole[0]) and np.array_equal(local, whole[2]) and not cursor.any()
            assert np.array_equal(small, an.cmp.small_activity(whole[0], whole[3])) and small[caret].all()


def labelled(n, dy, moving):
    """n samples of a picture with a label of one line ``dy`` px under it: the label is selected and unselected, and
    is another text from sample 140 on. The picture is a webcam that is another one at every sample (``moving``)
    or one that stands still. Returns the frames, the same frames without the picture, and its box."""
    pic = (336, 96, 456, 184)
    rng = np.random.default_rng(4)
    still = np.random.default_rng(3).integers(60, 180, (pic[3] - pic[1], pic[2] - pic[0]), dtype=np.uint8)
    frames, bare = [], []
    for i in range(n):
        g = np.full((AH, AW), 30, np.uint8)
        for j in range(20):
            pixel_text(g, 12, 24 + 16 * j, f"MENU ENTRY {j}", 200)
        y = pic[3] + dy
        if blink(i):
            g[y:y + 8, 336:440] = 75
        pixel_text(g, 340, y + 1, "ORDER TOTAL 1234" if i < 140 else "MERGED INTO MAIN", 200)
        bare.append(g.copy())
        g[pic[1]:pic[3], pic[0]:pic[2]] = rng.integers(0, 255, still.shape, dtype=np.uint8) if moving else still
        frames.append(g)
    return frames, bare, pic


@pytest.mark.parametrize("moving", [False, True], ids=["a still picture", "a picture that moves"])
@pytest.mark.parametrize("dy", [0, 4], ids=["touching it", "4 px under it"])
def test_a_text_right_next_to_a_webcam_of_the_timeline_is_a_block(dy, moving):
    """A label right under a webcam, in the cells next to its region. The hot mask spreads from the webcam over
    those cells, but the blocks are those of the mask that the rest of the screen has by itself: the label is a
    block, as it is without the webcam, and its edit gets its frame. What only the webcam keeps hot is no block."""
    frames, bare, (x0, y0, x1, y1) = labelled(280, dy, moving)
    an, alone = run(frames, with_timeline((x0, y0, x1, y1))), run(bare)
    assert kinds(an) == kinds(alone) == [FIRST, (142, "settled", None)]
    assert records(an) == records(alone) == [(1, 6, 132, HIGHLIGHT), (2, 144, 280, HIGHLIGHT)] and outside(an) == []
    assert [b.box for b in an._all_blocks] == [b.box for b in alone._all_blocks]
    assert all(inside(b.box, (336, y1 + dy, 440, y1 + dy + 8), slack=16) for b in an._all_blocks)
    assert not any((b.cells & an._span_cells((0,))[0]).any() for b in an._all_blocks)


@pytest.mark.parametrize("region, compared", [((344, 152, 448, 224), True), ((352, 160, 440, 216), False),
                                              ((344, 144, 456, 208), False)],
                         ids=["8 px short", "16 px short", "8 px short at the text, 24 px below"])
def test_the_edge_of_a_webcam_that_its_region_leaves_out(region, compared):
    """The region of the timeline can be some px short of the picture of the webcam. The cells next to the region
    then have the high duty of a webcam: they are its edge, are left out of the blocks and turn none off, and the
    text next to them is compared. When the picture goes on beyond those cells, it is what it is without the
    timeline: a webcam in the block of the text, which is not compared."""
    pic = (336, 144, 456, 232)
    frames = with_webcam(selecting(260, lambda i: EDITED if i >= 120 else QUERY), pic)
    an = run(frames, with_timeline(region))
    if not compared:
        assert kinds(an) == [FIRST] and an.masked_blocks == []
        return
    assert kinds(an) == [FIRST, (122, "settled", None)]
    assert records(an) == [(1, 6, 120, HIGHLIGHT), (2, 126, 252, HIGHLIGHT)]
    assert all(inside(r["box"], TEXT_BOX) for r in an.masked_blocks)
    assert all(b.box[2] <= pic[0] for b in an._all_blocks)                   # no block on the picture, edge included


def ticking(frames, x, y):
    """A clock on every frame: two digits that count the seconds, not in step with a selection."""
    out = []
    for i, f in enumerate(frames):
        g = f.copy()
        for j, ch in enumerate(f"{(i + 1) // 2 % 60:02d}"):
            g[y:y + 7, x + 7 * j:x + 6 + 7 * j][_timer_glyph(ch)] = 250
        out.append(g)
    return out


@pytest.mark.parametrize("x", [312, 338], ids=["in the selection", "beside it"])
def test_a_clock_in_a_block_is_left_out_and_the_rest_is_compared(x):
    frames = ticking(selecting(240, lambda i: EDITED if i >= 120 else QUERY), x, 152)
    an = run(frames)
    assert kinds(an) == [FIRST, (122, "settled", None)] and kinds(run(frames, OFF)) == [FIRST]
    # both records are those of the selection: the clock has none of its own, and beside the text it is in none
    assert [r[:1] + r[3:] for r in records(an)] == [(1, HIGHLIGHT), (2, HIGHLIGHT)]
    assert all(inside(r["box"], TEXT_BOX, slack=1) for r in an.masked_blocks)
    [b] = an.blocks
    x0, y0 = b.box[:2]
    assert int(b.out.sum()) == 9                               # the cell of the digit that ticks, and one around it
    assert not b.active[152 - y0:159 - y0, x - x0:x + 13 - x0].any()
    assert kinds(run(ticking(selecting(240), x, 152))) == [FIRST]              # and it makes no frame of its own


def test_a_clock_alone_is_no_block():
    an = run(_timer_frames(100))
    assert kinds(an) == [FIRST] and max(an.hot_fracs) > 0 and an.blocks == [] and an.masked_blocks == []


def test_a_clock_far_from_the_text_takes_nothing_out_of_its_block():
    an = watched(ticking(selecting(200), 300, 320), 100)
    assert kinds(an) == [FIRST] and an.hot.ticker.any() and len(an._all_blocks) == 2
    [b] = an.blocks                                            # the clock alone is no block
    assert b.out is None and inside(b.box, TEXT_BOX, slack=16)
    assert an.inspect[100]["left_out"] is None


def test_a_pointer_that_trembles_away_from_any_text_gives_nothing():
    """The fill of its mask reaches a cell more than the cells left out: that corner is compared, and never shows
    anything but the pointer."""
    an = run(trembling([editor()] * 240, 300, 230))
    assert kinds(an) == [FIRST] and an.masked_blocks == [] and an.hot.ticker.any() and not an.hot.high_duty.any()
    assert [int(b.active.sum()) for b in an.blocks] == [64]


def test_a_watched_sample_tells_which_cells_its_blocks_leave_out():
    """explain.py draws them: an edit is not seen there."""
    for frames, cells in ((ticking(selecting(200), 312, 152), 9), (selecting(200), 0)):
        ins = watched(frames, 100).inspect[100]
        assert [box for box, _verdict in ins["blocks"]] == [(184, 136, 336, 192)]
        if cells:
            assert ins["left_out"].sum() == cells and ins["left_out"][18:21, 39:42].all()
        else:
            assert ins["left_out"] is None


def test_a_pointer_over_the_block_does_not_change_what_is_seen():
    def moving(i, g):
        return pointer(g, 205 + (i * 53) % 90, 150 + (i * 31) % 24)
    an = run([moving(i, g) for i, g in enumerate(selecting(240))])
    assert kinds(an) == [FIRST] and {r[3] for r in records(an)} == {HIGHLIGHT}
    an = run([moving(i, g) for i, g in enumerate(selecting(240, lambda i: EDITED if i >= 120 else QUERY))])
    assert kinds(an) == [FIRST, (122, "settled", None)]


def test_a_pointer_that_trembles_next_to_the_text_does_not_hide_its_edit():
    """The ticker rule keeps the cells under it hot, as it does for a clock: the block leaves them out, no more."""
    frames = trembling(selecting(260, lambda i: EDITED if i >= 120 else QUERY, page=lambda i: int(i >= 200)), 306, 196)
    an = run(frames)
    assert kinds(an) == [FIRST, (122, "settled", None), (202, "settled", None)]
    assert an.decisions[1].start_sample == 120 and {r[3] for r in records(an)} == {HIGHLIGHT}
    assert all(inside(r["box"], TEXT_BOX, slack=1) for r in an.masked_blocks)          # the pointer is in none
    assert kinds(run(frames, OFF)) == [FIRST, (202, "settled", None)]
    assert an.hot.ticker.any() and not an.hot.high_duty.any()


@pytest.mark.parametrize("margin", [0, 1, 2])
def test_a_pointer_that_trembles_over_the_text_is_never_letters(margin):
    """It trembles in one place, and one sample in three finds it somewhere else in the text: out of the cells that
    the block leaves out for it, it is compared, and it is a pointer there too."""
    plain = selecting(240)
    frames = trembling(plain, 226, 162, during=[i for i in range(240) if i % 3])
    for i in range(0, 240, 3):
        frames[i] = pointer(plain[i], 205 + (i * 53) % 90, 150 + (i * 31) % 24, 255)
    an = run(frames, effective_frame_params({"block_tick_margin": margin}))
    assert kinds(an) == [FIRST] and [r[:1] + r[3:] for r in records(an)] == [(1, HIGHLIGHT)]
    [b] = an.blocks
    x0, y0, x1, y1 = b.box
    assert int(b.out.sum()) == (3, 15, 35)[margin]             # where it trembles, and ``margin`` cells around
    assert any(((f != g)[y0:y1, x0:x1] & b.active).any() for f, g in zip(frames, plain))


def test_a_block_is_judged_again_when_a_ticker_comes_or_goes():
    def run_and_watch(frames):
        """The run, and the samples at which its block left cells out (of those decided before the end)."""
        an, ks = Analyzer(P, (AW, AH)), []
        for f in frames:
            an.push(f)
            if any(b.out is not None for b in an.blocks):
                ks.append(an.next_k - 1)
        an.finish()
        return an, ks

    # the pointer comes at 137, but the hot window looks 30 s ahead: its cells are left out from 121 on, 0.5 s after
    # the edit, of which only the end of a line is in them. The edit goes on waiting, and is saved in time
    frames = trembling(selecting(260, lambda i: EDITED if i >= 120 else QUERY), 300, 168, during=range(137, 260))
    an, ks = run_and_watch(frames)
    assert ks[0] == 121 and kinds(an) == [FIRST, (122, "settled", None)] and an.decisions[1].start_sample == 120
    # a word is edited right above the pointer, in the cells left out: it is seen when the pointer has gone for
    # long enough, and not 1.5 s later, when the selection changes the block
    one = QUERY[:2] + ("JOIN ORDERS T ON T.ID = S.ID",) + QUERY[3:]
    frames = trembling(selecting(300, lambda i: one if i >= 120 else QUERY), 226, 172, during=range(30, 150))
    an, ks = run_and_watch(frames)
    assert ks[-1] == 188 and kinds(an) == [FIRST, (191, "settled", None)] and an.decisions[1].start_sample == 189
    assert kinds(run(selecting(300, lambda i: one if i >= 120 else QUERY))) == [FIRST, (122, "settled", None)]


def test_an_ignored_region_takes_the_block_out():
    frames = selecting(240, lambda i: EDITED if i >= 120 else QUERY)
    an = run(frames, effective_frame_params({"ignore_regions": [[0.3, 0.38, 0.22, 0.17]]}))
    assert kinds(an) == [FIRST] and an.masked_blocks == []
    # only the two lines that are edited (y 164 to 180): the mask of the lines above them spreads over the upper part
    # of the region, and its px are left out of the block
    an = run(frames, effective_frame_params({"ignore_regions": [[192 / AW, 164 / AH, 144 / AW, 16 / AH]]}))
    assert kinds(an) == [FIRST] and records(an) == [(1, 6, 240, HIGHLIGHT)]


@pytest.mark.parametrize("cell", [4, 8, 16])
@pytest.mark.parametrize("cc", [1, 2, 4, 8])
def test_a_block_is_compared_on_any_grid_of_cells_and_of_components(cell, cc):
    """The box of a block is cut out of the frame for Comparator.components: it is on that grid too, also when a
    cell of the hot mask is smaller (cell_px 4 and cc_cell_px 8)."""
    size = (AW, 352)                                           # a multiple of every cell size
    other = LOG[:2] + QUERY[2:]
    frames = [g[:352] for g in selecting(140, lambda i: other if i >= 80 else QUERY, lines=2)]

    def go(**kw):
        an = Analyzer(effective_frame_params({"cell_px": cell, "cc_cell_px": cc, **kw}), size)
        for g in frames:
            an.push(g)
        an.finish()
        return an

    an = go()
    assert kinds(an) == [FIRST, (82, "settled", None)] and kinds(go(block_compare=False)) == [FIRST]
    [b] = an.blocks
    want = {4: (192, 140, 332, 168), 8: (184, 136, 336, 176), 16: (176, 128, 352, 192)}[cell]
    assert b.box == ((192, 136, 336, 168) if (cell, cc) == (4, 8) else want)   # outward, to the bigger grid
    assert b.active.sum() == b.cells.sum() * cell * cell       # and of the px added, none is compared


def test_masked_blocks_stay_inside_their_frames():
    frames = selecting(300, lambda i: EDITED if i >= 120 else QUERY, page=lambda i: int(i >= 200))
    an = run(frames)
    out = an.masked_blocks_s(10_000, 160_000, an.masked_blocks)
    assert [b["n"] for b in out] == [1, 2, 3] and {b["observed"] for b in out} == {"highlight"}
    assert outside(an) == []
    for b, r in zip(out, an.masked_blocks):
        assert b["start"] == 10 + r["k0"] / 2 and b["end"] == 10 + r["k1"] / 2
        x, y, w, h = b["bbox"]
        assert inside((x * AW, y * AH, (x + w) * AW, (y + h) * AH), TEXT_BOX, slack=1)
    assert run(frames, OFF).masked_blocks == []


@pytest.mark.parametrize("scroll, file, kept, last", [
    (152, 156, [(152, 158, "settled")], 144),                  # selected from 150 on: 1 s of it before the frame ends
    (153, 157, [(153, 159, "settled")], 153),                  # 1.5 s of it: the frame ends inside the selection
    (160, 164, [(160, 166, "settled")], 156),                  # selected again at 162, when the next frame has begun
    (160, 165, [(160, 166, "motion")], 156),
    (160, 172, [(160, 166, "motion"), (167, 174, "settled")], 156),    # unselected at 168: the frame of 160 is over
])
def test_a_record_stops_where_the_next_frame_starts_even_if_the_mask_goes_away_later(scroll, file, kept, last):
    """The list scrolls from ``scroll`` on, a change around the text that is pending, and at ``file`` another file
    takes the mask away. The next frame starts with the scroll: what the block looked like from then on is not of
    the frame before, and the image of the next one is not the one it was compared with."""
    another = editor(LOG[:5], theme=LIGHT, page=3)
    an = run(selecting(file, page=lambda i: max(0, i - scroll + 1)) + [another] * 100)
    assert [(d.start_sample, d.sample, d.kind) for d in an.decisions[1:]] == kept
    assert records(an) == [(1, 6, last, HIGHLIGHT)] and outside(an) == []


def test_other_letters_count_for_the_time_they_were_there_before_the_next_frame_started():
    # edited at 148, the list scrolls from 149 on and another file comes at 152: 0.5 s of the first frame, which is
    # less than the settle time, although the edit was on the screen for 2 s
    another = editor(LOG[:5], theme=LIGHT, page=3)
    frames = selecting(152, lambda i: EDITED if i >= 148 else QUERY, page=lambda i: max(0, i - 148)) + [another] * 100
    an = run(frames)
    assert kinds(an) == [FIRST, (154, "settled", None)] and an.decisions[1].start_sample == 149
    assert records(an) == [(1, 6, 144, HIGHLIGHT)] and outside(an) == []


def test_a_block_taken_between_the_edit_of_another_one_and_its_frame_stays_in_the_frame_before():
    """Two texts are selected in turns and nothing changes around them. The lower one is edited at 161, which makes
    a frame at 163 that starts at 161. The upper one is taken at 162, between the two: a webcam opens on it at 203,
    and the hot window, which looks 30 s ahead, has its cells at a high duty from 162 on."""
    rng = np.random.default_rng(5)
    frames = []
    for i in range(300):
        g = editor(EDITED if i >= 161 else QUERY, 4 * blink(i)).copy()
        if blink(i + 3):
            g[59:75, 196:326] = DARK[2]
        for j, line in enumerate(QUERY[:2]):
            pixel_text(g, 200, 61 + 8 * j, line, DARK[1])
        if i >= 203:
            g[60:74, 280:324] = rng.integers(0, 255, (14, 44), dtype=np.uint8)
        frames.append(g)
    an = run(frames)
    assert kinds(an) == [FIRST, (163, "settled", None)] and an.decisions[1].start_sample == 161
    # the upper text is selected again at 159: 1 s of the first frame, which is not noted
    assert records(an) == [(1, 3, 153, HIGHLIGHT), (1, 6, 156, HIGHLIGHT), (2, 168, 294, HIGHLIGHT)]
    assert outside(an) == []


def test_nothing_is_noted_while_a_change_around_the_block_is_pending():
    # the panel opens at 153, another screen takes the mask away at 155 and the first screen is back at 156: no
    # frame starts at 153, but the screen was not the one of the first frame at 153 and 154
    frames = selecting(155, panel=lambda i: i >= 153) + [editor(LOG[:5], theme=LIGHT, page=3)] + [editor()] * 100
    an = run(frames)
    assert kinds(an) == [FIRST] and records(an) == [(1, 6, 153, HIGHLIGHT)] and outside(an) == []
    # another tab for 2.5 s, with another text where the masked one is: the whole screen changed and came back
    # before it settled. It gives no frame, and it is not a text that changed in the block
    away = lambda i: 100 <= i < 105                                             # noqa: E731
    frames = selecting(200, lambda i: EDITED if away(i) else QUERY, page=lambda i: i - 98 if away(i) else 0)
    an = run(frames)
    assert kinds(an) == [FIRST] and records(an) == [(1, 6, 192, HIGHLIGHT)]


def test_a_name_that_alternates_between_two_known_ones_gives_no_record():
    """The tile of who speaks, in a meeting: initials and a name, another participant's every 3 s. The first swap
    gives a frame; from then on both are in a kept frame, and what a kept frame shows is not a text that changed."""
    def speaking(i):
        g = editor().copy()
        if blink(i):
            g[60:100, 560:624] = DARK[0]
            pixel_text(g, 570, 66, "CD", 255 - DARK[0], 4)
        pixel_text(g, 556, 100, "GUEST FOUR" if blink(i) else "GUEST ONE", DARK[1])
        return g

    an = run([speaking(i) for i in range(200)])
    assert kinds(an) == [FIRST, (8, "settled", None)] and an.masked_blocks == []


def test_a_text_typed_for_a_while_is_noted_until_its_last_version_starts():
    """Other letters at every sample from 100 on, in no frame, and the last ones stay from ``last`` on: they give
    a frame that starts there. The ones before it count when they were there for more than the settle time."""
    typed = [QUERY[:3] + LOG[2 * v:2 * v + 2] for v in range(1, 5)]
    # the selection, which ends at 96, is in the same entry
    for last, rec in ((102, (1, 6, 96, HIGHLIGHT)), (103, (1, 6, 103, LETTERS))):
        an = run(selecting(140, lambda i: QUERY if i < 100 else typed[min(i, last) - 100]))
        assert kinds(an) == [FIRST, (last + 2, "settled", None)] and an.decisions[1].start_sample == last
        assert records(an)[0] == rec


def test_an_entry_that_the_rounding_to_ms_leaves_empty_is_left_out():
    # at 3 samples a second the last sample of a 41.667 s range is at 41.667 s: nothing is left of what was seen
    # there alone, and a period without a length is not an entry (contracts.check_frames wants start < end)
    p = effective_frame_params({"sample_fps": 3})
    an = run([editor(EDITED if i >= 119 else QUERY, 4 * blink(i + 1, 9)) for i in range(126)], p)
    assert kinds(an) == [(3, "first", None), (122, "settled", None)]
    # selected again at 116 and unselected at 125: 3 samples and 1, where the settle time takes more than 3
    assert records(an) == [(1, 8, 107, HIGHLIGHT)]
    # the engine notes nothing of one sample: such an entry is put in by hand, to see that it is left out
    an.masked_blocks.append({"n": 2, "k0": 125, "k1": 126, "box": an.masked_blocks[0]["box"], "cls": HIGHLIGHT})
    times = [[(b["n"], b["start"], b["end"]) for b in an.masked_blocks_s(0, end, an.masked_blocks)]
             for end in (42_000, 41_667)]
    assert times == [[(1, 2.667, 35.667), (2, 41.667, 42.0)], [(1, 2.667, 35.667)]]


def test_masked_blocks_are_deterministic_and_keep_the_capture_bound():
    frames = selecting(260, lambda i: EDITED if i >= 120 else QUERY, page=lambda i: int(i >= 200))
    a, b = run(frames), run(frames)
    assert a.decisions == b.decisions and a.rows == b.rows and a.masked_blocks == b.masked_blocks
    an, low = Analyzer(P, (AW, AH)), 0
    for f in frames:
        assert all(d.sample >= low for d in an.push(f))        # the spool may have dropped what is older
        low = an.min_capture_sample()
    assert all(d.sample >= low for d in an.finish()) and an.decisions == a.decisions


def test_without_the_comparison_there_are_no_blocks():
    frames = selecting(260, lambda i: EDITED if i >= 120 else QUERY, panel=lambda i: i >= 200)
    for p in (OFF, NO_MASK):
        an = run(frames, p)
        assert not an.blocks_on and an.blocks == [] and an.masked_blocks == []
        assert not any("block" in r[18] for r in an.rows)


# --- masked blocks: the comparison ------------------------------------------------------------------

def compare(cur, ref, box=(192, 144, 336, 192), **kw):
    x0, y0, x1, y1 = box
    b = Block(cells=np.zeros((45, 80), bool), box=box, active=np.ones((y1 - y0, x1 - x0), bool))
    return BlockComparator(P, Comparator(P, AW, AH)).classify(cur, ref, b, **kw)


@pytest.mark.parametrize("theme", [DARK, LIGHT, INVERTED], ids=["dark", "light", "inverted letters"])
def test_block_comparison_tells_a_highlight_from_other_letters(theme):
    plain, selected = editor(theme=theme), editor(sel=4, theme=theme)
    assert compare(plain, plain).cls == SAME
    for a, b in ((plain, selected), (selected, plain), (selected, editor(sel=1, theme=theme))):
        assert compare(a, b).cls == HIGHLIGHT
    for sel_a, sel_b in ((0, 0), (4, 0), (0, 4), (4, 4), (2, 3)):
        v = compare(editor(EDITED, sel_a, theme), editor(QUERY, sel_b, theme))
        assert v.cls == LETTERS and inside(v.bbox, (200, 160, 326, 184), slack=2)


def test_block_comparison_leaves_the_pointer_and_a_few_characters_alone():
    g = editor()
    assert compare(pointer(g, 240, 160), g).cls == SAME
    one = editor(QUERY[:3] + ("WHERE S.MONTH = 9",) + QUERY[4:])      # up to ~4 characters pass for a cursor
    assert compare(one, g).cls == SAME


def test_block_comparison_finds_other_words_under_a_faint_highlight_when_asked_to():
    """A line in a faint highlight is a soft change for the comparison of two frames: weak px and no strong ones.
    Other words in that line are part of it (one component, of which they are a small part). Asked whether the
    block changed, that is the same; asked whether one image shows the text of the other, it is letters."""
    frames = Comparator(P, AW, AH)
    plain, faint, other = editor(), editor(sel=1, theme=FAINT), editor(RENAMED, 1, FAINT)
    assert frames.classify(editor(RENAMED), plain).cls == CHANGE                 # more than a cursor
    assert frames.classify(other, plain).cls == frames.classify(faint, plain).cls == SAME
    for a, b in ((other, plain), (plain, other), (editor(RENAMED), editor(SPLIT, 1, FAINT))):
        v = compare(a, b, soft=True)
        assert compare(a, b).cls == SAME and v.cls == LETTERS and inside(v.bbox, (200, 149, 326, 155), slack=1)
    for a, b in ((pointer(other, 240, 160, 255), plain), (other, pointer(plain, 300, 165, 255)),
                 (pointer(other, 240, 160, 255), pointer(plain, 300, 165, 255))):
        assert frames.classify(a, b).cls == CURSOR                               # a pointer in one of the two, in both
        assert compare(a, b).cls == SAME and compare(a, b, soft=True).cls == LETTERS
    # four other characters: their px are part of the soft change, not of the cursor. ``speck`` has a second soft
    # change, of one px: it is enough that one of them is larger than a cursor
    few = editor((QUERY[0][:-4] + "WZQX",) + QUERY[1:], 1, FAINT)
    speck = few.copy()
    speck[182, 330] += 20
    for a, b in ((few, pointer(plain, 300, 168, 255)), (pointer(plain, 230, 175, 255), few),
                 (speck, pointer(plain, 300, 168, 255))):
        assert frames.classify(a, b).cls == CURSOR
        assert compare(a, b).cls == SAME and compare(a, b, soft=True).cls == LETTERS
    for a, b in ((pointer(faint, 240, 160, 255), plain), (faint, pointer(plain, 300, 165, 255)),
                 (pointer(faint, 240, 160, 255), pointer(plain, 300, 165, 255))):
        assert frames.classify(a, b).cls == CURSOR                               # and the same words under it
        assert compare(a, b).cls == compare(a, b, soft=True).cls == SAME
    for a, b in ((faint, plain), (plain, faint), (pointer(faint, 240, 160), plain), (plain, plain)):
        assert compare(a, b).cls == compare(a, b, soft=True).cls == SAME         # the highlight alone, a pointer
    one = editor(QUERY[:3] + ("WHERE S.MONTH = 9",) + QUERY[4:])                 # and what passes for a cursor
    assert compare(one, plain, soft=True).cls == compare(faint, one, soft=True).cls == SAME
    for a, b in ((editor(sel=4), plain), (editor(EDITED, 2), editor(QUERY, 3))):                 # a change: as ever
        assert compare(a, b, soft=True) == compare(a, b)


def test_block_comparison_leaves_what_is_not_text_alone():
    g = editor()
    ring_box = (536, 32, 640, 120)
    assert compare(editor(ring=True), g, ring_box).cls == OTHER
    low = (192, 240, 336, 288)                                       # a progress bar, in an empty place
    assert compare(block(g, 200, 260, 90, 6, 120), block(g, 200, 260, 40, 6, 120), low).cls == OTHER
    rng = np.random.default_rng(8)                                   # a photo, darker or moved, has no flat background
    photo = np.kron(rng.integers(40, 200, (20, 40)), np.ones((6, 6))).astype(np.uint8)
    a, b, c = (g.copy() for _ in range(3))
    a[144:192, 192:336], b[144:192, 192:336] = photo[:48, :144], photo[30:78, 40:184]
    c[144:192, 192:336] = photo[:48, :144] // 2
    assert compare(a, b).cls == compare(a, c).cls == OTHER


def test_block_comparison_takes_a_text_for_letters_where_the_other_image_has_a_photo():
    photo, empty = with_photo(editor()), editor(())
    for text in (editor(), editor(sel=4), editor(EDITED, sel=2)):
        v = compare(text, photo)
        assert v.cls == LETTERS and inside(v.bbox, (192, 144, 336, 192), slack=0)
        # the photo that takes its place is no text to keep. Asked whether the two are one screen, they are not
        assert compare(photo, text).cls == OTHER and compare(photo, text, either=True) == v
    for either in (False, True):                                                 # no letters in either of them
        assert compare(empty, photo, either=either).cls == compare(photo, empty, either=either).cls == OTHER


def test_block_comparison_leaves_a_ring_of_two_lines_alone():
    around = (232, 48, 296, 112)
    for r in (7, 9):
        on, off = speaker(editor(), True, r), speaker(editor(), False, r)
        assert compare(on, off, around).cls == compare(off, on, around).cls == OTHER


def test_block_comparison_asks_more_only_of_a_hollow_component():
    """``_differ_as_texts``, which tells a text from the top of a ring of two lines, is asked only of a component that
    leaves the middle of its box alone, as a ring or a border does. Asked of every component it would lose short
    texts: against an empty place the rows must go up and down 8 times (the four lines of a ring make 7), and
    "DESC" makes 7."""
    def last(line):
        return editor(QUERY[:4] + (line,))
    assert compare(last("UNION"), last("FETCH")).cls == LETTERS
    for word in ("LIMIT", "DESC"):                                                # 9 times and 7
        assert compare(last(word), last("")).cls == compare(last(""), last(word)).cls == LETTERS
    ring, word = np.zeros((24, 24), bool), np.zeros((7, 24), bool)
    ring[2:22, 2:22], ring[5:19, 5:19], word[:, ::2] = True, False, True
    assert BlockComparator._is_hollow(ring) and not BlockComparator._is_hollow(word)
    ring[11, 11] = True                                                           # a px of its own in the middle
    assert not BlockComparator._is_hollow(ring)


def test_block_comparison_keeps_a_short_text_at_the_end_of_a_line_that_appears_with_it():
    """The side of a box with a short text in its corner: the px of the two leave the middle of their box alone, as
    a ring does, but they are a straight line with all the rest at one end of it."""
    empty = editor(())
    # the left side with the text at its top, then the right side with the text at its bottom
    for x, y in ((200, 149), (219, 182)):
        box = empty.copy()
        box[146:190, x] = 120
        pixel_text(box, 204, y, "128", 200)
        assert compare(box, empty).cls == compare(empty, box).cls == LETTERS
    flag, ring = np.zeros((40, 12), bool), np.zeros((24, 24), bool)
    flag[:, 0], flag[3:8], ring[2:22, 2:22], ring[5:19, 5:19] = True, True, True, False
    assert not BlockComparator._is_hollow(flag)
    ring[:, 14:] = False                           # a ring cut by the edge of the block is hollow all the same
    assert BlockComparator._is_hollow(ring[2:22, 2:14])


def test_hot_tracker_tells_what_keeps_a_cell_hot():
    t, c = _tracker()
    z = np.zeros((45, 80), bool)
    recur, duty, tick, both = (z.copy() for _ in range(4))
    recur[20, 40] = duty[5, 5] = tick[40, 70] = both[30, 10] = True
    for p in range(1, 121):
        now = p % 6 == 0
        cells = duty | (recur | both if now else z)
        t.add_pair(p, cells, 0.001, duty, recur | both if now else z, tick | both if p % 10 < 2 else tick)
        if p == 100:
            m = t.mask_for(p - t.H - t.m).copy()
            high_duty, ticker = t.high_duty.reshape(45, 80).copy(), t.ticker.reshape(45, 80).copy()
    assert m[20, 40] and m[5, 5] and m[40, 70] and m[30, 10]
    assert high_duty[5, 5] and high_duty.sum() == 1            # a webcam; a block with such a cell is not compared
    assert ticker[40, 70] and ticker.sum() == 1                # a clock; where a pointer passes by is no ticker


# --- params -----------------------------------------------------------------------------------

def test_effective_params_defaults_and_idempotent():
    p = effective_frame_params(None)
    assert p == effective_frame_params(p) == effective_frame_params({})
    assert p["sensitivity"] == "normal" and p["t_lo"] == 16 and p["sample_fps"] == OUTPUT_DEFAULTS["sample_fps"]
    assert set(DEDUP_DEFAULTS) <= set(p) and set(OUTPUT_DEFAULTS) <= set(p)
    json.dumps(p, allow_nan=False)
    assert "sequential" not in p


def test_effective_params_aliases_presets_and_validation():
    p = effective_frame_params({"sensitivity": "high", "settle": 0.5, "motion_interval": 2, "cursor_size": 0.06,
                                "ignore_region": "0.8,0.75,0.2,0.25", "no_revisit": True, "start": 10, "end": 70.5,
                                "sequential": True, "max_edge": 5000, "jpeg_q": 9, "sample_fps": None})
    assert (p["t_lo"], p["t_hi"]) == (SENSITIVITY_PRESETS["high"]["t_lo"], SENSITIVITY_PRESETS["high"]["t_hi"])
    assert p["settle_s"] == 0.5 and p["motion_interval_s"] == 2.0
    assert p["cursor_h_frac"] == 0.06 and p["cursor_w_frac"] == pytest.approx(0.04)
    assert p["ignore_regions"] == [[0.8, 0.75, 0.2, 0.25]] and p["revisit"] is False
    assert p["range"] == [10.0, 70.5] and p["sequential"] is True
    assert p["max_edge"] == 2000 and p["jpeg_q"] == 5 and p["sample_fps"] == 2.0
    assert "sequential" not in frame_params_for_output(p)
    assert effective_frame_params(p) == p
    with pytest.raises(ValueError):
        effective_frame_params({"no_such_param": 1})
    assert effective_frame_params({"no_such_param": 1, "t_lo": 14}, strict=False)["t_lo"] == 14
    with pytest.raises(ValueError):
        effective_frame_params({"sensitivity": "extreme"})
    with pytest.raises(ValueError):
        effective_frame_params({"range": [30, 10]})
    with pytest.raises(ValueError):
        effective_frame_params({"ignore_regions": [[0.5, 0.5, 0.0, 0.1]]})


def test_effective_params_ignore_timeline():
    p = effective_frame_params({"ignore_timeline": [{"start": 12, "end": 30.5, "region": "0.85,0,0.15,0.15"},
                                                    [0, 12, *CORNER], (0, 12, *CORNER)]})
    assert p["ignore_timeline"] == [[0.0, 12.0, *CORNER], [12.0, 30.5, *CORNER]]   # sorted, duplicates dropped
    assert effective_frame_params(p) == p and frame_params_for_output(p)["ignore_timeline"] == p["ignore_timeline"]
    json.dumps(p, allow_nan=False)
    # absent or empty: no key at all, so the frames key of the runs without a timeline does not change
    assert "ignore_timeline" not in effective_frame_params({"ignore_timeline": []})
    assert effective_frame_params({"ignore_timeline": None}) == effective_frame_params({})
    assert effective_frame_params({"ignore_timeline": [[0, 1, *CORNER]], "x": 1}, strict=False)["ignore_timeline"]
    for bad in ([[5, 5, *CORNER]], [[-1, 5, *CORNER]], [[0, 5, 0.9, 0.0, 0.2]], [{"start": 0, "end": 5}],
                [{"start": 0, "end": 5, "region": CORNER, "x": 1}], "0,5,0,0,1,1", [[0, 5, 0.5, 0.5, 0.0, 0.1]],
                [[0, float("nan"), *CORNER]], [[True, 5, *CORNER]]):
        with pytest.raises(ValueError):
            effective_frame_params({"ignore_timeline": bad})


def test_static_mask_and_cells_roundtrip():
    m = static_mask_from_regions([[0.5, 0.5, 0.25, 0.25]], 640, 360)
    assert m.sum() == 160 * 90 and m[180, 320] and not m[179, 319]
    assert static_mask_from_regions([], 640, 360) is None
    rng = np.random.default_rng(4)
    cells = rng.random((45, 80)) < 0.3
    assert np.array_equal(unpack_cells(pack_cells(cells), (45, 80)), cells)


# --- density, suggestions, matching ------------------------------------------------------------------

def test_density_report():
    caps = [0, 1000, 2000] + [70000 + 1500 * i for i in range(20)]
    d = density_report(caps, (0, 120000))
    assert d["frames_per_min"] == round(23 / 2, 1) and d["max_per_min"] == 20 and d["max_window"][0] == 70.0


def test_suggest_ignore_finds_recurrent_region():
    boxes = [[0.82, 0.1, 0.15, 0.2]] * 12 + [[0.1, 0.2, 0.5, 0.5]] * 3 + [[0.83, 0.12, 0.14, 0.18]] * 5
    s = suggest_ignore(boxes, 21, P, (1 / 80, 1 / 45))
    assert len(s) == 1 and s[0]["explains"] == round(17 / 21, 2)
    x, y, w, h = s[0]["region"]
    assert x <= 0.82 and y <= 0.1 and x + w >= 0.97 and y + h >= 0.3
    assert suggest_ignore(boxes[:5], 21, P, (1 / 80, 1 / 45)) == []


def test_match_events():
    m = match_events([(0.0, 0.0), (9.5, 10.0), (20.0, 21.0), (40.0, 40.5)], [0.0, 10.0, 20.0, 30.0], 1.0)
    assert m["missed"] == [30.0] and m["extra"] == [40.5] and m["recall"] == 0.75


def test_params_read_back_from_an_older_document_have_the_later_switches_off():
    """A frames.json or a run.json of an older version has no key for a switch that came later (``block_compare`` in
    dedup-1.3, ``union`` in dedup-1.4): its frames were made without it, and today's default would make other ones."""
    old = {k: v for k, v in frame_params_for_output(P).items() if not k.startswith("block_") and k != "union"}
    assert effective_frame_params(stored_frame_params(old)) == {**OFF, "union": False}
    assert stored_frame_params(P) == P and stored_frame_params(OFF) == OFF        # a switch that is there stays
    before_the_union = {k: v for k, v in frame_params_for_output(P).items() if k != "union"}     # dedup-1.3
    assert effective_frame_params(stored_frame_params(before_the_union)) == {**P, "union": False}


def test_params_live_in_a_numpy_free_module():
    """prepare.py computes the frames cache key on a warm run without importing numpy:
    effective_frame_params lives in va.frame_params and dedup/extract re-export the same objects."""
    from va import extract, frame_params
    import va.dedup as dedup
    assert dedup.effective_frame_params is frame_params.effective_frame_params is extract.effective_frame_params
    assert dedup.frame_params_for_output is frame_params.frame_params_for_output
    assert dedup.EXEC_KEYS == frame_params.EXEC_KEYS == ("sequential",)
    assert frame_params.effective_frame_params({}) == P
