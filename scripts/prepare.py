#!/usr/bin/env python
"""Deterministic preparation for the video-analysis skill: unique frames, subtitles, batches and workflow_args.

From the skill (always the Bash tool), with --skill first: the restricted mode, the only one SKILL.md pre-approves.
<request> is the path check_environment.py --skill --paths gave for this call:
    python prepare.py --skill --request "<request>" --estimate
    python prepare.py --skill --request "<request>"
    python prepare.py --skill --resume <run_id> [--roles agents|inline] [--max-batches N] [--curation plan|batches]
In that mode nothing else is accepted (reference/contracts.md, section 2): no --home, no --json-out, no video
on the command line, no --gc, no --force; the request is a file of <home>/requests with a generated name, and
--resume takes only a run_id, of a run made by this version (an older one: run_too_old).
Manual use (without --skill; from Claude Code, each call asks for permission):
    python prepare.py --request "<home>/requests/request.md" [--estimate]
    python prepare.py --resume <run_id|run_dir|latest> [options]
    python prepare.py INPUT [INPUT ...] [--objective-file MD | --objective "text"] [--run [NAME]] [options]
    python prepare.py --gc [DAYS]

stdout: exactly one JSON line (the last one), also written to <run_dir>/prepare.json and to logs/.
stderr: first "run_dir: …", then the progress; <run_dir>/status.json is updated every 5 s.
Subtitles: the .vtt of the same name; without one, the video is transcribed here with WhisperX, in the
transcription environment of the setup (scripts/transcribe.py; scripts/va/transcript.py), one video at a
time, before anything else, and the subtitles go next to the video (--num-speakers, --whisper-model,
--audio-language). Without that environment, a video without subtitles stops the run (missing_vtt).
Webcam timeline: with the DeepFace environment of the setup, before extracting the frames, prepare.py runs
scripts/webcam_mask.py in it (a probe, then the full scan if a face shows up) and keeps the timeline in the
video's cache (--webcam-timeline auto|on|off; scripts/va/webcam.py).
Exit code: 0 ok · 2 input · 3 environment · 4 a video failed (the others come in the JSON) · 130 interrupted.
Contracts: reference/contracts.md; full CLI: docs/design-deterministic.md §2.
"""
import os
import sys

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")  # also for spawned worker processes

import argparse  # noqa: E402
import contextlib  # noqa: E402
import json  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402
# multiprocessing, concurrent.futures and traceback are imported where they are used: a fully
# cached run never needs them (design §9: warm cache <= 2 s per video)

SCRIPTS_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import va  # noqa: E402

# A Python older than 3.10 stops here, before the imports below, which need it. As in any failure, stdout gets
# the one JSON line (reference/contracts.md, section 3): what envelope() returns, written out by hand because
# nothing else is loaded yet (tests/test_min_python.py compares the two). The [MISSING] line goes to stderr.
if va.old_python():
    print(va.old_python(), file=sys.stderr)
    print(json.dumps({
        "ok": False,
        "error": {"code": "missing_dependency", "detail": va.old_python(label=False) + ": run /video-analysis setup"},
        "mode": "prepare", "version": va.VERSION, "home": None, "run_id": None, "run_dir": None, "json_path": None,
        "videos": [], "estimate": None, "env": None,
        "script_path": str(SKILL_DIR / "workflow" / "video-analysis.js").replace("\\", "/"), "workflow_args": None,
        "errors": [], "warnings": []}, separators=(",", ":")))
    sys.exit(3)

from va import WEBCAM_DEFAULTS, WORKFLOW_DEFAULTS, WORKSPACE_DIRS, environment, cache, contracts, discover, runs, webcam  # noqa: E402
from va import transcript  # noqa: E402
from va.frame_params import stored_frame_params  # noqa: E402
from va.common import (as_posix, atomic_write_bytes, fmt_hms, parse_time, read_json, resolve_unicode_paths,  # noqa: E402
                       setup_console, video_title, workspace_home, write_json, write_text)

SCRIPT_PATH = as_posix(SKILL_DIR / "workflow" / "video-analysis.js")
WEBCAM_SCRIPT = SCRIPTS_DIR / "webcam_mask.py"   # run with the Python of the DeepFace environment
TRANSCRIBE_SCRIPT = SCRIPTS_DIR / "transcribe.py"   # run with the Python of the transcription environment
RUN_VTT = "subtitles.vtt"   # <run_dir>/v<N>/: a copy of transcribed subtitles, for a resume after --gc
STATUS_INTERVAL_S = 5.0
WORKERS_STOP_S = 15.0   # interrupted: how long the pool workers get to release their locks and kill ffmpeg
LONG_PATH = 240
DEFAULT_LANGUAGE = "en"   # of the reports; SKILL.md passes the objective's language when it is not English

EXIT = {
    "invalid_usage": 2, "invalid_request": 2, "missing_objective": 2, "invalid_option": 2,
    "video_not_found": 2, "permission_denied": 2, "missing_vtt": 2, "run_not_found": 2, "inconsistent_run": 2,
    "run_too_large": 2, "run_too_old": 2,
    "missing_ffmpeg": 3, "missing_dependency": 3, "workspace_not_writable": 3, "incomplete_install": 3,
    "video_failed": 4,
    "interrupted": 130,
    "internal_error": 1,
}
_REASONS = {"not_found": "nothing at this path", "folder_without_videos": "folder without videos (the search does not go into subfolders)",
            "glob_without_videos": "the wildcard matched no video"}
_BACKSLASH = ('on macOS and Linux, a {what} with a "\\" in the name of the file or of a folder above it is not '
              'supported (the skill writes every path with "/" only): {paths}. Rename the file or the folder')
# The restricted mode (--skill as the first argument): the options the skill's flow uses (each tuple: the
# option's names), and whether it takes a value (True), takes none (False) or may take one (None). Whatever is
# not in these two tables is refused before anything is created: --home, --json-out, --objective-file, a video
# on the command line, --gc, --force, the options for manual use, an abbreviation.
SKILL_OPTIONS = {("--request",): True, ("--resume",): True, ("--jobs",): True,
                 ("--estimate",): False, ("--quiet",): False, ("--ascii",): False,
                 ("--speaker-shots",): None}
# only next to --resume: what a resume may change (in a new analysis these are lines of the request)
RESUME_OPTIONS = {("--roles",): True, ("--max-batches",): True, ("--parallel",): True, ("--analyst-effort",): True,
                  ("--curator-effort",): True, ("--curator-model",): True, ("--analyst-model",): True,
                  ("--curation",): True}
_DENIED_HINT = {   # permission_denied, by "is this macOS?": what the person does about it
    True: ("On macOS this is usually the privacy protection: an app reads the Desktop, Documents and Downloads "
           "folders, iCloud Drive, external drives and network volumes only after the person allows it, in System "
           "Settings → Privacy & Security → Files & Folders (or Full Disk Access), for the app that runs Claude Code "
           "(the terminal, or the Claude app); then reopen that app. Or move the videos to a folder outside the "
           "protected ones, such as a new folder in the home"),
    False: "Give this user permission to open the folder and to list it, or move the videos to a folder that it can read",
}


# what else --resume takes, in any mode (the parser's names): every other option is refused by name
RESUME_GENERAL = ("resume", "skill", "home", "jobs", "ignore_agent_limit", "json_out", "ascii", "quiet", "debug")


class Fail(Exception):
    """Stops prepare.py with ``{"ok": false, "error": {code, detail}}`` and the code's exit status."""

    def __init__(self, code: str, detail: str, **extra):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail, self.extra = code, detail, extra


def permission_denied(refused: list[tuple[str, str]], macos: bool | None = None) -> Fail:
    """The error for folders that the system refused to read, which is not "no video" nor "no subtitles": the
    skill could not look. ``refused``: (folder, what the system said) each; ``macos`` forces the hint (tests)."""
    said = dict(refused)   # each folder once, in the order they came
    shown = "; ".join(f"{os.path.normpath(f)} (the system says: {why})" if why else os.path.normpath(f)
                      for f, why in said.items())
    hint = _DENIED_HINT[sys.platform == "darwin" if macos is None else macos]
    return Fail("permission_denied", f"cannot read the folder{'s' if len(said) > 1 else ''} {shown}. {hint}",
                folders=[as_posix(f) for f in said])


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Fail("invalid_usage", f"{message} (see python prepare.py --help)")


def build_parser() -> argparse.ArgumentParser:
    p = _Parser(prog="prepare.py", description=__doc__.splitlines()[0],
                formatter_class=argparse.RawDescriptionHelpFormatter, epilog="\n".join(__doc__.splitlines()[1:]))
    p.add_argument("inputs", nargs="*", metavar="INPUT", help="video, folder or wildcard (* and ?) — manual use")
    p.add_argument("--skill", action="store_true",
                   help="the restricted mode, the one SKILL.md pre-approves; it must be the first argument. Accepted "
                        "with it: --request (a file of <home>/requests that check_environment.py --skill --paths "
                        "named), --estimate, --speaker-shots, --resume <run_id> with --roles, --max-batches, "
                        "--parallel, --analyst-effort, --curator-effort, --curator-model, --analyst-model and "
                        "--curation, --jobs, --quiet, --ascii")
    m = p.add_argument_group("mode")
    m.add_argument("--request", dest="request", metavar="MD",
                   help="request.md with # videos, # objective and # options (the skill's input)")
    m.add_argument("--estimate", dest="estimate", action="store_true",
                   help="ffprobe and cache only: estimates the time; does not consume the request or create a run")
    m.add_argument("--speaker-shots", dest="speaker_shots", nargs="?", const="all", metavar="VIDS",
                   help="screenshots spread over each video (or only the vids given: v1,v3), for the agent that "
                        "counts who speaks when the person does not know (SKILL.md, step 4); like --estimate, it "
                        "does not consume the request or create a run")
    m.add_argument("--resume", dest="resume", metavar="RUN", help="run_id, run folder or latest")
    m.add_argument("--gc", nargs="?", const=30.0, type=float, metavar="DAYS",
                   help="deletes from the cache the videos unused for more than DAYS (default 30)")
    g = p.add_argument_group("general")
    g.add_argument("--home", metavar="FOLDER", help="central folder (default: VIDEO_ANALYSIS_HOME or %%USERPROFILE%%\\video-analysis)")
    g.add_argument("--jobs", type=int, default=2, help="videos processed in parallel, in separate processes (default 2)")
    g.add_argument("--force", nargs="?", const="all", choices=["all", "cues", "frames", "batches"],
                   help="redoes the stage and the following ones (no value: all)")
    g.add_argument("--ignore-agent-limit", dest="ignore_agent_limit", action="store_true",
                   help="prepares even above 800 estimated agents (diagnostics: the Workflow refuses; split the run)")
    g.add_argument("--vtt", metavar="FILE", help="explicit subtitles (only with exactly 1 video)")
    g.add_argument("--skip-missing", action="store_true", help="skips the videos without a .vtt of the same name")
    g.add_argument("--recursive", action="store_true", help="also looks for videos in subfolders")
    g.add_argument("--run", nargs="?", const="", metavar="NAME", help="creates runs/<stamp>-<NAME> (manual use)")
    o = g.add_mutually_exclusive_group()
    o.add_argument("--objective-file", dest="objective_file", metavar="MD")
    o.add_argument("--objective", dest="objective", metavar="TEXT")
    g.add_argument("--json-out", metavar="FILE", help="also writes the JSON to this file")
    g.add_argument("--ascii", action="store_true", help="ASCII-only JSON (\\uXXXX)")
    g.add_argument("--quiet", action="store_true", help="no progress on stderr (the run_dir line stays)")
    g.add_argument("--debug", action="store_true", help="full traceback on stderr")
    a = p.add_argument_group("request options (the command line's value prevails)")
    a.add_argument("--roles", dest="roles", metavar="agents|inline")
    a.add_argument("--max-batches", dest="max_batches", metavar="N")
    a.add_argument("--parallel", dest="parallel", metavar="N")
    a.add_argument("--analyst-effort", dest="analyst_effort", metavar="LEVEL")
    a.add_argument("--curator-effort", dest="curator_effort", metavar="LEVEL",
                   help="effort of every curator call: plan, per-batch curation, reports, synthesis (default: high)")
    a.add_argument("--curator-model", dest="curator_model", metavar="opus|sonnet|haiku|fable",
                   help="model of the curator (default: opus; with --resume, the run's)")
    a.add_argument("--analyst-model", dest="analyst_model", metavar="opus|sonnet|haiku|fable",
                   help="model of the batch analyst (default: sonnet; with --resume, the run's)")
    a.add_argument("--curation", dest="curation", metavar="plan|batches",
                   help="batches = curator before each batch (default: plan; with --resume, the run's)")
    a.add_argument("--language", dest="language", metavar="xx",
                   help="the language of the reports (default: en)")
    a.add_argument("--range", dest="range", metavar="hh:mm:ss-hh:mm:ss")
    a.add_argument("--speakers", "--speaker-names", dest="speakers", metavar='"SPEAKER_01=Name;…"')
    a.add_argument("--sensitivity", dest="sensitivity", metavar="low|normal|high")
    a.add_argument("--ignore-region", dest="ignore_region", action="append", metavar="x,y,w,h")
    a.add_argument("--ignore-timeline", dest="ignore_timeline", action="append",
                   metavar="FILE.json", help="regions ignored only during spans of the video (scripts/webcam_mask.py "
                                             "--timeline writes it); one file per video, each naming its video")
    a.add_argument("--webcam-timeline", dest="webcam_timeline", metavar="auto|on|off",
                   help="the webcam timeline made with DeepFace, when its environment exists (setup.md, step 8): "
                        "auto (default) probes the video and runs the full scan only if a face shows up; "
                        "on always runs the full scan (without the environment: exit 3); off never runs it")
    a.add_argument("--num-speakers", dest="num_speakers", metavar="N|N-M|N+|auto",
                   help="how many people speak, for the videos transcribed here: 3, 2-4, 4+ or auto; per video, "
                        "v1=3; v2=auto (the vid of the estimate, the slug or the file name). 1 = no diarization")
    a.add_argument("--whisper-model", dest="whisper_model", metavar="MODEL",
                   help="the Whisper model of the transcription (default: large-v3 on an NVIDIA GPU, "
                        "large-v3-turbo otherwise)")
    a.add_argument("--audio-language", dest="audio_language", metavar="xx|auto",
                   help="the language spoken in the videos transcribed here (default: auto, detected over speech)")
    d = p.add_argument_group("extraction and batches (manual use; design §2)")
    d.add_argument("--start", metavar="T", help="start of the extracted range ([HH:]MM:SS[.mmm] or seconds)")
    d.add_argument("--end", metavar="T", help="end of the extracted range")
    d.add_argument("--vtt-offset", type=float, metavar="SEC")
    d.add_argument("--sample-fps", type=float)
    d.add_argument("--settle", type=float)
    d.add_argument("--max-settle-wait", type=float)
    d.add_argument("--motion-interval", type=float)
    d.add_argument("--motion-max-interval", type=float)
    d.add_argument("--cursor-size", type=float)
    d.add_argument("--hot-mode", choices=["windowed", "off"])
    d.add_argument("--no-block-compare", action="store_true",
                   help="a text that is masked because it is selected again and again is not compared either")
    d.add_argument("--no-union", action="store_true",
                   help="only the frames of the run that compares the masked text: none of those that the same "
                        "engine keeps without that comparison is added")
    d.add_argument("--no-revisit", action="store_true")
    d.add_argument("--max-edge", type=int)
    d.add_argument("--jpeg-q", type=int)
    d.add_argument("--sequential", action="store_true", help="separate passes A and B (same output; diagnostics)")
    d.add_argument("--batch-frames", type=int)
    d.add_argument("--batch-text", type=int)
    d.add_argument("--batch-span", type=float)
    d.add_argument("--no-soft-cuts", action="store_true")
    return p


