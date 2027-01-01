# -*- coding: utf-8 -*-
"""پیش‌بینی چندبازه‌ای (Multi-Horizon Prediction) — V2.

برای هر افق قابل‌اجرا (۵ تا ۱۲۰ ثانیه و «بستن کندل جاری») احتمال حرکت قیمت
نسبت به قیمت ورود برآورد می‌شود؛ اما فقط اگر:

- نمونهٔ واقعی کافی از تیک‌های ثبت‌شده وجود داشته باشد،
- در ارزیابی Walk-Forward خارج‌نمونه (۷۰٪ اول آموزش / ۳۰٪ آخر آزمون، به ترتیب
  زمانی) از پیش‌بینی نرخ پایه بهتر عمل کند،
- خطای کالیبراسیون آن از سقف مجاز بیشتر نباشد.

در غیر این صورت آن افق از تصمیم‌گیری حذف می‌شود و هیچ درصدی ساخته نمی‌شود.
پیاده‌سازی لوجستیک خالص پایتون است تا وابستگی اجباری به sklearn نباشد.
ویژگی‌ها فقط از تیک‌ها و کندل زنده ساخته می‌شوند (قابل استخراج هم در آموزش
از فایل تیک و هم در لحظهٔ زنده)، و بدون نشت آینده (برچسب فقط از تیک‌های
بعد از لحظهٔ ورود خوانده می‌شود).
"""
import bisect
import json
import math
import os

from .pressure_analyzer import PressureAnalyzer
from .momentum_analyzer import MomentumAnalyzer
from .live_candle_analyzer import LiveCandleAnalyzer
from .persistence_analyzer import PressurePersistenceAnalyzer

HORIZONS = (5, 10, 15, 20, 25, 30, 40, 45, 60, 90, 120)
MH_FEATURE_NAMES = (
    "pressure_diff", "buy_pressure", "velocity_bps", "acceleration_bps",
    "displacement_bps", "body_ratio", "upper_wick_ratio", "lower_wick_ratio",
    "close_position", "elapsed_frac", "remaining_frac", "tick_freq_10s",
    "efficiency", "consistency", "persistence_growth", "consecutive_ratio",
    "range_bps",
)


def _clamp(x, lo=-10.0, hi=10.0):
    return max(lo, min(hi, float(x or 0.0)))


