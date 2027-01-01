"""vfrcheck: prüft Flugpläne in flights/*.yaml und meldet starke Änderungen der VFR-Wahrscheinlichkeit.

Aufruf:  python -m vfrcheck [--dry-run] [--force-notify] [flights/xyz.yaml ...]
"""
import argparse
import copy
import datetime as dt
import glob
import json
import os
import sys
from pathlib import Path

import requests

from . import airspace, assess, chart, gramet, notify, route, section, site, sun, telegram_bot, verify, weather, webcams
from . import terrain as terrain_mod
from .assess import category

STATE_DIR = Path("state")
ENS_NM = 15  # Abstand der Ensemble-Abfragen
BRIEFING_BEFORE = dt.timedelta(hours=2)
BRIEFING_WINDOW = dt.timedelta(minutes=50)  # Toleranz, da nur stündlich (und manchmal verspätet) geprüft wird
MAX_LEAD = dt.timedelta(days=14)  # Ensembles reichen ~15 Tage
FULL_EVERY = dt.timedelta(minutes=55)       # vollständige Prüfung mit geplanten Flügen …
FULL_EVERY_IDLE = dt.timedelta(hours=6)     # … und ohne (spart Läufe und Commits)


def _ft(v):
    return "unbegrenzt" if v == float("inf") else f"{round(v / 100) * 100:.0f} ft"


def altitudes(fl, res):
    """Mögliche Flughöhen: Gelände + Abstand bis Wolkenbasis − Abstand (80 % der Member), je Abschnitt."""
    if not res["band"]:
        return []
    lo, hi = res["band"]
    lines = ["Mögliche Flughöhen (MSL, 80 % sicher unter tiefer Bewölkung):"]
    if lo <= hi:
        lines.append(f"- ganze Strecke: {_ft(lo)} bis {_ft(hi)}"
                     + ("" if lo <= fl["cruise_alt_ft"] <= hi else
                        f"  ⚠ geplante {fl['cruise_alt_ft']} ft liegt außerhalb (Gelände/Wolken)"))
    else:
        lines.append("- KEIN durchgehendes Höhenband")
    wps = fl["waypoints"]
    for k, (a, b) in enumerate(zip(wps, wps[1:])):
        bands = [r["band"] for r in res["points"] if "band" in r and r["point"].leg == k]
        if not bands:
            continue
        b_lo, b_hi = max(x[0] for x in bands), min(x[1] for x in bands)
        if lo > hi or (b_lo, b_hi) != (lo, hi):
            flag = " ⚠ zu eng" if b_lo > b_hi else ""
            lines.append(f"  · {a['name']}→{b['name']}: {_ft(b_lo)}–{_ft(b_hi)}{flag}")
    lines.append("")
    return lines


def leg_lines(legs):
    lines = ["Streckenabschnitte (Wind auf Planhöhe, ICON):"]
    for lg in legs:
        t = f"- {lg['name']}: {lg['dist']:.0f} NM, Kurs {lg['course']:03.0f}°, {lg['alt']} ft"
        if lg["wind"]:
            side = "rechts" if lg["cross"] >= 0 else "links"
            t += (f" | Wind {lg['wind'][0]:03.0f}°/{lg['wind'][1]:.0f} kt (max {lg['max_wind']:.0f}), "
                  f"{'Gegenwind' if lg['head'] >= 0 else 'Rückenwind'} {abs(lg['head']):.0f} kt, "
                  f"Seitenwind {abs(lg['cross']):.0f} kt von {side}, GS {lg['gs']:.0f} kt"
                  + (f", {lg['ete_min']:.0f} min" if lg["ete_min"] else ""))
        if lg["freezing_ft"]:
            t += f" | 0 °C {_ft(lg['freezing_ft'])}"
        if lg["icing_ft"]:
            t += f" | ⚠ Vereisung ab {_ft(lg['icing_ft'])}"
        if lg.get("terrain_ft"):
            t += f" | Gelände max. {_ft(lg['terrain_ft'])} (±5 NM)"
        if lg.get("clouds"):
            b, top, share = lg["clouds"]
            t += f" | Wolken (ICON) {_ft(b)}–{_ft(top)} auf {share * 100:.0f}% des Abschnitts"
            if lg.get("on_top_ft"):
                t += f", on top ab ~{_ft(lg['on_top_ft'])} denkbar"
        if lg.get("lee"):
            t += f" | ⚠ Lee-/Rotorturbulenz möglich (Wind Kammhöhe {lg['lee']:.0f} kt)"
        lines.append(t)
    return lines + [""]


