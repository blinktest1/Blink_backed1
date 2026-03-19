"""
Compatibility report API routes:
  POST /api/compat/invoice    — Create compat Stars invoice (50 Stars)
  GET  /api/compat/status/:id — Check report generation status
  POST /api/compat/retry      — Free retry for failed reports
  GET  /api/compat/history    — List user's compat reports
"""

import asyncio
import json
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.algorithm import compute_compat_dimensions, compute_compat_score, compute_peak_duration, compute_radar
from app.config import settings
from app.database import get_pool
from app.openclaw_report import generate_compat_report  # Use OpenClaw API instead of Gemini
from app.mbti_data import get_mbti_compat
from app.models import CompatInvoiceRequest, CompatRetryRequest
from app.redis_client import get_personality_profile

logger = logging.getLogger("blink.routes.compat")

router = APIRouter(prefix="/api/compat", tags=["compat"])


from app.telegram_helpers import create_invoice_link


async def _run_compat_generation(report_id: int, pool) -> None:
    """Run the full compat report generation pipeline.

    Called async after payment confirmation. Fetches both profiles,
    computes scores, calls GPT, and stores result.

    Args:
        report_id: The compat_reports.id to generate for
        pool: asyncpg connection pool
    """
    try:
        report = await pool.fetchrow(
            "SELECT * FROM compat_reports WHERE id=$1", report_id
        )
        if not report:
            logger.error(f"Compat report {report_id} not found")
            return

        # Fetch both profiles by blink_code
        profile_a = await pool.fetchrow(
            "SELECT * FROM profiles WHERE blink_code=$1", report["code_a"]
        )
        profile_b = await pool.fetchrow(
            "SELECT * FROM profiles WHERE blink_code=$1", report["code_b"]
        )

        if not profile_a or not profile_b:
            logger.error(f"Missing profiles for report {report_id}: A={report['code_a']}, B={report['code_b']}")
            await pool.execute(
                "UPDATE compat_reports SET status='failed', completed_at=NOW() WHERE id=$1",
                report_id,
            )
            return

        # Parse quiz answers and compute radar
        qa_a = json.loads(profile_a["quiz_answers"]) if isinstance(profile_a["quiz_answers"], str) else profile_a["quiz_answers"]
        qa_b = json.loads(profile_b["quiz_answers"]) if isinstance(profile_b["quiz_answers"], str) else profile_b["quiz_answers"]
        radar_a = compute_radar(qa_a)
        radar_b = compute_radar(qa_b)

        # Get MBTI compatibility
        mbti_compat = get_mbti_compat(profile_a["mbti"], profile_b["mbti"])
        mbti_score = mbti_compat["score"]
        pairing_name = mbti_compat["pairing_name"]

        # Compute compat score
        compat_score = compute_compat_score(
            mbti_score=mbti_score,
            attachment_a=profile_a["attachment"],
            attachment_b=profile_b["attachment"],
            radar_a=radar_a,
            radar_b=radar_b,
        )

        # Compute dimension scores (with MBTI + attachment for weighting)
        dimensions = compute_compat_dimensions(
            radar_a, radar_b,
            mbti_a=profile_a["mbti"], mbti_b=profile_b["mbti"],
            attachment_a=profile_a["attachment"], attachment_b=profile_b["attachment"],
        )

        # Compute peak duration
        peak = compute_peak_duration(
            compat_score=compat_score,
            attachment_a=profile_a["attachment"],
            attachment_b=profile_b["attachment"],
            mbti_a=profile_a["mbti"], mbti_b=profile_b["mbti"],
            radar_a=radar_a, radar_b=radar_b,
        )

        # Build profile dicts for GPT
        prof_a_dict = {
            "mbti": profile_a["mbti"],
            "attachment": profile_a["attachment"],
            "gender": profile_a["gender"],
            "age_band": profile_a["age_band"],
            "rel_history": profile_a["rel_history"],
            "current_status": profile_a["current_status"],
        }
        prof_b_dict = {
            "mbti": profile_b["mbti"],
            "attachment": profile_b["attachment"],
            "gender": profile_b["gender"],
            "age_band": profile_b["age_band"],
            "rel_history": profile_b["rel_history"],
            "current_status": profile_b["current_status"],
        }

        # Lookup poetic names for both profiles
        pp_a = await get_personality_profile(profile_a["mbti"], profile_a["attachment"])
        pp_b = await get_personality_profile(profile_b["mbti"], profile_b["attachment"])
        poetic_a = pp_a["poetic_name"] if pp_a else "The Unknown Soul"
        poetic_b = pp_b["poetic_name"] if pp_b else "The Unknown Soul"

        # GPT generation — use initiator's CURRENT lang preference, never None
        user_lang = await pool.fetchrow("SELECT lang FROM users WHERE id=$1", report["initiated_by_user_id"])
        lang = (user_lang["lang"] if user_lang and user_lang["lang"] else None) or report.get("lang") or "en"
        gpt_result = await generate_compat_report(
            profile_a=prof_a_dict,
            profile_b=prof_b_dict,
            radar_a=radar_a,
            radar_b=radar_b,
            lang=lang,
            quiz_answers_a=qa_a,
            quiz_answers_b=qa_b,
        )

        # Assemble full report
        # Use AI-generated pairing_name if available, fallback to MBTI lookup
        ai_pairing = gpt_result.get("pairing_name", "")
        final_pairing = ai_pairing if ai_pairing else pairing_name
        
        # Merge algorithm dims with AI dims (50/50 when AI provides them)
        ai_dims = gpt_result.get("dimensions", {})
        def merge_dim(algo_key, ai_key):
            algo_val = dimensions.get(algo_key, 65)
            ai_val = ai_dims.get(ai_key)
            if ai_val is not None and isinstance(ai_val, (int, float)):
                return max(35, min(95, round((algo_val + ai_val) / 2)))
            return algo_val

        final_chemistry = merge_dim('dim_chemistry', 'chemistry')
        final_sync = merge_dim('dim_emotional_sync', 'emotional_sync')
        final_resonance = merge_dim('dim_resonance', 'resonance')
        final_synergy = merge_dim('dim_synergy', 'synergy')

        # Merge peak duration with AI suggestion
        ai_peak = gpt_result.get("peak_duration_days")
        if ai_peak and isinstance(ai_peak, (int, float)) and ai_peak > 0:
            merged_peak_days = max(1, round((peak['days'] + ai_peak) / 2))
            # Recalculate percentile for merged value
            if merged_peak_days <= 3: peak_pct = 3
            elif merged_peak_days <= 7: peak_pct = 10
            elif merged_peak_days <= 30: peak_pct = 30
            elif merged_peak_days <= 90: peak_pct = 60
            elif merged_peak_days <= 365: peak_pct = 81
            elif merged_peak_days <= 1095: peak_pct = 91
            elif merged_peak_days <= 2555: peak_pct = 97
            else: peak_pct = 99
        else:
            merged_peak_days = peak['days']
            peak_pct = peak['percentile']

        report_json = {
            "compat_score": compat_score,
            "pairing_name": final_pairing,
            # Person identities — for correct display on both sides
            "mbti_a": profile_a["mbti"],
            "mbti_b": profile_b["mbti"],
            "attachment_a": profile_a["attachment"],
            "attachment_b": profile_b["attachment"],
            "poetic_a": poetic_a,
            "poetic_b": poetic_b,
            # New dimension names
            "dim_chemistry": final_chemistry,
            "dim_emotional_sync": final_sync,
            "dim_resonance": final_resonance,
            "dim_synergy": final_synergy,
            # Legacy keys for backwards compat
            "dim_emotional": final_chemistry,
            "dim_communication": final_sync,
            "dim_growth": final_resonance,
            "dim_intimacy": final_synergy,
            # Peak duration
            "peak_duration_days": merged_peak_days,
            "peak_percentile": peak_pct,
            "peak_comment": gpt_result.get("peak_comment", ""),
            # AI content
            "core_energy": gpt_result.get("core_energy", ""),
            "growth_edges": gpt_result.get("growth_edges", []),
            "love_languages": gpt_result.get("love_languages", {}),
            "letter": gpt_result.get("letter", ""),
            "tags": gpt_result.get("tags", []),
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }

        await pool.execute(
            """UPDATE compat_reports
               SET status='done', report_json=$1::jsonb, completed_at=NOW()
               WHERE id=$2""",
            json.dumps(report_json), report_id,
        )
        logger.info(f"Compat report {report_id} generated successfully (score={compat_score})")

        # ── Notify the other person's code owner ──
        try:
            await _notify_code_owner(
                pool, report,
                initiator_mbti=profile_a["mbti"] if report["initiated_by_user_id"] == profile_a.get("user_id", 0) else profile_b["mbti"],
                initiator_attachment=profile_a["attachment"] if report["initiated_by_user_id"] == profile_a.get("user_id", 0) else profile_b["attachment"],
                compat_score=compat_score,
            )
        except Exception as notify_err:
            logger.warning(f"Compat notification failed (non-fatal): {notify_err}")

    except Exception as e:
        logger.error(f"Compat generation failed for report {report_id}: {e}", exc_info=True)
        await pool.execute(
            "UPDATE compat_reports SET status='failed', completed_at=NOW() WHERE id=$1",
            report_id,
        )


