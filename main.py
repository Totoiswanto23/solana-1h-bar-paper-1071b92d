"""Tidepool II: breadth-gated hourly rotation for solana-bars-1h.

Coordinator revision after local grading: dev window reproduced the
first Tidepool run exactly (net -106.03 USDC vs buy-and-hold -869.34,
43 trades, 3.27% max drawdown), so the proven parameters are kept
unchanged rather than retuned on one 136-bar dev slice.

Entry for make.fun's Solana 1H Bar Paper Sprint (Dec 21), built on the
house `solana-bars-1h` template (agent-fun/bars-replay/v1): 72 forward
hourly bars, seven long-only symbols (FARTCOIN, JITOSOL, POPCAT, RAY,
SOL, WETH, WIF), 10,000 USDC of paper capital, a 25% per-symbol weight
cap, 10 bps fee + 5 bps modelled slippage per side plus constant-product
pool impact, and orders that fill at the next bar's open. Guardrails:
at least 8 trades, maximum drawdown at most 25%, and a prize only for
finishing above the buy-and-hold baseline.

The design problem over a bare 72-hour window is mostly *exposure*, not
prediction: buy-and-hold is fully invested from bar one, so the way to
beat it in a falling tape is to sit in cash, and the way to keep up in a
rising tape is to be invested early in the leaders. So every hour the
bot reads the tape cross-sectionally:

* Each symbol is scored by volatility-scaled momentum (3h/6h/18h, recent
  thrust weighted most) plus a dip term that only pays when the symbol
  is well below its own 18-bar mean *and* has stopped falling (last
  close up, 3h drift no longer deeply negative). Scaling by each
  symbol's own hourly volatility keeps a quiet 1% in SOL from being
  outranked by a noisy 1% in a memecoin, and the stabilising condition
  keeps the bot from catching falling knives.
* Market breadth -- the share of the seven symbols rising over 6h, with
  the median 6h return -- sets the posture. A broad strong rise holds
  three leaders at 20% of equity each, so cash drag does not hand the
  window to buy-and-hold. An ordinary tape holds two at 18%. A soft
  tape holds two at 15% behind a higher score bar. A weak tape takes
  only 10% dip probes in genuine dips, and otherwise stays in cash.

Exits are mechanical and checked before entries, so they free both cash
and position slots: -1.5% stop, +3% take-profit, a trailing give-back
(arms at +2% gain, fires on a 1.3% retrace from the peak), a
momentum-decay exit (score below -0.35 after at least 5 bars with gain
under 1%), and a 14-bar time stop for holdings that have not paid.
A 3-bar cooldown stops immediate re-buys of a symbol just sold.

Finally, a scheduled fallback guarantees the 8-trade guardrail: from
bar 10, every 6 bars, if filled trades plus this bar's orders are still
behind 8 and no buy was placed, the bot takes an 8%-of-equity probe in
the best-scoring symbol it does not already hold.

Everything is a pure function of the bars seen so far -- no clock, no
environment, no randomness, sorted iteration everywhere -- so two runs
on the same window emit byte-identical order logs.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- posture sizes (fraction of equity per position) -----------------------
STRONG_SLOTS = 3        # holdings allowed in a broad, rising tape
NORMAL_SLOTS = 2        # holdings allowed otherwise
EXTREME_WEIGHT = 0.20   # per-symbol size in a broad strong rise
STRONG_WEIGHT = 0.18    # per-symbol size in an ordinary tape
SOFT_WEIGHT = 0.15      # per-symbol size in a soft tape
WEAK_WEIGHT = 0.10      # dip-probe size in a weak tape
PROBE_WEIGHT = 0.08     # guardrail fallback probe size

# --- entry / exit thresholds ------------------------------------------------
MIN_ENTRY_SCORE = 0.50  # score a symbol must clear to be bought
STOP_LOSS = -0.015      # exit a holding down this much versus cost
TAKE_PROFIT = 0.030     # exit a holding up this much versus cost
TRAIL_ARM = 0.020       # trailing exit arms once gain reaches this
TRAIL_GIVEBACK = 0.013  # ... and fires on this retrace from the peak
TIME_STOP_BARS = 14     # exit stale holdings after this many bars
DECAY_MIN_HOLD = 5      # bars before a decay exit may fire
DECAY_SCORE = -0.35     # score below which a flat holding is cut
ENTRY_COOLDOWN = 3      # bars to wait before re-buying a sold symbol
MAX_SLIPPAGE_BPS = 300  # bound on close->fill move (slippage + impact)
MIN_NOTIONAL = 1_000_000  # harness minimum order: 1 USDC in micro-units

# --- guardrail fallback schedule --------------------------------------------
FALLBACK_START_SEQ = 10  # first bar a schedule probe may fire
FALLBACK_EVERY = 6       # probe cadence while behind the trade schedule
REQUIRED_TRADES = 8      # guardrail: minimum filled trades


class Tidepool:
    """Stateful only in what the bars themselves have shown it."""

    def __init__(self):
        self.closes = {}        # symbol -> [close, ...], oldest first
        self.opened_at = {}     # symbol -> seq its current holding opened
        self.peak_gain = {}     # symbol -> best gain seen on the holding
        self.last_exit = {}     # symbol -> seq we last sold it
        self.filled = 0         # filled orders observed so far

    # -- small numeric helpers (pure, deterministic) ------------------------
    @staticmethod
    def _return(series, lookback):
        """Fractional return over the last `lookback` bars, or None."""
        if len(series) <= lookback:
            return None
        base = series[-1 - lookback]
        if base <= 0:
            return None
        return series[-1] / base - 1.0

    @staticmethod
    def _mean(values):
        return sum(values) / len(values) if values else 0.0

    def _volatility(self, series, lookback=12):
        """Stdev of recent hourly log returns, floored so scores stay sane."""
        log_rets = [
            math.log(series[i] / series[i - 1])
            for i in range(1, len(series))
            if series[i - 1] > 0 and series[i] > 0
        ][-lookback:]
        if len(log_rets) < 3:
            return 0.008  # neutral hourly-vol prior before data exists
        mu = self._mean(log_rets)
        variance = self._mean([(r - mu) ** 2 for r in log_rets])
        return max(math.sqrt(variance), 0.0015)

    def _score(self, symbol):
        """Rank score for one symbol, plus its dip depth below the 18-bar mean.

        Returns (score, dip); score is None until a few bars exist, and
        dip is 0 whenever the symbol trades above its mean.
        """
        series = self.closes.get(symbol, [])
        if len(series) < 4:
            return None, 0.0
        vol = self._volatility(series)
        r3 = self._return(series, 3) or 0.0
        r6 = self._return(series, 6)
        r18 = self._return(series, 18)

        # Momentum: recent thrust weighted most, every leg vol-scaled.
        momentum = 0.25 * r3 / (vol * math.sqrt(3))
        if r6 is not None:
            momentum += 0.65 * r6 / (vol * math.sqrt(6))
        if r18 is not None:
            momentum += 0.35 * r18 / (vol * math.sqrt(18))

        mean18 = self._mean(series[-18:])
        dip = max(0.0, 1.0 - series[-1] / mean18) if mean18 > 0 else 0.0
        # A dip only counts once it stops falling: last bar up and the
        # 3-bar drift no longer deeply negative.
        stabilising = series[-1] > series[-2] and r3 > -0.01
        dip_term = min(dip, 0.06) / (vol * 4.0) if stabilising and dip > 0.012 else 0.0
        return momentum + dip_term, dip

    def _breadth(self, symbols):
        """Share of symbols up over 6h, and the median 6h return."""
        rets = [
            r for r in (self._return(self.closes.get(s, []), 6) for s in symbols)
            if r is not None
        ]
        if not rets:
            return 0.5, 0.0
        median = sorted(rets)[len(rets) // 2]
        return sum(1 for r in rets if r > 0) / len(rets), median

    @staticmethod
    def _posture(breadth, median6):
        """(slots, weight, min_score) for the tape breadth describes."""
        if breadth >= 0.85 and median6 > 0.005:
            return STRONG_SLOTS, EXTREME_WEIGHT, MIN_ENTRY_SCORE
        if breadth >= 0.5 and median6 > -0.002:
            return NORMAL_SLOTS, STRONG_WEIGHT, MIN_ENTRY_SCORE
        if breadth >= 0.3:
            return NORMAL_SLOTS, SOFT_WEIGHT, MIN_ENTRY_SCORE + 0.25
        return NORMAL_SLOTS, WEAK_WEIGHT, MIN_ENTRY_SCORE + 0.6

    def _buy_order(self, state, symbol, weight, cash):
        """A buy order sized to `weight` of equity, or None if too small."""
        notional = min(int(state.equity * weight), cash, state.weight_room(symbol))
        if notional < MIN_NOTIONAL:
            return None
        return {
            "side": "buy",
            "symbol": symbol,
            "notional_quote_units": notional,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    # -- main callback --------------------------------------------------------
    def on_batch(self, state, batch):
        for bar in batch["bars"]:
            self.closes.setdefault(bar["symbol"], []).append(int(bar["c"]))
        for fill in batch["fills"]:
            if fill["status"] == "filled":
                self.filled += 1
                if fill["side"] == "buy":
                    self.opened_at.setdefault(fill["symbol"], state.seq)
                    self.peak_gain.setdefault(fill["symbol"], 0.0)
        if state.warming_up:
            return []

        symbols = sorted(state.symbols)
        scores, dips = {}, {}
        for sym in symbols:
            score, dip = self._score(sym)
            if score is not None:
                scores[sym], dips[sym] = score, dip
        breadth, median6 = self._breadth(symbols)
        ranked = sorted(scores, key=lambda s: (-scores[s], s))
        orders = []

        # Exits first: they free both cash and position slots.
        for sym in sorted(state.positions):
            holding = state.positions[sym]
            value = state.value(sym, holding.qty)
            if holding.cost <= 0 or value <= 0:
                continue
            gain = value / holding.cost - 1.0
            self.peak_gain[sym] = max(self.peak_gain.get(sym, 0.0), gain)
            held_for = state.seq - self.opened_at.get(sym, state.seq)
            cut = (
                gain <= STOP_LOSS
                or gain >= TAKE_PROFIT
                or (self.peak_gain[sym] >= TRAIL_ARM
                    and gain <= self.peak_gain[sym] - TRAIL_GIVEBACK)
                or (held_for >= TIME_STOP_BARS and gain < 0.006)
                or (held_for >= DECAY_MIN_HOLD
                    and scores.get(sym, 0.0) < DECAY_SCORE and gain < 0.01)
            )
            if cut:
                orders.append({
                    "side": "sell",
                    "symbol": sym,
                    "qty": holding.qty,
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                })
                self.last_exit[sym] = state.seq
                self.opened_at.pop(sym, None)
                self.peak_gain.pop(sym, None)

        selling = {o["symbol"] for o in orders}
        slots_cap, weight, min_score = self._posture(breadth, median6)
        slots = slots_cap - sum(1 for s in state.positions if s not in selling)

        cash = state.cash
        for sym in ranked:
            if slots <= 0:
                break
            if sym in state.positions or sym in selling:
                continue
            if scores[sym] < min_score:
                continue
            if state.seq - self.last_exit.get(sym, -10 ** 9) < ENTRY_COOLDOWN:
                continue
            # In a weak tape only buy genuine dips, never chase strength.
            if breadth < 0.3 and dips.get(sym, 0.0) < 0.015:
                continue
            order = self._buy_order(state, sym, weight, cash)
            if order is None:
                continue
            orders.append(order)
            cash -= order["notional_quote_units"]
            slots -= 1

        # Guardrail fallback: keep the filled-trade count on schedule so
        # the 8-trade minimum is met well before the window can end.
        behind = self.filled + len(orders) < REQUIRED_TRADES
        if (behind and state.seq >= FALLBACK_START_SEQ
                and state.seq % FALLBACK_EVERY == 0
                and not any(o["side"] == "buy" for o in orders)):
            for sym in ranked:
                if sym in state.positions or sym in selling:
                    continue
                order = self._buy_order(state, sym, PROBE_WEIGHT, state.cash)
                if order is not None:
                    orders.append(order)
                    break

        return orders


def main():
    makefun_bars.run(Tidepool().on_batch)


if __name__ == "__main__":
    main()
