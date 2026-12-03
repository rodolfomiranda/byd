"""Read-only probe of the BYD cloud API through pyBYD.

Logs in with the account in .env, lists the vehicles and prints realtime,
GPS and charging data. It never sends a remote-control command.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from pybyd import BydClient, BydConfig, BydError


def load_env(path: Path) -> None:
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


def dump(title: str, model: object) -> None:
    print(f"\n== {title} ==")
    data = model.model_dump(mode="json") if hasattr(model, "model_dump") else model
    if isinstance(data, dict):
        for key, value in data.items():
            if value not in (None, "", [], {}) and key != "raw":
                print(f"  {key}: {value}")
    else:
        print(f"  {data}")


async def main() -> int:
    load_env(Path(__file__).with_name(".env"))
    if not os.environ.get("BYD_USERNAME") or not os.environ.get("BYD_PASSWORD"):
        print("Fill BYD_USERNAME and BYD_PASSWORD in .env first.")
        return 2

    config = BydConfig.from_env()
    print(f"Node: {config.base_url}  country: {config.country_code}")

    async with BydClient(config) as client:
        try:
            await client.login()
        except BydError as exc:
            print(f"Login failed: {type(exc).__name__}: {exc}")
            return 1
        print("Login OK")

        vehicles = await client.get_vehicles()
        print(f"Vehicles: {len(vehicles)}")
        for vehicle in vehicles:
            dump("vehicle", vehicle)
            vin = vehicle.vin
            for title, call in (
                ("realtime", client.get_vehicle_realtime),
                ("gps", client.get_gps_info),
                ("charging", client.get_charging_status),
                ("hvac", client.get_hvac_status),
                ("energy", client.get_energy_consumption),
            ):
                try:
                    dump(title, await call(vin))
                except BydError as exc:
                    print(f"\n== {title} ==\n  {type(exc).__name__}: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