async def _notify_code_owner(pool, report, initiator_mbti: str, initiator_attachment: str, compat_score: int) -> None:
    """Send a notification to the code owner who did NOT initiate the compat.

    Privacy: reveals the initiator's type + vague score level, but NOT identity.
    """
    from app.routes.webhook import telegram_api_call

    initiated_by = report["initiated_by_user_id"]
    code_a_profile = await pool.fetchrow("SELECT user_id FROM profiles WHERE blink_code=$1", report["code_a"])
    code_b_profile = await pool.fetchrow("SELECT user_id FROM profiles WHERE blink_code=$1", report["code_b"])

    if not code_a_profile or not code_b_profile:
        return

    owner_a = code_a_profile["user_id"]
    owner_b = code_b_profile["user_id"]

    # Notify the person who did NOT initiate
    notify_user_id = owner_b if initiated_by == owner_a else owner_a
    if notify_user_id == initiated_by:
        return  # Both codes belong to initiator (testing self)

    # Determine user's language
    user_row = await pool.fetchrow("SELECT lang FROM users WHERE id=$1", notify_user_id)
    lang = user_row["lang"] if user_row else "en"

    # Vague score level
    ATTACH_LABELS = {
        "en": {"secure": "Secure", "anxious": "Anxious", "avoidant": "Avoidant", "disorganised": "Disorganised"},
        "zh": {"secure": "安全型", "anxious": "焦虑型", "avoidant": "回避型", "disorganised": "混乱型"},
        "ru": {"secure": "Надёжный", "anxious": "Тревожный", "avoidant": "Избегающий", "disorganised": "Дезорганизованный"},
    }
    attach_label = ATTACH_LABELS.get(lang, ATTACH_LABELS["en"]).get(initiator_attachment, initiator_attachment)

    if compat_score >= 80:
        level_en, level_zh, level_ru = "High 🔥", "偏高 🔥", "Высокая 🔥"
    elif compat_score >= 55:
        level_en, level_zh, level_ru = "Medium ⚡", "中等 ⚡", "Средняя ⚡"
    else:
        level_en, level_zh, level_ru = "Low 💭", "偏低 💭", "Низкая 💭"

    level = {"en": level_en, "zh": level_zh, "ru": level_ru}.get(lang, level_en)

    # Count total times this user's codes have been used in compat reports
    compat_count = await pool.fetchval(
        """SELECT COUNT(*) FROM compat_reports
           WHERE status='done'
             AND initiated_by_user_id != $1
             AND (code_a IN (SELECT blink_code FROM profiles WHERE user_id=$1)
               OR code_b IN (SELECT blink_code FROM profiles WHERE user_id=$1))""",
        notify_user_id,
    )

    TEXTS = {
        "en": (
            f"✨ Someone just tested their chemistry with you!\n\n"
            f"Their type: *{initiator_mbti}* · {attach_label}\n"
            f"Compatibility: {level}\n\n"
            f"📊 Your code has been used in {compat_count} compatibility readings total.\n\n"
            f"_Share your BLINK code wider to see who matches with you_ 💜"
        ),
        "zh": (
            f"✨ 有人刚用你的代码测了合盘！\n\n"
            f"对方类型：*{initiator_mbti}* · {attach_label}\n"
            f"契合度：{level}\n\n"
            f"📊 你的代码已被用于 {compat_count} 次合盘。\n\n"
            f"_把你的 BLINK 代码分享给更多人吧_ 💜"
        ),
        "ru": (
            f"✨ Кто-то только что проверил совместимость с тобой!\n\n"
            f"Их тип: *{initiator_mbti}* · {attach_label}\n"
            f"Совместимость: {level}\n\n"
            f"📊 Твой код использовали в {compat_count} отчётах совместимости.\n\n"
            f"_Поделись своим BLINK кодом с другими_ 💜"
        ),
    }

    text = TEXTS.get(lang, TEXTS["en"])

    from app.config import settings
    mini_app_url = settings.MINI_APP_URL
    if not mini_app_url.startswith("https://") or "t.me/" in mini_app_url:
        mini_app_url = "https://blink-frontend-production.up.railway.app"

    await telegram_api_call("sendMessage", {
        "chat_id": notify_user_id,
        "text": text,
        "parse_mode": "Markdown",
        "reply_markup": {
            "inline_keyboard": [[{
                "text": "✦ Open Blink",
                "web_app": {"url": mini_app_url},
            }]],
        },
    })
    logger.info(f"Compat notification sent to user {notify_user_id} (score={compat_score}, type={initiator_mbti})")


