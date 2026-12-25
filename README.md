# Entspannt Reisen

[![Tests](https://github.com/J-Wintercodes/entspannt-reisen/actions/workflows/tests.yml/badge.svg)](https://github.com/J-Wintercodes/entspannt-reisen/actions/workflows/tests.yml)

Windows-App, die aus einer Bahnfahrt einen Lernplan macht. Sie nimmt die
gebuchte Verbindung, verteilt offene Übungsblätter auf die Fahrzeit und passt
den Plan an, wenn der Zug Verspätung hat.

*Windows desktop app that turns a train journey into a study plan and adjusts it to live delays.*

## Funktionen

- **Reise übernehmen:** Verbindungen kommen aus dem eigenen bahn.de-Konto.
- **Live-Verspätungen:** Jede Minute werden die Echtzeitdaten der Bahn abgefragt und in Plan und Timer eingerechnet. Ohne Netz läuft der Timer weiter, Verspätungen lassen sich dann von Hand eintragen.
- **Plan nach Situation:** Im Sitzen gibt es Aufgaben am Laptop, im vollen Regio nur Theorie am Handy. Umstiege unter 25 Minuten sind Pause, aus längeren wird teilweise Lernzeit.
- **Zusammenfassungen:** Gemini oder Claude fasst den Stoff passend zur verfügbaren Zeit zusammen. Die App macht daraus PDFs für Laptop und Handy.
- **Kalender und NotebookLM:** Export des Plans als `.ics`, dazu Quellskripte für Lernvideos und Podcasts.

## Start

Benötigt Windows, Python 3.12 und Chrome oder Edge für den PDF-Druck.

```powershell
git clone https://github.com/J-Wintercodes/entspannt-reisen.git
cd entspannt-reisen
pip install -r requirements.txt
playwright install chromium
pythonw EntspanntReisen.pyw
```

Beim ersten Start ist eine erfundene Beispielreise geladen. Für die
Zusammenfassungen braucht es eine angemeldete Gemini- oder Claude-CLI oder einen
API-Key (in den Einstellungen).

<details>
<summary>Eigene Ordner einstellen</summary>

Liegen die Vorlesungsordner nicht neben dem Programm, daneben die Datei
`.entspannt_pfade.json` anlegen (wird von Git ignoriert, beide Angaben optional):

```json
{
  "root": "D:\\Uni",
  "phone_dir": "D:\\OneDrive"
}
```

`root` ist der Ordner mit den Vorlesungsordnern, `phone_dir` der Cloud-Ordner für
die Handy-PDFs.

</details>

## Technik

| Bereich | Umsetzung |
|---|---|
| Oberfläche | CustomTkinter, Hintergrundarbeit in Threads |
| Bahndaten | Playwright für das bahn.de-Konto, IRIS-Schnittstelle für Echtzeitdaten |
| Zuordnung Vorlesung zu Übungsblatt | TF-IDF über den PDF-Text mit monotoner Ausrichtung, ohne KI |
| PDF | Markdown zu HTML (mit Formeln und Mermaid-Diagrammen), Druck über den Browser |
| Tests | pytest für Zeitplan, HTML-Filter und Skriptplanung |

- `EntspanntReisen.pyw`: Oberfläche, Zeitplan, Bahn-Anbindung und PDF-Erzeugung
- `notebooklm_media.py`: Planung und Prüfung der NotebookLM-Skripte, nur Standardbibliothek

```powershell
pip install pytest
python -m pytest
```

## Sicherheit

- API-Keys, Bahn-Login und Reisedaten liegen nur lokal in `.entspannt_reisen.json`, nicht im Repository.
- Lernunterlagen gelten als fremde Inhalte: Die KI-Kommandozeilen laufen nur mit Leserechten.
- Antworten der KI gehen vor dem PDF-Druck durch einen HTML-Filter mit Positivliste.

## Grenzen

- Fächer und Ordnernamen sind auf ein bestimmtes Semester zugeschnitten (`GROUPS` in `EntspanntReisen.pyw`).
- Die Bahn-Schnittstellen sind nicht für Dritte dokumentiert und können sich ändern.

## Schrift

Die Oberfläche nutzt [Fira Sans](https://github.com/mozilla/Fira) unter der
[SIL Open Font License](fonts/OFL.txt).

Privates Projekt ohne Verbindung zur Deutschen Bahn.
