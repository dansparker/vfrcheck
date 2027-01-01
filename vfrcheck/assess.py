"""VFR-Wahrscheinlichkeit: Anteil der Ensemble-Member, in denen die ganze Strecke VFR-tauglich ist.

Grundsatz: Fehlende Wetterwerte zählen nie als gutes Wetter. Gewertet werden nur Member mit allen nötigen
Werten (ECMWF). Die Sicht liefert nur GEFS, sie geht als bedingter Faktor ein (siehe assess).
"""
import datetime as dt
import math
from collections import Counter

M_TO_FT = 3.28084
BKN = 62  # % Bedeckung ab der eine Schicht als Ceiling zählt (5/8)
CONFIDENCE = 0.8  # Höhenband soll in 80 % der Member wolkenfrei sein
MIN_MEMBERS = 20  # darunter keine Aussage
REQUIRED = ("temperature_2m", "dew_point_2m", "wind_gusts_10m", "precipitation")  # dazu Bewölkung


def category(p):
    return None if p is None else "GO" if p >= 80 else "MARGINAL" if p >= 50 else "NO-GO"


def hour_index(times, eta):
    target = eta.replace(minute=0, second=0, microsecond=0, tzinfo=None)
    if eta.minute >= 30:
        target += dt.timedelta(hours=1)
    key = target.strftime("%Y-%m-%dT%H:%M")
    return times.index(key) if key in times else None


def _member_suffixes(hourly):
    base = "temperature_2m"  # liefern alle Modelle
    return [k[len(base):] for k in hourly if k.startswith(base)]


def _cloud(get):
    """Tiefe Bewölkung. Die Gesamtbewölkung ist nur ein grober Ersatz (zählt hohe Wolken mit, an ECMWF gemessen
    bis 37 % Fehlalarme) und dient deshalb nur dazu, bei GEFS Sicht und Wolken nicht doppelt zu zählen."""
    low = get("cloud_cover_low")
    return low if low is not None else get("cloud_cover")


def complete(get):
    """Hat der Member alle Werte, die für ein Urteil nötig sind (Sicht ausgenommen)?"""
    return get("cloud_cover_low") is not None and all(get(v) is not None for v in REQUIRED)


def cloud_base_msl(get, elev_ft):
    """Geschätzte Basis einer tiefen BKN/OVC-Schicht in ft MSL, None wenn keine solche Schicht."""
    low, t, td = _cloud(get), get("temperature_2m"), get("dew_point_2m")
    if low is None or low < BKN:
        return None
    # Wolkenbasis-Schätzung über Taupunktdifferenz (~400 ft/°C); ohne T/Td konservativ 0
    return elev_ft + (max(0.0, t - td) * 400 if t is not None and td is not None else 0)


def altitude_band(bases, elev_ft, m, terrain_ft=None, det_base_ft=None):
    """Höhenband (ft MSL): unten Abstand zum höchsten Gelände im Korridor, oben die niedrigere von
    Ensemble-Wolkenbasis (80 % der Member darüber) und ICON-Schichtbasis (erkennt Hochnebel/Inversionen)."""
    lower = max(elev_ft, terrain_ft or 0) + m["terrain_clearance_ft"]
    ranked = sorted(b if b is not None else math.inf for b in bases)
    base = ranked[int(len(ranked) * (1 - CONFIDENCE))] if ranked else math.inf
    if det_base_ft is not None:
        base = min(base, det_base_ft)
    return lower, base - m["clearance_ft"], base


def check_member(get, elev_ft, alt_ft, m):
    """Gründe (ohne Sicht), warum dieser Member an diesem Punkt nicht VFR-tauglich ist."""
    reasons = []
    base = cloud_base_msl(get, elev_ft)
    if base is not None:
        if base - elev_ft < m["ceiling_ft_agl"]:
            reasons.append(f"Ceiling < {m['ceiling_ft_agl']} ft AGL")
        elif base < alt_ft + m["clearance_ft"]:
            reasons.append("Wolkenbasis unter Reiseflughöhe")
    return reasons + check_surface(get, m)


