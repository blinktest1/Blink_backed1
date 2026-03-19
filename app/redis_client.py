"""
Redis connection and helper utilities.
Handles connection lifecycle, personality_profiles warm cache,
and convenience wrappers for common patterns.
"""

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any, Optional

import redis.asyncio as aioredis

from app.config import settings

logger = logging.getLogger("blink.redis")

_redis: Optional[aioredis.Redis] = None


async def init_redis() -> aioredis.Redis:
    """Create and return the async Redis client with retry."""
    global _redis
    for attempt in range(5):
        try:
            logger.info(f"Connecting to Redis (attempt {attempt + 1}/5)...")
            _redis = aioredis.from_url(
                settings.REDIS_URL,
                encoding="utf-8",
                decode_responses=True,
            )
            await _redis.ping()
            logger.info("Redis connected")
            return _redis
        except (ConnectionError, OSError, Exception) as e:
            logger.warning(f"Redis connection attempt {attempt + 1} failed: {e}")
            if attempt < 4:
                await asyncio.sleep(3)
            else:
                raise


async def close_redis() -> None:
    """Gracefully close the Redis connection."""
    global _redis
    if _redis:
        await _redis.close()
        _redis = None
        logger.info("Redis connection closed")


def get_redis() -> aioredis.Redis:
    """Return the current Redis client. Raises if not initialised."""
    if _redis is None:
        raise RuntimeError("Redis not initialised — call init_redis() first")
    return _redis


# ─── Cache Helpers ────────────────────────────────────────────────────────────


async def warm_personality_profiles(pool) -> int:
    """Load all 64 personality_profiles rows from PG into Redis.
    Returns number of rows cached."""
    r = get_redis()
    rows = await pool.fetch("SELECT * FROM personality_profiles")
    count = 0
    for row in rows:
        key = f"pp:{row['mbti']}:{row['attachment']}"
        data = {
            "poetic_name": row["poetic_name"],
            "soul_match_mbti": row["soul_match_mbti"],
            "soul_match_name": row["soul_match_name"],
            "same_type_pct": float(row["same_type_pct"]),
        }
        await r.set(key, json.dumps(data), ex=86400)  # 24h TTL
        count += 1
    logger.info(f"Warmed {count} personality_profiles into Redis")
    return count


async def get_personality_profile(mbti: str, attachment: str, pool=None) -> Optional[dict]:
    """Retrieve a personality profile from Redis with PG fallback.
    Implements Cache-Aside pattern as specified in tech spec §7.1."""
    r = get_redis()
    key = f"pp:{mbti}:{attachment}"
    try:
        cached = await r.get(key)
        if cached:
            return json.loads(cached)
    except Exception as e:
        logger.warning(f"Redis read failed for {key}: {e}")

    # Fallback to PostgreSQL
    if pool is None:
        from app.database import get_pool
        pool = get_pool()

    row = await pool.fetchrow(
        "SELECT * FROM personality_profiles WHERE mbti=$1 AND attachment=$2",
        mbti, attachment,
    )
    if row:
        data = {
            "poetic_name": row["poetic_name"],
            "soul_match_mbti": row["soul_match_mbti"],
            "soul_match_name": row["soul_match_name"],
            "same_type_pct": float(row["same_type_pct"]),
        }
        try:
            await r.set(key, json.dumps(data), ex=86400)
        except Exception as e:
            logger.warning(f"Redis write failed for {key}: {e}")
        return data
    return None


async def cache_user_profile(user_id: int, profile_data: dict) -> None:
    """Cache a user's latest profile in Redis (1h TTL)."""
    r = get_redis()
    key = f"profile:{user_id}"
    try:
        await r.set(key, json.dumps(profile_data, default=str), ex=3600)
    except Exception as e:
        logger.warning(f"Failed to cache profile for {user_id}: {e}")


async def get_cached_profile(user_id: int) -> Optional[dict]:
    """Get a user's cached profile from Redis."""
    r = get_redis()
    key = f"profile:{user_id}"
    try:
        cached = await r.get(key)
        if cached:
            return json.loads(cached)
    except Exception as e:
        logger.warning(f"Failed to read cached profile for {user_id}: {e}")
    return None


async def invalidate_user_profile(user_id: int) -> None:
    """Invalidate a user's cached profile (after retest/regen)."""
    r = get_redis()
    try:
        await r.delete(f"profile:{user_id}")
    except Exception:
        pass


async def check_submit_lock(user_id: int) -> bool:
    """Check if a submit lock exists for this user (30s dedup).
    Returns True if locked (should block), False if clear."""
    r = get_redis()
    key = f"submit_lock:{user_id}"
    try:
        return await r.exists(key) > 0
    except Exception:
        return False


async def set_submit_lock(user_id: int) -> None:
    """Set a 30-second submit lock for dedup."""
    r = get_redis()
    key = f"submit_lock:{user_id}"
    try:
        await r.set(key, "1", ex=30)
    except Exception as e:
        logger.warning(f"Failed to set submit lock: {e}")


async def clear_submit_lock(user_id: int) -> None:
    """Clear submit lock so a paid retest can proceed immediately."""
    r = get_redis()
    try:
        await r.delete(f"submit_lock:{user_id}")
    except Exception:
        pass


async def check_daily_submit_limit(user_id: int) -> bool:
    """Check if user has exceeded 5 daily submissions.
    Returns True if over limit, False if ok."""
    r = get_redis()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    key = f"submit_daily:{user_id}:{today}"
    try:
        count = await r.get(key)
        if count and int(count) >= 5:
            return True
    except Exception:
        pass
    return False