def build_mh_features(pressure, candle, momentum, persistence, elapsed, tf, ticks=None):
    """ویژگی‌های نرمال‌شدهٔ مدل چندبازه‌ای از وضعیت فعلی بازار."""
    price = float((candle or {}).get("close") or 0.0)
    opening = float((candle or {}).get("open") or price or 1.0)
    ref = price if price > 0 else opening
    buy = float((pressure or {}).get("buy_pressure") if (pressure or {}).get("buy_pressure") is not None else 50.0)

    def bps(x):
        return _clamp((float(x or 0.0) / ref) * 10000.0) if ref > 0 else 0.0

    if ticks:
        t_now = None
        norm = []
        for t in ticks:
            if hasattr(t, "ts"):
                norm.append((float(t.ts), float(t.price)))
            elif isinstance(t, dict):
                norm.append((float(t.get("ts") or 0), float(t.get("price") or 0)))
        if norm:
            t_now = norm[-1][0]
            tfreq = sum(1 for ts, _p in norm if ts > t_now - 10.0) / 10.0
        else:
            tfreq = 0.0
    else:
        tfreq = float((pressure or {}).get("tick_count") or 0) / max(float(elapsed or 1.0), 1.0)

    wins = (pressure or {}).get("windows") or {}
    valid_wins = [wins[k] for k in ("1s", "3s", "5s", "10s") if wins.get(k) and getattr(wins[k], "valid", False)]
    if valid_wins:
        attr = "buy_pct" if buy >= 50.0 else "sell_pct"
        stab = sum(1 for w in valid_wins if getattr(w, attr) >= 60.0) / len(valid_wins)
    else:
        stab = 0.0
    cons = (persistence or {}).get("pressure_consistency")
    if cons is None:
        cons = stab

    total_ticks = max(int((pressure or {}).get("tick_count") or 0), 1)
    run = float((momentum or {}).get("consecutive_up") or 0) if buy >= 50 else float((momentum or {}).get("consecutive_down") or 0)
    vel3 = float((momentum or {}).get("velocity_3s") or 0.0)
    vel10 = float((momentum or {}).get("velocity_10s") or 0.0)
    decay_ratio = (persistence or {}).get("momentum_decay_ratio")
    if decay_ratio is None:
        decay_ratio = _clamp(vel3 / vel10, -3, 3) if vel10 else 0.0

    feats = {
        "pressure_diff": _clamp((buy - 50.0) / 50.0, -1, 1),
        "buy_pressure": _clamp(buy / 100.0, 0, 1),
        "velocity_bps": bps((momentum or {}).get("velocity")),
        "acceleration_bps": bps((momentum or {}).get("acceleration")),
        "displacement_bps": bps((candle or {}).get("distance_from_open")),
        "body_ratio": float((candle or {}).get("body_ratio") or 0.0),
        "upper_wick_ratio": float((candle or {}).get("upper_wick_ratio") or 0.0),
        "lower_wick_ratio": float((candle or {}).get("lower_wick_ratio") or 0.0),
        "close_position": float((candle or {}).get("close_position") or 0.5),
        "elapsed_frac": _clamp(float(elapsed or 0.0) / float(tf or 60), 0, 1),
        "remaining_frac": _clamp(1.0 - float(elapsed or 0.0) / float(tf or 60), 0, 1),
        "tick_freq_10s": _clamp(tfreq, 0, 100),
        "efficiency": float((pressure or {}).get("efficiency") or 0.0),
        "consistency": float(cons or 0.0),
        "persistence_growth": _clamp((persistence or {}).get("pressure_growth_rate")),
        "consecutive_ratio": _clamp(run / total_ticks, 0, 1),
        "range_bps": bps((candle or {}).get("range")),
    }
    return {k: float(feats.get(k, 0.0) or 0.0) for k in MH_FEATURE_NAMES}


def _vec(features):
    return [float((features or {}).get(k, 0.0) or 0.0) for k in MH_FEATURE_NAMES]


def _sigmoid(z):
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    e = math.exp(z)
    return e / (1.0 + e)


def _fit_logistic(X, y, epochs=50, lr=0.3, l2=0.01):
    """رگرسیون لوجستیک دسته‌ای با استانداردسازی؛ (weights, bias, mean, std)."""
    n = len(X)
    if n > 800:
        epochs = min(epochs, 25)   # سرور کوچک: آموزش کامل روی دادهٔ زیاد سنگین است
    elif n > 400:
        epochs = min(epochs, 35)
    d = len(MH_FEATURE_NAMES)
    mean = [sum(row[j] for row in X) / n for j in range(d)]
    std = []
    for j in range(d):
        var = sum((row[j] - mean[j]) ** 2 for row in X) / n
        s = math.sqrt(var)
        std.append(s if s > 1e-9 else 1.0)
    Z = [[(row[j] - mean[j]) / std[j] for j in range(d)] for row in X]
    w = [0.0] * d
    b = 0.0
    base = sum(y) / n if n else 0.5
    b = math.log(base / (1.0 - base)) if 0 < base < 1 else 0.0
    for _ep in range(epochs):
        gw = [0.0] * d
        gb = 0.0
        for row, yi in zip(Z, y):
            z = b + sum(wj * xj for wj, xj in zip(w, row))
            err = _sigmoid(z) - yi
            gb += err
            for j in range(d):
                gw[j] += err * row[j]
        step = lr / max(n, 1)
        for j in range(d):
            w[j] -= step * (gw[j] + l2 * n * w[j])
        b -= step * gb
    return w, b, mean, std


