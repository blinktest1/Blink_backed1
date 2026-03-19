"""
MBTI + Attachment Style computation, radar values, and compatibility dimensions.
v4: Weighted accumulation model — every question contributes to multiple dimensions.

All functions are pure — no I/O, no side effects.
"""


# ─── Weighted Signal Matrix ──────────────────────────────────────────────────
# Each question maps to multiple MBTI dimensions and attachment signals.
# Positive weight = high answer pushes toward first letter (I, N, F, J)
# Negative weight = high answer pushes toward second letter (E, S, T, P)
#
# v5 Questions (13 non-overlapping emotional dimensions):
# Q1:  "I reply 'haha' to things that actually hurt me." — emotional masking
# Q2:  "After texting someone until 3am, I'm already imagining us together." — intimacy speed
# Q3:  "Even when everything's perfect, I'm already picturing how it falls apart." — catastrophizing
# Q4:  "After a breakup I go through our old chats line by line, looking for the exact message where things started to shift." — post-breakup rumination
# Q5:  "After an argument, I'll send a long text at 2am even if I know they're asleep." — conflict processing
# Q6:  "I'm always the one giving more in a relationship, but I never say it." — giving pattern
# Q7:  "I've rehearsed confessing my feelings a thousand times in my head, but when the moment comes, I can't say a word." — vulnerability exposure
# Q8:  "I can tell when someone's half-assing their replies to me, but I pretend I don't notice and keep texting." — dismissal perception + self-worth
# Q9:  "I've listened to a sad song on repeat not because I was sad, but because I wanted to feel something." — emotional depth
# Q10: "Sometimes I think that once they really get to know me, they won't like me anymore." — core fear / self-worth
# Q11: "I've caught myself unconsciously repeating the way my parents treated each other in my own relationships." — family-of-origin pattern
# Q12: "When emotions hit, my body reacts before my brain does — tight chest, knotted stomach, sweaty palms." — somatic signal
# Q13: "The closer someone gets to really knowing me, the more I want to pull back." — avoidant / intimacy fear

# Weights: [I/E, N/S, F/T, J/P]
# Positive = I, N, F, J direction; Negative = E, S, T, P direction
MBTI_WEIGHTS = [
    # Q1: reply "haha" to pain — I(internalize), T(suppress emotional output)
    [0.7,  0.0, -0.8,  0.0],
    # Q2: 3am texting → imagining together — E(fast bonding), F(emotion), P(spontaneous)
    [-0.8, 0.3,  0.6, -0.5],
    # Q3: picturing how it falls apart — N(future projection, strongest N signal), I(internal)
    [0.3,  1.0,  0.2,  0.0],
    # Q4: re-read old chats after breakup — N(pattern-seeking), I(private), F(emotional), J(systematic)
    [0.4,  0.8,  0.5,  0.4],
    # Q5: 2am long text after fight — F(emotion-driven), P(impulsive)
    [0.0,  0.0,  0.9, -0.5],
    # Q6: always give more, never say — I(suppress), F(emotional labor), J(duty)
    [0.5,  0.0,  0.7,  0.3],
    # Q7: rehearse confession, can't say — I(internal world), N(imagination), F(emotional weight)
    [0.8,  0.6,  0.5,  0.0],
    # Q8: sense dismissal, keep texting — F(emotional radar), N(reading signals), slight P
    [0.0,  0.7,  0.6, -0.2],
    # Q9: sad song on repeat to feel — F(emotional seeking), N(abstract/inner)
    [0.2,  0.7,  0.9,  0.0],
    # Q10: they won't like real me — I(self-doubt internal), N(projecting), F(core wound)
    [0.6,  0.5,  0.7,  0.0],
    # Q11: repeat parents' pattern — N(self-awareness of patterns), F(relational), I(introspective)
    [0.4,  0.9,  0.4,  0.0],
    # Q12: body reacts first — S(somatic/concrete), F(emotional intensity)
    [0.0, -0.6,  0.8,  0.0],
    # Q13: pull back when close — I(withdraw inward), T(emotional shutdown)
    [0.6,  0.0, -0.3,  0.0],
]

