import socket
import logging
import asyncio
import threading
from time import sleep, monotonic
from .effects import ALL_EFFECTS, CUSTOM_EFFECTS, CUSTOM_MODE, DEMO_EFFECT
from .constants import (
    Command, CommandFlag, MAX_LEDS_PER_SEGMENT, MAX_SEGMENTS, MAX_TOTAL_LEDS, RGBW_IC_TYPES,
    StatePosition,
)
from .utils import clamp, preview_frame
from .WifiLedShopLightState import WifiLedShopLightState

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_BRIGHTNESS_PCT,
    ATTR_BRIGHTNESS_STEP,
    ATTR_BRIGHTNESS_STEP_PCT,
    ATTR_HS_COLOR,
    ATTR_RGBW_COLOR,
    ATTR_WHITE,
    ATTR_EFFECT,
    ColorMode,
    LightEntityFeature,
    LightEntity,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.update_coordinator import CoordinatorEntity
import homeassistant.util.color as color_util

_LOGGER = logging.getLogger(__name__)

# How long (s) after a command our desired values override what SYNC reports.
# After that the device is the source of truth again, so changes made from the
# app/remote show up in HA. Raise it if the controller reports stale state longer.
DESIRED_HOLD_SECONDS = 10

# CMD_CUSTOM_PREVIEW timings, tested on hardware: a frame stays on the strip only
# 1-3 s, and a connection stops answering after ~5-6 s
PREVIEW_FRAME_INTERVAL = 0.5
PREVIEW_RECONNECT_SECONDS = 4
# Replies take ~25 ms; a frame stays lit 1-3 s, so reconnect before the strip goes dark
PREVIEW_REPLY_TIMEOUT = 1
# Scrolling: one frame per LED step. 20 fps ran 10 min fine; after 30 fps the
# controller once hung until power-cycled
PREVIEW_MAX_SPEED = 20
PREVIEW_WARN_FAILURES = 5  # failed (re)connections in a row before a warning
# Custom effect recording, as the LED Shop app does it (decompiled, tested): exactly
# 300 preview-format rows, played back at the Effect Speed; the controller holds 12
RECORD_ROWS = 300
MAX_RECORDS = 12
SYNC_REPLY_LEN = 17