# --- context, logging, output ----------------------------------------------------------------------

class Ctx:
    def __init__(self):
        self.t0 = time.perf_counter()
        self.home: Path | None = None
        self.mode = "prepare"
        self.run_id: str | None = None
        self.run_dir: Path | None = None
        self.log_path: Path | None = None
        self.json_log: Path | None = None
        self.json_out: str | None = None
        self.ascii = False
        self.quiet = False
        self.debug = False
        self.stderr_on = False
        self.skill = False                     # --skill: the restricted mode
        self.request: Path | None = None
        self.request_data = b""                # the request as it was read, once, and its SHA-256
        self.request_sha = ""
        self.request_owned = False             # directly inside <home>/requests: the skill's to rename or delete
        self.consume = False
        self.partial_run = False
        self.run_frozen = False                # a --resume before its checks passed: nothing goes into the run folder
        self.status: "Status | None" = None
        self.warnings: list[str] = []

    def log(self, msg: str, echo: bool = True) -> None:
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        if self.log_path is not None:
            with contextlib.suppress(OSError):
                with open(self.log_path, "a", encoding="utf-8", newline="\n") as fh:
                    fh.write(line + "\n")
        if echo and self.stderr_on and not self.quiet:
            print(line, file=sys.stderr, flush=True)

    def elapsed(self) -> float:
        return time.perf_counter() - self.t0


def envelope(ctx: Ctx, ok: bool, error: dict | None = None, **fields) -> dict:
    env: dict = {"ok": ok}
    if error is not None:
        env["error"] = error
    env.update(mode=ctx.mode, version=va.VERSION, home=as_posix(ctx.home) if ctx.home else None,
               run_id=ctx.run_id, run_dir=as_posix(ctx.run_dir) if ctx.run_dir else None, json_path=None)
    defaults = {"videos": [], "estimate": None, "env": None, "script_path": SCRIPT_PATH, "workflow_args": None,
                "errors": [], "warnings": list(ctx.warnings)}
    for key, default in defaults.items():
        env[key] = fields.pop(key, default)
    env.update(fields)
    return env


def emit(ctx: Ctx, env: dict, code: int) -> int:
    env = cache.plain(env)
    targets = []
    if ctx.run_dir is not None and ctx.run_dir.is_dir() and not ctx.run_frozen:
        targets.append(ctx.run_dir / "prepare.json")
    if ctx.json_log is not None:
        targets.append(ctx.json_log)
    if ctx.json_out:
        targets.append(Path(ctx.json_out))
    env["json_path"] = as_posix(targets[0]) if targets else None
    for t in targets:
        try:
            write_json(t, env)
        except (OSError, ValueError) as exc:
            ctx.log(f"could not write {as_posix(t)}: {exc}", echo=False)
    line = json.dumps(env, ensure_ascii=ctx.ascii, separators=(",", ":"), allow_nan=False)
    sys.stdout.write(line + "\n")
    sys.stdout.flush()
    return code


def ensure_home(ctx: Ctx) -> None:
    """The central folder can be used. Its path comes first (environment.workspace_refusal, the rule
    check_environment.py shares): every path of workflow_args is built from it, and the skill deletes and
    replaces whole folders under it. One the contract cannot write, or one that is not the skill's to use
    (the user's folder, ~/.ssh, the skill's own folder...), stops the call here, in the first second and with
    nothing created, and not in check_args after the extraction."""
    st = environment.workspace_status(ctx.home, create=True)
    if not st["ok"]:
        raise Fail("workspace_not_writable", st["detail"])


def open_log(ctx: Ctx, stem: str) -> None:
    logs = ctx.home / WORKSPACE_DIRS["logs"]
    ctx.log_path = logs / f"{stem}.log"
    ctx.json_log = logs / f"{stem}.json"


def rename_log(ctx: Ctx, stem: str) -> None:
    old_log = ctx.log_path
    open_log(ctx, stem)
    if old_log is not None and old_log != ctx.log_path and old_log.exists():
        with contextlib.suppress(OSError):
            os.replace(old_log, ctx.log_path)


# --- status.json ------------------------------------------------------------------------------------

class Status:
    """<run_dir>/status.json, refreshed every STATUS_INTERVAL_S from the workers' progress files. Not while
    ``ctx.run_frozen``: then the document stays in ``doc``, for the caller to write once its checks passed."""

    def __init__(self, ctx: Ctx, videos: list[dict]):
        self.path = None if ctx.run_frozen else ctx.run_dir / "status.json"
        self.progress_dir = ctx.home / WORKSPACE_DIRS["tmp"] / f"progress-{ctx.run_id}"
        self.progress_dir.mkdir(parents=True, exist_ok=True)
        self.t0 = time.monotonic()
        self.doc = {"run_id": ctx.run_id, "mode": ctx.mode, "state": "preparing", "started": cache.iso_now(),
                    "updated": None, "elapsed_s": 0,
                    "videos": [{"vid": v["vid"], "slug": v["slug"], "title": v["title"], "stage": None,
                                "state": "queued", "info": None} for v in videos]}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def progress_path(self, vid: str) -> str:
        return str(self.progress_dir / f"{vid}.json")

    def write(self) -> None:
        with self._lock:
            for v in self.doc["videos"]:
                with contextlib.suppress(OSError, ValueError):
                    p = read_json(self.progress_path(v["vid"]))
                    v.update(stage=p.get("stage"), state=p.get("state"), info=p.get("info"))
            self.doc["updated"] = cache.iso_now()
            self.doc["elapsed_s"] = round(time.monotonic() - self.t0, 1)
            if self.path is not None:
                with contextlib.suppress(OSError, ValueError):
                    write_json(self.path, self.doc)

    def _loop(self) -> None:
        while not self._stop.wait(STATUS_INTERVAL_S):
            self.write()

    def start(self) -> None:
        self.write()
        self._thread = threading.Thread(target=self._loop, name="va-status", daemon=True)
        self._thread.start()

    def finish(self, state: str) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
        self.write()
        with self._lock:
            self.doc["state"] = state
            if self.path is not None:
                with contextlib.suppress(OSError, ValueError):
                    write_json(self.path, self.doc)
        cache.rmtree_robust(self.progress_dir)


# --- inputs and options -------------------------------------------------------------------------------

def load_request(ctx: Ctx) -> dict:
    """Reads the request, once: its bytes and their SHA-256 stay in ``ctx`` for settle_request. Also says
    whether the file is the skill's to rename or delete: only one that is, by its real path, directly inside
    <home>/requests (any other is read and left alone). The restricted mode takes no other, and only under a
    name that check_environment.py --paths generated, and not through a link."""
    real = os.path.realpath(ctx.request)
    ctx.request_owned = runs.in_requests(ctx.home, real)
    if ctx.skill and not (ctx.request_owned and runs.is_generated_request(os.path.basename(real))
                          and not os.path.islink(ctx.request)
                          and (os.path.isfile(real) or not os.path.lexists(real))):
        raise Fail("invalid_usage", "--skill: --request takes only the request file that check_environment.py --skill "
                   "--paths named for this call (its \"request\": a regular file directly inside "
                   f"{as_posix(ctx.home / WORKSPACE_DIRS['requests'])}, named request-<date>T<time>Z-<6 hex>.md, "
                   f"not a link); got {as_posix(ctx.request)}. Another request file runs without --skill, where "
                   "Claude Code asks for permission first")
    if ctx.request_owned:
        ctx.request = Path(real)
    req, ctx.request_data, ctx.request_sha = runs.load_request(ctx.request)
    return req


def settle_request(ctx: Ctx, ok: bool) -> None:
    """The request of a call that consumed it, when the call ends (runs.settle_request), once: the run's
    copy from the bytes that were read, and the file deleted or renamed only if it is the skill's and did not
    change meanwhile. What could not be done is a warning of the JSON."""
    if not ctx.consume or ctx.request is None:
        return
    ctx.consume = False
    try:
        note = runs.settle_request(ctx.request, ctx.request_data, ctx.request_sha, ctx.run_dir, ok,
                                   copy_to_run=ctx.partial_run, owned=ctx.request_owned)
    except OSError as exc:
        note = f"the copy of the request could not be written to the run folder: {exc}"
    if note:
        ctx.warnings.append(note)
        ctx.log(note, echo=False)


def gather(ctx: Ctx, args) -> tuple[list[str], str | None, dict]:
    if args.request:
        ctx.request = Path(os.path.abspath(args.request))
        if args.inputs:
            raise Fail("invalid_usage", "use --request or direct inputs (INPUT…), not both")
        if args.objective or args.objective_file:
            raise Fail("invalid_usage", "with --request, the objective comes from the '# objective' section")
        req = load_request(ctx)
        entries, objective, raw = req["videos"], req["objective"], dict(req["options"])
    else:
        if not args.inputs:
            raise Fail("invalid_usage", "provide --request <md>, videos (INPUT…), --resume <run> or --gc")
        entries, raw = list(args.inputs), {}
        objective = None
        if args.objective_file:
            hits = [p for p in resolve_unicode_paths(args.objective_file) if p.is_file()]
            if len(hits) != 1:
                raise Fail("missing_objective", f"objective file not found: {args.objective_file}")
            data = hits[0].read_bytes()
            try:
                objective = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                objective = data.decode("cp1252", errors="replace")
        elif args.objective is not None:
            objective = args.objective
        if objective is not None and not objective.strip():
            raise Fail("missing_objective", "the objective is empty")
    for key in runs.OPTION_KEYS:
        value = getattr(args, key, None)
        if value is not None:
            raw[key] = list(value) if isinstance(value, list) else value
    return entries, objective, raw


