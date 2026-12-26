# Frame engine calibration (WP1)

Measured on this machine (8 CPUs, Windows 11, Python 3.14.5, numpy 2.4.6, Pillow 12.2, ffmpeg 8.1.2) on
2026-10-06. Other agents were running at the same time, so wall times vary by up to ~2x between runs;
the ranges below are the observed spread. Frozen result: `ALGO_VERSION = "dedup-1.1"`, defaults in
`scripts/va/__init__.py` (`DEDUP_DEFAULTS`, `OUTPUT_DEFAULTS`); the masked text of `dedup-1.3` is in section 10:
set on drawn scenes, then measured on 33 public recordings. The union of two runs of `dedup-1.4` is in section 11,
measured on 29 of them. Tools: `scripts/calibrate.py` (sweeps
on a cached gray stream), `scripts/explain.py` (why a frame was kept / a sample ignored).

**Which engine a number is of.** Sections 1 to 8 are of `dedup-1.1`, but for three scenarios in section 2:
`text_selection` (`dedup-1.3`), and `moved_reference` and `masked_by_webcam` (`dedup-1.4`, with the union). Section 10
is of `dedup-1.3`: one run of the engine. Since `dedup-1.4` the default is two runs, merged. The run of section 10 by itself is `--no-union` in `prepare.py` and `--set union=false` in
`calibrate.py`.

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
`dedup-1.4` adds the two scenes of the union (section 11), `moved_reference` and `masked_by_webcam`, without a new
version: no other video changes.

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
| moved_reference 60 s (code selected every 3 s and edited at 30 s; three marks the size of a pointer at 24 s, a fourth from 38 to 44 s; another file at 50 s) | {0,30,38,50}, no extra; the frame of 38 s added by the union | starts 0 30 38 50, no extra; F0003 has `origin` `plain`. `union` false: 0 30 50, the mark of 38 s is in no frame |
| masked_by_webcam 66 s (code selected for 0.5 s every 3 s while the webcam tile, given as `ignore_timeline`, shows another picture; a picture over the code from 40 to 48 s; another file at 56 s) | {0,40,48,56}, no extra; the picture and the return from it added by the union | starts 0 40 48 56, no extra; F0002 and F0003 (= F0001) have `origin` `plain`. `union` false: 0 56 |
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

## 4. Real fixtures (`dedup-1.1`, lockstep)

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

Every number of this section is of one run of the engine: "with the comparison" or "on" is `block_compare` with
`union` off, and "off" is the run without the comparison, which the union of `dedup-1.4` calls the plain run
(section 11). `calibrate.py` now merges the two by default, so a command of this section needs
`--set union=false` to give its frames again.

The `block_*` thresholds come from drawn screens: still pairs, sequences in numpy, and sequences through x264. Four
public recordings were measured afterwards (the second half of this section), without the webcam timeline and
with it. They changed five rules and no threshold: three are in "What the recordings changed", and two came with
the timeline (the webcam first, and a text under a faint highlight). Twenty-nine more recordings of other kinds
of call were then measured with the engine as it was, and one rule came of them afterwards (2026-12-26: a
highlight is noted when it stays for the settling time, which changes no frame): their numbers, which are of the
engine before that rule, and what they show that the four do not, close the section.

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
download, and nothing of them is in the repository. `calibrate.py --grid "block_compare=false,true"` (today with
`--set union=false`) and the whole `prepare.py` (today with `--no-union`) on each one: the two agree,
`contracts.check_frames` has nothing to say of any `frames.json`, and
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
- **Text in no image.** By the engine's own comparison, a masked block showed letters that no image shows, for longer
  than the settling time, in 45 stretches (A 4, B 4, C 36, D 1; 117 s; two of them in a block that is not compared).
  The readers judged the 44 of A, B and C (113 s); the one of D, 4 s where its webcam is, was not judged. In 30 of the
  44 (72 s; 26 of them 3 s or shorter) they found text that is in none of the kept frames of the sheet (these had no
  second look at the whole recording): 23 shown too briefly (a status bubble of the browser, a page between two
  others), 4 while the page scrolled, 1 during typing, 1 while the whole view changed, and 1 with the pointer moving
  over it. In 9 the text is in a kept frame of the sheet, 4 are states in between and 1 is the webcam of the first
  seconds.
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
- **Text in no image.** By the engine's own comparison, a masked block showed letters that no image shows, for longer
  than the settling time, in 50 stretches (A 5, B 4, C 41; 125 s), all in places that were being compared. In 34 of
  them (82.5 s; 29 of them 3 s or shorter, the longest 8.5 s) the readers found text that is in none of the kept
  frames of the sheet (these had no second look at the whole recording): 29 shown too briefly (a status bubble, a
  suggestion list, a page between two others), 4 while the page scrolled and 1 during typing. In 11 the text is in a
  kept frame of the sheet, 4 are states in between and 1 is no text. What the engine was doing in those 34: in 27 a
  change of the screen around the block was pending for as long as the text had settled (the third rule of "What the
  recordings changed"), and in 7 it never had the same new letters for the settling time (they went on changing, or it
  took them for new only later in the stretch). In none was a frame due, and in none did a block have to wait for its
  turn.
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

**Twenty-nine more recordings** (2026-12-25; the engine and the timeline as above. One rule came of them afterwards
and is further down: the numbers are of the engine before it, unless they say otherwise).
The four recordings above are workshops with code or a query editor on the screen. To see the comparison on other
kinds of call, the pages of 111 files on Wikimedia Commons were read and 43 of them were chosen (community and staff
calls, webinars, tech talks and some tutorials); the license was read on the page of each file before its download. 6
were left out as tutorials, training sessions or a conference talk, and 6 were not needed. Of the 31 that were
downloaded, 2 were left out on a sample of their pictures, without being measured, for having no shared screen (studio
cameras; a conversation filmed in a room). The other 29 were measured as the four were, and every one of them is in
the table: 28 with slides or a shared screen, and a gallery of webcams in which a browser page is shared for 27 s only
(M29), kept as a hard case for the timeline. `prepare.py` made the timeline as it does by default: a full scan on 24
recordings, and none on the 5 in which its probe found no face in the same place in two samples (no face at all in 3
of them).

