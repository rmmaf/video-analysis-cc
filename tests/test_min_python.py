"""Python 3.10 is the minimum that README.md and setup.md promise; these tests hold the code to it.

- The typed dictionaries of va/contracts.py. ``typing.NotRequired`` came with Python 3.11, so a key that may be
  absent lives in a class of its own with ``total=False``. FROZEN has every key of every dictionary, in order,
  and which of them are optional, as they were with NotRequired.
- Nothing newer than 3.10. Every .py file of the skill is read with the grammar of 3.10 and searched for the
  names of NEWER; under an explicit ``if sys.version_info >= (3, N):`` a name of that Python is allowed, as in
  cache.rmtree_robust. A static search sees neither the methods of an object (Path.walk, exc.add_note) nor a
  function that accepts more than it used to: for those there is the CI job that runs this suite on 3.10.
- The gate. An entry script run by an older Python (Apple's /usr/bin/python3 is 3.9) prints the python line of
  check_environment.py, as [MISSING], and exits; it used to stop in a traceback. The old Python reads the whole
  script first and runs what comes before the gate: both are checked here. The gate itself runs under a
  ``sys.version_info`` that says 3.9 and 3.8, because those Pythons are not installed everywhere.
"""
import ast
import importlib
import importlib.util
import inspect
import io
import json
import os
import site
import subprocess
import sys
import tokenize
import typing
from pathlib import Path

import pytest

import prepare
import va
from va import contracts, environment

ROOT = Path(__file__).resolve().parent.parent


def _source(path):
    return (ROOT / path).read_text(encoding="utf-8")


# --- the typed dictionaries ---------------------------------------------------------------------------------

# name: (its keys, in the order of __annotations__; the optional ones). Read from contracts.py while it still had
# typing.NotRequired. A key that is added, removed, moved or made optional changes a JSON contract: then this
# table changes with it, and reference/contracts.md.
FROZEN = {
    "VideoMeta": ("path title key duration_s width height fps_avg vfr codec", ""),
    "FrameChange": ("frac bbox blobs", ""),
    "FrameEntry": ("id file start end captured_at sample kind same_as change hot_frac bytes tokens origin reencoded",
                   "origin reencoded"),
    "HotSegment": ("start end frac bbox cells", ""),
    "Density": ("frames_per_min max_per_min max_window", ""),
    "SuggestedIgnore": ("region explains", ""),
    "MaskedBlock": ("frame start end bbox observed", ""),
    "FramesDoc": ("schema algo_version video range sample_fps n_samples analysis_size output_size frames_dir params "
                  "frames n_unique hot_segments density suggested_ignore warnings masked_blocks",
                  "masked_blocks"),
    "VttInfo": ("path sha1 style language", ""),
    "CueStats": ("raw kept merged_dupes merged_rolling split_long extended_fast dropped_empty overlaps nonmonotonic",
                 ""),
    "Speaker": ("tag name cues talk_s", ""),
    "Cue": ("id start end spk text approx src utt", ""),
    "CuesDoc": ("schema parser_version vtt offset_s stats speakers cues", ""),
    "TimelineFrame": ("id start end cues", ""),
    "TimelineBatch": ("id frames", ""),
    "TimelineDoc": ("schema frames cue_frames batches", "schema"),
    "BatchTokens": ("images text sheet", ""),
    "BatchIndexEntry": ("n id frames t n_frames cues chars over_budget est_tokens md json sheet", ""),
    "BatchesDoc": ("schema n_batches params batches", "schema"),
    "BatchNeighbor": ("id t", ""),
    "BatchVideo": ("title key duration_s", ""),
    "BatchSpeaker": ("tag name", ""),
    "BatchFrame": ("id path start end captured_at kind same_as cues new_cues", ""),
    "BatchCue": ("id start end spk text approx cont", ""),
    "BatchDoc": ("schema video batch prev next speakers frames cues", "schema"),
    "SummaryTokens": ("frames sheets text", ""),
    "SummaryPaths": ("frames_dir batches_dir frames_json cues_json timeline_json transcript_md batches_json", ""),
    "SummaryDoc": ("schema title video_path vtt_path video_key duration_s range resolution fps_avg vfr output_size "
                   "sample_fps n_samples n_frames n_unique frames_per_min kinds n_cues n_speakers language cue_style "
                   "n_batches batches est_tokens paths warnings",
                   "schema"),
    "WorkflowOptions": ("max_batches max_parallel_videos analyst_effort curator_effort curation curator_model "
                        "analyst_model",
                        "curation curator_model analyst_model"),
    "WorkflowVideo": ("slug title duration n_frames batches_dir out_dir batch_images start_batch ledger_exists "
                      "start_prompt_exists final_exists todo_batches earlier_partial",
                      ""),
    "WorkflowArgs": ("schema_version run_id run_dir objective_path roles_dir roles_mode language options "
                     "combined_exists videos",
                     ""),
    "PrepareEstimate": ("batches agents seconds", ""),
    "PrepareEnv": ("permissions_ok agents_current workflow_current", ""),
    "PrepareWebcam": ("state scan spans path seconds estimate_s detail", ""),
    "PrepareVideo": ("schema title video_path vtt_path video_key duration_s range resolution fps_avg vfr output_size "
                     "sample_fps n_samples n_frames n_unique frames_per_min kinds n_cues n_speakers language "
                     "cue_style n_batches batches est_tokens paths warnings vid cache_hit timing_s webcam_timeline",
                     "schema"),
    "PrepareOutput": ("ok mode version home run_id run_dir json_path script_path videos estimate env workflow_args "
                      "errors warnings",
                      ""),
    "PrepareErrorBody": ("code detail", ""),
    "PrepareError": ("ok error", ""),
}


