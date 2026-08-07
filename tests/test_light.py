"""Tests for Home Assistant light state restoration."""

from __future__ import annotations

from enum import Enum
import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock


ROOT = Path(__file__).parents[1]
PACKAGE_NAME = "neewer_ble_light_test_package"

PACKAGE = types.ModuleType(PACKAGE_NAME)
PACKAGE.__path__ = [str(ROOT / "custom_components" / "neewer_ble")]
sys.modules[PACKAGE_NAME] = PACKAGE


class ColorMode(str, Enum):
    """Minimal Home Assistant color mode enum."""

    COLOR_TEMP = "color_temp"
    HS = "hs"


class LightEntity:
    """Minimal Home Assistant light entity."""

    async def async_added_to_hass(self) -> None:
        """Run entity setup."""


class RestoreEntity:
    """Minimal Home Assistant restore entity."""

    async def async_get_last_state(self):
        """Return the state supplied by the test."""
        return self._test_last_state


class DeviceInfo(dict):
    """Minimal device info mapping."""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)


def install_module(name: str, **attributes) -> None:
    """Install a minimal dependency module for importing the light platform."""
    module = types.ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    sys.modules[name] = module


install_module("homeassistant")
install_module("homeassistant.components")
install_module(
    "homeassistant.components.light",
    ATTR_BRIGHTNESS="brightness",
    ATTR_COLOR_MODE="color_mode",
    ATTR_COLOR_TEMP_KELVIN="color_temp_kelvin",
    ATTR_HS_COLOR="hs_color",
    ColorMode=ColorMode,
    LightEntity=LightEntity,
)
install_module("homeassistant.config_entries", ConfigEntry=object)
install_module(
    "homeassistant.const",
    CONF_NAME="name",
    STATE_OFF="off",
    STATE_ON="on",
)
install_module("homeassistant.core", HomeAssistant=object)
install_module("homeassistant.exceptions", HomeAssistantError=RuntimeError)
install_module("homeassistant.helpers")
install_module("homeassistant.helpers.device_registry", DeviceInfo=DeviceInfo)
install_module(
    "homeassistant.helpers.entity_platform",
    AddEntitiesCallback=object,
)
install_module("homeassistant.helpers.restore_state", RestoreEntity=RestoreEntity)

const_module = types.ModuleType(f"{PACKAGE_NAME}.const")
const_module.DOMAIN = "neewer_ble"
sys.modules[f"{PACKAGE_NAME}.const"] = const_module

device_module = types.ModuleType(f"{PACKAGE_NAME}.neewer_device")
device_module.NeewerLightDevice = object
sys.modules[f"{PACKAGE_NAME}.neewer_device"] = device_module

spec = importlib.util.spec_from_file_location(
    f"{PACKAGE_NAME}.light",
    ROOT / "custom_components" / "neewer_ble" / "light.py",
)
assert spec is not None and spec.loader is not None
light_module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = light_module
spec.loader.exec_module(light_module)
NeewerBLELight = light_module.NeewerBLELight


class LightRestoreTests(unittest.IsolatedAsyncioTestCase):
    """Test restoring the previous Home Assistant light attributes."""

    async def test_restores_last_nonzero_brightness_and_color(self) -> None:
        """A re-created entity should hydrate its device from HA state."""
        device = types.SimpleNamespace(
            address="AA:BB:CC:DD:EE:FF",
            name="Test Light",
            model_name="GL1 Pro",
            supports_rgb=True,
            uses_infinity_protocol=False,
            color_temp_range=(2900, 7000),
            restore_state=Mock(),
        )
        entry = types.SimpleNamespace(data={}, entry_id="test-entry")
        entity = NeewerBLELight(device, entry)
        entity._test_last_state = types.SimpleNamespace(
            state="off",
            attributes={
                "brightness": 94,
                "color_temp_kelvin": 4400,
                "hs_color": (210.4, 67.6),
                "color_mode": "hs",
            },
        )

        await entity.async_added_to_hass()

        device.restore_state.assert_called_once_with(
            is_on=False,
            brightness=37,
            color_temp_kelvin=4400,
            hue=210,
            saturation=68,
        )
        self.assertEqual(ColorMode.HS, entity._attr_color_mode)


if __name__ == "__main__":
    unittest.main()
