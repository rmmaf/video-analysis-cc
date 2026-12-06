"""Webcam mask with DeepFace (YuNet detector), for the video-analysis skill.

Looks for faces that move (a photo does not move) and stay in the same place in at least
half of the samples. Around each one, finds the camera window: in the median of the frames
where it appears, the 16:9 (or 4:3) rectangle with an edge on all four sides and a plain
background outside. Without a clear window, it uses the face's proportions. A face present
in 30% to 50% of the samples (a camera that disappears when the layout changes) only counts
with its window found. Prints the regions in the format of ignore_region.

YuNet keeps the faces with a score of 0.85 or more; DeepFace uses 0.9, and the environment variable
yunet_score_threshold changes the value. In a 28-min Teams call, checked by eye on 60 frames, 0.9
left out 16 of 303 faces, 15 of them with a score between 0.86 and 0.89, and the timeline covered
92% of the webcams. With 0.85 it covered 98%, and no region fell on the shared screen. In 4 more
recordings (2 h 18 min, 1080p and 720p), the 94 regions at 0.85 all came from real faces: webcams,
profile photos and the camera of a room. The band from 0.85 to 0.9 also catches what is not a face
(percentage badges on a slide, up to 0.89), but in one sample only: what holds that back is the span
rule (3 samples in the same place, with motion), not the score. The variable takes values from 0.75
to less than 1, written with a decimal point (0.9): below that more false faces get in, and with 1
YuNet finds no face at all. With another value, the script exits with an error before loading DeepFace.

With --timeline, it also writes the timeline: each camera window only during the spans when the face
is in it, for the skill's --ignore-timeline (prepare.py). So the mask follows the layout changes
(camera only -> shared screen -> gallery). A span is a run of samples with the face in the same
place (up to 3 misses in a row do not cut it), with at least 3 of them and with the face moving; it
goes from 1 step (2 s) before the first to 1 step after the last. It does not need the minimum
presence of the fixed mode. The time of each sample is the frame's timestamp (pts), which is also
right in a variable frame rate (VFR) video; frame / average rate puts the span elsewhere in the video.

With --probe N, a probe runs before the scan: the video in N equal parts and one sample from each.
If no face appears in the same place in at least 2 samples, there is no webcam: the timeline comes
out empty, with "scan": "probe", and the scan every 2 s never starts. With a face, the full scan
follows, and the timeline comes out with "scan": "full". The samples come from a seek to the middle
of each part, checked against the timestamp of the frame read: OpenCV seeks by frame count, which in
a VFR video lands in another part or past the end. The parts left without a sample get one from a
pass from start to end, without seeking. If even then the samples do not cover the video (it does
not open, or the pass stops before the end), the probe does not count: the full scan follows.
With N below 2 (prepare.py asks for 1 on a video of up to 10 s), the probe does not run: one sample
cannot show the face in 2, and the scan of a short video costs little.

The skill runs this script on its own: prepare.py calls it with the Python of the DeepFace
environment (%USERPROFILE%\\deepface-env, or the variable VA_DEEPFACE_ENV), with --probe and
--watch-stdin, and keeps the timeline in the video's cache. The environment is made by the skill's
setup (/video-analysis setup, which runs check_environment.py --install-deepface): a separate Python
environment, with deepface==0.0.104 and the YuNet weights (for another folder: DEEPFACE_HOME). By hand:
  %USERPROFILE%\\deepface-env\\Scripts\\python webcam_mask.py VIDEO --timeline OUT.json

Usage: python webcam_mask.py VIDEO [--tiles overlap|grid|frame] [--samples N] [--probe N]
                                   [--json OUT] [--timeline OUT.json] [--debug FOLDER]
                                   [--watch-stdin]
  --tiles overlap  640x540 tiles overlapping by half: 15 in a 1080p frame (default)
  --tiles grid     640x540 tiles side by side: 6 in a 1080p frame
  --tiles frame    the whole frame in one call; DeepFace shrinks it to 640 px on a side,
                   and small faces are no longer found
  --samples N      only N samples spread over the video, with seeks, instead of one
                   every 2 s from start to end (for the timeline, use the default: with
                   samples far apart, the starts and ends of the spans are imprecise)
  --probe N        a probe of N samples first; without a face, it stops without the scan (above)
  --timeline OUT.json  the timeline, in the format of the skill's --ignore-timeline
  --debug FOLDER   saves, for each face, the median with the face (yellow), the window
                   found (green) and the region from the face's proportions (red)
  --watch-stdin    exits (code 3) when standard input closes: prepare.py passes it, with a
                   pipe open on it, so that the script does not go on alone if prepare.py dies
VIDEO is the file's path; if no file has that name, it is taken as a wildcard (* ?),
for names with decomposed accents.
The timings and the groups of faces go to standard error.
"""
import time

