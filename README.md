# Garmin RSD Offline Viewer

Ein unabhängiges Werkzeug zur lokalen Auswertung von Garmin-RSD-Sonaraufnahmen (SideVü, ClearVü und traditionelles CHIRP). Der Konverter erzeugt eine eigenständige HTML-Datei; zum Anzeigen ist keine Internetverbindung erforderlich. Das Projekt ist kein offizielles Angebot von Garmin.

## A note from the maintainer

I maintain this viewer for a local use case in the Schwalm-Eder district in Germany. When I review a Garmin sonar recording, I want to be able to go back to an echo and see where the boat was without uploading either the recording or its GPS track. The viewer already turns a recording into an HTML file that opens offline. It keeps recorded boat positions separate from estimated target positions, which still need to be checked in the field.

With support from Codex for Open Source, I'd start by writing repeatable tests for incomplete recordings and missing GPS data. Then I'd document how to check the estimates against a known underwater target, so someone outside the project can repeat the test without access to our recordings. I also want to try an optional local model that suggests parts of the image for a person to review. That feature is planned, not shipped. The viewer will remain usable without it.

My current Codex usage limit makes it hard to keep working on the viewer consistently. When I hit the limit during debugging or test development, I have to pause that work until it resets. More included usage would let me finish those tasks without splitting them across several sessions.

## Einrichtung und Start

Voraussetzung: Python 3.9 oder neuer. Im Projektordner:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python konvertieren.py /pfad/zur/aufnahme.RSD --no-open
```

Öffne anschließend `Exporte/<Ergebnisordner>/Garmin-Sonar-Offline.html` im Browser. Auf macOS kannst du nach der Einrichtung alternativ `Garmin-RSD-oeffnen.command` im Finder öffnen und eine Aufnahme auswählen. `Ansicht.html` ist die Vorlage, nicht der fertige Viewer.

## Daten und Grenzen

- Bootspositionen stammen aus der Aufnahme. Geschätzte SideVü-Zielpositionen sind separat gekennzeichnet und müssen im Feld anhand bekannter Ziele überprüft werden. Die Software ist nicht als alleinige Entscheidungsgrundlage vorgesehen.
- Die Übernahme einer ab Wasseroberfläche gemessenen Pingtiefe setzt voraus, dass der Geber 20 cm unter Wasser sitzt. Bei anderer Einbautiefe die Geberhöhe über Grund manuell eingeben.
- RSD-Dateien und GPS-Daten werden lokal verarbeitet. Ausgaben können Sonarbilder und GPS-Koordinaten enthalten. Bitte keine echten Aufnahmen, Exporte, GPS-Spuren oder internen Einsatzdetails in Issues oder Pull Requests hochladen.

## Geplante Erweiterungen

- Reproduzierbare Importtests mit synthetischen Testdaten, Setup-Tests auf weiteren Systemen und Dokumentation der Feldvalidierung.
- **Optionale lokale KI zur Sichtung (noch nicht implementiert):** Ein Modell soll auf dem eigenen Rechner laufen und auffällige Bildbereiche zur manuellen Prüfung vorschlagen. Sonaraufnahmen und GPS-Daten sollen dafür nicht an einen Cloud-Dienst übertragen werden. Die Vorschläge sind keine bestätigten Funde. Der Viewer soll weiterhin ohne KI nutzbar bleiben.

Der RSD-Decoder basiert auf [PINGVerter](https://github.com/CameronBodine/PINGVerter) von Cameron Bodine, das separat als Abhängigkeit installiert wird.
