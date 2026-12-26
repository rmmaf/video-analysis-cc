# Problems: symptom, cause and what to do

`prepare.py` writes its progress to `<home>/logs/` (`<home>` is the central folder, `~/video-analysis` by
default; its concrete path is the `home` of the `prepare.py` JSON) and its state to
`runs/<run_id>/status.json`. Its errors come out as `{"ok": false, "error": {"code", "detail"}}`, with one
of the exit codes below; the table of the `error.code` values is in [`contracts.md`](contracts.md),
section 2.

| exit code | meaning |
|---|---|
| `0` | ok, sometimes with warnings |
| `2` | input: video not found, subtitles not found without the transcription environment, invalid request or option, run too large, a resume of a run of version 1.x |
| `3` | environment: ffmpeg, ffprobe, Python, numpy or Pillow missing or older than the minimums, or a transcription environment that does not work; run `/video-analysis setup` |
| `4` | a video failed; the others go on |
| `130` | interrupted; what was completed stays in the cache |
| `1` | internal error; the traceback goes to `logs/` |

An error in the
prepare renames the request file to `<name>.error.md` (`request-<…>.error.md`; `--estimate` does not touch
it). The exception is an error found before any video is looked at, in the request itself, in an option,
in the command or in the central folder: the request was not consumed and stays where it was. The commands
cited here are those of `SKILL.md`, with the same pre-approved prefix (the script, then `--skill`):
`python` on Windows, `python3` on macOS and Linux.

## Preparation (`prepare.py`)

### `.vtt` subtitles not found (exit code 2)

- **Cause:** the rule is strict: the subtitles have **the same name as the video**, only with the `.vtt`
  extension, in the same folder. Without them, the skill transcribes the video on the machine; it stops
  with `missing_vtt` only when it cannot (no transcription environment, or a machine without support) or
  when a similar `.vtt` is in the folder and nobody chose yet ("Local transcription", below). The `detail`
  lists the candidates in the folder (names that are a prefix of the video name or similar to it) and
  suggests a `Rename-Item` on Windows, or an `mv -n` on macOS and Linux. Nothing is renamed on its own.
- **Teams pattern:** the recording comes out as `<Meeting>-YYYYMMDD_HHMMSS-Meeting Recording.mp4` (the
  suffix in the language of Teams: in Portuguese, `Gravação de Reunião`), and the downloaded transcript as
  `<Meeting>.vtt`. Example, in PowerShell:

  ```powershell
  Rename-Item -LiteralPath 'C:\…\KPI review.vtt' -NewName 'KPI review-20260415_101233-Meeting Recording.vtt'
  ```

  And in a macOS or Linux terminal:

  ```bash
  mv -n '/Users/<user>/…/KPI review.vtt' '/Users/<user>/…/KPI review-20260415_101233-Meeting Recording.vtt'
  ```

- **What to do:** show the candidates and the suggested command (also in `missing_vtt`). Rename only after the
  user's "yes" (the answer `Use the existing subtitles` of the form in step 4 of `SKILL.md` is one), or let
  the user run it. Then repeat: if the error came from the prepare, write the request again (the previous one
  became `<name>.error.md`); if it came from `--estimate`, the request file is still there.
  - Rename the `.vtt`, not the video: a renamed video gets another cache key and is extracted again.
  - In PowerShell, use `-LiteralPath`: with `-Path`, brackets in the name (`[KPI] …`) become wildcards.
  - In PowerShell, `’` and `‘` also close a single-quoted string: inside it, double them (`’’`).
  - With `mv`, `-n` never replaces an existing file; inside single quotes, a `'` of the name is written
    `'\''` (the suggestion already comes that way).
  - With a single video, the alternative is to point to the subtitles: `--vtt "<path of the .vtt>"` in
    the prepare command.
  - In a folder with videos without subtitles, `--skip-missing` in the prepare command skips those videos.

### Video not found (exit code 2)

- **Cause:** a wrong path, or one cut wrongly when separating it from the objective (a folder with spaces,
  without quotes). Accents, `’`, names coming from a Mac, double spaces and brackets are already handled by
  `prepare.py`. Files whose name starts with `._`, the metadata that macOS leaves on external and network
  drives, are ignored, as videos and as subtitles.
- **What to do:** confirm the path with the user and write the request again. The search in a folder does
  not go into subfolders: list each subfolder on its own line of `# videos`.
- **A `\` in the name, on macOS and Linux:** there a `\` is an ordinary character of a file or folder
  name, but the skill writes every path with `/` only and cannot name such a file. The video is refused,
  also with `video_not_found`, before anything is extracted: the `detail` starts with `on macOS and Linux`
  and lists each path. The person renames the file or the folder (the `.vtt` subtitles get the same new
  name as the video); then write the request again. Subtitles given with `--vtt` follow the same rule
  (`missing_vtt`). Nothing changes on Windows, where `\` separates folders.

### macOS: "Operation not permitted", or a folder that cannot be read

- **Cause:** the privacy protection of macOS. The Desktop, Documents and Downloads folders, iCloud Drive,
  external drives and network volumes can only be read by an app the person allowed: the terminal, or the
  Claude app, that runs Claude Code. Without that permission, reading the folder fails with "Operation not
  permitted", and `prepare.py` says that it cannot read the folder: `permission_denied` (exit code 2), with
  the folder in the `detail` and in `folders`. It is never reported as a folder without videos, nor as a
  video without subtitles. Subtitles with the name of the video are still found in a folder that lets its
  files be read and only refuses to be listed.
- **On Windows and Linux:** a folder without read permission for the user gives the same error, and the
  `detail` asks for that permission instead.
- **What to do:** the person allows the app in System Settings → Privacy & Security → Files & Folders (or
  Full Disk Access) and reopens it; or moves the videos to a folder outside the protected ones, such as a
  new folder in the home. Then repeat the call.

### Invalid request or option (exit code 2)

- **Cause:** `invalid_request` (a missing or repeated section, text before `# videos`, an option line
  without `:`), `missing_objective`, `invalid_option` (an unknown key or a value outside the accepted ones)
  or `invalid_usage` (command options that do not go together, or `--resume does not accept …`: an option
  a resume would ignore, such as `--language` or `--range`). The `detail` says which. A `detail` that ends
  with `write the request in the order '# videos', '# options', '# objective'` comes from a request with
  the objective before `# options` and a line of the objective that looks like a heading (`# Options`).
- **What to do:** fix it and write the request again, in the format of [`contracts.md`](contracts.md), section
  1: the objective last, never edited. The names are the English ones only: a Portuguese option, key or
  section of version 1.x is an unknown one now. An error found in the request itself did not consume it: the
  request file is still there, so read it before the Write. For a refused resume, run it again without that
  option (it changed nothing); another language or range is a new analysis. An `invalid_usage` that starts
  with `--skill:` is the next entry.

### `--skill: … is not accepted`, or `--skill: --request takes only …` (exit code 2)

