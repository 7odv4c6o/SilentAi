"""
ربات تلگرام ترید Pocket Option — دمو پیش‌فرض، سوییچ به واقعی با تأیید دو مرحله‌ای
اجرا:  python bot.py
توکن را در فایل .env بگذارید (هرگز در کد هاردکد نکنید).
"""
from __future__ import annotations
import asyncio
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import NetworkError, TimedOut
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler,
                          ContextTypes, ConversationHandler, MessageHandler, filters)

import ai_client as aiclient
import silent_sniper as sniper
import json

from strategies.smart_candle_pressure.config import (SmartCandleConfig, EXPIRY_CYCLE,
    MIN_SCORE_CYCLE, MIN_PRESSURE_CYCLE, MIN_DIFF_CYCLE, MIN_PAYOUT_CYCLE)
from strategies.smart_candle_pressure.strategy import SmartCandlePressure
from strategies.smart_candle_pressure.risk_manager import SmartRiskManager
from strategies.smart_candle_pressure.tick_recorder import TickRecorder
from strategies.smart_candle_pressure.trade_logger import DecisionLogger, format_smart_signal
from strategies.smart_candle_pressure.prediction_model import SampleRecorder
from strategies.smart_candle_pressure.backtester import TickBacktester
from strategies.smart_candle_pressure.entry_engine import STATE_FA
from strategies.smart_candle_pressure.multi_horizon import MultiHorizonPredictor
from strategies.smart_candle_pressure.tick_recorder import load_ticks
from strategies.smart_candle_pressure.self_learning import (SelfLearningStore, build_trade_record, build_opportunity_record)
import storage
from analysis import analyze
from pocket_client import PocketClient, parse_auth_frame, SIGNAL_CODE_MAP_HYPOTHESIS

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("bot")
BOT_BUILD = "2027-01-01-signalfix3"

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
tasks: dict[int, asyncio.Task] = {}
sniper_tasks: dict[int, asyncio.Task] = {}
sniper_last: dict[int, dict] = {}
ai_tasks: dict[int, asyncio.Task] = {}
smart_tasks: dict[int, asyncio.Task] = {}
smart_last: dict[int, dict] = {}
copy_tasks: dict[int, asyncio.Task] = {}
copy_last: dict[int, dict] = {}
_sniper_quiet_stop: set[int] = set()
_backtest_running: set[int] = set()
TEHRAN_TZ = timezone(timedelta(hours=3, minutes=30))


def _creds_for(u: dict, demo: bool) -> dict:
    """اعتبارنامه (توکن/سبک/زبان/آدرس) اسلات دمو یا واقعی کاربر."""
    p = "demo" if demo else "real"
    return {"ssid": u.get(f"{p}_ssid") or "", "dialect": u.get(f"{p}_dialect") or "session",
            "lang": u.get(f"{p}_lang") or "en", "auth_url": u.get(f"{p}_url") or "",
            "region_url": (u.get("real_region") or "") if not demo else ""}


def _make_client(u: dict, assets=None) -> PocketClient:
    demo = bool(u["is_demo"]) if u.get("is_demo") is not None else True
    c = _creds_for(u, demo)
    return PocketClient(c["ssid"], u.get("uid", 0) or 0, demo, assets=assets,
                        dialect=c["dialect"], lang=c["lang"], auth_url=c["auth_url"],
                        region_url=c["region_url"])


def _maybe_save_region(chat_id: int, u: dict, client) -> None:
    """سرور واقعی پیدا‌شده را ذخیره می‌کند تا دفعات بعد سریع وصل شود."""
    try:
        reg = getattr(client, "connected_region", "") or ""
        if reg and not client.is_demo and reg != (u.get("real_region") or ""):
            storage.update_user(chat_id, real_region=reg)
    except Exception:
        pass


def _save_parsed_account(chat_id: int, parsed: dict, default_demo: bool = True) -> bool:
    """فریم را در اسلات دمو یا واقعی ذخیره می‌کند؛ برمی‌گرداند اسلات دمو بود؟"""
    hint = parsed.get("is_demo_hint")
    demo = bool(hint) if hint is not None else bool(default_demo)
    p = "demo" if demo else "real"
    storage.update_user(chat_id, uid=int(parsed["uid"]),
                        **{f"{p}_ssid": parsed["session"],
                           f"{p}_dialect": parsed.get("dialect") or "session",
                           f"{p}_lang": parsed.get("lang") or "en",
                           f"{p}_url": parsed.get("current_url") or ""})
    return demo


def _mask_token(t: str) -> str:
    t = t or ""
    if len(t) <= 8:
        return "•••" if t else "-"
    return f"{t[:4]}•••{t[-4:]}"


def _slots_text(u: dict) -> str:
    lines = []
    for demo, label in ((True, "🟢 دمو"), (False, "🔴 واقعی")):
        c = _creds_for(u, demo)
        if c["ssid"]:
            lines.append(f"{label}: ✅ {_mask_token(c['ssid'])} | طول {len(c['ssid'])} | {c['dialect']} | UID {u.get('uid', 0)}")
        else:
            lines.append(f"{label}: ❌ ثبت نشده")
    if u.get("real_region"):
        lines.append(f"📡 سرور واقعی شناخته‌شده: {u['real_region']}")
    return "\n".join(lines)


def _saved_reply(parsed: dict, demo: bool, chat_id: int | None = None) -> str:
    dlabel = "جدید (sessionToken)" if parsed.get("dialect") == "token" else "قدیمی (session)"
    slot = "دمو" if demo else "واقعی"
    txt = (f"✅ اکانت {slot} ذخیره شد!\n"
           f"UID: {parsed['uid']} | نوع اتصال: {dlabel} | طول توکن: {len(parsed['session'])}\n")
    if chat_id:
        txt += "📋 وضعیت ثبت توکن‌ها (ماسک‌شده):\n" + _slots_text(storage.get_user(chat_id)) + "\n"
    txt += ("حالا دکمه «💰 بالانس» را بزن تا اتصال تست شود.\n"
            "⚠️ اگر پیامت حاوی توکن بود، پاکش کن — توکن را با کسی به اشتراک نگذار.")
    return txt


# ---------- منو ----------
def main_menu(user: dict) -> InlineKeyboardMarkup:
    mode = "🟢 دمو" if user["is_demo"] else "🔴 واقعی"
    _cid = user.get("chat_id")
    _running = bool(_cid and ((_cid in tasks and not tasks[_cid].done()) or
                              (_cid in sniper_tasks and not sniper_tasks[_cid].done()) or
                              (_cid in ai_tasks and not ai_tasks[_cid].done()) or (_cid in smart_tasks and not smart_tasks[_cid].done()) or (_cid in copy_tasks and not copy_tasks[_cid].done())) or user.get("auto_trade"))
    if _running:
        auto = "⏸ توقف ترید خودکار"
    elif (user.get("trade_mode") or "setup") == "ai":
        auto = "▶️ شروع ترید خودکار (🤖 هوش مصنوعی)"
    else:
        auto = "▶️ شروع ترید خودکار (🎯 ستاپ Sniper)"
    kb = [
        [InlineKeyboardButton(auto, callback_data="toggle_auto")],
        [InlineKeyboardButton(f"⏰ تایم شناور سرِ کندل: {'✅ روشن' if int(user.get('timed_entry', 1) or 0) else '❌ خاموش'} ↻", callback_data="timed_toggle")],
        [InlineKeyboardButton("📡 تحلیل زنده", callback_data="live_screen")],
        [InlineKeyboardButton(f"🔄 اکانت فعلی: {mode} — تغییر", callback_data="switch_mode")],
        [InlineKeyboardButton("📊 آمار (سود/ضرر/وین‌ریت)", callback_data="stats"),
         InlineKeyboardButton("📈 آمار به تفکیک ارز", callback_data="stats_asset")],
        [InlineKeyboardButton("📜 آخرین تریدها", callback_data="history"),
         InlineKeyboardButton("💰 بالانس", callback_data="balance")],
        [InlineKeyboardButton("🔍 اسکن ارزهای payout بالا", callback_data="scan_now"),
         InlineKeyboardButton("➕ اضافه کردن اکانت (SSID)", callback_data="add_account")],
        [InlineKeyboardButton("🎯 Silent Sniper V1", callback_data="sniper_panel")],
        [InlineKeyboardButton("🤖 هوش مصنوعی — تحلیل سیگنال (AI)", callback_data="ai_panel")],
        [InlineKeyboardButton("🔥 Smart Candle Pressure", callback_data="smart_panel")],
        [InlineKeyboardButton("⚙️ تنظیمات", callback_data="settings")],
    ]
    return InlineKeyboardMarkup(kb)


async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u = storage.get_user(update.effective_chat.id)
    mode = "دمو" if u["is_demo"] else "واقعی"
    await update.message.reply_text(
        "👋 سلام! ربات ترید Pocket Option آماده است.\n\n"
        f"حالت فعلی: «{mode}» (پیش‌فرض همیشه دمو است)\n"
        f"مبلغ هر ترید: {u['amount']}$ | مدت: {u['duration']} ثانیه\n"
        f"حالت انتخاب ارز: خودکار — فقط payout بالا (پیش‌فرض ≥۹۰٪، قابل تغییر در ⚙️ تنظیمات)\n\n"
        "⚠️ اول حتماً در دمو تست کن. هیچ رباتی سود تضمینی ندارد.\n"
        "برای اتصال، از دکمه «اضافه کردن اکانت» فریم auth دمو و واقعی را بفرست (جدا ذخیره می‌شوند).\n"
        "🎯 موتور جدید Silent Sniper V1 (تحلیل خودکار M1/M5/M15) هم در منوی اصلی اضافه شده است.",
        reply_markup=main_menu(u))


async def menu(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u = storage.get_user(update.effective_chat.id)
    await update.message.reply_text("منو:", reply_markup=main_menu(u))


def _fmt_ts(ts) -> str:
    try:
        return datetime.fromtimestamp(float(ts), tz=TEHRAN_TZ).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return "-"


def _tehran_date(ts) -> str:
    return datetime.fromtimestamp(float(ts), tz=TEHRAN_TZ).date().isoformat()


def _asset_display(asset: str) -> str:
    a = str(asset or "")
    otc = a.lower().endswith("_otc")
    base = a[:-4] if otc else a
    base = base.replace("_", "")
    disp = f"{base[:3]}/{base[3:]}" if len(base) >= 6 and base[:3].isalpha() else base
    return disp + (" OTC" if otc else "")


def _trade_url(demo: bool = True) -> str:
    return ("https://p.finance/fa/cabinet/demo-quick-high-low/" if demo
            else "https://p.finance/fa/cabinet/quick-high-low/")


def _sniper_keyboard(u: dict) -> InlineKeyboardMarkup:
    active = "🟢" if u.get("sniper_enabled") else "⚪"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🟢 شروع تحلیل خودکار", callback_data="sniper_start"),
         InlineKeyboardButton("🔴 توقف تحلیل", callback_data="sniper_stop")],
        [InlineKeyboardButton("🎯 تنظیمات استراتژی", callback_data="sniper_settings"),
         InlineKeyboardButton("📊 وضعیت بازار", callback_data="sniper_status")],
        [InlineKeyboardButton("💳 حساب اجرا و موجودی", callback_data="sniper_balance"),
         InlineKeyboardButton("📈 آمار معاملات", callback_data="sniper_stats")],
        [InlineKeyboardButton("📜 تاریخچه معاملات", callback_data="sniper_history"),
         InlineKeyboardButton("🧠 دلیل ورود", callback_data="sniper_reason")],
        [InlineKeyboardButton("⚙️ مدیریت سرمایه", callback_data="sniper_capital"),
         InlineKeyboardButton("🔬 اجرای بک‌تست", callback_data="sniper_backtest")],
        [InlineKeyboardButton("📡 وضعیت اتصال", callback_data="sniper_conn"),
         InlineKeyboardButton("🚨 توقف اضطراری", callback_data="sniper_emergency")],
        [InlineKeyboardButton(f"{active} Silent Sniper V1 — پنل", callback_data="sniper_panel"),
         InlineKeyboardButton("🏠 منوی اصلی", callback_data="back")],
    ])


def _sniper_settings_keyboard(u: dict) -> InlineKeyboardMarkup:
    s1 = "✅" if u.get("sniper_setup1", 1) else "❌"
    s2 = "✅" if u.get("sniper_setup2", 1) else "❌"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"ستاپ ۱ (Sweep) {s1}", callback_data="sniper_setup1"),
         InlineKeyboardButton(f"ستاپ ۲ (Compression) {s2}", callback_data="sniper_setup2")],
        [InlineKeyboardButton("Payout ≥80٪", callback_data="sniper_pay80"),
         InlineKeyboardButton("≥85٪", callback_data="sniper_pay85"),
         InlineKeyboardButton("≥90٪", callback_data="sniper_pay90")],
        [InlineKeyboardButton(f"⚡ سطح تحلیل: {_level_cfg(u)[2]} ↻", callback_data="sniper_level")],
        [InlineKeyboardButton(f"📡 پایش زنده روی هر ارز: {'✅ روشن' if int(u.get('live_feed', 1) or 0) else '❌ خاموش'} ↻",
                              callback_data="sniper_feed")],
        [InlineKeyboardButton("🔍 تحلیل لحظه‌ای بازار", callback_data="sniper_scan")],
        [InlineKeyboardButton("🎯 پنل استراتژی", callback_data="sniper_panel"),
         InlineKeyboardButton("🏠 منوی اصلی", callback_data="back")],
    ])


def _sniper_capital_keyboard(u: dict | None = None) -> InlineKeyboardMarkup:
    real = ((u or {}).get("exec_account") or "demo") == "real"
    pct = float((u or {}).get("stake_pct", 1.0) or 1.0)

    def _mark(on):
        return " ✅" if on else ""

    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🟢 اجرای دمو" + _mark(not real), callback_data="exec_set_demo"),
         InlineKeyboardButton("🔴 اجرای واقعی" + _mark(real), callback_data="exec_set_real")],
        [InlineKeyboardButton("ریسک هر ترید: ۱٪" + _mark(pct == 1.0), callback_data="exec_stake_1"),
         InlineKeyboardButton("ریسک هر ترید: ۲٪" + _mark(pct == 2.0), callback_data="exec_stake_2"),
         InlineKeyboardButton("ریسک هر ترید: ۵٪" + _mark(pct == 5.0), callback_data="exec_stake_5")],
        [InlineKeyboardButton("🎯 پنل استراتژی", callback_data="sniper_panel"),
         InlineKeyboardButton("🏠 منوی اصلی", callback_data="back")],
    ])


def _signal_keyboard(closed: bool = False) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton("🌐 مشاهده در Pocket Option", url=_trade_url(True))]]
    if closed:
        rows.append([InlineKeyboardButton("📈 آمار معاملات", callback_data="sniper_stats"),
                     InlineKeyboardButton("🏠 صفحه اصلی", callback_data="back")])
    else:
        rows.append([InlineKeyboardButton("🎯 پنل Silent Sniper", callback_data="sniper_panel")])
    return InlineKeyboardMarkup(rows)


# ---------- پایش زنده (نمایش لحظه‌ای تحلیل روی هر ارز) ----------
async def _feed_send(app, chat_id: int, kind: str, text: str):
    """پیام پایش زنده: بار اول ساخته می‌شود، دفعات بعد همان پیام ویرایش می‌شود (بدون اسپم)."""
    store = {"sniper": sniper_last, "ai": ai_last, "smart": smart_last, "copy": copy_last}.get(kind, ai_last)
    d = store.setdefault(chat_id, {})
    if d.get("feed_text") == text:
        return
    d["feed_text"] = text
    u = storage.get_user(chat_id)
    kb = (_smart_keyboard(u, _smart_cfg(chat_id)) if kind == "smart" else (_copy_keyboard() if kind == "copy" else (_sniper_keyboard(u) if kind == "sniper" else _ai_keyboard(u))))
    try:
        if d.get("feed_msg"):
            await app.bot.edit_message_text(text, chat_id=chat_id, message_id=d["feed_msg"], reply_markup=kb)
        else:
            msg = await app.bot.send_message(chat_id, text, reply_markup=kb)
            d["feed_msg"] = msg.message_id
    except Exception:
        d.pop("feed_msg", None)  # پیام پاک/نامعتبر شد؛ دفعه بعد دوباره ساخته می‌شود


def _trend_why(t: dict, n) -> str:
    if not t or t.get("direction"):
        return ""
    if n is not None and int(n) < 215:
        return f"داده کم ({int(n)} کندل)"
    checks = t.get("checks") or {}
    bull, bear = checks.get("bullish") or {}, checks.get("bearish") or {}
    side = bull if sum(1 for v in bull.values() if v) >= sum(1 for v in bear.values() if v) else bear
    labels = {"ema50>ema200": "EMA50≤EMA200", "ema50<ema200": "EMA50≥EMA200",
              "price>ema50": "قیمت≤EMA50", "price<ema50": "قیمت≥EMA50",
              "ema50_slope_up": "شیب EMA50", "ema50_slope_down": "شیب EMA50",
              "HH+HL": "ساختار", "LH+LL": "ساختار", "adx>20": "ADX≤20"}
    failed = [labels.get(k, k) for k, v in side.items() if not v]
    return "، ".join(failed[:3]) or "شرایط روند کامل نیست"


def _live_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔄 به‌روزرسانی", callback_data="live_refresh"),
         InlineKeyboardButton("🏠 منوی اصلی", callback_data="back")],
    ])


# ---------- Smart Candle Pressure V2 (Fully Adaptive) ----------
_SMART_DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
_SMART_TIMING_FA = {"fast": "سریع", "balanced": "متعادل", "conservative": "محافظه‌کار"}


def _smart_cfg(chat_id: int) -> SmartCandleConfig:
    try:
        raw = storage.get_user(chat_id).get("smart_cfg") or "{}"
        return SmartCandleConfig.from_dict(json.loads(raw))
    except Exception:
        return SmartCandleConfig()


def _smart_save_cfg(chat_id: int, cfg: SmartCandleConfig):
    storage.update_user(chat_id, smart_cfg=json.dumps(cfg.to_dict(), ensure_ascii=False))


def _smart_cycle(cur, seq):
    return seq[(seq.index(cur) + 1) % len(seq)] if cur in seq else seq[0]


def _smart_today_pnl(chat_id: int):
    lt = time.localtime()
    day0 = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    trades = [t for t in storage.paper_trades(chat_id, limit=500)
              if t.get("setup") == "smart_pressure" and t.get("result") in ("win", "loss", "draw")
              and float(t.get("entry_time") or 0) >= day0]
    return len(trades), round(sum(float(t.get("profit") or 0) for t in trades), 2)


def _smart_expiry_label(cfg) -> str:
    _m = getattr(cfg, "expiry_mode", "hybrid") or "hybrid"
    if _m == "hybrid":
        return "هیبرید AI (پویا + سر کندل)"
    if _m == "dynamic":
        return "پویا (Dynamic)"
    if _m == "fixed":
        return f"{int(cfg.expiry_fixed_sec)} ثانیه ثابت"
    return "سرِ کندل"


def _smart_keyboard(u: dict, cfg: SmartCandleConfig) -> InlineKeyboardMarkup:
    _acc_demo = bool(getattr(cfg, "force_demo", False)) or (u.get("exec_account") or "demo") != "real"
    _acc_real = not _acc_demo
    _prof = "پویا (AI)" if getattr(cfg, "ai_auto_analysis", True) else _SMART_TIMING_FA.get(cfg.timing_profile, cfg.timing_profile)
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("▶️ شروع تحلیل", callback_data="smart_start"),
         InlineKeyboardButton("⏹ توقف تحلیل", callback_data="smart_stop")],
        [InlineKeyboardButton("📊 تحلیل زنده", callback_data="smart_live")],
        [InlineKeyboardButton("🟢 فشار خریداران", callback_data="smart_buy"),
         InlineKeyboardButton("🔴 فشار فروشندگان", callback_data="smart_sell")],
        [InlineKeyboardButton(f"{'✅ ' if _acc_demo else ''}🟢 حساب دمو", callback_data="smart_acc_demo"),
         InlineKeyboardButton(f"{'✅ ' if _acc_real else ''}🔴 حساب واقعی", callback_data="smart_acc_real")],
        [InlineKeyboardButton("🔌 تست اتصال دمو/واقعی", callback_data="smart_test_conn")],
        [InlineKeyboardButton(f"⏱ زمان تحلیل: {_prof} ↻", callback_data="smart_timing"),
         InlineKeyboardButton(f"⌛ انقضا: {_smart_expiry_label(cfg)} ↻", callback_data="smart_expiry")],
        [InlineKeyboardButton(f"🎯 حداقل امتیاز ورود: {int(cfg.min_score)} ↻", callback_data="smart_minscore"),
         InlineKeyboardButton("🧠 تنظیمات هوش مصنوعی", callback_data="smart_ai")],
        [InlineKeyboardButton("🛡️ مدیریت ریسک", callback_data="smart_risk"),
         InlineKeyboardButton("📈 آمار عملکرد", callback_data="smart_stats")],
        [InlineKeyboardButton("📋 تاریخچه معاملات", callback_data="smart_history"),
         InlineKeyboardButton("🧪 بک‌تست", callback_data="smart_backtest")],
        [InlineKeyboardButton("⚙️ تنظیمات پیشرفته", callback_data="smart_adv")],
        [InlineKeyboardButton("🏠 منوی اصلی", callback_data="back")],
    ])


def _smart_panel_text(chat_id: int, u: dict, cfg: SmartCandleConfig) -> str:
    running = chat_id in smart_tasks and not smart_tasks[chat_id].done()
    last = smart_last.get(chat_id, {}) or {}
    bal = last.get("exec_balance")
    _tn, _tpnl = _smart_today_pnl(chat_id)
    _st = "🟢 در حال تحلیل داخل کندل" if running else "🔴 متوقف"
    return (
        "🔥 Smart Candle Pressure V2 (Adaptive)\n"
        "━━━━━━━━━━━━━━━━\n"
        f"وضعیت: {_st}\n"
        f"💳 حساب اجرا: {'🔴 واقعی' if ((u.get('exec_account') or 'demo') == 'real' and not getattr(cfg, 'force_demo', False)) else '🟢 دمو'} | "
        f"موجودی: {f'{float(bal):.2f}$' if bal is not None else '-'}\n"
        f"🔑 فریم دمو: {'✅ ثبت شده' if u.get('demo_ssid') else '❌ ثبت نشده'} | فریم واقعی: {'✅ ثبت شده' if u.get('real_ssid') else '❌ ثبت نشده'}\n"
        f"⏱ تحلیل: {'پویا (AI خودکار)' if getattr(cfg, 'ai_auto_analysis', True) else _SMART_TIMING_FA.get(cfg.timing_profile, cfg.timing_profile)} | "
        f"⌛ انقضا: {_smart_expiry_label(cfg)}\n"
        f"🎯 حداقل امتیاز: {int(cfg.min_score)} | اختلاف لازم: {int(cfg.min_score_diff)} | "
        f"حداقل فشار: {float(cfg.min_pressure):g}٪\n"
        f"💰 مبلغ هر ترید: {float(cfg.amount_pct):g}٪ موجودی | سقف ضرر روزانه: {float(cfg.max_daily_loss_pct):g}٪\n"
        f"🛑 کیل سوییچ: {'⛔ فعال (ترید ممنوع)' if cfg.kill_switch else '✅ غیرفعال'}\n"
        f"🧠 تحلیل خودکار: {'✅ ON' if getattr(cfg, 'ai_auto_analysis', True) else '❌ OFF'} | 🎯 ورود خودکار: {'✅ ON' if getattr(cfg, 'ai_auto_entry', True) else '❌ OFF'} | ⏱ انقضای خودکار: {'✅ ON' if getattr(cfg, 'ai_auto_expiration', True) else '❌ OFF'}\n"
        f"📊 فشار تطبیقی: {'✅ ON' if getattr(cfg, 'adaptive_pressure', True) else '❌ OFF'} | 🔄 خودیادگیری: {'✅ ON' if getattr(cfg, 'self_learning', True) else '❌ OFF'} | 🛡️ حفاظت ریسک: {'✅ ON' if getattr(cfg, 'risk_protection', True) else '❌ OFF'}\n"
        f"🤖 مدل چندبازه‌ای: {(last.get('model_summary') or 'هنوز دادهٔ واقعی کافی ثبت نشده')}\n"
        f"📅 امروز: {_tn} ترید بسته | سود/ضرر: {_tpnl:+.2f}$\n"
        f"آخرین وضعیت: {last.get('status') or '-'}\n"
        "━━━━━━━━━━━━━━━━\n"
        "تحلیل روی کندل زندهٔ M1 انجام می‌شود؛ فشار از تیک‌های قیمت تخمین زده می‌شود "
        "(حجم واقعی و دفتر سفارشات در API بروکر در دسترس نیست)."
    )


def _smart_risk_keyboard(cfg: SmartCandleConfig) -> InlineKeyboardMarkup:
    _ks = "⛔ کیل سوییچ فعال است" if cfg.kill_switch else "🛑 فعال‌کردن کیل سوییچ"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(_ks, callback_data="smart_kill")],
        [InlineKeyboardButton("🔥 پنل Smart", callback_data="smart_panel")],
        [InlineKeyboardButton("🏠 منوی اصلی", callback_data="back")],
    ])


def _smart_risk_text(cfg: SmartCandleConfig) -> str:
    return (
        "🛡️ مدیریت ریسک — Smart Candle Pressure\n"
        "━━━━━━━━━━━━━━━━\n"
        f"مبلغ هر ترید: {float(cfg.amount_pct):g}٪ موجودی حساب\n"
        f"سقف ضرر روزانه: {float(cfg.max_daily_loss_pct):g}٪\n"
        f"حداکثر باخت پیاپی: {int(cfg.max_consecutive_losses)}\n"
        f"کول‌داون بعد از باخت: {int(cfg.cooldown_after_loss_sec)} ثانیه\n"
        "معاملات هم‌زمان: حداکثر ۱ | مارتینگل و جبران ضرر: غیرفعال\n"
        f"🛑 کیل سوییچ: {'⛔ فعال — هیچ تریدی ثبت نمی‌شود' if cfg.kill_switch else '✅ غیرفعال'}"
    )


def _smart_ai_text(chat_id: int, cfg: SmartCandleConfig) -> str:
    _ms = (smart_last.get(chat_id, {}) or {}).get("model_summary") or "هنوز دادهٔ واقعی کافی ثبت نشده"
    try:
        _js = SelfLearningStore(os.path.join(_SMART_DATA_DIR, "smart_journal.jsonl")).summary()
        _jline = f"ژورنال یادگیری: {_js['trades']} معامله و {_js['opportunities']} فرصت ردشده ثبت شده است."
    except Exception:
        _jline = "ژورنال یادگیری: در دسترس نیست."

    def _t(v):
        return "✅ ON" if v else "❌ OFF"

    return (
        "🧠 موتور تصمیم‌گیری خودکار (AI Adaptive)\n"
        "━━━━━━━━━━━━━━━━\n"
        f"{_t(getattr(cfg, 'ai_auto_analysis', True))} 🧠 AI Auto Analysis — مدت تحلیل پویا از روی شرایط بازار (بدون ثانیه‌های ثابت)\n"
        f"{_t(getattr(cfg, 'ai_auto_entry', True))} 🎯 AI Auto Entry — ورود در لحظهٔ مناسب خودکار (ENTER/WAIT/SKIP)\n"
        f"{_t(getattr(cfg, 'ai_auto_expiration', True))} ⏱ AI Auto Expiration — انتخاب خودکار مدت معامله از افق‌های معتبر\n"
        f"{_t(getattr(cfg, 'adaptive_pressure', True))} 📊 Adaptive Pressure — ماندگاری/زوال فشار خرید و فروش\n"
        f"{_t(getattr(cfg, 'self_learning', True))} 🔄 Self-Learning — ژورنال + بازآموزی دوره‌ای مدل (فقط با بهبود خارج‌نمونه)\n"
        f"{_t(getattr(cfg, 'risk_protection', True))} 🛡 Risk Protection — سقف‌های ریسک فعال\n"
        f"⌛ حالت انقضا: {_smart_expiry_label(cfg)}\n"
        f"🤖 مدل چندبازه‌ای: {_ms}\n"
        f"{_jline}\n"
        "━━━━━━━━━━━━━━━━\n"
        "با خاموش‌کردن «تحلیل/ورود/انقضای خودکار» رفتار قدیمی (پروفایل ثابت + سر کندل) برمی‌گردد.\n"
        "خاموش‌کردن حفاظت ریسک فقط سقف‌ها را برمی‌دارد؛ کیل‌سوئیچ همیشه فعال می‌ماند.\n"
        "احتمال‌های مدل فقط با دادهٔ واقعی اعتبارسنجی‌شده ساخته می‌شوند؛ سود تضمینی وجود ندارد. ابتدا روی دمو آزمایش کنید."
    )


