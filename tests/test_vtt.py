"""va.vtt: the cues stage (spec section 4) on the synthetic snippets of tests/data/vtt, inline
payloads and, with --run-real, the full VTTs of tests/fixtures.local.json and the excerpts of
real subtitles in tests/local."""
import codecs
import json

import pytest

from conftest import DATA_DIR, LOCAL_DIR, REAL_FIXTURE_IDS
from va import CUES_DEFAULTS
from va.common import s_to_ms
from va.contracts import check_cues
from va.vtt import detect_language, effective_cue_params, parse_speaker_names, parse_vtt_bytes, run_cues_stage

VTT_DIR = DATA_DIR / "vtt"


def parse(name, params=None, duration_s=None):
    path = VTT_DIR / name
    return parse_vtt_bytes(path.read_bytes(), params, duration_s=duration_s, path=path)


def parse_text(text, params=None, duration_s=None, header=True):
    body = ("WEBVTT\n\n" if header else "") + text
    return parse_vtt_bytes(body.encode("utf-8"), params, duration_s=duration_s, path="C:/x/test.vtt")


def rows(doc):
    return [(c["start"], c["end"], c["spk"], c["text"]) for c in doc["cues"]]


def by_tag(doc):
    return {s["tag"]: s for s in doc["speakers"]}


# --- edge_cases.vtt: the README table, row by row --------------------------------------------------

EDGE_EXPECTED = [
    (1.0, 3.0, None, "Colored with italic and bold", False),
    (3.0, 5.0, None, "Karaoke word by word", False),
    (5.0, 7.0, "S1", "Voice with class & entity <tag>", False),
    (7.0, 9.0, None, "Hard space and invisible markzero", False),
    (10.0, 10.8, None, "Zero length.", True),
    (13.0, 13.5, None, "End before", False),
    (14.0, 16.0, None, "First without a blank line", False),
    (16.0, 18.0, None, "Second glued to the previous", False),
    (18.5, 20.5, None, "Comma and short fraction", False),
    (21.0, 23.0, None, "No hours", False),
    (23.0, 25.0, "S2", "WhisperX speaker", False),
    (25.0, 27.0, "S?", "Unknown speaker", False),
    (27.0, 29.0, None, "The question is: this is not a speaker", False),
    (29.0, 31.0, "S3", "First voice", False),
    (29.0, 31.0, "S4", "Second voice", False),
    (31.0, 33.0, None, "漢kan ruby", False),
    (37.0, 39.0, None, "CRLF line", False),
    (39.0, 41.0, None, "CR-only line one", False),
    (41.0, 43.0, None, "CR-only line two", False),
]


def test_edge_cases_match_the_readme_table():
    doc = parse("edge_cases.vtt")
    assert check_cues(doc) == []
    got = [(c["start"], c["end"], c["spk"], c["text"], c["approx"]) for c in doc["cues"]]
    assert got == EDGE_EXPECTED
    assert [c["id"] for c in doc["cues"]] == [f"C{n:04d}" for n in range(1, 20)]
    assert [(s["tag"], s["name"]) for s in doc["speakers"]] == [
        ("S1", "Maria Silva"), ("S2", "SPEAKER_02"), ("S?", "SPEAKER_?"), ("S3", "Ana"), ("S4", "Bruno")]
    assert doc["vtt"]["style"] == "mixed" and doc["vtt"]["language"] == "en"   # "Language: en-US"
    st = doc["stats"]
    assert st["raw"] == 21 and st["kept"] == 19 and st["dropped_empty"] == 2
    assert st["merged_dupes"] == st["merged_rolling"] == st["split_long"] == 0
    assert st["extended_fast"] == 1 and st["overlaps"] == 1  # the two voices share 29-31 s
    utt = {c["text"]: c["utt"] for c in doc["cues"]}
    assert utt["The question is: this is not a speaker"] == 18 and utt["No hours"] is None
    assert doc["cues"][13]["src"] == doc["cues"][14]["src"] == [14]
    warnings = " | ".join(doc["warnings"])
    assert "invalid time" in warnings and "#18 00:01:61.000" in warnings
    assert "end before start" in warnings and "#6" in warnings


