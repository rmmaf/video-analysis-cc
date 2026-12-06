"""va.cache: keys, stage folders and stage.json validity, heartbeat locks (they never signal a process),
the lock of an ended process, a lock taken meanwhile (LockLost), GC, the stop signals and the per-video
worker (stage functions simulated)."""
import dataclasses
import json
import os
import socket
import stat
import subprocess
import sys
import threading
import time
import unicodedata
from pathlib import Path

import pytest

from va import cache as K
from va.common import as_posix, read_json

from test_prepare_cli import STAGE_NAMES, fake_video, fake_vtt, load_fakes

NFD = lambda s: unicodedata.normalize("NFD", s)  # noqa: E731


@pytest.fixture(autouse=True)
def no_kill(monkeypatch):
    """Locks must never signal a process (on Windows os.kill calls TerminateProcess). On macOS and Linux,
    os.kill(pid, 0) only asks whether the process exists: that alone is allowed."""
    real = os.kill

    def guarded(pid, sig):
        if os.name == "nt" or sig != 0:
            raise AssertionError(f"os.kill({pid}, {sig}) must never be called")
        return real(pid, sig)
    monkeypatch.setattr(os, "kill", guarded)


@pytest.fixture
def fakes(monkeypatch, tmp_path):
    ns = load_fakes()
    for name in STAGE_NAMES:
        monkeypatch.setitem(K.STAGE_OVERRIDES, name, ns[name])
    monkeypatch.setenv("VA_FAKE_CALLS", str(tmp_path / "calls.txt"))
    return ns


# --- keys -----------------------------------------------------------------------------------------

def test_canonical_json_and_h8():
    assert K.canonical_json({"b": 1, "a": [1.5, "ç"]}) == '{"a":[1.5,"ç"],"b":1}'
    assert K.h8({"b": 1, "a": 2}) == K.h8({"a": 2, "b": 1}) and len(K.h8({})) == 8
    assert K.canonical_json({"p": Path("C:/x/y")}) == '{"p":"C:/x/y"}'
    with pytest.raises(ValueError):
        K.h8({"x": float("nan")})


