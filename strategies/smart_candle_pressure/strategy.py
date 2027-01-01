# -*- coding: utf-8 -*-
"""Smart Candle Pressure V1 — تحلیل لحظه‌ای داخل کندل در حال تشکیل.

سه خروجی: CALL / PUT / NO_TRADE. ربات مجبور به معامله در همه کندل‌ها نیست؛
اگر فیلترهای سخت پاس نشوند یا اختلاف امتیاز کافی نباشد، NO_TRADE صادر می‌شود.
امتیاز استراتژی احتمال برد نیست.
"""
from dataclasses import dataclass, field

from .config import SmartCandleConfig
from .pressure_analyzer import PressureAnalyzer, Tick
from .momentum_analyzer import MomentumAnalyzer
from .live_candle_analyzer import LiveCandleAnalyzer
from .market_structure import MarketStructureAnalyzer
from .reversal_detection import ReversalDetector
from .timing_engine import AdaptiveTimingEngine
from .expiry_engine import SmartExpiryEngine
from .scoring_engine import ScoringEngine
from .prediction_model import build_features


@dataclass
class Decision:
    action: str
    asset: str = ""
    candle_open_time: int = 0
    timeframe_sec: int = 60
    buy_pressure: float = 50.0
    sell_pressure: float = 50.0
    pressure_source: str = "estimated"
    score_call: float = 0.0
    score_put: float = 0.0
    components_call: dict = field(default_factory=dict)
    components_put: dict = field(default_factory=dict)
    reasons: list = field(default_factory=list)
    failed_filters: dict = field(default_factory=dict)
    entry_price: float = 0.0
    elapsed: float = 0.0
    remaining: float = 0.0
    phase: str = ""
    duration: object = None
    target_expiry: object = None
    features: dict = field(default_factory=dict)
    tick_age: float = 0.0

    @property
    def score(self):
        return self.score_call if self.action == "CALL" else self.score_put


