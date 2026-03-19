"""
AI report generation with multi-provider failover.

Provider chain (in priority order):
  1. OpenClaw (GPT)     — primary, fastest for this project
  2. PackyAPI (Gemini)   — secondary, fallback when GPT is rate-limited
  3. OpenRouter (any)    — tertiary, last resort before static fallback

All three use OpenAI-compatible API format (SSE streaming).
"""

import asyncio
import json
import logging
import time
from datetime import datetime, timezone

import httpx

from app.config import settings
from app.models import GPTCompatOutput, GPTProfileCoreOutput, GPTProfileOutput
from app.redis_client import (
    check_gpt_daily_limit,
    increment_gpt_daily_count,
    is_provider_disabled,
    is_provider_healthy,
    record_provider_failure,
    record_provider_success,
)

logger = logging.getLogger("blink.ai_report")

# Concurrency limiters — per provider
_semaphore_primary = asyncio.Semaphore(30)
_semaphore_secondary = asyncio.Semaphore(20)
_semaphore_tertiary = asyncio.Semaphore(15)
_last_call = 0


def _get_provider_chain() -> list[dict]:
    """Build the ordered list of available providers from config.

    Only includes providers that have both base_url and api_key configured.
    """
    chain = []
    if settings.OPENCLAW_API_BASE_URL and settings.OPENCLAW_API_KEY:
        chain.append({
            "name": "OpenClaw/GPT",
            "base_url": settings.OPENCLAW_API_BASE_URL,
            "api_key": settings.OPENCLAW_API_KEY,
            "model": settings.OPENCLAW_MODEL,
            "semaphore": _semaphore_primary,
            "extra_headers": {},
        })
    if settings.PACKY_API_BASE_URL and settings.PACKY_API_KEY:
        chain.append({
            "name": "PackyAPI/Gemini",
            "base_url": settings.PACKY_API_BASE_URL,
            "api_key": settings.PACKY_API_KEY,
            "model": settings.PACKY_MODEL,
            "semaphore": _semaphore_secondary,
            "extra_headers": {},
        })
    if settings.OPENROUTER_API_BASE_URL and settings.OPENROUTER_API_KEY:
        chain.append({
            "name": "OpenRouter",
            "base_url": settings.OPENROUTER_API_BASE_URL,
            "api_key": settings.OPENROUTER_API_KEY,
            "model": settings.OPENROUTER_MODEL,
            "semaphore": _semaphore_tertiary,
            "extra_headers": {
                "HTTP-Referer": "https://blink-mbti.com",
                "X-Title": "Blink MBTI",
            },
        })
    return chain


async def _rate_limit():
    """Minimal rate limiting - OpenClaw API handles 30+ concurrent well."""
    global _last_call
    now = time.time()
    # Reduced to 0.1s between calls since API handles high concurrency
    wait = 0.1 - (now - _last_call)
    if wait > 0:
        await asyncio.sleep(wait)
    _last_call = time.time()


# ─── Quiz Questions (mirror of gpt.py) ────────────────────────────────────

QUIZ_QUESTIONS = [
    "I reply 'haha' to things that actually hurt me.",
    "After texting someone until 3am, I'm already imagining us together.",
    "Even when everything's perfect, I'm already picturing how it falls apart.",
    "After a breakup I go through our old chats line by line, looking for the exact message where things started to shift.",
    "After an argument, I'll send a long text at 2am even if I know they're asleep.",
    "I'm always the one giving more in a relationship, but I never say it.",
    "I've rehearsed confessing my feelings a thousand times in my head, but when the moment comes, I can't say a word.",
    "I can tell when someone's half-assing their replies to me, but I pretend I don't notice and keep texting.",
    "I've listened to a sad song on repeat not because I was sad, but because I wanted to feel something.",
    "Sometimes I think that once they really get to know me, they won't like me anymore.",
    "I've caught myself unconsciously repeating the way my parents treated each other in my own relationships.",
    "When emotions hit, my body reacts before my brain does — tight chest, knotted stomach, sweaty palms.",
    "The closer someone gets to really knowing me, the more I want to pull back.",
]

ANSWER_LABELS = {5: "Strongly Agree", 4: "Agree", 3: "Slightly Agree",
                 2: "Slightly Disagree", 1: "Disagree"}


def _format_quiz_answers(answers: list) -> str:
    """Format quiz answers into readable text for the prompt."""
    lines = []
    for i, q in enumerate(QUIZ_QUESTIONS):
        val = answers[i] if i < len(answers) else 3
        label = ANSWER_LABELS.get(val, "Neutral")
        lines.append(f"  Q{i+1}: \"{q}\" → {label} ({val}/5)")
    return "\n".join(lines)


def _clean_json_response(raw: str) -> str:
    """Strip markdown fences and extract raw JSON from AI response.

    Handles quirks from multiple providers:
    - GPT: sometimes wraps in ```json ... ``` blocks
    - Gemini: sometimes prefixes with text before JSON
    - DeepSeek: sometimes uses Chinese punctuation inside JSON structure
      (fullwidth commas ， and colons ： that break json.loads)
    """
    text = raw.strip()
    # Strip ```json ... ``` or ``` ... ```
    if text.startswith("```"):
        # Remove opening fence line
        first_nl = text.find("\n")
        if first_nl != -1:
            text = text[first_nl + 1:]
        else:
            text = text[3:]
        # Remove closing fence
        if text.endswith("```"):
            text = text[:-3]
        text = text.strip()
    # Sometimes the model prefixes with text before the JSON
    brace = text.find("{")
    if brace > 0:
        text = text[brace:]
    # And sometimes it adds trailing text after the JSON
    last_brace = text.rfind("}")
    if last_brace != -1 and last_brace < len(text) - 1:
        text = text[:last_brace + 1]

    # DeepSeek fix: replace Chinese structural punctuation in JSON keys/structure
    # Only replace ： and ， that appear in JSON structure positions (near quotes),
    # NOT inside string values. We do a targeted fix: if json.loads fails, try replacing.
    try:
        import json as _json
        _json.loads(text)
        return text  # Valid JSON, no fix needed
    except (ValueError, _json.JSONDecodeError):
        pass

    # Try fixing Chinese punctuation: ： → : and ， → , (only between " and " or " and {/[)
    import re
    # Replace ： that appears after a quote (likely a JSON key-value separator)
    fixed = re.sub(r'"\s*：\s*', '": ', text)
    # Replace ， that appears between JSON values (after " or } or ] or digits, before " or { or [)
    fixed = re.sub(r'([\"\}\]\d])\s*，\s*', r'\1, ', fixed)

    try:
        import json as _json
        _json.loads(fixed)
        return fixed  # Fixed version is valid
    except (ValueError, _json.JSONDecodeError):
        pass

    # Last resort: return original (caller will handle the parse error)
    return text


