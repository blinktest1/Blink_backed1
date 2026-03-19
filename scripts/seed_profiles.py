"""
Seed the personality_profiles table with 64 rows.
Can be run standalone or as part of the migration process.

Usage:
    python scripts/seed_profiles.py

Requires DATABASE_URL environment variable.
"""

import asyncio
import os
import sys

import asyncpg


# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.mbti_data import PERSONALITY_PROFILES


async def seed():
    """Connect to database and insert/update all 64 personality profiles."""
    database_url = os.environ.get("DATABASE_URL", "postgresql://blink:blink@localhost:5432/blink")

    if database_url.startswith("postgres://"):
        database_url = database_url.replace("postgres://", "postgresql://", 1)

    print(f"Connecting to database...")
    conn = await asyncpg.connect(database_url)

    print(f"Seeding {len(PERSONALITY_PROFILES)} personality profiles...")

    count = 0
    for (mbti, attachment), data in PERSONALITY_PROFILES.items():
        await conn.execute(
            """INSERT INTO personality_profiles (mbti, attachment, poetic_name, soul_match_mbti, soul_match_name, same_type_pct)
               VALUES ($1, $2, $3, $4, $5, $6)
               ON CONFLICT (mbti, attachment) DO UPDATE SET
                   poetic_name = EXCLUDED.poetic_name,
                   soul_match_mbti = EXCLUDED.soul_match_mbti,
                   soul_match_name = EXCLUDED.soul_match_name,
                   same_type_pct = EXCLUDED.same_type_pct""",
            mbti, attachment,
            data["poetic_name"], data["soul_match_mbti"],
            data["soul_match_name"], data["same_type_pct"],
        )
        count += 1

    await conn.close()
    print(f"Done! Seeded {count} personality profiles.")


if __name__ == "__main__":
    asyncio.run(seed())