def _smart_ai_keyboard(cfg: SmartCandleConfig) -> InlineKeyboardMarkup:
    def _b(label, v, cb):
        return InlineKeyboardButton(f"{'✅' if v else '❌'} {label}", callback_data=cb)

    return InlineKeyboardMarkup([
        [_b("🧠 AI Auto Analysis", getattr(cfg, "ai_auto_analysis", True), "smart_tgl_analysis"),
         _b("🎯 AI Auto Entry", getattr(cfg, "ai_auto_entry", True), "smart_tgl_entry")],
        [_b("⏱ AI Auto Expiration", getattr(cfg, "ai_auto_expiration", True), "smart_tgl_expiry"),
         _b("📊 Adaptive Pressure", getattr(cfg, "adaptive_pressure", True), "smart_tgl_pressure")],
        [_b("🔄 Self-Learning", getattr(cfg, "self_learning", True), "smart_tgl_learning"),
         _b("🛡 Risk Protection", getattr(cfg, "risk_protection", True), "smart_tgl_risk")],
        [InlineKeyboardButton(f"⌛ انقضا: {_smart_expiry_label(cfg)} ↻", callback_data="smart_expiry")],
        [InlineKeyboardButton("🤖 پنل هوش مصنوعی (کلیدها)", callback_data="ai_panel"),
         InlineKeyboardButton("🔥 پنل Smart", callback_data="smart_panel")],
        [InlineKeyboardButton("🏠 منوی اصلی", callback_data="back")],
    ])


def _smart_adv_keyboard(cfg: SmartCandleConfig) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"💸 حداقل Payout: {int(cfg.min_payout)}٪ ↻", callback_data="smart_adv_payout")],
        [InlineKeyboardButton(f"📊 حداقل فشار ورود: {float(cfg.min_pressure):g}٪ ↻", callback_data="smart_adv_pressure")],
        [InlineKeyboardButton(f"🎯 اختلاف امتیاز لازم: {int(cfg.min_score_diff)} ↻", callback_data="smart_adv_diff")],
        [InlineKeyboardButton("🔥 پنل Smart", callback_data="smart_panel")],
        [InlineKeyboardButton("🏠 منوی اصلی", callback_data="back")],
    ])


def _smart_adv_text(cfg: SmartCandleConfig) -> str:
    return (
        "⚙️ تنظیمات پیشرفته — Smart Candle Pressure\n"
        "━━━━━━━━━━━━━━━━\n"
        f"حداقل Payout نمادها: {int(cfg.min_payout)}٪\n"
        f"حداقل فشار ورود: {float(cfg.min_pressure):g}٪ (پایدار در چند پنجره)\n"
        f"اختلاف امتیاز لازم دو سمت: {int(cfg.min_score_diff)}\n"
        f"حداکثر نماد بررسی‌شده: {int(cfg.max_assets)}\n"
        "وزن‌های امتیازدهی و بقیه آستانه‌ها در فایل config استراتژی قابل تغییرند."
    )


def _smart_snapshot_text(chat_id: int) -> str:
    cfg = _smart_cfg(chat_id)
    last = smart_last.get(chat_id, {}) or {}
    running = chat_id in smart_tasks and not smart_tasks[chat_id].done()
    lines = ["📊 تحلیل زنده — Smart Candle Pressure", "━━━━━━━━━━━━━━━━",
             f"🔄 به‌روزرسانی خودکار هر ۳ ثانیه | 🕐 {_fmt_clock()} | حساب اجرا: {'🔴 واقعی' if last.get('exec_real') else '🟢 دمو'}" ]
    if cfg.kill_switch:
        lines.append("⛔ کیل سوییچ فعال است؛ تحلیل متوقف/بدون ترید")
    if not running:
        lines.append("تحلیل فعالی در حال اجرا نیست. از پنل Smart دکمهٔ «▶️ شروع تحلیل» را بزن.")
        lines.append(f"آخرین وضعیت: {last.get('status') or '-'}")
        return "\n".join(lines)
    assets = last.get("assets") or {}
    if not assets:
        lines.append("⏳ اولین داده‌ها در حال جمع‌آوری است...")
    for asset in sorted(assets):
        st = assets[asset] or {}
        bp, sp = st.get("pressure") or (50.0, 50.0)
        _act = st.get("last_action") or "NO TRADE"
        _tag = "🟢" if _act == "CALL" else ("🔴" if _act == "PUT" else "⚪")
        _pvalid = st.get("pressure_valid", True)
        if not _pvalid:
            _dom_lbl = "نامشخص ⚪ (بدون تیک جهت‌دار)"
            _pseg = "خرید/فروش: —"
        elif abs(float(bp) - float(sp)) < 5:
            _dom_lbl = "برابر/نامشخص ⚪"
            _pseg = f"خرید {float(bp):.0f}٪ | فروش {float(sp):.0f}٪"
        else:
            _dom_lbl = "خریداران 🟢" if float(bp) > float(sp) else "فروشندگان 🔴"
            _pseg = f"خرید {float(bp):.0f}٪ | فروش {float(sp):.0f}٪"
        lines.append(f"{_tag} {_asset_display(asset)}: {_pseg} | غالب: {_dom_lbl} | "
                     f"خروجی: {_act} | امتیاز CALL {_fmt_num(st.get('score_call'))} / PUT {_fmt_num(st.get('score_put'))}")
        if st.get("tick_up") is not None and (st.get("tick_up") or st.get("tick_down")):
            lines.append(f"   تیک‌ها: صعودی {st.get('tick_up')} | نزولی {st.get('tick_down')} | بی‌تغییر {st.get('tick_neutral')}")
        _rs = (st.get("last_reasons") or [""])[0]
        if _rs:
            lines.append(f"   {_rs}")
        _st_state = st.get("entry_state") or ""
        _st_prob = st.get("prob_win")
        if _st_state or _st_prob is not None:
            _extra = "   🧠 " + STATE_FA.get(_st_state, _st_state)
            if _st_prob is not None:
                _extra += " | احتمال مدل %.0f%% | EV %+.2f" % (float(_st_prob) * 100, float(st.get("ev") or 0))
            lines.append(_extra)
    op = storage.get_open_paper_trade(chat_id)
    if op and op.get("setup") == "smart_pressure":
        lines.append(f"\n💳 ترید باز: {_asset_display(op.get('asset', ''))} {op.get('direction', '')} | {float(op.get('amount') or 0):.2f}$")
    return "\n".join(lines)


def _fmt_clock() -> str:
    return time.strftime("%H:%M:%S")


def _fmt_num(v):
    try:
        return f"{float(v):.0f}"
    except Exception:
        return "-"


def _smart_stats_text(chat_id: int) -> str:
    trades = [t for t in storage.paper_trades(chat_id, limit=500)
              if t.get("setup") == "smart_pressure" and t.get("result") in ("win", "loss", "draw")]
    if not trades:
        return ("📈 آمار عملکرد Smart Candle Pressure\n\nهنوز معاملهٔ بسته‌شده‌ای ثبت نشده است.\n"
                "از پنل Smart دکمهٔ «▶️ شروع تحلیل» را بزن؛ دادهٔ تیک هم برای بک‌تست ذخیره می‌شود.")
    bal = (smart_last.get(chat_id, {}) or {}).get("exec_balance")
    rep = sniper.performance_report(trades, float(bal or 1000.0))
    return _format_report(rep, "📈 آمار عملکرد Smart Candle Pressure")


def _smart_history_text(chat_id: int) -> str:
    trades = [t for t in storage.paper_trades(chat_id, limit=100) if t.get("setup") == "smart_pressure"]
    if not trades:
        return "📋 تاریخچه معاملات Smart\n\nهنوز معامله‌ای ثبت نشده است."
    lines = ["📋 تاریخچه معاملات Smart Candle Pressure"]
    for t in list(reversed(trades))[:15]:
        _res = {"win": "✅ برد", "loss": "❌ باخت", "draw": "➖ مساوی"}.get(t.get("result"), "⏳ باز")
        lines.append(f"{_asset_display(t.get('asset', ''))} {t.get('direction', '')} | امتیاز {t.get('score')} | "
                     f"{float(t.get('amount') or 0):.2f}$ | {_res} | سود: {float(t.get('profit') or 0):+.2f}$")
    return "\n".join(lines)


def _smart_run_backtest(chat_id: int) -> str:
    cfg = _smart_cfg(chat_id)
    path = os.path.join(_SMART_DATA_DIR, "smart_ticks.jsonl")
    rep = TickBacktester(cfg).run(path=path)
    if not rep.get("ok"):
        return "🧪 بک‌تست Smart Candle Pressure\n\n❌ " + str(rep.get("error") or "داده کافی نیست")
    lines = ["🧪 بک‌تست Smart Candle Pressure (تیک واقعی ثبت‌شده)",
             f"کل تیک‌ها: {rep['total_ticks']} | کندل‌ها: {rep['total_candles']}",
             "━━━━━━━━━━━━━━━━"]
    for sec in ("3", "5", "8", "10", "12", "15", "20", "25", "30"):
        r = rep["by_analysis_second"].get(sec, {}).get("report") or {}
        lines.append(f"تحلیل ثانیهٔ {sec}: {r.get('total_trades', 0)} ترید | وین‌ریت {float(r.get('winrate') or 0) * 100:.1f}٪ | "
                     f"EV {float(r.get('expected_value') or 0):+.3f} واحد")
    _r15 = rep["by_analysis_second"].get("15", {}).get("report") or {}
    lines.append("━━━━━━━━━━━━━━━━")
    lines.append(f"نمونهٔ خارج از نمونه (تحلیل ۱۵ ثانیه): {_r15.get('out_of_sample', {})}")
    lines.append("اعداد فقط روی دادهٔ واقعی ثبت‌شده محاسبه شده‌اند؛ سود تضمینی وجود ندارد.")
    try:
        _pred = MultiHorizonPredictor(cfg)
        _pred.train_from_ticks(load_ticks(path), cfg)
        _valid_h = [k for k, v in _pred.summary().items() if v.get("validated")]
        lines.append(f"افق‌های معتبر مدل چندبازه‌ای (فقط همین‌ها در انقضای پویا استفاده می‌شوند): {('، '.join(_valid_h) if _valid_h else 'هیچ‌کدام — دادهٔ واقعی کافی نیست')}")
    except Exception:
        lines.append("مدل چندبازه‌ای: آموزش ممکن نشد (دادهٔ کافی نیست).")
    return "\n".join(lines)


_SMART_PREFERRED = ("EURUSD_otc", "GBPUSD_otc", "EURGBP_otc", "USDJPY_otc", "AUDUSD_otc",
                    "USDCAD_otc", "EURJPY_otc", "GBPJPY_otc", "XAUUSD_otc",
                    "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "XAUUSD", "BTCUSD_otc")


def _smart_pick_assets(cat, cfg):
    """ارزهای نقدشوندهٔ اصلی اول (فشارشان حرکت می‌کند)؛ سهام مردهٔ OTC ته صف."""
    items = [c for c in (cat or []) if c.get("active") and int(c.get("payout") or 0) >= int(cfg.min_payout or 80)]
    by_name = {}
    for c in items:
        by_name.setdefault(str(c.get("asset")), c)
    picked = [by_name[a] for a in _SMART_PREFERRED if a in by_name]
    picked_names = {str(p.get("asset")) for p in picked}
    rest = sorted((c for c in items if str(c.get("asset")) not in picked_names
                   and not str(c.get("asset")).startswith("#")),
                  key=lambda x: -int(x.get("payout") or 0))
    return (picked + rest)[: int(cfg.max_assets or 6)]


def _smart_learned_block(chat_id: int, asset: str, direction: str) -> str:
    """اصلاح خودکار از روی ژورنال: ترکیب ارز+جهتِ ثابتاً ضررده فعلاً معامله نمی‌شود."""
    try:
        _store = SelfLearningStore(os.path.join(_SMART_DATA_DIR, "smart_journal.jsonl"))
        _recs = [r for r in _store.load("trade")
                 if r.get("asset") == asset and r.get("selected_direction") == direction
                 and r.get("trade_result") in ("win", "loss", "draw")]
    except Exception:
        return ""
    if len(_recs) < 6:
        return ""
    _units = 0.0
    _wins = 0
    for r in _recs:
        _pr = float(r.get("payout") or 85) / 100.0
        if r["trade_result"] == "win":
            _units += _pr
            _wins += 1
        elif r["trade_result"] == "loss":
            _units -= 1.0
    if _units < 0 and (_wins / len(_recs)) < 0.45:
        return (f"یادگیری ژورنال: ترکیب {_asset_display(asset)} {direction} در {len(_recs)} معاملهٔ قبلی "
                f"فقط {_wins} برد و EV منفی داشته؛ این ترکیب فعلاً معامله نمی‌شود تا داده بهتر شود")
    return ""


async def _smart_test_one(u: dict, demo: bool) -> str:
    """تست اتصال یک اسلات (دمو/واقعی) بدون شروع حلقه؛ نتیجهٔ دقیق برای عیب‌یابی."""
    _c = _creds_for(u, demo)
    if not _c["ssid"]:
        return "❌ فریم ثبت نشده است"
    if not u.get("uid"):
        return "❌ UID ثبت نشده (فریم ناقص ذخیره شده؛ فریم کامل auth را دوباره بفرست)"
    _client = PocketClient(_c["ssid"], int(u["uid"]), demo, assets=None,
                           dialect=_c["dialect"], lang=_c["lang"], auth_url=_c["auth_url"],
                           region_url=_c["region_url"])
    if _client.simulation:
        return "❌ در حالت شبیه‌سازی ماند (SSID/UID ناقص است)"
    try:
        _ok = await _client.connect(timeout=20)
        if not _ok:
            return "❌ وصل نشد (auth رد شد یا سرور پیدا نشد؛ فریم تازه لازم است)"
        _bal = None
        try:
            _bal = await _client.get_balance(timeout=8)
        except Exception:
            pass
        return f"✅ وصل شد | منطقه: {_client.connected_region or '-'} | موجودی: {_bal if _bal is not None else '-'}"
    finally:
        try:
            await _client.disconnect()
        except Exception:
            pass


def _smart_train_predictor(chat_id: int, cfg, predictor) -> str:
    """آموزش/بازآموزی مدل چندبازه‌ای از تیک‌های واقعی (فقط در نخ جدا صدا زده شود).

    مدل جدید فقط وقتی مدل فعلی را عوض می‌کند که در ارزیابی خارج‌نمونه بهتر باشد؛
    بعد از باخت پارامترهای ریسک هرگز خودکار تغییر نمی‌کنند.
    """
    _ticks = load_ticks(os.path.join(_SMART_DATA_DIR, "smart_ticks.jsonl"))
    if len(_ticks) > 20000:
        _ticks = _ticks[-20000:]
    if _ticks:
        _cand = MultiHorizonPredictor(cfg)
        _cand.train_from_ticks(_ticks, cfg)
        if predictor.validated_count() == 0:
            predictor.models = dict(_cand.models)
        else:
            predictor.replace_if_better(_cand)
        try:
            predictor.save(os.path.join(_SMART_DATA_DIR, "smart_mh_model.json"))
        except Exception:
            pass
    _valid = predictor.summary()
    _n_valid = sum(1 for v in _valid.values() if v.get("validated"))
    return f"{_n_valid} افق معتبر از {len(_valid)} افق روی دادهٔ واقعی (بقیه داده کافی ندارند و حذف شده‌اند)"


def _copy_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("⏹ توقف کپی سیگنال", callback_data="copy_stop")],
        [InlineKeyboardButton("🔥 پنل Smart", callback_data="smart_panel")],
        [InlineKeyboardButton("🏠 منوی اصلی", callback_data="back")],
    ])


def _copy_snapshot_text(chat_id: int) -> str:
    last = copy_last.get(chat_id) or {}
    running = chat_id in copy_tasks and not copy_tasks[chat_id].done()
    lines = [
        "📋 کپی سیگنال Pocket — بخش Signals",
        "━━━━━━━━━━━━━━━━",
        f"🔄 به‌روزرسانی خودکار | 🕐 {_fmt_clock()} | وضعیت: {'🟢 در حال اجرا' if running else '🔴 متوقف'}",
        f"💳 حساب اجرا: {'🔴 واقعی' if last.get('exec_real') else '🟢 دمو'}",
        f"📡 فریم سوکت (همهٔ رویدادها): {last.get('frames_seen', 0)} | سیگنال پارس‌شده: {last.get('n_signals_parsed', 0)} | کپی‌شده: {last.get('n_trades', 0)} | ردشده: {last.get('n_skipped', 0)}",
        f"📶 اشتراک Signals: {'✅ ارسال شد (signals/subscribe)' if last.get('subscribed') else '❌ ارسال نشده/ناموفق'}",
        f"آخرین وضعیت: {last.get('status') or '-'}",
    ]
    if last.get("last_signal"):
        lines.append(f"آخرین سیگنال: {last['last_signal']}")
    _ev_counts = last.get("event_counts") or {}
    if _ev_counts:
        _top = sorted(_ev_counts.items(), key=lambda kv: -kv[1])[:6]
        lines.append("🧩 رویدادهای دیده‌شده: " + "، ".join(f"{k}×{v}" for k, v in _top))
    if not last.get("seen_any"):
        if last.get("subscribed"):
            lines.append("⏳ اشتراک Signals ارسال شده؛ هنوز فریم سیگنال پارس نشده است. شرح فریم‌های اخیر سرور زیر می‌آید تا معلوم شود سرور دقیقاً چه رویدادهایی می‌فرستد.")
        else:
            lines.append("⏳ اشتراک Signals روی این اتصال برقرار نشده است؛ بدون آن سرور سیگنالی نمی‌فرستد (لاگ سرور را ببین).")
    _trs = [t for t in (last.get("transitions") or []) if not t.get("initial")]
    if _trs:
        lines.append(f"📈 تغییرهای کد Signals (فعال الان: {last.get('active_signals', 0)}):")
        for _t in _trs[-4:]:
            lines.append(f"• {time.strftime('%H:%M:%S', time.localtime(float(_t.get('ts') or 0)))} {_asset_display(_t.get('asset'))} ⏱{_t.get('tf_min')}دقیقه کد={_t.get('code')} قیمت={_t.get('price')}")
    _calib = last.get("calib") or {}
    if _calib:
        _parts = []
        for _code in sorted(_calib, key=lambda x: str(x)):
            _d = _calib[_code] or {}
            _up, _dn = int(_d.get("up", 0) or 0), int(_d.get("down", 0) or 0)
            if _up or _dn:
                _parts.append(f"کد{_code}: صعودی {_up} / نزولی {_dn}")
        if _parts:
            lines.append("📊 کالیبراسیون روند هم‌بازه در لحظهٔ سیگنال: " + "؛ ".join(_parts))
    if not last.get("code_confirmed"):
        lines.append("⚠️ نگاشت جهت فعلاً فرضیه است (فرد=CALL، زوج=PUT) و با کالیبراسیون بالا + اسکرین‌شات وب در حال تأیید؛ تا تأیید، کپی فقط روی دمو اجرا می‌شود.")
    _descs = last.get("frame_descs") or []
    if _descs:
        lines.append("🗂 آخرین فریم‌های دیده‌شده:")
        for _d in _descs[-4:]:
            lines.append("• " + str(_d)[:170])
    return "\n".join(lines)

async def copy_signal_loop(chat_id: int, app):
    """کپی سیگنال‌های بخش Signals وب: بررسی زمان رسیدن/انقضا و اجرا روی حساب انتخابی.

    سیگنال فقط وقتی کپی می‌شود که تازه رسیده باشد و منقضی نشده باشد؛ مدت معامله
    از خود سیگنال می‌آید (یا پیش‌فرض ۶۰). فشار/امتیاز داخلی در این حالت دخالت ندارد.
    """
    u0 = storage.get_user(chat_id)
    cfg = _smart_cfg(chat_id)
    _force_demo = bool(getattr(cfg, "force_demo", False))
    _u_exec = dict(u0)
    if _force_demo:
        _u_exec["exec_account"] = "demo"
    _real = (_u_exec.get("exec_account") or "demo") == "real"
    client = _make_exec_client(_u_exec)
    _acct_label = "🔴 واقعی" if _real else "🟢 دمو"
    _feed_target = (copy_last.get(chat_id) or {}).get("feed_msg")
    copy_last[chat_id] = {"started": time.time(), "status": "connecting", "exec_real": _real,
                          "feed_msg": _feed_target, "feed_text": None, "n_trades": 0, "n_skipped": 0,
                          "seen_any": False, "last_signal": "", "frames_seen": 0, "subscribed": False,
                          "n_signals_parsed": 0, "event_counts": {}, "frame_descs": [],
                          "transitions": [], "active_signals": 0, "observer_n": 0, "code_map": {},
                          "calib": {}, "code_confirmed": False}

    async def _say_copy(text):
        _ft = (copy_last.get(chat_id) or {}).get("feed_msg")
        if _ft:
            try:
                await app.bot.edit_message_text(text, chat_id=chat_id, message_id=_ft, reply_markup=_copy_keyboard())
                return
            except Exception:
                pass
        await app.bot.send_message(chat_id, text, reply_markup=_copy_keyboard())

    if client.simulation:
        await _say_copy("📋 کپی سیگنال Pocket\n❌ فریم حساب اجرا ثبت نشده است؛ اول حساب دمو یا واقعی را در «➕ اضافه کردن اکانت» ثبت کن.")
        copy_tasks.pop(chat_id, None)
        return
    ok = await client.connect(timeout=25 if _real else 15)
    if not ok:
        await _say_copy("📋 کپی سیگنال Pocket\n❌ اتصال به حساب اجرا برقرار نشد (توکن SSID کهنه یا رد شده است).")
        copy_tasks.pop(chat_id, None)
        return
    _cancel_stale_open(chat_id)
    # بدون این emit سرور هیچ فریم سیگنالی نمی‌فرستد (همان کاری که صفحهٔ وب Signals می‌کند)
    _sub_ok = False
    try:
        _sub_ok = bool(await client.subscribe_signals()) if hasattr(client, "subscribe_signals") else False
    except Exception:
        _sub_ok = False
    copy_last[chat_id]["subscribed"] = _sub_ok
    _last_sub_ts = time.time()
    journal = SelfLearningStore(os.path.join(_SMART_DATA_DIR, "smart_journal.jsonl"))
    risk_mgr = SmartRiskManager(cfg)
    _seen_keys = set()
    _cat_cache = {"t": 0.0, "payouts": {}}
    _feed_last = 0.0
    _copy_running: set = set()
    _calib: dict = {}
    _calib_running: set = set()

    async def _calibrate_transition(_tr):
        """روند هم‌بازه (خود تایم‌فریم سیگنال) در لحظهٔ تغییر کد را ثبت می‌کند.

        سیگنال‌های Signals از روی روند/اندیکاتور ساخته می‌شوند؛ اگر کدهای
        فرد تقریباً همیشه در روند صعودی هم‌بازه ظاهر شوند، فرضیهٔ CALL بودن
        آن‌ها با دادهٔ واقعی تأیید می‌شود (و برعکس). نتیجه در پنل دیده می‌شود.
        """
        try:
            _tf_sec = int(_tr.get("tf_min") or 1) * 60
            _candles = await client.get_candles(_tr.get("asset"), _tf_sec, 12, min_count=6, wait_seconds=5)
            _closes = [float(_c.get("close") or 0) for _c in (_candles or []) if _c.get("close")]
            if len(_closes) < 6:
                return
            _trend = "up" if _closes[-1] > _closes[-6] else ("down" if _closes[-1] < _closes[-6] else "flat")
            _slot = _calib.setdefault(str(_tr.get("code")), {"up": 0, "down": 0, "flat": 0})
            _slot[_trend] = int(_slot.get(_trend, 0) or 0) + 1
            copy_last[chat_id]["calib"] = {k: dict(v) for k, v in _calib.items()}
            try:
                with open(os.path.join(_SMART_DATA_DIR, "signal_code_calibration.jsonl"), "a", encoding="utf-8") as _fh:
                    _fh.write(json.dumps({**_tr, "trend": _trend}, ensure_ascii=False, default=str) + "\n")
            except Exception:
                pass
        except Exception:
            pass

    async def _process_copy_signal(_sig, _cfg_snap):
        """پردازش یک سیگنال در تسک جدا: حلقهٔ poll برای سیگنال‌های ۱ دقیقه‌ای بلوکه نمی‌شود."""
        try:
            _recv = float(_sig.get("_received_ts") or time.time())
            _age = time.time() - _recv
            _exp = _sig.get("expiry_ts")
            if _exp and time.time() > float(_exp):
                copy_last[chat_id]["n_skipped"] += 1
                copy_last[chat_id]["status"] = f"سیگنال منقضی رد شد: {_sig.get('asset')} (انقضا {_fmt_clock()})"
                return
            if _age > float(getattr(_cfg_snap, "copy_max_signal_age_sec", 20) or 20):
                copy_last[chat_id]["n_skipped"] += 1
                copy_last[chat_id]["status"] = f"سیگنال دیررسیده رد شد (سن {_age:.0f} ثانیه، سقف {float(getattr(_cfg_snap, 'copy_max_signal_age_sec', 20) or 20):g}): {_sig.get('asset')}"
                return
            asset = _sig.get("asset") or ""
            direction = _sig.get("direction") or ""
            if direction not in ("CALL", "PUT") or not asset:
                return
            _key = _sig.get("signal_id") or f"{asset}|{direction}|{int(_recv)}"
            if _key in _seen_keys:
                return
            _seen_keys.add(_key)
            if time.time() - _cat_cache["t"] > 60 or not _cat_cache["payouts"]:
                try:
                    _cat = await client.get_asset_catalog()
                    _cat_cache["t"] = time.time()
                    _cat_cache["payouts"] = {str(c.get("asset")): int(c.get("payout") or 0) for c in _cat}
                except Exception:
                    pass
            payout = _cat_cache["payouts"].get(asset)
            if payout is None:
                copy_last[chat_id]["n_skipped"] += 1
                copy_last[chat_id]["status"] = f"نماد سیگنال در کاتالوگ حساب نیست: {asset}"
                return
            if int(payout) < int(_cfg_snap.min_payout or 80):
                copy_last[chat_id]["n_skipped"] += 1
                copy_last[chat_id]["status"] = f"پرداخت سیگنال کمتر از حداقل است ({payout}٪): {asset}"
                return
            _dur = None
            if getattr(_cfg_snap, "copy_use_signal_duration", True) and _sig.get("duration"):
                _dur = int(_sig["duration"])
            elif _exp:
                _dur = int(float(_exp) - time.time())
            if not _dur:
                _dur = int(getattr(_cfg_snap, "copy_default_duration", 60) or 60)
            if _dur < int(_cfg_snap.broker_min_expiry or 5):
                copy_last[chat_id]["n_skipped"] += 1
                copy_last[chat_id]["status"] = f"زمان باقی‌ماندهٔ سیگنال کافی نیست: {asset}"
                return
            bal = await _account_balance(client, chat_id)
            _ok_r, _reason_r, _amount = risk_mgr.check(
                [t for t in storage.paper_trades(chat_id, limit=300) if t.get("setup") == "copy_signal"],
                bal, None, f"copy|{_key}", time.time())
            if not _ok_r:
                copy_last[chat_id]["n_skipped"] += 1
                copy_last[chat_id]["status"] = _reason_r
                return
            _entry_price = 0.0
            try:
                _snap = await client.get_candles(asset, 60, 2, min_count=1, wait_seconds=2)
                if _snap:
                    _entry_price = float(_snap[-1].get("close") or 0)
            except Exception:
                pass
            _mtype = sniper.classify_market(asset, str(asset).endswith("_otc"))
            _now2 = time.time()
            tid = storage.add_paper_trade(
                chat_id, asset, direction, "copy_signal", 0, _amount, int(payout),
                _entry_price, int(_now2), int(_now2 + _dur), _mtype, f"copy|{_key}",
                [f"کپی سیگنال {_sig.get('asset_raw') or asset} | رسیده {_fmt_clock()} | مدت {_dur}ث"])
            if tid is None:
                return
            copy_last[chat_id]["n_trades"] += 1
            copy_last[chat_id]["last_signal"] = f"{_asset_display(asset)} {direction} | مدت {_dur} ثانیه | کپی در {_fmt_clock()}"
            copy_last[chat_id]["status"] = f"در حال کپی: {_asset_display(asset)} {direction} ({_dur}ث)"
            _txt = (
                "📋 کپی سیگنال Pocket\n"
                "━━━━━━━━━━━━━━━━\n"
                f"💱 نماد: {_asset_display(asset)} ({asset})\n"
                f"{'🟢' if direction == 'CALL' else '🔴'} جهت سیگنال: {direction}\n"
                f"⏱ مدت معامله: {_dur} ثانیه | رسیدن سیگنال: {_fmt_clock()}\n"
                f"💲 مبلغ: {float(_amount):.2f}$ | Payout: {int(payout)}٪\n"
                f"💳 حساب اجرا: {_acct_label}")
            _msg = None
            try:
                _msg = await app.bot.send_message(chat_id, _txt, reply_markup=_signal_keyboard(False))
                storage.set_paper_message(tid, _msg.message_id)
            except Exception:
                pass
            try:
                _ores = await asyncio.wait_for(
                    client.place_order(asset, _amount, direction, _dur), timeout=_dur + 120)
            except Exception:
                log.exception("copy place_order failed/timeout")
                _ores = {"ok": False, "error": "timeout یا خطای شبکه هنگام ثبت سفارش"}
            _now3 = time.time()
            if _ores.get("ok"):
                _profit = round(float(_ores.get("profit") or 0), 8)
                _result = "win" if _profit > 0 else ("loss" if _profit < 0 else "draw")
                storage.close_paper_trade(tid, _result, _profit, 0.0, _now3)
                _block = (f"✅ نتیجه: WIN\n💰 سود: +{_profit:.2f}$" if _result == "win" else
                          f"❌ نتیجه: LOSS\n💸 ضرر: {_profit:.2f}$" if _result == "loss" else
                          "➖ نتیجه: DRAW")
                copy_last[chat_id]["status"] = f"آخرین کپی بسته شد: {_result} ({_profit:+.2f}$)"
            else:
                _result = "cancelled"
                storage.close_paper_trade(tid, "cancelled", 0.0, 0.0, _now3)
                _block = f"❌ سفارش ثبت نشد:\n{str(_ores.get('error') or 'خطای نامشخص')[:250]}"
                copy_last[chat_id]["status"] = "ثبت سفارش کپی ناموفق بود (لاگ سرور را ببین)"
            if _msg is not None:
                try:
                    await app.bot.edit_message_text(_txt + "\n━━━━━━━━━━━━━━━━\n" + _block,
                                                    chat_id=chat_id, message_id=_msg.message_id,
                                                    reply_markup=_signal_keyboard(True))
                except Exception:
                    pass
            if getattr(_cfg_snap, "self_learning", True):
                try:
                    _rec = build_trade_record(
                        asset=asset, market_type=_mtype, direction=direction,
                        entry_ts=_now2, entry_price=_entry_price,
                        buy_pressure=0, sell_pressure=0, persistence={},
                        momentum_velocity=0, volatility=None, candle_structure={},
                        payout=int(payout), entry_state="COPY_SIGNAL", prob_win=None, ev=None,
                        scores={}, reasons=[f"کپی سیگنال {_sig.get('asset_raw') or asset}"],
                        mh_features={}, analysis_duration=0,
                        price_path=[], expiration_duration=_dur,
                        expiration_ts=_now2 + _dur, trade_result=_result)
                    _rec["pressure_unknown"] = True
                    _rec["signal_received_ts"] = _recv
                    journal.append_trade(_rec)
                except Exception:
                    log.exception("copy journal append failed")
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("copy signal process error")
    copy_last[chat_id]["status"] = "running — منتظر سیگنال تازه از بخش Signals"
    try:
        while chat_id in copy_tasks and not copy_tasks[chat_id].done():
            try:
                cfg = _smart_cfg(chat_id)
                risk_mgr.cfg = cfg
                if cfg.kill_switch:
                    copy_last[chat_id]["status"] = "⛔ کیل سوییچ فعال است"
                    await asyncio.sleep(2)
                    continue
                try:
                    _sigs = client.pop_signals() if hasattr(client, "pop_signals") else []
                except Exception:
                    _sigs = []
                copy_last[chat_id]["frames_seen"] = int(getattr(client, "signal_frames_seen", 0) or 0)
                copy_last[chat_id]["n_signals_parsed"] = int(getattr(client, "signals_parsed_count", 0) or 0)
                copy_last[chat_id]["event_counts"] = dict(getattr(client, "frame_event_counts", {}) or {})
                copy_last[chat_id]["frame_descs"] = list(getattr(client, "recent_frame_descs", []) or [])
                copy_last[chat_id]["subscribed"] = bool(getattr(client, "signals_subscribed", False))
                copy_last[chat_id]["transitions"] = list(getattr(client, "signal_transitions", []) or [])
                copy_last[chat_id]["active_signals"] = sum(1 for _v in (getattr(client, "signal_feed_state", {}) or {}).values() if _v)
                copy_last[chat_id]["code_map"] = dict(getattr(cfg, "copy_code_map", {}) or {}) or {str(k): v for k, v in SIGNAL_CODE_MAP_HYPOTHESIS.items()}
                copy_last[chat_id]["code_confirmed"] = bool(getattr(cfg, "copy_code_confirmed", False))
                if time.time() - _last_sub_ts > 90:
                    _last_sub_ts = time.time()
                    try:
                        if hasattr(client, "subscribe_signals"):
                            await client.subscribe_signals()
                    except Exception:
                        pass
                    copy_last[chat_id]["subscribed"] = bool(getattr(client, "signals_subscribed", False))
                try:
                    _trs_q = client.pop_signal_transitions() if hasattr(client, "pop_signal_transitions") else []
                except Exception:
                    _trs_q = []
                _code_map = dict(getattr(cfg, "copy_code_map", {}) or {})
                if not _code_map:
                    _code_map = {str(k): v for k, v in SIGNAL_CODE_MAP_HYPOTHESIS.items()}
                for _tr in _trs_q:
                    if _tr.get("initial") or not _tr.get("code"):
                        continue
                    _dir = _code_map.get(str(_tr.get("code"))) or _code_map.get(_tr.get("code"))
                    if not _dir:
                        copy_last[chat_id]["observer_n"] = int(copy_last[chat_id].get("observer_n", 0) or 0) + 1
                        copy_last[chat_id]["status"] = f"👁 مشاهده: {_tr.get('asset')} ⏱{_tr.get('tf_min')}دقیقه کد={_tr.get('code')} (جهت در نگاشت نیست)"
                        continue
                    if _real and not getattr(cfg, "copy_code_confirmed", False):
                        copy_last[chat_id]["observer_n"] = int(copy_last[chat_id].get("observer_n", 0) or 0) + 1
                        copy_last[chat_id]["status"] = "⚠️ نگاشت جهت هنوز تأیید نشده؛ روی حساب واقعی کپی نمی‌شود (فقط دمو)"
                        continue
                    if len(_calib_running) < 3:
                        _kb = asyncio.create_task(_calibrate_transition(_tr))
                        _calib_running.add(_kb)
                        _kb.add_done_callback(_calib_running.discard)
                    _tf_min = int(_tr.get("tf_min") or 1)
                    _ts_tr = float(_tr.get("ts") or time.time())
                    _sigs.append({"asset": _tr.get("asset"), "asset_raw": _tr.get("asset_raw"),
                                  "direction": _dir, "duration": _tf_min * 60,
                                  "expiry_ts": _ts_tr + _tf_min * 60, "_received_ts": _ts_tr,
                                  "signal_id": f"{_tr.get('asset')}|{_tf_min}|{int(_ts_tr)}|{_tr.get('code')}"})
                if _sigs:
                    copy_last[chat_id]["seen_any"] = True
                for _sig in _sigs:
                    if len(_copy_running) >= 4:
                        copy_last[chat_id]["n_skipped"] += 1
                        copy_last[chat_id]["status"] = "ظرفیت هم‌زمان کپی پر است (۴ معامله)؛ سیگنال رد شد"
                        continue
                    _ct = asyncio.create_task(_process_copy_signal(_sig, cfg))
                    _copy_running.add(_ct)
                    _ct.add_done_callback(_copy_running.discard)
                if time.time() - _feed_last >= 3:
                    _feed_last = time.time()
                    await _feed_send(app, chat_id, "copy", _copy_snapshot_text(chat_id))
                await asyncio.sleep(1.0)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("copy signal loop cycle error (ادامه می‌دهیم)")
                await asyncio.sleep(2)
    except asyncio.CancelledError:
        pass
    finally:
        if copy_tasks.get(chat_id) is asyncio.current_task():
            copy_tasks.pop(chat_id, None)
        try:
            await client.disconnect()
        except Exception:
            pass
        _fm = (copy_last.get(chat_id) or {}).get("feed_msg")
        if _fm and chat_id not in _sniper_quiet_stop:
            try:
                await asyncio.shield(app.bot.edit_message_text(
                    "⏹ کپی سیگنال Pocket متوقف شد.", chat_id=chat_id, message_id=_fm,
                    reply_markup=_copy_keyboard()))
            except Exception:
                pass


