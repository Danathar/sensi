# AGENTS.md

Guidance for coding agents working in this repository. Humans should read
[CONTRIBUTING.md](CONTRIBUTING.md); this file is the same ground truth written
for an agent that has to act without asking.

This is the canonical instruction file. `CLAUDE.md`,
`.github/copilot-instructions.md` and `.cursor/rules/` all point here — change
this file, and re-check those if the change affects a rule they restate.

## What this repository is

A [Home Assistant](https://www.home-assistant.io/) custom integration for
[Sensi](https://sensi.emerson.com/en-us) thermostats, distributed through HACS.
Domain: `sensi`. All shipped code lives in `custom_components/sensi/`.

It talks to `rt.sensiapi.io` over socket.io using the protocol the Sensi mobile
app uses. **That protocol is reverse engineered and undocumented.** Emerson can
change it without notice, and there is no spec to check against. Almost every
convention below follows from that one fact.

## Commands

```bash
pip install -r requirements_test.txt   # Python >= 3.14.2

python3 scripts/run_tests.py           # whole suite (~11s)
python3 scripts/run_tests.py tests/e2e # end-to-end only
python3 scripts/run_tests.py --cov=custom_components.sensi --cov-report=term-missing

ruff check .                           # lint  (config: ruff.toml)
ruff format --check .                  # format (ruff format . rewrites, and asks)

python3 scripts/check_requirements_sync.py
```

Run the test wrapper and both `ruff` commands before proposing a change. CI
runs exactly these, plus Home Assistant's `hassfest` and HACS validation. Only
the check forms run without a prompt. `ruff format .` rewrites every Python
file `ruff.toml` reaches, including the hook and the test wrapper the deny
rules protect, and `ruff.toml` itself is an ordinary editable file - so the
write form asks first. You should rarely need it: the PostToolUse hook formats
each `.py` file as you edit it. The
wrapper is `pytest` with three rules, because `.claude/settings.json` runs it
without a permission prompt: every target must be inside `tests/`; the options
that load code or drop the run into an interactive debugger (`-p`, `-c`, `-o`,
`--pyargs`, `--confcutdir`, `--tx`, `--px`, `--picked`, `--parent-branch`,
`--trace`, `--pdb`, `--pdbcls`) are refused; and so are the options that write
or delete a path of their own (`--junitxml`, `--log-file`, `--basetemp`,
`--cov-config`, and `--cov-report` with a destination such as `xml:DEST`).
`--cov-report=term-missing`, with or without `:skip-covered`, and a bare
`--cov-report=xml` are forwarded; the report then lands where `.coveragerc`
says. An argument starting with `@` is refused before any of the three, because
pytest replaces it with the lines of the file it names and none of those lines
is checked. `--pastebin` is refused as well: it uploads the session log to a
public paste service. Bare `pytest` still takes everything and asks first.

## Rules

**Never log, commit, or print a credential.** Access tokens, refresh tokens,
and real `icd_id` values must not appear in source, log samples, test fixtures,
commit messages, or PR descriptions. `utils.py` exports `redact_token` and
`redact_identifier` — use them for anything token- or identifier-shaped. This has already been a real incident in this
repository's history; treat it as the highest-priority rule here.

**Parse defensively.** Fields the app sends today may be missing tomorrow, and a
`KeyError` deep in a payload parser takes the whole integration down. Use
`.get()` with a sensible default and the `to_bool` / `to_int` / `to_float`
helpers in `utils.py`. Degrade to "unknown" rather than raising. `data.py` and
`capabilities.py` are the models for this.

**`except A, B:` without parentheses is correct here — do not "fix" it.**
This is [PEP 758](https://peps.python.org/pep-0758/) syntax, valid since Python
3.14, not the Python 2 form it resembles. `ruff.toml` sets
`target-version = "py314"`, under which the parentheses are redundant and
`ruff format` strips them back out — so adding them turns `ruff format --check`
red in CI. Nor can the tree reach an interpreter that rejects the form:
`hacs.json` pins Home Assistant `2026.10.4`, which itself requires Python 3.14.2,
and `tests/test_metadata.py` keeps that floor equal to the Home Assistant release
the pinned test dependency brings. Automated scanners have filed
this as a fatal syntax error five times (#79, #95, #133, #147, #148); run
`python3 -m py_compile` before reporting any syntax problem in this repository.

**The one exception is `.claude/hooks/`.** Claude Code runs those hooks under
whatever `python3` is first on PATH, not Home Assistant's 3.14, and a hook that
fails to parse exits 1, which Claude Code treats as "run the command anyway". So
the gate silently stopped refusing anything on a 3.13 host (#410). The hooks keep
the parenthesised `except (A, B):` form, `ruff.toml` targets them at py312, and
`tests/test_hooks_parse_on_older_python.py` checks they parse under 3.12.
The full account is in
[`.claude/memory/except-tuple-without-parentheses-is-valid.md`](.claude/memory/except-tuple-without-parentheses-is-valid.md).

**Do not add `pyproject.toml`.** It is gitignored on purpose — the devcontainer
image supplies one. Ruff config belongs in `ruff.toml`, pytest config in
`pytest.ini`.

**Keep `manifest.json` `requirements` in sync with `requirements_component.txt`.**
`scripts/check_requirements_sync.py` enforces this and CI fails on drift.

**Do not bump `manifest.json` `version` in an unrelated pull request.** The
version moves in a release pull request of its own, which `release.yml` opens
when it is run with `prepare`, or which the hive opens with
`scripts/next_version.py --write` (see "Owner's standing decisions") - the
release itself only tags the commit that lands. This fork uses CalVer (`YYYY.M.PATCH`, no `v` prefix) on its own line,
not upstream's 2.x semver - see CONTRIBUTING.md, "Releases".

**`strings.json` cannot contain literal URLs.** hassfest rejects them. Pass them
through `description_placeholders` instead — `SENSI_LOGIN_URL` in `const.py` is
the existing example.

**Changing an entity `unique_id`, the config flow, or the stored credential
shape is breaking** for existing installs. Do not do it incidentally; if a task
requires it, say so explicitly in the PR.

**This repository is a fork of `iprak/sensi`.** `manifest.json` `documentation`,
`issue_tracker` and `codeowners` point at *this* repository, not upstream. Home
Assistant sends users to `issue_tracker` when a custom integration raises, so
pointing it upstream files this fork's bugs on a maintainer who did not publish
this code. Credit for the original work belongs in `README.md` and `LICENSE.MIT`,
which is where it is - `codeowners` is a "who is responsible" field, not a
credit field. Do not point any of the three back at upstream.

## Findings about the Bash guard hook: what is in scope

The `PreToolUse` gate on Bash (`.claude/hooks/gate-git-file-arguments.py`)
catches **mistakes by an agent that is following these rules**. It is aimed at
the commands the allow list in `.claude/settings.json` runs without a prompt
(`git`, `gh`, the test wrapper, `ruff`): it refuses the options, redirections,
assignments and wrappers that make them read or write files the `Read` and
`Edit` deny rules withhold. It does not decide whether a push or any other
command is allowed; the permission rules do that. (The other hook,
`.claude/hooks/format-edited-python.sh`, only formats edited files.) The gate
is not a sandbox against an agent that is trying to get around it. A shell can
spell a command in endless ways, and a reader in a hook cannot keep up with all
of them. Do not file, and do not fix unprompted, findings of this kind:

- **Disguised spellings.** A blocked command gets through only when its name
  or arguments are written in a form nobody types in ordinary work: quote
  marks inside a word (`g"i"t`), brace, wildcard or extended-glob names
  (`{git,}`, `g?t`, `g@(i)t`), backslash-newline splits, `$'...'` escapes,
  variables or command substitution that build the name, or the same tricks
  inside a command string handed to another shell or wrapper program.

These are still in scope. File them as usual:

- **The hook fails open.** It crashes, times out, or is missing a tool, and
  the command runs unchecked.
- **An ordinary spelling gets through.** The command is written the way an
  agent would type it doing normal work: the plain name, its full path
  (`/usr/bin/git`), a documented short option or alias (`git diff -O FILE`
  for `--orderfile`), or the plain command behind a wrapper program
  (`timeout`, `xargs`, `flock`, `watch`). Wrapped commands stay in scope
  under the ruling on Danathar/atomic-image-builder#772.
- **A regression.** A case the hook's tests already cover stops being
  refused.
- **The hook blocks normal work it should allow.**

This is a standing ruling, not a gap to report: an agent that has to disguise
a command to run it is already breaking the rules in this file.

## Layout

```
custom_components/sensi/
  __init__.py      async_setup_entry / async_unload_entry, config option helpers
  auth.py          token refresh, credential storage
  client.py        socket.io client - connect, event queue, emit loop, setters
  setpoint_watch.py  re-sends a set_temperature the thermostat accepted then dropped
  config_flow.py   the UI setup flow - credentials in, config entry out
  coordinator.py   DataUpdateCoordinator wrapper (30s interval)
  data.py          SensiDevice / State - raw payload parsing
  capabilities.py  what a given thermostat model supports
  entity.py        shared base entity
  const.py         constants; LOGGER lives here
  event.py         dataclasses for the socket.io event payloads
  utils.py         to_bool / to_int / to_float / to_str / to_enum / to_dict / bool_to_onoff / redact_token / redact_identifier
  climate.py binary_sensor.py number.py sensor.py switch.py   platforms

tests/             one test module per source module
tests/e2e/         end-to-end tests against a scripted fake socket.io backend
tests/sample.json  captured (scrubbed) device payload
scripts/           repository checks
```

## Testing

Every source module has a matching `tests/test_<module>.py`. New behaviour needs
a test; a bug fix needs a test that fails before the fix.

`tests/e2e/` is different in kind. It patches `socketio.AsyncClient` with
`FakeSensiBackend` — a scripted stand-in for the Sensi server — and drives the
integration the way Home Assistant does: config flow, entry setup, platform
forwarding, service calls, coordinator refresh, unload. Reach for it when the
thing you want to prove spans more than one module, or when the assertion you
care about is "what actually went out on the wire".

Two things about that fake that are easy to get wrong:

- It implements `shutdown()` as well as `disconnect()`. `SensiClient._async_disconnect`
  calls `shutdown()` inside `contextlib.suppress(Exception)`, so a fake missing
  it looks like a clean teardown while doing nothing at all.
- The fixture sets `hass.config.units = US_CUSTOMARY_SYSTEM`, because the
  captured payloads report `display_scale: "f"`. Without it, temperature
  assertions are really assertions about Home Assistant's F-to-C rounding.

Coverage is gated at 93% by `.github/workflows/coverage-gate.yml`. Do not lower
the threshold to make a change pass.

Prefer adding a payload fixture under `tests/` over hand-building a dict inline
when the change is driven by a shape the existing fixtures do not cover. Scrub
it first.

## Commits and pull requests

[Conventional Commits](https://www.conventionalcommits.org/). The prefix no
longer decides the version - CalVer is chosen when the release is cut - but it
decides how the change reads in the generated release notes, which is what
users actually see:

| Prefix | Use for |
| --- | --- |
| `feat:` | a user-visible integration capability |
| `fix:` | a user-visible bug fix |
| `ci:` `docs:` `test:` `refactor:` `chore:` | everything else |

Tooling, CI, lint config, and agent instruction files are **not** `feat:`.
Mislabelling them puts maintenance work in front of users as a new feature.

Fill in `.github/pull_request_template.md`. The *How it was verified* and *Risk*
sections are the ones reviewers act on.

### Writing issues, PRs and comments

A person who was not in your head will read what you write. Write for them.

- **Start with a plain summary**: one or two short sentences saying what
  changed (or what is wrong), why it matters, and what the reader should look
  at or do. Someone who reads only that should still get the point. In a PR,
  that is the *What changed* section of the template.
- Put the rest under the template's remaining headings.
- Short sentences. One idea per bullet. No nested dash-clauses.
- Use this project's own words. If you coin a term, define it the first time
  you use it.
- Tell the reader what they can check themselves: the command to run, the file
  to open, the number to compare.
- Keep the body under about 300 words. Long evidence (full test output, logs,
  sample payloads) goes in a collapsed `<details>` block.
- Issues: state the problem as a user would see it, then the evidence, then the
  proposed fix. The title says what is wrong, not what kind of finding it is;
  keep any prefix the tooling requires.

## Reference

| Document | What it is for |
| --- | --- |
| [`docs/review-rubric.md`](docs/review-rubric.md) | what a review checks, in priority order |
| [`docs/quality.md`](docs/quality.md) | what each CI gate proves, and what is not covered at all |
| [`docs/metrics/`](docs/metrics/README.md) | change acceptance, and how to read it here |
| [`docs/risk-tiers.md`](docs/risk-tiers.md) | what the automatic `tier/*` label means and what it requires of you |
| [`docs/SECURITY-AI.md`](docs/SECURITY-AI.md) | what an agent may and may not do here - read this before acting autonomously |
| [`docs/reflections/`](docs/reflections/) | knowledge that outlived the change that produced it |
| [`.claude/checkpoint.md`](.claude/checkpoint.md) | where the repository stands right now |
| [`.claude/session-summary.md`](.claude/session-summary.md) | decisions already made, so they are not re-litigated |
| [`.claude/memory/`](.claude/memory/) | corrections that came out of real mistakes on this codebase |
| [`.github/prompts/`](.github/prompts/) | reusable prompts for triage, protocol changes, upgrades, review, release |

`.claude/settings.json` is checked in: it allows read-only inspection and the
test/lint commands without asking, asks before anything that pushes or
publishes, and runs a PostToolUse hook that sorts imports and formats any
edited `.py` file.

## When you are unsure

- A payload field you cannot find in `tests/sample.json` — say so rather than
  guessing its type. There is no schema to check against.
- Anything that would require a real thermostat to verify — implement it, and
  state plainly in the PR that it is unverified against hardware.
- A change that touches `auth.py` token handling — flag it for human review.

## Owner's standing decisions

The owner has already decided the cases below. Do not park them on
`stage/045-needs-decision` and do not ask the owner again. Decide, write
`Decision taken by hive: per AGENTS.md "Owner's standing decisions" (<case>)`
in the issue or PR body, and do the work. Risk tiers, review and merge rules
still apply to the pull request; this section only removes the question.

- **Adding or widening a check.** A gate proposal, or a gap in an existing
  check, where the change only adds a check or makes an existing one catch
  more (a policy pattern, a test, a lint rule, a read-only CI step). It must
  need no new permission, secret or token scope. Take your own
  recommendation. Between options, pick the stricter one that still passes
  the current tree, and fix any existing hits in the same PR.
  This holds even when the narrower behavior is written down or pinned by a
  test (a README sentence, a code comment, a "passes by design" test row, a
  note such as "a human edits this file"): turning a documented pass into a
  hit is widening, not overturning an owner decision. Only adding an
  allow-list entry or exception, removing a rule, or narrowing a match is
  loosening.
- **Tightening a check file, or a workflow edit that adds no access.** An
  edit that only makes a hook in `.claude/hooks/` refuse more, together with
  the lines of `docs/SECURITY-AI.md` that describe what it refuses. Or an edit
  in `.github/workflows/` that does none of these: adds a permission, secret,
  token scope or trigger; adds a third-party action the repository does not
  already use; removes or loosens a check; changes when a release is
  published. CI must be green and the hive's review must approve. The `Edit`
  deny rows for these paths stay, so the edit is made another way: say so in
  the pull request and list each protected file it changes. Every other edit
  to `.claude/settings.json`, `.claude/commands/` and `scripts/run_tests.py`,
  or to the rules in `docs/SECURITY-AI.md`, still goes to the owner.
- **Repeating an earlier decision.** A change the owner already approved in
  another `Danathar/*` repository: the same check, the same workflow fix, the
  same signature or record-line rollout. It is approved here too. Link the
  earlier issue or PR.
- **Routine updates.** Patch and minor updates of GitHub Actions and
  dependencies, digest and SHA pin updates included, with green CI.
  A major update counts too when another `Danathar/*` repository already
  runs the same version (the same release, or the same pinned SHA) on its
  default branch with green CI and this repository's CI is green on it.
  Name that repository and file in the pull request.
- **Fixing a red scheduled run.** When a scheduled or nightly run fails and
  the cause is in this repository (a script, a test, a pin, a timeout), fix
  it. File for the owner only when the fix needs something in the list below.
- **Narrowing a check so a fix can land.** A bug fix that cannot land without
  narrowing an existing check (a test, a policy pattern, a lint rule): changing
  the check's own condition (a pattern, match or threshold) so it stops refusing
  what the fix needs, without naming that input. The narrowed check must still
  refuse everything else it refused before, a test must show it still refuses
  the rest, and the hive's review must approve. A change that names one file,
  path, ID, string or test case to skip is an exception, not narrowing. Say in
  the pull request what was narrowed and why. This does not cover a check that
  guards secrets, signing keys, permissions, the agents' own safety rules (the
  command-refusal list, hooks, `.claude/settings.json`), or anything this file
  or the security docs say must not be loosened or weakened (a hard rule or a
  fail-safe in `docs/SECURITY-AI.md`). Nor does it cover turning a check off
  or adding an exception or allow-list entry: those still go to the owner.
- **Waiting for the next scheduled run.** When the fix for a failing
  scheduled or nightly run has merged and only the next scheduled run can
  show it works, leave the issue open for that run. Do not ask the owner to
  run the workflow by hand or to approve the wait. When the run passes,
  close the issue with a link to the green run, unless the workflow already
  closed it. If the run fails again, keep working the same issue.
- **Version bump for a scheduled release.** When user-facing fixes have merged
  since the last release and CI on the default branch is green, get the
  version-bump pull request opened before the monthly release run and let it
  merge like any other pull request. The release then publishes on its own only
  when the repository variable `AUTO_RELEASE_ENABLED` is `true` (a repository
  setting, so turning it on is the owner's decision) and the month has
  component changes; otherwise the release waits for the owner to start it.
  The version is picked by `scripts/next_version.py`, the rule the `prepare`
  run of the release workflow also uses: open the pull request with it as
  `docs/ai-ops-runbook.md` ("A version-bump pull request without prepare")
  describes. A pre-release version, a version the
  `prepare` rule would not pick, a breaking change, or anything about
  licensing still goes to the owner.

Always ask the owner first for:

- signing keys, and anything that reads, moves or rotates a secret;
- a new permission, token scope, secret or repository setting;
- turning a check off, loosening it (except "Narrowing a check so a fix can
  land" above), or adding an exception or allow-list entry to one;
- upstream syncs or updates that are a major release or marked breaking
  (`!`), except a major update another repository already runs (see
  "Routine updates");
- publishing a release outside the monthly schedule, and anything about
  licensing.
