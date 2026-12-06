# VTT snippets for the parser tests

Every `.vtt` in this folder is synthetic and committed. The sentences, the speaker names and the cue ids were invented for the tests: none of them comes from a recording.

**Real subtitles never go into this folder.** It is committed, so a `git add` would publish them. Excerpts of your own subtitles go to `tests/local/`, which git ignores: with `--run-real`, the tests parse every `.vtt` there and check the result against the cues contract (see [Tests](../../../docs/development.md#tests)). `tests/test_data_files.py` fails when this folder holds a `.vtt` that `manifest.json` does not list, or one with another size.

Each snippet reproduces one structure of real subtitle files: what WhisperX, Teams and other tools write, and the defects their files have. The snippets are byte-exact: `.gitattributes` turns off line-ending conversion for `*.vtt`, so the line endings (LF, CRLF or bare CR), the BOM and the cp1252 bytes are the same in every checkout. `manifest.json` holds the same list in machine-readable form, with byte sizes, timing-line counts, newline and BOM status.

Cue numbers are 1-based and count the timing lines of the snippet.

| Snippet | Timing lines | What it covers |
|---|---|---|
| `whisperx_two_speakers.vtt` | 12 | WhisperX `SPEAKER_01:` / `SPEAKER_00:` prefixes, with `SPEAKER_01` speaking first; a sentence split across the two speakers ("Aí depois eu" / "marca um xis…", cues 8 and 9); LF. In Portuguese on purpose: the parser detects the language from the text, and `cp1252_accented.vtt` is its accented copy |
| `whisperx_speaker_long_cue.vtt` | 10 | one `SPEAKER_?:` cue (cue 4) among 3 numbered speakers; cue 7 lasts 24.82 s and has 365 chars without punctuation (long-cue split at word boundaries); times in odd milliseconds |
| `teams_voices_ids.vtt` | 14 | Teams: CRLF; `uuid/N-k` cue ids (utterance parts `/6-0` and `/6-1`, then `/11-0`); `<v Name>` spanning 2 lines (cue 4); speaker names of 2 and 3 words; 5 overlaps between different speakers (cues 1/2, 6/7, 8/9, 10/11, 12/13) |
| `teams_like_entities.vtt` | 8 | Teams-like: CRLF; `<v Name>` without cue ids; a pure ASCII file, with every accent as a decimal character reference (`&#233;`, `&#231;`, `&#201;`) and `&#39;` for the apostrophe; 2 overlaps between the speakers (cues 1/2, 5/6) |
| `plain_no_speakers.vtt` | 10 | plain: no speakers, back-to-back cues from `00:00:00.000`; LF |
| `nohours_plain.vtt` | 8 | `MM:SS.mmm` timings (no hours), across the first minute (`00:58.400 --> 01:01.250`) |
| `hourswitch.vtt` | 8 | `MM:SS.mmm` until `59:59.300`, then `HH:MM:SS.mmm`: cue 5 is `59:59.300 --> 01:00:00.350` and cue 6 starts at `01:00:00.350` |
| `stutter_dupes.vtt` | 16 | cues 3–14: 12 consecutive cues of 20–100 ms with the same sentence (12:40.100–12:41.000), which should merge into one; cue 16: an 18 s, 413-char cue that repeats one sentence 18 times (long-cue split) |
| `long_single_cue.vtt` | 3 | cue 2: one 88.32 s, 1,057-char cue in a single line, with sentences from 32 to 254 chars that end in `.`, `!`, `?` and `…` |
| `long_nonmonotonic.vtt` | 8 | cue 1: 42.6 s, 520 chars; cue 6: end < start (`01:10.300 --> 01:08.900`); cue 7 starts before cue 6 (non-monotonic) |
| `rolling_fast.vtt` | 11 | rolling caption: cue 1 "The agenda" grows into cue 2 "The agenda for the class" and cue 3 "The agenda for the class is on this tab"; cue 7: 114 chars in 0.65 s (too fast); cue 8: 0.02 s; cue 9: 57 chars in 0.7 s |
| `edge_cases.vtt` | 21 | see the next section |
| `cp1252_accented.vtt` | 6 | the header and cues 1–6 of `whisperx_two_speakers.vtt` re-encoded as cp1252: not valid UTF-8, so the reader must fall back to cp1252 with a warning; the decoded text equals the UTF-8 snippet. The ellipsis is byte `0x85`, a control character in latin-1 |

## `edge_cases.vtt`: what a spec-conforming parser should produce

The file starts with a UTF-8 BOM and uses LF line endings. The last three cues switch line endings: the first has CRLF, the other two have bare CR. The header line is `WEBVTT - edge cases (synthetic)`, followed by `Language: en-US` and `Kind: captions`.

NOTE, STYLE and REGION blocks are skipped. One NOTE block sits between cues.

The table applies the rules of `docs/design-deterministic.md` section 4 in order: read, blocks, payload, times, order, merges, repairs. It is guidance for the parser tests; the parser package owns the final semantics.

| # | Timing line in the file | Expected cue | Rule exercised |
|---|---|---|---|
| 1 | `00:00:01.000 --> 00:00:03.000 align:start …` (id `1`) | 1.000–3.000 "Colored with italic and bold" | cue settings ignored; `<c.yellow>`, `<i>`, `<b>` stripped |
| 2 | `00:00:03.000 --> 00:00:05.000` (id `2`) | 3.000–5.000 "Karaoke word by word" | karaoke timestamp tags stripped |
| 3 | `00:00:05.000 --> 00:00:07.000` (id `voice-with-class`) | 5.000–7.000 speaker "Maria Silva": "Voice with class & entity <tag>" | `<v.loud Name>`; entities decoded after tag stripping |
| 4 | `00:00:07.000 --> 00:00:09.000` | 7.000–9.000 "Hard space and invisible markzero" | `&nbsp;` becomes a space; `&lrm;` and `&#8203;` are removed |
| 5 | `00:00:10.000 --> 00:00:10.000` | 10.000–10.800 "Zero length.", approx | zero length becomes 0.1 s; then too fast (12 chars in 0.1 s), so end = min(next start, start + 12/15) |
| 6 | `00:00:13.000 --> 00:00:12.000` | 13.000–13.500 "End before" | end < start gives end = start + 0.5 s, with a warning |
| 7–8 | `00:00:14.000 --> 00:00:16.000` + `00:00:16.000 --> 00:00:18.000` in one block | 14.000–16.000 "First without a blank line"; 16.000–18.000 "Second glued to the previous" | missing blank line: split at the second timing line |
| 9 | `00:00:18,500 --> 00:00:20,5` | 18.500–20.500 "Comma and short fraction" | `,` separator; fraction padded to the right |
| 10 | `00:21.000 --> 00:23.000` | 21.000–23.000 "No hours" | hours optional, per cue |
| 11 | `00:00:23.000-->00:00:25.000` | 23.000–25.000 speaker `SPEAKER_02`: "WhisperX speaker" | no spaces around `-->`; WhisperX prefix |
| 12 | `00:00:25.000 --> 00:00:27.000` | 25.000–27.000 speaker `SPEAKER_?` (tag `S?`): "Unknown speaker" | `SPEAKER_?`: speaker not found |
| 13 | `00:00:27.000 --> 00:00:29.000` (id `0a1b2c3d-…/18-1`) | 27.000–29.000 no speaker: "The question is: this is not a speaker"; utt = 18 | no generic `Name:` rule; Teams-style id |
| 14 | `00:00:29.000 --> 00:00:31.000` | two cues, both 29.000–31.000: "Ana": "First voice" and "Bruno": "Second voice" | several voices in one cue split into sub-cues |
| 15 | `00:00:31.000 --> 00:00:33.000` | 31.000–33.000 "漢kan ruby" | ruby tags stripped |
| 16 | `00:00:33.000 --> 00:00:35.000` | dropped (counted as empty) | payload `<i></i>` is empty after stripping |
| 17 | `00:00:35.000 --> 00:00:36.000` | dropped (counted as empty) | a whitespace-only payload line adds no text: the cue is empty |
| 18 | `00:01:61.000 --> 00:01:62.000` | skipped, with a warning | seconds ≥ 60 |
| 19 | `00:00:37.000 --> 00:00:39.000` (CRLF) | 37.000–39.000 "CRLF line" | CRLF normalized |
| 20–21 | `00:00:39.000 --> 00:00:41.000`, `00:00:41.000 --> 00:00:43.000` (CR only) | 39.000–41.000 "CR-only line one"; 41.000–43.000 "CR-only line two" | bare CR normalized |

The expected result is 19 cues. Speaker tags follow first appearance: S1 is Maria Silva, S2 is SPEAKER_02, S? is SPEAKER_?, S3 is Ana and S4 is Bruno. The style is `mixed`. No merge applies: the cues next to each other differ in speaker or text.