def problem_segments(res, legs, threshold=10):
    """Benachbarte kritische Stützpunkte zu Abschnitten zusammenfassen."""
    segs, cur = [], []
    for r in res["points"] + [{"fail_pct": None}]:
        if r["fail_pct"] and r["fail_pct"] >= threshold:
            cur.append(r)
        elif cur:
            worst = max(cur, key=lambda r: r["fail_pct"])
            segs.append((cur[0]["point"], cur[-1]["point"], worst))
            cur = []
    lines = []
    for a, b, w in sorted(segs, key=lambda s: -s[2]["fail_pct"])[:8]:
        where = legs[a.leg]["name"] if legs else a.name
        why = ", ".join(w.get("icon_reasons", []) + [f"{k} {v:.0f}%" for k, v in list(w["reasons"].items())[:3]])
        lines.append(f"- {where}, NM {a.dist:.0f}–{b.dist:.0f} ({a.eta:%H:%M}–{b.eta:%H:%M}Z): "
                     f"bis {w['fail_pct']:.0f}% kritisch – {why}")
    return lines


def report(fl, res, metars, legs=(), notes=()):
    p = res["probability"]
    lines = [f"Flug {fl['name']} – Abflug {fl['departure']:%Y-%m-%d %H:%M} UTC, {fl['cruise_alt_ft']} ft",
             f"VFR-Wahrscheinlichkeit: {p:.0f}% ({category(p)})" + (
                 f" aus Ensemble {res['probability_ens']:.0f}% ({res['members']} Member, Gewicht {100 - res['icon_weight'] * 100:.0f}%)"
                 f" und ICON {'unkritisch' if res['icon_ok'] else 'kritisch'} (Gewicht {res['icon_weight'] * 100:.0f}%)"
                 if "probability_ens" in res else f" – nur Ensemble ({res['members']} Member), ohne ICON")
             if p is not None else "Keine Bewertung möglich (zu wenige Wetterdaten für diesen Zeitraum)"]
    if p is not None:
        lines.append(f"Sicht ≥ {fl['minima']['vis_m']} m: {res['vis_ok_pct']:.0f}% ({res['vis_members']} GEFS-Member, eingerechnet)"
                     if res.get("vis_ok_pct") is not None else "⚠ Sicht: keine Vorhersagedaten – nicht bewertet!")
    if res.get("night"):
        lines.append("⚠ NACHT: Abflug oder Landung außerhalb der bürgerlichen Dämmerung – kein Tag-VFR")
    lines.append("")
    lines += altitudes(fl, res)
    if legs:
        lines += leg_lines(legs)
    problems = problem_segments(res, legs)
    if problems:
        lines += ["Mögliche Probleme entlang der Strecke:"] + problems + [""]
    for title, items in notes:
        if items:
            lines += [title] + list(items) + [""]
    for icao, d in metars.items():
        for kind in ("metar", "taf"):
            if d.get(kind):
                lines.append(d[kind])
        if d.get("near"):
            lines.append(f"{icao}: kein METAR – nächstgelegene Station {d['near'][0]} ({d['near'][1]:.0f} NM):")
            lines += [d[f"near_{k}"] for k in ("metar", "taf") if d.get(f"near_{k}")]
    return "\n".join(lines)


def load_state(path):
    f = STATE_DIR / f"{Path(path).stem}.json"
    try:
        return json.loads(f.read_text()) if f.exists() else {}
    except ValueError:
        return {}


def save_state(path, state):
    STATE_DIR.mkdir(exist_ok=True)
    (STATE_DIR / f"{Path(path).stem}.json").write_text(json.dumps(state))


