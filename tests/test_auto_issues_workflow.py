"""`.github/workflows/auto-issues.yml`: a failure nobody would see opens an issue.

The monthly `Release` run refuses to tag a version that is already released,
so it fails every month until somebody bumps the manifest by hand (#669). A red
scheduled run tells nobody but whoever last edited its cron line, and no pull
request carries its check. `auto-issues.yml` is what turns that failure into an
issue someone sees; the maintainer decided on #669 that the run keeps failing
and this reports it, rather than the run being made to pass.

The same holds for CI's advisory `mutation (changed lines)` job, whose pull
request can merge before it finishes, or after it has already failed. The
maintainer decided on #739 that it stays advisory and that a failure on a
merged pull request is reported here.

Two things are asserted, and both fail quietly when they drift:

* The trigger. `workflow_run` matches the watched workflow by its `name:`, not
  its file name, so renaming `Release` silently stops the reporting. The
  watched list is checked against the name in `release.yml` and against every
  workflow that declares a schedule, so a new scheduled workflow is either
  watched or named here as reporting for itself.
* The shell. Its `run:` body is extracted from the workflow and executed under
  `bash` with `gh` stubbed on `PATH`, the way `test_nightly_workflow.py` runs
  the nightly `report` step. Only a failed run on the default branch of this
  repository that a schedule started may open or update an issue, and a run
  that ended `cancelled` counts as failed, since a job stopped at its time
  limit ends that way; the tracking issue is found by exact title and by the
  Actions bot as author, since anyone can open an issue with that title; a
  listing that fails must fail the step, or it would read as "no issue open"
  and file a duplicate. The mutation report is run the same way: only a
  mutation job that failed or was cancelled, on the commit a pull request has
  merged into the default branch, may open or update its own tracking issue.
"""

import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest
import yaml

from tests._workflows import workflow_paths

_ROOT = Path(__file__).resolve().parents[1]
_WORKFLOWS = _ROOT / ".github" / "workflows"
_WORKFLOW = _WORKFLOWS / "auto-issues.yml"

_JOB = "track"
_STEP = "Report the failed scheduled run"

_MUTATION_JOB = "mutation"
_MUTATION_STEP = "Report a mutation failure on a merged pull request"

_REPO = "Danathar/sensi"
_RUN_URL = f"https://github.com/{_REPO}/actions/runs/1234567890"
_SHA = "a" * 40
_MERGE_SHA = "c" * 40
_RUN_ID = "1234567890"
_JOB_NAME = "mutation (changed lines)"
_JOB_URL = f"{_RUN_URL}/job/987654321"

# Written out here rather than read from the workflow, so a change to the title
# has to be made in both places deliberately.
_TITLE = "Scheduled run failing: Release"
_MUTATION_TITLE = "Mutation check failed on a merged pull request"

# Scheduled workflows `auto-issues.yml` deliberately does not watch, each with
# the reason.
_SELF_REPORTING = {
    "Nightly compliance": "its own `report` job keeps one issue and closes it",
}

_EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}")


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _triggers(document: dict) -> dict:
    """Return the `on:` block; PyYAML reads a bare `on` key as `True`."""

    return document.get("on", document.get(True)) or {}


def _step(job: str = _JOB, name: str = _STEP) -> dict:
    for step in _load(_WORKFLOW)["jobs"][job]["steps"]:
        if step.get("name") == name:
            return step
    raise AssertionError(
        f"the {job!r} job in auto-issues.yml has no step named {name!r}; "
        "these tests cover its logic and must be updated with it"
    )


def test_the_workflow_exists_and_is_named() -> None:
    """The workflow file is committed and named `Auto issues`."""
    assert _WORKFLOW.is_file(), "no auto-issues workflow, so a failed release is silent"
    assert _load(_WORKFLOW)["name"] == "Auto issues"


def test_it_runs_when_the_release_or_ci_workflow_completes() -> None:
    """It triggers only on a completed run of the two workflows, by their names."""
    release_name = _load(_WORKFLOWS / "release.yml")["name"]
    ci_name = _load(_WORKFLOWS / "ci.yml")["name"]

    trigger = _triggers(_load(_WORKFLOW))

    assert set(trigger) == {"workflow_run"}, "it must run on nothing else"
    assert trigger["workflow_run"]["workflows"] == [release_name, ci_name]
    assert trigger["workflow_run"]["types"] == ["completed"]
    assert "branches" not in trigger["workflow_run"], (
        "the shell compares the branch to the default branch; a filter here "
        "would have to be renamed with it"
    )


