"""Why was this frame kept, or this sample ignored? (design-deterministic.md section 2 and 9)

    python explain.py --frames-json PATH (--frame F0042 ... | --sample 812 ... | --top-ignored 12 |
                      --smallest 10 | --kind motion) [--out DIR] [--home PATH] [--no-cache]

Replays the engine over the gray analysis stream of the video in frames.json (decoded once and
cached in <workspace>/debug/calib/), with the params stored in frames.json, and writes one PNG
panel per item to <workspace>/debug/ (or --out):

    [current sample + hot/ignored mask] [reference = last kept frame] [diff: weak yellow, strong red]
    [components: counted red, cursor-like blue, noise gray; masked blocks (hot because the same change
     comes back) green, with what their own comparison saw: letters, highlight, other or same; their
     cells at a clock or at a pointer that trembles, which that comparison leaves out, gray]

plus a text explanation on stdout (classification, counts, cursor box, components, masked blocks). For a kept
frame the comparison shown is R at its captured sample (vs the previous kept frame); for an
ignored sample it is R at that sample. --top-ignored N picks the largest diffs classified as
cursor/same (likely false negatives); --smallest N the kept frames with the smallest change
(likely false positives).

With the union (params.union) the replay is the two runs and their merge, as in the frames stage. A
frame that the union added (origin "plain") is explained by the plain run, which kept it; every other
item by the run with the block comparison. The lines that begin with "union:" say what the merge did
with a frame that the plain run kept at that sample, or that an added frame is up at a sample that is
no frame of the list. For a frame of the list they also say which frame it was compared with, when that
is not the one before it on the list, and the start and the kind that it had in its own run, when the
list changed them (for the first frame of the list, only the kind).
--top-ignored leaves out the samples at which a picture that the union added is up: there the run with
the block comparison compared with another screen than the one that the list shows.

A frames.json of an older version lacks the switches that were added later. The replay turns them off,
because that version ran without them (no block comparison before dedup-1.3, no union before
dedup-1.4). When the replay is not the list of frames.json, a warning names the first frame that differs.
"""
import sys

sys.dont_write_bytecode = True

import argparse  # noqa: E402
import bisect  # noqa: E402
from pathlib import Path  # noqa: E402

import numpy as np  # noqa: E402

from va import ALGO_VERSION  # noqa: E402
from va.common import frame_id, ms_to_s, read_json, s_to_ms, setup_console, workspace_home  # noqa: E402
from va.dedup import CHANGE, Analyzer, effective_frame_params, label8  # noqa: E402
from va.extract import gray_stream_cache  # noqa: E402
from va.frame_params import stored_frame_params  # noqa: E402
from va.probe import VideoInfo, probe_video  # noqa: E402
from va.union import MOVING_MAX, WEBCAM_MAX, Engines  # noqa: E402


def _info_from_doc(doc: dict) -> VideoInfo:
    v = doc["video"]
    try:
        return probe_video(v["path"])
    except Exception:
        raise SystemExit(f"cannot open the video of this frames.json: {v['path']}")


def _replay(p: dict, size: tuple[int, int], gray: np.ndarray, watch=()) -> Engines:
    """The run of frames.json again: the engine or, with the union, the two runs and their merge."""
    eng = Engines(p, size, picture=gray.__getitem__)
    for an in (eng.a, eng.b):
        if an is not None:
            an.watch = set(watch)
    for g in gray:
        eng.push(g)
    eng.finish()
    eng.merge()
    return eng


def _listed(eng: Engines, doc: dict) -> tuple[list[tuple], list[tuple]]:
    """(the frames of the replay, those of frames.json): number, sample, start in s, kind, same_as, origin."""
    m, r0 = eng.merged, s_to_ms(doc["range"][0])
    kept = [(d.n, d.sample, ms_to_s(r0 if d.n == 1 else r0 + eng.a.ms(d.start_sample)), d.kind, d.same_as, o)
            for d, o in zip(m.decisions, m.origin)]
    number = {f["id"]: i + 1 for i, f in enumerate(doc["frames"])}
    return kept, [(i + 1, f["sample"], f["start"], f["kind"], number.get(f["same_as"]), f.get("origin", ""))
                  for i, f in enumerate(doc["frames"])]


def _difference_warning(kept: list[tuple], ref: list[tuple], doc: dict) -> str:
    """The warning for a replay that is not the list of frames.json: it names the first frame that differs."""
    i = next((i for i, (x, y) in enumerate(zip(kept, ref)) if x != y), min(len(kept), len(ref)))
    sample = (ref[i] if i < len(ref) else kept[i])[1]
    version = doc["algo_version"]
    why = (f"frames.json was written by {version}, this is {ALGO_VERSION}" if version != ALGO_VERSION
           else "params or decoder changed?")
    return (f"warning: the replay kept {len(kept)} frames, frames.json has {len(ref)}; they differ from frame "
            f"{i + 1} on (sample {sample}): {why}. The panels explain the replay.")