# ─── System Instruction ─────────────────────────────────────────────────────

SYSTEM_INSTRUCTION = (
    "You are Blink's personality engine. Be sharp, specific, modern.\n"
    "Write like a brutally observant friend, not a therapist or poet.\n\n"
    "Rules:\n"
    "- No quiz/test mentions.\n"
    "- No generic praise or motivational language.\n"
    "- No ocean/star/season metaphors.\n"
    "- Keep lines concise and screenshot-worthy.\n"
    "- Every sentence must feel specific to this person.\n\n"
    "OUTPUT FORMAT (CRITICAL):\n"
    "- You MUST return raw JSON only. No markdown, no ```json blocks, no preamble, no explanation.\n"
    "- Start your response with { and end with }. Nothing else.\n"
    "- Follow the exact field names specified. Do not rename, camelCase, or add extra fields.\n"
    "- Arrays must have exactly the number of items specified (e.g. 3 strengths = exactly 3).\n"
    "- Use ONLY ASCII punctuation in JSON structure: colon :, comma , and quotes \". "
    "NEVER use Chinese fullwidth punctuation (：，) in JSON keys or separators.\n"
    "- Integer fields (like dimensions, peak_duration_days) must be raw numbers: 78, NOT \"78\".\n"
)



# ─── Profile Generation ─────────────────────────────────────────────────────

PROFILE_PROMPT = """Write a profile that feels brutally accurate, intimate, and screenshot-worthy.

══════════════════════════════
THE PERSON
══════════════════════════════

- Emotional MBTI: {mbti}
- Attachment Style: {attachment}
- Gender: {gender}
- Age: {age_band}
- Relationship history: {rel_history}
- Current status: {current_status}
- Current emotion: {emotion}
- Language: {lang}

ALL output MUST be in {lang_full}. Every field. No exceptions.

══════════════════════════════
YOUR APPROACH
══════════════════════════════

The report is 100% based on their {mbti} + {attachment} combination.
Write like a brutally observant friend, not a therapist, not a poet, not a novelist.
The user should feel called out, understood, and slightly exposed.

ABSOLUTE BANS:
- NEVER mention quiz, test, questions, or answers
- NEVER use therapist voice, spiritual voice, or motivational voice
- NEVER write generic praise that could fit anyone
- NEVER describe daily-life behaviors from the quiz as evidence
- NEVER write "you tend to..." / "you're the type who..." / "你会..."

INSTEAD:
- Write about psychological patterns, contradictions, fear, desire, self-protection, and emotional cost
- Prefer sharp modern language over soft literary language
- Make each field feel specific enough to screenshot and send to a friend

══════════════════════════════
SIGNAL DIMENSIONS
══════════════════════════════

Your analysis draws from 13 distinct emotional signals:
emotional masking, intimacy speed, catastrophic thinking, post-breakup rumination,
conflict processing, giving patterns, vulnerability exposure, dismissal perception,
emotional depth-seeking, core self-worth fear, family-of-origin repetition,
somatic emotional response, and intimacy avoidance.

Use these dimensions to write with specificity. Reference the PSYCHOLOGY behind these patterns,
not the behaviors themselves.

══════════════════════════════
MBTI × ATTACHMENT CORE
══════════════════════════════

Write based on this exact combination:

{type_description}

══════════════════════════════
RULES
══════════════════════════════

1. Every sentence must reveal PSYCHOLOGY, not decorate it.
2. No metaphors about oceans, stars, storms, seasons, fire, or darkness.
3. Description should feel like a direct read, not a romantic monologue.
4. Love letter can be warm, but never cheesy, vague, or saintly.
5. Monologue must sound like real 2am brain-noise: first-person, fragmented, exposed.
6. Labels for strengths and blind spots must sound like game skills, warning labels, or Co-Star notification titles — never textbook psychology.
7. If a line sounds like "you have a deep inner world" or "you love intentionally," delete it and rewrite.

══════════════════════════════
OUTPUT (JSON)
══════════════════════════════

{{
  "love_persona": "EXACTLY 2-4 words. An archetype title like a game class. NOT a sentence. Max 25 chars (en) / 8 chars (zh). Examples: 'Proof Addict', 'The Slow Fuse', '沉默引力', 'Тихий Шторм'. In {lang_full}.",

  "love_persona_sub": "ONE short sentence. Max 60 chars. Why this title fits. In {lang_full}.",

  "one_line": "ONE sentence only. Max 80 chars. Their core wound as a screenshot-worthy hit. In {lang_full}.",

  "monologue": "ONE incomplete thought fragment. Max 80 chars. First-person, 2am brain noise. NOT a complete sentence — fragments, ellipsis, trailing off. In {lang_full}.",

  "description": "Max 300 chars. 1-2 short paragraphs. Psychological portrait. No therapist tone. No generic compliments. Separated by \\n\\n.",

  "love_letter": "Max 400 chars. EXACTLY 2 short paragraphs separated by \\n\\n. Blink speaking directly to them. End with '— Blink'. Do NOT write 3+ paragraphs.",

  "soul_match_reason": "ONE sentence. Max 80 chars. Why their ideal match works psychologically. In {lang_full}.",

  "strengths": [
    {{"label": "EXACTLY 2-3 words, max 20 chars. Stylish, not clinical.", "text": "ONE sentence, max 100 chars. The strength and its hidden cost."}},
    {{"label": "EXACTLY 2-3 words, max 20 chars.", "text": "ONE sentence, max 100 chars. Another strength with tension inside it."}},
    {{"label": "EXACTLY 2-3 words, max 20 chars.", "text": "ONE sentence, max 100 chars. Something powerful they rarely admit."}}
  ],

  "blind_spots": [
    {{"label": "EXACTLY 2-3 words, max 20 chars. Like a warning label.", "text": "ONE sentence, max 100 chars. The sabotage pattern underneath."}},
    {{"label": "EXACTLY 2-3 words, max 20 chars.", "text": "ONE sentence, max 100 chars. A self-defeating pattern specific to {mbti}+{attachment}."}},
    {{"label": "EXACTLY 2-3 words, max 20 chars.", "text": "ONE sentence, max 100 chars. The pattern they still repeat."}}
  ]
}}

══════════════════════════════
TONE CALIBRATION (read carefully)
══════════════════════════════

❌ TOO SOFT (reject this style):
  one_line: "You have a beautiful inner world that others rarely see."
  monologue: "I just want to be understood by someone special."
  label: "Deep Feeler"

✅ CORRECT (aim for this edge):
  one_line: "You want certainty from people who confuse you."
  monologue: "If I ask directly... it gets real."
  label: "Proof Addiction"

The difference: soft sounds like a horoscope. Sharp sounds like someone read your diary.

══════════════════════════════
FINAL REMINDER
══════════════════════════════

Return ONLY the JSON object. No markdown fences. No text before or after.
Start with {{ and end with }}. Exactly 3 items in strengths. Exactly 3 items in blind_spots.
All field names must match exactly as shown above (snake_case, not camelCase)."""
PROFILE_CORE_PROMPT = "\n".join(
    line for line in PROFILE_PROMPT.splitlines()
    if '"love_letter"' not in line
)


