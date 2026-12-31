"""
Silent Sniper V1 — موتور تحلیل چندتایم‌فریمی (M1/M5/M15) برای Binary Options.

قوانین کلیدی:
  - فقط کندل‌های بسته‌شده تحلیل می‌شوند (در لایو، آخرین کندلِ در حال تشکیل حذف می‌شود).
  - هیچ محاسبه‌ای از آینده استفاده نمی‌کند (No Look-Ahead / No Repainting):
    پیوت‌ها با ۲ کندل در هر طرف و فقط بعد از تأیید معتبرند.
  - داده هر بازار جدا تحلیل می‌شود؛ OTC با واقعی ترکیب نمی‌شود.
  - امتیاز = میزان تطابق شرایط (۰ تا ۱۰۰)، نه احتمال برد.
  - این ماژول خالص است (بدون شبکه/دیتابیس) تا تست و بک‌تست‌پذیر باشد.
"""
from __future__ import annotations

import bisect
import datetime as _dt
import math
import statistics

TEHRAN_TZ = _dt.timezone(_dt.timedelta(hours=3, minutes=30))
TF_SECONDS = {"M1": 60, "M5": 300, "M15": 900}
MIN_PAYOUT = 80
ENTRY_SCORE = 90
DISPLAY_SCORE = 80


# ---------------------------------------------------------------- helpers
def candle_time(c: dict) -> int | None:
    t = c.get("time", c.get("timestamp"))
    if t is None:
        return None
    if isinstance(t, _dt.datetime):
        return int(t.timestamp())
    try:
        t = float(t)
    except Exception:
        return None
    if t > 1e12:  # میلی‌ثانیه
        t /= 1000.0
    return int(t)


def normalize(candles) -> list[dict]:
    out, seen = [], set()
    for c in candles or []:
        try:
            item = {"open": float(c["open"]), "high": float(c["high"]),
                    "low": float(c["low"]), "close": float(c["close"])}
        except Exception:
            continue
        t = candle_time(c)
        item["time"] = t
        if t is not None:
            if t in seen:
                continue
            seen.add(t)
        out.append(item)
    if out and all(c["time"] is not None for c in out):
        out.sort(key=lambda c: c["time"])
    return out


def _vals(candles, key):
    return [c[key] for c in candles]


def ema_series(values, period):
    out = [None] * len(values)
    if len(values) < period:
        return out
    e = sum(values[:period]) / period
    out[period - 1] = e
    a = 2.0 / (period + 1)
    for i in range(period, len(values)):
        e = values[i] * a + e * (1 - a)
        out[i] = e
    return out


def rsi_series(closes, period=14):
    out = [None] * len(closes)
    if len(closes) <= period:
        return out
    gains, losses = [], []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    ag = sum(gains[:period]) / period
    al = sum(losses[:period]) / period
    out[period] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(period + 1, len(closes)):
        g, l = gains[i - 1], losses[i - 1]
        ag = (ag * (period - 1) + g) / period
        al = (al * (period - 1) + l) / period
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def atr_series(candles, period=14):
    n = len(candles)
    out = [None] * n
    if n <= period:
        return out
    trs = [0.0] * n
    for i in range(1, n):
        h, l, pc = candles[i]["high"], candles[i]["low"], candles[i - 1]["close"]
        trs[i] = max(h - l, abs(h - pc), abs(l - pc))
    atr = sum(trs[1:period + 1]) / period
    out[period] = atr
    for i in range(period + 1, n):
        atr = (atr * (period - 1) + trs[i]) / period
        out[i] = atr
    return out


def adx_series(candles, period=14):
    n = len(candles)
    out = [None] * n
    if n <= period * 2:
        return out
    trs = [0.0] * n
    pdm = [0.0] * n
    mdm = [0.0] * n
    for i in range(1, n):
        h, l, ph, pl, pc = (candles[i]["high"], candles[i]["low"],
                            candles[i - 1]["high"], candles[i - 1]["low"], candles[i - 1]["close"])
        trs[i] = max(h - l, abs(h - pc), abs(l - pc))
        up, dn = h - ph, pl - l
        pdm[i] = up if (up > dn and up > 0) else 0.0
        mdm[i] = dn if (dn > up and dn > 0) else 0.0

    def wilder(raw):
        s = [None] * n
        acc = sum(raw[1:period + 1])
        s[period] = acc
        for i in range(period + 1, n):
            acc = acc - acc / period + raw[i]
            s[i] = acc
        return s

    str_, sp, sm = wilder(trs), wilder(pdm), wilder(mdm)
    dx = [None] * n
    for i in range(period, n):
        if str_[i] in (None, 0) or sp[i] is None or sm[i] is None:
            continue
        pdi = 100 * sp[i] / str_[i]
        mdi = 100 * sm[i] / str_[i]
        tot = pdi + mdi
        dx[i] = 0.0 if tot == 0 else 100 * abs(pdi - mdi) / tot
    start = period + period - 1
    vals = [v for v in dx[period:] if v is not None]
    if len(vals) < period:
        return out
    adx = sum(vals[:period]) / period
    out[start] = adx
    k = period
    for i in range(start + 1, n):
        if dx[i] is None:
            continue
        adx = (adx * (period - 1) + dx[i]) / period
        out[i] = adx
        k += 1
    return out


