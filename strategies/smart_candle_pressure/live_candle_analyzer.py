# -*- coding: utf-8 -*-
"""تحلیل لحظه‌ای کندل در حال تشکیل (LiveCandleAnalyzer)."""


class LiveCandleAnalyzer:
    def analyze(self, open_price, high, low, current_price, ticks, elapsed_sec):
        o = float(open_price)
        h = float(high)
        l = float(low)
        c = float(current_price)
        rng = h - l
        body = abs(c - o)
        upper = h - max(o, c)
        lower = min(o, c) - l
        valid = rng > 0
        body_ratio = (body / rng) if valid else 0.0
        upper_ratio = (upper / rng) if valid else 0.0
        lower_ratio = (lower / rng) if valid else 0.0
        close_pos = ((c - l) / rng) if valid else 0.5
        direction = 1 if c > o else (-1 if c < o else 0)

        # چند مرتبه قیمت از Open عبور کرده؟ (تعیین بی‌تصمیمی بازار)
        crosses = 0
        prev_side = 0
        for t in ticks or []:
            p = t.price if hasattr(t, "price") else float(t.get("price", o))
            side = 1 if p > o else (-1 if p < o else 0)
            if side != 0 and prev_side != 0 and side != prev_side:
                crosses += 1
            if side != 0:
                prev_side = side

        elapsed = max(float(elapsed_sec or 0.0), 0.0)
        return {
            "valid": valid,
            "open": o, "high": h, "low": l, "close": c,
            "body_size": body,
            "upper_wick": upper,
            "lower_wick": lower,
            "range": rng,
            "body_ratio": body_ratio,
            "upper_wick_ratio": upper_ratio,
            "lower_wick_ratio": lower_ratio,
            "close_position": close_pos,
            "direction": direction,
            "doji": bool(valid and body_ratio < 0.10),
            "crosses_open": crosses,
            "expansion_speed": (body / elapsed) if elapsed > 0 else 0.0,
            "distance_from_open": c - o,
            "distance_from_high": h - c,
            "distance_from_low": c - l,
            "elapsed_sec": elapsed,
        }