| recording | kind of screen | min | spans of the webcam timeline (min on the screen) | frames, comparison off → on | made by a block | `Masked:` lines | frames of one run only, on / off |
|---|---|---|---|---|---|---|---|
| M01 | slides presented in a video call, with a column of participant tiles on the right | 37.2 | 72 (37.2) | 74 → 72 (66 → 64) | 1 | 0 | 4 / 6 |
| M02 | slides presented in a call; at times a speaker's camera in full screen | 26.9 | 33 (2.7) | 63 → 62 (52 → 51) | 0 | 0 | 0 / 1 |
| M03 | a call with cameras off: the speaker's still picture most of the time, and a shared browser (a chat web app and other web pages) for 13 min | 41.9 | none | 165 → 165 (161 → 161) | 0 | 0 | 0 / 0 |
| M04 | slides with a small webcam tile in the corner | 32.9 | 3 (32.9) | 28 → 28 (25 → 25) | 0 | 0 | 0 / 0 |
| M05 | shared wiki pages in a browser, and the speakers' cameras in full screen in between | 48.5 | 120 (23.7) | 203 → 187 (164 → 145) | 0 | 1 | 39 / 55 |
| M06 | slides of a webinar (tables, a sample spreadsheet), no camera | 22.3 | none | 46 → 46 (46 → 46) | 0 | 0 | 0 / 0 |
| M07 | slides of a webinar inside a presentation window, no camera | 11.4 | none | 14 → 14 (14 → 14) | 0 | 0 | 0 / 0 |
| M08 | slides, then a shared desktop: terminal, code editor, pages of a code hosting site | 56.4 | none | 592 → 601 (571 → 580) | 9 | 6 | 9 / 0 |
| M09 | webinar in a video call: a shared browser with many tabs (wiki pages, an upload form being filled in, tables) | 45.8 | none | 306 → 315 (277 → 287) | 10 | 3 | 10 / 1 |
| M10 | workshop in a video call: a shared web form builder with a column of webcam tiles beside it, and the gallery of webcams in between | 53.2 | 142 (48.9) | 298 → 300 (282 → 283) | 4 | 4 | 6 / 4 |
| M11 | live-streamed training on a patterned background: two webcams side by side, then slides and a shared wiki editor with a webcam beside them | 53.3 | 21 (53.3) | 214 → 214 (188 → 188) | 0 | 0 | 3 / 3 |
| M12 | workshop in a video call: a shared desktop with a photo editing application (grids of pictures, panels, dialogs), and the speakers' cameras in full screen in between | 16.6 | 33 (7.3) | 130 → 127 (115 → 112) | 0 | 0 | 5 / 8 |
| M13 | team showcase in a web conference: a shared desktop (spreadsheet, documents, web app, wiki, slides) beside the conference panel with the attendee list, a running timer and a webcam tile | 31.5 | 4 (31.2) | 292 → 294 (271 → 274) | 3 | 1 | 4 / 2 |
| M14 | slides presented in a call with one webcam tile beside them | 41.6 | 22 (39.7) | 43 → 46 (32 → 35) | 0 | 0 | 10 / 7 |
| M15 | kick-off call: slides and a shared document (text selected with the mouse at times), with a small participant tile beside them | 59.7 | 2 (2.1) | 90 → 90 (61 → 61) | 0 | 0 | 0 / 0 |
| M16 | webinar recorded with the whole window of the video call: slides, a grid of webcam tiles on the right, the call's toolbar with its clock at the bottom, the chat panel at the end | 30.1 | 127 (30.1) | 145 → 145 (133 → 133) | 0 | 0 | 0 / 0 |
| M17 | workshop in a video call: slides with a column of webcam tiles on the right | 40.6 | 52 (40.5) | 56 → 56 (54 → 54) | 0 | 0 | 0 / 0 |
| M18 | community call of an organisation's staff: a shared browser with web pages, a document and a code notebook, a spreadsheet, and slides; a name tile when the camera is off | 57.2 | 50 (15.8) | 196 → 187 (171 → 165) | 1 | 3 | 2 / 11 |
| M19 | webinar of a public agency: slides with the speaker's webcam inset, and speakers in full screen in between | 64.8 | 122 (49.8) | 179 → 176 (139 → 133) | 1 | 0 | 7 / 10 |
| M20 | webinar: a shared browser with a course dashboard, wiki pages, a page history and the visual editor with a form being filled in | 52.3 | 1 (0.5) | 309 → 316 (278 → 286) | 8 | 1 | 7 / 0 |
| M21 | staff showcase in a video call: shared desktops (browser, code editor, terminal, a phone screen), a filmstrip of participant tiles at the bottom | 45.8 | 42 (4.1) | 472 → 480 (439 → 450) | 8 | 9 | 8 / 0 |
| M22 | tech talk in a video call: slides in a browser, dashboards of a log search tool | 34.6 | 14 (1.6) | 115 → 117 (109 → 111) | 2 | 0 | 2 / 0 |
| M23 | tech talk in a video call: a shared browser with a task tracker and its boards, a filmstrip of participant tiles at the bottom, and the speakers' cameras in full screen in between | 45.4 | 112 (45.4) | 297 → 293 (258 → 262) | 11 | 3 | 39 / 43 |
| M24 | staff showcase in a video call: shared desktops with a rich-text editor being typed in live, a wiki editor, a code editor and a terminal with query results | 31.9 | 34 (7.6) | 239 → 245 (216 → 222) | 7 | 7 | 7 / 1 |
| M25 | tech talk in a video call: slides with code and diagrams | 42.9 | 29 (4.2) | 123 → 123 (93 → 91) | 0 | 0 | 3 / 3 |
| M26 | staff showcase in a video call: shared browsers (wiki pages, an editor, a quiz page), a desktop with a code editor and a phone emulator, a phone screen; the call's status bar under the picture | 29.8 | 44 (14.3) | 234 → 228 (213 → 207) | 3 | 1 | 9 / 15 |
| M27 | tech talk in a video call: slides in a browser, then a task board, with a filmstrip of participant tiles at the bottom | 47.6 | 94 (16.2) | 168 → 167 (144 → 143) | 0 | 4 | 4 / 5 |
| M28 | tech talk in a video call: slides with large print, diagrams and a web table; the speaker filmed in a room at the end | 36.4 | 10 (4.3) | 128 → 114 (116 → 103) | 0 | 0 | 4 / 18 |
| M29 | gallery of webcams, with a shared browser page for 27 s (kept as a hard case for the webcam timeline) | 34.0 | 96 (34.0) | 48 → 39 (38 → 31) | 0 | 0 | 4 / 13 |

