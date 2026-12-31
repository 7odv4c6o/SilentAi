"""
ربات تلگرام ترید Pocket Option — دمو پیش‌فرض، سوییچ به واقعی با تأیید دو مرحله‌ای
اجرا:  python bot.py
توکن را در فایل .env بگذارید (هرگز در کد هاردکد نکنید).
"""
from __future__ import annotations
import asyncio
import logging
import os

from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler,
                          ContextTypes, ConversationHandler, MessageHandler, filters)

import storage
from analysis import analyze
from pocket_client import PocketClient, parse_auth_frame

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("bot")

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
tasks: dict[int, asyncio.Task] = {}


def _make_client(u: dict, assets=None) -> PocketClient:
    return PocketClient(u.get("ssid", "") or "", u.get("uid", 0) or 0,
                        bool(u["is_demo"]) if u.get("is_demo") is not None else True,
                        assets=assets,
                        dialect=u.get("auth_dialect") or "session",
                        lang=u.get("auth_lang") or "en",
                        auth_url=u.get("auth_url") or "")


def _save_parsed_account(chat_id: int, parsed: dict):
    storage.update_user(chat_id, ssid=parsed["session"], uid=int(parsed["uid"]),
                        auth_dialect=parsed.get("dialect") or "session",
                        auth_lang=parsed.get("lang") or "en",
                        auth_url=parsed.get("current_url") or "")


def _saved_reply(parsed: dict) -> str:
    dlabel = "جدید (sessionToken)" if parsed.get("dialect") == "token" else "قدیمی (session)"
    return (f"✅ اکانت ذخیره شد!\n"
            f"UID: {parsed['uid']} | نوع اتصال: {dlabel} | طول توکن: {len(parsed['session'])}\n"
            "حالا دکمه «💰 بالانس» را بزن تا اتصال تست شود.\n"
            "⚠️ اگر پیامت حاوی توکن بود، پاکش کن — توکن را با کسی به اشتراک نگذار.")

# ---------- منو ----------
def main_menu(user: dict) -> InlineKeyboardMarkup:
    mode = "🟢 دمو" if user["is_demo"] else "🔴 واقعی"
    auto = "⏸ توقف ترید خودکار" if user["auto_trade"] else "▶️ شروع ترید خودکار"
    kb = [
        [InlineKeyboardButton(auto, callback_data="toggle_auto")],
        [InlineKeyboardButton(f"🔄 اکانت فعلی: {mode} — تغییر", callback_data="switch_mode")],
        [InlineKeyboardButton("📊 آمار (سود/ضرر/وین‌ریت)", callback_data="stats"),
         InlineKeyboardButton("📈 آمار به تفکیک ارز", callback_data="stats_asset")],
        [InlineKeyboardButton("📜 آخرین تریدها", callback_data="history"),
         InlineKeyboardButton("💰 بالانس", callback_data="balance")],
        [InlineKeyboardButton("🔍 اسکن ارزهای payout بالا", callback_data="scan_now"),
         InlineKeyboardButton("➕ اضافه کردن اکانت (SSID)", callback_data="add_account")],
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
        "برای اتصال واقعی، از دکمه «اضافه کردن اکانت» SSID را وارد کن.",
        reply_markup=main_menu(u))


