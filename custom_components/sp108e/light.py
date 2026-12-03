import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.helpers import entity_platform
from homeassistant.helpers.entity_platform import AddEntitiesCallback

# Pixels are checked by WifiLedShopLight.async_show_pixels (layout depends on the strip)
SHOW_PIXELS_SCHEMA = {
    vol.Required("pixels"): list,
    vol.Optional("duration"): vol.All(vol.Coerce(float), vol.Range(min=1, max=3600)),
    vol.Optional("scroll"): bool,
    vol.Optional("speed"): vol.All(vol.Coerce(int), vol.Range(min=1, max=20)),
}
RECORD_CUSTOM_EFFECT_SCHEMA = {
    vol.Required("pixels"): list,
    vol.Optional("scroll"): bool,    vol.Optional("bounce"): bool,
}
# Upper bound checked by WifiLedShopLight.async_delete_custom_effect (recorded count)
DELETE_CUSTOM_EFFECT_SCHEMA = {
    vol.Required("slot"): vol.All(vol.Coerce(int), vol.Range(min=1, max=12)),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up sp108e light from a config entry."""
    # State already read by the coordinator's first refresh
    async_add_entities([entry.runtime_data])
    platform = entity_platform.async_get_current_platform()
    platform.async_register_entity_service(
        "show_pixels", SHOW_PIXELS_SCHEMA, "async_show_pixels"
    )
    platform.async_register_entity_service(
        "record_custom_effect", RECORD_CUSTOM_EFFECT_SCHEMA, "async_record_custom_effect",
        supports_response=SupportsResponse.OPTIONAL,  # {"slot": n}: where it was stored
    )
    platform.async_register_entity_service(
        "delete_custom_effect", DELETE_CUSTOM_EFFECT_SCHEMA, "async_delete_custom_effect"
    )