def volatility_ratio(atr_vals, idx):
    if idx is None or idx < 0 or idx >= len(atr_vals):
        return None
    cur = atr_vals[idx]
    if not cur:
        return None
    prev = [v for v in atr_vals[max(0, idx - 100):idx] if v]
    if len(prev) < 20:
        return None
    med = statistics.median(prev)
    if not med:
        return None
    return cur / med


def find_swings(candles, left=2, right=2):
    """پیوت‌های تأییدشده داخل همین برش (برای نقطه i باید right کندل بعدش موجود باشد)."""
    highs, lows = _vals(candles, "high"), _vals(candles, "low")
    out = []
    for i in range(left, len(candles) - right):
        window_h = highs[i - left:i] + highs[i + 1:i + right + 1]
        window_l = lows[i - left:i] + lows[i + 1:i + right + 1]
        if highs[i] > max(window_h):
            out.append({"index": i, "time": candles[i]["time"], "type": "high", "price": highs[i]})
        elif lows[i] < min(window_l):
            out.append({"index": i, "time": candles[i]["time"], "type": "low", "price": lows[i]})
    return out


def market_structure(candles):
    sw = find_swings(candles)
    hs = [s for s in sw if s["type"] == "high"]
    ls = [s for s in sw if s["type"] == "low"]
    bullish = len(hs) >= 2 and len(ls) >= 2 and hs[-1]["price"] > hs[-2]["price"] and ls[-1]["price"] > ls[-2]["price"]
    bearish = len(hs) >= 2 and len(ls) >= 2 and hs[-1]["price"] < hs[-2]["price"] and ls[-1]["price"] < ls[-2]["price"]
    return {"bullish": bool(bullish), "bearish": bool(bearish), "swings": sw,
            "last_high": hs[-1]["price"] if hs else None,
            "last_low": ls[-1]["price"] if ls else None,
            "prev_high": hs[-2]["price"] if len(hs) >= 2 else None,
            "prev_low": ls[-2]["price"] if len(ls) >= 2 else None}


def trend_for(candles, tf_name="M5"):
    cs = normalize(candles)
    res = {"timeframe": tf_name, "direction": None, "checks": {}, "indicators": {},
           "rejections": []}
    if len(cs) < 215:
        res["rejections"].append(f"Insufficient {tf_name} data ({len(cs)}/215)")
        return res
    closes = _vals(cs, "close")
    e50s, e200s = ema_series(closes, 50), ema_series(closes, 200)
    adxs = adx_series(cs, 14)
    i = len(cs) - 1
    price, e50, e200, adx = closes[i], e50s[i], e200s[i], adxs[i]
    slope = (e50s[i] - e50s[i - 5]) if (e50 is not None and e50s[i - 5] is not None) else None
    st = market_structure(cs)
    bull = {"ema50>ema200": e50 is not None and e200 is not None and e50 > e200,
            "price>ema50": e50 is not None and price > e50,
            "ema50_slope_up": slope is not None and slope > 0,
            "HH+HL": st["bullish"],
            "adx>20": adx is not None and adx > 20}
    bear = {"ema50<ema200": e50 is not None and e200 is not None and e50 < e200,
            "price<ema50": e50 is not None and price < e50,
            "ema50_slope_down": slope is not None and slope < 0,
            "LH+LL": st["bearish"],
            "adx>20": adx is not None and adx > 20}
    if all(bull.values()):
        res["direction"] = "CALL"
    elif all(bear.values()):
        res["direction"] = "PUT"
    res["checks"] = {"bullish": bull, "bearish": bear}
    res["indicators"] = {"price": price, "ema50": e50, "ema200": e200,
                         "ema50_slope5": slope, "adx": adx,
                         "structure": {"bullish": st["bullish"], "bearish": st["bearish"],
                                       "last_high": st["last_high"], "last_low": st["last_low"]}}
    if res["direction"] is None:
        res["rejections"].append(f"No clear {tf_name} trend")
    return res


# ---------------------------------------------------------------- patterns
def _rng(c):
    return c["high"] - c["low"]


def _body(c):
    return abs(c["close"] - c["open"])


def bullish_pin(c):
    r = _rng(c)
    if r <= 0:
        return False
    lower = min(c["open"], c["close"]) - c["low"]
    upper = c["high"] - max(c["open"], c["close"])
    return lower >= 2 * _body(c) and c["close"] >= c["low"] + (2 / 3) * r and upper < 0.20 * r


def bearish_pin(c):
    r = _rng(c)
    if r <= 0:
        return False
    upper = c["high"] - max(c["open"], c["close"])
    lower = min(c["open"], c["close"]) - c["low"]
    return upper >= 2 * _body(c) and c["close"] <= c["low"] + (1 / 3) * r and lower < 0.20 * r


def bullish_engulfing(prev, cur):
    return (prev["close"] < prev["open"] and cur["close"] > cur["open"]
            and cur["open"] <= prev["close"] and cur["close"] >= prev["open"])


