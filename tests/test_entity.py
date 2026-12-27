"""Tests for Sensi entity module."""

from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.sensi.auth import AuthenticationError
from custom_components.sensi.const import (
    MAX_CONSECUTIVE_CONNECTION_FAILURES,
    SENSI_ATTRIBUTION,
    SENSI_DOMAIN,
)
from custom_components.sensi.entity import SensiDescriptionEntity, SensiEntity
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.entity import EntityDescription
from homeassistant.util import dt as dt_util

CLIENT = "custom_components.sensi.client.SensiClient"


class TestSensiEntity:
    """Test cases for SensiEntity class."""

    def test_sensi_entity_init(self, mock_device, mock_coordinator):
        """Test SensiEntity initialization."""
        entity = SensiEntity(mock_device, mock_coordinator.config_entry)

        assert entity._device == mock_device  # noqa: SLF001
        assert entity.coordinator == mock_coordinator
        assert entity.has_entity_name is True
        assert entity.attribution == SENSI_ATTRIBUTION
        assert entity.unique_id == mock_device.identifier

    def test_sensi_entity_device_info(self, mock_coordinator, mock_device):
        """Test SensiEntity device info is correctly set."""
        entity = SensiEntity(mock_device, mock_coordinator.config_entry)

        device_info = entity.device_info
        assert device_info["identifiers"] == {(SENSI_DOMAIN, mock_device.identifier)}
        assert device_info["name"] == mock_device.name
        assert device_info["manufacturer"] == "Sensi"
        assert device_info["model"] == mock_device.info.model_number
        assert device_info["serial_number"] == mock_device.info.serial_number

    def test_sensi_entity_unique_id_uses_device_identifier(
        self, mock_coordinator, mock_device
    ):
        """Test SensiEntity unique_id is based on device identifier."""
        entity = SensiEntity(mock_device, mock_coordinator.config_entry)

        assert entity.unique_id == mock_device.identifier

    @pytest.mark.parametrize(
        ("failed_count", "expected_available"),
        [
            (0, True),
            (MAX_CONSECUTIVE_CONNECTION_FAILURES, True),
            (MAX_CONSECUTIVE_CONNECTION_FAILURES + 1, False),
        ],
    )
    def test_sensi_entity_availability_depends_on_connection_failures(
        self, mock_device, mock_coordinator, failed_count, expected_available
    ):
        """Test entity availability respects the connection failure limit."""
        mock_coordinator._consecutive_failed_count = failed_count  # noqa: SLF001
        entity = SensiEntity(mock_device, mock_coordinator.config_entry)

        assert entity.available is expected_available

    @pytest.mark.parametrize(
        ("missed_count", "expected_available"),
        [
            (0, True),
            (MAX_CONSECUTIVE_CONNECTION_FAILURES, True),
            (MAX_CONSECUTIVE_CONNECTION_FAILURES + 1, False),
        ],
    )
    def test_sensi_entity_availability_depends_on_missed_refreshes(
        self, mock_device, mock_coordinator, missed_count, expected_available
    ):
        """Test entity availability respects the missed refresh limit."""
        mock_device.missed_refreshes = missed_count
        entity = SensiEntity(mock_device, mock_coordinator.config_entry)

        assert entity.available is expected_available

    def test_sensi_entity_unavailable_when_device_offline(
        self, mock_device, mock_coordinator
    ):
        """Test entity is unavailable when the device is offline."""
        mock_device.state.status = "offline"
        entity = SensiEntity(mock_device, mock_coordinator.config_entry)

        assert entity.available is False

    def test_sensi_entity_unavailable_after_auth_failure(
        self, mock_device, mock_coordinator
    ):
        """A rejected refresh token makes the entity unavailable.

        Home Assistant stops polling after ConfigEntryAuthFailed, so the
        connection failure count never moves; the entity has to look at the
        failed update itself.
        """
        mock_coordinator.last_update_success = False
        mock_coordinator.last_exception = ConfigEntryAuthFailed()
        entity = SensiEntity(mock_device, mock_coordinator.config_entry)

        assert entity.available is False

    async def test_entities_unavailable_after_refresh_token_rejected(
        self,
        hass,
        mock_coordinator,
        mock_auth_data,
        mock_device,
        enable_custom_integrations,
    ):
        """After the refresh token is rejected no entity keeps its frozen value."""
        entry = mock_coordinator.config_entry
        revoked = AsyncMock(side_effect=AuthenticationError("refresh token revoked"))
        with (
            patch(f"{CLIENT}.wait_for_devices"),
            patch(f"{CLIENT}.get_devices", return_value=[mock_device]),
            patch(
                f"{CLIENT}.get_reported_identifiers",
                return_value={mock_device.identifier},
            ),
            patch(f"{CLIENT}.stop"),
            patch(
                "homeassistant.helpers.storage.Store.async_load",
                return_value=mock_auth_data,
            ),
        ):
            await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()

            with patch(f"{CLIENT}.async_update_devices", revoked):
                for minutes in (1, 2, 3, 10):
                    async_fire_time_changed(
                        hass, dt_util.utcnow() + timedelta(minutes=minutes)
                    )
                    await hass.async_block_till_done()

        # HA stops polling after the auth failure, so only one refresh ran.
        assert revoked.await_count == 1
        for entity_id in (
            "climate.sensi_living_room",
            "binary_sensor.sensi_living_room_online",
        ):
            assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    @pytest.mark.parametrize(
        ("key", "expected_entity_id"),
        [
            (None, "sensor.sensi_living_room"),
            ("battery", "sensor.sensi_living_room_battery"),
            # async_generate_entity_id slugifies, so a capitalised key such as
            # the humidification switch's still gives a lower-case entity_id.
            ("Humidification", "sensor.sensi_living_room_humidification"),
        ],
    )
    def test_set_entity_id_uses_the_device_name_and_key(
        self, hass, mock_device, mock_coordinator, key, expected_entity_id
    ):
        """The entity_id is sensi_<device name>, plus _<key> when one is given."""
        entity = SensiEntity(mock_device, mock_coordinator.config_entry)

        entity._set_entity_id(hass, "sensor.{}", key)  # noqa: SLF001

        assert entity.entity_id == expected_entity_id

    async def test_set_entity_id_avoids_an_entity_id_already_in_use(
        self, hass, mock_device, mock_coordinator
    ):
        """A taken entity_id gets a numeric suffix rather than being reused."""
        hass.states.async_set("sensor.sensi_living_room_battery", "50")
        entity = SensiEntity(mock_device, mock_coordinator.config_entry)

        entity._set_entity_id(hass, "sensor.{}", "battery")  # noqa: SLF001

        assert entity.entity_id == "sensor.sensi_living_room_battery_2"


