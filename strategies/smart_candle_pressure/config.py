# -*- coding: utf-8 -*-
"""تنظیمات استراتژی Smart Candle Pressure V1.

همه آستانه‌ها، وزن‌ها و پروفایل‌های زمانی قابل تغییرند (از پنل تلگرام یا فایل).
پیش‌فرض‌ها محافظه‌کارانه‌اند و اجرای واقعی نیازمند فعال‌سازی صریح کاربر است.
"""
from dataclasses import dataclass, field

DEFAULT_WEIGHTS = {
    "order_flow": 25,
    "momentum": 15,
    "candle_structure": 15,
    "pressure_stability": 10,
    "market_structure": 10,
    "support_resistance": 10,
    "multi_timeframe": 5,
    "volatility_quality": 5,
    "entry_timing": 5,
}

# چرخه دکمه «تنظیم زمان انقضا»: اول همان‌کندل، بعد زمان‌های ثابت جایگزین برای آزمایش
EXPIRY_CYCLE = ["same_candle", 60, 30, 45, 20, 15]
TIMING_PROFILES = ("balanced", "fast", "conservative")
MIN_SCORE_CYCLE = (85, 90, 80, 75)
MIN_PRESSURE_CYCLE = (65.0, 70.0, 60.0, 75.0)
MIN_DIFF_CYCLE = (25, 20, 30, 15)
MIN_PAYOUT_CYCLE = (80, 85, 90, 92)


@dataclass
class SmartCandleConfig:
    # فشار و امتیازدهی
    min_pressure: float = 65.0
    min_score: int = 85
    min_score_diff: int = 25
    stable_windows: int = 3        # از پنجره‌های ۱/۳/۵/۱۰ ثانیه چندتا باید موافق باشند
    # ساختار کندل زنده
    body_ratio_min: float = 0.60
    wick_ratio_max: float = 0.20
    close_pos_call_min: float = 0.75
    close_pos_put_max: float = 0.25
    doji_body_ratio_max: float = 0.10
    # بازار و داده
    min_payout: int = 80
    timeframe_sec: int = 60
    max_assets: int = 6
    max_tick_age_sec: float = 4.0
    # انقضای هوشمند
    expiry_mode: str = "same_candle"   # same_candle | fixed
    expiry_fixed_sec: int = 60
    broker_min_expiry: int = 5
    broker_max_expiry: int = 3600
    execution_delay_sec: float = 1.0
    min_remaining_sec: float = 12.0
    # مدیریت ریسک (پیش‌فرض محافظه‌کارانه؛ اجرا روی دمو)
    amount_pct: float = 0.5
    max_daily_loss_pct: float = 2.0
    max_consecutive_losses: int = 3
    cooldown_after_loss_sec: int = 300
    max_open_trades: int = 1
    kill_switch: bool = False
    # زمان‌بندی تحلیل داخل کندل
    timing_profile: str = "balanced"   # fast | balanced | conservative
    # وزن‌های امتیازدهی (جمع ۱۰۰)
    weights: dict = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))

    def to_dict(self) -> dict:
        d = dict(self.__dict__)
        d["weights"] = dict(self.weights or {})
        return d

    @classmethod
    def from_dict(cls, d) -> "SmartCandleConfig":
        if not isinstance(d, dict):
            return cls()
        known = set(cls.__dataclass_fields__)
        kw = {k: v for k, v in d.items() if k in known}
        cfg = cls(**kw)
        w = dict(DEFAULT_WEIGHTS)
        w.update(cfg.weights or {})
        cfg.weights = w
        return cfg
