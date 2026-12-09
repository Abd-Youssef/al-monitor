from __future__ import annotations

import json
import logging
import re
import time
import unicodedata
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from playwright.sync_api import (
    Browser,
    BrowserContext,
    Error as PlaywrightError,
    Locator,
    Page,
    Playwright,
    TimeoutError as PlaywrightTimeout,
    sync_playwright,
)

from .config import Config
from .models import Offer, offers_from_payload

log = logging.getLogger(__name__)

AUTH0_CACHE_PREFIX = "@@auth0spajs@@"
COOKIE_ACCEPT_RE = re.compile(r"^\s*accepter tous les cookies\s*$", re.I)
LOGIN_BUTTON_RE = re.compile(r"se connecter", re.I)
SUBMIT_SELECTORS = (
    'button[type="submit"][name="action"][value="default"]',
    'button[type="submit"][data-action-button-primary="true"]',
    'button[type="submit"]:visible',
)
LOGIN_ERROR_SELECTORS = (
    "#error-element-password",
    "#error-element-username",
    ".ulp-input-error-message",
    '[id^="error-element"]',
    ".ulp-error-info",
)
CAPTCHA_SELECTORS = ('iframe[src*="captcha"]', 'iframe[src*="challenges.cloudflare.com"]', "[data-captcha-provider]")


class SessionExpired(Exception):
    pass


class LoginError(Exception):
    pass


class SiteError(Exception):
    """Transient site/API problem (Cloudflare, 5xx, network)."""


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


