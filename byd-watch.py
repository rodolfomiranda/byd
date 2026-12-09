#!/usr/bin/env python3
"""Log the car's state from BYD's cloud and keep the latest reading in a file.

The car is read through pyBYD, a client of the API behind the BYD phone app,
with a guest account the car was shared with, so the owner's phone keeps its
own session. Every reading asks for the realtime state, the charge, the
position and the climate. Nothing is sent to the car on its own account.

The one exception is asked for from outside: a line with a command's name on
the socket in the runtime directory (alarm-server's Telegram bot writes it)
is sent to the car with this same session, since a second login would take
the session away. Only the commands in COMMANDS are taken, and only with
`control_pin` in the config. The PIN is checked once; if BYD rejects it,
commands stay off until the service is restarted, because BYD locks them for
the day after repeated wrong attempts.

It asks every minute while the car is switched on (state and position only),
every five while it charges and for an hour after it was last used, and every
fifteen once it has been parked for longer, to go easy on BYD's servers and
on the car's own modem. A line goes to the day's log when something worth
knowing changes (charge level, plug, locks, doors, windows, ignition,
odometer), on every reading while it charges or drives, and otherwise every
half hour. The status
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
    BydControlPasswordError,
    BydDataUnavailableError,
    BydError,
    BydServiceBusyError,
)

CONFIG = Path(os.environ.get("BYD_CONFIG", "/etc/byd-watch/config.json"))
OUT = Path(os.environ.get("LOGS_DIRECTORY", "/var/log/byd-watch"))
STATE = Path(os.environ.get("STATE_DIRECTORY", "/var/lib/byd-watch"))
SOCKET = Path(os.environ.get("RUNTIME_DIRECTORY", "/run/byd-watch")) / "command.sock"
# What may be asked through the socket, and the pyBYD call that does it.
COMMANDS = {"lock": "lock"}
AFTER_COMMAND = 8       # seconds before reading the car again after a command
MOVING_POLL = 60        # seconds between readings while switched on
ACTIVE_POLL = 300       # while charging, and for RECENT after it was last used
PARKED_POLL = 900       # and once parked for longer
RECENT = 3600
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
# Somebody is at the car: a change in any of these keeps the readings close.
USE = ("plugged", "locked", "doors_open", "windows_open", "on", "odometer_km")
# What a reading on the move does not ask for stays as it last was.
KEPT = ("plugged", "charging", "temp_out")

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
            # Each lock as BYD gives it: a locked car has read unlocked for
            # one reading, perhaps a value missing as it wakes.
            locks=[r.get(k) for k in LOCKS],
            doors_open=[k for k in DOORS if r.get(k) == OPEN],
            windows_open=[k for k in WINDOWS if r.get(k) == WINDOW_OPEN],
            temp_in=r.get("temp_in_car"),
            tires=[r.get(k) for k in TIRES],
            engine=r.get("engine_status"),
            ev_kwh_100km=r.get("total_consumption_ev"),
            fuel_l_100km=r.get("total_consumption_fuel"),
            recent_kwh_100km=number(r.get("nearest_energy_consumption")),
            climate=r.get("air_run_state") == CLIMATE_ON,
            # As BYD gives them: whether the car is reachable, and when the
            # car last reported (an old stamp means a cached answer).
            online=r.get("online_state"),
            reported=r.get("timestamp"),
            # The ignition as BYD gives it, to find out which of the three
            # tells a running car: "on" alone has read true on a parked one.
            power_gear=r.get("power_gear"),
            vehicle_state=r.get("vehicle_state"),
            ok_light=r.get("ok_light"),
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
    # An answer can come back empty (0, 0, no time): one in three did when
    # asked every 20 seconds on 2026-12-03. Better no position than that one.
    if g and (g.get("latitude") or g.get("longitude")):
        record.update(lat=g["latitude"], lon=g["longitude"],
                      gps_reported=g.get("gps_timestamp"))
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


async def read(client, vin, moving=False):
    """On the move only the state and the position are asked for."""
    realtime = await client.get_vehicle_realtime(vin)
    charging = None if moving else await optional(client.get_charging_status, vin, "charging")
    gps = await optional(client.get_gps_info, vin, "gps")
    hvac = None if moving else await optional(client.get_hvac_status, vin, "hvac")
    return build(realtime, charging, gps, hvac)


class Commands:
    """Commands asked for through the socket, sent with the watcher's session."""

    def __init__(self, client, vin, has_pin, gate, wake):
        self.client, self.vin, self.gate, self.wake = client, vin, gate, wake
        # None: not checked yet. False: no PIN, or BYD rejected it.
        self.pin_ok = None if has_pin else False
        self.why = None if has_pin else "no_pin"

    async def send(self, name):
        if name not in COMMANDS:
            return {"ok": False, "error": "unknown_command"}
        if self.pin_ok is False:
            return {"ok": False, "error": self.why}
        async with self.gate:
            try:
                if self.pin_ok is None:
                    await self.client.verify_command_access(self.vin)
                    self.pin_ok = True
                call = getattr(self.client, COMMANDS[name])
                try:
                    result = await call(self.vin)
                except BydServiceBusyError:
                    # The session was taken by another login: one fresh try.
                    self.client.invalidate_session()
                    result = await call(self.vin)
            except BydControlPasswordError as exc:
                self.pin_ok, self.why = False, "pin_rejected"
                log.error("control PIN rejected, commands off until restart: %s", exc)
                return {"ok": False, "error": "pin_rejected"}
            except (BydError, OSError, asyncio.TimeoutError) as exc:
                log.warning("command %s failed: %s: %s", name, type(exc).__name__, exc)
                return {"ok": False, "error": type(exc).__name__}
        log.info("command %s: success=%s", name, result.success)
        asyncio.get_running_loop().call_later(AFTER_COMMAND, self.wake.set)
        return {"ok": bool(result.success)}

    async def serve(self, reader, writer):
        try:
            line = await asyncio.wait_for(reader.readline(), 5)
            answer = await self.send(line.decode(errors="replace").strip())
            writer.write(json.dumps(answer).encode() + b"\n")
            await writer.drain()
        except (OSError, asyncio.TimeoutError):
            pass
        finally:
            writer.close()


