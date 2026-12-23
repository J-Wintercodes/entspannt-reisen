# -*- coding: utf-8 -*-
"""
notebooklm_media.py – Deterministische Podcast- & Lernvideo-Planung, Long-Form-Skripte
(inkl. Abbildungs-Regieanweisungen & Schritt-für-Schritt-Bilderklärungen) sowie
1-Klick-Upload-Paket-Export für Google NotebookLM.

Reine Python-Standardbibliothek (keine GUI-, Tk- oder Netzwerk-Abhängigkeiten beim Import).
"""

import datetime
import hashlib
import json
import os
import re
import shutil
import unicodedata
import zipfile

NOTEBOOKLM_URL = "https://notebooklm.google.com/"
NOTEBOOKLM_FORMAT_VERSION = 1
NOTEBOOKLM_FOOTER = "*Entspannt Reisen · NotebookLM-Quellskript vollständig abgeschlossen.*"
NOTEBOOKLM_META_RE = re.compile(
    r"<!--\s*entspannt-reisen-notebooklm\s+v=(\d+)\s+kind=(video|podcast)\s+scope=([a-f0-9]+)\s*-->"
)
NOTEBOOKLM_ALLOWED_UPLOAD_EXTS = (".pdf", ".md", ".txt")
NOTEBOOKLM_MAX_SOURCE_BYTES = 200 * 1024 * 1024  # 200 MB pro Quelle in Google NotebookLM
NOTEBOOKLM_MAX_SOURCES_PER_NOTEBOOK = 50         # Free-Tier-Limit pro Notebook

# Vorkompilierte Regexes für schnelle, wiederholungsfreie Qualitäts- & Markdown-Prüfung
_WORD_RE = re.compile(r"\b[\wäöüÄÖÜß-]+\b")
_FENCE_RE = re.compile(r"^```", flags=re.M)
_FENCE_LINE_RE = re.compile(r"^```[^\n]*$", flags=re.M)
_MERMAID_OPEN_RE = re.compile(r"^```mermaid\b", flags=re.M | re.I)
_MERMAID_BLOCK_RE = re.compile(r"^```mermaid[^\n]*\n(.*?)^```", flags=re.M | re.S | re.I)
_LATEX_BLOCK_RE = re.compile(r"\$\$[\s\S]+?\$\$")
_TABLE_RE = re.compile(r"^\|.+\|\s*\n\|(?:\s*:?-+:?\s*\|)+", flags=re.M)
_FIG_INSTR_RE = re.compile(r"Abbildungs-\s*&\s*Folien-Anweisung", flags=re.I)
_FIG_WALK_RE = re.compile(r"Schritt-für-Schritt-Bild-Erklärung", flags=re.I)
_H2_RE = re.compile(r"^##\s+(.+)$", flags=re.M)
_FOOTER_SPLIT_RE = re.compile(r"\n---\s*\n" + re.escape(NOTEBOOKLM_FOOTER))


def _safe_int(val, default=0):
    """Konvertiert beliebige Konfig-/Zeitplan-Werte fehlertolerant zu int."""
    if val is None or isinstance(val, bool):
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _normalize_newlines(text):
    return str(text or "").replace("\r\n", "\n").replace("\r", "\n")


def _is_nonempty_file(path):
    """True nur für existierende, nicht-leere Dateien (> 0 Bytes)."""
    if not isinstance(path, str) or not path:
        return False
    try:
        return os.path.isfile(path) and os.path.getsize(path) > 0
    except OSError:
        return False


def _safe_copy_file(src, dst, errors=None):
    """Kopiert eine nicht-leere Datei sicher und verhindert `shutil.SameFileError` bei identischem Zielpfad."""
    if not _is_nonempty_file(src):
        return False
    if os.path.abspath(src) != os.path.abspath(dst):
        try:
            shutil.copy2(src, dst)
        except OSError as e:
            # z. B. Ziel-PDF eines früheren Pakets im Viewer geöffnet (Windows-Sperre): vermerken statt abbrechen
            if errors is None:
                raise
            errors.append(f"{os.path.basename(dst)}: {getattr(e, 'strerror', None) or e}")
            return False
    return True


def _as_seq(val):
    """Toleriert Einzelwerte & Fremdformate: str → [str], list/tuple → list, set → sortiert, sonst → []."""
    if isinstance(val, str):
        return [val] if val.strip() else []
    if isinstance(val, (list, tuple)):
        return list(val)
    if isinstance(val, (set, frozenset)):
        return sorted(val, key=str)
    return []

# Transparente Integrations-Metadaten: Google NotebookLM besitzt keine kostenlose Consumer-API
# (programmatische Nutzung nur über kostenpflichtige GCP NotebookLM Enterprise / Discovery Engine API).
NOTEBOOKLM_INTEGRATION_INFO = {
    "free_api_available": False,
    "enterprise_api_paid_only": True,
    "mode": "local_script_bundle",
    "studio_url": NOTEBOOKLM_URL,
    "video_upload_priority": (".pdf", ".md"),
    "podcast_upload_priority": (".md", ".pdf"),
    "reason": (
        "Google NotebookLM bietet keine kostenlose öffentliche API (nur kostenpflichtige GCP Enterprise API). "
        "Entspannt Reisen erzeugt deshalb lokal ausführliche Long-Form-Quellskripte, gerenderte Diagramm-PDFs "
        "und kopierfertige Studio-Prompts für den kostenlosen 1-Klick-Upload in notebooklm.google.com."
    ),
}


def get_notebooklm_integration_info():
    """Liefert strukturierte Informationen zur kostenlosen NotebookLM-Anbindung (Skript-/Upload-Modus)."""
    info = dict(NOTEBOOKLM_INTEGRATION_INFO)
    info["video_upload_priority"] = tuple(info["video_upload_priority"])
    info["podcast_upload_priority"] = tuple(info["podcast_upload_priority"])
    return info


def estimate_longform_word_range(target_minutes, kind="video"):
    """
    Berechnet den empfohlenen Long-Form-Wortumfang (min, max) passend zur Zieldauer.
    Bewusst OHNE Bahn-Zeitbudget-Deckel: Qualität und vollständige Herleitungen haben Vorrang.
    """
    mins = max(20, int(target_minutes or 30))
    if kind == "podcast":
        w_min = max(2700, mins * 115)
        w_max = max(w_min + 1200, mins * 155)
    else:
        w_min = max(2500, mins * 105)
        w_max = max(w_min + 1200, mins * 145)
    return (int(w_min), int(w_max))


def suggest_visual_artifacts(grp, topic_info):
    """
    Determiniert fach- und themenspezifische Pflicht-Abbildungen für NotebookLM-Lernvideos,
    damit das gerenderte Quell-PDF genau die Diagramme, Tabellen & Herleitungen liefert,
    aus denen NotebookLM hochwertige Lernvideo-Folien erstellt.
    """
    gid = str((grp or {}).get("id") or "")
    signals = (topic_info or {}).get("signals") or {}
    vis_hits = set(signals.get("visual_hits") or [])
    topics_norm = _normalize_text(" ".join((topic_info or {}).get("topics") or []))

    artifacts = []

    def _add(label):
        if label not in artifacts:
            artifacts.append(label)

    if gid == "fgdi":
        if "induktion" in vis_hits or "induktion" in topics_norm:
            _add("Induktions-Leiter (Mermaid `flowchart TD`: IA → IV → IS mit markierter Einsetzstelle der IV)")
        if any(k in vis_hits or k in topics_norm for k in ("automat", "turing", "grammatik", "regulaer")):
            _add("Zustandsübergangs-Diagramm (`flowchart LR` mit Start-/Endzuständen) + konkrete Wort-Lauf-Trace-Tabelle")
        if any(k in vis_hits or k in topics_norm for k in ("relation", "aequivalenz", "ordnungsrelation", "menge", "abbildung", "bijektiv", "injektiv", "surjektiv")):
            _add("Relations-/Abbildungs-Graph + Eigenschaften-Prüftabelle (reflexiv/symmetrisch/transitiv inkl. Gegenbeispiel)")
        if any(k in vis_hits or k in topics_norm for k in ("aussagenlogik", "praedikatenlogik", "wahrheitstafel")):
            _add("Vollständige Wahrheitstafel bzw. Syntax-/Auswertungsbaum mit hervorgehobenen kritischen Belegungen")
        if not artifacts:
            _add("Formale Beweis-Roadmap (`flowchart TD`) + Symbol-Übersetzungstabelle (Notation → Bedeutung → Beispiel)")

    elif gid in CODING_GROUP_IDS:
        if any(k in vis_hits or k in topics_norm for k in ("baum", "rekursion", "rekursiv")):
            _add("Rekursions-/Suchbaum (`flowchart TD`) + Call-Stack-Tabelle (Aufruf, Parameter, Rückgabewert Schritt für Schritt)")
        if any(k in vis_hits or k in topics_norm for k in ("sortier", "array", "liste", "hash", "queue", "stack", "heap", "zeiger", "referenz", "speicher")):
            _add("Speicher-/Index-Zustandsbild (Vorher → Zwischenschritt → Nachher) + konkrete Variablen-Trace-Tabelle")
        if any(k in vis_hits or k in topics_norm for k in ("architektur", "klassendiagramm", "uml", "vererbung", "polymorph", "thread")) or gid == "pp1_projekt":
            _add("Klassen-/Komponenten-Ablaufdiagramm (`flowchart LR`) mit Datenfluss, Schnittstellen & Zustandsübergängen")
        if not artifacts:
            _add("Algorithmus-Ablaufdiagramm (`flowchart TD`) + lückenlose Durchlauf-Trace-Tabelle an einem konkreten Beispiel")

    elif gid == "wifo":
        if any(k in vis_hits or k in topics_norm for k in ("bpmn", "epk", "petri", "flussdiagramm", "geschaeftsprozess")):
            _add("Prozess-Flowchart (`flowchart LR` für BPMN/EPK mit Ereignissen, Funktionen & XOR/AND/OR-Gateways)")
        if any(k in vis_hits or k in topics_norm for k in ("erm", "er-modell", "datenmodell", "modellierung")):
            _add("ER-Modell-Diagramm mit Entitäten, Beziehungen, Kardinalitäten (1:n / m:n) & Tabellen-Überführung")
        if not artifacts:
            _add("Architektur-/System-Schaubild (`flowchart LR`) + strukturierte Vergleichs-/Entscheidungstabelle")

    elif gid == "marketing":
        if any(k in vis_hits or k in topics_norm for k in ("preis-absatz", "elastizit", "gewinnmaxim", "deckungsbeitrag", "kalkulation", "kurve")):
            _add("Quantitative Rechen- & Kurven-Herleitung (LaTeX `$$...$$` + Wertetabelle p(x), E(x), K(x), G(x) inkl. Optimum)")
        if any(k in vis_hits or k in topics_norm for k in ("portfolio", "bcg", "matrix")):
            _add("2×2-Portfolio-/BCG-Matrix als strukturierte Übersichtstabelle + Normstrategien mit konkretem Praxisbeispiel")
        if not artifacts:
            _add("Konzept-Wirkungskette (`flowchart LR`) + Fallbeispiel-Vergleichstabelle mit Kennzahlen")

    else:
        _add("Übersichts-Flowchart (`flowchart TD`) + Schritt-für-Schritt-Beispieltabelle")

    return artifacts


def plan_video_chapters(topics, target_minutes=30, visual_artifacts=None):
    """
    Erzeugt eine deterministische Long-Form-Kapitelstruktur mit Zeitaufteilung und
    Pflicht-Abbildung für jedes Thema, damit lange NotebookLM-Lernvideos strukturiert bleiben.
    """
    mins = max(20, int(target_minutes or 30))
    clean_topics = [str(t).strip() for t in (topics or []) if str(t).strip()]
    if not clean_topics:
        clean_topics = ["Kernkonzepte & Musterlösung"]
    artifacts = list(visual_artifacts or ["Mermaid-Diagramm oder Schritt-für-Schritt-Trace-Tabelle"])

    intro_min = max(3, min(5, round(mins * 0.12)))
    outro_min = max(3, min(6, round(mins * 0.14)))
    body_min = max(12, mins - intro_min - outro_min)

    # Themen sinnvoll gruppieren, aber niemals Themen auslassen (bei > 6 Themen bündeln)
    grouped = []
    if len(clean_topics) <= 6:
        grouped = [[t] for t in clean_topics]
    else:
        chunk_size = (len(clean_topics) + 5) // 6
        for i in range(0, len(clean_topics), chunk_size):
            grouped.append(clean_topics[i:i + chunk_size])

    per_chap = max(4, round(body_min / len(grouped)))
    chapters = [
        {
            "index": 1,
            "title": "Big Picture, Lern-Landkarte & Zusammenhang zum Modul",
            "minutes": intro_min,
            "topics": clean_topics[:3],
            "required_visual": "Gesamt-Überblicks-Diagramm (`flowchart LR`: Wie hängen Vorlesung & Aufgaben zusammen?)",
        }
    ]
    for idx, grp_topics in enumerate(grouped, start=2):
        title = grp_topics[0] if len(grp_topics) == 1 else f"{grp_topics[0]} (+ {len(grp_topics) - 1} weitere)"
        vis = artifacts[(idx - 2) % len(artifacts)]
        chapters.append(
            {
                "index": idx,
                "title": title,
                "minutes": per_chap,
                "topics": grp_topics,
                "required_visual": vis,
            }
        )
    chapters.append(
        {
            "index": len(chapters) + 1,
            "title": "Gesamt-Synthese, Klausur-Check & Selbsttest-Folien",
            "minutes": outro_min,
            "topics": ["Klausurfallen-Matrix", "Aktiver Selbsttest"],
            "required_visual": "Kompakte Klausur-Spick-Tabelle (Konzept | Typische Falle | Prüfungs-Merkregel)",
        }
    )
    return chapters


def suggest_podcast_hooks(grp, topic_info):
    """
    Determiniert fach- und themenspezifische Kopfkino- & Dialog-Leitplanken für
    ausführliche NotebookLM-Deep-Dive-Podcasts (bildschirmfrei, 2-Host-Dialog).
    """
    gid = str((grp or {}).get("id") or "")
    signals = (topic_info or {}).get("signals") or {}
    aud_hits = set(signals.get("audio_hits") or [])
    vis_hits = set(signals.get("visual_hits") or [])
    topics_norm = _normalize_text(" ".join((topic_info or {}).get("topics") or []))

    hooks = []

    def _add(label):
        if label not in hooks:
            hooks.append(label)

    if gid == "wifo":
        if any(k in aud_hits or k in topics_norm for k in ("erp", "crm", "informationssystem", "digitalisierung", "geschaeftsmodell")):
            _add("Praxis-Kontrast: Wie verändert das System echte Abläufe im Unternehmen (Vorher vs. Nachher + typische Einführungsrisiken)?")
        if any(k in vis_hits or k in topics_norm for k in ("bpmn", "epk", "erm", "geschaeftsprozess", "modellierung")):
            _add("Bildschirmfreie Prozess-Erzählung: Abläufe & Gateways als schrittweise Story erzählen (Wer löst was aus, wo verzweigt der Prozess?)")
        _add("Pro-&-Contra-Debatte zwischen Host A und Host B inkl. präziser Klausur-Abgrenzung verwechselbarer Begriffe")

    elif gid == "marketing":
        if any(k in aud_hits or k in topics_norm for k in ("marke", "positionierung", "segmentierung", "konsument", "kommunikation")):
            _add("Bekannte Alltags-Marken als Fallbeispiele durchdiskutieren (Warum funktioniert Strategie X, wo scheitert sie?)")
        if any(k in vis_hits or k in topics_norm for k in ("preis-absatz", "elastizit", "deckungsbeitrag", "gewinnmaxim", "portfolio", "bcg")):
            _add("Intuition vor Formel: Preis-/Mengeneffekte und Kennzahlen in alltagsnahe Zahlenbeispiele im Kopf übersetzen")
        _add("4P-/Strategie-Vergleich mit einprägsamen Eselsbrücken und typischen Multiple-Choice-/Klausurfallen")

    elif gid == "fgdi":
        _add("Symbol-zu-Deutsch-Übersetzung: Jeden Quantor, jede Relation und jeden Beweisschritt rein sprachlich begreifbar machen")
        _add("Gegenbeispiel-Radar: Host B schlägt typische scheinbar plausible Fehlschlüsse vor, Host A widerlegt sie mit minimalem Gegenbeispiel")

    elif gid in CODING_GROUP_IDS:
        _add("Kopfkino für Algorithmen & Speicher: Datenstrukturen, Rekursionsaufrufe und Referenzen über greifbare Alltags-Metaphern schildern")
        _add("Bug- & Laufzeit-Detektiv: Host B nennt typische Programmierfehler (Off-by-One, Null-Referenz, falsche Abbruchbedingung), Host A löst sie auf")

    else:
        _add("Sokratischer Tutor-Studierenden-Dialog mit Alltags-Analogien, Kontrasten und klaren Merksätzen")

    return hooks


def plan_podcast_acts(topics, target_minutes=32, audio_hooks=None):
    """
    Erzeugt eine deterministische Long-Form-Episodenstruktur (`Akt 1..N`) für
    NotebookLM-Deep-Dive-Podcasts, ohne Themen auszulassen.
    """
    mins = max(22, int(target_minutes or 32))
    clean_topics = [str(t).strip() for t in (topics or []) if str(t).strip()]
    if not clean_topics:
        clean_topics = ["Kernkonzepte & Praxis-Einordnung"]
    hooks = list(audio_hooks or ["Bildhafte Kopfkino-Analogie + kritische Rückfrage von Host B"])

    intro_min = max(3, min(5, round(mins * 0.12)))
    outro_min = max(4, min(7, round(mins * 0.16)))
    body_min = max(14, mins - intro_min - outro_min)

    grouped = []
    if len(clean_topics) <= 6:
        grouped = [[t] for t in clean_topics]
    else:
        chunk_size = (len(clean_topics) + 5) // 6
        for i in range(0, len(clean_topics), chunk_size):
            grouped.append(clean_topics[i:i + chunk_size])

    per_act = max(4, round(body_min / len(grouped)))
    acts = [
        {
            "index": 1,
            "title": "Aufhänger, Big Picture & Warum das in der Klausur zählt",
            "minutes": intro_min,
            "topics": clean_topics[:3],
            "dialogue_hook": "Host A umreißt den roten Faden der Folge; Host B fragt, wo Studierende am häufigsten stolpern.",
        }
    ]
    for idx, grp_topics in enumerate(grouped, start=2):
        title = grp_topics[0] if len(grp_topics) == 1 else f"{grp_topics[0]} (+ {len(grp_topics) - 1} weitere)"
        hook = hooks[(idx - 2) % len(hooks)]
        acts.append(
            {
                "index": idx,
                "title": title,
                "minutes": per_act,
                "topics": grp_topics,
                "dialogue_hook": hook,
            }
        )
    acts.append(
        {
            "index": len(acts) + 1,
            "title": "Abschluss-Synthese, Top-Merksätze & Großer Hör-Selbsttest",
            "minutes": outro_min,
            "topics": ["Top-Merksätze", "Aktiver Hör-Selbsttest (3-Sekunden-Pause)"],
            "dialogue_hook": "Schnellfeuer-Quiz: Host A stellt 4–5 prüfungsnahe Fragen mit 3-Sekunden-Pause, Host B fasst die Merkregeln zusammen.",
        }
    )
    return acts

CODING_GROUP_IDS = ("pi1", "pp1_grosse_uebung", "pp1_projekt")
THEORY_GROUP_IDS = ("wifo", "marketing")

# Signalwörter für visuell-strukturelle Komplexität (sprechen stark für ein NotebookLM-Lernvideo)
VISUAL_SIGNALS = (
    # Formale Grundlagen / Mathematik / Beweise
    "beweis", "induktion", "relation", "automat", "graph", "praedikatenlogik",
    "aussagenlogik", "wahrheitstafel", "menge", "abbildung", "bijektiv",
    "injektiv", "surjektiv", "aequivalenz", "ordnungsrelation", "turing",
    "grammatik", "regulaer", "rekursiv", "funktion", "ableitung", "matrix",
    # Informatik / Algorithmen / Speicher / Architektur
    "baum", "rekursion", "zeiger", "referenz", "speicher", "heap", "stack",
    "queue", "liste", "array", "sortier", "komplexit", "laufzeit", "zustand",
    "schleife", "vererbung", "polymorph", "klassendiagramm", "uml", "thread",
    "architektur", "datenstruktur", "algorithmus", "hash", "binaer",
    # Wifo / Marketing Modellierung & quantitative Grafiken
    "bpmn", "epk", "erm", "er-modell", "petri", "flussdiagramm", "diagramm",
    "modellierung", "portfolio", "preis-absatz", "elastizit", "kalkulation",
    "kurve", "gewinnmaxim", "deckungsbeitrag", "bcg", "wertschoepfungskette",
)

# Starke Modellierungs-/Rechen-Signale, die selbst bei Wifo/Marketing direkt ein Video auslösen
STRONG_BUSINESS_VISUAL_SIGNALS = (
    "bpmn", "epk", "erm", "er-modell", "petri", "flussdiagramm",
    "preis-absatz", "elastizit", "kalkulation", "deckungsbeitrag",
    "gewinnmaxim", "matrix", "portfolio", "bcg", "klassendiagramm",
    "diagramm", "modellierung",
)

# Signalwörter für diskursive, konzeptionelle & merkintensive Inhalte (ideal für Deep-Dive-Podcasts)
AUDIO_DISCURSIVE_SIGNALS = (
    "definition", "begriff", "strategie", "fallstudie", "case study", "markt",
    "konsument", "marke", "preispolitik", "produktpolitik", "kommunikation",
    "distribution", "segmentierung", "positionierung", "geschaeftsprozess",
    "informationssystem", "erp", "crm", "digitalisierung", "vor- und nachteile",
    "vergleich", "merksatz", "theorie", "framework", "ethik", "management",
    "organisation", "praxisbeispiel", "geschaeftsmodell", "wettbewerb",
)


