"""
اتصال به Pocket Option — ⚠️ API رسمی وجود ندارد!

Pocket Option هیچ API Key / Developer Portal ندارد.
همه کتابخانه‌های موجود (pocket-option و...) غیررسمی‌اند و با SSID کوکی مرورگر
(که معادل «لاگین کامل» است) به WebSocket پلتفرم وصل می‌شوند.

این فایل برای کتابخانه‌ی pocket-option نسخه‌ی 0.4.0 نوشته شده است:
  - اتصال: PocketOptionClient + default_init + Regions
  - احراز هویت: wait_for_authorization (مهم! قبل از هر emit باید صبر کرد،
    وگرنه خطای "/ is not a connected namespace" می‌گیریم)
  - بالانس: client.emit.update_balance() + رویداد successupdateBalance
  - کندل: client.candles.get_candles(...) + درخواست load_history_period
  - ترید: client.deals.open_deal(...) + client.deals.check_deal_result(...)

اگر SSID/UID نداشته باشیم -> حالت شبیه‌سازی (کندل مصنوعی) و هیچ ترید واقعی‌ای زده نمی‌شود.
اگر SSID باشد ولی اتصال/احراز هویت برقرار نشود -> کندل خالی برمی‌گردد تا ربات
با داده‌ی جعلی ترید نزند.
"""
from __future__ import annotations

import asyncio
import decimal
import logging
import time

from analysis import simulate_candles

log = logging.getLogger("pocket")

DEFAULT_ASSETS = ["EURUSD_otc", "GBPUSD_otc", "EURGBP_otc", "USDJPY_otc", "AUDCAD_otc"]


