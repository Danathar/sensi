"""Pin `scripts/next_version.py`, the rule that picks the next release version.

The `prepare` job of `release.yml` calls the script, and the hive runs the same
script to open the version-bump pull request itself (#778). So these tests
drive it the way both do: as a command, in a real throwaway git repository with
real tags, with the date pinned by `--date`. The cases are the ones the shell
in `prepare` handled before the rule moved here: this month's line when it has
not been released, the next patch otherwise, pre-release tags left out, a given
version used as given once it passes the pattern, and a tagged version refused.

The last tests join the two routes: `prepare` holds no rule of its own, its
step prints the same number as the script for the same date and tags, and the
runbook's route for the hive opens the pull request `prepare` would.
"""

import datetime
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[1]
_SCRIPT = _ROOT / "scripts" / "next_version.py"
_RELEASE = _ROOT / ".github" / "workflows" / "release.yml"
_RUNBOOK = _ROOT / "docs" / "ai-ops-runbook.md"
_MANIFEST = Path("custom_components") / "sensi" / "manifest.json"

_spec = importlib.util.spec_from_file_location("next_version", _SCRIPT)
next_version = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(next_version)


def _git(repo: Path, *arguments: str) -> str:
    """Run git in `repo` and return its stdout."""

    return subprocess.run(  # noqa: S603
        ["git", *arguments], cwd=repo, capture_output=True, text=True, check=True
    ).stdout


def _repo(tmp_path: Path, tags: list[str]) -> Path:
    """Build a repository holding this checkout's manifest and the script."""

    repo = tmp_path / "checkout"
    (repo / "scripts").mkdir(parents=True)
    (repo / _MANIFEST).parent.mkdir(parents=True)
    shutil.copy2(_ROOT / _MANIFEST, repo / _MANIFEST)
    shutil.copy2(_SCRIPT, repo / "scripts" / "next_version.py")
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "initial")
    for tag in tags:
        _git(repo, "tag", tag)
    return repo


def _script(
    repo: Path, *arguments: str, date: str = "2026-09-15"
) -> subprocess.CompletedProcess[str]:
    """Run the script in `repo` for `date`."""

    return subprocess.run(  # noqa: S603
        [sys.executable, "scripts/next_version.py", f"--date={date}", *arguments],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )


def _prepare_step(name: str) -> dict:
    """Return the prepare job's step called `name`."""

    steps = yaml.safe_load(_RELEASE.read_text(encoding="utf-8"))["jobs"]["prepare"]
    for step in steps["steps"]:
        if step.get("name") == name:
            return step
    raise AssertionError(f"the prepare job has no step named {name!r}")


# --------------------------------------------------------------------------
# The pattern
# --------------------------------------------------------------------------


def test_the_script_holds_the_pattern_the_workflow_defines() -> None:
    """One definition in the workflow, one copy here; they may not drift."""

    document = yaml.safe_load(_RELEASE.read_text(encoding="utf-8"))
    assert document["env"]["CALVER_PATTERN"] == next_version.CALVER_PATTERN


def test_the_release_job_applies_the_pattern_to_the_whole_value() -> None:
    """`grep -qE` passes a value when any one line matches; `[[ =~ ]]` does not.

    A version with a second line behind a good first one would pass `grep` and
    then add a line to $GITHUB_OUTPUT. `[[ $v =~ $CALVER_PATTERN ]]` anchors
    `^` and `$` at the ends of the whole value, as `is_calver()` does.
    """

    document = yaml.safe_load(_RELEASE.read_text(encoding="utf-8"))
    checked = 0
    for step in document["jobs"]["release"]["steps"]:
        script = step.get("run", "")
        if "$CALVER_PATTERN" not in script:
            continue
        checked += 1
        assert 'grep -qE "$CALVER_PATTERN"' not in script, step["name"]
        applied = re.search(r"\[\[ \$\w+ =~ \$CALVER_PATTERN \]\]", script)
        assert applied, step["name"]
    assert checked == 2, "the release job's version checks moved; update this test"


@pytest.mark.parametrize(
    ("value", "valid"),
    [
        ("2026.9.0", True),
        ("2026.12.10", True),
        ("2026.9.0b1", True),
        ("2026.9.0rc2", True),
        ("2026.09.0", False),
        ("2026.13.0", False),
        ("2026.9.01", False),
        ("2026.9.0b0", False),
        ("v2026.9.0", False),
        ("2.1.6", False),
    ],
)
def test_the_pattern_accepts_exactly_the_documented_shape(
    value: str, valid: bool
) -> None:
    """Four-digit year, unpadded month and patch, optional b/rc suffix."""

    assert next_version.is_calver(value) is valid