def safe_filename(s):
    """Bereinigt Dateinamen für Windows-Pfade (ohne Sonder-/Steuerzeichen, abschließende Punkte/Leerzeichen)."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(s or ""))
    return cleaned.strip().rstrip(". ") or "unbenannt"


def _normalize_text(text):
    """Normalisiert deutschen Text (Umlaute -> ae/oe/ue/ss, Kleinbuchstaben) für robustes Signal-Matching."""
    s = str(text or "")
    s = (
        s.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
         .replace("Ä", "ae").replace("Ö", "oe").replace("Ü", "ue")
         .replace("ß", "ss")
    )
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return s.lower()


def _short_mod(mod_str):
    return (
        (mod_str or "")
        .replace("Praktische Informatik I", "Praktische Info I")
        .replace("Programmierpraktikum I", "Programmierpraktikum")
        .replace("Formale Grundlagen der Informatik", "Formale Grundlagen")
        .replace("Wirtschaftsinformatik I (IS 201)", "Wirtschaftsinfo I")
    )


def _short_item(item_str):
    s = os.path.splitext((item_str or "").strip())[0]
    m_w = re.match(r"^W(\d+)\b", s, re.I)
    if m_w:
        return f"W{int(m_w.group(1)):02d}"
    m_p = re.match(r"^P(\d+)\b", s, re.I) or re.search(r"Projekt(?:blatt)?[_\s-]*(\d+)", s, re.I)
    if m_p:
        return f"P{int(m_p.group(1)):02d}"
    m_ub = re.match(r"^ub(\d+)\b", s, re.I)
    if m_ub:
        return f"UB {int(m_ub.group(1)):02d}"
    m_ue = re.match(r"^(?:Ue|Übung)[_\s-]*(\d+)(?:\b|_)", s, re.I)
    if m_ue:
        return f"Übung {int(m_ue.group(1)):02d}"
    m_tut = re.match(r"^Tutorium[_\s-]*(\d+)(?:\b|_)", s, re.I)
    if m_tut:
        return f"Tut {int(m_tut.group(1)):02d}"
    m_b = re.search(r"Blatt[_\s-]*(\d+)", s, re.I)
    if m_b:
        return f"B{int(m_b.group(1)):02d}"
    return s[:18] or "Blatt"


def detect_content_signals(sheet_text="", lecture_texts=None):
    """Erkennt visuell-strukturelle sowie konzeptionell-diskursive Inhalts-Signale im Lernstoff."""
    parts = [sheet_text or ""]
    if lecture_texts:
        if isinstance(lecture_texts, str):
            parts.append(lecture_texts)
        else:
            parts.extend(str(t or "") for t in lecture_texts)
    norm = _normalize_text("\n".join(parts))

    visual_hits = [sig for sig in VISUAL_SIGNALS if sig in norm]
    strong_biz_hits = [sig for sig in STRONG_BUSINESS_VISUAL_SIGNALS if sig in norm]
    audio_hits = [sig for sig in AUDIO_DISCURSIVE_SIGNALS if sig in norm]

    return {
        "visual_hits": visual_hits,
        "strong_business_visual_hits": strong_biz_hits,
        "audio_hits": audio_hits,
        "visual_count": len(visual_hits),
        "audio_count": len(audio_hits),
    }


def _extract_heading_candidates(sheet_text, limit=6):
    """Fallback-Themenextraktion aus PDF-Text, falls keine Standard-'Aufgabe N'-Überschriften gefunden wurden."""
    if not sheet_text:
        return []
    found = []
    seen = set()
    for raw_line in sheet_text.splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip(" •-–—:.")
        if not (6 <= len(line) <= 85):
            continue
        if re.match(r"^(?:\d+(?:\.\d+)?|Kapitel\s+\d+|Teil\s+\d+|Thema\s+\d+|Fallstudie|Case\s+Study)\b", line, re.I):
            key = _normalize_text(line)
            if key not in seen:
                seen.add(key)
                found.append(line)
                if len(found) >= limit:
                    break
    return found


def expand_subtask_parts(parts_str):
    """
    Expandiert kompakte Teilaufgaben-Angaben wie 'a–c', 'a-d', 'a, b, d' oder '1–3'
    in einzelne Teilaufgaben-Labels (['a', 'b', 'c']), damit keine Teilaufgabe übersprungen wird.
    """
    raw = str(parts_str or "").strip()
    if not raw:
        return []
    # Bereichs-Schreibweisen vereinheitlichen: 'a – c', 'a bis c', '(a)–(c)' → 'a-c' (sonst ginge 'b' verloren)
    raw = re.sub(r"\s*(?:[-–—]|\bbis\b)\s*", "-", raw, flags=re.I)
    out = []
    seen = set()

    def _push(tok):
        if tok and tok not in seen:
            seen.add(tok)
            out.append(tok)

    for chunk in re.split(r"[,;/&\s]+", raw):
        c = re.sub(r"[()\[\]]", "", chunk).strip(" .")
        if not c:
            continue
        m_alpha = re.match(r"^([a-zA-Z])\s*[-–—]\s*([a-zA-Z])$", c)
        if m_alpha:
            start, end = m_alpha.group(1).lower(), m_alpha.group(2).lower()
            if ord(start) <= ord(end) and (ord(end) - ord(start)) <= 12:
                for code in range(ord(start), ord(end) + 1):
                    _push(chr(code))
                continue
        m_num = re.match(r"^(\d{1,2})\s*[-–—]\s*(\d{1,2})$", c)
        if m_num:
            a, b = int(m_num.group(1)), int(m_num.group(2))
            if a <= b and (b - a) <= 12:
                for n in range(a, b + 1):
                    _push(str(n))
                continue
        if re.match(r"^(?:[a-zA-Z]|\d{1,2}|[ivxIVX]{1,4})$", c):
            _push(c.lower())
    return out


def extract_subtask_checklist(study):
    """Erzeugt eine flache Pflichtliste aller einzelnen Teilaufgaben (z. B. 'Aufgabe 1a: Induktion')."""
    checklist = []
    for t in ((study or {}).get("tasks") or []):
        if not isinstance(t, dict):
            continue
        num = str(t.get("num", "")).strip()
        title = str(t.get("title", "")).strip()
        parts = expand_subtask_parts(t.get("parts", ""))
        if not parts:
            continue
        for p in parts:
            if not num:
                prefix = f"Teilaufgabe {p}"
            elif p.isdigit():
                prefix = f"Aufgabe {num}.{p}"  # eindeutig 'Aufgabe 2.1' statt mehrdeutigem 'Aufgabe 21'
            else:
                prefix = f"Aufgabe {num}{p}"
            checklist.append(f"{prefix}: {title}" if title else prefix)
    return checklist


def select_media_topics(grp, item, study=None, sheet_text="", lecture_texts=None):
    """
    Determiniert exakt, WELCHE Themen ein NotebookLM-Podcast oder -Lernvideo beinhalten muss
    und welche erledigten Kapitel strikt ausgeschlossen bleiben.

    Invariante:
    - Enthält ALLE offenen Aufgaben des aktuellen Blatts + ALLE inhaltlich passenden, noch offenen
      Vorlesungseinheiten (`plan["relevant"]`) – KEINE Kürzung auf ein knappes Bahn-Zeitfenster.
    - Schließt bereits abgehakte Blätter (`plan["done_sheets"]`) & erledigte Vorlesungskapitel
      (`plan["covered"]`) strikt aus, damit keine Lernzeit doppelt belegt wird.
    """
    grp = grp or {}
    item = item or {}
    study = study if isinstance(study, dict) else {}
    plan = study.get("plan") if isinstance(study.get("plan"), dict) else {}

    relevant_units = [
        str(u.get("name", "")).strip()
        for u in (plan.get("relevant") or [])
        if isinstance(u, dict) and str(u.get("name", "")).strip()
    ]
    covered_lectures = [str(c).strip() for c in _as_seq(plan.get("covered")) if str(c).strip()]
    covered_norm = {_normalize_text(c) for c in covered_lectures}

    excluded_sheets = []
    done_topic_norm = set(covered_norm)
    for entry in _as_seq(plan.get("done_sheets")):
        # Tolerant: ('Blatt', [Aufgaben]) | ['Blatt', 'Aufgabe'] | {'name', 'tasks'} | 'Blatt'
        if isinstance(entry, dict):
            sh_name, sh_tasks = entry.get("name") or entry.get("sheet"), entry.get("tasks")
        elif isinstance(entry, (list, tuple)):
            sh_name = entry[0] if entry else ""
            sh_tasks = entry[1] if len(entry) > 1 else None
        else:
            sh_name, sh_tasks = entry, None
        sh_name = str(sh_name or "").strip()
        ts = [str(t).strip() for t in _as_seq(sh_tasks) if str(t).strip()]
        if ts:
            excluded_sheets.append(f"{sh_name} ({', '.join(ts[:4])})" if sh_name else ", ".join(ts[:4]))
            for t in ts:
                done_topic_norm.add(_normalize_text(t))
        elif sh_name:
            excluded_sheets.append(sh_name)

    raw_tasks = study.get("tasks") or []
    task_entries = []
    task_nums = []
    for t in raw_tasks:
        if not isinstance(t, dict):
            continue
        num = str(t.get("num", "")).strip()
        title = str(t.get("title", "")).strip()
        parts = str(t.get("parts", "")).strip()
        if not title and not num:
            continue
        task_nums.append(num or title)
        part_txt = f" (Teilaufgaben {parts})" if parts else ""
        label = f"Aufgabe {num}: {title}{part_txt}" if num else f"{title}{part_txt}"
        task_entries.append(label)

    topics = []
    seen_norm = set()

    for unit_name in relevant_units:
        u_norm = _normalize_text(unit_name)
        if u_norm in covered_norm or u_norm in seen_norm:
            continue
        seen_norm.add(u_norm)
        topics.append(f"Vorlesung: {unit_name}")

    for t_label in task_entries:
        t_norm = _normalize_text(t_label)
        if t_norm not in seen_norm:
            seen_norm.add(t_norm)
            topics.append(t_label)

    if not topics:
        for cand in _extract_heading_candidates(sheet_text):
            c_norm = _normalize_text(cand)
            if c_norm not in done_topic_norm and c_norm not in seen_norm:
                seen_norm.add(c_norm)
                topics.append(cand)

    if not topics:
        fallback_name = str(item.get("name") or "Aktuelles Übungsblatt").strip()
        mod_name = str(grp.get("module") or "Modul").strip()
        topics.append(f"Kernstoff & Aufgaben zu {fallback_name} ({mod_name})")

    signals = detect_content_signals(sheet_text, lecture_texts)

    sig_payload = "|".join([
        str(grp.get("id", "")),
        str(item.get("name", "")),
        ",".join(relevant_units),
        ",".join(task_nums),
        ",".join(covered_lectures),
        ",".join(topics[:8]),
    ])
    scope_hash = hashlib.sha256(sig_payload.encode("utf-8")).hexdigest()[:12]

    return {
        "topics": topics,
        "lecture_units": relevant_units,
        "tasks": task_entries,
        "subtasks": extract_subtask_checklist(study),
        "excluded_sheets": excluded_sheets,
        "excluded_lectures": covered_lectures,
        "signals": signals,
        "scope_hash": scope_hash,
    }


def compute_scope_hash(grp, item, study=None, sheet_text="", lecture_texts=None):
    """Liefert einen stabilen 12-stelligen Hash über Stoffumfang & erledigte Kapitel (Caching-Schlüssel)."""
    return select_media_topics(grp, item, study=study, sheet_text=sheet_text, lecture_texts=lecture_texts)["scope_hash"]


def _trip_audio_context(trip):
    legs = (trip or {}).get("legs") or []
    if not isinstance(legs, (list, tuple)):
        legs = []
    regio_trains = []
    for l in legs:
        if isinstance(l, dict) and l.get("mode") == "regio_memo":
            label = str(l.get("train") or "").strip() or "Regio"  # None/leer → kein TypeError beim join
            if label not in regio_trains:
                regio_trains.append(label)
    transfers = [_safe_int(l.get("transfer_after_min"), 0) for l in legs[:-1] if isinstance(l, dict)] if len(legs) > 1 else []
    max_transfer = max(transfers) if transfers else 0
    return {
        "has_regio_leg": bool(regio_trains),
        "regio_train_label": ", ".join(regio_trains),
        "max_transfer_min": max_transfer,
    }


def determine_media_for_job(
    grp,
    item,
    trip=None,
    allocation=None,
    skipped=False,
    study=None,
    sheet_text="",
    lecture_texts=None,
    trip_context=None,
):
    """
    Determiniert transparent und reproduzierbar für genau ein Modul/Übungsblatt:
    - WOFÜR (`kind`: 'video', 'podcast', 'both' oder 'none' + `why_reason`),
    - WANN (`when_phase`, `when_label`, `video_when`, `podcast_when`),
    - WIE LANG (`video_minutes`, `podcast_minutes`, `target_minutes` – explizit Long-Form erlaubt!),
    - WELCHE THEMEN (`topics`, `excluded_lectures`, `excluded_sheets`, `scope_hash`).

    Funktioniert in 2 Modi:
    - Schnell-Modus (`study=None`, 0 ms PDF-I/O) für die UI-Vorschau im Main-Thread.
    - Tiefen-Modus (`study` + Text) im Hintergrund-Worker für präzise Themen- & Signal-Erkennung.
    """
    grp = grp or {}
    item = item or {}
    gid = str(grp.get("id") or "")
    ctx = trip_context if trip_context is not None else _trip_audio_context(trip)
    has_regio_leg = bool(ctx.get("has_regio_leg"))
    regio_train_label = str(ctx.get("regio_train_label") or "Regio")
    max_transfer_min = _safe_int(ctx.get("max_transfer_min"), 0)

    is_phone_memo = bool(allocation and (allocation.get("is_phone_memo") or allocation.get("mode") == "regio_memo"))
    is_focus_alloc = bool(allocation and allocation.get("mode") == "focus")
    alloc_minutes = _safe_int((allocation or {}).get("minutes"), 0)
    alloc_train = str((allocation or {}).get("train_short") or "Zug")

    topic_info = select_media_topics(grp, item, study=study, sheet_text=sheet_text, lecture_texts=lecture_texts)
    signals = topic_info["signals"]
    n_rel = len(topic_info["lecture_units"])
    n_tasks = len(topic_info["tasks"])
    vis_cnt = signals["visual_count"]
    aud_cnt = signals["audio_count"]
    strong_biz_vis = signals["strong_business_visual_hits"]

    # --- 1. Visueller Bedarf (Lernvideo) ---
    visual_score = 0
    visual_reasons = []
    if gid == "fgdi":
        visual_score += 3
        visual_reasons.append("formale Beweise/Logik/Automaten brauchen schrittweise Visualisierung")
    elif gid in ("pi1", "pp1_grosse_uebung"):
        visual_score += 3
        visual_reasons.append("Algorithmen, Datenstrukturen & Code-Traces erschließen sich visuell am schnellsten")
    elif gid == "pp1_projekt":
        visual_score += 2
        if n_rel >= 1 or n_tasks >= 2 or vis_cnt >= 2 or study is None:
            visual_score += 1
            visual_reasons.append("Projektarchitektur & Ablauflogik vor dem Programmieren visuell durchdringen")
    elif gid in THEORY_GROUP_IDS:
        if strong_biz_vis:
            visual_score += 3
            visual_reasons.append(f"enthält visuelle Modelle/Rechnungen ({', '.join(strong_biz_vis[:3])})")
        elif vis_cnt >= 3:
            visual_score += 3
            visual_reasons.append(f"visuelle Diagramm-/Rechen-Signale erkannt ({', '.join(signals['visual_hits'][:3])})")
    else:
        # Inhaltsgetriebene Determinierung für beliebige neue/weitere Module
        if strong_biz_vis or vis_cnt >= 2:
            hits = strong_biz_vis or signals["visual_hits"]
            visual_score += 3
            visual_reasons.append(f"visuell-struktureller Lernstoff erkannt ({', '.join(hits[:3])})")

    if n_rel >= 1:
        visual_score += 1
        visual_reasons.append(f"{n_rel} neue Vorlesungseinheit(en) visuell erschließen")
    if vis_cnt >= 3 and gid not in THEORY_GROUP_IDS:
        visual_score += 1

    # --- 2. Auditiver / Diskursiver Bedarf (Podcast) ---
    audio_score = 0
    audio_reasons = []
    if gid in THEORY_GROUP_IDS:
        audio_score += 3
        audio_reasons.append("Theorie, Frameworks & Fallstudien eignen sich ideal für einen tiefgehenden 2-Host-Dialog")
    elif gid in ("fgdi", "pi1", "pp1_grosse_uebung"):
        audio_score += 1
    elif gid != "pp1_projekt" and aud_cnt >= 2:
        audio_score += 3
        audio_reasons.append(f"konzeptionell-diskursive Begriffe & Praxisbezüge erkannt ({', '.join(signals['audio_hits'][:3])})")

    if is_phone_memo:
        audio_score += 3
        audio_reasons.append(f"voller Zug ({alloc_train} · Stehplatz) ohne Laptop – Kopfhörer statt Bildschirm")
    if skipped:
        audio_score += 3
        audio_reasons.append("auf dieser Fahrt zeitlich nicht als Laptop-Blatt eingeplant – als Pendel-Podcast nachholbar")
    if has_regio_leg and not is_phone_memo:
        audio_score += 2 if gid in ("wifo", "marketing", "fgdi") else 1
        audio_reasons.append(f"volle Regio-Etappe ({regio_train_label}) für bildschirmfreies Vertiefen nutzbar")
    if max_transfer_min >= 15:
        audio_score += 1
        audio_reasons.append(f"{max_transfer_min} Min. Umstieg/Wartezeit optimal für Audio-Wiederholung")
    if aud_cnt >= 3:
        audio_score += 1
        audio_reasons.append("hohe Dichte an Begriffen, Vergleichen & Praxis-Kontext")

    excluded_topics = list(topic_info["excluded_lectures"]) + list(topic_info["excluded_sheets"])
    eval_mode = "deep" if study is not None else "fast"

    # --- 3. Schutz vor unnötigem Medien-Overhead (Trivial-Guard im Tiefen-Modus) ---
    if (
        study is not None
        and n_rel == 0
        and n_tasks <= 1
        and vis_cnt < 2
        and not strong_biz_vis
        and not is_phone_memo
        and not skipped
        and gid not in THEORY_GROUP_IDS
    ):
        return {
            "group_id": gid,
            "module": grp.get("module", ""),
            "module_short": _short_mod(grp.get("module", "")),
            "icon": grp.get("icon", "📚"),
            "item_name": item.get("name", ""),
            "item_short": _short_item(item.get("name", "")),
            "kind": "none",
            "formats": [],
            "visual_score": visual_score,
            "audio_score": audio_score,
            "when_phase": "keins",
            "when_label": "Kein extra Video/Podcast nötig",
            "video_when": "",
            "podcast_when": "",
            "video_purpose": "",
            "podcast_purpose": "",
            "why_reason": "Kurze Rest-/Routineübung ohne neue Vorlesungseinheit – das reguläre Lernblatt genügt.",
            "decision_factors": {
                "mode": eval_mode,
                "visual_score": visual_score,
                "visual_threshold": 3,
                "visual_reasons": list(visual_reasons),
                "visual_hits": list(signals["visual_hits"]),
                "strong_business_visual_hits": list(strong_biz_vis),
                "audio_score": audio_score,
                "audio_threshold": 3,
                "both_audio_threshold": 4,
                "audio_reasons": list(audio_reasons),
                "audio_hits": list(signals["audio_hits"]),
                "trivial_guard_triggered": True,
            },
            "target_minutes": 0,
            "video_minutes": 0,
            "podcast_minutes": 0,
            "video_word_range": (0, 0),
            "podcast_word_range": (0, 0),
            "visual_artifacts": [],
            "video_chapters": [],
            "podcast_hooks": [],
            "podcast_acts": [],
            "topics": topic_info["topics"],
            "lecture_units": topic_info["lecture_units"],
            "tasks": topic_info["tasks"],
            "subtasks": topic_info["subtasks"],
            "excluded_sheets": topic_info["excluded_sheets"],
            "excluded_lectures": topic_info["excluded_lectures"],
            "excluded_topics": excluded_topics,
            "scope_hash": topic_info["scope_hash"],
            "skipped_on_train": skipped,
        }

    need_video = visual_score >= 3
    need_podcast = audio_score >= 3

    if need_video and need_podcast:
        if audio_score >= 4:
            kind = "both"
            formats = ["video", "podcast"]
        elif gid in THEORY_GROUP_IDS and not strong_biz_vis:
            kind = "podcast"
            formats = ["podcast"]
        else:
            kind = "video"
            formats = ["video"]
    elif need_video:
        kind = "video"
        formats = ["video"]
    elif need_podcast:
        kind = "podcast"
        formats = ["podcast"]
    else:
        kind = "none"
        formats = []

    # --- 4. Long-Form-Zieldauer (bewusst großzügig, KEINE künstliche Kürzung!) ---
    eff_tasks = max(1, n_tasks) if study is not None else 3
    eff_rel = n_rel if study is not None else 1
    video_minutes = max(20, min(60, 14 + 6 * eff_rel + 4 * eff_tasks)) if "video" in formats else 0
    podcast_minutes = max(22, min(60, 16 + 6 * eff_rel + 4 * eff_tasks)) if "podcast" in formats else 0
    video_word_range = estimate_longform_word_range(video_minutes, "video") if video_minutes else (0, 0)
    podcast_word_range = estimate_longform_word_range(podcast_minutes, "podcast") if podcast_minutes else (0, 0)
    visual_artifacts = suggest_visual_artifacts(grp, topic_info) if "video" in formats else []
    video_chapters = plan_video_chapters(topic_info["topics"], video_minutes, visual_artifacts) if "video" in formats else []
    podcast_hooks = suggest_podcast_hooks(grp, topic_info) if "podcast" in formats else []
    podcast_acts = plan_podcast_acts(topic_info["topics"], podcast_minutes, podcast_hooks) if "podcast" in formats else []

    # --- 5. Zeitpunkt-Determinierung (WANN?) ---
    video_when = ""
    podcast_when = ""
    if "video" in formats:
        if is_focus_alloc and alloc_minutes >= 30:
            video_when = f"Vorab zuhause oder Einstieg in {alloc_train} (vor dem Aufgabenlösen)"
        else:
            video_when = "Vorbereitung vor Abfahrt (visuelles Fundament aufbauen)"

    if "podcast" in formats:
        if is_phone_memo:
            podcast_when = f"Im vollen Zug ({alloc_train} · Stehplatz) mit Kopfhörern"
        elif skipped:
            podcast_when = "Unterwegs / Pendelweg (Zugzeit für Laptop-Blatt zu knapp)"
        elif has_regio_leg:
            podcast_when = f"Im vollen Regio ({regio_train_label}) oder beim Umstieg"
        elif max_transfer_min >= 15:
            podcast_when = f"Beim Umstieg ({max_transfer_min} Min.) & Fußweg"
        else:
            podcast_when = "Entspanntes Vor-/Nachhören ohne Bildschirm"

    if kind == "both":
        when_phase = "vorbereitung_und_unterwegs"
        when_label = f"🎬 {video_when} · 🎧 {podcast_when}"
        why_parts = (visual_reasons[:1] or ["visuelle Komplexität"]) + (audio_reasons[:1] or ["Audio-Vertiefung unterwegs"])
        why_reason = " + ".join(why_parts)
        target_minutes = max(video_minutes, podcast_minutes)
    elif kind == "video":
        when_phase = "sitzplatz_einstieg" if (is_focus_alloc and alloc_minutes >= 30) else "vorbereitung"
        when_label = video_when
        why_reason = "; ".join(visual_reasons[:2]) or "Visuelle Konzepte & schrittweise Herleitung"
        target_minutes = video_minutes
    elif kind == "podcast":
        if is_phone_memo:
            when_phase = "stehplatz_regio"
        elif skipped:
            when_phase = "pendeln_nachholen"
        elif has_regio_leg:
            # konsistent zu `podcast_when` ("Im vollen Regio … oder beim Umstieg")
            when_phase = "regio_unterwegs"
        elif max_transfer_min >= 15:
            when_phase = "umstieg_pendeln"
        else:
            when_phase = "vor_nachhoeren"
        when_label = podcast_when
        why_reason = "; ".join(audio_reasons[:2]) or "Konzeptionelle Vertiefung & aktives Abfragen"
        target_minutes = podcast_minutes
    else:
        when_phase = "keins"
        when_label = "Kein extra Video/Podcast nötig"
        why_reason = "Reguläres Lernblatt deckt den Umfang optimal ab."
        target_minutes = 0

    video_purpose = (
        "; ".join(visual_reasons[:2]) or "Visuelle Konzepte, Diagramme & schrittweise Herleitung"
        if "video" in formats
        else ""
    )
    podcast_purpose = (
        "; ".join(audio_reasons[:2]) or "Bildschirmfreie konzeptionelle Vertiefung, Praxis-Vergleiche & aktives Abfragen"
        if "podcast" in formats
        else ""
    )
    decision_factors = {
        "mode": eval_mode,
        "visual_score": visual_score,
        "visual_threshold": 3,
        "visual_reasons": list(visual_reasons),
        "visual_hits": list(signals["visual_hits"]),
        "strong_business_visual_hits": list(strong_biz_vis),
        "audio_score": audio_score,
        "audio_threshold": 3,
        "both_audio_threshold": 4,
        "audio_reasons": list(audio_reasons),
        "audio_hits": list(signals["audio_hits"]),
        "trivial_guard_triggered": False,
    }

    return {
        "group_id": gid,
        "module": grp.get("module", ""),
        "module_short": _short_mod(grp.get("module", "")),
        "icon": grp.get("icon", "📚"),
        "item_name": item.get("name", ""),
        "item_short": _short_item(item.get("name", "")),
        "kind": kind,
        "formats": formats,
        "visual_score": visual_score,
        "audio_score": audio_score,
        "when_phase": when_phase,
        "when_label": when_label,
        "video_when": video_when,
        "podcast_when": podcast_when,
        "video_purpose": video_purpose,
        "podcast_purpose": podcast_purpose,
        "why_reason": why_reason,
        "decision_factors": decision_factors,
        "target_minutes": target_minutes,
        "video_minutes": video_minutes,
        "podcast_minutes": podcast_minutes,
        "video_word_range": video_word_range,
        "podcast_word_range": podcast_word_range,
        "visual_artifacts": visual_artifacts,
        "video_chapters": video_chapters,
        "podcast_hooks": podcast_hooks,
        "podcast_acts": podcast_acts,
        "topics": topic_info["topics"],
        "lecture_units": topic_info["lecture_units"],
        "tasks": topic_info["tasks"],
        "subtasks": topic_info["subtasks"],
        "excluded_sheets": topic_info["excluded_sheets"],
        "excluded_lectures": topic_info["excluded_lectures"],
        "excluded_topics": excluded_topics,
        "scope_hash": topic_info["scope_hash"],
        "skipped_on_train": skipped,
    }


def explain_media_decision(spec):
    """
    Liefert eine transparente, nachvollziehbare Begründung auf Deutsch, WOFÜR genau
    ein Video, ein Podcast, beides oder keins für dieses Modul determiniert wurde.
    """
    spec = spec or {}
    mod = spec.get("module_short") or spec.get("module") or "Modul"
    itm = spec.get("item_short") or spec.get("item_name") or "Übung"
    kind = spec.get("kind", "none")
    kind_labels = {
        "video": "🎬 Lernvideo",
        "podcast": "🎧 Deep-Dive-Podcast",
        "both": "🎬 Lernvideo + 🎧 Deep-Dive-Podcast",
        "none": "🚫 Kein Extra-Medium nötig",
    }
    lines = [f"{spec.get('icon', '📚')} {mod} ({itm}) → {kind_labels.get(kind, kind)}"]
    if spec.get("video_purpose"):
        lines.append(f"• Wofür Video (~{spec.get('video_minutes', 0)}m): {spec['video_purpose']}")
    if spec.get("podcast_purpose"):
        lines.append(f"• Wofür Podcast (~{spec.get('podcast_minutes', 0)}m): {spec['podcast_purpose']}")
    if kind == "none":
        lines.append(f"• Begründung: {spec.get('why_reason', '')}")
    lines.append(f"• Wann: {spec.get('when_label', '')}")
    lines.append(
        f"• Bewertung: visuell={spec.get('visual_score', 0)}/3, audio={spec.get('audio_score', 0)}/3"
    )
    if spec.get("topics"):
        lines.append(f"• Themen: {'; '.join(spec['topics'][:5])}")
    if spec.get("excluded_topics"):
        lines.append(f"• Ausgeschlossen: {'; '.join(spec['excluded_topics'][:4])}")
    return "\n".join(lines)


def determine_trip_media_plan(trip, active_jobs, schedule_blocks=None, allocations=None, study_map=None, text_map=None):
    """
    Erzeugt den vollständigen, deterministischen NotebookLM-Medienplan für alle offenen aktiven Module
    einer Reise (einschließlich Module, die zeitlich nicht als Laptop-Blatt auf die Fahrt passen).
    """
    active_jobs = list(active_jobs or [])
    if not active_jobs:
        return []

    done_ids = set((trip or {}).get("completed_group_ids") or [])
    remaining = [(g, it) for (g, it) in active_jobs if g.get("id") not in done_ids]
    if not remaining:
        remaining = list(active_jobs)

    alloc_map = allocations or {}
    study_map = study_map or {}
    text_map = text_map or {}
    trip_ctx = _trip_audio_context(trip)

    specs = []
    for grp, item in remaining:
        gid = grp.get("id", "")
        alloc = alloc_map.get(gid)
        skipped = bool(alloc_map) and (gid not in alloc_map)
        study = study_map.get(gid)
        t_entry = text_map.get(gid) or {}
        spec = determine_media_for_job(
            grp,
            item,
            trip=trip,
            allocation=alloc,
            skipped=skipped,
            study=study,
            sheet_text=t_entry.get("sheet_text", ""),
            lecture_texts=t_entry.get("lecture_texts"),
            trip_context=trip_ctx,
        )
        specs.append(spec)
    if schedule_blocks:
        # WANN genau? Uhrzeit-Fenster aus dem echten Reise-Zeitplan zuordnen (Blöcke bleiben unverändert).
        assign_media_time_slots(specs, schedule_blocks, trip=trip, allocations=alloc_map)
    return specs


def summarize_media_plan(media_specs):
    """Erzeugt eine kompakte Statistik & Hover-Tooltip-Erklärung (Wofür / Wann / Themen) für die UI."""
    specs = [s for s in (media_specs or []) if isinstance(s, dict)]
    n_vid = sum(1 for s in specs if "video" in (s.get("formats") or []))
    n_pod = sum(1 for s in specs if "podcast" in (s.get("formats") or []))
    parts = []
    if n_vid:
        parts.append(f"🎬 {n_vid} Video{'s' if n_vid != 1 else ''}")
    if n_pod:
        parts.append(f"🎧 {n_pod} Podcast{'s' if n_pod != 1 else ''}")
    badge = " · ".join(parts) if parts else "Keine Medien empfohlen"

    lines = ["Deterministische NotebookLM-Empfehlung (Wofür · Wann · Themen):"]
    for s in specs:
        fmts = s.get("formats") or []
        head = (
            f"• {s.get('icon', '📚')} {s.get('module_short', s.get('module') or s.get('group_id') or 'Modul')} "
            f"({s.get('item_short', s.get('item_name') or 'Übung')})"
        )
        if not fmts:
            lines.append(f"{head}: kein Extra-Medium ({s.get('why_reason', '')})")
            continue
        tags = []
        if "video" in fmts:
            tags.append(f"🎬 Video (~{s.get('video_minutes', 0)}m)")
        if "podcast" in fmts:
            tags.append(f"🎧 Podcast (~{s.get('podcast_minutes', 0)}m)")
        topics_preview = ", ".join(str(t) for t in (s.get("topics") or [])[:3])
        exact = f"  Uhrzeit: {s['when_exact']}\n" if s.get("when_exact") else ""
        lines.append(
            f"{head}: {' + '.join(tags)}\n"
            f"  Wann: {s.get('when_label', '')}\n"
            f"{exact}"
            f"  Warum: {s.get('why_reason', '')}\n"
            f"  Themen: {topics_preview}"
        )
    return {"video_count": n_vid, "podcast_count": n_pod, "badge": badge, "tooltip": "\n".join(lines)}


# --------------------------------------------------------------------------
# WANN genau? Uhrzeit-genaue Zuordnung von Video/Podcast auf den Reise-Zeitplan
# --------------------------------------------------------------------------
# Bildschirmfreie Fenster für Long-Form-Podcasts (Mindestlänge in Minuten). 'rest' (bewusst lernfreie
# Fahrt), 'break' (Sitzplatz-Pause) sowie Ein-/Aussteigen bleiben absichtlich tabu.
PODCAST_WINDOW_MIN_MINUTES = {"regio_memo": 10, "transfer_break": 15}
PODCAST_MIN_SLICE_MIN = 10


def _fmt_hhmm(total_min):
    try:
        m = int(total_min) % (24 * 60)
    except (TypeError, ValueError):
        return "--:--"
    return f"{m // 60:02d}:{m % 60:02d}"


def _block_minutes(blk):
    try:
        dur = int(blk.get("duration_min") or 0)
        if dur <= 0:
            dur = int(blk.get("end_min") or 0) - int(blk.get("start_min") or 0)
    except (TypeError, ValueError):
        dur = 0
    return max(0, dur)


def _block_ref(blk):
    """Primitive, JSON-sichere Block-Referenz (keine Objekt-Referenz im Spec → Manifest bleibt serialisierbar)."""
    return {"kind": blk.get("kind"), "start_min": blk.get("start_min"), "leg_index": blk.get("leg_index")}


def _ref_key(ref):
    ref = ref or {}
    return (ref.get("kind"), ref.get("start_min"), ref.get("leg_index"))


def _block_train(trip, blk, fallback="Zug"):
    legs = (trip or {}).get("legs") or []
    idx = blk.get("leg_index")
    if isinstance(idx, int) and 0 <= idx < len(legs):
        return str(legs[idx].get("train") or fallback)
    return fallback


def _first_study_block(blocks, gid, allocation=None):
    """Erster Laptop-Lernblock des Moduls (per `group_id`, sonst über die zugewiesenen Etappen)."""
    for blk in blocks:
        if blk.get("kind") == "study" and gid and blk.get("group_id") == gid:
            return blk
    alloc = allocation or {}
    if alloc.get("is_phone_memo") or alloc.get("mode") == "regio_memo":
        return None  # Handy-Lernphase: Umstiegs-Lernblöcke derselben Etappe gehören NICHT zu diesem Modul
    leg_ids = list(alloc.get("leg_indices") or [])
    for blk in blocks:
        if blk.get("kind") == "study" and blk.get("leg_index") in leg_ids:
            return blk
    return None


def _plan_video_slot(spec, blocks, trip, allocation, mod):
    """🎬 Video = visuelles Fundament VOR dem Aufgabenlösen → Deadline am ersten Laptop-Lernblock des Moduls."""
    mins = _safe_int(spec.get("video_minutes"), 0)
    study_blk = _first_study_block(blocks, spec.get("group_id"), allocation)
    if study_blk is not None:
        at = _fmt_hhmm(study_blk.get("start_min"))
        train = _block_train(trip, study_blk, str((allocation or {}).get("train_short") or "Zug"))
        return {
            "deadline_min": _safe_int(study_blk.get("start_min"), 0),
            "deadline": at,
            "priority": "pflicht",
            "block": _block_ref(study_blk),
            "label": f"🎬 bis {at} ansehen (~{mins}m · vor Lernstart im {train}, ideal vorab zuhause)",
            "chip": f"🎬 NotebookLM-Video: {mod} (~{mins}m) · vorab bis {at}",
        }
    if not spec.get("skipped_on_train"):
        first = blocks[0]
        at = _fmt_hhmm(first.get("start_min"))
        return {
            "deadline_min": _safe_int(first.get("start_min"), 0),
            "deadline": at,
            "priority": "pflicht",
            "block": _block_ref(first),
            "label": f"🎬 vor Abfahrt {at} ansehen (~{mins}m · Grundlage für die bildschirmfreie Lernphase)",
            "chip": f"🎬 NotebookLM-Video vor Abfahrt: {mod} (~{mins}m)",
        }
    last = blocks[-1]
    return {
        "deadline_min": None,
        "deadline": "",
        "priority": "empfohlen",
        "block": _block_ref(last),
        "label": f"🎬 nach Ankunft zuhause, vor dem Bearbeiten des Blatts (~{mins}m · auf dieser Fahrt nicht eingeplant)",
        "chip": f"🎬 NotebookLM-Video nach Ankunft: {mod} (~{mins}m, vor dem Blatt)",
    }


def assign_media_time_slots(media_specs, schedule_blocks, trip=None, allocations=None):
    """
    WANN genau ist welches Medium nötig? Ordnet jedem empfohlenen Video/Podcast konkrete Uhrzeiten
    aus dem echten Reise-Zeitplan zu (deterministisch, ohne I/O):
    - 🎬 Video: Deadline VOR dem ersten Laptop-Lernblock des Moduls (Pflicht – Fundament vor dem Aufgabenlösen);
      ohne Lernblock vor Abfahrt, bei nicht eingeplanten Modulen nach Ankunft zuhause (empfohlen).
    - 🎧 Podcast: chronologisch in bildschirmfreie Fenster (volle Regio ≥10 Min., Umstieg ≥15 Min.).
      Fenster, die der Zeitplan einem anderen Modul (Handy-Lernphase) zuweist, bleiben reserviert.
      Long-Form wird NICHT gekürzt, sondern in Teile gesplittet – der Rest steht ehrlich als
      „nach Ankunft / Rückweg“ im Plan.
    Ergänzt nur Zusatzfelder in den Specs (idempotent) und verändert NIE die Zeitplan-Blöcke.
    """
    specs = list(media_specs or [])
    blocks = sorted(
        (b for b in (schedule_blocks or []) if isinstance(b, dict)),
        key=lambda b: _safe_int(b.get("start_min"), 0),
    )
    if not specs or not blocks:
        return specs
    allocs = allocations or {}
    arr_min = max(_safe_int(b.get("end_min"), _safe_int(b.get("start_min"), 0)) for b in blocks)

    windows = []
    for blk in blocks:
        min_len = PODCAST_WINDOW_MIN_MINUTES.get(blk.get("kind"))
        dur = _block_minutes(blk)
        if min_len is not None and dur >= min_len:
            windows.append({"blk": blk, "cursor": _safe_int(blk.get("start_min"), 0), "free": dur})
    owner_ids = {w["blk"].get("group_id") for w in windows if w["blk"].get("group_id")}

    def _pod_rank(i):
        s = specs[i]
        if s.get("group_id") in owner_ids:
            return (0, i)  # eigenes Handy-/Regio-Fenster laut Zeitplan
        return (1 if s.get("skipped_on_train") else 2, i)  # nicht eingeplant → Podcast ist einziger Zugang

    pod_plan = {}
    for i in sorted((i for i, s in enumerate(specs) if "podcast" in (s.get("formats") or [])), key=_pod_rank):
        s = specs[i]
        gid = s.get("group_id")
        need = _safe_int(s.get("podcast_minutes"), 0)
        usable = [w for w in windows if gid and w["blk"].get("group_id") == gid]
        usable += [w for w in windows if not w["blk"].get("group_id")]
        slots = []
        for w in usable:
            if need <= 0:
                break
            if w["free"] < PODCAST_MIN_SLICE_MIN:
                continue
            take = min(w["free"], need)
            start = w["cursor"]
            w["cursor"] += take
            w["free"] -= take
            need -= take
            blk = w["blk"]
            if blk.get("kind") == "regio_memo":
                place = f"im {_block_train(trip, blk, 'Regio')} (Kopfhörer, Stehplatz ok)"
            else:
                place = "beim Umstieg (Fußweg/Wartezeit, Kopfhörer)"
            slots.append({
                "start_min": start,
                "end_min": start + take,
                "minutes": take,
                "time": f"{_fmt_hhmm(start)}–{_fmt_hhmm(start + take)}",
                "place": place,
                "block": _block_ref(blk),
            })
        slots.sort(key=lambda sl: sl["start_min"])
        pod_plan[i] = (slots, max(0, need))

    for i, s in enumerate(specs):
        fmts = s.get("formats") or []
        gid = s.get("group_id")
        mod = s.get("module_short") or s.get("module") or gid or "Modul"
        vslot = _plan_video_slot(s, blocks, trip, allocs.get(gid), mod) if "video" in fmts else None
        slots, rest = pod_plan.get(i, ([], 0))
        total = _safe_int(s.get("podcast_minutes"), 0) if "podcast" in fmts else 0
        n_parts = len(slots) + (1 if rest else 0)
        for k, sl in enumerate(slots, 1):
            sl["part"] = f"{k}/{n_parts}"
            part_txt = f" · Teil {k}/{n_parts}" if n_parts > 1 else ""
            sl["chip"] = f"🎧 NotebookLM-Podcast: {mod} · {sl['time']} ({sl['minutes']}m{part_txt})"
        pod_label = ""
        if total:
            bits = [f"{sl['time']} {sl['place']}" for sl in slots]
            if rest and slots:
                bits.append(f"Rest ~{rest}m nach Ankunft ({_fmt_hhmm(arr_min)}) / Rückweg")
            elif rest:
                bits.append(
                    f"nach Ankunft ab {_fmt_hhmm(arr_min)} / Rückweg (~{rest}m · kein bildschirmfreies Fenster auf dieser Fahrt)"
                )
            pod_label = "🎧 " + " + ".join(bits)
        s["video_slot"] = vslot
        s["video_when_exact"] = vslot["label"] if vslot else ""
        s["podcast_slots"] = slots
        s["podcast_planned_min"] = total - rest if total else 0
        s["podcast_rest_min"] = rest if total else 0
        s["podcast_priority"] = (
            ("pflicht" if (gid in owner_ids or s.get("skipped_on_train")) else "empfohlen") if total else ""
        )
        s["podcast_when_exact"] = pod_label
        s["when_exact"] = " · ".join(x for x in (s["video_when_exact"], pod_label) if x)
        s["timing_assigned"] = True
    return specs


def _append_chip(blk, tag):
    if not tag:
        return
    chips = blk.get("chips")
    if not isinstance(chips, list):
        chips = list(chips or [])
        blk["chips"] = chips
    if tag not in chips:
        chips.append(tag)


def enrich_schedule_with_notebooklm(schedule_blocks, media_specs):
    """
    Reichert bestehende `schedule_blocks` nicht-invasiv um kompakte 🎬/🎧-Hinweis-Chips an,
    OHNE `kind`, `start_min`, `end_min`, `duration_min`, `leg_index` oder `group_id` zu verändern.
    Mit Uhrzeit-Zuordnung (`assign_media_time_slots`) landen die Chips exakt auf den determinierten
    Blöcken (Video-Deadline, Podcast-Teile); ohne sie greift die modulbasierte Zuordnung. Idempotent.
    """
    if not schedule_blocks or not media_specs:
        return schedule_blocks
    timed = [s for s in media_specs if s.get("timing_assigned")]
    legacy = [s for s in media_specs if not s.get("timing_assigned")]

    if timed:
        index = {}
        for blk in schedule_blocks:
            index.setdefault(_ref_key(blk), blk)
        for s in timed:
            vslot = s.get("video_slot") or {}
            target = index.get(_ref_key(vslot.get("block")))
            if target is not None:
                _append_chip(target, vslot.get("chip"))
            for sl in s.get("podcast_slots") or []:
                target = index.get(_ref_key(sl.get("block")))
                if target is not None:
                    _append_chip(target, sl.get("chip"))
    if not legacy:
        return schedule_blocks

    by_gid = {s.get("group_id"): s for s in legacy if s.get("group_id")}
    pod_specs = [s for s in legacy if "podcast" in (s.get("formats") or [])]

    for blk in schedule_blocks:
        gid = blk.get("group_id")
        kind = blk.get("kind", "")
        chips = blk.setdefault("chips", [])

        if gid and gid in by_gid:
            spec = by_gid[gid]
            fmts = spec.get("formats") or []
            if kind == "study" and "video" in fmts:
                tag = f"🎬 NotebookLM-Video (~{spec['video_minutes']}m vorab/Einstieg)"
                if tag not in chips:
                    chips.append(tag)
            if kind == "regio_memo" and "podcast" in fmts:
                tag = f"🎧 NotebookLM-Podcast (~{spec['podcast_minutes']}m · Kopfhörer)"
                if tag not in chips:
                    chips.append(tag)
        elif kind == "regio_memo" and pod_specs:
            p0 = pod_specs[0]
            tag = f"🎧 NotebookLM-Podcast: {p0['module_short']} (~{p0['podcast_minutes']}m)"
            if tag not in chips:
                chips.append(tag)
    return schedule_blocks


# --------------------------------------------------------------------------
# Detaillierte Long-Form-Skript- & Abbildungs-Regie-Prompts für NotebookLM
# --------------------------------------------------------------------------
VIDEO_VISUAL_RULES = """
SPEZIELLE REGELN FÜR NOTEBOOKLM-LERNVIDEOS (MAXIMALE VISUELLE & DIDAKTISCHE QUALITÄT):
- Dieses Dokument wird direkt als visuelles Quell-PDF (mit gerenderten Diagrammen & Formeln) in Google NotebookLM
  hochgeladen, um daraus ein ausführliches **Video Overview (Lernvideo)** zu erzeugen (kostenloser Workflow ohne
  kostenpflichtige NotebookLM Enterprise API).
