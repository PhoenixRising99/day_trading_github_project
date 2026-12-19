# Opening-hour study protocol

December 19, 2026 · Research only · Fixed before reading the 2020–2023 results

## Question and comparison

Can a signal formed in the first trading hour earn enough through the rest
of the day to cover plausible trading costs? Use 2024 through December 18,
2026 for exploration. The earlier 2020–2023 data are a separate historical
check. Today’s eight-name watchlist and hindsight about the companies
limit generalization. Future paper observations are still necessary.

Use the first 12 regular five-minute candles, the previous regular close
and the prior ten first-hour volumes. Close the information set at 10:30
Eastern. Allow five minutes to receive the candles. Model a single long
entry at the 10:35 open with a maximum $24 notional, a 1% stop and an
exit five minutes before the exchange close. A gap below the stop uses
the worse opening price. Each rule is a separate portfolio with at most
one trade a day. Do not combine exposures. Missing sessions and incomplete
warmups are excluded for every portfolio. Cash earns zero.

Use five basis points (0.05%) on each side as the main assumption. Also
test zero, two and ten basis points, and separately move the entry to
10:40 at five basis points. Compare with SPY using the identical dates,
costs, time and stop, and with the incumbent on the common eligible calendar.
The SPY comparison asks whether stock selection helps on those days.
The comparison with the incumbent includes differences in turnover and exits.

## Four initial entries

1. **Volume breakout.** Select the highest relative volume among stocks
   above their opening 15-minute high, up from the open, outperforming
   SPY since the open and at least 1.5 times the median opening-hour
   volume over the prior ten sessions.
2. **Overnight recovery.** The stock's overnight return must trail SPY by
   at least one percentage point. Require a positive first hour that beats
   SPY and a price still below the previous close. Select the most negative
   stock-minus-SPY overnight gap. Break ties by ticker.
3. **Broad advance.** Buy QQQ if SPY and QQQ are both above their previous
   closes and opens, and at least five of the six stocks are above yesterday's close.
4. **Broad decline.** Buy QQQ if it is down at least 1% since the previous
   close, SPY is down and at least five stocks are below yesterday's close.

## One development change

The one-point recovery was the only initial rule profitable in development.
It failed after excluding its best day. I examined gap size, first-hour
strength, fraction recovered, volume, market direction, breadth and ticker.
Larger overnight underperformance showed more promising results. This
exploration creates selection bias. I fixed the revised threshold at **two
percentage points** before evaluating earlier years. All other criteria
remain the same. The 1.5 and 2.5 point rules are sensitivity checks only.

The primary candidate must earn a positive net result after costs, stay
positive without its largest win and with a five-minute delay, and beat
same-date SPY. Report each year, drawdown, trading frequency and
uncertainty even if the screen fails. No switching to another cutoff
based on the earlier period. No automatic order changes or size increases.
