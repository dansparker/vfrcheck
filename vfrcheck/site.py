"""Statische Webseite (GitHub Pages): Übersicht aller Flüge + Formular für neue Flugpläne."""
import datetime as dt
import json
import os
import re
from html import escape as e
from pathlib import Path

import yaml

from .assess import category as _cat

REPO = os.environ.get("GITHUB_REPOSITORY", "dansparker/vfrcheck")
COLORS = {"GO": "var(--go)", "MARGINAL": "var(--marg)", "NO-GO": "var(--nogo)"}


def _spark(history):
    """Verlauf der Wahrscheinlichkeit als kleines SVG."""
    if len(history) < 2:
        return ""
    w, h = 240, 48
    vals = [v for _, v in history]
    pts = " ".join(f"{i * w / (len(vals) - 1):.1f},{h - v * h / 100:.1f}" for i, v in enumerate(vals))
    return (f'<svg class="spark" viewBox="0 0 {w} {h}" preserveAspectRatio="none" role="img" '
            f'aria-label="Verlauf {vals[0]}% bis {vals[-1]}%">'
            f'<line x1="0" x2="{w}" y1="{h * .2}" y2="{h * .2}" class="ref"/>'
            f'<line x1="0" x2="{w}" y1="{h * .5}" y2="{h * .5}" class="ref"/>'
            f'<polyline points="{pts}"/></svg>'
            f'<div class="muted small">Verlauf seit {history[0][0][5:16].replace("T", " ")} UTC</div>')


def _links(text):
    """Text escapen und Adressen klickbar machen (z.B. Webcam-Links)."""
    return re.sub(r"(https?://\S+)", r'<a href="\1" target="_blank" rel="noopener">Webcam ↗</a>', e(text))


def _h(ft):
    """ft auf 100 gerundet oder '–'."""
    return "–" if ft is None else f"{round(ft / 100) * 100:.0f}"