def is_planned(path):
    """Liegt der Abflug noch in der Zukunft (oder ist er nicht lesbar – dann soll der Fehler sichtbar werden)?"""
    dep = route.plan_info(path)[1]
    return dep is None or dep >= dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1)


def needs_check(path):
    """Neuer oder geänderter Flugplan oder letzte Bewertung unvollständig -> nicht auf den Stundenlauf warten."""
    st = load_state(path)
    return is_planned(path) and (st.get("plan") != route.plan_info(path)[0] or bool(st.get("degraded")))


def optional(what, fn, default):
    """Zusatzdaten holen; ein Fehler darf die Bewertung nicht abbrechen."""
    try:
        return fn()
    except Exception as e:
        print(f"{what} nicht verfügbar: {e}")
        return default


ALPS = (45.8, 48.2, 5.8, 16.5)  # lat_min, lat_max, lon_min, lon_max
ALT_OFFSETS_H = [-3, -2, -1, 1, 2, 3, 24]


def evaluate(points, fl, sec, wx, terrain):
    """Wahrscheinlichkeit für einen (ggf. zeitlich verschobenen) Satz Stützpunkte."""
    profs = section.profiles(points, sec) if sec else [None] * len(points)
    det = [(section.cloud_layers(pr) or [(None,)])[0][0] if pr is not None else None for pr in profs]
    res = assess.assess(points, wx, fl["minima"], terrain, det)
    section.apply_icon(res, points, profs, fl, sec)
    return res["probability"]


def alternatives(points, fl, sec, wx, terrain, planned):
    """Wahrscheinlichkeit bei früherem/späterem Abflug (gleiches Profil, gleiche Wetterdaten)."""
    now = dt.datetime.now(dt.timezone.utc)
    rows, options = [], []
    for h in sorted(ALT_OFFSETS_H + [0]):
        shifted = copy.deepcopy(points)
        for p in shifted:
            p.eta += dt.timedelta(hours=h)
        if shifted[0].eta < now:
            continue
        label = "geplant" if h == 0 else "morgen" if h == 24 else f"{h:+d} h".replace("-", "−")
        row = {"label": label, "dep": shifted[0].eta, "arr": shifted[-1].eta, "prob": None,
               "night": not daylight_ok(shifted), "planned": h == 0, "best": False}
        if not row["night"]:
            row["prob"] = planned if h == 0 else evaluate(shifted, fl, sec, wx, terrain)
            if row["prob"] is None:
                continue
            if h:
                options.append((row["prob"], -abs(h), len(rows)))
        rows.append(row)
    best = None
    if options and planned is not None:
        # Nur brauchbare Zeiten (≥ 50 %) empfehlen; ist der Flug bei Nacht geplant, ist jede davon besser
        floor = max(50, planned + 10) if daylight_ok(points) else 50
        prob, _, i = max(options)  # beste Wahrscheinlichkeit, bei Gleichstand die nächstliegende Zeit
        if prob >= floor:
            rows[i]["best"] = best = rows[i]
    return rows, best


def alternative_lines(rows, best, planned):
    """Textfassung für Mail/Telegram: eine Zeile je Abflugzeit."""
    lines = [f"- {r['label']:>8}  {r['dep']:%d.%m. %H:%M}Z  "
             + ("Nacht" if r["night"] else f"{r['prob']:3.0f}%") + ("  ← besser" if r["best"] else "")
             for r in rows]
    if best:
        lines.append(f"- 💡 besser: {best['label']} – Abflug {best['dep']:%d.%m. %H:%M}Z mit {best['prob']:.0f}% "
                     f"statt {planned:.0f}%")
    return lines


def daylight_ok(points):
    """Abflug nach Beginn und Landung vor Ende der bürgerlichen Dämmerung."""
    dep, arr = points[0], points[-1]
    tw_dep = sun.civil_twilight(dep.eta.date(), dep.lat, dep.lon)
    tw_arr = sun.civil_twilight(arr.eta.date(), arr.lat, arr.lon)
    return (not tw_dep or dep.eta >= tw_dep[0]) and (not tw_arr or arr.eta <= tw_arr[1])