- Gliedere das Skript in klar nummerierte Video-Kapitel (`## 🎬 Kapitel 1: ... [Ziel: ~X Min.]`, `## 🎬 Kapitel 2: ...`).
- JEDES Kapitel MUSS eine konkrete, echte visuelle Darstellung enthalten (mindestens eins pro Kapitel):
  * Echtes Mermaid-Diagramm (` ```mermaid ` mit `flowchart TD` oder `flowchart LR`, z. B. Ablauf, Baum, Automat,
    Speicher-/Referenzbild, Beweisstruktur, EPK/BPMN/ERM-Modell; Knoten-Labels mit Sonderzeichen/Klammern IMMER in
    Anführungszeichen setzen, z. B. `A["Start (n = 0)"] --> B["Schritt (n + 1)"]`, damit das PDF fehlerfrei rendert), ODER
  * Strukturierte Schritt-für-Schritt-Zustands-/Trace-Tabelle (mit echten konkreten Zahlen/Variablenwerten pro Schritt), ODER
  * Vollständige mathematische Schritt-für-Schritt-Herleitung in LaTeX (`$$...$$`) bzw. kommentierte Code-Visualisierung.
- DIREKT unter JEDER Abbildung, Tabelle, Formel-Herleitung oder Code-Visualisierung MÜSSEN zwingend diese zwei Blöcke stehen:
  1. `> **🎬 Abbildungs- & Folien-Anweisung (NotebookLM Video):**`
     Formuliere JEDE Folien-Anweisung ausführlich (keine 1-Satz-Floskeln!) mit allen 5 Pflicht-Angaben:
     **(a) Folientitel**, **(b) Layout** (was steht links/rechts bzw. oben/unten?), **(c) Beschriftungen** (alle Achsen,
     Knoten, Pfeile, Spaltenköpfe), **(d) Konkrete Beispielwerte** (die auf der Folie sichtbar bleiben) und
     **(e) Visueller Fokus / Vorher→Nachher-Übergang** (welcher Schritt farblich hervorgehoben wird).
  2. `### 🔍 Schritt-für-Schritt-Bild-Erklärung (Sprecher-Leitfaden)`
     Erkläre die Abbildung so, als würdest du mit einem Laserpointer Punkt für Punkt durch das Bild führen
     („Schau zuerst links oben auf …“, „Der Pfeil zu … bedeutet …“, „Vergleiche jetzt Zeile 2 mit Zeile 3 …“),
     inklusive greifbarer Alltags-Analogie (`> **🏠 Alltags-Analogie:** ...`) und typischer Prüfungsfalle
     (`> **⚠️ Typische Klausur-Falle:** ...`).
- Keine leeren Platzhalter („hier Diagramm einfügen“, „analog für b–d“, `// TODO`) – JEDE Abbildung, JEDE Formel,
  JEDE Teilaufgabe (a, b, c, …) und JEDER Rechen-/Beweis-/Code-Schritt muss vollständig ausgeschrieben sein!
"""

PODCAST_AUDIO_RULES = """
SPEZIELLE REGELN FÜR NOTEBOOKLM-PODCASTS (AUSFÜHRLICHER 2-HOST DEEP DIVE OHNE BILDSCHIRM):
- Dieses Dokument wird in Google NotebookLM hochgeladen, um ein langes, tiefgehendes **Audio Overview (Deep-Dive-Podcast)**
  auf Deutsch zu generieren, das im vollen Zug (Stehplatz) oder unterwegs mit Kopfhörern – OHNE Bildschirm – gehört wird.
- Gliedere das Skript in ausführliche Episoden-Akte (`## 🎧 Akt 1: ... [Ziel: ~X Min.]`, `## 🎧 Akt 2: ...`).
- Schreibe so, dass zwei NotebookLM-Hosts (**Host A: souveräner Uni-Tutor**, **Host B: neugierig-kritischer Studierender**)
  einen lebendigen, tiefgehenden Fachdialog führen können:
  * **Kopfkino statt Bildschirmzwang:** Übersetze JEDE Formel, JEDE Datenstruktur, JEDES Modell und JEDEN Code-Ablauf
    vollständig in klare, bildhafte gesprochene Sprache („Stell dir im Kopf vor …“). Niemals „wie man unten sieht“!
  * **Sokratische Rückfragen & Aha-Momente:** Baue in jedem Akt gezielte typische Denkfehler und kritische Nachfragen von
    Host B ein („Moment mal, warum reicht hier eigentlich nicht einfach …?“) und löse sie logisch-präzise auf.
  * **Praxis, Vergleiche & Eselsbrücken:** Verknüpfe Theorie mit realen Beispielen, Kontrasten (Konzept X vs. Y) und
    griffigen Merksätzen (`> **💡 Merksatz / Eselsbrücke:** ...`, `> **⚠️ Typische Klausur-Falle:** ...`).
  * **Aktive Hör-Selbsttests:** Schließe jeden Akt mit 2–3 kurzen **Mitdenk-Fragen** inkl. gedachter 3-Sekunden-Pause und
    klarer mündlicher Auflösung ab.
"""


def build_notebooklm_source_prompt(grp, item, file_names, use_at_refs, media_spec, kind, study=None, print_rules=""):
    """
    Erzeugt den KI-Prompt zur Erstellung eines detaillierten Long-Form-Master-Quellskripts
    für Google NotebookLM (`kind='video'` oder `kind='podcast'`).

    WICHTIGE INVARIANTE:
    - Kein enges Bahn-Wortlimit (`study_word_budget` wird hier bewusst NICHT angewendet!).
    - Darf ausdrücklich lang & tiefgehend sein (20–60 Min. Zielzeit, dynamisch skalierter Long-Form-Wortumfang),
      damit Qualität und Verständlichkeit nicht leiden.
    """
    if kind not in ("video", "podcast"):
        raise ValueError(f"Ungültiger NotebookLM-Medientyp: {kind!r} (erwartet 'video' oder 'podcast').")

    grp = grp or {}
    item = item or {}
    media_spec = media_spec or {}
    study = study or {}

    if use_at_refs:
        files_txt = "\n".join(f"@{n}" for n in (file_names or []))
    else:
        files_txt = "\n".join(f"- {n}" for n in (file_names or []))

    is_video = (kind == "video")
    kind_label = "Lernvideo (NotebookLM Video Overview)" if is_video else "Deep-Dive-Podcast (NotebookLM Audio Overview)"
    target_min = int(
        media_spec.get("video_minutes" if is_video else "podcast_minutes")
        or media_spec.get("target_minutes")
        or (30 if is_video else 32)
    )
    word_range = media_spec.get("video_word_range" if is_video else "podcast_word_range")
    if not (isinstance(word_range, (tuple, list)) and len(word_range) == 2 and word_range[0] > 0):
        word_range = estimate_longform_word_range(target_min, kind)
    w_min, w_max = int(word_range[0]), int(word_range[1])

    w_min_de = f"{w_min:,}".replace(",", ".")
    w_max_de = f"{w_max:,}".replace(",", ".")

    when_txt = media_spec.get("video_when" if is_video else "podcast_when") or media_spec.get("when_label") or "Vorbereitung & unterwegs"
    why_txt = media_spec.get("why_reason") or "Tiefes Verständnis ohne Qualitätsverlust"

    topics = media_spec.get("topics") or [f"Vollständiger Stoff zu {item.get('name', 'Übungsblatt')}"]
    topics_block = "\n".join(f"  {idx}. {t}" for idx, t in enumerate(topics, 1))

    subtasks = list(media_spec.get("subtasks") or [])
    if not subtasks and study:
        subtasks = extract_subtask_checklist(study)
    if subtasks:
        sub_lines = "\n".join(f"  - {st}" for st in subtasks)
        detail_depth_block = (
            "\nDETAIL-TIEFE & TEILAUFGABEN-PFLICHT (JEDE EINZELNE TEILAUFGABE LÜCKENLOS AUSARBEITEN – KEIN 'ANALOG'):\n"
            f"{sub_lines}\n"
            "  * Erkläre für JEDE Teilaufgabe: (1) Aufgabenstellung in eigenen Worten, (2) vollständige Schritt-für-Schritt-Herleitung "
            "mit Begründung jedes Zwischenschritts, (3) konkretes Zahlen-/Daten-/Codebeispiel, (4) Alltags-Analogie & Klausur-Falle.\n"
        )
    else:
        detail_depth_block = (
            "\nDETAIL-TIEFE-PFLICHT (KEIN OBERFLÄCHLICHES ZUSAMMENFASSEN):\n"
            "  * Arbeite JEDES Konzept und JEDE Aufgabe mit vollständiger Herleitung, konkreten Beispielwerten, begründeten "
            "Zwischenschritten, Alltags-Analogie (`> **🏠 Alltags-Analogie:**`) und Klausur-Falle (`> **⚠️ Typische Klausur-Falle:**`) aus.\n"
        )

    excl_sheets = media_spec.get("excluded_sheets") or []
    excl_lecs = media_spec.get("excluded_lectures") or []
    excl_lines = []
    if excl_sheets:
        excl_lines.append("Bereits abgehakte Übungsblätter: " + "; ".join(excl_sheets))
    if excl_lecs:
        excl_lines.append("Bereits erledigte Vorlesungskapitel: " + ", ".join(excl_lecs))
    if excl_lines:
        exclusion_block = (
            "STRIKT AUSGESCHLOSSENE THEMEN (BEREITS ERLEDIGT – NICHT ERNEUT ERKLÄREN):\n- "
            + "\n- ".join(excl_lines)
            + "\n- Höchstens ein kurzer Querverweis in einem Halbsatz, falls als direkte Voraussetzung zwingend nötig.\n"
        )
    else:
        exclusion_block = ""

    blueprint_block = ""
    if is_video:
        artifacts = list(media_spec.get("visual_artifacts") or [])
        if not artifacts:
            artifacts = suggest_visual_artifacts(grp, {"topics": topics, "signals": {}})
        chapters = list(media_spec.get("video_chapters") or [])
        if not chapters:
            chapters = plan_video_chapters(topics, target_min, artifacts)
        art_lines = "\n".join(f"  - {a}" for a in artifacts)
        chap_lines = "\n".join(
            f"  - Kapitel {c['index']}: {c['title']} [Ziel: ~{c['minutes']} Min.] → Pflicht-Visualisierung: {c['required_visual']}"
            for c in chapters
        )
        briefs = build_notebooklm_figure_briefs(grp, {**media_spec, "topics": topics, "visual_artifacts": artifacts, "video_chapters": chapters})
        sample_brief = briefs[1] if len(briefs) > 1 else briefs[0]
        sample_directive = build_figure_directive_block(
            slide_title=sample_brief["slide_title"],
            layout=sample_brief["layout_hint"],
            labels="Alle Knoten, Pfeile/Übergänge, Achsen und Spaltenköpfe eindeutig beschriften",
            example_values="Konkrete Start-, Zwischen- und Ergebniswerte aus der aktuellen Aufgabe",
            focus_transition=sample_brief["focus_hint"],
            walkthrough_steps=[
                "Führe zuerst oben/links in die Ausgangssituation und die Beschriftungen ein.",
                "Zeige Pfeil für Pfeil bzw. Zeile für Zeile den konkreten Übergang am Beispielwert.",
                "Fasse zusammen, woran man das Muster in der Klausur sofort erkennt.",
            ],
            analogy="Greifbares Alltagsbild zur Verankerung der Kernidee.",
            exam_trap="Häufigste Verwechslung oder Vorzeichen-/Randfall-Falle benennen und auflösen.",
        )
        blueprint_block = (
            f"\nFACHSPEZIFISCHE PFLICHT-ABBILDUNGEN (FÜR MAXIMALE VIDEO-QUALITÄT IN NOTEBOOKLM):\n{art_lines}\n\n"
            f"EMPFOHLENE LONG-FORM-KAPITELSTRUKTUR (ALLE KAPITEL VOLLSTÄNDIG AUSARBEITEN):\n{chap_lines}\n\n"
            f"VERBINDLICHES MUSTER FÜR JEDE ABBILDUNGS-ANWEISUNG & BILD-ERKLÄRUNG:\n{sample_directive}\n"
        )
    else:
        hooks = list(media_spec.get("podcast_hooks") or [])
        if not hooks:
            hooks = suggest_podcast_hooks(grp, {"topics": topics, "signals": {}})
        acts = list(media_spec.get("podcast_acts") or [])
        if not acts:
            acts = plan_podcast_acts(topics, target_min, hooks)
        hook_lines = "\n".join(f"  - {h}" for h in hooks)
        act_lines = "\n".join(
            f"  - Akt {a['index']}: {a['title']} [Ziel: ~{a['minutes']} Min.] → Dialog-Fokus: {a['dialogue_hook']}"
            for a in acts
        )
        blueprint_block = (
            f"\nFACHSPEZIFISCHE KOPFKINO- & DIALOG-LEITPLANKEN (2-HOST-PODCAST OHNE BILDSCHIRM):\n{hook_lines}\n\n"
            f"EMPFOHLENE LONG-FORM-EPISODENSTRUKTUR (ALLE AKTE VOLLSTÄNDIG AUSARBEITEN):\n{act_lines}\n"
        )

    mode_rules = VIDEO_VISUAL_RULES if is_video else PODCAST_AUDIO_RULES
    title_prefix = "🎬 Lernvideo-Quellskript" if is_video else "🎧 Podcast-Quellskript"
    final_section = (
        "## 🏁 Gesamt-Synthese, Klausur-Check & Selbsttest-Folien"
        if is_video
        else "## 🏁 Abschluss-Synthese, Top-Merksätze & Großer Hör-Selbsttest"
    )

    return f"""Du bist ein exzellenter Universitäts-Didaktiker, Fachautor und Regisseur für akademische Lernmedien.
Erstelle ein außergewöhnlich gutes, tiefgehendes und VOLLSTÄNDIGES Master-Quellskript auf Deutsch für Google NotebookLM
als Grundlage für ein **{kind_label}** zum Modul „{grp.get('module', '')}“ ({grp.get('category', '')}), Übung „{item.get('name', '')}“.

ZIELSETZUNG, ZEITPUNKT & LÄNGE (QUALITÄT VOR KÜRZE – DARF AUSDRÜCKLICH LANG SEIN!):
- **Format:** {kind_label}
- **Einsatzzeitpunkt:** {when_txt}
- **Didaktische Begründung:** {why_txt}
- **Gewünschte Tiefe & Länge:** Zielumfang ca. **{target_min} Minuten** Laufzeit (Richtwert ca. **{w_min_de} bis {w_max_de}+ Wörter**
  je nach Stoffumfang). **KEINE künstliche Kürzung auf ein kurzes Bahn-Zeitbudget!** Arbeite alle Zusammenhänge, Herleitungen,
  Beispiele, Code-/Beweisschritte und Denkfehler gründlich aus, damit NotebookLM daraus ein erstklassiges, langes
  Lernmedium ohne oberflächliches Gerede erstellt.

PFLICHT-THEMENLISTE (ALLE DIESE THEMEN VOLLSTÄNDIG & TIEFGEHEND ABDECKEN):
{topics_block}
{detail_depth_block}{blueprint_block}
{exclusion_block}
{mode_rules}
{print_rules}

WICHTIGE ANTI-ABSCHNEIDE- & FORMAT-REGELN:
- Beginne in der ALLERERSTEN Zeile direkt mit `# {title_prefix}: {item.get('name', '')} – {grp.get('module', '')}` (kein Vorgeplänkel).
- Füge direkt unter dem Titel eine kompakte Metadaten-Box ein (`> **📌 NotebookLM-Briefing:** Format, Zieldauer ~{target_min} Min., Einsatzzeitpunkt, Kern-Lernziele`).
- Schließe alle Code- und Mermaid-Blöcke sowie Tabellen sauber ab.
- Beende das Dokument IMMER mit `{final_section}` und als allerletzte Zeile `---` gefolgt von `{NOTEBOOKLM_FOOTER}`.

Quellunterlagen (Aufgaben, Lösungen & zugeordnete Vorlesungsfolien vollständig auswerten):
{files_txt}

Gib AUSSCHLIESSLICH das fertige, tiefgehende Markdown-Quellskript aus – ohne Einleitung oder Metakommentare.
"""


def build_figure_directive_block(
    slide_title,
    layout,
    labels,
    example_values,
    focus_transition,
    walkthrough_steps=None,
    analogy="",
    exam_trap="",
):
    """
    Erzeugt einen standardisierten, sofort render- und vorlesbaren Abbildungs-Regieblock
    (`> **🎬 Abbildungs- & Folien-Anweisung (NotebookLM Video):**`) inkl. optionaler
    `### 🔍 Schritt-für-Schritt-Bild-Erklärung`, Alltags-Analogie und Klausur-Falle.
    """
    lines = [
        "> **🎬 Abbildungs- & Folien-Anweisung (NotebookLM Video):**",
        f"> - **Folientitel:** {str(slide_title or 'Visualisierung').strip()}",
        f"> - **Layout:** {str(layout or 'Links Ausgangszustand, rechts Ergebnis').strip()}",
        f"> - **Beschriftungen (Achsen/Knoten/Pfeile/Spalten):** {str(labels or 'Alle Elemente eindeutig beschriftet').strip()}",
        f"> - **Konkrete Beispielwerte:** {str(example_values or 'Konkrete Zahlen-/Datenwerte aus der Aufgabe').strip()}",
        f"> - **Visueller Fokus / Vorher→Nachher:** {str(focus_transition or 'Entscheidenden Übergang farblich hervorheben').strip()}",
    ]
    steps = [str(s).strip() for s in (walkthrough_steps or []) if str(s).strip()]
    if steps or analogy or exam_trap:
        lines.extend(["", "### 🔍 Schritt-für-Schritt-Bild-Erklärung (Sprecher-Leitfaden)"])
        for idx, step in enumerate(steps, start=1):
            lines.append(f"{idx}. {step}")
        if analogy:
            lines.extend(["", f"> **🏠 Alltags-Analogie:** {str(analogy).strip()}"])
        if exam_trap:
            lines.extend(["", f"> **⚠️ Typische Klausur-Falle:** {str(exam_trap).strip()}"])
    return "\n".join(lines)


def build_notebooklm_figure_briefs(grp, media_spec):
    """
    Erzeugt pro Video-Kapitel einen deterministischen Abbildungs-Steckbrief (Folientitel,
    Visualisierungstyp, Layout- und Fokus-Empfehlung), der sowohl im Prompt als auch in der
    Upload-Anleitung (`00_ANLEITUNG_UND_STUDIO_PROMPTS.md`) genutzt wird.
    """
    grp = grp or {}
    spec = media_spec or {}
    gid = str(grp.get("id") or spec.get("group_id") or "")
    topics = list(spec.get("topics") or ["Kernkonzepte"])
    artifacts = list(spec.get("visual_artifacts") or suggest_visual_artifacts(grp, {"topics": topics, "signals": {}}))
    mins = int(spec.get("video_minutes") or spec.get("target_minutes") or 30)
    chapters = list(spec.get("video_chapters") or plan_video_chapters(topics, mins, artifacts))

    layout_by_gid = {
        "fgdi": "Oben formale Aussage/Definition, mittig Beweis-/Zustandsfluss, unten konkretes Gegen- bzw. Zahlenbeispiel",
        "pi1": "Links Code-/Rekursionsstruktur, rechts Speicher-/Call-Stack-Zustand Schritt für Schritt",
        "pp1_grosse_uebung": "Links Algorithmus-Ablauf, rechts Variablen-Trace-Tabelle mit Vorher→Nachher-Zeilen",
        "pp1_projekt": "Links Komponenten-/Klassen-Übersicht, rechts Datenfluss und Schnittstellen-Aufrufe",
        "wifo": "Links Geschäftsprozess/ERM-Diagramm, rechts Entitäten-/Entscheidungstabelle mit Kardinalitäten",
        "marketing": "Links Kurve/2×2-Matrix mit beschrifteten Achsen, rechts Rechen- bzw. Strategie-Tabelle",
    }
    default_layout = layout_by_gid.get(gid, "Links Struktur-Diagramm, rechts konkretes Schritt-für-Schritt-Beispiel")

    briefs = []
    for chap in chapters:
        title = chap.get("title", f"Kapitel {chap.get('index', 1)}")
        vis = chap.get("required_visual", "Mermaid-Diagramm oder Trace-Tabelle")
        focus = f"Schrittweiser Übergang für „{title}“ – kritische Knoten/Werte farblich hervorheben"
        briefs.append(
            {
                "chapter_index": chap.get("index", len(briefs) + 1),
                "slide_title": f"Folie {chap.get('index', len(briefs) + 1)}: {title}",
                "visual_type": vis,
                "layout_hint": default_layout,
                "focus_hint": focus,
            }
        )
    return briefs


_FIGURE_FIELD_PATTERNS = (
    ("title", re.compile(r"folientitel|titel\s*(?:der\s*folie)?", re.I)),
    ("layout", re.compile(r"layout|links|rechts|oben|unten|vertikal|horizontal|spalten", re.I)),
    ("labels", re.compile(r"beschrift|achse|knoten|pfeil|spalte|kante|legende", re.I)),
    ("examples", re.compile(r"beispielwert|beispiel|zahlenwert|konkret|n\s*=|q0|zeile\s*\d", re.I)),
    ("focus", re.compile(r"fokus|vorher\s*(?:→|->|-)\s*nachher|vorher-nachher|hervorheb|highlight|übergang|farblich|markiert", re.I)),
)


def extract_figure_directives(md_text):
    """
    Parst alle `> **🎬 Abbildungs- & Folien-Anweisung (NotebookLM Video):**`-Blöcke aus einem
    Markdown-Skript und bewertet deren 5-Punkte-Vollständigkeit sowie ob unmittelbar danach
    eine `### 🔍 Schritt-für-Schritt-Bild-Erklärung` folgt.
    """
    text = str(md_text or "")
    pat = re.compile(
        r"^>\s*\*\*🎬\s*Abbildungs-\s*&\s*Folien-Anweisung[^\n]*\*\*[^\n]*(?:\n>[^\n]*)*",
        flags=re.M | re.I,
    )
    directives = []
    for idx, m in enumerate(pat.finditer(text), start=1):
        raw = m.group(0)
        wc = len(re.findall(r"\b[\wäöüÄÖÜß-]+\b", raw))
        present = [name for name, fpat in _FIGURE_FIELD_PATTERNS if fpat.search(raw)]
        missing = [name for name, _ in _FIGURE_FIELD_PATTERNS if name not in present]
        # Prüfe die nächsten 450 Zeichen nach dem Block auf zugehörige Bild-Erklärung
        tail = text[m.end():m.end() + 450]
        has_walkthrough = bool(re.search(r"^###\s+(?:🔍\s*)?Schritt-für-Schritt-Bild-Erklärung", tail, flags=re.M | re.I))
        pct = round(100 * len(present) / len(_FIGURE_FIELD_PATTERNS))
        directives.append(
            {
                "index": idx,
                "word_count": wc,
                "raw": raw,
                "fields_present": present,
                "missing_fields": missing,
                "has_walkthrough": has_walkthrough,
                "completeness_pct": pct,
            }
        )
    return directives


def build_notebooklm_script_outline(grp, item, media_spec, kind="video"):
    """
    Erzeugt ein deterministisches, sofort lesbares Struktur-Gerüst (Vorschau / Master-Vorlage)
    für ein NotebookLM-Lernvideo oder einen Deep-Dive-Podcast inkl. Kapitel-/Akt-Zeiten,
    Pflicht-Abbildungen bzw. Dialog-Leitplanken und sauberem Abschluss-Footer.
    """
    if kind not in ("video", "podcast"):
        raise ValueError(f"Ungültiger NotebookLM-Medientyp: {kind!r}")

    grp = grp or {}
    item = item or {}
    spec = media_spec or {}
    mod = grp.get("module") or spec.get("module") or "Modul"
    item_name = item.get("name") or spec.get("item_name") or "Übung"
    topics = list(spec.get("topics") or [f"Kernstoff zu {item_name}"])

    is_video = (kind == "video")
    target_min = int(
        spec.get("video_minutes" if is_video else "podcast_minutes")
        or spec.get("target_minutes")
        or (30 if is_video else 32)
    )
    w_min, w_max = estimate_longform_word_range(target_min, kind)
    when_txt = spec.get("video_when" if is_video else "podcast_when") or spec.get("when_label") or "Vorbereitung & unterwegs"
    excl = list(spec.get("excluded_topics") or spec.get("excluded_lectures") or [])

    if is_video:
        artifacts = list(spec.get("visual_artifacts") or suggest_visual_artifacts(grp, {"topics": topics, "signals": {}}))
        chapters = list(spec.get("video_chapters") or plan_video_chapters(topics, target_min, artifacts))
        lines = [
            f"# 🎬 Lernvideo-Quellskript: {item_name} – {mod}",
            "",
            f"> **📌 NotebookLM-Briefing:** Lernvideo (Video Overview) · Ziel ~{target_min} Min. "
            f"(Richtwert {w_min}–{w_max}+ Wörter) · Einsatz: {when_txt}",
            "",
        ]
        if excl:
            lines.extend([f"> **🚫 Ausgeschlossen (bereits erledigt):** {', '.join(excl[:6])}", ""])
        for chap in chapters:
            lines.extend([
                f"## 🎬 Kapitel {chap['index']}: {chap['title']} [Ziel: ~{chap['minutes']} Min.]",
                f"- **Abgedeckte Themen:** {'; '.join(chap['topics'])}",
                f"- **Pflicht-Visualisierung:** {chap['required_visual']}",
                "- **Enthält:** Gerenderte Grafik/Tabelle/Formel-Herleitung → `> **🎬 Abbildungs- & Folien-Anweisung (NotebookLM Video):**` → `### 🔍 Schritt-für-Schritt-Bild-Erklärung` + Alltags-Analogie & Klausurfalle.",
                "",
            ])
        lines.extend(["---", NOTEBOOKLM_FOOTER, ""])
        return "\n".join(lines)

    hooks = list(spec.get("podcast_hooks") or suggest_podcast_hooks(grp, {"topics": topics, "signals": {}}))
    acts = list(spec.get("podcast_acts") or plan_podcast_acts(topics, target_min, hooks))
    lines = [
        f"# 🎧 Podcast-Quellskript: {item_name} – {mod}",
        "",
        f"> **📌 NotebookLM-Briefing:** Deep-Dive-Podcast (Audio Overview, 2 Hosts) · Ziel ~{target_min} Min. "
        f"(Richtwert {w_min}–{w_max}+ Wörter) · Einsatz: {when_txt}",
        "",
    ]
    if excl:
        lines.extend([f"> **🚫 Ausgeschlossen (bereits erledigt):** {', '.join(excl[:6])}", ""])
    for act in acts:
        lines.extend([
            f"## 🎧 Akt {act['index']}: {act['title']} [Ziel: ~{act['minutes']} Min.]",
            f"- **Abgedeckte Themen:** {'; '.join(act['topics'])}",
            f"- **Kopfkino- & Dialog-Fokus:** {act['dialogue_hook']}",
            "- **Enthält:** Host-A/Host-B-Fachdialog ohne Bildschirmzwang + Merksatz/Klausurfalle + Mitdenk-Fragen (3-Sekunden-Pause).",
            "",
        ])
    lines.extend(["---", NOTEBOOKLM_FOOTER, ""])
    return "\n".join(lines)


def build_studio_custom_prompt(grp, item, media_spec, kind):
    """
    Erstellt den passgenauen, kopierfertigen deutschen Anweisungs-Prompt für das Feld
    „Anpassen“ (Customize) in Google NotebookLM Studio (Video Overview / Audio Overview).
    """
    if kind not in ("video", "podcast"):
        raise ValueError(f"Ungültiger NotebookLM-Medientyp: {kind!r}")

    grp = grp or {}
    item = item or {}
    media_spec = media_spec or {}
    mod = grp.get("module") or "Modul"
    item_name = item.get("name") or "Übung"
    topics = media_spec.get("topics") or [item_name]
    topics_txt = "; ".join(topics[:8])
    excl = list(media_spec.get("excluded_lectures") or [])[:4]
    excl_txt = f" Bereits erledigte Themen ({', '.join(excl)}) NICHT wiederholen." if excl else ""

    if kind == "video":
        mins = int(media_spec.get("video_minutes") or media_spec.get("target_minutes") or 30)
        chapters = media_spec.get("video_chapters") or []
        chap_hint = f" Folge der {len(chapters)}-Kapitel-Dramaturgie im Quellskript ohne Kapitel zu überspringen." if chapters else ""
        return (
            f"Erstelle ein ausführliches, tiefgehendes Lernvideo auf Deutsch (darf gerne lang sein, Ziel ca. {mins} Min., "
            f"nichts oberflächlich abkürzen oder hetzen!) für Studierende der Uni Mannheim zum Modul „{mod}“ ({item_name}). "
            f"Fokus-Themen: {topics_txt}.{excl_txt}{chap_hint} "
            f"WICHTIG FÜR DIE VISUELLE QUALITÄT: Nutze zwingend alle im hochgeladenen Quell-PDF gerenderten Diagramme, Tabellen, "
            f"Formel-Herleitungen, Code-Traces sowie jeden Block „Abbildungs- & Folien-Anweisung (NotebookLM Video)“ für klare, "
            f"strukturierte Lernfolien. Erkläre jede Abbildung anhand der „Schritt-für-Schritt-Bild-Erklärung“ visuell und "
            f"nachvollziehbar (Knoten, Pfeile, konkrete Beispielwerte, Vorher-Nachher-Zustände), baue Alltags-Analogien und "
            f"typische Klausurfallen ein und schließe mit einer kompakten Selbsttest-Folie ab."
        )

    mins = int(media_spec.get("podcast_minutes") or media_spec.get("target_minutes") or 32)
    acts = media_spec.get("podcast_acts") or []
    act_hint = f" Folge der {len(acts)}-Akte-Dramaturgie im Quellskript ohne Themen zu überspringen." if acts else ""
    return (
        f"Erstelle einen ausführlichen, tiefgehenden Deep-Dive-Podcast auf Deutsch (darf gerne lang gehen, Ziel ca. {mins} Min., "
        f"nicht oberflächlich kürzen!) für Studierende der Uni Mannheim zum Modul „{mod}“ ({item_name}). "
        f"Fokus-Themen: {topics_txt}.{excl_txt}{act_hint} "
        f"STIL & DIDAKTIK: Zwei Hosts im lebendigen Tutor-und-Studierenden-Dialog – Host B stellt echte, kritische "
        f"Verständnisfragen und spricht typische Denkfehler an, Host A erklärt logisch und anschaulich. "
        f"Der Podcast wird im Zug/unterwegs OHNE Bildschirm gehört: Übersetze jede Formel, Struktur und Aufgabe in bildhafte "
        f"gesprochene Sprache (Kopfkino-Analogien), nenne Eselsbrücken und Klausurfallen und baue nach jedem Kapitel "
        f"kurze aktive Mitdenk-Fragen mit 3 Sekunden Pause und anschließender Auflösung ein."
    )


_OUTER_FENCE_TAG_RE = re.compile(r"^```[ \t]*(markdown|md)?[ \t]*$", flags=re.I)


def _first_h1_outside_fences(text):
    """Startposition der ersten echten H1-Zeile (`# …`) außerhalb von Code-/Mermaid-Fences, sonst -1."""
    in_fence = False
    pos = 0
    for line in text.split("\n"):
        if line.startswith("```"):
            in_fence = not in_fence
        elif not in_fence and line.startswith("# "):
            return pos
        pos += len(line) + 1
    return -1


def clean_notebooklm_markdown(text, kind="video"):
    """Bereinigt KI-Ausgaben für NotebookLM-Skripte (CRLF-sicher, eigener Footer, kein veralteter Meta-Kommentar)."""
    raw = _normalize_newlines(text).strip()

    # 1. Äußeren Markdown-Wrapper (```markdown ... ```) sauber entfernen, auch bei Vor-/Nachwort.
    #    Nur die ERSTE Fence-Zeile kommt infrage – und nur vor dem Titel (bzw. explizit ```markdown direkt vor
    #    einem H1). Sonst gälten die Schluss-Fence eines inneren Blocks + ein `# Kommentar` in einem Code-Block
    #    als Wrapper/Titel, und der gesamte Skript-Anfang ginge verloren.
    outer_fence_removed = False
    m_fence = _FENCE_LINE_RE.search(raw)
    m_tag = _OUTER_FENCE_TAG_RE.match(m_fence.group(0)) if m_fence else None
    if m_tag:
        after_open = raw[m_fence.end():]
        explicit = bool(m_tag.group(1))
        starts_h1 = after_open.lstrip().startswith("# ")
        first_h1 = re.search(r"^# ", raw, flags=re.M)
        h1_after_fence = first_h1 is not None and first_h1.start() > m_fence.start()
        if (h1_after_fence and (explicit or starts_h1 or m_fence.start() == 0)) or (explicit and starts_h1):
            raw = after_open
            outer_fence_removed = True

    cleaned = raw.strip()
    h1_pos = _first_h1_outside_fences(cleaned)  # `# Kommentare` in Code-Blöcken sind kein Titel
    if h1_pos > 0:
        cleaned = cleaned[h1_pos:]

    # Falls nach entferntem äußeren Wrapper am Ende noch dessen schließendes ``` (ggf. + KI-Nachwort) steht:
    if outer_fence_removed:
        fences = list(_FENCE_LINE_RE.finditer(cleaned))
        if len(fences) % 2 != 0:
            last_f = fences[-1]
            cleaned = cleaned[:last_f.start()].rstrip()
    else:
        # Auch ohne explizites ```markdown oben: eine unbalancierte einsame Abschluss-Fence am Dokumentende kappen
        fences = list(_FENCE_LINE_RE.finditer(cleaned))
        if len(fences) % 2 != 0 and cleaned.rstrip().endswith("```"):
            last_f = fences[-1]
            # Nur kappen, wenn die letzte Zeile eine reine schließende Fence ohne Sprach-Tag ist
            if last_f.group(0).strip() == "```":
                # Prüfe, ob es sich um einen ungeschlossenen inneren Block handelt (vorheriger Block hatte Sprach-Tag)
                prev_tag = fences[-2].group(0).strip() if len(fences) >= 2 else ""
                if len(fences) == 1 or prev_tag == "```":
                    cleaned = cleaned[:last_f.start()].rstrip()

    # Veraltete oder duplizierte Meta-Kommentare entfernen (frischer Scope-Hash wird erst am Ende gesetzt)
    cleaned = NOTEBOOKLM_META_RE.sub("", cleaned).rstrip()

    # Versehentlich von der KI kopierten regulären Lernblatt-Footer entfernen
    cleaned = re.sub(
        r"\n*---\s*\n\*Entspannt Reisen · Lernblatt vollständig abgeschlossen\.\*\s*$",
        "",
        cleaned,
        flags=re.M,
    ).rstrip()
    cleaned = cleaned.replace("*Entspannt Reisen · Lernblatt vollständig abgeschlossen.*", "").rstrip()

    # Offene innere Code-/Mermaid-Blöcke sauber schließen (z. B. nach Abbruch)
    fence_count = len(_FENCE_RE.findall(cleaned))
    if fence_count % 2 != 0:
        cleaned = cleaned.rstrip() + "\n```\n"

    if NOTEBOOKLM_FOOTER not in cleaned:
        cleaned = cleaned.rstrip() + "\n\n---\n" + NOTEBOOKLM_FOOTER + "\n"
    return cleaned


_PLACEHOLDER_PATTERNS = (
    (re.compile(r"hier\s+(?:ein\s+)?diagramm\s+einf", re.I), "Leerer Diagramm-Platzhalter gefunden"),
    (re.compile(r"\banalog\s+f(?:ü|ue)r\s+(?:die\s+)?(?:aufgaben?|teilaufgaben?|[b-z]\s*[-–]\s*[c-z])", re.I), "Unzulässige Abkürzung ('analog für ...') gefunden"),
    (re.compile(r"(?://|#)\s*TODO\b", re.I), "Unvollständiger TODO-Platzhalter im Code gefunden"),
    (re.compile(r"\[\s*(?:abbildung|grafik|bild)\s+hier\s*\]", re.I), "Platzhalter-Klammer statt echter Abbildung gefunden"),
)

_SCREEN_DEP_PATTERNS = (
    re.compile(r"\bwie\s+(?:man|du)\s+(?:unten|oben|hier\s+im\s+bild)\s+sieh", re.I),
    re.compile(r"\bsiehe\s+(?:abbildung|grafik|tabelle)\s+unten\b", re.I),
)

_MERMAID_DIRECTIVES = (
    "flowchart", "graph", "sequencediagram", "statediagram", "statediagram-v2",
    "classdiagram", "erdiagram", "mindmap", "timeline", "pie", "quadrantchart",
)
_UNQUOTED_MERMAID_PAREN_RE = re.compile(r"\b[A-Za-z0-9_]+\[(?![\"\[])[^\]\"\n]*[()][^\]\"\n]*\]")
_TOPIC_STOPWORDS = {
    "vorlesung", "aufgabe", "aufgaben", "teilaufgaben", "teilaufgabe", "kernstoff",
    "uebung", "uebungsblatt", "blatt", "modul", "thema", "kapitel", "teil",
    "und", "oder", "fuer", "mit", "von", "der", "die", "das", "ein", "eine",
    "aktuelles", "tutorium", "projekt",
}


def check_mermaid_blocks(md_text):
    """
    Prüft alle ```mermaid-Blöcke auf PDF-Render-Tauglichkeit (nicht leer, gültige
    Diagramm-Direktive, keine ungeschützten Klammern in eckigen Knoten-Labels).
    """
    text = _normalize_newlines(md_text)
    blocks = _MERMAID_BLOCK_RE.findall(text)
    issues = []
    for idx, body in enumerate(blocks, start=1):
        lines = [ln.strip() for ln in body.splitlines() if ln.strip() and not ln.strip().startswith("%%")]
        if not lines:
            issues.append(f"Mermaid-Block #{idx} ist leer.")
            continue
        first_tok = lines[0].split()[0].lower()
        if first_tok not in _MERMAID_DIRECTIVES:
            issues.append(f"Mermaid-Block #{idx} beginnt mit unbekannter Direktive '{lines[0].split()[0]}'.")
        for ln in lines[1:]:
            if ln.lower().startswith(("subgraph ", "style ", "classdef ", "linkstyle ")):
                continue
            if _UNQUOTED_MERMAID_PAREN_RE.search(ln):
                issues.append(
                    f"Mermaid-Block #{idx} enthält ungeschützte Klammern in Knoten-Label ('{ln[:60]}') – bitte in Anführungszeichen setzen."
                )
                break
    return {"count": len(blocks), "issues": issues}


def _topic_keywords(topic_str):
    norm = _normalize_text(topic_str)
    tokens = re.findall(r"[a-z0-9]{4,}", norm)
    return [t for t in tokens if t not in _TOPIC_STOPWORDS and not re.match(r"^(?:vl|ub|ue|w|p)\d+$", t)]


def _subtask_pattern(label):
    """
    Such-Regex für eine Teilaufgabe aus `extract_subtask_checklist` (None = nicht prüfbar):
    'Aufgabe 1a'/'Aufgabe 1ii' → '1a', '1 a)', '1.(a)', 'Teilaufgabe a'; 'Aufgabe 2.1' → '2.1', '2) 1', '2 (1)'
    (nie 'Aufgabe 21' oder '2.10'); sonst wörtlich 'Aufgabe X' bzw. 'Teilaufgabe X'.
    """
    s = str(label or "").strip()
    m = re.match(r"^Aufgabe\s+(\d+)(?:\.(\d{1,2})|([a-z]{1,4}))\b", s, flags=re.I)
    if m:
        num_s = m.group(1)
        if m.group(2):
            part_s = m.group(2)
            return re.compile(rf"\b{num_s}\s*(?:[\.\)]\s*\(?\s*{part_s}\b|\(\s*{part_s}\s*\))", flags=re.I)
        part_s = m.group(3).lower()
        return re.compile(
            rf"(?:\b(?:aufgabe\s*)?{num_s}\s*[\.\)]?\s*\(?{part_s}\)?\b|\bteilaufgabe\s*\(?{part_s}\)?\b)",
            flags=re.I,
        )
    m = re.match(r"^(?:Aufgabe|Teilaufgabe)\s+(\d*[a-zA-Z0-9]+)", s, flags=re.I)
    if not m:
        return None
    return re.compile(rf"\b(?:teilaufgabe|aufgabe)\s*\(?{re.escape(m.group(1).lower())}\)?\b", flags=re.I)


def analyze_script_detail_depth(md_text, kind="video", subtasks=None):
    """
    Misst die inhaltliche Detailtiefe eines NotebookLM-Skripts:
    - Wortanzahl pro Kapitel/Akt (erkennt oberflächliche / dünne Kapitel < 60 Wörter),
    - Dichte an Alltags-Analogien, Klausur-Fallen und ausgearbeiteten Zwischenschritten,
    - Ausführlichkeit der Abbildungs- & Folien-Anweisungen (bei Video),
    - Optional Abdeckung einzelner Teilaufgaben (`subtasks`, z. B. 'Aufgabe 1a').
    """
    text = _normalize_newlines(md_text)
    norm_text = _normalize_text(text)

    if kind == "video":
        sec_pat = re.compile(r"^##\s+(?:🎬\s*)?(Kapitel\s+\d+[^\n]*)", flags=re.M)
    else:
        sec_pat = re.compile(r"^##\s+(?:🎧\s*)?(Akt\s+\d+[^\n]*)", flags=re.M)

    matches = list(sec_pat.finditer(text))
    section_word_counts = []
    thin_sections = []
    for idx, m in enumerate(matches):
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        body = text[start:end]
        # Bei letztem Kapitel ggf. nachgestellten Abschlussabschnitt (## 🏁) abgrenzen
        m_end = re.search(r"^##\s+🏁", body, flags=re.M)
        if m_end:
            body = body[:m_end.start()]
        wc = len(_WORD_RE.findall(body))
        title = m.group(1).strip()
        section_word_counts.append({"title": title, "words": wc})
        if wc < 60:
            thin_sections.append(f"{title} ({wc} Wörter)")

    avg_section_words = (
        round(sum(s["words"] for s in section_word_counts) / len(section_word_counts))
        if section_word_counts
        else 0
    )

    analogy_cnt = len(re.findall(r"Alltags-Analogie|Alltags-Beispiel|Stell\s+dir\s+(?:vor|im\s+Kopf)", text, flags=re.I))
    exam_trap_cnt = len(re.findall(r"Klausur-Falle|Prüfungsfalle|Typische\s+(?:Beweis-|Code-|Klausur-)?Falle|Denkfehler", text, flags=re.I))
    worked_step_cnt = len(re.findall(
        r"(?:\bSchritt\s+\d+|\bInduktionsanfang\b|\bInduktionsschritt\b|\bInduktionsvoraussetzung\b|^\s*\d+\.\s+\*\*)",
        text,
        flags=re.M | re.I,
    ))

    # Ausführlichkeit & 5-Punkte-Vollständigkeit jedes `> **🎬 Abbildungs- & Folien-Anweisung ...`**-Blocks messen
    figure_directives = extract_figure_directives(text)
    fig_word_counts = [d["word_count"] for d in figure_directives]
    avg_fig_words = round(sum(fig_word_counts) / len(fig_word_counts)) if fig_word_counts else 0
    avg_fig_completeness = (
        round(sum(d["completeness_pct"] for d in figure_directives) / len(figure_directives))
        if figure_directives
        else 0
    )
    walkthrough_paired_cnt = sum(1 for d in figure_directives if d["has_walkthrough"])

    # Optionale Teilaufgaben-Abdeckung (z. B. 'Aufgabe 1a', '1b', '1c')
    missing_subtasks = []
    for st in (subtasks or []):
        pat = _subtask_pattern(st)
        if pat is not None and not pat.search(norm_text):
            missing_subtasks.append(str(st))

    detail_hints = []
    if analogy_cnt < 1:
        detail_hints.append("Mindestens 1–2 greifbare Alltags-Analogien (`> **🏠 Alltags-Analogie:**`) ergänzen.")
    if exam_trap_cnt < 1:
        detail_hints.append("Konkrete Klausur-Fallen (`> **⚠️ Typische Klausur-Falle:**`) pro Kernkonzept ergänzen.")
    if kind == "video" and fig_word_counts and avg_fig_words < 18:
        detail_hints.append(
            f"Abbildungs- & Folien-Anweisungen sind noch zu knapp (Ø {avg_fig_words} Wörter) – Folientitel, Layout, Beschriftungen, Beispielwerte und Fokus-Übergang konkret ausformulieren."
        )
    if kind == "video" and figure_directives and avg_fig_completeness < 60:
        detail_hints.append(
            f"Abbildungs-Anweisungen fehlen zentrale Regie-Elemente (Ø {avg_fig_completeness}% der 5 Pflichtfelder: Folientitel, Layout, Beschriftungen, Beispielwerte, Fokus)."
        )
    if missing_subtasks:
        detail_hints.append(
            f"Einzelne Teilaufgaben explizit kennzeichnen und vollständig vorrechnen: {', '.join(missing_subtasks[:5])}."
        )

    detail_score = 100
    detail_score -= 20 * len(thin_sections)
    if analogy_cnt < 1:
        detail_score -= 10
    if exam_trap_cnt < 1:
        detail_score -= 10
    if kind == "video" and fig_word_counts and avg_fig_words < 18:
        detail_score -= 15
    if kind == "video" and figure_directives and avg_fig_completeness < 60:
        detail_score -= 10
    if missing_subtasks:
        detail_score -= min(25, 8 * len(missing_subtasks))
    detail_score = max(0, detail_score)

    return {
        "section_word_counts": section_word_counts,
        "thin_sections": thin_sections,
        "avg_section_words": avg_section_words,
        "analogy_count": analogy_cnt,
        "exam_trap_count": exam_trap_cnt,
        "worked_step_count": worked_step_cnt,
        "avg_figure_instruction_words": avg_fig_words,
        "figure_directives": figure_directives,
        "avg_figure_completeness_pct": avg_fig_completeness,
        "walkthrough_paired_count": walkthrough_paired_cnt,
        "missing_subtasks": missing_subtasks,
        "detail_score": detail_score,
        "detail_hints": detail_hints,
    }


def validate_notebooklm_script(md_text, kind="video", media_spec=None, strict_subtasks=False):
    """
    Prüft ein generiertes NotebookLM-Quellskript deterministisch auf Long-Form-Qualität,
    Vollständigkeit, Detailtiefe, Themen-Abdeckung, Mermaid-Render-Sicherheit,
    Abbildungs-Anweisungen (Video) bzw. 2-Host-Kopfkino (Podcast).
    Stellt die Invariante „Qualität soll nicht leiden“ programmatisch sicher.
    """
    if kind not in ("video", "podcast"):
        raise ValueError(f"Ungültiger NotebookLM-Medientyp: {kind!r}")

    text = _normalize_newlines(md_text)
    norm_text = _normalize_text(text)
    spec = media_spec or {}
    words = _WORD_RE.findall(text)
    word_count = len(words)

    issues = []
    warnings = []

    if not text.lstrip().startswith("# "):
        issues.append("Hauptüberschrift (# ...) fehlt in der ersten Zeile.")

    fence_count = len(_FENCE_RE.findall(text))
    if fence_count % 2 != 0:
        issues.append("Unbalancierte Code-/Mermaid-Fences (```) im Skript.")

    if NOTEBOOKLM_FOOTER not in text:
        issues.append("NotebookLM-Abschluss-Footer fehlt (Hinweis auf abgeschnittene Ausgabe).")

    for pat, msg in _PLACEHOLDER_PATTERNS:
        if pat.search(text):
            issues.append(msg)

    mermaid_report = check_mermaid_blocks(text)
    for m_issue in mermaid_report["issues"]:
        issues.append(m_issue)

    detail_metrics = analyze_script_detail_depth(text, kind=kind, subtasks=spec.get("subtasks"))
    if detail_metrics["thin_sections"]:
        issues.append(
            f"Zu oberflächliche / dünne Kapitel (< 60 Wörter): {', '.join(detail_metrics['thin_sections'][:3])}."
        )
    if strict_subtasks and detail_metrics["missing_subtasks"]:
        issues.append(
            f"Fehlende Pflicht-Teilaufgaben im Skript: {', '.join(detail_metrics['missing_subtasks'][:5])}."
        )

    target_min = int(
        spec.get("video_minutes" if kind == "video" else "podcast_minutes")
        or spec.get("target_minutes")
        or (30 if kind == "video" else 32)
    )
    expected_min_words, _ = estimate_longform_word_range(target_min, kind)
    # Harte Untergrenze bei 55% des Long-Form-Richtwerts (mind. 1200 Wörter), darunter Warnung
    hard_floor = max(1200, int(expected_min_words * 0.55))
    if word_count < hard_floor:
        issues.append(
            f"Skript zu kurz für Long-Form (~{target_min} Min.): {word_count} Wörter "
            f"(Minimum {hard_floor}, Ziel ab {expected_min_words} Wörter)."
        )
    elif word_count < expected_min_words:
        warnings.append(
            f"Wortumfang ({word_count}) liegt leicht unter dem Zielrichtwert ({expected_min_words}+ Wörter)."
        )

    # Pflicht-Themen-Abdeckung prüfen (falls in media_spec übergeben)
    req_topics = [str(t).strip() for t in (spec.get("topics") or []) if str(t).strip()]
    covered_topics = []
    missing_topics = []
    for topic in req_topics:
        kws = _topic_keywords(topic)
        if not kws or any(kw in norm_text for kw in kws):
            covered_topics.append(topic)
        else:
            missing_topics.append(topic)
    if missing_topics:
        issues.append(f"Pflicht-Themen im Skript nicht abgedeckt: {', '.join(missing_topics[:4])}.")

    # Prüfen, ob bereits erledigte Themen versehentlich ein eigenes Hauptkapitel bekommen haben
    h2_headings_norm = [_normalize_text(h) for h in _H2_RE.findall(text)]
    excl_candidates = list(spec.get("excluded_lectures") or [])
    excluded_heading_hits = []
    for excl in excl_candidates:
        ex_kws = _topic_keywords(excl)
        if ex_kws and any(all(kw in h for kw in ex_kws[:2]) for h in h2_headings_norm):
            excluded_heading_hits.append(excl)
    if excluded_heading_hits:
        warnings.append(
            f"Bereits erledigtes Kapitel hat eine eigene Überschrift erhalten: {', '.join(excluded_heading_hits[:3])}."
        )

    mermaid_cnt = len(_MERMAID_OPEN_RE.findall(text))
    latex_block_cnt = len(_LATEX_BLOCK_RE.findall(text))
    table_cnt = len(_TABLE_RE.findall(text))
    visual_block_cnt = mermaid_cnt + latex_block_cnt + table_cnt

    fig_instr_cnt = len(_FIG_INSTR_RE.findall(text))
    fig_walk_cnt = len(_FIG_WALK_RE.findall(text))

    if kind == "video":
        chapter_cnt = len(re.findall(r"^##\s+(?:🎬\s*)?Kapitel\s+\d+", text, flags=re.M))
        if chapter_cnt < 2:
            issues.append(f"Zu wenige strukturierte Video-Kapitel (`## 🎬 Kapitel N`): gefunden {chapter_cnt}, erwartet >= 2.")
        if visual_block_cnt < 2:
            issues.append(
                f"Zu wenige echte visuelle Elemente (Mermaid/LaTeX-Herleitung/Tabellen): gefunden {visual_block_cnt}, erwartet >= 2."
            )
        if fig_instr_cnt < 2:
            issues.append(
                f"Zu wenige 'Abbildungs- & Folien-Anweisung (NotebookLM Video)'-Blöcke: gefunden {fig_instr_cnt}, erwartet >= 2."
            )
        if fig_walk_cnt < 2:
            issues.append(
                f"Zu wenige 'Schritt-für-Schritt-Bild-Erklärung'-Blöcke: gefunden {fig_walk_cnt}, erwartet >= 2."
            )
        if visual_block_cnt > 0 and fig_instr_cnt < min(visual_block_cnt, chapter_cnt or 2):
            warnings.append("Nicht jede Abbildung hat einen eigenen Abbildungs- & Folien-Anweisungs-Block.")
    else:
        chapter_cnt = len(re.findall(r"^##\s+(?:🎧\s*)?Akt\s+\d+", text, flags=re.M))
        if chapter_cnt < 2:
            issues.append(f"Zu wenige Podcast-Akte (`## 🎧 Akt N`): gefunden {chapter_cnt}, erwartet >= 2.")
        has_hosts = bool(re.search(r"\bHost\s*A\b", text) and re.search(r"\bHost\s*B\b", text))
        if not has_hosts:
            issues.append("2-Host-Dialogstruktur ('Host A' und 'Host B') fehlt im Podcast-Skript.")
        if not re.search(r"3-Sekunden-Pause|Mitdenk-Frage|Selbsttest", text, flags=re.I):
            issues.append("Aktive Hör-Selbsttests / Mitdenk-Fragen mit 3-Sekunden-Pause fehlen.")
        for pat in _SCREEN_DEP_PATTERNS:
            if pat.search(text):
                issues.append("Bildschirmabhängige Formulierung im Audio-Podcast gefunden (z. B. 'wie man unten sieht').")
                break

    score = max(0, 100 - 20 * len(issues) - 5 * len(warnings))
    return {
        "ok": len(issues) == 0,
        "score": score,
        "word_count": word_count,
        "expected_min_words": expected_min_words,
        "chapter_count": chapter_cnt,
        "visual_block_count": visual_block_cnt,
        "mermaid_count": mermaid_cnt,
        "mermaid_issues": mermaid_report["issues"],
        "figure_instruction_count": fig_instr_cnt,
        "figure_walkthrough_count": fig_walk_cnt,
        "covered_topics": covered_topics,
        "missing_topics": missing_topics,
        "excluded_heading_hits": excluded_heading_hits,
        "detail_metrics": detail_metrics,
        "detail_hints": detail_metrics["detail_hints"],
        "issues": issues,
        "warnings": warnings,
    }


