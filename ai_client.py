"""کلاینت هوش مصنوعی برای تحلیل سیگنال ارز — Google AI Studio (Gemini) و OpenRouter.

- فقط از کتابخانه استاندارد (urllib) استفاده می‌کند تا وابستگی جدیدی لازم نباشد.
- کلیدها از دیتابیس کاربر خوانده می‌شوند و در نبودن، از متغیرهای محیطی
  GOOGLE_AI_API_KEY / OPENROUTER_API_KEY.
- هیچ کلیدی در پیام خطا یا لاگ چاپ نمی‌شود.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
import urllib.error
import urllib.request

GOOGLE_DEFAULT_MODEL = "gemini-2.0-flash"
OPENROUTER_DEFAULT_MODEL = "google/gemini-2.0-flash-001"
GOOGLE_MODELS = ["gemini-2.0-flash", "gemini-2.5-flash"]
OPENROUTER_MODELS = ["google/gemini-2.0-flash-001", "openai/gpt-4o-mini", "deepseek/deepseek-chat"]

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"


class AIError(Exception):
    pass


def _redact(text: str, key: str = "") -> str:
    t = str(text or "")
    if key:
        t = t.replace(key, "***")
    t = re.sub(r"key=[^&\s'\"]+", "key=***", t)
    return t[:400]


def resolve_keys(user: dict) -> dict:
    """کلیدها: اول دیتابیس کاربر، بعد متغیر محیطی. خروجی: {provider: (key, source)}"""
    env_g = (os.environ.get("GOOGLE_AI_API_KEY") or "").strip()
    env_o = (os.environ.get("OPENROUTER_API_KEY") or "").strip()
    db_g = ((user or {}).get("ai_google_key") or "").strip()
    db_o = ((user or {}).get("ai_openrouter_key") or "").strip()
    return {
        "google": (db_g, "bot") if db_g else ((env_g, "env") if env_g else ("", "")),
        "openrouter": (db_o, "bot") if db_o else ((env_o, "env") if env_o else ("", "")),
    }


def models_for(user: dict) -> dict:
    return {
        "google": (user or {}).get("ai_model_google") or GOOGLE_DEFAULT_MODEL,
        "openrouter": (user or {}).get("ai_model_openrouter") or OPENROUTER_DEFAULT_MODEL,
    }


def provider_order(user: dict) -> list:
    """ترتیب تلاش سرویس‌ها بر اساس تنظیم کاربر.

    auto: هر دو (Google اول) و در صورت خطا بعدی. انتخاب صریح: فقط همان سرویس
    (با احترام به انتخاب کاربر) — اگر کلیدش نبود، سرویس دیگرِ موجود به‌عنوان پشتیبان.
    """
    pref = ((user or {}).get("ai_provider") or "auto").strip()
    keys = resolve_keys(user)
    avail = [p for p in ("google", "openrouter") if keys[p][0]]
    if pref in ("google", "openrouter"):
        first = pref if pref in avail else None
        rest = [p for p in avail if p != pref]
        return ([first] if first else []) + rest
    return avail


def _http_post_json(url: str, payload: dict, headers: dict, timeout: float):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    for k, v in headers.items():
        req.add_header(k, v)
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        body = resp.read().decode("utf-8", "replace")
    return json.loads(body)


def _chat_google_sync(key: str, model: str, prompt: str, timeout: float) -> str:
    url = GEMINI_URL.format(model=model, key=key)
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 600},
    }
    out = _http_post_json(url, payload, {}, timeout)
    try:
        parts = out["candidates"][0]["content"]["parts"]
        return "".join(p.get("text", "") for p in parts).strip()
    except Exception:
        raise AIError("پاسخ Gemini قابل خواندن نبود: " + _redact(json.dumps(out)[:200], key))


def _chat_openrouter_sync(key: str, model: str, prompt: str, timeout: float) -> str:
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
        "max_tokens": 600,
    }
    headers = {"Authorization": f"Bearer {key}", "HTTP-Referer": "https://pocket-option-bot.local",
               "X-Title": "Pocket Option Bot"}
    out = _http_post_json(OPENROUTER_URL, payload, headers, timeout)
    try:
        return str(out["choices"][0]["message"]["content"]).strip()
    except Exception:
        raise AIError("پاسخ OpenRouter قابل خواندن نبود: " + _redact(json.dumps(out)[:200], key))


async def chat(provider: str, key: str, model: str, prompt: str, timeout: float = 45.0) -> str:
    fn = _chat_google_sync if provider == "google" else _chat_openrouter_sync
    try:
        return await asyncio.to_thread(fn, key, model, prompt, timeout)
    except urllib.error.HTTPError as e:
        try:
            detail = e.read().decode("utf-8", "replace")
        except Exception:
            detail = ""
        raise AIError(_redact(f"HTTP {e.code} {e.reason}: {detail}", key))
    except urllib.error.URLError as e:
        raise AIError(_redact(f"خطای شبکه: {e.reason}", key))
    except AIError:
        raise
    except Exception as e:  # JSON خراب، تایم‌اوت و...
        raise AIError(_redact(str(e), key))


async def test_provider(provider: str, key: str, model: str | None = None, timeout: float = 25.0) -> dict:
    """تست اتصال: یک پیام کوتاه می‌فرستد و پاسخ را برمی‌گرداند."""
    model = model or (GOOGLE_DEFAULT_MODEL if provider == "google" else OPENROUTER_DEFAULT_MODEL)
    t0 = time.time()
    try:
        reply = await chat(provider, key, model, "Reply with exactly this word: OK", timeout=timeout)
        return {"ok": True, "provider": provider, "model": model,
                "latency": round(time.time() - t0, 1), "reply": reply[:80], "error": ""}
    except AIError as e:
        return {"ok": False, "provider": provider, "model": model,
                "latency": round(time.time() - t0, 1), "reply": "", "error": str(e)}


def build_prompt(ctx: dict) -> str:
    ind = ctx.get("indicators") or {}
    def f(v, n=4):
        try:
            return f"{float(v):.{n}f}"
        except Exception:
            return "-"
    lines = [
        "You are a conservative trading analyst for 60-second binary options on Pocket Option.",
        "Analyze ONLY the real market data below (M1 entry, M5 confirmation, M15 trend). "
        "Do not invent numbers. If data is missing, say UNKNOWN.",
        "The numeric score is condition-match quality, NOT win probability.",
        "",
        "DATA:",
        f"- Asset: {ctx.get('asset')} | Market: {ctx.get('market_type') or '-'} | Payout: {ctx.get('payout')}%",
        (f"- Mode: AI-only analysis (no rule-based setup verdict)" if ctx.get('setup') == 'ai' else
         f"- Rule-based engine verdict: direction={ctx.get('direction') or 'NO TRADE'}, setup={ctx.get('setup')}, "
         f"score={ctx.get('score')}/100, eligible={ctx.get('eligible')}"),
        f"- Passed conditions: {'; '.join(ctx.get('checks') or []) or '-'}",
        f"- Rejected because: {'; '.join(ctx.get('rejections') or []) or 'none'}",
        f"- Trend M5: {ctx.get('trend_m5') or '-'} | Trend M15: {ctx.get('trend_m15') or '-'}",
        f"- Price: {f(ind.get('price'))} | EMA20: {f(ind.get('ema20'))} | EMA50: {f(ind.get('ema50'))} | "
        f"EMA200: {f(ind.get('ema200'))}",
        f"- RSI14: {f(ind.get('rsi'), 1)} (prev {f(ind.get('rsi_prev'), 1)}) | ATR14: {f(ind.get('atr', ind.get('atr14')))} | "
        f"ADX14: {f(ind.get('adx', ind.get('adx_m15')), 1)}",
        f"- Pattern: {ind.get('pattern') or '-'} | Structure M1 bullish={ind.get('structure_m1', {}).get('bullish') if isinstance(ind.get('structure_m1'), dict) else '-'}",
        f"- Entry price: {ctx.get('entry_price') or '-'} | News filter: {ctx.get('news_status') or 'UNKNOWN'}",
        *([f"- Recent closed M1 closes (oldest to newest): {', '.join(str(x) for x in ctx.get('last_closes') or [])}"]
          if ctx.get('last_closes') else []),
        "",
        "Respond with ONLY a JSON object (no markdown fences) in this exact shape:",
        '{"verdict": "CALL" | "PUT" | "NO_TRADE", "confidence": <0-100 agreement of your analysis, NOT win probability>, '
        '"summary_fa": "<short Persian summary>", "reasons_fa": ["<Persian reason>", ...], '
        '"risks_fa": ["<Persian risk>", ...]}',
        "Be conservative: choose NO_TRADE unless the data clearly supports one direction. "
        "Persian texts must be in Persian script.",
    ]
    return "\n".join(lines)


def extract_verdict(text: str) -> dict | None:
    """اولین JSON معتبر داخل متن پاسخ AI را استخراج می‌کند."""
    if not text:
        return None
    dec = json.JSONDecoder()
    for m in re.finditer(r"\{", text):
        try:
            obj, _ = dec.raw_decode(text[m.start():])
        except Exception:
            continue
        if isinstance(obj, dict) and "verdict" in obj:
            return obj
    return None


def context_from_analysis(asset: str, payout, market_type, analysis: dict, entry_price=None) -> dict:
    ind = analysis.get("indicators") or {}
    t5 = ind.get("trend_m5_detail") or {}
    t15 = ind.get("trend_m15_detail") or {}
    return {
        "asset": asset, "payout": payout, "market_type": market_type,
        "direction": analysis.get("direction"), "setup": analysis.get("setup"),
        "score": analysis.get("score"), "eligible": analysis.get("eligible"),
        "checks": analysis.get("checks_passed") or [],
        "rejections": analysis.get("rejections") or [],
        "trend_m5": t5.get("direction") or analysis.get("trend_m5"),
        "trend_m15": t15.get("direction") or analysis.get("trend_m15"),
        "indicators": ind, "entry_price": entry_price,
        "news_status": analysis.get("news_status") or "unavailable",
    }


async def analyze_signal(user: dict, ctx: dict, timeout: float = 45.0) -> dict:
    """تحلیل سیگنال با اولین سرویس در دسترس؛ در حالت auto هنگام خطا بعدی را امتحان می‌کند."""
    keys = resolve_keys(user)
    models = models_for(user)
    order = provider_order(user)
    if not order:
        return {"ok": False, "provider": "", "model": "", "verdict": None, "raw": "",
                "error": "هیچ کلید AI ثبت نشده است (Google AI Studio یا OpenRouter).", "latency": 0.0}
    prompt = build_prompt(ctx)
    errors = []
    t0 = time.time()
    for provider in order:
        key, _src = keys[provider]
        model = models[provider]
        try:
            raw = await chat(provider, key, model, prompt, timeout=timeout)
        except AIError as e:
            errors.append(f"{provider}: {e}")
            continue
        verdict = extract_verdict(raw)
        return {"ok": verdict is not None, "provider": provider, "model": model,
                "verdict": verdict, "raw": raw,
                "error": "" if verdict is not None else "پاسخ AI قابل تجزیه نبود (JSON پیدا نشد).",
                "latency": round(time.time() - t0, 1)}
    return {"ok": False, "provider": "", "model": "", "verdict": None, "raw": "",
            "error": " | ".join(errors)[:500], "latency": round(time.time() - t0, 1)}
