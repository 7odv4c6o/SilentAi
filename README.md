# Pocket Option Telegram Trading Bot

A Telegram bot that performs multi-indicator technical analysis (EMA 20/50, EMA 9/21, RSI 14, MACD 12/26/9, Bollinger Bands) and can place trades on Pocket Option.

- **Demo first**: every user starts in demo mode. Switching to the real account requires typing `REAL`.
- **Stats**: wins, losses, win rate, net profit — overall and per asset, demo and real separated.
- **Account setup inside the bot** (SSID + UID), no config files to edit.

## ⚠️ Disclaimer

Pocket Option has **no official API**. This bot uses the unofficial `ssid` / `sessionToken` browser cookie, which is equivalent to a full account login. Treat it like a password. Binary options are high risk — most traders lose money. No strategy can guarantee profit. **Test in demo mode for weeks before risking real money.**

## Deploy

```
Runtime:        Python 3.13
Install:        pip install -r requirements.txt
Start:          python bot.py
Env variable:   TELEGRAM_BOT_TOKEN=<your token from @BotFather>
```

## Files

| File | Purpose |
|---|---|
| `bot.py` | Telegram UI, auto-trade loop, daily loss limit |
| `analysis.py` | Indicator/scoring engine (pure Python, no deps) |
| `pocket_client.py` | Pocket Option client + simulation fallback |
| `storage.py` | SQLite storage for users, trades, stats |
| `test_analysis.py` | Quick indicator test: `python test_analysis.py` |

Full Persian guide: [README_FA.md](README_FA.md)
