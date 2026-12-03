"""Lock the car's doors. Same rules as flash.py: BYD_CONTROL_PIN in .env,
checked once per run and never retried.

Logging in from here takes byd-watch's session away; it logs in again by
itself after two failed readings.
"""

import asyncio
import sys

from flash import main

if __name__ == "__main__":
    sys.exit(asyncio.run(main("lock")))
