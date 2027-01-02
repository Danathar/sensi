"""Tests for Sensi config flow."""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
import voluptuous as vol

from custom_components.sensi.auth import (
    OAUTH_URL2,
    STORE_PENDING,
    AuthenticationConfig,
    AuthenticationError,
    SensiConnectionError,
    get_stored_config,
)
from custom_components.sensi.config_flow import (
    AUTH_DATA_SCHEMA,
    LoginResponse,
    SensiFlowHandler,
)
from custom_components.sensi.const import CONFIG_REFRESH_TOKEN, SENSI_DOMAIN, SENSI_NAME
from homeassistant import config_entries
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

STRINGS_FILES = (
    Path(__file__).parents[1] / "custom_components" / "sensi" / "strings.json",
    Path(__file__).parents[1]
    / "custom_components"
    / "sensi"
    / "translations"
    / "en.json",
)


class TestLoginResponse:
    """Test cases for LoginResponse dataclass."""

    def test_login_response_success(self):
        """Test LoginResponse with successful login."""
        config = AuthenticationConfig(
            refresh_token="test_token",
            access_token="access_token",
            expires_at=12345,
            user_id="user123",
        )
        response = LoginResponse(errors=None, config=config)

        assert response.errors is None
        assert response.config == config

    def test_login_response_error(self):
        """Test LoginResponse with error."""
        response = LoginResponse(
            errors={"base": "invalid_auth"},
            config=None,
        )

        assert response.errors == {"base": "invalid_auth"}
        assert response.config is None

    def test_login_response_multiple_errors(self):
        """Test LoginResponse with multiple errors."""
        response = LoginResponse(
            errors={"base": "invalid_auth", "refresh_token": "Required"},
            config=None,
        )

        assert "base" in response.errors
        assert "refresh_token" in response.errors


class TestAuthDataSchema:
    """Test cases for AUTH_DATA_SCHEMA."""

    def test_auth_schema_valid_input(self):
        """Test AUTH_DATA_SCHEMA with valid input."""
        valid_data = {CONFIG_REFRESH_TOKEN: "test_token"}
        result = AUTH_DATA_SCHEMA(valid_data)

        assert result == valid_data

    def test_auth_schema_missing_refresh_token(self):
        """Test AUTH_DATA_SCHEMA with missing refresh token."""
        with pytest.raises(vol.MultipleInvalid):
            AUTH_DATA_SCHEMA({})

    def test_auth_schema_extra_fields_ignored(self):
        """Test AUTH_DATA_SCHEMA rejects extra fields."""
        data = {
            CONFIG_REFRESH_TOKEN: "test_token",
            "extra_field": "extra_value",
        }
        # Schema should reject extra fields by default
        with pytest.raises(vol.MultipleInvalid):
            AUTH_DATA_SCHEMA(data)


