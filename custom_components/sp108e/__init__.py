"""The sp108e integration."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .pyledshop import WifiLedShopLight

PLATFORMS: list[str] = ["light", "number", "select", "sensor"]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up sp108e from a config entry."""
    config = {**entry.data, **entry.options}
    # Create the light once so light and number platforms share the same instance
    try:
        light = await hass.async_add_executor_job(
            WifiLedShopLight, entry.data["host"], entry.data["name"], config
        )
        # Initial SYNC so select/number entities have values from the start
        await hass.async_add_executor_job(light.update)
    except ConnectionError as err:
        # Controller offline: HA retries setup later
        raise ConfigEntryNotReady(f"SP108E at {entry.data['host']} unreachable") from err
    entry.runtime_data = light

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
