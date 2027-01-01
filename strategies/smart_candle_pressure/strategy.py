# -*- coding: utf-8 -*-
"""Smart Candle Pressure V2 — موتور تصمیم‌گیری تطبیقی داخل کندل زنده.

سه خروجی: CALL / PUT / NO_TRADE. ربات مجبور به معامله در همه کندل‌ها نیست.

V2 (Fully Adaptive): مدت تحلیل ثابت نیست (DynamicAnalysisEngine در هر تیک
تصمیم می‌گیرد داده کافی است یا نه)، لحظهٔ ورود را SmartEntryEngine انتخاب
می‌کند (ENTER_NOW/WAIT/SKIP) و مدت معامله را DynamicExpiryEngine از بین افق‌های
اعتبارسنجی‌شده برمی‌گزیند. با خاموش‌کردن تاگل‌های ai_auto_* رفتار قدیمی V1
(پروفایل زمانی ثابت + انقضای سر کندل) برمی‌گردد تا بک‌تست و مقایسه ممکن بماند.

امتیاز استراتژی و احتمال مدل، نرخ برد تضمینی نیستند.
"""
import copy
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
from .persistence_analyzer import PressurePersistenceAnalyzer
from .sequential_engine import DynamicAnalysisEngine
from .entry_engine import SmartEntryEngine, STATE_FA
from .dynamic_expiry import DynamicExpiryEngine
from .multi_horizon import build_mh_features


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
    # --- V2 ---
    entry_action: str = ""          # ENTER_NOW | WAIT | SKIP | LEGACY
    entry_state: str = ""           # کلاس وضعیت بازار (SmartEntryEngine)
    entry_metrics: dict = field(default_factory=dict)
    analysis_status: str = ""       # COLLECTING | READY | REJECTED
    analysis_metrics: dict = field(default_factory=dict)
    pressure_persistence: dict = field(default_factory=dict)
    expiry_evals: list = field(default_factory=list)
    expiry_mode_chosen: str = ""
    prob_win: object = None
    ev: object = None
    adjusted_ev: object = None
    uncertainty: object = None
    mh_features: dict = field(default_factory=dict)
    opportunity: object = None      # فرصت معامله‌نشده برای ژورنال خودیادگیری
    # شمارش تیک‌ها: چند خریدار/فروشندهٔ قیمتی در این کندل (از روی حرکت قیمت تیک‌ها)
    tick_up: int = 0
    tick_down: int = 0
    tick_neutral: int = 0
    pressure_valid: bool = False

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
        self.predictor = None          # MultiHorizonPredictor (اختیاری، تزریق‌شده توسط حلقه)
        self.supported_expiries = None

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

    def _set_opportunity(self, dec, side, candle, structure):
        if not side or dec.opportunity is not None:
            return
        atr = float(structure.get("atr14") or 0.0) if structure else 0.0
        dec.opportunity = {
            "asset": dec.asset, "candle_open": dec.candle_open_time, "side": side,
            "entry_ts": float(dec.candle_open_time + dec.elapsed),
            "entry_price": float(dec.entry_price or 0),
            "analysis_duration": float(dec.elapsed or 0),
            "buy_pressure": dec.buy_pressure, "sell_pressure": dec.sell_pressure,
            "pressure_stability": (dec.pressure_persistence or {}).get("pressure_consistency"),
            "persistence_duration_sec": (dec.pressure_persistence or {}).get("pressure_duration_sec"),
            "persistence_verdicts": list((dec.pressure_persistence or {}).get("verdicts") or []),
            "momentum_velocity": float((dec.mh_features or {}).get("velocity_bps") or 0),
            "volatility": round(float(candle.get("range") or 0) / atr, 4) if atr > 0 else None,
            "candle_structure": {"body_ratio": candle.get("body_ratio"),
                                 "upper_wick_ratio": candle.get("upper_wick_ratio"),
                                 "lower_wick_ratio": candle.get("lower_wick_ratio"),
                                 "close_position": candle.get("close_position"),
                                 "crosses_open": candle.get("crosses_open")},
            "score_call": dec.score_call, "score_put": dec.score_put,
            "entry_state": dec.entry_state, "prob_win": dec.prob_win, "ev": dec.ev,
            "reasons": list(dec.reasons or []),
            "mh_features": dict(dec.mh_features or {}),
        }

    def decide(self, *, asset, candle_open_time, timeframe_sec, open_price, high, low,
               current_price, ticks, closed_candles, payout_pct,
               m5_dir=None, m15_dir=None, now_ts,
               predictor=None, supported_expiries=None, historical_persistence=None):
        cfg = self.cfg
        tf = int(timeframe_sec or cfg.timeframe_sec or 60)
        now_ts = float(now_ts)
        elapsed = max(now_ts - float(candle_open_time), 0.0)
        timing = AdaptiveTimingEngine(cfg)
        remaining = timing.remaining(elapsed, tf)

        tick_objs = []
        for t in ticks or []:
            if isinstance(t, dict):
                tick_objs.append(Tick(float(t["ts"]), float(t["price"])))
            elif isinstance(t, (tuple, list)):
                tick_objs.append(Tick(float(t[0]), float(t[1])))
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

        if getattr(cfg, "adaptive_pressure", True):
            persistence = PressurePersistenceAnalyzer().analyze(
                tick_objs, pressure, momentum, candle, structure, historical_persistence, now_ts)
        else:
            persistence = {"available": False, "verdicts": [], "pressure_consistency": None,
                           "pressure_growth_rate": None, "pressure_duration_sec": None,
                           "momentum_decay_ratio": None, "dominant_side": "CALL"}
        mh_features = build_mh_features(pressure, candle, momentum, persistence, elapsed, tf, tick_objs)

        # تحلیل پویا در برابر پروفایل ثابت قدیمی
        if getattr(cfg, "ai_auto_analysis", True):
            dyn = DynamicAnalysisEngine(cfg).evaluate(
                pressure=pressure, candle=candle, momentum=momentum, structure=structure,
                persistence=persistence, elapsed=elapsed, tf=tf, tick_age=tick_age,
                tick_count=len(tick_objs))
            phase = dyn.phase
            analysis_status = dyn.status
            analysis_reasons = dyn.reasons
            analysis_metrics = dyn.metrics
        else:
            phase = timing.phase(elapsed, tf)
            analysis_status = "READY"
            analysis_reasons = []
            analysis_metrics = {}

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
                       phase=phase, tick_age=tick_age,
                       analysis_status=analysis_status, analysis_metrics=analysis_metrics,
                       pressure_persistence=persistence, mh_features=mh_features,
                       pressure_valid=bool(pressure.get("valid")),
                       tick_up=int(getattr((pressure.get("windows") or {}).get("all"), "pos_ticks", 0) or 0),
                       tick_down=int(getattr((pressure.get("windows") or {}).get("all"), "neg_ticks", 0) or 0),
                       tick_neutral=int(getattr((pressure.get("windows") or {}).get("all"), "neutral_ticks", 0) or 0))
        dec.features = build_features(pressure, candle, momentum, structure, elapsed, remaining)

        if analysis_status == "COLLECTING":
            dec.entry_action = "WAIT"
            dec.entry_state = "COLLECTING"
            dec.reasons = list(analysis_reasons) + [
                f"فشار فعلی خرید {dec.buy_pressure:.0f}٪ / فروش {dec.sell_pressure:.0f}٪"]
            return dec
        if analysis_status == "REJECTED":
            dec.entry_action = "SKIP"
            dec.entry_state = "TOO_LATE" if any(("فرصت این کندل تمام" in r) or ("زمان باقی‌مانده" in r) for r in analysis_reasons) else "MARKET_INDECISION"
            dec.reasons = list(analysis_reasons)
            return dec

        fails = {"CALL": [], "PUT": []}
        self._side_filters("CALL", pressure, candle, momentum, structure, cfg, fails["CALL"])
        self._side_filters("PUT", pressure, candle, momentum, structure, cfg, fails["PUT"])
        dec.failed_filters = fails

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
        if not getattr(cfg, "ai_auto_analysis", True):
            if not timing.entry_allowed(elapsed, tf):
                general.append(f"خارج از پنجرهٔ ورود (فاز فعلی: {phase}، گذشته: {elapsed:.0f} ثانیه)")
            if remaining < cfg.min_remaining_sec:
                general.append("زمان باقی‌ماندهٔ کندل برای ورود همان‌کندلی کافی نیست")
        if general:
            dec.reasons = general
            return dec

        # حالت فشار غالب (گزینهٔ سوم شروع): جهت از روی فشار بیشتر خریداران/فروشندگان؛
        # گاردهای پایه (حداقل فشار، هم‌جهتی قیمت با Open، برگشت ناگهانی، زمان کافی) سر جایشان است.
        if getattr(cfg, "majority_pressure_mode", False):
            _dom = "CALL" if pressure["buy_pressure"] >= pressure["sell_pressure"] else "PUT"
            _dom_p = pressure["buy_pressure"] if _dom == "CALL" else pressure["sell_pressure"]
            _mfails = []
            if _dom_p < cfg.min_pressure:
                _mfails.append(f"فشار غالب {_dom_p:.0f}٪ به حداقل {cfg.min_pressure:g}٪ نرسیده (خرید {pressure['buy_pressure']:.0f}٪ / فروش {pressure['sell_pressure']:.0f}٪)")
            if _dom == "CALL" and candle["close"] <= candle["open"]:
                _mfails.append("قیمت بالای Open نیست؛ فشار خرید با قیمت هم‌جهت نیست")
            if _dom == "PUT" and candle["close"] >= candle["open"]:
                _mfails.append("قیمت پایین Open نیست؛ فشار فروش با قیمت هم‌جهت نیست")
            _blocked, _rlist = self.reversal.check(_dom, pressure, candle, momentum, structure, cfg)
            if _blocked:
                _mfails.append("تشخیص برگشت: " + "؛ ".join(_rlist))
            if tf and elapsed < 0.2 * tf:
                _mfails.append(f"کندل تازه شروع شده ({elapsed:.0f} ثانیه از {tf} ثانیه)؛ برای پرهیز از ورود روی حرکت لحظه‌ای منتظر شکل‌گیری کندل می‌مانیم")
            _last_closed = closed_candles[-1] if closed_candles else None
            if _last_closed:
                _lo = float(_last_closed.get("open") or 0)
                _lc = float(_last_closed.get("close") or 0)
                if _lo and _lc and ((_dom == "CALL" and _lc < _lo) or (_dom == "PUT" and _lc > _lo)):
                    _mfails.append("آخرین کندل بسته‌شده مخالف جهت غالب است؛ ورود تا تأیید کندل بعد انجام نمی‌شود")
            if getattr(cfg, "majority_htf_veto", True):
                _opp_htf = "PUT" if _dom == "CALL" else "CALL"
                if m5_dir == _opp_htf and m15_dir == _opp_htf:
                    _mfails.append(f"روند تایم‌بالا مخالف است (M5 و M15 هر دو {_opp_htf})؛ ورود خلاف روند ممنوع")
            if getattr(cfg, "majority_closed_trend_guard", True) and closed_candles:
                _opp_sum = 0.0
                _same_sum = 0.0
                _opp_n = 0
                for _rc in closed_candles[-3:]:
                    _ro = float(_rc.get("open") or 0)
                    _rcl = float(_rc.get("close") or 0)
                    if not _ro or not _rcl or _rcl == _ro:
                        continue
                    if (_rcl > _ro) == (_dom == "CALL"):
                        _same_sum += abs(_rcl - _ro)
                    else:
                        _opp_sum += abs(_rcl - _ro)
                        _opp_n += 1
                _cur_move = abs(float(candle.get("close") or 0) - float(candle.get("open") or 0))
                if _opp_n >= 2 and _opp_sum > 2.0 * _same_sum and _opp_sum > 2.0 * _cur_move:
                    _mfails.append("روند کندل‌های بسته مخالف جهت غالب است؛ ورود روی حرکت برگشتیِ خلاف روند ممنوع")
            if getattr(cfg, "majority_candle_quality", True):
                _br = float(candle.get("body_ratio") or 0)
                _cp_raw = candle.get("close_position")
                _cp = float(_cp_raw) if _cp_raw is not None else 0.5
                if _br < 0.35:
                    _mfails.append(f"بدنهٔ کندل جاری ضعیف است (نسبت بدنه {_br:.2f})؛ فشار روی حرکت کوچک قابل اعتماد نیست")
                if _dom == "CALL" and _cp < 0.60:
                    _mfails.append(f"موقعیت قیمت در کندل پایین است (بسته‌شدن {_cp:.2f} از کندل)؛ قدرت خرید کافی نیست")
                if _dom == "PUT" and _cp > 0.40:
                    _mfails.append(f"موقعیت قیمت در کندل بالا است (بسته‌شدن {_cp:.2f} از کندل)؛ قدرت فروش کافی نیست")
            if getattr(cfg, "majority_min_ticks", 15):
                _nticks = int(dec.tick_up or 0) + int(dec.tick_down or 0)
                if _nticks < int(cfg.majority_min_ticks):
                    _mfails.append(f"تعداد تیک جهت‌دار کافی نیست ({_nticks} تیک؛ حداقل {int(cfg.majority_min_ticks)})؛ فشار روی نمونهٔ کوچک قابل اعتماد نیست")
            if getattr(cfg, "majority_score_veto", True):
                _dom_sc = dec.score_call if _dom == "CALL" else dec.score_put
                _opp_sc = dec.score_put if _dom == "CALL" else dec.score_call
                if (_opp_sc - _dom_sc) >= 15:
                    _mfails.append(f"امتیاز کلی خلاف جهت غالب است (CALL {dec.score_call:.0f} / PUT {dec.score_put:.0f})؛ ورود ممنوع")
            _ver_m = persistence.get("verdicts") or []
            if _ver_m and not any(("GROWING" in v or "STABLE" in v) for v in _ver_m):
                _mfails.append("فشار هنوز پایدار نشده (در پنجره‌های زمانی نوسان دارد)؛ منتظر تثبیت فشار")
            _exp_cfg = copy.copy(cfg)
            _exp_cfg.expiry_mode = "same_candle"
            _exp = SmartExpiryEngine(_exp_cfg).compute(candle_open_time, tf, now_ts)
            if _exp is None:
                _mfails.append("برای انقضای سرِ کندل زمان کافی نیست")
            if _mfails:
                dec.reasons = _mfails
                dec.entry_action = "WAIT" if (elapsed / tf if tf else 0) < 0.75 else "SKIP"
                dec.entry_state = "WEAK_CONTINUATION" if _dom_p >= 50 else "MARKET_INDECISION"
                self._set_opportunity(dec, _dom, candle, structure)
                return dec
            dec.action = _dom
            dec.duration = _exp["duration"]
            dec.target_expiry = _exp["target_expiry"]
            dec.expiry_mode_chosen = "same_candle"
            dec.entry_action = "ENTER_NOW"
            _ver = persistence.get("verdicts") or []
            dec.entry_state = "STRONG_CONTINUATION" if any(("GROWING" in v or "STABLE" in v) for v in _ver) else "WEAK_CONTINUATION"
            _side_fa = "خریداران" if _dom == "CALL" else "فروشندگان"
            dec.reasons = [
                f"فشار {_side_fa} غالب است: خرید {pressure['buy_pressure']:.0f}٪ / فروش {pressure['sell_pressure']:.0f}٪ → {_dom} | تیک صعودی {dec.tick_up} / نزولی {dec.tick_down} / بی‌تغییر {dec.tick_neutral}",
                f"منبع فشار: {'حجم واقعی' if pressure['source'] == 'real' else 'تخمینی از تیک‌ها'} | امتیاز CALL {dec.score_call:.0f} / PUT {dec.score_put:.0f}",
                f"انقضای سرِ کندل: {_exp['duration']} ثانیه | تحلیل در ثانیهٔ {elapsed:.0f}",
            ]
            return dec

        passing = [s for s in ("CALL", "PUT") if not fails[s]]
        entry_eng = SmartEntryEngine(cfg) if getattr(cfg, "ai_auto_entry", True) else None

        def _entry_eval(passing_sides, reversal_blocked):
            return entry_eng.evaluate(
                passing_sides=passing_sides,
                scores={"call": dec.score_call, "put": dec.score_put},
                failed_filters=fails, reversal_blocked=reversal_blocked,
                pressure=pressure, candle=candle, momentum=momentum, structure=structure,
                persistence=persistence, elapsed=elapsed, tf=tf, remaining=remaining,
                tick_age=tick_age)

        if not passing:
            dec.reasons = ["هیچ سمتی همهٔ فیلترهای ورود را پاس نکرد"]
            if fails["CALL"]:
                dec.reasons.append("CALL: " + "؛ ".join(fails["CALL"]))
            if fails["PUT"]:
                dec.reasons.append("PUT: " + "؛ ".join(fails["PUT"]))
            if entry_eng is not None:
                ee = _entry_eval([], {})
                dec.entry_action, dec.entry_state, dec.entry_metrics = ee.action, ee.state, ee.metrics
                dec.reasons = list(ee.reasons) + dec.reasons
                self._set_opportunity(dec, ee.side, candle, structure)
            return dec

        reversal_map = {}
        ok_sides = []
        for s in passing:
            blocked, rlist = self.reversal.check(s, pressure, candle, momentum, structure, cfg)
            reversal_map[s] = (blocked, rlist)
            if blocked:
                dec.reasons.append(f"{s} توسط تشخیص برگشت رد شد: " + "؛ ".join(rlist))
            else:
                ok_sides.append(s)
        if not ok_sides:
            if entry_eng is not None:
                ee = _entry_eval(passing, reversal_map)
                dec.entry_action, dec.entry_state, dec.entry_metrics = ee.action, ee.state, ee.metrics
                self._set_opportunity(dec, ee.side or passing[0], candle, structure)
            return dec

        if len(ok_sides) == 2:
            side_prov = "CALL" if dec.score_call >= dec.score_put else "PUT"
            if abs(dec.score_call - dec.score_put) < cfg.min_score_diff:
                dec.reasons.append(
                    f"امتیاز دو سمت نزدیک است (CALL {dec.score_call:.0f} / PUT {dec.score_put:.0f})؛ ورود ممنوع")
                dec.entry_action, dec.entry_state = "WAIT", "MARKET_INDECISION"
                self._set_opportunity(dec, side_prov, candle, structure)
                return dec
        else:
            side_prov = ok_sides[0]
        sc = dec.score_call if side_prov == "CALL" else dec.score_put
        osc = dec.score_put if side_prov == "CALL" else dec.score_call
        if sc < cfg.min_score:
            dec.reasons.append(f"امتیاز {side_prov} برابر {sc:.0f} است و کمتر از حداقل {cfg.min_score} می‌باشد")
            dec.entry_action, dec.entry_state = "WAIT", "WEAK_CONTINUATION"
            self._set_opportunity(dec, side_prov, candle, structure)
            return dec
        if len(ok_sides) == 1 and osc >= cfg.min_score and (sc - osc) < cfg.min_score_diff:
            dec.reasons.append("اختلاف امتیاز دو سمت کافی نیست")
            dec.entry_action, dec.entry_state = "WAIT", "MARKET_INDECISION"
            self._set_opportunity(dec, side_prov, candle, structure)
            return dec

        # لحظهٔ ورود: موتور هوشمند (یا مسیر قدیمی وقتی خاموش است)
        if entry_eng is not None:
            ee = _entry_eval(ok_sides, reversal_map)
            dec.entry_action, dec.entry_state, dec.entry_metrics = ee.action, ee.state, ee.metrics
            if ee.action != "ENTER_NOW":
                dec.reasons = list(ee.reasons)
                self._set_opportunity(dec, ee.side or side_prov, candle, structure)
                return dec
            side = ee.side or side_prov
        else:
            side = side_prov
            dec.entry_action = "LEGACY"
            dec.entry_state = "STRONG_CONTINUATION" if phase == "entry" else ""

        # مدت معامله: انقضای پویا/هیبرید یا مسیر قدیمی
        expiry_reasons = []
        if getattr(cfg, "ai_auto_expiration", True):
            dyn_exp = DynamicExpiryEngine(
                cfg,
                predictor=predictor if predictor is not None else self.predictor,
                supported_durations=supported_expiries if supported_expiries is not None else self.supported_expiries)
            choice, evals, expiry_reasons = dyn_exp.evaluate(
                side=side, payout_pct=payout_pct, mh_features=mh_features,
                candle_open_time=candle_open_time, tf=tf, now_ts=now_ts,
                persistence=persistence, tick_age=tick_age)
            dec.expiry_evals = evals
            if choice is None:
                dec.reasons = list(expiry_reasons)
                dec.entry_action = "SKIP"
                self._set_opportunity(dec, side, candle, structure)
                return dec
            dec.duration = choice["duration"]
            dec.target_expiry = choice["target_expiry"]
            dec.expiry_mode_chosen = choice["mode"]
            dec.prob_win = choice["prob_win"]
            dec.ev = choice["ev"]
            dec.adjusted_ev = choice["adjusted_ev"]
            dec.uncertainty = choice["uncertainty"]
        else:
            exp = SmartExpiryEngine(cfg).compute(candle_open_time, tf, now_ts)
            if exp is None:
                dec.reasons.append("زمان انقضای هماهنگ با کندل در دسترس نیست (کمتر از حداقل مدت قابل قبول بروکر)")
                self._set_opportunity(dec, side, candle, structure)
                return dec
            dec.duration = exp["duration"]
            dec.target_expiry = exp["target_expiry"]
            dec.expiry_mode_chosen = exp["mode"]
            expiry_reasons = [f"انقضا: {exp['duration']} ثانیه"]

        dec.action = side
        side_p = dec.buy_pressure if side == "CALL" else dec.sell_pressure
        verdicts = persistence.get("verdicts") or []
        dec.reasons = [
            f"فشار {'خرید' if side == 'CALL' else 'فروش'} {side_p:.0f}٪ (منبع: {'حجم واقعی' if pressure['source'] == 'real' else 'تخمینی از تیک‌ها'})",
            f"امتیاز {side}: {sc:.0f} | سمت مخالف: {osc:.0f}",
            f"وضعیت ورود: {STATE_FA.get(dec.entry_state, dec.entry_state or '—')} | "
            f"تحلیل پویا: {elapsed:.0f} ثانیه" + (f" | ماندگاری فشار: {'، '.join(verdicts)}" if verdicts else ""),
        ] + list(expiry_reasons)
        return dec
