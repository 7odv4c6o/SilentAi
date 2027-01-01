# -*- coding: utf-8 -*-
"""زمان‌بندی تطبیقی تحلیل داخل کندل (AdaptiveTimingEngine).

زمان‌ها بر اساس طول تایم‌فریم مقیاس می‌شوند؛ برای M1 دقیقاً همان بازه‌های
مشخصات (مشاهده → فشار → پایداری → تأیید → ورود → بسته). پروفایل‌ها قابل
تغییرند تا زمان‌های مختلف تحلیل آزمایش شوند.
"""

# (کسر از طول کندل، نام فاز) — فاز از اولین کسرِ <= elapsed فعال می‌شود
PROFILES = {
    "balanced": [(0.0, "observe"), (0.05, "pressure"), (8 / 60, "stability"),
                 (0.20, "confirm"), (0.25, "entry"), (0.50, "closed")],
    "fast": [(0.0, "observe"), (0.05, "pressure"), (5 / 60, "stability"),
             (8 / 60, "confirm"), (10 / 60, "entry"), (25 / 60, "closed")],
    "conservative": [(0.0, "observe"), (5 / 60, "pressure"), (10 / 60, "stability"),
                     (15 / 60, "confirm"), (20 / 60, "entry"), (35 / 60, "closed")],
}

PHASE_FA = {
    "observe": "مشاهده و جمع‌آوری اطلاعات اولیه",
    "pressure": "تحلیل فشار خرید/فروش",
    "stability": "بررسی پایداری حرکت",
    "confirm": "تأیید نهایی",
    "entry": "پنجرهٔ ورود",
    "closed": "پایان پنجرهٔ ورود",
}


class AdaptiveTimingEngine:
    def __init__(self, cfg):
        self.cfg = cfg

    def _bounds(self, tf_sec):
        prof = PROFILES.get(getattr(self.cfg, "timing_profile", "balanced"), PROFILES["balanced"])
        return [(frac * float(tf_sec), name) for frac, name in prof]

    def phase(self, elapsed_sec, tf_sec):
        bounds = self._bounds(tf_sec)
        cur = bounds[0][1]
        for bound, name in bounds:
            if elapsed_sec >= bound:
                cur = name
        return cur

    def entry_allowed(self, elapsed_sec, tf_sec):
        return self.phase(elapsed_sec, tf_sec) == "entry"

    def remaining(self, elapsed_sec, tf_sec):
        return max(float(tf_sec) - float(elapsed_sec), 0.0)

    def describe(self, tf_sec):
        return [(round(b, 1), name) for b, name in self._bounds(tf_sec)]