class TestSensiFlowHandler:
    """Test cases for SensiFlowHandler config flow."""

    def test_flow_handler_version(self):
        """Test SensiFlowHandler has correct version."""
        assert SensiFlowHandler.VERSION == 1

    @pytest.mark.asyncio
    async def test_try_login_success(self, hass: HomeAssistant):
        """Test _try_login with successful authentication."""
        handler = SensiFlowHandler()
        handler.hass = hass

        config = AuthenticationConfig(refresh_token="test_token")
        new_config = AuthenticationConfig(
            refresh_token="test_token",
            access_token="new_access_token",
            expires_at=12345,
            user_id="user123",
        )

        with patch(
            "custom_components.sensi.config_flow.validate_refresh_token"
        ) as mock_refresh:
            mock_refresh.return_value = new_config
            result = await handler._try_login(config)  # noqa: SLF001

        assert result.errors is None
        assert result.config == new_config

    @pytest.mark.asyncio
    async def test_try_login_connection_error(self, hass: HomeAssistant):
        """Test _try_login with connection error."""
        handler = SensiFlowHandler()
        handler.hass = hass

        config = AuthenticationConfig(refresh_token="test_token")

        with patch(
            "custom_components.sensi.config_flow.validate_refresh_token"
        ) as mock_refresh:
            mock_refresh.side_effect = SensiConnectionError("Connection failed")
            result = await handler._try_login(config)  # noqa: SLF001

        assert result.errors == {"base": "cannot_connect"}
        assert result.config is None

    @pytest.mark.asyncio
    async def test_try_login_unreadable_reply(
        self, hass: HomeAssistant, aioclient_mock
    ):
        """A 200 reply that is not JSON reads as a connection problem."""
        handler = SensiFlowHandler()
        handler.hass = hass
        aioclient_mock.post(OAUTH_URL2, text="<html>Down for maintenance</html>")

        result = await handler._try_login(  # noqa: SLF001
            AuthenticationConfig(refresh_token="test_token")
        )

        assert result.errors == {"base": "cannot_connect"}
        assert result.config is None

    @pytest.mark.asyncio
    async def test_try_login_authentication_error(self, hass: HomeAssistant):
        """Test _try_login with authentication error."""
        handler = SensiFlowHandler()
        handler.hass = hass

        config = AuthenticationConfig(refresh_token="invalid_token")

        with patch(
            "custom_components.sensi.config_flow.validate_refresh_token"
        ) as mock_refresh:
            mock_refresh.side_effect = AuthenticationError("Invalid credentials")
            result = await handler._try_login(config)  # noqa: SLF001

        assert result.errors == {"base": "invalid_auth"}
        assert result.config is None

    @pytest.mark.asyncio
    async def test_try_login_generic_exception(self, hass: HomeAssistant):
        """Test _try_login with generic exception."""
        handler = SensiFlowHandler()
        handler.hass = hass

        config = AuthenticationConfig(refresh_token="test_token")

        with patch(
            "custom_components.sensi.config_flow.validate_refresh_token"
        ) as mock_refresh:
            mock_refresh.side_effect = ValueError("Unexpected error")
            result = await handler._try_login(config)  # noqa: SLF001

        assert result.errors == {"base": "unknown"}
        assert result.config is None

    @pytest.mark.asyncio
    async def test_async_step_user_no_input(self, hass: HomeAssistant):
        """Test async_step_user with no user input."""
        handler = SensiFlowHandler()
        handler.hass = hass

        result = await handler.async_step_user(None)

        assert result["type"] == "form"
        assert result["step_id"] == "user"
        assert result["data_schema"] == AUTH_DATA_SCHEMA

    @pytest.mark.asyncio
    async def test_async_step_user_successful_login(self, hass: HomeAssistant):
        """Test async_step_user with successful login."""
        handler = SensiFlowHandler()
        handler.hass = hass

        user_input = {CONFIG_REFRESH_TOKEN: "test_token"}
        new_config = AuthenticationConfig(
            refresh_token="test_token",
            access_token="access_token",
            expires_at=12345,
            user_id="user123",
        )

        with (
            patch.object(handler, "_try_login") as mock_login,
            patch.object(handler, "async_set_unique_id") as mock_unique_id,
            patch.object(handler, "_abort_if_unique_id_configured") as mock_abort,
            patch.object(handler, "async_create_entry") as mock_create,
        ):
            mock_login.return_value = LoginResponse(errors=None, config=new_config)
            mock_unique_id.return_value = None
            mock_abort.return_value = None
            mock_create.return_value = {"type": "create_entry"}

            await handler.async_step_user(user_input)

            mock_login.assert_called_once()
            mock_unique_id.assert_called_once_with("user123")
            mock_abort.assert_called_once()
            mock_create.assert_called_once_with(title=SENSI_NAME, data={})

    @pytest.mark.asyncio
    async def test_async_step_user_login_failure(self, hass: HomeAssistant):
        """Test async_step_user with login failure."""
        handler = SensiFlowHandler()
        handler.hass = hass

        user_input = {CONFIG_REFRESH_TOKEN: "invalid_token"}

        with (
            patch.object(handler, "_try_login") as mock_login,
            patch.object(handler, "async_show_form") as mock_form,
        ):
            mock_login.return_value = LoginResponse(
                errors={"base": "invalid_auth"}, config=None
            )
            mock_form.return_value = {
                "type": "form",
                "errors": {"base": "invalid_auth"},
            }

            await handler.async_step_user(user_input)

            mock_login.assert_called_once()
            mock_form.assert_called_once()

    @staticmethod
    def _reauth_handler(
        hass: HomeAssistant, entry: MockConfigEntry
    ) -> SensiFlowHandler:
        """Return a handler in the context Home Assistant starts reauth with."""
        handler = SensiFlowHandler()
        handler.hass = hass
        handler.context = {
            "source": config_entries.SOURCE_REAUTH,
            "entry_id": entry.entry_id,
            "unique_id": entry.unique_id,
        }
        return handler

    @pytest.mark.asyncio
    async def test_async_step_reauth(self, hass: HomeAssistant):
        """Test async_step_reauth."""
        handler = SensiFlowHandler()
        handler.hass = hass
        handler.context = {"entry_id": "test_entry", "unique_id": "user123"}

        with patch.object(handler, "async_step_reauth_confirm") as mock_reauth_confirm:
            mock_reauth_confirm.return_value = {
                "type": "form",
                "step_id": "reauth_confirm",
            }

            await handler.async_step_reauth({"refresh_token": "token"})

            mock_reauth_confirm.assert_called_once()

    @pytest.mark.asyncio
    async def test_async_step_reauth_confirm_no_input(self, hass: HomeAssistant):
        """Test async_step_reauth_confirm with no user input."""
        mock_entry = MockConfigEntry(
            domain=SENSI_DOMAIN,
            data={CONFIG_REFRESH_TOKEN: "old_token"},
            entry_id="test_entry",
            unique_id="user123",
        )
        mock_entry.add_to_hass(hass)
        handler = self._reauth_handler(hass, mock_entry)

        with patch.object(handler, "async_show_form") as mock_form:
            mock_form.return_value = {"type": "form", "step_id": "reauth_confirm"}

            await handler.async_step_reauth_confirm(None)

            mock_form.assert_called_once()

    @pytest.mark.asyncio
    async def test_async_step_reauth_confirm_successful(self, hass: HomeAssistant):
        """Test async_step_reauth_confirm with successful reauthentication."""
        mock_entry = MockConfigEntry(
            domain=SENSI_DOMAIN,
            data={CONFIG_REFRESH_TOKEN: "old_token"},
            entry_id="test_entry",
            unique_id="user123",
        )
        mock_entry.add_to_hass(hass)
        handler = self._reauth_handler(hass, mock_entry)

        user_input = {CONFIG_REFRESH_TOKEN: "new_token"}
        new_config = AuthenticationConfig(
            refresh_token="new_token",
            access_token="new_access_token",
            expires_at=12345,
            user_id="user123",
        )

        with (
            patch.object(handler, "_try_login") as mock_login,
            patch.object(handler, "async_abort") as mock_abort,
        ):
            mock_login.return_value = LoginResponse(errors=None, config=new_config)
            mock_abort.return_value = {"type": "abort", "reason": "reauth_successful"}

            # Mock the config_entries update and reload
            hass.config_entries.async_update_entry = Mock()
            hass.config_entries.async_reload = AsyncMock()

            await handler.async_step_reauth_confirm(user_input)

            mock_login.assert_called_once()
            hass.config_entries.async_update_entry.assert_called_once()
            hass.config_entries.async_reload.assert_called_once()
            mock_abort.assert_called_once_with(reason="reauth_successful")

    @pytest.mark.asyncio
    async def test_async_step_reauth_confirm_wrong_account(self, hass: HomeAssistant):
        """A token for a different account must not repoint the entry."""
        mock_entry = MockConfigEntry(
            domain=SENSI_DOMAIN,
            data={CONFIG_REFRESH_TOKEN: "old_token"},
            entry_id="test_entry",
            unique_id="user123",
        )
        mock_entry.add_to_hass(hass)
        handler = self._reauth_handler(hass, mock_entry)

        user_input = {CONFIG_REFRESH_TOKEN: "token_for_someone_else"}
        other_config = AuthenticationConfig(
            refresh_token="token_for_someone_else",
            access_token="access_token",
            expires_at=12345,
            user_id="someone_else",
        )

        with (
            patch.object(handler, "_try_login") as mock_login,
            patch.object(handler, "async_show_form") as mock_form,
        ):
            mock_login.return_value = LoginResponse(errors=None, config=other_config)
            mock_form.return_value = {"type": "form", "step_id": "reauth_confirm"}

            hass.config_entries.async_update_entry = Mock()
            hass.config_entries.async_reload = AsyncMock()

            await handler.async_step_reauth_confirm(user_input)

            hass.config_entries.async_update_entry.assert_not_called()
            hass.config_entries.async_reload.assert_not_called()
            mock_form.assert_called_once()
            assert mock_form.call_args.kwargs["errors"] == {"base": "wrong_account"}

    @pytest.mark.asyncio
    async def test_async_step_reauth_confirm_missing_entry(self, hass: HomeAssistant):
        """An entry removed while the flow was open aborts cleanly."""
        handler = SensiFlowHandler()
        handler.hass = hass
        # The entry_id of an entry that is no longer in hass.
        handler.context = {
            "source": config_entries.SOURCE_REAUTH,
            "entry_id": "removed_entry",
            "unique_id": "user123",
        }

        with patch.object(handler, "async_abort") as mock_abort:
            mock_abort.return_value = {"type": "abort", "reason": "entry_not_found"}

            await handler.async_step_reauth_confirm({CONFIG_REFRESH_TOKEN: "new_token"})

            mock_abort.assert_called_once_with(reason="entry_not_found")

    @pytest.mark.asyncio
    async def test_async_step_reauth_confirm_login_failure(self, hass: HomeAssistant):
        """Test async_step_reauth_confirm with login failure."""
        mock_entry = MockConfigEntry(
            domain=SENSI_DOMAIN,
            data={CONFIG_REFRESH_TOKEN: "old_token"},
            entry_id="test_entry",
            unique_id="user123",
        )
        mock_entry.add_to_hass(hass)
        handler = self._reauth_handler(hass, mock_entry)

        user_input = {CONFIG_REFRESH_TOKEN: "invalid_token"}

        with (
            patch.object(handler, "_try_login") as mock_login,
            patch.object(handler, "async_show_form") as mock_form,
        ):
            mock_login.return_value = LoginResponse(
                errors={"base": "invalid_auth"}, config=None
            )
            mock_form.return_value = {"type": "form", "step_id": "reauth_confirm"}

            await handler.async_step_reauth_confirm(user_input)

            mock_login.assert_called_once()
            mock_form.assert_called_once()


