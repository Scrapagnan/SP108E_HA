"""The sp108e integration."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .pyledshop import WifiLedShopLight

PLATFORMS: list[str] = ["light", "number"]


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up the sp108e component."""
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up sp108e from a config entry."""
    config = {**entry.data, **entry.options}
    # Create the light once so light and number platforms share the same instance
    light = await hass.async_add_executor_job(
        WifiLedShopLight, entry.data["host"], entry.data["name"], config
    )
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = light

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry):
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return unload_ok