def _union_notes(eng: Engines, k: int) -> list[str]:
    """What the union did at sample k, for the text of a panel (nothing without the union)."""
    m = eng.merged
    if eng.b is None:
        return []
    total = len(m.decisions)
    out: list[str] = []
    i = next((j for j, d in enumerate(m.decisions) if d.sample == k), None)
    if i is None:
        up = bisect.bisect_right([d.start_sample for d in m.decisions], k) - 1
        if m.origin[up]:
            out.append(f"  union: {frame_id(up + 1, total)}, a frame of the plain run, is up on the list at this "
                       f"sample; the panel compares with the last frame of the run with the block comparison")
    else:
        d, src, own = m.decisions[i], m.source[i], eng.b if m.origin[i] else eng.a
        where = {(o, s.n): j for j, (s, o) in enumerate(zip(m.source, m.origin))}
        if m.origin[i]:
            seen = eng.a.inspect.get(k)
            says = "" if seen is None else f": {seen['R'].cls} px={seen['R'].px} blobs={seen['R'].blobs}"
            # the revisits of run A within the settle time: each gave way to a picture of the plain run, the first
            # one that was added that near, which need not be this one (va/union.py)
            gave = {x.sample: frame_id(where["", x.same_as] + 1, total) for x in m.dropped
                    if abs(x.sample - k) <= eng.a.settle_pairs}
            did = (f"took this sample for {gave[k]} again, a revisit that gave way to a picture of the plain run"
                   if k in gave else "kept nothing at this sample")
            out.append(f"  union: explained by the plain run (block_compare off), which kept this frame; the run with "
                       f"the block comparison {did}{says}")
            out += [f"  union: the revisit of {orig} that the run with the block comparison kept at sample {s} gave "
                    f"way to a picture of the plain run" for s, orig in sorted(gave.items()) if s != k]
        j = where.get((m.origin[i], src.n - 1))
        if j is None and src.n > 1:              # the other run took a frame at that sample: the same picture
            j = next((x.n - 1 for x in m.decisions if x.sample == own.decisions[src.n - 2].sample), None)
        if i and j != i - 1:
            if src.n == 1:
                was = "it is the first frame of its own run"
            else:
                at = "not on the list" if j is None else frame_id(j + 1, total)
                if j is None and m.origin[i] and m.outcomes[src.n - 2]["by"] is not None:
                    at = f"{frame_id(m.outcomes[src.n - 2]['by'], total)} stands for it on the list"
                was = (f"compared with sample {own.decisions[src.n - 2].sample}, the frame before it in its own run "
                       f"({at})")
            out.append(f"  union: {was}; {frame_id(i, total)} comes before it on the list")
        if i and src.start_sample != d.start_sample:
            out.append(f"  union: starts at sample {d.start_sample} on the list; its own run dates it from sample "
                       f"{src.start_sample}")
        if src.kind != d.kind:
            out.append(f"  union: kind {d.kind} on the list, {src.kind} in its own run")
    for o in m.outcomes:
        if o["sample"] != k:
            continue
        own_image = o["frame"] is not None and m.decisions[o["frame"] - 1].same_as is None     # --no-revisit
        by = None if o["by"] is None else frame_id(o["by"], total)
        at = None if o["frame"] is None else frame_id(o["frame"], total)
        what = {"answered": f"not on the list: {by} is the picture of the same moment",
                "revisit": "not on the list: a screen that the plain run had seen before, and the first run has "
                           "a frame of that moment, the frame before it on the list shows that screen already, or "
                           "no earlier frame of the list stands for the one that it repeats",
                "camera": "not on the list: a camera view",
                "same": f"not on the list: nothing new against {by}",
                "added": f"{at}, with its picture",
                "returns": f"{at}: the screen of {by} again, with "
                           + ("its own image" if own_image else "no image of its own"),
                "closes": f"{at}: a camera view that ends an added state; "
                          + ("it has its own image" if own_image else f"the list shows {by} again")}[o["outcome"]]
        if "moving" in o:
            what += (f"; moving area {o['moving']:.2f} of the screen (a camera view from {MOVING_MAX:g}), webcams "
                     f"{o['webcam']:.2f} (from {WEBCAM_MAX:g})")
        if "before" in o:
            before, after = (v or "no picture" for v in (o["before"], o["after"]))
            what += f"; against the picture of the first run before it: {before}, after it: {after}"
        kind = eng.b.decisions[o["n"] - 1].kind
        out.append(f"  union: frame {o['n']} of the plain run ({kind}) -> {what}")
    return out


