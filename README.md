# SP108E integration

* Toggle on/off
* Brightness
* Color changing (RGB + HS)
* UI color state
* Effects (mono-color + 180 presets, plus `DEMO`: controller cycles through the presets by itself)
* White channel for RGBW chips (IC Type `SK6812_RGBW` or `TM1814`): the light switches to an RGBW color picker
* Custom effects 1–12 (the ones recorded with the phone app)
* Recorded Patterns (diagnostic sensor): how many custom patterns are recorded on the controller
* Effect Speed (number entity)
* Strip setup: IC Type, Color Order, LEDs per Segment and Segments (under the device's Configuration section).
  The controller supports at most 2048 LEDs in total (LEDs per segment × segments); larger values are refused
  because the controller would reset its layout to defaults.
* `sp108e.show_pixels` service: one color per LED (up to 300), e.g. for progress bars or notifications.
  The controller shows such a frame for only 1–3 s, so the integration resends it until the next command
  to the light (or for `duration` seconds); then the strip returns to its previous state. It also shows
  with the light off and uses the current brightness.
  ```yaml
  action: sp108e.show_pixels
  target:
    entity_id: light.led_strip
  data:
    pixels: [[255, 0, 0], [255, 0, 0], [0, 0, 0], [0, 255, 0]]
    duration: 10
  ```
  With `scroll: true` the pixels move along the strip (re-entering at the start) at `speed` LEDs per second,
  1–20 (default 20). Faster is refused: after a 30 fps test the controller hung until power-cycled.
* `sp108e.record_custom_effect` / `sp108e.delete_custom_effect` services: manage the custom effects
  without the LED Shop app. Recording stores `pixels` (same format as `show_pixels`) as the next
  Custom Effect, up to 12: the controller always appends it (slot = recorded effects + 1), and the
  action's response gives the slot (`response_variable` in scripts); with `scroll: true` it moves once around the strip and loops seamlessly,
  at the Effect Speed (an effect is always 300 steps: on shorter strips some LED steps last two).
  With `bounce: true` the pattern slides to the start of the strip and back to where it is, once per loop
  (e.g. 5 lit LEDs at the end of the strip: end → start → end).
  Deleting a `slot` moves the effects after it down one place.
  ```yaml
  action: sp108e.record_custom_effect
  target:
    entity_id: light.led_strip
  data:
    pixels: [[255, 0, 0], [255, 128, 0], [255, 255, 0]]
    scroll: true
  ```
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

### Tests

```
pip install pytest
pytest tests
```

Home Assistant is not needed: `tests/conftest.py` stubs the parts the integration imports and fakes the controller.

### Credits

Based on [samhstein/sp108e_ws2815](https://github.com/samhstein/sp108e_ws2815) and
[kylezimmerman/pyledshop](https://github.com/kylezimmerman/pyledshop).
