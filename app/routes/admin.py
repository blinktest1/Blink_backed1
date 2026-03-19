"""
Admin API routes.
All protected by X-Admin-Secret header.
"""

import asyncio
import json
import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.config import settings
from app.database import get_pool

logger = logging.getLogger("blink.routes.admin")

router = APIRouter(prefix="/admin", tags=["admin"])


def _check_auth(request: Request) -> bool:
    secret = settings.ADMIN_SECRET or settings.WEBHOOK_SECRET
    if not secret:
        logger.warning("Admin access attempted but no ADMIN_SECRET or WEBHOOK_SECRET configured")
        return False
    return request.headers.get("X-Admin-Secret", "") == secret


@router.post("/regen-compat")
async def regen_compat(request: Request):
    """Regenerate all compat reports."""
    if not _check_auth(request):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    pool = get_pool()
    reports = await pool.fetch("SELECT id FROM compat_reports")
    from app.routes.compat import _run_compat_generation
    for row in reports:
        await pool.execute("UPDATE compat_reports SET status='generating', report_json=NULL WHERE id=$1", row['id'])
        asyncio.create_task(_run_compat_generation(row['id'], pool))
    return {"triggered": len(reports)}


@router.post("/user/{user_id}/reset-submits")
async def reset_submits(user_id: int, request: Request):
    """Reset a user's free_submits_used counter."""
    if not _check_auth(request):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    pool = get_pool()
    body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    value = body.get("value", 1)
    await pool.execute("UPDATE users SET free_submits_used=$1 WHERE id=$2", value, user_id)
    return {"user_id": user_id, "free_submits_used": value}


@router.post("/user/{user_id}/set-free-compat-credits")
async def set_free_compat_credits(user_id: int, request: Request):
    """Set a user's free_compat_credits."""
    if not _check_auth(request):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    pool = get_pool()
    body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    value = body.get("value", 0)
    await pool.execute("UPDATE users SET free_compat_credits=$1 WHERE id=$2", value, user_id)
    return {"user_id": user_id, "free_compat_credits": value}


@router.post("/user/{user_id}/set-lang")
async def admin_set_lang(user_id: int, request: Request):
    """Set a user's language preference."""
    if not _check_auth(request):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    pool = get_pool()
    body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    lang = body.get("lang", "en")
    if lang not in ("en", "ru", "zh"):
        lang = "en"
    await pool.execute("UPDATE users SET lang=$1 WHERE id=$2", lang, user_id)
    return {"user_id": user_id, "lang": lang}


@router.post("/regen-profiles")
async def regen_profiles(request: Request):
    """Regenerate all user profiles."""
    if not _check_auth(request):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    pool = get_pool()
    profiles = await pool.fetch(
        "SELECT p.id, p.user_id, p.mbti, p.attachment, p.gender, p.age_band, p.rel_history, "
        "p.current_status, p.emotion, p.quiz_answers, u.lang "
        "FROM profiles p JOIN users u ON p.user_id = u.id"
    )
    from app.openclaw_report import generate_profile
    regenerated = 0
    for p in profiles:
        try:
            qa = p['quiz_answers'] if isinstance(p['quiz_answers'], list) else (
                json.loads(p['quiz_answers']) if isinstance(p['quiz_answers'], str) else None
            )
            gpt_data = await generate_profile(
                mbti=p['mbti'], attachment=p['attachment'], gender=p['gender'],
                age_band=p['age_band'], rel_history=p['rel_history'],
                current_status=p['current_status'], emotion=p['emotion'],
                lang=p['lang'] or 'en', quiz_answers=qa,
            )
            await pool.execute(
                "UPDATE profiles SET gpt_content=$1::jsonb WHERE id=$2",
                json.dumps(gpt_data), p['id']
            )
            regenerated += 1
            await asyncio.sleep(1)
        except Exception as e:
            logger.error(f"Failed to regen profile {p['id']}: {e}")
    return {"regenerated": regenerated, "total": len(profiles)}


@router.get("/compat/{report_id}")
async def compat_detail(report_id: int, request: Request):
    """View raw compat report JSON."""
    if not _check_auth(request):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    pool = get_pool()
    row = await pool.fetchrow("SELECT * FROM compat_reports WHERE id=$1", report_id)
    if not row:
        return JSONResponse({"error": "not found"}, status_code=404)
    report_json = json.loads(row["report_json"]) if isinstance(row["report_json"], str) else row["report_json"]
    return {
        "id": row["id"],
        "status": row["status"],
        "lang": row["lang"],
        "code_a": row["code_a"],
        "code_b": row["code_b"],
        "report_json": report_json,
        "created_at": str(row["created_at"]),
        "completed_at": str(row["completed_at"]) if row["completed_at"] else None,
    }


@router.get("/user/{user_id}")
async def user_info(user_id: int, request: Request):
    """Lookup a specific user's data."""
    if not _check_auth(request):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    pool = get_pool()
    user = await pool.fetchrow("SELECT * FROM users WHERE id=$1", user_id)
    if not user:
        return JSONResponse({"error": "not found"}, status_code=404)
    profiles = await pool.fetch(
        "SELECT id, blink_code, mbti, attachment, lang, created_at FROM profiles WHERE user_id=$1 ORDER BY created_at DESC", user_id
    )
    return {
        "user_id": user["id"],
        "lang": user["lang"],
        "free_submits_used": user["free_submits_used"],
        "created_at": str(user["created_at"]),
        "profiles": [{"id": p["id"], "blink_code": p["blink_code"], "mbti": p["mbti"], "attachment": p["attachment"], "lang": p["lang"], "created_at": str(p["created_at"])} for p in profiles],
    }


