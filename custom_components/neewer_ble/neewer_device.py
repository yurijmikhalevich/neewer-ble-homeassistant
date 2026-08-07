"""Neewer BLE device communication handler."""

from __future__ import annotations

import asyncio
import logging
import platform
import subprocess

from bleak import BleakClient
from bleak.backends.device import BLEDevice
from bleak.exc import BleakError
from bleak_retry_connector import establish_connection, BleakClientWithServiceCache

from .const import (
    NEEWER_WRITE_CHARACTERISTIC_UUID,
    MAX_CONNECTION_RETRIES,
    detect_model_info,
    kelvin_to_protocol_temp,
)

_LOGGER = logging.getLogger(__name__)

# Protocol constants (from NeewerLite-Python)
# Standard protocol: [0x78, CMD, LEN, ...params, checksum]
# Infinity protocol: [0x78, CMD, LEN, MAC(6), ...params, checksum]

# Standard protocol command bytes
STD_BRI_CMD = 0x82     # 130 - Brightness only (for old CCT lights)
STD_TEMP_CMD = 0x83    # 131 - Color temperature only (for old CCT lights)
STD_HSI_CMD = 0x86     # 134 - HSI mode (hue, sat, brightness)
STD_CCT_CMD = 0x87     # 135 - CCT mode (brightness, temp, GM)
STD_POWER_CMD = 0x81   # 129 - Power on/standby

# Infinity protocol command bytes
INF_POWER_CMD = 0x8D   # 141 - Power command
INF_CCT_CMD = 0x90     # 144 - CCT mode
INF_HSI_CMD = 0x8F     # 143 - HSI mode (NOT 0x91!)

# Keep the connection open so nearby UI commands can reuse it.
IDLE_DISCONNECT_SECONDS = 30.0


