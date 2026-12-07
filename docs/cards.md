# Dashboard cards

The TMB Barcelona integration includes two Lovelace cards and loads them on every dashboard: **TMB Timetable** (`custom:tmb-timetable-card`) and **TMB Map** (`custom:tmb-map-card`). This page lists all their options.

Both cards appear in the card picker as **TMB Timetable** and **TMB Map** (search for "TMB" under By card). Under By entity, picking any of the integration's sensors suggests both cards, set up with every line at that sensor's stop; the map is left out for metro stations, which have no vehicles to show. The cards have visual editors, and their entity picker only offers the integration's sensors.

## Timetable card

```yaml
type: custom:tmb-timetable-card
title: Home
entities:
  - sensor.home_h12
  - sensor.home_v15
  - sensor.espanya_l1_hospital_de_bellvitge
max_items: 8
colors:
  N13: "#F7A600"  # AMB lines have no colour in TMB data
```

With groups, for example one list for each way of your commute:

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
      - sensor.work_n13
```

In the visual editor, use **Add group** under "Groups". Each group has Up, Down and Remove buttons.

| Option | Default | Description |
| --- | --- | --- |
| `entities` | | TMB sensors to list, above any groups and without a heading. |
| `groups` | | Sections, each with a `title` and its own `entities`. Each section is sorted and capped separately. You need `entities`, `groups` or both. |
| `title` | "TMB" | Card heading. |
| `show_name` | `true` | Show the heading. |
| `max_items` | `10` | Maximum number of rows (per group). |
| `show_stop` | `auto` | Show the stop or station name under the destination: `auto` (only when the card mixes stops), `show` or `hide`. |
| `show_no_service` | `true` | Show lines that aren't running right now, dimmed. |
| `line_colors` | `true` | Colour the line pills with TMB's line colours. |
| `colors` | | Colour per line, which overrides TMB's (for example `{V15: "#6AB023"}`). |

## Map card

```yaml
type: custom:tmb-map-card
title: Buses on the way
entities:
  - sensor.home_h12
  - sensor.home_v15
height: 420
hide_no_service: true
center:           # optional: a fixed view instead of fitting the lines
  latitude: 41.3874
  longitude: 2.1686
zoom: 14
show_zones: true
zones:            # optional: leave out to show every zone
  - zone.home
  - zone.work
```

| Option | Default | Description |
| --- | --- | --- |
| `entities` (required) | | Sensors to draw: buses (TMB, AMB), trains (FGC, Rodalies) and trams. Metro sensors are ignored. |
| `title` | | Card heading (none by default). |
| `height` | `360` | Map height in pixels. |
| `theme` | `auto` | `auto` follows Home Assistant's dark mode; `light` or `dark` forces one. |
| `colors` | | Colour per line, as in the timetable card. |
| `hide_no_service` | `false` | Draw only lines with a departure coming up. Lines appear and disappear as service starts and ends. |
| `center` | | Fixed map position, `latitude` and `longitude` (or `[lat, lon]`). Without it, the map fits itself to the lines. |
| `zoom` | `14` with `center` | Fixed zoom level. Without `center`, the map stays centred on the lines at this zoom. |
| `show_zones` | `false` | Show Home Assistant zones. |
| `zones` | all | Only these zones (`zone.*` entities). |
| `tile_url` | | Raster tile URL template (`{z}/{x}/{y}`) to use instead of the vector map. |

The map fits itself to the routes (or goes to the fixed `center` and `zoom`) until you pan or zoom it. Click a vehicle or a stop to open its sensor.

## Sensor attributes used

| Attribute | Used for |
| --- | --- |
| `line`, `transport_mode`, `destination`, `direction`, `stop_name` | Row text and icon. |
| `status` (`ok` / `no_service`), `stale`, `ramp_status`, `realtime` | Dimming and warning icons; a calendar icon when the next time is from the timetable. |
| `arrival_times` (ISO list), `next_arrival` | Countdown and clock times. Without them the card falls back to the state's minutes. |
| `line_color` | Line pill and route colour. |
| `vehicles` | The map markers: estimated positions glide toward the stop, GPS positions (`estimated: false`) are shown as they are. |