def test_it_watches_every_scheduled_workflow_not_reporting_for_itself() -> None:
    """Every scheduled workflow is watched here or reports its own failures."""
    scheduled = {}
    for path in workflow_paths():
        document = _load(path)
        if "schedule" in _triggers(document):
            scheduled[document["name"]] = path.name
    assert "Release" in scheduled, "release.yml no longer has a schedule"

    watched = set(_triggers(_load(_WORKFLOW))["workflow_run"]["workflows"])
    ci_name = _load(_WORKFLOWS / "ci.yml")["name"]
    assert ci_name not in scheduled, "CI is watched for pull requests, not a schedule"

    assert watched - {ci_name} == set(scheduled) - set(_SELF_REPORTING)
    assert set(_SELF_REPORTING) <= set(scheduled), (
        "a workflow listed as reporting for itself no longer runs on a schedule"
    )


def test_only_the_jobs_that_file_issues_can_write_them() -> None:
    """Each job's token can write issues and nothing else."""
    document = _load(_WORKFLOW)

    assert document["permissions"] == {}
    for job in document["jobs"].values():
        assert job["permissions"] == {"issues": "write"}


def test_it_runs_no_code_from_the_watched_run() -> None:
    """No checkout, no action, and no `${{ }}` inside a script."""

    document = _load(_WORKFLOW)

    assert list(document["jobs"]) == [_JOB, _MUTATION_JOB]
    for job in document["jobs"].values():
        assert "uses" not in job, job
        for step in job["steps"]:
            assert "uses" not in step, step
            assert not _EXPRESSION.search(step.get("run", "")), (
                f"step {step.get('name')!r} puts an expression in `run:`; the "
                "workflow run's fields must reach the shell through `env:`"
            )


def test_each_job_runs_only_for_the_runs_it_reports() -> None:
    """The Release job takes Release runs; the other, CI pushes and unpassed pulls."""
    jobs = _load(_WORKFLOW)["jobs"]

    assert jobs[_JOB]["if"] == "github.event.workflow_run.name == 'Release'"
    assert jobs[_MUTATION_JOB]["if"] == (
        "github.event.workflow_run.name == 'CI' && "
        "(github.event.workflow_run.event == 'push' || "
        "(github.event.workflow_run.event == 'pull_request' && "
        "github.event.workflow_run.conclusion != 'success'))"
    )


def test_concurrency_is_per_job_and_queues_every_waiting_run() -> None:
    """A skipped job joins no group; `queue: max` stops any run displacing a report."""
    document = _load(_WORKFLOW)

    assert "concurrency" not in document
    for job in document["jobs"].values():
        assert job["concurrency"] == {
            "group": "auto-issues-${{ github.event.workflow_run.name }}",
            "cancel-in-progress": False,
            "queue": "max",
        }


def test_the_reported_job_is_the_one_ci_names() -> None:
    """Renaming the mutation job in `ci.yml` would silently stop the reporting."""
    ci_job = _load(_WORKFLOWS / "ci.yml")["jobs"]["mutation"]

    assert ci_job["name"] == _JOB_NAME
    assert _step(_MUTATION_JOB, _MUTATION_STEP)["env"]["JOB_NAME"] == _JOB_NAME


@pytest.fixture(name="stubs")
def stubs_fixture(tmp_path: Path) -> Path:
    """Build a PATH directory holding a recording `gh`.

    Like the real one its `issue` commands fail without `--repo` (the jobs check
    nothing out, so there is no git remote to read). It answers `issue list`
    with `$GH_ISSUES` unless `$GH_LIST_FAIL` is set, answers `api` for a run's
    jobs with `$GH_JOBS`, for a commit's pull requests with `$GH_PULLS` and for
    a workflow's runs with `$GH_RUNS` unless `$GH_API_FAIL` names that path's
    last segment, and records each call's arguments and stdin.
    """

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "gh"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "arguments = sys.argv[1:]\n"
        'reads = arguments[:2] in (["issue", "create"], ["issue", "comment"])\n'
        'body = sys.stdin.read() if reads else ""\n'
        'with open(os.environ["GH_LOG"], "a", encoding="utf-8") as log:\n'
        '    log.write(json.dumps({"args": arguments, "stdin": body}) + "\\n")\n'
        'if arguments[:1] == ["api"]:\n'
        '    kind = arguments[1].split("?")[0].rsplit("/", 1)[-1]\n'
        '    if os.environ.get("GH_API_FAIL") == kind:\n'
        '        sys.stderr.write("gh: api failed\\n")\n'
        "        sys.exit(1)\n"
        '    print(os.environ["GH_" + kind.upper()])\n'
        "    sys.exit(0)\n"
        'if "--repo" not in arguments:\n'
        '    sys.stderr.write("gh: no --repo; not a git repository\\n")\n'
        "    sys.exit(1)\n"
        'if arguments[:2] == ["issue", "list"]:\n'
        '    if os.environ.get("GH_LIST_FAIL"):\n'
        '        sys.stderr.write("gh: listing failed\\n")\n'
        "        sys.exit(1)\n"
        '    print(os.environ.get("GH_ISSUES", "[]"))\n'
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    return bin_dir


