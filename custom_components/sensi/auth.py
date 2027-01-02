"""Sensi Thermostat authentication helpers."""

import asyncio
from datetime import datetime, timedelta
from http import HTTPStatus
from typing import Any, Final

import aiohttp

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.helpers import aiohttp_client, storage

from .const import LOGGER, SENSI_DOMAIN, STORAGE_KEY, STORAGE_VERSION
from .data import AuthenticationConfig
from .utils import redact_token, to_int

DEFAULT_TIMEOUT = 10

# Defined in CreateRefreshParams.java
OAUTH_URL: Final = "https://oauth.sensiapi.io/token?device={}"
CLIENT_SECRET: Final = "XBF?Z9U6;x3bUwe^FugbL=4ksvGjLnCQ"

# The following constants are mentioned in AuthenticationService.java
CLIENT_ID: Final = "android"
KEY_DEVICE_ID: Final = "device_id"
KEY_ACCESS_TOKEN: Final = "access_token"
KEY_REFRESH_TOKEN: Final = "refresh_token"
KEY_EXPIRES_AT: Final = "expires_at"
KEY_USER_ID: Final = "user_id"

CLIENT_ID2: Final = "fleet"
CLIENT_SECRET2: Final = (
    "JLFjJmketRhj>M9uoDhusYKyi?zUyNqhGB)H2XiwLEF#KcGKrRD2JZsDQ7ufNven"
)
OAUTH_URL2: Final = "https://oauth.sensiapi.io/token"


async def _get_new_tokens(hass: HomeAssistant, refresh_token: str) -> any:
    """Obtain new access_token and refresh_token for the given refresh_token.

    This can raise SensiConnectionError, AuthenticationError.
    """

    result = {}
    LOGGER.debug(
        "Getting access token using refresh_token=%s", redact_token(refresh_token)
    )

    post_data = {
        "client_id": CLIENT_ID2,
        "client_secret": CLIENT_SECRET2,
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
    }

    headers = {
        "Content-Type": "application/x-www-form-urlencoded; charset=utf-8",
        "accept-language": "en-US,en;q=0.9",
        "accept": "*/*",
    }

    try:
        session = aiohttp_client.async_get_clientsession(hass)
        async with asyncio.timeout(DEFAULT_TIMEOUT):
            response = await session.post(
                OAUTH_URL2,
                data=post_data,
                headers=headers,
                # post_data carries the refresh token and the client secret.
                # Following a redirect would resend all of it to wherever the
                # response points -- and 307/308 preserve the method and body
                # precisely so that it does. The token endpoint is expected to
                # answer directly, so an unexpected redirect is either a
                # misconfiguration or an interception, and neither is worth
                # handing credentials to. Fail closed instead; see the 3xx
                # branch below.
                allow_redirects=False,
            )
    except (TimeoutError, aiohttp.ClientError) as err:
        LOGGER.warning("Timed out getting access token", exc_info=True)
        raise SensiConnectionError("Timed out getting access token") from err

    if response.status != HTTPStatus.OK:
        # A redirect is not the backend reporting a failure; it is the endpoint
        # pointing somewhere else, and this request declined to follow it while
        # carrying a refresh token and a client secret. It is a connection
        # fault rather than an authentication one: the stored token is not what
        # is wrong, so escalating to reauth would ask the user to replace a
        # credential that is fine and would not fix anything.
        #
        # The Location value is deliberately not logged. If the endpoint is
        # compromised that string is attacker-chosen, and the status is enough
        # to say what happened.
        if 300 <= response.status < 400:
            LOGGER.warning(
                "Token endpoint returned a redirect (HTTP %s); not resending "
                "credentials to it",
                response.status,
            )
            raise SensiConnectionError(
                f"Token endpoint returned a redirect (HTTP {response.status})"
            )

        # Only a client error (e.g. 400/401/403 invalid_grant) means the refresh
        # token is genuinely bad and reauth is required. A 5xx or other
        # non-success is a transient backend failure and must be retried rather
        # than escalated to a reauth flow. 408 and 429 are 4xx but say nothing
        # about the token: the endpoint timed out or is throttling, so they are
        # retried too, as Home Assistant's own OAuth2 helper does for 429.
        if 400 <= response.status < 500 and response.status not in (
            HTTPStatus.REQUEST_TIMEOUT,
            HTTPStatus.TOO_MANY_REQUESTS,
        ):
            LOGGER.warning("Refresh token rejected (HTTP %s)", response.status)
            raise AuthenticationError("Invalid token")

        LOGGER.warning("Token refresh failed (HTTP %s)", response.status)
        raise SensiConnectionError(
            f"Token refresh failed with status {response.status}"
        )

    # A 200 can still carry a body that is not JSON (a proxy or maintenance
    # page) or that breaks off part way. ValueError covers a JSON decode error;
    # a wrong content type is an aiohttp.ClientError. None of them says
    # anything about the refresh token, so this is a connection fault. The body
    # is not logged or put in the message: it can hold tokens.
    try:
        response_json = await response.json()
    except (TimeoutError, aiohttp.ClientError, ValueError) as err:
        LOGGER.warning(
            "Token endpoint reply could not be read (%s)", type(err).__name__
        )
        raise SensiConnectionError("Token endpoint reply could not be read") from err

    # A 200 is not proof the reply is complete. Without an access token there
    # is nothing to use and nothing worth saving, and saving it would replace
    # the stored credential with None although the exchange issued no
    # replacement - so the old token may still be good. Treat it as a passing
    # server fault: the store is untouched and Home Assistant retries.
    if not isinstance(response_json, dict) or not response_json.get(KEY_ACCESS_TOKEN):
        LOGGER.warning("Token endpoint reply had no access token")
        raise SensiConnectionError("Token endpoint reply had no access token")

    result[KEY_ACCESS_TOKEN] = response_json[KEY_ACCESS_TOKEN]
    # Issuing a new refresh token is optional (RFC 6749 section 6). When the
    # reply has none, the one that was sent is still the credential.
    result[KEY_REFRESH_TOKEN] = response_json.get(KEY_REFRESH_TOKEN) or refresh_token
    result[KEY_USER_ID] = response_json.get(
        KEY_USER_ID
    )  # This is used as unique_id in config flow

    expires_in = to_int(response_json.get("expires_in"), 0)
    result[KEY_EXPIRES_AT] = (
        datetime.now() + timedelta(seconds=expires_in)
    ).timestamp()

    return result


