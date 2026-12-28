"""Sensi thermostat binary sensors."""

from homeassistant.components.binary_sensor import (
    ENTITY_ID_FORMAT,
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import SensiConfigEntry, SensiDevice
from .entity import SensiDescriptionEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SensiConfigEntry,
    async_add_entities: AddEntitiesCallback,
):
    """Set up Sensi thermostat sensors."""

    coordinator = entry.runtime_data
    online_description = BinarySensorEntityDescription(
        key="online",
        name="Online",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
    )

    entities = [
        OnlineBinarySensorEntity(hass, device, online_description, entry)
        for device in coordinator.get_devices()
    ]

    async_add_entities(entities)


class OnlineBinarySensorEntity(SensiDescriptionEntity, BinarySensorEntity):
    """Representation of a Sensi online status sensor."""

    entity_description: BinarySensorEntityDescription = None

    def __init__(
        self,
        hass: HomeAssistant,
        device: SensiDevice,
        description: BinarySensorEntityDescription,
        entry: SensiConfigEntry,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(device, description, entry)

        self._set_entity_id(hass, ENTITY_ID_FORMAT, description.key)

    @property
    def is_on(self) -> bool | None:
        """Return true if the binary sensor is on."""
        return self._state.is_online

    @property
    def available(self) -> bool:
        """Return if the data is available."""

        # The super class also requires the device to be online, which this sensor
        # reports. Only require the state to be current: no rejected token, and
        # neither the connection nor this thermostat silent for too long.
        return self._updates_ok
