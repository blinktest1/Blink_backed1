"""
User-related API routes:
  POST /api/user/init          — Register or return latest profile
  POST /api/user/submit        — Submit quiz answers, get profile (sync)
  POST /api/user/submit-async  — Submit quiz answers, get job_id (async)
  GET  /api/user/job-status    — Poll async job
  GET  /api/user/lookup        — Lookup public info by blink_code
  POST /api/user/retest-invoice — Create retest payment invoice
  POST /api/user/set-lang      — Update language preference
"""

import json
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.algorithm import compute_radar
from app.config import settings
from app.database import get_pool
from app.models import UserInitRequest, UserSubmitRequest
from app.profile_engine import (
    build_profile_response,
    generate_blink_code,
    run_profile_pipeline,
)
from app.redis_client import (
    check_daily_submit_limit,
    check_submit_lock,
    consume_retest_credit,
    get_personality_profile,
    set_submit_lock,
)

logger = logging.getLogger("blink.routes.user")

router = APIRouter(prefix="/api/user", tags=["user"])


from app.telegram_helpers import create_invoice_link


@router.post("/init")
async def user_init(request: Request, body: UserInitRequest):
    """Register a new user or return their latest profile.

    Also handles referral tracking and pending report detection.
    Always returns free_submits_used for paywall logic.
    """
    user_id = request.state.user_id
    pool = get_pool()

    try:
        # Upsert user
        user = await pool.fetchrow("SELECT * FROM users WHERE id=$1", user_id)

        if not user:
            # New user — insert
            referrer_id = None
            if body.ref:
                try:
                    ref_id = int(body.ref)
                    # Verify referrer exists
                    ref_exists = await pool.fetchval("SELECT 1 FROM users WHERE id=$1", ref_id)
                    if ref_exists and ref_id != user_id:
                        referrer_id = ref_id
                except (ValueError, TypeError):
                    pass

            await pool.execute(
                """INSERT INTO users (id, lang, referrer_id, free_submits_used, created_at)
                   VALUES ($1, $2, $3, 0, NOW())
                   ON CONFLICT (id) DO NOTHING""",
                user_id, body.lang, referrer_id,
            )

            # Record referral if applicable
            if referrer_id:
                await pool.execute(
                    """INSERT INTO referrals (inviter_id, invitee_id, created_at)
                       VALUES ($1, $2, NOW())
                       ON CONFLICT DO NOTHING""",
                    referrer_id, user_id,
                )
                logger.info(f"Referral recorded: {referrer_id} → {user_id}")

            # Reload user
            user = await pool.fetchrow("SELECT * FROM users WHERE id=$1", user_id)
        # Language priority: backend (set via /lang_xx bot cmd) > localStorage > TG detect
        # Only use frontend lang for brand-new users who haven't set lang via bot yet.
        # For existing users, backend lang is authoritative — don't overwrite.

        # Parallel fetch: profile + pending report (independent queries)
        import asyncio
        profile_task = pool.fetchrow(
            """SELECT * FROM profiles WHERE user_id=$1
               ORDER BY created_at DESC LIMIT 1""",
            user_id,
        )
        pending_task = pool.fetchrow(
            """SELECT id, code_a, code_b FROM compat_reports
               WHERE initiated_by_user_id=$1 AND status IN ('pending', 'generating')
               ORDER BY created_at DESC LIMIT 1""",
            user_id,
        )
        profile, pending = await asyncio.gather(profile_task, pending_task)

        free_submits_used = user["free_submits_used"]
        free_compat_credits = user["free_compat_credits"] if "free_compat_credits" in user else 0

        if not profile:
            return {
                "user_id": user_id,
                "has_result": False,
                "blink_code": None,
                "lang": user["lang"],
                "pending_report_id": str(pending["id"]) if pending else None,
                "free_submits_used": free_submits_used,
                "free_compat_credits": free_compat_credits,
            }

        # Build profile object from stored data
        pp = await get_personality_profile(profile["mbti"], profile["attachment"])
        if not pp:
            pp = {"poetic_name": "The Unknown Soul", "soul_match_mbti": "ENFJ",
                  "soul_match_name": "The Radiant Guide", "same_type_pct": 0.025}

        # Parse stored quiz answers for radar computation
        quiz_answers = json.loads(profile["quiz_answers"]) if isinstance(profile["quiz_answers"], str) else profile["quiz_answers"]
        radar = compute_radar(quiz_answers)
        eq_score = 0  # EQ removed from UI

        current_lang = user["lang"] or "en"
        profile_lang = profile["lang"] if "lang" in profile.keys() else None

        # Get GPT-generated content stored alongside the profile
        gpt_data = None
        gpt_raw = profile["gpt_content"] if "gpt_content" in profile.keys() else None
        if gpt_raw:
            gpt_data = json.loads(gpt_raw) if isinstance(gpt_raw, str) else gpt_raw

        if not gpt_data:
            from app.gpt import get_fallback_profile
            gpt_data = get_fallback_profile(current_lang)

        # Translate AI content if profile language differs from user's current language
        if gpt_data and profile_lang and profile_lang != current_lang:
            try:
                from app.translate import translate_gpt_content
                from app.redis_client import get_redis as _get_redis
                # Check Redis cache first (instant). If cached, use it. If not, return
                # original content and warm the cache in background for next load.
                cache_key = f"translate:{profile['id']}:{current_lang}"
                _redis = None
                try:
                    _redis = _get_redis()
                except RuntimeError:
                    pass
                cached = await _redis.get(cache_key) if _redis else None
                if cached:
                    import json as _json
                    translated = _json.loads(cached)
                    gpt_data = {**gpt_data, **translated}
                    logger.info(f"Translation cache hit for profile {profile['id']} -> {current_lang}")
                else:
                    # No cache — fire background task to warm it, return original content now
                    import asyncio
                    asyncio.create_task(translate_gpt_content(
                        gpt_data, profile["id"], profile_lang, current_lang
                    ))
                    logger.info(f"Translation cache miss for profile {profile['id']}, warming in background")
            except Exception as e:
                logger.warning(f"Translation failed for user {user_id}: {e}")

        strengths = gpt_data.get("strengths", [
            {"label": "Emotional Depth", "text": "You feel things at a level most people can't access."},
            {"label": "Pattern Reader", "text": "You notice the small shifts others miss entirely."},
            {"label": "Quiet Loyalty", "text": "When you're in, you're all the way in."},
        ])
        blind_spots = gpt_data.get("blind_spots", [
            {"label": "Over-Processing", "text": "You replay moments until they lose their original shape."},
            {"label": "Guarded Entry", "text": "Your walls protect you but can also isolate you."},
            {"label": "Silent Expectations", "text": "You expect others to read you the way you read them."},
        ])

        profile_object = {
            "one_line": gpt_data.get("one_line", "A soul still unfolding."),
            "description": gpt_data.get("description", ""),
            "love_letter": gpt_data.get("love_letter", ""),
            "love_letter_pending": not bool(gpt_data.get("love_letter")),
            "depth": radar["depth"],
            "guard": radar["guard"],
            "heat": radar["heat"],
            "heal": radar["heal"],
            "read_score": radar["read_score"],
            "strengths": strengths,
            "blind_spots": blind_spots,
            "soul_match_mbti": pp["soul_match_mbti"],
            "soul_match_name": pp["soul_match_name"],
            "soul_match_reason": gpt_data.get("soul_match_reason", "Two depths that recognise each other."),
            "eq_score": eq_score,
            "same_type_pct": pp["same_type_pct"],
            "same_type_count": 0,  # will be filled below
        }

        # Query real same-type count from DB
        # Base: 2223 readings at launch, new users added ×5
        BASE_READINGS = 2223
        try:
            total_profiles = await pool.fetchval("SELECT COUNT(*) FROM profiles")
            same_mbti_count = await pool.fetchval(
                "SELECT COUNT(*) FROM profiles WHERE mbti=$1", profile["mbti"]
            )
            if total_profiles and total_profiles > 0:
                real_pct = same_mbti_count / total_profiles
                profile_object["same_type_pct"] = round(real_pct, 4)
                profile_object["same_type_count"] = BASE_READINGS + same_mbti_count * 5
            profile_object["total_readings"] = BASE_READINGS + total_profiles * 5
        except Exception as e:
            logger.debug(f"same_type query note: {e}")

        return {
            "user_id": user_id,
            "has_result": True,
            "blink_code": profile["blink_code"],
            "mbti": profile["mbti"],
            "attachment": profile["attachment"],
            "gender": profile["gender"],
            "zodiac": profile["zodiac"],
            "current_status": profile["current_status"],
            "emotion": profile["emotion"],
            "lang": user["lang"],  # Use user's current lang preference, not profile's
            "poetic_name": pp["poetic_name"],
            "love_persona": gpt_data.get("love_persona", ""),
            "love_persona_sub": gpt_data.get("love_persona_sub", ""),
            "archetype": "",
            "monologue": gpt_data.get("monologue", "I feel more than I show."),
            "eq_score": eq_score,
            "profile": profile_object,
            "free_submits_used": free_submits_used,
            "free_compat_credits": free_compat_credits,
            "pending_report_id": str(pending["id"]) if pending else None,
            "pending_code_a": pending["code_a"] if pending else None,
            "pending_code_b": pending["code_b"] if pending else None,
        }

    except Exception as e:
        logger.error(f"Error in user_init: {e}", exc_info=True)
        return JSONResponse(status_code=500, content={"error": "internal_error", "detail": str(e)})