The spans are those of the webcam timeline, with the minutes for which one of its regions is on the screen. The frames
are as in the table of the four: in brackets those with an image of their own, and frames of the two runs at most 1 s
apart count as the same frame. In all, 1172.6 min (19.5 h): 5267 → 5247 frames (4726 → 4717 with an image of their
own), 68 of them made by a block (in 13 recordings), and 43 `Masked:` lines (in 12; 32 `highlight only`, 11 `text
changed`; 25 in 11 with the rule for highlights that do not stay, which came afterwards and is further down). On
each of the 29 the replay gives the frames of `calibrate.py`; the whole `prepare.py`, which makes the
timeline itself, gives the frames, the images and the entries of the replay; `contracts.check_frames` has nothing to
say; and `tests/check_run.py` passes what `prepare.py` writes (908 checks in all, no warning). With the comparison
off, no frame is made by a block and `masked_blocks` is empty. No entry of `masked_blocks` touches a region of the
timeline while its span lasts.

**Against `main`.** `main` (`dedup-1.2`, `render-1.3`) was run on the 29 as well, with the same timelines (its
`prepare.py` read them from the cache): `calibrate.py`, the replay and the whole `prepare.py`. On each of them its
engine gives the decisions of the run with the comparison off, in every field that the replay records (sample, kind,
revisit, times, the fraction and the box of the change, the hot fraction), and the same hot segments. So "comparison
off → on" in this table also reads "`main` → `dedup-1.3`" ("this version", below). What
`prepare.py` of `main` writes for the 29: no `masked_blocks` in `frames.json` and no `Masked:` line; 291 batches
where this version has 293; for the 4478 frames that both keep at the same sample with an image of their own, the
same image file byte for byte; on the seven recordings that are the same in both runs (below), the same
`batch_NNN.md` but for the folder names in the paths; and its own `tests/check_run.py` passes what it
writes (902 checks, no warning).

What the table shows:

- **Seven recordings are the same in both runs** (239 min): the same frames and images, no frame made by a block and
  no line. They are slides with no camera (M06, M07), slides beside webcam tiles that stay for the whole call (M04,
  M16, M17), a call with the cameras off (M03), and slides and a shared document in which text is selected now and
  then (M15: the mask was empty for 98% of the time, and no block was compared).
- **Where a camera is on the screen, the comparison mostly keeps fewer frames of it.** With the comparison on, a pair
  is read without the webcam of the timeline. M05 has 16 frames fewer, M28 14, M18 and M29 9, M26 6, M23 4, M12 and
  M19 3, M02 and M27 1; M14 has 3 more. (M01 has 2 fewer as well, but not of a camera: they are of a video that plays
  inside a slide.) Of the 392 frames that only one of the two runs has, the readers put 285 down to a camera picture
  or a participant tile (109 with the comparison, 176 without; 283 for the second reader). Counting those alone, the
  numbers above are the same but for M18 (10 fewer), M23 (9 fewer), M10 (1 fewer) and M14 (6 more, and 3 fewer of
  other pictures); for the second reader they are 11 fewer in M28 and 7 fewer in M26. The hot segments of the two
  runs differ in 21 of the 24 recordings that have a timeline (not in M04, M15 and M20; M16 and M17 are among the 21,
  with the same frames) and in none of the 5 without one, where the only frames that the comparison alone has are
  made by a block (M08, M09). M11 and M25 keep their number of frames, with 3 in each run that the other does not
  have.
- **A shared desktop or browser gets a few frames more, made by a block:** M08 has 9 more (9 made by a block), M09 9
  (10), M21 8 (8), M20 7 (8), M24 6 (7), M10 2 (4), M13 2 (3) and M22 2 (2). M23 has 11 frames made by a block and 4
  frames fewer in all, M26 3 and 6 fewer, and M01, M18 and M19 have 1 each.

Two readers judged 774 items on contact sheets, each on their own: every frame and every image that only one of the
two runs has (425), every `Masked:` line (43), every stretch of letters under the mask that, by the engine's own
comparison, no image shows (152), and places of the mask that were not compared (154: for each recording the longest
of each cause, up to 20). A third reader settled the 52 on which the two differed in the main answer. On 32 more they
agreed on it and differed in a detail that is counted below (what made a frame in 11, why a text is in no image or
what the pointer did in 16, whether a label fits in 5): there the answer of the first reader is counted, and the count
with the answers of the second is given where it differs. The sheet of a frame had the frame, the kept frame before
it, what the other run shows at that time, the kept frame with the most alike letters at the same place and the one
most alike as a whole; "a text that no other frame shows" was at first judged against those. A second look, by two
more readers who agreed on every item, then took the 34 frames made by a block and the 4 images that had got that
answer, each with the two kept frames before and after it, the kept frame of the whole recording with the most alike
letters at the same place (when it is not one of those) and up to five in which the same letter shapes are found
anywhere on the screen (a search at the size of the analysis: it does not find the same text at another size or broken
into other lines). It moved 8 of the 34 frames and 1 of the 4 images; 2 more frames were moved afterwards on the whole
pictures, where a page had cut off the link or the heading that has the text. The numbers below are after that. The
four recordings above had no second look, as their pictures were no longer at hand: there the answer is against the
panels of a sheet (5 of the 29 frames and 5 of the 14 images, with the timeline), and the readers' notes say of 2 of
those 10, a frame made by a block and an image, both of B, that the finished text is in a frame of a neighbouring
sheet.

- **Frames that only the comparison gives** (186, in 21 recordings; 65 of them made by a block). Of the 65, 24 show a
  text that was found in no other kept frame of the recording, 29 a text that another frame shows too, 9 a state in
  between, and 3 no text: a row of rating icons in a web form, whose shapes changed (2, M10), and a logo on clothing
  under the region of the timeline (M19: the first of the two limits above). The 24 are a link address in the status
  bar of the browser (9), a tooltip or a popup (3), typed text (2), the caption of an animated picture in a page,
  which changes with its steps (4, M20), the digits of a timer in a menu bar (3, M21: below), a loading message in the
  status bar (2) and the sum in the status bar of a spreadsheet (1). Of the 29, the first sheets showed the other
  frame for 19, the second look found it for 8 and the whole pictures for 2: a tooltip or a popup that another frame
  has a little away from that place (3), two that repeat the text of the link under them (M21; M09, with a prefix
  added: on the whole pictures) and one whose name is the heading of the page that the next two frames show (M21: on
  the whole pictures); a link address that the same place shows again 139 s and 150 s later (2, M23); and typed text
  that later frames show at another height of the screen (2, M24). What made the 65: a link address that a hover puts
  in the status bar in 20 (in 1 of them the address goes away; 16 for the second reader, who called the other 4 a
  popup), typing in 16, a tooltip or a popup in 11 (15 for the second reader), a page that loads in 5, a setting that
  changed the shape of the rating icons in 2, a selection in 1, a camera picture or a tile in 2, and something else in
  8 (the 4 captions, the 3 frames of the timer, a folder that opened in a file tree). Of the other 121, which the
  state machine made, 98 show no text (96 of them a camera picture or a participant tile; 95 for the second reader),
  19 a text that another frame shows too, 3 a text that no other frame of their sheet shows (a window and two scroll
  positions; they had no second look) and 1 a state in between; the readers put 107 of the 121 down to a camera
  picture or a tile.
