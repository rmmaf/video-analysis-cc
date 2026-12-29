"""scripts/explain.py: the replay of a frames.json.

No ffmpeg here: the probe and the gray stream are simulated with the drawn editor of test_dedup.py, and the
frames.json has what explain.py reads of it."""
import json
from types import SimpleNamespace

import numpy as np
import pytest

import explain
from test_dedup import AH, AW, EDITED, OFF, P, QUERY, run, selecting, ticking
from va import ALGO_VERSION
from va.dedup import frame_params_for_output


def document(an, params: dict, **changes) -> dict:
    """What a frames.json says of a finished run, as far as explain.py reads it."""
    frames = [{"id": f"F{d.n:04d}", "sample": d.sample, "kind": d.kind, "change": {"frac": d.frac},
               "same_as": None if d.same_as is None else f"F{d.same_as:04d}"} for d in an.decisions]
    return {"algo_version": ALGO_VERSION, "video": {"path": "lesson.mp4", "key": "lesson-0000"},
            "range": [0.0, an.n / 2], "sample_fps": 2.0, "analysis_size": [AW, AH],
            "params": frame_params_for_output(params), "frames": frames, **changes}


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
    old["params"] = {k: v for k, v in old["params"].items() if not k.startswith("block_")}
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