async def validate_refresh_token(
    hass: HomeAssistant, refresh_token: str
) -> AuthenticationConfig:
    """Exchange a refresh token and return the result without storing it.

    The config flow has to know which Sensi account a token belongs to before
    it can decide whether to accept it. Validating through
    `refresh_access_token` wrote the candidate's tokens to disk before the
    flow had looked at them - so a reauth rejected as `wrong_account` still
    left the other account's tokens in the store. Call `async_save_config`
    (or `async_save_pending_config` for a new entry) once the flow has
    accepted the account.

    This can raise SensiConnectionError, AuthenticationError.
    """

    result = await _get_new_tokens(hass, refresh_token)

    return AuthenticationConfig(
        user_id=result[KEY_USER_ID],
        access_token=result[KEY_ACCESS_TOKEN],
        expires_at=result[KEY_EXPIRES_AT],
        refresh_token=result[KEY_REFRESH_TOKEN],
    )


# The store holds one record per config entry, so a second Sensi account
# cannot overwrite the first one's tokens:
#
#   {"entries": {<entry_id>: {access_token, refresh_token, expires_at, user_id}},
#    "pending": {<user_id>: {...}}}
#
# "pending" exists because a config flow does not know the entry_id of the
# entry it creates: Home Assistant assigns it, and sets the entry up, after
# the flow's step has returned. The user step therefore parks the validated
# tokens under the account's user_id - which becomes the entry's unique_id -
# and the entry claims them the first time it loads. Parked tokens that no
# entry or open flow can claim any more are deleted (see
# _drop_unclaimable_pending).
#
# Releases before this one kept a single record at the top level of the same
# file (the four KEY_* fields). get_stored_config moves that record under the
# entry it belongs to the first time the entry loads. One that is still there
# once an entry has its own record, or when an entry is removed, is deleted
# unless another entry could still take it over.
#
# None of this is in the config entry: entry.data holds no credentials (#411),
# so the refresh token stays out of core.config_entries and its backups.
STORE_ENTRIES: Final = "entries"
STORE_PENDING: Final = "pending"
_RECORD_KEYS: Final = (KEY_ACCESS_TOKEN, KEY_REFRESH_TOKEN, KEY_EXPIRES_AT, KEY_USER_ID)

