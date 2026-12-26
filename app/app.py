"""Namensschilder FF / JF – kleine Web-App mit SQLite und PDF-Druck."""
import json
import os
import sqlite3
import uuid
from datetime import datetime

from flask import (Flask, Response, abort, flash, g, redirect, render_template,
                   request, send_from_directory, url_for)
from PIL import Image, ImageOps

VERSION = "0.4"
DATA = os.environ.get("DATA_DIR", "/data")
DB = os.path.join(DATA, "namensschilder.db")
UPLOADS = os.path.join(DATA, "uploads")
FONTS = os.path.join(DATA, "fonts")
os.makedirs(UPLOADS, exist_ok=True)
os.makedirs(FONTS, exist_ok=True)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 60 * 1024 * 1024
app.secret_key = os.environ.get("SECRET_KEY", "namensschilder-lokal")

GRUPPEN = {
    "FF": {"name": "Freiwillige Feuerwehr", "kurz": "Feuerwehr"},
    "JF": {"name": "Jugendfeuerwehr", "kurz": "Jugendfeuerwehr"},
    "GAST": {"name": "Gäste", "kurz": "Gäste"},
}
# Abzeichen-Kategorien: Schlüssel -> (Anzeigename, Gruppe)
KATEGORIEN = {
    "dienstgrad": ("Dienstgrad", "FF"),
    "masch": ("Maschinist / Führerschein (oben)", "FF"),
    "rd": ("Rettungsdienst (unten)", "FF"),
    "jf_flamme": ("Jugendflamme", "JF"),
    "jf_spange": ("Leistungsspange", "JF"),
    "logo": ("Logos für das Fotofeld", "alle"),
}
SLOTS = list(KATEGORIEN)
# Hintergrund des Namensfelds bei der FF (wie die Word-Vorlagen weiß / gelb / rot)
FARBEN = {
    "weiss": {"name": "Weiß", "funktion": "Standard"},
    "gelb": {"name": "Gelb", "funktion": "Truppführer"},
    "rot": {"name": "Rot", "funktion": "Gruppenführer"},
}
SLOTS_JE_GRUPPE = {"FF": ["dienstgrad", "masch", "rd"], "JF": ["jf_flamme", "jf_spange"], "GAST": []}

SCHEMA = """
CREATE TABLE IF NOT EXISTS abzeichen (
  id INTEGER PRIMARY KEY,
  kategorie TEXT NOT NULL,
  name TEXT NOT NULL,
  bild TEXT,
  sortierung INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS mitglied (
  id INTEGER PRIMARY KEY,
  gruppe TEXT NOT NULL DEFAULT 'FF',
  vorname TEXT NOT NULL DEFAULT '',
  nachname TEXT NOT NULL DEFAULT '',
  foto TEXT,
  dienstgrad_id INTEGER REFERENCES abzeichen(id) ON DELETE SET NULL,
  masch_id INTEGER REFERENCES abzeichen(id) ON DELETE SET NULL,
  rd_id INTEGER REFERENCES abzeichen(id) ON DELETE SET NULL,
  jf_flamme_id INTEGER REFERENCES abzeichen(id) ON DELETE SET NULL,
  jf_spange_id INTEGER REFERENCES abzeichen(id) ON DELETE SET NULL,
  logo_id INTEGER REFERENCES abzeichen(id) ON DELETE SET NULL,
  aktiv INTEGER NOT NULL DEFAULT 1,
  notiz TEXT DEFAULT '',
  geaendert TEXT,
  gedruckt TEXT
);
CREATE TABLE IF NOT EXISTS druckliste (
  mitglied_id INTEGER PRIMARY KEY REFERENCES mitglied(id) ON DELETE CASCADE,
  hinzugefuegt TEXT
);
CREATE TABLE IF NOT EXISTS einstellung (
  schluessel TEXT PRIMARY KEY,
  wert TEXT
);
"""


def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