def test_cp1252_fallback_equals_utf8_text():
    # Portuguese on purpose: cp1252 matters for accented text, and this snippet is the cp1252 copy of the first
    # cues of whisperx_two_speakers.vtt
    cp = parse("cp1252_accented.vtt")
    utf8 = parse("whisperx_two_speakers.vtt")
    assert [c["text"] for c in cp["cues"]] == [c["text"] for c in utf8["cues"][:6]]
    assert any("cp1252" in w for w in cp["warnings"])
    assert not any("cp1252" in w for w in utf8["warnings"])
    assert "botão" in cp["cues"][2]["text"]
    assert "menu… deixa" in cp["cues"][4]["text"]  # byte 0x85: an ellipsis in cp1252, a control character in latin-1
    assert cp["warnings"] == ["subtitles: 6 line(s) not valid UTF-8; read as cp1252 (e.g. line 4, 7, 10)"]


def test_one_cp1252_line_does_not_spoil_the_others():
    """A UTF-8 file with a line pasted in cp1252: only that line is read as cp1252, and the warning
    says how many lines and where. Every cue has an accented word: the lines that stay UTF-8 keep theirs."""
    lines = ["WEBVTT", "", "00:00:01.000 --> 00:00:03.000", "The café opens at nine.", "",
             "00:00:04.000 --> 00:00:06.000", "Bring your résumé, please.", "",
             "00:00:07.000 --> 00:00:09.000", "See you at the soirée, then.", ""]
    raw = [line.encode("cp1252" if n == 7 else "utf-8") for n, line in enumerate(lines, 1)]
    expected = [lines[3], lines[6], lines[9]]
    for newline in (b"\n", b"\r\n", b"\r"):
        doc = parse_vtt_bytes(newline.join(raw))
        assert [c["text"] for c in doc["cues"]] == expected
        assert doc["warnings"] == ["subtitles: 1 line(s) not valid UTF-8; read as cp1252 (e.g. line 7)"]
    raw[9] = lines[9].encode("cp1252")
    doc = parse_vtt_bytes(codecs.BOM_UTF8 + b"\n".join(raw))  # the BOM is not text: the header is still there
    assert [c["text"] for c in doc["cues"]] == expected
    assert doc["warnings"] == ["subtitles: 2 line(s) not valid UTF-8; read as cp1252 (e.g. line 7, 10)"]


# not ASCII on purpose: the accent and the typographic apostrophe show the UTF-16 decoding
UTF16_TEXT = ("WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nSPEAKER_00: Is the recording on, Zoë?\n\n"
              "00:00:03.500 --> 00:00:05.000\nSPEAKER_01: Yes, it’s on.\n")


@pytest.mark.parametrize("data", [
    codecs.BOM_UTF16_LE + UTF16_TEXT.replace("\n", "\r\n").encode("utf-16-le"),  # Windows PowerShell's ">", Notepad
    codecs.BOM_UTF16_BE + UTF16_TEXT.encode("utf-16-be"),
    UTF16_TEXT.encode("utf-16-le"),
    UTF16_TEXT.encode("utf-16-be"),
], ids=["le-bom-crlf", "be-bom", "le-no-bom", "be-no-bom"])
def test_utf16_subtitles_are_read(data):
    doc = parse_vtt_bytes(data)
    assert rows(doc) == [(1.0, 3.0, "S1", "Is the recording on, Zoë?"), (3.5, 5.0, "S2", "Yes, it’s on.")]
    assert doc["warnings"] == [] and doc["vtt"]["style"] == "whisperx"


def test_whitespace_only_line_inside_a_cue_does_not_end_it():
    """WebVTT ends a cue at an empty line; a line with only spaces or tabs is part of the cue."""
    doc = parse_text("00:00:01.000 --> 00:00:04.000\nfirst part of the sentence\n \t \nsecond part of the sentence\n\n"
                     "00:00:05.000 --> 00:00:08.000\n<v Ana>start of the speech\n  \nend of the speech</v>\n\n"
                     "00:00:09.000 --> 00:00:10.000\nanother cue\n")
    assert rows(doc) == [(1.0, 4.0, None, "first part of the sentence second part of the sentence"),
                         (5.0, 8.0, "S1", "start of the speech end of the speech"), (9.0, 10.0, None, "another cue")]
    assert doc["stats"]["raw"] == doc["stats"]["kept"] == 3 and doc["stats"]["dropped_empty"] == 0
    assert doc["warnings"] == []