# hass.data key: the lock every read-modify-write of the store holds, so two
# entries saving at once cannot each write back a copy missing the other's
# record.
_STORE_LOCK: Final = f"{STORAGE_KEY}_store_lock"


def _store(hass: HomeAssistant) -> storage.Store[dict[str, Any]]:
    """Return the integration's credential store."""
    return storage.Store[dict[str, Any]](hass, STORAGE_VERSION, STORAGE_KEY)


def _store_lock(hass: HomeAssistant) -> asyncio.Lock:
    """Return the lock that serialises changes to the credential store."""
    return hass.data.setdefault(_STORE_LOCK, asyncio.Lock())


async def _async_load(store: storage.Store[dict[str, Any]]) -> dict[str, Any]:
    """Load the store as a dict, whatever it held before."""
    data = await store.async_load()
    return dict(data) if isinstance(data, dict) else {}


def _records(data: dict[str, Any], section: str) -> dict[str, Any]:
    """Return one section of the store, creating it if it is missing."""
    records = data.get(section)
    records = {} if not isinstance(records, dict) else dict(records)
    data[section] = records
    return records


def _pending_key(user_id: str | None) -> str:
    """Return the key a pending record is kept under.

    A reply without a user_id leaves the entry without a unique_id, which is
    what the entry will look itself up by; "" stands for both.
    """
    return user_id or ""


def _record_from_config(
    config: AuthenticationConfig, previous: dict[str, Any] | None
) -> dict[str, Any]:
    """Build the record to store for `config`."""
    record = {
        KEY_ACCESS_TOKEN: config.access_token,
        KEY_REFRESH_TOKEN: config.refresh_token,
        KEY_EXPIRES_AT: config.expires_at,
    }
    # A reply without a user_id must not blank the stored one: the account
    # check in get_stored_config is skipped while the stored value is empty.
    user_id = config.user_id
    if user_id is None and isinstance(previous, dict):
        user_id = previous.get(KEY_USER_ID)
    if user_id is not None:
        record[KEY_USER_ID] = user_id
    return record


def _legacy_record(data: dict[str, Any]) -> dict[str, Any] | None:
    """Return the single-account record older releases kept, if there is one."""
    if data.get(KEY_REFRESH_TOKEN) is None:
        return None
    return {key: data[key] for key in _RECORD_KEYS if key in data}


def _drop_orphaned_legacy_record(
    hass: HomeAssistant, data: dict[str, Any], entry_id: str
) -> bool:
    """Delete a single-account record that no other entry could take over.

    `entry_id` is the entry that has just been given its own record, or has
    been removed. A top-level record left after that (another account's, or
    one an older release wrote after a downgrade) would keep a refresh token
    on disk for good. It stays only while another entry without a record of
    its own passes the account check for it. Returns whether `data` changed.
    """
    legacy = _legacy_record(data)
    if legacy is None:
        return False
    entries = _records(data, STORE_ENTRIES)
    if any(
        other.entry_id != entry_id
        and other.entry_id not in entries
        and not _belongs_to_another_account(legacy, other.unique_id)
        for other in hass.config_entries.async_entries(SENSI_DOMAIN)
    ):
        return False
    for key in _RECORD_KEYS:
        data.pop(key, None)
    return True


def pending_claimants(
    hass: HomeAssistant,
    *,
    excluding_entry_id: str | None = None,
    excluding_flow_id: str | None = None,
) -> set[str]:
    """Return the keys of the pending records something can claim.

    A config entry claims the record kept under its user_id, and so does an
    open user flow for that account, whose entry does not exist yet. "" stands
    for an account without a user_id. `excluding_entry_id` and
    `excluding_flow_id` leave out an entry being removed, or the flow asking.
    """
    claimants = {
        _pending_key(entry.unique_id)
        for entry in hass.config_entries.async_entries(SENSI_DOMAIN)
        if entry.entry_id != excluding_entry_id
    }
    claimants.update(
        _pending_key(flow["context"]["unique_id"])
        for flow in hass.config_entries.flow.async_progress_by_handler(
            SENSI_DOMAIN,
            include_uninitialized=True,
            match_context={"source": SOURCE_USER},
        )
        # unique_id is absent until the flow has learnt which account it is for.
        if "unique_id" in flow["context"] and flow["flow_id"] != excluding_flow_id
    )
    return claimants


