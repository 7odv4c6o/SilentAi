"""
موتور تحلیل تکنیکال — بدون وابستگی خارجی (pure python)
ترکیب چند اندیکاتور برای امتیازدهی:
  EMA 20/50 (روند اصلی) + EMA 9/21 (روند کوتاه)
  RSI 14 (مومنتوم / اشباع)
  MACD (تغییر جهت)
  Bollinger Bands (موقعیت قیمت در نوسان)
  کندل آخر (قدرت خریدار/فروشنده)

خروجی: سیگنال CALL / PUT / None + درصد اطمینان + دلیل‌ها
⚠️ هیچ تحلیلی سود را تضمین نمی‌کند. این فقط یک سیستم امتیازدهی است.
"""
from __future__ import annotations


def ema(values: list[float], period: int) -> float | None:
    if len(values) < period:
        return None
    k = 2 / (period + 1)
    e = sum(values[:period]) / period
    for v in values[period:]:
        e = v * k + e * (1 - k)
    return e


def sma(values: list[float], period: int) -> float | None:
    if len(values) < period:
        return None
    return sum(values[-period:]) / period


def rsi(closes: list[float], period: int = 14) -> float | None:
    if len(closes) < period + 1:
        return None
    gains, losses = [], []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    avg_gain = sum(gains[-period:]) / period
    avg_loss = sum(losses[-period:]) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def macd(closes: list[float]) -> tuple[float, float, float] | None:
    """(macd_line, signal_line, histogram) — تقریب با EMA 12/26 و EMA 9 روی MACD"""
    if len(closes) < 35:
        return None
    # EMA سریع/کند روی کل سری (محاسبه مرحله‌ای برای ساخت سری MACD)
    def ema_series(vals, p):
        k = 2 / (p + 1)
        out = []
        e = sum(vals[:p]) / p
        out.extend([e] * (p - 1))
        out.append(e)
        for v in vals[p:]:
            e = v * k + e * (1 - k)
            out.append(e)
        return out

    fast = ema_series(closes, 12)
    slow = ema_series(closes, 26)
    macd_line_series = [f - s for f, s in zip(fast, slow)]
    signal = ema(macd_line_series, 9)
    if signal is None:
        return None
    line = macd_line_series[-1]
    return line, signal, line - signal


def bollinger(closes: list[float], period: int = 20, mult: float = 2.0):
    if len(closes) < period:
        return None
    window = closes[-period:]
    mid = sum(window) / period
    var = sum((x - mid) ** 2 for x in window) / period
    sd = var ** 0.5
    return mid, mid + mult * sd, mid - mult * sd


