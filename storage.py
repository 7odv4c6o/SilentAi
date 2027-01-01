"""ذخیره‌سازی SQLite — کاربران، تنظیمات و تاریخچه تریدها (آمار سود/ضرر)."""
from __future__ import annotations
import sqlite3
import threading
import time

DB_PATH = "bot.db"
_lock = threading.Lock()

DEFAULT_ASSETS = ["EURUSD_otc", "GBPUSD_otc", "EURGBP_otc", "USDJPY_otc", "AUDCAD_otc"]


def _conn():
    c = sqlite3.connect(DB_PATH, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c


def init_db():
    with _lock, _conn() as c:
        c.execute("""
            CREATE TABLE IF NOT EXISTS users (
                chat_id INTEGER PRIMARY KEY,
                ssid TEXT DEFAULT '',
                uid INTEGER DEFAULT 0,
                is_demo INTEGER DEFAULT 1,
                amount REAL DEFAULT 1.0,
                duration INTEGER DEFAULT 60,
                assets TEXT DEFAULT '',
                auto_trade INTEGER DEFAULT 0,
                daily_loss_limit REAL DEFAULT 10.0,
                min_confidence INTEGER DEFAULT 62,
                auth_dialect TEXT DEFAULT 'session',
                auth_lang TEXT DEFAULT 'en',
                auth_url TEXT DEFAULT '',
                min_payout INTEGER DEFAULT 90,
                demo_ssid TEXT DEFAULT '',
                demo_dialect TEXT DEFAULT 'session',
                demo_lang TEXT DEFAULT 'en',
                demo_url TEXT DEFAULT '',
                real_ssid TEXT DEFAULT '',
                real_dialect TEXT DEFAULT 'session',
                real_lang TEXT DEFAULT 'en',
                real_url TEXT DEFAULT '',
                real_region TEXT DEFAULT '',
                sniper_enabled INTEGER DEFAULT 0,
                sniper_setup1 INTEGER DEFAULT 1,
                sniper_setup2 INTEGER DEFAULT 1,
                paper_initial_balance REAL DEFAULT 1000.0,
                ai_google_key TEXT DEFAULT '',
                ai_openrouter_key TEXT DEFAULT '',
                ai_provider TEXT DEFAULT 'auto',
                ai_auto_analyze INTEGER DEFAULT 0,
                ai_model_google TEXT DEFAULT 'gemini-2.0-flash',
                ai_model_openrouter TEXT DEFAULT 'google/gemini-2.0-flash-001',
                main_engine TEXT DEFAULT 'sniper',
                ai_gate INTEGER DEFAULT 1,
                sniper_level TEXT DEFAULT 'strict',
                trade_mode TEXT DEFAULT 'setup',
                ai_min_conf INTEGER DEFAULT 70,
                live_feed INTEGER DEFAULT 1,
                ai_prefilter INTEGER DEFAULT 1,
                exec_account TEXT DEFAULT 'demo',
                stake_pct REAL DEFAULT 1.0,
                fixed_stake_usd REAL DEFAULT 1.0,
                timed_entry INTEGER DEFAULT 1,
                smart_cfg TEXT DEFAULT '{}'
            )""")
        # مهاجرت دیتابیس‌های قدیمی: ستون‌های جدید را اضافه کن
        cols = {r[1] for r in c.execute("PRAGMA table_info(users)")}
        for name, ddl in (("auth_dialect", "TEXT DEFAULT 'session'"),
                          ("auth_lang", "TEXT DEFAULT 'en'"),
                          ("auth_url", "TEXT DEFAULT ''"),
                          ("min_payout", "INTEGER DEFAULT 90"),
                          ("demo_ssid", "TEXT DEFAULT ''"),
                          ("demo_dialect", "TEXT DEFAULT 'session'"),
                          ("demo_lang", "TEXT DEFAULT 'en'"),
                          ("demo_url", "TEXT DEFAULT ''"),
                          ("real_ssid", "TEXT DEFAULT ''"),
                          ("real_dialect", "TEXT DEFAULT 'session'"),
                          ("real_lang", "TEXT DEFAULT 'en'"),
                          ("real_url", "TEXT DEFAULT ''"),
                          ("real_region", "TEXT DEFAULT ''"),
                          ("sniper_enabled", "INTEGER DEFAULT 0"),
                          ("sniper_setup1", "INTEGER DEFAULT 1"),
                          ("sniper_setup2", "INTEGER DEFAULT 1"),
                          ("paper_initial_balance", "REAL DEFAULT 1000.0"),
                          ("ai_google_key", "TEXT DEFAULT ''"),
                          ("ai_openrouter_key", "TEXT DEFAULT ''"),
                          ("ai_provider", "TEXT DEFAULT 'auto'"),
                          ("ai_auto_analyze", "INTEGER DEFAULT 0"),
                          ("ai_model_google", "TEXT DEFAULT 'gemini-2.0-flash'"),
                          ("ai_model_openrouter", "TEXT DEFAULT 'google/gemini-2.0-flash-001'"),
                          ("main_engine", "TEXT DEFAULT 'sniper'"),
                          ("ai_gate", "INTEGER DEFAULT 1"),
                          ("sniper_level", "TEXT DEFAULT 'strict'"),
                          ("trade_mode", "TEXT DEFAULT 'setup'"),
                          ("ai_min_conf", "INTEGER DEFAULT 70"),
                          ("live_feed", "INTEGER DEFAULT 1"),
                          ("ai_prefilter", "INTEGER DEFAULT 1"),
                          ("exec_account", "TEXT DEFAULT 'demo'"),
                          ("stake_pct", "REAL DEFAULT 1.0"),
                          ("fixed_stake_usd", "REAL DEFAULT 1.0"),
                          ("timed_entry", "INTEGER DEFAULT 1"),
                          ("smart_cfg", "TEXT DEFAULT '{}'")):
            if name not in cols:
                c.execute(f"ALTER TABLE users ADD COLUMN {name} {ddl}")
        # کپی توکن قدیمی (که دمو بود) به اسلات دمو
        c.execute("""UPDATE users SET demo_ssid=ssid, demo_dialect=auth_dialect,
                     demo_lang=auth_lang, demo_url=auth_url
                     WHERE (demo_ssid IS NULL OR demo_ssid='') AND ssid != ''""")
        c.execute("""
            CREATE TABLE IF NOT EXISTS paper_trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER,
                asset TEXT,
                direction TEXT,
                setup TEXT,
                score INTEGER DEFAULT 0,
                amount REAL DEFAULT 0,
                payout REAL DEFAULT 0,
                entry_price REAL DEFAULT 0,
                exit_price REAL DEFAULT 0,
                entry_time REAL,
                expiry_time REAL,
                close_time REAL,
                result TEXT DEFAULT 'open',
                profit REAL DEFAULT 0,
                market_type TEXT DEFAULT '',
                signal_key TEXT DEFAULT '',
                message_id INTEGER DEFAULT 0,
                reasons TEXT DEFAULT ''
            )""")
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_paper_signal ON paper_trades(chat_id, signal_key) WHERE signal_key != ''")
        c.execute("""
            CREATE TABLE IF NOT EXISTS sniper_state (
                chat_id INTEGER PRIMARY KEY,
                state_date TEXT DEFAULT '',
                day_start_balance REAL DEFAULT 0,
                stopped_reason TEXT DEFAULT '',
                last_trade_ts REAL DEFAULT 0
            )""")
        c.execute("""
            CREATE TABLE IF NOT EXISTS sniper_rejections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER, asset TEXT, setup TEXT, direction TEXT,
                score INTEGER DEFAULT 0, payout REAL DEFAULT 0,
                reasons TEXT DEFAULT '', created_at REAL
            )""")
        c.execute("""
            CREATE TABLE IF NOT EXISTS sniper_backtests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER, created_at REAL, report_json TEXT DEFAULT ''
            )""")
        c.execute("""
            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER,
                asset TEXT,
                direction TEXT,
                amount REAL,
                duration INTEGER,
                result TEXT DEFAULT 'pending',
                profit REAL DEFAULT 0,
                mode TEXT DEFAULT 'demo',
                opened_at REAL,
                closed_at REAL
            )""")
        c.commit()


def get_user(chat_id: int) -> dict:
    with _lock, _conn() as c:
        row = c.execute("SELECT * FROM users WHERE chat_id=?", (chat_id,)).fetchone()
        if row is None:
            c.execute("INSERT INTO users (chat_id, assets) VALUES (?, ?)",
                      (chat_id, ",".join(DEFAULT_ASSETS)))
            c.commit()
            row = c.execute("SELECT * FROM users WHERE chat_id=?", (chat_id,)).fetchone()
        u = dict(row)
        for _k, _d in (("auth_dialect", "session"), ("auth_lang", "en"),
                       ("auth_url", ""), ("min_payout", 90),
                       ("demo_ssid", ""), ("demo_dialect", "session"),
                       ("demo_lang", "en"), ("demo_url", ""),
                       ("real_ssid", ""), ("real_dialect", "session"),
                       ("real_lang", "en"), ("real_url", ""), ("real_region", ""),
                       ("sniper_enabled", 0), ("sniper_setup1", 1),
                       ("sniper_setup2", 1), ("paper_initial_balance", 1000.0),
                       ("ai_google_key", ""), ("ai_openrouter_key", ""),
                       ("ai_provider", "auto"), ("ai_auto_analyze", 0),
                       ("ai_model_google", "gemini-2.0-flash"),
                       ("ai_model_openrouter", "google/gemini-2.0-flash-001"),
                       ("main_engine", "sniper"), ("ai_gate", 1),
                       ("sniper_level", "strict"), ("trade_mode", "setup"),
                       ("ai_min_conf", 70), ("live_feed", 1),
                       ("ai_prefilter", 1), ("exec_account", "demo"),
                       ("stake_pct", 1.0), ("fixed_stake_usd", 1.0), ("timed_entry", 1), ("smart_cfg", "{}")):
            if u.get(_k) is None:
                u[_k] = _d
        u["assets_list"] = [a for a in (u["assets"] or "").split(",") if a]
        return u


def update_user(chat_id: int, **fields):
    allowed = {"ssid", "uid", "is_demo", "amount", "duration", "assets",
               "auto_trade", "daily_loss_limit", "min_confidence",
               "auth_dialect", "auth_lang", "auth_url", "min_payout",
               "demo_ssid", "demo_dialect", "demo_lang", "demo_url",
               "real_ssid", "real_dialect", "real_lang", "real_url", "real_region",
               "sniper_enabled", "sniper_setup1", "sniper_setup2", "paper_initial_balance",
               "ai_google_key", "ai_openrouter_key", "ai_provider", "ai_auto_analyze",
               "ai_model_google", "ai_model_openrouter", "main_engine", "ai_gate",
               "sniper_level", "trade_mode", "ai_min_conf", "live_feed", "ai_prefilter",
               "exec_account", "stake_pct", "fixed_stake_usd", "timed_entry", "smart_cfg"}
    fields = {k: v for k, v in fields.items() if k in allowed}
    if not fields:
        return
    sets = ", ".join(f"{k}=?" for k in fields)
    with _lock, _conn() as c:
        # اگر کاربر هنوز ردیف ندارد (مثلاً پیست مستقیم فریم بدون /start)، اول بساز
        c.execute("INSERT OR IGNORE INTO users (chat_id, assets) VALUES (?, ?)",
                  (chat_id, ",".join(DEFAULT_ASSETS)))
        c.execute(f"UPDATE users SET {sets} WHERE chat_id=?", (*fields.values(), chat_id))
        c.commit()


def add_trade(chat_id, asset, direction, amount, duration, mode) -> int:
    with _lock, _conn() as c:
        cur = c.execute(
            "INSERT INTO trades (chat_id, asset, direction, amount, duration, mode, opened_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (chat_id, asset, direction, amount, duration, mode, time.time()))
        c.commit()
        return cur.lastrowid


def close_trade(trade_id: int, result: str, profit: float):
    with _lock, _conn() as c:
        c.execute("UPDATE trades SET result=?, profit=?, closed_at=? WHERE id=?",
                  (result, profit, time.time(), trade_id))
        c.commit()


def delete_trade(trade_id: int):
    """حذف رکورد تریدی که اصلاً ثبت نشده (خطای ارسال به صرافی) تا آمار خراب نشود."""
    with _lock, _conn() as c:
        c.execute("DELETE FROM trades WHERE id=?", (trade_id,))
        c.commit()


def stats(chat_id: int, mode: str | None = None) -> dict:
    q = "SELECT * FROM trades WHERE chat_id=? AND result IN ('win','loss')"
    args = [chat_id]
    if mode:
        q += " AND mode=?"
        args.append(mode)
    with _lock, _conn() as c:
        rows = c.execute(q, args).fetchall()
    total = len(rows)
    wins = sum(1 for r in rows if r["result"] == "win")
    losses = total - wins
    profit = sum(r["profit"] for r in rows)
    return {
        "total": total, "wins": wins, "losses": losses,
        "winrate": round(wins / total * 100, 1) if total else 0.0,
        "profit": round(profit, 2),
    }


def stats_by_asset(chat_id: int, mode: str | None = None) -> list[dict]:
    q = ("SELECT asset, COUNT(*) n, SUM(CASE WHEN result='win' THEN 1 ELSE 0 END) w, "
         "SUM(profit) p FROM trades WHERE chat_id=? AND result IN ('win','loss')")
    args = [chat_id]
    if mode:
        q += " AND mode=?"
        args.append(mode)
    q += " GROUP BY asset ORDER BY n DESC"
    with _lock, _conn() as c:
        rows = c.execute(q, args).fetchall()
    return [{"asset": r["asset"], "n": r["n"], "wins": r["w"],
             "winrate": round(r["w"] / r["n"] * 100, 1), "profit": round(r["p"], 2)} for r in rows]


def recent_trades(chat_id: int, limit: int = 10) -> list[dict]:
    with _lock, _conn() as c:
        rows = c.execute(
            "SELECT * FROM trades WHERE chat_id=? ORDER BY id DESC LIMIT ?",
            (chat_id, limit)).fetchall()
    return [dict(r) for r in rows]


def today_profit(chat_id: int) -> float:
    start = time.time() - 86400
    with _lock, _conn() as c:
        row = c.execute(
            "SELECT COALESCE(SUM(profit),0) s FROM trades WHERE chat_id=? AND closed_at>? AND result IN ('win','loss')",
            (chat_id, start)).fetchone()
    return float(row["s"])


# ---------- Silent Sniper V1: معاملات آزمایشی (Paper) ----------
def _paper_closed_profit(chat_id: int) -> float:
    with _lock, _conn() as c:
        row = c.execute(
            "SELECT COALESCE(SUM(profit),0) s FROM paper_trades WHERE chat_id=? AND result IN ('win','loss','draw')",
            (chat_id,)).fetchone()
    return float(row["s"] or 0)


def paper_balance(chat_id: int) -> float:
    u = get_user(chat_id)
    return round(float(u.get("paper_initial_balance", 1000.0) or 0) + _paper_closed_profit(chat_id), 8)


def set_paper_balance_target(chat_id: int, target: float) -> float:
    """موجودی فعلی را روی target تنظیم می‌کند (موجودی اولیه = هدف - سود بسته‌شده)."""
    target = max(0.0, float(target))
    with _lock, _conn() as c:
        c.execute("INSERT OR IGNORE INTO users (chat_id, assets) VALUES (?, ?)",
                  (chat_id, ",".join(DEFAULT_ASSETS)))
    update_user(chat_id, paper_initial_balance=round(target - _paper_closed_profit(chat_id), 8))
    return paper_balance(chat_id)


def adjust_paper_balance(chat_id: int, delta: float) -> float:
    u = get_user(chat_id)
    cur = float(u.get("paper_initial_balance", 1000.0) or 0)
    update_user(chat_id, paper_initial_balance=max(0.0, round(cur + float(delta), 8)))
    return paper_balance(chat_id)


def sniper_state_today(chat_id: int, date_str: str, current_balance: float) -> dict:
    with _lock, _conn() as c:
        row = c.execute("SELECT * FROM sniper_state WHERE chat_id=?", (chat_id,)).fetchone()
        if row is None:
            c.execute("INSERT INTO sniper_state (chat_id, state_date, day_start_balance) VALUES (?,?,?)",
                      (chat_id, date_str, float(current_balance)))
            c.commit()
            row = c.execute("SELECT * FROM sniper_state WHERE chat_id=?", (chat_id,)).fetchone()
        elif row["state_date"] != date_str:
            c.execute("UPDATE sniper_state SET state_date=?, day_start_balance=?, stopped_reason='', last_trade_ts=0 WHERE chat_id=?",
                      (date_str, float(current_balance), chat_id))
            c.commit()
            row = c.execute("SELECT * FROM sniper_state WHERE chat_id=?", (chat_id,)).fetchone()
        return dict(row)


def sniper_touch_trade(chat_id: int, ts: float):
    with _lock, _conn() as c:
        c.execute("UPDATE sniper_state SET last_trade_ts=? WHERE chat_id=?", (float(ts), chat_id))
        c.commit()


def add_paper_trade(chat_id, asset, direction, setup, score, amount, payout,
                    entry_price, entry_time, expiry_time, market_type, signal_key, reasons) -> int | None:
    """برگرداندن id؛ اگر سیگنال تکراری یا معامله باز باشد None."""
    with _lock, _conn() as c:
        if signal_key:
            dup = c.execute("SELECT id FROM paper_trades WHERE chat_id=? AND signal_key=?",
                            (chat_id, signal_key)).fetchone()
            if dup:
                return None
        op = c.execute("SELECT id FROM paper_trades WHERE chat_id=? AND result='open'",
                       (chat_id,)).fetchone()
        if op:
            return None
        cur = c.execute(
            """INSERT INTO paper_trades (chat_id, asset, direction, setup, score, amount, payout,
               entry_price, entry_time, expiry_time, result, market_type, signal_key, reasons)
               VALUES (?,?,?,?,?,?,?,?,?,?,'open',?,?,?)""",
            (chat_id, asset, direction, setup, int(score), float(amount), float(payout or 0),
             float(entry_price), float(entry_time), float(expiry_time), market_type or "",
             signal_key or "", "\n".join(reasons or [])))
        c.commit()
        return cur.lastrowid


def get_open_paper_trade(chat_id: int) -> dict | None:
    with _lock, _conn() as c:
        row = c.execute(
            "SELECT * FROM paper_trades WHERE chat_id=? AND result='open' ORDER BY id DESC LIMIT 1",
            (chat_id,)).fetchone()
    return dict(row) if row else None


def close_paper_trade(trade_id: int, result: str, profit: float, exit_price: float, close_ts: float):
    with _lock, _conn() as c:
        c.execute("UPDATE paper_trades SET result=?, profit=?, exit_price=?, close_time=? WHERE id=?",
                  (result, float(profit), float(exit_price), float(close_ts), trade_id))
        c.commit()


def set_paper_message(trade_id: int, message_id: int):
    with _lock, _conn() as c:
        c.execute("UPDATE paper_trades SET message_id=? WHERE id=?", (int(message_id), trade_id))
        c.commit()


def paper_trades(chat_id: int, limit: int = 50) -> list[dict]:
    with _lock, _conn() as c:
        rows = c.execute(
            "SELECT * FROM paper_trades WHERE chat_id=? ORDER BY id DESC LIMIT ?",
            (chat_id, int(limit))).fetchall()
    return [dict(r) for r in rows]


def add_sniper_rejection(chat_id, asset, setup, direction, score, payout, reasons):
    with _lock, _conn() as c:
        c.execute("INSERT INTO sniper_rejections (chat_id, asset, setup, direction, score, payout, reasons, created_at) VALUES (?,?,?,?,?,?,?,?)",
                  (chat_id, asset, setup or "", direction or "", int(score or 0), float(payout or 0),
                   "\n".join(reasons or []), time.time()))
        c.commit()


def last_sniper_rejection(chat_id: int) -> dict | None:
    with _lock, _conn() as c:
        row = c.execute("SELECT * FROM sniper_rejections WHERE chat_id=? ORDER BY id DESC LIMIT 1",
                        (chat_id,)).fetchone()
    return dict(row) if row else None


def save_backtest_report(chat_id: int, report: dict):
    import json as _json
    with _lock, _conn() as c:
        c.execute("INSERT INTO sniper_backtests (chat_id, created_at, report_json) VALUES (?,?,?)",
                  (chat_id, time.time(), _json.dumps(report, ensure_ascii=False)))
        c.commit()


def last_backtest_report(chat_id: int) -> dict | None:
    import json as _json
    with _lock, _conn() as c:
        row = c.execute("SELECT * FROM sniper_backtests WHERE chat_id=? ORDER BY id DESC LIMIT 1",
                        (chat_id,)).fetchone()
    if not row:
        return None
    try:
        rep = _json.loads(row["report_json"] or "{}")
    except Exception:
        return None
    rep["_saved_at"] = row["created_at"]
    return rep