MIGRATIONEN = [  # neue Spalten späterer Versionen
    ("farbe", "TEXT NOT NULL DEFAULT 'weiss'"),  # 0.2
    ("foto_original", "TEXT"),                    # 0.3
    ("foto_zuschnitt", "TEXT"),                   # 0.3
]

with app.app_context():
    db().executescript(SCHEMA)
    for spalte, typ in MIGRATIONEN:
        try:
            db().execute(f"ALTER TABLE mitglied ADD COLUMN {spalte} {typ}")
        except sqlite3.OperationalError:
            pass  # gibt es schon (oder ein zweiter Worker war schneller)
    db().commit()


def now():
    return datetime.now().isoformat(timespec="seconds")


def einstellung(key, default=None):
    row = db().execute("SELECT wert FROM einstellung WHERE schluessel=?", (key,)).fetchone()
    return row["wert"] if row else default


def setze_einstellung(key, wert):
    db().execute("INSERT INTO einstellung VALUES (?, ?) "
                 "ON CONFLICT(schluessel) DO UPDATE SET wert=excluded.wert", (key, wert))


FOTO_GROESSE = (450, 570)  # 1,5 x 1,9 cm bei ca. 760 dpi
FOTO_SEITE = FOTO_GROESSE[0] / FOTO_GROESSE[1]


def save_image(file, foto=False):
    """Speichert ein Upload-Bild (Abzeichen/Logo). Fotos laufen über speichere_original + schneide_zu."""
    if not file or not file.filename:
        return None
    if foto:
        orig = speichere_original(file.stream)
        return schneide_zu(orig, None)
    img = ImageOps.exif_transpose(Image.open(file.stream))
    img.thumbnail((800, 800))
    name = f"{uuid.uuid4().hex}.png"
    img.save(os.path.join(UPLOADS, name))
    return name


def speichere_original(stream):
    """Speichert das unbeschnittene Foto (für späteres Drehen/Zuschneiden)."""
    img = ImageOps.exif_transpose(Image.open(stream)).convert("RGB")
    img.thumbnail((2000, 2000))
    name = f"orig_{uuid.uuid4().hex}.jpg"
    img.save(os.path.join(UPLOADS, name), quality=90)
    return name


def zuschnitt_einpassen(z, breite, hoehe):
    """Bringt einen Ausschnitt (Anteile 0..1 im gedrehten Bild) auf das Seitenverhältnis 15:19."""
    x, y, w, h = z["x"] * breite, z["y"] * hoehe, z["w"] * breite, z["h"] * hoehe
    if w / h > FOTO_SEITE:  # zu breit -> seitlich kürzen
        neu = h * FOTO_SEITE
        x, w = x + (w - neu) / 2, neu
    else:  # zu hoch -> oben/unten kürzen, Gesicht eher im oberen Drittel
        neu = w / FOTO_SEITE
        y, h = y + (h - neu) * 0.35, neu
    return {"r": z.get("r", 0), "x": x / breite, "y": y / hoehe, "w": w / breite, "h": h / hoehe}


def drehe(img, grad):
    return {90: img.transpose(Image.Transpose.ROTATE_270), 180: img.transpose(Image.Transpose.ROTATE_180),
            270: img.transpose(Image.Transpose.ROTATE_90)}.get(grad % 360, img)


def schneide_zu(original, z):
    """Erzeugt das Schild-Foto aus dem Original. z = {r: Drehung im Uhrzeigersinn, x, y, w, h: Anteile 0..1}."""
    img = drehe(Image.open(os.path.join(UPLOADS, original)).convert("RGB"), (z or {}).get("r", 0))
    if not z or not z.get("w"):
        z = zuschnitt_einpassen({"r": (z or {}).get("r", 0), "x": 0, "y": 0, "w": 1, "h": 1}, *img.size)
    bw, bh = img.size
    box = (round(z["x"] * bw), round(z["y"] * bh), round((z["x"] + z["w"]) * bw), round((z["y"] + z["h"]) * bh))
    img = img.crop(box).resize(FOTO_GROESSE, Image.LANCZOS)
    name = f"{uuid.uuid4().hex}.jpg"
    img.save(os.path.join(UPLOADS, name), quality=90)
    return name


