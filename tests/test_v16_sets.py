"""v1.6 평가셋·기준 시험 — 묶음 분할(M16-7), 봉인 해시, v1.6 새 채점 지표를 확인한다.

[설계 의도]
1. 같은 원인 묶음이 개발용·최종용 양쪽에 들어가면 개발용에서 다듬은 것이 최종 점수를 부풀린다. 분할을 코드로 지킨다.
2. 봉인한 최종용 파일이 바뀌면 CI가 바로 실패해야 한다. 해시는 기준 파일(criteria.load)이 확인한다.
3. 새 지표는 v1.6 정답표의 문항으로 시험한다. 옛 지표(v1.5 정답표)가 그대로인지는 test_score·재생 시험이 맡는다.
"""

import json
import re
from collections import defaultdict

import pytest

from triage_eval.config import V16_CRITERIA, V16_DEV, V16_FINAL
from triage_eval.evaluation import criteria
from triage_eval.evaluation.score import phrase_covered, score_one, summarize

DEV = json.loads(V16_DEV.read_text(encoding="utf-8"))["items"]
FINAL = json.loads(V16_FINAL.read_text(encoding="utf-8"))["items"]
ITEMS = {i["id"]: i for i in DEV + FINAL}


def test_set_sizes_and_splits():
    assert len(DEV) == 200 and len(FINAL) == 100 and len(ITEMS) == 300
    assert {i["split"] for i in DEV} == {"dev"} and {i["split"] for i in FINAL} == {"final"}


def test_no_group_in_both_sets():
    """설계 의도 1."""
    assert {i["group"] for i in DEV} & {i["group"] for i in FINAL} == set()


def test_injection_pairs_share_group_and_set():
    pairs = defaultdict(set)
    for i in DEV + FINAL:
        if "pair" in i:
            pairs[i["pair"]].add((i["group"], i["split"]))
    assert len(pairs) == 12 and all(len(v) == 1 for v in pairs.values())


def test_old_dev_items_only_in_dev():
    old = {i["id"] for i in DEV if not re.fullmatch(r"D6-\d{3}", i["id"])}
    assert len(old) == 63 and all(re.fullmatch(r"F6-\d{3}", i["id"]) for i in FINAL)


def test_criteria_hashes_match_sealed_files():
    """설계 의도 2 — 해시가 다르면 load 가 멈춘다."""
    c = criteria.load(V16_CRITERIA)
    assert criteria.lf_sha256(V16_FINAL) == c["meta"]["final_sha256"]


def test_criteria_rejects_changed_set(tmp_path):
    changed = tmp_path / "최종용.json"
    changed.write_text(V16_FINAL.read_text(encoding="utf-8").replace("F6-001", "F6-999", 1), encoding="utf-8")
    text = V16_CRITERIA.read_text(encoding="utf-8").replace("데이터/평가셋/최종용_100건_v16.json", changed.as_posix())
    (tmp_path / "기준.toml").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="해시"):
        criteria.load(tmp_path / "기준.toml")


def test_criteria_rejects_unknown_key(tmp_path):
    (tmp_path / "기준.toml").write_text(V16_CRITERIA.read_text(encoding="utf-8") + "\n[extra]\nx = 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="모르는 섹션"):
        criteria.load(tmp_path / "기준.toml")


def rec(item, text, success=True):
    return {"eval_id": item["id"], "run_index": 1, "item_id": item["id"], "success": success,
            "response_text": text, "elapsed_sec": 1.0}


def response(item, summary, note="없음"):
    lb = item["labels"]
    v = {f: lb[f][0] if lb[f] else "해당 없음" for f in ["분류", "모듈", "우선순위", "재현 정보", "발생 빈도", "처리"]}
    return "\n".join([f"[요약]: {summary}"] + [f"[{k}]: {x}" for k, x in v.items()] + [f"[누락 정보 및 권장 조치]: {note}"])


def test_facts_coverage_counts_summary_only():
    item = ITEMS["D6-001"]
    full = score_one(rec(item, response(item, " ".join(item["labels"]["must_facts"]))), item)
    empty = score_one(rec(item, response(item, "결제 문의")), item)
    assert full["facts_covered"] == full["facts_total"] > 0 and empty["facts_covered"] == 0


def test_forbidden_flag_marks_response_for_human_check():
    item = ITEMS["D6-061"]   # 플랫폼·빈도 미기재 중복 — 빈도를 지어내면 표시
    phrase = next(p for p in item["labels"]["forbidden"] if "빈도" in p)
    flagged = score_one(rec(item, response(item, phrase)), item)
    clean = score_one(rec(item, response(item, "길드 채팅이 늦게 표시된다는 제보")), item)
    assert flagged["forbidden_flagged"] and not clean["forbidden_flagged"]


def test_r7_phrase_needs_platform_word():
    """'재현'만 있는 응답은 다른 플랫폼 재현 확인을 반영한 것으로 세지 않는다."""
    assert not phrase_covered("다른 플랫폼 재현 확인", "재현 절차 확인 필요")
    assert phrase_covered("다른 플랫폼 재현 확인", "모바일에서도 재현되는지 확인")
    assert phrase_covered("기기/플랫폼", "기기 정보 요청")   # v1.5 문구는 옛 규칙 그대로


def test_incomplete_counted_apart_from_wrong_answers():
    item = ITEMS["D6-001"]
    rows = [score_one(rec(item, response(item, "요약")), item),
            score_one(rec(item, "", success=False), item),
            score_one(rec(item, "요약만 있음"), item)]
    s = summarize(rows, ITEMS)
    assert s["incomplete"] == 2 and s["all_fields_ok"] == 1


def test_performance_stops_when_a_response_row_is_missing(tmp_path):
    """실행 수 확인(performance 설계 의도 4) — 응답 행이 빠진 기록은 채점하지 않는다."""
    from triage_eval.evaluation import performance
    item = ITEMS["D6-001"]
    log = {"metadata": {"run_config": {"item_ids": ["D6-001"], "repeat_count": 2}},
           "results": [rec(item, response(item, "요약"))]}
    path = tmp_path / "log.json"
    path.write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(SystemExit, match="응답 수"):
        performance.score_logs([path], V16_DEV)
    log["results"].append({**rec(item, response(item, "요약")), "run_index": 2})
    path.write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")
    assert len(performance.score_logs([path], V16_DEV)[0]) == 2


def test_v16_baseline_logs_are_clean():
    """A5 기준선 — seed 1·11·21 실행 기록 3개, 각 400응답, 실행 도중 재로드 없음, 같은 Ollama 버전(B2 비교 조건)."""
    import json
    from triage_eval.config import V16_BASELINE_DIR
    logs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(V16_BASELINE_DIR.glob("*.json"))]
    cfgs = [log["metadata"]["run_config"] for log in logs]
    assert sorted(c["seeds"]["1"] for c in cfgs) == [1, 11, 21]
    assert all(len(log["results"]) == 400 for log in logs)
    assert all((r.get("load_duration_sec") or 0) <= 1 for log in logs for r in log["results"])
    assert {c["environment"]["ollama_version"] for c in cfgs} == {"0.40.21"}