def _drop_unclaimable_pending(
    hass: HomeAssistant, data: dict[str, Any], removed_entry_id: str | None = None
) -> bool:
    """Delete parked tokens that nothing is left to claim.

    An entry removed before its first load, or a creation Home Assistant
    aborted after the flow had saved, would otherwise keep a refresh token on
    disk for good. A parked record stays while a config entry is keyed by its
    user_id, or while a user flow for that account is still open: another
    entry can save between that flow parking its tokens and Home Assistant
    adding its entry. `removed_entry_id` is an entry being removed, which
    Home Assistant still lists at that point. Returns whether `data` changed.
    """
    pending = _records(data, STORE_PENDING)
    claimants = pending_claimants(hass, excluding_entry_id=removed_entry_id)
    unclaimable = set(pending) - claimants
    for key in unclaimable:
        del pending[key]
    if not pending:
        data.pop(STORE_PENDING)
    return bool(unclaimable)


async def async_save_config(
    hass: HomeAssistant, entry_id: str, config: AuthenticationConfig
) -> None:
    """Persist validated credentials as the given config entry's record.

    Sensi rotates the refresh token on every exchange, so what has to be saved
    is the token that came back from validation - the one the user pasted is
    already spent by the time this is called. Only this entry's record is
    replaced; every other entry's is written back as it was. A leftover
    single-account record is deleted (see _drop_orphaned_legacy_record), as
    are parked tokens nothing can claim (see _drop_unclaimable_pending).
    """

    async with _store_lock(hass):
        store = _store(hass)
        data = await _async_load(store)
        entries = _records(data, STORE_ENTRIES)
        entries[entry_id] = _record_from_config(config, entries.get(entry_id))
        _drop_orphaned_legacy_record(hass, data, entry_id)
        _drop_unclaimable_pending(hass, data)
        # Only dict or simple values can be saved into store
        await store.async_save(data)


async def async_save_pending_config(
    hass: HomeAssistant, config: AuthenticationConfig
) -> None:
    """Park validated credentials for an entry the config flow is creating.

    The entry does not exist yet, so it has no entry_id to key them by. They
    are kept under the account's user_id, which becomes the entry's
    unique_id, until get_stored_config moves them to the entry's own record.
    """

    async with _store_lock(hass):
        store = _store(hass)
        data = await _async_load(store)
        _drop_unclaimable_pending(hass, data)
        pending = _records(data, STORE_PENDING)
        key = _pending_key(config.user_id)
        pending[key] = _record_from_config(config, pending.get(key))
        await store.async_save(data)


async def async_remove_config(hass: HomeAssistant, entry_id: str) -> None:
    """Delete a config entry's records, so a removed account leaves no token.

    That includes tokens parked for it that it never loaded to claim.
    """

    async with _store_lock(hass):
        store = _store(hass)
        data = await _async_load(store)
        entries = _records(data, STORE_ENTRIES)
        removed = entries.pop(entry_id, None) is not None
        dropped_legacy = _drop_orphaned_legacy_record(hass, data, entry_id)
        dropped_pending = _drop_unclaimable_pending(hass, data, entry_id)
        if removed or dropped_legacy or dropped_pending:
            await store.async_save(data)


def is_user_id(unique_id: str | None) -> bool:
    """Return whether an entry's unique_id is a Sensi user_id.

    Three generations of entries reach this integration through the upgrade
    path from upstream, and only the newest is keyed the way this code
    expects:

    - upstream v1.0.0 to v1.2.8 keyed the entry by the login username, which
      for a Sensi account is an email address;
    - upstream v1.3.1 to v1.4.1 set no unique_id at all;
    - upstream v1.4.2 and later, and this fork, key it by the `user_id` the
      token endpoint returns.

    A login and a user_id are different values (upstream's #47 has a user
    trying each in turn), and the only non-user_id value upstream ever wrote
    into unique_id was the login. So "contains an @" is what tells the first
    generation apart from the third. An entry that is not keyed by a user_id
    cannot be checked against the store; setup and reauth re-key it from the
    account they have just confirmed instead.
    """
    return bool(unique_id) and "@" not in unique_id


