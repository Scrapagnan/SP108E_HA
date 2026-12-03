"""Regression tests. Protocol facts asserted here were verified on real hardware."""
import asyncio
import importlib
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
    entry = type("Entry", (), {"data": {"host": "192.0.2.1", "name": "Test"}, "options": {},
                               "async_on_unload": lambda self, unsub: None})()
    assert run(init_module.async_setup_entry(hass, entry))
    light = entry.runtime_data
    assert light.recorded_patterns == 3  # read by the coordinator's first refresh
    light._preview_stop.clear()  # as if a preview ran: HA stop must end it
    hass.bus.listeners["homeassistant_stop"](None)
    assert light._preview_stop.is_set()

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
    assert light.effect_list[-1] == "Custom Effect 3"  # only the 3 recorded (REAL_SYNC)
    light.set_effect("Custom Effect 3")
    # Twice: with the strip on the controller often ignores a single one (tested)
    assert controller.sent == [(Command.SET_CUSTOM, [3])] * 2
    assert light.effect == "Custom Effect 3"
    light._state.mode = 0xFA  # unknown mode (REAL_SYNC): not a custom effect
    assert light.effect is None
    light._state.mode = 0xDB  # what SYNC reports for any custom effect (tested)
    assert light.effect == "Custom Effect 3"
    light.set_effect("Rainbow")
    assert light.effect == "Rainbow"
    light._state.mode = 0xDB
    assert light.effect is None  # custom forgotten once another effect was set


def test_unrecorded_custom_effect_refused(light, controller):
    # Slot 5 doesn't exist (3 recorded): the controller would show plain white
    with pytest.raises(ServiceValidationError):
        run(light.async_turn_on(effect="Custom Effect 5"))
    assert controller.sent == []
    light._custom_effect = "Custom Effect 5"  # e.g. deleted from elsewhere
    light._state.mode = 0xDB
    assert light.effect is None


def test_custom_mode_not_mistaken_for_preset(light):
    light.set_effect("Custom Effect 1")
    assert light.effect == "Custom Effect 1"  # not preset 1 ('Colors changing meteors')


# --- Per-pixel preview (CMD_CUSTOM_PREVIEW 0x24) ----------------------------------

utils = importlib.import_module("sp108e.pyledshop.utils")
START = bytes([0x38, 0, 0, 0, 0x24, 0x83])


def _lit(frame):
    return [i for i in range(0, 900, 3) if frame[i:i + 3] != b"\0\0\0"]


@pytest.mark.parametrize("lps, offsets", [
    (3, [0, 300, 600]),  # notes.txt examples: 3 and 4 LEDs per segment
    (4, [0, 225, 450, 675]),
    (174, [0, 3, 6]),  # our strip: contiguous
])
def test_preview_layout(lps, offsets):
    pixels = [[255, 1, 2]] * len(offsets)
    frame = utils.preview_frame(pixels, lps)
    assert len(frame) == 900
    assert _lit(frame) == offsets
    assert frame[offsets[-1]:offsets[-1] + 3] == bytes([255, 1, 2])


@pytest.mark.parametrize("pixels, lps", [
    ([[0, 0, 0]] * 301, 174),  # more than 300 pixels
    ([[0, 0, 0]] * 4, 3),  # 4 x stride 300 > 900 bytes
    ([[0, 0, 0]], 301),  # stride 0: layout unknown
    ([[0, 0]], 174),  # not [r, g, b]
])
def test_preview_layout_rejected(pixels, lps):
    with pytest.raises(ValueError):
        utils.preview_frame(pixels, lps)


class FakePreviewSocket:
    """Answers 0x31 to everything; drop_after makes one connection go silent."""
    connections = []

    def __init__(self, drop_after=None):
        self.sent, self.drop_after = [], drop_after
        FakePreviewSocket.connections.append(self)

    def setsockopt(self, *a): pass
    def settimeout(self, t): self.timeout = t
    def sendall(self, data): self.sent.append(bytes(data))

    def recv(self, n):
        if self.drop_after is not None and len(self.sent) > self.drop_after:
            raise socket.timeout("controller skipped a frame")
        return b"\x31"

    def close(self): pass