class TestSensiDescriptionEntity:
    """Test cases for SensiDescriptionEntity class."""

    def test_sensi_description_entity_init(self, mock_device, mock_coordinator):
        """Test SensiDescriptionEntity initialization."""
        description = EntityDescription(key="test_key")
        entity = SensiDescriptionEntity(
            mock_device, description, mock_coordinator.config_entry
        )

        assert entity._device == mock_device  # noqa: SLF001# noqa: SLF001
        assert entity.coordinator == mock_coordinator
        assert entity.entity_description == description
        assert entity.has_entity_name is True
        assert entity.attribution == SENSI_ATTRIBUTION

    def test_sensi_description_entity_unique_id_includes_description_key(
        self, mock_device, mock_coordinator
    ):
        """Test SensiDescriptionEntity unique_id includes description key."""
        description = EntityDescription(key="custom_key")
        entity = SensiDescriptionEntity(
            mock_device, description, mock_coordinator.config_entry
        )

        expected_unique_id = f"{mock_device.identifier}_custom_key"
        assert entity.unique_id == expected_unique_id

    def test_sensi_description_entity_different_keys_create_different_ids(
        self, mock_coordinator, mock_device
    ):
        """Test different description keys create different unique IDs."""
        description1 = EntityDescription(key="key1")
        description2 = EntityDescription(key="key2")
        mock_entry = mock_coordinator.config_entry

        entity1 = SensiDescriptionEntity(mock_device, description1, mock_entry)
        entity2 = SensiDescriptionEntity(mock_device, description2, mock_entry)

        assert entity1.unique_id != entity2.unique_id
        assert "key1" in entity1.unique_id
        assert "key2" in entity2.unique_id

    def test_sensi_description_entity_device_info(self, mock_coordinator, mock_device):
        """Test SensiDescriptionEntity device info is correctly set."""
        description = EntityDescription(key="test_key")
        entity = SensiDescriptionEntity(
            mock_device, description, mock_coordinator.config_entry
        )

        device_info = entity.device_info
        assert device_info["identifiers"] == {(SENSI_DOMAIN, mock_device.identifier)}
        assert device_info["name"] == mock_device.name
        assert device_info["manufacturer"] == "Sensi"

    def test_sensi_description_entity_with_special_characters_in_key(
        self, mock_coordinator, mock_device
    ):
        """Test SensiDescriptionEntity creation."""
        description = EntityDescription(key="test_key_with_underscores")
        entity = SensiDescriptionEntity(
            mock_device, description, mock_coordinator.config_entry
        )

        assert isinstance(entity, SensiEntity)
        expected_unique_id = f"{mock_device.identifier}_test_key_with_underscores"
        assert entity.unique_id == expected_unique_id
