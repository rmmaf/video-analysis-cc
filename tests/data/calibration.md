# Frame engine calibration (WP1)

Measured on this machine (8 CPUs, Windows 11, Python 3.14.5, numpy 2.4.6, Pillow 12.2, ffmpeg 8.1.2) on
2026-10-06. Other agents were running at the same time, so wall times vary by up to ~2x between runs;
the ranges below are the observed spread. Frozen result: `ALGO_VERSION = "dedup-1.1"`, defaults in
`scripts/va/__init__.py` (`DEDUP_DEFAULTS`, `OUTPUT_DEFAULTS`); the masked text of `dedup-1.3` is in section 10:
set on drawn scenes, then measured on four public recordings. Tools: `scripts/calibrate.py` (sweeps
on a cached gray stream), `scripts/explain.py` (why a frame was kept / a sample ignored).

## 1. Decoding strategy (spec 0 and 3.1)

120 s of `dashboard_demo` (1080p60, H.264 High, B-frames), `-skip_frame:v noref`, 2 fps:

| run | D (reference) | A alone (gray 640x360) | B alone (MJPEG 1568x882) | A + B as two processes at once | one decode split in A + B |
|---|---|---|---|---|---|
| 1 | — | 7.72 s | 8.05 s | 15.29 s | 10.94 s |
| 2 | 4.56 s | 4.27 s | 4.53 s | 7.05 s | 4.61 s |
| 3 | 3.76 s | 3.90 s | 5.01 s | 8.43 s | 6.28 s |

Full `delivery_deadline` (Teams 1080p16, 441 s): D 5.4-5.8 s, A 6.8-9.8 s, B 9.3-11.1 s, two processes
13.2-22.9 s, split 12.6-16.5 s. Pipe throughput (Python `readinto` from ffmpeg) is 700-900 MB/s, not a
bottleneck.

