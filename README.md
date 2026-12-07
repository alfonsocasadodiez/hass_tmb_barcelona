<p align="center">
  <img src="custom_components/tmb_barcelona/brand/logo.svg" alt="TMB" width="140">
</p>

<h1 align="center">TMB Barcelona for Home Assistant</h1>

<p align="center">
  <a href="https://hacs.xyz/docs/faq/custom_repositories/"><img src="https://img.shields.io/badge/HACS-custom-41BDF5" alt="HACS custom repository"></a>
  <img src="https://img.shields.io/badge/Home%20Assistant-2024.12%2B-18BCF2" alt="Home Assistant 2024.12+">
  <img src="https://img.shields.io/badge/version-1.5.0-E30613" alt="Version 1.5.0">
</p>

<p align="center">
  <a href="https://my.home-assistant.io/redirect/marketplace_repository/?owner=alfonsocasadodiez&repository=hass_tmb_barcelona&category=integration"><img src="https://my.home-assistant.io/badges/marketplace_repository.svg" alt="Open your Home Assistant and add this repository to the Marketplace."></a>
</p>

Live arrivals for public transport around Barcelona in Home Assistant: TMB buses and metro, AMB buses, FGC, Rodalies and TRAM. You get a sensor for each line at the stops you care about. It also includes a timetable card and a map card to show them on a dashboard.

![Timetable and map cards for stops around Plaça de Catalunya](docs/images/dashboard.jpg)

## Features

