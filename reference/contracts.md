# Contracts: request, prepare, workflow_args, schemas, return and folders

Source of truth: the "Unified contract" section of `docs/plan.md`. The schemas and the return hold as
they are in `workflow/video-analysis.js`; this page repeats them for reference. Every path in JSON and in
the generated `.md` files is absolute and uses `/`: `C:/Users/<user>/...` on Windows, `/Users/<user>/...`
on macOS and `/home/<user>/...` on Linux. The examples use the Windows form, and
`C:/Users/<user>/video-analysis` stands for the central folder (`<home>`): `~/video-analysis` by default
(on Windows, `~` is `C:\Users\<user>`), or the folder in `VIDEO_ANALYSIS_HOME`. Its concrete path is the
`home` that `prepare.py` and `check_environment.py --json` print; `check_environment.py --paths` prints
only `{"home", "claude_home", "request"}` (`request`: section 1), without checking anything. `~` comes
from `USERPROFILE` on Windows and from `HOME` on macOS and Linux, as in Claude Code. `claude_home` is the
Claude Code folder: the one in `VA_CLAUDE_HOME` (for tests), else the one in `CLAUDE_CONFIG_DIR` (Claude
Code's own variable), else `~/.claude`.

## 1. `request.md`

The main agent writes it with Write to the `request` path that `check_environment.py --skill --paths`
printed for this analysis: `<home>/requests/request-<UTC yyyymmddThhmmssZ>-<6 hex>.md`, such as
`C:/Users/<user>/video-analysis/requests/request-20261006T153012Z-0a1b2c.md`. Each call gives a new name
(the 6 hexadecimal digits are random), so two sessions, or two analyses in one, never write the same
file. Nothing goes through the shell: a path with spaces and an objective with quotes or colons need no
escaping. Outside the restricted mode (section 2), for manual use, any request file works, the fixed
`requests/request.md` included.

```markdown
# videos
C:/Users/<user>/Downloads/delivery_deadline.mp4

# options
roles: inline
max_batches: 2

# objective
Explain the "delivery deadline" indicator: what it measures, where each cited figure comes from and what
appears on screen when each source is mentioned
```

- Sections: exactly the lines `# videos`, `# options` and `# objective`, in this order, the objective last.
  From the `# objective` line to the end of the file, everything is the objective, as it is: a line of the
  user's such as `# Options` or `# Videos` is text of the objective, not a section. ("Last": no heading after
  it opens a section that did not come before it.) In the order of before, `# objective` then `# options`,
  which still works, a heading is read as one anywhere, so such a line opens a section of its own and the
  request is refused (`invalid_request` or `invalid_option`), with the hint to write the objective last.
- `# videos`: one path per line (file, folder, or wildcard with `*`/`?`), without quotes; `~/` is the
  user folder. Folder: only the videos in it, without subfolders. Names that start with `._` (the
  metadata macOS leaves on external and network drives) are ignored. On Linux, names that differ only in
  case (`Lecture.mp4`, `lecture.mp4`) are two videos; on Windows and macOS, they are the same video.
  What counts is the file on disk, not how its name is written: a file that the lines reach twice (listed
  again, under another spelling of its name, or through a link) is one video. A folder that the system
  does not let the skill read is `permission_denied`, never a folder without videos.
  On macOS and Linux, a video with a `\` in its name, or in the name of a folder above it, is refused
  (`video_not_found`, with the hint to rename it): the skill writes every path with `/` only.
- `# objective`: the user's text, verbatim, on one or more lines. It goes to the run's `objective.md`
  (section 4), inside a `~~~` fence when it has a line that reads as a heading of that file.
- `# options`: `key: value`, one per line; the value is the rest of the line after the first `:`.
  `roles` always; `language` when the objective is not in English; the others, only the ones given.

| key | values | default | user option |
|---|---|---|---|
| `roles` | `agents`, `inline` | chosen by the main agent (step 2) | `--roles` |
| `max_batches` | integer ≥ 1 (`all` or `0` = no limit) | no limit | `--max-batches` |
| `range` | `hh:mm:ss-hh:mm:ss` | whole video | `--range` |
| `parallel` | 1 to 6 | 3 | `--parallel` |
| `analyst_effort` | `low`, `medium`, `high`, `xhigh`, `max` | `high` | `--analyst-effort` |
| `curator_effort` | same; every curator call: INIT, NEXT, FINAL and CROSS (in earlier versions, only the NEXT) | `high` | `--curator-effort` |
| `curator_model` | `opus`, `sonnet`, `haiku`, `fable` | `opus` | `--curator-model` |
| `analyst_model` | same | `sonnet` | `--analyst-model` |
| `curation` | `plan`, `batches` | `plan` | `--curation plan\|batches` |
| `language` | `en`, `pt-BR`, `es`… | the objective's; `en` | `--language` |
| `speakers` | `SPEAKER_01=Name;SPEAKER_03=Other` | the labels in the subtitles | `--speakers` |
| `num_speakers` | for a video the skill transcribes: `3`, `2-4` (a range), `4+` (a minimum), `auto`, `1` (no speaker separation), with numbers from 1 to 20; per video, `v1=3; meeting.mp4=auto` (the `vid` of the estimate, the slug or the file name; one without a key holds for the others: `3; v2=auto`). Also `2 to 4`, `4 or more`, `3 people` | `auto`; the skill asks (step 4 of `SKILL.md`) | `--num-speakers` |
| `whisper_model` | a faster-whisper model: `large-v3`, `large-v3-turbo` (`turbo`), `large-v2`, `medium`, `small`, `base`, `tiny`, the `.en` and `distil-` variants (on a Mac with Apple silicon, each runs on the GPU with its MLX conversion, except `distil-large-v2`, `distil-small.en` and `distil-large-v3.5`, which have none and run on the CPU) | `large-v3` on an NVIDIA GPU from Volta on (compute capability 7.0) with 8 GB or more; `large-v3-turbo` otherwise | `--whisper-model` |
| `audio_language` | `auto`, or the code of the spoken language (`pt`, `en`, `es`…; `pt-BR` becomes `pt`) | `auto`: detected over the speech | `--audio-language` |
| `sensitivity` | `low`, `normal`, `high` | `normal` | `--sensitivity` |
| `ignore_region` | `x,y,w,h` in fractions of the frame (0 to 1, origin at the top left corner) | none | `--ignore-region` |
| `ignore_timeline` | path of a JSON file of regions per span of the video ([`parameters.md`](parameters.md)); one line per file, one file per video | none | `--ignore-timeline` |
| `webcam_timeline` | `auto`, `on`, `off`: the webcam timeline `prepare.py` makes with DeepFace ([`parameters.md`](parameters.md), "Region over time") | `auto` | `--webcam-timeline` |

Use these names. A section, a key, a value or a command-line option that the skill does not know, such as
one of the Portuguese names that version 1.x accepted, is refused as unknown (`invalid_request`,
`invalid_option` or `invalid_usage`); a heading of an unknown section inside `# videos` or `# options` is an
`invalid_request` that names it.
 **Consumption.** `prepare.py` reads the request file once and keeps its bytes and their SHA-256. On success,
