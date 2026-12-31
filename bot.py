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
from pocket_client import PocketClient

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("bot")

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
tasks: dict[int, asyncio.Task] = {}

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
        [InlineKeyboardButton("🔍 اسکن خودکار همه ارزها", callback_data="scan_now"),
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
        f"حالت انتخاب ارز: خودکار — همه ارزهای فعال (بهترین درصد اول)\n\n"
        "⚠️ اول حتماً در دمو تست کن. هیچ رباتی سود تضمینی ندارد.\n"
        "برای اتصال واقعی، از دکمه «اضافه کردن اکانت» SSID را وارد کن.",
        reply_markup=main_menu(u))


async def menu(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u = storage.get_user(update.effective_chat.id)
    await update.message.reply_text("منو:", reply_markup=main_menu(u))


# ---------- حلقه ترید خودکار ----------
async def trade_loop(chat_id: int, app):
    user = storage.get_user(chat_id)
    client = PocketClient(user["ssid"], user["uid"], bool(user["is_demo"]), assets=None)
    ok = await client.connect()
    mode = "demo" if user["is_demo"] else "real"
    await app.bot.send_message(chat_id,
        f"🤖 ترید خودکار شروع شد — حالت {'دمو' if user['is_demo'] else 'واقعی'}"
        f"{' (شبیه‌سازی، بدون SSID)' if client.simulation else ''}\n"
        f"اتصال: {'✅' if ok else '❌ ناموفق — تریدها شبیه‌سازی می‌شوند'}")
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
                                               min_confidence=user["min_confidence"])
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
        await safe_edit(q, "🔍 در حال اسکن خودکار همه ارزهای فعال... ممکن است کمی طول بکشد.")
        mode_label = "🟢 دمو" if u["is_demo"] else "🔴 واقعی"
        client = PocketClient(u["ssid"], u["uid"], bool(u["is_demo"]), assets=None)
        ok = await client.connect()
        if client.simulation:
            conn = "⚠️ شبیه‌سازی — SSID/UID متصل نیست (کندل‌ها مصنوعی‌اند)"
        elif ok:
            conn = "✅ اتصال به Pocket Option برقرار است"
        else:
            conn = "❌ اتصال برقرار نشد (SSID منقضی یا UID اشتباه)"
        results = []
        if ok:
            results = await client.scan_assets(timeframe=60, count=60,
                                               min_confidence=u["min_confidence"])
        await client.disconnect()
        lines = [f"🔍 اسکن خودکار همه ارزها — حالت {mode_label}", conn,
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
                PocketClient.fetch_all_balances(u["ssid"], u["uid"]), timeout=30)
        except asyncio.TimeoutError:
            await safe_edit(q,
                "💰 بالانس‌ها\n\n"
                "⏱️ دریافت بالانس طول کشید و سرور جواب نداد.\n"
                "SSID ممکن است منقضی باشد یا سرور واقعی برای این سشن در دسترس نباشد.\n"
                "دوباره دکمه بالانس را بزن؛ اگر باز هم طول کشید، SSID تازه بگیر و وارد کن.",
                reply_markup=main_menu(storage.get_user(chat_id)))
            return
        await safe_edit(q,
            "💰 بالانس‌ها\n\n"
            f"🟢 دمو: {balances.get('demo')}\n"
            f"🔴 واقعی: {balances.get('real')}\n\n"
            f"حالت فعلی ربات: {mode_label}\n"
            "اتصال: ✅ SSID + UID ثبت شده و احراز هویت انجام شد",
            reply_markup=main_menu(storage.get_user(chat_id)))

    elif d == "add_account":
        ctx.user_data["step"] = "ssid"
        await safe_edit(q, 
            "➕ اضافه کردن اکانت Pocket Option\n\n"
            "SSID و UID را از مرورگر بردار (راهنما در README):\n"
            "1) در مرورگر وارد pocketoption.com شو و اکانت دمو را انتخاب کن\n"
            "2) F12 -> Application -> Cookies -> pocketoption.com -> مقدار ssid\n"
            "3) UID را از پیام auth در تب Network (WS) بردار\n"
            "مقدار sessionToken را کامل کپی کن (معمولاً ۳۲ کاراکتر)؛ SSID کوتاه یعنی اشتباه برداشتی.\n\n"
            "حالا SSID را بفرست (یا /cancel):")

    elif d == "settings":
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("مبلغ +0.5$", callback_data="amt_up"),
             InlineKeyboardButton("مبلغ -0.5$", callback_data="amt_down")],
            [InlineKeyboardButton("مدت 30s", callback_data="dur_30"),
             InlineKeyboardButton("مدت 60s", callback_data="dur_60"),
             InlineKeyboardButton("مدت 120s", callback_data="dur_120")],
            [InlineKeyboardButton("🔙 منو", callback_data="back")],
        ])
        await safe_edit(q, 
            f"⚙️ مبلغ: {u['amount']}$ | مدت: {u['duration']}s | حد ضرر روزانه: {u['daily_loss_limit']}$\n"
            f"حد نصاب اطمینان: {u['min_confidence']}٪", reply_markup=kb)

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
        ssid_val = text.strip().strip('"').strip("'")
        if len(ssid_val) < 24:
            await update.message.reply_text(
                f"⚠️ این SSID فقط {len(ssid_val)} کاراکتر است و احتمالاً اشتباه برداشته شده!\n"
                "مقدار کامل sessionToken را از پیام 42[\"auth\",{...}] در Network -> WS کپی کن "
                "(معمولاً ۳۲ کاراکتر) و دوباره بفرست. برای انصراف: /cancel")
            return
        ctx.user_data["ssid"] = ssid_val
        ctx.user_data["step"] = "uid"
        await update.message.reply_text("حالا UID عددی حسابت را بفرست (از پیام auth در Network -> WS):")
        return

    if step == "uid":
        try:
            uid = int(text)
        except ValueError:
            await update.message.reply_text("UID باید عدد باشد. دوباره بفرست یا /cancel")
            return
        storage.update_user(chat_id, ssid=ctx.user_data.get("ssid", ""), uid=uid)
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
