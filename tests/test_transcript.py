"""va/transcript.py: the speaker count of the request, the keys, the plan of a video without subtitles, the
checks of the driver's JSON (the notebook's raw loader), the cues (speaker changes, pauses, limits), the
VTT the existing parser reads back, the subtitles written next to the video (never over a person's file) and
make() with an in-process stand-in for transcribe.py. Nothing here needs WhisperX."""
import errno
import math
import os
import re
import shutil
import signal
import time
from pathlib import Path

import pytest

from conftest import SKILL_DIR
from va import CRASH_WARNING, GPU_LABELS, GPU_PART_LABELS, TRANSCRIBE_DEFAULTS, TRANSCRIBE_VERSION, cache, common, \
    discover, transcript as T, vtt
from va.common import read_json, write_json

STATUS = {"ok": True, "state": "ok", "device": "cpu", "default_model": "large-v3-turbo", "token": True,
          "python": "C:/env/Scripts/python.exe", "nltk_data": "C:/env/nltk_data"}


# --- the speaker count --------------------------------------------------------------------------------------

@pytest.mark.parametrize("value, spec, bounds", [
    ("3", "3", (3, 3)), ("1", "1", (1, 1)), (" 2-4 ", "2-4", (2, 4)), ("2 to 4", "2-4", (2, 4)), ("3–5", "3-5", (3, 5)),
    ("4+", "4+", (4, None)), ("4 or more", "4+", (4, None)), ("5 or more", "5+", (5, None)), ("3 people", "3", (3, 3)),
    ("1 person", "1", (1, 1)), ("2 speakers", "2", (2, 2)),
    ("Not sure", "auto", (None, None)), ("AUTO", "auto", (None, None)), ("?", "auto", (None, None)),
    ("1+", "auto", (None, None)), ("2-2", "2", (2, 2)),
])
def test_canon_speakers(value, spec, bounds):
    assert T.canon_speakers(value) == spec and T.speakers_bounds(spec) == bounds


@pytest.mark.parametrize("value", ["", "0", "21", "5-2", "two", "2,5", "1-30"])
def test_canon_speakers_refuses(value):
    with pytest.raises(ValueError):
        T.canon_speakers(value)


def test_num_speakers_per_video():
    # an accented file name on purpose: the key keeps the accent and folds the case, the slug is ASCII
    opt = T.parse_num_speakers("3; v2 = auto ; Café Review.MP4=2 to 4")
    assert opt == {"all": "3", "videos": {"v2": "auto", "café review.mp4": "2-4"}}
    assert T.speakers_for(opt, "v1", "C:/x/lesson.mp4", "lesson") == "3"                 # the value for all
    assert T.speakers_for(opt, "v2", "C:/x/a.mp4", "a") == "auto"                         # by vid
    assert T.speakers_for(opt, "v3", "C:/x/Café Review.mp4", "cafe-review") == "2-4"      # by file name
    assert T.speakers_for(T.parse_num_speakers("cafe-review=5"), "v9", "C:/y.mp4", "cafe-review") == "5"
    assert T.speakers_for(None, "v1", "C:/x.mp4", "x") is None
    only = T.parse_num_speakers("v1=2")
    assert T.speakers_for(only, "v2", "C:/b.mp4", "b") is None                           # not given for v2
    videos = [("v1", "C:/x/lesson.mp4", "lesson"), ("v2", "C:/x/b.mp4", "b")]
    assert T.unknown_speaker_keys(T.parse_num_speakers("v1=2; v7=3; other.mp4=2; lesson=4"), videos) == ["v7", "other.mp4"]
    # back to text, as run.json and objective.md keep it
    assert T.format_num_speakers(opt) == "3; v2=auto; café review.mp4=2-4"
    assert T.format_num_speakers(T.parse_num_speakers("4 to 12")) == "4-12" and T.format_num_speakers(None) is None
    assert T.parse_num_speakers(T.format_num_speakers(opt)) == opt


def passage(name, start, end=None):
    """A document of the skill, from ``start`` up to ``end`` (or to its last line)."""
    text = (SKILL_DIR / name).read_text(encoding="utf-8")
    i = text.index(start)
    return text[i:text.index(end, i + len(start)) if end else len(text)]


def counts_in(text):
    """The speaker counts a passage gives: what it has in backticks that is a value of num_speakers (`4-12`,
    `SPEAKERS: 4+`, `num_speakers: v1=3; v2=auto`, a label of the form such as `3 people`) and the answer
    lines of the prompt (SPEAKERS: auto). A shape to fill in (`<min>-<max>`) is not a count."""
    spans = [" ".join(s.split()) for s in re.findall(r"`([^`]+)`", text)] + re.findall(r"(?m)^SPEAKERS: .+$", text)
    values = [re.sub(r"^(?:SPEAKERS|num_speakers): ", "", s) for s in spans]
    return [v for v in values if re.fullmatch(r"\d.*|auto|v\d+=.*", v)]


@pytest.mark.parametrize("where, at_least", [
    (("reference/speaker-count.md", "# Counting who speaks"), 4),
    (("SKILL.md", "| `--num-speakers N` |", "\n"), 4),
    (("SKILL.md", "**Form: how many people speak.**", "5. **Prepare.**"), 10),
    (("reference/parameters.md", "| `num_speakers` |", "\n"), 4),
], ids=["speaker-count.md", "SKILL.md-option", "SKILL.md-form", "parameters.md"])
def test_every_speaker_count_in_the_documents_is_one_the_option_takes(where, at_least):
    values = counts_in(passage(*where))
    assert len(values) >= at_least, values                # the passage is the one meant, and it has examples
    for value in values:
        assert T.parse_num_speakers(value), value         # raises ValueError for a count prepare.py would refuse


def test_the_speaker_count_prompt_only_asks_for_answers_the_option_takes():
    """The agent that counts people in the screenshots answers in one of the forms the prompt ends with. The
    prompt gave no limits, so a meeting with a people counter of 38 came back as 4-38, which the option
    refuses: now it names them, and has a form for a meeting with more people than the largest number."""
    prompt = passage("reference/speaker-count.md", "\n---\n")       # from the line that opens it: not the page's intro
    forms = re.findall(r"(?m)^SPEAKERS: (.+)$", prompt)
    assert forms == ["<min>-<max>", "<min>+", "<n>", "auto"]
    limits = re.search(r"numbers from (\d+) to (\d+)", prompt)
    assert limits, "the prompt does not say which numbers the option takes"
    lo, hi = int(limits.group(1)), int(limits.group(2))
    assert (lo, hi) == (1, T.MAX_SPEAKERS)
    for small in range(lo, hi + 1):
        for large in range(small, hi + 1):
            for form in forms:
                answer = form.replace("<min>", str(small)).replace("<max>", str(large)).replace("<n>", str(large))
                assert T.canon_speakers(answer), answer
    for answer in (f"{lo}-{hi + 1}", f"{hi + 1}+", str(hi + 1), f"{lo - 1}-{hi}"):   # what the limits keep out
        with pytest.raises(ValueError):
            T.canon_speakers(answer)


def test_a_typed_count_the_option_refuses_goes_to_the_request_as_a_minimum():
    """SKILL.md, step 4: what the person typed goes to the request as it is, except a count above the limit,
    which prepare.py refuses. Each such example is one the option does refuse, written as one it takes."""
    form = passage("SKILL.md", "**Form: how many people speak.**", "5. **Prepare.**")
    pairs = re.findall(r'"([^"`]+)" → `([^`]+)`', form)
    assert len(pairs) >= 2, pairs
    for typed, written in pairs:
        with pytest.raises(ValueError):
            T.canon_speakers(typed)
        low, high = T.speakers_bounds(T.canon_speakers(written))
        assert low is not None and high is None, (typed, written)        # a minimum, with no maximum


def test_model_and_language():
    assert [T.canon_model(m) for m in ("turbo", "Large", "large-v3-turbo", "MEDIUM", "large_v2")] == \
        ["large-v3-turbo", "large-v3", "large-v3-turbo", "medium", "large-v2"]
    assert [T.canon_language(x) for x in ("pt-BR", "EN", "auto", "Detect", "es_419")] == ["pt", "en", "auto", "auto", "es"]
    for bad, fn in (("giant", T.canon_model), ("Portuguese", T.canon_language), ("p", T.canon_language)):
        with pytest.raises(ValueError):
            fn(bad)


def test_keys():
    """The ASR key ignores the speakers and the rendering (hours of CPU are not redone for them); the
    diarization key follows the speakers and the mode."""
    a = T.asr_key("lesson-1a2b3c4d", "large-v3-turbo", "auto")
    assert a == T.asr_key("lesson-1a2b3c4d", "large-v3-turbo", "auto") and len(a) == 8
    assert len({a, T.asr_key("lesson-1a2b3c4d", "large-v3", "auto"), T.asr_key("lesson-1a2b3c4d", "large-v3-turbo", "pt"),
                T.asr_key("lesson-99999999", "large-v3-turbo", "auto")}) == 4
    d = {T.diar_key("3", "pyannote"), T.diar_key("2", "pyannote"), T.diar_key("auto", "pyannote"), T.diar_key("3", "none"),
         T.diar_key("1", "single")}
    assert len(d) == 5
    assert T.stage_dir("C:/cache/v", a) == Path("C:/cache/v") / f"transcript-{a}"


# --- asr.json and diar-<d8>.json ---------------------------------------------------------------------------

def asr_doc(segments, **fields):
    return {"schema": "va.asr/1", "complete": True, "whisperx": "3.8.6", "model": "large-v3-turbo", "device": "cpu",
            "language": "en", "language_probability": 0.97, "language_requested": "auto", "aligned": True,
            "segments": segments, **fields}


def test_load_asr_normalizes(tmp_path):
    p = tmp_path / "asr.json"
    write_json(p, asr_doc([{"start": 1, "end": None, "text": None, "words": [{"word": "a", "start": 1, "end": 2, "speaker": "X"}]},
                           {"start": 3.5, "end": 4.0, "text": "b"}]))
    doc = T.load_asr(p)
    s0, s1 = doc["segments"]
    assert s0["start"] == 1.0 and isinstance(s0["start"], float) and "end" not in s0 and s0["text"] == ""
    assert s0["words"] == [{"word": "a", "start": 1.0, "end": 2.0}]           # the speakers come from diar-<d8>.json
    assert s1["words"] == []


@pytest.mark.parametrize("text, needle", [
    ('{"complete": true, "segments": [{"start": NaN, "end": 1}]}', "not a finite number"),
    ('{"complete": true, "segments": [{"start": Infinity}]}', "not a finite number"),
    ('{"complete": true, "segments": [{"start": "1"}]}', "is not a number"),
    ('{"complete": true, "segments": [{"start": true}]}', "is not a number"),
    ('{"complete": true, "segments": [{"text": 3}]}', "is not text"),
    ('{"complete": true, "segments": [{"words": "a b"}]}', "words is not a list of objects"),
    ('{"complete": true, "segments": {"a": 1}}', "'segments' is not a list"),
    ('{"complete": false, "segments": []}', "incomplete"),
    ('[]', "the root is not an object"),
    ('{"complete": tr', "Expecting"),
])
def test_load_asr_refuses(tmp_path, text, needle):
    p = tmp_path / "asr.json"
    p.write_text(text, encoding="utf-8")
    with pytest.raises(T.TranscriptError) as exc:
        T.load_asr(p)
    assert needle in str(exc.value) and "transcribe.py left no valid" in str(exc.value)


