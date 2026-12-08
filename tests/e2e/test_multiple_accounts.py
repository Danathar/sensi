"""Two Sensi accounts set up side by side, end to end.

Each account has its own config entry, its own record in `.storage/sensi`
and its own socket.io connection, signed in with its own access token. The
fake backend here serves a different thermostat to each account, picked by
the token the connection presents, the way the real service answers each
account with its own thermostats.
"""

import copy
import logging
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.sensi import SUPPORTED_PLATFORMS
from custom_components.sensi.auth import (
    KEY_ACCESS_TOKEN,
    KEY_EXPIRES_AT,
    KEY_REFRESH_TOKEN,
    KEY_USER_ID,
    STORE_ENTRIES,
    STORE_PENDING,
    AuthenticationConfig,
)
from custom_components.sensi.const import (
    CONFIG_FAN_SUPPORT,
    CONFIG_REFRESH_TOKEN,
    SENSI_DOMAIN,
    STORAGE_VERSION,
)
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from .conftest import NOT_EXPIRED, FakeSensiBackend, FakeSensiSocket, load_sample

ICD_A = "aa-bb-cc-dd-ee-ff-00-01"
ICD_B = "aa-bb-cc-dd-ee-ff-00-02"


def _second_thermostat() -> dict:
    """Return the sample payload as a different thermostat, named Upstairs."""
    device = copy.deepcopy(load_sample("sample.json"))
    device["icd_id"] = ICD_B
    device["registration"]["name"] = "Upstairs"
    return device


class _AccountSocket(FakeSensiSocket):
    """A socket that talks to the backend of the account it signs in as."""

    def __init__(self, backends: dict[str, FakeSensiBackend]) -> None:
        """Start unbound; connect() picks the account's backend."""
        self._backends = backends
        super().__init__(next(iter(backends.values())))

    async def connect(self, url: str, **kwargs: Any) -> None:
        """Bind to the backend whose access token the connection presents."""
        self._backend = self._backends[kwargs["headers"]["Authorization"]]
        self._backend.sockets.append(self)
        await super().connect(url, **kwargs)


@pytest.fixture
def backends():
    """Serve one thermostat to account A and another to account B."""
    by_token = {
        "bearer access_a": FakeSensiBackend([load_sample("sample.json")]),
        "bearer access_b": FakeSensiBackend([_second_thermostat()]),
    }

    def factory(*args: Any, **kwargs: Any) -> _AccountSocket:
        return _AccountSocket(by_token)

    with patch("custom_components.sensi.client.socketio.AsyncClient", factory):
        yield by_token


def _record(account: str) -> dict:
    """Return the stored credentials of account `account` ("a" or "b")."""
    return {
        KEY_REFRESH_TOKEN: f"refresh_{account}",
        KEY_ACCESS_TOKEN: f"access_{account}",
        KEY_EXPIRES_AT: NOT_EXPIRED,
        KEY_USER_ID: f"user_{account}",
    }


async def _shutdown(backends: dict[str, FakeSensiBackend]) -> None:
    """Cancel the scripted deliveries still in flight on every backend."""
    for backend in backends.values():
        await backend.shutdown()