- Any stop or station on these networks, as many as you want:
  - **TMB** buses and metro (live from TMB's API).
  - **AMB** buses: the metropolitan lines, the N night buses and the Aerobús.
  - **FGC** trains, with the trains' GPS positions.
  - **Rodalies de Catalunya** (Renfe), with the trains' GPS positions.
  - **TRAM**: Trambaix and Trambesòs.
- Stops are picked on a map during setup, with each line's direction shown so you get the right side of the street.
- One sensor per line (per line and direction for metro, trains and trams) with the minutes to the next arrival, plus the following ones, the line colour and where each vehicle is.
- Two dashboard cards that come with the integration: a timetable with live countdowns (which you can split into groups like "Home → Work" and "Work → Home"), and a map with the routes and the buses on their way.
- If TMB's API goes down for a bit, the sensors keep showing the last known times for up to 5 minutes instead of going unavailable.
- Everything is set up from the UI.

## Before you start

You need Home Assistant 2024.12 or newer. For TMB buses and metro you also need a free TMB developer account: sign up at [developer.tmb.cat](https://developer.tmb.cat), create an app and keep its app ID and app key handy. You only enter them once. AMB, FGC, Rodalies and TRAM use open data and need no account.

## Installation

**Marketplace:** if your Home Assistant has the built-in Marketplace, click the button to open this repository there, then download it and restart Home Assistant.

[![Open your Home Assistant and add this repository to the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=alfonsocasadodiez&repository=hass_tmb_barcelona&category=integration)

**HACS:** go to ⋮ → Custom repositories and add `https://github.com/alfonsocasadodiez/hass_tmb_barcelona` as an Integration. Then search for TMB Barcelona, download it and restart Home Assistant.

**Manual:** copy `custom_components/tmb_barcelona/` into your `/config/custom_components/` folder and restart Home Assistant.

## Adding stops

Go to Settings → Devices & services → Add integration → TMB Barcelona. You can find the stop in two ways:

- **On a map.** Pick the network, search for an address (or drag the marker) and set how far to look. You'll get a map of the stops nearby with numbered pins, and a list with the same numbers showing each stop's lines and where they go.
- **By code.**
  - TMB buses: the code is on the stop's sign, in the TMB app and on [tmb.cat](https://www.tmb.cat). Each side of the street has a different code.
  - TMB metro: codes are per line, so Espanya is 122 on L1 and 321 on L3.
  - AMB: the stop code from the AMB app. Stops shared with TMB use the TMB code, so `1209` works for both.
  - FGC: the station's letters, like `PC` for Plaça Catalunya.
  - Rodalies: Renfe's station code, like `71801` for Barcelona-Sants.
  - TRAM: the stop number, like `172` for Francesc Macià.

The first time you add a TMB stop it asks for your app ID and key. The first time you use AMB, FGC, Rodalies or TRAM, it downloads that network's timetable, which can take up to a minute.

| Search around an address | Pick the stop |
| :---: | :---: |
| ![The map step: an address search and a circle around Plaça de Catalunya](docs/images/setup-map.jpg) | ![The pick step: stops near Plaça de Catalunya, each with its lines and destinations](docs/images/setup-pick.jpg) |

Then give the stop a short name and choose the lines you want. Leave the list empty to get all of them, night buses included. The name ends up in the sensor names, so a stop called Home gives you `sensor.home_h12`.

You can change the name or the lines later from the stop's Configure button.

## Sensors

Each stop shows up as a device with one sensor per bus line. Metro, train and tram stations get one per line and direction, like `sensor.catalunya_l3_trinitat_nova` or `sensor.catalunya_fgc_s1_terrassa_nacions_unides`.

The state is the minutes until the next arrival. When nothing is coming (night buses during the day, or lines that only run at certain hours), it shows `unknown` and `status` is `no_service`. Each stop is polled once a minute.

TMB times always come live from TMB. For the other networks, times come from the timetable and are replaced with live ones for the trips that are already running. AMB, FGC and Renfe only publish live data for trips that have set off, and TRAM has none at all. The `realtime` attribute tells you which kind the next arrival is.

| Attribute | What it has |
| --- | --- |
| `line`, `transport_mode` | The line (`H12`, `L3`, `N13`, `S1`, `R2`, `T1`) and `bus`, `metro`, `train` or `tram`. |
| `operator` | `TMB`, `AMB`, `FGC`, `Renfe` or `TRAM`. |
| `realtime`, `realtime_arrivals` | For the open-data networks: whether the next time (and each of the others) is live or from the timetable. |
| `status` | `ok`, or `no_service` when nothing is coming. |
| `next` | Minutes to the arrival after the next one. |
| `arrivals`, `arrival_times` | All upcoming arrivals, in minutes and as timestamps. |
| `next_arrival` | Timestamp of the next arrival. |
| `line_color` | The line's official colour. AMB lines at TMB stops don't have one; add the stop as an AMB stop to get it. |
| `stale` | `true` when TMB isn't answering and you're seeing the last known times. |
| `stop_name`, `stop` / `station` | The stop's name and code. |
| `destination` (bus), `direction` (metro, train, tram) | Where the next vehicle is headed. |
| `ramp_status` (bus) | Shows up when the bus's ramp isn't working. |
| `station_status` (metro) | The line's status at the station, as TMB reports it. |
| `vehicles` | Each vehicle on its way with its position and distance to the stop. `estimated` is `true` for buses (placed from their arrival time) and `false` for FGC and Rodalies trains (their GPS position). |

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

The cards are bundled with the integration, so there's nothing extra to install or add as a resource. Edit a dashboard, click Add card and either search for "TMB" under By card, or pick one of the stop's sensors under By entity: both cards are suggested there, already set up with every line at that stop. Both cards have a visual editor.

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

**TMB Map** draws each line in its own colour, with arrows for the direction and the part up to your stop in bold. Buses and trains heading your way show up as markers that move toward the stop. It uses the same map style as Home Assistant's own map, in light and dark, and can show your zones too.

```yaml
type: custom:tmb-map-card
title: Buses on the way
entities:
  - sensor.home_h12
  - sensor.home_v15
show_zones: true
```

![The map card: lines 7, 67, D50 and V15 across Barcelona, with buses heading to Plaça de Catalunya](docs/images/map.jpg)

> TMB and AMB don't publish GPS positions for buses, only arrival times, so bus positions on the map are a guess. Each bus is placed where it would be at about 12 km/h, counting back from your stop. FGC and Rodalies trains are shown where they actually are. AMB lines at a TMB stop have no route data, so they aren't drawn; add the stop as an AMB stop to get them.

All the card options are in [docs/cards.md](docs/cards.md).

## Troubleshooting

- **A train or tram shows a time but no live data**: it hasn't set off yet. Only trips that are running have live times; TRAM has none.
- **"Cannot reach the operator's servers" on an AMB, FGC, Rodalies or TRAM stop**: the timetable download failed. It's kept in `/config/.cache/tmb_barcelona/` once downloaded and refreshed every few days, so this only matters the first time.
- **"TMB rejected this App ID / App Key"**: double-check them at [developer.tmb.cat](https://developer.tmb.cat). If TMB starts rejecting them later, Home Assistant will ask you to enter them again.
- **A line shows `unknown`**: it's just not running right now. Night buses and some daytime lines only run at certain hours.
- **"Custom element doesn't exist: tmb-timetable-card"**: restart Home Assistant after installing or updating, then reload the page without the cache. If you added an older version of the card as a resource, remove it (Settings → Dashboards → ⋮ → Resources).
- **The map has buses but no streets**: something is blocking `tiles.versatiles.org` (usually an ad blocker), or WebGL is off in the browser.
- **Something else**: enable debug logging (Settings → Devices & services → TMB Barcelona → ⋮ → Enable debug logging) and [open an issue](https://github.com/alfonsocasadodiez/hass_tmb_barcelona/issues) with the log.

## Development

```sh
python3 -m pytest -q tests        # tests against recorded TMB and FGC responses and a small made-up GTFS network
./scripts/render_brand.sh         # regenerate the brand PNGs from logo.svg (macOS)
```

The integration lives in `custom_components/tmb_barcelona/`. `api.py` talks to TMB; `gtfs.py` and `gtfs_rt.py` read GTFS timetables and realtime feeds (no extra dependencies), and `transit.py` lists the open-data networks and their URLs. The logo source is `brand/logo.svg`, and the PNGs next to it are what Home Assistant shows on the Integrations page. `frontend/tmb-timetable-card.js` is the built bundle of both cards; their source is kept separately.

## Credits

Data comes from:

- [TMB](https://www.tmb.cat): the iBus, iMetro and Transit APIs.
- [AMB](https://www.amb.cat/en/web/area-metropolitana/dades-obertes): the bus timetable and realtime feed. When AMB's own copy of the timetable can't be downloaded, the [Mobility Database](https://mobilitydatabase.org) copy is used.
- [FGC](https://dadesobertes.fgc.cat): timetable, realtime and train positions, under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
- [Renfe](https://data.renfe.com): the Cercanías timetable, realtime and train positions, under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
- [TRAM](https://www.tram.cat): the Trambaix and Trambesòs timetables, through the Mobility Database when TRAM's own server is down.

 The map of stops in the setup dialog uses [OpenStreetMap's standard tiles](https://www.openstreetmap.org/copyright). The map card uses [MapLibre GL](https://maplibre.org) and [VersaTiles](https://versatiles.org) tiles built from [OpenStreetMap](https://www.openstreetmap.org/copyright) data. The cards started from Mattias Sjödin's [Trafiklab Timetable Card](https://github.com/MrSjodin/HomeAssistant_Trafiklab_Timetable_Card) and are licensed under [CC BY-NC 4.0](custom_components/tmb_barcelona/frontend/LICENSE). The open-source packages built into them are listed with their licences in [THIRD_PARTY_LICENSES.txt](custom_components/tmb_barcelona/frontend/THIRD_PARTY_LICENSES.txt).

This isn't an official project of any of these operators and isn't affiliated with them. The TMB name and logo belong to Transports Metropolitans de Barcelona.