@pytest.mark.usefixtures("enable_custom_integrations")
class TestReauthFlowRouting:
    """Reauth driven through Home Assistant's flow manager.

    The tests above call the step methods directly, which skips the part that
    decides where a submitted form goes. Home Assistant routes a submission to
    `async_step_<step_id>`, so a reauth form shown with `step_id="user"` hands
    the reply to `async_step_user` and aborts with `already_configured` - the
    whole of `async_step_reauth_confirm`'s `user_input` branch never runs.
    These tests go through `hass.config_entries.flow`, which is the only way
    that routing gets exercised.
    """

    @pytest.fixture
    def entry(self, hass: HomeAssistant) -> MockConfigEntry:
        """Return an already configured entry whose token has gone stale."""
        entry = MockConfigEntry(
            domain=SENSI_DOMAIN,
            data={CONFIG_REFRESH_TOKEN: "old_token"},
            unique_id="user123",
            title=SENSI_NAME,
        )
        entry.add_to_hass(hass)
        return entry

    async def test_reauth_form_is_shown_for_its_own_step(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ):
        """The form has to come back to reauth_confirm, not to user."""
        result = await entry.start_reauth_flow(hass)

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "reauth_confirm"

    async def test_reauth_stores_the_new_token(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ):
        """Submitting a valid token for the same account updates the entry."""
        result = await entry.start_reauth_flow(hass)

        with (
            patch(
                "custom_components.sensi.config_flow.validate_refresh_token",
                return_value=AuthenticationConfig(
                    refresh_token="new_token", user_id="user123"
                ),
            ),
            patch("custom_components.sensi.async_setup_entry", return_value=True),
        ):
            result2 = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONFIG_REFRESH_TOKEN: "new_token"}
            )
            await hass.async_block_till_done()

        assert result2["type"] == FlowResultType.ABORT
        assert result2["reason"] == "reauth_successful"
        # The store holds the token; the entry keeps no copy of it.
        assert entry.data == {}
        assert len(hass.config_entries.async_entries(SENSI_DOMAIN)) == 1

    async def test_reauth_rejects_a_token_for_another_account(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ):
        """A valid token for a different Sensi account must not be accepted."""
        result = await entry.start_reauth_flow(hass)

        with patch(
            "custom_components.sensi.config_flow.validate_refresh_token",
            return_value=AuthenticationConfig(
                refresh_token="someone_elses_token", user_id="someone_else"
            ),
        ):
            result2 = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONFIG_REFRESH_TOKEN: "someone_elses_token"}
            )

        assert result2["type"] == FlowResultType.FORM
        assert result2["step_id"] == "reauth_confirm"
        assert result2["errors"] == {"base": "wrong_account"}
        assert entry.data[CONFIG_REFRESH_TOKEN] == "old_token"

    async def test_reauth_can_be_retried_after_a_bad_token(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ):
        """The re-shown form still routes back here, so a retry can succeed."""
        result = await entry.start_reauth_flow(hass)

        with patch(
            "custom_components.sensi.config_flow.validate_refresh_token",
            side_effect=AuthenticationError("expired"),
        ):
            result2 = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONFIG_REFRESH_TOKEN: "still_bad"}
            )

        assert result2["type"] == FlowResultType.FORM
        assert result2["errors"] == {"base": "invalid_auth"}

        with (
            patch(
                "custom_components.sensi.config_flow.validate_refresh_token",
                return_value=AuthenticationConfig(
                    refresh_token="new_token", user_id="user123"
                ),
            ),
            patch("custom_components.sensi.async_setup_entry", return_value=True),
        ):
            result3 = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONFIG_REFRESH_TOKEN: "new_token"}
            )
            await hass.async_block_till_done()

        assert result3["type"] == FlowResultType.ABORT
        assert result3["reason"] == "reauth_successful"
        # The store holds the token; the entry keeps no copy of it.
        assert entry.data == {}


