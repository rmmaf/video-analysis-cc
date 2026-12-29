# Plan — skill `video-analysis`

## Errata (implementation)

What real use changed in this plan; where they diverge, this holds and not the text below.

- **Launching the Workflow:** the tool refuses a `scriptPath` outside the session, such as the skill's `workflow/video-analysis.js` (step 3 of the architecture). The normal case is the saved workflow, called by name (`name: "video-analysis"`), which the setup installs in `~/.claude/workflows/` with `--install-agents`; the inline script (`script`) stays as a fallback. `prepare.py` says in `env.workflow_current` whether the saved copy is identical to the skill's.
- **Final report:** it is named `final.md`, per video and combined (on resume, the previous one becomes `final.previous.md`), and not `report.md`: Claude Code blocks subagents from writing files named `report.md`, `summary.md`, `findings.md` or `analysis.md`, or any name that ends in them. Until 2.0 the name was a Portuguese word, and a `report.md` of an older run still counted on resume; 2.0 renamed it and refuses to resume those runs (last item).
- **Custom agents:** in this environment, the agents installed in `~/.claude/agents/` were recognized in the middle of the session; the caveat that they only load in a new session may not hold.
- **Lockstep extraction:** a single ffmpeg decodes the video and the `split` filter feeds the two outputs (A in grayscale, B in JPEG), instead of two synchronized ffmpeg processes.
- **Folder of each video in the run:** `runs\<YYYYMMDD-HHMMSS>-<slug>\v<N>\` (`videos[].out_dir`), and not `<video-slug>\`: with the slug, the analyst joined the run's slug and the video's and wrote outside the folder. `v<N>` is the video's `vid` in the `prepare.py` JSON, numbered in the order of the inputs; a video that fails in the prepare (exit code 4) does not renumber the others, and the run may end up with `v1` and `v3`. Until 2.0, a resume of an older run kept its `<video-slug>\` folder.
- **Curation:** the request's `curation` option (`--curation plan|batches`; in `workflow_args.options.curation`, `plan` or `batches`) is `plan` by default: the curator only plans, with the INIT writing the ledger and the prompt of batch 1, and the analysts of the following batches receive sections 4 and 5 of the ledger. The NEXT, before each batch after the 1st, only runs with `--curation batches`, which on a 13-batch video cost ≈ 2× (US$ 9.9 against 5.4) with no gain in recall. Per video, there is 1 agent per batch plus 2 (with `batches`, 2 per batch plus 1): the 55-min meeting in "Risks and mitigation" (≈50 batches) gives ≈52 agents, and not ≈100. With two or more videos, the run has 1 more, the CROSS (full count in `estimate.agents`, in `reference/contracts.md`).
- **Curator effort (until the models became options):** the `curator_effort` option (`--curator-effort`; in `workflow_args.options.curator_effort`) only applies to the NEXT; in the Workflow, INIT, FINAL and CROSS always run at `high`. In the default curation (`plan`), without NEXT, it changes nothing.
- **Models and curator effort:** the options `curator_model` and `analyst_model` (`--curator-model`, `--analyst-model`; in `workflow_args.options`, optional) choose the model of each role among `opus`, `sonnet`, `haiku` and `fable`, the aliases that both the Workflow's `agent({model})` and the Agent tool accept; defaults `opus` and `sonnet`, also for a run of an earlier version without them. The model is passed on every call, in both roles modes, so it prevails over the agents' frontmatter, which stays as it is. `curator_effort` now applies to every curator call (INIT, NEXT, FINAL, CROSS), default `high`; a resume of an earlier run that set it applies it to the reports and the synthesis too. A resume takes the four options and, without one, keeps the run's value.
- **Translation to English:** on 2026-11-04, the skill was translated to English without changing its behavior: `README.md`, `SKILL.md`, `setup.md`, `reference/`, the agent roles and the workflow prompts, the comments, docstrings, messages and help texts of the code, the tests and `docs/`. The interface stayed in Portuguese for the moment: the command-line flags and their values, the grammar of the request file (until the next item), the keywords to resume a run and to pick the latest one, the names of files and folders, the JSON keys and values, the labels of the files generated for the agents and the templates of the reports.
- **Request in English:** right after the translation, the request became `request.md`, in `~/video-analysis/requests/` (until then it had a Portuguese name, in a folder with a Portuguese name), read by `prepare.py --request`, with the sections `# videos`, `# objective` and `# options` and the option keys in English: `roles`, `max_batches`, `parallel`, `analyst_effort`, `curator_effort`, `curation`, `language`, `range`, `speakers`, `sensitivity` and `ignore_region`, with the values `all`, `plan` and `batches`. A request that fails becomes `request.error.md`. The Portuguese names (the flag, the file and folder, the headings, the keys and values) stayed as aliases until 2.0. The run keeps the copy as `request.md` and `run.json` points to it under `request`. The command-line options, the error codes and the labels of `objective.md` were still in Portuguese.
- **English interface:** after the request, the rest of the interface became English, and the Portuguese names stayed as aliases until 2.0. The options of `prepare.py`, which are also the keys of `request.md`: `--roles`, `--max-batches`, `--parallel`, `--analyst-effort`, `--curator-effort`, `--curation plan|batches`, `--language`, `--range`, `--speakers`, `--sensitivity` and `--ignore-region`, plus `--estimate` and `--ignore-agent-limit`. The keywords `resume` and `latest`. The verifier, now `check_environment.py` with `--install-agents` and `--apply-permissions` (a file with the old name ran it until 2.0), with `[MISSING]`/`[WARN]` and its JSON in English (`ready`, `actions`, `items`, `state`, `step`…). The module `scripts/va/environment.py` (re-exported under its old name until 2.0), the reference files (`contracts.md`, `troubleshooting.md`, `parameters.md`, `without-workflow.md`) and the files of `docs/` (`plan.md`, `design-agentic.md`, `design-deterministic.md`). The error codes (`missing_vtt`, `invalid_request`…), the states of `status.json` (`ready`, `partial`, `error`…) and the `range` key of `run.json` changed without aliases: they are output, and nothing outside the skill reads them. The vocabulary of the agents stayed in Portuguese until 2.0: the names of the run files, the ledger and report templates, and the labels of `objective.md` and of the batches.
- **English only (2.0.0):** every Portuguese alias went, with no compatibility shim: the flags, the request file, folder, headings, keys and values, the keywords, the words of the speaker count, the old verifier file and the old module name. A Portuguese input is now an ordinary unknown one. The vocabulary of the agents became English: the final report is `final.md` (on resume, the previous one becomes `final.previous.md`), the folder of a discarded attempt `_discarded/` and the run's copy of the subtitles `subtitles.vtt`; the ledger (`Integrated through batch: N of B · Type · Language` and its sections), the prompt, the batch report and the final report templates, the headings and keys of `objective.md`, the labels of the batch files (always English, `render-1.3`, with the revisit marker `(revisit of Fxxxx)`) and the stage names of the progress. The default report language is `en`: `SKILL.md` passes `language` when the objective is in another language, and Claude talks to the user in the user's language and maps the answers to the English values. The generated VTT marks an unknown speaker `SPEAKER_?` and has an English NOTE line (transcript render `r3`: the subtitles are rendered again from the cache, nothing is transcribed again). `workflow_args` is `schema_version` 2 and a workflow saved by 1.x refuses it, so after the update the setup (`--install-agents`) must run again. `run.json` is `va.run/2`: a resume of a run made by 1.x stops with `run_too_old` (exit code 2) and changes nothing, and a new analysis of the same videos reuses the frames and the transcription from the cache. The fixture ids of the real-video tests became English too (the table for `tests/fixtures.local.json` is in `docs/development.md`).