def build_notebooklm_revision_prompt(original_md, validation_report, kind="video", media_spec=None):
    """
    Erzeugt einen gezielten Qualitäts-Nachbesserungs-Prompt, falls `validate_notebooklm_script`
    Mängel meldet (z. B. zu kurz, fehlende Abbildungs-Anweisungen, dünne Kapitel oder Platzhalter).
    """
    if kind not in ("video", "podcast"):
        raise ValueError(f"Ungültiger NotebookLM-Medientyp: {kind!r}")
    rep = validation_report or {}
    issues = list(rep.get("issues") or [])
    warnings = list(rep.get("warnings") or [])
    detail_hints = list(rep.get("detail_hints") or [])
    lines = [f"- BEHEBEN: {i}" for i in issues]
    lines.extend(f"- VERBESSERN: {w}" for w in warnings)
    lines.extend(f"- VERTIEFEN: {h}" for h in detail_hints)
    bullets = "\n".join(lines) if lines else "- Vertiefe Beispiele, Abbildungs-Erklärungen und Zwischenschritte weiter."

    kind_txt = "Lernvideo-Quellskript" if kind == "video" else "Deep-Dive-Podcast-Quellskript"
    spec = media_spec or {}
    target_min = int(
        spec.get("video_minutes" if kind == "video" else "podcast_minutes")
        or spec.get("target_minutes")
        or 30
    )
    return (
        f"Überarbeite und erweitere das folgende NotebookLM-{kind_txt} (Ziel: ~{target_min} Min., Long-Form ohne Qualitätsverlust).\n"
        f"Behebe ALLE folgenden Qualitätsmängel vollständig, ohne bestehenden guten Inhalt zu kürzen:\n"
        f"{bullets}\n\n"
        f"Gib AUSSCHLIESSLICH das vollständige, verbesserte Markdown-Quellskript (inkl. aller Diagramme, "
        f"Abbildungs-Anweisungen und `{NOTEBOOKLM_FOOTER}` am Ende) aus.\n\n"
        f"--- AKTUELLER ENTWURF ---\n{original_md or ''}\n"
    )


