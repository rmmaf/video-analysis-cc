"""Self-test of tests/synth.py: the cache of the rendered videos."""
import json

import pytest

import synth


class Rendered(Exception):
    """Raised by the stand-in scenario: render() went past its cache."""


def test_cached_video_is_reused_only_within_its_scenario_version(tmp_path, monkeypatch):
    """VA_SYNTH_DIR is one folder for every SCENARIO_VERSION, so the folder alone cannot tell a video of
    an older scenario apart: its truth file does."""
    def scenario():
        raise Rendered

    monkeypatch.setitem(synth.SCENARIOS, "blank", scenario)
    mp4, truth_json = tmp_path / "blank.mp4", tmp_path / "blank.truth.json"
    mp4.write_bytes(b"cached")
    truth = {"kind": "exact", "frames": 1, "version": synth.SCENARIO_VERSION}
    truth_json.write_text(json.dumps(truth), encoding="utf-8")
    assert synth.render("blank", tmp_path) == (mp4, truth)
    older = dict(truth, version=synth.SCENARIO_VERSION - 1)
    unversioned = {k: v for k, v in truth.items() if k != "version"}
    for stale in (older, unversioned):
        truth_json.write_text(json.dumps(stale), encoding="utf-8")
        with pytest.raises(Rendered):
            synth.render("blank", tmp_path)
