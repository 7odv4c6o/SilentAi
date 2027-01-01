# -*- coding: utf-8 -*-
"""مدت تحلیل پویا (Dynamic Analysis Duration) — تصمیم‌گیری مرحله‌ای در هر تیک.

هیچ پنجرهٔ زمانی ثابتی وجود ندارد: در هر تیک سه وضعیت ممکن است برگردد:
- COLLECTING: داده کافی نیست؛ تحلیل ادامه پیدا می‌کند.
- READY: داده کافی است؛ موتور ورود در همین لحظه می‌تواند ورود را ارزیابی کند.
- REJECTED: بازار نامناسب شده یا فرصت این کندل از دست رفته؛ منتظر کندل بعد.

قدرت زیاد در چند تیک ابتدایی به‌تنهایی کافی نیست؛ حداقل تیک و حداقل زمان
مشاهده (مقیاس‌شده با تایم‌فریم) باید پر شده باشد.
"""
from dataclasses import dataclass, field


@dataclass
class AnalysisEval:
    status: str                 # COLLECTING | READY | REJECTED
    phase: str = "pressure"     # سازگار با امتیازدهی قبلی
    reasons: list = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    min_elapsed: float = 0.0


class DynamicAnalysisEngine:
    def __init__(self, cfg):
        self.cfg = cfg

    def evaluate(self, *, pressure, candle, momentum, structure, persistence,
                 elapsed, tf, tick_age, tick_count):
        cfg = self.cfg
        tf = float(tf or 60)
        elapsed = float(elapsed or 0.0)
        remaining = max(tf - elapsed, 0.0)
        min_elapsed = float(getattr(cfg, "min_analysis_elapsed_sec", 8.0) or 8.0) * (tf / 60.0)
        buy = float((pressure or {}).get("buy_pressure") if (pressure or {}).get("buy_pressure") is not None else 50.0)
        sell = float((pressure or {}).get("sell_pressure", 50.0) or 50.0)
        dom_is_call = buy >= sell
        wins = (pressure or {}).get("windows") or {}
        attr = "buy_pct" if dom_is_call else "sell_pct"
        valid_wins = [wins[k] for k in ("1s", "3s", "5s", "10s") if wins.get(k) and getattr(wins[k], "valid", False)]
        stable_cnt = sum(1 for w in valid_wins if getattr(w, attr) >= float(getattr(cfg, "min_pressure", 65.0) or 65.0))
        atr = float((structure or {}).get("atr14") or 0.0)
        rng = float((candle or {}).get("range") or 0.0)
        volatility = (rng / atr) if atr > 0 else None
        tick_freq = (float(tick_count or 0) / elapsed) if elapsed > 0 else 0.0
        vel = float((momentum or {}).get("velocity") or 0.0)
        metrics = {
            "buyer_pressure": round(buy, 2),
            "seller_pressure": round(sell, 2),
            "pressure_stability_windows": stable_cnt,
            "pressure_acceleration": float((momentum or {}).get("acceleration") or 0.0),
            "momentum_strength": float((momentum or {}).get("displacement_atr") or 0.0),
            "tick_frequency": round(tick_freq, 3),
            "price_velocity": vel,
            "market_volatility": round(volatility, 4) if volatility is not None else None,
            "candle_strength": float((candle or {}).get("body_ratio") or 0.0),
            "directional_consistency": (persistence or {}).get("pressure_consistency"),
            "trend": (structure or {}).get("trend"),
            "trend_strength": 1 if (structure or {}).get("trend") == ("up" if dom_is_call else "down") else 0,
            "reversal_flags": list((persistence or {}).get("verdicts") or []),
            "market_noise_crosses_open": int((candle or {}).get("crosses_open") or 0),
            "direction_change_freq": (persistence or {}).get("direction_change_freq"),
            "data_quality_tick_age": float(tick_age if tick_age is not None else 0.0),
            "remaining_time": round(remaining, 2),
            "elapsed": round(elapsed, 2),
            "min_elapsed_required": round(min_elapsed, 2),
        }

        insufficient = []
        if int(tick_count or 0) < int(getattr(cfg, "min_analysis_ticks", 6) or 6):
            insufficient.append(f"تیک‌های کافی نیست ({tick_count} از {int(getattr(cfg, 'min_analysis_ticks', 6) or 6)})")
        if elapsed < min_elapsed:
            insufficient.append(f"حداقل زمان مشاهده پر نشده ({elapsed:.0f} از {min_elapsed:.0f} ثانیه)")
        if not (pressure or {}).get("valid"):
            insufficient.append("تیک جهت‌دار کافی برای تخمین فشار وجود ندارد")
        if float(tick_age or 0) > float(getattr(cfg, "max_tick_age_sec", 4.0) or 4.0):
            insufficient.append(f"دادهٔ تیک کهنه است (آخرین تیک {float(tick_age):.1f} ثانیه پیش)")

        unsuitable = []
        broker_min = int(getattr(cfg, "broker_min_expiry", 5) or 5)
        delay = float(getattr(cfg, "execution_delay_sec", 1.0) or 0.0)
        if remaining < broker_min + delay:
            unsuitable.append("زمان باقی‌ماندهٔ کندل برای هیچ انقضای اجرایی کافی نیست؛ فرصت این کندل تمام شده")
        if rng <= 0:
            unsuitable.append("رنج کندل صفر است؛ بازار مرده/داده ناقص")
        crosses = int((candle or {}).get("crosses_open") or 0)
        elapsed_frac = elapsed / tf if tf else 0.0
        if crosses >= 5 and elapsed_frac > 0.4:
            unsuitable.append(f"قیمت بارها از Open عبور کرده ({crosses} بار)؛ بی‌تصمیمی و فرصت از دست رفته")
        if (candle or {}).get("doji") and elapsed_frac > 0.5:
            unsuitable.append("کندل دوجی و بدون جهت شده؛ ادامهٔ تحلیل این کندل بی‌فایده است")

        if unsuitable:
            return AnalysisEval(status="REJECTED", phase="closed", reasons=unsuitable,
                                metrics=metrics, min_elapsed=min_elapsed)
        if insufficient:
            if elapsed_frac < 0.15:
                phase = "pressure"
            elif elapsed_frac < 0.35:
                phase = "stability"
            else:
                phase = "confirm"
            return AnalysisEval(status="COLLECTING", phase=phase,
                                reasons=["در حال جمع‌آوری داده برای تصمیم: " + "؛ ".join(insufficient)],
                                metrics=metrics, min_elapsed=min_elapsed)
        return AnalysisEval(status="READY", phase="entry", reasons=[], metrics=metrics,
                            min_elapsed=min_elapsed)
