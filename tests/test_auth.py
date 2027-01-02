"""Tests for Sensi authentication module."""

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMockResponse,
)

from custom_components.sensi.auth import (
    CLIENT_SECRET2,
    KEY_ACCESS_TOKEN,
    KEY_EXPIRES_AT,
    KEY_REFRESH_TOKEN,
    KEY_USER_ID,
    OAUTH_URL2,
    STORE_ENTRIES,
    STORE_PENDING,
    AuthenticationError,
    SensiConnectionError,
    _drop_orphaned_legacy_record,
    _record_from_config,
    async_remove_config,
    async_save_config,
    async_save_pending_config,
    get_stored_config,
    is_user_id,
    pending_claimants,
    refresh_access_token,
    validate_refresh_token,
)
from custom_components.sensi.const import SENSI_DOMAIN, STORAGE_VERSION
from custom_components.sensi.data import AuthenticationConfig
from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.helpers import storage

# The config entry whose record a test reads or writes.
_ENTRY_ID = "entry_a"


class TestAuthenticationConfig:
    """Test cases for AuthenticationConfig class."""

    def test_authentication_config_init_all_fields(self):
        """Test AuthenticationConfig initialization with all fields."""
        config = AuthenticationConfig(
            user_id="user123",
            access_token="access_token_123",
            expires_at=1234567890.0,
            refresh_token="refresh_token_123",
        )
        assert config.user_id == "user123"
        assert config.access_token == "access_token_123"
        assert config.expires_at == 1234567890.0
        assert config.refresh_token == "refresh_token_123"

        headers = config.headers
        assert headers == {"Authorization": "bearer access_token_123"}

    def test_authentication_config_partial_init(self):
        """Test AuthenticationConfig initialization with default values."""
        config = AuthenticationConfig(
            refresh_token="refresh_token_123",
        )
        assert config.user_id is None
        assert config.access_token is None
        assert config.expires_at is None
        assert config.refresh_token == "refresh_token_123"

    def test_authentication_config_headers_multiple_calls_consistent(self):
        """Test headers property returns consistent value."""
        config = AuthenticationConfig(
            user_id="user123",
            access_token="access_token_123",
            expires_at=1234567890.0,
            refresh_token="refresh_token_123",
        )
        headers1 = config.headers
        headers2 = config.headers
        assert headers1 == headers2


@pytest.mark.parametrize(("message"), [("Test error message"), ("")])
def test_authentication_error(message) -> None:
    """Test AuthenticationError is an Exception."""
    error = AuthenticationError(message)
    assert isinstance(error, Exception)
    assert error.message == message


class TestSensiConnectionError:
    """Test cases for SensiConnectionError exception."""

    def test_sensi_connection_error_creation(self):
        """Test creating SensiConnectionError."""
        error = SensiConnectionError("Connection timeout")
        assert error.message == "Connection timeout"
        assert str(error) == "Connection timeout"

    def test_sensi_connection_error_is_exception(self):
        """Test SensiConnectionError is an Exception."""
        error = SensiConnectionError("Test")
        assert isinstance(error, Exception)

    def test_sensi_connection_error_with_empty_message(self):
        """Test SensiConnectionError with empty message."""
        error = SensiConnectionError("")
        assert error.message == ""

    def test_sensi_connection_error_can_be_raised_and_caught(self):
        """Test SensiConnectionError can be raised and caught."""
        with pytest.raises(SensiConnectionError) as exc_info:
            raise SensiConnectionError("Network error")
        assert exc_info.value.message == "Network error"

    def test_sensi_connection_error_different_from_authentication_error(self):
        """Test SensiConnectionError is different from AuthenticationError."""
        with pytest.raises(SensiConnectionError):
            raise SensiConnectionError("Connection failed")

        with pytest.raises(AuthenticationError):
            raise AuthenticationError("Auth failed")

    def test_sensi_connection_error_message_with_timeout(self):
        """Test SensiConnectionError with timeout message."""
        error = SensiConnectionError("Timed out getting access token")
        assert error.message == "Timed out getting access token"

    def test_sensi_connection_error_message_with_network_details(self):
        """Test SensiConnectionError with network details."""
        error = SensiConnectionError("Failed to connect to oauth.sensiapi.io")
        assert error.message == "Failed to connect to oauth.sensiapi.io"


