# -*- coding: utf-8 -*-
"""تحلیل کندل‌های بسته‌شده: ساختار بازار، EMA/RSI/ATR، حمایت و مقاومت.

این بخش فقط تأییدکننده است؛ هسته تصمیم فشار داخل کندل زنده است.
"""


def _ema_last(values, period):
    if not values:
        return None
    k = 2.0 / (period + 1.0)
    e = values[0]
    for v in values[1:]:
        e = v * k + e * (1 - k)
    return e


def _rsi_series(closes, period=14):
    out = [None] * len(closes)
    if len(closes) <= period:
        return out
    gains = []
    losses = []
    for i in range(1, period + 1):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    ag = sum(gains) / period
    al = sum(losses) / period
    out[period] = 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)
    for i in range(period + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (period - 1) + max(d, 0.0)) / period
        al = (al * (period - 1) + max(-d, 0.0)) / period
        out[i] = 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)
    return out


def _atr_series(candles, period=14):
    out = [None] * len(candles)
    if len(candles) <= period:
        return out
    trs = []
    for i in range(1, period + 1):
        c = candles[i]
        pc = candles[i - 1]["close"]
        tr = max(c["high"] - c["low"], abs(c["high"] - pc), abs(c["low"] - pc))
        trs.append(tr)
    a = sum(trs) / period
    out[period] = a
    for i in range(period + 1, len(candles)):
        c = candles[i]
        pc = candles[i - 1]["close"]
        tr = max(c["high"] - c["low"], abs(c["high"] - pc), abs(c["low"] - pc))
        a = (a * (period - 1) + tr) / period
        out[i] = a
    return out


def _pivots(candles, width=2):
    highs, lows = [], []
    n = len(candles)
    for i in range(width, n - width):
        h = candles[i]["high"]
        l = candles[i]["low"]
        if all(h >= candles[j]["high"] for j in range(i - width, i + width + 1) if j != i) \
                and h > candles[i - 1]["high"] and h > candles[i + 1]["high"]:
            highs.append((i, h))
        if all(l <= candles[j]["low"] for j in range(i - width, i + width + 1) if j != i) \
                and l < candles[i - 1]["low"] and l < candles[i + 1]["low"]:
            lows.append((i, l))
    return highs, lows


class MarketStructureAnalyzer:
    def analyze(self, closed_candles, current_price):
        base = {
            "valid": False, "structure": "range", "trend": "range",
            "ema9": None, "ema21": None, "rsi14": None, "atr14": None,
            "avg_body": None, "avg_range": None,
            "resistance": None, "support": None,
            "dist_resistance_atr": None, "dist_support_atr": None,
            "range_market": True, "divergence": None,
            "swing_high": None, "swing_low": None,
        }
        candles = [c for c in (closed_candles or []) if c]
        if len(candles) < 30:
            base["count"] = len(candles)
            return base
        closes = [float(c["close"]) for c in candles]
        highs = [float(c["high"]) for c in candles]
        lows = [float(c["low"]) for c in candles]
        ema9 = _ema_last(closes, 9)
        ema21 = _ema_last(closes, 21)
        rsi_s = _rsi_series(closes, 14)
        atr_s = _atr_series(candles, 14)
        rsi = next((v for v in reversed(rsi_s) if v is not None), None)
        atr = next((v for v in reversed(atr_s) if v is not None), None)
        last30 = candles[-30:]
        avg_body = sum(abs(float(c["close"]) - float(c["open"])) for c in last30) / len(last30)
        avg_range = sum(float(c["high"]) - float(c["low"]) for c in last30) / len(last30)

        sw_highs, sw_lows = _pivots(candles, 2)
        structure = "range"
        if len(sw_highs) >= 2 and len(sw_lows) >= 2:
            hh = sw_highs[-1][1] > sw_highs[-2][1]
            hl = sw_lows[-1][1] > sw_lows[-2][1]
            lh = sw_highs[-1][1] < sw_highs[-2][1]
            ll = sw_lows[-1][1] < sw_lows[-2][1]
            if hh and hl:
                structure = "up"
            elif lh and ll:
                structure = "down"

        price = float(current_price)
        resistance = None
        support = None
        above = [p for _i, p in sw_highs if p > price]
        below = [p for _i, p in sw_lows if p < price]
        if above:
            resistance = min(above)
        if below:
            support = max(below)
        dist_res = ((resistance - price) / atr) if (resistance is not None and atr) else None
        dist_sup = ((price - support) / atr) if (support is not None and atr) else None

        # رأی‌گیری جهت: ساختار + EMA9/21 + قیمت نسبت به EMA21
        votes = 0
        if structure == "up":
            votes += 1
        elif structure == "down":
            votes -= 1
        if ema9 is not None and ema21 is not None:
            votes += 1 if ema9 > ema21 else (-1 if ema9 < ema21 else 0)
            votes += 1 if price > ema21 else -1
        trend = "up" if votes >= 2 else ("down" if votes <= -2 else "range")
        ema_gap_atr = (abs(ema9 - ema21) / atr) if (ema9 is not None and ema21 is not None and atr) else None
        range_market = bool(trend == "range" and (ema_gap_atr is None or ema_gap_atr < 0.15))

        divergence = None
        if len(sw_highs) >= 2:
            (i1, p1), (i2, p2) = sw_highs[-2], sw_highs[-1]
            r1, r2 = rsi_s[i1], rsi_s[i2]
            if r1 is not None and r2 is not None and p2 > p1 and r2 < r1:
                divergence = "bearish_rsi"
        if divergence is None and len(sw_lows) >= 2:
            (i1, p1), (i2, p2) = sw_lows[-2], sw_lows[-1]
            r1, r2 = rsi_s[i1], rsi_s[i2]
            if r1 is not None and r2 is not None and p2 < p1 and r2 > r1:
                divergence = "bullish_rsi"

        base.update({
            "valid": True, "count": len(candles),
            "structure": structure, "trend": trend,
            "ema9": ema9, "ema21": ema21, "rsi14": rsi, "atr14": atr,
            "avg_body": avg_body, "avg_range": avg_range,
            "resistance": resistance, "support": support,
            "dist_resistance_atr": dist_res, "dist_support_atr": dist_sup,
            "range_market": range_market, "divergence": divergence,
            "swing_high": sw_highs[-1][1] if sw_highs else max(highs[-30:]),
            "swing_low": sw_lows[-1][1] if sw_lows else min(lows[-30:]),
            "ema_gap_atr": ema_gap_atr,
        })
        return base