async def _validate_compat_codes(pool, body, user_id):
    """Shared validation for compat invoice / free compat. Returns (error_response, lang, code_b_user_id) or (None, lang, code_b_user_id)."""
    if body.code_a == body.code_b:
        return (JSONResponse(status_code=400, content={"error": "invalid_params", "detail": "Codes must be different"}), None, None)
    profile_a = await pool.fetchrow("SELECT blink_code FROM profiles WHERE blink_code=$1", body.code_a)
    if not profile_a:
        return (JSONResponse(status_code=404, content={"error": "not_found", "detail": f"Code {body.code_a} not found"}), None, None)
    profile_b = await pool.fetchrow("SELECT blink_code FROM profiles WHERE blink_code=$1", body.code_b)
    if not profile_b:
        return (JSONResponse(status_code=404, content={"error": "not_found", "detail": f"Code {body.code_b} not found"}), None, None)
    user_lang_row = await pool.fetchrow("SELECT lang FROM users WHERE id=$1", user_id)
    lang = user_lang_row["lang"] if user_lang_row else "en"
    code_b_profile = await pool.fetchrow("SELECT user_id FROM profiles WHERE blink_code=$1", body.code_b)
    code_b_user_id = code_b_profile["user_id"] if code_b_profile else None
    return (None, lang, code_b_user_id)


