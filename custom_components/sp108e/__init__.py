"""The sp108e integration."""
from __future__ import annotations

from datetime import timedelta
from functools import partial
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .pyledshop import WifiLedShopLight

PLATFORMS: list[str] = ["light", "number", "select", "sensor"]
_LOGGER = logging.getLogger(__name__)
SCAN_INTERVAL = timedelta(seconds=30)  # same as HA's default for lights


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up sp108e from a config entry."""
    config = {**entry.data, **entry.options}
    # One SYNC poll for all entities: they go unavailable when it fails, and keep
    # updating even if the light entity itself is disabled
    coordinator = DataUpdateCoordinator(
        hass, _LOGGER, config_entry=entry, name=entry.data["name"],
        update_interval=SCAN_INTERVAL,
    )
    # Create the light once so all platforms share the same instance
    try:
        light = await hass.async_add_executor_job(partial(
            WifiLedShopLight, entry.data["host"], entry.data["name"], config, coordinator
        ))
    except ConnectionError as err:
        # Controller offline: HA retries setup later
        raise ConfigEntryNotReady(f"SP108E at {entry.data['host']} unreachable") from err
    light._hass = hass

    async def _async_poll():
        try:
            await light.async_sync()
        except ConnectionError as err:
            raise UpdateFailed(str(err)) from err

    coordinator.update_method = _async_poll
    # Initial SYNC so all entities have values from the start (else: setup retried)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = light
    # Entities aren't removed on HA stop: end a running pixel preview explicitly
    entry.async_on_unload(hass.bus.async_listen_once(
        EVENT_HOMEASSISTANT_STOP, lambda _event: light.stop_preview()
    ))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