Both decoders are CPU-bound, so two concurrent decoders cost ~1.9-2.0 D (the spec measured "roughly
single-pass"). Decision: **lockstep = one ffmpeg process, `split` after the `fps` filter**: branch A
(gray, area) to stdout, branch B (lanczos, MJPEG q 3) written by the same process as numbered spool
JPEGs (`image2`, `-atomic_writing 1`); stdout backpressure keeps the spool a few samples ahead; the
selected spool files are moved into place (no re-encode), the rest deleted. `sequential` = pass A,
then pass B through `image2pipe`. Both give byte-identical output (section 6).

## 2. Synthetic scenarios (tests/synth.py, 1280x720 30 fps, x264 veryfast)

All rows of the spec 9 table pass, plus CRF 32 variants (zero false changes on static content). Measured with
`SCENARIO_VERSION` 6, whose drawn text was Portuguese; version 8 (skill 2.0.0) draws English text of the same
size, and on Linux it keeps the frames of version 6 (capture times, kinds, revisits). Version 9 adds
`text_selection`, measured on Linux with `dedup-1.3`; the other videos are those of version 8, with the same frames.

| scenario | expected | result (captured_at, kind) |
|---|---|---|
| cursor_only 20 s | 1 frame | 1.0 first |
| typing 25 s (2 bursts of 40 chars at 5/s, select-all delete) | 1-4 frames per burst, settled <= 1.5 s after it stops, text complete | 1.0f 6.0m 11.0s 13.0s(=F1) 17.0m 22.0s; text diff 0.78 (CRF 28), 1.41 (CRF 32), limit 3 |
| slides_cam 90 s (cam tile 20%, laser dot) | {0,20,30,45,70} +1 | starts 0 20 30 45 70, no extra |
| meeting_layouts 120 s (share + rings + cam, gallery with cam and rings, share) | {0,10,25,40,80,90,105} +3, 90/105 detected | exactly those 7, no extra; no hot segment after 80 s |
| scroll 40 s (15 s at 60 px/s) | <= 5 in [5,22], motion then settled ~21 | 8.0m 16.0m 21.0s |
| transient 20 s (tooltip 0.3 s, menu 10-13 s, per-second clock) | 10 and 13 only | 11.0s 14.0s(=F1); clock masked (ticker) |
| small_changes 20 s (1 digit at 5 s, 2 words at 12 s) | 12 only | 13.0s |
| camera 60 s (textured scene, pan, jitter, flicker, noise) | <= 4, heartbeat, warning | 1.0f 31.0h + camera warning |
| static_text 30 s (IDE-like, caret, pointer) CRF 28 / 32 | 1 frame | 1 / 1 |
| text_selection 60 s (code selected every 3 s, edited at 30 s, another file at 48 s; cam, speaker ring) CRF 28 / 32 | {0,30,48}, no extra; only the code in `masked_blocks` | starts 0 30 48, no extra; F0001 and F0002, `highlight`. `block_compare` false: 0 48, the edit is lost |
| slides_cam VFR (`select` drop pattern, `-fps_mode vfr`) | same times, n_samples = 180 +-1 | same, 180 |
| meeting_layouts `-bf 2` | same | same 7 frames |
| CRF 32: slides_cam, transient, cursor_only, meeting_layouts, small_changes, typing | same as CRF 28 | same |

A/B on meeting_layouts (calibrate.py, same gray stream): windowed 7 frames, recall 1.00, 0 extra;
global (September mask) 16 frames, missed 105 s, 10 extra; off 7 frames, recall 0.57.

## 3. What calibration changed (each item found on a scenario or a fixture)

Starting point = spec 3.6 defaults: 8 of 12 synthetic rows passed; qa_review_1405 77 frames, recall 98.6%.

| change | evidence |
|---|---|
| stability test also compares with the first sample of the stable run using the strict cursor test (pointer box or vertical merge only) | typing settled every ~1.5 s: 5 glyphs + a tall caret fit the "merged horizontally" clause (w <= 2 cw, h >= ch/2) |
| settled frame captured at the last sample of the stable run | the first stable sample missed the last glyph typed inside the settle window |
| "small" pair (recurrence): busy cells (active in >= 3 of the last 6 pairs) left out, thin components (fill <= 25% of their bbox) do not count toward the 3% extent | gallery speaker rings were never masked (a gallery webcam made every pair big; a ring around a big tile spans 4-11% of the cells); per-component or px-based variants masked the SQL results table of qa_review_1405 (its update splits into many column components) |
| "local" back to the spec's per-pair e <= 0.25 | per-component "local" let a full-screen text change split into line bands, so a long scroll became hot |
| ticker criterion (cursor-sized activity whose cells differ from 2 samples earlier, duty >= 0.3, keep 0.15) | the spec drops cursor-like components from the pair activity, so a per-second timer never got hot; on a static screen its digits accumulated vs the last kept frame into a false frame every ~10 s: 18 false frames in 3 min (13-px digits), 4 (9-px); after: 0. A blinking caret returns to the same state and stays unmasked |
| layout cut = big pair followed by a calm pair within 4 pairs (2 s), not only the next one | delivery_goal: camera view -> white page loading progressively; no cut, the face mask leaked ~20 s into the page |
| noise also when strong px < 25% of the component's px (`min_strong_ratio`, below 0.5% of the frame) | soft hover shading and camera grain counted; at CRF 32 the keyframe re-quantization of a static text line gave a 63 px component with 22% strong px (false frame). Real content measured with explain.py: text 53-78% strong, low-contrast icons 37% |
| up to 6 cursor-sized blobs with <= 2x the cursor budget in total = cursor (`cursor_scatter_*`) | delivery_deadline / qa_review_1405: pointer + taskbar highlight + tab strip changes (6-7 tiny blobs) made frames |
| a change <= 2% of the pending change (and <= the scatter budget) does not break the settle (`settle_noise_rel`) | qa_review_1405 239.5-241.5: a 76 px flicker hid a 2 s dialog-closed state (32,800 px) |
| revisit test with the commit's mask, only when >= 25% of the frame is unmasked | camera scenario: a heartbeat frame "revisited" frame 1 through an almost fully masked comparison |
| synthetic camera rendered in numpy (texture + pan + jitter + flicker + noise) | lavfi testsrc2 is mostly static, not camera-like |

## 4. Real fixtures (final engine, lockstep)

| fixture | duration | frames (unique) | frames/min | kinds | max JPEG | wall time |
|---|---|---|---|---|---|---|
| qa_review_1405 (Teams, WhisperX) | 544.5 s | 54 (41) | 6.0 (max 15 in 60 s) | 46 settled, 7 motion | 316 KB | 20.7-22.5 s = 0.038-0.041x |
| delivery_deadline | 441.2 s | 57 (53) | 7.8 (max 17) | 40 settled, 16 motion | 226 KB | 12.9-18.1 s = 0.029-0.041x |
| delivery_goal (Teams) | 398.8 s | 41 (37) | 6.2 (max 11) | 31 settled, 9 motion | 209 KB | 11.4-20.1 s = 0.028-0.050x |
| first_vm_launch (.mov, 3024x1964 60 fps) | 186.7 s | 39 (38) | 12.5 (max 15) | 28 settled, 10 motion | 275 KB | 27.4-46.7 s = 0.147-0.25x |
| dashboard_demo (1080p60) | 1683.9 s | 204 | 7.3 | — | — | 99.4-121.5 s (see 5) |
| surveys_tab (1080p60, optional) | 2509.3 s | 316 (291) | 7.6 (max 18) | 268 settled, 46 motion | 375 KB | 145.5 s = 0.058x |

qa_review_1405 vs the September baseline (128 frames, 72 significant): recall **1.000** within +-2 s, 54 frames
(range 50-128). Earlier engine versions: 97.2%; the two misses then were an autocomplete popup visible
for 1 s (199.5/200.5 s), a transient by design. Our frames with no baseline frame within 2 s: 5, all
tiny changes (0.02-0.14% of the frame) in the participant column or UI chrome
(`<workspace>/debug/regression/qa_1405.md` lists them with thumbnails).

Hot-mask A/B (calibrate.py `--grid "hot_mode=windowed,global,off"`, before `min_strong_ratio` 0.25):

| fixture | windowed | global (Sept. mask) | off |
|---|---|---|---|
| qa_review_1405 | 55 frames, recall 0.972 | 81, recall 0.958 (21 motion) | 66, recall 0.778 (41 motion) |
| delivery_goal | 43 | 62 (20 motion) | 29 (21 motion, 7 settled: nothing settles) |
| delivery_deadline | 56 | 68 | 68 |

Sensitivity / settle sweep on qa_review_1405 (windowed): settle 0.5 s gives 82-85 frames (recall 1.00) for
low/normal/high; settle 1.0 s gives 54-57 frames (recall 0.972-1.00). The plan fixes 2 fps with 1 s.

## 5. Performance (tests/test_perf.py, cold run, stage in a child process)

| video | reference decode D | stage | limits | peak working set |
|---|---|---|---|---|
| dashboard_demo 28 min 1080p60 | 71.8 s | 99.4 s = 1.38 D = 0.059x realtime | <= 1.8 D + 15 s, <= 0.15x | — |
| dashboard_demo (loaded machine) | 96.1 s | 121.5 s = 1.26 D = 0.072x | same | 63 MB |
| qa_review_1405 9 min Teams 1080p16 | — | 22.3 s = 0.041x | <= 0.06x | 61 MB |

Memory: gray ring (lookahead 64 samples x 230 KB) + hot counters (4 x 128 x 3600 int32) + 16 revisit
screens; ffmpeg runs in its own process. Warm cache is the CLI's job (no decoding).

## 6. Determinism

Two lockstep runs and a sequential run into the same folder give byte-identical `frames.json`,
`samples.csv` and every JPEG (sha256): synthetic meeting_layouts (9 files) and delivery_deadline
(54 files). Tested in `test_extract_synth.py` and `test_frames_real.py`.

## 7. Frozen defaults that differ from the spec text

`min_strong_ratio 0.25`, `cursor_scatter_blobs 6`, `cursor_scatter_px 2.0`, `cut_calm_pairs 4`,
`small_max 0.03` (pair-level, busy cells excluded, thin components without extent), `thin_max 0.25`,
`busy_pairs 6`, `busy_min 3`, `tick_on_duty 0.3`, `tick_keep_duty 0.15`, `tick_tol 4.0`,
`settle_noise_rel 0.02`, `revisit_min_active 0.25`; `OUTPUT_DEFAULTS["lookahead_s"]` removed (the
lookahead is `hot_window_s` + `cut_calm_pairs`). All other values are the spec's (t_lo/t_hi 16/40,
cursor 0.045/0.030, settle 1.0 s, motion 4 -> 30 s, heartbeat 30 s / 0.10, revisit 16 / 600 s, hot
on 0.5 / 0.85 / 8 per min, keep 0.3 / 0.6 / 4 per min).

## 8. Integration: prepare.py end to end (2026-10-06, machine shared with another session)

One manual run of the 5 fixtures, `--jobs 2`, real CLI, default workspace (cache-only mode):

| fixture | frames (unique) | batches (images per batch) | frames stage | batches stage |
|---|---|---|---|---|
| qa_review_1405 (NFD + U+2019 path, typed in NFC) | 54 (41) | 3 (11, 16, 14) | 32.5 s | 2.0 s |
| delivery_deadline | 57 (53) | 4 (12, 13, 17, 11) | 14.7 s | 0.8 s |
| delivery_goal | 41 (37) | 2 (16, 21) | 27.1 s | 3.0 s |
| first_vm_launch (.mov; accents and spaces in its path) | 39 (38) | 2 (19, 19) | 57.4 s | 0.7 s |
| dashboard_demo | 204 (172) | 13 | 130.2 s | 2.1 s |

- Wall time 171 s (`--estimate` said 184 s). The pool then took videos in input order, so
  dashboard_demo started last; prepare.py now submits the longest job first (3-video check: 59.8 s
  instead of ~77 s).
- Warm cache: 4.5 s per single video before (3 runs of `ffmpeg/ffprobe -version`, a 64-entry PATH
  scan, an `importlib.metadata` scan, the numpy import for the frame params, ffprobe), now
  0.55-0.63 s; 5 videos with `--jobs 2`: 9.9 s -> 0.8 s. A fully cached video reuses
  `cache/<key>/probe.json`, checks no tool and runs in-process. Batch-only change
  (`--batch-frames 15`): frames not re-extracted, 3 videos rebuilt in 2.2 s.