- **Cause:** the command is not one that `SKILL.md` writes. With `--skill` right after the script (the
  restricted mode, the only form the skill pre-approves), `prepare.py` accepts only the options of the
  flow, each in full and once (`--request`, `--estimate`, `--speaker-shots`, `--resume` with its six
  options, `--jobs`, `--quiet`, `--ascii`); `--request` must be the file that `check_environment.py --skill
  --paths` named (`<home>/requests/request-<…>.md`, not a link, not a file elsewhere) and `--resume` a
  run_id, not `latest` or a path. `--skill` anywhere but first is refused too. Nothing was created, moved
  or deleted. The full list: [`contracts.md`](contracts.md), section 2.
- **What to do:** write the command as in `SKILL.md`. For a new analysis, get a new request path with
  `check_environment.py --skill --paths`. For a resume, give the run_id (the name of the run's folder).
  What the restricted mode refuses (`--home`, `--json-out`, `--gc`, `--force`, videos on the command line,
  the setup actions) runs without `--skill`, only when the person asked for it: Claude Code asks them
  before it runs.

### The central folder cannot be used (`workspace_not_writable`, exit code 3; `central-folder` `[MISSING]`)

- **Cause:** `the central folder cannot be used: … is the user's folder …` (or `is a hidden folder of the
  user's folder`, `is inside … the Library of the user's folder`, `is the skill's own folder`, `is Claude
  Code's folder`, `has … inside it`, `is the root of a disk`). `VIDEO_ANALYSIS_HOME` (or `--home`) points at
  a folder the skill must not use: it deletes whole folders in the central folder, and the setup lets
  Claude Code read and edit everything under it without asking. The real path counts, so a link to such a
  folder is refused too. Nothing was created, and the request stays where it was.
- **What to do:** point `VIDEO_ANALYSIS_HOME` to a folder of its own, such as `~/video-analysis` (the
  default, without the variable) or a folder on another disk, reopen Claude Code and run the setup's
  verifier again (step 3 of the setup).

### ffmpeg, ffprobe, Python, numpy or Pillow missing or too old (exit code 3)

- **What to do:** `/video-analysis setup`. Right after installing something, the new PATH only applies in
  a reopened Claude Code. A version older than the minimums (Python 3.10, ffmpeg 5.1, Pillow 9.1) counts
  as missing: "Python, ffmpeg or Pillow older than the skill needs", under "Setup", below.
  `workspace_not_writable` is the central folder without write access (step 3 of the setup), or, on macOS
  and Linux, a central folder with a `\` in its path, a path the skill cannot write with `/` only (the
  `detail` says so: choose another folder with `VIDEO_ANALYSIS_HOME`). It stops the call before any video
  is looked at, and the request stays where it was (the entry above covers the folders the skill refuses);
  `incomplete_install` is the skill folder without the whole of `scripts/va`: reinstall the skill.
  `missing_dependency` starting with `webcam_timeline: on` is the DeepFace environment, which only `on`
  requires: step 8 of the setup creates it, or run without the option (`auto` goes on without it).
  `missing_dependency` starting with `the transcription environment does not work` is the WhisperX
  environment, needed by a video without subtitles: step 6 of the setup repairs it.

### A video failed (exit code 4)

- **Cause:** a corrupted file, one without a video track, or one still being downloaded or recorded. The
  reason is in `errors` and in the log. A `detail` that starts with `transcription:` is the local
  transcription of that video ("Local transcription", below). One with `the video stops at … of …` is a
  file cut short (a download, a copy or a recording that did not finish): its picture stops before the
  end that the file announces, and ffmpeg reported a read or decode error or the file lacks video
  packets that its header announces. A complete copy of the file fixes it.
- **What to do:** say which video and why, in one sentence, and ask whether to go on with the others.
  Their run is ready: `run.json` written and `workflow_args` in the JSON (step 6 of `SKILL.md`, with that
  JSON). The request file became `<name>.error.md`, with a copy in the run folder.

### Internal error (exit code 1)

- **Cause:** a bug in `prepare.py` (`internal_error`). The traceback is in the log in `logs/`.
- **What to do:** give the `detail` and the path of the log in one sentence; do not try to work around it
  with another command or with a script of your own.

### Interrupted (exit code 130), or cut off by the 600 s limit of Bash

- **Cause:** Ctrl+C, Claude Code closed, a background task stopped, or a long extraction running in the
  foreground. On macOS and Linux, the end of a task (`SIGTERM`) or of its terminal (`SIGHUP`) counts as a
  Ctrl+C, also when it reaches only the extraction workers (`--jobs`): the prepare stops its workers,
  writes its JSON, releases its locks and marks the request (`request.error.md`). On Windows, Ctrl+Break
  counts as a Ctrl+C too; a stopped task or the task manager ends the process at once instead, without
  its JSON, and the locks it leaves are taken at once by the next `prepare.py` (its process has ended).
- **What to do:** run it again, in the background (`run_in_background`). Completed stages stay in the
  cache; an interrupted frame extraction starts over from scratch, because there is no resume point in
  the middle of it. At 1080p60, count on ~0.15× the duration of the video; for Teams at 1080p, ~0.06×. An
  interrupted transcription resumes at its first missing block of ~10 min.

### The last line of stdout did not come through whole

- **What to do:** read `<run_dir>/prepare.json`, which has the same JSON. The `run_dir` is the first line
  of stderr (`run_dir: …`). A refused `--resume` does not write it (the file there is the previous call's):
  its JSON is the newest `<home>/logs/resume-<…>-<run_id>.json`.

### "File has not been read yet" when writing the request

- **Cause:** the request file already exists: written in step 3, then estimated (`--estimate` and
  `--speaker-shots` leave it), or left after a prepare that stopped before looking at any video (an invalid
  request or option, the central folder).
- **What to do:** read the file and write it again, at the same path. A new analysis gets a new path from
  `check_environment.py --skill --paths` instead: never the file of another analysis.

### Warning `the request file … changed after it was read: it was left as it is`

- **Cause:** the request file was written again while its prepare ran (an edit after step 5 started, by
  this session or by hand). The prepare used the request as it read it at the start, keeps that content in
  the run as `request.md`, and did not delete or rename the newer file.
- **What to do:** nothing for this run. If the newer content is a request to run, run its prepare;
  otherwise delete the file, or leave it: generated request files older than 7 days are deleted by the
  next prepare.

### The prepare seems stuck right at the start

- **Cause:** another `prepare.py` is using the same video (cache lock). It waits up to 30 min (4 h for
  the webcam timeline, 6 h for the transcription). A lock whose process has ended on this machine, like
  the one a `prepare.py` killed in the task manager leaves, is taken at once (the `webcam_mask.py` or
  `transcribe.py` it ran stops with it); a lock with no sign of life for 10 min is discarded, like one
  left by another computer on a shared folder. Or a video is being transcribed (the log says `local transcription with
  WhisperX`), on a CPU for 2 to 3 times the length of the video. Or the webcam timeline is being made: with the
  DeepFace environment, a video without one in the cache gets it before the extraction (the log says
  `webcam timeline with DeepFace`), up to about 24 min per hour of 1080p video when a face shows up.
- **What to do:** wait, or check whether there is another run of the same video in progress. The
  estimate already counts the timeline (`videos[].webcam_timeline.estimate_s`); `--webcam-timeline off`
  skips it in a call.
- **A lock the system refuses:** on Windows, a lock file that cannot be created for a moment (an
  antivirus, the indexer) is tried again. On macOS and Linux, that refusal is a real lack of permission,
  and the prepare stops at once and says so: the central folder or its cache belongs to another user, as
  a folder made with `sudo` belongs to root.

### Strange characters in the output, `python` opens the Microsoft Store, or `python` is not found

- **Cause:** a command run through PowerShell, which re-decodes the output as cp1252; `python3` on
  Windows, which there is the Store shortcut; or `python` on macOS and Linux, where it may not exist
  (Debian, Ubuntu and macOS have only `python3`) or may be another Python.
- **What to do:** always the Bash tool, with `python` on Windows and `python3` on macOS and Linux,
  exactly as in `SKILL.md`.

### More than 80 agents, or "run too large" (more than 800)

- **Cause:** a long video, several videos in the same run, or `--curation batches`, which almost doubles
  the count. Per video, there is 1 agent per batch plus 2 (with `batches`, 2 per batch plus 1); with two or
  more videos, the run has 1 more. A 55 min meeting gives ≈ 50 batches, ≈ 52 agents (≈ 100 with `batches`)
  and hours in series. The estimate counts first attempts only: an agent that falls short gets a second
  one, outside the count, and the Workflow keeps room under its cap for the final reports (`agent cap
  close`, below). On resume, only the batches without a report count.
- **What to do:** above 80, confirm with the user before launching. Above 800, the prepare exits with
  `run_too_large` and the Workflow refuses (its cap is 1000); `--ignore-agent-limit` only makes the prepare
  accept it. Split into smaller runs, use `--range` on what matters, or `--max-batches` to test the
  objective first; with `--curation batches`, running without it cuts the count almost in half. On resume,
  only `--max-batches` and `--curation plan` change the count: without `--curation`, the run's applies.

## Setup (`check_environment.py`)

### Python, ffmpeg or Pillow older than the skill needs

- **Symptom:** the verifier shows `python`, `ffmpeg`, `ffprobe` or `pillow` as `[MISSING]` although it is
  installed, and `prepare.py` stops with exit code 3. With a Python older than 3.10, that `python` line is
  all the verifier prints, and `prepare.py` prints the same line before its JSON (`missing_dependency`):
  nothing else of the skill runs on that Python.
- **Cause:** the minimums are Python 3.10, ffmpeg 5.1 and Pillow 9.1. Older ones come with Apple's own
  `/usr/bin/python3` (3.9), with apt on Ubuntu 22.04 (ffmpeg 4.4, Pillow 9.0) and with older releases
  (Debian 11: Python 3.9 and ffmpeg 4.3; Ubuntu 20.04: Python 3.8). An ffmpeg older than 5.1 lacks an
  option the extraction uses. An ffmpeg build without a version number, compiled from source, passes.
- **What to do:** step 1 of the setup, for this system: on macOS, Homebrew's Python (next entries); on
  Ubuntu 22.04, an ffmpeg from outside apt and Pillow from pip, with the minimum version in the command
  (steps 1 and 2: without it, pip keeps apt's 9.0); on an older release, a newer one, whose `python3` is
  3.10 or newer.

### ffmpeg without full H.264 (Fedora's `ffmpeg-free`)

- **Symptom:** on Fedora, a `.mp4` from Teams, Zoom or a screen recorder fails to decode or decodes with
  errors (exit code 4, with the ffmpeg error in the log), or the synthetic test videos are skipped for
  lack of libx264.
- **Cause:** Fedora's own `ffmpeg-free` leaves out the patented codecs: FFmpeg's own H.264 decoder, which
  most recordings need, and x264. Cisco's OpenH264 stands in for the decoder when installed, slower, and
  it may not decode every recording.
- **What to do:** step 1 of the setup, Fedora: the full ffmpeg of RPM Fusion, in place of `ffmpeg-free`.

### pip refuses: `externally-managed-environment`

- **Symptom:** `python3 -m pip install …` stops with `externally-managed-environment`: in step 2 of the
  setup (numpy and Pillow), or in step 6, when the setup would install uv with pip.
- **Cause:** PEP 668. That Python belongs to the system or to Homebrew (Debian 12, Ubuntu 23.04 and newer,
  Arch, Homebrew's Python…), which refuse pip outside a virtual environment.
- **What to do:** never `--break-system-packages`. numpy and Pillow come from the system's packages
  (step 1 of the setup: `brew install numpy pillow`, `python3-numpy python3-pil` with apt,
  `python3-numpy python3-pillow` with dnf, `python-numpy python-pillow` with pacman). For uv, the setup
  stops before creating anything and says how to install it on this system (uv's installer,
  `brew install uv`, `sudo dnf install uv` or `sudo pacman -S uv`); then `--install-transcription` again. The
  transcription and DeepFace environments are virtual environments of their own: PEP 668 does not touch
  what goes inside them.

### The DeepFace environment is not created: `python3-venv` is missing (Debian, Ubuntu)

- **Cause:** Debian and Ubuntu ship `ensurepip`, which `python3 -m venv` needs to put pip in the new
  environment, in a separate package, `python3-venv`. Without it, `python3 -m venv` starts, then fails
  and leaves a half-made folder.
- **What to do:** the person runs `sudo apt install python3-venv`, then step 8 of the setup again. The
  setup checks for it before creating the environment, and when creating it fails halfway, it removes what
  that run left in `~/deepface-env`, so nothing half made stays. The transcription environment does not
  need it: uv creates that one by itself.

### macOS: `python3` asks for the Command Line Tools, or is Python 3.9

- **Cause:** `/usr/bin/python3` is Apple's. Without the Command Line Tools, it only opens a dialog that
  offers to install them; with them, it is Python 3.9, older than the skill needs: the verifier shows
  `python` as `[MISSING]`, and `prepare.py` stops with exit code 3.
- **What to do:** step 1 of the setup, macOS: Homebrew's Python (`brew install python`; the Homebrew
  installer brings the Command Line Tools), with Homebrew's folder ahead of `/usr/bin` on the PATH, or the
  installer of python.org. Any `python3` other than `/usr/bin/python3` whose `python3 --version` shows
  3.10 or newer counts: `/opt/homebrew/bin/python3` (Apple silicon), `/usr/local/bin/python3` (Intel) or
  python.org's, in `/Library/Frameworks/Python.framework/…`. Installing the Command Line Tools alone does
  not help: their Python is the 3.9.

### macOS: Homebrew's `python3` or `brew` not found

- **Symptom:** although `brew install` worked in the person's terminal, `command -v python3` in Claude Code
  still shows `/usr/bin/python3` (the verifier then shows `python` as `[MISSING]`, at 3.9), or
  `command -v brew` finds nothing.
- **Cause:** on Apple silicon, Homebrew installs in `/opt/homebrew/bin` and puts that folder on the PATH
  through the shell profile (`~/.zprofile`). Claude Code opened before that line existed, or opened from
  the Dock without reading the profile, has a shorter PATH. The skill finds ffmpeg, ffprobe and uv in
  Homebrew's folders by itself, and puts that ffmpeg first on the transcription's PATH, but `python3` always
  comes from the PATH. (On Intel, Homebrew's
  `/usr/local/bin` is already ahead of `/usr/bin`.)
- **What to do:** check that `~/.zprofile` has the line the Homebrew installer printed
  (`eval "$(/opt/homebrew/bin/brew shellenv)"`), then close and reopen Claude Code.

### Intel Mac: the transcription is not supported

- **Cause:** WhisperX 3.8.6 needs PyTorch 2.8, which has no build for Intel Macs. The verifier shows the
  transcription as a `[WARN]` there, so the setup ends ("Ready.") without it, and a video without its
  `.vtt` stops with `missing_vtt` and `transcription.state: unsupported`.
- **What to do:** a `.vtt` for each video: the Teams or Zoom transcript renamed to the video's name ("`.vtt`
  subtitles not found", above), or subtitles made on another machine. The rest of the skill works.

## Frames and subtitles

### High-density warning: too many frames per minute

- **Cause:** more than 12 frames/min in the video, or more than 30 in any one minute (only in a video or
  segment of 60 s or more). Usually a region that changes by itself escaped the automatic mask: webcam,
  clock, animation, notification.
- **What to do:** if the warning brings a suggested region to ignore, offer to repeat with
  `--ignore-region x,y,w,h` (in the request, `ignore_region`). Without a suggestion,
  `--sensitivity low`. The subtitles come from the cache; the frames are extracted again. Details in
  [`parameters.md`](parameters.md).
- **Webcam in only part of the call** (camera alone at the start, a screen share later): a fixed region
  also hides the shared content in that area. With the DeepFace environment (step 8 of the setup), the
  skill already masks each webcam only while it is on screen (`webcam_timeline`); without it, use
  `ignore_timeline` with the file of `scripts/webcam_mask.py --timeline` (region over time, in
  [`parameters.md`](parameters.md)). A webcam that shows up only briefly can escape the probe:
  `--webcam-timeline on` runs the full scan anyway.

### `webcam timeline failed` or `webcam timeline skipped` warning

- **Cause:** `failed` (in the video's warnings): `webcam_mask.py` stopped with an error; the end of its
  report comes in the warning, and the whole of it in `webcam_mask.log`, in
  `cache/<slug>-<fp8>/webcam-<h8>/`. `skipped` (in `warnings`): the DeepFace environment exists but is
  not the setup's: a package missing, a broken Python, another deepface version, or the YuNet weights
  missing or damaged.
- **What to do:** nothing for this run: the frames were extracted without the timeline, as before the
  option. `/video-analysis setup` checks the environment with a detection, and its step 8
  (`--install-deepface`) repairs it: it installs what is missing, downloads damaged weights again and,
  when the detection fails, reinstalls deepface. The same goes for a `failed` whose report points to
  DeepFace or its libraries (an `ImportError`, a DLL, `.so` or `.dylib` that does not load). A failed
  timeline is not kept: the next run of the video tries again; `--webcam-timeline off` skips it.

### A small change did not become a frame

- **Cause:** it is on purpose: a digit or up to ~4 characters look like a cursor and count as a duplicate.
  They accumulate against the last kept frame, so a sequence of them ends up showing.
- **What to do:** `--sensitivity high` (more frames, more cost).

### An edit in a text that someone was selecting did not become a frame

- **Cause:** the text kept changing, usually because someone selected and unselected it with the mouse, so
  its region left the comparison, as the ring around a speaker does. Its letters are still compared: a
  selection gives nothing, and an edit that stays for 1 s gives a frame. What can be missed is in the "Known
  limits" of [`parameters.md`](parameters.md): up to ~4 characters, an edit seen only under the selection, text
  over a photo, a block with a video in it or with a webcam that the webcam timeline does not have, a
  selection that changes every 1.5 s or faster, an edit under a clock or under a pointer that trembles, a text
  with a blinking caret, a clock or such a pointer in it while a video or such a webcam elsewhere moves a lot,
  an edit made and undone while something next to the text kept changing (a list that scrolls, a video).
  The `Masked:` line of the batch says where and when; with `text changed`, the region showed text that neither
  that image nor the next one shows. With a video or such a webcam in the block, a selection that fast, or a
  caret, a clock or a trembling pointer in the text while a video or such a webcam elsewhere moves a lot, the
  region is not compared at all and there is no line either. Nor is there one for a selection that was made and
  taken away within a second, though the region is compared. A text that went back to a version that an
  earlier image shows has neither a frame nor a line until the mask goes away, up to 25 s after the last
  selection.
- **What to do:** a webcam next to the text: make sure the webcam timeline ran (the DeepFace environment of
  the setup; `webcam_timeline` of the video in the JSON that `prepare.py` prints has `state` `made` or `cached`
  and `spans` over 0), or give its region (`--ignore-region`, or
  `--ignore-timeline` with the file of `scripts/webcam_mask.py --timeline`): a webcam of the timeline is taken
  out first, and the text next to it is compared. When the region of the timeline is much smaller than the
  picture (a camera in full screen: the region is around the person), write the whole picture in that file.
  Then `--sensitivity high`. If it is not enough, manual
  only: `--hot-mode off` on the prepare command line, with `--ignore-region` for each webcam and clock (many
  more frames; the masked text is then not compared apart, and the union does not run).

### Many frames of a log, a console or live captions

- **Cause:** a small text that never stops changing is masked, and each of its versions that stays for 1 s is
  an edit: up to 8 frames in a row, then one every 4 s, 8 s… up to 5 min.
- **What to do:** `--ignore-region x,y,w,h` on it. Manual only: `--no-block-compare` on the prepare command
  line stops comparing every masked text, as before `dedup-1.3`; a real edit there is then missed. It stops the
  union too: there is nothing left to merge.

### Several images of one text that someone selects, in a small recording

- **Cause:** in a recording that is itself about 640×360 and compressed, the compression noise around the
  letters changes with the background under them, so a selection alone can count as an edit: an image of its
  own, sometimes more than one, or a `Masked:` line with `text changed`. It is rare at 852×480 and was not
  seen from 1280×720 up.
- **What to do:** nothing when the images are few. Manual only: `--no-block-compare` on the prepare command
  line, which also stops the union; a real edit in a masked text is then missed.

### A frame too many, or an image that adds nothing

- **Cause:** often the union, which adds the frames that only the engine without the comparison of masked text
  keeps. It adds them for the short states that the first run lets go, and not every one is useful: on 29
  recordings it added 25 images, 10 of them useful; the other 15 showed a camera, a transition, a near copy of a
  page, a pointer over a button, the edge of a webcam tile or a text already seen. A frame that it added has
  `"origin": "plain"` in `frames.json` (`cache/<slug>-<fp8>/frames-<h8>/`). Many revisits in a row (`· = Fxxxx`,
  no new image) while someone selects a text beside a webcam can come from it as well.
- **To see why a frame was kept** (manual use): `scripts/explain.py --frames-json <frames.json> --frame F0042`.
  For an added frame, its `union:` lines say that the plain run (the engine without that comparison) kept it, and
  what the merge compared it with.
- **What to do:** nothing when they are few. Manual only: `--no-union` on the prepare command line gives the
  frames of the first run alone; the frames are extracted again, and the short states that the union brings back
  are lost. A frame without `origin` is not of the union: see the entries above and the
  high-density warning.

### Frames of a small clock, or a `Masked:` line over icons

- **Cause:** a clock or a timer whose tick changes a piece wider than a pointer (very small digits, about 5 px
  tall at 640×360, with an icon beside them that changes too) is not what the ticker rule looks for, so it is
  compared as a text: sometimes a frame in which only its digits differ. Icons whose look changes evenly under
  the pointer and stays so for more than a second (rating stars that fill) can get a `highlight only` line, and
  so can a hover effect that rests on a text for that long. What comes and goes within a second gets none: a
  highlight is noted when it stays for the settling time.
- **What to do:** nothing: no content is missed. When a clock keeps giving frames, `--ignore-region x,y,w,h`
  on it.

### A color-only change does not show

- **Cause:** the comparison is in grayscale: red ↔ green with the same brightness changes nothing. An icon
  that also changes shape is detected.
- **What to do:** nothing in this version; it is a known limitation.

### Camera footage with few frames

- **Cause:** in camera footage everything moves, so the extraction drops to ~2 frames/min and warns.
- **What to do:** nothing: it is expected. The content comes more from the speech.

### A panel that updates by itself dropped out of the comparison

- **Cause:** the hot-region mask caught a long animation of the screen itself; it shows in the warnings.
- **What to do:** manual only: `--hot-mode off` on the prepare command line (it also turns off the comparison of
  masked text and the union, which need the mask).

### `the video track ends at …` warning

- **Cause:** the picture ends cleanly before the end that the file announces for it: a container whose
  tracks do not tell their own duration gives the longer audio's.
- **What to do:** nothing: the last frame covers the rest, and the speech there is kept. If the video
  should be longer, the file was cut short: copy it again.

### `the file grew while it was being read` warning

- **Cause:** a WebM or MKV without a duration in its header (written live, by a browser or a recorder)
  that was still being recorded: only the part that existed when it was probed was analysed.
- **What to do:** run again when the recording is finished.

### The subtitles cover less than half of the video, or go past the end

- **Cause:** subtitles of another video, or a Teams transcript that started after the recording. (When
  the audio goes on for 1 s or more after the picture, the video ends with the audio: its last speech is
  not past the end.)
- **What to do:** check that it is the right `.vtt`. To shift all the cues: `--vtt-offset SEC` on the
  prepare command line (manual use).

## Local transcription

### A video without subtitles stops with `missing_vtt` instead of being transcribed

- **Cause:** by `missing_vtt[].transcription.state`: `absent`, the transcription environment was never
  installed; `unsupported`, the machine cannot run it (an Intel Mac, which has no PyTorch 2.8); `ok`, the
  folder has a similar `.vtt` (a Teams transcript under the meeting's name) and the call gave no
  `num_speakers` for that video, so the person chooses.
- **What to do:** `absent` → `/video-analysis setup`, step 6; `ok` → the form of step 4 of `SKILL.md`: use
  the similar `.vtt`, renamed, or give `num_speakers` to transcribe; `unsupported` → the `.vtt` of each
  video, as in the earlier version ("Intel Mac", above).

### `speakers not separated` warning

- **Cause:** the text after the colon says which: `no Hugging Face token` (step 7 of the setup was not
  done), `the token has no access to pyannote/speaker-diarization-community-1` (a token is saved, but its
  account did not accept the model's conditions) or `the diarization failed (…)`.
- **What to do:** for the first two, step 7 of the setup, which ends with `--install-transcription` again.
  Then call the analysis again with `num_speakers`: the speech comes from the cache, and only the speakers
  are redone (on a CPU, about the length of the video). A video transcribed without a token is also redone at its next
  analysis, once the token is there (the skill asks how many people speak). For a failure, the warning
  brings the end of the error, and `transcribe.log` (in `cache/<slug>-<fp8>/transcript-<a8>/`) the whole
  of it: fix its cause (the network or the proxy, such as `HTTPS_PROXY` or `REQUESTS_CA_BUNDLE`; the memory,
  closing what holds it; an `ImportError`, step 6 of the setup), then call the analysis again with the same
  `num_speakers`, and only the speakers are redone. A call without `num_speakers` keeps the subtitles without
  speakers and does not try again.

### The transcription takes too long

- **Cause:** on a CPU, the transcription takes 2 to 3 times the length of the video (measured on a 4-core 2017
  laptop: 2.7; the speech 1.2×, the times of the words 0.4×, the speakers 1.0×), more on a machine busy with
  other work, and the whole video is transcribed, even with `--range`. With an NVIDIA GPU, the environment may have the CPU
  build of PyTorch: the `device` of the `transcription` item says `cpu`. On a Mac with Apple silicon, the same `cpu`
  (instead of `mlx`) means Whisper is not running on the GPU ("On a Mac with Apple silicon…", below).
- **What to do:** let it run in the background: it happens once per video, and the blocks of ~10 min are
  checkpoints, so an interruption loses at most one block. For a quicker and rougher pass,
  `whisper_model: small`. With an NVIDIA GPU and `device: cpu`, run `--install-transcription` again: it
  installs the build that matches the driver (a driver older than 528, or 525 on Linux, has none: update it).

### Out of memory (`out of memory even with the smallest batch`, exit code 5)

- **Cause:** the GPU has less free memory than the model needs, even with batch 1 and `int8_float16`;
  another program (a game, another model) may be holding it. Without a GPU, a machine short of RAM can
  have the transcription killed by the system (on Linux, the out-of-memory killer): the `detail` then says
  `transcribe.py was killed (SIGKILL: by the system, short of memory, or from outside)`, and in step 6 of the
  setup, `the proof of the environment was killed (…)`.
- **What to do:** close what uses the GPU or the memory, or `whisper_model: large-v3-turbo` (or `medium`).
  On a Mac with Apple silicon the GPU shares the machine's memory: before this error, MLX's cache was cleared
  and the chunk tried once more, so what holds the memory is another program.

### `the WhisperX environment does not load` (exit code 3 or 4)

- **Cause:** the environment was changed by hand, a package went missing, or an update broke a native
  library (a DLL, `.so` or `.dylib`).
- **What to do:** `/video-analysis setup`: step 6 repairs it, reinstalling whisperx when its import fails.
- **With a `[MISSING] python` line in the message:** the environment's own Python is older than 3.10,
  which only happens to an environment made by hand (the setup makes it with Python 3.12). Remove the
  environment's folder and run the setup again.

### The setup's download stalls or fails (proxy, SSL)

- **A download stuck at the same point** (the Hugging Face models): `HF_HUB_DISABLE_XET=1` in the
  environment of Claude Code, then `--install-transcription` again; a download resumes where it stopped.
- **An SSL error from uv** (`invalid peer certificate`, a corporate proxy that inspects TLS):
  `UV_NATIVE_TLS=1`, so that uv uses the system's certificates. For Hugging Face behind such a proxy,
  `REQUESTS_CA_BUNDLE` pointing to the proxy's certificate, and `HTTPS_PROXY` when the proxy is not
  automatic.
- **NLTK's punkt:** the error gives the address of the zip, its SHA-256 and the folder: the person
  downloads that exact file in a browser and extracts it there, then the setup runs again. A download
  with another SHA-256 is refused before anything is extracted.
- **uv not installed**, with `externally-managed-environment`: "pip refuses", under "Setup", above.

### The transcription runs on the CPU although the machine has a GPU

- **Cause:** an NVIDIA GPU older than Volta (compute capability below 7.0: GTX 9xx, GTX 10xx, Quadro P).
  The PyTorch 2.8 CUDA 12.8 build has no code for it and Whisper's `float16` needs 7.0, so the setup
  installs the CPU build and the transcription uses `large-v3-turbo` on the CPU. The driver being too old
  (below 528; on Linux, 525) has the same effect. An AMD or Intel GPU is never used. A Mac: the next entry.
- **What to do:** nothing; it works, only slower. Forcing a CUDA build (`VA_TORCH_BACKEND=cu126`) does not
  make these cards transcribe. An environment installed on such a card before this check is reinstalled
  with the CPU build by `/video-analysis setup` (step 6).

### On a Mac with Apple silicon, the transcription runs on the CPU

- **Cause:** Whisper runs on the GPU with MLX Whisper, which step 6 installs on macOS 14 or newer. The
  `transcription` item comes out `[WARN]` (`device: cpu`, and `mlx_problem` in `--json`) when MLX Whisper
  or Apple's MLX is missing or of another version (`absent`, `version`: an environment made before, or
  changed by hand), when macOS is older than 14 (`macos`: MLX has no build for it), or when the proof of
  step 6 found that MLX does not run on this Mac (`refused`: the detail has the error; the environment keeps
  it in `va-mlx-refused.json`, so every transcription starts on the CPU, and its warnings say `transcribed on
  the CPU, not on the Apple GPU: the setup's proof had found Whisper failing with MLX (…)`). A transcription
  whose warnings say `transcribed on the CPU, not on the Apple GPU: Whisper did not run with MLX (…)` had
  MLX installed, but it did not load or did not decode a second of audio on the GPU on that run (the end of
  the error is there; `transcribe.log` has all of it). A model without an MLX conversion
  (`distil-large-v2`, `distil-small.en`, `distil-large-v3.5`) always runs on the CPU, and so does everything
  with the variable `VA_TRANSCRIBE_DEVICE=cpu`.
- **What to do:** `absent` or `version` → `/video-analysis setup`, step 6: it installs MLX Whisper (over what
  is left of it, when an install was cut short) and proves it on the GPU. `refused`, or MLX that did not run
  on a transcription and keeps failing → the error says why; step 6 tries MLX again (after a macOS update, or
  with memory freed when the error was out of memory), and when MLX's own packages fail (a module that does
  not import, such as an `ImportError`, MLX's Metal library that does not load, `metallib`, or a file of
  theirs that is missing), it installs
  MLX Whisper and MLX again and tries once more, in the same run; if MLX still fails, the transcription goes
  on, on the CPU. `MLX does not see the Metal GPU` (a virtual machine, for instance) is no package's fault:
  the CPU transcribes there. `macos` → update macOS to 14 or newer and run step 6 again, or leave it: it
  works, only slower.