class ActionLogementClient:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._pw: Optional[Playwright] = None
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self._page: Optional[Page] = None
        self._search_body: Optional[Dict[str, Any]] = None
        self._muni_cache_file = cfg.data_dir / "municipalities_cache.json"

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self.cfg.data_dir.mkdir(parents=True, exist_ok=True)
        self.cfg.debug_dir.mkdir(parents=True, exist_ok=True)
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(
            headless=self.cfg.headless,
            channel=self.cfg.browser_channel or None,
            args=["--disable-blink-features=AutomationControlled"],
        )
        # Headless Chromium advertises "HeadlessChrome", which Cloudflare tends to challenge.
        major = self._browser.version.split(".")[0]
        user_agent = (f"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
                      f"Chrome/{major}.0.0.0 Safari/537.36")
        storage_state = str(self.cfg.state_file) if self.cfg.state_file.exists() else None
        if storage_state:
            log.info("Réutilisation de la session sauvegardée (%s)", self.cfg.state_file)
        self._context = self._browser.new_context(
            storage_state=storage_state,
            user_agent=user_agent,
            locale="fr-FR",
            timezone_id="Europe/Paris",
            viewport={"width": 1366, "height": 900},
        )
        self._context.set_default_timeout(self.cfg.page_timeout_ms)
        self._page = self._context.new_page()

    def close(self) -> None:
        for closer in (
            lambda: self._context and self._context.close(),
            lambda: self._browser and self._browser.close(),
            lambda: self._pw and self._pw.stop(),
        ):
            try:
                closer()
            except Exception:
                pass
        self._pw = self._browser = self._context = self._page = None

    def restart(self) -> None:
        log.info("Redémarrage du navigateur")
        self.close()
        self.start()

    @property
    def page(self) -> Page:
        if self._page is None:
            raise RuntimeError("Client non démarré")
        return self._page

    # ------------------------------------------------------------------ helpers
    def _screenshot(self, name: str) -> None:
        path = self.cfg.debug_dir / f"{datetime.now():%Y%m%d-%H%M%S}-{name}.png"
        try:
            self.page.screenshot(path=str(path), full_page=True)
            log.info("Capture d'écran de debug : %s", path)
        except PlaywrightError:
            pass

    def _first_visible(self, selectors, timeout_ms: int = 0) -> Optional[Locator]:
        deadline = time.time() + timeout_ms / 1000
        while True:
            for sel in selectors:
                loc = self.page.locator(sel).first
                try:
                    if loc.is_visible():
                        return loc
                except PlaywrightError:
                    continue
            if time.time() >= deadline:
                return None
            self.page.wait_for_timeout(300)

    def _dismiss_cookie_banner(self) -> None:
        try:
            btn = self.page.get_by_role("button", name=COOKIE_ACCEPT_RE).locator("visible=true").first
            if btn.count():
                btn.click(timeout=3000)
        except PlaywrightError:
            pass

    def _wait_cloudflare(self, timeout_s: int = 45) -> None:
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            try:
                title = self.page.title()
            except PlaywrightError:
                title = ""
            if "just a moment" not in title.lower() and "un instant" not in title.lower():
                return
            self.page.wait_for_timeout(1000)
        self._screenshot("cloudflare")
        raise SiteError("Bloqué par la protection Cloudflare (essayez HEADLESS=false).")

    def open_site(self) -> None:
        """Load the search page (this also lets the Auth0 SPA refresh its tokens)."""
        self.page.goto(self.cfg.search_url, wait_until="domcontentloaded")
        self._wait_cloudflare()
        try:
            self.page.wait_for_load_state("networkidle", timeout=15_000)
        except PlaywrightTimeout:
            pass
        self._dismiss_cookie_banner()

    def save_session(self) -> None:
        assert self._context is not None
        self._context.storage_state(path=str(self.cfg.state_file))
        self.cfg.state_file.chmod(0o600)
        log.debug("Session sauvegardée")

    # ------------------------------------------------------------------ auth
    def access_token(self) -> Tuple[Optional[str], float]:
        """Read the Auth0 access token cached by the SPA in localStorage."""
        try:
            entries = self.page.evaluate(
                """(prefix) => Object.keys(localStorage)
                    .filter(k => k.startsWith(prefix) && !k.includes('@@user@@'))
                    .map(k => localStorage.getItem(k))""",
                AUTH0_CACHE_PREFIX,
            )
        except PlaywrightError:
            return None, 0.0
        best: Tuple[Optional[str], float] = (None, 0.0)
        for raw in entries:
            try:
                data = json.loads(raw)
            except (TypeError, ValueError):
                continue
            body = data.get("body") or {}
            token = body.get("access_token")
            expires_at = float(data.get("expiresAt") or 0)
            if token and expires_at >= best[1]:
                best = (token, expires_at)
        return best

    def has_valid_token(self) -> bool:
        token, expires_at = self.access_token()
        return bool(token) and expires_at > time.time() + 60

    def _on_auth_page(self) -> bool:
        return "/u/login" in self.page.url or "authentification." in self.page.url

    def clear_tokens(self) -> None:
        """Drop the cached Auth0 tokens so that the site shows the login button again."""
        try:
            self.page.evaluate(
                """(prefix) => Object.keys(localStorage).filter(k => k.startsWith(prefix))
                    .forEach(k => localStorage.removeItem(k))""",
                AUTH0_CACHE_PREFIX,
            )
        except PlaywrightError:
            pass

    def login(self, force: bool = False) -> None:
        log.info("Connexion au compte Action Logement…")
        page = self.page
        if force:
            if not page.url.startswith(self.cfg.site_url):
                self.open_site()
            self.clear_tokens()
            self.open_site()
        elif not page.url.startswith(self.cfg.site_url):
            self.open_site()
        try:
            btn = page.locator("#login-button:visible").or_(
                page.locator("button:visible", has_text=LOGIN_BUTTON_RE)).first
            btn.click(timeout=15_000)
        except PlaywrightError as exc:
            if self.has_valid_token():
                log.info("Déjà connecté")
                return
            self._screenshot("login-button-not-found")
            raise LoginError(f"Bouton « Se connecter » introuvable : {exc}") from exc

        try:
            page.wait_for_url(re.compile(r".*/u/login.*|.*authentification\..*"), timeout=30_000)
        except PlaywrightTimeout:
            if self.has_valid_token():
                self.save_session()
                return
            self._screenshot("login-redirect")
            raise LoginError("Redirection vers la page d'authentification non effectuée.")
        self._wait_cloudflare()

        username = self._first_visible(('input#username', 'input[name="username"]', 'input[type="email"]'), 20_000)
        if username is None:
            self._raise_login_error("login-form-not-found", "Champ identifiant introuvable.")
        username.fill(self.cfg.email)

        password = self._first_visible(('input[name="password"]', 'input[type="password"]'))
        if password is None:  # identifier-first flow: submit email, then password page
            self._submit()
            password = self._first_visible(('input[name="password"]', 'input[type="password"]'), 20_000)
            if password is None:
                self._raise_login_error("password-not-found", "Champ mot de passe introuvable.")
        password.fill(self.cfg.password)
        self._submit()

        deadline = time.time() + 45
        while time.time() < deadline:
            page.wait_for_timeout(1000)
            if page.url.startswith(self.cfg.site_url) and self.has_valid_token():
                break
            if self._on_auth_page() and self._first_visible(LOGIN_ERROR_SELECTORS):
                self._raise_login_error("login-failed", "Identifiants refusés.")
        else:
            self._raise_login_error("login-timeout", "Connexion non aboutie (MFA, captcha ou consentement requis ?).")

        self._dismiss_cookie_banner()
        self.save_session()
        log.info("Connexion réussie, session sauvegardée")

    def _submit(self) -> None:
        btn = self._first_visible(SUBMIT_SELECTORS, 5000)
        if btn is None:
            self.page.keyboard.press("Enter")
        else:
            btn.click()

    def _raise_login_error(self, shot: str, message: str) -> None:
        details = ""
        err = self._first_visible(LOGIN_ERROR_SELECTORS)
        if err is not None:
            try:
                details = f" Message du site : {err.inner_text().strip()}"
            except PlaywrightError:
                pass
        if self._first_visible(CAPTCHA_SELECTORS):
            details += " Un captcha est présent : lancez `python -m al_monitor --setup` pour vous connecter manuellement."
        self._screenshot(shot)
        raise LoginError(message + details)

    def ensure_logged_in(self) -> None:
        self.open_site()
        if self.has_valid_token():
            return
        # Give the SPA a moment to refresh the token with its refresh token
        for _ in range(5):
            self.page.wait_for_timeout(1000)
            if self.has_valid_token():
                return
        log.info("Pas de session valide")
        self.login()

    # ------------------------------------------------------------------ API
    def _api(self, method: str, path: str, body: Any = None, token: Optional[str] = None) -> Tuple[int, Any]:
        url = f"{self.cfg.api_url}{path}"
        try:
            status, text = self.page.evaluate(
                """async ([url, method, body, token]) => {
                    const headers = {'Accept': 'application/json, text/plain, */*'};
                    if (body !== null) headers['Content-Type'] = 'application/json';
                    if (token) headers['Authorization'] = 'Bearer ' + token;
                    const r = await fetch(url, {method, headers, body: body === null ? undefined : JSON.stringify(body)});
                    return [r.status, await r.text()];
                }""",
                [url, method, body, token],
            )
        except PlaywrightError as exc:
            raise SiteError(f"Erreur réseau sur {path} : {exc}") from exc
        try:
            data = json.loads(text) if text else None
        except ValueError:
            data = text
        return status, data

    def _load_muni_cache(self) -> Dict[str, Any]:
        try:
            return json.loads(self._muni_cache_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def resolve_municipality(self, query: str) -> Dict[str, str]:
        q = query.strip()
        m = re.fullmatch(r"insee:(\w{5})(?::(\d{5}))?", q, re.I)
        if m:
            return {"code": m.group(1), "postcode": m.group(2) or ""}

        cache = self._load_muni_cache()
        if q.lower() in cache:
            return cache[q.lower()]

        param = f"codePostal={q}" if re.fullmatch(r"\d{5}", q) else f"nom={q}"
        status, data = self._api("GET", f"/geo/communes?type=commune-actuelle&{param}&limit=20")
        if status != 200 or not isinstance(data, list) or not data:
            raise ValueError(f"Commune introuvable : {query!r}")
        exact = [c for c in data if _normalize(c.get("nom", "")) == _normalize(q)]
        commune = (exact or data)[0]
        postcodes = commune.get("codesPostaux") or [""]
        postcode = q if q in postcodes else postcodes[0]
        result = {"code": commune["code"], "postcode": postcode}
        log.info("Commune %r → %s (%s, %s)", query, commune.get("nom"), result["code"], result["postcode"])

        cache[q.lower()] = result
        self._muni_cache_file.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
        return result

    def build_search_body(self) -> Dict[str, Any]:
        if self._search_body is not None:
            return self._search_body
        product_guids: List[str] = []
        if self.cfg.products:
            status, data = self._api("GET", "/demands/public/products")
            products = (data or {}).get("data") or [] if isinstance(data, dict) else []
            by_code = {p.get("code", "").upper(): p.get("guid") for p in products}
            unknown = [c for c in self.cfg.products if c not in by_code]
            if status != 200 or unknown:
                raise ValueError(f"SEARCH_PRODUCTS inconnus : {unknown} (disponibles : {sorted(by_code)})")
            product_guids = [by_code[c] for c in self.cfg.products]

        self._search_body = {
            "municipalities": [self.resolve_municipality(m) for m in self.cfg.municipalities],
            "searchRadiusInKm": self.cfg.radius_km,
            "maxRent": self.cfg.max_rent,
            "typologyCodes": self.cfg.typologies,
            "productGuids": product_guids,
        }
        log.info("Critères de recherche : %s", json.dumps(self._search_body, ensure_ascii=False))
        return self._search_body

    def _search_page(self, page_index: int, token: Optional[str]) -> Dict[str, Any]:
        endpoint = "/demands/offers-overview" if token else "/demands/public/offers-overview"
        query = f"?size={self.cfg.page_size}&page={page_index}&sort=createdAt,desc"
        status, data = self._api("POST", endpoint + query, self.build_search_body(), token)
        if status == 401:
            raise SessionExpired("Session expirée (HTTP 401)")
        if status == 200 and isinstance(data, dict):
            return data
        if status in (403, 429) or status >= 500 or not isinstance(data, dict):
            raise SiteError(f"Réponse inattendue de l'API ({status})")
        raise ValueError(f"Recherche refusée par l'API ({status}) : {str(data)[:300]}")

    def fetch_offers(self) -> List[Offer]:
        self.ensure_logged_in()
        token = None
        if self.cfg.use_connected_search:
            token, _ = self.access_token()
            if not token:
                raise SessionExpired("Token absent après connexion")

        offers: Dict[str, Offer] = {}
        for page_index in range(self.cfg.max_pages):
            try:
                data = self._search_page(page_index, token)
            except ValueError as exc:
                if not token:
                    raise
                log.warning("Recherche connectée impossible (%s) → recherche publique", exc)
                token = None
                data = self._search_page(page_index, None)
            for o in offers_from_payload(data, self.cfg.offer_url_template):
                offers.setdefault(o.id, o)
            total_pages = int(data.get("totalPages") or 0)
            if page_index + 1 >= total_pages:
                break

        log.debug("%d offre(s) récupérée(s) (total annoncé : %s)", len(offers), data.get("totalSize"))
        self.save_session()
        return list(offers.values())
