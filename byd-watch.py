#!/usr/bin/env python3
"""Log the car's state from BYD's cloud and keep the latest reading in a file.

The car is read through pyBYD, a client of the API behind the BYD phone app,
with a guest account the car was shared with, so the owner's phone keeps its
own session. Every reading asks for the realtime state, the charge, the
position and the climate; nothing is ever sent to the car: no remote-control
command and no control PIN.

It asks every five minutes while the car charges or is switched on and every
fifteen while it is parked, to go easy on BYD's servers and on the car's own
modem. A line goes to the day's log when something worth knowing changes
(charge level, plug, locks, doors, windows, ignition, odometer), on every
reading while it charges or drives, and otherwise every half hour. The status
file is rewritten on every reading, also when the reading fails, for other
services to pick up.

Runs as the alarm-server user from its own venv (pybyd).
"""
import asyncio
import json
import logging
import os
import time
from datetime import datetime
from pathlib import Path

from pybyd import (
    BydAuthenticationError,
    BydClient,
    BydConfig,
    BydDataUnavailableError,
    BydError,
)

CONFIG = Path(os.environ.get("BYD_CONFIG", "/etc/byd-watch/config.json"))
OUT = Path(os.environ.get("LOGS_DIRECTORY", "/var/log/byd-watch"))
STATE = Path(os.environ.get("STATE_DIRECTORY", "/var/lib/byd-watch"))
ACTIVE_POLL = 300       # seconds between readings while charging or switched on
PARKED_POLL = 900       # and while parked
IDLE_EVERY = 1800       # seconds between lines while nothing changes
AUTH_BACKOFF = 3600     # after a rejected login, not to get the account locked
ERROR_BACKOFF = 600     # the longest wait after other failures
LOCKED, OPEN, WINDOW_OPEN, GEAR_ON, CHARGING, PLUGGED, CLIMATE_ON = 2, 1, 2, 3, 1, 1, 1
DOORS = ("left_front_door", "right_front_door", "left_rear_door",
         "right_rear_door", "trunk_lid", "forehold")
LOCKS = ("left_front_door_lock", "right_front_door_lock",
         "left_rear_door_lock", "right_rear_door_lock")
WINDOWS = ("left_front_window", "right_front_window", "left_rear_window",
           "right_rear_window", "skylight")
TIRES = ("left_front_tire_pressure", "right_front_tire_pressure",
         "left_rear_tire_pressure", "right_rear_tire_pressure")
# A change in any of these writes a line at once.
EVENTS = ("soc", "plugged", "charging", "locked", "doors_open",
          "windows_open", "on", "odometer_km")

log = logging.getLogger("byd-watch")


def dump(model):
    return model.model_dump(mode="json", exclude={"raw"}) if model else {}


