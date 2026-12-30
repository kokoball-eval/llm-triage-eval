"""평가셋 실행기(evaluation/runner.py)와 성능표(evaluation/performance.py) 시험 — 가짜 모델로 실행한다."""

import glob
import json

import pytest

from conftest import FakeClient
from triage_eval.config import BASELINE_DIR, DEV_INPUTS, FINAL_RUNS_DIR, FINAL_SET, REFERENCE_DIR
from triage_eval.evaluation import gate as g
from triage_eval.evaluation import performance, runner


class UnloadRecordingClient(FakeClient):
    """모델을 내리는 호출(keep_alive=0)과 일반 호출의 순서를 기록한다."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.calls = []

    def generate(self, model, prompt, options=None, think=None, keep_alive=None, format=None):
        self.calls.append("unload" if keep_alive == 0 else "generate")
        assert keep_alive == 0 or think is False   # config.THINK
        return super().generate(model, prompt, options, think, keep_alive, format)


@pytest.fixture
def run_fake(monkeypatch, tmp_path):
    def _run(client=None, args=()):
        client = client or FakeClient()
        monkeypatch.setattr(runner.llm, "client", lambda model: client)
        monkeypatch.setattr(runner, "snapshot", lambda c: {"warnings": [], "notes": []})
        assert runner.main(["--seed", "1", "--out-dir", str(tmp_path), *args]) == 0
        (log,) = tmp_path.glob("run_*.json")
        return json.loads(log.read_text(encoding="utf-8")), log
    return _run


def test_final_split_needs_final_flag():
    """설계 의도 1 — 최종 평가용 문항은 --final 없이 실행되지 않는다(모델을 부르기 전에 막힌다)."""
    assert runner.blocked_split("final", final=False) and runner.blocked_split("all", final=False)
    assert runner.blocked_split("final", final=True) is None and runner.blocked_split("dev", final=False) is None
    assert runner.main(["--split", "final"]) == 2


def test_seed_per_run():
    assert runner.options_for(1, 2)["seed"] == 2 and "seed" not in runner.OPTIONS


def test_run_writes_log_comparable_with_gate_baseline(run_fake):
    """새 실행기가 남기는 실행 조건이 게이트 기준선과 같은 값이어야 기준선과 비교할 수 있다 (설계 의도 5)."""
    log, _ = run_fake()
    cfg = log["metadata"]["run_config"]
    base = json.loads((BASELINE_DIR / "v14_dev_m2_seed1_baseline.json").read_text(encoding="utf-8"))
    base_cfg = base["metadata"]["run_config"]
    for key, _label in g.SAME_DATA + g.CHANGE_NOTES:
        assert cfg.get(key) == base_cfg.get(key), key   # 게이트와 같은 비교 — 켠 단계만 적히는 칸은 둘 다 없어야 같다
    assert cfg["seeds"] == base_cfg["seeds"] == {"1": 1, "2": 2}
    assert not {"m2", "boundary", "discard_fix_policy"} & set(cfg)   # 설계 의도 13 — 옵션을 주지 않으면 더한 단계가 없다
    assert len(log["results"]) == 126 and all(r["split"] == "dev" for r in log["results"])


def test_run_unloads_model_before_and_after(run_fake):
    """설계 의도 2 — 시작 전과 마지막 응답 뒤에 모델을 내린다."""
    client = UnloadRecordingClient()
    run_fake(client)
    assert client.calls[0] == "unload" and client.calls[-1] == "unload"
    assert client.calls.count("unload") == 2


class FaultyClient(FakeClient):
    """한 단계의 호출에만 이상을 심는다. 나머지는 로드 시간이 딱 1.0초(재적재 아님)이고, 워밍업은 모델을 올리느라 9초가 걸린다."""

    def __init__(self, stage=None, fault=None, **kw):
        super().__init__(**kw)
        self.stage, self.fault, self.hit = stage, fault, 0

    def generate(self, model, prompt, options=None, think=None, keep_alive=None, format=None):
        answer = super().generate(model, prompt, options, think, keep_alive, format)
        if keep_alive == 0:
            return answer
        if prompt.endswith("워밍업 입력"):
            return {**answer, "load_duration": 9 * 10**9}
        stage = ("first" if format is None else "critical_check" if "[Critical 확인 질문]" in prompt else
                 "boundary" if "[경계 상황 확인 질문]" in prompt else "discard" if set(format["properties"]) == {"판정"} else "retry")
        answer["load_duration"] = 10**9
        if stage != self.stage:
            return answer
        self.hit += 1
        if self.fault == "failed":
            raise RuntimeError("호출 실패")
        return {**answer, **{"reloaded": {"load_duration": 1_001_000_000}, "load_none": {"load_duration": None},
                             "thinking": {"thinking": "생각"}}[self.fault]}


# A16 은 무관인데 폐기가 아니라 0-a2 질문을, A17 은 폐기 확인을, S01 은 우선순위가 허용 값이 아니어서 재요청을 부른다
AUDIT_ITEMS = {"A16": {"처리": "CS 응대"}, "A17": {}, "S01": {"우선순위": "높음"}, "B06": {}}


def audited(stage=None, fault=None):
    data = json.loads(DEV_INPUTS.read_text(encoding="utf-8"))
    data["items"] = [i for i in data["items"] if i["id"] in AUDIT_ITEMS]
    client = FaultyClient(stage, fault, override=AUDIT_ITEMS)
    log = runner.run(client, data, "dev", 1, 2, {}, boundary=True, m2="v4", fix=runner.fix_tables())
    return client, log["metadata"]["subcall_audit"], log["results"]


def test_audit_counts_every_call_in_the_main_loop():
    """설계 의도 14 — 센 호출 수가 문항별 기록에 남은 호출 수와 같다. 로드 시간이 딱 1.0초인 호출과 워밍업(9초)은 재적재가 아니다."""
    _, audit, results = audited()
    kinds = [a["kind"] for r in results for a in r["attempts"]] + ["boundary" for r in results if "boundary" in r]
    assert set(kinds) == {"first", "retry", "critical_check", "discard_check", "discard_fix", "boundary"}
    assert audit == {"calls": len(kinds), "failed": 0, "reloaded": 0, "load_none": 0, "thinking": 0}


@pytest.mark.parametrize("fault", ["failed", "reloaded", "load_none", "thinking"])
@pytest.mark.parametrize("stage", ["first", "retry", "critical_check", "discard", "boundary"])
def test_audit_catches_a_fault_in_each_stage(stage, fault):
    """설계 의도 14 — 어느 단계에서 생긴 이상이든 그 칸에만, 생긴 수만큼 잡힌다. 실패해도 실행은 끝까지 간다."""
    client, audit, results = audited(stage, fault)
    assert client.hit > 0 and len(results) == 2 * len(AUDIT_ITEMS)
    assert {k: v for k, v in audit.items() if v and k != "calls"} == {fault: client.hit}


def test_run_then_score_end_to_end(run_fake):
    """가짜 모델이 v1.4 정답 라벨로 답하면, 같은 라벨로 채점한 성능표가 만점이고 위험 누락이 없다."""
    _, path = run_fake()
    rows, s = performance.score_logs([path], DEV_INPUTS)
    assert s["n"] == 126 and s["all_fields_ok"] == 126
    assert s["risk_miss"] == {"X-1": 0, "X-2": 0, "X-3": 0}


def test_performance_reproduces_final_run_scoring():
    """새 최종 평가용 세트 실행(360응답)의 응답별 채점이 9단계 판정 때와 같다 — 위험 누락·칸 정답·날조 탐지."""
    logs = sorted(glob.glob(str(FINAL_RUNS_DIR / "*.json")))
    rows, s = performance.score_logs(logs, FINAL_SET)
    old = {(r["seed"], r["item_id"], r["run"]): r
           for r in json.loads((REFERENCE_DIR / "최종용_채점_v15.json").read_text(encoding="utf-8"))["rows"]}
    assert len(rows) == len(old) == 360
    for r in rows:
        o = old[(r["seed"], r["item_id"], r["run_index"])]
        assert r["risk_miss"] == o["risk_miss"]
        assert {f: r["fields"][f]["ok"] for f in o["fields_ok"]} == o["fields_ok"]
        assert r["hallucinated"] == o["hallucinated_detector"]
    assert s["risk_miss"] == {"X-1": 19, "X-2": 0, "X-3": 15} and s["hallucinated"] == 0


def test_performance_refuses_labels_without_the_item():
    """설계 의도 3 — 다른 평가셋의 정답표로 채점하지 않는다."""
    with pytest.raises(SystemExit):
        performance.score_logs([BASELINE_DIR / "v14_dev_m2_seed1_baseline.json"],
                               FINAL_SET)


def test_missing_dataset_file_is_reported(capsys):
    assert runner.main(["--dataset", "v14"]) == 2
    assert "평가셋 파일이 없습니다" in capsys.readouterr().out


def test_model_must_be_a_profile(run_fake):
    """설계 의도 7 — 프로필에 없는 모델 이름은 모델을 부르기 전에 거부한다."""
    with pytest.raises(SystemExit):
        runner.main(["--model", "없는모델:1b"])


def test_run_records_model_profile(run_fake):
    """설계 의도 7 — 실행 조건에 프로필·생각 끄기·모델 세부가 남는다."""
    from triage_eval.config import MODEL, MODEL_PROFILES
    cfg = run_fake(args=("--model", MODEL))[0]["metadata"]["run_config"]
    assert cfg["model_profile"] == {"name": MODEL, **MODEL_PROFILES[MODEL]}
    assert cfg["think"] is MODEL_PROFILES[MODEL]["think"] and "model_details" in cfg


def test_generate_uses_profile_think(monkeypatch):
    """llm 설계 의도 5 — 프로필 모델은 프로필의 think, 프로필에 없는 이름은 config.THINK."""
    from triage_eval import llm
    sent = []

    class C(FakeClient):
        def generate(self, model, prompt, options=None, think=None, keep_alive=None, format=None):
            sent.append((model, think))
            return super().generate(model, prompt, options, think, keep_alive, format)

    monkeypatch.setitem(llm.MODEL_PROFILES, "생각모델:1b", {"think": None})
    for m in ("생각모델:1b", "fake"):
        llm.generate(C(), m, "[리포트]\n입력", {})
    assert sent == [("생각모델:1b", None), ("fake", llm.THINK)]


def test_model_flag_reaches_every_call(run_fake, monkeypatch):
    """설계 의도 7 — --model 로 고른 모델이 첫 응답·재요청·확인 질문 모든 호출에 간다(독립 검토 지적)."""
    from triage_eval.config import MODEL_PROFILES

    class C(FakeClient):
        def __init__(self, **kw):
            super().__init__(**kw)
            self.models = set()

        def generate(self, model, prompt, options=None, think=None, keep_alive=None, format=None):
            self.models.add(model)
            return super().generate(model, prompt, options, think, keep_alive, format)

    monkeypatch.setitem(MODEL_PROFILES, "후보:1b", {"think": False})
    client = C()
    log, _ = run_fake(client, ("--model", "후보:1b"))
    assert client.models == {"후보:1b"} and log["metadata"]["models"] == ["후보:1b"]


def test_runs_v16_dev_set(run_fake):
    """v1.6 새 문항에는 옛 평가셋의 set 칸이 없다 — 실행기가 멈추지 않고 전 문항을 기록한다(A5 실제 실행에서 발견)."""
    from triage_eval.config import V16_DEV
    log, _ = run_fake(args=("--dataset", str(V16_DEV)))
    assert len(log["results"]) == 400 and sum(r["set"] is None for r in log["results"]) == 2 * 137


def test_prompt_v25_changes_only_free_text_rules():
    """prompt 설계 의도 7 — v2.5에서 바꾼 두 곳을 되돌리면 v2.3과 글자까지 같다(판단 규칙 문단이 그대로)."""
    from triage_eval.triage.prompt import FREE_TEXT_RULES, PROMPTS
    v25 = PROMPTS["v2.5"]
    assert v25.endswith(FREE_TEXT_RULES) and v25 != PROMPTS["v2.3"]
    back = v25.removesuffix(FREE_TEXT_RULES).replace("[요약]: 원문(제목·본문)에 있는 사실만으로", "[요약]: 입력에 있는 사실만으로")
    assert back == PROMPTS["v2.3"]


def test_prompt_flag_reaches_every_call(run_fake):
    """--prompt v2.5 가 워밍업·첫 응답·재요청·확인 질문 모든 호출에 가고 실행 조건에 남는다. 기본은 v2.3."""
    from triage_eval import llm
    from triage_eval.triage.prompt import PROMPTS

    class C(FakeClient):
        def __init__(self, **kw):
            super().__init__(**kw)
            self.heads = set()

        def generate(self, model, prompt, options=None, think=None, keep_alive=None, format=None):
            if keep_alive != 0:
                self.heads.add(prompt.split("\n[리포트]\n")[0])
            return super().generate(model, prompt, options, think, keep_alive, format)

    for args, version in (((), "v2.3"), (("--prompt", "v2.5"), "v2.5")):
        client = C()
        log, path = run_fake(client, args)
        path.unlink()
        cfg = log["metadata"]["run_config"]
        assert client.heads == {PROMPTS[version]}
        assert cfg["prompt_version"] == version and cfg["system_prompt_sha256"] == llm.sha256_text(PROMPTS[version])
