"""Tests for Neewer BLE device state handling."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch


ROOT = Path(__file__).parents[1]
PACKAGE_NAME = "neewer_ble_test_package"

PACKAGE = types.ModuleType(PACKAGE_NAME)
PACKAGE.__path__ = [str(ROOT / "custom_components" / "neewer_ble")]
sys.modules[PACKAGE_NAME] = PACKAGE

BLEAK = types.ModuleType("bleak")
BLEAK.BleakClient = object
BLEAK_BACKENDS = types.ModuleType("bleak.backends")
BLEAK_DEVICE = types.ModuleType("bleak.backends.device")
BLEAK_DEVICE.BLEDevice = object
BLEAK_EXC = types.ModuleType("bleak.exc")
BLEAK_EXC.BleakError = Exception
sys.modules["bleak"] = BLEAK
sys.modules["bleak.backends"] = BLEAK_BACKENDS
sys.modules["bleak.backends.device"] = BLEAK_DEVICE
sys.modules["bleak.exc"] = BLEAK_EXC

RETRY_CONNECTOR = types.ModuleType("bleak_retry_connector")
RETRY_CONNECTOR.establish_connection = AsyncMock()
RETRY_CONNECTOR.BleakClientWithServiceCache = object
sys.modules["bleak_retry_connector"] = RETRY_CONNECTOR


def load_module(name: str, path: Path):
    """Load a module from the integration without importing Home Assistant."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


load_module(
    f"{PACKAGE_NAME}.const",
    ROOT / "custom_components" / "neewer_ble" / "const.py",
)
DEVICE_MODULE = load_module(
    f"{PACKAGE_NAME}.neewer_device",
    ROOT / "custom_components" / "neewer_ble" / "neewer_device.py",
)
NeewerLightDevice = DEVICE_MODULE.NeewerLightDevice


def make_device(*, cct_only: bool = False, light_type: int = 0):
    """Create a device instance without a BLE backend."""
    device = object.__new__(NeewerLightDevice)
    device._model_info = {
        "name": "Test",
        "rgb": False,
        "cct_range": (3200, 5600),
        "cct_only": cct_only,
        "light_type": light_type,
    }
    device._name = "Test Light"
    device._address = "AA:BB:CC:DD:EE:FF"
    device._hw_mac_address = None
    device._is_on = False
    device._brightness = 50
    device._color_temp = 3200
    device._hue = 0
    device._saturation = 100
    device._has_remembered_state = False
    device._default_brightness = 50
    device._default_color_temp = 3200
    device._client = None
    device._connected = False
    device._connection_lock = asyncio.Lock()
    device._command_lock = asyncio.Lock()
    device._command_generation = 0
    device._idle_disconnect_task = None
    return device


