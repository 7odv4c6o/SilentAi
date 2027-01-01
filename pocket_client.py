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
import json
import logging
import re
import time

from analysis import analyze, simulate_candles

log = logging.getLogger("pocket")

DEFAULT_ASSETS = ["EURUSD_otc", "GBPUSD_otc", "EURGBP_otc", "USDJPY_otc", "AUDCAD_otc"]

_fix_types_patched = False


def _patch_fix_types() -> None:
    """باگ کتابخانه: _make_data برای dict به‌جای .items() روی کلیدها پیمایش می‌کند.
    با این پچ، payload دیکشنری (auth به سبک sessionToken) می‌تواند ارسال شود."""
    global _fix_types_patched
    if _fix_types_patched:
        return
    _fix_types_patched = True
    try:
        import enum as _enum

        import pydantic as _pydantic

        from pocket_option.middlewares import FixTypesMiddleware, _HasSpecDump

        def _fixed(cls, v):
            if isinstance(v, _HasSpecDump):
                return v.__spec_dump__()
            if isinstance(v, dict):
                return {k: cls._make_data(val) for k, val in v.items()}
            if isinstance(v, (list, tuple, set)):
                return [cls._make_data(it) for it in v]
            if isinstance(v, _enum.Enum):
                return v.value
            if isinstance(v, _pydantic.BaseModel):
                return v.model_dump(mode="json", by_alias=True)
            return v

        FixTypesMiddleware._make_data = classmethod(_fixed)
    except Exception:
        pass


def parse_auth_frame(text: str) -> dict:
    """فریم auth مرورگر را پارس می‌کند. ورودی می‌تواند یکی از این‌ها باشد:
      - فریم کامل: 42["auth",{"sessionToken":"...","uid":"...","lang":"en","currentUrl":"...","isChart":1}]
      - فریم قدیمی: 42["auth",{"session":"...","isDemo":1,"uid":123,"platform":2}]
      - متن بازشده‌ی DevTools (با شماره خط و کوتیشن‌های معمولی)
      - فقط توکن تنها (۳۲ کاراکتر)
    خروجی: {session, uid, dialect: 'token'|'session'|None, lang, current_url, is_demo_hint, platform}
    """
    out = {"session": "", "uid": 0, "dialect": None, "lang": "",
           "current_url": "", "is_demo_hint": None, "platform": 2}
    if not text:
        return out
    raw = str(text).strip()

    def _from_payload(payload: dict) -> None:
        tok = payload.get("sessionToken")
        sess = payload.get("session")
        if tok:
            out["session"] = str(tok)
            out["dialect"] = "token"
        elif sess:
            out["session"] = str(sess)
            out["dialect"] = "session"
        try:
            out["uid"] = int(payload.get("uid") or 0)
        except Exception:
            out["uid"] = 0
        if payload.get("lang"):
            out["lang"] = str(payload["lang"])
        if payload.get("currentUrl"):
            out["current_url"] = str(payload["currentUrl"])
            out["is_demo_hint"] = "demo" in out["current_url"].lower()
        if payload.get("isDemo") is not None:
            try:
                out["is_demo_hint"] = bool(int(payload["isDemo"]))
            except Exception:
                pass
        try:
            out["platform"] = int(payload.get("platform") or 2)
        except Exception:
            pass

    # تلاش ۱: JSON کامل
    cand = raw[2:].strip() if raw.startswith("42") else raw
    for attempt in (cand, raw):
        try:
            parsed = json.loads(attempt)
        except Exception:
            continue
        if isinstance(parsed, list) and len(parsed) >= 2 and isinstance(parsed[1], dict):
            _from_payload(parsed[1])
            break
        if isinstance(parsed, dict):
            _from_payload(parsed)
            break
    if out["session"]:
        return out

    # تلاش ۲: regex (متن DevTools، کوتیشن تکی، خط‌های شماره‌دار و...)
    m = re.search(r'sessionToken["\']?\s*[:=]\s*["\']?([A-Za-z0-9_\-\.]{8,})', raw)
    if m:
        out["session"], out["dialect"] = m.group(1), "token"
    else:
        m = re.search(r'(?<![A-Za-z])["\']?session["\']?\s*[:=]\s*["\']?([A-Za-z0-9_\-\.]{8,})', raw)
        if m:
            out["session"], out["dialect"] = m.group(1), "session"
    m = re.search(r'["\']?uid["\']?\s*[:=]\s*["\']?(\d{3,})', raw)
    if m:
        try:
            out["uid"] = int(m.group(1))
        except Exception:
            pass
    m = re.search(r'["\']?lang["\']?\s*[:=]\s*["\']([a-z]{2})["\']', raw)
    if m:
        out["lang"] = m.group(1)
    m = re.search(r'["\']?currentUrl["\']?\s*[:=]\s*["\']([^"\']+)["\']', raw)
    if m:
        out["current_url"] = m.group(1)
        out["is_demo_hint"] = "demo" in out["current_url"].lower()
    m = re.search(r'["\']?isDemo["\']?\s*[:=]\s*(\d)', raw)
    if m:
        out["is_demo_hint"] = m.group(1) == "1"
    m = re.search(r'["\']?platform["\']?\s*[:=]\s*["\']?(\d)', raw)
    if m:
        try:
            out["platform"] = int(m.group(1))
        except Exception:
            pass
    if out["session"]:
        return out

    # تلاش ۳: توکن تنها (حالت قدیمی SSID/UID جدا)
    bare = raw.strip().strip('"').strip("'")
    if re.fullmatch(r"[A-Za-z0-9_\-\.]{16,}", bare or ""):
        out["session"], out["dialect"] = bare, "session"
    return out




