"""(v1.7 2-1) 첫 생성에만 생각 켜기 시험 — 가짜 모델로 실행한다(pipeline 설계 의도 7, runner 설계 의도 9)."""

import json

import pytest

from conftest import FakeClient
from triage_eval.config import OPTIONS, THINK, THINK_NUM_PREDICT
from triage_eval.evaluation import runner

THOUGHT = "생각: 결제 후 재화 미지급이면 Critical"


class ThinkClient(FakeClient):
    """호출마다 (종류, think, num_predict) 를 기록한다. 생각을 켠 호출에는 생각 글과 512를 넘는 토큰 수를 돌려준다."""

    def __init__(self, tokens=600, **kw):
        super().__init__(**kw)
        self.calls, self.tokens = [], tokens

    def generate(self, model, prompt, options=None, think=None, keep_alive=None, format=None):
        r = super().generate(model, prompt, options, think, keep_alive, format)
        if keep_alive == 0:
            return r
        kind = "check" if format else ("warmup" if prompt.endswith("워밍업 입력") else "first")
        self.calls.append((kind, think, (options or {}).get("num_predict")))
        return {**r, "thinking": THOUGHT, "eval_count": self.tokens} if think else r


@pytest.fixture
def run_think(monkeypatch, tmp_path):
    def _run(args=(), **kw):
        client = ThinkClient(**kw)
        monkeypatch.setattr(runner.llm, "client", lambda model: client)
        monkeypatch.setattr(runner, "snapshot", lambda c: {"warnings": [], "notes": []})
        assert runner.main(["--seed", "1", "--out-dir", str(tmp_path), *args]) == 0
        (log,) = tmp_path.glob("run_*.json")
        data = json.loads(log.read_text(encoding="utf-8"))
        log.unlink()
        return data, client
    return _run


def test_without_think_nothing_changes(run_think):
    """--think 없이는 모든 호출이 프로필 값(생각 끔)·기존 상한이고 기록에 생각 칸이 없다."""
    log, client = run_think()
    assert {t for _, t, _ in client.calls} == {THINK}
    assert {n for k, _, n in client.calls if k == "first"} == {OPTIONS["num_predict"]}
    assert "first_think" not in log["metadata"]["run_config"]
    assert all("thinking" not in a for r in log["results"] for a in r["attempts"])
    assert all("thinking" not in r for r in log["results"] + log["warmup_runs"])


def test_think_only_on_first_generation(run_think):
    """--think 면 첫 생성에만 think=True·상한 2048, 워밍업·M2·재요청·폐기 확인은 그대로다."""
    log, client = run_think(("--think",))
    first = [c for c in client.calls if c[0] == "first"]
    assert first and set(first) == {("first", True, THINK_NUM_PREDICT)}
    assert all(t == THINK and n != THINK_NUM_PREDICT for k, t, n in client.calls if k != "first")
    assert any(k == "check" for k, _, _ in client.calls)   # M2 확인 질문이 실제로 불렸다
    assert log["metadata"]["run_config"]["first_think"] == {"think": True, "num_predict": THINK_NUM_PREDICT}
    assert log["metadata"]["run_config"]["options"] == OPTIONS   # 공통 옵션 자체는 그대로


def test_thinking_kept_out_of_answer(run_think):
    """생각 글은 첫 시도 기록에만 남고 8칸 응답 글·다른 시도에는 섞이지 않는다."""
    log, _ = run_think(("--think",))
    for r in log["results"]:
        assert r["attempts"][0]["thinking"] == THOUGHT
        assert all("thinking" not in a for a in r["attempts"][1:]) and "thinking" not in r
        assert THOUGHT not in r["response_text"] and THOUGHT not in r["raw_response_text"]


def test_cap_judged_against_first_generation_cap(run_think):
    """상한 판정은 첫 생성 상한(2048) 기준 — 생각을 켜서 512를 넘은 토큰 수는 상한에 걸린 것이 아니다."""
    log, _ = run_think(("--think",))
    assert all(r["eval_count"] == 600 and not r["hit_num_predict"] for r in log["results"])


def test_retry_keeps_profile_think_and_its_cap(run_think):
    """첫 생성이 허용 값을 어겨 칸 재요청이 붙어도, 재요청은 생각 끔·재요청 상한(256) 그대로다(독립 검토 지적)."""
    from triage_eval.triage.pipeline import RETRY_POLICY
    log, client = run_think(("--think",), override={"A01": {"우선순위": "중소"}})
    assert sum(bool(r.get("retried")) for r in log["results"]) == 2   # A01 × 2회
    retries = [c for c in client.calls if c[2] == RETRY_POLICY["num_predict"]]
    assert len(retries) == 2 and all(t == THINK for _, t, _ in retries)


def test_cap_hit_at_first_generation_cap(run_think):
    """첫 생성 토큰이 2048 이상이면 상한에 걸린 것으로 센다."""
    log, _ = run_think(("--think",), tokens=THINK_NUM_PREDICT)
    assert all(r["hit_num_predict"] for r in log["results"])