async def increment_daily_submit(user_id: int) -> None:
    """Increment the daily submit counter. Sets TTL to end of day."""
    r = get_redis()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    key = f"submit_daily:{user_id}:{today}"
    try:
        pipe = r.pipeline()
        pipe.incr(key)
        pipe.expire(key, 86400)  # 24h TTL (simplified)
        await pipe.execute()
    except Exception as e:
        logger.warning(f"Failed to increment daily submit: {e}")


async def check_gpt_daily_limit(provider_name: str = "global") -> bool:
    """Check if AI daily generation count exceeds limit for a specific provider.

    Per-provider limits allow different thresholds for each AI service.
    Falls back to global limit check for backwards compatibility.
    Returns True if over limit (should skip this provider).
    """
    r = get_redis()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    # Per-provider limits (configurable)
    LIMITS = {
        "OpenClaw/GPT": 15000,
        "PackyAPI/Gemini": 10000,
        "OpenRouter": 8000,
        "global": 30000,  # total across all providers
    }
    limit = LIMITS.get(provider_name, 15000)
    key = f"ai_daily:{provider_name}:{today}"

    try:
        count = await r.get(key)
        if count and int(count) >= limit:
            return True
    except Exception:
        pass
    return False


async def increment_gpt_daily_count(provider_name: str = "global") -> None:
    """Increment AI daily generation counter for a specific provider."""
    r = get_redis()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    key = f"ai_daily:{provider_name}:{today}"
    try:
        pipe = r.pipeline()
        pipe.incr(key)
        pipe.expire(key, 86400)
        await pipe.execute()
    except Exception as e:
        logger.warning(f"Failed to increment AI daily count for {provider_name}: {e}")


# ─── Provider Health Tracking ─────────────────────────────────────────────────

async def record_provider_success(provider_name: str) -> None:
    """Record a successful AI call. Resets consecutive failure counter."""
    r = get_redis()
    try:
        pipe = r.pipeline()
        pipe.set(f"ai_health:{provider_name}:consecutive_fails", 0, ex=3600)
        pipe.incr(f"ai_health:{provider_name}:success_count")
        pipe.expire(f"ai_health:{provider_name}:success_count", 3600)
        await pipe.execute()
    except Exception:
        pass


async def record_provider_failure(provider_name: str) -> None:
    """Record a failed AI call. Increments consecutive failure counter."""
    r = get_redis()
    try:
        pipe = r.pipeline()
        pipe.incr(f"ai_health:{provider_name}:consecutive_fails")
        pipe.expire(f"ai_health:{provider_name}:consecutive_fails", 3600)
        pipe.incr(f"ai_health:{provider_name}:fail_count")
        pipe.expire(f"ai_health:{provider_name}:fail_count", 3600)
        await pipe.execute()
    except Exception:
        pass


async def get_provider_health(provider_name: str) -> dict:
    """Get health stats for a provider."""
    r = get_redis()
    try:
        pipe = r.pipeline()
        pipe.get(f"ai_health:{provider_name}:consecutive_fails")
        pipe.get(f"ai_health:{provider_name}:success_count")
        pipe.get(f"ai_health:{provider_name}:fail_count")
        results = await pipe.execute()
        return {
            "consecutive_fails": int(results[0] or 0),
            "success_1h": int(results[1] or 0),
            "fail_1h": int(results[2] or 0),
        }
    except Exception:
        return {"consecutive_fails": 0, "success_1h": 0, "fail_1h": 0}


async def is_provider_healthy(provider_name: str) -> bool:
    """Check if a provider should be tried.

    Skip a provider if it has 5+ consecutive failures in the last hour.
    This prevents wasting time on a provider that's clearly down.
    """
    health = await get_provider_health(provider_name)
    return health["consecutive_fails"] < 5


async def set_provider_disabled(provider_name: str, disabled: bool = True) -> None:
    """Manually disable/enable a provider via admin API."""
    r = get_redis()
    key = f"ai_provider_disabled:{provider_name}"
    try:
        if disabled:
            await r.set(key, "1", ex=86400)  # disabled for 24h max
        else:
            await r.delete(key)
    except Exception:
        pass


async def is_provider_disabled(provider_name: str) -> bool:
    """Check if a provider has been manually disabled via admin API."""
    r = get_redis()
    try:
        val = await r.get(f"ai_provider_disabled:{provider_name}")
        return val == "1"
    except Exception:
        return False


async def add_retest_credit(user_id: int, amount: int = 1) -> None:
    """Add paid retest credits for a user (1 credit = 1 profile generation).
    Credits expire after 7 days."""
    r = get_redis()
    key = f"retest_credit:{user_id}"
    try:
        pipe = r.pipeline()
        pipe.incrby(key, amount)
        pipe.expire(key, 7 * 86400)  # 7-day TTL
        await pipe.execute()
    except Exception as e:
        logger.warning(f"Failed to add retest credit for {user_id}: {e}")


_CONSUME_CREDIT_LUA = """
local key = KEYS[1]
local v = tonumber(redis.call('GET', key) or '0')
if v and v > 0 then
    redis.call('DECRBY', key, 1)
    return 1
end
return 0
"""

async def consume_retest_credit(user_id: int) -> bool:
    """Atomically consume one paid retest credit if available.
    Uses a Lua script to avoid TOCTOU race conditions."""
    r = get_redis()
    key = f"retest_credit:{user_id}"
    try:
        result = await r.eval(_CONSUME_CREDIT_LUA, 1, key)
        return bool(result)
    except Exception as e:
        logger.warning(f"Failed to consume retest credit for {user_id}: {e}")
        return False
