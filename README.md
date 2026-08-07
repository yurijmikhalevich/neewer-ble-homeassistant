# Neewer BLE Lights for Home Assistant

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://github.com/hacs/integration)

Control compatible Neewer lights from Home Assistant over Bluetooth Low Energy (BLE).

> This is a cleaned-up fork of [darinlarimore/neewer-ble-homeassistant](https://github.com/darinlarimore/neewer-ble-homeassistant). It adds tested **GL1 Pro** support and includes several reliability and state-handling fixes.

## What changed in this fork

- Added GL1 Pro detection and its 2900–7000 K color-temperature range.
- Simplified discovery by using Home Assistant's Bluetooth integration directly.
- Prevented failed BLE writes from being reported as successful state changes.
- Preserved brightness and color temperature when adjusting either setting.
- Restored the latest settings after power cycles and integration reloads.
- Dropped stale queued updates when a newer light command supersedes them.
- Reused BLE connections during command bursts and disconnected after 30 seconds of inactivity.
- Removed unused BLE and translation code and added focused protocol/state tests.

## Device support

| Device | Status |
| --- | --- |
| GL1 Pro | Tested in this fork |
| MS150B | Reported as tested by the upstream project |

The integration also contains profiles for the following devices, but they have not been verified in this fork:

- GL1 and GL1C
- MS60C
- RGB176, RGB480, RGB512, RGB530, RGB530 Pro, RGB660, RGB660 Pro, RGB800, and RGB960
- SL-80, SNL-480, SNL-530, and SNL-660
- CB100C and CB300B
- RGB1 and TL60 RGB

Neewer has used several BLE protocols across its product range, so a listed profile does not guarantee that every hardware revision will work.

## Features

- Power and brightness control
- Color-temperature control for bi-color lights
- RGB color control for compatible RGB models
- Automatic discovery through Home Assistant Bluetooth
- Manual setup for devices that are not discovered automatically
- Support for local Bluetooth adapters and ESPHome Bluetooth proxies

## Installation

### HACS

1. In HACS, add `https://github.com/yurijmikhalevich/neewer-ble-homeassistant` as a custom **Integration** repository.
2. Install **Neewer BLE**.
3. Restart Home Assistant.

### Manual

Copy `custom_components/neewer_ble` into your Home Assistant `config/custom_components` directory, then restart Home Assistant.

## Setup

Power on the light and make sure it is not connected to the Neewer app or another Bluetooth client. Home Assistant should discover it automatically.

If it is not discovered, go to **Settings → Devices & services → Add integration**, select **Neewer BLE**, and enter the Bluetooth address manually.

## Troubleshooting

- Move the light closer to the Bluetooth adapter or proxy.
- Disconnect the Neewer app; the light may accept only one BLE connection at a time.
- Power-cycle the light, then reload the integration or restart Home Assistant.
- If the device still does not respond, [open an issue](https://github.com/yurijmikhalevich/neewer-ble-homeassistant/issues) with the model, advertised Bluetooth name, and relevant Home Assistant logs.

## Credits

This project builds on the original [Home Assistant integration by Darin Larimore](https://github.com/darinlarimore/neewer-ble-homeassistant) and protocol work from [NeewerLite](https://github.com/keefo/NeewerLite) and [NeewerLite-Python](https://github.com/taburineagle/NeewerLite-Python).

## License

Licensed under the [MIT License](LICENSE).

This is an unofficial integration and is not affiliated with or endorsed by Neewer.