- **The CPU's Whisper model:** where MLX runs, the setup downloads only MLX's model. The first transcription
  that runs on the CPU (MLX failing on that run, a crash on the GPU, `VA_TRANSCRIBE_DEVICE=cpu`) downloads the
  CPU's, about 1.6 GB, once; offline, that video fails until the network is back. With
  `VA_TRANSCRIBE_DEVICE=cpu`, the `transcription` item says the models are not downloaded until then, or until
  step 6 runs again (it downloads them).
- **The times of the words and the speakers** run on the GPU too (PyTorch's MPS), each one only where it
  works there; the times of the words also only when, on a piece of each video, the GPU gives the same
  characters as the CPU. Otherwise they run on the CPU, by themselves: `transcribe.log` says why, and
  `stage.json` in `transcript-<a8>/` (`device`, `engine`, `gpu`, `align_device`) and `diar-<d8>.json`
  (`device`) say where each part ran; when the GPU failed the times of the words or gave them unlike the
  CPU, the speakers of that video run on the CPU too. If the GPU misbehaves anyway,
  `VA_TRANSCRIBE_DEVICE=cpu` in the environment of Claude Code keeps the next transcriptions on the CPU; the
  videos already transcribed keep their subtitles (the transcript does not depend on the device): to redo
  one, see "To transcribe a video again from scratch".

### `transcribe.py crashed (SIGABRT)` (or `SIGSEGV`, `SIGBUS`, `SIGILL`, `SIGFPE`, `SIGTRAP`, `0xC0000005, …`, `exit 3, an abort`)

- **Cause:** a crash in native code, which kills the process past Python's own errors: on a Mac, usually the
  GPU's code (Metal, under MLX or PyTorch's MPS); with an NVIDIA GPU, its driver. On Windows the crash is a
  code such as `0xC0000005, access violation` or `0xC0000409` (a fail-fast), or `exit 3, an abort`: an
  `abort()` ends with exit 3 there, after the stacks of its threads (an exit 3 without them, or anywhere else,
  is the environment that does not load: see above). While a part of the transcription
  runs on a GPU, `partial/gpu.json` in `transcript-<a8>/` names it, and after such a crash the video is
  transcribed again at once with that part on the CPU: Whisper (every part on the CPU then; after MLX,
  Whisper starts over, since MLX's blocks are another engine's, and after CUDA it resumes from its blocks),
  or the times of the words and the speakers (only those, from Whisper's blocks; Whisper stays on the GPU,
  and after the Apple GPU the speakers of that video stay on the CPU in later runs too). Each part moves
  once. The video's warnings say `transcribe.py crashed (…) with … on …: run again on the CPU`, in this
  run and whenever its subtitles are rendered again. The error comes when the crash happened outside those
  parts (no `gpu.json`), or again once they were on the CPU; it names the crashes before it.