@router.post("/invoice")
async def compat_invoice(request: Request, body: CompatInvoiceRequest):
    """Create a 50 Stars invoice for a compatibility report.

    First checks if user has free compat credits from referrals.
    If yes, uses a credit and starts generation immediately (no payment).
    If no, creates a Telegram Stars invoice.
    """
    user_id = request.state.user_id
    pool = get_pool()

    try:
        err, lang, code_b_user_id = await _validate_compat_codes(pool, body, user_id)
        if err:
            return err

        # Check free compat credits first
        user_row = await pool.fetchrow(
            "SELECT free_compat_credits FROM users WHERE id=$1", user_id
        )
        free_credits = user_row["free_compat_credits"] if user_row else 0

        if free_credits > 0:
            # Use a free credit — no payment needed
            # Use UPDATE ... RETURNING to atomically check+consume in one step
            consumed = await pool.fetchval(
                "UPDATE users SET free_compat_credits = free_compat_credits - 1 WHERE id=$1 AND free_compat_credits > 0 RETURNING free_compat_credits",
                user_id,
            )
            if consumed is None:
                # Race condition: credits were consumed between SELECT and UPDATE
                free_credits = 0  # Fall through to paid invoice path below
            else:
                report_id = await pool.fetchval(
                    """INSERT INTO compat_reports
                       (code_a, code_b, initiated_by_user_id, lang, status, amount_paid,
                        payment_method, code_b_user_id, charge_id, retry_count, created_at)
                       VALUES ($1, $2, $3, $4, 'generating', 0, 'referral_credit', $5, 'free', 0, NOW())
                       RETURNING id""",
                    body.code_a, body.code_b, user_id, lang, code_b_user_id,
                )
                # Start generation immediately
                import asyncio
                asyncio.create_task(_run_compat_generation(report_id, pool))
                logger.info(f"Free compat report started: report_id={report_id}, user={user_id}, codes={body.code_a}×{body.code_b}")
                return {
                    "free_credit_used": True,
                    "report_id": str(report_id),
                    "credits_remaining": consumed,
                }

        # No free credits — create paid invoice
        report_id = await pool.fetchval(
            """INSERT INTO compat_reports
               (code_a, code_b, initiated_by_user_id, lang, status, amount_paid,
                payment_method, code_b_user_id, retry_count, created_at)
               VALUES ($1, $2, $3, $4, 'pending', 50, 'stars', $5, 0, NOW())
               RETURNING id""",
            body.code_a, body.code_b, user_id, lang, code_b_user_id,
        )

        payload = f"compat_report:{report_id}"
        invoice_link = await create_invoice_link(
            title="Blink Compatibility Report",
            description=f"Deep AI analysis of {body.code_a} × {body.code_b}",
            payload=payload,
            amount=50,
        )

        logger.info(f"Compat invoice created: report_id={report_id}, codes={body.code_a}×{body.code_b}")

        return {
            "invoice_link": invoice_link,
            "report_id": str(report_id),
        }

    except Exception as e:
        logger.error(f"Error creating compat invoice: {e}", exc_info=True)
        return JSONResponse(status_code=500, content={"error": "internal_error", "detail": str(e)})


