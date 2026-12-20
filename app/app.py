"""Namensschilder FF / JF – kleine Web-App mit SQLite und PDF-Druck."""
import os
import sqlite3
import uuid
from datetime import datetime

from flask import (Flask, Response, abort, flash, g, redirect, render_template,
                   request, send_from_directory, url_for)
from PIL import Image, ImageOps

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


with app.app_context():
    db().executescript(SCHEMA)
    spalten = {r["name"] for r in db().execute("PRAGMA table_info(mitglied)")}
    if "farbe" not in spalten:  # ab Version 0.2
        db().execute("ALTER TABLE mitglied ADD COLUMN farbe TEXT NOT NULL DEFAULT 'weiss'")
        db().commit()


def now():
    return datetime.now().isoformat(timespec="seconds")


def einstellung(key, default=None):
    row = db().execute("SELECT wert FROM einstellung WHERE schluessel=?", (key,)).fetchone()
    return row["wert"] if row else default


def setze_einstellung(key, wert):
    db().execute("INSERT INTO einstellung VALUES (?, ?) "
                 "ON CONFLICT(schluessel) DO UPDATE SET wert=excluded.wert", (key, wert))


def save_image(file, foto=False):
    """Speichert ein Upload-Bild. Fotos werden auf 15:19 (1,5 x 1,9 cm) zugeschnitten."""
    if not file or not file.filename:
        return None
    img = ImageOps.exif_transpose(Image.open(file.stream))
    if foto:
        img = ImageOps.fit(img.convert("RGB"), (450, 570), Image.LANCZOS, centering=(0.5, 0.35))
        name = f"{uuid.uuid4().hex}.jpg"
        img.save(os.path.join(UPLOADS, name), quality=90)
    else:
        img.thumbnail((800, 800))
        name = f"{uuid.uuid4().hex}.png"
        img.save(os.path.join(UPLOADS, name))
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
    return {"GRUPPEN": GRUPPEN, "KATEGORIEN": KATEGORIEN, "FARBEN": FARBEN, "druck_anzahl": n,
            "standard_logo": standard_logos()}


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
        foto = save_image(request.files.get("foto"), foto=True)
        if foto:
            werte["foto"] = foto
        elif f.get("foto_loeschen"):
            werte["foto"] = None
        if mid:
            sets = ", ".join(f"{k}=?" for k in werte)
            db().execute(f"UPDATE mitglied SET {sets} WHERE id=?", [*werte.values(), mid])
        else:
            cols = ", ".join(werte)
            mid = db().execute(f"INSERT INTO mitglied ({cols}) VALUES ({', '.join('?' * len(werte))})",
                               list(werte.values())).lastrowid
        if f.get("drucken"):
            db().execute("INSERT OR IGNORE INTO druckliste VALUES (?, ?)", (mid, now()))
        db().commit()
        flash(f"{werte['vorname']} {werte['nachname']} gespeichert.")
        if f.get("weiter"):
            return redirect(url_for("mitglied", gruppe=gruppe))
        return redirect(url_for("gruppe", gruppe=gruppe))
    return render_template("mitglied.html", m=m, gr=gruppe, abz=abzeichen_nach_kategorie(),
                           slots=SLOTS_JE_GRUPPE[gruppe])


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
    return render_template("einstellungen.html", logos=abzeichen_nach_kategorie()["logo"],
                           aktuell={gr: einstellung(f"logo_{gr}") for gr in GRUPPEN},
                           schriften=schriften)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000, debug=True)
