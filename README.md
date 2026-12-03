# Dreame FP10 Air Purifier Integration for Home Assistant

Custom Home Assistant integration for the **Dreame FP10 Air Purifier** (model `dreame.airp.u2513`, the self-cleaning roller pet purifier), using the Dreame Cloud API.

![License](https://img.shields.io/badge/license-MIT-blue.svg)
![HACS](https://img.shields.io/badge/HACS-custom-orange.svg)
![Home Assistant](https://img.shields.io/badge/Home%20Assistant-2024.6%2B-brightgreen.svg)
[![Buy Me A Coffee](https://img.shields.io/badge/Buy%20Me%20A%20Coffee-support-yellow?style=flat&logo=buy-me-a-coffee)](https://buymeacoffee.com/rchen14b)

## Features

### Fan Entity
- **Power on/off** — "Off" uses Sleep mode at minimum speed to keep the device cloud-connected (Dreame purifiers cannot be woken remotely from true standby)
- **Preset modes** — Smart, Sleep, Customize, Pet (all values verified against a live FP10)
- **Fan speed** — 10 speed levels (10% steps in HA)
- Setting fan speed automatically switches to Customize mode

### Ambient Light
- The FP10's light strip as a real HA **light entity**: on/off, brightness (0–100%), and a **Breathing** effect — all verified read+write against a live device
- The app's Nature/Bright presets are just brightness levels (50 / 80); pick any value in HA

### Sensors
- **PM2.5** — particulate matter (µg/m³)
- **TVOC** — total volatile organic compounds (µg/m³)
- **Temperature** and **Humidity**
- **Air Quality Level** — numeric air quality index from the device
- **HEPA Filter Life / Days Left / Hours Used**
- **Device Location**

### Controls
- **Mode select** — switch Smart / Sleep / Customize / Pet directly (also available as fan preset modes)
- **Switches** — Child Lock, Keypress Tone
- **Number** — Off Timer (0–12 hours)
- **Button** — HEPA Filter Reset

The FP10 has no voice-interaction features; its only sound is the keypress tone.

## Installation

### Via HACS (Recommended)

1. In Home Assistant: **HACS → Integrations**
2. Click **⋮** (top right) → **Custom repositories**
3. Paste URL: `https://github.com/rchen14b/ha-dreame-fp10`
4. Category: **Integration** → **Add**
5. Search **"Dreame FP10"** → **Download** → restart HA
6. **Settings → Devices & Services → + Add Integration** → search "Dreame FP10" → enter your Dreamehome app credentials

### Manual Installation

1. Download or clone this repo
2. Copy `custom_components/dreame_fp10/` into your HA `config/custom_components/` directory
3. Restart Home Assistant
4. **Settings → Devices & Services → + Add Integration** → search "Dreame FP10"

## Setup

- Use your **Dreamehome app** credentials (email + password)
- Select your server region (US, EU, CN, SG, KR)
- The integration automatically discovers all Dreame air purifiers on your account
- Multiple purifiers are supported — each appears as a separate device in HA

## Important Notes

### Power Behavior
Dreame purifiers enter a deep standby when powered off that disconnects them from the cloud entirely. **Neither the Dreamehome app nor this integration can wake the device remotely.** To keep it controllable:

- **"Turn off" in HA** switches to Sleep mode at the lowest fan speed (near silent, minimal power draw)
- **"Turn on" in HA** switches back to AI Purify mode
- **Avoid using the physical power button to turn it off** if you want remote control to keep working

### Cloud Polling
Home Assistant schedules the next poll about 30 seconds after the current poll finishes. Property batches run in sequence, so request timeouts and retries can increase the time between completed polls. Authentication failures, HTTP 429 rate limits, and consecutive connection failures can end a poll early. Connection failures that affect only one batch and read timeouts allow later batches to proceed.

Each environmental sensor becomes unavailable when its property is missing, rejected, or invalid in a completed poll. It recovers on the next poll that retrieves a valid value. Zero and unchanged readings remain valid. Missing readings leave the previous value in the integration's internal cache for diagnostics. Home Assistant shows the sensor as unavailable.

The cloud property responses used here have no documented source measurement timestamp. The integration records when it received each value. Home Assistant state timestamps and repeated successful reads cannot establish when the FP10 measured that value. The Dreamehome app's telemetry path is unverified.

## Property Map

The map comes from read-only probes of an FP10 (`dreame.airp.u2513`, firmware 2062) and app cross-checks on firmware `1.9.3_2072`.

| siid | piid | Property | Values | Status |
|------|------|----------|--------|--------|
| 1 | 4 | Firmware Revision | string, e.g. "2062" | live-read |
| 1 | 5 | Serial Number | string | live-read |
| 2 | 1 | Power | 1=on, 2=standby | live-read |
| 2 | 3 | Mode | 0=Smart, 2=Sleep, 3=Customize, 4=Pet | **verified** — all four observed live |
| 2 | 4 | Fan Speed | 1–10 | **verified** — level 8 observed live |
| 3 | 2 | Humidity | % | matched the app on `1.9.3_2072` |
| 3 | 3 | Temperature | °C | matched the app on `1.9.3_2072` |
| 3 | 9 | TVOC | µg/m³ | matched the app on `1.9.3_2072` |
| 3 | 11 | Air Quality Level | numeric index | plausible — read 0 with clean air |
| 3 | 12 | PM2.5 | µg/m³ | **confirmed** — tracked the app across reads (8 → 10) |
| 3 | 13 | PM2.5 display string | e.g. "PM2.5-10" | live-read, not polled |
| 4 | 1 | Filter Life | 0–100% | live-read (98) |
| 4 | 2 | Filter Days Left | days | live-read (709 ≈ 2-year filter) |
| 4 | 3 | Filter Hours Used | hours | live-read |
| 4 | 5 | unknown | reads 99 | matches nothing in the app — not exposed |
| 4 | 6 | unknown | reads 89 | matches nothing in the app — not exposed |
| 6 | 1 | Timezone | string | live-read, not polled |
| 6 | 2 | App schedules | encoded string | live-read, not polled |
| 6 | 3 | Device Location | string | live-read |
| 6 | 5 | Child Lock | type unknown | read `""` — semantics unconfirmed |
| 6 | 6 | Light Brightness | 0=off, 1–100 | **verified read+write** — app presets 30/50/80 |
| 6 | 8 | Off Timer | hours | read 0 |
| 6 | 12 | Light Breathing | 0=steady, 1=breathing | **verified read+write** |
| 6 | 17 | Keypress Tone | 0=off, 1=on (default) | **verified read+write** |

Temperature, humidity, and TVOC were identified on firmware `1.9.3_2072`. Support for these three properties on older firmware remains unverified.

**Probe caveat:** the cloud returns value `0` (success code) for many properties that don't exist — siids 8–12 read `0` for every piid. A `0` in probe output does not prove a property is real; only non-trivial values and app cross-checks do.

**Key protocol note:** power control requires a toggle action (`siid=2, aiid=3`) — direct property writes to `siid=2, piid=1` time out. Everything else uses normal `set_properties`.

### Verifying the map on your FP10

The map was produced by sweeping siid 1–12 / piid 1–20 with read-only `get_properties` calls against the Dreame Cloud API (`POST /dreame-iot-com-{shard}/device/sendCommand` with `{"method": "get_properties", "params": [{"did": ..., "siid": s, "piid": p}]}`) and cross-checking values against the Dreamehome app. If your FP10 behaves differently — or you identify the self-cleaning roller / dust collection properties — please [open an issue](https://github.com/rchen14b/ha-dreame-fp10/issues) so the integration can be updated for everyone.

## Troubleshooting

- **Connection timeouts / `TLS handshake timed out`?** The Dreame API runs on non-standard port **13267**, and the path to the US endpoint (`us.iot.dreame.tech`, Alibaba Cloud) is known to suffer transient packet loss that can push TLS handshakes past 10 seconds. Both the integration and the probe script use generous timeouts and retry transport failures automatically — but if it persists: retry in a minute, check that your firewall/ISP isn't blocking outbound port 13267, or try from another network (e.g. phone hotspot) to compare.
- **Login fails?** Verify your credentials work in the Dreamehome app. The integration uses the same login. Note: the server requires the `Dreame-Rlc` header on all regions (already handled here; older Dreame integrations only sent it for CN and got "invalid credentials" elsewhere).
- **Device unavailable?** Make sure the purifier is powered on (not in deep standby). Check that it shows online in the Dreamehome app.
- **Commands not working?** Check HA logs under Developer Tools → Logs, search for `dreame_fp10`. Your FP10 may use different property ids than the mapped ones — see the [Property Map](#property-map) notes and open an issue.
- **Environmental state not updating?** Enable debug logging and compare the returned properties with the values written to Home Assistant.

### Environmental sensor diagnostics

Add these lines to `configuration.yaml` and restart Home Assistant. If you already configure `logger`, merge the namespace into its existing `logs` map.

```yaml
logger:
  logs:
    custom_components.dreame_fp10: debug
```

1. Keep the FP10 online and record its firmware and server region. In Home Assistant, open **Developer Tools → States** and find the PM2.5 and TVOC sensors.
2. Observe several completed polls. When the FP10 display or Dreamehome reading changes naturally, record the time and both readings. Compare with property `(3, 12)` for PM2.5 and `(3, 9)` for TVOC in the debug log and with their Home Assistant states.
3. If a batch omits or rejects a property, expect that sensor to become unavailable and any other successfully retrieved sensors to keep reporting. Check that the missing sensor recovers when its next valid result arrives. On a test setup, briefly disconnecting and reconnecting the purifier can exercise complete failure and recovery.
4. To check a manual refresh, run `homeassistant.update_entity` for one FP10 sensor in **Developer Tools → Actions**. The action requests a shared cloud poll and follows Home Assistant's refresh debouncing.

The logs show whether the poll requested, received, or skipped each property. If the cloud repeatedly returns the same value and Home Assistant publishes it while the device display changes, the discrepancy is upstream of the integration's Home Assistant state write. Disable debug logging after collecting a representative sample.

## Credits

- Cloud API groundwork by [@CodyJon](https://github.com/CodyJon/dreame-ap10-integration) — see LICENSE.

## Updating

Releases are published as GitHub releases with semver tags. When installed through HACS, new releases appear automatically in Home Assistant under **Settings → Updates** — click **Update**, then restart HA.

## Contributing

Issues, feature requests, and PRs welcome — especially property-map observations from real FP10 units.

With Home Assistant installed in a Python environment, run the mocked polling tests from the repository root with `python -m unittest discover -s tests -v`. The tests use no Dreame account or cloud connection.

## License

MIT License