def notebooklm_meta_comment(kind, scope_hash):
    return f"\n\n<!-- entspannt-reisen-notebooklm v={NOTEBOOKLM_FORMAT_VERSION} kind={kind} scope={scope_hash} -->\n"


def cached_notebooklm_matches(md_text, kind, scope_hash):
    """Prüft, ob ein gespeichertes NotebookLM-Skript in Format-Version, Typ und Stoff-Scope passt."""
    m = NOTEBOOKLM_META_RE.search(md_text or "")
    return bool(
        m
        and int(m.group(1)) == NOTEBOOKLM_FORMAT_VERSION
        and m.group(2) == kind
        and m.group(3) == str(scope_hash or "")
    )


# --------------------------------------------------------------------------
# Long-Form-Quellskripte über die KI-Kaskade der App (NotebookLM hat keine kostenlose API)
# --------------------------------------------------------------------------
NOTEBOOKLM_REVISION_MIN_SCORE = 85  # darunter (oder bei harten Mängeln) folgt eine gezielte Nachbesserung
NOTEBOOKLM_TRUNCATION_ISSUE = (
    "Ausgabe vermutlich abgeschnitten: Abschluss-Abschnitt (`## 🏁 …`) und Abschluss-Footer fehlen – "
    "Skript vollständig bis zum Ende ausgeben."
)
_FINAL_SECTION_RE = re.compile(r"^##\s+(?:🏁|.*\b(?:Gesamt|Abschluss)-Synthese)", flags=re.M | re.I)