def _num(args, name: str, lo: float, hi: float, label: str) -> float | None:
    value = getattr(args, name)
    if value is None:
        return None
    if not (lo <= value <= hi):
        raise Fail("invalid_option", f"{label}: {value} outside {lo}–{hi}")
    return value


def stage_overrides(args, opts: dict) -> dict:
    """User overrides per stage: request options plus the manual flags of design §2."""
    fr: dict = {}
    cu: dict = {}
    ba: dict = {}
    if opts.get("sensitivity"):
        fr["sensitivity"] = opts["sensitivity"]
    if opts.get("ignore_region"):
        fr["ignore_regions"] = opts["ignore_region"]
    for name, key, lo, hi in (("sample_fps", "sample_fps", 0.1, 30.0), ("settle", "settle_s", 0.0, 30.0),
                              ("max_settle_wait", "max_settle_wait_s", 0.0, 120.0),
                              ("motion_interval", "motion_interval_s", 0.5, 600.0),
                              ("motion_max_interval", "motion_max_interval_s", 0.5, 3600.0)):
        v = _num(args, name, lo, hi, "--" + name.replace("_", "-"))
        if v is not None:
            fr[key] = v
    cs = _num(args, "cursor_size", 0.005, 0.25, "--cursor-size")
    if cs is not None:
        fr["cursor_size"] = cs  # the frames module derives cursor_h_frac/cursor_w_frac (width = 2/3)
    if args.hot_mode:
        fr["hot_mode"] = args.hot_mode
    if args.no_block_compare:
        fr["block_compare"] = False
    if args.no_union:
        fr["union"] = False
    if args.no_revisit:
        fr["revisit"] = False
    me = _num(args, "max_edge", 64, va.OUTPUT_DEFAULTS["max_edge_cap"], "--max-edge")
    if me is not None:
        fr["max_edge"] = int(me)
    jq = _num(args, "jpeg_q", va.OUTPUT_DEFAULTS["jpeg_q_min"], va.OUTPUT_DEFAULTS["jpeg_q_max"], "--jpeg-q")
    if jq is not None:
        fr["jpeg_q"] = int(jq)
    if args.sequential:
        fr["sequential"] = True  # execution only: same output, not part of the frames key
    if args.start is not None or args.end is not None:
        try:
            start = parse_time(args.start) if args.start is not None else 0.0
            end = parse_time(args.end) if args.end is not None else None
        except ValueError as exc:
            raise Fail("invalid_option", f"--start/--end: {exc}") from None
        if start < 0 or (end is not None and end <= start):
            raise Fail("invalid_option", "--end must be after --start")
        fr["range"] = [start, end]
    if opts.get("speakers"):
        cu["speaker_names"] = opts["speakers"]
    if args.vtt_offset is not None:
        cu["offset_s"] = float(args.vtt_offset)
    bf = _num(args, "batch_frames", 1, 99, "--batch-frames")
    if bf is not None:
        ba["max_frames"] = int(bf)  # batching derives soft_min and the tail limits from it
    bt = _num(args, "batch_text", 500, 200000, "--batch-text")
    if bt is not None:
        ba["max_text_chars"] = int(bt)
    bs = _num(args, "batch_span", 10.0, 86400.0, "--batch-span")
    if bs is not None:
        ba["max_span_s"] = float(bs)
    if args.no_soft_cuts:
        ba["soft_cuts"] = False
    return {"frames": fr, "cues": cu, "batches": ba}


def effective_params(overrides: dict, segment: list | None) -> dict:
    try:
        fr = cache.stage_fn("effective_frame_params")(dict(overrides["frames"]))
        cu = cache.stage_fn("effective_cue_params")(dict(overrides["cues"]))
        bo = dict(overrides["batches"])
        if segment:
            bo["range"] = list(segment)
        ba = cache.stage_fn("effective_batch_params")(bo)
        if segment and isinstance(ba, dict) and "range" not in ba:
            ba = {**ba, "range": list(segment)}
    except cache.StageUnavailable as exc:
        raise Fail("incomplete_install", f"{exc}: reinstall the skill (scripts/va incomplete)") from None
    except (ValueError, TypeError, KeyError) as exc:
        raise Fail("invalid_option", f"invalid parameter: {exc}") from None
    return {"frames": cache.plain(fr), "cues": cache.plain(cu), "batches": cache.plain(ba)}


def video_params(params: dict, overrides: dict, segment: list | None, spans: list) -> dict:
    """The params of one video: the run's, plus its ignore_timeline spans (only then: the frames
    key of a video without a timeline stays the run's)."""
    if not spans:
        return params
    return effective_params({**overrides, "frames": {**overrides["frames"], "ignore_timeline": spans}}, segment)


# --- webcam timeline (scripts/va/webcam.py) ------------------------------------------------------------

def webcam_plan(mode: str, given: list | None, vdir: Path, vkey: str) -> dict:
    """The webcam timeline of one video before the run: ``given`` (the request has an ignore_timeline
    file for it, which prevails, even without spans: None means no file), ``off``, ``cached`` (spans from
    the cache) or ``pending`` (to make: ``scan`` probe with auto, full with on)."""
    if given is not None:
        return {"state": "given", "scan": None, "spans": list(given)}
    if mode == "off":
        return {"state": "off", "scan": None, "spans": []}
    key = webcam.webcam_key(vkey, webcam.score_setting())
    hit = webcam.cached(vdir, key, need_full=mode == "on")
    if hit:
        return {**hit, "state": "cached", "key": key}
    return {"state": "pending", "scan": "full" if mode == "on" else "probe", "spans": [], "key": key}


def webcam_environment(ctx: Ctx, mode: str, known: list[dict]) -> str | None:
    """The Python of the DeepFace environment when some timeline is ``pending``; else None. Without a
    working environment, ``on`` fails (exit 3) and ``auto`` goes on without the timeline
    (``unavailable``), with a warning only when the environment exists but does not run."""
    pending = [k for k in known if k["webcam"]["state"] == "pending"]
    if not pending:
        return None
    st = environment.deepface_status()
    if st["ok"]:
        return st["python"]
    if mode == "on":
        raise Fail("missing_dependency", f"webcam_timeline: on, but {st['detail']}: run /video-analysis setup "
                   "(step 8 creates the DeepFace environment)")
    if st["state"] != "absent":
        ctx.warnings.append(f"webcam timeline skipped: {st['detail']} (run /video-analysis setup)")
    for k in pending:
        k["webcam"] = {**k["webcam"], "state": "unavailable", "scan": None, "detail": st["detail"]}
    return None


def webcam_view(w: dict) -> dict:
    """``videos[].webcam_timeline`` of the stdout (reference/contracts.md, section 3); ``spans`` counts the
    spans of the timeline the frames use (given, cached, made), null otherwise."""
    used = w["state"] in ("given", "cached", "made")
    return {"state": w["state"], "scan": w.get("scan"), "spans": len(w["spans"]) if used else None,
            "path": w.get("path"), "seconds": w.get("seconds") if w["state"] == "made" else None,
            "estimate_s": w.get("estimate_s"), "detail": w.get("detail")}


def make_webcam_timeline(ctx: Ctx, it: dict, python: str, overrides: dict, params: dict, segment: list | None,
                         force: set[str]) -> None:
    """Make the ``pending`` webcam timeline of one video, under the video's lock, and recompute its keys
    and cache state with the spans. A failure becomes a warning: the frames are extracted without it."""
    w, vdir = it["webcam"], it["vdir"]
    scan = w["scan"]
    est = webcam.estimate_seconds(it["info"], scan)
    what = "a probe, then the full scan if a face shows up" if scan == "probe" else "the full scan"
    ctx.log(f"{it['slug']}: webcam timeline with DeepFace ({what}; up to ~{max(1, round(est / 60))} min)")
    if ctx.status is not None:
        with contextlib.suppress(OSError, ValueError):
            write_json(ctx.status.progress_path(it["vid"]), {"vid": it["vid"], "stage": "webcam", "state": "processing",
                                                             "updated": cache.iso_now(), "info": {"scan": scan}})
    try:
        vdir.mkdir(parents=True, exist_ok=True)
        with cache.VideoLock(vdir / ".lock", wait_s=WEBCAM_DEFAULTS["lock_wait_s"],
                             on_wait=lambda m: ctx.log(f"{it['slug']}: {m}")) as lock:
            hit = webcam.cached(vdir, w["key"], need_full=scan == "full")   # made by another prepare.py meanwhile
            if hit:
                w.update(hit, state="cached")
            else:   # lock.check: a lock taken meanwhile (cache.LockLost) publishes no timeline
                w.update(webcam.make_timeline(python=python, script=WEBCAM_SCRIPT, video_path=it["video"],
                                              video_dir=vdir, key=w["key"], scan=scan, duration_s=it["duration"],
                                              check=lock.check),
                         state="made")
    except KeyboardInterrupt:
        raise
    except Exception as exc:  # optional: the video goes on without it
        detail = str(exc) if isinstance(exc, webcam.WebcamError) else f"{type(exc).__name__}: {exc}"
        w.update(state="failed", spans=[], detail=detail)
        it["warn"].append(f"webcam timeline failed ({detail}); frames extracted without it")
        ctx.log(f"{it['slug']}: webcam timeline failed: {detail}")
    else:
        took = f", {w['seconds']:.0f} s" if w["state"] == "made" else ", from the cache"
        ctx.log(f"{it['slug']}: webcam timeline: {len(w['spans'])} span(s) ({w['scan']}{took})")
    vparams = video_params(params, overrides, segment, w["spans"])
    keys = cache.stage_keys(it["video_key"], it["vtt"], vparams, it["meta"])
    it.update(params=vparams, keys=keys, hits=cache.stage_hits(vdir, keys, force))


def discover_pairs(ctx: Ctx, args, entries: list[str]) -> list[dict]:
    """The videos of the run, in the order of the inputs (the ``vid`` is the position):
    ``{"video", "vtt", "missing"}``. ``vtt`` is None for a video without subtitles of the same name, which
    prepare.py transcribes when it can (``transcription_gate``); ``missing`` then holds its candidates and the
    rename suggestion, for missing_vtt. --skip-missing skips those videos instead (no transcription)."""
    videos, problems = discover.expand_inputs(entries, recursive=args.recursive)
    refused = [p["input"] for p in problems if p["reason"] == "backslash"]
    if refused:   # macOS and Linux only: as_posix would write another path in every JSON
        raise Fail("video_not_found", _BACKSLASH.format(what="video", paths="; ".join(refused)) + "; the .vtt "
                   "subtitles need the same new name as the video", inputs=refused)
    denied = [(p["path"], p["error"]) for p in problems if p["reason"] == "permission_denied"]
    if denied:   # the folder is there and the system did not let it be read: neither "not found" nor "no video"
        raise permission_denied(denied)
    if problems:
        detail = "; ".join(f"{p['input']} ({_REASONS.get(p['reason'], p['reason'])})" for p in problems)
        raise Fail("video_not_found", f"not found: {detail}. Check the path (in quotes, if it has spaces); "
                   "accents, ’, double spaces and brackets are already handled", inputs=[p["input"] for p in problems])
    if not videos:
        raise Fail("video_not_found", "no video in the inputs")
    explicit = None
    if args.vtt:
        if len(videos) != 1:
            raise Fail("invalid_usage", f"--vtt only works with exactly 1 video (the inputs give {len(videos)})")
        hits = [p for p in resolve_unicode_paths(args.vtt) if p.is_file()]
        if len(hits) != 1:
            raise Fail("missing_vtt", f"--vtt points to a file that does not exist: {args.vtt}")
        explicit = hits[0]
        if discover.has_backslash(explicit):
            raise Fail("missing_vtt", _BACKSLASH.format(what="subtitle file", paths=str(explicit)))
    try:
        pairs, skipped, missing = discover.match_vtts(videos, explicit, skip_missing=args.skip_missing)
    except PermissionError as exc:
        # the folder of a video cannot be listed, and its subtitles were not found by name: that is not "no subtitles"
        raise permission_denied([(exc.filename, exc.strerror or str(exc))]) from None
    if skipped:
        ctx.warnings.append("no subtitles with the same name, skipped by --skip-missing: " + "; ".join(p.name for p in skipped))
    found = {str(v): vtt for v, vtt in pairs}
    absent = {str(m["video"]): m for m in missing}
    out = [{"video": v, "vtt": found.get(str(v)), "missing": absent.get(str(v))} for v in videos
           if str(v) in found or str(v) in absent]
    if not out:
        raise Fail("missing_vtt", "no video with a .vtt subtitle file of the same name (all skipped by --skip-missing): "
                   + "; ".join(p.name for p in skipped))
    for x in out:
        if len(str(x["video"])) > LONG_PATH:
            ctx.warnings.append(f"path longer than {LONG_PATH} characters (close to the Windows limit): {x['video'].name}")
    return out


