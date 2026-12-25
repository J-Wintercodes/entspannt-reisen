import notebooklm_media as media
import pytest


def test_kapitelplan_laesst_kein_thema_aus():
    topics = [f"Thema {i}" for i in range(14)]
    chapters = media.plan_video_chapters(topics, target_minutes=40)
    covered = [topic for chapter in chapters[1:-1] for topic in chapter["topics"]]
    assert covered == topics
    assert [chapter["index"] for chapter in chapters] == list(range(1, len(chapters) + 1))


def test_kapitelplan_ohne_themen():
    assert len(media.plan_video_chapters([])) == 3


def test_zwischenspeicher_gilt_nur_fuer_gleichen_stoff():
    text = "# Skript" + media.notebooklm_meta_comment("video", "abc123")
    assert media.cached_notebooklm_matches(text, "video", "abc123")
    assert not media.cached_notebooklm_matches(text, "video", "def456")
    assert not media.cached_notebooklm_matches(text, "podcast", "abc123")


def test_unbekannter_medientyp_wird_abgelehnt():
    with pytest.raises(ValueError):
        media.build_notebooklm_revision_prompt("", {}, kind="film")
