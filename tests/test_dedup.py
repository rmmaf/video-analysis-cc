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


def pointer(g, x, y):
    """Arrow-like pointer, 7x11 px (cursor-sized at 640x360)."""
    out = g.copy()
    for i in range(11):
        out[y + i, x:x + max(1, min(7, i // 1 - 2) if i > 2 else 1)] = 0
    out[y:y + 11, x] = 0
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
DARK, LIGHT = (30, 200, 75, 200), (250, 40, 190, 40)     # background, text, and both of them where it is selected
INVERTED = (250, 40, 60, 250)
OFF = effective_frame_params({"block_compare": False})
NO_MASK = effective_frame_params({"hot_mode": "off"})
TEXT_BOX = (196, 147, 326, 189)                           # where editor() puts the text and its selection


@lru_cache(maxsize=None)
def editor(text=QUERY, sel=0, theme=DARK, page=0, panel=False, ring=False, icon=False):
    """A code editor, 640x360: a menu, ``text`` with its first ``sel`` lines selected, a list on the right that is
    another one on each ``page``, a small panel that opens under it and a participant with a speaking ring."""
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
        g[95:104, 548:551] = g[95:98, 545:554] = 160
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


def test_an_edit_of_a_masked_text_gets_its_own_frame():
    frames = selecting(260, lambda i: EDITED if i >= 120 else QUERY)
    an = run(frames)
    assert kinds(an) == [FIRST, (122, "settled", None)] and an.decisions[1].start_sample == 120
    x, y, w, h = an.decisions[1].bbox                          # the change is the edited words, not the block
    assert inside((x * AW, y * AH, (x + w) * AW, (y + h) * AH), TEXT_BOX) and h * AH <= 16
    assert [r[:1] + r[3:] for r in records(an)] == [(1, HIGHLIGHT), (2, HIGHLIGHT)]
    assert kinds(run(frames, OFF)) == [FIRST]                  # masked to the end: the edit is in no image
    events = {r[0]: r[18] for r in an.rows if r[18]}
    assert events[120] == "block_new" and events[122] == "commit_block" and an.frame_tags[122] == "F0002"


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
    # from 24 s on the screen often shows another version than the one of the last frame: the record says so
    assert records(an) == [(4, 48, 200, LETTERS)]


@pytest.mark.parametrize("what", ["ring", "icon"])
def test_a_ring_or_an_icon_gives_no_frame_and_no_record(what):
    frames = [editor(**{what: bool(blink(i, 5))}) for i in range(200)]
    an = run(frames)
    assert kinds(an) == [FIRST] and an.masked_blocks == []
    if what == "ring":                                         # (the icon is as small as a cursor)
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


def test_an_edit_seen_before_makes_a_revisit_of_the_edited_screen():
    frames = selecting(300, lambda i: EDITED if i >= 120 else QUERY, page=lambda i: int(180 <= i < 220))
    assert kinds(run(frames)) == [FIRST, (122, "settled", None), (182, "settled", None), (222, "settled", 2)]


def test_an_edit_next_to_a_change_around_it_makes_one_frame():
    # the panel opens 0.5 s after the edit: the frame of the panel shows the edit too
    frames = selecting(260, lambda i: EDITED if i >= 120 else QUERY, panel=lambda i: i >= 121)
    assert kinds(run(frames)) == [FIRST, (123, "settled", None)]
    # a list that scrolls next to it from 50 to 60 s, already in the backoff of motion: the edit waits 3 s at most
    frames = selecting(260, lambda i: EDITED if i >= 110 else QUERY, page=lambda i: min(20, max(0, i - 99)))
    an = run(frames)
    assert kinds(an)[1:3] == [(106, "motion", None), (113, "settled", None)] and an.decisions[2].start_sample == 110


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


def test_the_backoff_of_a_place_outlives_a_new_page():
    # another screen every 20 s, with the panel always in the same place
    an = run([editor(LOG[i // 6:i // 6 + 5], page=i // 40, theme=(DARK, LIGHT)[i // 40 % 2]) for i in range(480)])
    assert len(an.hot.cuts) == 11
    by_block = [r[0] / 2 for r in an.rows if "commit_block" in r[18]]
    assert 8 <= len(by_block) <= 12 and by_block[-1] < 100     # not 6 or 7 more on each page


@pytest.mark.parametrize("live", ["webcam", "clock"])
def test_a_block_with_a_webcam_or_a_clock_is_not_compared(live):
    rng = np.random.default_rng(5)
    frames = []
    for i in range(240):
        g = editor(EDITED if i >= 120 else QUERY, 4 * blink(i)).copy()
        if live == "webcam":
            g[150:190, 250:330] = rng.integers(0, 255, (40, 80), dtype=np.uint8)
        else:
            for j, ch in enumerate(f"{(i + 1) // 2 % 60:02d}"):    # inside the selection, not in step with it
                g[152:159, 312 + 7 * j:318 + 7 * j][_timer_glyph(ch)] = 250
        frames.append(g)
    an = run(frames)
    assert kinds(an) == kinds(run(frames, OFF)) and an.masked_blocks == [] and an.blocks == []
    assert max(an.hot_fracs) > 0


def test_a_pointer_over_the_block_does_not_change_what_is_seen():
    def moving(i, g):
        return pointer(g, 205 + (i * 53) % 90, 150 + (i * 31) % 24)
    an = run([moving(i, g) for i, g in enumerate(selecting(240))])
    assert kinds(an) == [FIRST] and {r[3] for r in records(an)} == {HIGHLIGHT}
    an = run([moving(i, g) for i, g in enumerate(selecting(240, lambda i: EDITED if i >= 120 else QUERY))])
    assert kinds(an)[:2] == [FIRST, (122, "settled", None)] and len(an.decisions) == 2


def test_an_ignored_region_takes_the_block_out():
    p = effective_frame_params({"ignore_regions": [[0.3, 0.38, 0.22, 0.17]]})
    an = run(selecting(240, lambda i: EDITED if i >= 120 else QUERY), p)
    assert kinds(an) == [FIRST] and an.masked_blocks == []


def test_masked_blocks_stay_inside_their_frames():
    frames = selecting(300, lambda i: EDITED if i >= 120 else QUERY, page=lambda i: int(i >= 200))
    an = run(frames)
    out = an.masked_blocks_s(10_000, 160_000)
    starts = [d.start_sample for d in an.decisions] + [300]
    assert [b["n"] for b in out] == [1, 2, 3] and {b["observed"] for b in out} == {"highlight"}
    for b, r in zip(out, an.masked_blocks):
        assert starts[b["n"] - 1] <= r["k0"] < r["k1"] <= starts[b["n"]]
        assert b["start"] == 10 + r["k0"] / 2 and b["end"] == 10 + r["k1"] / 2
        x, y, w, h = b["bbox"]
        assert inside((x * AW, y * AH, (x + w) * AW, (y + h) * AH), TEXT_BOX, slack=1)
    assert run(frames, OFF).masked_blocks_s(0, 150_000) == []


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

def _block(box=(192, 144, 336, 192)):
    x0, y0, x1, y1 = box
    return Block(cells=np.zeros((45, 80), bool), box=box, active=np.ones((y1 - y0, x1 - x0), bool))


def compare(cur, ref, box=(192, 144, 336, 192)):
    return BlockComparator(P, Comparator(P, AW, AH)).classify(cur, ref, _block(box))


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
            busy = t.busy.reshape(45, 80)
    assert m[20, 40] and m[5, 5] and m[40, 70] and m[30, 10]
    assert busy[5, 5] and busy[40, 70] and not busy[20, 40] and not busy[30, 10]   # a pointer passes by: no ticker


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


def test_params_live_in_a_numpy_free_module():
    """prepare.py computes the frames cache key on a warm run without importing numpy:
    effective_frame_params lives in va.frame_params and dedup/extract re-export the same objects."""
    from va import extract, frame_params
    import va.dedup as dedup
    assert dedup.effective_frame_params is frame_params.effective_frame_params is extract.effective_frame_params
    assert dedup.frame_params_for_output is frame_params.frame_params_for_output
    assert dedup.EXEC_KEYS == frame_params.EXEC_KEYS == ("sequential",)
    assert frame_params.effective_frame_params({}) == P