def _missing_payload(missing: list[dict], st: dict | None) -> list[dict]:
    tx = {"state": st["state"], "detail": st["detail"]} if st else None
    return [{"video": as_posix(m["video"]), "candidates": [as_posix(c["path"]) for c in m["candidates"]],
             "suggestion": m["suggestion"], "transcription": tx} for m in missing]


def transcription_gate(ctx: Ctx, inputs: list[dict]) -> dict | None:
    """Videos without subtitles are transcribed when the transcription environment works (its status, which
    plans them, is returned). Without it (absent, or a machine without a PyTorch build): missing_vtt, as before,
    pointing to the setup as well; broken: exit 3. No video without subtitles: None, and nothing is checked."""
    missing = [x["missing"] for x in inputs if x["vtt"] is None]
    if not missing:
        return None
    st = environment.transcription_status()
    if st["ok"]:
        return st
    if st["state"] in ("absent", "unsupported"):
        hint = ("Or let the skill transcribe them here: /video-analysis setup (step 6 installs the local transcription)."
                if st["state"] == "absent" else f"Local transcription is not possible on this machine: {st['detail']}.")
        raise Fail("missing_vtt", discover.missing_vtt_detail(missing, allow_vtt_flag=len(inputs) == 1) + "\n" + hint,
                   missing_vtt=_missing_payload(missing, st))
    raise Fail("missing_dependency", f"the transcription environment does not work ({st['detail']}): run "
               "/video-analysis setup (step 6 repairs it)")


def transcript_note(tp: dict) -> str:
    """The end of the video's line in objective.md, for subtitles transcribed here."""
    if not tp or tp.get("state") in (None, "file"):
        return ""
    mode, found = tp.get("mode"), tp.get("speakers_found")
    if mode == "single":
        who = "1 speaker (SPEAKER_00)"
    elif mode == "pyannote" and tp.get("diarized"):
        who = f"{found} anonymous speakers (SPEAKER_00…)" if found else "anonymous speakers (SPEAKER_00…)"
    else:
        who = "speakers not separated"
    return f" (automatic transcription: WhisperX {tp.get('model')} · {tp.get('language') or '?'} · {who})"


def make_transcript(ctx: Ctx, it: dict, st: dict, errors: list[dict]) -> bool:
    """Transcribe one video (or render the transcript already in the cache) and point the video at its
    subtitles: next to the video when written there, else the cache's, with a copy in the run folder. A failure
    is that video's (``errors``); returns False."""
    tp = it["transcript"]
    if tp["state"] == "pending":
        est = transcript.estimate_seconds(it["duration"], tp["device"], tp["model"], tp["phase"], tp["mode"])
        what = ("only the speakers" if tp["phase"] == "diar"
                else f"{tp['model']} on {environment.device_label(tp['device'])}")
        ctx.log(f"{it['slug']}: local transcription with WhisperX ({what}; up to ~{max(1, round(est / 60))} min)")
    if ctx.status is not None:
        with contextlib.suppress(OSError, ValueError):
            write_json(ctx.status.progress_path(it["vid"]), {"vid": it["vid"], "stage": "transcript", "state": "processing",
                                                             "updated": cache.iso_now(), "info": None})
    try:
        res = transcript.make(p=tp, python=st["python"], script=TRANSCRIBE_SCRIPT, video=it["video"], video_dir=it["vdir"],
                              duration_s=it["duration"], has_audio=bool(cache.info_get(it["info"], "has_audio", default=True)),
                              nltk_data=st.get("nltk_data"), vid=it["vid"],
                              progress_path=ctx.status.progress_path(it["vid"]) if ctx.status else None,
                              log=lambda m: ctx.log(f"{it['slug']}: {m}"))
    except KeyboardInterrupt:
        raise
    except Exception as exc:
        if isinstance(exc, transcript.TranscriptError):
            detail = str(exc)
        elif isinstance(exc, cache.LockTimeout):
            detail = f"{exc}: another prepare.py is transcribing this video; wait for it to finish"
        else:
            detail = f"{type(exc).__name__}: {exc}"
        errors.append({"vid": it["vid"], "slug": it["slug"], "video": as_posix(it["video"]), "code": "video_failed",
                       "detail": f"transcription: {detail}"})
        ctx.log(f"{it['slug']}: transcription failed: {detail}")
        return False
    if ctx.run_dir is not None:
        dst = ctx.run_dir / it["vid"] / RUN_VTT
        with contextlib.suppress(OSError):
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(Path(res["vtt"]).read_bytes())
            res["run_copy"] = as_posix(dst)
    it["transcript"] = res
    it["vtt"] = Path(res["vtt"])
    it["meta"]["vtt_path"] = as_posix(res["vtt"])
    it["warn"].extend(res.get("warnings") or [])
    spk = res.get("speakers_found")
    took = f"{res['seconds']:.0f} s" if res["state"] == "made" else "from the cache"
    ctx.log(f"{it['slug']}: subtitles ready ({res.get('n_cues')} cues, {res.get('language') or '?'}"
            + (f", {spk} speaker(s)" if spk else "") + f"; {took}) -> {as_posix(res['vtt'])}")
    return True


def snapshot_subtitles(ctx: Ctx, it: dict) -> None:
    """A run that uses, unchanged, subtitles the skill made keeps a copy of them too (``subtitles.vtt``): a later
    run with other settings may replace them, and a resume after --gc rebuilds the cues from the copy. The copy
    is kept only when its bytes are the ones behind the run's cues key."""
    if ctx.run_dir is None or it["keys"] is None:
        return
    dst = ctx.run_dir / it["vid"] / RUN_VTT
    with contextlib.suppress(OSError):
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(Path(it["vtt"]).read_bytes())
        if cache.cues_key(dst, it["params"]["cues"]) == it["keys"]["cues"]:
            it["transcript"]["run_copy"] = as_posix(dst)
        else:   # replaced since its keys were computed (another prepare.py): no copy rather than a wrong one
            dst.unlink()


def runtime_check(ctx: Ctx, need: tuple[str, ...]) -> str | None:
    """Fail with exit 3 when something in ``need`` is missing; returns the ffmpeg version text when
    ffmpeg is in ``need`` (recorded in the frames stage.json)."""
    if not need:
        return None
    problems = environment.runtime_problems(need)
    if problems:
        code = "missing_ffmpeg" if any(p["code"] == "missing_ffmpeg" for p in problems) else "missing_dependency"
        raise Fail(code, "; ".join(p["detail"] for p in problems) + ": run /video-analysis setup")
    if "ffmpeg" in need:
        with contextlib.suppress(Exception):
            return environment.tool_status("ffmpeg").get("version")
    return None


def estimate_seconds(info, hits: dict, frame_params: dict | None = None) -> float:
    """Rough wall time of the missing stages. Frames: the frames stage's own estimate when it
    can give one, else decode-bound rates (~0.06x realtime for Teams 1080p16, ~0.15x for 1080p60;
    design §0 and §9)."""
    dur = float(cache.info_get(info, "duration_s", "duration", default=0.0) or 0.0)
    s = 0.5
    if not hits.get("cues"):
        s += 0.5
    if not hits.get("frames"):
        frames_s = None
        with contextlib.suppress(Exception):
            frames_s = float(cache.stage_fn("estimate_frames_seconds")(info, frame_params))
        if frames_s is None or not frames_s >= 0:
            w = cache.info_get(info, "width", default=1920) or 1920
            h = cache.info_get(info, "height", default=1080) or 1080
            fps = cache.info_get(info, "fps_avg", "fps", default=30.0) or 30.0
            mpx = float(w) * float(h) * float(fps) / 1e6
            frames_s = min(0.30, max(0.04, 0.03 + 0.001 * mpx)) * dur + 2.0
        s += frames_s
    if not hits.get("batches"):
        s += 1.0 + 0.004 * dur
    return s


def _duration(info) -> float:
    d = cache.info_get(info, "duration_s", "duration")
    try:
        d = float(d)
    except (TypeError, ValueError):
        d = 0.0
    if not d > 0:
        raise ValueError("ffprobe did not report the duration (file without a video track?)")
    return d


def env_status(ctx: Ctx) -> tuple[dict, dict]:
    """(``env`` of the envelope, agents_status). The Claude home is the one check_environment.py checks
    by default (env VA_CLAUDE_HOME, else CLAUDE_CONFIG_DIR, else ~/.claude). ``workflow_current``: the saved
    workflow (<claude home>/workflows/video-analysis.js) is byte-identical to the skill's script, so
    the Workflow can run it by name; otherwise the skill passes the script inline."""
    chome = environment.claude_home()
    agents = environment.agents_status(SKILL_DIR, chome)
    env = {"permissions_ok": bool(environment.permissions_status(ctx.home, chome)["ok"]),
           "agents_current": bool(agents["current"]),
           "workflow_current": bool(environment.workflow_status(SKILL_DIR, chome)["current"])}
    return env, agents


def roles_and_env(ctx: Ctx, requested: str) -> tuple[str, dict]:
    roles = runs.copy_roles(SKILL_DIR, ctx.home / WORKSPACE_DIRS["roles"])
    if not roles:
        ctx.warnings.append("the skill has no roles in agents/: inline mode will not find the role")
    env, agents = env_status(ctx)
    mode = requested
    if requested == "agents" and not agents["current"]:
        mode = "inline"
        ctx.warnings.append("roles: agents requested, but the copies in ~/.claude/agents are not identical to the skill's "
                            f"({agents['detail']}); using inline. Run /video-analysis setup and reopen Claude Code")
    return mode, env


def guard(ctx: Ctx, agents: int, ignore_limit: bool, **extra) -> None:
    limit = WORKFLOW_DEFAULTS["max_agents"]
    if agents > limit and not ignore_limit:
        raise Fail("run_too_large", f"~{agents} estimated agents (limit {limit}; the Workflow refuses above that): "
                   "split into smaller runs, use --range or --max-batches", **extra)
    if agents > limit:
        ctx.warnings.append(f"~{agents} agents (--ignore-agent-limit): the Workflow refuses more than {limit} agents; split the run "
                            "(--range/--max-batches or fewer videos) before launching")


def video_entry(vid: str, slug: str, title: str, res: dict, extra_warnings: list[str]) -> dict:
    summary = {k: v for k, v in (res.get("summary") or {}).items() if k != "schema"}
    entry = {"vid": vid, "slug": slug, **summary}
    entry.setdefault("title", title)
    entry["warnings"] = list(summary.get("warnings") or []) + list(res.get("warnings") or []) + extra_warnings
    entry["cache_hit"] = res.get("cache_hit") or {}
    entry["timing_s"] = res.get("timing_s") or {}
    return entry


def span(summary: dict, duration: float, segment: list | None) -> float:
    rng = summary.get("range") if isinstance(summary, dict) else None
    if isinstance(rng, list) and len(rng) == 2 and all(isinstance(x, (int, float)) for x in rng) and rng[1] > rng[0]:
        t0, t1 = float(rng[0]), float(rng[1])
    else:
        t0, t1 = 0.0, duration
    if segment:
        t0, t1 = max(t0, segment[0]), min(t1, segment[1])
    return max(0.0, t1 - t0)


def pool_plan(jobs: list[dict], n_jobs: int) -> list[int]:
    """Indexes of the jobs that go to the ProcessPool, in submission order. Fully cached jobs
    (``warm``) stay in-process: they only read files, and a spawned worker costs more than the
    whole job. The others go to the pool when there are 2+ of them and --jobs > 1, longest first
    (``cost`` = estimated seconds), so a long video does not start last while the other worker
    idles (longest-processing-time order). Empty: everything runs in-process (also with the
    in-process test overrides)."""
    cold = [i for i, job in enumerate(jobs) if not job.get("warm")]
    if n_jobs <= 1 or len(cold) <= 1 or cache.STAGE_OVERRIDES:
        return []
    return sorted(cold, key=lambda i: (-float(jobs[i].get("cost") or 0.0), i))