async def test_a_second_account_is_added_next_to_the_first(
    hass: HomeAssistant,
    hass_storage: dict,
    backends: dict[str, FakeSensiBackend],
    enable_custom_integrations: None,
) -> None:
    """Adding account B leaves account A loaded, with its own tokens and device."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    entry_a = MockConfigEntry(
        domain=SENSI_DOMAIN, data={}, unique_id="user_a", minor_version=2
    )
    entry_a.add_to_hass(hass)
    hass_storage[SENSI_DOMAIN] = {
        "version": STORAGE_VERSION,
        "minor_version": 1,
        "key": SENSI_DOMAIN,
        "data": {STORE_ENTRIES: {entry_a.entry_id: _record("a")}},
    }
    assert await hass.config_entries.async_setup(entry_a.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_init(
        SENSI_DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    with patch(
        "custom_components.sensi.config_flow.validate_refresh_token",
        return_value=AuthenticationConfig(**_record("b")),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONFIG_REFRESH_TOKEN: "typed_b"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry_b = result["result"]
    assert entry_b.unique_id == "user_b"
    assert entry_b.data == {}
    assert entry_a.state is ConfigEntryState.LOADED
    assert entry_b.state is ConfigEntryState.LOADED

    # Each account connected once, with its own token, and saw its own device.
    assert len(backends["bearer access_a"].connections) == 1
    assert len(backends["bearer access_b"].connections) == 1
    assert hass.states.get("climate.sensi_living_room") is not None
    assert hass.states.get("climate.sensi_upstairs") is not None

    device_registry = dr.async_get(hass)
    for entry, icd_id in ((entry_a, ICD_A), (entry_b, ICD_B)):
        (device,) = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
        assert device.identifiers == {(SENSI_DOMAIN, icd_id)}

    # One record per entry, and nothing left parked.
    stored = hass_storage[SENSI_DOMAIN]["data"]
    assert STORE_PENDING not in stored
    assert stored[STORE_ENTRIES] == {
        entry_a.entry_id: _record("a"),
        entry_b.entry_id: _record("b"),
    }

    for entry in (entry_a, entry_b):
        await hass.config_entries.async_unload(entry.entry_id)
    await _shutdown(backends)


async def test_removing_one_account_leaves_the_other_running(
    hass: HomeAssistant,
    hass_storage: dict,
    backends: dict[str, FakeSensiBackend],
    enable_custom_integrations: None,
) -> None:
    """Removing account A deletes A's tokens and device, and only A's."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    entry_a = MockConfigEntry(
        domain=SENSI_DOMAIN, data={}, unique_id="user_a", minor_version=2
    )
    entry_b = MockConfigEntry(
        domain=SENSI_DOMAIN, data={}, unique_id="user_b", minor_version=2
    )
    entry_a.add_to_hass(hass)
    entry_b.add_to_hass(hass)
    records = {
        entry_a.entry_id: _record("a"),
        entry_b.entry_id: _record("b"),
    }
    hass_storage[SENSI_DOMAIN] = {
        "version": STORAGE_VERSION,
        "minor_version": 1,
        "key": SENSI_DOMAIN,
        "data": {STORE_ENTRIES: records},
    }
    # Setting the integration up sets up every entry it has.
    assert await hass.config_entries.async_setup(entry_a.entry_id)
    await hass.async_block_till_done()
    assert entry_a.state is ConfigEntryState.LOADED
    assert entry_b.state is ConfigEntryState.LOADED

    await hass.config_entries.async_remove(entry_a.entry_id)
    await hass.async_block_till_done()

    assert entry_b.state is ConfigEntryState.LOADED
    assert hass.states.get("climate.sensi_upstairs") is not None
    device_registry = dr.async_get(hass)
    devices_a = device_registry.async_get_devices(identifiers={(SENSI_DOMAIN, ICD_A)})
    devices_b = device_registry.async_get_devices(identifiers={(SENSI_DOMAIN, ICD_B)})
    assert devices_a == []
    assert len(devices_b) == 1
    stored = hass_storage[SENSI_DOMAIN]["data"][STORE_ENTRIES]
    assert stored == {entry_b.entry_id: _record("b")}

    await hass.config_entries.async_unload(entry_b.entry_id)
    await _shutdown(backends)


@pytest.fixture
def shared_backends():
    """Serve the same thermostat to account A and account B.

    Sensi lets an owner share a thermostat with another Sensi user, and then
    both accounts report it under the same identifier.
    """
    by_token = {
        "bearer access_a": FakeSensiBackend([load_sample("sample.json")]),
        "bearer access_b": FakeSensiBackend([load_sample("sample.json")]),
    }

    def factory(*args: Any, **kwargs: Any) -> _AccountSocket:
        return _AccountSocket(by_token)

    with patch("custom_components.sensi.client.socketio.AsyncClient", factory):
        yield by_token


def _add_entries(
    hass: HomeAssistant, hass_storage: dict, *, add_b: bool = True
) -> tuple[MockConfigEntry, MockConfigEntry]:
    """Return the config entries of account A and B, and store their records.

    Account A's entry is added to Home Assistant, and so is account B's
    unless `add_b` is False.
    """
    entry_a = MockConfigEntry(
        domain=SENSI_DOMAIN, data={}, unique_id="user_a", minor_version=2
    )
    entry_b = MockConfigEntry(
        domain=SENSI_DOMAIN, data={}, unique_id="user_b", minor_version=2
    )
    entry_a.add_to_hass(hass)
    if add_b:
        entry_b.add_to_hass(hass)
    hass_storage[SENSI_DOMAIN] = {
        "version": STORAGE_VERSION,
        "minor_version": 1,
        "key": SENSI_DOMAIN,
        "data": {
            STORE_ENTRIES: {
                entry_a.entry_id: _record("a"),
                entry_b.entry_id: _record("b"),
            }
        },
    }
    return entry_a, entry_b