async def smart_loop(chat_id: int, app):
    """حلقهٔ Smart Candle Pressure: پولینگ کندل در حال تشکیل + تصمیم داخل همان کندل."""
    u0 = storage.get_user(chat_id)
    cfg = _smart_cfg(chat_id)
    strat = SmartCandlePressure(cfg)
    _force_demo = bool(getattr(cfg, "force_demo", False))
    _u_exec = dict(u0)
    if _force_demo:
        _u_exec["exec_account"] = "demo"
    client = _make_exec_client(_u_exec)
    _real = (u0.get("exec_account") or "demo") == "real" and not _force_demo

    async def _say(text):
        """نمایش در همان پیام فعلی اگر هدف ثبت شده باشد؛ وگرنه پیام جدید (فقط خطاهای ابتدایی)."""
        _ft = (smart_last.get(chat_id) or {}).get("feed_msg")
        _kb = _smart_keyboard(storage.get_user(chat_id), cfg)
        if _ft:
            try:
                await app.bot.edit_message_text(text, chat_id=chat_id, message_id=_ft, reply_markup=_kb)
                return
            except Exception:
                pass
        await app.bot.send_message(chat_id, text, reply_markup=_kb)
    _acct_label = "🔴 واقعی" if _real else "🟢 دمو"
    if client.simulation:
        await _say(
            "🔥 Smart Candle Pressure\n❌ فریم حساب اجرا ثبت نشده است؛ بدون حساب نمی‌توان تحلیل/ترید کرد.\n"
            "از «💳 حساب اجرا و موجودی» حساب دمو یا واقعی را انتخاب و SSID آن را ثبت کن.")
        smart_tasks.pop(chat_id, None)
        return
    ok = await client.connect(timeout=25 if _real else 15)
    if _real:
        _maybe_save_region(chat_id, u0, client)
    if not ok:
        await _say("🔥 Smart Candle Pressure\n❌ اتصال به حساب اجرا برقرار نشد (توکن SSID کهنه یا رد شده است).")
        smart_tasks.pop(chat_id, None)
        return
    _cancel_stale_open(chat_id)
    os.makedirs(_SMART_DATA_DIR, exist_ok=True)
    recorder = TickRecorder(os.path.join(_SMART_DATA_DIR, "smart_ticks.jsonl"))
    dlogger = DecisionLogger(os.path.join(_SMART_DATA_DIR, "smart_decisions.jsonl"))
    samples = SampleRecorder(os.path.join(_SMART_DATA_DIR, "smart_samples.jsonl"))
    journal = SelfLearningStore(os.path.join(_SMART_DATA_DIR, "smart_journal.jsonl"))
    predictor = MultiHorizonPredictor(cfg)
    predictor.load(os.path.join(_SMART_DATA_DIR, "smart_mh_model.json"))
    _hist_pers = {"avg_duration_sec": None, "samples": 0}
    _pending_opps: dict = {}
    _feed_target = (smart_last.get(chat_id) or {}).get("feed_msg")
    _loaded_validated = predictor.validated_count() > 0
    _last_train_t = time.time() if _loaded_validated else 0.0
    smart_last[chat_id] = {"started": time.time(), "connected": True, "assets": {}, "status": "running",
                           "exec_real": _real, "feed_msg": _feed_target, "feed_text": None,
                           "model_summary": ("از آموزش قبلی لود شد" if _loaded_validated else "در حال یادگیری از تیک‌های واقعی (پس‌زمینه)...")}
    # پیام شروع جداگانه فرستاده نمی‌شود؛ فید زنده همان پیام فعلی را ویرایش می‌کند.
    trend_cache: dict = {}
    closed_cache: dict = {}
    catalog_cache = {"t": 0.0, "items": []}
    feed_last_sent = 0.0
    traded_keys = set()
    risk_mgr = SmartRiskManager(cfg)
    strat.predictor = predictor
    _train_running = False

    async def _train_bg():
        # آموزش مدل پس‌زمینه است تا شروع تحلیل و فشار دکمه‌ها بلاک نشود.
        nonlocal _hist_pers, _train_running, _last_train_t
        if _train_running:
            return
        _train_running = True
        _last_train_t = time.time()
        try:
            smart_last[chat_id]["model_summary"] = await asyncio.to_thread(_smart_train_predictor, chat_id, cfg, predictor)
            _hist_pers = journal.historical_persistence()
        except Exception:
            log.exception("smart mh train failed")
        finally:
            _train_running = False

    if cfg.self_learning and not _loaded_validated:
        asyncio.create_task(_train_bg())
    try:
        while chat_id in smart_tasks and not smart_tasks[chat_id].done():
            try:
                u = storage.get_user(chat_id)
                cfg = _smart_cfg(chat_id)
                strat.cfg = cfg
                risk_mgr.cfg = cfg
                strat.predictor = predictor
                smart_last[chat_id]["status"] = "kill_switch" if cfg.kill_switch else "running"
                if cfg.kill_switch:
                    await asyncio.sleep(2)
                    continue
                if cfg.self_learning and not _train_running and time.time() - _last_train_t >= float(cfg.retrain_interval_sec or 1800):
                    _last_train_t = time.time()
                    asyncio.create_task(_train_bg())
                if time.time() - catalog_cache["t"] > 30 or not catalog_cache["items"]:
                    try:
                        _cat = await client.get_asset_catalog()
                        _items = _smart_pick_assets(_cat, cfg)
                        if _items:
                            catalog_cache = {"t": time.time(), "items": _items}
                    except Exception:
                        log.exception("smart catalog failed")
                items = catalog_cache["items"]
                if storage.get_open_paper_trade(chat_id):
                    smart_last[chat_id]["status"] = "open_trade"
                    if time.time() - feed_last_sent >= 3:
                        feed_last_sent = time.time()
                        await _feed_send(app, chat_id, "smart", _smart_snapshot_text(chat_id))
                    await asyncio.sleep(1.2)
                    continue
                smart_last[chat_id]["status"] = "running"
                for item in items:
                    asset = item["asset"]
                    payout = int(item.get("payout") or 0)
                    try:
                        snap = await client.get_candles(asset, 60, 3, min_count=2, wait_seconds=2)
                    except Exception:
                        continue
                    if not snap:
                        continue
                    forming = snap[-1]
                    c_open_t = int(forming.get("time") or 0)
                    if not c_open_t:
                        continue
                    now_ts = time.time()
                    price = float(forming.get("close") or 0)
                    if price <= 0:
                        continue
                    st = smart_last[chat_id].setdefault("assets", {}).setdefault(
                        asset, {"ticks": [], "candle_open": c_open_t})
                    if st.get("candle_open") != c_open_t:
                        st["candle_open"] = c_open_t
                        st["ticks"] = []
                    st["ticks"].append({"ts": now_ts, "price": price})
                    st["ticks"] = [t for t in st["ticks"] if now_ts - t["ts"] <= 75]
                    _ph = st.setdefault("price_hist", [])
                    _ph.append((now_ts, price))
                    st["price_hist"] = [(ts_, p_) for ts_, p_ in _ph if now_ts - ts_ <= 900]
                    recorder.record(asset, now_ts, c_open_t, float(forming.get("open") or price),
                                    float(forming.get("high") or price), float(forming.get("low") or price),
                                    price, payout)
                    _ck = closed_cache.get(asset)
                    if not _ck or _ck[0] != c_open_t:
                        try:
                            _hist = await client.get_candles(asset, 60, 134, min_count=100, wait_seconds=4)
                            closed = _hist[:-1] if len(_hist) > 1 else _hist
                        except Exception:
                            closed = (_ck[1] if _ck else [])
                        closed_cache[asset] = (c_open_t, closed)
                    else:
                        closed = _ck[1]
                    try:
                        _t5, _t15 = await _htf_trends(client, asset, trend_cache)
                        _m5d, _m15d = _t5.get("direction"), _t15.get("direction")
                    except Exception:
                        _m5d = _m15d = None
                    dec = strat.decide(asset=asset, candle_open_time=c_open_t, timeframe_sec=60,
                                       open_price=float(forming.get("open") or price),
                                       high=float(forming.get("high") or price),
                                       low=float(forming.get("low") or price),
                                       current_price=price, ticks=st["ticks"],
                                       closed_candles=closed, payout_pct=payout,
                                       m5_dir=_m5d, m15_dir=_m15d, now_ts=now_ts,
                                       predictor=predictor, historical_persistence=_hist_pers)
                    st["pressure"] = (dec.buy_pressure, dec.sell_pressure)
                    st["last_action"] = dec.action
                    st["score_call"] = dec.score_call
                    st["score_put"] = dec.score_put
                    st["last_reasons"] = dec.reasons
                    st["phase"] = dec.phase
                    st["elapsed"] = dec.elapsed
                    st["entry_state"] = dec.entry_state
                    st["entry_action"] = dec.entry_action
                    st["prob_win"] = dec.prob_win
                    st["ev"] = dec.ev
                    st["expiry_mode"] = dec.expiry_mode_chosen
                    st["tick_up"] = dec.tick_up
                    st["tick_down"] = dec.tick_down
                    st["tick_neutral"] = dec.tick_neutral
                    st["pressure_valid"] = dec.pressure_valid
                    dlogger.log({"ts": now_ts, "asset": asset, "candle_open": c_open_t,
                                 "action": dec.action, "score_call": dec.score_call, "score_put": dec.score_put,
                                 "buy_pressure": dec.buy_pressure, "sell_pressure": dec.sell_pressure,
                                 "source": dec.pressure_source, "phase": dec.phase,
                                 "duration": dec.duration, "reasons": dec.reasons,
                                 "failed": dec.failed_filters, "features": dec.features,
                                 "entry_action": dec.entry_action, "entry_state": dec.entry_state,
                                 "analysis_status": dec.analysis_status, "prob_win": dec.prob_win,
                                 "ev": dec.ev, "expiry_evals": dec.expiry_evals,
                                 "persistence": dec.pressure_persistence},
                                force=dec.action in ("CALL", "PUT"))
                    if dec.opportunity and getattr(cfg, "self_learning", True):
                        _opp_key = f"{asset}|{dec.opportunity.get('candle_open')}|{dec.opportunity.get('side')}"
                        _pending_opps.setdefault(_opp_key, dec.opportunity)
                    if dec.action not in ("CALL", "PUT"):
                        continue
                    key = f"{asset}|smart|{dec.action}|{c_open_t}"
                    if key in traded_keys:
                        continue
                    if getattr(cfg, "self_learning", True) and getattr(cfg, "majority_pressure_mode", False):
                        _lb = _smart_learned_block(chat_id, asset, dec.action)
                        if _lb:
                            smart_last[chat_id]["status"] = _lb
                            log.info("smart learned guard: %s", _lb)
                            continue
                    bal = await _account_balance(client, chat_id)
                    if getattr(cfg, "risk_protection", True):
                        _ok_r, _reason_r, _amount = risk_mgr.check(
                            [t for t in storage.paper_trades(chat_id, limit=300) if t.get("setup") == "smart_pressure"],
                            bal, None, key, now_ts)
                        if not _ok_r:
                            smart_last[chat_id]["status"] = _reason_r
                            log.info("smart trade %s %s رد شد (ریسک): %s", chat_id, asset, _reason_r)
                            continue
                    else:
                        # حفاظت ریسک خاموش: فقط موجودی معتبر و کیل‌سوئیچ (بالای حلقه) بررسی می‌شود
                        if bal is None or float(bal) < 1.0:
                            smart_last[chat_id]["status"] = "موجودی حساب مشخص نیست"
                            continue
                        _amount = max(1.0, round(float(bal) * float(cfg.amount_pct or 0.5) / 100.0, 2))
                    _dur = int(dec.duration or 60)
                    _mtype = sniper.classify_market(asset, item.get("is_otc"))
                    tid = storage.add_paper_trade(
                        chat_id, asset, dec.action, "smart_pressure", int(dec.score or 0),
                        _amount, payout, dec.entry_price, c_open_t, int(dec.target_expiry or (c_open_t + 60)),
                        _mtype, key, list(dec.reasons or []))
                    if tid is None:
                        traded_keys.add(key)
                        continue
                    traded_keys.add(key)
                    tr = {"id": tid, "asset": asset, "direction": dec.action, "setup": "smart_pressure",
                          "score": int(dec.score or 0), "amount": _amount, "payout": payout,
                          "entry_price": dec.entry_price, "entry_time": c_open_t,
                          "expiry_time": int(dec.target_expiry or (c_open_t + 60)),
                          "market_type": _mtype, "exec_label": _acct_label,
                          "reasons": "\n".join(dec.reasons or [])}
                    _text0 = format_smart_signal(
                        asset=asset, display=_asset_display(asset), direction=dec.action,
                        score=dec.score, buy_p=dec.buy_pressure, sell_p=dec.sell_pressure,
                        pressure_source=dec.pressure_source, amount=_amount, duration=_dur,
                        entry_price=dec.entry_price, entry_text=_fmt_ts(c_open_t),
                        expiry_text=_fmt_ts(int(dec.target_expiry or (c_open_t + 60))),
                        account_label=_acct_label, reasons=dec.reasons)
                    _msg = await app.bot.send_message(chat_id, _text0, reply_markup=_signal_keyboard(False))
                    storage.set_paper_message(tid, _msg.message_id)
                    try:
                        _ores = await asyncio.wait_for(
                            client.place_order(asset, _amount, dec.action, _dur), timeout=_dur + 120)
                    except Exception:
                        log.exception("smart place_order failed/timeout")
                        _ores = {"ok": False, "error": "timeout یا خطای شبکه هنگام ثبت سفارش"}
                    _now2 = time.time()
                    if _ores.get("ok"):
                        _profit = round(float(_ores.get("profit") or 0), 8)
                        _result = "win" if _profit > 0 else ("loss" if _profit < 0 else "draw")
                        storage.close_paper_trade(tid, _result, _profit, 0.0, _now2)
                        try:
                            samples.append({"features": dec.features,
                                            "label": 1 if _result == "win" else (0 if _result == "loss" else None),
                                            "asset": asset, "candle_open": c_open_t, "direction": dec.action,
                                            "mh_features": dec.mh_features, "horizon_sec": _dur,
                                            "mh_label": (1 if _result == "win" else (0 if _result == "loss" else None))})
                        except Exception:
                            pass
                        _bal_line = f"\n💳 موجودی حساب: {bal + _profit:.2f}$" if bal is not None else ""
                        if _result == "win":
                            _block = f"✅ نتیجه: WIN\n💰 سود: +{_profit:.2f}${_bal_line}"
                        elif _result == "loss":
                            _block = f"❌ نتیجه: LOSS\n💸 ضرر: {_profit:.2f}${_bal_line}"
                        else:
                            _block = f"➖ نتیجه: DRAW (مساوی — بدون سود/ضرر){_bal_line}"
                        if _ores.get("order_id"):
                            _block += f"\n🧾 سفارش Pocket Option: {_ores['order_id']}"
                    else:
                        storage.close_paper_trade(tid, "cancelled", 0.0, 0.0, _now2)
                        _block = f"❌ سفارش ثبت نشد:\n{str(_ores.get('error') or 'خطای نامشخص')[:250]}"
                    if getattr(cfg, "self_learning", True):
                        try:
                            _mh = dec.mh_features or {}
                            journal.append_trade(build_trade_record(
                                asset=asset, market_type=_mtype, direction=dec.action,
                                entry_ts=float(c_open_t + float(dec.elapsed or 0)), entry_price=dec.entry_price,
                                buy_pressure=dec.buy_pressure, sell_pressure=dec.sell_pressure,
                                persistence=dec.pressure_persistence,
                                momentum_velocity=float(_mh.get("velocity_bps") or 0),
                                volatility=float(_mh.get("range_bps") or 0) or None,
                                candle_structure={"body_ratio": _mh.get("body_ratio"),
                                                  "upper_wick_ratio": _mh.get("upper_wick_ratio"),
                                                  "lower_wick_ratio": _mh.get("lower_wick_ratio"),
                                                  "close_position": _mh.get("close_position")},
                                payout=payout, entry_state=dec.entry_state, prob_win=dec.prob_win, ev=dec.ev,
                                scores={"call": dec.score_call, "put": dec.score_put}, reasons=dec.reasons,
                                mh_features=_mh, analysis_duration=float(dec.elapsed or 0),
                                price_path=st.get("price_hist") or [], expiration_duration=_dur,
                                expiration_ts=float(dec.target_expiry or (c_open_t + _dur)),
                                trade_result=_result if _ores.get("ok") else "cancelled"))
                        except Exception:
                            log.exception("smart journal append failed")
                    _final = format_smart_signal(
                        asset=asset, display=_asset_display(asset), direction=dec.action,
                        score=dec.score, buy_p=dec.buy_pressure, sell_p=dec.sell_pressure,
                        pressure_source=dec.pressure_source, amount=_amount, duration=_dur,
                        entry_price=dec.entry_price, entry_text=_fmt_ts(c_open_t),
                        expiry_text=_fmt_ts(int(dec.target_expiry or (c_open_t + 60))),
                        account_label=_acct_label, reasons=dec.reasons, result_block=_block)
                    try:
                        await app.bot.edit_message_text(_final, chat_id=chat_id, message_id=_msg.message_id,
                                                        reply_markup=_signal_keyboard(True))
                    except Exception:
                        try:
                            await app.bot.send_message(chat_id, _final, reply_markup=_signal_keyboard(True))
                        except Exception:
                            pass
                if _pending_opps and getattr(cfg, "self_learning", True):
                    _now_r = time.time()
                    for _k in list(_pending_opps.keys()):
                        _o = _pending_opps[_k]
                        if _now_r < float(_o.get("entry_ts") or 0) + float(cfg.opportunity_horizon_sec or 120):
                            continue
                        _o_asset = _o.get("asset")
                        _o_st = (smart_last[chat_id].get("assets") or {}).get(_o_asset) or {}
                        try:
                            journal.append_opportunity(build_opportunity_record(
                                asset=_o_asset,
                                market_type=("OTC" if str(_o_asset).endswith("_otc") else "Regular"),
                                direction=_o.get("side"), entry_ts=_o.get("entry_ts"),
                                entry_price=_o.get("entry_price"),
                                buy_pressure=_o.get("buy_pressure"), sell_pressure=_o.get("sell_pressure"),
                                persistence={"pressure_consistency": _o.get("pressure_stability"),
                                             "pressure_duration_sec": _o.get("persistence_duration_sec"),
                                             "verdicts": _o.get("persistence_verdicts")},
                                momentum_velocity=_o.get("momentum_velocity"), volatility=_o.get("volatility"),
                                candle_structure=_o.get("candle_structure"), payout=None,
                                entry_state=_o.get("entry_state"), prob_win=_o.get("prob_win"), ev=_o.get("ev"),
                                scores={"call": _o.get("score_call"), "put": _o.get("score_put")},
                                reasons=_o.get("reasons"), mh_features=_o.get("mh_features"),
                                analysis_duration=_o.get("analysis_duration"),
                                price_path=_o_st.get("price_hist") or []))
                        except Exception:
                            log.exception("smart opportunity journal failed")
                        _pending_opps.pop(_k, None)
                recorder.flush()
                if int(u.get("live_feed", 1) or 0) and time.time() - feed_last_sent >= 3:
                    feed_last_sent = time.time()
                    await _feed_send(app, chat_id, "smart", _smart_snapshot_text(chat_id))
                await asyncio.sleep(0.8)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("smart loop cycle error (ادامه می‌دهیم)")
                await asyncio.sleep(2)
    except asyncio.CancelledError:
        pass
    finally:
        if smart_tasks.get(chat_id) is asyncio.current_task():
            smart_tasks.pop(chat_id, None)
        try:
            recorder.flush()
        except Exception:
            pass
        try:
            await client.disconnect()
        except Exception:
            pass
        if chat_id not in _sniper_quiet_stop:
            _fm = (smart_last.get(chat_id) or {}).get("feed_msg")
            if _fm:
                try:
                    await asyncio.shield(app.bot.edit_message_text(
                        "⏹ تحلیل Smart Candle Pressure متوقف شد. تحلیل زنده در همین پیام بود؛ برای شروع دوباره دکمهٔ شروع را بزن.",
                        chat_id=chat_id, message_id=_fm,
                        reply_markup=_smart_keyboard(storage.get_user(chat_id), _smart_cfg(chat_id))))
                except Exception:
                    pass
        _sniper_quiet_stop.discard(chat_id)




