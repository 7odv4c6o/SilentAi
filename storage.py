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
                real_region TEXT DEFAULT ''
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
                          ("real_region", "TEXT DEFAULT ''")):
            if name not in cols:
                c.execute(f"ALTER TABLE users ADD COLUMN {name} {ddl}")
        # کپی توکن قدیمی (که دمو بود) به اسلات دمو
        c.execute("""UPDATE users SET demo_ssid=ssid, demo_dialect=auth_dialect,
                     demo_lang=auth_lang, demo_url=auth_url
                     WHERE (demo_ssid IS NULL OR demo_ssid='') AND ssid != ''""")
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
                       ("real_lang", "en"), ("real_url", ""), ("real_region", "")):
            if u.get(_k) is None:
                u[_k] = _d
        u["assets_list"] = [a for a in (u["assets"] or "").split(",") if a]
        return u


def update_user(chat_id: int, **fields):
    allowed = {"ssid", "uid", "is_demo", "amount", "duration", "assets",
               "auto_trade", "daily_loss_limit", "min_confidence",
               "auth_dialect", "auth_lang", "auth_url", "min_payout",
               "demo_ssid", "demo_dialect", "demo_lang", "demo_url",
               "real_ssid", "real_dialect", "real_lang", "real_url", "real_region"}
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
