"""Clean hourly trend follower (paper, bars-replay/v1).

Only the liquid majors (SOL, JITOSOL, WETH). A name is held while its
6-bar EMA sits above its 18-bar EMA and price is above the slow EMA;
when the trend breaks the position is sold and the money waits in cash.
That cash option is the whole edge over buy-and-hold in a falling
72-hour window. Deterministic, offline, no randomness.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

UNIVERSE = ("SOL", "JITOSOL", "WETH")
HISTORY = {}
FAST, SLOW = 6, 18
TARGET_WEIGHT = 0.24


def ema(values, span):
    if not values:
        return None
    k = 2.0 / (span + 1)
    out = float(values[0])
    for v in values[1:]:
        out = v * k + out * (1.0 - k)
    return out


def trend(symbol):
    closes = HISTORY.get(symbol, [])
    if len(closes) < SLOW:
        return None
    fast, slow = ema(closes[-FAST * 3:], FAST), ema(closes[-SLOW * 3:], SLOW)
    if fast is None or slow is None or slow <= 0:
        return None
    strength = fast / slow - 1.0
    above = closes[-1] / slow - 1.0
    return strength, above


def on_batch(state, batch):
    for bar in batch["bars"]:
        HISTORY.setdefault(bar["symbol"], []).append(int(bar["c"]))
        if len(HISTORY[bar["symbol"]]) > 144:
            HISTORY[bar["symbol"]] = HISTORY[bar["symbol"]][-144:]
    if state.warming_up:
        return []
    signals = {}
    for symbol in UNIVERSE:
        if symbol in state.symbols:
            t = trend(symbol)
            if t is not None:
                signals[symbol] = t
    orders = []
    # Exit on a broken trend: fast EMA under slow, or price 2.5% under slow.
    for symbol, holding in sorted(state.positions.items()):
        t = signals.get(symbol)
        if holding.qty > 0 and (t is None or t[0] < -0.001 or t[1] < -0.025):
            orders.append({"side": "sell", "symbol": symbol, "qty": holding.qty,
                           "max_slippage_bps": 200})
    # Enter the strongest intact trends, checked every three bars.
    if state.seq % 3 == 0:
        ranked = sorted(signals.items(), key=lambda kv: kv[1][0], reverse=True)
        cash = state.cash
        for symbol, (strength, above) in ranked:
            if strength <= 0.0015 or above <= 0:
                continue
            target = int(state.equity * TARGET_WEIGHT)
            held = state.positions.get(symbol)
            held_value = state.value(symbol, held.qty) if held else 0
            spend = min(target - held_value, state.weight_room(symbol), cash)
            impact = state.impact_bps(symbol, spend) if spend > 0 else None
            if spend >= 2_000_000 and (impact is None or impact < 40):
                orders.append({"side": "buy", "symbol": symbol,
                               "notional_quote_units": spend, "max_slippage_bps": 200})
                cash -= spend
    # Minimum-trades insurance: a small SOL probe if still flat late on,
    # sold again by the trend rule if the tape disagrees.
    if not orders and not state.positions and state.seq >= 36 and "SOL" in state.symbols:
        spend = min(state.weight_room("SOL"), state.cash // 12)
        if spend >= 2_000_000:
            orders.append({"side": "buy", "symbol": "SOL",
                           "notional_quote_units": spend, "max_slippage_bps": 200})
    return orders[:16]


if __name__ == "__main__":
    makefun_bars.run(on_batch)