def _panel(item: dict, an: Analyzer, out_path: Path, title: str, notes: list[str]) -> list[str]:
    from PIL import Image, ImageDraw, ImageFont
    ins = item["ins"]
    cmp = an.cmp
    cur, ref, active = ins["cur"], ins["ref"], ins["active"]
    if ref is None:
        ref = np.zeros_like(cur)
    C = cmp.classify(cur, ref, active, ins["n_active"], detail=True)
    ah, aw = cur.shape
    sc = 2 if aw <= 640 else 1
    W, H = aw * sc, ah * sc

    def up(a):
        return Image.fromarray(a).resize((W, H), Image.NEAREST)

    base = np.stack([cur] * 3, -1)
    if active is not None:
        m = ~active
        base[m] = (base[m] * 0.4 + np.array([255, 0, 255]) * 0.6).astype(np.uint8)
    t1 = up(base)
    t2 = up(np.stack([ref] * 3, -1))
    d = cmp.absdiff(cur, ref)
    heat = np.zeros((ah, aw, 3), np.uint8)
    heat[..., :] = (cur // 4)[..., None]
    weak = d > cmp.t_lo
    strong = d > cmp.t_hi
    heat[weak] = (255, 220, 0)
    heat[strong] = (255, 0, 0)
    if active is not None:
        heat[~active] = (heat[~active] * 0.3).astype(np.uint8)
    t3 = up(heat)
    t4 = up(np.stack([cur // 2] * 3, -1))
    lines = [f"{title}: {C.cls} px={C.px} blobs={C.blobs} frac={C.frac:.4f} weak={C.weak} strong={C.strong}"
             f" fast={C.fast} active={ins['n_active']}/{aw * ah} hot_frac={ins['hot_frac']:.3f} hot_pairs={ins['hot_pairs']}",
             f"  cursor box w<={cmp.cw} h<={cmp.ch} px<={2 * cmp.budget:.0f}; noise: px<{cmp.min_blob} or "
             f"(strong<{cmp.min_strong} and px<{cmp.weak_only_max:.0f}); t_lo={cmp.t_lo} t_hi={cmp.t_hi}"]
    for name in ("P", "W"):
        v = ins.get(name)
        if v is not None:
            lines.append(f"  {name}: {v.cls} px={v.px} blobs={v.blobs} weak={v.weak}")
    dr4 = ImageDraw.Draw(t4)
    comps = C.comps
    if comps is not None and comps["n"]:
        order = np.argsort(-comps["px"], kind="stable")
        for rank, i in enumerate(order):
            x0, y0, x1, y1 = (int(comps[k][i]) for k in ("x0", "y0", "x1", "y1"))
            kind = "noise" if comps["noise"][i] else ("cursor" if comps["cursor"][i] else "COUNT")
            col = {"noise": (128, 128, 128), "cursor": (60, 140, 255), "COUNT": (255, 40, 40)}[kind]
            dr4.rectangle([x0 * sc, y0 * sc, x1 * sc - 1, y1 * sc - 1], outline=col, width=2 if kind == "COUNT" else 1)
            if rank < 14:
                lines.append(f"  comp {rank + 1}: {kind:6s} x={x0}..{x1} y={y0}..{y1} ({x1 - x0}x{y1 - y0}) "
                             f"px={int(comps['px'][i])} strong={int(comps['strong'][i])}")
        if comps["n"] > 14:
            lines.append(f"  ... {comps['n'] - 14} more components")
    for (x0, y0, x1, y1), v in ins["blocks"]:
        dr4.rectangle([x0 * sc, y0 * sc, x1 * sc - 1, y1 * sc - 1], outline=(60, 200, 90))
        where = ""
        if v.bbox:
            dr4.rectangle([v.bbox[0] * sc, v.bbox[1] * sc, v.bbox[2] * sc - 1, v.bbox[3] * sc - 1],
                          outline=(60, 200, 90), width=2)
            where = f" at x={v.bbox[0]}..{v.bbox[2]} y={v.bbox[1]}..{v.bbox[3]} px={v.px}"
        lines.append(f"  masked block x={x0}..{x1} y={y0}..{y1}: {v.cls}{where}")
    left = ins["left_out"]
    if left is not None:
        g = cmp.cell
        lab, n = label8(left)
        for i in range(1, n + 1):
            ys, xs = np.nonzero(lab == i)
            for y, x in zip(ys.tolist(), xs.tolist()):
                dr4.rectangle([x * g * sc, y * g * sc, (x + 1) * g * sc - 1, (y + 1) * g * sc - 1],
                              outline=(120, 120, 120))
            lines.append(f"  left out of its masked block (a clock or a pointer that trembles, and the cells around):"
                         f" x={int(xs.min()) * g}..{(int(xs.max()) + 1) * g}"
                         f" y={int(ys.min()) * g}..{(int(ys.max()) + 1) * g}")
    lines += notes
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/consola.ttf", 14)
    except OSError:
        font = ImageFont.load_default()
    pad = 4
    text_h = 18 * (len(lines) + 1)
    sheet = Image.new("RGB", (2 * W + 3 * pad, 2 * H + 3 * pad + text_h), (30, 30, 30))
    for i, t in enumerate((t1, t2, t3, t4)):
        sheet.paste(t, (pad + (i % 2) * (W + pad), pad + (i // 2) * (H + pad)))
    dr = ImageDraw.Draw(sheet)
    y = 2 * H + 3 * pad
    for ln in lines:
        dr.text((pad, y), ln, fill=(235, 235, 235), font=font)
        y += 18
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path)
    return lines


def main(argv=None) -> int:
    setup_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--frames-json", required=True)
    ap.add_argument("--frame", action="append", default=[], help="frame id (repeatable)")
    ap.add_argument("--sample", action="append", type=int, default=[], help="sample index (repeatable)")
    ap.add_argument("--top-ignored", type=int, default=0)
    ap.add_argument("--smallest", type=int, default=0)
    ap.add_argument("--kind", choices=["first", "settled", "motion", "heartbeat", "final"])
    ap.add_argument("--out", help="output folder (default <workspace>/debug)")
    ap.add_argument("--home")
    ap.add_argument("--no-cache", action="store_true", help="decode again instead of using debug/calib")
    a = ap.parse_args(argv)
    doc = read_json(a.frames_json)
    info = _info_from_doc(doc)
    home = workspace_home(a.home)
    out_dir = Path(a.out) if a.out else home / "debug"
    # as the engine that wrote the document had them: a switch that it lacks came later
    p = effective_frame_params(stored_frame_params(doc["params"]), strict=False)
    size = tuple(doc["analysis_size"])
    if a.no_cache:
        from va.extract import decode_gray
        gray = np.stack(list(decode_gray(info.path, info, p)))
    else:
        gray = gray_stream_cache(info.path, info, p, home / "debug" / "calib", doc["video"]["key"])
    frames = {f["id"]: f for f in doc["frames"]}
    items: list[dict] = []
    for fid in a.frame:
        f = frames.get(fid.upper())
        if f is None:
            raise SystemExit(f"unknown frame {fid}")
        items.append({"label": f["id"], "k": f["sample"]})
    for k in a.sample:
        items.append({"label": f"k{k}", "k": k})
    if a.smallest:
        cand = sorted((f for f in doc["frames"][1:] if f["same_as"] is None), key=lambda f: (f["change"]["frac"], f["id"]))
        items += [{"label": f["id"], "k": f["sample"]} for f in cand[: a.smallest]]
    if a.kind:
        items += [{"label": f["id"], "k": f["sample"]} for f in doc["frames"] if f["kind"] == a.kind]
    if a.top_ignored:
        eng = _replay(p, size, gray)
        starts = [d.start_sample for d in eng.merged.decisions]
        origin = eng.merged.origin

        def added_on_screen(k: int) -> bool:      # the picture that the list shows at sample k is of the plain run
            # the return to a picture of the first run hides nothing: that picture is what the first run compares with
            d = eng.merged.decisions[bisect.bisect_right(starts, k) - 1]
            return bool(origin[(d.same_as or d.n) - 1])

        rows = [r for r in eng.a.rows if r[11] != CHANGE and not added_on_screen(r[0])]
        rows.sort(key=lambda r: (-r[21], r[0]))
        picked: list[int] = []
        for r in rows:
            if len(picked) >= a.top_ignored:
                break
            if all(abs(r[0] - k) > 2 for k in picked) and r[21] > 0:
                picked.append(r[0])
        items += [{"label": f"k{k}", "k": k} for k in picked]
    if not items:
        raise SystemExit("nothing to explain: use --frame, --sample, --top-ignored, --smallest or --kind")
    eng = _replay(p, size, gray, {it["k"] for it in items})
    kept, ref_kept = _listed(eng, doc)
    if kept != ref_kept:
        print(_difference_warning(kept, ref_kept, doc))
    added = {d.sample for d, o in zip(eng.merged.decisions, eng.merged.origin) if o}
    key = doc["video"]["key"]
    for it in items:
        an = eng.b if it["k"] in added else eng.a
        ins = an.inspect.get(it["k"])
        if ins is None:
            print(f"{it['label']}: sample {it['k']} not in the stream")
            continue
        it["ins"] = ins
        out = out_dir / f"explain_{key}_{it['label']}.png"
        t = doc["range"][0] + it["k"] / doc["sample_fps"]
        lines = _panel(it, an, out, f"{it['label']} k={it['k']} t={t:.1f}s", _union_notes(eng, it["k"]))
        print("\n".join(lines))
        print(f"  panel: {out.as_posix()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