def test_whitespace_only_line_ends_a_cue_before_a_new_block():
    """Files that separate their cues with such lines still parse: the line ends the cue before a
    timing line, a cue id with its timing line, NOTE, STYLE or REGION, and at the end of the file."""
    doc = parse_text("00:00:01.000 --> 00:00:02.000\none\n  \n"
                     "00:00:03.000 --> 00:00:04.000\ntwo\n\t\n"
                     "lesson/7-0\n00:00:05.000 --> 00:00:06.000\nthree\n \n"
                     "NOTE a comment\nthat is not speech\n \n"
                     "STYLE\n::cue { color: white }\n \n"
                     "REGION\nid:speech\n \n"
                     "00:00:07.000 --> 00:00:08.000\nfour\n   ")
    assert rows(doc) == [(1.0, 2.0, None, "one"), (3.0, 4.0, None, "two"), (5.0, 6.0, None, "three"),
                         (7.0, 8.0, None, "four")]
    assert [c["utt"] for c in doc["cues"]] == [None, None, 7, None]
    assert doc["stats"]["raw"] == 4 and doc["warnings"] == []


# --- the four styles -----------------------------------------------------------------------------

def test_whisperx_prefixes_and_speakers_by_first_appearance():
    # Portuguese on purpose: the language is detected from the text (no Language header), and the snippet's
    # first cues are the UTF-8 original of cp1252_accented.vtt
    doc = parse("whisperx_two_speakers.vtt")
    assert check_cues(doc) == []
    assert doc["vtt"]["style"] == "whisperx" and doc["vtt"]["language"] == "pt"
    assert [(s["tag"], s["name"]) for s in doc["speakers"]] == [("S1", "SPEAKER_01"), ("S2", "SPEAKER_00")]
    assert doc["stats"]["raw"] == doc["stats"]["kept"] == 12
    assert doc["cues"][0]["text"] == "Oi, turma, hoje a gente vai montar a planilha de presença da oficina."
    assert not any(c["text"].startswith("SPEAKER") for c in doc["cues"])
    texts = [c["text"] for c in doc["cues"]]
    i = texts.index("Aí depois eu")  # a sentence split across speakers is never merged
    assert doc["cues"][i]["spk"] == "S2" and doc["cues"][i + 1]["spk"] == "S1"
    assert doc["cues"][i + 1]["text"].startswith("marca um xis")


def test_whisperx_unknown_speaker_and_long_cue_split():
    doc = parse("whisperx_speaker_long_cue.vtt")
    assert check_cues(doc) == []
    tags = by_tag(doc)
    assert tags["S?"]["name"] == "SPEAKER_?" and tags["S?"]["cues"] == 1
    assert [s["tag"] for s in doc["speakers"]] == ["S1", "S2", "S?", "S3"]  # S? takes no number
    assert doc["stats"]["split_long"] == 1
    chunks = [c for c in doc["cues"] if c["src"] == [7]]  # the 24.8 s unpunctuated cue
    assert len(chunks) >= 3 and all(c["approx"] and c["spk"] == "S1" for c in chunks)
    assert chunks[0]["start"] == 206.455 and chunks[-1]["end"] == 231.275
    for a, b in zip(chunks, chunks[1:]):
        assert a["end"] == b["start"]
    assert all(4.0 <= c["end"] - c["start"] <= 12.0 for c in chunks)
    joined = " ".join(c["text"] for c in chunks)
    assert joined.startswith("and then what I did was") and joined.endswith("every other week")


