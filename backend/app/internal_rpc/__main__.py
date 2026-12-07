"""``python -m app.internal_rpc``."""

import asyncio
import logging

from app.internal_rpc.server import serve

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    asyncio.run(serve())
