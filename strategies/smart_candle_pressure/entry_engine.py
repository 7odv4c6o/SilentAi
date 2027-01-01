# -*- coding: utf-8 -*-
"""ورود هوشمند لحظه‌ای (SmartEntryEngine) — V2.

در هر تیک یکی از سه تصمیم ENTER_NOW / WAIT / SKIP را می‌گیرد و وضعیت بازار را
به یکی از کلاس‌های مشخص (ادامهٔ قوی، ادامهٔ ضعیف، اصلاح موقت، برگشت روند،
شکست جعلی، فرسودگی مومنتوم، بی‌تصمیمی) نسبت می‌دهد.

ورود فقط وقتی صادر می‌شود که سمت غالب، همهٔ فیلترهای ساختاری را پاس کرده باشد
و ماندگاری فشار هنوز رو به رشد/پایدار باشد و مومنتوم زوال پیدا نکرده باشد.
صرف سبز/قرمز بودن کندل به هیچ وجه کافی نیست.
"""
from dataclasses import dataclass, field

STATE_FA = {
    "STRONG_CONTINUATION": "ادامهٔ قوی حرکت",
    "WEAK_CONTINUATION": "ادامهٔ ضعیف حرکت",
    "TEMPORARY_PULLBACK": "اصلاح موقت قیمت",
    "TREND_REVERSAL": "برگشت روند",
    "FAKE_BREAKOUT": "شکست جعلی",
    "MOMENTUM_EXHAUSTION": "فرسودگی مومنتوم",
    "MARKET_INDECISION": "بی‌تصمیمی بازار",
    "COLLECTING": "در حال جمع‌آوری داده",
    "TOO_LATE": "فرصت این کندل تمام شده",
}


@dataclass
class EntryEval:
    action: str                 # ENTER_NOW | WAIT | SKIP
    side: object = None         # CALL | PUT | None
    state: str = "MARKET_INDECISION"
    reasons: list = field(default_factory=list)
    metrics: dict = field(default_factory=dict)

    @property
    def state_fa(self):
        return STATE_FA.get(self.state, self.state)