def _looks_truncated(raw_text, md_text):
    """
    Rohausgabe ohne Abschluss-Footer UND Skript ohne Abschluss-Abschnitt (## 🏁 / Synthese) ⇒ vermutlich abgeschnitten.
    Nötig, weil `clean_notebooklm_markdown` den Footer selbst ergänzt – der Validator sieht das Abschneiden sonst nie.
    """
    return (
        NOTEBOOKLM_FOOTER not in _normalize_newlines(raw_text)
        and not _FINAL_SECTION_RE.search(_normalize_newlines(md_text))
    )


def _script_rank(report):
    """Vergleichsschlüssel für Skript-Fassungen: zuerst bestandenes Qualitäts-Gate, dann Score."""
    rep = report or {}
    try:
        score = float(rep.get("score") or 0)
    except (TypeError, ValueError):
        score = 0.0
    return (bool(rep.get("ok")), score)


def notebooklm_script_scope_hash(grp, item, media_spec=None, study=None):
    """Stoff-Scope eines Quellskripts (Cache-Schlüssel): bevorzugt den Hash aus dem Medienplan."""
    return str((media_spec or {}).get("scope_hash") or compute_scope_hash(grp, item, study))


def generate_notebooklm_longform_script(
    grp,
    item,
    media_spec,
    kind,
    ai_call,
    study=None,
    print_rules="",
    max_revisions=1,
    render_fix=None,
    log=None,
    scope_hash=None,
):
    """
    Erzeugt ein detailliertes Long-Form-Quellskript (Lernvideo/Podcast) über einen injizierten KI-Aufruf –
    kostenlos über die vorhandene KI-Kaskade der App, da NotebookLM keine freie API für Video-/Audio-Übersichten hat.

    - `ai_call(prompt_for)` → `(markdown, provider_id)`; `prompt_for(file_names, use_at_refs)` baut den Prompt
      passend zur jeweiligen KI (CLI mit @-Referenzen, API mit Datei-Upload).
    - Qualitäts-Gate: `clean_notebooklm_markdown` + `validate_notebooklm_script` (bei Teilaufgaben strikt);
      bei Mängeln oder Score < NOTEBOOKLM_REVISION_MIN_SCORE bis zu `max_revisions` gezielte Nachbesserungen.
      Eine neue Fassung ersetzt die bisherige nur, wenn sie nicht schlechter ist – die Qualität sinkt nie.
    - `render_fix(md)` → `(md, note)` (optional, z. B. Mermaid-/Formel-Reparatur der App) wird nur übernommen,
      wenn das Qualitäts-Gate danach nicht schlechter ausfällt.
    - Ergebnis enthält Themen-Pflichtliste + Meta-Kommentar (Format/Typ/Scope) für den Wiederverwendungs-Cache.
      `accepted=False` ⇒ NICHT speichern (der 1-Klick-Download nutzt dann weiter die Gliederung).
    """
    if kind not in ("video", "podcast"):
        raise ValueError(f"Ungültiger NotebookLM-Medientyp: {kind!r}")
    if not callable(ai_call):
        raise ValueError("ai_call muss aufrufbar sein (KI-Kaskade der App).")
    spec = media_spec or {}
    say = log if callable(log) else (lambda *_a, **_k: None)
    strict = bool(spec.get("subtasks"))

    def _source_prompt(file_names, use_at_refs):
        return build_notebooklm_source_prompt(
            grp, item, list(file_names or []), use_at_refs, spec, kind, study=study, print_rules=print_rules
        )

    def _gate(raw_text, md):
        rep = validate_notebooklm_script(md, kind, spec, strict_subtasks=strict)
        if _looks_truncated(raw_text, md):
            rep = dict(rep or {})
            rep["issues"] = list(rep.get("issues") or []) + [NOTEBOOKLM_TRUNCATION_ISSUE]
            rep["ok"] = False
            rep["score"] = max(0, int(_script_rank(rep)[1]) - 20)
            rep["truncated"] = True
        return rep

    raw, provider = ai_call(_source_prompt)
    best_md = clean_notebooklm_markdown(raw, kind)
    best_rep = _gate(raw, best_md)
    revisions = 0
    for _ in range(max(0, _safe_int(max_revisions, 0))):
        if best_rep.get("ok") and _script_rank(best_rep)[1] >= NOTEBOOKLM_REVISION_MIN_SCORE:
            break
        say(
            f"   🔁 Qualitäts-Nachbesserung (Score {_script_rank(best_rep)[1]:.0f}): "
            + "; ".join(list(best_rep.get("issues") or [])[:3] or ["Tiefe & Abbildungen vertiefen"])
        )
        revision_prompt = build_notebooklm_revision_prompt(best_md, best_rep, kind, spec)
        try:
            raw2, provider2 = ai_call(lambda _names, _at_refs, _p=revision_prompt: _p)
        except Exception as e:  # Nachbesserung ist optional – der bisherige Entwurf bleibt erhalten
            say(f"   ⚠ Nachbesserung fehlgeschlagen ({e}) – behalte bisherige Fassung.")
            break
        revisions += 1
        md2 = clean_notebooklm_markdown(raw2, kind)
        rep2 = _gate(raw2, md2)
        if _script_rank(rep2) >= _script_rank(best_rep):
            best_md, best_rep, provider = md2, rep2, provider2 or provider

    fix_note = ""
    if best_rep.get("ok") and callable(render_fix):
        try:
            fixed_raw, note = render_fix(best_md)
            if isinstance(fixed_raw, str) and fixed_raw.strip():
                fixed = clean_notebooklm_markdown(fixed_raw, kind)
                rep_f = _gate(fixed_raw, fixed)
                if _script_rank(rep_f) >= _script_rank(best_rep):
                    best_md, best_rep, fix_note = fixed, rep_f, str(note or "")
        except Exception as e:  # Render-Reparatur ist optional – nie ein gültiges Skript verlieren
            say(f"   ⚠ Render-Prüfung übersprungen ({e}).")

    scope_hash = str(scope_hash or notebooklm_script_scope_hash(grp, item, spec, study))
    body_clean = NOTEBOOKLM_META_RE.sub("", attach_topic_checklist(best_md, spec, kind)).rstrip()
    final_md = body_clean + notebooklm_meta_comment(kind, scope_hash)
    return {
        "md": final_md,
        "report": best_rep,
        "accepted": bool(best_rep.get("ok")),
        "provider": provider,
        "revisions": revisions,
        "fix_note": fix_note,
        "scope_hash": scope_hash,
        "studio_prompt": build_studio_custom_prompt(grp, item, spec, kind),
    }


def load_cached_notebooklm_script(output_dir, item_name, kind, scope_hash):
    """Liefert ein bereits erzeugtes Quellskript, wenn Format-Version, Typ & Stoff-Scope passen (sonst None)."""
    if not output_dir:
        return None
    paths = notebooklm_file_paths(output_dir, item_name, kind)
    try:
        with open(paths["md"], "r", encoding="utf-8") as f:
            md = f.read()
    except (OSError, UnicodeDecodeError):
        return None
    return md if cached_notebooklm_matches(md, kind, scope_hash) else None


def save_notebooklm_script_files(output_dir, item_name, kind, md_text, studio_prompt=""):
    """
    Speichert Quellskript (.md) & Studio-Prompt (.txt) genau dort, wo der 1-Klick-Download sie abholt
    (`notebooklm_file_paths`). Eine veraltete .pdf-Fassung wird entfernt, damit nie ein altes Skript neben
    dem neuen in NotebookLM landet – die App rendert die passende PDF direkt danach neu.
    """
    if kind not in ("video", "podcast"):
        raise ValueError(f"Ungültiger NotebookLM-Medientyp: {kind!r}")
    os.makedirs(output_dir, exist_ok=True)
    paths = notebooklm_file_paths(output_dir, item_name, kind)
    with open(paths["md"], "w", encoding="utf-8") as f:
        f.write(str(md_text or ""))
    if studio_prompt and str(studio_prompt).strip():
        with open(paths["prompt"], "w", encoding="utf-8") as f:
            f.write(str(studio_prompt).strip() + "\n")
    if os.path.isfile(paths["pdf"]):
        try:
            os.remove(paths["pdf"])
        except OSError:
            pass
    return paths


# --------------------------------------------------------------------------
# Dateipfade & 1-Klick-Download-/Upload-Paket für NotebookLM
# --------------------------------------------------------------------------
def notebooklm_file_paths(output_dir, item_name, kind):
    """Erzeugt die konsistenten Zieldateipfade (.pdf, .md, Studio-Prompt .txt) in `group_output_dir`."""
    base = os.path.splitext(str(item_name or "Uebung"))[0]
    tag = "Lernvideo" if kind == "video" else "Podcast"
    stem = safe_filename(f"{base} - NotebookLM {tag}-Quelle")
    return {
        "pdf": os.path.join(output_dir, stem + ".pdf"),
        "md": os.path.join(output_dir, stem + ".md"),
        "prompt": os.path.join(output_dir, safe_filename(f"{base} - NotebookLM {tag}-Prompt") + ".txt"),
    }


NOTEBOOKLM_PDF_STALE_TOLERANCE_S = 2.0  # FAT/exFAT-Zeitstempel sind nur auf 2 s genau


def notebooklm_pdf_is_current(paths):
    """
    True, wenn die PDF-Fassung eines Quellskripts existiert, nicht leer und nicht älter als das Skript (.md) ist.
    Schützt nach abgebrochenen Läufen bzw. gesperrten Alt-PDFs (Viewer offen → nicht löschbar/überschreibbar)
    davor, dass eine veraltete PDF neben dem neuen Skript ins NotebookLM-Paket gerät.
    """
    paths = paths or {}
    pdf, md = paths.get("pdf"), paths.get("md")
    if not _is_nonempty_file(pdf):
        return False
    if not _is_nonempty_file(md):
        return True
    try:
        return os.path.getmtime(pdf) + NOTEBOOKLM_PDF_STALE_TOLERANCE_S >= os.path.getmtime(md)
    except OSError:
        return False


def _trip_date_slug(trip):
    raw = str((trip or {}).get("date") or datetime.date.today().strftime("%d.%m.%Y"))
    return safe_filename(raw)


def notebooklm_bundle_dir(output_root, trip):
    """Arbeits-Upload-Ordner innerhalb von `OUTPUT_ROOT`."""
    return os.path.join(output_root, f"NotebookLM ({_trip_date_slug(trip)})")


def default_downloads_dir(trip):
    """Zielordner für den 1-Klick-Schnell-Download im Windows-Downloads-Verzeichnis."""
    dl_root = os.path.join(os.path.expanduser("~"), "Downloads")
    return os.path.join(dl_root, f"EntspanntReisen_NotebookLM_{_trip_date_slug(trip)}")


def validate_notebooklm_upload_files(file_paths):
    """
    Prüft eine Liste von Dateien vor dem Upload in Google NotebookLM:
    - Datei existiert & ist nicht leer (> 0 Bytes),
    - Dateiformat von NotebookLM unterstützt (`.pdf`, `.md`, `.txt` – keine `.zip`-Archive),
    - Einzelgröße <= 200 MB (`NOTEBOOKLM_MAX_SOURCE_BYTES`),
    - Gesamtanzahl <= 50 Quellen pro Notebook (`NOTEBOOKLM_MAX_SOURCES_PER_NOTEBOOK`).
    """
    ready_files = []
    issues = []
    warnings = []
    total_bytes = 0

    for raw_p in (file_paths or []):
        fp = str(raw_p or "").strip()
        if not fp:
            continue
        base = os.path.basename(fp)
        ext = os.path.splitext(fp)[1].lower()
        if not os.path.isfile(fp):
            issues.append(f"Datei fehlt: {base}")
            continue
        if ext == ".zip":
            issues.append(f"ZIP-Archiv '{base}' kann nicht direkt in NotebookLM hochgeladen werden – bitte die entpackten Einzeldateien hochladen.")
            continue
        if ext not in NOTEBOOKLM_ALLOWED_UPLOAD_EXTS:
            issues.append(f"Nicht unterstütztes NotebookLM-Quellformat ({ext or 'ohne Endung'}): {base}")
            continue
        size = os.path.getsize(fp)
        if size <= 0:
            issues.append(f"Leere Datei (0 Bytes): {base}")
            continue
        if size > NOTEBOOKLM_MAX_SOURCE_BYTES:
            issues.append(f"Datei überschreitet 200-MB-NotebookLM-Limit ({size // (1024 * 1024)} MB): {base}")
            continue
        if base.upper().startswith("00_ANLEITUNG"):
            warnings.append(f"Hinweis: '{base}' ist die Bedienungsanleitung und keine Fachquelle für NotebookLM.")
        ready_files.append(fp)
        total_bytes += size

    if len(ready_files) > NOTEBOOKLM_MAX_SOURCES_PER_NOTEBOOK:
        issues.append(
            f"Zu viele Quellen für ein einzelnes NotebookLM-Notebook: {len(ready_files)} "
            f"(Limit: {NOTEBOOKLM_MAX_SOURCES_PER_NOTEBOOK})."
        )
    if not ready_files and not issues:
        warnings.append("Keine Upload-Quelldateien vorhanden.")

    return {
        "ok": len(issues) == 0 and len(ready_files) > 0,
        "ready_files": ready_files,
        "source_count": len(ready_files),
        "total_bytes": total_bytes,
        "issues": issues,
        "warnings": warnings,
    }


def _order_upload_files_for_kind(file_paths, kind):
    """Sortiert Upload-Dateien in die optimale Drag-&-Drop-Reihenfolge für Google NotebookLM."""
    def _rank(fp):
        name = os.path.basename(fp).lower()
        if kind == "video":
            if name.endswith("_quellpaket.pdf"):
                return 0
            if name.endswith("_abbildungs-regie.md"):
                return 1
            if name.endswith("_skript.md") or name.endswith("_gliederung.md"):
                return 2
            if name.endswith("_lernblatt.pdf"):
                return 3
            if name.endswith("_originalblatt.pdf"):
                return 4
            return 5
        # podcast: Textskript zuerst, danach Quell-PDF & Zusatzblätter
        if name.endswith("_skript.md") or name.endswith("_gliederung.md"):
            return 0
        if name.endswith("_quellpaket.pdf"):
            return 1
        if name.endswith("_lernblatt.pdf"):
            return 2
        if name.endswith("_originalblatt.pdf"):
            return 3
        return 4

    return sorted(list(file_paths or []), key=lambda p: (_rank(p), os.path.basename(p)))


def select_upload_plan_item(upload_plan, group_id=None, kind=None):
    """Wählt gezielt einen Eintrag aus `upload_plan` (z. B. nach Modul-/Format-Auswahl im App-Dropdown)."""
    items = list(upload_plan or [])
    if not items:
        return None
    for it in items:
        if group_id and it.get("group_id") != group_id:
            continue
        if kind and it.get("kind") != kind:
            continue
        return it
    return items[0]


_BUNDLE_FILE_RE = re.compile(
    r"^(?:\d{2,}_(?:VIDEO|PODCAST)_.+_(?:Quellpaket\.pdf|Skript\.md|Gliederung\.md|Abbildungs-Regie\.md"
    r"|Lernblatt\.pdf|Originalblatt\.pdf)|00_UPLOAD_MANIFEST\.json|NotebookLM_Upload_Paket_.+\.zip)$"
)


def _remove_stale_bundle_files(target_dir, keep_paths):
    """
    Entfernt veraltete Paket-Dateien früherer Exporte im selben Ordner (z. B. '02_PODCAST_…' eines inzwischen
    erledigten Moduls oder eine alte '_Gliederung.md' neben dem neuen '_Skript.md'). Gelöscht wird ausschließlich
    das exakte App-Namensschema, nie fremde Dateien und nie Dateien des aktuellen Exports.
    """
    keep = {os.path.normcase(os.path.abspath(p)) for p in (keep_paths or []) if p}
    removed = []
    try:
        names = sorted(os.listdir(target_dir))
    except OSError:
        return removed
    for name in names:
        fp = os.path.join(target_dir, name)
        if not _BUNDLE_FILE_RE.match(name) or os.path.normcase(os.path.abspath(fp)) in keep or not os.path.isfile(fp):
            continue
        try:
            os.remove(fp)
            removed.append(fp)
        except OSError:
            pass  # z. B. gerade geöffnet – der Export selbst darf daran nie scheitern
    return removed


def export_notebooklm_bundle(trip, entries, target_dir=None, create_zip=True, open_folder=False, write_manifest=False):
    """
    Schnürt ein sofort upload-fertiges NotebookLM-Paket in `target_dir` (Standard: `~/Downloads/...`):
    - Nummerierte Quell-PDFs (visuelle Diagramme/Folien) & .md-Skripte
    - Für Lernvideos zusätzlich `*_Abbildungs-Regie.md`
    - Optional das Original-Aufgabenblatt & Lernblatt als Zweitquellen
    - `00_ANLEITUNG_UND_STUDIO_PROMPTS.md` mit exaktem Upload-Plan (Wofür/Wann/Themen/Upload-Reihenfolge) & Studio-Prompts
    - Strukturierter `upload_plan` + `upload_validation` für direkten Drag-&-Drop-Upload in notebooklm.google.com
    - Optional `00_UPLOAD_MANIFEST.json` (`write_manifest=True`) und `.zip`-Archiv (`create_zip=True`)

    `open_folder` ist standardmäßig `False` (garantiert unsichtbare/headless Ausführung in Tests).
    """
    if not target_dir:
        target_dir = default_downloads_dir(trip)
    os.makedirs(target_dir, exist_ok=True)
    integ = get_notebooklm_integration_info()
    copied_files = []
    copy_errors = []  # Dateien, die nicht geschrieben werden konnten (gesperrt/keine Rechte)
    guide_lines = [
        f"# 🎧🎬 Entspannt Reisen – NotebookLM Upload-Paket ({_trip_date_slug(trip)})",
        "",
        f"**NotebookLM öffnen:** {NOTEBOOKLM_URL}",
        "",
        f"> **ℹ️ Hinweis zur kostenlosen Anbindung:** {integ['reason']}",
        "",
        "## Kurzanleitung (in 30 Sekunden startklar)",
        "1. Öffne **https://notebooklm.google.com/** und erstelle pro Fach/Episode ein Notebook (oder öffne dein Fach-Notebook).",
        "2. Lade die unten genannten nummerierten Dateien per Drag & Drop hoch (NIEMALS das `.zip`-Archiv oder `00_ANLEITUNG...`) – bei **Lernvideos** zwingend zuerst die **`*_Quellpaket.pdf`** "
        "(enthält gerenderte Diagramme, Formeln & Trace-Tabellen für bessere NotebookLM-Folien), optional zusätzlich `*_Skript.md` & `*_Originalblatt.pdf`.",
        "3. Klicke im Studio-Panel auf **Video Overview** bzw. **Audio Overview** → **Anpassen (Customize)** und füge den zugehörigen "
        "**Studio-Prompt** unten per Strg+V ein.",
        "4. **Für bessere Lernvideos:** Lade zusätzlich die **`*_Abbildungs-Regie.md`** hoch – sie enthält pro Video-Folie eine "
        "vollständige Abbildungs-Anweisung (Folientitel, Layout, Beschriftungen, Beispielwerte, Fokus) plus Schritt-für-Schritt-"
        "Bild-Erklärung, Alltags-Analogie & Klausur-Falle, damit NotebookLM lernwirksame statt generischer Folien erzeugt.",
        "5. **Noch kein KI-Quellskript generiert?** Dann liegt eine `*_Gliederung.md` (Kapitel/Akte, Zeiten, Pflicht-Abbildungen) bei – "
        "zusammen mit `*_Originalblatt.pdf` bzw. `*_Lernblatt.pdf` hochladen, damit NotebookLM Inhalt UND Dramaturgie erhält.",
        "",
    ]
    figure_guides = []
    upload_plan = []

    for idx, entry in enumerate(entries or [], start=1):
        kind = entry.get("kind", "video")
        spec = entry.get("spec") or {}
        kind_tag = "VIDEO" if kind == "video" else "PODCAST"
        mod_slug = safe_filename(spec.get("module_short") or spec.get("module") or "Modul")
        item_slug = safe_filename(spec.get("item_short") or spec.get("item_name") or "Blatt")
        prefix = f"{idx:02d}_{kind_tag}_{mod_slug}_{item_slug}"

        entry_upload_paths = []
        pdf_src = entry.get("pdf_path")
        dst_pdf = os.path.join(target_dir, f"{prefix}_Quellpaket.pdf")
        if _safe_copy_file(pdf_src, dst_pdf, copy_errors):
            copied_files.append(dst_pdf)
            entry_upload_paths.append(dst_pdf)

        md_src = entry.get("md_path")
        dst_md = os.path.join(target_dir, f"{prefix}_Skript.md")
        has_script = _safe_copy_file(md_src, dst_md, copy_errors)
        if has_script:
            copied_files.append(dst_md)
            entry_upload_paths.append(dst_md)

        # Fallback ohne KI-Skript: deterministische Kapitel-/Akt-Gliederung als Regie-Gerüst beilegen
        outline_md = entry.get("outline_md")
        if not has_script and outline_md:
            dst_outline = os.path.join(target_dir, f"{prefix}_Gliederung.md")
            with open(dst_outline, "w", encoding="utf-8") as of:
                of.write(str(outline_md))
            copied_files.append(dst_outline)
            entry_upload_paths.append(dst_outline)

        # Lernvideos: eigene Zusatzquelle mit Abbildungs-Anweisungen & Schritt-für-Schritt-Bild-Erklärungen
        if kind == "video" and entry.get("include_figure_guide", True):
            fig_md = entry.get("figure_guide_md") or build_notebooklm_figure_guide(
                {"id": spec.get("group_id", ""), "module": spec.get("module", "")},
                {"name": spec.get("item_name", "")},
                spec,
            )
            dst_fig = os.path.join(target_dir, f"{prefix}_Abbildungs-Regie.md")
            with open(dst_fig, "w", encoding="utf-8") as ff:
                ff.write(fig_md)
            copied_files.append(dst_fig)
            figure_guides.append(dst_fig)
            entry_upload_paths.append(dst_fig)

        study_src = entry.get("study_pdf")
        dst_study = os.path.join(target_dir, f"{prefix}_Lernblatt.pdf")
        if _safe_copy_file(study_src, dst_study, copy_errors):
            copied_files.append(dst_study)
            entry_upload_paths.append(dst_study)

        orig_src = entry.get("orig_sheet_pdf")
        dst_orig = os.path.join(target_dir, f"{prefix}_Originalblatt.pdf")
        if _safe_copy_file(orig_src, dst_orig, copy_errors):
            copied_files.append(dst_orig)
            entry_upload_paths.append(dst_orig)

        ordered_upload_paths = _order_upload_files_for_kind(entry_upload_paths, kind)
        upload_names = [os.path.basename(p) for p in ordered_upload_paths]
        entry_val = validate_notebooklm_upload_files(ordered_upload_paths)

        studio_prompt = entry.get("studio_prompt") or ""
        if not studio_prompt and entry.get("prompt_path") and os.path.isfile(entry["prompt_path"]):
            try:
                with open(entry["prompt_path"], "r", encoding="utf-8") as pf:
                    studio_prompt = pf.read().strip()
            except OSError:
                studio_prompt = ""

        when_txt = spec.get("video_when" if kind == "video" else "podcast_when") or spec.get("when_label") or ""
        when_exact = spec.get("video_when_exact" if kind == "video" else "podcast_when_exact") or ""
        purpose_txt = (
            spec.get("video_purpose" if kind == "video" else "podcast_purpose")
            or spec.get("why_reason")
            or ""
        )
        mins = _safe_int(
            spec.get("video_minutes" if kind == "video" else "podcast_minutes") or spec.get("target_minutes"),
            30,
        )
        icon_k = "🎬 Lernvideo" if kind == "video" else "🎧 Deep-Dive-Podcast"
        studio_target = "Video Overview → Anpassen (Customize)" if kind == "video" else "Audio Overview → Anpassen (Customize)"
        mod_short = spec.get("module_short") or spec.get("module") or mod_slug
        itm_short = spec.get("item_short") or spec.get("item_name") or item_slug
        notebook_title = f"Uni Mannheim · {mod_short} ({itm_short})"
        excl_all = spec.get("excluded_topics") or (list(spec.get("excluded_lectures") or []) + list(spec.get("excluded_sheets") or []))
        excl_line = f"- **Bewusst ausgeschlossen (bereits erledigt):** {'; '.join(excl_all)}" if excl_all else ""

        upload_plan.append(
            {
                "index": idx,
                "kind": kind,
                "group_id": str(spec.get("group_id") or ""),
                "module": spec.get("module") or mod_short,
                "item_name": spec.get("item_name") or itm_short,
                "notebook_title": notebook_title,
                "studio_action": studio_target,
                "studio_url": NOTEBOOKLM_URL,
                "purpose": purpose_txt,
                "when_label": when_txt,
                "when_exact": when_exact,
                "target_minutes": mins,
                "upload_files": ordered_upload_paths,
                "upload_filenames": upload_names,
                "upload_validation": entry_val,
                "studio_prompt": studio_prompt,
            }
        )

        entry_lines = [
            "---",
            f"## {idx}. {icon_k}: {spec.get('module', mod_slug)} – {spec.get('item_name', item_slug)}",
            f"- **Empfohlener Notebook-Name:** {notebook_title}",
            f"- **NotebookLM Studio-Funktion:** {studio_target}",
            f"- **Wofür genau:** {purpose_txt}",
            f"- **Wann einsetzen:** {when_txt}",
        ]
        if when_exact:
            entry_lines.append(f"- **Uhrzeit-Fenster:** {when_exact}")
        entry_lines.extend([
            f"- **Warum empfohlen:** {spec.get('why_reason', '')}",
            f"- **Zieldauer:** ca. {mins} Min. (Long-Form ausdrücklich erwünscht)",
            f"- **Dateien für Upload (Drag & Drop Reihenfolge):** {', '.join(upload_names) if upload_names else '(noch nicht generiert)'}",
            f"- **Enthaltene Themen:** {'; '.join(spec.get('topics') or [])}",
        ])
        if excl_line:
            entry_lines.append(excl_line)
        if kind == "video":
            fig_briefs = build_notebooklm_figure_briefs({"id": spec.get("group_id", "")}, spec)
            if fig_briefs:
                brief_preview = " · ".join(f"{b['slide_title']} ({b['visual_type'].split('(')[0].strip()})" for b in fig_briefs[:4])
                entry_lines.append(f"- **Geplante Video-Folien & Abbildungs-Regie:** {brief_preview}")
        entry_lines.extend([
            "",
            "### 📋 Copy-Paste Studio-Prompt (für NotebookLM → „Anpassen“)",
            "```text",
            studio_prompt or "(Studio-Prompt nicht verfügbar)",
            "```",
            "",
        ])
        guide_lines.extend(entry_lines)

    if copy_errors:
        guide_lines.extend(
            [
                "---",
                "## ⚠️ Nicht aktualisierte Dateien",
                "Diese Dateien konnten nicht geschrieben werden (z. B. gerade in einem PDF-Viewer geöffnet) und fehlen "
                "deshalb im Upload-Plan – Datei schließen und das Paket erneut herunterladen:",
            ]
            + [f"- {err}" for err in copy_errors]
            + [""]
        )
    guide_path = os.path.join(target_dir, "00_ANLEITUNG_UND_STUDIO_PROMPTS.md")
    with open(guide_path, "w", encoding="utf-8") as gf:
        gf.write("\n".join(guide_lines))
    copied_files.insert(0, guide_path)

    all_upload_files = [fp for item_p in upload_plan for fp in item_p["upload_files"]]
    overall_validation = validate_notebooklm_upload_files(all_upload_files)

    manifest_path = None
    if write_manifest:
        manifest_path = os.path.join(target_dir, "00_UPLOAD_MANIFEST.json")
        manifest_payload = {
            "trip_date": _trip_date_slug(trip),
            "studio_url": NOTEBOOKLM_URL,
            "integration_mode": integ["mode"],
            "upload_plan": upload_plan,
            "upload_validation": overall_validation,
        }
        with open(manifest_path, "w", encoding="utf-8") as mf:
            json.dump(manifest_payload, mf, ensure_ascii=False, indent=2)

    # Wiederholter Export in denselben Ordner: veraltete nummerierte Dateien früherer Pläne entfernen,
    # damit nie ein altes Skript/eine alte Gliederung versehentlich mit in NotebookLM hochgeladen wird.
    removed_stale = _remove_stale_bundle_files(target_dir, copied_files + ([manifest_path] if manifest_path else []))

    zip_path = None
    if create_zip and copied_files:
        # Atomar über `.part`: ein abgebrochener Lauf hinterlässt nie ein defektes ZIP, und ein gesperrtes ZIP
        # (Viewer/Sync) bricht den Export der Einzeldateien nicht ab – der Fehler landet in `copy_errors`.
        final_zip = os.path.join(target_dir, f"NotebookLM_Upload_Paket_{_trip_date_slug(trip)}.zip")
        tmp_zip = final_zip + ".part"
        try:
            with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for fp in copied_files:
                    if os.path.isfile(fp):
                        zf.write(fp, arcname=os.path.basename(fp))
            os.replace(tmp_zip, final_zip)
            zip_path = final_zip
        except OSError as e:
            copy_errors.append(f"{os.path.basename(final_zip)}: {getattr(e, 'strerror', None) or e}")
            try:
                os.remove(tmp_zip)
            except OSError:
                pass

    if open_folder and os.name == "nt":
        os.startfile(target_dir)

    return {
        "target_dir": target_dir,
        "files": copied_files,
        "guide_path": guide_path,
        "zip_path": zip_path,
        "manifest_path": manifest_path,
        "integration_mode": integ["mode"],
        "figure_guides": figure_guides,
        "upload_plan": upload_plan,
        "upload_validation": overall_validation,
        "removed_stale_files": removed_stale,
        "copy_errors": copy_errors,
    }