T_START = time.perf_counter()

import argparse  # noqa: E402
import glob  # noqa: E402
import json  # noqa: E402
import math  # noqa: E402
import os  # noqa: E402
import sys  # noqa: E402
import threading  # noqa: E402

import cv2  # noqa: E402
import numpy as np  # noqa: E402

# DeepFace writes emojis in its log, and the Windows console (cp1252) refuses them
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

STEP_S = 2.0       # one sample every 2 s
SCORE = 0.85       # YuNet's minimum score (DeepFace uses 0.9; see the top)
SCORE_MIN = 0.75   # lowest score accepted in yunet_score_threshold (see the top and min_score)
PRESENCE = 0.5     # a face in the same place in at least half of the samples,
PRESENCE_WINDOW = 0.3  # or in at least 30% of them, if the camera window is found,
LIVE = 2.0         # and that moves (mean difference above 2 grey levels): a photo does not move
TW, TH = 640, 540  # tiles of the frame: DeepFace's YuNet shrinks what is wider than 640 px

KEEP = 64          # frames kept, grey and reduced, to find the camera window
SMALL_H = 540      # height of those frames
EDGE = 16          # grey-level difference, 2 px apart, that counts as an edge
FLAT = 8           # below this the pixel is plain, like the background around the windows
CAND = 0.3         # share of edge, at the height of the face, for a column to be a candidate side
ACCEPT = 0.6       # minimum score of a window; below it, the face's proportions stay
ASPECTS = (("16:9", 16 / 9), ("4:3", 4 / 3))  # 4:3 wins only with a score 0.1 higher
REACH = (6, 3, 6, 7)   # how many faces away to look: left, top, right, bottom
MAX_AREA = 0.25    # a window larger than this (share of the frame) is not a camera window
MARGIN = 0.006     # margin around the window, share of the width: takes in the speaker's frame
MAX_GAP = 3        # timeline: up to 3 samples in a row without the face are still the same span
MIN_HITS = 3       # a span with fewer samples with the face than this is fleeting: left out
KEEP_G = 16        # frames kept per face (from its MIN_HITS-th sample on)
PROBE_HITS = 2     # probe: a face in the same place in 2 samples already calls for the full scan


def min_score(raw):
    """YuNet's minimum score: the one of the yunet_score_threshold variable (raw) or, without it, SCORE.
    Exits with an error if raw is not a number from SCORE_MIN to less than 1: with a low score YuNet sees
    faces in what is not one, and each false face that moves becomes an ignored region, which may hide
    the shared screen; with 1, it finds no face at all (its score goes up to 1)."""
    if raw is None:
        return SCORE
    try:
        v = float(raw)
    except ValueError:
        v = math.nan
    if not SCORE_MIN <= v < 1:   # NaN and infinities land here too
        sys.exit(f"yunet_score_threshold={raw!r}: use a number with a decimal point, from {SCORE_MIN} to less than 1"
                 f" (without the variable, {SCORE})")
    return v


def watch_stdin():
    """--watch-stdin: exits (code 3) when standard input reaches its end. prepare.py keeps a pipe open on
    it while it waits for the script. If prepare.py dies for good (from the Task Manager, say), it does not
    take the child process with it, but the pipe closes, and the script exits instead of going on alone
    with a scan that nobody will read. It starts before DeepFace loads, the slowest part of the start.
    It reads descriptor 0 with os.read, not sys.stdin: stopped inside the reader of sys.stdin, the thread
    would hold its lock, and Python, closing it at the end, would stop with a fatal error, with the
    timeline already written but an exit code other than 0, and prepare.py would drop the timeline."""
    def wait():
        try:
            while os.read(0, 4096):
                pass
        except OSError:
            pass
        print("standard input closed (prepare.py stopped): exiting", file=sys.stderr, flush=True)
        os._exit(3)

    threading.Thread(target=wait, name="watch-stdin", daemon=True).start()


if "--watch-stdin" in sys.argv[1:] and sys.stdin is not None:
    watch_stdin()

# DeepFace reads the score from this variable at each call; with a wrong score, the script exits before loading it
os.environ["yunet_score_threshold"] = str(min_score(os.environ.get("yunet_score_threshold")))
from deepface import DeepFace  # noqa: E402


def starts(length, size, step):
    """Starts of the tiles on one side of the frame; the last one touches the edge."""
    if length <= size:
        return [0]
    s = list(range(0, length - size + 1, step))
    if s[-1] != length - size:
        s.append(length - size)
    return s