def alternate_notes(fl, points):
    """Ausweichplatz: Entfernung vom Ziel, ETA, Anteil kritischer Ensemble-Member am Platz."""
    if not fl.get("alternate"):
        return [], None
    w = route._resolve(fl["alternate"], 0)
    dest = points[-1]
    d = route.dist_nm({"lat": dest.lat, "lon": dest.lon}, w)
    eta = dest.eta + dt.timedelta(hours=d / fl["tas_kt"] + 0.1)
    pt = route.Point(w["name"], w["lat"], w["lon"], eta, 0.0)
    data = weather.ensemble([pt])
    pt.alt_ft = (data[0].get("elevation") or 0) * assess.M_TO_FT + route.perf(fl)["pattern_ft"]
    r = assess.assess([pt], data, fl["minima"])["points"][0]
    if r["fail_pct"] is None:
        return [f"- {w['name']}: {d:.0f} NM vom Ziel, außerhalb des Vorhersagezeitraums"], w
    why = ", ".join(f"{k} {v:.0f}%" for k, v in list(r["reasons"].items())[:2]) or "keine auffälligen Gründe"
    warn = "⚠ " if r["fail_pct"] >= 20 else ""
    return [f"- {warn}{w['name']}: {d:.0f} NM vom Ziel, ETA ~{eta:%H:%M}Z, {r['fail_pct']:.0f}% kritisch – {why}"], w


