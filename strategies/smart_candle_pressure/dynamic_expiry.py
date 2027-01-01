# -*- coding: utf-8 -*-
"""انتخاب پویای مدت معامله (DynamicExpiryEngine) — V2.

سه حالت:
- same_candle: پایان معامله هم‌زمان با بسته‌شدن کندل جاری (قانونی، بدون احتمال).
- dynamic: انتخاب خودکار مدت از بین افق‌های ثابت پشتیبانی‌شده/پیکربندی‌شده.
- hybrid (پیش‌فرض): مقایسهٔ «بستن کندل» با همهٔ افق‌های ثابت و انتخاب بهترین
  ارزیابی آماری معتبر.

برای هر افق، احتمال‌ها فقط از MultiHorizonPredictor (دادهٔ واقعی اعتبارسنجی‌شده
خارج‌نمونه) می‌آیند. افقی که مدل معتبر ندارد حذف می‌شود؛ اگر هیچ افقی EV مثبتِ
تعدیل‌شده با عدم‌قطعیت نداشته باشد، معامله انجام نمی‌شود. هیچ درصدی جعل نمی‌شود.

محدودیت بروکر: API فعلی Pocket Option فهرست رسمی مدت‌های پشتیبانی‌شده یا
انقضای مطلق زمانی نمی‌دهد؛ مدت انتخاب‌شده همان عدد ثانیه‌ای است که به
place_order داده می‌شود و بروکر ممکن است مدتی را رد کند (آن‌گاه سفارش ثبت
نشده گزارش و در ژورنال ثبت می‌شود).
"""
from .config import DYNAMIC_EXPIRY_DURATIONS
from .expiry_engine import SmartExpiryEngine
from .prediction_model import breakeven_probability, expected_value