def _raw_flight(r):
    """Flugplan so, wie er in der Datei steht (für „Bearbeiten“), Abflug als UTC 'YYYY-MM-DDTHH:MM'."""
    try:
        raw = yaml.safe_load((Path("flights") / f"{r['stem']}.yaml").read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    dep = r["fl"]["departure"] if "fl" in r else r.get("departure")
    raw["departure"] = dep.strftime("%Y-%m-%dT%H:%M") if dep else ""
    return json.dumps(raw, default=str, ensure_ascii=False)


def _alt_table(rows):
    """Alternative Abflugzeiten als Tabelle: Wahrscheinlichkeit farbig, geplant fett, Empfehlung markiert."""
    if not rows:
        return ""
    body = ""
    for a in rows:
        cat = None if a["night"] else _cat(a["prob"])
        val = "Nacht" if a["night"] else f"{a['prob']:.0f} %"
        cls = " class=planned" if a["planned"] else " class=best" if a["best"] else ""
        body += (f"<tr{cls}><td>{e(a['label'])}{' 💡' if a['best'] else ''}</td>"
                 f"<td>{a['dep']:%a %d.%m.}</td><td>{a['dep']:%H:%M}Z</td><td>{a['arr']:%H:%M}Z</td>"
                 f"<td class=pv style=\"--c:{COLORS.get(cat, 'var(--muted)')}\">{val}</td>"
                 f"<td>{'' if a['night'] else cat}</td></tr>")
    body = body.replace("Mon ", "Mo ").replace("Tue ", "Di ").replace("Wed ", "Mi ").replace("Thu ", "Do ") \
               .replace("Fri ", "Fr ").replace("Sat ", "Sa ").replace("Sun ", "So ")
    return ("<section><h3>Alternative Abflugzeiten</h3><div class=scroll><table class=alt>"
            "<thead><tr><th></th><th>Tag</th><th>Abflug</th><th>Landung</th><th>VFR</th><th></th></tr></thead>"
            f"<tbody>{body}</tbody></table></div></section>")


def _actions(r, text):
    stem = e(r["stem"])
    return f"""
  <footer class="actions">
    <span class="muted small">{text}</span>
    <span>
      <button class="ghost" data-act="check" data-stem="{stem}">Jetzt prüfen</button>
      <button class="ghost" data-act="edit" data-stem="{stem}" data-flight="{e(_raw_flight(r))}">Bearbeiten</button>
      <button class="ghost danger" data-act="delete" data-stem="{stem}">Löschen</button>
    </span>
  </footer>"""


def _simple_card(r, cls, badge, msg):
    """Karte ohne Bewertung: Fehler im Flugplan oder Abflug noch zu weit weg."""
    return f"""
<article class="card" id="{e(r['stem'])}">
  <header><div><h2>{e(r['name'])}</h2><div class="muted">{e(r['stem'])}</div></div>
    <div class="prob" style="--c:var(--{cls})"><span class="cat">{badge}</span></div></header>
  <p>{e(msg)}</p>{_actions(r, f"geprüft {r['checked']:%d.%m. %H:%M} UTC")}
</article>"""


def _card(r):
    if r.get("error"):
        return _simple_card(r, "nogo", "⚠ nicht bewertet", r["error"])
    if r.get("info"):
        return _simple_card(r, "muted", "geplant", r["info"])
    try:
        return _full_card(r)
    except Exception as err:  # eine kaputte Karte darf nicht die ganze Seite verhindern
        print(f"{r['stem']}: Karte nicht darstellbar: {err!r}")
        return _simple_card(r, "nogo", "⚠ Anzeigefehler", "Die Karte konnte nicht dargestellt werden.")


def _full_card(r):
    fl, res = r["fl"], r["res"]
    p = res["probability"]
    cat = _cat(p)
    dep = fl["departure"]
    left = dep - r["checked"]
    hrs = left.total_seconds() / 3600
    when = f"in {hrs:.0f} h" if hrs < 48 else f"in {hrs / 24:.1f} Tagen"
    legs = "".join(
        f"<tr><td>{e(lg['name'])}</td><td>{lg['dist']:.0f}</td><td>{lg['course']:03.0f}°</td><td>{lg['alt']}</td>"
        + (f"<td>{lg['wind'][0]:03.0f}°/{lg['wind'][1]:.0f}</td>"
           f"<td>{'Gegen' if lg['head'] >= 0 else 'Rücken'} {abs(lg['head']):.0f} · {abs(lg['cross']):.0f} v. {'re' if lg['cross'] >= 0 else 'li'}</td>"
           f"<td>{lg['gs']:.0f}</td><td>{lg['ete_min']:.0f}</td>" if lg["wind"] else "<td colspan=4>–</td>")
        + f"<td>{_h(lg['freezing_ft'])}"
          f"{' <b class=warn>⚠ Eis ab ' + _h(lg['icing_ft']) + '</b>' if lg['icing_ft'] else ''}</td>"
        + f"<td>{_h(lg.get('terrain_ft'))}</td>"
        + f"<td>{_h(lg['clouds'][0]) + '–' + _h(lg['clouds'][1]) + ' (' + str(round(lg['clouds'][2] * 100)) + '%)' if lg.get('clouds') else '–'}"
          f"{' · on top ab ' + _h(lg['on_top_ft']) if lg.get('on_top_ft') else ''}"
          f"{' <b class=warn>⚠ Lee ' + str(round(lg['lee'])) + ' kt</b>' if lg.get('lee') else ''}</td></tr>"
        for lg in r["legs"])
    probs = "".join(f"<li>{e(x[2:])}</li>" for x in r["problems"]) or "<li class=muted>keine auffälligen Stellen</li>"
    alts = "".join(f"<li>{e(x.strip(' -·'))}</li>" for x in r["altitudes"])
    notes = _alt_table(r.get("alternatives")) + "".join(f"<section><h3>{e(title.rstrip(':'))}</h3><ul>"
                    + "".join(f"<li{' class=warn' if '⚠' in x else ''}>{_links(x[2:] if x.startswith('- ') else x)}</li>" for x in items)
                    + "</ul></section>" for title, items in r.get("notes", [])
                    if items and not (title.startswith("Alternative") and r.get("alternatives")))
    wx = ""
    for icao, d in r["metars"].items():
        if d.get("near"):
            wx += f"<p class=muted>{e(icao)}: keine eigene Meldung, nächste Station {e(d['near'][0])} ({d['near'][1]:.0f} NM)</p>"
        wx += "".join(f"<pre>{e(d[k])}</pre>" for k in ("metar", "taf", "near_metar", "near_taf") if d.get(k))
    vis = (f"Sicht ≥ {fl['minima']['vis_m']} m: {res['vis_ok_pct']:.0f} %" if res.get("vis_ok_pct") is not None
           else "⚠ Sicht nicht bewertet")
    return f"""
<article class="card" id="{e(r['stem'])}">
  <header>
    <div>
      <h2>{e(fl['name'])}</h2>
      <div class="muted">Abflug {"Mo Di Mi Do Fr Sa So".split()[dep.weekday()]} {dep:%d.%m. %H:%M} UTC · {when} · {fl['cruise_alt_ft']} ft · TAS {fl['tas_kt']} kt</div>
    </div>
    <div class="prob" style="--c:{COLORS.get(cat, 'var(--muted)')}">
      <span class="num">{f'{p:.0f}%' if p is not None else '–'}</span>
      <span class="cat">{cat or 'keine Daten'}</span>
      <span class="muted small">{vis}</span>
    </div>
  </header>
  {'<p class="banner">⚠ NACHT: Abflug oder Landung außerhalb der bürgerlichen Dämmerung – kein Tag-VFR</p>' if res.get('night') else ''}
  {_spark(r['history'])}
  <div class="grid">
    <section><h3>Mögliche Flughöhen</h3><ul>{alts or '<li class=muted>–</li>'}</ul></section>
    <section><h3>Problemstellen</h3><ul>{probs}</ul></section>
  </div>
  {notes}
  <h3>Streckenabschnitte</h3>
  <div class="scroll"><table>
    <thead><tr><th>Abschnitt</th><th>NM</th><th>Kurs</th><th>ft</th><th>Wind kt</th><th>Gegen-/Rücken · Seite</th><th>GS</th><th>min</th><th>0 °C ft</th><th>Gelände max</th><th>Wolken (ICON)</th></tr></thead>
    <tbody>{legs}</tbody>
  </table></div>
  <h3>Querschnitt</h3>
  <a href="img/{e(r['stem'])}.png?v={r['checked']:%Y%m%d%H%M}"><img src="img/{e(r['stem'])}.png?v={r['checked']:%Y%m%d%H%M}" alt="Vertikalschnitt {e(fl['name'])}" loading="lazy"></a>
  <details><summary>METAR / TAF</summary>{wx or '<p class=muted>keine Daten</p>'}</details>
  {_actions(r, f"geprüft {r['checked']:%d.%m. %H:%M} UTC · {res['members']} ECMWF- + {res['vis_members']} GEFS-Member"
              + (" + ICON" if "probability_ens" in res else ""))}
</article>"""


FORM = r"""
<dialog id="dlg-neu" class="card">
  <form id="f" method="dialog">
    <header class="wide"><h2 id="f-title">Neuer Flug</h2><button type="button" class="ghost" data-close>✕</button></header>
    <label>Name <input name="name" placeholder="LOWW-LOWG" required></label>
    <label>Abflug (UTC) <input name="dep" type="datetime-local" required></label>
    <label>Höhe ft <input name="alt" type="number" value="4500" step="100" min="500" required></label>
    <label>TAS kt <input name="tas" type="number" placeholder="100 bzw. aus Flugzeugprofil"></label>
    <label>Flugzeug (Kennzeichen) <input name="aircraft" placeholder="D-EABC, optional" pattern="[A-Za-z]{1,2}-[A-Za-z0-9]{2,5}"></label>
    <label>Ausweichplatz <input name="alternate" placeholder="ICAO, optional" pattern="[A-Za-z]{2}[A-Za-z0-9]{2}"></label>
    <label class="wide"><span>Route – ein Wegpunkt pro Zeile: ICAO oder <code>lat,lon</code> oder <code>lat,lon,Name,Höhe</code></span>
      <textarea name="route" rows="4" placeholder="LOWW&#10;47.84,16.22,Wiener Neustadt&#10;LOWG"></textarea></label>
    <label class="wide"><span>… oder Routendatei: GPX, Garmin (.fpl) oder SkyDemon (.flightplan)</span>
      <input name="gpxfile" type="file" accept=".gpx,.fpl,.flightplan"><span id="gpx-keep" class="small" hidden></span></label>
    <details class="wide"><summary>Minima (leer = Flugzeugprofil bzw. Standard)</summary>
      <div class="row">
        <label>Sicht m <input name="vis_m" type="number" placeholder="5000"></label>
        <label>Ceiling ft AGL <input name="ceiling_ft_agl" type="number" placeholder="1500"></label>
        <label>Max. Böen kt <input name="max_gust_kt" type="number" placeholder="25"></label>
        <label>Geländeabstand ft <input name="terrain_clearance_ft" type="number" placeholder="1000"></label>
      </div></details>
    <details class="wide"><summary>Flugzeugleistung (leer = Flugzeugprofil bzw. Standard)</summary>
      <div class="row">
        <label>Steigrate fpm <input name="climb_fpm" type="number" placeholder="500"></label>
        <label>Steig-TAS kt <input name="climb_tas_kt" type="number" placeholder="75 % TAS"></label>
        <label>Sinkrate fpm <input name="descent_fpm" type="number" placeholder="500"></label>
        <label>Dienstgipfelhöhe ft <input name="ceiling_ft" type="number" placeholder="14000"></label>
      </div></details>
    <button class="wide" type="submit" id="f-submit">Flug anlegen und prüfen</button>
    <p class="muted small wide">Oder per Telegram: <code>/flug LOWW LOWG 12.12. 08:00 4500</code></p>
  </form>
</dialog>

<dialog id="dlg-set" class="card">
  <form id="s" method="dialog">
    <header class="wide"><h2>Einstellungen</h2><button type="button" class="ghost" data-close>✕</button></header>
    <label class="wide">GitHub-Token (Fine-grained, nur Repo <code>__REPO__</code>, „Contents: Read and write“)
      <input name="token" type="password" autocomplete="off" placeholder="github_pat_…"></label>
    <p class="muted small wide">Das Token wird nur in diesem Browser gespeichert und nur an api.github.com gesendet.
      Es ist nötig, um Flüge von hier aus anzulegen, zu prüfen und zu löschen.</p>
    <div class="wide row2"><button type="submit">Speichern</button><button type="button" class="ghost" id="testtoken">Token prüfen</button><button type="button" class="ghost" id="forget">Token entfernen</button></div>
  </form>
</dialog>

<div id="toast" role="status" hidden></div>

<script>
const REPO = '__REPO__', KEY = 'vfrcheck.token';
const $ = s => document.querySelector(s);
const getToken = () => { try { return localStorage.getItem(KEY) || ''; } catch (e) { return ''; } };
const setToken = t => { try { t ? localStorage.setItem(KEY, t) : localStorage.removeItem(KEY); } catch (e) {} };

function toast(msg, ok = true) {
  // Ein offener Dialog liegt in der obersten Ebene – die Meldung muss in den Dialog, sonst ist sie verdeckt
  const t = $('#toast'); (document.querySelector('dialog[open]') || document.body).appendChild(t);
  t.textContent = msg; t.className = ok ? 'ok' : 'err'; t.hidden = false;
  clearTimeout(t._h); t._h = setTimeout(() => t.hidden = true, 8000);
}

async function gh(path, opts = {}) {
  const token = getToken();
  if (!token) { $('#dlg-set').showModal(); throw new Error('Bitte zuerst das GitHub-Token hinterlegen.'); }
  const r = await fetch(`https://api.github.com/repos/${REPO}${path}`, {...opts,
    headers: {Authorization: `Bearer ${token}`, Accept: 'application/vnd.github+json'}});
  if (r.status === 404 && opts.method === undefined) return null;
  if (!r.ok) {
    const msg = (await r.json().catch(() => ({}))).message || '';
    const hint = {401: 'Token ungültig oder abgelaufen – unter ⚙ neu eintragen.',
                  403: 'Token hat keine Schreibrechte: Fine-grained Token mit Zugriff auf dieses Repo und „Contents: Read and write“ nötig.',
                  404: 'Repo nicht gefunden – das Token muss Zugriff auf ' + REPO + ' haben.',
                  409: 'Konflikt beim Speichern – bitte nochmals versuchen.',
                  422: 'GitHub hat die Daten abgelehnt.'}[r.status] || '';
    throw new Error(`GitHub ${r.status}: ${hint || msg}`);
  }
  return r.status === 204 ? null : r.json();
}

const b64 = text => btoa(unescape(encodeURIComponent(text)));

async function putFile(path, base64, message) {
  const old = await gh(`/contents/${path}`);
  return gh(`/contents/${path}`, {method: 'PUT', body: JSON.stringify({message, content: base64, sha: old && old.sha})});
}

async function deleteFile(path, message) {
  const old = await gh(`/contents/${path}`);
  if (old) await gh(`/contents/${path}`, {method: 'DELETE', body: JSON.stringify({message, sha: old.sha})});
}

// „Jetzt prüfen“: vollständigen Lauf auslösen und für diese Flüge sofort benachrichtigen
const runNow = check => gh('/dispatches', {method: 'POST',
  body: JSON.stringify({event_type: 'tick', client_payload: {full: true, check}})});

// Neu laden, sobald eine neue Version der Seite online ist – aber nie, während ein Formular offen ist
const stand = html => (html.match(/data-stand="([^"]+)"/) || [])[1];
async function reloadIfNew() {
  if (document.querySelector('dialog[open]')) return;
  try {
    const html = await (await fetch(`./?t=${Date.now()}`, {cache: 'no-store'})).text();
    if (stand(html) && stand(html) !== document.body.dataset.stand) location.reload();
  } catch (e) {}
}
setInterval(reloadIfNew, 300000);
let fastPoll;
function reloadSoon() {
  toast('Lauf gestartet – das Ergebnis erscheint hier automatisch in etwa 2 Minuten.');
  clearInterval(fastPoll); fastPoll = setInterval(reloadIfNew, 15000);
  setTimeout(() => clearInterval(fastPoll), 900000);
}

const readBase64 = file => new Promise((res, rej) => {
  const fr = new FileReader(); fr.onload = () => res(fr.result.split(',')[1]); fr.onerror = rej; fr.readAsDataURL(file);
});

$('#f').addEventListener('submit', async ev => {
  ev.preventDefault();
  const form = ev.target, d = Object.fromEntries(new FormData(form));
  const gpx = form.gpxfile.files[0];
  let bad = '';
  const num = (v, max) => /^-?\d+(\.\d+)?$/.test(v) && Math.abs(v) <= max;
  const route = d.route.split('\n').map(s => s.trim()).filter(Boolean).map(l => {
    const p = l.split(',').map(s => s.trim());
    if (p.length === 1) {
      if (!/^[A-Za-z]{2}[A-Za-z0-9]{2}$/.test(p[0])) bad = bad || l;
      return '  - ' + p[0].toUpperCase();
    }
    if (!num(p[0], 90) || !num(p[1], 180) || (p[3] && !num(p[3], 30000)) || p.length > 4) bad = bad || l;
    let s = `  - {lat: ${p[0]}, lon: ${p[1]}`;
    if (p[2]) s += `, name: ${JSON.stringify(p[2])}`;
    if (p[3]) s += `, alt_ft: ${p[3]}`;
    return s + '}';
  });
  if (bad) { toast(`Wegpunkt nicht verstanden: „${bad}“ – erwartet ICAO-Code (LOWW) oder 47.84,16.22,Name,Höhe`, false); return; }
  if (new Date(d.dep + ':00Z') < Date.now()) { toast('Der Abflug liegt in der Vergangenheit (Zeit ist UTC).', false); return; }
  const old = form._raw || null;  // gesetzt im Bearbeiten-Modus
  const keepGpx = old && (old.route_file || old.gpx) && !gpx && route.length < 2 ? (old.route_file || old.gpx) : null;
  if (!gpx && !keepGpx && route.length < 2) { toast('Mindestens zwei Wegpunkte oder eine GPX-Datei angeben.', false); return; }
  const stem = old ? form._stem
    : d.dep.slice(0, 16).replace(/[-:T]/g, '').replace(/^(\d{8})/, '$1-') + '-' + d.name.replace(/[^A-Za-z0-9]+/g, '-');
  // Nur ausgefüllte Werte schreiben (sonst würden Standardwerte das Flugzeugprofil überstimmen), Zusatzfelder erhalten
  const block = (name, keys) => {
    const extra = Object.entries((old && old[name]) || {}).filter(([k]) => !keys.includes(k));
    const lines = [...keys.filter(k => d[k]).map(k => [k, d[k]]), ...extra].map(([k, v]) => `  ${k}: ${v}`);
    return lines.length ? [name + ':', ...lines] : [];
  };
  const known = ['name', 'departure', 'tas_kt', 'cruise_alt_ft', 'route', 'gpx', 'route_file', 'minima', 'performance',
                 'aircraft', 'alternate'];
  const ext = gpx ? gpx.name.slice(gpx.name.lastIndexOf('.')).toLowerCase() : '';
  if (!d.tas && !d.aircraft) d.tas = '100';  // Standard-TAS, wenn weder TAS noch Flugzeug angegeben
  const extras = Object.entries(old || {}).filter(([k]) => !known.includes(k)).map(([k, v]) => `${k}: ${JSON.stringify(v)}`);
  const yaml = [`name: ${JSON.stringify(d.name)}`, `departure: ${d.dep}:00Z   # UTC`, `cruise_alt_ft: ${d.alt}`,
    ...(d.tas ? [`tas_kt: ${d.tas}`] : []),
    ...(d.aircraft ? [`aircraft: ${d.aircraft.toUpperCase()}`] : []),
    ...(d.alternate ? [`alternate: ${d.alternate.toUpperCase()}`] : []),
    gpx ? `route_file: ${stem}${ext}` : keepGpx ? `route_file: ${keepGpx}` : 'route:\n' + route.join('\n'),
    ...block('minima', ['vis_m', 'ceiling_ft_agl', 'max_gust_kt', 'terrain_clearance_ft']),
    ...block('performance', ['climb_fpm', 'climb_tas_kt', 'descent_fpm', 'ceiling_ft']),
    ...extras
  ].join('\n') + '\n';
  const btn = form.querySelector('[type=submit]'); btn.disabled = true;
  try {
    if (gpx) await putFile(`flights/${stem}${ext}`, await readBase64(gpx), `Flug ${stem}: Routendatei`);
    await putFile(`flights/${stem}.yaml`, b64(yaml), `Flug ${stem} ${old ? 'geändert' : 'angelegt'}`);  // Commit startet den Lauf
    $('#dlg-neu').close(); resetForm();
    if (old) document.getElementById(stem)?.classList.add('pending'); else addPending(stem, d.name, d.dep);
    reloadSoon();
  } catch (e) { toast(e.message, false); } finally { btn.disabled = false; }
});

$('#s').addEventListener('submit', ev => {
  setToken(ev.target.token.value.trim()); toast('Token gespeichert.');
});
$('#forget').addEventListener('click', () => { setToken(''); $('#s').token.value = ''; toast('Token entfernt.'); });
$('#testtoken').addEventListener('click', async () => {
  const v = $('#s').token.value.trim(); if (v) setToken(v);
  // Ein Ereignis ohne Empfänger: prüft echte Schreibrechte, löst aber keinen Lauf aus
  try { await gh('/dispatches', {method: 'POST', body: JSON.stringify({event_type: 'token-test'})}); toast('Token gültig – Schreibrechte vorhanden.'); }
  catch (e) { toast(e.message, false); }
});
function resetForm() {
  const f = $('#f'); f.reset(); f._raw = null; f._stem = null;
  $('#f-title').textContent = 'Neuer Flug'; $('#f-submit').textContent = 'Flug anlegen und prüfen'; $('#gpx-keep').hidden = true;
}

function openEdit(stem, raw) {
  resetForm();
  const f = $('#f'); f._raw = raw; f._stem = stem;
  f.name.value = raw.name || stem; f.dep.value = raw.departure; f.alt.value = raw.cruise_alt_ft; f.tas.value = raw.tas_kt || '';
  f.aircraft.value = raw.aircraft || ''; f.alternate.value = typeof raw.alternate === 'string' ? raw.alternate : '';
  f.route.value = (raw.route || []).map(w => typeof w === 'string' ? w
    : [w.lat, w.lon, w.name || '', w.alt_ft || ''].join(',').replace(/,+$/, '')).join('\n');
  for (const k of ['vis_m', 'ceiling_ft_agl', 'max_gust_kt', 'terrain_clearance_ft'])
    if (raw.minima && raw.minima[k] != null) f[k].value = raw.minima[k];
  for (const k of ['climb_fpm', 'climb_tas_kt', 'descent_fpm', 'ceiling_ft'])
    if (raw.performance && raw.performance[k] != null) f[k].value = raw.performance[k];
  const rf = raw.route_file || raw.gpx;
  if (rf) { const g = $('#gpx-keep'); g.textContent = `Aktuell: ${rf} (bleibt, wenn keine neue Datei gewählt wird)`; g.hidden = false; }
  $('#f-title').textContent = 'Flug bearbeiten'; $('#f-submit').textContent = 'Speichern und prüfen';
  $('#dlg-neu').showModal();
}

document.querySelectorAll('[data-open]').forEach(b => b.addEventListener('click', () => {
  if (b.dataset.open === '#dlg-neu') resetForm();
  $(b.dataset.open).showModal();
}));
document.querySelectorAll('[data-close]').forEach(b => b.addEventListener('click', () => b.closest('dialog').close()));

document.addEventListener('click', async ev => {
  const b = ev.target.closest('[data-act]'); if (!b) return;
  const stem = b.dataset.stem;
  if (b.dataset.act === 'edit') { openEdit(stem, JSON.parse(b.dataset.flight)); return; }
  b.disabled = true;
  try {
    if (b.dataset.act === 'check') { await runNow([`flights/${stem}.yaml`]); reloadSoon(); }
    if (b.dataset.act === 'delete') {
      if (!confirm(`Flug ${stem} wirklich löschen?`)) return;
      await deleteFile(`flights/${stem}.yaml`, `Flug ${stem} gelöscht`);
      for (const s of ['.gpx', '.fpl', '.flightplan']) await deleteFile(`flights/${stem}${s}`, `Flug ${stem}: Routendatei gelöscht`);
      document.getElementById(stem)?.remove();
      toast('Flug gelöscht.');
    }
  } catch (e) { toast(e.message, false); } finally { b.disabled = false; }
});

// Flüge, die angelegt, aber noch nicht bewertet sind, als Platzhalter zeigen
function addPending(stem, name, dep) {
  if (document.getElementById(stem)) return;
  const a = document.createElement('article');
  a.className = 'card pending'; a.id = stem;
  a.innerHTML = `<header><div><h2></h2><div class="muted"></div></div><div class="prob"><span class="cat">wird bewertet …</span></div></header>`;
  a.querySelector('h2').textContent = name;
  a.querySelector('.muted').textContent = dep ? `Abflug ${dep.replace('T', ' ').slice(0, 16)} UTC` : stem;
  $('#flights').prepend(a);
}

(async () => {
  try {
    const r = await fetch(`https://api.github.com/repos/${REPO}/contents/flights`,
      getToken() ? {headers: {Authorization: `Bearer ${getToken()}`}} : {});
    if (!r.ok) return;
    for (const f of await r.json()) {
      const m = f.name.match(/^(.*)\.yaml$/);
      const t = m && m[1].match(/^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})/);
      const past = t && new Date(Date.UTC(t[1], t[2] - 1, t[3], t[4], t[5])) < Date.now() - 3600e3;
      if (m && !past && !document.getElementById(m[1]) && !m[1].startsWith('beispiel')) addPending(m[1], m[1], '');
    }
  } catch (e) {}
})();
</script>"""

CSS = """
:root{--bg:#f6f7f9;--card:#fff;--fg:#1c2330;--muted:#667085;--line:#e3e6eb;--go:#1f8f45;--marg:#c27c0e;--nogo:#c62f2f;--acc:#2563eb}
@media (prefers-color-scheme:dark){:root:not([data-theme=light]){--bg:#0f1318;--card:#171c23;--fg:#e6e9ee;--muted:#98a2b3;--line:#2a313b;--go:#3ccf74;--marg:#f0a32a;--nogo:#ff6464;--acc:#6ea0ff}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
main{max-width:1100px;margin:0 auto;padding:16px}a{color:var(--acc)}
.top{display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px;margin:8px 0 16px}
.top h1{margin:0;font-size:26px}.muted{color:var(--muted)}.small{font-size:13px}
.overview{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:16px}
.chip{display:flex;gap:8px;align-items:center;padding:6px 12px;border:1px solid var(--line);border-radius:999px;background:var(--card);text-decoration:none;color:var(--fg)}
.chip b{color:var(--c)}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px;margin-bottom:18px}
.card header{display:flex;justify-content:space-between;gap:12px;align-items:flex-start}
h2{margin:0 0 2px;font-size:21px}h3{font-size:14px;text-transform:uppercase;letter-spacing:.04em;color:var(--muted);margin:16px 0 6px}
.prob{text-align:right;color:var(--c)}.prob .num{font-size:38px;font-weight:700;line-height:1;display:block}.prob .cat{font-weight:600;font-size:13px}
.spark{width:240px;max-width:100%;height:48px;display:block;margin-top:8px}.spark polyline{fill:none;stroke:var(--acc);stroke-width:2}.spark .ref{stroke:var(--line);stroke-dasharray:3 3}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:16px}ul{margin:0;padding-left:18px}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:14px;font-variant-numeric:tabular-nums}
th,td{padding:6px 8px;border-bottom:1px solid var(--line);text-align:left;white-space:nowrap}th{color:var(--muted);font-weight:600}
.warn{color:var(--nogo)}img{width:100%;border-radius:8px;border:1px solid var(--line);background:#fff}
pre{white-space:pre-wrap;font-size:13px;background:var(--bg);padding:8px;border-radius:8px;margin:6px 0}
details{margin-top:10px}summary{cursor:pointer;color:var(--acc)}
form{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}label{display:flex;flex-direction:column;gap:4px;font-size:13px;color:var(--muted)}
.wide{grid-column:1/-1}.row{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-top:8px}
input,textarea{font:inherit;color:var(--fg);background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:8px}
button,.btn{font:inherit;font-weight:600;padding:9px 14px;border:1px solid var(--acc);border-radius:8px;background:var(--acc);color:#fff;cursor:pointer;text-decoration:none;display:inline-block}
button:disabled{opacity:.5;cursor:wait}.ghost{background:transparent;color:var(--acc)}.danger{color:var(--nogo);border-color:var(--nogo)}
.row2{display:flex;gap:8px;align-items:center}.top{align-items:center}
.actions{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-top:12px;border-top:1px solid var(--line);padding-top:12px}
.actions button,.actions .btn{padding:6px 12px;font-size:14px}
dialog{max-width:760px;width:calc(100% - 32px);color:var(--fg)}dialog::backdrop{background:rgba(0,0,0,.45)}
dialog header{display:flex;justify-content:space-between;align-items:center}dialog header button{padding:4px 10px}
.pending{opacity:.75;border-style:dashed}
.banner{background:var(--nogo);color:#fff;font-weight:600;padding:8px 12px;border-radius:8px;margin:10px 0 0}
.prob span{display:block}
table.alt{width:auto}table.alt .pv{color:var(--c);font-weight:700;text-align:right}
table.alt tr.planned td{font-weight:700;background:var(--bg)}table.alt tr.best td{background:color-mix(in srgb,var(--go) 12%,transparent)}
#toast{position:fixed;left:50%;bottom:20px;transform:translateX(-50%);padding:10px 16px;border-radius:10px;color:#fff;max-width:calc(100% - 32px);z-index:10}
#toast.ok{background:var(--go)}#toast.err{background:var(--nogo)}
@media (max-width:700px){.grid,form,.row{grid-template-columns:1fr}.prob .num{font-size:30px}}
"""


def _verification():
    from . import verify
    s = verify.stats()
    if not s:
        return '<p class="muted small">Trefferquote: noch keine nachkontrollierten Flüge.</p>'
    return (f'<p class="muted small">Trefferquote: {s["hits"]} von {s["n"]} Flügen richtig eingeschätzt '
            f'(≥ 50 % = VFR erwartet) · Brier-Score {s["brier"]:.2f} (0 = perfekt, 0,25 = Münzwurf)</p>')


def build(results, out):
    (out / "img").mkdir(parents=True, exist_ok=True)
    for r in results:
        if r.get("png"):
            (out / "img" / f"{r['stem']}.png").write_bytes(r["png"])
    far = dt.datetime.max.replace(tzinfo=dt.timezone.utc)
    dep = lambda r: (r["fl"]["departure"] if "fl" in r else r.get("departure")) or far
    results = sorted(results, key=dep)
    chips = ""
    for r in results:
        p = r["res"]["probability"] if "res" in r else None
        night = r.get("res", {}).get("night")
        color = "var(--nogo)" if night or r.get("error") else COLORS.get(_cat(p), "var(--muted)")
        chips += (f'<a class="chip" href="#{e(r["stem"])}" style="--c:{color}">'
                  f'{e(r["name"])} <span class="muted">{"" if dep(r) is far else f"{dep(r):%d.%m. %H:%MZ}"}</span>'
                  f'<b>{"⚠" if r.get("error") else "Nacht" if night else "–" if p is None else f"{p:.0f}%"}</b></a>')
    now = dt.datetime.now(dt.timezone.utc)
    body = "".join(_card(r) for r in results) or '<p class="muted">Keine geplanten Flüge.</p>'
    html = f"""<!doctype html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>vfrcheck</title><style>{CSS}</style></head>
<body data-stand="{now:%Y%m%d%H%M%S}"><main>
<div class="top"><div><h1>vfrcheck</h1><span class="muted small">Stand {now:%d.%m.%Y %H:%M} UTC · aktualisiert stündlich</span></div>
  <span class="row2"><button data-open="#dlg-neu">+ Neuer Flug</button><button class="ghost" data-open="#dlg-set" title="Einstellungen">⚙</button></span></div>
<nav class="overview">{chips}</nav>
<div id="flights">{body}</div>
{FORM.replace('__REPO__', REPO)}
{_verification()}
<p class="muted small">Ensemble-Daten: Open-Meteo (ECMWF für Wolken, Böen, Niederschlag; GEFS für die Sicht), Schnitt: ICON; METAR/TAF: aviationweather.gov.
Kein Ersatz für ein offizielles Briefing – die Entscheidung trifft der PIC.</p>
</main></body></html>"""
    (out / "index.html").write_text(html, encoding="utf-8")
