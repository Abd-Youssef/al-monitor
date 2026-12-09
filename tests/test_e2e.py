"""End-to-end tests of the Playwright client against a local fake of logement-actionlogement.fr (Auth0 + API)."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlparse

import pytest

from al_monitor.config import Config
from al_monitor.scraper import ActionLogementClient, LoginError, SessionExpired

AUTH_KEY = "@@auth0spajs@@::cid::https://api::openid profile email offline_access"

SEARCH_HTML = """<!doctype html><html><head><title>Recherchez un logement</title></head><body>
<div id="hdr"></div><script>
const hasTok = Object.keys(localStorage).some(k => k.startsWith('@@auth0spajs@@'));
document.getElementById('hdr').innerHTML = hasTok ? '<span>Mon espace</span>'
  : '<button onclick="location.href=\\'/u/login/identifier?state=x\\'">Se connecter</button>';
</script></body></html>"""

IDENTIFIER_HTML = """<!doctype html><html><head><title>Connexion</title></head><body>
<form onsubmit="event.preventDefault(); location.href='/u/login/password?u='+encodeURIComponent(document.getElementById('username').value)">
<input id="username" name="username" type="text"><button type="submit" name="action" value="default">Continuer</button></form>
</body></html>"""

PASSWORD_HTML = """<!doctype html><html><head><title>Connexion</title></head><body>
<form id="f"><input name="password" type="password"><button type="submit" name="action" value="default">Continuer</button></form>
<script>
document.getElementById('f').onsubmit = async (e) => {
  e.preventDefault();
  const u = new URLSearchParams(location.search).get('u');
  const r = await fetch('/oauth/token', {method: 'POST', body: JSON.stringify({u, p: document.querySelector('[name=password]').value})});
  if (r.ok) {
    const j = await r.json();
    localStorage.setItem('%s', JSON.stringify({body: {access_token: j.token, refresh_token: 'r'}, expiresAt: Math.floor(Date.now()/1000) + 3600}));
    location.href = '/demand';
  } else {
    document.body.insertAdjacentHTML('beforeend', '<span id="error-element-password">Mot de passe incorrect</span>');
  }
};
</script></body></html>""" % AUTH_KEY


class FakeSite:
    def __init__(self):
        self.offers = ["o1", "o2", "o3"]
        self.valid_tokens = set()
        self.logins = 0
        self.search_bodies = []

    def offer(self, guid):
        return {"guid": guid, "residency": {"name": "RES", "type": {"label": "Logement familial"}},
                "lodging": {"lodgingCategory": {"label": "Appartement"},
                            "lodgingTypology": {"code": "T3", "label": "T3", "commercialLabel": "T3"},
                            "area": 60.0, "municipality": {"name": "Lyon", "postcode": "69003", "code": "69383"}},
                "totalRentAmountBaseBound": 800.0}


def make_handler(site: FakeSite):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else (json.dumps(body) if ctype == "application/json" else body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            u = urlparse(self.path)
            if u.path.startswith("/api/v1/geo/communes"):
                q = parse_qs(u.query)
                if q.get("nom") == ["Lyon"]:
                    return self._send(200, [{"nom": "Lyon", "code": "69123", "codesPostaux": ["69001", "69002"]},
                                            {"nom": "Lyonne", "code": "03080", "codesPostaux": ["03110"]}])
                if q.get("codePostal") == ["92100"]:
                    return self._send(200, [{"nom": "Boulogne-Billancourt", "code": "92012", "codesPostaux": ["92100"]}])
                return self._send(200, [])
            html = {"/u/login/identifier": IDENTIFIER_HTML, "/u/login/password": PASSWORD_HTML}.get(u.path, SEARCH_HTML)
            return self._send(200, html, "text/html; charset=utf-8")

        def do_POST(self):
            u = urlparse(self.path)
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"null")
            if u.path == "/oauth/token":
                if body == {"u": "me@x.fr", "p": "pw"}:
                    site.logins += 1
                    tok = f"tok{site.logins}"
                    site.valid_tokens.add(tok)
                    return self._send(200, {"token": tok})
                return self._send(403, {"error": "invalid_grant"})
            if u.path == "/api/v1/demands/offers-overview":
                if self.headers.get("Authorization", "").replace("Bearer ", "") not in site.valid_tokens:
                    return self._send(401, {"code": "UNAUTHORIZED"})
                site.search_bodies.append(body)
                q = parse_qs(u.query)
                size, page = int(q["size"][0]), int(q["page"][0])
                chunk = site.offers[page * size:(page + 1) * size]
                total_pages = (len(site.offers) + size - 1) // size
                return self._send(200, {"code": "DEM21", "data": [site.offer(g) for g in chunk],
                                        "totalPages": total_pages, "totalSize": len(site.offers)})
            return self._send(404, {})
    return H


@pytest.fixture
def server():
    site = FakeSite()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(site))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield site, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def make_cfg(base, tmp_path: Path, password="pw"):
    return Config(
        email="me@x.fr", password=password, telegram_bot_token="t", telegram_chat_id="c",
        site_url=base, api_url=f"{base}/api/v1", data_dir=tmp_path, page_timeout_ms=10_000,
        municipalities=["Lyon", "92100", "insee:75056:75001"], radius_km=10, max_rent=900, typologies=["T3"],
        page_size=2,
    )


def _chromium_available():
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            p.chromium.launch().close()
        return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _chromium_available(), reason="Chromium Playwright non installé")


def test_login_search_pagination_and_session_reuse(server, tmp_path):
    site, base = server
    cfg = make_cfg(base, tmp_path)

    c = ActionLogementClient(cfg)
    c.start()
    try:
        offers = c.fetch_offers()
        assert sorted(o.id for o in offers) == ["o1", "o2", "o3"]  # 2 pages of size 2
        assert offers[0].url == f"{base}/search/detail/o1"
        assert site.logins == 1
        assert site.search_bodies[0] == {
            "municipalities": [{"code": "69123", "postcode": "69001"}, {"code": "92012", "postcode": "92100"},
                               {"code": "75056", "postcode": "75001"}],
            "searchRadiusInKm": 10, "maxRent": 900, "typologyCodes": ["T3"], "productGuids": [],
        }
        assert cfg.state_file.exists()
    finally:
        c.close()

    c = ActionLogementClient(cfg)  # fresh browser → session restored from disk
    c.start()
    try:
        site.offers.append("o4")
        assert "o4" in {o.id for o in c.fetch_offers()}
        assert site.logins == 1

        site.valid_tokens.clear()  # server-side revocation
        with pytest.raises(SessionExpired):
            c.fetch_offers()
        c.login(force=True)
        assert len(c.fetch_offers()) == 4
        assert site.logins == 2
    finally:
        c.close()


def test_expired_local_token_triggers_login(server, tmp_path):
    site, base = server
    cfg = make_cfg(base, tmp_path)
    c = ActionLogementClient(cfg)
    c.start()
    try:
        c.fetch_offers()
        c.page.evaluate("([k]) => { const v = JSON.parse(localStorage.getItem(k)); v.expiresAt = 1; "
                        "localStorage.setItem(k, JSON.stringify(v)); }", [AUTH_KEY])
        assert not c.has_valid_token()
        c.page.evaluate("([k]) => localStorage.removeItem(k)", [AUTH_KEY])
        c.fetch_offers()
        assert site.logins == 2
    finally:
        c.close()


def test_bad_credentials_raise_login_error(server, tmp_path):
    _, base = server
    c = ActionLogementClient(make_cfg(base, tmp_path, password="wrong"))
    c.start()
    try:
        with pytest.raises(LoginError, match="Mot de passe incorrect"):
            c.fetch_offers()
    finally:
        c.close()


def test_monitor_relogs_and_notifies_new_offer_once(server, tmp_path):
    from al_monitor.monitor import Monitor

    site, base = server
    m = Monitor(make_cfg(base, tmp_path))
    m.notifier = MagicMock()
    m.notifier.notify_offer.return_value = True
    m.scraper.start()
    try:
        assert m.run_once() == []  # baseline, no spam
        site.offers.append("new")
        site.valid_tokens.clear()  # session expires between cycles
        assert [o.id for o in m.run_once()] == ["new"]
        assert site.logins == 2
        assert m.run_once() == []  # no duplicate
    finally:
        m.scraper.close()
        m.store.close()
