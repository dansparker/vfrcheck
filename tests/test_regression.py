"""Regressionstests für gefundene Fehler (ohne Netzwerk)."""
import datetime as dt
import json
import sys

import numpy as np
import pytest
import requests

from vfrcheck import __main__ as main_mod
from vfrcheck import assess, notify, route, section, site, telegram_bot, verify, weather
from vfrcheck.route import DEFAULT_MINIMA, Point

UTC = dt.timezone.utc
ETA = dt.datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
GOOD = {"cloud_cover_low": 0, "cloud_cover": 0, "temperature_2m": 15, "dew_point_2m": 5, "wind_gusts_10m": 5,
        "precipitation": 0, "cape": 0}


def wx(ecmwf=(), gefs=()):
    """Künstliche Ensemble-Antwort; je Member ein dict mit Abweichungen von GOOD (None = Wert fehlt)."""
    hourly = {"time": ["2026-12-01T12:00"]}
    members = [(f"_member{i:02d}_ecmwf", {"visibility": None, **m}) for i, m in enumerate(ecmwf)]
    members += [(f"_member{i:02d}_gefs", {"cloud_cover_low": None, "visibility": 20000, **m}) for i, m in enumerate(gefs)]
    for suffix, m in members:
        for k, v in {**GOOD, **m}.items():
            hourly[k + suffix] = [v]
    return {"hourly": hourly, "elevation": 200}


def prob(*data):
    pts = [Point(f"P{i}", 48, 16, ETA, 3000, dist=i * 5.0) for i in range(len(data))]
    return assess.assess(pts, list(data), DEFAULT_MINIMA)


def test_fehlende_werte_sind_kein_gutes_wetter():
    assert prob(wx([{}] * 51))["probability"] == 100
    leer = dict.fromkeys(GOOD)
    assert prob(wx([leer] * 51))["probability"] is None  # jenseits des Vorhersagezeitraums
    # 25 schlechte Member mit Daten + 26 ohne Daten: früher zählten die leeren als gut (51 %)
    assert prob(wx([{"wind_gusts_10m": 60}] * 25 + [leer] * 26))["probability"] == 0


def test_modell_ohne_tiefe_wolken_zaehlt_nicht_als_wolkenfrei():
    tief = {"cloud_cover_low": 100, "cloud_cover": 100, "temperature_2m": 5, "dew_point_2m": 5}
    assert prob(wx([tief] * 51, [{}] * 31))["probability"] == 0


def test_sicht_wird_bewertet():
    res = prob(wx([{}] * 51, [{"visibility": 1000}] * 31))
    assert res["probability"] == 0 and res["vis_ok_pct"] == 0
    assert "Sicht < 5000 m" in res["points"][0]["reasons"]
    res = prob(wx([{}] * 51, [{"visibility": 1000}] * 10 + [{}] * 21))
    assert res["probability"] == pytest.approx(100 * 21 / 31)
    assert prob(wx([{}] * 51))["vis_ok_pct"] is None  # keine Sichtdaten -> wird als "nicht bewertet" ausgewiesen


def test_schlechte_sicht_irgendwo_auf_der_strecke():
    nebel = wx([{}] * 51, [{"visibility": 800}] * 31)
    assert prob(wx([{}] * 51, [{}] * 31), nebel)["probability"] == 0


def test_ensemble_modelle_werden_zusammengefuehrt(monkeypatch):
    def fake(url, points, params, windows=None):
        v = params["hourly"].split(",")[0]
        if params["models"].startswith("ncep") and fail:
            raise requests.ConnectionError("weg")
        return [{"hourly": {"time": ["t"], v: [1], v + "_member01": [2]}} for _ in points]
    monkeypatch.setattr(weather, "_get", fake)
    fail = False
    assert set(weather.ensemble([0])[0]["hourly"]) == {"time", "cloud_cover_low_ecmwf", "cloud_cover_low_member01_ecmwf",
                                                       "visibility_gefs", "visibility_member01_gefs"}
    fail = True  # Ausfall der Sichtdaten darf die Bewertung nicht verhindern
    assert "visibility_gefs" not in weather.ensemble([0])[0]["hourly"]