def tiles(frame, mode):
    H, W = frame.shape[:2]
    if mode == "frame":
        return [(0, 0, frame)]
    sx, sy = (TW // 2, TH // 2) if mode == "overlap" else (TW, TH)
    return [(x, y, frame[y:y + TH, x:x + TW])
            for y in starts(H, TH, sy) for x in starts(W, TW, sx)]


def faces(frame, mode):
    for tx, ty, tile in tiles(frame, mode):
        for o in DeepFace.extract_faces(img_path=tile, detector_backend="yunet",
                                        enforce_detection=False, align=False):
            if o["confidence"] > 0:   # without a face, it returns the whole tile with confidence 0
                a = o["facial_area"]
                yield (tx + a["x"], ty + a["y"], a["w"], a["h"])


def iou(a, b):
    ix = max(0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    union = a[2] * a[3] + b[2] * b[3] - ix * iy
    return ix * iy / union if union > 0 else 0.0


def best_place(sample_faces):
    """Probe: (the largest number of samples with a face in the same place, the places with a face). The
    faces (x, y, w, h) of each sample go to the group of the first face with IoU >= 0.5, as in the scan."""
    groups = []   # [face, samples with it]
    for k, boxes in enumerate(sample_faces):
        for box in boxes:
            g = next((g for g in groups if iou(g[0], box) >= 0.5), None)
            if g is None:
                groups.append([box, {k}])
            else:
                g[1].add(k)
    return max((len(g[1]) for g in groups), default=0), len(groups)


def frame_s(cap, i, fps):
    """Time, in seconds, of the frame that cap has just read (its i-th): the frame's timestamp (pts),
    which is also right in a variable frame rate (VFR) video; without a timestamp (OpenCV gives 0 after
    the first frame), the count by the average rate, i / fps."""
    t = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
    return t if t > 0 or i == 0 or fps <= 0 else i / fps


def probe(path, duration, n, mode, fps):
    """Probe: the video in n equal parts and one sample from each part. Returns (found, info): found when
    a face appears in the same place in at least PROBE_HITS samples; info["complete"] says whether the
    samples cover the video. Without coverage the probe does not count, and the caller runs the scan.

    First, a seek to the middle of each part, checked against the timestamp of the frame read: OpenCV
    seeks by frame count, which in a variable frame rate (VFR) video does not match the time, and the
    read lands in another part or past the end. The frame read stays with the part it landed in. The
    parts left without a sample get one from a pass from start to end, without seeking: the first frame
    of each. A part without any frame (a still screen in a VFR video) has nothing to show beyond the
    frame before it and counts as covered, at the end too, if the still screen takes at most the last
    2 parts. The probe does not cover the video when the video does not open, when a frame found cannot
    be read, or when the pass stops early."""
    t0 = time.perf_counter()
    cell = duration / n
    taken = {}           # part -> faces of its frame

    def part(t):
        return min(n - 1, max(0, int(t / cell)))

    cap = cv2.VideoCapture(path, cv2.CAP_FFMPEG)
    try:
        for k in range(n if cap.isOpened() else 0):
            cap.set(cv2.CAP_PROP_POS_MSEC, (k + 0.5) * cell * 1000)
            ok, frame = cap.read()
            if ok:
                j = part(cap.get(cv2.CAP_PROP_POS_MSEC) / 1000)
                if j not in taken:
                    taken[j] = list(faces(frame, mode))
    finally:
        cap.release()
    walked, framed, last = len(taken) < n, set(), None   # framed: parts with some frame in the pass
    if walked:
        cap = cv2.VideoCapture(path, cv2.CAP_FFMPEG)
        try:
            i = 0
            while cap.isOpened() and len(taken) < n and cap.grab():
                last = frame_s(cap, i, fps)
                j = part(last)
                framed.add(j)
                if j not in taken:
                    ok, frame = cap.retrieve()
                    if ok:
                        taken[j] = list(faces(frame, mode))
                i += 1
        finally:
            cap.release()
    reached = part(last) if last is not None else -1
    tail = last is not None and last >= duration - 2 * cell
    covered = sum(1 for j in range(n) if j in taken or (j < reached and j not in framed) or (j > reached and tail))
    best, places = best_place([taken[j] for j in sorted(taken)])
    return best >= PROBE_HITS, {"targets": n, "samples": len(taken), "covered": covered,
                                "complete": covered == n and bool(taken), "walked": walked, "places": places,
                                "best_hits": best, "seconds": round(time.perf_counter() - t0, 1)}


def ratio_box(x, y, w, h):
    """From the face to the webcam frame by the proportions of video_to_slides (MIT)."""
    return x - 1.3 * w, y - 0.4 * h, x + 2.3 * w, y + 1.8 * h


def find_window(stack, face):
    """Finds the camera window around the face, in pixels of the frames of stack (k, H, W).

    In the median of the frames where the face appears, tries the rectangles around it with the
    shape of a video window (16:9; 4:3 only if it is clearly better) whose sides fall on straight
    lines or on the border of the frame. The score of a side is the share of it that is an edge,
    weighted by how plain the strip right outside it is, like the background around the windows;
    the score of the window is the mean of its four sides. Returns a dict with box (x0, y0, x1, y1)
    or None, score, aspect and, for --debug, med and off.
    """
    _, H, W = stack.shape
    fx, fy, fw, fh = face
    X0 = max(0, int(fx - REACH[0] * fw))
    X1 = min(W, int(math.ceil(fx + fw + REACH[2] * fw)))
    Y0 = max(0, int(fy - REACH[1] * fh))
    Y1 = min(H, int(math.ceil(fy + fh + REACH[3] * fh)))
    edges = (X0 == 0, Y0 == 0, X1 == W, Y1 == H)   # the side of the crop is the border of the frame
    med = np.median(stack[:, Y0:Y1, X0:X1], axis=0).astype(np.float32)
    out = {"box": None, "score": 0.0, "aspect": "", "med": med, "off": (X0, Y0)}
    h, w = med.shape
    a0, a1 = int(fx) - X0, int(math.ceil(fx + fw)) - X0   # columns of the face in the crop
    b0, b1 = int(fy) - Y0, int(math.ceil(fy + fh)) - Y0   # rows of the face in the crop
    dx = np.zeros((h, w), np.float32)
    dx[:, 1:-1] = np.abs(med[:, 2:] - med[:, :-2])
    dy = np.zeros((h, w), np.float32)
    dy[1:-1] = np.abs(med[2:] - med[:-2])
    ex, ey = dx >= EDGE, dy >= EDGE
    vx = ex.copy()                 # tolerates 1 px of jagged line
    vx[:, 1:] |= ex[:, :-1]
    vx[:, :-1] |= ex[:, 1:]
    vy = ey.copy()
    vy[1:] |= ey[:-1]
    vy[:-1] |= ey[1:]
    CX = np.vstack([np.zeros((1, w)), np.cumsum(vx, axis=0)])   # cumulative sums: the support
    CY = np.hstack([np.zeros((h, 1)), np.cumsum(vy, axis=1)])   # of a side in O(1)
    F = np.zeros((h + 1, w + 1))
    F[1:, 1:] = np.cumsum(np.cumsum(np.maximum(dx, dy) < FLAT, axis=0), axis=1)

    def flat(y0, y1, x0, x1, frame_outside):
        """Plain share of the strip; an empty strip counts as plain if it lies outside the frame."""
        y0, y1, x0, x1 = np.clip(y0, 0, h), np.clip(y1, 0, h), np.clip(x0, 0, w), np.clip(x1, 0, w)
        area = (y1 - y0) * (x1 - x0)
        s = F[y1, x1] - F[y0, x1] - F[y1, x0] + F[y0, x0]
        return np.where(area > 0, s / np.maximum(area, 1), 1.0 if frame_outside else 0.5)

    def candidates(cols, sup):   # columns with an edge at the height of the face and a local maximum within +-2 px
        return [c for c in cols if sup[c] >= CAND and sup[c] == sup[max(0, c - 2):c + 3].max()]

    sup = vx[b0:min(h, b1 + int(0.5 * fh))].mean(axis=0)   # face and neck
    lefts = candidates(range(a0), sup) + ([0] if edges[0] else [])
    rights = [c + 1 for c in candidates(range(a1, w), sup)] + ([w] if edges[2] else [])
    best = {}
    for L in lefts:
        for R in rights:
            ww = R - L
            if not 0.08 <= fw / ww <= 0.5:
                continue
            for name, ratio in ASPECTS:
                hh = int(round(ww / ratio))
                if not 0.08 <= fh / hh <= 0.7:
                    continue
                Ts = np.arange(max(0, b1 - hh), min(b0, h - hh) + 1)   # the face stays inside
                if len(Ts) == 0:
                    continue
                Bs = Ts + hh
                d, d2 = int(0.06 * hh), int(0.06 * ww)   # without the ends: rounded corners
                ti, bi, li, ri = Ts + d, Bs - d, L + d2, R - d2
                n = np.maximum(bi - ti, 1)
                one = np.ones(len(Ts))
                sides = [
                    one if L == 0 and edges[0] else (CX[bi, L] - CX[ti, L]) / n,
                    np.where((Ts == 0) & edges[1], 1.0, (CY[Ts, ri] - CY[Ts, li]) / (ri - li)),
                    one if R == w and edges[2] else (CX[bi, R - 1] - CX[ti, R - 1]) / n,
                    np.where((Bs == h) & edges[3], 1.0, (CY[Bs - 1, ri] - CY[Bs - 1, li]) / (ri - li)),
                ]
                outside = [flat(ti, bi, L - 5, L - 2, edges[0] and L == 0),
                           flat(Ts - 5, Ts - 2, li, ri, edges[1]),
                           flat(ti, bi, R + 2, R + 5, edges[2] and R == w),
                           flat(Bs + 2, Bs + 5, li, ri, edges[3])]
                score = sum(s * (0.5 + 0.5 * f) for s, f in zip(sides, outside)) / 4
                k = int(np.argmax(score))
                if name not in best or score[k] > best[name][0]:
                    best[name] = (float(score[k]), (L, int(Ts[k]), R, int(Bs[k])),
                                  sum(float(s[k]) >= 0.5 for s in sides))
    if not best:
        return out
    name = "16:9"
    if name not in best or ("4:3" in best and best["4:3"][0] >= best[name][0] + 0.1):
        name = "4:3"
    score, (L, T, R, B), strong = best[name]
    out["score"], out["aspect"] = score, name
    if score >= ACCEPT and strong >= 3 and (R - L) * (B - T) <= MAX_AREA * W * H:
        out["box"] = (X0 + L, Y0 + T, X0 + R, Y0 + B)
    return out


def live_runs(samples, crops):
    """Spans of a face for the timeline: (i0, i1, motion) with the indexes [i0, i1) of the samples
    with it. Up to MAX_GAP samples in a row without the face do not cut a span; a span stays when it
    has at least MIN_HITS samples and the face moves in it (a photo does not move)."""
    out, i0 = [], 0
    for j in range(1, len(samples) + 1):
        if j < len(samples) and samples[j] - samples[j - 1] <= MAX_GAP + 1:
            continue
        if j - i0 >= MIN_HITS:
            mv = float(np.mean([np.abs(p - q).mean() for p, q in zip(crops[i0:j], crops[i0 + 1:j])]))
            if mv >= LIVE:
                out.append((i0, j, mv))
        i0 = j
    return out


def merge_spans(spans):
    """Joins the nearly equal regions (the same window found from neighbouring faces, 1 or 2 px
    apart: IoU >= 0.8) into their union, then the spans of the same region that touch; in order of
    start."""
    clusters = []   # [union (x, y, w, h), its regions]
    for t in sorted(spans, key=lambda t: -t["hits"]):
        b = tuple(float(v) for v in t["region"].split(","))
        c = next((c for c in clusters if iou(c[0], b) >= 0.8), None)
        if c is None:
            clusters.append([b, [t["region"]]])
        else:
            x0, y0 = min(c[0][0], b[0]), min(c[0][1], b[1])
            x1, y1 = max(c[0][0] + c[0][2], b[0] + b[2]), max(c[0][1] + c[0][3], b[1] + b[3])
            c[0] = (x0, y0, x1 - x0, y1 - y0)
            c[1].append(t["region"])
    name = {r: "{:.3f},{:.3f},{:.3f},{:.3f}".format(*b) for b, members in clusters for r in members}
    out = []
    for t in sorted(spans, key=lambda t: (name[t["region"]], t["start"])):
        last = out[-1] if out else None
        if last and last["region"] == name[t["region"]] and t["start"] <= last["end"]:
            last["end"] = max(last["end"], t["end"])
            last["hits"] += t["hits"]
        else:
            out.append({**t, "region": name[t["region"]]})
    return sorted(out, key=lambda t: (t["start"], t["region"]))


def hms(t):
    t = int(round(t))
    return f"{t // 3600:02d}:{t % 3600 // 60:02d}:{t % 60:02d}"


def save_debug(path, win, face, ratio):
    """Median of the crop with the face (yellow), the window (green) and the proportions (red)."""
    img = cv2.cvtColor(win["med"].astype(np.uint8), cv2.COLOR_GRAY2BGR)
    ox, oy = win["off"]

    def rect(b, color):
        cv2.rectangle(img, (int(b[0] - ox), int(b[1] - oy)), (int(b[2] - ox) - 1, int(b[3] - oy) - 1),
                      color, 1)

    rect(ratio, (0, 0, 255))
    rect((face[0], face[1], face[0] + face[2], face[1] + face[3]), (0, 220, 255))
    if win["box"]:
        rect(win["box"], (0, 255, 0))
    cv2.imwrite(path, cv2.resize(img, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST))


def main():
    ap = argparse.ArgumentParser(description="Webcam mask with DeepFace (YuNet).")
    ap.add_argument("video")
    ap.add_argument("--tiles", choices=["overlap", "grid", "frame"], default="overlap")
    ap.add_argument("--samples", type=int, default=0)
    ap.add_argument("--probe", type=int, default=0)
    ap.add_argument("--json")
    ap.add_argument("--timeline")
    ap.add_argument("--debug")
    ap.add_argument("--watch-stdin", action="store_true")   # watch_stdin() has already started, at the top
    a = ap.parse_args()
    score = float(os.environ["yunet_score_threshold"])

    # the path as it is, before the wildcard: "[1]" in a file name is literal, not a glob character class
    found = [a.video] if os.path.isfile(a.video) else glob.glob(a.video)
    if len(found) != 1:
        sys.exit(f"expected one video, found {len(found)}: {a.video}")
    cap = cv2.VideoCapture(found[0], cv2.CAP_FFMPEG)
    if not cap.isOpened():
        sys.exit("OpenCV could not open the video")
    fps = cap.get(cv2.CAP_PROP_FPS)
    duration = cap.get(cv2.CAP_PROP_FRAME_COUNT) / fps if fps > 0 else 0.0

    def write_timeline(scan, probe_info, step_s, timeline):
        doc = {"video": os.path.abspath(found[0]), "made_by": "webcam_mask.py", "scan": scan, "probe": probe_info,
               "step_s": step_s, "tiles": a.tiles, "min_score": score, "duration_s": round(duration, 3),
               "ignore_timeline": [{"start": t["start"], "end": t["end"], "region": t["region"]} for t in timeline],
               "spans_info": timeline}
        with open(a.timeline, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=1, ensure_ascii=False)
        print(f"timeline: {len(timeline)} span(s) in {a.timeline}", file=sys.stderr)

    probe_info = None
    if a.probe > 0 and duration <= 0:
        print("probe: the video reports no duration; going on to the full scan", file=sys.stderr)
    elif 0 < a.probe < PROBE_HITS:
        print(f"probe: {a.probe} sample(s) cannot show a face in {PROBE_HITS}, so they cannot tell that there is"
              " no webcam; going on to the full scan (short video)", file=sys.stderr)
    elif a.probe > 0:
        cap.release()
        seen, probe_info = probe(found[0], duration, a.probe, a.tiles, fps)
        walk = ", with a pass from start to end (the seeks missed the time)" if probe_info["walked"] else ""
        print(f"probe: {probe_info['samples']} of {probe_info['targets']} samples{walk}, in"
              f" {probe_info['seconds']:.1f} s (minimum score {score}); {probe_info['places']} place(s) with a face,"
              f" the most seen in {probe_info['best_hits']} sample(s)", file=sys.stderr)
        if not probe_info["complete"]:
            print(f"incomplete probe: {probe_info['covered']} of {probe_info['targets']} parts of the video covered;"
                  " going on to the full scan", file=sys.stderr)
        elif not seen:
            print("no webcam found")
            print(f"no face in the same place in {PROBE_HITS} samples: skipping the full scan"
                  f" | total {time.perf_counter() - T_START:.1f} s | video {duration / 60:.1f} min", file=sys.stderr)
            if a.timeline:
                write_timeline("probe", probe_info, None, [])
            if a.json:
                with open(a.json, "w", encoding="utf-8") as fh:
                    json.dump({"video": found[0], "tiles": a.tiles, "min_score": score, "duration_s": duration,
                               "probe": probe_info, "regions": [], "groups": [], "timeline": []}, fh, indent=1)
            return
        cap = cv2.VideoCapture(found[0], cv2.CAP_FFMPEG)   # from the start again, for the scan
        if not cap.isOpened():
            sys.exit("OpenCV could not open the video")

    groups = []   # one group per face that stays in the same place
    store = []    # (sample, reduced grey frame), spread over the video
    st = {"n": 0, "calls": 0, "W": 0, "H": 0, "decode": 0.0, "detect": 0.0, "every": 1, "times": []}

    def add(frame, t):
        H, W = frame.shape[:2]
        st["W"], st["H"] = W, H
        st["calls"] += len(tiles(frame, a.tiles))
        st["times"].append(t)
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        n = st["n"]
        small = []

        def reduced():   # the reduced grey frame, made only once per sample
            if not small:
                s = min(1.0, SMALL_H / H)
                small.append(cv2.resize(gray, (round(W * s), round(H * s)), interpolation=cv2.INTER_AREA))
            return small[0]

        if n % st["every"] == 0:
            store.append((n, reduced()))
            if len(store) > KEEP:   # keeps half, still spread over the video
                del store[1::2]
                st["every"] *= 2
        for box in faces(frame, a.tiles):
            g = next((g for g in groups if iou(g["box"], box) >= 0.5), None)
            if g is None:
                g = {"box": box, "hits": set(), "samples": [], "boxes": [], "crops": [], "store": [], "every": 1}
                groups.append(g)
            if n in g["hits"]:
                continue          # the same face found in two tiles
            x, y, w, h = g["box"]
            g["hits"].add(n)
            g["samples"].append(n)
            g["boxes"].append(box)
            g["crops"].append(gray[y:y + h, x:x + w].astype(np.int16))
            # frames with this face, for the window of a camera seen little in the video
            k = len(g["samples"]) - MIN_HITS
            if k >= 0 and k % g["every"] == 0:
                g["store"].append((n, reduced()))
                if len(g["store"]) > KEEP_G:
                    del g["store"][1::2]
                    g["every"] *= 2
        st["n"] += 1

    t_loop = time.perf_counter()
    if a.samples > 0:
        if duration <= 0:
            sys.exit("the video reports no duration; run without --samples")
        for k in range(a.samples):
            t0 = time.perf_counter()
            cap.set(cv2.CAP_PROP_POS_MSEC, (k + 0.5) * duration / a.samples * 1000)
            ok, frame = cap.read()
            st["decode"] += time.perf_counter() - t0
            if ok:
                t0 = time.perf_counter()
                add(frame, (k + 0.5) * duration / a.samples)
                st["detect"] += time.perf_counter() - t0
    else:
        step_ms = STEP_S * 1000
        i, next_ms, t_ms = 0, 0.0, 0.0
        while True:
            t0 = time.perf_counter()
            ok, frame = cap.grab(), None
            if ok:
                t_ms = frame_s(cap, i, fps) * 1000
                if t_ms >= next_ms:
                    ok, frame = cap.retrieve()
                    # the next 2 s mark after this frame: in a VFR video a still screen has no frames,
                    # and the marks left behind do not turn into a burst of samples
                    next_ms = (math.floor(t_ms / step_ms) + 1) * step_ms
            st["decode"] += time.perf_counter() - t0
            if not ok:
                break
            if frame is not None:
                t0 = time.perf_counter()
                add(frame, t_ms / 1000)
                st["detect"] += time.perf_counter() - t0
            i += 1
        if duration <= 0:
            duration = t_ms / 1000
    cap.release()
    loop_s = time.perf_counter() - t_loop

    n, W, H = st["n"], st["W"], st["H"]
    if n == 0:
        sys.exit("no frame read")
    s = min(1.0, SMALL_H / H)
    m = MARGIN * W
    if a.debug:
        os.makedirs(a.debug, exist_ok=True)
    t_win = time.perf_counter()
    down = lambda v: math.floor(v * 1000) / 1000  # noqa: E731
    up = lambda v: min(1.0, math.ceil(v * 1000) / 1000)  # noqa: E731
    step_s = duration / a.samples if a.samples > 0 else STEP_S
    found_faces = []
    for i, g in enumerate(groups):
        c = g["crops"]
        moves = [float(np.abs(p - q).mean()) for p, q in zip(c, c[1:])]
        live = float(np.mean(moves)) if moves else 0.0
        presence = len(g["hits"]) / n
        x, y, w, h = (float(v) for v in np.median(g["boxes"], axis=0))
        runs = live_runs(g["samples"], c) if a.timeline else []
        box, how, win = ratio_box(x, y, w, h), "proportions", None
        if (live >= LIVE and presence >= PRESENCE_WINDOW) or runs or (a.debug and presence >= 0.1):
            # the frames with the face: the ones kept from the whole video or, if few, the face's own
            frames = [f for k, f in store if k in g["hits"]]
            if len(frames) < 8:
                frames = [f for _, f in g["store"]] or frames or [f for _, f in store]
            win = find_window(np.stack(frames), (x * s, y * s, w * s, h * s))
            if win["box"]:
                x0, y0, x1, y1 = (v / s for v in win["box"])
                box, how = (x0 - m, y0 - m, x1 + m, y1 + m), f"window {win['aspect']}, score {win['score']:.2f}"
            else:
                how += f", no window (best score {win['score']:.2f})"
        # half of the samples is enough; from 30% to 50%, only with the camera window found
        keep = live >= LIVE and (presence >= PRESENCE or (
            presence >= PRESENCE_WINDOW and win is not None and win["box"] is not None))
        if a.debug and win is not None:
            save_debug(os.path.join(a.debug, f"face_{i:02d}_{presence:.0%}_"
                                             f"{'mask' if keep else 'discarded'}{'_timeline' if runs else ''}.png"),
                       win, (x * s, y * s, w * s, h * s),
                       tuple(v * s for v in ratio_box(x, y, w, h)))
        found_faces.append({"i": i, "g": g, "face": (x, y, w, h), "presence": presence, "live": live,
                            "runs": runs, "keep": keep, "box": box, "how": how,
                            "found": win is not None and win["box"] is not None})
    # a face without a window found (the person moved and became another group, or the median mixed
    # layouts) that fits whole in the window found for another face is in the same camera: it takes
    # that window, the one of the face most like it
    windows = [f for f in found_faces if f["found"]]
    for f in found_faces:
        if f["found"] or not (f["keep"] or f["runs"]):
            continue
        fx, fy, fw, fh = f["face"]
        tx, ty = 0.1 * fw, 0.1 * fh   # the face may go a little past the edge (someone who sits low)
        inside = [o for o in windows if o["box"][0] - tx <= fx and o["box"][1] - ty <= fy
                  and fx + fw <= o["box"][2] + tx and fy + fh <= o["box"][3] + ty]
        if inside:
            o = max(inside, key=lambda o: iou(o["face"], f["face"]))
            f["box"], f["how"] = o["box"], f"window of face {o['i']} ({o['how']})"
    regions, report, spans = [], [], []
    for f in found_faces:
        (x, y, w, h), box, g = f["face"], f["box"], f["g"]
        x0, y0 = down(max(0.0, box[0]) / W), down(max(0.0, box[1]) / H)
        x1, y1 = up(min(W, box[2]) / W), up(min(H, box[3]) / H)
        region = f"{x0:.3f},{y0:.3f},{x1 - x0:.3f},{y1 - y0:.3f}"
        report.append({"face": [round(x / W, 3), round(y / H, 3), round(w / W, 3), round(h / H, 3)],
                       "presence": round(f["presence"], 3), "motion": round(f["live"], 2), "kept": f["keep"],
                       "region": region, "how": f["how"], "spans": len(f["runs"])})
        if f["keep"] and region not in regions:   # two faces in the same window give the same region
            regions.append(region)
        for i0, i1, mv in f["runs"]:   # from 1 step before the first sample with the face to 1 after the last
            t0 = max(0.0, st["times"][g["samples"][i0]] - step_s)
            t1 = st["times"][g["samples"][i1 - 1]] + step_s
            spans.append({"start": round(t0, 3), "end": round(min(t1, duration) if duration > 0 else t1, 3),
                          "region": region, "hits": i1 - i0, "motion": round(mv, 2), "how": f["how"]})
    timeline = merge_spans(spans)
    win_s = time.perf_counter() - t_win
    total_s = time.perf_counter() - T_START

    print(("ignore_region: " + "; ".join(regions)) if regions else "no webcam found")
    per_h = total_s / duration * 60 if duration else 0.0
    print(f"samples {n} | YuNet calls {st['calls']} (minimum score {score})"
          f" | decoding {st['decode']:.1f} s | detection {st['detect']:.1f} s | windows {win_s:.1f} s | total {total_s:.1f} s"
          f" | video {duration / 60:.1f} min | {per_h:.1f} min per hour of video", file=sys.stderr)
    for r in sorted(report, key=lambda r: -r["presence"]):
        if r["presence"] >= 0.1 or r["spans"]:
            print(f"  face {r['face']} presence {r['presence']:.0%} motion {r['motion']}"
                  f" {'MASK' if r['kept'] else 'discarded'} {r['region']} ({r['how']})"
                  + (f", {r['spans']} span(s) in the timeline" if r["spans"] else ""), file=sys.stderr)
    if a.timeline:
        write_timeline("full", probe_info, step_s, timeline)
        for t in timeline:
            print(f"  {hms(t['start'])}-{hms(t['end'])} {t['region']} ({t['hits']} samples with the face,"
                  f" {t['how']})", file=sys.stderr)
    if a.json:
        out = {"video": found[0], "tiles": a.tiles, "min_score": score, "samples_arg": a.samples, "fps": fps,
               "duration_s": duration, "probe": probe_info, "size": [W, H], "samples": n, "calls": st["calls"],
               "decode_s": st["decode"], "detect_s": st["detect"], "window_s": win_s,
               "loop_s": loop_s, "total_s": total_s, "min_per_hour": per_h,
               "regions": regions, "groups": report, "timeline": timeline}
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump(out, fh, indent=1)


if __name__ == "__main__":
    main()