- **Masked text (`dedup-1.3`, `render-1.4`):** a text that is selected and unselected with the mouse again and again recurs like a speaker ring, so the recurrence criterion masks it, and an edit made there gave no frame. The mask stays, and a block in which nothing else keeps changing (no webcam, no video) is now compared apart, without the even change of the background: an edit becomes a frame, a selection does not. `frames.json` records these blocks (`masked_blocks`), the batch shows them in a `Masked:` line, and the analyst's role says how to read it. `--no-block-compare` (manual use) turns the comparison off. The thresholds come from synthetic scenes. Four public recordings were measured afterwards, then 29 more, and what they changed is in `tests/data/calibration.md`, section 10 (the last of it: a highlight is noted in `masked_blocks` only when it stays for the settling time).
- **Two runs, one list (`dedup-1.4`):** the comparison of the masked text also let go a few short states of the screen
  that the engine without it keeps. The engine now runs twice over the same decode, with and without the comparison,
  and the frames of the second run that show a state which the first has no image of at that time are added
  (`"origin": "plain"` in `frames.json`). The batches, the prompts and the roles stay as they are. `--no-union`
  (manual use) turns it off, and so does `--no-block-compare`. The rule and its limits are in
  `docs/design-deterministic.md`, section 3.7.

## Context

