# video-analysis

[![tests](https://github.com/rmmaf/video-analysis-cc/actions/workflows/tests.yml/badge.svg)](https://github.com/rmmaf/video-analysis-cc/actions/workflows/tests.yml)

A Claude Code skill that analyses videos frame by frame against their subtitles: screen recordings, recorded
meetings (Teams, Zoom) and lectures with slides. You give an objective, such as "list the decisions and who
is responsible", and get a report per video in which each finding cites the frame and the time behind it.

**Version 2.0.0** · Windows, macOS and Linux · Python 3.10+ · ffmpeg 5.1+ · Claude Code with the Workflow
tool

## Overview

- **Unique frames only.** Cursor motion, tooltips and clocks do not count, and a screen that comes back
  reuses its earlier image. On two recorded meetings, 95% to 96% of the samples were discarded
  ([benchmarks](docs/benchmarks.md)).
- **Speech per frame.** Reads the `.vtt` of the same name (WhisperX, Teams or plain) and links each frame
  to the speech of the interval it covers.
- **Local transcription.** A video without subtitles is transcribed on the machine with WhisperX, speakers
  included with a free Hugging Face token. The `.vtt` stays next to the video. No Docker.
- **Batched analysis.** Batches of up to 20 frames: an Opus curator plans, a Sonnet analyst examines each
  batch. One `final.md` per video, plus a combined one for two or more videos.
- **Cache.** A new question about the same video extracts nothing again.
- **Webcam masking (optional).** With DeepFace, each webcam is left out of the comparison only while it is
  on screen.

Reports are written in the language of the objective (`--language` overrides it; `en` when in doubt).

## How it works

Python keeps only the frames that changed and aligns the subtitles to them; a Claude Code Workflow then has
an Opus curator and Sonnet analysts read them, in batches of up to 20 frames.

```mermaid
flowchart TD
    A["Call to /video-analysis"] --> B["request.md<br/>videos, objective and options"]
    B -->|"no .vtt"| T["transcribe.py<br/>WhisperX on the machine, .vtt next to the video"]
    T --> C
    B --> C["prepare.py<br/>unique frames, subtitles, alignment and batches"]
    C --> D[("cache per video")]
    C --> E["Workflow"]
    E --> F["Opus curator<br/>plan in the ledger and prompt of batch 1"]
    F --> G["Sonnet analyst<br/>frames and speech of a batch"]
    G -->|"next batch"| G
    G -.->|"per-batch curation"| H["Opus curator<br/>prompt of the next batch"]
    H -.-> G
    G --> I["Opus curator<br/>final.md of the video"]
    I --> J["Opus curator<br/>combined final.md, with 2+ videos"]
```

<details>
<summary><b>The two layers, step by step</b></summary>

1. **Deterministic layer** (`scripts/`, Python). `prepare.py` first transcribes a video without subtitles
   (`scripts/transcribe.py`, WhisperX in its own environment, in checkpointed blocks of about 10 minutes)
   and, with DeepFace, maps the webcams over time (`scripts/webcam_mask.py`). It then decodes the video
   once at 2 samples per second, compares each sample in grayscale with the last frame kept, and keeps
   only what changed, as JPEGs of 1568 px on the longer side. Finally it aligns the subtitle cues to the
   frames and writes the batches: a timeline, a contact sheet and the transcript.
2. **Agentic layer** (`workflow/`, `agents/`). A Claude Code Workflow runs each video's batches in series,
   up to 3 videos in parallel. The curator plans in a ledger, the analyst opens every image of a batch and
   writes its report, and the curator writes the video's report and the synthesis.

</details>

<details>
<summary><b>What a video costs in agents, and what each agent reads</b></summary>

The main agent never opens frames or batch reports, only the JSON from `prepare.py` and the final
summaries; only unique frames reach the analyst; the curator reads the transcript once, into the ledger.
A video costs one agent per batch plus two (plan and report), and two or more videos one more for the
combined report; `--curation batches` roughly doubles that. Above 80 agents the skill asks; above 800 it
refuses.

</details>

## Requirements

Python 3.10+, ffmpeg and ffprobe 5.1+, numpy and Pillow, and Claude Code with the Workflow tool. The setup
makes the WhisperX environment that transcribes a video without subtitles; a Hugging Face token (speakers)
and DeepFace (webcams) are optional.

<details>
<summary><b>Versions, sizes and install commands</b></summary>

| item | version | notes |
|---|---|---|
| Claude Code | skills and the Workflow tool | without Workflow: [`reference/without-workflow.md`](reference/without-workflow.md) |
| Python | 3.10+ | `python` on Windows, `python3` on macOS and Linux |
| ffmpeg and ffprobe | 5.1+ | tested on 8.1 |
| numpy, Pillow | 1.24+, 9.1+ | no OpenCV |
| uv | recent | creates the transcription environment |
| WhisperX | 3.8.6 with PyTorch 2.8, in its own Python 3.12 environment | made by the setup; about 6.5 GB with the models. Not on Intel Macs |
| MLX Whisper (Apple silicon) | 0.4.3 with MLX 0.32.5, in the same environment; macOS 14+ | made by the setup on a Mac with Apple silicon: Whisper on the GPU |
| Hugging Face token (optional) | free Read token, with `pyannote/speaker-diarization-community-1` accepted | separates the speakers |
| DeepFace (optional) | 0.0.104, in its own environment | the webcam timeline; about 350 MB |

Install commands for each system (winget, Homebrew, apt, dnf, pacman), with the caveats of Ubuntu 22.04
and Fedora: [`setup.md`](setup.md#step-1--tools-python-and-ffmpeg), step 1. `check_environment.py` checks
the versions.

</details>

## Installation

Clone into the Claude Code skills folder, under the name `video-analysis`:

```bash
git clone https://github.com/rmmaf/video-analysis-cc.git ~/.claude/skills/video-analysis
```

```powershell
git clone https://github.com/rmmaf/video-analysis-cc.git "$env:USERPROFILE\.claude\skills\video-analysis"
```

Then, in Claude Code:

```text
/video-analysis setup
```

Reopen Claude Code afterwards, so it loads the agents and the workflow, and start with `--max-batches 1`:
it shows that the run does not ask for permission at every frame.

<details>
<summary><b>What the setup asks, and what it writes</b></summary>

- It goes one item at a time (dependencies, central folder, agents and workflow, permission rules,
  transcription, and optionally the Hugging Face token and DeepFace) and changes nothing without your
  confirmation. The token you save yourself, in your own terminal.
- What it writes outside the central folder, and how to undo each item:
  [`setup.md`](setup.md#what-the-setup-writes-and-the-one-secret).

</details>

<details>
<summary><b>Updating, and moving from 1.x to 2.0</b></summary>

```bash
git -C ~/.claude/skills/video-analysis pull
```

```powershell
git -C "$env:USERPROFILE\.claude\skills\video-analysis" pull
```

Then run `/video-analysis setup` again: it copies the agents and the workflow again when they changed.

**From 1.x to 2.0** the setup is required: the workflow saved by 1.x refuses the arguments of 2.0. Version
2.0 is English-only: the Portuguese names of 1.x are gone, and a run made by 1.x cannot be resumed (start a
new analysis: the cache is reused).

</details>

## Usage

```text
/video-analysis "C:\Videos\meeting.mp4" List the decisions made and who is responsible for each one
/video-analysis "~/Movies/lectures" Summarize each lecture in numbered steps --max-batches 2
/video-analysis "~/Videos/demo.mp4" What error shows on screen when they talk about the deploy? --range 00:10:00-00:20:00
/video-analysis resume
```

- **Paths in quotes**, so folders and names with spaces are recognized.

<details>
<summary><b>Subtitles, video formats, the flow of a run, resume, languages</b></summary>

- **Subtitles:** `meeting.mp4` uses `meeting.vtt` from the same folder. Without it, the skill asks how many
  people speak and transcribes the video. Say it in the call ("3 people speak", `--num-speakers 3`) and
  nobody is asked; answer "Not sure" and an agent counts the people in 12 screenshots.
- **Formats:** `.mp4`, `.mkv`, `.mov`, `.webm`, `.m4v`, `.avi`, `.wmv`, `.mpg`, `.mpeg`, `.ts`, `.m2ts`,
  `.flv`.
- **Flow:** the skill writes the request and estimates the time; `prepare.py` transcribes, extracts and
  batches, or reuses the cache; the Workflow runs in the background, about 4 minutes per batch, and the
  skill shows each video's summary and the path of the reports.
- **`resume`** continues an interrupted run (Claude Code closed, quota, error): only the batches without a
  finished report run again.
- **Any language:** the objective, and the conversation, can be in any language; the skill answers in it.
  The options and the keywords are always the English ones.

</details>

### Options

The ones used most: `--max-batches N` tests an objective on the first batches, `--range hh:mm:ss-hh:mm:ss`
analyses one segment, and `--num-speakers N` skips the question asked before a transcription.

<details>
<summary><b>All 18 options</b></summary>

| option | default | effect |
|---|---|---|
| `--max-batches N` | all | only batches 1 to N of each video, to test the objective |
| `--range hh:mm:ss-hh:mm:ss` | whole video | only that segment, with its own batches |
| `--parallel N` | `3` | videos in parallel; `1` against rate limits |
| `--curation plan\|batches` | `plan` | `batches`: the curator also writes each batch's prompt, carrying the context forward (≈ 2× the cost) |
| `--analyst-model opus\|sonnet\|haiku\|fable` | `sonnet` | model of the analyst of each batch |
| `--analyst-effort low\|medium\|high\|xhigh\|max` | `high` | `medium` costs ~13% less and answers less completely |
| `--curator-model opus\|sonnet\|haiku\|fable` | `opus` | model of the curator (plan, per-batch curation, reports, synthesis) |
| `--curator-effort low\|medium\|high\|xhigh\|max` | `high` | effort of every curator call: plan, per-batch curation, reports, synthesis |
| `--roles agents\|inline` | automatic | `inline` passes the roles in the prompt and costs a little more |
| `--language xx` | the objective's | language of the reports |
| `--speakers "SPEAKER_01=Name;…"` | — | real names of the speakers in the subtitles |
| `--num-speakers N` | asked | for the transcription: `3`, `2-4`, `4+`, `auto`, or `1` (no separation); per video, `v1=3; v2=auto` |
| `--whisper-model NAME` | by hardware | `large-v3-turbo` on a CPU and on a Mac (on the GPU, with MLX), `large-v3` on an NVIDIA GPU (GTX 9xx/10xx use the CPU) |
| `--audio-language xx` | `auto` | spoken language, for the transcription |
| `--sensitivity low\|normal\|high` | `normal` | `high` catches smaller changes and yields more frames |
| `--ignore-region x,y,w,h` | — | a region, in fractions of the frame, left out of the comparison: webcam, clock |
| `--ignore-timeline FILE.json` | — | regions left out only during spans (`scripts/webcam_mask.py --timeline`); replaces the video's automatic timeline, even without spans |
| `--webcam-timeline auto\|on\|off` | `auto` | with DeepFace: `auto` runs the full scan only if a probe finds a face (about 24 min per hour of 1080p, once per video); `on` always; `off` never |

</details>

When to change each one and what it costs: [`reference/parameters.md`](reference/parameters.md).

### Outputs

Everything goes to `~/video-analysis` on all three systems. Each run gets a folder in `runs/`, with one
`final.md` per video and a combined one for two or more videos.

<details>
<summary><b>The central folder, and what makes a video be extracted again</b></summary>

```text
~/video-analysis/
├── cache/<slug>-<fp8>/              subtitles, frames, batches, webcam timeline and transcription of each video, reused across runs
├── runs/<YYYYMMDD-HHMMSS>-<slug>/
│   ├── final.md                     combined report, with 2+ videos
│   └── v1/                          the video's final.md, ledger.md, prompts/ and reports/
├── requests/                        one request file per analysis in progress
├── roles/                           copy of the roles for inline mode
└── logs/
```

- `VIDEO_ANALYSIS_HOME` moves the central folder, and `check_environment.py --paths` prints where it is.
- The agents only read the cache and only write to `runs/`.
- Moving, renaming or editing a video extracts it again (and transcribes it again if its `.vtt` stays
  behind). Changing the objective does not.
- A generated `.vtt` goes next to the video, with a copy in the run (`v1/subtitles.vtt`), and never over a
  file of yours.

</details>

## Data and privacy

- **Local.** Videos, frames and audio stay on the machine; the transcription runs there.
- **One optional secret:** the Hugging Face token. You save it in your own terminal (`hf auth login`);
  Claude never sees it.

<details>
<summary><b>What is downloaded, sensitive values, generated subtitles</b></summary>

- **Downloads.** The setup downloads WhisperX, PyTorch and the models (PyPI, the PyTorch index, Hugging
  Face), and with DeepFace the YuNet weights, checked by SHA-256. A language other than Portuguese
  downloads its alignment model at first use.
- **Sensitive values** on screen or in the speech (passwords, tokens, keys, connection strings, national ID
  numbers (such as Brazil's CPF), phone numbers, personal e-mails) are not copied by the agents: they
  record only that one appeared, in which frame and when.
- **Generated subtitles** say so in a `NOTE` at the top. The skill writes one only where there was none,
  and replaces it only while nobody has edited it.

</details>

## Known limitations

Whole analyses ran only on Windows 11 (x64); the CI runs the tests on Windows, macOS and Linux. Intel Macs
cannot transcribe locally, and long videos are slow and costly.

<details>
<summary><b>All known limitations</b></summary>

- **Where it was tried:** whole analyses with the agents, the setup, the transcription and the webcam
  timeline ran only on Windows 11 (x64), with real videos. The CI runs the tests on Windows, macOS (Apple
  silicon) and Linux; on Linux they run `prepare.py` for real on a synthetic video, then a resume.
- **macOS:** no local transcription on Intel Macs (PyTorch 2.8 has no build for them), so each video needs
  its `.vtt`. On Apple silicon (M1 to M5) Whisper runs on the GPU with MLX Whisper (macOS 14 or newer), and
  the times of the words and the speakers on the GPU through PyTorch's MPS where they work there; on an
  older macOS, on the CPU. This path is covered by tests with stand-ins of MLX and PyTorch, not yet by a
  whole analysis on a real Mac.
- **Linux:** Ubuntu 22.04 needs ffmpeg 5.1+ from outside apt; Fedora, RPM Fusion's ffmpeg. Under WSL the
  skill is a Linux one: a Windows video is given as `/mnt/c/…`.
- **Not tested:** ARM (Linux and Windows), and the NVIDIA and Apple silicon GPU paths on real hardware. AMD
  GPUs are not used.
- **Subtle changes:** the comparison is in grayscale, so a new color of the same brightness does not
  become a frame, and a digit or a few letters can be taken for the cursor (`--sensitivity high` helps).
- **Long videos are slow and costly:** a 55-minute meeting is about 50 batches, run in series. Use
  `--range` or `--max-batches`.
- **CPU transcription is slow:** about 2.7× the video's length on a 4-core 2017 laptop, once per video and
  for the whole video, even with `--range`. An interrupted transcription resumes.
- **Anonymous speakers:** `SPEAKER_00`, `SPEAKER_01`… until `--speakers` names them; no separation at all
  without a Hugging Face token.
- **A `.vtt` under another name** (a Teams transcript under the meeting's title) is not used on its own:
  the skill asks.

</details>

## Troubleshooting

`prepare.py`'s exit codes and the fix for each symptom, per system:
[`reference/troubleshooting.md`](reference/troubleshooting.md).

## Documentation

Setup and every command of each system: [`setup.md`](setup.md). What each parameter does:
[`reference/parameters.md`](reference/parameters.md). Tests and CI: [`docs/development.md`](docs/development.md).

<details>
<summary><b>All documentation files</b></summary>

| file | contents |
|---|---|
| [`SKILL.md`](SKILL.md) | instructions that Claude follows when calling the skill |
| [`setup.md`](setup.md) | procedure for `/video-analysis setup`, with the commands of each system |
| [`reference/contracts.md`](reference/contracts.md) | formats of the request, of the `prepare.py` stdout, of the `workflow_args` and of the central folder |
| [`reference/parameters.md`](reference/parameters.md) | what each parameter does and when to change it |
| [`reference/troubleshooting.md`](reference/troubleshooting.md) | symptom, cause and what to do |
| [`reference/without-workflow.md`](reference/without-workflow.md) | the same loop with the Agent tool, without Workflow |
| [`reference/speaker-count.md`](reference/speaker-count.md) | the prompt of the agent that counts who speaks from screenshots |
| [`docs/development.md`](docs/development.md) | command-line tools, tests and CI, versions, repository layout |
| [`docs/benchmarks.md`](docs/benchmarks.md) | frame reduction measured on two meetings |
| [`docs/plan.md`](docs/plan.md) | plan, architecture, implementation errata and next steps |
| [`docs/design-deterministic.md`](docs/design-deterministic.md) | specification of the deterministic layer |
| [`docs/design-agentic.md`](docs/design-agentic.md) | specification of the agentic layer |
| [`tests/data/calibration.md`](tests/data/calibration.md) | measurements that calibrated the parameters |

`docs/plan.md` and `docs/design-*.md` are the design record: they keep the paths and commands of their
time, written for Windows.

</details>