the run gets `runs/<run_id>/request.md`, written from those bytes, and the request file is deleted; on error,
the file is renamed next to it with `.error` before the extension (`request-<…>.error.md`; `request.md`
becomes `request.error.md`), replacing an older one, and the next Write needs no Read. On exit code 4 (one
video failed, the others form a run), the run also gets the copy. The file is deleted or renamed only while it
holds the bytes that were read: one that changed in the meantime is left as it is, with the warning `the
request file … changed after it was read: it was left as it is` (the run used, and keeps, what was read). Only
a file directly inside `<home>/requests`, by its real path, is ever deleted or renamed; any other is read and
left where it is. `--estimate` and `--speaker-shots` do not consume it: the file stays, and the next Write
needs a Read first. Neither does a prepare that stops before any video is looked at: the request counts as
consumed only after it was read and validated, so an error in its sections or options (`invalid_request`,
`missing_objective`, `invalid_option`), in the command line (`invalid_usage`) or in the central folder
(`workspace_not_writable`) leaves the file as it is. An error that only the videos can show, such as a `range`
that starts after the end of the video, comes later and renames it. An option
given on the command line prevails over the one in the request.

What `requests/` keeps, then: the request of an analysis between its estimate and its prepare, or after
an error found before any video was looked at, and a `<name>.error.md` after a later error. Every
estimate and prepare deletes the generated files (`request-<…>.md` and `request-<…>.error.md`, regular
files directly in `requests/`) last written more than 7 days ago, except its own request; it touches no
other name.

## 2. The `prepare.py` command line used by the skill

```bash
python "<skill>/scripts/prepare.py" --skill --request "<request>" --estimate
python "<skill>/scripts/prepare.py" --skill --request "<request>"
python "<skill>/scripts/prepare.py" --skill --request "<request>" --speaker-shots [v1,v3]
python "<skill>/scripts/prepare.py" --skill --resume <run_id> [--roles agents|inline] [--max-batches N] [--curation plan|batches]
```

- `<skill>` is `${CLAUDE_SKILL_DIR}`; `<request>`, the path of section 1. Always through the Bash tool:
  `python` on Windows (never `python3`, the Microsoft Store shortcut there), `python3` on macOS and Linux.
- **The restricted mode, `--skill`.** `SKILL.md` pre-approves (`allowed-tools`) only the commands that start
  with the script and `--skill`, so `--skill` must be the first argument, written in full; anywhere else, or
  abbreviated, it is an `invalid_usage` error. With it, `prepare.py` accepts only `--request`, `--estimate`,
  `--speaker-shots`, `--resume` with `--roles`, `--max-batches`, `--parallel`, `--analyst-effort`,
  `--curator-effort`, `--curator-model`, `--analyst-model` and `--curation` (these eight only with `--resume`), `--jobs`, `--quiet` and `--ascii`,
  each written in full and once, its value in the next argument or after `=` and never starting with `-`.
  Anything else is refused before anything is created, moved or deleted, with exit code 2, `invalid_usage` and
  a `detail` that starts with `--skill:`: `--home`, `--json-out`, `--objective-file`, `--objective`, a video
  on the command line, `--gc`, `--force`, `--ignore-agent-limit`, `--debug`, the other request options (they
  go in the request), the parameters of manual use, an abbreviation, `--`. `--request` must be, by its real
  path, a regular file directly inside `<home>/requests` with a generated name (section 1), not a link;
  `--resume` takes only a run_id (`<YYYYMMDD-HHMMSS>-<slug>`), never `latest` or a path. Every other use works
  without `--skill`, and Claude Code then asks the person before running it.
- `check_environment.py --skill` accepts only `--json` and `--paths`, each once and in full. The four
  actions (`--install-agents`, `--apply-permissions`, `--install-transcription`, `--install-deepface`),
  `--home` and `--claude-home` are refused with exit code 2 (an error on stderr, no JSON), so an action is
  always a command of its own that Claude Code asks about. `--paths` exits 0; when the central folder
  cannot be used (section 7), `request` is null, `error` gives the reason, and the exit code is 1.
- What stays out of the skill's hands: the shell resolves `$(…)`, backquotes, variables and redirections
  (`>`, `>>`, `2>`) before Python starts, so the restricted mode never sees them, and a rule that ends in
  `*` matches them as plain text. Whether Claude Code asks about them inside a pre-approved command is up to
  Claude Code, not to the skill. `SKILL.md` never writes them: the paths and the objective go in the
  request file, which no shell reads.
- Subtitle rule: the `.vtt` has the same name as the video, in the same folder. `--vtt "<path>"` points to
  another one (only with 1 video); `--skip-missing` skips, in a folder, the videos without subtitles
  (without transcribing them). A video without subtitles is transcribed on the machine (below), except
  when its folder has a similar `.vtt` (`transcript.state: choice`) and the call gives no `num_speakers`
  for it: then `missing_vtt`, as before, so that the person chooses.
- `--resume` accepts only `--roles`, `--max-batches`, `--parallel`, `--analyst-effort`, `--curator-effort`,
  `--curator-model`, `--analyst-model` and `--curation`; an option not given keeps the value stored in the run
  (a run made before the models were options ran with `opus` and `sonnet`, and keeps them). Besides them, only the general
  `--home`, `--jobs`, `--ignore-agent-limit`, `--json-out`, `--ascii`, `--quiet` and `--debug`. Any other
  option, which a resume could only ignore (`--language`, `--range`, `--speakers`, `--sensitivity`,
  `--request`, a video, `--estimate`, `--force`…), is refused by name before anything is read: exit code 2,
  `invalid_usage`, `--resume does not accept --language: …`. The videos, the objective, the language and the
  range are the run's; for others, a new analysis, which reuses the cache. A run made by version 1.x (its
  `run.json` has a `schema` other than `va.run/2`) cannot be resumed: the resume stops before anything is
  changed, with exit code 2, `run_too_old` and the detail `run <run_id> was made by an earlier version of the
  skill (<schema>) and cannot be resumed; start a new analysis of the same videos: …`. With `latest` (outside
  the restricted mode), the most recent run is picked first, then checked the same way. - Manual use, outside
  the skill and without `--skill`: direct inputs (`<videos…> --objective-file <md> |
  --objective "…" [--run [NAME]]`; without an objective, it only warms the cache, without a run),
  `--gc [DAYS]` (default 30) and the parameters of [`parameters.md`](parameters.md); a path option may
  start with `~/`, also in quotes. General: `--home FOLDER` (default `VIDEO_ANALYSIS_HOME` or
  `~/video-analysis`), `--jobs N` (videos in parallel, default 2),
  `--force[=all|cues|frames|batches]` (redoes the stage and the following ones), `--ignore-agent-limit` (accepts more
  than 800 agents, but the Workflow refuses them anyway), `--recursive`, `--json-out FILE`, `--ascii`,
  `--quiet`, `--debug`. The request options also exist as command-line options (`--roles`, `--max-batches`,
  `--parallel`, `--analyst-effort`, `--curator-effort`, `--curator-model`, `--analyst-model`, `--curation`,
  `--language`, `--range`,
  `--speakers`, `--num-speakers`, `--whisper-model`, `--audio-language`, `--sensitivity`, `--ignore-region`,
  `--ignore-timeline`, `--webcam-timeline`). Full reference:
  `python prepare.py --help` and `docs/design-deterministic.md`, §2.
- Webcam timeline: before extracting the frames, `prepare.py` runs `scripts/webcam_mask.py` with the Python of
  the DeepFace environment (`VA_DEEPFACE_ENV` or `~/deepface-env`, created by the setup), one video at a time,
  and keeps the timeline in the video's cache. The skill's command line does not change, and nothing else
  needs a permission.
