"""Self-test of tests/check_run.py with a synthetic run built in tmp_path."""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import importlib.util  # noqa: E402
import json  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

_spec = importlib.util.spec_from_file_location("va_check_run", Path(__file__).resolve().with_name("check_run.py"))
check_run = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = check_run  # dataclasses resolve annotations through the registered module
_spec.loader.exec_module(check_run)

HEAD = """# Batch B00{n} of 3 · {rng}
Video: Demo · 00:01:30.0 · 1568×882
Speakers: S1 = SPEAKER_00
Contact sheet: {B}/sheet_00{n}.jpg
Reading: a frame holds from start to end; img = image instant; a cue is printed in full the 1st time in the batch, then ↳ id; ≈ approximate time; (cont.) began before the batch.
"""
BATCH1 = """
### F0001 · 00:00:00.0–00:00:10.0 · img 00:00:00.5
{F}/F0001_000000.jpg
- C0001 00:00:00.6–00:00:05.0 S1: Today we open the sales dashboard and check the customers without purchases indicator.
- C0002 00:00:05.2–00:00:09.8 S1: First I filter the southern region.

### F0002 · 00:00:10.0–00:00:20.0 · img 00:00:10.5 · motion
{F}/F0002_000010.jpg
- ↳ C0002
- C0003 ≈00:00:10.5–00:00:19.0 S1: Here is the table with the number of customers who did not buy this month.

### F0003 · 00:00:20.0–00:00:30.0 · img 00:00:20.5 · = F0001 (same screen, above)
- (no speech)

### F0004 · 00:00:30.0–00:00:40.0 · img 00:00:30.5
{F}/F0004_000030.jpg
- C0004 00:00:30.2–00:00:38.0 S1: This number comes from the orders database that the nightly job updates every morning.
- C0005 00:00:38.5–00:00:44.0 S1: So when the order comes in after midnight it only shows up on the next day.
"""
BATCH2 = """
### F0005 · 00:00:40.0–00:00:50.0 · img 00:00:40.5
{F}/F0005_000040.jpg
- C0005 00:00:38.5–00:00:44.0 (cont.) S1: So when the order comes in after midnight it only shows up on the next day.

### F0006 · 00:00:50.0–00:01:00.0 · img 00:00:50.5 · = F0002
{F}/F0002_000010.jpg (revisit of F0002)
- (no speech)

### F0007 · 00:01:00.0–00:01:10.0 · img 00:01:00.5
{F}/F0007_000100.jpg
- C0006 00:01:00.2–00:01:09.0 S1: That is all for today, thank you all for your attention and see you at the next meeting.
"""
LEDGER = """# Ledger · demo
{hdr} · Type: screen · Language: {language}
## 1. Interpreted objective
Explain the customers-without-purchases indicator and where each figure comes from.
## 2. Map and plan
| batches | interval | likely topic | focus | state |
|---|---|---|---|---|
| 001 | 00:00–00:40 | dashboard and filter | name of the indicator | done |
| 002 | 00:40–01:10 | source of the figure | orders database | pending |
| 003 | 01:10–01:30 | closing | — | outside this run |
## 7. Gaps
none
"""
PROMPT = """# Batch 00{n} of 003 · demo
Timeline (frames, time ranges and speech): `{B}/batch_00{n}.md`
## Objective of this batch
Show where the customers-without-purchases indicator comes from.
## Focus
{focus}
## Questions
Q1. Which filter shows on the screen?
Q2. Where does the cited figure come from?
## Format
Default contract; up to 600 words.
"""
REPORT = """# Batch 00{n} · demo
## 1. Timeline
| frame | interval | screen | speech | relation |
|---|---|---|---|---|
{rows}
## 2. Answers
Q1. Southern region — [F000{a} · 00:00:05]
"""
ROWS1 = "| F0001–F0002 | 00:00:00–00:00:20 | dashboard | S1: filter | confirms |\n| F0003 | 00:00:20 | = F0001, no change | — | screen only |\n| F0004 | 00:00:30 | table | S1: orders database | complements |"
ROWS2 = "| F0005 | 00:00:40 | table | S1: cut-off time | confirms |\n| F0006 | 00:00:50 | = F0002, no change | — | screen only |\n| F0007 | 00:01:00 | closing | S1: goodbye | confirms |"
FINAL = """# Final report · demo
Objective: explain the customers-without-purchases indicator.
Coverage: batches 2/3 · frames 6/6 · gaps 0
## 1. Answer to the objective
The indicator counts the customers without an order in the month [00:00:10 · F0002].
"""


