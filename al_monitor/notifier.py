from __future__ import annotations

import html
import logging
import time
from typing import Optional

import requests

from .models import Offer

log = logging.getLogger(__name__)


def _fmt_number(value: Optional[float], suffix: str) -> str:
    if value is None:
        return "N/C"
    text = f"{value:,.0f}" if float(value).is_integer() else f"{value:,.2f}"
    return text.replace(",", " ") + suffix


def format_offer(offer: Offer) -> str:
    e = html.escape
    return (
        "🏠 <b>Nouvelle offre Action Logement</b>\n\n"
        f"<b>{e(offer.title)}</b>\n"
        f"📍 Ville : {e(offer.city)}\n"
        f"🏢 Type : {e(offer.housing_type)}\n"
        f"📐 Surface : {e(_fmt_number(offer.surface, ' m²'))}\n"
        f"💶 Loyer : {e(_fmt_number(offer.rent, ' € CC'))}\n\n"
        f'🔗 <a href="{e(offer.url, quote=True)}">Voir l\'annonce</a>'
    )


class TelegramNotifier:
    def __init__(self, bot_token: str, chat_id: str, max_retries: int = 5, timeout: int = 15):
        self.url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        self.chat_id = chat_id
        self.max_retries = max_retries
        self.timeout = timeout
        self.session = requests.Session()

    def send(self, text: str) -> bool:
        payload = {"chat_id": self.chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": False}
        delay = 2.0
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self.session.post(self.url, json=payload, timeout=self.timeout)
                if resp.status_code == 200:
                    return True
                if resp.status_code == 429:
                    retry_after = resp.json().get("parameters", {}).get("retry_after", delay)
                    log.warning("Telegram rate limit, nouvel essai dans %ss", retry_after)
                    time.sleep(float(retry_after))
                    continue
                if 400 <= resp.status_code < 500:
                    log.error("Erreur Telegram %s : %s", resp.status_code, resp.text[:300])
                    return False
                log.warning("Erreur Telegram %s (tentative %d)", resp.status_code, attempt)
            except requests.RequestException as exc:
                log.warning("Erreur réseau Telegram (tentative %d) : %s", attempt, exc)
            time.sleep(delay)
            delay = min(delay * 2, 60)
        return False

    def notify_offer(self, offer: Offer) -> bool:
        return self.send(format_offer(offer))