Today each video+subtitles analysis makes Claude write an ad hoc script (extract frames, match them with the subtitles, read everything), and that wastes tokens for nothing. The `video-analysis` skill makes the process fixed:

1. **Deterministic scripts** extract only the unique frames (a cursor-only change counts as a duplicate), each with the time interval it represents, and associate that interval with the speech in the `.vtt` of the same name.
2. **Agentic analysis on demand**: a Workflow drives batches **in sequence per video**. **Opus** builds the prompt of each batch and curates the context that is carried forward. **Sonnet** only executes the prompt: it reads frames and subtitles and writes the report.

Decisions made with you:
- Loop driven by a **Workflow script**; if the Workflow tool does not exist in the session, the main agent drives it through the Agent tool.
- Video types: **screen recording, recorded meeting and slides/lecture**.
- Output in a **central folder**, `C:\Users\joana\video-analysis\`, with a cache per video and one folder per analysis.
- Opus sees a **contact sheet of thumbnails** of the next batch to steer the prompt.
- **Permissions**: I may add Read/Write/Edit rules restricted to the central folder in `~/.claude/settings.json`. I show the exact snippet before writing it.
- **Effort**: `high` for the Sonnet analyst and for the Opus curator, both adjustable by an option.

Environment checked:
- Python 3.14.5 (`python`), numpy 2.4.6, Pillow 12.2.0, pytest 9.0.3, Node 24 and ffmpeg/ffprobe 8.1.2 on the PATH.
- **No OpenCV**, and nothing new will be installed.
- Claude Code 2.1.220, which supports `${CLAUDE_SKILL_DIR}`.
- 8 CPUs, so the Workflow runs up to 6 agents at the same time.
- Console in cp1252, so the scripts force UTF-8.
- `~/.claude/agents/` does not exist yet, so agents created in this session only load in a new session.

What is reused: in September, a session already wrote for you `frames.py` (ffmpeg + numpy, 2 fps, webcam mask), a script that prepares the windows of frames and a workflow script for the videos. They are in `C:\Users\joana\AppData\Local\Temp\claude\C--Users-joana-Videos\7f3a9c2e-1b4d-4e8a-9c6f-2d5e8a1b3c4f\scratchpad\`.
- Lesson 1: Sonnet skipped 17 to 38 frames in windows of 50. Hence the batches of ~20 frames with a check of `frames_seen`.
- Lesson 2: the quota ran out. Hence the lean curation and the minimal returns.
- The old outputs serve as a regression baseline; for example, the QA review meeting (`qa_review_1405`) produced 128 frames.
- Since the Temp folder may be cleaned up, the first wave copies this data.

## Architecture

```
/video-analysis <videos|folder> <objective> [options]   |   /video-analysis resume [run_id]     |   /video-analysis setup
      │
      ▼ MAIN AGENT — lightweight orchestrator: never opens frames, batches, transcript, prompts, ledger or batch reports
 1. Write ~/video-analysis/requests/request.md (videos + verbatim objective + options; avoids quotes in the shell)
 2. Bash  python "${CLAUDE_SKILL_DIR}/scripts/prepare.py" --request … [--estimate] → 1 JSON (summary + workflow_args)
      │     DETERMINISTIC, with a cache per video: unique frames with interval → .vtt → alignment → batches of ~20 frames
      │     → batch_NNN.md (timeline for the LLM) + contact sheet sheet_NNN.jpg + transcript.md + summary.json
 3. Workflow(scriptPath = …/workflow/video-analysis.js, args = workflow_args)              → runs in the background
      │  per video (up to 3 videos in parallel; the batches of a video always in series):
      │    Opus INIT   reads objective + whole transcript + summary → ledger.md (per-batch plan) + prompt of batch 1
      │    for each batch n:
      │      Sonnet    reads prompt n + batch_n.md + ALL the images of the batch → reports/batch_n.md → {frames_seen, …}
      │      Opus NEXT reads ledger + report n + batch_{n+1}.md + contact sheet n+1 → rewrites the ledger (curation) + prompt n+1
      │    Opus FINAL  ledger + reports → report.md of the video
      │  2+ videos → Opus CROSS → combined report.md
 4. Notification → presents only the returned summaries (≤120 words per video) + paths of the reports
