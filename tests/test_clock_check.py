import datetime

from friction_tester import clock_check as cc

D = datetime.date


def test_label_date_from_traceability_code():
    assert cc.label_date("261023I1G1A0000118") == D(2026, 10, 23)
    assert cc.label_date("261399I1G1A0000118") is None        # not a date
    assert cc.label_date("") is None and cc.label_date(None) is None


def test_pc_date_behind_the_label_is_a_problem():
    why = cc.problem(D(2026, 12, 3), trace="261204I1G1A0000118")
    assert why and "04-12-2026" in why and "03-12-2026" in why
    assert cc.problem(D(2026, 12, 4), trace="261204I1G1A0000118") is None    # same day: fine
    assert cc.problem(D(2026, 12, 5), trace="261204I1G1A0000118") is None    # older label: fine


def test_pc_date_before_the_latest_part_is_a_problem():
    assert "already tested on 04-12-2026" in cc.problem(D(2026, 12, 3), latest="2026-12-04")
    assert cc.problem(D(2026, 12, 4), latest="2026-12-04") is None
    assert cc.problem(D(2026, 12, 4), latest="") is None


def test_later_keeps_the_latest_date():
    assert cc.later("2026-12-04", "2026-12-03") == "2026-12-04"
    assert cc.later("", "2026-12-03") == "2026-12-03"
    assert cc.later("", "") == ""