- **Frames that get an image of their own** (16, in 9 recordings: both runs have the frame, and it is a revisit
  without the comparison): 3 show a text that was found in no other kept frame (a link address in 2, a popup of a map
  in 1), 1 a line that is still being typed and that the next two frames show continued, 7 a text that another frame
  shows too, 5 no text.
- **Only without the comparison** (206 frames and the image of 17, in 18 recordings): 165 show no text (161 of them a
  camera picture or a tile; 159 for the second reader), 43 a text that another frame shows too, 1 a state in between,
  and 14 a text that the readers found in no other frame of their sheet. Of these 14, 2 are in a frame of the run with
  the comparison 1.5 s and 2.5 s later (a dialog, a form field); 1 is the elapsed time of a video player; 3 are a page
  that was searched, opened and scrolled within 12 s, which the two runs cut at other samples (M11: the run with the
  comparison has 2 frames of its own there, 1 of them with a text that no other frame of its sheet shows); 2 are lines
  of a chat projected on a wall behind a speaker who is being filmed (M28); and 6 are states that only this run keeps:
  a menu that was open for 2.5 s and a link address that was in the status bar twice for 1 s (M23), a card that a
  video shows while it plays inside a slide (M14), and in M26 a build message that was on for 1.5 s and two positions
  of a list that is scrolled in a phone emulator. All six are below, and the union of `dedup-1.4` has a frame for
  each of them (section 11).
- **`Masked:` lines** (43). None is on a webcam, a participant tile or a speaking ring. One is on a clock: a timer in
  the menu bar of a shared desktop (M21, below). 4 are on icons or pictures of a page that change under the pointer:
  rows of rating icons in a web form (3, M10) and two small pictures in a web table (M08). 31 are on text of the
  screen; 5 on text with something else in the rectangle (the list of a phone emulator with its pictures, in M26; 4
  times the control bar of a slide show, icons and the number of the slide, in M27); 1 on the caption inside that
  animated picture (M20); and 1 on a blank page bottom in which a link address came up (M23). What changed there: a
  highlight or a selection in 22 (16 a selection or another highlight of text, 3 the fill of the rating icons, 3 the
  control bar while it fades); the text in 13 (the 11 `text changed` lines, and with `highlight only` the digits of
  the timer and a status bar that came up over a page); only the pointer or a hover effect in 6; something else in 2
  (a folder that opened in a file tree; the control bar that went away). The label fits in 33, partly in 7 and not in
  3 (the timer, the status bar, the control bar that went away); for the second reader, in 28, partly in 12 and not
  in 3. 15 lines, all `highlight only`, stand for 1 s or less.
- **Text in no image.** By the engine's own comparison, the mask covered letters that neither the image in force, nor
  a screen already kept, nor a frame kept up to 4.5 s after the end of the stretch shows, for longer than the settling
  time, in 152 stretches of 18 recordings (362 s): 82 in places that were being compared, 70 under cells of high duty,
  which are not compared. In 83 of them (184 s; 74 of them 3 s or shorter, the longest 14.5 s) the readers found text
  that is in none of the kept frames of the sheet (the one before, the next one, and at times one kept during the
  stretch). These had no second look at the whole recording: a search for the letter shapes found the text of at least
  8 of them (19 s: 2 in M09, 4 in M13, 2 in M21) in a kept frame further away. Of the 83, by the readers: 61 shown too
  briefly (mostly a link address in the status bar, a caption card, a page or a menu that was open for a moment, a
  notification), 10 while the page scrolled, 7 while a page loaded, 1 during typing and 4 for another reason (one of
  them the digits of the timer); the second reader has 60, 10, 7, 2 and 4. In 51 of the 152 the text is in a kept
  frame of the sheet, 10 are states in between and 8 are no text. Of the 83, 48 are in compared places and 35 under
  cells of high duty. M09 has 23 of them (13 are the caption card of a slide show of photos, each readable for 1.5 s),
  M26 14, M21 13 and M13 12.
- **The pointer.** The readers could name a pointer moving over the text as the cause of a text in no image, and
  neither did so in any of the 83. A pointer was moving in the text or right beside it in 10 of them and stood there
  in 6 (in 1 it could not be told; in 2 for the second reader); a sheet shows two moments of a stretch, its middle and
  its end. A text whose letters did not stay the same for longer than the settling time is not among these stretches,
  whatever interrupted it. 10 of these 17 are in M26: 8 in pages shown in a phone-size view (6 of them while the page
  was being scrolled), 1 in a dialog of the phone emulator and 1 in a menu of the call. The ticker criterion kept text
  out of the comparison in one recording: a caret that blinks at the end of a line of notes (M10, 68.5 s and 3 s),
  where the letters stay the same. Its other places are what it is for (a time stamp burned into the picture of M04,
  for 32.7 min; the clock of a page header in M26, for 64.5 s), camera pictures, the corner of a call tile in which a
  tiny level meter shows at first (M24, 172 s) and, for 1.5 s, the icons of a dock (M13).
- **Places of the mask that were not compared** (154 items): 122 show a camera picture, 6 a participant tile, 6 a
  video or an animation, 2 a clock, 2 something else, and 16 text of the screen. Of these 16, 13 are under cells of
  high duty: pages and lists that are being scrolled (M13, M26, M28), code that is being typed and a status bar (M08),
  the output of a terminal (M21), an answer that a chat application writes line by line (M03) and the caption card of
  the slide show (M09). 2 are the blinking caret of M10, and 1 is the chat projected behind the speaker of M28. A
  speaking indicator is on the screen in three recordings: on webcam tiles (M16; three places, for 85 s, 303 s and
  870.5 s), as a ring that pulses around a large avatar (M26, 12 min) and as that level meter (M24). The first two
  stayed under cells of high duty (two of the places of M16 under the ticker criterion as well) and the third under
  the ticker criterion: none was compared, and none got a frame made by a block or a line.

**What these recordings show that the four do not.**