class DeviceStateTests(unittest.IsolatedAsyncioTestCase):
    """Test state updates around BLE command results."""

    async def test_failed_turn_on_preserves_state(self) -> None:
        """A failed BLE write must not publish the requested state."""
        device = make_device()
        device._send_commands = AsyncMock(return_value=False)

        success = await device.turn_on(brightness=80, color_temp_kelvin=5600)

        self.assertFalse(success)
        self.assertFalse(device.is_on)
        self.assertEqual(50, device.brightness)
        self.assertEqual(3200, device.color_temp_kelvin)

    async def test_successful_turn_on_commits_state(self) -> None:
        """A successful BLE write should publish the requested state."""
        device = make_device()
        device._send_commands = AsyncMock(return_value=True)

        success = await device.turn_on(brightness=80, color_temp_kelvin=5600)

        self.assertTrue(success)
        self.assertTrue(device.is_on)
        self.assertEqual(80, device.brightness)
        self.assertEqual(5600, device.color_temp_kelvin)

    async def test_failed_turn_off_preserves_state(self) -> None:
        """A failed off command must not report the light as off."""
        device = make_device()
        device._is_on = True
        device._send_command = AsyncMock(return_value=False)

        success = await device.turn_off()

        self.assertFalse(success)
        self.assertTrue(device.is_on)

    async def test_cct_only_turn_on_is_one_command_sequence(self) -> None:
        """CCT-only brightness and temperature writes should be atomic."""
        device = make_device(cct_only=True)
        device._send_commands = AsyncMock(return_value=True)

        success = await device.turn_on(brightness=60, color_temp_kelvin=4400)

        self.assertTrue(success)
        device._send_commands.assert_awaited_once()
        commands = device._send_commands.await_args.args[0]
        self.assertEqual(3, len(commands))
        self.assertEqual([120, 129, 1, 1, 251], commands[0])

    async def test_temperature_change_preserves_current_brightness(self) -> None:
        """Changing temperature while on must not restore default brightness."""
        device = make_device(cct_only=True)
        device._is_on = True
        device._brightness = 75
        device._default_brightness = 50
        device._send_commands = AsyncMock(return_value=True)

        success = await device.turn_on(color_temp_kelvin=4400)

        self.assertTrue(success)
        self.assertEqual(75, device.brightness)
        commands = device._send_commands.await_args.args[0]
        self.assertEqual(75, commands[0][3])

    async def test_brightness_change_preserves_current_temperature(self) -> None:
        """Changing brightness while on must not restore default temperature."""
        device = make_device(cct_only=True)
        device._is_on = True
        device._color_temp = 5600
        device._default_color_temp = 3200
        device._send_commands = AsyncMock(return_value=True)

        success = await device.turn_on(brightness=75)

        self.assertTrue(success)
        self.assertEqual(5600, device.color_temp_kelvin)
        commands = device._send_commands.await_args.args[0]
        self.assertEqual(56, commands[1][3])

    async def test_temperature_is_rounded_to_hardware_resolution(self) -> None:
        """Temperature requests should resolve to 100 K increments."""
        device = make_device(cct_only=True)
        device._send_commands = AsyncMock(return_value=True)

        success = await device.turn_on(color_temp_kelvin=4451)

        self.assertTrue(success)
        self.assertEqual(4500, device.color_temp_kelvin)
        commands = device._send_commands.await_args.args[0]
        self.assertEqual(45, commands[2][3])

    async def test_updated_defaults_are_used_for_next_command(self) -> None:
        """Option changes should replace the remembered default state."""
        device = make_device()
        device._send_commands = AsyncMock(return_value=True)

        device.set_defaults(75, 4400)
        await device.turn_on()

        self.assertEqual(75, device.brightness)
        self.assertEqual(4400, device.color_temp_kelvin)

    async def test_turn_on_after_turn_off_restores_latest_settings(self) -> None:
        """A normal power cycle should restore the last successful settings."""
        device = make_device(cct_only=True)
        device._send_commands = AsyncMock(return_value=True)
        device._send_command = AsyncMock(return_value=True)

        await device.turn_on(brightness=75, color_temp_kelvin=4400)
        await device.turn_off()
        success = await device.turn_on()

        self.assertTrue(success)
        self.assertEqual(75, device.brightness)
        self.assertEqual(4400, device.color_temp_kelvin)
        commands = device._send_commands.await_args_list[-1].args[0]
        self.assertEqual(75, commands[1][3])
        self.assertEqual(44, commands[2][3])


class PowerCommandTests(unittest.IsolatedAsyncioTestCase):
    """Test native Neewer power command construction and use."""

    def test_standard_power_commands(self) -> None:
        """Standard devices should use the native 0x81 command."""
        device = make_device()

        self.assertEqual(
            [120, 129, 1, 1, 251], device._build_power_command(True)
        )
        self.assertEqual(
            [120, 129, 1, 2, 252], device._build_power_command(False)
        )

    def test_infinity_power_commands(self) -> None:
        """Infinity devices should use the MAC-wrapped 0x8D command."""
        device = make_device(light_type=1)

        with patch.object(DEVICE_MODULE.platform, "system", return_value="Linux"):
            self.assertEqual(
                [120, 141, 8, 170, 187, 204, 221, 238, 255, 129, 1, 138],
                device._build_power_command(True),
            )
            self.assertEqual(
                [120, 141, 8, 170, 187, 204, 221, 238, 255, 129, 0, 137],
                device._build_power_command(False),
            )

    async def test_turn_off_uses_power_command_and_preserves_brightness(self) -> None:
        """Turning off should enter standby without replacing brightness."""
        device = make_device(cct_only=True)
        device._is_on = True
        device._brightness = 75
        device._send_command = AsyncMock(return_value=True)

        success = await device.turn_off()

        self.assertTrue(success)
        self.assertFalse(device.is_on)
        self.assertEqual(75, device.brightness)
        device._send_command.assert_awaited_once_with([120, 129, 1, 2, 252])

    async def test_turn_on_sends_power_before_light_settings(self) -> None:
        """A light in standby should receive power before its settings."""
        device = make_device(cct_only=True)
        device._has_remembered_state = True
        device._brightness = 75
        device._color_temp = 4400
        device._send_commands = AsyncMock(return_value=True)

        success = await device.turn_on()

        self.assertTrue(success)
        commands = device._send_commands.await_args.args[0]
        self.assertEqual([120, 129, 1, 1, 251], commands[0])
        self.assertEqual(75, commands[1][3])
        self.assertEqual(44, commands[2][3])

    async def test_restored_settings_are_used_after_integration_reload(self) -> None:
        """Restored HA state should replace defaults for the next turn-on."""
        device = make_device(cct_only=True)
        device._send_commands = AsyncMock(return_value=True)

        device.restore_state(
            is_on=False,
            brightness=37,
            color_temp_kelvin=4400,
        )
        success = await device.turn_on()

        self.assertTrue(success)
        self.assertEqual(37, device.brightness)
        self.assertEqual(4400, device.color_temp_kelvin)
        commands = device._send_commands.await_args.args[0]
        self.assertEqual(37, commands[0][3])
        self.assertEqual(44, commands[1][3])

    def test_zero_brightness_does_not_replace_last_nonzero_default(self) -> None:
        """An old soft-off state should not restore zero as the on level."""
        device = make_device()
        device._default_brightness = 50
        device._brightness = 50

        device.restore_state(is_on=False, brightness=0)

        self.assertEqual(50, device.brightness)
        self.assertFalse(device._has_remembered_state)