- **What to do:** `transcribe.log` in `transcript-<a8>/` keeps every run of the video; the crashed run's
  part ends with the stack of every thread at the crash (`Fatal Python error: …`; on Windows `Windows fatal
  exception: …`), after the crash's own message when the native code wrote one (Metal's failed assertions
  do). The error ends with that run's last lines before the stacks. `SIGTRAP` and a Windows fail-fast
  (`0xC0000409`) leave no stacks: the error ends with the run's last lines. If the GPU crashes on video after video, `VA_TRANSCRIBE_DEVICE=cpu`
  in the environment of Claude Code keeps every part on the CPU. The error suggests it where a GPU can take
  part (a Mac with Apple silicon, a CUDA build of PyTorch), unless the variable is set already or a crash of
  Whisper had put every part there; elsewhere the crash is in native code on the CPU, and the end of the log
  says where. `the proof of the environment crashed (…)` in step 6 is the same crash in the setup's proof,
  with the same rule: with that variable the proof, and the transcriptions, run on the CPU (an abort's exit
  3 there is not taken for an environment to install again).
- **Killed or stopped, not crashed:** `was killed (SIGKILL: …)` is usually the system, short of memory (see
  "Out of memory"); `was stopped from outside (SIGTERM)`, something else ended the process. Neither moves a
  part to the CPU: run it again.

