"""Tests for Sensi."""

from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.sensi import (
    SUPPORTED_PLATFORMS,
    _remove_stale_devices,
    async_unload_entry,
)
from custom_components.sensi.auth import (
    KEY_USER_ID,
    OAUTH_URL2,
    AuthenticationError,
    SensiConnectionError,
)
from custom_components.sensi.const import CONFIG_REFRESH_TOKEN, SENSI_DOMAIN
from custom_components.sensi.data import SensiDevice
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr, entity_registry as er


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_init_failed_missing_refresh_token(
    hass: HomeAssistant, mock_coordinator
) -> None:
    """Test AuthenticationConfig initialization with all fields."""

    mock_config = {}
    mock_entry = mock_coordinator.config_entry

    with patch(
        "homeassistant.helpers.storage.Store.async_load", return_value=mock_config
    ):
        await hass.config_entries.async_setup(mock_entry.entry_id)
        await hass.async_block_till_done()

        assert mock_entry.state is ConfigEntryState.SETUP_ERROR


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_init_auth_failed(
    hass: HomeAssistant, mock_coordinator, mock_auth_data
) -> None:
    """Test AuthenticationConfig initialization with authentication failure."""

    mock_entry = mock_coordinator.config_entry

    with (
        patch(
            "custom_components.sensi.client.SensiClient.wait_for_devices"
        ) as mock_wait_for_devices,
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value=mock_auth_data,
        ),
    ):
        mock_wait_for_devices.side_effect = ConfigEntryAuthFailed("Mocked exception")

        assert await hass.config_entries.async_setup(mock_entry.entry_id) is False
        mock_wait_for_devices.assert_called_once()
        assert mock_entry.state is ConfigEntryState.SETUP_ERROR


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_init_exception_retry(
    hass: HomeAssistant, mock_coordinator, mock_auth_data
) -> None:
    """Test AuthenticationConfig initialization with exception."""

    mock_entry = mock_coordinator.config_entry

    with (
        patch(
            "custom_components.sensi.client.SensiClient.wait_for_devices"
        ) as mock_wait_for_devices,
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value=mock_auth_data,
        ),
    ):
        mock_wait_for_devices.side_effect = Exception("Mocked exception")

        assert await hass.config_entries.async_setup(mock_entry.entry_id) is False
        mock_wait_for_devices.assert_called_once()
        assert mock_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_init_success(
    hass: HomeAssistant, mock_coordinator, mock_auth_data
) -> None:
    """Test AuthenticationConfig initialization with all fields."""

    mock_entry = mock_coordinator.config_entry

    with (
        patch(
            "custom_components.sensi.client.SensiClient.wait_for_devices"
        ) as mock_wait_for_devices,
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value=mock_auth_data,
        ),
    ):
        await hass.config_entries.async_setup(mock_entry.entry_id)
        await hass.async_block_till_done()

        mock_wait_for_devices.assert_called_once()
        assert mock_entry.state is ConfigEntryState.LOADED


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_setup_removes_devices_the_account_no_longer_has(
    hass: HomeAssistant, mock_coordinator, mock_auth_data, mock_device
) -> None:
    """A thermostat removed from the Sensi account leaves no dead device behind.

    The service stops reporting it, but the entity it had from an earlier run
    is still in the entity registry, linked to its device. The device is
    removed anyway, and the entity with it. A device the client still reports
    is kept.
    """

    mock_entry = mock_coordinator.config_entry
    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)

    stale_device = device_registry.async_get_or_create(
        config_entry_id=mock_entry.entry_id,
        identifiers={(SENSI_DOMAIN, "removed_from_account")},
    )
    stale_entity = entity_registry.async_get_or_create(
        "climate",
        SENSI_DOMAIN,
        "removed_from_account",
        config_entry=mock_entry,
        device_id=stale_device.id,
    )
    live_device = device_registry.async_get_or_create(
        config_entry_id=mock_entry.entry_id,
        identifiers={(SENSI_DOMAIN, mock_device.identifier)},
    )

    with (
        patch("custom_components.sensi.client.SensiClient.wait_for_devices"),
        patch(
            "custom_components.sensi.client.SensiClient.get_devices",
            return_value=[mock_device],
        ),
        patch(
            "custom_components.sensi.client.SensiClient.get_reported_identifiers",
            return_value={mock_device.identifier},
        ),
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value=mock_auth_data,
        ),
    ):
        await hass.config_entries.async_setup(mock_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_entry.state is ConfigEntryState.LOADED
    assert device_registry.async_get(stale_device.id) is None
    assert entity_registry.async_get(stale_entity.entity_id) is None
    assert device_registry.async_get(live_device.id) is not None


async def test_a_reported_device_is_kept_without_entities(
    hass: HomeAssistant, mock_coordinator, mock_device
) -> None:
    """A thermostat the account still has keeps its device whatever its entities.

    The user may have deleted every entity by hand; that does not mean the
    thermostat is gone.
    """

    mock_entry = mock_coordinator.config_entry
    device_registry = dr.async_get(hass)

    device = device_registry.async_get_or_create(
        config_entry_id=mock_entry.entry_id,
        identifiers={(SENSI_DOMAIN, mock_device.identifier)},
    )

    with patch(
        "custom_components.sensi.client.SensiClient.get_reported_identifiers",
        return_value={mock_device.identifier},
    ):
        _remove_stale_devices(hass, mock_entry)

    assert device_registry.async_get(device.id) is not None


async def test_cleanup_leaves_other_integrations_devices_alone(
    hass: HomeAssistant, mock_coordinator, mock_device
) -> None:
    """Only this entry's devices are candidates for removal.

    A device another integration owns never carries a Sensi identifier, so
    judged against the thermostats the account reports it would always look
    stale. Cleanup must not look past this entry's own devices.
    """

    mock_entry = mock_coordinator.config_entry
    device_registry = dr.async_get(hass)

    other_entry = MockConfigEntry(domain="other_integration")
    other_entry.add_to_hass(hass)
    other_device = device_registry.async_get_or_create(
        config_entry_id=other_entry.entry_id,
        identifiers={("other_integration", "light_1")},
    )
    stale_device = device_registry.async_get_or_create(
        config_entry_id=mock_entry.entry_id,
        identifiers={(SENSI_DOMAIN, "removed_from_account")},
    )

    with patch(
        "custom_components.sensi.client.SensiClient.get_reported_identifiers",
        return_value={mock_device.identifier},
    ):
        _remove_stale_devices(hass, mock_entry)

    assert device_registry.async_get(stale_device.id) is None
    assert device_registry.async_get(other_device.id) is not None


async def test_cleanup_leaves_another_sensi_accounts_devices_alone(
    hass: HomeAssistant, mock_coordinator, mock_device
) -> None:
    """One account's cleanup never removes another account's thermostats.

    With two Sensi accounts set up, each entry's client reports only its own
    account's thermostats. Judged against that list, every device of the
    other entry would look stale, so cleanup must stay within its own entry.
    """

    mock_entry = mock_coordinator.config_entry
    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)

    other_account = MockConfigEntry(
        domain=SENSI_DOMAIN, data={}, unique_id="other_account"
    )
    other_account.add_to_hass(hass)
    other_device = device_registry.async_get_or_create(
        config_entry_id=other_account.entry_id,
        identifiers={(SENSI_DOMAIN, "other_accounts_thermostat")},
    )
    other_entity = entity_registry.async_get_or_create(
        "climate",
        SENSI_DOMAIN,
        "other_accounts_thermostat",
        config_entry=other_account,
        device_id=other_device.id,
    )
    stale_device = device_registry.async_get_or_create(
        config_entry_id=mock_entry.entry_id,
        identifiers={(SENSI_DOMAIN, "removed_from_account")},
    )

    with patch(
        "custom_components.sensi.client.SensiClient.get_reported_identifiers",
        return_value={mock_device.identifier},
    ):
        _remove_stale_devices(hass, mock_entry)

    assert device_registry.async_get(stale_device.id) is None
    assert device_registry.async_get(other_device.id) is not None
    assert entity_registry.async_get(other_entity.entity_id) is not None


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_an_empty_answer_at_startup_removes_no_devices(
    hass: HomeAssistant, mock_coordinator, mock_auth_data, mock_device
) -> None:
    """An account that reports no thermostat keeps the devices it had.

    An empty `state` event lets setup complete with nothing reported. Taken
    as the whole account, it would delete every thermostat the entry has,
    with its entities, on the strength of one answer (#630).
    """

    mock_entry = mock_coordinator.config_entry
    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)

    device = device_registry.async_get_or_create(
        config_entry_id=mock_entry.entry_id,
        identifiers={(SENSI_DOMAIN, mock_device.identifier)},
    )
    entity = entity_registry.async_get_or_create(
        "climate",
        SENSI_DOMAIN,
        mock_device.identifier,
        config_entry=mock_entry,
        device_id=device.id,
    )

    with (
        patch("custom_components.sensi.client.SensiClient.wait_for_devices"),
        patch(
            "custom_components.sensi.client.SensiClient.get_devices",
            return_value=[],
        ),
        patch(
            "custom_components.sensi.client.SensiClient.get_reported_identifiers",
            return_value=set(),
        ),
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value=mock_auth_data,
        ),
    ):
        await hass.config_entries.async_setup(mock_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_entry.state is ConfigEntryState.LOADED
    assert device_registry.async_get(device.id) is not None
    assert entity_registry.async_get(entity.entity_id) is not None


async def test_an_empty_state_event_removes_no_devices(
    hass: HomeAssistant, mock_coordinator, mock_device
) -> None:
    """The client's own empty-`state` path reports nothing, and nothing goes."""

    mock_entry = mock_coordinator.config_entry
    device_registry = dr.async_get(hass)

    device = device_registry.async_get_or_create(
        config_entry_id=mock_entry.entry_id,
        identifiers={(SENSI_DOMAIN, mock_device.identifier)},
    )

    client = mock_coordinator.client
    client._update_state([])

    assert client.get_reported_identifiers() == set()
    _remove_stale_devices(hass, mock_entry)

    assert device_registry.async_get(device.id) is not None


async def test_a_reported_but_unparseable_device_is_kept(
    hass: HomeAssistant, mock_coordinator, mock_json
) -> None:
    """A thermostat the account reports but whose payload fails to parse stays.

    It never enters the client's device list, but it is still on the account:
    its device and entities must survive cleanup rather than be deleted.
    """

    mock_entry = mock_coordinator.config_entry
    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)
    broken_id = "aa-bb-cc-dd-ee-ff-00-04"

    device = device_registry.async_get_or_create(
        config_entry_id=mock_entry.entry_id,
        identifiers={(SENSI_DOMAIN, broken_id)},
    )
    entity = entity_registry.async_get_or_create(
        "climate",
        SENSI_DOMAIN,
        broken_id,
        config_entry=mock_entry,
        device_id=device.id,
    )

    client = mock_coordinator.client

    real_create = SensiDevice.create

    def create(item):
        if item["icd_id"] == broken_id:
            raise AttributeError("'NoneType' object has no attribute 'get'")
        return real_create(item)

    with patch("custom_components.sensi.client.SensiDevice.create", side_effect=create):
        client._update_state([{**mock_json, "icd_id": broken_id}])

    assert client.get_devices() == []
    _remove_stale_devices(hass, mock_entry)

    assert device_registry.async_get(device.id) is not None
    assert entity_registry.async_get(entity.entity_id) is not None


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_a_failed_setup_removes_no_devices(
    hass: HomeAssistant, mock_coordinator, mock_auth_data
) -> None:
    """Cleanup runs only once the platforms are up.

    Before that no entity exists for any thermostat, so cleaning up after a
    failed setup would remove every device the account still has.
    """

    mock_entry = mock_coordinator.config_entry
    device_registry = dr.async_get(hass)

    device = device_registry.async_get_or_create(
        config_entry_id=mock_entry.entry_id,
        identifiers={(SENSI_DOMAIN, "not_reported_yet")},
    )

    with (
        patch(
            "custom_components.sensi.client.SensiClient.wait_for_devices",
            side_effect=ConfigEntryNotReady("no device answered"),
        ),
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value=mock_auth_data,
        ),
    ):
        assert await hass.config_entries.async_setup(mock_entry.entry_id) is False
        await hass.async_block_till_done()

    assert device_registry.async_get(device.id) is not None