def test_load_diar(tmp_path):
    p = tmp_path / "diar.json"
    write_json(p, {"complete": True, "diarized": True, "turns": [[5, 6, "SPEAKER_01"], [0, 2.5, "SPEAKER_00"]]})
    assert T.load_diar(p)["turns"] == [[0.0, 2.5, "SPEAKER_00"], [5.0, 6.0, "SPEAKER_01"]]
    write_json(p, {"complete": True, "turns": [[5, 4, "S"]]})
    with pytest.raises(T.TranscriptError):
        T.load_diar(p)


# --- cues and the VTT ---------------------------------------------------------------------------------------

def W(word, start=None, end=None):
    w = {"word": word}
    if start is not None:
        w["start"], w["end"] = start, end
    return w


SEGMENTS = [
    {"start": 0.5, "end": 3.5, "text": "Hi, everyone, welcome. All good?",
     "words": [W("Hi,", 0.5, 0.9), W("everyone,", 1.0, 1.1), W("welcome.", 1.1, 1.6), W("All", 2.8, 3.1), W("good?", 3.1, 3.5)]},
    {"start": 5.0, "end": 6.6, "text": "Yes, 2024 was good.",
     "words": [W("Yes,", 5.0, 5.3), W("2024"), W("was", 5.9, 6.1), W("good.", 6.1, 6.6)]},
    {"start": 8.0, "end": 9.0, "text": "No aligned words."},
]
TURNS = [[0.0, 1.8, "SPEAKER_00"], [2.5, 3.6, "SPEAKER_01"], [4.9, 9.5, "SPEAKER_00"]]


def test_build_cues_speakers_and_inheritance():
    cues = T.build_cues({"language": "en", "segments": SEGMENTS}, TURNS, "pyannote")
    assert [(c["speaker"], c["text"]) for c in cues] == [
        ("SPEAKER_00", "Hi, everyone, welcome."), ("SPEAKER_01", "All good?"),   # the speaker changes mid-segment
        ("SPEAKER_00", "Yes, 2024 was good."),                           # "2024" has no time: it joins its neighbours
        ("SPEAKER_00", "No aligned words.")]                             # a segment without words keeps its own times
    assert (cues[0]["start"], cues[0]["end"]) == (0.5, 1.6) and (cues[3]["start"], cues[3]["end"]) == (8.0, 9.0)


def test_build_cues_modes_and_unknown_speaker():
    asr = {"language": "en", "segments": SEGMENTS[:1]}
    assert {c["speaker"] for c in T.build_cues(asr, None, "single")} == {"SPEAKER_00"}
    none = T.build_cues(asr, None, "none")
    assert {c["speaker"] for c in none} == {None} and [c["text"] for c in none] == ["Hi, everyone, welcome.", "All good?"]  # the pause
    far = T.build_cues(asr, [[100.0, 101.0, "SPEAKER_03"]], "pyannote")
    assert {c["speaker"] for c in far} == {"SPEAKER_?"}                  # no turn near the words
    near = T.build_cues(asr, [[1.7, 2.7, "SPEAKER_02"]], "pyannote")     # gaps under 1 s: the nearest turn
    assert {c["speaker"] for c in near} == {"SPEAKER_02"}


def test_build_cues_limits_and_languages():
    words = [W(f"word{i}", i * 0.5, i * 0.5 + 0.4) for i in range(40)]  # 20 s of speech without a pause
    cues = T.build_cues({"language": "en", "segments": [{"start": 0, "end": 20, "text": "x", "words": words}]}, None, "none")
    assert len(cues) >= 3 and all(c["end"] - c["start"] <= TRANSCRIBE_DEFAULTS["cue_max_s"] for c in cues)
    assert all(len(c["text"]) <= TRANSCRIBE_DEFAULTS["cue_max_chars"] for c in cues)
    assert " ".join(c["text"] for c in cues) == " ".join(w["word"] for w in words)
    # Japanese on purpose: its words are joined without spaces
    ja = T.build_cues({"language": "ja", "segments": [{"start": 0, "end": 1, "words": [W("こん", 0, .3), W("にちは", .3, .8)]}]},
                      None, "none")
    assert ja[0]["text"] == "こんにちは"


def test_render_vtt_is_read_back_by_the_parser():
    """The VTT this module writes is the WhisperX style the cues stage already reads: the language from the
    header, the speakers in order of appearance, the NOTE skipped, exact times (no ≈ repair)."""
    cues = T.build_cues({"language": "en", "segments": SEGMENTS}, TURNS, "pyannote")
    meta = {"version": TRANSCRIBE_VERSION, "whisperx": "3.8.6", "model": "large-v3-turbo", "language": "en",
            "language_requested": "auto", "speakers": "2", "mode": "pyannote", "diarized": True, "reason": None,
            "asr": "aaaaaaaa", "diar": "dddddddd", "render": "r1"}
    text = T.render_vtt(cues, "en", meta)
    assert text.startswith("WEBVTT\nLanguage: en\n\nNOTE\nSubtitles generated automatically by the video-analysis skill")
    assert "\n00:00:00.500 --> 00:00:01.600\nSPEAKER_00: Hi, everyone, welcome.\n" in text and "-->" not in text.split("NOTE")[1].split("\n\n")[0]
    doc = vtt.parse_vtt_bytes(text.encode("utf-8"))
    assert doc["vtt"]["style"] == "whisperx" and doc["vtt"]["language"] == "en"
    assert [(s["tag"], s["name"]) for s in doc["speakers"]] == [("S1", "SPEAKER_00"), ("S2", "SPEAKER_01")]
    assert [c["text"] for c in doc["cues"]] == ["Hi, everyone, welcome.", "All good?", "Yes, 2024 was good.", "No aligned words."]
    assert not any(c.get("approx") for c in doc["cues"])
    named = vtt.parse_vtt_bytes(text.encode("utf-8"), {"speaker_names": "SPEAKER_00=Ana"})
    assert [(s["tag"], s["name"]) for s in named["speakers"]][0] == ("S1", "Ana")


def test_note_says_how_many_speakers_were_found():
    """The NOTE's sentence gives the speakers pyannote found, with the count asked for: "speakers: 4-12" alone
    (the range of the request) read like a result."""
    base = {"version": TRANSCRIBE_VERSION, "whisperx": "3.8.6", "model": "large-v3-turbo", "language": "en"}

    def human(**meta):
        return T.note_lines({**base, **meta})[1]
    assert "6 speakers (requested: 4-12)" in human(mode="pyannote", diarized=True, speakers="4-12", speakers_found=6)
    assert "3 speakers (number detected automatically)" in human(mode="pyannote", diarized=True, speakers="auto",
                                                                 speakers_found=3)
    assert "1 speaker)" in human(mode="single", diarized=True, speakers="1", speakers_found=1)
    assert "speakers not separated (no Hugging Face token" in human(mode="none", diarized=False, speakers="auto")
    assert "speakers not separated)" in human(mode="pyannote", diarized=False, speakers="3", reason="no_access")
    assert "speakers: 4-12)" in human(mode="pyannote", diarized=True, speakers="4-12")
    assert "speakers detected automatically)" in human(mode="pyannote", diarized=True, speakers="auto")


def test_note_names_the_apple_gpu_when_mlx_transcribed():
    """Whisper on the Mac's GPU (MLX): the NOTE's sentence says so. Without that key, the sentence of a CPU or
    CUDA transcript stays word for word as it was."""
    base = {"version": TRANSCRIBE_VERSION, "whisperx": "3.8.6", "model": "large-v3-turbo", "language": "en",
            "mode": "single", "diarized": True, "speakers": "1", "speakers_found": 1}
    assert T.note_lines(base)[1].startswith("Subtitles generated automatically by the video-analysis skill "
                                            "(WhisperX 3.8.6, large-v3-turbo, language en, 1 speaker).")
    assert "(WhisperX 3.8.6 with MLX Whisper 0.4.3 on the Apple GPU, large-v3-turbo, language en, 1 speaker)." in \
        T.note_lines({**base, "mlx_whisper": "0.4.3"})[1]


def test_render_vtt_cleans_text():
    text = T.render_vtt([{"start": 1, "end": 1, "speaker": None, "text": "a --> b\nc"}, {"start": 2, "end": 3, "text": " "}],
                        None, {"version": "x"})
    assert "Language:" not in text and "\n00:00:01.000 --> 00:00:01.200\na --&gt; b c\n" in text   # minimum length; one line
    assert text.count("-->") == 1                                              # the timing line alone


def test_render_vtt_escaping_and_the_parser_give_the_text_back():
    """``&``, ``<`` and ``>`` in the speech go out as character references: written as they are, the parser
    takes ``< ... >`` for a tag and drops it, and ``-->`` is not allowed in cue text."""
    said = ["If the grade is < 5 or the grade is > 9, warn us.", "R&D --> production", "In HTML it is <b> and &amp;, in that order.",
            "1 < 2 && 3 > 2", "<v Ana> is not a voice here"]
    for speaker in ("SPEAKER_00", None):
        cues = [{"start": 2.0 * i, "end": 2.0 * i + 1.8, "speaker": speaker, "text": t} for i, t in enumerate(said)]
        text = T.render_vtt(cues, "en", META)
        body = text.split("\n\n", 2)[2]
        assert "If the grade is &lt; 5 or the grade is &gt; 9, warn us." in body and "R&amp;D --&gt; production" in body
        assert body.count("-->") == len(said) and "<" not in body
        doc = vtt.parse_vtt_bytes(text.encode("utf-8"))
        assert [c["text"] for c in doc["cues"]] == said
        assert [c["spk"] for c in doc["cues"]] == [("S1" if speaker else None)] * len(said)
        assert doc["stats"]["raw"] == doc["stats"]["kept"] == len(said) and doc["warnings"] == []


# --- the subtitles next to the video ------------------------------------------------------------------------

META = {"version": TRANSCRIBE_VERSION, "model": "large-v3-turbo", "language_requested": "auto", "speakers": "3",
        "mode": "pyannote", "diarized": True, "reason": None}


def test_sidecar_is_created_once_and_never_over_a_persons_file(tmp_path):
    # an accented name on purpose: the subtitles go next to a video whose name is not ASCII
    video, vdir = tmp_path / "vids" / "Café.mp4", tmp_path / "cache" / "cafe-1"
    video.parent.mkdir()
    vdir.mkdir(parents=True)
    video.write_bytes(b"v")
    text = T.render_vtt([], "en", META)
    path, warn = T.export_sidecar(text, video, vdir)
    assert path == video.with_name("Café.vtt") and warn is None and path.read_text(encoding="utf-8") == text
    assert T.read_note(path)["speakers"] == "3" and T.own_sidecar(path, vdir)["mode"] == "pyannote"
    assert read_json(vdir / T.EXPORT_JSON)["path"].endswith("/vids/Café.vtt")
    path2, warn = T.export_sidecar(text + "\n", video, vdir)                  # already there: kept
    assert path2 is None and "appeared next to the video" in warn and path.read_text(encoding="utf-8") == text
    new = T.render_vtt([], "en", {**META, "speakers": "2"})
    path3, warn = T.export_sidecar(new, video, vdir, replace=True)            # ours, untouched: replaced
    assert path3 == path and warn is None and T.own_sidecar(path, vdir)["speakers"] == "2"
    path.write_text(path.read_text(encoding="utf-8") + "\n00:00:09.000 --> 00:00:10.000\ncorrected name\n", encoding="utf-8")
    assert T.read_note(path) is not None and T.own_sidecar(path, vdir) is None   # edited by the person: no longer ours
    path4, warn = T.export_sidecar(text, video, vdir, replace=True)
    assert path4 is None and "changed since the skill wrote it" in warn and "corrected name" in path.read_text(encoding="utf-8")
    user = tmp_path / "vids" / "other.vtt"
    user.write_text("WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nhello\n", encoding="utf-8")
    assert T.read_note(user) is None and T.own_sidecar(user, vdir) is None


