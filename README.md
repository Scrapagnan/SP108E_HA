# SP108E integration

* Toggle on/off
* Brightness
* Color changing (RGB + HS)
* UI color state
* Effects (mono-color + 100+ presets)
* Effect Speed (number entity)
* Auto change to solid color when color is selected
* Default effect and speed configurable via the UI
* Multiple controllers supported (one per IP)

### Installation

Via the Home Assistant Marketplace (or HACS): **Settings → Marketplace → Add from link** →
`Scrapagnan/SP108E_HA` → **Install**, then set up the controller in the flow that opens.

Manual: copy `custom_components/sp108e/` into `<config_dir>/custom_components/`, restart Home Assistant, then
**Settings → Devices & Services → + Add Integration** → search **SP108E**.

### Configuration

- `host`: IP address of the controller (required)
- `name`: Friendly name (required)
- `effect`: default effect applied when the light is turned on
- `speed`: default speed 0–255

Default effect and speed can be changed later via
**Settings → Devices & Services → your controller → ⋮ → Configure**.

### Update

New GitHub releases show up as an update entity in Home Assistant. Install it, then restart.

### Credits

Based on [samhstein/sp108e_ws2815](https://github.com/samhstein/sp108e_ws2815) and
[kylezimmerman/pyledshop](https://github.com/kylezimmerman/pyledshop).