async def menu(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u = storage.get_user(update.effective_chat.id)
    await update.message.reply_text("منو:", reply_markup=main_menu(u))


# ---------- حلقه ترید خودکار ----------
async def trade_loop(chat_id: int, app):
    user = storage.get_user(chat_id)
    client = _make_client(user, assets=None)
    ok = await client.connect()
    mode = "demo" if user["is_demo"] else "real"
    if client.simulation:
        conn_txt = "⚠️ شبیه‌سازی — SSID/UID وارد نشده"
    elif ok:
        conn_txt = "✅ اتصال به Pocket Option برقرار است"
    else:
        conn_txt = "❌ اتصال برقرار نشد — توکن کهنه/ردشده است؛ فریم auth تازه بفرست"
    await app.bot.send_message(chat_id,
        f"🤖 ترید خودکار شروع شد — حالت {'دمو' if user['is_demo'] else 'واقعی'}\n"
        f"اتصال: {conn_txt}")
    try:
        while True:
            user = storage.get_user(chat_id)
            if not user["auto_trade"]:
                break
            if storage.today_profit(chat_id) <= -abs(user["daily_loss_limit"]):
                storage.update_user(chat_id, auto_trade=0)
                await app.bot.send_message(chat_id,
                    "🛑 حد ضرر روزانه رسید — ترید خودکار متوقف شد.")
                break
            # اسکن خودکار همه ارزهای فعال و انتخاب بهترین سیگنال (اطمینان، بعد payout)
            results = await client.scan_assets(timeframe=60, count=60,
                                               min_confidence=user["min_confidence"],
                                               min_payout=int(user.get("min_payout", 90) or 0))
            user = storage.get_user(chat_id)
            if not user["auto_trade"]:
                break
            candidates = [r for r in results if r.get("signal")]
            if candidates:
                best = candidates[0]
                asset = best["asset"]
                payout_txt = f" | payout {best['payout']}٪" if best.get("payout") else ""
                log.info("auto-scan best: %s %s conf=%s%% payout=%s%%",
                         asset, best["signal"], best.get("confidence", 0), best.get("payout", 0))
                tid = storage.add_trade(chat_id, asset, best["signal"],
                                        user["amount"], user["duration"], mode)
                await app.bot.send_message(chat_id,
                    f"🎯 بهترین سیگنال خودکار: {best['signal']} روی {asset} | اطمینان {best['confidence']}٪{payout_txt}\n"
                    f"مبلغ {user['amount']}$ | مدت {user['duration']}s\n"
                    f"دلیل‌ها: {'؛ '.join(best.get('reasons', [])[:3])}")
                res = await client.place_order(asset, user["amount"], best["signal"], user["duration"])
                if res.get("ok"):
                    storage.close_trade(tid, "win" if res["win"] else "loss", res["profit"])
                    emoji = "✅ سود" if res["win"] else "❌ ضرر"
                    await app.bot.send_message(chat_id,
                        f"{emoji} — {asset} {best['signal']} | سود/ضرر: {res['profit']:+.2f}$")
                else:
                    try:
                        storage.delete_trade(tid)
                    except Exception:
                        storage.close_trade(tid, "error", 0)
                    await app.bot.send_message(chat_id, f"⚠️ خطا در ثبت ترید: {res.get('error')}")
                await asyncio.sleep(3)
            else:
                top = results[0] if results else {}
                log.info("auto-scan %s: سیگنالی بالای حدنصاب نبود (بهترین: %s با %s٪ payout=%s٪، بررسی‌شده: %s ارز)",
                         chat_id, top.get("asset"), top.get("confidence", 0),
                         top.get("payout", 0), len(results))

            log.info("trade_loop %s: یک دور اسکن تمام شد، ۱۵ ثانیه صبر", chat_id)
            await asyncio.sleep(15)
    except asyncio.CancelledError:
        pass
    finally:
        await client.disconnect()
        await app.bot.send_message(chat_id, "⏹ ترید خودکار متوقف شد.")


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
        if u["auto_trade"]:
            storage.update_user(chat_id, auto_trade=0)
            if chat_id in tasks:
                tasks[chat_id].cancel()
            await safe_edit(q, "⏸ متوقف شد.", reply_markup=main_menu(storage.get_user(chat_id)))
        else:
            if not u["is_demo"]:
                await safe_edit(q, 
                    "🔴 حالت واقعی فعال است! برای شروع، اول بنویس: CONFIRM_REAL\n"
                    "یا برگرد به دمو.", reply_markup=main_menu(u))
                return
            storage.update_user(chat_id, auto_trade=1)
            tasks[chat_id] = asyncio.create_task(trade_loop(chat_id, ctx.application))
            await safe_edit(q, "▶️ ترید خودکار در حالت دمو شروع شد...", reply_markup=main_menu(storage.get_user(chat_id)))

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
        ok = await client.connect()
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
        if not u["ssid"] or not u["uid"]:
            await safe_edit(q,
                "💰 بالانس‌ها\n\n"
                "⚠️ اکانتی متصل نیست!\n"
                "دکمه «➕ اضافه کردن اکانت (SSID)» را بزن و SSID و UID را وارد کن.",
                reply_markup=main_menu(u))
            return
        await safe_edit(q, "💰 در حال دریافت بالانس دمو و واقعی از Pocket Option... چند ثانیه صبر کن.")
        try:
            balances = await asyncio.wait_for(
                PocketClient.fetch_all_balances(
                    u["ssid"], u["uid"],
                    dialect=u.get("auth_dialect") or "session",
                    lang=u.get("auth_lang") or "en",
                    auth_url=u.get("auth_url") or ""), timeout=30)
        except asyncio.TimeoutError:
            await safe_edit(q,
                "💰 بالانس‌ها\n\n"
                "⏱️ دریافت بالانس طول کشید و سرور جواب نداد.\n"
                "SSID ممکن است منقضی باشد یا سرور واقعی برای این سشن در دسترس نباشد.\n"
                "دوباره دکمه بالانس را بزن؛ اگر باز هم طول کشید، SSID تازه بگیر و وارد کن.",
                reply_markup=main_menu(storage.get_user(chat_id)))
            return
        _ok = any(str(balances.get(k, ""))[:1].isdigit() for k in ("demo", "real"))
        conn_line = ("✅ اتصال برقرار شد" if _ok else
                     "❌ احراز هویت نشد — توکن کهنه/ردشده است؛ فریم auth تازه بفرست")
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
            "ساده‌ترین راه: کل پیام auth مرورگر را اینجا پیست کن. ربات خودش "
            "SSID و UID را از آن درمی‌آورد — لازم نیست جدا جدا بفرستی:\n\n"
            "1) در مرورگر وارد حساب شو و صفحه ترید را باز کن:\n"
            "   دمو: p.finance/.../cabinet/demo-quick-high-low\n"
            "   واقعی: p.finance/.../cabinet/quick-high-low\n"
            "2) F12 -> Network -> WS -> روی اتصال demo-api-eu (دمو) یا api-eu (واقعی) کلیک کن\n"
            "3) تب Messages -> پیام خروجی 42[\"auth\",{...}] را کامل کپی کن\n"
            "4) همینجا پیستش کن و بفرست ✅\n\n"
            "راه قدیمی هم هست: فقط توکن (session/sessionToken) را بفرست، بعد UID را جدا می‌پرسد.\n"
            "⚠️ توکن را هیچ‌جا (حتی اینجا در چت با من) نفرست؛ فقط داخل ربات. بعد از لاگ‌اوت هم باطل می‌شود.\n\n"
            "حالا فریم auth را بفرست (یا /cancel):")

    elif d == "settings":
        pay_now = int(u.get("min_payout", 90) or 0)
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("مبلغ +0.5$", callback_data="amt_up"),
             InlineKeyboardButton("مبلغ -0.5$", callback_data="amt_down")],
            [InlineKeyboardButton("مدت 30s", callback_data="dur_30"),
             InlineKeyboardButton("مدت 60s", callback_data="dur_60"),
             InlineKeyboardButton("مدت 120s", callback_data="dur_120")],
            [InlineKeyboardButton("payout ≥90٪", callback_data="pay_90"),
             InlineKeyboardButton("≥85٪", callback_data="pay_85"),
             InlineKeyboardButton("≥80٪", callback_data="pay_80"),
             InlineKeyboardButton("همه ارزها", callback_data="pay_0")],
            [InlineKeyboardButton("🔙 منو", callback_data="back")],
        ])
        await safe_edit(q,
            f"⚙️ مبلغ: {u['amount']}$ | مدت: {u['duration']}s | حد ضرر روزانه: {u['daily_loss_limit']}$\n"
            f"حد نصاب اطمینان: {u['min_confidence']}٪\n"
            f"حداقل payout برای اسکن/ترید: {('≥' + str(pay_now) + '٪') if pay_now else 'همه ارزها'}",
            reply_markup=kb)

    elif d.startswith("pay_"):
        storage.update_user(chat_id, min_payout=int(d.split("_")[1]))
        await safe_edit(q, "✅ فیلتر payout به‌روز شد. اسکن بعدی فقط ارزهای بالاتر از این درصد را بررسی می‌کند.",
                        reply_markup=main_menu(storage.get_user(chat_id)))

    elif d.startswith("amt_"):
        delta = 0.5 if d == "amt_up" else -0.5
        storage.update_user(chat_id, amount=max(0.5, round(u["amount"] + delta, 2)))
        await safe_edit(q, "✅ مبلغ به‌روز شد.", reply_markup=main_menu(storage.get_user(chat_id)))

    elif d.startswith("dur_"):
        storage.update_user(chat_id, duration=int(d.split("_")[1]))
        await safe_edit(q, "✅ مدت به‌روز شد.", reply_markup=main_menu(storage.get_user(chat_id)))

    elif d == "back":
        await safe_edit(q, "منو:", reply_markup=main_menu(u))


