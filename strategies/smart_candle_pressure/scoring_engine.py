# -*- coding: utf-8 -*-
"""امتیازدهی هوشمند CALL و PUT (ScoringEngine) — جمع وزن‌ها ۱۰۰.

امتیاز استراتژی احتمال برد نیست (۹۰ از ۱۰۰ یعنی احتمال برد ۹۰٪ نیست).
اگر دادهٔ یک معیار در دسترس نباشد امتیاز ساختگی داده نمی‌شود: آن مؤلفه صفر
می‌گیرد و در فهرست missing ثبت می‌شود.
"""


def _clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, float(x)))


class ScoringEngine:
    def __init__(self, cfg):
        self.cfg = cfg

    def score_side(self, side, ctx):
        cfg = self.cfg
        w = cfg.weights or {}
        pressure = ctx.get("pressure") or {}
        candle = ctx.get("candle") or {}
        momentum = ctx.get("momentum") or {}
        structure = ctx.get("structure") or {}
        is_call = side == "CALL"
        comps = {}
        missing = []

        # ۱) فشار جریان سفارش (۲۵)
        key = "order_flow"
        if pressure.get("valid"):
            p = pressure.get("buy_pressure", 50.0) if is_call else pressure.get("sell_pressure", 50.0)
            comps[key] = w.get(key, 0) * _clamp(((p - 50.0) / 50.0))
        else:
            comps[key] = 0.0
            missing.append(key)

        # ۲) مومنتوم قیمت (۱۵)
        key = "momentum"
        atr = structure.get("atr14") or 0.0
        if atr and atr > 0:
            disp_atr = float(momentum.get("displacement_atr") or 0.0)
            val = disp_atr if is_call else -disp_atr
            comps[key] = w.get(key, 0) * _clamp(val / 1.0)
        else:
            comps[key] = 0.0
            missing.append(key)

        # ۳) ساختار کندل زنده (۱۵)
        key = "candle_structure"
        if candle.get("valid"):
            body_part = _clamp(candle.get("body_ratio", 0.0) / 0.8)
            pos = candle.get("close_position", 0.5)
            pos_part = pos if is_call else 1.0 - pos
            opp_wick = candle.get("upper_wick_ratio", 0.0) if is_call else candle.get("lower_wick_ratio", 0.0)
            wick_part = _clamp(1.0 - opp_wick)
            comps[key] = w.get(key, 0) * ((body_part + pos_part + wick_part) / 3.0)
        else:
            comps[key] = 0.0
            missing.append(key)

        # ۴) پایداری فشار در پنجره‌ها (۱۰)
        key = "pressure_stability"
        wins = pressure.get("windows") or {}
        valid_wins = [wins[k] for k in ("1s", "3s", "5s", "10s") if wins.get(k) and getattr(wins[k], "valid", False)]
        if valid_wins:
            attr = "buy_pct" if is_call else "sell_pct"
            agree = sum(1 for x in valid_wins if getattr(x, attr) >= cfg.min_pressure)
            comps[key] = w.get(key, 0) * (agree / 4.0)
        else:
            comps[key] = 0.0
            missing.append(key)

        # ۵) ساختار بازار (۱۰)
        key = "market_structure"
        if structure.get("valid"):
            trend = structure.get("trend")
            want = "up" if is_call else "down"
            if trend == want:
                comps[key] = float(w.get(key, 0))
            elif trend == "range":
                comps[key] = w.get(key, 0) * 0.3
            else:
                comps[key] = 0.0
        else:
            comps[key] = 0.0
            missing.append(key)

        # ۶) حمایت/مقاومت (۱۰)
        key = "support_resistance"
        dist = structure.get("dist_resistance_atr") if is_call else structure.get("dist_support_atr")
        if dist is None:
            comps[key] = 0.0
            missing.append(key)
        else:
            comps[key] = w.get(key, 0) * _clamp((float(dist) - 0.3) / 0.7)

        # ۷) تأیید چندتایم‌فریمه M5/M15 (۵)
        key = "multi_timeframe"
        dirs = [d for d in (ctx.get("m5_dir"), ctx.get("m15_dir")) if d]
        if dirs:
            match = sum(1 for d in dirs if d == side)
            comps[key] = w.get(key, 0) * (match / len(dirs))
        else:
            comps[key] = 0.0
            missing.append(key)

        # ۸) کیفیت نوسان (۵)
        key = "volatility_quality"
        if atr and atr > 0 and candle.get("valid"):
            r = float(candle.get("range") or 0.0) / atr
            if r <= 1.2:
                comps[key] = float(w.get(key, 0))
            elif r >= 2.0:
                comps[key] = 0.0
            else:
                comps[key] = w.get(key, 0) * (1.0 - (r - 1.2) / 0.8)
        else:
            comps[key] = 0.0
            missing.append(key)

        # ۹) زمان ورود (۵)
        key = "entry_timing"
        phase = ctx.get("phase") or ""
        if phase == "entry":
            comps[key] = float(w.get(key, 0))
        elif phase == "confirm":
            comps[key] = w.get(key, 0) * 0.6
        elif phase in ("pressure", "stability"):
            comps[key] = w.get(key, 0) * 0.3
        else:
            comps[key] = 0.0

        total = round(sum(comps.values()), 2)
        return total, {k: round(float(v), 2) for k, v in comps.items()}, missing

    def score_both(self, ctx):
        call, call_comps, call_missing = self.score_side("CALL", ctx)
        put, put_comps, put_missing = self.score_side("PUT", ctx)
        return {
            "call": call, "put": put,
            "call_components": call_comps, "put_components": put_comps,
            "call_missing": call_missing, "put_missing": put_missing,
        }