- Local transcription: before the webcam timeline and the extraction, `prepare.py` runs `scripts/transcribe.py`
  with the Python of the transcription environment (`VA_WHISPERX_ENV` or `~/whisperx-env`, created by the
  setup, step 6), one video at a time, and writes the `.vtt` next to the video (section 7). Without that
  environment, a video without subtitles is `missing_vtt`; with a broken one, exit code 3.

**Exit codes**, with the `error.code` of each one:

| exit code | meaning | `error.code` |
|---|---|---|
| `0` | ok (there may be `warnings`) | — |
| `2` | input | `invalid_usage`, `invalid_request`, `missing_objective`, `invalid_option`, `video_not_found`, `permission_denied`, `missing_vtt`, `run_not_found`, `inconsistent_run`, `run_too_old`, `run_too_large` |
| `3` | environment: a tool or library missing or older than the minimums (Python 3.10, ffmpeg 5.1, Pillow 9.1); `missing_dependency` also comes from a transcription environment that does not work, when a video has no subtitles, and from `webcam_timeline: on` without the DeepFace environment | `missing_ffmpeg`, `missing_dependency`, `workspace_not_writable`, `incomplete_install` |
| `4` | one video failed; the others come in the JSON | `video_failed` |
| `130` | interrupted; the completed stages stay in the cache | `interrupted` |
| `1` | internal error (a bug in `prepare.py`; traceback in the log, or on stderr with `--debug`) | `internal_error` |

A video with all three stages in the cache (cues, frames, batches) needs neither ffprobe nor ffmpeg, only
numpy and Pillow: their absence only matters when some video needs to be probed or extracted.

## 3. `prepare.py` stdout

One JSON line, the last one on stdout. It is also saved to `<run_dir>/prepare.json` and to `logs/`. The
stderr starts with `run_dir: …` and carries the progress; the run's `status.json` is updated every 5 s.
A refused `--resume` writes nothing into the run folder, neither `prepare.json` nor `status.json`: its
JSON is only in `logs/` (`json_path`), and a cache it rebuilt shows in `status.json` only once the resume
is accepted (section 4, **Resume**).

```json
{"ok": true, "mode": "prepare", "version": "2.0.0", "home": "C:/Users/<user>/video-analysis",
 "run_id": "20261006-153012-delivery-deadline",
 "run_dir": "C:/Users/<user>/video-analysis/runs/20261006-153012-delivery-deadline",
 "json_path": "C:/Users/<user>/video-analysis/runs/20261006-153012-delivery-deadline/prepare.json",
 "videos": [{"vid": "v1", "slug": "delivery-deadline", "title": "delivery_deadline", "duration_s": 441.3,
   "n_frames": 86, "n_batches": 4, "frames_per_min": 11.7, "n_cues": 98, "language": "en",
   "cache_hit": {"cues": false, "frames": false, "batches": false},
   "timing_s": {"frames": 26.4, "batches": 1.1}, "warnings": [],
   "webcam_timeline": {"state": "made", "scan": "full", "spans": 3,
     "path": "C:/Users/<user>/video-analysis/cache/<slug>-<fp8>/webcam-<h8>/timeline.json",
     "seconds": 253.2, "estimate_s": null, "detail": null},
   "transcript": {"state": "made", "phase": "asr", "model": "large-v3-turbo", "device": "cpu", "language": "en",
     "language_probability": 0.98, "speakers": "3", "speakers_found": 3, "diarized": true,
     "needs_speakers": false, "candidates": [], "sidecar": "C:/Users/<user>/Downloads/delivery_deadline.vtt",
     "path": "C:/Users/<user>/Downloads/delivery_deadline.vtt", "estimate_s": null, "seconds": 512.4,
     "detail": null},
   "…": "other fields of summary.json"}],
 "estimate": {"batches": 2, "agents": 4, "seconds": 28},
 "env": {"permissions_ok": true, "agents_current": false, "workflow_current": true},
 "script_path": "C:/Users/<user>/.claude/skills/video-analysis/workflow/video-analysis.js",
 "workflow_args": {"schema_version": 2, "…": "section 4"},
 "errors": [], "warnings": []}
```

Keys on success, in this order: `ok`, `mode`, `version`, `home`, `run_id`, `run_dir`, `json_path`,
`videos`, `estimate`, `env`, `script_path`, `workflow_args`, `errors`, `warnings`.

Error (exit code 1, 2, 3, 4 or 130): the same keys, with `ok: false` and `error` (`code`, `detail`) right
after `ok`; `workflow_args` comes as `null` and the fields that do not apply come empty (`videos: []`). The
exception is exit code 4 with some video ready, which brings usable `videos` and `workflow_args` (below).

```json
{"ok": false, "error": {"code": "missing_vtt", "detail": "…candidates in the folder and the suggested Rename-Item…"},
 "mode": "prepare", "…": "other fields of the envelope",
 "missing_vtt": [{"video": "C:/…/Weekly sync-20260415_101233-Meeting Recording.mp4",
   "candidates": ["C:/…/Weekly sync.vtt"], "suggestion": "Rename-Item -LiteralPath '…' -NewName '…'",
   "transcription": {"state": "absent", "detail": "no transcription environment at C:/Users/<user>/whisperx-env"}}]}
```

