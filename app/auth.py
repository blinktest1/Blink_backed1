"""
Telegram WebApp HMAC-SHA256 signature verification middleware.
Verifies X-Telegram-Init-Data header on every request.

Algorithm (from Telegram docs):
1. Parse initData query string into key=value pairs
2. Extract and remove the 'hash' field
3. Sort remaining pairs alphabetically by key
4. Join with \\n to form data_check_string
5. Create secret_key = HMAC-SHA256(key="WebAppData", msg=BOT_TOKEN)
6. Verify hash == HMAC-SHA256(key=secret_key, msg=data_check_string)
"""

import hashlib
import hmac
import json
import logging
from urllib.parse import parse_qs, unquote

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

from app.config import settings

logger = logging.getLogger("blink.auth")

# Paths that skip authentication
EXEMPT_PATHS = {
    "/health",
    "/health/detailed",
    "/api/webhook/telegram",
    "/admin/regen-compat",
    "/admin/regen-profiles",
    "/admin/stats",
    "/admin/user",
    "/docs",
    "/openapi.json",
    "/redoc",
}


def verify_telegram_init_data(init_data: str, bot_token: str) -> int:
    """Verify Telegram WebApp initData HMAC signature and extract user_id.

    Args:
        init_data: The raw initData string from Telegram WebApp
        bot_token: The bot token from BotFather

    Returns:
        The authenticated user_id (int)

    Raises:
        ValueError: If verification fails or user data is missing
    """
    # Parse the query string
    parsed = parse_qs(init_data, keep_blank_values=True)

    # Extract hash
    hash_value = parsed.get("hash", [None])[0]
    if not hash_value:
        raise ValueError("Missing hash in initData")

    # Build data_check_string: all params except hash, sorted, joined by \n
    check_pairs = []
    for key, values in parsed.items():
        if key == "hash":
            continue
        # parse_qs returns lists; use the first value
        check_pairs.append(f"{key}={values[0]}")

    check_pairs.sort()
    data_check_string = "\n".join(check_pairs)

    # Create secret key: HMAC-SHA256(key="WebAppData", msg=bot_token)
    secret_key = hmac.new(
        key=b"WebAppData",
        msg=bot_token.encode("utf-8"),
        digestmod=hashlib.sha256,
    ).digest()

    # Compute expected hash
    expected_hash = hmac.new(
        key=secret_key,
        msg=data_check_string.encode("utf-8"),
        digestmod=hashlib.sha256,
    ).hexdigest()

    # Constant-time comparison
    if not hmac.compare_digest(expected_hash, hash_value):
        raise ValueError("HMAC signature verification failed")

    # Extract user_id from the 'user' field
    user_json = parsed.get("user", [None])[0]
    if not user_json:
        raise ValueError("Missing user field in initData")

    try:
        user_data = json.loads(unquote(user_json))
        user_id = user_data.get("id")
        if not user_id:
            raise ValueError("Missing id in user data")
        return int(user_id)
    except (json.JSONDecodeError, TypeError) as e:
        raise ValueError(f"Invalid user JSON in initData: {e}")


class TelegramAuthMiddleware(BaseHTTPMiddleware):
    """FastAPI middleware that verifies Telegram WebApp initData on every request.

    In development mode with SKIP_AUTH=true, bypasses verification and
    sets user_id to 99999 for testing.
    """

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint):
        """Process each request through auth verification."""
        # Skip auth for exempt paths and CORS preflight
        path = request.url.path
        if request.method == "OPTIONS":
            return await call_next(request)
        if path in EXEMPT_PATHS or path.startswith("/health") or path.startswith("/docs") or path.startswith("/redoc") or path.startswith("/admin/"):
            return await call_next(request)

        # Development mode bypass (double check: ENV must be development AND SKIP_AUTH must be true)
        if settings.ENV == "development" and settings.SKIP_AUTH.lower() == "true":
            request.state.user_id = 99999
            return await call_next(request)

        # Extract initData from header
        init_data = request.headers.get("X-Telegram-Init-Data")
        if not init_data:
            logger.warning(f"Missing X-Telegram-Init-Data header for {path}")
            return JSONResponse(
                status_code=401,
                content={"error": "unauthorized", "detail": "Missing authentication header"},
            )

        # Verify HMAC signature
        try:
            user_id = verify_telegram_init_data(init_data, settings.BOT_TOKEN)
            request.state.user_id = user_id
        except ValueError as e:
            logger.warning(f"Auth failed for {path}: {e}")
            return JSONResponse(
                status_code=401,
                content={"error": "unauthorized", "detail": str(e)},
            )

        return await call_next(request)
