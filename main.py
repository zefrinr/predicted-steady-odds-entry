#!/usr/bin/env python3
"""Padang Steady Odds: conservative prediction-market bot for predicted.gg.

Modes:
- Grader mode (no PREDICTED_API_KEY): copy PREDICTED.json beside this file
  to /output/PREDICTED.json and exit. Nothing else is scored.
- Live mode (PREDICTED_API_KEY set): trade prediction-market binary
  contracts on the predicted.gg paper arena. Paper only; no real money.

Design notes (MPPM gamma=10 rewards steady, low-variance return):
- Only `asset_class: "prediction"` contracts are ever ordered, so no
  out-of-class fill can occur. The venue serves no quote endpoints, so
  the bot supplies its own market data from Polymarket's public Gamma
  API (the feed behind these contracts) and maps each listed contract
  to its market slug through the venue's /v1/markets route.
- It buys only the favourite side of liquid contracts priced between
  0.90 and 0.997 that resolve soon after the race window: near-certain
  outcomes converging to a 1.00 payout, the prediction-market analogue
  of holding short-dated bills. Prices above 0.997 are skipped (the
  remaining yield does not pay for the tail), as are thin markets.
- Positions are small slices (about 0.8% of equity each), at most one
  per event, with total exposure capped near 15% of equity; the rest
  stays in cash. Orders are limit orders priced slightly through the
  reference price so a stale quote cannot overpay.
- A held contract whose reference price collapses below 0.80 is sold:
  the near-certainty thesis is broken and capital preservation wins.
- Every race order is tagged mf1.<commit8>.<n>.
"""
import concurrent.futures
import gzip
import http.client
import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

API = "https://api.predicted.gg"
GAMMA = "https://gamma-api.polymarket.com"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    "Chrome/131 Safari/537.36"}

CFG = {
    "commit8": os.environ.get("ODDS_COMMIT8", ""),
    "state_path": os.environ.get("ODDS_STATE", "odds-state.json"),
    "deadline": float(os.environ.get("ODDS_DEADLINE", "0")),
    "cycle_s": int(os.environ.get("ODDS_CYCLE_S", "600")),
    "slice_frac": float(os.environ.get("ODDS_SLICE_FRAC", "0.008")),
    "max_gross_frac": float(os.environ.get("ODDS_MAX_GROSS_FRAC", "0.15")),
    "price_lo": float(os.environ.get("ODDS_PRICE_LO", "0.90")),
    "price_hi": float(os.environ.get("ODDS_PRICE_HI", "0.997")),
    "exit_below": float(os.environ.get("ODDS_EXIT_BELOW", "0.80")),
    "min_liquidity": float(os.environ.get("ODDS_MIN_LIQUIDITY", "50000")),
    "max_end_days": float(os.environ.get("ODDS_MAX_END_DAYS", "45")),
    "orders_per_cycle": int(os.environ.get("ODDS_ORDERS_PER_CYCLE", "2")),
}


def http_json(url, key=None, body=None):
    # gzip matters: the full instruments list is ~90 KB and plain
    # identity responses through some proxies arrive truncated.
    headers = dict(UA, **{"Accept-Encoding": "gzip"})
    if key:
        headers["Authorization"] = "Bearer " + key
    data = json.dumps(body).encode() if body is not None else None
    if data:
        headers["Content-Type"] = "application/json"
    last = None
    for attempt in range(8):
        req = urllib.request.Request(
            url, data=data, headers=headers,
            method="POST" if data else "GET")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw)
        except urllib.error.HTTPError as exc:
            if exc.code not in (429, 502, 503, 504):
                raise
            last = exc
        except (ConnectionError, TimeoutError, http.client.IncompleteRead,
                urllib.error.URLError) as exc:
            last = exc
        time.sleep(min(30, 3 * (2 ** attempt)))
    raise last


def load_state():
    try:
        with open(CFG["state_path"]) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {"counter": 0, "peak_equity": 0.0}


def save_state(state):
    tmp = CFG["state_path"] + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(state, fh)
    os.replace(tmp, CFG["state_path"])


