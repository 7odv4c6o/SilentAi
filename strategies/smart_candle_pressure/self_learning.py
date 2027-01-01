# -*- coding: utf-8 -*-
"""خودیادگیری تطبیقی (Adaptive Self-Learning) — V2.

بعد از هر معامله (و برای فرصت‌های معامله‌نشده) یک رکورد کامل در ژورنال JSONL
ذخیره می‌شود: قیمت ورود/انقضا، مدت‌های تحلیل و معامله، فشارها، مومنتوم،
نوسان، ساختار کندل، Payout، نتیجه، بیشینهٔ حرکت موافق/ناموافق (MFE/MAE از
مسیر واقعی تیک‌ها) و نتیجهٔ فرضی سایر افق‌های انقضا (Counterfactual).

تشخیص خطا («ورود زود/دیر بود؟ انقضا نامناسب بود؟ برگشت قابل تشخیص بود؟»)
هیوریستیک‌های شفاف و مستند روی همین داده‌هاست، نه مدل جعلی. پارامترهای ریسک
بعد از باخت خودکار تغییر نمی‌کنند؛ تنها کاری که خودکار انجام می‌شود آموزش
دوره‌ای مدل چندبازه‌ای است و مدل جدید فقط وقتی جایگزین می‌شود که در دادهٔ
خارج‌نمونه بهتر باشد (replace_if_better در MultiHorizonPredictor).
"""
import bisect
import json
import os

from .config import DYNAMIC_EXPIRY_DURATIONS


def _norm_path(price_path):
    pts = []
    for item in price_path or []:
        if isinstance(item, (tuple, list)) and len(item) >= 2:
            pts.append((float(item[0]), float(item[1])))
        elif isinstance(item, dict):
            pts.append((float(item.get("ts") or 0), float(item.get("price") or 0)))
    pts.sort()
    return [(ts, p) for ts, p in pts if p > 0]


def price_at(price_path, target_ts, tolerance=4.0):
    """قیمت در نزدیکی زمان هدف؛ اگر تیک در محدودهٔ تلرانس نباشد None (حدس زده نمی‌شود)."""
    pts = _norm_path(price_path)
    if not pts:
        return None
    ts_list = [p[0] for p in pts]
    i = bisect.bisect_left(ts_list, float(target_ts))
    cands = []
    if i < len(pts):
        cands.append(pts[i])
    if i > 0:
        cands.append(pts[i - 1])
    if not cands:
        return None
    best = min(cands, key=lambda x: abs(x[0] - float(target_ts)))
    if abs(best[0] - float(target_ts)) <= float(tolerance):
        return best[1]
    return None


def compute_excursions(price_path, entry_price, direction, entry_ts, expiry_ts):
    """MFE/MAE از مسیر واقعی تیک در بازهٔ معامله؛ بدون مسیر کافی None."""
    pts = [(ts, p) for ts, p in _norm_path(price_path) if float(entry_ts) - 1e-9 <= ts <= float(expiry_ts) + 1e-9]
    if len(pts) < 2:
        return {"mfe": None, "mae": None, "points": len(pts)}
    sign = 1.0 if direction == "CALL" else -1.0
    fav = [sign * (p - float(entry_price)) for _ts, p in pts]
    adv = [-sign * (p - float(entry_price)) for _ts, p in pts]
    return {"mfe": round(max(fav), 8), "mae": round(max(adv), 8), "points": len(pts)}


def evaluate_counterfactuals(price_path, entry_ts, entry_price, direction, durations=None, tolerance=4.0):
    """نتیجهٔ فرضی ورود در همان لحظه با هر مدت انقضا، فقط از تیک واقعی."""
    out = {}
    for d in durations or DYNAMIC_EXPIRY_DURATIONS:
        p = price_at(price_path, float(entry_ts) + int(d), tolerance)
        if p is None:
            out[str(int(d))] = {"price": None, "result": None}
            continue
        if p == float(entry_price):
            res = "draw"
        elif (p > float(entry_price)) == (direction == "CALL"):
            res = "win"
        else:
            res = "loss"
        out[str(int(d))] = {"price": p, "result": res}
    return out