def make_run(tmp_path: Path, *, run_json: bool = True, ledger_hdr: str = "Integrated through batch: 001 of 003",
             focus1: str = "- F0001–F0002: filters and exact name of the indicator.\n- F0004: source of the figure.",
             focus2: str = "- F0005–F0007: cut-off time and closing.", rows2: str = ROWS2,
             curation: str | None = "batches", language: str = "en") -> tuple[Path, dict]:
    bdir = tmp_path / "cache" / "demo-1a2b3c4d" / "batches-5e6f7a8b"
    fdir = tmp_path / "cache" / "demo-1a2b3c4d" / "frames-0a0b0c0d"
    run_dir = (tmp_path / "runs" / "20261006-120000-demo")
    out = run_dir / "v1"
    for d in (bdir, out / "prompts", out / "reports"):
        d.mkdir(parents=True)
    B, F = bdir.as_posix(), fdir.as_posix()
    (bdir / "batch_001.md").write_text(HEAD.format(n=1, rng="F0001–F0004", B=B) + BATCH1.format(F=F), encoding="utf-8")
    (bdir / "batch_002.md").write_text(HEAD.format(n=2, rng="F0005–F0007", B=B) + BATCH2.format(F=F), encoding="utf-8")
    (out / "ledger.md").write_text(LEDGER.format(hdr=ledger_hdr, language=language), encoding="utf-8")
    (out / "prompts" / "batch_001.md").write_text(PROMPT.format(n=1, B=B, focus=focus1), encoding="utf-8")
    (out / "prompts" / "batch_002.md").write_text(PROMPT.format(n=2, B=B, focus=focus2), encoding="utf-8")
    (out / "reports" / "batch_001.md").write_text(REPORT.format(n=1, a=1, rows=ROWS1), encoding="utf-8")
    (out / "reports" / "batch_002.md").write_text(REPORT.format(n=2, a=5, rows=rows2), encoding="utf-8")
    (out / "final.md").write_text(FINAL, encoding="utf-8")
    wa = {
        "schema_version": 2, "run_id": "20261006-120000-demo", "run_dir": run_dir.resolve().as_posix(),
        "objective_path": (run_dir / "objective.md").as_posix(), "roles_dir": (tmp_path / "roles").as_posix(),
        "roles_mode": "inline", "language": language,
        "options": {"max_batches": 2, "max_parallel_videos": 3, "analyst_effort": "high", "curator_effort": "high",
                    "curator_model": "opus", "analyst_model": "sonnet", "curation": curation},
        "combined_exists": False,
        "videos": [{"slug": "demo", "title": "Demo", "duration": "00:01:30", "n_frames": 9, "batches_dir": B,
                    "out_dir": out.as_posix(), "batch_images": [3, 3, 4], "start_batch": 1, "ledger_exists": False,
                    "start_prompt_exists": False, "final_exists": False}],
    }
    if curation is None:
        del wa["options"]["curation"]  # without the key: plan, the default, as in the workflow
    if run_json:
        (run_dir / "run.json").write_text(json.dumps({"argv": [], "workflow_args": wa}, ensure_ascii=False), encoding="utf-8")
    return run_dir, wa


def table(capsys) -> dict[str, list[str]]:
    out = capsys.readouterr().out.splitlines()
    return {level: [ln for ln in out if ln.startswith(level)] for level in ("FAIL", "WARN")}


def fails(capsys) -> list[str]:
    return table(capsys)["FAIL"]


def ret(frames: str | None = "6/6", status: str = "partial", start: int = 1) -> str:
    return json.dumps({"run_id": "20261006-120000-demo", "videos": [{"slug": "demo", "status": status, "frames": frames,
                       "batches": {"total": 3, "planned": 2, "from": start, "ok": 2, "partial": [], "failed": []}}], "combined": None})


def batch_text(n: int, B: str = "C:/va/cache/demo-1a2b3c4d/batches-5e6f7a8b", F: str = "C:/va/cache/demo-1a2b3c4d/frames-0a0b0c0d") -> str:
    return HEAD.format(n=n, rng="F0001–F0004" if n == 1 else "F0005–F0007", B=B) + (BATCH1 if n == 1 else BATCH2).format(F=F)


