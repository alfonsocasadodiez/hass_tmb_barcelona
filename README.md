<p align="center">
  <img src="custom_components/tmb_barcelona/brand/logo.svg" alt="TMB" width="140">
</p>

<h1 align="center">TMB Barcelona for Home Assistant</h1>

<p align="center">
  <a href="https://hacs.xyz/docs/faq/custom_repositories/"><img src="https://img.shields.io/badge/HACS-custom-41BDF5" alt="HACS custom repository"></a>
  <img src="https://img.shields.io/badge/Home%20Assistant-2024.12%2B-18BCF2" alt="Home Assistant 2024.12+">
  <img src="https://img.shields.io/badge/version-1.3.0-E30613" alt="Version 1.3.0">
</p>

Live bus and metro arrivals from TMB in Home Assistant. You get a sensor for each line at the stops you care about. It also includes a timetable card and a map card to show them on a dashboard.

![Timetable and map cards for stops around Plaça de Catalunya](docs/images/dashboard.jpg)

## Features

- Any TMB bus stop or metro station, as many as you want.
- Stops are picked on a map during setup, with each line's direction shown so you get the right side of the street.
- One sensor per line with the minutes to the next arrival, plus the following ones, the line colour and an estimate of where each bus is.
- Two dashboard cards that come with the integration: a timetable with live countdowns (which you can split into groups like "Home → Work" and "Work → Home"), and a map with the routes and the buses on their way.
- If TMB's API goes down for a bit, the sensors keep showing the last known times for up to 5 minutes instead of going unavailable.
- Everything is set up from the UI.

## Before you start

