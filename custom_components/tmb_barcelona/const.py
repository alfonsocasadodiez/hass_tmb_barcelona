"""Constants for the TMB Barcelona integration."""

from datetime import timedelta

DOMAIN = "tmb_barcelona"

CONF_APP_ID = "app_id"
CONF_APP_KEY = "app_key"
CONF_TRANSPORT_TYPE = "transport_type"
CONF_STOP_ID = "stop_id"
CONF_STOP_NAME = "stop_name"
CONF_LINES = "lines"

# TMB (iBus / iMetro APIs; need TMB developer credentials).
TRANSPORT_BUS = "bus"
TRANSPORT_METRO = "metro"
# Open GTFS feeds (no account needed); described in transit.SYSTEMS.
TRANSPORT_AMB = "amb"
TRANSPORT_FGC = "fgc"
TRANSPORT_RODALIES = "rodalies"
TRANSPORT_TRAM = "tram"

TMB_TRANSPORTS = (TRANSPORT_BUS, TRANSPORT_METRO)
GTFS_TRANSPORTS = (TRANSPORT_AMB, TRANSPORT_FGC, TRANSPORT_RODALIES, TRANSPORT_TRAM)
ALL_TRANSPORTS = (*TMB_TRANSPORTS, *GTFS_TRANSPORTS)
# One sensor per line and direction ("L3_1", "S1_2") rather than per line.
DIRECTIONAL_TRANSPORTS = (TRANSPORT_METRO, TRANSPORT_FGC, TRANSPORT_RODALIES, TRANSPORT_TRAM)

UPDATE_INTERVAL = timedelta(seconds=60)
# Arrival times are absolute timestamps, so the last good response keeps giving
# correct countdowns for a while. Serve it through short API outages instead of
# flapping every sensor to unavailable.
STALE_GRACE = timedelta(minutes=5)
