"""The two boundary edits the owner approved in advance stay narrow.

AGENTS.md says when an agent may tighten a check file or edit a workflow
without asking. `docs/SECURITY-AI.md` and the runbook point at that bullet, so
the three pages cannot disagree again, and the bullet cannot lose a condition
without failing here.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_LEAD = "- **Tightening a check file, or a workflow edit that adds no access.**"
_POINTER = '"Owner\'s standing decisions" (Tightening a check file'


def _flat(path: str) -> str:
    return " ".join((_ROOT / path).read_text(encoding="utf-8").split())


def _decision() -> str:
    text = (_ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert text.count(_LEAD) == 1, "AGENTS.md lost the pre-approved boundary bullet"
    rest = text.split(_LEAD, 1)[1]
    return " ".join(rest.split("\n- **", 1)[0].split("\n\n", 1)[0].split())


@pytest.mark.parametrize(
    "condition",
    [
        "only makes a hook in `.claude/hooks/` refuse more",
        "a permission, secret, token scope or trigger",
        "a third-party action the repository does not already use",
        "removes or loosens a check",
        "changes when a release is published",
        "`.claude/settings.json`, `.claude/commands/` and `scripts/run_tests.py`",
        "the hive's review must approve",
    ],
)
def test_the_decision_keeps_each_condition(condition: str) -> None:
    """Dropping one condition would widen what agents may edit unasked."""
    assert condition in _decision()


@pytest.mark.parametrize("page", ["docs/SECURITY-AI.md", "docs/ai-ops-runbook.md"])
def test_the_page_points_at_the_decision(page: str) -> None:
    """A page that forbids these edits outright sends agents back to the owner."""
    assert _POINTER in _flat(page)


def test_the_edit_deny_rows_stay() -> None:
    """The pre-approval changes no permission rule."""
    settings = json.loads((_ROOT / ".claude/settings.json").read_text(encoding="utf-8"))
    denied = settings["permissions"]["deny"]
    assert {"Edit(.claude/hooks/**)", "Edit(.github/workflows/**)"} <= set(denied)