### The first transcription on a recent NVIDIA GPU spends minutes before starting

- **Cause:** the GPU code is compiled once for a card newer than the build (JIT).
- **What to do:** wait. The skill keeps a 4 GB compilation cache (`CUDA_CACHE_MAXSIZE`), so the next
  transcriptions start quickly.

### `torchcodec` warning in `transcribe.log`

- **What to do:** nothing. pyannote imports torchcodec, which looks for FFmpeg's shared libraries (DLLs,
  `.so` or `.dylib`); the skill passes the audio in memory and never uses it.

### The transcribed subtitles came out in the wrong language

- **Cause:** a call that starts in another language, or little speech; the warning `language detected with
  low confidence` comes with it when the probability was below 0.6.
- **What to do:** a new run with `audio_language: en` (or the right code): the video is transcribed again.

### To transcribe a video again from scratch

- Delete the `.vtt` next to the video, only if the skill made it (its `NOTE` has a line that starts with
  `video-analysis: {`), and the folders `cache/<slug>-<fp8>/transcript-*`: the
  next analysis transcribes it again. Another `whisper_model` or `audio_language` does the same without
  deleting anything. A `.vtt` the person wrote or edited is never replaced: on one the skill made, the
  warning `… was made by the skill but changed since: kept as it is` says so; delete or rename it.