def abzeichen_nach_kategorie():
    rows = db().execute("SELECT * FROM abzeichen ORDER BY kategorie, sortierung, name").fetchall()
    out = {k: [] for k in KATEGORIEN}
    for r in rows:
        out.setdefault(r["kategorie"], []).append(r)
    return out


MITGLIED_SQL = (
    "SELECT m.*, (d.mitglied_id IS NOT NULL) AS in_druckliste, "
    + ", ".join(f"{s}.bild AS {s}_bild, {s}.name AS {s}_name" for s in SLOTS)
    + " FROM mitglied m LEFT JOIN druckliste d ON d.mitglied_id = m.id "
    + " ".join(f"LEFT JOIN abzeichen {s} ON {s}.id = m.{s}_id" for s in SLOTS)
)


def standard_logos():
    """Logo je Gruppe, wenn kein Foto/eigenes Logo gesetzt ist (z. B. DJF-Logo, Wappen)."""
    out = {}
    for gr in GRUPPEN:
        aid = einstellung(f"logo_{gr}")
        if aid:
            row = db().execute("SELECT bild FROM abzeichen WHERE id=?", (aid,)).fetchone()
            out[gr] = row["bild"] if row else None
    return out


@app.context_processor
def globals_():
    n = db().execute("SELECT COUNT(*) FROM druckliste").fetchone()[0]
    return {"GRUPPEN": GRUPPEN, "KATEGORIEN": KATEGORIEN, "FARBEN": FARBEN, "druck_anzahl": n, "VERSION": VERSION, "M": masse(),
            "standard_logo": standard_logos()}


MASSE_STANDARD = {"breite": 80.0, "hoehe": 22.0, "rand_oben": 1.5, "rand_unten": 1.5}
SEITE = (210.0, 297.0, 10.0)  # A4 und Mindestrand in mm