def test_typed_dicts_keep_their_keys():
    found = {name: obj for name, obj in vars(contracts).items() if typing.is_typeddict(obj)}
    assert sorted(name for name in found if not name.startswith("_")) == sorted(FROZEN)   # _Name: half of a pair
    for name, (keys, optional) in FROZEN.items():
        td, keys, optional = found[name], keys.split(), optional.split()
        assert list(td.__annotations__) == keys, name
        assert td.__optional_keys__ == frozenset(optional), name
        assert td.__required_keys__ == frozenset(keys) - frozenset(optional), name
        assert contracts._required(td) == tuple(k for k in keys if k not in optional), name   # the validators' view


# --- nothing newer than 3.10 --------------------------------------------------------------------------------

FLOOR = (3, 10)
# What the Pythons after 3.10 brought, under the version that brought it: "module", "module.name",
# "builtins.Name" and "module.function(keyword=)", this last one searched by the keyword alone, in any call.
# Only what Python 3.10 lacks belongs here: test_newer_is_honest checks every entry against the Python that runs
# the tests, so the list is proven on each version of the CI.
NEWER = {
    (3, 11): """tomllib typing.NotRequired typing.Required typing.Self typing.LiteralString typing.Never
                typing.TypeVarTuple typing.Unpack typing.assert_never typing.assert_type typing.reveal_type
                typing.dataclass_transform enum.StrEnum enum.ReprEnum enum.verify enum.member enum.nonmember
                asyncio.TaskGroup asyncio.timeout asyncio.Runner asyncio.Barrier datetime.UTC contextlib.chdir
                hashlib.file_digest math.cbrt math.exp2 operator.call re.NOFLAG sys.exception locale.getencoding
                logging.getLevelNamesMapping builtins.ExceptionGroup builtins.BaseExceptionGroup
                subprocess.Popen(process_group=)""",
    (3, 12): """typing.override typing.TypeAliasType itertools.batched math.sumprod random.binomialvariate
                os.path.isjunction os.path.splitroot calendar.Month calendar.Day types.get_original_bases
                shutil.rmtree(onexc=) tempfile.NamedTemporaryFile(delete_on_close=)""",
    (3, 13): """typing.ReadOnly typing.TypeIs typing.NoDefault warnings.deprecated copy.replace math.fma
                os.process_cpu_count queue.ShutDown glob.translate base64.z85encode
                builtins.PythonFinalizationError""",
    (3, 14): "annotationlib compression",
}
SINCE = {entry: version for version, entries in NEWER.items() for entry in entries.split()}
KEYWORDS = {entry[:-2].split("(")[1]: entry for entry in SINCE if entry.endswith("=)")}


