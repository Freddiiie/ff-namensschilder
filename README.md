# Namensschilder FF / JF

Kleine Web-App zum Verwalten der Mitglieder von Freiwilliger Feuerwehr, Jugendfeuerwehr und Gästen
und zum gezielten Drucken der Namensschilder im Layout der bisherigen Word-Vorlagen.

* **Getrennte Bereiche** für Feuerwehr (rot), Jugendfeuerwehr (blau/gelb) und Gäste, jeweils mit Schild-Vorschau.
* **Funktion bei der FF**: Namensfeld weiß (Standard), gelb (Truppführer) oder rot (Gruppenführer), Schrift immer schwarz.
* **Dublettenprüfung**: gleiche Person in derselben Gruppe wird beim Anlegen und beim Import erkannt
  (Gäste ausgenommen). *Einstellungen* zeigt eine Liste möglicher Dubletten.
* **Druckliste**: Schilder aus allen Bereichen sammeln, dann als PDF drucken.
  Der Filter **„Neu zu drucken“** zeigt alles, was seit dem letzten Druck geändert wurde.
* **Abzeichen** (Dienstgrade, Maschinist B/C/C1, RH/RS/NS/NA/RA, Jugendflamme, Leistungsspange, Logos) einmal hochladen, dann per Klick zuweisen.
* **Import** der alten Word-Dateien über *Einstellungen*, inklusive Zuschnitt und Drehung der Fotos aus Word.
* **Foto bearbeiten**: drehen, verschieben und zoomen, das Original bleibt gespeichert.
* **PDF** mit exakten Maßen wie die Vorlage: Schild 80 × 19 mm mit je 1,5 mm Rand oben und unten (Zuschnitt 80 × 22 mm), Foto 1,5 × 1,9 cm,
  24 Schilder pro A4-Seite mit durchgezogenen Schnittlinien wie in der Word-Vorlage.
  Immer mit **100 % / „Tatsächliche Größe“** drucken.
* **Druckmaße einstellbar** (*Einstellungen → Druckmaße*): Gesamtbreite, Gesamthöhe, Rand oben und unten.
  Foto, Schrift und Abzeichen wachsen mit, Spalten und Reihen pro Seite werden automatisch berechnet.
  „Standard“ setzt auf 80 × 22 mm mit 1,5 mm Rand zurück.
* Die **Versionsnummer** steht oben links neben dem App-Namen.

Technik: ein Container (Python/Flask, SQLite, WeasyPrint). Alle Daten liegen im Volume `namensschilder-daten`.

## Einrichtung mit Dockhand

1. In Dockhand unter *Git* das Repository hinzufügen
   (privates Repo: Zugang per GitHub-Token als Passwort oder per SSH-Deploy-Key).
2. Einen Git-Stack anlegen: Branch `main`, Compose-Pfad `compose.yaml`, Ziel-Umgebung **docker2**.
3. Optional Stack-Variablen setzen:
   * `PORT` (Standard `8085`)
   * `SECRET_KEY` (beliebige lange Zeichenkette)
4. Deployen. Danach läuft die App unter `http://docker2:8085`.

Das Image wird bei jedem Deploy direkt aus dem Repo gebaut (`pull_policy: build`), es ist also kein
Registry-Login nötig. Updates: Änderungen pushen und in Dockhand „Sync & Deploy“ drücken
oder den Webhook bzw. Auto-Sync von Dockhand nutzen.

## Ohne Dockhand

```bash
git clone <repo-url> namensschilder && cd namensschilder
docker compose up -d --build
```

## Erste Schritte in der App

1. **Einstellungen → Word-Schilder importieren**: die beiden alten .docx-Dateien hochladen
   (Art „Feuerwehr“ für weiß, gelb und rot, „Jugendfeuerwehr“ für die blaue Vorlage).
   Gelbe und rote Schilder werden automatisch als Truppführer bzw. Gruppenführer erkannt,
   gleiche Abzeichen aus mehreren Dateien werden nur einmal angelegt.
2. **Abzeichen**: die importierten Bilder heißen „Import 1, 2, …“. Einmal richtig benennen (FM, OFM, RS, C1 …),
   bei der Jugendflamme die Stufe 1–3 wählen und fehlende Bilder ergänzen.
3. **Einstellungen → Logo im Fotofeld**: prüfen, dass Jugendfeuerwehr das DJF-Logo und Gäste das Wappen haben.
4. Optional die Schrift *Berlin Type Office* hochladen (Regular und Bold). Ohne sie wird eine Ersatzschrift verwendet.

## Sicherung

Das Docker-Volume `namensschilder-daten` sichern (enthält Datenbank, Fotos, Abzeichen und Schrift), z. B.:

```bash
docker run --rm -v namensschilder_namensschilder-daten:/data -v "$PWD":/backup alpine \
  tar czf /backup/namensschilder-$(date +%F).tgz -C /data .
```

Der genaue Volume-Name steht in `docker volume ls`.

## Datenschutz

Die App hat **keinen Login** und ist nur für das lokale Netz gedacht. Nicht ins Internet freigeben,
oder einen Reverse-Proxy mit Anmeldung davorsetzen: gespeichert werden Fotos und Namen, auch von Minderjährigen.