@pytest.mark.usefixtures("enable_custom_integrations")
class TestReauthForEntriesUpstreamKeyedDifferently:
    """Reauth for the two entry generations that are not keyed by a user_id.

    Upstream v1.0.0 to v1.2.8 keyed the entry by the login username; v1.3.1
    to v1.4.1 set no unique_id at all. Both reach this fork through the
    upgrade path, and for both reauth used to be a dead end: the flow looked
    the entry up by unique_id, which Home Assistant answers with None for a
    None unique_id, and on success it demanded that the validated user_id
    equal the unique_id, which a login never does. The only way out was to
    remove the integration and add it again. #220.

    Driven through `hass.config_entries.flow`, like TestReauthFlowRouting.
    """

    _VALIDATED = AuthenticationConfig(
        refresh_token="rotated",
        access_token="access",
        expires_at=9e9,
        user_id="12345",
    )

    @staticmethod
    def _stale_entry(hass: HomeAssistant, unique_id: str | None) -> MockConfigEntry:
        entry = MockConfigEntry(
            domain=SENSI_DOMAIN,
            data={CONFIG_REFRESH_TOKEN: "old_token"},
            unique_id=unique_id,
            title=SENSI_NAME,
        )
        entry.add_to_hass(hass)
        return entry

    async def test_an_entry_without_a_unique_id_is_shown_the_form(
        self, hass: HomeAssistant
    ):
        """It used to abort with entry_not_found before the form appeared."""
        entry = self._stale_entry(hass, unique_id=None)

        result = await entry.start_reauth_flow(hass)

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "reauth_confirm"

    @pytest.mark.parametrize(
        "unique_id",
        [None, "someone@example.com"],
        ids=["no_unique_id", "keyed_by_login"],
    )
    async def test_an_account_another_entry_holds_is_refused(
        self, hass: HomeAssistant, unique_id: str | None
    ):
        """Re-keying would make a second copy of an account already set up."""
        MockConfigEntry(
            domain=SENSI_DOMAIN, data={}, unique_id=self._VALIDATED.user_id
        ).add_to_hass(hass)
        entry = self._stale_entry(hass, unique_id=unique_id)
        result = await entry.start_reauth_flow(hass)

        with (
            patch(
                "custom_components.sensi.config_flow.validate_refresh_token",
                return_value=self._VALIDATED,
            ),
            patch("custom_components.sensi.config_flow.async_save_config") as mock_save,
        ):
            result2 = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONFIG_REFRESH_TOKEN: "typed"}
            )

        assert result2["type"] == FlowResultType.FORM
        assert result2["step_id"] == "reauth_confirm"
        assert result2["errors"] == {"base": "already_configured"}
        mock_save.assert_not_called()
        assert entry.unique_id == unique_id
        assert entry.data == {CONFIG_REFRESH_TOKEN: "old_token"}

    @pytest.mark.parametrize(
        "unique_id",
        [None, "someone@example.com"],
        ids=["no_unique_id", "keyed_by_login"],
    )
    async def test_a_confirmed_account_becomes_the_entry_key(
        self, hass: HomeAssistant, unique_id: str | None
    ):
        """Success stores the token and re-keys the entry by the user_id.

        The user_id is adopted rather than compared: there is nothing valid
        to compare it with, and adopting it is what lets the wrong_account
        guard apply to this entry from the next reauth on.
        """
        entry = self._stale_entry(hass, unique_id=unique_id)
        result = await entry.start_reauth_flow(hass)

        with (
            patch(
                "custom_components.sensi.config_flow.validate_refresh_token",
                return_value=self._VALIDATED,
            ),
            patch("custom_components.sensi.config_flow.async_save_config") as mock_save,
            patch("custom_components.sensi.async_setup_entry", return_value=True),
        ):
            result2 = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONFIG_REFRESH_TOKEN: "pasted"}
            )
            await hass.async_block_till_done()

        assert result2["type"] == FlowResultType.ABORT
        assert result2["reason"] == "reauth_successful"
        mock_save.assert_called_once_with(hass, entry.entry_id, self._VALIDATED)
        # The store holds the token; the entry keeps no copy of it.
        assert entry.data == {}
        assert entry.unique_id == "12345"
        assert len(hass.config_entries.async_entries(SENSI_DOMAIN)) == 1

    async def test_the_guard_applies_once_the_entry_is_keyed(self, hass: HomeAssistant):
        """After adoption the entry is an ordinary one: another account is refused."""
        entry = self._stale_entry(hass, unique_id="someone@example.com")
        result = await entry.start_reauth_flow(hass)

        with (
            patch(
                "custom_components.sensi.config_flow.validate_refresh_token",
                return_value=self._VALIDATED,
            ),
            patch("custom_components.sensi.config_flow.async_save_config"),
            patch("custom_components.sensi.async_setup_entry", return_value=True),
        ):
            await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONFIG_REFRESH_TOKEN: "pasted"}
            )
            await hass.async_block_till_done()
        assert entry.unique_id == "12345"

        result = await entry.start_reauth_flow(hass)
        with (
            patch(
                "custom_components.sensi.config_flow.validate_refresh_token",
                return_value=AuthenticationConfig(
                    refresh_token="someone_elses", user_id="67890"
                ),
            ),
            patch("custom_components.sensi.config_flow.async_save_config") as mock_save,
        ):
            result2 = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONFIG_REFRESH_TOKEN: "someone_elses"}
            )

        assert result2["type"] == FlowResultType.FORM
        assert result2["errors"] == {"base": "wrong_account"}
        mock_save.assert_not_called()
        assert entry.unique_id == "12345"

    async def test_reauth_does_not_carry_the_legacy_login_forward(
        self, hass: HomeAssistant
    ):
        """A first-generation entry's login and password are dropped, not copied.

        Upstream v1.0.0 to v1.2.x stored them in entry.data, and reauth used
        to spread the old data into the new, so the plaintext password
        survived every reauth.
        """
        entry = MockConfigEntry(
            domain=SENSI_DOMAIN,
            data={
                CONF_USERNAME: "someone@example.com",
                CONF_PASSWORD: "plaintext-password",
                CONFIG_REFRESH_TOKEN: "old_token",
            },
            unique_id="someone@example.com",
            title=SENSI_NAME,
            # Already migrated, so the reload after reauth runs no migration:
            # only the flow itself can keep the old keys out of entry.data.
            minor_version=2,
        )
        entry.add_to_hass(hass)
        result = await entry.start_reauth_flow(hass)

        with (
            patch(
                "custom_components.sensi.config_flow.validate_refresh_token",
                return_value=self._VALIDATED,
            ),
            patch("custom_components.sensi.config_flow.async_save_config"),
            patch("custom_components.sensi.async_setup_entry", return_value=True),
        ):
            result2 = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONFIG_REFRESH_TOKEN: "pasted"}
            )
            await hass.async_block_till_done()

        assert result2["reason"] == "reauth_successful"
        assert entry.data == {}

    async def test_a_token_without_a_user_id_leaves_the_key_alone(
        self, hass: HomeAssistant
    ):
        """A response with no user_id must not strip the key the entry had.

        The protocol is undocumented, so the field can go missing; that is
        not a reason to turn a login-keyed entry into one with no unique_id.
        """
        entry = self._stale_entry(hass, unique_id="someone@example.com")
        result = await entry.start_reauth_flow(hass)

        with (
            patch(
                "custom_components.sensi.config_flow.validate_refresh_token",
                return_value=AuthenticationConfig(refresh_token="rotated"),
            ),
            patch("custom_components.sensi.config_flow.async_save_config"),
            patch("custom_components.sensi.async_setup_entry", return_value=True),
        ):
            result2 = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONFIG_REFRESH_TOKEN: "pasted"}
            )
            await hass.async_block_till_done()

        assert result2["reason"] == "reauth_successful"
        assert entry.unique_id == "someone@example.com"