# --------------------------------------------------------------------------
# Abbildungs-Regie & Bild-Erklärungen als eigene NotebookLM-Quelle (Lernvideos)
# --------------------------------------------------------------------------
FIGURE_GUIDE_FOOTER = "*Entspannt Reisen · NotebookLM-Abbildungs-Regie vollständig abgeschlossen.*"

FIGURE_GLOBAL_RULES = (
    "**Eine Kernaussage pro Folie:** Der Folientitel formuliert das Lernziel als Aussage, nicht nur als Stichwort.",
    "**Progressiver Aufbau:** Erst Ausgangslage, dann der markierte Übergang, zuletzt das Ergebnis – nie alles gleichzeitig einblenden.",
    "**Durchgängiger Farbcode:** Blau = gegeben/Ausgangszustand, Orange = aktueller Schritt, Grün = Ergebnis/korrekt, Rot = Klausurfalle/Fehler.",
    "**Beschriftungen & Beispielwerte bleiben sichtbar,** während gesprochen wird – keine leeren Symbole ohne konkrete Zahlen.",
    "**Höchstens ca. 7 Elemente pro Abbildung;** größere Diagramme in nummerierte Teilschritte zerlegen.",
    "**Keine dekorativen Stockbilder:** Jede Grafik beantwortet eine konkrete Frage aus Vorlesung oder Aufgabe.",
    "**Aktives Lernen:** Jede Folie endet mit einem Merksatz oder einer kurzen Mitdenk-Frage.",
)

# Didaktische Bild-Erklärungen je Visualisierungstyp (Reihenfolge = Match-Priorität, Schlüssel normalisiert)
_FIGURE_EXPLANATION_PLAYBOOK = (
    {
        "key": "induktion",
        "match": ("induktion",),
        "labels": "Drei Kästen „Induktionsanfang (IA)“, „Induktionsvoraussetzung (IV)“, „Induktionsschritt (IS)“, Pfeil „IV hier einsetzen“, Laufindex n bzw. n+1 an jedem Kasten",
        "examples": "Basisfall konkret eingesetzt (z. B. n = 1 mit ausgerechneter linker und rechter Seite) und der Schritt n → n+1 mit jeder Umformung ausgeschrieben",
        "steps": (
            "Starte oben beim Induktionsanfang: Setze den kleinsten Wert konkret ein und rechne beide Seiten sichtbar aus.",
            "Markiere die Induktionsvoraussetzung als „geliehene Wahrheit“ für ein festes, aber beliebiges n.",
            "Färbe im Induktionsschritt genau die Umformung orange, in der die IV eingesetzt wird, und begründe jede Zeile.",
            "Schließe mit dem Fazit-Pfeil: IA + IS ⇒ die Aussage gilt für alle n ab dem Startwert.",
        ),
        "analogy": "Dominosteine: Der erste Stein fällt (IA), und jeder fallende Stein stößt garantiert den nächsten um (IS) – also fallen alle.",
        "exam_trap": "Die IV wird im Schritt gar nicht benutzt oder der Schritt nur für ein konkretes n gezeigt – dann ist der Beweis ungültig.",
    },
    {
        "key": "automat",
        "match": ("zustandsuebergangs", "automat", "wort-lauf"),
        "labels": "Zustände als Kreise (q0, q1, …), Startpfeil an q0, Doppelkreis für Endzustände, jede Kante mit dem gelesenen Zeichen beschriftet; Trace-Tabelle Schritt | Zustand | Zeichen | Folgezustand",
        "examples": "Ein akzeptiertes Beispielwort (z. B. „0110“) Zeichen für Zeichen durchlaufen plus ein Gegenbeispielwort, das verworfen wird",
        "steps": (
            "Zeige zuerst Start- und Endzustände und sage in einem Satz, welche Sprache der Automat erkennen soll.",
            "Laufe das Beispielwort Zeichen für Zeichen ab, hebe die aktive Kante orange hervor und lass die Trace-Tabelle Zeile für Zeile mitwachsen.",
            "Beende den Lauf: Endzustand erreicht ⇒ akzeptiert (grün), sonst verworfen (rot) – und kontrastiere mit dem Gegenbeispielwort.",
        ),
        "analogy": "Ein Drehkreuz bzw. Getränkeautomat: Jede Eingabe (Münze, Taste) schaltet ihn in einen klar definierten nächsten Zustand.",
        "exam_trap": "Fehlende Übergänge (unvollständiger DEA) oder vergessene Endzustände – für jeden Zustand prüfen, ob es zu jedem Zeichen genau eine Kante gibt.",
    },
    {
        "key": "relation",
        "match": ("relation",),
        "labels": "Elemente als beschriftete Knoten, jedes Paar (a, b) als Pfeil, Schleifen für reflexive Paare; Prüftabelle Eigenschaft | erfüllt? | Begründung bzw. Gegenbeispiel",
        "examples": "Eine kleine konkrete Grundmenge (z. B. {1, 2, 3}) mit allen Paaren der Relation ausgeschrieben",
        "steps": (
            "Zeige zuerst die Grundmenge und zeichne jedes Paar der Relation als Pfeil ein.",
            "Prüfe Eigenschaft für Eigenschaft (reflexiv → symmetrisch → antisymmetrisch → transitiv) direkt am Graphen und fülle die Tabelle Zeile für Zeile.",
            "Markiere jedes Gegenbeispiel rot (fehlende Schleife, fehlender Rückpfeil, fehlende Abkürzung a → c).",
        ),
        "analogy": "Ein Freundschafts-Netzwerk: Symmetrisch heißt, jede Freundschaft gilt in beide Richtungen; transitiv heißt, Freunde meiner Freunde sind auch meine Freunde.",
        "exam_trap": "„Antisymmetrisch“ wird mit „nicht symmetrisch“ verwechselt – eine Relation kann beides zugleich oder keins von beiden sein.",
    },
    {
        "key": "logik",
        "match": ("wahrheitstafel", "auswertungsbaum", "logik"),
        "labels": "Spaltenköpfe für jede Variable und jede Teilformel von innen nach außen; im Syntaxbaum Operatoren als innere Knoten, Variablen als Blätter",
        "examples": "Alle 2^n Belegungen vollständig ausgefüllt (2 Variablen = 4 Zeilen, 3 Variablen = 8 Zeilen)",
        "steps": (
            "Zerlege die Formel zuerst im Syntaxbaum in ihre Teilformeln.",
            "Fülle die Wahrheitstafel Spalte für Spalte von den Variablen bis zur Gesamtformel aus.",
            "Hebe die kritischen Belegungen farbig hervor (z. B. die einzige Zeile, in der die Implikation falsch wird).",
        ),
        "analogy": "Ein Schaltpult mit Kippschaltern: Jede Tabellenzeile ist eine Schalterstellung, die Gesamtformel ist die Kontrolllampe.",
        "exam_trap": "Die Implikation A → B ist nur bei A = wahr und B = falsch falsch („aus Falschem folgt Beliebiges“).",
    },
    {
        "key": "beweis",
        "match": ("beweis",),
        "labels": "Kästen für Voraussetzung, Zwischenbehauptungen und Behauptung, jeder Pfeil mit der verwendeten Definition bzw. dem Satz beschriftet; Symboltabelle Notation | Bedeutung | Beispiel",
        "examples": "Jedes Symbol mit einem konkreten Mini-Beispiel übersetzt (z. B. ∀x ∈ ℕ: x ≥ 0 → „jede natürliche Zahl ist nicht negativ“)",
        "steps": (
            "Zeige zuerst, was gegeben ist und was bewiesen werden soll – in Symbolen und in normalem Deutsch.",
            "Gehe die Beweis-Roadmap Pfeil für Pfeil entlang und nenne bei jedem Pfeil die verwendete Definition.",
            "Übersetze am Ende jede Formelzeile zurück in einen verständlichen deutschen Satz.",
        ),
        "analogy": "Eine Wanderroute mit Wegweisern: Jeder Beweisschritt ist ein Wegweiser, der auf einer bekannten Regel steht.",
        "exam_trap": "Das zu Beweisende wird stillschweigend vorausgesetzt (Zirkelschluss) oder die Quantoren werden vertauscht (∀∃ ≠ ∃∀).",
    },
    {
        "key": "rekursion",
        "match": ("rekursion", "call-stack", "suchbaum"),
        "labels": "Jeder Aufruf als Baumknoten mit Parameterwert, Pfeile nach unten für Aufrufe und nach oben für Rückgabewerte; Call-Stack-Tabelle Aufruf | Parameter | Rückgabewert",
        "examples": "Ein kleiner konkreter Eingabewert (z. B. fib(4) oder fakultaet(3)) vollständig bis zu den Basisfällen ausgerollt",
        "steps": (
            "Zeige den ersten Aufruf ganz oben und verzweige Aufruf für Aufruf bis zu den Basisfällen.",
            "Färbe die Basisfälle grün und erkläre, warum die Rekursion dort sicher endet.",
            "Laufe den Baum von unten nach oben zurück und trage jeden Rückgabewert in die Call-Stack-Tabelle ein.",
        ),
        "analogy": "Matroschka-Puppen: Jede Puppe enthält eine kleinere, bis die kleinste (Basisfall) erreicht ist – dann wird alles wieder zusammengesetzt.",
        "exam_trap": "Fehlender oder falscher Basisfall (Endlosrekursion bzw. StackOverflowError) oder Rückgabewerte in falscher Reihenfolge aufgesammelt.",
    },
    {
        "key": "speicher",
        "match": ("speicher", "index-zustand", "variablen-trace"),
        "labels": "Array-/Listenzellen mit Index 0 … n−1, Referenzen als Pfeile mit Variablennamen, Trace-Tabelle mit einer Spalte pro Variable",
        "examples": "Ein kleines konkretes Array (z. B. [5, 2, 9, 1]) mit Vorher-, Zwischen- und Nachher-Zustand",
        "steps": (
            "Zeige den Vorher-Zustand mit allen Indizes und Variablenwerten.",
            "Gehe Schleifendurchlauf für Schleifendurchlauf vor: Welche Zelle bzw. Referenz ändert sich? Genau diese Änderung orange hervorheben.",
            "Vergleiche Nachher- und Vorher-Zustand und lies das Ergebnis direkt aus der Trace-Tabelle ab.",
        ),
        "analogy": "Ein Regal mit nummerierten Fächern: Der Index ist die Fachnummer, eine Referenz ist ein Zettel mit der Fachnummer – nicht der Inhalt selbst.",
        "exam_trap": "Off-by-One am Array-Ende (Index n statt n−1) und das Verwechseln von Referenzkopie und echter Objektkopie.",
    },
    {
        "key": "klassen",
        "match": ("klassen", "komponenten"),
        "labels": "Klassen/Komponenten als beschriftete Kästen mit den wichtigsten Attributen und Methoden, Aufruf-/Datenfluss-Pfeile mit Methodennamen, Vererbung als Pfeil mit Dreiecksspitze",
        "examples": "Ein konkreter Anwendungsfall, der einmal vollständig durch alle Komponenten läuft (z. B. ein Nutzer-Klick bis zur gespeicherten Änderung)",
        "steps": (
            "Zeige zuerst die Gesamtstruktur: Welche Komponenten gibt es und wofür ist jede zuständig?",
            "Verfolge den Beispiel-Anwendungsfall Pfeil für Pfeil durch die Schnittstellen und hebe den aktiven Datenfluss hervor.",
            "Zeige, welche Zustände sich dabei ändern und wo Verantwortlichkeiten bewusst getrennt sind.",
        ),
        "analogy": "Eine Restaurantküche: Kellner (Schnittstelle), Koch (Logik) und Vorratsraum (Daten) arbeiten über klar definierte Übergaben zusammen.",
        "exam_trap": "Vererbung („ist ein“) und Komposition („hat ein“) werden verwechselt oder Interfaces mit konkreten Klassen gleichgesetzt.",
    },
    {
        "key": "system",
        "match": ("architektur", "system-schaubild"),
        "labels": "Systeme und Akteure als beschriftete Kästen, Informations-/Datenfluss-Pfeile mit ihrem Inhalt; Vergleichstabelle mit Kriterien als Zeilen und Alternativen als Spalten",
        "examples": "Ein konkretes Unternehmensbeispiel (z. B. eine Online-Bestellung über Shop, ERP, CRM und Lager)",
        "steps": (
            "Zeige zuerst die beteiligten Systeme und Akteure mit ihrer Aufgabe in je einem Satz.",
            "Verfolge das Unternehmensbeispiel Pfeil für Pfeil durch das Schaubild.",
            "Fülle die Vergleichstabelle Kriterium für Kriterium und markiere die begründete Entscheidung grün.",
        ),
        "analogy": "Ein Flughafen: Check-in, Gepäckband und Gate sind eigenständige Systeme, die über klar definierte Übergaben (Bordkarte, Gepäckschein) zusammenarbeiten.",
        "exam_trap": "Informationssystem, Anwendungssystem und IT-Infrastruktur werden vermischt – immer zuerst Begriff und Betrachtungsebene klären.",
    },
    {
        "key": "algorithmus",
        "match": ("algorithmus", "durchlauf-trace", "ablaufdiagramm"),
        "labels": "Start/Ende als abgerundete Kästen, Anweisungen als Rechtecke, Bedingungen als Rauten mit beschrifteten Ja/Nein-Kanten; Trace-Tabelle Schritt | Variablen | Bedingung | Aktion",
        "examples": "Eine kleine konkrete Eingabe, die jede Verzweigung mindestens einmal durchläuft",
        "steps": (
            "Zeige den Ablauf von Start bis Ende und benenne die Schleifen- bzw. Abbruchbedingung.",
            "Führe die Beispieleingabe Schritt für Schritt durch; der aktuelle Knoten wird orange markiert, die Trace-Tabelle wächst mit.",
            "Zeige am Ende Ergebnis und Laufzeit-Intuition: Wie oft läuft die Schleife bei Eingabegröße n?",
        ),
        "analogy": "Ein Kochrezept mit Prüfschritt: „Ist der Teig zu fest? Dann Milch dazu und erneut prüfen“ – genau so arbeitet eine Schleife.",
        "exam_trap": "Abbruchbedingung um eins verschoben (< statt <=) oder die Schleifenvariable wird nicht aktualisiert (Endlosschleife).",
    },
    {
        "key": "prozess",
        "match": ("bpmn", "epk", "prozess"),
        "labels": "Start-/End-Ereignisse, Aktivitäten bzw. Funktionen, Gateways (XOR/AND/OR) mit beschrifteten Bedingungen, Swimlanes für die beteiligten Rollen",
        "examples": "Ein konkreter Geschäftsfall (z. B. eine eingehende Kundenbestellung) mit einem Pfad durch jede Verzweigung",
        "steps": (
            "Zeige zuerst Start-Ereignis, Rollen bzw. Swimlanes und das gewünschte End-Ereignis.",
            "Verfolge den Geschäftsfall Aktivität für Aktivität und erkläre an jedem Gateway, welche Bedingung welchen Pfad wählt.",
            "Hebe AND-Splits (parallel) und XOR-Splits (entweder-oder) unterschiedlich farbig hervor und prüfe, ob jeder Split korrekt zusammengeführt wird.",
        ),
        "analogy": "Ein Staffellauf: Jede Rolle läuft ihre Etappe, und der Staffelstab (Ereignis bzw. Information) muss sauber übergeben werden.",
        "exam_trap": "In EPKs wechseln Ereignis und Funktion nicht sauber ab, oder nach einem Ereignis folgt ein XOR-/OR-Split – Ereignisse können nicht entscheiden.",
    },
    {
        "key": "erm",
        "match": ("er-modell", "entitaet"),
        "labels": "Entitätstypen als Rechtecke, Beziehungstypen als Rauten, Attribute mit unterstrichenem Primärschlüssel, Kardinalitäten (1:n, m:n) an jeder Kante",
        "examples": "Ein konkretes Mini-Szenario (z. B. Kunde – bestellt – Artikel) inklusive der daraus entstehenden Tabellen",
        "steps": (
            "Zeige zuerst die Entitätstypen und ihre Primärschlüssel.",
            "Füge die Beziehungen hinzu und lies jede Kardinalität in beide Richtungen als ganzen Satz vor.",
            "Überführe das Modell Schritt für Schritt in Tabellen: Fremdschlüssel bei 1:n, eigene Beziehungstabelle bei m:n.",
        ),
        "analogy": "Ein Bibliothekskatalog: Leser und Bücher sind Entitäten, die Ausleihe ist die Beziehung – mit dem Rückgabedatum als Attribut.",
        "exam_trap": "Kardinalitäten werden falsch herum gelesen oder bei m:n wird die zusätzliche Beziehungstabelle vergessen.",
    },
    {
        "key": "rechnung",
        "match": ("kurven", "rechen", "preis-absatz", "elastizit"),
        "labels": "Beide Achsen mit Größe und Einheit (z. B. Menge x, Preis p in €), jede Kurve mit ihrer Formel beschriftet, Optimum als markierter Punkt; Wertetabelle x | p(x) | E(x) | K(x) | G(x)",
        "examples": "Konkrete Zahlenwerte für mindestens drei Mengen inklusive des berechneten Optimums",
        "steps": (
            "Zeige zuerst die Ausgangsfunktionen und Achsen und erkläre in einem Satz, was jede Kurve ökonomisch bedeutet.",
            "Rechne die Herleitung Zeile für Zeile vor (ableiten, gleich null setzen, auflösen) und trage die Werte in die Tabelle ein.",
            "Markiere das Optimum in der Grafik und interpretiere es: Was bedeuten dieser Preis und diese Menge für das Unternehmen?",
        ),
        "analogy": "Ein Eisstand im Sommer: Bei zu hohem Preis kauft kaum jemand, bei zu niedrigem lohnt sich der Verkauf nicht – das Optimum liegt dazwischen.",
        "exam_trap": "Umsatz- und Gewinnmaximum werden verwechselt oder die Elastizität ohne Vorzeichen bzw. ohne Interpretation angegeben.",
    },
    {
        "key": "matrix",
        "match": ("portfolio", "bcg", "matrix"),
        "labels": "Beide Achsen beschriftet (z. B. Marktwachstum und relativer Marktanteil), vier benannte Quadranten, Produkte als Kreise (Kreisgröße = Umsatz)",
        "examples": "Drei bis vier konkrete Produkte eines bekannten Unternehmens mit eingeordneten Werten",
        "steps": (
            "Zeige zuerst die Achsen und benenne die vier Quadranten.",
            "Ordne die Beispielprodukte nacheinander ein und begründe jede Position mit ihren Werten.",
            "Leite je Quadrant die Normstrategie ab (investieren, halten, ernten, eliminieren) und zeige die typische Wanderung der Produkte.",
        ),
        "analogy": "Ein Obstgarten: Junge Bäume brauchen Pflege (Question Marks), tragende Bäume werden abgeerntet (Cash Cows), kranke Bäume werden gefällt (Poor Dogs).",
        "exam_trap": "Relativer und absoluter Marktanteil werden verwechselt oder Normstrategien ohne Bezug zum konkreten Fall angewendet.",
    },
    {
        "key": "wirkungskette",
        "match": ("wirkungskette", "fallbeispiel"),
        "labels": "Kette Ursache → Maßnahme → Wirkung → Kennzahl mit beschrifteten Pfeilen; Vergleichstabelle mit Kennzahlen pro Fallbeispiel",
        "examples": "Ein reales Fallbeispiel mit konkreten Kennzahlen (z. B. Marktanteil vorher und nachher)",
        "steps": (
            "Zeige zuerst das Ausgangsproblem bzw. das Ziel des Unternehmens.",
            "Gehe die Wirkungskette Glied für Glied durch und begründe jeden Pfeil.",
            "Vergleiche die Fallbeispiele in der Tabelle und leite daraus eine allgemeine Regel ab.",
        ),
        "analogy": "Ein Dominoeffekt im Supermarkt: Eine Preisaktion verändert Laufwege, Warenkörbe und am Ende den Monatsumsatz.",
        "exam_trap": "Korrelation wird als Kausalität verkauft – für jeden Pfeil der Kette eine Begründung nennen.",
    },
    {
        "key": "spick",
        "match": ("spick", "klausur"),
        "labels": "Tabelle Konzept | Typische Falle | Prüfungs-Merkregel, jede Zeile mit ✅ bzw. ⚠️ markiert",
        "examples": "Je Kernkonzept des Videos eine Zeile mit einer echten, typischen Fehlformulierung",
        "steps": (
            "Blende die Tabelle Zeile für Zeile ein – pro Konzept zuerst die Falle, dann die Merkregel.",
            "Stelle nach jeder Zeile eine kurze Mitdenk-Frage mit 3 Sekunden Pause.",
            "Schließe mit einer Prüfungsfrage, die mehrere Konzepte verbindet, und löse sie vollständig auf.",
        ),
        "analogy": "Der Pilot-Check vor dem Start: Eine kurze Checkliste verhindert genau die typischen, folgenschweren Fehler.",
        "exam_trap": "Nur Definitionen auswendig lernen, ohne sie an einem neuen Beispiel anwenden zu können.",
    },
    {
        "key": "ueberblick",
        "match": ("ueberblick", "uebersicht"),
        "labels": "Lern-Landkarte mit Kästen für Vorlesungsthemen und Aufgaben, Pfeile „wird gebraucht für“, aktuelles Kapitel farbig hervorgehoben",
        "examples": "Die konkreten Aufgaben- und Vorlesungstitel dieses Blatts als Knoten",
        "steps": (
            "Zeige zuerst das große Ganze: Welche Vorlesungsthemen liefern das Werkzeug für welche Aufgabe?",
            "Hebe den roten Faden des Videos hervor und nenne die Reihenfolge der Kapitel.",
            "Formuliere am Ende das Lernziel: Was kannst du nach dem Video, was vorher noch nicht ging?",
        ),
        "analogy": "Ein Stadtplan vor der Wanderung: Wer die Route kennt, verirrt sich in den Details nicht.",
        "exam_trap": "Aufgaben isoliert lösen, ohne das zugrunde liegende Vorlesungskonzept zu erkennen – dann scheitert man an leicht abgewandelten Klausuraufgaben.",
    },
)

