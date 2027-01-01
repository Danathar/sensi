# Quality signals

Where the evidence about this integration's health lives, what each signal
actually proves, and — more importantly — what it does not.

## The gates

Every pull request runs seven checks. Six are required; the last row is
advisory and does not block a merge.

| Check | Workflow | Proves | Does not prove |
| --- | --- | --- | --- |
| `pytest (Python 3.14)` | `ci.yml` | the suite passes on the pinned Home Assistant | anything about real hardware |
| `line coverage >= threshold` | `coverage-gate.yml` | ≥93% of `custom_components/sensi` lines and branches, combined, execute | that the executed lines are *asserted* on |
| `ruff` | `validate.yml` | lint and format are clean | correctness |
| `hassfest` | `validate.yml` | the manifest, strings and translations satisfy Home Assistant core | runtime behaviour |
| `HACS` | `validate.yml` | repository metadata is installable through HACS | anything about the code |
| `manifest requirements match` | `validate.yml` | `manifest.json` and `requirements_component.txt` agree | that the pinned version works |
| `mutation (changed lines)` | `ci.yml` | a test fails on each small edit of a changed Python line, or a reviewer has listed the edit as harmless | anything about the lines the pull request left alone |

The coverage row cannot see a line that runs but is never asserted on, and
that gap let small edits to the command gate hook pass every test (#655).
`scripts/mutate_changed.py` closes it for the lines a pull request changes
under `custom_components/sensi/`, `scripts/` and `.claude/hooks/`. It makes one
small edit at a time to a changed line - a comparison negated, `and` swapped
with `or`, an integer moved by one, `return x` turned into `return None`, one
string dropped from a set or list of them - and
runs the tests that load the file. An edit every test still passes with fails
the job unless `tests/mutation-equivalents.txt` lists it with a reviewer's
reason. It is advisory until that list has been seeded from its first runs.

Because it is advisory, a pull request can merge before it has a result, or
with a failed one. If it fails or is cancelled on a pull request that has
merged, `.github/workflows/auto-issues.yml` opens a tracking issue, and
comments on that issue for each later one, whether the result or the merge came
first. A result on a pull request that is still open opens nothing.

## Coverage

```bash
pytest --cov=custom_components.sensi --cov-report=term-missing
```

The gate is 93%, set in `MIN_COVERAGE` in `.github/workflows/coverage-gate.yml`,
and the measured number is written to the job summary of every run. What is
measured is defined by `.coveragerc`, which is committed so a local run and a CI
run are the same measurement.

Two tiers feed it:

- **`tests/`** — one module per source module, hermetic, fast. Covers parsing,
  capabilities, entity behaviour, and the config flow.
- **`tests/e2e/`** — the whole integration against `FakeSensiBackend`, a
  scripted stand-in for the Sensi socket.io server. This is the only tier that
  reaches the connect handshake, the emit loop, the reconnect path, and the
  coordinator refresh.

The e2e tier exists because those paths are exactly what unit tests are worst at.
Before it, `client.py` — the module with the most runtime risk — sat at 52% line
coverage while the repository read 85%.

| | before `tests/e2e/` | after it landed |
| --- | --- | --- |
| `client.py` | 52% | **100%** |
| repository total | 85% | 98% |

Those are the numbers that tier moved, not today's. The live figure is the
**Unit coverage** badge, which the *Trend* section below explains.

**What the number does not mean.** Coverage counts executed lines and branches, not
asserted behaviour. A test that calls a function and asserts nothing raises
coverage and protects nothing. When raising coverage, target by risk — see
`.claude/commands/cover.md` — and never lower the threshold to make a change
pass.

## What is deliberately not covered

Stating these plainly is part of the signal.

- **Real hardware.** There is no thermostat in CI and cannot be. Anything whose
  correctness depends on how a physical unit responds is unverified until a
  human exercises it; the pull request template asks for that explicitly.
- **The protocol itself.** `rt.sensiapi.io` is reverse engineered and
  undocumented. The fixtures under `tests/` are captured payloads, so the suite
  proves the code handles *what Sensi sent on the day it was captured*. A
  protocol change is invisible to CI until a user reports it — which is why the
  parsing layer degrades rather than raising.
- **Upgrade paths.** The one config entry migration, to minor version 2 (it
  removes the credential copies older versions left in `entry.data`), is
  covered in `tests/test_init.py`. Nothing in CI installs one release and then
  upgrades to the next, so an upgrade as a whole is not.
- **Performance.** No benchmarks; the integration polls every 30 seconds and
  that has never been the constraint.

## Nightly

`.github/workflows/nightly.yml` runs the four commands *Reproducing all of it
locally* lists below — lint, format, the requirements-sync check and the suite —
once a day, and separately runs the suite against the **newest test harness**
rather than the pinned one. The harness pins one Home Assistant release and can
trail the newest by months, so that leg also imports every module under the
**latest** Home Assistant in a venv of its own. The import check runs no tests. Home Assistant ships monthly and deprecates
aggressively; that second leg is how an upcoming break arrives as a nightly
notice instead of as a user's broken installation. It is informational and
never gates a pull request. Because it is allowed to fail, the run stays green
when it does, so a failure opens an issue of its own, separate from the pinned
leg's, and that issue closes itself when the leg passes again.

It is not the whole gate. `hassfest` and `HACS` need a Home Assistant action
and are not in it, and the nightly coverage run measures without enforcing the
threshold — that measurement is what feeds the tuner below.

A failure of the *pinned* leg means something broke without a code change — a
transitive dependency, a yanked release. It opens a single issue that later runs
reuse and that closes itself when the run goes green again.

A leg that does not finish counts too. One stopped by its time limit, or by
hand, ends cancelled: on a scheduled run it is reported, and it never closes an
open issue.

The same job runs `scripts/auto_qa_tuner.py`, which reads the measured coverage
against the policy in `.github/auto-qa-tuning.json` and reports whether the
threshold could be raised. It only ever proposes: a gate that raises itself
fails on a change nobody connected to it, and the person who has to understand
that failure was not in the loop when it moved.

## Trend

Every push to `master` publishes the measured number to the `coverage-data`
branch, which holds two files and no code:

| File | What it is |
| --- | --- |
| [`coverage-unit.json`](https://github.com/Danathar/sensi/blob/coverage-data/coverage-unit.json) | the shields.io payload behind the **Unit coverage** badge |
| [`coverage-trend.csv`](https://raw.githubusercontent.com/Danathar/sensi/coverage-data/coverage-trend.csv) | one row per push — `date,sha,percent` |

The badge is the snapshot; the CSV is the history, which the per-run artifact
cannot be because it expires with the run. `scripts/coverage_badge.py` writes
both, and the `publish` job in `coverage-gate.yml` pushes them. It runs on push
to `master` only and depends on the gate having passed, so a pull request
cannot move the published number and a failed run cannot overwrite a good
number with a bad one.

The badge is not the gate. Its colour uses the same `MIN_COVERAGE`, so it goes
yellow at exactly the point the gate would fail, but the committed floor in
`coverage-gate.yml` is still what actually blocks a merge — a ratchet, not a
graph. Raise it when the suite genuinely improves.

Because publishing only happens on a green master run, a red **Coverage gate**
badge next to a healthy-looking **Unit coverage** number means the number is
stale, not that coverage is fine. That is why both badges are there.

Change acceptance is tracked separately in [`docs/metrics/`](metrics/README.md).

## Reproducing all of it locally

```bash
ruff format --check .
ruff check .
python3 scripts/check_requirements_sync.py
pytest --cov=custom_components.sensi --cov-report=term-missing
```

`hassfest` and HACS validation cannot be run locally; they need the workflow.
