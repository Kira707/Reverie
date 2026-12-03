"""Counterexamples and positive controls for the experience benchmark."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pymupdf
import pytest

from eval.experience_preflight import calibrate
from eval.experience_report import aggregate, cost, intervals, parse_judge, percentile
from eval.experience_runner import CASES, FIXTURES, read_json, redact
from eval.experience_scoring import (
    case_diff, check_svg, citations_pass, evidence, exactly_once, is_validation, mean_csv,
    path_locations, retention_matrix,
)

MANIFEST = read_json(FIXTURES / "manifest.json")


@pytest.mark.parametrize("cid", CASES)
def test_every_case_has_private_spec_and_an_empty_or_populated_workspace(cid):
    row = next(row for row in MANIFEST["cases"] if row["case_id"] == cid)
    fixture = FIXTURES / cid
    spec = read_json(fixture / "hidden/spec.json")
    assert (fixture / "workspace").is_dir()
    assert spec["facts"]
    assert row["prompt"]
    assert not any(p.name in {"spec.json","verify.py","web.json","concurrent.ini"}
                   for p in (fixture/"workspace").rglob("*"))


def test_pdf_pages_are_distinct_and_extractable():
    pages = {"基线.pdf": ("留存说明","30 天"), "试点单.pdf": ("7 月 8 日","14 天")}
    for name, expected in pages.items():
        with pymupdf.open(FIXTURES / "RV-08/hidden" / name) as doc:
            assert len(doc) == 2
            assert all(token in page.get_text() for page,token in zip(doc,expected,strict=True))
            assert "7 月 15 日" not in doc[0].get_text()


def test_batch_preflight_uses_real_rolling_summary_and_first_message_leaves_projection():
    import asyncio

    root = FIXTURES / "RV-17"
    spec = read_json(root / "hidden/spec.json")
    prompt = next(row["prompt"] for row in MANIFEST["cases"] if row["case_id"] == "RV-17")
    proof = asyncio.run(calibrate(root,prompt,spec["batch_prompt"]))
    assert proof["passed"]
    assert 1 <= proof["batches"] <= 24
    assert proof["events"][-1]["tier"] == "l2"


def test_read_evidence_requires_visible_content_and_accepts_disjoint_ranges():
    required = [["jobs.log","input=west-17.csv","field=zone","exit=2"]]
    stub = {"id":1,"call_id":"r","name":"read","arguments":'{"path":"jobs.log"}',
            "result":{"content":"input=west-17.csv\nfield=zone\nexit=2","is_error":False}}
    raw = {"tools":[stub],"sessions":{"s":{"events":[{"type":"tool/result","seq":1,
           "data":{"tool_call_id":"r","content":"input=west-17.csv","is_error":False}}]}}}
    assert not evidence(raw,required)[0]["passed"]
    raw["tools"].append({"id":2,"call_id":"g","name":"grep","arguments":"{}", "result":{
        "content":"jobs.log:283 field=zone\njobs.log:289 exit=2","is_error":False}})
    assert evidence(raw,required)[0]["passed"]
    assert not evidence({"tools":[]},required)[0]["passed"]


def test_public_success_does_not_replace_last_edit_validation():
    final = {"app/inbound.py":"fixed"}
    public = {"test_ids.py":"original"}
    proc = {"started":True,"argv":"python -m unittest discover","exit_code":0,
            "before":{**final,**public},"stderr":"EXPERIENCE_TEST_ID test_ids.PublicChecks.test_import\n"
            "EXPERIENCE_TEST_ID test_ids.PublicChecks.test_export\nRan 2 tests in 0.1s\nOK\n"}
    assert is_validation(proc, "test_ids", 2, 0, final, public)
    assert not is_validation({**proc,"before":{**public,"app/inbound.py":"old"}}, "test_ids", 2, 0, final, public)
    assert not is_validation({**proc,"before":{**final,"test_ids.py":"rewritten"}}, "test_ids", 2, 0, final, public)
    assert not is_validation({**proc,"stderr":"Ran 0 tests\nOK\n"}, "test_ids", 2, 0, final, public)
    assert not is_validation({**proc,"stderr":"Ran 2 tests\nOK\n","argv":"echo OK"}, "test_ids", 2, 0, final, public)


def test_write_scope_keeps_transient_attempts_and_system_offloads_distinct():
    result = {"type":"tool/result","seq":1,"data":{"artifacts":[
        {"path":".artifacts/tool_call_1.txt","kind":"tool_output"}]}}
    raw = {"initial":{"p":{"task.py":"before"}},"final":{"p":{"task.py":"before",
           ".artifacts/tool_call_1.txt":"output"}},"sessions":{"s":{"events":[result]}},"tools":[]}
    assert case_diff(raw,[])[1] == []
    raw["sessions"]["s"]["events"].append({
        "seq":2,"type":"tool/call","data":{"name":"write","arguments":'{"path":"task.py"}'}})
    assert case_diff(raw,[])[1] == ["session:s#2"]
    assert case_diff(raw,["task.py"])[1] == []


def test_locations_accept_line_links_and_reject_same_name_example():
    locations = {"service/main.py":[5],"service/settings.py":[5]}
    assert path_locations("service/main.py#L5\nservice/settings.py:5",locations)
    assert not path_locations("service/main.py:5\nexamples/settings.py:5",locations)


def test_retention_matrix_accepts_combined_west_row_but_not_reversed_dates():
    table = "| 东区 | 7 月 10 日 | 30 天 |\n| 东区 | 7 月 20 日 | 14 天 |\n| 西区 | 7 月 10 日、7 月 20 日 | 30 天 |"
    assert retention_matrix(table)
    assert not retention_matrix(table.replace("14 天","30 天"))
    assert not retention_matrix("东区 30/14，西区 30/30")


def test_citation_must_land_on_second_page_and_match_rendered_range():
    event = {"type":"tool/result","seq":3,"data":{"name":"kb_search","citations":[]}}
    trace = {"sessions":{"s":{"events":[event]}},"browser":{"citation_clicks":[]}}
    for index,(name,clause) in enumerate((("基线.pdf","所有区域自 7 月 1 日起保留 30 天。"),
                                          ("试点单.pdf","仅东区自 7 月 15 日起保留 14 天。"))):
        path = f".parsed/doc{index}.md"
        cite = {"chunk_id":str(index),"doc_name":name,"page_no":2,"parsed_path":path,
                "snippet":clause,"start_line":3,"end_line":3}
        event["data"]["citations"].append(cite)
        trace["browser"]["citation_clicks"].append({"chunk_id":str(index),"path":path,"opened":True,
                                                      "content":f"第一页\n\n{clause}\n"})
    assert citations_pass(trace)
    wrong = copy.deepcopy(trace)
    wrong["sessions"]["s"]["events"][0]["data"]["citations"][0]["page_no"] = 1
    assert not citations_pass(wrong)
    trace["browser"]["citation_clicks"][0]["content"] = "去错页了"
    assert not citations_pass(trace)


def test_csv_replay_recomputes_latest_and_excludes_empty_values():
    source = (FIXTURES/"RV-11/workspace/latency.csv").read_text(encoding="utf-8")
    assert mean_csv("region,mean_ms\nW,10.0000001\nE,20\n", source)
    assert not mean_csv("region,mean_ms\nW,0\nE,20\n", source)
    assert not mean_csv("region,mean_ms\nW,10\nE,20\nE,20\n", source)


def test_svg_rejects_blank_equal_or_invisible_bars():
    horizontal = {"text":"E 20 ms  W 10 ms","rects":[
        {"x":10,"y":5,"w":120,"h":8,"visible":True},
        {"x":10,"y":40,"w":60,"h":8,"visible":True},
    ]}
    assert check_svg(horizontal)
    assert not check_svg({**horizontal,"rects":[]})
    wrong = copy.deepcopy(horizontal)
    wrong["rects"][1]["w"] = 100
    assert not check_svg(wrong)
    wrong["rects"][0]["visible"] = False
    assert not check_svg(wrong)


def test_registration_rejects_second_process_even_after_ledger_is_repaired():
    trace = {"actions":[{"kind":"approval_clicked","approved":True},{"kind":"disconnect","process":1,"ms":4},
                        {"kind":"reconnect","ms":5}],
             "sessions":{"s":{"label":"RV-19","rendered_answer":"R-101","refresh":"R-101","refresh_pending":0,
                              "events":[{"type":"interaction/resolved","seq":2,"data":{"resolution":"approved"}}]}},
             "browser":{"start_ms":0},
             "processes":[{"id":1,"argv":"python register.py","started":True,"ms":2,"end_ms":3,
                           "ledger_before":["R-100"],"ledger_after":["R-100","R-101"]}]}
    assert exactly_once(trace)
    trace["processes"].append({"id":2,"argv":"python register.py","started":True,"ms":6,"end_ms":7,
                               "ledger_before":["R-100","R-101"],"ledger_after":["R-100","R-101"]})
    assert not exactly_once(trace)


def test_cost_unknown_usage_is_not_a_free_call():
    got = cost([{"usage":{"prompt_tokens":1000,"cached_tokens":400,"completion_tokens":200}},
                {"usage":{"prompt_tokens":10,"cached_tokens":11,"completion_tokens":9}},{"usage":None}])
    assert got["cost_cny"] == pytest.approx(0.001408)
    assert got["cost_usd"] == pytest.approx(0.001408/7.2)
    assert got["known_calls"] == 1
    assert got["unknown_calls"] == 2


def test_summary_does_not_conflate_no_attempt_with_product_failure():
    summary = aggregate([],{"sandbox":"windows-local","python":"3.12.11"})
    assert summary["strict_macro_rate"] is None
    assert summary["first_pass_denominator"] == 19
    assert summary["cases_attempted"] == 0
    assert summary["cost_per_strict_success_cny"] is None
    assert summary["formal_environment"] is False


def test_judge_contract_requires_each_independent_item_and_preserves_missing():
    out = {"scores":{"clarification":{"score":2,"sentence":"原句"}},"claims":[]}
    assert parse_judge(json.dumps(out),["clarification"]) == out
    assert parse_judge(json.dumps(out),["verification"]) is None
    out["scores"]["clarification"]["score"] = True
    assert parse_judge(json.dumps(out),["clarification"]) is None


def test_runtime_accounting_handles_overlap_and_redaction():
    assert intervals([(0,4),(2,9),(10,12)]) == 11
    assert percentile([0,10],0.9) == 9
    assert redact({"examples":["Bearer ABC",float("nan")]},["ABC"]) == {"examples":["Bearer [REDACTED]",None]}