REAUTH_TARGET = "homeassistant.config_entries.ConfigEntry.async_start_reauth"
"""What Home Assistant calls to put a "reauthenticate" prompt in front of the user.

Asserting on this rather than on the flows in progress keeps these tests about
the classification made here: what the reauth flow then does with the entry
is the config flow's business.
"""


@pytest.mark.usefixtures("enable_custom_integrations")
@pytest.mark.parametrize(
    "error",
    [
        SensiConnectionError("Sensi is down"),
        TimeoutError("no answer"),
    ],
    ids=["connection_error", "timeout"],
)
async def test_init_connection_failure_retries_without_reauth(
    hass: HomeAssistant, mock_coordinator, mock_auth_data, error
) -> None:
    """A backend that cannot be reached is a retry, not bad credentials.

    ConfigEntryAuthFailed would start a reauth flow and ask the user to go
    find a new refresh token for one that was never invalid.
    """

    mock_entry = mock_coordinator.config_entry

    with (
        patch(
            "custom_components.sensi.client.SensiClient.wait_for_devices"
        ) as mock_wait_for_devices,
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value=mock_auth_data,
        ),
        patch(REAUTH_TARGET) as mock_start_reauth,
    ):
        mock_wait_for_devices.side_effect = error

        assert await hass.config_entries.async_setup(mock_entry.entry_id) is False
        await hass.async_block_till_done()

    assert mock_entry.state is ConfigEntryState.SETUP_RETRY
    mock_start_reauth.assert_not_called()