def test_video_fingerprint_and_key(tmp_path):
    v = tmp_path / (NFD("Café résumé") + ".mp4")                    # accents, decomposed on disk (macOS)
    v.write_bytes(b"12345")
    fp = K.video_fingerprint(v)
    assert len(fp) == 8 and fp == K.video_fingerprint(str(v))
    nfc = tmp_path / unicodedata.normalize("NFC", v.name)
    assert K.video_fingerprint(as_posix(v)) == fp                    # separators do not matter
    assert K.video_key(v) == f"cafe-resume-{fp}"
    st = os.stat(v)
    os.utime(v, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    assert K.video_fingerprint(v) != fp                              # edited -> new key
    v.write_bytes(b"123456")
    assert K.video_fingerprint(v) != fp
    assert str(nfc) != str(v)


def test_stage_keys(tmp_path):
    vtt = tmp_path / "a.vtt"
    vtt.write_text("WEBVTT\n", encoding="utf-8")
    params = {"cues": {"offset_s": 0.0}, "frames": {"t_lo": 16}, "batches": {"max_frames": 20, "range": None}}
    k = K.stage_keys("v-12345678", vtt, params, {"title": "A"})
    assert set(k) == {"cues", "frames", "batches"} and all(len(x) == 8 for x in k.values())
    assert K.stage_keys("v-12345678", vtt, params, {"title": "A"}) == k
    k2 = K.stage_keys("v-12345678", vtt, {**params, "batches": {"max_frames": 10, "range": None}}, {"title": "A"})
    assert k2["cues"] == k["cues"] and k2["frames"] == k["frames"] and k2["batches"] != k["batches"]
    k3 = K.stage_keys("v-12345678", vtt, {**params, "batches": {"max_frames": 20, "range": [60.0, 120.0]}}, {"title": "A"})
    assert k3["batches"] != k["batches"]                              # a range gets its own folder
    k4 = K.stage_keys("v-12345678", vtt, {**params, "frames": {"t_lo": 12}}, {"title": "A"})
    assert k4["frames"] != k["frames"] and k4["batches"] != k["batches"] and k4["cues"] == k["cues"]
    k5 = K.stage_keys("v-12345678", vtt, {**params, "frames": {"t_lo": 16, "sequential": True}}, {"title": "A"})
    assert k5 == k                                                    # execution-only flag
    vtt.write_text("WEBVTT\n\n00:01.000 --> 00:02.000\nx\n", encoding="utf-8")
    k6 = K.stage_keys("v-12345678", vtt, params, {"title": "A"})
    assert k6["cues"] != k["cues"] and k6["frames"] == k["frames"] and k6["batches"] != k["batches"]
    assert K.stage_keys("w-12345678", vtt, params, {"title": "A"})["frames"] != k6["frames"]


def test_stage_dir_and_force():
    assert K.stage_dir("C:/c/v", "frames", "abcd1234") == Path("C:/c/v/frames-abcd1234")
    with pytest.raises(ValueError):
        K.stage_dir("C:/c/v", "sheets", "x")
    assert K.expand_force(None) == set() and K.expand_force("all") == {"cues", "frames", "batches"}
    assert K.expand_force("cues") == {"cues", "batches"} and K.expand_force("frames") == {"frames", "batches"}
    assert K.expand_force("batches") == {"batches"}


# --- stage.json -------------------------------------------------------------------------------------

def _frames_stage(tmp_path, key="k1", n=3):
    d = tmp_path / f"frames-{key}"
    d.mkdir(parents=True)
    frames = []
    for i in range(1, n + 1):
        (d / f"F{i:04d}_000000.jpg").write_bytes(b"jpg")
        frames.append({"id": f"F{i:04d}", "file": f"F{i:04d}_000000.jpg"})
    frames.append({"id": f"F{n + 1:04d}", "file": "F0001_000000.jpg"})  # revisit reuses a file
    (d / "frames.json").write_text(json.dumps({"frames": frames}), encoding="utf-8")
    return d


def test_stage_valid_frames(tmp_path):
    d = _frames_stage(tmp_path)
    assert not K.stage_valid(d, "frames", "k1")                      # no stage.json yet
    doc = K.write_stage_json(d, "frames", "k1", params={"a": Path("C:/x")}, timing_s=1.5)
    assert doc["status"] == "complete" and read_json(d / "stage.json")["params"] == {"a": "C:/x"}
    assert K.stage_valid(d, "frames", "k1")
    assert not K.stage_valid(d, "frames", "k2") and not K.stage_valid(d, "cues", "k1")
    (d / "F0002_000000.jpg").unlink()
    assert not K.stage_valid(d, "frames", "k1")                      # every listed JPEG must exist
    assert not [p for p in d.iterdir() if p.name.endswith(".tmp")]


def test_stage_valid_cues_and_batches(tmp_path):
    c = tmp_path / "cues-k"
    c.mkdir()
    K.write_stage_json(c, "cues", "k")
    assert not K.stage_valid(c, "cues", "k")
    (c / "cues.json").write_text("{}", encoding="utf-8")
    assert K.stage_valid(c, "cues", "k")
    b = tmp_path / "batches-k"
    b.mkdir()
    for name in ("summary.json", "batches.json", "batch_001.md", "batch_002.md"):
        (b / name).write_text("x", encoding="utf-8")
    K.write_stage_json(b, "batches", "k", result={"n_batches": 2, "batch_images": [3, 2]})
    assert K.stage_valid(b, "batches", "k")
    (b / "batch_002.md").unlink()
    assert not K.stage_valid(b, "batches", "k")
    K.write_stage_json(b, "batches", "k", result={})
    assert not K.stage_valid(b, "batches", "k")
    st = read_json(c / "stage.json")
    st["status"] = "running"
    (c / "stage.json").write_text(json.dumps(st), encoding="utf-8")
    assert not K.stage_valid(c, "cues", "k")
    (c / "stage.json").write_text("{corrupt", encoding="utf-8")
    assert K.read_stage(c) is None and not K.stage_valid(c, "cues", "k")


def test_rmtree_robust_readonly(tmp_path):
    d = tmp_path / "x" / "y"
    d.mkdir(parents=True)
    f = d / "ro.jpg"
    f.write_bytes(b"1")
    os.chmod(f, stat.S_IREAD)
    assert K.rmtree_robust(tmp_path / "x") and not (tmp_path / "x").exists()
    assert K.rmtree_robust(tmp_path / "nothing")


def test_touch_last_used_and_dir_size(tmp_path):
    K.touch_last_used(tmp_path)
    assert (tmp_path / "last_used").read_text(encoding="utf-8").strip()
    (tmp_path / "a.bin").write_bytes(b"x" * 100)
    assert K.dir_size(tmp_path) >= 100


def test_plain_and_info_get():
    @dataclasses.dataclass(frozen=True)
    class Info:
        path: Path
        duration_s: float
        fps_avg: float = float("nan")
    info = Info(Path("C:/v.mp4"), 12.5)
    assert K.plain(info) == {"path": "C:/v.mp4", "duration_s": 12.5, "fps_avg": None}
    assert K.plain({"t": (1, 2), "s": {3}}) == {"t": [1, 2], "s": [3]}
    assert K.info_get(info, "duration_s") == 12.5 and K.info_get({"duration": 3}, "duration_s", "duration") == 3
    assert K.info_get({}, "x", default=7) == 7


# --- stage functions ------------------------------------------------------------------------------------

def test_stage_fn_overrides_shim_and_real(monkeypatch, tmp_path):
    shim = tmp_path / "shim.py"
    shim.write_text("def probe_video(p):\n    return {'shim': True}\n", encoding="utf-8")
    monkeypatch.setenv(K.SHIM_ENV, str(shim))
    assert K.stage_fn("probe_video")("x") == {"shim": True}
    monkeypatch.setitem(K.STAGE_OVERRIDES, "probe_video", lambda p: {"override": True})
    assert K.stage_fn("probe_video")("x") == {"override": True}
    monkeypatch.delenv(K.SHIM_ENV)
    assert K.stage_fn("effective_batch_params").__module__ == "va.batching"   # the real module, lazily imported
    with pytest.raises(KeyError):
        K.stage_fn("no_such_stage")


# --- lock -----------------------------------------------------------------------------------------------

def test_lock_acquire_release(tmp_path):
    p = tmp_path / ".lock"
    with K.VideoLock(p) as lk:
        doc = json.loads(p.read_text(encoding="utf-8"))
        assert doc["pid"] == os.getpid() and doc["token"] == lk.token
    assert not p.exists()


def test_lock_second_waits_then_times_out(tmp_path):
    p = tmp_path / ".lock"
    msgs = []
    with K.VideoLock(p):
        t0 = time.monotonic()
        with pytest.raises(K.LockTimeout) as exc:
            K.VideoLock(p, wait_s=0.3, poll_s=0.05, on_wait=msgs.append).acquire()
        assert time.monotonic() - t0 >= 0.3 and "busy" in str(exc.value)
        assert msgs and "waiting for the lock" in msgs[0]


def test_lock_second_gets_it_after_release(tmp_path):
    p = tmp_path / ".lock"
    first = K.VideoLock(p).acquire()
    got = []

    def second():
        with K.VideoLock(p, wait_s=5, poll_s=0.05) as lk:
            got.append(lk.waited_s)

    t = threading.Thread(target=second)
    t.start()
    time.sleep(0.3)
    assert not got                       # still waiting while the first holder keeps the lock
    first.release()
    t.join(5)
    assert got and not p.exists()        # acquired after the release, then released in turn


def test_lock_stale_is_broken_live_is_not(tmp_path):
    p = tmp_path / ".lock"
    p.write_text(json.dumps({"token": "x", "pid": 999999, "host": "h", "created": "before"}), encoding="utf-8")
    old = time.time() - 3600
    os.utime(p, (old, old))
    lk = K.VideoLock(p, stale_s=600, wait_s=1, poll_s=0.05).acquire()
    assert lk.broke_stale and json.loads(p.read_text(encoding="utf-8"))["token"] == lk.token
    lk.release()
    p.write_text(json.dumps({"token": "y"}), encoding="utf-8")         # fresh: not stale
    with pytest.raises(K.LockTimeout):
        K.VideoLock(p, stale_s=600, wait_s=0.2, poll_s=0.05).acquire()
    assert json.loads(p.read_text(encoding="utf-8"))["token"] == "y"  # someone else's lock is left alone
    assert not list(tmp_path.glob(".lock.stale-*"))


def test_lock_heartbeat_refreshes_mtime(tmp_path):
    p = tmp_path / ".lock"
    with K.VideoLock(p, heartbeat_s=0.05):
        old = time.time() - 3600
        os.utime(p, (old, old))
        deadline = time.time() + 3
        while time.time() < deadline and time.time() - p.stat().st_mtime > 60:
            time.sleep(0.02)
        assert time.time() - p.stat().st_mtime < 60


def test_lock_release_keeps_foreign_lock(tmp_path):
    p = tmp_path / ".lock"
    lk = K.VideoLock(p).acquire()
    p.write_text(json.dumps({"token": "other"}), encoding="utf-8")
    lk.release()
    assert p.exists()


def _ended_pid() -> int:
    """The pid of a process of this machine that has just ended (and was collected)."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait(timeout=60)
    return proc.pid


def test_lock_records_its_process(tmp_path):
    p = tmp_path / ".lock"
    with K.VideoLock(p):
        doc = json.loads(p.read_text(encoding="utf-8"))
    assert doc["pid"] == os.getpid() and doc["host"] == socket.gethostname()
    assert doc["started"] == K.process_state(os.getpid())[1] and doc["pidns"] == K._pid_namespace()
    if sys.platform.startswith("linux"):
        assert doc["started"] and doc["pidns"]                     # what tells a reused pid apart


def test_lock_of_an_ended_process_is_taken_at_once(tmp_path):
    """A prepare.py killed hard (the task manager, SIGKILL, TerminateProcess on Windows, where no handler runs)
    leaves its lock with a fresh heartbeat: the next one used to wait about 10 minutes for it to go stale."""
    p = tmp_path / ".lock"
    dead = {"token": "dead", "pid": _ended_pid(), "host": socket.gethostname(), "started": "1",
            "pidns": K._pid_namespace(), "created": "now"}
    p.write_text(json.dumps(dead), encoding="utf-8")
    msgs = []
    t0 = time.monotonic()
    lk = K.VideoLock(p, wait_s=0, on_wait=msgs.append).acquire()
    assert time.monotonic() - t0 < 5 and lk.broke_stale and not msgs
    assert json.loads(p.read_text(encoding="utf-8"))["token"] == lk.token
    lk.release()
    assert not p.exists() and not list(tmp_path.glob(".lock.stale-*"))


@pytest.mark.parametrize("change, state, gone", [
    ({}, (False, None), True),                                       # no process with that pid
    ({}, (True, "100"), False),                                      # the same process, alive
    ({}, (True, "999"), True),                                       # a later process reusing the pid
    ({}, (True, None), False),                                       # alive, start unknown (macOS): wait
    ({"started": None}, (True, "999"), False),                       # a lock without its start: wait
    ({}, (None, None), False),                                       # cannot tell
    ({"host": "other-machine"}, None, False),                        # another machine sharing the folder
    ({"pidns": "pid:[1]"}, None, False),                             # another container (Linux)
    ({"pid": True}, None, False),
    ({"pid": -5}, None, False),
    ({"pid": None}, None, False),
])
def test_owner_gone(monkeypatch, change, state, gone):
    calls = []
    monkeypatch.setattr(K, "process_state", lambda pid: calls.append(pid) or state)
    doc = {"token": "t", "pid": 4242, "host": socket.gethostname(), "started": "100", "pidns": K._pid_namespace(),
           **change}
    assert K.owner_gone(json.dumps(doc)) is gone
    assert calls == ([] if state is None else [4242])               # another machine's pid is never looked up
    assert K.owner_gone(None) is False and K.owner_gone("{corrupt") is False and K.owner_gone("[]") is False


class FakeKernel32:
    """OpenProcess, GetExitCodeProcess, GetProcessTimes, CloseHandle: Windows simulated (``procs``: pid -> (exit
    code, creation time); ``denied``: pids that exist under another user)."""

    def __init__(self, procs, denied=(), times_fail=False):
        self.procs, self.denied, self.times_fail = procs, set(denied), times_fail
        self.error, self.closed = 0, []

    def OpenProcess(self, access, inherit, pid):
        assert access == 0x1000 and not inherit                   # PROCESS_QUERY_LIMITED_INFORMATION only
        if pid in self.procs:
            return 1000 + pid
        self.error = 5 if pid in self.denied else 87 if pid > 0 else 6
        return None

    def GetExitCodeProcess(self, handle, code):
        code._obj.value = self.procs[handle - 1000][0]
        return 1

    def GetProcessTimes(self, handle, created, *others):
        assert len(others) == 3
        if self.times_fail:
            return 0
        created._obj.value = self.procs[handle - 1000][1]
        return 1

    def CloseHandle(self, handle):
        self.closed.append(handle)
        return 1


def test_win_process_state_by_simulation():
    """Windows: no signal at all (os.kill would end the process); a process that ended but that something
    still holds a handle on answers with its exit code, not STILL_ACTIVE (259)."""
    k32 = FakeKernel32({10: (259, 133_000_000_000_000_000), 11: (0, 133_000_000_000_000_001)}, denied={12})
    api = (k32, lambda: k32.error)
    assert K._win_process_state(10, api) == (True, "133000000000000000")
    assert K._win_process_state(11, api) == (False, None)          # exited
    assert K._win_process_state(12, api) == (True, None)           # access denied: it exists
    assert K._win_process_state(13, api) == (False, None)          # ERROR_INVALID_PARAMETER: no such process
    assert K._win_process_state(-1, api) == (None, None)           # another error: cannot tell
    assert k32.closed == [1010, 1011]                               # every handle opened is closed
    k32.times_fail = True
    assert K._win_process_state(10, api) == (True, None)


def test_heartbeat_does_not_renew_a_lock_taken_meanwhile(tmp_path):
    """After a sleep of more than 10 minutes another process broke this lock and holds its own: the heartbeat
    used to refresh that other lock, and nothing ever read ``lost``."""
    p = tmp_path / ".lock"
    lk = K.VideoLock(p, heartbeat_s=3600).acquire()
    lk.check()                                                      # still ours: no error
    old = time.time() - 3600
    p.write_text(json.dumps({"token": "other", "pid": 1, "host": "other-machine"}), encoding="utf-8")
    os.utime(p, (old, old))
    lk.heartbeat_s = 0.01
    beat = threading.Thread(target=lk._beat)                        # one heartbeat, now
    beat.start()
    beat.join(10)
    assert not beat.is_alive() and lk.lost
    assert abs(p.stat().st_mtime - old) < 1                         # not renewed
    with pytest.raises(K.LockLost) as exc:
        lk.check()
    assert "taken by another process" in str(exc.value) and "other-machine" in str(exc.value)
    lk.release()
    assert json.loads(p.read_text(encoding="utf-8"))["token"] == "other"   # the other one's lock stays


# --- GC ----------------------------------------------------------------------------------------------

def test_gc_cache(tmp_path):
    cache_dir = tmp_path / "cache"
    now = time.time()
    for name, age_days, locked in (("old-11111111", 40, False), ("new-22222222", 2, False),
                                   ("old-locked-33333333", 40, True), ("no-last-used-44444444", None, False)):
        d = cache_dir / name / "frames-k"
        d.mkdir(parents=True)
        (d / "F0001.jpg").write_bytes(b"x" * 1000)
        if age_days is not None:
            K.touch_last_used(d.parent)
            t = now - age_days * 86400
            os.utime(d.parent / "last_used", (t, t))
        if locked:
            (d.parent / ".lock").write_text("{}", encoding="utf-8")
    res = K.gc_cache(cache_dir, 30, now=now)
    assert [r["key"] for r in res["removed"]] == ["old-11111111"]
    assert res["freed_bytes"] >= 1000 and res["kept"] == 2
    assert [s["key"] for s in res["skipped"]] == ["old-locked-33333333"]
    assert not (cache_dir / "old-11111111").exists() and (cache_dir / "new-22222222").exists()
    assert K.gc_cache(tmp_path / "missing", 30)["removed"] == []


def test_gc_cache_skips_a_video_being_transcribed(tmp_path):
    # a transcription holds only .transcript.lock, for hours: its folder stays, even with --gc 0, until that lock
    # has had no heartbeat for stale_s (its process died)
    cache_dir = tmp_path / "cache"
    now = time.time()
    entry = cache_dir / "meeting-55555555"
    chunk = entry / "transcript-k" / "partial" / "chunk_000.json"
    chunk.parent.mkdir(parents=True)
    chunk.write_text("{}", encoding="utf-8")
    K.touch_last_used(entry)
    old = now - 40 * 86400
    os.utime(entry / "last_used", (old, old))
    (entry / ".transcript.lock").write_text("{}", encoding="utf-8")
    for days in (30, 0):
        res = K.gc_cache(cache_dir, days, now=now)
        assert res["removed"] == [] and res["skipped"] == [{"key": entry.name, "reason": "in use (active lock)"}]
    assert chunk.is_file()
    os.utime(entry / ".transcript.lock", (old, old))
    assert [r["key"] for r in K.gc_cache(cache_dir, 30, now=now)["removed"]] == [entry.name]


def _old_entry(cache_dir: Path, name: str, days: float = 40) -> Path:
    entry = cache_dir / name
    (entry / "frames-k").mkdir(parents=True)
    (entry / "frames-k" / "F0001.jpg").write_bytes(b"x" * 100)
    K.touch_last_used(entry)
    t = time.time() - days * 86400
    os.utime(entry / "last_used", (t, t))
    return entry


def test_gc_cache_keeps_folders_that_are_not_the_skills(tmp_path):
    """VIDEO_ANALYSIS_HOME on a folder that already had a cache/ of the person's: --gc deleted any folder in
    it unused for DAYS, and with --gc 0 all of them. Only folders named like a video's key are the skill's."""
    cache_dir = tmp_path / "cache"
    video = _old_entry(cache_dir, "lesson-1a2b3c4d")
    figures = cache_dir / "thesis-figures"
    figures.mkdir()
    (figures / "fig1.png").write_bytes(b"png")
    old = time.time() - 45 * 86400
    os.utime(figures, (old, old))
    others = [cache_dir / name for name in ("Photos 2025", "lesson-1A2B3C4E", "lesson-1a2b3c4", "backup_12345678")]
    for d in others:
        d.mkdir()
    res = K.gc_cache(cache_dir, 0)
    assert [r["key"] for r in res["removed"]] == ["lesson-1a2b3c4d"] and not video.exists()
    assert res["foreign"] == sorted([figures.name] + [d.name for d in others], key=lambda n: n.casefold())
    assert (figures / "fig1.png").read_bytes() == b"png" and all(d.is_dir() for d in others)
    assert not [p for p in cache_dir.iterdir() if ".gc-" in p.name]


def test_gc_cache_holds_both_locks_while_it_deletes(tmp_path, monkeypatch):
    """A prepare.py that starts on the video while --gc measures and deletes its folder: --gc used to take no
    lock, so the prepare took one and validated its stages, and --gc then deleted the folder under it."""
    cache_dir = tmp_path / "cache"
    entry = _old_entry(cache_dir, "lesson-1a2b3c4d")
    seen = []
    real_size = K.dir_size

    def prepare_meanwhile(path):
        for name in K.LOCK_FILES:
            with pytest.raises(K.LockTimeout):
                K.VideoLock(Path(path) / name, wait_s=0.2, poll_s=0.05).acquire()
            seen.append(name)
        return real_size(path)
    monkeypatch.setattr(K, "dir_size", prepare_meanwhile)
    res = K.gc_cache(cache_dir, 30)
    assert seen == list(K.LOCK_FILES) and [r["key"] for r in res["removed"]] == [entry.name] and not entry.exists()


def test_gc_cache_skips_a_folder_in_use_and_rechecks_under_the_locks(tmp_path, monkeypatch):
    cache_dir = tmp_path / "cache"
    busy, used = _old_entry(cache_dir, "lesson-1a2b3c4d"), _old_entry(cache_dir, "exam-5e6f7a8b")
    with K.VideoLock(busy / ".lock"):                               # a live prepare.py of this machine
        res = K.gc_cache(cache_dir, 0)
        assert res["skipped"] == [{"key": busy.name, "reason": "in use (active lock)"}] and busy.is_dir()
        assert json.loads((busy / ".lock").read_text(encoding="utf-8"))["pid"] == os.getpid()
    assert [r["key"] for r in res["removed"]] == [used.name]
    # used just before --gc took the locks (a prepare.py that has finished meanwhile): kept
    used = _old_entry(cache_dir, "exam-5e6f7a8b")
    real_acquire = K.VideoLock.acquire

    def acquire(self):
        if self.path == used / ".lock":
            K.touch_last_used(used)
        return real_acquire(self)
    monkeypatch.setattr(K.VideoLock, "acquire", acquire)
    res = K.gc_cache(cache_dir, 30)
    assert res["kept"] == 1 and [r["key"] for r in res["removed"]] == [busy.name]   # busy is free now
    assert (used / "frames-k" / "F0001.jpg").is_file() and not list(used.glob(".*lock"))   # locks released


def test_gc_cache_leaves_whole_a_folder_it_cannot_move(tmp_path, monkeypatch):
    """Windows: a file open in the folder (an image viewer, an analysis reading its batches) stops the move;
    the folder stays whole and is reported, instead of half deleted. A move that an earlier --gc could not
    finish deleting is deleted by the next one."""
    cache_dir = tmp_path / "cache"
    entry = _old_entry(cache_dir, "lesson-1a2b3c4d")
    real_rename = os.rename

    def busy(src, dst):
        if Path(src) == entry:
            raise PermissionError(32, "The process cannot access the file because it is being used by another process")
        return real_rename(src, dst)
    monkeypatch.setattr(os, "rename", busy)
    res = K.gc_cache(cache_dir, 0)
    assert res["removed"] == [] and [f["key"] for f in res["failed"]] == [entry.name]
    assert (entry / "frames-k" / "F0001.jpg").is_file() and (entry / "last_used").is_file()
    assert not list(entry.glob(".*lock"))
    monkeypatch.setattr(os, "rename", real_rename)
    grave = cache_dir / "exam-5e6f7a8b.gc-0a1b2c3d"
    (grave / "frames-k").mkdir(parents=True)
    res = K.gc_cache(cache_dir, 0)
    assert [r["key"] for r in res["removed"]] == [entry.name] and res["foreign"] == [] and not grave.exists()


# --- worker ---------------------------------------------------------------------------------------------

def _job(tmp_path, fakes, **over):
    video = fake_video(tmp_path / "v" / "lesson.mp4", n_frames=25)
    vtt = fake_vtt(tmp_path / "v" / "lesson.vtt")
    params = {"cues": fakes["effective_cue_params"]({}), "frames": fakes["effective_frame_params"]({}),
              "batches": fakes["effective_batch_params"]({})}
    vkey = K.video_key(video)
    meta = {"title": "lesson", "video_path": as_posix(video), "vtt_path": as_posix(vtt)}
    job = {"vid": "v1", "slug": "lesson", "title": "lesson", "video_path": str(video), "vtt_path": str(vtt),
           "video_key": vkey, "video_dir": str(tmp_path / "cache" / vkey), "keys": K.stage_keys(vkey, vtt, params, meta),
           "params": params, "info": None, "force": [], "meta": meta, "quiet": True,
           "log_path": str(tmp_path / "log.txt"), "progress_path": str(tmp_path / "progress.json")}
    job.update(over)
    return job


def _calls(tmp_path):
    p = tmp_path / "calls.txt"
    out = p.read_text(encoding="utf-8").split()[0::3] if p.exists() else []
    if p.exists():
        p.unlink()
    return out


def test_prepare_video_builds_then_hits(tmp_path, fakes):
    job = _job(tmp_path, fakes)
    r = K.prepare_video(job)
    assert r["ok"], r["error"]
    assert r["cache_hit"] == {"cues": False, "frames": False, "batches": False}
    assert r["batches"] == {"n_batches": 2, "batch_images": [20, 5], "batch_frames": [20, 5], "n_frames": 25}
    assert r["summary"]["n_frames"] == 25 and r["info"]["duration_s"] == 300.0
    vdir = Path(job["video_dir"])
    assert (vdir / "last_used").exists() and (vdir / "probe.json").exists() and not (vdir / ".lock").exists()
    assert read_json(vdir / "source.json")["video_key"] == job["video_key"]
    for s in K.STAGES:
        assert K.stage_valid(vdir / f"{s}-{job['keys'][s]}", s, job["keys"][s])
    st = read_json(vdir / f"frames-{job['keys']['frames']}" / "stage.json")
    assert st["result"]["n_frames"] == 25 and st["video_key"] == job["video_key"]
    assert read_json(job["progress_path"])["state"] == "ready"
    assert _calls(tmp_path) == ["cues", "frames", "batches"]
    r2 = K.prepare_video(job)
    assert r2["ok"] and r2["cache_hit"] == {"cues": True, "frames": True, "batches": True} and _calls(tmp_path) == []
    assert r2["batches"] == r["batches"] and r2["timing_s"] == {}


def test_prepare_video_force_and_invalid_upstream(tmp_path, fakes):
    job = _job(tmp_path, fakes)
    K.prepare_video(job)
    _calls(tmp_path)
    assert K.prepare_video({**job, "force": sorted(K.expand_force("cues"))})["ok"]
    assert _calls(tmp_path) == ["cues", "batches"]
    stage = Path(job["video_dir"]) / f"cues-{job['keys']['cues']}" / "stage.json"
    stage.unlink()                                       # an interrupted cues stage: rebuilt, and the batches too
    r = K.prepare_video(job)
    assert r["cache_hit"] == {"cues": False, "frames": True, "batches": False} and _calls(tmp_path) == ["cues", "batches"]
    leftover = Path(job["video_dir"]) / "frames-deadbeef"
    leftover.mkdir()
    (leftover / "junk.jpg").write_bytes(b"x")
    K.prepare_video({**job, "keys": {**job["keys"], "frames": "deadbeef"}})
    assert not (leftover / "junk.jpg").exists() and (leftover / "stage.json").exists()


def test_prepare_video_failures(tmp_path, fakes):
    bad = _job(tmp_path, fakes)
    Path(bad["video_path"]).write_text(json.dumps({"fail": "frames"}), encoding="utf-8")
    r = K.prepare_video(bad)
    assert not r["ok"] and r["error"]["code"] == "video_failed" and "frames" in r["error"]["detail"]
    assert "Traceback" in Path(bad["log_path"]).read_text(encoding="utf-8")
    assert not (Path(bad["video_dir"]) / ".lock").exists()
    missing = _job(tmp_path / "m", fakes)
    Path(missing["video_path"]).unlink()
    r = K.prepare_video(missing)
    assert not r["ok"] and "video missing" in r["error"]["detail"]
    changed = _job(tmp_path / "c", fakes, expected_fp="00000000")
    r = K.prepare_video(changed)
    assert not r["ok"] and "changed" in r["error"]["detail"]


def test_prepare_video_lock_timeout(tmp_path, fakes):
    job = _job(tmp_path, fakes, lock={"wait_s": 0.2, "poll_s": 0.05})
    Path(job["video_dir"]).mkdir(parents=True)
    with K.VideoLock(Path(job["video_dir"]) / ".lock"):
        r = K.prepare_video(job)
    assert not r["ok"] and r["error"]["code"] == "video_failed" and "another prepare.py" in r["error"]["detail"]


def test_prepare_video_interrupt_releases_lock(tmp_path, fakes):
    job = _job(tmp_path, fakes)
    Path(job["video_path"]).write_text(json.dumps({"interrupt": True}), encoding="utf-8")
    with pytest.raises(KeyboardInterrupt):
        K.prepare_video(job)
    assert not (Path(job["video_dir"]) / ".lock").exists()


def test_prepare_video_whose_lock_was_taken_does_not_publish(tmp_path, fakes, monkeypatch):
    """The computer slept for more than 10 minutes during the extraction, and another prepare.py broke the lock
    and holds its own: the frames this one made are not published (no stage.json), nor what follows."""
    job = _job(tmp_path, fakes)
    lock = Path(job["video_dir"]) / ".lock"
    real = fakes["run_frames_stage"]

    def taken_meanwhile(src, info, params, out_dir, progress=None):
        res = real(src, info, params, out_dir, progress)
        lock.write_text(json.dumps({"token": "other", "pid": 4242, "host": "other-machine"}), encoding="utf-8")
        return res
    monkeypatch.setitem(K.STAGE_OVERRIDES, "run_frames_stage", taken_meanwhile)
    r = K.prepare_video(job)
    assert not r["ok"] and r["error"]["code"] == "video_failed"
    assert r["error"]["detail"].startswith("frames: lock ") and "taken by another process" in r["error"]["detail"]
    vdir = Path(job["video_dir"])
    assert (vdir / f"cues-{job['keys']['cues']}" / "stage.json").is_file()          # published before: kept
    assert not (vdir / f"frames-{job['keys']['frames']}" / "stage.json").exists()
    assert not (vdir / f"batches-{job['keys']['batches']}").exists()
    assert json.loads(lock.read_text(encoding="utf-8"))["token"] == "other"         # the other one's, left alone


def test_prepare_video_stage_unavailable(tmp_path, fakes, monkeypatch):
    job = _job(tmp_path, fakes)

    def broken(name):
        raise K.StageUnavailable("va.render could not be imported (test)")
    monkeypatch.delitem(K.STAGE_OVERRIDES, "run_batches_stage")
    monkeypatch.setattr(K, "stage_fn", lambda name: broken(name) if name == "run_batches_stage" else fakes[name])
    r = K.prepare_video(job)
    assert not r["ok"] and r["error"]["code"] == "incomplete_install"


def test_prepare_video_without_n_images_falls_back(tmp_path, fakes, monkeypatch):
    real = fakes["run_batches_stage"]

    def no_images(frames, cues, params, out_dir, meta):
        res = real(frames, cues, params, out_dir, meta)
        for b in res["batches"]["batches"]:
            del b["n_images"]
        return res
    monkeypatch.setitem(K.STAGE_OVERRIDES, "run_batches_stage", no_images)
    r = K.prepare_video(_job(tmp_path, fakes))
    assert r["ok"] and r["batches"]["batch_images"] == [20, 5] and any("n_images" in w for w in r["warnings"])


def test_prepare_video_writes_missing_summary(tmp_path, fakes, monkeypatch):
    real = fakes["run_batches_stage"]

    def no_files(frames, cues, params, out_dir, meta):
        res = real(frames, cues, params, out_dir, meta)
        (Path(out_dir) / "summary.json").unlink()
        (Path(out_dir) / "batches.json").unlink()
        return res
    monkeypatch.setitem(K.STAGE_OVERRIDES, "run_batches_stage", no_files)
    job = _job(tmp_path, fakes)
    r = K.prepare_video(job)
    bdir = Path(job["video_dir"]) / f"batches-{job['keys']['batches']}"
    assert r["ok"] and (bdir / "summary.json").exists() and (bdir / "batches.json").exists()
    assert read_json(bdir / "summary.json")["paths"]["batches_dir"] == as_posix(bdir)


# --- warm path: a fully cached video needs no ffprobe and no tool check (integration) --------------------

def test_stage_hits_force_and_upstream_rule(tmp_path, fakes):
    job = _job(tmp_path, fakes)
    vdir, keys = Path(job["video_dir"]), job["keys"]
    assert K.stage_hits(vdir, keys) == {"cues": False, "frames": False, "batches": False}
    assert K.prepare_video(job)["ok"]
    assert K.stage_hits(vdir, keys) == {"cues": True, "frames": True, "batches": True}
    assert K.stage_hits(vdir, keys, K.expand_force("batches")) == {"cues": True, "frames": True, "batches": False}
    assert K.stage_hits(vdir, keys, {"frames"}) == {"cues": True, "frames": False, "batches": False}  # upstream rule
    (vdir / f"cues-{keys['cues']}" / "stage.json").unlink()
    assert K.stage_hits(vdir, keys) == {"cues": False, "frames": True, "batches": False}


def test_cached_probe(tmp_path, fakes):
    job = _job(tmp_path, fakes)
    vdir = Path(job["video_dir"])
    assert K.cached_probe(vdir, job["video_path"]) is None             # nothing cached yet
    assert K.prepare_video(job)["ok"]
    doc = K.cached_probe(vdir, job["video_path"])
    assert doc == read_json(vdir / "probe.json") and doc["duration_s"] == 300.0
    assert K.cached_probe(vdir, job["video_path"].upper()) == doc      # compared with NFC.casefold (Windows)
    assert K.cached_probe(vdir, tmp_path / "other.mp4") is None         # probe.json of another file
    for bad in ('{"path": "x"}', "[1, 2]", "{not json", json.dumps({**doc, "duration_s": 0})):
        (vdir / "probe.json").write_text(bad, encoding="utf-8")
        assert K.cached_probe(vdir, job["video_path"]) is None


def test_prepare_video_reprobes_a_cached_info_before_building(tmp_path, fakes, monkeypatch):
    """prepare.py hands the cached probe.json dict only for a fully cached video. If a stage turns
    out to be missing under the lock (deleted meanwhile), the worker probes again instead of giving
    the plain dict to the frame engine."""
    job = _job(tmp_path, fakes)
    assert K.prepare_video(job)["ok"]
    _calls(tmp_path)
    probes = []
    real = fakes["probe_video"]
    monkeypatch.setitem(K.STAGE_OVERRIDES, "probe_video", lambda p: probes.append(p) or real(p))
    cached = K.cached_probe(job["video_dir"], job["video_path"])
    r = K.prepare_video({**job, "info": cached, "info_from_cache": True})
    assert r["ok"] and probes == [] and r["cache_hit"] == {"cues": True, "frames": True, "batches": True}
    assert r["info"] == cached
    (Path(job["video_dir"]) / f"frames-{job['keys']['frames']}" / "stage.json").unlink()
    r = K.prepare_video({**job, "info": cached, "info_from_cache": True})
    assert r["ok"] and len(probes) == 1 and _calls(tmp_path) == ["frames", "batches"]


# --- stop signals ----------------------------------------------------------------------------------------

class FakeSignal:
    """The signal module of a system: Windows has SIGBREAK and no SIGHUP; macOS and Linux the reverse."""

    def __init__(self, **sigs):
        self.__dict__.update(sigs)
        self.set = {}

    def signal(self, sig, handler):
        if sig == 9:
            raise OSError(22, "Invalid argument")                  # a signal no program can catch
        self.set[sig] = handler


@pytest.mark.parametrize("system, sigs, names", [
    ("windows", {"SIGINT": 2, "SIGTERM": 15, "SIGBREAK": 21}, ["SIGTERM", "SIGBREAK"]),
    ("posix", {"SIGINT": 2, "SIGTERM": 15, "SIGHUP": 1}, ["SIGTERM", "SIGHUP"]),
])
def test_stop_signals_take_the_ctrl_c_path_once(monkeypatch, system, sigs, names):
    """SIGTERM (the end of a task), SIGHUP (of its terminal) and SIGBREAK (Ctrl+Break on Windows) used to
    end prepare.py at once: no JSON, the lock left behind, the request not marked. Now they raise
    KeyboardInterrupt, the path of Ctrl+C, once: a second signal does not cut the way out short."""
    fake = FakeSignal(**sigs)
    monkeypatch.setattr(K, "signal", fake)
    for key in ("asked", "worker", "busy"):
        monkeypatch.setitem(K._stop, key, False)
    assert K.handle_stop_signals() == names
    assert set(fake.set) == {sigs[n] for n in names} and set(fake.set.values()) == {K._on_stop_signal}
    assert K.handle_stop_signals(("SIGTERM", "SIGKILL")) == ["SIGTERM"]   # absent here: skipped
    fake.SIGKILL = 9
    assert K.handle_stop_signals(("SIGKILL",)) == []                       # refused by the system: skipped
    with pytest.raises(KeyboardInterrupt):
        K._on_stop_signal(15, None)
    assert K._on_stop_signal(15, None) is None                             # the second one changes nothing


def test_stop_signals_in_a_pool_worker(tmp_path, fakes, monkeypatch):
    """A worker (cache.child_init) stops the Ctrl+C way inside a video (its lock released, ffmpeg killed), exits
    between two videos, and takes no new video once told to stop (one may already be queued for it)."""
    for key, value in (("asked", False), ("worker", True), ("busy", True)):
        monkeypatch.setitem(K._stop, key, value)
    with pytest.raises(KeyboardInterrupt):
        K._on_stop_signal(15, None)
    monkeypatch.setitem(K._stop, "asked", False)
    monkeypatch.setitem(K._stop, "busy", False)
    with pytest.raises(SystemExit):
        K._on_stop_signal(15, None)
    job = _job(tmp_path, fakes)
    with pytest.raises(KeyboardInterrupt):
        K.pool_job(job)                                                    # told to stop: no new video
    assert not Path(job["video_dir"]).exists() and not K._stop["busy"]
    monkeypatch.setitem(K._stop, "asked", False)
    seen = []
    real = fakes["run_cues_stage"]
    monkeypatch.setitem(K.STAGE_OVERRIDES, "run_cues_stage", lambda *a: seen.append(K._stop["busy"]) or real(*a))
    assert K.pool_job(job)["ok"] and seen == [True] and not K._stop["busy"]