def bearish_engulfing(prev, cur):
    return (prev["close"] > prev["open"] and cur["close"] < cur["open"]
            and cur["open"] >= prev["close"] and cur["close"] <= prev["open"])


def bullish_rejection(c):
    r = _rng(c)
    if r <= 0:
        return False
    lower = min(c["open"], c["close"]) - c["low"]
    return lower >= 0.50 * r and c["close"] >= c["low"] + (2 / 3) * r


def bearish_rejection(c):
    r = _rng(c)
    if r <= 0:
        return False
    upper = c["high"] - max(c["open"], c["close"])
    return upper >= 0.50 * r and c["close"] <= c["low"] + (1 / 3) * r


def find_pattern(cs, i, direction):
    if i < 1:
        return None
    cur, prev = cs[i], cs[i - 1]
    if _rng(cur) <= 0:
        return None
    if direction == "CALL":
        if bullish_engulfing(prev, cur):
            return "Bullish Engulfing"
        if bullish_pin(cur):
            return "Bullish Pin Bar"
        if bullish_rejection(cur):
            return "Bullish Rejection Candle"
    else:
        if bearish_engulfing(prev, cur):
            return "Bearish Engulfing"
        if bearish_pin(cur):
            return "Bearish Pin Bar"
        if bearish_rejection(cur):
            return "Bearish Rejection Candle"
    return None


def classify_market(asset: str, is_otc=None) -> str:
    a = str(asset or "")
    if is_otc or a.lower().endswith("_otc"):
        return "OTC"
    up = a.upper()
    if any(x in up for x in ("BTC", "ETH", "XRP", "LTC", "DOGE", "ADA", "SOL", "BNB", "DOT", "LNK")):
        return "Crypto"
    return "Forex"


def _last_swing_before(cs, before_idx, kind):
    """آخرین پیوت تأییدشده قبل از کندل سیگنال (بدون استفاده از خود کندل سیگنال)."""
    if before_idx < 5:
        return None
    sw = [s for s in find_swings(cs[:before_idx]) if s["type"] == kind]
    return sw[-1] if sw else None


def _trend_pair(m5, m15, trend5, trend15):
    t5 = trend5 if trend5 is not None else (trend_for(m5, "M5") if m5 else {"direction": None, "rejections": ["no M5 data"]})
    t15 = trend15 if trend15 is not None else (trend_for(m15, "M15") if m15 else {"direction": None, "rejections": ["no M15 data"]})
    return t5, t15


def _payout_ok(payout):
    if payout is None:
        return False, "Payout unavailable"
    try:
        p = float(payout)
    except Exception:
        return False, "Payout unavailable"
    if p < MIN_PAYOUT:
        return False, f"Payout {p:g}% < {MIN_PAYOUT}%"
    return True, ""



def _trend_gate(d5, d15, mode="strict"):
    """دروازه روند M5/M15 بر اساس سطح سخت‌گیری.

    strict: هر دو باید باشند و هم‌جهت.
    balanced: M5 لازم است؛ M15 می‌تواند خنثی باشد ولی نباید مخالف باشد.
    fast: هرکدام که جهت دارد کافی است به شرط نبود تعارض.
    خروجی: (direction, trend_ok, trend_points, passed_labels, rejection)
    """
    opp = {"CALL": "PUT", "PUT": "CALL"}
    if mode == "balanced":
        if d5 and d15 != opp.get(d5):
            pts = 20 if d15 == d5 else 15
            labels = ["M5 Confirmation"] + (["M15 Trend"] if d15 == d5 else [])
            return d5, True, pts, labels, None
        if d5:
            return None, False, 10, [], "M5/M15 trend conflict"
        return None, False, 10, [], "No clear M5 trend (balanced mode needs M5)"
    if mode == "fast":
        if d5 and d15 and d5 != d15:
            return None, False, 10, [], "M5/M15 trend conflict"
        d = d5 or d15
        if d:
            pts = 20 if d5 == d15 else 12
            labels = (["M5 Confirmation"] if d5 else []) + (["M15 Trend"] if d15 and d5 == d15 else [])
            if d15 and not d5:
                labels = ["M15 Trend"]
            return d, True, pts, labels, None
        return None, False, 0, [], "No clear HTF trend (NO TRADE)"
    if d5 and d5 == d15:
        return d5, True, 20, ["M15 Trend", "M5 Confirmation"], None
    if d5 and d15:
        return None, False, 10, [], "M5/M15 trend conflict"
    if d5 or d15:
        return None, False, 10, [], "HTF trend incomplete/conflict (need both M5 and M15)"
    return None, False, 0, [], "No clear HTF trend (NO TRADE)"