def _predict_with(model, features):
    x = _vec(features)
    z = model["bias"]
    for j, wj in enumerate(model["weights"]):
        z += wj * ((x[j] - model["mean"][j]) / model["std"][j])
    p = _sigmoid(z)
    return max(0.01, min(0.99, p))


def _brier(probs, ys):
    if not ys:
        return None
    return sum((p - y) ** 2 for p, y in zip(probs, ys)) / len(ys)


def _ece(probs, ys, bins=10):
    if not ys:
        return None
    buckets = [[] for _ in range(bins)]
    for p, y in zip(probs, ys):
        buckets[min(bins - 1, int(p * bins))].append((p, y))
    err = 0.0
    for bk in buckets:
        if bk:
            err += (len(bk) / len(ys)) * abs(sum(p for p, _y in bk) / len(bk) - sum(y for _p, y in bk) / len(bk))
    return err


class MultiHorizonPredictor:
    """مدل احتمال حرکت قیمت برای هر افق زمانی؛ بدون دادهٔ معتبر، خروجی None."""

    def __init__(self, cfg=None):
        self.cfg = cfg
        self.models = {}   # horizon_key(str) -> model dict

    # ---------- آموزش ----------
    def train_samples(self, samples, horizon_key=None):
        """samples: [{ts, features, label(0/1/None), draw(bool), horizon_key?}]"""
        grouped = {}
        for s in samples or []:
            hk = str(s.get("horizon_key") or horizon_key or "")
            if not hk:
                continue
            grouped.setdefault(hk, []).append(s)
        summary = {}
        min_n = int(getattr(self.cfg, "mh_min_samples", 200) or 200)
        min_cls = int(getattr(self.cfg, "mh_min_class_samples", 25) or 25)
        max_ece = float(getattr(self.cfg, "mh_max_calibration_error", 0.20) or 0.20)
        for hk, items in grouped.items():
            items = sorted(items, key=lambda s: float(s.get("ts") or 0))
            binary = [s for s in items if s.get("label") in (0, 1)]
            draws = sum(1 for s in items if s.get("draw"))
            draw_rate = draws / len(items) if items else 0.0
            up = sum(1 for s in binary if s["label"] == 1)
            down = len(binary) - up
            info = {"samples": len(items), "binary": len(binary), "up": up, "down": down,
                    "draw_rate": round(draw_rate, 4), "validated": False}
            if len(binary) < min_n or up < min_cls or down < min_cls:
                info["reason_fa"] = (f"دادهٔ واقعی کافی نیست (نمونهٔ دودویی {len(binary)}، حداقل {min_n} لازم؛ "
                                     f"بالا {up} / پایین {down})")
                summary[hk] = info
                continue
            cut = int(len(binary) * 0.7)
            train, test = binary[:cut], binary[cut:]
            if len(test) < 10 or len({s["label"] for s in train}) < 2:
                info["reason_fa"] = "تقسیم زمانی آموزش/آزمون معتبر نیست"
                summary[hk] = info
                continue
            Xtr = [_vec(s.get("features")) for s in train]
            ytr = [int(s["label"]) for s in train]
            w, b, mean, std = _fit_logistic(Xtr, ytr)
            tmp = {"weights": w, "bias": b, "mean": mean, "std": std}
            probs = [_predict_with(tmp, s.get("features")) for s in test]
            ys = [int(s["label"]) for s in test]
            brier = _brier(probs, ys)
            base_rate = sum(ytr) / len(ytr) if ytr else 0.5
            base_brier = _brier([base_rate] * len(ys), ys)
            ece = _ece(probs, ys)
            info.update({"oos_brier": round(brier, 4) if brier is not None else None,
                         "oos_base_brier": round(base_brier, 4) if base_brier is not None else None,
                         "oos_ece": round(ece, 4) if ece is not None else None,
                         "oos_n": len(test)})
            if brier is None or base_brier is None or brier >= base_brier:
                info["reason_fa"] = "در دادهٔ خارج‌نمونه از نرخ پایه بهتر نیست؛ افق حذف شد"
                summary[hk] = info
                continue
            if ece is not None and ece > max_ece:
                info["reason_fa"] = f"کالیبراسیون خارج‌نمونه ضعیف است (ECE={ece:.2f} > {max_ece:g})؛ افق حذف شد"
                summary[hk] = info
                continue
            # معتبر: روی همهٔ داده بازآموزی می‌شود (ارزیابی قبلاً خارج‌نمونه انجام شده)
            w2, b2, mean2, std2 = _fit_logistic([_vec(s.get("features")) for s in binary],
                                                [int(s["label"]) for s in binary])
            self.models[hk] = {"weights": w2, "bias": b2, "mean": mean2, "std": std2,
                               "stats": {"samples": len(items), "binary": len(binary),
                                         "draw_rate": draw_rate, "oos_brier": brier,
                                         "oos_base_brier": base_brier, "oos_ece": ece,
                                         "oos_n": len(test), "validated": True}}
            info["validated"] = True
            info["reason_fa"] = "معتبر در ارزیابی خارج‌نمونه"
            summary[hk] = info
        return summary

    def train_from_ticks(self, ticks, cfg=None, tolerance=4.0, max_per_horizon=700, stride_sec=5.0):
        """ساخت نمونه از تیک‌های واقعی ضبط‌شده و آموزش همهٔ افق‌ها.

        لحظهٔ ورود فقط روی تیک موجود است؛ برچسب هر افق از اولین تیک در/بعد از
        ts+horizon (با تلرانس) خوانده می‌شود. هیچ مسیر قیمتی ساخته نمی‌شود.
        """
        cfg = cfg or self.cfg
        tf = 60
        by_asset = {}
        for r in ticks or []:
            try:
                by_asset.setdefault(str(r["asset"]), []).append(r)
            except Exception:
                continue
        for lst in by_asset.values():
            lst.sort(key=lambda r: float(r["ts"]))
        samples = []
        mom_an = MomentumAnalyzer()
        candle_an = LiveCandleAnalyzer()
        pers_an = PressurePersistenceAnalyzer()
        for asset, lst in by_asset.items():
            ts_list = [float(r["ts"]) for r in lst]
            # گروه‌بندی بر اساس کندل
            candles = {}
            for r in lst:
                candles.setdefault(int(r["candle_open"]), []).append(r)
            for c_open, g in candles.items():
                g.sort(key=lambda r: float(r["ts"]))
                last_entry_ts = None
                pa_prefix = []  # تیک‌های تجمعی تا لحظهٔ فعلی این کندل
                pa = PressureAnalyzer()
                pa.reset(c_open)
                for r in g:
                    ts = float(r["ts"])
                    pa_prefix.append({"ts": ts, "price": float(r["price"])})
                    pa.add_tick(ts, float(r["price"]))   # افزایشی: بدون ساخت دوباره از صفر
                    if last_entry_ts is not None and ts - last_entry_ts < stride_sec:
                        continue
                    elapsed = ts - c_open
                    if elapsed < 2.0 or len(pa_prefix) < 4:
                        continue
                    last_entry_ts = ts
                    pressure = pa.summary(ts)
                    if not pressure.get("valid"):
                        continue
                    candle = candle_an.analyze(float(r["open"]), float(r["high"]), float(r["low"]),
                                                 float(r["price"]), pa_prefix, elapsed)
                    momentum = mom_an.analyze(pressure, float(r["open"]), float(r["price"]), 0.0)
                    persistence = pers_an.analyze(pa_prefix, pressure, momentum, candle, {}, None, ts)
                    feats = build_mh_features(pressure, candle, momentum, persistence, elapsed, tf, pa_prefix)
                    entry_price = float(r["price"])
                    idx = bisect.bisect_left(ts_list, ts)
                    for hk in [str(h) for h in HORIZONS] + ["same_candle"]:
                        if hk == "same_candle":
                            target = c_open + tf
                        else:
                            target = ts + int(hk)
                        j = bisect.bisect_left(ts_list, target, lo=idx)
                        if j >= len(lst):
                            continue
                        ft = float(lst[j]["ts"])
                        if ft - target > tolerance:
                            continue
                        fp = float(lst[j]["price"])
                        if fp == entry_price:
                            samples.append({"ts": ts, "features": feats, "label": None,
                                            "draw": True, "horizon_key": hk, "asset": asset})
                        else:
                            samples.append({"ts": ts, "features": feats,
                                            "label": 1 if fp > entry_price else 0,
                                            "draw": False, "horizon_key": hk, "asset": asset})
        # سقف نمونه برای سرعت آموزش (نمونه‌برداری یکنواخت زمانی)
        capped = []
        grouped = {}
        for s in samples:
            grouped.setdefault(s["horizon_key"], []).append(s)
        for hk, items in grouped.items():
            if len(items) > max_per_horizon:
                step = len(items) / float(max_per_horizon)
                picked = [items[int(i * step)] for i in range(max_per_horizon)]
                capped.extend(picked)
            else:
                capped.extend(items)
        return self.train_samples(capped)

    # ---------- پیش‌بینی ----------
    def predict(self, horizon_key, features):
        model = self.models.get(str(horizon_key))
        if not model or not model.get("stats", {}).get("validated"):
            return None
        p = _predict_with(model, features)
        st = model["stats"]
        n_oos = max(int(st.get("oos_n") or 1), 1)
        unc = 1.96 * math.sqrt(max(p * (1.0 - p), 0.0) / n_oos) + float(st.get("oos_ece") or 0.0)
        return {"prob_up": round(p, 4), "draw_rate": float(st.get("draw_rate") or 0.0),
                "uncertainty": round(min(unc, 0.5), 4), "samples": int(st.get("samples") or 0),
                "oos_n": n_oos, "oos_brier": float(st.get("oos_brier") or 0.0),
                "horizon_key": str(horizon_key)}

    def summary(self):
        out = {}
        for hk in [str(h) for h in HORIZONS] + ["same_candle"]:
            m = self.models.get(hk)
            if m:
                st = m["stats"]
                out[hk] = {"validated": True, "samples": st["samples"],
                           "oos_brier": round(float(st["oos_brier"]), 4),
                           "draw_rate": round(float(st["draw_rate"]), 4)}
            else:
                out[hk] = {"validated": False}
        return out

    def validated_count(self):
        return sum(1 for m in self.models.values() if m.get("stats", {}).get("validated"))

    def replace_if_better(self, candidate):
        """جایگزینی فقط وقتی مدل کاندید در خارج‌نمونه بهتر از مدل فعلی باشد."""
        replaced = []
        for hk, model in (candidate.models or {}).items():
            st = model.get("stats") or {}
            if not st.get("validated"):
                continue
            cur = self.models.get(hk)
            _cur_st = (cur or {}).get("stats") or {}
            if not cur or not _cur_st.get("validated") or float(st.get("oos_brier") or 9) < float(_cur_st.get("oos_brier") or 9):
                self.models[hk] = model
                replaced.append(hk)
        return replaced

    # ---------- ذخیره / بارگذاری ----------
    def save(self, path):
        data = {hk: {"weights": m["weights"], "bias": m["bias"], "mean": m["mean"],
                     "std": m["std"], "stats": m["stats"]} for hk, m in self.models.items()}
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)

    def load(self, path):
        if not path or not os.path.exists(path):
            return False
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and data:
                self.models = {str(k): v for k, v in data.items()}
                return True
        except Exception:
            return False
        return False
