"""(v1.7 1-a-②) 경계 유형 확인 질문 — 질문 파일 검사, 묻는 대상, R6 판정, 기록에 덧붙이기(가짜 모델, 모델 호출 없음)."""

import json

import pytest

from triage_eval.config import V16_BASELINE_DIR, V16_DEV, V17_1A2_QUESTIONS
from triage_eval.evaluation import boundary_run
from triage_eval.evaluation.performance import route_logs
from triage_eval.triage import boundary

QS = boundary.load_questions()
KEYS = [q["key"] for q in QS["questions"]]
LOG = sorted(V16_BASELINE_DIR.glob("*.json"))[0]


@pytest.mark.parametrize("old, new, msg", [
    ('일방적 사냥)"', '일방적 사냥 장면)"', "기준서에 글자 그대로 없는"),
    ('clause = "P-B6"', 'clause = "P-B5"', "P-B5"),
    ('key = "pb6"', 'key = "pb4"', "겹친 키"),
    ('num_predict = 96', 'num_predict = 96\nthink = true', "모르는 키"),
    ('"CS 응대", ', '"CS", ', "처리 값이 아님"),
])
def test_load_questions_rejects_bad_files(tmp_path, old, new, msg):
    text = V17_1A2_QUESTIONS.read_text(encoding="utf-8")
    assert text.count(old) == 1
    bad = tmp_path / "q.toml"
    bad.write_text(text.replace(old, new), encoding="utf-8")
    with pytest.raises(ValueError, match=msg):
        boundary.load_questions(bad)


def test_questions_are_guideline_text_without_pb5():
    assert [q["clause"] for q in QS["questions"]] == ["P-B1", "P-B2", "P-B3", "P-B4", "P-B6"]
    assert QS["ask"]["num_predict"] == 96


@pytest.mark.parametrize("answers, hit", [
    ({k: "아니오" for k in KEYS}, False),
    ({**{k: "아니오" for k in KEYS}, "pb4": "예"}, True),
    ({k: "아니오" for k in KEYS[:-1]}, True),          # 답이 모자람 → 사람에게(fail-closed)
    ({}, True),
    ({**{k: "아니오" for k in KEYS}, "pb1": "모름"}, True),
])
def test_flagged(answers, hit):
    assert boundary.flagged(answers, QS) is hit


@pytest.mark.parametrize("act, auto, ask", [
    ("개발 배정", True, True), ("CS 응대", True, True), ("폐기", True, True),
    ("등록(재현 대기)", True, False), ("개발 배정", False, False),
])
def test_should_ask_only_auto_closing(act, auto, ask):
    assert boundary.should_ask({"처리": act}, auto, QS) is ask


class BoundaryClient:
    """질문에만 답한다. 원 기록과 같은 digest 를 돌려준다. answer(item 프롬프트) → JSON 문자열 또는 예외."""

    def __init__(self, answer, digest="845dbda0ea48"):
        self.answer, self.digest, self.calls = answer, digest, []

    def generate(self, model, prompt, options=None, think=None, keep_alive=None, format=None):
        if keep_alive == 0:
            return {}
        if "[경계 상황 확인 질문]" not in prompt:   # 워밍업
            return {"response": "", "eval_count": 1, "eval_duration": 10**6, "load_duration": 0}
        self.calls.append((options, format))
        return {"response": self.answer(prompt), "eval_count": 30, "eval_duration": 10**9, "load_duration": 0,
                "prompt_eval_count": 2000}

    def ps(self):
        return {"models": []}

    def list(self):
        return {"models": [{"model": "qwen2.5:7b", "digest": self.digest}]}


def run_overlay(answer, tmp_path, **kw):
    log = json.loads(LOG.read_text(encoding="utf-8"))
    dataset = json.loads(V16_DEV.read_text(encoding="utf-8"))
    client = BoundaryClient(answer, **kw)
    out = boundary_run.overlay(client, log, dataset, {"warnings": []}, "원 기록")
    path = tmp_path / "boundary.json"
    path.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    run_overlay.client = client
    return log, out, path


def test_all_no_keeps_routes_and_answers(tmp_path):
    """모두 아니오면 경로가 질문 전과 같고, 응답 글은 그대로이며 지연에 질문 시간이 더해진다."""
    no = json.dumps({k: "아니오" for k in KEYS}, ensure_ascii=False)
    log, out, path = run_overlay(lambda p: no, tmp_path)
    asked = [r for r in out["results"] if "boundary" in r]
    assert asked and not any(r["boundary_flagged"] for r in asked)
    assert [r["response_text"] for r in out["results"]] == [r["response_text"] for r in log["results"]]
    assert all(r["elapsed_sec"] >= r["elapsed_sec_before_boundary"] for r in asked)
    before, after = route_logs([LOG], V16_DEV)[0], route_logs([path], V16_DEV)[0]
    assert after["all"]["auto"] == before["all"]["auto"] and "R6" not in after["all"]["rule_hits"]
    assert out["metadata"]["run_config"]["boundary_overlay"]["asked"] == len(asked)


def test_asks_only_auto_closing_with_seed_and_cap(tmp_path):
    """묻는 대상은 1-a 자동 처리 + 개발 배정·CS 응대·폐기뿐이고, 그 회차의 seed 와 상한 96으로 부른다."""
    no = json.dumps({k: "아니오" for k in KEYS}, ensure_ascii=False)
    _, out, path = run_overlay(lambda p: no, tmp_path)
    before = route_logs([LOG], V16_DEV)[0]
    asked = [r for r in out["results"] if "boundary" in r]
    calls = run_overlay.client.calls
    assert len(asked) == len(calls)
    assert [o["seed"] for o, _ in calls] == [r["seed"] for r in asked]
    assert all(o["num_predict"] == 96 and f == boundary.schema(QS) for o, f in calls)
    from triage_eval.contracts import parse_response
    assert all(parse_response(r["response_text"])["처리"] in QS["ask"]["actions"] for r in asked)
    assert len(asked) <= before["all"]["auto"]


def test_yes_or_failure_goes_to_human(tmp_path):
    """예 하나, 또는 호출 실패면 R6 로 사람에게 간다. 질문한 응답은 모두 자동 처리에서 빠진다."""
    def boom(prompt):
        raise RuntimeError("연결 끊김")
    for answer in (lambda p: json.dumps({**{k: "아니오" for k in KEYS}, "pb2": "예"}, ensure_ascii=False), boom):
        _, out, path = run_overlay(answer, tmp_path)
        asked = [r for r in out["results"] if "boundary" in r]
        assert asked and all(r["boundary_flagged"] for r in asked)
        before, after = route_logs([LOG], V16_DEV)[0], route_logs([path], V16_DEV)[0]
        assert after["all"]["auto"] == before["all"]["auto"] - len(asked)
        assert after["all"]["rule_hits"]["R6"] == len(asked)
        assert after["without"]["R6"]["auto"] == before["all"]["auto"]


def test_refuses_different_model_digest(tmp_path):
    with pytest.raises(SystemExit, match="digest"):
        run_overlay(lambda p: "{}", tmp_path, digest="다른digest")
