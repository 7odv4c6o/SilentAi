# -*- coding: utf-8 -*-
"""تشخیص ماندگاری فشار (Pressure Persistence Detection) — V2.

فقط مقدار لحظه‌ای فشار کافی نیست؛ این ماژول از روی سری تیک‌ها مشخص می‌کند
فشار سمت غالب در حال رشد است یا در حال تمام‌شدن، چه مدت پایدار مانده،
آیا سمت مخالف در حال بازگشت است و مومنتوم در حال زوال است یا نه.

همه خروجی‌ها از تیک‌های واقعی محاسبه می‌شوند. اگر داده کافی نباشد مقدارها
None برمی‌گردند (عدد ساختگی تولید نمی‌شود). «persistence_score» یک امتیاز
هیوریستیک ۰..۱ برای رتبه‌بندی است، نه احتمال.
"""
import math


def _norm_ticks(ticks):
    out = []
    for t in ticks or []:
        if hasattr(t, "ts") and hasattr(t, "price"):
            out.append((float(t.ts), float(t.price)))
        elif isinstance(t, dict):
            out.append((float(t.get("ts") or 0), float(t.get("price") or 0)))
        elif isinstance(t, (tuple, list)) and len(t) >= 2:
            out.append((float(t[0]), float(t[1])))
    out.sort()
    return [(ts, p) for ts, p in out if p > 0]


def _slope(points):
    """شیب خطی (واحد بر ثانیه) سری [(ts, value)]؛ اگر نقاط کم باشد None."""
    if len(points) < 3:
        return None
    n = len(points)
    mx = sum(p[0] for p in points) / n
    my = sum(p[1] for p in points) / n
    den = sum((p[0] - mx) ** 2 for p in points)
    if den <= 0:
        return None
    return sum((p[0] - mx) * (p[1] - my) for p in points) / den


def _buy_series(ticks, now, window_sec=5.0):
    """سری تخمین فشار خرید (٪) در پنجرهٔ متحرک؛ همان برآوردگر PressureAnalyzer."""
    pts = [(ts, p) for ts, p in ticks if ts <= now + 1e-9]
    series = []
    for i in range(len(pts)):
        t_i = pts[i][0]
        win = [p for p in pts[: i + 1] if t_i - window_sec < p[0] <= t_i]
        if len(win) < 3:
            continue
        pos = neg = 0
        pos_disp = neg_disp = 0.0
        for a, b in zip(win, win[1:]):
            d = b[1] - a[1]
            if d > 0:
                pos += 1
                pos_disp += d
            elif d < 0:
                neg += 1
                neg_disp += -d
        if pos + neg == 0 or pos_disp + neg_disp <= 0:
            continue
        buy = 100.0 * (0.5 * (pos / (pos + neg)) + 0.5 * (pos_disp / (pos_disp + neg_disp)))
        series.append((t_i, buy))
    return series