class NeewerLightDevice:
    """Represents a Neewer BLE light device."""

    def __init__(
        self,
        ble_device: BLEDevice,
        model_info: dict | None = None,
        default_brightness: int = 100,
        default_color_temp: int = 3200,
    ) -> None:
        """Initialize the Neewer light device."""
        self._ble_device = ble_device
        self._client: BleakClient | None = None
        self._connection_lock = asyncio.Lock()
        self._command_lock = asyncio.Lock()
        self._command_generation = 0
        self._idle_disconnect_task: asyncio.Task[None] | None = None

        # Device info
        self._address = ble_device.address
        self._name = ble_device.name or "Unknown Neewer Light"
        self._model_info = model_info or self._detect_model()

        # Hardware MAC address (needed for Infinity protocol)
        # On macOS, bleak returns UUIDs, not real MAC addresses
        self._hw_mac_address: str | None = None

        # Defaults used for turn-on commands without explicit values
        self._default_brightness = max(0, min(100, default_brightness))
        self._default_color_temp = self._normalize_color_temp(default_color_temp)

        # State - initialize to defaults
        self._is_on = False
        self._brightness = self._default_brightness
        self._color_temp = self._default_color_temp
        self._hue = 0
        self._saturation = 100
        self._has_remembered_state = False
        self._connected = False

    def _detect_model(self) -> dict:
        """Detect model info from device name.

        Light types per NeewerLite-Python:
          0 = Standard: CCT uses [0x78, 0x87, 0x02, bri, temp] (5 bytes, no GM)
          1 = Infinity: Full infinity protocol with MAC address
          2 = Infinity-hybrid: CCT uses [0x78, 0x87, 0x03, bri, temp, GM] (6 bytes)

        cct_only lights use separate 0x82 (brightness) and 0x83 (temp) commands.
        """
        info = detect_model_info(self._name)
        if info is not None:
            _LOGGER.debug("Detected model: %s (light_type=%d, cct_only=%s)",
                          info["name"], info.get("light_type", 0), info.get("cct_only", False))
            return info

        # Default to generic standard protocol light
        _LOGGER.debug("Unknown model, using defaults for: %s", self._name)
        return {
            "name": "Unknown",
            "rgb": False,
            "cct_range": (3200, 5600),
            "cct_only": False,
            "light_type": 0,
        }

    @property
    def address(self) -> str:
        """Return the BLE address."""
        return self._address

    @property
    def name(self) -> str:
        """Return the device name."""
        return self._name

    @property
    def model_name(self) -> str:
        """Return the model name."""
        return self._model_info.get("name", "Unknown")

    @property
    def supports_rgb(self) -> bool:
        """Return True if device supports RGB."""
        return self._model_info.get("rgb", False)

    @property
    def light_type(self) -> int:
        """Return the light type (0=standard, 1=infinity, 2=infinity-hybrid)."""
        return self._model_info.get("light_type", 0)

    @property
    def uses_infinity_protocol(self) -> bool:
        """Return True if device uses the full Infinity protocol (type 1)."""
        return self.light_type == 1

    @property
    def is_cct_only(self) -> bool:
        """Return True if device needs separate brightness/temp commands."""
        return self._model_info.get("cct_only", False)

    @property
    def color_temp_range(self) -> tuple[int, int]:
        """Return the color temperature range in Kelvin."""
        return self._model_info.get("cct_range", (3200, 5600))

    @property
    def is_on(self) -> bool:
        """Return True if light is on."""
        return self._is_on

    @property
    def brightness(self) -> int:
        """Return brightness (0-100)."""
        return self._brightness

    @property
    def color_temp_kelvin(self) -> int:
        """Return color temperature in Kelvin."""
        return self._color_temp

    @property
    def hue(self) -> int:
        """Return hue (0-360)."""
        return self._hue

    @property
    def saturation(self) -> int:
        """Return saturation (0-100)."""
        return self._saturation

    @property
    def is_connected(self) -> bool:
        """Return True if connected."""
        return self._connected and self._client is not None and self._client.is_connected

    def _get_hardware_mac_macos(self) -> str | None:
        """Get hardware MAC address on macOS using system_profiler.

        On macOS, bleak returns UUIDs instead of real MAC addresses.
        We need the real MAC for Infinity protocol commands.
        """
        try:
            result = subprocess.run(
                ["system_profiler", "SPBluetoothDataType"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            output = result.stdout

            # Find the device by name
            name_offset = output.find(self._name)
            if name_offset == -1:
                _LOGGER.debug("Device %s not found in system_profiler output", self._name)
                return None

            # Find "Address:" after the device name
            address_offset = output.find("Address:", name_offset)
            if address_offset == -1:
                _LOGGER.debug("Address not found for %s", self._name)
                return None

            # Extract the MAC address (format: XX-XX-XX-XX-XX-XX or XX:XX:XX:XX:XX:XX)
            # Address is 17 chars after "Address: "
            mac_start = address_offset + 9
            mac_str = output[mac_start:mac_start + 17].strip()

            # Validate it looks like a MAC address
            mac_clean = mac_str.replace("-", ":").upper()
            parts = mac_clean.split(":")
            if len(parts) == 6 and all(len(p) == 2 for p in parts):
                _LOGGER.debug("Found hardware MAC for %s: %s", self._name, mac_clean)
                return mac_clean

            _LOGGER.debug("Invalid MAC format found: %s", mac_str)
            return None

        except subprocess.TimeoutExpired:
            _LOGGER.warning("system_profiler timed out")
            return None
        except Exception as err:
            _LOGGER.debug("Error getting hardware MAC: %s", err)
            return None

    def _get_mac_bytes(self) -> list[int]:
        """Convert MAC address string to list of integer bytes."""
        # For Infinity protocol on macOS, we need the real hardware MAC
        if self.uses_infinity_protocol and platform.system() == "Darwin":
            if self._hw_mac_address is None:
                self._hw_mac_address = self._get_hardware_mac_macos()

            if self._hw_mac_address:
                mac = self._hw_mac_address.replace("-", ":")
                parts = mac.split(":")
                if len(parts) == 6:
                    return [int(p, 16) for p in parts]

            _LOGGER.warning(
                "Could not get hardware MAC for %s on macOS, Infinity commands may fail",
                self._name
            )

        # For non-macOS or non-Infinity, use the BLE address directly
        mac = self._address.replace("-", ":")
        parts = mac.split(":")
        if len(parts) == 6:
            return [int(p, 16) for p in parts]

        # Fallback - return zeros if MAC format is unexpected
        _LOGGER.warning("Unexpected MAC format: %s", self._address)
        return [0, 0, 0, 0, 0, 0]

    def _calculate_checksum(self, data: list[int]) -> int:
        """Calculate checksum for command (sum of all bytes & 0xFF)."""
        checksum = 0
        for byte in data:
            if byte < 0:
                checksum += byte + 256
            else:
                checksum += byte
        return checksum & 0xFF

    def _add_checksum(self, cmd: list[int]) -> list[int]:
        """Add checksum byte to command."""
        return cmd + [self._calculate_checksum(cmd)]

    async def connect(self) -> bool:
        """Connect to the device using bleak-retry-connector for reliability."""
        if self.is_connected:
            return True

        async with self._connection_lock:
            try:
                _LOGGER.debug("Connecting to %s", self._address)

                # Use bleak-retry-connector for reliable connection
                self._client = await establish_connection(
                    BleakClientWithServiceCache,
                    self._ble_device,
                    self._name,
                    max_attempts=MAX_CONNECTION_RETRIES,
                )
                self._connected = True
                _LOGGER.info("Connected to %s", self._name)
                return True

            except BleakError as err:
                _LOGGER.error("Failed to connect to %s: %s", self._name, err)
                self._client = None
                self._connected = False
                return False
            except Exception as err:
                _LOGGER.error("Unexpected error connecting to %s: %s", self._name, err)
                self._client = None
                self._connected = False
                return False

    async def _disconnect_client(self) -> None:
        """Disconnect the active client without managing command locking."""
        if self._client:
            try:
                # Add timeout to prevent hanging on disconnect
                await asyncio.wait_for(self._client.disconnect(), timeout=5.0)
            except asyncio.TimeoutError:
                _LOGGER.warning("Timeout disconnecting from %s, forcing cleanup", self._name)
            except Exception as err:
                _LOGGER.debug("Error disconnecting from %s: %s", self._name, err)
            finally:
                self._client = None
                self._connected = False

    def _cancel_idle_disconnect(self) -> None:
        """Cancel pending idle cleanup before reusing the connection."""
        task = self._idle_disconnect_task
        self._idle_disconnect_task = None
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    async def _disconnect_after_idle(self, generation: int) -> None:
        """Disconnect once the latest command has been idle long enough."""
        current_task = asyncio.current_task()
        try:
            await asyncio.sleep(IDLE_DISCONNECT_SECONDS)
            async with self._command_lock:
                if generation == self._command_generation:
                    await self._disconnect_client()
        except asyncio.CancelledError:
            return
        finally:
            if self._idle_disconnect_task is current_task:
                self._idle_disconnect_task = None

    def _schedule_idle_disconnect(self, generation: int) -> None:
        """Restart idle cleanup after a successful command sequence."""
        self._cancel_idle_disconnect()
        self._idle_disconnect_task = asyncio.create_task(
            self._disconnect_after_idle(generation),
            name=f"neewer-idle-disconnect-{self._name}",
        )

    async def disconnect(self) -> None:
        """Cancel idle cleanup and disconnect safely between commands."""
        self._cancel_idle_disconnect()
        async with self._command_lock:
            await self._disconnect_client()

    async def _send_command(self, command: list[int]) -> bool:
        """Send one command to the device."""
        return await self._send_commands([command])

    async def _send_commands(self, commands: list[list[int]]) -> bool:
        """Send an atomic sequence, superseding older sequences still waiting."""
        self._command_generation += 1
        generation = self._command_generation

        async with self._command_lock:
            if generation != self._command_generation:
                _LOGGER.debug(
                    "Skipping superseded command sequence for %s",
                    self._name,
                )
                return True

            self._cancel_idle_disconnect()

            if not await self.connect():
                return False

            try:
                for index, command in enumerate(commands):
                    _LOGGER.info(
                        "Sending to %s: %s (decimal: %s)",
                        self._name,
                        [hex(byte) for byte in command],
                        command,
                    )
                    await self._client.write_gatt_char(
                        NEEWER_WRITE_CHARACTERISTIC_UUID,
                        bytes(command),
                        response=False,
                    )
                    if index < len(commands) - 1:
                        await asyncio.sleep(0.05)

                self._schedule_idle_disconnect(generation)
                return True
            except asyncio.CancelledError:
                await self._disconnect_client()
                raise
            except Exception as err:
                _LOGGER.error("Failed to send command to %s: %s", self._name, err)
                self._connected = False
                await self._disconnect_client()
                return False

    def _build_cct_command(self, brightness: int, color_temp_kelvin: int) -> list[int]:
        """Build a CCT (brightness + color temperature) command.

        From NeewerLite-Python, based on light_type:
        - Type 0 (standard): [0x78, 0x87, 0x02, brightness, temp] + checksum (5 bytes, no GM)
        - Type 1 (infinity): [0x78, 0x90, 0x0B, MAC(6), 0x87, brightness, temp, GM, 0x04] + checksum
        - Type 2 (infinity-hybrid): [0x78, 0x87, 0x03, brightness, temp, GM] + checksum (6 bytes)

        Args:
            brightness: 0-100
            color_temp_kelvin: Color temperature in Kelvin
        """
        temp_protocol = kelvin_to_protocol_temp(color_temp_kelvin)
        gm_value = 50  # Neutral green-magenta tint

        if self.light_type == 1:
            # Infinity (type 1): [0x78, 0x90, 0x0B, MAC(6), 0x87, brightness, temp, GM, 0x04] + checksum
            cmd = [0x78, INF_CCT_CMD, 0x0B]
            cmd.extend(self._get_mac_bytes())
            cmd.extend([STD_CCT_CMD, brightness, temp_protocol, gm_value, 0x04])
        elif self.light_type == 2:
            # Infinity-hybrid (type 2): [0x78, 0x87, 0x03, brightness, temp, GM] + checksum
            cmd = [0x78, STD_CCT_CMD, 0x03, brightness, temp_protocol, gm_value]
        else:
            # Standard (type 0): [0x78, 0x87, 0x02, brightness, temp] + checksum (no GM!)
            cmd = [0x78, STD_CCT_CMD, 0x02, brightness, temp_protocol]

        return self._add_checksum(cmd)

    def _build_power_command(self, turn_on: bool) -> list[int]:
        """Build a hardware power command.

        Standard and Infinity-hybrid devices use 1 for on and 2 for standby.
        Full Infinity devices wrap the command with the device MAC and use 1
        for on and 0 for standby.
        """
        if self.uses_infinity_protocol:
            cmd = [0x78, INF_POWER_CMD, 0x08]
            cmd.extend(self._get_mac_bytes())
            cmd.extend([STD_POWER_CMD, 0x01 if turn_on else 0x00])
        else:
            cmd = [0x78, STD_POWER_CMD, 0x01, 0x01 if turn_on else 0x02]

        return self._add_checksum(cmd)

    def _build_hsi_command(self, hue: int, saturation: int, intensity: int) -> list[int]:
        """Build an HSI (hue, saturation, intensity) command for RGB lights.

        From NeewerLite-Python:
        - Standard: [120, 134, 4, hue_low, hue_high, saturation, brightness] + checksum
        - Infinity: [120, 143, 11, MAC(6), 134, hue_low, hue_high, saturation, brightness] + checksum

        Args:
            hue: 0-360
            saturation: 0-100
            intensity: 0-100 (brightness)
        """
        # Hue is sent as two bytes (little endian)
        hue_low = hue & 0xFF
        hue_high = (hue >> 8) & 0xFF

        if self.uses_infinity_protocol:
            # Infinity: [0x78, 0x8F, 0x0B, MAC(6), 0x86, hue_low, hue_high, sat, brightness] + checksum
            cmd = [0x78, INF_HSI_CMD, 0x0B]
            cmd.extend(self._get_mac_bytes())
            cmd.extend([STD_HSI_CMD, hue_low, hue_high, saturation, intensity])
        else:
            # Standard: [0x78, 0x86, 0x04, hue_low, hue_high, saturation, brightness] + checksum
            cmd = [0x78, STD_HSI_CMD, 0x04, hue_low, hue_high, saturation, intensity]

        return self._add_checksum(cmd)

    def _build_brightness_only_command(self, brightness: int) -> list[int]:
        """Build a brightness-only command for old CCT lights.

        From NeewerLite-Python:
        - [120, 130, 1, brightness] + checksum

        Args:
            brightness: 0-100
        """
        cmd = [0x78, STD_BRI_CMD, 0x01, brightness]
        return self._add_checksum(cmd)

    def _build_temp_only_command(self, color_temp_kelvin: int) -> list[int]:
        """Build a color temperature-only command for old CCT lights.

        From NeewerLite-Python:
        - [120, 131, 1, temp] + checksum
          where temp is the color temperature in hundreds of Kelvin

        Args:
            color_temp_kelvin: Color temperature in Kelvin
        """
        temp_protocol = kelvin_to_protocol_temp(color_temp_kelvin)
        cmd = [0x78, STD_TEMP_CMD, 0x01, temp_protocol]
        return self._add_checksum(cmd)

    def _normalize_color_temp(self, kelvin: int) -> int:
        """Clamp Kelvin to the device range and its 100 K resolution."""
        min_k, max_k = self.color_temp_range
        rounded_kelvin = ((kelvin + 50) // 100) * 100
        return max(min_k, min(max_k, rounded_kelvin))

    async def turn_on(
        self,
        brightness: int | None = None,
        color_temp_kelvin: int | None = None,
        hue: int | None = None,
        saturation: int | None = None,
    ) -> bool:
        """Turn on the light with optional parameters."""
        use_remembered_state = self._is_on or self._has_remembered_state
        new_brightness = (
            max(0, min(100, brightness))
            if brightness is not None
            else self._brightness if use_remembered_state else self._default_brightness
        )
        new_color_temp = (
            self._normalize_color_temp(color_temp_kelvin)
            if color_temp_kelvin is not None
            else self._color_temp if use_remembered_state else self._default_color_temp
        )

        commands: list[list[int]] = []
        if not self._is_on:
            commands.append(self._build_power_command(True))

        # For RGB lights with hue/saturation
        if self.supports_rgb and hue is not None:
            new_hue = max(0, min(360, hue))
            new_saturation = (
                max(0, min(100, saturation))
                if saturation is not None
                else self._saturation
            )
            commands.append(
                self._build_hsi_command(new_hue, new_saturation, new_brightness)
            )
            success = await self._send_commands(commands)
            if success:
                self._hue = new_hue
                self._saturation = new_saturation
        elif self.is_cct_only:
            commands.extend(
                [
                    self._build_brightness_only_command(new_brightness),
                    self._build_temp_only_command(new_color_temp),
                ]
            )
            success = await self._send_commands(commands)
        else:
            commands.append(self._build_cct_command(new_brightness, new_color_temp))
            success = await self._send_commands(commands)

        if success:
            self._is_on = True
            self._brightness = new_brightness
            self._color_temp = new_color_temp
            self._has_remembered_state = True
        return success

    async def turn_off(self) -> bool:
        """Put the light into its hardware standby state."""
        success = await self._send_command(self._build_power_command(False))
        if success:
            self._is_on = False
        return success

    async def set_brightness(self, brightness: int) -> bool:
        """Set brightness (0-100)."""
        new_brightness = max(0, min(100, brightness))

        if self.is_cct_only:
            # Old CCT-only lights use separate brightness command
            cmd = self._build_brightness_only_command(new_brightness)
        else:
            # Standard/Infinity lights use combined CCT command
            cmd = self._build_cct_command(new_brightness, self._color_temp)

        success = await self._send_command(cmd)
        if success:
            self._brightness = new_brightness
            self._is_on = new_brightness > 0
            self._has_remembered_state = True
        return success

    async def set_color_temp(self, kelvin: int) -> bool:
        """Set color temperature in Kelvin."""
        new_color_temp = self._normalize_color_temp(kelvin)

        if self._is_on:
            if self.is_cct_only:
                # Old CCT-only lights use separate temp command
                cmd = self._build_temp_only_command(new_color_temp)
            else:
                # Standard/Infinity lights use combined CCT command
                cmd = self._build_cct_command(self._brightness, new_color_temp)

            success = await self._send_command(cmd)
            if not success:
                return False

        self._color_temp = new_color_temp
        self._has_remembered_state = True
        return True

    async def set_rgb(self, hue: int, saturation: int, brightness: int | None = None) -> bool:
        """Set RGB color using HSI values."""
        if not self.supports_rgb:
            _LOGGER.warning("Device %s does not support RGB", self._name)
            return False

        new_hue = max(0, min(360, hue))
        new_saturation = max(0, min(100, saturation))
        new_brightness = (
            max(0, min(100, brightness))
            if brightness is not None
            else self._brightness
        )

        commands: list[list[int]] = []
        if not self._is_on:
            commands.append(self._build_power_command(True))
        commands.append(
            self._build_hsi_command(new_hue, new_saturation, new_brightness)
        )
        success = await self._send_commands(commands)
        if success:
            self._hue = new_hue
            self._saturation = new_saturation
            self._brightness = new_brightness
            self._is_on = True
            self._has_remembered_state = True
        return success

    def set_defaults(self, brightness: int, color_temp_kelvin: int) -> None:
        """Update default values (called when options change)."""
        self._default_brightness = max(0, min(100, brightness))
        self._default_color_temp = self._normalize_color_temp(color_temp_kelvin)
        _LOGGER.debug(
            "Updated defaults for %s: brightness=%d, color_temp=%dK",
            self._name,
            brightness,
            color_temp_kelvin,
        )

    def restore_state(
        self,
        *,
        is_on: bool,
        brightness: int | None = None,
        color_temp_kelvin: int | None = None,
        hue: int | None = None,
        saturation: int | None = None,
    ) -> None:
        """Restore the last Home Assistant state without sending BLE commands."""
        has_remembered_state = False

        # A zero brightness represents an old soft-off state, not a useful
        # level to recall the next time the light is turned on.
        if brightness is not None and brightness > 0:
            self._brightness = max(1, min(100, brightness))
            has_remembered_state = True
        if color_temp_kelvin is not None:
            self._color_temp = self._normalize_color_temp(color_temp_kelvin)
            has_remembered_state = True
        if hue is not None:
            self._hue = max(0, min(360, hue))
            has_remembered_state = True
        if saturation is not None:
            self._saturation = max(0, min(100, saturation))
            has_remembered_state = True

        self._is_on = is_on
        self._has_remembered_state = has_remembered_state