async def _set_up_a_then_b(
    hass: HomeAssistant, hass_storage: dict
) -> tuple[MockConfigEntry, MockConfigEntry]:
    """Load account A, then add account B and load it."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    entry_a, entry_b = _add_entries(hass, hass_storage, add_b=False)
    assert await hass.config_entries.async_setup(entry_a.entry_id)
    await hass.async_block_till_done()
    entry_b.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry_b.entry_id)
    await hass.async_block_till_done()
    return entry_a, entry_b


async def _reload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Reload `entry` and let it finish."""
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()


def _assert_provides_the_thermostat(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    """Check `entry` owns the shared climate entity and that it is live."""
    entity_id = er.async_get(hass).async_get_entity_id("climate", SENSI_DOMAIN, ICD_A)
    assert _climate_owner(hass) == entry.entry_id
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE


def _climate_owner(hass: HomeAssistant) -> str | None:
    """Return the entry_id the shared thermostat's climate entity belongs to."""
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("climate", SENSI_DOMAIN, ICD_A)
    if entity_id is None:
        return None
    return registry.async_get(entity_id).config_entry_id


def _entity_count(hass: HomeAssistant, entry: MockConfigEntry) -> int:
    """Return how many entities the entity registry holds for `entry`."""
    return len(er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id))