@router.get("/lookup/{blink_code}")
async def lookup_code(blink_code: str, request: Request):
    """Find user by blink code."""
    if not _check_auth(request):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    pool = get_pool()
    row = await pool.fetchrow(
        "SELECT user_id, id, mbti, attachment, lang, created_at FROM profiles WHERE blink_code=$1", blink_code
    )
    if not row:
        return JSONResponse({"error": "not found"}, status_code=404)
    return {"user_id": row["user_id"], "profile_id": row["id"], "mbti": row["mbti"],
            "attachment": row["attachment"], "lang": row["lang"], "created_at": str(row["created_at"])}


@router.get("/stats")
async def stats(request: Request):
    """Dashboard: user/profile/compat stats."""
    if not _check_auth(request):
        return JSONResponse({"error": "forbidden"}, status_code=403)

    pool = get_pool()

    total_users = await pool.fetchval("SELECT COUNT(*) FROM users")
    total_profiles = await pool.fetchval("SELECT COUNT(*) FROM profiles")
    total_compat = await pool.fetchval("SELECT COUNT(*) FROM compat_reports")

    lang_stats = await pool.fetch("SELECT lang, COUNT(*) as cnt FROM users GROUP BY lang ORDER BY cnt DESC")
    mbti_stats = await pool.fetch("SELECT mbti, COUNT(*) as cnt FROM profiles GROUP BY mbti ORDER BY cnt DESC")
    attach_stats = await pool.fetch("SELECT attachment, COUNT(*) as cnt FROM profiles GROUP BY attachment ORDER BY cnt DESC")

    new_24h = await pool.fetchval("SELECT COUNT(*) FROM users WHERE created_at > NOW() - INTERVAL '24 hours'")
    new_1h = await pool.fetchval("SELECT COUNT(*) FROM users WHERE created_at > NOW() - INTERVAL '1 hour'")
    new_10m = await pool.fetchval("SELECT COUNT(*) FROM users WHERE created_at > NOW() - INTERVAL '10 minutes'")
    profiles_24h = await pool.fetchval("SELECT COUNT(*) FROM profiles WHERE created_at > NOW() - INTERVAL '24 hours'")

    compat_done = await pool.fetchval("SELECT COUNT(*) FROM compat_reports WHERE status='done'")
    compat_pending = await pool.fetchval("SELECT COUNT(*) FROM compat_reports WHERE status IN ('pending','generating')")
    compat_failed = await pool.fetchval("SELECT COUNT(*) FROM compat_reports WHERE status='failed'")

    conversion = round(total_profiles / total_users * 100, 1) if total_users > 0 else 0

    return {
        "totals": {"users": total_users, "profiles": total_profiles, "compat_reports": total_compat, "conversion_pct": conversion},
        "recent": {"users_10m": new_10m, "users_1h": new_1h, "users_24h": new_24h, "profiles_24h": profiles_24h},
        "languages": {r["lang"]: r["cnt"] for r in lang_stats},
        "mbti": {r["mbti"]: r["cnt"] for r in mbti_stats},
        "attachment": {r["attachment"]: r["cnt"] for r in attach_stats},
        "compat": {"done": compat_done, "pending": compat_pending, "failed": compat_failed},
    }


# ─── AI Provider Management ─────────────────────────────────────────────────


@router.get("/ai/providers")
async def ai_providers(request: Request):
    """View all AI providers: health, daily usage, and disabled status."""
    if not _check_auth(request):
        return JSONResponse({"error": "forbidden"}, status_code=403)

    from app.openclaw_report import _get_provider_chain
    from app.redis_client import (
        get_provider_health,
        is_provider_disabled,
        get_redis,
    )
    from datetime import datetime, timezone

    chain = _get_provider_chain()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    r = get_redis()

    providers = []
    for p in chain:
        name = p["name"]
        health = await get_provider_health(name)
        disabled = await is_provider_disabled(name)

        # Get daily usage count
        daily_key = f"ai_daily:{name}:{today}"
        try:
            daily_count = int(await r.get(daily_key) or 0)
        except Exception:
            daily_count = 0

        providers.append({
            "name": name,
            "model": p["model"],
            "disabled": disabled,
            "daily_calls": daily_count,
            "health": health,
        })

    # Global daily total
    try:
        global_count = int(await r.get(f"ai_daily:global:{today}") or 0)
    except Exception:
        global_count = 0

    return {
        "providers": providers,
        "global_daily_calls": global_count,
    }


@router.post("/ai/provider/{provider_name}/disable")
async def disable_provider(provider_name: str, request: Request):
    """Temporarily disable a provider (skipped in failover chain)."""
    if not _check_auth(request):
        return JSONResponse({"error": "forbidden"}, status_code=403)

    from app.redis_client import set_provider_disabled
    await set_provider_disabled(provider_name, disabled=True)
    logger.info(f"Admin disabled AI provider: {provider_name}")
    return {"provider": provider_name, "disabled": True}


@router.post("/ai/provider/{provider_name}/enable")
async def enable_provider(provider_name: str, request: Request):
    """Re-enable a previously disabled provider."""
    if not _check_auth(request):
        return JSONResponse({"error": "forbidden"}, status_code=403)

    from app.redis_client import set_provider_disabled
    await set_provider_disabled(provider_name, disabled=False)
    logger.info(f"Admin re-enabled AI provider: {provider_name}")
    return {"provider": provider_name, "disabled": False}
