# Development

Manual use from the command line, the tests and the CI, the versions and the repository layout. How to
install and use the skill is in the [README](../README.md).

## Command-line tools

For manual use, without Claude, from the skill folder (on Windows, `python` instead of `python3`, with
Windows paths):

```bash
python3 scripts/prepare.py ~/Videos/meeting.mp4                       # only warms up the cache
python3 scripts/prepare.py --gc 30                                    # deletes from the cache the videos unused for 30 days
python3 scripts/explain.py --frames-json <frames.json> --frame F0042  # why this frame was kept
python3 scripts/calibrate.py ~/Videos/meeting.mp4 --grid "sensitivity=normal,high"   # compares parameters
python3 scripts/prepare.py ~/Videos/meeting.mp4 --num-speakers 3      # transcribes it when there is no .vtt, then warms up the cache
python3 check_environment.py                                          # checks the environment, without changing anything
~/deepface-env/bin/python scripts/webcam_mask.py ~/Videos/meeting.mp4 --timeline webcam.json   # webcam over time by hand (prepare.py already runs it)
```

On Windows, the Python of the DeepFace environment is in its `Scripts` folder; in PowerShell, the last
line is:

```powershell
& "$env:USERPROFILE\deepface-env\Scripts\python.exe" scripts/webcam_mask.py "C:\Videos\meeting.mp4" --timeline webcam.json
```

`python3 scripts/prepare.py --help` lists all the options. The `frames.json` of a video is in
`cache/<slug>-<fp8>/frames-<h8>/`.

## Tests

They need pytest (any recent version) and, only for `tests/harness.mjs`, Node.js 22 (the version the CI
runs; no npm package).

Run from the skill folder (on Windows, `python` instead of `python3`):

```bash
python3 -B -m pytest -q                  # unit tests and synthetic videos
python3 -B -m pytest -q --run-real       # includes your own recordings (tests/fixtures.local.json)
python3 -B -m pytest -q --run-slow       # includes the performance tests
python3 tests/check_run.py <run_dir>     # checks a finished run
node tests/harness.mjs                   # optional: the workflow, with simulated agents (Node.js 22)
```

- **pytest.** On Windows, `python -m pip install pytest`. On Linux, the system's package: `python3-pytest`
  with apt or dnf, `python-pytest` with pacman. With Homebrew's Python, which refuses pip outside a
  virtual environment, a virtual environment that also sees Homebrew's numpy and Pillow:
  `python3 -m venv --system-site-packages ~/va-tests && ~/va-tests/bin/python -m pip install pytest`, and
  then `~/va-tests/bin/python -B -m pytest -q`.
- **CI.** `.github/workflows/tests.yml` runs on every push to `main` and on every pull request. The
  pytest suite (`python -B -m pytest -q -rs`) runs in six jobs: Windows, macOS (Apple silicon) and Ubuntu
  with Python 3.14; Ubuntu with Python 3.11; Ubuntu with the minimums (Python 3.10, Pillow 9.1 and
  numpy 1.24); and Ubuntu 24.04 with only its apt packages (`python3-numpy`, `python3-pil`,
  `python3-pytest`) and its own Python 3.12. A seventh job runs `node tests/harness.mjs` with Node.js 22.
  An eighth runs `check_environment.py` in an `ubuntu:22.04` container with apt's ffmpeg 4.4.2 and checks
  that ffmpeg and ffprobe come out `[MISSING]`, with the version found and the minimum (5.1), and that the
  exit code is 1.
  The badge at the top of the README shows the result on `main`. The `--run-real` and `--run-slow` tests
  do not run in the CI: they need recordings that are not in the repository, or take too long.
- **Strict skips.** The CI sets `VA_STRICT_SKIPS=1`: a test that skips for a reason that
  `tests/strict_skips.py` does not declare fails the run, and the end of the output lists it. The
  declared reasons are the tests that run only on request (`--run-real`, `--run-slow`), the absent
  recordings of `--run-real`, and the tests of another system. A runner without ffmpeg, x264, Node.js,
  numpy or Pillow skips tests for other reasons, so it cannot pass for green. On your machine, without
  the variable, a skip is only a skip.
- `-B` and `pytest.ini` keep `__pycache__` and `.pytest_cache` out of the skill folder.
- `--run-real` and `--run-slow` can also be turned on with `VA_RUN_REAL=1` and `VA_RUN_SLOW=1`.
- The synthetic videos (`tests/synth.py`) are generated with Pillow and x264, with ground truth, and are
  cached in `va-synth-v<N>`, in the system's temporary folder (or in `VA_SYNTH_DIR`). Their tests are
  skipped when ffmpeg has no libx264, as with Fedora's `ffmpeg-free` (in the CI, that skip fails the run).
- `harness.mjs` is optional and has no dependencies besides Node.js (the CI runs it on Node.js 22, and it
  uses no npm package). It runs `workflow/video-analysis.js`
  with simulated agents: happy path, a batch that skips frames, failures, resume, several videos and the
  two role modes.
- `check_run.py` checks the ledger, whether the prompts cite the batches without copying cues, whether the
  reports cover all the frames and whether the final report answers the objective. The ledger and prompt
  checks follow the run's curation (`options.curation`). With the default `plan`, `Integrated through batch`
  can go from `000`, as the INIT writes it, up to the last batch analysed, and only the prompt of batch 1 is
  required; those of the other batches are checked when they exist. With `--curation batches`, the ledger
  must be integrated up to the second-to-last or the last batch analysed, and each batch needs its own
  prompt.