def _aliases(tree):
    """What each imported name stands for: {"np": "numpy", "path": "os.path", "NR": "typing.NotRequired"}."""
    names = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                names[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and not node.level:
            for a in node.names:
                names[a.asname or a.name] = f"{node.module}.{a.name}"
    return names


def _dotted(node, aliases):
    """"typing.Self" for ``typing.Self``, for ``t.Self`` after ``import typing as t`` and for a ``Self`` imported
    from typing; None for what is not a name reached through an import."""
    if isinstance(node, ast.Name):
        return aliases.get(node.id)
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value, aliases)
        return base and f"{base}.{node.attr}"
    return None


def _guard(test, aliases):
    """The version an ``if`` asks for and the branch that only runs from it on: ((3, N), "body") for
    ``sys.version_info >= (3, N)`` and ((3, N), "orelse") for ``sys.version_info < (3, N)``, with or without a
    slice of version_info. Any other test is no guard: (FLOOR, None)."""
    if isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], (ast.GtE, ast.Lt)):
        left, right = test.left, test.comparators[0]
        if isinstance(left, ast.Subscript) and isinstance(left.slice, ast.Slice):
            left = left.value
        if _dotted(left, aliases) == "sys.version_info" and isinstance(right, ast.Tuple):
            version = tuple(e.value for e in right.elts[:2] if isinstance(e, ast.Constant) and type(e.value) is int)
            if len(version) == 2:
                return version, "body" if isinstance(test.ops[0], ast.GtE) else "orelse"
    return FLOOR, None


def _uses(node, aliases, own):
    """The entries of NEWER that ``node`` itself uses. ``own``: the names the file defines or imports."""
    if isinstance(node, ast.Import):
        found = [a.name.split(".")[0] for a in node.names]
    elif isinstance(node, ast.ImportFrom) and not node.level:
        found = [node.module.split(".")[0]] + [f"{node.module}.{a.name}" for a in node.names]
    elif isinstance(node, ast.Attribute):
        found = [_dotted(node, aliases)]
    elif isinstance(node, ast.Name) and node.id not in own:
        found = [f"builtins.{node.id}"]
    elif isinstance(node, ast.Call):
        found = [KEYWORDS.get(k.arg) for k in node.keywords]
    else:
        found = []
    return [entry for entry in found if entry in SINCE]


