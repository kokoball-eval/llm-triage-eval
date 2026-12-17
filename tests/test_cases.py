"""(v1.7 3) 기준서 사례 주입 — 사례 묶음 검사(누수), BM25 검색, 사례 블록은 첫 생성에만, R6 실시간 = 덧붙이기(가짜 모델)."""

import json
from collections import Counter

import pytest

from conftest import FakeClient
from triage_eval.config import DEV_INPUTS, V17_3_CASES, V17_3_RETRIEVAL
from triage_eval.contracts import check_format
from triage_eval.evaluation import boundary_run, runner
from triage_eval.triage import boundary, cases

CASES = cases.load_cases()
INDEX = cases.build_index(CASES)
NO = {q["key"]: "아니오" for q in boundary.load_questions()["questions"]}


def test_committed_cases_follow_plan_composition():
    """계획 §2.1 — 48건, 트랙 A 30·B 18, 우선순위 분포, 처리 6가지 모두 2건 이상."""
    assert len(CASES) == 48 and Counter(c["track"] for c in CASES) == {"A": 30, "B": 18}
    assert Counter(c["labels"]["우선순위"][0] for c in CASES) == {
        "Critical": 10, "Major": 10, "Minor": 8, "Trivial": 6, "해당 없음": 10, "판단보류": 4}
    assert min(Counter(c["labels"]["처리"][0] for c in CASES).values()) >= 2
    assert sum(c["provenance"]["labels"] == "검토자 블라인드 라벨" for c in CASES) == 12


def write_against(tmp_path, items):
    p = tmp_path / "against.json"
    p.write_text(json.dumps({"items": items}, ensure_ascii=False), encoding="utf-8")
    return {"시험 세트": p}


def other(title, body, group="G1-X"):
    return {"id": "X1", "group": group, "input": {"title": title, "body": body}}


@pytest.mark.parametrize("make, msg", [
    (lambda c: other("전혀 다른 글", "아무 관련 없는 본문입니다", group=c["group"]), "묶음 번호"),
    (lambda c: other(c["input"]["title"] + "!!", " " + c["input"]["body"]), "정규화 본문"),
    (lambda c: other(c["input"]["title"], c["input"]["body"][:-12] + " 그리고 덧붙인 말"), "비슷한 문장"),
])
def test_leak_check_stops(tmp_path, make, msg):
    """설계 의도 1 — 번호·정규화 해시·비슷한 문장 중 하나라도 겹치면 멈추고, 상대 글은 내지 않는다."""
    with pytest.raises(ValueError, match=msg) as e:
        cases.load_cases(against=write_against(tmp_path, [make(CASES[0])]))
    assert CASES[0]["input"]["body"][:20] not in str(e.value)


def test_bad_label_and_settings_rejected(tmp_path):
    data = json.loads(V17_3_CASES.read_text(encoding="utf-8"))
    data["items"][0]["labels"]["처리"] = ["바로 수정"]
    bad = tmp_path / "c.json"
    bad.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="바로 수정"):
        cases.load_cases(bad)
    s = tmp_path / "s.toml"
    s.write_text(V17_3_RETRIEVAL.read_text(encoding="utf-8").replace("b = 0.75", "b = 0.75\ntop = 9"), encoding="utf-8")
    with pytest.raises(ValueError, match="모르는 키"):
        cases.load_settings(s)


def test_search_finds_itself_and_stays_in_track():
    """설계 의도 2 — 사례 자신으로 물으면 자신이 1등, 결과는 모두 같은 트랙."""
    for c in CASES:
        found = cases.search(INDEX, c, 4)
        assert found[0]["id"] == c["id"] and {f["track"] for f in found} == {c["track"]}


def test_search_tie_breaks_by_id():
    twins = [{**CASES[0], "id": i, "group": f"K-{i}"} for i in ("K99", "K98")]
    ix = cases.build_index(twins)
    assert [c["id"] for c in cases.search(ix, CASES[0], 2)] == ["K98", "K99"]