## Workflow and agents

### Permission prompt for every frame or report

- **Cause:** the permission rules for the central folder are missing, their spelling did not match, or
  Claude Code has not reread `settings.json` yet. `prepare.py` flags it with `env.permissions_ok: false`.
- **What to do:** `/video-analysis setup` and, afterwards, a reopened Claude Code. If it continues with the
  rules written, it is the spelling. On Windows, both forms (`~/…` and `//c/…`) stay until the first
  analysis shows which one works; on macOS and Linux, see the next entry. A central folder that no rule
  can name (a network path such as `\\server\share\…` on Windows) gets none, and `--apply-permissions`
  says so (`no permission rule can name …`): point `VIDEO_ANALYSIS_HOME` to a folder on a local disk. Nor
  does one the skill refuses ("The central folder cannot be used", above).

### Permission rules on macOS and Linux

- **Cause:** on macOS and Linux, the verifier writes one spelling: `~/<folder>/**` for a central folder
  inside the home (the default, `~/video-analysis`), and `//<absolute path>/**` for one outside it
  (`VIDEO_ANALYSIS_HOME=/data/video-analysis` gives `Read(//data/video-analysis/**)`, and the same for
  `Edit` and `Write`). Claude Code reads `//` as the root of the disk; with a single `/`, a rule is relative
  to the folder of `settings.json` and does not cover the central folder.