@router.post("/set-lang")
async def set_lang(request: Request):
    """Update user's language preference."""
    user_id = request.state.user_id
    data = await request.json()
    lang = data.get("lang", "en")
    if lang not in ("en", "ru", "zh"):
        lang = "en"
    pool = get_pool()
    await pool.execute("UPDATE users SET lang=$1 WHERE id=$2", lang, user_id)
    logger.info(f"User {user_id} set lang to {lang} via API")
    return {"ok": True, "lang": lang}


@router.post("/submit")
async def user_submit(request: Request, body: UserSubmitRequest):
    """Submit quiz answers and generate a full profile synchronously."""
    user_id = request.state.user_id
    pool = get_pool()

    try:
        for i, ans in enumerate(body.quiz_answers):
            if ans < 1 or ans > 5:
                return JSONResponse(
                    status_code=400,
                    content={"error": "invalid_params", "detail": f"Answer {i+1} must be 1-5, got {ans}"},
                )

        locked = await check_submit_lock(user_id)
        if locked:
            last_profile = await pool.fetchrow(
                "SELECT * FROM profiles WHERE user_id=$1 ORDER BY created_at DESC LIMIT 1",
                user_id,
            )
            if last_profile:
                pp = await get_personality_profile(last_profile["mbti"], last_profile["attachment"])
                if not pp:
                    pp = {"poetic_name": "The Unknown Soul", "soul_match_mbti": "ENFJ", "soul_match_name": "The Radiant Guide", "same_type_pct": 0.025}
                quiz_answers = json.loads(last_profile["quiz_answers"]) if isinstance(last_profile["quiz_answers"], str) else last_profile["quiz_answers"]
                radar = compute_radar(quiz_answers)
                gpt_raw = last_profile["gpt_content"] if "gpt_content" in last_profile.keys() else None
                gpt_data = json.loads(gpt_raw) if isinstance(gpt_raw, str) else (gpt_raw or {})
                if not gpt_data:
                    from app.gpt import get_fallback_profile
                    gpt_data = get_fallback_profile(body.lang or "en")
                return build_profile_response({
                    "blink_code": last_profile["blink_code"],
                    "mbti": last_profile["mbti"],
                    "attachment": last_profile["attachment"],
                    "radar": radar,
                    "pp": pp,
                    "gpt_data": gpt_data,
                    "eq_score": 0,
                    "poetic_name": pp.get("poetic_name", "The Unknown Soul"),
                    "monologue": gpt_data.get("monologue", "I feel more than I show."),
                })
            logger.warning(f"Submit lock hit but no previous profile for user {user_id}")

        user = await pool.fetchrow("SELECT * FROM users WHERE id=$1", user_id)
        if not user:
            return JSONResponse(status_code=404, content={"error": "not_found", "detail": "User not found. Call /api/user/init first."})

        free_submits_used = user["free_submits_used"]
        is_paid_user = free_submits_used < 0
        if not is_paid_user and free_submits_used >= 1:
            paid_this_attempt = await consume_retest_credit(user_id)
            if not paid_this_attempt:
                return JSONResponse(status_code=402, content={"require_payment": True, "free_submits_used": free_submits_used})

        if not is_paid_user and await check_daily_submit_limit(user_id):
            return JSONResponse(status_code=429, content={"error": "rate_limited", "detail": "Daily submission limit reached (5/day)."})

        result = await run_profile_pipeline(
            user_id,
            pool,
            quiz_answers=body.quiz_answers,
            gender=body.gender,
            birth_year=body.birth_year,
            zodiac=body.zodiac,
            rel_history=body.rel_history,
            current_status=body.current_status,
            emotion=body.emotion,
            lang=body.lang,
            is_paid_user=is_paid_user,
        )
        return build_profile_response(result)

    except Exception as e:
        logger.error(f"Error in user_submit: {e}", exc_info=True)
        return JSONResponse(status_code=500, content={"error": "internal_error", "detail": str(e)})


