"""Run folders, the request file (request.md), resume scan and workflow_args (plan, unified
contract items 1-4; design-agentic DL-2, DL-5, DL-6, DL-11, DL-12).

- ``parse_request``: sections ``# videos`` (one path per line), ``# options`` (``key: value``; the value
  is the rest of the line after the first ":") and ``# objective`` (literal text). Headings are matched
  without accents or case; the Portuguese names of before the rename (``# objetivo``, ``# opcoes``, also
  "# Opções") still work. An objective written last runs to the end of the file, headings included.
- ``normalize_options``: validates the option values (request or CLI) into typed values, under the
  keys of ``OPTION_KEYS`` (the request's keys and the command-line options: --max-batches ->
  max_batches). The Portuguese keys of before the rename (``OPTION_NAMES``) still work.
  ``ignore_timeline`` reads JSON files (``parse_timelines``); ``timeline_spans`` gives each video
  the spans of the files made for it. ``webcam_timeline`` is ``auto``, ``on`` or ``off`` (the
  timeline prepare.py makes with DeepFace: va/webcam.py).
- ``new_run``: ``runs/<YYYYMMDD-HHMMSS>-<slug24>`` (``-2``... on a collision in the same second).
- ``resume_video``: DL-11. No ledger -> prompts/ and reports/ go to ``_descartado/<stamp>/`` and the
  video starts at batch 1; with one, only the batches without a report are analysed again
  (``todo_batches``; a report ends with the analyst's coverage line, ``report_coverage``, which also
  gives the batches an earlier run saw only in part, ``earlier_partial``);
  ``relatorio.md`` becomes ``relatorio.anterior.md`` when work remains. The
  final report is never ``report.md`` (Claude Code blocks subagents from writing report.md, summary.md
  and findings.md); a legacy ``report.md`` of an older run still counts as the final (``_settle_final``).
  ``plan_video`` and ``plan_combined`` give the same state without touching anything, with the moves that
  ``apply_moves`` makes later: prepare.py --resume moves nothing before all its checks passed.
- ``objective_markdown``: the run's objective.md; ``objective_options`` puts new values of the options a
  resume changes in it, and nothing else.
- ``build_workflow_args``: the v1 object the Workflow script validates.
- ``new_request_path``: one request file per call, ``requests/request-<UTC stamp>-<6 hex>.md``, so two
  sessions never write the same file. ``load_request`` reads it once and ``settle_request`` ends it:
  the run's copy (``<run_dir>/request.md``) is written from the bytes that were read, and the file itself
  is deleted (success) or renamed to ``<name>.error.md`` (failure) only if it is directly inside
  ``<home>/requests`` and still holds those bytes. ``prune_requests`` deletes the generated ones older
  than 7 days.
- ``consume_request``: the move of before ``settle_request`` (success -> ``<run_dir>/request.md``;
  failure -> ``request.error.md``, or ``pedido.erro.md`` for a request still named ``pedido.md``), kept
  for scripts that import it.
- ``check_run_names``: the fields of run.json that a resume turns into paths are plain names.
- ``parse_pedido``, ``read_pedido`` and ``consume_pedido``: the names of before the rename, kept with
  the same parameters for scripts that import them.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import shutil
import time
import unicodedata
from pathlib import Path
from typing import Any

from . import EFFORT_LEVELS, SCHEMA_VERSION, WEBCAM_MODES, WORKFLOW_DEFAULTS, WORKSPACE_DIRS
from .common import (as_posix, atomic_write_bytes, fmt_hms, is_appledouble, ms_to_s, one_line, parse_time_ms, path_id,
                     read_json, resolve_unicode_paths, slugify)

__all__ = [
    "FINAL_MD", "LEGACY_FINAL_MD", "OPTION_KEYS", "OPTION_NAMES", "REQUEST_MD", "RunError", "build_workflow_args",
    "consume_request", "copy_roles", "estimate_agents", "find_run", "new_run", "normalize_options",
    "objective_markdown", "objective_options", "parse_range", "parse_request", "read_request", "resume_combined",
    "resume_video", "plan_combined", "plan_video", "apply_moves", "report_coverage", "coverage_warning",
    "run_slug",
    "scaffold_video",
    "REQUEST_MAX_AGE_DAYS", "check_run_names", "in_requests", "is_generated_request", "is_run_id", "load_request",
    "new_request_path", "prune_requests", "settle_request",
    "unique_slugs", "workflow_options", "parse_regions", "parse_timelines", "parse_trecho", "parse_speakers",
    "timeline_spans", "fold",
    "consume_pedido", "parse_pedido", "read_pedido",
]

MAX_SLUG = 40
RUN_SLUG = 24
FINAL_MD = "relatorio.md"             # final report, per video (<out_dir>/) and combined (<run_dir>/)
BACKUP_MD = "relatorio.anterior.md"   # the previous final, kept when a resume has work left
LEGACY_FINAL_MD = "report.md"         # the name before the rename (the harness blocks subagents from writing it)
LEGACY_BACKUP_MD = "report.anterior.md"
REQUEST_MD = "request.md"             # the request's copy in the run folder (pedido.md before the rename)
LEGACY_REQUEST_STEM = "pedido"        # a request still named pedido.md fails into pedido.erro.md, as before


class RunError(ValueError):
    """An input problem with an error code of the stdout contract (exit 2)."""

    def __init__(self, code: str, detail: str):
        self.code, self.detail = code, detail
        super().__init__(f"{code}: {detail}")


def fold(text: str) -> str:
    """Accent- and case-insensitive key: "Opções" -> "opcoes", "--Max-Batches" -> "max_batches"."""
    s = unicodedata.normalize("NFKD", str(text))
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).casefold().strip()
    s = s.lstrip("-").strip()
    return re.sub(r"[\s\-]+", "_", s)


# --- request.md -------------------------------------------------------------------------------------

# folded heading -> section; "objetivo" and "opcoes" are the names of before the rename
_SECTIONS = {"videos": "videos", "video": "videos", "objective": "objective", "objetivo": "objective",
             "options": "options", "option": "options", "opcoes": "options", "opcao": "options"}
_HEADING_RE = re.compile(r"^#[ \t]+(\S.*?)[ \t#]*$")
_BULLET_RE = re.compile(r"^(?:[-*+][ \t]+)")
# the end of an error that a line of the objective may have caused, in a request with the objective before '# options'
_LAST_HINT = ("; if a line of the objective looks like a heading, write the request in the order '# videos', "
              "'# options', '# objective': the objective, last, is taken as it is up to the end of the file")


def _strip_quotes(s: str) -> str:
    s = s.strip()
    for q in ('"', "'", "`"):
        if len(s) >= 2 and s[0] == q and s[-1] == q:
            return s[1:-1].strip()
    return s


def _section(line: str) -> str | None:
    m = _HEADING_RE.match(line)
    return _SECTIONS.get(fold(m.group(1))) if m else None


def parse_request(text: str) -> dict:
    """``{"videos": [str], "objective": str, "options": {key: value or [values]}}``, with the options
    under their internal keys (``OPTION_KEYS``).

    The objective is the user's text. When its section is the last one, as the skill writes the request
    (``# videos``, ``# options``, ``# objective``), it runs to the end of the file and no line in it is
    read as a heading: a ``# Opções`` or ``# Objetivo`` of the user's stays in the objective. "Last": no
    heading after it opens a section that did not come before it. Otherwise (the order of before,
    ``# objective`` then ``# options``) headings are read everywhere, as before, and an error that a line
    of the objective may have caused says to write the objective last.

    Raises RunError ``invalid_request`` (missing/duplicated section, text before the first
    section, option line without ":"), ``missing_objective`` (empty objective) or
    ``invalid_option`` (unknown or repeated option).
    """
    text = text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    names = [_section(line) for line in lines]
    last = None   # the line of the objective's heading, when the objective runs to the end of the file
    if "objective" in names:
        at = names.index("objective")
        if all(n is None or n in names[:at + 1] for n in names[at + 1:]):
            last = at
    blocks: dict[str, list[str]] = {}
    heads: dict[str, str] = {}   # each section's heading, as written
    current: str | None = None
    for i, (line, name) in enumerate(zip(lines, names)):
        if last is not None and i > last:
            blocks["objective"].append(line)
        elif name:
            if name in blocks:
                raise RunError("invalid_request", f"the section '# {name}' appears twice in the request "
                               f"({heads[name]!r}, then {line.strip()[:80]!r})"
                               + (_LAST_HINT if "objective" in blocks else ""))
            blocks[name] = []
            heads[name] = line.strip()[:80]
            current = name
        elif current is None:
            if line.strip():
                raise RunError("invalid_request", f"text before the first section ('# videos'): {line.strip()[:80]!r}")
        else:
            blocks[current].append(line)
    if "videos" not in blocks:
        raise RunError("invalid_request", "missing section '# videos' (one video or folder path per line)")
    videos = []
    for line in blocks["videos"]:
        s = _BULLET_RE.sub("", line.strip())
        s = _strip_quotes(s)
        if s:
            videos.append(s)
    if not videos:
        raise RunError("invalid_request", "the section '# videos' is empty")
    lines = blocks.get("objective")
    if lines is None:
        raise RunError("missing_objective", "missing section '# objective' in the request")
    while lines and not lines[0].strip():
        lines = lines[1:]
    objective = "\n".join(lines).rstrip()
    if not objective.strip():
        raise RunError("missing_objective", "the section '# objective' is empty")
    options: dict[str, Any] = {}
    order = list(blocks)
    try:
        for raw in blocks.get("options", []):
            line = _BULLET_RE.sub("", raw.strip())
            if not line:
                continue
            if ":" not in line:
                raise RunError("invalid_request",
                               f"option line without ':' in '# options': {line[:80]!r} (use key: value)")
            key, value = line.split(":", 1)
            canon = option_key(key)
            value = _strip_quotes(value)
            if canon in ("ignore_region", "ignore_timeline"):
                options.setdefault(canon, []).append(value)
            elif canon in options:
                raise RunError("invalid_option", f"the option {canon!r} appears twice in the request")
            else:
                options[canon] = value
    except RunError as exc:
        if "options" in order and order.index("objective") < order.index("options"):
            raise RunError(exc.code, exc.detail + _LAST_HINT) from None
        raise
    return {"videos": videos, "objective": objective, "options": options}


def load_request(path: str | os.PathLike) -> tuple[dict, bytes, str]:
    """The parsed request, the bytes it was read from and their SHA-256, from a single read of the file:
    ``settle_request`` writes the run's copy from these bytes and touches the file only while it still
    has this hash."""
    p = Path(path)
    try:
        raw = p.read_bytes()
    except FileNotFoundError:
        raise RunError("invalid_request", f"request file not found: {as_posix(p)} (write it with Write first)") from None
    except OSError as exc:
        raise RunError("invalid_request", f"could not read the request file {as_posix(p)}: {exc}") from None
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")
    return parse_request(text), raw, hashlib.sha256(raw).hexdigest()


def read_request(path: str | os.PathLike) -> dict:
    return load_request(path)[0]


# --- options --------------------------------------------------------------------------------------

# the keys of the request's '# options', also the command-line options (--max-batches -> max_batches)
OPTION_KEYS = ("roles", "max_batches", "parallel", "analyst_effort", "curator_effort", "curation", "language",
               "range", "speakers", "sensitivity", "ignore_region", "ignore_timeline", "webcam_timeline",
               "num_speakers", "whisper_model", "audio_language")
# the Portuguese keys (of before the rename; also the old command-line options: --max-lotes) -> the keys
OPTION_NAMES = {"papeis": "roles", "max_lotes": "max_batches", "paralelo": "parallel",
                "esforco_analista": "analyst_effort", "esforco_curador": "curator_effort", "curadoria": "curation",
                "idioma": "language", "trecho": "range", "falantes": "speakers", "sensibilidade": "sensitivity",
                "ignorar_regiao": "ignore_region", "ignorar_linha_do_tempo": "ignore_timeline",
                "linha_do_tempo_webcam": "webcam_timeline", "num_falantes": "num_speakers",
                "modelo_whisper": "whisper_model", "idioma_audio": "audio_language"}
_OPTION_ALIASES = {
    **OPTION_NAMES,
    "papel": "roles", "roles_mode": "roles", "modo": "roles",
    "lotes": "max_batches", "maximo_de_lotes": "max_batches",
    "max_parallel_videos": "parallel",
    "esforco_do_analista": "analyst_effort", "esforco_do_curador": "curator_effort",
    "lingua": "language", "speaker_names": "speakers",
    "ignore_regions": "ignore_region", "ignorar_regioes": "ignore_region",
    "numero_de_falantes": "num_speakers", "quantidade_de_falantes": "num_speakers", "speaker_count": "num_speakers",
    "n_speakers": "num_speakers", "speakers_count": "num_speakers",
    "modelo_do_whisper": "whisper_model", "model": "whisper_model",
    "idioma_da_fala": "audio_language", "idioma_do_audio": "audio_language", "speech_language": "audio_language",
}


def option_key(key: str) -> str:
    k = fold(key)
    k = _OPTION_ALIASES.get(k, k)
    if k not in OPTION_KEYS:
        raise RunError("invalid_option", f"unknown option {key.strip()!r}; accepted: {', '.join(OPTION_KEYS)} "
                                         f"(or the Portuguese {', '.join(OPTION_NAMES)})")
    return k


_EFFORT_PT = {"baixo": "low", "baixa": "low", "medio": "medium", "media": "medium", "alto": "high", "alta": "high"}
_CURATION = {"plano": "plan", "plan": "plan", "inicial": "plan",
             "lotes": "batches", "lote": "batches", "por_lote": "batches", "batches": "batches"}
_SENS = {"low": "low", "baixa": "low", "baixo": "low", "normal": "normal", "media": "normal", "medio": "normal",
         "high": "high", "alta": "high", "alto": "high"}
_IDIOMA_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")


def _bad(key: str, value: Any, why: str) -> RunError:
    return RunError("invalid_option", f"{key}: {str(value).strip()!r} is invalid ({why})")


def _int(key: str, value: Any, lo: int, hi: int | None) -> int:
    s = str(value).strip()
    if not re.fullmatch(r"\+?\d+", s):
        raise _bad(key, value, "use an integer")
    n = int(s)
    if n < lo or (hi is not None and n > hi):
        raise _bad(key, value, f"use {lo} to {hi}" if hi is not None else f"use {lo} or more")
    return n


def parse_range(value: Any) -> list[float]:
    """"hh:mm:ss-hh:mm:ss" (also with "–", " to ", " a " or " até ") -> [start, end] in seconds."""
    s = str(value).strip().replace("–", "-").replace("—", "-")
    s = re.sub(r"\s+(?:to|a|ate|até)\s+", "-", s, flags=re.IGNORECASE)
    parts = [p.strip() for p in s.split("-")]
    if len(parts) != 2 or not all(parts):
        raise _bad("range", value, "use hh:mm:ss-hh:mm:ss")
    try:
        t0, t1 = parse_time_ms(parts[0]), parse_time_ms(parts[1])
    except ValueError:
        raise _bad("range", value, "use hh:mm:ss-hh:mm:ss") from None
    if t0 < 0 or t1 <= t0:
        raise _bad("range", value, "the end must be after the start")
    return [ms_to_s(t0), ms_to_s(t1)]


parse_trecho = parse_range  # the name of before the rename, kept for scripts that import it


def parse_speakers(value: Any) -> dict:
    """"SPEAKER_01=Name;SPEAKER_03=Other" -> {"SPEAKER_01": "Name", "SPEAKER_03": "Other"}."""
    out: dict[str, str] = {}
    for part in re.split(r"[;\n]", str(value)):
        part = part.strip()
        if not part:
            continue
        if "=" not in part:
            raise _bad("speakers", value, "use LABEL=Name separated by ';'")
        label, name = (x.strip() for x in part.split("=", 1))
        if not label or not name:
            raise _bad("speakers", value, "use LABEL=Name separated by ';'")
        out[label] = name
    if not out:
        raise _bad("speakers", value, "use LABEL=Name separated by ';'")
    return out


def parse_regions(value: Any) -> list[list[float]]:
    """"x,y,w,h; x,y,w,h" (fractions of the displayed frame, decimal point) -> [[x, y, w, h], ...]."""
    values = value if isinstance(value, list) else [value]
    regions = []
    for item in values:
        for part in re.split(r"[;\n]", str(item)):
            part = part.strip().strip("[]()")
            if not part:
                continue
            nums = [n for n in re.split(r"\s*,\s*|\s+", part) if n]
            if len(nums) != 4:
                raise _bad("ignore_region", part, "use x,y,w,h with a decimal point; several regions separated by ';'")
            try:
                x, y, w, h = (float(n) for n in nums)
            except ValueError:
                raise _bad("ignore_region", part, "use numbers with a decimal point") from None
            eps = 1e-6
            if min(x, y) < 0 or w <= 0 or h <= 0 or x + w > 1 + eps or y + h > 1 + eps:
                raise _bad("ignore_region", part, "fractions from 0 to 1, with x+w ≤ 1 and y+h ≤ 1")
            regions.append([round(x, 4), round(y, 4), round(w, 4), round(h, 4)])
    if not regions:
        raise _bad("ignore_region", value, "no region")
    return regions


def parse_timelines(value: Any) -> list[dict]:
    """ignore_timeline: JSON files (one per request line or per --ignore-timeline) of regions ignored
    only during spans of the video, as written by scripts/webcam_mask.py --timeline: an object with
    the list under "ignore_timeline" and the video it was made for under "video" (or just the list)
    -> [{"file", "video" (None when absent), "spans": canonical [start, end, x, y, w, h]}]."""
    from .frame_params import _norm_timeline
    out = []
    for item in value if isinstance(value, list) else [value]:
        name = _strip_quotes(str(item))
        hits = [p for p in resolve_unicode_paths(name) if p.is_file()] if name else []
        if len(hits) != 1:
            raise _bad("ignore_timeline", item, "file not found" if not hits else "more than one file matches")
        try:
            doc = read_json(hits[0])
        except (OSError, ValueError) as exc:
            raise _bad("ignore_timeline", item, f"not a readable JSON file: {exc}") from None
        video = None
        if isinstance(doc, dict):
            video = doc.get("video")
            doc = doc.get("ignore_timeline")
            if video is not None and (not isinstance(video, str) or not video.strip()):
                raise _bad("ignore_timeline", item, '"video" must be the path or the file name of the video')
        if not isinstance(doc, list):
            raise _bad("ignore_timeline", item, 'expected a list of [start, end, x, y, w, h] (seconds, fractions), '
                                                'alone or under "ignore_timeline"')
        try:
            spans = _norm_timeline(doc)
        except ValueError as exc:
            raise _bad("ignore_timeline", item, str(exc)) from None
        out.append({"file": as_posix(hits[0]), "video": video, "spans": spans})
    return out


def timeline_spans(timelines: list[dict] | None, videos: list) -> list[list[list[float]] | None]:
    """The ignore_timeline spans of each video, in the order of ``videos``: a file goes to the video
    its "video" names (same path, else same file name); a file without "video" needs a run of one video.
    None for a video without a file; a file with no span gives [] (the video has its timeline: an empty
    one, which also keeps prepare.py from making one with DeepFace)."""
    def full(p: Any) -> str:
        return unicodedata.normalize("NFC", os.path.normcase(os.path.abspath(os.fspath(p))))

    def name(p: Any) -> str:
        return unicodedata.normalize("NFC", str(p).replace("\\", "/").rsplit("/", 1)[-1]).casefold()

    paths, names = [full(v) for v in videos], [name(v) for v in videos]
    per: list[list[list[float]] | None] = [None for _ in videos]
    for t in timelines or []:
        if t["video"] is None:
            if len(videos) != 1:
                raise RunError("invalid_option", f"ignore_timeline: {t['file']} does not say which video it is for "
                                                 '(add "video": its path); with several videos, each timeline needs it')
            hit = [0]
        else:
            hit = ([i for i, p in enumerate(paths) if p == full(t["video"])]
                   or [i for i, n in enumerate(names) if n == name(t["video"])])
            if len(hit) != 1:
                why = ("which is not among the videos of this run" if not hit else
                       'and more than one video of this run has that name (use the full path in "video")')
                raise RunError("invalid_option", f"ignore_timeline: {t['file']} is for {t['video']!r}, {why}")
        per[hit[0]] = (per[hit[0]] or []) + list(t["spans"])
    return per


def normalize_options(raw: dict) -> dict:
    """Raw strings (request or CLI) -> typed options; every key of OPTION_KEYS is present
    (None when not given). Raises RunError ``invalid_option``."""
    opts: dict[str, Any] = dict.fromkeys(OPTION_KEYS)
    for key, value in raw.items():
        key = option_key(key)
        if value is None:
            continue
        if not isinstance(value, list) and not str(value).strip():
            raise _bad(key, value, "empty value")
        if key == "roles":
            f = fold(value)
            mode = {"agents": "agents", "agentes": "agents", "agent": "agents", "inline": "inline"}.get(f)
            if not mode:
                raise _bad(key, value, "use agents or inline")
            opts[key] = mode
        elif key == "max_batches":
            f = fold(value)
            opts[key] = None if f in ("todos", "all", "0") else _int(key, value, 0, None) or None
        elif key == "parallel":
            opts[key] = _int(key, value, 1, WORKFLOW_DEFAULTS["max_parallel_videos_cap"])
        elif key in ("analyst_effort", "curator_effort"):
            f = fold(value)
            level = _EFFORT_PT.get(f, f)
            if level not in EFFORT_LEVELS:
                raise _bad(key, value, "use " + ", ".join(EFFORT_LEVELS))
            opts[key] = level
        elif key == "curation":
            mode = _CURATION.get(fold(value))
            if not mode:
                raise _bad(key, value, "use plan or batches (or plano, lotes)")
            opts[key] = mode
        elif key == "language":
            s = str(value).strip().replace("_", "-")
            if not _IDIOMA_RE.match(s):
                raise _bad(key, value, "use a code such as pt-BR, en or es")
            opts[key] = s
        elif key == "range":
            opts[key] = parse_range(value)
        elif key == "speakers":
            opts[key] = parse_speakers(value)
        elif key == "sensitivity":
            level = _SENS.get(fold(value))
            if not level:
                raise _bad(key, value, "use low, normal or high")
            opts[key] = level
        elif key == "ignore_region":
            opts[key] = parse_regions(value)
        elif key == "ignore_timeline":
            opts[key] = parse_timelines(value)
        elif key == "webcam_timeline":
            mode = fold(value)
            if mode not in WEBCAM_MODES:
                raise _bad(key, value, "use " + ", ".join(WEBCAM_MODES))
            opts[key] = mode
        elif key in ("num_speakers", "whisper_model", "audio_language"):
            from . import transcript   # lazy: the transcription is needed only for videos without subtitles
            parse = {"num_speakers": transcript.parse_num_speakers, "whisper_model": transcript.canon_model,
                     "audio_language": transcript.canon_language}[key]
            try:
                opts[key] = parse(value)
            except ValueError as exc:
                raise _bad(key, value, str(exc)) from None
    return opts


def workflow_options(opts: dict) -> dict:
    """workflow_args.options from the typed options (defaults: all batches, 3 videos, analyst and
    curator high, curation plan)."""
    return {"max_batches": opts.get("max_batches") or None,
            "max_parallel_videos": opts.get("parallel") or WORKFLOW_DEFAULTS["max_parallel_videos"],
            "analyst_effort": opts.get("analyst_effort") or WORKFLOW_DEFAULTS["analyst_effort"],
            "curator_effort": opts.get("curator_effort") or WORKFLOW_DEFAULTS["curator_effort"],
            "curation": opts.get("curation") or WORKFLOW_DEFAULTS["curation"]}


# --- run folders ------------------------------------------------------------------------------------

def _cut(slug: str, max_len: int) -> str:
    if len(slug) <= max_len:
        return slug
    if slug[max_len] == "-":
        return slug[:max_len].rstrip("-")
    cut = slug.rfind("-", 0, max_len)
    return (slug[:cut] if cut > 0 else slug[:max_len]).rstrip("-")


def run_slug(name: str) -> str:
    """Slug of the run folder name: at most 24 chars (the Teams stamp is dropped when too long)."""
    return _cut(slugify(name), RUN_SLUG) or "video"


def new_run(runs_dir: str | os.PathLike, name: str, now: float | None = None) -> tuple[str, Path]:
    """Create ``runs/<YYYYMMDD-HHMMSS>-<slug>``; ``-2``, ``-3``... if it already exists."""
    runs = Path(runs_dir)
    runs.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(time.time() if now is None else now))
    base = f"{stamp}-{run_slug(name)}"
    for i in range(1, 1000):
        run_id = base if i == 1 else f"{base}-{i}"
        try:
            (runs / run_id).mkdir()
            return run_id, runs / run_id
        except FileExistsError:
            continue
    raise RunError("invalid_usage", f"could not create the run folder in {as_posix(runs)}")


def unique_slugs(stems: list[str]) -> list[str]:
    """ASCII slugs (<= 40 chars), the second equal one gets ``-2``, the third ``-3``..."""
    out: list[str] = []
    used: set[str] = set()
    for stem in stems:
        base = slugify(stem)[:MAX_SLUG].strip("-") or "video"
        slug, n = base, 1
        while slug in used:
            n += 1
            suffix = f"-{n}"
            slug = base[:MAX_SLUG - len(suffix)].rstrip("-") + suffix
        used.add(slug)
        out.append(slug)
    return out


def scaffold_video(out_dir: str | os.PathLike) -> Path:
    out = Path(out_dir)
    (out / "prompts").mkdir(parents=True, exist_ok=True)
    (out / "reports").mkdir(parents=True, exist_ok=True)
    return out


# a line that Markdown, or a reader, takes for a top-level heading: "# Opções", or a setext "===" underline
_H1_LIKE_RE = re.compile(r"^ {0,3}(?:#(?:[ \t]|$)|=+[ \t]*$)")
_OPTIONS_H, _VIDEOS_H = "# Opções", "# Vídeos"


def objective_markdown(objective: str, options: list[str], videos: list[str]) -> str:
    """objective.md (DL-5): ``# Objetivo (literal)`` exactly as given, ``# Opções``, ``# Vídeos``. An
    objective with a line that looks like a heading of this file (``# Opções``, ``# Objetivo``...) goes
    inside a ``~~~`` fence, longer than any run of "~" in it, so that nobody reads that line as a section.
    An option or a video is one item on one line (``one_line``): they carry titles, file names and paths,
    and a line break in one of those would start a line that passes for a section or an item."""
    lines = objective.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    while lines and not lines[0].strip():
        lines = lines[1:]
    body = "\n".join(lines).rstrip()
    if any(_H1_LIKE_RE.match(line) for line in body.split("\n")):
        fence = "~" * max(3, 1 + max((len(run) for run in re.findall(r"~+", body)), default=0))
        body = f"{fence}\n{body}\n{fence}"
    opt = "\n".join(f"- {one_line(o)}" for o in options) or "- (padrões)"
    vids = "\n".join(f"- {one_line(v)}" for v in videos)
    return f"# Objetivo (literal)\n\n{body}\n\n{_OPTIONS_H}\n\n{opt}\n\n{_VIDEOS_H}\n\n{vids}\n"


def objective_options(text: str, lines: list[str]) -> str | None:
    """objective.md (``text``) with the option ``lines`` (``key: value``, as ``objective_markdown`` takes them)
    in place of the lines of the same keys in its ``# Opções``; a key it lacks (a run older than the option)
    is added after the last of the keys given that it has, or first. Everything else stays as it is: the
    objective, the other options, the videos. The section is the last ``# Opções`` before the last
    ``# Vídeos``, the two headings an objective's own lines can never be (theirs come before; options and
    videos are "- " lines). None when ``text`` has no such section (a file edited by hand). A file whose
    line breaks are all "\r\n" (saved again by an editor on Windows) is read the same way, and keeps them."""
    crlf = "\r\n" in text and text.count("\r\n") == text.count("\n")
    if crlf:
        text = text.replace("\r\n", "\n")
    rows = text.split("\n")
    try:
        end = len(rows) - 1 - rows[::-1].index(_VIDEOS_H)
        start = max(i for i in range(end) if rows[i] == _OPTIONS_H)
    except ValueError:   # max() of nothing, too
        return None
    if not all(row.startswith("- ") or not row.strip() for row in rows[start + 1:end] + rows[end + 1:]):
        return None      # what follows them is not a list: headings of the objective's own
    keyed = {line.split(":", 1)[0]: line for line in lines}
    section = rows[start + 1:end]
    out, placed = [], set()
    after = next((i for i, row in enumerate(section) if row.strip()), 0)   # with none of the keys: first
    for row in section:
        key = row[2:].split(":", 1)[0] if row.startswith("- ") else None
        if key in keyed:
            row = f"- {keyed[key]}"
            placed.add(key)
            after = len(out) + 1
        out.append(row)
    out[after:after] = [f"- {line}" for key, line in keyed.items() if key not in placed]
    new = "\n".join(rows[:start + 1] + out + rows[end:])
    return new.replace("\n", "\r\n") if crlf else new


def copy_roles(skill_dir: str | os.PathLike, roles_dir: str | os.PathLike) -> list[str]:
    """DL-6: copy ``<skill>/agents/*.md`` to ``<workspace>/roles/`` (byte-identical) on every run,
    so inline agents read their role inside the already-allowed workspace. Each copy goes through a
    temporary file of its own (``atomic_write_bytes``): two prepares that copy at once never write the
    same temporary file, and an agent reads the old role or the new one, never half of one."""
    src = Path(skill_dir) / "agents"
    dst = Path(roles_dir)
    dst.mkdir(parents=True, exist_ok=True)
    names = []
    # the "._<name>.md" files that macOS leaves next to them on some disks are metadata, not roles
    for f in sorted((p for p in src.glob("*.md") if not is_appledouble(p.name)), key=lambda p: p.name.lower()):
        target = dst / f.name
        data = f.read_bytes()
        try:
            same = target.read_bytes() == data
        except OSError:
            same = False
        if not same:
            atomic_write_bytes(target, data)
        names.append(f.name)
    return names


# --- request files ----------------------------------------------------------------------------------

# One request file per call (check_environment.py --paths gives a new name each time): two sessions, or
# two analyses in one, never write the same file. "request-<UTC yyyymmddThhmmssZ>-<6 hex>.md"; the same
# name with ".error" before the extension is one whose prepare failed.
_GENERATED_RE = re.compile(r"request-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}(\.error)?\.md")
REQUEST_MAX_AGE_DAYS = 7    # generated request files older than this are deleted by the next prepare


def new_request_path(home: str | os.PathLike, now: float | None = None) -> Path:
    """A request path of its own for one call, in ``<home>/requests``. Nothing is created."""
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(time.time() if now is None else now))
    return Path(home) / WORKSPACE_DIRS["requests"] / f"request-{stamp}-{secrets.token_hex(3)}.md"


def is_generated_request(name: str) -> bool:
    """``name`` (a file name, not a path) is one of ``new_request_path``."""
    m = _GENERATED_RE.fullmatch(name)
    return bool(m) and not m.group(1)


def in_requests(home: str | os.PathLike, path: str | os.PathLike) -> bool:
    """``path`` is, by its real path, directly inside ``<home>/requests``: neither a link nor a ".." leads
    it somewhere else. Only such a request is ever renamed or deleted."""
    real = os.path.realpath(path)
    folder = os.path.realpath(Path(home) / WORKSPACE_DIRS["requests"])
    return path_id(os.path.dirname(real)) == path_id(folder)


def prune_requests(home: str | os.PathLike, keep: str | os.PathLike | None = None, now: float | None = None) -> list[str]:
    """Delete the generated request files (also the ``.error.md`` ones) last written more than
    ``REQUEST_MAX_AGE_DAYS`` ago: only regular files, only names of the generated pattern, only directly
    inside ``<home>/requests``. ``keep`` (the request of this call) stays. Returns the names deleted; a
    file that cannot be deleted is skipped."""
    folder = Path(home) / WORKSPACE_DIRS["requests"]
    cutoff = (time.time() if now is None else now) - REQUEST_MAX_AGE_DAYS * 86400.0
    spare = os.path.basename(os.fspath(keep)) if keep is not None else None
    removed = []
    try:
        entries = sorted(os.scandir(folder), key=lambda e: e.name)
    except OSError:
        return removed
    for e in entries:
        try:
            if (_GENERATED_RE.fullmatch(e.name) and e.name != spare and e.is_file(follow_symlinks=False)
                    and e.stat(follow_symlinks=False).st_mtime < cutoff):
                os.unlink(e.path)
                removed.append(e.name)
        except OSError:
            continue
    return removed


def _move(src: Path, dst: Path) -> None:
    try:
        os.replace(src, dst)
    except OSError:
        shutil.move(str(src), str(dst))


def settle_request(request: str | os.PathLike, data: bytes, sha256: str, run_dir: str | os.PathLike | None, ok: bool,
                   copy_to_run: bool = False, owned: bool = True) -> str | None:
    """The end of a request that prepare.py read (``data`` and ``sha256``, from ``load_request``) and that
    counted as consumed. The run's copy, ``<run_dir>/request.md``, is written from ``data`` on success and,
    with ``copy_to_run``, on a failure that left a usable run. The file itself is touched only when it is
    ``owned`` (``in_requests``) and still has that hash: deleted on success, renamed to ``<stem>.error<ext>``
    next to it on failure (``pedido.erro.md`` for one still named ``pedido.md``), replacing an older one.
    Returns a warning when the file was left where it is against that rule (it changed after it was read,
    or the system refused), else None."""
    src = Path(request)
    copied = run_dir is not None and (ok or copy_to_run)
    if copied:
        atomic_write_bytes(Path(run_dir) / REQUEST_MD, data)
    if not owned:
        return None
    try:
        if hashlib.sha256(src.read_bytes()).hexdigest() != sha256:
            return (f"the request file {as_posix(src)} changed after it was read: it was left as it is (this "
                    "call used the earlier content" + (", kept in the run folder as request.md)" if copied else ")"))
        if ok:
            src.unlink()
        else:
            tag = ".erro" if src.stem.casefold() == LEGACY_REQUEST_STEM else ".error"
            _move(src, src.with_name(f"{src.stem}{tag}{src.suffix or '.md'}"))
    except FileNotFoundError:
        return None   # gone already: nothing left to settle
    except OSError as exc:
        return f"the request file {as_posix(src)} was left as it is: {exc}"
    return None


def consume_request(request: str | os.PathLike, run_dir: str | os.PathLike | None, ok: bool,
                    copy_to_run: bool = False) -> Path | None:
    """Success: move the request to ``<run_dir>/request.md``. Failure: rename it to
    ``<stem>.error<ext>`` next to it (``pedido.erro.md`` for a request still named ``pedido.md``),
    replacing an older one; with ``copy_to_run`` a copy also goes to the run folder (a video failed
    but the others form a usable run)."""
    src = Path(request)
    if not src.is_file():
        return None
    if ok and run_dir is not None:
        dst = Path(run_dir) / REQUEST_MD
        _move(src, dst)
        return dst
    if copy_to_run and run_dir is not None:
        try:
            shutil.copyfile(src, Path(run_dir) / REQUEST_MD)
        except OSError:
            pass
    tag = ".erro" if src.stem.casefold() == LEGACY_REQUEST_STEM else ".error"
    dst = src.with_name(f"{src.stem}{tag}{src.suffix or '.md'}")
    _move(src, dst)
    return dst


# the names of before the rename, kept with the same parameters for scripts that import them
parse_pedido = parse_request
read_pedido = read_request


def consume_pedido(pedido: str | os.PathLike, run_dir: str | os.PathLike | None, ok: bool,
                   copy_to_run: bool = False) -> Path | None:
    """``consume_request`` under its old name, with the old parameter ``pedido``."""
    return consume_request(pedido, run_dir, ok, copy_to_run)


# --- resume (DL-11) -----------------------------------------------------------------------------------

_LATEST = {"ultimo", "ultima", "latest", "last", "recente", "mais_recente"}
_RUN_ID_RE = re.compile(r"[0-9]{8}-[0-9]{6}-[a-z0-9][a-z0-9-]*")   # new_run: <YYYYMMDD-HHMMSS>-<slug>, never a path
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")          # one plain file name: no separator, no ".."


def is_run_id(ref: str) -> bool:
    """``ref`` has the shape of a whole run_id (``new_run``): not ``latest``, not a prefix, not a path."""
    return bool(_RUN_ID_RE.fullmatch(str(ref)))


def check_run_names(videos: list, old_videos: list) -> None:
    """run.json is a file of the central folder, which anything allowed to write there can change, and a
    resume turns some of its fields into paths it deletes and writes: the video's cache folder
    (``video_key``), its stage folders (``keys``), its progress file (``vid``) and its folder in the run
    (the last name of ``out_dir``). Each one must be a plain name, so that none leads out of the folder it
    belongs to. Raises ValueError (prepare.py: ``inconsistent_run``)."""
    for v, ov in zip(videos, old_videos):
        names = {"video_key": v["video_key"], "out_dir": Path(str(ov["out_dir"])).name,
                 **{f"keys.{stage}": key for stage, key in dict(v["keys"]).items()}}
        if v.get("vid") is not None:
            names["vid"] = v["vid"]
        for field, name in names.items():
            if not (isinstance(name, str) and _NAME_RE.fullmatch(name)):
                raise ValueError(f"{field} is not a plain name: {name!r}")


def _run_ok(d: Path) -> bool:
    try:
        doc = read_json(d / "run.json")
    except (OSError, ValueError):
        return False
    return isinstance(doc, dict) and isinstance(doc.get("workflow_args"), dict)


def find_run(home: str | os.PathLike, ref: str) -> Path:
    """``latest`` (most recent run with a run.json; also ``ultimo``), a run_id (or a unique prefix of one) or a run
    folder path. Raises RunError ``run_not_found``."""
    runs = Path(home) / "runs"
    r = str(ref or "").strip().strip('"').strip("'")
    if not r or fold(r) in _LATEST:
        cands = sorted((d for d in runs.iterdir() if d.is_dir()), key=lambda d: d.name, reverse=True) if runs.is_dir() else []
        for d in cands:
            if _run_ok(d):
                return d
        raise RunError("run_not_found", f"no run with run.json in {as_posix(runs)}")
    if any(c in r for c in "/\\:"):
        hits = [p for p in resolve_unicode_paths(r) if p.is_dir()]
        if len(hits) == 1 and _run_ok(hits[0]):
            return hits[0]
        raise RunError("run_not_found", f"invalid run folder or no run.json: {r}")
    exact = runs / r
    if exact.is_dir():
        if _run_ok(exact):
            return exact
        raise RunError("run_not_found", f"run {r} has no run.json with workflow_args (did its prepare fail?)")
    pref = [d for d in (runs.iterdir() if runs.is_dir() else []) if d.is_dir() and d.name.startswith(r) and _run_ok(d)]
    if len(pref) == 1:
        return pref[0]
    if len(pref) > 1:
        raise RunError("run_not_found", f"{r!r} is a prefix of {len(pref)} runs: " + ", ".join(sorted(d.name for d in pref)[:5]))
    raise RunError("run_not_found", f"run {r!r} not found in {as_posix(runs)}")


def _discard(out_dir: Path, stamp: str) -> list[tuple[Path, Path]]:
    """The moves of non-empty prompts/ and reports/ to _descartado/<stamp>/ (no ledger: start over)."""
    moves = []
    for name in ("prompts", "reports"):
        src = out_dir / name
        if src.is_dir() and any(src.iterdir()):
            dst_root = out_dir / "_descartado" / stamp
            dst = dst_root / name
            n = 2
            while dst.exists():
                dst = dst_root / f"{name}-{n}"
                n += 1
            moves.append((src, dst))
    return moves


def _settle_final(folder: Path, remains: bool, label: str = "") -> tuple[bool, list[str], list[tuple[Path, Path]]]:
    """Is the final report of ``folder`` (a video's out_dir, or the run root for the combined one)
    done, once the moves it returns are made? Returns (exists, actions, moves).

    With work left (``remains``) the final goes to ``relatorio.anterior.md`` and the answer is
    False. A legacy ``report.md`` counts as the final too: with work left it is backed up the same
    way (as ``report.anterior.md`` when a ``relatorio.md`` was there as well); with nothing left it
    goes to ``relatorio.md``, the path the Workflow derives for a skipped video and the CROSS."""
    new, old = folder / FINAL_MD, folder / LEGACY_FINAL_MD
    tag = f" {label}" if label else ""
    actions: list[str] = []
    moves: list[tuple[Path, Path]] = []
    if remains:
        backup = BACKUP_MD
        for src in (new, old):
            if src.is_file():
                moves.append((src, folder / backup))
                actions.append(f"{src.name}{tag} -> {backup}")
                backup = LEGACY_BACKUP_MD
        return False, actions, moves
    if not new.is_file() and old.is_file():
        moves.append((old, new))
        actions.append(f"{LEGACY_FINAL_MD}{tag} -> {FINAL_MD} (new name of the final report)")
    return bool(moves) or new.is_file(), actions, moves


def apply_moves(moves: list[tuple[Path, Path]]) -> None:
    """Make the moves of ``plan_video`` or ``plan_combined``, in order (the destination's folder first)."""
    for src, dst in moves:
        dst.parent.mkdir(parents=True, exist_ok=True)
        _move(src, dst)


# The last non-empty line of a batch report (agents/video-analysis-analyst.md): "Coverage: full" or
# "Coverage: partial (<reason>)", in English whatever the language of the report. Case and the Markdown
# marks a model may put around it (**, _, `, a bullet) do not matter.
_COVERAGE_RE = re.compile(r"coverage\s*:\s*(full|partial)(?:\s*\(.*\))?\s*\.?", re.I | re.S)


def report_coverage(path: str | os.PathLike) -> str | None:
    """What a batch report says of its coverage: ``"full"`` or ``"partial"`` (its coverage line), ``""``
    (a report without that line) or None (no report: missing, empty or unreadable)."""
    try:
        text = Path(path).read_bytes().decode("utf-8", "replace")
    except OSError:
        return None
    lines = [line for line in text.splitlines() if line.strip()]   # "\r\n" as well
    if not lines:
        return None
    m = _COVERAGE_RE.fullmatch(re.sub(r"[*_`]", "", lines[-1]).strip().lstrip(">-+ \t"))
    return m.group(1).lower() if m else ""


def _spans(batches: list[int]) -> str:
    """[1, 2, 3, 5] -> "1-3, 5"."""
    out: list[list[int]] = []
    for n in batches:
        if out and n == out[-1][1] + 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in out)


def coverage_warning(batches: list[int]) -> str:
    """The warning of a resume whose earlier reports have no coverage line (a run made before it)."""
    return (f"coverage of batches {_spans(batches)} unknown: their reports were written before the coverage line "
            "existed, so whether they saw every image is not known")


def plan_video(out_dir: str | os.PathLike, n_batches: int, max_batches: int | None, stamp: str,
               legacy: bool = False) -> dict:
    """``resume_video`` without touching anything: the state the video will have once the moves under
    ``"moves"`` (``[(src, dst)]``, for ``apply_moves``) are made and its folder is scaffolded, which the
    caller does only after its own checks passed.

    With a ledger, a batch has a report when ``reports/batch_NNN.md`` is not empty and ends with the
    analyst's coverage line (``report_coverage``); in a run made before that line (``legacy``: run.json
    without ``coverage_line``), when it is not empty. ``todo_batches`` lists the others, up to ``last``: the
    batches the Workflow analyses, and only those. ``earlier_partial`` lists the batches whose report says
    ``Coverage: partial``; ``unknown_coverage``, those of a legacy run without the line."""
    out = Path(out_dir)
    last = min(n_batches, max_batches) if max_batches else n_batches
    actions: list[str] = []
    ledger = (out / "ledger.md").is_file()
    todo: list[int] = []
    partial: list[int] = []
    unknown: list[int] = []
    if not ledger:
        moves = _discard(out, stamp)
        actions += [f"no ledger: moved to {as_posix(dst)}" for _, dst in moves]
        todo = list(range(1, last + 1))
    else:
        moves = []
        for n in range(1, last + 1):
            coverage = report_coverage(out / "reports" / f"batch_{n:03d}.md")
            if coverage == "partial":
                partial.append(n)
            elif coverage == "" and legacy:
                unknown.append(n)
            elif coverage != "full":
                todo.append(n)
                if coverage == "":
                    actions.append(f"reports/batch_{n:03d}.md has no coverage line: analysed again")
    start = todo[0] if todo else last + 1
    remains = bool(todo)
    final_exists, settled, final_moves = _settle_final(out, remains)
    actions += settled
    # without a ledger, a prompts/ with files goes to _descartado/: no prompt is left
    prompt = remains and ledger and (out / "prompts" / f"batch_{start:03d}.md").is_file()
    return {"start_batch": start, "last": last, "ledger_exists": ledger, "start_prompt_exists": bool(prompt),
            "final_exists": final_exists, "remaining": 0 if final_exists else len(todo),
            "todo_batches": todo, "earlier_partial": partial, "unknown_coverage": unknown,
            "actions": actions, "moves": moves + final_moves}


def resume_video(out_dir: str | os.PathLike, n_batches: int, max_batches: int | None, stamp: str,
                 legacy: bool = False) -> dict:
    """Resume state of one video (DL-11), applying the file moves it implies (``plan_video``, then
    ``apply_moves`` and ``scaffold_video``).

    Returns ``{"start_batch", "last", "ledger_exists", "start_prompt_exists", "final_exists",
    "remaining", "todo_batches", "earlier_partial", "unknown_coverage", "actions"}``: ``todo_batches`` are
    the batches up to ``last`` without a report (``plan_video``), ``start_batch`` the first of them
    (``last + 1`` when none is missing) and ``remaining`` how many; ``final_exists`` only when
    ``relatorio.md`` (or a legacy ``report.md``, renamed to it) exists and no batch remains.
    """
    st = plan_video(out_dir, n_batches, max_batches, stamp, legacy)
    apply_moves(st.pop("moves"))
    scaffold_video(out_dir)
    return st


def plan_combined(run_dir: str | os.PathLike, states: list[dict]) -> tuple[bool, list[str], list[tuple[Path, Path]]]:
    """``resume_combined`` without touching anything: (combined_exists, actions, moves for ``apply_moves``)."""
    remains = len(states) > 1 and any(not s["final_exists"] for s in states)
    return _settle_final(Path(run_dir), remains, "combined")


def resume_combined(run_dir: str | os.PathLike, states: list[dict]) -> tuple[bool, list[str]]:
    """The run-root relatorio.md (combined): moved to relatorio.anterior.md when there are 2+ videos
    and any of them will run; otherwise, if it exists, the CROSS is skipped. A legacy report.md counts
    as it (``_settle_final``). Returns (combined_exists, actions)."""
    exists, actions, moves = plan_combined(run_dir, states)
    apply_moves(moves)
    return exists, actions


def estimate_agents(states: list[dict], curation: str = WORKFLOW_DEFAULTS["curation"]) -> int:
    """DL-12: Σ(R + 2) over the videos that will run (R = batches left to analyse, ``todo_batches``: INIT,
    analysts, FINAL; R + 1 on resume, when the ledger exists and there is no INIT), or Σ(2·R + 1) with
    curation "batches" (a NEXT before each batch but the first), plus 1 for the CROSS when the run has more
    than one video. First attempts only. Same count as the Workflow's guard."""
    def per(s: dict) -> int:
        r = int(s.get("remaining") or 0)
        return 2 * r + 1 if curation == "batches" else r + (1 if s.get("ledger_exists") else 2)
    total = sum(0 if s.get("final_exists") else per(s) for s in states)
    return total + (1 if len(states) > 1 else 0)


# --- workflow_args ------------------------------------------------------------------------------------

def build_workflow_args(*, run_id: str, run_dir: str | os.PathLike, roles_dir: str | os.PathLike, roles_mode: str,
                        language: str, options: dict, combined_exists: bool, videos: list[dict]) -> dict:
    """workflow_args v1 (plan, unified contract item 1); every path absolute with "/".

    ``videos`` items: slug, title, duration_s, n_frames, batches_dir, out_dir, batch_images and
    the resume fields (start_batch, ledger_exists, start_prompt_exists, final_exists, todo_batches,
    earlier_partial; without todo_batches, from start_batch to the last batch of the run).
    """
    def todo(v: dict) -> list[int]:
        if "todo_batches" in v:
            return [int(n) for n in v["todo_batches"]]
        n, mb = len(v["batch_images"]), options.get("max_batches")
        return [] if v.get("final_exists") else list(range(int(v.get("start_batch", 1)), (min(n, mb) if mb else n) + 1))

    run_dir = as_posix(os.path.abspath(run_dir))
    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "run_dir": run_dir,
        "objective_path": f"{run_dir}/objective.md",
        "roles_dir": as_posix(os.path.abspath(roles_dir)),
        "roles_mode": roles_mode,
        "language": language,
        "options": {"max_batches": options.get("max_batches"), "max_parallel_videos": options["max_parallel_videos"],
                    "analyst_effort": options["analyst_effort"], "curator_effort": options["curator_effort"],
                    "curation": options.get("curation") or WORKFLOW_DEFAULTS["curation"]},
        "combined_exists": bool(combined_exists),
        "videos": [{
            "slug": v["slug"],
            "title": v["title"],
            "duration": fmt_hms(v["duration_s"], 0),
            "n_frames": int(v["n_frames"]),
            "batches_dir": as_posix(os.path.abspath(v["batches_dir"])),
            "out_dir": as_posix(os.path.abspath(v["out_dir"])),
            "batch_images": [int(n) for n in v["batch_images"]],
            "start_batch": int(v.get("start_batch", 1)),
            "ledger_exists": bool(v.get("ledger_exists", False)),
            "start_prompt_exists": bool(v.get("start_prompt_exists", False)),
            "final_exists": bool(v.get("final_exists", False)),
            "todo_batches": todo(v),
            "earlier_partial": [int(n) for n in v.get("earlier_partial", [])],
        } for v in videos],
    }
