"""
Market selection via Polymarket Gamma API.

Low-liquidity cohort: selects the 250 lowest-liquidity active markets above
a $5K floor, with price 5–95% and resolving within 180 days.

Each market is still tagged as "sports" or "non_sports" based on the event's
Sports tag, so analysis can slice by category.
"""

import json
import time
import logging
from datetime import datetime, timezone, timedelta

import aiohttp

from config import (
    GAMMA_API_URL,
    MAX_END_DATE_DAYS,
    MAX_PRICE,
    MARKETS_TO_SELECT,
    MIN_LIQUIDITY,
    MIN_PRICE,
    SPORTS_TAG_ID,
)

logger = logging.getLogger(__name__)


# ── Gamma API helpers ──────────────────────────────────────────────────────────

async def _fetch_events(session: aiohttp.ClientSession, tag_id: int | None = None) -> list[dict]:
    all_events: list[dict] = []
    offset = 0
    while True:
        params: dict = {
            "active": "true",
            "closed": "false",
            "limit": "100",
            "offset": str(offset),
        }
        if tag_id is not None:
            params["tag_id"] = str(tag_id)
        async with session.get(f"{GAMMA_API_URL}/events", params=params) as resp:
            if resp.status != 200:
                text = await resp.text()
                raise RuntimeError(f"Gamma API returned {resp.status}: {text[:200]}")
            data = await resp.json()
        if not isinstance(data, list) or not data:
            break
        all_events.extend(ev for ev in data if isinstance(ev, dict))
        if len(data) < 100:
            break
        offset += 100
    return all_events


# ── Token ID parsing ──────────────────────────────────────────────────────────

def _parse_token_ids(market: dict) -> list[str]:
    raw = market.get("clobTokenIds") or market.get("clob_token_ids") or "[]"
    if isinstance(raw, list):
        return [str(t) for t in raw]
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(t) for t in parsed]
        except json.JSONDecodeError:
            pass
        return [raw] if raw else []
    return []


# ── Filters ────────────────────────────────────────────────────────────────────

def _yes_price(market: dict) -> float | None:
    raw = market.get("outcomePrices")
    if not raw:
        return None
    try:
        prices = json.loads(raw) if isinstance(raw, str) else raw
        if prices and len(prices) >= 1:
            return float(prices[0])
    except (json.JSONDecodeError, ValueError, TypeError):
        pass
    return None


def _is_live_market(market: dict) -> bool:
    price = _yes_price(market)
    if price is None:
        return False
    return MIN_PRICE <= price <= MAX_PRICE


def _within_horizon(market: dict, cutoff: datetime) -> bool:
    end = market.get("endDate", "")
    if not end:
        return False
    try:
        end_dt = datetime.fromisoformat(end.replace("Z", "+00:00"))
        return end_dt <= cutoff
    except (ValueError, TypeError):
        return False


# ── Dedup ──────────────────────────────────────────────────────────────────────

def _dedup_by_condition(markets: list[dict]) -> list[dict]:
    seen: dict[str, dict] = {}
    for m in markets:
        cid = m.get("conditionId") or m.get("condition_id") or m.get("id", "")
        if cid in seen:
            existing = set(_parse_token_ids(seen[cid]))
            existing.update(_parse_token_ids(m))
            seen[cid]["_merged_tokens"] = list(existing)
        else:
            seen[cid] = m
            seen[cid]["_merged_tokens"] = _parse_token_ids(m)
    return list(seen.values())


# ── Format ─────────────────────────────────────────────────────────────────────

def _format_market(market: dict, tier: str) -> dict:
    token_ids = market.get("_merged_tokens") or _parse_token_ids(market)
    return {
        "market_id": market.get("conditionId") or market.get("condition_id") or market.get("id", ""),
        "question": market.get("question", ""),
        "liquidity": float(market.get("liquidity", 0)),
        "volume_24h": float(market.get("volume24hr", 0) or 0),
        "yes_price": _yes_price(market),
        "token_ids": json.dumps(token_ids),
        "tier": tier,
        "fetched_at": time.time(),
    }


# ── Main selection ─────────────────────────────────────────────────────────────

def _extract_markets(events: list[dict], min_liq: float, cutoff: datetime) -> list[dict]:
    """Pull individual markets out of events, applying all filters."""
    out = []
    for ev in events:
        for m in ev.get("markets", []):
            if not isinstance(m, dict):
                continue
            if not _parse_token_ids(m):
                continue
            if float(m.get("liquidity", 0)) < min_liq:
                continue
            if not _is_live_market(m):
                continue
            if not _within_horizon(m, cutoff):
                continue
            out.append(m)
    return out


async def fetch_and_select_markets() -> list[dict]:
    """Select the N lowest-liquidity markets above the floor.

    Still tags each market as "sports" or "non_sports" based on whether
    its parent event carries the Sports tag, for downstream analysis.
    """
    cutoff = datetime.now(timezone.utc) + timedelta(days=MAX_END_DATE_DAYS)

    async with aiohttp.ClientSession() as session:
        logger.info("Fetching events from Gamma API …")
        sports_events = await _fetch_events(session, tag_id=SPORTS_TAG_ID)
        all_events = await _fetch_events(session)

    sports_event_ids = {str(ev.get("id", "")) for ev in sports_events}

    sports_raw = _extract_markets(sports_events, MIN_LIQUIDITY, cutoff)
    non_sports_events = [ev for ev in all_events if str(ev.get("id", "")) not in sports_event_ids]
    non_sports_raw = _extract_markets(non_sports_events, MIN_LIQUIDITY, cutoff)

    # Tag each market with its category before merging
    for m in sports_raw:
        m["_tier"] = "sports"
    for m in non_sports_raw:
        m["_tier"] = "non_sports"

    combined = sports_raw + non_sports_raw
    deduped = _dedup_by_condition(combined)

    # Sort ascending by liquidity — lowest first
    deduped.sort(key=lambda m: float(m.get("liquidity", 0)))

    # Take the N lowest-liquidity markets
    bottom = deduped[:MARKETS_TO_SELECT]

    selected = [_format_market(m, m.get("_tier", "non_sports")) for m in bottom]

    liq_values = [s["liquidity"] for s in selected]
    sports_count = sum(1 for s in selected if s["tier"] == "sports")
    non_sports_count = len(selected) - sports_count

    logger.info(
        "Selected %d lowest-liquidity markets: %d sports, %d non-sports",
        len(selected), sports_count, non_sports_count,
    )
    if liq_values:
        logger.info(
            "Liquidity range: $%s – $%s",
            f"{min(liq_values):,.0f}", f"{max(liq_values):,.0f}",
        )
    logger.info("Filters: price %.0f%%–%.0f%%, resolves within %d days, floor $%s",
                MIN_PRICE * 100, MAX_PRICE * 100, MAX_END_DATE_DAYS, f"{MIN_LIQUIDITY:,}")
    return selected