# Attachment weights: [anxious, avoidant, secure]
ATTACHMENT_WEIGHTS = [
    # Q1: hide pain behind "haha" — avoidant(suppress)
    [0.0, 0.7, 0.0],
    # Q2: 3am texting → already imagining us — anxious(rush) or secure(open)
    [0.5, 0.0, 0.4],
    # Q3: catastrophize — anxious core
    [0.9, 0.0, 0.0],
    # Q4: re-read old chats obsessively — anxious(rumination)
    [0.8, 0.0, 0.0],
    # Q5: 2am text after fight — anxious(can't tolerate silence) + secure(repair)
    [0.5, 0.0, 0.4],
    # Q6: always give more silently — anxious(over-giving) + secure(generosity)
    [0.5, 0.0, 0.3],
    # Q7: rehearse but can't say — avoidant(fear of exposure) + anxious(fear of rejection)
    [0.4, 0.5, 0.0],
    # Q8: sense dismissal, keep going — anxious(clinging despite signals)
    [0.8, 0.0, 0.0],
    # Q9: sad song to feel — slight anxious(emotional seeking)
    [0.3, 0.0, 0.2],
    # Q10: they won't like real me — anxious(core wound) + avoidant(preemptive shame)
    [0.7, 0.3, 0.0],
    # Q11: repeat parents' pattern — secure(high = self-aware), anxious(unconscious repetition)
    [0.3, 0.2, 0.5],
    # Q12: body reacts first — anxious(somatic anxiety), avoidant(dissociation if low)
    [0.6, 0.0, 0.0],
    # Q13: pull back when close — avoidant ultimate
    [0.0, 0.9, 0.0],
]

# Radar weights: [crush_speed, emotional_walls, intimacy_craving, bounce_back, sixth_sense]
# v5 Dimensions — "恋爱人格五维":
#   crush_speed:     上头速度 — how fast you catch feelings
#   emotional_walls: 情感防线 — how thick your emotional armor is
#   intimacy_craving:亲密渴望 — how much you crave closeness
#   bounce_back:     自愈能力 — how fast you recover from heartbreak
#   sixth_sense:     第六感  — how well you read people/situations
RADAR_WEIGHTS = [
    # Q1: hide pain — emotional_walls(suppress), negative bounce_back
    [0.0, 0.7, 0.0, -0.3, 0.0],
    # Q2: 3am → imagining us — crush_speed(max), negative emotional_walls
    [0.9, -0.5, 0.4, 0.0, 0.0],
    # Q3: catastrophize — sixth_sense(pattern detection), negative bounce_back
    [0.0, 0.0, 0.0, -0.5, 0.7],
    # Q4: re-read old chats — intimacy_craving(can't let go), sixth_sense(analyzing), negative bounce_back
    [0.0, 0.0, 0.5, -0.6, 0.6],
    # Q5: 2am text after fight — intimacy_craving(can't let go), crush_speed
    [0.3, 0.0, 0.7, 0.0, 0.0],
    # Q6: always give more — intimacy_craving(deep investment), slight emotional_walls(never say it)
    [0.0, 0.3, 0.7, 0.0, 0.0],
    # Q7: rehearse but can't say — emotional_walls(fear), intimacy_craving(desire)
    [0.0, 0.6, 0.5, 0.0, 0.0],
    # Q8: sense dismissal, keep going — sixth_sense(high read), negative bounce_back, crush_speed
    [0.3, 0.0, 0.3, -0.4, 0.8],
    # Q9: sad song to feel — crush_speed(emotional seeking), intimacy_craving
    [0.6, 0.0, 0.5, 0.0, 0.0],
    # Q10: they won't like real me — emotional_walls(protective), negative bounce_back
    [0.0, 0.6, 0.2, -0.5, 0.0],
    # Q11: repeat parents — sixth_sense(self-awareness), bounce_back(if aware = growth)
    [0.0, 0.0, 0.0, 0.4, 0.7],
    # Q12: body reacts first — crush_speed(intensity), emotional_walls(overwhelm), sixth_sense(body reads)
    [0.4, 0.3, 0.0, -0.2, 0.5],
    # Q13: pull back when close — emotional_walls(ultimate), negative intimacy_craving
    [0.0, 0.9, -0.6, -0.3, 0.0],
]


