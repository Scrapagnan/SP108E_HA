"""Test setup: minimal Home Assistant stubs and a fake SP108E controller.

Home Assistant itself is not installed (it does not support Windows and is
heavy); the stubs cover only what the integration imports.
Run with: python -m pytest tests
"""
import asyncio
import enum
import importlib
import importlib.util
import pathlib
import sys
import types

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent / "custom_components" / "sp108e"


def _module(name, **attrs):
    mod = types.ModuleType(name)
    mod.__dict__.update(attrs)
    sys.modules[name] = mod
    return mod


class _Entity:
    hass = None

    @property
    def name(self):
        return getattr(self, "_attr_name", None)

    @property
    def unique_id(self):
        return getattr(self, "_attr_unique_id", None)

    async def async_will_remove_from_hass(self):
        pass

    def async_write_ha_state(self):
        pass


class _ServiceValidationError(Exception):
    pass


class _RestoreEntity:
    last_state = None  # set by tests

    async def async_get_last_state(self):
        return self.last_state


class _CoordinatorEntity(_Entity):
    def __init__(self, coordinator, context=None):
        self.coordinator = coordinator

    @property
    def available(self):
        return self.coordinator.last_update_success

    async def async_added_to_hass(self):
        pass


class _UpdateFailed(Exception):
    pass


class _DataUpdateCoordinator:
    """Only what async_setup_entry uses: the first refresh runs update_method."""

    def __init__(self, hass, logger, *, config_entry, name, update_interval):
        self.update_method = None

    async def async_config_entry_first_refresh(self):
        await self.update_method()


class FakeCoordinator:
    last_update_success = True

    def __init__(self):
        self.notified = 0

    def async_update_listeners(self):
        self.notified += 1


for name in ["homeassistant", "homeassistant.components", "homeassistant.helpers",
             "homeassistant.util"]:
    _module(name).__path__ = []
_module(
    "homeassistant.components.light",
    **{a: a[5:].lower() for a in [  # same values as HA: ATTR_HS_COLOR = "hs_color"
        "ATTR_BRIGHTNESS", "ATTR_BRIGHTNESS_PCT", "ATTR_BRIGHTNESS_STEP",
        "ATTR_BRIGHTNESS_STEP_PCT", "ATTR_HS_COLOR", "ATTR_RGBW_COLOR", "ATTR_WHITE",
        "ATTR_EFFECT"]},
    ColorMode=types.SimpleNamespace(RGB="rgb", RGBW="rgbw"),
    LightEntityFeature=types.SimpleNamespace(EFFECT=4),
    LightEntity=_Entity,
)
_module("homeassistant.components.select", SelectEntity=_Entity)
_module("homeassistant.components.sensor", SensorEntity=_Entity)
_module("homeassistant.components.number", NumberEntity=_Entity,
        NumberMode=types.SimpleNamespace(BOX="box", SLIDER="slider"))
_module("homeassistant.helpers.entity",
        EntityCategory=enum.Enum("EntityCategory", "CONFIG DIAGNOSTIC"))
_module("homeassistant.helpers.restore_state", RestoreEntity=_RestoreEntity)
_module("homeassistant.helpers.update_coordinator", CoordinatorEntity=_CoordinatorEntity,
        DataUpdateCoordinator=_DataUpdateCoordinator, UpdateFailed=_UpdateFailed)
_module("homeassistant.config_entries", ConfigEntry=object)
_module("homeassistant.core", HomeAssistant=object)
_module("homeassistant.const", EVENT_HOMEASSISTANT_STOP="homeassistant_stop")
_module("homeassistant.exceptions", ServiceValidationError=_ServiceValidationError,
        HomeAssistantError=type("HomeAssistantError", (Exception,), {}),
        ConfigEntryNotReady=type("ConfigEntryNotReady", (Exception,), {}))
_module("homeassistant.util.color",
        color_hs_to_RGB=lambda h, s: (255, 0, 0),
        color_RGB_to_hs=lambda r, g, b: (0.0, 100.0))
sys.modules["homeassistant.util"].color = sys.modules["homeassistant.util.color"]

# The integration's __init__ needs real HA, so register the package without
# running it and import the submodules directly.
_pkg = _module("sp108e")
_pkg.__path__ = [str(ROOT)]
pyledshop = importlib.import_module("sp108e.pyledshop")
constants = importlib.import_module("sp108e.pyledshop.constants")
light_module = importlib.import_module("sp108e.pyledshop.WifiLedShopLight")
select_module = importlib.import_module("sp108e.select")
number_module = importlib.import_module("sp108e.number")
sensor_module = importlib.import_module("sp108e.sensor")
# The package's own __init__ (entry setup), loaded under another name
_spec = importlib.util.spec_from_file_location(
    "sp108e._entry", ROOT / "__init__.py", submodule_search_locations=None)  # a module, so
# ".pyledshop" resolves to the already imported sp108e.pyledshop
init_module = sys.modules[_spec.name] = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(init_module)

# Real SYNC reply from an SP108E: off, mode 0xFA, GRB, 174 LEDs x 1 segment, WS2811,
# 3 recorded patterns
REAL_SYNC = bytes.fromhex("3800fa5c020200ae0001ffffff03030083")


class FakeController:
    """Stands in for the TCP device: records commands, answers GET_ID / SYNC."""

    def __init__(self):
        self.sync = bytearray(REAL_SYNC)
        self.sent = []  # (command, data) in order
        self.drop_speed = False  # True: the next SET_SPEED is lost, like on hardware

    def __call__(self, command, data):  # instance attribute on the class: not bound
        self.sent.append((command, list(data)))
        if command == constants.Command.GET_ID:
            return b"\x00SP108E_TEST"
        if command == constants.Command.SYNC:
            return bytes(self.sync)
        if command == constants.Command.TOGGLE:
            self.sync[1] ^= 1
        if command == constants.Command.SET_SPEED and not self.drop_speed:
            self.sync[3] = data[0]
        self.drop_speed = False
        return None

    def commands(self):
        return [c for c, _ in self.sent]


class FakeHass:
    async def async_add_executor_job(self, func, *args):
        # Real worker thread, like HA: lets concurrency bugs show up
        return await asyncio.get_running_loop().run_in_executor(None, func, *args)

    def async_create_background_task(self, coro, name):
        return asyncio.get_running_loop().create_task(coro)

    class bus:
        listeners = {}

        @classmethod
        def async_listen_once(cls, event, callback):
            cls.listeners[event] = callback
            return lambda: cls.listeners.pop(event, None)


@pytest.fixture
def controller(monkeypatch):
    fake = FakeController()
    monkeypatch.setattr(light_module.WifiLedShopLight, "_send_command", fake)
    return fake


@pytest.fixture
def light(controller):
    """A light wired to the fake controller, with state read from REAL_SYNC."""
    entity = light_module.WifiLedShopLight("192.0.2.1", "Test", {}, FakeCoordinator())
    entity.update()
    entity.hass = entity._hass = FakeHass()
    controller.sent.clear()
    return entity
