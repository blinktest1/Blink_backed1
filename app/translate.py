"""
Lightweight AI translation for profile content.
Translates gpt_content fields when user's language differs from profile's.
Results are cached in Redis to avoid repeated API calls.
"""

import json
import logging

import httpx

from app.config import settings
from app.redis_client import get_redis as _get_redis

logger = logging.getLogger("blink.translate")

LANG_NAMES = {"en": "English", "ru": "Russian", "zh": "Chinese (Simplified)"}

# Fields to translate (flat strings)
_TEXT_FIELDS = [
    "monologue", "one_line", "description",
    "love_persona", "love_persona_sub",
    "soul_match_reason", "love_letter",
]


def _cache_key(profile_id: int, target_lang: str) -> str:
    return f"translate:{profile_id}:{target_lang}"


async def translate_gpt_content(
    gpt_data: dict,
    profile_id: int,
    source_lang: str,
    target_lang: str,
) -> dict:
    """Translate gpt_content fields to target language.

    Returns a new dict with translated fields merged over the original.
    Uses Redis cache to avoid repeated API calls.
    """
    if source_lang == target_lang:
        return gpt_data

    # Check cache
    try:
        redis = _get_redis()
    except RuntimeError:
        redis = None
    if redis:
        cached = await redis.get(_cache_key(profile_id, target_lang))
        if cached:
            try:
                translated = json.loads(cached)
                merged = {**gpt_data, **translated}
                logger.info(f"Translation cache hit for profile {profile_id} -> {target_lang}")
                return merged
            except json.JSONDecodeError:
                pass

    # Build translation payload — collect all text fields
    to_translate = {}
    for field in _TEXT_FIELDS:
        val = gpt_data.get(field)
        if val and isinstance(val, str) and val.strip():
            to_translate[field] = val

    # Strengths and blind_spots: list of {label, text}
    for list_field in ("strengths", "blind_spots"):
        items = gpt_data.get(list_field, [])
        if items and isinstance(items, list):
            for i, item in enumerate(items):
                if isinstance(item, dict):
                    if item.get("label"):
                        to_translate[f"{list_field}_{i}_label"] = item["label"]
                    if item.get("text"):
                        to_translate[f"{list_field}_{i}_text"] = item["text"]

    if not to_translate:
        return gpt_data

    target_name = LANG_NAMES.get(target_lang, "English")

    prompt = f"""Translate these JSON values to {target_name}. Keep keys as-is. Poetic, intimate tone. Return ONLY JSON.

{json.dumps(to_translate, ensure_ascii=False)}"""

    try:
        # Use the shared multi-provider streaming function
        from app.openclaw_report import _stream_chat_json_with_system
        translated_fields = await _stream_chat_json_with_system(
            system="You are a precise translator. Return only valid JSON.",
            prompt=prompt,
            max_tokens=1500,
            timeout_s=25.0,
            temperature=0.3,
        )

    except Exception as e:
        logger.warning(f"Translation failed for profile {profile_id}: {e}")
        return gpt_data

    # Reconstruct the translated gpt_data
    result = {}

    # Flat fields
    for field in _TEXT_FIELDS:
        if field in translated_fields:
            result[field] = translated_fields[field]

    # Reconstruct strengths/blind_spots
    for list_field in ("strengths", "blind_spots"):
        items = gpt_data.get(list_field, [])
        if items and isinstance(items, list):
            new_items = []
            for i, item in enumerate(items):
                if isinstance(item, dict):
                    new_item = dict(item)
                    label_key = f"{list_field}_{i}_label"
                    text_key = f"{list_field}_{i}_text"
                    if label_key in translated_fields:
                        new_item["label"] = translated_fields[label_key]
                    if text_key in translated_fields:
                        new_item["text"] = translated_fields[text_key]
                    new_items.append(new_item)
                else:
                    new_items.append(item)
            result[list_field] = new_items

    # Cache for 7 days
    if redis and result:
        try:
            await redis.set(
                _cache_key(profile_id, target_lang),
                json.dumps(result, ensure_ascii=False),
                ex=7 * 86400,
            )
            logger.info(f"Translation cached for profile {profile_id} -> {target_lang}")
        except Exception as e:
            logger.debug(f"Translation cache write failed: {e}")

    # Merge translated fields over original
    merged = {**gpt_data, **result}
    return merged