def _belongs_to_another_account(
    record: dict[str, Any], expected_user_id: str | None
) -> bool:
    """Return whether a stored record is for a different Sensi account.

    Both have to be a user_id to compare: older installations stored no
    user_id, an entry created before unique_ids were set has none, and an
    entry upstream keyed by the login username carries a value that is not
    a user_id at all (see is_user_id). None of those is "does not match" -
    they are "cannot verify", and async_setup_entry re-keys the entry from
    the store once it has loaded.
    """
    stored_user_id = record.get(KEY_USER_ID)
    return bool(
        is_user_id(expected_user_id)
        and stored_user_id
        and stored_user_id != expected_user_id
    )


async def get_stored_config(
    hass: HomeAssistant, entry_id: str, expected_user_id: str | None = None
) -> AuthenticationConfig:
    """Retrieve a config entry's stored credentials.

    This will throw AuthenticationError for missing data.

    `entry_id` picks the entry's own record. An entry that has none yet gets
    one here, once: a new entry claims the tokens its config flow parked
    under its unique_id, and an entry from a release that kept a single
    record for the whole integration takes that record over. Either is moved,
    not copied, so the store keeps one copy of each token.

    `expected_user_id` is the entry's unique_id. A record whose user_id
    disagrees with it holds credentials for a different Sensi account than
    the one this entry's devices belong to. Connecting anyway would bring up
    the other account's thermostats as new devices and take this entry's
    offline, with nothing in the log to explain it. Raising
    AuthenticationError sends the user to reauth instead, which is the only
    thing that can actually fix it. A single-account record from an older
    release that fails this check is left where it is rather than taken over.
    """

    async with _store_lock(hass):
        store = _store(hass)
        data = await _async_load(store)
        entries = _records(data, STORE_ENTRIES)
        record = entries.get(entry_id)

        if not isinstance(record, dict):
            record = None
            pending = _records(data, STORE_PENDING)
            legacy = _legacy_record(data)
            claimed = pending.pop(_pending_key(expected_user_id), None)
            if isinstance(claimed, dict):
                record = claimed
            elif legacy is not None and not _belongs_to_another_account(
                legacy, expected_user_id
            ):
                LOGGER.info(
                    "Moving the stored Sensi credentials into this config "
                    "entry's own record"
                )
                record = legacy
                for key in _RECORD_KEYS:
                    data.pop(key, None)
            if not pending:
                data.pop(STORE_PENDING)

            if record is not None:
                entries[entry_id] = record
                _drop_orphaned_legacy_record(hass, data, entry_id)
                await store.async_save(data)
            elif legacy is not None:
                # Only a record for another account is on disk.
                record = legacy

    if record is None or record.get(KEY_REFRESH_TOKEN) is None:
        raise AuthenticationError("Stored config is missing refresh_token")

    if _belongs_to_another_account(record, expected_user_id):
        LOGGER.warning(
            "Stored credentials belong to a different Sensi account than this "
            "entry; reauthentication is required"
        )
        raise AuthenticationError(
            "Stored credentials are for a different Sensi account"
        )

    return AuthenticationConfig(
        user_id=record.get(KEY_USER_ID),
        access_token=record.get(KEY_ACCESS_TOKEN),
        expires_at=record.get(KEY_EXPIRES_AT),
        refresh_token=record[KEY_REFRESH_TOKEN],
    )


