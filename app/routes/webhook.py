"""
Telegram Bot webhook handler:
  POST /api/webhook/telegram — Receives all Telegram Bot updates

Handles:
  - pre_checkout_query: Immediate ok=true response (MUST be fast)
  - successful_payment: Parse payload, dispatch to compat or retest flow
  - /start command: Parse referral, reply with Mini App button
"""

import asyncio
import json
import logging

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.config import settings
from app.database import get_pool
from app.redis_client import get_personality_profile

logger = logging.getLogger("blink.routes.webhook")

router = APIRouter(prefix="/api/webhook", tags=["webhook"])


async def telegram_api_call(method: str, data: dict) -> dict:
    """Make a call to the Telegram Bot API.

    Args:
        method: API method name (e.g., 'answerPreCheckoutQuery')
        data: Request body dict

    Returns:
        Parsed JSON response from Telegram
    """
    url = f"https://api.telegram.org/bot{settings.BOT_TOKEN}/{method}"
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.post(url, json=data)
        result = resp.json()
        if not result.get("ok"):
            logger.error(f"Telegram API {method} failed: {result}")
        return result


async def handle_pre_checkout_query(query: dict) -> None:
    """Handle pre_checkout_query by immediately responding ok=true.

    MUST respond within 10 seconds. No business logic allowed here.

    Args:
        query: The pre_checkout_query object from Telegram
    """
    query_id = query.get("id")
    logger.info(f"Pre-checkout query received: {query_id}, payload={query.get('invoice_payload')}")

    await telegram_api_call("answerPreCheckoutQuery", {
        "pre_checkout_query_id": query_id,
        "ok": True,
    })


async def handle_successful_payment(message: dict) -> None:
    """Handle successful_payment by dispatching based on payload type.

    Payload formats:
      - compat_report:{report_id} — Trigger compat report generation
      - retest:{user_id} — Mark user as paid, allow unlimited retests

    Args:
        message: The message object containing successful_payment
    """
    payment = message.get("successful_payment", {})
    payload = payment.get("invoice_payload", "")
    charge_id = payment.get("telegram_payment_charge_id", "")[:255]  # Truncate to fit DB column
    user_id = message.get("from", {}).get("id")

    logger.info(f"Successful payment: payload={payload}, charge_id={charge_id}, user={user_id}")

    pool = get_pool()

    if payload.startswith("compat_report:"):
        # Compat report payment
        try:
            report_id = int(payload.split(":")[1])

            # Update report with charge_id and set status to generating
            await pool.execute(
                """UPDATE compat_reports
                   SET status='generating', charge_id=$1
                   WHERE id=$2 AND status='pending'""",
                charge_id, report_id,
            )

            # Trigger async generation
            from app.routes.compat import _run_compat_generation
            asyncio.create_task(_run_compat_generation(report_id, pool))

            logger.info(f"Compat report {report_id} generation triggered after payment")

        except (ValueError, IndexError) as e:
            logger.error(f"Invalid compat_report payload: {payload}: {e}")

    elif payload.startswith("retest:"):
        # Retest payment: add one paid retest credit and clear submit lock.
        try:
            retest_user_id = int(payload.split(":")[1])
            from app.redis_client import add_retest_credit, clear_submit_lock
            await add_retest_credit(retest_user_id, amount=1)
            await clear_submit_lock(retest_user_id)
            logger.info(f"Added 1 retest credit + cleared lock for user {retest_user_id}")
        except (ValueError, IndexError) as e:
            logger.error(f"Invalid retest payload: {payload}: {e}")

    else:
        logger.warning(f"Unknown payment payload: {payload}")


async def _send_match_redirect(chat_id: int) -> None:
    """Send a button linking to @Blink_AImatch_bot."""
    reply = {
        "chat_id": chat_id,
        "text": (
            "💫 *Blink Social*\n\n"
            "Share your BLINK code, match with real people, "
            "and see how your emotional profiles align.\n\n"
            "🔥 Find your 90%+ match"
        ),
        "parse_mode": "Markdown",
        "reply_markup": {
            "inline_keyboard": [[
                {"text": "✦ Open Blink Social", "url": "https://t.me/Blink_AImatch_bot"}
            ]]
        },
    }
    await telegram_api_call("sendMessage", reply)


