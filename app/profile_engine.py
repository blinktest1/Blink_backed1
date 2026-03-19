"""
Shared profile generation engine.

Single source of truth for the profile creation pipeline:
  validate → algorithm → AI generate → write DB → update user state

Used by: sync submit, async queue, admin regen.
"""

import json
import logging
from typing import Optional

from app.algorithm import (
    compute_age_band,
    compute_mbti_attachment,
    compute_radar,
    map_rel_history,
)
from app.openclaw_report import generate_love_letter, generate_profile
from app.redis_client import (
    get_personality_profile,
    increment_daily_submit,
    set_submit_lock,
)

logger = logging.getLogger("blink.profile_engine")

# Default personality profile when lookup misses
_DEFAULT_PP = {
    "poetic_name": "The Unknown Soul",
    "soul_match_mbti": "ENFJ",
    "soul_match_name": "The Radiant Guide",
    "same_type_pct": 0.025,
}


async def generate_blink_code(pool) -> str:
    """Generate a unique BLINK-XXXXXX code."""
    import random
    import string
    for _ in range(20):
        code = "BLINK-" + "".join(random.choices(string.ascii_uppercase + string.digits, k=6))
        exists = await pool.fetchval("SELECT 1 FROM profiles WHERE blink_code=$1", code)
        if not exists:
            return code
    raise RuntimeError("Could not generate unique blink code after 20 attempts")


async def _generate_love_letter_async(profile_id: int, lang: str, gpt_data: dict, pool) -> None:
    """Backfill love_letter without blocking first-screen response."""
    try:
        letter = await generate_love_letter(gpt_data, lang)
        if not letter:
            return
        updated = dict(gpt_data)
        updated["love_letter"] = letter
        await pool.execute(
            "UPDATE profiles SET gpt_content=$1::jsonb WHERE id=$2",
            json.dumps(updated),
            profile_id,
        )
        logger.info(f"Love letter backfilled for profile {profile_id}")
    except Exception as e:
        logger.warning(f"Love letter backfill failed for profile {profile_id}: {e}")


async def run_profile_pipeline(
    user_id: int,
    pool,
    *,
    quiz_answers: list,
    gender: str,
    birth_year: int,
    zodiac: str,
    rel_history: int,
    current_status: str,
    emotion: str,
    lang: str,
    is_paid_user: bool = False,
) -> dict:
    """Run the full profile generation pipeline.

    Returns dict with keys:
        blink_code, mbti, attachment, radar, pp, gpt_data, eq_score
    """
    # 1. Algorithm
    mbti, attachment = compute_mbti_attachment(quiz_answers)
    radar = compute_radar(quiz_answers)
    eq_score = 0
    age_band = compute_age_band(birth_year)
    rel_hist = map_rel_history(rel_history)

    # 2. Personality profile lookup
    pp = await get_personality_profile(mbti, attachment)
    if not pp:
        pp = dict(_DEFAULT_PP)

    # 3. Generate blink code
    blink_code = await generate_blink_code(pool)

    # 4. AI profile generation
    logger.info(f"Starting AI profile generation for user {user_id} ({mbti}/{attachment})")
    gpt_data = await generate_profile(
        mbti=mbti,
        attachment=attachment,
        gender=gender,
        age_band=age_band,
        rel_history=rel_hist,
        current_status=current_status,
        emotion=emotion,
        lang=lang,
        quiz_answers=quiz_answers,
        include_love_letter=False,
    )
    logger.info(f"AI core profile generation complete for user {user_id}")

    # 5. Write to DB
    quiz_json = json.dumps(quiz_answers)
    gpt_json = json.dumps(gpt_data)

    profile_id = await pool.fetchval(
        """INSERT INTO profiles
           (user_id, blink_code, gender, birth_year, zodiac, age_band,
            rel_history, current_status, emotion, mbti, attachment, lang,
            quiz_answers, gpt_content, created_at)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12,
                   $13::jsonb, $14::jsonb, NOW())
           RETURNING id""",
        user_id, blink_code, gender, birth_year, zodiac,
        age_band, rel_hist, current_status, emotion,
        mbti, attachment, lang, quiz_json, gpt_json,
    )

    # 5.5 Generate long love letter in background without blocking response
    import asyncio
    asyncio.create_task(_generate_love_letter_async(profile_id, lang, gpt_data, pool))

    # 6. Sync user lang
    if lang in ("en", "ru", "zh"):
        await pool.execute("UPDATE users SET lang=$1 WHERE id=$2", lang, user_id)

    # 7. Update free_submits_used
    if not is_paid_user:
        await pool.execute(
            "UPDATE users SET free_submits_used = free_submits_used + 1 WHERE id=$1",
            user_id,
        )

    # 8. Set submit lock + daily counter
    await set_submit_lock(user_id)
    await increment_daily_submit(user_id)

    # 9. Referral reward
    await _try_referral_reward(user_id, pool)

    # 10. Live stats for display
    BASE_READINGS = 2223
    try:
        total_profiles = await pool.fetchval("SELECT COUNT(*) FROM profiles")
        same_mbti_count = await pool.fetchval(
            "SELECT COUNT(*) FROM profiles WHERE mbti=$1", mbti
        )
        total_readings = BASE_READINGS + (total_profiles or 0) * 5
        same_type_count = BASE_READINGS + (same_mbti_count or 0) * 5
        same_type_pct = round(same_mbti_count / total_profiles, 4) if total_profiles else 0.025
    except Exception:
        total_readings = BASE_READINGS
        same_type_count = BASE_READINGS
        same_type_pct = pp.get("same_type_pct", 0.025)

    return {
        "blink_code": blink_code,
        "mbti": mbti,
        "attachment": attachment,
        "radar": radar,
        "pp": pp,
        "gpt_data": gpt_data,
        "eq_score": eq_score,
        "poetic_name": pp.get("poetic_name", "The Unknown Soul"),
        "monologue": gpt_data.get("monologue", "I feel more than I show."),
        "same_type_count": same_type_count,
        "total_readings": total_readings,
        "same_type_pct": same_type_pct,
    }