# ---------------------------------------------------------------- setup 1
def analyze_setup1(m1, m5=None, m15=None, payout=None, trend5=None, trend15=None,
                   news_blocked=None, trend_mode="strict", min_score=None):
    cs = normalize(m1)
    result = {"setup": "sniper1", "direction": None, "score": 0, "eligible": False,
              "display_only": False, "checks_passed": [], "rejections": [],
              "score_parts": {}, "indicators": {}, "confirmation_time": None,
              "news_status": "blocked" if news_blocked else "unavailable"}
    _ms = ENTRY_SCORE if min_score is None else max(60, min(100, int(min_score)))
    result["trend_mode"] = trend_mode
    result["min_score"] = _ms
    if len(cs) < 70:
        result["rejections"].append(f"Insufficient M1 data ({len(cs)}/70)")
        return result
    i = len(cs) - 1
    cur = cs[i]
    result["confirmation_time"] = cur["time"]
    closes = _vals(cs, "close")
    e20s, e50s = ema_series(closes, 20), ema_series(closes, 50)
    rsis, atrs, adxs = rsi_series(closes, 14), atr_series(cs, 14), adx_series(cs, 14)
    atr, rsi, rsi_prev = atrs[i], rsis[i], rsis[i - 1] if i >= 1 else None
    vratio = volatility_ratio(atrs, i)
    t5, t15 = _trend_pair(m5, m15, trend5, trend15)
    parts = {"trend": 0, "structure": 0, "sweep": 0, "sr": 0, "candle": 0,
             "rsi": 0, "atr": 0, "adx": 0}
    rej = result["rejections"]
    passed = result["checks_passed"]

    d5, d15 = t5.get("direction"), t15.get("direction")
    direction = None
    direction, trend_ok, _tpts, _tlabels, _trej = _trend_gate(d5, d15, trend_mode)
    parts["trend"] = _tpts
    passed += _tlabels
    if _trej:
        rej.append(_trej)
    result["indicators"].update({
        "trend_m5": d5, "trend_m15": d15,
        "trend_m5_detail": t5.get("indicators"), "trend_m15_detail": t15.get("indicators"),
        "ema20": e20s[i], "ema50": e50s[i], "rsi": rsi, "rsi_prev": rsi_prev,
        "atr14": atr, "atr_ratio": vratio, "adx_m1": adxs[i],
        "adx_m5": (t5.get("indicators") or {}).get("adx"),
        "adx_m15": (t15.get("indicators") or {}).get("adx"),
    })
    if direction is None:
        # برای امتیازدهی جزئی، جهت مرجع را از تایم بالاتر بگیر (ورود همچنان ممنوع)
        direction = d15 or d5
    if direction is None:
        result["score_parts"] = parts
        return result
    result["direction"] = direction
    call = direction == "CALL"

    # --- ساختار M1 + BOS/CHoCH
    st = market_structure(cs[:i]) if i >= 10 else {"bullish": False, "bearish": False}
    ref_high = _last_swing_before(cs, i, "high")
    ref_low = _last_swing_before(cs, i, "low")
    bos = False
    if call and ref_high and cur["close"] > ref_high["price"]:
        bos = True
    if not call and ref_low and cur["close"] < ref_low["price"]:
        bos = True
    struct_ok = st["bullish"] if call else st["bearish"]
    if struct_ok:
        parts["structure"] = 10
    elif (st["bullish"] or st["bearish"]):
        parts["structure"] = 5
    if bos:
        parts["structure"] += 5
        passed.append("Break of Structure")
    parts["structure"] = min(15, parts["structure"])
    if struct_ok:
        passed.append("Market Structure")
    result["indicators"]["structure_m1"] = {"bullish": st["bullish"], "bearish": st["bearish"]}

    # --- نقدینگی (Liquidity Sweep)
    sweep = False
    sweep_level = None
    if call and ref_low:
        sweep_level = ref_low["price"]
        sweep = cur["low"] < sweep_level and cur["close"] > sweep_level
    if not call and ref_high:
        sweep_level = ref_high["price"]
        sweep = cur["high"] > sweep_level and cur["close"] < sweep_level
    result["indicators"]["sweep_level"] = sweep_level
    if sweep:
        parts["sweep"] = 20
        passed.append("Liquidity Sweep")
    else:
        rej.append("No liquidity sweep")

    # --- حمایت/مقاومت و پولبک به EMA
    zone_dist_atr = None
    opp_dist_atr = None
    if atr:
        if call:
            levels = [x for x in (ref_low["price"] if ref_low else None, e20s[i], e50s[i]) if x is not None]
            if levels:
                zone_dist_atr = min(abs(cur["close"] - x) for x in levels) / atr
            if ref_high and ref_high["price"] > cur["close"]:
                opp_dist_atr = (ref_high["price"] - cur["close"]) / atr
        else:
            levels = [x for x in (ref_high["price"] if ref_high else None, e20s[i], e50s[i]) if x is not None]
            if levels:
                zone_dist_atr = min(abs(cur["close"] - x) for x in levels) / atr
            if ref_low and ref_low["price"] < cur["close"]:
                opp_dist_atr = (cur["close"] - ref_low["price"]) / atr
    result["indicators"]["zone_distance_atr"] = zone_dist_atr
    result["indicators"]["opposite_distance_atr"] = opp_dist_atr
    zone_ok = zone_dist_atr is not None and zone_dist_atr <= 0.25
    if zone_ok:
        parts["sr"] += 10
        passed.append("Support Zone" if call else "Resistance Zone")
    else:
        rej.append("No valid pullback to support/resistance or EMA zone (<=0.25 ATR)")
    if opp_dist_atr is None or opp_dist_atr >= 0.8:
        parts["sr"] += 5
    else:
        rej.append("Opposite S/R too close (<0.8 ATR)")

    # --- الگوی کندلی + جهت کندل تأیید
    pattern = find_pattern(cs, i, direction)
    result["indicators"]["pattern"] = pattern
    conf_dir_ok = (cur["close"] > cur["open"]) if call else (cur["close"] < cur["open"])
    if pattern and conf_dir_ok:
        parts["candle"] = 15
        passed.append(pattern)
    else:
        if not pattern:
            rej.append("No valid candlestick pattern")
        if not conf_dir_ok:
            rej.append("Confirmation candle direction mismatch")

    # --- RSI
    rsi_ok = False
    if rsi is not None and rsi_prev is not None:
        if call:
            rsi_ok = 35 <= rsi <= 55 and rsi > rsi_prev
        else:
            rsi_ok = 45 <= rsi <= 65 and rsi < rsi_prev
    if rsi_ok:
        parts["rsi"] = 5
        passed.append("RSI Confirmation")
    else:
        rej.append("RSI condition not met")

    # --- ATR / نوسان
    range_i = _rng(cur)
    atr_ok = bool(atr) and vratio is not None and 0.5 <= vratio <= 2.0 and range_i <= 1.8 * atr
    if atr_ok:
        parts["atr"] = 5
        passed.append("Volatility Filter")
    else:
        if not atr:
            rej.append("ATR unavailable")
        elif vratio is None:
            rej.append("ATR median unavailable (volatility unknown)")
        elif not (0.5 <= vratio <= 2.0):
            rej.append(f"Abnormal volatility (ATR ratio {vratio:.2f})")
        if atr and range_i > 1.8 * atr:
            rej.append("Confirmation candle range > 1.8 ATR")
    if range_i <= 0:
        rej.append("Zero-range confirmation candle")

    # --- ADX
    adx_htf = [v for v in ((t5.get("indicators") or {}).get("adx"), (t15.get("indicators") or {}).get("adx")) if v is not None]
    if adx_htf and min(adx_htf) > 20:
        parts["adx"] = 5
        passed.append("ADX Confirmation")
    elif adxs[i] is not None and adxs[i] > 20:
        parts["adx"] = 3

    # --- فیلترها
    pok, pmsg = _payout_ok(payout)
    if not pok:
        rej.append(pmsg)
    if news_blocked:
        rej.append("Economic news window (blocked)")

    score = int(round(sum(parts.values())))
    result["score"] = max(0, min(100, score))
    result["score_parts"] = parts
    if result["score"] < _ms:
        rej.append(f"Score {result['score']} < {_ms}")
    elif result["score"] < ENTRY_SCORE:
        result["display_only"] = True
    result["eligible"] = (direction is not None and trend_ok
                          and not rej and result["score"] >= _ms)
    return result