async def handle_start_command(message: dict) -> None:
    """Handle /start command with optional referral parameter.

    Parses ref_USERID format from start_param, records referral,
    and replies with Mini App launch button.

    Args:
        message: The message object from Telegram
    """
    chat_id = message.get("chat", {}).get("id")
    user_id = message.get("from", {}).get("id")
    text = message.get("text", "")

    # Parse start parameter
    parts = text.split()
    start_param = parts[1] if len(parts) > 1 else None

    logger.info(f"/start from user {user_id}, param={start_param}")

    # Handle referral
    if start_param and start_param.startswith("ref_"):
        try:
            referrer_id = int(start_param[4:])
            pool = get_pool()

            if referrer_id != user_id:
                # Ensure user exists (use Telegram language)
                tg_lc = message.get("from", {}).get("language_code", "")
                ref_lang = {"ru": "ru", "zh": "zh", "zh-hans": "zh", "zh-hant": "zh"}.get(tg_lc, "en")
                await pool.execute(
                    """INSERT INTO users (id, lang, free_submits_used, created_at)
                       VALUES ($1, $2, 0, NOW())
                       ON CONFLICT (id) DO NOTHING""",
                    user_id, ref_lang,
                )

                # Set referrer if not already set
                await pool.execute(
                    """UPDATE users SET referrer_id=$1
                       WHERE id=$2 AND referrer_id IS NULL""",
                    referrer_id, user_id,
                )

                # Record referral
                await pool.execute(
                    """INSERT INTO referrals (inviter_id, invitee_id, created_at)
                       VALUES ($1, $2, NOW())
                       ON CONFLICT DO NOTHING""",
                    referrer_id, user_id,
                )

                logger.info(f"Referral recorded via /start: {referrer_id} → {user_id}")

        except (ValueError, TypeError) as e:
            logger.warning(f"Invalid referral param: {start_param}: {e}")

    # Detect user language — Telegram language_code → our lang
    tg_lang_code = message.get("from", {}).get("language_code", "")
    tg_lang_map = {"ru": "ru", "zh": "zh", "zh-hans": "zh", "zh-hant": "zh"}
    detected_lang = tg_lang_map.get(tg_lang_code, "en")

    pool = get_pool()
    user_lang = detected_lang  # default to Telegram language

    try:
        # Ensure user exists, using detected language for new users
        await pool.execute(
            """INSERT INTO users (id, lang, free_submits_used, created_at)
               VALUES ($1, $2, 0, NOW())
               ON CONFLICT (id) DO NOTHING""",
            user_id, detected_lang,
        )
        # Read back (may differ if user already existed with a different lang)
        user_row = await pool.fetchrow("SELECT lang FROM users WHERE id=$1", user_id)
        if user_row and user_row["lang"]:
            user_lang = user_row["lang"]
        else:
            # User just created, update with detected lang
            user_lang = detected_lang
    except Exception:
        pass

    # Reply with Mini App button — must be a valid HTTPS web URL (not t.me link)
    mini_app_url = settings.MINI_APP_URL
    # Validate: web_app URL must be https:// (not t.me bot links)
    if not mini_app_url.startswith("https://") or "t.me/" in mini_app_url:
        mini_app_url = "https://blink-frontend-production.up.railway.app"
    reply_markup = {
        "inline_keyboard": [[{
            "text": "✦ Open Blink·MBTI",
            "web_app": {"url": mini_app_url},
        }]],
    }

    WELCOME_TEXTS = {
        "en": (
            "💕 *Blink · Emotional MBTI*\n\n"
            "Discover who you are when you love.\n\n"
            "🔮 13 questions. 2 minutes.\n"
            "🧬 Your Emotional MBTI × Attachment Style\n"
            "💜 Get your unique BLINK code\n"
            "⚡ Check emotional chemistry with anyone\n\n"
            "_You're one person at work. Another in love._\n"
            "_Find out who._"
        ),
        "ru": (
            "💕 *Blink · Эмоциональный MBTI*\n\n"
            "Узнай, кто ты, когда любишь.\n\n"
            "🔮 13 вопросов. 2 минуты.\n"
            "🧬 Твой эмоциональный MBTI × Стиль привязанности\n"
            "💜 Получи уникальный BLINK код\n"
            "⚡ Проверь эмоциональную химию с кем угодно\n\n"
            "_На работе ты один человек. В любви — другой._\n"
            "_Узнай, кто именно._"
        ),
        "zh": (
            "💕 *Blink · 情感MBTI*\n\n"
            "测测你在爱里是谁。\n\n"
            "🔮 13 个问题，2 分钟\n"
            "🧬 你的情感MBTI × 依恋类型\n"
            "💜 获取你的专属 BLINK 代码\n"
            "⚡ 和任何人测情感化学反应\n\n"
            "_工作中的你是一个人，恋爱中的你是另一个。_\n"
            "_来看看是谁。_"
        ),
    }

    welcome_text = WELCOME_TEXTS.get(user_lang, WELCOME_TEXTS["en"])

    await telegram_api_call("sendMessage", {
        "chat_id": chat_id,
        "text": welcome_text,
        "parse_mode": "Markdown",
        "reply_markup": reply_markup,
    })


