# Operations runbook

What to watch, and what to do when something goes wrong, for whoever holds the
merge button on a repository that [Hive](https://github.com/hivecommons/hive)
agents work on. Each entry gives the signal first and the response after it.
The rules behind the responses are in [docs/SECURITY-AI.md](SECURITY-AI.md);
this page does not restate them.

## What to watch

| Signal | Where it shows up | Healthy |
|---|---|---|
| Checks on `master` | the CI, Coverage gate and Validate workflows | all six required checks green ([docs/branch-protection.md](branch-protection.md)) |
| Nightly compliance, 06:17 UTC | the Nightly compliance workflow | `pinned Home Assistant` green; no open `Nightly compliance failing` issue |
| Home Assistant advance warning | the `latest Home Assistant (advance warning)` job in the same run | no open `Nightly latest Home Assistant leg failing` issue, or one already understood |
| Monthly release, 09:00 UTC on the 1st | the Release workflow | the run publishes, or skips because nothing user-visible changed; a red run is covered under [A release is refused](#a-release-is-refused) |
| Agent pull requests waiting | `gh pr list -R Danathar/sensi --label hold` | only outreach pull requests are held; reviewed promptly, none left to go stale |

## Stopping the agents

**Signal:** agents are producing pull requests faster than they can be
reviewed, or one is repeating a mistake.

Pause this repository in Hive. Hive records the pause, and who paused it,
when and why where known, under `project.paused_repos` in its
configuration. A pause stops agent activity here and leaves open pull
requests where they are. Nothing in this repository has to change, because
nothing in it starts an agent.

## An agent pull request is wrong

**Signal:** a pull request from `danathar-atomic-hive` that should not merge.

Comment on what is wrong, or close it with the reason. Close it before its checks go green, because a non-outreach pull
request merges on its own once they pass; an outreach pull request keeps
the `hold` label until someone has reviewed it. The
footer at the end of the body names the agent that opened it
(`— hive: agent=<name>`), which tells you which lane the mistake came from.

If two agent pull requests make the same change, keep the better one. Close
the other with a comment linking what superseded it, as was done for #384
and #385.

## An agent pull request touches the security boundary

**Signal:** an agent's diff edits `.github/workflows/`, `.claude/settings.json`,
`.claude/hooks/`, `.claude/commands/`, `scripts/run_tests.py` or
`docs/SECURITY-AI.md`.

First check whether AGENTS.md "Owner's standing decisions" (Tightening a
check file, or a workflow edit that adds no access) covers the whole diff. If
it does, handle it like any other pull request.

Otherwise close it. Those paths are outside what an automated change may touch
([docs/SECURITY-AI.md, "Never"](SECURITY-AI.md#never)). If the change is
right anyway, a person makes it in a pull request of their own.
`.github/CODEOWNERS` lists these paths in its control-plane section.

## The nightly run fails

**Signal:** an open issue titled `Nightly compliance failing`. The pinned leg
failed, which is the same configuration pull requests are gated on, so
something broke without a code change.

Open the linked run and compare the `Record resolved versions` step summary
with the last green run. A changed transitive dependency is the usual cause.
Fix it in a pull request. The issue closes itself when a later nightly is
green again.

A failure in `latest Home Assistant (advance warning)` gates nothing and
leaves the run green, so it opens an issue of its own,
`Nightly latest Home Assistant leg failing`, which closes itself when that leg
passes again. Treat it as notice that the next Home Assistant upgrade needs
work, and read the warnings summary in that job's log.

A leg stopped for running too long ends cancelled, and is reported the same
way: neither issue closes on anything but a pass. The latest leg's issue shows
`cancelled`, `skipped` or `not run` when that leg did not finish its tests.

## No Renovate pull request appears

**Signal:** no pull request from `app/renovate` in the last month, although
[`renovate.json`](../renovate.json) asks for a weekly grouped update of the
pinned GitHub Actions.

First look for the issue titled `Dependency Dashboard`. Renovate keeps it up to
date, and it lists the updates that are waiting and any problem with the
configuration.

If that issue does not exist, Renovate has never run here. This repository is a
fork, so `renovate.json` has to say `"forkProcessing": "enabled"`, and the
Renovate GitHub App needs access to the repository. Only the owner can grant
that, in the App's settings on GitHub.

Routine updates carry the `hive-review` label, and the hive merges them after
checks and review. A major update has no label and waits for a person. Read a
bump like any other workflow change ([review-rubric.md](review-rubric.md)) and
watch the `actions/labeler` bump against `.github/labeler.yml`, because major
versions of that action can change its config format.

## A release is refused

**Signal:** the Release workflow fails at one of the steps below. Each one
stops before anything is tagged, so nothing has been published.

- **`Validate the version`**, with "Tag ... already exists": the manifest
  still carries the number of the last release. The scheduled run on the 1st
  does this whenever something under `custom_components/sensi` changed but
  the version-bump pull request was not merged first, as on 2026-10-01. Run
  the Release workflow with **prepare**, close and reopen the pull request it
  opens so its checks start, merge it, then dispatch the release again. The
  hive may open that pull request itself instead (see
  [A version-bump pull request without prepare](#a-version-bump-pull-request-without-prepare)).
  The step's other refusals (a number that is not CalVer, is not newer than the
  latest tag, or disagrees with the pre-release box) mean the bump pull
  request carried the wrong number: run **prepare** again with the right one.
- **`Decide the version`**: the manifest's version is not CalVer, or the
  version typed into a manual run is not the one the manifest carries. The
  workflow releases what the manifest says; to release a different number,
  run **prepare** for it and merge that first.
- **`Require green checks on this commit`**: the commit on `master` has a
  check that is not green. Fix or rerun that check on `master`, then dispatch
  the release again. Do not work around the step: it is what keeps a commit
  with a red check from being published.

[CONTRIBUTING.md, "Releases"](../CONTRIBUTING.md#releases) has the full two-step
procedure.

### A version-bump pull request without prepare

The hive may open the version-bump pull request itself, without running
**prepare**, under the AGENTS.md standing decision "Version bump for a
scheduled release". It picks the number with the script **prepare** runs,
[`scripts/next_version.py`](../scripts/next_version.py), so the two cannot
disagree: this month's `.0` if there has not been one yet, otherwise the next
patch. From an up-to-date `master`, with the tags fetched:

```bash
git fetch --tags origin
git switch --create release/"$(python3 scripts/next_version.py)" origin/master
python3 scripts/next_version.py --write   # sets the manifest version, prints it
git diff -- custom_components/sensi/manifest.json
```

Add `docs/release-notes/<version>.md` in the same pull request. It is placed
above the generated list on the release page: say what to know before
upgrading, and include a line starting `**Checked on a real thermostat:**`.
That line says `not recorded` unless a person says what they checked; agents
never claim a check. If the file already exists, update it. A missing file
does not stop the release.

Commit the manifest and the notes file with `git commit -s` as
`chore(release): <version>`, push the branch, and open the pull request with the
same title. It is reviewed and merged like any other. If `scripts/next_version.py` refuses
(`Tag <version> already exists`) or changes nothing, the manifest already
carries an unreleased version: dispatch the release instead.

## `master` may no longer be protected

**Signal:** a ruleset change in the repository settings, or any doubt.

Run `python3 scripts/check_ruleset.py` (it needs admin on the repository). It
compares the live ruleset with `.github/rulesets/master.json` and fails on
any weakening. `--offline` checks only the committed definition.

## A credential is exposed

Follow [docs/SECURITY-AI.md, "If a credential is exposed"](SECURITY-AI.md#if-a-credential-is-exposed):
rotate first, investigate second.
