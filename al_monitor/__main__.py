from __future__ import annotations

import argparse
import logging
import sys

from .config import Config
from .models import Offer
from .notifier import TelegramNotifier, format_offer


def _setup_logging(level: str, cfg: Config = None) -> None:
    handlers = [logging.StreamHandler(sys.stdout)]
    if cfg is not None:
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(cfg.data_dir / "monitor.log", encoding="utf-8"))
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s - %(message)s",
        handlers=handlers,
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="al-monitor", description="Surveillance des offres logement-actionlogement.fr")
    parser.add_argument("--env", default=".env", help="Fichier de configuration (défaut: .env)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--once", action="store_true", help="Effectue une seule vérification puis quitte")
    group.add_argument("--setup", action="store_true",
                       help="Ouvre un navigateur visible pour se connecter (captcha/MFA) et sauvegarder la session")
    group.add_argument("--test-telegram", action="store_true", help="Envoie une notification de test")
    args = parser.parse_args(argv)

    try:
        cfg = Config.from_env(args.env)
    except ValueError as exc:
        print(f"Configuration invalide : {exc}", file=sys.stderr)
        return 2
    _setup_logging(cfg.log_level, cfg)
    log = logging.getLogger("al_monitor")

    if args.test_telegram:
        sample = Offer(id="test", title="Annonce de test - Paris", city="Paris (75011)",
                       housing_type="Appartement T2 (Logement familial)", surface=42.5, rent=850,
                       url=cfg.offer_url_template.format(id="test"))
        ok = TelegramNotifier(cfg.telegram_bot_token, cfg.telegram_chat_id).send(format_offer(sample))
        print("Notification envoyée ✅" if ok else "Échec de l'envoi ❌ (voir logs)")
        return 0 if ok else 1

    from .monitor import Monitor
    from .scraper import ActionLogementClient

    if args.setup:
        cfg.headless = False
        client = ActionLogementClient(cfg)
        client.start()
        try:
            client.open_site()
            if not client.has_valid_token():
                try:
                    client.login()
                except Exception as exc:
                    print(f"Connexion automatique impossible ({exc}).")
            input("\nTerminez la connexion dans le navigateur si nécessaire, puis appuyez sur Entrée… ")
            client.open_site()
            if not client.has_valid_token():
                print("Aucune session valide détectée ❌")
                return 1
            client.save_session()
            body = client.build_search_body()
            print(f"Session sauvegardée ✅ ({cfg.state_file})\nCritères : {body}")
        finally:
            client.close()
        return 0

    monitor = Monitor(cfg)
    if args.once:
        return _run_once(monitor, cfg, log)

    monitor.run_forever()
    return 0


def _run_once(monitor, cfg: Config, log: logging.Logger) -> int:
    """Single check, suited to schedulers (cron, GitHub Actions): failures are counted across runs."""
    store = monitor.store
    failures = int(store.get_meta("consecutive_failures", "0") or 0)
    try:
        monitor.scraper.start()
        sent = monitor.run_once()
        log.info("%d notification(s) envoyée(s)", len(sent))
        if failures >= cfg.alert_after_failures:
            monitor.notifier.send("✅ Agent Action Logement : fonctionnement rétabli.")
        store.set_meta("consecutive_failures", "0")
        return 0
    except Exception as exc:
        failures += 1
        store.set_meta("consecutive_failures", str(failures))
        log.exception("Échec de la vérification (%d consécutive(s))", failures)
        if failures == cfg.alert_after_failures:
            monitor.notifier.send(
                f"⚠️ Agent Action Logement : {failures} échecs consécutifs.\nDernière erreur : {str(exc)[:300]}"
            )
        return 1
    finally:
        monitor.scraper.close()
        store.close()


if __name__ == "__main__":
    sys.exit(main())
