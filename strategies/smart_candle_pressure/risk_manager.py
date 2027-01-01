# -*- coding: utf-8 -*-
"""مدیریت ریسک Smart Candle Pressure (محافظه‌کارانه، بدون مارتینگل)."""
import time


class SmartRiskManager:
    def __init__(self, cfg):
        self.cfg = cfg

    def _today_start(self, now_ts):
        lt = time.localtime(now_ts)
        return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))

    def check(self, trades, balance, open_trade, signal_key, now_ts):
        """برمی‌گرداند (ok, reason_fa, amount). trades: ردیف‌های لجر این استراتژی."""
        cfg = self.cfg
        if cfg.kill_switch:
            return False, "🛑 کیل سوییچ فعال است؛ معامله مجاز نیست", 0.0
        if open_trade is not None:
            return False, "یک معاملهٔ باز دیگر وجود دارد (حداکثر معاملات هم‌زمان)", 0.0
        if signal_key and any(t.get("signal_key") == signal_key for t in trades or []):
            return False, "این نماد در این کندل قبلاً معامله شده است (جلوگیری از تکرار)", 0.0
        if balance is None or float(balance) <= 0:
            return False, "موجودی حساب مشخص نیست", 0.0
        balance = float(balance)
        if balance < 1.0:
            return False, "موجودی کمتر از حداقل مبلغ ترید (۱ دلار) است", 0.0

        closed = [t for t in (trades or []) if t.get("result") in ("win", "loss", "draw")]
        closed.sort(key=lambda t: float(t.get("entry_time") or 0), reverse=True)

        # باخت‌های پیاپی — فقط زنجیرهٔ امروز (تساوی زنجیره را نمی‌شکند و حساب هم نمی‌شود)؛
        # «توقف امروز» واقعی است: از فردا زنجیره از صفر شروع می‌شود. قفل همیشگی روی کل تاریخچه
        # بن‌بست می‌ساخت (ترید ممنوع ← بردِ شکستن زنجیره ناممکن ← قفل همیشگی). سقف ۰ یعنی بدون سقف.
        day0 = self._today_start(float(now_ts))
        consec = 0
        for t in closed:
            if float(t.get("entry_time") or 0) < day0:
                break
            if t["result"] == "loss":
                consec += 1
            elif t["result"] == "win":
                break
        _maxc = int(cfg.max_consecutive_losses or 0)
        if _maxc > 0 and consec >= _maxc:
            return False, f"رسیدن به سقف باخت پیاپی ({consec} باخت)؛ توقف امروز", 0.0

        # کول‌داون بعد از آخرین باخت (از زمان انقضای آن معامله)
        last_loss = next((t for t in closed if t["result"] == "loss"), None)
        if last_loss is not None and cfg.cooldown_after_loss_sec:
            base = float(last_loss.get("expiry_time") or (float(last_loss.get("entry_time") or 0) + 60))
            left = base + float(cfg.cooldown_after_loss_sec) - float(now_ts)
            if left > 0:
                return False, f"کول‌داون بعد از باخت ({int(left)} ثانیه مانده)", 0.0

        # سقف ضرر روزانه
        day0 = self._today_start(float(now_ts))
        today_pnl = sum(float(t.get("profit") or 0.0) for t in closed
                        if float(t.get("entry_time") or 0) >= day0)
        if today_pnl <= -(float(cfg.max_daily_loss_pct or 2.0) / 100.0 * balance):
            return False, f"رسیدن به سقف ضرر روزانه ({float(cfg.max_daily_loss_pct):g}٪)؛ توقف امروز", 0.0

        amount = round(balance * float(cfg.amount_pct or 0.5) / 100.0, 2)
        if amount < 1.0:
            amount = 1.0
        return True, "", amount
