# -*- coding: utf-8 -*-
"""تحلیل مومنتوم قیمت داخل کندل زنده از روی تیک‌ها."""


class MomentumAnalyzer:
    def __init__(self):
        pass

    def analyze(self, pressure_summary, open_price, current_price, atr=0.0):
        vel3 = float(pressure_summary.get("velocity_3s") or 0.0)
        vel10 = float(pressure_summary.get("velocity_10s") or 0.0)
        vel_all = float(pressure_summary.get("velocity") or 0.0)
        disp = float(current_price) - float(open_price)
        direction = 1 if disp > 0 else (-1 if disp < 0 else 0)
        # سرعت غالب از پنجره ۳ ثانیه؛ اگر نامعتبر بود از کل کندل
        vel_main = vel3 if vel3 != 0.0 else vel_all
        return {
            "velocity": vel_main,
            "velocity_3s": vel3,
            "velocity_10s": vel10,
            "acceleration": float(pressure_summary.get("acceleration") or 0.0),
            "displacement": disp,
            "displacement_atr": (disp / atr) if atr and atr > 0 else 0.0,
            "direction": direction,
            "consecutive_up": int(pressure_summary.get("consecutive_up") or 0),
            "consecutive_down": int(pressure_summary.get("consecutive_down") or 0),
            "efficiency": float(pressure_summary.get("efficiency") or 0.0),
        }