async def test_a_shared_thermostat_gets_its_entities_from_one_account(
    hass: HomeAssistant,
    hass_storage: dict,
    shared_backends: dict[str, FakeSensiBackend],
    enable_custom_integrations: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The account that first had the thermostat keeps all of its entities.

    Account B is set up after account A, the way it is when a second login
    is added to an install that already has the first. Reloading either
    entry does not move the thermostat.
    """
    caplog.set_level(logging.INFO, logger="custom_components.sensi")
    hass.config.units = US_CUSTOMARY_SYSTEM
    entry_a, entry_b = _add_entries(hass, hass_storage, add_b=False)
    assert await hass.config_entries.async_setup(entry_a.entry_id)
    await hass.async_block_till_done()
    entry_b.add_to_hass(hass)
    assert entry_b.state is ConfigEntryState.NOT_LOADED
    entities_of_a = _entity_count(hass, entry_a)
    assert entities_of_a > 0

    assert await hass.config_entries.async_setup(entry_b.entry_id)
    await hass.async_block_till_done()
    assert entry_b.state is ConfigEntryState.LOADED

    for entry in (entry_b, entry_a, entry_b):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    assert "does not generate unique IDs" not in caplog.text
    assert "which provides its entities" in caplog.text
    assert _climate_owner(hass) == entry_a.entry_id
    assert _entity_count(hass, entry_a) == entities_of_a
    assert _entity_count(hass, entry_b) == 0
    assert hass.states.get("climate.sensi_living_room") is not None
    assert hass.states.get("climate.sensi_living_room_2") is None

    for entry in (entry_a, entry_b):
        await hass.config_entries.async_unload(entry.entry_id)
    await _shutdown(shared_backends)


async def test_the_registered_owner_keeps_a_shared_thermostat_whatever_loads_first(
    hass: HomeAssistant,
    hass_storage: dict,
    shared_backends: dict[str, FakeSensiBackend],
    enable_custom_integrations: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """After a restart, the entry the registry records keeps the thermostat.

    Both entries set up at the same time, so which one gets its device
    list first is down to timing; the registry decides, not that order.
    """
    hass.config.units = US_CUSTOMARY_SYSTEM
    entry_a, entry_b = _add_entries(hass, hass_storage)
    # What an earlier run left: account B's entry provided the thermostat.
    er.async_get(hass).async_get_or_create(
        "climate", SENSI_DOMAIN, ICD_A, config_entry=entry_b
    )

    # Setting the integration up sets up every entry it has.
    assert await hass.config_entries.async_setup(entry_a.entry_id)
    await hass.async_block_till_done()
    assert entry_a.state is ConfigEntryState.LOADED
    assert entry_b.state is ConfigEntryState.LOADED

    assert "does not generate unique IDs" not in caplog.text
    assert _climate_owner(hass) == entry_b.entry_id
    assert _entity_count(hass, entry_a) == 0
    assert _entity_count(hass, entry_b) > 1

    for entry in (entry_a, entry_b):
        await hass.config_entries.async_unload(entry.entry_id)
    await _shutdown(shared_backends)


async def test_the_other_account_takes_a_shared_thermostat_over_when_one_is_removed(
    hass: HomeAssistant,
    hass_storage: dict,
    shared_backends: dict[str, FakeSensiBackend],
    enable_custom_integrations: None,
) -> None:
    """Removing the account that had the thermostat hands it to the other.

    The other account picks it up on its next reload.
    """
    hass.config.units = US_CUSTOMARY_SYSTEM
    entry_a, entry_b = _add_entries(hass, hass_storage, add_b=False)
    assert await hass.config_entries.async_setup(entry_a.entry_id)
    await hass.async_block_till_done()
    entry_b.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry_b.entry_id)
    await hass.async_block_till_done()
    assert _climate_owner(hass) == entry_a.entry_id
    assert _entity_count(hass, entry_b) == 0

    await hass.config_entries.async_remove(entry_a.entry_id)
    await hass.async_block_till_done()
    assert _climate_owner(hass) is None

    assert await hass.config_entries.async_reload(entry_b.entry_id)
    await hass.async_block_till_done()

    assert _climate_owner(hass) == entry_b.entry_id
    assert _entity_count(hass, entry_b) > 1
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("climate", SENSI_DOMAIN, ICD_A)
    assert hass.states.get(entity_id) is not None

    await hass.config_entries.async_unload(entry_b.entry_id)
    await _shutdown(shared_backends)


async def test_the_other_account_takes_over_when_the_first_stops_reporting(
    hass: HomeAssistant,
    hass_storage: dict,
    shared_backends: dict[str, FakeSensiBackend],
    enable_custom_integrations: None,
) -> None:
    """The owner stops sharing the thermostat with the account that had it.

    That account loads with no thermostat and keeps its registry rows, which
    must not hold the thermostat back from the other account.
    """
    entry_a, entry_b = await _set_up_a_then_b(hass, hass_storage)

    shared_backends["bearer access_a"].devices.clear()
    await _reload(hass, entry_a)
    assert _climate_owner(hass) == entry_a.entry_id
    await _reload(hass, entry_b)

    _assert_provides_the_thermostat(hass, entry_b)

    for entry in (entry_a, entry_b):
        await hass.config_entries.async_unload(entry.entry_id)
    await _shutdown(shared_backends)


async def test_the_other_account_takes_over_when_the_first_is_disabled(
    hass: HomeAssistant,
    hass_storage: dict,
    shared_backends: dict[str, FakeSensiBackend],
    enable_custom_integrations: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A disabled account does not hold a thermostat, and gets none back."""
    entry_a, entry_b = await _set_up_a_then_b(hass, hass_storage)

    await hass.config_entries.async_set_disabled_by(
        entry_a.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()
    await _reload(hass, entry_b)
    _assert_provides_the_thermostat(hass, entry_b)

    await hass.config_entries.async_set_disabled_by(entry_a.entry_id, None)
    await hass.async_block_till_done()
    assert entry_a.state is ConfigEntryState.LOADED
    _assert_provides_the_thermostat(hass, entry_b)
    assert "does not generate unique IDs" not in caplog.text

    for entry in (entry_a, entry_b):
        await hass.config_entries.async_unload(entry.entry_id)
    await _shutdown(shared_backends)


def _forget_climate_row(hass: HomeAssistant) -> None:
    """Delete the climate registry row, leaving only the claim to decide."""
    registry = er.async_get(hass)
    registry.async_remove(registry.async_get_entity_id("climate", SENSI_DOMAIN, ICD_A))


async def test_a_loaded_account_keeps_its_claim_over_the_registry(
    hass: HomeAssistant,
    hass_storage: dict,
    shared_backends: dict[str, FakeSensiBackend],
    enable_custom_integrations: None,
) -> None:
    """A claim holds whatever the registry says about who has the thermostat.

    Reloading the other account hands back that account's claims only.
    """
    entry_a, entry_b = await _set_up_a_then_b(hass, hass_storage)

    registry = er.async_get(hass)
    registry.async_update_entity(
        registry.async_get_entity_id("climate", SENSI_DOMAIN, ICD_A),
        config_entry_id=entry_b.entry_id,
        device_id=None,
    )
    await _reload(hass, entry_b)

    assert entry_b.runtime_data.get_devices() == []

    for entry in (entry_a, entry_b):
        await hass.config_entries.async_unload(entry.entry_id)
    await _shutdown(shared_backends)


async def test_unloading_an_account_hands_its_claim_back(
    hass: HomeAssistant,
    hass_storage: dict,
    shared_backends: dict[str, FakeSensiBackend],
    enable_custom_integrations: None,
) -> None:
    """Once its entities are unloaded, an entry's claim no longer counts."""
    entry_a, entry_b = await _set_up_a_then_b(hass, hass_storage)

    assert await hass.config_entries.async_unload(entry_a.entry_id)
    _forget_climate_row(hass)
    await _reload(hass, entry_b)

    _assert_provides_the_thermostat(hass, entry_b)

    await hass.config_entries.async_unload(entry_b.entry_id)
    await _shutdown(shared_backends)


async def test_a_failed_unload_keeps_the_claim(
    hass: HomeAssistant,
    hass_storage: dict,
    shared_backends: dict[str, FakeSensiBackend],
    enable_custom_integrations: None,
) -> None:
    """An entry whose platforms did not unload still has its entities."""
    entry_a, entry_b = await _set_up_a_then_b(hass, hass_storage)

    with patch.object(
        hass.config_entries, "async_unload_platforms", return_value=False
    ):
        assert not await hass.config_entries.async_unload(entry_a.entry_id)
    _forget_climate_row(hass)
    await _reload(hass, entry_b)

    assert _climate_owner(hass) is None

    await hass.config_entries.async_unload(entry_b.entry_id)
    # Home Assistant will not unload entry A again; stop what it left running.
    await hass.config_entries.async_unload_platforms(entry_a, SUPPORTED_PLATFORMS)
    await entry_a.runtime_data.client.stop()
    await _shutdown(shared_backends)


async def test_a_failed_setup_hands_the_claim_back(
    hass: HomeAssistant,
    hass_storage: dict,
    shared_backends: dict[str, FakeSensiBackend],
    enable_custom_integrations: None,
) -> None:
    """An entry that claimed a thermostat and then failed does not keep it."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    entry_a, entry_b = _add_entries(hass, hass_storage, add_b=False)
    with patch.object(
        hass.config_entries, "async_forward_entry_setups", side_effect=OSError
    ):
        assert not await hass.config_entries.async_setup(entry_a.entry_id)
        await hass.async_block_till_done()

    entry_b.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry_b.entry_id)
    await hass.async_block_till_done()

    _assert_provides_the_thermostat(hass, entry_b)

    for entry in (entry_a, entry_b):
        await hass.config_entries.async_unload(entry.entry_id)
    await _shutdown(shared_backends)


async def _turn_fan_support_off(hass: HomeAssistant) -> None:
    """Tell Home Assistant the shared thermostat has no fan."""
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": _fan_switch(hass)}, blocking=True
    )
    await hass.async_block_till_done()


def _fan_switch(hass: HomeAssistant) -> str:
    """Return the entity_id of the shared thermostat's Fan switch."""
    return er.async_get(hass).async_get_entity_id(
        "switch", SENSI_DOMAIN, f"{ICD_A}_fan_support"
    )


@pytest.mark.parametrize("added_before_the_choice", [True, False])
@pytest.mark.parametrize("takeover", ["removed", "disabled"])
async def test_the_fan_setting_survives_a_takeover(
    hass: HomeAssistant,
    hass_storage: dict,
    shared_backends: dict[str, FakeSensiBackend],
    enable_custom_integrations: None,
    added_before_the_choice: bool,
    takeover: str,
) -> None:
    """The account that takes the thermostat over keeps the Fan switch off."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    entry_a, entry_b = _add_entries(hass, hass_storage, add_b=False)
    assert await hass.config_entries.async_setup(entry_a.entry_id)
    await hass.async_block_till_done()

    if not added_before_the_choice:
        await _turn_fan_support_off(hass)
    entry_b.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry_b.entry_id)
    await hass.async_block_till_done()
    if added_before_the_choice:
        await _turn_fan_support_off(hass)

    if takeover == "removed":
        await hass.config_entries.async_remove(entry_a.entry_id)
    else:
        await hass.config_entries.async_set_disabled_by(
            entry_a.entry_id, ConfigEntryDisabler.USER
        )
    await hass.async_block_till_done()
    await _reload(hass, entry_b)

    _assert_provides_the_thermostat(hass, entry_b)
    assert hass.states.get(_fan_switch(hass)).state == STATE_OFF

    await hass.config_entries.async_unload(entry_b.entry_id)
    await _shutdown(shared_backends)


async def test_an_account_added_after_the_first_was_disabled_gets_the_fan_setting(
    hass: HomeAssistant,
    hass_storage: dict,
    shared_backends: dict[str, FakeSensiBackend],
    enable_custom_integrations: None,
) -> None:
    """An account that only ever saw the disabled entry still reads its choice."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    entry_a, entry_b = _add_entries(hass, hass_storage, add_b=False)
    assert await hass.config_entries.async_setup(entry_a.entry_id)
    await hass.async_block_till_done()
    await _turn_fan_support_off(hass)
    await hass.config_entries.async_set_disabled_by(
        entry_a.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()

    entry_b.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry_b.entry_id)
    await hass.async_block_till_done()

    _assert_provides_the_thermostat(hass, entry_b)
    assert hass.states.get(_fan_switch(hass)).state == STATE_OFF

    await hass.config_entries.async_unload(entry_b.entry_id)
    await _shutdown(shared_backends)


async def test_a_takeover_keeps_the_default_fan_setting_when_none_was_chosen(
    hass: HomeAssistant,
    hass_storage: dict,
    shared_backends: dict[str, FakeSensiBackend],
    enable_custom_integrations: None,
) -> None:
    """No Fan choice on the first account means none is copied to the second."""
    entry_a, entry_b = await _set_up_a_then_b(hass, hass_storage)
    await hass.config_entries.async_set_disabled_by(
        entry_a.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()
    await _reload(hass, entry_b)

    _assert_provides_the_thermostat(hass, entry_b)
    assert ICD_A not in entry_b.options.get(CONFIG_FAN_SUPPORT, {})
    assert hass.states.get(_fan_switch(hass)).state == STATE_ON

    await hass.config_entries.async_unload(entry_b.entry_id)
    await _shutdown(shared_backends)


async def test_removing_and_adding_an_account_clears_its_leftover_device(
    hass: HomeAssistant,
    hass_storage: dict,
    shared_backends: dict[str, FakeSensiBackend],
    enable_custom_integrations: None,
) -> None:
    """The step the README gives for a duplicate an earlier version left."""
    entry_a, entry_b = await _set_up_a_then_b(hass, hass_storage)
    device_registry = dr.async_get(hass)
    leftover = device_registry.async_get_or_create(
        config_entry_id=entry_b.entry_id, identifiers={(SENSI_DOMAIN, ICD_A)}
    )
    er.async_get(hass).async_get_or_create(
        "sensor", SENSI_DOMAIN, "leftover", config_entry=entry_b, device_id=leftover.id
    )
    await _reload(hass, entry_b)
    assert dr.async_entries_for_config_entry(device_registry, entry_b.entry_id)

    await hass.config_entries.async_remove(entry_b.entry_id)
    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_init(
        SENSI_DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    with patch(
        "custom_components.sensi.config_flow.validate_refresh_token",
        return_value=AuthenticationConfig(**_record("b")),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONFIG_REFRESH_TOKEN: "typed_b"}
        )
        await hass.async_block_till_done()
    entry_b = result["result"]

    assert entry_b.state is ConfigEntryState.LOADED
    assert dr.async_entries_for_config_entry(device_registry, entry_b.entry_id) == []
    assert _entity_count(hass, entry_b) == 0
    _assert_provides_the_thermostat(hass, entry_a)

    for entry in (entry_a, entry_b):
        await hass.config_entries.async_unload(entry.entry_id)
    await _shutdown(shared_backends)
