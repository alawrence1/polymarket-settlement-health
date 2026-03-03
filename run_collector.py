#!/usr/bin/env python3
"""
Entry point: start the Polymarket trade lifecycle collector.

Fetches market selections, connects to the WebSocket, and streams
trade lifecycle events into SQLite. Runs until interrupted (Ctrl-C).
"""

import asyncio
import logging
import signal

from collector import TradeCollector


async def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)-8s  %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    collector = TradeCollector()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, collector.stop)

    await collector.setup_markets()
    await collector.listen()


if __name__ == "__main__":
    asyncio.run(main())