class PressurePersistenceAnalyzer:
    def analyze(self, ticks, pressure, momentum, candle, structure=None, historical=None, now_ts=None):
        Now = float(now_ts) if now_ts is not None else None
        tk = _norm_ticks(ticks)
        if Now is None:
            Now = tk[-1][0] if tk else 0.0
        buy = float((pressure or {}).get("buy_pressure") if (pressure or {}).get("buy_pressure") is not None else 50.0)
        is_call_dom = buy >= 50.0
        sign = 1.0 if is_call_dom else -1.0

        series = _buy_series(tk, Now)
        dom_series = [(ts, v if is_call_dom else 100.0 - v) for ts, v in series]
        last10 = [(ts, v) for ts, v in dom_series if Now - 10.0 <= ts <= Now]
        last3 = [(ts, v) for ts, v in dom_series if Now - 3.0 <= ts <= Now]
        growth10 = _slope(last10)          # ٪ بر ثانیه، در جهت سمت غالب
        growth3 = _slope(last3)
        growth_dom = growth10 if growth10 is not None else growth3

        # مدت پایداری: از انتها به عقب تا وقتی فشار غالب بالای ۶۰٪ مانده
        duration = 0.0
        if dom_series and dom_series[-1][1] >= 60.0:
            t_end = dom_series[-1][0]
            t_start = t_end
            for ts, v in reversed(dom_series):
                if v >= 60.0:
                    t_start = ts
                else:
                    break
            duration = t_end - t_start

        recent = [(ts, v) for ts, v in dom_series if Now - 15.0 <= ts <= Now]
        consistency = (sum(1 for _ts, v in recent if v >= 60.0) / len(recent)) if recent else None

        # فرسودگی مومنتوم: سرعت ۳ ثانیه در برابر ۱۰ ثانیه (در جهت حرکت غالب قیمت)
        vel3 = float((momentum or {}).get("velocity_3s") or 0.0)
        vel10 = float((momentum or {}).get("velocity_10s") or 0.0)
        disp_sign = 1.0 if float((momentum or {}).get("displacement") or 0.0) >= 0 else -1.0
        if vel10 * disp_sign > 0:
            decay_ratio = (vel3 * disp_sign) / (vel10 * disp_sign)
        else:
            decay_ratio = None
        momentum_decaying = bool(decay_ratio is not None and decay_ratio < 0.6)

        # بازگشت سمت مخالف: شیب فشار غالب منفی و فشار مخالف پنجرهٔ ۱ث بالا
        wins = (pressure or {}).get("windows") or {}
        w1 = wins.get("1s")
        opp1 = None
        if w1 is not None and getattr(w1, "valid", False):
            opp1 = w1.sell_pct if is_call_dom else w1.buy_pct
        opposite_recovering = bool(
            (growth_dom is not None and growth_dom < -1.0) and (opp1 is not None and opp1 >= 60.0))

        # فرکانس تغییر جهت تیک‌ها در ۱۰ ثانیهٔ اخیر (نویز بازار)
        recent_tk = [(ts, p) for ts, p in tk if Now - 10.0 <= ts <= Now]
        changes = 0
        prev = 0
        for a, b in zip(recent_tk, recent_tk[1:]):
            d = 1 if b[1] > a[1] else (-1 if b[1] < a[1] else 0)
            if d != 0 and prev != 0 and d != prev:
                changes += 1
            if d != 0:
                prev = d
        span = (recent_tk[-1][0] - recent_tk[0][0]) if len(recent_tk) >= 2 else 0.0
        dir_change_freq = (changes / span) if span > 0 else 0.0

        # ماندگاری تاریخی (از ژورنال خودیادگیری؛ اگر داده نباشد None)
        hist_avg = None
        hist_n = 0
        if isinstance(historical, dict):
            hist_avg = historical.get("avg_duration_sec")
            hist_n = int(historical.get("samples") or 0)
            if hist_avg is not None:
                hist_avg = float(hist_avg)

        growing = bool(growth_dom is not None and growth_dom > 0.5)
        decaying = bool(growth_dom is not None and growth_dom < -0.5)
        score = None
        if consistency is not None and growth_dom is not None:
            g_part = max(0.0, min(1.0, (growth_dom + 2.0) / 4.0))
            m_part = 0.5 if decay_ratio is None else max(0.0, min(1.0, decay_ratio))
            score = round(0.5 * consistency + 0.3 * g_part + 0.2 * m_part, 4)

        verdicts = []
        if growing:
            verdicts.append("BUY_GROWING" if is_call_dom else "SELL_GROWING")
        if decaying:
            verdicts.append("BUY_DECAYING" if is_call_dom else "SELL_DECAYING")
        if opposite_recovering:
            verdicts.append("OPPOSITE_RECOVERING")
        if momentum_decaying and duration >= 5.0:
            verdicts.append("MOMENTUM_EXHAUSTING")
        if not verdicts and consistency is not None:
            verdicts.append("STABLE_DOMINANT" if consistency >= 0.7 else "WEAK_DOMINANT")

        def rnd(x):
            return round(float(x), 6) if x is not None else None

        return {
            "available": bool(series),
            "dominant_side": "CALL" if is_call_dom else "PUT",
            "pressure_growth_rate": rnd(growth_dom),          # ٪/ثانیه در جهت غالب
            "pressure_growth_rate_3s": rnd(growth3),
            "pressure_decay_rate": rnd(max(0.0, -growth_dom)) if growth_dom is not None else None,
            "pressure_duration_sec": round(duration, 2),
            "pressure_consistency": rnd(consistency),
            "momentum_decay_ratio": rnd(decay_ratio),
            "momentum_decaying": momentum_decaying,
            "opposite_recovering": opposite_recovering,
            "opposite_pressure_1s": rnd(opp1),
            "direction_change_freq": rnd(dir_change_freq),
            "efficiency": rnd((pressure or {}).get("efficiency")),
            "historical_avg_duration_sec": rnd(hist_avg),
            "historical_samples": hist_n,
            "persistence_score": score,
            "verdicts": verdicts,
        }
