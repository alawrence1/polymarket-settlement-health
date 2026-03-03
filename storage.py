"""
SQLite storage layer for trade lifecycle data.

Tables:
  markets  – selected markets with liquidity and tier
  trades   – individual trades keyed by synthetic trade_id
"""

import sqlite3
import time
from contextlib import contextmanager

from config import DB_PATH


def init_db(db_path: str = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")

    conn.executescript("""
        CREATE TABLE IF NOT EXISTS markets (
            market_id   TEXT PRIMARY KEY,
            question    TEXT,
            liquidity   REAL,
            volume_24h  REAL,
            token_ids   TEXT,          -- JSON array of CLOB token IDs
            tier        TEXT,          -- 'sports' or 'non_sports'
            fetched_at  REAL
        );

        CREATE TABLE IF NOT EXISTS trades (
            trade_id      TEXT PRIMARY KEY,
            asset_id      TEXT NOT NULL,
            market_id     TEXT NOT NULL,
            price         REAL,
            size          REAL,
            side          TEXT,
            status        TEXT DEFAULT 'MATCHED',
            matched_ts    REAL,        -- unix epoch seconds
            confirmed_ts  REAL,        -- Data API timestamp (on-chain)
            failed_ts     REAL,
            retry_count   INTEGER DEFAULT 0,
            tx_hash       TEXT,         -- on-chain transaction hash from Data API
            created_at    REAL
        );

        CREATE INDEX IF NOT EXISTS idx_trades_market    ON trades(market_id);
        CREATE INDEX IF NOT EXISTS idx_trades_status    ON trades(status);
        CREATE INDEX IF NOT EXISTS idx_trades_matched   ON trades(matched_ts);
        CREATE INDEX IF NOT EXISTS idx_trades_asset     ON trades(asset_id);
    """)
    conn.commit()
    return conn


@contextmanager
def get_db(db_path: str = DB_PATH):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def upsert_market(conn: sqlite3.Connection, market: dict):
    conn.execute(
        """INSERT OR REPLACE INTO markets
           (market_id, question, liquidity, volume_24h, token_ids, tier, fetched_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            market["market_id"],
            market["question"],
            market["liquidity"],
            market.get("volume_24h", 0),
            market["token_ids"],
            market["tier"],
            market["fetched_at"],
        ),
    )


def insert_trade(conn: sqlite3.Connection, trade: dict):
    """Insert a MATCHED trade. Silently skips duplicates (same trade_id)."""
    conn.execute(
        """INSERT OR IGNORE INTO trades
           (trade_id, asset_id, market_id, price, size, side, status, matched_ts, created_at)
           VALUES (?, ?, ?, ?, ?, ?, 'MATCHED', ?, ?)""",
        (
            trade["trade_id"],
            trade["asset_id"],
            trade["market_id"],
            trade["price"],
            trade["size"],
            trade["side"],
            trade["matched_ts"],
            time.time(),
        ),
    )