def test_whisperx_command_line_prefix_in_brackets():
    """The WhisperX command line writes ``[SPEAKER_00]: text`` (and times without hours)."""
    text = ("00:01.020 --> 00:04.310\n[SPEAKER_00]: Good morning, class.\n\n"
            "00:04.800 --> 00:06.100\n[SPEAKER_01]: Good morning, teacher.\n\n"
            "00:06.500 --> 00:09.000\n[SPEAKER_?]: Did someone turn on the projector?\n\n"
            "00:09.500 --> 00:12.000\n[SPEAKER_00] : Today the class is about maps.\n[SPEAKER_01]:You can start.\n\n"
            "00:12.500 --> 00:14.000\n[SPEAKER_00] without the colon\n\n"
            "00:14.500 --> 00:16.000\n[SPEAKER_01: a bracket that does not close\n\n"
            "00:16.500 --> 00:18.000\n[Music]: this is not a speaker\n\n")
    doc = parse_text(text)
    assert check_cues(doc) == []
    assert rows(doc) == [
        (1.02, 4.31, "S1", "Good morning, class."),
        (4.8, 6.1, "S2", "Good morning, teacher."),
        (6.5, 9.0, "S?", "Did someone turn on the projector?"),
        (9.5, 12.0, "S1", "Today the class is about maps."),
        (9.5, 12.0, "S2", "You can start."),
        (12.5, 14.0, None, "[SPEAKER_00] without the colon"),
        (14.5, 16.0, None, "[SPEAKER_01: a bracket that does not close"),
        (16.5, 18.0, None, "[Music]: this is not a speaker"),
    ]
    assert [(s["tag"], s["name"]) for s in doc["speakers"]] == [
        ("S1", "SPEAKER_00"), ("S2", "SPEAKER_01"), ("S?", "SPEAKER_?")]
    assert doc["vtt"]["style"] == "whisperx"
    # --speakers names them by the label, without the brackets
    named = parse_text(text, {"speakers": "SPEAKER_00=Ana; s2=Bruno"})
    assert [(s["tag"], s["name"]) for s in named["speakers"]] == [("S1", "Ana"), ("S2", "Bruno"), ("S?", "SPEAKER_?")]
    assert rows(named) == rows(doc)


def test_speaker_labels_of_portuguese_whisperx_notebooks():
    """Subtitles made by a Portuguese WhisperX notebook label the speakers FALANTE_xx, and the one not found
    FALANTE_?: non-English input that the parser reads like SPEAKER_xx and SPEAKER_?."""
    doc = parse_text("00:00:01.000 --> 00:00:02.000\nFALANTE_01: Shall we start?\n\n"
                     "00:00:02.500 --> 00:00:04.000\n[FALANTE_?]: Yes, go ahead.\n\n")
    assert rows(doc) == [(1.0, 2.0, "S1", "Shall we start?"), (2.5, 4.0, "S?", "Yes, go ahead.")]
    assert [(s["tag"], s["name"]) for s in doc["speakers"]] == [("S1", "FALANTE_01"), ("S?", "FALANTE_?")]


def test_teams_voices_ids_and_overlaps():
    doc = parse("teams_voices_ids.vtt")
    assert check_cues(doc) == []
    assert doc["vtt"]["style"] == "teams"
    names = [s["name"] for s in doc["speakers"]]
    assert names[:2] == ["Ana Paula Souza", "Bruno Costa Lima"]
    c0 = doc["cues"][0]
    assert (c0["start"], c0["end"], c0["spk"], c0["text"], c0["utt"]) == (2.15, 3.41, "S1", "Let's check the agenda.", 3)
    multi = next(c for c in doc["cues"] if c["text"].startswith("it moved to ten and"))
    assert multi["text"] == "it moved to ten and Wednesday's I still need to confirm with the people in the other room"
    assert multi["utt"] == 6 and multi["spk"] == "S2"
    assert [c["utt"] for c in doc["cues"]][:6] == [3, 4, 5, 6, 6, 11]
    # overlaps between different speakers are kept (cues 1/2 of the snippet)
    a, b = doc["cues"][0], doc["cues"][1]
    assert b["start"] < a["end"] and a["spk"] != b["spk"]
    assert doc["stats"]["overlaps"] >= 5
    assert all("<v" not in c["text"] and "</v>" not in c["text"] for c in doc["cues"])


def test_teams_like_without_ids_decodes_entities():
    doc = parse("teams_like_entities.vtt")
    assert check_cues(doc) == []
    text = " ".join(c["text"] for c in doc["cues"])
    # accented words on purpose: the file writes every accent and apostrophe as a decimal character reference
    assert "Have you opened the café schedule yet?" in text
    assert "Then look at Tuesday. Élodie made the changes there, after the façade work." in text
    assert "I'll get a glass of water" in text
    assert "&#" not in text and doc["vtt"]["style"] == "teams"
    assert all(c["utt"] is None for c in doc["cues"])


def test_plain_without_speakers():
    doc = parse("plain_no_speakers.vtt")
    assert check_cues(doc) == []
    assert doc["vtt"]["style"] == "plain" and doc["speakers"] == []
    assert all(c["spk"] is None for c in doc["cues"])
    assert rows(doc)[:2] == [(0.0, 2.84, None, "so we start with the list"),
                             (2.84, 4.62, None, "you open the class sheet")]


