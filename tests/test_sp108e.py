"""Regression tests. Protocol facts asserted here were verified on real hardware."""
import asyncio
import socket

import pytest

from conftest import (
    REAL_SYNC, FakeHass, constants, init_module, light_module, number_module, select_module,
    sensor_module,
)

Command = constants.Command
ServiceValidationError = light_module.ServiceValidationError


def run(coro):
    return asyncio.run(coro)


# --- Frame format and SYNC parsing ------------------------------------------

def test_frame_format(monkeypatch):
    """Real _send_command: 0x38 | 3 data bytes (zero padded) | command | 0x83."""
    frames = []

    class FakeSocket:
        def __init__(self, *a): pass
        def settimeout(self, t): pass
        def connect(self, addr): pass
        def sendall(self, data): frames.append(bytes(data))
        def recv(self, n): return b"\x00SP108E_TEST"
        def shutdown(self, how): pass
        def close(self): pass

    monkeypatch.setattr(light_module.socket, "socket", FakeSocket)
    light = light_module.WifiLedShopLight("192.0.2.1", "Test", {})
    light.set_lights_per_segment(173)
    assert frames[0] == bytes([0x38, 0, 0, 0, Command.GET_ID, 0x83])
    assert frames[-1] == bytes([0x38, 0xAD, 0x00, 0x00, Command.SET_LIGHTS_PER_SEGMENT, 0x83])


def test_sync_parsing(light):
    assert light.is_on is False
    assert light.color_order == constants.COLOR_ORDERS["GRB"]
    assert light.ic_type == 0x03
    assert (light.leds_per_segment, light.segments) == (174, 1)  # big-endian in SYNC
    assert light.unique_id == "\x00SP108E_TEST"
    assert light.recorded_patterns == 3  # byte 14


def test_recorded_patterns_sensor(light):
    sensor = sensor_module.Sp108eRecordedPatternsSensor(light)
    assert sensor.native_value == 3
    assert sensor._attr_entity_category == sensor_module.EntityCategory.DIAGNOSTIC
    assert sensor.unique_id == f"{light.unique_id}_recorded_patterns"
    light._state.update_from_sync(bytearray(REAL_SYNC[:14] + bytes([5]) + REAL_SYNC[15:]))
    assert sensor.native_value == 5  # follows each SYNC poll
    assert sensor.available
    light.coordinator.last_update_success = False  # SYNC poll failed
    assert not sensor.available


def test_sync_raises_for_coordinator_update_swallows(light, controller, monkeypatch):
    """The coordinator needs the error (entities go unavailable); light.async_update doesn't."""
    def offline(command, data):
        raise ConnectionError("offline")

    monkeypatch.setattr(light_module.WifiLedShopLight, "_send_command", staticmethod(offline))
    with pytest.raises(ConnectionError):
        run(light.async_sync())
    run(light.async_update())  # logged, not raised


def test_entry_setup_polls_through_coordinator(controller, monkeypatch):
    """Setup: first refresh reads SYNC (light not added yet); failures -> UpdateFailed."""
    hass = FakeHass()
    hass.config_entries = type("CE", (), {"async_forward_entry_setups": staticmethod(
        lambda entry, platforms: asyncio.sleep(0))})()
    entry = type("Entry", (), {"data": {"host": "192.0.2.1", "name": "Test"}, "options": {}})()
    assert run(init_module.async_setup_entry(hass, entry))
    light = entry.runtime_data
    assert light.recorded_patterns == 3  # read by the coordinator's first refresh

    for reply in (lambda c, d: (_ for _ in ()).throw(ConnectionError("offline")),
                  lambda c, d: b""):  # connected but empty answer
        monkeypatch.setattr(light_module.WifiLedShopLight, "_send_command", staticmethod(reply))
        with pytest.raises(init_module.UpdateFailed):
            run(light.coordinator.update_method())


def test_command_notifies_all_entities(light, controller):
    """Config entities don't poll: a command pushes the new state to all of them."""
    run(light.async_run_command(light.set_speed, 10))
    assert light.coordinator.notified == 1


# --- DEMO (auto mode) ---------------------------------------------------------

