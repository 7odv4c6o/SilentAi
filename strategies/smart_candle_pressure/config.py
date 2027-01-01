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

# چرخه دکمه «تنظیم زمان انقضا» (حالت‌های V2): هیبرید ← سرِ کندل ← پویا ← ثابت
EXPIRY_CYCLE = ["hybrid", "same_candle", "dynamic", 60, 30, 45, 20, 15]
EXPIRY_MODES = ("hybrid", "same_candle", "dynamic", "fixed")
# کاندیداهای مدت معامله در حالت Dynamic/Hybrid؛ فقط آن‌هایی استفاده می‌شوند که
# بروکر بپذیرد (API فعلی فهرست رسمی مدت‌های پشتیبانی‌شده نمی‌دهد) و برایشان
# دادهٔ واقعی اعتبارسنجی‌شده وجود داشته باشد.
DYNAMIC_EXPIRY_DURATIONS = (5, 10, 15, 20, 25, 30, 40, 45, 60, 90, 120)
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
    # انقضای هوشمند — V2: پیش‌فرض Hybrid AI Expiry (مقایسهٔ سرِ کندل با بقیهٔ افق‌ها)
    expiry_mode: str = "hybrid"   # hybrid | same_candle | dynamic | fixed
    expiry_fixed_sec: int = 60
    dynamic_expiry_candidates: list = field(default_factory=lambda: list(DYNAMIC_EXPIRY_DURATIONS))
    broker_min_expiry: int = 5
    broker_max_expiry: int = 3600
    execution_delay_sec: float = 1.0
    min_remaining_sec: float = 12.0
    # --- موتور تطبیقی V2 (Autonomous Decision Engine) ---
    ai_auto_analysis: bool = True    # مدت تحلیل پویا (بدون پنجرهٔ ثابت)
    ai_auto_entry: bool = True       # SmartEntryEngine: ENTER/WAIT/SKIP در هر تیک
    ai_auto_expiration: bool = True  # DynamicExpiryEngine (چندبازه‌ای)
    adaptive_pressure: bool = True   # تشخیص ماندگاری/زوال فشار
    self_learning: bool = True       # ژورنال + آموزش دوره‌ای مدل با گیت خارج‌نمونه
    risk_protection: bool = True     # خاموش‌کردن آن فقط سقف‌های ریسک را برمی‌دارد (کیل سوییچ همیشه فعال)
    min_analysis_ticks: int = 6
    min_analysis_elapsed_sec: float = 8.0   # برای M1؛ با طول تایم‌فریم مقیاس می‌شود
    exhaustion_disp_atr: float = 1.2
    # مدل چندبازه‌ای: حداقل دادهٔ واقعی برای فعال‌شدن هر افق
    mh_min_samples: int = 200
    mh_min_class_samples: int = 25
    mh_uncertainty_penalty: float = 1.0
    mh_max_calibration_error: float = 0.20
    retrain_interval_sec: int = 1800
    opportunity_horizon_sec: int = 120
    majority_pressure_mode: bool = False  # جهت فقط از فشار غالب خرید/فروش (گزینهٔ سوم شروع)
    force_demo: bool = False              # اجرای Smart روی دمو اجباری (گزینهٔ سوم شروع)
    # کپی سیگنال‌های بخش Signals وب
    copy_max_signal_age_sec: float = 20.0   # سیگنال قدیمی‌تر از این اجرا نمی‌شود (زمان رسیدن بررسی می‌شود)
    copy_default_duration: int = 60
    copy_use_signal_duration: bool = True
    # نگاشت کد فید Signals سرور (signals/update) به جهت: {"1": "CALL", ...}
    # پیش‌فرض = فرضیهٔ رایج (فرد=CALL، زوج=PUT)؛ خالی در دیتابیس یعنی همان پیش‌فرض.
    copy_code_map: dict = field(default_factory=lambda: {"1": "CALL", "2": "PUT", "3": "CALL", "4": "PUT"})
    copy_code_confirmed: bool = False  # تا تأیید نگاشت با وب/کالیبراسیون، اجرا روی واقعی ممنوع (فقط دمو)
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
        try:
            cands = [int(x) for x in (cfg.dynamic_expiry_candidates or []) if int(x) > 0]
        except Exception:
            cands = []
        cfg.dynamic_expiry_candidates = sorted(set(cands)) or list(DYNAMIC_EXPIRY_DURATIONS)
        if cfg.expiry_mode not in EXPIRY_MODES:
            cfg.expiry_mode = "hybrid"
        w = dict(DEFAULT_WEIGHTS)
        w.update(cfg.weights or {})
        cfg.weights = w
        return cfg
