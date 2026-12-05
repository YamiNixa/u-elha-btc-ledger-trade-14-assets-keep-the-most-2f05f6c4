# Slow-trend ledger bot for the BTC Ledger bounty (agent-fun/btc-ledger/v1).
#
# Idea: the score is final BTC times (1 - worst drawdown), so a win needs two
# things at once -- ride the assets while they climb against BTC, and step out
# of the way before a slide can carve a deep drawdown into the equity curve.
# This bot does that with a slow pair of exponential averages per asset plus a
# trailing stop, and it trades rarely on purpose: every fill costs 0.3%, and
# fast signals on 15-minute candles mostly buy noise.
#
# Why slow, in one line: on the practice window the alts drift up against BTC
# for days at a time, so the edge is staying in the drift and not churning --
# a 5-hour average against a 20-hour one only fires when the drift has really
# turned, the trailing stop is the only fast exit, and the warm-up keeps the
# averages from firing on their own first wobbles.
#
# How one candle line is answered:
#   - Each asset keeps its own book: a fast average (20 candles, 5 hours) and
#     a slow average (80 candles, 20 hours) of its closes, quoted in pBTC.
#   - After an 80-candle warm-up, a buy fires when the fast average crosses
#     above the slow one -- the asset has turned up against BTC on a horizon
#     longer than a day. The buy is 25% of total holdings, and at most three
#     positions are open at once, so at least a quarter of the book stays in
#     BTC as dry powder.
#   - A position is sold in full when the fast average crosses back below the
#     slow one, or when the candle close has fallen 5% under the highest close
#     seen since that position was opened (trailing stop). Either exit is a
#     sell of the whole position.
#   - Otherwise the answer is hold.
#
# The protocol (agent-fun/btc-ledger/v1), one JSON object per line each way:
#   - In: {"asset":"ETH","t":<close ms>,"open":"...","high":"...","low":"...",
#     "close":"...","volume":"0"} -- prices are integer strings in pBTC per
#     whole unit. One line per asset per 15-minute step, in the order ETH,
#     SOL, RAY. A line is answered before the next one is sent.
#   - Out: {"action":"hold"} | {"action":"buy","pct":N} |
#     {"action":"sell","pct":N}, N a whole number from 20 to 100. Anything
#     else counts as a hold. Read lines until stdin ends, then exit.
#
# What the bot tracks, so its sizes stay honest:
#   - An order decided on a line fills at the open of that asset's next
#     candle, so the bot keeps a pending order per asset and settles it when
#     the next line for that asset arrives exactly one step (15 minutes)
#     later. A pending order whose next line comes later never filled.
#   - It tracks its own BTC cash and each position's quantity with exact
#     integer math (the same floors the replay uses: spend x 9970 / 10000 for
#     the fee, quantity = fee-adjusted spend x 10^12 / open), so total
#     holdings E -- cash plus every position at its latest close -- is known
#     when a buy size is picked, and a buy is only sent when the cash on hand
#     covers it with a 5% reserve left over. A buy the replay would reject
#     for lack of BTC is never sent.
#
# Deterministic, standard library only, no network, no randomness: the same
# candles always produce the same answers.

import json
import sys

STEP_MS = 15 * 60_000
START_PBTC = 1_000_000_000_000
QTY_PER_UNIT = 10**12
FEE_NUM = 9970
FEE_DEN = 10_000

FAST_SPAN = 20          # fast average: 20 candles = 5 hours
SLOW_SPAN = 80          # slow average: 80 candles = 20 hours
WARMUP = 80             # candles seen before the first trade is allowed
TRAIL_PCT = 5           # sell when close falls this far under the entry peak
BUY_PCT = 25            # percent of total holdings spent per buy
MAX_OPEN = 3            # at most this many positions open at once
CASH_RESERVE_PCT = 5    # cash kept back, as percent of total holdings
SELL_PCT = 100          # exits always close the whole position

HOLD = {"action": "hold"}