@router.post("/submit-async")
async def user_submit_async(request: Request, body: UserSubmitRequest):
    """Submit quiz answers and get a job ID back immediately."""
    from app.queue import create_profile_job, process_profile_job

    user_id = request.state.user_id
    pool = get_pool()

    try:
        for i, ans in enumerate(body.quiz_answers):
            if ans < 1 or ans > 5:
                return JSONResponse(
                    status_code=400,
                    content={"error": "invalid_params", "detail": f"Answer {i+1} must be 1-5, got {ans}"},
                )

        user = await pool.fetchrow("SELECT * FROM users WHERE id=$1", user_id)
        if not user:
            return JSONResponse(status_code=404, content={"error": "not_found"})

        # Payment gate FIRST — must check before submit_lock so the paywall
        # can appear even if a previous attempt set the lock.
        free_submits_used = user["free_submits_used"]
        is_paid_user = free_submits_used < 0
        if not is_paid_user and free_submits_used >= 1:
            paid_this_attempt = await consume_retest_credit(user_id)
            if not paid_this_attempt:
                return JSONResponse(status_code=402, content={"require_payment": True, "free_submits_used": free_submits_used})

        if await check_submit_lock(user_id):
            return JSONResponse(status_code=429, content={"error": "rate_limited", "detail": "Please wait before submitting again."})

        if not is_paid_user and await check_daily_submit_limit(user_id):
            return JSONResponse(status_code=429, content={"error": "rate_limited", "detail": "Daily submission limit reached."})

        job_data = {
            "quiz_answers": body.quiz_answers,
            "gender": body.gender,
            "birth_year": body.birth_year,
            "zodiac": body.zodiac,
            "rel_history": body.rel_history,
            "current_status": body.current_status,
            "emotion": body.emotion,
            "lang": body.lang,
            "is_paid_user": is_paid_user,
        }
        job_id = await create_profile_job(user_id, job_data)
        import asyncio
        asyncio.create_task(process_profile_job(job_id, pool))
        return {"job_id": job_id, "status": "pending"}

    except Exception as e:
        logger.error(f"Error in submit_async: {e}", exc_info=True)
        return JSONResponse(status_code=500, content={"error": "internal_error"})