def test_no_hours_and_hour_switch():
    doc = parse("nohours_plain.vtt")
    assert check_cues(doc) == []
    assert rows(doc)[0] == (1.25, 3.6, None, "What time does tomorrow's class start?")
    assert rows(doc)[-1] == (61.6, 63.05, None, "Deal, see you tomorrow.")  # "01:01.600 --> 01:03.050"
    doc = parse("hourswitch.vtt")
    assert check_cues(doc) == []
    starts = [c["start"] for c in doc["cues"]]
    assert 3598.55 in starts and 3600.35 in starts and starts == sorted(starts)
    i = starts.index(3598.55)
    assert doc["cues"][i]["text"] == "All set?" and doc["cues"][i + 2]["text"] == "Okay?"
    # the cue in between has no hours in its start and hours in its end: "59:59.300 --> 01:00:00.350"
    assert rows(doc)[i + 1] == (3599.3, 3600.35, None, "Let's take the break.")


# --- merges and repairs -------------------------------------------------------------------------------

def test_stutter_identical_cues_merge_and_long_cue_splits():
    doc = parse("stutter_dupes.vtt")
    assert check_cues(doc) == []
    assert doc["stats"]["merged_dupes"] == 11
    merged = [c for c in doc["cues"] if c["text"] == "I'll open the agenda."]
    assert len(merged) == 1
    assert (merged[0]["start"], merged[0]["end"]) == (760.1, 761.0) and len(merged[0]["src"]) == 12
    assert not merged[0]["approx"]  # the run keeps its real end: 21 chars in 0.9 s is not too fast
    assert doc["stats"]["split_long"] == 1
    long_parts = [c for c in doc["cues"] if c["src"] == [16]]
    assert len(long_parts) >= 2 and all(c["approx"] for c in long_parts)


def test_longest_whisper_merge_is_split_into_short_chunks():
    raw = (VTT_DIR / "long_single_cue.vtt").read_text(encoding="utf-8")
    original = raw.split("00:06:15.300 --> 00:07:43.620\n", 1)[1].split("\n\n", 1)[0]
    doc = parse("long_single_cue.vtt")
    chunks = [c for c in doc["cues"] if c["src"] == [2]]
    assert len(chunks) >= 10
    assert " ".join(c["text"] for c in chunks) == " ".join(original.split())
    durations = [c["end"] - c["start"] for c in chunks]
    assert max(durations) <= 16.0 and min(durations) >= 3.0
    assert chunks[0]["start"] == 375.3 and chunks[-1]["end"] == 463.62


def test_nonmonotonic_and_end_before_start():
    doc = parse("long_nonmonotonic.vtt")
    assert check_cues(doc) == []
    assert doc["stats"]["nonmonotonic"] == 1 and doc["stats"]["split_long"] == 1
    fixed = next(c for c in doc["cues"] if c["text"].startswith("See you next class, everyone"))
    # end < start -> start + 0.5 s; then 65 chars in 0.5 s is too fast -> extended to the next start
    assert (fixed["start"], fixed["end"], fixed["approx"]) == (70.3, 72.8, True)
    assert any("end before start" in w and "#6" in w for w in doc["warnings"])
    starts = [(c["start"], c["end"]) for c in doc["cues"]]
    assert starts == sorted(starts)
    i = doc["cues"].index(fixed)  # cue 7 of the file starts earlier, so it comes first
    assert doc["cues"][i - 1]["src"] == [7] and fixed["src"] == [6]


def test_rolling_caption_and_fast_cues():
    doc = parse("rolling_fast.vtt")
    assert check_cues(doc) == []
    first = doc["cues"][0]
    assert (first["start"], first["end"], first["text"], first["src"]) == (
        0.0, 4.9, "The agenda for the class is on this tab", [1, 2, 3])
    assert doc["stats"]["merged_rolling"] == 2
    fast = next(c for c in doc["cues"] if c["src"] == [7])  # 114 chars in 0.65 s
    assert fast["approx"] and fast["start"] == 20.4 and fast["end"] == 21.7  # extended to the next start
    tiny = next(c for c in doc["cues"] if c["src"] == [8])  # "Right." lasting 0.02 s
    assert tiny["approx"] and tiny["end"] == round(21.7 + 6 / 15, 3)
    third = next(c for c in doc["cues"] if c["src"] == [9])  # 57 chars in 0.7 s; the next cue starts at 27.2 s
    assert third["approx"] and third["end"] == round(23.0 + 57 / 15, 3)
    assert doc["stats"]["extended_fast"] >= 3


