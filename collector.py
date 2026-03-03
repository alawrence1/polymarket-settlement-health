"""
WebSocket trade collector.

Subscribes to the Polymarket market channel and records every trade
observed via last_trade_price events.  All trades are stored as MATCHED.

Confirmation is handled separately by the Data API verification layer
(confirm.py), which checks for on-chain settlement via transactionHash.
"""

import asyncio
import hashlib
import json
import logging
import time

import websockets

from config import (
    CLOB_WS_URL,
    DB_PATH,
    WS_PING_INTERVAL_S,
    WS_RECONNECT_DELAY_S,
)
from markets import fetch_and_select_markets
from storage import (
    init_db,
    insert_trade,
    upsert_market,
)

logger = logging.getLogger(__name__)


def _make_trade_id(event: dict) -> str:
    """Deterministic ID from event fields to deduplicate trades."""
    raw = (
        f"{event.get('asset_id', '')}:"
        f"{event.get('timestamp', '')}:"
        f"{event.get('price', '')}:"
        f"{event.get('size', '')}:"
        f"{event.get('side', '')}"
    )
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _ts_from_event(event: dict) -> float:
    """Parse millisecond timestamp string → epoch seconds."""
    try:
        return float(event["timestamp"]) / 1000.0
    except (KeyError, ValueError, TypeError):
        return time.time()


class TradeCollector:
    def __init__(self, db_path: str = DB_PATH):
        self.db_path = db_path
        self.conn = init_db(db_path)
        self.token_to_market: dict[str, str] = {}
        self.subscribed_tokens: list[str] = []
        self.running = False
        self._event_count = 0
        self._trade_count = 0

    # ── Setup ──────────────────────────────────────────────────────────────

    async def setup_markets(self):
        selected = await fetch_and_select_markets()

        for m in selected:
            upsert_market(self.conn, m)
            for tid in json.loads(m["token_ids"]):
                self.token_to_market[tid] = m["market_id"]
                self.subscribed_tokens.append(tid)

        self.conn.commit()
        logger.info("Tracking %d token IDs across %d markets", len(self.subscribed_tokens), len(selected))

    # ── Event handling ─────────────────────────────────────────────────────

    def _handle_trade(self, event: dict):
        asset_id = event.get("asset_id", "")
        market_id = self.token_to_market.get(asset_id)
        if not market_id:
            return

        trade = {
            "trade_id": _make_trade_id(event),
            "asset_id": asset_id,
            "market_id": market_id,
            "price": float(event.get("price", 0)),
            "size": float(event.get("size", 0)),
            "side": event.get("side", ""),
            "matched_ts": _ts_from_event(event),
        }
        insert_trade(self.conn, trade)
        self._trade_count += 1

    def _handle_message(self, raw: str):
        self._event_count += 1
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return

        events = data if isinstance(data, list) else [data]
        for item in events:
            if item.get("event_type") == "last_trade_price":
                self._handle_trade(item)

    # ── Background tasks ───────────────────────────────────────────────────

    async def _ping_loop(self, ws):
        """Send text PING per Polymarket protocol."""
        while self.running:
            try:
                await ws.send("PING")
            except Exception:
                break
            await asyncio.sleep(WS_PING_INTERVAL_S)

    async def _commit_loop(self):
        """Periodic DB commit."""
        while self.running:
            await asyncio.sleep(10)
            try:
                self.conn.commit()
            except Exception as exc:
                logger.warning("Commit error: %s", exc)

    async def _stats_loop(self):
        """Log collection stats every 60 s."""
        while self.running:
            await asyncio.sleep(60)
            logger.info(
                "Stats: %d events processed, %d trades captured",
                self._event_count, self._trade_count,
            )

    # ── Main loop ──────────────────────────────────────────────────────────

    async def listen(self):
        self.running = True
        bg_tasks = [
            asyncio.create_task(self._commit_loop()),
            asyncio.create_task(self._stats_loop()),
        ]

        try:
            while self.running:
                try:
                    logger.info("Connecting to %s …", CLOB_WS_URL)
                    async with websockets.connect(
                        CLOB_WS_URL,
                        ping_interval=None,
                        close_timeout=10,
                        max_size=2**22,
                    ) as ws:
                        asyncio.create_task(self._ping_loop(ws))

                        await ws.send(json.dumps({
                            "assets_ids": self.subscribed_tokens,
                            "type": "market",
                            "custom_feature_enabled": True,
                        }))
                        logger.info("Subscribed %d tokens in single message", len(self.subscribed_tokens))

                        logger.info("Listening for events …")
                        async for message in ws:
                            if not self.running:
                                break
                            if message == "PONG":
                                continue
                            self._handle_message(message)

                except websockets.ConnectionClosed as exc:
                    logger.warning("Connection closed: %s — reconnecting in %ds", exc, WS_RECONNECT_DELAY_S)
                except Exception as exc:
                    if not self.running:
                        break
                    logger.error("WebSocket error: %s — reconnecting in %ds", exc, WS_RECONNECT_DELAY_S)

                if self.running:
                    await asyncio.sleep(WS_RECONNECT_DELAY_S)
        finally:
            for t in bg_tasks:
                t.cancel()
            self._shutdown_db()

    def stop(self):
        logger.info("Stopping collector …")
        self.running = False

    def _shutdown_db(self):
        try:
            self.conn.commit()
            self.conn.close()
            logger.info("Database closed cleanly.")
        except Exception:
            pass