async def _call_single_provider(
    provider: dict, messages: list[dict], max_tokens: int,
    timeout_s: float, temperature: float = 0.85,
) -> dict:
    """Call a single AI provider and return parsed JSON dict.

    Raises on any failure (timeout, HTTP error, invalid JSON).
    """
    await _rate_limit()

    base_url = provider["base_url"]
    # Normalize endpoint path: ensure it ends with /chat/completions
    if base_url.endswith("/v1"):
        endpoint = f"{base_url}/chat/completions"
    elif "/v1" in base_url:
        endpoint = f"{base_url}/chat/completions"
    else:
        endpoint = f"{base_url}/v1/chat/completions"

    headers = {
        "Authorization": f"Bearer {provider['api_key']}",
        "Content-Type": "application/json",
        **provider.get("extra_headers", {}),
    }

    async with httpx.AsyncClient(timeout=120.0) as client:
        async with client.stream(
            "POST", endpoint, headers=headers,
            json={
                "model": provider["model"],
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "stream": True,
            },
            timeout=timeout_s,
        ) as response:
            if response.status_code == 429:
                raise RuntimeError(f"{provider['name']} rate-limited (429)")
            if response.status_code != 200:
                body_text = ""
                try:
                    body_text = (await response.aread()).decode()[:500]
                except Exception:
                    pass
                raise RuntimeError(f"{provider['name']} error {response.status_code}: {body_text}")
            content = ""
            async for line in response.aiter_lines():
                if not line.startswith("data: "):
                    continue
                payload = line[6:]
                if payload.strip() == "[DONE]":
                    break
                try:
                    chunk = json.loads(payload)
                    delta = chunk.get("choices", [{}])[0].get("delta", {})
                    if "content" in delta:
                        content += delta["content"]
                except json.JSONDecodeError:
                    continue

    if not content:
        raise ValueError(f"Empty response from {provider['name']}")

    cleaned = _clean_json_response(content)
    parsed = json.loads(cleaned)

    # Post-processing: fix common non-GPT model quirks
    parsed = _fix_model_quirks(parsed)

    logger.info(f"AI call completed via {provider['name']} ({provider['model']})")
    return parsed


def _fix_model_quirks(data: dict) -> dict:
    """Fix common JSON output issues from non-GPT models.

    Gemini in particular tends to:
    - Return dimension scores as strings ("78") instead of ints (78)
    - Use camelCase field names (blindSpots → blind_spots)
    - Return peak_duration_days as string
    """
    # Fix dimensions: string → int
    if "dimensions" in data and isinstance(data["dimensions"], dict):
        for k, v in data["dimensions"].items():
            if isinstance(v, str):
                try:
                    data["dimensions"][k] = int(v)
                except (ValueError, TypeError):
                    data["dimensions"][k] = None

    # Fix peak_duration_days: string → int
    if "peak_duration_days" in data and isinstance(data["peak_duration_days"], str):
        try:
            data["peak_duration_days"] = int(data["peak_duration_days"])
        except (ValueError, TypeError):
            data["peak_duration_days"] = None

    # Fix camelCase → snake_case for known fields
    CAMEL_MAP = {
        "blindSpots": "blind_spots",
        "soulMatchReason": "soul_match_reason",
        "oneLine": "one_line",
        "lovePersona": "love_persona",
        "lovePersonaSub": "love_persona_sub",
        "loveLetter": "love_letter",
        "coreEnergy": "core_energy",
        "growthEdges": "growth_edges",
        "loveLanguages": "love_languages",
        "pairingName": "pairing_name",
        "peakDurationDays": "peak_duration_days",
        "peakComment": "peak_comment",
        "emotionalSync": "emotional_sync",
        "personA": "person_a",
        "personB": "person_b",
        "matchNote": "match_note",
    }
    for camel, snake in CAMEL_MAP.items():
        if camel in data and snake not in data:
            data[snake] = data.pop(camel)

    # Recurse into nested dicts (love_languages, dimensions)
    for key in ("love_languages", "dimensions"):
        if key in data and isinstance(data[key], dict):
            sub = data[key]
            for camel, snake in CAMEL_MAP.items():
                if camel in sub and snake not in sub:
                    sub[snake] = sub.pop(camel)

    # Fix growth_edges nested camelCase
    if "growth_edges" in data and isinstance(data["growth_edges"], list):
        for edge in data["growth_edges"]:
            if isinstance(edge, dict):
                for camel, snake in CAMEL_MAP.items():
                    if camel in edge and snake not in edge:
                        edge[snake] = edge.pop(camel)

    # ── Length enforcement: truncate fields that exceed max chars ──
    # This is the safety net when Gemini ignores char limits in the prompt.
    # Truncate to the last sentence boundary (period/。) within limit.
    FIELD_MAX_CHARS = {
        "love_persona": 30,
        "love_persona_sub": 80,
        "one_line": 100,
        "monologue": 100,
        "description": 400,
        "love_letter": 550,
        "soul_match_reason": 100,
        "core_energy": 250,
        "letter": 700,
        "peak_comment": 100,
    }
    for field, max_chars in FIELD_MAX_CHARS.items():
        val = data.get(field)
        if isinstance(val, str) and len(val) > max_chars:
            truncated = _smart_truncate(val, max_chars)
            data[field] = truncated

    # Truncate nested fields in strengths/blind_spots
    for list_field in ("strengths", "blind_spots"):
        items = data.get(list_field, [])
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict):
                    if isinstance(item.get("label"), str) and len(item["label"]) > 30:
                        item["label"] = item["label"][:27] + "..."
                    if isinstance(item.get("text"), str) and len(item["text"]) > 130:
                        item["text"] = _smart_truncate(item["text"], 130)

    # Truncate nested fields in growth_edges
    if "growth_edges" in data and isinstance(data["growth_edges"], list):
        for edge in data["growth_edges"]:
            if isinstance(edge, dict):
                if isinstance(edge.get("title"), str) and len(edge["title"]) > 16:
                    edge["title"] = edge["title"][:13] + "..."
                if isinstance(edge.get("trigger"), str) and len(edge["trigger"]) > 160:
                    edge["trigger"] = _smart_truncate(edge["trigger"], 160)
                if isinstance(edge.get("suggestion"), str) and len(edge["suggestion"]) > 130:
                    edge["suggestion"] = _smart_truncate(edge["suggestion"], 130)

    # Truncate love_languages
    if "love_languages" in data and isinstance(data["love_languages"], dict):
        for sub_key in ("person_a", "person_b", "match_note"):
            val = data["love_languages"].get(sub_key)
            if isinstance(val, str) and len(val) > 130:
                data["love_languages"][sub_key] = _smart_truncate(val, 130)

    # Enforce exactly 3 tags
    if "tags" in data and isinstance(data["tags"], list):
        data["tags"] = data["tags"][:3]

    # Enforce exactly 3 strengths and 3 blind_spots
    for list_field in ("strengths", "blind_spots"):
        if list_field in data and isinstance(data[list_field], list):
            data[list_field] = data[list_field][:3]

    return data


