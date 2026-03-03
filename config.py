"""
Central configuration for Polymarket trade lifecycle measurement.

Current run: LOW-LIQUIDITY cohort (250 markets, $5K floor).
"""

# ── API Endpoints ──────────────────────────────────────────────────────────────

GAMMA_API_URL = "https://gamma-api.polymarket.com"
CLOB_WS_URL = "wss://ws-subscriptions-clob.polymarket.com/ws/market"

# ── Market Selection ───────────────────────────────────────────────────────────

MIN_LIQUIDITY = 5_000            # USD floor — low-liquidity cohort
MARKETS_TO_SELECT = 250          # total markets to track
SPORTS_TAG_ID = 1                # Gamma API tag ID for "Sports"
MAX_END_DATE_DAYS = 180          # only markets resolving within N days
MIN_PRICE = 0.05                 # filter out dead outcomes (price < 5%)
MAX_PRICE = 0.95                 # filter out near-resolved outcomes (price > 95%)
MIN_TRADES_FOR_ANALYSIS = 10     # lowered — low-liq markets trade less frequently

# ── Healthy Market Thresholds ──────────────────────────────────────────────────

HEALTHY_CONFIRM_RATE = 0.99        # ≥ 99 % confirmed / matched
HEALTHY_FAILED_RATE = 0.001        # ≤ 0.1 % failed / matched
HEALTHY_MEDIAN_LATENCY_S = 5.0     # ≤ 5 seconds median confirm latency

# ── WebSocket ──────────────────────────────────────────────────────────────────

WS_PING_INTERVAL_S = 10     # send text "PING" every N seconds
WS_RECONNECT_DELAY_S = 5    # wait before reconnecting after disconnect

# ── Storage ────────────────────────────────────────────────────────────────────

DB_PATH = "polymarket_health_low_liq.db"
