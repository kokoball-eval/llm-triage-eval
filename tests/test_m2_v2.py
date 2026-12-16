"""(v1.7 M2 보완) 체크리스트 v2 판정, M2 직전 응답 복원, 기록에 덧붙이기, 채점 R7 — 가짜 모델, 모델 호출 없음."""

import json

import pytest

from conftest import NO_ALL
from triage_eval.config import LOGS, V16_DEV
from triage_eval.contracts import parse_response, replace_field
from triage_eval.evaluation import m2_run
from triage_eval.evaluation.performance import route_logs
from triage_eval.triage import boundary, checklist as m

C0_LOG = sorted((LOGS / "b2_v16" / "gemma4_12b").glob("run_dev_*.json"))[0]
C0P_LOG = sorted((LOGS / "v17_4" / "c0p").glob("run_dev_*.json"))[0]
NO7 = {**NO_ALL, "q7": "아니오"}
DEFECT = {"분류": "결함", "우선순위": "Major", "재현 정보": "충분", "발생 빈도": "항상"}
ASK = {"분류": "문의·건의", "우선순위": "해당 없음", "재현 정보": "충분", "발생 빈도": "미기재"}


def test_v1_assets_unchanged():
    """v1 은 지금 기준 구성 — 질문·스키마 지문이 C0 기록과 같아야 한다."""
    rc = json.loads(C0_LOG.read_text(encoding="utf-8"))["metadata"]["run_config"]
    assert m.assets_sha256() == rc["method_assets_sha256"]
    assert m.assets_sha256("v2") != rc["method_assets_sha256"]
    assert m.CHECKLIST_V2[:6] == m.CHECKLIST and "앱을 다시 실행" in m.Q7 and m.SCHEMA_V2["required"] == m.KEYS_V2


@pytest.mark.parametrize("pred, answers, up, flag", [
    (DEFECT, NO7, False, False),
    (DEFECT, {**NO7, "q7": "예"}, True, False),                                   # 반복 크래시 → 올림
    ({**DEFECT, "발생 빈도": "간헐적"}, {**NO7, "q7": "예"}, True, False),
    ({**DEFECT, "발생 빈도": "1회"}, {**NO7, "q7": "예"}, False, False),          # 1회면 Major
    ({**DEFECT, "발생 빈도": "미기재"}, {**NO7, "q7": "예"}, False, False),
    ({**DEFECT, "발생 빈도": "1회"}, {**NO7, "q7": "예", "q2": "예"}, True, False),  # 다른 예가 있으면 v1 과 같음
    ({**DEFECT, "재현 정보": "부족"}, {**NO7, "q7": "예"}, False, False),          # H-3a
    ({**DEFECT, "재현 정보": "부족"}, {**NO7, "q6": "서버 장애"}, True, False),    # H-1b
    ({**DEFECT, "우선순위": "Critical"}, {**NO7, "q7": "예"}, False, False),
    (ASK, NO7, False, False),
    (ASK, {**NO7, "q6": "민감한 텍스트"}, False, True),                            # 결함 아님 → R7, 응답은 그대로
    (ASK, {**NO7, "q7": "예"}, False, True),                                      # 빈도 미기재여도 보냄
    ({**ASK, "발생 빈도": "1회"}, {**NO7, "q7": "예"}, False, False),              # 7번만 예 + 1회만 뺌
    ({**ASK, "발생 빈도": "1회"}, {**NO7, "q7": "예", "q4": "예"}, False, True),
    (ASK, NO_ALL, False, False),                                                  # q7 답이 없으면 읽지 못한 것
])
def test_decide_v2(pred, answers, up, flag):
    assert m.decide_v2(pred, answers)[:2] == (up, flag)


def test_should_ask():
    assert m.should_ask(ASK) is False and m.should_ask(ASK, "v2") is True and m.should_ask(DEFECT) is True


@pytest.mark.parametrize("log_path", [C0_LOG, C0P_LOG])
def test_before_m2_restores_pre_checklist_text(log_path):
    """설계 의도 1 — 복원한 응답에 원 기록의 M2·폐기 확인 결과를 다시 적용하면 raw_response_text 와 같다."""
    recs = [r for r in json.loads(log_path.read_text(encoding="utf-8"))["results"] if r["success"]]
    changed = 0
    for r in recs:
        pre = m2_run.before_m2(r)
        assert [a["kind"] for a in pre["attempts"]] == [a["kind"] for a in r["attempts"] if a["kind"] in ("first", "retry")]
        text = m.apply_upgrade(pre["response_text"]) if r.get("critical_upgraded") else pre["response_text"]
        text = replace_field(text, "처리", "정보 요청 후 보류") if r.get("discard_held") else text
        assert text == r["raw_response_text"], r["eval_id"]
        changed += pre["response_text"] != r["raw_response_text"]
        assert not any(k in pre for k in ("critical_checked", "guardrail", "boundary_flagged"))
    assert changed == sum(bool(r.get("critical_upgraded") or r.get("discard_held")) for r in recs)