def number(value):
    """Some figures come as text."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def build(realtime, charging, gps, hvac):
    """One flat record out of the four answers; a missing answer leaves its
    fields out rather than guessing them."""
    r, c, g, h = dump(realtime), dump(charging), dump(gps), dump(hvac)
    record = {}
    if r:
        record.update(
            soc=r.get("elec_percent"),
            range_km=r.get("endurance_mileage"),
            ev_range_km=r.get("ev_endurance"),
            fuel_pct=r.get("oil_percent"),
            fuel_range_km=r.get("oil_endurance"),
            odometer_km=r.get("total_mileage"),
            speed=r.get("speed"),
            on=r.get("power_gear") == GEAR_ON,
            locked=all(r.get(k) == LOCKED for k in LOCKS),
            doors_open=[k for k in DOORS if r.get(k) == OPEN],
            windows_open=[k for k in WINDOWS if r.get(k) == WINDOW_OPEN],
            temp_in=r.get("temp_in_car"),
            tires=[r.get(k) for k in TIRES],
            engine=r.get("engine_status"),
            ev_kwh_100km=r.get("total_consumption_ev"),
            fuel_l_100km=r.get("total_consumption_fuel"),
            recent_kwh_100km=number(r.get("nearest_energy_consumption")),
            climate=r.get("air_run_state") == CLIMATE_ON,
        )
    if c:
        record.update(
            plugged=c.get("connect_state") == PLUGGED,
            charging=c.get("charging_state") == CHARGING,
            charge_kw=c.get("charge_power"),
        )
        if c.get("soc") is not None:
            record["soc"] = c["soc"]
        if record["charging"] and c.get("full_hour") is not None:
            record["full_in_min"] = c["full_hour"] * 60 + (c.get("full_minute") or 0)
    if h:
        record["temp_out"] = h.get("temp_out_car")
    if g and g.get("latitude") is not None:
        record.update(lat=g["latitude"], lon=g["longitude"])
    return record


def write_status(status):
    STATE.mkdir(parents=True, exist_ok=True)
    tmp = STATE / "status.json.tmp"
    tmp.write_text(json.dumps(status, ensure_ascii=False) + "\n")
    tmp.replace(STATE / "status.json")


def append(record):
    OUT.mkdir(parents=True, exist_ok=True)
    day = datetime.now().strftime("%Y-%m-%d")
    with open(OUT / f"byd-{day}.jsonl", "a") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


async def optional(call, vin, what):
    try:
        return await call(vin)
    except BydAuthenticationError:
        raise
    except BydError as exc:
        log.warning("%s: %s: %s", what, type(exc).__name__, exc)
        return None


async def read(client, vin):
    realtime = await client.get_vehicle_realtime(vin)
    charging = await optional(client.get_charging_status, vin, "charging")
    gps = await optional(client.get_gps_info, vin, "gps")
    hvac = await optional(client.get_hvac_status, vin, "hvac")
    return build(realtime, charging, gps, hvac)


async def watch(config):
    last, last_line, failures = None, 0.0, 0
    async with BydClient(config) as client:
        await client.login()
        vehicles = await client.get_vehicles()
        if not vehicles:
            raise SystemExit("the account has no vehicle")
        wanted = os.environ.get("BYD_VIN")
        vin = wanted or vehicles[0].vin
        log.info("watching %s (%d vehicle(s) in the account)",
                 vehicles[0].model_name if not wanted else vin, len(vehicles))
        while True:
            now = datetime.now().astimezone().isoformat(timespec="seconds")
            wait = PARKED_POLL
            try:
                record = {"t": now, **await read(client, vin)}
            except BydDataUnavailableError as exc:
                # The car sleeps or has no signal: not a failure worth a retry.
                log.info("no data: %s", exc)
                write_status({"t": now, "ok": False, "error": "unavailable", "last": last})
            except BydAuthenticationError:
                raise
            except (BydError, OSError, asyncio.TimeoutError) as exc:
                failures += 1
                wait = min(60 * 2 ** failures, ERROR_BACKOFF)
                log.warning("reading failed (%d): %s: %s", failures, type(exc).__name__, exc)
                if failures >= 2:
                    # Another login with the same account (flash.py, the app)
                    # takes this session away, and BYD then answers "service
                    # busy" (1008) for good; pyBYD's own probe does not see it
                    # (12 minutes lost on 2026-12-03). A fresh login cures it.
                    log.info("logging in again")
                    client.invalidate_session()
                write_status({"t": now, "ok": False, "error": type(exc).__name__, "last": last})
            else:
                failures = 0
                active = record.get("charging") or record.get("on")
                changed = last is None or any(record.get(k) != last.get(k) for k in EVENTS)
                due = time.monotonic() - last_line >= (ACTIVE_POLL if active else IDLE_EVERY) - 5
                if changed or due:
                    append(record)
                    last_line = time.monotonic()
                write_status({"ok": True, **record})
                last = record
                wait = ACTIVE_POLL if active else PARKED_POLL
            await asyncio.sleep(wait)


def load_config():
    cfg = json.loads(CONFIG.read_text())
    return BydConfig(
        username=cfg["username"],
        password=cfg["password"],
        base_url=cfg["base_url"],
        country_code=cfg.get("country_code", "AR"),
        language=cfg.get("language", "es"),
        time_zone=cfg.get("time_zone", "America/Argentina/Buenos_Aires"),
        mqtt_enabled=False,
    )


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    config = load_config()
    while True:
        try:
            asyncio.run(watch(config))
        except BydAuthenticationError as exc:
            log.error("login rejected, waiting %d min: %s", AUTH_BACKOFF // 60, exc)
            write_status({"t": datetime.now().astimezone().isoformat(timespec="seconds"),
                          "ok": False, "error": "login"})
            time.sleep(AUTH_BACKOFF)
        except (BydError, OSError, asyncio.TimeoutError) as exc:
            log.error("session lost, back in 5 min: %s: %s", type(exc).__name__, exc)
            time.sleep(300)


if __name__ == "__main__":
    main()