DIAGNOSIS_FA = {
    "expiry_too_short_possible": "اگر مدت انقضا بلندتر بود نتیجه عوض می‌شد (انقضای انتخابی احتمالاً کوتاه بود)",
    "expiry_too_long_possible": "اگر مدت انقضا کوتاه‌تر بود نتیجه عوض می‌شد (انقضای انتخابی احتمالاً بلند بود)",
    "reversal_after_favorable_move": "معامله ابتدا در سود بود ولی بعد برگشت؛ برگشت قیمت پس از ورود رخ داد",
    "pressure_misread_or_no_favorable_move": "معامله تقریباً هیچ‌وقت در سود نرفت؛ فشار احتمالاً اشتباه خوانده شده یا ورود زود بوده",
    "entry_before_confirmation": "ورود قبل از تأیید کامل (وضعیت ادامهٔ حرکت ضعیف/اصلاح موقت) ثبت شده است",
    "entry_into_decaying_pressure": "هنگام ورود فشار غالب در حال زوال بود",
    "entered_near_exhaustion": "ورود نزدیک فرسودگی مومنتوم ثبت شده است",
    "survived_large_adverse_excursion": "برد با وجود حرکت ناموافق بزرگ؛ ورود دیرهنگام بوده و به سود برگشته است",
    "should_have_skipped": "امتیاز/احتمال ورود مرزی بود و معامله باید رد می‌شد",
}


def diagnose(record, counterfactuals):
    codes = []
    result = record.get("trade_result")
    actual_dur = record.get("expiration_duration")
    mfe, mae = record.get("mfe"), record.get("mae")
    cf = counterfactuals or {}
    if result == "loss" and actual_dur is not None:
        longer_win = any(v.get("result") == "win" for k, v in cf.items() if int(k) > int(actual_dur))
        shorter_win = any(v.get("result") == "win" for k, v in cf.items() if int(k) < int(actual_dur))
        if longer_win:
            codes.append("expiry_too_short_possible")
        if shorter_win:
            codes.append("expiry_too_long_possible")
        if mfe is not None and mae is not None:
            if mfe > 0 and mae > mfe:
                codes.append("reversal_after_favorable_move")
            elif mfe <= 0:
                codes.append("pressure_misread_or_no_favorable_move")
    if result == "win" and mfe is not None and mae is not None and mae > 0 and mfe >= 0 and mae > 2 * max(mfe, 1e-12):
        codes.append("survived_large_adverse_excursion")
    state = record.get("entry_state")
    if state in ("WEAK_CONTINUATION", "TEMPORARY_PULLBACK"):
        codes.append("entry_before_confirmation")
    if state == "MOMENTUM_EXHAUSTION":
        codes.append("entered_near_exhaustion")
    verdicts = record.get("persistence_verdicts") or []
    if any("DECAYING" in str(v) or "EXHAUSTING" in str(v) for v in verdicts):
        codes.append("entry_into_decaying_pressure")
    prob = record.get("prob_win")
    if result == "loss" and prob is not None and float(prob) < 0.55:
        codes.append("should_have_skipped")
    return codes


