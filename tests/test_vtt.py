"""va.vtt: the cues stage (spec section 4) on the synthetic snippets of tests/data/vtt, inline
payloads and, with --run-real, the full VTTs of tests/fixtures.local.json and the excerpts of
real subtitles in tests/local."""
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
    return parse_vtt_bytes(body.encode("utf-8"), params, duration_s=duration_s, path="C:/x/teste.vtt")


def rows(doc):
    return [(c["start"], c["end"], c["spk"], c["text"]) for c in doc["cues"]]


def by_tag(doc):
    return {s["tag"]: s for s in doc["speakers"]}


# --- edge_cases.vtt: the README table, row by row --------------------------------------------------

EDGE_EXPECTED = [
    (1.0, 3.0, None, "Configuração com itálico e negrito", False),
    (3.0, 5.0, None, "Karaokê palavra por palavra", False),
    (5.0, 7.0, "S1", "Voz com classe & entidade <tag>", False),
    (7.0, 9.0, None, "Espaço duro e marca invisívelzero", False),
    (10.0, 10.8, None, "Duração zero", True),
    (13.0, 13.5, None, "Fim antes", False),
    (14.0, 16.0, None, "Primeira sem linha em branco", False),
    (16.0, 18.0, None, "Segunda colada na anterior", False),
    (18.5, 20.5, None, "Vírgula e fração curta", False),
    (21.0, 23.0, None, "Sem horas", False),
    (23.0, 25.0, "S2", "Falante WhisperX", False),
    (25.0, 27.0, "S?", "Falante desconhecido", False),
    (27.0, 29.0, None, "A pergunta é: isto não é falante", False),
    (29.0, 31.0, "S3", "Primeira voz", False),
    (29.0, 31.0, "S4", "Segunda voz", False),
    (31.0, 33.0, None, "漢kan rubi", False),
    (37.0, 39.0, None, "Linha CRLF", False),
    (39.0, 41.0, None, "Linha só CR um", False),
    (41.0, 43.0, None, "Linha só CR dois", False),
]


def test_edge_cases_match_the_readme_table():
    doc = parse("edge_cases.vtt")
    assert check_cues(doc) == []
    got = [(c["start"], c["end"], c["spk"], c["text"], c["approx"]) for c in doc["cues"]]
    assert got == EDGE_EXPECTED
    assert [c["id"] for c in doc["cues"]] == [f"C{n:04d}" for n in range(1, 20)]
    assert [(s["tag"], s["name"]) for s in doc["speakers"]] == [
        ("S1", "Maria Silva"), ("S2", "SPEAKER_02"), ("S?", "FALANTE_?"), ("S3", "Ana"), ("S4", "Bruno")]
    assert doc["vtt"]["style"] == "mixed" and doc["vtt"]["language"] == "pt"
    st = doc["stats"]
    assert st["raw"] == 21 and st["kept"] == 19 and st["dropped_empty"] == 2
    assert st["merged_dupes"] == st["merged_rolling"] == st["split_long"] == 0
    assert st["extended_fast"] == 1 and st["overlaps"] == 1  # the two voices share 29-31 s
    utt = {c["text"]: c["utt"] for c in doc["cues"]}
    assert utt["A pergunta é: isto não é falante"] == 18 and utt["Sem horas"] is None
    assert doc["cues"][13]["src"] == doc["cues"][14]["src"] == [14]
    warnings = " | ".join(doc["warnings"])
    assert "invalid time" in warnings and "#18 00:01:61.000" in warnings
    assert "end before start" in warnings and "#6" in warnings


def test_cp1252_fallback_equals_utf8_text():
    cp = parse("cp1252_accented.vtt")
    utf8 = parse("whisperx_two_speakers.vtt")
    assert [c["text"] for c in cp["cues"]] == [c["text"] for c in utf8["cues"][:6]]
    assert any("cp1252" in w for w in cp["warnings"])
    assert not any("cp1252" in w for w in utf8["warnings"])
    assert "botão" in cp["cues"][2]["text"]
    assert "menu… deixa" in cp["cues"][4]["text"]  # byte 0x85: an ellipsis in cp1252, a control character in latin-1


# --- the four styles -----------------------------------------------------------------------------

def test_whisperx_prefixes_and_speakers_by_first_appearance():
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


def test_whisperx_falante_unknown_and_long_cue_split():
    doc = parse("whisperx_falante_long_cue.vtt")
    assert check_cues(doc) == []
    tags = by_tag(doc)
    assert tags["S?"]["name"] == "FALANTE_?" and tags["S?"]["cues"] == 1
    assert [s["tag"] for s in doc["speakers"]] == ["S1", "S2", "S?", "S3"]  # S? takes no number
    assert doc["stats"]["split_long"] == 1
    chunks = [c for c in doc["cues"] if c["src"] == [7]]  # the 24.8 s unpunctuated cue
    assert len(chunks) >= 3 and all(c["approx"] and c["spk"] == "S1" for c in chunks)
    assert chunks[0]["start"] == 206.455 and chunks[-1]["end"] == 231.275
    for a, b in zip(chunks, chunks[1:]):
        assert a["end"] == b["start"]
    assert all(4.0 <= c["end"] - c["start"] <= 12.0 for c in chunks)
    joined = " ".join(c["text"] for c in chunks)
    assert joined.startswith("e aí o que eu fiz foi") and joined.endswith("a cada quinze dias")


