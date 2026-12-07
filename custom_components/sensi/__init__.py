"""The Sensi device component."""

from copy import deepcopy
from typing import Final

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.typing import StateType

from .auth import (
    AuthenticationError,
    SensiConnectionError,
    async_remove_config,
    get_stored_config,
    is_user_id,
)
from .client import SensiClient
from .const import CONFIG_FAN_SUPPORT, CONFIG_REFRESH_TOKEN, LOGGER, SENSI_DOMAIN
from .coordinator import SensiConfigEntry, SensiUpdateCoordinator
from .data import AuthenticationConfig, SensiDevice
from .utils import redact_identifier

SUPPORTED_PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.CLIMATE,
    Platform.NUMBER,
    Platform.SENSOR,
    Platform.SWITCH,
]

# Credentials older versions wrote into entry.data. Nothing has ever read them
# back: the entry's record in the integration's store is what setup and token
# rotation use.
_LEGACY_ENTRY_CREDENTIALS = (CONF_USERNAME, CONF_PASSWORD, CONFIG_REFRESH_TOKEN)

# hass.data key: the entry_id of the loaded entry that provides the entities
# of each thermostat, by thermostat identifier. See _claim_thermostats.
_SERVING: Final = f"{SENSI_DOMAIN}_serving"


async def async_migrate_entry(hass: HomeAssistant, entry: SensiConfigEntry) -> bool:
    """Remove the credential copies older versions left in entry.data.

    Upstream v1.0.0 to v1.2.x stored the login and the plaintext password
    there, and every version since stored the refresh token it was set up
    with, which goes stale on the first rotation. Both stayed in
    core.config_entries, and in every backup of it, for the life of the
    entry. Only those keys are removed.

    For an entry whose minor version is newer than this code's, Home
    Assistant still calls this function; the check below makes it a no-op.
    An older release, which has no migration at all, loads the emptied entry
    as it is, so going back still works; nothing in any release reads these
    keys.
    """
    if entry.version == 1 and entry.minor_version < 2:
        hass.config_entries.async_update_entry(
            entry,
            data={
                key: value
                for key, value in entry.data.items()
                if key not in _LEGACY_ENTRY_CREDENTIALS
            },
            minor_version=2,
        )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: SensiConfigEntry):
    """Set up the Sensi component."""

    client: SensiClient | None = None
    setup_succeeded = False

    try:
        # The credentials are this entry's own record in the store, keyed by
        # entry_id. The entry's unique_id is the Sensi user_id the entry was
        # set up with. Passing it lets get_stored_config refuse a record that
        # belongs to a different account rather than connecting as the wrong
        # one. An entry from an older upstream is not keyed that way yet; it
        # is keyed here, from the store, as soon as the record has loaded.
        config = await get_stored_config(hass, entry.entry_id, entry.unique_id)
        _adopt_stored_user_id(hass, entry, config)
        # The entry lets the client start a reauth flow itself when a setter's
        # recovery discovers the refresh token is dead - a service call has no
        # coordinator on its path to do that translation.
        client = SensiClient(hass, config, config_entry=entry)
        await client.wait_for_devices()

        served = _claim_thermostats(
            hass, entry, [device.identifier for device in client.get_devices()]
        )
        entry.runtime_data = SensiUpdateCoordinator(hass, client, entry, served)
        await hass.config_entries.async_forward_entry_setups(entry, SUPPORTED_PLATFORMS)
        setup_succeeded = True
    except ConfigEntryAuthFailed, ConfigEntryNotReady:
        # Both already say the right thing and carry their own reason.
        # ConfigEntryAuthFailed can be raised from the coordinator, and
        # wait_for_devices raises ConfigEntryNotReady naming what timed out.
        # Re-wrapping either would replace that reason with a worse one.
        raise
    except AuthenticationError as err:
        # The stored credential is the problem. ConfigEntryAuthFailed puts the
        # entry in a failure state and starts a reauth flow.
        # https://developers.home-assistant.io/docs/integration_setup_failures/
        raise ConfigEntryAuthFailed(str(err)) from err
    except (SensiConnectionError, TimeoutError) as err:
        # The backend was unreachable. That says nothing about the stored
        # token, so retry with backoff rather than sending the user off to
        # find a new refresh token for one that was never invalid.
        raise ConfigEntryNotReady(f"Unable to reach the Sensi service: {err}") from err
    except Exception as err:
        LOGGER.warning("Unexpected error setting up Sensi", exc_info=True)
        raise ConfigEntryNotReady(f"Unexpected error setting up Sensi: {err}") from err
    finally:
        # An entry that did not load provides no entities, so it must not
        # keep another account from providing a thermostat they share.
        if not setup_succeeded:
            _release_thermostats(hass, entry)

        # Nothing else owns the client until the coordinator is handed to
        # entry.runtime_data and the platforms are up. wait_for_devices raises
        # ConfigEntryNotReady from a state where _connect() has already
        # succeeded, and Home Assistant retries with a brand-new SensiClient
        # every time - so without this each failed attempt left a client
        # connected to rt.sensiapi.io with its own emit-loop task, parsing
        # every state push into a device dict nobody reads, until Home
        # Assistant restarted.
        #
        # stop() rather than the __aexit__ this class already implements:
        # __aexit__ only disconnects, and the emit-loop task has to be
        # cancelled too. It is idempotent, so the async_unload_entry path
        # stopping the same client again is harmless.
        if client is not None and not setup_succeeded:
            try:
                await client.stop()
            except Exception:  # pylint: disable=broad-except # noqa: BLE001
                # A teardown problem must never replace the setup failure that
                # caused it: that exception is what tells Home Assistant
                # whether to retry or to ask for reauthentication.
                LOGGER.debug(
                    "Error while stopping the client after a failed setup",
                    exc_info=True,
                )

    _remove_stale_devices(hass, entry)
    return True