@pytest.fixture
def preview_socket(monkeypatch):
    FakePreviewSocket.connections = []
    drops = iter([2])  # first connection: start + 1 frame, then silent

    monkeypatch.setattr(light_module.socket, "create_connection",
                        lambda addr, timeout: FakePreviewSocket(next(drops, None)))
    monkeypatch.setattr(light_module, "PREVIEW_FRAME_INTERVAL", 0.01)
    monkeypatch.setattr(light_module, "PREVIEW_RECONNECT_SECONDS", 0.05)
    return FakePreviewSocket.connections


def test_show_pixels_keeps_frame_alive(light, controller, preview_socket):
    async def scenario():
        await light.async_show_pixels([[255, 255, 255]] * 3, duration=0.3)
        await light._preview_task

    run(scenario())
    frame = utils.preview_frame([[255, 255, 255]] * 3, 174)
    # Reconnected after the silent connection and every PREVIEW_RECONNECT_SECONDS
    assert len(preview_socket) > 2
    for conn in preview_socket:
        assert conn.sent[0] == START  # each connection does the handshake
        assert set(conn.sent[1:]) <= {frame}
    assert sum(len(c.sent) - 1 for c in preview_socket) > 5  # frames kept coming
    assert controller.commands() == [Command.SYNC]  # state refreshed when over


def test_show_pixels_until_next_command(light, controller, preview_socket):
    async def scenario():
        await light.async_show_pixels([[0, 0, 255]])  # no duration: until stopped
        await asyncio.sleep(0.1)
        assert not light._preview_task.done()
        await light.async_run_command(light.set_speed, 100)
        await asyncio.wait_for(light._preview_task, 1)

    run(scenario())
    assert Command.SET_SPEED in controller.commands()


def test_turn_off_stops_preview_even_when_off(light, controller, preview_socket):
    async def scenario():
        await light.async_show_pixels([[0, 0, 255]])
        await asyncio.sleep(0.05)
        await light.async_turn_off()  # REAL_SYNC: already off, no TOGGLE sent
        await asyncio.wait_for(light._preview_task, 1)

    run(scenario())
    assert Command.TOGGLE not in controller.commands()


def test_new_preview_replaces_running_one(light, preview_socket):
    async def scenario():
        await light.async_show_pixels([[255, 0, 0]])
        first = light._preview_task
        await asyncio.sleep(0.05)
        await light.async_show_pixels([[0, 255, 0]], duration=0.05)
        assert first.done()
        await light._preview_task

    run(scenario())
    green = utils.preview_frame([[0, 255, 0]], 174)
    assert preview_socket[-1].sent[-1] == green


def test_show_pixels_invalid_is_validation_error(light, controller, preview_socket):
    with pytest.raises(ServiceValidationError):
        run(light.async_show_pixels([[1, 2]]))
    assert preview_socket == [] and controller.sent == []


def test_overlapping_show_pixels_leave_one_preview(light, preview_socket):
    """Two calls at once: the first preview must not be orphaned (keeps running)."""
    async def scenario():
        # Durations only so a regression fails instead of hanging the test run
        await light.async_show_pixels([[255, 0, 0]], duration=1)
        await asyncio.sleep(0.05)
        await asyncio.gather(light.async_show_pixels([[0, 255, 0]], duration=1),
                             light.async_show_pixels([[0, 0, 255]], duration=1))
        await asyncio.sleep(0.05)
        await light.async_turn_off()
        await asyncio.wait_for(light._preview_task, 1)
        n = sum(len(c.sent) for c in preview_socket)
        await asyncio.sleep(0.1)
        return n

    sent_at_stop = run(scenario())
    assert sum(len(c.sent) for c in preview_socket) == sent_at_stop  # nothing left sending