def _live_snapshot_text(chat_id: int) -> str:
    head = "📡 تحلیل زنده\n━━━━━━━━━━━━━━━━\n"
    _sr = chat_id in sniper_tasks and not sniper_tasks[chat_id].done()
    _ar = chat_id in ai_tasks and not ai_tasks[chat_id].done()
    body = ""
    if _sr:
        last = sniper_last.get(chat_id, {}) or {}
        head += (f"🎯 Silent Sniper در حال اجراست\n"
                 f"وضعیت: {last.get('status') or '-'} | بررسی‌شده: {last.get('universe', '-')} ارز | "
                 f"هم‌جهت: {last.get('aligned', '-')} | سطح: {last.get('level') or '-'}\n")
        body = last.get("last_feed") or "⏳ اولین اسکن در حال انجام است؛ چند ثانیه صبر کن و «🔄 به‌روزرسانی» را بزن."
    elif _ar:
        last = ai_last.get(chat_id, {}) or {}
        scan = last.get("ai_scan") or {}
        _best = (scan.get("best") or {}).get("asset") or "-"
        head += (f"🤖 حالت هوش مصنوعی در حال اجراست\n"
                 f"بهترین کاندید: {_best} | کاندیدهای آماده ترید: {scan.get('candidates', '-')} | "
                 f"حداقل اعتماد AI: {scan.get('min_conf') or '-'}٪\n")
        body = last.get("last_feed") or "⏳ اولین تحلیل در حال انجام است؛ چند ثانیه صبر کن و «🔄 به‌روزرسانی» را بزن."
    elif chat_id in smart_tasks and not smart_tasks[chat_id].done():
        head += "🔥 Smart Candle Pressure در حال اجراست — فشار زندهٔ کندل در همین پیام به‌روزرسانی می‌شود.\n"
        body = _smart_snapshot_text(chat_id)
    else:
        head += "تحلیل فعالی در حال اجرا نیست.\nاز منوی اصلی «▶️ شروع ترید خودکار» را بزن و روش را انتخاب کن."
    op = storage.get_open_paper_trade(chat_id)
    tail = ""
    if op:
        tail = (f"\n\n💳 ترید باز روی حساب: {_asset_display(op.get('asset', ''))} {op.get('direction', '')} | "
                f"{float(op.get('amount') or 0):.2f}$ | ستاپ: {op.get('setup', '-')}")
    return head + ("\n" + body if body else "") + tail



def _sniper_feed_text(collected: dict, u: dict, opened_tid=None) -> str:
    _pay_part = f" | حداقل Payout فیلتر: {collected.get('min_pay')}٪" if collected.get("min_pay") else ""
    lines = [f"📡 پایش زنده — ستاپ Sniper | {_fmt_ts(time.time())}",
             f"⚡ سطح: {_level_cfg(u)[2]} | ⏱ مدت اسکن قبلی: {collected.get('duration')}s | "
             f"ارز بررسی‌شده: {collected.get('universe')} | هم‌جهت روند: {collected.get('aligned')}{_pay_part}"]
    scans_by_asset = {sc.get("asset"): sc for sc in (collected.get("scans") or [])}
    checked = collected.get("checked") or []
    if checked:
        def _sort_key(c):
            sc = scans_by_asset.get(c.get("asset"))
            score = int((sc.get("analysis") or {}).get("score") or 0) if sc else -1
            return (0 if sc else 1, -score, -(c.get("payout") or 0))
        for c in sorted(checked, key=_sort_key)[:12]:
            sc = scans_by_asset.get(c.get("asset"))
            if sc:
                res = sc.get("analysis") or {}
                if res.get("eligible"):
                    tag = "✅ مجاز ورود"
                elif res.get("display_only"):
                    tag = "👀 فقط نمایش"
                else:
                    tag = "بدون ترید"
                reason = (res.get("rejections") or [""])[0]
                line = (f"• {_asset_display(c.get('asset', ''))}: {res.get('direction') or 'NO TRADE'} | "
                        f"امتیاز {res.get('score')}/100 | {tag}")
                if reason and not res.get("eligible"):
                    line += f" — {reason}"
                lines.append(line)
            elif c.get("error"):
                lines.append(f"• {_asset_display(c.get('asset', ''))}: خطا در دریافت داده/تحلیل این ارز")
            else:
                _why = ""
                if not c.get("t5") and c.get("why5"):
                    _why += f" [M5: {c['why5']}]"
                if not c.get("t15") and c.get("why15"):
                    _why += f" [M15: {c['why15']}]"
                lines.append(f"• {_asset_display(c.get('asset', ''))}: روند M5 ‏{c.get('t5') or '—'} | "
                             f"M15 ‏{c.get('t15') or '—'} | هم‌جهت نیست — اسکن M1 نشد{_why}")
    elif scans_by_asset:
        for sc in sorted(scans_by_asset.values(), key=lambda s: (s["analysis"].get("score") or 0), reverse=True)[:8]:
            res = sc.get("analysis") or {}
            lines.append(f"• {_asset_display(sc.get('asset', ''))}: {res.get('direction') or 'NO TRADE'} | "
                         f"امتیاز {res.get('score')}/100")
    else:
        lines.append("🔍 در این دور ارزی هم‌جهت با روندِ این سطح پیدا نشد (بدون ترید).")
    if opened_tid:
        lines.append("✅ همین الان یک ترید روی حساب باز شد (پیام سیگنال بالا را ببین).")
    return "\n".join(lines)


def _ai_feed_text(rows: list, opened_asset=None) -> str:
    lines = [f"🤖 پایش زنده — تحلیل هوش مصنوعی | {_fmt_ts(time.time())}"]
    if not rows:
        lines.append("🧠 در حال تحلیل ارزها با AI... (داده بازار گرفته می‌شود)")
        return "\n".join(lines)
    for r in rows[:8]:
        if opened_asset and r.get("asset") == opened_asset:
            tag = "✅ ترید باز شد"
        elif r.get("verdict") in ("CALL", "PUT") and (r.get("conf") or 0) >= 60:
            tag = "🎯 کاندید"
        else:
            tag = "بدون ترید"
        _err = f" — ⚠️ {r.get('error')}" if r.get("error") else ""
        lines.append(f"• {_asset_display(r.get('asset', ''))}: {r.get('verdict')} | {r.get('conf_label') or 'اعتماد AI'}: {r.get('conf')}٪ | "
                     f"{r.get('provider') or '-'} | {tag}{_err}")
    return "\n".join(lines)


def _sniper_panel_text(chat_id: int, u: dict) -> str:
    bal = (sniper_last.get(chat_id, {}) or {}).get("exec_balance")
    running = (chat_id in sniper_tasks and not sniper_tasks[chat_id].done()) or \
        (chat_id in ai_tasks and not ai_tasks[chat_id].done())
    st = ("🟢 در حال تحلیل" if running else ("🟡 فعال (در انتظار اجرا)" if u.get("sniper_enabled") else "🔴 متوقف"))
    return (
        "🎯 SILENT SNIPER V1 — پنل استراتژی\n"
        "━━━━━━━━━━━━━━━━\n"
        f"وضعیت تحلیل: {st}\n"
        f"ستاپ ۱ (Liquidity Sweep): {'✅ فعال' if u.get('sniper_setup1', 1) else '❌ غیرفعال'}\n"
        f"ستاپ ۲ (Trend Compression): {'✅ فعال' if u.get('sniper_setup2', 1) else '❌ غیرفعال'}\n"
        f"⚡ سطح تحلیل: {_level_cfg(u)[2]}\n"
        f"📡 پایش زنده روی هر ارز: {'✅ روشن' if int(u.get('live_feed', 1) or 0) else '❌ خاموش'}\n"
        f"⏰ ورود دقیق سرِ کندل: {'✅ روشن' if int(u.get('timed_entry', 1) or 0) else '❌ خاموش'}\n"
        "تایم‌فریم‌ها: M1 ورودی | M5 تأیید | M15 روند\n"
        "انقضا: ثابت ۶۰ ثانیه | مارتینگل: غیرفعال | Repaint: غیرفعال\n"
        f"حداقل Payout اسکن: {max(80, int(u.get('min_payout', 90) or 80))}٪\n"
        f"💳 حساب اجرا: {'🔴 واقعی' if (u.get('exec_account') or 'demo') == 'real' else '🟢 دمو'} | "
        f"موجودی حساب: {f'{float(bal):.2f}$' if bal is not None else '-'} | "
        f"ریسک هر ترید: {float(u.get('stake_pct', 1.0) or 1.0):g}٪\n"
        "📋 اتصال داده (فریم ثبت‌شده):\n" + _slots_text(u) + "\n"
        "━━━━━━━━━━━━━━━━\n"
        "اجرا روی حساب Pocket Option شما ثبت می‌شود (دمو/واقعی طبق انتخابتان در 💰 موجودی/سرمایه)."
    )


SNIPER_LEVELS = {"strict": ("strict", 90, "🔒 سخت‌گیر (امتیاز ≥۹۰، M5+M15 هر دو)"),
                 "balanced": ("balanced", 80, "⚖️ متعادل (امتیاز ≥۸۰، M5 لازم + M15 بدون مخالفت)"),
                 "fast": ("fast", 70, "⚡ سریع (امتیاز ≥۷۰، M5 یا M15 کافی)")}


def _level_cfg(u: dict) -> tuple:
    """(trend_mode, min_score, label) سطح سخت‌گیری تحلیل از تنظیمات کاربر."""
    return SNIPER_LEVELS.get((u or {}).get("sniper_level") or "strict", SNIPER_LEVELS["strict"])


def _ai_timeout(u: dict) -> int:
    return 15 if _level_cfg(u)[0] == "fast" else 20


def _sniper_risk(chat_id: int, u: dict | None = None, balance=None) -> dict:
    now = time.time()
    today = _tehran_date(now)
    if balance is None:
        balance = (sniper_last.get(chat_id, {}) or {}).get("exec_balance")
    bal = float(balance or 0)
    uu = u or storage.get_user(chat_id)
    _pct = float(uu.get("stake_pct", 1.0) or 1.0)
    state = storage.sniper_state_today(chat_id, today, bal)
    trades = storage.paper_trades(chat_id, limit=120)
    open_t = storage.get_open_paper_trade(chat_id)
    today_trades = [t for t in trades if t.get("entry_time") and _tehran_date(t["entry_time"]) == today]
    today_pnl = sum(float(t.get("profit") or 0) for t in trades
                    if t.get("result") in ("win", "loss", "draw") and t.get("close_time")
                    and _tehran_date(t["close_time"]) == today)
    day_start = float(state.get("day_start_balance") or bal or 0)
    # رشته باخت متوالی (از جدیدترین معامله بسته‌شده)
    consec = 0
    last_loss_today = False
    for t in trades:
        if t.get("result") == "loss":
            consec += 1
            if t.get("close_time") and _tehran_date(t["close_time"]) == today:
                last_loss_today = True
        elif t.get("result") in ("win", "draw"):
            break
    out = {"ok": True, "reason": "", "balance": bal,
           "amount": round(max(1.0, bal * _pct / 100.0), 2) if bal > 0 else 0.0,
           "today_count": len(today_trades), "today_pnl": round(today_pnl, 2),
           "open_trade": open_t, "consec_losses": consec, "day_start": day_start}
    if bal <= 0:
        out.update(ok=False, reason="موجودی حساب اجرا مشخص نیست یا صفر است (اتصال/فریم را چک کن)")
    elif open_t:
        out.update(ok=False, reason="یک معامله باز وجود دارد")
    elif len(today_trades) >= 10:
        out.update(ok=False, reason="سقف ۱۰ معامله در روز پر شده است")
    elif consec >= 3 and last_loss_today:
        out.update(ok=False, reason="۳ باخت متوالی امروز؛ توقف تا فردا")
    elif day_start > 0 and today_pnl <= -0.03 * day_start:
        out.update(ok=False, reason="حد ضرر روزانه ۳٪ فعال شده است")
    elif day_start > 0 and today_pnl >= 0.05 * day_start:
        out.update(ok=False, reason="حد سود روزانه ۵٪ فعال شده است")
    else:
        last_entry = max([float(t.get("entry_time") or 0) for t in trades] + [float(state.get("last_trade_ts") or 0)])
        if last_entry and now - last_entry < 300:
            out.update(ok=False, reason="فاصله حداقل ۵ دقیقه بین معاملات رعایت نشده است")
    if out["ok"] and out["amount"] <= 0:
        out.update(ok=False, reason="مبلغ معامله با درصد ریسک تنظیم‌شده معتبر نیست")
    return out


def _make_data_client(u: dict) -> PocketClient:
    """کلاینت فقط برای گرفتن داده بازار: اول فریم دمو، وگرنه فریم واقعی."""
    demo = _creds_for(u, True)
    if demo["ssid"]:
        return PocketClient(demo["ssid"], u.get("uid", 0) or 0, True, assets=None,
                            dialect=demo["dialect"], lang=demo["lang"], auth_url=demo["auth_url"])
    real = _creds_for(u, False)
    return PocketClient(real["ssid"], u.get("uid", 0) or 0, False, assets=None,
                        dialect=real["dialect"], lang=real["lang"], auth_url=real["auth_url"],
                        region_url=real["region_url"])


def _make_exec_client(u: dict) -> PocketClient:
    """کلاینت اجرای ترید روی حساب انتخابی کاربر: دمو یا واقعی (exec_account)."""
    demo = (u.get("exec_account") or "demo") != "real"
    c = _creds_for(u, demo)
    return PocketClient(c["ssid"], u.get("uid", 0) or 0, demo, assets=None,
                        dialect=c["dialect"], lang=c["lang"], auth_url=c["auth_url"],
                        region_url=c.get("region_url", ""))


async def _htf_trends(client, asset, cache):
    now = time.time()
    ent = cache.get(asset)
    if ent and ent.get("expires", 0) > now:
        return ent["t5"], ent["t15"]
    m5_all, m15_all = await asyncio.gather(
        client.get_candles(asset, 300, 420, min_count=215, wait_seconds=8),
        client.get_candles(asset, 900, 420, min_count=215, wait_seconds=8))
    c5 = m5_all[:-1] if len(m5_all) > 1 else m5_all
    c15 = m15_all[:-1] if len(m15_all) > 1 else m15_all
    t5 = sniper.trend_for(c5, "M5")
    t15 = sniper.trend_for(c15, "M15")
    t5["_n"] = len(c5)
    t15["_n"] = len(c15)

    def _exp(cs, tf):
        if cs and cs[-1].get("time"):
            e = int(cs[-1]["time"]) + tf
            if abs(e - now) < 7200:
                return e + 10
        return now + 240

    _jit = sum(asset.encode()) % 90  # پخش‌کردن انقضای کش بین ارزها (جلوگیری از گلوگاه هم‌زمان)
    # داده ناکافی (مثلاً شروع اتصال) را طولانی کش نکن تا روندها برای چند دقیقه خالی قفل نشوند
    if len(c5) >= 215 and len(c15) >= 215:
        cache[asset] = {"t5": t5, "t15": t15, "expires": min(_exp(c5, 300), _exp(c15, 900)) + _jit}
    else:
        cache[asset] = {"t5": t5, "t15": t15, "expires": now + 20}
    return t5, t15


def _sniper_analyze_m1(item, u, t5, t15, m1_all):
    asset = item["asset"]
    if not m1_all or len(m1_all) < 75:
        return None
    closed = m1_all[:-1]
    _tmode, _mscore, _lvl = _level_cfg(u)
    res = sniper.analyze_sniper(closed, None, None, item.get("payout"),
                                trend5=t5, trend15=t15,
                                setup1=bool(u.get("sniper_setup1", 1)),
                                setup2=bool(u.get("sniper_setup2", 1)),
                                trend_mode=_tmode, min_score=_mscore)
    return {"asset": asset, "payout": item.get("payout", 0),
            "is_otc": item.get("is_otc"), "market_type": sniper.classify_market(asset, item.get("is_otc")),
            "analysis": res, "entry_candle": m1_all[-1], "closed_last": closed[-1],
            "counts": {"m1": len(m1_all)}}


async def _sniper_scan_m1(client, item, u, t5, t15):
    m1_all = await client.get_candles(item["asset"], 60, 170, min_count=80, wait_seconds=4)
    return _sniper_analyze_m1(item, u, t5, t15, m1_all)



async def _sniper_collect(client, u, cache):
    _t0 = time.time()
    min_pay = max(80, int(u.get("min_payout", 90) or 80))
    _tmode, _mscore, _lvl = _level_cfg(u)
    catalog = await client.get_asset_catalog()
    items = sorted((c for c in catalog if c.get("active") and int(c.get("payout") or 0) >= min_pay),
                   key=lambda x: x.get("payout", 0), reverse=True)[:20]
    sem = asyncio.Semaphore(6)

    async def _one(item):
        async with sem:
            entry = {"asset": item["asset"], "payout": item.get("payout", 0),
                     "t5": None, "t15": None, "aligned": False,
                     "n5": None, "n15": None, "why5": "", "why15": ""}
            _m1_task = None
            try:
                _m1_task = asyncio.create_task(client.get_candles(item["asset"], 60, 170, min_count=80, wait_seconds=4))
                t5, t15 = await _htf_trends(client, item["asset"], cache)
                entry["t5"], entry["t15"] = t5.get("direction"), t15.get("direction")
                entry["n5"], entry["n15"] = t5.get("_n"), t15.get("_n")
                entry["why5"] = _trend_why(t5, entry["n5"])
                entry["why15"] = _trend_why(t15, entry["n15"])
                _dir, _ok, *_rest = sniper._trend_gate(t5.get("direction"), t15.get("direction"), _tmode)
                entry["aligned"] = bool(_ok)
                # همه ارزها اسکن عمیق M1 می‌شوند (نه فقط هم‌جهت‌ها) تا امتیاز هر ارز دیده شود؛
                # گیت روند داخل موتور جلوی ورود نامعتبر را می‌گیرد.
                scan = _sniper_analyze_m1(item, u, t5, t15, await _m1_task)
                return entry, scan
            except Exception:
                if _m1_task is not None:
                    _m1_task.cancel()
                log.exception("sniper collect %s", item.get("asset"))
                entry["error"] = True
                return entry, None

    results = await asyncio.gather(*[_one(it) for it in items])
    checked = [e for e, _sc in results]
    aligned = sum(1 for e in checked if e.get("aligned"))
    scans = [sc for _e, sc in results if sc]
    return {"min_pay": min_pay, "universe": len(items), "aligned": aligned, "scans": scans,
            "checked": checked,
            "duration": round(time.time() - _t0, 1), "level": _lvl, "trend_mode": _tmode,
            "min_score": _mscore}


def _record_rejection(chat_id: int, scan: dict):
    res = scan.get("analysis") or {}
    if res.get("eligible"):
        return
    score = int(res.get("score") or 0)
    if score >= _level_cfg(storage.get_user(chat_id))[1]:
        storage.add_sniper_rejection(chat_id, scan["asset"], res.get("setup"), res.get("direction"),
                                     score, scan.get("payout", 0), res.get("rejections") or [])
    _last = sniper_last.setdefault(chat_id, {})
    _last["last_analysis"] = {"asset": scan["asset"], "setup": res.get("setup"),
                              "direction": res.get("direction"), "score": score,
                              "time": time.time(), "rejections": list(res.get("rejections") or []),
                              "checks": list(res.get("checks_passed") or [])}


