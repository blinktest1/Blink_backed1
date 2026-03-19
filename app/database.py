"""
Async PostgreSQL connection pool using asyncpg.
Provides acquire/release helpers and a pool lifecycle manager.
"""

import asyncio
import logging
import ssl
from typing import Optional

import asyncpg

from app.config import settings

logger = logging.getLogger("blink.database")

_pool: Optional[asyncpg.Pool] = None


async def init_db() -> asyncpg.Pool:
    """Create and return the asyncpg connection pool."""
    global _pool
    dsn = settings.DATABASE_URL
    # asyncpg expects postgresql:// not postgres://
    if dsn.startswith("postgres://"):
        dsn = dsn.replace("postgres://", "postgresql://", 1)
    # Log connection target (hide password)
    safe_dsn = dsn.split("@")[-1] if "@" in dsn else "unknown"
    logger.info(f"PostgreSQL target: {safe_dsn}")

    # Railway Postgres may need SSL
    ssl_ctx = ssl.create_default_context()
    ssl_ctx.check_hostname = False
    ssl_ctx.verify_mode = ssl.CERT_NONE

    # Retry connection up to 5 times (DB may still be starting)
    for attempt in range(5):
        try:
            logger.info(f"Connecting to PostgreSQL (attempt {attempt + 1}/5)...")
            _pool = await asyncpg.create_pool(
                dsn=dsn,
                min_size=5,
                max_size=50,
                command_timeout=30,
                ssl=ssl_ctx,
            )
            logger.info("PostgreSQL pool created (min=5, max=50)")
            return _pool
        except (ConnectionRefusedError, OSError, asyncpg.PostgresError) as e:
            logger.warning(f"PostgreSQL connection attempt {attempt + 1} failed: {e}")
            if attempt < 4:
                await asyncio.sleep(3)
            else:
                raise


async def close_db() -> None:
    """Gracefully close the connection pool."""
    global _pool
    if _pool:
        await _pool.close()
        _pool = None
        logger.info("PostgreSQL pool closed")


def get_pool() -> asyncpg.Pool:
    """Return the current connection pool. Raises if not initialised."""
    if _pool is None:
        raise RuntimeError("Database pool not initialised — call init_db() first")
    return _pool