def compute_mbti_attachment(answers: list[int]) -> tuple[str, str]:
    """Compute MBTI type and attachment style from quiz answers using weighted accumulation.

    Each question contributes weighted signals to all 4 MBTI dimensions and 3 attachment styles.
    Final type is determined by accumulated weights, not simple thresholds.

    Args:
        answers: 13 ints (1-5). Backwards compatible with 10 answers (pads with 3).

    Returns:
        Tuple of (mbti: str, attachment: str)
    """
    q = list(answers) + [3] * max(0, 13 - len(answers))

    # Normalize answers to -1..+1 range (3 = neutral/zero)
    norm = [(a - 3) / 2.0 for a in q]

    # ── MBTI: Weighted accumulation ──────────────────
    ie_score = sum(norm[i] * MBTI_WEIGHTS[i][0] for i in range(13))
    ns_score = sum(norm[i] * MBTI_WEIGHTS[i][1] for i in range(13))
    ft_score = sum(norm[i] * MBTI_WEIGHTS[i][2] for i in range(13))
    jp_score = sum(norm[i] * MBTI_WEIGHTS[i][3] for i in range(13))

    mbti = ('I' if ie_score > 0 else 'E')
    mbti += ('N' if ns_score > 0 else 'S')
    mbti += ('F' if ft_score > 0 else 'T')
    mbti += ('J' if jp_score > 0 else 'P')

    # ── Attachment: Weighted accumulation ─────────────
    anx_score = sum(norm[i] * ATTACHMENT_WEIGHTS[i][0] for i in range(13) if norm[i] > 0)
    avo_score = sum(norm[i] * ATTACHMENT_WEIGHTS[i][1] for i in range(13) if norm[i] > 0)
    sec_score = sum(norm[i] * ATTACHMENT_WEIGHTS[i][2] for i in range(13) if norm[i] > 0)

    # Also count negative contributions (low score on avoidant Q = secure signal)
    for i in range(13):
        if norm[i] < 0:
            # Low on anxious question = secure/avoidant signal
            if ATTACHMENT_WEIGHTS[i][0] > 0.5:
                sec_score += abs(norm[i]) * 0.3
            # Low on avoidant question = secure signal
            if ATTACHMENT_WEIGHTS[i][1] > 0.5:
                sec_score += abs(norm[i]) * 0.3

    total = anx_score + avo_score + sec_score
    if total > 0:
        anx_n = anx_score / total
        avo_n = avo_score / total
        sec_n = sec_score / total
    else:
        anx_n = avo_n = sec_n = 0.33

    if anx_n > 0.35 and avo_n > 0.30:
        attachment = 'disorganised'
    elif sec_n >= anx_n and sec_n >= avo_n:
        attachment = 'secure'
    elif anx_n > avo_n:
        attachment = 'anxious'
    else:
        attachment = 'avoidant'

    return mbti, attachment


