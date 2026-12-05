"""The Markdown files only point to files that exist.

Two kinds of reference are checked in every Markdown file of the skill:

- a relative Markdown link, ``[text](path)``: its target, counted from the folder of the document;
- a repository path in code, inline or in a fenced block: ``docs/plan.md``, ``SKILL.md``, a script in a command
  (``python3 scripts/prepare.py --help``, with or without ``${CLAUDE_SKILL_DIR}/``) and the Windows notation of
  the design records (``scripts\\va\\vtt.py``). A path is checked when it starts with one of the skill's folders
  (REPO_DIRS) or is one of its root files (ROOT_FILES).

Some paths are absent on purpose, and these rules tell them apart:

- a pattern or a placeholder (``agents/*.md``, ``tests/data/vtt/<name>.vtt``): only its fixed folder has to exist;
- what .gitignore covers (local test data, caches): it exists on the machine that made it, or nowhere;
- what the skill creates when it runs is in the central folder (``runs/``, ``cache/``, ``requests/``) or in the
  user's home (``~/.claude/agents/``), never in one of the skill's folders, so it is not checked at all.

ABSENT_ON_PURPOSE is for what no rule can tell. A link gets none of this: its target has to exist.

The documents are the ones git tracks; a copy of the skill without git metadata is walked instead.
"""
from __future__ import annotations

import os
import posixpath
import re
import subprocess
from fnmatch import fnmatchcase
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote

from conftest import SKILL_DIR

REPO_DIRS = ("docs", "reference", "scripts", "tests", "agents", "workflow", ".github")
ROOT_FILES = ("SKILL.md", "README.md", "setup.md", "LICENSE", "check_environment.py", "verificar_ambiente.py",
              "pytest.ini", ".gitignore", ".gitattributes")
SKILL_VAR = "${CLAUDE_SKILL_DIR}/"      # the skill folder in the commands of SKILL.md: the root of the repository

# Path -> why the docs may name it although nothing is there. Only for what the rules above cannot tell:
# a path that moved is fixed in the document, not listed here.
ABSENT_ON_PURPOSE: dict[str, str] = {}

