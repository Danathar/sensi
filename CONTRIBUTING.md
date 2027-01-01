# Contributing

> Working on this repository with a coding assistant? [AGENTS.md](AGENTS.md) is
> the machine-readable version of this guide, and is what `CLAUDE.md`,
> `.github/copilot-instructions.md` and `.cursor/rules/` all point at.

This is a [Home Assistant](https://www.home-assistant.io/) custom integration for
[Sensi](https://sensi.emerson.com/en-us) thermostats. It talks to the same
socket.io endpoint the Sensi mobile app uses, which was reverse engineered - so
the protocol is undocumented and can change without warning. That shapes most of
the conventions below.

## Getting set up

The repository ships a devcontainer (`.devcontainer/`) built on
`ghcr.io/iprak/custom-integration-image`, which is the quickest path: open the
folder in VS Code, reopen in the container, and everything is installed.

To work outside the container:

```bash
python3 -m venv .venv           # Home Assistant requires Python >= 3.14.2
source .venv/bin/activate
pip install -r requirements_test.txt
```

`requirements_test.txt` pins `pytest-homeassistant-custom-component`, which in
turn pins the Home Assistant release the suite runs against. That pin is what
decides the minimum Python version - bump it deliberately, in its own commit,
not as a side effect of another change.

## Running the checks

```bash
pytest                                    # the whole suite
pytest tests/e2e                          # just the end-to-end tests
pytest --cov=custom_components.sensi --cov-report=term-missing

ruff check .                              # lint
ruff format .                             # format

python3 scripts/check_requirements_sync.py  # manifest vs requirements_component.txt
```

CI runs the same things:

| Workflow | What it enforces |
| --- | --- |
| `.github/workflows/ci.yml` | the pytest suite, plus an advisory mutation check of the Python lines a pull request changes |
| `.github/workflows/coverage-gate.yml` | line coverage stays at or above the threshold |
| `.github/workflows/validate.yml` | `ruff`, hassfest, HACS, and requirements sync |
| `.github/workflows/labeler.yml` | applies path, risk-tier and size labels |
| `.github/workflows/nightly.yml` | `ruff`, requirements sync and the pytest suite nightly against the pinned Home Assistant (not hassfest, HACS or the coverage floor), plus, as advance warning, the suite alone against the newest test harness and an import of every module under the *latest* Home Assistant |

Every `uses:` in these workflows names a commit SHA rather than a tag, so a
weekly Renovate pull request bumping those SHAs (with their `# vX.Y.Z`
comments) is expected, legitimate churn — see
[`renovate.json`](renovate.json) for how.

## Layout

```
custom_components/sensi/
  auth.py          token refresh and credential storage
  client.py        the socket.io client - connection, event queue, setters
  coordinator.py   DataUpdateCoordinator wrapper around the client
  data.py          SensiDevice / State - parsing of raw payloads
  capabilities.py  what a given thermostat model supports
  entity.py        shared base entity
  climate.py binary_sensor.py number.py sensor.py switch.py   platforms
tests/             unit tests, one module per source module
tests/e2e/         end-to-end tests against a scripted fake socket.io backend
```

## Conventions

**Follow Home Assistant core style.** Docstrings on every module, class, and
function; `async` everywhere in the entity and client layers; no blocking I/O on
the event loop. `ruff.toml` encodes the parts of this that are mechanical.

**Never log or commit credentials.** `utils.py` has `redact_token` and
`redact_identifier` helpers - use them. Access tokens, refresh tokens, and
`icd_id` values from a real account do not belong in log samples, test
fixtures, or commit messages.

**Sample payloads live in `tests/`.** `sample.json` and
`sample_with_humidification.json` are captured (and scrubbed) responses. When a
change is driven by a payload the current fixtures do not cover, add a fixture
rather than hand-building a dict in the test.

**Parsing is defensive by default.** Fields the app sends today may be absent
tomorrow. `data.py` and `capabilities.py` use `.get()` with sensible defaults and
the `to_bool` / `to_int` / `to_float` helpers in `utils.py`. Prefer degrading to
"unknown" over raising.

**Keep `manifest.json` and `requirements_component.txt` in sync.** CI fails if
they drift; `scripts/check_requirements_sync.py` is the check.

## Tests

Every source module has a matching `tests/test_<module>.py`. New behaviour needs
a test, and a bug fix needs a test that fails before the fix.

`tests/e2e/` is different in kind: it patches `socketio.AsyncClient` with a
scripted fake backend and drives the integration the way Home Assistant does -
config flow, entry setup, entity states, service calls, coordinator refresh. Use
it when the thing you want to prove spans more than one module. See
`tests/e2e/conftest.py` for the fake backend and how to script responses.

Coverage is gated in CI. The threshold lives in `.github/workflows/coverage-gate.yml`;
raise it when the suite improves, and do not lower it to make a PR pass.

## Commits and pull requests

Commit subjects use [Conventional Commits](https://www.conventionalcommits.org/)
(`fix:`, `feat:`, `ci:`, `docs:`, `test:`, `refactor:`). The prefix no longer
selects a version number - see [Releases](#releases) - but release notes are
generated from the merged pull requests, so it decides how the change reads to
a user. `feat:` and `fix:` are the two that describe something they can
observe; everything else is maintenance.

Fill in the pull request template. The two sections reviewers rely on most are
*How it was verified* and *Risk*: say whether you exercised the change against a
real thermostat, and say plainly if it touches the config flow, stored
credentials, or entity unique IDs, since those break existing installs.

## Releases

This fork publishes **CalVer**: `YYYY.M.PATCH`, no `v` prefix - `2026.9.0`,
`2026.9.1`, `2026.10.0`. Pre-releases add a `b1` or `rc1` suffix.

It deliberately does not continue upstream's `v2.x` semver line. Upstream keeps
releasing from a different tree, and a shared numbering would mean two
different releases called `v2.1.7`; "I'm on 2.1.7" would stop identifying which
code someone is running. A year-based line cannot collide, the differing tag
shape (`2026.9.0` against upstream's `v2.1.6`) makes the two obvious at a
glance, and Home Assistant itself uses CalVer. Because `2026.x` compares as
newer than `2.1.x`, an existing install upgrades cleanly rather than stranding.

The version lives in `custom_components/sensi/manifest.json`, and it changes
the way everything else here changes: in a pull request, reviewed, and merged
under the repository ruleset. The `Release` workflow never writes to `master`.
It tags a commit that is already there and publishes it, so the number that
ships is one that passed CI and review rather than one a workflow run invented
and pushed past the rules.

That makes a release two steps:

1. **Propose the number.** Run the `Release` workflow with **prepare** ticked.
   It derives the version from the date - this month's `.0` if there has not
   been one yet, otherwise the next patch - or takes the one you type, sets the
   manifest to it on a `release/<version>` branch, and opens a pull request.
   Nothing is tagged. Two GitHub limits decide what happens next:
   - If "Allow GitHub Actions to create and approve pull requests" is off
     (Settings, Actions, General), the workflow cannot open the pull request.
     It pushes the branch, warns, and puts a link in the run summary. Open the
     pull request from that link yourself.
   - A pull request the workflow opens itself starts no checks, because GitHub
     does not start workflows from the workflow token's events. The ruleset
     needs those checks, so close and reopen the pull request to start them.

   Re-running **prepare** for the same version replaces the `release/<version>`
   branch and reuses a pull request that is already open.

   The hive may open the same pull request without **prepare**, under the
   AGENTS.md standing decision "Version bump for a scheduled release".
   **prepare** picks the number with `scripts/next_version.py`, and the hive
   runs that script too: `python3 scripts/next_version.py --write` sets the
   next version in the manifest and prints it. The pull request comes from
   `release/<version>`, is titled `chore(release): <version>`, and is reviewed
   and merged like any other.
   The version-bump pull request also adds
   `docs/release-notes/<version>.md`, the hand-written notes that go above the
   generated list: what to know before upgrading, and a line starting
   `**Checked on a real thermostat:**`. That line says `not recorded` unless a
   person says what they checked. **prepare** does not write the file, so add
   it to the `release/<version>` branch yourself; re-running **prepare**
   replaces the branch, so add it again after that. A version without a file is
   published with the generated list alone.
2. **Release it.** Once that pull request is merged, run the workflow again
   without **prepare**, or wait for the monthly run. It reads the version off
   the merged manifest, tags that commit, and publishes with the version's
   notes file above the list generated from the merged pull requests.

Passing an explicit **version** to a release run is a confirmation, not an
instruction: it has to be the number the manifest already carries, and the run
stops if it is not. If the tag already exists, the manifest was never bumped -
step 1 is the missing piece.

Releases happen **monthly, on the 1st**, and by hand at any time.

Three things have to be true before a scheduled run publishes anything:

| Guard | Why |
| --- | --- |
| The repository variable `AUTO_RELEASE_ENABLED` is `true` | Merging the workflow must not, by itself, start publishing to everyone on HACS. Someone decides that. A manual run ignores this - a person is already in the loop. |
| Something under `custom_components/sensi` changed since the last release | About half the commits here are CI and docs. Releasing a month of those trains people to ignore the update prompt, which is the thing that has to keep working when a release does matter. Override with **force**. |
| Every check on the commit is green | An automatic release ships to everyone without a person looking first. The least it can do is refuse when master is not green. |

Then, as for a manual run, it validates before writing anything - the CalVer
shape, that the tag is free, that the number is newer than the latest stable
tag, that the manifest on the commit agrees with it, and that a `b1`/`rc1`
suffix agrees with the pre-release checkbox - and only then tags and publishes.
**dry_run** validates and stops.

Do not tag by hand: the manifest version and the tag have to move together, and
the workflow is what guarantees that.

Workflow inputs reach the shell through `env:`, never by `${{ }}` interpolation
into a `run:` body. Interpolation happens before bash parses the script, so a
crafted input would become part of the program rather than data for it - and
both jobs can write to this repository. `tests/test_release_workflow.py`
enforces it for every step in the file.

The attached `sensi.zip` is for people installing by hand. HACS does not use
it - that would need `zip_release` and `filename` in `hacs.json`, both
deliberately unset - so HACS installs `custom_components/sensi/` from the tag
and there is one fewer thing to get wrong.

### Syncing with upstream

Land an upstream sync as a **single merge commit** titled
`chore(upstream): sync iprak/sensi vX.Y.Z`. Release notes are generated from
merged pull requests, so a sync that arrives as thirty individual commits lists
iprak's work as though it were this fork's. One merge, one line, credit where
it belongs.

## Further reading

- [`docs/review-rubric.md`](docs/review-rubric.md) — what a review checks, in
  priority order, and what it should not spend itself on
- [`docs/quality.md`](docs/quality.md) — what each CI gate proves, and what is
  deliberately not covered
- [`docs/metrics/`](docs/metrics/README.md) — change acceptance, and how to read it
  honestly on a single-maintainer repository
- [`docs/risk-tiers.md`](docs/risk-tiers.md) — what the automatic `tier/*` label
  on your pull request means, and what each tier asks of you
- [`docs/SECURITY-AI.md`](docs/SECURITY-AI.md) — what automated agents are
  permitted to do here, and the two switches that gate the AI-fix workflow

## Reporting a problem

Open an issue with the Home Assistant version, the integration version from
`manifest.json`, your thermostat model, and the relevant `custom_components.sensi`
log lines at debug level:

```yaml
logger:
  default: warning
  logs:
    custom_components.sensi: debug
```

Scrub tokens and `icd_id` values before pasting.
