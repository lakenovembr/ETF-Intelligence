"""Daily technicals expressed in current-share units. All inputs end before the scan."""
import math
from statistics import mean, pstdev, stdev


def ema(series, period):
    if len(series) < period:
        return []
    result = [mean(series[:period])]
    alpha = 2 / (period + 1)
    for value in series[period:]:
        result.append(result[-1] + alpha * (value - result[-1]))
    return result


def wilder(series, period=14):
    value = mean(series[:period])
    for item in series[period:]:
        value += (item - value) / period
    return value


def quantile(values, pct):
    ordered = sorted(values)
    index = (len(values) - 1) * pct
    lo = math.floor(index)
    return ordered[lo] + (index - lo) * (ordered[math.ceil(index)] - ordered[lo])


def adjusted(rows):
    closes, ranges = [], []
    scale = 1.0
    for i in range(len(rows)-1, -1, -1):
        row = rows[i]
        closes.append(row["close"] * scale)
        if i:
            previous = rows[i-1]["close"] / row["split"]
            ranges.append(max(row["high"] - row["low"], abs(row["high"] - previous),
                              abs(row["low"] - previous)) * scale)
            scale *= row["close"] / ((row["close"] + row["dividend"]) * row["split"])
    return closes[::-1], ranges[::-1]


def technicals(rows, benchmark):
    if len(rows) < 21 or [r["session"] for r in rows] != [r["session"] for r in benchmark]:
        raise ValueError("aligned daily histories of at least 21 sessions required")
    prices, ranges = adjusted(rows)
    reference, _ = adjusted(benchmark)
    changes = [b-a for a,b in zip(prices, prices[1:])]
    gain = wilder([max(0, v) for v in changes])
    loss = wilder([max(0, -v) for v in changes])
    rsi = 100 * gain / (gain+loss) if gain+loss else 50.0
    slow, fast = ema(prices, 26), ema(prices, 12)
    macd = [f-s for f,s in zip(fast[14:], slow)]
    signal = ema(macd, 9)
    mid = mean(prices[-20:])
    width = 2*pstdev(prices[-20:])
    returns = [b/a-1 for a,b in zip(prices, prices[1:])]
    market = [b/a-1 for a,b in zip(reference, reference[1:])][-20:]
    recent = returns[-20:]
    denom = stdev(recent)*stdev(market)
    corr = sum((x-mean(recent))*(y-mean(market)) for x,y in zip(recent,market))/(19*denom) if denom else None
    peak = prices[0]
    drawdown = 0.0
    for price in prices:
        peak = max(peak,price)
        drawdown = min(drawdown,price/peak-1)
    vol = [r["volume"] for r in rows[-21:-1]]
    return {"sessions":len(rows), "rsi14":rsi, "macd_12_26":macd[-1] if macd else None,
            "macd_signal9":signal[-1] if signal else None, "sma5":mean(prices[-5:]), "sma20":mid,
            "sma50":mean(prices[-50:]) if len(prices)>=50 else None,
            "bollinger20":[mid-width, mid, mid+width], "atr14":wilder(ranges),
            "drawdown":drawdown, "correlation20":max(-1,min(1,corr)) if corr is not None else None,
            "volume":rows[-1]["volume"], "volume_z20":(rows[-1]["volume"]-mean(vol))/stdev(vol) if stdev(vol) else None,
            "return_distribution":{"count":len(returns), "p05":quantile(returns,.05),
                                   "median":quantile(returns,.5),"p95":quantile(returns,.95)},
            "sharpe20_rf0":mean(recent)/stdev(recent)*math.sqrt(252) if stdev(recent) else None}