def stop_workers(ex, grace_s: float = WORKERS_STOP_S) -> None:
    """prepare.py was interrupted: its pool workers stop too, the Ctrl+C way, before the JSON is written.
    On macOS and Linux each gets a SIGTERM (``cache.child_init``: the lock released, ffmpeg killed); on
    Windows they got the same Ctrl+C or Ctrl+Break from the console. A worker still running after
    ``grace_s`` is killed, and its lock is taken at once by the next prepare.py (``cache.owner_gone``)."""
    cache.mark_stopping()
    procs = list((getattr(ex, "_processes", None) or {}).values())
    ex.shutdown(wait=False, cancel_futures=True)
    if os.name != "nt":
        for p in procs:
            with contextlib.suppress(Exception):
                p.terminate()
    deadline = time.monotonic() + grace_s
    for p in procs:
        with contextlib.suppress(Exception):
            p.join(max(0.1, deadline - time.monotonic()))
            if p.is_alive():
                p.kill()
                p.join(5)


def run_jobs(ctx: Ctx, jobs: list[dict], n_jobs: int) -> list[dict]:
    """Run ``cache.prepare_video`` for each job, in-process or in a spawn ProcessPool (see
    ``pool_plan``); the results come back in input order."""
    results: list[dict | None] = [None] * len(jobs)
    pooled = pool_plan(jobs, n_jobs)
    for i, job in enumerate(jobs):
        if i not in pooled:
            ctx.log(f"[{i + 1}/{len(jobs)}] {job['slug']}")
            results[i] = cache.prepare_video(job)
    if not pooled:
        return results  # type: ignore[return-value]
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor, as_completed

    workers = min(n_jobs, len(pooled))
    ctx.log(f"{len(pooled)} videos, {workers} in parallel")
    ex = ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn"),
                             initializer=cache.child_init)
    try:
        futures = {ex.submit(cache.pool_job, jobs[i]): i for i in pooled}
        for fut in as_completed(futures):
            i = futures[fut]
            try:
                results[i] = fut.result()
            except Exception as exc:  # BrokenProcessPool, pickling problems
                results[i] = {"vid": jobs[i]["vid"], "ok": False, "cache_hit": {}, "timing_s": {}, "warnings": [],
                              "error": {"code": "video_failed", "detail": f"the video's process died: {type(exc).__name__}: {exc}"}}
    except KeyboardInterrupt:
        stop_workers(ex)
        raise
    ex.shutdown(wait=True)
    return [r if r is not None else {"vid": jobs[i]["vid"], "ok": False, "cache_hit": {}, "timing_s": {}, "warnings": [],
                                     "error": {"code": "video_failed", "detail": "the video's process returned no result"}}
            for i, r in enumerate(results)]


def resume_option_lines(wopts: dict, roles_mode: str) -> list[str]:
    """The lines of objective.md's "# Options" for the eight options a resume may change (RESUME_OPTIONS): the
    request's keys and values (the curator reads ``curation: batches``)."""
    return [f"roles: {roles_mode}",
            f"max_batches: {wopts['max_batches'] if wopts['max_batches'] else 'all'}",
            f"parallel: {wopts['max_parallel_videos']}",
            f"analyst_effort: {wopts['analyst_effort']}",
            f"curator_effort: {wopts['curator_effort']}",
            f"curator_model: {wopts['curator_model']}",
            f"analyst_model: {wopts['analyst_model']}",
            f"curation: {wopts['curation']}"]


def option_lines(opts: dict, wopts: dict, roles_mode: str, language: str) -> list[str]:
    lines = resume_option_lines(wopts, roles_mode) + [f"language: {language}"]
    if opts.get("range"):
        lines.append(f"range: {fmt_hms(opts['range'][0], 0)}-{fmt_hms(opts['range'][1], 0)}")
    if opts.get("speakers"):
        lines.append("speakers: " + "; ".join(f"{k}={v}" for k, v in opts["speakers"].items()))
    if opts.get("sensitivity"):
        lines.append(f"sensitivity: {opts['sensitivity']}")
    if opts.get("ignore_region"):
        lines.append("ignore_region: " + "; ".join(",".join(f"{x:g}" for x in r) for r in opts["ignore_region"]))
    for t in opts.get("ignore_timeline") or []:
        target = f", video {Path(t['video']).name}" if t["video"] else ""
        lines.append(f"ignore_timeline: {t['file']} ({len(t['spans'])} span(s){target})")
    if opts.get("webcam_timeline"):
        lines.append(f"webcam_timeline: {opts['webcam_timeline']}")
    ns = transcript.format_num_speakers(opts.get("num_speakers"))
    if ns:
        lines.append(f"num_speakers: {ns}")
    if opts.get("whisper_model"):
        lines.append(f"whisper_model: {opts['whisper_model']}")
    if opts.get("audio_language"):
        lines.append(f"audio_language: {opts['audio_language']}")
    return lines


def check_args(wargs: dict) -> None:
    problems = contracts.check_workflow_args(wargs)
    if problems:
        raise Fail("internal_error", "invalid workflow_args generated by prepare.py: " + "; ".join(problems[:5]))


# --- modes ----------------------------------------------------------------------------------------------

def run_gc(ctx: Ctx, args) -> int:
    ctx.mode = "gc"
    if args.inputs or args.request or args.resume or args.estimate:
        raise Fail("invalid_usage", "--gc runs alone")
    if args.gc < 0:
        raise Fail("invalid_option", "--gc: DAYS must be 0 or more")
    ensure_home(ctx)
    open_log(ctx, f"gc-{time.strftime('%Y%m%d-%H%M%S')}")
    ctx.stderr_on = True
    res = cache.gc_cache(ctx.home / WORKSPACE_DIRS["cache"], args.gc)
    res["unfinished_runs"] = gc_unfinished_runs(ctx.home, {r["key"] for r in res["removed"]})
    ctx.log(f"gc: {len(res['removed'])} video(s) deleted from the cache, {res['freed_mb']} MB freed; "
            f"{res['kept']} kept")
    if res["foreign"]:
        ctx.warnings.append(f"{len(res['foreign'])} folder(s) of cache/ not named like a video's cache, kept as they "
                            "are: " + ", ".join(res["foreign"][:10]))
    if res["unfinished_runs"]:
        ctx.warnings.append("unfinished runs whose cache was deleted (their --resume rebuilds it): "
                            + ", ".join(r["run_id"] for r in res["unfinished_runs"]))
    errors = [{"key": f["key"], "code": "gc_failed", "detail": "could not delete (file in use?)"} for f in res["failed"]]
    return emit(ctx, envelope(ctx, True, errors=errors, gc=res), 0)


def gc_unfinished_runs(home: Path, keys: set[str]) -> list[dict]:
    """The runs not finished yet (some ``final.md`` missing: a video's, or the combined one) that use a
    video whose cache --gc deleted (``keys``): their ``--resume`` rebuilds it. Only files are looked at. A run
    of an earlier version (run.json ``schema`` other than ``va.run/2``) is left out: a resume refuses it."""
    out = []
    root = home / WORKSPACE_DIRS["runs"]
    for run_dir in sorted(root.iterdir()) if keys and root.is_dir() else []:
        try:
            rj = read_json(run_dir / "run.json")
            if rj.get("schema") != runs.RUN_SCHEMA:
                continue
            videos = rj["videos"]
            used = {v["video_key"] for v in videos} & keys
            folders = [run_dir / Path(v["out_dir"]).name for v in videos]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
        if len(folders) > 1:
            folders.append(run_dir)
        if used and not all((f / runs.FINAL_MD).is_file() for f in folders):
            out.append({"run_id": run_dir.name, "run_dir": as_posix(run_dir), "keys": sorted(used)})
    return out