def _issue(
    number: int, title: str = _TITLE, author: str = "app/github-actions"
) -> dict:
    return {"number": number, "title": title, "author": {"login": author}}


class Result:
    """One run of the step: its exit status, stderr and recorded `gh` calls."""

    def __init__(
        self, completed: subprocess.CompletedProcess, calls: list[dict]
    ) -> None:
        """Keep what the assertions read from the finished process."""
        self.returncode = completed.returncode
        self.stderr = completed.stderr
        self.calls = calls

    def starting(self, *prefix: str) -> list[dict]:
        """Return the recorded `gh` calls whose arguments begin with `prefix`."""
        return [c for c in self.calls if c["args"][: len(prefix)] == list(prefix)]


def _run(
    tmp_path: Path,
    stubs: Path,
    *,
    issues: list[dict] | None = None,
    conclusion: str = "failure",
    event: str = "schedule",
    branch: str = "master",
    head_repo: str = _REPO,
    workflow: str = "Release",
    list_fails: bool = False,
) -> Result:
    """Run the step with the given workflow-run context and issue tracker."""

    context = {
        "github.token": "gh-token",
        "github.repository": _REPO,
        "github.event.repository.default_branch": "master",
        "github.event.workflow_run.name": workflow,
        "github.event.workflow_run.event": event,
        "github.event.workflow_run.head_branch": branch,
        "github.event.workflow_run.head_repository.full_name": head_repo,
        "github.event.workflow_run.head_sha": _SHA,
        "github.event.workflow_run.conclusion": conclusion,
        "github.event.workflow_run.html_url": _RUN_URL,
    }
    stubbed = {
        "GH_ISSUES": json.dumps(issues or []),
        "GH_LIST_FAIL": "1" if list_fails else "",
    }
    return _execute(tmp_path, stubs, _step(), context, stubbed)