- **What to do:** `--apply-permissions` (step 5 of the setup) writes the right spelling. Rules written by
  hand count when they match the `rules` the verifier prints (`--json`), or name an ancestor folder with
  `/**`. Then reopen Claude Code.

### Permission prompt for `prepare.py` itself or for the verifier

- **Cause:** the command did not match the skill's pre-approval: no `--skill` right after the script,
  PowerShell instead of Bash, `python3` on Windows or `python` on macOS and Linux, another path, or the way
  `${CLAUDE_SKILL_DIR}` is substituted on Windows. The four setup actions (`--install-agents`,
  `--apply-permissions`, `--install-transcription`, `--install-deepface`) always ask: they run without
  `--skill`, on purpose, so that the person confirms each one.
- **What to do:** use the command exactly as in `SKILL.md`. If it still asks, the user approves it once,
  with "don't ask again" (never for the setup actions, or for a command without `--skill`, which the
  restricted mode exists to keep out of the pre-approval).

### Agent type not found (`video-analysis-curator`, `video-analysis-analyst`)

- **Cause:** the agents were installed after this session opened; a new agent only loads with Claude Code
  reopened.
- **What to do:** `--roles inline` now, or reopen Claude Code. An out-of-date installed copy is already
  downgraded to `inline` by `prepare.py` on its own, with a warning.

### The Workflow tool does not exist in this session

- **What to do:** follow [`without-workflow.md`](without-workflow.md).

### The Workflow refuses the `scriptPath`, or does not know the name `video-analysis`

- **Symptom:** "scriptPath must be a script path this tool returned, or a file you can already read…", or
  the tool says there is no workflow with the name `video-analysis`.
- **Cause:** in `scriptPath`, the tool only accepts the path it returned itself or a file of the session
  folder, never the `script_path` of the skill folder. The name only exists with the workflow saved in
  `~/.claude/workflows/video-analysis.js`, which the setup installs (step 4) and which may only show up in
  a reopened Claude Code.
- **What to do:** now, call the Workflow with `script` = the content of the `script_path` (read with Read,
  without editing) and the same `args`. It costs ~13k tokens; in the same conversation, a later run can
  pass in `scriptPath` the path the Workflow returned. Afterwards, `/video-analysis setup`; if the name is
  still unknown, reopen Claude Code. With `env.workflow_current: false` in the `prepare.py` JSON (saved
  copy missing or from another version), do the same without trying the name, which would run the old
  script.

### `invalid workflow_args (…)`