FENCE = re.compile(r"\s*(`{3,}(?!.*`)|~{3,})")       # not a line that starts with ```code```
# `code`, also over a line break (the docs wrap at ~110 columns), never over a blank line
CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`)((?:(?!\n[ \t]*\n).)+?)(?<!`)\1(?!`)", re.S)
LINK = re.compile(r"""\]\(\s*<?([^\s()<>]+)>?(?:\s+(?:"[^"]*"|'[^']*'))?\s*\)""")
EXTERNAL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:|//")
WILDCARD = re.compile(r"[<*?\[{$…]|\.\.\.")


# --- which files -------------------------------------------------------------------------------

def ignore_rules(root: Path) -> list[tuple[list[str], bool, bool, bool]]:
    """The patterns of the skill's .gitignore, in order: (components, anchored, folders only, negated)."""
    rules = []
    path = root / ".gitignore"
    for line in path.read_text(encoding="utf-8").splitlines() if path.is_file() else []:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        negated = line.startswith("!")
        pattern = line[1:] if negated else line
        rules.append((pattern.strip("/").split("/"), "/" in pattern.rstrip("/"), pattern.endswith("/"), negated))
    return rules


def ignored(path: str, rules: list, folder: bool) -> bool:
    """Whether .gitignore covers ``path`` (a folder or not), the way git decides it: the last pattern that
    matches wins, and what is inside an ignored folder cannot be included again."""
    def match(parts: list[str], pattern: list[str]) -> bool:
        if not pattern:
            return not parts
        if pattern[0] == "**":      # any number of folders; a single * stays inside its component
            return any(match(parts[i:], pattern[1:]) for i in range(len(parts) + 1))
        return bool(parts) and fnmatchcase(parts[0], pattern[0]) and match(parts[1:], pattern[1:])

    parts = path.strip("/").split("/")
    for n in range(1, len(parts) + 1):
        verdict = False
        for pattern, anchored, folders_only, negated in rules:
            if folders_only and n == len(parts) and not folder:
                continue
            # a pattern with a slash is relative to the root; a bare name matches at any depth
            if match(parts[:n] if anchored else parts[n - 1:n], pattern):
                verdict = not negated
        if verdict:
            return True
    return False


def markdown_files(root: Path, git: bool = True) -> list[str]:
    """The Markdown files of the skill, relative to ``root`` with forward slashes: the ones git tracks or,
    without git metadata (or with ``git=False``), the ones at the root and in REPO_DIRS that .gitignore does
    not cover. A virtual environment or a download next to them is never read."""
    if git:
        try:
            out = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--", "*.md"], stdin=subprocess.DEVNULL,
                                 capture_output=True, timeout=60)
            tracked = out.stdout.decode("utf-8").split("\0") if out.returncode == 0 else []
        except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
            tracked = []
        tracked = sorted(f for f in tracked if f and (root / f).is_file())    # not one deleted and not yet staged
        if tracked:
            return tracked
    rules = ignore_rules(root)
    found = [p.relative_to(root).as_posix() for pattern in ["*.md"] + [f"{top}/**/*.md" for top in REPO_DIRS]
             for p in root.glob(pattern)]
    return sorted(f for f in found if not ignored(f, rules, False))


# --- the check ---------------------------------------------------------------------------------

def broken_references(root: Path, docs: list[str]) -> list[str]:
    """One line per reference of ``docs`` that leads nowhere: ``<doc>:<line>: <what> ... does not exist``."""
    rules = ignore_rules(root)

    @lru_cache(maxsize=None)
    def names(folder: str) -> frozenset[str]:
        try:
            return frozenset(os.listdir(root / folder))
        except OSError:
            return frozenset()

    def exists(path: str) -> bool:
        """Inside the skill folder and with exactly this spelling: Windows and macOS would open
        ``docs/Plan.md`` too, GitHub would not."""
        parts = [] if path == "." else path.split("/")      # "." is the skill folder itself
        return all(part in names("/".join(parts[:i])) for i, part in enumerate(parts))

    problems = []
    for doc in docs:
        prose, code, fence = [], [], None       # prose keeps one entry per line: an offset gives the line number
        for n, line in enumerate((root / doc).read_text(encoding="utf-8").split("\n"), 1):
            mark = FENCE.match(line)
            if fence is None and mark is None:
                prose.append(line)
                continue
            prose.append("")
            if fence is None:
                fence = mark.group(1)
            elif mark and mark.group(1).startswith(fence):
                fence = None                    # closed by the same mark, or by a longer one
            else:
                code.append((n, line))
        prose = "\n".join(prose)

        def line_of(pos: int) -> int:
            return prose.count("\n", 0, pos) + 1

        # in a table, a | inside code is written \| (README.md: `--roles agents\|inline`)
        code += [(line_of(m.start()), m.group(2).replace("\\|", "|")) for m in CODE_SPAN.finditer(prose)]
        found = []
        for m in LINK.finditer(CODE_SPAN.sub(lambda span: re.sub(r"\S", " ", span.group()), prose)):
            target = m.group(1)
            if target.startswith("#") or EXTERNAL.match(target):
                continue
            path = unquote(re.split("[#?]", target)[0])
            path = path.lstrip("/") if path.startswith("/") else posixpath.join(posixpath.dirname(doc), path)
            path = posixpath.normpath(path)
            if not exists(path):
                found.append((line_of(m.start()), f"the link to {target} leads to {path}, which does not exist"))
        for n, chunk in code:
            for token in chunk.split():
                token = token.lstrip("\"'([").rstrip("\"')],;:.")
                path = token[len(SKILL_VAR):] if token.startswith(SKILL_VAR) else token
                path = re.split("[#:]", path.replace("\\", "/"))[0]     # also `path#section` and `path:line`
                if path not in ROOT_FILES and not ("/" in path and path.split("/")[0] in REPO_DIRS):
                    continue
                wild = WILDCARD.search(path)
                if wild:    # a pattern or a placeholder: what comes before it, up to the last folder
                    path = path[:wild.start()].rpartition("/")[0]
                path = posixpath.normpath(path)
                if not (exists(path) or ignored(path, rules, True) or path in ABSENT_ON_PURPOSE):
                    found.append((n, f"`{token}` names {path}, which does not exist"))
        problems += [f"{doc}:{n}: {what}" for n, what in sorted(found)]
    return problems


def test_docs_point_to_files_that_exist():
    docs = markdown_files(SKILL_DIR)
    assert "README.md" in docs and any("/" in doc for doc in docs), docs     # also the ones in the folders
    problems = broken_references(SKILL_DIR, docs)
    assert not problems, "\n" + "\n".join(problems)


def test_walk_finds_every_tracked_document():
    """The fallback for a copy without git metadata reads at least what git lists."""
    assert set(markdown_files(SKILL_DIR)) <= set(markdown_files(SKILL_DIR, git=False))


# --- the checker itself, on a small tree ---------------------------------------------------------

README = """# Demo

[contracts](reference/contracts.md), [with a section](reference/contracts.md#keys), [here](#usage),
[a site](https://example.com/docs/gone.md), <https://example.com> and [`code` as the text](docs/design.md).
Two links that lead nowhere: [parameters](reference/parameters.md) and, although git ignores that folder
on purpose, [local data](tests/local/aula.vtt). In code, `[text](gone.md)` is not a link.

Paths that exist: `scripts/va/environment.py`, `scripts/va/environment.py:12`, `reference/contracts.md#keys`,
`python3 scripts/va/environment.py --json`, `"${CLAUDE_SKILL_DIR}/scripts/va/environment.py"`,
`tests/data/vtt/manifest.json`, `README.md` and `docs/`.
Patterns and placeholders: `scripts/va/*.py`, `tests/data/vtt/<name>.vtt`,
`tests/data/workflow/args_{happy,resume}.json`, `docs/…`.
Ignored on purpose: `tests/data/vtt/snippet.vtt`, `tests/local/`, `tests/local/aula.vtt`,
`tests/out/v1/log.json`, `scripts/va/__pycache__/`.
Not paths of the repository: `~/.claude/agents/`, `runs/<run_id>/v1/report.md`, `report.md`,
`C:\\Users\\ana\\.claude\\skills\\video-analysis\\scripts\\prepare.py`, `--roles agents\\|inline`.

A wrong name: `scripts/environment.py`. A wrong case: `docs/Design.md`. A pattern in a folder that
does not exist: `tests/fixtures/*.json`. A root file that is gone: `setup.md`. A file that .gitignore
lets in again, gone all the same: `tests/data/vtt/edge_cases.vtt`.

```bash
python3 scripts/va/environment.py --json                   # exists
python3 "${CLAUDE_SKILL_DIR}/scripts/prepare.py" --help    # does not
echo "[not a link](gone.md)" `date                         # nor does this back-tick open a code span
```

After the fence, [this](gone.md) is a link again and `scripts/va/gone.py` is a path again.
"""
DESIGN = """# Design

Follow [reference/contracts.md](reference/contracts.md), or rather
[reference/contracts.md](../reference/contracts.md) of [the skill folder](..).

| file | contents |
|---|---|
| `scripts\\va\\environment.py` | exists, in the notation of the time |
| `scripts\\environment.py` | does not |
| `tests\\fixtures\\*.json` | neither does its folder |

A code span that wraps: `python3 scripts/va/environment.py
--json`, and one that names `reference/gone.md`.

A link that leaves the skill folder cannot be followed: [another skill](../../other-skill/SKILL.md).

````markdown
```
[text](gone.md), inside a longer fence: the shorter one does not close it
```
````

```scripts/va/environment.py``` at the start of a line is code in the text, not a fence, so
[this](gone.md) is still a link.
"""
TREE = {
    ".gitignore": "# local data\n__pycache__/\n*.log\ntests/data/vtt/*.vtt\n!tests/data/vtt/edge_cases.vtt\n"
                  "tests/local/\ntests/**/out/\n",
    "README.md": README,
    "docs/design.md": DESIGN,
    "reference/contracts.md": "# Contracts\n",
    "scripts/va/environment.py": "",
    "tests/data/vtt/manifest.json": "{}\n",
    "tests/data/workflow/args_happy.json": "{}\n",
    "tests/local/notes.md": "[gone](gone.md)\n",     # ignored: not a document of the skill
    "venv/readme.md": "[gone](gone.md)\n",           # not one of the skill's folders
}
BROKEN = [
    "README.md:5: the link to reference/parameters.md leads to reference/parameters.md, which does not exist",
    "README.md:6: the link to tests/local/aula.vtt leads to tests/local/aula.vtt, which does not exist",
    "README.md:18: `docs/Design.md` names docs/Design.md, which does not exist",
    "README.md:18: `scripts/environment.py` names scripts/environment.py, which does not exist",
    "README.md:19: `setup.md` names setup.md, which does not exist",
    "README.md:19: `tests/fixtures/*.json` names tests/fixtures, which does not exist",
    "README.md:20: `tests/data/vtt/edge_cases.vtt` names tests/data/vtt/edge_cases.vtt, which does not exist",
    "README.md:24: `${CLAUDE_SKILL_DIR}/scripts/prepare.py` names scripts/prepare.py, which does not exist",
    "README.md:28: `scripts/va/gone.py` names scripts/va/gone.py, which does not exist",
    "README.md:28: the link to gone.md leads to gone.md, which does not exist",
    "docs/design.md:3: the link to reference/contracts.md leads to docs/reference/contracts.md, which does not exist",
    "docs/design.md:9: `scripts\\environment.py` names scripts/environment.py, which does not exist",
    "docs/design.md:10: `tests\\fixtures\\*.json` names tests/fixtures, which does not exist",
    "docs/design.md:13: `reference/gone.md` names reference/gone.md, which does not exist",
    "docs/design.md:15: the link to ../../other-skill/SKILL.md leads to ../other-skill/SKILL.md, which does not exist",
    "docs/design.md:24: the link to gone.md leads to docs/gone.md, which does not exist",
]


def test_checker_on_a_small_tree(tmp_path, monkeypatch):
    for name, text in TREE.items():
        path = tmp_path.joinpath(*name.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    docs = markdown_files(tmp_path, git=False)
    assert docs == ["README.md", "docs/design.md", "reference/contracts.md"]
    assert broken_references(tmp_path, docs) == BROKEN
    monkeypatch.setitem(ABSENT_ON_PURPOSE, "scripts/environment.py", "planned there, never written")
    assert broken_references(tmp_path, docs) == [line for line in BROKEN if "names scripts/environment.py" not in line]