```

Where tokens are saved:
- Only unique frames go to analysis. The September baseline discarded 66% to 91% of the samples, and the revisit reuses screens that come back.
- Opus never recopies deterministic data: its prompt cites the path of `batch_NNN.md`.
- The transcript is read only once, in the INIT, and distilled into the ledger. The ledger has up to 1,500 words and is rewritten at every batch.
- The agents have minimal tools, so the system prompt is small, and they give back tiny structured returns.
- The per-stage cache avoids re-extracting frames when you ask a new question about the same video.
- The main agent only sees the `prepare.py` JSON and the final summaries.

### Where each thing lives

```
C:\Users\joana\.claude\skills\video-analysis\
  SKILL.md · setup.md · check_environment.py            (the verifier at the root, as in your other skills)
  scripts\prepare.py · calibrate.py · explain.py
  scripts\va\     __init__ (versions + default parameters), common, contracts, probe, ffmpeg_io, dedup, extract,
                  vtt, align, batching, render, sheets, cache, discover, runs, environment
  workflow\video-analysis.js
  agents\video-analysis-curator.md · video-analysis-analyst.md     (canonical; the setup copies them to ~/.claude/agents)
  reference\without-workflow.md · troubleshooting.md · contracts.md · parameters.md
  docs\design-deterministic.md · design-agentic.md               (full specs from the design agents)
  tests\          pytest (unit, synthetic, real fixtures) + synth.py + data\ + harness.mjs + check_run.py
C:\Users\joana\.claude\agents\video-analysis-{curator,analyst}.md  (installed by the setup)
C:\Users\joana\video-analysis\
  cache\<slug>-<fp8>\      cues-<h8>\ · frames-<h8>\ (F0001_hhmmss.jpg, frames.json, samples.csv) ·
                           batches-<h8>\ (batch_NNN.md/.json, sheet_NNN.jpg, overview.jpg, transcript.md, summary.json, timeline.json)
  runs\<YYYYMMDD-HHMMSS>-<slug>\   request.md, objective.md, run.json, prepare.json, status.json, report.md (combined)
                                   <video-slug>\{ledger.md, report.md, prompts\, reports\}
  requests\ · roles\ (copy of the roles for inline mode) · logs\ · debug\ · tmp\
