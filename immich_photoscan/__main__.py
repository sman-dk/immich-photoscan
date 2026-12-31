import logging
import sys

import uvicorn

from . import config

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    if not config.PASSWORD and config.HOST not in ("127.0.0.1", "localhost", "::1"):
        sys.exit("Set PHOTOSCAN_PASSWORD in .env before opening the app to the network.")
    # Single process only: scanner lock and queues live in memory.
    uvicorn.run("immich_photoscan.app:app", host=config.HOST, port=config.PORT, workers=1, access_log=False)
