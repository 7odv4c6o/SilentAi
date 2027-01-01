# -*- coding: utf-8 -*-
"""بخش اختیاری Machine Learning و محاسبات ارزش موردانتظار (EV).

هیچ مدل یا درصد موفقیت ساختگی تولید نمی‌شود: اگر دادهٔ واقعی کافی نباشد یا
scikit-learn نصب نباشد، predict_proba مقدار None برمی‌گرداند و استراتژی
بدون ML (فقط امتیازدهی قانون‌مند) کار می‌کند.
"""
import json
import os

FEATURE_NAMES = (
    "buy_pressure", "sell_pressure", "volume_delta", "tick_frequency",
    "price_velocity", "price_acceleration", "body_ratio", "upper_wick_ratio",
    "lower_wick_ratio", "close_position", "time_elapsed", "remaining_time",
    "atr", "rsi", "ema_distance", "market_trend", "pressure_change",
    "support_distance", "resistance_distance", "entry_price_position",
)


def breakeven_probability(payout_ratio):
    """احتمال سربه‌سر: 1/(1+Payout). payout_ratio = سود خالص/مبلغ (مثلاً 0.8)."""
    p = float(payout_ratio or 0.0)
    return 1.0 / (1.0 + p) if p > 0 else 1.0


def expected_value(win_probability, payout_ratio):
    """EV به ازای هر واحد مبلغ: P*Payout - (1-P)."""
    p = float(payout_ratio or 0.0)
    w = float(win_probability or 0.0)
    return w * p - (1.0 - w)


def build_features(pressure, candle, momentum, structure, elapsed, remaining):
    trend_map = {"up": 1.0, "down": -1.0, "range": 0.0}
    ema_dist = 0.0
    try:
        if structure.get("ema21") and structure.get("atr14"):
            ema_dist = (float(candle.get("close") or 0) - float(structure["ema21"])) / float(structure["atr14"])
    except Exception:
        ema_dist = 0.0
    feats = {
        "buy_pressure": float(pressure.get("buy_pressure", 50.0) or 50.0),
        "sell_pressure": float(pressure.get("sell_pressure", 50.0) or 50.0),
        "volume_delta": float(pressure.get("buy_pressure", 50.0) - pressure.get("sell_pressure", 50.0)),
        "tick_frequency": float(pressure.get("tick_count") or 0),
        "price_velocity": float(momentum.get("velocity") or 0.0),
        "price_acceleration": float(momentum.get("acceleration") or 0.0),
        "body_ratio": float(candle.get("body_ratio") or 0.0),
        "upper_wick_ratio": float(candle.get("upper_wick_ratio") or 0.0),
        "lower_wick_ratio": float(candle.get("lower_wick_ratio") or 0.0),
        "close_position": float(candle.get("close_position") or 0.5),
        "time_elapsed": float(elapsed or 0.0),
        "remaining_time": float(remaining or 0.0),
        "atr": float(structure.get("atr14") or 0.0),
        "rsi": float(structure.get("rsi14") or 50.0),
        "ema_distance": float(ema_dist),
        "market_trend": trend_map.get(structure.get("trend"), 0.0),
        "pressure_change": float((pressure.get("windows") or {}).get("1s").buy_pct - pressure.get("buy_pressure", 50.0))
        if (pressure.get("windows") or {}).get("1s") and getattr((pressure.get("windows") or {}).get("1s"), "valid", False) else 0.0,
        "support_distance": float(structure.get("dist_support_atr") or 0.0),
        "resistance_distance": float(structure.get("dist_resistance_atr") or 0.0),
        "entry_price_position": float(candle.get("close_position") or 0.5),
    }
    return {k: float(feats.get(k, 0.0) or 0.0) for k in FEATURE_NAMES}


class SampleRecorder:
    """ذخیره نمونه‌های واقعی تصمیم برای آموزش آینده (بدون لیبل جعلی)."""

    def __init__(self, path):
        self.path = path

    def append(self, sample):
        d = os.path.dirname(self.path)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(sample, ensure_ascii=False) + "\n")

    def load(self):
        out = []
        if not os.path.exists(self.path):
            return out
        with open(self.path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except Exception:
                    continue
        return out


class LogisticModel:
    """مدل اختیاری لوجستیک؛ بدون داده کافی یا sklearn غیرفعال است."""

    def __init__(self):
        self.model = None
        self.available = False

    def fit(self, samples):
        labeled = [s for s in samples if s.get("label") in (0, 1) and isinstance(s.get("features"), dict)]
        if len(labeled) < 100:
            return False
        labels = {s["label"] for s in labeled}
        if len(labels) < 2:
            return False
        try:
            from sklearn.linear_model import LogisticRegression
        except Exception:
            return False
        X = [[float(s["features"].get(k, 0.0) or 0.0) for k in FEATURE_NAMES] for s in labeled]
        y = [int(s["label"]) for s in labeled]
        self.model = LogisticRegression(max_iter=500)
        self.model.fit(X, y)
        self.available = True
        return True

    def predict_proba(self, features):
        if not self.available or self.model is None:
            return None
        try:
            x = [[float(features.get(k, 0.0) or 0.0) for k in FEATURE_NAMES]]
            proba = self.model.predict_proba(x)[0]
            classes = list(getattr(self.model, "classes_", [0, 1]))
            idx = classes.index(1) if 1 in classes else -1
            return float(proba[idx])
        except Exception:
            return None