# ---------- گفتگوهای متنی (مدیریت با step در user_data) ----------
async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    step = ctx.user_data.get("step")
    chat_id = update.effective_chat.id
    text = update.message.text.strip()

    if text == "CONFIRM_REAL":
        u = storage.get_user(chat_id)
        if u["is_demo"]:
            await update.message.reply_text("الان در حالت دمو هستی؛ برای ترید واقعی اول از دکمه تغییر اکانت REAL را تأیید کن.",
                                            reply_markup=main_menu(u))
        elif chat_id in tasks and not tasks[chat_id].done():
            await update.message.reply_text("ترید خودکار واقعی همین حالا در حال اجراست.", reply_markup=main_menu(u))
        else:
            storage.update_user(chat_id, auto_trade=1)
            tasks[chat_id] = asyncio.create_task(trade_loop(chat_id, ctx.application))
            await update.message.reply_text("🔴 ترید خودکار واقعی شروع شد. مراقب سرمایه‌ات باش!",
                                            reply_markup=main_menu(storage.get_user(chat_id)))
        return

    if step == "ssid":
        parsed = parse_auth_frame(text)
        if parsed.get("session") and parsed.get("uid"):
            _save_parsed_account(chat_id, parsed)
            ctx.user_data["step"] = None
            ctx.user_data.pop("ssid", None)
            await update.message.reply_text(_saved_reply(parsed),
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
        storage.update_user(chat_id, ssid=ctx.user_data.get("ssid", ""), uid=uid,
                            auth_dialect=ctx.user_data.get("dialect") or "session",
                            auth_lang=ctx.user_data.get("lang") or "en",
                            auth_url=ctx.user_data.get("auth_url") or "")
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
        _save_parsed_account(chat_id, parsed)
        await update.message.reply_text(_saved_reply(parsed),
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
            log.info("💬 MESSAGE RECEIVED: %s", update.message.text[:40])
    except Exception:
        pass


async def on_error(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """خطاها را در لاگ ثبت و به کاربر هم گزارش می‌کند تا دیگر «سکوت» نبینیم."""
    log.exception("handler error: %s", ctx.error)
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