class CommandQueueTests(unittest.IsolatedAsyncioTestCase):
    """Test coalescing of BLE commands while another write is active."""

    async def test_only_latest_waiting_command_is_sent(self) -> None:
        """Intermediate commands should be discarded instead of queued."""
        device = make_device()
        first_write_started = asyncio.Event()
        release_first_write = asyncio.Event()
        writes: list[bytes] = []

        async def write_gatt_char(*args, **kwargs) -> None:
            command = args[1]
            writes.append(command)
            if len(writes) == 1:
                first_write_started.set()
                await release_first_write.wait()

        client = types.SimpleNamespace(write_gatt_char=write_gatt_char)
        device._client = client
        device.connect = AsyncMock(return_value=True)
        device._schedule_idle_disconnect = Mock()

        active = asyncio.create_task(device._send_command([1]))
        await first_write_started.wait()

        superseded = asyncio.create_task(device._send_command([2]))
        await asyncio.sleep(0)
        latest = asyncio.create_task(device._send_command([3]))
        await asyncio.sleep(0)

        release_first_write.set()
        results = await asyncio.gather(active, superseded, latest)

        self.assertEqual([True, True, True], results)
        self.assertEqual([bytes([1]), bytes([3])], writes)


class ConnectionLifecycleTests(unittest.IsolatedAsyncioTestCase):
    """Test idle connection cleanup around BLE commands."""

    async def test_successful_write_does_not_wait_for_disconnect(self) -> None:
        """A successful write should schedule cleanup and return immediately."""
        device = make_device()
        client = types.SimpleNamespace(write_gatt_char=AsyncMock())
        device._client = client
        device.connect = AsyncMock(return_value=True)
        device._schedule_idle_disconnect = Mock()
        device._disconnect_client = AsyncMock()

        success = await device._send_command([1])

        self.assertTrue(success)
        device._schedule_idle_disconnect.assert_called_once_with(1)
        device._disconnect_client.assert_not_awaited()

    async def test_only_latest_generation_may_disconnect(self) -> None:
        """An expired timer from an older command must not disconnect."""
        device = make_device()
        device._command_generation = 2
        device._disconnect_client = AsyncMock()

        with patch.object(DEVICE_MODULE, "IDLE_DISCONNECT_SECONDS", 0):
            await device._disconnect_after_idle(1)
            device._disconnect_client.assert_not_awaited()

            await device._disconnect_after_idle(2)
            device._disconnect_client.assert_awaited_once()

    async def test_explicit_disconnect_cancels_idle_cleanup(self) -> None:
        """Integration unload should cancel the timer and disconnect now."""
        device = make_device()
        idle_task = asyncio.create_task(asyncio.Event().wait())
        device._idle_disconnect_task = idle_task
        device._disconnect_client = AsyncMock()

        await device.disconnect()

        self.assertTrue(idle_task.cancelling())
        self.assertIsNone(device._idle_disconnect_task)
        device._disconnect_client.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