def _history_pages(count: int, timeframe: int, now=None) -> list:
    """برنامه لود تاریخچه: سرور در هر بار حداکثر ~۱۵۰ کندل برمی‌گرداند؛
    برای درخواست‌های بزرگ‌تر چند صفحه با لنگر عقب‌رونده می‌فرستیم تا در ذخیره‌سازی جمع شوند."""
    tf = int(timeframe)
    anchor = (int(now if now is not None else time.time()) // tf) * tf
    if int(count) <= 150:
        return [(anchor, _history_offset(int(count), tf))]
    pages = min(4, (int(count) + 149) // 150)
    per_page = _history_offset(150, tf)
    return [(anchor - pno * 150 * tf, per_page) for pno in range(pages)]


def _history_offset(count: int, timeframe: int) -> int:
    """پنجره تاریخچه برحسب ثانیه: count کندل از این تایم‌فریم + حاشیه امن (کف ۹۰۰۰، سقف ۴۵ روز)."""
    return min(45 * 86400, max(9000, int(count) * int(timeframe) + 10 * int(timeframe)))


# ---------- Signals (کپی‌ترید از بخش Signals وب) ----------
# سرور سیگنال‌ها را به‌صورت فریم سوکت می‌فرستد؛ نام رویدادها در API غیررسمی
# مستند نیست. به همین دلیل روی همان سوکت موجود یک شنوندهٔ catch-all ثبت می‌شود
# و فقط پی‌لودهایی که واقعاً شکل سیگنال دارند (دارایی + جهت) پارسر می‌شوند.
# اگر سرور روی این اتصال فریمی نفرستد، هیچ سیگنالی ساخته نمی‌شود (دروغ ممنوع).
_SIG_ASSET_KEYS = ("asset", "symbol", "pair", "name", "asset_name", "currency")
_SIG_DIR_KEYS = ("direction", "dir", "side", "type", "signal_type", "cmd", "command", "action", "position", "trend")


def normalize_signal_asset(raw) -> str:
    """'EUR/HUF OTC' -> 'EURHUF_otc'؛ '#AAPL OTC' -> 'AAPL_otc'."""
    txt = str(raw or "").strip()
    otc = "otc" in txt.lower()
    txt = txt.replace("/", "").replace(" ", "").replace("-", "").replace("_", "").lstrip("#").upper()
    txt = re.sub(r"[^A-Z0-9]", "", txt)
    if otc:
        if txt.endswith("OTC"):
            txt = txt[:-3]
        txt = txt + "_otc"
    return txt


def _sig_num(v):
    try:
        return float(v)
    except Exception:
        return None


def _looks_like_signal(d, depth=0):
    if depth > 3 or not isinstance(d, dict):
        return False
    keys = {str(k).lower() for k in d.keys()}
    if keys & set(_SIG_ASSET_KEYS) and keys & set(_SIG_DIR_KEYS):
        return True
    return any(_looks_like_signal(v, depth + 1) for v in d.values() if isinstance(v, dict))


# فرضیهٔ نگاشت کد فید Signals به جهت (کدهای فرد رو به بالا، زوج رو به پایین):
# رایج‌ترین الگوی enum همین است (1=خرید، 2=فروش، 3=خرید قوی، 4=فروش قوی)؛
# با کالیبراسیون روند و اسکرین‌شات وب در حال تأیید است و تا تأیید، اجرا فقط روی دمو.
SIGNAL_CODE_MAP_HYPOTHESIS = {1: "CALL", 2: "PUT", 3: "CALL", 4: "PUT"}

_SIG_DEAL_KEYS = {"opentime", "closetime", "openprice", "closeprice", "percentprofit", "percentloss"}


def _plain_signal_dict(d: dict):
    _lk = {str(k).lower() for k in d.keys()}
    # دیل‌های خودمان شکل سیگنال ندارند ولی asset+command دارند؛ اگر signalId/expiredAt ندارد، سیگنال نیست.
    if len(_lk & _SIG_DEAL_KEYS) >= 3 and not (_lk & {"signalid", "expiredat", "expiry_time", "expiresat"}):
        return None
    asset_raw = None
    for k in _SIG_ASSET_KEYS:
        if d.get(k):
            asset_raw = d.get(k)
            break
    direction = None
    for k in _SIG_DIR_KEYS:
        v = d.get(k)
        if v is None:
            continue
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            if k == "command" and int(v) == 0:
                direction = "CALL"
            elif k == "command" and int(v) == 1:
                direction = "PUT"
            elif k in ("direction", "dir", "side") and int(v) == 1:
                direction = "CALL"
            elif k in ("direction", "dir", "side") and int(v) == 2:
                direction = "PUT"
            if direction:
                break
            continue
        t = str(v).lower()
        if any(w in t for w in ("buy", "call", "long", "bull")) or t in ("up", "1", "+"):
            direction = "CALL"
        elif any(w in t for w in ("sell", "put", "short", "bear")) or t in ("down", "2", "-"):
            direction = "PUT"
        if direction:
            break
    if not asset_raw or not direction:
        return None
    asset = normalize_signal_asset(asset_raw)
    if not asset:
        return None

    def pick(*keys):
        for k in keys:
            if d.get(k) is not None:
                return d.get(k)
        return None

    duration = _sig_num(pick("duration", "deal_duration", "period", "seconds", "time_period", "expiry_period", "timeframe"))
    if duration is None:
        duration = _sig_num(pick("ttl", "remaining", "time_left"))
    if duration is not None:
        if duration > 10000:      # میلی‌ثانیه
            duration = duration / 1000.0
        duration = int(duration) if 5 <= int(duration) <= 3600 else None
    expiry_ts = _sig_num(pick("expiry_time", "expiration_time", "expire_at", "expires_at", "expiredAt", "expiresAt", "expirationTime", "end_time", "valid_until", "expiration"))
    if expiry_ts is not None:
        if expiry_ts > 1e12:
            expiry_ts = expiry_ts / 1000.0
        if expiry_ts < 1e9:
            expiry_ts = None
    remaining = _sig_num(pick("remaining", "time_left", "left", "countdown", "ttl"))
    if remaining is not None and remaining > 10000:
        remaining = remaining / 1000.0
    return {
        "asset": asset,
        "asset_raw": str(asset_raw),
        "direction": direction,
        "amount": _sig_num(pick("amount", "value", "stake", "sum", "money")),
        "duration": duration,
        "expiry_ts": expiry_ts,
        "remaining": (int(remaining) if remaining is not None and 0 <= remaining <= 86400 else None),
        "signal_id": (str(pick("id", "signal_id", "signalId", "uuid", "key", "requestId")) if pick("id", "signal_id", "signalId", "uuid", "key", "requestId") is not None else None),
        "source_event": None,
    }


def parse_signal_payloads(payload) -> list:
    """از هر پی‌لود سوکت، سیگنال‌های معتبر را استخراج می‌کند (پیمایش بازگشتی، عمق ۶).

    روی خود دیکشنری، لیست‌های داخلش و تو در توی چندلایه هم می‌گردد تا
    بسته‌هایی مثل {"data": {"signals": [...]}} هم پوشش داده شوند.
    فریم‌های غیرسیگنال (کندل و...) خروجی خالی می‌دهند.
    """
    out = []
    seen_ids = set()

    def _walk(node, depth=0):
        if depth > 6:
            return
        if isinstance(node, dict):
            one = _plain_signal_dict(node)
            if one:
                marker = (one["asset"], one["direction"], one.get("signal_id"), one.get("expiry_ts"), one.get("duration"))
                if marker not in seen_ids:
                    seen_ids.add(marker)
                    out.append(one)
            for v in node.values():
                _walk(v, depth + 1)
        elif isinstance(node, (list, tuple)):
            # لیست‌های خیلی بزرگ فریم‌های نویزی‌اند؛ سیگنال واقعی کوچک است.
            if len(node) > 300:
                return
            for it in node:
                _walk(it, depth + 1)

    _walk(payload)
    return out

def _decode_json_payload(data):
    """بایت/رشتهٔ JSON سرور را به شیء پایتونی برمی‌گرداند؛ ناموفق = None."""
    if isinstance(data, (bytes, bytearray)):
        try:
            return json.loads(bytes(data).decode("utf-8", "ignore"))
        except Exception:
            return None
    if isinstance(data, str):
        t = data.strip()
        if t[:1] in ("{", "["):
            try:
                return json.loads(t)
            except Exception:
                return None
        return None
    return data


def parse_signal_feed(payload) -> list:
    """فید واقعی Signals سرور (signals/load و signals/update) را پارس می‌کند.

    قالب واقعی مشاهده‌شده روی سیم:
        {"signals": [["#PFE_otc", [[5, 4]], 24.9807], ["EURGBP_otc", [[3, 2]], 0.84381], ...]}
    یعنی هر ردیف = [نام دارایی، [[دقایق تایم‌فریم, کد سیگنال]...]، قیمت فعلی].
    کد ۰ یعنی «بدون سیگنال» در آن تایم‌فریم؛ معنی جهت کدهای ۱..۴ هنوز با
    اسکرین‌شات پنل وب تأیید نشده، پس این تابع فقط کد خام را برمی‌گرداند و جهت حدس نمی‌زند.
    """
    rows = []
    if isinstance(payload, dict):
        items = payload.get("signals")
        if items is None:
            items = payload.get("signal")
    elif isinstance(payload, (list, tuple)):
        items = payload
    else:
        items = None
    if not isinstance(items, (list, tuple)):
        return rows
    for it in items:
        if not isinstance(it, (list, tuple)) or len(it) < 2:
            continue
        asset_raw = it[0]
        pairs = it[1]
        if not isinstance(asset_raw, str) or not asset_raw.strip():
            continue
        if not isinstance(pairs, (list, tuple)):
            continue
        price = _sig_num(it[2]) if len(it) > 2 else None
        asset = normalize_signal_asset(asset_raw)
        if not asset:
            continue
        for pr in pairs:
            if not isinstance(pr, (list, tuple)) or len(pr) < 2:
                continue
            try:
                tf_min = int(float(pr[0]))
                code = int(float(pr[1]))
            except Exception:
                continue
            if tf_min <= 0:
                continue
            rows.append({"asset_raw": asset_raw, "asset": asset, "tf_min": tf_min,
                         "code": code, "price": price})
    return rows


_SENSITIVE_KEYS = {"session", "sessiontoken", "ssid", "token", "password", "cookie", "authorization"}


def _scrub_sample(node, depth=0):
    if depth > 2:
        return "..."
    if isinstance(node, dict):
        out = {}
        for k, v in list(node.items())[:14]:
            out[str(k)] = "***" if str(k).lower() in _SENSITIVE_KEYS else _scrub_sample(v, depth + 1)
        return out
    if isinstance(node, (list, tuple)):
        return [_scrub_sample(v, depth + 1) for v in list(node)[:4]]
    if isinstance(node, str) and len(node) > 120:
        return node[:120] + "..."
    return node


def _frame_descriptor(event_name: str, data) -> str:
    """شرح کوتاه و بی‌حساسیت یک فریم برای نمایش در پنل (نام رویداد + شکل پی‌لود)."""
    try:
        sample = json.dumps(_scrub_sample(data), ensure_ascii=False, default=str)
    except Exception:
        sample = repr(data)[:220]
    return f"{event_name or '?'}: {sample[:220]}"


class PocketClient:
    def __init__(self, ssid: str = "", uid: int = 0, is_demo: bool = True, assets=None,
                 dialect: str = "session", lang: str = "en", auth_url: str = "",
                 region_url: str = ""):
        self.ssid = ssid or ""
        d = str(dialect or "session").lower()
        # دو سبک auth: 'token' = فریم فعلی p.finance با sessionToken (پاسخ auth/success)
        #               'session' = فریم قدیمی pocketoption.com با session (پاسخ successauth)
        self.dialect = "token" if d in ("token", "sessiontoken", "session_token", "pf", "p.finance") else "session"
        self.lang = (lang or "en") if isinstance(lang, str) else "en"
        self.auth_url = auth_url or ""
        self.region_url = region_url or ""  # سرور واقعیِ شناخته‌شده (کش)؛ خالی = پروب خودکار
        self.connected_region = ""
        try:
            self.uid = int(uid or 0)
        except Exception:
            self.uid = 0
        self.is_demo = bool(is_demo)
        # assets=None یعنی «اسکن خودکار همه ارزها»؛ لیست خالی یعنی بدون اشتراک اولیه
        self.assets = list(assets) if assets is not None else None
        self.connected = False
        self._authorized = False
        self._client = None
        self.simulation = not bool(self.ssid and self.uid)
        self._balances: dict[bool, decimal.Decimal] = {}
        self._balance_times: dict[bool, float] = {}
        self._history_requested: dict[tuple[str, int], float] = {}
        self._subscribed: set[tuple[str, int]] = set()
        self._catalog_cache: list[dict] = []
        self._catalog_time: float = 0
        self._disconnected = False
        self._ping_task = None
        self.recent_signals: list[dict] = []
        self.signal_frames_seen = 0
        self.frame_event_counts: dict[str, int] = {}
        self.recent_frame_descs: list[str] = []
        self.signals_parsed_count = 0
        self.signals_subscribed = False
        self.signal_feed_state: dict = {}
        self.signal_transitions: list[dict] = []
        self._transition_queue: list[dict] = []
        self.signals_feed_frames = 0

    def _install_signal_listener(self, client) -> None:
        """شنوندهٔ سیگنال را دور هندلر اصلی کتابخانه می‌پیچد (بدون جایگزینی کور).

        ⚠️ در python-socketio فراخوانی دومِ sio.on("*", ...) مقدار handlers['/']['*']
        را overwrite می‌کند؛ اگر مستقیم هندلر خودمان را ثبت کنیم،
        handle_new_event کتابخانه (مسیر auth/کندل/بالانس) دیگر صدا زده نمی‌شود
        و اتصال دمو و واقعی هر دو می‌میرند. پس هندلر اصلی را wrap و delegate می‌کنیم.
        """
        _orig = client.handle_new_event
        _skip_parse_events = {"updateStream", "updateAssets", "chafor", "updateCloseValue",
                              "loadHistoryPeriod", "loadHistory", "updateOpenedDeals", "updateClosedDeals"}

        async def _wrapped(event_name=None, *args):
            _data = args[0] if args else None
            self.signal_frames_seen += 1
            _ev = str(event_name or "")
            try:
                if len(self.frame_event_counts) < 80 or _ev in self.frame_event_counts:
                    self.frame_event_counts[_ev] = self.frame_event_counts.get(_ev, 0) + 1
                _desc = _frame_descriptor(_ev, _data)
                if _desc:
                    _sig_key = _desc.split(": ", 1)[0]
                    self.recent_frame_descs = [d for d in self.recent_frame_descs if d.split(": ", 1)[0] != _sig_key]
                    self.recent_frame_descs.append(_desc)
                    if len(self.recent_frame_descs) > 10:
                        del self.recent_frame_descs[:-10]
            except Exception:
                pass
            try:
                if _ev.lower().startswith("signals/"):
                    _decoded = _decode_json_payload(_data)
                    if _decoded is not None:
                        self._register_signal_feed(_decoded, _ev)
    # fallthrough به پارس عمومی (دیکشنری‌های سیگنال هم پوشش داده شوند)
                _is_signal_ev = "signal" in _ev.lower()
                if _ev not in _skip_parse_events or _is_signal_ev:
                    _pl = _data
                    if isinstance(_data, (bytes, bytearray)):
                        _raw = bytes(_data)
                        if len(_raw) < 50000 and (b"ignal" in _raw or b'"asset"' in _raw or b'"symbol"' in _raw or b'"action"' in _raw):
                            _pl = json.loads(_raw.decode("utf-8", "ignore"))
                        else:
                            _pl = None
                    elif isinstance(_data, str):
                        _t = _data.strip()
                        # سرور گاهی JSON را رشته‌ای می‌فرستد؛ میدلویر کتابخانه قبل از هندلر اصلی بازش می‌کند.
                        _pl = json.loads(_t) if (_t[:1] in ("{", "[") and len(_t) < 50000) else None
                    if _pl is not None:
                        for _sig in parse_signal_payloads(_pl):
                            _sig["_received_ts"] = time.time()
                            _sig["source_event"] = _ev
                            self.recent_signals.append(_sig)
                            self.signals_parsed_count += 1
                        if len(self.recent_signals) > 200:
                            del self.recent_signals[:-200]
            except Exception:
                pass
            return await _orig(event_name, _data)

        client.sio.on("*", handler=_wrapped)

    async def subscribe_signals(self) -> bool:
        """اشتراک فید Signals: همان رویدادی که صفحهٔ وب موقع بازکردن بخش Signals می‌فرستد.

        بدون این emit سرور هیچ فریم سیگنالی روی این سوکت نمی‌فرستد —
        به همین دلیل نسخهٔ قبلی از ده‌ها فریم سوکت، صفر سیگنال می‌دید.
        """
        if self.simulation or not self._client:
            return False
        try:
            await self._client.send("signals/subscribe")
            self.signals_subscribed = True
            log.info("signals/subscribe sent")
            return True
        except Exception:
            log.warning("signals/subscribe failed", exc_info=True)
            self.signals_subscribed = False
            return False

    async def unsubscribe_signals(self) -> None:
        if self._client and self.signals_subscribed:
            try:
                await self._client.send("signals/unsubscribe")
            except Exception:
                pass
        self.signals_subscribed = False

    def _register_signal_feed(self, payload, event_name) -> None:
        """ردیف‌های فید Signals را در state نگه می‌دارد و تغییر کدها را ثبت می‌کند.

        signals/load فقط state اولیه است (سن سیگنال‌هایش نامعلوم است، پس
        transitionهایش initial=True می‌خورند و وارد صف کپی نمی‌شوند).
        signals/update تغییر زنده است و صف کپی از آن تغذیه می‌شود.
        """
        rows = parse_signal_feed(payload)
        if not rows:
            return
        self.signals_feed_frames += 1
        _initial = str(event_name or "").lower().endswith("/load")
        _now = time.time()
        for r in rows:
            _key = (r["asset"], r["tf_min"])
            _prev = self.signal_feed_state.get(_key)
            self.signal_feed_state[_key] = r["code"]
            if _prev != r["code"]:
                _tr = {"ts": _now, "asset": r["asset"], "asset_raw": r["asset_raw"],
                       "tf_min": r["tf_min"], "code": r["code"], "prev_code": _prev,
                       "price": r["price"], "event": str(event_name or ""), "initial": _initial}
                self.signal_transitions.append(_tr)
                if len(self.signal_transitions) > 60:
                    del self.signal_transitions[:-60]
                self._transition_queue.append(_tr)
                if len(self._transition_queue) > 200:
                    del self._transition_queue[:-200]

    def pop_signal_transitions(self) -> list[dict]:
        """تغییرکدهای ثبت‌شده از آخرین خواندن (صف حلقهٔ کپی)."""
        out = list(self._transition_queue)
        self._transition_queue.clear()
        return out

    def pop_signals(self) -> list[dict]:
        """سیگنال‌های دریافت‌شده از فید وب را برمی‌گرداند و بافر را خالی می‌کند."""
        out = list(self.recent_signals)
        self.recent_signals.clear()
        return out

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
            self._balance_times[is_demo] = time.time()
            # رسیدن بالانس یعنی سرور ما را احراز‌شده می‌داند (اثبات جایگزین auth)
            self._authorized = True
            try:
                if self._client:
                    self._client.authorized_event.set()
            except Exception:
                pass
            log.info("balance event: is_demo=%s balance=%s", is_demo, bal)
        except Exception:
            log.exception("balance event parse failed")

    # ---------- اتصال ----------
    async def _ping_loop(self):
        """Heartbeat مثل default_init (emit.ps هر ۵۰ ثانیه) برای مسیر sessionToken."""
        try:
            while self.connected and self._client and not self._disconnected:
                await self._client.emit.ps()
                await asyncio.sleep(50)
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    async def _connect_once(self, region, timeout: float = 15, quiet: bool = False) -> bool:
        self._disconnected = False
        self._authorized = False
        try:
            _patch_fix_types()
            from pocket_option import PocketOptionClient
            from pocket_option.constants import Regions
            from pocket_option.models import AuthorizationData

            client = PocketOptionClient(logger=True)
            self._client = client

            # هندلرهای خام تأیید auth برای هر دو سبک — قبل از connect ثبت می‌شوند.
            # سبک فعلی p.finance: پاسخ "auth/success" | سبک قدیمی: "successauth"
            async def _auth_ok(ev=None):
                self._authorized = True
                try:
                    client.authorized_event.set()
                except Exception:
                    pass
                log.info("auth success event received (dialect=%s)", self.dialect)

            async def _auth_fail(ev=None):
                log.warning("auth FAIL event from server (dialect=%s): %r", self.dialect, str(ev)[:120])

            async def _on_disc(ev=None):
                self._disconnected = True

            client.add_on("auth/success", _auth_ok)
            client.add_on("successauth", _auth_ok)
            client.add_on("auth/fail", _auth_fail)
            try:
                client.add_on("disconnect", _on_disc)
            except Exception:
                pass

            # کش بالانس (قبل از اتصال ثبت می‌شود تا هیچ رویدادی جا نیفتد)
            try:
                client.on.balance_success_update(self._handle_balance_event)
            except Exception:
                log.warning("ثبت هندلر بالانس ناموفق بود", exc_info=True)

            # شنوندهٔ Signals به‌صورت wrapper دور هندلر کتابخانه (نه جایگزینی آن)
            try:
                self._install_signal_listener(client)
            except Exception:
                log.warning("ثبت شنوندهٔ سیگنال ناموفق بود", exc_info=True)

            sub_assets = []
            for name in (self.assets or []):
                try:
                    sub_assets.append(self._asset_enum(name))
                except Exception:
                    log.warning("asset نامعتبر و رد شد: %s", name)

            if self.dialect == "token":
                # سبک فعلی p.finance: payload با sessionToken + currentUrl + isChart
                from pocket_option.contrib.assets import MemoryAssetsStorage
                from pocket_option.contrib.candles import MemoryCandleStorage
                from pocket_option.contrib.deals import MemoryDealsStorage

                MemoryCandleStorage(client)
                MemoryDealsStorage(client)
                MemoryAssetsStorage(client)

                payload = {
                    "sessionToken": self.ssid,
                    "uid": str(int(self.uid)),
                    "lang": self.lang or "en",
                    "currentUrl": self.auth_url or (
                        "cabinet/demo-quick-high-low" if self.is_demo
                        else "cabinet/quick-high-low"),
                    "isChart": 1,
                }

                async def _send_auth(ev=None):
                    await client.send("auth", payload)

                client.add_on("connect", _send_auth)
            else:
                from pocket_option.contrib.default_init import default_init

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

            await client.connect(region, wait_timeout=timeout)

            # صبر برای تأیید؛ اگر سرور وسط کار بست، سریع fail می‌شویم
            deadline = time.time() + timeout
            while time.time() < deadline:
                if self._authorized or self._ready():
                    break
                if self._disconnected:
                    break
                await asyncio.sleep(0.2)
            if not (self._authorized or self._ready()):
                raise TimeoutError("authorization_timeout")

            self._authorized = True
            self.connected = True
            for _a in sub_assets:
                self._subscribed.add((str(getattr(_a, "value", _a)), 60))
            if self.dialect == "token":
                from pocket_option.models import ChangeAssetRequest

                for _a in sub_assets:
                    try:
                        await client.emit.subscribe_to_asset(_a)
                        await client.emit.change_asset(
                            ChangeAssetRequest(asset=_a, period=60))
                    except Exception:
                        pass
                self._ping_task = asyncio.create_task(self._ping_loop())
            self.connected_region = str(region)
            log.info("Connected + authorized to Pocket Option (demo=%s, region=%s, dialect=%s)",
                     self.is_demo, region, self.dialect)
            await asyncio.sleep(1)  # فرصت برای اشتراک ارزها/history اولیه
            return True
        except Exception as e:
            if quiet:
                log.debug("probe region=%s failed: %s", region, e)
            elif "authorization_timeout" in str(e) or isinstance(e, TimeoutError):
                log.warning(
                    "Pocket Option authorization timeout — توکن کهنه/ردشده است "
                    "(dialect=%s, طول=%s, سرور قطع کرد=%s)",
                    self.dialect, len(self.ssid), self._disconnected)
            else:
                log.exception("Pocket Option connect/authorize failed: %s", e)
            try:
                if self._client:
                    await self._client.disconnect()
            except Exception:
                pass
            self._client = None
            self.connected = False
            self._authorized = False
            return False

    async def connect(self, timeout: float = 15) -> bool:
        """اتصال با پروب سرور: دمو روی DEMO (بعد DEMO_2)، واقعی روی منطقه کش‌شده و
        بعد بقیه مناطق. timeout بودجه کل تلاش‌هاست."""
        if self.simulation:
            self.connected = True
            self._authorized = True
            log.info("Simulation mode (no SSID) — no real trades will be placed")
            return True
        from pocket_option.constants import Regions

        if self.is_demo:
            candidates = [Regions.DEMO, Regions.DEMO_2]
        else:
            candidates = []
            if self.region_url:
                candidates.append(self.region_url)
            for r in (Regions.EUROPA, Regions.FRANCE_1, Regions.ASIA, Regions.SEYCHELLES,
                      Regions.UNITED_STATES_NORTH, Regions.UNITED_STATES_SOUTH):
                if str(r) not in [str(c) for c in candidates]:
                    candidates.append(r)
        deadline = time.time() + timeout
        for idx, region in enumerate(candidates):
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            attempt_timeout = timeout if len(candidates) == 1 else max(3.0, min(6.0, remaining))
            if await self._connect_once(region, attempt_timeout, quiet=idx < len(candidates) - 1):
                return True
        log.warning("Pocket Option: هیچ سروری احراز هویت را قبول نکرد (demo=%s, dialect=%s, طول توکن=%s)",
                    self.is_demo, self.dialect, len(self.ssid))
        self.connected = False
        self._authorized = False
        return False

    async def disconnect(self):
        if self._ping_task:
            self._ping_task.cancel()
            self._ping_task = None
        if self._client:
            try:
                await self.unsubscribe_signals()
            except Exception:
                pass
            try:
                await self._client.disconnect()
            except Exception:
                pass
        self.connected = False
        self._authorized = False

    # ---------- بالانس ----------
    async def get_balance(self, timeout: float = 8) -> str:
        """بالانس همین حالت (دمو یا واقعیِ این کلاینت) را برمی‌گرداند."""
        if self.simulation:
            return "شبیه‌سازی (بدون SSID)"
        if not self._client or not self._ready():
            return "خطا: اتصال/احراز هویت Pocket Option برقرار نیست"

        c = self._client
        cached = self._balances.get(self.is_demo)
        if cached is not None and time.time() - self._balance_times.get(self.is_demo, 0) < 60:
            return f"{cached} USD"
        self._balances.pop(self.is_demo, None)
        self._balance_times.pop(self.is_demo, None)
        try:
            await c.emit.update_balance()
        except Exception as e:
            return f"خطا در درخواست بالانس: {e}"

        deadline = time.time() + timeout
        while time.time() < deadline:
            bal = self._balances.get(self.is_demo)
            if bal is not None:
                return f"{bal} USD"
            await asyncio.sleep(0.1)

        return "نامشخص (رویداد بالانس نیامد — SSID منقضی است یا این سشن روی این سرور مجاز نیست)"

    @classmethod
    async def fetch_all_balances(cls, uid: int, demo_creds: dict | None = None,
                                 real_creds: dict | None = None, timeout: float = 12,
                                 real_timeout: float = 25) -> dict:
        """بالانس دمو و واقعی — هرکدام با فریم/توکن خودش، ترتیبی (نه همزمان).
        creds: {'ssid','dialect','lang','auth_url','region_url'}؛ خالی یعنی وارد نشده.
        خروجی علاوه بر demo/real کلید '_real_region' (سرور واقعی پیدا‌شده) دارد."""
        out: dict[str, str] = {}

        async def fetch_one(creds, demo, ctimeout):
            creds = creds or {}
            ssid = creds.get("ssid") or ""
            if not ssid:
                return (f"وارد نشده — فریم {'دمو' if demo else 'واقعی'} را در ربات بفرست", "")
            client = cls(ssid, uid, demo, assets=[],
                         dialect=creds.get("dialect") or "session",
                         lang=creds.get("lang") or "en",
                         auth_url=creds.get("auth_url") or "",
                         region_url=creds.get("region_url") or "")
            try:
                ok = await client.connect(timeout=ctimeout)
                if not ok:
                    return ("خطا در اتصال/احراز هویت", "")
                return (await client.get_balance(timeout=8), client.connected_region)
            except Exception as e:
                return (f"خطا: {e}", "")
            finally:
                await client.disconnect()

        demo_bal, _ = await fetch_one(demo_creds, True, timeout)
        out["demo"] = demo_bal
        await asyncio.sleep(1)
        real_bal, real_region = await fetch_one(real_creds, False, real_timeout)
        out["real"] = real_bal
        out["_real_region"] = real_region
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
            _ts = getattr(c, "timestamp", None)
            try:
                _t = int(_ts.timestamp()) if _ts is not None else None
            except Exception:
                _t = None
            out.append({
                "open": float(c.open),
                "high": float(c.high),
                "low": float(c.low),
                "close": float(c.close),
                "time": _t,
            })
        return out[-int(count):] if count else out

    async def _request_history(self, asset_enum, timeframe: int, count: int = 60) -> None:
        from pocket_option.models import LoadHistoryPeriodRequest

        # offset پنجره زمانی (ثانیه) است؛ سرور ~۱۵۰ کندل در هر لود می‌دهد، پس چند صفحه می‌فرستیم
        for pno, (anchor_p, offset_p) in enumerate(_history_pages(int(count), int(timeframe))):
            req = LoadHistoryPeriodRequest(
                asset=asset_enum,
                index=int(time.time() * 100) + pno,
                time=float(anchor_p),
                offset=offset_p,
                period=int(timeframe),
            )
            await self._client.emit.load_history_period(req)

    async def _ensure_subscribed(self, asset_enum, timeframe: int) -> None:
        key = (str(getattr(asset_enum, "value", asset_enum)), int(timeframe))
        if key in self._subscribed or not self._client or not self._ready():
            return
        try:
            from pocket_option.models import ChangeAssetRequest

            await self._client.emit.subscribe_to_asset(asset_enum)
            await self._client.emit.change_asset(
                ChangeAssetRequest(asset=asset_enum, period=int(timeframe)))
            self._subscribed.add(key)
        except Exception as e:
            log.warning("اشتراک ارز %s ناموفق: %s", asset_enum, e)

    async def get_asset_catalog(self, timeout: float = 6) -> list[dict]:
        """کاتالوگ ارزها از صرافی: نام، payout، فعال بودن (از client.assets)."""
        if self._catalog_cache and time.time() - self._catalog_time < 1800:
            return list(self._catalog_cache)
        if self.simulation or not self._client or not self._ready():
            return []
        storage = getattr(self._client, "assets", None)
        if storage is None or not hasattr(storage, "get_assets"):
            return []
        deadline = time.time() + timeout
        while True:
            try:
                items = await storage.get_assets()
            except Exception:
                items = []
            if items:
                out = []
                for it in items:
                    try:
                        out.append({
                            "asset": str(getattr(it.asset, "value", it.asset)),
                            "payout": int(getattr(it, "payout", 0) or 0),
                            "active": bool(getattr(it, "active", False)),
                            "is_otc": bool(getattr(it, "is_otc", False)),
                        })
                    except Exception:
                        continue
                if out:
                    self._catalog_cache = out
                    self._catalog_time = time.time()
                return out
            if time.time() >= deadline:
                return []
            await asyncio.sleep(0.25)

    async def get_scan_universe(self, min_payout: int = 0) -> tuple[list[str], dict]:
        """ارزهای فعال با payout حداقل min_payout (مثلاً ۹۰ یعنی فقط +90% و بالاتر)،
        مرتب‌شده بر اساس payout نزولی + نگاشت payout.
        اگر هیچ ارزی به آن حد نرسد، ۲۰ ارز برتر payout برمی‌گردد تا ربات بیکار نماند."""
        if self.simulation:
            return list(DEFAULT_ASSETS), {}
        catalog = await self.get_asset_catalog()
        payout_map = {c["asset"]: c["payout"] for c in catalog}
        active_sorted = sorted(
            (c for c in catalog if c["active"]), key=lambda x: x["payout"], reverse=True)
        if active_sorted:
            if min_payout and int(min_payout) > 0:
                filtered = [c["asset"] for c in active_sorted if c["payout"] >= int(min_payout)]
                if filtered:
                    return filtered, payout_map
                log.warning("هیچ ارزی payout>=%s نداشت — ۲۰ ارز برتر payout استفاده می‌شود", min_payout)
                return [c["asset"] for c in active_sorted[:20]], payout_map
            return [c["asset"] for c in active_sorted], payout_map
        try:
            from pocket_option.models import Asset

            return [a.value for a in Asset], payout_map
        except Exception:
            return list(DEFAULT_ASSETS), payout_map

    async def scan_assets(self, assets=None, timeframe: int = 60, count: int = 60,
                          min_confidence: int = 62, concurrency: int = 6,
                          min_payout: int = 0) -> list[dict]:
        """اسکن خودکار ارزها و رتبه‌بندی بر اساس اطمینان، بعد payout.
        با min_payout فقط ارزهای با درصد سود حداقل آن بررسی می‌شوند."""
        if assets is None:
            universe, payout_map = await self.get_scan_universe(min_payout=min_payout)
        else:
            universe, payout_map = list(assets), {}
        sem = asyncio.Semaphore(max(1, int(concurrency)))

        async def one(asset: str) -> dict:
            async with sem:
                candles = await self.get_candles(asset, timeframe, count)
                base = {"asset": asset, "payout": payout_map.get(asset, 0),
                        "candles": len(candles), "signal": None, "confidence": 0, "reasons": []}
                if len(candles) < 30:
                    return base
                return {**base, **analyze(candles, min_confidence=min_confidence)}

        results = await asyncio.gather(*(one(a) for a in universe))
        results.sort(key=lambda r: (r.get("confidence", 0), r.get("payout", 0)), reverse=True)
        return results

    async def get_candles(self, asset: str, timeframe: int = 60, count: int = 60,
                          min_count: int | None = None, wait_seconds: float = 8) -> list[dict]:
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
            await self._ensure_subscribed(asset_enum, timeframe)
            candles = await self._read_candles(asset_enum, timeframe, count)
            key = (str(asset_enum), int(timeframe))
            need = int(min_count) if min_count is not None else int(count)
            _last_req = float(self._history_requested.get(key, 0) or 0)
            if len(candles) < need and time.time() - _last_req > 45:
                self._history_requested[key] = time.time()
                try:
                    await self._request_history(asset_enum, timeframe, count)
                except Exception as e:
                    log.warning("load_history_period برای %s ناموفق: %s", asset, e)
                # تا آمدن پاسخ صبر می‌کنیم
                deadline = time.time() + max(0.5, float(wait_seconds))
                while time.time() < deadline:
                    await asyncio.sleep(0.25)
                    candles = await self._read_candles(asset_enum, timeframe, count)
                    if len(candles) >= need:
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
