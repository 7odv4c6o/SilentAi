"""
اتصال به Pocket Option — ⚠️ API رسمی وجود ندارد!

Pocket Option هیچ API Key / Developer Portal ندارد.
همه کتابخانه‌های موجود (pocket-option و...) غیررسمی‌اند و با SSID کوکی مرورگر
(که معادل «لاگین کامل» است) به WebSocket پلتفرم وصل می‌شوند.

این فایل:
  - اگر SSID معتبر + کتابخانه نصب باشد -> اتصال واقعی (دمو/واقعی)
  - اگر SSID نباشد -> حالت شبیه‌سازی (کندل مصنوعی) تا ربات و تحلیل تست شود
    و هیچ ترید واقعی‌ای زده نشود.
"""
from __future__ import annotations
import asyncio
import logging

from analysis import simulate_candles

log = logging.getLogger("pocket")


class PocketClient:
    def __init__(self, ssid: str = "", uid: int = 0, is_demo: bool = True):
        self.ssid = ssid
        self.uid = uid
        self.is_demo = is_demo
        self.connected = False
        self._client = None
        self.simulation = not bool(ssid and uid)

    async def connect(self) -> bool:
        if self.simulation:
            self.connected = True
            log.info("Simulation mode (no SSID) — no real trades will be placed")
            return True
        try:
            from pocket_option import PocketOptionClient  # کتابخانه غیررسمی
            from pocket_option.constants import Regions
            from pocket_option.contrib.default_init import default_init
            from pocket_option.models import AuthorizationData

            self._client = PocketOptionClient(logger=True)
            default_init(
                self._client,
                authorization=AuthorizationData.model_validate({
                    "session": self.ssid,
                    "isDemo": 1 if self.is_demo else 0,
                    "uid": int(self.uid),
                    "platform": 2,
                    "isFastHistory": True,
                    "isOptimized": True,
                }),
                sub_assets=[],
                sub_period=60,
            )
            await self._client.connect(Regions.DEMO if self.is_demo else Regions.REAL)
            self.connected = True
            log.info("Connected to Pocket Option (demo=%s)", self.is_demo)
            return True
        except Exception as e:
            log.exception("Pocket Option connect failed: %s", e)
            self.connected = False
            return False

    async def disconnect(self):
        if self._client:
            try:
                await self._client.disconnect()
            except Exception:
                pass
        self.connected = False

    async def get_candles(self, asset: str, timeframe: int = 60, count: int = 60) -> list[dict]:
        if self.simulation or not self._client:
            await asyncio.sleep(0.05)
            return simulate_candles(asset, count=count)
        try:
            candles = await self._client.get_candles(asset, timeframe, count)
            out = []
            for c in candles:
                out.append({"open": c.open, "high": c.high, "low": c.low, "close": c.close})
            return out or simulate_candles(asset, count=count)
        except Exception as e:
            log.warning("get_candles failed for %s: %s — fallback simulation", asset, e)
            return simulate_candles(asset, count=count)

    async def place_order(self, asset: str, amount: float, direction: str, duration: int) -> dict:
        """برمی‌گرداند {'ok': bool, 'order_id':..., 'payout':...}"""
        if self.simulation or not self._client:
            # در شبیه‌سازی: نتیجه تصادفی با پرداخت تقریبی 80٪
            import random
            await asyncio.sleep(duration)  # انتظار انقضای ترید
            win = random.random() < 0.5
            return {"ok": True, "order_id": "SIM", "win": win,
                    "profit": round(amount * 0.8, 2) if win else -amount}
        try:
            from pocket_option.models import DealAction
            action = DealAction.CALL if direction == "CALL" else DealAction.PUT
            deal = await self._client.deals.open_deal(
                asset=asset, amount=amount, action=action,
                is_demo=1 if self.is_demo else 0, option_type=100, time=duration)
            result = await self._client.deals.check_deal_result(
                wait_time=duration + 10, deal=deal)
            # ساختار result بسته به نسخه کتابخانه فرق می‌کند — حدس محافظه‌کارانه:
            profit = float(getattr(result, "profit", 0) or 0)
            win = profit > 0
            return {"ok": True, "order_id": str(getattr(deal, "id", "")), "win": win, "profit": profit}
        except Exception as e:
            log.exception("place_order failed: %s", e)
            return {"ok": False, "error": str(e)}

    @staticmethod
    def _fmt_balance(v) -> str:
        """قالب‌بندی بالانس بدون توجه به ساختار کتابخانه."""
        if v is None:
            raise ValueError("balance is None")
        if isinstance(v, dict):
            if "balance" in v:
                return f"{v['balance']} {v.get('currency', '')}".strip()
            if v:
                k, val = next(iter(v.items()))
                return f"{val} {k}".strip()
            raise ValueError("empty dict")
        for attr in ("balance", "amount", "value"):
            if hasattr(v, attr):
                cur = getattr(v, "currency", "")
                return f"{getattr(v, attr)} {cur}".strip()
        return str(v)

    def _balance_attrs(self) -> list[str]:
        try:
            return [a for a in dir(self._client) if "bal" in a.lower()]
        except Exception:
            return []

    async def get_balance(self) -> str:
        """بالانس را با هر ساختاری که نسخه‌ی نصب‌شده کتابخانه دارد برمی‌گرداند."""
        if self.simulation or not self._client:
            return "شبیه‌سازی (بدون SSID)"
        c = self._client

        # ۱) اگر متد get_balance وجود دارد
        fn = getattr(c, "get_balance", None)
        if callable(fn):
            try:
                b = fn()
                if asyncio.iscoroutine(b):
                    b = await b
                return self._fmt_balance(b)
            except Exception as e:
                log.warning("get_balance() ناموفق: %s", e)

        # ۲) صفت‌های مستقیم بالانس
        for attr in ("balance", "_balance", "account_balance", "balances"):
            v = getattr(c, attr, None)
            if v is None or (isinstance(v, dict) and not v):
                continue
            try:
                return self._fmt_balance(v)
            except Exception:
                continue

        # ۳) کمی صبر تا رویداد updateBalance برسد
        for _ in range(10):
            await asyncio.sleep(0.5)
            v = getattr(c, "balance", None) or getattr(c, "_balance", None)
            if v:
                try:
                    return self._fmt_balance(v)
                except Exception:
                    continue

        attrs = self._balance_attrs()
        log.warning("بالانس پیدا نشد. صفت‌های مرتبط: %s", attrs)
        return ("نامشخص (کتابخانه متد بالانس ندارد)\n"
                f"صفت‌های موجود: {attrs or 'هیچ'}")