@pytest.mark.usefixtures("enable_custom_integrations")
class TestCredentialsReachDiskOnlyOnAcceptance:
    """Validating a token must not commit it.

    The store is what `get_stored_config`, and so `async_setup_entry`,
    reads. Validating through `refresh_access_token` wrote the candidate's
    tokens there before the flow had looked at the account, so a reauth the
    flow *rejected* as wrong_account still left the other account's
    credentials on disk. The running client keeps working from memory until
    the next restart, and then the entry - still carrying account A's
    unique_id and A's devices - connects as B.

    These go through `hass.config_entries.flow` rather than calling the step,
    because the whole point is what the flow does around the validation call.
    """

    _VALIDATED_A = AuthenticationConfig(
        refresh_token="a_rotated",
        access_token="a_access",
        expires_at=123.0,
        user_id="user123",
    )
    _VALIDATED_B = AuthenticationConfig(
        refresh_token="b_rotated",
        access_token="b_access",
        expires_at=456.0,
        user_id="someone_else",
    )

    @pytest.fixture
    def entry(self, hass: HomeAssistant) -> MockConfigEntry:
        """Return an entry for account user123 whose token has gone stale."""
        entry = MockConfigEntry(
            domain=SENSI_DOMAIN,
            data={CONFIG_REFRESH_TOKEN: "old_token"},
            unique_id="user123",
            title=SENSI_NAME,
        )
        entry.add_to_hass(hass)
        return entry

    async def test_a_wrong_account_reauth_leaves_the_store_untouched(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ):
        """The bug, as an assertion: rejected means nothing was written."""
        result = await entry.start_reauth_flow(hass)

        with (
            patch(
                "custom_components.sensi.config_flow.validate_refresh_token",
                return_value=self._VALIDATED_B,
            ),
            patch("custom_components.sensi.auth.async_save_config") as mock_save_auth,
            patch(
                "custom_components.sensi.config_flow.async_save_config"
            ) as mock_save_flow,
        ):
            result2 = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONFIG_REFRESH_TOKEN: "token_for_someone_else"}
            )

        assert result2["errors"] == {"base": "wrong_account"}
        mock_save_flow.assert_not_called()
        mock_save_auth.assert_not_called()
        # The entry keeps the token it had, too.
        assert entry.data[CONFIG_REFRESH_TOKEN] == "old_token"

    async def test_an_accepted_reauth_saves_the_rotated_token(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ):
        """Accepting is what commits, and it commits what came back.

        Sensi rotates the refresh token on every exchange, so the token the
        user pasted is spent by the time validation returns. Writing that one
        into entry.data - which is what happened before - stored a credential
        guaranteed to fail on first use. entry.data now holds no token at all.
        """
        result = await entry.start_reauth_flow(hass)

        with (
            patch(
                "custom_components.sensi.config_flow.validate_refresh_token",
                return_value=self._VALIDATED_A,
            ),
            patch("custom_components.sensi.config_flow.async_save_config") as mock_save,
            patch("custom_components.sensi.async_setup_entry", return_value=True),
        ):
            result2 = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONFIG_REFRESH_TOKEN: "typed_by_the_user"}
            )
            await hass.async_block_till_done()

        assert result2["type"] == FlowResultType.ABORT
        assert result2["reason"] == "reauth_successful"
        # Written to this entry's own record, not to any other entry's.
        mock_save.assert_called_once_with(hass, entry.entry_id, self._VALIDATED_A)
        # The store holds the token; the entry keeps no copy of it.
        assert entry.data == {}

    async def test_a_rejected_token_saves_nothing(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ):
        """A token the backend refuses never gets as far as the store."""
        result = await entry.start_reauth_flow(hass)

        with (
            patch(
                "custom_components.sensi.config_flow.validate_refresh_token",
                side_effect=AuthenticationError("expired"),
            ),
            patch("custom_components.sensi.config_flow.async_save_config") as mock_save,
        ):
            result2 = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONFIG_REFRESH_TOKEN: "still_bad"}
            )

        assert result2["errors"] == {"base": "invalid_auth"}
        mock_save.assert_not_called()

    async def test_initial_setup_saves_the_rotated_token(self, hass: HomeAssistant):
        """The user step commits too - nothing else writes the store."""
        result = await hass.config_entries.flow.async_init(
            SENSI_DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        with (
            patch(
                "custom_components.sensi.config_flow.validate_refresh_token",
                return_value=self._VALIDATED_A,
            ),
            patch(
                "custom_components.sensi.config_flow.async_save_pending_config"
            ) as mock_save,
            patch("custom_components.sensi.async_setup_entry", return_value=True),
        ):
            result2 = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONFIG_REFRESH_TOKEN: "typed_by_the_user"}
            )
            await hass.async_block_till_done()

        assert result2["type"] == FlowResultType.CREATE_ENTRY
        mock_save.assert_called_once_with(hass, self._VALIDATED_A)
        # The store holds the token; the entry keeps no copy of it.
        assert result2["data"] == {}

    async def test_a_second_account_can_be_added(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ):
        """With one account set up, a different account gets its own entry.

        The new account's tokens are parked under its own user_id, so the
        existing entry's record is not touched.
        """
        result = await hass.config_entries.flow.async_init(
            SENSI_DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        assert result["type"] == FlowResultType.FORM

        with (
            patch(
                "custom_components.sensi.config_flow.validate_refresh_token",
                return_value=self._VALIDATED_B,
            ),
            patch(
                "custom_components.sensi.config_flow.async_save_pending_config"
            ) as mock_save,
            patch("custom_components.sensi.async_setup_entry", return_value=True),
        ):
            result2 = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONFIG_REFRESH_TOKEN: "typed_b"}
            )
            await hass.async_block_till_done()

        assert result2["type"] == FlowResultType.CREATE_ENTRY
        assert result2["result"].unique_id == "someone_else"
        assert result2["data"] == {}
        mock_save.assert_called_once_with(hass, self._VALIDATED_B)
        entries = hass.config_entries.async_entries(SENSI_DOMAIN)
        assert {e.unique_id for e in entries} == {"user123", "someone_else"}

    async def test_the_same_account_again_is_refused_before_the_save(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ):
        """Adding an account that is already set up leaves its tokens alone.

        The save in async_step_user comes after
        `_abort_if_unique_id_configured`, so the abort happens before the
        store is written.
        """
        result = await hass.config_entries.flow.async_init(
            SENSI_DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        with (
            patch(
                "custom_components.sensi.config_flow.validate_refresh_token",
                return_value=self._VALIDATED_A,
            ),
            patch(
                "custom_components.sensi.config_flow.async_save_pending_config"
            ) as mock_save,
        ):
            result2 = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONFIG_REFRESH_TOKEN: "typed_a"}
            )

        assert result2["type"] == FlowResultType.ABORT
        assert result2["reason"] == "already_configured"
        mock_save.assert_not_called()
        assert len(hass.config_entries.async_entries(SENSI_DOMAIN)) == 1

    async def test_an_entry_added_mid_validation_blocks_the_save(
        self, hass: HomeAssistant
    ):
        """A form opened before the account was set up must not commit (#325).

        The entry for the same account appears while this flow is waiting on
        its token exchange. The flow must find it after validating and leave
        that entry's credentials alone.
        """
        result = await hass.config_entries.flow.async_init(
            SENSI_DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        MockConfigEntry(
            domain=SENSI_DOMAIN,
            data={},
            unique_id="user123",
            title=SENSI_NAME,
        ).add_to_hass(hass)

        with (
            patch(
                "custom_components.sensi.config_flow.validate_refresh_token",
                return_value=self._VALIDATED_A,
            ),
            patch(
                "custom_components.sensi.config_flow.async_save_pending_config"
            ) as mock_save,
        ):
            result2 = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONFIG_REFRESH_TOKEN: "typed_a"}
            )

        assert result2["type"] == FlowResultType.ABORT
        assert result2["reason"] == "already_configured"
        mock_save.assert_not_called()

    async def test_two_accounts_added_at_once_keep_their_own_tokens(
        self, hass: HomeAssistant, hass_storage
    ):
        """Two add-integration dialogs for different accounts, submitted together.

        Both token exchanges answer at the same moment, so both flows save at
        the same time. Each account's tokens are parked under its own user_id
        and every change to the store holds one lock, so neither save can
        write back a copy without the other's record. This is why the user
        step no longer needs the claim that used to let only one flow save.
        """
        flow_a = await hass.config_entries.flow.async_init(
            SENSI_DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        flow_b = await hass.config_entries.flow.async_init(
            SENSI_DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        answer = asyncio.Event()

        async def validate(_hass, token):
            await answer.wait()  # both round-trips in flight together
            return self._VALIDATED_B if token == "typed_b" else self._VALIDATED_A

        with (
            patch("custom_components.sensi.async_setup_entry", return_value=True),
            patch("custom_components.sensi.async_unload_entry", return_value=True),
            patch(
                "custom_components.sensi.config_flow.validate_refresh_token",
                side_effect=validate,
            ),
        ):
            task_a = hass.async_create_task(
                hass.config_entries.flow.async_configure(
                    flow_a["flow_id"], {CONFIG_REFRESH_TOKEN: "typed_a"}
                )
            )
            task_b = hass.async_create_task(
                hass.config_entries.flow.async_configure(
                    flow_b["flow_id"], {CONFIG_REFRESH_TOKEN: "typed_b"}
                )
            )
            await asyncio.sleep(0)
            answer.set()
            result_a, result_b = await asyncio.gather(task_a, task_b)
            await hass.async_block_till_done()

            assert result_a["type"] == FlowResultType.CREATE_ENTRY
            assert result_b["type"] == FlowResultType.CREATE_ENTRY
            # Both parked records survived the other flow's save.
            assert set(hass_storage[SENSI_DOMAIN]["data"][STORE_PENDING]) == {
                "user123",
                "someone_else",
            }
            entries = {
                e.unique_id: e for e in hass.config_entries.async_entries(SENSI_DOMAIN)
            }
            assert set(entries) == {"user123", "someone_else"}
            stored_a = await get_stored_config(
                hass, entries["user123"].entry_id, "user123"
            )
            stored_b = await get_stored_config(
                hass, entries["someone_else"].entry_id, "someone_else"
            )
            for entry in entries.values():
                await hass.config_entries.async_unload(entry.entry_id)

        assert stored_a == self._VALIDATED_A
        assert stored_b == self._VALIDATED_B

    async def test_a_second_flow_for_the_same_account_leaves_the_store_alone(
        self, hass: HomeAssistant, hass_storage
    ):
        """Flow B, for A's account, answers after A's step returned (#325).

        Home Assistant adds A's entry only after awaits of its own once A's
        step returns, so B finds no entry at that point. A's flow is still
        open then, with this account's user_id as its unique_id, so
        `async_set_unique_id` refuses B before it can save over A's tokens.
        """
        # A context each: Home Assistant keeps the dict it is given, and
        # async_set_unique_id writes into it.
        flow_a = await hass.config_entries.flow.async_init(
            SENSI_DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        flow_b = await hass.config_entries.flow.async_init(
            SENSI_DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        b_answered = asyncio.Event()
        add = hass.config_entries.async_add
        same_account_again = AuthenticationConfig(
            refresh_token="a_rotated_again",
            access_token="a_access_again",
            expires_at=789.0,
            user_id="user123",
        )

        async def validate(_hass, token):
            if token == "typed_again":
                await b_answered.wait()
                return same_account_again
            return self._VALIDATED_A

        async def add_after_b(entry):
            # A's step has returned and its entry is not added yet: let B
            # answer, and add A's entry only once B is done.
            assert not hass.config_entries.async_entries(SENSI_DOMAIN)
            b_answered.set()
            await asyncio.wait({task_b}, timeout=5)
            await add(entry)

        with (
            patch("custom_components.sensi.async_setup_entry", return_value=True),
            patch("custom_components.sensi.async_unload_entry", return_value=True),
            patch(
                "custom_components.sensi.config_flow.validate_refresh_token",
                side_effect=validate,
            ),
            patch.object(hass.config_entries, "async_add", side_effect=add_after_b),
        ):
            task_b = hass.async_create_task(
                hass.config_entries.flow.async_configure(
                    flow_b["flow_id"], {CONFIG_REFRESH_TOKEN: "typed_again"}
                )
            )
            await asyncio.sleep(0)
            result_a = await hass.config_entries.flow.async_configure(
                flow_a["flow_id"], {CONFIG_REFRESH_TOKEN: "typed_a"}
            )
            # Held rather than raised, so the store is checked first.
            (result_b,) = await asyncio.gather(task_b, return_exceptions=True)
            (entry,) = hass.config_entries.async_entries(SENSI_DOMAIN)
            await hass.config_entries.async_unload(entry.entry_id)

        assert result_a["type"] == FlowResultType.CREATE_ENTRY
        assert entry.unique_id == "user123"
        assert result_b["type"] == FlowResultType.ABORT
        assert result_b["reason"] == "already_in_progress"
        # Only A's tokens were parked, and A's entry claims them.
        assert set(hass_storage[SENSI_DOMAIN]["data"][STORE_PENDING]) == {"user123"}
        stored = await get_stored_config(hass, entry.entry_id, entry.unique_id)
        assert stored == self._VALIDATED_A

    @pytest.mark.parametrize(
        "failure",
        [
            OSError("disk full"),
            # A closed browser tab cancels the websocket handler mid-save.
            asyncio.CancelledError(),
        ],
        ids=["error", "cancelled"],
    )
    async def test_an_abandoned_save_does_not_block_the_next_flow(
        self, hass: HomeAssistant, failure: BaseException
    ):
        """A flow whose save failed does not stop another account being added.

        Flow A stays open on purpose, so nothing about it being removed can
        be what lets flow B through.
        """
        user = {"source": config_entries.SOURCE_USER}
        flow_a = await hass.config_entries.flow.async_init(SENSI_DOMAIN, context=user)

        with (
            patch(
                "custom_components.sensi.config_flow.validate_refresh_token",
                return_value=self._VALIDATED_A,
            ),
            patch(
                "custom_components.sensi.config_flow.async_save_pending_config",
                side_effect=failure,
            ),
            pytest.raises(type(failure)),
        ):
            await hass.config_entries.flow.async_configure(
                flow_a["flow_id"], {CONFIG_REFRESH_TOKEN: "typed_a"}
            )

        flow_b = await hass.config_entries.flow.async_init(SENSI_DOMAIN, context=user)
        with (
            patch(
                "custom_components.sensi.config_flow.validate_refresh_token",
                return_value=self._VALIDATED_B,
            ),
            patch(
                "custom_components.sensi.config_flow.async_save_pending_config"
            ) as mock_save,
            patch("custom_components.sensi.async_setup_entry", return_value=True),
        ):
            result_b = await hass.config_entries.flow.async_configure(
                flow_b["flow_id"], {CONFIG_REFRESH_TOKEN: "typed_b"}
            )
            await hass.async_block_till_done()

        assert result_b["type"] == FlowResultType.CREATE_ENTRY
        mock_save.assert_called_once_with(hass, self._VALIDATED_B)


@pytest.mark.usefixtures("enable_custom_integrations")
class TestAccountsWithoutAUserId:
    """An account the token endpoint does not name can only be added alone.

    Tokens for an entry that does not exist yet are parked under the
    account's user_id. Without one they are parked under "", so two such
    accounts would share one record and the second save would replace the
    first account's tokens.
    """

    _UNNAMED = AuthenticationConfig(
        refresh_token="unnamed_rotated",
        access_token="unnamed_access",
        expires_at=123.0,
        user_id=None,
    )

    def test_unnamed_account_is_not_held_by_another_entry(
        self, hass: HomeAssistant
    ) -> None:
        """An absent account ID cannot identify a different entry."""
        MockConfigEntry(
            domain=SENSI_DOMAIN, entry_id="entry_b", unique_id=""
        ).add_to_hass(hass)
        handler = SensiFlowHandler()
        handler.hass = hass
        assert handler._held_by_another_entry("", "entry_a") is False
        assert handler._held_by_another_entry(None, "entry_a") is False

    async def _add(
        self,
        hass: HomeAssistant,
        flow_id: str,
        validated: AuthenticationConfig = _UNNAMED,
    ):
        """Submit a token, by default one for an account with no user_id."""
        with (
            patch(
                "custom_components.sensi.config_flow.validate_refresh_token",
                return_value=validated,
            ),
            patch(
                "custom_components.sensi.config_flow.async_save_pending_config"
            ) as mock_save,
            patch("custom_components.sensi.async_setup_entry", return_value=True),
        ):
            result = await hass.config_entries.flow.async_configure(
                flow_id, {CONFIG_REFRESH_TOKEN: "typed"}
            )
            await hass.async_block_till_done()
        return result, mock_save

    async def test_it_is_added_when_it_is_the_only_one(self, hass: HomeAssistant):
        """The first account without a user_id is set up as before."""
        flow = await hass.config_entries.flow.async_init(
            SENSI_DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        result, mock_save = await self._add(hass, flow["flow_id"])

        assert result["type"] == FlowResultType.CREATE_ENTRY
        mock_save.assert_called_once_with(hass, self._UNNAMED)

    async def test_it_is_added_next_to_a_named_account(self, hass: HomeAssistant):
        """A named account's tokens are parked under its user_id, so no clash."""
        named = MockConfigEntry(domain=SENSI_DOMAIN, data={}, unique_id="user123")
        named.add_to_hass(hass)
        flow = await hass.config_entries.flow.async_init(
            SENSI_DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        result, mock_save = await self._add(hass, flow["flow_id"])

        assert result["type"] == FlowResultType.CREATE_ENTRY
        mock_save.assert_called_once_with(hass, self._UNNAMED)

    async def test_a_named_account_is_added_next_to_an_unnamed_one(
        self, hass: HomeAssistant
    ):
        """Only a second unnamed account would share the parked record."""
        MockConfigEntry(domain=SENSI_DOMAIN, data={}, unique_id=None).add_to_hass(hass)
        flow = await hass.config_entries.flow.async_init(
            SENSI_DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        named = AuthenticationConfig(
            refresh_token="named_rotated",
            access_token="named_access",
            expires_at=123.0,
            user_id="user123",
        )

        result, mock_save = await self._add(hass, flow["flow_id"], named)

        assert result["type"] == FlowResultType.CREATE_ENTRY
        mock_save.assert_called_once_with(hass, named)

    async def test_it_is_added_while_a_named_account_is_being_added(
        self, hass: HomeAssistant
    ):
        """An open flow for a named account does not use the "" record."""
        flow_a = await hass.config_entries.flow.async_init(
            SENSI_DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        flow_b = await hass.config_entries.flow.async_init(
            SENSI_DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        open_flow = hass.config_entries.flow._progress[flow_a["flow_id"]]
        open_flow.context["unique_id"] = "user123"

        result, mock_save = await self._add(hass, flow_b["flow_id"])

        assert result["type"] == FlowResultType.CREATE_ENTRY
        mock_save.assert_called_once_with(hass, self._UNNAMED)

    async def test_it_is_refused_next_to_another_unnamed_entry(
        self, hass: HomeAssistant
    ):
        """An entry without a unique_id would share the parked record."""
        MockConfigEntry(domain=SENSI_DOMAIN, data={}, unique_id=None).add_to_hass(hass)
        flow = await hass.config_entries.flow.async_init(
            SENSI_DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        result, mock_save = await self._add(hass, flow["flow_id"])

        assert result["type"] == FlowResultType.ABORT
        assert result["reason"] == "account_not_identified"
        mock_save.assert_not_called()

    async def test_it_is_refused_while_another_unnamed_one_is_being_added(
        self, hass: HomeAssistant
    ):
        """A flow that has learnt its account has no user_id counts too.

        Its entry does not exist yet, but its tokens are parked under "".
        """
        flow_a = await hass.config_entries.flow.async_init(
            SENSI_DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        flow_b = await hass.config_entries.flow.async_init(
            SENSI_DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        # Where async_set_unique_id leaves flow A once its token came back
        # without a user_id.
        open_flow = hass.config_entries.flow._progress[flow_a["flow_id"]]
        open_flow.context["unique_id"] = None

        result, mock_save = await self._add(hass, flow_b["flow_id"])

        assert result["type"] == FlowResultType.ABORT
        assert result["reason"] == "account_not_identified"
        mock_save.assert_not_called()

    async def test_a_flow_that_has_not_validated_yet_does_not_count(
        self, hass: HomeAssistant
    ):
        """An open form whose account is not known yet blocks nothing."""
        await hass.config_entries.flow.async_init(
            SENSI_DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        flow_b = await hass.config_entries.flow.async_init(
            SENSI_DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        result, mock_save = await self._add(hass, flow_b["flow_id"])

        assert result["type"] == FlowResultType.CREATE_ENTRY
        mock_save.assert_called_once_with(hass, self._UNNAMED)


@pytest.mark.parametrize("path", STRINGS_FILES, ids=lambda p: p.name)
def test_every_flow_step_has_strings(path: Path):
    """Check that every step the config flow shows has strings to render.

    Home Assistant builds the form from strings.json, and hassfest validates
    that file, so a new step_id needs an entry to go with it.
    """
    config = json.loads(path.read_text(encoding="utf-8"))["config"]

    assert set(config["step"]) == {"user", "reauth_confirm"}
    for step in config["step"].values():
        assert CONFIG_REFRESH_TOKEN in step["data"]
        assert step["description"]
    assert "reauth_successful" in config["abort"]
    # The user step's own aborts. Home Assistant shows the bare key when a
    # reason has no text here.
    assert {
        "already_configured",
        "already_in_progress",
        "account_not_identified",
    } <= set(config["abort"])
