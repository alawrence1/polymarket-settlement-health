# Polymarket Settlement Health Study

Empirical measurement of trade settlement reliability on Polymarket's hybrid
CLOB (off-chain matching, on-chain settlement via Polygon).

**Question:** When a trade is matched on Polymarket's order book, does it
actually settle on the blockchain? And if so, how quickly?

---

## Results

Two cohorts tested with identical methodology:

| Metric | High Liquidity (100 markets) | Low Liquidity (250 markets) |
|---|---|---|
| Trades observed | 50,927 | 51,273 |
| Collection period | 24 hours | ~6 days |
| **Settlement rate** | **99.95%** | **99.91%** |
| Unmatched | 27 (0.05%) | 46 (0.09%) |
| Median latency | 3.25s | 3.21s |
| p95 latency | 4.39s | 4.30s |
| p99 latency | 9.96s | 10.91s |
| Max latency | 44.82s | 43.70s |

87-90% of all trades settle within 2-4 seconds. The long tail (max ~45s) is
consistent with Polymarket's documented retry-with-backoff mechanism for failed
on-chain submissions. Unmatched trades show no concentration by time, market,
tier, or volatility — they are matching artifacts, not settlement failures.

**Conclusion:** Polymarket's settlement pipeline is highly reliable regardless
of market liquidity. A $5K esports market settles at the same rate and speed
as a million-dollar political market.

---

## Methodology

### Data collection

The collector subscribes to Polymarket's public WebSocket market channel and
records every `last_trade_price` event (emitted when a maker/taker pair is
matched off-chain). Each event contains: asset ID, price, size, side, and
timestamp. Events are stored in SQLite as MATCHED trades.

### On-chain verification

Verification uses the **Polygon blockchain** as ground truth — not Polymarket's
Data API. Every `OrderFilledEvent` emitted by the CTF Exchange smart contracts
is indexed by the [Goldsky-hosted orderbook subgraph](https://api.goldsky.com/api/public/project_cl6mb8i9h0003e201j6li0diw/subgraphs/orderbook-subgraph/0.0.1/gn).
This provides complete on-chain trade history with no API data cap.

For each asset in our sample, we fetch all `OrderFilledEvents` within the
collection window, then compute price and size from the raw integer amounts
(both USDC.e and CTF tokens use 6 decimals).

### The matching problem

There is no shared trade ID between the WebSocket and the blockchain. The
WebSocket event is a bare broadcast ("a trade happened at this price and size")
with no order hash, transaction hash, or user identifier. Polymarket uses
EIP-712 order hashes internally to link orders to settlements, but these are
not exposed in the public WebSocket feed.

We therefore use **probabilistic one-to-one matching**:

- **Asset ID**: exact match
- **Price**: within 2% relative or $0.005 absolute (whichever is more generous — accounts for fee deductions that shift on-chain amounts from the WebSocket's headline price)
- **Size**: within 0.1%
- **Timestamp**: within 60 seconds (normal settlement is 2-5s; the 60s window accommodates Polymarket's retry policy with exponential backoff)
- **One-to-one constraint**: each on-chain fill is consumed at most once
- **Closest-time-first**: among candidates within tolerance, the closest in time wins

Side (BUY/SELL) is not used as a matching criterion because the on-chain
maker/taker roles do not consistently correspond to the WebSocket's aggressor
side.

For negative-risk (multi-outcome) markets, the Neg Risk CTF Exchange adapter
emits a net delivery event that matches the WebSocket trade 1:1, so these
markets require no special handling.

### Settlement latency

Latency is measured as the difference between the WebSocket `matched_ts` (when
the off-chain match was broadcast) and the subgraph `timestamp` (the Polygon
block timestamp when the trade settled on-chain).

---

## Reproducing

### Prerequisites

- Python 3.11+
- A stable internet connection (WebSocket + subgraph queries)

### Setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### Step 1: Collect trades

Edit `config.py` to configure market selection:

- `MIN_LIQUIDITY` — dollar floor for market inclusion
- `MARKETS_TO_SELECT` — number of markets to track
- `DB_PATH` — SQLite database file

Then run the collector:

```bash
python run_collector.py
```

Leave running for at least 24 hours. Stop with Ctrl-C.

### Step 2: Verify against blockchain

```bash
python run_analysis.py --window 24h --reset
```

This will:
1. Query the Polygon orderbook subgraph for every `OrderFilledEvent` matching
   the collected trades
2. Run greedy one-to-one matching to pair WebSocket trades with on-chain
   settlements
3. Mark each trade CONFIRMED (with tx hash) or FAILED
4. Compute per-market and aggregate metrics
5. Generate chart PNGs

Options:

```bash
# Custom time window
python run_analysis.py --start 2026-02-24T16:00:00 --end 2026-02-25T17:00:00 --reset

# 7-day window
python run_analysis.py --window 7d --reset

# Point at a different database
python run_analysis.py --window 24h --db polymarket_health.db --reset

# Skip verification (use existing confirmation data)
python run_analysis.py --window 24h --skip-verify
```

---

## Project structure

```
config.py          Tuneable constants (API URLs, thresholds, market selection)
markets.py         Gamma API market fetching and selection
collector.py       WebSocket listener — records MATCHED trades
storage.py         SQLite schema and CRUD helpers
confirm.py         Subgraph-based on-chain verification (greedy 1:1 matching)
analysis.py        Metric computation and chart generation
run_collector.py   Entry point — start collecting
run_analysis.py    Entry point — verify and analyse
```

## Key contract addresses

| Contract | Address |
|---|---|
| CTF Exchange | `0x4bFb41d5B3570DeFd03C39a9A4D8dE6Bd8B8982E` |
| Neg Risk CTF Exchange | `0xC5d563A36AE78145C45a50134d48A1215220f80a` |
| Conditional Tokens (CTF) | `0x4D97DCd97eC945f40cF65F87097ACe5EA0476045` |
| USDC.e | `0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174` |

## Data sources

| Source | Purpose | Auth required |
|---|---|---|
| Gamma API | Market discovery and selection | No |
| Polymarket WebSocket | Real-time trade capture | No |
| Goldsky Subgraph | On-chain settlement verification | No |
