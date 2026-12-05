"""F9: an ffmpeg without the libx264 encoder (Fedora's ffmpeg-free, for one) makes the tests of the synthetic
videos skip, with synth.X264_MISSING as the reason, instead of failing in the encoder. The CI has x264, so
there that skip fails the run (tests/strict_skips.py does not declare it)."""
import subprocess

import pytest

import strict_skips
import synth

WITH_X264 = b""" V....D libx264              libx264 H.264 / AVC / MPEG-4 AVC / MPEG-4 part 10 (codec h264)
 V....D libx264rgb           libx264 H.264 / AVC / MPEG-4 AVC / MPEG-4 part 10 RGB (codec h264)
 V....D mpeg4                MPEG-4 part 2
"""
WITHOUT_X264 = b""" V....D libopenh264          OpenH264 H.264 / AVC / MPEG-4 AVC / MPEG-4 part 10 (codec h264)
 V....D libx264rgb           libx264 H.264 / AVC / MPEG-4 AVC / MPEG-4 part 10 RGB (codec h264)
 V....D mpeg4                MPEG-4 part 2
"""


@pytest.fixture
def encoders(monkeypatch):
    """``encoders(listing)``: from here on ``ffmpeg -encoders`` prints ``listing`` (None: ffmpeg cannot run)."""
    calls = []

    def use(listing):
        def run(cmd, **kwargs):
            calls.append(cmd)
            if listing is None:
                raise FileNotFoundError(2, "No such file or directory", cmd[0])
            return subprocess.CompletedProcess(cmd, 0, listing, b"")

        synth.has_x264.cache_clear()
        monkeypatch.setattr(synth.subprocess, "run", run)
        return calls

    yield use
    synth.has_x264.cache_clear()


def test_has_x264_reads_the_encoder_list(encoders):
    calls = encoders(WITH_X264)
    assert synth.has_x264("/opt/ffmpeg/bin/ffmpeg") is True
    assert calls == [["/opt/ffmpeg/bin/ffmpeg", "-hide_banner", "-nostdin", "-encoders"]]
    encoders(WITHOUT_X264)
    assert synth.has_x264("/usr/bin/ffmpeg") is False        # libx264rgb and libopenh264 are not libx264
    encoders(None)
    assert synth.has_x264("/usr/bin/ffmpeg") is False


def test_render_stops_before_the_encoder_without_x264(encoders, tmp_path, monkeypatch):
    encoders(WITHOUT_X264)
    monkeypatch.setitem(synth.SCENARIOS, "blank", lambda: (1.0, lambda i: None, {"kind": "exact"}))
    monkeypatch.setattr(synth.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    monkeypatch.setattr(synth.subprocess, "Popen", lambda *a, **k: pytest.fail("the encoder was started"))
    with pytest.raises(synth.MissingEncoder, match="without the libx264 encoder"):
        synth.render("blank", tmp_path)
    assert not list(tmp_path.iterdir())


def test_the_synthetic_tests_skip_without_x264(encoders, monkeypatch):
    """The module of the synthetic videos decides when it is loaded; loaded again with an ffmpeg without x264,
    every test in it skips, for that reason."""
    import importlib.util

    import conftest

    encoders(WITHOUT_X264)
    monkeypatch.setattr(synth.shutil, "which", lambda name: f"/usr/bin/{name}")
    spec = importlib.util.spec_from_file_location("extract_synth_again", conftest.TESTS_DIR / "test_extract_synth.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    marks = {m.kwargs["reason"]: m.args[0] for m in module.pytestmark}
    assert marks == {"needs ffmpeg and ffprobe on PATH": False, synth.X264_MISSING: True}
    assert strict_skips.declared(synth.X264_MISSING, "linux") is None    # the CI does not allow it
    assert strict_skips.declared(synth.X264_MISSING, "win32") is None