async def refresh_access_token(
    hass: HomeAssistant, entry_id: str, refresh_token: str | None = None
) -> AuthenticationConfig:
    """Obtain new access_token and refresh_token for the given/stored refresh_token.

    This is the runtime path: the client calls it to rotate the token of an
    entry that is already set up, so persisting the result is the point. The
    rotated tokens are written to that entry's own record in the store, never
    into the config entry. The config flow must not use it - see
    `validate_refresh_token`.

    This can raise SensiConnectionError, AuthenticationError.
    """

    if not entry_id:
        # Without an entry there is nowhere to keep the rotated token, and
        # Sensi has already spent the old one by the time the reply arrives.
        raise ValueError("A config entry is required to store refreshed tokens")

    # Data can be missing in older installations, use get()
    if refresh_token is None:
        async with _store_lock(hass):
            data = await _async_load(_store(hass))
        record = _records(data, STORE_ENTRIES).get(entry_id)
        if isinstance(record, dict):
            refresh_token = record.get(KEY_REFRESH_TOKEN)
        LOGGER.debug("Using stored refresh_token %s", redact_token(refresh_token))
    else:
        LOGGER.debug("Using supplied refresh_token %s", redact_token(refresh_token))

    if refresh_token is None:
        raise AuthenticationError("Stored config is missing refresh_token")

    result = await _get_new_tokens(hass, refresh_token)

    config = AuthenticationConfig(
        user_id=result[KEY_USER_ID],
        access_token=result[KEY_ACCESS_TOKEN],
        expires_at=result[KEY_EXPIRES_AT],
        refresh_token=result[KEY_REFRESH_TOKEN],
    )
    # One writer, so this path and the config flow's cannot drift apart.
    await async_save_config(hass, entry_id, config)

    return config


# async def login(
#     hass: HomeAssistant, config: AuthenticationConfig, new_token: bool = False
# ):
#     """Login."""

#     store = storage.Store[dict[str, Any]](hass, STORAGE_VERSION, STORAGE_KEY)
#     persistent_data = await store.async_load() or {}
#     device_id = persistent_data.get(KEY_DEVICE_ID)

#     if not new_token:
#         access_token = persistent_data.get(KEY_ACCESS_TOKEN)
#         refresh_token = persistent_data.get(KEY_REFRESH_TOKEN)
#         expires_at = persistent_data.get(KEY_EXPIRES_AT)

#         if device_id and access_token and expires_at:
#             config.access_token = access_token
#             config.expires_at = expires_at

#             LOGGER.debug("Using saved authentication")
#             return

#     if not device_id:
#         device_id = uuid.uuid4()
#         persistent_data[KEY_DEVICE_ID] = device_id

#     post_data = {
#         "username": config.username,
#         "password": config.password,
#         "client_id": CLIENT_ID,
#         "client_secret": CLIENT_SECRET,
#         "grant_type": "password",
#     }

#     headers = {
#         "Content-Type": "application/x-www-form-urlencoded; charset=utf-8",
#         "x-platform": "android",
#         "accept": "*/*",
#     }

#     try:
#         session = aiohttp_client.async_get_clientsession(hass)
#         async with asyncio.timeout(DEFAULT_TIMEOUT):
#             response = await session.post(
#                 OAUTH_URL.format(device_id),
#                 data=post_data,
#                 headers=headers,
#                 # Same reason as the live request above: this body carries a
#                 # password and a client secret. Kept correct here so that
#                 # uncommenting it does not reintroduce the redirect.
#                 allow_redirects=False,
#             )
#     except (asyncio.TimeoutError, aiohttp.ClientError) as err:
#         LOGGER.warning("Timed out getting access token", exc_info=True)
#         raise SensiConnectionError from err

#     persistent_data["device_id"] = device_id

#     # Uncomment this to test async_step_reauth
#     # raise AuthenticationError("Invalid login credentials")
#     if response.status != HTTPStatus.OK:
#         await store.async_save(persistent_data)
#         raise AuthenticationError("Invalid login credentials")

#     response_json = await response.json()
#     access_token = response_json.get(KEY_ACCESS_TOKEN)
#     refresh_token = response_json.get(KEY_REFRESH_TOKEN)
#     expires_in = int(response_json.get("expires_in"))
#     expires_at = (datetime.now() + timedelta(seconds=expires_in)).timestamp()

#     config.access_token = access_token
#     config.expires_at = expires_at

#     persistent_data[KEY_ACCESS_TOKEN] = access_token
#     persistent_data[KEY_REFRESH_TOKEN] = refresh_token
#     persistent_data[KEY_EXPIRES_AT] = expires_at

#     await store.async_save(persistent_data)
#     return


class AuthenticationError(Exception):
    """API exception occurred when fail to authenticate."""

    def __init__(self, message: str) -> None:
        """Create instance of AuthenticationError."""
        self.message = message
        super().__init__(self.message)


class SensiConnectionError(Exception):
    """API exception occurred when fail to connect."""

    def __init__(self, message: str) -> None:
        """Create instance of SensiConnectionError."""
        self.message = message
        super().__init__(self.message)