class SmartEntryEngine:
    def __init__(self, cfg):
        self.cfg = cfg

    def _classify_blocked(self, reversal_reasons, pressure, candle, momentum, is_call):
        wins = (pressure or {}).get("windows") or {}
        w1 = wins.get("1s")
        opp1 = 0.0
        if w1 is not None and getattr(w1, "valid", False):
            opp1 = w1.sell_pct if is_call else w1.buy_pct
        if opp1 >= 65.0:
            return "TREND_REVERSAL"
        opp_wick = float((candle or {}).get("upper_wick_ratio") or 0.0) if is_call else float((candle or {}).get("lower_wick_ratio") or 0.0)
        if opp_wick >= 0.35:
            return "FAKE_BREAKOUT"
        return "MOMENTUM_EXHAUSTION"

    def evaluate(self, *, passing_sides, scores, failed_filters, reversal_blocked,
                 pressure, candle, momentum, structure, persistence,
                 elapsed, tf, remaining, tick_age):
        cfg = self.cfg
        buy = float((pressure or {}).get("buy_pressure") if (pressure or {}).get("buy_pressure") is not None else 50.0)
        sell = float((pressure or {}).get("sell_pressure", 50.0) or 50.0)
        dom_side = "CALL" if buy >= sell else "PUT"
        dom_p = buy if dom_side == "CALL" else sell
        elapsed_frac = (float(elapsed) / float(tf)) if tf else 0.0
        vel3 = float((momentum or {}).get("velocity_3s") or 0.0)
        vel10 = float((momentum or {}).get("velocity_10s") or 0.0)
        disp_atr = abs(float((momentum or {}).get("displacement_atr") or 0.0))
        pers = persistence or {}
        growth = pers.get("pressure_growth_rate")       # در جهت فشار غالب
        consistency = pers.get("pressure_consistency")
        decay_ratio = pers.get("momentum_decay_ratio")
        wins = (pressure or {}).get("windows") or {}
        w1 = wins.get("1s")
        opp1_dom = 0.0
        if w1 is not None and getattr(w1, "valid", False):
            opp1_dom = w1.sell_pct if dom_side == "CALL" else w1.buy_pct
        broker_min = int(getattr(cfg, "broker_min_expiry", 5) or 5)
        delay = float(getattr(cfg, "execution_delay_sec", 1.0) or 0.0)
        metrics = {
            "dominant_side": dom_side, "dominant_pressure": round(dom_p, 2),
            "opposite_pressure_1s": round(opp1_dom, 2),
            "displacement_atr": round(disp_atr, 3),
            "pressure_growth": growth, "consistency": consistency,
            "momentum_decay_ratio": decay_ratio,
            "acceleration": float((momentum or {}).get("acceleration") or 0.0),
            "remaining": round(float(remaining or 0.0), 2),
        }

        # زمان باقی‌مانده برای کمترین انقضای اجرایی هم کافی نیست ⇒ فرصت تمام
        if float(remaining or 0.0) < broker_min + delay:
            return EntryEval("SKIP", None, "TOO_LATE",
                             [f"تنها {float(remaining or 0):.0f} ثانیه از کندل مانده؛ فرصت این کندل از دست رفته و منتظر کندل بعدی می‌مانیم"],
                             metrics)

        blocked = {s: v for s, v in (reversal_blocked or {}).items() if v and v[0]}
        candidates = [s for s in (passing_sides or []) if s not in blocked]

        if candidates:
            # بهترین سمت کاندید بر اساس امتیاز
            def _score(s):
                return float((scores or {}).get("call" if s == "CALL" else "put") or 0.0)
            side = max(candidates, key=_score)
            is_call = side == "CALL"
            side_sign = 1.0 if is_call else -1.0
            # فشار مخالف ناگهانی در ثانیهٔ اخیر (recheck لحظهٔ ورود)
            w1s = wins.get("1s")
            if w1s is not None and getattr(w1s, "valid", False):
                opp1 = w1s.sell_pct if is_call else w1s.buy_pct
                if opp1 >= float(getattr(cfg, "min_pressure", 65.0) or 65.0):
                    return EntryEval("SKIP", side, "TREND_REVERSAL",
                                     [f"در لحظهٔ ورود فشار مخالف در ثانیهٔ اخیر {opp1:.0f}٪ شده؛ ورود لغو شد"],
                                     metrics)
            # فرسودگی: جابه‌جایی بزرگ + زوال سرعت/شتاب در جهت ورود
            accel_side = float((momentum or {}).get("acceleration") or 0.0) * side_sign
            vel_decaying = bool(decay_ratio is not None and decay_ratio < 0.6) or (
                vel3 * side_sign >= 0 and vel10 * side_sign > 0 and abs(vel3) < 0.6 * abs(vel10))
            if disp_atr >= float(getattr(cfg, "exhaustion_disp_atr", 1.2) or 1.2) and (vel_decaying or accel_side < 0):
                return EntryEval("WAIT", side, "MOMENTUM_EXHAUSTION",
                                 ["بخش اصلی حرکت انجام شده و شتاب در حال کم‌شدن است؛ ورود تعقیبی ممنوع — "
                                  "منتظر اصلاح و تأیید مجدد حرکت می‌مانیم"],
                                 metrics)
            # ضعف ماندگاری فشار (فقط اگر فشار تطبیقی فعال باشد)
            if getattr(cfg, "adaptive_pressure", True):
                if (consistency is not None and consistency < 0.5) or (growth is not None and growth < -1.5):
                    return EntryEval("WAIT", side, "WEAK_CONTINUATION",
                                     ["فشار سمت غالب پایدار نیست/در حال زوال است؛ ادامهٔ حرکت ضعیف ارزیابی شد — منتظر تثبیت"],
                                     metrics)
            if not getattr(cfg, "ai_auto_entry", True):
                return EntryEval("WAIT", side, "STRONG_CONTINUATION",
                                 ["تشخیص ورود هوشمند خاموش است؛ فقط تحلیل انجام می‌شود"], metrics)
            return EntryEval("ENTER_NOW", side, "STRONG_CONTINUATION",
                             [f"ادامهٔ قوی: فشار {side} پایدار و ماندگاری آن {'در حال رشد' if (growth or 0) >= 0 else 'پایدار'} است"],
                             metrics)

        # هیچ سمتی همهٔ فیلترها را پاس نکرد
        if blocked:
            side0 = next(iter(blocked))
            st = self._classify_blocked(blocked[side0][1], pressure, candle, momentum, side0 == "CALL")
            return EntryEval("SKIP", side0, st,
                             [f"{side0} توسط تشخیص برگشت رد شد: " + "؛ ".join(blocked[side0][1])], metrics)

        # آیا نشانهٔ اصلاح موقت هست؟ فشار ۱۰ ثانیه هنوز غالب ولی سرعت اخیر خلاف جهت شده
        w10 = wins.get("10s")
        dom10 = None
        if w10 is not None and getattr(w10, "valid", False):
            dom10 = w10.buy_pct if dom_side == "CALL" else w10.sell_pct
        vel_recent_opp = (vel3 < 0 if dom_side == "CALL" else vel3 > 0)
        min_p = float(getattr(cfg, "min_pressure", 65.0) or 65.0)
        if dom10 is not None and dom10 >= min_p and vel_recent_opp and float((candle or {}).get("distance_from_open") or 0.0) * (1 if dom_side == "CALL" else -1) > 0:
            return EntryEval("WAIT", dom_side, "TEMPORARY_PULLBACK",
                             ["اصلاح موقت: فشار بلندمدت‌تر هنوز غالب است ولی سرعت اخیر برگشته؛ منتظر تأیید مجدد حرکت"], metrics)

        fails = (failed_filters or {}).get(dom_side) or []
        if dom_p >= min_p and elapsed_frac < 0.75:
            return EntryEval("WAIT", dom_side, "WEAK_CONTINUATION",
                             ["فشار غالب هست ولی همهٔ شرایط ورود کامل نیست" + (": " + "؛ ".join(fails[:3]) if fails else "")], metrics)

        if elapsed_frac < 0.4 and abs(buy - sell) < 15.0:
            return EntryEval("WAIT", None, "MARKET_INDECISION",
                             ["اوایل کندل و فشار دو سمت نزدیک است؛ جمع‌آوری داده ادامه دارد"], metrics)

        return EntryEval("SKIP", None, "MARKET_INDECISION",
                         ["شرایط ورود کامل نشد و فرصت این کندل رو به پایان است؛ معامله رد شد"], metrics)