def test_case_answers_are_strict_eight_fields_without_free_text():
    """설계 의도 3 — 정답 8칸은 형식을 지키고 요약은 제목 한 줄, 누락 칸은 7-a 양식뿐이다."""
    for c in CASES:
        text = cases.answer_text(c, INDEX["ticket"])
        assert check_format(text)["strict_pass"], c["id"]
        assert f"[요약]: {' '.join(c['input']['title'].split())}" in text
        assert text.splitlines()[-1] in ("[누락 정보 및 권장 조치]: 없음",) or "자동 안내: " in text.splitlines()[-1]


class CaseClient(FakeClient):
    """경계 질문에 JSON 으로 답하고, 호출마다 (종류, 프롬프트, 옵션)을 남긴다."""

    def __init__(self, boundary_answer=None, **kw):
        super().__init__(**kw)
        self.calls, self.boundary_answer = [], boundary_answer or NO

    def generate(self, model, prompt, options=None, think=None, keep_alive=None, format=None):
        if keep_alive == 0:
            return {}
        if "[경계 상황 확인 질문]" in prompt:
            self.calls.append(("boundary", prompt, options))
            return {"response": json.dumps(self.boundary_answer, ensure_ascii=False), "eval_count": 30,
                    "eval_duration": 10**8, "load_duration": 0, "prompt_eval_count": 2000}
        kind = "check" if format else ("warmup" if prompt.endswith("워밍업 입력") else "first")
        self.calls.append((kind, prompt, options))
        return super().generate(model, prompt, options, think, keep_alive, format)


@pytest.fixture
def run_cases(monkeypatch, tmp_path):
    def _run(args=(), **kw):
        client = CaseClient(**kw)
        monkeypatch.setattr(runner.llm, "client", lambda model: client)
        monkeypatch.setattr(runner, "snapshot", lambda c: {"warnings": [], "notes": []})
        assert runner.main(["--seed", "1", "--out-dir", str(tmp_path), *args]) == 0
        (log,) = tmp_path.glob("run_*.json")
        data = json.loads(log.read_text(encoding="utf-8"))
        log.unlink()
        return data, client
    return _run


def test_examples_only_in_first_generation(run_cases):
    """pipeline 설계 의도 8 — 사례 블록은 첫 생성에만, 재요청·M2·폐기 확인 프롬프트에는 없다."""
    log, client = run_cases(("--cases", "2"))
    firsts = [p for k, p, _ in client.calls if k == "first"]
    assert firsts and all(p.count("(사례 정답)") == 2 for p in firsts)
    assert all("[참고 사례]" not in p for k, p, _ in client.calls if k != "first")
    assert all(len(r["case_ids"]) == 2 and r["case_ids"][0].startswith("K") for r in log["results"])
    assert log["metadata"]["run_config"]["cases"]["k"] == 2


def test_without_flags_prompt_unchanged(run_cases):
    log, client = run_cases()
    assert all("[참고 사례]" not in p for _, p, _ in client.calls)
    assert all("case_ids" not in r and "boundary" not in r for r in log["results"])
    assert "cases" not in log["metadata"]["run_config"] and "boundary" not in log["metadata"]["run_config"]


def test_live_boundary_matches_overlay(run_cases):
    """pipeline 설계 의도 9 — 실시간 경계 질문과 덧붙이기(triage-boundary)가 같은 응답에 같은 프롬프트·옵션으로 묻고 같은 결정을 낸다."""
    yes = {**NO, "pb4": "예"}
    live, client = run_cases(("--boundary",), boundary_answer=yes)
    asked = [r for r in live["results"] if "boundary" in r]
    assert asked and all(r["boundary_flagged"] for r in asked)
    live_calls = [(p, o) for k, p, o in client.calls if k == "boundary"]
    plain = {**live, "results": [{k: v for k, v in r.items() if k not in ("boundary", "boundary_flagged")}
                                 for r in live["results"]]}
    dataset = json.loads(DEV_INPUTS.read_text(encoding="utf-8"))
    over_client = CaseClient(boundary_answer=yes)
    out = boundary_run.overlay(over_client, plain, dataset, {"warnings": []}, "실시간 기록")
    assert [(p, o) for k, p, o in over_client.calls if k == "boundary"] == live_calls
    assert [r.get("boundary_flagged") for r in out["results"]] == [r.get("boundary_flagged") for r in live["results"]]
