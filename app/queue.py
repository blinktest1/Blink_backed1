"""
Simple async queue for profile generation.
Uses Redis to track job status, asyncio for background processing.
"""

import asyncio
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

from app.config import settings
from app.redis_client import get_redis

logger = logging.getLogger("blink.queue")

# Job status constants
STATUS_PENDING = "pending"
STATUS_PROCESSING = "processing"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"

# TTL for job data in Redis (1 hour)
JOB_TTL = 3600


async def create_profile_job(user_id: int, job_data: dict) -> str:
    """Create a new profile generation job. Returns job_id (UUID)."""
    redis = get_redis()
    job_id = str(uuid.uuid4())

    job = {
        "id": job_id,
        "user_id": user_id,
        "status": STATUS_PENDING,
        "data": job_data,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "result": None,
        "error": None,
    }

    await redis.setex(f"job:{job_id}", JOB_TTL, json.dumps(job))
    await redis.setex(f"user_job:{user_id}", JOB_TTL, job_id)

    logger.info(f"Created profile job {job_id} for user {user_id}")
    return job_id


async def get_job_status(job_id: str) -> Optional[dict]:
    """Get job status and result."""
    redis = get_redis()
    data = await redis.get(f"job:{job_id}")
    if not data:
        return None
    return json.loads(data)


async def update_job_status(job_id: str, status: str, result: dict = None, error: str = None):
    """Update job status in Redis."""
    redis = get_redis()
    data = await redis.get(f"job:{job_id}")
    if not data:
        return

    job = json.loads(data)
    job["status"] = status
    job["updated_at"] = datetime.now(timezone.utc).isoformat()

    if result is not None:
        job["result"] = result
    if error is not None:
        job["error"] = error

    await redis.setex(f"job:{job_id}", JOB_TTL, json.dumps(job))


async def process_profile_job(job_id: str, pool):
    """Process a profile generation job in the background.

    Uses the shared profile_engine pipeline — single source of truth.
    """
    from app.profile_engine import run_profile_pipeline

    try:
        job = await get_job_status(job_id)
        if not job:
            logger.error(f"Job {job_id} not found")
            return

        await update_job_status(job_id, STATUS_PROCESSING)

        data = job["data"]
        user_id = job["user_id"]

        result = await run_profile_pipeline(
            user_id,
            pool,
            quiz_answers=data["quiz_answers"],
            gender=data["gender"],
            birth_year=data["birth_year"],
            zodiac=data["zodiac"],
            rel_history=data["rel_history"],
            current_status=data["current_status"],
            emotion=data["emotion"],
            lang=data["lang"],
            is_paid_user=data.get("is_paid_user", False),
        )

        await update_job_status(job_id, STATUS_COMPLETED, result=result)
        logger.info(f"[Job {job_id}] Completed successfully")

    except Exception as e:
        logger.error(f"[Job {job_id}] Failed: {e}", exc_info=True)
        await update_job_status(job_id, STATUS_FAILED, error=str(e))