def test_sidecar_stays_ours_after_gc_removes_the_cache(tmp_path):
    """--gc removes the video's cache folder, transcript-export.json with it: the NOTE's own hash still says
    the skill wrote the subtitles and nobody edited them, so another model still replaces them; an edit, to a
    cue, to the header or to the NOTE's settings, still makes them the person's."""
    video, vdir = tmp_path / "lesson.mp4", tmp_path / "cache"
    vdir.mkdir()
    video.write_bytes(b"v")
    cues = T.build_cues({"language": "en", "segments": SEGMENTS}, TURNS, "pyannote")
    path, warn = T.export_sidecar(T.render_vtt(cues, "en", META), video, vdir)
    assert warn is None
    shutil.rmtree(vdir)                                                         # what cache.gc_cache does
    own = T.own_sidecar(path, vdir)
    assert own is not None and own["model"] == "large-v3-turbo"
    p = plan(tmp_path, {"whisper_model": "large-v3"}, vtt=path, own=own)
    assert (p["state"], p["replace"], p["model"]) == ("pending", True, "large-v3")
    assert plan(tmp_path, vtt=path, own=own)["state"] == "file"                 # unchanged: reused (and copied)
    new = T.render_vtt(cues, "en", {**META, "model": "large-v3"})
    path2, warn = T.export_sidecar(new, video, vdir, replace=True)
    assert path2 == path and warn is None and T.own_sidecar(path, vdir)["model"] == "large-v3"
    original = path.read_bytes()
    for old, edit in (("Hi, everyone, welcome.", "Hi, everyone, welcome!"), ("Language: en", "Language: fr"),
                      ('"speakers":"3"', '"speakers":"4"')):
        path.write_bytes(original.replace(old.encode("utf-8"), edit.encode("utf-8")))
        assert path.read_bytes() != original
        for d in (vdir, tmp_path / "gone"):                                     # with or without the record
            assert T.read_note(path) is not None and T.own_sidecar(path, d) is None, edit
        assert plan(tmp_path, {"whisper_model": "large-v3-turbo"}, vtt=path, own=None)["state"] == "file"


def test_sidecar_in_a_folder_that_refuses_writes(tmp_path, monkeypatch):
    video, vdir = tmp_path / "v.mp4", tmp_path / "cache"
    vdir.mkdir()

    def refuse(*a, **k):
        raise PermissionError("read-only")
    monkeypatch.setattr(T.os, "open", refuse)
    path, warn = T.export_sidecar("WEBVTT\n", video, vdir)
    assert path is None and "could not write the subtitles next to the video" in warn and "read-only" in warn


class FullFolder:
    """The video's folder is full (an external drive, a share at quota) while the cache has room: a file opened
    there takes ``written`` bytes, then its write fails with ENOSPC (Windows writes nothing on a full disk; POSIX
    can write a part), or Ctrl+C arrives in the middle of it. ``on = False``: room again."""

    def __init__(self, monkeypatch, folder, written=0, ctrl_c=False):
        self.folder, self.written, self.ctrl_c, self.on, self.fds = os.path.normcase(str(folder)), written, ctrl_c, True, set()
        real_open, real_fdopen = os.open, os.fdopen

        def opener(path, flags, *a, **k):
            fd = real_open(path, flags, *a, **k)
            if self.on and os.path.normcase(os.path.dirname(os.path.abspath(path))) == self.folder:
                self.fds.add(fd)
            return fd

        def fdopen(fd, *a, **k):
            fh = real_fdopen(fd, *a, **k)
            if fd not in self.fds:
                return fh
            self.fds.discard(fd)
            return FullFile(fh, self)
        monkeypatch.setattr(T.os, "open", opener)
        monkeypatch.setattr(T.os, "fdopen", fdopen)


class FullFile:
    def __init__(self, fh, folder):
        self.fh, self.folder = fh, folder

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.fh.close()

    def write(self, data):
        self.fh.write(data[:self.folder.written])
        self.fh.flush()
        raise KeyboardInterrupt if self.folder.ctrl_c else OSError(errno.ENOSPC, "No space left on device")


def test_sidecar_ctrl_c_in_the_middle_of_the_write_leaves_nothing(tmp_path, video, monkeypatch):
    FullFolder(monkeypatch, video.parent, written=100, ctrl_c=True)
    with pytest.raises(KeyboardInterrupt):
        T.export_sidecar(T.render_vtt([], "en", META), video, tmp_path / "cache")
    assert os.listdir(video.parent) == ["lesson.mp4"]                          # no lesson.vtt cut at 100 bytes


# --- the plan -----------------------------------------------------------------------------------------------

def plan(tmp_path, opts=None, status=None, vtt=None, candidates=None, own=None, vid="v1"):
    return T.plan(video=tmp_path / "lesson.mp4", video_dir=tmp_path / "cache", video_key="lesson-1a2b3c4d", vid=vid,
                  slug="lesson", opts=opts or {}, status=status if status is not None else STATUS, vtt=vtt,
                  candidates=candidates, own=own)


def finish_asr(p):
    sdir = Path(p["sdir"])
    sdir.mkdir(parents=True, exist_ok=True)
    write_json(sdir / "asr.json", asr_doc(SEGMENTS))
    cache.write_stage_json(sdir, T.STAGE, p["akey"], language="en")


def finish_diar(p, **fields):
    write_json(Path(p["sdir"]) / f"diar-{p['dkey']}.json", {"complete": True, "key": p["dkey"], "diarized": True,
                                                           "speakers": p["speakers"], "mode": p["mode"], "turns": TURNS,
                                                           "created": cache.iso_now(), **fields})


def test_plan_states(tmp_path):
    p = plan(tmp_path)
    assert (p["state"], p["phase"], p["model"], p["language"], p["speakers"], p["mode"]) == \
        ("pending", "asr", "large-v3-turbo", "auto", "auto", "pyannote")
    assert p["needs_speakers"] is True and p["speakers_given"] is False
    given = plan(tmp_path, {"num_speakers": T.parse_num_speakers("3")})
    assert (given["needs_speakers"], given["speakers"], given["akey"]) == (False, "3", p["akey"])
    finish_asr(given)
    again = plan(tmp_path, {"num_speakers": T.parse_num_speakers("3")})
    assert (again["state"], again["phase"]) == ("pending", "diar")             # the ASR is reused
    finish_diar(again)
    assert plan(tmp_path, {"num_speakers": T.parse_num_speakers("3")})["state"] == "cached"
    assert plan(tmp_path, {"num_speakers": T.parse_num_speakers("2")})["phase"] == "diar"   # other count: only pyannote
    later = plan(tmp_path)                                                     # no count given: the earlier transcript
    assert (later["state"], later["speakers"], later["needs_speakers"]) == ("cached", "3", False)
    single = plan(tmp_path, {"num_speakers": T.parse_num_speakers("1")})
    assert (single["state"], single["mode"]) == ("cached", "single")         # one speaker: no pyannote at all
    other = plan(tmp_path, {"whisper_model": "medium", "audio_language": "pt"})
    assert (other["state"], other["phase"], other["model"], other["language"]) == ("pending", "asr", "medium", "pt")
    assert other["akey"] != p["akey"]


def test_plan_without_a_token_and_with_a_gpu(tmp_path):
    p = plan(tmp_path, status={**STATUS, "token": False})
    assert (p["mode"], p["needs_speakers"]) == ("none", False) and "no Hugging Face token" in p["detail"]
    gpu = plan(tmp_path, status={**STATUS, "device": "cuda", "default_model": "large-v3"})
    assert (gpu["device"], gpu["model"]) == ("cuda", "large-v3")


def test_plan_on_apple_silicon(tmp_path):
    """A Mac whose Whisper runs on the GPU (MLX): every model with an MLX conversion runs there, and one without
    (distil-large-v2) on the CPU, which its estimate counts. The transcript's key is the same on every device: what
    the GPU made is reused when the transcription later runs on the CPU (VA_TRANSCRIBE_DEVICE=cpu), and back."""
    mac = {**STATUS, "device": "mlx"}
    p = plan(tmp_path, status=mac)
    assert (p["device"], p["model"], p["akey"]) == ("mlx", "large-v3-turbo", plan(tmp_path)["akey"])
    assert plan(tmp_path, {"whisper_model": "large-v3"}, status=mac)["device"] == "mlx"
    assert plan(tmp_path, {"whisper_model": "distil-large-v2"}, status=mac)["device"] == "cpu"
    mlx = T.estimate_seconds(3600, "mlx", "large-v3-turbo", "asr", "pyannote")
    assert TRANSCRIBE_DEFAULTS["cost"]["cpu"]["startup_s"] < mlx < T.estimate_seconds(3600, "cpu", "large-v3-turbo",
                                                                                      "asr", "pyannote")
    assert T.estimate_seconds(3600, "mlx", "large-v3", "asr", "pyannote") > mlx


def test_plan_failed_diarization_is_tried_again(tmp_path):
    p = plan(tmp_path, {"num_speakers": T.parse_num_speakers("3")})
    finish_asr(p)
    finish_diar(p, diarized=False, reason="no_access", turns=[])
    assert plan(tmp_path, {"num_speakers": T.parse_num_speakers("3")})["phase"] == "diar"   # not done: tried again
    assert plan(tmp_path)["needs_speakers"] is True                                        # even without a count
    finish_diar(p, diarized=False, reason="error: MemoryError: Unable to allocate 1.62 GiB", turns=[])
    again = plan(tmp_path, {"num_speakers": T.parse_num_speakers("3")})
    assert (again["state"], again["phase"]) == ("pending", "diar")          # another failure: when the count is given
    later = plan(tmp_path)                                                  # without one: the last result, no question
    assert (later["state"], later["speakers"], later["needs_speakers"]) == ("cached", "3", False)


def test_plan_choice_with_similar_subtitles(tmp_path):
    p = plan(tmp_path, candidates=["C:/x/Weekly meeting.vtt"])
    assert p["state"] == "choice" and p["candidates"] == ["C:/x/Weekly meeting.vtt"] and p["needs_speakers"] is True
    told = plan(tmp_path, {"num_speakers": T.parse_num_speakers("2")}, candidates=["C:/x/Weekly meeting.vtt"])
    assert told["state"] == "pending"                                          # the count given: transcribe


def test_plan_with_subtitles_and_when_ours_are_redone(tmp_path):
    vtt_path = tmp_path / "lesson.vtt"
    assert plan(tmp_path, vtt=vtt_path, status={})["state"] == "file"          # a person's file: always used
    own = {**META, "speakers": "3", "model": "large-v3-turbo", "language_requested": "auto"}
    same = {"num_speakers": T.parse_num_speakers("3")}
    assert plan(tmp_path, same, vtt=vtt_path, own=own)["state"] == "file"
    redo = plan(tmp_path, {"num_speakers": T.parse_num_speakers("4")}, vtt=vtt_path, own=own)
    assert redo["state"] == "pending" and redo["replace"] is True
    assert plan(tmp_path, {"whisper_model": "large-v3"}, vtt=vtt_path, own=own)["replace"] is True
    no_token = {**own, "mode": "none", "diarized": False, "reason": "no_token", "speakers": "auto"}
    up = plan(tmp_path, vtt=vtt_path, own=no_token)                            # a token now: speakers this time
    assert up["replace"] is True and up["needs_speakers"] is True
    assert plan(tmp_path, vtt=vtt_path, own=no_token, status={**STATUS, "token": False})["state"] == "file"
    assert T.needs_status(None, "3", None, None) is False
    assert T.needs_status(own, None, None, None) is False                       # the usual repeat run: no subprocess
    assert T.needs_status(own, "3", None, None) and T.needs_status(no_token, None, None, None)