class WifiLedShopLight(CoordinatorEntity, LightEntity):
    """A Wifi LED Shop Light."""

    def __init__(self, ip, name, config, coordinator=None, port=8189, timeout=3, retries=5):
        # The coordinator polls SYNC for all entities of the controller
        super().__init__(coordinator)
        self._ip = ip
        self._default_effect = config.get("effect", "Solid (custom color)")
        self._default_speed = config.get("speed", 255)
        self._port = port
        self._timeout = timeout
        self._retries = retries
        self._state = WifiLedShopLightState()
        self._hass = None  # Set at entry setup, so polling works with the light disabled
        self._update_lock = asyncio.Lock()
        self._brightness_task = None  # For debouncing brightness changes
        # Serializes command sequences (turn_on/off, config entities, debounced
        # brightness) so their commands never interleave
        self._command_lock = asyncio.Lock()
        # One socket at a time: also covers SYNC polling, which runs outside
        # _command_lock (turn_on itself syncs while holding it)
        self._socket_lock = threading.Lock()
        self._desired_brightness = None  # Source of truth for brightness
        self._desired_state = None  # Source of truth for on/off state
        self._desired_color = None  # Source of truth for color
        self._desired_effect = None  # Source of truth for effect
        self._desired_until = 0.0  # monotonic() deadline for the desired_* overrides

        self._custom_effect = None  # last custom effect set: SYNC can't tell them apart

        # Per-pixel preview kept alive by a background thread until this is set
        self._preview_stop = threading.Event()
        self._preview_stop.set()
        self._preview_task = None
        self._preview_lock = asyncio.Lock()
        self._preview_stops = 0  # bumped by stop_preview: a pending preview checks it
        self._preview_failures = 0  # failed preview connections in a row (offline check)

        self._attr_name = name
        self._attr_supported_features = LightEntityFeature.EFFECT

        # No fallback ID: an IP-based ID would change the entity's unique_id
        # whenever the controller is offline at startup (duplicate entities).
        # ConnectionError here lets the caller raise ConfigEntryNotReady.
        id_response = self.send_command(Command.GET_ID, [])
        if not id_response:
            raise ConnectionError(f"No ID received from {ip}:{port}")
        self._attr_unique_id = id_response.decode("utf-8")

        # Don't update during init - let async_added_to_hass handle it

    def set_color(self, r=0, g=0, b=0):
        r, g, b = clamp(r), clamp(g), clamp(b)
        target = (r, g, b)

        # Send the color command once
        self.send_command(Command.SET_COLOR, [r, g, b])
        self._desired_color = target
        self._state.color = target

        # Best-effort verification: read back state once and, if the color
        # does not match what we requested, resend the command a second time.
        try:
            response = self.send_command(Command.SYNC, [])
            if response:
                verify_state = WifiLedShopLightState()
                verify_state.update_from_sync(bytearray(response))
                if verify_state.color != target:
                    _LOGGER.debug(
                        "Color verification mismatch (got %s, expected %s); resending",
                        verify_state.color,
                        target,
                    )
                    self.send_command(Command.SET_COLOR, [r, g, b])
                    self._desired_color = target
                    self._state.color = target
        except Exception as e:
            # If verification fails (timeout, etc.), don't break the flow –
            # we already sent the color command once.
            _LOGGER.debug("Color verification failed: %s", e)

    def set_brightness(self, brightness=0):
        brightness = clamp(brightness)
        self.send_command(Command.SET_BRIGHTNESS, [brightness])
        # Set as source of truth - this is what we want
        self._desired_brightness = brightness
        # Update state optimistically for immediate feedback
        self._state.brightness = brightness

    def set_white(self, white=0):
        white = clamp(white)
        self.send_command(Command.SET_WHITE, [white])
        self._state.white = white

    def set_speed(self, speed=0):
        speed = clamp(speed)
        self.send_command(Command.SET_SPEED, [speed])
        # Tested: the controller now and then drops it (SYNC right after still had
        # the old speed). SYNC reports the speed, so check and resend once.
        try:
            response = self.send_command(Command.SYNC, [])
            if response and response[StatePosition.SPEED] != speed:
                _LOGGER.debug("Speed %s not applied (got %s); resending", speed,
                              response[StatePosition.SPEED])
                self.send_command(Command.SET_SPEED, [speed])
        except (OSError, IndexError) as e:
            _LOGGER.debug("Speed verification failed: %s", e)
        # Optimistic update so the Effect Speed number entity reflects it immediately
        self._state.speed = speed

    def set_effect(self, effect, brightness=None):
        if effect in CUSTOM_EFFECTS:
            self.set_custom(CUSTOM_EFFECTS[effect])
            self._custom_effect = self._desired_effect = effect
            if brightness is not None:
                self.set_brightness(brightness)
            return
        if effect not in ALL_EFFECTS:
            _LOGGER.warning("Unknown effect: %s", effect)
            return
        preset = ALL_EFFECTS[effect]
        if effect == DEMO_EFFECT:
            self.send_command(Command.AUTO_MODE, [])
        else:
            # Don't clamp preset values - they can be 0-212
            # MonoEffect values are 205-212, PRESET_EFFECTS are 0-179
            coming_from_solid = self._state.mode == ALL_EFFECTS["Solid (custom color)"]
            self.send_command(Command.SET_PRESET, [preset])
            if coming_from_solid and effect != "Solid (custom color)":
                # Controller often ignores the first preset after Solid; send it again
                sleep(0.5)
                self.send_command(Command.SET_PRESET, [preset])
        # Set as source of truth - this is what we want
        self._desired_effect = effect
        self._custom_effect = None
        # Update state optimistically for immediate feedback
        self._state.mode = preset
        # If brightness is provided with effect, set it too
        if brightness is not None:
            self.set_brightness(brightness)

    def set_custom(self, custom):
        custom = clamp(custom, 1, 12)
        # Tested: with the strip on, a single SET_CUSTOM is often ignored (only the
        # brightness changed) and SYNC doesn't tell the slot: always send it twice
        self.send_command(Command.SET_CUSTOM, [custom])
        sleep(0.12)
        self.send_command(Command.SET_CUSTOM, [custom])
        self._state.mode = CUSTOM_MODE

    def _toggle_sync(self, desired_state=None):
        """Toggle the light state (synchronous).
        
        Args:
            desired_state: If provided, toggle until this state is reached.
                          None means just toggle once.
        """
        if desired_state is not None:
            # Toggle until we reach desired state
            max_attempts = 3
            for attempt in range(max_attempts):
                self.send_command(Command.TOGGLE, [])
                # Small delay to let device process
                sleep(0.1)
                # Check if we need to toggle again
                if attempt < max_attempts - 1:
                    # Sync to check actual state
                    try:
                        response = self.send_command(Command.SYNC, [])
                        if response:
                            actual_state = bytearray(response)[1]  # IS_ON position
                            if bool(actual_state) == desired_state:
                                break
                    except:
                        pass
        else:
            # Just toggle once
            self.send_command(Command.TOGGLE, [])
        
        # Update desired state as source of truth
        if desired_state is not None:
            self._desired_state = desired_state
            self._state.is_on = desired_state
        else:
            # Toggle desired state
            self._desired_state = not self._state.is_on if self._desired_state is None else not self._desired_state
            self._state.is_on = self._desired_state

    async def _sync_state(self):
        """Force sync state from device."""
        await self.async_update()

    async def async_turn_on(self, **kwargs):
        """Turn on the light with optional parameters (async)."""
        if self._hass is None:
            return
        self.stop_preview()

        # DEMO cycles the presets with their own colors: a color makes no sense
        effect = kwargs.get(ATTR_EFFECT)
        if effect in CUSTOM_EFFECTS and effect not in self.effect_list:
            # The controller would show plain white and HA would report the empty slot
            recorded = self._state.recorded_patterns or 0
            raise ServiceValidationError(
                f"{effect} is not recorded ({recorded} custom effects recorded)"
            )
        if effect == DEMO_EFFECT and (
            "rgb_color" in kwargs or ATTR_HS_COLOR in kwargs or ATTR_RGBW_COLOR in kwargs
        ):
            raise ServiceValidationError(
                f"Effect {DEMO_EFFECT} cannot be combined with a color"
            )

        async with self._command_lock:
            # 1) Determine current on/off state from device/desired state
            if self._desired_state is None or monotonic() > self._desired_until:
                await self._sync_state()
            is_on = (
                self._desired_state
                if self._desired_state is not None
                else self._state.is_on
            )

            # 2) If off, turn on first so subsequent commands are applied while on
            if not is_on:
                await self._hass.async_add_executor_job(self._toggle_sync, True)
                self._desired_state = True
                self._state.is_on = True
                self.async_write_ha_state()

            # 3) Process all provided parameters
            #    Handle brightness separately (including *_pct and *_step variants)
            current_brightness = (
                self._desired_brightness
                if self._desired_brightness is not None
                else self._state.brightness
            )

            brightness_value = None
            if ATTR_BRIGHTNESS in kwargs and kwargs[ATTR_BRIGHTNESS] is not None:
                brightness_value = kwargs[ATTR_BRIGHTNESS]
            elif ATTR_BRIGHTNESS_PCT in kwargs and kwargs[ATTR_BRIGHTNESS_PCT] is not None:
                brightness_value = int(255 * kwargs[ATTR_BRIGHTNESS_PCT] / 100)
            elif ATTR_BRIGHTNESS_STEP in kwargs and kwargs[ATTR_BRIGHTNESS_STEP] is not None:
                brightness_value = clamp(current_brightness + kwargs[ATTR_BRIGHTNESS_STEP])
            elif (
                ATTR_BRIGHTNESS_STEP_PCT in kwargs
                and kwargs[ATTR_BRIGHTNESS_STEP_PCT] is not None
            ):
                delta = int(255 * kwargs[ATTR_BRIGHTNESS_STEP_PCT] / 100)
                brightness_value = clamp(current_brightness + delta)

            # Remove all brightness-related keys from other params
            other_params = {
                k: v
                for k, v in kwargs.items()
                if k
                not in (
                    ATTR_BRIGHTNESS,
                    ATTR_BRIGHTNESS_PCT,
                    ATTR_BRIGHTNESS_STEP,
                    ATTR_BRIGHTNESS_STEP_PCT,
                )
            }

            # If brightness is the only parameter, use debouncing (slider dragging)
            # Otherwise apply immediately (click or combined with other params)
            use_brightness_debounce = (
                brightness_value is not None and len(other_params) == 0 and self._state.is_on
            )

            # Decide which effect to apply:
            # - If an explicit effect was provided, use it
            # - Else, if an RGB/HS color was provided, force Solid (custom color)
            # - Else, if we just turned the light on, use the configured default effect
            has_rgb = any(
                k in other_params for k in ("rgb_color", ATTR_HS_COLOR, ATTR_RGBW_COLOR)
            )
            explicit_effect = other_params.pop(ATTR_EFFECT, None)

            effect_to_apply = None
            if explicit_effect is not None:
                effect_to_apply = explicit_effect
            elif has_rgb:
                effect_to_apply = "Solid (custom color)"
            elif not is_on:
                effect_to_apply = self._default_effect

            if effect_to_apply is not None:
                effect_brightness = (
                    brightness_value
                    if (brightness_value is not None and not use_brightness_debounce)
                    else None
                )
                # If we are turning the light on from OFF and the caller is only
                # changing the preset (no rgb/hs color), the controller is prone
                # to ignore a single preset command. In that specific case we
                # apply the effect twice with a short delay, mimicking two user
                # presses in the mobile app. For all other cases we apply it
                # once as usual.
                # Not for DEMO: one 0x06 is enough (tested); a second is untested
                if (
                    (not is_on)
                    and (explicit_effect not in (None, DEMO_EFFECT))
                    and (not has_rgb)
                ):
                    for _ in range(2):
                        await self._hass.async_add_executor_job(
                            self.set_effect, effect_to_apply, effect_brightness
                        )
                        await asyncio.sleep(0.12)
                else:
                    await self._hass.async_add_executor_job(
                        self.set_effect, effect_to_apply, effect_brightness
                        )
                    # Give the controller a moment to apply the new effect before
                    # we start sending color/brightness updates. This mirrors the
                    # behavior of the mobile app, which spaces commands slightly.
                    await asyncio.sleep(0.1)
                if explicit_effect is None and not has_rgb:
                    # Default effect applied on power-on: apply the configured speed too
                    await self._hass.async_add_executor_job(
                        self.set_speed, self._default_speed
                    )
                self.async_write_ha_state()

            # Process non-brightness, non-effect parameters immediately
            for k, v in other_params.items():
                if k == "rgb_color":
                    await self._hass.async_add_executor_job(self.set_color, *v)
                    self.async_write_ha_state()
                elif k == ATTR_RGBW_COLOR:
                    *rgb, white = v
                    await self._hass.async_add_executor_job(self.set_color, *rgb)
                    await self._hass.async_add_executor_job(self.set_white, white)
                    self.async_write_ha_state()
                elif k == ATTR_HS_COLOR:
                    r, g, b = color_util.color_hs_to_RGB(*v)
                    await self._hass.async_add_executor_job(self.set_color, r, g, b)
                    self.async_write_ha_state()
                elif k == ATTR_WHITE:
                    await self._hass.async_add_executor_job(self.set_white, v)
                    self.async_write_ha_state()
                elif k == "speed":
                    await self._hass.async_add_executor_job(self.set_speed, v)
                    self.async_write_ha_state()
                else:
                    _LOGGER.debug("Unknown control key: %s", k)

            # Handle brightness
            if brightness_value is not None:
                if use_brightness_debounce:
                    # Cancel any pending brightness operation
                    if self._brightness_task and not self._brightness_task.done():
                        self._brightness_task.cancel()
                        try:
                            await self._brightness_task
                        except asyncio.CancelledError:
                            pass
                    
                    # Optimistic update for immediate UI feedback
                    self._state.brightness = brightness_value
                    self.async_write_ha_state()
                    
                    # Debounce brightness changes (for slider dragging)
                    async def set_brightness_debounced():
                        try:
                            await asyncio.sleep(0.2)  # 200ms debounce
                            async with self._command_lock:
                                await self._hass.async_add_executor_job(
                                    self.set_brightness, brightness_value
                                )
                            # Update UI after debounced command
                            self.async_write_ha_state()
                        except asyncio.CancelledError:
                            pass
                    
                    self._brightness_task = asyncio.create_task(set_brightness_debounced())
                else:
                    # Apply immediately (click or combined with other params)
                    await self._hass.async_add_executor_job(self.set_brightness, brightness_value)
                    self.async_write_ha_state()

            # Ensure internal state reflects on
            self._desired_state = True
            self._state.is_on = True
            # Speed etc. may have changed too: push to all entities
            self.coordinator.async_update_listeners()

    async def async_turn_off(self, **kwargs):
        """Turn off the light (async)."""
        if self._hass is None:
            return
        # The preview shows even with the strip off, where no TOGGLE is sent
        self.stop_preview()

        async with self._command_lock:
            # Check current state (use desired state if available, otherwise sync)
            if self._desired_state is None or monotonic() > self._desired_until:
                await self._sync_state()
            is_on = self._desired_state if self._desired_state is not None else self._state.is_on

            # Turn off if it's on - _toggle_sync sets _desired_state only after
            # the command went through, so a failed send leaves no stale state
            if is_on:
                await self._hass.async_add_executor_job(self._toggle_sync, False)
            else:
                self._desired_state = False
                self._state.is_on = False
            self.coordinator.async_update_listeners()

    def set_ic_type(self, ic_type):
        self.send_command(Command.SET_IC_TYPE, [ic_type])
        self._state.ic_type = ic_type

    def set_color_order(self, color_order):
        self.send_command(Command.SET_COLOR_ORDER, [color_order])
        self._state.color_order = color_order

    # Tested on hardware: the controller checks LEDs/segment x segments <= 2048
    # (against the other value currently stored) and a 0 or a total above that
    # makes it reset to defaults (60 LEDs, sometimes 10 segments). So refuse
    # those values instead of sending them.
    def _check_layout(self, leds_per_segment, segments):
        if not 1 <= leds_per_segment <= MAX_LEDS_PER_SEGMENT:
            raise ValueError(f"LEDs per segment must be 1-{MAX_LEDS_PER_SEGMENT}")
        if not 1 <= segments <= MAX_SEGMENTS:
            raise ValueError(f"Segments must be 1-{MAX_SEGMENTS}")
        if leds_per_segment * segments > MAX_TOTAL_LEDS:
            raise ValueError(
                f"{leds_per_segment} LEDs x {segments} segments = "
                f"{leds_per_segment * segments}, controller max is {MAX_TOTAL_LEDS} LEDs"
            )

    def set_segments(self, segments):
        segments = int(segments)
        self._check_layout(self._state.leds_per_segment or 1, segments)
        self.send_command(Command.SET_SEGMENT_COUNT, [segments])  # one byte
        self._state.segments = segments

    def set_lights_per_segment(self, lights_per_segment):
        lights_per_segment = int(lights_per_segment)
        self._check_layout(lights_per_segment, self._state.segments or 1)
        # Written little-endian although SYNC reports it big-endian (tested)
        data = list(lights_per_segment.to_bytes(2, byteorder='little'))
        self.send_command(Command.SET_LIGHTS_PER_SEGMENT, data)
        self._state.leds_per_segment = lights_per_segment

    async def async_run_command(self, func, *args):
        """Run a blocking setter (e.g. set_speed) without interleaving with other commands."""
        self.stop_preview()  # now, not once the command lock is free (could be a later preview)
        async with self._command_lock:
            await self._hass.async_add_executor_job(func, *args)
        # Config entities don't poll: push the new state to all of them
        self.coordinator.async_update_listeners()

    def stop_preview(self):
        """End the per-pixel preview, if any: the strip goes back to its state."""
        self._preview_stops += 1
        self._preview_stop.set()

    async def async_show_pixels(self, pixels, duration=None, scroll=False,
                                speed=PREVIEW_MAX_SPEED):
        """Show [r, g, b] pixels until another command, or for duration seconds.

        scroll: move the pattern along the strip by one LED per frame (speed LEDs/s),
        re-entering at the start once it leaves the end.
        """
        if self._hass is None:
            return
        if not 1 <= speed <= PREVIEW_MAX_SPEED:
            raise ServiceValidationError(f"Speed must be 1-{PREVIEW_MAX_SPEED} LEDs/s")
        frames = self._frames(pixels, scroll)
        interval = 1 / speed if scroll else PREVIEW_FRAME_INTERVAL
        # Serialized: two overlapping calls would orphan a preview nothing can stop
        async with self._preview_lock:
            stops = await self._async_stop_preview()
            if self._preview_stops != stops:
                # Stopped again (command, removal) while the old preview ended: that wins
                return
            stop = self._preview_stop = threading.Event()
            deadline = None if duration is None else monotonic() + duration
            # Background task: HA shutdown doesn't wait for an until-stopped preview
            self._preview_task = self._hass.async_create_background_task(
                self._async_preview(frames, interval, stop, deadline), "sp108e preview"
            )

    def _frames(self, pixels, scroll, bounce=False):
        """Preview frames for [r, g, b] pixels: one, or one per LED step when moving.

        bounce: the pattern slides to the start of the strip and back to where it is.
        """
        leds = self._state.leds_per_segment or 1
        try:
            if bounce:
                strip = (list(pixels) + [[0, 0, 0]] * leds)[:leds]
                first = next((i for i, rgb in enumerate(strip) if any(rgb)), 0)
                # 0..first then back to 1: the loop restarts at 0 without a repeated frame
                shifts = [*range(first + 1), *range(first - 1, 0, -1)]
                return [preview_frame(strip[k:] + [[0, 0, 0]] * k, leds) for k in shifts]
            if scroll:
                # Pad to the strip so the pattern wraps around it, LEDs after it off
                ring = (list(pixels) + [[0, 0, 0]] * leds)[:leds]
                return [preview_frame(ring[-k:] + ring[:-k], leds) for k in range(len(ring))]
            return [preview_frame(pixels, leds)]
        except (TypeError, ValueError, OverflowError) as e:
            raise ServiceValidationError(str(e)) from e

    async def async_record_custom_effect(self, pixels, scroll=False, bounce=False):
        """Store [r, g, b] pixels as a new custom effect (the controller plays it).

        The controller always appends it (slot = recorded + 1); returns {"slot": n}.
        scroll: the pattern goes once around the strip over the recording, so it
        loops seamlessly; the Effect Speed sets how fast.
        bounce: the pattern slides to the start of the strip and back, once per loop.
        """
        if scroll and bounce:
            raise ServiceValidationError("Use either scroll or bounce, not both")
        if (self._state.recorded_patterns or 0) >= MAX_RECORDS:
            raise ServiceValidationError(f"All {MAX_RECORDS} custom effect slots are used")
        frames = self._frames(pixels, scroll, bounce)
        # Spread the frames over the fixed row count: one loop, no jump at the end
        rows = [frames[i * len(frames) // RECORD_ROWS] for i in range(RECORD_ROWS)]

        def recorded(count):
            # The controller plays the new effect (SYNC: CUSTOM_MODE); also beats a held preset
            self._custom_effect = self._desired_effect = f"Custom Effect {count}"

        count = await self._async_custom_command(self._record_custom, rows, recorded)
        return {"slot": count}

    async def async_delete_custom_effect(self, slot):
        """Delete custom effect slot (1-based); the ones after it move down."""
        recorded = self._state.recorded_patterns or 0
        if not 1 <= slot <= recorded:
            raise ServiceValidationError(f"Slot must be 1-{recorded} ({recorded} recorded)")

        def deleted(_):
            # The effect we report may have moved down a slot, or be gone
            if self._custom_effect in CUSTOM_EFFECTS:
                current = int(self._custom_effect.rsplit(" ", 1)[1])
                if current == slot:
                    self._custom_effect = None
                elif current > slot:
                    self._custom_effect = f"Custom Effect {current - 1}"

        await self._async_custom_command(self._delete_custom, slot, deleted)

    async def _async_custom_command(self, func, arg, on_success):
        """Run a custom effect write, then SYNC so the recorded count updates."""
        # Held throughout: a preview started meanwhile would open a socket mid-exchange
        async with self._preview_lock:
            await self._async_stop_preview()
            try:
                async with self._command_lock:
                    result = await self._hass.async_add_executor_job(func, arg)
                on_success(result)
                return result
            except OSError as e:  # ConnectionError, timeouts
                raise HomeAssistantError(f"Custom effect command to {self._ip} failed: {e}") from e
            finally:
                # Also after a failure (a partial write may change the count); right after
                # an interrupted record the controller still answers b"1": next poll catches up
                await self.async_update()
                self.coordinator.async_update_listeners()

    def _record_custom(self, rows):
        """CUSTOM_RECORD, the rows, then GET_RECORD_NUM on one connection; returns the count."""
        with self._socket_lock, socket.create_connection(
            (self._ip, self._port), self._timeout
        ) as sock:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)  # one row per packet
            self._expect_ack(sock, self._packet(Command.CUSTOM_RECORD))
            for row in rows:
                self._expect_ack(sock, row)
            sock.sendall(self._packet(Command.GET_RECORD_NUM))
            reply = sock.recv(16)
        if len(reply) != 1:
            raise ConnectionError(f"Unexpected record count reply {reply!r}")
        return reply[0]

    def _delete_custom(self, slot):
        with self._socket_lock, socket.create_connection(
            (self._ip, self._port), self._timeout
        ) as sock:
            self._expect_ack(sock, self._packet(Command.CUSTOM_DELETE, slot))

    @staticmethod
    def _packet(command, data=0):
        return bytes([CommandFlag.START, data, 0, 0, command, CommandFlag.END])

    @staticmethod
    def _expect_ack(sock, data):
        sock.sendall(data)
        reply = sock.recv(16)
        if reply != b"1":
            raise ConnectionError(f"Unexpected reply {reply!r}")

    async def _async_stop_preview(self):
        """Stop the preview and wait until its thread is done (within a socket timeout).

        Returns the stop count right after stopping, to detect later stops.
        """
        self.stop_preview()
        stops = self._preview_stops
        if self._preview_task is not None:
            await self._preview_task
        return stops

    async def _async_preview(self, frames, interval, stop, deadline):
        await self._hass.async_add_executor_job(
            self._run_preview, frames, interval, stop, deadline
        )
        if not stop.is_set():
            # Duration over: the strip is back to its previous state. When stopped,
            # whoever stopped it (command, new preview, removal) takes care of state.
            stop.set()  # preview over: SYNC polling resumes
            await self.async_update()
            self.coordinator.async_update_listeners()

    def _run_preview(self, frames, interval, stop, deadline):
        """Send frames in a loop until stop is set or deadline passes (blocking).

        One frame: resent to keep it on the strip. Several: an animation.
        """
        start = bytes([CommandFlag.START, 0, 0, 0, Command.CUSTOM_PREVIEW, CommandFlag.END])

        def over():
            return stop.is_set() or (deadline is not None and monotonic() > deadline)

        self._preview_failures = n = 0
        while not over():
            sock = None
            try:
                sock = socket.create_connection((self._ip, self._port), self._timeout)
                # The frame must arrive in one packet, else the pixel layout breaks
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                sock.settimeout(PREVIEW_REPLY_TIMEOUT)
                self._preview_exchange(sock, start)
                self._preview_failures = 0
                reconnect_at = monotonic() + PREVIEW_RECONNECT_SECONDS
                next_at = monotonic()  # paced on a schedule: speed is real LEDs/s
                while not over() and monotonic() < reconnect_at:
                    self._preview_exchange(sock, frames[n % len(frames)])
                    n += 1
                    next_at += interval
                    stop.wait(max(0, next_at - monotonic()))
            except OSError as e:  # timeouts too: the controller skips a few s now and then
                self._preview_failures += 1
                failures = self._preview_failures
                # Single drops are normal; many in a row: controller offline
                log = _LOGGER.warning if failures == PREVIEW_WARN_FAILURES else _LOGGER.debug
                log("Preview connection to %s failed %d times in a row: %s",
                    self._ip, failures, e)
                stop.wait(PREVIEW_FRAME_INTERVAL)
            finally:
                if sock:
                    sock.close()

    def _preview_exchange(self, sock, data):
        # Lock per exchange, not per connection: SYNC polling goes on meanwhile
        with self._socket_lock:
            sock.sendall(data)
            reply = sock.recv(16)
        if reply != b"1":
            raise OSError(f"Unexpected preview reply {reply!r}")

    def send_command(self, command, data=[]):
        with self._socket_lock:
            return self._send_command(command, data)

    def _send_command(self, command, data):
        result = None
        min_data_len = 3
        padded_data = data + [0] * (min_data_len - len(data))
        raw_data = [CommandFlag.START, *padded_data, command, CommandFlag.END]
        attempts = 0
        last_exception = None
        
        while attempts <= self._retries:
            # Local socket: commands run concurrently in executor threads
            # (light, debounced brightness, Effect Speed number, polling).
            sock = None
            try:
                _LOGGER.debug("Attempting to connect to %s:%s (attempt %d/%d)",
                             self._ip, self._port, attempts + 1, self._retries + 1)
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.settimeout(self._timeout)
                sock.connect((self._ip, self._port))
                _LOGGER.debug("Connected to %s:%s, sending command %s",
                             self._ip, self._port, command)
                sock.sendall(bytes(raw_data))
                if command in [Command.GET_ID, Command.SYNC]:
                    result = sock.recv(1024)
                    _LOGGER.debug("Received %d bytes from device", len(result) if result else 0)
                else:
                    # Keep our desired values over SYNC for a while after a change
                    self._desired_until = monotonic() + DESIRED_HOLD_SECONDS
                sock.shutdown(socket.SHUT_RDWR)
                sock.close()
                return result
            except (socket.timeout, BrokenPipeError, ConnectionRefusedError,
                    ConnectionResetError, OSError, socket.gaierror, socket.herror) as e:
                last_exception = e
                _LOGGER.warning("Connection attempt %d/%d failed: %s",
                               attempts + 1, self._retries + 1, str(e))
                if sock:
                    try:
                        sock.close()
                    except OSError:
                        pass

                if attempts < self._retries:
                    attempts += 1
                    sleep(0.1 * attempts)  # Exponential backoff
                else:
                    # Raise a more informative error
                    error_msg = f"Failed to connect to {self._ip}:{self._port} after {self._retries + 1} attempts. "
                    if isinstance(e, ConnectionRefusedError):
                        error_msg += f"Connection refused - check if device is powered on and port {self._port} is open."
                    elif isinstance(e, socket.timeout):
                        error_msg += "Connection timeout - check network connectivity and firewall settings."
                    elif isinstance(e, (socket.gaierror, socket.herror)):
                        error_msg += f"DNS/Host resolution error: {str(e)} - verify the IP address is correct."
                    elif isinstance(e, OSError):
                        error_msg += f"Network error: {str(e)}"
                    else:
                        error_msg += f"Error: {str(e)}"
                    _LOGGER.error(error_msg)
                    raise ConnectionError(error_msg) from e

    def update(self):
        """Update state from device (synchronous)."""
        response = self.send_command(Command.SYNC, [])
        if response:
            self._state.update_from_sync(bytearray(response))

    async def async_update(self):
        """Update state from device, logging connection errors."""
        try:
            await self.async_sync()
        except Exception as e:
            _LOGGER.warning("Failed to update state: %s", e)

    async def async_sync(self):
        """Update state from device; raises ConnectionError (coordinator poll)."""
        if self._hass is None:
            return
        if not self._preview_stop.is_set():
            # A SYNC drops the preview connection (tested: a gap on the strip), and
            # the state doesn't change during a preview: keep the last one. The
            # preview's own connections tell whether the controller is offline.
            if self._preview_failures >= PREVIEW_WARN_FAILURES:
                raise ConnectionError(f"Preview to {self._ip} failing: controller offline")
            return
        async with self._update_lock:
            response = await self._hass.async_add_executor_job(
                self.send_command, Command.SYNC, []
            )
            # No answer, or b"1" while the controller still waits for record rows
            # (tested: ~5 s after an interrupted record): entities go unavailable
            if not response or len(response) < SYNC_REPLY_LEN:
                raise ConnectionError(f"Short SYNC reply from {self._ip}: {response!r}")
            # Update state from device
            self._state.update_from_sync(bytearray(response))

            if monotonic() > self._desired_until:
                # Hold expired: device is the truth again (app/remote changes)
                self._desired_state = None
                self._desired_brightness = None
                self._desired_color = None
                self._desired_effect = None

            # Use desired values as source of truth (don't let sync override)
            if self._desired_state is not None:
                self._state.is_on = self._desired_state
            
            if self._desired_brightness is not None:
                self._state.brightness = self._desired_brightness
            
            if self._desired_color is not None:
                self._state.color = self._desired_color
            
            if self._desired_effect is not None:
                # Update mode from desired effect (custom ones: set_custom sets CUSTOM_MODE)
                if self._desired_effect in ALL_EFFECTS:
                    self._state.mode = ALL_EFFECTS[self._desired_effect]

    async def async_added_to_hass(self):
        """Called when entity is added to Home Assistant."""
        await super().async_added_to_hass()  # coordinator listener
        self._hass = self.hass

    async def async_will_remove_from_hass(self):
        """Entry unloaded or entity removed: don't leave the preview thread running."""
        await self._async_stop_preview()
        await super().async_will_remove_from_hass()

    def __repr__(self):
        return f"""WifiLedShopLight @ {self._ip}:{self._port}
  state: {self._state}
  unique_id: {self._attr_unique_id}
"""

    @property
    def is_on(self):
        return self._state.is_on

    @property
    def brightness(self):
        return self._state.brightness

    @property
    def white_value(self):
        return self._state.white

    @property
    def hs_color(self):
        r, g, b = self._state.color
        return color_util.color_RGB_to_hs(r, g, b)
    
    @property
    def rgb_color(self):
        return self._state.color

    @property
    def rgbw_color(self):
        return (*self._state.color, self._state.white)

    @property
    def color_mode(self):
        # White channel only for RGBW chips; follows the IC Type select
        return ColorMode.RGBW if self._state.ic_type in RGBW_IC_TYPES else ColorMode.RGB

    @property
    def supported_color_modes(self):
        return {self.color_mode}

    @property
    def effect_list(self):
        # Only the recorded custom effects: the others don't exist on the controller
        return [*ALL_EFFECTS, *list(CUSTOM_EFFECTS)[: self._state.recorded_patterns or 0]]

    @property
    def effect(self):
        known = next((k for k, v in ALL_EFFECTS.items() if v == self._state.mode), None)
        if known is None and self._state.mode == CUSTOM_MODE:
            # SYNC says "a custom effect" but not which: the last one we set
            return self._custom_effect if self._custom_effect in self.effect_list else None
        return known

    @property
    def effect_speed(self):
        """Return the current effect speed (used by the Effect Speed number entity)."""
        return self._state.speed

    @property
    def ic_type(self):
        return self._state.ic_type

    @property
    def color_order(self):
        return self._state.color_order

    @property
    def leds_per_segment(self):
        return self._state.leds_per_segment

    @property
    def segments(self):
        return self._state.segments

    @property
    def recorded_patterns(self):
        return self._state.recorded_patterns

    @property
    def device_info(self):
        return {
            "identifiers": {("wifi-led-strip-controller", self._attr_unique_id)},
            "manufacturer": "BTF-LIGHTING",
            "name": self._attr_name,
            "model": "sp108e",
        }
  
    @property
    def extra_state_attributes(self):
        r, g, b = self._state.color
        current_effect = self.effect
        return {
            "brightness": self._state.brightness,
            "effect": current_effect,
            "speed": self._state.speed,
            "default_effect": self._default_effect,
            "current_rgb": f"rgb({r}, {g}, {b})",
            "white_value": self._state.white
        }

