# Parameters: what each one does and when to change it

The values below are the ones calibrated on the real fixtures and on the synthetic videos (`ALGO_VERSION`
`dedup-1.1`; `dedup-1.2`, `dedup-1.3` and `dedup-1.4` changed none of them), frozen in `scripts/va/__init__.py`
(`DEDUP_DEFAULTS`, `OUTPUT_DEFAULTS`, `BATCH_DEFAULTS`). The exception is the masked text of `dedup-1.3` (the
`block_*` ones), set on synthetic scenes and then checked on 33 public recordings, none of them a fixture of
the tests. `dedup-1.4` adds one switch, `union` (item 10 of "How a frame becomes unique", below).
The measurements and the reason for each adjustment to the design are in `tests/data/calibration.md`. Changing
a frame parameter changes the cache key: the video is extracted again.

## Through the skill: the options of the call

| option | when to use | what it costs |
|---|---|---|
| `--sensitivity high` | a small change that matters did not become a frame: a number, a short word | more frames, more batches, more tokens |
| `--sensitivity low` | too many frames from compression noise or a large cursor | may miss a small change |
| `--ignore-region x,y,w,h` | the density warning suggested a region: webcam, clock, animation | what changes there stops counting |
| `--ignore-timeline FILE.json` | a webcam that exists only in some layouts of the call: camera alone, then a screen share, then the gallery; with the DeepFace environment, the skill already makes this timeline (below), and a file given here prevails for its video | the region stops counting only during its spans; the file comes from `scripts/webcam_mask.py --timeline` |
| `--webcam-timeline on\|off` | the default `auto` needs nothing. `on`: a webcam on screen only briefly escaped the probe (60 frames); `off`: skip DeepFace in this call | `on`: the full scan even when the probe finds no face (about 24 min per hour of 1080p video); `off`: the webcam only goes through the automatic mask |
| `--range hh:mm:ss-hh:mm:ss` | only one part matters, or to go deeper into a segment of an earlier run | the first segment of a new video still extracts the whole video (it stays in the cache) |
| `--max-batches N` | to test the objective before the whole run | partial coverage, stated in the report |
| `--speakers "SPEAKER_01=Name;…"` | the subtitles have generic labels (WhisperX, or the skill's own transcription) and you know the names. The label is the one in the subtitles, `SPEAKER_01`, also when the file has it in brackets (`[SPEAKER_01]: …`, as the WhisperX command line writes it) | redoes only the subtitles and the batches, without re-extracting frames |
| `--num-speakers N`, `--whisper-model`, `--audio-language` | a video without subtitles, which the skill transcribes: [below](#local-transcription-a-video-without-subtitles) | the transcription, once per video; another count redoes only the speakers |
| `--parallel N` | `1` against rate limits; up to 6 with many short videos | — |
| `--analyst-effort medium` (or `low`) | to save on a simple video, without a dense screen | measured on 14/10 (13 batches, an Excel screen): `medium` cost ~US$ 0.7 less (−13%), but had ~5 p.p. fewer complete facts and ~3 p.p. less precision |
| `--curation batches` | a long video in which one batch changes the reading of the next (a demonstration in several steps) | Opus curator before each batch: ≈ 2× the cost (measured: US$ 9.9 vs 5.4 on a 13-batch video, with no recall gain) |
| `--curator-effort medium` (or `low`) | to save on the curator on a simple objective | every curator call: the plan (ledger and prompt of batch 1), the per-batch curation with `--curation batches`, the per-video reports and the synthesis. The curator writes what the user reads: below `high`, expect less complete reports and a weaker plan. `xhigh`/`max` cost more and are worth it only on a hard objective over many batches. In earlier versions it applied only to the per-batch curation; a resume of such a run applies its value to every curator call from then on |
| `--analyst-model haiku` | a simple screen, a short video or a test run, to save on the batches, the bulk of the agents | Haiku is the cheapest; it misses more on a dense screen (small text, spreadsheets). `opus` reads dense screens better at a much higher cost, multiplied by the number of batches. Default `sonnet` |
| `--curator-model sonnet` | to save on the curator, a handful of calls per video (more with `--curation batches`) | the curator plans, keeps the ledger and writes the reports: a weaker model gives weaker plans and reports. `fable` is the most capable and the most expensive. Default `opus` |

`--sensitivity`, `--ignore-region` and `--ignore-timeline` change the extraction: the frames are extracted again, and the
subtitles come from the cache. So does a webcam timeline with spans, the first time it is made, and
`--webcam-timeline off` on a video that has one. For several regions, separate them with `;` in the request
(`ignore_region: 0.80,0.75,0.20,0.25; 0.00,0.00,0.20,0.06`). The other parameters on this page exist only
on the `prepare.py` command line, for manual use and calibration; the skill does not pass them.

**Region in fractions.** `x,y` is the top-left corner and `w,h` the width and the height, from 0 to 1
relative to the displayed frame. Examples: a webcam in the bottom-right corner, `0.80,0.75,0.20,0.25`; a
clock strip at the top, `0.00,0.00,1.00,0.05`. Prefer the region the warning suggests, which comes already
measured.

**Region over time.** A fixed region holds for the whole video: when the call starts with the camera alone
and a screen share comes in later, it also hides the shared content that falls where the webcam was.
`ignore_timeline` masks each region only during its span, on top of the automatic mask, which still sees
the webcam and covers what blinks around it (name labels, speaking rings); what the timeline changes in that
mask is in the next paragraph. What it removes is the webcam
frames the automatic mask lets through: on a 28-min Teams call (screen share, then gallery), 204 frames
became 182, two thirds of the frames whose change was inside a webcam went away (28 to 9), and no screen
content was lost.

The webcam of the timeline comes first (since `dedup-1.3`, with the comparison of masked text on, which is the
default; item 6 of "How a frame becomes unique", below). The automatic mask still sees it, but reads the rest
of the screen as if it were not there: whether a change is large or small, and whether a pointer or a caret
counts as motion, no longer depends on how much the person on camera moves. A text that someone types or
selects next to a webcam then behaves as it does on a screen without one: the mask may take it, and the
comparison of masked text gives its edits their frames. One thing is still read on the whole screen, webcam
included: the layout changes, at which the automatic mask starts over. A webcam of half of the screen or more
whose picture changes at once and then holds still (a camera in full screen that switches views) counts as one
each time. The webcam itself is no part of a masked text: while
it is on the screen, the masked texts are those that the rest of the screen keeps in the mask by itself. A
text right under the webcam is compared on its own, what only the webcam keeps masked around itself is not
compared as a text, and no `Masked:` line and no frame of a masked block comes from the region of the webcam.
With `--no-block-compare` the webcam is read with the rest of the screen, as before `dedup-1.3`, and the union
stops too (item 10). The second reading of the union always reads the webcam that way: that is one of the two
reasons why it keeps frames that the first one does not.

The region may be some px short of the picture (8 to 15 px on each side at 640×360, depending on where its
side falls on the 8 px grid): what changes all the time right next to it counts as its edge. Beyond that, the
part of a webcam picture that the region leaves out is screen like any other (a face in full screen, where the
region comes from the proportions of the face and covers the person, not the room behind): see "Known
limits". So is a webcam without the timeline (no DeepFace environment, `--webcam-timeline off`, or a face that
the detector missed), and one that has just left the screen: for about 13 s after its span ends the automatic
mask still holds its cells (up to about 21 s when the video ends or the layout changes soon after).

**The timeline the skill makes** (`webcam_timeline`, default `auto`). When the DeepFace environment of
the setup exists (step 8 of [`setup.md`](../setup.md)), `prepare.py` makes the timeline of each video
before extracting its frames, with `scripts/webcam_mask.py`. First comes a probe of up to 60 frames spread
over the video (one every 10 s in a video shorter than 10 min): if no face shows up in the same place in
2 of them, there is no webcam, the timeline is empty and the full scan does not run. Otherwise the full
scan, one sample every 2 s, writes the timeline. A video of 10 s or less goes straight to the full scan:
its probe would have one frame, which cannot show a face in 2. Each sample is timed by the frame's own timestamp, so the
spans also fall in the right place in a variable frame rate (VFR) recording, such as a screen recording
that only gets frames when the screen changes. There the probe's seeks miss, because OpenCV seeks by
counting frames: the probe checks where each one landed and goes through the video from the start for
the parts left without a sample. A probe that still does not cover the video counts for nothing, and the
full scan runs. The timeline stays in the video's cache (`webcam-<h8>/`), and every later run reuses it,
also with `range` and `max_batches`. Its spans enter the frames key like an `ignore_timeline` file, so an
empty timeline changes nothing. The environment must be the setup's: deepface 0.0.104 and the YuNet
weights with their SHA-256, both in the timeline's cache key, so a timeline is never reused across
detectors; another version or damaged weights count as no environment, with a warning. `on` skips the
probe and always runs the full scan (without the environment, `prepare.py` stops with exit code 3);
`off` does not run DeepFace. A video with its own
`ignore_timeline` file keeps that file and gets no automatic timeline, even when the file has no spans:
an empty file turns the timeline off for that video alone. A failure becomes a warning, and the video is
extracted without the timeline. Measured on the same 4-core laptop:
- **1080p calls:** the probe took 55 to 66 s on three of them, plus about 7 s to load DeepFace, and
  found a face in all three.
- **3024×1964 screen recording** (VFR, 3 min): all 19 seeks landed in their part, so there was no pass
  from the start. The probe took 40 to 90 s and found no face, so the full scan (about 6 min by the
  estimate) did not run.
- **9-min 1080p call** (VFR, 16 frames/s on average): all 55 seeks also landed. Probe and full scan took
  4 min 13 s, against up to 5 min in the estimate, and made 3 spans (54 frames became 53). A 16 frames/s
  constant copy of the call gave the same 3 spans, to the second.

The estimate counts the worst case, probe and full scan, for each video whose timeline is not in the
cache yet, plus one decoding pass for the probe when ffprobe sees a variable frame rate.

The file, one per video:

```json
{"video": "C:/videos/call.mp4",
 "ignore_timeline": [{"start": 0, "end": 1834.5, "region": "0.80,0.00,0.20,0.20"},
                     {"start": 1830, "end": 3600, "region": "0.00,0.00,0.50,0.50"}]}
```

Times are seconds of the video (also with `range`), the region is in fractions as above, and
`[start, end, x, y, w, h]` also works as an entry. `"video"` (path, or just the file name) says which video
of the run it is for; without it, the file is accepted only in a run of one video. In the request, one line
`ignore_timeline: <file>` per file. `scripts/webcam_mask.py VIDEO --timeline FILE.json` writes it: it finds
the faces with DeepFace every 2 s and the camera window around each face. DeepFace runs in a separate Python
environment, which the setup creates (`check_environment.py --install-deepface`). It keeps the faces with a
YuNet score of 0.85 or more, below DeepFace's 0.9. On 60 frames of that call checked by eye, 0.9 missed 16
of 303 faces, 15 of them between 0.86 and 0.89, and nothing that was not a face scored above 0.73; the
timeline covered 92% of the live webcams with 0.9 and 98% with 0.85, and no region fell on the shared
screen with either. On four more recordings (2 h 18 min, 1080p and 720p captured from the browser), all
94 regions of 0.85 came from real faces: webcams, profile photos and a meeting-room camera. The gain is
largest in the 720p captures, where the webcams of the side strip are small and score mostly between
0.85 and 0.9: in one of them, the two webcams of the strip were masked 24 and 12 minutes longer than with
0.9. Things that are not faces also score in that band (percentage badges on a slide, up to 0.89), so
the score alone does not keep them out: the rule of the span does, 3 samples in the same place with
motion, and the badges were in a single sample. Two cases to know: a camera window can come out wider
than its tile (one covered the edge of the shared window for 28 s), and when a screen share shows a
Teams window, its webcams are masked like any other. The environment variable `yunet_score_threshold`
sets another score, from 0.75 up to but not including 1, written with a point: lower scores let in more
false faces, and at 1 YuNet finds no face. Any other value stops the script before it loads DeepFace.
Cost measured on a 4-core laptop CPU, for a 1080p 60 fps call: 24 min per hour of video (34 with the
machine busy), three quarters of it in the face detection, the same with either score; the extraction of
the skill takes 3 to 6 min per hour on the same video.

## Local transcription (a video without subtitles)

When a video has no `.vtt` of the same name, `prepare.py` transcribes it with `scripts/transcribe.py`,
which runs WhisperX 3.8.6 in the transcription environment of the setup (step 6 of
[`setup.md`](../setup.md)), one video at a time, before the webcam timeline and the extraction. The values
below are in `TRANSCRIBE_DEFAULTS` (`scripts/va/__init__.py`).

| option | when to use | what it costs |
|---|---|---|
| `num_speakers` | always worth giving, and the skill asks for it: it guides pyannote when it splits the voices. `3` when you know it; `2-4` or `4+` when you only know roughly; `1` for a lecture or a monologue (pyannote does not run, and every cue is `SPEAKER_00`); `auto` when nobody knows. The numbers go from 1 to 20: for more people than that, give a minimum (`20+`, or `5+` when only some of them speak). The form's `Not sure` gives a range instead: an agent counts the people in 12 screenshots of the video ([`speaker-count.md`](speaker-count.md)): the ones seen speaking are the minimum, the ones in the meeting the maximum (with more than 20 in the meeting, only the minimum: `4+`) | on a transcribed video, another count redoes only the speakers, not the speech: on a CPU, about the length of the video (40% of the whole) |
| `whisper_model` | `large-v3` on a CPU, or on a Mac's GPU, when `large-v3-turbo` gets names or technical terms wrong; `medium` or `small` for a quicker, rougher pass; `large-v3-turbo` on an NVIDIA GPU that runs out of memory | another model transcribes the video again; `large-v3` takes two to three times as long as `large-v3-turbo` |
| `audio_language` | the language came out wrong (a warning says when the detection was not confident), or the video mixes languages and one of them should prevail | transcribes the video again |

How a video is transcribed:

1. **Audio.** ffmpeg decodes the audio track at 16 kHz, in memory. A video without an audio track gets
   empty subtitles, with a warning.
2. **Language** (`auto`). Whisper's language detection over up to 6 windows of 30 s with speech (voice
   activity detection) in the first 15 minutes, instead of the first 30 s, which in a call are often
   silence. Below a probability of 0.6, a warning suggests `audio_language`.