def test_plan_redoing_ours_keeps_the_model_and_language_they_were_made_with(tmp_path):
    # subtitles made with medium and a forced pt: another count, or a token added later, redoes only the speakers
    vtt_path = tmp_path / "lesson.vtt"
    first = plan(tmp_path, {"num_speakers": T.parse_num_speakers("3"), "whisper_model": "medium",
                            "audio_language": "pt"})
    finish_asr(first)
    finish_diar(first)
    own = {**META, "speakers": "3", "model": "medium", "language_requested": "pt"}
    redo = plan(tmp_path, {"num_speakers": T.parse_num_speakers("4")}, vtt=vtt_path, own=own)
    assert (redo["state"], redo["phase"], redo["replace"]) == ("pending", "diar", True)
    assert (redo["model"], redo["language"], redo["akey"]) == ("medium", "pt", first["akey"])
    no_token = {**own, "mode": "none", "diarized": False, "reason": "no_token", "speakers": "auto"}
    up = plan(tmp_path, vtt=vtt_path, own=no_token)                            # a token now, no option given
    assert up["replace"] is True and (up["model"], up["language"], up["akey"]) == ("medium", "pt", first["akey"])
    assert up["state"] == "cached" or up["phase"] == "diar"
    other = plan(tmp_path, {"whisper_model": "large-v3"}, vtt=vtt_path, own=own)   # what the call gives wins
    assert (other["model"], other["language"], other["phase"]) == ("large-v3", "pt", "asr")
    auto = plan(tmp_path, {"audio_language": "auto"}, vtt=vtt_path, own=own)
    assert (auto["model"], auto["language"], auto["phase"]) == ("medium", "auto", "asr")
    odd = plan(tmp_path, {"num_speakers": T.parse_num_speakers("4")}, vtt=vtt_path,
               own={**own, "model": "giant", "language_requested": "??"})   # a NOTE that makes no sense
    assert (odd["model"], odd["language"]) == ("large-v3-turbo", "auto")


def test_plan_redoing_ours_keeps_the_speaker_count_they_were_made_with(tmp_path):
    # only the model or the language changes: the count of the subtitles stays, with no question asked again
    vtt_path = tmp_path / "lesson.vtt"
    no_tok = {**STATUS, "token": False}
    single = {**META, "speakers": "1", "mode": "single", "diarized": True, "model": "large-v3-turbo",
              "language_requested": "auto"}
    for opts in ({"audio_language": "fr"}, {"whisper_model": "medium"}):
        for status in (no_tok, STATUS):
            p = plan(tmp_path, opts, status=status, vtt=vtt_path, own=single)
            assert (p["replace"], p["phase"], p["speakers"], p["mode"]) == (True, "asr", "1", "single")
            assert (p["needs_speakers"], p["speakers_given"], p["detail"]) == (False, False, None)
    three = {**single, "speakers": "3", "mode": "pyannote"}
    p = plan(tmp_path, {"whisper_model": "medium"}, vtt=vtt_path, own=three)
    assert (p["speakers"], p["mode"], p["needs_speakers"]) == ("3", "pyannote", False)
    rng = plan(tmp_path, {"whisper_model": "medium"}, vtt=vtt_path, own={**three, "speakers": "4-12"})
    assert (rng["speakers"], rng["needs_speakers"]) == ("4-12", False)
    told = plan(tmp_path, {"whisper_model": "medium", "num_speakers": T.parse_num_speakers("2")}, vtt=vtt_path,
                own=three)
    assert told["speakers"] == "2"                                             # what the call gives wins
    odd = plan(tmp_path, {"whisper_model": "medium"}, vtt=vtt_path, own={**three, "speakers": "many"})
    assert (odd["speakers"], odd["needs_speakers"]) == ("auto", True)        # a NOTE that makes no sense: asked
    # the count given without a token, a token added later: only the speakers, with that count
    first = plan(tmp_path, {"num_speakers": T.parse_num_speakers("3")}, status=no_tok)
    finish_asr(first)
    no_token = {**three, "mode": "none", "diarized": False, "reason": "no_token"}
    up = plan(tmp_path, vtt=vtt_path, own=no_token)
    assert (up["replace"], up["phase"], up["speakers"], up["mode"]) == (True, "diar", "3", "pyannote")
    assert (up["needs_speakers"], up["akey"]) == (False, first["akey"])


def test_view_and_estimate():
    p = {"state": "pending", "phase": "asr", "model": "large-v3-turbo", "device": "cpu", "vtt": None, "estimate_s": 9.0}
    v = T.view(p)
    assert v["state"] == "pending" and v["path"] is None and v["estimate_s"] == 9.0
    assert T.view({"state": "file", "vtt": Path("C:/x/a.vtt")}) == {**{k: None for k in v}, "state": "file", "path": "C:/x/a.vtt"}
    cpu = T.estimate_seconds(3600, "cpu", "large-v3-turbo", "asr", "pyannote")
    assert T.estimate_seconds(3600, "cpu", "large-v3", "asr", "pyannote") > cpu > T.estimate_seconds(3600, "cuda", "large-v3", "asr", "pyannote")
    # only the speakers again: on a CPU, about 40% of the whole (measured: 544 of 1482 s on a 9-min meeting)
    assert cpu / 3 < T.estimate_seconds(3600, "cpu", "large-v3-turbo", "diar", "pyannote") < cpu / 2
    assert T.estimate_seconds(3600, "cpu", "large-v3-turbo", "asr", "none") < cpu
    assert math.isclose(T.estimate_seconds(0, "cpu", "x", "asr", "single"), TRANSCRIBE_DEFAULTS["cost"]["cpu"]["startup_s"])


# --- make() with a stand-in for transcribe.py ---------------------------------------------------------------

class FakeDriver:
    """run_transcribe: writes asr.json and diar-<d8>.json as transcribe.py does, from ``diar`` and ``code``."""

    def __init__(self, diar=None, code=0, log="loading large-v3-turbo\ndone\n", segments=None):
        self.diar = diar if diar is not None else {"diarized": True, "turns": TURNS}
        self.code, self.log, self.calls = code, log, []
        self.segments = segments if segments is not None else SEGMENTS

    def __call__(self, cmd, log_path, env=None):
        args = cmd[3:]
        self.calls.append(args)
        Path(log_path).write_text(self.log, encoding="utf-8")
        if self.code:
            return self.code
        opt = {a: args[i + 1] for i, a in enumerate(args) if a.startswith("--") and i + 1 < len(args)}
        out = Path(opt["--asr-out"])
        if not out.exists():
            write_json(out, asr_doc(self.segments, model=opt["--model"], language_requested=opt["--language"]))
        if "--diar-out" in opt:
            write_json(opt["--diar-out"], {"complete": True, "key": opt["--diar-key"], "speakers": opt["--speakers"],
                                           "mode": "pyannote", "reason": None, "created": cache.iso_now(), **self.diar})
        return 0


@pytest.fixture
def video(tmp_path):
    v = tmp_path / "vids" / "lesson.mp4"
    v.parent.mkdir()
    v.write_bytes(b"video")
    return v


def make(tmp_path, video, monkeypatch, driver, p=None, **kw):
    monkeypatch.setitem(cache.STAGE_OVERRIDES, "run_transcribe", driver)
    p = p or plan(tmp_path, {"num_speakers": T.parse_num_speakers("2")})
    return T.make(p=p, python="C:/env/python.exe", script="transcribe.py", video=video, video_dir=tmp_path / "cache",
                  duration_s=10.0, nltk_data="C:/env/nltk_data", vid="v1", **kw)


def test_make_transcribes_writes_next_to_the_video_and_reuses(tmp_path, video, monkeypatch):
    drv = FakeDriver()
    res = make(tmp_path, video, monkeypatch, drv)
    assert res["state"] == "made" and res["vtt"] == video.with_name("lesson.vtt") and res["sidecar"].endswith("/vids/lesson.vtt")
    assert (res["language"], res["speakers_found"], res["diarized"], res["mode"], res["n_cues"]) == ("en", 2, True, "pyannote", 4)
    args = drv.calls[0]
    assert args[0] == str(video) and args[args.index("--speakers") + 1] == "2"
    assert args[args.index("--min-speakers") + 1] == "2" and args[args.index("--max-speakers") + 1] == "2"
    assert args[-1] == "--watch-stdin"
    sdir = Path(res["sdir"])
    assert read_json(sdir / "stage.json")["status"] == "complete" and read_json(sdir / "stage.json")["language"] == "en"
    assert res["cache_vtt"].read_bytes() == res["vtt"].read_bytes()
    doc = vtt.parse_vtt_bytes(res["vtt"].read_bytes())
    assert doc["vtt"]["style"] == "whisperx" and len(doc["speakers"]) == 2
    # the same plan again: from the cache, no driver
    drv2 = FakeDriver()
    p = plan(tmp_path, {"num_speakers": T.parse_num_speakers("2")})
    assert p["state"] == "cached"
    res2 = make(tmp_path, video, monkeypatch, drv2, p=p)
    assert drv2.calls == [] and res2["state"] == "cached" and res2["sidecar"] is None
    assert any("appeared next to the video" in w for w in res2["warnings"])      # the sidecar is already there
    assert res2["vtt"] == res2["cache_vtt"]


class MlxDriver(FakeDriver):
    """transcribe.py on a Mac's GPU: asr.json says which engine ran, its version, the chip and where the words
    were aligned."""

    def __call__(self, cmd, log_path, env=None):
        code = super().__call__(cmd, log_path, env)
        out = Path(cmd[cmd.index("--asr-out") + 1])
        doc = read_json(out)
        doc.update(device="mlx", compute_type="float16", engine="mlx-whisper", engine_version="0.4.3",
                   gpu="Apple M4 Pro", align_device="mps")
        write_json(out, doc)
        return code


def test_make_on_the_apple_gpu_says_so(tmp_path, video, monkeypatch):
    """stage.json keeps the engine, its version, the chip and the alignment's device; the NOTE names MLX Whisper,
    also when the subtitles are rendered again from the cache. A transcript made elsewhere has none of it."""
    p = plan(tmp_path, {"num_speakers": T.parse_num_speakers("2")}, status={**STATUS, "device": "mlx"})
    res = make(tmp_path, video, monkeypatch, MlxDriver(), p=p)
    stage = read_json(Path(res["sdir"]) / "stage.json")
    assert ({k: stage.get(k) for k in ("device", "compute_type", "engine", "engine_version", "gpu", "align_device")}
            == {"device": "mlx", "compute_type": "float16", "engine": "mlx-whisper", "engine_version": "0.4.3",
                "gpu": "Apple M4 Pro", "align_device": "mps"})
    assert "(WhisperX 3.8.6 with MLX Whisper 0.4.3 on the Apple GPU, large-v3-turbo, language en," in \
        res["vtt"].read_text(encoding="utf-8")
    assert T.read_note(res["vtt"])["mlx_whisper"] == "0.4.3"
    first = res["vtt"].read_bytes()
    res["vtt"].unlink()
    res["cache_vtt"].unlink()                                       # rendered again from asr.json and diar.json
    again = make(tmp_path, video, monkeypatch, FakeDriver(), p=plan(tmp_path, {"num_speakers": T.parse_num_speakers("2")}))
    assert (again["state"], again["device"]) == ("cached", "mlx")
    assert again["vtt"].read_bytes() == first == again["cache_vtt"].read_bytes()
    other = tmp_path / "elsewhere"
    other.mkdir()
    cpu = make(other, video, monkeypatch, FakeDriver(), p=plan(other, {"num_speakers": T.parse_num_speakers("2")}))
    assert "mlx_whisper" not in T.read_note(cpu["cache_vtt"]) and "MLX" not in cpu["cache_vtt"].read_text(encoding="utf-8")
    assert "engine" not in read_json(Path(cpu["sdir"]) / "stage.json")