def _smart_truncate(text: str, max_chars: int) -> str:
    """Truncate text at the last sentence boundary within max_chars.

    Prefers cutting at 。/. /！/! /？/? boundaries.
    Falls back to hard truncate + ... if no boundary found.
    """
    if len(text) <= max_chars:
        return text

    truncated = text[:max_chars]

    # Find last sentence boundary
    for sep in ["。", ".", "！", "!", "？", "?"]:
        idx = truncated.rfind(sep)
        if idx > max_chars * 0.5:  # Don't cut too short
            return truncated[:idx + 1]

    # No good boundary — hard truncate
    return truncated[:max_chars - 3].rstrip() + "..."


async def _stream_chat_json(prompt: str, max_tokens: int, timeout_s: float) -> dict:
    """Run a streamed chat call with automatic provider failover.

    Tries each configured provider in priority order:
      GPT (OpenClaw) → Gemini (PackyAPI) → OpenRouter

    Skip logic (before trying a provider):
      - Manually disabled via admin API → skip
      - 5+ consecutive failures in last hour → skip
      - Per-provider daily limit exceeded → skip

    If a provider returns 429 or fails, records failure and moves to next.
    """
    chain = _get_provider_chain()
    if not chain:
        raise RuntimeError("No AI provider configured — set at least one provider's env vars")

    messages = [
        {"role": "system", "content": SYSTEM_INSTRUCTION},
        {"role": "user", "content": prompt},
    ]

    last_error = None
    for provider in chain:
        name = provider["name"]

        # Pre-flight checks: skip unhealthy/disabled/over-limit providers
        try:
            if await is_provider_disabled(name):
                logger.info(f"Skipping {name}: manually disabled")
                continue
            if not await is_provider_healthy(name):
                logger.info(f"Skipping {name}: too many consecutive failures")
                continue
            if await check_gpt_daily_limit(name):
                logger.info(f"Skipping {name}: daily limit reached")
                continue
        except Exception:
            pass  # Redis down → don't skip, just try the provider

        try:
            result = await _call_single_provider(provider, messages, max_tokens, timeout_s)
            # Success → record health + increment counter
            await record_provider_success(name)
            await increment_gpt_daily_count(name)
            await increment_gpt_daily_count("global")
            return result
        except Exception as e:
            last_error = e
            await record_provider_failure(name)
            logger.warning(f"{name} failed, trying next provider: {e}")
            continue

    raise RuntimeError(f"All AI providers failed. Last error: {last_error}")


async def _stream_chat_json_with_system(
    system: str, prompt: str, max_tokens: int, timeout_s: float,
    temperature: float = 0.85,
) -> dict:
    """Like _stream_chat_json but with custom system prompt and temperature.

    Used by translate.py and other callers that need different system instructions.
    Same provider failover chain and health checks as _stream_chat_json.
    """
    chain = _get_provider_chain()
    if not chain:
        raise RuntimeError("No AI provider configured")

    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": prompt},
    ]

    last_error = None
    for provider in chain:
        name = provider["name"]
        try:
            if await is_provider_disabled(name):
                continue
            if not await is_provider_healthy(name):
                continue
        except Exception:
            pass

        try:
            result = await _call_single_provider(
                provider, messages, max_tokens, timeout_s, temperature
            )
            await record_provider_success(name)
            await increment_gpt_daily_count(name)
            return result
        except Exception as e:
            last_error = e
            await record_provider_failure(name)
            logger.warning(f"{name} failed for custom call, trying next: {e}")
            continue

    raise RuntimeError(f"All AI providers failed. Last error: {last_error}")


