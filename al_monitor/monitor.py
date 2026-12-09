from __future__ import annotations

import logging
import random
import signal
import threading
from typing import List

from playwright.sync_api import Error as PlaywrightError

from .config import Config
from .models import Offer
from .notifier import TelegramNotifier
from .scraper import ActionLogementClient, LoginError, SessionExpired, SiteError
from .storage import OfferStore

log = logging.getLogger(__name__)

RESTART_BROWSER_AFTER = 3
ALERT_AFTER_FAILURES = 5
MAX_BACKOFF_SECONDS = 30 * 60


def process_offers(offers: List[Offer], cfg: Config, store: OfferStore, notifier: TelegramNotifier) -> List[Offer]:
    """Persist offers, detect new ones and send notifications. Returns the offers notified."""
    matching = [o for o in offers if o.matches(cfg)]
    new = store.upsert(matching)
    log.info("%d offre(s) récupérée(s), %d correspondant aux critères, %d nouvelle(s)",
             len(offers), len(matching), len(new))

    if not store.is_initialized():
        store.mark_initialized()
        if not cfg.notify_on_first_run:
            store.mark_all_notified()
            notifier.send(
                f"✅ Surveillance Action Logement démarrée : {len(matching)} offre(s) existante(s) enregistrée(s). "
                "Vous serez notifié(e) des nouvelles annonces."
            )
            return []

    sent = []
    for offer in store.pending_notifications():
        if notifier.notify_offer(offer):
            store.mark_notified(offer.id)
            sent.append(offer)
            log.info("Notification envoyée : %s (%s)", offer.title, offer.url)
        else:
            log.error("Échec d'envoi pour l'offre %s, nouvel essai au prochain cycle", offer.id)
    return sent


class Monitor:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.store = OfferStore(cfg.db_file)
        self.notifier = TelegramNotifier(cfg.telegram_bot_token, cfg.telegram_chat_id)
        self.scraper = ActionLogementClient(cfg)
        self._stop = threading.Event()
        self._failures = 0
        self._alerted = False

    def stop(self, *_args) -> None:
        log.info("Arrêt demandé…")
        self._stop.set()

    def run_once(self) -> List[Offer]:
        try:
            offers = self.scraper.fetch_offers()
        except SessionExpired as exc:
            log.warning("%s → reconnexion", exc)
            self.scraper.login(force=True)
            offers = self.scraper.fetch_offers()
        return process_offers(offers, self.cfg, self.store, self.notifier)

    def _backoff(self) -> float:
        return min(60 * (2 ** (self._failures - 1)), MAX_BACKOFF_SECONDS)

    def _handle_failure(self, exc: Exception) -> float:
        self._failures += 1
        log.error("Échec du cycle (%d consécutif(s)) : %s", self._failures, exc, exc_info=log.isEnabledFor(logging.DEBUG))
        if self._failures % RESTART_BROWSER_AFTER == 0:
            try:
                self.scraper.restart()
            except Exception as restart_exc:
                log.error("Redémarrage du navigateur impossible : %s", restart_exc)
        if self._failures >= ALERT_AFTER_FAILURES and not self._alerted:
            self._alerted = self.notifier.send(
                f"⚠️ Agent Action Logement : {self._failures} échecs consécutifs.\nDernière erreur : {str(exc)[:300]}"
            )
        return self._backoff()

    def run_forever(self) -> None:
        signal.signal(signal.SIGINT, self.stop)
        signal.signal(signal.SIGTERM, self.stop)
        self.scraper.start()
        log.info("Surveillance démarrée (intervalle %ss) sur %s", self.cfg.check_interval_seconds, self.cfg.search_url)
        try:
            while not self._stop.is_set():
                try:
                    self.run_once()
                    if self._alerted:
                        self.notifier.send("✅ Agent Action Logement : fonctionnement rétabli.")
                    self._failures, self._alerted = 0, False
                    wait = self.cfg.check_interval_seconds + random.uniform(0, self.cfg.jitter_seconds)
                except (LoginError, ValueError) as exc:
                    # Bad credentials / config: retry slowly to avoid locking the account
                    wait = max(self._handle_failure(exc), 15 * 60)
                except (PlaywrightError, SessionExpired, SiteError, OSError) as exc:
                    wait = self._handle_failure(exc)
                except Exception as exc:  # keep the agent alive whatever happens
                    log.exception("Erreur inattendue")
                    wait = self._handle_failure(exc)
                log.debug("Prochaine vérification dans %.0fs", wait)
                self._stop.wait(wait)
        finally:
            self.scraper.close()
            self.store.close()
            log.info("Surveillance arrêtée")
