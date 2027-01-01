# -*- coding: utf-8 -*-
"""تحلیل فشار خریدار/فروشنده (PressureAnalyzer).

اگر حجم واقعی سمت مهاجم (Aggressor) در دسترس باشد از فرمول‌های دقیق استفاده
می‌شود؛ در غیر این صورت فشار از روی تغییرات قیمت تیک‌ها **تخمین** زده می‌شود
و هرگز به‌عنوان حجم واقعی معرفی نمی‌شود.

API فعلی Pocket Option حجم واقعی، Bid/Ask و دفتر سفارشات نمی‌دهد؛ بنابراین
در اجرای واقعی همیشه Estimated Pressure خواهیم داشت (source='estimated').
"""
from dataclasses import dataclass


@dataclass
class Tick:
    ts: float
    price: float


@dataclass
class WindowPressure:
    label: str
    seconds: float
    buy_pct: float = 50.0
    sell_pct: float = 50.0
    pos_ticks: int = 0
    neg_ticks: int = 0
    neutral_ticks: int = 0
    ticks: int = 0
    pos_disp: float = 0.0
    neg_disp: float = 0.0
    velocity: float = 0.0
    valid: bool = False


WINDOWS = (("1s", 1.0), ("3s", 3.0), ("5s", 5.0), ("10s", 10.0), ("all", None))


class PressureAnalyzer:
    def __init__(self):
        self.ticks = []
        self.candle_open_time = None
        self._real_buy = 0.0
        self._real_sell = 0.0
        self._has_real = False

    def reset(self, candle_open_time=None):
        self.ticks = []
        self.candle_open_time = candle_open_time
        self._real_buy = self._real_sell = 0.0
        self._has_real = False

    def add_tick(self, ts, price):
        self.ticks.append(Tick(float(ts), float(price)))

    def set_real_volume(self, buy_volume, sell_volume):
        """حجم واقعی سمت مهاجم (در صورت وجود در فید بازار)."""
        if buy_volume is None or sell_volume is None:
            return
        buy_volume = float(buy_volume)
        sell_volume = float(sell_volume)
        if buy_volume + sell_volume <= 0:
            return
        self._real_buy = buy_volume
        self._real_sell = sell_volume
        self._has_real = True

    def _window_ticks(self, seconds, now):
        if seconds is None:
            if self.candle_open_time is not None:
                return [t for t in self.ticks if t.ts >= self.candle_open_time]
            return list(self.ticks)
        return [t for t in self.ticks if now - seconds < t.ts <= now]

    def _compute_window(self, label, seconds, now):
        w = WindowPressure(label=label, seconds=float(seconds or 0))
        ts_list = self._window_ticks(seconds, now)
        w.ticks = len(ts_list)
        if len(ts_list) < 2:
            return w
        pos = neg = neu = 0
        pos_disp = neg_disp = 0.0
        for a, b in zip(ts_list, ts_list[1:]):
            d = b.price - a.price
            if d > 0:
                pos += 1
                pos_disp += d
            elif d < 0:
                neg += 1
                neg_disp += -d
            else:
                neu += 1
        w.pos_ticks, w.neg_ticks, w.neutral_ticks = pos, neg, neu
        w.pos_disp, w.neg_disp = pos_disp, neg_disp
        span = ts_list[-1].ts - ts_list[0].ts
        w.velocity = (ts_list[-1].price - ts_list[0].price) / span if span > 0 else 0.0
        total_disp = pos_disp + neg_disp
        n_dir = pos + neg
        if n_dir == 0 or total_disp <= 0:
            return w  # نامعتبر: حرکت/تیک جهت‌دار نداریم
        tick_share = pos / n_dir
        disp_share = pos_disp / total_disp
        buy = 100.0 * (0.5 * tick_share + 0.5 * disp_share)
        w.buy_pct = buy
        w.sell_pct = 100.0 - buy
        w.valid = True
        return w

    def _runs(self):
        up = down = best_up = best_down = 0
        prices = [t.price for t in self.ticks]
        for a, b in zip(prices, prices[1:]):
            if b > a:
                up += 1
                down = 0
                best_up = max(best_up, up)
            elif b < a:
                down += 1
                up = 0
                best_down = max(best_down, down)
            else:
                up = down = 0
        return best_up, best_down

    def efficiency(self, ticks):
        if len(ticks) < 2:
            return 0.0
        total = sum(abs(b.price - a.price) for a, b in zip(ticks, ticks[1:]))
        if total <= 0:
            return 0.0
        return abs(ticks[-1].price - ticks[0].price) / total

    def summary(self, now):
        now = float(now)
        wins = {label: self._compute_window(label, sec, now) for label, sec in WINDOWS}
        allw = wins["all"]
        source = "real" if self._has_real else "estimated"
        if self._has_real:
            tot = self._real_buy + self._real_sell
            buy = self._real_buy / tot * 100.0
            valid_all = tot > 0
        else:
            buy = allw.buy_pct
            valid_all = allw.valid
        sell = 100.0 - buy

        def count_at(thr, side):
            key = "buy_pct" if side == "buy" else "sell_pct"
            return sum(1 for k in ("1s", "3s", "5s", "10s")
                       if wins[k].valid and getattr(wins[k], key) >= thr)

        w1_valid = wins["1s"].valid
        w1_buy = wins["1s"].buy_pct if w1_valid else buy
        if w1_valid and abs(w1_buy - 50) > 12 and (w1_buy - 50) * (buy - 50) < 0:
            trend = "reversing"
        elif w1_buy - buy > 8:
            trend = "rising"
        elif buy - w1_buy > 8:
            trend = "falling"
        else:
            trend = "stable"

        best_up, best_down = self._runs()
        all_ticks = self._window_ticks(None, now)
        accel = 0.0
        if wins["1s"].valid and wins["10s"].valid:
            accel = wins["1s"].velocity - wins["10s"].velocity
        return {
            "buy_pressure": round(buy, 2),
            "sell_pressure": round(sell, 2),
            "source": source,
            "valid": bool(valid_all),
            "windows": wins,
            "trend": trend,
            "velocity": allw.velocity,
            "velocity_1s": wins["1s"].velocity,
            "velocity_3s": wins["3s"].velocity,
            "velocity_5s": wins["5s"].velocity,
            "velocity_10s": wins["10s"].velocity,
            "acceleration": accel,
            "consecutive_up": best_up,
            "consecutive_down": best_down,
            "efficiency": self.efficiency(all_ticks),
            "tick_count": len(self.ticks),
            "last_ts": self.ticks[-1].ts if self.ticks else None,
            "stable_buy_60": count_at(60.0, "buy"),
            "stable_sell_60": count_at(60.0, "sell"),
            "stable_buy_65": count_at(65.0, "buy"),
            "stable_sell_65": count_at(65.0, "sell"),
        }

    def real_volume_stats(self):
        """فرمول‌های دقیق حجم واقعی (وقتی در دسترس است)."""
        tot = self._real_buy + self._real_sell
        if tot <= 0 or not self._has_real:
            return None
        return {
            "total_volume": tot,
            "buy_pressure": self._real_buy / tot * 100.0,
            "sell_pressure": self._real_sell / tot * 100.0,
            "volume_delta": self._real_buy - self._real_sell,
            "order_flow_imbalance": (self._real_buy - self._real_sell) / tot,
        }