def parse_ts(text):
    try:
        return datetime.fromisoformat(
            str(text).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return None


def contracts(key):
    """Listed open prediction contracts with reference prices attached."""
    page = http_json(
        API + "/v1/instruments?asset_class=prediction"
              "&resolution_status=open", key=key)
    items = page.get("items") or []
    symbols = [it["symbol"] for it in items if it.get("tradable")]
    slug_of = {}
    for i in range(0, len(symbols), 50):
        chunk = symbols[i:i + 50]
        query = urllib.parse.quote(",".join(chunk), safe=",")
        markets = http_json(API + "/v1/markets?symbols=" + query, key=key)
        for m in markets.get("items") or []:
            slug_of[m["symbol"]] = m["url"].rstrip("/").split("/")[-1]
    slugs = sorted(set(slug_of.values()))
    gamma = {}

    def fetch_gamma(chunk):
        query = "&".join("slug=" + urllib.parse.quote(s) for s in chunk)
        return http_json(GAMMA + "/markets?" + query) or []

    chunks = [slugs[i:i + 13] for i in range(0, len(slugs), 13)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        for rows in pool.map(fetch_gamma, chunks):
            for m in rows:
                gamma[m["slug"]] = m
    out = []
    for it in items:
        slug = slug_of.get(it["symbol"])
        m = gamma.get(slug or "")
        if not m or m.get("closed"):
            continue
        outcomes = json.loads(m.get("outcomes") or "[]")
        prices = [float(p) for p in json.loads(m.get("outcomePrices") or "[]")]
        side = str(it.get("outcome_side") or "").lower()
        price = None
        for name, p in zip(outcomes, prices):
            if name.lower() == side:
                price = p
        if price is None:
            continue
        out.append({
            "symbol": it["symbol"],
            "event_id": it.get("event_id") or slug,
            "price": price,
            "liquidity": float(m.get("liquidity") or 0),
            "end_ts": parse_ts(m.get("endDate")),
            "min_qty": float(it.get("min_qty") or 5),
        })
    return out


def positions(key):
    data = http_json(API + "/v1/positions", key=key)
    items = []
    if isinstance(data, dict):
        items = data.get("items") or data.get("positions") or []
    elif isinstance(data, list):
        items = data
    out = {}
    for pos in items or []:
        qty = 0.0
        for field in ("qty", "quantity", "size", "position_qty", "amount"):
            if pos.get(field) is not None:
                qty = float(pos[field])
                break
        if qty != 0 and pos.get("symbol"):
            out[pos["symbol"]] = qty
    return out


def place(key, state, symbol, side, qty, limit_price):
    qty = int(qty / 0.01) * 0.01  # venue quantity increment
    if qty <= 0:
        raise ValueError(f"qty below increment for {symbol}")
    state["counter"] += 1
    n = state["counter"]
    tag = f"mf1.{CFG['commit8']}.{n}" if CFG["commit8"] else f"odds-{n}"
    body = {
        "client_order_id": tag,
        "symbol": symbol,
        "asset_class": "prediction",
        "side": side,
        "qty": f"{qty:.2f}",
        "type": "limit",
        "limit_price": f"{limit_price:.3f}",
        "time_in_force": "gtc",
    }
    result = http_json(API + "/v1/orders", key=key, body=body)
    save_state(state)
    return result


def cycle(key, state):
    account = http_json(API + "/v1/account", key=key)
    equity = float(account.get("equity") or 100000)
    state["peak_equity"] = max(state.get("peak_equity", 0.0), equity)
    held = positions(key)
    book = contracts(key)
    by_symbol = {c["symbol"]: c for c in book}
    now = time.time()
    horizon = now + CFG["max_end_days"] * 86400

    # Exit broken theses first: a favourite that stopped being one.
    for symbol, qty in sorted(held.items()):
        c = by_symbol.get(symbol)
        if c and qty > 0 and c["price"] < CFG["exit_below"]:
            print(f"exit {symbol} qty={qty:.2f} ref={c['price']:.3f} "
                  f"below {CFG['exit_below']}", flush=True)
            try:
                place(key, state, symbol, "sell", qty,
                      max(0.001, c["price"] - 0.01))
            except Exception as exc:
                print(f"sell {symbol} refused: {exc}", flush=True)

    gross = sum(abs(q) * by_symbol[s]["price"]
                for s, q in held.items() if s in by_symbol)
    held_events = {by_symbol[s]["event_id"] for s in held if s in by_symbol}
    candidates = [
        c for c in book
        if CFG["price_lo"] <= c["price"] <= CFG["price_hi"]
        and c["liquidity"] >= CFG["min_liquidity"]
        and c["end_ts"] and now < c["end_ts"] <= horizon
        and c["symbol"] not in held
        and c["event_id"] not in held_events
    ]
    # Best yield per unit of tail first: highest price, then liquidity.
    candidates.sort(key=lambda c: (-c["price"], -c["liquidity"]))
    placed = 0
    for c in candidates:
        if placed >= CFG["orders_per_cycle"]:
            break
        slice_usd = CFG["slice_frac"] * equity
        if gross + slice_usd > CFG["max_gross_frac"] * equity:
            break
        qty = slice_usd / c["price"]
        if qty < c["min_qty"]:
            continue
        limit = min(CFG["price_hi"] + 0.003, c["price"] + 0.01)
        print(f"buy {c['symbol']} qty={qty:.2f} ref={c['price']:.3f} "
              f"limit={limit:.3f} liq={c['liquidity']:.0f}", flush=True)
        try:
            place(key, state, c["symbol"], "buy", qty, limit)
            gross += slice_usd
            held_events.add(c["event_id"])
            placed += 1
        except Exception as exc:
            print(f"order {c['symbol']} refused: {exc}", flush=True)
    save_state(state)
    print(f"cycle done equity={equity:.2f} held={len(held)} "
          f"gross~${gross:.0f} candidates={len(candidates)} "
          f"placed={placed}", flush=True)


def grader_mode():
    here = os.path.dirname(os.path.abspath(__file__))
    os.makedirs("/output", exist_ok=True)
    shutil.copyfile(os.path.join(here, "PREDICTED.json"),
                    "/output/PREDICTED.json")
    print("PREDICTED.json copied to /output/PREDICTED.json")


def main():
    key = os.environ.get("PREDICTED_API_KEY", "")
    if not key:
        grader_mode()
        return 0
    state = load_state()
    while True:
        print(f"cycle start {time.strftime('%FT%TZ', time.gmtime())}",
              flush=True)
        try:
            cycle(key, state)
        except Exception as exc:
            print(f"cycle error: {exc}", flush=True)
        if CFG["deadline"] and time.time() > CFG["deadline"]:
            print("deadline reached, stopping", flush=True)
            return 0
        time.sleep(CFG["cycle_s"])


if __name__ == "__main__":
    sys.exit(main())