def run_prepare(ctx: Ctx, args) -> int:
    estimate = bool(args.estimate)
    shots_mode = args.speaker_shots is not None
    if estimate and shots_mode:
        raise Fail("invalid_usage", "use --estimate or --speaker-shots, not both")
    ctx.mode = "estimate" if estimate else "speaker_shots" if shots_mode else "prepare"
    entries, objective, raw = gather(ctx, args)
    try:
        opts = runs.normalize_options(raw)
    except runs.RunError as exc:
        raise Fail(exc.code, exc.detail) from None
    if shots_mode and args.run is not None:
        raise Fail("invalid_usage", "--speaker-shots creates no run: drop --run")
    make_run = not (estimate or shots_mode) and (ctx.request is not None or objective is not None or args.run is not None)
    if args.run is not None and objective is None and not estimate:
        raise Fail("missing_objective", "--run needs --objective-file or --objective")
    ensure_home(ctx)
    # the request counts as consumed only from here on, read and validated (its sections, its options and the
    # central folder): any later failure renames it to <name>.error.md, an earlier one leaves it where it is
    ctx.consume = ctx.request is not None and not (estimate or shots_mode)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    open_log(ctx, f"{ctx.mode}-{stamp}")
    ctx.log(f"prepare.py {va.VERSION} · mode {ctx.mode} · home {as_posix(ctx.home)} · argv {sys.argv[1:]}", echo=False)
    pruned = runs.prune_requests(ctx.home, keep=ctx.request)
    if pruned:
        ctx.log(f"requests: {len(pruned)} generated request file(s) older than {runs.REQUEST_MAX_AGE_DAYS} days "
                f"deleted ({', '.join(pruned)})", echo=False)

    inputs = discover_pairs(ctx, args, entries)
    videos = [x["video"] for x in inputs]
    overrides = stage_overrides(args, opts)
    params = effective_params(overrides, opts.get("range"))
    try:
        spans = runs.timeline_spans(opts.get("ignore_timeline"), videos)
    except runs.RunError as exc:
        raise Fail(exc.code, exc.detail) from None
    force = cache.expand_force(args.force)
    wopts = runs.workflow_options(opts)
    language = opts.get("language") or DEFAULT_LANGUAGE
    segment = opts.get("range")
    wmode = opts.get("webcam_timeline") or WEBCAM_DEFAULTS["mode"]
    slugs = runs.unique_slugs([v.stem for v in videos])
    unknown = transcript.unknown_speaker_keys(opts.get("num_speakers"),
                                              [(f"v{i + 1}", v, s) for i, (v, s) in enumerate(zip(videos, slugs))])
    if unknown:
        raise Fail("invalid_option", f"num_speakers: {', '.join(unknown)} is not a video of this run (use the vid of "
                   "the estimate, v1, v2…, the slug or the file name)")
    tx_status = {"st": transcription_gate(ctx, inputs)}   # checked only when a video has no subtitles

    def tx() -> dict:
        if tx_status["st"] is None:
            tx_status["st"] = environment.transcription_status()
        return tx_status["st"]

    # keys and cache state first: stat calls and small JSON reads, no subprocess and no frame
    # engine import, so a fully cached run needs neither ffprobe nor ffmpeg (design §9: warm
    # cache <= 2 s per video)
    errors: list[dict] = []
    known = []

    def unreadable(k: dict, exc: OSError) -> None:
        errors.append({"vid": k["vid"], "slug": k["slug"], "video": as_posix(k["video"]), "code": "video_failed",
                       "detail": f"read: {type(exc).__name__}: {exc}"})
        ctx.log(f"{k['slug']}: could not read the video or the subtitles: {exc}", echo=False)

    for i, (x, slug) in enumerate(zip(inputs, slugs)):
        video, vtt = x["video"], x["vtt"]
        vid, title = f"v{i + 1}", video_title(video)
        k = {"vid": vid, "slug": slug, "title": title, "video": video, "vtt": vtt, "missing": x["missing"],
             "meta": {"title": title, "video_path": as_posix(video), "vtt_path": as_posix(vtt) if vtt else None}}
        try:
            vkey = cache.video_key(video)
        except OSError as exc:
            unreadable(k, exc)
            continue
        vdir = ctx.home / WORKSPACE_DIRS["cache"] / vkey
        own = transcript.own_sidecar(vtt, vdir) if vtt is not None else None
        given = transcript.speakers_for(opts.get("num_speakers"), vid, video, slug)
        need_st = vtt is None or transcript.needs_status(own, given, opts.get("whisper_model"), opts.get("audio_language"))
        st = tx() if need_st else None
        cands = [c["path"] for c in (x["missing"] or {}).get("candidates") or []]
        # own subtitles of another rendering revision are rendered again from the cache: that needs no status
        tp = transcript.plan(video=video, video_dir=vdir, video_key=vkey, vid=vid, slug=slug, opts=opts,
                             status=st if (vtt is None or (st and st["ok"])) else None, vtt=vtt, candidates=cands,
                             own=own)
        if (vtt is not None and own is None and transcript.read_note(vtt) is not None
                and (given is not None or opts.get("whisper_model") or opts.get("audio_language"))):
            ctx.warnings.append(f"{slug}: {Path(vtt).name} was made by the skill but changed since: kept as it is, "
                                "and the transcription settings of the call are ignored (delete or rename it to "
                                "transcribe again)")
        if vtt is not None and own is not None and need_st and not (st and st["ok"]):
            ctx.warnings.append(f"{slug}: the subtitles the skill made are kept as they are: the transcription "
                                f"environment does not work ({st['detail'] if st else 'not checked'})")
        known.append({**k, "video_key": vkey, "vdir": vdir, "webcam": webcam_plan(wmode, spans[i], vdir, vkey),
                      "transcript": tp, "own": own is not None})
    choice = [k for k in known if k["transcript"]["state"] == "choice"]
    if choice and not (estimate or shots_mode):
        # similar subtitles in the folder (a Teams transcript under the meeting's name) and no speaker count:
        # the person chooses (the skill asks); nothing is transcribed by default
        missing = [k["missing"] for k in choice]
        raise Fail("missing_vtt", discover.missing_vtt_detail(missing, allow_vtt_flag=len(inputs) == 1) + "\n"
                   "Or transcribe it here instead: give num_speakers for it (the skill asks how many people speak).",
                   missing_vtt=_missing_payload(missing, tx()))
    deepface = webcam_environment(ctx, wmode, known)
    for k in list(known):
        vparams = video_params(params, overrides, segment, k["webcam"]["spans"])
        if k["transcript"]["state"] == "file":
            try:
                keys = cache.stage_keys(k["video_key"], k["vtt"], vparams, k["meta"])
            except OSError as exc:
                unreadable(k, exc)
                known.remove(k)
                continue
            hits = cache.stage_hits(k["vdir"], keys, force)
        else:   # subtitles still to transcribe (or to render): the frames know already; cues and batches after
            keys = None
            fkey = cache.frames_key(k["video_key"], vparams["frames"])
            frames_ok = "frames" not in force and cache.stage_valid(cache.stage_dir(k["vdir"], "frames", fkey), "frames", fkey)
            hits = {"cues": False, "frames": frames_ok, "batches": False}
        if k["webcam"]["state"] == "pending":   # the timeline will change the frames key (worst case)
            hits = {**hits, "frames": False, "batches": False}
        info = cache.cached_probe(k["vdir"], k["video"]) if hits["cues"] and hits["frames"] else None
        k.update(keys=keys, params=vparams, hits=hits, info=info, info_from_cache=info is not None)
    need = ["numpy", "pillow"]  # find_spec only: cheap
    if any(k["info"] is None for k in known):
        need.insert(0, "ffprobe")
    if shots_mode or any(not k["hits"]["frames"] or k["transcript"]["state"] in ("pending", "choice") for k in known):
        need.insert(0, "ffmpeg")  # --estimate checks it too: the prepare that follows will need it (and the transcription)
    ffmpeg_version = runtime_check(ctx, tuple(need))

    # ffprobe for what the cache does not answer (fast; before the run folder exists)
    items = []
    for k in known:
        try:
            info = k["info"] if k["info"] is not None else cache.stage_fn("probe_video")(k["video"])
            duration = _duration(info)
        except cache.StageUnavailable as exc:
            raise Fail("incomplete_install", str(exc)) from None
        except Exception as exc:
            errors.append({"vid": k["vid"], "slug": k["slug"], "video": as_posix(k["video"]), "code": "video_failed",
                           "detail": f"ffprobe: {type(exc).__name__}: {exc}"})
            ctx.log(f"{k['slug']}: ffprobe failed: {exc}", echo=False)
            continue
        if segment and segment[0] >= duration:
            raise Fail("invalid_option", f"range starts at {fmt_hms(segment[0], 0)}, after the end of {k['title']} "
                       f"({fmt_hms(duration, 0)})")
        warn = []
        if segment and segment[1] > duration:
            warn.append(f"range ends after the end of the video ({fmt_hms(duration, 0)}): it runs to the end")
        items.append({**k, "info": info, "duration": duration, "warn": warn})
    if not items:
        raise Fail("video_failed", "no video could be read: " + "; ".join(f"{e['slug']}: {e['detail']}" for e in errors),
                   errors=errors)

    if estimate:
        return finish_estimate(ctx, args, items, errors, wopts)
    if shots_mode:
        return finish_shots(ctx, args, items, errors)

    if make_run:
        ctx.run_id, ctx.run_dir = runs.new_run(ctx.home / WORKSPACE_DIRS["runs"], args.run or videos[0].stem)
        rename_log(ctx, f"prepare-{ctx.run_id}")
        print(f"run_dir: {as_posix(ctx.run_dir)}", file=sys.stderr, flush=True)
        ctx.status = Status(ctx, items)
        ctx.status.start()
    ctx.stderr_on = True
    ctx.log(f"{len(items)} video(s); log at {as_posix(ctx.log_path)}")
    # the subtitles first, one video at a time (the transcription takes the whole CPU or GPU): the keys of the
    # cues and the batches, and the webcam timeline's, need them
    for it in list(items):
        tp = it["transcript"]
        if tp["state"] == "file":
            if it["own"]:
                snapshot_subtitles(ctx, it)
            continue
        if tp.get("needs_speakers"):
            it["warn"].append("number of speakers not given: pyannote estimated it (num_speakers makes it better)")
        if not make_transcript(ctx, it, tx(), errors):
            items.remove(it)
    if not items:
        raise Fail("video_failed", "no video was prepared: " + "; ".join(f"{e['slug']}: {e['detail']}" for e in errors),
                   errors=errors)
    for it in items:
        if it["keys"] is None:
            try:
                keys = cache.stage_keys(it["video_key"], it["vtt"], it["params"], it["meta"])
            except OSError as exc:
                raise Fail("video_failed", f"{it['slug']}: the subtitles just made are unreadable ({exc})") from None
            it.update(keys=keys, hits=cache.stage_hits(it["vdir"], keys, force))
    for it in items:   # one at a time: DeepFace already uses every core
        if it["webcam"]["state"] == "pending":
            make_webcam_timeline(ctx, it, deepface, overrides, params, segment, force)

    jobs = []
    for it in items:
        warm = all(it["hits"].values())
        cost = 0.0 if warm or len(items) < 2 else round(estimate_seconds(it["info"], it["hits"], it["params"]["frames"]), 1)
        jobs.append({"vid": it["vid"], "slug": it["slug"], "title": it["title"], "video_path": str(it["video"]),
                     "vtt_path": str(it["vtt"]), "video_key": it["video_key"],
                     "video_dir": str(ctx.home / WORKSPACE_DIRS["cache"] / it["video_key"]),
                     "keys": it["keys"], "params": it["params"], "info": it["info"], "info_from_cache": it["info_from_cache"],
                     "force": sorted(force), "meta": it["meta"], "warm": warm, "cost": cost,
                     "ffmpeg": ffmpeg_version, "log_path": str(ctx.log_path), "quiet": ctx.quiet,
                     "progress_path": ctx.status.progress_path(it["vid"]) if ctx.status else None})
    jobs_n = args.jobs if args.jobs and args.jobs > 0 else 1
    results = run_jobs(ctx, jobs, jobs_n) if jobs else []

    done = []
    for it, res in zip(items, results):
        if res.get("ok"):
            done.append((it, res))
            continue
        err = res.get("error") or {"code": "video_failed", "detail": "failed without detail"}
        if err.get("code") == "incomplete_install":
            raise Fail("incomplete_install", err["detail"])
        errors.append({"vid": it["vid"], "slug": it["slug"], "video": as_posix(it["video"]), "code": "video_failed",
                       "detail": err["detail"]})
    if not done:
        raise Fail("video_failed", "no video was prepared: " + "; ".join(f"{e['slug']}: {e['detail']}" for e in errors),
                   errors=errors)

    videos_out, states, wvideos = [], [], []
    for it, res in done:
        b = res.get("batches") or {}
        images = list(b.get("batch_images") or [])
        n_frames = int(b.get("n_frames") or sum(images))
        remaining = min(len(images), wopts["max_batches"]) if wopts["max_batches"] else len(images)
        state = {"start_batch": 1, "ledger_exists": False, "start_prompt_exists": False, "final_exists": False,
                 "remaining": remaining, "todo_batches": list(range(1, remaining + 1)), "earlier_partial": []}
        states.append(state)
        videos_out.append({**video_entry(it["vid"], it["slug"], it["title"], res, it["warn"]),
                           "webcam_timeline": webcam_view(it["webcam"]), "transcript": transcript.view(it["transcript"])})
        wvideos.append({"slug": it["slug"], "title": it["title"], "n_frames": n_frames, "batch_images": images,
                        "duration_s": span(res.get("summary") or {}, it["duration"], segment),
                        "batches_dir": res["dirs"]["batches"],
                        # v1, v2...: the video folder does not repeat the run's slug (the analyst used to join the two names)
                        "out_dir": str(ctx.run_dir / it["vid"]) if ctx.run_dir else None, **state, "_res": res, "_it": it})
    n_batches = sum(s["remaining"] for s in states)
    agents = runs.estimate_agents(states, wopts["curation"])
    estimate = {"batches": n_batches, "agents": agents, "seconds": round(ctx.elapsed())}

    if not make_run:  # cache only (manual use): no run, no workflow_args
        ctx.log(f"done in {ctx.elapsed():.1f} s (no run: use --run/--objective to create one)")
        env = envelope(ctx, not errors, error=_partial_error(errors, len(items)) if errors else None,
                       videos=videos_out, estimate=estimate, errors=errors)
        return emit(ctx, env, 0 if not errors else EXIT["video_failed"])

    requested = opts.get("roles") or WORKFLOW_DEFAULTS["roles_mode"]
    roles_mode, env_info = roles_and_env(ctx, requested)
    guard(ctx, agents, args.ignore_agent_limit, videos=videos_out, estimate=estimate, env=env_info, errors=errors)
    for v in wvideos:
        runs.scaffold_video(v["out_dir"])
    wargs = runs.build_workflow_args(run_id=ctx.run_id, run_dir=ctx.run_dir, roles_dir=ctx.home / WORKSPACE_DIRS["roles"],
                                     roles_mode=roles_mode, language=language, options=wopts, combined_exists=False,
                                     videos=wvideos)
    check_args(wargs)
    vlines = []
    for v in wvideos:
        it = v["_it"]
        line = (f"{v['slug']}: {it['title']} · {fmt_hms(v['duration_s'], 0)} · {len(v['batch_images'])} batches · "
                f"video {as_posix(it['video'])} · subtitles {as_posix(it['vtt'])}{transcript_note(it['transcript'])}")
        if segment:
            line += f" · range {fmt_hms(segment[0], 0)}-{fmt_hms(min(segment[1], it['duration']), 0)}"
        vlines.append(line)
    made = [(v["_it"]["webcam"], v["_it"]["video"]) for v in wvideos]
    made = [f"ignore_timeline: {w['path']} ({len(w['spans'])} span(s), video {Path(video).name}, DeepFace)"
            for w, video in made if w["state"] in ("made", "cached") and w["spans"]]
    write_text(ctx.run_dir / "objective.md",
               runs.objective_markdown(objective, option_lines(opts, wopts, roles_mode, language) + made, vlines))
    run_doc = {
        "schema": runs.RUN_SCHEMA, "version": va.VERSION, "run_id": ctx.run_id, "run_dir": as_posix(ctx.run_dir),
        "created": cache.iso_now(), "argv": sys.argv[1:], "home": as_posix(ctx.home),
        "request": as_posix(ctx.run_dir / runs.REQUEST_MD) if ctx.request else None,
        "objective_md": as_posix(ctx.run_dir / "objective.md"), "objective": objective, "language": language,
        "options": {**wopts, "roles_mode_requested": requested, "roles_mode": roles_mode, "range": segment,
                    "webcam_timeline": wmode, "num_speakers": transcript.format_num_speakers(opts.get("num_speakers")),
                    "whisper_model": opts.get("whisper_model"), "audio_language": opts.get("audio_language")},
        "overrides": overrides, "params": params,
        "versions": {"algo": va.ALGO_VERSION, "vtt": va.VTT_VERSION, "render": va.RENDER_VERSION,
                     "transcript": va.TRANSCRIBE_VERSION},
        "videos": [{"vid": v["_it"]["vid"], "slug": v["slug"], "title": v["title"],
                    "video_path": as_posix(v["_it"]["video"]), "vtt_path": as_posix(v["_it"]["vtt"]),
                    "video_key": v["_it"]["video_key"], "out_dir": as_posix(v["out_dir"]),
                    "keys": v["_it"]["keys"], "params": v["_it"]["params"], "meta": v["_it"]["meta"],
                    "stages": v["_res"]["dirs"], "duration_s": v["_it"]["duration"], "probe": v["_res"].get("info"),
                    "n_frames": v["n_frames"], "n_batches": len(v["batch_images"]), "batch_images": v["batch_images"],
                    "webcam_timeline": webcam_view(v["_it"]["webcam"]),
                    "transcript": {**transcript.view(v["_it"]["transcript"]),
                                   "run_copy": v["_it"]["transcript"].get("run_copy")}}
                   for v in wvideos],
        "workflow_args": wargs, "resumes": [],
    }
    write_json(ctx.run_dir / "run.json", cache.plain(run_doc))
    ok = not errors
    ctx.partial_run = not ok
    settle_request(ctx, ok)   # before the envelope: what it reports is a warning of this JSON
    ctx.log(f"done in {ctx.elapsed():.1f} s: {n_batches} batch(es), ~{agents} agent(s), roles {roles_mode}")
    if ctx.status:
        ctx.status.finish("ready" if ok else "partial")
        ctx.status = None
    env = envelope(ctx, ok, error=_partial_error(errors, len(items)) if errors else None, videos=videos_out,
                   estimate=estimate, env=env_info, workflow_args=wargs, errors=errors)
    if not ok:
        raise _Partial(env)
    return emit(ctx, env, 0)


