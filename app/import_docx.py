"""Einmaliger Import der bestehenden Word-Namensschilder in die Datenbank.

Am einfachsten über die Weboberfläche: Einstellungen -> Import aus Word.
Alternativ im Container:
    docker compose exec app python import_docx.py /data/ff.docx FF

Gleiche Bilder werden nur einmal als Abzeichen angelegt ("Import 1", "Import 2", …).
Danach unter "Abzeichen & Dienstgrade" sinnvoll benennen (OFM, RS, C1, Stufe 3 …).
"""
import io
import os
import re
import sys
import zipfile
import xml.etree.ElementTree as ET

from PIL import Image, ImageChops, ImageOps

from werkzeug.datastructures import FileStorage

import app as webapp

NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}
W = "{%s}" % NS["w"]
R_EMBED = "{%s}embed" % NS["r"]
HALBE_HOEHE_EMU = 170000  # Bild weiter unten als ~4,7 mm im Feld -> untere Zeile


def text(el):
    return "".join(t.text or "" for t in el.iter(W + "t")).strip()


def bilder(cell, rels, zf):
    """Liefert [(bytes, unten?)] aller Bilder einer Zelle."""
    out = []
    for drawing in cell.iter(W + "drawing"):
        blip = drawing.find(".//a:blip", NS)
        if blip is None or blip.get(R_EMBED) not in rels:
            continue
        off = drawing.find("wp:anchor/wp:positionV/wp:posOffset", NS)
        unten = off is not None and int(off.text) > HALBE_HOEHE_EMU
        out.append((zf.read("word/" + rels[blip.get(R_EMBED)]), unten))
    return out


def bild_vektor(data):
    """Verkleinertes Bild ohne weißen Rand, um gleiche Abzeichen aus verschiedenen Dateien zu erkennen."""
    try:
        img = Image.open(io.BytesIO(data)).convert("RGBA")
    except Exception:
        return None
    hg = Image.new("RGBA", img.size, "white")
    hg.alpha_composite(img)
    rgb = hg.convert("RGB")
    bbox = ImageOps.invert(rgb.convert("L")).point(lambda p: 255 if p > 24 else 0).getbbox()
    if bbox:
        rgb = rgb.crop(bbox)
    return rgb.resize((48, 48), Image.BOX)


def gleiches_bild(a, b):
    """True, wenn höchstens 0,5 % der Bildpunkte deutlich abweichen."""
    if a is None or b is None:
        return False
    diff = ImageChops.difference(a, b).convert("L").point(lambda p: 255 if p > 33 else 0)
    return diff.histogram()[255] <= 48 * 48 * 0.005


def importiere(pfad, gruppe, db):
    """Importiert eine Word-Datei. Liefert eine kurze Meldung zurück."""
    zf = zipfile.ZipFile(pfad)
    rel_xml = ET.fromstring(zf.read("word/_rels/document.xml.rels"))
    rels = {r.get("Id"): r.get("Target") for r in rel_xml}
    doc = ET.fromstring(zf.read("word/document.xml"))
    tbl = doc.find(".//w:tbl", NS)
    zeilen = [tr for tr in tbl.findall("w:tr", NS) if len(tr.findall("w:tc", NS)) > 2]

    cache = []  # ((kategorie, bildvektor), abzeichen id)
    zaehler = [db.execute("SELECT COUNT(*) FROM abzeichen").fetchone()[0]]
    for row in db.execute("SELECT id, kategorie, bild FROM abzeichen WHERE bild IS NOT NULL"):
        pfad_bild = os.path.join(webapp.UPLOADS, row[2])
        if os.path.exists(pfad_bild):
            with open(pfad_bild, "rb") as fh:
                cache.append(((row[1], bild_vektor(fh.read())), row[0]))
    neu_vorher = len(cache)

    def abz(data, kategorie):
        if kategorie == "jf_spange":  # es gibt nur eine Leistungsspange
            vorhanden = db.execute("SELECT id FROM abzeichen WHERE kategorie='jf_spange'").fetchone()
            if vorhanden:
                return vorhanden[0]
        vektor = bild_vektor(data)
        for (kat, vek), aid in cache:
            if kat == kategorie and gleiches_bild(vek, vektor):
                return aid
        zaehler[0] += 1
        name = webapp.save_image(FileStorage(io.BytesIO(data), filename="x.png"))
        aid = db.execute(
            "INSERT INTO abzeichen (kategorie, name, bild, sortierung) VALUES (?,?,?,?)",
            (kategorie, "Leistungsspange" if kategorie == "jf_spange" else f"Import {zaehler[0]}",
             name, zaehler[0])).lastrowid
        cache.append(((kategorie, vektor), aid))
        return aid

    def standard_logo(gr, aid):
        if not webapp.einstellung(f"logo_{gr}"):
            webapp.setze_einstellung(f"logo_{gr}", str(aid))

    anzahl = 0
    for oben, unten in zip(zeilen[0::2], zeilen[1::2]):
        zo, zu = oben.findall("w:tc", NS), unten.findall("w:tc", NS)
        breite = len(zo) // 2
        for s in range(2):
            co, cu = zo[s * breite:(s + 1) * breite], zu[s * breite:(s + 1) * breite]
            vorname, nachname = text(co[1]), text(cu[1])
            if not (vorname or nachname) or (vorname, nachname) == ("Vorname", "Name"):
                continue
            m = {"gruppe": gruppe, "vorname": vorname, "nachname": nachname}
            if gruppe == "FF":
                shd = co[1].find("w:tcPr/w:shd", NS)
                fill = (shd.get(W + "fill") or "").upper() if shd is not None else ""
                m["farbe"] = {"FFFF00": "gelb", "CC0000": "rot"}.get(fill, "weiss")
            for b, _ in bilder(co[0], rels, zf):
                if gruppe == "FF" and len(b) > 60000:  # echtes Foto
                    m["foto"] = webapp.save_image(FileStorage(io.BytesIO(b), filename="f.jpg"), foto=True)
                else:  # Logo: DJF bzw. Wappen -> Standard-Logo der Gruppe
                    if gruppe == "FF":
                        m["gruppe"] = "GAST"
                        m["farbe"] = "weiss"
                    standard_logo(m["gruppe"], abz(b, "logo"))
            if gruppe == "JF":
                for b, _ in bilder(co[2], rels, zf):
                    m["jf_flamme_id"] = abz(b, "jf_flamme")
                for b, _ in bilder(cu[2], rels, zf):
                    m["jf_spange_id"] = abz(b, "jf_spange")
            else:
                for b, _ in bilder(co[2], rels, zf):
                    m["dienstgrad_id"] = abz(b, "dienstgrad")
                for b, ist_unten in bilder(co[3], rels, zf):
                    m["rd_id" if ist_unten else "masch_id"] = abz(b, "rd" if ist_unten else "masch")
            m["geaendert"] = webapp.now()
            db.execute(f"INSERT INTO mitglied ({', '.join(m)}) VALUES ({', '.join('?' * len(m))})",
                       list(m.values()))
            anzahl += 1
    db.commit()
    return (f"{anzahl} Schilder importiert, {len(cache) - neu_vorher} neue Abzeichen angelegt. "
            "Bitte unter „Abzeichen“ die Namen „Import …“ anpassen.")


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[2] not in ("FF", "JF"):
        sys.exit("Aufruf: python import_docx.py <datei.docx> FF|JF")
    with webapp.app.app_context():
        print(importiere(sys.argv[1], sys.argv[2], webapp.db()))