def profile(cloud, gust=5):
    z = np.array([500, 1500, 2500, 3500, 5000, 7000], dtype=float)
    return {"z": z, "cloud": np.array(cloud, dtype=float), "elev_ft": 300.0,
            "surface": {"wind_gusts_10m": gust, "precipitation": 0, "cape": 0}}


def test_icon_ohne_daten_hebt_die_wahrscheinlichkeit_nicht():
    fl = {"minima": DEFAULT_MINIMA}
    pts = [Point("A", 48, 16, ETA, 3000)]
    bad = [{"wind_gusts_10m": 60}] * 51
    for profs in ([profile([np.nan] * 6)], [None]):
        res = assess.assess(pts, [wx(bad)], DEFAULT_MINIMA)
        section.apply_icon(res, pts, profs, fl, [{}])
        assert res["probability"] == 0 and "probability_ens" not in res
    res = assess.assess(pts, [wx([{}] * 51)], DEFAULT_MINIMA)
    section.apply_icon(res, pts, [profile([0, 100, 0, 0, 0, 0])], fl, [{}])
    assert res["probability"] < 100 and not res["icon_ok"]


def test_icon_beurteilt_auch_boeen_und_sicht_bleibt_wirksam():
    """ICON prüfte früher nur Wolken und hob bei Sturm das Ergebnis um 35 Punkte an."""
    fl, pts = {"minima": DEFAULT_MINIMA}, [Point("A", 48, 16, ETA, 3000)]
    res = assess.assess(pts, [wx([{"wind_gusts_10m": 60}] * 51)], DEFAULT_MINIMA)
    section.apply_icon(res, pts, [profile([0] * 6, gust=60)], fl, [{}])
    assert res["probability"] == 0 and res["points"][0]["fail_pct"] == 100
    res = assess.assess(pts, [wx([{}] * 51, [{"visibility": 500}] * 31)], DEFAULT_MINIMA)
    section.apply_icon(res, pts, [profile([0] * 6)], fl, [{}])
    assert res["probability"] == 0  # Nebel laut GEFS: ICON hat keine Sicht und darf das nicht überstimmen


def test_kaputtes_yaml_hat_verstaendliche_meldung(tmp_path):
    (tmp_path / "k.yaml").write_text("name: [", encoding="utf-8")
    with pytest.raises(ValueError, match="kein gültiges YAML"):
        route.load_flight(tmp_path / "k.yaml")


def test_wolkenschichten_mit_luecken():
    assert section.cloud_layers(profile([np.nan, 80, 80, 0, 0, np.nan])) == [(1500.0, 3000.0, 80.0)]


def plan(path, **kw):
    d = {"name": "T", "departure": "2030-01-01T09:00Z", "cruise_alt_ft": 4500, "tas_kt": 100,
         "route": [{"lat": 48.1, "lon": 16.5, "name": "A"}, {"lat": 47.0, "lon": 15.4, "name": "B"}], **kw}
    path.write_text(json.dumps({k: v for k, v in d.items() if v is not None}), encoding="utf-8")


def test_flugplan_fehler_sind_verstaendlich(tmp_path):
    f = tmp_path / "f.yaml"
    plan(f, name=123)
    assert route.load_flight(f)["name"] == "123"  # Zahl als Name brachte die Webseite zum Absturz
    for kw, text in (({"route": []}, "zwei Wegpunkte"), ({"cruise_alt_ft": None}, "cruise_alt_ft"),
                     ({"route": [{"lat": 48, "lon": 16}] * 2}, "1 NM")):
        plan(f, **kw)
        with pytest.raises(ValueError, match=text):
            route.load_flight(f)