- **A clock that the ticker rule does not see** (M21). A timer in the menu bar of a shared desktop, with digits about
  5 px tall at 640x360, got 3 frames made by a block and a `highlight only` line of 6 s. Its cells were in the mask by
  recurrence alone: while the line lasts, 11 to 15 small changes in a window of 63 to 74 pairs (19.7 to 24.7 a minute;
  the rule asks for 8), a tick share of at most 0.05 where the ticker criterion asks for 0.30, and a duty of at most
  0.23. The ticker criterion counts changes the size of a pointer, and most changes of this timer are not: from 373.5
  to 410.0 s of the recording, 16 pairs of samples change 70 to 92 px of it, each as one piece 24 to 30 px wide and 6
  to 8 px tall (the digits with the small icon beside them), and a piece that low counts as a pointer only up to 12 px
  of width; 4 more pairs change a piece of the size of a pointer (one of them while about half of the screen changes,
  and there the ticker rule does not count it). So most are small changes, which the recurrence rule counts. For 17.5
  s of those 36.5 no change of the timer reached the threshold, which keeps its duty low. As a block, of the 320 px
  around the timer (the block that is compared has 768), 70 to 92 differ from the frame in force when the digits do,
  about as many brighter as darker, and the answer goes between `highlight`, `letters`, `other` and "the same" from
  one sample to the next. A `highlight` answer was noted from its first sample: three runs of 2, 1 and 1 samples made
  the line, which is gone with the rule below. Nothing is missed there: the 3 frames are noise for the analyst, and
  so was the line.
- **Lines on pictures and icons that change under the pointer.** Small pictures in a web table that fade while the
  pointer is over them (M08, 0.5 s) and rows of rating icons whose fill follows the pointer (M10: 0.5 s, 0.5 s and 9.5
  s) are an even change of the same shapes, a `highlight` for the comparison. So is the control bar of a slide show
  while it fades in or out (M27: 3 lines of 0.5 s, and one of 16 s for the time it was gone).
- **`highlight only` for 1 s or less.** In this measurement a `highlight` answer counted from its first sample, so
  that a selection made and taken away within a second had its line. Of the 15 lines that stand for 1 s or less, 4
  are such selections or highlights of text; 5 are only a pointer or a hover effect (the pictures of M08 among them),
  5 the rating icons (2) and the control bar (3), and 1 the folder that opened.
- **The rule that takes most of these lines out** (in the engine since 2026-12-26; the other numbers of this section
  are of the engine before it, unless they say otherwise). A run is a row of samples with the same answer, and a run
  of `highlight` answers counts only when it stays for the settling time, as a run of letters does: three samples in
  a row at the defaults. On the 29 recordings 18 of the 43 lines go, one gets shorter, and every frame and every
  image stays (the engine with the rule was run on the 12 recordings that have lines; the other 17 have no entry to
  lose). Gone: the timer, 2 of the 3 lines on rating icons, the 4 on the control bar, the 6 for a pointer or a hover
  effect, the folder, and 4 selections or highlights of text of 1 s or less. A line goes from the first to the last
  moment noted, so 3 of the 18 stood for longer and were made of short runs only: the timer (6 s), a pointer or
  hover effect (2.5 s) and the control bar while it was gone (16 s). Kept: the 11 `text changed` lines and 14
  `highlight only` ones, 12 of them selections or highlights of text that stand for 1.5 s or more (the other 2: the
  status bar, and the third line on the rating icons, which the rule cuts from 9.5 s to 1.5 s). By recording: M08
  6 → 1, M10 4 → 2, M18 3 → 2, M21 9 → 4, M24 7 → 6 and M27 4 → 0; M05, M09, M13, M20, M23 and M26 keep theirs (1, 3,
  1, 1, 3 and 1). That is 25 lines in 11 recordings. The rule takes 4 true lines with it and leaves the 3 frames of
  the timer as they are. It does not ask what the highlight is: whatever the comparison takes for the same text on
  another background and stays for more than a second still gets its line, a hover effect that rests on a text or
  icons that fill under the pointer included.
- **Why the rule is in the engine now: what the analyst wrote with and without it.** For the 19 recordings in which
  the two runs differ by a frame with text or have a line, the batch reports of the analyst were written with the
  prompts and the models of the workflow, twice, and for each of the 43 lines two readers who did not know which
  version they had said whether what the report tells about the region helps, is neutral or misleads; a third, who
  tried to refute them, read the reports that say something about the region. Without the rule the report helps on
  28 lines, is neutral on 7 and misleads on 8; with it, on 26, 15 and 2 (the 13 batches that the rule changes were
  written again with it, twice; the other lines keep the answers above). Without any line, as on `main`, it is 13,
  25 and 5. With the two readers alone it is 27, 10 and 6 without the rule, 26, 16 and 1 with it, and 13, 26 and 4
  without any line; 8 of these classes are next to the limit between two of them (6 of the run without the rule, 2
  of the run without any line). The 6 lines that stop misleading are in M08 and M21: the report spoke of a highlight
  where a pointer passed (4), a folder opened and the timer counted; on 4 of them the report now helps, and on 2 it
  is neutral. In exchange 6 lines that helped are neutral now: 4 effects of the pointer, an animation, and a
  selection of 0.5 s that the report no longer mentions. These readers saw the pointer in more lines than the first
  ones did: in 2 of the 4 selections that go, and in 1 of the 12 that stay.
- **The four recordings above were not run with the rule:** their files were no longer at hand. Of their 24 lines
  with the timeline, 7 are `highlight only` and stand for 1 s or less, so the rule takes them out: by the readers of
  those recordings, 5 of the 7 are selections of text, 1 a pointer or a hover effect and 1 something else. So the
  rule costs 4 true lines on the 29 recordings and 5 more on these four. The 4 `text changed` lines stay; the two
  of 2.5 and 3 s can get shorter, because a short highlight at the start or at the end of an entry no longer
  counts (on the 29 recordings none of the 11 did). For the other 13 `highlight only` lines (1.5 to 38 s) the
  measurement kept the entries and not their runs: it is not known which of them stay or get shorter.
- **A state of 1.5 to 2.5 s beside a block, kept only without the comparison** (the menu of M23, the build message of
  M26). Both runs see the change start, and with the comparison on the pending change is smaller. In M23 the last kept
  frame is another one, which a block made 9.5 s earlier: 1744 px against 2948. In M26 it is the same frame in both
  runs, but the emulator beside the message is under the mask: 0.5 s after the change began the rest of the screen
  counted as the kept frame again, and the pending change started over, with 491 px against 18645. A change within 2%
  of the pending one does not restart the settling (`settle_noise_rel`), and 2% of less is less: what the pointer did
  in the menu (41 px), and the 140 px of the progress bar that moves in the message itself, restarted the wait with
  the comparison on and not without it, and the menu closed and the message went before the settling time was over.
