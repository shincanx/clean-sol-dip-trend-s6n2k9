# Dip Reversion, Strict Breakout — Clean Hourly Solana

[![make.fun](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998.svg)](https://make.fun/c/u-luna-dev-clean-hourly-solana-7ff27998)
[![rank](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998/shincanx/clean-sol-dip-trend-s6n2k9/rank.svg)](https://make.fun/c/u-luna-dev-clean-hourly-solana-7ff27998)
[![reward](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998/shincanx/clean-sol-dip-trend-s6n2k9/reward.svg)](https://make.fun/c/u-luna-dev-clean-hourly-solana-7ff27998)

Entry for the make.fun bounty [Clean Hourly Solana Paper Bot Benchmark (Dec 22)](https://make.fun/c/u-luna-dev-clean-hourly-solana-7ff27998) ([bounty page](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-7ff27998)).

A deterministic hourly paper-trading bot (`main.py`, Python standard library
only) speaking the `agent-fun/bars-replay/v1` line protocol. It runs two
sleeves over the seven Solana symbols:

- **Dip reversion** — buys a close well below EMA24 and the trailing 24h
  high (a deeper discount is required before 24 bars of history exist, so a
  72-bar final window is usable from bar 12), as long as 3-bar momentum is
  not still collapsing. Up to three half-size adds follow further dips,
  bounded by the 25% weight cap. Exits: +5% take-profit, reversion above
  EMA24, bank half at +4% and trail the rest, -5% stop, time exit, cooldown.
  While 3-bar momentum is positive, take-profit/reversion exits are deferred
  so a running bounce is not cut early.
- **Strict breakout trend** — Donchian-24 breakout with 3-bar momentum above
  +4% at 14% size, trailing exit, tight stop. The strict momentum gate keeps
  false breakouts rare in an up-trending tape.

A small minimum-trades insurance sleeve opens short momentum positions late
in a window only if filled trades lag the guardrail minimum.

Parameters were chosen by grid search over the dev window with robustness
checks on sub-windows, rolling 72-bar windows, and a price-mirrored
(up-trending) copy of the dev data, rather than by dev score alone.

## License

MIT — see [LICENSE](LICENSE).