def test_demo_effect(light, controller):
    assert light.effect_list[0] == "DEMO"
    light.set_effect("DEMO")
    assert controller.commands() == [Command.AUTO_MODE]
    assert light.effect == "DEMO"
    light.set_effect("Rainbow")
    assert controller.sent[-1] == (Command.SET_PRESET, [0])
    assert light.effect == "Rainbow"


def test_demo_detected_from_sync(light):
    """Auto mode started from the phone app reports mode 0xFC."""
    frame = bytearray(REAL_SYNC)
    frame[2] = 0xFC
    light._state.update_from_sync(frame)
    assert light.effect == "DEMO"


@pytest.mark.parametrize("color", [{"rgb_color": (1, 2, 3)}, {"hs_color": (0, 100)}])
def test_demo_with_color_rejected(light, controller, color):
    with pytest.raises(ServiceValidationError):
        run(light.async_turn_on(effect="DEMO", **color))
    assert controller.sent == []  # nothing sent, light not even turned on


def test_mono_effect_with_color_allowed(light, controller):
    run(light.async_turn_on(effect="Breathing (custom color)", rgb_color=(1, 2, 3)))
    assert Command.SET_COLOR in controller.commands()


# --- Strip setup: IC type, color order ------------------------------------------

def test_ic_type_and_color_order(light, controller):
    light.set_ic_type(0x05)
    light.set_color_order(0x00)
    assert controller.sent == [(Command.SET_IC_TYPE, [5]), (Command.SET_COLOR_ORDER, [0])]
    assert (light.ic_type, light.color_order) == (5, 0)


def test_ws281x_aliases_share_byte():
    for chip in ("WS2811", "WS2812B", "WS2813", "WS2815"):
        assert constants.IC_TYPES[chip] == 0x03


def _ic_select(light):
    return select_module.Sp108eSelect(
        light, "IC Type", "ic_type", constants.IC_TYPES, light.set_ic_type
    )


def test_ic_select_alias_memory(light, controller):
    sel = _ic_select(light)
    assert sel.current_option == "WS2811"  # nothing chosen yet: first match
    run(sel.async_select_option("WS2815"))
    assert controller.sent == [(Command.SET_IC_TYPE, [0x03])]
    assert sel.current_option == "WS2815"
    light._state.ic_type = 0x05  # changed from the phone app: device wins
    assert sel.current_option == "SK6812"
    light._state.ic_type = 0x7F  # unknown byte
    assert sel.current_option is None


def test_ic_select_restored_after_restart(light):
    sel = _ic_select(light)
    sel.last_state = type("State", (), {"state": "WS2815"})()
    run(sel.async_added_to_hass())
    assert sel.current_option == "WS2815"


# --- Strip setup: segments --------------------------------------------------------

def test_layout_commands(light, controller):
    light.set_lights_per_segment(173)
    light.set_segments(2)
    assert controller.sent == [
        (Command.SET_LIGHTS_PER_SEGMENT, [0xAD, 0x00]),  # little-endian
        (Command.SET_SEGMENT_COUNT, [2]),  # one byte
    ]


@pytest.mark.parametrize("setter,value", [
    ("set_lights_per_segment", 0),  # 0 resets the controller to defaults
    ("set_segments", 0),
    ("set_segments", 256),  # one byte
    ("set_lights_per_segment", 2049),  # over the 2048 LED total
    ("set_segments", 12),  # 174 x 12 = 2088 > 2048
])
def test_layout_rejected_without_sending(light, controller, setter, value):
    with pytest.raises(ValueError):
        getattr(light, setter)(value)
    assert controller.sent == []
    assert (light.leds_per_segment, light.segments) == (174, 1)


def test_layout_total_limit_exact(light, controller):
    light.set_lights_per_segment(1024)
    light.set_segments(2)  # 1024 x 2 = 2048: accepted by the controller
    assert len(controller.sent) == 2


def _numbers(light):
    leds = number_module.Sp108eSetupNumber(
        light, "LEDs per Segment", "leds_per_segment", "segments",
        constants.MAX_LEDS_PER_SEGMENT, light.set_lights_per_segment,
    )
    segs = number_module.Sp108eSetupNumber(
        light, "Segments", "segments", "leds_per_segment",
        constants.MAX_SEGMENTS, light.set_segments,
    )
    return leds, segs


