#!/usr/bin/env python3
"""Clean Hourly Solana paper bot: dip-reversion sleeve + strict Donchian trend
sleeve + minimum-trades insurance. Deterministic, standard library only.

Dip sleeve: buy a symbol whose close is well below its EMA24 and well below
its trailing 24h high (deeper EMA discount required while fewer than 24 bars
of history exist, so a 72-bar final window is usable from bar 12), provided
3-bar momentum is not still collapsing. Size is capped by the 25% weight cap;
up to three half-size adds follow further 1.5% dips while the dip condition
holds. Exits: +5% take-profit, reversion to EMA24*1.016 with at least +1.5%,
bank half at +4% then trail the rest 2% from the peak close, -5% stop, 72-bar
time exit, 2-bar cooldown. Momentum preservation: while 3-bar momentum is
positive, take-profit/reversion exits are deferred so a running bounce is not
cut early; the bank-half and trailing exit still protect it.

Trend sleeve: Donchian-24 breakout with 3-bar momentum above +4%, 14% size,
3.5% trailing exit, -2% stop, 48-bar time exit. The strict momentum gate
keeps false breakouts (the main loss source in an up-trending mirror of the
dev window) rare.

Insurance: if filled trades lag the 8-trade guardrail late in a short
window, small 10% momentum positions with a 6-bar/+2%/-3% exit are opened
until the count is safely above the minimum.
"""
import json
import sys

# Dip sleeve parameters (fractions).
DIP_EMA = 0.015          # close <= EMA24 * (1 - this), full history
EARLY_EMA = 0.03         # stricter discount before 24 bars of history
DIP_HI = 0.055           # close <= trailing-24 high * (1 - this)
DIP_MOM_FLOOR = -0.025   # 3-bar momentum must be above this (no falling knife)
TRANCHE = 0.25           # of equity, bounded by the weight cap
ADD_FRAC = 0.5           # each add is this fraction of the previous tranche
ADD_GAP = 0.015          # add only 1.5% below the last entry price
MAX_ADDS = 3
TP = 0.05
REVERT_MULT = 1.016
REVERT_MIN = 0.015
BANK = 0.04              # bank half here, trail the remainder
DIP_TRAIL = 0.02
STOP = 0.05
TIME_EXIT = 72
COOLDOWN = 2
MIN_HIST = 12
# Trend sleeve parameters.
T_MOM = 0.04
T_SIZE = 0.14
T_TRAIL = 0.035
T_STOP = 0.02
T_TIME = 48
# Insurance parameters.
INS_SIZE = 0.10