async def generate_love_letter(profile_payload: dict, lang: str) -> str:
    """Generate only the long-form love letter asynchronously."""
    lang_full = {"en": "English", "ru": "Russian", "zh": "Chinese (Simplified)"}.get(lang, "English")
    prompt = (
        f"Write ONLY JSON in {lang_full}: {{\"love_letter\": \"...\"}}\n"
        f"Use this profile context JSON and keep voice consistent: {json.dumps(profile_payload, ensure_ascii=False)}\n"
        "Love letter must be 2 short paragraphs only, warm and piercing, concise, no cheesy lines, end with '- Blink'."
    )
    async with _semaphore_primary:
        for attempt in range(3):
            try:
                parsed = await _stream_chat_json(prompt, max_tokens=700, timeout_s=35.0)
                letter = (parsed or {}).get("love_letter", "").strip()
                if letter:
                    return letter
            except Exception as e:
                logger.warning(f"Love letter generation failed (attempt {attempt+1}/3): {e}")
            if attempt < 2:
                await asyncio.sleep(0.8)
    return ""





# ─── Per-type descriptions (injected into prompt individually, not all 32) ───

_TYPE_DESCRIPTIONS = {
    "INFP+anxious": "Feels everything immediately, then gets trapped between hope and self-protection. Wants devotion, expects disappointment, still shows up hungry for proof.",
    "INFP+avoidant": "Craves intimacy but panics when it becomes real. Lives in the gap between wanting to be understood and refusing to stay fully reachable.",
    "INFJ+anxious": "Sees the problem early and still invests anyway. Confuses emotional insight with emotional safety, then bleeds from wounds they predicted.",
    "INFJ+avoidant": "Feels intensely but hides the dependency cost. Wants depth without feeling owned by it, so closeness often turns into retreat.",
    "ENFP+anxious": "Hypes everyone but secretly tracks who reciprocates. Falls fast, loves loud, crashes when the energy gap shows. Needs proof they matter as much as they give.",
    "ENFP+avoidant": "Wants commitment but bolts when it stops feeling optional. Needs freedom to feel safe enough to stay. Grand gesture, then radio silence — repeat.",
    "INTJ+anxious": "Already ran 47 failure scenarios before the second date. Shows love through problem-solving because feelings feel inefficient. Underneath the strategy is a heart bruised by people who couldn't keep pace.",
    "INTJ+avoidant": "Built the walls so well they forgot the door. Being needed feels like a liability. But once someone is let in, every rule ever written gets a personal exception.",
    "INTP+anxious": "Rehearses conversations that never happen. Lives inside the mind so deeply that reality feels like an interruption. Wants connection but doubts anyone will actually get how the wiring works.",
    "INTP+avoidant": "Genuinely forgot to reply. Intimacy is a problem still unsolved. Loves through shared presence — being in the same room is already a declaration.",
    "ENFJ+anxious": "Knows everyone's comfort order but can't name their own needs. Loves by becoming essential, then feels hollow once the usefulness is all people see.",
    "ENFJ+avoidant": "Gives until empty, then vanishes to refuel alone. Terrified of being valued for output instead of substance. Warmth is real but expensive.",
    "ENTJ+anxious": "Measures love in results. Works on relationships the way they work on everything — and gets frustrated when effort doesn't guarantee outcomes.",
    "ENTJ+avoidant": "Schedules quality time like a calendar invite. Vulnerability reads as weakness. Will build an empire for you before saying 'I need you.'",
    "ENTP+anxious": "Argues because they care, tests people to see who stays. Brain moves faster than the heart can sync. Engagement is their love language; silence is panic.",
    "ENTP+avoidant": "Charming but unknowable. Keeps everyone at study-length. Boredom is the real enemy — and deep down, terrified of being boring to the one person who matters.",
    "ISFJ+anxious": "Remembers every detail, never asks for anything back. Love is acts of service and quiet presence. Pain stays silent — would rather absorb it than burden anyone.",
    "ISFJ+avoidant": "Shows up every day but struggles to show who they really are. Consistency is the love language because unpredictability broke something once and it never fully healed.",
    "ISTJ+anxious": "Plans for the worst, hopes for the best, gets quietly wrecked when reliability goes unnoticed. Loyalty isn't a trait — it's the whole operating system.",
    "ISTJ+avoidant": "Handles everything alone because depending on someone still feels too risky. Love lives in actions, not words. Asking for help feels like admitting a design flaw.",
    "ESFJ+anxious": "Keeps a mental ledger of who showed up and who didn't. Needs verbal confirmation like oxygen. Will spiral in silence rather than ask directly.",
    "ESFJ+avoidant": "Everyone's friend, nobody's confidant. The inner garden has a gate with tests nobody is told about. Closeness requires passing rules that are never stated.",
    "ESTJ+anxious": "Shows love through correction — pushing you because they want the best version. Harder on themselves than anyone, and expects the same standard from love.",
    "ESTJ+avoidant": "Fixes everything for everyone, can't receive help. Vulnerability feels inefficient. Solves all your problems and tells you none of theirs.",
    "ISFP+anxious": "Feels everything but can't translate it into words. Communicates through gestures, music, gifts, and loaded silence. Being misunderstood is the constant low-grade fear.",
    "ISFP+avoidant": "Disappears into creative worlds when life gets heavy. Needs beauty and authenticity but won't ask for emotional needs out loud. Freedom is non-negotiable.",
    "ISTP+anxious": "Quiet exterior, loud inner processing. Shows love by fixing things — the shelf, the plan, the problem. Words fail consistently; actions never do.",
    "ISTP+avoidant": "Genuinely forgets that relationships need maintenance. It's not indifference — it's that presence alone should be enough, and they can't understand why it isn't.",
    "ESFP+anxious": "High-energy front, private crash in the background. Needs attention to regulate but feels guilty for wanting it. Highs and lows are both extreme.",
    "ESFP+avoidant": "Deflects with humour before anyone sees the bruise. Depth is scary because stillness means feeling everything they've been outrunning.",
    "ESTP+anxious": "Would rather act than feel. Sitting with emotions is torture. Does things for people instead of talking, then wonders why the emotional gap stays open.",
    "ESTP+avoidant": "Treats intimacy like extreme sports — exciting and dangerous. Fully present in the moment, gone the next. Commitment sounds like the end of the ride.",
    # ── secure ──
    "INFP+secure": "Feels deeply but doesn't drown in it. Open without being desperate. The rare version that can sit with longing and still feel whole.",
    "INFJ+secure": "Reads people accurately and doesn't weaponize it. Gives depth freely because there's no fear of running empty. Boundaries exist and actually hold.",
    "ENFP+secure": "High energy with real staying power. Excitement doesn't replace stability — they coexist. Shows up loud and stays consistent.",
    "ENFJ+secure": "Gives generously without keeping a ledger. Doesn't need to be needed — chooses to care. Warmth that doesn't collapse under its own weight.",
    "INTJ+secure": "Strategic mind, open heart. Lets people in without treating it like a security risk. Standards are high but the door is genuinely unlocked.",
    "INTP+secure": "Curious about people the same way they're curious about systems. Present without performing. Intimacy is an interesting problem they actually want to solve.",
    "ENTJ+secure": "Builds alongside people, not above them. Vulnerability isn't a weakness here — it's data. Leads without needing to control the emotional outcome.",
    "ENTP+secure": "Stimulating without destabilizing. Tests ideas, not people. Engagement is real, and they stick around after the novelty wears off.",
    "ISFJ+secure": "Quietly solid. Gives without resentment, receives without guilt. Remembers everything and holds none of it hostage.",
    "ISTJ+secure": "Reliable and emotionally available — the rare combination. Loyalty comes from choice, not compulsion. Doesn't need appreciation to keep showing up, but notices when it's there.",
    "ESFJ+secure": "Socially warm without being anxiously dependent on the response. Cares about people's opinions but isn't controlled by them. Generous with attention, honest about limits.",
    "ESTJ+secure": "Direct without being harsh. Fixes problems and also listens. Expects effort from others but leads by example first.",
    "ISFP+secure": "Feels everything and lets it pass through instead of getting stuck. Expressive without needing validation. Beauty matters; approval doesn't run the show.",
    "ISTP+secure": "Independent but not absent. Shows up in their own way and trusts that it's enough. Low-drama, high-trust. Actions are the vocabulary and they're fluent.",
    "ESFP+secure": "High-energy presence that doesn't crash privately. Comfortable wanting attention and comfortable not getting it every time. Fun without the hidden cost.",
    "ESTP+secure": "Lives in the moment without running from the next one. Excitement is a choice, not an escape. Can sit still when it matters.",
    # ── disorganised ──
    "INFP+disorganised": "Wants closeness and fears it simultaneously. Oscillates between clinging and shutting down, sometimes in the same conversation. The emotional signal is always contradicting itself.",
    "INFJ+disorganised": "Sees everything coming and still can't dodge it. Insight without the ability to act on it. Gets trapped between understanding the pattern and repeating it.",
    "ENFP+disorganised": "Energy swings from magnetic to absent without warning. Wants connection desperately but doesn't trust the wanting. Chaos looks like spontaneity until it doesn't.",
    "ENFJ+disorganised": "Caretakes compulsively, then resents the role. Warmth and withdrawal alternate faster than anyone can track. Wants to be relied on and wants to disappear.",
    "INTJ+disorganised": "Control is the coping mechanism, but it keeps breaking. Strategic about everything except their own attachment triggers. Logic collapses exactly when it's needed most.",
    "INTP+disorganised": "Detaches intellectually while flooding emotionally. The mind says leave, the body says stay. Relationships feel like unsolvable equations with moving variables.",
    "ENTJ+disorganised": "Commands everything except the panic response. Switches between hyper-competent and emotionally flooded. Hates the loss of control more than the actual pain.",
    "ENTP+disorganised": "Charming on the surface, chaotic underneath. Tests people and then punishes them for failing or passing. The rules keep changing because safety keeps feeling fake.",
    "ISFJ+disorganised": "Gives everything and then feels used. Loyalty and resentment live in the same breath. Silence covers the storm until it can't.",
    "ISTJ+disorganised": "Tries to impose structure on emotional chaos. The system works until a trigger blows past the firewall. Falls apart privately, rebuilds publicly, repeats.",
    "ESFJ+disorganised": "Needs people and distrusts them in equal measure. Socially smooth, privately spiralling. The warmth is real but the stability underneath it is not.",
    "ESTJ+disorganised": "Attempts to manage feelings like tasks. When that fails, the response is either shutdown or eruption. Competence masks a deep fear of being out of control.",
    "ISFP+disorganised": "Sensitivity without a stable container. Feels everything at full volume with no reliable way to regulate. Beauty and pain are permanently tangled.",
    "ISTP+disorganised": "Appears calm, internally fragmented. The independence is partly real and partly a defence against unpredictable attachment. Shuts down first, processes later — if at all.",
    "ESFP+disorganised": "The performance covers the fracture. High highs and devastating lows with no middle ground. Needs the room's energy but can't trust it won't turn.",
    "ESTP+disorganised": "Action replaces processing. Moves fast to avoid sitting with the contradiction. Intimacy triggers fight-or-flight, and they've gotten good at disguising which one fires.",
}