def compute_radar(answers: list[int]) -> dict[str, float]:
    """Compute 5-dimensional radar values using weighted accumulation.

    v5 dimensions: crush_speed, emotional_walls, intimacy_craving, bounce_back, sixth_sense

    Args:
        answers: 13 ints (1-5). Backwards compatible with 10.

    Returns:
        Dict with new dimension keys, each 0.0-1.0.
        Also includes legacy keys (depth/guard/heat/heal/read_score) for backwards compat.
    """
    q = list(answers) + [3] * max(0, 13 - len(answers))
    norm = [(a - 3) / 2.0 for a in q]
    clamp = lambda v: max(0.0, min(1.0, round(v, 3)))

    import math

    new_keys = ['crush_speed', 'emotional_walls', 'intimacy_craving', 'bounce_back', 'sixth_sense']
    dims = {}
    for d, key in enumerate(new_keys):
        raw = sum(norm[i] * RADAR_WEIGHTS[i][d] for i in range(13))
        # Aggressive spread: sigmoid curve pushes values toward extremes
        # raw typically ranges -3 to +3; we want output 0.08-0.95
        stretched = 1.0 / (1.0 + math.exp(-raw * 1.8))  # sigmoid with steep slope
        # Map from [0,1] to [0.08, 0.95] — never perfectly 0 or 100
        dims[key] = clamp(0.08 + stretched * 0.87)

    # Legacy keys for backwards compatibility (mapped from new dims)
    dims['depth'] = dims['intimacy_craving']
    dims['guard'] = dims['emotional_walls']
    dims['heat'] = dims['crush_speed']
    dims['heal'] = dims['bounce_back']
    dims['read_score'] = dims['sixth_sense']

    return dims


def compute_age_band(birth_year: int) -> str:
    """Compute age band from birth year using 2026 as baseline."""
    if birth_year >= 2009:
        return "under_18"
    elif birth_year >= 2002:
        return "18_24"
    elif birth_year >= 1994:
        return "25_32"
    else:
        return "33_plus"


REL_HISTORY_MAP = {
    0: "zero",
    1: "one_two",
    2: "three_five",
    3: "six_plus",
}


def map_rel_history(index: int) -> str:
    """Convert slider index (0-3) to rel_history enum value."""
    return REL_HISTORY_MAP.get(index, "zero")


def compute_compat_score(
    mbti_score: float,
    attachment_a: str,
    attachment_b: str,
    radar_a: dict[str, float],
    radar_b: dict[str, float],
) -> int:
    """Compute compatibility score with a deliberately wider spread.

    Goal:
    - terrible pairings can land genuinely low
    - elite pairings can break into the 90s
    - avoid the mushy "everything is 70-something" center cluster
    """
    import math

    attach_pair = frozenset([attachment_a, attachment_b])

    ATTACH_SCORES = {
        frozenset(['secure']): 0.92,
        frozenset(['secure', 'anxious']): 0.62,
        frozenset(['secure', 'avoidant']): 0.46,
        frozenset(['anxious']): 0.30,
        frozenset(['avoidant']): 0.14,
        frozenset(['anxious', 'avoidant']): 0.08,
    }
    if 'disorganised' in attach_pair:
        attach_score = 0.03
    else:
        attach_score = ATTACH_SCORES.get(attach_pair, 0.38)

    depth_diff = abs(radar_a.get('depth', 0.5) - radar_b.get('depth', 0.5))
    heat_diff = abs(radar_a.get('heat', 0.5) - radar_b.get('heat', 0.5))
    guard_a = radar_a.get('guard', 0.5)
    guard_b = radar_b.get('guard', 0.5)
    guard_sum = guard_a + guard_b
    heal_diff = abs(radar_a.get('heal', 0.5) - radar_b.get('heal', 0.5))
    read_avg = (radar_a.get('read_score', 0.5) + radar_b.get('read_score', 0.5)) / 2

    depth_compat = max(0, 1 - depth_diff * 2.9)
    heat_compat = max(0, 1 - heat_diff * 2.5)
    guard_compat = max(0, 1 - max(0, guard_sum - 0.65) * 0.95)
    heal_compat = max(0, 1 - heal_diff * 2.3)

    radar_score = (
        depth_compat * 0.28 +
        heat_compat * 0.22 +
        guard_compat * 0.24 +
        heal_compat * 0.14 +
        read_avg * 0.12
    )

    mismatch_penalty = (
        max(0, depth_diff - 0.18) * 0.18 +
        max(0, heat_diff - 0.22) * 0.16 +
        max(0, guard_sum - 1.05) * 0.22
    )

    alignment_bonus = 0.0
    if depth_diff < 0.10:
        alignment_bonus += 0.04
    if heat_diff < 0.10:
        alignment_bonus += 0.03
    if guard_a < 0.35 and guard_b < 0.35:
        alignment_bonus += 0.04
    if mbti_score >= 0.88:
        alignment_bonus += 0.04

    raw = mbti_score * 0.33 + attach_score * 0.31 + radar_score * 0.36
    raw = raw + alignment_bonus - mismatch_penalty
    raw = max(0.02, min(0.98, raw))

    stretched = 1 / (1 + math.exp(-10 * (raw - 0.52)))
    final = round(12 + stretched * 86)
    return max(12, min(98, final))