def test_merges_only_with_the_cue_right_before_of_the_same_speaker():
    doc = parse_text(
        "00:00:01.000 --> 00:00:02.600\nSPEAKER_00: The tab\n\n"
        "00:00:02.100 --> 00:00:03.000\nSPEAKER_01: The surveys tab\n\n"      # other speaker: kept
        "00:00:02.900 --> 00:00:03.500\nSPEAKER_00: The surveys tab\n\n"      # after the interjection: kept, in its place
        "00:00:03.600 --> 00:00:04.000\nSPEAKER_00: the surveys tab!\n\n"     # identical tokens, right after: merged
        "00:00:06.000 --> 00:00:07.000\nSPEAKER_00: The surveys tab shows\n\n")  # gap 2 s: kept
    assert rows(doc) == [
        (1.0, 2.6, "S1", "The tab"),
        (2.1, 3.0, "S2", "The surveys tab"),
        (2.9, 4.0, "S1", "The surveys tab"),
        (6.0, 7.0, "S1", "The surveys tab shows"),
    ]
    assert [c["src"] for c in doc["cues"]] == [[1], [2], [3, 4], [5]]
    assert doc["stats"]["merged_rolling"] == 0 and doc["stats"]["merged_dupes"] == 1


def test_an_answer_repeated_around_another_speaker_is_kept():
    """A transcript with speakers is not a rolling caption. The word said before and after another
    speaker's question is said twice, and the sentence that starts with it is a new sentence: nothing
    moves ahead of the question."""
    doc = parse_text(
        "00:00:10.000 --> 00:00:10.400\nSPEAKER_00: Done.\n\n"
        "00:00:10.300 --> 00:00:10.800\nSPEAKER_01: Did you save it?\n\n"
        "00:00:10.800 --> 00:00:11.200\nSPEAKER_00: Done.\n\n"
        "00:00:11.400 --> 00:00:12.900\nSPEAKER_00: Done, you can open the other tab.\n\n")
    assert rows(doc) == [
        (10.0, 10.4, "S1", "Done."),
        (10.3, 10.8, "S2", "Did you save it?"),
        (10.8, 11.2, "S1", "Done."),
        (11.4, 12.9, "S1", "Done, you can open the other tab."),
    ]
    assert doc["stats"]["merged_dupes"] == doc["stats"]["merged_rolling"] == 0


def test_rolling_merges_only_apply_without_a_speaker():
    grow = ("00:00:01.000 --> 00:00:02.000\n{0}Right\n\n"
            "00:00:02.100 --> 00:00:04.000\n{0}Right, let's go to the next class\n\n")
    assert rows(parse_text(grow.format(""))) == [(1.0, 4.0, None, "Right, let's go to the next class")]
    doc = parse_text(grow.format("SPEAKER_00: "))
    assert rows(doc) == [(1.0, 2.0, "S1", "Right"), (2.1, 4.0, "S1", "Right, let's go to the next class")]
    assert doc["stats"]["merged_rolling"] == 0
    scroll = ("00:00:01.000 --> 00:00:03.000\n<v Ana>first line here\nsecond line here</v>\n\n"
              "00:00:03.000 --> 00:00:05.000\n<v Ana>second line here\nthird new line</v>\n\n")
    doc = parse_text(scroll)
    assert rows(doc) == [(1.0, 3.0, "S1", "first line here second line here"),
                         (3.0, 5.0, "S1", "second line here third new line")]
    assert doc["stats"]["merged_rolling"] == 0
    # a stutter is still one cue, with or without a speaker
    doc = parse_text("00:00:01.000 --> 00:00:01.400\nSPEAKER_00: That's right.\n\n"
                     "00:00:01.500 --> 00:00:01.900\nSPEAKER_00: That's right.\n\n"
                     "00:00:02.000 --> 00:00:02.400\nSPEAKER_00: that's right\n\n")
    assert rows(doc) == [(1.0, 2.4, "S1", "That's right.")] and doc["stats"]["merged_dupes"] == 2


