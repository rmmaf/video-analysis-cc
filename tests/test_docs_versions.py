"""The documents name the versions, the switches and the contract words that the code has.

No document is generated, so a version that is bumped or an option that is added leaves them behind without a
sign. These tests read both and compare them; no version is written here.
"""
from __future__ import annotations

import re

import prepare
import pytest
import va
from conftest import SKILL_DIR
from va.contracts import FRAME_ORIGINS, FrameEntry

ROW = re.compile(r"\| *(?P<what>[^|]+?) *\| *`(?P<version>[^`|]+)` *\| *`(?P<constant>[^`|]+)` *\|")


def text_of(name: str) -> str:
    return (SKILL_DIR / name).read_text(encoding="utf-8")


def versions_table() -> list[tuple[str, str, str]]:
    """(component, version, constant) of each row of the table under "| component | version | constant ...".
    A row that does not have that shape is an error, not a row less to check."""
    lines = text_of("docs/development.md").splitlines()
    head = [i for i, line in enumerate(lines) if re.match(r"\| *component *\| *version *\| *constant", line)]
    assert len(head) == 1, f"{len(head)} versions tables in docs/development.md"
    rows = []
    for line in lines[head[0] + 2:]:             # after the line of dashes, up to the end of the table
        if not line.startswith("|"):
            break
        m = ROW.fullmatch(line.strip())
        assert m, f"a row of another shape: {line}"
        rows.append((m["what"], m["version"], m["constant"]))
    return rows


def test_the_versions_table_has_the_values_of_the_code():
    rows = versions_table()
    wrong = [f"{what}: {constant} is {getattr(va, constant, None)}, the table says {version}"
             for what, version, constant in rows if str(getattr(va, constant, None)) != version]
    assert not wrong, "\n" + "\n".join(wrong)


def test_the_versions_table_has_a_row_for_every_version_of_the_code():
    """An alias (VTT_VERSION) has the row of the constant that it repeats."""
    of_the_code = {name for name in vars(va) if name == "VERSION" or name.endswith("_VERSION")}
    named = {constant for _what, _version, constant in versions_table()}
    values = {str(getattr(va, constant)) for constant in named}
    missing = sorted(n for n in of_the_code - named if str(getattr(va, n)) not in values)
    assert not missing, missing


def engine_switches() -> dict[str, str]:
    """Option -> frame parameter, for each option of the manual group that turns off a default of the engine:
    ``--no-x`` for a parameter ``x`` that is on by default."""
    group = [g for g in prepare.build_parser()._action_groups if "manual use" in (g.title or "")]
    assert len(group) == 1, [g.title for g in group]
    out = {}
    for action in group[0]._group_actions:
        for option in action.option_strings:
            if option.startswith("--no-"):
                key = option[len("--no-"):].replace("-", "_")
                if va.DEDUP_DEFAULTS.get(key) is True:
                    out[option] = key
    return out


def names(text: str, word: str) -> bool:
    """``word`` whole and in code: ``--no-union`` is not named by ``--no-union-x``."""
    return re.search(rf"`[^`\n]*(?<![\w-]){re.escape(word)}(?![\w-])[^`\n]*`", text) is not None


def test_parameters_names_every_option_that_turns_a_default_of_the_engine_off():
    switches = engine_switches()
    assert {"--no-block-compare", "--no-union", "--no-revisit"} <= set(switches), switches
    text = text_of("reference/parameters.md")
    missing = [option for option in switches if not names(text, option)]
    assert not missing, missing


@pytest.mark.parametrize("doc, key", [("reference/parameters.md", "`union`"),
                                      ("reference/contracts.md", "`params.union`")])
def test_the_union_is_named_by_its_key(doc, key):
    """The key alone in code: the lines that explain.py and calibrate.py print (`union:`) are not the parameter."""
    assert "union" in va.DEDUP_DEFAULTS
    assert key in text_of(doc)


def test_contracts_defines_the_origin_of_a_frame():
    assert "origin" in FrameEntry.__optional_keys__
    text = text_of("reference/contracts.md")
    assert names(text, "origin")
    for word in FRAME_ORIGINS:
        assert f'`"origin": "{word}"`' in text, word         # the value as frames.json has it
        assert f"**{word}**" in text, word                   # and the place that says what the word means