3. **Speech.** In blocks of about 10 minutes (a video of up to 15 minutes is one block), each cut at the
   quietest half second within 30 s of its boundary, so that no word is cut in two. Each block is a
   checkpoint (`partial/chunk_NNN.json`): an interrupted transcription resumes at the first block missing.
   On a CPU, `int8` with batch 8; on an NVIDIA GPU, `float16` with batch 16, halved at each out-of-memory
   error, then `int8_float16`, before giving up. On a Mac with Apple silicon, Whisper runs on the GPU with
   MLX Whisper (`float16`): the same voice activity detection cuts each block into the same chunks of up to
   30 s of speech, and each chunk is decoded on its own, as in the other path (no text carried over from the
   chunk before, the words timed by step 4; up to 224 tokens per chunk, as there); its decoding is greedy,
   with Whisper's temperature fallback, where the other path searches 5 beams. MLX is used only once it
   decodes a second of audio on the GPU at the start of the transcription (out of memory included);
   otherwise the CPU transcribes, with a warning. Out of memory on a chunk, MLX's cache is cleared and the
   chunk tried once more. A crash that kills the process while Whisper is on the GPU has the video
   transcribed again on the CPU (reference/troubleshooting.md, "`transcribe.py crashed`").
4. **Words.** The alignment model of the language (wav2vec2; the Portuguese one comes with the setup, the
   others at their first use) gives each word its time. Without a model for the language, or when the
   alignment fails, the times stay per segment, with a warning. On a Mac with Apple silicon it runs on the
   GPU (PyTorch's MPS) when, on a piece of the video's speech, the most likely character of 98% of the
   frames is the one the CPU gives; otherwise, or when it fails there, on the CPU.
5. **Speakers.** pyannote (`speaker-diarization-community-1`, with the Hugging Face token of step 7 of the
   setup) splits the audio into turns, with `num_speakers` as the exact, minimum or maximum count. Each word
   goes to the turn it overlaps the most, or to the nearest one within 1 s; a word without a time (a
   number, a symbol) takes the speaker of the word before. Without the token, or without access to the
   model, the subtitles come out without speakers, with a warning. On a Mac with Apple silicon, pyannote
   runs on the GPU (MPS), and again on the CPU when it fails there; on the CPU from the start when the GPU
   failed the alignment of the same video or gave it unlike the CPU (step 4). A crash that kills the process
   while the alignment or the speakers are on the GPU has them run again on the CPU.
6. **Cues.** A new cue at each sentence, at each change of speaker, at a pause of 0.8 s or more, and before
   going past 8 s or 160 characters: short cues, which the subtitle parser does not need to repair. A
   word whose speaker was not found is labelled `SPEAKER_?`.

The `.vtt` follows the WhisperX style the parser already reads, with the language in its header and a
`NOTE` that says how it was made (the skill reads the last line of the `NOTE` back):

```text
WEBVTT
Language: en

NOTE
Subtitles generated automatically by the video-analysis skill (WhisperX 3.8.6, large-v3-turbo, language en, 3 speakers (requested: 3)). If you edit this file, the skill no longer replaces it.
video-analysis: {"asr":"…","content_sha1":"…","diar":"…","diarized":true,"language":"en","mode":"pyannote","model":"large-v3-turbo",…}

00:00:01.020 --> 00:00:04.310
SPEAKER_00: Good morning, let's start with today's agenda.
```

In the text of a cue, `&`, `<` and `>` are written as `&amp;`, `&lt;` and `&gt;`, as WebVTT asks, and the
parser turns them back: a sentence such as "a grade < 5 or a grade > 9" reaches the batches whole, instead of
losing what looks like a tag. The `NOTE` also keeps the revision of this format (`render`). Subtitles the
skill generated with another revision are written again by the next `prepare.py` of that video, from the
transcription in the cache: nothing is transcribed, and it takes about a second. When the cache cannot give
them back (`--gc` removed the transcription, for one), or the person edited the file, they stay as they are.

The whole video is transcribed, even with `range`, once: every later run of that video, with any range,
reuses it. The estimate counts it (`videos[].transcript.estimate_s`) with the cost model in
`TRANSCRIBE_DEFAULTS["cost"]`: a fixed start plus seconds of work per second of audio, per phase (speech,
words, speakers) and device. Measured on a 4-core 2017 laptop CPU with `large-v3-turbo` (a 9-min meeting,
25 min in all): 86 s to start (the imports, the model, the language), then 1.17 s per second of audio for
the speech, 0.39 for the words and 1.0 for the speakers, 2.7 times the length of the video
(`tests/data/calibration.md`, section 9). The other models on a CPU are scaled from that one, and the
NVIDIA figures are not measured. Neither are the Apple silicon ones (`mlx`): they are scaled from published
figures of MLX Whisper and of pyannote on MPS. The `NOTE` of subtitles transcribed on a Mac's GPU says
`WhisperX 3.8.6 with MLX Whisper 0.4.3 on the Apple GPU`.

## How a frame becomes "unique"

Items 2 to 9 describe one reading of the samples, one run of the engine. By default the engine reads them twice,
and item 10 says how the two lists of frames become one.

1. **Sampling.** 2 samples per second, in grayscale at 640×360, only for comparing.
2. **Comparison with the last kept frame**, not with the previous sample: slow change and typing
   accumulate until they count.
3. **Two thresholds per pixel**, on the brightness difference (0 to 255): above the weak one, "changed a
   little"; above the strong one, "changed a lot". The changed pixels become blobs on a grid, and noise
   blobs are dropped: the tiny ones and the ones too faint, with less than 25% strong pixels (hover
   shading, camera grain, keyframe recompression).
4. **Cursor.** Up to 3 pointer-sized blobs (≈ 49 px tall at 1080p, which covers 150% scaling) count as
   "cursor only": the old position, the new one and the blinking text cursor. Up to 6 small blobs of that
   size that add up to at most 2 cursors do too: the pointer plus the highlight of the taskbar or of the
   tabs.
5. **Hot regions.** What changes by itself for a long time (webcam, the ring around whoever is speaking)
   leaves the comparison. So do stopwatch, clock and spinner, by a criterion of their own ("ticker"):
   cursor-sized new content in at least 30% of the sample pairs; the blinking text cursor goes back to the
   same state and does not count. The mask is computed over a ±30 s window, cut at layout changes (a large
   change followed by calm within 2 s, which also catches a screen that loads little by little), so as not
   to hide content of the shared screen.
6. **Masked text.** A text that someone selects and unselects again and again recurs like the ring around a
   speaker, so it leaves the comparison too, but its letters are still compared with the ones already saved,
   leaving out an even change of the background. Only the background changed: a selection, nothing is kept.
   Other letters, still for the settling time: an edit, a frame of its own. Letters already seen: nothing
   (a kept image shows them when the block does not differ from it by letters; a highlight of low contrast
   in one of the two, which item 3 takes for too faint, does not hide other letters there, nor does a pointer
   that lies over the block as well).
   Only text counts: a ring, of one line or of two, a border, an icon or a photo gives nothing (what the test
   still takes for text is under "Known limits"). A text that comes where the last kept frame has a photo is an
   edit. A photo that takes the place of a text is not: it waits for the mask to go away, as before. A block in
   which something changes in 30% or more of the sample pairs is not compared: a webcam, a video, or a selection
   that changes every 1.5 s or faster. A webcam that the timeline has ("Region over time", above) is taken out
   first and is no part of a block. A block with a clock in the text, or with a pointer that trembles next to
   it, is compared without those cells and one cell around them (`block_tick_margin`), unless something large
   keeps changing elsewhere at the same time (Known limits, below). A clock alone that the ticker rule sees
   leaves nothing to compare (one that it does not see is under Known limits).
   While a change on the rest of the screen is pending, the block makes no frame: the frame of that change
   shows the block too. `frames.json` lists what was seen (`masked_blocks`), and the batch has a `Masked:`
   line ([`contracts.md`](contracts.md), section 4).
7. **Settling.** A change only becomes a frame after 1 s of stability, and the image is that of the last
   sample of that second: the most complete state, with the last character typed. A flicker of up to 2% of
   the pending change does not restart the wait. During continuous scrolling or typing, a "motion" frame
   comes out every 4 s, with the interval doubling up to 30 s. A tooltip that appears and disappears does
   not become a frame.
8. **Revisit.** A screen the same as one of the last 16, within 10 min, reuses the earlier image. The test
   only runs with at least 25% of the frame outside the mask.
9. **Camera.** In camera footage, everything moves: the extraction drops to ~2 frames/min ("heartbeat")
   and warns.
10. **Second reading and merge** (`union`, since `dedup-1.4`). The same samples, from the same decoding, also go
    through a second run of the engine without the comparison of masked text (item 6): the plain run, the engine
    of before `dedup-1.3`. The first run finds the edits under the mask, but it lets go a few short states of the
    screen that the plain run keeps: a frame that a masked text made becomes its reference for the whole screen,
    and beside a webcam of the timeline its mask is larger. The merge keeps every image of the first run and adds
    a frame of the plain run that has an image of its own, unless one of these holds, asked in this order:
    - the first run took an image of the same moment: at most 1 s (the settling) before or after; or at most 4 s
      (the "motion" interval) after, while the plain run saw no new change; or at most 4 s before, while the
      plain run was still following the change;
    - it is a camera view: a "heartbeat"; or the plain run's mask covers 20% of the screen or more at the image
      or in a stretch of the mask (`hot_segments`) that reaches into the 4 s after it, counted with every place
      that was masked in that stretch; or the webcams of the timeline cover 50% or more;
    - the comparison of items 2 to 4, outside the ignored regions and the plain run's mask of that sample, finds
      it the same as the image that the first run shows before it or after it. A pointer alone is a difference
      here, but not against the image before it while a frame of the plain run is up on the list (an added state,
      or the return from one) and the first run has no frame of that moment: the screen is then back.

    An added state ends where the next frame of the list starts: as a rule, where the plain run saw it end. When
    the screen goes back to an image of the list, the list gets a revisit of it, without a new image (with
    `--no-revisit`, a frame with the image that the plain run took there); a revisit of the first run gives way to
    an added image at most 1 s from it. The `Masked:` entries are those of the first run, cut where an added frame
    begins or ends; a `text changed` one loses the time of the frames from the plain run that have an image of
    their own on the list (a revisit takes nothing from it). In `frames.json` an added frame has
    `"origin": "plain"` ([`contracts.md`](contracts.md), section 4). The second run takes about 2 ms of CPU per
    sample, some 16 s for an hour of video. The 20% and the 50% are constants of `scripts/va/union.py`, not
    parameters: they were set on 29 public recordings and checked on no others.

Each frame stores `start` (when the change began), `captured_at` (the instant of the image) and `end` (the
start of the next one). The intervals are contiguous and cover the whole video; a cue belongs to the frame
whose interval it crosses.

The end of the video is the end of its picture, or of its audio when the audio goes on for 1 s or more
after the picture: the last frame then covers that tail, and the speech in it is kept. When the picture
stops 1 s or more before the end that the file announces for it, the video fails (exit code 4) if ffmpeg
reported a read or decode error or if the file holds fewer video packets than its header announces: the
file was cut short (a download, a copy or a recording that did not finish). Otherwise the track just ends
early, and the last frame covers the rest, with a warning. A WebM or MKV without a duration in its header
(written live, by a browser or a recorder) is measured from its packets.

## Comparison and sensitivity

| parameter | normal | low | high | what it is |
|---|---|---|---|---|
| `t_lo` / `t_hi` | 16 / 40 | 20 / 50 | 12 / 32 | weak and strong thresholds of brightness difference |
| `cursor_h_frac` / `cursor_w_frac` | 0.045 / 0.030 | 0.060 / 0.040 | 0.035 / 0.024 | maximum size of a "cursor" blob, as a fraction of the frame height |

The same at all three levels: up to 3 cursor blobs (`max_cursor_blobs`), or up to 6 adding up to at most
2 cursors (`cursor_scatter_blobs` 6, `cursor_scatter_px` 2.0); a blob with fewer than 3 px
(`min_blob_px`), or below 0.5% of the frame (`weak_only_min_frac`) with fewer than 2 strong px or less
than 25% strong px (`min_strong_px`, `min_strong_ratio` 0.25), is noise; an 8 px grid, with a cell active
from 4 changed px up (`cell_px`, `cell_active_px`).

**Known limits.** The cursor tolerance hides a change of one digit or up to ~4 characters; such changes
accumulate against the last kept frame and end up showing, and `high` reduces the effect. When a screen
comes back with such an edit already in it, that frame is a revisit, and the edit waits for the next image
of that screen. A pointer that touches the changed characters can hide a somewhat longer edit while it
stays there, in a masked text or not (8 characters of one line, in two words, in a drawn case): the pointer
and the word it touches make one piece that passes for a cursor, where the word alone does not. The
grayscale difference does not see a color swap with the same brightness (red ↔ green); an icon that also
changes shape is detected.

In a masked text (item 6 above), the cursor tolerance is the same, also against the images already kept (a
text that differs by up to ~4 characters from what one of the last 16 shows there counts as shown), and
these edits are missed as well: one
that only shows under the selection, in text of low contrast, until the selection goes away; one in text over
a photo or a gradient, in an image or in a chart; a narrow text that takes the place of a wide picture with
hard edges (the text a third of its width or less); any edit in a block that also holds a video, a webcam
that the timeline does not have, the part of a webcam picture that the region of the timeline leaves out by
more than its edge while it moves most of the time (when it changes only now and then, the block is compared:
see below), or a webcam of the timeline in the 13 s or so after it left the screen (up to about 21 s when the
video ends or the layout changes soon after); any edit in a
block whose selection changes every 1.5 s or faster and keeps doing so (its cells then change in 30% or more
of the sample pairs, as those of a video do); and one under a clock or under a pointer that trembles, or
within one cell of them. A pointer that trembles, a caret that blinks in the text or a clock in it also takes the
whole block out of the comparison when it changes, in 30% or more of the sample pairs, while something large
changes on the screen (strong changes in over 0.3% of the px or weak ones in over 5%: a video, the selection
of several lines itself, a webcam elsewhere in which someone moves a lot and that the timeline does not have).
An editor with a blinking caret in the selected text, next to such a webcam, is not compared: its edit waits
for the mask to go away, as before `dedup-1.3`. With the webcam in the timeline, it is compared. All of these
edits show when the mask goes away, or some time after the pointer stops, if the
text is still there and no frame was kept meanwhile: such a frame has the edit in its image, or in none when
it is a revisit of an earlier screen.
A text that goes back to a version that an earlier image shows gets neither a frame nor a `Masked:` line, so
the batch does not show that it went back until the mask goes away, up to 25 s after the last selection:
the frame that comes then is a revisit when the whole screen is one that an earlier image shows.

While something around the block keeps changing (a list that scrolls next to it, a video that is not masked
yet), the block is treated as the rest of the screen: the frames are those of that change, at its pace, and a
text that comes and goes between two of them is in no image and has no `Masked:` line, as it would outside the
mask. And a text counts as shown only by the last 16 screens kept (`revisit_frames`): when a block shows more
texts in turns than that (a tile with the names of 20 people), a text that comes back is new again and gets
one more frame.

With a webcam of the timeline on the screen, the pairs are read without it, so a part of the screen that someone
operates quickly (a phone emulator beside the window of the call, in one recording) can get hot by recurrence,
where the webcam used to make those pairs large. It is then compared as a block, but only while none of its
cells has a high duty: a state of it that stands for less than the settling time, or that comes while it is not
compared, has no frame, where the engine without the comparison kept motion frames of it. More of a video that
plays beside the webcam is in the mask too (a video inside a slide, in another recording), and a video is not
compared: a card that it showed for 4.5 s had no frame. And a state of 1.5 to 2.5 s next to a block (a menu, a
status message) can miss its frame when a block made a frame shortly before, or when the screen without the
masked part had just looked like the last kept frame again: the pending change is then smaller, and less flicker
is enough to restart the settling (`settle_noise_rel`). So can a text of a compared block that stands for less
than the settling time (a link address in a status bar, twice in two samples), which the engine without the
comparison can catch in a motion frame; that address also counted as shown, being a few characters from the one
of an earlier image.

The paragraph above describes the first run alone, and its cases are what the union (item 10) is for: on the
recordings in which they were seen, the positions of the emulator's list, the card of the video, the menu, the
status message and the link address each have their frame with it. On 29 recordings, 11 useful frames were in the
plain run only, and the union has 10 of them. What stays lost:
- what neither run keeps. The plain run does not compare a masked text at all, so the union brings back none of
  the edits missed in a masked text, above, unless the text is outside the plain run's mask;
- a frame of the plain run that is refused as a camera view, even when it shows text: the one useful frame of the
  11 that is not back is a chat projected on the wall behind a speaker who is being filmed;
- a state within 4 s of an image of the first run that answers for the same moment (item 10): that is a limit on
  how often one stretch of the screen is photographed, not a proof that the two images are equal.

The union has limits of its own, all on the side of a frame too many or of an interval that is not exact:
- An added image does not always bring something. On those recordings it added 25 images, and 15 of them show
  nothing new: a camera, a transition, a near copy of a page, a pointer over a button, a text already seen.
- A screen that the plain run kept twice can be added twice: an added image is compared with the images of the
  first run right before and after it, not with older ones nor with the other added ones.
- Nothing limits the number of added revisits. A text selected every 3 s beside a webcam of the timeline, whose
  picture changes in the same samples, gave 44 frames where the first run has 2, in a drawn scene (4 images). It
  needs that coincidence: with a webcam that moves on its own, nothing was added.
- When the screen goes from an added state back to one that was refused as a camera view when the plain run kept
  it, nothing moves in it now and the image that the first run shows there is another screen, the added state runs
  on to the next frame of the list. (A camera view that still moves ends it, when the first run has an image before
  it to go back to.)
- An added state is cut at the instant of its image when the first run dated its next frame from before that image
  and took it before the plain run saw the state end.

The other way round, a text that never stops (a log, live captions) counts as edits; the limit of frames per
block, below, contains it. A pause of 1 s in the typing gives the state in between a frame, as it does outside
the mask. Initials in an avatar count as text the first time they are seen. A browser status bar or a tooltip
is text: it can give a `Masked:` line, sometimes a frame. A highlight is noted when it stays for the settling
time, as other text is: a selection made and taken away within a second gives no line, and neither does a
pointer or a hover effect that passes over the text, a picture that fades or a control bar that fades in and
out. On 29 recordings that took out 18 of 43 lines and no frame: the 6 that the readers put down to a pointer or
a hover effect alone, 8 on icons, a control bar, a timer and a folder that opened, and 4 selections or
highlights of text of 1 s or less (a line goes from the first to the last moment noted, so 3 of the 18 stood for
2.5 to 16 s and were made of such short moments only). What stays for more than a second is noted whatever it
is: a pointer or a hover effect that rests on a text can still give a `highlight only` line. A clock or a timer
whose tick changes a piece wider than a pointer is not what the ticker rule looks for and is compared as a text:
in one recording a timer with digits about 5 px tall at 640×360 and a small icon that changes with them (one
piece 24 to 30 px wide) got 3 frames. Icons of a page whose look changes evenly under the pointer and stays so
for more than a second (rating stars that fill) can get a `highlight only` line, and a row of icons whose shapes
change can get a frame. In a recording
that is itself about 640×360 and compressed, the compression noise of a text can count as other letters: a
selection alone, of any contrast, can then get an image of its own, sometimes more than one, or a `Masked:` line
that says the text changed. It is rare at 852×480 and was not seen from 1280×720 up; `--no-block-compare` gives
such a recording the frames of before. Under a highlight of low contrast, a pointer that lies over the same text
at two places close to each other, or a difference of a few characters, can count as other letters too: one more
image of that text. A clock that changes every second, inside a compared text, gives one frame more when several
digits roll over together. A ring of three lines, two small rings 3 px
apart (at 640×360) and a level meter of 6 bars or more can still count as letters. So can a speaking ring of two
lines in some colours and sizes (lines dimmer than the avatar, an avatar under 6 px in radius at 640×360, a ring
that the edge of its block cuts): it gives one frame and no `Masked:` line, and a screen that comes back with
the ring in its other state is kept again. A picture on one colour (a portrait in front of a plain wall) that
takes the place of a text gets a frame, as an edit would, and so does a box whose outline appears together
with a level meter of 3 to 5 bars or a cross in its corner. The part of a webcam picture that the region of
the timeline leaves out is compared like any masked place when it changes now and then: where it looks like
text (a striped shirt, a poster with letters behind the person) it can get frames, up to the limit of frames
per block.

## Hot regions, settling, revisit and camera

| parameter | value | what it is | on the command line |
|---|---|---|---|
| sampling | 2 per second | 4 helps in a demonstration with fast clicks (costs more JPEG and Python per sample, not more decoding) | `--sample-fps` |
| settling | 1.0 s | time without change before the change becomes a frame | `--settle` |
| maximum wait | 3.0 s | after that, during continuous motion, a "motion" frame comes out | `--max-settle-wait` |
| "motion" frames | 4 → 30 s | initial and maximum interval, doubling with each one | `--motion-interval`, `--motion-max-interval` |
| hot mask | ±30 s window | `off` turns it off, and with it the comparison of masked text and the union; use it when a panel that updates by itself drops out of the comparison | `--hot-mode windowed\|off` |
| turns the mask on | local activity ≥ 50% · total ≥ 85% · recurrence ≥ 8/min | what counts as "changes by itself"; in the recurrence, always-active cells (webcam) and thin outlines (the ring around whoever is speaking) do not count | — |
| keeps it on | 30% · 60% · 4/min | hysteresis, reset at each layout change | — |
| masked text | on; 8 frames in a row per block, then one every 4 → 300 s | a block that the recurrence masks and in which nothing changes in 30% or more of the sample pairs (a webcam and a video do; so does a selection that changes every 1.5 s or faster; a webcam of the timeline is taken out first): a selection gives nothing, an edit gives a frame. The interval doubles with each frame, and the count starts over when the block has shown nothing new for 30 s (a text that still waits for its frame is new) | `--no-block-compare` turns it off, and the union with it |
| second reading and merge (`union`) | on, while the masked text is compared and the hot mask is on | adds the frames that only the engine without the comparison of masked text keeps (item 10 above). Turn it off when they bring nothing in a recording, or to see the first run by itself | `--no-union` |
| stopwatch ("ticker") | turns on with ≥ 30% of the pairs, stays on with 15% | cursor-sized new content, different from 2 samples before (clock, stopwatch, spinner) | — |
| ticker in a masked text | left out, with 1 cell around it (`block_tick_margin`) | a clock in the text, a pointer that trembles next to it: the rest of the block is still compared, while nothing large keeps changing elsewhere (Known limits) | — |
| layout change | change ≥ 50% followed, within 2 s (4 pairs), by a pair with < 20% | cuts the mask window | — |
| flicker during the wait | up to 2% of the pending change | does not restart the settling | — |
| camera | every ≥ 30 s, if it changed ≥ 10% | the "heartbeat" | — |
| revisit | 16 frames / 600 s, with ≥ 25% of the frame outside the mask | `--no-revisit` turns it off, also for the frames that the union adds: each has its own image | `--no-revisit` |
| cursor | 0.045 of the height | size of the cursor box | `--cursor-size` |

## Output images

| parameter | value | what it is | on the command line |
|---|---|---|---|
| longer side | 1568 px (up to 2000) | 1568 is what the model reads without downscaling | `--max-edge` |
| JPEG quality | 3 (2 to 5; lower = better) | ~160 KB per frame at 1568×882; above 480 KB, the image is rewritten | `--jpeg-q` |

**Tokens.** An image costs ⌈w/28⌉ × ⌈h/28⌉ tokens: 1,792 at 1568×882 and 2,072 at 1568×1018. A batch of
20 images adds up to ≈ 36k tokens; the contact sheet, ≈ 1.5k; the text, one token every ~3.5 characters.

## Batches

| parameter | value | what it is | on the command line |
|---|---|---|---|
| frames per batch | up to 20 (preferred cut from 12 on) | analyst reliability: in windows of 50 it skipped 17 to 38 frames | `--batch-frames` |
| speech per batch | 8,000 distinct characters | a single frame above that becomes an `over_budget` batch; so can the last batch (tail, below) | `--batch-text` |
| batch duration | 900 s (15 min) | — | `--batch-span` |
| soft cuts | on | `--no-soft-cuts` always cuts at the limit | `--no-soft-cuts` |

- **Where to cut.** Between the 12th frame and the limit, the point with the most points wins: scene
  change (+3), no cue crossing the cut (+2), silence of ±1 s (+1), previous frame lasting 30 s or more
  (+1). Tie: the latest cut.
- **Tail.** A last batch with fewer than 8 frames merges into the previous one if the total stays at 25 or
  fewer; otherwise the two are split down the middle. This rule counts frames only, so the batch it leaves
  at the end can pass the speech limit: it holds at most the speech of the two batches it came from, up to
  twice the limit (16,000 characters with the default; more only when a single frame is above the limit on
  its own). Nothing is cut: the batch is marked `over_budget` and the video gets the warning
  `batches: Bxxx has N characters of speech (limit 8000)`. The duration can pass its limit the same way (up
  to 30 min); it has no flag and no warning.
- **`batch_images`.** A revisit counts toward the cap of 20 frames, but is not an image to open when the
  original is in the same batch. That is why the Workflow checks `frames_seen` against `batch_images`, not
  against the number of frames.
- **Labels** of `batch_NNN.md` are in English, whatever the language of the subtitles; the suffix of a
  revisit's image line is ` (revisit of Fxxxx)`. The reports come out in the request's `language`. Full format
  in [`contracts.md`](contracts.md), section 4.

## Density warnings and the suggested region

The warnings come out in English, in `videos[].warnings` of the `prepare.py` JSON (the ones that the
earlier, Portuguese version of the skill stored in the cache stay in Portuguese until the frames or
subtitles they come from are redone):

- **Density**, in a video or segment of 60 s or more, above 12 frames/min or 30 in any one minute:
  `high density: 14.2 frames/min in the video (limit 12); suggested region to ignore: 0.80,0.75,0.20,0.25
  (explains 45% of the frames)`, or, without a region,
  `…; no recurring region to ignore (if there are redundant frames: sensitivity low)`.
- **Region suggestion:** `prepare.py` groups the change boxes of the kept frames that take up at most 25%
  of the frame. If a group explains at least 30% of the frames and at least 10 frames, it suggests
  ignoring the union of those boxes plus one cell, with 2 decimal places. It is the typical case of a
  webcam or clock that the automatic mask did not catch.
- **Camera**, a segment of 10 s or more:
  `camera-like segment at …: everything moves; extraction drops to ~2 frames/min (heartbeat)`.
- **Large mask**, from 35% to 50% of the frame for 60 s or more: `hot mask covered N% of the frame at …;
  if a panel of the screen dropped out of the comparison, use --hot-mode off`.
- **Cost**, more than 600 frames: `N frames: high image cost (~Nk tokens for images alone)`.
- **Subtitles**, with the prefix `subtitles:`: cues that cover less than 50% of the video, cues after the
  end (`you may need --vtt-offset` when one starts 1 s or more after it; `--vtt-offset SEC` is on the
  command line), invalid times, empty subtitles.
- **End of the video**: `the video track ends at …, N s before the end that the file announces (…); the
  last frame covers the rest`. A video cut short fails instead: `the video stops at … of …: … (a
  truncated, incomplete or damaged file)`.
- **Recording in progress**, a file without a duration in its header that grew while the frames were
  extracted: `the file grew while it was being read (…): only the first … were analysed; run again when
  the recording is finished`.

## What each change redoes

| change | redoes | reuses |
|---|---|---|
| new objective, `max_batches`, `parallel`, efforts, `language`, `roles` | only the agents | the whole cache |
| `range` | the batches of the segment | frames and subtitles of the whole video |
| `speakers`, edited subtitles | subtitles and batches | frames |
| another `num_speakers`, on a video the skill transcribed | the speakers (on a CPU, about the length of the video), the `.vtt`, subtitles and batches | the speech and the times of its words, frames |
| `whisper_model`, `audio_language`, on a video the skill transcribed (the one not given, and the `num_speakers`, stay as the `.vtt` was made: no new question about the speakers) | the transcription, the `.vtt`, subtitles and batches | frames |
| the `.vtt` the skill generated, edited by the person | subtitles and batches; the skill never replaces it again (a call with `num_speakers`, `whisper_model` or `audio_language` keeps it and warns) | frames, the transcription |
| a version of the skill that writes its `.vtt` another way (the `render` of its `NOTE`), on a video the skill transcribed | the `.vtt`, written again from the transcription in the cache (about a second), subtitles and batches | the transcription, frames |
| `sensitivity`, `ignore_region`, `ignore_timeline`, a webcam timeline with spans (made, or turned `off`) | frames and batches | subtitles |
| a webcam timeline without spans (no webcam) | nothing | the whole cache |
| video moved, renamed or edited | everything (another cache key); the transcription too, if its `.vtt` stayed behind | — |

## Diagnostics (manual use, by a person)

- `scripts/explain.py --frames-json <frames.json> --frame F0042` builds a "why this frame was kept"
  panel; with `--top-ignored 12`, the largest changes treated as cursor or same (false-negative
  candidates). The `frames.json` is in `cache/<slug>-<fp8>/frames-<h8>/`. With the union it replays the two runs
  and their merge: a frame with `"origin": "plain"` is explained by the plain run, which kept it, every other item
  by the first run, and the `union:` lines say what the merge did there and with which frame the item was compared
  when that is not the one before it on the list.
- `scripts/calibrate.py <video> [--start --end] --grid "k=v1,v2;k2=…"` sweeps parameters without decoding
  again and compares counts; it is used to recalibrate the defaults. A line with the union at work ends with
  what it added (`union +N img +M rev`: with their image, and as a revisit); with `union` true and nothing to
  merge, it says why the union is not at work.
- `scripts/prepare.py --gc 30` deletes from the cache the videos unused for more than 30 days and shows
  the space freed.