def _names(tree):
    """(line, entry) for each use of an entry of NEWER outside a guard of its version."""
    aliases, own, found = _aliases(tree), set(), []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            own.add(node.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            own.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            own.update(a.asname or a.name.split(".")[0] for a in node.names)

    def visit(node, allowed):
        found.extend((node.lineno, entry) for entry in _uses(node, aliases, own) if SINCE[entry] > allowed)
        version, branch = _guard(node.test, aliases) if isinstance(node, (ast.If, ast.IfExp)) else (FLOOR, None)
        for field, value in ast.iter_fields(node):
            inner = max(allowed, version) if field == branch else allowed
            for child in value if isinstance(value, list) else [value]:
                if isinstance(child, ast.AST):
                    visit(child, inner)

    visit(tree, FLOOR)
    return found


def _starred(tree):
    """(line, what) for ``a[*b]`` and ``*args: *Ts`` (Python 3.11), which ast.parse accepts for any
    feature_version. ``a[(*b, 1)]`` is as old as tuples: there the tuple starts before its first item."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Tuple) and node.slice.elts:
            first = node.slice.elts[0]
            if (first.lineno, first.col_offset) == (node.slice.lineno, node.slice.col_offset) and any(
                    isinstance(e, ast.Starred) for e in node.slice.elts):
                found.append((node.lineno, "starred index (Python 3.11)"))
        elif isinstance(node, ast.arguments) and node.vararg and isinstance(node.vararg.annotation, ast.Starred):
            found.append((node.vararg.lineno, "starred annotation (Python 3.11)"))
    return found


def _fstrings(source):
    """(line, what) for what PEP 701 (Python 3.12) allowed between the braces of an f-string: a quote of the
    string itself, a backslash, a comment and, unless the string is triple-quoted, a line break. ast.parse
    accepts all of it for any feature_version, so the tokens are read; before 3.12 an f-string is one token,
    and the grammar itself refuses these. Not seen: a line continued with a backslash between the braces and
    a format spec nested three deep."""
    if sys.version_info < (3, 12):
        return []
    found, quotes = [], []                  # quotes: the quote of each f-string that is open around the token
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type == tokenize.FSTRING_END:
            quotes.pop()
        around = quotes[:-1] if tok.type == tokenize.FSTRING_MIDDLE else quotes   # its own text is not "between"
        if around:
            what = ("comment" if tok.type == tokenize.COMMENT else
                    "backslash" if "\\" in tok.string else
                    "quote of its own" if any(q in tok.string for q in around) else
                    "line break" if min(map(len, around)) == 1 and (tok.type == tokenize.NL or "\n" in tok.string)
                    else None)
            if what:
                found.append((tok.start[0], f"f-string with a {what} between its braces (Python 3.12)"))
        if tok.type == tokenize.FSTRING_START:
            quotes.append(tok.string.lstrip("fFrRbBuU"))
    return found


def newer_than_floor(source):
    """What ``source`` has that Python 3.10 does not, as (line, what)."""
    try:
        tree = ast.parse(source, feature_version=FLOOR)
    except SyntaxError as exc:                      # except*, the type statement, generic classes and functions
        return [(exc.lineno, f"syntax: {exc.msg}")]
    names = [(line, "%s (Python %d.%d)" % (entry, *SINCE[entry])) for line, entry in _names(tree)]
    return sorted(names + _starred(tree) + _fstrings(source))


def _python_files():
    """The .py files of the skill: the two verifier scripts, scripts/ and tests/."""
    return sorted([*ROOT.glob("*.py"), *(ROOT / "scripts").rglob("*.py"), *(ROOT / "tests").rglob("*.py")])


def test_nothing_newer_than_python_3_10():
    """As extract.py had it: ``shutil.rmtree(onexc=...)`` at the end of every extraction, which Python 3.10 and
    3.11 refuse, and contracts.py with ``typing.NotRequired``, which 3.10 does not have."""
    files = _python_files()
    assert {"check_environment.py", "scripts/prepare.py", "scripts/va/extract.py", "tests/test_min_python.py"} <= {
        f.relative_to(ROOT).as_posix() for f in files}
    found = [f"{f.relative_to(ROOT).as_posix()}:{line}: {what}"
             for f in files for line, what in newer_than_floor(f.read_text(encoding="utf-8"))]
    assert not found, "\n".join(found)


def _resolve(dotted):
    obj = importlib.import_module(dotted.split(".")[0])
    for name in dotted.split(".")[1:]:
        obj = getattr(obj, name)
    return obj


def _in_this_python(entry):
    if entry.endswith("=)"):
        function, keyword = entry[:-2].split("(")
        return keyword in inspect.signature(_resolve(function)).parameters
    if "." not in entry:
        return entry in sys.stdlib_module_names
    try:
        _resolve(entry)
    except AttributeError:
        return False
    return True


def test_newer_is_honest():
    """Every entry of NEWER exists in this Python exactly when this Python is the version it is listed under, or
    a later one. On 3.10 none exists: the list has nothing that 3.10 has."""
    assert min(NEWER) > FLOOR == va.MIN_PYTHON
    here = sys.version_info[:2]
    assert [entry for entry, version in SINCE.items() if _in_this_python(entry) != (here >= version)] == []


GUARDED = "import shutil, sys\nif sys.version_info >= (3, 12):\n    {new}\nelse:\n    {old}\n"
NOT_IN_3_10 = [     # (source, what the search says of it; "" where the words depend on the Python that reads it)
    ("from typing import NotRequired, TypedDict\n", "typing.NotRequired"),          # contracts.py, as it was
    ("import typing as t\ndef f(self) -> t.Self: ...\n", "typing.Self"),
    ("import shutil\nshutil.rmtree(p, onexc=h)\n", "shutil.rmtree(onexc=)"),        # extract.py, as it was
    (GUARDED.format(new="pass", old="shutil.rmtree(p, onexc=h)"), "shutil.rmtree(onexc=)"),      # the wrong branch
    ("import sys\nif sys.version_info >= (3, 11):\n    from itertools import batched\n", "itertools.batched"),
    ("try:\n    import tomllib\nexcept ImportError:\n    tomllib = None\n", "tomllib"),    # no version check
    ("import sys\nx = 1 if sys.version_info < (3, 11) else 2\nimport tomllib\n", "tomllib"),
    ("from os import path\npath.isjunction(p)\n", "os.path.isjunction"),
    ("import datetime as dt\nnow = dt.datetime.now(dt.UTC)\n", "datetime.UTC"),
    ("try:\n    pass\nexcept ExceptionGroup:\n    pass\n", "builtins.ExceptionGroup"),
    ("import compression.zstd\n", "compression"),
    ("try:\n    pass\nexcept* ValueError:\n    pass\n", ""),
    ("type Pair = tuple[int, int]\n", ""),
    ("def first[T](items: list[T]) -> T:\n    return items[0]\n", ""),
    ("x = a[*b]\n", ""),
    ("def f(*args: *Ts): ...\n", ""),
    ('x = f"{d["k"]}"\n', ""),
    ("x = f\"{'\\n'.join(a)}\"\n", ""),
    ('x = f"{a +\n b}"\n', ""),
    ("x = f'''{a  # why\n}'''\n", ""),
    ("x = f'{f\"{f'{1}'}\"}'\n", ""),
]
IN_3_10 = [
    GUARDED.format(new="shutil.rmtree(p, onexc=h)", old="shutil.rmtree(p, onerror=g)"),          # cache.rmtree_robust
    "import sys\nif sys.version_info < (3, 11):\n    tomllib = None\nelse:\n    import tomllib\n",
    "import datetime, sys\nUTC = datetime.UTC if sys.version_info[:2] >= (3, 11) else datetime.timezone.utc\n",
    "from typing import ParamSpec, TypeAlias, TypedDict\nfrom datetime import datetime\nnow = datetime.now()\n",
    "match command:\n    case [name, *rest]:\n        pass\n",
    "with (open(a) as f, open(b) as g):\n    pass\n",
    "def f(x: int | None = None, *rest: str) -> list[str]: ...\n",
    "class ExceptionGroup(Exception):\n    pass\nraise ExceptionGroup()\n",
    "def rmtree(path, onexc=None): ...\nx = a[(*b, 1)]\ny = a[1, 2]\n",
    "x = f\"{d['k']!r:>{w}} {'a' 'b'}\" f'{d[\"k\"]}'\n",
    'x = f"""{d["k"]} {a +\n b} \\n"""\n',
    "x = rf\"\\d{n}\" f\"\\t{n:\\t>4}\" f'{f\"{n}\"}'\n",
]


@pytest.mark.parametrize("source, what", NOT_IN_3_10)
def test_the_search_finds(source, what):
    found = newer_than_floor(source)
    assert found and all(what in said for _line, said in found), found


@pytest.mark.parametrize("source", IN_3_10)
def test_the_search_accepts(source):
    assert newer_than_floor(source) == []


# --- the gate -----------------------------------------------------------------------------------------------

GATED = ("check_environment.py", "scripts/prepare.py", "scripts/transcribe.py", "scripts/calibrate.py")
OLD = [(3, 9, 6), (3, 8, 10)]       # Apple's /usr/bin/python3 and the python3 of Ubuntu 20.04
AFTER_3_8 = {"zoneinfo", "graphlib"} | {entry for entry in SINCE if "." not in entry}     # modules 3.8 lacks


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_old_python_line():
    line = va.old_python((3, 9, 6, "final", 0), "/usr/bin/python3")
    detail = va.old_python((3, 9, 6), "/usr/bin/python3", label=False)
    assert detail == "Python 3.9.6 (/usr/bin/python3): the skill needs 3.10 or newer"
    assert line == f"[MISSING] python             {detail}  -> setup.md, step 1 (tools)"
    verifier = _load("check_environment_min_python", "check_environment.py")
    assert line == verifier.line("missing", "python", detail, verifier.STEPS["python"])    # its own python line
    assert "Python 3.8.10 (C:\\Python38\\python.exe)" in va.old_python((3, 8, 10), "C:\\Python38\\python.exe")
    for enough in ((3, 10, 0), (3, 10, 0, "beta", 1), (3, 11, 9), (3, 14, 0), (4, 0, 0)):
        assert va.old_python(enough, "/usr/bin/python3") is None
    assert va.old_python() is None                                  # the Python that runs the tests
    # a user name with an accent: the line prints before setup_console(), so it must stay ASCII
    assert va.old_python((3, 9, 6), "/home/joão/bin/python3").isascii()
    assert "(?)" in va.old_python((3, 9, 6), "")                    # sys.executable can be empty
    assert va.MIN_PYTHON == environment.MIN_PYTHON == (3, 10)


def _parenthesized_with(source):
    """Lines with ``with (a as b, c as d):``, which Python 3.8 cannot read (3.9 can; official in 3.10)."""
    toks = [t for t in tokenize.generate_tokens(io.StringIO(source).readline)
            if t.type not in (tokenize.NL, tokenize.COMMENT)]
    found = []
    for i, tok in enumerate(toks[:-1]):
        if (tok.type, tok.string) == (tokenize.NAME, "with") and toks[i + 1].string == "(":
            depth, j, has_as = 0, i + 1, False
            while True:
                kind, text = toks[j].type, toks[j].string
                depth += (kind == tokenize.OP and text in "([{") - (kind == tokenize.OP and text in ")]}")
                has_as = has_as or (depth == 1 and (kind, text) == (tokenize.NAME, "as"))
                if depth == 0:
                    break
                j += 1
            if has_as and toks[j + 1].string == ":":
                found.append(tok.start[0])
    return found


def _in_python_3_8(module):
    top = module.split(".")[0]
    return top in sys.stdlib_module_names and top not in AFTER_3_8


def _not_for_python_3_8(statements):
    """Among ``statements`` and those inside their ``if``: what is not the docstring, an import from the standard
    library as Python 3.8 has it, ``import va`` (the package alone), a plain assignment or a call."""
    bad = []
    for node in statements:
        if isinstance(node, ast.If):
            bad += _not_for_python_3_8(node.body + node.orelse)
        elif isinstance(node, ast.Import):
            bad += [ast.unparse(node) for a in node.names if a.name != "va" and not _in_python_3_8(a.name)]
        elif isinstance(node, ast.ImportFrom):
            bad += [] if not node.level and _in_python_3_8(node.module) else [ast.unparse(node)]
        elif not isinstance(node, (ast.Assign, ast.Expr)):
            bad.append(ast.unparse(node).splitlines()[0])
    return bad


@pytest.mark.parametrize("path", GATED)
def test_what_runs_before_the_gate_runs_on_python_3_8(path):
    """Down to its gate, an entry script has only what an old Python runs. No annotation is evaluated there
    (``str | None`` is a TypeError before 3.10, ``list[str]`` before 3.9), and no module of va, numpy or Pillow
    is imported: those come after the gate."""
    source = _source(path)
    body = ast.parse(source).body
    (at,) = [i for i, node in enumerate(body)                       # the gate, once, and at the top level
             if isinstance(node, ast.If) and ast.unparse(node.test) == "va.old_python()"]
    gate = body[at]
    assert ast.unparse(gate.body[-1]).startswith("sys.exit(") and not gate.orelse       # nothing runs after it
    assert _not_for_python_3_8(body[:at] + gate.body) == []
    ast.parse("".join(source.splitlines(keepends=True)[:gate.end_lineno]), feature_version=(3, 8))


@pytest.mark.parametrize("path", GATED + ("scripts/va/__init__.py",))
def test_an_old_python_can_read_the_whole_file(path):
    """Python compiles a file before it runs its first line. One ``match`` or one ``with (a as b, c as d):``
    anywhere in an entry script, and 3.9 or 3.8 stops in a SyntaxError before the gate: such code belongs in a
    module of va/, which the script imports after the gate."""
    source = _source(path)
    ast.parse(source, feature_version=(3, 8))
    assert _parenthesized_with(source) == []


def test_the_search_for_a_parenthesized_with():
    assert _parenthesized_with("with (open(a) as f, open(b) as g):\n    pass\n"
                               "async def f():\n    async with (a as b):\n        pass\n"
                               "with (a, b), (c) as d, e:\n    pass\nwith (open(a)) as f:\n    pass\n") == [1, 4]


def test_the_package_runs_on_python_3_8():
    """scripts/va/__init__.py runs before the gate, all of it: data, ``old_python`` and nothing to evaluate that
    an old Python lacks."""
    tree = ast.parse(_source("scripts/va/__init__.py"))
    imports = [node for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))]
    assert _not_for_python_3_8(imports) == []
    assert [node.lineno for node in ast.walk(tree) if isinstance(node, ast.AnnAssign)
            or getattr(node, "annotation", None) or getattr(node, "returns", None)] == []


SIMULATE = '''
import json, os, runpy, sys


class Version(tuple):               # sys.version_info: a tuple that also answers by name
    major, minor, micro, releaselevel, serial = (property(lambda self, i=i: self[i]) for i in range(5))


version, script, report = json.loads(sys.argv[1]), sys.argv[2], sys.argv[3]
sys.version_info = Version(version + ["final", 0])
sys.argv = [script] + sys.argv[4:]
sys.path.insert(0, os.path.dirname(script))     # as when the script is the command itself
try:
    runpy.run_path(script, run_name="__main__")
finally:
    with open(report, "w", encoding="utf-8") as fh:
        json.dump({"executable": sys.executable, "modules": sorted(sys.modules)}, fh)
'''


@pytest.fixture
def as_python(tmp_path):
    """run(version, script, *args) -> (the finished process, the script's sys.executable, its sys.modules). The
    script runs as ``__main__`` in this Python with a sys.version_info that says ``version``, which is all the
    gate reads. HOME and the folders of the skill are temporary ones: ``run.home``."""
    home = tmp_path / "home"
    home.mkdir()
    (tmp_path / "simulate.py").write_text(SIMULATE, encoding="utf-8")
    env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home), "VIDEO_ANALYSIS_HOME": str(home / "va"),
           "VA_CLAUDE_HOME": str(home / "claude"), "PYTHONIOENCODING": "utf-8",
           "PYTHONUSERBASE": site.getuserbase()}    # numpy from "pip install --user" is under the real HOME

    def run(version, script, *args):
        cmd = [sys.executable, "-B", str(tmp_path / "simulate.py"), json.dumps(list(version)), str(ROOT / script),
               str(tmp_path / "report.json"), *args]
        r = subprocess.run(cmd, cwd=tmp_path, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           encoding="utf-8", timeout=120)
        seen = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
        return r, seen["executable"], set(seen["modules"])

    run.home = home
    return run


@pytest.mark.parametrize("version", OLD, ids=lambda v: "%d.%d" % v[:2])
@pytest.mark.parametrize("command, code, stream", [
    ("check_environment.py", 1, "stdout"),
    ("check_environment.py --json", 1, "stdout"),
    ("scripts/prepare.py /home/ana/videos/lesson.mp4 --estimate", 3, "stderr"),
    ("scripts/transcribe.py --check --model tiny", 3, "stderr"),    # 3: the environment does not load
    ("scripts/calibrate.py /home/ana/videos/lesson.mp4", 1, "stderr"),
])
def test_an_old_python_gets_the_missing_line(as_python, version, command, code, stream):
    script, *args = command.split()
    r, executable, modules = as_python(version, script, *args)
    line = va.old_python(version, executable)
    said = {"stdout": r.stdout, "stderr": r.stderr}
    assert (r.returncode, said.pop(stream)) == (code, line + "\n"), (r.returncode, r.stdout, r.stderr)
    assert line.startswith("[MISSING] python ") and "Python %d.%d.%d (" % version in line
    (rest,) = said.values()
    if script == "scripts/prepare.py":      # its stdout keeps the contract: the one JSON line of a failure
        detail = va.old_python(version, executable, label=False) + ": run /video-analysis setup"
        expected = prepare.envelope(prepare.Ctx(), False, error={"code": "missing_dependency", "detail": detail})
        assert rest.endswith("\n") and rest.count("\n") == 1 and code == prepare.EXIT["missing_dependency"]
        assert json.loads(rest) == expected and list(json.loads(rest)) == list(expected)
    else:
        assert rest == ""
    assert "va" in modules and not [m for m in modules if m.startswith("va.") or m.split(".")[0] in ("numpy", "PIL")]
    assert list(as_python.home.iterdir()) == []                     # it stopped before it touched anything


@pytest.mark.parametrize("command", [
    "check_environment.py --paths", "scripts/prepare.py --help", "scripts/transcribe.py --help",
    "scripts/calibrate.py --help"])
def test_this_python_goes_through_the_gate(as_python, command):
    """The same run with the numbers of the Python that runs the tests: the script does its work."""
    script, option = command.split()
    r, _executable, modules = as_python(sys.version_info[:3], script, option)
    assert r.returncode == 0 and "[MISSING]" not in r.stdout + r.stderr, (r.returncode, r.stdout, r.stderr)
    if option == "--paths":
        assert {"home", "claude_home"} <= set(json.loads(r.stdout)) and "va.environment" in modules
    else:
        assert "usage:" in r.stdout and "va" in modules