def test_command_queued_before_preview_does_not_stop_it(light, controller, preview_socket):
    """Debounced brightness lands after show_pixels started: preview stays."""
    async def scenario():
        light._state.is_on = True
        light._desired_state, light._desired_until = True, float("inf")
        await light.async_turn_on(brightness=100)  # debounced, sent 0.2 s later
        await light.async_show_pixels([[0, 0, 255]])
        await asyncio.sleep(0.4)
        assert Command.SET_BRIGHTNESS in controller.commands()
        assert not light._preview_task.done()
        light.stop_preview()
        await light._preview_task

    run(scenario())


def test_entity_removal_waits_for_preview(light, controller, preview_socket):
    async def scenario():
        await light.async_show_pixels([[0, 0, 255]])
        await asyncio.sleep(0.05)
        await light.async_will_remove_from_hass()
        assert light._preview_task.done()

    run(scenario())
    assert Command.SYNC not in controller.commands()  # no refresh after removal


def test_show_pixels_overflow_is_validation_error(light):
    with pytest.raises(ServiceValidationError):
        run(light.async_show_pixels([[float("inf"), 0, 0]]))


@pytest.mark.parametrize("stopper", ["turn_off", "removal"])
def test_stop_while_replacing_wins(light, preview_socket, stopper):
    """A stop that arrives while the old preview is still ending: new one never starts."""
    async def scenario():
        await light.async_show_pixels([[255, 0, 0]])
        await asyncio.sleep(0.05)
        old = light._preview_task
        replace = asyncio.create_task(light.async_show_pixels([[0, 255, 0]], duration=1))
        await asyncio.sleep(0)  # replace is now waiting for the old thread
        if stopper == "turn_off":
            await light.async_turn_off()
        else:
            await light.async_will_remove_from_hass()
        await replace
        assert light._preview_task is old and old.done()  # no new preview started

    run(scenario())


def test_no_sync_poll_during_preview(light, controller, preview_socket):
    """SYNC breaks the preview connection: the coordinator poll skips it meanwhile."""
    async def scenario():
        await light.async_show_pixels([[0, 0, 255]])
        await light.async_sync()
        assert controller.sent == []
        await light._async_stop_preview()
        await light.async_sync()

    run(scenario())
    assert controller.commands() == [Command.SYNC]  # polled again once it's over


def test_scroll_moves_pattern_and_wraps(light, preview_socket):
    async def scenario():
        await light.async_show_pixels([[255, 255, 255]] * 5, duration=0.3, scroll=True)
        await light._preview_task

    run(scenario())
    frames = [f for c in preview_socket for f in c.sent[1:]]
    lit = [_lit(f) for f in frames]
    assert lit[0] == [0, 3, 6, 9, 12]
    assert lit[1] == [3, 6, 9, 12, 15]  # one LED per frame


def test_scroll_wraps_around_strip(light, monkeypatch):
    """Pattern leaving the end of the 174-LED strip re-enters at the start."""
    got = {}
    monkeypatch.setattr(light, "_run_preview",
                        lambda frames, interval, stop, deadline: got.update(f=frames, i=interval))

    async def scenario():
        await light.async_show_pixels([[255, 255, 255]] * 5, scroll=True, speed=10)
        await light._preview_task

    run(scenario())
    assert len(got["f"]) == 174 and got["i"] == 0.1  # one frame per LED step, 10 LEDs/s
    assert _lit(got["f"][172]) == [0, 3, 6, 516, 519]  # LEDs 172-173 and 0-2


def test_scroll_speed_limits(light, preview_socket):
    for speed in (0, 21):
        with pytest.raises(ServiceValidationError):
            run(light.async_show_pixels([[255, 0, 0]], scroll=True, speed=speed))
    assert preview_socket == []