def _entry_info(scan: dict):
    entry = scan.get("entry_candle") or {}
    conf = scan.get("closed_last") or {}
    now = time.time()
    entry_ts, delay = None, None
    et = entry.get("time")
    ct = conf.get("time")
    if et is not None and abs(int(et) - now) <= 7200:
        entry_ts = int(et)
        delay = now - entry_ts
    elif ct is not None and abs(int(ct) + 60 - now) <= 7200:
        entry_ts = int(ct) + 60
        delay = now - entry_ts
    else:
        entry_ts = int(now // 60 * 60)
    return {"entry_price": float(entry.get("open") or conf.get("close") or 0),
            "entry_ts": int(entry_ts), "delay": delay, "conf_time": int(ct) if ct else None}


def _entry_schedule(now_ts: float, timed: int):
    """زمان‌بندی ورود دقیق سرِ کندل: Auto-close دقیقاً روی مرز دقیقه.

    برمی‌گرداند: (ثانیه انتظار تا سر کندل بعد, مدت معامله, ابتدای کندل ورود)
    - timed خاموش: بدون انتظار، مدت ۶۰ ثانیه از همین لحظه.
    - timed روشن: اگر هنوز ابتدای کندل است (≤۱۵ ثانیه گذشته) همین حالا با مدتِ
      باقی‌مانده تا پایان کندل؛ وگرنه صبر تا کندل بعد و ورود سرِ آن.
    """
    boundary = int(now_ts // 60 * 60)
    if not timed:
        return 0.0, 60, boundary
    sec = now_ts - boundary
    if sec > 15:
        return (60.0 - sec), 60, boundary + 60
    return 0.0, max(5, int(round(boundary + 60 - now_ts))), boundary



def _sniper_signal_text(tr: dict, analysis: dict | None = None, result_block: str | None = None) -> str:
    direction = tr.get("direction") or (analysis or {}).get("direction") or "-"
    arrow = "🟢" if direction == "CALL" else "🔴"
    checks = []
    if analysis and analysis.get("checks_passed"):
        checks = list(analysis["checks_passed"])
    elif tr.get("reasons"):
        checks = [x for x in str(tr["reasons"]).split("\n") if x.strip()]
    pay = tr.get("payout") or (analysis or {}).get("payout") or 0
    try:
        pay_txt = f"{float(pay):g}"
    except Exception:
        pay_txt = "-"
    _title = "🤖 AI TRADE — هوش مصنوعی" if (tr.get("setup") or "") == "ai" else "🎯 SILENT SNIPER V1"
    lines = [
        _title,
        "━━━━━━━━━━━━━━━━",
        f"💱 Asset: {_asset_display(tr.get('asset',''))} ({tr.get('asset','')})",
        f"{arrow} Direction: {direction}",
        "⏱ Timeframe: M1 (تأیید M5 | روند M15)",
        "⌛ Expiration: 60s",
        f"📊 Setup Score: {int(tr.get('score') or (analysis or {}).get('score') or 0)}/100",
        f"💵 Payout: {pay_txt}%",
        f"🕐 Entry: {_fmt_ts(tr.get('entry_time'))}",
        f"🏁 Expiry: {_fmt_ts(tr.get('expiry_time'))}",
        f"💲 مبلغ ترید: {float(tr.get('amount') or 0):.2f}$ | قیمت ورود: {tr.get('entry_price')}",
        "━━━━━━━━━━━━━━━━",
    ]
    for c in checks[:10]:
        lines.append(f"✅ {c}")
    lines.append("━━━━━━━━━━━━━━━━")
    if result_block:
        lines.append(result_block)
    else:
        lines.append(f"💳 حساب اجرا: {tr.get('exec_label')}")
    return "\n".join(lines)


async def _account_balance(client, chat_id: int | None = None):
    """موجودی حساب متصل به کلاینت را می‌گیرد (عدد) و در کش وضعیت ذخیره می‌کند."""
    try:
        raw = await client.get_balance(timeout=8)
        m = re.search(r"[\d][\d,]*(\.\d+)?", str(raw or ""))
        val = float(m.group(0).replace(",", "")) if m else None
    except Exception:
        val = None
    if val is not None and chat_id:
        sniper_last.setdefault(chat_id, {})["exec_balance"] = val
    return val


def _cancel_stale_open(chat_id: int):
    """اگر از اجرای قبلی ردیف «باز» مانده بود (مثلاً قطع برق وسط سفارش)، آن را لغو می‌کند تا قفل نشود."""
    try:
        op = storage.get_open_paper_trade(chat_id)
        if op:
            storage.close_paper_trade(int(op["id"]), "cancelled", 0.0,
                                      float(op.get("entry_price") or 0), time.time())
            log.warning("ردیف بازِ قدیمی #%s لغو شد (نتیجه نامشخص)", op["id"])
    except Exception:
        pass


async def _open_account_trade(app, chat_id: int, u: dict, scan: dict, client, ai_res=None):
    """ترید را روی حساب Pocket Option کاربر (دمو/واقعی طبق exec_account) ثبت می‌کند.

    پیام سیگنال در همان چت ارسال می‌شود؛ بعد از ثبت سفارش و مشخص‌شدن نتیجه،
    نتیجه روی همان پیام ویرایش می‌شود. ردیف ترید در دیتابیس با نتیجه واقعی ذخیره می‌شود.
    """
    res = scan["analysis"]
    info = _entry_info(scan)
    if not int(u.get("timed_entry", 1) or 0) and info["delay"] is not None and info["delay"] > 45:
        storage.add_sniper_rejection(chat_id, scan["asset"], res.get("setup"), res.get("direction"),
                                     res.get("score", 0), scan.get("payout", 0),
                                     [f"Entry delay {info['delay']:.1f}s > 45s"] + list(res.get("rejections") or []))
        log.info("trade %s %s رد شد: تأخیر ورود %.1fs", chat_id, scan["asset"], info["delay"])
        return None
    bal = await _account_balance(client, chat_id)
    risk = _sniper_risk(chat_id, u, balance=bal)
    if not risk["ok"]:
        storage.add_sniper_rejection(chat_id, scan["asset"], res.get("setup"), res.get("direction"),
                                     res.get("score", 0), scan.get("payout", 0),
                                     [risk["reason"]] + list(res.get("rejections") or []))
        log.info("trade %s %s رد شد (ریسک): %s", chat_id, scan["asset"], risk["reason"])
        return None
    # 🤖 AI Gate (فقط وقتی ai_res از قبل آماده نیست؛ در حالت AI خودِ AI تصمیم گرفته)
    if ai_res is None:
        _gate_on = int(u.get("ai_gate", 1) or 0) and \
            ((u.get("main_engine") or "sniper") == "sniper" or int(u.get("ai_auto_analyze", 0) or 0))
        if _gate_on and aiclient.provider_order(u):
            try:
                _ctx0 = aiclient.context_from_analysis(scan["asset"], scan.get("payout"),
                                                       scan.get("market_type"), res, info["entry_price"])
                ai_res = await asyncio.wait_for(aiclient.analyze_signal(u, _ctx0), timeout=_ai_timeout(u))
            except Exception:
                log.exception("ai gate failed")
                ai_res = None
            if ai_res and ai_res.get("ok") and ai_res.get("verdict"):
                _vdir = (ai_res["verdict"].get("verdict") or "").upper()
                _sdir = (res.get("direction") or "").upper()
                if _vdir == "NO_TRADE" or (_vdir in ("CALL", "PUT") and _vdir != _sdir):
                    storage.add_sniper_rejection(chat_id, scan["asset"], res.get("setup"), _sdir,
                                                 res.get("score", 0), scan.get("payout", 0),
                                                 [f"AI Gate: نظر AI برابر {_vdir} بود (مخالف اسنایپر {_sdir} یا NO_TRADE) — ورود لغو شد"]
                                                 + list(res.get("rejections") or []))
                    log.info("trade %s %s با AI Gate رد شد: AI=%s Sniper=%s", chat_id, scan["asset"], _vdir, _sdir)
                    return None
    _timed = int(u.get("timed_entry", 1) or 0)
    _wait_s, _duration, _entry_boundary = _entry_schedule(time.time(), _timed)
    if _timed and info["conf_time"] is not None and (_entry_boundary - int(info["conf_time"])) > 150:
        storage.add_sniper_rejection(chat_id, scan["asset"], res.get("setup"), res.get("direction"),
                                     res.get("score", 0), scan.get("payout", 0),
                                     [f"سیگنال کهنه شد؛ ورود سرِ کندل ممکن نیست ({_entry_boundary - int(info['conf_time'])}s)"]
                                     + list(res.get("rejections") or []))
        log.info("trade %s %s رد شد: سیگنال کهنه برای ورود سرِ کندل", chat_id, scan["asset"])
        return None
    if _wait_s > 0:
        log.info("trade %s %s ورود سرِ کندل: %.0f ثانیه انتظار تا ابتدای کندل بعد", chat_id, scan["asset"], _wait_s)
        await asyncio.sleep(_wait_s)
    info["entry_ts"] = _entry_boundary
    conf_key = info["conf_time"] if info["conf_time"] is not None else info["entry_ts"]
    signal_key = f"{scan['asset']}|{res.get('setup')}|{res.get('direction')}|{conf_key}"
    tid = storage.add_paper_trade(
        chat_id, scan["asset"], res.get("direction"), res.get("setup"), res.get("score", 0),
        risk["amount"], scan.get("payout", 0), info["entry_price"], info["entry_ts"],
        info["entry_ts"] + 60, scan.get("market_type", ""), signal_key,
        list(res.get("checks_passed") or []))
    if tid is None:
        log.info("trade %s %s معامله تکراری/باز رد شد", chat_id, scan["asset"])
        return None
    storage.sniper_touch_trade(chat_id, info["entry_ts"])
    _real = (u.get("exec_account") or "demo") == "real"
    tr = {"id": tid, "asset": scan["asset"], "direction": res.get("direction"), "setup": res.get("setup"),
          "score": res.get("score", 0), "amount": risk["amount"], "payout": scan.get("payout", 0),
          "entry_price": info["entry_price"], "entry_time": info["entry_ts"],
          "expiry_time": info["entry_ts"] + 60, "market_type": scan.get("market_type", ""),
          "exec_label": "🔴 واقعی" if _real else "🟢 دمو",
          "reasons": "\n".join(res.get("checks_passed") or [])}
    text = _sniper_signal_text(tr, res)
    if ai_res is not None:
        text += "\n━━━━━━━━━━━━━━━━\n" + _ai_verdict_text(ai_res, _ai_ctx_from_scan(scan))
    elif int(u.get("ai_auto_analyze", 0) or 0) and aiclient.provider_order(u):
        text += await _ai_attach_block(u, scan)
    msg = await app.bot.send_message(chat_id, text, reply_markup=_signal_keyboard(False))
    storage.set_paper_message(tid, msg.message_id)
    sniper_last.setdefault(chat_id, {})["last_trade_id"] = tid
    log.info("trade #%s %s %s score=%s amount=%s exec=%s", tid, scan["asset"], res.get("direction"),
             res.get("score", 0), risk["amount"], tr["exec_label"])
    # ثبت سفارش واقعی روی حساب
    try:
        ores = await asyncio.wait_for(
            client.place_order(scan["asset"], risk["amount"], res.get("direction"), _duration), timeout=170)
    except Exception:
        log.exception("place_order failed/timeout")
        ores = {"ok": False, "error": "timeout یا خطای شبکه هنگام ثبت سفارش"}
    now = time.time()
    if ores.get("ok"):
        profit = round(float(ores.get("profit") or 0), 8)
        result = "win" if profit > 0 else ("loss" if profit < 0 else "draw")
        storage.close_paper_trade(tid, result, profit, 0.0, now)
        _bal_after = (bal + profit) if bal is not None else None
        _bal_line = f"\n💳 موجودی حساب: {_bal_after:.2f}$" if _bal_after is not None else ""
        if result == "win":
            block = f"✅ نتیجه: WIN\n💰 سود: +{profit:.2f}${_bal_line}"
        elif result == "loss":
            block = f"❌ نتیجه: LOSS\n💸 ضرر: {profit:.2f}${_bal_line}"
        else:
            block = f"➖ نتیجه: DRAW (مساوی — بدون سود/ضرر){_bal_line}"
        if ores.get("order_id"):
            block += f"\n🧾 سفارش Pocket Option: {ores['order_id']}"
    else:
        storage.close_paper_trade(tid, "cancelled", 0.0, 0.0, now)
        block = f"❌ سفارش ثبت نشد:\n{str(ores.get('error') or 'خطای نامشخص')[:250]}"
    final_text = _sniper_signal_text(tr, res, block)
    try:
        await app.bot.edit_message_text(final_text, chat_id=chat_id, message_id=msg.message_id,
                                        reply_markup=_signal_keyboard(True))
    except Exception:
        try:
            await app.bot.send_message(chat_id, final_text, reply_markup=_signal_keyboard(True))
        except Exception:
            pass
    return tid


async def sniper_loop(chat_id: int, app):
    u0 = storage.get_user(chat_id)
    client = _make_data_client(u0)
    exec_client = None
    data_demo = bool(_creds_for(u0, True)["ssid"])
    if client.simulation:
        await app.bot.send_message(chat_id,
            "🎯 Silent Sniper V1\\n❌ فریم auth دمو یا واقعی ثبت نشده است.\\n"
            "از دکمه «➕ اضافه کردن اکانت (SSID)» فریم را بفرست، بعد تحلیل را شروع کن.",
            reply_markup=_sniper_keyboard(storage.get_user(chat_id)))
        storage.update_user(chat_id, sniper_enabled=0)
        return
    ok = await client.connect(timeout=15 if data_demo else 25)
    if not data_demo:
        _maybe_save_region(chat_id, u0, client)
    if not ok:
        await app.bot.send_message(chat_id,
            "🎯 Silent Sniper V1\\n❌ اتصال برای دریافت داده برقرار نشد (توکن کهنه/ردشده).\\n"
            "فریم تازه بفرست و دوباره «شروع تحلیل خودکار» را بزن.",
            reply_markup=_sniper_keyboard(storage.get_user(chat_id)))
        storage.update_user(chat_id, sniper_enabled=0)
        sniper_tasks.pop(chat_id, None)
        return
    _exec_real = (u0.get("exec_account") or "demo") == "real"
    if data_demo != _exec_real:
        exec_client = client
        _cancel_stale_open(chat_id)
    else:
        exec_client = _make_exec_client(u0)
        if exec_client.simulation:
            await app.bot.send_message(chat_id,
                "🎯 Silent Sniper V1\n❌ فریم حساب اجرا ثبت نشده است؛ بدون حساب نمی‌توان ترید زد.\n"
                "از «💳 حساب اجرا و موجودی» حساب دمو یا واقعی را انتخاب و SSID آن را ثبت کن.",
                reply_markup=_sniper_keyboard(storage.get_user(chat_id)))
            storage.update_user(chat_id, sniper_enabled=0)
            sniper_tasks.pop(chat_id, None)
            try:
                await client.disconnect()
            except Exception:
                pass
            return
        _exec_ok = await exec_client.connect(timeout=25 if _exec_real else 15)
        if _exec_real:
            _maybe_save_region(chat_id, u0, exec_client)
        if not _exec_ok:
            await app.bot.send_message(chat_id,
                "🎯 Silent Sniper V1\n❌ اتصال به حساب اجرا برقرار نشد (توکن SSID کهنه یا رد شده است).\n"
                "فریم تازهٔ همان حساب را بفرست و دوباره شروع کن.",
                reply_markup=_sniper_keyboard(storage.get_user(chat_id)))
            storage.update_user(chat_id, sniper_enabled=0)
            sniper_tasks.pop(chat_id, None)
            try:
                await client.disconnect()
            except Exception:
                pass
            return
        _cancel_stale_open(chat_id)
    trend_cache: dict = {}
    sniper_last[chat_id] = {"started": time.time(), "connected": True,
                            "region": client.connected_region or "-", "data_demo": data_demo}
    await app.bot.send_message(chat_id,
        "🎯 Silent Sniper V1 شروع شد — تریدها روی حساب Pocket Option شما ثبت می‌شوند.\\n"
        f"حساب اجرا: {'🔴 واقعی' if _exec_real else '🟢 دمو'} | منبع داده: {'دمو' if data_demo else 'واقعی'} | سرور: {client.connected_region or '-'}",
        reply_markup=_sniper_keyboard(storage.get_user(chat_id)))
    sniper_last[chat_id]["feed_msg"] = None
    sniper_last[chat_id]["feed_text"] = None
    stopped_msg_sent = False
    try:
        while storage.get_user(chat_id).get("sniper_enabled"):
            try:
                u = storage.get_user(chat_id)
                if storage.get_open_paper_trade(chat_id):
                    sniper_last[chat_id]["status"] = "open_trade"
                    await asyncio.sleep(3)
                    continue
                collected = await _sniper_collect(client, u, trend_cache)
                sniper_last[chat_id].update({"time": time.time(), "universe": collected["universe"],
                                             "aligned": collected["aligned"], "min_pay": collected["min_pay"],
                                             "duration": collected.get("duration"),
                                             "level": collected.get("level"),
                                             "status": "scanning"})
                candidates = []
                for scan in collected["scans"]:
                    res = scan["analysis"]
                    if res.get("eligible"):
                        candidates.append(scan)
                    else:
                        _record_rejection(chat_id, scan)
                _opened_tid = None
                if candidates:
                    best = max(candidates, key=lambda s: (s["analysis"].get("score") or 0,
                                                          s.get("payout") or 0))
                    _opened_tid = await _open_account_trade(app, chat_id, u, best, exec_client)
                _ft = _sniper_feed_text(collected, u, _opened_tid)
                sniper_last[chat_id]["last_feed"] = _ft
                if int(u.get("live_feed", 1) or 0):
                    await _feed_send(app, chat_id, "sniper", _ft)
                await asyncio.sleep(3)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("loop cycle error (ادامه می‌دهیم)")
                await asyncio.sleep(3)
    except asyncio.CancelledError:
        pass
    finally:
        sniper_tasks.pop(chat_id, None)
        try:
            await client.disconnect()
        except Exception:
            pass
        if exec_client is not None and exec_client is not client:
            try:
                await exec_client.disconnect()
            except Exception:
                pass
        if chat_id not in _sniper_quiet_stop and not stopped_msg_sent:
            stopped_msg_sent = True
            try:
                await asyncio.shield(app.bot.send_message(
                    chat_id, "⏹ تحلیل Silent Sniper متوقف شد.",
                    reply_markup=_sniper_keyboard(storage.get_user(chat_id))))
            except Exception:
                pass
        _sniper_quiet_stop.discard(chat_id)


# ---------- ترید با هوش مصنوعی (AI Trade Mode) ----------
async def _ai_eval_asset(client, u, item):
    """یک دارایی را با داده واقعی (M1/M5/M15) برای AI می‌سازد و نظر AI را می‌گیرد."""
    asset = item["asset"]
    payout = item.get("payout", 0)
    m1, m5, m15 = await asyncio.gather(
        client.get_candles(asset, 60, 170, min_count=80, wait_seconds=3),
        client.get_candles(asset, 300, 260, min_count=200, wait_seconds=3),
        client.get_candles(asset, 900, 220, min_count=200, wait_seconds=3))
    if len(m1) < 75:
        return None
    closed = m1[:-1]
    forming = m1[-1]
    closed5 = m5[:-1] if len(m5) > 1 else m5
    closed15 = m15[:-1] if len(m15) > 1 else m15
    try:
        t5 = sniper.trend_for(closed5, "M5")
        t15 = sniper.trend_for(closed15, "M15")
    except Exception:
        t5, t15 = {"direction": None, "indicators": {}}, {"direction": None, "indicators": {}}
    cs = sniper.normalize(closed)
    closes = [c["close"] for c in cs]
    i = len(cs) - 1
    rsis = sniper.rsi_series(closes, 14)
    atrs = sniper.atr_series(cs, 14)
    adxs = sniper.adx_series(cs, 14)
    ind = {
        "price": closes[i],
        "ema20": sniper.ema_series(closes, 20)[i],
        "ema50": sniper.ema_series(closes, 50)[i],
        "ema200": sniper.ema_series(closes, 200)[i] if len(closes) >= 200 else sniper.ema_series(closes, 50)[i],
        "rsi": rsis[i], "rsi_prev": rsis[i - 1] if i >= 1 else None,
        "atr14": atrs[i], "adx_m1": adxs[i],
        "adx_m5": (t5.get("indicators") or {}).get("adx"),
        "adx_m15": (t15.get("indicators") or {}).get("adx"),
        "trend_m5": t5.get("direction"), "trend_m15": t15.get("direction"),
    }
    # پیش‌فیلتر محلی: اگر روشن باشد و امتیاز محلی اسنایپر پایین باشد،
    # اصلاً با AI تماس گرفته نمی‌شود تا سهمیه (Quota) نسوزد.
    _tmode, _mscore, _lvl = _level_cfg(u)
    local = sniper.analyze_sniper(closed, None, None, payout, trend5=t5, trend15=t15,
                                  setup1=bool(u.get("sniper_setup1", 1)),
                                  setup2=bool(u.get("sniper_setup2", 1)),
                                  trend_mode=_tmode, min_score=_mscore)
    local_score = int(local.get("score") or 0)
    if int(u.get("ai_prefilter", 1) or 0) and not (local.get("direction") in ("CALL", "PUT") and local_score >= 60):
        return {"asset": asset, "payout": payout, "skipped": True, "local_score": local_score,
                "local_direction": local.get("direction"), "conf_time": closed[-1].get("time"),
                "forming": forming, "ctx": None,
                "res": {"ok": False, "provider": "", "model": "", "verdict": None, "raw": "",
                        "error": "", "skipped": True, "local_score": local_score}}
    ctx = {
        "asset": asset, "payout": payout,
        "market_type": sniper.classify_market(asset, item.get("is_otc")),
        "direction": None, "setup": "ai", "score": None, "eligible": None,
        "checks": [], "rejections": [],
        "trend_m5": t5.get("direction"), "trend_m15": t15.get("direction"),
        "indicators": ind, "entry_price": forming.get("open"),
        "last_closes": [round(float(c["close"]), 6) for c in cs[-12:]],
        "news_status": "unavailable",
    }
    res = await aiclient.analyze_signal(u, ctx, timeout=25)
    return {"asset": asset, "payout": payout, "ctx": ctx, "res": res,
            "conf_time": closed[-1].get("time"), "forming": forming}


async def ai_trade_loop(chat_id: int, app):
    """حالت ترید با هوش مصنوعی: AI بازار را تحلیل می‌کند، سیگنال می‌فرستد و روی حساب کاربر ترید می‌زند."""
    u0 = storage.get_user(chat_id)
    client = _make_data_client(u0)
    exec_client = None
    data_demo = bool(_creds_for(u0, True)["ssid"])
    if client.simulation:
        await app.bot.send_message(chat_id,
            "🤖 حالت ترید با هوش مصنوعی\n❌ فریم auth دمو یا واقعی ثبت نشده است.\n"
            "از «➕ اضافه کردن اکانت (SSID)» فریم را بفرست، بعد شروع کن.",
            reply_markup=_ai_keyboard(storage.get_user(chat_id)))
        return
    ok = await client.connect(timeout=15 if data_demo else 25)
    if not data_demo:
        _maybe_save_region(chat_id, u0, client)
    if not ok:
        await app.bot.send_message(chat_id,
            "🤖 حالت ترید با هوش مصنوعی\n❌ اتصال برای دریافت داده برقرار نشد (توکن کهنه/ردشده). فریم تازه بفرست.",
            reply_markup=_ai_keyboard(storage.get_user(chat_id)))
        ai_tasks.pop(chat_id, None)
        return
    _exec_real = (u0.get("exec_account") or "demo") == "real"
    if data_demo != _exec_real:
        exec_client = client
        _cancel_stale_open(chat_id)
    else:
        exec_client = _make_exec_client(u0)
        if exec_client.simulation:
            await app.bot.send_message(chat_id,
                "🤖 حالت ترید با هوش مصنوعی\n❌ فریم حساب اجرا ثبت نشده است؛ بدون حساب نمی‌توان ترید زد.\n"
                "از «💳 حساب اجرا و موجودی» حساب دمو یا واقعی را انتخاب و SSID آن را ثبت کن.",
                reply_markup=_ai_keyboard(storage.get_user(chat_id)))
            storage.update_user(chat_id, ai_enabled=0)
            ai_tasks.pop(chat_id, None)
            try:
                await client.disconnect()
            except Exception:
                pass
            return
        _exec_ok = await exec_client.connect(timeout=25 if _exec_real else 15)
        if _exec_real:
            _maybe_save_region(chat_id, u0, exec_client)
        if not _exec_ok:
            await app.bot.send_message(chat_id,
                "🤖 حالت ترید با هوش مصنوعی\n❌ اتصال به حساب اجرا برقرار نشد (توکن SSID کهنه یا رد شده است).\n"
                "فریم تازهٔ همان حساب را بفرست و دوباره شروع کن.",
                reply_markup=_ai_keyboard(storage.get_user(chat_id)))
            storage.update_user(chat_id, ai_enabled=0)
            ai_tasks.pop(chat_id, None)
            try:
                await client.disconnect()
            except Exception:
                pass
            return
        _cancel_stale_open(chat_id)

    await app.bot.send_message(chat_id,

        "🤖 ترید با هوش مصنوعی شروع شد — تریدها روی حساب Pocket Option شما ثبت می‌شوند.\n"
        f"حساب اجرا: {'🔴 واقعی' if _exec_real else '🟢 دمو'} | منبع داده: {'دمو' if data_demo else 'واقعی'} | سرور: {client.connected_region or '-'}\n"
        "زمان ورود و انقضای ۶۰ ثانیه‌ای هر ترید خودکار مشخص می‌شود.",
        reply_markup=_ai_keyboard(storage.get_user(chat_id)))
    ai_last.setdefault(chat_id, {})["feed_msg"] = None
    ai_last[chat_id]["feed_text"] = None
    evaluated: dict = {}
    try:
        while True:
            try:
                u = storage.get_user(chat_id)
                if storage.get_open_paper_trade(chat_id):
                    ai_last.setdefault(chat_id, {})["ai_status"] = "open_trade"
                    await asyncio.sleep(3)
                    continue
                _quota_until = float((ai_last.get(chat_id, {}) or {}).get("quota_until") or 0)
                if _quota_until > time.time():
                    ai_last.setdefault(chat_id, {})["ai_status"] = "quota_wait"
                    await asyncio.sleep(20)
                    continue
                _bal = await _account_balance(exec_client, chat_id)
                risk = _sniper_risk(chat_id, u, balance=_bal)
                if not risk["ok"]:
                    ai_last.setdefault(chat_id, {})["ai_status"] = f"risk_stop: {risk['reason']}"
                    await asyncio.sleep(15)
                    continue
                min_pay = max(80, int(u.get("min_payout", 90) or 80))
                min_conf = int(u.get("ai_min_conf", 70) or 70)
                catalog = await client.get_asset_catalog()
                items = sorted((c for c in catalog if c.get("active") and int(c.get("payout") or 0) >= min_pay),
                               key=lambda x: x.get("payout", 0), reverse=True)[:8]
                if not items:
                    ai_last.setdefault(chat_id, {})["ai_status"] = "no_assets"
                    await asyncio.sleep(15)
                    continue
                sem = asyncio.Semaphore(4)

                async def _eval(item):
                    async with sem:
                        try:
                            r = await _ai_eval_asset(client, u, item)
                        except Exception:
                            log.exception("ai eval %s", item.get("asset"))
                            return None
                        if r and evaluated.get(r["asset"]) == r.get("conf_time"):
                            return None  # همان کندل بسته قبلاً تحلیل شده؛ تماس تکراری با AI نه
                        if r:
                            evaluated[r["asset"]] = r.get("conf_time")
                        return r

                results = await asyncio.gather(*[_eval(it) for it in items])
                cands = []
                rows = []
                best_note = None
                for r in results:
                    if not r:
                        continue
                    if r.get("skipped"):
                        rows.append({"asset": r["asset"], "verdict": "بدون تماس با AI",
                                     "conf": r.get("local_score") or 0, "conf_label": "امتیاز محلی",
                                     "provider": "پیش‌فیلتر اسنایپر", "error": ""})
                        continue
                    res, ctx = r["res"], r["ctx"]
                    v = (res.get("verdict") or {}) if res.get("ok") else {}
                    vdir = (v.get("verdict") or "").upper()
                    conf = int(v.get("confidence") or 0) if vdir in ("CALL", "PUT") else 0
                    note = {"asset": r["asset"], "verdict": vdir or "UNKNOWN", "conf": conf,
                            "provider": res.get("provider"), "time": time.time()}
                    rows.append({"asset": r["asset"], "verdict": vdir or "UNKNOWN", "conf": conf,
                                 "provider": res.get("provider"),
                                 "error": "" if res.get("ok") else str(res.get("error") or "")[:140]})
                    if not res.get("ok") and res.get("error"):
                        ai_last[chat_id]["last_error"] = str(res["error"])[:300]
                    if best_note is None or conf > best_note["conf"]:
                        best_note = note
                    if vdir in ("CALL", "PUT") and conf >= min_conf:
                        cands.append((conf, r))
                if any("429" in str((r.get("res") or {}).get("error") or "") for r in results if r):
                    ai_last.setdefault(chat_id, {})["quota_until"] = time.time() + 180
                ai_last.setdefault(chat_id, {})["ai_scan"] = {
                    "time": time.time(), "universe": len(items), "best": best_note,
                    "candidates": len(cands), "min_conf": min_conf}
                ai_last[chat_id]["ai_status"] = "scanning"
                _opened_asset = None
                if cands:
                    cands.sort(key=lambda x: x[0], reverse=True)
                    conf, r = cands[0]
                    res, ctx = r["res"], r["ctx"]
                    v = res["verdict"]
                    vdir = (v.get("verdict") or "").upper()
                    forming = r["forming"] or {}
                    et = forming.get("time")
                    now = time.time()
                    entry_ts = int(et) if (et is not None and abs(int(et) - now) <= 7200) else int(now // 60 * 60)
                    entry_price = float(forming.get("open") or 0)
                    _timed_ai = int(u.get("timed_entry", 1) or 0)
                    _wait_ai, _dur_ai, _entry_b_ai = _entry_schedule(time.time(), _timed_ai)
                    if _wait_ai > 0:
                        await asyncio.sleep(_wait_ai)
                    entry_ts = _entry_b_ai
                    reasons = [f"AI verdict: {vdir} (confidence {conf})", str(v.get("summary_fa") or "")]
                    reasons += [str(x) for x in (v.get("reasons_fa") or [])]
                    signal_key = f"{r['asset']}|ai|{vdir}|{r.get('conf_time')}"
                    tid = storage.add_paper_trade(
                        chat_id, r["asset"], vdir, "ai", conf, risk["amount"], r["payout"],
                        entry_price, entry_ts, entry_ts + 60, ctx.get("market_type", ""),
                        signal_key, [x for x in reasons if x])
                    if tid:
                        storage.sniper_touch_trade(chat_id, entry_ts)
                        tr = {"id": tid, "asset": r["asset"], "direction": vdir, "setup": "ai",
                              "score": conf, "amount": risk["amount"], "payout": r["payout"],
                              "entry_price": entry_price, "entry_time": entry_ts,
                              "expiry_time": entry_ts + 60, "market_type": ctx.get("market_type", ""),
                              "exec_label": "🔴 واقعی" if (u.get("exec_account") or "demo") == "real" else "🟢 دمو",
                              "reasons": "\n".join([x for x in reasons if x])}
                        text = _sniper_signal_text(tr, None)
                        text += "\n━━━━━━━━━━━━━━━━\n" + _ai_verdict_text(res, ctx)
                        msg = await app.bot.send_message(chat_id, text, reply_markup=_signal_keyboard(False))
                        storage.set_paper_message(tid, msg.message_id)
                        ai_last[chat_id]["last_verdict"] = res
                        ai_last[chat_id]["ai_status"] = "trade_opened"
                        log.info("ai trade #%s %s %s conf=%s", tid, r["asset"], vdir, conf)
                        _opened_asset = r["asset"]
                        try:
                            _bal0 = (sniper_last.get(chat_id, {}) or {}).get("exec_balance")
                            _ores = await asyncio.wait_for(
                                exec_client.place_order(r["asset"], risk["amount"], vdir, _dur_ai), timeout=170)
                        except Exception:
                            log.exception("ai place_order failed/timeout")
                            _ores = {"ok": False, "error": "timeout یا خطای شبکه هنگام ثبت سفارش"}
                        _now = time.time()
                        if _ores.get("ok"):
                            _profit = round(float(_ores.get("profit") or 0), 8)
                            _result = "win" if _profit > 0 else ("loss" if _profit < 0 else "draw")
                            storage.close_paper_trade(tid, _result, _profit, 0.0, _now)
                            _bal_line = f"\n💳 موجودی حساب: {_bal0 + _profit:.2f}$" if _bal0 is not None else ""
                            if _result == "win":
                                _block = f"✅ نتیجه: WIN\n💰 سود: +{_profit:.2f}${_bal_line}"
                            elif _result == "loss":
                                _block = f"❌ نتیجه: LOSS\n💸 ضرر: {_profit:.2f}${_bal_line}"
                            else:
                                _block = f"➖ نتیجه: DRAW (مساوی — بدون سود/ضرر){_bal_line}"
                            if _ores.get("order_id"):
                                _block += f"\n🧾 سفارش Pocket Option: {_ores['order_id']}"
                        else:
                            storage.close_paper_trade(tid, "cancelled", 0.0, 0.0, _now)
                            _block = f"❌ سفارش ثبت نشد:\n{str(_ores.get('error') or 'خطای نامشخص')[:250]}"
                        _final = text + "\n━━━━━━━━━━━━━━━━\n" + _block
                        try:
                            await app.bot.edit_message_text(_final, chat_id=chat_id, message_id=msg.message_id,
                                                            reply_markup=_signal_keyboard(True))
                        except Exception:
                            try:
                                await app.bot.send_message(chat_id, _final, reply_markup=_signal_keyboard(True))
                            except Exception:
                                pass
                _ft_ai = _ai_feed_text(rows, _opened_asset)
                ai_last.setdefault(chat_id, {})["last_feed"] = _ft_ai
                if int(u.get("live_feed", 1) or 0):
                    await _feed_send(app, chat_id, "ai", _ft_ai)
                await asyncio.sleep(12)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("loop cycle error (ادامه می‌دهیم)")
                await asyncio.sleep(3)
    except asyncio.CancelledError:
        pass
    finally:
        ai_tasks.pop(chat_id, None)
        try:
            await client.disconnect()
        except Exception:
            pass
        if exec_client is not None and exec_client is not client:
            try:
                await exec_client.disconnect()
            except Exception:
                pass


def _format_report(rep: dict, title: str, note: str | None = None) -> str:
    fa_status = {"insufficient": "نمونه ناکافی", "low": "نمونه کم (احتیاط)", "ok": "قابل اتکا"}
    lines = [title, "━━━━━━━━━━━━━━━━",
             f"Total Trades: {rep.get('total', 0)} | Wins: {rep.get('wins', 0)} | Losses: {rep.get('losses', 0)} | Draws: {rep.get('draws', 0)}",
             f"Win Rate: {rep.get('winrate', 0)}٪ | Net Profit: {rep.get('net_profit', 0):+.2f}$",
             f"Expected Value/trade: {rep.get('expected_value', 0):+.4f}$ | Profit Factor: {rep.get('profit_factor')}",
             f"Max Drawdown: {rep.get('max_drawdown', 0)}$ | Max Losing Streak: {rep.get('max_losing_streak', 0)}",
             f"Break-even Win Rate: {rep.get('break_even_winrate')}٪ | CI95 WinRate: {rep.get('ci95_winrate')}",
             f"وضعیت نمونه: {fa_status.get(rep.get('sample_status', ''), rep.get('sample_status', '-'))}"]
    if rep.get("best_hours"):
        bh = rep["best_hours"][0]
        lines.append(f"بهترین ساعت (تهران): {bh.get('hour')}:00 — {bh.get('n')} معامله، سود {bh.get('net_profit'):+.2f}$")
    if rep.get("by_setup"):
        lines.append("📊 بر اساس ستاپ:")
        for k, v in rep["by_setup"].items():
            lines.append(f"• {k}: {v['total']} معامله | وین‌ریت {v['winrate']}٪ | {v['net_profit']:+.2f}$")
    if rep.get("by_asset"):
        lines.append("💱 بر اساس دارایی:")
        for k, v in list(rep["by_asset"].items())[:8]:
            lines.append(f"• {_asset_display(k)}: {v['total']} معامله | وین‌ریت {v['winrate']}٪ | {v['net_profit']:+.2f}$")
    if rep.get("splits"):
        lines.append("🧪 تفکیک زمانی (Train/Validation/Test):")
        for k, v in rep["splits"].items():
            lines.append(f"• {k}: {v['total']} معامله | وین‌ریت {v['winrate']}٪ | {v['net_profit']:+.2f}$")
    if note:
        lines.append(note)
    return "\n".join(lines)


def _paper_stats_text(chat_id: int) -> str:
    u = storage.get_user(chat_id)
    trades = [t for t in storage.paper_trades(chat_id, limit=500)
              if t.get("result") in ("win", "loss", "draw")]
    if not trades:
        return ("📈 آمار معاملات Silent Sniper\n\nهنوز معامله بسته‌شده‌ای ثبت نشده است.\n"
                "تحلیل خودکار را از پنل استراتژی شروع کن.")
    _bal0 = (sniper_last.get(chat_id, {}) or {}).get("exec_balance")
    rep = sniper.performance_report(trades, float(_bal0 or u.get("paper_initial_balance", 1000.0) or 1000.0))
    return _format_report(rep, "📈 آمار معاملات Silent Sniper")


async def _run_backtest_job(chat_id: int, msg_id: int, app):
    if chat_id in _backtest_running:
        return
    _backtest_running.add(chat_id)
    try:
        u = storage.get_user(chat_id)
        client = _make_data_client(u)
        if client.simulation:
            await app.bot.edit_message_text(
                "🔬 بک‌تست\n❌ فریم auth دمو یا واقعی ثبت نشده است؛ داده واقعی برای بک‌تست لازم است.",
                chat_id=chat_id, message_id=msg_id, reply_markup=_sniper_keyboard(u))
            return
        data_demo = bool(_creds_for(u, True)["ssid"])
        ok = await client.connect(timeout=15 if data_demo else 25)
        if not data_demo:
            _maybe_save_region(chat_id, u, client)
        if not ok:
            await app.bot.edit_message_text(
                "🔬 بک‌تست\n❌ اتصال برقرار نشد (توکن کهنه/ردشده). فریم تازه بفرست.",
                chat_id=chat_id, message_id=msg_id, reply_markup=_sniper_keyboard(u))
            return
        catalog = await client.get_asset_catalog()
        items = sorted((c for c in catalog if c.get("active") and int(c.get("payout") or 0) >= 80),
                       key=lambda x: x.get("payout", 0), reverse=True)[:3]
        if not items:
            await app.bot.edit_message_text(
                "🔬 بک‌تست\n❌ دارایی فعالی با Payout حداقل ۸۰٪ در کاتالوگ پیدا نشد.",
                chat_id=chat_id, message_id=msg_id, reply_markup=_sniper_keyboard(u))
            await client.disconnect()
            return
        all_trades, metas = [], {}
        initial = float(u.get("paper_initial_balance", 1000.0) or 1000.0)
        for item in items:
            asset = item["asset"]
            payout = float(item.get("payout") or 0)
            m1 = await client.get_candles(asset, 60, 2000, min_count=300, wait_seconds=6)
            m5 = await client.get_candles(asset, 300, 1200, min_count=260, wait_seconds=6)
            m15 = await client.get_candles(asset, 900, 800, min_count=230, wait_seconds=6)
            trades, meta = sniper.backtest_asset(
                asset, m1[:-1] if len(m1) > 1 else m1, m5[:-1] if len(m5) > 1 else m5,
                m15[:-1] if len(m15) > 1 else m15, payout, initial_balance=initial,
                setup1=bool(u.get("sniper_setup1", 1)), setup2=bool(u.get("sniper_setup2", 1)))
            all_trades.extend(trades)
            metas[asset] = {**meta, "payout": payout,
                            "market": sniper.classify_market(asset, item.get("is_otc"))}
        rep = sniper.performance_report(all_trades, initial, data_meta={
            "assets": metas, "payout_approx": True,
            "note": "Payout فعلی کاتالوگ به‌عنوان تقریب تاریخی استفاده شد؛ داده فقط به اندازه حافظه سرور"})
        storage.save_backtest_report(chat_id, rep)
        text = _format_report(rep, "🔬 نتیجه بک‌تست Silent Sniper V1",
                              "⚠️ این نتیجه روی داده موجود سرور است و Payout تاریخی تقریبی است؛ گذشته تضمین آینده نیست.")
        try:
            await app.bot.edit_message_text(text, chat_id=chat_id, message_id=msg_id,
                                            reply_markup=_sniper_keyboard(storage.get_user(chat_id)))
        except Exception:
            await app.bot.send_message(chat_id, text, reply_markup=_sniper_keyboard(storage.get_user(chat_id)))
        await client.disconnect()
    except Exception:
        log.exception("backtest job %s failed", chat_id)
        try:
            await app.bot.send_message(chat_id, "🔬 بک‌تست ناموفق بود؛ لاگ سرور را بررسی کن.",
                                       reply_markup=_sniper_keyboard(storage.get_user(chat_id)))
        except Exception:
            pass
    finally:
        _backtest_running.discard(chat_id)



# ---------- هوش مصنوعی (AI) — Google AI Studio / OpenRouter ----------
ai_last: dict[int, dict] = {}


def _ai_status_text(u: dict, chat_id: int) -> str:
    keys = aiclient.resolve_keys(u)
    models = aiclient.models_for(u)
    pref = (u.get("ai_provider") or "auto")
    pref_fa = {"auto": "خودکار (اول Gemini، در صورت خطا OpenRouter)",
               "google": "فقط Google AI Studio (Gemini)",
               "openrouter": "فقط OpenRouter"}.get(pref, pref)
    def line(prov, name):
        k, src = keys[prov]
        st = f"✅ {_mask_token(k)} ({'داخل ربات' if src == 'bot' else 'از ENV سرور'})" if k else "❌ ثبت نشده"
        return f"{name}: {st} | مدل: {models[prov]}"
    lines = [
        "🤖 هوش مصنوعی — تحلیل سیگنال ارز",
        "━━━━━━━━━━━━━━━━",
        line("google", "🔵 Google AI Studio (Gemini)"),
        line("openrouter", "🟠 OpenRouter"),
        f"سرویس فعال: {pref_fa}",
        f"تحلیل خودکار AI روی سیگنال‌های اسنایپر: {'✅ روشن' if int(u.get('ai_auto_analyze', 0) or 0) else '❌ خاموش'}",
        f"🧠 AI Gate (نظر AI در تصمیم ورود): {'✅ روشن — NO_TRADE یا خلاف جهت یعنی بدون ترید' if int(u.get('ai_gate', 1) or 0) else '❌ خاموش'}",
        f"🎯 حداقل اعتماد AI برای باز کردن ترید (حالت AI): {int(u.get('ai_min_conf', 70) or 70)}٪",
        f"🔍 پیش‌فیلتر محلی قبل از تماس با AI: {'✅ روشن (فقط امتیاز محلی ≥۶۰ به AI می‌رسد)' if int(u.get('ai_prefilter', 1) or 0) else '❌ خاموش (همه ارزها مستقیم به AI)'}",
    ]
    tests = (ai_last.get(chat_id, {}) or {}).get("tests") or {}
    for prov, name in (("google", "Gemini"), ("openrouter", "OpenRouter")):
        t = tests.get(prov)
        if t:
            lines.append(f"📡 آخرین تست {name}: {'✅ موفق' if t.get('ok') else '❌ ناموفق'} "
                         f"در {t.get('latency')}s | {_fmt_ts(t.get('time'))}"
                         + ("" if t.get("ok") else f" — {str(t.get('error') or '')[:120]}"))
    _le = (ai_last.get(chat_id, {}) or {}).get("last_error")
    if _le:
        lines.append(f"⚠️ آخرین خطای AI هنگام تحلیل: {_le[:180]}")
    _scan = (ai_last.get(chat_id, {}) or {}).get("ai_scan") or {}
    if _scan:
        _best = _scan.get("best") or {}
        lines.append(f"🤖 آخرین اسکن حالت AI: {_fmt_ts(_scan.get('time'))} | دارایی بررسی‌شده: {_scan.get('universe')} | "
                     f"بهترین نظر: {_best.get('asset') or '-'} {_best.get('verdict') or '-'} ({_best.get('conf') or 0}٪) | "
                     f"کاندید ترید: {_scan.get('candidates')}")
    lines.append("دکمه «🧠 تحلیل سیگنال فعلی با AI» از داده واقعی آخرین اسکن اسنایپر استفاده می‌کند.")
    lines.append("⚠️ خروجی AI نظر تحلیلی است؛ امتیاز/اعتماد آن احتمال برد نیست و سیگنال قطعی محسوب نمی‌شود.")
    return "\n".join(lines)


def _ai_keyboard(u: dict) -> InlineKeyboardMarkup:
    pref = (u.get("ai_provider") or "auto")
    models = aiclient.models_for(u)
    auto_on = int(u.get("ai_auto_analyze", 0) or 0)
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📡 تست اتصال Gemini", callback_data="ai_test_google"),
         InlineKeyboardButton("📡 تست اتصال OpenRouter", callback_data="ai_test_openrouter")],
        [InlineKeyboardButton("🔑 کلید Google AI Studio", callback_data="ai_set_google"),
         InlineKeyboardButton("🔑 کلید OpenRouter", callback_data="ai_set_openrouter")],
        [InlineKeyboardButton("🗑 حذف کلید Gemini", callback_data="ai_del_google"),
         InlineKeyboardButton("🗑 حذف کلید OpenRouter", callback_data="ai_del_openrouter")],
        [InlineKeyboardButton(f"{'✅ ' if pref == 'auto' else ''}🤖 خودکار", callback_data="ai_prov_auto"),
         InlineKeyboardButton(f"{'✅ ' if pref == 'google' else ''}Gemini", callback_data="ai_prov_google"),
         InlineKeyboardButton(f"{'✅ ' if pref == 'openrouter' else ''}OpenRouter", callback_data="ai_prov_or")],
        [InlineKeyboardButton(f"مدل Gemini: {models['google']} ↻", callback_data="ai_model_google"),
         InlineKeyboardButton(f"مدل OpenRouter: {models['openrouter']} ↻", callback_data="ai_model_or")],
        [InlineKeyboardButton("✏️ اسم مدل Gemini را خودم می‌نویسم", callback_data="ai_setmodel_google"),
         InlineKeyboardButton("✏️ اسم مدل OpenRouter را خودم می‌نویسم", callback_data="ai_setmodel_or")],
        [InlineKeyboardButton("🧠 تحلیل سیگنال فعلی با AI", callback_data="ai_analyze")],
        [InlineKeyboardButton(f"تحلیل خودکار AI روی سیگنال‌ها: {'✅ روشن' if auto_on else '❌ خاموش'}",
                              callback_data="ai_auto")],
        [InlineKeyboardButton(f"🧠 AI Gate در ورود: {'✅ روشن' if int(u.get('ai_gate', 1) or 0) else '❌ خاموش'}",
                              callback_data="ai_gate")],
        [InlineKeyboardButton(f"🎯 حداقل اعتماد AI برای ترید: {int(u.get('ai_min_conf', 70) or 70)}٪ ↻",
                              callback_data="ai_minconf")],
        [InlineKeyboardButton(f"🔍 پیش‌فیلتر محلی (صرفه‌جویی سهمیه): {'✅ روشن' if int(u.get('ai_prefilter', 1) or 0) else '❌ خاموش'}",
                              callback_data="ai_prefilter")],
        [InlineKeyboardButton("🎯 پنل Silent Sniper", callback_data="sniper_panel"),
         InlineKeyboardButton("🏠 منوی اصلی", callback_data="back")],
    ])


