"""Zeitrechnung, Zugmodi und Lern-Zeitplan."""

import copy
import datetime

import pytest


@pytest.mark.parametrize("text, minutes", [("00:00", 0), ("9:05", 545), (" 23:59 ", 1439), ("9.05", None), (None, None)])
def test_uhrzeit_in_minuten(app, text, minutes):
    assert app.parse_hhmm_to_min(text) == minutes


def test_minuten_in_uhrzeit_laeuft_ueber_mitternacht(app):
    assert app.min_to_hhmm(24 * 60 + 5) == "00:05"


def test_fahrzeit_ueber_mitternacht(app):
    assert app.diff_minutes("23:50", "00:20") == 30


def test_fahrzeit_ohne_gueltige_uhrzeit_nimmt_ersatzwert(app):
    assert app.diff_minutes("", "10:00", fallback=42) == 42


@pytest.mark.parametrize("text", ["24.12.2026", "Do, 24.12.2026", "2026-12-24", "24.12.26"])
def test_reisedatum_formate(app, text):
    assert app.parse_trip_date(text) == datetime.date(2026, 12, 24)


@pytest.mark.parametrize("train, kind", [("ICE 73", "ICE"), ("IC 2023", "ICE"), ("RE 1", "REGIO"), ("S 3", "REGIO"), ("", "REGIO")])
def test_zugtyp(app, train, kind):
    assert app.classify_train_type(train) == kind


def test_iris_zeitstempel(app):
    assert app.parse_iris_ts("2612241305") == datetime.datetime(2026, 12, 24, 13, 5)
    assert app.parse_iris_ts("kaputt") is None


def _leg(train, minutes, **extra):
    return {"train": train, "duration_min": minutes, **extra}


def test_kurzer_abschnitt_ist_pause(app):
    assert app.assign_smart_leg_modes([_leg("RE 1", 11)])[0]["mode"] == "rest"


def test_hohe_auslastung_heisst_nur_theorie(app):
    legs = app.assign_smart_leg_modes([_leg("ICE 73", 60, db_occupancy="Hohe Auslastung erwartet")])
    assert legs[0]["mode"] == "regio_memo"


def test_zwei_volle_zuege_nacheinander_erster_wird_pause(app):
    legs = [{"mode": "regio_memo"}, {"mode": "regio_memo"}]
    assert app.apply_consecutive_full_train_rule(legs) == [0]
    assert [leg["mode"] for leg in legs] == ["rest", "regio_memo"]


def test_zeitplan_veraendert_die_reise_nicht_und_nutzt_nur_aktive_module(app):
    trip = copy.deepcopy(app.DEFAULT_TRIP)
    before = copy.deepcopy(trip)
    jobs = [(group, {"name": "Blatt 1"}) for group in app.GROUPS[:2]]
    blocks, allocations = app.build_study_schedule(trip, jobs)[:2]
    assert blocks
    assert set(allocations) <= {group["id"] for group, _ in jobs}
    assert trip == before