def test_scroll_more_pixels_than_leds_wraps_at_strip_end(light, monkeypatch):
    """Extra pixels can't stretch the ring: it is the strip, so the pattern re-enters."""
    got = {}
    monkeypatch.setattr(light, "_run_preview",
                        lambda frames, interval, stop, deadline: got.update(f=frames))

    async def scenario():
        await light.async_show_pixels([[255, 255, 255]] + [[0, 0, 0]] * 174, scroll=True)
        await light._preview_task

    run(scenario())
    assert len(got["f"]) == 174
    assert _lit(got["f"][173]) == [519] and _lit(got["f"][0]) == [0]  # last LED, then first


def test_preview_offline_makes_poll_fail(light, controller, monkeypatch):
    """SYNC is skipped during a preview: its failing connections mark the device offline."""
    def refuse(addr, timeout):
        raise ConnectionRefusedError("offline")

    monkeypatch.setattr(light_module.socket, "create_connection", refuse)
    monkeypatch.setattr(light_module, "PREVIEW_FRAME_INTERVAL", 0.01)

    async def scenario():
        await light.async_show_pixels([[0, 0, 255]])
        await asyncio.sleep(0.2)  # > PREVIEW_WARN_FAILURES failed connections
        with pytest.raises(ConnectionError):
            await light.async_sync()
        await light._async_stop_preview()

    run(scenario())
    assert controller.sent == []  # still no SYNC while the preview ran


# --- Custom effect record / delete (protocol from the LED Shop app, tested) ---

class FakeCustomSocket:
    """One connection for record/delete: acks each packet, GET_RECORD_NUM -> count."""

    def __init__(self, count=4, ack=b"1"):
        self.sent, self.count, self.ack = [], count, ack

    def __enter__(self): return self
    def __exit__(self, *a): pass
    def setsockopt(self, *a): pass
    def sendall(self, data): self.sent.append(bytes(data))

    def recv(self, n):
        if self.sent[-1][4] == Command.GET_RECORD_NUM:
            return bytes([self.count])
        return self.ack


@pytest.fixture
def custom_socket(light, controller, monkeypatch):
    sock = FakeCustomSocket()
    monkeypatch.setattr(light_module.socket, "create_connection", lambda addr, timeout: sock)
    return sock


def packet(command, data=0):
    return bytes([0x38, data, 0, 0, command, 0x83])


def test_record_custom_effect(light, controller, custom_socket):
    controller.sync[14] = 4  # the controller now reports the new effect
    # Appended after the 3 recorded: the response tells where
    assert run(light.async_record_custom_effect([[255, 0, 0]] * 2, scroll=True)) == {"slot": 4}
    sent = custom_socket.sent
    assert sent[0] == packet(Command.CUSTOM_RECORD)
    assert sent[-1] == packet(Command.GET_RECORD_NUM)
    rows = sent[1:-1]
    assert len(rows) == light_module.RECORD_ROWS
    assert all(len(r) == 900 for r in rows)
    # One loop around the 174-LED strip: starts and ends next to the first frame
    frames = light._frames([[255, 0, 0]] * 2, True)
    assert rows[0] == frames[0] and rows[-1] == frames[-1]
    assert set(rows) == set(frames)
    assert light.recorded_patterns == 4  # SYNC after the write
    assert Command.SYNC in controller.commands()


def test_record_static_pattern(light, custom_socket):
    run(light.async_record_custom_effect([[0, 0, 255]]))
    rows = custom_socket.sent[1:-1]
    assert set(rows) == {light._frames([[0, 0, 255]], False)[0]}


def test_record_refused_when_full(light, custom_socket):
    light._state.recorded_patterns = light_module.MAX_RECORDS
    with pytest.raises(ServiceValidationError):
        run(light.async_record_custom_effect([[255, 0, 0]]))
    assert custom_socket.sent == []


def test_record_invalid_pixels_sends_nothing(light, custom_socket):
    with pytest.raises(ServiceValidationError):
        run(light.async_record_custom_effect([[1, 2]]))
    assert custom_socket.sent == []