- The transcription tests (`test_transcript.py`, `test_transcription_env.py`, `test_transcribe_script.py`
  and the transcription part of `test_prepare_cli.py`) need neither WhisperX, PyTorch, MLX nor a network: a
  fake `transcribe.py`, fake environments, stand-ins of the `torch`, `mlx` and `mlx_whisper` modules (the
  Mac's GPU path, on any machine) and an in-memory punkt stand in for them.
- The subtitle snippets in `tests/data/vtt/` are synthetic and committed, so `tests/test_vtt.py` and
  `tests/test_data_files.py` run in a fresh clone.
- `--run-real` and `--run-slow` use your own recordings, which stay out of git (see
  [Test data](#test-data)). `tests/fixtures.json` shows the format with made-up entries and
  lists the ids the tests look up, each with the kind of recording its tests expect and its acceptance
  limits. Copy it to `tests/fixtures.local.json` and list your videos and subtitles under those ids.
  Excerpts of real subtitles go to `tests/local/`: the tests parse every `.vtt` there. A test whose file,
  entry or video is missing is skipped, and `-rs` shows the reason.

### Test data

Real recordings stay out of git. The subtitle snippets in `tests/data/vtt/` are synthetic (invented
sentences, names and ids) and `tests/fixtures.json` only shows a format. What the tests use from real
recordings stays on your machine, in two places that `.gitignore` covers: the list of your videos in
`tests/fixtures.local.json` and the excerpts of your subtitles in `tests/local/`. The rule is in
[`tests/data/vtt/README.md`](../tests/data/vtt/README.md), and `tests/test_data_files.py` checks it.
`.gitattributes` turns off line-ending conversion for the `.vtt` files, which the tests read byte by byte.

### Migration note: fixture ids in 2.0

In 2.0 the ids of the real-video fixtures became English. If you have a `tests/fixtures.local.json`,
rename its keys as below: a key that is not a known id makes the test session fail at collection, with
the list of the unknown keys and of the expected ids. `tests/data/baseline/qa_1405.json` keeps its name.

| id up to 1.x | id from 2.0 |
|---|---|
| `resenha_qa_1405` | `qa_review_1405` |
| `prazo_real_entregas` | `delivery_deadline` |
| `meta_entrega` | `delivery_goal` |
| `subindo_primeira_vm` | `first_vm_launch` |
| `painel_demo` | `dashboard_demo` |
| `aba_pesquisas` | `surveys_tab` |

## Versions

| component | version | constant in `scripts/va/__init__.py` |
|---|---|---|
| skill | `2.0.0` | `VERSION` |
| frame extraction and deduplication | `dedup-1.4` | `ALGO_VERSION` |
| subtitle parser | `vtt-1.1` | `PARSER_VERSION` |
| alignment, batches and rendering | `render-1.4` | `RENDER_VERSION` |
| webcam timeline | `webcam-1.1` | `WEBCAM_VERSION` |
| local transcription (WhisperX 3.8.6) | `transcript-1.0` | `TRANSCRIBE_VERSION` |
| screenshots for the speaker count (`--speaker-shots`) | `shots-1.1` | `SHOTS_VERSION` |
| `workflow_args` contract | `2` | `SCHEMA_VERSION` |

The stage versions go into the cache keys: changing one of them redoes only the affected stage and the
following ones.

A `frames.json` and a `run.json` keep the frame parameters that they were made with, and both are read
back later: `explain.py` replays a `frames.json`, and `--resume` rebuilds the cache of a run from its
`run.json`. A document of an older version has no key for a switch that came after it. Such a switch,
when it is on by default and changes the frames, gets an entry in `_ADDED_LATER` of
`scripts/va/frame_params.py` with the value that leaves the engine as it was (`block_compare: false`
for documents of before `dedup-1.3`, `union: false` before `dedup-1.4`). `stored_frame_params` fills it
in where the key is missing, so the replay and the rebuild give the frames that the document has, not
those of today's default.

## Repository structure

```text
video-analysis/
├── SKILL.md                 the skill's instructions for Claude Code
├── setup.md                 setup procedure
├── check_environment.py     checks Python, ffmpeg, agents, workflow, permissions, the transcription and the optional DeepFace
├── agents/                  roles of the curator (Opus) and the analyst (Sonnet)
├── workflow/                video-analysis.js, the Workflow script
├── scripts/
│   ├── prepare.py           command line of the deterministic layer
│   ├── calibrate.py         parameter sweep of the frame engine
│   ├── explain.py           panel showing why a frame was kept or ignored
│   ├── transcribe.py        WhisperX transcription of a video without subtitles, in its own environment
│   │                        (Whisper with MLX on the GPU of Apple silicon); prepare.py runs it before the extraction
│   ├── webcam_mask.py       webcam regions (fixed or over time) with DeepFace, in a separate environment;
│   │                        prepare.py runs it before the extraction
│   └── va/                  extraction, deduplication, subtitles, alignment, batches, cache and runs;
│                            union.py merges the two runs of the frame engine
├── reference/               contracts, parameters, troubleshooting, the procedure without Workflow and the speaker-count prompt
├── docs/                    plan, specifications, benchmarks and this guide
├── tests/                   pytest, synthetic videos (synth.py), the workflow harness (harness.mjs),
│   │                        the run checker (check_run.py) and strict_skips.py; test_union.py has the merge of
│   │                        the two runs, test_explain.py the replay of explain.py
│   ├── data/                test data; vtt/ holds the synthetic subtitle snippets
│   ├── fixtures.json        the format of fixtures.local.json, with made-up entries
│   ├── fixtures.local.json  your own recordings (not in git)
│   └── local/               excerpts of your own subtitles (not in git)
├── pytest.ini               pytest settings: run from the skill folder
├── LICENSE
└── .github/workflows/       tests.yml, the CI: pytest on Windows, macOS and Ubuntu, the harness and the old-ffmpeg check
```