def compute_compat_dimensions(
    radar_a: dict[str, float],
    radar_b: dict[str, float],
    mbti_a: str = "",
    mbti_b: str = "",
    attachment_a: str = "secure",
    attachment_b: str = "secure",
) -> dict[str, int]:
    """Compute the 4 compatibility dimension scores (35-95) — algorithm half.

    New dimensions (方案 C):
      chemistry:       🔥 化学反应 — raw attraction/spark
      emotional_sync:  🌊 情绪契合 — emotional wavelength alignment
      resonance:       💫 灵魂共振 — deep values/soul-level connection
      synergy:         🤝 共生潜力 — practical life-building potential
    """
    import math
    clamp = lambda v: max(12, min(96, round(v)))

    def spread(raw_01, aggression=8.0):
        """Stretch a 0-1 value away from center toward extremes."""
        centered = (raw_01 - 0.50) * aggression
        return 1.0 / (1.0 + math.exp(-centered))

    # ── 🔥 Chemistry: crush_speed match + E/I spark ──
    heat_a = radar_a.get('crush_speed', radar_a.get('heat', 0.5))
    heat_b = radar_b.get('crush_speed', radar_b.get('heat', 0.5))
    heat_diff = abs(heat_a - heat_b)
    heat_avg = (heat_a + heat_b) / 2
    ei_bonus = 0.0
    if mbti_a and mbti_b:
        if mbti_a[0] != mbti_b[0]:  # E+I spark
            ei_bonus = 0.14
    chemistry_raw = (1 - heat_diff * 1.8) * 0.30 + heat_avg * 0.40 + ei_bonus
    # Penalty: both very low heat = no chemistry
    if heat_avg < 0.35:
        chemistry_raw -= 0.12
    dim_chemistry = clamp(spread(chemistry_raw, 9.0) * 100)

    # ── 🌊 Emotional Sync: walls alignment + attachment harmony ──
    walls_a = radar_a.get('emotional_walls', radar_a.get('guard', 0.5))
    walls_b = radar_b.get('emotional_walls', radar_b.get('guard', 0.5))
    walls_diff = abs(walls_a - walls_b)
    attach_sync = 0.0
    if attachment_a == attachment_b:
        attach_sync = 0.22 if attachment_a == 'secure' else 0.06
    elif 'secure' in (attachment_a, attachment_b):
        attach_sync = 0.10
    elif frozenset([attachment_a, attachment_b]) == frozenset(['anxious', 'avoidant']):
        attach_sync = -0.22
    elif 'disorganised' in (attachment_a, attachment_b):
        attach_sync = -0.18
    # Both low walls = emotionally open = high sync; both high walls = closed
    openness = 1.0 - (walls_a + walls_b) / 2
    sync_raw = (1 - walls_diff * 2.0) * 0.25 + openness * 0.35 + attach_sync + 0.12
    dim_emotional_sync = clamp(spread(sync_raw, 9.0) * 100)

    # ── 💫 Resonance: depth alignment + NF soul bond ──
    depth_a = radar_a.get('intimacy_craving', radar_a.get('depth', 0.5))
    depth_b = radar_b.get('intimacy_craving', radar_b.get('depth', 0.5))
    depth_diff = abs(depth_a - depth_b)
    depth_avg = (depth_a + depth_b) / 2
    nf_bonus = 0.0
    if mbti_a and mbti_b and len(mbti_a) >= 3 and len(mbti_b) >= 3:
        a_nf = mbti_a[1] == 'N' and mbti_a[2] == 'F'
        b_nf = mbti_b[1] == 'N' and mbti_b[2] == 'F'
        if a_nf and b_nf:
            nf_bonus = 0.20
        elif a_nf or b_nf:
            nf_bonus = 0.08
    # Big depth gap = poor resonance; both shallow = low resonance too
    resonance_raw = (1 - depth_diff * 2.2) * 0.25 + depth_avg * 0.40 + nf_bonus
    if depth_avg < 0.35:
        resonance_raw -= 0.10
    dim_resonance = clamp(spread(resonance_raw, 9.0) * 100)

    # ── 🤝 Synergy: recovery + perception + J/P structure ──
    heal_a = radar_a.get('bounce_back', radar_a.get('heal', 0.5))
    heal_b = radar_b.get('bounce_back', radar_b.get('heal', 0.5))
    read_a = radar_a.get('sixth_sense', radar_a.get('read_score', 0.5))
    read_b = radar_b.get('sixth_sense', radar_b.get('read_score', 0.5))
    read_avg = (read_a + read_b) / 2
    heal_avg = (heal_a + heal_b) / 2
    heal_diff = abs(heal_a - heal_b)
    jp_bonus = 0.0
    if mbti_a and mbti_b and len(mbti_a) >= 4 and len(mbti_b) >= 4:
        both_j = mbti_a[3] == 'J' and mbti_b[3] == 'J'
        mixed = mbti_a[3] != mbti_b[3]
        if both_j:
            jp_bonus = 0.14
        elif mixed:
            jp_bonus = 0.06
    synergy_raw = heal_avg * 0.28 + read_avg * 0.28 + (1 - heal_diff * 1.8) * 0.14 + jp_bonus
    # Both low heal = fragile pair
    if heal_avg < 0.35:
        synergy_raw -= 0.10
    dim_synergy = clamp(spread(synergy_raw, 9.0) * 100)

    return {
        'dim_chemistry': dim_chemistry,
        'dim_emotional_sync': dim_emotional_sync,
        'dim_resonance': dim_resonance,
        'dim_synergy': dim_synergy,
        # Legacy keys for any old code
        'dim_emotional': dim_chemistry,
        'dim_communication': dim_emotional_sync,
        'dim_growth': dim_resonance,
        'dim_intimacy': dim_synergy,
    }