async def _try_referral_reward(user_id: int, pool) -> None:
    """Grant inviter +1 free compat credit when invitee completes first profile."""
    try:
        ref_row = await pool.fetchrow(
            """SELECT id, inviter_id FROM referrals
               WHERE invitee_id = $1 AND reward_granted = FALSE
               LIMIT 1""",
            user_id,
        )
        if not ref_row:
            return
        profile_count = await pool.fetchval(
            "SELECT COUNT(*) FROM profiles WHERE user_id = $1", user_id
        )
        if profile_count == 1:
            await pool.execute(
                "UPDATE users SET free_compat_credits = free_compat_credits + 1 WHERE id = $1",
                ref_row["inviter_id"],
            )
            await pool.execute(
                "UPDATE referrals SET reward_granted = TRUE WHERE id = $1",
                ref_row["id"],
            )
            logger.info(
                f"Referral reward: inviter {ref_row['inviter_id']} got +1 free compat credit (invitee {user_id})"
            )
    except Exception as e:
        logger.warning(f"Referral reward check failed (non-fatal): {e}")


def build_profile_response(result: dict) -> dict:
    """Build the standard profile API response from pipeline result."""
    pp = result["pp"]
    gpt_data = result["gpt_data"]
    radar = result["radar"]

    # Use live counts if injected by caller, otherwise fallback to base
    BASE_READINGS = 2223
    same_type_count = result.get("same_type_count", BASE_READINGS)
    total_readings = result.get("total_readings", BASE_READINGS)
    same_type_pct = result.get("same_type_pct", pp.get("same_type_pct", 0.025))

    profile_object = {
        "one_line": gpt_data.get("one_line", "A soul still unfolding."),
        "description": gpt_data.get("description", ""),
        "love_letter": gpt_data.get("love_letter", ""),
        "love_letter_pending": not bool(gpt_data.get("love_letter")),
        "crush_speed": radar.get("crush_speed", radar.get("heat", 0.5)),
        "emotional_walls": radar.get("emotional_walls", radar.get("guard", 0.5)),
        "intimacy_craving": radar.get("intimacy_craving", radar.get("depth", 0.5)),
        "bounce_back": radar.get("bounce_back", radar.get("heal", 0.5)),
        "sixth_sense": radar.get("sixth_sense", radar.get("read_score", 0.5)),
        "depth": radar.get("depth", 0.5),
        "guard": radar.get("guard", 0.5),
        "heat": radar.get("heat", 0.5),
        "heal": radar.get("heal", 0.5),
        "read_score": radar.get("read_score", 0.5),
        "strengths": gpt_data.get("strengths", []),
        "blind_spots": gpt_data.get("blind_spots", []),
        "soul_match_mbti": pp.get("soul_match_mbti", "ENFJ"),
        "soul_match_name": pp.get("soul_match_name", "The Radiant Guide"),
        "soul_match_reason": gpt_data.get("soul_match_reason", "Two depths that recognise each other."),
        "eq_score": 0,
        "same_type_pct": same_type_pct,
        "same_type_count": same_type_count,
        "total_readings": total_readings,
    }

    return {
        "blink_code": result["blink_code"],
        "mbti": result["mbti"],
        "attachment": result["attachment"],
        "poetic_name": result["poetic_name"],
        "love_persona": gpt_data.get("love_persona", ""),
        "love_persona_sub": gpt_data.get("love_persona_sub", ""),
        "monologue": result["monologue"],
        "eq_score": 0,
        "profile": profile_object,
    }