LANG_NAMES = {"en": "English 🇬🇧", "ru": "Русский 🇷🇺", "zh": "中文 🇨🇳"}
LANG_CONFIRM = {
    "en": "✅ Language set to English. Open the Mini App to continue.",
    "ru": "✅ Язык изменён на русский. Открой приложение для продолжения.",
    "zh": "✅ 语言已切换为中文。打开小程序继续使用。",
}


async def handle_profile_command(message: dict) -> None:
    """Handle /profile — show user's BLINK card with stats."""
    chat_id = message.get("chat", {}).get("id")
    user_id = message.get("from", {}).get("id")
    pool = get_pool()

    user = await pool.fetchrow("SELECT lang FROM users WHERE id=$1", user_id)
    lang = user["lang"] if user else "en"

    profile = await pool.fetchrow(
        "SELECT mbti, attachment, blink_code FROM profiles WHERE user_id=$1 ORDER BY created_at DESC LIMIT 1",
        user_id,
    )

    if not profile:
        NO_PROFILE = {
            "en": "You haven't taken the test yet! Tap the button below to start.",
            "zh": "你还没有测试过！点击下面的按钮开始。",
            "ru": "Ты ещё не проходил тест! Нажми кнопку ниже, чтобы начать.",
        }
        from app.config import settings
        mini_app_url = settings.MINI_APP_URL
        if not mini_app_url.startswith("https://") or "t.me/" in mini_app_url:
            mini_app_url = "https://blink-frontend-production.up.railway.app"
        await telegram_api_call("sendMessage", {
            "chat_id": chat_id,
            "text": NO_PROFILE.get(lang, NO_PROFILE["en"]),
            "reply_markup": {"inline_keyboard": [[{"text": "✦ Open Blink", "web_app": {"url": mini_app_url}}]]},
        })
        return

    pp = await get_personality_profile(profile["mbti"], profile["attachment"])
    poetic_name = pp["poetic_name"] if pp else "The Unknown Soul"

    # Count how many times others used this user's codes for compat
    compat_count = await pool.fetchval(
        """SELECT COUNT(*) FROM compat_reports
           WHERE status='done'
             AND initiated_by_user_id != $1
             AND (code_a IN (SELECT blink_code FROM profiles WHERE user_id=$1)
               OR code_b IN (SELECT blink_code FROM profiles WHERE user_id=$1))""",
        user_id,
    )

    # Most common type that matched with them
    top_type_row = await pool.fetchrow(
        """SELECT p.mbti, COUNT(*) as cnt FROM compat_reports cr
           JOIN profiles p ON (
               CASE WHEN cr.code_a IN (SELECT blink_code FROM profiles WHERE user_id=$1)
                    THEN cr.code_b ELSE cr.code_a END = p.blink_code
           )
           WHERE cr.status='done'
             AND cr.initiated_by_user_id != $1
             AND (cr.code_a IN (SELECT blink_code FROM profiles WHERE user_id=$1)
               OR cr.code_b IN (SELECT blink_code FROM profiles WHERE user_id=$1))
           GROUP BY p.mbti ORDER BY cnt DESC LIMIT 1""",
        user_id,
    )
    top_type = top_type_row["mbti"] if top_type_row else None

    ATTACH_LABELS = {
        "en": {"secure": "Secure", "anxious": "Anxious", "avoidant": "Avoidant", "disorganised": "Disorganised"},
        "zh": {"secure": "安全型", "anxious": "焦虑型", "avoidant": "回避型", "disorganised": "混乱型"},
        "ru": {"secure": "Надёжный", "anxious": "Тревожный", "avoidant": "Избегающий", "disorganised": "Дезорганизованный"},
    }
    attach = ATTACH_LABELS.get(lang, ATTACH_LABELS["en"]).get(profile["attachment"], profile["attachment"])

    blink_code = profile["blink_code"]
    share_url = f"https://t.me/Blink_AImbti_bot?start=ref_{user_id}"

    if lang == "zh":
        text = (
            f"🪪 *你的 BLINK 名片*\n\n"
            f"类型：*{profile['mbti']}* · {attach}\n"
            f"人格：_{poetic_name}_\n"
            f"代码：`{blink_code}`\n\n"
            f"📊 被合盘次数：*{compat_count}*"
        )
        if top_type:
            text += f"\n🔮 最常配对类型：*{top_type}*"
        text += f"\n\n_分享你的代码，看看谁跟你最配_ 💜"
    elif lang == "ru":
        text = (
            f"🪪 *Твоя BLINK-карта*\n\n"
            f"Тип: *{profile['mbti']}* · {attach}\n"
            f"Персона: _{poetic_name}_\n"
            f"Код: `{blink_code}`\n\n"
            f"📊 Проверок совместимости: *{compat_count}*"
        )
        if top_type:
            text += f"\n🔮 Чаще всего совпадает: *{top_type}*"
        text += f"\n\n_Поделись кодом и узнай, кто тебе подходит_ 💜"
    else:
        text = (
            f"🪪 *Your BLINK Card*\n\n"
            f"Type: *{profile['mbti']}* · {attach}\n"
            f"Persona: _{poetic_name}_\n"
            f"Code: `{blink_code}`\n\n"
            f"📊 Compatibility checks: *{compat_count}*"
        )
        if top_type:
            text += f"\n🔮 Most matched type: *{top_type}*"
        text += f"\n\n_Share your code to see who matches with you_ 💜"

    await telegram_api_call("sendMessage", {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "Markdown",
        "reply_markup": {
            "inline_keyboard": [[
                {"text": "📤 Share", "url": share_url},
            ]],
        },
    })