@router.get("/job-status")
async def job_status(request: Request, job_id: str):
    """Check the status of a profile generation job."""
    from app.queue import get_job_status, STATUS_COMPLETED

    job = await get_job_status(job_id)
    if not job:
        return JSONResponse(status_code=404, content={"error": "Job not found"})

    response = {"status": job["status"]}
    if job["status"] == STATUS_COMPLETED and job.get("result"):
        response["result"] = build_profile_response(job["result"])
    if job["status"] == "failed":
        response["error"] = job.get("error", "Unknown error")
    return response


@router.get("/lookup")
async def user_lookup(request: Request, code: str):
    """Look up public profile info by blink_code.

    Returns MBTI, attachment, and poetic_name for display in
    the compat payment confirmation modal.
    """
    pool = get_pool()

    try:
        if not code or not code.startswith("BLINK-") or len(code) != 12:
            return JSONResponse(
                status_code=400,
                content={"error": "invalid_params", "detail": "Invalid blink code format"},
            )

        profile = await pool.fetchrow(
            "SELECT mbti, attachment, blink_code FROM profiles WHERE blink_code=$1",
            code,
        )

        if not profile:
            return JSONResponse(status_code=404, content={"error": "User not found"})

        pp = await get_personality_profile(profile["mbti"], profile["attachment"])
        poetic_name = pp["poetic_name"] if pp else "The Unknown Soul"

        return {
            "blink_code": profile["blink_code"],
            "mbti": profile["mbti"],
            "attachment": profile["attachment"],
            "poetic_name": poetic_name,
        }

    except Exception as e:
        logger.error(f"Error in user_lookup: {e}", exc_info=True)
        return JSONResponse(status_code=500, content={"error": "internal_error"})


@router.post("/retest-invoice")
async def retest_invoice(request: Request):
    """Create a 25 Stars invoice for paid retesting.

    Called when submit returns 402 and user confirms on S-Paywall.
    Payload format: retest:{user_id} — webhook will trigger submit flow.
    """
    user_id = request.state.user_id

    try:
        payload = f"retest:{user_id}:{int(datetime.now(timezone.utc).timestamp())}"
        invoice_link = await create_invoice_link(
            title="Blink Retest",
            description="One additional personal profile generation",
            payload=payload,
            amount=25,
        )

        return {"invoice_link": invoice_link}

    except Exception as e:
        logger.error(f"Error creating retest invoice: {e}", exc_info=True)
        return JSONResponse(status_code=500, content={"error": "internal_error", "detail": str(e)})

