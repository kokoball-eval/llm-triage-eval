"""B1 실행 점검(evaluation/b1.py) 시험 — 가짜 모델로 돈다. 정답률은 보지 않는다."""

import json

import pytest

from conftest import FakeClient
from triage_eval.config import MODEL, MODEL_PROFILES, V16_DEV
from triage_eval.evaluation import b1

CRIT = {"items": 10, "vram_gib": 8, "ram_gib": 31, "mean_max_sec": 30.0, "format_success_min_pct": 100.0}
MEM_OK = {"total_phys_mib": 32000, "avail_phys_mib": 8000, "commit_mib": 20000}


class LoadedClient(FakeClient):
    """v1.6 개발용 문항에 정답 라벨로 답하고, 워밍업 뒤 ps 에 모델이 올라가 있는 것처럼 보인다."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.by_title = {i["input"]["title"]: i for i in json.loads(V16_DEV.read_text(encoding="utf-8"))["items"]}

    def ps(self):
        return {"models": [{"name": MODEL, "size": 5 * 2**30, "size_vram": 5 * 2**30}]}


@pytest.fixture
def run_b1(monkeypatch, tmp_path):
    def _run(client, args=(), env=None, mem=MEM_OK):
        monkeypatch.setattr(b1.llm, "client", lambda: client)
        monkeypatch.setattr(b1, "snapshot", lambda c: env or {"warnings": [], "notes": [], "ollama_loaded": []})
        monkeypatch.setattr(b1, "memory_status", lambda: mem)
        monkeypatch.setattr(b1, "gpu_used_mib", lambda: 6000.0)
        code = b1.main(["--model", MODEL, "--out-dir", str(tmp_path), *args])
        logs = list(tmp_path.glob("b1_*.json"))
        return code, (json.loads(logs[0].read_text(encoding="utf-8")) if logs else None)
    return _run


def test_pick_items_every_twentieth():
    """설계 의도 2 — id 순 20건마다 하나, 10건."""
    items = b1.pick_items(json.loads(V16_DEV.read_text(encoding="utf-8")), 10)
    ids = sorted(i["id"] for i in json.loads(V16_DEV.read_text(encoding="utf-8"))["items"])
    assert [i["id"] for i in items] == ids[::20]


def test_fake_model_passes_and_records_no_accuracy(run_b1):
    code, log = run_b1(LoadedClient())
    assert code == 0 and log["passed"] and len(log["log"]["results"]) == 10
    assert log["load"]["ps_size_mib"] == 5 * 1024 and "summary" not in json.dumps(log["checks"])   # 설계 의도 4


def test_paging_fails_load(run_b1):
    """설계 의도 7·8 — 남은 실제 메모리가 바닥나면 적재 불통과로 기록한다(멈추지 않는다)."""
    code, log = run_b1(LoadedClient(), mem={**MEM_OK, "avail_phys_mib": 300})
    assert code == 1 and not log["checks"]["적재"]["ok"] and log["checks"]["적재"]["paging"]


def test_license_must_allow_commercial(run_b1, monkeypatch):
    monkeypatch.setitem(MODEL_PROFILES, MODEL, {**MODEL_PROFILES[MODEL], "commercial": False})
    code, log = run_b1(LoadedClient())
    assert code == 1 and not log["checks"]["라이선스"]["ok"]


def test_refuses_with_leftover_model(run_b1):
    """설계 의도 6 — 다른 모델이 남아 있으면 점검하지 않는다."""
    code, log = run_b1(LoadedClient(), env={"warnings": [], "notes": [], "ollama_loaded": [{"model": "x", "vram_mib": 1}]})
    assert code == 2 and log is None


def test_criteria_keys_match_file():
    from triage_eval.evaluation import criteria
    assert set(CRIT) <= set(criteria.load()["b1"])


def test_commit_over_physical_alone_is_not_paging(run_b1):
    """설계 의도 8 — 커밋이 실제 메모리를 넘어도 남은 실제 메모리가 넉넉하면 페이징으로 보지 않는다(gemma4:12b 실제 측정값)."""
    code, log = run_b1(LoadedClient(), mem={"total_phys_mib": 32189, "avail_phys_mib": 12662, "commit_mib": 34906})
    assert code == 0 and log["checks"]["적재"]["paging"] is False


def test_warmup_failure_records_not_run(run_b1, monkeypatch):
    """설계 의도 7·9 — 모델이 올라가지 않으면 불통과로 기록하고, 실행하지 않은 항목은 통과로 남기지 않는다."""
    monkeypatch.setattr(b1.llm, "generate", lambda *a, **k: {"success": False, "error_message": "unknown projector type",
                                                            "load_duration_sec": None})
    code, log = run_b1(LoadedClient())
    assert code == 1 and log["log"] is None and not log["checks"]["적재"]["ok"]
    assert all(log["checks"][k]["ok"] is None for k in ("속도", "형식", "생각 끄기"))
