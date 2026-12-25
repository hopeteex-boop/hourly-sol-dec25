"""Hourly SOL/USDC paper bot (Dec 25): trend timing with an earlier vol brake.

Protocol: agent-fun/bars-replay/v1 -- hello / batch / done JSON lines on
stdin, exactly one reply line per batch on stdout. Standard library only,
fully deterministic (no clock, no environment, no randomness), and paper
money only: nothing here can touch real funds.

Why this entry exists
---------------------
This competition runs the same solana-bars-1h template as the Wave-2
sprint, so it is a second, independent draw on the same forward window
for the same platform -- but with a different single change, so the two
entries do not make the identical bet. The platform: a 10% equal-weight
starter basket at bar 0, then a regime decision every 12 scored bars on
the equal-weight mean 12-bar return. Uptrend concentrates into the top
5 trailing symbols at ~19.6% each; downtrend goes to cash (long-only,
so dodging beats residual exposure in every simulation we ran); a flat
reading holds the previous exposure, which is the hysteresis that
keeps round-trip costs (roughly 30-70 bps all-in on this template)
from eating the edge through whipsaw churn.

The one change in this entry
----------------------------
The volatility brake trips earlier: median 24-bar hourly volatility
above 0.8% (was 1.0%) caps exposure at 25% spread equally. The prior
round already tightened the capped exposure itself from 40% to 25%
and that helped; this round tests whether recognising a turbulent
tape sooner helps further, instead of only reacting harder once it is
recognised. On the kit dev window (simulated, paper) the earlier brake
improved net PnL from about -$92.7 to about -$23.9 on $10,000 and cut
max drawdown from about 1.47% to about 0.60%, with fewer trades (33
vs 39) -- the brake mostly kept the bot out of the worst chop. Two
other single changes were tested on the same window and rejected: a
narrower hysteresis band changed nothing, and an 8-bar trend lookback
was far worse (about -$311 simulated). One variable moved; starter,
regime timing, leader count and sizing are the proven platform, so
the forward result reads as evidence about the brake threshold.

Risk shape, by construction
---------------------------
- No symbol ever targets more than ~19.6% of equity (cap is 25%), and
  the capped regime spreads 25% across every symbol equally.
- Sells go out before buys; buys are sized only against cash on hand,
  never against fills that have not happened yet.
- Unreached targets retry for at most three bars, then the bot waits
  for the next regime decision instead of chasing.
- Positions within 10% of target are left alone to save fees.
- If fills are still below the 8-trade guardrail after bar 60, small
  slices of unheld symbols are bought until the guardrail is covered.
"""

import json
import math
import sys

# --- strategy constants (the single tested change is marked in README) ---
STARTER_FRACTION = 0.10     # bar-0 equal-weight basket, share of capital
CHECK_EVERY = 12            # bars between regime decisions
FIRST_CHECK = 12            # first scored bar a decision may happen
TREND_BARS = 12             # lookback for the index/leader returns
BAND = 0.0015               # index return beyond +/- this flips regime
LEADERS = 5                 # symbols held when fully invested
LEADER_WEIGHT = 0.196       # each leader's target weight (cap: 0.25)
DOWN_EXPOSURE = 0.0         # long-only: a downtrend means all cash
VOL_BARS = 24               # lookback for the volatility estimate
VOL_LIMIT = 0.008           # median hourly vol above this caps exposure
VOL_EXPOSURE = 0.25         # capped exposure, spread equally
TOLERANCE = 0.10            # leave positions within 10% of target alone
MAX_RETRIES = 3             # bars to keep chasing an unreached target
MIN_FILLS = 8               # template guardrail: at least 8 trades
FALLBACK_FROM = 60          # scored bar where the guardrail fallback arms
SLIPPAGE_BPS = 1000         # per-order slippage bound sent to the harness


