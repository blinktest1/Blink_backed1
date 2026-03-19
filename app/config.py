"""
Application configuration loaded from environment variables.
Uses pydantic-settings for validation and type coercion.
"""

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """All application settings sourced from environment variables."""

    # PostgreSQL connection string
    DATABASE_URL: str = "postgresql://blink:blink@localhost:5432/blink"

    # Redis connection string
    REDIS_URL: str = "redis://localhost:6379/0"

    # OpenAI API key (legacy, kept for compatibility)
    OPENAI_API_KEY: str = ""

    # ─── AI Provider Chain (priority order: GPT → Gemini → OpenRouter) ──────
    # Provider 1 (primary): OpenClaw — GPT models
    OPENCLAW_API_BASE_URL: str = ""
    OPENCLAW_API_KEY: str = ""
    OPENCLAW_MODEL: str = "gpt-5.4"

    # Provider 2 (secondary): PackyAPI — Gemini models
    PACKY_API_BASE_URL: str = "https://www.packyapi.com"
    PACKY_API_KEY: str = ""
    PACKY_MODEL: str = "gemini-2.5-flash"

    # Provider 3 (tertiary): OpenRouter — any model, last resort
    OPENROUTER_API_BASE_URL: str = "https://openrouter.ai/api/v1"
    OPENROUTER_API_KEY: str = ""
    OPENROUTER_MODEL: str = "openai/gpt-4.1-mini"  # GPT 4.1 mini: stable across en/ru/zh, good fallback

    # Telegram Bot token from BotFather
    BOT_TOKEN: str = ""

    # Secret used to verify Telegram webhook requests (optional, for IP-based verification)
    WEBHOOK_SECRET: str = ""

    # Separate secret for admin API access (X-Admin-Secret header)
    ADMIN_SECRET: str = ""

    # Environment: "development" or "production"
    ENV: str = "production"

    # Auth bypass for development only (requires ENV=development)
    SKIP_AUTH: str = "false"

    # Base URL for the API (used in webhook setup, invoice links, etc.)
    API_BASE_URL: str = "https://api.blink-mbti.com"

    # Mini App URL (for /start command reply button). Must be direct HTTPS web app URL, not t.me link.
    MINI_APP_URL: str = "https://blink-frontend-production.up.railway.app"

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"


settings = Settings()