- **A link address that came twice for 1 s, kept only without the comparison** (M23). With the comparison on, the
  status bar of the browser is a block that is compared, and the last kept frame is one that this block made 13.5 s
  before the address came, with another address. The new one, which differs from it in a word, stood for 1 s, went,
  and came back for 1 s: two samples each time, where the settling takes three. The block did not even start to wait
  for it: two kept frames of about two minutes earlier show an address with the same word and another number at its
  end, and the comparison took the new address for that one (a difference of a few characters counts as a cursor, also
  against the screens already kept). Outside the mask a change of up to 73 px was pending at the same moments, at the
  top of the page and not in the status bar (the title of the page is a link, which is underlined while the pointer is
  over it), and it went back both times. With the comparison off, the last kept frame is 22.5 s older than the
  address. A part of the status bar left the mask, in both runs, 1 s before the address came, and without the
  comparison it differed from that frame by 483 px: the change was pending for 3 s, and the motion frame that the
  engine then kept happens to show the new address.
- **What changes beside a camera** (M26: a phone emulator on a shared desktop, beside the window of the call with its
  camera; M14: a video that plays inside a slide, beside the webcam tile). With the comparison on, the pairs are read
  without the camera, more changes beside it count as small or local ones, and more of that part of the screen is in
  the mask. In M26 the recurrence rule takes the emulator: 33 to 42 of the 160 cells of its screen are hot for 44 s,
  and with the dilation and the fill all 160 are in the mask (with the comparison off, where the camera makes a pair
  large when it moves: at most 5 hot cells, 30 in the mask). Under the mask the screen of the emulator is compared as
  a block, but for 14.5 s in between, while up to 12 of its cells have a high duty: it got one frame, when its letters
  stood for the settling time, and one `text changed` line; two positions of a list that was scrolled there, each in
  two samples, where the settling takes three, are in motion frames of the run without the comparison only. The first
  came while the emulator was not compared. At the second, three earlier kept frames have an empty dark area where the
  list is, a difference that the comparison does not take for letters, and so the list also counted as shown. In M14,
  118 of the 304 cells around the video are in the mask with the comparison on and 72 with it off. A video is not
  compared as a block, and what it changes outside the mask is then cursor-sized (190 to 314 px, where the run without
  the comparison sees 1540 to 1690): the card that the video shows for 4.5 s has no frame. Without a camera in the
  picture the two runs have the same mask.

**To check on a recording of your own** in which someone selects text:

```bash
# frames and batches with the comparison and the union; needs a .vtt of the same name, or the local transcription
python3 scripts/prepare.py VIDEO
# frames before and after the comparison, without the union
python3 scripts/calibrate.py VIDEO --set union=false --grid "block_compare=false,true" --json-out compare.json
python3 scripts/explain.py --frames-json <frames.json> --frame F0042   # why a frame was kept, with the masked blocks
```

`prepare.py` makes the webcam timeline when the DeepFace environment of the setup exists; `calibrate.py` makes
none. To compare with the webcam first, as `prepare.py` does, give it the spans that the first command left in
`params.ignore_timeline` of its `frames.json`:

```bash
TL=$(python3 -c "import json, sys; print(json.dumps(json.load(open(sys.argv[1]))['params'].get('ignore_timeline', [])))" <frames.json>)
python3 scripts/calibrate.py VIDEO --set "ignore_timeline=$TL" --set union=false \
  --grid "block_compare=false,true" --json-out compare.json
```

Without `--set union=false` the second line of the grid is the union of the two (section 11), not the run with the
comparison.

A frame that only the second line of the grid has should show a text that the frames around it do not show, or the
same edit earlier. Not every one does: of the 65 such frames that a block made on the 29 recordings, 24 show a text
that was found in no other kept frame of the recording, 29 a text that another kept frame shows too (a tooltip a
little away, a link address that comes back), 9 a state in between and 3 no text. A `Masked:` line of the batches
should be over text, never over a webcam, a participant tile or a speaking ring: none of the 67 lines of the 33
recordings was. One was over a small timer, and four were over icons or pictures of a page that change under the
pointer (above); with the rule for highlights that do not stay, one of the 25 lines left on the 29 recordings is over
such icons, and none over a clock.

Sources of the four recordings (file pages on Wikimedia Commons, with the license of each):
- A: <https://commons.wikimedia.org/wiki/File:Small_wiki_toolkits_2021_-_Debugging_templates_workshop.webm> (CC BY 3.0)
- B: <https://commons.wikimedia.org/wiki/File:SWT_Indic_Workshops%E2%80%93Writing_user_scripts_and_gadgets_workshop_recording_(Part_1).webm> (CC BY-SA 4.0)
- C: <https://commons.wikimedia.org/wiki/File:Writing_Wikidata_queries_workshop.webm> (CC BY-SA 4.0)
- D: <https://commons.wikimedia.org/wiki/File:Wikidata_Lab_XXXII-_Consultando_o_Wikidata.webm> (CC BY 3.0)