def test_plan_info_erkennt_aenderungen(tmp_path):
    f = tmp_path / "f.yaml"
    plan(f)
    h1, dep = route.plan_info(f)
    assert dep == dt.datetime(2030, 1, 1, 9, 0, tzinfo=UTC)
    f.write_bytes(f.read_bytes() + b"\r\n")
    h2 = route.plan_info(f)[0]
    f.write_bytes(f.read_bytes().replace(b"\r\n", b"\n"))
    assert h1 != h2 == route.plan_info(f)[0]  # Windows-Zeilenenden ändern nichts
    f.write_text("{kaputt: [", encoding="utf-8")
    assert route.plan_info(f)[1] is None


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "flights").mkdir()
    (tmp_path / "state").mkdir()
    for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "GITHUB_STEP_SUMMARY", "GITHUB_EVENT_PATH"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.setattr(sys, "argv", ["vfrcheck"])
    monkeypatch.setattr(sys.stdout, "reconfigure", lambda **k: None, raising=False)
    monkeypatch.setattr(verify, "process", lambda: [])
    monkeypatch.setattr(telegram_bot, "process", lambda: (set(), set()))
    return tmp_path


def test_ein_fehler_stoppt_nichts_und_wird_einmal_gemeldet(workdir, monkeypatch):
    sent, runs = [], []
    monkeypatch.setattr(notify, "send", lambda *a: sent.append(a) or [])
    plan(workdir / "flights" / "a.yaml")
    plan(workdir / "flights" / "b.yaml")

    def fake(path, args, force=False):
        runs.append(path)
        if "a.yaml" in str(path):
            raise ValueError("Flugplatz XXXX nicht gefunden")
        raise requests.ConnectionError("weg")
    monkeypatch.setattr(main_mod, "run", fake)
    main_mod.main()
    html = (workdir / "site" / "index.html").read_text(encoding="utf-8")
    assert "Flugplatz XXXX nicht gefunden" in html and "wird automatisch wiederholt" in html
    assert len(sent) == 1  # nur der Eingabefehler, nicht der Netzfehler
    assert not main_mod.needs_check("flights/a.yaml") and main_mod.needs_check("flights/b.yaml")
    main_mod.main()  # b ist noch offen -> neuer Lauf, aber keine zweite Meldung
    assert len(runs) == 4 and len(sent) == 1


def test_takt_ohne_arbeit_macht_nichts_und_neue_fluege_sofort(workdir, monkeypatch):
    runs = []

    def fake(path, args, force=False):
        runs.append(path)
        main_mod.save_state(path, {"plan": route.plan_info(path)[0], "degraded": False})
    monkeypatch.setattr(main_mod, "run", fake)
    plan(workdir / "flights" / "a.yaml")
    main_mod.main()
    main_mod.main()
    assert len(runs) == 1
    plan(workdir / "flights" / "b.yaml")
    main_mod.main()
    assert len(runs) == 3  # neuer Flug -> alle prüfen, damit die Webseite vollständig bleibt
    plan(workdir / "flights" / "b.yaml", departure="2030-01-02T09:00Z")
    main_mod.main()
    assert len(runs) == 5


def test_geloeschte_fluege_werden_aufgeraeumt(workdir, monkeypatch):
    monkeypatch.setattr(verify, "STATE", workdir / "state")

    def st(name, dep, **kw):
        (workdir / "state" / name).write_text(json.dumps({"verify": {"departure": dep}, **kw}))
    st("zukunft.json", "2030-01-01T09:00:00+00:00")
    st("geflogen.json", "2020-01-01T09:00:00+00:00")
    st("erledigt.json", "2020-01-01T09:00:00+00:00", verified="x")
    st("aktiv.json", "2030-01-01T09:00:00+00:00")
    (workdir / "state" / "airports.json").write_text("{}")
    assert verify.cleanup({"aktiv"}) == 2
    assert {p.name for p in (workdir / "state").glob("*.json")} == {"geflogen.json", "aktiv.json", "airports.json"}


def test_webseite_ueberlebt_kaputte_karte(tmp_path):
    now = dt.datetime.now(UTC)
    bad = {"stem": "x", "name": "X<script>", "fl": {"departure": now}, "checked": now}
    site.build([bad, {"stem": "y", "name": "Y", "error": "a & b", "departure": None, "checked": now}], tmp_path)
    html = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert "Anzeigefehler" in html and "a &amp; b" in html and "X<script>" not in html
    assert 'id="dlg-neu"' in html