class MlxRefusedDriver(FakeDriver):
    """transcribe.py on a Mac where Whisper did not run with MLX: faster-whisper on the CPU, the reason in
    asr.json's warnings."""

    def __call__(self, cmd, log_path, env=None):
        code = super().__call__(cmd, log_path, env)
        out = Path(cmd[cmd.index("--asr-out") + 1])
        doc = read_json(out)
        doc.update(device="cpu", compute_type="int8", align_device="mps",
                   warnings=["transcribed on the CPU, not on the Apple GPU: Whisper did not run with MLX "
                             "(RuntimeError: MLX does not see the Metal GPU)"])
        write_json(out, doc)
        return code


def test_make_says_where_whisper_ran_when_mlx_did_not(tmp_path, video, monkeypatch):
    """The plan said MLX (the status' device); Whisper ran on the CPU: the result says cpu, with the warning,
    and the NOTE does not name MLX Whisper. Rendered again later, the same."""
    p = plan(tmp_path, {"num_speakers": T.parse_num_speakers("2")}, status={**STATUS, "device": "mlx"})
    assert p["device"] == "mlx"
    res = make(tmp_path, video, monkeypatch, MlxRefusedDriver(), p=p)
    assert (res["state"], res["device"]) == ("made", "cpu")
    assert "Whisper did not run with MLX (RuntimeError: MLX does not see the Metal GPU)" in " ".join(res["warnings"])
    assert "mlx_whisper" not in T.read_note(res["vtt"]) and "MLX" not in res["vtt"].read_text(encoding="utf-8")
    assert read_json(Path(res["sdir"]) / "stage.json")["device"] == "cpu"
    p = plan(tmp_path, {"num_speakers": T.parse_num_speakers("2")}, status={**STATUS, "device": "mlx"})
    assert (p["state"], p["device"]) == ("cached", "cpu")          # the estimate says so too, as stage.json does
    assert plan(tmp_path, status={**STATUS, "device": "mlx"})["device"] == "cpu"     # kept: no count given
    again = make(tmp_path, video, monkeypatch, FakeDriver(), p=p)
    assert (again["state"], again["device"]) == ("cached", "cpu")
    assert any("Whisper did not run with MLX" in w for w in again["warnings"])


class MpsRefusedDriver(MlxDriver):
    """transcribe.py on a Mac whose GPU answered the alignment unlike the CPU: asr.json's mps_refused (the
    speakers then run on the CPU)."""

    def __call__(self, cmd, log_path, env=None):
        code = super().__call__(cmd, log_path, env)
        out = Path(cmd[cmd.index("--asr-out") + 1])
        write_json(out, {**read_json(out), "align_device": "cpu", "mps_refused": True})
        return code


def test_the_estimate_of_the_speakers_again_on_a_mac_whose_gpu_failed_the_alignment(tmp_path, video, monkeypatch):
    """Only the speakers again, on a video whose alignment found the Apple GPU failing (stage.json keeps
    mps_refused from asr.json): transcribe.py separates them on the CPU, and the plan estimates them there."""
    monkeypatch.setattr(T, "MAC", True)
    mac = {**STATUS, "device": "mlx"}
    first = plan(tmp_path, {"num_speakers": T.parse_num_speakers("2")}, status=mac)
    res = make(tmp_path, video, monkeypatch, MpsRefusedDriver(), p=first)
    assert read_json(Path(res["sdir"]) / "stage.json")["mps_refused"] is True
    again = plan(tmp_path, {"num_speakers": T.parse_num_speakers("3")}, status=mac)
    assert (again["state"], again["phase"], again["device"]) == ("pending", "diar", "cpu")
    other = tmp_path / "elsewhere"
    other.mkdir()
    make(other, video, monkeypatch, MlxDriver(), p=plan(other, {"num_speakers": T.parse_num_speakers("2")}, status=mac))
    assert plan(other, {"num_speakers": T.parse_num_speakers("3")}, status=mac)["device"] == "mlx"   # MPS, there
    assert T.estimate_seconds(3600, "cpu", "large-v3-turbo", "diar", "pyannote") > \
        10 * T.estimate_seconds(3600, "mlx", "large-v3-turbo", "diar", "pyannote")
    res = make(tmp_path, video, monkeypatch, FakeDriver(), p=again)              # only the speakers: asr.json stays
    assert (res["state"], res["device"]) == ("made", "mlx")                    # where Whisper ran, as stage.json says
    monkeypatch.setattr(T, "MAC", False)          # the cache on a PC with CUDA: no MPS there, its speakers on CUDA
    pc = plan(tmp_path, {"num_speakers": T.parse_num_speakers("4")}, status={**STATUS, "device": "cuda",
                                                                             "backend": "cu128"})
    assert (pc["state"], pc["phase"], pc["device"]) == ("pending", "diar", "cuda")


def test_the_plans_device_comes_from_the_transcript_where_there_is_one(tmp_path):
    """A transcript whose words were timed on the CPU for another cause (no MPS refusal): the speakers again run
    where the status says (MPS, on a Mac); and a transcript whose stage.json does not say where it ran (made
    before MLX) counts as made where the status runs Whisper."""
    mac = {**STATUS, "device": "mlx"}
    first = plan(tmp_path, {"num_speakers": T.parse_num_speakers("2")}, status=mac)
    sdir = Path(first["sdir"])
    sdir.mkdir(parents=True)
    write_json(sdir / "asr.json", asr_doc(SEGMENTS))
    cache.write_stage_json(sdir, T.STAGE, first["akey"], language="en", device="mlx", align_device="cpu")
    again = plan(tmp_path, {"num_speakers": T.parse_num_speakers("3")}, status=mac)
    assert (again["state"], again["phase"], again["device"]) == ("pending", "diar", "mlx")
    finish_diar(first)
    assert plan(tmp_path, {"num_speakers": T.parse_num_speakers("2")}, status=STATUS)["device"] == "mlx"
    cache.write_stage_json(sdir, T.STAGE, first["akey"], language="en")                    # where: not said
    for status in (mac, STATUS):
        p = plan(tmp_path, {"num_speakers": T.parse_num_speakers("2")}, status=status)
        assert (p["state"], p["device"]) == ("cached", status["device"])


def test_make_without_access_gives_subtitles_without_speakers(tmp_path, video, monkeypatch):
    res = make(tmp_path, video, monkeypatch, FakeDriver(diar={"diarized": False, "reason": "no_access", "turns": []}))
    assert (res["diarized"], res["mode"], res["reason"]) == (False, "none", "no_access")
    assert any("has no access to pyannote/speaker-diarization-community-1" in w for w in res["warnings"])
    text = res["vtt"].read_text(encoding="utf-8")
    assert "SPEAKER_" not in text.split("NOTE")[1].split("\n\n", 1)[1] and T.read_note(res["vtt"])["reason"] == "no_access"


def test_make_retries_a_failed_diarization_when_the_count_is_given_again(tmp_path, video, monkeypatch):
    # pyannote failed for a passing cause (a proxy down, out of memory): subtitles without speakers. Once the cause
    # is fixed, the same num_speakers redoes only the speakers; a call without a count uses what is there
    failed = {"diarized": False, "reason": "error: ProxyError: HTTPSConnectionPool(host='huggingface.co')", "turns": []}
    res = make(tmp_path, video, monkeypatch, FakeDriver(diar=failed))
    assert (res["state"], res["diarized"], res["mode"]) == ("made", False, "none")
    assert any("the diarization failed (error: ProxyError" in w and "call again with num_speakers" in w
               for w in res["warnings"])
    side, sdir = video.with_name("lesson.vtt"), Path(res["sdir"])
    own = T.own_sidecar(side, tmp_path / "cache")
    asr_stage = (sdir / "stage.json").read_bytes()
    assert plan(tmp_path, vtt=side, own=own)["state"] == "file"               # no count: the subtitles as they are
    assert plan(tmp_path)["state"] == "cached"                                  # nor without them: no question
    p = plan(tmp_path, {"num_speakers": T.parse_num_speakers("2")}, vtt=side, own=own)
    assert (p["state"], p["phase"], p["replace"]) == ("pending", "diar", True)  # the same count: tried again
    drv = FakeDriver()
    res2 = make(tmp_path, video, monkeypatch, drv, p=p)
    assert len(drv.calls) == 1 and "--diar-out" in drv.calls[0]
    assert (res2["state"], res2["diarized"], res2["mode"], res2["speakers_found"]) == ("made", True, "pyannote", 2)
    assert not any("speakers not separated" in w for w in res2["warnings"])
    assert (sdir / "stage.json").read_bytes() == asr_stage                      # the speech was not redone
    assert res2["sidecar"].endswith("/vids/lesson.vtt") and len(vtt.parse_vtt_bytes(side.read_bytes())["speakers"]) == 2


def test_make_another_language_keeps_the_single_speaker_without_a_token(tmp_path, video, monkeypatch):
    # a lecture transcribed with one speaker and no token, redone in another language: still SPEAKER_00, no warning
    no_tok = {**STATUS, "token": False}
    res = make(tmp_path, video, monkeypatch, FakeDriver(),
               p=plan(tmp_path, {"num_speakers": T.parse_num_speakers("1")}, status=no_tok))
    side = video.with_name("lesson.vtt")
    own = T.own_sidecar(side, tmp_path / "cache")
    assert res["mode"] == "single" and own["speakers"] == "1"
    p = plan(tmp_path, {"audio_language": "fr"}, status=no_tok, vtt=side, own=own)
    res2 = make(tmp_path, video, monkeypatch, FakeDriver(), p=p)
    assert (res2["state"], res2["mode"]) == ("made", "single")
    assert not any("speakers not separated" in w for w in res2["warnings"])
    assert [s["name"] for s in vtt.parse_vtt_bytes(side.read_bytes())["speakers"]] == ["SPEAKER_00"]
    assert (T.read_note(side)["speakers"], T.read_note(side)["language_requested"]) == ("1", "fr")


def test_make_single_and_no_token(tmp_path, video, monkeypatch):
    drv = FakeDriver()
    res = make(tmp_path, video, monkeypatch, drv, p=plan(tmp_path, {"num_speakers": T.parse_num_speakers("1")}))
    assert "--diar-out" not in drv.calls[0] and res["speakers_found"] == 1
    assert {s["name"] for s in vtt.parse_vtt_bytes(res["vtt"].read_bytes())["speakers"]} == {"SPEAKER_00"}
    video.with_name("lesson.vtt").unlink()
    p = plan(tmp_path, status={**STATUS, "token": False})
    drv2 = FakeDriver()
    res = make(tmp_path, video, monkeypatch, drv2, p=p)
    assert drv2.calls == [] and res["reason"] == "no_token" and any("no Hugging Face token" in w for w in res["warnings"])


@pytest.mark.parametrize("code, needle", [
    (3, "the WhisperX environment does not load"), (5, "out of memory"), (1, "transcribe.py exited with 1"),
    (130, "interrupted"),
])
def test_make_driver_failures(tmp_path, video, monkeypatch, code, needle):
    with pytest.raises(T.TranscriptError) as exc:
        make(tmp_path, video, monkeypatch, FakeDriver(code=code, log="line 1\nModuleNotFoundError: No module named 'x'\n"))
    assert needle in str(exc.value) and "No module named 'x'" in str(exc.value)
    assert not video.with_name("lesson.vtt").exists()


def faulthandler_dumps(code, part) -> bool:
    """Whether faulthandler writes its dump at such an end: its signals (SIGTRAP is not one), Windows' exceptions
    (a fail-fast skips every handler) and abort()'s exit 3 (CrashingDriver's exit 3 with a part)."""
    if common.WINDOWS and code == 3:
        return part is not None
    if code & 0xFFFFFFFF == 0xC0000409 or (hasattr(signal, "SIGTRAP") and code == -int(signal.SIGTRAP)):
        return False
    return common.crash_name(code) is not None