def check_surface(get, m):
    """Böen, Niederschlag, Gewitterneigung."""
    reasons = []
    g = get("wind_gusts_10m")
    if g is not None and g > m["max_gust_kt"]:
        reasons.append(f"Böen > {m['max_gust_kt']} kt")
    p = get("precipitation")
    if p is not None and p > m["max_precip_mm"]:
        reasons.append("starker Niederschlag")
    c = get("cape")
    if c is not None and c > m["max_cape"]:
        reasons.append("Gewitterrisiko (CAPE)")
    return reasons


def _vis_factor(vis, other_ok):
    """P(Sicht ok | übrige Kriterien ok) aus den Membern mit Sichtwerten; None ohne solche Member."""
    if not vis:
        return None
    cond = [v for s, v in vis.items() if other_ok.get(s)]
    pool = cond if len(cond) >= 5 else list(vis.values())
    return sum(pool) / len(pool)


def assess(points, wx, minima, terrain=None, det_bases=None):
    """Anteil der vollständigen Member ohne Verstoß × P(Sicht ok | übrige Kriterien ok)."""
    terrain = terrain or [None] * len(points)
    det_bases = det_bases or [None] * len(points)
    route_ok, route_vis, route_vis_other, invalid, no_vis = {}, {}, {}, set(), set()
    point_results = []
    for p, w, ter, det in zip(points, wx, terrain, det_bases):
        h = w["hourly"]
        idx = hour_index(h["time"], p.eta)
        elev_ft = (w.get("elevation") or 0) * M_TO_FT
        empty = {"point": p, "elev_ft": elev_ft, "terrain_ft": ter, "fail_pct": None, "reasons": {}}
        if idx is None:
            point_results.append(empty)
            continue
        reasons, bases, here, vis, vis_other = Counter(), [], {}, {}, {}
        for s in _member_suffixes(h):
            def get(v):
                vals = h.get(v + s)
                return vals[idx] if vals and idx < len(vals) else None
            r = check_member(get, elev_ft, p.alt_ft, minima)
            if complete(get):
                bases.append(cloud_base_msl(get, elev_ft))
                here[s] = not r
                reasons.update(r)
                route_ok[s] = route_ok.get(s, True) and not r
            else:
                invalid.add(s)
            sight = get("visibility")
            if sight is None:
                no_vis.add(s)
            else:
                vis[s], vis_other[s] = sight >= minima["vis_m"], not r
                route_vis[s] = route_vis.get(s, True) and vis[s]
                route_vis_other[s] = route_vis_other.get(s, True) and not r
        if len(here) < MIN_MEMBERS:
            point_results.append(empty)
            continue
        n = len(here)
        q = _vis_factor(vis, vis_other)
        pct = {k: 100 * v / n for k, v in reasons.items()}
        if vis and not all(vis.values()):
            pct[f"Sicht < {minima['vis_m']} m"] = 100 * (1 - sum(vis.values()) / len(vis))
        point_results.append({"point": p, "elev_ft": elev_ft, "terrain_ft": ter,
                              "ok_core": sum(here.values()) / n, "vis_factor": 1 if q is None else q,
                              "fail_pct": 100 * (1 - sum(here.values()) / n * (1 if q is None else q)),
                              "band": altitude_band(bases, elev_ft, minima, ter, det),
                              "reasons": dict(sorted(pct.items(), key=lambda x: -x[1]))})
    ok = {s: v for s, v in route_ok.items() if s not in invalid}
    vis = {s: v for s, v in route_vis.items() if s not in no_vis}
    q = _vis_factor(vis, route_vis_other)
    if len(ok) < MIN_MEMBERS or any(r["fail_pct"] is None for r in point_results):
        prob = None  # außerhalb des Vorhersagezeitraums oder zu wenige Daten
    else:
        prob = 100 * sum(ok.values()) / len(ok) * (1 if q is None else q)
    bands = [r["band"] for r in point_results if "band" in r]
    route_band = (max(b[0] for b in bands), min(b[1] for b in bands)) if bands else None
    return {"probability": prob, "core_pct": 100 * sum(ok.values()) / len(ok) if ok else None, "members": len(ok), "vis_members": len(vis),
            "vis_ok_pct": None if q is None else 100 * q, "points": point_results, "band": route_band}