def test_parse_batch_reads_frames_images_and_cues(tmp_path):
    run_dir, wa = make_run(tmp_path)
    b1 = check_run.parse_batch((Path(wa["videos"][0]["batches_dir"]) / "batch_001.md").read_text(encoding="utf-8"))
    b2 = check_run.parse_batch((Path(wa["videos"][0]["batches_dir"]) / "batch_002.md").read_text(encoding="utf-8"))
    assert b1.frames == ["F0001", "F0002", "F0003", "F0004"] and b1.images == 3
    assert b2.frames == ["F0005", "F0006", "F0007"] and b2.images == 3
    assert b1.sheet and b2.sheet and not b1.problems and not b2.problems, (b1.problems, b2.problems)
    assert b1.cues["C0003"].startswith("Here is the table")
    assert b2.cues["C0005"] == b1.cues["C0005"]  # "(cont.)" and "S1:" are removed from the text


MASKED = "Masked: x 25–41% · y 53–62% · 00:00:12.0–00:00:18.5 · highlight only"


def test_parse_batch_knows_the_masked_line():
    """The line of a region that was masked is neither an image nor speech, and has one place in the frame."""
    plain = batch_text(1)
    image, above = "/F0002_000010.jpg\n", "(same screen, above)\n"
    text = plain.replace(image, image + MASKED + "\n").replace(above, above + MASKED.replace("highlight only", "text changed") + "\n")
    b, was = check_run.parse_batch(text), check_run.parse_batch(plain)
    assert (b.masked, was.masked) == (2, 0) and b.problems == []
    assert (b.frames, b.images, b.cues) == (was.frames, was.images, was.cues)
    for wrong in (plain.replace(image, image + MASKED.replace("25–41%", "25.4%") + "\n"),
                  plain.replace(image, image + MASKED.replace("highlight only", "edited") + "\n"),
                  plain.replace(image, image + MASKED.replace(" · 00:00:12.0–00:00:18.5", "") + "\n"),
                  plain.replace(image, image + "- ↳ C0002\n" + MASKED + "\n"),            # after the speech
                  plain.replace("· motion\n", "· motion\n" + MASKED + "\n")):            # before the image
        assert wrong != plain
        [problem] = check_run.parse_batch(wrong).problems
        assert problem.startswith("F0002: malformed or misplaced Masked line")


def test_parse_batch_reads_the_labels_and_flags_format_deviations():
    for text in (batch_text(1), batch_text(2)):
        b = check_run.parse_batch(text)
        assert b.images == 3 and b.sheet and not b.problems, b.problems  # the contact sheet never counts as an image
    F = "C:/va/cache/demo-1a2b3c4d/frames-0a0b0c0d"
    cases = {
        "malformed image line": batch_text(1).replace(f"{F}/F0004_000030.jpg", F.replace("/", "\\") + "\\F0004_000030.jpg"),
        "in-batch revisit with an image line": batch_text(1).replace("(same screen, above)\n", f"(same screen, above)\n{F}/F0003_000020.jpg\n"),
        'none, expected "(revisit of F0002)"': batch_text(2).replace(" (revisit of F0002)", ""),
        "image path repeated": batch_text(1).replace(f"{F}/F0004_000030.jpg", f"{F}/F0001_000000.jpg"),
        "2 image lines": batch_text(2).replace(f"{F}/F0007_000100.jpg", f"{F}/F0007_000100.jpg\n{F}/F0008_000105.jpg"),
    }
    for want, text in cases.items():
        b = check_run.parse_batch(text)
        assert any(want in p for p in b.problems), (want, b.problems)
    assert not check_run.parse_batch(batch_text(1).replace("Contact sheet", "Sheet")).sheet


def test_parse_batch_accepts_the_absolute_paths_of_every_system():
    """render.py writes the paths of the system that made the run: "C:/..." or "//server/..." on Windows,
    "/Users/..." on macOS, "/home/..." on Linux. The checker takes the three forms wherever it runs."""
    for root in ("C:/va/cache", "//server/share/va/cache", "/Users/ana/video-analysis/cache",
                 "/home/ana/video-analysis/cache"):
        B, F = f"{root}/demo-1a2b3c4d/batches-5e6f7a8b", f"{root}/demo-1a2b3c4d/frames-0a0b0c0d"
        for n in (1, 2):
            b = check_run.parse_batch(batch_text(n, B, F))
            assert b.images == 3 and b.sheet and not b.problems, (root, b.problems)
    F = "/home/ana/video-analysis/cache/demo-1a2b3c4d/frames-0a0b0c0d"
    for bad in (f"//{F}/F0004_000030.jpg",                           # three slashes: neither a share nor a path
                f"{F}/sub\\F0004_000030.jpg"):                        # a backslash is never part of the line
        b = check_run.parse_batch(batch_text(1, F=F).replace(f"{F}/F0004_000030.jpg", bad))
        assert any("F0004: malformed image line" in p for p in b.problems), (bad, b.problems)