async def test_refresh_access_token(
    hass: HomeAssistant,
    mock_auth_data,
    aioclient_mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test refresh_access_token function."""

    refresh_token = "refresh_token_123"

    # Return different value in POST request to simulate getting new access token
    expires_in = 3100
    json = {
        KEY_ACCESS_TOKEN: "new_access_token_999",
        KEY_REFRESH_TOKEN: "new_refresh_token_999",
        "expires_in": expires_in,
        KEY_USER_ID: "user123",
    }

    freezer.tick()
    expected_persistent_data = deepcopy(json)

    expected_persistent_data[KEY_EXPIRES_AT] = (
        datetime.now() + timedelta(seconds=expires_in)
    ).timestamp()
    expected_persistent_data.pop("expires_in")

    aioclient_mock.post(OAUTH_URL2, json=json)

    with (
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value={STORE_ENTRIES: {_ENTRY_ID: mock_auth_data}},
        ),
        patch("homeassistant.helpers.storage.Store.async_save") as mock_async_save,
    ):
        result = await refresh_access_token(hass, _ENTRY_ID, refresh_token)

        # The rotated tokens replace the entry's own record in the store.
        mock_async_save.assert_called_once_with(
            {STORE_ENTRIES: {_ENTRY_ID: expected_persistent_data}}
        )
        assert result is not None


async def test_refresh_access_token_auth_failure(
    hass: HomeAssistant, mock_auth_data, aioclient_mock
) -> None:
    """A 4xx from the token endpoint means the refresh token is invalid."""

    refresh_token = "refresh_token_123"
    aioclient_mock.post(OAUTH_URL2, status=401)

    with (
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value=mock_auth_data,
        ),
        pytest.raises(AuthenticationError),
    ):
        await refresh_access_token(hass, _ENTRY_ID, refresh_token)


async def test_refresh_access_token_server_error_is_transient(
    hass: HomeAssistant, mock_auth_data, aioclient_mock
) -> None:
    """A 5xx from the token endpoint is transient, not an auth failure."""

    refresh_token = "refresh_token_123"
    aioclient_mock.post(OAUTH_URL2, status=503)

    with (
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value=mock_auth_data,
        ),
        pytest.raises(SensiConnectionError),
    ):
        await refresh_access_token(hass, _ENTRY_ID, refresh_token)


@pytest.mark.parametrize("status", [408, 429])
async def test_refresh_access_token_throttle_or_timeout_is_transient(
    hass: HomeAssistant, mock_auth_data, aioclient_mock, status: int
) -> None:
    """A 408 or 429 is the endpoint asking for a later retry, not a bad token.

    Both are 4xx, but neither says anything about the refresh token. Raising
    AuthenticationError for them would send a user with a working token to
    reauth.
    """

    refresh_token = "refresh_token_123"
    aioclient_mock.post(OAUTH_URL2, status=status)

    with (
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value=mock_auth_data,
        ),
        pytest.raises(SensiConnectionError),
    ):
        await refresh_access_token(hass, _ENTRY_ID, refresh_token)


async def test_refresh_access_token_timeout(
    hass: HomeAssistant, mock_auth_data, aioclient_mock
) -> None:
    """Test refresh_access_token function."""

    refresh_token = "refresh_token_123"
    aioclient_mock.post(OAUTH_URL2, exc=TimeoutError)

    with (
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value=mock_auth_data,
        ),
        pytest.raises(SensiConnectionError),
    ):
        await refresh_access_token(hass, _ENTRY_ID, refresh_token)


async def test_get_stored_config(hass: HomeAssistant, mock_auth_data) -> None:
    """Stored credentials are returned as an AuthenticationConfig."""

    with patch(
        "homeassistant.helpers.storage.Store.async_load",
        return_value=mock_auth_data,
    ):
        config = await get_stored_config(hass, _ENTRY_ID)

    assert config.refresh_token == mock_auth_data[KEY_REFRESH_TOKEN]
    assert config.access_token == mock_auth_data[KEY_ACCESS_TOKEN]
    assert config.expires_at == mock_auth_data[KEY_EXPIRES_AT]
    assert config.user_id == mock_auth_data[KEY_USER_ID]


async def test_get_stored_config_with_nothing_stored(hass: HomeAssistant) -> None:
    """An empty store means there is nothing to authenticate with.

    Store.async_load returns None before anything has been written - the
    install that was never set up, or whose storage file was removed.
    """

    with (
        patch("homeassistant.helpers.storage.Store.async_load", return_value=None),
        pytest.raises(AuthenticationError),
    ):
        await get_stored_config(hass, _ENTRY_ID)


async def test_get_stored_config_without_a_refresh_token(hass: HomeAssistant) -> None:
    """Stored data predating the refresh token is rejected, not returned partial."""

    with (
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value={KEY_ACCESS_TOKEN: "access_token_123"},
        ),
        pytest.raises(AuthenticationError),
    ):
        await get_stored_config(hass, _ENTRY_ID)


async def test_refresh_access_token_uses_the_stored_refresh_token(
    hass: HomeAssistant, mock_auth_data, aioclient_mock
) -> None:
    """Called without a token, the refresh falls back to the stored one.

    This is the path the coordinator takes on every re-authentication after
    setup; the caller only supplies a token during the config flow.
    """

    aioclient_mock.post(
        OAUTH_URL2,
        json={
            KEY_ACCESS_TOKEN: "new_access_token_999",
            KEY_REFRESH_TOKEN: "new_refresh_token_999",
            "expires_in": 3100,
            KEY_USER_ID: "user123",
        },
    )

    # refresh_access_token writes the new tokens back into the loaded dict.
    stored_refresh_token = mock_auth_data[KEY_REFRESH_TOKEN]

    with (
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value={STORE_ENTRIES: {_ENTRY_ID: dict(mock_auth_data)}},
        ),
        patch("homeassistant.helpers.storage.Store.async_save"),
    ):
        result = await refresh_access_token(hass, _ENTRY_ID)

    assert aioclient_mock.call_count == 1
    posted = aioclient_mock.mock_calls[0][2]
    assert posted[KEY_REFRESH_TOKEN] == stored_refresh_token
    assert result.refresh_token == "new_refresh_token_999"


async def test_refresh_access_token_with_no_token_anywhere(
    hass: HomeAssistant, aioclient_mock
) -> None:
    """No supplied token and an empty store is an authentication failure.

    It must fail before the token endpoint is called - posting a null refresh
    token would earn a 401 and be reported as a rejected token instead.
    """

    with (
        patch("homeassistant.helpers.storage.Store.async_load", return_value=None),
        pytest.raises(AuthenticationError),
    ):
        await refresh_access_token(hass, _ENTRY_ID)

    assert aioclient_mock.call_count == 0


async def test_refresh_access_token_with_stored_data_lacking_a_token(
    hass: HomeAssistant, aioclient_mock
) -> None:
    """Stored data without a refresh token fails the same way as no data."""

    with (
        patch(
            "homeassistant.helpers.storage.Store.async_load",
            return_value={KEY_ACCESS_TOKEN: "access_token_123"},
        ),
        pytest.raises(AuthenticationError),
    ):
        await refresh_access_token(hass, _ENTRY_ID)

    assert aioclient_mock.call_count == 0


class TestValidateRefreshToken:
    """Validation must not write to the store.

    A validation that saves puts the candidate's tokens on disk before the
    config flow has decided whether to accept them - for a reauth, over the
    running entry's own record. The config flow needs to know which account a
    token belongs to *before* deciding whether to accept it, which is what
    this separation is for.
    """

    async def test_validation_leaves_the_store_alone(
        self, hass: HomeAssistant, mock_auth_data, aioclient_mock
    ) -> None:
        """The store is neither read nor written while validating."""
        aioclient_mock.post(
            OAUTH_URL2,
            json={
                KEY_ACCESS_TOKEN: "b_access",
                KEY_REFRESH_TOKEN: "b_rotated",
                "expires_in": 3600,
                KEY_USER_ID: "account_b",
            },
        )

        with (
            patch(
                "homeassistant.helpers.storage.Store.async_load",
                return_value=mock_auth_data,
            ),
            patch("homeassistant.helpers.storage.Store.async_save") as mock_save,
        ):
            config = await validate_refresh_token(hass, "a_token_for_b")

        mock_save.assert_not_called()
        assert config.user_id == "account_b"
        # The rotated token, which is what has to be saved if the flow accepts:
        # Sensi rotates on every exchange, so the input token is now spent.
        assert config.refresh_token == "b_rotated"
        assert config.access_token == "b_access"

    async def test_validation_still_reports_a_rejected_token(
        self, hass: HomeAssistant, aioclient_mock
    ) -> None:
        """A 4xx is an auth failure here exactly as it is at runtime."""
        aioclient_mock.post(OAUTH_URL2, status=401)

        with pytest.raises(AuthenticationError):
            await validate_refresh_token(hass, "bad")

    async def test_validation_still_reports_a_transient_failure(
        self, hass: HomeAssistant, aioclient_mock
    ) -> None:
        """A 5xx must not be escalated to reauth."""
        aioclient_mock.post(OAUTH_URL2, status=503)

        with pytest.raises(SensiConnectionError):
            await validate_refresh_token(hass, "token")


class TestIncompleteTokenReply:
    """A 200 reply that is missing fields must not erase the stored sign-in."""

    async def test_reply_without_access_token_is_a_transient_failure(
        self, hass: HomeAssistant, mock_auth_data, aioclient_mock
    ) -> None:
        """No access token: raise, and leave the store untouched."""
        aioclient_mock.post(OAUTH_URL2, json={"error": "temporarily_unavailable"})

        with (
            patch(
                "homeassistant.helpers.storage.Store.async_load",
                return_value=mock_auth_data,
            ),
            patch("homeassistant.helpers.storage.Store.async_save") as mock_save,
            pytest.raises(SensiConnectionError),
        ):
            await refresh_access_token(hass, _ENTRY_ID, "refresh_token_123")

        mock_save.assert_not_called()

    async def test_validation_of_reply_without_access_token_is_cannot_connect(
        self, hass: HomeAssistant, aioclient_mock
    ) -> None:
        """The config flow maps SensiConnectionError to cannot_connect."""
        aioclient_mock.post(OAUTH_URL2, json={"error": "temporarily_unavailable"})

        with pytest.raises(SensiConnectionError):
            await validate_refresh_token(hass, "token")

    @pytest.mark.parametrize(
        "body",
        [
            "<html>Down for maintenance</html>",
            '{"refresh_token": "cut_off_secret", ',
            '["cut_off_secret"]',
            "null",
        ],
        ids=["html", "truncated", "list", "null"],
    )
    async def test_unusable_reply_body_is_a_transient_failure(
        self,
        hass: HomeAssistant,
        mock_auth_data,
        aioclient_mock,
        caplog: pytest.LogCaptureFixture,
        body: str,
    ) -> None:
        """Not a JSON object: raise, save nothing, and do not log the body."""
        aioclient_mock.post(OAUTH_URL2, text=body)

        with (
            patch(
                "homeassistant.helpers.storage.Store.async_load",
                return_value=mock_auth_data,
            ),
            patch("homeassistant.helpers.storage.Store.async_save") as mock_save,
            pytest.raises(SensiConnectionError) as exc_info,
        ):
            await refresh_access_token(hass, _ENTRY_ID, "refresh_token_123")

        mock_save.assert_not_called()
        assert "cut_off_secret" not in str(exc_info.value)
        assert "cut_off_secret" not in caplog.text

    @pytest.mark.parametrize(
        "error",
        [
            aiohttp.ContentTypeError(MagicMock(), ()),
            aiohttp.ClientPayloadError("connection dropped"),
            TimeoutError(),
        ],
        ids=["content-type", "payload", "timeout"],
    )
    async def test_failure_while_reading_the_reply_is_transient(
        self, hass: HomeAssistant, aioclient_mock, error: Exception
    ) -> None:
        """The reply started with a 200, but its body could not be read."""
        aioclient_mock.post(OAUTH_URL2, json={KEY_ACCESS_TOKEN: "new_access"})

        with (
            patch.object(AiohttpClientMockResponse, "json", side_effect=error),
            pytest.raises(SensiConnectionError),
        ):
            await validate_refresh_token(hass, "token")

    async def test_reply_without_refresh_token_keeps_the_sent_one(
        self, hass: HomeAssistant, mock_auth_data, aioclient_mock
    ) -> None:
        """No new refresh token: the one that was sent stays the credential."""
        aioclient_mock.post(
            OAUTH_URL2,
            json={
                KEY_ACCESS_TOKEN: "new_access",
                "expires_in": 3600,
                KEY_USER_ID: "user123",
            },
        )

        with (
            patch(
                "homeassistant.helpers.storage.Store.async_load",
                return_value=mock_auth_data,
            ),
            patch("homeassistant.helpers.storage.Store.async_save") as mock_save,
        ):
            config = await refresh_access_token(hass, _ENTRY_ID, "sent_refresh_token")

        assert config.refresh_token == "sent_refresh_token"
        saved = mock_save.call_args.args[0][STORE_ENTRIES][_ENTRY_ID]
        assert saved[KEY_REFRESH_TOKEN] == "sent_refresh_token"
        assert saved[KEY_ACCESS_TOKEN] == "new_access"

    async def test_validation_of_reply_without_refresh_token_keeps_the_sent_one(
        self, hass: HomeAssistant, aioclient_mock
    ) -> None:
        """Setup gets a usable credential, so no entry is made without one."""
        aioclient_mock.post(
            OAUTH_URL2,
            json={KEY_ACCESS_TOKEN: "new_access", "expires_in": 3600},
        )

        config = await validate_refresh_token(hass, "pasted_token")

        assert config.refresh_token == "pasted_token"

    async def test_reply_without_user_id_keeps_the_stored_one(
        self, hass: HomeAssistant, mock_auth_data, aioclient_mock
    ) -> None:
        """No user_id in the reply: the stored one is not blanked."""
        aioclient_mock.post(
            OAUTH_URL2,
            json={
                KEY_ACCESS_TOKEN: "new_access",
                KEY_REFRESH_TOKEN: "new_refresh",
                "expires_in": 3600,
            },
        )
        stored = {**mock_auth_data, KEY_USER_ID: "user123"}

        with (
            patch(
                "homeassistant.helpers.storage.Store.async_load",
                return_value={STORE_ENTRIES: {_ENTRY_ID: stored}},
            ),
            patch("homeassistant.helpers.storage.Store.async_save") as mock_save,
        ):
            await refresh_access_token(hass, _ENTRY_ID, "refresh_token_123")

        saved = mock_save.call_args.args[0][STORE_ENTRIES][_ENTRY_ID]
        assert saved[KEY_USER_ID] == "user123"
        assert saved[KEY_REFRESH_TOKEN] == "new_refresh"

    async def test_save_does_not_overwrite_user_id_with_none(
        self, hass: HomeAssistant
    ) -> None:
        """async_save_config keeps the stored user_id when given None."""
        config = AuthenticationConfig(
            user_id=None,
            access_token="access",
            expires_at=1.0,
            refresh_token="refresh",
        )

        with (
            patch(
                "homeassistant.helpers.storage.Store.async_load",
                return_value={STORE_ENTRIES: {_ENTRY_ID: {KEY_USER_ID: "user123"}}},
            ),
            patch("homeassistant.helpers.storage.Store.async_save") as mock_save,
        ):
            await async_save_config(hass, _ENTRY_ID, config)

        saved = mock_save.call_args.args[0][STORE_ENTRIES][_ENTRY_ID]
        assert saved[KEY_USER_ID] == "user123"


class TestAsyncSaveConfig:
    """Persisting an accepted credential."""

    async def test_save_writes_every_field_and_keeps_the_rest(
        self, hass: HomeAssistant
    ) -> None:
        """Other entries' records and unrelated keys survive the write."""
        config = AuthenticationConfig(
            user_id="user123",
            access_token="access",
            expires_at=1234567890.0,
            refresh_token="refresh",
        )
        other = {KEY_REFRESH_TOKEN: "other_refresh", KEY_USER_ID: "user456"}

        with (
            patch(
                "homeassistant.helpers.storage.Store.async_load",
                return_value={
                    "device_id": "keep-me",
                    STORE_ENTRIES: {"entry_b": other},
                },
            ),
            patch("homeassistant.helpers.storage.Store.async_save") as mock_save,
        ):
            await async_save_config(hass, _ENTRY_ID, config)

        mock_save.assert_called_once_with(
            {
                "device_id": "keep-me",
                STORE_ENTRIES: {
                    "entry_b": other,
                    _ENTRY_ID: {
                        KEY_ACCESS_TOKEN: "access",
                        KEY_REFRESH_TOKEN: "refresh",
                        KEY_EXPIRES_AT: 1234567890.0,
                        KEY_USER_ID: "user123",
                    },
                },
            }
        )

    async def test_save_handles_an_empty_store(self, hass: HomeAssistant) -> None:
        """A first-time install has nothing on disk yet."""
        config = AuthenticationConfig(
            user_id="user123",
            access_token="access",
            expires_at=1.0,
            refresh_token="refresh",
        )

        with (
            patch("homeassistant.helpers.storage.Store.async_load", return_value=None),
            patch("homeassistant.helpers.storage.Store.async_save") as mock_save,
        ):
            await async_save_config(hass, _ENTRY_ID, config)

        saved = mock_save.call_args.args[0][STORE_ENTRIES][_ENTRY_ID]
        assert saved[KEY_USER_ID] == "user123"


class TestGetStoredConfigAccountGuard:
    """A stored record and the entry's unique_id can disagree.

    These load the single-account record older releases kept, which is the
    one an entry takes over without knowing whose it is; the per-entry record
    is checked the same way (TestPerEntryStore).

    They can disagree, and when they do the credentials on disk are for a
    different Sensi account than the one this entry's devices belong to.
    Connecting anyway brings up the other account's thermostats as new devices
    and takes this entry's offline, with nothing in the log to explain it.
    """

    _STORED = {
        KEY_REFRESH_TOKEN: "refresh",
        KEY_ACCESS_TOKEN: "access",
        KEY_EXPIRES_AT: 1.0,
        KEY_USER_ID: "account_a",
    }

    async def test_a_matching_account_loads(self, hass: HomeAssistant) -> None:
        """The ordinary case is unchanged."""
        with patch(
            "homeassistant.helpers.storage.Store.async_load", return_value=self._STORED
        ):
            config = await get_stored_config(hass, _ENTRY_ID, "account_a")

        assert config.user_id == "account_a"
        assert config.refresh_token == "refresh"

    async def test_a_mismatched_account_is_refused(self, hass: HomeAssistant) -> None:
        """AuthenticationError, which async_setup_entry turns into reauth."""
        with (
            patch(
                "homeassistant.helpers.storage.Store.async_load",
                return_value=self._STORED,
            ),
            pytest.raises(AuthenticationError) as context,
        ):
            await get_stored_config(hass, _ENTRY_ID, "account_b")

        assert "different Sensi account" in str(context.value)

    @pytest.mark.parametrize(
        ("expected_user_id", "stored_user_id"),
        [
            (None, "account_a"),
            ("account_a", None),
            (None, None),
            ("someone@example.com", "account_a"),
        ],
        ids=["no_unique_id", "no_stored_user_id", "neither", "keyed_by_login"],
    )
    async def test_an_absent_id_cannot_verify_and_does_not_refuse(
        self, hass: HomeAssistant, expected_user_id, stored_user_id
    ) -> None:
        """Absent is "cannot verify", not "does not match".

        Older installations stored no user_id, and an entry created before
        unique_ids were set has none either. Refusing those would lock out a
        working install on an upgrade.

        An entry upstream v1.0.0 to v1.2.8 keyed by the login username is the
        same case wearing a value: its unique_id is not a user_id, so there is
        nothing to compare. Refusing it locked those installs out at the
        first token refresh after the upgrade, since that is what writes the
        user_id the comparison then failed against (#220).
        """
        stored = {**self._STORED, KEY_USER_ID: stored_user_id}

        with patch(
            "homeassistant.helpers.storage.Store.async_load", return_value=stored
        ):
            config = await get_stored_config(hass, _ENTRY_ID, expected_user_id)

        assert config.refresh_token == "refresh"
        # What the caller re-keys the entry from.
        assert config.user_id == stored_user_id

    async def test_a_missing_refresh_token_still_raises(
        self, hass: HomeAssistant
    ) -> None:
        """The pre-existing guard is unaffected by the new one."""
        with (
            patch("homeassistant.helpers.storage.Store.async_load", return_value={}),
            pytest.raises(AuthenticationError),
        ):
            await get_stored_config(hass, _ENTRY_ID, "account_a")

    async def test_an_absent_store_raises_rather_than_crashing(
        self, hass: HomeAssistant
    ) -> None:
        """Nothing saved yet: async_load returns None, not an empty dict."""
        with (
            patch("homeassistant.helpers.storage.Store.async_load", return_value=None),
            pytest.raises(AuthenticationError) as context,
        ):
            await get_stored_config(hass, _ENTRY_ID, "account_a")

        assert "missing refresh_token" in str(context.value)


class TestIsUserId:
    """What tells a user_id-keyed entry from the two older generations.

    Upstream keyed entries by the login username until v1.2.8 and by nothing
    until v1.4.1. A Sensi login is an email address and a user_id is the
    separate value the token endpoint returns, so the "@" is the tell.
    """

    @pytest.mark.parametrize("unique_id", ["12345", "user123", "e2e_user"])
    def test_a_user_id(self, unique_id: str) -> None:
        """The value this fork and upstream v1.4.2+ write."""
        assert is_user_id(unique_id) is True

    @pytest.mark.parametrize(
        "unique_id",
        [None, "", "someone@example.com"],
        ids=["none", "empty", "login"],
    )
    def test_not_a_user_id(self, unique_id: str | None) -> None:
        """No unique_id, or the login upstream v1.0.0 to v1.2.8 used as one."""
        assert is_user_id(unique_id) is False


class TestTokenPostDoesNotFollowRedirects:
    """The refresh POST carries a refresh token and the client secret.

    Following a redirect resends both to wherever the response points, and
    307/308 preserve the method and body precisely so that they do. #115.

    The two halves are tested separately on purpose. `aioclient_mock` accepts
    `allow_redirects` and then discards it -- it never follows a redirect
    whatever the caller asked for -- so a test that mocks a 302 and asserts an
    error passes just as happily with the flag deleted. Only the first test
    below can fail when the flag goes missing, and only the rest can fail when
    the handling does.
    """

    @staticmethod
    def _session_returning(status: int, payload: dict | None = None) -> MagicMock:
        """Build a stand-in session whose post() records how it was called."""
        response = MagicMock()
        response.status = status
        response.json = AsyncMock(return_value=payload or {})
        session = MagicMock()
        session.post = AsyncMock(return_value=response)
        return session

    async def test_the_post_is_made_with_redirects_disabled(
        self, hass: HomeAssistant, mock_auth_data
    ) -> None:
        """The flag itself, asserted on the call rather than on the outcome."""
        session = self._session_returning(
            200,
            {
                KEY_ACCESS_TOKEN: "new_access",
                KEY_REFRESH_TOKEN: "new_refresh",
                KEY_USER_ID: "user-1",
                "expires_in": 3600,
            },
        )

        with (
            patch(
                "homeassistant.helpers.aiohttp_client.async_get_clientsession",
                return_value=session,
            ),
            patch(
                "homeassistant.helpers.storage.Store.async_load",
                return_value=mock_auth_data,
            ),
            patch("homeassistant.helpers.storage.Store.async_save"),
        ):
            await refresh_access_token(hass, _ENTRY_ID, "refresh_token_123")

        session.post.assert_called_once()
        assert session.post.call_args.kwargs["allow_redirects"] is False

    @pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
    async def test_a_redirect_fails_closed(
        self, hass: HomeAssistant, mock_auth_data, aioclient_mock, status: int
    ) -> None:
        """Every redirect shape, including the two that would resend the body."""
        aioclient_mock.post(OAUTH_URL2, status=status)

        with (
            patch(
                "homeassistant.helpers.storage.Store.async_load",
                return_value=mock_auth_data,
            ),
            pytest.raises(SensiConnectionError, match="redirect"),
        ):
            await refresh_access_token(hass, _ENTRY_ID, "refresh_token_123")

    async def test_a_redirect_is_not_treated_as_a_bad_token(
        self, hass: HomeAssistant, mock_auth_data, aioclient_mock
    ) -> None:
        """It must not send the user to reauth.

        The stored token is not what is wrong when the endpoint redirects, so
        asking the user to paste a new one would be asking them to fix
        something that is not broken -- and would not fix it.
        """
        aioclient_mock.post(OAUTH_URL2, status=302)

        with (
            patch(
                "homeassistant.helpers.storage.Store.async_load",
                return_value=mock_auth_data,
            ),
            pytest.raises(SensiConnectionError) as caught,
        ):
            await refresh_access_token(hass, _ENTRY_ID, "refresh_token_123")

        # The two are unrelated classes, so the raises() above already implies
        # this. Asserting it is what records *why* the type was chosen: the
        # reauth flow keys off AuthenticationError.
        assert not isinstance(caught.value, AuthenticationError)

    async def test_a_redirect_leaves_the_stored_credentials_alone(
        self, hass: HomeAssistant, mock_auth_data, aioclient_mock
    ) -> None:
        """Failing closed must not also clobber the working token on disk."""
        aioclient_mock.post(OAUTH_URL2, status=307)

        with (
            patch(
                "homeassistant.helpers.storage.Store.async_load",
                return_value=mock_auth_data,
            ),
            patch("homeassistant.helpers.storage.Store.async_save") as saved,
            pytest.raises(SensiConnectionError),
        ):
            await refresh_access_token(hass, _ENTRY_ID, "refresh_token_123")

        saved.assert_not_called()

    async def test_the_redirect_path_logs_no_credential(
        self,
        hass: HomeAssistant,
        mock_auth_data,
        aioclient_mock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Acceptance criterion 3, checked rather than asserted in prose.

        The Location header is not logged either: if the endpoint is
        compromised that value is attacker-chosen, and the status says enough.
        """
        refresh_token = "refresh_token_123"
        aioclient_mock.post(
            OAUTH_URL2, status=302, headers={"Location": "https://evil.invalid/token"}
        )

        with (
            caplog.at_level("DEBUG"),
            patch(
                "homeassistant.helpers.storage.Store.async_load",
                return_value=mock_auth_data,
            ),
            pytest.raises(SensiConnectionError),
        ):
            await refresh_access_token(hass, _ENTRY_ID, refresh_token)

        assert refresh_token not in caplog.text
        assert CLIENT_SECRET2 not in caplog.text
        assert "evil.invalid" not in caplog.text
        # It still has to say what happened.
        assert "redirect" in caplog.text
        assert "302" in caplog.text


@pytest.mark.parametrize("supplied", [True, False], ids=["supplied", "stored"])
async def test_a_token_refresh_logs_no_part_of_any_token(
    hass: HomeAssistant,
    hass_storage: dict,
    aioclient_mock,
    caplog: pytest.LogCaptureFixture,
    supplied: bool,
) -> None:
    """A debug log gets shared, so not even the end of a token goes into it."""
    sent, new_access, new_refresh = "sent_QJ7Z", "access_VK3X", "next_HW8Y"
    _put_store(hass_storage, {STORE_ENTRIES: {_ENTRY_ID: {KEY_REFRESH_TOKEN: sent}}})
    aioclient_mock.post(
        OAUTH_URL2,
        json={KEY_ACCESS_TOKEN: new_access, KEY_REFRESH_TOKEN: new_refresh},
    )

    with caplog.at_level("DEBUG"):
        await refresh_access_token(hass, _ENTRY_ID, sent if supplied else None)

    # Only the integration's records: the test harness's storage mock logs
    # everything it is asked to write.
    logged = "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name.startswith("custom_components.sensi")
    )
    assert "Getting access token using refresh_token=<redacted>" in logged
    for token in (sent, new_access, new_refresh):
        assert token[-4:] not in logged


def _put_store(hass_storage: dict, data: dict) -> None:
    """Put `data` on disk as the integration's store."""
    hass_storage[SENSI_DOMAIN] = {
        "version": STORAGE_VERSION,
        "minor_version": 1,
        "key": SENSI_DOMAIN,
        "data": data,
    }


def _stored(hass_storage: dict) -> dict:
    """Return what is on disk in the integration's store."""
    return hass_storage[SENSI_DOMAIN]["data"]


def _config(user_id: str | None, refresh_token: str) -> AuthenticationConfig:
    """Return a validated credential for `user_id`."""
    return AuthenticationConfig(
        user_id=user_id,
        access_token=f"access_for_{refresh_token}",
        expires_at=1234567890.0,
        refresh_token=refresh_token,
    )


def test_record_without_user_id_omits_the_field() -> None:
    """A missing account identifier is not written as a stored value."""
    record = _record_from_config(_config(None, "refresh"), None)
    assert KEY_USER_ID not in record


def test_pending_claimants_includes_uninitialized_flows(hass: HomeAssistant) -> None:
    """A flow still setting up can already own a parked account record."""
    flow = {"flow_id": "flow_a", "context": {"unique_id": "account_a"}}

    def progress(handler, include_uninitialized=False, match_context=None):
        return [flow] if include_uninitialized else []

    with patch.object(hass.config_entries.flow, "async_progress_by_handler", progress):
        assert pending_claimants(hass) == {"account_a"}


class TestPerEntryStore:
    """Each config entry has its own record in the store.

    The store used to hold a single record for the whole integration, so a
    second config entry would have overwritten the first one's tokens. These
    run against Home Assistant's own store, not a mocked load, so what one
    call writes is what the next one reads.
    """

    async def test_two_entries_keep_their_own_tokens(
        self, hass: HomeAssistant, hass_storage
    ) -> None:
        """Saving one entry's credentials leaves the other's record alone."""
        await async_save_config(hass, "entry_a", _config("account_a", "refresh_a"))
        await async_save_config(hass, "entry_b", _config("account_b", "refresh_b"))

        config_a = await get_stored_config(hass, "entry_a", "account_a")
        config_b = await get_stored_config(hass, "entry_b", "account_b")

        assert config_a.refresh_token == "refresh_a"
        assert config_b.refresh_token == "refresh_b"
        assert set(_stored(hass_storage)[STORE_ENTRIES]) == {"entry_a", "entry_b"}

    async def test_concurrent_saves_both_survive(
        self, hass: HomeAssistant, hass_storage
    ) -> None:
        """Two entries saving at once each keep their record.

        Every save loads the whole store and writes it back. Without the
        lock, the second write would carry a copy loaded before the first
        one landed, and drop it. The load yields once here so the two saves
        really do interleave, as they would with a disk read in between.
        """
        load = storage.Store.async_load

        async def yielding_load(store: storage.Store) -> dict | None:
            """Load as usual, then let the other save run."""
            data = await load(store)
            await asyncio.sleep(0)
            return data

        with patch.object(storage.Store, "async_load", yielding_load):
            await asyncio.gather(
                async_save_config(hass, "entry_a", _config("account_a", "refresh_a")),
                async_save_config(hass, "entry_b", _config("account_b", "refresh_b")),
            )

        entries = _stored(hass_storage)[STORE_ENTRIES]
        assert entries["entry_a"][KEY_REFRESH_TOKEN] == "refresh_a"
        assert entries["entry_b"][KEY_REFRESH_TOKEN] == "refresh_b"

    async def test_a_refresh_rotates_only_its_own_entry(
        self, hass: HomeAssistant, hass_storage, aioclient_mock
    ) -> None:
        """Rotated tokens go to the refreshing entry's record."""
        await async_save_config(hass, "entry_a", _config("account_a", "refresh_a"))
        await async_save_config(hass, "entry_b", _config("account_b", "refresh_b"))
        aioclient_mock.post(
            OAUTH_URL2,
            json={
                KEY_ACCESS_TOKEN: "rotated_access",
                KEY_REFRESH_TOKEN: "rotated_refresh",
                "expires_in": 3600,
                KEY_USER_ID: "account_a",
            },
        )

        await refresh_access_token(hass, "entry_a")

        posted = aioclient_mock.mock_calls[0][2]
        assert posted[KEY_REFRESH_TOKEN] == "refresh_a"
        entries = _stored(hass_storage)[STORE_ENTRIES]
        assert entries["entry_a"][KEY_REFRESH_TOKEN] == "rotated_refresh"
        assert entries["entry_b"][KEY_REFRESH_TOKEN] == "refresh_b"

    async def test_a_refresh_without_an_entry_stores_nothing(
        self, hass: HomeAssistant, aioclient_mock
    ) -> None:
        """No entry, no exchange: the rotated token would have nowhere to go.

        Sensi spends the sent refresh token on every exchange, so refreshing
        without keeping the reply would leave nothing that still works.
        """
        with pytest.raises(ValueError, match="config entry"):
            await refresh_access_token(hass, None, "refresh_token_123")

        assert aioclient_mock.call_count == 0

    async def test_another_accounts_record_is_refused(
        self, hass: HomeAssistant, hass_storage
    ) -> None:
        """The account guard applies to the entry's own record too."""
        await async_save_config(hass, "entry_a", _config("account_a", "refresh_a"))

        with pytest.raises(AuthenticationError, match="different Sensi account"):
            await get_stored_config(hass, "entry_a", "account_b")

    async def test_an_entry_without_a_record_does_not_read_another(
        self, hass: HomeAssistant, hass_storage
    ) -> None:
        """A record belongs to one entry; no other entry falls back to it."""
        await async_save_config(hass, "entry_a", _config("account_a", "refresh_a"))

        with pytest.raises(AuthenticationError, match="missing refresh_token"):
            await get_stored_config(hass, "entry_b", "account_b")

    async def test_a_new_entry_claims_the_tokens_its_flow_parked(
        self, hass: HomeAssistant, hass_storage
    ) -> None:
        """The config flow saves before the entry exists; setup moves it over.

        The flow cannot know the entry_id Home Assistant will assign, so it
        parks the tokens under the account's user_id. The entry, created with
        that user_id as its unique_id, takes them on its first load and the
        parked copy is gone.
        """
        await async_save_pending_config(hass, _config("account_a", "refresh_a"))
        assert "account_a" in _stored(hass_storage)[STORE_PENDING]

        config = await get_stored_config(hass, "entry_a", "account_a")

        assert config.refresh_token == "refresh_a"
        stored = _stored(hass_storage)
        assert STORE_PENDING not in stored
        assert stored[STORE_ENTRIES]["entry_a"][KEY_REFRESH_TOKEN] == "refresh_a"

    async def test_parked_tokens_are_not_claimed_by_another_account(
        self, hass: HomeAssistant, hass_storage
    ) -> None:
        """Only the entry keyed by the parked account's user_id claims them."""
        await async_save_pending_config(hass, _config("account_a", "refresh_a"))

        with pytest.raises(AuthenticationError):
            await get_stored_config(hass, "entry_b", "account_b")

        assert "account_a" in _stored(hass_storage)[STORE_PENDING]

    async def test_claiming_leaves_other_parked_tokens(
        self, hass: HomeAssistant, hass_storage
    ) -> None:
        """An entry takes only its own account's parked record."""
        _put_store(
            hass_storage,
            {
                STORE_PENDING: {
                    account: {KEY_REFRESH_TOKEN: token, KEY_USER_ID: account}
                    for account, token in (
                        ("account_a", "refresh_a"),
                        ("account_b", "refresh_b"),
                    )
                }
            },
        )

        await get_stored_config(hass, "entry_a", "account_a")

        pending = _stored(hass_storage)[STORE_PENDING]
        assert set(pending) == {"account_b"}
        assert pending["account_b"][KEY_REFRESH_TOKEN] == "refresh_b"

    async def test_loading_an_empty_store_saves_nothing(
        self, hass: HomeAssistant, hass_storage
    ) -> None:
        """With nothing to move, no empty record is written."""
        with pytest.raises(AuthenticationError, match="missing refresh_token"):
            await get_stored_config(hass, "entry_a", "account_a")

        assert SENSI_DOMAIN not in hass_storage

    async def test_existing_record_without_refresh_token_is_rejected(
        self, hass: HomeAssistant, hass_storage
    ) -> None:
        """A partial per-entry record raises the intended authentication error."""
        _put_store(
            hass_storage, {STORE_ENTRIES: {"entry_a": {KEY_USER_ID: "account_a"}}}
        )

        with pytest.raises(AuthenticationError, match="missing refresh_token"):
            await get_stored_config(hass, "entry_a", "account_a")

    async def test_the_old_single_record_moves_under_the_entry(
        self, hass: HomeAssistant, hass_storage, mock_auth_data
    ) -> None:
        """An install from an earlier release keeps working, once migrated.

        The top-level record those releases wrote becomes the entry's own,
        and the top-level copy is removed so only one copy of the token
        stays on disk.
        """
        _put_store(hass_storage, {**mock_auth_data, "device_id": "keep-me"})

        config = await get_stored_config(hass, "entry_a", mock_auth_data[KEY_USER_ID])

        assert config.refresh_token == mock_auth_data[KEY_REFRESH_TOKEN]
        assert config.user_id == mock_auth_data[KEY_USER_ID]
        assert _stored(hass_storage) == {
            "device_id": "keep-me",
            STORE_ENTRIES: {"entry_a": mock_auth_data},
        }

        # Once moved, the entry reads its own record.
        again = await get_stored_config(hass, "entry_a", mock_auth_data[KEY_USER_ID])
        assert again == config

    async def test_the_old_record_for_another_account_is_left_alone(
        self, hass: HomeAssistant, hass_storage, mock_auth_data
    ) -> None:
        """A mismatched old record is refused and not taken over."""
        _put_store(hass_storage, dict(mock_auth_data))

        with pytest.raises(AuthenticationError, match="different Sensi account"):
            await get_stored_config(hass, "entry_a", "account_b")

        assert _stored(hass_storage) == mock_auth_data

    async def test_saving_deletes_another_accounts_old_record(
        self, hass: HomeAssistant, hass_storage, mock_auth_data
    ) -> None:
        """After reauth the refused old record does not stay on disk."""
        _put_store(hass_storage, {**mock_auth_data, "device_id": "keep-me"})

        await async_save_config(hass, "entry_a", _config("account_b", "refresh_b"))

        stored = _stored(hass_storage)
        assert set(stored) == {"device_id", STORE_ENTRIES}
        assert stored[STORE_ENTRIES]["entry_a"][KEY_REFRESH_TOKEN] == "refresh_b"

    async def test_claiming_deletes_another_accounts_old_record(
        self, hass: HomeAssistant, hass_storage, mock_auth_data
    ) -> None:
        """A new entry taking its parked tokens clears the old record too."""
        _put_store(hass_storage, dict(mock_auth_data))
        await async_save_pending_config(hass, _config("account_b", "refresh_b"))

        await get_stored_config(hass, "entry_a", "account_b")

        assert set(_stored(hass_storage)) == {STORE_ENTRIES}

    @pytest.mark.parametrize("has_record", [True, False])
    async def test_removing_an_entry_deletes_the_old_record(
        self, hass: HomeAssistant, hass_storage, mock_auth_data, has_record: bool
    ) -> None:
        """Removal leaves no top-level token, with or without an own record."""
        entries = {"entry_a": dict(mock_auth_data)} if has_record else {}
        _put_store(hass_storage, {**mock_auth_data, STORE_ENTRIES: entries})

        await async_remove_config(hass, "entry_a")

        assert _stored(hass_storage) == {STORE_ENTRIES: {}}

    @pytest.mark.parametrize("remove", [True, False], ids=["remove", "save"])
    async def test_an_old_record_another_entry_can_take_over_is_kept(
        self, hass: HomeAssistant, hass_storage, mock_auth_data, remove: bool
    ) -> None:
        """An entry that has not loaded yet does not lose its credentials."""
        MockConfigEntry(
            domain=SENSI_DOMAIN,
            entry_id="entry_b",
            unique_id=mock_auth_data[KEY_USER_ID],
        ).add_to_hass(hass)
        _put_store(hass_storage, dict(mock_auth_data))
        await async_save_config(hass, "entry_a", _config("account_a", "refresh_a"))

        if remove:
            await async_remove_config(hass, "entry_a")

        config = await get_stored_config(hass, "entry_b", mock_auth_data[KEY_USER_ID])
        assert config.refresh_token == mock_auth_data[KEY_REFRESH_TOKEN]

    @pytest.mark.parametrize("remove", [True, False], ids=["remove", "save"])
    @pytest.mark.parametrize(
        ("unique_id", "has_record"),
        [("account_b", False), (None, True)],
        ids=["another-account", "has-own-record"],
    )
    async def test_an_old_record_no_other_entry_can_take_over_is_deleted(
        self,
        hass: HomeAssistant,
        hass_storage,
        mock_auth_data,
        unique_id: str | None,
        has_record: bool,
        remove: bool,
    ) -> None:
        """Another registered entry keeps the old token only if it can use it.

        `None` stands for the old record's own account, so that only the
        other entry's record rules it out.
        """
        MockConfigEntry(
            domain=SENSI_DOMAIN,
            entry_id="entry_b",
            unique_id=unique_id or mock_auth_data[KEY_USER_ID],
        ).add_to_hass(hass)
        entries = {"entry_b": dict(mock_auth_data)} if has_record else {}
        _put_store(hass_storage, {**mock_auth_data, STORE_ENTRIES: entries})

        if remove:
            await async_remove_config(hass, "entry_a")
        else:
            await async_save_config(hass, "entry_a", _config("account_a", "refresh_a"))

        stored = _stored(hass_storage)
        assert set(stored) == {STORE_ENTRIES}
        assert set(stored[STORE_ENTRIES]) == set(entries) | (
            set() if remove else {"entry_a"}
        )

    async def test_the_removed_entry_cannot_keep_the_old_record(
        self, hass: HomeAssistant, hass_storage, mock_auth_data
    ) -> None:
        """An entry still registered while being removed does not count."""
        MockConfigEntry(
            domain=SENSI_DOMAIN,
            entry_id="entry_a",
            unique_id=mock_auth_data[KEY_USER_ID],
        ).add_to_hass(hass)
        _put_store(hass_storage, dict(mock_auth_data))

        await async_remove_config(hass, "entry_a")

        assert _stored(hass_storage) == {STORE_ENTRIES: {}}

    @pytest.mark.parametrize("kept", [True, False], ids=["kept", "deleted"])
    async def test_removal_reports_whether_the_old_record_was_deleted(
        self, hass: HomeAssistant, mock_auth_data, kept: bool
    ) -> None:
        """Removal saves the store only for a change, so the answer is exact."""
        if kept:
            MockConfigEntry(
                domain=SENSI_DOMAIN,
                entry_id="entry_b",
                unique_id=mock_auth_data[KEY_USER_ID],
            ).add_to_hass(hass)
        data = dict(mock_auth_data)
        deleted = not kept

        assert _drop_orphaned_legacy_record(hass, data, "entry_a") is deleted
        assert (KEY_REFRESH_TOKEN in data) is kept

    async def test_no_legacy_record_reports_no_change(
        self, hass: HomeAssistant
    ) -> None:
        """Callers can rely on the exact boolean when there is no old record."""
        assert _drop_orphaned_legacy_record(hass, {}, "entry_a") is False

    async def test_removing_an_unloaded_entry_deletes_its_parked_tokens(
        self, hass: HomeAssistant, hass_storage
    ) -> None:
        """Tokens the removed entry never claimed do not stay on disk."""
        # Home Assistant still lists the entry while it is being removed.
        MockConfigEntry(
            domain=SENSI_DOMAIN, entry_id="entry_a", unique_id="account_a"
        ).add_to_hass(hass)
        await async_save_pending_config(hass, _config("account_a", "refresh_a"))

        await async_remove_config(hass, "entry_a")

        assert _stored(hass_storage) == {STORE_ENTRIES: {}}

    @pytest.mark.parametrize("pending_save", [True, False], ids=["pending", "entry"])
    async def test_saving_deletes_parked_tokens_nothing_can_claim(
        self, hass: HomeAssistant, hass_storage, pending_save: bool
    ) -> None:
        """A creation aborted after its save is cleaned up by the next one."""
        await async_save_pending_config(hass, _config("account_a", "refresh_a"))

        if pending_save:
            await async_save_pending_config(hass, _config("account_b", "refresh_b"))
            assert set(_stored(hass_storage)[STORE_PENDING]) == {"account_b"}
        else:
            await async_save_config(hass, "entry_b", _config("account_b", "refresh_b"))
            assert STORE_PENDING not in _stored(hass_storage)

    @pytest.mark.parametrize("user_id", ["account_a", None], ids=["user-id", "none"])
    async def test_parked_tokens_an_entry_can_claim_are_kept(
        self, hass: HomeAssistant, user_id: str | None
    ) -> None:
        """Another entry saving leaves an unloaded entry's tokens alone."""
        MockConfigEntry(
            domain=SENSI_DOMAIN, entry_id="entry_a", unique_id=user_id
        ).add_to_hass(hass)
        await async_save_pending_config(hass, _config(user_id, "refresh_a"))

        await async_save_config(hass, "entry_b", _config("account_b", "refresh_b"))
        await async_remove_config(hass, "entry_b")

        config = await get_stored_config(hass, "entry_a", user_id)
        assert config.refresh_token == "refresh_a"

    @pytest.mark.parametrize(
        ("source", "context", "kept"),
        [
            (SOURCE_USER, {"unique_id": "account_a"}, True),
            (SOURCE_USER, {}, False),
            (SOURCE_REAUTH, {"unique_id": "account_a"}, False),
        ],
        ids=["user-flow", "no-account-yet", "reauth-flow"],
    )
    async def test_only_an_open_user_flow_keeps_parked_tokens(
        self,
        hass: HomeAssistant,
        hass_storage,
        source: str,
        context: dict,
        kept: bool,
    ) -> None:
        """A flow that parked tokens has no entry yet, and must not lose them."""
        await async_save_pending_config(hass, _config("account_a", "refresh_a"))
        flow = {"flow_id": "flow_a", "context": {"source": source, **context}}

        def progress(handler, include_uninitialized=False, match_context=None):
            """Return the one open flow, if it matches."""
            matches = match_context.items() <= flow["context"].items()
            return [flow] if matches else []

        with patch.object(
            hass.config_entries.flow, "async_progress_by_handler", progress
        ):
            await async_save_config(hass, "entry_b", _config("account_b", "refresh_b"))

        assert (STORE_PENDING in _stored(hass_storage)) is kept

    async def test_removing_an_entry_with_nothing_stored_saves_nothing(
        self, hass: HomeAssistant, hass_storage
    ) -> None:
        """With nothing to delete, the store is not written."""
        await async_remove_config(hass, "entry_a")

        assert SENSI_DOMAIN not in hass_storage

    async def test_removing_an_entry_deletes_its_record(
        self, hass: HomeAssistant, hass_storage
    ) -> None:
        """A removed account leaves no refresh token behind."""
        await async_save_config(hass, "entry_a", _config("account_a", "refresh_a"))
        await async_save_config(hass, "entry_b", _config("account_b", "refresh_b"))

        await async_remove_config(hass, "entry_a")

        assert set(_stored(hass_storage)[STORE_ENTRIES]) == {"entry_b"}