You need Home Assistant 2024.12 or newer and a free TMB developer account. Sign up at [developer.tmb.cat](https://developer.tmb.cat), create an app and keep its app ID and app key handy. You only enter them once.

## Installation

**HACS:** go to ⋮ → Custom repositories and add `https://github.com/alfonsocasadodiez/hass_tmb_barcelona` as an Integration. Then search for TMB Barcelona, download it and restart Home Assistant.

**Manual:** copy `custom_components/tmb_barcelona/` into your `/config/custom_components/` folder and restart Home Assistant.

## Adding stops

Go to Settings → Devices & services → Add integration → TMB Barcelona. The first time it asks for your app ID and key. After that you can find the stop in two ways:

- **On a map.** Pick bus or metro, search for an address (or drag the marker) and set how far to look. You'll get a list of the stops nearby with their lines and where each one goes.
- **By code.** Bus stop codes are on the stop's sign, in the TMB app and on [tmb.cat](https://www.tmb.cat). Each side of the street has a different code. Metro codes are per line, so Espanya is 122 on L1 and 321 on L3.

| Search around an address | Pick the stop |
| :---: | :---: |
| ![The map step: an address search and a circle around Plaça de Catalunya](docs/images/setup-map.jpg) | ![The pick step: stops near Plaça de Catalunya, each with its lines and destinations](docs/images/setup-pick.jpg) |

Then give the stop a short name and choose the lines you want. Leave the list empty to get all of them, night buses included. The name ends up in the sensor names, so a stop called Home gives you `sensor.home_h12`.

You can change the name or the lines later from the stop's Configure button.

## Sensors

Each stop shows up as a device with one sensor per bus line. Metro stations get one per line and direction, like `sensor.catalunya_l3_trinitat_nova`.

The state is the minutes until the next arrival. When nothing is coming (night buses during the day, or lines that only run at certain hours), it shows `unknown` and `status` is `no_service`. Each stop is polled once a minute.

| Attribute | What it has |
| --- | --- |
| `line`, `transport_mode` | The line (`H12`, `V15`, `L3`) and `bus` or `metro`. |
| `status` | `ok`, or `no_service` when nothing is coming. |
| `next` | Minutes to the arrival after the next one. |
| `arrivals`, `arrival_times` | All upcoming arrivals, in minutes and as timestamps. |
| `next_arrival` | Timestamp of the next arrival. |
| `line_color` | The line's official colour. AMB lines, like the N night buses, don't have one. |
| `stale` | `true` when TMB isn't answering and you're seeing the last known times. |
| `stop_name`, `stop` / `station` | The stop's name and code. |
| `destination` (bus), `direction` (metro) | Where the next bus or train is headed. |
| `ramp_status` (bus) | Shows up when the bus's ramp isn't working. |
| `station_status` (metro) | The line's status at the station, as TMB reports it. |
| `vehicles` (bus) | Each upcoming bus with its estimated position and distance to the stop. |

### Example: time to leave

A notification on weekday mornings when the bus is less than 6 minutes away:

```yaml
automation:
  - alias: "Time to leave for the H12"
    triggers:
      - trigger: numeric_state
        entity_id: sensor.home_h12
        below: 6
    conditions:
      - condition: time
        after: "07:30:00"
        before: "09:30:00"
        weekday: [mon, tue, wed, thu, fri]
    actions:
      - action: notify.mobile_app_phone
        data:
          message: "H12 in {{ states('sensor.home_h12') }} min, then {{ state_attr('sensor.home_h12', 'next') }} min."
```

## Dashboard cards

The cards are bundled with the integration, so there's nothing extra to install or add as a resource. Edit a dashboard, click Add card and search for "TMB". Both cards have a visual editor.

**TMB Timetable** lists the next departures. Groups are handy for keeping each direction of a commute separate:

```yaml
type: custom:tmb-timetable-card
title: Commute
groups:
  - title: Home → Work
    entities:
      - sensor.home_h12
      - sensor.home_v15
  - title: Work → Home
    entities:
      - sensor.work_h12
      - sensor.work_v15
```

**TMB Map** draws each bus line in its own colour, with arrows for the direction and the part up to your stop in bold. Buses heading your way show up as markers that move toward the stop. It uses the same map style as Home Assistant's own map, in light and dark, and can show your zones too.

```yaml
type: custom:tmb-map-card
title: Buses on the way
entities:
  - sensor.home_h12
  - sensor.home_v15
show_zones: true
```

![The map card: lines 7, 67, D50 and V15 across Barcelona, with buses heading to Plaça de Catalunya](docs/images/map.jpg)

> TMB doesn't publish GPS positions, only arrival times, so bus positions on the map are a guess. Each bus is placed where it would be at about 12 km/h, counting back from your stop. AMB lines (like the N night buses) have no route data, so they aren't drawn.

All the card options are in [docs/cards.md](docs/cards.md).

## Troubleshooting

- **"TMB rejected this App ID / App Key"**: double-check them at [developer.tmb.cat](https://developer.tmb.cat). If TMB starts rejecting them later, Home Assistant will ask you to enter them again.
- **A line shows `unknown`**: it's just not running right now. Night buses and some daytime lines only run at certain hours.
- **"Custom element doesn't exist: tmb-timetable-card"**: restart Home Assistant after installing or updating, then reload the page without the cache. If you added an older version of the card as a resource, remove it (Settings → Dashboards → ⋮ → Resources).
- **The map has buses but no streets**: something is blocking `tiles.versatiles.org` (usually an ad blocker), or WebGL is off in the browser.
- **Something else**: enable debug logging (Settings → Devices & services → TMB Barcelona → ⋮ → Enable debug logging) and [open an issue](https://github.com/alfonsocasadodiez/hass_tmb_barcelona/issues) with the log.

## Development

```sh
python3 -m pytest -q tests        # tests against recorded TMB responses
./scripts/render_brand.sh         # regenerate the brand PNGs from logo.svg (macOS)
```

The integration lives in `custom_components/tmb_barcelona/`. The logo source is `brand/logo.svg`, and the PNGs next to it are what Home Assistant shows on the Integrations page. `frontend/tmb-timetable-card.js` is the built bundle of both cards; their source is kept separately.

## Credits

Data comes from the [TMB](https://www.tmb.cat) iBus, iMetro and Transit APIs. The map uses [MapLibre GL](https://maplibre.org) and [VersaTiles](https://versatiles.org) tiles built from [OpenStreetMap](https://www.openstreetmap.org/copyright) data. The cards started from Mattias Sjödin's [Trafiklab Timetable Card](https://github.com/MrSjodin/HomeAssistant_Trafiklab_Timetable_Card) and are licensed under [CC BY-NC 4.0](custom_components/tmb_barcelona/frontend/LICENSE). The open-source packages built into them are listed with their licences in [THIRD_PARTY_LICENSES.txt](custom_components/tmb_barcelona/frontend/THIRD_PARTY_LICENSES.txt).

This isn't an official TMB project and isn't affiliated with Transports Metropolitans de Barcelona. The TMB name and logo belong to them.