@pytest.mark.usefixtures("enable_custom_integrations")
@pytest.mark.parametrize("status", [408, 429, 503])
async def test_init_transient_token_endpoint_status_retries_without_reauth(
    hass: HomeAssistant, mock_coordinator, mock_auth_data, aioclient_mock, status
) -> None:
    """A throttled or timed-out token refresh at setup is a retry, not reauth.

    The stored access token has expired, so setup refreshes it first. 408 and
    429 are 4xx, but they say the endpoint is busy, not that the refresh token
    is bad. They must land where a 503 does.
    """

    mock_entry = mock_coordinator.config_entry
    aioclient_mock.post(OAUTH_URL2, status=status)

    with (
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value=mock_auth_data,
        ),
        patch(REAUTH_TARGET) as mock_start_reauth,
    ):
        assert await hass.config_entries.async_setup(mock_entry.entry_id) is False
        await hass.async_block_till_done()

    assert mock_entry.state is ConfigEntryState.SETUP_RETRY
    mock_start_reauth.assert_not_called()


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_init_authentication_error_starts_reauth(
    hass: HomeAssistant, mock_coordinator, mock_auth_data
) -> None:
    """A rejected credential still asks the user to reauthenticate."""

    mock_entry = mock_coordinator.config_entry

    with (
        patch(
            "custom_components.sensi.client.SensiClient.wait_for_devices"
        ) as mock_wait_for_devices,
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value=mock_auth_data,
        ),
        patch(REAUTH_TARGET) as mock_start_reauth,
    ):
        mock_wait_for_devices.side_effect = AuthenticationError("token rejected")

        assert await hass.config_entries.async_setup(mock_entry.entry_id) is False
        await hass.async_block_till_done()

    assert mock_entry.state is ConfigEntryState.SETUP_ERROR
    mock_start_reauth.assert_called_once()


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_init_keeps_the_config_entry_not_ready_reason(
    hass: HomeAssistant, mock_coordinator, mock_auth_data
) -> None:
    """wait_for_devices names what timed out; that reason has to survive.

    It used to fall into the catch-all and be re-raised as "Unable to
    authenticate", pointing a user at their credentials over a device that
    simply did not answer.
    """

    reason = "Unable to gather device information in 20 seconds"
    mock_entry = mock_coordinator.config_entry

    with (
        patch(
            "custom_components.sensi.client.SensiClient.wait_for_devices"
        ) as mock_wait_for_devices,
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value=mock_auth_data,
        ),
        patch(REAUTH_TARGET) as mock_start_reauth,
    ):
        mock_wait_for_devices.side_effect = ConfigEntryNotReady(reason)

        assert await hass.config_entries.async_setup(mock_entry.entry_id) is False
        await hass.async_block_till_done()

    assert mock_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_entry.reason == reason
    mock_start_reauth.assert_not_called()


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_init_unexpected_error_does_not_blame_authentication(
    hass: HomeAssistant, mock_coordinator, mock_auth_data
) -> None:
    """The catch-all retries, and says something true while doing it."""

    mock_entry = mock_coordinator.config_entry

    with (
        patch(
            "custom_components.sensi.client.SensiClient.wait_for_devices"
        ) as mock_wait_for_devices,
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value=mock_auth_data,
        ),
        patch(REAUTH_TARGET) as mock_start_reauth,
    ):
        mock_wait_for_devices.side_effect = ValueError("something else entirely")

        assert await hass.config_entries.async_setup(mock_entry.entry_id) is False
        await hass.async_block_till_done()

    assert mock_entry.state is ConfigEntryState.SETUP_RETRY
    assert "authenticate" not in mock_entry.reason.lower()
    mock_start_reauth.assert_not_called()


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_setup_refuses_a_store_for_a_different_account(
    hass: HomeAssistant, mock_coordinator, mock_auth_data
) -> None:
    """A store whose user_id is not this entry's must not be connected with.

    There is one credential store for the whole integration but a unique_id
    per entry, so the two can disagree. Connecting anyway brings up the other
    account's thermostats as new devices and takes this entry's offline, with
    nothing in the log to explain it. AuthenticationError sends the user to
    reauth, which is the only thing that can fix it.
    """

    mock_entry = mock_coordinator.config_entry
    hass.config_entries.async_update_entry(mock_entry, unique_id="account_a")
    other_account = {**mock_auth_data, KEY_USER_ID: "account_b"}

    with (
        patch(
            "custom_components.sensi.client.SensiClient.wait_for_devices"
        ) as mock_wait_for_devices,
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value=other_account,
        ),
        patch(REAUTH_TARGET) as mock_start_reauth,
    ):
        assert await hass.config_entries.async_setup(mock_entry.entry_id) is False
        await hass.async_block_till_done()

    # Refused before the client was ever constructed.
    mock_wait_for_devices.assert_not_called()
    assert mock_entry.state is ConfigEntryState.SETUP_ERROR
    mock_start_reauth.assert_called_once()


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_setup_accepts_a_store_for_this_account(
    hass: HomeAssistant, mock_coordinator, mock_auth_data
) -> None:
    """The matching case still loads, so the guard is not just refusing."""

    mock_entry = mock_coordinator.config_entry
    hass.config_entries.async_update_entry(
        mock_entry, unique_id=mock_auth_data[KEY_USER_ID]
    )

    with (
        patch("custom_components.sensi.client.SensiClient.wait_for_devices"),
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value=mock_auth_data,
        ),
    ):
        await hass.config_entries.async_setup(mock_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_entry.state is ConfigEntryState.LOADED


@pytest.mark.usefixtures("enable_custom_integrations")
@pytest.mark.parametrize(
    "unique_id",
    [None, "someone@example.com"],
    ids=["no_unique_id", "keyed_by_login"],
)
async def test_setup_keys_an_older_entry_by_the_stored_user_id(
    hass: HomeAssistant, mock_coordinator, mock_auth_data, unique_id
) -> None:
    """An entry upstream keyed by login, or not at all, adopts the store's user_id.

    Upstream v1.0.0 to v1.2.8 keyed the entry by the login username and
    v1.3.1 to v1.4.1 set no unique_id. Neither can be checked against the
    store, and the login-keyed one was refused outright once a token refresh
    had written a user_id there. The store is the one place the user_id is
    known, so setup writes it into the entry; from then on the account guard
    and the reauth flow's wrong_account check apply to it like any other.
    """

    mock_entry = mock_coordinator.config_entry
    hass.config_entries.async_update_entry(mock_entry, unique_id=unique_id)

    with (
        patch("custom_components.sensi.client.SensiClient.wait_for_devices"),
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value=mock_auth_data,
        ),
        patch(REAUTH_TARGET) as mock_start_reauth,
    ):
        await hass.config_entries.async_setup(mock_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_entry.state is ConfigEntryState.LOADED
    assert mock_entry.unique_id == mock_auth_data[KEY_USER_ID]
    mock_start_reauth.assert_not_called()


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_setup_leaves_an_entry_unkeyed_when_the_store_has_no_user_id(
    hass: HomeAssistant, mock_coordinator, mock_auth_data
) -> None:
    """Nothing to adopt: an older store carries no user_id until the next refresh."""

    mock_entry = mock_coordinator.config_entry
    stored = {**mock_auth_data, KEY_USER_ID: None}

    with (
        patch("custom_components.sensi.client.SensiClient.wait_for_devices"),
        patch("homeassistant.helpers.storage.Store.async_load", return_value=stored),
    ):
        await hass.config_entries.async_setup(mock_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_entry.state is ConfigEntryState.LOADED
    assert mock_entry.unique_id is None


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_setup_does_not_take_a_user_id_another_entry_holds(
    hass: HomeAssistant, mock_coordinator, mock_auth_data, caplog
) -> None:
    """Two entries for one account from older upstreams: no duplicate unique_id.

    Home Assistant indexes entries by unique_id and logs an error when two
    share one. Leaving the entry as it is loses nothing it had.
    """

    mock_entry = mock_coordinator.config_entry
    holder = MockConfigEntry(
        domain=SENSI_DOMAIN, data={}, unique_id=mock_auth_data[KEY_USER_ID]
    )
    holder.add_to_hass(hass)

    with (
        patch("custom_components.sensi.client.SensiClient.wait_for_devices"),
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value=mock_auth_data,
        ),
    ):
        await hass.config_entries.async_setup(mock_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_entry.state is ConfigEntryState.LOADED
    assert mock_entry.unique_id is None
    assert "another entry already uses it" in caplog.text


async def _set_up(
    hass: HomeAssistant, mock_auth_data, data: dict, minor_version: int
) -> MockConfigEntry:
    """Add an entry with this data and minor version, then set it up."""
    entry = MockConfigEntry(
        domain=SENSI_DOMAIN, data=data, version=1, minor_version=minor_version
    )
    entry.add_to_hass(hass)
    with (
        patch("custom_components.sensi.client.SensiClient.wait_for_devices"),
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value=mock_auth_data,
        ),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_a_first_generation_entry_loads_without_its_login(
    hass: HomeAssistant, mock_auth_data
) -> None:
    """Upstream v1.0.0 to v1.2.x stored the login and plaintext password.

    Nothing reads them - the store holds the credential - so the migration
    removes them and the entry still loads.
    """
    entry = await _set_up(
        hass,
        mock_auth_data,
        {CONF_USERNAME: "someone@example.com", CONF_PASSWORD: "plaintext-password"},
        minor_version=1,
    )

    assert entry.state is ConfigEntryState.LOADED
    assert entry.data == {}
    assert entry.minor_version == 2


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_the_stale_refresh_token_copy_is_removed(
    hass: HomeAssistant, mock_auth_data
) -> None:
    """Every entry kept the token it was set up with, spent after one rotation."""
    entry = await _set_up(
        hass, mock_auth_data, {CONFIG_REFRESH_TOKEN: "spent_token"}, minor_version=1
    )

    assert entry.state is ConfigEntryState.LOADED
    assert entry.data == {}


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_the_migration_removes_only_the_credential_keys(
    hass: HomeAssistant, mock_auth_data
) -> None:
    """A key this migration does not know about is not its to delete."""
    entry = await _set_up(
        hass,
        mock_auth_data,
        {CONF_PASSWORD: "plaintext-password", "something_else": 1},
        minor_version=1,
    )

    assert entry.data == {"something_else": 1}


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_an_entry_from_a_newer_minor_version_still_loads(
    hass: HomeAssistant, mock_auth_data
) -> None:
    """A newer minor version loads untouched, the way a downgrade sees ours.

    Home Assistant still calls async_migrate_entry for a newer minor version
    of the same major one; ours leaves it alone. That, and an older release
    having no migration at all, is what makes the minor bump safe to roll
    back: the emptied entry loads as it is.
    """
    entry = await _set_up(hass, mock_auth_data, {"kept": True}, minor_version=3)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.data == {"kept": True}
    assert entry.minor_version == 3


STOP_TARGET = "custom_components.sensi.client.SensiClient.stop"
"""What tears a client down: disconnect *and* cancel the emit-loop task."""


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_a_failure_after_connecting_stops_the_client(
    hass: HomeAssistant, mock_coordinator, mock_auth_data
) -> None:
    """Nothing else owns the client until setup finishes.

    wait_for_devices raises ConfigEntryNotReady from a state where the socket
    is already up, and Home Assistant retries with a brand-new SensiClient, so
    a client that is not stopped here stays connected with its own emit-loop
    task until Home Assistant restarts.
    """

    mock_entry = mock_coordinator.config_entry

    with (
        patch(
            "custom_components.sensi.client.SensiClient.wait_for_devices",
            side_effect=ConfigEntryNotReady("no device answered"),
        ),
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value=mock_auth_data,
        ),
        patch(STOP_TARGET) as mock_stop,
    ):
        assert await hass.config_entries.async_setup(mock_entry.entry_id) is False
        await hass.async_block_till_done()

    assert mock_entry.state is ConfigEntryState.SETUP_RETRY
    mock_stop.assert_awaited_once()


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_a_platform_forwarding_failure_stops_the_client(
    hass: HomeAssistant, mock_coordinator, mock_auth_data
) -> None:
    """The later failure path, after the coordinator has been created.

    The e2e reproduction only covers the wait_for_devices route; this one is
    reached with entry.runtime_data already assigned, which is the case an
    early return placed before the forwarding call would have missed.
    """

    mock_entry = mock_coordinator.config_entry

    with (
        patch("custom_components.sensi.client.SensiClient.wait_for_devices"),
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value=mock_auth_data,
        ),
        patch.object(
            hass.config_entries,
            "async_forward_entry_setups",
            side_effect=RuntimeError("platform blew up"),
        ),
        patch(STOP_TARGET) as mock_stop,
    ):
        assert await hass.config_entries.async_setup(mock_entry.entry_id) is False
        await hass.async_block_till_done()

    mock_stop.assert_awaited_once()


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_a_successful_setup_leaves_the_client_running(
    hass: HomeAssistant, mock_coordinator, mock_auth_data
) -> None:
    """The guard that stops this being a self-inflicted outage.

    On success the coordinator owns the client and async_unload_entry is what
    stops it. Tearing it down here would disconnect every entry the moment it
    finished setting up.
    """

    mock_entry = mock_coordinator.config_entry

    with (
        patch("custom_components.sensi.client.SensiClient.wait_for_devices"),
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value=mock_auth_data,
        ),
        patch(STOP_TARGET) as mock_stop,
    ):
        await hass.config_entries.async_setup(mock_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_entry.state is ConfigEntryState.LOADED
    mock_stop.assert_not_awaited()


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_a_failure_before_the_client_exists_is_not_an_error(
    hass: HomeAssistant, mock_coordinator
) -> None:
    """get_stored_config runs first, so there may be nothing to stop."""

    mock_entry = mock_coordinator.config_entry

    with patch("homeassistant.helpers.storage.Store.async_load", return_value={}):
        assert await hass.config_entries.async_setup(mock_entry.entry_id) is False
        await hass.async_block_till_done()

    # AuthenticationError -> ConfigEntryAuthFailed, not an AttributeError from
    # the cleanup reaching for a client that was never constructed.
    assert mock_entry.state is ConfigEntryState.SETUP_ERROR


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_a_teardown_error_does_not_mask_the_setup_failure(
    hass: HomeAssistant, mock_coordinator, mock_auth_data
) -> None:
    """The setup exception is what tells HA to retry; it has to survive.

    Cleanup in a finally block replaces the in-flight exception if it raises,
    which would turn a retryable ConfigEntryNotReady into something else.
    """

    mock_entry = mock_coordinator.config_entry
    reason = "no device answered"

    with (
        patch(
            "custom_components.sensi.client.SensiClient.wait_for_devices",
            side_effect=ConfigEntryNotReady(reason),
        ),
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value=mock_auth_data,
        ),
        patch(STOP_TARGET, side_effect=RuntimeError("teardown went wrong")),
    ):
        assert await hass.config_entries.async_setup(mock_entry.entry_id) is False
        await hass.async_block_till_done()

    assert mock_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_entry.reason == reason


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_unload_without_a_coordinator_still_unloads_the_platforms(
    hass: HomeAssistant, mock_coordinator
) -> None:
    """An entry with no runtime_data has no client to stop, and must not skip the unload.

    async_unload_entry guards the client teardown with `if coordinator`, but
    every test reached it through a successful setup, so runtime_data was
    always populated. Home Assistant calls unload on an entry whose setup
    failed before the coordinator was assigned; the platforms still have to
    come down, and reaching for `.client` on a None must not raise.
    """

    mock_entry = mock_coordinator.config_entry
    mock_entry.runtime_data = None

    with patch.object(
        hass.config_entries, "async_unload_platforms", return_value=True
    ) as mock_unload_platforms:
        assert await async_unload_entry(hass, mock_entry) is True

    mock_unload_platforms.assert_awaited_once_with(mock_entry, SUPPORTED_PLATFORMS)


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_unload_stops_the_client_after_the_platforms_unload(
    hass: HomeAssistant, mock_coordinator
) -> None:
    """A successful unload removes the entities first, then stops the client."""

    mock_entry = mock_coordinator.config_entry
    order: list[str] = []

    async def fake_unload_platforms(*_args) -> bool:
        order.append("platforms")
        return True

    async def fake_stop(*_args) -> None:
        order.append("stop")

    with (
        patch.object(
            hass.config_entries,
            "async_unload_platforms",
            side_effect=fake_unload_platforms,
        ),
        patch(STOP_TARGET, side_effect=fake_stop) as mock_stop,
    ):
        assert await async_unload_entry(hass, mock_entry) is True

    mock_stop.assert_awaited_once()
    assert order == ["platforms", "stop"]


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_a_failed_platform_unload_leaves_the_client_running(
    hass: HomeAssistant, mock_coordinator
) -> None:
    """stop() is final, so a failed unload must not stop a still-loaded entry.

    Home Assistant keeps the entry and its coordinator when the platforms fail
    to unload; a stopped client would leave it unavailable until a restart.
    """

    mock_entry = mock_coordinator.config_entry

    with (
        patch.object(hass.config_entries, "async_unload_platforms", return_value=False),
        patch(STOP_TARGET) as mock_stop,
    ):
        assert await async_unload_entry(hass, mock_entry) is False

    mock_stop.assert_not_awaited()