class SelfLearningStore:
    """ژورنال JSONL معاملات و فرصت‌های ردشده برای یادگیری و بازآموزی."""

    def __init__(self, path):
        self.path = path

    def _append(self, record):
        d = os.path.dirname(self.path)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    def append_trade(self, record):
        self._append(record)

    def append_opportunity(self, record):
        self._append(record)

    def load(self, record_type=None):
        out = []
        if not self.path or not os.path.exists(self.path):
            return out
        with open(self.path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                if record_type is None or r.get("record_type") == record_type:
                    out.append(r)
        return out

    def historical_persistence(self):
        vals = []
        for r in self.load():
            v = r.get("persistence_duration_sec")
            if isinstance(v, (int, float)):
                vals.append(float(v))
        if not vals:
            return {"avg_duration_sec": None, "samples": 0}
        return {"avg_duration_sec": round(sum(vals) / len(vals), 2), "samples": len(vals)}

    def summary(self):
        # تک‌مرحله‌ای و بدون پارس کامل: فقط شمارش نوع رکورد (پنل نباید سنگین شود)
        counts = {"trades": 0, "opportunities": 0}
        if not self.path or not os.path.exists(self.path):
            return counts
        with open(self.path, encoding="utf-8") as f:
            for line in f:
                if '"record_type": "trade"' in line:
                    counts["trades"] += 1
                elif '"record_type": "opportunity"' in line:
                    counts["opportunities"] += 1
        return counts


def _base_record(*, kind, asset, market_type, direction, entry_ts, entry_price,
                 buy_pressure, sell_pressure, persistence, momentum_velocity,
                 volatility, candle_structure, payout, entry_state, prob_win, ev,
                 scores, reasons, mh_features=None):
    pers = persistence or {}
    return {
        "record_type": kind,
        "asset": asset,
        "market_type": market_type,
        "selected_direction": direction,
        "entry_ts": float(entry_ts or 0),
        "entry_price": float(entry_price or 0),
        "buy_pressure": float(buy_pressure or 0),
        "sell_pressure": float(sell_pressure or 0),
        "pressure_stability": pers.get("pressure_consistency"),
        "persistence_duration_sec": pers.get("pressure_duration_sec"),
        "persistence_verdicts": list(pers.get("verdicts") or []),
        "momentum": float(momentum_velocity or 0),
        "volatility": volatility,
        "candle_structure": candle_structure or {},
        "payout": payout,
        "entry_state": entry_state,
        "prob_win": prob_win,
        "ev": ev,
        "score_call": (scores or {}).get("call"),
        "score_put": (scores or {}).get("put"),
        "reason_for_entry": list(reasons or []),
        "mh_features": mh_features or {},
    }


def build_trade_record(*, price_path, expiration_duration, expiration_ts=None, trade_result=None,
                       tolerance=4.0, **kw):
    analysis_duration = kw.pop("analysis_duration", None)
    rec = _base_record(kind="trade", **kw)
    rec["analysis_duration_sec"] = float(analysis_duration or 0.0) if analysis_duration is not None else None
    rec["entry_second"] = rec["analysis_duration_sec"]
    rec["expiration_duration"] = int(expiration_duration or 0)
    exp_ts = float(expiration_ts) if expiration_ts is not None else rec["entry_ts"] + rec["expiration_duration"]
    rec["expiration_ts"] = exp_ts
    rec["expiration_price"] = price_at(price_path, exp_ts, tolerance)
    rec["trade_result"] = trade_result
    exc = compute_excursions(price_path, rec["entry_price"], rec["selected_direction"],
                             rec["entry_ts"], exp_ts)
    rec["mfe"] = exc["mfe"]
    rec["mae"] = exc["mae"]
    rec["mfe_mae_points"] = exc["points"]
    cf = evaluate_counterfactuals(price_path, rec["entry_ts"], rec["entry_price"],
                                  rec["selected_direction"], tolerance=tolerance)
    rec["counterfactuals"] = cf
    codes = diagnose(rec, cf)
    rec["diagnosis_codes"] = codes
    rec["reason_for_loss"] = [DIAGNOSIS_FA[c] for c in codes] if trade_result == "loss" else []
    return rec


def build_opportunity_record(*, price_path, tolerance=4.0, **kw):
    analysis_duration = kw.pop("analysis_duration", None)
    rec = _base_record(kind="opportunity", **kw)
    rec["analysis_duration_sec"] = float(analysis_duration) if analysis_duration is not None else None
    rec["entry_second"] = rec["analysis_duration_sec"]
    rec["entered"] = False
    cf = evaluate_counterfactuals(price_path, rec["entry_ts"], rec["entry_price"],
                                  rec["selected_direction"], tolerance=tolerance)
    rec["counterfactuals"] = cf
    would = [d for d, v in cf.items() if v.get("result") == "win"]
    rec["would_win_durations"] = would
    return rec