def analyze(candles: list[dict], min_confidence: int = 62) -> dict:
    """
    candles: لیست دیکشنری با کلیدهای open/high/low/close (قدیمی -> جدید)
    برمی‌گرداند:
      {signal: 'CALL'|'PUT'|None, confidence: 0-100, reasons: [...], indicators: {...}}
    """
    result = {"signal": None, "confidence": 0, "reasons": [], "indicators": {}}
    if not candles or len(candles) < 30:
        result["reasons"].append("کندل کافی نیست")
        return result

    closes = [float(c["close"]) for c in candles]
    highs = [float(c["high"]) for c in candles]
    lows = [float(c["low"]) for c in candles]
    price = closes[-1]

    ema20 = ema(closes, 20)
    ema50 = ema(closes, 50) or ema20
    ema9 = ema(closes, 9)
    ema21 = ema(closes, 21)
    r = rsi(closes)
    m = macd(closes)
    bb = bollinger(closes)

    result["indicators"] = {
        "price": round(price, 5),
        "ema20": round(ema20, 5) if ema20 else None,
        "ema50": round(ema50, 5) if ema50 else None,
        "rsi": round(r, 1) if r is not None else None,
        "macd_hist": round(m[2], 6) if m else None,
        "bb": [round(x, 5) for x in bb] if bb else None,
    }

    score = 0.0  # مثبت = صعودی (CALL)، منفی = نزولی (PUT)
    reasons = []

    # 1) روند اصلی EMA20/50 — وزن بالا
    if ema20 and ema50:
        if ema20 > ema50 and price > ema20:
            score += 22
            reasons.append("روند صعودی: قیمت بالای EMA20 و EMA20 بالای EMA50")
        elif ema20 < ema50 and price < ema20:
            score -= 22
            reasons.append("روند نزولی: قیمت پایین EMA20 و EMA20 پایین EMA50")
        else:
            reasons.append("روند خنثی/متناقض — امتیاز روند داده نشد")

    # 2) روند کوتاه EMA9/21
    if ema9 and ema21:
        if ema9 > ema21:
            score += 10
            reasons.append("روند کوتاه صعودی (EMA9 > EMA21)")
        else:
            score -= 10
            reasons.append("روند کوتاه نزولی (EMA9 < EMA21)")

    # 3) RSI
    if r is not None:
        if 52 <= r <= 68:
            score += 12
            reasons.append(f"RSI در ناحیه قدرت خریدار ({r:.0f})")
        elif 32 <= r <= 48:
            score -= 12
            reasons.append(f"RSI در ناحیه قدرت فروشنده ({r:.0f})")
        elif r > 72:
            score -= 8  # اشباع خرید — ریسک برگشت، CALL نزن
            reasons.append(f"RSI اشباع خرید ({r:.0f}) — پرهیز از CALL")
        elif r < 28:
            score += 8  # اشباع فروش — ریسک برگشت، PUT نزن
            reasons.append(f"RSI اشباع فروش ({r:.0f}) — پرهیز از PUT")
        else:
            reasons.append(f"RSI خنثی ({r:.0f})")

    # 4) MACD
    if m:
        hist = m[2]
        if hist > 0:
            score += 14
            reasons.append("MACD صعودی (هیستوگرام مثبت)")
        else:
            score -= 14
            reasons.append("MACD نزولی (هیستوگرام منفی)")

    # 5) Bollinger — قیمت نزدیک باند بالا/پایین یعنی ریسک برگشت
    if bb:
        mid, upper, lower = bb
        if price >= upper:
            score -= 6
            reasons.append("قیمت روی باند بالایی بولینگر — ریسک برگشت")
        elif price <= lower:
            score += 6
            reasons.append("قیمت روی باند پایینی بولینگر — ریسک برگشت")
        elif price > mid:
            score += 4
        else:
            score -= 4

    # 6) کندل آخر — قدرت بدنه نسبت به سایه
    last = candles[-1]
    o, h, l, c = float(last["open"]), float(last["high"]), float(last["low"]), float(last["close"])
    rng = max(h - l, 1e-9)
    body = c - o
    if body > 0 and body / rng > 0.6:
        score += 8
        reasons.append("کندل آخر بدنه صعودی قوی")
    elif body < 0 and abs(body) / rng > 0.6:
        score -= 8
        reasons.append("کندل آخر بدنه نزولی قوی")

    # نرمال‌سازی امتیاز به اطمینان 0-100 (حداکثر امتیاز تقریبی 72)
    confidence = int(min(100, abs(score) / 72 * 100))
    result["confidence"] = confidence
    result["reasons"] = reasons
    result["score"] = round(score, 1)

    if confidence >= min_confidence:
        result["signal"] = "CALL" if score > 0 else "PUT"
    else:
        result["reasons"].append(f"اطمینان {confidence}٪ کمتر از حد نصاب {min_confidence}٪ — بدون سیگنال")

    return result


def simulate_candles(asset: str, count: int = 60, seed_price: float = 1.1000) -> list[dict]:
    """کندل شبیه‌سازی‌شده برای تست تحلیل بدون اتصال به صرافی."""
    import math
    import random

    rng = random.Random(hash(asset) & 0xFFFFFFFF)
    price = seed_price
    out = []
    for i in range(count):
        drift = 0.00012 * math.sin(i / 6.0)  # موج ملایم برای تست روند
        change = rng.gauss(drift, 0.0006)
        o = price
        c = price * (1 + change)
        h = max(o, c) * (1 + rng.random() * 0.0004)
        l = min(o, c) * (1 - rng.random() * 0.0004)
        out.append({"open": o, "high": h, "low": l, "close": c})
        price = c
    return out