def test_number_max_follows_total(light):
    leds, segs = _numbers(light)
    assert leds.native_max_value == 2048  # 1 segment
    assert segs.native_max_value == 2048 // 174
    light._state.leds_per_segment = 1
    assert segs.native_max_value == 255  # one byte


def test_number_over_limit_is_validation_error(light, controller):
    _, segs = _numbers(light)
    with pytest.raises(ServiceValidationError):
        run(segs.async_set_native_value(12))
    assert controller.sent == []


# --- Command serialization ----------------------------------------------------

def test_config_change_waits_for_turn_on_sequence(light, controller):
    """A config change during turn_on must not land between turn_on's commands."""
    sel = _ic_select(light)

    async def scenario():
        turn_on = asyncio.create_task(light.async_turn_on(effect="Rainbow"))
        await asyncio.sleep(0.01)  # turn_on is now mid-sequence
        await sel.async_select_option("SK6812")
        await turn_on

    run(scenario())
    cmds = controller.commands()
    assert cmds[-1] == Command.SET_IC_TYPE, cmds
    assert Command.TOGGLE in cmds and Command.SET_PRESET in cmds


def test_sockets_never_overlap(light, monkeypatch):
    """SYNC polling runs outside the command lock: sockets still one at a time."""
    import threading
    import time

    active, overlaps = [0], []
    guard = threading.Lock()

    def slow(command, data):
        with guard:
            active[0] += 1
            overlaps.append(active[0] > 1)
        time.sleep(0.01)
        with guard:
            active[0] -= 1
        return bytes(REAL_SYNC)

    monkeypatch.setattr(light_module.WifiLedShopLight, "_send_command", staticmethod(slow))
    threads = [threading.Thread(target=light.send_command, args=(Command.SYNC, []))
               for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not any(overlaps)


# --- RGBW white channel ---------------------------------------------------------

def test_color_mode_follows_ic_type(light):
    assert light.supported_color_modes == {"rgb"}  # REAL_SYNC: WS2811
    light.set_ic_type(constants.IC_TYPES["SK6812_RGBW"])
    assert light.color_mode == "rgbw"
    assert light.supported_color_modes == {"rgbw"}


def test_rgbw_color_sets_color_and_white(light, controller):
    light.set_ic_type(constants.IC_TYPES["SK6812_RGBW"])
    controller.sent.clear()
    run(light.async_turn_on(rgbw_color=(10, 20, 30, 40)))
    assert (Command.SET_COLOR, [10, 20, 30]) in controller.sent
    assert controller.sent[-1] == (Command.SET_WHITE, [40])
    assert (Command.SET_PRESET, [constants.MonoEffect.SOLID]) in controller.sent
    assert light.rgbw_color == (10, 20, 30, 40)


def test_demo_with_rgbw_rejected(light, controller):
    with pytest.raises(ServiceValidationError):
        run(light.async_turn_on(effect="DEMO", rgbw_color=(1, 2, 3, 4)))
    assert controller.sent == []


# --- Custom effects 1-12 --------------------------------------------------------

def test_custom_effect(light, controller):
    assert light.effect_list[-1] == "Custom Effect 12"
    light.set_effect("Custom Effect 3")
    assert controller.sent == [(Command.SET_CUSTOM, [3])]
    assert light.effect == "Custom Effect 3"
    light._state.mode = 0xFA  # unknown mode (REAL_SYNC): not a custom effect
    assert light.effect is None
    light._state.mode = 0xDB  # what SYNC reports for any custom effect (tested)
    assert light.effect == "Custom Effect 3"
    light.set_effect("Rainbow")
    assert light.effect == "Rainbow"
    light._state.mode = 0xDB
    assert light.effect is None  # custom forgotten once another effect was set


def test_custom_mode_not_mistaken_for_preset(light):
    light.set_effect("Custom Effect 1")
    assert light.effect == "Custom Effect 1"  # not preset 1 ('Colors changing meteors')