def _claim_thermostats(
    hass: HomeAssistant, entry: SensiConfigEntry, identifiers: list[str]
) -> set[str]:
    """Return the thermostats this entry provides entities for, and claim them.

    Sensi lets an owner share a thermostat with other Sensi users, so two
    configured accounts can both report the same identifier. Every entity's
    unique_id is built from that identifier alone, and changing it would
    rename the entities of every existing install, so only one entry may
    provide a given thermostat's entities. Any other would get "does not
    generate unique IDs" errors and a device with most of its entities missing.

    The entry that keeps a shared thermostat must not depend on which entry
    happens to finish setting up first. It is, in order:

    - a loaded entry that already claimed it since Home Assistant started;
    - otherwise the entry its climate entity is registered to in the entity
      registry, as long as `_still_holds` it. The registry is saved, so this
      holds across restarts and reloads, and it is the entry that already
      owns the entities of an install from before this check;
    - otherwise this entry, which claims it.

    Removing or disabling the entry that keeps the thermostat, or the account
    losing access to it, lets the other entry take it over on its next reload.
    The Fan setting the user chose for it is copied to this entry, so a
    takeover does not turn the fan controls back on.
    """
    serving: dict[str, str] = hass.data.setdefault(_SERVING, {})
    entity_registry = er.async_get(hass)
    served: set[str] = set()

    for identifier in identifiers:
        holder_id = serving.get(identifier)
        if holder_id is None:
            entity_id = entity_registry.async_get_entity_id(
                Platform.CLIMATE, SENSI_DOMAIN, identifier
            )
            if entity_id is not None:
                holder_id = entity_registry.async_get(entity_id).config_entry_id

        holder = (
            hass.config_entries.async_get_entry(holder_id)
            if holder_id != entry.entry_id
            else None
        )
        # Before the holder can be removed, taking its options with it.
        if holder is not None:
            fan_support = holder.options.get(CONFIG_FAN_SUPPORT, {}).get(identifier)
            if fan_support is not None:
                _store_option(hass, entry, identifier, CONFIG_FAN_SUPPORT, fan_support)

        if holder is not None and _still_holds(holder, identifier):
            LOGGER.info(
                "Sensi thermostat %s is left to config entry %s (%s), which "
                "provides its entities; this account does not add them again",
                redact_identifier(identifier),
                holder.entry_id,
                holder.title,
            )
            continue

        serving[identifier] = entry.entry_id
        served.add(identifier)

    return served


def _still_holds(holder: SensiConfigEntry, identifier: str) -> bool:
    """Return whether another entry still keeps a thermostat from this one.

    A disabled entry does not. Nor does a loaded one whose account no longer
    reports the thermostat: the owner stopped sharing it, and the registry
    rows are only left over. An entry that is enabled but not loaded keeps it,
    because what its account reports is not known.
    """
    if holder.disabled_by is not None:
        return False
    if holder.state is not ConfigEntryState.LOADED:
        return True
    return identifier in holder.runtime_data.client.get_reported_identifiers()


def _release_thermostats(hass: HomeAssistant, entry: SensiConfigEntry) -> None:
    """Drop this entry's claims, once its entities are gone."""
    serving: dict[str, str] = hass.data.get(_SERVING, {})
    for identifier, holder_id in list(serving.items()):
        if holder_id == entry.entry_id:
            del serving[identifier]