@router.get("/status/{report_id}")
async def compat_status(request: Request, report_id: int):
    """Check the status of a compatibility report.

    Returns current status and the full report if generation is complete.
    Used for both polling during generation and reconnection after disconnect.
    """
    pool = get_pool()

    try:
        report = await pool.fetchrow(
            "SELECT id, status, report_json, code_a, code_b FROM compat_reports WHERE id=$1",
            report_id,
        )

        if not report:
            return JSONResponse(status_code=404, content={"error": "not_found"})

        status = report["status"]

        if status == "done" and report["report_json"]:
            report_data = json.loads(report["report_json"]) if isinstance(report["report_json"], str) else report["report_json"]

            # Backfill mbti_a/mbti_b for old reports that don't have them
            if not report_data.get("mbti_a") or not report_data.get("mbti_b"):
                prof_a = await pool.fetchrow(
                    "SELECT mbti, attachment FROM profiles WHERE blink_code=$1",
                    report["code_a"],
                )
                prof_b = await pool.fetchrow(
                    "SELECT mbti, attachment FROM profiles WHERE blink_code=$1",
                    report["code_b"],
                )
                if prof_a:
                    report_data["mbti_a"] = prof_a["mbti"]
                    report_data.setdefault("attachment_a", prof_a["attachment"])
                    pp_a = await get_personality_profile(prof_a["mbti"], prof_a["attachment"])
                    report_data.setdefault("poetic_a", pp_a["poetic_name"] if pp_a else "The Unknown Soul")
                if prof_b:
                    report_data["mbti_b"] = prof_b["mbti"]
                    report_data.setdefault("attachment_b", prof_b["attachment"])
                    pp_b = await get_personality_profile(prof_b["mbti"], prof_b["attachment"])
                    report_data.setdefault("poetic_b", pp_b["poetic_name"] if pp_b else "The Unknown Soul")

            return {
                "status": "done",
                "report": report_data,
            }

        return {
            "status": status,
            "report": None,
        }

    except Exception as e:
        logger.error(f"Error checking compat status: {e}", exc_info=True)
        return JSONResponse(status_code=500, content={"error": "internal_error"})


