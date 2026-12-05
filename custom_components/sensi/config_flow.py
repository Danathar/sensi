"""Config flow for Sensi thermostat."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResult

from .auth import (
    AuthenticationConfig,
    AuthenticationError,
    SensiConnectionError,
    async_save_config,
    async_save_pending_config,
    is_user_id,
    validate_refresh_token,
)
from .const import (
    CONFIG_REFRESH_TOKEN,
    LOGGER,
    SENSI_DOMAIN,
    SENSI_LOGIN_URL,
    SENSI_NAME,
)

AUTH_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONFIG_REFRESH_TOKEN): str,
    }
)


class SensiFlowHandler(config_entries.ConfigFlow, domain=SENSI_DOMAIN):
    """Config flow for Sensi thermostat."""

    VERSION = 1
    # 2: entry.data holds no credentials; the entry's record in the
    # integration's store is the only copy. async_migrate_entry strips what
    # older versions left there.
    MINOR_VERSION = 2

    async def _try_login(self, config: AuthenticationConfig) -> LoginResponse:
        """Check the credentials, without committing them.

        validate_refresh_token rather than refresh_access_token: the latter
        writes to the store, which would put the candidate's tokens on disk
        before this flow has decided whether to accept them. The caller saves
        on acceptance.
        """
        try:
            new_config = await validate_refresh_token(self.hass, config.refresh_token)
        except SensiConnectionError:
            return LoginResponse(errors={"base": "cannot_connect"}, config=None)
        except AuthenticationError:
            return LoginResponse(errors={"base": "invalid_auth"}, config=None)
        except Exception as err:  # pylint: disable=broad-except # noqa: BLE001
            LOGGER.exception(str(err))
            return LoginResponse(errors={"base": "unknown"}, config=None)

        return LoginResponse(errors=None, config=new_config)

    def _unidentified_account_exists(self) -> bool:
        """Return whether another account is set up, or being set up, without a user_id.

        Tokens for an entry that does not exist yet are parked under the
        account's user_id, and an account the token endpoint did not name is
        parked under "" instead. Two such accounts would share that one
        record, and the second save would overwrite the first account's
        tokens. So an account without a user_id can be added only while no
        other one is.
        """
        if any(not entry.unique_id for entry in self._async_current_entries()):
            return True
        # A flow that has not validated yet has no unique_id in its context,
        # and does not know which account it is for.
        return any(
            "unique_id" in flow["context"] and not flow["context"]["unique_id"]
            for flow in self._async_in_progress(include_uninitialized=True)
        )

    def _held_by_another_entry(self, user_id: str | None, entry_id: str) -> bool:
        """Return whether an entry other than entry_id is keyed by this user_id."""
        if not user_id:
            return False
        holder = self.hass.config_entries.async_entry_for_domain_unique_id(
            SENSI_DOMAIN, user_id
        )
        return holder is not None and holder.entry_id != entry_id

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle a flow initialized by the user."""

        errors: dict[str, str] = {}
        if user_input is not None:
            config = AuthenticationConfig(
                refresh_token=user_input[CONFIG_REFRESH_TOKEN],
            )
            result = await self._try_login(config)
            if not result.errors:
                # Use the user_id obtained via login as the  unique_id
                await self.async_set_unique_id(result.config.user_id)
                # Before the save: an abort here means this account is already
                # set up, and its stored credentials must be left alone.
                self._abort_if_unique_id_configured()
                # No await since async_set_unique_id: of two flows that both
                # get here without a user_id, the second sees the first.
                if not result.config.user_id and self._unidentified_account_exists():
                    return self.async_abort(reason="account_not_identified")
                # Another account may be added at the same time. Each account's
                # tokens are parked under its own user_id, and every change to
                # the store holds one lock, so neither flow can overwrite the
                # other's record. A second flow for this same account is
                # refused by async_set_unique_id above (already_in_progress)
                # until this flow's entry exists, and by
                # _abort_if_unique_id_configured after that.
                #
                # The entry does not exist yet, so there is no entry_id to key
                # the record by: park it under the account's user_id, which the
                # entry is created with as its unique_id, and the entry moves
                # it to its own record when it loads.
                await async_save_pending_config(self.hass, result.config)
                return self.async_create_entry(
                    title=SENSI_NAME,
                    # The token lives in the store async_save_pending_config
                    # just wrote, and nothing reads entry.data. A copy here went
                    # stale on the first rotation and stayed on disk.
                    data={},
                )

            errors = result.errors

        return self.async_show_form(
            step_id="user",
            data_schema=AUTH_DATA_SCHEMA,
            errors=errors,
            description_placeholders={"sensi_url": SENSI_LOGIN_URL},
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> FlowResult:
        # pylint: disable=unused-argument
        """Handle reauthentication."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None):
        """Handle reauthentication."""
        errors: dict[str, str] = {}
        # By entry_id, not by unique_id: async_set_unique_id(None) returns
        # None for an entry that has no unique_id, which aborted reauth for
        # every entry upstream v1.3.1 to v1.4.1 created.
        existing_entry = self.hass.config_entries.async_get_entry(
            self.context["entry_id"]
        )
        if existing_entry is None:
            # The entry was removed while the reauth flow was open.
            return self.async_abort(reason="entry_not_found")

        if user_input is not None:
            config = AuthenticationConfig(
                refresh_token=user_input[CONFIG_REFRESH_TOKEN],
            )
            result = await self._try_login(config)
            if not result.errors:
                # An entry keyed by a user_id has an account to hold the token
                # to. One upstream keyed by the login, or not at all, has no
                # user_id to compare against (see is_user_id): the confirmed
                # account becomes its key instead, below.
                if (
                    is_user_id(existing_entry.unique_id)
                    and result.config.user_id != existing_entry.unique_id
                ):
                    # The token is valid but belongs to a different Sensi
                    # account. Accepting it would silently repoint this entry.
                    errors = {"base": "wrong_account"}
                elif self._held_by_another_entry(
                    result.config.user_id, existing_entry.entry_id
                ):
                    # Only reachable for an entry not keyed by a user_id:
                    # re-keying it would make a second copy of an account
                    # that is already set up.
                    errors = {"base": "already_configured"}
                else:
                    # Only now, with the account confirmed to be this entry's,
                    # do the new credentials reach disk.
                    await async_save_config(
                        self.hass, existing_entry.entry_id, result.config
                    )
                    self.hass.config_entries.async_update_entry(
                        existing_entry,
                        # Unchanged for an entry already keyed by this user_id;
                        # for the other two generations this is what makes
                        # the account guard apply from now on. If the token
                        # endpoint sent no user_id there is nothing to adopt.
                        unique_id=result.config.user_id or existing_entry.unique_id,
                        # Emptied rather than carried forward: entries from
                        # upstream v1.0.0 to v1.2.x held the login and the
                        # plaintext password here, and the store above is
                        # the only copy of the credential anything reads.
                        data={},
                    )
                    await self.hass.config_entries.async_reload(existing_entry.entry_id)
                    return self.async_abort(reason="reauth_successful")
            else:
                errors = result.errors

        # The schema is the same as the user step, but the step_id is not:
        # Home Assistant routes a submitted form to async_step_<step_id>, so
        # "user" would hand the reply to async_step_user, which aborts with
        # already_configured because this unique_id is already set up.
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=AUTH_DATA_SCHEMA,
            errors=errors,
            description_placeholders={"sensi_url": SENSI_LOGIN_URL},
        )


@dataclass
class LoginResponse:
    """Response from login attempt."""

    errors: dict[str, str] | None
    config: AuthenticationConfig
