"""
Shared Telegram Bot API helpers.
Avoids duplicating create_invoice_link across user.py and compat.py.
"""

import logging

import httpx

from app.config import settings

logger = logging.getLogger("blink.telegram_helpers")


async def create_invoice_link(title: str, description: str, payload: str, amount: int) -> str:
    """Create a Telegram Stars invoice link via Bot API.

    Args:
        title: Invoice title
        description: Invoice description
        payload: Payment payload string for webhook identification
        amount: Amount in Stars

    Returns:
        Invoice link URL string
    """
    url = f"https://api.telegram.org/bot{settings.BOT_TOKEN}/createInvoiceLink"
    data = {
        "title": title,
        "description": description,
        "payload": payload,
        "provider_token": "",
        "currency": "XTR",
        "prices": [{"label": title, "amount": amount}],
    }
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(url, json=data)
        result = resp.json()
        if not result.get("ok"):
            logger.error(f"Failed to create invoice: {result}")
            raise RuntimeError(f"Telegram API error: {result.get('description', 'Unknown error')}")
        return result["result"]