```

## Deterministic layer (Python: ffmpeg + numpy + Pillow, no new dependencies)

**Extraction** (`va/extract.py`, `va/dedup.py`):
- Two ffmpeg processes run in sync:
  - **A** produces 2 fps in grayscale at 640×360 for the analysis;
  - **B** produces JPEG on the same grid, already at the output size (longer side 1568, ~160 KB).
- Python writes only the chosen JPEGs.
- `-skip_frame:v noref` makes the extraction up to 30% faster on H.264 with B-frames.
- `fps=…:round=near` gives exact timestamps, including on variable frame rate (VFR) video.
- Measured on this machine: ~0.06× real time on Teams 1080p16 and ~0.15× on 1080p60.

**Comparison**:
- Always against the **last kept frame**, so that slow changes and typing accumulate.
- The difference uses two thresholds (16/40) and connected components on a grid of cells.
- **Cursor**: up to 3 compact components the size of a pointer count as a duplicate. The size is 0.045 × the height, ≈49 px at 1080p, which covers 150% scaling. This includes the old and the new position merged and the blinking text cursor.

**Hot regions** (webcam, speaker ring, timers):
- The mask is computed per window of ±30 s.
- The window is cut at layout changes (gallery ↔ shared screen), so that the mask does not hide content of the shared screen.
- There are 3 criteria with hysteresis: continuous local activity, total activity and recurrence per minute.

**Stabilization**:
- A change only becomes a frame after 1 s of stability.
- During continuous scrolling or typing, "motion" frames come out at an interval growing from 4 to 30 s.
- A tooltip that appears and disappears goes back to counting as "same".
- **Revisit**: a screen equal to one of the last 16 (within 10 min) reuses the earlier image.
- In camera footage, the extraction degrades gracefully to ~2 frames/min (heartbeat).

**Intervals**: each frame has `start` (when the change began), `captured_at` (the instant of the image) and `end` (the start of the next one). The intervals are contiguous and cover the whole video, with times in integer ms.

**Subtitles** (`va/vtt.py`):
- Covers the 4 styles found on your disk:
  - WhisperX, with `SPEAKER_00:`;
  - Teams, with `<v Name>`, UUID and overlapping cues;
  - plain;
  - without hours (`MM:SS.mmm`), including with a format change after 1 h.
- Handles BOM, CRLF, NOTE/STYLE blocks, tags and HTML entities.
- Merges a repetition into the cue right before it, of the same speaker, and "rolling" captions (cues without a speaker); never cues of different speakers.
- Splits long Whisper cues and marks the time as approximate (≈).

**Alignment and batches** (`va/align.py`, `va/batching.py`):
- A cue belongs to a frame when it overlaps the frame's interval.
- Each batch has at most 20 frames, 8,000 characters of speech and 15 min.
- The cut falls preferably on a scene change or a silence. A small tail is merged into the previous batch.

**Outputs**:
- `batch_NNN.md` (format in the design):
  - header with the speaker legend and the path of the contact sheet;
  - per frame: id, interval, absolute path of the image and cues;
  - each cue is printed once per batch and, after that, only referenced as `↳ C0123`.
- Contact sheet `sheet_NNN.jpg`: ~1,560×780, ≈1.5k tokens, with id and time on each thumbnail.
- `overview.jpg`: one thumbnail per batch.
- `transcript.md`: paragraphs per speaker, in the format `[hh:mm:ss · F… · B…]`.
- `summary.json`, `frames.json`, `cues.json`, `timeline.json` and `samples.csv` (diagnostics) also come out.

**Per-stage cache**:
- Each stage has a parameter key: `cues-<h8>`, `frames-<h8>`, `batches-<h8>`.
- Changing the batch size does not re-extract frames.
- Lock with heartbeat; `--gc` deletes old entries.

**Diagnostic tools**: `calibrate.py` (parameter sweep without decoding again) and `explain.py` (panel "why this frame was kept or ignored").

## Agentic layer

### Workflow `workflow/video-analysis.js`

**Input and returns**:
- The input is `workflow_args` v2 (see Unified contract; v1 until 1.x).
- Structured returns (schema) of each agent:

  | Agent | Fields |
  |---|---|
  | INIT | `status, ledger_path, prompt_path, video_type, focus` |
  | analyst | `status ok\|partial\|failed, report_path, frames_seen, frames_missing[], notable` |
  | NEXT | `status, integrated_through, coverage[{batch,state}], prompt_path, focus, carried` |
  | FINAL and CROSS | `status, report_path, answered, summary ≤120 words` |

**Integrity**:
- `frames_seen` must match `batch_images`. If it does not, there is 1 "complement" retry with the ids that were missing.
- The NEXT also audits whether the report covers all the frames of the batch.

**Failures**:
- Each agent has up to 2 attempts.
- A batch that fails becomes a "gap", reported to the following NEXT.
- If the curation fails, the analyst receives a contingency prompt.
- Two consecutive failures of the same role stop the video. The files are kept for resuming.

**Resume from files**: the ledger header `Integrated through batch: NNN` makes each step idempotent.

**Roles**:
- `agents` mode: uses `agentType`.
- `inline` mode: default subagent with `model`, and the prompt says to read the role in `roles/…md`.
- The main agent chooses according to whether the types appear in the list of available agents.

**Guards**:
- Above 80 estimated agents, the main agent confirms with you before launching.
- Above 800, the Workflow refuses (its ceiling is 1000).
- Workflow restrictions respected: literal `meta`, no `Date`, `Math.random` or file access.
- Phases in `/workflows`: Plan · Batches · Report · Synthesis.

### Curator — `video-analysis-curator` (Opus)
- **Frontmatter**: `tools: Read, Write, Edit, Grep` · `model: opus` · `effort: high` · `maxTurns: 40`.
- **Modes**: INIT, NEXT, FINAL, CROSS.
- **Ledger** (≤1,500 words):
  1. Interpreted objective
  2. Map and plan
  3. Batch report contract
  4. Accumulated context
  5. Open threads
  6. Consolidated findings `[batch · hh:mm:ss · Fxxxx]`
  7. Gaps
  8. Curation log
- **Batch prompt** (≤450 words): objective of the batch, what the analyst needs to know (≤150 words), focus by id or time, questions Q1–Q6, format and up to 2 reference frames.
- **Rules**:
  - never copy the timeline or the speech; cite the path;
  - the contact sheet is only for planning, without describing frames;
  - context goes in only if it changes the reading of the batch;
  - the same contract in all batches.
- **Specialization by type of video**:
  - screen: step by step, typed values, errors;
  - meeting: speakers, decisions and pending items, speech × screen;
  - slides: title and points, what the presenter adds.

### Analyst — `video-analysis-analyst` (Sonnet)
- **Frontmatter**: `tools: Read, Write` · `model: sonnet` · `effort: high` · `maxTurns: 24`.
- **Steps**:
  1. Reads the prompt and the timeline.
  2. Opens ALL the images of the batch, in order, in blocks of 8–10 parallel Reads, without reopening.
  3. Writes the report.
  4. Returns the status.
- **Default report contract**:
  1. Timeline: frame | interval | screen | speech | relation (confirms, complements, diverges, screen only, speech only)
  2. Answers
  3. Findings for the objective `[Fxxxx · hh:mm:ss]`, with confidence
  4. To carry forward
  5. Uncertainties and corrections (of the subtitles too)
  6. Alerts
- **Rules**: inference always marked; illegible text recorded as "illegible"; sensitive data never copied; up to 1,000 words per 20 frames.

### SKILL.md (≤180 lines)
- **Frontmatter**:
  - `name`;
  - `description` with triggers such as frame by frame, against the subtitles, meetings, resume and `setup` (planned in Portuguese, with about 950 characters; English since 2026-11-04);
  - `argument-hint`;
  - `allowed-tools`: Bash for `prepare.py` and `check_environment.py`, and Write in `~/video-analysis/requests/*`.
- **Commands**: analysis, `resume [run_id]` and `setup`.
- **Options**: `--max-batches`, `--range hh:mm:ss-hh:mm:ss`, `--parallel`, `--analyst-effort`, `--roles` and `--language`.
- **Flow of the main agent**:
  1. Interprets the request. Asks only if the objective or the video is missing.
  2. Chooses the roles mode.
  3. Writes `request.md`.
  4. Runs `prepare.py --estimate`. Above 400 s, runs the prepare in the background (the Bash limit is 600 s).
  5. Runs `prepare.py`.
  6. Calls the Workflow with `script_path` and `workflow_args` without editing, replies in at most 3 lines and ends the turn.
  7. On the notification, presents the results.
- **Fallback**: without the Workflow tool, `reference/without-workflow.md` has the same 7 prompt templates for the Agent tool, with the return in 1 JSON line.

## Unified contract (prevails over the specs in `docs/` when there is a conflict)

1. **`workflow_args` v2** (`schema_version` 2 since 2.0; v1 before) follows the format of the agentic design, with two changes:
   - `cache_dir` becomes **`batches_dir`**, which holds `batch_NNN.md`, `sheet_NNN.jpg`, `transcript.md`, `summary.json` and `overview.jpg`;
   - `batch_frames` becomes **`batch_images`**: how many images to open per batch. Revisits within the same batch do not count.

   Fields: `schema_version, run_id, run_dir, objective_path, roles_dir, roles_mode, language, options{max_batches, max_parallel_videos=3, analyst_effort=high, curator_effort=high, curation=plan}, combined_exists, videos[{slug, title, duration, n_frames, batches_dir, out_dir, batch_images[], start_batch, todo_batches[], earlier_partial[], ledger_exists, start_prompt_exists, final_exists}]`. All paths are absolute and use `/`.
2. **`prepare.py`**:
   - The main input is `--request <md>`, with the sections `# videos`, `# objective` and `# options`.
   - Options accepted in the request: `roles, max_batches, parallel, analyst_effort, curator_effort, language, range, speakers, sensitivity, ignore_region`. The last two are for the main agent to repeat the extraction with the region suggested by the density warning.
   - Once used, the request is moved to the run folder; on an error, it is renamed to `request.error.md`.
   - `--estimate` does not consume the request.
   - Direct inputs with `--objective-file` still work for manual use.
   - `--resume <run_id|run_dir|latest>` follows the DL-11 semantics of the agentic design.
   - `range` creates its own batches stage over the cache of the whole video: batches numbered 001… within the segment, with the frame ids preserved.
3. **Output JSON**: the fields of the deterministic design, plus `run_id`, `script_path`, `estimate{batches, agents, seconds}`, `env{permissions_ok, agents_current}` and `workflow_args`.
   - An error comes out as `{"ok": false, "error": {"code", "detail"}}`.
   - Exit codes: 0 ok, 2 input, 3 environment, 4 video failed, 130 interrupted.
4. **Roles**:
   - On every run, `prepare.py` copies `agents/*.md` to `<workspace>/roles/`.
   - If the requested mode is `agents` but the copies in `~/.claude/agents/` are not identical, it demotes it to `inline`.
5. **Missing VTT**:
   - Raises an error listing candidates, with a suggested `Rename-Item`, by the strict same-name rule.
   - `--vtt` only works with 1 video.
   - In a folder, `--skip-missing` skips the videos without subtitles.
6. **Open questions of the designs, resolved**:
   - curator with Grep: yes;
   - confirmation above 80 agents;
   - FINAL runs on Opus;
   - revisit enabled;
   - 2 fps with 1 s stabilization;
   - labels of `batch_NNN.md` in the language detected in the subtitles (always English since 2.0);
   - `zoom.py` is left for v2.

## Permissions and setup

**Permission rules**:
- Merge into `C:\Users\joana\.claude\settings.json`, which today has no `permissions` block.
- `enabledPlugins` and the rest stay as they are, with a backup in `settings.json.bak-<date>`.
- I show the snippet in the chat before writing it:
  ```json
  "permissions": { "allow": [
    "Read(~/video-analysis/**)", "Edit(~/video-analysis/**)", "Write(~/video-analysis/**)",
    "Read(//c/Users/joana/video-analysis/**)", "Edit(//c/Users/joana/video-analysis/**)", "Write(//c/Users/joana/video-analysis/**)"
  ]}
  ```
- The two spellings stay until the E2E shows which one Windows accepts. Then I remove the one that does not work.

**`/video-analysis setup`**:
- Follows the pattern of your template skill: `setup.md` + `check_environment.py [--json] [--install-agents] [--apply-permissions]`, with `[OK]/[MISSING]/[WARN]` output.
- Checks: Python ≥3.10, ffmpeg and ffprobe, numpy and Pillow, writable central folder, permission rules, and whether the installed agents are identical to the canonical ones.
- `--install-agents` creates `~/.claude/agents/` and copies the two roles.
- Restart warning: a new agent only loads when Claude Code opens. Until then the skill runs in `inline` mode, which works the same and spends a little more per agent.

## Implementation with Opus subagents (I only orchestrate)

Every file is written by subagents with `model: "opus"`. I launch the waves, check the reports and pass on corrections. Each subagent reads this plan (the unified contract prevails) and the corresponding section in `docs/`.

| Wave | Subagent (Opus) | Deliverable | Acceptance |
|---|---|---|---|
| 0 | Specs + foundation | Extracts the final reports of the two design agents to `docs/design-*.md`. Creates `scripts/va/{__init__,common,contracts}.py`, `tests/conftest.py` and `pytest.ini`. **Copies the September baseline** and short excerpts of your real VTTs to `tests/data/` (they stay only on your machine) | importable modules; data copied |
| 1 ∥ | Frames | `va/{probe,ffmpeg_io,dedup,extract}.py`, `calibrate.py`, `explain.py`, `tests/synth.py` + tests | synthetic ground truth; determinism |
| 1 ∥ | Subtitles and batches | `va/{vtt,align,batching,render,sheets}.py` (includes `overview.jpg`) + tests | excerpts of the 4 styles + edge-case file; golden test of `batch_NNN.md` and `transcript.md` |
| 1 ∥ | CLI and infra | `va/{cache,discover,runs,environment}.py`, `prepare.py`, `check_environment.py` + tests with simulated stages | hard names (NFD, ’, double spaces, `[KPI]`); request, resume and estimate |
| 1 ∥ | Workflow | `workflow/video-analysis.js`, `tests/harness.mjs` (mocks of `agent`/`parallel`), `tests/check_run.py` | all the harness scenarios; restrictions lint clean |
| 1 ∥ | Roles | `agents/video-analysis-curator.md`, `agents/video-analysis-analyst.md` | return fields equal to the schemas; ≤3k and ≤2k tokens |
| 1 ∥ | Docs | `SKILL.md`, `setup.md`, `reference/*.md` | ≤180 lines; description ≤1,024 characters; fallback templates equal to the JS ones |
| 2 | Integration and calibration | `prepare.py` end to end on the 5 fixtures; calibration loop; freezes the parameters and records them in `tests/data/calibration.md` | Verification 1–4 |
| 3 ∥ | Review | Checks the contracts end to end (prepare ↔ args ↔ JS ↔ roles ↔ fallback ↔ SKILL), runs pytest and harness, fixes | all green |
| 3 ∥ | Setup | `--install-agents`, then `--apply-permissions` (after I show you the snippet) | setup without `[MISSING]` |
| 4 | E2E | I launch the skill; subagents check and fix | Verification 6 |

## Verification

1. **Unit pytest** (without ffmpeg):
   - VTT parser with real excerpts of the 4 styles and a synthetic edge-case file;
   - alignment: boundaries, overlap, a cue that spans batches;
   - batches;
   - numpy analyzer;
   - golden test of `batch_NNN.md` and `transcript.md`.
2. **Synthetic videos with ground truth** (Pillow → x264):

   | Scenario | Expected |
   |---|---|
   | only the cursor moves | 1 frame |
   | typing | 1 to 4 frames |
   | slides with camera | frames at 0/20/30/45/70 s |
   | meeting with a layout change | frames at 0/10/25/40/80/90/105 s, with no mask leakage |
   | scrolling | ≤5 "motion" frames |
   | tooltip and clock | ignored |
   | camera | ≤4 heartbeat frames |
   | VFR variant | the same times |

3. **Real fixtures**:
   - `qa_review_1405` (a QA review meeting): between 50 and 128 frames, with recall ≥90% of the significant frames of the baseline (±2 s), plus a panel of the differences for review;
   - `delivery_deadline`: 98 cues, ≤15 frames/min, JPEG ≤500 KB;
   - `delivery_goal` (Teams): ≥2 speakers and overlapping cues;
   - `first_vm_launch` (a Retina `.mov` whose path has accents): output 1568×1018;
   - performance: `dashboard_demo` (28 min, 60 fps) ≤0.15× real time, Teams ≤0.06×, warm cache ≤2 s, RAM ≤400 MB.
4. **Determinism**: two executions with `--force all`, synchronized × sequential extraction and `--jobs 1` × `2` produce JSON, MD and JPEG identical byte for byte.
5. **`node tests/harness.mjs`**:
   - happy path;
   - analyst that skips frames;
   - curation that fails;
   - two consecutive failures;
   - resume;
   - video already finished;
   - 3 videos with parallelism 2;
   - CROSS;
   - size guard;
   - roles modes.
6. **E2E in this session** (inline mode):
   - Command: `/video-analysis C:\Users\joana\Downloads\delivery_deadline.mp4 Explain the "delivery deadline" indicator: what it measures, where each cited figure comes from and what appears on screen when each source is mentioned --max-batches 2`.
   - Expected: 5 agents (INIT, A1, N2, A2, FINAL) and **no permission request**.
   - `check_run.py` must approve:
     - the ledger evolves;
     - the prompts cite `batch_NNN.md` without copying cues;
     - the reports cover all the frames;
     - `report.md` answers the objective.
   - Then, `resume latest --max-batches 3` must run without INIT and integrate batch 3.
7. **New session** (you open it): the same command with `--roles agents`, to validate `agentType` + `schema` + `model` and compare the tokens with inline mode.

## Risks and mitigation
- **Syntax of the permission rules on Windows**: the E2E is blocking, and `prepare.py` reports `permissions_ok=false`.
- **`${CLAUDE_SKILL_DIR}` with backslashes or quotes in `allowed-tools`**: in the worst case, you approve once with "don't ask again".
- **Workflow refusing a `scriptPath` outside the session folder**: the main agent passes the script inline.
- **The cursor tolerance hides tiny changes** (one digit, up to ~4 characters). This is by design: they accumulate against the last kept frame, and `--sensitivity high` reduces the effect.
- **The grayscale difference does not see a color change with the same brightness**: it is documented.
- **Long videos are expensive and slow**: a 55-min meeting gives ≈50 batches, ≈100 agents, hours in series. Mitigation: confirmation above 80 agents, `--range` and `--max-batches`.
- **API rate limits**: `--parallel 1`.
- **Prepare above 600 s**: runs in the background, guided by `--estimate`.

## Out of scope (v2)
- "Coverage by relevance": the curator skips batches unrelated to the objective. It is the biggest gain in long meetings.
- Curation every 2 batches in homogeneous segments.
- Parallel chapters for a long video.
- `zoom.py`: native-resolution crop for tiny text.
- Difference in color too.
- Packaging as a plugin, to register the agents without copying or restarting.
