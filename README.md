# byd

Reads a BYD Song Pro DM-i from BYD's cloud, without the phone app, through
[pyBYD](https://pypi.org/project/pybyd/), a client of the API behind the app.

The service is read-only: it sends no remote-control command and never reads
the control PIN. Only `flash.py` and `lock.py`, run by hand, send one.

## Account

BYD allows one session per account, so logging in from a script signs the
phone out. The car is therefore shared from the owner's account with a second
(guest) account, and only the guest account is used here.

The account lives on one regional node; a login against the wrong node fails
with "wrong email or password". This car's account is on the Mexico node
(`https://dilinkappoversea-mx.byd.auto`), with country `AR`.

## probe.py

One-off check: logs in, lists the vehicles and prints realtime, GPS, charging,
HVAC and energy data.

    uv venv .venv && uv pip install --python .venv/bin/python -r requirements.txt
    # fill BYD_USERNAME / BYD_PASSWORD in .env (not in git)
    .venv/bin/python probe.py

## flash.py

Flashes the lights once, the harmless remote command, to check that commands
work from the guest account. It needs `BYD_CONTROL_PIN` in `.env`: the control
PIN of the account that logs in, set in the app. The PIN is checked once per
run and never retried, since BYD locks commands for the day after repeated
wrong attempts.

    .venv/bin/python flash.py

## lock.py

Locks the doors, under the same rules as `flash.py`.

    .venv/bin/python lock.py

## byd-watch

A service that reads the car every 5 minutes while it charges or is switched
on and every 15 while it is parked.

- `/var/lib/byd-watch/status.json`: the latest reading, rewritten every time.
  `ok` is false when the reading failed (`error` says why, `last` holds the
  previous good one).
- `/var/log/byd-watch/byd-YYYY-MM-DD.jsonl`: a line when the charge level,
  plug, locks, doors, windows, ignition or odometer change, on every reading
  while charging or driving, and every 30 minutes otherwise.

Fields: `soc`, `range_km`, `ev_range_km`, `fuel_pct`, `fuel_range_km`,
`odometer_km`, `speed`, `on`, `locked`, `doors_open`, `windows_open`,
`temp_in`, `temp_out`, `climate`, `tires`, `engine`, `ev_kwh_100km`,
`fuel_l_100km`, `recent_kwh_100km`, `plugged`, `charging`, `charge_kw`,
`full_in_min`, `lat`, `lon`.

### Install

On the server, from a checkout:

    ./install.sh

The first run creates `/etc/byd-watch/config.json` (0640 `root:alarm-server`)
from `config.example.json`; fill in the guest account and run it again. It
runs as the `alarm-server` user from `/opt/byd-watch/venv`. `control_pin` in
that file is kept for commands sent from the server; byd-watch ignores it.

    systemctl status byd-watch
    journalctl -u byd-watch -f
    cat /var/lib/byd-watch/status.json

### Archive

`byd-archive.timer` runs `archive.sh` every night at 00:30 from the server's
checkout in `~/byd`: it copies the closed days of the log into `data/`,
commits them as "Daily data update YYYY-MM-DD" and pushes. The readings
include the car's position.

The server pushes with its own deploy key (`~/.ssh/id_ed25519_byd`, remote
`git@github-byd:rodolfomiranda/byd.git`, host alias in `~/.ssh/config`).

### Notes

- A sleeping car answers with no data; that is logged as `unavailable`, not
  retried.
- After a rejected login the service waits an hour before trying again, so a
  changed password cannot get the account locked.
- Another login with the guest account (`flash.py`, the app) takes the
  service's session away; after two failed readings in a row it logs in again.
- MQTT push is disabled: every reading is a plain request.