def test_batch_format_outside_the_contract_fails(tmp_path, capsys):
    run_dir, wa = make_run(tmp_path)
    tl = Path(wa["videos"][0]["batches_dir"]) / "batch_002.md"
    tl.write_text(tl.read_text(encoding="utf-8").replace(" (revisit of F0002)", ""), encoding="utf-8")
    assert check_run.main([str(run_dir)]) == 1
    bad = fails(capsys)
    assert len(bad) == 1 and "batch.format" in bad[0] and "demo 002" in bad[0] and "F0006" in bad[0], bad


@pytest.mark.parametrize("language", ["en", "es"])
def test_good_run_passes_with_and_without_return(tmp_path, capsys, language):
    """A run whose report language is not English (es) passes the same checks."""
    run_dir, _ = make_run(tmp_path, language=language)
    assert check_run.main([str(run_dir)]) == 0, fails(capsys)
    assert check_run.main([str(run_dir), "--return", ret()]) == 0, fails(capsys)
    assert check_run.main([str(run_dir), "--return", ret(frames=None, start=3)]) == 0  # resume with the FINAL only
    t = table(capsys)
    assert not t["FAIL"] and not t["WARN"], t


def test_prompt_that_copies_a_cue_or_lists_frames_fails(tmp_path, capsys):
    ids17 = ", ".join(f"F{k:04d}" for k in [*range(1, 5), *range(10, 23)])
    run_dir, _ = make_run(tmp_path, focus1=f"- {ids17}: all of them.",
                          focus2="- He says: so when the order comes in after midnight it only shows up later.")
    assert check_run.main([str(run_dir)]) == 1
    bad = fails(capsys)
    assert any("prompt.copied_cue" in ln and "demo 002" in ln and "C0005 (12 words)" in ln for ln in bad), bad
    assert any("prompt.ids" in ln and "demo 001" in ln and "17 frame references" in ln for ln in bad), bad
    assert len(bad) == 2, bad


def test_short_quote_and_ids_above_the_role_are_warn(tmp_path, capsys):
    ids10 = ", ".join(f"F{k:04d}" for k in range(1, 11))
    run_dir, _ = make_run(tmp_path, focus1=f"- {ids10}: check each one.",
                          focus2='- Note the cut-off time ("so when the order comes in after midnight").')
    assert check_run.main([str(run_dir)]) == 0
    t = table(capsys)
    assert not t["FAIL"], t
    assert any("prompt.ids" in ln and "demo 001" in ln and "10 frame references" in ln for ln in t["WARN"]), t
    assert any("prompt.copied_cue" in ln and "demo 002" in ln and "C0005 (8 words)" in ln for ln in t["WARN"]), t
    assert len(t["WARN"]) == 2, t


def test_word_budget_has_warn_before_fail(tmp_path, capsys):
    run_dir, _ = make_run(tmp_path, focus2="- " + "detail " * 430)
    assert check_run.main([str(run_dir)]) == 0
    t = table(capsys)
    assert not t["FAIL"] and any("prompt.words" in ln and "demo 002" in ln for ln in t["WARN"]), t
    run_dir2, _ = make_run(tmp_path / "b", focus2="- " + "detail " * 700)
    assert check_run.main([str(run_dir2)]) == 1
    bad = fails(capsys)
    assert len(bad) == 1 and "prompt.words" in bad[0] and "demo 002" in bad[0], bad


def test_copied_cues_separates_short_quote_from_copy():
    words = [f"w{k}" for k in range(1, 15)]
    cues = {"C1": " ".join(words[:8]), "C2": " ".join(words)}
    hits = {cid: (k, hard) for cid, k, hard in check_run.copied_cues("he said " + " ".join(words[:8]) + " and left", cues)}
    assert hits == {"C1": (8, True), "C2": (8, False)}  # all of C1 (8 words) is a copy; 8 of the 14 of C2, a quote
    hits = {cid: (k, hard) for cid, k, hard in check_run.copied_cues("x " + " ".join(words[2:14]) + " y", cues)}
    assert hits == {"C2": (12, True)}


def test_report_missing_a_frame_fails_and_a_range_covers(tmp_path, capsys):
    run_dir, _ = make_run(tmp_path, rows2="| F0005 | 00:00:40 | table | S1: cut-off | confirms |\n| F0007 | 00:01:00 | end | S1: goodbye | confirms |")
    assert check_run.main([str(run_dir)]) == 1
    bad = fails(capsys)
    assert len(bad) == 1 and "report.frames" in bad[0] and "F0006" in bad[0], bad
    run_dir2, _ = make_run(tmp_path / "b", rows2="| F0005–F0007 | 00:00:40–00:01:10 | table and end | S1: cut-off | confirms |")
    assert check_run.main([str(run_dir2)]) == 0, fails(capsys)