_FIGURE_EXPLANATION_DEFAULT = {
    "key": "standard",
    "match": (),
    "labels": "Alle Knoten, Pfeile/Übergänge, Achsen und Spaltenköpfe eindeutig beschriftet",
    "examples": "Konkrete Start-, Zwischen- und Ergebniswerte aus der aktuellen Aufgabe",
    "steps": (
        "Führe zuerst oben/links in die Ausgangssituation und die Beschriftungen ein.",
        "Zeige Pfeil für Pfeil bzw. Zeile für Zeile den konkreten Übergang am Beispielwert.",
        "Fasse zusammen, woran man das Muster in der Klausur sofort erkennt.",
    ),
    "analogy": "Ein Navigationsgerät: Erst die Übersicht über die ganze Route, dann jede Abbiegung einzeln.",
    "exam_trap": "Das Muster nur wiedererkennen, aber nicht selbst Schritt für Schritt auf ein neues Beispiel anwenden können.",
}


def explain_figure_for_learning(visual_type, chapter_title="", topics=None):
    """
    Liefert eine deterministische, didaktische Bild-Erklärung passend zum Visualisierungstyp:
    Beschriftungen, konkrete Beispielwerte, Sprecher-Schritte („Laserpointer-Führung“),
    Alltags-Analogie, Klausur-Falle und Lernziel – Basis der `*_Abbildungs-Regie.md`.
    """
    norm = _normalize_text(visual_type)
    entry = next(
        (pb for pb in _FIGURE_EXPLANATION_PLAYBOOK if any(k in norm for k in pb["match"])),
        _FIGURE_EXPLANATION_DEFAULT,
    )
    steps = list(entry["steps"])
    topic_txt = "; ".join(str(t).strip() for t in (topics or [])[:3] if str(t).strip())
    if topic_txt:
        steps.append(f"Verknüpfe die Abbildung zum Schluss ausdrücklich mit: {topic_txt}.")
    goal_subject = str(chapter_title or "").strip() or "das Kernkonzept dieser Folie"
    return {
        "playbook": entry["key"],
        "labels": entry["labels"],
        "example_values": entry["examples"],
        "walkthrough_steps": steps,
        "analogy": entry["analogy"],
        "exam_trap": entry["exam_trap"],
        "learning_goal": (
            f"Nach dieser Folie kannst du „{goal_subject}“ an einem neuen Beispiel selbst Schritt für Schritt erklären und anwenden."
        ),
    }


def build_notebooklm_figure_guide(grp, item, media_spec):
    """
    Erzeugt die eigenständige NotebookLM-Zusatzquelle `*_Abbildungs-Regie.md` für Lernvideos:
    pro Video-Folie eine vollständige 5-Punkte-Abbildungs-Anweisung, eine Schritt-für-Schritt-
    Bild-Erklärung (Sprecher-Leitfaden), Alltags-Analogie, Klausur-Falle und ein Lernziel.
    Rein deterministisch – sofort im Schnell-Download verfügbar, auch ohne KI-generiertes Skript.
    """
    grp = grp or {}
    item = item or {}
    spec = media_spec or {}
    gid = str(grp.get("id") or spec.get("group_id") or "")
    mod = grp.get("module") or spec.get("module") or "Modul"
    item_name = item.get("name") or spec.get("item_name") or "Übung"
    topics = list(spec.get("topics") or [f"Kernstoff zu {item_name}"])
    mins = int(spec.get("video_minutes") or spec.get("target_minutes") or 30)
    artifacts = list(spec.get("visual_artifacts") or suggest_visual_artifacts({"id": gid}, {"topics": topics, "signals": {}}))
    chapters = list(spec.get("video_chapters") or plan_video_chapters(topics, mins, artifacts))
    briefs = build_notebooklm_figure_briefs(
        {"id": gid},
        {**spec, "topics": topics, "visual_artifacts": artifacts, "video_chapters": chapters, "video_minutes": mins},
    )
    chap_by_idx = {c.get("index"): c for c in chapters}
    when_txt = spec.get("video_when") or spec.get("when_label") or "Vorbereitung vor Abfahrt"
    excl = list(spec.get("excluded_topics") or spec.get("excluded_lectures") or [])

    lines = [
        f"# 🖼️ Abbildungs-Regie & Bild-Erklärungen: {item_name} – {mod}",
        "",
        "> **📌 Zweck dieser Quelle:** Zusätzlich zum Lernvideo-Quellskript in NotebookLM hochladen. Sie legt für jede "
        "Video-Folie fest, WAS die Abbildung zeigt, WIE sie aufgebaut und beschriftet ist und WIE sie Schritt für Schritt "
        "erklärt wird – damit NotebookLM klare, lernwirksame Folien statt generischer Bebilderung erzeugt.",
        f"> **🎬 Lernvideo:** ca. {mins} Min. · {len(briefs)} Folien mit Pflicht-Abbildung · Einsatz: {when_txt}",
    ]
    if excl:
        lines.append(f"> **🚫 Nicht erneut visualisieren (bereits erledigt):** {'; '.join(str(e) for e in excl[:8])}")
    lines.extend(["", "## 🎨 Globale Bild- & Folien-Regeln für das gesamte Lernvideo"])
    lines.extend(f"- {rule}" for rule in FIGURE_GLOBAL_RULES)
    lines.append("")

    for brief in briefs:
        chap = chap_by_idx.get(brief["chapter_index"]) or {}
        chap_topics = [str(t) for t in (chap.get("topics") or []) if str(t).strip()]
        expl = explain_figure_for_learning(brief["visual_type"], chapter_title=chap.get("title", ""), topics=chap_topics)
        lines.extend([
            f"## 🖼️ {brief['slide_title']} [~{chap.get('minutes', '?')} Min.]",
            f"- **Abgedeckte Themen:** {'; '.join(chap_topics) if chap_topics else 'Kernkonzepte'}",
            f"- **Visualisierungstyp:** {brief['visual_type']}",
            f"- **🧠 Lernziel:** {expl['learning_goal']}",
            "",
            build_figure_directive_block(
                slide_title=brief["slide_title"],
                layout=brief["layout_hint"],
                labels=expl["labels"],
                example_values=expl["example_values"],
                focus_transition=brief["focus_hint"],
                walkthrough_steps=expl["walkthrough_steps"],
                analogy=expl["analogy"],
                exam_trap=expl["exam_trap"],
            ),
            "",
        ])

    lines.extend([
        "## ✅ Qualitäts-Check für das generierte Lernvideo",
        f"- Alle {len(briefs)} Folien oben erscheinen im Video als eigene Abbildung – keine Folie auslassen oder zusammenstreichen.",
        "- Jede Abbildung wird anhand ihrer Bild-Erklärung besprochen, nicht nur kurz eingeblendet.",
        "- Beispielwerte stimmen mit Quellskript, Lernblatt bzw. Aufgabenblatt überein.",
        "- Das Video endet mit der Klausur-Spick-Tabelle und einer aktiven Mitdenk-Frage.",
        "",
        "---",
        FIGURE_GUIDE_FOOTER,
        "",
    ])
    return "\n".join(lines)


# --------------------------------------------------------------------------
# 1-Klick-Schnell-Download für die Entspannt-Reisen-App (ohne KI-Wartezeit)
# --------------------------------------------------------------------------
def _item_sheet_pdf(item):
    """Findet das Original-Aufgabenblatt-PDF eines Übungs-Items (nur existierende, nicht-leere .pdf-Dateien)."""
    for key in ("path", "pdf_path", "sheet_path", "file", "pdf"):
        val = (item or {}).get(key)
        if isinstance(val, str) and val.lower().endswith(".pdf") and _is_nonempty_file(val):
            return val
    return None


def _call_resolver(resolver, *args):
    """Ruft optionale Pfad-Resolver der App fehlertolerant auf (None bei Fehler oder fehlendem Resolver)."""
    if not callable(resolver):
        return None
    try:
        return resolver(*args)
    except Exception:
        return None


def build_quick_download_entries(media_specs, active_jobs=None, output_dir_resolver=None, study_pdf_resolver=None):
    """
    Baut die Export-Einträge für den 1-Klick-Schnell-Download (ohne KI-Wartezeit):
    - übernimmt bereits generierte Long-Form-Quellskripte (.pdf/.md) & Studio-Prompts aus `output_dir_resolver(grp)`,
    - legt sonst die deterministische Kapitel-/Akt-Gliederung (`outline_md` → `*_Gliederung.md`) bei,
    - ergänzt Original-Aufgabenblatt (`item['path']`) & reguläres Lernblatt (`study_pdf_resolver(grp, item)`).
    Resolver-Fehler werden abgefangen, damit ein einzelnes Modul nie den ganzen Download blockiert.
    """
    job_by_gid = {}
    for job in (active_jobs or []):
        grp, item = (job[0] or {}), (job[1] or {})
        gid = str(grp.get("id") or "")
        if gid and gid not in job_by_gid:
            job_by_gid[gid] = (grp, item)

    entries = []
    for spec in (media_specs or []):
        gid = str(spec.get("group_id") or "")
        grp, item = job_by_gid.get(gid) or (
            {"id": gid, "module": spec.get("module", ""), "icon": spec.get("icon", "📚")},
            {"name": spec.get("item_name", "")},
        )
        out_dir = _call_resolver(output_dir_resolver, grp)
        study_pdf = _call_resolver(study_pdf_resolver, grp, item)
        sheet_pdf = _item_sheet_pdf(item)
        for kind in (spec.get("formats") or []):
            if kind not in ("video", "podcast"):
                continue
            entry = {"kind": kind, "spec": spec, "script_source": "outline"}
            prompt_txt = ""
            if isinstance(out_dir, str) and out_dir:
                paths = notebooklm_file_paths(out_dir, item.get("name") or spec.get("item_name"), kind)
                if notebooklm_pdf_is_current(paths):  # nie eine veraltete Alt-PDF neben dem neuen Skript
                    entry["pdf_path"] = paths["pdf"]
                    entry["script_source"] = "generated"
                if _is_nonempty_file(paths["md"]):
                    entry["md_path"] = paths["md"]
                    entry["script_source"] = "generated"
                if _is_nonempty_file(paths["prompt"]):
                    try:
                        with open(paths["prompt"], "r", encoding="utf-8") as pf:
                            prompt_txt = pf.read().strip()
                    except OSError:
                        prompt_txt = ""
            if entry["script_source"] != "generated":
                # Gliederung + verbindliche Themen-Pflichtliste (alle Themen, jede Teilaufgabe, alle Ausschlüsse)
                entry["outline_md"] = attach_topic_checklist(
                    build_notebooklm_script_outline(grp, item, spec, kind), spec, kind
                )
            entry["studio_prompt"] = prompt_txt or build_studio_custom_prompt(grp, item, spec, kind)
            if sheet_pdf:
                entry["orig_sheet_pdf"] = sheet_pdf
            if _is_nonempty_file(study_pdf):
                entry["study_pdf"] = study_pdf
            entries.append(entry)
    return entries


# --------------------------------------------------------------------------
# WELCHE Themen? Tiefen-Modus aus echtem Stoffumfang + verbindliche Themen-Pflichtliste
# --------------------------------------------------------------------------
TOPIC_SCOPE_MAX_LECTURE_CHARS = 120000  # Folientext nur für Signal-Erkennung – genug Tiefe, begrenzter Speicher


def _as_text_list(val):
    """Normalisiert Resolver-Ergebnisse (str | Liste von str | None) zu einer Liste nicht-leerer Texte."""
    if isinstance(val, str):
        return [val] if val.strip() else []
    if isinstance(val, (list, tuple)):
        return [v for v in val if isinstance(v, str) and v.strip()]
    return []


def _resolve_scope_part(label, resolver, problems, *args):
    """Ruft einen App-Resolver fehlertolerant auf und protokolliert Fehler pro Modul (statt sie zu verschlucken)."""
    if not callable(resolver):
        return None
    try:
        return resolver(*args)
    except Exception as e:  # ein defektes Blatt/PDF blockiert nie den ganzen Export
        problems.append(f"{label}: {type(e).__name__}: {e}")
        return None


def is_recognized_study_scope(study):
    """
    Stoffumfang gilt nur als ERKANNT, wenn mind. 1 offene Aufgabe oder 1 passende offene Vorlesungseinheit
    gefunden wurde. Nur dann darf der Tiefen-Modus (inkl. Trivial-Guard & aufgabengenauer Zieldauer) greifen.
    """
    if not isinstance(study, dict):
        return False
    tasks = [
        t for t in (study.get("tasks") or [])
        if isinstance(t, dict) and (str(t.get("title", "")).strip() or str(t.get("num", "")).strip())
    ]
    plan = study.get("plan") if isinstance(study.get("plan"), dict) else {}
    relevant = [u for u in (plan.get("relevant") or []) if isinstance(u, dict) and str(u.get("name", "")).strip()]
    return bool(tasks or relevant)


def collect_topic_scope_maps(
    active_jobs,
    study_resolver=None,
    sheet_text_resolver=None,
    lecture_text_resolver=None,
    max_lecture_chars=TOPIC_SCOPE_MAX_LECTURE_CHARS,
):
    """
    Sammelt pro offenem Modul den echten Stoffumfang für den Tiefen-Modus (WELCHE Themen muss das Medium enthalten?):
    - `study_resolver(grp, item)` → {'tasks': [...], 'plan': {'relevant', 'covered', 'done_sheets'}}
      (offene Aufgaben inkl. Teilaufgaben, passende Vorlesungen, erledigte Kapitel/Blätter),
    - `sheet_text_resolver(grp, item)` → Klartext des Aufgabenblatts (Signale + Überschriften-Fallback),
    - `lecture_text_resolver(grp, item, study)` → Folientexte der passenden Vorlesungen (nur Signal-Erkennung).

    Qualitäts-Schutz: Nur ein erkannter Stoffumfang (`is_recognized_study_scope`) schaltet ein Modul in den
    Tiefen-Modus. Unlesbare/fremd formatierte Blätter oder Resolver-Fehler fallen auf den großzügigen Schnell-Modus
    zurück – so streicht nie ein defektes PDF ein nötiges Video/einen Podcast oder kürzt die Long-Form-Zieldauer.
    Vorhandener Blatt-/Folientext wird trotzdem für Themen-Fallback & Signale genutzt.
    """
    study_map, text_map, errors = {}, {}, {}
    deep_ids, fast_ids = [], []
    seen = set()
    budget_total = max(0, int(max_lecture_chars or 0))
    for job in (active_jobs or []):
        try:
            grp, item = (job[0] or {}), (job[1] or {})
        except (TypeError, IndexError, KeyError):
            continue
        if not isinstance(grp, dict) or not isinstance(item, dict):
            continue
        gid = str(grp.get("id") or "")
        if not gid or gid in seen:
            continue
        seen.add(gid)
        problems = []

        study = _resolve_scope_part("Aufgaben/Vorlesungen", study_resolver, problems, grp, item)
        if study is not None and not isinstance(study, dict):
            problems.append(f"Aufgaben/Vorlesungen: unerwartetes Format ({type(study).__name__})")
            study = None
        sheet_text = _resolve_scope_part("Blatt-Text", sheet_text_resolver, problems, grp, item)
        sheet_text = sheet_text if isinstance(sheet_text, str) else ""
        raw_lectures = _as_text_list(
            _resolve_scope_part("Folien-Text", lecture_text_resolver, problems, grp, item, study)
        )
        lecture_texts, budget = [], budget_total
        for txt in raw_lectures:
            if budget <= 0:
                break
            lecture_texts.append(txt[:budget])
            budget -= len(lecture_texts[-1])

        if is_recognized_study_scope(study):
            study_map[gid] = study
            deep_ids.append(gid)
        else:
            fast_ids.append(gid)
        if sheet_text.strip() or lecture_texts:
            text_map[gid] = {"sheet_text": sheet_text, "lecture_texts": lecture_texts}
        if problems:
            errors[gid] = problems
    return {
        "study_map": study_map,
        "text_map": text_map,
        "deep_group_ids": deep_ids,
        "fast_group_ids": fast_ids,
        "errors": errors,
    }


def build_topic_checklist_md(media_spec, kind="video"):
    """
    Rendert die verbindliche Themen-Pflichtliste für NotebookLM (WELCHE Themen muss das Medium enthalten?):
    alle offenen Vorlesungseinheiten & Aufgaben in Lernreihenfolge, jede Teilaufgabe einzeln und ALLE strikt
    auszuschließenden, bereits erledigten Kapitel/Blätter – ohne die Kürzungen der Kapitel-/Akt-Übersicht.
    Ein einzelnes (generisches) Thema ohne Teilaufgaben/Ausschlüsse ergibt "" (keine redundante Liste).
    """
    if kind not in ("video", "podcast"):
        raise ValueError(f"Ungültiger NotebookLM-Medientyp: {kind!r}")
    spec = media_spec or {}

    def _uniq(values):
        out, seen = [], set()
        for v in (values or []):
            s = str(v or "").strip()
            key = _normalize_text(s)
            if s and key not in seen:
                seen.add(key)
                out.append(s)
        return out

    topics = _uniq(spec.get("topics"))
    subtasks = _uniq(spec.get("subtasks"))
    excluded = _uniq(
        spec.get("excluded_topics")
        or (list(spec.get("excluded_lectures") or []) + list(spec.get("excluded_sheets") or []))
    )
    if not (subtasks or excluded or len(topics) >= 2):
        return ""
    per_topic = (
        "eigene Abbildung bzw. Schritt-für-Schritt-Herleitung + Bild-Erklärung, Alltags-Analogie & Klausurfalle"
        if kind == "video"
        else "eigener Host-A/Host-B-Dialogabschnitt mit Merksatz, Klausurfalle & Mitdenk-Frage"
    )
    lines = [
        "## ✅ Themen-Pflichtliste (vollständig abdecken – nichts kürzen oder zusammenfassen)",
        "",
        f"> Pro Thema: {per_topic}. Reihenfolge = Lernreihenfolge.",
        "",
    ]
    lines.extend(f"{i}. {t}" for i, t in enumerate(topics, 1))
    if subtasks:
        lines.extend(["", "### 🧩 Jede Teilaufgabe einzeln (eigener, vollständiger Lösungsweg)", ""])
        lines.extend(f"- {s}" for s in subtasks)
    if excluded:
        lines.extend(["", "### 🚫 NICHT behandeln (bereits erledigt – keine Lernzeit doppelt belegen)", ""])
        lines.extend(f"- {x}" for x in excluded)
    lines.append("")
    return "\n".join(lines)


def attach_topic_checklist(md_text, media_spec, kind="video"):
    """
    Fügt die Themen-Pflichtliste idempotent VOR dem Abschluss-Footer in eine Gliederung/ein Skript ein
    (CRLF- und Leerzeilen-sicher), damit NotebookLM jedes Pflichtthema, jede Teilaufgabe & alle Ausschlüsse kennt.
    """
    md = _normalize_newlines(md_text)
    checklist = build_topic_checklist_md(media_spec, kind)
    if not checklist or "## ✅ Themen-Pflichtliste" in md:
        return md
    matches = list(_FOOTER_SPLIT_RE.finditer(md))
    if not matches:
        return md.rstrip("\n") + "\n\n" + checklist
    idx = matches[-1].start()
    return md[:idx].rstrip("\n") + "\n\n" + checklist + md[idx:]


def quick_export_notebooklm_bundle(
    trip,
    active_jobs,
    allocations=None,
    output_dir_resolver=None,
    study_pdf_resolver=None,
    target_dir=None,
    create_zip=True,
    open_folder=False,
    media_specs=None,
    write_manifest=False,
    selected_group_id=None,
    selected_kind=None,
    study_map=None,
    text_map=None,
    study_resolver=None,
    sheet_text_resolver=None,
    lecture_text_resolver=None,
    schedule_blocks=None,
):
    """
    1-Klick-Download für die Entspannt-Reisen-App:
    1. Determiniert Wofür/Wann/Themen aller offenen Module – mit `study_resolver`/`sheet_text_resolver`/
       `lecture_text_resolver` (bzw. fertigen `study_map`/`text_map`) im Tiefen-Modus aus den echten offenen
       Aufgaben, passenden Vorlesungen & erledigten Kapiteln (Qualitäts-Schutz: unerkannter Stoffumfang →
       Schnell-Modus), ohne Resolver im Schnell-Modus (0 ms PDF-I/O) – oder übernimmt fertige `media_specs`.
    2. Schnürt pro Video/Podcast Quellskript bzw. Gliederung (+ Themen-Pflichtliste), `*_Abbildungs-Regie.md`
       (Lernvideos), Lernblatt/Originalblatt & Studio-Prompt zu einem upload-fertigen Paket (+ ZIP, `~/Downloads/...`).
    3. Liefert `upload_plan`, `upload_validation`, `clipboard_text` (passender Studio-Prompt), `topic_scope`
       (Tiefen-/Schnell-Modus pro Modul + Resolver-Fehler) & Kennzahlen für die UI.
    """
    jobs = list(active_jobs or [])
    scope_errors = {}
    if media_specs is None:
        s_map = dict(study_map or {})
        t_map = dict(text_map or {})
        if any(callable(r) for r in (study_resolver, sheet_text_resolver, lecture_text_resolver)):
            collected = collect_topic_scope_maps(
                jobs,
                study_resolver=study_resolver,
                sheet_text_resolver=sheet_text_resolver,
                lecture_text_resolver=lecture_text_resolver,
            )
            for gid, st in collected["study_map"].items():
                s_map.setdefault(gid, st)
            for gid, tx in collected["text_map"].items():
                t_map.setdefault(gid, tx)
            scope_errors = collected["errors"]
        specs = determine_trip_media_plan(
            trip,
            jobs,
            schedule_blocks=schedule_blocks,
            allocations=allocations,
            study_map=s_map or None,
            text_map=t_map or None,
        )
    else:
        specs = list(media_specs)
    topic_scope = {
        "deep_group_ids": [s.get("group_id") for s in specs if (s.get("decision_factors") or {}).get("mode") == "deep"],
        "fast_group_ids": [s.get("group_id") for s in specs if (s.get("decision_factors") or {}).get("mode") != "deep"],
        "errors": scope_errors,
    }
    entries = build_quick_download_entries(
        specs, jobs, output_dir_resolver=output_dir_resolver, study_pdf_resolver=study_pdf_resolver
    )
    res = export_notebooklm_bundle(
        trip,
        entries,
        target_dir=target_dir,
        create_zip=create_zip,
        open_folder=open_folder,
        write_manifest=write_manifest,
    )
    summary = summarize_media_plan(specs)
    n_generated = sum(1 for e in entries if e.get("script_source") == "generated")
    selected_plan = select_upload_plan_item(
        res.get("upload_plan"), group_id=selected_group_id, kind=selected_kind
    )
    clipboard_txt = (
        selected_plan["studio_prompt"]
        if selected_plan and selected_plan.get("studio_prompt")
        else (entries[0]["studio_prompt"] if entries else "")
    )
    res.update(
        {
            "media_specs": specs,
            "entries": entries,
            "badge": summary["badge"],
            "tooltip": summary["tooltip"],
            "figure_guide_count": len(res.get("figure_guides") or []),
            "generated_script_count": n_generated,
            "outline_count": len(entries) - n_generated,
            "selected_upload": selected_plan,
            "clipboard_text": clipboard_txt,
            "topic_scope": topic_scope,
        }
    )
    return res