def test_delete_custom_effect(light, custom_socket):
    run(light.async_delete_custom_effect(3))
    assert custom_socket.sent == [packet(Command.CUSTOM_DELETE, 3)]


@pytest.mark.parametrize("slot", [0, 4])  # REAL_SYNC: 3 recorded
def test_delete_out_of_range_sends_nothing(light, custom_socket, slot):
    with pytest.raises(ServiceValidationError):
        run(light.async_delete_custom_effect(slot))
    assert custom_socket.sent == []


def test_custom_command_bad_ack_raises_and_still_syncs(light, controller, custom_socket):
    custom_socket.ack = b"0"
    with pytest.raises(light_module.HomeAssistantError):
        run(light.async_delete_custom_effect(1))
    assert Command.SYNC in controller.commands()  # a partial write may change the count


def test_record_reports_new_effect_over_held_preset(light, controller, custom_socket):
    light.set_effect("Rainbow")  # desired preset still held
    controller.sync[2] = 0xDB  # after a record the controller plays it (tested)
    controller.sync[14] = 4  # and counts it
    run(light.async_record_custom_effect([[255, 0, 0]]))
    assert light.effect == "Custom Effect 4"


@pytest.mark.parametrize("current, slot, after", [
    ("Custom Effect 3", 1, "Custom Effect 2"),  # moved down
    ("Custom Effect 2", 2, None),  # deleted
    ("Custom Effect 1", 3, "Custom Effect 1"),  # before it: unchanged
])
def test_delete_updates_current_custom_effect(light, custom_socket, current, slot, after):
    light._custom_effect = current
    run(light.async_delete_custom_effect(slot))
    assert light._custom_effect == after


def test_short_sync_reply_is_connection_error(light, controller):
    controller.sync = bytearray(b"1")  # controller still waiting for record rows
    with pytest.raises(ConnectionError):
        run(light.async_sync())


def test_record_stops_preview(light, custom_socket, monkeypatch):
    monkeypatch.setattr(light_module, "PREVIEW_FRAME_INTERVAL", 0.01)

    async def scenario():
        await light.async_show_pixels([[0, 0, 255]])  # until stopped
        await light.async_record_custom_effect([[255, 0, 0]])
        assert light._preview_stop.is_set() and light._preview_task.done()

    run(scenario())


def test_record_bounce_goes_to_start_and_back(light, custom_socket):
    white, off = [255, 255, 255], [0, 0, 0]
    pixels = [off] * 169 + [white] * 5  # last 5 of the 174 LEDs
    frames = light._frames(pixels, False, bounce=True)
    assert len(frames) == 2 * 169  # 169 steps to the start, 169 back (no repeated end frame)
    assert frames[0] == light._frames(pixels, False)[0]  # starts where the pattern is
    assert frames[169] == light._frames([white] * 5, False)[0]  # at the start
    assert frames[-1] == light._frames([off] * 168 + [white] * 5, False)[0]  # one step before looping
    run(light.async_record_custom_effect(pixels, bounce=True))
    rows = custom_socket.sent[1:-1]
    assert rows[0] == frames[0] and len(rows) == light_module.RECORD_ROWS


def test_record_scroll_and_bounce_refused(light, custom_socket):
    with pytest.raises(ServiceValidationError):
        run(light.async_record_custom_effect([[255, 0, 0]], scroll=True, bounce=True))
    assert custom_socket.sent == []


def test_dropped_speed_is_resent(light, controller):
    controller.drop_speed = True  # the controller loses the first SET_SPEED (seen on hardware)
    light.set_speed(255)
    assert controller.sent == [
        (Command.SET_SPEED, [255]), (Command.SYNC, []), (Command.SET_SPEED, [255])
    ]
    controller.sent.clear()
    light.set_speed(100)  # applied: checked, not resent
    assert controller.sent == [(Command.SET_SPEED, [100]), (Command.SYNC, [])]