@pytest.mark.parametrize(
    "value",
    [
        "2026.9.0\nx",
        "x\n2026.9.0",
        "2026.9.0\nextra=forged",
        "2026.9.0\n",
        "\n2026.9.0",
        "2026.9.0\r\nx",
        "x\ny",
    ],
)
def test_a_value_with_a_line_break_is_refused(value: str) -> None:
    """A second line would become a forged $GITHUB_OUTPUT line in `prepare`.

    `grep -qE` passes a value when any one line matches; this check must not.
    """

    assert not next_version.is_calver(value)


def test_a_multi_line_version_is_refused_before_anything_is_printed(
    tmp_path: Path,
) -> None:
    """The `prepare` step writes stdout to $GITHUB_OUTPUT; nothing may reach it."""

    repo = _repo(tmp_path, [])
    before = (repo / _MANIFEST).read_text(encoding="utf-8")

    result = _script(repo, "--version=2026.12.9\nextra=forged", "--write")

    assert result.returncode == 1
    assert result.stdout == ""
    assert "is not CalVer" in result.stderr
    assert (repo / _MANIFEST).read_text(encoding="utf-8") == before


# --------------------------------------------------------------------------
# Deriving the version from the date and the tags
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tags", "date", "expected"),
    [
        ([], "2026-09-15", "2026.9.0"),  # the first release of a month
        (["v2.1.6"], "2026-09-15", "2026.9.0"),  # upstream's line is not ours
        (["2026.8.5"], "2026-09-01", "2026.9.0"),  # a new month starts its line
        (["2025.12.4"], "2026-01-01", "2026.1.0"),  # and so does a new year
        (["2026.9.0"], "2026-09-15", "2026.9.1"),  # the next patch
        (["2026.9.9", "2026.9.10"], "2026-09-15", "2026.9.11"),  # numbers, not text
        (["2026.9.0", "2026.9.1rc1"], "2026-09-15", "2026.9.1"),  # rc is no release
        (["2026.9.0b1"], "2026-09-15", "2026.9.0"),
        (["2026.9.0", "2026.10.0"], "2026-01-15", "2026.1.0"),  # 2026.1.* only
    ],
)
def test_the_next_version_comes_from_the_date_and_the_tags(
    tmp_path: Path, tags: list[str], date: str, expected: str
) -> None:
    """This month's line if it has no stable release, otherwise the next patch."""

    result = _script(_repo(tmp_path, tags), date=date)

    assert result.returncode == 0, result.stderr
    assert result.stdout == f"{expected}\n", "stdout must carry the version alone"
    assert f"Derived {expected} (latest this month: " in result.stderr


def test_the_latest_release_is_named(tmp_path: Path) -> None:
    """The message says which tag the patch was counted from."""

    result = _script(_repo(tmp_path, ["2026.9.0", "2026.9.1"]))
    assert "Derived 2026.9.2 (latest this month: 2026.9.1)." in result.stderr

    result = _script(_repo(tmp_path / "empty", []))
    assert "Derived 2026.9.0 (latest this month: none)." in result.stderr


def test_a_tag_with_no_patch_number_is_refused_rather_than_guessed(
    tmp_path: Path,
) -> None:
    """The old shell's arithmetic failed on such a tag; the script says why."""

    result = _script(_repo(tmp_path, ["2026.9.x"]))

    assert result.returncode == 1
    assert "::error::cannot read a patch number from tag 2026.9.x" in result.stderr
    assert result.stdout == ""