def test_two_line_scroll_merge():
    doc = parse_text("00:00:01.000 --> 00:00:03.000\nfirst line here\nsecond line here\n\n"
                     "00:00:03.000 --> 00:00:05.000\nsecond line here\nthird new line\n\n")
    assert rows(doc) == [(1.0, 5.0, None, "first line here second line here third new line")]
    assert doc["stats"]["merged_rolling"] == 1


def test_multiple_voices_and_whisper_prefix_lines_split_into_sub_cues():
    doc = parse_text("00:00:01.000 --> 00:00:03.000\n<v Ana>hi</v>\n<v.x Bruno>all good?\ngoing on</v>\n\n"
                     "00:00:04.000 --> 00:00:06.000\nSPEAKER_00: first\nSPEAKER_01: second\n\n")
    assert rows(doc) == [(1.0, 3.0, "S1", "hi"), (1.0, 3.0, "S2", "all good? going on"),
                         (4.0, 6.0, "S3", "first"), (4.0, 6.0, "S4", "second")]
    assert doc["vtt"]["style"] == "mixed"


def test_missing_header_offset_clip_and_duration_warnings():
    text = ("00:00:00.500 --> 00:00:02.000\nbefore the start\n\n"
            "00:00:03.000 --> 00:00:05.000\nnormal\n\n"
            "00:00:09.000 --> 00:00:12.000\npast the end\n\n"
            "00:00:12.000 --> 00:00:13.000\nafter the end\n\n")
    doc = parse_text(text, {"offset_s": -1.0}, duration_s=10.0, header=False)
    assert check_cues(doc, 10.0) == []
    assert rows(doc) == [(0.0, 1.0, None, "before the start"), (2.0, 4.0, None, "normal"), (8.0, 10.0, None, "past the end")]
    assert doc["offset_s"] == -1.0
    w = " | ".join(doc["warnings"])
    assert "missing the WEBVTT header" in w and "1 cue(s) start after the end" in w
    doc = parse_text("00:00:01.000 --> 00:00:02.000\nshort\n\n", duration_s=100.0)
    assert any("cover only 1%" in x for x in doc["warnings"])
    doc = parse_text("NOTE comment only\n\n", duration_s=10.0)
    assert doc["cues"] == [] and any("no cues" in x for x in doc["warnings"])


def test_speaker_names_rename_by_name_or_tag():
    doc = parse("whisperx_two_speakers.vtt", {"speaker_names": "SPEAKER_01=Alessandro; s2 = Guilherme"})
    assert [(s["tag"], s["name"]) for s in doc["speakers"]] == [("S1", "Alessandro"), ("S2", "Guilherme")]
    doc2 = parse("whisperx_two_speakers.vtt", {"speakers": {"speaker_01": "Alessandro", "S2": "Guilherme"}})
    assert doc2["speakers"] == doc["speakers"]


# --- params, language, stage ------------------------------------------------------------------------

def test_effective_cue_params():
    p = effective_cue_params()
    assert p == {**CUES_DEFAULTS, "speaker_names": {}}
    assert effective_cue_params(p) == p
    q = effective_cue_params({"vtt_offset": 2, "speakers": "B=b;A=a", "long_min_s": 20, "merge_gap_s": None})
    assert q["offset_s"] == 2.0 and isinstance(q["long_min_s"], float) and q["merge_gap_s"] == 0.5
    assert list(q["speaker_names"]) == ["A", "B"]
    assert json.dumps(q, sort_keys=False) == json.dumps(effective_cue_params(q), sort_keys=False)
    with pytest.raises(ValueError, match="unknown cue parameter"):
        effective_cue_params({"offset_ms": 1})
    with pytest.raises(ValueError):
        effective_cue_params({"split_chunk_max_s": 1.0})
    with pytest.raises(ValueError):
        parse_speaker_names("SPEAKER_01 Alessandro")


# Portuguese and Spanish on purpose: the detection of a language from its text
@pytest.mark.parametrize("texts, expected", [
    (["Então, eu não sei se você já viu isso aqui também."], "pt"),
    (["So what we have here is the report that you can open from the menu."], "en"),
    (["Entonces, yo creo que el informe ya está en la carpeta, pero hay un problema."], "es"),
    (["12345", "ok"], "und"),
    ([], "und"),
])
def test_detect_language(texts, expected):
    assert detect_language(texts) == expected


def test_language_header_wins():
    assert detect_language(["the and is"], header="pt") == "pt"
    doc = parse_text("00:00:01.000 --> 00:00:02.000\nthe report is here and you can see it\n\n")
    assert doc["vtt"]["language"] == "en"