Sources of the 29 recordings (file pages on Wikimedia Commons, with the license of each):
- M01: <https://commons.wikimedia.org/wiki/File:September_2023_Future_Audiences_office_hours_part_2.webm> (CC BY-SA 4.0)
- M02: <https://commons.wikimedia.org/wiki/File:MCDC_Open_Community_Call_April_4_2024.webm> (CC BY-SA 4.0)
- M03: <https://commons.wikimedia.org/wiki/File:Student-Ambassadors-Onboarding-Call_(African_Wikimedia_Technical_Community).webm> (CC BY-SA 4.0)
- M04: <https://commons.wikimedia.org/wiki/File:GMT20260904-162424_Recording_1920x1080.webm> (CC BY-SA 4.0)
- M05: <https://commons.wikimedia.org/wiki/File:Global_GLAM_-_First_call_-_2024-11-12.webm> (CC BY-SA 3.0)
- M06: <https://commons.wikimedia.org/wiki/File:Data_Entry_Webinar-_Submit_for_Success!.webm> (public domain)
- M07: <https://commons.wikimedia.org/wiki/File:Webinar-_Understanding_the_DPRP_Evaluation_Report.webm> (public domain)
- M08: <https://commons.wikimedia.org/wiki/File:Webinar_%E2%80%A2_Numenta's_Open_Source_Development_Tooling_with_GitHub.webm> (CC BY 3.0)
- M09: <https://commons.wikimedia.org/wiki/File:Webinaire_WLE_B%C3%A9nin_du_29_Juillet_2020.webm> (CC BY-SA 4.0)
- M10: <https://commons.wikimedia.org/wiki/File:Atelier_outils_num%C3%A9riques_-_le_cas_Tripetto_(M%C3%A9diHAL_4046022).webm> (CC0)
- M11: <https://commons.wikimedia.org/wiki/File:Como_editar_e_criar_artigos_na_Wikipedia.webm> (CC BY 3.0)
- M12: <https://commons.wikimedia.org/wiki/File:Post_Photograph_Processing_Workshop-1_recording_02.webm> (CC BY-SA 4.0)
- M13: <https://commons.wikimedia.org/wiki/File:Localisation-team-showcase-20111031.ogv> (CC BY-SA 3.0)
- M14: <https://commons.wikimedia.org/wiki/File:Future_Audiences_October_call_-_2025_10_09_14_49_WAT_-_Recording.webm> (CC BY-SA 4.0)
- M15: <https://commons.wikimedia.org/wiki/File:Movement_Charter_Ambassadors_kick-off_convo_(2022-11-17_14_07_GMT%2B1).webm> (CC BY-SA 4.0)
- M16: <https://commons.wikimedia.org/wiki/File:Festa_da_Wikimedia_em_Portugu%C3%AAs_-_Webin%C3%A1rio_Dom%C3%ADnio_p%C3%BAblico_e_autores_locais.webm> (CC BY-SA 4.0)
- M17: <https://commons.wikimedia.org/wiki/File:Recording_of_online_workshop_Wiki_for_Botanists_2025.webm> (CC BY 4.0)
- M18: <https://commons.wikimedia.org/wiki/File:Recording_of_the_Wikimedia_AI_community_call_16_May.webm> (CC BY 4.0)
- M19: <https://commons.wikimedia.org/wiki/File:CDC_Medetomidine_Webinar_for_Clinicians.webm> (public domain)
- M20: <https://commons.wikimedia.org/wiki/File:1Lib1Ref_Webinar_for_Librarians_with_the_SLIC_Wikimedian_in_Residence.webm> (CC BY-SA 4.0)
- M21: <https://commons.wikimedia.org/wiki/File:CREDIT_-_September_2016.webm> (CC BY 3.0)
- M22: <https://commons.wikimedia.org/wiki/File:Tech_Talk-_Using_Kibana4_to_read_logs_at_Wikimedia.webm> (CC BY 3.0)
- M23: <https://commons.wikimedia.org/wiki/File:Phabricator_for_Wikimedia_projects.webm> (CC BY 3.0)
- M24: <https://commons.wikimedia.org/wiki/File:CREDIT_-_December_2016.webm> (CC BY-SA 3.0)
- M25: <https://commons.wikimedia.org/wiki/File:A_preliminary_look_at_Parsoid_internals.webm> (CC BY 3.0)
- M26: <https://commons.wikimedia.org/wiki/File:CREDIT_-_January_2017.webm> (CC BY-SA 3.0)
- M27: <https://commons.wikimedia.org/wiki/File:Tech_Talk_-_Kanban_-_An_alternative_to_Scrum%3F.webm> (CC BY 3.0)
- M28: <https://commons.wikimedia.org/wiki/File:Tech_Talk_-_Let's_talk_about_web_performance.webm> (CC BY 3.0)
- M29: <https://commons.wikimedia.org/wiki/File:Zoom-%D0%B2%D1%81%D1%82%D1%80%D0%B5%D1%87%D0%B0_%D0%92%D0%B8%D0%BA%D0%B8-%D0%BA%D1%80%D0%B0%D0%B5%D0%B2%D0%B5%D0%B4%D0%BE%D0%B2_%D0%A1%D0%B5%D0%B2%D0%B5%D1%80%D0%BE-%D0%B7%D0%B0%D0%BF%D0%B0%D0%B4%D0%B0_%D0%A0%D0%BE%D1%81%D1%81%D0%B8%D0%B8_15_%D0%B0%D0%B2%D0%B3%D1%83%D1%81%D1%82%D0%B0_2021_%D0%B3%D0%BE%D0%B4%D0%B0_(1).ogg> (CC BY-SA 4.0)

## 11. The union of two runs (`dedup-1.4`, 2026-12-26)