def test_the_date_defaults_to_today_in_utc(tmp_path: Path) -> None:
    """Without --date the script reads the clock, as `date -u` did."""

    repo = _repo(tmp_path, [])
    before = datetime.datetime.now(datetime.UTC).date()
    result = subprocess.run(  # noqa: S603
        [sys.executable, "scripts/next_version.py"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    after = datetime.datetime.now(datetime.UTC).date()

    # A run that crosses midnight UTC may read either day.
    assert result.returncode == 0, result.stderr
    assert result.stdout in {f"{day.year}.{day.month}.0\n" for day in (before, after)}


# --------------------------------------------------------------------------
# A version given by hand
# --------------------------------------------------------------------------


@pytest.mark.parametrize("given", ["2027.1.4", "2026.10.0rc1", "2026.9.1b2"])
def test_a_given_version_is_used_as_given(tmp_path: Path, given: str) -> None:
    """An off-cycle release uses the number the operator typed."""

    result = _script(_repo(tmp_path, ["2026.9.0"]), f"--version={given}")

    assert result.returncode == 0, result.stderr
    assert result.stdout == f"{given}\n"
    assert f"Using the version given: {given}" in result.stderr


@pytest.mark.parametrize(
    "given",
    [
        "2026.09.0",
        "v2026.9.0",
        '2026.9.0"; touch pwned; :"',
        "2026.9.0$(touch pwned)",
        "2026.9.0`touch pwned`",
        "-x",
    ],
)
def test_a_malformed_given_version_is_refused(tmp_path: Path, given: str) -> None:
    """Refused with the workflow's message, and nothing in it runs."""

    repo = _repo(tmp_path, [])
    result = _script(repo, f"--version={given}")

    assert result.returncode == 1
    assert (
        f"::error::'{given}' is not CalVer YYYY.M.PATCH (e.g. 2026.9.0),"
        in result.stderr
    )
    assert "Month must not be zero-padded; no 'v' prefix." in result.stderr
    assert result.stdout == ""
    assert not (repo / "pwned").exists()


@pytest.mark.parametrize(
    ("tags", "given"), [(["2027.1.4"], "2027.1.4"), (["2026.9.0b1"], "2026.9.0b1")]
)
def test_a_version_that_is_already_tagged_is_refused(
    tmp_path: Path, tags: list[str], given: str
) -> None:
    """A bump pull request for a published number could only re-release it."""

    result = _script(_repo(tmp_path, tags), f"--version={given}")

    assert result.returncode == 1
    assert f"::error::Tag {given} already exists." in result.stderr
    assert result.stdout == ""


# --------------------------------------------------------------------------
# --write
# --------------------------------------------------------------------------


def test_write_sets_the_manifest_version_and_nothing_else(tmp_path: Path) -> None:
    """Only the version changes, in the manifest, and the file stays jq-shaped."""

    repo = _repo(tmp_path, ["2099.12.0"])
    before = (repo / _MANIFEST).read_text(encoding="utf-8")

    result = _script(repo, "--write", date="2099-12-31")

    assert result.returncode == 0, result.stderr
    assert result.stdout == "2099.12.1\n"
    after = (repo / _MANIFEST).read_text(encoding="utf-8")
    assert json.loads(after) == {**json.loads(before), "version": "2099.12.1"}
    changed = [
        b
        for a, b in zip(before.splitlines(), after.splitlines(), strict=True)
        if a != b
    ]
    assert changed == ['  "version": "2099.12.1"'], changed
    assert _git(repo, "diff", "--name-only").split() == [_MANIFEST.as_posix()]


def test_write_keeps_the_layout_jq_printed(tmp_path: Path) -> None:
    """Two-space indent, non-ASCII kept, one trailing newline."""

    repo = _repo(tmp_path, [])
    (repo / _MANIFEST).write_text(
        '{\n  "name": "café",\n  "dependencies": [],\n  "version": "1"\n}\n',
        encoding="utf-8",
    )

    result = _script(repo, "--write")

    assert result.returncode == 0, result.stderr
    assert (repo / _MANIFEST).read_text(encoding="utf-8") == (
        '{\n  "name": "café",\n  "dependencies": [],\n  "version": "2026.9.0"\n}\n'
    )


def test_without_write_nothing_changes(tmp_path: Path) -> None:
    """Printing the number touches no file."""

    repo = _repo(tmp_path, [])

    result = _script(repo)

    assert result.returncode == 0, result.stderr
    assert _git(repo, "status", "--porcelain") == ""


# --------------------------------------------------------------------------
# prepare and the script are one rule
# --------------------------------------------------------------------------


def test_prepare_holds_no_version_rule_of_its_own() -> None:
    """Both steps call the script; none of the old shell is left beside it."""

    decide = _prepare_step("Decide the next version")["run"]
    bump = _prepare_step("Bump the manifest")["run"]
    assert 'python3 scripts/next_version.py --version="$GIVEN_VERSION"' in decide
    assert 'python3 scripts/next_version.py --version="$VERSION" --write' in bump
    for body in (decide, bump):
        for rule in ("git tag --list", "date -u", "$CALVER_PATTERN", "jq "):
            assert rule not in body, f"prepare decides {rule!r} itself again"


@pytest.mark.parametrize(
    ("tags", "given"),
    [
        ([], ""),
        (["2026.9.0", "2026.9.1", "2026.9.2rc1"], ""),
        (["2026.9.0"], "2026.9.5"),
    ],
)
def test_prepare_prints_the_same_version_as_the_script(
    tmp_path: Path, tags: list[str], given: str
) -> None:
    """The step run as the runner runs it, against the script run directly."""

    repo = _repo(tmp_path, tags)
    stubs = tmp_path / "bin"
    stubs.mkdir()
    # Pin the date the step's script reads, as --date pins the direct run.
    stub = stubs / "python3"
    stub.write_text(
        f'#!/bin/sh\nexec "{sys.executable}" "$@" --date=2026-09-15\n',
        encoding="utf-8",
    )
    stub.chmod(0o755)
    output = tmp_path / "github_output"
    output.write_text("", encoding="utf-8")
    step = _prepare_step("Decide the next version")
    environment = {
        "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "GITHUB_OUTPUT": str(output),
        "GIVEN_VERSION": given,
    }

    ran = subprocess.run(  # noqa: S603
        ["bash", "-c", step["run"]],  # noqa: S607
        cwd=repo,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    direct = _script(repo, f"--version={given}")

    assert ran.returncode == 0, ran.stderr
    assert direct.returncode == 0, direct.stderr
    assert output.read_text(encoding="utf-8") == f"version={direct.stdout}"


# --------------------------------------------------------------------------
# The runbook's route for the hive
# --------------------------------------------------------------------------


def _runbook_section() -> str:
    """Return the runbook section that tells the hive how to open the bump."""

    text = _RUNBOOK.read_text(encoding="utf-8")
    match = re.search(
        r"^### A version-bump pull request without prepare\s*$(.*?)(?=^##|\Z)",
        text,
        re.M | re.S,
    )
    assert match, "the runbook lost its 'version-bump pull request' section"
    return match.group(1)


def test_the_runbook_opens_the_same_pull_request_prepare_would() -> None:
    """Same script, branch, title, sign-off and file as the prepare job."""

    section = _runbook_section()
    opener = _prepare_step("Open the pull request")["run"]
    assert 'branch="release/$VERSION"' in opener and "release/" in section
    assert 'git commit -s -m "chore(release): $VERSION"' in opener
    assert "`git commit -s`" in section
    assert "`chore(release): <version>`" in section
    (added,) = re.findall(r"^\s*git add (.+)$", opener, re.M)

    commands = re.search(r"```bash\n(.*?)```", section, re.S)
    assert commands, "the section no longer shows the commands"
    for line in commands.group(1).splitlines():
        if "next_version.py" in line:
            options = re.findall(r"next_version\.py((?: --[a-z]+)*)", line)
            assert set(" ".join(options).split()) <= {"--write"}, line
        if line.startswith("git diff"):
            assert line.split("-- ", 1)[1].split() == added.split()
    assert "python3 scripts/next_version.py --write" in commands.group(1)
    assert "git fetch --tags" in commands.group(1), "the script reads local tags"
    assert "`Tag <version> already exists`" in section
    assert "Tag {version} already exists." in _SCRIPT.read_text(encoding="utf-8")


# --------------------------------------------------------------------------
# The paths the command-level tests above do not reach.


def test_a_blank_tag_line_is_not_a_release() -> None:
    """An empty line from `git tag --list` is no release of the month."""
    assert next_version.latest_release(["", "2026.9.0b1"]) is None
    assert next_version.derive("2026.9", ["", ""]) == ("2026.9.0", None)


def test_a_failed_tag_listing_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """When git cannot list tags, the script stops rather than guessing `.0`."""
    failed = subprocess.CompletedProcess(["git"], 1, "", "not a git repository")
    monkeypatch.setattr(next_version, "_git", lambda *arguments: failed)
    with pytest.raises(next_version.Refused, match="git tag --list failed"):
        next_version.month_tags("2026.9")


def test_a_manifest_write_that_does_not_stick_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A version file that reads back unchanged after the write is refused."""
    manifest = tmp_path / "manifest.json"
    manifest.write_text('{"version": "2026.8.0"}\n', encoding="utf-8")
    monkeypatch.setattr(Path, "write_text", lambda self, *arguments, **keywords: 0)
    with pytest.raises(next_version.Refused, match="reads back as 2026.8.0"):
        next_version.write_manifest("2026.9.0", manifest)


def test_help_names_what_the_script_does(capsys: pytest.CaptureFixture[str]) -> None:
    """`--help` opens with the first line of the module docstring."""
    with pytest.raises(SystemExit):
        next_version.main(["--help"])
    assert next_version.__doc__.splitlines()[0] in capsys.readouterr().out


def test_main_returns_zero_when_it_prints_a_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A version printed is a success: the exit status is exactly 0."""
    monkeypatch.chdir(_repo(tmp_path, []))
    assert next_version.main(["--date=2026-09-15"]) == 0