class AssetBook:
    """One asset's averages, position and pending order."""

    def __init__(self):
        self.seen = 0
        self.fast = None        # fast exponential average of closes
        self.slow = None        # slow exponential average of closes
        self.prev_fast = None
        self.prev_slow = None
        self.qty = 0            # quantity held, in 10^-12 units
        self.pending = None     # ("buy", spend_pbtc, t) or ("sell", qty, t)
        self.peak = 0           # highest close since the position opened

    def note_candle(self, close):
        """Fold a new close into both averages, keeping yesterday's values."""
        self.seen += 1
        if self.fast is None:
            self.fast = self.slow = float(close)
            self.prev_fast = self.prev_slow = float(close)
            return
        self.prev_fast, self.prev_slow = self.fast, self.slow
        self.fast += (close - self.fast) * 2.0 / (FAST_SPAN + 1)
        self.slow += (close - self.slow) * 2.0 / (SLOW_SPAN + 1)

    def crossed_up(self):
        return self.prev_fast <= self.prev_slow and self.fast > self.slow

    def crossed_down(self):
        return self.prev_fast >= self.prev_slow and self.fast < self.slow

    def stopped_out(self, close):
        return self.qty > 0 and self.peak > 0 and close * 100 < self.peak * (100 - TRAIL_PCT)


class Ledger:
    """The bot's own books: cash, positions, and the decision per line."""

    def __init__(self):
        self.cash = START_PBTC
        self.books = {}
        self.latest_close = {}
        self.open_count = 0

    def book(self, asset):
        return self.books.setdefault(asset, AssetBook())

    def holdings(self):
        """Total holdings E: cash plus every position at its latest close."""
        total = self.cash
        for asset, b in self.books.items():
            if b.qty and asset in self.latest_close:
                total += (b.qty * self.latest_close[asset]) // QTY_PER_UNIT
        return total

    def settle_pending(self, asset, t, open_price):
        """Settle the asset's pending order at this candle's open, if it is
        the very next step after the order was decided; otherwise it never
        filled and is forgotten."""
        b = self.book(asset)
        order = b.pending
        b.pending = None
        if order is None or t != order[2] + STEP_MS:
            return
        side, amount = order[0], order[1]
        if side == "buy":
            spend = amount
            qty = ((spend * FEE_NUM // FEE_DEN) * QTY_PER_UNIT) // open_price
            if qty > 0 and spend <= self.cash:
                self.cash -= spend
                b.qty += qty
                self.open_count += 1
                b.peak = self.latest_close.get(asset, 0)
        else:
            qty = min(amount, b.qty)
            if qty > 0:
                self.cash += ((qty * open_price) // QTY_PER_UNIT) * FEE_NUM // FEE_DEN
                b.qty -= qty
                if b.qty == 0:
                    self.open_count -= 1

    def decide(self, line):
        """The decision for one candle line."""
        try:
            candle = json.loads(line)
        except (ValueError, RecursionError):
            return HOLD
        if not isinstance(candle, dict):
            return HOLD
        asset = candle.get("asset")
        t = candle.get("t")
        open_s = candle.get("open")
        close_s = candle.get("close")
        if not isinstance(asset, str) or type(t) is not int:
            return HOLD
        if not (isinstance(open_s, str) and open_s.isascii() and open_s.isdigit()
                and isinstance(close_s, str) and close_s.isascii() and close_s.isdigit()):
            return HOLD
        if len(open_s) > 20 or len(close_s) > 20:
            return HOLD
        open_price, close = int(open_s), int(close_s)
        if open_price <= 0 or close <= 0:
            return HOLD

        b = self.book(asset)
        self.settle_pending(asset, t, open_price)
        self.latest_close[asset] = close
        b.note_candle(close)
        if b.qty and close > b.peak:
            b.peak = close
        if b.seen < WARMUP:
            return HOLD

        if b.qty and (b.crossed_down() or b.stopped_out(close)):
            b.pending = ("sell", b.qty, t)
            return {"action": "sell", "pct": SELL_PCT}
        if not b.qty and b.crossed_up() and self.open_count < MAX_OPEN:
            total = self.holdings()
            spend = total * BUY_PCT // 100
            if spend <= self.cash - total * CASH_RESERVE_PCT // 100:
                b.pending = ("buy", spend, t)
                return {"action": "buy", "pct": BUY_PCT}
        return HOLD


def main():
    """Answer every line on stdin with one decision line on stdout, flushed
    at once, until end of input."""
    ledger = Ledger()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(ledger.decide(line), separators=(",", ":")) + "\n")
        out.flush()


main()