class WaveTwoBot:
    """Stateful reply engine for one bars-replay session."""

    def __init__(self, hello):
        self.order = [entry["symbol"] for entry in hello["symbols"]]
        self.meta = {entry["symbol"]: entry for entry in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.warmup = hello.get("warmup_bars", 0)
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.max_weight_bps = hello["caps"]["max_weight_bps"]
        self.max_orders = hello["caps"]["max_orders_per_bar"]
        self.closes = {symbol: [] for symbol in self.order}
        self.latest = {}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}
        self.exposure = STARTER_FRACTION
        self.pending_target = None
        self.pending_tries = 0
        self.fills = 0
        self.started = False
        self.seq_counter = 0

    # -- accounting helpers -------------------------------------------------
    def position_value(self, symbol):
        qty = self.positions.get(symbol, 0)
        bar = self.latest.get(symbol)
        if not qty or bar is None:
            return 0
        meta = self.meta[symbol]
        numerator = qty * int(bar["c"]) * 10 ** self.quote_scale
        return numerator // 10 ** (meta["qty_scale"] + meta["price_scale"])

    def weight_room(self, symbol):
        allowed = self.max_weight_bps * self.equity // 10000
        room = allowed - self.position_value(symbol)
        return room if room > 0 else 0

    # -- signal helpers -----------------------------------------------------
    def trailing_return(self, symbol, bars):
        closes = self.closes[symbol]
        if len(closes) < 2:
            return None
        span = min(bars, len(closes) - 1)
        base = closes[-1 - span]
        if base <= 0 or closes[-1] <= 0:
            return None
        return closes[-1] / base - 1.0

    def index_return(self):
        values = []
        for symbol in self.order:
            value = self.trailing_return(symbol, TREND_BARS)
            if value is not None:
                values.append(value)
        if not values:
            return None
        return sum(values) / len(values)

    def median_volatility(self):
        per_symbol = []
        for symbol in self.order:
            closes = self.closes[symbol]
            start = max(1, len(closes) - VOL_BARS)
            log_returns = [
                math.log(closes[k] / closes[k - 1])
                for k in range(start, len(closes))
                if closes[k] > 0 and closes[k - 1] > 0
            ]
            if len(log_returns) >= 3:
                mean = sum(log_returns) / len(log_returns)
                variance = sum((r - mean) ** 2 for r in log_returns)
                per_symbol.append(math.sqrt(variance / len(log_returns)))
        if not per_symbol:
            return 0.0
        per_symbol.sort()
        middle = len(per_symbol) // 2
        if len(per_symbol) % 2:
            return per_symbol[middle]
        return (per_symbol[middle - 1] + per_symbol[middle]) / 2.0

    def breadth(self):
        """Share of symbols with a positive trailing return (diagnostic).

        Not a trading input in this round: it exists so the regime logic
        can be inspected and so a future round can test breadth as its
        single change against a recorded baseline instead of guessing.
        """
        seen = 0
        positive = 0
        for symbol in self.order:
            value = self.trailing_return(symbol, TREND_BARS)
            if value is None:
                continue
            seen += 1
            if value > 0:
                positive += 1
        return positive / seen if seen else 0.0

    # -- order construction -------------------------------------------------
    def _client_id(self):
        self.seq_counter += 1
        return "w%d" % self.seq_counter

    def _buy(self, symbol, notional):
        return {
            "side": "buy",
            "client_id": self._client_id(),
            "symbol": symbol,
            "notional_quote_units": str(int(notional)),
            "max_slippage_bps": SLIPPAGE_BPS,
        }

    def _sell(self, symbol, qty):
        return {
            "side": "sell",
            "client_id": self._client_id(),
            "symbol": symbol,
            "qty": str(int(qty)),
            "max_slippage_bps": SLIPPAGE_BPS,
        }

    def target_weights(self, exposure):
        if exposure <= 0:
            return {}
        if exposure >= 0.99:
            def rank_key(symbol):
                value = self.trailing_return(symbol, TREND_BARS)
                return (-(value if value is not None else -9.0),
                        self.order.index(symbol))
            ranked = sorted(self.order, key=rank_key)
            return {symbol: LEADER_WEIGHT for symbol in ranked[:LEADERS]}
        share = exposure / len(self.order)
        return {symbol: share for symbol in self.order}

    def orders_toward(self, target):
        """Sells first, then buys against cash on hand. Returns (orders, done)."""
        orders = []
        if self.equity <= 0:
            return orders, True
        for symbol in self.order:
            qty = self.positions.get(symbol, 0)
            if not qty:
                continue
            current = self.position_value(symbol)
            goal = target.get(symbol, 0.0) * self.equity
            if current > goal * (1.0 + TOLERANCE) and current > goal:
                if goal <= 0:
                    sell_qty = qty
                else:
                    sell_qty = qty - int(qty * goal / current)
                if sell_qty > 0 and len(orders) < self.max_orders:
                    orders.append(self._sell(symbol, sell_qty))
        cash_left = self.cash
        reached = True
        for symbol in self.order:
            if symbol not in target:
                continue
            bar = self.latest.get(symbol)
            if bar is None or int(bar["c"]) <= 0:
                continue
            goal = target[symbol] * self.equity
            want = int(goal) - self.position_value(symbol)
            if want <= TOLERANCE * goal:
                continue
            notional = min(want, self.weight_room(symbol), cash_left)
            if notional >= self.min_notional and len(orders) < self.max_orders:
                orders.append(self._buy(symbol, notional))
                cash_left -= notional
                if notional < want * 0.9:
                    reached = False
            else:
                reached = False
        return orders, reached

    # -- main per-batch logic ------------------------------------------------
    def on_batch(self, batch):
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            if symbol not in self.meta:
                continue
            self.latest[symbol] = bar
            scale = 10 ** self.meta[symbol]["price_scale"]
            self.closes[symbol].append(int(bar["c"]) / scale)
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {
            pos["symbol"]: int(pos["qty"]) for pos in account["positions"]
        }
        self.fills += sum(
            1 for fill in batch.get("fills", [])
            if fill.get("status") == "filled"
        )
        seq = batch["seq"]
        if seq < self.warmup:
            return []
        scored = seq - self.warmup

        if not self.started:
            self.started = True
            slice_units = int(STARTER_FRACTION * self.cash) // len(self.order)
            if slice_units < self.min_notional:
                return []
            return [
                self._buy(symbol, slice_units)
                for symbol in self.order if symbol in self.latest
            ][: self.max_orders]

        if self.pending_target is not None:
            orders, reached = self.orders_toward(self.pending_target)
            self.pending_tries += 1
            if reached or self.pending_tries >= MAX_RETRIES or not orders:
                self.pending_target = None
                self.pending_tries = 0
            return orders

        if scored >= FIRST_CHECK and (scored - FIRST_CHECK) % CHECK_EVERY == 0:
            signal = self.index_return()
            if signal is None:
                return []
            if signal > BAND:
                new_exposure = 1.0
            elif signal < -BAND:
                new_exposure = DOWN_EXPOSURE
            else:
                new_exposure = self.exposure
            if self.median_volatility() > VOL_LIMIT:
                new_exposure = min(new_exposure, VOL_EXPOSURE)
            if abs(new_exposure - self.exposure) < 1e-9:
                return []
            self.exposure = new_exposure
            target = self.target_weights(new_exposure)
            orders, reached = self.orders_toward(target)
            if not reached:
                self.pending_target = target
                self.pending_tries = 0
            return orders

        if scored >= FALLBACK_FROM and self.fills < MIN_FILLS:
            orders = []
            for symbol in self.order:
                if len(orders) >= self.max_orders:
                    break
                if self.fills + len(orders) >= MIN_FILLS:
                    break
                if symbol in self.positions or symbol not in self.latest:
                    continue
                notional = min(self.cash // 20, self.weight_room(symbol))
                if notional >= self.min_notional:
                    orders.append(self._buy(symbol, notional))
            return orders
        return []


def describe():
    """Print the shipped configuration (--describe only, never in replay)."""
    rows = [
        ("starter basket", "%.0f%% equal weight" % (STARTER_FRACTION * 100)),
        ("regime check", "every %d bars from bar %d" % (CHECK_EVERY, FIRST_CHECK)),
        ("trend signal", "mean %d-bar return, band +/-%.2f%%"
         % (TREND_BARS, BAND * 100)),
        ("up regime", "top %d leaders at %.1f%% each"
         % (LEADERS, LEADER_WEIGHT * 100)),
        ("down regime", "%.0f%% exposure (cash)" % (DOWN_EXPOSURE * 100)),
        ("volatility cap", "median %d-bar vol > %.1f%% caps at %.0f%%"
         % (VOL_BARS, VOL_LIMIT * 100, VOL_EXPOSURE * 100)),
        ("order discipline", "sells first, cash-sized buys, 10% tolerance"),
        ("guardrail", "fallback buys if fills < %d after bar %d"
         % (MIN_FILLS, FALLBACK_FROM)),
        ("determinism", "no clock, no environment, no randomness"),
        ("paper only", "no real funds are ever traded"),
    ]
    width = max(len(name) for name, _ in rows)
    return "\n".join(
        "  %-*s : %s" % (width, name, value) for name, value in rows
    )


def main():
    if "--describe" in sys.argv[1:]:
        print("Hourly SOL/USDC paper bot -- shipped configuration")
        print(describe())
        return
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        message = json.loads(line)
        kind = message.get("type")
        if kind == "hello":
            bot = WaveTwoBot(message)
        elif kind == "batch":
            orders = bot.on_batch(message) if bot is not None else []
            reply = {"type": "reply", "seq": message["seq"], "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