def _ai_ctx_from_scan(scan: dict) -> dict:
    entry = scan.get("entry_candle") or {}
    return aiclient.context_from_analysis(scan.get("asset", ""), scan.get("payout"),
                                          scan.get("market_type"), scan.get("analysis") or {},
                                          entry.get("open"))


def _ai_ctx_from_last(la: dict) -> dict:
    a = dict(la)
    if not a.get("checks_passed") and a.get("checks"):
        a["checks_passed"] = a.get("checks")
    return aiclient.context_from_analysis(a.get("asset", ""), a.get("payout"), a.get("market_type"),
                                          a, a.get("entry_price"))


def _ai_verdict_text(res: dict, ctx: dict) -> str:
    head = (f"🤖 تحلیل AI ({res.get('provider') or '-'} | {res.get('model') or '-'})\n"
            f"دارایی: {_asset_display(ctx.get('asset', ''))} | امتیاز موتور: {ctx.get('score')}/100 | "
            f"جهت موتور: {ctx.get('direction') or 'NO TRADE'}")
    if not res.get("ok"):
        return head + f"\n⚠️ تحلیل AI در دسترس نبود — UNKNOWN\nخطا: {str(res.get('error') or '')[:250]}"
    v = res.get("verdict") or {}
    verdict = v.get("verdict") or "-"
    arrow = {"CALL": "🟢 CALL", "PUT": "🔴 PUT", "NO_TRADE": "⚪ NO TRADE"}.get(verdict, verdict)
    lines = [head, f"نتیجه AI: {arrow} | هم‌خوانی تحلیل: {v.get('confidence')}/100 "
                   f"(احتمال برد نیست) | زمان پاسخ: {res.get('latency')}s",
             f"📝 {v.get('summary_fa') or '-'}"]
    for r in (v.get("reasons_fa") or [])[:5]:
        lines.append(f"• {r}")
    for r in (v.get("risks_fa") or [])[:3]:
        lines.append(f"⚠️ ریسک: {r}")
    return "\n".join(lines)


async def _ai_attach_block(u: dict, scan: dict) -> str:
    """برای ضمیمه‌کردن نظر AI به پیام سیگنال آزمایشی (فقط وقتی کاربر روشن کرده باشد)."""
    try:
        ctx_ai = _ai_ctx_from_scan(scan)
        res = await asyncio.wait_for(aiclient.analyze_signal(u, ctx_ai), timeout=_ai_timeout(u))
        return "\n━━━━━━━━━━━━━━━━\n" + _ai_verdict_text(res, ctx_ai)
    except Exception:
        log.exception("ai attach failed")
        return "\n━━━━━━━━━━━━━━━━\n🤖 تحلیل AI: در دسترس نبود — UNKNOWN"


# ---------- دکمه‌ها ----------
async def safe_edit(q, text: str, **kwargs):
    """ویرایش پیام بدون خطای «Message is not modified»."""
    try:
        await q.edit_message_text(text, **kwargs)
    except Exception as e:
        if "not modified" in str(e).lower():
            # همان محتوا؛ نیازی به ویرایش نیست
            return
        try:
            await q.message.reply_text(text, **kwargs)
        except Exception:
            log.exception("safe_edit failed")


