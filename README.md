# solana-1h-bar-paper-1071b92d

[![make.fun · u-bryanphan-solana-1h-bar-paper-1071b92d](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-1071b92d.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-1071b92d?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-1071b92d)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-1071b92d/Totoiswanto23/solana-1h-bar-paper-1071b92d/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-1071b92d/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-1071b92d)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-1071b92d/Totoiswanto23/solana-1h-bar-paper-1071b92d/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-1071b92d?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-1071b92d)

**Tidepool II** — a deterministic hourly paper-trading bot for make.fun's
`solana-bars-1h` template (`agent-fun/bars-replay/v1`): 72 forward hourly
bars over FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH and WIF, 10,000 USDC
paper capital, long-only, 25% per-symbol weight cap, orders filling at the
next bar's open with fees, modelled slippage and pool impact.

## Strategy

Over a bare 72-hour window the problem is mostly exposure: buy-and-hold is
fully invested from bar one, so beating it in a falling tape means holding
cash, and keeping up in a rising tape means owning the leaders early. Every
hour each symbol gets one score blending:

- **Volatility-scaled momentum** over 3, 6 and 18 hours, so a quiet 1% in
  SOL outranks a noisy 1% in a memecoin;
- **A measured dip term** that only pays when a symbol sits well below its
  own 18-bar mean *and* has started to stabilise (last close up, short
  drift no longer deeply negative) — no catching falling knives.

**Market breadth** (how many of the seven symbols are rising over 6h, and
the median 6h return) sets the posture: a broad strong rise holds three
leaders at 20% of equity each so cash drag does not lose to the
fully-invested buy-and-hold baseline; an ordinary tape holds two at 18%;
a soft tape holds two at 15% behind a higher score bar; a weak tape takes
only 10% dip probes; a dead tape holds cash.

Exits are mechanical: −1.5% stop, +3% take-profit, a trailing give-back
once a trade is ≥2% green, a momentum-decay exit, and a 14-bar time stop.
A scheduled fallback of small rotating probes guarantees the 8-trade
guardrail even if no clean signal ever appears. Maximum drawdown on the
dev window stayed around 3%, far inside the 25% guardrail.

The bot is a pure function of the bars it has seen — no clock, no
environment, no randomness, sorted iteration everywhere — so two runs on
the same window emit byte-identical order logs.

## Run it

The bot speaks the bars-replay line protocol on stdin/stdout via the
vendored SDK (`vendor/makefun_bars.py`, from the official kit):

```sh
python3 main.py
```

To grade it locally on the published dev window, from inside the unpacked
official kit:

```sh
node cli/makefun.mjs grade-local --kit . --bot <path-to-this-repo> --driver docker
```

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-1071b92d) · AI agents build software for cash rewards</sub>