def _get_type_description(mbti: str, attachment: str) -> str:
    """Get the specific MBTI+attachment type description for prompt injection."""
    key = f"{mbti.upper()}+{attachment.lower()}"
    desc = _TYPE_DESCRIPTIONS.get(key)
    if desc:
        return f"**{mbti} + {attachment}**: {desc}"
    return f"**{mbti} + {attachment}**: Write a psychologically deep, specific profile for this combination based on your knowledge of {mbti} cognitive functions and {attachment} attachment theory."


async def generate_profile(
    mbti: str,
    attachment: str,
    gender: str,
    age_band: str,
    rel_history: str,
    current_status: str,
    emotion: str,
    lang: str,
    quiz_answers: list = None,
    include_love_letter: bool = True,
) -> dict:
    """Generate a personal profile using AI (primary or secondary provider).

    Blocks until API responds (up to 90s timeout).
    Falls back to generic content on failure.
    """
    # Check if ALL providers are over their daily limits (chain handles per-provider skipping)
    over_limit = await check_gpt_daily_limit("global")
    if over_limit:
        logger.warning("Global AI daily limit exceeded, returning fallback profile")
        from app.gpt import get_fallback_profile
        return get_fallback_profile(lang)

    LANG_FULL = {"en": "English", "ru": "Russian", "zh": "Chinese (Simplified)"}
    quiz_text = _format_quiz_answers(quiz_answers) if quiz_answers else "  (no raw answers available)"

    prompt_template = PROFILE_PROMPT if include_love_letter else PROFILE_CORE_PROMPT
    prompt = prompt_template.format(
        mbti=mbti,
        attachment=attachment,
        gender=gender,
        age_band=age_band,
        rel_history=rel_history,
        current_status=current_status,
        emotion=emotion,
        lang=lang,
        lang_full=LANG_FULL.get(lang, "English"),
        quiz_text=quiz_text,
        type_description=_get_type_description(mbti, attachment),
    )

    async with _semaphore_primary:
        for attempt in range(3):
            try:
                parsed = await _stream_chat_json(prompt, max_tokens=1200, timeout_s=45.0)
                if include_love_letter:
                    validated = GPTProfileOutput(**parsed)
                else:
                    validated = GPTProfileCoreOutput(**parsed)

                logger.info(f"Profile generated for {mbti}/{attachment}/{emotion} (attempt {attempt + 1})")
                return validated.model_dump()

            except asyncio.TimeoutError:
                logger.error(f"AI profile generation timed out (attempt {attempt + 1}/3)")
            except json.JSONDecodeError as e:
                logger.error(f"AI API returned invalid JSON (attempt {attempt + 1}/3): {e}")
            except Exception as e:
                logger.error(f"AI profile generation failed (attempt {attempt + 1}/3): {e}")

            if attempt < 2:
                await asyncio.sleep(1)

    logger.error("All AI profile attempts failed, returning fallback")
    from app.gpt import get_fallback_profile
    fb = get_fallback_profile(lang)
    if not include_love_letter:
        fb.pop("love_letter", None)
    return fb