def foehn_notes(fl, points, terrain):
    """Föhnindex (Druckdifferenz Bozen − Innsbruck), nur für Strecken über den Alpen."""
    alpine = any(ALPS[0] <= p.lat <= ALPS[1] and ALPS[2] <= p.lon <= ALPS[3] and (t or 0) >= 4000
                 for p, t in zip(points, terrain))
    if not alpine:
        return []
    dp = optional("Föhnindex", lambda: weather.foehn_dp(points[len(points) // 2].eta), None)
    if dp is None:
        return []
    if dp >= 4:
        return [f"⚠ Südföhn wahrscheinlich (Δp Bozen–Innsbruck {dp:+.1f} hPa): Turbulenz, Lee-Wellen, Staubewölkung im Süden"]
    if dp <= -4:
        return [f"⚠ Nordföhn wahrscheinlich (Δp Bozen–Innsbruck {dp:+.1f} hPa): Turbulenz, Staubewölkung im Norden"]
    return [f"Föhnindex unauffällig (Δp Bozen–Innsbruck {dp:+.1f} hPa)"]


def ensemble_for(points, sec, ground_ft=None):
    """Ensembles (~25 km Gitter) nur alle ~ENS_NM abfragen und auf die dichten Stützpunkte verteilen;
    Geländehöhe aus dem 90-m-Geländemodell, sonst aus ICON-D2."""
    idx = [0]
    for i, p in enumerate(points):
        if p.dist - points[idx[-1]].dist >= ENS_NM or (i == len(points) - 1 and i != idx[-1]):
            idx.append(i)
    wx = weather.ensemble([points[i] for i in idx])
    out = []
    for i, p in enumerate(points):
        j = min(range(len(idx)), key=lambda k: abs(points[idx[k]].dist - p.dist))
        w = dict(wx[j])
        if ground_ft and ground_ft[i] is not None:  # Geländemodell 90 m am Punkt
            w["elevation"] = ground_ft[i] / assess.M_TO_FT
        elif sec and sec[i].get("elevation") is not None:
            w["elevation"] = sec[i]["elevation"]
        out.append(w)
    return out


def run(path, args, force=False):
    now = dt.datetime.now(dt.timezone.utc)
    if not is_planned(path):
        print(f"{Path(path).stem}: Abflug liegt in der Vergangenheit – übersprungen")
        return None
    fl = route.load_flight(path)
    plan = route.plan_info(path)[0]
    old = load_state(path)
    if old.get("plan") not in (None, plan):  # Flugplan geändert: alte Werte (Verlauf, Briefing, Nachkontrolle) verwerfen
        old = {"replaced": True}
    if fl["departure"] - now > MAX_LEAD:
        when = fl["departure"] - MAX_LEAD
        if not args.dry_run:
            save_state(path, {"plan": plan})
        return {"stem": Path(path).stem, "name": fl["name"], "fl": fl, "checked": now, "text": f"{fl['name']}: zu weit in der Zukunft",
                "info": f"Noch keine Vorhersage – die erste Bewertung kommt ab {when:%d.%m.%Y}."}
    points = route.sample(fl)
    try:
        sec = weather.section(points)
    except Exception as e:
        print(f"Vertikalschnitt nicht verfügbar: {e}")
        sec = None
    profs = section.profiles(points, sec) if sec else [None] * len(points)
    courses = [route.course(a, b) for a, b in zip(fl["waypoints"], fl["waypoints"][1:])]
    ter = optional("Gelände-Korridor", lambda: terrain_mod.corridor_max(points, courses), None)
    terrain = ter["max"] if ter else [None] * len(points)
    track = ter["track"] if ter else [None] * len(points)
    # Platzhöhen: Geländemodell am Punkt, sonst ICON-Gitterhöhe
    elev = lambda i: (ter["point"][i] if ter and ter["point"][i] is not None
                      else (profs[i] or {}).get("elev_ft") or 0)
    # Höhenprofil (Steigen/Sinken) und windkorrigierte ETAs, zweimal iteriert
    for _ in range(2):
        gs = section.point_gs(fl, points, profs) if sec else [fl["tas_kt"]] * len(points)
        tfn = (lambda i, a: section.temp_at(profs[i], a) if profs[i] is not None else None) if sec else None
        speed = route.vertical_profile(points, fl, gs, elev(0), elev(-1), tfn)
        route.retime(points, fl, speed)
        if sec:
            profs = section.profiles(points, sec)
    det_bases = [(section.cloud_layers(pr) or [(None,)])[0][0] if pr is not None else None for pr in profs]
    wx = ensemble_for(points, sec, ter["point"] if ter else None)
    res = assess.assess(points, wx, fl["minima"], terrain, det_bases)
    section.apply_icon(res, points, profs, fl, sec)
    res["night"] = not daylight_ok(points)
    alt_lines, altn = optional("Ausweichplatz", lambda: alternate_notes(fl, points), ([], None))
    wps = fl["waypoints"] + ([altn] if altn else [])
    icaos = list(dict.fromkeys(w["icao"] for w in wps if w.get("icao")))
    coords = {w["icao"]: (w["lat"], w["lon"]) for w in wps if w.get("icao")}
    legs = section.legs(fl, points, profs, terrain)
    metars = weather.metar_taf(icaos, coords)
    ground = [r.get("elev_ft") for r in res["points"]]
    spaces = optional("Lufträume", lambda: airspace.check_airspaces(fl, points, ground), [])
    alt_rows, alt_best = optional("Alternativen", lambda: alternatives(points, fl, sec, wx, terrain, res["probability"]),
                                  ([], None))
    degraded = ["- ⚠ ICON-Höhenschnitt nicht verfügbar (Open-Meteo) – Wind, Wolken und Vereisung fehlen, "
                "Wahrscheinlichkeit nur aus den Ensembles. Wird automatisch nachgeholt."] if not sec else (
                    [] if "probability_ens" in res else
                    ["- ICON reicht noch nicht bis zu diesem Flug (max. ~7 Tage) – Wolkenschichten und Höhenwind folgen später."])
    notes = [("Datenlage:", degraded),
             ("Alternative Abflugzeiten:", alternative_lines(alt_rows, alt_best, res["probability"])),
             ("Ausweichplatz:", alt_lines),
             ("Webcams (Windy):", optional("Webcams", lambda: webcams.lines(fl, points, altn), [])),
             ("Luftraum entlang der Strecke (openAIP):", airspace.airspace_lines(spaces)),
             ("NOTAMs (autorouter):", optional("NOTAMs", lambda: airspace.notams(fl, points), [])),
             ("Steig-/Sinkflug:", route.profile_notes(points, fl, track)),
             ("Tageslicht / Föhn:", sun.daylight_notes(points) + foehn_notes(fl, points, terrain))]
    text = report(fl, res, metars, legs, notes)
    print(text, "\n")
    png = chart.render(fl, points, res, profs, legs, spaces)
    Path("charts").mkdir(exist_ok=True)
    (Path("charts") / f"{Path(path).stem}.png").write_bytes(png)

    def images():
        g = gramet.fetch(fl, points)
        return [("querschnitt.png", png)] + ([("gramet.png", g)] if g else [])

    p, old_p = res["probability"], old.get("probability")
    reason = None
    if p is not None and not sec and old_p is not None:
        print("ICON fehlt – keine Änderungsmeldung, Zustand bleibt")  # sonst Fehlalarm durch fehlende Daten
    elif p is not None:
        if old_p is None:
            reason = "Flugplan geändert" if old.get("replaced") else "Erste Bewertung"
        elif abs(p - old_p) >= fl["alert"]["delta_pct"]:
            reason = f"Änderung {old_p:.0f}% → {p:.0f}%"
        elif category(p) != category(old_p):
            reason = f"Kategorie {category(old_p)} → {category(p)}"
    if fl["departure"] <= now:
        reason = None  # nach dem Abflug keine Änderungsmeldungen mehr
    if (args.force_notify or force) and not reason:
        reason = "Manuell ausgelöst"

    if reason and not args.dry_run:
        subj = f"VFR {fl['name']}: {'NACHT, ' if res['night'] else ''}" + (
            f"{p:.0f}% {category(p)} ({reason})" if p is not None else "keine Bewertung möglich")
        print("Gesendet über:", notify.send(subj, text, images()) or "keinen Kanal (nicht konfiguriert)")
    state = {k: v for k, v in old.items() if k not in ("replaced", "error")}
    state["plan"] = plan
    # ICON oder Sicht fehlten -> beim nächsten 10-min-Takt erneut prüfen
    state["degraded"] = not sec or (p is not None and res["vis_ok_pct"] is None)
    if p is not None and sec and fl["departure"] > now:  # Vorhersage für die Nachkontrolle mit dem Abflug einfrieren
        station = lambda w: (metars.get(w.get("icao"), {}).get("near", (None,))[0]
                             if not metars.get(w.get("icao"), {}).get("metar") else w.get("icao"))
        state["verify"] = {"name": fl["name"], "departure": points[0].eta.isoformat(), "arrival": points[-1].eta.isoformat(),
                           "dep_station": station(fl["waypoints"][0]), "dest_station": station(fl["waypoints"][-1]),
                           "vis_m": fl["minima"]["vis_m"], "ceiling_ft": fl["minima"]["ceiling_ft_agl"], "forecast": round(p)}
    if p is not None and (reason or old_p is None) and (sec or old_p is None):
        state.update(probability=p, updated=now.isoformat())
    hist = state.get("history", [])
    if p is not None and sec and (not hist or now - dt.datetime.fromisoformat(hist[-1][0]) >= dt.timedelta(minutes=30)):
        state["history"] = (hist + [[now.isoformat(timespec="minutes"), round(p)]])[-200:]

    # Briefing-Mail 2 h vor Abflug (einmalig)
    to_dep = fl["departure"] - now
    if ((args.briefing or (abs(to_dep - BRIEFING_BEFORE) <= BRIEFING_WINDOW and not old.get("briefing_sent")))
            and not args.dry_run):
        subj = f"Briefing {fl['name']} – Abflug {fl['departure']:%H:%M} UTC" + (
            f": {p:.0f}% {category(p)}" if p is not None else "")
        if notify.email(subj, text, images()):
            state["briefing_sent"] = now.isoformat()
            print("Briefing-Mail gesendet")

    if state != old and not args.dry_run:
        save_state(path, state)
    return {"stem": Path(path).stem, "name": fl["name"], "fl": fl, "res": res, "legs": legs, "metars": metars, "text": text,
            "png": png, "history": state.get("history", []), "checked": now,
            "altitudes": altitudes(fl, res)[1:-1], "problems": problem_segments(res, legs), "notes": notes,
            "alternatives": alt_rows}


def failed(path, e, args):
    """Fehlgeschlagene Bewertung: auf der Webseite zeigen; Eingabefehler einmal melden, Netzfehler bald wiederholen."""
    print(f"{path}: Fehler: {e}")
    temporary = isinstance(e, requests.RequestException)
    msg = "Wetterdienst gerade nicht erreichbar – wird automatisch wiederholt." if temporary else str(e)
    stem, old = Path(path).stem, load_state(path)
    plan, dep = route.plan_info(path)
    if not args.dry_run:
        if not temporary and (old.get("error"), old.get("plan")) != (msg, plan):
            notify.send(f"⚠ vfrcheck: {stem} kann nicht bewertet werden", msg)
        new = {**old, "degraded": temporary, "error": msg}
        if not temporary or old.get("plan") in (None, plan):
            new["plan"] = plan  # Eingabefehler nicht alle 10 min neu versuchen
        save_state(path, new)
    return {"stem": stem, "name": stem, "error": msg, "departure": dep, "checked": dt.datetime.now(dt.timezone.utc)}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="*")
    ap.add_argument("--dry-run", action="store_true", help="nichts senden, keinen Zustand speichern")
    ap.add_argument("--force-notify", action="store_true")
    ap.add_argument("--briefing", action="store_true", help="Briefing-Mail sofort senden")
    args = ap.parse_args()
    created, forced = set(), set()
    if not args.dry_run:
        created, forced = telegram_bot.process()
        for entry in optional("Nachkontrolle", verify.process, []):
            print(verify.line(entry))
            notify.send(verify.line(entry), "\n".join(entry["metars"]) or "keine METARs im Zeitfenster")
    # Auslöser von der Webseite: {"full": true, "check": ["flights/x.yaml"]}
    payload = {}
    if os.environ.get("GITHUB_EVENT_NAME") == "repository_dispatch" and os.environ.get("GITHUB_EVENT_PATH"):
        payload = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text()).get("client_payload") or {}
    forced |= set(payload.get("check") or [])
    if args.files:
        files = args.files
    else:
        # Der Takt alle 10 min holt Telegram-Befehle. Bewertet wird stündlich (ohne geplante Flüge alle 6 h) und
        # sofort, sobald ein Flug neu, geändert, angefordert, unvollständig bewertet oder gelöscht ist. Ein Lauf prüft
        # immer alle geplanten Flüge, damit die Webseite vollständig bleibt.
        files = [f for f in sorted(glob.glob("flights/*.yaml")) if is_planned(f)]
        now = dt.datetime.now(dt.timezone.utc)
        last = STATE_DIR / "last_full_check.txt"
        removed = 0 if args.dry_run else verify.cleanup({Path(f).stem for f in glob.glob("flights/*.yaml")})
        due = not last.exists() or now - dt.datetime.fromisoformat(last.read_text().strip()) >= (
            FULL_EVERY if files else FULL_EVERY_IDLE)
        tick = os.environ.get("GITHUB_EVENT_NAME") in ("schedule", "repository_dispatch")
        if tick and not (due or payload.get("full") or created or forced or removed or any(needs_check(f) for f in files)):
            print("Nichts zu tun")
            return
        if not args.dry_run:
            STATE_DIR.mkdir(exist_ok=True)
            last.write_text(now.isoformat())
    summary, results = [], []
    for f in files:
        try:
            r = run(f, args, force=str(Path(f)) in {str(Path(x)) for x in forced})
            if r:
                summary.append(r["text"])
                results.append(r)
        except Exception as e:  # ein fehlerhafter Flug darf die übrigen nicht aufhalten
            r = failed(f, e, args)
            summary.append(f"{r['stem']}: {r['error']}")
            results.append(r)
    site.build(results, Path("site"))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as s:
            s.write("\n\n---\n\n".join(f"```\n{t}\n```" for t in summary))


if __name__ == "__main__":
    main()