class CrashingDriver(FakeDriver):
    """transcribe.py that crashes, as a crash in the GPU's own code ends it: killed by a signal (a negative return
    code; on Windows an NTSTATUS, or abort()'s exit 3), with partial/gpu.json naming the part that was on a GPU
    then, and faulthandler's dump at the end of its part of the log (``dump``: its first line), which takes every
    run, as the real runner's. ``crashes``: (code, part) of the first runs (part None: no file), or (code, part,
    dumped) to say whether the dump is written (else faulthandler_dumps), then it succeeds, keeping in asr.json what
    each --after-crash says, as transcribe.py does (``refuse``: mps_refused after the Apple GPU's; ``amend``: also
    in a crashing run, when asr.json is complete, as transcribe.py does before the speakers); ``stale``: whether a
    file was there when a run started."""

    def __init__(self, crashes, dump="Fatal Python error: Aborted", refuse=True, amend=False, **kw):
        super().__init__(**kw)
        self.crashes, self.stale, self.dump, self.refuse, self.amend = list(crashes), [], dump, refuse, amend

    def __call__(self, cmd, log_path, env=None):
        mark = Path(cmd[cmd.index("--work") + 1]) / "partial" / "gpu.json"
        self.stale.append(mark.exists())
        if not self.crashes:
            code = super().__call__(cmd, log_path, env)
            self.keep(cmd[3:])
            return code
        code, part, *dumped = self.crashes.pop(0)
        self.calls.append(cmd[3:])
        if self.amend and "--after-crash" in cmd and (Path(cmd[cmd.index("--asr-out") + 1])).is_file():
            self.keep(cmd[3:])
        text = f"run {len(self.calls)}\nblock 1/1\n{abs(code)}: failed assertion in the GPU's code\n"
        if self.dump and (dumped[0] if dumped else faulthandler_dumps(code, part)):   # faulthandler's
            text += f"{self.dump}\n\nCurrent thread 0x7f (most recent call first):\n  File \"x.py\", line 9\n"
        with open(log_path, "a", encoding="utf-8") as log:                         # the log keeps every run
            log.write(text)
        if part:
            mark.parent.mkdir(parents=True, exist_ok=True)
            write_json(mark, {"part": part[0], "device": part[1]})
        return code

    def keep(self, args):
        out = Path(args[args.index("--asr-out") + 1])
        doc = read_json(out)
        for spec in (args[i + 1] for i, a in enumerate(args) if a == "--after-crash"):
            part, device, crash = spec.split(":", 2)
            said = CRASH_WARNING.format(crash=crash, what=GPU_PART_LABELS[part], where=GPU_LABELS.get(device, device))
            if said not in doc.setdefault("warnings", []):
                doc["warnings"].append(said)
            if self.refuse and part == "torch" and device == "mps":
                doc["mps_refused"] = True
        write_json(out, doc)


ABRT, SEGV, ILL = -int(signal.SIGABRT), -int(signal.SIGSEGV), -int(signal.SIGILL)
MPS_CRASH = ("transcribe.py crashed (SIGABRT) with the alignment or the speakers on the Apple GPU (MPS): run again on "
             "the CPU")


@pytest.fixture
def posix(monkeypatch):
    """The POSIX rules of a child's end (a signal: a negative code), on any system, on a Mac (MAC: a part can run
    on its GPU, so a crash's error names VA_TRANSCRIBE_DEVICE); no VA_TRANSCRIBE_DEVICE."""
    monkeypatch.setattr(common, "WINDOWS", False)
    monkeypatch.setattr(T, "MAC", True)
    monkeypatch.delenv("VA_TRANSCRIBE_DEVICE", raising=False)


@pytest.mark.parametrize("crashes, runs, said", [
    ([(ABRT, ("torch", "mps"))], [[], ["--after-crash", "torch:mps:SIGABRT"]], [MPS_CRASH]),
    ([(SEGV, ("whisper", "mlx"))], [[], ["--after-crash", "whisper:mlx:SIGSEGV"]],
     ["transcribe.py crashed (SIGSEGV) with Whisper on the Apple GPU (MLX): run again on the CPU"]),
    ([(ABRT, ("torch", "mps")), (ILL, ("whisper", "mlx"))],
     [[], ["--after-crash", "torch:mps:SIGABRT"],
      ["--after-crash", "torch:mps:SIGABRT", "--after-crash", "whisper:mlx:SIGILL"]],
     [MPS_CRASH, "transcribe.py crashed (SIGILL) with Whisper on the Apple GPU (MLX): run again on the CPU"]),
])
def test_make_runs_a_part_that_crashed_on_the_gpu_again_on_the_cpu(tmp_path, video, monkeypatch, posix, crashes, runs,
                                                                   said):
    """A crash in the GPU's own code (Metal's, MPS's, a driver's) kills transcribe.py with a signal, past every
    except: the video runs again with --after-crash, which puts the part its partial/gpu.json names on the CPU
    (Whisper: every part; the alignment or the speakers: Whisper staying on its GPU), and the warnings say so,
    once, though asr.json keeps them too."""
    drv, told = CrashingDriver(crashes), []
    res = make(tmp_path, video, monkeypatch, drv, log=told.append)
    assert (res["state"], res["n_cues"]) == ("made", 4)
    assert [args[args.index("--watch-stdin") + 1:] for args in drv.calls] == runs
    assert [w for w in res["warnings"] if "crashed" in w] == said == told
    assert read_json(Path(res["sdir"]) / "asr.json")["warnings"] == said
    assert not any(drv.stale)                                      # each run starts without a file of the one before
    again = make(tmp_path, video, monkeypatch, FakeDriver())
    assert again["state"] == "cached" and [w for w in again["warnings"] if "crashed" in w] == said   # asr.json's


@pytest.mark.parametrize("crashes, calls, needle", [
    ([(ABRT, None)], 1, "transcribe.py crashed (SIGABRT) (VA_TRANSCRIBE_DEVICE=cpu runs every part on the CPU): "),
    ([(ABRT, ("torch", "mps")), (ABRT, ("torch", "mps"))], 2,
     f"{MPS_CRASH}, where transcribe.py crashed (SIGABRT) (VA_TRANSCRIBE_DEVICE=cpu runs every part on the CPU): "),
    ([(SEGV, ("whisper", "cuda")), (SEGV, ("whisper", "cuda"))], 2,
     "transcribe.py crashed (SIGSEGV) with Whisper on the NVIDIA GPU (CUDA): run again on the CPU, where "
     "transcribe.py crashed (SIGSEGV): "),
    ([(-int(signal.SIGTERM), ("whisper", "mlx"))], 1, "transcribe.py was stopped from outside (SIGTERM): "),
    ([(ABRT, ("torch", "mps")), (5, None)], 2, f"{MPS_CRASH}, where out of memory even with the smallest batch"),
    ([(ABRT, ("other", "mps"))], 1, "transcribe.py crashed (SIGABRT) (VA_TRANSCRIBE_DEVICE=cpu runs every part on "),
    ([(3, ("whisper", "mlx"))], 1, "the WhisperX environment does not load"),         # POSIX: abort() is SIGABRT
    ([(3, None, True)], 1, "the WhisperX environment does not load"),
])
def test_make_after_a_crash_elsewhere_or_again(tmp_path, video, monkeypatch, posix, crashes, calls, needle):
    """A crash outside the GPU (no partial/gpu.json), or again in a part already on the CPU, ends the video, as
    a process stopped from outside does: the error names the crashes before (they explain why a part was on the
    CPU), the end, and the variable that keeps every part on the CPU, unless Whisper already was; no run again.
    The end of the log is what came before faulthandler's dump."""
    drv = CrashingDriver(crashes * 2)
    with pytest.raises(T.TranscriptError) as exc:
        make(tmp_path, video, monkeypatch, drv)
    assert len(drv.calls) == calls and needle in str(exc.value)
    assert str(exc.value).endswith("failed assertion in the GPU's code") and not video.with_name("lesson.vtt").exists()


def test_make_runs_again_after_each_crash_signal(tmp_path, video, monkeypatch, posix):
    """Every signal of a process's own crash (CRASH_SIGNALS) that this system has: the part on the GPU again, on
    the CPU (SIGFPE: a division by zero in a kernel; SIGBUS, SIGTRAP: Apple's)."""
    names = [n for n in ("SIGABRT", "SIGSEGV", "SIGBUS", "SIGILL", "SIGFPE", "SIGTRAP") if hasattr(signal, n)]
    for name in names:
        shutil.rmtree(tmp_path / "cache", ignore_errors=True)
        video.with_name("lesson.vtt").unlink(missing_ok=True)
        drv = CrashingDriver([(-int(getattr(signal, name)), ("whisper", "cuda"))])
        res = make(tmp_path, video, monkeypatch, drv)
        assert [args[args.index("--watch-stdin") + 1:] for args in drv.calls] == \
            [[], ["--after-crash", f"whisper:cuda:{name}"]]
        said = f"transcribe.py crashed ({name}) with Whisper on the NVIDIA GPU (CUDA): run again on the CPU"
        assert said in res["warnings"]


def test_make_names_no_variable_already_set(tmp_path, video, monkeypatch, posix):
    monkeypatch.setenv("VA_TRANSCRIBE_DEVICE", " CPU ")
    with pytest.raises(T.TranscriptError) as exc:
        make(tmp_path, video, monkeypatch, CrashingDriver([(ABRT, None)]))
    said = str(exc.value)
    assert "transcribe.py crashed (SIGABRT): block 1/1" in said and "VA_TRANSCRIBE_DEVICE" not in said


@pytest.mark.parametrize("mac, status, hint", [
    (False, STATUS, False),                                          # Linux or Windows on the CPU: nothing to move
    (False, {**STATUS, "backend": "cu128"}, True),                   # a CUDA build, the GPU unseen by nvidia-smi
    (False, {**STATUS, "device": "cuda", "backend": "cu128"}, True),
    (True, STATUS, True),                                            # a Mac whose MLX does not run: MPS still can
    (True, {**STATUS, "device": "mlx"}, True),
], ids=["cpu-only", "cuda-build", "cuda", "mac-cpu", "mac-mlx"])
def test_make_names_the_variable_only_where_a_gpu_can_take_part(tmp_path, video, monkeypatch, posix, mac, status,
                                                                hint):
    """A crash outside the GPU's parts ends the video; the error names VA_TRANSCRIBE_DEVICE=cpu only where a part
    could have run on a GPU (the setup's rule for its proof): elsewhere the variable changes nothing."""
    monkeypatch.setattr(T, "MAC", mac)
    p = plan(tmp_path, {"num_speakers": T.parse_num_speakers("2")}, status=status)
    assert p["gpu_able"] is hint
    with pytest.raises(T.TranscriptError) as exc:
        make(tmp_path, video, monkeypatch, CrashingDriver([(ILL, None)]), p=p)
    assert str(exc.value).startswith("transcribe.py crashed (SIGILL)" + (
        " (VA_TRANSCRIBE_DEVICE=cpu runs every part on the CPU): " if hint else ": "))


WIN_AV = 0xC0000005


