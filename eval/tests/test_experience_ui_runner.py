"""Calibration for the offline UI benchmark. No browser or gateway required."""

import pytest

from eval.experience_ui_probes import (
    Case, WEIGHTS, aggregate, axe_summary, focus_passes, hot_target, layout_passes,
    reconcile_network, table_passes, timing,
)


def test_scores_have_fixed_denominator_and_do_not_scale_subsets():
    from eval.experience_ui_cases import FLOWS

    assert len(WEIGHTS) == 18
    assert list(FLOWS) == list(WEIGHTS)
    assert sum(WEIGHTS.values()) == 100
    passing, failing, blocked = Case("UI-01"), Case("UI-02"), Case("UI-03")
    passing.check("register exists", True)
    failing.check("send center visible", True)
    failing.check("send center visible", False)
    failing.check("send center visible", True)
    blocked.check("open history", True)
    blocked.check("older page loaded", None)
    score = aggregate([case.result() for case in (passing, failing, blocked)])
    assert score == {"total_weight": 100, "score": 4, "verified_weight": 13,
                     "counts": {"pass": 1, "fail": 1, "untested": 16}}
    assert aggregate([])["score"] == 0
    assert aggregate([])["verified_weight"] == 0


def test_missing_measurement_remains_unknown_and_measured_counterexample_is_zero():
    case = Case("UI-08")
    case.check("wide table", True)
    case.gaps.append("narrow viewport unavailable")
    assert case.result()["status"] == "untested"
    case.check("wide table", False)
    assert case.result()["status"] == "fail"
    assert case.result()["score"] == 0


@pytest.mark.parametrize(("delta", "expected"), [
    ({}, True), ({"clip_x": 1}, True), ({"clip_x": 1.01}, False),
    ({"clip_y": 2}, False), ({"center_hit": False}, False),
    ({"painted": False}, False), ({"width": 0}, False),
])
def test_layout_checks_clip_and_paint_even_if_document_fits(delta, expected):
    fitted = {"width": 36, "height": 36, "clip_x": 0, "clip_y": 0, "center_hit": True, "painted": True}
    assert layout_passes(fitted | delta) is expected
    assert not layout_passes(None)


@pytest.mark.parametrize(("lines", "expected"), [
    ([1, 2] * 8, True), ([2] * 15 + [11], False), ([1] * 15, False), ([0] + [1] * 15, False),
])
def test_table_uses_actual_range_lines_in_all_sixteen_cells(lines, expected):
    assert table_passes(lines) is expected


def test_modal_walk_includes_the_tab_after_last_control():
    assert focus_passes([{"inside": True}, {"inside": True}, {"inside": True}])
    assert not focus_passes([{"inside": True}, {"inside": True}, {"inside": False}])
    assert not focus_passes([])


def target(cx, cy=20, size=22, **fields):
    return {"cx": cx, "cy": cy, "width": size, "height": size,
            "x": cx - size / 2, "y": cy - size / 2, "name": "Upload",
            "effective_24": False, "center_hit": True, **fields}


def test_hotspots_support_spacing_and_expanded_hit_area_without_excusing_occlusion():
    assert hot_target(target(20), [target(44)]) == {"size": False, "spacing_exception": True, "pass": True}
    assert not hot_target(target(20), [target(43.99)])["pass"]
    assert not hot_target(target(20), [target(44, size=28)])["pass"]
    assert hot_target(target(20), [target(46, size=28)])["pass"]
    assert hot_target(target(20, effective_24=True), [])["size"]
    assert hot_target(target(20, size=24), [])["pass"]
    assert not hot_target(target(20, size=24, center_hit=False), [])["pass"]
    assert not hot_target(target(20, size=24, name=""), [])["pass"]


def test_axe_does_not_treat_incomplete_as_a_violation_or_a_pass():
    result = {"violations": [{"id": "color-contrast", "nodes": [{}, {}]}],
              "incomplete": [{"id": "color-contrast", "nodes": [{}]}, {"id": "target-size", "nodes": [{}]}],
              "passes": [{"id": "label", "nodes": [{}]}]}
    assert axe_summary(result) == {"violations": {"color-contrast": 2},
                                   "incomplete": {"color-contrast": 1, "target-size": 1}}


def test_network_matches_only_one_console_record_per_expected_request():
    rejection = {"kind": "http", "ms": 100, "status": 401, "path": "/api/auth/me", "method": "GET",
                 "anonymous": True}
    fault = {"kind": "http", "ms": 200, "status": 503, "path": "/api/projects", "method": "POST", "injected": True}
    console = {"kind": "console_error", "ms": 110, "path": "/api/auth/me", "status": 401, "resource_error": True}
    duplicate = console | {"ms": 112}
    incorrect = fault | {"injected": False}
    authenticated = rejection | {"anonymous": False, "ms": 1500}
    wrong_method = fault | {"method": "GET"}
    transport = {"kind": "request_failed", "path": "/api/projects", "ms": 250}
    js_error = {"kind": "page_error", "ms": 290}
    external = {"kind": "blocked_external", "ms": 1}
    output = reconcile_network(
        [console, rejection, fault, duplicate, incorrect, authenticated, wrong_method, transport, js_error, external])
    assert output["expected"] == [rejection, fault]
    assert output["matched_console"] == [{"console": console, "request": rejection}]
    assert output["unexpected"] == [incorrect, authenticated, wrong_method, transport, js_error, duplicate]
    assert output["blocked_external"] == [external]


def test_network_keeps_application_errors_and_refuses_wrong_route_or_stale_match():
    response = {"kind": "http", "ms": 100, "status": 401, "path": "/api/auth/me", "method": "GET",
                "anonymous": True}
    console = {"kind": "console_error", "ms": 110, "status": 401, "path": "/api/auth/me", "resource_error": True}
    assert not reconcile_network([response, console])["unexpected"]
    for wrong in ({"resource_error": False}, {"ms": 1100}, {"path": "/api/projects"}):
        assert reconcile_network([response, console | wrong])["unexpected"] == [console | wrong]


def test_timing_keeps_each_sample_median_and_worst():
    assert timing([17, 32, 24, 503, 20]) == {
        "samples_ms": [17, 32, 24, 503, 20], "median_ms": 24, "max_ms": 503}


def test_only_cancellations_during_context_close_or_deliberate_reload_are_explained():
    live = {"kind": "request_failed", "ms": 76, "path": "/api/projects/{id}/files/raw",
            "reason": "Frame load interrupted"}
    closing = live | {"teardown": True}
    reload = live | {"reload": True}
    unrelated = live | {"teardown": True, "reason": "ERR_CONNECTION_REFUSED"}
    output = reconcile_network([closing, reload, live, unrelated])
    assert output["teardown_cancelled"] == [closing]
    assert output["reload_cancelled"] == [reload]
    assert output["unexpected"] == [live, unrelated]
