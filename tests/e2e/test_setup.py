"""End-to-end setup of the Sensi integration.

Drives the same path Home Assistant takes on a real system - config flow,
config entry setup, platform forwarding - against the scripted fake socket.io
backend in ``conftest.py``.
"""

import asyncio
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from socketio.exceptions import ConnectionError as SocketIOConnectionError

from custom_components.sensi.auth import (
    KEY_ACCESS_TOKEN,
    KEY_EXPIRES_AT,
    KEY_REFRESH_TOKEN,
    KEY_USER_ID,
    STORE_ENTRIES,
    STORE_PENDING,
    AuthenticationConfig,
    async_save_config,
    async_save_pending_config,
)
from custom_components.sensi.const import (
    CONFIG_REFRESH_TOKEN,
    SENSI_DOMAIN,
    STORAGE_VERSION,
)
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util.unit_system import METRIC_SYSTEM

from .conftest import NOT_EXPIRED, FakeSensiBackend, FakeSensiSocket

ICD_ID = "aa-bb-cc-dd-ee-ff-00-01"


async def test_config_flow_creates_a_loadable_entry(
    hass: HomeAssistant,
    hass_storage: dict,
    sensi_backend: FakeSensiBackend,
    enable_custom_integrations: None,
) -> None:
    """A user walking the config flow ends up with a loaded entry and entities.

    The store is not patched: the flow parks the validated tokens before the
    entry exists, and the entry has to find them on its first setup.
    """
    result = await hass.config_entries.flow.async_init(
        SENSI_DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    logged_in = AuthenticationConfig(
        refresh_token="from_the_form",
        access_token="access",
        expires_at=NOT_EXPIRED,
        user_id="e2e_user",
    )

    with patch(
        "custom_components.sensi.config_flow.validate_refresh_token",
        return_value=logged_in,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONFIG_REFRESH_TOKEN: "from_the_form"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    # The store holds the token; the entry is created with no copy of it.
    assert result["data"] == {}

    entry = hass.config_entries.async_entries(SENSI_DOMAIN)[0]
    assert entry.state is ConfigEntryState.LOADED
    assert entry.minor_version == 2
    assert entry.unique_id == "e2e_user"

    assert hass.states.get("climate.sensi_living_room") is not None
    # The tokens are now the entry's own record, and the parked copy is gone.
    stored = hass_storage[SENSI_DOMAIN]["data"]
    assert STORE_PENDING not in stored
    assert set(stored[STORE_ENTRIES]) == {entry.entry_id}
    assert stored[STORE_ENTRIES][entry.entry_id][KEY_REFRESH_TOKEN] == "from_the_form"

    await sensi_backend.shutdown()


async def test_another_save_during_the_flow_keeps_its_parked_tokens(
    hass: HomeAssistant,
    hass_storage: dict,
    sensi_backend: FakeSensiBackend,
    enable_custom_integrations: None,
) -> None:
    """The new entry is not listed yet, but its open flow still claims them."""
    result = await hass.config_entries.flow.async_init(
        SENSI_DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    logged_in = AuthenticationConfig(
        refresh_token="from_the_form",
        access_token="access",
        expires_at=NOT_EXPIRED,
        user_id="e2e_user",
    )
    other = AuthenticationConfig(
        refresh_token="other_refresh",
        access_token="other_access",
        expires_at=NOT_EXPIRED,
        user_id="other_user",
    )

    async def park_then_another_save(
        hass: HomeAssistant, config: AuthenticationConfig
    ) -> None:
        """Park the tokens, then save for another entry before this one exists."""
        await async_save_pending_config(hass, config)
        await async_save_config(hass, "other_entry", other)

    with (
        patch(
            "custom_components.sensi.config_flow.validate_refresh_token",
            return_value=logged_in,
        ),
        patch(
            "custom_components.sensi.config_flow.async_save_pending_config",
            park_then_another_save,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONFIG_REFRESH_TOKEN: "from_the_form"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.state is ConfigEntryState.LOADED
    stored = hass_storage[SENSI_DOMAIN]["data"]
    assert stored[STORE_ENTRIES][entry.entry_id][KEY_REFRESH_TOKEN] == "from_the_form"

    await sensi_backend.shutdown()


async def test_removing_an_entry_that_never_loaded_removes_its_tokens(
    hass: HomeAssistant,
    hass_storage: dict,
    enable_custom_integrations: None,
) -> None:
    """Tokens still parked when the entry is removed do not stay in the store."""
    entry = MockConfigEntry(
        domain=SENSI_DOMAIN, data={}, unique_id="e2e_user", minor_version=2
    )
    entry.add_to_hass(hass)
    await async_save_pending_config(
        hass,
        AuthenticationConfig(
            refresh_token="never_claimed",
            access_token="access",
            expires_at=NOT_EXPIRED,
            user_id="e2e_user",
        ),
    )

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert hass_storage[SENSI_DOMAIN]["data"] == {STORE_ENTRIES: {}}


async def test_an_install_from_the_previous_release_keeps_working(
    hass: HomeAssistant,
    hass_storage: dict,
    sensi_backend: FakeSensiBackend,
    enable_custom_integrations: None,
) -> None:
    """The single record earlier releases kept becomes the entry's own.

    Those releases kept one record at the top level of `.storage/sensi`.
    The existing entry takes it over on its first setup, keeping its
    unique_id, devices and entities, and the top-level copy is removed.
    """
    legacy = {
        KEY_REFRESH_TOKEN: "e2e_refresh_token",
        KEY_ACCESS_TOKEN: "e2e_access_token",
        KEY_EXPIRES_AT: NOT_EXPIRED,
        KEY_USER_ID: "e2e_user",
    }
    hass_storage[SENSI_DOMAIN] = {
        "version": STORAGE_VERSION,
        "minor_version": 1,
        "key": SENSI_DOMAIN,
        "data": dict(legacy),
    }
    entry = MockConfigEntry(
        domain=SENSI_DOMAIN, data={}, unique_id="e2e_user", minor_version=2
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.unique_id == "e2e_user"
    assert entry.data == {}
    assert hass.states.get("climate.sensi_living_room") is not None
    stored = hass_storage[SENSI_DOMAIN]["data"]
    assert stored == {STORE_ENTRIES: {entry.entry_id: legacy}}

    await hass.config_entries.async_unload(entry.entry_id)


async def test_a_previous_release_record_for_another_account_asks_for_reauth(
    hass: HomeAssistant,
    hass_storage: dict,
    sensi_backend: FakeSensiBackend,
    enable_custom_integrations: None,
) -> None:
    """A single record for a different account is not taken over.

    Loading it would bring up the other account's thermostats under this
    entry. Setup stops instead, Home Assistant asks the user to log in again,
    no socket is opened, and the record on disk is left exactly as it was.
    """
    legacy = {
        KEY_REFRESH_TOKEN: "other_refresh_token",
        KEY_ACCESS_TOKEN: "other_access_token",
        KEY_EXPIRES_AT: NOT_EXPIRED,
        KEY_USER_ID: "other_user",
    }
    hass_storage[SENSI_DOMAIN] = {
        "version": STORAGE_VERSION,
        "minor_version": 1,
        "key": SENSI_DOMAIN,
        "data": dict(legacy),
    }
    entry = MockConfigEntry(
        domain=SENSI_DOMAIN, data={}, unique_id="e2e_user", minor_version=2
    )
    entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(SENSI_DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == [
        config_entries.SOURCE_REAUTH
    ]
    assert hass.states.get("climate.sensi_living_room") is None
    assert sensi_backend.connections == []
    assert hass_storage[SENSI_DOMAIN]["data"] == legacy

    await sensi_backend.shutdown()


async def test_removing_the_entry_removes_its_tokens(
    hass: HomeAssistant,
    hass_storage: dict,
    sensi_backend: FakeSensiBackend,
    enable_custom_integrations: None,
) -> None:
    """Removing the integration leaves no refresh token in the store."""
    entry = MockConfigEntry(
        domain=SENSI_DOMAIN, data={}, unique_id="e2e_user", minor_version=2
    )
    entry.add_to_hass(hass)
    record = {
        KEY_REFRESH_TOKEN: "e2e_refresh_token",
        KEY_ACCESS_TOKEN: "e2e_access_token",
        KEY_EXPIRES_AT: NOT_EXPIRED,
        KEY_USER_ID: "e2e_user",
    }
    hass_storage[SENSI_DOMAIN] = {
        "version": STORAGE_VERSION,
        "minor_version": 1,
        "key": SENSI_DOMAIN,
        "data": {STORE_ENTRIES: {entry.entry_id: record}},
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert hass_storage[SENSI_DOMAIN]["data"][STORE_ENTRIES] == {}


async def test_entry_setup_performs_the_full_handshake(
    hass: HomeAssistant,
    sensi_entry: MockConfigEntry,
    sensi_backend: FakeSensiBackend,
) -> None:
    """Setup connects once and asks each device for info and capabilities."""
    assert sensi_entry.state is ConfigEntryState.LOADED

    assert len(sensi_backend.connections) == 1
    connection = sensi_backend.connections[0]
    assert connection["socketio_path"] == "/thermostat"
    assert connection["transports"] == ["websocket"]
    assert connection["headers"]["Authorization"] == "bearer e2e_access_token"

    assert sensi_backend.emitted_names() == ["get_info", "get_capabilities"]
    assert sensi_backend.last_emitted("get_info") == {"icd_id": ICD_ID}


async def test_entities_are_created_from_the_sample_payload(
    hass: HomeAssistant,
    sensi_entry: MockConfigEntry,
) -> None:
    """Every platform contributes entities, and they carry real state."""
    registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(registry, sensi_entry.entry_id)
    domains = {entry.domain for entry in entries}

    assert domains == {"binary_sensor", "climate", "number", "sensor", "switch"}

    # Every enabled entity must reach the state machine.
    enabled = [entry for entry in entries if entry.disabled_by is None]
    assert enabled
    for entry in enabled:
        assert hass.states.get(entry.entity_id) is not None, (
            f"{entry.entity_id} has no state"
        )

    # The entities this thermostat actually supports must be usable. The aux
    # heat switch is deliberately excluded: the sample payload reports
    # `operating_mode_settings.aux == "no"`, so that one is expected to be
    # unavailable and `test_unsupported_capability_is_unavailable` covers it.
    for entity_id in (
        "climate.sensi_living_room",
        "sensor.sensi_living_room_temperature",
        "sensor.sensi_living_room_humidity",
        "switch.sensi_living_room_display_humidity",
        "switch.sensi_living_room_circulating_fan",
        "number.sensi_living_room_temperature_offset",
        "number.sensi_living_room_circulating_duty_cycle",
    ):
        state = hass.states.get(entity_id)
        assert state is not None, f"{entity_id} was never created"
        assert state.state != STATE_UNAVAILABLE, f"{entity_id} is unavailable"

    climate = hass.states.get("climate.sensi_living_room")
    assert climate is not None
    assert climate.state != STATE_UNKNOWN
    assert climate.attributes["current_temperature"] is not None
    assert climate.attributes["friendly_name"] == "Living Room"


async def test_entity_ids_follow_the_device_name_and_key(
    hass: HomeAssistant,
    sensi_entry: MockConfigEntry,
) -> None:
    """Every entity_id is ``<platform>.sensi_<device name>_<key>``.

    The key is the part of the unique_id after the thermostat's ``icd_id``;
    the climate entity has none. An entity_id is what a user's automations and
    dashboards refer to, so the full set is pinned here rather than a sample
    of it. The humidification switch is not in this payload;
    ``tests/test_switch.py`` pins that one.
    """
    registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(registry, sensi_entry.entry_id)

    assert {entry.entity_id: entry.unique_id for entry in entries} == {
        "binary_sensor.sensi_living_room_online": f"{ICD_ID}_online",
        "climate.sensi_living_room": ICD_ID,
        "number.sensi_living_room_circulating_duty_cycle": (
            f"{ICD_ID}_circulating_duty_cycle"
        ),
        "number.sensi_living_room_humidity_offset": f"{ICD_ID}_humidity_offset",
        "number.sensi_living_room_temperature_offset": f"{ICD_ID}_temperature_offset",
        "sensor.sensi_living_room_active_savings": f"{ICD_ID}_active_savings",
        "sensor.sensi_living_room_battery": f"{ICD_ID}_battery",
        "sensor.sensi_living_room_cool_min_temp": f"{ICD_ID}_cool_min_temp",
        "sensor.sensi_living_room_fan_speed": f"{ICD_ID}_fan_speed",
        "sensor.sensi_living_room_heat_max_temp": f"{ICD_ID}_heat_max_temp",
        "sensor.sensi_living_room_humidity": f"{ICD_ID}_humidity",
        "sensor.sensi_living_room_temperature": f"{ICD_ID}_temperature",
        "sensor.sensi_living_room_wifi_strength": f"{ICD_ID}_wifi_strength",
        "switch.sensi_living_room_aux_heat": f"{ICD_ID}_aux_heat",
        "switch.sensi_living_room_circulating_fan": f"{ICD_ID}_circulating_fan",
        "switch.sensi_living_room_continuous_backlight": (
            f"{ICD_ID}_continuous_backlight"
        ),
        "switch.sensi_living_room_display_humidity": f"{ICD_ID}_display_humidity",
        "switch.sensi_living_room_display_time": f"{ICD_ID}_display_time",
        "switch.sensi_living_room_fan_support": f"{ICD_ID}_fan_support",
        "switch.sensi_living_room_keypad_lockout": f"{ICD_ID}_keypad_lockout",
    }


@pytest.mark.parametrize(
    ("entity_id", "friendly_name"),
    [
        ("switch.sensi_living_room_display_humidity", "Living Room Display Humidity"),
        ("switch.sensi_living_room_circulating_fan", "Living Room Circulating Fan"),
        (
            "number.sensi_living_room_temperature_offset",
            "Living Room Temperature Offset",
        ),
        (
            "number.sensi_living_room_circulating_duty_cycle",
            "Living Room Circulating Fan Duty Cycle",
        ),
    ],
)
async def test_entity_names_resolve_through_translations(
    hass: HomeAssistant,
    sensi_entry: MockConfigEntry,
    entity_id: str,
    friendly_name: str,
) -> None:
    """The switches and numbers are named by translation_key, not a literal.

    A translation_key with no matching entry in strings.json shows up as the
    bare device name, which the unit tests cannot see: only a loaded platform
    resolves the string.
    """
    state = hass.states.get(entity_id)

    assert state is not None, f"{entity_id} was never created"
    assert state.attributes["friendly_name"] == friendly_name


async def test_device_registry_entry_is_populated(
    hass: HomeAssistant,
    sensi_entry: MockConfigEntry,
) -> None:
    """The thermostat shows up as one device with identity from the payload."""
    device_registry = dr.async_get(hass)
    devices = dr.async_entries_for_config_entry(device_registry, sensi_entry.entry_id)

    assert len(devices) == 1
    device = devices[0]
    assert (SENSI_DOMAIN, ICD_ID) in device.identifiers
    assert device.name == "Living Room"
    assert device.manufacturer is not None


async def test_unload_disconnects_the_socket(
    hass: HomeAssistant,
    sensi_entry: MockConfigEntry,
    sensi_backend: FakeSensiBackend,
) -> None:
    """Unloading the entry tears the connection down and removes the entities."""
    assert await hass.config_entries.async_unload(sensi_entry.entry_id)
    await hass.async_block_till_done()

    assert sensi_entry.state is ConfigEntryState.NOT_LOADED
    assert sensi_backend.disconnects >= 1

    # Unloading takes the entities out of service rather than deleting them.
    climate = hass.states.get("climate.sensi_living_room")
    assert climate is None or climate.state == STATE_UNAVAILABLE


async def test_a_refresh_during_unload_leaves_no_socket_behind(
    hass: HomeAssistant,
    sensi_entry: MockConfigEntry,
    sensi_backend: FakeSensiBackend,
) -> None:
    """A coordinator tick that lands while unload stops the client is refused.

    async_unload_entry stops the client before the coordinator is shut down,
    so the coordinator can still start a refresh while stop() drains the
    socket. That refresh used to reconnect once stop() released the lock: the
    entry was NOT_LOADED and its account still had a live connection.
    """
    coordinator = sensi_entry.runtime_data
    draining = asyncio.Event()
    drained = asyncio.Event()

    async def slow_wait(_socket: FakeSensiSocket) -> None:
        draining.set()
        await drained.wait()

    with patch.object(FakeSensiSocket, "wait", slow_wait):
        unload = asyncio.create_task(
            hass.config_entries.async_unload(sensi_entry.entry_id)
        )
        await draining.wait()

        tick = asyncio.create_task(coordinator.async_refresh())
        await asyncio.sleep(0)

        drained.set()
        assert await unload
        await tick
        await hass.async_block_till_done()

    assert sensi_entry.state is ConfigEntryState.NOT_LOADED
    assert [socket for socket in sensi_backend.sockets if socket.connected] == []


async def test_setup_retries_when_the_backend_is_unreachable(
    hass: HomeAssistant,
    sensi_backend: FakeSensiBackend,
    stored_credentials: None,
    enable_custom_integrations: None,
) -> None:
    """A connection failure leaves the entry in a retrying state, not loaded.

    ``hass`` is requested before ``stored_credentials`` on purpose: the latter
    patches ``Store.async_load`` globally, and Home Assistant loads its own
    registries through that same store while the ``hass`` fixture starts up.
    """
    sensi_backend.connect_error = SocketIOConnectionError("Connection error")
    sensi_backend.connect_error_data = "Connection error"

    entry = MockConfigEntry(
        domain=SENSI_DOMAIN,
        data={CONFIG_REFRESH_TOKEN: "e2e_refresh_token"},
        unique_id="e2e_user",
    )
    entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state in (
        ConfigEntryState.SETUP_RETRY,
        ConfigEntryState.SETUP_ERROR,
    )
    assert hass.states.get("climate.sensi_living_room") is None

    await sensi_backend.shutdown()


async def test_a_missing_initial_state_event_retries_instead_of_loading_empty(
    hass: HomeAssistant,
    sensi_backend: FakeSensiBackend,
    stored_credentials: None,
    enable_custom_integrations: None,
) -> None:
    """A socket that connects but never lists the thermostats must retry.

    This used to end in ``ConfigEntryState.LOADED`` with no devices and no
    entities: the initial-state timeout was swallowed, the platforms were set
    up over an empty device list, and nothing was raised - so Home Assistant
    saw a healthy entry and never tried again. The user had to notice the
    thermostats were missing and reload by hand.

    The socket was up when setup failed, so the teardown that a failed setup
    owes is checked here too.
    """
    sensi_backend.withhold_state = True

    entry = MockConfigEntry(
        domain=SENSI_DOMAIN,
        data={CONFIG_REFRESH_TOKEN: "e2e_refresh_token"},
        unique_id="e2e_user",
        title="Sensi Thermostat",
    )
    entry.add_to_hass(hass)

    with patch("custom_components.sensi.client.PREPARE_DEVICES_TIMEOUT", 0.05):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY, (
        f"{entry.state} with {len(entities)} entities"
    )
    assert entities == []
    assert "No state event within" in str(entry.reason)

    assert len(sensi_backend.sockets) == 1
    assert not sensi_backend.sockets[0].connected

    await sensi_backend.shutdown()


async def test_a_state_event_delivered_before_connect_returns_still_loads(
    hass: HomeAssistant,
    sensi_backend: FakeSensiBackend,
    stored_credentials: None,
    enable_custom_integrations: None,
) -> None:
    """A ``state`` event that lands inside ``connect()`` is not a missing one.

    The real library dispatches events from its read loop while ``connect()``
    is still waiting to be woken, so the first ``state`` can reach the client
    before ``connect()`` returns. With the waiter created only afterwards,
    that event resolved nothing, the wait timed out, and setup reported "No
    state event" for a backend that had answered at once - the retry-with-
    backoff that a silent backend deserves, taken on a healthy one. The
    waiter is registered before connecting now; the entry loads with its
    entities, without waiting out the timeout.
    """
    sensi_backend.state_before_connect_returns = True

    entry = MockConfigEntry(
        domain=SENSI_DOMAIN,
        data={CONFIG_REFRESH_TOKEN: "e2e_refresh_token"},
        unique_id="e2e_user",
        title="Sensi Thermostat",
    )
    entry.add_to_hass(hass)

    # Long enough for the emit loop to carry the getters (EMIT_LOOP_DELAY is
    # 0.5 s); short enough that a regression - waiting out the initial
    # state - fails in seconds rather than PREPARE_DEVICES_TIMEOUT.
    with patch("custom_components.sensi.client.PREPARE_DEVICES_TIMEOUT", 2):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED, str(entry.reason)
    assert entities

    await sensi_backend.shutdown()


async def test_temperature_offset_is_not_converted_on_a_metric_instance(
    hass: HomeAssistant,
    sensi_backend: FakeSensiBackend,
    stored_credentials: None,
    enable_custom_integrations: None,
) -> None:
    """A delta must survive an instance whose unit system is not the device's.

    This sets up its own entry rather than using `sensi_entry`, because that
    fixture pins US customary to match the Fahrenheit payload - which is
    exactly the combination where this bug is invisible.

    The offset says "shift what the thermostat displays by this much", so it is
    a delta. NumberDeviceClass.TEMPERATURE made Home Assistant run it through
    the absolute converter, turning an offset of 0 into -17.8 °C and putting
    the whole -5..+5 range outside anything the backend would accept.
    """
    hass.config.units = METRIC_SYSTEM

    entry = MockConfigEntry(
        domain=SENSI_DOMAIN,
        data={CONFIG_REFRESH_TOKEN: "e2e_refresh_token"},
        unique_id="e2e_user",
        title="Sensi Thermostat",
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("number.sensi_living_room_temperature_offset")
    assert state is not None

    # The payload reports temp_offset 0 in Fahrenheit. Zero shift is zero
    # shift in any scale.
    assert state.state == "0"
    # The label still names the thermostat's own scale, so the number is not
    # ambiguous just because it was left alone.
    assert state.attributes["unit_of_measurement"] == UnitOfTemperature.FAHRENHEIT
    # The range the backend accepts, unconverted.
    assert state.attributes["min"] == -5
    assert state.attributes["max"] == 5

    await sensi_backend.shutdown()


def _live_emit_loops() -> list[asyncio.Task]:
    """Return the emit-loop background tasks that are still running."""
    return [
        task
        for task in asyncio.all_tasks()
        if task.get_name().startswith("sensi._emit_loop") and not task.done()
    ]


async def test_a_failed_setup_leaves_no_connected_client_behind(
    hass: HomeAssistant,
    sensi_backend: FakeSensiBackend,
    stored_credentials: None,
    enable_custom_integrations: None,
) -> None:
    """Setup that fails after the socket is up must tear the client down.

    `wait_for_devices` raises ConfigEntryNotReady from a state where
    `_connect()` has already succeeded, and Home Assistant retries with a
    brand-new SensiClient every time. Nothing stopped the previous one, so it
    stayed connected to the backend with its own emit-loop task, parsing every
    state push into a device dict nobody reads, until Home Assistant restarted.

    The thermostat here connects and then never answers get_info or
    get_capabilities - the exact case the "continuing without them" partial
    success code exists for, taken to its limit.
    """
    sensi_backend.silent_getters = True

    entry = MockConfigEntry(
        domain=SENSI_DOMAIN,
        data={CONFIG_REFRESH_TOKEN: "e2e_refresh_token"},
        unique_id="e2e_user",
        title="Sensi Thermostat",
    )
    entry.add_to_hass(hass)

    with patch("custom_components.sensi.client.PREPARE_DEVICES_TIMEOUT", 0.05):
        # The first attempt, and the retry Home Assistant would make.
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.SETUP_RETRY

        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.SETUP_RETRY

    # Both attempts got as far as connecting, which is what makes the leak
    # possible - if this ever stops being true the test is no longer covering
    # the thing it was written for.
    assert len(sensi_backend.sockets) >= 2

    still_connected = [socket for socket in sensi_backend.sockets if socket.connected]
    assert still_connected == [], (
        f"{len(still_connected)} socket(s) left connected after a failed setup"
    )
    assert _live_emit_loops() == []
