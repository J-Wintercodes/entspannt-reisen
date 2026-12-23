# Entspannt Reisen

Bahn-Lernplaner mit KI-Zusammenfasser und Echtzeit-DB-Sync (CustomTkinter-Desktop-App).

## Start

```
pip install -r requirements.txt
playwright install chromium
pythonw EntspanntReisen.pyw
```

Einstellungen (API-Keys, DB-Login, aktuelle Reise) werden lokal in `.entspannt_reisen.json` gespeichert und sind nicht im Repo enthalten.

## Eigene Ordner

Liegen die Vorlesungsordner nicht neben dem Programm, lege daneben die Datei `.entspannt_pfade.json` an (wird von Git ignoriert):

```json
{
  "root": "D:\\Uni",
  "phone_dir": "D:\\OneDrive"
}
```

`root` ist der Ordner mit den Vorlesungsordnern, `phone_dir` der Cloud-Ordner für die Handy-PDFs. Beide Angaben sind optional.

## Sicherheit

Lernunterlagen gelten als fremde Inhalte. Antigravity, Gemini CLI und Claude CLI laufen deshalb nur mit Leserechten, und die Antwort der KI wird vor dem PDF-Druck gefiltert.
