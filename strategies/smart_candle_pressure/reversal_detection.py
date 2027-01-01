# -*- coding: utf-8 -*-
"""تشخیص برگشت ناگهانی و خستگی حرکت قبل از ورود (ReversalDetection)."""


class ReversalDetector:
    def check(self, side, pressure, candle, momentum, structure, cfg):
        """برمی‌گرداند (blocked, reasons). side همان جهت سیگنال کاندید است."""
        reasons = []
        is_call = side == "CALL"
        wins = pressure.get("windows") or {}
        w1 = wins.get("1s")
        if w1 is not None and getattr(w1, "valid", False):
            opp = w1.sell_pct if is_call else w1.buy_pct
            if opp >= 65.0:
                reasons.append("برگشت ناگهانی فشار در پنجرهٔ ۱ ثانیهٔ اخیر")
        vel = float(momentum.get("velocity") or 0.0)
        if (is_call and vel < 0) or (not is_call and vel > 0):
            reasons.append("مومنتوم در خلاف جهت سیگنال است (از دست رفتن قدرت)")
        opp_wick = candle.get("upper_wick_ratio", 0.0) if is_call else candle.get("lower_wick_ratio", 0.0)
        if opp_wick >= 0.35:
            reasons.append("سایهٔ مخالف بزرگ: نشانهٔ رد شدن قیمت")
        if int(candle.get("crosses_open") or 0) >= 4:
            reasons.append("تغییر جهت‌های مکرر قیمت نسبت به Open (بی‌تصمیمی)")
        # شکست ناموفق: سقف/کف جدید ولی بسته‌شدن ضعیف در نیمهٔ کندل
        close_pos = candle.get("close_position", 0.5)
        if is_call and close_pos < 0.50 and candle.get("upper_wick_ratio", 0) > 0.25:
            reasons.append("شکست ناموفق رو به بالا و برگشت از سقف")
        if not is_call and close_pos > 0.50 and candle.get("lower_wick_ratio", 0) > 0.25:
            reasons.append("شکست ناموفق رو به پایین و برگشت از کف")
        # جذب سفارش: فشار بالا هست ولی قیمت پیشروی نمی‌کند
        side_p = pressure.get("buy_pressure", 50.0) if is_call else pressure.get("sell_pressure", 50.0)
        atr = structure.get("atr14") or 0.0
        disp = float(momentum.get("displacement") or 0.0)
        if side_p >= 70.0 and atr > 0 and abs(disp) < 0.10 * atr:
            reasons.append("جذب سفارش: فشار بالا ولی قیمت پیشروی نمی‌کند")
        # جهش غیرعادی یک ثانیهٔ اخیر نسبت به ATR
        v1 = float(pressure.get("velocity_1s") or 0.0)
        if atr > 0 and abs(v1) > 0.8 * atr:
            reasons.append("جهش غیرعادی قیمت در ثانیهٔ اخیر (ورود تعقیبی ممنوع)")
        # واگرایی RSI در خلاف جهت
        div = structure.get("divergence")
        if is_call and div == "bearish_rsi":
            reasons.append("واگرایی نزولی RSI در سقف‌های اخیر")
        if not is_call and div == "bullish_rsi":
            reasons.append("واگرایی صعودی RSI در کف‌های اخیر")
        return (len(reasons) > 0, reasons)