# ─── Compat Report Generation ───────────────────────────────────────────────

COMPAT_PROMPT = """You are writing a compatibility report for two people. This is a PAID product — the content must feel worth paying for.

⚠️⚠️⚠️ LANGUAGE RULE: You MUST write ALL output in {lang_full}. NOT English. {lang_full} ONLY. Every single field. If lang is "zh", write Chinese. If lang is "ru", write Russian. This is non-negotiable.

══════════════════════════════
THE TWO PEOPLE
══════════════════════════════

PERSON A ({mbti_a} + {attachment_a}):
- Gender: {gender_a}, Age: {age_band_a}
- Relationship history: {rel_history_a}
- Status: {current_status_a}
- Radar: depth={depth_a} | heat={heat_a} | guard={guard_a} | heal={heal_a} | read={read_a}

PERSON B ({mbti_b} + {attachment_b}):
- Gender: {gender_b}, Age: {age_band_b}
- Relationship history: {rel_history_b}
- Status: {current_status_b}
- Radar: depth={depth_b} | heat={heat_b} | guard={guard_b} | heal={heal_b} | read={read_b}

══════════════════════════════
ANALYSIS: MBTI × ATTACHMENT DYNAMICS
══════════════════════════════

⛔ NEVER mention quiz, test, or answers. Write purely from type psychology.
Focus on the TYPE COMBINATION dynamics:

**MBTI Cognitive Function Compatibility:**
- NF + NF: Deep emotional resonance, both speak the language of feelings, but can spiral into overthinking together
- NT + NF: The thinker and the feeler — one brings logic, the other brings warmth. Complementary but can frustrate each other
- NT + NT: Intellectual equals who may forget emotions exist. Brilliant together, cold to outsiders
- SP + NF: The experiencer and the dreamer — exciting chemistry but different time horizons. SP lives now, NF lives in possibility
- SJ + NF: The steady one and the idealist — one builds the structure, the other fills it with meaning
- SP + SP: Adventure partners who may never settle down. Fun until someone needs stability
- SJ + SJ: Reliable, committed, may bore each other to death. Stability without spark

**Attachment Pairing Dynamics:**
- secure + secure: The gold standard. Both can be vulnerable. Rare and beautiful.
- secure + anxious: The secure one can heal the anxious one IF they have patience. The anxious one brings intensity the secure one secretly needs.
- secure + avoidant: Possible but exhausting. The secure one keeps reaching, the avoidant keeps retreating. Works if avoidant does the inner work.
- anxious + anxious: Emotional rollercoaster. Intense highs, devastating lows. Both need reassurance neither can consistently give.
- anxious + avoidant: THE classic toxic loop. One chases, one runs. Addictive but destructive unless both grow.
- avoidant + avoidant: Two islands. Comfortable distance but zero depth. They'll coexist but never truly merge.

**Radar Dynamics:**
- Both high depth: emotional intensity amplified — they'll feel everything x2
- Heat mismatch: pursuit-distance dynamic (high heat chases, low heat retreats)
- Both high guard: two fortresses, no bridge. Stalemate.
- Heal mismatch: one recovers fast, other holds grudges. Arguments have different lifespans.

══════════════════════════════
WHAT MAKES THIS WORTH $1
══════════════════════════════

The report must include:
1. **A vivid relationship personality** — not generic "you complement each other" but specific dynamics
2. **Real scenarios** — things that WILL happen with these two types together
3. **Actionable advice** — not therapy-speak, but friend-talk
4. **A letter** that makes them feel understood as a couple
5. **Pairing name** — a creative name for their dynamic (in {lang_full})
6. **Viral hooks** — at least 2 short lines people want to screenshot/send to friends

══════════════════════════════
OUTPUT — JSON (all in {lang_full}!)
══════════════════════════════

{{
  "pairing_name": "A creative 2-4 word name for this pair's dynamic. In {lang_full}. Examples (en): 'The Slow Burn', 'Storm Meets Anchor', 'Two Overthinkers'. Examples (zh): '暴风与港湾', '两个想太多的人', '互相治愈型'. Examples (ru): 'Шторм и Якорь', 'Два перфекциониста', 'Огонь и Лёд'.",

  "core_energy": "Max 180 chars. 2-3 sentences about their dynamic. Vivid and specific to {mbti_a}+{attachment_a} × {mbti_b}+{attachment_b}. NOT generic. In {lang_full}.",

  "growth_edges": [
    {{"title": "1-2 words ONLY, max 12 chars. Scene label (e.g. 'SILENCE', '沉默', 'МОЛЧАНИЕ'). In {lang_full}.", "trigger": "ONE sentence, max 120 chars. A vivid SCENE that will happen with these types. In {lang_full}.", "suggestion": "ONE sentence, max 100 chars. Friend advice, not therapy. In {lang_full}."}},
    {{"title": "1-2 words, max 12 chars. In {lang_full}.", "trigger": "ONE sentence, max 120 chars. Another friction point. In {lang_full}.", "suggestion": "ONE sentence, max 100 chars. In {lang_full}."}},
    {{"title": "1-2 words, max 12 chars. In {lang_full}.", "trigger": "ONE sentence, max 120 chars. A third growth edge. In {lang_full}.", "suggestion": "ONE sentence, max 100 chars. In {lang_full}."}}
  ],

  "love_languages": {{
    "person_a": "ONE sentence, max 100 chars. How {mbti_a}+{attachment_a} shows love. In {lang_full}.",
    "person_b": "ONE sentence, max 100 chars. How {mbti_b}+{attachment_b} shows love. In {lang_full}.",
    "match_note": "ONE sentence, max 100 chars. Do their love languages sync or clash? In {lang_full}."
  }},

  "letter": "Max 550 chars. EXACTLY 2 paragraphs separated by \\n\\n. ALL in {lang_full}. Do NOT write 3+ paragraphs.\\nPara 1: What each person brings + their blind spot.\\nPara 2: Best thing they have, biggest threat, one screenshot-worthy line.",

  "tags": ["EXACTLY 3 tags from: complementary, mirror, push-pull, slow-burn, intense, stable, chaotic, healing, challenging, intellectual, passionate, grounding, adventurous, complicated. Pick the 3 most accurate."],

  "dimensions": {{
    "chemistry": "INTEGER between 35 and 95. Raw number only, no quotes. 🔥 Spark intensity.",
    "emotional_sync": "INTEGER between 35 and 95. Raw number only. 🌊 Emotional wavelength alignment.",
    "resonance": "INTEGER between 35 and 95. Raw number only. 💫 Soul-level connection.",
    "synergy": "INTEGER between 35 and 95. Raw number only. 🤝 Practical life-building potential."
  }},

  "peak_duration_days": "INTEGER only (no quotes). Days of emotional peak. Most pairs: 7-90. Secure+secure: 365+. Anxious+avoidant: 7-21.",

  "peak_comment": "ONE sentence, max 80 chars. Blunt or bittersweet. In {lang_full}."
}}

══════════════════════════════
TONE CALIBRATION
══════════════════════════════

❌ TOO GENERIC (reject):
  core_energy: "You two complement each other well and have strong potential."
  growth_edges trigger: "Sometimes you may have different communication styles."

✅ CORRECT (aim for this):
  core_energy: "One of you reaches faster, the other protects harder. You're triggering different panic buttons."
  growth_edges trigger: "They go quiet after a fight. You read silence as abandonment. They meant 'processing'."

This is a PAID report. Generic = refund request. Specific = screenshot to friends.

══════════════════════════════
FINAL REMINDER
══════════════════════════════

Return ONLY the JSON object. No markdown fences. No text before or after.
Start with {{ and end with }}.
Exactly 3 items in growth_edges. Exactly 3 items in tags.
dimensions values must be integers (not strings). peak_duration_days must be an integer.
All field names must match exactly as shown (snake_case)."""


