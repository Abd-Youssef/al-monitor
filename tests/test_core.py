from pathlib import Path
from unittest.mock import MagicMock

import pytest

from al_monitor.config import Config
from al_monitor.models import offers_from_payload
from al_monitor.monitor import process_offers
from al_monitor.notifier import TelegramNotifier, format_offer
from al_monitor.storage import OfferStore

TPL = "https://logement-actionlogement.fr/search/detail/{id}"


def api_offer(guid, city="Lyon 3e Arrondissement", postcode="69003", typo="T2", area=45.0, rent=650.5):
    return {
        "id": 1, "guid": guid,
        "residency": {"name": "RESIDENCE LES LILAS", "type": {"label": "Logement familial"}},
        "lodging": {
            "lodgingCategory": {"code": "A", "label": "Appartement"},
            "lodgingTypology": {"code": typo, "label": typo, "commercialLabel": typo},
            "area": area,
            "municipality": {"postcode": postcode, "code": "69383", "name": city},
        },
        "totalRentAmountBaseBound": rent,
        "startDateOfPublication": "2026-12-01",
    }


def payload(*guids):
    return {"code": "DEM21", "data": [api_offer(g) for g in guids], "totalPages": 1, "totalSize": len(guids)}


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    return Config(email="a", password="b", telegram_bot_token="t", telegram_chat_id="c", data_dir=tmp_path)


@pytest.fixture
def store(cfg):
    s = OfferStore(cfg.db_file)
    yield s
    s.close()


def test_parse_offers_overview_item():
    o = offers_from_payload(payload("g1"), TPL)[0]
    assert o.id == "g1"
    assert o.title == "Appartement T2 - Lyon 3e Arrondissement · Residence Les Lilas"
    assert o.city == "Lyon 3e Arrondissement (69003)"
    assert o.housing_type == "Appartement T2 (Logement familial)"
    assert o.surface == 45.0 and o.rent == 650.5
    assert o.url == "https://logement-actionlogement.fr/search/detail/g1"


def test_parse_tolerates_missing_fields():
    o = offers_from_payload({"data": [{"guid": "x"}]}, TPL)[0]
    assert o.city == "N/C" and o.surface is None and o.rent is None
    assert offers_from_payload({"data": None}, TPL) == []


def test_format_offer_contains_all_fields_and_escapes():
    o = offers_from_payload(payload("g1"), TPL)[0]
    o.title = "<b>A</b> & B"
    msg = format_offer(o)
    assert "&lt;b&gt;A&lt;/b&gt; &amp; B" in msg
    for part in ("Lyon 3e Arrondissement (69003)", "Appartement T2", "45 m²", "650.50 € CC",
                 'href="https://logement-actionlogement.fr/search/detail/g1"'):
        assert part in msg


def test_first_run_baseline_then_only_new_offers_notified(cfg, store):
    notifier = MagicMock(spec=TelegramNotifier)
    notifier.notify_offer.return_value = True
    notifier.send.return_value = True

    assert process_offers(offers_from_payload(payload("a", "b"), TPL), cfg, store, notifier) == []
    sent = process_offers(offers_from_payload(payload("a", "b", "c"), TPL), cfg, store, notifier)
    assert [o.id for o in sent] == ["c"]
    assert process_offers(offers_from_payload(payload("a", "b", "c"), TPL), cfg, store, notifier) == []
    assert notifier.notify_offer.call_count == 1


def test_notify_on_first_run(cfg, store):
    cfg.notify_on_first_run = True
    notifier = MagicMock(spec=TelegramNotifier)
    notifier.notify_offer.return_value = True
    assert len(process_offers(offers_from_payload(payload("a", "b"), TPL), cfg, store, notifier)) == 2


def test_failed_notification_is_retried_next_cycle(cfg, store):
    store.mark_initialized()
    notifier = MagicMock(spec=TelegramNotifier)
    notifier.notify_offer.return_value = False
    assert process_offers(offers_from_payload(payload("z"), TPL), cfg, store, notifier) == []
    notifier.notify_offer.return_value = True
    assert [o.id for o in process_offers(offers_from_payload(payload("z"), TPL), cfg, store, notifier)] == ["z"]


def test_min_surface_filter(cfg, store):
    store.mark_initialized()
    cfg.min_surface = 50
    notifier = MagicMock(spec=TelegramNotifier)
    notifier.notify_offer.return_value = True
    offers = offers_from_payload({"data": [api_offer("small", area=30), api_offer("big", area=60)]}, TPL)
    assert [o.id for o in process_offers(offers, cfg, store, notifier)] == ["big"]


def test_config_from_env(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("AL_EMAIL=e\nAL_PASSWORD=p\nTELEGRAM_BOT_TOKEN=t\nTELEGRAM_CHAT_ID=c\n"
                   "SEARCH_MUNICIPALITIES=Lyon, 92100;insee:75056\nSEARCH_TYPOLOGIES=t2,T3\nSEARCH_MAX_RENT=850,5\n")
    for k in ("SEARCH_MUNICIPALITIES", "SEARCH_TYPOLOGIES", "SEARCH_MAX_RENT", "AL_EMAIL"):
        monkeypatch.delenv(k, raising=False)
    cfg = Config.from_env(str(env))
    assert cfg.municipalities == ["Lyon", "92100", "insee:75056"]
    assert cfg.typologies == ["T2", "T3"] and cfg.max_rent == 850.5
    assert cfg.check_interval_seconds == 300


def test_telegram_retry_on_rate_limit(monkeypatch):
    n = TelegramNotifier("tok", "chat")
    monkeypatch.setattr("al_monitor.notifier.time.sleep", lambda s: None)
    r429 = MagicMock(status_code=429)
    r429.json.return_value = {"parameters": {"retry_after": 1}}
    n.session.post = MagicMock(side_effect=[r429, MagicMock(status_code=200)])
    assert n.send("hi") is True and n.session.post.call_count == 2


def test_run_once_counts_failures_and_alerts(cfg):
    import logging
    from al_monitor.__main__ import _run_once
    from al_monitor.monitor import Monitor

    cfg.alert_after_failures = 2

    def make(fail):
        m = Monitor(cfg)
        m.scraper = MagicMock()
        m.scraper.fetch_offers.side_effect = RuntimeError("boom") if fail else None
        m.scraper.fetch_offers.return_value = []
        m.notifier = MagicMock(spec=TelegramNotifier)
        m.notifier.send.return_value = True
        return m

    log = logging.getLogger("t")
    m1 = make(True)
    assert _run_once(m1, cfg, log) == 1 and not m1.notifier.send.called
    m2 = make(True)
    assert _run_once(m2, cfg, log) == 1
    assert "2 échecs" in m2.notifier.send.call_args[0][0]
    m3 = make(False)
    assert _run_once(m3, cfg, log) == 0
    assert any("rétabli" in c[0][0] for c in m3.notifier.send.call_args_list)
    s = OfferStore(cfg.db_file)
    assert s.get_meta("consecutive_failures") == "0"
    s.close()
