"""cbBTC drift rider for make.fun btc-race-24h-20261201-1800.

A long-only bot on 1-minute CBBTC/USDC bars, starting from $1,000 of
paper money. Two sleeves share the account:

* Anchor sleeve (~$880): rides the short drift. It buys once the fast
  average sits above the slow average while the price holds above its
  60-bar average, and it only lets go on a genuine breakdown, 300 bps
  under the best close since it entered or 300 bps under its entry
  close. A full-size round trip costs roughly 26 bps (4 bps fee, 2 bps
  modelled slip, ~20 bps of pool impact across both legs), so the
  anchor trades rarely and lets the drift do the work. Every anchor
  buy leaves $120 of cash untouched, so a dart buy can never leave the
  cash stranded below a usable size.
* Dart sleeve (~$25): tiny add-ons on brief upward bursts. A burst is
  a 3-bar rise of at least the adaptive bar, which is the larger of
  6 bps and the mean absolute 1-bar move of the last 30 bars, so the
  bar rises with the noise instead of chasing it. Darts leave at
  +15 bps, -10 bps, after 10 bars, or when the fast average falls back
  under the slow one. When the trade count falls behind a pace of 28
  trades per 240 bars by more than 3, a filler dart is allowed on a
  smaller 3 bps burst with quicker exits (+10/-8 bps, 6 bars), except
  in a clear downtrend, so the bot keeps trading even in flat tapes.

A one-time fallback buys the anchor at bar 90 when it has never been
bought and the price still holds above its 60-bar average, so a slow
confirmation cannot leave the bot in cash for the whole window.

Everything is a pure function of the bars seen so far: no clock, no
environment, no randomness. Integer math wherever a decision is made,
so two runs agree exactly.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
BPS = 10_000

# Anchor sleeve.
ANCHOR_TARGET = 880_000_000      # $880 in quote units
ANCHOR_RESERVE = 120_000_000     # cash kept aside for one dart buy
ANCHOR_FLOOR = 100_000_000       # smallest anchor buy worth placing
ANCHOR_GIVEBACK_BPS = 300        # exit 300 bps under peak or entry
ANCHOR_REBUY_COOLDOWN = 15       # bars to wait after an anchor exit
FALLBACK_BAR = 90                # one-time anchor buy when never entered

# Dart sleeve.
DART_NOTIONAL = 25_000_000       # $25 in quote units
DART_BURST_MIN_BPS = 6           # floor of the adaptive burst bar
DART_TAKE_BPS = 15
DART_STOP_BPS = 10
DART_MAX_BARS = 10
FILLER_BURST_BPS = 3
FILLER_TAKE_BPS = 10
FILLER_STOP_BPS = 8
FILLER_MAX_BARS = 6
PACE_PER_240 = 28                # trades expected per 240 bars
PACE_LAG = 3                     # arm the filler when this far behind

# Averages.
FAST_SPAN = 6
SLOW_SPAN = 18
LONG_SPAN = 60
NOISE_SPAN = 30

SLIPPAGE_CAP_BPS = 150           # max move from the latest close a fill may take


class Rider:
    """Keeps the bars, the averages and the two sleeves."""

    def __init__(self):
        self.closes = []
        self.fast = None        # EMA over FAST_SPAN closes
        self.slow = None        # EMA over SLOW_SPAN closes
        self.slow_hist = []     # slow average history, for the falling check
        self.long_sum = 0       # rolling sum of the last LONG_SPAN closes
        self.abs_moves = []     # |1-bar move| in bps, last NOISE_SPAN bars
        self.trades = 0         # filled orders so far
        self.core_n = 0         # client-id counter for anchor orders
        self.dart_n = 0         # client-id counter for dart orders
        # Anchor sleeve state.
        self.anchor_qty = 0
        self.anchor_entry = 0   # close of the bar the anchor buy was decided on
        self.anchor_peak = 0    # best close since the anchor entered
        self.anchor_seen = False
        self.anchor_exit_bar = -10 ** 9
        # Dart sleeve state.
        self.dart_qty = 0
        self.dart_entry = 0
        self.dart_bar = 0
        self.dart_filler = False
        self.dart_exit_bar = -10 ** 9

    # -- bars and averages -------------------------------------------------

    def ingest(self, close):
        prev = self.closes[-1] if self.closes else None
        self.closes.append(close)
        if self.fast is None:
            self.fast = float(close)
            self.slow = float(close)
        else:
            self.fast += (close - self.fast) * 2.0 / (FAST_SPAN + 1)
            self.slow += (close - self.slow) * 2.0 / (SLOW_SPAN + 1)
        self.slow_hist.append(self.slow)
        self.long_sum += close
        if len(self.closes) > LONG_SPAN:
            self.long_sum -= self.closes[-LONG_SPAN - 1]
        if prev is not None:
            move = abs(close - prev) * BPS // prev
            self.abs_moves.append(move)
            if len(self.abs_moves) > NOISE_SPAN:
                self.abs_moves.pop(0)
        if self.anchor_qty and close > self.anchor_peak:
            self.anchor_peak = close

    def bar_no(self):
        return len(self.closes) - 1

    def long_avg(self):
        n = min(len(self.closes), LONG_SPAN)
        return self.long_sum // n

    def slow_falling(self):
        if len(self.slow_hist) < 7:
            return False
        return self.slow < self.slow_hist[-7]

    def clear_down(self):
        close = self.closes[-1]
        return close < self.long_avg() and self.slow_falling()

    def trend_up(self):
        close = self.closes[-1]
        return self.fast > self.slow and close > self.long_avg()

    def burst_bar(self):
        if not self.abs_moves:
            return DART_BURST_MIN_BPS
        mean_abs = sum(self.abs_moves) // len(self.abs_moves)
        return max(DART_BURST_MIN_BPS, mean_abs)

    def rise_3bar_bps(self):
        if len(self.closes) < 4:
            return -10 ** 9
        now = self.closes[-1]
        then = self.closes[-4]
        return (now - then) * BPS // then

    # -- fills -------------------------------------------------------------

    def absorb_fills(self, batch):
        for fill in batch.get("fills") or []:
            if fill.get("status") != "filled":
                continue
            self.trades += 1
            qty = int(fill.get("qty") or 0)
            cid = str(fill.get("client_id") or "")
            side = fill.get("side")
            if qty <= 0:
                continue
            if side == "buy":
                if cid.startswith("anchor-"):
                    self.anchor_qty += qty
                elif cid.startswith("dart-"):
                    self.dart_qty += qty
            elif side == "sell":
                if cid.startswith("anchor-"):
                    self.anchor_qty = max(0, self.anchor_qty - qty)
                elif cid.startswith("dart-"):
                    self.dart_qty = max(0, self.dart_qty - qty)

    def reconcile(self, state):
        """Keep sleeve bookkeeping honest against the account.

        The fills name each order, so the buckets normally track the
        account exactly; this only repairs a drift. An unattributed
        remainder belongs to the anchor sleeve, the larger one.
        """
        held = state.positions.get(SYMBOL)
        qty = held.qty if held is not None else 0
        if qty == 0:
            self.anchor_qty = 0
            self.dart_qty = 0
        elif self.anchor_qty + self.dart_qty != qty:
            self.anchor_qty = max(0, qty - self.dart_qty)

    # -- decisions ---------------------------------------------------------

    def decide(self, state):
        close = state.close(SYMBOL)
        if close is None:
            return []
        self.ingest(close)
        orders = []
        spent = 0
        cash = state.cash
        seq = self.bar_no()

        # Anchor exit first: a breakdown frees the cash for a fresh entry.
        if self.anchor_qty:
            giveback = self.anchor_peak * (BPS - ANCHOR_GIVEBACK_BPS) // BPS
            entry_floor = self.anchor_entry * (BPS - ANCHOR_GIVEBACK_BPS) // BPS
            if close <= giveback or close <= entry_floor:
                self.core_n += 1
                orders.append({"side": "sell", "client_id": "anchor-%d" % self.core_n,
                               "symbol": SYMBOL, "qty": self.anchor_qty,
                               "max_slippage_bps": SLIPPAGE_CAP_BPS})
                self.anchor_qty = 0
                self.anchor_exit_bar = seq

        # Anchor entry: confirmed uptrend, or the one-time fallback.
        if not self.anchor_qty and seq >= LONG_SPAN:
            want = False
            if self.trend_up() and seq - self.anchor_exit_bar >= ANCHOR_REBUY_COOLDOWN:
                want = True
            elif (not self.anchor_seen and seq >= FALLBACK_BAR
                    and close > self.long_avg()):
                want = True
            if want:
                size = min(ANCHOR_TARGET, cash - spent - ANCHOR_RESERVE)
                if size >= ANCHOR_FLOOR:
                    self.core_n += 1
                    orders.append({"side": "buy", "client_id": "anchor-%d" % self.core_n,
                                   "symbol": SYMBOL, "notional_quote_units": size,
                                   "max_slippage_bps": SLIPPAGE_CAP_BPS})
                    spent += size
                    self.anchor_entry = close
                    self.anchor_peak = close
                    self.anchor_seen = True

        # Dart exit: take, stop, age, or the trend turning (burst darts only).
        if self.dart_qty:
            held = seq - self.dart_bar
            if self.dart_filler:
                take = self.dart_entry * (BPS + FILLER_TAKE_BPS) // BPS
                stop = self.dart_entry * (BPS - FILLER_STOP_BPS) // BPS
                done = close >= take or close <= stop or held >= FILLER_MAX_BARS
            else:
                take = self.dart_entry * (BPS + DART_TAKE_BPS) // BPS
                stop = self.dart_entry * (BPS - DART_STOP_BPS) // BPS
                done = (close >= take or close <= stop or held >= DART_MAX_BARS
                        or not self.trend_up())
            if done:
                self.dart_n += 1
                orders.append({"side": "sell", "client_id": "dart-%d" % self.dart_n,
                               "symbol": SYMBOL, "qty": self.dart_qty,
                               "max_slippage_bps": SLIPPAGE_CAP_BPS})
                self.dart_qty = 0
                self.dart_exit_bar = seq

        # Dart entry: a burst over the adaptive bar, or a filler when the
        # trade pace lags. One dart open at a time, and a few bars of
        # quiet after an exit so a take-profit is not rebought at once.
        if not self.dart_qty and seq - self.dart_exit_bar >= 3 and seq >= NOISE_SPAN:
            rise = self.rise_3bar_bps()
            expected = seq * PACE_PER_240 // 240
            filler_armed = self.trades < expected - PACE_LAG
            kind = None
            if self.trend_up() and rise >= self.burst_bar():
                kind = False
            elif filler_armed and not self.clear_down() and rise >= FILLER_BURST_BPS:
                kind = True
            if kind is not None and cash - spent >= DART_NOTIONAL:
                self.dart_n += 1
                orders.append({"side": "buy", "client_id": "dart-%d" % self.dart_n,
                               "symbol": SYMBOL, "notional_quote_units": DART_NOTIONAL,
                               "max_slippage_bps": SLIPPAGE_CAP_BPS})
                spent += DART_NOTIONAL
                self.dart_entry = close
                self.dart_bar = seq
                self.dart_filler = kind

        return orders


_RIDER = Rider()


def on_batch(state, batch):
    if state.warming_up:
        return []
    _RIDER.absorb_fills(batch)
    _RIDER.reconcile(state)
    return _RIDER.decide(state)


makefun_bars.run(on_batch)