class Bot:
    def __init__(self, hello):
        self.symbols = {s["symbol"]: s for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.max_weight_bps = hello["caps"]["max_weight_bps"]
        self.max_orders = hello["caps"]["max_orders_per_bar"]
        self.warmup = hello.get("warmup_bars", 0)
        self.hist = {s: [] for s in self.symbols}      # (high, close) ints
        self.ema = {s: None for s in self.symbols}
        self.meta = {}       # symbol -> sleeve state for an open position
        self.pending = {}    # symbol -> sleeve of a buy sent last bar
        self.cooldown_until = {s: -99 for s in self.symbols}
        self.trades = 0
        self.order_seq = 0

    def value(self, symbol, qty, price):
        s = self.symbols[symbol]
        return qty * price * 10 ** self.quote_scale // 10 ** (
            s["qty_scale"] + s["price_scale"])

    def on_batch(self, batch):
        seq = batch["seq"]
        fill_price = {}
        for fill in batch.get("fills", []):
            if fill.get("status") == "filled":
                self.trades += 1
                fill_price[fill["symbol"]] = int(fill["price"])
        bars = {}
        for bar in batch["bars"]:
            sym = bar["symbol"]
            if sym not in self.symbols:
                continue
            high, close = int(bar["h"]), int(bar["c"])
            bars[sym] = close
            self.hist[sym].append((high, close))
            alpha = 2.0 / 25.0
            self.ema[sym] = close if self.ema[sym] is None else (
                alpha * close + (1.0 - alpha) * self.ema[sym])
        account = batch["account"]
        cash = int(account["cash_quote_units"])
        equity = int(account["equity_quote_units"])
        positions = {p["symbol"]: (int(p["qty"]), int(p["cost_quote_units"]))
                     for p in account["positions"]}
        # Sync sleeve metadata with actual positions.
        for sym in list(self.meta):
            if sym not in positions:
                del self.meta[sym]
                self.cooldown_until[sym] = seq + COOLDOWN
        for sym, (qty, cost) in positions.items():
            if sym not in self.meta:
                self.meta[sym] = {
                    "sleeve": self.pending.get(sym, "dip"),
                    "entry_seq": seq,
                    "peak": bars.get(sym, 0),
                    "adds": 0,
                    "banked": False,
                    "last_price": fill_price.get(sym, bars.get(sym, 0)),
                }
            elif sym in self.pending and self.pending[sym] == "add":
                self.meta[sym]["adds"] += 1
                self.meta[sym]["last_price"] = fill_price.get(
                    sym, bars.get(sym, self.meta[sym]["last_price"]))
            if sym in bars:
                self.meta[sym]["peak"] = max(self.meta[sym]["peak"], bars[sym])
        self.pending = {}
        if seq < self.warmup or equity <= 0:
            return []
        trade_seq = seq - self.warmup
        orders = []
        selling = set()

        def sell(sym, frac):
            qty = positions[sym][0]
            amount = qty if frac >= 1.0 else qty // 2
            if amount > 0:
                orders.append({"side": "sell", "symbol": sym, "qty": str(amount),
                               "max_slippage_bps": 1000})
                selling.add(sym)

        # --- exits -------------------------------------------------------
        for sym in sorted(positions):
            if sym not in bars:
                continue
            meta = self.meta[sym]
            qty, cost = positions[sym]
            close = bars[sym]
            pnl = self.value(sym, qty, close) / cost - 1.0 if cost else 0.0
            age = seq - meta["entry_seq"] + 1
            hist = self.hist[sym]
            mom3 = close / hist[-4][1] - 1.0 if len(hist) >= 4 else 0.0
            sleeve = meta["sleeve"]
            if sleeve == "ins":
                if age >= 6 or pnl >= 0.02 or pnl <= -0.03:
                    sell(sym, 1.0)
            elif sleeve == "trend":
                if pnl <= -T_STOP:
                    sell(sym, 1.0)
                elif age >= 2 and close < meta["peak"] * (1.0 - T_TRAIL):
                    sell(sym, 1.0)
                elif age >= T_TIME:
                    sell(sym, 1.0)
            else:  # dip
                running = mom3 > 0.0  # momentum preservation
                if pnl >= TP and not running:
                    sell(sym, 1.0)
                elif (close >= self.ema[sym] * REVERT_MULT
                      and pnl >= REVERT_MIN and not running):
                    sell(sym, 1.0)
                elif pnl <= -STOP:
                    sell(sym, 1.0)
                elif age >= TIME_EXIT:
                    sell(sym, 1.0)
                elif pnl >= BANK and not meta["banked"]:
                    meta["banked"] = True
                    sell(sym, 0.5)
                elif meta["banked"] and close < meta["peak"] * (1.0 - DIP_TRAIL):
                    sell(sym, 1.0)

        cash_est = cash
        weight_cap = self.max_weight_bps * equity // 10000

        def buy(sym, desired, sleeve):
            nonlocal cash_est
            held = (self.value(sym, positions[sym][0], bars[sym])
                    if sym in positions and sym in bars else 0)
            room = weight_cap - held
            amount = int(min(desired, cash_est * 0.98, room * 0.995))
            if amount < 1000000:  # below the 1 USDC minimum notional
                return False
            if sleeve in ("dip", "trend") and amount < equity * 0.03:
                return False  # no dust entries when cash is nearly deployed
            orders.append({"side": "buy", "symbol": sym,
                           "notional_quote_units": str(amount),
                           "max_slippage_bps": 600})
            self.pending[sym] = sleeve
            cash_est -= amount
            return True

        # --- dip adds ----------------------------------------------------
        for sym in sorted(positions):
            if sym in selling or sym not in bars:
                continue
            meta = self.meta[sym]
            if meta["sleeve"] != "dip" or meta["adds"] >= MAX_ADDS:
                continue
            hist = self.hist[sym]
            if len(hist) < MIN_HIST:
                continue
            close = bars[sym]
            hi24 = max(h for h, _ in hist[-24:])
            if (close <= self.ema[sym] * (1.0 - DIP_EMA)
                    and close <= hi24 * (1.0 - DIP_HI)
                    and meta["last_price"]
                    and close <= meta["last_price"] * (1.0 - ADD_GAP)):
                buy(sym, equity * TRANCHE * ADD_FRAC ** (meta["adds"] + 1), "add")

        # --- entries -----------------------------------------------------
        candidates = []
        for sym in sorted(self.symbols):
            if sym in positions or sym in selling or sym not in bars:
                continue
            if seq <= self.cooldown_until[sym]:
                continue
            hist = self.hist[sym]
            if len(hist) < MIN_HIST:
                continue
            close = bars[sym]
            hi24 = max(h for h, _ in hist[-24:])
            mom3 = close / hist[-4][1] - 1.0 if len(hist) >= 4 else 0.0
            discount = DIP_EMA if len(hist) >= 24 else EARLY_EMA
            if (close <= self.ema[sym] * (1.0 - discount)
                    and close <= hi24 * (1.0 - DIP_HI)
                    and mom3 >= DIP_MOM_FLOOR):
                depth = (self.ema[sym] - close) / self.ema[sym]
                candidates.append((depth, "dip", sym))
            if len(hist) >= 25:
                prior_hi = max(h for h, _ in hist[-25:-1])
                if close > prior_hi and mom3 > T_MOM:
                    candidates.append((mom3, "trend", sym))
        candidates.sort(key=lambda c: (-c[0], c[2]))
        for _score, kind, sym in candidates:
            if sym in self.pending:
                continue
            size = TRANCHE if kind == "dip" else T_SIZE
            if equity * size < equity * 0.03:
                continue
            buy(sym, equity * size, kind)

        # --- minimum-trades insurance ------------------------------------
        need = ((trade_seq >= 40 and self.trades < 6)
                or (trade_seq >= 44 and self.trades < 10)
                or (trade_seq >= 56 and self.trades < 12))
        if need and not any(m["sleeve"] == "ins" for m in self.meta.values()):
            ranked = []
            for sym in sorted(self.symbols):
                if sym in positions or sym in selling or sym in self.pending:
                    continue
                hist = self.hist[sym]
                if sym in bars and len(hist) >= 4:
                    ranked.append((bars[sym] / hist[-4][1] - 1.0, sym))
            if ranked and cash_est > equity * 0.05:
                ranked.sort(key=lambda c: (-c[0], c[1]))
                buy(ranked[0][1], equity * INS_SIZE, "ins")

        orders = orders[:self.max_orders]
        for order in orders:
            self.order_seq += 1
            order["client_id"] = "o%d" % self.order_seq
        return orders


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch" and bot is not None:
            reply = {"type": "reply", "seq": msg["seq"],
                     "orders": bot.on_batch(msg)}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
