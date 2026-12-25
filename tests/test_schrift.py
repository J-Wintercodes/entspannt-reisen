import os

import pytest


@pytest.mark.skipif(os.name != "nt", reason="Schriften werden nur unter Windows registriert")
def test_mitgelieferte_schrift_wird_gefunden(app):
    assert (app.FONT_HEAD, app.FONT_BODY) == ("Fira Sans Black", "Fira Sans")