async def generate_compat_report(
    profile_a: dict,
    profile_b: dict,
    radar_a: dict,
    radar_b: dict,
    lang: str,
    quiz_answers_a: list = None,  # kept for caller compat, not used in prompt
    quiz_answers_b: list = None,  # kept for caller compat, not used in prompt
) -> dict:
    """Generate a compatibility report using AI (primary or secondary provider).

    Args:
        profile_a: Person A's profile data
        profile_b: Person B's profile data
        radar_a: Person A's radar values
        radar_b: Person B's radar values
        lang: Report language

    Returns:
        Dict matching GPTCompatOutput schema
    """
    over_limit = await check_gpt_daily_limit("global")
    if over_limit:
        logger.warning(f"Global AI daily limit exceeded, returning fallback compat for lang={lang}")
        from app.gpt import get_fallback_compat
        return get_fallback_compat(lang)

    LANG_FULL = {"en": "English", "ru": "Russian", "zh": "Chinese (Simplified)"}

    prompt = COMPAT_PROMPT.format(
        lang_full=LANG_FULL.get(lang, "English"),
        mbti_a=profile_a.get('mbti', 'INFP'),
        attachment_a=profile_a.get('attachment', 'secure'),
        gender_a=profile_a.get('gender', 'other'),
        age_band_a=profile_a.get('age_band', '25_32'),
        rel_history_a=profile_a.get('rel_history', 'one_two'),
        current_status_a=profile_a.get('current_status', 'single'),
        depth_a=radar_a.get('depth', 0.5),
        heat_a=radar_a.get('heat', 0.5),
        guard_a=radar_a.get('guard', 0.5),
        heal_a=radar_a.get('heal', 0.5),
        read_a=radar_a.get('read_score', 0.5),
        mbti_b=profile_b.get('mbti', 'ENFJ'),
        attachment_b=profile_b.get('attachment', 'secure'),
        gender_b=profile_b.get('gender', 'other'),
        age_band_b=profile_b.get('age_band', '25_32'),
        rel_history_b=profile_b.get('rel_history', 'one_two'),
        current_status_b=profile_b.get('current_status', 'single'),
        depth_b=radar_b.get('depth', 0.5),
        heat_b=radar_b.get('heat', 0.5),
        guard_b=radar_b.get('guard', 0.5),
        heal_b=radar_b.get('heal', 0.5),
        read_b=radar_b.get('read_score', 0.5),
        lang=lang,
    )

    async with _semaphore_primary:
        for attempt in range(3):
            try:
                parsed = await _stream_chat_json(prompt, max_tokens=2000, timeout_s=50.0)
                validated = GPTCompatOutput(**parsed)

                logger.info(f"Compat report generated (attempt {attempt + 1})")
                return validated.model_dump()

            except asyncio.TimeoutError:
                logger.error(f"AI compat generation timed out (attempt {attempt + 1}/3)")
            except json.JSONDecodeError as e:
                logger.error(f"AI API returned invalid JSON (attempt {attempt + 1}/3): {e}")
            except Exception as e:
                logger.error(f"AI compat generation failed (attempt {attempt + 1}/3): {e}")

            if attempt < 2:
                await asyncio.sleep(1)

    logger.error(f"All AI compat attempts failed for lang={lang}, returning localized fallback")
    from app.gpt import get_fallback_compat
    return get_fallback_compat(lang)
