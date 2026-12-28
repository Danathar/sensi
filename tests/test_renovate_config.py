"""The values in `renovate.json`, the only thing that moves the pinned actions.

Every `uses:` in the workflows names a commit, so without an updater a pin
stays at whatever was current the day it was written. A wrong value here is
silent: Renovate opens nothing and no check goes red.
"""

from __future__ import annotations

import json
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_ROUTINE = {"minor", "patch", "digest"}


def config() -> dict:
    """Return the parsed `renovate.json`."""
    return json.loads((_ROOT / "renovate.json").read_text(encoding="utf-8"))


def _rule(update_types: set[str]) -> dict:
    found = [
        rule
        for rule in config()["packageRules"]
        if set(rule.get("matchUpdateTypes", [])) == update_types
    ]
    assert len(found) == 1, f"expected one rule for {sorted(update_types)}"
    return found[0]


def test_renovate_runs_on_this_fork() -> None:
    """Renovate skips a fork unless the fork asks for it."""
    assert config()["forkProcessing"] == "enabled"


def test_only_the_actions_are_updated() -> None:
    """The Python pins follow Home Assistant's own constraints, not releases."""
    assert config()["enabledManagers"] == ["github-actions"]
    disabled = [r for r in config()["packageRules"] if r.get("enabled") is False]
    assert [set(rule["matchDepTypes"]) for rule in disabled] == [
        {"container", "docker", "service", "github-runner", "uses-with"}
    ]


def test_routine_updates_arrive_weekly_in_one_pull_request() -> None:
    """One grouped pull request a week, after the three-day wait."""
    assert "schedule:weekly" in config()["extends"]
    rule = _rule(_ROUTINE)
    assert rule["groupName"] == "GitHub Actions"
    assert rule["minimumReleaseAge"] == "3 days"
    assert rule["labels"] == ["hive-review"]


def test_major_updates_wait_for_a_person() -> None:
    """The hive merges a Renovate pull request only with `hive-review`."""
    assert _rule({"major"})["labels"] == []


def test_the_commit_prefix_is_ci() -> None:
    """`ci:` is the prefix AGENTS.md documents for workflow changes."""
    assert config()["semanticCommits"] == "enabled"
    types = [
        rule["semanticCommitType"]
        for rule in config()["packageRules"]
        if "semanticCommitType" in rule
    ]
    assert types == ["ci"]
    assert "`ci:`" in (_ROOT / "AGENTS.md").read_text(encoding="utf-8")


def test_dependabot_is_gone() -> None:
    """Two updaters would open two pull requests for each action."""
    assert not (_ROOT / ".github" / "dependabot.yml").exists()
