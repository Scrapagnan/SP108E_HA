from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .pyledshop.constants import MAX_LEDS_PER_SEGMENT, MAX_SEGMENTS, MAX_TOTAL_LEDS
from .pyledshop.effect_speed_entity import EffectSpeedEntity


async def async_setup_entry(hass, entry, async_add_entities):
    """Set up the number entities for SP108E."""
    # unique_id is read from the device in the light's constructor
    light = entry.runtime_data
    async_add_entities(
        [
            EffectSpeedEntity(light),
            Sp108eSetupNumber(
                light, "LEDs per Segment", "leds_per_segment", "segments",
                MAX_LEDS_PER_SEGMENT, light.set_lights_per_segment,
            ),
            Sp108eSetupNumber(
                light, "Segments", "segments", "leds_per_segment",
                MAX_SEGMENTS, light.set_segments,
            ),
        ]
    )


class Sp108eSetupNumber(CoordinatorEntity, NumberEntity):
    """Strip layout value backed by the controller's SYNC state."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 1  # 0 resets the controller to 60 x 10
    _attr_native_step = 1

    def __init__(self, light, label, attr, other_attr, max_value, setter):
        super().__init__(light.coordinator)
        self._light = light
        self._attr = attr
        self._other_attr = other_attr  # the other factor of the LED total
        self._max_value = max_value
        self._setter = setter
        self._attr_name = f"{light.name} {label}"
        self._attr_unique_id = f"{light.unique_id}_{attr}"
        self._attr_device_info = light.device_info

    @property
    def native_max_value(self):
        # Controller max is MAX_TOTAL_LEDS in total (LEDs/segment x segments)
        other = getattr(self._light, self._other_attr) or 1
        return min(self._max_value, MAX_TOTAL_LEDS // other)

    @property
    def native_value(self):
        return getattr(self._light, self._attr)

    async def async_set_native_value(self, value):
        try:
            await self._light.async_run_command(self._setter, int(value))
        except ValueError as err:  # over the controller's limits: nothing was sent
            raise ServiceValidationError(str(err)) from err
