# -*- coding: utf-8 -*-
"""زمان انقضای هوشمند معامله (SmartExpiryEngine).

حالت پیش‌فرض same_candle: معامله دقیقاً هم‌زمان با بسته شدن همان کندل زنده
تمام می‌شود (مدت = زمان باقی‌مانده تا مرز کندل منهای تأخیر اجرا).
حالت fixed برای آزمایش زمان‌های جایگزین (۱۵/۲۰/۳۰/۴۵/۶۰ ثانیه) است و فقط
اگر بروکر آن مدت را بپذیرد استفاده می‌شود.
"""


class SmartExpiryEngine:
    def __init__(self, cfg):
        self.cfg = cfg

    def compute(self, candle_open_time, tf_sec, now_ts):
        cfg = self.cfg
        close_t = float(candle_open_time) + float(tf_sec)
        remaining = close_t - float(now_ts) - float(cfg.execution_delay_sec or 0.0)
        if cfg.expiry_mode == "fixed":
            d = int(cfg.expiry_fixed_sec or 60)
            if d < int(cfg.broker_min_expiry or 5) or d > int(cfg.broker_max_expiry or 3600):
                return None
            return {"duration": d, "target_expiry": float(now_ts) + d,
                    "mode": "fixed", "remaining": remaining}
        # same_candle
        need = max(float(cfg.broker_min_expiry or 5), float(cfg.min_remaining_sec or 0.0))
        if remaining < need:
            return None
        d = int(round(remaining))
        if d < int(cfg.broker_min_expiry or 5):
            return None
        if d > int(cfg.broker_max_expiry or 3600):
            return None  # هماهنگی با کندل ممکن نیست؛ معامله را جابه‌جا نکن
        return {"duration": d, "target_expiry": close_t,
                "mode": "same_candle", "remaining": remaining}