class SmartCandlePressure:
    def __init__(self, cfg=None):
        self.cfg = cfg or SmartCandleConfig()
        self.momentum_an = MomentumAnalyzer()
        self.candle_an = LiveCandleAnalyzer()
        self.structure_an = MarketStructureAnalyzer()
        self.reversal = ReversalDetector()

    def _side_filters(self, side, pressure, candle, momentum, structure, cfg, fails):
        is_call = side == "CALL"
        side_p = pressure.get("buy_pressure", 50.0) if is_call else pressure.get("sell_pressure", 50.0)
        if side_p < cfg.min_pressure:
            fails.append(f"فشار {'خرید' if is_call else 'فروش'} {side_p:.0f}٪ کمتر از {cfg.min_pressure:g}٪")
        wins = pressure.get("windows") or {}
        attr = "buy_pct" if is_call else "sell_pct"
        cnt = sum(1 for k in ("1s", "3s", "5s", "10s")
                  if wins.get(k) and getattr(wins[k], "valid", False)
                  and getattr(wins[k], attr) >= cfg.min_pressure)
        if cnt < cfg.stable_windows:
            fails.append(f"پایداری فشار کافی نیست ({cnt} از {cfg.stable_windows} پنجرهٔ لازم)")
        if is_call:
            if candle["close"] <= candle["open"]:
                fails.append("قیمت فعلی بالاتر از Open نیست")
            if candle["upper_wick_ratio"] > cfg.wick_ratio_max:
                fails.append(f"سایهٔ بالایی بزرگ است ({candle['upper_wick_ratio']:.2f})")
            if candle["close_position"] < cfg.close_pos_call_min:
                fails.append(f"موقعیت قیمت در کندل پایین است ({candle['close_position']:.2f})")
            dist = structure.get("dist_resistance_atr")
            if dist is not None and dist < 0.3:
                fails.append("مقاومت نزدیک و مهم بالای قیمت است")
        else:
            if candle["close"] >= candle["open"]:
                fails.append("قیمت فعلی پایین‌تر از Open نیست")
            if candle["lower_wick_ratio"] > cfg.wick_ratio_max:
                fails.append(f"سایهٔ پایینی بزرگ است ({candle['lower_wick_ratio']:.2f})")
            if candle["close_position"] > cfg.close_pos_put_max:
                fails.append(f"موقعیت قیمت در کندل بالا است ({candle['close_position']:.2f})")
            dist = structure.get("dist_support_atr")
            if dist is not None and dist < 0.3:
                fails.append("حمایت نزدیک و مهم زیر قیمت است")
        if candle["body_ratio"] < cfg.body_ratio_min:
            fails.append(f"نسبت بدنه کم است ({candle['body_ratio']:.2f})")
        vel = float(momentum.get("velocity") or 0.0)
        if (is_call and vel <= 0) or (not is_call and vel >= 0):
            fails.append("مومنتوم در جهت سیگنال نیست")
        w1 = wins.get("1s")
        if w1 is not None and getattr(w1, "valid", False):
            opp_w1 = w1.sell_pct if is_call else w1.buy_pct
            if opp_w1 >= cfg.min_pressure:
                fails.append("فشار مخالف در ثانیهٔ اخیر بالا رفته است")

    def decide(self, *, asset, candle_open_time, timeframe_sec, open_price, high, low,
               current_price, ticks, closed_candles, payout_pct,
               m5_dir=None, m15_dir=None, now_ts):
        cfg = self.cfg
        tf = int(timeframe_sec or cfg.timeframe_sec or 60)
        now_ts = float(now_ts)
        elapsed = max(now_ts - float(candle_open_time), 0.0)
        timing = AdaptiveTimingEngine(cfg)
        phase = timing.phase(elapsed, tf)
        remaining = timing.remaining(elapsed, tf)

        tick_objs = []
        for t in ticks or []:
            if isinstance(t, dict):
                tick_objs.append(Tick(float(t["ts"]), float(t["price"])))
            else:
                tick_objs.append(t)
        tick_age = (now_ts - tick_objs[-1].ts) if tick_objs else 999.0

        pa = PressureAnalyzer()
        pa.reset(candle_open_time)
        for t in tick_objs:
            pa.add_tick(t.ts, t.price)
        pressure = pa.summary(now_ts)

        candle = self.candle_an.analyze(open_price, high, low, current_price, tick_objs, elapsed)
        structure = self.structure_an.analyze(closed_candles, current_price)
        momentum = self.momentum_an.analyze(pressure, open_price, current_price, structure.get("atr14") or 0.0)

        ctx = {"pressure": pressure, "candle": candle, "momentum": momentum,
               "structure": structure, "m5_dir": m5_dir, "m15_dir": m15_dir,
               "phase": phase, "elapsed": elapsed}
        scores = ScoringEngine(cfg).score_both(ctx)

        dec = Decision(action="NO_TRADE", asset=asset, candle_open_time=int(candle_open_time),
                       timeframe_sec=tf, buy_pressure=pressure["buy_pressure"],
                       sell_pressure=pressure["sell_pressure"], pressure_source=pressure["source"],
                       score_call=scores["call"], score_put=scores["put"],
                       components_call=scores["call_components"], components_put=scores["put_components"],
                       entry_price=float(current_price), elapsed=elapsed, remaining=remaining,
                       phase=phase, tick_age=tick_age)
        dec.features = build_features(pressure, candle, momentum, structure, elapsed, remaining)

        fails = {"CALL": [], "PUT": []}
        self._side_filters("CALL", pressure, candle, momentum, structure, cfg, fails["CALL"])
        self._side_filters("PUT", pressure, candle, momentum, structure, cfg, fails["PUT"])
        dec.failed_filters = fails

        # موانع عمومی داده/زمان
        general = []
        if not candle.get("valid"):
            general.append("رنج کندل صفر است؛ محاسبات فشار نامعتبرند")
        elif candle.get("doji"):
            general.append("کندل دوجی و بی‌تصمیم است")
        if tick_age > cfg.max_tick_age_sec:
            general.append(f"دادهٔ تیک قدیمی است (آخرین تیک {tick_age:.1f} ثانیه پیش)")
        if not pressure.get("valid"):
            general.append("تیک جهت‌دار کافی برای تخمین فشار وجود ندارد")
        if payout_pct is not None and float(payout_pct) < cfg.min_payout:
            general.append(f"پرداخت نماد ({payout_pct}٪) کمتر از حداقل {cfg.min_payout}٪ است")
        if not timing.entry_allowed(elapsed, tf):
            general.append(f"خارج از پنجرهٔ ورود (فاز فعلی: {phase}، گذشته: {elapsed:.0f} ثانیه)")
        if remaining < cfg.min_remaining_sec:
            general.append("زمان باقی‌ماندهٔ کندل برای ورود همان‌کندلی کافی نیست")
        if general:
            dec.reasons = general
            return dec

        passing = [s for s in ("CALL", "PUT") if not fails[s]]
        if not passing:
            dec.reasons = ["هیچ سمتی همهٔ فیلترهای ورود را پاس نکرد"]
            if fails["CALL"]:
                dec.reasons.append("CALL: " + "؛ ".join(fails["CALL"]))
            if fails["PUT"]:
                dec.reasons.append("PUT: " + "؛ ".join(fails["PUT"]))
            return dec

        ok_sides = []
        for s in passing:
            blocked, rlist = self.reversal.check(s, pressure, candle, momentum, structure, cfg)
            if blocked:
                dec.reasons.append(f"{s} توسط تشخیص برگشت رد شد: " + "؛ ".join(rlist))
            else:
                ok_sides.append(s)
        if not ok_sides:
            return dec

        if len(ok_sides) == 2:
            if abs(dec.score_call - dec.score_put) < cfg.min_score_diff:
                dec.reasons.append(
                    f"امتیاز دو سمت نزدیک است (CALL {dec.score_call:.0f} / PUT {dec.score_put:.0f})؛ ورود ممنوع")
                return dec
            side = "CALL" if dec.score_call >= dec.score_put else "PUT"
        else:
            side = ok_sides[0]
        sc = dec.score_call if side == "CALL" else dec.score_put
        osc = dec.score_put if side == "CALL" else dec.score_call
        if sc < cfg.min_score:
            dec.reasons.append(f"امتیاز {side} برابر {sc:.0f} است و کمتر از حداقل {cfg.min_score} می‌باشد")
            return dec
        if len(ok_sides) == 1 and osc >= cfg.min_score and (sc - osc) < cfg.min_score_diff:
            dec.reasons.append("اختلاف امتیاز دو سمت کافی نیست")
            return dec

        exp = SmartExpiryEngine(cfg).compute(candle_open_time, tf, now_ts)
        if exp is None:
            dec.reasons.append("زمان انقضای هماهنگ با کندل در دسترس نیست (کمتر از حداقل مدت قابل قبول بروکر)")
            return dec

        dec.action = side
        dec.duration = exp["duration"]
        dec.target_expiry = exp["target_expiry"]
        side_p = dec.buy_pressure if side == "CALL" else dec.sell_pressure
        dec.reasons = [
            f"فشار {'خرید' if side == 'CALL' else 'فروش'} {side_p:.0f}٪ (منبع: {'حجم واقعی' if pressure['source'] == 'real' else 'تخمینی از تیک‌ها'})",
            f"امتیاز {side}: {sc:.0f} | سمت مخالف: {osc:.0f}",
            f"ورود داخل کندل ({elapsed:.0f} ثانیه) | انقضای سرِ کندل: {exp['duration']} ثانیه",
        ]
        return dec