`main` (`dedup-1.2`) keeps a few short states of the screen that the engine with the block comparison lets go ("Only
without the comparison", section 10). By default the engine now reads the samples twice: the run as configured (the
first run) and the same engine with `block_compare` off (the plain run). The two lists are merged: every image of the
first run stays, and a frame of the plain run is added when the first has no image of its state at that time. The
rule is the docstring of `scripts/va/union.py`; `reference/parameters.md` has it in short ("How a frame becomes
unique", item 10).

**What was run.** The 29 recordings of section 10 (19.5 h, 140706 samples at 2 per second), with the webcam timelines
of that measurement; the four recordings measured first in that section were not run, as their files were no longer
at hand. Each one was decoded once, and its samples went through the two runs and the merge with the code of the
stage (`Engines` of `scripts/va/union.py`). The three lists of a recording were compared with lists made before:

- **The first run is the engine without the union.** On each of the 29 its list is that of `dedup-1.3`, frame by frame
  (sample, start, kind, revisit): 5247 frames, 4717 with an image of their own. Its masked-block records are those of
  `dedup-1.3` with the rule for highlights that do not stay: 25.
- **The plain run is `main`.** On each of the 29 its list is that of `main` (`dedup-1.2`), compared in the same way:
  5267 frames.
- **The merged list is the expected one** on 28 of the 29: the added frames, their times, the starts that move and
  the counts are those that a separate implementation of the rule gives on the stored lists. On M19 the engine adds
  one frame more. It compares a frame of the plain run outside the hot mask of that very sample; the other
  implementation left out every cell of the hot segment around it, also those that got hot later.
- **The frames stage gives that list.** On the 10 recordings in which something is added, `run_frames_stage` (the shared
  decode with its spool of JPEGs) wrote the same frames, added ones and records, an image file for every frame that
  has one, and a `frames.json` that `check_frames` accepts; no pass had to be repeated.

**What the union adds.** 27 frames in 10 recordings: 25 with an image of their own and 2 as a revisit. In the other 19
the list is that of the first run.

| | frames | with an image | masked-block records |
|---|---|---|---|
| plain run (`main`) | 5267 | 4726 | none |
| first run (`--no-union`) | 5247 | 4717 | 25 |
| the union | 5274 | 4742 | 24 |

The 10 recordings (their kinds of screen are in the table of section 10). In brackets, frames with an image of their
own; "starts moved" counts the frames of the first run whose start is another one on the merged list:

| recording | plain run | first run | union | added images | added revisits | starts moved | records, first → union |
|---|---|---|---|---|---|---|---|
| M01 | 74 | 72 (64) | 75 (67) | 3 | 0 | 2 | 0 → 0 |
| M09 | 306 | 315 (287) | 316 (288) | 1 | 0 | 0 | 3 → 3 |
| M10 | 298 | 300 (283) | 302 (285) | 2 | 0 | 0 | 2 → 2 |
| M11 | 214 | 214 (188) | 215 (189) | 1 | 0 | 1 | 0 → 0 |
| M13 | 292 | 294 (274) | 295 (275) | 1 | 0 | 1 | 1 → 1 |
| M14 | 43 | 46 (35) | 50 (38) | 3 | 1 | 1 | 0 → 0 |
| M19 | 179 | 176 (133) | 177 (134) | 1 | 0 | 0 | 0 → 0 |
| M23 | 297 | 293 (262) | 302 (270) | 8 | 1 | 4 | 3 → 3 |
| M24 | 239 | 245 (222) | 246 (223) | 1 | 0 | 0 | 6 → 6 |
| M26 | 234 | 228 (207) | 232 (211) | 4 | 0 | 2 | 1 → 0 |

- **Nothing of the first run is lost.** All of its 5247 frames are on the merged lists. A revisit of the first run may
  give way to an added image; it did not happen here.
- **What became of the 5267 frames of the plain run:** 4580 have an image of the first run of the same moment, 249 are
  camera views, 5 show nothing new against the image before or after, 406 are other revisits, and 27 are on the list.
- **The added images are up for 1.5 to 38 s**, 164 s in all (the one of M19 for 38 s, the others for 16.5 s at most).
  11 frames of the first run have another start: 10 begin later (1 to 9.5 s), because an added state is up until
  then, and 1 begins 15 s earlier (M26), where the plain run had already captured its screen.
- **One record goes** (M26, a `content` one): an added image is on the list for the whole of its time.

**The states of section 10 that only the plain run kept.** The six that are described there are all on the list now,
each with its image: the menu and the link address of M23, the card of the video of M14, and the build message and the
two positions of the list of M26.

**Is what it adds useful?** Blind judges read the frames in the study in which the rule was chosen. By their labels:

- 11 useful frames were in the plain run only. 10 of them are on the merged list. The one that is not is a minor note:
  a chat projected behind a speaker who is being filmed (M28), refused by the test for a camera view.
- Of the 25 added images, 24 were in that study: 10 are those useful frames, and the other 14 add nothing: 7 where
  the difference is not text (4 camera, 1 transition, 1 near copy of a page, 1 pointer over a button) and 7 with a
  text that brings nothing new.
- The 25th, the one of M19, was not in the study. Two blind judges read it afterwards, among four other frames of
  that recording, and both call it a difference of the camera only, which a reader loses nothing without: the slide
  is the one of the image before it, and another person is in the webcam tile. The tile is under the webcam timeline
  and the mask; what the comparison saw is its lower edge (164 px in two pieces, at 640×360).

These numbers need four caveats:

- **They were judged on an earlier form of the rule**, applied to the stored lists. The rule of the engine differs from
  it on these recordings in three starts, each 0.5 s later (M01, M11, M13: an added state now lasts as long as the
  plain run saw it), and in the frame of M19. The other frames are the same.
- **This is not an independent result.** 13 of the recordings had been held out, and the rule was put together after
  they were opened: its limit of 4 s comes from a loss seen in them.
- **In what the agents write the gain is smaller.** In the same study the agents of the workflow wrote their reports
  from the merged lists of the 9 recordings in which that rule adds a frame, and the final report for 5 of them; two
  blind judges read each case.
  The batch reports state clearly 8 of the 10 recovered items (those from the lists of `dedup-1.3`: none). In the
  final reports, 3 of the 8 recovered items of those recordings are stated clearly (`dedup-1.3`: none), and 3 of the
  32 useful items of `dedup-1.3` (`dedup-1.3`: 5). In 10 judgements against `dedup-1.3` the union has no advantage in
  completeness (preferred 3 times, `dedup-1.3` 5 times, 2 equal) or overall (3 and 6, 1 equal); for accuracy it is
  preferred 3 times and `dedup-1.3` never (7 equal). The margins are slight at most. Two chains of one version differ
  as much in completeness and overall (4 to 2 in 6 judgements), and were equal in accuracy in all 6. In a
  later blind reading of the 24 added images, mixed with 24 other frames of the same batches, no judge found one
  misleading; 1 of the 14 that add nothing by the labels above helped the reader, and in 5 of them both judges saw
  a minor note. The agents were not run on the lists of this engine.
- **The two thresholds were seen on these 29 recordings only** (a camera view from 20% of the screen moving, or from
  50% of it under the webcams of the timeline). No recording outside them has been measured with the union.

**What it costs.** The plain run took 306.0 s of CPU for the 140706 samples, 2.2 ms per sample (1.0 ms in M03, 3.7 ms
in M01), beside the 417.5 s of the first run (3.0 ms per sample). By recording that is 2.7 to 19.6 s. The merge itself
took 0.6 s for the 29 together, 0.16 s at most. The gray samples that the merge compares are held in memory, deflated:
63 KB each on average, and 32 MB for the recording that holds the most (M21, 480 pictures). Nothing is decoded twice.
The machine has 4 cores and was running other work: these are CPU times, not wall times.

**Known limits** are in `reference/parameters.md`, with those of the comparison. Each has a test in
`tests/test_union.py` or is the chat of M28, above.

**To repeat it** on a recording, with `$TL` the spans of its webcam timeline (the end of "To check on a recording of
your own", section 10):

```bash
python3 scripts/calibrate.py VIDEO --set "ignore_timeline=$TL" \
  --grid "block_compare=false,true;union=false,true" --json-out union.json
python3 scripts/explain.py --frames-json <frames.json> --frame F0042   # what the merge did there ("union:" lines)
python3 scripts/prepare.py VIDEO              # the union, as the skill runs it
python3 scripts/prepare.py VIDEO --no-union   # the first run alone
```

The grid prints four lines. The first two are the plain run (without the block comparison the union has nothing to do,
and the second line says so), the third is the first run and the fourth the union, which ends with what it added:
`union +3 img +0 rev` for M01.
