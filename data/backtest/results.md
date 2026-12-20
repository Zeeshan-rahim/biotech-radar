# 🧪 ZRPL rules v4 backtest — 2016-12-19 to 2026-12-18

A$50,000 traded by the robot's own rule code on 104 ASX 100 shares + Australian-share ETFs (prices adjusted for dividends and splits, Stake fees). Compared with simply holding VAS.

| | Rules v4 (robot) | Hold VAS |
|---|---|---|
| End value | A$82,118 | A$114,774 |
| Return a year | +5.1% | +8.7% |
| Worst fall from a peak | -22.0% | -35.8% |
| Money invested on an average day | 47% | 100% |

**Trades:** 566 (56.6 a year) · won 48.9% · average +0.12R a trade (95% range -0.01R to +0.24R) · profit factor 1.28 · held 14.9 days on average · fees A$3,756.

**By setup:**
- dip: 243 trades, won 53%, average +0.12R, net A$19,347
- pullback: 170 trades, won 49%, average +0.23R, net A$10,141
- breakout: 153 trades, won 43%, average -0.01R, net A$2,172

**Each year (rules vs VAS):** 2016 +1.3% vs +2.0% · 2017 +18.0% vs +11.8% · 2018 +5.9% vs -3.1% · 2019 +10.7% vs +23.8% · 2020 -0.8% vs +1.9% · 2021 +10.7% vs +17.4% · 2022 -17.5% vs -1.7% · 2023 -1.2% vs +12.0% · 2024 +24.4% vs +11.4% · 2025 -0.9% vs +10.7% · 2026 +6.3% vs +3.4%

**Same rules, different assumptions:**

| Version | Return a year | Worst fall | Trades | Avg R (95% range) |
|---|---|---|---|---|
| Morning email way (one new trade a day, dips first) | +4.6% | -20.5% | 564 | +0.14R (+0.02 to +0.25) |
| Stake stop orders + take-profit orders during the day | +4.9% | -17.0% | 619 | +0.07R (-0.06 to +0.18) |
| Robot + 0.2% spread each way | +2.0% | -26.8% | 554 | +0.02R (-0.09 to +0.12) |
| Dips only | +2.7% | -17.0% | 267 | +0.07R (-0.06 to +0.19) |
| Pullbacks only | +3.3% | -9.8% | 353 | +0.16R (-0.00 to +0.33) |
| Breakouts only | +0.2% | -18.9% | 274 | -0.03R (-0.22 to +0.16) |
| Dips, no v4 filters (old rules: buy the fall, no trend check) | +2.4% | -21.9% | 370 | +0.07R (-0.04 to +0.18) |
| Dips at 6% fall | +4.9% | -17.3% | 333 | +0.14R (+0.04 to +0.24) |
| Dips at 10% fall | +0.2% | -27.6% | 168 | +0.01R (-0.15 to +0.16) |
| Dips held 10 days max | +3.1% | -14.4% | 345 | +0.07R (-0.01 to +0.16) |

**How to read it:** an edge exists only if the average R is above zero *and* its 95% range stays above zero. If the range crosses zero, ten years of data cannot tell the rules apart from luck.

**Limits:** uses today's ASX 100 list, so companies that collapsed out of the index are missing (this flatters dip buying); the news and results checks could not be tested; idle cash earns nothing here (in real life it earns interest, which raises the bar); fills assume you get the opening price.

Missing price history: none. Full results: data/backtest/results.json