# ---------------------------------------------------------------- setup 2
def _is_u_shape(closes, range_height):
    if len(closes) < 3 or not range_height:
        return False
    n = len(closes)
    thirds = [closes[:max(1, n // 3)], closes[n // 3:2 * n // 3] or closes[n // 2:n // 2 + 1],
              closes[2 * n // 3:]]
    avgs = [sum(t) / len(t) for t in thirds if t]
    if len(avgs) < 3:
        return False
    return min(avgs[0], avgs[2]) - avgs[1] > 0.60 * range_height


def _impulse_ok(cs, j, atrs, call):
    if j < 1:
        return False, {}
    c, prev = cs[j], cs[j - 1]
    r, b = _rng(c), _body(c)
    atr_j = atrs[j] if j < len(atrs) else None
    if r <= 0 or not atr_j:
        return False, {}
    info = {"range": r, "body": b, "atr": atr_j}
    if call:
        lower = min(c["open"], c["close"]) - c["low"]
        ok = (c["close"] > c["open"] and b >= 0.70 * r and lower <= 0.10 * r
              and 1.0 * atr_j <= r <= 1.8 * atr_j
              and prev["close"] < prev["open"] and _body(prev) < 0.5 * b)
    else:
        upper = c["high"] - max(c["open"], c["close"])
        ok = (c["close"] < c["open"] and b >= 0.70 * r and upper <= 0.10 * r
              and 1.0 * atr_j <= r <= 1.8 * atr_j
              and prev["close"] > prev["open"] and _body(prev) < 0.5 * b)
    return ok, info


def analyze_setup2(m1, m5=None, m15=None, payout=None, trend5=None, trend15=None,
                   news_blocked=None, trend_mode="strict", min_score=None):
    cs = normalize(m1)
    result = {"setup": "sniper2", "direction": None, "score": 0, "eligible": False,
              "display_only": False, "checks_passed": [], "rejections": [],
              "score_parts": {}, "indicators": {}, "confirmation_time": None,
              "news_status": "blocked" if news_blocked else "unavailable"}
    _ms = ENTRY_SCORE if min_score is None else max(60, min(100, int(min_score)))
    result["trend_mode"] = trend_mode
    result["min_score"] = _ms
    if len(cs) < 70:
        result["rejections"].append(f"Insufficient M1 data ({len(cs)}/70)")
        return result
    i = len(cs) - 1
    cur = cs[i]
    result["confirmation_time"] = cur["time"]
    atrs = atr_series(cs, 14)
    atr_i = atrs[i]
    vratio = volatility_ratio(atrs, i)
    t5, t15 = _trend_pair(m5, m15, trend5, trend15)
    d5, d15 = t5.get("direction"), t15.get("direction")
    parts = {"trend": 0, "impulse": 0, "compression": 0, "breakout": 0, "volatility": 0}
    rej, passed = result["rejections"], result["checks_passed"]
    direction = None
    direction, trend_ok, _tpts, _tlabels, _trej = _trend_gate(d5, d15, trend_mode)
    parts["trend"] = _tpts
    passed += _tlabels
    if _trej:
        rej.append(_trej)
    result["indicators"].update({"trend_m5": d5, "trend_m15": d15, "atr14": atr_i,
                                 "atr_ratio": vratio})
    if direction is None:
        direction = d15 or d5
    if direction is None:
        result["score_parts"] = parts
        return result
    result["direction"] = direction
    call = direction == "CALL"

    found = None
    best_partial = None
    for comp_count in (4, 3):
        comp_start = i - comp_count
        j = comp_start - 1
        if j < 1:
            continue
        imp_ok, imp = _impulse_ok(cs, j, atrs, call)
        if not imp:
            continue
        imp_c = cs[j]
        comp = cs[comp_start:i]
        if len(comp) != comp_count:
            continue
        mid = (imp_c["open"] + imp_c["close"]) / 2
        rng_hi = max(c["high"] for c in comp)
        rng_lo = min(c["low"] for c in comp)
        total_range = rng_hi - rng_lo
        u_shape = _is_u_shape([c["close"] for c in comp], total_range)
        if call:
            above_mid = all(c["low"] > mid for c in comp)
            upper_ok = rng_hi <= imp_c["high"] + 0.10 * imp["range"]
            breakout = cur["close"] > rng_hi and cur["close"] > cur["open"]
        else:
            above_mid = all(c["high"] < mid for c in comp)
            upper_ok = rng_lo >= imp_c["low"] - 0.10 * imp["range"]
            breakout = cur["close"] < rng_lo and cur["close"] < cur["open"]
        comp_ok = above_mid and upper_ok and total_range <= 0.40 * imp["range"] and not u_shape
        cand = {"impulse_idx": j, "comp_start": comp_start, "impulse_ok": imp_ok,
                "comp_ok": comp_ok, "breakout": breakout, "midpoint": mid,
                "range_high": rng_hi, "range_low": rng_lo, "total_range": total_range,
                "u_shape": u_shape, "above_mid": above_mid, "impulse": imp}
        if imp_ok and comp_ok and breakout:
            found = cand
            break
        if best_partial is None:
            best_partial = cand
    cand = found or best_partial
    if cand:
        imp_c = cs[cand["impulse_idx"]]
        # امتیاز بخش‌ها
        if cand["impulse_ok"]:
            parts["impulse"] = 25
            passed.append("Power Candle")
        else:
            # امتیاز جزئی ایمپالس
            r, b = cand["impulse"].get("range", 0), cand["impulse"].get("body", 0)
            if r and b >= 0.70 * r:
                parts["impulse"] += 10
        if cand["above_mid"]:
            parts["compression"] += 10
        if cand["total_range"] <= 0.40 * cand["impulse"].get("range", 1e18):
            parts["compression"] += 5
        if not cand["u_shape"]:
            parts["compression"] += 5
        if cand["comp_ok"]:
            parts["compression"] += 5
            passed.append("Trend Compression")
        if cand["breakout"]:
            parts["breakout"] = 20
            passed.append("Range Breakout")
        result["indicators"].update({
            "impulse_time": imp_c["time"], "compression_midpoint": cand["midpoint"],
            "range_high": cand["range_high"], "range_low": cand["range_low"],
            "range_height": cand["total_range"], "u_shape": cand["u_shape"],
        })
        if not cand["impulse_ok"]:
            rej.append("No valid power/impulse candle before compression")
        if not cand["comp_ok"]:
            if cand["u_shape"]:
                rej.append("Compression rejected: U-shape")
            elif not cand["above_mid"]:
                rej.append("Compression rejected: deep correction through midpoint")
            elif cand["total_range"] > 0.40 * cand["impulse"].get("range", 0):
                rej.append("Compression rejected: range > 40% of impulse")
            else:
                rej.append("Compression rejected: range outside impulse extreme")
        if not cand["breakout"]:
            rej.append("No breakout close beyond compression range")
    else:
        rej.append("No impulse + compression structure found")

    if atr_i and vratio is not None and 0.5 <= vratio <= 2.0:
        parts["volatility"] += 5
        passed.append("Volatility Filter")
    else:
        rej.append("Abnormal or unknown volatility (ATR ratio)")
    if atr_i and 0 < _rng(cur) <= 1.8 * atr_i:
        parts["volatility"] += 5
    else:
        rej.append("Trigger candle range > 1.8 ATR or zero")
    pok, pmsg = _payout_ok(payout)
    if not pok:
        rej.append(pmsg)
    if news_blocked:
        rej.append("Economic news window (blocked)")

    result["score"] = max(0, min(100, int(round(sum(parts.values())))))
    result["score_parts"] = parts
    if result["score"] < _ms:
        rej.append(f"Score {result['score']} < {_ms}")
    elif result["score"] < ENTRY_SCORE:
        result["display_only"] = True
    result["eligible"] = (direction is not None and trend_ok
                          and found is not None and not rej and result["score"] >= _ms)
    return result


def analyze_sniper(m1, m5=None, m15=None, payout=None, trend5=None, trend15=None,
                   setup1=True, setup2=True, news_blocked=None,
                   trend_mode="strict", min_score=None):
    results = []
    if setup1:
        results.append(analyze_setup1(m1, m5, m15, payout, trend5, trend15, news_blocked, trend_mode, min_score))
    if setup2:
        results.append(analyze_setup2(m1, m5, m15, payout, trend5, trend15, news_blocked, trend_mode, min_score))
    if not results:
        return {"setup": None, "direction": None, "score": 0, "eligible": False,
                "display_only": False, "checks_passed": [], "rejections": ["No setup enabled"],
                "score_parts": {}, "indicators": {}, "results": []}
    elig = [r for r in results if r.get("eligible")]
    if elig:
        dirs = {r["direction"] for r in elig}
        if len(dirs) > 1:
            return {"setup": None, "direction": None, "score": 0, "eligible": False,
                    "display_only": False, "checks_passed": [],
                    "rejections": ["Conflicting setup signals (CALL vs PUT)"],
                    "score_parts": {}, "indicators": {}, "results": results,
                    "conflict": True}
        best = max(elig, key=lambda r: r["score"])
        return {**best, "results": results}
    best = max(results, key=lambda r: r["score"])
    return {**best, "results": results}


# ---------------------------------------------------------------- backtest
def _tehran_date(ts):
    return _dt.datetime.fromtimestamp(int(ts), tz=TEHRAN_TZ).date().isoformat()


def backtest_asset(asset, m1, m5, m15, payout, initial_balance=1000.0,
                   setup1=True, setup2=True):
    """بک‌تست روی کندل‌های بسته‌شده؛ ورود: اوپن کندل بعد از تأیید؛ خروج: کلوز همان کندل (۶۰ ثانیه)."""
    c1, c5, c15 = normalize(m1), normalize(m5), normalize(m15)
    trades = []
    meta = {"asset": asset, "m1": len(c1), "m5": len(c5), "m15": len(c15),
            "payout_approx": True, "exact_60s_data": True}
    if not c1 or any(c["time"] is None for c in c1[:5]):
        meta["exact_60s_data"] = False
        return trades, meta
    ends5 = [c["time"] + 300 for c in c5]
    ends15 = [c["time"] + 900 for c in c15]
    trend5_cache, trend15_cache = {}, {}

    def get_t5(j):
        if j not in trend5_cache:
            trend5_cache[j] = trend_for(c5[:j], "M5")
        return trend5_cache[j]

    def get_t15(j):
        if j not in trend15_cache:
            trend15_cache[j] = trend_for(c15[:j], "M15")
        return trend15_cache[j]

    balance = float(initial_balance or 1000.0)
    day_state = {}
    last_entry_ts = -10 ** 18
    open_until = -10 ** 18
    for i in range(len(c1) - 1):
        if i < 70:
            continue
        conf_close = c1[i]["time"] + 60
        j5 = bisect.bisect_right(ends5, conf_close)
        j15 = bisect.bisect_right(ends15, conf_close)
        if j5 < 215 or j15 < 215:
            continue
        t5, t15 = get_t5(j5), get_t15(j15)
        if not t5.get("direction") or t5.get("direction") != t15.get("direction"):
            continue
        entry = c1[i + 1]
        entry_ts = entry["time"]
        if entry_ts < open_until or entry_ts - last_entry_ts < 300:
            continue
        dkey = _tehran_date(entry_ts)
        st = day_state.setdefault(dkey, {"start": balance, "pnl": 0.0, "count": 0, "consec": 0})
        if st["count"] >= 10 or st["consec"] >= 3:
            continue
        if st["start"] > 0 and (st["pnl"] <= -0.03 * st["start"] or st["pnl"] >= 0.05 * st["start"]):
            continue
        res = analyze_sniper(c1[:i + 1], None, None, payout, trend5=t5, trend15=t15,
                             setup1=setup1, setup2=setup2)
        if not res.get("eligible"):
            continue
        amount = round(balance * 0.01, 2)
        if amount <= 0:
            continue
        entry_price, exit_price = entry["open"], entry["close"]
        direction = res["direction"]
        if direction == "CALL":
            result = "win" if exit_price > entry_price else ("loss" if exit_price < entry_price else "draw")
        else:
            result = "win" if exit_price < entry_price else ("loss" if exit_price > entry_price else "draw")
        pay = float(payout or 0)
        profit = round(amount * pay / 100.0, 8) if result == "win" else (-amount if result == "loss" else 0.0)
        balance += profit
        st["pnl"] += profit
        st["count"] += 1
        st["consec"] = st["consec"] + 1 if result == "loss" else 0
        last_entry_ts = entry_ts
        open_until = entry_ts + 60
        trades.append({
            "asset": asset, "direction": direction, "setup": res["setup"],
            "score": res["score"], "amount": amount, "payout": pay,
            "entry_price": entry_price, "exit_price": exit_price,
            "entry_time": entry_ts, "expiry_time": entry_ts + 60,
            "hour_tehran": _dt.datetime.fromtimestamp(entry_ts, tz=TEHRAN_TZ).hour,
            "result": result, "profit": profit,
            "reasons": list(res.get("checks_passed") or []),
        })
    meta["final_balance_sim"] = round(balance, 2)
    return trades, meta


def _wilson(wins, n, z=1.96):
    if n == 0:
        return (0.0, 0.0)
    p = wins / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (max(0.0, centre - half), min(1.0, centre + half))


def _stats_of(trades):
    wins = sum(1 for t in trades if t.get("result") == "win")
    losses = sum(1 for t in trades if t.get("result") == "loss")
    draws = sum(1 for t in trades if t.get("result") == "draw")
    net = sum(float(t.get("profit") or 0) for t in trades)
    gross_w = sum(float(t["profit"]) for t in trades if t.get("result") == "win" and float(t.get("profit") or 0) > 0)
    gross_l = abs(sum(float(t["profit"]) for t in trades if t.get("result") == "loss" and float(t.get("profit") or 0) < 0))
    decided = wins + losses
    return {
        "total": len(trades), "wins": wins, "losses": losses, "draws": draws,
        "winrate": round(wins / decided * 100, 2) if decided else 0.0,
        "net_profit": round(net, 2),
        "expected_value": round(net / len(trades), 4) if trades else 0.0,
        "profit_factor": round(gross_w / gross_l, 3) if gross_l > 0 else None,
    }


def performance_report(trades, initial_balance=1000.0, data_meta=None):
    trades = sorted(trades or [], key=lambda t: t.get("entry_time") or 0)
    base = _stats_of(trades)
    # سود تجمعی / حداکثر افت / بدترین رشته ضرر
    cum, peak, max_dd, streak, max_streak = 0.0, 0.0, 0.0, 0, 0
    for t in trades:
        cum += float(t.get("profit") or 0)
        peak = max(peak, cum)
        max_dd = max(max_dd, peak - cum)
        if t.get("result") == "loss":
            streak += 1
            max_streak = max(max_streak, streak)
        elif t.get("result") == "win":
            streak = 0
    win_payouts = []
    for t in trades:
        amt = float(t.get("amount") or 0)
        if t.get("result") == "win" and amt > 0:
            win_payouts.append(float(t.get("profit") or 0) / amt * 100)
    avg_pay = sum(win_payouts) / len(win_payouts) if win_payouts else float((data_meta or {}).get("payout") or 0)
    be = round(100 / (1 + avg_pay / 100.0), 2) if avg_pay > 0 else None
    lo, hi = _wilson(base["wins"], base["wins"] + base["losses"])
    by_asset, by_setup, by_hour = {}, {}, {}
    for t in trades:
        by_asset.setdefault(t.get("asset"), []).append(t)
        by_setup.setdefault(t.get("setup"), []).append(t)
        by_hour.setdefault(t.get("hour_tehran"), []).append(t)
    best_hours = []
    for h, ts in by_hour.items():
        s = _stats_of(ts)
        best_hours.append({"hour": h, "n": s["total"], "winrate": s["winrate"], "net_profit": s["net_profit"]})
    best_hours.sort(key=lambda x: (x["net_profit"], x["winrate"]), reverse=True)
    n = len(trades)
    splits = {}
    if n >= 3:
        bounds = [(0, n // 3), (n // 3, 2 * n // 3), (2 * n // 3, n)]
        for name, (a, b) in zip(("train", "validation", "test"), bounds):
            splits[name] = _stats_of(trades[a:b])
    return {
        **base,
        "max_drawdown": round(max_dd, 2),
        "max_losing_streak": max_streak,
        "break_even_winrate": be,
        "avg_payout": round(avg_pay, 2) if avg_pay else None,
        "ci95_winrate": [round(lo * 100, 2), round(hi * 100, 2)],
        "best_hours": best_hours[:3],
        "by_asset": {k: _stats_of(v) for k, v in sorted(by_asset.items(), key=lambda kv: str(kv[0]))},
        "by_setup": {k: _stats_of(v) for k, v in sorted(by_setup.items(), key=lambda kv: str(kv[0]))},
        "splits": splits,
        "sample_status": ("insufficient" if base["total"] < 30 else
                          ("low" if base["total"] < 100 else "ok")),
        "data_meta": data_meta or {},
        "initial_balance": float(initial_balance or 1000.0),
    }
