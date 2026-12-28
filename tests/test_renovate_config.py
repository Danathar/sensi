"""The values in `renovate.json`, the only thing that moves the pinned actions.

Every `uses:` in the workflows names a commit, so without an updater a pin
stays at whatever was current the day it was written. A wrong value here is
silent: Renovate opens nothing and no check goes red.
"""

from __future__ import annotations

import json
from pathlib import Path
import re

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_ROUTINE = {"minor", "patch", "digest"}
# Blocks Renovate merges over the settings, which `_effective` does not model.
_UNMODELLED = {
    "major",
    "minor",
    "patch",
    "digest",
    "github-actions",
    "force",
    "vulnerabilityAlerts",
}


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


def _effective(update_type: str) -> dict:
    """Return the settings Renovate ends up with for one action update.

    Every matching rule applies in order. A later value replaces an earlier
    one, except `addLabels`, which adds up. Nested blocks and pattern matchers
    are refused, because this does not work out what they would do.
    """
    update = {
        "matchManagers": "github-actions",
        "matchUpdateTypes": update_type,
        "matchDepTypes": "action",
    }
    settings = {k: v for k, v in config().items() if k != "packageRules"}
    added = list(settings.get("addLabels", []))
    for layer in [config(), *config()["packageRules"]]:
        nested = _UNMODELLED & set(layer)
        assert not nested, f"teach this helper {nested}"
    for rule in config()["packageRules"]:
        matchers = {key for key in rule if key.startswith("match")}
        assert matchers <= set(update), f"teach this helper {matchers - set(update)}"
        # Renovate also reads globs, regexes and `!` negations here.
        patterns = [
            value
            for key in matchers
            for value in rule[key]
            if not re.fullmatch(r"[A-Za-z-]+", value)
        ]
        assert not patterns, f"teach this helper {patterns}"
        if all(update[key] in rule[key] for key in matchers):
            settings.update(rule)
            added += rule.get("addLabels", [])
    settings["labels"] = [*settings.get("labels", []), *added]
    return settings


@pytest.mark.parametrize(
    ("update_type", "labels"),
    [
        ("major", []),
        ("minor", ["hive-review"]),
        ("patch", ["hive-review"]),
        ("digest", ["hive-review"]),
    ],
)
def test_the_rules_together_keep_the_label_wait_and_prefix(
    update_type: str, labels: list[str]
) -> None:
    """A rule can be right by itself and still be undone by another one.

    A `hive-review` label from any other rule would let the hive merge a major
    update with no person looking at it, and so would Renovate's `automerge`.
    """
    settings = _effective(update_type)

    assert settings.get("enabled", True) is True
    assert settings["labels"] == labels
    assert not settings.get("automerge", False)
    assert settings["minimumReleaseAge"] == "3 days"
    assert settings["semanticCommitType"] == "ci"
    # Without an explicit null, Renovate writes `ci(deps):`.
    assert settings["semanticCommitScope"] is None


def test_no_other_preset_is_extended() -> None:
    """A preset such as `:automergeMajor` changes settings out of sight here."""
    assert config()["extends"] == ["config:recommended", "schedule:weekly"]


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