def test_teams_voices_ids_and_overlaps():
    doc = parse("teams_voices_ids.vtt")
    assert check_cues(doc) == []
    assert doc["vtt"]["style"] == "teams"
    names = [s["name"] for s in doc["speakers"]]
    assert names[:2] == ["Ana Exemplo Souza", "Bruno Modelo Lima"]
    c0 = doc["cues"][0]
    assert (c0["start"], c0["end"], c0["spk"], c0["text"], c0["utt"]) == (2.15, 3.41, "S1", "Vamos conferir a agenda.", 3)
    multi = next(c for c in doc["cues"] if c["text"].startswith("ficou para as dez"))
    assert multi["text"] == "ficou para as dez e a de quarta eu ainda preciso confirmar com o pessoal da outra sala"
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
    assert "Você já abriu a planilha de horários?" in text and "É lá que estão as alterações." in text
    assert "um copo d'água" in text
    assert "&#" not in text and doc["vtt"]["style"] == "teams"
    assert all(c["utt"] is None for c in doc["cues"])


def test_plain_without_speakers():
    doc = parse("plain_no_speakers.vtt")
    assert check_cues(doc) == []
    assert doc["vtt"]["style"] == "plain" and doc["speakers"] == []
    assert all(c["spk"] is None for c in doc["cues"])
    assert rows(doc)[:2] == [(0.0, 2.84, None, "então a gente começa pela lista"),
                             (2.84, 4.62, None, "você abre a planilha da turma")]


def test_no_hours_and_hour_switch():
    doc = parse("nohours_plain.vtt")
    assert check_cues(doc) == []
    assert rows(doc)[0] == (1.25, 3.6, None, "Que horas começa a aula de amanhã?")
    assert rows(doc)[-1] == (61.6, 63.05, None, "Combinado, até amanhã.")  # "01:01.600 --> 01:03.050"
    doc = parse("hourswitch.vtt")
    assert check_cues(doc) == []
    starts = [c["start"] for c in doc["cues"]]
    assert 3598.55 in starts and 3600.35 in starts and starts == sorted(starts)
    i = starts.index(3598.55)
    assert doc["cues"][i]["text"] == "Fechou?" and doc["cues"][i + 2]["text"] == "Tá bom?"
    # the cue in between has no hours in its start and hours in its end: "59:59.300 --> 01:00:00.350"
    assert rows(doc)[i + 1] == (3599.3, 3600.35, None, "Vamos para o intervalo.")


# --- merges and repairs -------------------------------------------------------------------------------

def test_stutter_identical_cues_merge_and_long_cue_splits():
    doc = parse("stutter_dupes.vtt")
    assert check_cues(doc) == []
    assert doc["stats"]["merged_dupes"] == 11
    merged = [c for c in doc["cues"] if c["text"] == "Vou abrir a agenda."]
    assert len(merged) == 1
    assert (merged[0]["start"], merged[0]["end"]) == (760.1, 761.0) and len(merged[0]["src"]) == 12
    assert not merged[0]["approx"]  # the run keeps its real end: 19 chars in 0.9 s is not too fast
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
    fixed = next(c for c in doc["cues"] if c["text"].startswith("Até a próxima aula, pessoal"))
    # end < start -> start + 0.5 s; then 62 chars in 0.5 s is too fast -> extended to the next start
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
        0.0, 4.9, "A agenda da turma fica nesta aba", [1, 2, 3])
    assert doc["stats"]["merged_rolling"] == 2
    fast = next(c for c in doc["cues"] if c["src"] == [7])  # 114 chars in 0.65 s
    assert fast["approx"] and fast["start"] == 20.4 and fast["end"] == 21.7  # extended to the next start
    tiny = next(c for c in doc["cues"] if c["src"] == [8])  # "Certo." lasting 0.02 s
    assert tiny["approx"] and tiny["end"] == round(21.7 + 6 / 15, 3)
    third = next(c for c in doc["cues"] if c["src"] == [9])  # 57 chars in 0.7 s; the next cue starts at 27.2 s
    assert third["approx"] and third["end"] == round(23.0 + 57 / 15, 3)
    assert doc["stats"]["extended_fast"] >= 3