def test_run_cues_stage_writes_deterministic_json(tmp_path):
    src = VTT_DIR / "teams_voices_ids.vtt"
    a = run_cues_stage(src, {}, tmp_path / "a", 45.0)
    b = run_cues_stage(src, effective_cue_params(), tmp_path / "b", 45.0)
    assert a == b
    data = (tmp_path / "a" / "cues.json").read_bytes()
    assert data == (tmp_path / "b" / "cues.json").read_bytes()
    assert data.endswith(b"\n") and b"\r" not in data
    doc = json.loads(data.decode("utf-8"))
    assert list(doc) == ["schema", "parser_version", "vtt", "offset_s", "stats", "speakers", "cues", "warnings"]
    assert doc["schema"] == "va.cues/1" and doc["parser_version"] == "vtt-1.1"
    assert doc["vtt"]["path"].endswith("/tests/data/vtt/teams_voices_ids.vtt") and "\\" not in doc["vtt"]["path"]
    assert len(doc["vtt"]["sha1"]) == 40
    assert check_cues(doc, 45.0) == []


# --- real VTTs (tests/fixtures.local.json and tests/local, both git-ignored) ----------------------------

@pytest.mark.real
@pytest.mark.parametrize("name", REAL_FIXTURE_IDS)
def test_real_vtt_parses_cleanly(name, real_fixture, tmp_path):
    fx = real_fixture(name)
    exp = fx["expect"]
    doc = run_cues_stage(fx["vtt"], {}, tmp_path, exp["duration_s"])
    assert check_cues(doc, exp["duration_s"]) == []
    assert doc["stats"]["raw"] == exp["raw_cues"]
    assert doc["vtt"]["style"] == exp["cue_style"] and doc["vtt"]["language"] == "pt"   # the recordings are in Portuguese
    assert len(doc["speakers"]) == exp["speakers"]
    assert ("S?" in by_tag(doc)) == bool(exp.get("has_unknown_speaker"))
    assert all(s_to_ms(c["end"]) <= s_to_ms(exp["duration_s"]) for c in doc["cues"])


@pytest.mark.real
def test_real_delivery_goal_keeps_overlaps_between_speakers(real_fixture, tmp_path):
    fx = real_fixture("delivery_goal")
    doc = run_cues_stage(fx["vtt"], {}, tmp_path, fx["expect"]["duration_s"])
    assert len(doc["speakers"]) >= fx["expect"]["min_speakers"]
    cues = doc["cues"]
    pairs = [(a, b) for i, a in enumerate(cues) for b in cues[i + 1:i + 6]
             if b["start"] < a["end"] and a["spk"] != b["spk"]]
    assert len(pairs) >= 30 and doc["stats"]["overlaps"] >= len(pairs)


@pytest.mark.real
def test_real_surveys_tab_rolling_merged_and_fast_cues_approx(real_fixture, tmp_path):
    fx = real_fixture("surveys_tab")
    doc = run_cues_stage(fx["vtt"], {}, tmp_path, fx["expect"]["duration_s"])
    assert doc["stats"]["merged_rolling"] >= fx["expect"]["rolling_merges_min"]
    assert doc["cues"][0]["src"] == [1, 2]  # the rolling caption at the start: cue 1 grows into cue 2
    assert doc["stats"]["extended_fast"] >= fx["expect"]["fast_cues_min"]
    fast = next(c for c in doc["cues"] if 12 in c["src"])
    assert fast["approx"] and fast["end"] > 71.36


@pytest.mark.real
def test_real_local_excerpts_parse_cleanly():
    """Excerpts of real subtitles are kept in tests/local (never in tests/data/vtt, which is
    committed): each one must parse into a valid, deterministic cues document."""
    files = sorted(p for p in LOCAL_DIR.rglob("*") if p.suffix.lower() == ".vtt") if LOCAL_DIR.is_dir() else []
    if not files:
        pytest.skip("no .vtt in tests/local (optional: excerpts of your own subtitles, ignored by git)")
    for path in files:
        data = path.read_bytes()
        doc = parse_vtt_bytes(data, path=path)
        assert check_cues(doc) == [], path.name
        assert doc["cues"] and doc["stats"]["kept"] == len(doc["cues"]), path.name
        assert parse_vtt_bytes(data, path=path) == doc, path.name