- **Cause:** the args were edited or passed as a string, or the workflow saved in
  `~/.claude/workflows/` is from an earlier version of the skill: after an update from 1.x to 2.0, the old
  workflow refuses the new args with `invalid workflow_args (schema_version)`.
- **What to do:** pass `workflow_args` as a JSON object, exactly as `prepare.py` printed it. If the JSON
  was lost, `--resume <run_id>` prints it again. If the args were right and the verifier flags the
  workflow as `different` (`prepare.py`, with `env.workflow_current: false`), run the setup (step 4) and,
  until then, pass the script inline (step 6 of `SKILL.md`).

### Agent does not write the report: "Subagents should return findings as text…"

- **Symptom:** an agent's Write fails with "Subagents should return findings as text, not write report
  files. Include this content in your final response instead.", and the final report or the combined one
  does not show up (`final report failed twice`, `synthesis failed twice`).
- **Cause:** Claude Code blocks subagents from writing files named `report.md`, `summary.md`,
  `findings.md` or `analysis.md`, or a name that ends in them; other names, such as `final.md`, go through.
  That is why the final report is `final.md`, and both roles forbid those names and require writing
  exactly to the path in the call. With the skill up to date, it only shows up with an old copy of the
  workflow or of the roles.
- **What to do:** `/video-analysis setup` (`--install-agents` renews the roles in `~/.claude/agents/`
  and the saved workflow) and `/video-analysis resume`: the finished batches are not redone, only what is
  missing runs. In the setup conversation, launch `resume` without the name (next section). A run made by
  version 1.x cannot be resumed: start a new analysis ("`resume` fails with `run_too_old`", below).

### The Workflow runs the old version (`invalid workflow_args (schema_version)` right after an update)

- **Cause:** the workflow saved in `~/.claude/workflows/` changed while this session was open, usually
  through the setup's `--install-agents` (the verifier warns about it). The Workflow tool keeps in
  memory, per session, the saved workflow it has already read: until Claude Code is reopened,
  `name: "video-analysis"` keeps running the previous version, even with the new file and
  `env.workflow_current: true`.
- **What to do:** in this conversation, do not use the name. If the Workflow has already returned a script
  path in it, copy the `script_path` over it with Bash (`cp "<script_path>" "<returned path>"`, without
  spending tokens) and call with `scriptPath` = that path and the same `args`; without one, pass `script` =
  the content of the `script_path`, read with Read, without editing (~13k tokens). Or close and reopen
  Claude Code: in a new session, the name reads the new file. The run that the old version left
  incomplete continues with `/video-analysis resume`, launched the same way.

### Batch `partial` or `failed`

- **Cause:** the analyst did not open all the images, not even on the second attempt, or did not write the
  report. The final report lists the gaps.
- **What to do:** if the segment matters, start a run with `--range` covering it; the cache is reused.

### Video `failed`: "failed in 2 batches in a row"

- **Cause:** almost always systemic: permission, unreadable role in `roles/`, quota.
- **What to do:** fix the cause (setup, quota) and `/video-analysis resume`: nothing finished is redone.

### Run interrupted: Claude Code closed, quota, error

- **What to do:** `/video-analysis resume`, for the most recent one, or `resume <run_id>`. Resuming
  works from the files: it analyses only the batches without a finished report, wherever they are, and
  nothing finished is redone. A report is finished when `reports/batch_NNN.md` ends with the analyst's
  coverage line, `Coverage: full` or `Coverage: partial (…)`; one without it was cut short and runs again
  (the resume's log says `has no coverage line: analysed again`). A batch that an earlier run saw only in
  part stays `partial`, and the final report lists it. If the cache has been deleted (`--gc`), `--resume` rebuilds the stages with the same parameters and may take
  as long as a new extraction; `--gc` names those runs in a warning (`gc.unfinished_runs`). It never
  deletes a folder in use (`gc.skipped`) or a folder of `cache/` not named like a video's cache
  (`gc.foreign`).

### Rate limit or quota

- **What to do:** `--parallel 1`, `--analyst-effort medium` (or `low`) and `--max-batches` to test;
  without `--curation batches` (on resume, `--curation plan`).

### "token budget running out" warning

- **Cause:** the conversation's token target (a `+500k`, for example) ran out, and the video stopped
  before a batch.
- **What to do:** `resume` with a larger target, or without one.

### "agent cap close (1000 per run): stopped before batch N" warning

- **Cause:** the Workflow tool runs at most 1000 agents per run, and the estimate counts first attempts
  only. Many second attempts (analysts that fell short, curations that failed) brought the run near the
  cap, so the Workflow stopped the video before batch N to keep room for the final report of each video
  and the synthesis, which still came out. The video ends `partial`, and the final report says what it
  covers. Before the 1st batch, the warning is `plan (INIT) not done: agent cap close …` and the video is
  `failed`.
- **What to do:** `/video-analysis resume`: it analyses only the batches without a report. If the second
  attempts were many, find the cause first (`Batch partial or failed`, above), or split the run.

### `inline` mode more expensive than expected

- **Cause:** each inline agent loads the default subagent prompt, the session's tool list and the
  folder's CLAUDE.md.
- **What to do:** setup with `--install-agents` and Claude Code reopened, to use the `agents` mode.

### Weak answer, or `answered: no`

- **Cause:** an objective that is vague or too broad.
- **What to do:** rephrase the objective and run again: the extraction comes from the cache, only the
  agents run.

### `resume` does nothing

- **Cause:** the run is already complete, with `final.md` in every video.
- **What to do:** for another question about the same video, a new run; the cache is reused.

### `resume` fails with `run_not_found` or `inconsistent_run` (exit code 2)

- **Cause:** the id does not exist in `runs/` (or is a prefix of more than one run), that run's prepare
  failed before writing `run.json`, or `run.json`/`objective.md` are missing from the run folder.
- **What to do:** check the id with the user (the runs are in `<home>/runs/`); a
  run without `run.json` cannot be resumed: run the analysis again, and the cache is reused.

### `resume` fails with `run_too_old` (exit code 2)

- **Cause:** the run was made by version 1.x of the skill (its `run.json` has a `schema` other than
  `va.run/2`). Version 2.0 renamed the files of a run and the vocabulary of the agents, and does not read
  the runs of 1.x. The resume stopped before changing anything.
- **What to do:** start a new analysis of the same videos, with the same objective: the frames and the
  transcription come from the cache, so only the agents run again. The old run folder stays as it was.

### `resume` fails with "the subtitles changed since the run" (`video_failed`)

- **Cause:** the cache was deleted (`--gc`) and the `.vtt` next to the video is no longer the one the run
  used (edited, or replaced by a later run with another `num_speakers`, model or language), with no
  `subtitles.vtt` of the run holding the old bytes. Rebuilding would mix the reports already written with
  other speech or speakers.
- **What to do:** a new run with the subtitles as they are now; the frames come from the cache.