def _execute(
    tmp_path: Path,
    stubs: Path,
    step: dict,
    context: dict[str, str],
    stubbed: dict[str, str],
) -> Result:
    """Render the step's `env:`, run its script and collect the `gh` calls."""

    log = tmp_path / "gh.log"
    log.write_text("", encoding="utf-8")

    def render(value: str) -> str:
        def replace(match: re.Match[str]) -> str:
            expression = match.group(1).strip()
            assert expression in context, f"no test supplies {expression}"
            return context[expression]

        return _EXPRESSION.sub(replace, str(value))

    environment = {
        "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "GH_LOG": str(log),
        **stubbed,
    }
    environment.update({k: render(v) for k, v in (step.get("env") or {}).items()})

    completed = subprocess.run(  # noqa: S603
        ["bash", "-c", step["run"]],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    calls = [
        json.loads(line)
        for line in log.read_text(encoding="utf-8").splitlines()
        if line
    ]
    return Result(completed, calls)


def test_a_failed_scheduled_release_opens_an_issue(tmp_path: Path, stubs: Path) -> None:
    """The first failure opens an issue linking the run and the commit."""
    result = _run(tmp_path, stubs)

    assert result.returncode == 0, result.stderr
    (create,) = result.starting("issue", "create")
    assert create["args"][create["args"].index("--title") + 1] == _TITLE
    assert create["args"][create["args"].index("--repo") + 1] == _REPO
    assert _RUN_URL in create["stdin"]
    assert _SHA in create["stdin"]
    assert not result.starting("issue", "comment")
    assert not result.starting("issue", "close")


@pytest.mark.parametrize(
    "conclusion", ["failure", "timed_out", "startup_failure", "cancelled"]
)
def test_every_kind_of_failure_is_reported(
    tmp_path: Path, stubs: Path, conclusion: str
) -> None:
    """A timeout, a cancel or a startup failure is reported like a failure."""
    result = _run(tmp_path, stubs, conclusion=conclusion)

    assert result.returncode == 0, result.stderr
    (create,) = result.starting("issue", "create")
    assert f"- Conclusion: `{conclusion}`" in create["stdin"]


def test_a_further_failure_comments_on_the_open_issue(
    tmp_path: Path, stubs: Path
) -> None:
    """A second failure comments on the oldest open tracking issue."""
    result = _run(tmp_path, stubs, issues=[_issue(9), _issue(7)])

    assert result.returncode == 0, result.stderr
    assert not result.starting("issue", "create")
    (comment,) = result.starting("issue", "comment")
    assert comment["args"][2] == "7", "comment on the oldest tracking issue"
    assert _RUN_URL in comment["stdin"]


def test_a_cancelled_scheduled_release_comments_on_the_open_issue(
    tmp_path: Path, stubs: Path
) -> None:
    """A run stopped at its time limit is not a pass: the issue is told."""
    result = _run(tmp_path, stubs, issues=[_issue(7)], conclusion="cancelled")

    assert result.returncode == 0, result.stderr
    assert not result.starting("issue", "create")
    assert not result.starting("issue", "close")
    (comment,) = result.starting("issue", "comment")
    assert comment["args"][2] == "7"
    assert "`cancelled`" in comment["stdin"]


def test_an_issue_with_the_title_from_someone_else_is_not_the_tracking_issue(
    tmp_path: Path, stubs: Path
) -> None:
    """Only an issue the Actions bot opened counts as the tracking issue."""
    squatted = [_issue(3, author="someone"), _issue(4, title="Something else")]

    result = _run(tmp_path, stubs, issues=squatted)

    assert result.returncode == 0, result.stderr
    assert len(result.starting("issue", "create")) == 1
    assert not result.starting("issue", "comment")


def test_a_failed_listing_fails_the_step_instead_of_filing_a_duplicate(
    tmp_path: Path, stubs: Path
) -> None:
    """A failed `gh issue list` fails the step rather than reading as none open."""
    result = _run(tmp_path, stubs, list_fails=True)

    assert result.returncode != 0
    assert not result.starting("issue", "create")
    assert not result.starting("issue", "comment")


@pytest.mark.parametrize(
    "overrides",
    [
        {"event": "workflow_dispatch"},
        {"event": "push"},
        {"branch": "release/2026.12.0"},
        {"head_repo": "someone/sensi"},
        {"conclusion": "success"},
        {"conclusion": "cancelled", "event": "push"},
        {"conclusion": "cancelled", "event": "pull_request"},
        {"conclusion": "cancelled", "event": "workflow_dispatch"},
        {"conclusion": "skipped"},
    ],
    ids=lambda overrides: ",".join(f"{k}={v}" for k, v in overrides.items()),
)
def test_a_run_that_is_not_an_unattended_failure_touches_nothing(
    tmp_path: Path, stubs: Path, overrides: dict
) -> None:
    """A pass, a skip, a run no schedule started or another branch: no `gh` call."""
    result = _run(tmp_path, stubs, issues=[_issue(7)], **overrides)

    assert result.returncode == 0, result.stderr
    assert result.calls == []


def _pull(
    number: int = 733,
    *,
    merged_at: str | None = "2026-11-30T14:35:50Z",
    head_sha: str = _SHA,
    base: str = "master",
    base_repo: str = _REPO,
    merge_sha: str = _MERGE_SHA,
) -> dict:
    return {
        "number": number,
        "merged_at": merged_at,
        "merge_commit_sha": merge_sha,
        "head": {"sha": head_sha},
        "base": {"ref": base, "repo": {"full_name": base_repo}},
    }


def _ci_run(
    *,
    run_id: str = _RUN_ID,
    number: int = 5,
    status: str = "completed",
    updated_at: str = "2026-11-30T14:00:00Z",
) -> dict:
    return {
        "id": int(run_id),
        "run_number": number,
        "run_attempt": 2,
        "status": status,
        "updated_at": updated_at,
    }


def _run_mutation(
    tmp_path: Path,
    stubs: Path,
    *,
    conclusion: str | None = "failure",
    pulls: list[dict] | None = None,
    issues: list[dict] | None = None,
    api_fails: str = "",
    list_fails: bool = False,
    event: str = "pull_request",
    runs: list[dict] | None = None,
) -> Result:
    """Run the mutation report for a CI run whose mutation job ended `conclusion`.

    With `event="push"` the completed run is the one for the merge commit, and
    `runs` are the CI runs of the merged head.

    `None` leaves the mutation job out of the run. A failed `pytest` job is
    always listed first, so reading any job but the named one shows.
    """

    jobs = [{"name": "pytest (Python 3.14)", "conclusion": "failure"}]
    if conclusion is not None:
        jobs.append({"name": _JOB_NAME, "conclusion": conclusion, "html_url": _JOB_URL})
    context = {
        "github.token": "gh-token",
        "github.repository": _REPO,
        "github.event.repository.default_branch": "master",
        "github.event.workflow_run.event": event,
        "github.event.workflow_run.id": _RUN_ID,
        "github.event.workflow_run.run_attempt": "2",
        "github.event.workflow_run.head_sha": _SHA,
    }
    if event == "push":
        context["github.event.workflow_run.id"] = "42"
        context["github.event.workflow_run.run_attempt"] = "1"
        context["github.event.workflow_run.head_sha"] = _MERGE_SHA
    stubbed = {
        "GH_JOBS": json.dumps({"total_count": len(jobs), "jobs": jobs}),
        "GH_PULLS": json.dumps([_pull()] if pulls is None else pulls),
        "GH_ISSUES": json.dumps(issues or []),
        "GH_LIST_FAIL": "1" if list_fails else "",
        "GH_API_FAIL": api_fails,
        "GH_RUNS": json.dumps({"workflow_runs": [_ci_run()] if runs is None else runs}),
    }
    step = _step(_MUTATION_JOB, _MUTATION_STEP)
    return _execute(tmp_path, stubs, step, context, stubbed)


@pytest.mark.parametrize("conclusion", ["failure", "timed_out", "cancelled"])
def test_a_mutation_failure_on_a_merged_pull_request_opens_an_issue(
    tmp_path: Path, stubs: Path, conclusion: str
) -> None:
    """The issue names the pull request, the job, the conclusion and the commit."""
    result = _run_mutation(tmp_path, stubs, conclusion=conclusion)

    assert result.returncode == 0, result.stderr
    assert [call["args"] for call in result.starting("api")] == [
        ["api", f"repos/{_REPO}/actions/runs/{_RUN_ID}/attempts/2/jobs?per_page=100"],
        ["api", f"repos/{_REPO}/commits/{_SHA}/pulls?per_page=100"],
    ]
    (create,) = result.starting("issue", "create")
    assert create["args"][create["args"].index("--title") + 1] == _MUTATION_TITLE
    assert create["args"][create["args"].index("--repo") + 1] == _REPO
    assert "- Pull request: #733" in create["stdin"]
    assert f"- Job: {_JOB_URL}" in create["stdin"]
    assert f"- Conclusion: `{conclusion}`" in create["stdin"]
    assert f"- Commit: {_SHA}" in create["stdin"]
    assert not result.starting("issue", "comment")
    assert not result.starting("issue", "close")


def test_a_further_mutation_failure_comments_on_the_open_issue(
    tmp_path: Path, stubs: Path
) -> None:
    """One tracking issue: a later merged pull request is added to the oldest."""
    issues = [_issue(9, title=_MUTATION_TITLE), _issue(7, title=_MUTATION_TITLE)]

    result = _run_mutation(tmp_path, stubs, pulls=[_pull(741)], issues=issues)

    assert result.returncode == 0, result.stderr
    assert not result.starting("issue", "create")
    (comment,) = result.starting("issue", "comment")
    assert comment["args"][2] == "7"
    assert "#741" in comment["stdin"]
    assert _JOB_URL in comment["stdin"]
    assert _SHA in comment["stdin"]


def test_the_mutation_report_ignores_other_tracking_issues(
    tmp_path: Path, stubs: Path
) -> None:
    """Neither the Release issue nor a look-alike from a person is reused."""
    issues = [_issue(3, title=_MUTATION_TITLE, author="someone"), _issue(4)]

    result = _run_mutation(tmp_path, stubs, issues=issues)

    assert result.returncode == 0, result.stderr
    assert len(result.starting("issue", "create")) == 1
    assert not result.starting("issue", "comment")


@pytest.mark.parametrize("conclusion", ["success", "skipped", None])
def test_a_red_run_whose_mutation_job_did_not_fail_reports_nothing(
    tmp_path: Path, stubs: Path, conclusion: str | None
) -> None:
    """Another job turning the run red is not a mutation result."""
    result = _run_mutation(tmp_path, stubs, conclusion=conclusion)

    assert result.returncode == 0, result.stderr
    assert not result.starting("issue")


@pytest.mark.parametrize(
    "pulls",
    [
        [],
        [_pull(merged_at=None)],
        [_pull(head_sha="b" * 40)],
        [_pull(base="release/2026.12.0")],
        [_pull(base_repo="someone/sensi")],
    ],
    ids=["none", "not-merged", "superseded-head", "other-branch", "other-repo"],
)
def test_a_mutation_failure_without_a_merge_of_that_commit_reports_nothing(
    tmp_path: Path, stubs: Path, pulls: list[dict]
) -> None:
    """Only the commit a pull request merged into the default branch counts."""
    result = _run_mutation(tmp_path, stubs, pulls=pulls)

    assert result.returncode == 0, result.stderr
    assert not result.starting("issue")


@pytest.mark.parametrize(
    "failure",
    [{"api_fails": "jobs"}, {"api_fails": "pulls"}, {"list_fails": True}],
    ids=["jobs", "pulls", "issues"],
)
def test_a_failed_lookup_fails_the_mutation_report(
    tmp_path: Path, stubs: Path, failure: dict
) -> None:
    """A call that failed must not read as nothing to report, or none open."""
    result = _run_mutation(tmp_path, stubs, **failure)

    assert result.returncode != 0
    assert not result.starting("issue", "create")
    assert not result.starting("issue", "comment")


def test_a_pull_request_merged_with_a_failed_result_is_reported_at_the_push(
    tmp_path: Path, stubs: Path
) -> None:
    """The result came first, so CI on the merge commit reports the merged head."""
    result = _run_mutation(tmp_path, stubs, event="push")

    assert result.returncode == 0, result.stderr
    assert [call["args"] for call in result.starting("api")] == [
        ["api", f"repos/{_REPO}/commits/{_MERGE_SHA}/pulls?per_page=100"],
        [
            "api",
            f"repos/{_REPO}/actions/workflows/ci.yml/runs"
            f"?event=pull_request&head_sha={_SHA}&per_page=100",
        ],
        ["api", f"repos/{_REPO}/actions/runs/{_RUN_ID}/attempts/2/jobs?per_page=100"],
        ["api", f"repos/{_REPO}/commits/{_SHA}/pulls?per_page=100"],
    ]
    (create,) = result.starting("issue", "create")
    assert "- Pull request: #733" in create["stdin"]
    assert f"- Job: {_JOB_URL}" in create["stdin"]
    assert f"- Commit: {_SHA}" in create["stdin"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"pulls": []},
        {"pulls": [_pull(merged_at=None)]},
        {"pulls": [_pull(merge_sha="b" * 40)]},
        {"pulls": [_pull(base="release/2026.12.0")]},
        {"pulls": [_pull(base_repo="someone/sensi")]},
        {"runs": []},
        {"runs": [_ci_run(status="in_progress")]},
        {"runs": [_ci_run(updated_at="2026-11-30T15:27:05Z")]},
        {"conclusion": "success"},
    ],
    ids=[
        "no-pull-request",
        "not-merged",
        "other-merge-commit",
        "other-branch",
        "other-repo",
        "no-ci-run",
        "still-running",
        "finished-after-the-merge",
        "passed",
    ],
)
def test_a_push_with_no_failed_result_at_its_merge_reports_nothing(
    tmp_path: Path, stubs: Path, overrides: dict
) -> None:
    """A direct push, a later result or a pass is not this path's to report."""
    result = _run_mutation(tmp_path, stubs, event="push", **overrides)

    assert result.returncode == 0, result.stderr
    assert not result.starting("issue")


def test_the_push_report_reads_only_the_newest_run_of_the_merged_head(
    tmp_path: Path, stubs: Path
) -> None:
    """A run that a newer one replaced is not read, whatever order they list in."""
    runs = [
        _ci_run(run_id="222", number=6),
        _ci_run(run_id="111", number=4),
    ]

    result = _run_mutation(tmp_path, stubs, event="push", runs=runs)

    assert result.returncode == 0, result.stderr
    (jobs,) = [c for c in result.starting("api") if "/jobs" in c["args"][1]]
    assert "/actions/runs/222/" in jobs["args"][1]


@pytest.mark.parametrize("failing", ["pulls", "runs", "jobs"])
def test_a_failed_lookup_fails_the_push_report(
    tmp_path: Path, stubs: Path, failing: str
) -> None:
    """A call that failed must not read as nothing to report."""
    result = _run_mutation(tmp_path, stubs, event="push", api_fails=failing)

    assert result.returncode != 0
    assert not result.starting("issue", "create")
    assert not result.starting("issue", "comment")