def test_malformed_ledger_and_divergent_return_fail(tmp_path, capsys):
    run_dir, _ = make_run(tmp_path, ledger_hdr="Integrated through batch: 001")
    assert check_run.main([str(run_dir), "--return", ret(frames="5/6", status="ok")]) == 1
    bad = " ".join(fails(capsys))
    for check in ("ledger.integrated", "return.frames", "return.status", "final.frames"):
        assert check in bad, bad


@pytest.mark.parametrize("cur", ["plan", None])
def test_plan_curation_accepts_ledger_000_and_only_the_prompt_of_batch_1(tmp_path, capsys, cur):
    """With plan, the default (also without the key, as in the workflow), there is no NEXT: the INIT writes the
    ledger with 000 and only the prompt of batch 1."""
    run_dir, wa = make_run(tmp_path, curation=cur, ledger_hdr="Integrated through batch: 000 of 003")
    (Path(wa["videos"][0]["out_dir"]) / "prompts" / "batch_002.md").unlink()
    assert check_run.main([str(run_dir)]) == 0, fails(capsys)
    assert check_run.main([str(run_dir), "--return", ret()]) == 0, fails(capsys)
    t = table(capsys)
    assert not t["FAIL"] and not t["WARN"], t
    run_dir2, _ = make_run(tmp_path / "b", curation=cur)  # ledger at 001: NEXT before resuming as plan
    assert check_run.main([str(run_dir2)]) == 0, fails(capsys)
    run_dir3, _ = make_run(tmp_path / "c", curation=cur, ledger_hdr="Integrated through batch: 003 of 003")
    assert check_run.main([str(run_dir3)]) == 1
    bad = fails(capsys)
    assert len(bad) == 1 and "ledger.integrated" in bad[0] and "expected 000–002 of 003" in bad[0], bad


def test_plan_curation_requires_the_prompt_of_batch_1_and_checks_the_others_that_exist(tmp_path, capsys):
    run_dir, wa = make_run(tmp_path, curation="plan", ledger_hdr="Integrated through batch: 000 of 003")
    for n in (1, 2):
        (Path(wa["videos"][0]["out_dir"]) / "prompts" / f"batch_00{n}.md").unlink()
    assert check_run.main([str(run_dir)]) == 1
    bad = fails(capsys)
    assert len(bad) == 1 and "prompt.exists" in bad[0] and "demo 001" in bad[0], bad
    run_dir2, _ = make_run(tmp_path / "b", curation="plan", ledger_hdr="Integrated through batch: 000 of 003",
                           focus2="- He says: so when the order comes in after midnight it only shows up later.")
    assert check_run.main([str(run_dir2)]) == 1
    bad = fails(capsys)
    assert len(bad) == 1 and "prompt.copied_cue" in bad[0] and "demo 002" in bad[0], bad


def test_batches_curation_requires_integrated_ledger_and_all_prompts(tmp_path, capsys):
    run_dir, wa = make_run(tmp_path, curation="batches", ledger_hdr="Integrated through batch: 000 of 003")
    (Path(wa["videos"][0]["out_dir"]) / "prompts" / "batch_002.md").unlink()
    assert check_run.main([str(run_dir)]) == 1
    bad = fails(capsys)
    assert any("ledger.integrated" in ln and "expected 001 of 003" in ln for ln in bad), bad
    assert any("prompt.exists" in ln and "demo 002" in ln for ln in bad), bad
    assert len(bad) == 2, bad


def test_final_report_only_with_its_name(tmp_path, capsys):
    """The final report is final.md: Claude Code blocks subagents from writing report.md."""
    run_dir, wa = make_run(tmp_path)
    out = Path(wa["videos"][0]["out_dir"])
    (out / "final.md").rename(out / "report.md")
    assert check_run.main([str(run_dir)]) == 1
    bad = fails(capsys)
    assert len(bad) == 1 and "final.exists" in bad[0] and "final.md" in bad[0], bad


def test_args_by_flag_and_usage_error(tmp_path, capsys):
    run_dir, wa = make_run(tmp_path, run_json=False)
    assert check_run.main([str(run_dir)]) == 2
    args_file = tmp_path / "workflow_args.json"
    args_file.write_text(json.dumps(wa, ensure_ascii=False), encoding="utf-8")
    assert check_run.main([str(run_dir), "--args", str(args_file)]) == 0, fails(capsys)
    assert check_run.main([str(tmp_path / "missing")]) == 2