def _remove_stale_devices(hass: HomeAssistant, entry: SensiConfigEntry) -> None:
    """Remove this entry's devices for thermostats the account no longer has.

    A thermostat removed from the Sensi account in the mobile app stops
    arriving from the service, but its device entry stayed in the device
    registry for good. Staleness is decided from the devices the client
    reported, not from the entity registry: that registry keeps the entities
    of a vanished thermostat, still linked to its device, so "has no
    entities" never holds for a device that ever worked. Removing the device
    also removes those entity registry entries.

    This must only run once setup has succeeded, when `wait_for_devices` has
    made the client's device list complete.

    An account that reports no thermostat at all removes nothing. A single
    empty `state` event is enough for setup to complete, and one bad answer
    must not delete every thermostat the user has, with its entities. Once
    the account reports any thermostat, the cleanup applies again.
    """
    # Every identifier the service reported, not just the thermostats that
    # parsed: one whose status cannot be read is still on the account and must
    # stay listed (unavailable) rather than be deleted.
    reported = {
        (SENSI_DOMAIN, identifier)
        for identifier in entry.runtime_data.client.get_reported_identifiers()
    }
    if not reported:
        LOGGER.debug(
            "Not removing any Sensi device: the account reported no thermostats, "
            "which is not enough to tell that they are gone"
        )
        return

    device_registry = dr.async_get(hass)

    for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id):
        if not device.identifiers & reported:
            LOGGER.debug(
                "Removing Sensi device %s, which the account no longer has", device.id
            )
            device_registry.async_remove_device(device.id)


def _adopt_stored_user_id(
    hass: HomeAssistant, entry: SensiConfigEntry, config: AuthenticationConfig
) -> None:
    """Key an entry that upstream left without a user_id by the store's.

    Entries created by upstream v1.0.0 to v1.4.1 carry the login username or
    no unique_id at all (see `is_user_id`). Every token refresh writes the
    account's user_id into the store, so once such an entry has loaded the
    store is the one place its user_id is known. Writing it into the entry
    here is what lets the account guard in `get_stored_config` and the reauth
    flow's wrong_account check apply to that entry from then on, instead of
    refusing it forever - which is what they did before, and the only way out
    of that was to remove the integration and add it again.

    The record belongs to this entry: it is keyed by the entry's entry_id.
    The one case left is an install with two entries for the same account
    from before upstream keyed entries by user_id, the first of which took
    over the old single-account record; if another entry already holds this
    user_id, leave this one as it is and say so, rather than hand Home
    Assistant a duplicate unique_id.
    """
    if is_user_id(entry.unique_id) or not config.user_id:
        return

    holder = hass.config_entries.async_entry_for_domain_unique_id(
        SENSI_DOMAIN, config.user_id
    )
    if holder is not None and holder.entry_id != entry.entry_id:
        LOGGER.warning(
            "Not re-keying this entry by the stored Sensi user_id: another "
            "entry already uses it"
        )
        return

    LOGGER.info(
        "Keying this entry by the Sensi user_id found in the stored credentials; "
        "it was set up by a version that keyed it by login or not at all"
    )
    hass.config_entries.async_update_entry(entry, unique_id=config.user_id)


async def async_remove_entry(hass: HomeAssistant, entry: SensiConfigEntry) -> None:
    """Delete the removed entry's credentials from the store.

    Each entry has its own record, so nothing else would ever read or
    replace this one: left behind, it would keep a live refresh token on
    disk for an account the user has removed.
    """
    await async_remove_config(hass, entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: SensiConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(
        entry, SUPPORTED_PLATFORMS
    )
    # Stop the client only once the platforms are gone. stop() is final (the
    # client refuses to reconnect), and a failed unload leaves the entry
    # loaded with its coordinator still polling.
    coordinator = entry.runtime_data
    if unload_ok:
        _release_thermostats(hass, entry)
    if unload_ok and coordinator:
        await coordinator.client.stop()
    return unload_ok


def get_config_option(
    device: SensiDevice, entry: SensiConfigEntry, key: str, default: StateType
) -> StateType:
    """Get the value of a config option."""

    options = entry.options.get(key, {})
    return options.get(device.identifier, default)


def set_config_option(
    hass: HomeAssistant,
    device: SensiDevice,
    entry: SensiConfigEntry,
    key: str,
    value: StateType,
) -> None:
    """Set the value of a config option.

    The option describes the thermostat, not the account, so every other
    Sensi entry gets it too: any of them may be sharing the thermostat and
    have to take it over, after this entry and its options are gone.
    """

    _store_option(hass, entry, device.identifier, key, value)
    for other in hass.config_entries.async_entries(SENSI_DOMAIN):
        if other.entry_id != entry.entry_id:
            _store_option(hass, other, device.identifier, key, value)


def _store_option(
    hass: HomeAssistant,
    entry: SensiConfigEntry,
    identifier: str,
    key: str,
    value: StateType,
) -> None:
    """Write one thermostat's value of a config option to `entry`."""

    new_options = deepcopy({**entry.options})
    options = new_options.get(key, {})
    options[identifier] = value
    new_options[key] = options

    hass.config_entries.async_update_entry(entry, options=new_options)
