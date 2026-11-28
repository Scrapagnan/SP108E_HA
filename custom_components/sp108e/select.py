"""Strip setup selects for SP108E: LED chip type and color order."""
from homeassistant.components.select import SelectEntity
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .pyledshop.constants import COLOR_ORDERS, IC_TYPES


async def async_setup_entry(hass, entry, async_add_entities):
    light = entry.runtime_data
    async_add_entities(
        [
            Sp108eSelect(light, "IC Type", "ic_type", IC_TYPES, light.set_ic_type),
            Sp108eSelect(
                light, "Color Order", "color_order", COLOR_ORDERS, light.set_color_order
            ),
        ]
    )


class Sp108eSelect(CoordinatorEntity, SelectEntity, RestoreEntity):
    """Config select backed by one byte of the controller's SYNC state."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, light, label, attr, values, setter):
        super().__init__(light.coordinator)
        self._light = light
        self._attr = attr
        self._values = values
        self._setter = setter
        self._chosen = None  # last option picked, to tell apart aliases of one byte
        self._attr_name = f"{light.name} {label}"
        self._attr_unique_id = f"{light.unique_id}_{attr}"
        self._attr_options = list(values)
        self._attr_device_info = light.device_info

    async def async_added_to_hass(self):
        await super().async_added_to_hass()  # coordinator listener
        last = await self.async_get_last_state()
        if last and last.state in self._values:
            self._chosen = last.state

    @property
    def current_option(self):
        # Several options can share a byte (WS2811/WS2815): keep the one picked
        # while the device still reports its value, else the first match.
        # Unknown byte (newer firmware) shows as no selection.
        value = getattr(self._light, self._attr)
        if self._values.get(self._chosen) == value:
            return self._chosen
        return next((k for k, v in self._values.items() if v == value), None)

    async def async_select_option(self, option):
        await self._light.async_run_command(self._setter, self._values[option])
        self._chosen = option
        self.async_write_ha_state()