def masse():
    """Druckmaße aus den Einstellungen plus daraus berechnete Werte (alles in mm)."""
    m = {k: float(einstellung(f"mass_{k}", v) or v) for k, v in MASSE_STANDARD.items()}
    m["schild"] = round(m["hoehe"] - m["rand_oben"] - m["rand_unten"], 2)   # Höhe des eigentlichen Schilds
    m["foto"] = round(m["schild"] * 15 / 19, 2)                            # Foto behält 1,5 : 1,9
    m["rechts_ff"] = 20.0                                                   # Dienstgrad + Zusatz
    m["name"] = round(m["breite"] - m["foto"] - m["rechts_ff"], 2)          # Namensfeld nimmt den Rest
    m["spalten"] = max(1, int((SEITE[0] - 2 * SEITE[2]) // m["breite"]))
    m["reihen"] = max(1, int((SEITE[1] - 2 * SEITE[2]) // m["hoehe"]))
    m["pro_seite"] = m["spalten"] * m["reihen"]
    m["links"] = round((SEITE[0] - m["spalten"] * m["breite"]) / 2, 2)
    m["oben"] = round((SEITE[1] - m["reihen"] * m["hoehe"]) / 2, 2)
    m["schrift"] = round(16 * m["schild"] / 19, 1)
    return m


def masse_pruefen(werte):
    """Fehlermeldung oder None."""
    b, h, o, u = (werte[k] for k in ("breite", "hoehe", "rand_oben", "rand_unten"))
    if not 50 <= b <= 190:
        return "Die Gesamtbreite muss zwischen 50 und 190 mm liegen."
    if not 10 <= h <= 100:
        return "Die Gesamthöhe muss zwischen 10 und 100 mm liegen."
    if o < 0 or u < 0:
        return "Ränder dürfen nicht negativ sein."
    schild = h - o - u
    if schild < 8:
        return "Nach Abzug der Ränder bleiben weniger als 8 mm für das Schild."
    if b - schild * 15 / 19 - 20 < 25:
        return "Bei dieser Breite bleibt zu wenig Platz für den Namen (mindestens 25 mm)."
    return None


def normname(text):
    return " ".join((text or "").split()).casefold()


def finde_dubletten(vorname, nachname, ohne_id=None, gruppe=None):
    """Mitglieder mit gleichem Vor- und Nachnamen (Groß-/Kleinschreibung und Leerzeichen egal),
    optional nur in einer Gruppe. Gäste sind ausgenommen, weil dort „Gast / FF …“ absichtlich
    mehrfach vorkommt. Dieselbe Person in FF und JF ist erlaubt (z. B. Betreuer)."""
    v, n = normname(vorname), normname(nachname)
    if not (v or n):
        return []
    return [r for r in db().execute("SELECT id, gruppe, vorname, nachname, aktiv FROM mitglied WHERE gruppe != 'GAST'")
            if normname(r["vorname"]) == v and normname(r["nachname"]) == n and r["id"] != ohne_id
            and (gruppe is None or r["gruppe"] == gruppe)]


def ist_neu(r):
    return bool(r["aktiv"]) and (not r["gedruckt"] or (r["geaendert"] or "") > r["gedruckt"])


app.jinja_env.globals["ist_neu"] = ist_neu


# ---------------------------------------------------------------- Dateien
@app.route("/media/<path:name>")
def media(name):
    return send_from_directory(UPLOADS, name)


@app.route("/fonts/<path:name>")
def fonts(name):
    return send_from_directory(FONTS, name)


# ---------------------------------------------------------------- Übersicht
@app.route("/")
def start():
    stats = {}
    for gr in GRUPPEN:
        rows = db().execute(MITGLIED_SQL + " WHERE m.gruppe=? AND m.aktiv=1", (gr,)).fetchall()
        stats[gr] = {"aktiv": len(rows), "neu": sum(ist_neu(r) for r in rows)}
    return render_template("start.html", stats=stats)


@app.route("/gruppe/<gruppe>")
def gruppe(gruppe):
    if gruppe not in GRUPPEN:
        abort(404)
    filt = request.args.get("filter", "aktiv")
    q = request.args.get("q", "").strip()
    sql, args = MITGLIED_SQL + " WHERE m.gruppe = ?", [gruppe]
    if filt == "aktiv":
        sql += " AND m.aktiv = 1"
    elif filt == "inaktiv":
        sql += " AND m.aktiv = 0"
    elif filt == "neu":
        sql += " AND m.aktiv = 1 AND (m.gedruckt IS NULL OR m.geaendert > m.gedruckt)"
    if q:
        sql += " AND (m.vorname LIKE ? OR m.nachname LIKE ?)"
        args += [f"%{q}%", f"%{q}%"]
    sql += " ORDER BY m.nachname, m.vorname"
    rows = db().execute(sql, args).fetchall()
    return render_template("gruppe.html", gr=gruppe, rows=rows, filt=filt, q=q)


# ---------------------------------------------------------------- Mitglied
@app.route("/gruppe/<gruppe>/neu", methods=["GET", "POST"])
@app.route("/mitglied/<int:mid>", methods=["GET", "POST"])
def mitglied(gruppe=None, mid=None):
    m = None
    if mid:
        m = db().execute(MITGLIED_SQL + " WHERE m.id=?", (mid,)).fetchone() or abort(404)
        gruppe = m["gruppe"]
    if gruppe not in GRUPPEN:
        abort(404)
    if request.method == "POST":
        f = request.form
        werte = {
            "gruppe": gruppe,
            "vorname": f.get("vorname", "").strip(),
            "nachname": f.get("nachname", "").strip(),
            "aktiv": 1 if f.get("aktiv") else 0,
            "farbe": f.get("farbe") if f.get("farbe") in FARBEN and gruppe == "FF" else "weiss",
            "geaendert": now(),
        }
        for s in SLOTS:
            werte[f"{s}_id"] = int(f[f"{s}_id"]) if f.get(f"{s}_id") else None
        doppelt = [] if gruppe == "GAST" else finde_dubletten(werte["vorname"], werte["nachname"], mid, gruppe)
        if doppelt and not f.get("dublette_ok"):
            flash(f"Nicht gespeichert: {werte['vorname']} {werte['nachname']} gibt es in dieser Gruppe schon. "
                  "Bitte bestätigen, wenn es eine andere Person ist.")
            ansicht = {**(dict(m) if m else {"id": None, "foto": None, "foto_original": None,
                                                   "foto_zuschnitt": None, "logo_bild": None}),
                       **werte, "in_druckliste": bool(f.get("drucken"))}
            for s in SLOTS:  # Bilder für die Vorschau
                row = db().execute("SELECT bild FROM abzeichen WHERE id=?", (werte[f"{s}_id"],)).fetchone()
                ansicht[f"{s}_bild"] = row["bild"] if row else None
            return render_template("mitglied.html", m=ansicht, gr=gruppe, abz=abzeichen_nach_kategorie(),
                                   slots=SLOTS_JE_GRUPPE[gruppe], doppelt=doppelt)
        werte.update(foto_werte(f, request.files.get("foto"), m))

        if m and not any(werte[k] != m[k] for k in werte if k != "geaendert"):
            flash("Keine Änderungen – nichts gespeichert.")  # z. B. etwas geändert und wieder zurückgesetzt
        elif mid:
            sets = ", ".join(f"{k}=?" for k in werte)
            db().execute(f"UPDATE mitglied SET {sets} WHERE id=?", [*werte.values(), mid])
            flash(f"{werte['vorname']} {werte['nachname']} gespeichert.")
        else:
            cols = ", ".join(werte)
            mid = db().execute(f"INSERT INTO mitglied ({cols}) VALUES ({', '.join('?' * len(werte))})",
                               list(werte.values())).lastrowid
            flash(f"{werte['vorname']} {werte['nachname']} gespeichert.")
        if f.get("drucken"):
            db().execute("INSERT OR IGNORE INTO druckliste VALUES (?, ?)", (mid, now()))
        db().commit()
        if f.get("weiter"):
            return redirect(url_for("mitglied", gruppe=gruppe))
        return redirect(url_for("gruppe", gruppe=gruppe))
    return render_template("mitglied.html", m=m, gr=gruppe, abz=abzeichen_nach_kategorie(),
                           slots=SLOTS_JE_GRUPPE[gruppe])


def lies_zuschnitt(text):
    """Ausschnitt aus dem Foto-Editor: {"r": 0/90/180/270, "x", "y", "w", "h"} als Anteile 0..1."""
    try:
        z = json.loads(text or "")
        z = {"r": int(z.get("r", 0)) % 360, **{k: round(min(max(float(z[k]), 0.0), 1.0), 4) for k in "xywh"}}
        return z if z["w"] > 0 and z["h"] > 0 else None
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


def foto_werte(f, datei, m):
    """Liefert die geänderten Foto-Spalten. Unverändertes Foto -> die alten Werte, damit nichts als geändert gilt."""
    alt = {"foto": m["foto"] if m else None, "foto_original": m["foto_original"] if m else None,
           "foto_zuschnitt": m["foto_zuschnitt"] if m else None}
    z = lies_zuschnitt(f.get("foto_zuschnitt"))
    if datei and datei.filename:
        orig = speichere_original(datei.stream)
        return {"foto": schneide_zu(orig, z), "foto_original": orig, "foto_zuschnitt": json.dumps(z) if z else None}
    if f.get("foto_loeschen"):
        return {"foto": None, "foto_original": None, "foto_zuschnitt": None}
    if z and alt["foto"] and lies_zuschnitt(alt["foto_zuschnitt"]) != z:
        orig = alt["foto_original"] or alt["foto"]  # alte Fotos ohne Original: das bisherige Bild ist das Original
        return {"foto": schneide_zu(orig, z), "foto_original": orig, "foto_zuschnitt": json.dumps(z)}
    return alt


@app.route("/dubletten/pruefen")
def dubletten_pruefen():
    """Für die Live-Prüfung im Formular."""
    if request.args.get("gruppe") == "GAST":
        return {"treffer": []}
    treffer = finde_dubletten(request.args.get("vorname"), request.args.get("nachname"),
                              request.args.get("id", type=int))
    gr = request.args.get("gruppe")
    return {"treffer": [{"id": r["id"], "name": f"{r['vorname']} {r['nachname']}", "gleich": r["gruppe"] == gr,
                         "gruppe": GRUPPEN[r["gruppe"]]["kurz"], "aktiv": bool(r["aktiv"]),
                         "url": url_for("mitglied", mid=r["id"])} for r in treffer]}


@app.route("/mitglied/<int:mid>/loeschen", methods=["POST"])
def mitglied_loeschen(mid):
    row = db().execute("SELECT gruppe FROM mitglied WHERE id=?", (mid,)).fetchone() or abort(404)
    db().execute("DELETE FROM mitglied WHERE id=?", (mid,))
    db().commit()
    return redirect(url_for("gruppe", gruppe=row["gruppe"]))


# ---------------------------------------------------------------- Druckliste
@app.route("/druckliste/aendern", methods=["POST"])
def druckliste_aendern():
    ids = [int(i) for i in request.form.getlist("ids")]
    aktion = request.form.get("aktion", "hinzu")
    if aktion == "leeren":
        db().execute("DELETE FROM druckliste")
    for i in ids:
        if aktion == "hinzu":
            db().execute("INSERT OR IGNORE INTO druckliste VALUES (?, ?)", (i, now()))
        elif aktion == "weg":
            db().execute("DELETE FROM druckliste WHERE mitglied_id=?", (i,))
    db().commit()
    if request.headers.get("X-Requested-With") == "fetch":
        return {"anzahl": db().execute("SELECT COUNT(*) FROM druckliste").fetchone()[0]}
    return redirect(request.referrer or url_for("druckliste"))


@app.route("/druckliste")
def druckliste():
    rows = db().execute(MITGLIED_SQL + " WHERE d.mitglied_id IS NOT NULL "
                        "ORDER BY m.gruppe, m.nachname, m.vorname").fetchall()
    return render_template("druckliste.html", rows=rows)


def lade_auswahl(ids):
    if not ids:
        return []
    rows = db().execute(MITGLIED_SQL + f" WHERE m.id IN ({','.join('?' * len(ids))})", ids).fetchall()
    by_id = {r["id"]: r for r in rows}
    return [by_id[i] for i in ids if i in by_id]


@app.route("/druck", methods=["POST"])
def druck():
    ids = [int(i) for i in request.form.getlist("ids")]
    leer = int(request.form.get("leer") or 0)  # leere Felder am Anfang (Restbogen)
    rows = [None] * leer + lade_auswahl(ids)
    if request.form.get("format") == "html":
        return render_template("druck.html", rows=rows, media="/media/", fonts="/fonts/", vorschau=True)
    from weasyprint import HTML
    html = render_template("druck.html", rows=rows, media=f"file://{UPLOADS}/", fonts=f"file://{FONTS}/")
    pdf = HTML(string=html).write_pdf()
    if request.form.get("markieren") and ids:
        ph = ",".join("?" * len(ids))
        db().execute(f"UPDATE mitglied SET gedruckt=? WHERE id IN ({ph})", [now(), *ids])
        db().execute(f"DELETE FROM druckliste WHERE mitglied_id IN ({ph})", ids)
        db().commit()
    name = f"Namensschilder_{datetime.now():%Y-%m-%d}.pdf"
    return Response(pdf, mimetype="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{name}"'})


# ---------------------------------------------------------------- Einstellungen
def name_mit_stufe(f):
    """Jugendflamme: Name aus der gewählten Stufe ableiten, solange noch kein eigener vergeben ist."""
    name = f.get("name", "").strip()
    if f.get("kategorie") == "jf_flamme" and f.get("sortierung") and (not name or name.startswith(("Import", "Stufe"))):
        return f"Stufe {f['sortierung']}"
    return name or "Ohne Namen"


@app.route("/abzeichen", methods=["GET", "POST"])
def abzeichen():
    if request.method == "POST":
        f = request.form
        if f.get("loeschen"):
            db().execute("DELETE FROM abzeichen WHERE id=?", (int(f["loeschen"]),))
        elif f.get("id"):
            bild = save_image(request.files.get("bild"))
            db().execute("UPDATE abzeichen SET name=?, sortierung=?, kategorie=? WHERE id=?",
                         (name_mit_stufe(f), int(f.get("sortierung") or 0), f["kategorie"], int(f["id"])))
            if bild:
                db().execute("UPDATE abzeichen SET bild=? WHERE id=?", (bild, int(f["id"])))
        else:
            bild = save_image(request.files.get("bild"))
            vorhanden = db().execute("SELECT id FROM abzeichen WHERE kategorie='jf_spange'").fetchone()
            if f["kategorie"] == "jf_spange" and vorhanden:  # es gibt nur eine Leistungsspange
                db().execute("UPDATE abzeichen SET bild=?, name=? WHERE id=?", (bild, f["name"], vorhanden["id"]))
            else:
                db().execute("INSERT INTO abzeichen (kategorie, name, bild, sortierung) VALUES (?,?,?,?)",
                             (f["kategorie"], name_mit_stufe(f), bild, int(f.get("sortierung") or 0)))
        db().commit()
        return redirect(url_for("abzeichen") + "#" + f.get("kategorie", ""))
    return render_template("abzeichen.html", abz=abzeichen_nach_kategorie())


@app.route("/einstellungen", methods=["GET", "POST"])
def einstellungen():
    if request.method == "POST":
        f = request.form
        if f.get("aktion") == "logos":
            for gr in GRUPPEN:
                setze_einstellung(f"logo_{gr}", f.get(f"logo_{gr}") or "")
            flash("Standard-Logos gespeichert.")
        elif f.get("aktion") == "masse":
            if f.get("standard"):
                werte = dict(MASSE_STANDARD)
            else:
                try:
                    werte = {k: round(float(f.get(k, "").replace(",", ".")), 2) for k in MASSE_STANDARD}
                except ValueError:
                    werte = None
            fehler = "Bitte nur Zahlen eintragen." if werte is None else masse_pruefen(werte)
            if fehler:
                flash(f"Maße nicht gespeichert: {fehler}")
            else:
                for k, v in werte.items():
                    setze_einstellung(f"mass_{k}", str(v))
                flash("Druckmaße gespeichert.")
        elif f.get("aktion") == "schrift":
            for feld, ziel in (("regular", "BerlinTypeOffice-Regular.ttf"),
                               ("bold", "BerlinTypeOffice-Bold.ttf")):
                datei = request.files.get(feld)
                if datei and datei.filename:
                    datei.save(os.path.join(FONTS, ziel))
            flash("Schrift gespeichert.")
        elif f.get("aktion") == "import":
            import import_docx
            datei = request.files.get("datei")
            if datei and datei.filename:
                pfad = os.path.join(DATA, f"import_{uuid.uuid4().hex}.docx")
                datei.save(pfad)
                try:
                    flash(import_docx.importiere(pfad, f.get("gruppe", "FF"), db()))
                finally:
                    os.remove(pfad)
        db().commit()
        return redirect(url_for("einstellungen"))
    schriften = {n: os.path.exists(os.path.join(FONTS, n))
                 for n in ("BerlinTypeOffice-Regular.ttf", "BerlinTypeOffice-Bold.ttf")}
    gruppen_doppelt = {}
    for r in db().execute("SELECT id, gruppe, vorname, nachname, aktiv FROM mitglied WHERE gruppe != 'GAST'"):
        gruppen_doppelt.setdefault((r["gruppe"], normname(r["vorname"]), normname(r["nachname"])), []).append(r)
    dubletten = [v for v in gruppen_doppelt.values() if len(v) > 1]
    return render_template("einstellungen.html", logos=abzeichen_nach_kategorie()["logo"], dubletten=dubletten,
                           aktuell={gr: einstellung(f"logo_{gr}") for gr in GRUPPEN},
                           schriften=schriften)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000, debug=True)