class DynamicExpiryEngine:
    def __init__(self, cfg, predictor=None, supported_durations=None):
        self.cfg = cfg
        self.predictor = predictor
        if supported_durations:
            try:
                self.supported = sorted({int(x) for x in supported_durations if int(x) > 0})
            except Exception:
                self.supported = None
        else:
            self.supported = None
        self.last_evals = []

    def candidate_durations(self):
        cfg = self.cfg
        lo = int(getattr(cfg, "broker_min_expiry", 5) or 5)
        hi = int(getattr(cfg, "broker_max_expiry", 3600) or 3600)
        src = self.supported if self.supported else list(getattr(cfg, "dynamic_expiry_candidates", DYNAMIC_EXPIRY_DURATIONS) or DYNAMIC_EXPIRY_DURATIONS)
        return sorted({int(d) for d in src if lo <= int(d) <= hi})

    def _legacy_same_candle(self, candle_open_time, tf, now_ts):
        cfg = self.cfg
        # SmartExpiryEngine برای هر mode غیر fixed رفتار same_candle دارد
        return SmartExpiryEngine(cfg).compute(candle_open_time, tf, now_ts)

    def evaluate(self, *, side, payout_pct, mh_features, candle_open_time, tf, now_ts,
                 persistence=None, tick_age=0.0):
        """برمی‌گرداند (choice|None, evals, reasons_fa)."""
        cfg = self.cfg
        mode = getattr(cfg, "expiry_mode", "hybrid") or "hybrid"
        self.last_evals = []
        if mode == "fixed":
            r = SmartExpiryEngine(cfg).compute(candle_open_time, tf, now_ts)
            if r is None:
                return None, [], ["مدت انقضای ثابت در محدودهٔ مجاز بروکر نیست"]
            choice = {"duration": r["duration"], "target_expiry": r["target_expiry"],
                      "mode": "fixed", "horizon_key": str(r["duration"]),
                      "prob_win": None, "prob_up": None, "ev": None, "adjusted_ev": None,
                      "breakeven": None, "uncertainty": None, "samples": None,
                      "reversal_probability": None, "execution_risk": "UNKNOWN"}
            return choice, [], [f"انقضای ثابت {r['duration']} ثانیه (حالت دستی)"]
        if mode == "same_candle":
            r = self._legacy_same_candle(candle_open_time, tf, now_ts)
            if r is None:
                return None, [], ["زمان کافی تا بسته‌شدن کندل برای انقضای هم‌زمان نیست؛ معامله انجام نشد"]
            choice = {"duration": r["duration"], "target_expiry": r["target_expiry"],
                      "mode": "same_candle", "horizon_key": "same_candle",
                      "prob_win": None, "prob_up": None, "ev": None, "adjusted_ev": None,
                      "breakeven": None, "uncertainty": None, "samples": None,
                      "reversal_probability": None, "execution_risk": "UNKNOWN"}
            return choice, [], [f"انقضای سرِ کندل: {r['duration']} ثانیه"]

        # dynamic / hybrid: نیازمند پرداخت معلوم و مدل احتمالی معتبر
        if payout_pct is None or float(payout_pct) <= 0:
            return None, [], ["Payout نماد معلوم نیست؛ محاسبهٔ ارزش مورد انتظار ممکن نیست و معامله انجام نشد"]
        payout_ratio = float(payout_pct) / 100.0
        breakeven = breakeven_probability(payout_ratio)
        is_call = side == "CALL"
        delay = float(getattr(cfg, "execution_delay_sec", 1.0) or 0.0)
        entry_ts = float(now_ts) + delay

        candidates = []   # (horizon_key, duration, target_expiry)
        if mode == "hybrid":
            r = self._legacy_same_candle(candle_open_time, tf, now_ts)
            if r is not None:
                candidates.append(("same_candle", int(r["duration"]), float(r["target_expiry"])))
            else:
                self.last_evals.append({"horizon_key": "same_candle", "duration": None,
                                        "available": False,
                                        "reason_fa": "بستن کندل: زمان باقی‌مانده کافی نیست"})
        for d in self.candidate_durations():
            candidates.append((str(d), int(d), entry_ts + int(d)))

        best = None
        for hk, dur, target in candidates:
            pred = self.predictor.predict(hk, mh_features) if self.predictor is not None else None
            if pred is None:
                self.last_evals.append({"horizon_key": hk, "duration": dur, "available": False,
                                        "reason_fa": "دادهٔ واقعی اعتبارسنجی‌شده برای این افق نیست؛ افق حذف شد"})
                continue
            p_up = float(pred["prob_up"])
            draw = float(pred.get("draw_rate") or 0.0)
            win_raw = p_up if is_call else (1.0 - p_up)
            p_win = win_raw * (1.0 - draw)
            p_loss = (1.0 - win_raw) * (1.0 - draw)
            ev = expected_value(p_win / (p_win + p_loss) if (p_win + p_loss) > 0 else 0.0, payout_ratio) * (p_win + p_loss) if (p_win + p_loss) > 0 else None
            # ساده و دقیق: EV هر واحد مبلغ = Pwin*Payout - Ploss (تساوی بی‌سود/ضرر)
            ev = round(p_win * payout_ratio - p_loss, 6)
            unc = float(pred.get("uncertainty") or 0.0)
            adj = round(ev - float(getattr(cfg, "mh_uncertainty_penalty", 1.0) or 0.0) * unc, 6)
            pers = persistence or {}
            if float(tick_age or 0) > float(getattr(cfg, "max_tick_age_sec", 4.0) or 4.0):
                risk = "HIGH"
            elif unc > 0.15:
                risk = "MEDIUM"
            else:
                risk = "LOW"
            ev_rec = {"horizon_key": hk, "duration": dur, "available": bool(adj > 0 and ev > 0),
                      "prob_up": round(p_up, 4), "prob_win": round(p_win, 4),
                      "prob_loss": round(p_loss, 4), "draw_rate": round(draw, 4),
                      "reversal_probability": round(p_loss, 4),
                      "momentum_persistence": pers.get("pressure_consistency"),
                      "pressure_persistence_duration_sec": pers.get("pressure_duration_sec"),
                      "expected_value": ev, "adjusted_ev": adj,
                      "breakeven_probability": round(breakeven, 4),
                      "uncertainty": round(unc, 4), "samples": pred.get("samples"),
                      "oos_brier": pred.get("oos_brier"), "execution_risk": risk,
                      "reason_fa": "" if adj > 0 else "EV تعدیل‌شده با عدم‌قطعیت مثبت نیست"}
            self.last_evals.append(ev_rec)
            if ev_rec["available"] and (best is None or adj > best[0]):
                best = (adj, {"duration": dur, "target_expiry": target, "mode": mode,
                              "horizon_key": hk, "prob_win": round(p_win, 4),
                              "prob_up": round(p_up, 4), "ev": ev, "adjusted_ev": adj,
                              "breakeven": round(breakeven, 4), "uncertainty": round(unc, 4),
                              "samples": pred.get("samples"),
                              "reversal_probability": round(p_loss, 4),
                              "execution_risk": risk})
        if best is None:
            return None, self.last_evals, [
                "هیچ افق انقضایی ارزیابی آماری معتبر با ارزش مورد انتظار مثبت ندارد "
                "(دادهٔ کافی/EV کافی نیست)؛ معامله انجام نشد"]
        choice = best[1]
        return choice, self.last_evals, [
            f"انقضای پویا انتخاب شد: {choice['duration']} ثانیه "
            f"(افق {choice['horizon_key']}) | احتمال برد مدل {choice['prob_win']:.0%} روی "
            f"{choice['samples']} نمونهٔ واقعی | EV {choice['ev']:+.3f} | عدم‌قطعیت ±{choice['uncertainty']:.2f}"]
