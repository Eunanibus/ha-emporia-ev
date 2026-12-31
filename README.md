# Emporia EV Charger: Home Assistant Integration

[![Buy me a coffee](https://img.shields.io/badge/Buy%20me%20a%20coffee-%245-FFDD00?style=flat-square&logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/eunanibus)

A custom integration that brings your Emporia Level 2 EV charger into
Home Assistant: start and stop charging, set the charge rate, monitor power
draw and status, and wire everything into your automations.

> **Cloud-only.** The Emporia charger has no local API. This integration
> connects to `api.emporiaenergy.com` using the same AWS Cognito credentials
> as the official app. A working internet connection is required.

![Emporia EV Charger device page in Home Assistant: Controls (Charging), Sensors (Energy, Plugged in, Power, Status), Charge rate slider, and Activity feed](docs/images/device-page.png)

## Contents

- [Requirements](#requirements)
- [Installation](#-installation)
- [Features](#features)
- [Configuration](#configuration)
- [Entities](#entities)
- [Options](#options)
- [Energy Dashboard](#energy-dashboard)
- [Community EV-Charger Card](#community-ev-charger-card)
- [Reauthorisation](#reauthorisation)
- [Multiple accounts](#multiple-accounts)
- [Troubleshooting](#troubleshooting)
- [Links](#links)

## Requirements

- Home Assistant 2024.8 or later
- An Emporia Energy account with at least one EV charger linked

<!-- ha-marketplace:exclude-start -->

## 📦 Installation

[![Open your Home Assistant instance and open a repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=Eunanibus&repository=ha-emporia-ev&category=integration)

The [Marketplace](https://www.home-assistant.io/integrations/marketplace/) is built into Home Assistant 2026.11 and later, so there is nothing to install first.

1. Click the button above, or open **Settings → Marketplace** and search for
   **Emporia EV Charger**.
2. Select **Install**, check the version shown, then select **Install** again.
3. The setup opens when the install finishes. Continue with
   [Configuration](#configuration).

### Home Assistant 2026.10 or older

These versions have no Marketplace, so the integration installs through
[HACS](https://hacs.xyz/) instead.

1. Open
   [this repository in HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=Eunanibus&repository=ha-emporia-ev&category=integration),
   or search HACS for **Emporia EV Charger**.
2. Click **Download**.
3. **Restart Home Assistant.**
4. Add the integration via **Settings → Devices & Services → Add Integration**
   (see [Configuration](#configuration)).

<!-- ha-marketplace:exclude-end -->

## Features

- 🔌 **One login → all chargers** auto-discovered, each as its own device
- 🎛️ **Charging switch:** start/stop, optimistic (responds instantly)
- 🎚️ **Charge-rate slider:** amperage, min/max read from the charger
- 📊 **Power / Energy / Status** sensors + a **Plugged-in** binary sensor
- 🚗 **Vehicle battery** sensor when a vehicle is linked in the Emporia app
- 🔁 **Adaptive polling:** faster while charging, relaxes when idle (configurable)
- 🔑 **Sign in three ways:** email and password, Sign in with Google, or Sign in with Apple
- 🔐 **Reauth-in-place** on token expiry; refresh token persisted across restarts
- ⚡ **Async throughout:** one batched cloud call per poll cycle, with retry on transient blips

## Configuration

The Marketplace opens the setup as soon as the install finishes.
To start it yourself, go to **Settings → Devices & Services → Add Integration**
and search for **Emporia EV Charger**.

You are asked how you sign in to Emporia. Pick the same method you use in the
Emporia app:

| Method                  | What happens                                            |
| ----------------------- | ------------------------------------------------------- |
| **Email and password**  | Enter your Emporia email and password in Home Assistant |
| **Sign in with Apple**  | Emporia's own sign-in page opens in your browser        |
| **Sign in with Google** | Emporia's own sign-in page opens in your browser        |

Once authenticated, a device is created for each EV charger on the account and
all entities are registered immediately.

### Email and password

| Field        | Description                   |
| ------------ | ----------------------------- |
| **Email**    | Your Emporia account email    |
| **Password** | Your Emporia account password |

The integration authenticates via AWS Cognito (same credentials as the Emporia
app). Tokens are refreshed automatically; you should rarely need to sign in
again.

### Google and Apple sign-in

An Emporia account created with "Continue with Google" or "Continue with Apple"
has no password, so it cannot be signed in with the form above.
Choose the matching button on the first screen instead.

Home Assistant hands you to Emporia's own sign-in page, you authenticate with
Google or Apple as usual, and the browser returns you to Home Assistant.
Your Google or Apple password is never seen by this integration or by Home
Assistant.

This route needs
[My Home Assistant](https://my.home-assistant.io/) set up in the browser you
sign in with, because Emporia returns you through
`https://my.home-assistant.io/redirect/oauth`.
That is the one return address Emporia has registered for Home Assistant, and
it is the same mechanism every cloud integration in Home Assistant uses.
If you have not used My Home Assistant in that browser before, it asks once for
your instance address and remembers it.

Google and Apple accounts store no password, so they cannot re-authenticate
silently the way an email-and-password account does.
Expect to repeat the browser step roughly monthly. See
[Reauthorisation](#reauthorisation).

Apple sign-in is implemented but has not been tested against a real
Apple-linked Emporia account, because no such account was available. The
Emporia side is confirmed to reach Apple. If you use it, please report what
happens in
[issue #2](https://github.com/Eunanibus/ha-emporia-ev/issues/2).

## Entities

Each charger creates the following entities. Entity IDs are composed from the
device name, e.g. a charger named **Garage** produces `switch.garage_charging`.
All entity names are device-relative (`has_entity_name = True`).

| Platform        | Entity                   | Example entity ID                  | Description                                                                                                                                                                                                                 |
| --------------- | ------------------------ | ---------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `switch`        | **Charging**             | `switch.<name>_charging`           | Enable or disable charging. Uses optimistic state: the UI updates immediately and reconciles with the next cloud poll.                                                                                                      |
| `number`        | **Charge rate**          | `number.<name>_charge_rate`        | Amperage slider. Min/max are read from the charger (fallback: 6-48 A). Shown in the Configuration category.                                                                                                                 |
| `sensor`        | **Power**                | `sensor.<name>_power`              | Charging power in **W**. This is the primary energy-monitoring signal. Derived from the Emporia 1-minute energy bucket (kWh x 60 x 1 000), so it is an _average_ over the last ~1 minute, not a true instantaneous reading. |
| `sensor`        | **Energy (last minute)** | `sensor.<name>_energy_last_minute` | kWh consumed in the most recent 1-minute window. Resets each minute. Not a lifetime total and not suitable as a direct Energy-dashboard source. Useful for at-a-glance display and automations.                             |
| `sensor`        | **Status**               | `sensor.<name>_status`             | Enum: `charging` / `plugged_in_idle` / `not_plugged_in` / `error`.                                                                                                                                                          |
| `binary_sensor` | **Plugged in**           | `binary_sensor.<name>_plugged_in`  | `on` when a vehicle is connected to the charger.                                                                                                                                                                            |
| `sensor`        | **Vehicle battery**      | `sensor.<name>_vehicle_battery`    | State-of-charge percentage of the linked vehicle. Only present when a vehicle is associated with the charger in the Emporia app.                                                                                            |

## Options

After setup, click **Configure** on the integration card to adjust polling and
default behaviour.

![Emporia EV Charger options dialog: adaptive polling toggle, idle and charging poll intervals, and default charge rate](docs/images/options.png)

| Option                     | Default | Description                                                                                                                                                     |
| -------------------------- | ------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Idle poll interval**     | 30 s    | How often to poll when not charging.                                                                                                                            |
| **Charging poll interval** | 15 s    | How often to poll while a session is active (faster refresh for live power data).                                                                               |
| **Adaptive polling**       | Enabled | Automatically switches between the two intervals based on charging state, with hysteresis to avoid rapid toggling. Disable to always poll at the idle interval. |
| **Default charge rate**    | 32 A    | The amperage applied when the Charging switch is turned on and no prior rate is known.                                                                          |

## Energy Dashboard

### Why you cannot add an Emporia sensor directly

The Emporia cloud API exposes _per-bucket energy_ (kWh in the last 1-minute
window) rather than a running lifetime meter. Because the
**Energy (last minute)** sensor resets each minute it does not have
`state_class: total_increasing`, which is what the Energy dashboard requires
in order to record a cumulative total. Attempting to add it as a dashboard
source will not work correctly.

### Option 1: Riemann-sum integral helper (recommended)

Create a helper that integrates the **Power** sensor over time to produce a
proper cumulative kWh counter:

1. Go to **Settings → Devices & Services → Helpers → Create Helper**.
2. Choose **Integration: Riemann sum integral**.
3. Configure:

   | Field                  | Value                         |
   | ---------------------- | ----------------------------- |
   | **Name**               | e.g. `Garage EV energy total` |
   | **Input sensor**       | `sensor.<name>_power`         |
   | **Integration method** | Trapezoidal or Left           |
   | **Metric prefix**      | k (produces kWh)              |
   | **Time unit**          | Hours                         |

4. The resulting sensor has `state_class: total_increasing` and can be added to
   **Settings → Energy → Individual devices** as an energy source.

### Option 2: Utility meter helper (billing cycles)

Add a [`utility_meter`](https://www.home-assistant.io/integrations/utility_meter/)
helper on top of the Riemann-sum sensor to reset at the start of each billing
cycle and track monthly totals.

### Why Power rather than Energy (last minute)?

The Power sensor is updated on every coordinator poll (every 15-30 seconds)
and the Riemann integration accumulates those readings over time into a
reliable kWh figure. The Energy (last minute) value is a raw per-bucket
reading that would be double-counted or miscounted if used directly as a
cumulative source.

## Community EV-Charger Card

The
[Lovelace EV Charger card](https://github.com/tmjo/charger-card)
(available in the Marketplace) provides a purpose-built UI for EV chargers. Map its slots
to the real entity IDs:

```yaml
type: custom:charger-card
entity: switch.<name>_charging
customCardTheme: theme_custom
details:
  collapsibles: []
  info:
    - type: attribute
      attribute: ""
  stats:
    default:
      - entity_id: sensor.<name>_power
        unit: W
        subtitle: Power
      - entity_id: sensor.<name>_status
        subtitle: Status
      - entity_id: number.<name>_charge_rate
        unit: A
        subtitle: Charge rate
    charging:
      - entity_id: sensor.<name>_power
        unit: W
        subtitle: Power
      - entity_id: binary_sensor.<name>_plugged_in
        subtitle: Plugged in
toolbar:
  default:
    - service: switch.turn_on
      service_data:
        entity_id: switch.<name>_charging
      label: Start
      icon: mdi:play
    - service: switch.turn_off
      service_data:
        entity_id: switch.<name>_charging
      label: Stop
      icon: mdi:stop
```

> **No lifetime energy entity.** If the card has a dedicated kWh/energy slot,
> point it at the Riemann-sum helper you created (see
> [Energy Dashboard](#energy-dashboard)), not at `sensor.<name>_energy_last_minute`.

## Reauthorisation

A hub added with an email and password re-authenticates silently when its refresh token expires.
The integration performs a full login using the stored credentials and continues without any prompt.
A reauth notification appears only if the stored password stops working, for example because it was changed in the Emporia app.
In that case Home Assistant asks for the updated password: one field, no browser needed.

A hub added with Google or Apple sign-in cannot do that, because no password is
stored to log in with.
When its refresh token expires, Home Assistant raises a reauthentication
notification and you repeat the browser step.
Emporia's refresh tokens last 30 days by default, so expect this roughly
monthly. The exact lifetime is configured on Emporia's side and cannot be read
from outside.

The config entry and all associated entities are preserved through reauthorisation; no re-setup is required.

## Multiple accounts

Each Emporia account is a separate config entry. You can add the integration
more than once with different credentials and all chargers from all accounts
will appear as separate devices in Home Assistant.

## Troubleshooting

### "Invalid email or password" with credentials that work in the Emporia app

Check how the Emporia account was created.
An account made with "Continue with Google" or "Continue with Apple" has no
password at all, and Emporia's sign-in service answers a login attempt against
it with the same "incorrect password" response it gives for a genuinely wrong
password, so the error is misleading rather than wrong.
Go back and choose "Sign in with Google" or "Sign in with Apple" instead. See
[Google and Apple sign-in](#google-and-apple-sign-in).

### "Invalid state. Is My Home Assistant configured to go to the right instance?"

This appears after a Google or Apple sign-in when Home Assistant cannot match
the returning browser to the sign-in it started.

The usual cause is a Home Assistant restart part way through signing in: the
value used to match the two halves is generated fresh on each start, so a
restart invalidates a sign-in already in progress. Start again and it works.

Otherwise, check that My Home Assistant points at this instance: open
[my.home-assistant.io](https://my.home-assistant.io/) in the same browser and
confirm the instance address it has stored.

### Setup succeeded but no entities appeared

The log will say, with your account number:

```text
Emporia account 459737 reports no EV chargers; no entities will be created
```

That means the sign-in worked and the account genuinely has no charger on it.
The usual cause is signing in with a different Emporia account from the one the
charger is registered to, which is easy to do with Google or Apple sign-in
because the browser may already be signed in to another account.

Check which account you landed on: the config entry is titled
`Emporia (<account number>)`. If it is the wrong one, delete the entry, sign out
of the wrong account at
[auth.emporiaenergy.com](https://auth.emporiaenergy.com/logout) or use a private
window, and add the integration again.

### Entities are unavailable / coordinator fails

Check that `api.emporiaenergy.com` is reachable from your HA host. The
integration will log the underlying error at `WARNING` level; enable debug
logging for more detail:

```yaml
# configuration.yaml
logger:
  default: warning
  logs:
    custom_components.emporia_ev: debug
```

### Power reads 0 W / Energy (last minute) reads 0 kWh when charging

The Emporia API returns a 1-minute energy bucket. At the start of a session
the first bucket may be zero or very small. Values typically stabilise within
one or two poll cycles.

### Vehicle battery sensor is missing

The `sensor.<name>_vehicle_battery` entity is only created when a vehicle is
linked to the charger in the Emporia mobile app. Link the vehicle there and
restart Home Assistant (or reload the integration) to create the entity.

### Status sensor shows "error"

This indicates the integration received a status string from the API that is
not in the known set (`charging`, `plugged_in_idle`, `not_plugged_in`). File
an issue on GitHub with the raw status value from the integration diagnostics.

## Links

|     |                                                                                    |
| --- | ---------------------------------------------------------------------------------- |
| 📂  | **Repo:** <https://github.com/Eunanibus/ha-emporia-ev>                             |
| 🐛  | **Issues / feature requests:** <https://github.com/Eunanibus/ha-emporia-ev/issues> |
| 📦  | **Latest release:** <https://github.com/Eunanibus/ha-emporia-ev/releases/latest>   |
| ☕  | **Buy me a coffee:** <https://buymeacoffee.com/eunanibus>                          |

Pull requests welcome.

If this integration saved you some time, a $5 coffee is a lovely way to say
thanks (entirely optional, and the integration stays free either way).
[☕ Buy me a coffee](https://buymeacoffee.com/eunanibus)

_Integration maintained by [Eunanibus](https://github.com/Eunanibus). Not
affiliated with Emporia Energy._