def compute_peak_duration(
    compat_score: int,
    attachment_a: str,
    attachment_b: str,
    mbti_a: str = "",
    mbti_b: str = "",
    radar_a: dict = None,
    radar_b: dict = None,
) -> dict:
    """Compute emotional peak duration (情感高峰周期) in days.

    Distribution design:
      1-3 days:    ~5%    (extreme mismatch / pure hormones)
      3-7 days:    ~10%
      7-30 days:   ~30%   ← main zone starts
      30-90 days:  ~30%   ← main zone
      90-365 days: ~12%   ← top 25%
      1-3 years:   ~8%    ← top 13%
      3-7 years:   ~3%    ← top 5%
      7+ years:    ~2%    ← top 2%

    Returns dict with 'days' (int) and 'percentile' (int, 0-100).
    """
    import random
    radar_a = radar_a or {}
    radar_b = radar_b or {}

    # Base score from compat (0-1 range)
    base = (compat_score - 15) / 83.0  # normalize 15-98 → 0-1

    # Attachment modifier (biggest factor in duration)
    attach_pair = frozenset([attachment_a, attachment_b])
    if attach_pair == frozenset(['secure']):
        attach_mod = 0.35
    elif attach_pair == frozenset(['secure', 'anxious']):
        attach_mod = 0.15
    elif attach_pair == frozenset(['secure', 'avoidant']):
        attach_mod = 0.10
    elif attach_pair == frozenset(['anxious']):
        attach_mod = -0.05  # intense but burns out
    elif attach_pair == frozenset(['avoidant']):
        attach_mod = -0.10  # two islands
    elif attach_pair == frozenset(['anxious', 'avoidant']):
        attach_mod = -0.15  # classic toxic loop, comes fast goes fast
    else:
        attach_mod = 0.0

    # MBTI stability bonus
    mbti_mod = 0.0
    if mbti_a and mbti_b and len(mbti_a) >= 4 and len(mbti_b) >= 4:
        # SJ + SJ: practical + stable → longer
        a_sj = mbti_a[1] == 'S' and mbti_a[3] == 'J'
        b_sj = mbti_b[1] == 'S' and mbti_b[3] == 'J'
        if a_sj and b_sj:
            mbti_mod = 0.12
        elif a_sj or b_sj:
            mbti_mod = 0.04
        # NF + NF: deep but can over-idealize (moderate bonus, capped)
        a_nf = mbti_a[1] == 'N' and mbti_a[2] == 'F'
        b_nf = mbti_b[1] == 'N' and mbti_b[2] == 'F'
        if a_nf and b_nf:
            mbti_mod += 0.06

    # Radar-based fine tuning
    walls_avg = (radar_a.get('emotional_walls', radar_a.get('guard', 0.5))
                 + radar_b.get('emotional_walls', radar_b.get('guard', 0.5))) / 2
    heal_avg = (radar_a.get('bounce_back', radar_a.get('heal', 0.5))
                + radar_b.get('bounce_back', radar_b.get('heal', 0.5))) / 2
    # Low walls + high recovery = longer peak
    radar_mod = (1 - walls_avg) * 0.06 + heal_avg * 0.06

    # Combined score (0-1 ish, can exceed slightly)
    combined = base * 0.5 + attach_mod + mbti_mod + radar_mod

    # Add controlled randomness (±10%)
    jitter = random.uniform(-0.05, 0.05)
    combined = max(0.0, min(1.0, combined + jitter))

    # Map to days using exponential curve
    # 0.0 → 1 day, 0.5 → ~30 days, 0.75 → ~180 days, 0.95 → ~2000 days
    if combined < 0.05:
        days = random.randint(1, 3)
    elif combined < 0.15:
        days = random.randint(3, 7)
    elif combined < 0.35:
        days = random.randint(7, 30)
    elif combined < 0.55:
        days = random.randint(30, 90)
    elif combined < 0.72:
        days = random.randint(90, 365)
    elif combined < 0.85:
        days = random.randint(365, 1095)  # 1-3 years
    elif combined < 0.95:
        days = random.randint(1095, 2555)  # 3-7 years
    else:
        days = random.randint(2555, 36500)  # 7 years - "一生" (lifetime)

    # Compute percentile from days
    if days <= 3:
        percentile = random.randint(1, 5)
    elif days <= 7:
        percentile = random.randint(5, 15)
    elif days <= 30:
        percentile = random.randint(15, 45)
    elif days <= 90:
        percentile = random.randint(45, 75)
    elif days <= 365:
        percentile = random.randint(75, 87)
    elif days <= 1095:
        percentile = random.randint(87, 95)
    elif days <= 2555:
        percentile = random.randint(95, 98)
    else:
        percentile = random.randint(98, 100)

    return {'days': days, 'percentile': percentile}
