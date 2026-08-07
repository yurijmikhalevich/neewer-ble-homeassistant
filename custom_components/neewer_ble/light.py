"""Light platform for Neewer BLE Lights."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_MODE,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_HS_COLOR,
    ColorMode,
    LightEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_NAME, STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import DOMAIN
from .neewer_device import NeewerLightDevice

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Neewer BLE light from a config entry."""
    _LOGGER.debug("Setting up light entity for entry: %s", entry.entry_id)

    device: NeewerLightDevice = hass.data[DOMAIN][entry.entry_id]

    _LOGGER.debug(
        "Creating light entity - Name: %s, Model: %s, RGB: %s, Infinity: %s",
        device.name,
        device.model_name,
        device.supports_rgb,
        device.uses_infinity_protocol,
    )

    async_add_entities([NeewerBLELight(device, entry)])


class NeewerBLELight(LightEntity, RestoreEntity):
    """Representation of a Neewer BLE Light."""

    _attr_has_entity_name = True
    _attr_name = None  # Use device name
    _attr_should_poll = False  # No polling - we use brightness=0 for "off" so power status is unreliable

    def __init__(self, device: NeewerLightDevice, entry: ConfigEntry) -> None:
        """Initialize the light."""
        self._device = device
        self._entry = entry
        
        # Entity attributes
        self._attr_unique_id = device.address.replace(":", "_").lower()
        
        # Determine supported color modes
        if device.supports_rgb:
            self._attr_supported_color_modes = {ColorMode.COLOR_TEMP, ColorMode.HS}
            self._attr_color_mode = ColorMode.COLOR_TEMP
        else:
            self._attr_supported_color_modes = {ColorMode.COLOR_TEMP}
            self._attr_color_mode = ColorMode.COLOR_TEMP
        
        # Color temperature range
        min_kelvin, max_kelvin = device.color_temp_range
        self._attr_min_color_temp_kelvin = min_kelvin
        self._attr_max_color_temp_kelvin = max_kelvin
        
        # Device info
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device.address)},
            name=entry.data.get(CONF_NAME, device.name),
            manufacturer="Neewer",
            model=device.model_name,
        )

    @property
    def is_on(self) -> bool:
        """Return true if light is on."""
        return self._device.is_on

    @property
    def brightness(self) -> int | None:
        """Return the brightness of this light between 0..255."""
        # Convert 0-100 to 0-255
        return round(self._device.brightness * 255 / 100)

    @property
    def color_temp_kelvin(self) -> int | None:
        """Return the color temperature in Kelvin."""
        return self._device.color_temp_kelvin

    @property
    def hs_color(self) -> tuple[float, float] | None:
        """Return the hue and saturation color value."""
        if self._device.supports_rgb:
            return (self._device.hue, self._device.saturation)
        return None

    async def async_added_to_hass(self) -> None:
        """Restore the last light settings after setup or an integration update."""
        await super().async_added_to_hass()

        last_state = await self.async_get_last_state()
        if last_state is None or last_state.state not in (STATE_ON, STATE_OFF):
            return

        brightness = last_state.attributes.get(ATTR_BRIGHTNESS)
        brightness_pct = None
        if isinstance(brightness, (int, float)) and brightness > 0:
            brightness_pct = round(brightness * 100 / 255)

        color_temp_kelvin = last_state.attributes.get(ATTR_COLOR_TEMP_KELVIN)
        if not isinstance(color_temp_kelvin, (int, float)):
            color_temp_kelvin = None

        hue = None
        saturation = None
        hs_color = last_state.attributes.get(ATTR_HS_COLOR)
        if isinstance(hs_color, (list, tuple)) and len(hs_color) == 2:
            if isinstance(hs_color[0], (int, float)):
                hue = round(hs_color[0])
            if isinstance(hs_color[1], (int, float)):
                saturation = round(hs_color[1])

        self._device.restore_state(
            is_on=last_state.state == STATE_ON,
            brightness=brightness_pct,
            color_temp_kelvin=(
                round(color_temp_kelvin)
                if color_temp_kelvin is not None
                else None
            ),
            hue=hue,
            saturation=saturation,
        )

        restored_color_mode = last_state.attributes.get(ATTR_COLOR_MODE)
        if restored_color_mode in {
            color_mode.value for color_mode in self._attr_supported_color_modes
        }:
            self._attr_color_mode = ColorMode(restored_color_mode)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on the light."""
        brightness = kwargs.get(ATTR_BRIGHTNESS)
        color_temp_kelvin = kwargs.get(ATTR_COLOR_TEMP_KELVIN)
        hs_color = kwargs.get(ATTR_HS_COLOR)
        
        # Convert HA brightness (0-255) to Neewer (0-100)
        brightness_pct = (
            round(brightness * 100 / 255) if brightness is not None else None
        )
        
        if hs_color is not None and self._device.supports_rgb:
            # RGB mode
            hue, saturation = hs_color
            success = await self._device.set_rgb(
                hue=int(hue),
                saturation=int(saturation),
                brightness=brightness_pct,
            )
            color_mode = ColorMode.HS
        else:
            # CCT mode
            success = await self._device.turn_on(
                brightness=brightness_pct,
                color_temp_kelvin=color_temp_kelvin,
            )
            color_mode = ColorMode.COLOR_TEMP

        if not success:
            self.async_write_ha_state()
            raise HomeAssistantError(f"Failed to send command to {self._device.name}")

        self._attr_color_mode = color_mode
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the light."""
        if not await self._device.turn_off():
            self.async_write_ha_state()
            raise HomeAssistantError(f"Failed to send command to {self._device.name}")
        self.async_write_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        """Handle removal from Home Assistant."""
        await self._device.disconnect()