- Determinism: `--jobs 1` and `--jobs 2`, both `--force all`, into two workspaces (delivery_deadline
  and the .mov): 125 files byte-identical after replacing the workspace prefix (16 JSON, 8 MD, 2 CSV,
  99 JPEG including sheets and overview).

## 9. Local transcription (WhisperX 3.8.6, 2026-11-11)

A copy of the qa_review_1405 recording without its `.vtt` (9 min 04 s, Teams, 12 participants), through the
real flow: the request without a speaker count, the estimate (`pending`, `needs_speakers`), the count, then
the prepare in the background. Machine: a 2017 laptop, Intel i7-7700HQ (4 cores, 8 threads), Windows 11,
no NVIDIA GPU. `large-v3-turbo`, CPU, `int8`, 4 threads, batch 8; `num_speakers: 4-12`.

**Installation** (`--install-transcription`, from nothing): 9 min. On disk: the environment 3.7 GB (uv
reused the machine's Python 3.12), `large-v3-turbo` 1.6 GB, the Portuguese aligner 1.2 GB, pyannote's
community-1 32 MB. transformers 4.57 also fetched, in a background thread, the Hub bot's safetensors copy
of the aligner (another 1.2 GB, never loaded): `transcribe.py` now sets `DISABLE_SAFETENSORS_CONVERSION`.

**Time** (`transcribe.log`; 544.5 s of audio):

| phase | seconds | per second of audio |
|---|---|---|
| imports and audio | 10 | — |
| model load | 55 | — |
| language detection (6 speech windows; pt, probability 1.00) | 21 | — |
| speech (1 block: up to 15 min is one block) | 639 | 1.17 |
| times of the words (wav2vec2 aligner) | 211 | 0.39 |
| speakers (pyannote community-1, its batches of 32) | 544 | 1.00 |
| total | 1480 | 2.72 |

The first cost model (0.9 + 0.12 + 0.12 per second, 45 s to start) said 666 s; the calibrated one
(`TRANSCRIBE_DEFAULTS["cost"]["cpu"]`: 90 s, 1.17 + 0.39 + 1.0) says 1484 s. Only `large-v3-turbo` was
measured: the other CPU models are scaled from it, and the CUDA figures are not measured. On a CPU the speakers
are about 40% of the whole, so another `num_speakers` on a transcribed video costs about the length of the
video, not minutes.

**Quality against the notebook's subtitles** of the same meeting (WhisperX on Colab;
`compare_vtt`-style metrics, the skill's own parser on both sides, no text compared by eye):

| | notebook | local |
|---|---|---|
| speakers | 6, plus 1 cue of an unknown speaker | 6, none unknown |
| words | 1350 | 1336 |
| timing lines (after the parser's repairs) | 155 (156: 1 rolling merge, 1 long split, 6 fast) | 178 (177: 1 rolling merge, 5 fast) |
| share of the video under a cue | 81.5% | 78.9% |

Word error rate of the local subtitles against the notebook's 7.8% (difflib similarity 0.946); they are two
Whisper runs, so this is disagreement, not error. Speakers: after the best one-to-one mapping of the labels,
the same speaker at 98.7% of 849 instants sampled every 0.5 s where both have a cue.

**The speaker count from the images.** Asked how many people speak, the user had an agent (Sonnet) read the
41 unique frames instead: 4 people with the speaking indicator in some frame, 12 in Teams' people counter,
so `4-12`; pyannote found 6. It read every frame: 60 s, about 150k tokens. That became the form's `Not sure`:
`prepare.py --speaker-shots` took 12 screenshots spread over the video in 4.5 s (`SHOTS_DEFAULTS`), and the
agent of `reference/speaker-count.md`, reading only those, answered the same `SPEAKERS: 4-12` in 13 s and about
90k tokens (the counter showed in 2 of the 12; the speaking indicator, on 4 different people).

**A hang found on the way:** the first run sat for 53 min at 0 s of CPU. `--watch-stdin` had a thread
blocked in `os.read(0)` on prepare.py's pipe, which on Windows holds the C runtime's lock on fd 0, and
`import numpy` waited on it forever (`test_transcribe_script.py` reproduces it). The watcher now polls the
pipe with `PeekNamedPipe` on Windows.

## 10. Masked text (`dedup-1.3`, 2026-12-24)

The `block_*` thresholds come from drawn screens: still pairs, sequences in numpy, and sequences through x264. Four
public recordings were measured afterwards (the second half of this section), without the webcam timeline and
with it. They changed five rules and no threshold: three are in "What the recordings changed", and two came with
the timeline (the webcam first, and a text under a faint highlight).

**Nothing else moved.** With `block_compare` false, the decisions, the rows of `samples.csv` and the hot segments
are those of `dedup-1.2` on 60 random sequences and on the 13 earlier videos of section 2. With the default on, the
decisions are the same there too, and `masked_blocks` is empty: none of them has such a block.

**Ten scenes** of 140 s at 2 fps, with JPEG noise. New images and their times in seconds; `=Fn` is a revisit:

| scene | `dedup-1.2` | mask off | `dedup-1.3` |
|---|---|---|---|
| a text selected for 6 s, unselected for 6 s, over and over; the same with one line, with a light theme, with letters that the selection inverts | 1 in each | 2 in each | 1 in each |
| six versions of a text, 6 s each, over and over | 1 | 6 | 6: 1, 7, 13, 19, 25, 31 |
| selection, edit at 60 s | 2: 1, 139.5 | 4 | 2: 1, 61 |
| the same, and another page at 90 s | 2: 1, 91 (the edit is lost) | 5 | 3: 1, 61, 91 |
| speaker rings of two people | 1 | 4 | 1 |
| rings, selection, edit at 60 s | 2: 1, 139.5 | 15 | 2: 1, 61 |
| edit at 60 s, another page from 90 to 110 s, back | 4 | 5 | 4: 1, 61, 91, 111 = F2, 115, 121 = F2 |

**Still pairs** (before and after, 7 color themes, 6 font sizes from 11 to 44 px; drawn and saved as JPEG at 1080p,
compared at 640x360). Edits recognized (a word, a number, a line in or out, an indent, a whole block, with and
without a selection), and what was taken for an edit:

| JPEG quality | edits | selections | rings, borders, icons | webcam poses |
|---|---|---|---|---|
| 60 | 653 of 672 | 0 of 588 | 0 of 80 | 1 of 192 |
| 30 | 327 of 336 | 2 of 294 | 0 of 30 | 1 of 72 |

18 of the 19 edits missed at quality 60 are below the cursor tolerance of the ordinary comparison too. The 2
selections at quality 30 are not compression: in those two drawn pairs a word that the selection cuts is painted
in the colour of the background outside it and vanishes, and they count as an edit without any compression too.
With the letters recoloured exactly inside the selection, none of 288 such pairs does, without compression, at
quality 60 or at 30. Saved at 640x360 itself, a selection can count as an edit: the limit on compression noise,
further down.

**One threshold at a time**, on a third of the text pairs and half of the others (defaults: 218 of 224 edits, no
selection, ring or webcam pose taken for an edit). For every parameter but `block_fit_min`, one of the two other
values gives the same result as the default:

| parameter | lower | higher |
|---|---|---|
| `block_fit_px` 11 | 7: the same | 15: 217 edits |
| `block_fit_gain` 2.5 | 1.5: the same | 4: the same |
| `block_fit_min` 0.25 | 0.1: 1 of 196 selections | 0.5: 213 edits |
| `block_step` 10 | 5: the same | 20: the same |
| `block_strokes` 4 | 2: 1 of 96 webcam poses | 7: the same |
| `block_stroke_density` 0.2 | 0.1: the same | 0.35: the same |
| `block_flat_min` 0.5 | 0.3: the same | 0.7: 203 edits |

**Through x264** (scenes drawn at 1920x1080; CRF 23, 32 and 36, and 43 to 117 kbit/s shared with a webcam that
never stops), the edit at 60 s gives a frame at 61 s. A selection, rings, tile borders or a webcam alone give the
images that `dedup-1.2` gives: 1, but 2 for one of the selections at 43 kbit/s, 3 for a selection that jumps from
word to word, and 24 for a webcam whose exposure changes. A speaking ring drawn with two lines, on and off for
100 s, gives no frame in 20 sequences at 854x480 (CRF 34), and one frame in 19 of 60 at 640x360 (3, 6 and 10 of
20 at CRF 26, 30 and 34). In a video that is itself 640x360 a selection alone can cost images too: the limit on
compression noise, further down.

**What costs frames:**
- A log that adds a line every 2 or 3 s, for 10 min, gives 12 to 23 frames more. The state machine takes 4 to 5
  times as long for those 10 min (about 5 s instead of 1 s). The worst case found is a screen of 32 short texts
  that change one at a time: 15 to 19 times as long per sample (about 35 ms instead of 2), for 43 frames instead
  of 1.
- A webcam that comes next to such a log and goes, 40 s of every 2.5 min, starts its 8 frames in a row again at
  each visit: 51 frames in 10 min instead of the 17 of the log alone. Not fixed.
- A clock in the middle of a selected text, or right next to it, in scenes of 2 min: none of 24 clocks that change
  every second, but 1 to 3 frames more in 15 of 24 that change every 2 s; away from the text, none of 24. In scenes
  of up to 15 min, a clock that changes every second gives one frame more when several of its digits roll over
  together (two in one clock), in 24 of 72 clocks: its cells are left out of what the block compares, but the
  digits next to them are text.
- The initials in an avatar count as text: another pair of them is an edit in 16 of 32 still pairs. A pair that comes
  back is known.
- Typing in the middle of such a text: in 16 sequences, never more frames than with the mask off, and up to 3 more
  than the same typing with no selection at all.

**Four public recordings** from Wikimedia Commons, 259 min in all. The license was read on each file page before the
download, and nothing of them is in the repository. `calibrate.py --grid "block_compare=false,true"` and the whole
`prepare.py` on each one: the two agree, `contracts.check_frames` has nothing to say of any `frames.json`, and
`tests/check_run.py` fails only the checks of the files that the agents write afterwards (none ran). This
measurement ran without the webcam timeline (the machine had no DeepFace environment): a webcam was what the
automatic mask made of it. The one with the timeline is further down ("With the webcam timeline"). Frames, and
in brackets those with an image of their own (the others are revisits):

| recording | screen | frames, comparison off → on | made by a block | `Masked:` lines |
|---|---|---|---|---|
| A, 52.4 min, 1920x960 | a call with a shared browser: wiki text being edited, selections with the mouse, a participant tile with a name, a clock in the taskbar | 478 → 480 (413 → 418) | 2 | 2 |
| B, 71.2 min, 1920x1080 | a browser in full screen: slides, a shared pad, a console in which code is typed; no webcam | 540 → 549 (420 → 435) | 9 | 2 |
| C, 84.5 min, 852x480 | a shared screen with slides, a query editor being edited and result pages, next to a webcam tile | 874 → 884 (751 → 765) | 10 | 19 |
| D, 51.2 min, 1920x1080 | a webcam in full screen, then slides with code | 109 → 109 (94 → 94) | 0 | 1 |

A block was being compared for 27%, 11%, 40% and 4% of the time. The webcam tile of C kept its blocks out of the
comparison for 72 min, and the webcam of D for 6 min: they gave no frame and no line. The comparison only adds
frames here: every frame that exists without it exists with it, at the same sample, but for one of C (a browser
tab whose title changes while its page loads): the run with the comparison has two frames there, 6.5 s and 4.5 s
earlier, the first of them made by a block.

Two readers judged every item on contact sheets, each on their own, and a third one the 8 items of 128 on which they
differed. They saw the version before the corrections of the second review and of the last check, below, and before
the rule for a text under a faint highlight, which the measurement with the timeline brought (further down). The
corrections add 2 frames to C, which the engine keeps without the comparison too, and end the `text changed` line of B
0.5 s earlier. That rule gives C the two frames of the browser tab above in the place of one: 10 frames of C are made
by a block, and 9 were judged here (the readers of the measurement with the timeline saw those two frames and the one
that they replace). No other frame and no other line changes. The line of D was judged with the first version, which
gives the same line.

- **Frames that only the comparison gives** (20: A 2, B 9, C 9, all made by a block): 2 show a text that no other
  frame shows; 9 show a text halfway through being typed, whose final state is in a later frame; 9 show a text that
  another frame shows too (the finished edit, which a later frame repeats, or a tooltip that moved). 16 come from
  typing and 4 from a tooltip. On these recordings a frame made by a block is mostly a pause in the typing: what a
  text outside the mask gives too, when the typing stops for 1 s.
- **Frames that get an image of their own** (13 that are revisits without the comparison: A 3, B 6, C 4): 5 show a
  text that no other frame shows, 1 a state in between, 7 a text that another frame shows too. In A, 2 of the 3 are
  there because the participant tile shows another name.
- **`Masked:` lines** (24): none is on a webcam, a speaking ring, an icon or a clock. 23 are on text of the screen
  and 1 on a blank corner in which a status bubble of the browser came up. What changed there: a selection in 15;
  only the pointer, the caret or a hover effect in 5; the text in 3, all three `text changed`; the whole view, which
  scrolled, in 1. The label fits in 18, partly in 5 (a hover effect under `highlight only`, a tooltip that moved
  under `text changed`), and not in 1 (the scroll).
- **Text in no image.** A masked block showed letters that no image shows, for longer than the settling time, in
  45 stretches (A 4, B 4, C 36, D 1; 117 s; two of them in a block that is not compared). The readers judged the
  44 of A, B and C (113 s); the one of D, 4 s where its webcam is, was not judged. In 30 of the 44 (72 s; 26 of
  them 3 s or shorter) they found text that is in no frame: 23 shown too briefly (a status bubble of the browser,
  a page between two others), 4 while the page scrolled, 1 during typing, 1 while the whole view changed, and 1
  with the pointer moving over it. In 9 the text is in a kept frame, 4 are states in between and 1 is the webcam
  of the first seconds.
- **The pointer.** The ticker criterion, which a pointer that trembles sets off, kept no text out of the
  comparison: it was on in one place, for 8 s, over the sound-level dots of a tile label (A). A pointer was moving
  over the text in 8 of the 30 stretches above, and the readers named it as the likely cause in 1 (2 s, in C).

**What the recordings changed.** The first version of the comparison was measured and judged the same way (158
items). It gave A 478 → 482 frames with 21 lines, B 540 → 549 with 6, C 874 → 886 with 52 and D 109 → 109 with 1.
No line was on a webcam, a ring or a clock, but three things showed that no drawn scene had:

| seen | rule now | effect |
|---|---|---|
| lines on a participant tile whose name alternates between names that kept frames show: 10 of the 21 lines of A | letters that a kept frame shows are not noted | lines of A: 21 → 2 |
| lines for a change of the whole view: 19 (A 3, B 1, C 15) | nothing is noted while a change around the block is pending | lines of C: 52 → 19, of B: 6 → 2; 1 line of C is still on a view that scrolled |
| a block made its frame in the middle of a change of the screen around it, once that change had lasted 3 s, and 6 frames of C existed only without the comparison, 4 of them with a text that no other frame shows | a block makes no frame while a change around it is pending: the frame of that change shows the block too | frames made by a block: C 21 → 9, A 3 → 2; only without the comparison: C 6 → 2 (none after the correction of the motion clock, below), A 1 → 0 |

The third rule has a price. Of the frames and images that only one of the two versions had when both were judged,
the first one had 14 (5 with a text that no other frame shows: pages and scroll positions on the screen for 1.5 to
4 s while something else changed) and the second one 7 (3 with such a text).

**What a review on drawn scenes changed** (each has a test in `tests/test_dedup.py`):
- An entry of `masked_blocks` could lie outside the frame that it names (6 entries of A did, and one each of B
  and C). Entries are cut where the next frame starts.
- The frame of an edit came out as a revisit, with no image, when an earlier kept screen had a photo in the place
  of the text; and a text that came in the place of a photo got no frame. Such a text is letters now; a photo that
  takes the place of a text is nothing to keep; and the two are different screens for the revisit check, in either
  order.
- A speaking ring drawn with two lines counted as letters: one frame in 60 of 60 sequences at 640x360 through x264
  and in 19 of 20 at 854x480 (now 19 of 60 and none). The test that tells it from a text is asked only of a hollow
  component: asked of every component, it lost short texts (a word of 4 characters typed on an empty line was
  letters in 36 of 80 pairs instead of 64).
- A pointer that trembles next to the text turned the comparison of the whole block off, and its edit was lost as
  before `dedup-1.3`. Its cells and one cell around them are left out now, and the rest is compared. The price is
  the clock above.

**A second review**, of the version with all of the above (three reviewers; another one ran each finding again),
changed three more things, each with a test:
- A frame made by a block restarted the clock of the motion frames. A change around the block that began soon
  after got its frame late (4 s after the frame of the block, or 8, 16 and 30 s with a higher backoff, instead of 3 s
  after the change began), and a text that was on the screen only meanwhile was in no image, although the engine
  has it without the comparison: in 5 of 120 random scenes aimed at this, in 2 of 72 timed ones, and in C, whose
  2 frames that existed only without the comparison were of this kind. The backoff counts from the last frame that
  no block made: none of those 192 scenes now, and on the four recordings no frame exists only without the
  comparison.
- Whether a frame of the state machine is a screen already kept was decided by what the blocks showed one sample
  before. A screen that came back was kept again when a text had been under the mask for that one sample, and a
  text that came on the very sample of the frame was called a revisit of an earlier screen (2 of 2722 frames in
  random meetings). The blocks are judged on the image of the frame first.
- A `text changed` entry stood for a text that the image of the next frame shows, when a text that never stops
  came to a stop while its block was waiting for its turn. That part is taken out of the entry. No frame and no
  line of the four recordings changes with it.

**A last check before the push** (three more reviewers, for the engine, the documents and every number of this
section; another one ran each finding again), and the second reader of the second review, who finished after it,
changed two more things in the engine, each with a test:
- That cut took out only the text that the block showed last. A text that had come and gone before it came to
  stay, or that came back after another one had been there for a moment, stayed under `text changed` although the
  next image shows it. A block now remembers the last 8 times that a text which no kept frame shows came or went,
  and every sample at which it showed one that the next image shows is taken out; what is left of a run counts when
  it is longer than the settling time in all. In 280 random scenes aimed at this (6052 frames, the same with and
  without the change), 8 of 1745 `text changed` entries go and others get shorter, and all of the 5837 texts that
  are in no image and under such an entry stay under one. On the four recordings one line of B ends 0.5 s earlier.
- A short text in the corner of a box whose outline appears with it was not letters: the side of the box and the
  text are one shape that leaves the middle of its box alone, as a ring does. The second review had seen it for a
  text of two characters; its second reader found it for words of up to 6 characters at 14 px and for numbers of
  two or three digits at 24 to 48 px (at 1080p): of 21632 pairs of such a text in a box that appears with it,
  10424 were letters, against 12640 before that test existed. A straight line with all the rest at one end of it
  is not hollow now. All 12640 are letters again, and the text gets its frame in 16 of 16 scenes through the
  engine (2 before). Nothing moves in the grids of rings, of cut rings, borders, pills, initials and name labels,
  in 80 sequences of a ring through x264, or on the four recordings. The price: a level meter of 3 to 5 bars or
  a cross in the corner of a box that appears with it counts as letters in 800 of 1060 pairs (304 before); a
  check box, a dot and a triangle in none of 792.

**What that review measured and stays as it is** (the limits are in `reference/parameters.md` too):
- **While a change around the block is pending**, the block gives no frame and no entry (the third rule above), so
  a text that comes and goes inside such a change is in no image, as outside the mask: a line that is in the text
  for 13 s of a scroll of 28 s, or for 20 s next to a video whose motion frames are 30 s apart. In 200 random
  scenes, 31 of the 1706 texts that stayed 1.5 s or longer are in no image (the first version, which let the block
  make its frame 3 s into the change: 14; the comparison off: 719), with 1751 frames against 1772. A narrower
  rule, from the second reader of that review, lets the block make its frame only when its text is about to go: 6
  of the 1706, with 1769 frames. On the four recordings it gives 11 frames more, all made during a change around
  the block, and 3 frames then exist only without the comparison (A 1, C 2): what the third rule was made for. Not
  taken.
- **Speaking rings.** A ring of two lines still counts as letters in some colours and sizes: in 900 of 10797 still
  pairs of six colour sets (8.3%; the first version: 7587), mostly where the fit leaves two low arcs of the ring;
  in 345 of 1164 pairs with a very small avatar (a disc under 6 px in radius at 640x360; none of 1152 with one of
  6 or 7 px; the first version: 2304 of the 2316); and in 55 of 648 positions of a ring that the edge of its block
  cuts. In the colours of the tests above: none of 1800. Such a ring gives one frame and no line (54 of 60 sampled
  pairs, through the engine), and a screen that comes back with the ring in its other state is kept again instead
  of being a revisit (114 images instead of 60 in 30 scenes of two pages).
- **More texts in turns than the engine remembers.** A text counts as shown by the last 16 screens kept
  (`revisit_frames`). A tile that shows 12 names in turns, 3 s each, gives 12 frames in 7.5 min; with 20 names, 46.
- **A picture on one colour** (a portrait in front of a plain wall) is as flat as the background of a text: when it
  takes the place of a text it gets a frame, as an edit would.
- **An edit under a pointer.** An edit inside the cells left out for a pointer shows when the pointer stops, unless
  a frame is kept before that. If that frame is a revisit of an earlier screen, the edit is in no image, as without
  the comparison.
- **A caret or a clock in the text, next to a webcam that moves a lot** (from the last check). A pointer that
  trembles takes its whole block out of the comparison while something large changes elsewhere, and so do a caret
  that blinks in the text and a clock in it: when 30% or more of the sample pairs have both a change of it and a
  large change elsewhere, its cells get a high duty. With four lines selected every 3 s (a large change itself, in
  17% of the pairs) and a caret that changes at every sample, a change elsewhere of about 3500 strong px (1.5% of
  the frame) in 20% of the pairs was enough (not in 10%); one of 664 strong px (0.29% of the frame) only when it
  came at every sample, and one of 341 not at all. A webcam tile of 160x90 px in which a head moves 6 px a sample
  is large enough in every pair, with a caret, a clock or a pointer in the text; one in which it moves 3 px in
  none. The edit then waits for the mask to go away, as before `dedup-1.3`, unless the webcam timeline has that
  webcam ("With the webcam timeline", below): the pairs are then read without it. On the four recordings, without
  the timeline, a part of the mask was left out for as few such cells (at most 6, and a tenth of its cells) for
  10 min in all, all in C: on its webcam, in the small tile (8 min) or in full screen (2 min), but for 3 s on a
  panel of a web page. Leaving those cells out, as the cells of a clock are, would compare parts of a webcam
  picture: not done.
- **A `text changed` line and later images.** The text that such a line stands for is in no image kept so far and
  not in the next one. An image after that can still show it.

**With the webcam timeline** (the default of `prepare.py` when the DeepFace environment of the setup exists). The
same four recordings, with the timeline of `scripts/webcam_mask.py` (full scans):

| recording | spans | a region of the timeline is on the screen for | what the regions are |
|---|---|---|---|
| A | 12 | 5.6 of 52.4 min | 5 places: the round picture of a participant in the call window (two places, under 1% of the frame each) and, for 14 s, a camera in full screen (three regions, 19% to 51%) |
| B | 2 | 1.2 of 71.2 min | a portrait photo in a slide (B has no webcam) |
| C | 20 | 81.3 of 84.5 min | 5 places: the webcam tile, 7% of the frame, for 72 min (and, for 20 s in between, a region of 0.4% inside it); before and after it the camera in full screen, with regions of 46% to 89% of the frame |
| D | 25 | 8.3 of 51.2 min | 14 places, 4% to 63% of the frame: the camera in full screen for 4.5 min, then the webcam tiles of the call next to the slides, and a photo of a person in a slide |

The first measurement with it had the engine as above, in which the timeline only adds a region to the comparison
masks. The hot mask still held the webcam, so a masked block could be made of webcam cells: a block had cells of a
region of the timeline 467 times in A, 10907 in C and 787 in D (a block is counted once per sample; never in B).
And the pair of samples was read with the webcam in it: whether a pair is large, and what is cursor-sized in it,
depended on how much the person moved. So the webcam of the timeline now comes first, when `block_compare` is on:
outside its own cells a pair is read without it, and the blocks are those that the rest of the screen keeps in the
mask by itself (`reference/parameters.md`, "Region over time"). With `block_compare` false the engine reads as
before: its decisions on the four recordings with the timeline are those of the engine without this change, and so
is every decision, row and hot segment of 150 random scenes with up to two webcams, with their spans and without.

| recording | frames, comparison off → on | made by a block | `Masked:` lines | frames of one run only, on / off |
|---|---|---|---|---|
| A | 478 → 480 (412 → 417) | 0 | 2 | 2 / 0 |
| B | 540 → 549 (420 → 435) | 9 | 2 | 9 / 0 |
| C | 801 → 815 (669 → 686) | 14 | 19 | 18 / 4 |
| D | 99 → 99 (83 → 82) | 0 | 1 | 0 / 0 |

In the last column, frames of the two runs that are at most 2 samples (1 s) apart count as the same frame; by the
exact sample it is 24 / 10 in C and 1 / 1 in D, and A and B do not change. The timeline itself takes 73 frames from
C and 10 from D (874 and 109 without it, comparison off). No block has a
cell of a webcam of the timeline at any sample of the four, nor in those 150 scenes, and no entry of
`masked_blocks` touches a region while its span lasts. A block was being compared for 27%, 11%, 32% and 2% of the
time. Outside the regions, cells of high duty kept a place of the mask out of the comparison for 1 min of C and
0.3 min of D; without the timeline the webcam did, for 72 min and 6 min. In A the two frames that only the
comparison gives are typing frames that a block made in the engine before (one of them is 0.5 s earlier now): the
state machine keeps them, and no block makes a frame there. In C the two runs no longer differ only by what a
block adds: with the comparison on the pairs are read without the webcam, the mask is another one in places, and 4
frames exist only with the comparison off. The whole `prepare.py`, which makes the timeline itself, gives the
frames, the images and the entries of the replay on each of the four (480, 549, 815 and 99 frames; 2, 2, 19 and 1
`Masked:` lines), `contracts.check_frames` has nothing to say, and `tests/check_run.py` passes what `prepare.py`
writes.

Two readers judged these runs on contact sheets, each on their own: 135 items. 25 of them are an item of the
measurement without the timeline, with the same facts and the same pictures, whose verdict stays. Of the other
110, 6 were judged with the correction for a pointer in its first form (below), 12 before that correction and
92 before the rule for a text under a faint highlight: an earlier verdict stays because the facts and the pictures
are the same (for one that has no sheet in the later runs, the facts), and the final engine gives the four
recordings the frames and the entries of that first form. On these 110 the two differed once, and a third settled
it. Of the 58 that had a verdict from the measurement without the timeline on other pictures, 55 got
the same one.

- **Frames that only the comparison gives** (29: A 2, B 9, C 18; 19 of them made by a block): 5 show a text that
  no other frame shows there (one is the title of a browser tab whose page had just loaded); 10 a state in between,
  whose final state is in a later frame (9 a text halfway through being typed, 1 the address that a tab shows
  while its page loads); 12 a text that another frame shows too (the finished edit, which a later frame repeats; a
  tooltip that moved; a page that scrolled); 2 no text at all. Those 2 are in the last 3 min of C, with the camera
  in full screen: the region of the timeline is around the person, and the picture changed outside it. They are
  frames of the state machine, not of a block, and the run with the comparison off has one such frame too. 16 of
  the 29 come from typing, 4 from a tooltip, 3 from a scroll.
- **Frames that get an image of their own** (14: A 3, B 6, C 5): 5 show a text that no other frame shows, 1 a
  state in between, 8 a text that another frame shows too (in A, 2 of the 3 are the participant tile with another
  name).
- **Only without the comparison** (C: 4 frames and the image of 1; D: the image of 1): 5 show a text that a frame
  of the run with the comparison shows too, and 1 is the camera in full screen. The 4 frames of C: a scroll that
  the two runs cut at other samples; the camera; a word replaced in a line of code for 2.5 s, which is in a frame
  112 s later (the cursor tolerance, below); and the title of a browser tab, which the run with the comparison has
  in a frame 4.5 s earlier.
- **`Masked:` lines** (24): 23 are on text of the screen and 1 on a blank corner in which a status bubble of the
  browser came up; none is on a webcam, a speaking ring, an icon or a clock. What changed there: a selection in
  15; only the pointer or a hover effect in 2; the text in 4, all `text changed`; a popup that faded in and a
  toolbar that came over a title in 2; the whole view, which scrolled, in 1. The label fits in 17, partly in 6, and
  not in 1 (the scroll).
- **Text in no image.** A masked block showed letters that no image shows, for longer than the settling time, in
  50 stretches (A 5, B 4, C 41; 125 s), all in places that were being compared. In 34 of them (82.5 s; 29 of them
  3 s or shorter, the longest 8.5 s) the readers found text that is in no frame: 29 shown too briefly (a status
  bubble, a suggestion list, a page between two others), 4 while the page scrolled and 1 during typing. In 11 the
  text is in a kept frame, 4 are states in between and 1 is no text. What the engine was doing in those 34: in 27 a
  change of the screen around the block was pending for as long as the text had settled (the third rule of "What
  the recordings changed"), and in 7 it never had the same new letters for the settling time (they went on
  changing, or it took them for new only later in the stretch). In none was a frame due, and in none did a block
  have to wait for its turn.
- **The pointer.** The ticker criterion kept no text out of the comparison: it was on in one place, for 8 s, on a
  participant tile (A). A pointer was moving near the text in 6 of the 34 stretches and stood there in 2, and the
  readers named it as the cause in none.
- **Places of the mask that were not compared** (the other 12 items: A 3, C 6, D 3): 7 show a webcam picture and
  5 a participant tile.

**What that measurement changed: a text under a faint highlight.** In C, a frame that the run with the comparison
off keeps (the title of a browser tab that changed) was missing with the comparison on. Whether a kept screen shows
the text of a block was asked with the rules of two frames, in which a soft change is nothing: a highlight of low
contrast with other letters under it is one component with few strong px (there: 1029 px changed, 97 of them
strongly), and an older kept screen counted as showing a title that it does not have. That question, and the one of
whether an image shows a text that a block noted, now look for letters in a soft change too
(`docs/design-deterministic.md` §3.4); whether a block changed is asked as before. C went from 813 to 815 frames
(that frame is back, and a tab whose title changes while its page loads has two frames, 6.5 s and 4.5 s before the
one that it had, the first of them made by a block); A, B and D are the same frame by frame, and so are all four
with the comparison off. Nine tests in `tests/test_dedup.py` hold it with its corrections below: eight fail on the
engine before the rule (two of them only because that engine cannot be asked the question), four without the
correction for a pointer, and one with the first form of that correction. The stricter question also lengthens the
list of text in no image above by 8 stretches, which a kept screen seemed to show before: the engine has no frame
for them for the two reasons above. What a kept screen shows only through the cursor tolerance stays as it is, the
limit of `reference/parameters.md`: on these recordings, the word replaced for 2.5 s above.

A review of that rule (one reviewer on drawn scenes, another one ran each finding again), and one of its first
correction (three reviewers, three more who ran each finding again), found five things:
- **A pointer switched it off.** With a pointer lying over the block in one of the two images, or one digit changed
  elsewhere in it, the comparison of two frames can answer "cursor" and not "nothing", and the letters were then
  not looked for: an edit under a faint highlight got no image, and a screen with other words came out as a
  revisit. They are looked for now when the block also has a soft change larger than a cursor, and not in the px
  of the cursor itself; a cursor alone stays nothing. The correction gives C the last of its 815 frames (814
  before it; 883 → 884 without the timeline); A, B and D do not change, with the timeline or without, nor does any
  of the 180 + 221 random scenes of the review below. Of the 150 scenes with up to two webcams, one changes, with
  the timeline: two texts that were in no image get one, and a frame that had an image of its own becomes a
  revisit of the image of a text a few characters from it (23 images, 22 before).
- **The first form of that correction went too far.** It looked for letters after every "cursor" answer, and
  what the fit leaves around two cursor-sized things that lie close to each other joins them into one piece
  larger than a cursor. The same text then counted as another one with a pointer at two places (111 of 7017 drawn
  pairs with pointers of 5x8 to 10x16 px at 640x360; 1 of 101 screens that came back was kept again), and so did
  two characters replaced 3 characters apart, which the cursor tolerance takes for nothing everywhere else (58 of
  1127 random small edits). None of these now where there is no faint highlight; with one, see the next point.
  The four recordings have the same frames and entries with both forms, and of 6912 drawn pairs with other words
  under a faint highlight (one to seven pointers of several kinds or a caret in one image or both, or none; in
  half of them a digit changed elsewhere), 4 are not found, as with the first form (4507 without the correction).
- **What the rule still costs with a pointer.** In drawn pairs of one text with a highlight of 20 gray levels on a
  line of one image and a pointer at a random place over the text in each, the stricter question finds letters in 1,
  12, 44, 92 and 146 of the 1500, 1500, 1497, 1491 and 1476 pairs that two frames call nothing or a cursor, for
  pointers of 5x8, 7x11, 8x13, 9x14 and 10x16 px (at 640x360, with an outline of 1 px in the opposite gray). 230 of
  these 295 are a change for two frames when the highlight is taken away: the two places of the pointer touch or lie
  a few px apart, one piece larger than a cursor (the pieces are formed on a grid of 4 px), and the highlight around
  it makes a soft change of the whole. The other 65 are a cursor for two frames without the highlight. The places
  are random, so the rate for two close places is higher: in another draw of 700 pairs with the 10x16 px pointer (16
  of them a change for two frames) it was 53 of 179 with 8 px or less between the two shapes, the outline not
  counted, 4 of 39 with 9 to 11 px and none of 466 further apart. Without the highlight the question finds letters
  in none of the 7017 pairs that two frames call a cursor, and with a pointer in one of the two images only in none
  of 7500, with the highlight or without. A pointer without an outline that is faint against the background (black
  on a dark theme) is a soft change by itself: with no highlight it counts as letters in 1 of 410 such pairs at 9x14
  px, 7 of 350 at 10x16 and 16 of 355 at 12x18 (none at 7x11 and 8x13), before the correction as well; a white
  pointer without an outline, or a black one on a light theme, in none. The cursor tolerance is narrower under such
  a highlight too: of random small edits (1 to 4 groups of 1 to 3 characters replaced) that two frames call nothing
  or a cursor, 76 of 1221 count as other letters (115 of 1214 with a pointer in the block as well), and none of 2372
  without the highlight. The same text, or one a few characters from it, then gets one more image (a known limit, in
  `reference/parameters.md`).
- **Compression noise can count as letters** in a recording that is itself about 640x360, with this rule and
  without it. Still pairs of one text, with a selection in one of the two images and nothing edited: drawn at
  1280x720, brought to the size of the recording, saved there as JPEG and compared at 640x360, 300 pairs for each
  cell. The first number is the pairs in which the block comparison finds letters, as it did before the rule (the
  selection alone is an edit); the second one, those in which only the stricter question does:

  | saved at | selection, gray levels | quality 40 | 55 | 65 | 75 | 85 |
  |---|---|---|---|---|---|---|
  | 640x360 | 17 to 40 | 66 + 54 | 65 + 46 | 53 + 25 | 29 + 23 | 0 + 0 |
  | 640x360 | 45 to 129 | 204 + 0 | 218 + 0 | 199 + 0 | 143 + 0 | 2 + 0 |
  | 852x480 | 17 to 40 | 4 + 0 | 0 | 0 | 0 | 0 |
  | 852x480 | 45 to 129 | 24 + 0 | 1 + 0 | 0 | 0 | 0 |
  | 1280x720 | both | 0 | 0 | 0 | 0 | 0 |

  Through x264 (veryfast, 10 frames per second; one text of three lines with a selection of its first line that is
  on for 4 s and off for 4 s, for 100 s, nothing edited; 25 sequences with a selection of 17 to 40 levels and 15
  with one of 45 to 129 at each size and CRF), the comparison adds an image to those of the comparison off in none
  of the 40 sequences at 640x360 and CRF 23, in 1 at CRF 28, in 1 at CRF 31 and in 16 at CRF 34 (11 of the 15 with
  the stronger selection, up to 3 images more in one, and 5 of the 25 with the fainter one); at 854x480 in 1 of
  160 (CRF 34), and at 1280x720 in none of 160. With a pointer in the block, the pairs that two frames call a
  cursor do the same since the correction above: 37 of 197 JPEG pairs at 640x360 with a faint highlight (35 of
  them are letters without the pointer too), and none of 587 without a highlight. In such a recording a
  selection, or a text that comes back under a faint highlight, can get an image of its own more than once, or a
  `text changed` line (a known limit, in `reference/parameters.md`); `--no-block-compare` gives it the frames of
  before.
- **Outside the mask nothing changes.** The rule holds for the masked blocks of a frame. The rest of a screen is
  compared in the revisit check as before: a line there with other words under a faint highlight is still the
  line of the kept screen.

**What a review of that change found** (three reviewers on drawn scenes, another one ran each finding again; each
correction has a test):
- **A text right next to the webcam.** The first cut took out the cells of the webcam and the cells around them
  that the dilation of the mask reaches. A text within a cell of the region was then in the mask and in no block.
  A line 0 to 4 px under a picture that changes every 4 s, and that changes as often itself, gave 1 frame and no
  entry, where the screen without the picture gives 14 frames and 4 entries (the engine before, with the
  timeline: 25 frames and no entry); and a label 0 or 1 px under a still picture lost its edit. The blocks are now
  what the rest of the screen keeps hot by itself: with the line 0, 1, 2, 4, 8 or 16 px under the picture, moving
  or still, the frames and the entries are those of the screen without the picture.
- **A region some px short of the picture.** The cells next to the region that have a high duty, and whose duty
  does not go on beyond them, are the edge of the webcam: left out, and they turn no block off. A region 8 px short
  on every side (of 640x360) still gives the edit next to it its frame, and one 12 px short when the picture starts
  on the 8 px grid of the cells; one 16 px short does not, as without the timeline.
- **`text changed` for a text that the next image shows.** A text was looked for in the whole component that the
  block was when it showed it. A bar or a ring in that component that looks different in the next image then hid
  that the image shows the text, and a false entry stayed (5 and 3 of the 11 and 15 `text changed` entries of two
  sets of 90 random scenes with bars around a text). A block also remembered itself, not a copy: a pointer that
  came later took px out of what an earlier text was looked for in, and a true entry was lost; and the frames of
  its texts stayed alive until the garbage collector ran (peak 39.9 MB instead of 32.3 in 1200 samples). Now a copy
  of the px is kept, the image shows the text when the two do not differ by letters anywhere in the block as it
  was, and, when they differ by something else, when they are alike where the letters of that text were. No such
  false entry is left in those 180 scenes, and no true entry is lost. In 101 + 120 others with ground truth, 4 of
  1549 `text changed` entries stand for a text that the next image or one of the last 16 screens kept shows: 3
  need more than the 8 comings and goings of a text that a block remembers, and 1 is a block of two texts of which
  each is in another kept frame (a block is compared as a whole). 13 more stand for a text that only an older
  image shows, which the engine no longer holds (`revisit_frames`).

Two limits stay, with their numbers in `docs/design-deterministic.md` §11: the part of a webcam picture that the
region leaves out by more than its edge is screen like any other, and for about 13 s after a webcam of the timeline
leaves the screen a block next to it is not compared (up to about 21 s when the video ends or the layout changes
soon after; an edit made then has its frame when the block is compared again, and none when the page changes
first).

**To check on a recording of your own** in which someone selects text:

```bash
python3 scripts/prepare.py VIDEO   # frames and batches with the comparison; needs a .vtt of the same name, or the local transcription
python3 scripts/calibrate.py VIDEO --grid "block_compare=false,true" --json-out compare.json   # frames before and after
python3 scripts/explain.py --frames-json <frames.json> --frame F0042   # why a frame was kept, with the masked blocks
```

`prepare.py` makes the webcam timeline when the DeepFace environment of the setup exists; `calibrate.py` makes
none. To compare with the webcam first, as `prepare.py` does, give it the spans that the first command left in
`params.ignore_timeline` of its `frames.json`:

```bash
TL=$(python3 -c "import json, sys; print(json.dumps(json.load(open(sys.argv[1]))['params'].get('ignore_timeline', [])))" <frames.json>)
python3 scripts/calibrate.py VIDEO --set "ignore_timeline=$TL" --grid "block_compare=false,true" --json-out compare.json
```

A frame that only the second line of the grid has should show a text that the frames around it do not show, or the
same edit earlier. A `Masked:` line of the batches should be over text, never over a webcam, a ring, an icon or a
clock.

Sources of the four recordings (file pages on Wikimedia Commons, with the license of each):
- A: <https://commons.wikimedia.org/wiki/File:Small_wiki_toolkits_2021_-_Debugging_templates_workshop.webm> (CC BY 3.0)
- B: <https://commons.wikimedia.org/wiki/File:SWT_Indic_Workshops%E2%80%93Writing_user_scripts_and_gadgets_workshop_recording_(Part_1).webm> (CC BY-SA 4.0)
- C: <https://commons.wikimedia.org/wiki/File:Writing_Wikidata_queries_workshop.webm> (CC BY-SA 4.0)
- D: <https://commons.wikimedia.org/wiki/File:Wikidata_Lab_XXXII-_Consultando_o_Wikidata.webm> (CC BY 3.0)