class PocketClient:
    def __init__(self, ssid: str = "", uid: int = 0, is_demo: bool = True, assets=None):
        self.ssid = ssid or ""
        try:
            self.uid = int(uid or 0)
        except Exception:
            self.uid = 0
        self.is_demo = bool(is_demo)
        self.assets = list(assets) if assets is not None else list(DEFAULT_ASSETS)
        self.connected = False
        self._authorized = False
        self._client = None
        self.simulation = not bool(self.ssid and self.uid)
        self._balances: dict[bool, decimal.Decimal] = {}
        self._history_requested: set[tuple[str, int]] = set()

    # ---------- ابزارهای داخلی ----------
    @staticmethod
    def _asset_enum(asset):
        """نام ارز (مثل EURUSD_otc) را به enum کتابخانه تبدیل می‌کند."""
        from pocket_option.models import Asset

        if isinstance(asset, Asset):
            return asset
        # Asset[...] بر اساس نام عضو، Asset(...) بر اساس مقدار
        try:
            return Asset[str(asset)]
        except Exception:
            return Asset(str(asset))

    def _ready(self) -> bool:
        if self.simulation or not self._client:
            return False
        try:
            if self._authorized:
                return True
            is_auth = getattr(self._client, "is_authorized", None)
            return bool(is_auth() if callable(is_auth) else is_auth)
        except Exception:
            return self._authorized

    async def _handle_balance_event(self, ev) -> None:
        """هر رویداد successupdateBalance را در کش ذخیره می‌کند (دمو/واقعی جدا)."""
        try:
            is_demo = bool(getattr(ev, "is_demo", self.is_demo))
            bal = decimal.Decimal(str(getattr(ev, "balance")))
            self._balances[is_demo] = bal
            log.info("balance event: is_demo=%s balance=%s", is_demo, bal)
        except Exception:
            log.exception("balance event parse failed")

    # ---------- اتصال ----------
    async def connect(self) -> bool:
        if self.simulation:
            self.connected = True
            self._authorized = True
            log.info("Simulation mode (no SSID) — no real trades will be placed")
            return True
        try:
            from pocket_option import PocketOptionClient
            from pocket_option.constants import Regions
            from pocket_option.contrib.default_init import default_init
            from pocket_option.models import AuthorizationData

            client = PocketOptionClient(logger=True)

            sub_assets = []
            for name in self.assets:
                try:
                    sub_assets.append(self._asset_enum(name))
                except Exception:
                    log.warning("asset نامعتبر و رد شد: %s", name)

            default_init(
                client,
                authorization=AuthorizationData.model_validate({
                    "session": self.ssid,
                    "isDemo": 1 if self.is_demo else 0,
                    "uid": int(self.uid),
                    "platform": 2,
                    "isFastHistory": True,
                    "isOptimized": True,
                }),
                sub_assets=sub_assets,
                sub_period=60,
            )
            self._client = client

            # کش بالانس (قبل از اتصال ثبت می‌شود تا هیچ رویدادی جا نیفتد)
            try:
                client.on.balance_success_update(self._handle_balance_event)
            except Exception:
                log.warning("ثبت هندلر بالانس ناموفق بود", exc_info=True)

            region = Regions.DEMO if self.is_demo else getattr(Regions, "REAL", Regions.EUROPA)
            # wait_timeout بزرگ: connect باید واقعاً namespace را وصل کند
            await client.connect(region, wait_timeout=30)
            # مهم: صبر برای successauth — بدون این، هر emit خطای
            # "/ is not a connected namespace" می‌دهد
            await client.wait_for_authorization(timeout=30)
            self._authorized = True
            self.connected = True
            log.info("Connected + authorized to Pocket Option (demo=%s, region=%s)", self.is_demo, region)
            await asyncio.sleep(1)  # فرصت برای اشتراک ارزها/history اولیه
            return True
        except Exception as e:
            log.exception("Pocket Option connect/authorize failed: %s", e)
            self.connected = False
            self._authorized = False
            return False

    async def disconnect(self):
        if self._client:
            try:
                await self._client.disconnect()
            except Exception:
                pass
        self.connected = False
        self._authorized = False

    # ---------- بالانس ----------
    async def get_balance(self) -> str:
        """بالانس همین حالت (دمو یا واقعیِ این کلاینت) را برمی‌گرداند."""
        if self.simulation:
            return "شبیه‌سازی (بدون SSID)"
        if not self._client or not self._ready():
            return "خطا: اتصال/احراز هویت Pocket Option برقرار نیست"

        c = self._client
        self._balances.pop(self.is_demo, None)
        try:
            await c.emit.update_balance()
        except Exception as e:
            return f"خطا در درخواست بالانس: {e}"

        deadline = time.time() + 15
        while time.time() < deadline:
            bal = self._balances.get(self.is_demo)
            if bal is not None:
                return f"{bal} USD"
            await asyncio.sleep(0.1)

        return "نامشخص (رویداد بالانس نیامد — SSID منقضی است یا این سشن روی این سرور مجاز نیست)"

    @classmethod
    async def fetch_all_balances(cls, ssid: str, uid: int) -> dict:
        """بالانس دمو و واقعی را با دو اتصال جدا می‌خواند."""
        out: dict[str, str] = {}
        for demo, label in ((True, "demo"), (False, "real")):
            client = cls(ssid, uid, demo, assets=[])
            try:
                ok = await client.connect()
                out[label] = await client.get_balance() if ok else "خطا در اتصال/احراز هویت"
            except Exception as e:
                out[label] = f"خطا: {e}"
            finally:
                await client.disconnect()
        return out

    # ---------- کندل ----------
    async def _read_candles(self, asset_enum, timeframe: int, count: int) -> list[dict]:
        storage = getattr(self._client, "candles", None)
        if storage is None:
            return []
        # count در کتابخانه روی «آیتم خام» است، نه کندل؛ همه را می‌گیریم و خودمان برش می‌زنیم
        raw = await storage.get_candles(asset_enum, int(timeframe), count=None)
        out = []
        for c in raw or []:
            out.append({
                "open": float(c.open),
                "high": float(c.high),
                "low": float(c.low),
                "close": float(c.close),
            })
        return out[-int(count):] if count else out

    async def _request_history(self, asset_enum, timeframe: int) -> None:
        from pocket_option.models import LoadHistoryPeriodRequest

        now = int(time.time())
        anchor = (now // int(timeframe)) * int(timeframe)
        req = LoadHistoryPeriodRequest(
            asset=asset_enum,
            index=int(time.time() * 100),
            time=float(anchor),
            offset=45000,
            period=int(timeframe),
        )
        await self._client.emit.load_history_period(req)

    async def get_candles(self, asset: str, timeframe: int = 60, count: int = 60) -> list[dict]:
        if self.simulation:
            await asyncio.sleep(0.05)
            return simulate_candles(asset, count=count)
        if not self._client or not self._ready():
            log.warning("get_candles: اتصال آماده نیست — بدون داده برمی‌گردیم (ترید جعلی ممنوع)")
            return []
        try:
            asset_enum = self._asset_enum(asset)
        except Exception as e:
            log.warning("get_candles: ارز نامعتبر %s (%s)", asset, e)
            return []

        try:
            candles = await self._read_candles(asset_enum, timeframe, count)
            key = (str(asset_enum), int(timeframe))
            if len(candles) < int(count) and key not in self._history_requested:
                self._history_requested.add(key)
                try:
                    await self._request_history(asset_enum, timeframe)
                except Exception as e:
                    log.warning("load_history_period برای %s ناموفق: %s", asset, e)
                # تا آمدن پاسخ صبر می‌کنیم
                deadline = time.time() + 8
                while time.time() < deadline:
                    await asyncio.sleep(0.25)
                    candles = await self._read_candles(asset_enum, timeframe, count)
                    if len(candles) >= int(count):
                        break
            return candles
        except Exception as e:
            log.warning("get_candles failed for %s: %s", asset, e)
            return []

    # ---------- ترید ----------
    async def place_order(self, asset: str, amount: float, direction: str, duration: int) -> dict:
        """برمی‌گرداند {'ok': bool, 'win': bool, 'profit': float, 'order_id': str}"""
        if self.simulation:
            import random

            await asyncio.sleep(int(duration))  # انتظار انقضای ترید در شبیه‌سازی
            win = random.random() < 0.5
            return {"ok": True, "order_id": "SIM", "win": win,
                    "profit": round(float(amount) * 0.8, 2) if win else -float(amount)}

        if not self._client or not self._ready():
            return {"ok": False, "error": "اتصال Pocket Option آماده نیست (احراز هویت نشده)"}

        try:
            from pocket_option.models import DealAction

            asset_enum = self._asset_enum(asset)
            action = DealAction.CALL if str(direction).upper() == "CALL" else DealAction.PUT
            amt = decimal.Decimal(str(amount))
            if amt < decimal.Decimal("1"):
                return {"ok": False, "error": "حداقل مبلغ ترید در Pocket Option برابر 1 دلار است"}

            deal = await self._client.deals.open_deal(
                asset=asset_enum,
                amount=amt,
                action=action,
                time=int(duration),
                is_demo=1 if self.is_demo else 0,
                option_type=100,
            )
            result = await self._client.deals.check_deal_result(
                wait_time=int(duration) + 30,
                deal=deal,
            )
            profit = float(getattr(result, "profit", 0) or 0)
            return {
                "ok": True,
                "order_id": str(getattr(deal, "id", "")),
                "win": profit > 0,
                "profit": profit,
            }
        except Exception as e:
            log.exception("place_order failed: %s", e)
            return {"ok": False, "error": str(e)}
