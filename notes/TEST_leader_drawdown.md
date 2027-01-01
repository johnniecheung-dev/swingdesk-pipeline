# Test plan: no new LP and RLD trades while the Momentum 50 is well below its peak

Written on 2 Jan 2027 (Sydney), before looking at how LP or RLD trades did on those days. Nothing below may change
after the run. It replaces the group selloff plan, which was never run (see git history).

## Question
When breadth is 55% or more but the top 50 has fallen 10% or more from its peak, do new LP and RLD trades do badly
enough to skip them?

## The warning
- Line: the daily value of the top 50 KEEP portfolio of `pipeline/rotation_test.py`, with the live rules
  (picked at the last close of the month, traded at the next open, 0.2% costs, stuck stocks left out).
- Peak: its highest close of the last 63 trading days (about 3 months). Not the all-time high: after a bear market the
  warning would then stay on for years.
- On at any close 10% or more below that peak. Off at the first close less than 10% below it.
- A trade is "warned" if the warning is on at the close of its signal day. It is bought at the next open, so this is
  known in time.

## Trades
Baseline logs, 2015 to 13 Nov 2026, signals only on days with breadth of 55% or more: LP (815b7a39, 1,393 signals) and
RLD (`HILL_EMApct_2027-01-01_2045`). All rules, stops and exits stay as they are.

## Pass marks (all five, LP and RLD together)
1. At least 60 warned trades. Fewer = not enough to say, and no rule.
2. Warned trades made 0% or less on average.
3. Warned trades did worse than the others in 2015-2020 and also in 2021-2026.
4. Luck: sliding the whole warning calendar by a random number of days gives a result this bad in 5% of 10,000 tries
   or fewer. Sliding keeps the warning periods as long and as bunched as they really were.
5. Mark 2 still holds without signals from June and July 2026, because those months gave us the idea.

LP and RLD are also shown separately, for information. If all five pass, a full portfolio backtest follows, because a
skipped trade frees its slot for another one. That needs: return a year no more than 0.5 points lower, and a worst fall
no deeper.

## Known weak points
- Delisted stocks are missing from the top 50 and from the trades.
- 10% and 63 days are round numbers, not fitted. June and July 2026 were looked at before this was written: about 30%
  below the peak on 29 July with breadth at 61%, and a false alarm on 5 June.
- One definition, one run. No second try with other numbers.

## Result: FAIL (run 53149528707, scored once)
| Trades with breadth of 55% or more | Warned: number, average | Others: number, average |
|---|---|---|
| LP and RLD | 556, +1.89% | 2,435, +2.74% |
| LP | 274, +2.23% | 1,119, +2.92% |
| RLD | 282, +1.56% | 1,316, +2.58% |
| 2015-2020 | 86, +5.11% | 1,021, +4.52% |
| 2021-2026 | 470, +1.30% | 1,414, +1.45% |
| Without June and July 2026 | 515, +2.10% | 2,397, +2.87% |

Only mark 1 (enough trades) passed. Warned trades still made money, did better than the others in 2015-2020, and random
dates looked this bad 31.6% of the time. In 2025 they averaged +14.2% against +7.4%; in 2026 -3.3% against -0.9%.
No rule, and no portfolio backtest. Keep taking LP and RLD signals when the leaders are down; the stops do the work.