async def watch(config):
    gate, wake = asyncio.Lock(), asyncio.Event()
    async with BydClient(config) as client:
        await client.login()
        vehicles = await client.get_vehicles()
        if not vehicles:
            raise SystemExit("the account has no vehicle")
        wanted = os.environ.get("BYD_VIN")
        vin = wanted or vehicles[0].vin
        log.info("watching %s (%d vehicle(s) in the account)",
                 vehicles[0].model_name if not wanted else vin, len(vehicles))
        commands = Commands(client, vin, bool(config.control_pin), gate, wake)
        server = await asyncio.start_unix_server(commands.serve, path=SOCKET)
        try:
            await poll(client, vin, gate, wake)
        finally:
            server.close()


async def poll(client, vin, gate, wake):
    last, last_line, failures, used = None, 0.0, 0, None
    while True:
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        wait = PARKED_POLL
        moving = bool(last and last.get("on"))
        try:
            async with gate:
                record = {"t": now, **await read(client, vin, moving)}
            if moving:
                for k in KEPT:
                    record.setdefault(k, last.get(k))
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
            on, charging = record.get("on"), record.get("charging")
            changed = last is None or any(record.get(k) != last.get(k) for k in EVENTS)
            if on or (last and any(record.get(k) != last.get(k) for k in USE)):
                used = time.monotonic()
            recent = used is not None and time.monotonic() - used < RECENT
            wait = MOVING_POLL if on else ACTIVE_POLL if charging or recent else PARKED_POLL
            every = MOVING_POLL if on else ACTIVE_POLL if charging else IDLE_EVERY
            if changed or time.monotonic() - last_line >= every - 5:
                append(record)
                last_line = time.monotonic()
            write_status({"ok": True, **record})
            last = record
        # A command cuts the wait short, to show its effect soon.
        try:
            await asyncio.wait_for(wake.wait(), wait)
        except asyncio.TimeoutError:
            pass
        wake.clear()


def load_config():
    cfg = json.loads(CONFIG.read_text())
    return BydConfig(
        username=cfg["username"],
        password=cfg["password"],
        base_url=cfg["base_url"],
        country_code=cfg.get("country_code", "AR"),
        language=cfg.get("language", "es"),
        time_zone=cfg.get("time_zone", "America/Argentina/Buenos_Aires"),
        control_pin=cfg.get("control_pin") or None,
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
