-- Blink.MBTI Initial Database Schema
-- Version 1.0 · March 2026
-- Run against PostgreSQL 16+

-- ─── Custom Types ────────────────────────────────────────────────────────────

DO $$ BEGIN
    CREATE TYPE gender_type AS ENUM ('male', 'female', 'other');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    CREATE TYPE age_band_type AS ENUM ('under_18', '18_24', '25_32', '33_plus');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    CREATE TYPE rel_history_type AS ENUM ('zero', 'one_two', 'three_five', 'six_plus');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    CREATE TYPE current_status_type AS ENUM ('single', 'casual', 'relationship', 'complicated');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    CREATE TYPE emotion_type AS ENUM ('joy', 'anxiety', 'melancholy', 'numbness');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    CREATE TYPE attachment_type AS ENUM ('secure', 'anxious', 'avoidant', 'disorganised');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    CREATE TYPE report_status_type AS ENUM ('pending', 'generating', 'done', 'failed');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;


-- ─── Users Table ─────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS users (
    id              BIGINT PRIMARY KEY,                     -- Telegram user_id
    lang            VARCHAR(5) DEFAULT 'en',                -- Last used language
    referrer_id     BIGINT REFERENCES users(id) ON DELETE SET NULL,
    free_submits_used INT DEFAULT 0,                        -- Free submissions used (-1 = paid unlimited)
    created_at      TIMESTAMP NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_users_referrer ON users(referrer_id);


-- ─── Profiles Table ──────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS profiles (
    id              BIGSERIAL PRIMARY KEY,
    user_id         BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    blink_code      VARCHAR(16) UNIQUE NOT NULL,            -- BLINK-XXXXXX format
    gender          VARCHAR(10) NOT NULL,                   -- male/female/other
    birth_year      INT NOT NULL,
    zodiac          VARCHAR(20) NOT NULL,
    age_band        VARCHAR(10) NOT NULL,                   -- under_18/18_24/25_32/33_plus
    rel_history     VARCHAR(20) NOT NULL,                   -- zero/one_two/three_five/six_plus
    current_status  VARCHAR(20) NOT NULL,                   -- single/casual/relationship/complicated
    emotion         VARCHAR(20) NOT NULL,                   -- joy/anxiety/melancholy/numbness
    mbti            VARCHAR(4) NOT NULL,                    -- e.g. INFP
    attachment      VARCHAR(20) NOT NULL,                   -- secure/anxious/avoidant/disorganised
    lang            VARCHAR(5) NOT NULL DEFAULT 'en',
    quiz_answers    JSONB NOT NULL,                         -- [1,3,5,2,4,3,2,5,4,1]
    gpt_content     JSONB,                                  -- GPT-generated profile content
    created_at      TIMESTAMP NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_profiles_user_id ON profiles(user_id);
CREATE INDEX IF NOT EXISTS idx_profiles_blink_code ON profiles(blink_code);
CREATE INDEX IF NOT EXISTS idx_profiles_user_created ON profiles(user_id, created_at DESC);


-- ─── Compat Reports Table ────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS compat_reports (
    id                  BIGSERIAL PRIMARY KEY,
    code_a              VARCHAR(16) NOT NULL,               -- Initiator's BLINK code
    code_b              VARCHAR(16) NOT NULL,               -- Target's BLINK code
    initiated_by_user_id BIGINT NOT NULL REFERENCES users(id),
    lang                VARCHAR(5) NOT NULL DEFAULT 'en',
    charge_id           VARCHAR(255),                       -- Telegram payment charge_id
    amount_paid         INT DEFAULT 50,
    payment_method      VARCHAR(20) DEFAULT 'stars',        -- v2.0: other payment methods
    code_b_user_id      BIGINT,                             -- v2.0: for notifications
    is_shared           BOOLEAN DEFAULT FALSE,              -- v2.0: A shares report with B
    status              VARCHAR(20) NOT NULL DEFAULT 'pending',  -- pending/generating/done/failed
    report_json         JSONB,                              -- Full generated report
    retry_count         INT DEFAULT 0,
    created_at          TIMESTAMP NOT NULL DEFAULT NOW(),
    completed_at        TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_compat_initiated_by ON compat_reports(initiated_by_user_id);
CREATE INDEX IF NOT EXISTS idx_compat_code_a ON compat_reports(code_a);
CREATE INDEX IF NOT EXISTS idx_compat_code_b ON compat_reports(code_b);
CREATE INDEX IF NOT EXISTS idx_compat_status ON compat_reports(status);


-- ─── Personality Profiles Lookup Table ───────────────────────────────────────

CREATE TABLE IF NOT EXISTS personality_profiles (
    mbti            VARCHAR(4) NOT NULL,
    attachment      VARCHAR(20) NOT NULL,
    poetic_name     TEXT NOT NULL,
    soul_match_mbti VARCHAR(4) NOT NULL,
    soul_match_name TEXT NOT NULL,
    same_type_pct   FLOAT NOT NULL,
    PRIMARY KEY (mbti, attachment)
);


-- ─── Referrals Table ─────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS referrals (
    id          BIGSERIAL PRIMARY KEY,
    inviter_id  BIGINT NOT NULL REFERENCES users(id),
    invitee_id  BIGINT NOT NULL REFERENCES users(id),
    created_at  TIMESTAMP NOT NULL DEFAULT NOW(),
    UNIQUE (inviter_id, invitee_id)
);

CREATE INDEX IF NOT EXISTS idx_referrals_inviter ON referrals(inviter_id);
CREATE INDEX IF NOT EXISTS idx_referrals_invitee ON referrals(invitee_id);


-- ─── Seed 64 Personality Profiles ────────────────────────────────────────────

INSERT INTO personality_profiles (mbti, attachment, poetic_name, soul_match_mbti, soul_match_name, same_type_pct) VALUES
('INFP', 'secure',       'The Grounded Dreamer',     'ENFJ', 'The Radiant Guide',      0.032),
('INFP', 'anxious',      'The Aching Dreamer',       'ENFJ', 'The Gentle Flame',       0.028),
('INFP', 'avoidant',     'The Hidden Poet',          'ENTJ', 'The Steady Commander',   0.018),
('INFP', 'disorganised', 'The Torn Romantic',        'ENFJ', 'The Patient Lighthouse', 0.008),
('INFJ', 'secure',       'The Quiet Oracle',         'ENTP', 'The Bright Challenger',  0.024),
('INFJ', 'anxious',      'The Watchful Mystic',      'ENTP', 'The Restless Spark',     0.020),
('INFJ', 'avoidant',     'The Sealed Prophet',       'ENFP', 'The Warm Wildfire',      0.014),
('INFJ', 'disorganised', 'The Fractured Seer',       'ENFP', 'The Gentle Chaos',       0.009),
('INTJ', 'secure',       'The Quiet Architect',      'ENFP', 'The Sunlit Explorer',    0.026),
('INTJ', 'anxious',      'The Restless Strategist',  'ENFP', 'The Dancing Light',      0.016),
('INTJ', 'avoidant',     'The Iron Fortress',        'ENTP', 'The Bold Inventor',      0.012),
('INTJ', 'disorganised', 'The Cracked Monolith',     'ENFP', 'The Healing Wind',       0.008),
('INTP', 'secure',       'The Calm Theorist',        'ENTJ', 'The Bold Visionary',     0.030),
('INTP', 'anxious',      'The Overthinking Star',    'ENFJ', 'The Warm Anchor',        0.022),
('INTP', 'avoidant',     'The Distant Thinker',      'ENTJ', 'The Driven Force',       0.015),
('INTP', 'disorganised', 'The Scattered Genius',     'ENFJ', 'The Steady Warmth',      0.009),
('ENFP', 'secure',       'The Sunlit Explorer',      'INTJ', 'The Quiet Architect',    0.048),
('ENFP', 'anxious',      'The Burning Butterfly',    'INFJ', 'The Watchful Mystic',    0.038),
('ENFP', 'avoidant',     'The Fleeting Spark',       'INTJ', 'The Quiet Architect',    0.022),
('ENFP', 'disorganised', 'The Flickering Comet',     'INFJ', 'The Quiet Oracle',       0.012),
('ENFJ', 'secure',       'The Radiant Guide',        'INFP', 'The Grounded Dreamer',   0.038),
('ENFJ', 'anxious',      'The Gentle Flame',         'INFP', 'The Aching Dreamer',     0.030),
('ENFJ', 'avoidant',     'The Shielded Beacon',      'INFP', 'The Hidden Poet',        0.016),
('ENFJ', 'disorganised', 'The Torn Healer',          'INFP', 'The Grounded Dreamer',   0.010),
('ENTJ', 'secure',       'The Steady Commander',     'INFP', 'The Grounded Dreamer',   0.032),
('ENTJ', 'anxious',      'The Driven Storm',         'INTP', 'The Calm Theorist',      0.020),
('ENTJ', 'avoidant',     'The Lone General',         'INTP', 'The Calm Theorist',      0.014),
('ENTJ', 'disorganised', 'The Crumbling Tower',      'INFP', 'The Aching Dreamer',     0.008),
('ENTP', 'secure',       'The Bright Challenger',    'INFJ', 'The Quiet Oracle',       0.040),
('ENTP', 'anxious',      'The Restless Spark',       'INFJ', 'The Watchful Mystic',    0.028),
('ENTP', 'avoidant',     'The Detached Inventor',    'INTJ', 'The Iron Fortress',      0.018),
('ENTP', 'disorganised', 'The Wired Maverick',       'INFJ', 'The Quiet Oracle',       0.010),
('ISFP', 'secure',       'The Grounded Rose',        'ESFJ', 'The Warm Harbor',        0.044),
('ISFP', 'anxious',      'The Tender Wanderer',      'ENFJ', 'The Radiant Guide',      0.034),
('ISFP', 'avoidant',     'The Silent Painter',       'ESTJ', 'The Rooted Tower',       0.020),
('ISFP', 'disorganised', 'The Fading Watercolor',    'ENFJ', 'The Gentle Flame',       0.010),
('ISFJ', 'secure',       'The Devoted Keeper',       'ESTP', 'The Bold Adventurer',    0.046),
('ISFJ', 'anxious',      'The Worried Guardian',     'ESFP', 'The Living Sunlight',    0.036),
('ISFJ', 'avoidant',     'The Quiet Fortress',       'ESTP', 'The Bold Adventurer',    0.018),
('ISFJ', 'disorganised', 'The Cracked Shield',       'ESFP', 'The Living Sunlight',    0.009),
('ISTJ', 'secure',       'The Solid Ground',         'ESFP', 'The Living Sunlight',    0.042),
('ISTJ', 'anxious',      'The Vigilant Stone',       'ESFP', 'The Gentle Wildfire',    0.028),
('ISTJ', 'avoidant',     'The Sealed Vault',         'ENFP', 'The Sunlit Explorer',    0.016),
('ISTJ', 'disorganised', 'The Rigid Ruin',           'ESFP', 'The Living Sunlight',    0.008),
('ISTP', 'secure',       'The Still Blade',          'ESFJ', 'The Warm Harbor',        0.036),
('ISTP', 'anxious',      'The Wired Loner',          'ESFJ', 'The Warm Harbor',        0.024),
('ISTP', 'avoidant',     'The Ghost Mechanic',       'ESTJ', 'The Rooted Tower',       0.016),
('ISTP', 'disorganised', 'The Fraying Wire',         'ESFJ', 'The Warm Harbor',        0.008),
('ESFP', 'secure',       'The Living Sunlight',      'ISTJ', 'The Solid Ground',       0.048),
('ESFP', 'anxious',      'The Gentle Wildfire',      'ISFJ', 'The Devoted Keeper',     0.036),
('ESFP', 'avoidant',     'The Dancing Shadow',       'ISTJ', 'The Solid Ground',       0.020),
('ESFP', 'disorganised', 'The Shattered Confetti',   'ISFJ', 'The Devoted Keeper',     0.010),
('ESFJ', 'secure',       'The Warm Harbor',          'ISTP', 'The Still Blade',        0.046),
('ESFJ', 'anxious',      'The Hovering Sun',         'ISFP', 'The Grounded Rose',      0.034),
('ESFJ', 'avoidant',     'The Careful Giver',        'ISTP', 'The Still Blade',        0.018),
('ESFJ', 'disorganised', 'The Exhausted Light',      'ISFP', 'The Grounded Rose',      0.009),
('ESTJ', 'secure',       'The Rooted Tower',         'ISFP', 'The Grounded Rose',      0.040),
('ESTJ', 'anxious',      'The Tensed Anchor',        'ISFP', 'The Tender Wanderer',    0.026),
('ESTJ', 'avoidant',     'The Cold Pillar',          'INFP', 'The Grounded Dreamer',   0.014),
('ESTJ', 'disorganised', 'The Brittle Column',       'ISFP', 'The Grounded Rose',      0.008),
('ESTP', 'secure',       'The Bold Adventurer',      'ISFJ', 'The Devoted Keeper',     0.042),
('ESTP', 'anxious',      'The Charged Lightning',    'ISFJ', 'The Worried Guardian',   0.028),
('ESTP', 'avoidant',     'The Lone Wolf',            'ISFJ', 'The Devoted Keeper',     0.016),
('ESTP', 'disorganised', 'The Burning Fuse',         'INFJ', 'The Quiet Oracle',       0.008)
ON CONFLICT (mbti, attachment) DO UPDATE SET
    poetic_name = EXCLUDED.poetic_name,
    soul_match_mbti = EXCLUDED.soul_match_mbti,
    soul_match_name = EXCLUDED.soul_match_name,
    same_type_pct = EXCLUDED.same_type_pct;
