[![CI](https://github.com/Danathar/sensi/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/Danathar/sensi/actions/workflows/ci.yml)
[![Validate](https://github.com/Danathar/sensi/actions/workflows/validate.yml/badge.svg?branch=master)](https://github.com/Danathar/sensi/actions/workflows/validate.yml)
[![Coverage gate](https://github.com/Danathar/sensi/actions/workflows/coverage-gate.yml/badge.svg?branch=master)](https://github.com/Danathar/sensi/actions/workflows/coverage-gate.yml)
[![Nightly compliance](https://github.com/Danathar/sensi/actions/workflows/nightly.yml/badge.svg?branch=master)](https://github.com/Danathar/sensi/actions/workflows/nightly.yml)
[![Unit coverage](https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2FDanathar%2Fsensi%2Fcoverage-data%2Fcoverage-unit.json)](docs/quality.md#coverage)
[![Ask DeepWiki](https://img.shields.io/badge/Ask-DeepWiki-1f6feb)](https://deepwiki.com/Danathar/sensi)
[![Maintenance assisted by Hivecommons Hive](https://img.shields.io/badge/maintenance%20assisted%20by-Hivecommons%20Hive-1f6feb)](https://github.com/hivecommons/hive)
[![ACMM L6 Autonomous](https://img.shields.io/badge/ACMM-L6%20Autonomous-2da44e)](#maintained-with-hive-acmm-l6)
[![AI assisted](https://img.shields.io/badge/AI-assisted-d29922)](#about-this-project)
[![License: GPL-3.0](https://img.shields.io/badge/license-GPL--3.0-blue)](LICENSE)

# Sensi thermostat for Home Assistant

A Home Assistant custom integration for Sensi smart thermostats. It reads temperature, humidity and thermostat state, and lets you control operating mode, setpoints, fan and the thermostat's own configuration switches from Home Assistant.

There is no public Sensi API. The integration talks to the same backend the mobile app does. Emerson can change that backend at any time, so treat this as something that can break without warning.

> [!NOTE]
> **This is a fork of [`iprak/sensi`](https://github.com/iprak/sensi).** See [About this fork](#about-this-fork) for what differs, [Maintained with Hive (ACMM L6)](#maintained-with-hive-acmm-l6) for the agent fleet that reviews it, and [Thanks](#thanks) for credit where it belongs.

## Project status

**Beta.** The integration is in daily use and covers the features listed under [What you get](#what-you-get), but it has had few releases so far and has not yet been run long enough, or on enough installs, to call stable.

What beta means here:

- **It drives a real thermostat.** Mode, setpoint and fan changes reach your HVAC equipment. Watch it for a while after installing or upgrading before leaving heating or cooling to it unattended.
- **CI never talks to a real device.** Every pull request runs the unit suite, a coverage floor, and an end-to-end tier that starts Home Assistant against a scripted stand-in for the Sensi backend. Nothing in CI reaches `rt.sensiapi.io` or a physical thermostat.
- **The backend is not under anyone's control here.** There is no public Sensi API, so a backend change can break the integration at any status level. Stable will describe this integration's own behaviour, not a promise about Emerson's service.
- **Known gaps** are listed under [Limitations](#limitations).

It moves to stable when all of these hold:

- [ ] Three consecutive releases, spanning at least three months, with no reported regression in thermostat control: mode, setpoint, fan, or the configuration switches.
- [ ] Each of those releases was checked against a real thermostat before it was tagged, and the release notes say what was checked.
- [ ] Upgrading in place from an `iprak/sensi` install, as described in [Coming from `iprak/sensi`](#coming-from-ipraksensi), has been confirmed on a real Home Assistant instance.
- [ ] No open bug report describes the integration sending the thermostat a mode or setpoint the user did not ask for.
- [ ] The CI suite, coverage gate, and nightly run against the latest Home Assistant release are green on `master`.

## Requirements

- A Sensi thermostat already set up in the Sensi mobile app (the app account is what this authenticates against).
- Home Assistant **2026.9.1 or newer** with `custom_components` support — the integration is installed there, not from the built-in integration list. 2026.9.1 is the release the test suite runs against, so it is the oldest one the integration is tested on (and it runs on Python 3.14, which this integration requires); HACS enforces the floor, a manual install does not.
- A **refresh token** obtained by hand. Sensi app v8.6.3+ put reCaptcha in front of login, which cannot be replicated programmatically, so username/password sign-in is not an option. See [Getting a refresh token](#getting-a-refresh-token).

## Installation

### HACS

This fork is not in the default HACS listing, so add it as a custom repository:

1. In HACS, open the ⋮ menu → **Custom repositories**.
2. Add `https://github.com/Danathar/sensi` with type **Integration**.
3. Download **Sensi** from HACS, then restart Home Assistant.

Already running upstream's Sensi from HACS? [Coming from `iprak/sensi`](#coming-from-ipraksensi) says how to switch without setting the integration up again. If you want the upstream version instead, install [HACS](https://hacs.xyz/) and search for Sensi normally.

### Manual

Copy `custom_components/sensi/` into `<config directory>/custom_components/sensi/` and restart Home Assistant.

## Setup

### Getting a refresh token

Follow upstream's walkthrough, which has the DevTools steps and a screenshot: **[Refresh Token](https://github.com/iprak/sensi#refresh-token)**. Repeat it whenever you change your Sensi password.

> [!WARNING]
> A refresh token is a **bearer credential for your Sensi account** and is long-lived. Treat it like a password: do not paste it into issues, screenshots, or logs. If you have run an older build of this integration with debug logging on, your `home-assistant.log` may contain the token — see [Security](#security).

### Adding the integration

Use **Add Integration** on the Integrations page of your Home Assistant instance, pick **Sensi**, and paste the refresh token.

<img width="517" alt="Add integration dialog" src="https://github.com/user-attachments/assets/0a496b08-fe08-4dd6-8764-ecc4d7b692c1" />

You should end up with one device per thermostat and its related entities.

<img width="378" alt="Device page" src="https://github.com/user-attachments/assets/0b8bd8a9-7c6d-4569-b3ef-cf08c828cfca" />
<img width="376" alt="Entity list" src="https://github.com/user-attachments/assets/d45e65c3-7595-4063-a689-7e6f9f280499" />

More than one Sensi account can be set up. To add another, use **Add Integration** again, pick **Sensi**, and paste a refresh token for that account. Each account gets its own config entry and its own devices, and adding an account that is already set up is refused. Each account's tokens are kept in its own record in Home Assistant's store for this integration (`.storage/sensi`), and never in the config entry. The config entry itself holds no credentials. Older versions kept a copy of the refresh token in it, and upstream v1.0 to v1.2 kept your Sensi login and password there; both are removed the first time this version starts.

A thermostat shared between two of the accounts you set up (shared with another Sensi user in the Sensi app) appears once, under the account that had it first. The other account leaves it out and logs at INFO level which config entry provides it. This stays the same across restarts and reloads. The thermostat's **Fan** switch setting goes with it when the other account takes over. If you remove or disable the account that has the thermostat, the other account takes it over the next time it is reloaded (or Home Assistant restarts). The same happens if that account loses access to the thermostat: reload it first, then reload the other one. An account that is enabled but fails to set up (an expired token, for example) still keeps the thermostat, so fix, disable or remove it.

If you added the second account with an earlier version, it may still list its own copy of the shared thermostat, with unavailable entities. Home Assistant does not offer to delete that device on its own. To clear it, remove that second account's config entry and add the account again with a refresh token. Removing the entry also removes the devices of any other thermostats that only that account provides, until you add it back, so check the names, areas and automations that use them afterwards.

## What you get

Data refreshes every 30 seconds.

### Climate entity

| | |
| --- | --- |
| **Operating modes** | `Auto`, `Heat`, `Cool`, `Off` — which of these appear depends on the thermostat's own configuration |
| **Setpoints** | `Heat` and `Cool` use a single target temperature; `Auto` uses separate heat and cool setpoints |
| **Fan modes** | `Auto`, `On`, `Circulate` (runs at the duty cycle set on the thermostat, 10% if none is set), `Smart` (the thermostat's own mode, which the Sensi app can set). Circulate and Smart depend on the thermostat |
| **Humidity** | Target humidity, when the thermostat has humidification enabled |

### Sensors and controls

**Enabled by default:** Temperature, Humidity, Online.

**Disabled by default** (enable them per-entity if you want them): Active Savings Event, Battery, Min/Max setpoints, Fan speed, WiFi quality.

**Configuration entities**, all of which vary by thermostat model: Auxiliary Heating, Circulating Fan, Circulating Fan Duty Cycle, Continuous Backlight, Display Humidity, Display Time, Fan, Humidification, Keypad Lockout, and Temperature/Humidity offsets.

### Notes on specific entities

**Auxiliary heating** is a switch under device configuration, not a climate attribute. Home Assistant labels the resulting action as `Heating`.

**Battery** is an estimate. The thermostat reports only the voltage of its two AA cells, kept as the `battery_voltage` attribute, and the percentage follows an approximated alkaline discharge curve: 3.0 V or more reads 100%, 2.6 V about 70%, 2.4 V about 40%, and 2.0 V or less 0%.

**Circulating fan** — on thermostats that support it, the `Circulating Fan` switch turns circulation on and off, and the `Circulating Fan Duty Cycle` number sets how much of each hour the fan runs, as a percentage. The number's range and step are the thermostat's own (typically 10–100% in steps of 5), and it is unavailable while the switch is off. The switch is the same setting the climate entity's `Circulate` fan mode toggles, so the two stay in step.

**Humidification** is only available on thermostats where it was enabled during physical setup. Sensi works in 5% increments and values are rounded to the nearest step. When it is active the climate entity gains `min_humidity`, `max_humidity` and `humidity` (target), next to the `current_humidity` it shows for every thermostat that reports humidity. The default Home Assistant card exposes the humidity level only, and **dehumidification is not supported**.

**Offsets** — the Temperature and Humidity offset number entities shift the values the thermostat displays. Their bounds come from the thermostat's own reported capabilities.

**Active Savings Event** is a diagnostic sensor for the [Active Savings Event status](https://sensi.copeland.com/en-us/support/active-savings-event). If you have opted in with your energy provider, that provider can make temporary adjustments during peak demand to reduce strain on the grid.

Its values are `Opt-out`, `Upcoming`, `Current`, `None`, `Unknown`, with the event start and end times as extra attributes. It mirrors the mobile app, where the visual notification appears `pre_duration + pre_gap + notification_time` minutes before the event — observed in practice as 120 + 0 + 5 minutes. Two caveats: the default climate card has no way to show this status, and the event does not lock down temperature control.

### Attributes

Sample attributes on the climate entity — some are supplied by Home Assistant itself rather than by this integration:

```yaml
hvac_modes: off, heat, cool, auto
min_temp: 50
max_temp: 73
target_temp_step: 1
fan_modes: auto, on, Circulate
current_temperature: 69
temperature: 69
current_humidity: 51
fan_mode: Circulate
hvac_action: heating
circulating_fan: true
circulating_fan_duty_cycle: 10
hvac_heat_stage: 100
hvac_cool_stage: 0
hvac_aux_stage: 100
power_status: c_wire
attribution: Data provided by Sensi
friendly_name: Living Room
supported_features: 397
min_humidity: 5
max_humidity: 50
humidity: 5
```

On multi-stage systems (2-stage heat pumps, multi-stage auxiliary heat), `hvac_*_stage` carries the raw demand percentage: **50** means stage 1 of a 2-stage system is active, **100** means stage 2 — or a single-stage system — is active.

`power_status` reports how the thermostat itself is powered: `c_wire` when a C-wire supplies continuous power, `battery` when it is running on batteries, or an empty string when the thermostat has not reported it.

**Deprecated:** `circulating_fan` and `circulating_fan_duty_cycle` are the same data the `Circulating Fan` switch and `Circulating Fan Duty Cycle` number now expose. Upstream removed the two attributes in v2.2.0; this fork keeps them for now so existing automations keep working, but they will go in a later release. Read the entities instead.

## Limitations

- **Simultaneous logins.** Using the mobile app and the integration at the same time usually works, but property changes occasionally fail to apply — likely a Sensi backend issue, or the thermostat briefly dropping offline.
- **Stale online status.** Incoming device data keeps reporting a thermostat as `online` for roughly 10 minutes after it loses WiFi. What happens to operations during that window is not known.
- **Temperature unit.** The unit shown comes from Home Assistant's `unit_system` setting, not from the thermostat. Make sure the two agree ([upstream issue #113](https://github.com/iprak/sensi/issues/113)).
- **Changing mode and setpoint in one call.** `climate.set_temperature` with `hvac_mode` works when the new setpoint is inside the *current* mode's range. For a setpoint outside that range, or a low/high range when switching to Auto, call `climate.set_hvac_mode` first and then `climate.set_temperature`. Home Assistant checks the values against the current mode before the integration sees them.
- **A dropped setpoint is sent again, once.** The backend can accept a temperature change that the thermostat then loses. For 10 minutes after the integration sets a temperature, if two refreshes at least 20 seconds apart report the old value, it sends the new one again and logs a warning; if the old value is reported that way again, it logs another warning and stops. It cannot tell a lost change from someone putting the old value back at the thermostat or in the Sensi app, so a change like that made in this window is overridden once. A third value, a change of operating mode (including off) or a Home Assistant restart ends the watch.
- No public API, so any of this can break when Emerson changes their backend.

## About this fork

Upstream is [`iprak/sensi`](https://github.com/iprak/sensi); this fork tracks it and adds:

- **CI that runs on every pull request** — the pytest suite, a coverage floor, `ruff`, [hassfest](https://developers.home-assistant.io/blog/2020/04/16/hassfest/), HACS validation, requirements sync, and a nightly run against the latest Home Assistant release as advance warning.
- **An end-to-end test tier** covering setup, connection lifecycle and control, on top of the existing unit tests, plus contributor and agent documentation ([CONTRIBUTING.md](CONTRIBUTING.md), [AGENTS.md](AGENTS.md), [docs/](docs/)).
- **Correctness and lifecycle fixes** found by a full-component scan: swapped humidity capability defaults that produced `min_humidity > max_humidity`; a device class passed where a state class belongs on the WiFi sensor, which silently kept it out of long-term statistics; leaked socket.io clients on reconnect; an aux-heat switch that could not be turned off if Home Assistant started while the thermostat was already aux heating; reauth accepting a token for a different Sensi account; hardcoded Fahrenheit offset bounds applied to a Celsius scale; and several unhandled-value crashes.

Full detail is in the commit history.

**Version numbers do not line up with upstream's, on purpose.** This fork releases on CalVer — `2026.9.0`, tagged without a `v` — while upstream continues its `v2.x` semver line. Sharing the numbering would mean two different releases both called `v2.1.7`. Because `2026.x` compares as newer than `2.1.x`, upgrading from an upstream install works normally; [Coming from `iprak/sensi`](#coming-from-ipraksensi) has the steps. [CONTRIBUTING.md](CONTRIBUTING.md#releases) has the details.

## Coming from `iprak/sensi`

This section is for someone running upstream's Sensi integration today: what switching gets you, how to switch without setting the integration up again, and where this fork stands on HACS default listing.

### Why switch

Every fix in [About this fork](#about-this-fork) is user-visible on an upstream install. Three are worth naming because nothing on an upstream install tells you they are happening:

- **Reauth accepted a token for a different Sensi account** and silently repointed the integration at it. This fork refuses the token as `wrong_account` ([#35](https://github.com/Danathar/sensi/pull/35)).
- **The Auxiliary Heating switch could not be turned off** if Home Assistant started while the thermostat was already aux heating ([#35](https://github.com/Danathar/sensi/pull/35)).
- **Every reconnect could leave a socket.io client behind.** On a flaky link they accumulate, each still handling events ([#35](https://github.com/Danathar/sensi/pull/35)).

These fixes reach you only through this repository. They are not proposed upstream: this fork's changes are GPL-3.0 and upstream is MIT (see [License](#license)).

### How to switch

Nothing needs to be set up again. Both integrations use the domain `sensi` and the same entity unique IDs, so your config entry, device, entities and history carry over. That includes config entries created by upstream releases before v1.4.2, which keyed the entry differently ([#232](https://github.com/Danathar/sensi/pull/232)).

Whether your refresh token carries over depends on the upstream version. From upstream v2.2.4 or earlier it does: this fork takes over the record those versions kept in `.storage/sensi`. Upstream v2.3.0 moved the tokens into the config entry. This fork keeps them out of it, in its own record per account in `.storage/sensi`, and does not read upstream's copy, so after switching from v2.3.0 Home Assistant asks you to reauthenticate once with a new refresh token. Reauthenticating also clears the copy upstream left in the config entry.

Through HACS:

1. In HACS, open **Sensi** (the `iprak/sensi` one) and **Remove** it. This deletes `custom_components/sensi/` and nothing else; the integration's configuration lives in Home Assistant's own storage and stays. Do **not** remove the integration from **Settings → Devices & services** — that is what would delete it.
2. Add `https://github.com/Danathar/sensi` as a custom repository, type **Integration**, and download **Sensi** from it, as in [Installation](#hacs).
3. Restart Home Assistant.

Removing upstream's download first matters. HACS keeps its own record of what each repository has installed and has no check for two repositories that ship the same domain: if both are downloaded, whichever you update last overwrites the other's files, and upstream's next release is offered as an update that would overwrite this fork again.

By hand: replace the contents of `<config directory>/custom_components/sensi/` with this repository's `custom_components/sensi/` and restart Home Assistant. Do this only if upstream was installed by hand too; if it came from HACS, use the steps above, or HACS's record of the upstream download will keep offering updates over your copy.

After the restart, the integration's page under **Settings → Devices & services** shows version `2026.x`.

### Going back

This fork now stores credentials in a layout that upstream and this fork's earlier releases do not read, so what going back takes depends on the upstream version.

**Upstream v2.0.0 to v2.2.4, or an earlier release of this fork:** these keep one set of credentials for the whole integration. If you have added more than one Sensi account, first remove all but one under **Settings → Devices & services**, while this release is still installed. The entities of the removed accounts stop working.

For upstream v2.0.0 to v2.2.4, then reverse the steps: remove this fork's download in HACS, download that version of upstream's, restart. The remaining config entry and its entities carry over. Home Assistant asks you to reauthenticate; enter a new refresh token once.

For an earlier release of this fork, download that release in HACS and restart, then reauthenticate once with a new refresh token.

**Upstream v2.3.0:** reversing the steps is not enough. v2.3.0 cannot sign in while this fork's `.storage/sensi` is there, and reauthenticating does not help. Set the integration up again:

1. Remove the integration from **Settings → Devices & services**. If you have more than one Sensi account, remove every one of them.
2. In HACS, remove this fork's download and download upstream's.
3. Stop Home Assistant and delete `<config directory>/.storage/sensi`.
4. Start Home Assistant and add the integration again with a new refresh token, once for each account.

### HACS default listing

This fork is not in the HACS default list, and no submission to [hacs/default](https://github.com/hacs/default) is open. Only the repository owner can open one, so that is the maintainer's call. Two things weigh against it while upstream is maintained:

- **HACS installs by domain, and nothing stops two listings sharing one.** A second default-listed **Sensi** would sit next to upstream's in HACS search with nothing to say which is which, and downloading either would overwrite the other's files without warning. Adding a custom repository is a deliberate step, which is the right amount of friction for choosing a fork over the original.
- **This fork tracks upstream** ([CONTRIBUTING.md](CONTRIBUTING.md#syncing-with-upstream)). It is a set of fixes on top of the original, not a replacement for it, and a custom repository is what HACS provides for exactly that.

If that changes — upstream is archived, or a listing is submitted — this section changes with it.

## Security

Older builds wrote the full refresh token to the log when debug logging was enabled for this integration. If you have run one of those with debug logging on, **treat those logs as containing a live credential** — refresh tokens are long-lived and some do not expire for years. Rotate by changing your Sensi password and obtaining a new refresh token. Some later builds logged only its last four characters. Current builds log no part of the token, only whether one was there.

Found a vulnerability? Please do not open a public issue for it. Use [private vulnerability reporting](https://github.com/Danathar/sensi/security/advisories/new) instead. [docs/SECURITY-AI.md](docs/SECURITY-AI.md) covers the extra surface that agent-assisted maintenance adds — prompt injection through the payloads this integration parses, and what agents are and are not allowed to touch.

## Development

[CONTRIBUTING.md](CONTRIBUTING.md) is the full guide — setup, the checks, the layout of the component, and the conventions that come from talking to an undocumented backend. Working with a coding assistant? [AGENTS.md](AGENTS.md) is the same guidance written for one.

The short version:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements_test.txt
pytest                                      # the whole suite
ruff check . && ruff format .               # lint and format
python3 scripts/check_requirements_sync.py  # manifest vs requirements_component.txt
```

The repository also ships a devcontainer, which installs all of that for you; the site comes up on `localhost:9123` with the user `test`/`test`.

CI enforces the same checks on every pull request: the pytest suite (`ci.yml`), a line-coverage floor of 93% (`coverage-gate.yml`), and `ruff` + hassfest + HACS + requirements sync (`validate.yml`). A nightly run repeats `ruff`, requirements sync and the pytest suite against the pinned Home Assistant (not hassfest, HACS or the coverage floor), and runs the suite alone against the *latest* release as advance warning.

Further reading in [docs/](docs/): [quality.md](docs/quality.md), [metrics/](docs/metrics/README.md), [review-rubric.md](docs/review-rubric.md), [risk-tiers.md](docs/risk-tiers.md), and [SECURITY-AI.md](docs/SECURITY-AI.md) for how agent-assisted changes are handled.

## Breaking changes

### This fork

**Stored credentials are now kept per config entry.** `.storage/sensi` holds one record per config entry instead of a single record for the whole integration. Upgrading from an earlier release of this fork moves the record automatically. Going back to one asks you to reauthenticate with a new refresh token once. Going back to upstream depends on its version, and v2.3.0 needs the integration set up again: see [Going back](#going-back). Those earlier releases, and upstream before v2.3.0, keep one set of credentials for the whole integration, so remove all but one Sensi account before going back to one of them.

**WiFi strength is now WiFi quality, in %.** The `wifi_strength` diagnostic sensor reports the thermostat's `wifi_connection_quality`, a 0-100 value, but declared it as a `signal_strength` measurement in `dB`. Real signal strength is negative dBm, so the sensor was recording and charting a mislabelled quantity. It now reports a percentage with no device class, and is named *Wifi quality*.

Its entity ID and unique ID are unchanged, so there is nothing to re-add. The recorder cannot convert statistics compiled under the old unit and will warn once, as the 1.1.1 battery change did: `The unit of sensor.sensi_..._wifi_strength (%) cannot be converted to the unit of previously compiled statistics (dB)`. Clearing that sensor's long-term statistics under **Developer tools -> Statistics** silences it. The sensor is disabled by default, so most installs are not affected at all.

<details>
<summary>Upstream release history with breaking changes</summary>

### 2.0.0

Major rewrite:

- Internals moved from `websockets` to `python-socketio`.
- Thermostat temperature and settings now align with the Sensi app, for better reliability.
- Humidification support added.
- Separate heat and cool setpoints in auto mode.
- Names and IDs of configuration settings and sensors corrected.

### 1.3.0

Authentication switched to `refresh_token` instead of username/password.

### 1.2.0

Entity and unique IDs corrected. The previous entities appear as duplicates or disabled — remove them and reference the new ones. New entity IDs are based on the thermostat's name rather than its device ID.

### 1.1.1

Battery level is now computed from a formula rather than reported directly; the raw voltage remains available as an attribute. Expect a warning like `The unit of sensor.sensi_..._battery (%) cannot be converted to the unit of previously compiled statistics (V)`.

### 1.1.0

Entity IDs changed to support multiple thermostats on one account. Previous entities appear as duplicates or disabled — remove the integration and add it back.

</details>

## Thanks

This integration exists because of [**@iprak**](https://github.com/iprak), who wrote and maintains [`iprak/sensi`](https://github.com/iprak/sensi) — the reverse engineering, the entity model, and essentially all of the functionality documented above are their work. This fork is a small set of fixes on top of it.

It in turn builds on [**@w1ll1am23**](https://github.com/w1ll1am23)'s [`pysensi`](https://github.com/w1ll1am23/pysensi), which worked out how to talk to the Sensi backend in the first place.

If this integration is useful to you, please support the upstream author:

<a href="https://buymeacoffee.com/leolite1q" target="_blank"><img src="https://www.buymeacoffee.com/assets/img/custom_images/orange_img.png" height="32px" alt="Buy the upstream author a coffee"></a>

## Maintained with Hive (ACMM L6)

Maintenance here is assisted by [**Hive**](https://github.com/hivecommons/hive) — the agent-orchestration software from the [Hivecommons](https://github.com/hivecommons) project — which runs a fleet of AI agents against this repository at **ACMM level 6 (Autonomous)**. This section is here because a reader deserves to know that before they install something into their home, and because the arrangement is unusual enough to be worth explaining rather than hinting at with a badge.

### What that actually means

Hive runs specialised agents — quality, security, CI, docs, review — continuously rather than when someone remembers to look. Each has a *policy mode* set by the ACMM level; the [ACMM levels table](https://github.com/hivecommons/hive#acmm-levels) in the Hive README describes every level. This repository's Hive runs at **L6, Autonomous**, which lets agents open pull requests and merge them once checks pass and the hive's reviewer has read the diff; outreach pull requests and the owner's short list in [docs/risk-tiers.md](docs/risk-tiers.md) (permissions, rulesets, `CODEOWNERS`, signing keys, `LICENSE*`, loosened checks) stay with a person:

- All agents may **file issues** and **open pull requests**.
- Agent pull requests that are not outreach carry no level hold and **merge when the required checks pass and the reviewer has read the diff**, unless they touch the owner's short list, which the owner reviews and merges. Outreach pull requests get a **hold label** and do not merge until a person has reviewed them.
- A **reviewer** agent works through the open pull requests and comments on them, citing the file and line behind each point. Its review is the approval for routine changes; it never merges or closes anything, and outreach pull requests and the owner's short list still go to a person.
- An **architect** agent writes design proposals and structural pull requests, and a **strategist** agent coordinates the other agents' work. The telemetry and operations agents are included but paused.
- **A human reviews outreach pull requests** before they merge. Everything else reaches `master` through the same required checks and the `protect master` ruleset as a person's change, so a failing check stops it.

Hive is the *only* autonomous path into this repository. A second one used to exist — a repository-local workflow that ran Claude against a labelled issue — and it was removed rather than left switched off: two autonomous writers are two trust boundaries, and its authorisation ran through a label applied automatically by the issue-filing bot. [docs/SECURITY-AI.md](docs/SECURITY-AI.md) sets out what agents may and may not touch, why that path is gone, and the prompt-injection surface that comes with parsing an untrusted backend's payloads.

### Why it matters for this integration in particular

This is a fork of a reverse-engineered integration talking to an undocumented backend that Emerson can change without notice, maintained by one person in their spare time. Those are exactly the conditions under which projects rot quietly: the failure mode is not a dramatic break, it is a thermostat that stops reporting correctly six months from now while nobody is looking.

Continuous review pushes against that. The [nightly run](.github/workflows/nightly.yml) exercises the suite against the *latest* Home Assistant release as well as the pinned one, so a breaking core change shows up as a failed nightly rather than as your integration failing to load after an update.

### How it compounds

The point is not the volume of agent output — it is that each pass leaves the next one starting from a better position:

- **The gates ratchet.** Line coverage has a floor, currently 93%, enforced on every pull request. [`scripts/auto_qa_tuner.py`](scripts/auto_qa_tuner.py) *proposes* raising it when the suite genuinely improves, and deliberately never applies the change itself. The floor goes up as the tests get better and never quietly comes back down to let a change through.
- **Risk is classified, not guessed.** Every pull request gets a [risk tier](docs/risk-tiers.md) from the paths it touches, so a change to `auth.py` or `config_flow.py` — the files that decide whether an existing install still loads — is held to a different standard than a change to a doc.
- **Lessons are written down where the next pass will read them.** [`docs/reflections/`](docs/reflections/) holds what a piece of work taught about this codebase, and [AGENTS.md](AGENTS.md) is the standing brief. Agents and humans start from the same accumulated context instead of rediscovering the same constraint.
- **The measurement is of outcomes, not activity.** [`scripts/pr_metrics.py`](scripts/pr_metrics.py) tracks acceptance rate, time to merge and review rounds — [not lines written or PRs opened](docs/metrics/README.md). An agent that opens twenty pull requests of which three merge is worse than one that opens four of which four merge, and only that measurement tells them apart.

The concrete result so far: an end-to-end test tier built against a scripted stand-in for the Sensi server, which took `client.py` — the connection, reconnect and token-refresh paths, the highest-risk module in the component — from 52% line coverage to 100%, and the repository from 85% to 98%. [docs/quality.md](docs/quality.md) is honest about what those numbers do *not* prove.

Learn more: [Hive](https://github.com/hivecommons/hive) · [Hive Hub](https://hive.kubestellar.io) · [the full ACMM policy matrix](https://github.com/hivecommons/hive/blob/v4/src/docs/acmm-policy-matrix.md)

## About this project

> [!NOTE]
> Work on this fork is done with AI assistance and should be treated cautiously.
>
> This is a third-party integration. It is not an official Sensi, Emerson, or Copeland product, is not sanctioned by any of them, and is not an official Home Assistant integration. "Sensi" is a trademark of its owner and is used here only to say what this software talks to.
>
> It is provided as-is, with no promise that it is safe for your account, your data, your Home Assistant instance, or your HVAC equipment. Review changes before applying them and keep backups where appropriate. The maintainer is not responsible for account lockouts, credential exposure, equipment behavior, data loss, or other consequences of using this software.

## License

This fork is licensed under the [GNU General Public License v3.0](LICENSE).

It incorporates code from [`iprak/sensi`](https://github.com/iprak/sensi), Copyright (c) 2022 Indu Prakash, released under the MIT License. That code remains under MIT; its licence text and copyright notice are preserved in [LICENSE.MIT](LICENSE.MIT) as the MIT licence requires. The combined work - upstream code together with this fork's changes - is distributed under GPL-3.0.
