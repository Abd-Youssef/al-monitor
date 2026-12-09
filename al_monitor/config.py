from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from dotenv import load_dotenv


def _bool(value: Optional[str], default: bool = False) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on", "oui"}


def _int(value: Optional[str], default: int) -> int:
    if value is None or value.strip() == "":
        return default
    return int(value)


def _float(value: Optional[str]) -> Optional[float]:
    if value is None or value.strip() == "":
        return None
    return float(value.replace(",", "."))


def _list(value: Optional[str]) -> List[str]:
    if not value:
        return []
    return [v.strip() for v in value.replace(";", ",").split(",") if v.strip()]


@dataclass
class Config:
    email: str
    password: str
    telegram_bot_token: str
    telegram_chat_id: str

    site_url: str = "https://logement-actionlogement.fr"
    api_url: str = "https://api.logement-actionlogement.fr/api/v1"

    # Search filters (same as on https://logement-actionlogement.fr/search)
    # Each entry: city name ("Lyon"), postcode ("92100") or INSEE code ("insee:69123")
    municipalities: List[str] = field(default_factory=list)
    radius_km: int = 5
    max_rent: Optional[float] = None
    typologies: List[str] = field(default_factory=list)  # C, T1, T2, T3, T4, T5, T6
    products: List[str] = field(default_factory=list)  # PERN (pérenne), TEMP (temporaire)
    min_surface: Optional[float] = None  # client-side only

    use_connected_search: bool = True
    check_interval_seconds: int = 300
    jitter_seconds: int = 20
    page_size: int = 50
    max_pages: int = 5
    notify_on_first_run: bool = False

    headless: bool = True
    browser_channel: str = ""  # "" = Chromium Playwright, "chrome" = Google Chrome installé
    alert_after_failures: int = 3
    page_timeout_ms: int = 45_000
    data_dir: Path = Path("data")
    log_level: str = "INFO"

    @property
    def search_url(self) -> str:
        return f"{self.site_url}/search"

    @property
    def offer_url_template(self) -> str:
        return f"{self.site_url}/search/detail/{{id}}"

    @property
    def state_file(self) -> Path:
        return self.data_dir / "session_state.json"

    @property
    def db_file(self) -> Path:
        return self.data_dir / "offers.sqlite3"

    @property
    def debug_dir(self) -> Path:
        return self.data_dir / "debug"

    @classmethod
    def from_env(cls, env_file: Optional[str] = None) -> "Config":
        load_dotenv(env_file or ".env")
        e = os.environ.get
        missing = [k for k in ("AL_EMAIL", "AL_PASSWORD", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID") if not e(k)]
        if missing:
            raise ValueError(f"Variables d'environnement manquantes : {', '.join(missing)}")

        cfg = cls(
            email=e("AL_EMAIL", ""),
            password=e("AL_PASSWORD", ""),
            telegram_bot_token=e("TELEGRAM_BOT_TOKEN", ""),
            telegram_chat_id=e("TELEGRAM_CHAT_ID", ""),
        )
        cfg.site_url = e("AL_SITE_URL", cfg.site_url).rstrip("/")
        cfg.api_url = e("AL_API_URL", cfg.api_url).rstrip("/")
        cfg.municipalities = _list(e("SEARCH_MUNICIPALITIES"))
        cfg.radius_km = _int(e("SEARCH_RADIUS_KM"), cfg.radius_km)
        cfg.max_rent = _float(e("SEARCH_MAX_RENT"))
        cfg.typologies = [t.upper() for t in _list(e("SEARCH_TYPOLOGIES"))]
        cfg.products = [p.upper() for p in _list(e("SEARCH_PRODUCTS"))]
        cfg.min_surface = _float(e("FILTER_MIN_SURFACE"))
        cfg.use_connected_search = _bool(e("USE_CONNECTED_SEARCH"), cfg.use_connected_search)
        cfg.check_interval_seconds = _int(e("CHECK_INTERVAL_SECONDS"), cfg.check_interval_seconds)
        cfg.jitter_seconds = _int(e("JITTER_SECONDS"), cfg.jitter_seconds)
        cfg.page_size = _int(e("PAGE_SIZE"), cfg.page_size)
        cfg.max_pages = max(1, _int(e("MAX_PAGES"), cfg.max_pages))
        cfg.notify_on_first_run = _bool(e("NOTIFY_ON_FIRST_RUN"), cfg.notify_on_first_run)
        cfg.headless = _bool(e("HEADLESS"), cfg.headless)
        cfg.browser_channel = e("BROWSER_CHANNEL", cfg.browser_channel).strip()
        cfg.alert_after_failures = _int(e("ALERT_AFTER_FAILURES"), cfg.alert_after_failures)
        cfg.page_timeout_ms = _int(e("PAGE_TIMEOUT_MS"), cfg.page_timeout_ms)
        cfg.data_dir = Path(e("DATA_DIR", str(cfg.data_dir)))
        cfg.log_level = e("LOG_LEVEL", cfg.log_level).upper()

        if cfg.check_interval_seconds < 60:
            raise ValueError("CHECK_INTERVAL_SECONDS doit être >= 60 pour ne pas surcharger le site.")
        valid_typo = {"C", "T1", "T2", "T3", "T4", "T5", "T6"}
        bad = [t for t in cfg.typologies if t not in valid_typo]
        if bad:
            raise ValueError(f"SEARCH_TYPOLOGIES invalides : {bad} (valeurs possibles : {sorted(valid_typo)})")
        return cfg