@router.post("/retry")
async def compat_retry(request: Request, body: CompatRetryRequest):
    """Retry a failed compatibility report generation.

    Verifies charge_id exists (payment was made) and retry_count < 3.
    Re-triggers async GPT generation.
    """
    pool = get_pool()

    try:
        report_id = int(body.report_id)
        report = await pool.fetchrow(
            "SELECT * FROM compat_reports WHERE id=$1", report_id
        )

        if not report:
            return JSONResponse(status_code=404, content={"error": "not_found"})

        # Verify charge_id exists (payment was made)
        if not report["charge_id"]:
            return JSONResponse(
                status_code=403,
                content={"error": "forbidden", "detail": "No payment record found for this report"},
            )

        # Check retry limit
        if report["retry_count"] >= 3:
            return JSONResponse(
                status_code=403,
                content={"error": "forbidden", "detail": "Maximum retry attempts (3) exceeded"},
            )

        # Increment retry count and set status to generating
        await pool.execute(
            """UPDATE compat_reports
               SET status='generating', retry_count=retry_count+1, completed_at=NULL
               WHERE id=$1""",
            report_id,
        )

        # Trigger async generation
        asyncio.create_task(_run_compat_generation(report_id, pool))

        logger.info(f"Compat report {report_id} retry triggered (attempt {report['retry_count'] + 1})")

        return {"status": "generating"}

    except ValueError:
        return JSONResponse(
            status_code=400,
            content={"error": "invalid_params", "detail": "Invalid report_id"},
        )
    except Exception as e:
        logger.error(f"Error retrying compat report: {e}", exc_info=True)
        return JSONResponse(status_code=500, content={"error": "internal_error"})


@router.get("/history")
async def compat_history(request: Request):
    """List all compat reports for the current user.

    Returns reports where initiated_by_user_id matches, ordered by
    created_at descending. Includes done and failed reports.
    """
    user_id = request.state.user_id
    pool = get_pool()

    try:
        rows = await pool.fetch(
            """SELECT id, code_a, code_b, status, report_json, created_at
               FROM compat_reports
               WHERE initiated_by_user_id=$1
               ORDER BY created_at DESC
               LIMIT 50""",
            user_id,
        )

        history = []
        for row in rows:
            item = {
                "report_id": str(row["id"]),
                "code_a": row["code_a"],
                "code_b": row["code_b"],
                "status": row["status"],
                "created_at": row["created_at"].isoformat() if row["created_at"] else "",
                "pairing_name": None,
                "compat_score": None,
            }

            if row["status"] == "done" and row["report_json"]:
                report_data = json.loads(row["report_json"]) if isinstance(row["report_json"], str) else row["report_json"]
                item["pairing_name"] = report_data.get("pairing_name")
                item["compat_score"] = report_data.get("compat_score")

            history.append(item)

        return {"history": history}

    except Exception as e:
        logger.error(f"Error fetching compat history: {e}", exc_info=True)
        return JSONResponse(status_code=500, content={"error": "internal_error"})