@pytest.mark.parametrize("crashes, runs, said", [
    ([(WIN_AV, ("whisper", "cuda"))], [[], ["--after-crash", "whisper:cuda:0xC0000005, access violation"]],
     ["transcribe.py crashed (0xC0000005, access violation) with Whisper on the NVIDIA GPU (CUDA): run again on the "
      "CPU"]),
    ([(3, ("torch", "cuda"))], [[], ["--after-crash", "torch:cuda:exit 3, an abort"]],
     ["transcribe.py crashed (exit 3, an abort) with the alignment or the speakers on the NVIDIA GPU (CUDA): run "
      "again on the CPU"]),
])
def test_make_after_a_crash_on_windows(tmp_path, video, monkeypatch, crashes, runs, said):
    """Windows: a crash is the NTSTATUS of an exception, or abort()'s exit 3 while partial/gpu.json names a part
    (transcribe.py's own exit 3, an environment that does not load, comes before any part runs)."""
    monkeypatch.setattr(common, "WINDOWS", True)
    drv = CrashingDriver(crashes, dump="Windows fatal exception: access violation")
    res = make(tmp_path, video, monkeypatch, drv)
    assert [args[args.index("--watch-stdin") + 1:] for args in drv.calls] == runs
    assert [w for w in res["warnings"] if "crashed" in w] == said


@pytest.mark.parametrize("crashes, calls, needle", [
    ([(3, None)], 1, "the WhisperX environment does not load: run /video-analysis setup (step 6 repairs it): "),
    ([(0xC0000409, None)], 1, "transcribe.py crashed (0xC0000409, fail-fast, as abort() can end) "
                              "(VA_TRANSCRIBE_DEVICE=cpu runs every part on the CPU): "),
    ([(3, None, True)], 1, "transcribe.py crashed (exit 3, an abort) (VA_TRANSCRIBE_DEVICE=cpu runs every part on "
                           "the CPU): block 1/1 | 3: failed assertion in the GPU's code"),     # outside the GPU parts
    ([(WIN_AV, ("whisper", "mlx")), (WIN_AV, None)], 2,
     "run again on the CPU, where transcribe.py crashed (0xC0000005, access violation): block 1/1"),
])
def test_make_after_a_crash_on_windows_that_ends_the_video(tmp_path, video, monkeypatch, crashes, calls, needle):
    monkeypatch.setattr(common, "WINDOWS", True)
    monkeypatch.setattr(T, "MAC", False)
    monkeypatch.delenv("VA_TRANSCRIBE_DEVICE", raising=False)
    drv = CrashingDriver(crashes * 2, dump="Windows fatal exception: access violation")
    cuda = {**STATUS, "device": "cuda", "backend": "cu128"}                      # an NVIDIA GPU
    with pytest.raises(T.TranscriptError) as exc:
        make(tmp_path, video, monkeypatch, drv, p=plan(tmp_path, {"num_speakers": T.parse_num_speakers("2")},
                                                       status=cuda))
    assert len(drv.calls) == calls and needle in str(exc.value) and "x.py" not in str(exc.value)


def test_make_records_a_crash_of_the_speakers_on_the_apple_gpu(tmp_path, video, monkeypatch, posix):
    """Speakers redone for another count, and MPS crashes under them: transcribe.py keeps the warning and the
    refusal in asr.json, and make() its stage.json, which the plan reads: every later count runs on the CPU."""
    mac = {**STATUS, "device": "mlx", "default_model": "large-v3-turbo"}
    first = make(tmp_path, video, monkeypatch, FakeDriver(), p=plan(tmp_path, status=mac))
    sdir = Path(first["sdir"])
    assert "mps_refused" not in read_json(sdir / "stage.json")
    p = plan(tmp_path, {"num_speakers": T.parse_num_speakers("3")}, status=mac)
    assert (p["state"], p["phase"], p["device"]) == ("pending", "diar", "mlx")
    drv, told = CrashingDriver([(ABRT, ("torch", "mps"))]), []
    res = make(tmp_path, video, monkeypatch, drv, p=p, log=told.append)
    assert [args[args.index("--watch-stdin") + 1:] for args in drv.calls] == \
        [[], ["--after-crash", "torch:mps:SIGABRT"]]
    assert told == [MPS_CRASH] and [w for w in res["warnings"] if "crashed" in w] == [MPS_CRASH]
    stage = read_json(sdir / "stage.json")
    assert stage["mps_refused"] is True and stage["device"] == first["device"]
    p4 = plan(tmp_path, {"num_speakers": T.parse_num_speakers("4")}, status=mac)
    assert (p4["state"], p4["phase"], p4["device"]) == ("pending", "diar", "cpu")


def test_make_records_a_crash_of_the_speakers_whose_cpu_run_fails(tmp_path, video, monkeypatch, posix):
    """MPS crashes under the speakers, and their run on the CPU fails in turn (out of memory, stopped): asr.json
    has the refusal already, and stage.json takes it before the error, so the plan of every later count says the
    CPU, where transcribe.py runs them."""
    mac = {**STATUS, "device": "mlx", "default_model": "large-v3-turbo"}
    first = make(tmp_path, video, monkeypatch, FakeDriver(), p=plan(tmp_path, status=mac))
    p = plan(tmp_path, {"num_speakers": T.parse_num_speakers("3")}, status=mac)
    drv = CrashingDriver([(ABRT, ("torch", "mps")), (5, None)], amend=True)
    with pytest.raises(T.TranscriptError) as exc:
        make(tmp_path, video, monkeypatch, drv, p=p)
    assert str(exc.value).startswith(f"{MPS_CRASH}, where out of memory")
    stage = read_json(Path(first["sdir"]) / "stage.json")
    assert stage["mps_refused"] is True and stage["device"] == first["device"]
    p4 = plan(tmp_path, {"num_speakers": T.parse_num_speakers("4")}, status=mac)
    assert (p4["state"], p4["phase"], p4["device"]) == ("pending", "diar", "cpu")


@pytest.mark.parametrize("windows, first, then", [
    *([(False, (ABRT, ("whisper", "mlx")), -int(signal.SIGTRAP))] if hasattr(signal, "SIGTRAP") else []),
    (True, (WIN_AV, ("whisper", "cuda")), 0xC0000409),
], ids=[*(["sigtrap"] if hasattr(signal, "SIGTRAP") else []), "fail-fast"])
def test_a_crash_without_a_dump_shows_its_own_runs_lines(tmp_path, video, monkeypatch, posix, windows, first, then):
    """transcribe.log keeps every run of the video. A crash that leaves no faulthandler dump (SIGTRAP, a Windows
    fail-fast) after one that did: the error ends with the lines of the run that crashed, not the earlier run's."""
    monkeypatch.setattr(common, "WINDOWS", windows)
    with pytest.raises(T.TranscriptError) as exc:
        make(tmp_path, video, monkeypatch, CrashingDriver([first, (then, None)]))
    said = str(exc.value)
    assert said.endswith(f"block 1/1 | {abs(then)}: failed assertion in the GPU's code")
    assert f"{abs(first[0])}: failed" not in said
    log = (Path(plan(tmp_path, {"num_speakers": T.parse_num_speakers("2")})["sdir"]) / "transcribe.log").read_text()
    assert "run 1\n" in log and "run 2\n" in log                       # the first run's lines stay in the log


def test_make_takes_no_crash_for_the_gpus_from_an_earlier_run(tmp_path, video, monkeypatch, posix):
    """partial/gpu.json left by an earlier run (a crash there, then the computer restarted): deleted before the run,
    so a crash elsewhere is not taken for the GPU's."""
    p = plan(tmp_path, {"num_speakers": T.parse_num_speakers("2")})
    left = Path(p["sdir"]) / "partial" / "gpu.json"
    left.parent.mkdir(parents=True)
    write_json(left, {"part": "whisper", "device": "mlx"})
    drv = CrashingDriver([(ABRT, None)])
    with pytest.raises(T.TranscriptError, match=r"crashed \(SIGABRT\)"):
        make(tmp_path, video, monkeypatch, drv, p=p)
    assert len(drv.calls) == 1 and drv.stale == [False]


def test_the_end_of_a_child_process(monkeypatch):
    monkeypatch.setattr(common, "WINDOWS", False)
    assert [T._exit_reason(c) for c in (0x1, 5, -1, 0xFFFFFFFF)] == [
        "transcribe.py exited with 1", T.DRIVER_EXIT[5], T.DRIVER_EXIT[-1], T.DRIVER_EXIT[-1]]
    assert T._exit_reason(-int(signal.SIGINT)) == "transcribe.py was stopped from outside (SIGINT)"
    assert T._exit_reason(-int(signal.SIGSEGV)) == "transcribe.py crashed (SIGSEGV)"
    if hasattr(signal, "SIGKILL"):     # POSIX: the system's kill when memory runs out, or a person's
        assert "short of memory" in T._exit_reason(-int(signal.SIGKILL))
    assert T._exit_reason(-250) == "transcribe.py was stopped from outside (signal 250)"
    assert T._exit_reason(WIN_AV) == "transcribe.py crashed (0xC0000005, access violation)"   # Windows' crash
    monkeypatch.setattr(common, "WINDOWS", True)
    assert [T._exit_reason(c) for c in (3, 0xFFFFFFFF)] == [T.DRIVER_EXIT[3], T.DRIVER_EXIT[-1]]


def test_make_video_without_audio(tmp_path, video, monkeypatch):
    drv = FakeDriver()
    res = make(tmp_path, video, monkeypatch, drv, has_audio=False)
    assert drv.calls == [] and res["n_cues"] == 0 and any("no audio track" in w for w in res["warnings"])
    assert res["device"] is None                                       # nothing ran, anywhere
    assert vtt.parse_vtt_bytes(res["vtt"].read_bytes())["cues"] == []


@pytest.mark.parametrize("written", [0, 100])
def test_make_on_a_full_disk_leaves_no_partial_subtitles(tmp_path, video, monkeypatch, written):
    # the video's drive fills up while the cache's has room: the run warns and uses the cache's subtitles, and
    # leaves no empty or cut lesson.vtt next to the video, which every later run would take for the person's file
    # (0 cues, or the end of the meeting missing) instead of the complete transcript in the cache
    full = FullFolder(monkeypatch, video.parent, written)
    res = make(tmp_path, video, monkeypatch, FakeDriver())
    assert res["state"] == "made" and res["sidecar"] is None and res["vtt"] == res["cache_vtt"] and res["n_cues"] == 4
    assert any("could not write the subtitles next to the video" in w and "No space left" in w for w in res["warnings"])
    assert os.listdir(video.parent) == ["lesson.mp4"] and not (tmp_path / "cache" / T.EXPORT_JSON).exists()
    full.on = False                                                          # room again: the next analysis
    assert discover.find_vtt(video) is None
    p = plan(tmp_path)
    assert p["state"] == "cached"
    drv = FakeDriver()
    res2 = make(tmp_path, video, monkeypatch, drv, p=p)
    assert drv.calls == [] and res2["sidecar"].endswith("/vids/lesson.vtt") and res2["vtt"].read_bytes() == res["vtt"].read_bytes()
    assert T.own_sidecar(res2["vtt"], tmp_path / "cache")["speakers"] == "2"   # the skill's: replaceable later