class _Partial(Exception):
    """Exit 4 with a usable run: the envelope is ready; the request still counts as failed."""

    def __init__(self, env: dict):
        super().__init__("partial")
        self.env = env


def _partial_error(errors: list[dict], total: int) -> dict:
    names = "; ".join(f"{e['slug']}: {e['detail']}" for e in errors)
    return {"code": "video_failed", "detail": f"{len(errors)} of {total} video(s) failed ({names}); the others are in the JSON"}


def finish_estimate(ctx: Ctx, args, items: list[dict], errors: list[dict], wopts: dict) -> int:
    ctx.stderr_on = True
    videos_out, states, secs = [], [], []
    known = True
    web = 0.0   # the webcam timelines run one at a time, before the extraction
    tx = 0.0    # so do the transcriptions, before the webcam timelines
    for it in items:
        vdir = ctx.home / WORKSPACE_DIRS["cache"] / it["video_key"]
        hits = dict(it["hits"])  # cache.stage_hits: valid and not forced
        s = estimate_seconds(it["info"], hits, it["params"]["frames"])
        secs.append(s)
        w = it["webcam"]
        if w["state"] == "pending":
            w["estimate_s"] = round(webcam.estimate_seconds(it["info"], w["scan"]), 1)
            web += w["estimate_s"]
        tp = it["transcript"]
        if tp["state"] in ("pending", "choice"):
            tp["estimate_s"] = transcript.estimate_seconds(it["duration"], tp["device"], tp["model"], tp["phase"], tp["mode"])
            tx += tp["estimate_s"]
        n_batches = n_frames = None
        if hits["batches"]:
            res = (cache.read_stage(cache.stage_dir(vdir, "batches", it["keys"]["batches"])) or {}).get("result") or {}
            images = res.get("batch_images") or []
            n_batches, n_frames = len(images), res.get("n_frames")
            states.append({"remaining": min(n_batches, wopts["max_batches"]) if wopts["max_batches"] else n_batches})
        else:
            known = False
        videos_out.append({"vid": it["vid"], "slug": it["slug"], "title": it["title"], "video_path": as_posix(it["video"]),
                           "vtt_path": as_posix(it["vtt"]) if it["vtt"] else None, "video_key": it["video_key"],
                           "duration_s": round(it["duration"], 3),
                           "resolution": [cache.info_get(it["info"], "width"), cache.info_get(it["info"], "height")],
                           "fps_avg": cache.info_get(it["info"], "fps_avg", "fps"), "n_frames": n_frames,
                           "n_batches": n_batches, "cache_hit": hits, "estimate_s": round(s, 1), "warnings": it["warn"],
                           "webcam_timeline": webcam_view(w), "transcript": transcript.view(tp)})
    jobs = max(1, min(args.jobs or 1, len(secs) or 1))
    if jobs > 1:
        # decoding is CPU-bound: measured on this machine, 2 Teams 1080p16 videos in parallel took
        # 87 s for 65 + 60 s of single-video estimates (each ~1.3x slower), i.e. ~0.7x the sum
        total = max(max(secs) * 1.3, sum(secs) * 0.75)
    else:
        total = sum(secs)
    total += web + tx
    agents = runs.estimate_agents(states, wopts["curation"]) if known and states else None
    estimate = {"batches": sum(s["remaining"] for s in states) if known and states else None, "agents": agents,
                "seconds": int(-(-total // 1))}
    env_info, _ = env_status(ctx)
    if agents is not None:
        guard(ctx, agents, args.ignore_agent_limit, videos=videos_out, estimate=estimate, env=env_info, errors=errors)
    ctx.log(f"estimate: ~{estimate['seconds']} s for {len(items)} video(s)"
            + (f", ~{round(tx)} s of them for the local transcription (the whole video, also with a range)" if tx else "")
            + (f", up to ~{round(web)} s of them for the webcam timeline (DeepFace)" if web else ""))
    if errors and not items:
        raise Fail("video_failed", "; ".join(f"{e['slug']}: {e['detail']}" for e in errors), errors=errors)
    env = envelope(ctx, not errors, error=_partial_error(errors, len(items) + len(errors)) if errors else None,
                   videos=videos_out, estimate=estimate, env=env_info, errors=errors)
    return emit(ctx, env, 0 if not errors else EXIT["video_failed"])


def finish_shots(ctx: Ctx, args, items: list[dict], errors: list[dict]) -> int:
    """--speaker-shots: a few screenshots of each video (or of the vids asked: v1,v3), in its cache, for the agent
    that counts who speaks when the person does not know (SKILL.md, step 4; reference/speaker-count.md). Seconds per
    video; nothing else is made, the request stays where it is and no run is created."""
    asked = str(args.speaker_shots or "all").strip()
    want = None if asked.casefold() in ("all", "") else [s.strip().casefold() for s in asked.split(",") if s.strip()]
    present = {it["vid"] for it in items} | {e["vid"] for e in errors}
    unknown = [v for v in want or [] if v not in present]
    if unknown:
        raise Fail("invalid_option", f"--speaker-shots: {', '.join(unknown)} is not a video of this request "
                   f"(use the vid of the estimate: {', '.join(sorted(present)) or 'none'})")
    ctx.stderr_on = True
    out = []
    for it in items:
        if want is not None and it["vid"] not in want:
            continue
        try:
            res = cache.stage_fn("make_shots")(video=it["video"], video_dir=it["vdir"], video_key=it["video_key"],
                                               info=it["info"])
        except KeyboardInterrupt:
            raise
        except Exception as exc:
            errors.append({"vid": it["vid"], "slug": it["slug"], "video": as_posix(it["video"]), "code": "video_failed",
                           "detail": f"speaker shots: {type(exc).__name__}: {exc}"})
            ctx.log(f"{it['slug']}: speaker shots failed: {exc}")
            continue
        ctx.log(f"{it['slug']}: {len(res['paths'])} screenshot(s) for the speaker count"
                + (" (from the cache)" if res.get("cached") else ""))
        out.append({"vid": it["vid"], "slug": it["slug"], "title": it["title"], "video_path": as_posix(it["video"]),
                    "duration_s": round(it["duration"], 3), "duration": fmt_hms(it["duration"], 0), "shots": res})
    if errors and not out:
        raise Fail("video_failed", "; ".join(f"{e['slug']}: {e['detail']}" for e in errors), errors=errors)
    env = envelope(ctx, not errors, error=_partial_error(errors, len(out) + len(errors)) if errors else None,
                   videos=out, errors=errors)
    return emit(ctx, env, 0 if not errors else EXIT["video_failed"])


def run_resume(ctx: Ctx, args) -> int:
    ctx.mode = "resume"
    refused = resume_refusals(args)
    if refused:
        raise Fail("invalid_usage", f"--resume does not accept {', '.join(refused)}: a resume goes on with the videos, "
                   "the objective and the options of the run, and changes only --roles, --max-batches, --parallel, "
                   "--analyst-effort, --curator-effort, --curator-model, --analyst-model and --curation. For another "
                   "language, range, speakers or "
                   "sensitivity, start a new analysis (it reuses the cache)")
    # until every check below has passed, nothing is written into the run folder (status.json and prepare.json
    # included): a refused resume leaves the run as it found it
    ctx.run_frozen = True
    if ctx.skill and not runs.is_run_id(args.resume):
        raise Fail("invalid_usage", "--skill: --resume takes only a run_id (<YYYYMMDD-HHMMSS>-<slug>, the name of the "
                   f"run's folder in {as_posix(ctx.home / WORKSPACE_DIRS['runs'])}), never latest or a path; got "
                   f"{args.resume!r}")
    ensure_home(ctx)
    try:
        run_dir = runs.find_run(ctx.home, args.resume)
    except runs.RunError as exc:
        raise Fail(exc.code, exc.detail) from None
    try:
        rj = read_json(run_dir / "run.json")
        runs.check_run_schema(rj, run_dir.name)   # a run of an earlier version: run_too_old, nothing touched
        old = rj["workflow_args"]
        vids = rj["videos"]
        assert isinstance(vids, list) and vids and len(vids) == len(old["videos"])
        runs.check_run_names(vids, old["videos"])   # they become paths below, and run.json is an editable file
    except runs.RunError as exc:                    # run_too_old (a RunError is a ValueError: caught first)
        raise Fail(exc.code, exc.detail) from None
    except (OSError, ValueError, KeyError, TypeError, AssertionError) as exc:
        raise Fail("inconsistent_run", f"{as_posix(run_dir / 'run.json')} incomplete or unreadable ({exc})") from None
    ctx.run_dir, ctx.run_id = run_dir, run_dir.name
    stamp = time.strftime("%Y%m%d-%H%M%S")
    open_log(ctx, f"resume-{stamp}-{ctx.run_id}")
    print(f"run_dir: {as_posix(ctx.run_dir)}", file=sys.stderr, flush=True)
    ctx.stderr_on = True
    if not (run_dir / "objective.md").is_file():
        raise Fail("inconsistent_run", f"missing {as_posix(run_dir / 'objective.md')}")
    try:   # the run's options are written in it again when they change; a byte that is not UTF-8 stays as it is
        objective_md = (run_dir / "objective.md").read_bytes().decode("utf-8", "surrogateescape")
    except OSError as exc:
        raise Fail("inconsistent_run", f"{as_posix(run_dir / 'objective.md')} unreadable ({exc})") from None
    raw = {k: getattr(args, k) for k in ("roles", "max_batches", "parallel", "analyst_effort", "curator_effort",
                                         "curator_model", "analyst_model", "curation")
           if getattr(args, k) is not None}
    try:
        over = runs.normalize_options(raw)
    except runs.RunError as exc:
        raise Fail(exc.code, exc.detail) from None
    stored = rj.get("options") or {}
    wopts = {"max_batches": old["options"].get("max_batches"), "max_parallel_videos": old["options"]["max_parallel_videos"],
             "analyst_effort": old["options"]["analyst_effort"], "curator_effort": old["options"]["curator_effort"],
             # a run of an earlier version has no models in its options: the ones it ran with, the defaults
             "curator_model": old["options"].get("curator_model") or WORKFLOW_DEFAULTS["curator_model"],
             "analyst_model": old["options"].get("analyst_model") or WORKFLOW_DEFAULTS["analyst_model"],
             "curation": old["options"]["curation"]}
    if args.max_batches is not None:
        wopts["max_batches"] = over["max_batches"] or None
    if over["parallel"]:
        wopts["max_parallel_videos"] = over["parallel"]
    if over["analyst_effort"]:
        wopts["analyst_effort"] = over["analyst_effort"]
    if over["curator_effort"]:
        wopts["curator_effort"] = over["curator_effort"]
    for key in ("curator_model", "analyst_model"):
        if over[key]:
            wopts[key] = over[key]
    if over["curation"]:
        wopts["curation"] = over["curation"]
    requested = over["roles"] or stored.get("roles_mode_requested") or old.get("roles_mode") or "inline"

    # rebuild missing or invalid stages from the stored params (deterministic, same folders)
    jobs, results = [], {}
    for i, v in enumerate(vids):
        keys = v["keys"]
        vdir = ctx.home / WORKSPACE_DIRS["cache"] / v["video_key"]
        valid = all(cache.stage_valid(cache.stage_dir(vdir, s, keys[s]), s, keys[s]) for s in cache.STAGES)
        params = dict(v.get("params") or rj.get("params"))
        # a run of before a switch of the engine existed was made without it, and is rebuilt without it
        params["frames"] = stored_frame_params(params["frames"])
        vtt_path = v["vtt_path"]
        run_copy = (v.get("transcript") or {}).get("run_copy")
        if not valid and run_copy and os.path.isfile(run_copy) and (
                not os.path.isfile(vtt_path) or cache.cues_key(vtt_path, params["cues"]) != keys["cues"]):
            # transcribed subtitles gone (deleted, the cache's after --gc) or replaced by a later run with other
            # settings: the run's copy, the bytes behind its keys (prepare_video checks them: verify_vtt)
            vtt_path = run_copy
        job = {"vid": v["vid"], "slug": v["slug"], "title": v["title"], "video_path": v["video_path"],
               "vtt_path": vtt_path, "video_key": v["video_key"], "video_dir": str(vdir), "keys": keys,
               "params": params, "info": None, "force": [], "meta": v.get("meta") or {}, "verify_vtt": True,
               "expected_fp": v["video_key"].rsplit("-", 1)[-1], "log_path": str(ctx.log_path), "quiet": ctx.quiet}
        if valid:
            results[i] = cache.prepare_video(job)  # all hits: reads the summary, refreshes last_used
        else:
            ctx.log(f"{v['slug']}: incomplete cache; rebuilding with the run's parameters")
            jobs.append((i, job))
    rebuilt = None   # the status.json of the rebuild, written with the rest once the checks passed
    if jobs:
        ffv = runtime_check(ctx, ("ffmpeg", "ffprobe", "numpy", "pillow"))
        ctx.status = Status(ctx, [j for _, j in jobs])
        ctx.status.start()
        for _, job in jobs:
            job["ffmpeg"] = ffv
            job["progress_path"] = ctx.status.progress_path(job["vid"])
        for (i, _), res in zip(jobs, run_jobs(ctx, [j for _, j in jobs], args.jobs or 1)):
            results[i] = res
        ctx.status.finish("ready" if all(r.get("ok") for r in results.values()) else "error")
        rebuilt, ctx.status = ctx.status.doc, None
    errors = []
    for i, v in enumerate(vids):
        res = results.get(i) or {}
        if not res.get("ok"):
            err = res.get("error") or {}
            if err.get("code") == "incomplete_install":
                raise Fail("incomplete_install", err.get("detail", ""))
            errors.append({"vid": v["vid"], "slug": v["slug"], "video": v["video_path"], "code": "video_failed",
                           "detail": err.get("detail") or "cache missing and not rebuilt"})
    if errors:
        raise Fail("video_failed", "could not resume: " + "; ".join(f"{e['slug']}: {e['detail']}" for e in errors),
                   errors=errors)

    # the state each video will have, and the moves that give it (plan_video): made only after the checks below.
    # Only the batches without a report run again (todo_batches)
    states, videos_out, wvideos = [], [], []
    for i, (v, ov) in enumerate(zip(vids, old["videos"])):
        res = results[i]
        stage_result = res.get("batches") or {}
        images = list(stage_result.get("batch_images") or ov["batch_images"])
        n_frames = int(stage_result.get("n_frames") or ov["n_frames"])
        warn = []
        if images != list(ov["batch_images"]):
            warn.append("the rebuilt batches differ from the original run's: old reports may not match")
        out_dir = run_dir / Path(ov["out_dir"]).name  # recomputed: still valid if the central folder was moved
        st = runs.plan_video(out_dir, len(images), wopts["max_batches"], stamp)
        states.append(st)
        videos_out.append(video_entry(v["vid"], v["slug"], v["title"], res, warn))
        wvideos.append({"slug": ov["slug"], "title": ov["title"], "n_frames": n_frames, "batch_images": images,
                        "duration_s": _hms_seconds(ov["duration"]),
                        "batches_dir": (res.get("dirs") or {}).get("batches") or ov["batches_dir"],
                        "out_dir": out_dir, **{k: st[k] for k in ("start_batch", "ledger_exists", "start_prompt_exists",
                                                                  "final_exists", "todo_batches", "earlier_partial")}})
    combined_exists, combined_actions, combined_moves = runs.plan_combined(run_dir, states)
    roles_mode, env_info = roles_and_env(ctx, requested)
    agents = runs.estimate_agents(states, wopts["curation"])
    n_batches = sum(s["remaining"] for s in states)
    estimate = {"batches": n_batches, "agents": agents, "seconds": round(ctx.elapsed())}
    guard(ctx, agents, args.ignore_agent_limit, videos=videos_out, estimate=estimate, env=env_info)
    wargs = runs.build_workflow_args(run_id=ctx.run_id, run_dir=run_dir, roles_dir=ctx.home / WORKSPACE_DIRS["roles"],
                                     roles_mode=roles_mode, language=old["language"], options=wopts,
                                     combined_exists=combined_exists, videos=wvideos)
    check_args(wargs)
    objective_new = runs.objective_options(objective_md, resume_option_lines(wopts, roles_mode))

    # every check passed: only now does the resume change the run folder
    ctx.run_frozen = False
    actions = []
    for v, st, wv in zip(vids, states, wvideos):
        runs.apply_moves(st.pop("moves"))
        runs.scaffold_video(wv["out_dir"])
        actions += [f"{v['slug']}: {a}" for a in st["actions"]]
    runs.apply_moves(combined_moves)
    actions += combined_actions
    if objective_new is None:
        ctx.warnings.append("objective.md has no '# Options' section before '# Videos' (edited by hand?): the options "
                            "of this resume were not written in it")
    elif objective_new != objective_md:
        atomic_write_bytes(run_dir / "objective.md", objective_new.encode("utf-8", "surrogateescape"))
        actions.append("objective.md: options of this resume")
    for a in actions:
        ctx.log(a)
    if rebuilt is not None:
        with contextlib.suppress(OSError, ValueError):
            write_json(run_dir / "status.json", rebuilt)
    if all(s["final_exists"] for s in states) and (len(states) == 1 or combined_exists):
        ctx.warnings.append("the run is already complete: nothing to resume (for another question, a new run reuses the cache)")
    rj["workflow_args"] = wargs
    rj["options"] = {**stored, **wopts, "roles_mode_requested": requested, "roles_mode": roles_mode}
    rj.setdefault("resumes", []).append({"at": cache.iso_now(), "argv": sys.argv[1:], "actions": actions,
                                         "start_batches": [s["start_batch"] for s in states],
                                         "todo_batches": [s["todo_batches"] for s in states]})
    write_json(run_dir / "run.json", cache.plain(rj))
    ctx.log(f"resume ready: {n_batches} batch(es) to analyse, ~{agents} agent(s), roles {roles_mode}")
    env = envelope(ctx, True, videos=videos_out, estimate=estimate, env=env_info, workflow_args=wargs)
    return emit(ctx, env, 0)


def resume_refusals(args) -> list[str]:
    """The options given with --resume that a resume does not take, by their name (a video: INPUT): every one
    but the eight of RESUME_OPTIONS and those of RESUME_GENERAL. A new option of the parser is refused too."""
    parser = build_parser()
    defaults = vars(parser.parse_args([]))
    takes = {*RESUME_GENERAL, *(names[0][2:].replace("-", "_") for names in RESUME_OPTIONS)}
    return [a.option_strings[0] if a.option_strings else f"a video on the command line ({a.metavar})"
            for a in parser._actions
            if a.dest in defaults and a.dest not in takes and getattr(args, a.dest) != defaults[a.dest]]


def _hms_seconds(text: str) -> float:
    try:
        return parse_time(text)
    except (TypeError, ValueError):
        return 0.0


# --- the command line -----------------------------------------------------------------------------------------

def skill_check(tokens: list[str]) -> set[str]:
    """The arguments that follow --skill, checked one by one against SKILL_OPTIONS and RESUME_OPTIONS before
    argparse sees them (argparse would also take an abbreviation such as --json-o, and anything without a
    "-" as a video). Each option is written in full, at most once, with its value in the next argument or
    after "="; a value never starts with "-". Returns the options given, as argparse names them (--max-batches
    -> max_batches). Raises Fail ``invalid_usage``."""
    table = {name: (names[0], takes) for group in (SKILL_OPTIONS, RESUME_OPTIONS)
             for names, takes in group.items() for name in names}
    seen: list[str] = []
    i = 0
    while i < len(tokens):
        name, eq, value = tokens[i].partition("=")
        if name not in table:
            raise Fail("invalid_usage", f"--skill: {tokens[i]!r} is not accepted. This mode, the one the skill "
                       "pre-approves, takes only --request, --estimate, --speaker-shots, --resume (with --roles, "
                       "--max-batches, --parallel, --analyst-effort, --curator-effort, --curator-model, "
                       "--analyst-model, "
                       "--curation), --jobs, --quiet "
                       "and --ascii, each written in full; the videos go in the request file. Anything else runs "
                       "without --skill, where Claude Code asks for permission first")
        option, takes = table[name]
        if option in seen:
            raise Fail("invalid_usage", f"--skill: {option} was given twice")
        seen.append(option)
        if eq and takes is False:
            raise Fail("invalid_usage", f"--skill: {name} takes no value")
        if not eq and takes is not False and i + 1 < len(tokens) and not tokens[i + 1].startswith("-"):
            i += 1
            eq, value = "=", tokens[i]
        if (takes is True and not eq) or (eq and (not value or value.startswith("-"))):
            raise Fail("invalid_usage", f"--skill: {name} needs a value, and one that does not start with \"-\"")
        i += 1
    alone = [names[0] for names in RESUME_OPTIONS if names[0] in seen]
    if alone and "--resume" not in seen:
        raise Fail("invalid_usage", f"--skill: {', '.join(alone)} only with --resume (in a new analysis, these are "
                   "lines of the request's # options)")
    return {option[2:].replace("-", "_") for option in seen}


def parse_args(ctx: Ctx, argv: list[str] | None):
    """The parsed command line. --skill as the first argument turns the restricted mode on (``ctx.skill``):
    ``skill_check`` goes first, and afterwards nothing but what it let through may differ from the defaults.
    Anywhere else, or abbreviated, --skill is an error: a command that only looks pre-approved must not run."""
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    ctx.skill = argv[:1] == ["--skill"]
    if not ctx.skill:
        args = parser.parse_args(argv)
        if args.skill:
            raise Fail("invalid_usage", "--skill must be the first argument, written in full")
        return args
    given = skill_check(argv[1:])
    args, defaults = parser.parse_args(argv[1:]), vars(parser.parse_args([]))
    other = sorted(k for k, v in vars(args).items() if v != defaults[k] and k not in given)
    if other:   # the table and argparse read the line differently: refuse rather than guess
        raise Fail("invalid_usage", f"--skill: not accepted ({', '.join(other)})")
    return args


# --- main -------------------------------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    setup_console()
    ctx = Ctx()
    try:
        args = parse_args(ctx, argv)
        ctx.ascii, ctx.quiet, ctx.debug, ctx.json_out = args.ascii, args.quiet, args.debug, args.json_out
        ctx.home = workspace_home(args.home)
        modes = [m for m, on in (("--resume", args.resume is not None), ("--gc", args.gc is not None),
                                 ("--speaker-shots", args.speaker_shots is not None)) if on]
        if len(modes) > 1:
            raise Fail("invalid_usage", f"use only one mode: {' or '.join(modes)}")
        if args.gc is not None:
            return run_gc(ctx, args)
        if args.resume is not None:
            return run_resume(ctx, args)
        return run_prepare(ctx, args)
    except _Partial as p:
        code = EXIT["video_failed"]
        _consume_failed(ctx)
        return emit(ctx, p.env, code)
    except runs.RunError as exc:
        return _failed(ctx, Fail(exc.code, exc.detail))
    except Fail as f:
        return _failed(ctx, f)
    except KeyboardInterrupt:   # also SIGTERM, SIGHUP and SIGBREAK (cache.handle_stop_signals)
        cache.mark_stopping()
        return _failed(ctx, Fail("interrupted", "interrupted (Ctrl+C or process terminated); the completed stages stay in the cache"))
    except Exception as exc:  # a bug: still one JSON line, with the traceback in the log
        import traceback
        tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        ctx.log("INTERNAL ERROR\n" + tb, echo=False)
        if ctx.debug:
            print(tb, file=sys.stderr)
        return _failed(ctx, Fail("internal_error", f"{type(exc).__name__}: {exc}"))


def _consume_failed(ctx: Ctx) -> None:
    if ctx.status is not None:
        with contextlib.suppress(Exception):
            ctx.status.finish("error")
        ctx.status = None
    settle_request(ctx, ok=False)


def _failed(ctx: Ctx, f: Fail) -> int:
    code = EXIT.get(f.code, 1)
    ctx.log(f"error {f.code}: {f.detail}", echo=False)
    _consume_failed(ctx)
    extra = dict(f.extra)
    env = envelope(ctx, False, error={"code": f.code, "detail": f.detail}, **extra)
    return emit(ctx, env, code)


if __name__ == "__main__":
    cache.handle_stop_signals()   # SIGTERM, SIGHUP (SIGBREAK on Windows): the Ctrl+C path, exit code 130
    sys.exit(main())
