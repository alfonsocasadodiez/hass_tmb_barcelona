"""Constants for the TMB Barcelona integration."""

from datetime import timedelta

DOMAIN = "tmb_barcelona"

CONF_APP_ID = "app_id"
CONF_APP_KEY = "app_key"
CONF_TRANSPORT_TYPE = "transport_type"
CONF_STOP_ID = "stop_id"
CONF_STOP_NAME = "stop_name"
CONF_LINES = "lines"

TRANSPORT_BUS = "bus"
TRANSPORT_METRO = "metro"

UPDATE_INTERVAL = timedelta(seconds=60)
# Arrival times are absolute timestamps, so the last good response keeps giving
# correct countdowns for a while. Serve it through short API outages instead of
# flapping every sensor to unavailable.
STALE_GRACE = timedelta(minutes=5)