async def handle_language_menu(message: dict) -> None:
    """Send inline buttons for language selection."""
    chat_id = message.get("chat", {}).get("id")
    await telegram_api_call("sendMessage", {
        "chat_id": chat_id,
        "text": "🌐 Choose your language / 选择语言 / Выберите язык",
        "reply_markup": {
            "inline_keyboard": [[
                {"text": "English 🇬🇧", "callback_data": "set_lang:en"},
                {"text": "Русский 🇷🇺", "callback_data": "set_lang:ru"},
                {"text": "中文 🇨🇳", "callback_data": "set_lang:zh"},
            ]],
        },
    })


async def handle_lang_callback(callback_query: dict) -> None:
    """Handle language selection from inline button callback."""
    data = callback_query.get("data", "")
    user_id = callback_query.get("from", {}).get("id")
    callback_id = callback_query.get("id")
    message = callback_query.get("message", {})
    chat_id = message.get("chat", {}).get("id")

    if not data.startswith("set_lang:"):
        return

    lang = data.split(":")[1]
    if lang not in ("en", "ru", "zh"):
        lang = "en"

    pool = get_pool()
    try:
        await pool.execute("UPDATE users SET lang=$1 WHERE id=$2", lang, user_id)
        logger.info(f"User {user_id} switched language to {lang} via inline button")
    except Exception as e:
        logger.error(f"Failed to update lang for user {user_id}: {e}")

    # Answer callback to remove loading spinner
    await telegram_api_call("answerCallbackQuery", {
        "callback_query_id": callback_id,
        "text": LANG_CONFIRM.get(lang, LANG_CONFIRM["en"]),
    })

    # Delete the language picker message
    if chat_id and message.get("message_id"):
        await telegram_api_call("deleteMessage", {
            "chat_id": chat_id,
            "message_id": message["message_id"],
        })

    # Send fresh start card in the new language
    fake_message = {
        "chat": {"id": chat_id},
        "from": {"id": user_id, "language_code": lang},
        "text": "/start",
    }
    await handle_start_command(fake_message)