def test_make_keeps_the_gc_away_while_it_transcribes(tmp_path, video, monkeypatch):
    # hours on a CPU under .transcript.lock alone: a --gc run meanwhile, on a video last used 40 days ago (another
    # num_speakers now) or with --gc 0, leaves its checkpoints and its folder alone
    root = tmp_path / "home" / "cache"
    vdir = root / "lesson-1a2b3c4d"
    vdir.mkdir(parents=True)
    cache.touch_last_used(vdir)
    old = time.time() - 40 * 86400
    os.utime(vdir / "last_used", (old, old))
    gcs = []

    class GcMeanwhile(FakeDriver):
        def __call__(self, cmd, log_path, env=None):
            chunk = Path(log_path).parent / "partial" / "chunk_000.json"
            chunk.parent.mkdir()
            write_json(chunk, {"block": 0})
            gcs.extend(cache.gc_cache(root, days) for days in (30, 0))
            assert chunk.is_file()
            return super().__call__(cmd, log_path, env)

    monkeypatch.setitem(cache.STAGE_OVERRIDES, "run_transcribe", GcMeanwhile())
    p = T.plan(video=video, video_dir=vdir, video_key="lesson-1a2b3c4d", vid="v1", slug="lesson",
               opts={"num_speakers": T.parse_num_speakers("2")}, status=STATUS)
    res = T.make(p=p, python="C:/env/python.exe", script="transcribe.py", video=video, video_dir=vdir, duration_s=10.0)
    assert res["state"] == "made" and res["n_cues"] == 4 and (Path(res["sdir"]) / "asr.json").is_file()
    assert gcs[0]["removed"] == [] and gcs[0]["kept"] == 1                     # a transcription counts as use
    assert gcs[1]["removed"] == [] and gcs[1]["skipped"] == [{"key": vdir.name, "reason": "in use (active lock)"}]


def test_make_does_not_publish_when_its_lock_was_taken(tmp_path, video, monkeypatch):
    # hours of transcription, and the computer slept for more than 10 minutes: another prepare.py broke
    # .transcript.lock and holds its own. This one publishes nothing: no stage.json, no subtitles in the cache
    # or next to the video, and the other one's lock stays
    lock = tmp_path / "cache" / T.LOCK_NAME

    class TakenMeanwhile(FakeDriver):
        def __call__(self, cmd, log_path, env=None):
            code = super().__call__(cmd, log_path, env)
            write_json(lock, {"token": "other", "pid": 4242, "host": "other-machine"})
            return code

    with pytest.raises(cache.LockLost) as exc:
        make(tmp_path, video, monkeypatch, TakenMeanwhile())
    assert "taken by another process" in str(exc.value)
    sdir = Path(plan(tmp_path, {"num_speakers": T.parse_num_speakers("2")})["sdir"])
    assert (sdir / "asr.json").is_file() and not (sdir / "stage.json").exists() and not list(sdir.glob("*.vtt"))
    assert os.listdir(video.parent) == ["lesson.mp4"]
    assert read_json(lock)["token"] == "other"


# --- our subtitles of another rendering revision ------------------------------------------------------------

SAID = "If the grade is < 5 or the grade is > 9, tell R&D."


def made_by_revision(rev, tmp_path, video, monkeypatch, driver=None, p=None):
    """make() as the renderer of revision ``rev`` ran it: the NOTE says ``rev``, and the cue text is written as
    it was before ``&``, ``<`` and ``>`` were escaped."""
    with monkeypatch.context() as earlier:
        earlier.setitem(TRANSCRIBE_DEFAULTS, "render_version", rev)
        earlier.setattr(T, "_clean", lambda text: " ".join(text.replace("-->", "->").split()))
        return make(tmp_path, video, earlier, driver or FakeDriver(), p=p)


def plan_again(tmp_path, video, opts=None, status=None, video_key="lesson-1a2b3c4d"):
    """The plan of a later run, for the subtitles next to the video; no status, as in the usual repeat run."""
    side, vdir = video.with_name("lesson.vtt"), tmp_path / "cache"
    return T.plan(video=video, video_dir=vdir, video_key=video_key, vid="v1", slug="lesson", opts=opts or {},
                  status=status, vtt=side, own=T.own_sidecar(side, vdir))


def test_the_plan_to_render_again_says_where_whisper_ran(tmp_path, video, monkeypatch):
    """The plan that renders subtitles of another revision again (no status, nothing run) reports the device of
    the transcript, as stage.json says: the estimate's videos[].transcript.device."""
    first = made_by_revision("r0", tmp_path, video, monkeypatch, MlxDriver())
    p = plan_again(tmp_path, video)
    assert (p["state"], p["replace"]) == ("cached", True)
    assert p["device"] == read_json(Path(first["sdir"]) / "stage.json")["device"] == "mlx"


def test_our_subtitles_of_another_revision_are_rendered_again_from_the_cache(tmp_path, video, monkeypatch):
    """Subtitles this module wrote with another revision of its renderer (``r0`` here, which did not escape the
    text) and nobody edited: a later run renders them again from the transcript in the cache and replaces
    them, with the settings of their NOTE, without the status of the environment and without the driver."""
    first = made_by_revision("r0", tmp_path, video, monkeypatch,
                             FakeDriver(segments=[{"start": 1.0, "end": 4.0, "text": SAID}]))
    side, vdir = video.with_name("lesson.vtt"), tmp_path / "cache"
    own = T.own_sidecar(side, vdir)
    assert first["state"] == "made" and (own["render"], own["speakers"]) == ("r0", "2")
    assert [c["text"] for c in vtt.parse_vtt_bytes(side.read_bytes())["cues"]] == ["If the grade is 9, tell R&D."]
    assert T.needs_status(own, None, None, None) is False
    p = plan_again(tmp_path, video)
    assert (p["state"], p["replace"], p["speakers"], p["speakers_given"], p["mode"]) == ("cached", True, "2", False, "pyannote")
    assert (p["akey"], p["dkey"], p["needs_speakers"]) == (first["akey"], first["dkey"], False)
    drv = FakeDriver()
    res = make(tmp_path, video, monkeypatch, drv, p=p)
    assert drv.calls == [] and res["state"] == "cached" and res["vtt"] == side and res["warnings"] == []
    now = T.own_sidecar(side, vdir)
    kept = ("asr", "diar", "model", "language_requested", "speakers", "speakers_found", "mode", "diarized")
    assert now["render"] == TRANSCRIBE_DEFAULTS["render_version"] and [now[k] for k in kept] == [own[k] for k in kept]
    assert [c["text"] for c in vtt.parse_vtt_bytes(side.read_bytes())["cues"]] == [SAID]
    assert plan_again(tmp_path, video)["state"] == "file"                      # this revision's: a file like any other


def test_our_subtitles_of_another_revision_stay_when_the_cache_cannot_give_them_back(tmp_path, video, monkeypatch):
    first = made_by_revision("r0", tmp_path, video, monkeypatch)
    side, vdir = video.with_name("lesson.vtt"), tmp_path / "cache"
    old = side.read_bytes()
    assert plan_again(tmp_path, video)["state"] == "cached"
    assert plan_again(tmp_path, video, video_key="lesson-99999999")["state"] == "file"   # not this video's transcript
    # a call with other settings redoes them as before; with the settings they have, only the rendering
    other = plan_again(tmp_path, video, {"num_speakers": T.parse_num_speakers("3")}, STATUS)
    assert (other["state"], other["phase"], other["replace"]) == ("pending", "diar", True)
    same = plan_again(tmp_path, video, {"num_speakers": T.parse_num_speakers("2")}, STATUS)
    assert (same["state"], same["replace"], same["speakers"], same["speakers_given"]) == ("cached", True, "2", False)
    # edited by the person: theirs, whatever the revision
    side.write_bytes(old.replace("All good?".encode("utf-8"), "All fine?".encode("utf-8")))
    assert side.read_bytes() != old and plan_again(tmp_path, video)["state"] == "file"
    side.write_bytes(old)
    # a damaged transcript in the cache must not cost subtitles that work
    asr = Path(first["sdir"]) / "asr.json"
    good = asr.read_bytes()
    asr.write_bytes(good[:40])
    assert plan_again(tmp_path, video)["state"] == "file"
    asr.write_bytes(good)
    assert plan_again(tmp_path, video)["state"] == "cached"
    # the cache removed (--gc): nothing to render them from
    shutil.rmtree(vdir)
    assert plan_again(tmp_path, video)["state"] == "file" and side.read_bytes() == old


@pytest.mark.parametrize("diar, token, again", [
    (None, False, True),                                                               # no token: no labels then, none now
    ({"diarized": False, "reason": "error: MemoryError", "turns": []}, True, True),    # pyannote failed: no new pass
    ({"diarized": False, "reason": "no_access", "turns": []}, True, False),            # it would run pyannote again
], ids=["no-token", "failed", "no-access"])
def test_rendering_again_keeps_how_the_speakers_came_out_and_runs_nothing(tmp_path, video, monkeypatch, diar, token, again):
    status = {**STATUS, "token": token}
    opts = {"num_speakers": T.parse_num_speakers("2")} if token else {}
    made_by_revision("r0", tmp_path, video, monkeypatch, FakeDriver(diar=diar), p=plan(tmp_path, opts, status=status))
    side, vdir = video.with_name("lesson.vtt"), tmp_path / "cache"
    own, old = T.own_sidecar(side, vdir), side.read_bytes()
    assert (own["render"], own["diarized"]) == ("r0", False)
    p = plan_again(tmp_path, video)
    if not again:
        assert p["state"] == "file" and side.read_bytes() == old
        return
    assert (p["state"], p["replace"], p["mode"]) == ("cached", True, own["mode"])
    drv = FakeDriver()
    res = make(tmp_path, video, monkeypatch, drv, p=p)
    now = T.own_sidecar(side, vdir)
    assert drv.calls == [] and res["state"] == "cached" and now["render"] == TRANSCRIBE_DEFAULTS["render_version"]
    assert (now["mode"], now["diarized"], now["reason"], now["speakers"]) == (
        own["mode"], False, own["reason"], own["speakers"])
    doc = vtt.parse_vtt_bytes(side.read_bytes())
    assert doc["speakers"] == [] and len(doc["cues"]) == 4


def test_driver_env(monkeypatch, tmp_path):
    from va import ffmpeg_io
    monkeypatch.setattr(ffmpeg_io, "_TOOLS", {})
    monkeypatch.setenv("PYTHONPATH", "C:/leak")
    ff = tmp_path / "ff" / "ffmpeg.exe"
    ff.parent.mkdir()
    ff.write_bytes(b"")                                                        # find_tool takes a file that exists
    monkeypatch.setenv("VA_FFMPEG", str(ff))
    env = T.driver_env("C:/env/nltk_data")
    assert "PYTHONPATH" not in env and env["NLTK_DATA"] == "C:/env/nltk_data" and env["PYTHONIOENCODING"] == "utf-8"
    assert env["PATH"].split(os.pathsep)[0] == str(ff.parent)                 # the same ffmpeg as the skill's
    assert env["MPLBACKEND"] == "Agg" and env["CUDA_CACHE_MAXSIZE"]


def test_driver_env_finds_homebrew_off_path(monkeypatch, tmp_path):
    """A Mac whose Claude Code never ran ``brew shellenv`` (simulated): the skill finds ffmpeg in Homebrew's bin
    folder, and WhisperX, which runs ``ffmpeg`` by name, gets that folder first on its PATH."""
    from va import environment, ffmpeg_io
    brew = tmp_path / "usr-local-bin"
    brew.mkdir()
    (brew / "ffmpeg").write_bytes(b"")
    os.chmod(brew / "ffmpeg", 0o755)
    monkeypatch.setattr(ffmpeg_io, "_TOOLS", {})
    monkeypatch.setattr(environment, "BREW_BIN_DIRS", (str(tmp_path / "opt-homebrew-bin"), str(brew)))
    monkeypatch.setattr(environment.sys, "platform", "darwin")
    monkeypatch.setattr(ffmpeg_io.shutil, "which", lambda name: None)         # not on PATH
    monkeypatch.delenv("VA_FFMPEG", raising=False)
    monkeypatch.setenv("PATH", "/usr/bin")
    assert T.driver_env(None)["PATH"].split(os.pathsep) == [str(brew), "/usr/bin"]
    monkeypatch.setattr(ffmpeg_io, "_TOOLS", {})
    monkeypatch.setattr(environment, "BREW_BIN_DIRS", ())                     # no ffmpeg anywhere
    assert T.driver_env(None)["PATH"] == "/usr/bin"                            # the PATH as it is
