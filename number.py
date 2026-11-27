from .pyledshop.effect_speed_entity import EffectSpeedEntity


async def async_setup_entry(hass, entry, async_add_entities):
    """Set up the number entities for SP108E."""
    # unique_id is read from the device in the light's constructor
    async_add_entities([EffectSpeedEntity(entry.runtime_data)], update_before_add=True)
