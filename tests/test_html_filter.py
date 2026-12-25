"""KI-Antworten können Inhalte aus fremden PDFs enthalten und dürfen kein aktives HTML einschleusen."""

import pytest


@pytest.mark.parametrize("payload", [
    "<script>alert(1)</script>",
    "<iframe src='https://example.org'></iframe>",
    "<svg onload=alert(1)>",
])
def test_fremde_tags_werden_zu_text(app, payload):
    clean = app.sanitize_html(payload)
    assert "<" not in clean
    assert "&lt;" in clean


def test_event_attribute_und_javascript_links_fallen_weg(app):
    clean = app.sanitize_html('<a href="javascript:alert(1)" onclick="x()" title="ok">Link</a>')
    assert clean == '<a title="ok">Link</a>'


def test_fremde_bilder_werden_durch_alt_text_ersetzt(app):
    assert app.sanitize_html('<img src="https://example.org/pixel.png" alt="Skizze">') == "Skizze"


def test_normale_formatierung_bleibt(app):
    fragment = '<p>Ein <strong>Merksatz</strong> &amp; <code>x &lt; y</code></p>'
    assert app.sanitize_html(fragment) == fragment


def test_markdown_mit_formel_und_tabelle(app):
    result = app.markdown_to_html("Formel $a<b$\n\n| A | B |\n|---|---|\n| 1 | 2 |\n")
    assert "$a&lt;b$" in result
    assert "<table>" in result
