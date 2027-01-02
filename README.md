# Hoymiles Cloud Integration for Home Assistant

This custom integration for Home Assistant allows you to monitor and control your Hoymiles solar inverter system through the Hoymiles Cloud API.

## Release candidate 1.5.0rc5

This prerelease adds optional local readings for HYT hybrid inverters with a
compatible DTS Wi-Fi stick. Select version `1.5.0rc5` in HACS with prereleases
enabled, then restart Home Assistant. See [Local HYT readings](#local-hyt-readings)
for setup and supported measurements.

This candidate keeps the last verified microinverter inventory when a cloud
request is refused, and explains when Home Assistant must load the integration
before a Wi-Fi connection can be set up.

Battery Charging uses the same fresh local battery power as the power and flow
direction sensors. It falls back to cloud data once the local value expires.

[1.5.0rc5](docs/release-1.5.0rc5.md) also stops automatic login at the first
success and reports a normalized error category per attempted profile.

## Bugfix candidate 1.4.1rc3

[1.4.1rc3](docs/release-1.4.1rc3.md) includes the RC2 login and battery
confirmation fixes. Setup and reauthentication mask the password and require
re-entry after a failed attempt. Stable remains 1.4.0.

### Battery and relay controls in this candidate

- Changing to a battery mode requires live writable settings for that mode.
  If they are missing, configure it in the Hoymiles app and refresh the
  integration. Off-Grid accepts its documented empty settings block.
- Turning off Relay Automation saves the active configuration in Home Assistant
  for this account and station before disabling it. Turning it on restores the
  saved configuration only if the disabled settings still match. If the switch
  was already off when you installed this version or you edited it externally,
  enable and configure the automation in Hoymiles first.

## Stable release 1.4.0

[1.4.0](docs/release-1.4.0.md) includes the RC6 reliability, telemetry and privacy
fixes. It also addresses the initial HACS dependency review: Home Assistant supplies `aiohttp`, so
it is no longer listed as an integration dependency. HACS default-store inclusion
is still pending; use the custom-repository installation instructions below.

Battery controls retain their cache during transient settings-read failures;
explicit permission denial still removes controls. Temporary login connection
failures are retried without requesting new credentials. Modern Home Assistant
uses account-scoped device-parent links.

Device-addressed module power, voltage and current are available where the cloud
provides them. Grid energy counters now prefer explicit import/export fields.
**Upgrading may cause a one-time change in Energy-dashboard statistics** because
existing entity IDs use corrected counter sources. History is not rewritten;
compare and repair affected statistics if necessary.

### Optional experimental fast power updates

Enable **Enable fast cloud power updates (experimental)** in integration options.
It remains **off by default**, including in this stable release. Station and
microinverter power use the cloud burst stream where available; cadence depends
on the server, firmware and network. Voltage/current and other measurements keep
their ordinary sources (module charts are cached for 240 seconds).

Disabling the option reloads the integration and stops burst requests. Missing or
stale measurements stay unavailable. Cloud grid measurements and legacy PV-channel
to device-port mapping remain incomplete for some installations. See the release
notes for known limitations and validation scope.

## Features

- **Data Monitoring:**
  - Solar PV power generation
  - Battery power (signed: positive = discharging, negative = charging)
  - Battery state of charge
  - Grid power import/export
  - Load power consumption
  - Daily and total energy generation
  - Dynamic PV channel discovery based on the indicators returned by the account
  - Per-channel PV voltage/current/power values via the module-data endpoint when the indicators feed only returns placeholders
  - Reported inverter count and battery settings access diagnostics

- **Control Functions:**
  - Set battery operation mode when the account exposes writable battery settings
  - Configure battery reserve state of charge for the modes returned by the account
  - Peak Shaving Mode specific settings (`max_soc`, `meter_power`) when supported
  - Force Charge and Force Discharge modes, including their `max_power` limit, on stations whose account exposes them
  - Home Assistant-native draft editors for Economy and Time of Use schedules using built-in selects, text fields, numbers, buttons, and summary sensors
  - Advanced battery mode payload updates through Home Assistant services for Economy and Time of Use schedules

## Breaking change in 1.2.0: battery power sign convention

The Hoymiles API always reports `bms_power` as a positive magnitude, so the
`battery_power` sensor previously read positive while charging *and* while
discharging, and the `battery_charging` binary sensor was stuck on. Since
version 1.2.0 the sign and the flow direction are taken from the `flows` array
of the live indicators payload:

- **positive `battery_power` = discharging** (battery feeds the house/grid)
- **negative `battery_power` = charging** (battery is the flow target)
- `battery_flow_direction` and `battery_charging` follow the same source and
  report `unknown` while the battery is idle (no battery entry in `flows`)

**Upgrading:** existing installs will see `battery_power` flip sign while
charging. Dashboards, templates, automations and long-term statistics that were
written against the old always-positive value need to be reviewed, and existing
statistics for that entity mix both conventions. Accounts whose firmware does
not return a `flows` array keep the previous behaviour.

## Development Status

This integration focuses on safe production use:
- Read-only telemetry should still work even if the account cannot access battery settings
- Controls are only exposed when the Hoymiles account returns writable settings data
- Battery setting reads and writes now follow the observed async Hoymiles `read/write -> job id -> status poll` flow
- Station discovery supports accounts with more than one page of stations
- Authentication now preserves more specific Hoymiles failure reasons instead of flattening them into a generic login error

Not all available Hoymiles API fields are exposed as entities yet, but unsupported or permission-denied controls should now stay out of Home Assistant instead of showing misleading defaults.

## Installation

### HACS (Recommended)

Until this repository is part of the HACS default list, add it as a custom repository:

1. Make sure you have [HACS](https://hacs.xyz/) installed
2. Go to HACS → Integrations → Plus Icon → "Add Custom Repository"
3. Enter the URL: `https://github.com/Philra94/homeassistant-hoymiles-cloud`
4. Select category: "Integration"
5. Click "Add"
6. Find and install "Hoymiles Cloud"
7. Restart Home Assistant

> **Note:** several forks of this repository exist. Make sure the URL above is the one
> you add, otherwise you may end up on an older or diverged copy.

### Manual Installation

1. Download this repository
2. Copy the `custom_components/hoymiles_cloud` directory to your Home Assistant `custom_components` directory
3. Restart Home Assistant

## Configuration

1. Go to Home Assistant → Settings → Devices & Services → Add Integration
2. Search for "Hoymiles Cloud"
3. Enter your Hoymiles Cloud login credentials
4. Click "Submit"

The integration currently auto-tries multiple authentication strategies:
- browser-compatible v3 login
- an `S-Miles Installer` v3 retry with app-version metadata
- an `S-Miles Home` v3 retry with app-version metadata
- legacy v0 login fallback

If Hoymiles rejects an account with a more specific message, the config flow should now surface that reason instead of only showing a generic authentication failure.

### Local HYT readings

1. In Home Assistant, open **Settings → Devices & services → Hoymiles Cloud →
   Configure** and enable **Set up, change, or remove local HYT readings**. For a
   new installation, select **Set up local HYT readings** after signing in.
2. Select your station. Leave the address blank to search the local IPv4 network,
   or enter the DTS IP address or local hostname. Home Assistant must be able to
   reach the stick on TCP port `10081`. If Home Assistant runs on a different
   subnet or inside a bridged container, enter the address manually.
3. Keep the 120-second default to start. The stick refreshes its measurements
   independently of Home Assistant. Shorter polling intervals may interfere
   with cloud uploads on some firmware versions.

The integration verifies the inverter serial against the selected cloud
station. This candidate supports stations with one HYT inverter and no
microinverters. It was tested with a DTS-WIFI-G1 (firmware V02.00.15) and a
HYT-12.0HV-EUG1. The connection uses the Hoymiles local TCP protocol on port
`10081`.

Fresh Wi-Fi readings take precedence for PV, battery, grid and household power,
battery state of charge, per-string PV and supported grid phase metrics. When
a local value expires or is missing, its existing entity uses the available
cloud reading. Device-dependent Wi-Fi sensors include battery health, voltage,
temperature limits, charge and discharge energy, current battery mode and
reserve, inverter frequency, reactive power and EPS voltages.

The cloud account is still used for setup, history, energy statistics and
controls. To turn off Wi-Fi readings, open the same setup options and select
**Remove Wi-Fi connection for this station**.

## Usage

After configuration, the integration will create:

- A device for each Hoymiles station with sensors for power, energy, and battery levels
- Controls for battery mode and reserve capacity settings only when the account exposes writable battery settings
- A schedule editor surface for Economy (`mode: 2`) and Time of Use (`mode: 8`) when those modes are present in the live Hoymiles payload

The integration creates PV input sensors from the indicator keys returned by the API. If a system has more than two PV inputs and Hoymiles exposes them in the indicators payload, matching Home Assistant sensors will be created automatically.

The sensors will update every minute by default, but this can be changed in the integration options.

Inventory and battery/relay settings are refreshed less frequently (normally
every five minutes); a successful control write invalidates the settings cache.
The live stream is polled at the configured integration interval. Cloud data can still be older than the polling
interval. No existing historical statistics are rewritten.

Live burst support currently validates the observed EU host (`eurt.hoymiles.com`).
Other regions may retain aggregate telemetry while the charger sensor remains
unavailable. Multi-microinverter channel-to-port mappings and per-device
temperatures remain unsupported where the cloud payload has not been verified.

### Schedule editor

The integration now exposes a Home Assistant-native draft editor for the two schedule-bearing battery modes:

- `Schedule Editor Mode` chooses whether you are editing Economy or Time of Use
- Summary and count sensors show the live/draft schedule at a glance
- Validation and dirty-state sensors show whether the draft is safe to apply
- Built-in buttons load, apply, discard, add, and remove schedule rows

Time of Use draft entities expose:

- active period selector
- charge/discharge start and end times
- charge/discharge power
- charge and discharge SOC targets

Economy draft entities expose:

- active date window selector
- active weekday-group selector
- active duration-type selector
- start and end date fields (`MM-DD`)
- start and end time fields for the selected duration
- `in` and `out` numeric fields for the selected duration

### Advanced battery services

For structured battery settings and automation-friendly editor flows, the integration registers these services:

- `hoymiles_cloud.set_battery_mode`
- `hoymiles_cloud.set_battery_mode_settings`
- `hoymiles_cloud.load_schedule_draft`
- `hoymiles_cloud.apply_schedule_draft`
- `hoymiles_cloud.reset_schedule_draft`
- `hoymiles_cloud.add_schedule_entry`
- `hoymiles_cloud.remove_schedule_entry`

`set_battery_mode_settings` accepts a raw settings dictionary and merges it into the live Hoymiles mode payload by default. This is the recommended path for advanced Economy (`mode: 2`) and Time of Use (`mode: 8`) schedule updates because the backend expects the full mode payload to be preserved.

### Diagnostics

If devices or entities are missing, download the diagnostics from the integration entry
(**Settings → Devices & Services → Hoymiles Cloud → ⋮ → Download diagnostics**) and attach
them to your issue. The export lists every discovered device family — including
microinverters, which are fetched from a different endpoint than string/hybrid inverters —
the raw indicator/telemetry payloads behind the PV, grid and load entities, and a
`device_fetch_status` block showing whether each device endpoint returned an empty list or
was rejected by the account (e.g. `No Permission`). Serial numbers, addresses, coordinates
and account identifiers are redacted before the file is written.

## Notes

- The integration uses the modern Hoymiles v3 authentication flow with the observed browser-compatible hashing fallback.
- Some accounts appear to require a different Hoymiles client/account family. If Hoymiles responds with messages like `Can only login to the S-Miles Home.` or `Your app version is low. Please update to the latest version.`, the integration now exposes those outcomes more clearly in the config flow and logs while still keeping the user-facing setup flow simple.
- Some accounts expose live battery telemetry but deny access to battery settings. In that case the integration keeps the telemetry sensors and hides the unsupported controls.
- Economy and Time-of-Use schedules now have draft editor entities in Home Assistant, but the integration still writes the full structured Hoymiles payload on apply.
- Validation is intentionally conservative for schedule editing: time/date formats and basic numeric ranges are checked before writes, while ambiguous Hoymiles-specific semantics are kept internal.
- API endpoints and payload structures are based on observed Hoymiles Cloud behavior and may still vary by region, account role, and hardware family.
- On some hardware (observed: HF-800-1WB) the indicators endpoint returns placeholder values for per-channel PV data; the integration then falls back to the module-data chart endpoint (see `docs/hoymiles-module-data-api.md`) for single-microinverter stations. Those values are cached for a few minutes to match the cloud's own refresh rate, and drop to `0` once the inverter stops reporting for the day rather than repeating the last daylight reading.

## Contributing

Contributions are welcome! If you have recommendations, improvements, or additions to this repository, please feel free to:
- Open an issue with your suggestions
- Create a pull request with your changes
- Share your feedback on what could be improved

Please note that this code was developed with the assistance of AI, which may explain why some parts are not always the prettiest or most straightforward. Your help in improving and refining the codebase would be greatly appreciated.

## Troubleshooting

- Check Home Assistant logs for details about any errors
- Verify your Hoymiles Cloud credentials
- Automatic login stops at the first success. If all profiles fail, a version
  rejection may apply to just one of them. Check the profile and error category
  for each attempt in the integration logs.
- For #86, include the integration version, Home Assistant version, working
  official app and its version, and the affected profile categories. Keep
  account details, network traces and request or response bodies private.
- Ensure your Home Assistant instance has internet access to reach the Hoymiles Cloud API

### Auth test script

The script prompts for credentials. The explicit `--try-matrix` check tests
each profile even after success. The legacy `--dump-raw` option now shows only
the HTTP status and whether expected fields are present.

You can test live authentication outside Home Assistant without saving credentials in the repository:

```bash
python3 scripts/test_login_flow.py --try-matrix
```

Target a single profile:

```bash
python3 scripts/test_login_flow.py --auth-mode home_v3
```

Override the app version for installer/home testing:

```bash
python3 scripts/test_login_flow.py --auth-mode installer_v3 --app-version 3.7.1
```

## Support

For bugs or feature requests, please [open an issue on GitHub](https://github.com/Philra94/homeassistant-hoymiles-cloud/issues).

## Disclaimer

This integration is not affiliated with, endorsed by, or connected to Hoymiles Power Electronics Inc. This is a third-party integration developed for personal use.

### RC5 fixes for settings and microinverter telemetry

Transient battery/relay read failures retain the last successfully read settings;
explicit access denials still remove writable controls. Settings reads for a
station are serialized through completion of their cloud jobs.

For stations with multiple microinverters, missing PV total power can be recovered
from the module charts only when every device and port has a valid power sample.
These are DC measurements; station AC production is not substituted. Station-level
PV channel numbers remain ambiguous on these installations. An observed empty
PV/grid template during generation is reported as missing data rather than real
zero measurements. This does not supply grid voltage/current readings that the
cloud omits. Grid frequency also accepts the cloud's `grid_f` field.

Multi-microinverter stations also expose DC power, voltage and current per
identified inverter/port without enabling fast polling. Power entities retain the
same IDs when fast polling is enabled; fresh burst power takes precedence, while
an explicitly offline/stale burst does not resurrect chart power. Voltage and
current remain chart measurements. The chart refresh is cached for 240 seconds,
and failed reads do not borrow another device's values. These sensors do not
rename or remap existing station-level PV channels. No additional services or
write permissions are introduced.

### RC6 authentication recovery

Temporary login connection errors, timeouts and non-JSON responses are retried
instead of being treated as invalid credentials. Successful login profiles still
win; explicit credential rejection still requests correction. This adapts PR #81
into the 1.4 RC line and preserves the RC5 fixes. No new service or write permission
is introduced.
