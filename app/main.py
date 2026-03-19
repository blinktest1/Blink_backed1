"""
Blink.MBTI FastAPI application entry point.
Handles app lifecycle, CORS, middleware, and route registration.
"""

import asyncio
import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.auth import TelegramAuthMiddleware
from app.config import settings
from app.database import close_db, get_pool, init_db
from app.redis_client import close_redis, init_redis, warm_personality_profiles
from app.routes import compat, user, webhook

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("blink.main")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan manager.

    Startup:
      1. Connect to PostgreSQL
      2. Connect to Redis
      3. Warm personality_profiles cache (64 rows from PG → Redis)
      4. Ready to accept requests

    Shutdown:
      1. Close Redis
      2. Close PostgreSQL
    """
    logger.info("=== Blink.MBTI Starting ===")
    logger.info(f"Environment: {settings.ENV}")

    # 1. PostgreSQL
    pool = await init_db()
    logger.info("PostgreSQL connected")

    # 2. Run database migrations (auto-create tables on first boot)
    try:
        import pathlib
        migration_file = pathlib.Path(__file__).parent.parent / "migrations" / "001_initial.sql"
        if migration_file.exists():
            sql = migration_file.read_text()
            # asyncpg requires executing multiple statements inside a transaction block
            async with pool.acquire() as conn:
                async with conn.transaction():
                    await conn.execute(sql)
            logger.info("Database migration 001_initial.sql applied successfully")
        else:
            logger.warning(f"Migration file not found: {migration_file}")
    except Exception as e:
        # Tables may already exist — this is fine on subsequent boots
        logger.warning(f"Migration note (may be normal): {e}")

    # 2b. Schema fixes + performance indexes (idempotent)
    try:
        async with pool.acquire() as conn:
            # charge_id was VARCHAR(64) but Telegram sends 120+ char charge IDs
            await conn.execute("ALTER TABLE compat_reports ALTER COLUMN charge_id TYPE VARCHAR(255)")
            # Performance indexes for high-traffic queries
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_profiles_mbti ON profiles(mbti)")
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_compat_codes ON compat_reports(code_a, code_b)")
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_profiles_user_latest ON profiles(user_id, id DESC)")
            # Referral reward: free compat credits
            await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS free_compat_credits INT NOT NULL DEFAULT 0")
            await conn.execute("ALTER TABLE referrals ADD COLUMN IF NOT EXISTS reward_granted BOOLEAN NOT NULL DEFAULT FALSE")
            logger.info("Schema fixes and indexes applied")
    except Exception as e:
        logger.debug(f"Schema fix note (may be normal): {e}")

    # 3. Redis
    await init_redis()
    logger.info("Redis connected")

    # 4. Warm personality profiles cache
    try:
        count = await warm_personality_profiles(pool)
        logger.info(f"Personality profiles warmed: {count}/64 rows")
    except Exception as e:
        logger.error(f"Failed to warm personality profiles (will use PG fallback): {e}")

    # 5. Auto-retry stuck compat reports (recent, under retry limit)
    try:
        stuck_reports = await pool.fetch(
            """SELECT id FROM compat_reports
               WHERE status IN ('pending', 'generating')
                 AND created_at > NOW() - INTERVAL '1 hour'
                 AND retry_count < 3"""
        )
        if stuck_reports:
            from app.routes.compat import _run_compat_generation
            for row in stuck_reports:
                logger.info(f"Auto-retrying stuck compat report {row['id']}")
                asyncio.create_task(_run_compat_generation(row['id'], pool))
            logger.info(f"Triggered {len(stuck_reports)} stuck compat report(s)")
        # Mark old stuck reports as failed so they don't retry forever
        await pool.execute(
            """UPDATE compat_reports SET status='failed', completed_at=NOW()
               WHERE status IN ('pending', 'generating')
                 AND (created_at <= NOW() - INTERVAL '1 hour' OR retry_count >= 3)"""
        )
    except Exception as e:
        logger.warning(f"Stuck report retry note: {e}")

    logger.info("=== Blink.MBTI Ready ===")

    yield

    # Shutdown
    logger.info("=== Blink.MBTI Shutting Down ===")
    await close_redis()
    await close_db()
    logger.info("=== Blink.MBTI Stopped ===")


# Create FastAPI app
app = FastAPI(
    title="Blink.MBTI API",
    description="MBTI + Attachment Style emotional profile & compatibility engine",
    version="1.0.0",
    lifespan=lifespan,
)

# Log validation errors (422) with details for debugging
@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    logger.error(f"Validation error on {request.method} {request.url.path}: {exc.errors()}")
    try:
        body = await request.body()
        logger.error(f"Request body: {body[:500]}")
    except Exception:
        pass
    return JSONResponse(status_code=422, content={"detail": exc.errors()})

# CORS — allow Mini App origin
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://blink-frontend-production.up.railway.app",
        "http://localhost:5173",  # Vite dev server
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Telegram auth middleware
app.add_middleware(TelegramAuthMiddleware)

# Register routes
app.include_router(user.router)
app.include_router(compat.router)
app.include_router(webhook.router)

# Admin routes (separated from main app for clarity)
from app.routes import admin
app.include_router(admin.router)


@app.get("/health/version")
async def health_version():
    """Returns current deploy version for debugging."""
    import subprocess
    try:
        ver = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], text=True).strip()
    except Exception:
        ver = "unknown"
    return {"version": ver, "features": ["v5_dims", "love_persona", "peak_duration", "no_quiz"]}


@app.get("/health")
async def health_check():
    """Health check endpoint. Verifies DB and Redis connectivity.

    Returns 200 if both are reachable, 503 otherwise.
    """
    status = {"api": "ok", "database": "unknown", "redis": "unknown"}

    try:
        pool = get_pool()
        await pool.fetchval("SELECT 1")
        status["database"] = "ok"
    except Exception as e:
        status["database"] = f"error: {e}"
        logger.error(f"Health check DB failed: {e}")

    try:
        from app.redis_client import get_redis
        r = get_redis()
        await r.ping()
        status["redis"] = "ok"
    except Exception as e:
        status["redis"] = f"error: {e}"
        logger.error(f"Health check Redis failed: {e}")

    all_ok = status["database"] == "ok" and status["redis"] == "ok"

    if all_ok:
        return status
    else:
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=503, content=status)


@app.get("/health/detailed")
async def health_detailed():
    """Detailed health check with metrics for monitoring.
    
    Returns connection pool stats, Redis memory, and queue status.
    """
    status = {
        "api": "ok",
        "database": {"status": "unknown"},
        "redis": {"status": "unknown"},
        "metrics": {},
    }
    
    # Database pool stats
    try:
        pool = get_pool()
        await pool.fetchval("SELECT 1")
        status["database"] = {
            "status": "ok",
            "pool_size": pool.get_size(),
            "pool_free": pool.get_idle_size(),
            "pool_used": pool.get_size() - pool.get_idle_size(),
            "pool_max": pool.get_max_size(),
        }
        
        # Quick stats
        user_count = await pool.fetchval("SELECT COUNT(*) FROM users")
        profile_count = await pool.fetchval("SELECT COUNT(*) FROM profiles")
        status["metrics"]["users"] = user_count
        status["metrics"]["profiles"] = profile_count
    except Exception as e:
        status["database"] = {"status": f"error: {e}"}
    
    # Redis stats
    try:
        from app.redis_client import get_redis
        r = get_redis()
        await r.ping()
        info = await r.info("memory")
        status["redis"] = {
            "status": "ok",
            "used_memory_human": info.get("used_memory_human", "unknown"),
            "used_memory_peak_human": info.get("used_memory_peak_human", "unknown"),
        }
    except Exception as e:
        status["redis"] = {"status": f"error: {e}"}
    
    return status
