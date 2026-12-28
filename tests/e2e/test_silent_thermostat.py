"""End-to-end tests for one thermostat going silent while another still reports."""

import copy
from unittest.mock import patch

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.sensi.const import SENSI_DOMAIN
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant

from .conftest import FakeSensiBackend

SILENT_ID = "aa-bb-cc-dd-ee-ff-00-02"
STATE_TIMEOUT = "custom_components.sensi.client.PREPARE_DEVICES_TIMEOUT"


async def set_up_two_thermostats(
    hass: HomeAssistant, backend: FakeSensiBackend
) -> tuple[MockConfigEntry, dict]:
    """Set up an account with a second thermostat, and return its payload too."""
    upstairs = copy.deepcopy(next(iter(backend.devices.values())))
    upstairs["icd_id"] = SILENT_ID
    upstairs["registration"]["name"] = "Upstairs"
    backend.devices[SILENT_ID] = upstairs

    entry = MockConfigEntry(domain=SENSI_DOMAIN, data={}, unique_id="e2e_user")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry, upstairs


def entity_states(hass: HomeAssistant) -> tuple[str, str, str]:
    """Return the answering climate, the silent climate and its online sensor."""
    return (
        hass.states.get("climate.sensi_living_room").state,
        hass.states.get("climate.sensi_upstairs").state,
        hass.states.get("binary_sensor.sensi_upstairs_online").state,
    )


async def test_silent_thermostat_becomes_unavailable_and_recovers(
    hass: HomeAssistant,
    sensi_backend: FakeSensiBackend,
    stored_credentials: None,
    enable_custom_integrations: None,
) -> None:
    """Only the silent thermostat goes unavailable, on the second missed refresh."""
    entry, upstairs = await set_up_two_thermostats(hass, sensi_backend)

    del sensi_backend.devices[SILENT_ID]
    with patch(STATE_TIMEOUT, 0.2):
        await entry.runtime_data.async_refresh()
        assert entity_states(hass) == ("heat", "heat", "on")

        await entry.runtime_data.async_refresh()
        assert entity_states(hass) == ("heat", STATE_UNAVAILABLE, STATE_UNAVAILABLE)

        sensi_backend.devices[SILENT_ID] = upstairs
        await entry.runtime_data.async_refresh()
        assert entity_states(hass) == ("heat", "heat", "on")

        # The count started over: one more miss is tolerated again.
        del sensi_backend.devices[SILENT_ID]
        await entry.runtime_data.async_refresh()
        assert entity_states(hass) == ("heat", "heat", "on")

        await entry.runtime_data.async_refresh()
        assert entity_states(hass) == ("heat", STATE_UNAVAILABLE, STATE_UNAVAILABLE)

    await sensi_backend.shutdown()


async def test_refresh_nobody_answered_counts_as_a_miss(
    hass: HomeAssistant,
    sensi_backend: FakeSensiBackend,
    stored_credentials: None,
    enable_custom_integrations: None,
) -> None:
    """A thermostat silent through a failed refresh and the next one is stale."""
    entry, _ = await set_up_two_thermostats(hass, sensi_backend)

    with patch(STATE_TIMEOUT, 0.2):
        sensi_backend.withhold_state = True
        await entry.runtime_data.async_refresh()
        assert entity_states(hass) == ("heat", "heat", "on")

        sensi_backend.withhold_state = False
        del sensi_backend.devices[SILENT_ID]
        await entry.runtime_data.async_refresh()
        assert entity_states(hass) == ("heat", STATE_UNAVAILABLE, STATE_UNAVAILABLE)

    await sensi_backend.shutdown()


async def test_event_without_a_state_counts_as_a_miss(
    hass: HomeAssistant,
    sensi_backend: FakeSensiBackend,
    stored_credentials: None,
    enable_custom_integrations: None,
) -> None:
    """A thermostat the server lists without readings is as stale as a missing one."""
    entry, upstairs = await set_up_two_thermostats(hass, sensi_backend)

    # The first event after a connect usually has this shape: registration and
    # capabilities, no state. It says nothing about the current readings.
    sensi_backend.devices[SILENT_ID] = {
        key: value for key, value in upstairs.items() if key != "state"
    }
    with patch(STATE_TIMEOUT, 0.2):
        await entry.runtime_data.async_refresh()
        assert entity_states(hass) == ("heat", "heat", "on")

        await entry.runtime_data.async_refresh()
        assert entity_states(hass) == ("heat", STATE_UNAVAILABLE, STATE_UNAVAILABLE)

    await sensi_backend.shutdown()
