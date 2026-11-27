import voluptuous as vol
from homeassistant.config_entries import OptionsFlowWithReload

from .pyledshop.effects import MONO_EFFECTS, PRESET_EFFECTS

ALL_EFFECTS = list({**MONO_EFFECTS, **PRESET_EFFECTS}.keys())
DEFAULT_EFFECT = "Solid (custom color)"


class OptionsFlowHandler(OptionsFlowWithReload):
    """Reloads the entry automatically when options change."""

    async def async_step_init(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(data=user_input)

        current = {**self.config_entry.data, **self.config_entry.options}
        effect = current.get("effect", DEFAULT_EFFECT)
        if effect not in ALL_EFFECTS:  # entries created before effect validation
            effect = DEFAULT_EFFECT

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional("effect", default=effect): vol.In(ALL_EFFECTS),
                    vol.Optional(
                        "speed",
                        default=current.get("speed", 255),
                    ): vol.All(vol.Coerce(int), vol.Clamp(min=0, max=255)),
                }
            ),
        )
