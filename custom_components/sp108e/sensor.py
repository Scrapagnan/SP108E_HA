"""Diagnostic sensors for SP108E."""
from homeassistant.components.sensor import SensorEntity
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([Sp108eRecordedPatternsSensor(entry.runtime_data)])


class Sp108eRecordedPatternsSensor(CoordinatorEntity, SensorEntity):
    """Custom patterns recorded with the phone app (SYNC byte 14)."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:animation-play"

    def __init__(self, light):
        super().__init__(light.coordinator)
        self._light = light
        self._attr_name = f"{light.name} Recorded Patterns"
        self._attr_unique_id = f"{light.unique_id}_recorded_patterns"
        self._attr_device_info = light.device_info

    @property
    def native_value(self):
        return self._light.recorded_patterns