async def on_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    chat_id = q.message.chat_id
    u = storage.get_user(chat_id)
    d = q.data

    if d == "toggle_auto":
        _classic_run = chat_id in tasks and not tasks[chat_id].done()
        _sniper_run = chat_id in sniper_tasks and not sniper_tasks[chat_id].done()
        _ai_run = chat_id in ai_tasks and not ai_tasks[chat_id].done()
        _smart_run = chat_id in smart_tasks and not smart_tasks[chat_id].done()
        _copy_run = chat_id in copy_tasks and not copy_tasks[chat_id].done()
        if _classic_run or _sniper_run or _ai_run or _smart_run or _copy_run or u["auto_trade"]:
            storage.update_user(chat_id, auto_trade=0, sniper_enabled=0)
            _sniper_quiet_stop.add(chat_id)
            if _classic_run:
                tasks[chat_id].cancel()
            if _sniper_run:
                sniper_tasks[chat_id].cancel()
            if _ai_run:
                ai_tasks[chat_id].cancel()
            if _smart_run:
                smart_tasks[chat_id].cancel()
            if _copy_run:
                copy_tasks[chat_id].cancel()
            await safe_edit(q, "⏸ ترید خودکار متوقف شد.", reply_markup=main_menu(storage.get_user(chat_id)))
        else:
            # انتخاب روش ترید: با ستاپ یا با هوش مصنوعی (هر دو روی حساب اجرا)
            _mode_kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("🎯 ترید با ستاپ‌های Silent Sniper", callback_data="mode_setup")],
                [InlineKeyboardButton("🤖 ترید با هوش مصنوعی", callback_data="mode_ai")],
                [InlineKeyboardButton("🔥 Smart — فشار زندهٔ کندل (دمو)", callback_data="mode_smart")],
                [InlineKeyboardButton("📋 کپی سیگنال Pocket (Signals)", callback_data="mode_copy")],
                [InlineKeyboardButton("🏠 انصراف", callback_data="back")],
            ])
            _cur_mode = "هوش مصنوعی 🤖" if (u.get("trade_mode") or "setup") == "ai" else "ستاپ‌های Sniper 🎯"
            await safe_edit(q,
                "▶️ شروع ترید خودکار\n━━━━━━━━━━━━━━━━\n"
                "با کدام روش ترید کنم؟\n"
                f"روش فعلی ذخیره‌شده: {_cur_mode}\n\n"
                "🎯 ستاپ: قوانین Silent Sniper (دو ستاپ) سیگنال می‌دهد و نظر AI هم در تصمیم ورود لحاظ می‌شود.\n"
                "🤖 هوش مصنوعی: خودِ AI بازار را تحلیل می‌کند، جهت ترید را مشخص می‌کند و سیگنال می‌فرستد.\n\n"
                "🔥 Smart فشار زنده: فشار خرید/فروش کندل لحظه‌به‌لحظه؛ سمت غالب (خرید بیشتر ← CALL، فروش بیشتر ← PUT) روی دمو ترید می‌شود و تحلیل زنده در همین پیام نمایش داده می‌شود.\n"
                "در دو روش اول زمان ورود و انقضای ۶۰ ثانیه‌ای خودکار تعیین و در پیام سیگنال (ساعت تهران) نوشته می‌شود.",
                reply_markup=_mode_kb)

    elif d == "timed_toggle":
        storage.update_user(chat_id, timed_entry=0 if int(u.get("timed_entry", 1) or 0) else 1)
        uu = storage.get_user(chat_id)
        await safe_edit(q,
            f"⏰ تایم شناور (Auto-close سرِ کندل): {'✅ روشن شد' if int(uu.get('timed_entry', 1) or 0) else '❌ خاموش شد'}.\n"
            "روشن: ورود سرِ ابتدای کندل بعدی و بسته‌شدن دقیقاً روی مرز دقیقه؛ دقیق ولی ممکن است تا یک دقیقه دیرتر وارد شود.\n"
            "خاموش: ورود فوری با انقضای ثابت ۶۰ ثانیه از لحظهٔ ورود.",
            reply_markup=main_menu(uu))
        try:
            await q.answer()
        except Exception:
            pass

    elif d == "live_screen":
        _txt = _live_snapshot_text(chat_id)
        await safe_edit(q, _txt, reply_markup=_live_keyboard())
        try:
            await q.answer()
        except Exception:
            pass

    elif d == "live_refresh":
        await safe_edit(q, _live_snapshot_text(chat_id), reply_markup=_live_keyboard())
        try:
            await q.answer()
        except Exception:
            pass


    elif d == "switch_mode":
        if u["is_demo"]:
            ctx.user_data["step"] = "real_confirm"
            await safe_edit(q, 
                "🔴 سوییچ به اکانت واقعی\n\n"
                "این یعنی پول واقعی‌ات ترید می‌شود و ممکن است ضرر کنی.\n"
                "برای تأیید، دقیقاً بنویس: REAL\n"
                "برای انصراف: /cancel")
        else:
            storage.update_user(chat_id, is_demo=1, auto_trade=0)
            if chat_id in tasks:
                tasks[chat_id].cancel()
            await safe_edit(q, "🟢 برگشتی به اکانت دمو.", reply_markup=main_menu(storage.get_user(chat_id)))

    elif d == "stats":
        lines = ["📊 آمار تریدها:"]
        for mode, label in [("demo", "🟢 دمو"), ("real", "🔴 واقعی")]:
            st = storage.stats(chat_id, mode)
            if st["total"]:
                lines.append(
                    f"\n{label}\n"
                    f"کل: {st['total']} | برد: {st['wins']} | باخت: {st['losses']}\n"
                    f"وین‌ریت: {st['winrate']}٪ | سود خالص: {st['profit']:+.2f}$")
            else:
                lines.append(f"\n{label}\nهنوز تریدی ثبت نشده.")
        lines.append("\n➕ برای دیدن جزئیات هر ارز: دکمه «آمار به تفکیک ارز»")
        await safe_edit(q, "\n".join(lines), reply_markup=main_menu(u))

    elif d == "stats_asset":
        rows = storage.stats_by_asset(chat_id)
        txt = "📈 به تفکیک ارز:\n" + ("\n".join(
            f"• {r['asset']}: {r['n']} ترید | وین‌ریت {r['winrate']}٪ | {r['profit']:+.2f}$" for r in rows)
            or "هنوز تریدی ثبت نشده.")
        await safe_edit(q, txt, reply_markup=main_menu(u))

    elif d == "history":
        rows = storage.recent_trades(chat_id, 10)
        txt = "📜 آخرین تریدها:\n" + ("\n".join(
            f"{'✅' if r['result']=='win' else '❌' if r['result']=='loss' else '⏳'} "
            f"{r['asset']} {r['direction']} | {r['profit']:+.2f}$ ({r['mode']})" for r in rows)
            or "هنوز تریدی نیست.")
        await safe_edit(q, txt, reply_markup=main_menu(u))

    elif d == "scan_now":
        await safe_edit(q, "🔍 در حال اسکن ارزهای با payout بالا... ممکن است کمی طول بکشد.")
        mode_label = "🟢 دمو" if u["is_demo"] else "🔴 واقعی"
        min_pay = int(u.get("min_payout", 90) or 0)
        client = _make_client(u, assets=None)
        ok = await client.connect(timeout=25 if not u["is_demo"] else 15)
        _maybe_save_region(chat_id, u, client)
        if client.simulation:
            conn = "⚠️ شبیه‌سازی — SSID/UID متصل نیست (کندل‌ها مصنوعی‌اند)"
        elif ok:
            conn = "✅ اتصال به Pocket Option برقرار است"
        else:
            conn = "❌ اتصال برقرار نشد (توکن کهنه/ردشده — فریم auth تازه بفرست)"
        results = []
        if ok:
            results = await client.scan_assets(timeframe=60, count=60,
                                               min_confidence=u["min_confidence"],
                                               min_payout=min_pay)
        await client.disconnect()
        lines = [f"🔍 اسکن خودکار — حالت {mode_label}", conn,
                 f"فیلتر payout: {('≥' + str(min_pay) + '٪') if min_pay else 'همه ارزها'}",
                 f"ارز بررسی‌شده: {len(results)}", ""]
        candidates = [r for r in results if r.get("signal")]
        shown = candidates[:10] if candidates else results[:5]
        if shown:
            lines.append("🏆 بهترین سیگنال‌ها:" if candidates else "نزدیک‌ترین‌ها (بدون سیگنال کافی):")
            for r in shown:
                payout = f"{r['payout']}٪" if r.get("payout") else "-"
                lines.append(f"• {r['asset']}: {r.get('signal') or 'بدون سیگنال'} | اطمینان {r.get('confidence', 0)}٪ | payout {payout}")
        else:
            lines.append("داده‌ای از بازار نیامد (اتصال یا کندل کافی نیست).")
        lines.append(f"\nحد نصاب اطمینان: {u['min_confidence']}٪ — ترید خودکار بهترین مورد را می‌زند.")
        await safe_edit(q, "\n".join(lines), reply_markup=main_menu(storage.get_user(chat_id)))

    elif d == "balance":
        mode_label = "🟢 دمو" if u["is_demo"] else "🔴 واقعی"
        if not u.get("uid"):
            await safe_edit(q,
                "💰 بالانس‌ها\n\n"
                "⚠️ اکانتی متصل نیست!\n"
                "دکمه «➕ اضافه کردن اکانت (SSID)» را بزن و فریم auth را بفرست.",
                reply_markup=main_menu(u))
            return
        await safe_edit(q, "💰 در حال دریافت بالانس دمو و واقعی... ممکن است تا یک دقیقه طول بکشد (اتصال دمو + پیدا کردن سرور واقعی).")
        try:
            balances = await asyncio.wait_for(
                PocketClient.fetch_all_balances(
                    uid=int(u["uid"]),
                    demo_creds=_creds_for(u, True),
                    real_creds=_creds_for(u, False)), timeout=60)
        except asyncio.TimeoutError:
            await safe_edit(q,
                "💰 بالانس‌ها\n\n"
                "⏱️ دریافت بالانس طول کشید و سرور جواب نداد.\n"
                "فریم‌های دمو و واقعی را تازه بگیر و دوباره بفرست (توکن‌ها زود کهنه می‌شوند).",
                reply_markup=main_menu(storage.get_user(chat_id)))
            return
        _reg = balances.get("_real_region") or ""
        if _reg and _reg != (u.get("real_region") or ""):
            storage.update_user(chat_id, real_region=_reg)
        _ok = any(str(balances.get(k, ""))[:1].isdigit() for k in ("demo", "real"))
        conn_line = ("✅ اتصال برقرار شد" if _ok else
                     "❌ احراز هویت نشد — فریم‌ها را تازه بگیر و دوباره بفرست")
        await safe_edit(q,
            "💰 بالانس‌ها\n\n"
            f"🟢 دمو: {balances.get('demo')}\n"
            f"🔴 واقعی: {balances.get('real')}\n\n"
            f"حالت فعلی ربات: {mode_label}\n"
            f"اتصال: {conn_line}",
            reply_markup=main_menu(storage.get_user(chat_id)))

    elif d == "add_account":
        ctx.user_data["step"] = "ssid"
        await safe_edit(q,
            "➕ اضافه کردن اکانت Pocket Option\n\n"
            "📋 اکانت‌های ثبت‌شده فعلی (توکن‌ها برای امنیت ماسک شده‌اند):\n" + _slots_text(u) + "\n\n"
            "فریم دمو و فریم واقعی **جدا جدا** ذخیره می‌شوند؛ هر دو را بفرست:\n\n"
            "1) فریم دمو: صفحه دمو (demo-quick-high-low) را باز کن\n"
            "2) فریم واقعی: صفحه واقعی (cabinet/quick-high-low) را باز کن\n"
            "در هر دو: F12 -> Network -> WS -> اتصال demo-api-eu (دمو) یا api-* (واقعی) "
            "-> تب Messages -> پیام خروجی 42[\"auth\",{...}] را کامل کپی کن\n"
            "3) هر فریم را اینجا پیست کن و بفرست — ربات خودش تشخیص می‌دهد دمو است یا واقعی "
            "و SSID/UID را درمی‌آورد ✅\n\n"
            "⚠️ توکن را هیچ‌جا جز داخل ربات نفرست و بعد از لاگ‌اوت باطل می‌شود.\n"
            "حالا اولین فریم را بفرست (یا /cancel):")

    elif d == "settings":
        pay_now = int(u.get("min_payout", 90) or 0)
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("payout ≥90٪", callback_data="pay_90"),
             InlineKeyboardButton("≥85٪", callback_data="pay_85"),
             InlineKeyboardButton("≥80٪", callback_data="pay_80"),
             InlineKeyboardButton("همه ارزها", callback_data="pay_0")],
            [InlineKeyboardButton("🔙 منو", callback_data="back")],
        ])
        await safe_edit(q,
            "⚙️ تنظیمات اسکن و ترید خودکار\n"
            "دکمه «شروع ترید خودکار» همیشه روش را می‌پرسد: 🎯 ستاپ یا 🤖 هوش مصنوعی؛ "
            "تریدها روی حساب انتخابی شما (💳 حساب اجرا و موجودی) ثبت می‌شوند.\n"
            f"حداقل payout برای اسکن/ترید: {('≥' + str(pay_now) + '٪') if pay_now else 'همه ارزها'}",
            reply_markup=kb)

    elif d.startswith("pay_"):
        storage.update_user(chat_id, min_payout=int(d.split("_")[1]))
        await safe_edit(q, "✅ فیلتر payout به‌روز شد. اسکن بعدی فقط ارزهای بالاتر از این درصد را بررسی می‌کند.",
                        reply_markup=main_menu(storage.get_user(chat_id)))

    elif d == "copy_stop":
        _sniper_quiet_stop.add(chat_id)
        _t = copy_tasks.pop(chat_id, None)
        if _t and not _t.done():
            _t.cancel()
        await asyncio.sleep(0)
        await safe_edit(q, "⏹ کپی سیگنال Pocket متوقف شد.", reply_markup=main_menu(storage.get_user(chat_id)))

    elif d.startswith("smart_"):
        cfg = _smart_cfg(chat_id)
        uu = storage.get_user(chat_id)
        if d == "smart_panel":
            await safe_edit(q, _smart_panel_text(chat_id, uu, cfg), reply_markup=_smart_keyboard(uu, cfg))

        elif d == "smart_start":
            if chat_id in smart_tasks and not smart_tasks[chat_id].done():
                await safe_edit(q, _smart_panel_text(chat_id, uu, cfg) + "\n✅ تحلیل قبلاً در حال اجراست.",
                                reply_markup=_smart_keyboard(uu, cfg))
            elif cfg.kill_switch:
                await safe_edit(q, "🛑 کیل سوییچ فعال است؛ اول در «🛡️ مدیریت ریسک» آن را خاموش کن.",
                                reply_markup=_smart_keyboard(uu, cfg))
            elif not (_creds_for(uu, True if getattr(cfg, "force_demo", False) else ((uu.get("exec_account") or "demo") != "real"))["ssid"]):
                await safe_edit(q,
                    "🔥 Smart Candle Pressure\n❌ فریم حساب اجرا ثبت نشده است.\n"
                    "از «➕ اضافه کردن اکانت (SSID)» اول فریم دمو یا واقعی را بفرست، بعد شروع کن.",
                    reply_markup=_smart_keyboard(uu, cfg))
            else:
                _sd = smart_last.setdefault(chat_id, {})
                _sd["feed_msg"] = q.message.message_id
                _sd["feed_text"] = None
                smart_tasks[chat_id] = asyncio.create_task(smart_loop(chat_id, ctx.application))
                await safe_edit(q, _smart_panel_text(chat_id, uu, cfg) + "\n⏳ در حال اتصال و شروع تحلیل داخل کندل...",
                                reply_markup=_smart_keyboard(uu, cfg))

        elif d == "smart_stop":
            _sniper_quiet_stop.add(chat_id)
            _t = smart_tasks.pop(chat_id, None)
            if _t and not _t.done():
                _t.cancel()
            await asyncio.sleep(0)
            _uu2 = storage.get_user(chat_id)
            await safe_edit(q, _smart_panel_text(chat_id, _uu2, _smart_cfg(chat_id)) + "\n⏹ تحلیل Smart متوقف شد.",
                            reply_markup=_smart_keyboard(_uu2, _smart_cfg(chat_id)))

        elif d in ("smart_live", "smart_live_refresh"):
            _txt = _smart_snapshot_text(chat_id)
            _kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("🔄 به‌روزرسانی", callback_data="smart_live_refresh")],
                [InlineKeyboardButton("🔥 پنل Smart", callback_data="smart_panel")],
            ])
            if d == "smart_live":
                try:
                    await ctx.application.bot.send_message(chat_id, _txt, reply_markup=_kb)
                except Exception:
                    await safe_edit(q, _txt, reply_markup=_kb)
            else:
                await safe_edit(q, _txt, reply_markup=_kb)
            try:
                await q.answer()
            except Exception:
                pass

        elif d in ("smart_buy", "smart_sell"):
            _side = "🟢 فشار خریداران" if d == "smart_buy" else "🔴 فشار فروشندگان"
            await safe_edit(q, _side + "\n━━━━━━━━━━━━━━━━\n" + _smart_snapshot_text(chat_id),
                            reply_markup=_smart_keyboard(uu, cfg))

        elif d == "smart_timing":
            cfg.timing_profile = _smart_cycle(cfg.timing_profile, ("balanced", "fast", "conservative"))
            _smart_save_cfg(chat_id, cfg)
            await safe_edit(q, _smart_panel_text(chat_id, uu, cfg) +
                            f"\n⏱ پروفایل زمان تحلیل روی «{_SMART_TIMING_FA.get(cfg.timing_profile, cfg.timing_profile)}» تنظیم شد.",
                            reply_markup=_smart_keyboard(uu, cfg))

        elif d == "smart_expiry":
            if cfg.expiry_mode == "fixed":
                _nxt_sec = _smart_cycle(int(cfg.expiry_fixed_sec or 60), [60, 30, 45, 20, 15])
                cfg.expiry_fixed_sec = int(_nxt_sec)
                if int(_nxt_sec) == 15:
                    cfg.expiry_mode = "hybrid"
            else:
                cfg.expiry_mode = _smart_cycle(cfg.expiry_mode or "hybrid", ["hybrid", "same_candle", "dynamic", "fixed"])
                if cfg.expiry_mode == "fixed":
                    cfg.expiry_fixed_sec = 60
            _smart_save_cfg(chat_id, cfg)
            await safe_edit(q, _smart_panel_text(chat_id, uu, cfg) +
                            f"\n⌛ حالت انقضا: {_smart_expiry_label(cfg)}",
                            reply_markup=_smart_keyboard(uu, cfg))

        elif d == "smart_minscore":
            cfg.min_score = int(_smart_cycle(int(cfg.min_score), list(MIN_SCORE_CYCLE)))
            _smart_save_cfg(chat_id, cfg)
            await safe_edit(q, _smart_panel_text(chat_id, uu, cfg) +
                            f"\n🎯 حداقل امتیاز ورود روی {int(cfg.min_score)} تنظیم شد.",
                            reply_markup=_smart_keyboard(uu, cfg))

        elif d == "smart_ai":
            await safe_edit(q, _smart_ai_text(chat_id, cfg), reply_markup=_smart_ai_keyboard(cfg))

        elif d in ("smart_acc_demo", "smart_acc_real", "smart_acc_real_confirm"):
            if d == "smart_acc_real":
                smart_last.setdefault(chat_id, {})["acc_confirm_real"] = time.time()
                await safe_edit(q,
                    "🔴 اجرای Smart روی حساب واقعی (پول واقعی) و ممکن است ضرر کنی.\n"
                    "برای تأیید، دوباره روی دکمهٔ «تأیید واقعی» بزن؛ برای انصراف به پنل برگرد.",
                    reply_markup=InlineKeyboardMarkup([
                        [InlineKeyboardButton("🔴 تأیید اجرای واقعی", callback_data="smart_acc_real_confirm")],
                        [InlineKeyboardButton("🔥 پنل Smart", callback_data="smart_panel")]]))
            else:
                if d == "smart_acc_real_confirm":
                    _ts_c = float((smart_last.get(chat_id) or {}).get("acc_confirm_real") or 0)
                    if time.time() - _ts_c > 300:
                        await safe_edit(q, "⏰ تأیید منقضی شد؛ دوباره از پنل Smart حساب واقعی را انتخاب کن.",
                                        reply_markup=_smart_keyboard(storage.get_user(chat_id), _smart_cfg(chat_id)))
                        return
                    storage.update_user(chat_id, exec_account="real")
                    cfg.force_demo = False
                    _smart_save_cfg(chat_id, cfg)
                    _msg_acc = "🔴 حساب اجرای Smart روی واقعی تنظیم شد (پول واقعی)."
                else:
                    storage.update_user(chat_id, exec_account="demo")
                    cfg.force_demo = True
                    _smart_save_cfg(chat_id, cfg)
                    _msg_acc = "🟢 حساب اجرای Smart روی دمو تنظیم شد."
                if chat_id in smart_tasks and not smart_tasks[chat_id].done():
                    _sd2 = smart_last.setdefault(chat_id, {})
                    _sd2["feed_msg"] = q.message.message_id
                    _sd2["feed_text"] = None
                    _sniper_quiet_stop.add(chat_id)
                    smart_tasks[chat_id].cancel()
                    await asyncio.sleep(0.5)
                    smart_tasks[chat_id] = asyncio.create_task(smart_loop(chat_id, ctx.application))
                    _msg_acc += "\nحلقه با حساب انتخاب‌شده دوباره در همین پیام شروع شد."
                await safe_edit(q, _msg_acc + "\n" + _smart_panel_text(chat_id, storage.get_user(chat_id), _smart_cfg(chat_id)),
                                reply_markup=_smart_keyboard(storage.get_user(chat_id), _smart_cfg(chat_id)))

        elif d == "smart_test_conn":
            await safe_edit(q, "🔌 در حال تست اتصال دمو و واقعی... (ممکن است تا حدود ۴۰ ثانیه طول بکشد)",
                            reply_markup=_smart_keyboard(storage.get_user(chat_id), _smart_cfg(chat_id)))
            _u_t = storage.get_user(chat_id)
            _r_demo = await _smart_test_one(_u_t, True)
            _r_real = await _smart_test_one(_u_t, False)
            await safe_edit(q,
                "🔌 نتیجهٔ تست اتصال\n"
                "━━━━━━━━━━━━━━━━\n"
                f"🟢 دمو: {_r_demo}\n"
                f"🔴 واقعی: {_r_real}\n"
                f"🏷 نسخهٔ در حال اجرا روی سرور: {BOT_BUILD}\n\n"
                "اگر هر دو «وصل نشد» بود: فریم auth تازه از مرورگر لازم است (با لاگ‌اوت یا عوض‌شدن نشست، توکن قبلی باطل می‌شود). "
                "اگر این پیام نسخهٔ جدید را نشان نمی‌دهد، یعنی فایل جدید روی سرور ننشسته و آپدیت اعمال نشده است.",
                reply_markup=_smart_keyboard(storage.get_user(chat_id), _smart_cfg(chat_id)))

        elif d.startswith("smart_tgl_"):
            _field = {"smart_tgl_analysis": "ai_auto_analysis", "smart_tgl_entry": "ai_auto_entry",
                      "smart_tgl_expiry": "ai_auto_expiration", "smart_tgl_pressure": "adaptive_pressure",
                      "smart_tgl_learning": "self_learning", "smart_tgl_risk": "risk_protection"}.get(d)
            if _field:
                setattr(cfg, _field, not bool(getattr(cfg, _field, True)))
                _smart_save_cfg(chat_id, cfg)
            await safe_edit(q, _smart_ai_text(chat_id, cfg), reply_markup=_smart_ai_keyboard(cfg))

        elif d == "smart_risk":
            await safe_edit(q, _smart_risk_text(cfg), reply_markup=_smart_risk_keyboard(cfg))

        elif d == "smart_kill":
            cfg.kill_switch = not cfg.kill_switch
            _smart_save_cfg(chat_id, cfg)
            await safe_edit(q, _smart_risk_text(cfg), reply_markup=_smart_risk_keyboard(cfg))

        elif d == "smart_stats":
            await safe_edit(q, _smart_stats_text(chat_id), reply_markup=_smart_keyboard(uu, cfg))

        elif d == "smart_history":
            await safe_edit(q, _smart_history_text(chat_id), reply_markup=_smart_keyboard(uu, cfg))

        elif d == "smart_backtest":
            await safe_edit(q, "🧪 بک‌تست روی تیک‌های واقعی ثبت‌شده در حال اجراست...",
                            reply_markup=_smart_keyboard(uu, cfg))
            try:
                _rep_txt = await asyncio.to_thread(_smart_run_backtest, chat_id)
            except Exception:
                log.exception("smart backtest failed")
                _rep_txt = "🧪 بک‌تست\n❌ خطا در اجرای بک‌تست (لاگ سرور را ببین)."
            await safe_edit(q, _rep_txt, reply_markup=_smart_keyboard(storage.get_user(chat_id), _smart_cfg(chat_id)))

        elif d == "smart_adv":
            await safe_edit(q, _smart_adv_text(cfg), reply_markup=_smart_adv_keyboard(cfg))

        elif d == "smart_adv_payout":
            cfg.min_payout = int(_smart_cycle(int(cfg.min_payout), list(MIN_PAYOUT_CYCLE)))
            _smart_save_cfg(chat_id, cfg)
            await safe_edit(q, _smart_adv_text(cfg), reply_markup=_smart_adv_keyboard(cfg))

        elif d == "smart_adv_pressure":
            cfg.min_pressure = float(_smart_cycle(float(cfg.min_pressure), list(MIN_PRESSURE_CYCLE)))
            _smart_save_cfg(chat_id, cfg)
            await safe_edit(q, _smart_adv_text(cfg), reply_markup=_smart_adv_keyboard(cfg))

        elif d == "smart_adv_diff":
            cfg.min_score_diff = int(_smart_cycle(int(cfg.min_score_diff), list(MIN_DIFF_CYCLE)))
            _smart_save_cfg(chat_id, cfg)
            await safe_edit(q, _smart_adv_text(cfg), reply_markup=_smart_adv_keyboard(cfg))


    elif d.startswith("sniper_") or d.startswith("exec_"):
        if d == "sniper_panel":
            await safe_edit(q, _sniper_panel_text(chat_id, u), reply_markup=_sniper_keyboard(u))

        elif d == "sniper_start":
            if chat_id in sniper_tasks and not sniper_tasks[chat_id].done():
                await safe_edit(q, _sniper_panel_text(chat_id, u) + "\n✅ تحلیل قبلاً در حال اجراست.",
                                reply_markup=_sniper_keyboard(u))
            elif not (_creds_for(u, (u.get("exec_account") or "demo") != "real")["ssid"]):
                await safe_edit(q,
                    "🎯 Silent Sniper V1\n❌ هیچ فریم auth ثبت نشده است.\n"
                    "از دکمه «اضافه کردن اکانت» فریم دمو یا واقعی را بفرست، بعد شروع کن.",
                    reply_markup=_sniper_keyboard(u))
            else:
                storage.update_user(chat_id, sniper_enabled=1)
                sniper_tasks[chat_id] = asyncio.create_task(sniper_loop(chat_id, ctx.application))
                await safe_edit(q, _sniper_panel_text(chat_id, storage.get_user(chat_id)) + "\n⏳ در حال اتصال و شروع تحلیل...",
                                reply_markup=_sniper_keyboard(storage.get_user(chat_id)))

        elif d == "sniper_stop":
            storage.update_user(chat_id, sniper_enabled=0)
            _sniper_quiet_stop.add(chat_id)
            if chat_id in sniper_tasks:
                sniper_tasks[chat_id].cancel()
            if chat_id in ai_tasks:
                ai_tasks[chat_id].cancel()
            await safe_edit(q, _sniper_panel_text(chat_id, storage.get_user(chat_id)) + "\n⏸ تحلیل متوقف شد.",
                            reply_markup=_sniper_keyboard(storage.get_user(chat_id)))

        elif d == "sniper_emergency":
            storage.update_user(chat_id, sniper_enabled=0)
            _sniper_quiet_stop.add(chat_id)
            if chat_id in sniper_tasks:
                sniper_tasks[chat_id].cancel()
            if chat_id in ai_tasks:
                ai_tasks[chat_id].cancel()
            op = storage.get_open_paper_trade(chat_id)
            if op:
                storage.close_paper_trade(int(op["id"]), "cancelled", 0.0,
                                          float(op.get("entry_price") or 0), time.time())
                try:
                    await ctx.application.bot.edit_message_text(
                        _sniper_signal_text(op, None, "⛔ توقف اضطراری — ردیف معامله باز بسته شد. (سفارش در جریان روی حساب را در Pocket Option چک کن.)"),
                        chat_id=chat_id, message_id=int(op.get("message_id") or 0),
                        reply_markup=_signal_keyboard(True))
                except Exception:
                    pass
            await safe_edit(q, _sniper_panel_text(chat_id, storage.get_user(chat_id)) +
                            "\n🚨 توقف اضطراری Silent Sniper انجام شد. ردیف معامله باز (اگر بود) بسته شد؛ سفارش احتمالی در جریان را در Pocket Option بررسی کن.",
                            reply_markup=_sniper_keyboard(storage.get_user(chat_id)))

        elif d == "sniper_settings":
            uu = storage.get_user(chat_id)
            await safe_edit(q,
                "🎯 تنظیمات استراتژی — Silent Sniper V1\n━━━━━━━━━━━━━━━━\n"
                f"ستاپ ۱ (Liquidity Sweep): {'✅ فعال' if uu.get('sniper_setup1', 1) else '❌ غیرفعال'}\n"
                f"ستاپ ۲ (Trend Compression): {'✅ فعال' if uu.get('sniper_setup2', 1) else '❌ غیرفعال'}\n"
                f"حداقل Payout اسکن: {max(80, int(uu.get('min_payout', 90) or 80))}٪ (کمتر از ۸۰٪ طبق قوانین رد می‌شود)\n"
                f"⏰ ورود دقیق سرِ کندل: {'✅' if int(uu.get('timed_entry', 1) or 0) else '❌'}\n"
                "M1/M5/M15 | انقضا ۶۰ ثانیه | مارتینگل غیرفعال | Repaint غیرفعال\n"
                f"⚡ سطح تحلیل: {_level_cfg(u)[2]}\n"
                "امتیاز ورود: حداقل ۹۰/۱۰۰ — امتیاز احتمال برد نیست.",
                reply_markup=_sniper_settings_keyboard(uu))

        elif d in ("sniper_setup1", "sniper_setup2"):
            field = d.replace("sniper_", "sniper_")
            storage.update_user(chat_id, **{field: 0 if u.get(field, 1) else 1})
            uu = storage.get_user(chat_id)
            await safe_edit(q,
                f"✅ تنظیمات به‌روز شد.\nستاپ ۱: {'✅' if uu.get('sniper_setup1', 1) else '❌'} | ستاپ ۲: {'✅' if uu.get('sniper_setup2', 1) else '❌'}",
                reply_markup=_sniper_settings_keyboard(uu))

        elif d == "sniper_feed":
            storage.update_user(chat_id, live_feed=0 if int(u.get("live_feed", 1) or 0) else 1)
            uu = storage.get_user(chat_id)
            await safe_edit(q,
                f"📡 پایش زنده روی هر ارز: {'✅ روشن شد' if int(uu.get('live_feed', 1) or 0) else '❌ خاموش شد'}.\n"
                "وقتی تحلیل در حال اجراست، حرکت بین ارزها و نتیجه هر تحلیل در یک پیام زنده همین چت نمایش داده می‌شود.",
                reply_markup=_sniper_settings_keyboard(uu))

        elif d == "sniper_level":
            _order = ["strict", "balanced", "fast"]
            _cur = (u.get("sniper_level") or "strict")
            _new = _order[(_order.index(_cur) + 1) % len(_order)] if _cur in _order else "strict"
            storage.update_user(chat_id, sniper_level=_new)
            uu = storage.get_user(chat_id)
            await safe_edit(q,
                f"✅ سطح تحلیل به «{_level_cfg(uu)[2]}» تغییر کرد.\n"
                "از اسکن بعدی اعمال می‌شود؛ برای دیدن اثرش «🔍 تحلیل لحظه‌ای بازار» را بزن.",
                reply_markup=_sniper_settings_keyboard(uu))

        elif d in ("sniper_pay80", "sniper_pay85", "sniper_pay90"):
            storage.update_user(chat_id, min_payout=int(d.replace("sniper_pay", "")))
            uu = storage.get_user(chat_id)
            await safe_edit(q, f"✅ حداقل Payout روی {max(80, int(uu.get('min_payout', 90) or 80))}٪ تنظیم شد.",
                            reply_markup=_sniper_settings_keyboard(uu))

        elif d == "sniper_status":
            last = sniper_last.get(chat_id, {})
            risk = _sniper_risk(chat_id, u)
            running = chat_id in sniper_tasks and not sniper_tasks[chat_id].done()
            lines = ["📊 وضعیت بازار — Silent Sniper V1", "━━━━━━━━━━━━━━━━",
                     f"تحلیل خودکار: {'🟢 در حال اجرا' if running else '🔴 متوقف'}",
                     f"آخرین اسکن: {_fmt_ts(last.get('time')) if last.get('time') else '-'}",
                     f"دارایی بررسی‌شده: {last.get('universe', '-')} | هم‌جهت با روند: {last.get('aligned', '-')}",
                     f"معاملات امروز: {risk['today_count']}/10 | سود/ضرر امروز: {risk['today_pnl']:+.2f}$",
                     f"موجودی حساب اجرا: {risk['balance']:.2f}$",
                     f"معامله باز: {('بله — ' + str(risk['open_trade'].get('asset'))) if risk['open_trade'] else 'خیر'}",
                     f"وضعیت ریسک: {risk['reason'] or '✅ آماده بررسی سیگنال'}",
                     "📰 اخبار اقتصادی: UNKNOWN — منبع تقویم اقتصادی متصل نیست؛ فیلتر خبری اعمال نمی‌شود و داده‌ای جعل نمی‌شود.",
                     f"⚡ سطح تحلیل: {_level_cfg(u)[2]}",
                     f"⏱ مدت آخرین اسکن: {last.get('duration')} ثانیه" if last.get("duration") else "⏱ مدت آخرین اسکن: - (هنوز اسکنی انجام نشده)"]
            _lv = (ai_last.get(chat_id, {}) or {}).get("last_verdict") or {}
            if _lv:
                lines.append(f"🤖 آخرین نظر AI: {_lv.get('provider') or '-'} | {(_lv.get('verdict') or {}).get('verdict') or 'UNKNOWN'}")
            la = last.get("last_analysis") or {}
            if la:
                lines.append(f"آخرین تحلیل: {la.get('asset')} | امتیاز {la.get('score')} | {la.get('direction') or 'NO TRADE'}")
                for r in (la.get("rejections") or [])[:4]:
                    lines.append(f"• رد: {r}")
            lines.append("📋 فریم‌های ثبت‌شده:\n" + _slots_text(u))
            await safe_edit(q, "\n".join(lines), reply_markup=_sniper_keyboard(u))

        elif d == "sniper_scan":
            await safe_edit(q, "🔍 در حال تحلیل لحظه‌ای بازار (M1/M5/M15)... ممکن است بار اول کمی طول بکشد.")
            client = _make_data_client(u)
            if client.simulation:
                await safe_edit(q, "❌ فریم auth ثبت نشده است؛ اول از «اضافه کردن اکانت» فریم بفرست.",
                                reply_markup=_sniper_keyboard(u))
            else:
                data_demo = bool(_creds_for(u, True)["ssid"])
                ok = await client.connect(timeout=15 if data_demo else 25)
                if not data_demo:
                    _maybe_save_region(chat_id, u, client)
                if not ok:
                    await safe_edit(q, "❌ اتصال برقرار نشد (توکن کهنه/ردشده). فریم تازه بفرست.",
                                    reply_markup=_sniper_keyboard(u))
                else:
                    collected = await _sniper_collect(client, u, {})
                    lines = ["🔍 تحلیل لحظه‌ای — Silent Sniper V1 (بدون ثبت معامله)",
                             f"دارایی بررسی‌شده: {collected['universe']} | هم‌جهت با روند M5/M15: {collected['aligned']}",
                             "━━━━━━━━━━━━━━━━"]
                    scans = sorted(collected["scans"],
                                   key=lambda s: (s["analysis"].get("score") or 0), reverse=True)
                    if scans:
                        for s in scans[:8]:
                            r = s["analysis"]
                            tag = "✅ مجاز ورود" if r.get("eligible") else ("فقط نمایش" if r.get("display_only") else "NO TRADE")
                            lines.append(f"• {_asset_display(s['asset'])}: {r.get('setup')} {r.get('direction') or '-'} | "
                                         f"امتیاز {r.get('score')}/100 | {tag} | Payout {s.get('payout', '-')}")
                            for rr in (r.get("rejections") or [])[:2]:
                                lines.append(f"  ↳ {rr}")
                    else:
                        lines.append("سیگنال هم‌جهتی پیدا نشد (روند M5/M15 یا داده کافی نیست).")
                    sniper_last[chat_id] = {**sniper_last.get(chat_id, {}), "time": time.time(),
                                            "universe": collected["universe"], "aligned": collected["aligned"]}
                    await safe_edit(q, "\n".join(lines), reply_markup=_sniper_keyboard(storage.get_user(chat_id)))
                await client.disconnect()

        elif d == "sniper_balance":
            dup = bool(_creds_for(u, True)["ssid"])
            dreal = bool(_creds_for(u, False)["ssid"])
            _bal = (sniper_last.get(chat_id, {}) or {}).get("exec_balance")
            _acc = "real" if (u.get("exec_account") or "demo") == "real" else "demo"
            text = (
                "💳 حساب اجرا و موجودی\n━━━━━━━━━━━━━━━━\n"
                f"حساب انتخابی اجرا: {'🔴 واقعی' if _acc == 'real' else '🟢 دمو'}\n"
                f"موجودی حساب اجرا: {f'{float(_bal):.2f}$' if _bal is not None else '- (حین تحلیل خودکار به‌روز می‌شود)'}\n"
                f"فریم دمو: {'ثبت شده ✅' if dup else 'ثبت نشده ❌'} | فریم واقعی: {'ثبت شده ✅' if dreal else 'ثبت نشده ❌'}\n"
                f"ریسک هر ترید: {float(u.get('stake_pct', 1.0) or 1.0):g}٪ از موجودی حساب (حداقل ۱$)\n"
                "سقف‌ها: ۱۰ ترید در روز | توقف: ۳ باخت متوالی، ضرر روزانه ۳٪، سود روزانه ۵٪\n\n"
                "حساب دمو یا واقعی را انتخاب کن؛ همهٔ تریدها روی همان حساب در Pocket Option ثبت می‌شوند. "
                "برای اجرای واقعی، SSID حساب واقعی باید ثبت شده باشد."
            )
            await safe_edit(q, text, reply_markup=_sniper_capital_keyboard(u))

        elif d == "sniper_capital":
            await safe_edit(q, "مدیریت حساب اجرا:", reply_markup=_sniper_capital_keyboard(u))

        elif d in ("exec_set_demo", "exec_set_real"):
            _acc = "real" if d == "exec_set_real" else "demo"
            storage.update_user(chat_id, exec_account=_acc)
            uu = storage.get_user(chat_id)
            _has = bool(_creds_for(uu, _acc == "real")["ssid"])
            _warn = "" if _has else "\n⚠️ فریم این حساب هنوز ثبت نشده است؛ قبل از شروع تحلیل از «➕ اضافه کردن اکانت (SSID)» آن را اضافه کن."
            await safe_edit(q, f"✅ حساب اجرا روی {'🔴 واقعی' if _acc == 'real' else '🟢 دمو'} تنظیم شد.{_warn}",
                            reply_markup=_sniper_capital_keyboard(uu))

        elif d.startswith("exec_stake_"):
            _pct = float(d.rsplit("_", 1)[1])
            storage.update_user(chat_id, stake_pct=_pct)
            uu = storage.get_user(chat_id)
            await safe_edit(q, f"✅ ریسک هر ترید روی {_pct:g}٪ از موجودی حساب تنظیم شد.",
                            reply_markup=_sniper_capital_keyboard(uu))


        elif d == "sniper_stats":
            await safe_edit(q, _paper_stats_text(chat_id), reply_markup=_sniper_keyboard(u))

        elif d == "sniper_history":
            rows = storage.paper_trades(chat_id, limit=10)
            if not rows:
                txt = "📜 تاریخچه معاملات\n\nهنوز معامله‌ای ثبت نشده است."
            else:
                lines = ["📜 تاریخچه معاملات"]
                for r in rows:
                    em = {"win": "✅", "loss": "❌", "draw": "➖", "cancelled": "⛔"}.get(r["result"], "⏳")
                    lines.append(f"{em} {_asset_display(r['asset'])} {r['direction']} ({r.get('setup')}) | "
                                 f"امتیاز {r.get('score')} | {float(r.get('profit') or 0):+.2f}$ | {_fmt_ts(r.get('entry_time'))}")
                txt = "\n".join(lines)
            await safe_edit(q, txt, reply_markup=_sniper_keyboard(u))

        elif d == "sniper_reason":
            lines = ["🧠 دلیل ورود / آخرین تحلیل", "━━━━━━━━━━━━━━━━"]
            trs = storage.paper_trades(chat_id, limit=1)
            if trs:
                t = trs[0]
                lines.append(f"آخرین معامله: {_asset_display(t['asset'])} {t['direction']} ({t.get('setup')}) | امتیاز {t.get('score')}/100 | نتیجه: {t.get('result')}")
                for c in [x for x in str(t.get("reasons") or "").split("\n") if x.strip()]:
                    lines.append(f"✅ {c}")
            rej = storage.last_sniper_rejection(chat_id)
            if rej:
                lines.append(f"\nآخرین رد سیگنال: {rej.get('asset')} | امتیاز {rej.get('score')} | {_fmt_ts(rej.get('created_at'))}")
                for c in [x for x in str(rej.get("reasons") or "").split("\n") if x.strip()][:6]:
                    lines.append(f"• {c}")
            la = (sniper_last.get(chat_id, {}) or {}).get("last_analysis") or {}
            if la:
                lines.append(f"\nآخرین بررسی: {la.get('asset')} | امتیاز {la.get('score')} | {la.get('direction') or 'NO TRADE'}")
                for c in (la.get("checks") or []):
                    lines.append(f"✅ {c}")
                for c in (la.get("rejections") or [])[:5]:
                    lines.append(f"• {c}")
            if not trs and not rej and not la:
                lines.append("هنوز تحلیلی انجام نشده است. «تحلیل لحظه‌ای بازار» یا شروع تحلیل خودکار را بزن.")
            await safe_edit(q, "\n".join(lines), reply_markup=_sniper_keyboard(u))

        elif d == "sniper_backtest":
            if chat_id in _backtest_running:
                await safe_edit(q, "🔬 بک‌تست قبلاً در حال اجراست؛ صبر کن...",
                                reply_markup=_sniper_keyboard(u))
            else:
                await safe_edit(q, "🔬 در حال اجرای بک‌تست روی داده واقعی موجود... ممکن است چند دقیقه طول بکشد.",
                                reply_markup=_sniper_keyboard(u))
                asyncio.create_task(_run_backtest_job(chat_id, q.message.message_id, ctx.application))

        elif d == "sniper_conn":
            last = sniper_last.get(chat_id, {})
            running = chat_id in sniper_tasks and not sniper_tasks[chat_id].done()
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("📡 تست اتصال زنده", callback_data="sniper_testconn")],
                [InlineKeyboardButton("🎯 پنل استراتژی", callback_data="sniper_panel"),
                 InlineKeyboardButton("🏠 منوی اصلی", callback_data="back")],
            ])
            await safe_edit(q,
                "📡 وضعیت اتصال Silent Sniper\n━━━━━━━━━━━━━━━━\n"
                + _slots_text(u) + "\n"
                f"تحلیل خودکار: {'🟢 در حال اجرا' if running else '🔴 متوقف'}\n"
                f"آخرین اسکن: {_fmt_ts(last.get('time')) if last.get('time') else '-'}\n"
                "منبع داده تحلیل: فریم دمو (در صورت وجود) وگرنه فریم واقعی — فقط برای قیمت/کندل.",
                reply_markup=kb)

        elif d == "sniper_testconn":
            await safe_edit(q, "📡 در حال تست اتصال...")
            client = _make_data_client(u)
            if client.simulation:
                await safe_edit(q, "❌ هیچ فریم auth ثبت نشده است.",
                                reply_markup=_sniper_keyboard(u))
            else:
                data_demo = bool(_creds_for(u, True)["ssid"])
                ok = await client.connect(timeout=15 if data_demo else 25)
                if not data_demo:
                    _maybe_save_region(chat_id, u, client)
                reg = client.connected_region or "-"
                await safe_edit(q,
                    f"📡 تست اتصال: {'✅ برقرار' if ok else '❌ ناموفق (توکن کهنه/ردشده)'}\n"
                    f"منبع داده: {'دمو' if data_demo else 'واقعی'}\nسرور: {reg}",
                    reply_markup=_sniper_keyboard(storage.get_user(chat_id)))
                await client.disconnect()


    elif d.startswith("ai_"):
        if d == "ai_panel":
            await safe_edit(q, _ai_status_text(u, chat_id), reply_markup=_ai_keyboard(u))

        elif d in ("ai_set_google", "ai_set_openrouter"):
            prov = "google" if d.endswith("google") else "openrouter"
            ctx.user_data["step"] = f"ai_{prov}"
            if prov == "google":
                txt = ("🔵 ثبت کلید Google AI Studio (Gemini)\n━━━━━━━━━━━━━━━━\n"
                       "۱) برو به aistudio.google.com\n"
                       "۲) دکمه «Get API key» را بزن و یک کلید بساز\n"
                       "۳) کلید را همینجا در یک پیام جدا بفرست (معمولاً با AIza شروع می‌شود)\n\n"
                       "⚠️ کلید مثل رمز عبور است؛ بعد از ارسال پیامت خودکار پاک می‌شود. "
                       "برای انصراف: /cancel")
            else:
                txt = ("🟠 ثبت کلید OpenRouter\n━━━━━━━━━━━━━━━━\n"
                       "۱) برو به openrouter.ai و وارد شو\n"
                       "۲) از بخش Keys یک کلید بساز (با sk-or- شروع می‌شود)\n"
                       "۳) کلید را همینجا در یک پیام جدا بفرست\n\n"
                       "⚠️ کلید مثل رمز عبور است؛ بعد از ارسال پیامت خودکار پاک می‌شود. "
                       "برای انصراف: /cancel")
            await safe_edit(q, txt, reply_markup=_ai_keyboard(u))

        elif d in ("ai_del_google", "ai_del_openrouter"):
            prov = "google" if d.endswith("google") else "openrouter"
            storage.update_user(chat_id, **{f"ai_{prov}_key": ""})
            await safe_edit(q, f"✅ کلید {'Google AI Studio' if prov == 'google' else 'OpenRouter'} حذف شد.\n\n" +
                            _ai_status_text(storage.get_user(chat_id), chat_id),
                            reply_markup=_ai_keyboard(storage.get_user(chat_id)))

        elif d in ("ai_prov_auto", "ai_prov_google", "ai_prov_or"):
            pref = {"ai_prov_auto": "auto", "ai_prov_google": "google", "ai_prov_or": "openrouter"}[d]
            storage.update_user(chat_id, ai_provider=pref)
            await safe_edit(q, _ai_status_text(storage.get_user(chat_id), chat_id),
                            reply_markup=_ai_keyboard(storage.get_user(chat_id)))

        elif d in ("ai_setmodel_google", "ai_setmodel_or"):
            prov = "google" if d.endswith("google") else "openrouter"
            ctx.user_data["step"] = f"ai_model_{prov}"
            models_now = aiclient.models_for(u)
            if prov == "google":
                txt = ("✏️ اسم دقیق مدل Gemini را در یک پیام بفرست:\n"
                       "مثلاً: gemini-2.0-flash ‏| gemini-2.5-flash ‏| gemini-2.5-pro\n"
                       f"مدل فعلی: {models_now['google']}\n"
                       "فقط نام مدل را بفرست. برای انصراف: /cancel")
            else:
                txt = ("✏️ اسم دقیق مدل OpenRouter را در یک پیام بفرست:\n"
                       "مثلاً: openai/gpt-4o-mini ‏| google/gemini-2.0-flash-001 ‏| anthropic/claude-3.5-sonnet ‏| deepseek/deepseek-chat\n"
                       f"مدل فعلی: {models_now['openrouter']}\n"
                       "اسلاگ دقیق را از openrouter.ai/models بردار (مدل‌های رایگان معمولاً پسوند :free دارند).\n"
                       "فقط نام مدل را بفرست. برای انصراف: /cancel")
            await safe_edit(q, txt, reply_markup=_ai_keyboard(u))

        elif d in ("ai_model_google", "ai_model_or"):
            uu = storage.get_user(chat_id)
            if d == "ai_model_google":
                cur = uu.get("ai_model_google") or aiclient.GOOGLE_DEFAULT_MODEL
                nxt = aiclient.GOOGLE_MODELS[(aiclient.GOOGLE_MODELS.index(cur) + 1) % len(aiclient.GOOGLE_MODELS)] \
                    if cur in aiclient.GOOGLE_MODELS else aiclient.GOOGLE_MODELS[0]
                storage.update_user(chat_id, ai_model_google=nxt)
            else:
                cur = uu.get("ai_model_openrouter") or aiclient.OPENROUTER_DEFAULT_MODEL
                nxt = aiclient.OPENROUTER_MODELS[(aiclient.OPENROUTER_MODELS.index(cur) + 1) % len(aiclient.OPENROUTER_MODELS)] \
                    if cur in aiclient.OPENROUTER_MODELS else aiclient.OPENROUTER_MODELS[0]
                storage.update_user(chat_id, ai_model_openrouter=nxt)
            await safe_edit(q, _ai_status_text(storage.get_user(chat_id), chat_id),
                            reply_markup=_ai_keyboard(storage.get_user(chat_id)))

        elif d == "ai_prefilter":
            storage.update_user(chat_id, ai_prefilter=0 if int(u.get("ai_prefilter", 1) or 0) else 1)
            await safe_edit(q, _ai_status_text(storage.get_user(chat_id), chat_id),
                            reply_markup=_ai_keyboard(storage.get_user(chat_id)))

        elif d == "ai_minconf":
            _cur = int(u.get("ai_min_conf", 70) or 70)
            _nxt = {70: 80, 80: 60, 60: 70}.get(_cur, 70)
            storage.update_user(chat_id, ai_min_conf=_nxt)
            await safe_edit(q, _ai_status_text(storage.get_user(chat_id), chat_id),
                            reply_markup=_ai_keyboard(storage.get_user(chat_id)))

        elif d == "ai_gate":
            storage.update_user(chat_id, ai_gate=0 if int(u.get("ai_gate", 1) or 0) else 1)
            await safe_edit(q, _ai_status_text(storage.get_user(chat_id), chat_id),
                            reply_markup=_ai_keyboard(storage.get_user(chat_id)))

        elif d == "ai_auto":
            storage.update_user(chat_id, ai_auto_analyze=0 if int(u.get("ai_auto_analyze", 0) or 0) else 1)
            await safe_edit(q, _ai_status_text(storage.get_user(chat_id), chat_id),
                            reply_markup=_ai_keyboard(storage.get_user(chat_id)))

        elif d in ("ai_test_google", "ai_test_openrouter"):
            prov = "google" if d.endswith("google") else "openrouter"
            await safe_edit(q, f"📡 در حال تست اتصال {'Gemini' if prov == 'google' else 'OpenRouter'}...")
            key, _src = aiclient.resolve_keys(u)[prov]
            if not key:
                await safe_edit(q, f"❌ برای {'Google AI Studio' if prov == 'google' else 'OpenRouter'} کلیدی ثبت نشده است.\n"
                                   "اول دکمه ثبت کلید همان سرویس را بزن و کلید را بفرست.",
                                reply_markup=_ai_keyboard(u))
            else:
                model = aiclient.models_for(u)[prov]
                res = await aiclient.test_provider(prov, key, model)
                res["time"] = time.time()
                ai_last.setdefault(chat_id, {}).setdefault("tests", {})[prov] = res
                if res["ok"]:
                    txt = (f"✅ اتصال {'Gemini' if prov == 'google' else 'OpenRouter'} برقرار است\n"
                           f"مدل: {res['model']} | زمان پاسخ: {res['latency']}s\nپاسخ نمونه: {res['reply']}")
                else:
                    _err429 = "429" in str(res.get("error") or "")
                    txt = (f"❌ اتصال {'Gemini' if prov == 'google' else 'OpenRouter'} ناموفق است\n"
                           f"مدل: {res['model']}\nخطا: {str(res.get('error') or '')[:300]}\n"
                           + ("⚠️ کلید سالم است؛ محدودیت تعداد درخواست (Quota/Rate Limit) خورده‌ای. "
                              "مدل‌های رایگان سقف روزانه دارند: یا کمی صبر کن تا ریست شود، یا در OpenRouter حداقل ۱۰ دلار اعتبار اضافه کن تا سقف رایگان روزانه ۱۰۰۰ درخواست شود، یا از Gemini استفاده کن."
                              if _err429 else
                              "احتمالاً کلید اشتباه/منقضی است یا اسم مدل درست نیست؛ کلید/مدل را بررسی و دوباره تست کن."))
                await safe_edit(q, txt + "\n\n" + _ai_status_text(storage.get_user(chat_id), chat_id),
                                reply_markup=_ai_keyboard(storage.get_user(chat_id)))

        elif d == "ai_analyze":
            if not aiclient.provider_order(u):
                await safe_edit(q, "❌ هیچ کلید AI ثبت نشده است.\nاول کلید Google AI Studio یا OpenRouter را ثبت کن و «📡 تست اتصال» را بزن.",
                                reply_markup=_ai_keyboard(u))
            else:
                await safe_edit(q, "🧠 در حال آماده‌سازی داده بازار و تحلیل با AI...")
                ctx_ai = None
                la = (sniper_last.get(chat_id, {}) or {}).get("last_analysis") or {}
                if la.get("asset"):
                    ctx_ai = _ai_ctx_from_last(la)
                else:
                    client = _make_data_client(u)
                    if client.simulation:
                        await safe_edit(q, "❌ برای گرفتن داده بازار، فریم auth (دمو یا واقعی) ثبت نشده است.\n"
                                           "از «➕ اضافه کردن اکانت (SSID)» فریم بفرست، یا اول «🔍 تحلیل لحظه‌ای بازار» را در پنل اسنایپر بزن.",
                                        reply_markup=_ai_keyboard(u))
                        ctx_ai = None
                    else:
                        data_demo = bool(_creds_for(u, True)["ssid"])
                        ok = await client.connect(timeout=15 if data_demo else 25)
                        if not data_demo:
                            _maybe_save_region(chat_id, u, client)
                        if not ok:
                            await safe_edit(q, "❌ اتصال برای دریافت داده بازار برقرار نشد (توکن Pocket Option کهنه/ردشده).",
                                            reply_markup=_ai_keyboard(u))
                        else:
                            collected = await _sniper_collect(client, u, {})
                            scans = collected.get("scans") or []
                            if scans:
                                scans_sorted = sorted(scans, key=lambda s: (bool(s["analysis"].get("eligible")),
                                                                             s["analysis"].get("score") or 0), reverse=True)
                                ctx_ai = _ai_ctx_from_scan(scans_sorted[0])
                                sniper_last.setdefault(chat_id, {})["last_analysis"] = {
                                    "asset": scans_sorted[0]["asset"], "payout": scans_sorted[0].get("payout"),
                                    **(scans_sorted[0]["analysis"] or {})}
                            else:
                                await safe_edit(q, "⚪ در اسکن لحظه‌ای هیچ دارایی هم‌جهتی با روند M5/M15 پیدا نشد؛ داده‌ای برای تحلیل AI نیست.\n"
                                                   "کمی صبر کن یا از پنل اسنایپر «تحلیل لحظه‌ای بازار» را بزن.",
                                                reply_markup=_ai_keyboard(u))
                        await client.disconnect()
                if ctx_ai is not None:
                    res = await aiclient.analyze_signal(u, ctx_ai)
                    ai_last.setdefault(chat_id, {})["last_verdict"] = res
                    await safe_edit(q, _ai_verdict_text(res, ctx_ai) +
                                    "\n\nاین تحلیل فقط نظر AI روی داده واقعی موتور است و جایگزین هیچ تضمینی نیست.",
                                    reply_markup=_ai_keyboard(storage.get_user(chat_id)))


    elif d in ("mode_setup", "mode_ai", "mode_smart", "mode_copy"):
        if d == "mode_setup":
            if not (_creds_for(u, (u.get("exec_account") or "demo") != "real")["ssid"]):
                await safe_edit(q,
                    "🎯 ترید با ستاپ\n❌ فریم auth ثبت نشده است.\n"
                    "از «➕ اضافه کردن اکانت (SSID)» اول فریم دمو را بفرست، بعد دوباره شروع را بزن.",
                    reply_markup=main_menu(u))
                return
            storage.update_user(chat_id, trade_mode="setup", sniper_enabled=1, ai_auto_analyze=1, auto_trade=0)
            sniper_tasks[chat_id] = asyncio.create_task(sniper_loop(chat_id, ctx.application))
            _has_ai = bool(aiclient.provider_order(storage.get_user(chat_id)))
            await safe_edit(q,
                "🎯 ترید با ستاپ‌های Silent Sniper شروع شد — اجرای روی حساب Pocket Option\n" +
                ("✅ AI Gate فعال است؛ نظر AI در تصمیم ورود لحاظ می‌شود." if _has_ai else
                 "⚠️ کلید AI ثبت نشده؛ فعلاً فقط ستاپ‌ها تحلیل می‌کنند. از پنل «🤖 هوش مصنوعی» کلید را ثبت کن.") +
                f"حساب اجرا: {'🔴 واقعی (پول واقعی)' if (u.get('exec_account') or 'demo') == 'real' else '🟢 دمو'}\nبرای توقف، دکمه اصلی شروع ترید را دوباره بزن.",
                reply_markup=main_menu(storage.get_user(chat_id)))
        elif d == "mode_copy":
            if chat_id in copy_tasks and not copy_tasks[chat_id].done():
                await safe_edit(q, _copy_snapshot_text(chat_id), reply_markup=_copy_keyboard())
                return
            _cfgc = _smart_cfg(chat_id)
            if _cfgc.kill_switch:
                await safe_edit(q, "🛑 کیل سوییچ Smart فعال است؛ اول در «🛡️ مدیریت ریسک» پنل Smart آن را خاموش کن.", reply_markup=main_menu(u))
                return
            _need_demo = bool(getattr(_cfgc, "force_demo", False)) or (u.get("exec_account") or "demo") != "real"
            if not (_creds_for(u, _need_demo)["ssid"]):
                await safe_edit(q,
                    "📋 کپی سیگنال Pocket\n❌ فریم حساب اجرا ثبت نشده است.\n"
                    "از «➕ اضافه کردن اکانت (SSID)» اول فریم حساب انتخابی (دمو/واقعی) را بفرست، بعد دوباره شروع را بزن.",
                    reply_markup=main_menu(u))
                return
            _sdc = copy_last.setdefault(chat_id, {})
            _sdc["feed_msg"] = q.message.message_id
            _sdc["feed_text"] = None
            copy_tasks[chat_id] = asyncio.create_task(copy_signal_loop(chat_id, ctx.application))
            await safe_edit(q,
                "📋 کپی سیگنال Pocket شروع شد\n"
                "سیگنال‌های بخش Signals وب روی همین اتصال شنیده می‌شوند؛ زمان رسیدن و انقضای هر سیگنال بررسی می‌شود و فقط سیگنال تازه روی حساب انتخابی کپی می‌شود.\n"
                "وضعیت زنده در همین پیام به‌روزرسانی می‌شود؛ پیام جدید باز نمی‌شود.\n"
                "⏳ در حال اتصال...",
                reply_markup=_copy_keyboard())
            return
        elif d == "mode_smart":
            if chat_id in smart_tasks and not smart_tasks[chat_id].done():
                await safe_edit(q, _smart_snapshot_text(chat_id), reply_markup=_smart_keyboard(storage.get_user(chat_id), _smart_cfg(chat_id)))
                return
            _cfg3 = _smart_cfg(chat_id)
            if _cfg3.kill_switch:
                await safe_edit(q, "🛑 کیل سوییچ Smart فعال است؛ اول در «🛡️ مدیریت ریسک» پنل Smart آن را خاموش کن.", reply_markup=main_menu(u))
                return
            if not (_creds_for(u, True)["ssid"]):
                await safe_edit(q,
                    "🔥 Smart — فشار زندهٔ کندل\n❌ فریم دمو ثبت نشده است.\n"
                    "از «➕ اضافه کردن اکانت (SSID)» اول فریم دمو را بفرست، بعد دوباره شروع را بزن.",
                    reply_markup=main_menu(u))
                return
            _cfg3.majority_pressure_mode = True
            _cfg3.force_demo = True
            _cfg3.expiry_mode = "same_candle"
            _smart_save_cfg(chat_id, _cfg3)
            _sd = smart_last.setdefault(chat_id, {})
            _sd["feed_msg"] = q.message.message_id
            _sd["feed_text"] = None
            smart_tasks[chat_id] = asyncio.create_task(smart_loop(chat_id, ctx.application))
            await safe_edit(q,
                "🔥 Smart — فشار زندهٔ کندل شروع شد (🟢 حساب دمو)\n"
                "تحلیل زندهٔ فشار خرید/فروش در همین پیام به‌روزرسانی می‌شود؛ پیام جدید باز نمی‌شود.\n"
                "جهت ترید از فشار غالب می‌آید: خرید بیشتر ← CALL، فروش بیشتر ← PUT (با گاردهای ریسک).\n"
                "⏳ در حال اتصال به حساب دمو...",
                reply_markup=_smart_keyboard(storage.get_user(chat_id), _cfg3))
            return
        else:
            if not aiclient.provider_order(u):
                await safe_edit(q,
                    "🤖 ترید با هوش مصنوعی\n❌ هیچ کلید AI ثبت نشده است.\n"
                    "اول از پنل هوش مصنوعی کلید Google AI Studio یا OpenRouter را ثبت و تست کن.",
                    reply_markup=InlineKeyboardMarkup([
                        [InlineKeyboardButton("🤖 پنل هوش مصنوعی", callback_data="ai_panel"),
                         InlineKeyboardButton("🏠 منوی اصلی", callback_data="back")]]))
                return
            if not (_creds_for(u, (u.get("exec_account") or "demo") != "real")["ssid"]):
                await safe_edit(q,
                    "🤖 ترید با هوش مصنوعی\n❌ فریم auth (برای داده بازار) ثبت نشده است.\n"
                    "از «➕ اضافه کردن اکانت (SSID)» اول فریم دمو را بفرست.",
                    reply_markup=main_menu(u))
                return
            storage.update_user(chat_id, trade_mode="ai", sniper_enabled=1, ai_auto_analyze=1, auto_trade=0)
            ai_tasks[chat_id] = asyncio.create_task(ai_trade_loop(chat_id, ctx.application))
            await safe_edit(q,
                "🤖 ترید با هوش مصنوعی شروع شد — اجرای روی حساب Pocket Option\n"
                f"حساب اجرا: {'🔴 واقعی (پول واقعی)' if (u.get('exec_account') or 'demo') == 'real' else '🟢 دمو'}\n"
                f"حداقل اعتماد AI برای باز کردن ترید: {int(storage.get_user(chat_id).get('ai_min_conf', 70) or 70)}٪\n"
                "AI خودش جهت ترید و زمان آن (ورود بعدی + انقضای ۶۰ ثانیه) را مشخص می‌کند و سیگنال را همین‌جا می‌فرستد.\n"
                "برای توقف، دکمه اصلی شروع ترید را دوباره بزن.",
                reply_markup=main_menu(storage.get_user(chat_id)))

    elif d == "back":
        await safe_edit(q, "منو:", reply_markup=main_menu(u))