async def handle_lang_switch(message: dict, lang: str) -> None:
    """Handle /lang_en, /lang_ru, /lang_zh commands (legacy, still supported).

    Updates the user's language in DB, then sends the full localized start card.
    """
    user_id = message.get("from", {}).get("id")

    pool = get_pool()
    try:
        await pool.execute("UPDATE users SET lang=$1 WHERE id=$2", lang, user_id)
        logger.info(f"User {user_id} switched language to {lang}")
    except Exception as e:
        logger.error(f"Failed to update lang for user {user_id}: {e}")

    await handle_start_command(message)


@router.post("/telegram")
async def telegram_webhook(request: Request):
    """Main Telegram webhook endpoint.

    Receives all Bot updates and dispatches to appropriate handlers.
    Must respond quickly — heavy work is done async.

    Security: If WEBHOOK_SECRET is set, validates X-Telegram-Bot-Api-Secret-Token header.
    This is the recommended Telegram approach (setWebhook secret_token parameter).
    """
    # Verify webhook secret if configured
    if settings.WEBHOOK_SECRET:
        token = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if token != settings.WEBHOOK_SECRET:
            logger.warning(f"Webhook request with invalid secret token from {request.client.host}")
            return JSONResponse(status_code=403, content={"error": "forbidden"})

    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"error": "invalid_json"})

    # pre_checkout_query — MUST respond immediately
    if "pre_checkout_query" in body:
        await handle_pre_checkout_query(body["pre_checkout_query"])
        return {"ok": True}

    # callback_query — inline button presses
    if "callback_query" in body:
        cb = body["callback_query"]
        cb_data = cb.get("data", "")
        if cb_data.startswith("set_lang:"):
            asyncio.create_task(handle_lang_callback(cb))
        return {"ok": True}

    # message events
    message = body.get("message", {})

    # successful_payment
    if "successful_payment" in message:
        # Handle async to not block the webhook response
        asyncio.create_task(handle_successful_payment(message))
        return {"ok": True}

    # /start command
    text = message.get("text", "")
    if text.startswith("/start"):
        asyncio.create_task(handle_start_command(message))
        return {"ok": True}

    # /profile command — show user's BLINK card
    if text.startswith("/profile"):
        asyncio.create_task(handle_profile_command(message))
        return {"ok": True}

    # /match command — redirect to Blink Social bot
    if text.startswith("/match"):
        chat_id = message["chat"]["id"]
        asyncio.create_task(
            _send_match_redirect(chat_id)
        )
        return {"ok": True}

    # /language — show language picker
    cmd = (text or "").strip().split()[0] if text else ""
    cmd = cmd.split("@")[0]
    if cmd == "/language":
        asyncio.create_task(handle_language_menu(message))
        return {"ok": True}

    # Legacy language switch commands (still supported)
    lang_map = {"/lang_en": "en", "/lang_ru": "ru", "/lang_zh": "zh"}
    if cmd in lang_map:
        asyncio.create_task(handle_lang_switch(message, lang_map[cmd]))
        return {"ok": True}

    # Never stay silent on slash commands in private chat.
    if cmd.startswith("/"):
        asyncio.create_task(handle_start_command(message))
        return {"ok": True}

    # Other update types — acknowledge but don't process
    logger.debug(f"Unhandled update type: {list(body.keys())}")
    return {"ok": True}