def test_merges_only_within_the_same_speaker():
    doc = parse_text(
        "00:00:01.000 --> 00:00:02.600\nSPEAKER_00: A aba\n\n"
        "00:00:02.100 --> 00:00:03.000\nSPEAKER_01: A aba de pesquisas\n\n"      # other speaker: kept
        "00:00:02.900 --> 00:00:03.500\nSPEAKER_00: A aba de pesquisas\n\n"      # rolling over the interjection
        "00:00:03.600 --> 00:00:04.000\nSPEAKER_00: a aba de pesquisas!\n\n"     # identical tokens
        "00:00:06.000 --> 00:00:07.000\nSPEAKER_00: A aba de pesquisas mostra\n\n")  # gap 2 s: kept
    assert rows(doc) == [
        (1.0, 4.0, "S1", "A aba de pesquisas"),
        (2.1, 3.0, "S2", "A aba de pesquisas"),
        (6.0, 7.0, "S1", "A aba de pesquisas mostra"),
    ]
    assert doc["stats"]["merged_rolling"] == 1 and doc["stats"]["merged_dupes"] == 1


def test_two_line_scroll_merge():
    doc = parse_text("00:00:01.000 --> 00:00:03.000\nprimeira linha aqui\nsegunda linha aqui\n\n"
                     "00:00:03.000 --> 00:00:05.000\nsegunda linha aqui\nterceira linha nova\n\n")
    assert rows(doc) == [(1.0, 5.0, None, "primeira linha aqui segunda linha aqui terceira linha nova")]
    assert doc["stats"]["merged_rolling"] == 1


def test_multiple_voices_and_whisper_prefix_lines_split_into_sub_cues():
    doc = parse_text("00:00:01.000 --> 00:00:03.000\n<v Ana>oi</v>\n<v.x Bruno>tudo bem?\ncontinua</v>\n\n"
                     "00:00:04.000 --> 00:00:06.000\nSPEAKER_00: primeiro\nSPEAKER_01: segundo\n\n")
    assert rows(doc) == [(1.0, 3.0, "S1", "oi"), (1.0, 3.0, "S2", "tudo bem? continua"),
                         (4.0, 6.0, "S3", "primeiro"), (4.0, 6.0, "S4", "segundo")]
    assert doc["vtt"]["style"] == "mixed"


def test_missing_header_offset_clip_and_duration_warnings():
    text = ("00:00:00.500 --> 00:00:02.000\nantes do início\n\n"
            "00:00:03.000 --> 00:00:05.000\nnormal\n\n"
            "00:00:09.000 --> 00:00:12.000\npassa do fim\n\n"
            "00:00:12.000 --> 00:00:13.000\ndepois do fim\n\n")
    doc = parse_text(text, {"offset_s": -1.0}, duration_s=10.0, header=False)
    assert check_cues(doc, 10.0) == []
    assert rows(doc) == [(0.0, 1.0, None, "antes do início"), (2.0, 4.0, None, "normal"), (8.0, 10.0, None, "passa do fim")]
    assert doc["offset_s"] == -1.0
    w = " | ".join(doc["warnings"])
    assert "missing the WEBVTT header" in w and "1 cue(s) start after the end" in w
    doc = parse_text("00:00:01.000 --> 00:00:02.000\ncurta\n\n", duration_s=100.0)
    assert any("cover only 1%" in x for x in doc["warnings"])
    doc = parse_text("NOTE só comentário\n\n", duration_s=10.0)
    assert doc["cues"] == [] and any("no cues" in x for x in doc["warnings"])


def test_speaker_names_rename_by_name_or_tag():
    doc = parse("whisperx_two_speakers.vtt", {"speaker_names": "SPEAKER_01=Alessandro; s2 = Guilherme"})
    assert [(s["tag"], s["name"]) for s in doc["speakers"]] == [("S1", "Alessandro"), ("S2", "Guilherme")]
    doc2 = parse("whisperx_two_speakers.vtt", {"falantes": {"speaker_01": "Alessandro", "S2": "Guilherme"}})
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
    assert doc["schema"] == "va.cues/1" and doc["parser_version"] == "vtt-1.0"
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
    assert doc["vtt"]["style"] == exp["cue_style"] and doc["vtt"]["language"] == "pt"
    assert len(doc["speakers"]) == exp["speakers"]
    assert ("S?" in by_tag(doc)) == bool(exp.get("has_falante"))
    assert all(s_to_ms(c["end"]) <= s_to_ms(exp["duration_s"]) for c in doc["cues"])


@pytest.mark.real
def test_real_meta_entrega_keeps_overlaps_between_speakers(real_fixture, tmp_path):
    fx = real_fixture("meta_entrega")
    doc = run_cues_stage(fx["vtt"], {}, tmp_path, fx["expect"]["duration_s"])
    assert len(doc["speakers"]) >= fx["expect"]["min_speakers"]
    cues = doc["cues"]
    pairs = [(a, b) for i, a in enumerate(cues) for b in cues[i + 1:i + 6]
             if b["start"] < a["end"] and a["spk"] != b["spk"]]
    assert len(pairs) >= 30 and doc["stats"]["overlaps"] >= len(pairs)


@pytest.mark.real
def test_real_aba_pesquisas_rolling_merged_and_fast_cues_approx(real_fixture, tmp_path):
    fx = real_fixture("aba_pesquisas")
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
