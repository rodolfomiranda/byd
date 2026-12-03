"""Flash the car's lights once: the harmless remote command, to find out
whether commands work from this account.

Needs BYD_CONTROL_PIN in .env, the control PIN set in the BYD app. The PIN is
checked exactly once per run: BYD locks command access after repeated wrong
attempts, so a rejected PIN is reported and never retried.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from pybyd import BydClient, BydConfig, BydControlPasswordError, BydError

from probe import load_env


async def main(command: str = "flash_lights") -> int:
    """Check the PIN once, then send the named pyBYD command."""
    load_env(Path(__file__).with_name(".env"))
    if not os.environ.get("BYD_CONTROL_PIN"):
        print("Set BYD_CONTROL_PIN in .env first.")
        return 2

    async with BydClient(BydConfig.from_env()) as client:
        await client.login()
        vin = (await client.get_vehicles())[0].vin
        try:
            await client.verify_command_access(vin)
        except BydControlPasswordError as exc:
            print(f"PIN rejected, not retrying: code={exc.code} {exc}")
            return 1
        print("PIN accepted")
        try:
            result = await getattr(client, command)(vin)
        except BydError as exc:
            print(f"Command failed: {type(exc).__name__}: {exc}")
            return 1
        print(f"Result: {result.model_dump(mode='json', exclude={'raw'})}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