# ---------- گفتگوهای متنی (مدیریت با step در user_data) ----------
async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    step = ctx.user_data.get("step")
    chat_id = update.effective_chat.id
    text = update.message.text.strip()

    if step in ("ai_model_google", "ai_model_openrouter"):
        prov = "google" if step == "ai_model_google" else "openrouter"
        parts = text.split()
        model = parts[0] if parts else ""
        _pat = r"^[A-Za-z0-9][A-Za-z0-9._\-]{2,119}$" if prov == "google" else r"^[A-Za-z0-9][A-Za-z0-9._\-/:]{2,119}$"
        if not re.match(_pat, model):
            await update.message.reply_text(
                "⚠️ این شبیه اسم مدل معتبر نیست. فقط نام دقیق مدل را در یک پیام بفرست (بدون فاصله و متن اضافه).\n"
                + ("مثلاً: gemini-2.0-flash" if prov == "google" else "مثلاً: openai/gpt-4o-mini یا google/gemini-2.0-flash-001")
                + "\nبرای انصراف: /cancel")
            return
        storage.update_user(chat_id, **{f"ai_model_{prov}": model})
        ctx.user_data["step"] = None
        await update.message.reply_text(
            f"✅ مدل {'Gemini' if prov == 'google' else 'OpenRouter'} ذخیره شد: {model}\n"
            "حالا «📡 تست اتصال» همان سرویس را بزن تا مطمئن شوی این مدل با کلید تو در دسترس است.",
            reply_markup=_ai_keyboard(storage.get_user(chat_id)))
        return

    if step in ("ai_google", "ai_openrouter"):
        prov = "google" if step == "ai_google" else "openrouter"
        parts = text.split()
        key = parts[0] if parts else ""
        if len(key) < 20 or (prov == "openrouter" and not key.startswith("sk-or-")):
            await update.message.reply_text(
                "⚠️ این شبیه کلید معتبر نیست (طول کم یا پیشوند اشتباه است).\n"
                + ("کلید OpenRouter با sk-or- شروع می‌شود. " if prov == "openrouter" else "کلید Google AI Studio معمولاً با AIza شروع می‌شود. ")
                + "دوباره بفرست یا /cancel بزن.")
            return
        storage.update_user(chat_id, **{f"ai_{prov}_key": key})
        ctx.user_data["step"] = None
        try:
            await update.message.delete()
        except Exception:
            pass
        await update.message.reply_text(
            f"✅ کلید {'Google AI Studio' if prov == 'google' else 'OpenRouter'} ثبت شد: {_mask_token(key)}\n"
            "حالا برگرد به پنل هوش مصنوعی و «📡 تست اتصال» همان سرویس را بزن.",
            reply_markup=_ai_keyboard(storage.get_user(chat_id)))
        return

    if step == "ssid":
        parsed = parse_auth_frame(text)
        if parsed.get("session") and parsed.get("uid"):
            _demo = _save_parsed_account(chat_id, parsed, bool(storage.get_user(chat_id)["is_demo"]))
            ctx.user_data["step"] = None
            ctx.user_data.pop("ssid", None)
            await update.message.reply_text(_saved_reply(parsed, _demo, chat_id),
                                            reply_markup=main_menu(storage.get_user(chat_id)))
            return
        if parsed.get("session"):
            if len(parsed["session"]) < 24:
                await update.message.reply_text(
                    f"⚠️ این توکن فقط {len(parsed['session'])} کاراکتر است و احتمالاً اشتباه برداشته شده!\n"
                    "کل پیام 42[\"auth\",{...}] را از Network -> WS -> Messages کپی کن و بفرست "
                    "(توکن معمولاً ۳۲ کاراکتر است). برای انصراف: /cancel")
                return
            ctx.user_data["ssid"] = parsed["session"]
            ctx.user_data["dialect"] = parsed.get("dialect") or "session"
            ctx.user_data["lang"] = parsed.get("lang") or "en"
            ctx.user_data["auth_url"] = parsed.get("current_url") or ""
            ctx.user_data["step"] = "uid"
            await update.message.reply_text("توکن را گرفتم ✅ حالا UID عددی حسابت را بفرست:")
            return
        await update.message.reply_text(
            "⚠️ این را نفهمیدم. یا کل فریم auth را بفرست (42[\"auth\",{...}]) "
            "یا توکن کامل (معمولاً ۳۲ کاراکتر). برای انصراف: /cancel")
        return

    if step == "uid":
        try:
            uid = int(text)
        except ValueError:
            await update.message.reply_text("UID باید عدد باشد. دوباره بفرست یا /cancel")
            return
        _p = "real" if not storage.get_user(chat_id)["is_demo"] else "demo"
        storage.update_user(chat_id, uid=uid,
                            **{f"{_p}_ssid": ctx.user_data.get("ssid", ""),
                               f"{_p}_dialect": ctx.user_data.get("dialect") or "session",
                               f"{_p}_lang": ctx.user_data.get("lang") or "en",
                               f"{_p}_url": ctx.user_data.get("auth_url") or ""})
        ctx.user_data["step"] = None
        await update.message.reply_text(
            "✅ اکانت ذخیره شد. اول با حالت دمو تست کن.\n"
            "⚠️ SSID مثل رمز عبور است — آن را با کسی به اشتراک نگذار و هر وقت لاگ‌اوت کنی باطل می‌شود.",
            reply_markup=main_menu(storage.get_user(chat_id)))
        return

    if step == "real_confirm":
        ctx.user_data["step"] = None
        if text == "REAL":
            storage.update_user(chat_id, is_demo=0)
            await update.message.reply_text("🔴 حالت واقعی فعال شد. مراقب سرمایه‌ات باش!",
                                            reply_markup=main_menu(storage.get_user(chat_id)))
        else:
            await update.message.reply_text("❌ تأیید نشد — در حالت دمو ماندی.",
                                            reply_markup=main_menu(storage.get_user(chat_id)))
        return

    # پیست مستقیم فریم auth (بدون زدن دکمه) هم قبول است
    parsed = parse_auth_frame(text)
    if parsed.get("session") and parsed.get("uid"):
        _demo = _save_parsed_account(chat_id, parsed, bool(storage.get_user(chat_id)["is_demo"]))
        await update.message.reply_text(_saved_reply(parsed, _demo, chat_id),
                                        reply_markup=main_menu(storage.get_user(chat_id)))
        return

    # متن بدون step -> نمایش منو
    await update.message.reply_text("از دکمه‌های منو استفاده کن:", reply_markup=main_menu(storage.get_user(chat_id)))


async def cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data["step"] = None
    await update.message.reply_text("لغو شد.", reply_markup=main_menu(storage.get_user(update.effective_chat.id)))


def start_health_server():
    """اگر پلتفرم میزبان پورت می‌خواهد (Uppcoder, Render, Koyeb ...) یک وب‌سرور کوچک بالا می‌آورد.
    ربات تلگرام با Long Polling کار می‌کند و به پورت نیازی ندارد، ولی بعضی پلتفرم‌ها
    اپی که پورت باز نکند را «کرش‌کرده» حساب می‌کنند. با تنظیم متغیر PORT فعال می‌شود."""
    port = os.environ.get("PORT")
    if not port:
        return
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"Pocket Option bot is alive"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_HEAD(self):
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer(("0.0.0.0", int(port)), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log.info("health server on 0.0.0.0:%s", port)


async def log_update(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """هر آپدیتی که به ربات می‌رسد را لاگ می‌کند (برای عیب‌یابی دکمه‌ها)."""
    try:
        if update.callback_query is not None:
            log.info("🔘 CALLBACK RECEIVED: %s", update.callback_query.data)
        elif update.message is not None and update.message.text:
            _t = update.message.text
            if re.search(r"(AIza[0-9A-Za-z_-]{8,}|sk-or-[0-9A-Za-z_-]{8,})", _t):
                log.info("💬 MESSAGE RECEIVED: ***AI-KEY***")
            else:
                log.info("💬 MESSAGE RECEIVED: %s", _t[:40])
    except Exception:
        pass


async def on_error(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """خطاها را در لاگ ثبت و به کاربر هم گزارش می‌کند تا دیگر «سکوت» نبینیم."""
    log.exception("handler error: %s", ctx.error)
    if isinstance(ctx.error, (TimedOut, NetworkError)):
        return  # خطای موقت شبکه تلگرام: فقط در لاگ، بدون هشدار به کاربر
    try:
        if update and update.effective_chat:
            await ctx.bot.send_message(
                update.effective_chat.id,
                f"⚠️ خطا:\n{type(ctx.error).__name__}: {ctx.error}")
        elif update and update.callback_query:
            await update.callback_query.answer(
                f"⚠️ {type(ctx.error).__name__}: {str(ctx.error)[:150]}", show_alert=True)
    except Exception:
        pass


def main():
    if not TOKEN:
        raise SystemExit("TELEGRAM_BOT_TOKEN در .env تنظیم نشده!")
    start_health_server()
    storage.init_db()
    app = Application.builder().token(TOKEN).build()

    from telegram.ext import TypeHandler
    app.add_handler(TypeHandler(object, log_update), group=-1)
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("menu", menu))
    app.add_handler(CommandHandler("cancel", cancel))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_error_handler(on_error)

    print("🤖 Bot started...")
    # allowed_updates را صریح می‌دهیم تا کلیک دکمه‌ها (callback_query) حتماً دریافت شود
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()