- Extra keys per error, after `warnings`: `missing_vtt` adds
  `missing_vtt: [{video, candidates, suggestion, transcription}]`. `suggestion` is a `Rename-Item` for
  PowerShell on Windows and an `mv -n` on macOS and Linux; `transcription` is `{state, detail}` of the transcription
  environment (`absent`, `unsupported`, or `ok` for a `choice` video without `num_speakers`), or null when
  it was not checked. `video_not_found` adds `inputs: […]`, the
  inputs not found (or, on macOS and Linux, the videos refused for a `\` in their path).
  `permission_denied` adds `folders: […]`, the folders that the system did not let the skill read (the
  `detail` names them and says what the person does about it; on macOS, the privacy permission of the
  app that runs Claude Code). In
  `video_failed`, `errors` (the usual key) lists `vid, slug, video, code,
  detail` per video.
- Exit code 4 in the prepare: `run.json`, `objective.md` and a usable `workflow_args` with the videos that
  succeeded are still written; `error.code` is `video_failed` and `errors` lists the ones that failed.
- `--gc` returns `"mode": "gc"` and the key `gc`: `days`; `removed` (`[{key, bytes, last_used}]`, the folders
  deleted); `kept` (how many were used within `days`); `skipped` (`[{key, reason}]`, a folder in use: one of
  its locks has a heartbeat); `failed` (`[{key, bytes, last_used}]`, a folder that could not be moved or
  deleted, a file in use on Windows; each is also in `errors` with the code `gc_failed`); `foreign` (the
  folders of `cache/` not named like a video's cache, `<slug>-<8 hex digits>`: never touched);
  `freed_bytes`, `freed_mb`; `unfinished_runs` (`[{run_id, run_dir, keys}]`, the runs with a
  `final.md` still missing that use a deleted folder, `keys`: their `--resume` rebuilds it; a run of 1.x,
which a resume refuses, is never listed). A
  `foreign` folder and an unfinished run each give a warning.

| field | use by the main agent |
|---|---|
| `ok`, `error.code`, `error.detail` | the error in one sentence |
| `estimate.seconds` | with `--estimate`, the estimate of the extraction, local transcriptions and webcam timelines to make included: above 400 s, or with a transcription to make, the prepare runs in the background. In the prepare and the resume, the time it took |
| `videos[].transcript` | where the video's subtitles come from (not on `--resume`). `state`: `file` (the `.vtt` of the same name; `path`, the other fields null), `pending` (only with `--estimate`: it will be transcribed; `phase` `asr`, the whole transcription, or `diar`, only the speakers; `estimate_s`), `choice` (only with `--estimate`: no `.vtt` of the same name, a similar one in `candidates`, and no `num_speakers`: the prepare stops with `missing_vtt`), `cached` (transcribed before: only rendered) or `made` (transcribed now; `seconds`). `model`, `device` (where Whisper runs: `cpu`, `cuda`, or `mlx`, the GPU of a Mac with Apple silicon; `pending` with `phase` `diar`, the same, or, on a Mac, `cpu` when the Apple GPU failed that video's alignment or crashed under its speakers (`mps_refused` in `stage.json`: its speakers then run on the CPU); once transcribed (`made`, `cached`), where it ran, as `stage.json` says: `cpu` when MLX did not run, and the video's `warnings` say why, in every run that renders it; in the result, null for a video without an audio track), `language` (`auto` in the estimate; the detected one after), `language_probability`, `speakers` (the count asked for: `3`, `2-4`, `4+`, `auto`, `1`), `speakers_found` (null without speaker separation), `diarized`, `needs_speakers` (it will separate the speakers and no count was given: step 4 of `SKILL.md` asks), `sidecar` (the `.vtt` written next to the video by this run, or null), `path` (the subtitles used), `detail` (a limit known in advance, such as the missing Hugging Face token) |
| `videos[].webcam_timeline` | the webcam timeline of the video (not on `--resume`): `state` is `pending` (only with `--estimate`: it will be made; `estimate_s` assumes a face, so probe and full scan), `made` (now; `seconds`), `cached`, `given` (the request has an `ignore_timeline` file for the video, even one without spans), `off`, `unavailable` (`auto` without a working DeepFace environment; `detail` says why) or `failed` (`detail`; the frames were extracted without it, with a warning). `scan`: `probe` (the probe covered the video and saw no face: an empty timeline) or `full`. `spans` counts the spans the frames use (`given`, `cached`, `made`), null otherwise; `path` is the `timeline.json` in the cache |
| `estimate.batches`, `estimate.agents` | above 80 agents, confirm with the user |
| `env.permissions_ok` | `false`: warn and offer the setup |
| `env.agents_current` | the copies in `~/.claude/agents/` are identical to the skill's; if not, `roles: agents` becomes `inline`, with a warning |
| `env.workflow_current` | `~/.claude/workflows/video-analysis.js` is identical to the skill's script (the same Claude Code folder the verifier checks: `VA_CLAUDE_HOME`, `CLAUDE_CONFIG_DIR` or `~/.claude`): the Workflow is called by name. If not, missing or of another version: inline script and a setup suggestion (step 6 of `SKILL.md`) |
| `warnings`, `videos[].warnings` | high density (with a suggested region to ignore), camera-like segment, short or offset subtitles, a video track that ends before its file, a file still being recorded; for a transcribed video, `speakers not separated: …` (no token, no access to pyannote, or a failure), `language detected with low confidence`, `number of speakers not given`, `the video has no audio track`, `transcribed on the CPU, not on the Apple GPU: …` (MLX did not run), `transcribe.py crashed (…) with … on …: run again on the CPU`, `word alignment skipped (…)` (no alignment model for the language, or the alignment failed: the cues keep the segments' times) and the subtitles the skill could not write next to the video |
| `workflow_args` | goes to the Workflow in `args`, as a JSON object and unedited |
| `script_path` | the skill's script, only for the inline Workflow (step 6 of `SKILL.md`): read and passed in `script`, unedited. In `scriptPath` the tool refuses it; with `env.workflow_current: true`, the normal case is `name: "video-analysis"`, the workflow saved by the setup |

- `estimate.agents` = Σ per video (batches to analyse + 2, or + 1 on a resume with a ledger, which has
  no INIT; with `curation: batches`, 2 × batches + 1; a video already finished, with `final_exists`,
  counts 0) + 1 if there is more than one video (the CROSS, counted even with `combined_exists`). On a
  resume, the batches to analyse are those of `todo_batches`. First attempts only: an agent that falls
  short gets a second one, outside the count (the Workflow keeps room for the final reports, section 6).
- With `--estimate`, the envelope is the same, with `"mode": "estimate"`: ffprobe only, so `estimate.seconds`
  is the estimate of the extraction and the batch fields may come null with a cold cache.
- With `--speaker-shots [v1,v3]` (the form's `Not sure`, step 4 of `SKILL.md`), `"mode": "speaker_shots"`:
  like `--estimate`, it does not consume the request and creates no run; it only takes 12 screenshots spread
  over each video (or over the vids given; another vid is `invalid_option`), in seconds. `videos[]` has `vid`,
  `slug`, `title`, `video_path`, `duration_s`, `duration` (`hh:mm:ss`) and `shots`: `{dir, paths, times, size,
  cached}`, the JPEGs at 1568 px on the longer side, for the agent of [`speaker-count.md`](speaker-count.md);
  `estimate` and `workflow_args` are null. A video whose screenshots failed goes to `errors` (exit code 4).

## 4. `workflow_args` v2

```json
{
  "schema_version": 2,
  "run_id": "20261006-153012-delivery-deadline",
  "run_dir": "C:/Users/<user>/video-analysis/runs/20261006-153012-delivery-deadline",
  "objective_path": "C:/Users/<user>/video-analysis/runs/20261006-153012-delivery-deadline/objective.md",
  "roles_dir": "C:/Users/<user>/video-analysis/roles",
  "roles_mode": "inline",
  "language": "en",
  "options": {"max_batches": 2, "max_parallel_videos": 3, "analyst_effort": "high", "curator_effort": "high",
              "curator_model": "opus", "analyst_model": "sonnet", "curation": "plan"},
  "combined_exists": false,
  "videos": [{
    "slug": "delivery-deadline",
    "title": "delivery_deadline",
    "duration": "00:07:21",
    "n_frames": 86,
    "batches_dir": "C:/Users/<user>/video-analysis/cache/delivery-deadline-1a2b3c4d/batches-5e6f7a8b",
    "out_dir": "C:/Users/<user>/video-analysis/runs/20261006-153012-delivery-deadline/v1",
    "batch_images": [20, 19, 21, 22],
    "start_batch": 1,
    "ledger_exists": false,
    "start_prompt_exists": false,
    "final_exists": false,
    "todo_batches": [1, 2],
    "earlier_partial": []
  }]
}
```

| field | meaning |
|---|---|
| `run_id` | `YYYYMMDD-HHMMSS-<slug>` |
| `objective_path` | the run's `objective.md`: `# Objective (verbatim)`, `# Options`, `# Videos`. An objective with a line that reads as a top-level heading (`# Options`, `# Videos`, `# Objective`, or text underlined with `=`) comes inside a `~~~` fence, longer than any run of `~` in it; the fence lines are not part of the objective. A resume writes its options (`roles`, `max_batches`, `parallel`, `analyst_effort`, `curator_effort`, `curator_model`, `analyst_model`, `curation`) in `# Options` again when they change |
| `roles_dir` | `<central folder>/roles`, a copy of `agents/*.md` renewed on every run (read in inline mode) |
| `roles_mode` | `agents` or `inline`, already demoted if the installed copies differ |
| `language` | language of the reports |
| `options.max_batches` | `null` or `0` = all; N = only batches 1–N (test mode) |
| `options.max_parallel_videos` | 1 to 6, default 3; the batches of a video are always in series |
| `options.analyst_effort`, `options.curator_effort` | default `high`; `analyst_effort` applies to every analyst call, `curator_effort` to every curator call (INIT, NEXT, FINAL, CROSS) |
| `options.curator_model`, `options.analyst_model` | `opus`, `sonnet`, `haiku` or `fable`; optional, default (and when missing, as in a run of an earlier version) `opus` and `sonnet`. Passed on every call in both roles modes, so they prevail over the agents' frontmatter |
| `options.curation` | `plan` (default, and when missing): INIT, analysts and FINAL; `batches`: also the NEXT before each batch after the 1st |
| `combined_exists` | the combined `final.md` already exists: the CROSS does not run |
| `videos[].slug` | short ASCII, unique in the run (a duplicate gets `-2`) |
| `videos[].duration`, `n_frames` | `hh:mm:ss`; unique frames of the video or of the segment |
| `videos[].batches_dir` | the cache's `batches-<h8>` folder (read-only for the agents) |
| `videos[].out_dir` | `<run_dir>/v<N>`, with `v<N>` = the video's `vid` in the `prepare.py` JSON, numbered in the order of the inputs (folder and wildcard by name; without the ones skipped by `--skip-missing`). A video that fails in the prepare (exit code 4) gets no folder and does not renumber the others: the run may have `v1` and `v3`, or only `v2`. The name does not repeat the run's slug: with `<run_id>/<slug>`, the analyst would join the two and write outside |
| `videos[].batch_images` | images to open in each batch; a revisit within the same batch does not count. The length of the list is the total number of batches |
| `videos[].start_batch` | first batch, up to the last of this run, without a report: the first of `todo_batches` (last + 1 when none is left) |
| `videos[].ledger_exists` | `ledger.md` exists |
| `videos[].start_prompt_exists` | `prompts/batch_{start}.md` exists |
| `videos[].final_exists` | `final.md` exists and no batch is left: the video is skipped (`skipped`) |
| `videos[].todo_batches` | the batches this run analyses, in increasing order, and only those: all of them up to the last of this run, or, on a resume with a ledger, those without a report (**Resume**, below) |
| `videos[].earlier_partial` | batches an earlier run saw only in part: their report ends with `Coverage: partial (…)`. The Workflow counts them as `partial`, lists them to the FINAL and ends the video `partial` |

**Validation in the Workflow.** Required: `schema_version: 2`, `run_id`, `run_dir`, `objective_path`,
`roles_dir`, `language` and, per video, `slug` (no repeats), `title`, `batches_dir`, `out_dir` and
`batch_images` (non-empty list of positive integers). Optional, if present, with the right type:
`roles_mode`, `combined_exists`, `options.*`, `start_batch`, `ledger_exists`, `start_prompt_exists`,
`final_exists`, `todo_batches` and `earlier_partial` (lists of increasing positive integers; without
`todo_batches`, a video with a ledger runs from `start_batch` to its last batch). The script replaces `\`
with `/` in the paths and caps `max_parallel_videos` at 6. If the
validation fails: `invalid workflow_args (<fields>): run prepare.py and pass workflow_args as a JSON object,
without editing`. Args of
another `schema_version` are refused the same way, and so are the args of 2.0 by a workflow saved by 1.x:
after an update, the setup (`--install-agents`) saves the new workflow.

**Derived paths** (the same as the script's; `NNN` = batch with 3 digits):

| path | content |
|---|---|
| `{batches_dir}/batch_NNN.md` | timeline of the batch: frames, intervals, image paths, speech |
| `{batches_dir}/sheet_NNN.jpg` | contact sheet with the batch's thumbnails (curator only) |
| `{batches_dir}/overview.jpg` | one thumbnail per batch |
| `{batches_dir}/transcript.md` | transcript in paragraphs per speaker (the curator reads it in the INIT) |
| `{batches_dir}/summary.json` | counts and interval of each batch |
| `{out_dir}/ledger.md` | curated context of the video |
| `{out_dir}/prompts/batch_NNN.md` | curator prompt for the batch |
| `{out_dir}/reports/batch_NNN.md` | analyst's report |
| `{out_dir}/final.md` | final report of the video |
| `{run_dir}/final.md` | combined report (2+ videos) |
| `{roles_dir}/video-analysis-curator.md`, `{roles_dir}/video-analysis-analyst.md` | roles, in inline mode |

No file written by an agent is named `report.md`, `summary.md`, `findings.md` or `analysis.md`, nor any
name that ends in them: Claude Code blocks subagents from writing those names ("Subagents should return
findings as text…"). That is why the final report is `final.md`.

**`batch_NNN.md`** (generated by `scripts/va/render.py`; its labels are in English whatever the language
of the subtitles, and a revisit's image line ends with ` (revisit of Fxxxx)`):

```text
# Batch B004 of 11 · F0055–F0072 · 00:08:55.0–00:10:46.0
Video: <title> · 00:25:02.8 · 1568×882
Speakers: S1 = SPEAKER_03 · S3 = SPEAKER_00
Contact sheet: C:/Users/<user>/video-analysis/cache/<slug>-<fp8>/batches-<h8>/sheet_004.jpg
Previous: B003 (…) · Next: B005 (…)
Reading: a frame holds from start to end; img = image instant; …

### F0055 · 00:08:55.0–00:08:59.0 · img 00:08:55.5
C:/Users/<user>/video-analysis/cache/<slug>-<fp8>/frames-<h8>/F0055_000855.jpg
Masked: x 25–41% · y 53–62% · 00:08:56.0–00:08:59.0 · highlight only
- C0141 00:08:55.2–00:08:58.9 S1: <the full cue, the 1st time in the batch>

### F0056 · 00:08:59.0–00:09:05.5 · img 00:08:59.0 · = F0054
C:/Users/<user>/video-analysis/cache/<slug>-<fp8>/frames-<h8>/F0054_000851.jpg (revisit of F0054)
- ↳ C0141

### F0057 · 00:09:05.5–00:09:10.0 · img 00:09:06.0 · motion · = F0055 (same screen, above)
- (no speech)
```

- **Image line:** only the absolute path, with `/`, of a JPEG; on a revisit of a frame from an earlier
  batch (header ending in `· = Fxxxx`), followed by exactly ` (revisit of Fxxxx)`, which is not part of the
  path. A revisit of a frame of the same batch (`· = Fxxxx (same screen, above)`) has no image line.
  The same path never appears twice in a batch. `batch_images[n-1]` = number of image lines.
- **`Masked:`** (only where there is one; one line per region) comes after the image line, or after the header
  of a revisit without one, and before the speech. It is a region that kept changing and was left out of the
  comparison between frames, usually a text that someone was selecting: `x` and `y` in % of the image, from the
  left and from the top, then the first and the last moment, within the frame, that were noted. `highlight
  only`: what was noted is the text of the image on another background, each time for the settling time at
  least (a selection made and taken away within a second is not noted; a hover effect that rests on the text
  for longer is, as a selection is). `text changed`: for part of that time, the settling time at least, the
  region also showed text that neither the image, nor an earlier one, nor the
  image of the next frame shows: someone was typing, or the text kept changing. A later image can still show
  it. The time in which a frame added by the union has its image up is taken out of such a line. Only
  moments at which the rest of the screen was as in the image are noted. While the screen around the region is
  changing, nothing is noted: that change gets a frame of its own, which shows the region too, or goes back, and
  the line then runs
  on across it. A text that is back at a version that an earlier image shows is not noted either (the name
  under a tile, an edit undone): it gives no line, and a line can run on across it. A line never reaches beyond
  its frame: it stops where the next frame starts. There is no line for a webcam, a speaking ring (of one or two
  lines) or a photo that takes the place of a text, and as a rule none for an icon or a clock (icons that
  change evenly under the pointer and stay so for more than a second can get a `highlight only` line:
  [`parameters.md`](parameters.md), "Known limits"). It is not an image line and
  does not
  count in `batch_images`; the `Reading:` line explains it only in a batch that has one. It comes from
  `masked_blocks`, the last key of `frames.json`: `[{frame, start, end, bbox, observed}]`, in seconds of the
  video, `bbox` `[x, y, w, h]` as fractions of the frame, `observed` `highlight` or `content`. A `frames.json`
  from before `dedup-1.3` does not have the key. With the union (next item) they are the entries of the first
  run, cut where the frames of the final list begin and end; a piece that such a cut leaves and that is not longer
  than the settling time is dropped.
- **The union in `frames.json`** (since `dedup-1.4`; `params.union`, on by default). The list of frames is that of
  two runs of the engine over the same samples: the run as configured (the first run) and the **plain** run, the
  same parameters with the comparison of masked text off ([`parameters.md`](parameters.md), "How a frame becomes
  unique", item 10). A frame that the merge added from the plain run has `"origin": "plain"`, the only value of
  that key; a frame of the first run does not have the key. `origin` appears only when `params.union` is true,
  and never with `params.block_compare` false or `params.hot_mode` `off`: the engine then runs once. A
  `frames.json` from before `dedup-1.4` has neither `origin` nor `params.union`, and was made without the union.
  - `kind` `first` is the first frame of the list, and only that one, whichever run it comes from; its `change`
    is that of a first frame, the whole screen. When it comes from the plain run, the frame with which the first
    run began is `settled` and keeps a `change` of the whole screen.
  - `change` (`frac`, `bbox`, `blobs`) and `hot_frac` are the values of the run that kept the frame, against the
    previous frame **of that run**. For an added frame, and for the frame right after an added one, that may not
    be the frame before it on the list.
  - An added frame can be a revisit (`same_as`), with no image of its own: as a rule, the return from an added state.
    With `--no-revisit` it has its own image, as every frame then has.
  - `hot_segments` and the warning about camera-like segments are those of the first run; the ids, the density and
    the suggested regions are those of the final list.
  - The batches do not show the origin: an added frame is written as any other.
  - `samples.csv`, next to it, has one row per sample as the first run saw it. Its `frame` is the frame of
    the final list; its `event` has `plain_<kind>` at a frame added from the plain run (its kind there) and
    `union_drop` at a revisit that gave way to an added image.
- **`Speakers:`** lists only who speaks in the batch. **`Contact sheet:`** is the curator's contact
  sheet; the analyst does not open it and it never counts as an image.
- **`Video:`** starts with the title: the video's file name without the extension,
  on one line. A control character or a line break in the name (legal on macOS and Linux) becomes a space,
  so the name never starts a line of its own; the same title is in `videos[].title`, in `transcript.md`
  and in `objective.md`.
- Cues: `≈` = approximate time; `(cont.)` = began before the batch; `↳ C0141` = already printed above;
  `- (no speech)`. `tests/check_run.py` checks this format (`batch.format`).

**Ledger.** The second line starts with `Integrated through batch: NNN of BBB` (`000` after the INIT). A
batch that failed also counts as integrated, recorded as a gap. It is this header that makes each step of
the curator idempotent on resume.

**Resume** (`--resume`, DL-11 semantics of the agentic design). It first checks everything: the version of
the run (`run.json` `schema` `va.run/2`, or `run_too_old`), its options and their values, the cache (rebuilt
when it is missing), the size (`run_too_large`) and the `workflow_args` it builds. Only then does it change
the run folder, as below; a refused resume leaves every file of the folder as it was, so a later resume
finds the run as before.

Nothing finished is redone: with `ledger.md`, `todo_batches` lists only the batches, up to the last of
this run, without a report, and the Workflow analyses those alone. A batch has a report when
`reports/batch_NNN.md` is not empty and its last non-empty line is the analyst's coverage line,
`Coverage: full` or `Coverage: partial (<reason>)` (in English whatever the language of the reports; case and
Markdown marks around it do not matter); with `partial`, the batch goes to `earlier_partial`. A report
without that line was not finished and runs again (the run's log says so). `run.json` keeps each
resume's `todo_batches` in `resumes`.

- without `ledger.md`: `prompts/` and `reports/` go to `_discarded/`, `start_batch` = 1 and
  `todo_batches` = every batch of the run;
- with `final.md` and pending work: it becomes `final.previous.md`; the same holds for the
  combined `final.md` when some video is going to run;
- `range` (`--range`): batches numbered 001… within the segment, with the frame ids of the whole video.
- `objective.md`: when one of the eight options a resume takes changes, its line in `# Options` is written
  again; the objective, the other options and the videos stay byte for byte.

| ledger | `start_batch` | `start_prompt_exists` | what the Workflow does |
|---|---|---|---|
| no | — | — | INIT, then from batch 1 |
| yes | k | yes | analyst of batch k directly |
| yes | k | no | `batches`: NEXT k ("check Integrated through"), then analyst k; `plan`: the contingency analyst k |
| yes | last + 1 | — | only the FINAL |

After batch k, the Workflow goes to the next batch of `todo_batches`, skipping those with a report. With
`batches`, the NEXT of a batch that comes after skipped ones is told to check `Integrated through` against the
reports up to the batch before it, and integrates the redone batch in the place of its gap (curator role,
MODE NEXT); with `plan`, each one is a contingency analyst. `final_exists: true` skips the video.

## 5. Schemas of the agents' returns

Each agent returns the object through the StructuredOutput tool. Without it (procedure
[`without-workflow.md`](without-workflow.md)), it replies with a single JSON line with the same fields. Only the
types `type`, `enum`, `items`, `required` and `description` are used.

```js
const STR = { type: 'string' }, STRS = { type: 'array', items: { type: 'string' } }
const S_INIT = { type: 'object', required: ['status', 'ledger_path', 'prompt_path', 'video_type', 'focus'], properties: {
  status: { type: 'string', enum: ['ok', 'failed'] }, ledger_path: STR, prompt_path: STR,
  video_type: { type: 'string', enum: ['screen', 'meeting', 'slides', 'mixed', 'other'] },
  focus: { type: 'string', description: 'focus of batch 1, 1 sentence' }, warnings: STRS } }
const S_NEXT = { type: 'object', required: ['status', 'integrated_through', 'coverage', 'prompt_path', 'focus'], properties: {
  status: { type: 'string', enum: ['ok', 'failed'] },
  integrated_through: { type: 'integer', description: 'last batch whose report is integrated into the ledger' },
  coverage: { type: 'array', description: 'one item per report integrated in this call', items: { type: 'object', required: ['batch', 'state'],
    properties: { batch: { type: 'integer' }, state: { type: 'string', enum: ['complete', 'incomplete', 'missing'] } } } },
  prompt_path: STR, focus: { type: 'string', description: 'focus of the prepared batch, 1 sentence' },
  carried: { type: 'string', description: 'what was carried forward, ≤ 25 words' }, warnings: STRS } }
const S_ANALYST = { type: 'object', required: ['status', 'report_path', 'frames_seen', 'frames_missing', 'notable'], properties: {
  status: { type: 'string', enum: ['ok', 'partial', 'failed'] }, report_path: STR,
  frames_seen: { type: 'integer', description: 'images of the batch opened with Read, adding the previous attempt if this is the second' },
  frames_missing: { type: 'array', items: { type: 'string' }, description: 'ids of the frames of the batch whose image no attempt opened' },
  notable: { type: 'string', description: 'the most relevant point for the objective in this batch, ≤ 2 sentences, no sensitive data' }, warnings: STRS } }
const S_FINAL = { type: 'object', required: ['status', 'report_path', 'answered', 'summary'], properties: {
  status: { type: 'string', enum: ['ok', 'partial', 'failed'] }, report_path: STR,
  answered: { type: 'string', enum: ['yes', 'partly', 'no'] },
  summary: { type: 'string', description: 'direct answer to the objective, ≤ 120 words (on failure: the reason)' }, gaps: STRS } }
```

| agent | fields | valid when |
|---|---|---|
| INIT (curator) | `status, ledger_path, prompt_path, video_type, focus`, `warnings?` | `status: ok` |
| NEXT (curator) | `status, integrated_through, coverage[{batch, state}], prompt_path, focus`, `carried?`, `warnings?` | `status: ok` |
| analyst | `status ok\|partial\|failed, report_path, frames_seen, frames_missing[], notable`, `warnings?` | `status` ≠ `failed`, `report_path` = the requested path (tolerating `\`, `//`, spaces at the ends and upper case), `frames_seen` ≥ `batch_images[n-1]` and `frames_missing` empty |
| FINAL and CROSS (curator) | `status, report_path, answered, summary` (≤ 120 words), `gaps?` | `status` ≠ `failed` |

- `frames_seen` and `frames_missing` count **images** of the batch (the path lines of `batch_NNN.md`).
  Reference frames requested by the curator are extras and do not count.
- On the analyst's second attempt (a completion), `frames_seen` adds up the images seen in both attempts,
  and `frames_missing` lists only the ones neither attempt opened.
- A `report_path` other than the requested path never counts: the second attempt receives both paths and
  writes to the requested one; wrong again, the batch is `failed`, with the warning
  `batch N: report written to the wrong path (<path>)`, and the FINAL lists it under `Failed`; with
  `curation: batches`, the following NEXT also receives it, as FAILED.
- `coverage` is the curator's audit: does the report's table cover all the ids of the batch? `incomplete`
  demotes the batch to `partial`; `missing`, to `failed`.
- The S_FINAL has no `warnings`: on failure, the reason goes in the `summary`. In the others, it goes in
  `warnings`. The Workflow repeats that reason (up to 160 characters) in the video's warning, in parentheses.

## 6. Workflow return

```json
{
  "run_id": "20261006-153012-delivery-deadline",
  "run_dir": "C:/Users/<user>/video-analysis/runs/20261006-153012-delivery-deadline",
  "roles_mode": "inline",
  "agents": 4,
  "videos": [{
    "slug": "delivery-deadline",
    "title": "delivery_deadline",
    "status": "partial",
    "report_path": "C:/Users/<user>/video-analysis/runs/20261006-153012-delivery-deadline/v1/final.md",
    "answered": "partly",
    "summary": "…direct answer to the objective, ≤ 120 words…",
    "batches": {"total": 4, "planned": 2, "from": 1, "ok": 2, "partial": [], "failed": []},
    "frames": "39/39",
    "warnings": []
  }],
  "combined": null
}
```

- `videos[].status`: `ok` · `partial` (a partial or failed batch, also one of `earlier_partial`, FINAL
  `partial`, or test mode with `planned` < `total`) · `failed` (video interrupted; the files stay for
  `resume`) · `skipped` (already finished).
- `batches`: `ok` is a count; `partial` and `failed` are lists of batches, in increasing order (`partial`
  includes the `earlier_partial` of a resume); `from` is the starting batch (> 1 on a resume; greater than
  `planned` when only the FINAL was missing); `planned` is the last batch of this run (smaller only if the
  token budget ran out or the agent cap came close). `batches` is `null` for a video not run. `frames`:
  images seen/expected in this run (`null` without a new batch or in `skipped`). `warnings`: up to 6; with
  more, the first 4, `+N warnings omitted` and the last one (in a `failed` video, the reason for the
  interruption).
- `combined`: `null` (one video, fewer than 2 reports, or a combined report that already exists),
  `{report_path, answered, summary}`, `{error: "synthesis failed twice (reason)"}`, or
  `{error: "synthesis failed: <error>"}` when the agent call itself failed.
- Agent cap: the Workflow tool runs at most 1000 agents per run, and the estimate counts first attempts
  only. So the INIT, the NEXT and the analysts, second attempts included, run only while the run has made
  fewer than 1000 − (2 × videos still without their final report + 2) calls: past that, a video stops before its
  next batch, with the warning `agent cap close (1000 per run): stopped before batch N, to leave room for
  the final reports` (`partial` coverage), and its FINAL and the CROSS still run. `/video-analysis resume`
  continues from there.
- `agents`: agent calls made in this run. The return does not count tokens: the Workflow's
  `budget.spent()` adds up the whole session, not the run (in a 5-agent run, it came to 2.77 M).

## 7. Central folder

```
~/video-analysis/                       (or the folder in VIDEO_ANALYSIS_HOME, or --home; on Windows, ~ is C:\Users\<user>)
  cache/<slug>-<fp8>/                   source.json, probe.json, last_used, .lock, .transcript.lock, transcript-export.json
    cues-<h8>/                          cues.json, stage.json
    frames-<h8>/                        F0001_hhmmss.jpg…, frames.json, samples.csv, ffmpeg_a.log, ffmpeg_b.log, stage.json
    batches-<h8>/                       batch_NNN.md/.json, sheet_NNN.jpg, overview.jpg, transcript.md,
                                        summary.json, timeline.json, batches.json, stage.json
    webcam-<h8>/                        timeline.json (webcam_mask.py --timeline), webcam_mask.log, stage.json
    transcript-<a8>/                    asr.json, stage.json, transcribe.log, partial/ (language.json, chunk_NNN.json,
                                        gpu.json), diar-<d8>.json, <d8>-r3.vtt
    shots-<h8>/                         shot_NN_hhmmss.jpg (12, for the speaker count of --speaker-shots), stage.json
  runs/<YYYYMMDD-HHMMSS>-<slug>/        request.md, objective.md, run.json, prepare.json, status.json, final.md (combined)
    v<N>/                               ledger.md, final.md, prompts/batch_NNN.md, reports/batch_NNN.md,
                                        subtitles.vtt (a copy of the subtitles the skill transcribed, made or reused by this run)
  requests/                             request-<UTC stamp>-<6 hex>.md (one per analysis, temporary), <name>.error.md
  roles/                                copy of the roles for inline mode
  logs/  debug/  tmp/
```

- The central folder is never the root of a disk, the user folder or a folder above it, a hidden folder
  directly inside the user folder (`~/.ssh`, `~/.aws`, `~/.config`…; on Windows also `AppData`) or
  `~/Library`, or a folder under one of these, the skill's folder or Claude Code's folder (the one of
  `claude_home`, and the one in `CLAUDE_CONFIG_DIR`), a folder inside them or above them, nor, on macOS and
  Linux, a path with a `\` in a folder name. Their real paths count, so a link to one is refused too.
  `prepare.py` refuses it in every mode, before creating anything (exit code 3, `workspace_not_writable`,
  `the central folder cannot be used: …`), and `check_environment.py` gives `central-folder` and
  `permissions` as `[MISSING]`, with no permission rule written or suggested.
- `request.md` in the run: the request as it was read; `run.json` points to it under `request`. Nothing
  reads it again; the resume uses only `run.json`, whose `schema` is `va.run/2` (a run of 1.x, with another
  `schema`, is refused: `run_too_old`).
- `v<N>`: the video's `vid` (`v1`, `v2`…, in the order of the inputs). A video that fails in the prepare
  gets no folder and does not renumber the others (`videos[].out_dir`, section 4).
- `<fp8>` comes from the path, the size and the date of the video: a moved, renamed or edited video is
  extracted again.
- Each cache stage has its own key (`<h8>`): changing the batching does not re-extract frames; changing the
  subtitles or the speakers does not re-extract frames; changing the sensitivity or the ignored region
  re-extracts frames and redoes the batches.
- `webcam-<h8>`: the key comes from the video's `<slug>-<fp8>`, the version of the webcam timeline, the
  `yunet_score_threshold` variable, when it is set, and the detector the setup installs (the deepface
  version and the YuNet weights' SHA-256, the only ones `prepare.py` runs). `timeline.json` has `"scan": "probe"` (the probe covered
  the video, `"complete": true` in its `probe`, and saw no face: empty) or `"full"`; `on` makes a `probe` one
  again with the full scan, and a `probe` one without `complete` is not used. Its spans go into the frames
  key, like an `ignore_timeline` file.
- `transcript-<a8>`: the local transcription. `a8` comes from the video's `<slug>-<fp8>`, the Whisper model,
  the requested language (`auto` or the code) and the whisperx version: the speakers are not in it, so
  another `num_speakers` redoes only `diar-<d8>.json` (`d8` = the count, the mode, `pyannote`, `single` or
  `none`, and the pyannote model), not the speech (on a CPU, the speakers take about 40% of the whole).
  When it replaces the `.vtt` the skill wrote, the model and the language the call does not give come from
  that `.vtt`'s `NOTE`, so another count (or a token added later) keeps the same `a8`.
  `partial/` keeps the blocks of ~10 min
  of an interrupted transcription, which the next run resumes; `stage.json` is written last. A
  `diar-<d8>.json` that failed for lack of a token or of access does not count as done: a later run tries it
  again. One that failed for another reason (the network, a proxy, out of memory) is tried again when the
  call gives `num_speakers`; a call without it keeps the subtitles without speakers, with no new pass of
  pyannote. `<d8>-r3.vtt` is the rendered subtitles (WhisperX style: a `Language:` header, a `NOTE` saying how
  they were made, and `SPEAKER_xx: text` cues, with the `&`, `<` and `>` of the text as `&amp;`, `&lt;` and
  `&gt;`); `r3` is the revision of that rendering, which the `NOTE` keeps as `render`.
  Where it ran is a record, not part of the key: the same `a8` on every device, so a transcript made on a
  Mac's GPU serves the CPU too, and back. `stage.json` (from `asr.json`) has `device` (`cpu`, `cuda` or
  `mlx`) and `compute_type`; with MLX, also `engine` (`mlx-whisper`), `engine_version` and `gpu` (the chip),
  and the `NOTE` names MLX Whisper (its `mlx_whisper` key, absent otherwise); `align_device` (`cpu`, `cuda`
  or `mps`) when the words were timed; `asr.json` (and `stage.json`) also has `mps_refused: true` when the Apple
  GPU (MPS) failed the alignment or gave it unlike the CPU, and the speakers of that video then run on the CPU
  too (on a Mac: a machine without MPS runs them on its own device). `diar-<d8>.json` has `device`, where the speakers were separated. A block of `partial/` is reused only by
  the engine that decoded it (MLX writes `engine` in its header). `partial/gpu.json` exists while a part of
  `transcribe.py` runs on a GPU (`{"part": "whisper" | "torch", "device"}`; removed before that part goes on to
  the CPU, and at any end the process reaches by itself, so that only a crash, a kill or the end of prepare.py
  under `--watch-stdin` leaves it, until the next run, which deletes it first): after a crash that killed the process with it (a signal such as `SIGABRT`; on Windows a crash
  code such as `0xC0000005`, or the exit 3 of `abort()`, which faulthandler's dump comes with), the video is transcribed again at once with
  `--after-crash PART:DEVICE:CRASH` (`whisper`: every part on the CPU, Whisper from its blocks after CUDA and
  from the start after MLX; `torch`: the alignment and the speakers, from Whisper's blocks), each part once.
  The crash's warning goes into the `warnings` of `asr.json` (shown again whenever the subtitles are
  rendered), a crash on `mps` also sets `mps_refused`, and `stage.json` is written again from `asr.json` (also
  when the run on the CPU fails in turn, once Whisper's `asr.json` is complete).
- The subtitles next to the video, `<name of the video>.vtt`, are created only when absent, and whole: the
  bytes go to a temporary file in the same folder (`.<name of the video>.vtt.<random>.tmp`), which takes the
  name only once complete and never over a file, so a full disk or an interrupted run leaves no cut `.vtt`
  that later runs would take for the person's. On macOS and Linux, a drive without hard links (exFAT, FAT,
  some network shares) gets the file written in place instead, removed when the write fails or is stopped
  with Ctrl+C.
  Their `NOTE` carries `content_sha1`, the SHA-1 of the whole file with that line written without it, and
  `transcript-export.json` their path and SHA-1 (it goes with the folder on `--gc`; the `NOTE`'s hash
  alone decides, so the subtitles stay the skill's after `--gc`): subtitles the skill wrote and nobody edited are
  replaced when a call asks for other transcription settings, when they came out without speakers for
  lack of a token and the token is there now, or when they came out without speakers and a call with a token
  gives `num_speakers` again. Those of another revision of the rendering (the `render` of the `NOTE`) are
  rendered again from the transcript in the cache and replaced, with nothing transcribed, and stay as they
  are when it is no longer there. Any other file is never touched (subtitles the skill made and the person
  edited are kept, and a call with transcription settings for them warns that it ignores them). A folder that refuses the
  write, or a full disk, is a warning, and the subtitles in the cache are used (the next run writes them next
  to the video). `.transcript.lock` keeps two `prepare.py`
  from transcribing the same video (the second waits up to 6 h). A transcription refreshes `last_used`, and
  `--gc` takes both `.lock` and `.transcript.lock` without waiting before it deletes a folder, and skips the
  folder (`skipped`) when one had a heartbeat in the last 10 min: a transcription, a webcam timeline or an
  extraction under way. A lock left by a process of the same machine that has ended is taken at once,
  without the 10 min. A process whose lock was taken meanwhile (the computer slept longer than 10 min)
  stops renewing it and publishes nothing: a transcription or an extraction fails the video with
  `video_failed` ("taken by another process"); a webcam timeline is `failed`, with a warning.
- `subtitles.vtt` in the run: every run on subtitles the skill transcribed keeps one, the run that made them
  and the runs that reuse them unchanged (kept only when its bytes match the run's cues key); subtitles the
  person wrote get none. `--resume` uses it when the subtitles next to the video, or in the cache, are
  gone or no longer have the run's bytes (replaced by a later run with other settings): the same bytes, the
  same cache key. A rebuild of the cues on resume checks the subtitles against the run's key and fails the
  video (`video_failed`, "the subtitles changed since the run") rather than cache other speech under it.
- The agents only read the cache; they write only in `runs/`.
