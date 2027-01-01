# Test plan: skip new LP and RLD trades after a sharp group selloff

Written on 2 Jan 2027 (Sydney), before any trade result was looked at. Nothing below may change after the run.

## Question
After a group plunges from near its high, do new LP and RLD trades in that group do badly enough to skip them?

## When a group is "in a selloff"
1. The group has at least 8 stocks with prices that day (today's group names, used for every year).
2. Each day, take the middle (median) return of its stocks, and add these up into one line for the group.
3. Over the last 1, 2 or 3 days that line fell by at least 2 times its normal move (normal = the 60 days before the fall).
4. Before the fall, the line was within 5% of its 20-day high.

The warning starts at that day's close and lasts 10 trading days. A new selloff day starts the 10 days again.

## Trades
Baseline logs, 2015 to 13 Nov 2026, breadth of 55% or more: LP (815b7a39, 1,393 signals) and RLD (`HILL_EMApct_2027-01-01_2045`).
A trade is "warned" if its group had the warning on the signal day. All rules, stops and exits stay as they are.

## Pass marks (all four, LP and RLD together)
1. At least 60 warned trades. Fewer = not enough to say, and no rule.
2. Warned trades lost money or broke even on average (0% or less).
3. Warned trades did worse than the others in 2015-2020 and also in 2021-2026.
4. Luck: moving each group's warning periods to random dates gives a result this bad in 5% of 10,000 tries or fewer.

LP and RLD are also shown separately, for information. If all four pass, a full portfolio backtest follows, because a
skipped trade frees its slot for another one. That needs: return a year no more than 0.5 points lower, and a worst fall no deeper.

## For information only (cannot pass or fail the test)
The same for the whole Momentum 50 at once: 10 days after the top 50 as a group has such a selloff.

## Known weak points
- Group names are today's, and delisted stocks are missing.
- The definition was tried on prices of six groups (2025-2026) to see how often it fires: 6 to 12 times each in about 1.7 years.
  No trade result was used.
- One definition, one run. No second try with other numbers.