class M2Client:
    """체크리스트·폐기 확인·경계 질문에만 답한다. answer(프롬프트) → 체크리스트 JSON."""

    def __init__(self, answer, names=("gemma4:12b",), digest=None):
        self.answer, self.names, self.digest, self.calls = answer, names, digest, []

    def generate(self, model, prompt, options=None, think=None, keep_alive=None, format=None):
        if keep_alive == 0:
            return {}
        if "[Critical 확인 질문]" in prompt:
            self.calls.append(("m2", prompt, options, format))
            body = self.answer(prompt)
        elif "[경계 상황 확인 질문]" in prompt:
            body = json.dumps({q["key"]: "아니오" for q in boundary.load_questions()["questions"]}, ensure_ascii=False)
        elif "[확인 질문]" in prompt:
            body = json.dumps({"판정": "무관"}, ensure_ascii=False)
        else:   # 워밍업
            body = ""
        return {"response": body, "eval_count": 30, "eval_duration": 10**9, "load_duration": 0, "prompt_eval_count": 2000}

    def ps(self):
        return {"models": []}

    def list(self):
        return {"models": [{"model": n, "digest": self.digest or "6114515d63c1ff"} for n in self.names]}


def run(answer, tmp_path, m2="v2", log_path=C0_LOG, **kw):
    log = json.loads(log_path.read_text(encoding="utf-8"))
    client = M2Client(answer, **kw)
    out = m2_run.overlay(client, log, json.loads(V16_DEV.read_text(encoding="utf-8")), {"warnings": []}, "원 기록", m2)
    path = tmp_path / f"m2{m2}.json"
    path.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return log, out, path, client


def test_v2_asks_every_response_with_q7(tmp_path):
    log, out, _, client = run(lambda p: json.dumps(NO7, ensure_ascii=False), tmp_path)
    ok = [r for r in out["results"] if r["success"]]
    assert len(client.calls) == len(ok) and all(r["critical_checked"] for r in ok)
    assert all(m.Q7 in p and f == m.SCHEMA_V2 and o["num_predict"] == 96 for _, p, o, f in client.calls)
    assert [o["seed"] for _, _, o, _ in client.calls] == [r["seed"] for r in ok]
    assert not any(r.get("critical_flagged") or r.get("critical_upgraded") for r in ok)
    assert [r["eval_id"] for r in out["results"]] == [r["eval_id"] for r in log["results"]]
    o = out["metadata"]["run_config"]
    assert o["m2_overlay"]["m2"] == "v2" and o["method_assets_sha256"] == m.assets_sha256("v2")


def test_v1_asks_only_defects(tmp_path):
    _, out, _, client = run(lambda p: json.dumps(NO_ALL, ensure_ascii=False), tmp_path, m2="v1")
    asked = [r for r in out["results"] if r.get("critical_checked")]
    assert len(client.calls) == len(asked) and all(m.Q7 not in p and f == m.SCHEMA for _, p, _, f in client.calls)
    assert all(parse_response(m2_run.before_m2(r)["response_text"])["분류"] == "결함" for r in asked)


def test_v2_flag_sends_non_defects_to_human_without_editing(tmp_path):
    """결함이 아닌 응답에 예 → R7. 응답 글은 결함이 아니면 그대로, 채점 경로에서만 빠진다."""
    _, out, path, _ = run(lambda p: json.dumps({**NO7, "q6": "민감한 텍스트"}, ensure_ascii=False), tmp_path)
    flagged = [r for r in out["results"] if r.get("critical_flagged")]
    assert flagged and all(parse_response(m2_run.before_m2(r)["response_text"])["분류"] != "결함" for r in flagged)
    assert all(m2_run.before_m2(r)["response_text"] == r["raw_response_text"] for r in flagged)
    after = route_logs([path], V16_DEV)[0]
    assert after["all"]["rule_hits"]["R7"] == len(flagged)
    assert after["without"]["R7"]["auto"] >= after["all"]["auto"]


@pytest.mark.parametrize("names, digest, ok", [
    (("gemma4-12b-unsloth-base:latest",), None, True),     # 로컬 이름, 원 기록 digest 비어 있음 → 이름으로 확인
    (("gemma4-12b-v17-half:latest",), None, False),
])
def test_model_check_by_name_when_digest_empty(tmp_path, names, digest, ok):
    no = lambda p: json.dumps(NO7, ensure_ascii=False)  # noqa: E731
    if ok:
        run(no, tmp_path, log_path=C0P_LOG, names=names)
    else:
        with pytest.raises(SystemExit, match="Ollama 에 없습니다"):
            run(no, tmp_path, log_path=C0P_LOG, names=names)


def test_refuses_different_digest(tmp_path):
    with pytest.raises(SystemExit, match="digest"):
        run(lambda p: "{}", tmp_path, digest="다른digest00000")
