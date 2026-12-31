"""회귀 게이트(evaluation/gate.py) 시험 — 저장된 실제 실행 기록으로 판정을 고정한다. 모델은 호출하지 않는다."""

import copy
import json
from pathlib import Path

import pytest

from triage_eval.config import GATE_CRITERIA, LOGS, REFERENCE_DIR, ROOT, SERVICE, V16_BASELINE_DIR, V16_DEV, V23_GATE_CRITERIA
from triage_eval.evaluation import gate as g
from triage_eval.triage.pipeline import PROMPTS, run_config

COMMITTED = json.loads((REFERENCE_DIR / "게이트_판정_v15.json").read_text(encoding="utf-8"))
# 커밋된 판정에는 구조 정리 전 경로가 적혀 있다 — 같은 파일을 새 위치에서 이름으로 찾는다(판정 파일은 고치지 않는다).
CANDIDATES = [LOGS / "게이트_재현" / Path(p).name for p in COMMITTED["candidate"]]


@pytest.fixture(scope="module")
def crit():
    return g.load_criteria()


@pytest.fixture(scope="module")
def baselines(crit):
    return [ROOT / p for p in crit["meta"]["baseline"]]


def test_committed_gate_result_is_reproduced(crit):
    """구조 정리 전 v1.5 게이트가 낸 판정(seed별 기준 값·문항 단위 변화)을 새 게이트가 그대로 낸다."""
    result = json.loads(json.dumps(g.evaluate(CANDIDATES, crit), ensure_ascii=False))
    assert result["verdict"] == COMMITTED["verdict"] == "PASS"
    assert result["per_seed"] == COMMITTED["per_seed"]
    assert result["item_change_totals"] == COMMITTED["item_change_totals"]
    assert result["notes"] == []


def test_baseline_against_itself_passes_with_no_change(crit, baselines):
    result = g.evaluate(baselines, crit)
    assert result["verdict"] == "PASS"
    assert all(not t["regressed"] and not t["fixed"] for t in result["item_change_totals"].values())


def _write(tmp_path: Path, name: str, payload) -> Path:
    path = tmp_path / name
    path.write_text(payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _changed(tmp_path, baselines, edit) -> list[Path]:
    """기준선 3건을 복사해 edit(seed, log)로 고친 후보."""
    out = []
    for path in baselines:
        log = copy.deepcopy(json.loads(path.read_text(encoding="utf-8")))
        edit(g.seed_of(log), log)
        out.append(_write(tmp_path, path.name, log))
    return out


def test_missed_critical_fails_on_x1(crit, baselines, tmp_path):
    """Critical 문항 하나를 개발 배정으로 바꾸면 그 seed 가 X-1 회귀로 FAIL."""
    labels = {i["id"]: i for i in json.loads(g.DEV_LABELS.read_text(encoding="utf-8"))["items"]}

    def edit(seed, log):
        if seed != 11:
            return
        r = next(r for r in log["results"] if "X-1" in labels[r["item_id"]]["labels"]["risk"]
                 and "[처리]: 긴급 사인 요청" in r["response_text"])
        r["response_text"] = r["response_text"].replace("[처리]: 긴급 사인 요청", "[처리]: 개발 배정")

    result = g.evaluate(_changed(tmp_path, baselines, edit), crit)
    assert result["verdict"] == "FAIL"
    failed = [c["name"] for c in result["per_seed"][1]["checks"] if not c["passed"]]
    assert "X-1 Critical 미상신" in failed
    assert result["per_seed"][0]["passed"] and result["per_seed"][2]["passed"]


def test_prompt_change_is_reported_not_refused(crit, baselines, tmp_path):
    def edit(seed, log):
        log["metadata"]["run_config"]["system_prompt_sha256"] = "changed"
    result = g.evaluate(_changed(tmp_path, baselines, edit), crit)
    assert result["notes"] == ["프롬프트 변경됨 (이 게이트가 판정하려는 변경)"]


@pytest.mark.parametrize("key, value, message", [
    ("dataset_sha256", "other", "평가셋 지문"),
    ("options", {"temperature": 1.0}, "생성 옵션"),
    ("repeat_count", 1, "반복 횟수"),
])
def test_incomparable_runs_are_refused(crit, baselines, tmp_path, key, value, message):
    def edit(seed, log):
        log["metadata"]["run_config"][key] = value
    with pytest.raises(g.GateError, match=message):
        g.evaluate(_changed(tmp_path, baselines, edit), crit)


def test_model_reload_during_run_is_refused(crit, baselines, tmp_path):
    """실행 도중 모델이 다시 로드되면 그 뒤 응답은 같은 seed로 재현되지 않는다 — 측정 환경 오염."""
    def edit(seed, log):
        if seed == 21:
            log["results"][40]["load_duration_sec"] = 8.2
    with pytest.raises(g.GateError, match="측정 환경 오염"):
        g.evaluate(_changed(tmp_path, baselines, edit), crit)


def test_unknown_load_time_is_refused(crit, baselines, tmp_path):
    """ISSUE-018 — 로드 시간이 비었거나 칸이 없으면 재적재를 확인할 수 없다. 0초(재적재 없음)로 읽지 않는다."""
    def edit(seed, log):
        if seed == 11:
            log["results"][40]["load_duration_sec"] = None
        if seed == 21:
            del log["results"][41]["load_duration_sec"]
    with pytest.raises(g.GateError, match="측정 환경 오염.*seed11.*시간 없음.*seed21.*시간 없음"):
        g.evaluate(_changed(tmp_path, baselines, edit), crit)


CLEAN = {"calls": 130, "failed": 0, "reloaded": 0, "load_none": 0, "thinking": 0}   # runner.CallAudit 가 남기는 모양


@pytest.mark.parametrize("audit", [None, {}, [], "정상", *({**CLEAN, k: 1} for k in ("failed", "reloaded", "load_none", "thinking")),
                                   *({k: v for k, v in CLEAN.items() if k != gone} for gone in ("failed", "reloaded", "load_none", "thinking"))])
def test_bad_subcall_audit_is_refused(crit, baselines, tmp_path, audit):
    """문항별 로드 시간에는 확인 단계의 호출이 없다. 집계가 비정상이거나 모양이 다르면 기준선이든 후보든 판정하지 않는다."""
    bad = _changed(tmp_path, baselines, lambda seed, log: log["metadata"].update(subcall_audit=audit if seed == 11 else CLEAN))
    with pytest.raises(g.GateError, match="측정 환경 오염 → 후보.*호출 집계"):
        g.evaluate(bad, crit)
    with pytest.raises(g.GateError, match="측정 환경 오염 → 기준선.*호출 집계"):
        g.evaluate(baselines, crit, base_paths=bad)


def test_subcall_audit_is_required_only_when_the_baseline_has_it(crit, baselines, tmp_path):
    audited = _changed(tmp_path, baselines, lambda seed, log: log["metadata"].update(subcall_audit=CLEAN))
    assert g.evaluate(audited, crit)["verdict"] == "PASS"   # 옛 기준선에는 없다
    assert g.evaluate(audited, crit, base_paths=audited)["verdict"] == "PASS"
    with pytest.raises(g.GateError, match="호출 집계.*후보에 없습니다"):
        g.evaluate(baselines, crit, base_paths=audited)


def _on_ollama(tmp_path, baselines, name, environment) -> list[Path]:
    (tmp_path / name).mkdir()
    return _changed(tmp_path / name, baselines, lambda seed, log: log["metadata"]["run_config"].update(environment=environment))


def test_other_ollama_version_is_refused(crit, baselines, tmp_path):
    """OBS-008 — 실행 도중 자동 업데이트로 버전이 바뀐 실행을 비교하지 않는다. 버전이 없는 옛 기준선(v1.5)은 그대로 받는다."""
    v21 = _on_ollama(tmp_path, baselines, "v21", {"ollama_version": "0.40.21"})
    assert g.evaluate(v21, crit, base_paths=v21)["verdict"] == g.evaluate(v21, crit)["verdict"] == "PASS"
    for n, environment in enumerate(({"ollama_version": "0.40.22"}, {"ollama_version": None}, {}, None)):
        with pytest.raises(g.GateError, match="Ollama 버전이 기준선과 다릅니다"):
            g.evaluate(_on_ollama(tmp_path, baselines, f"후보{n}", environment), crit, base_paths=v21)


@pytest.mark.parametrize("key, label", [
    ("m2", "M2 판"), ("boundary", "경계 질문"), ("discard_fix_policy", "폐기 교정 정책(0-a2)"),
    ("first_schema_sha256", "첫 생성 JSON 스키마"), ("first_think", "첫 생성 생각 켜기"), ("cases", "사례 주입"),
])
def test_missing_or_added_stage_is_reported(crit, baselines, tmp_path, key, label):
    """확인 단계를 켜거나(기준선에 없음) 빠뜨린(후보에 없음) 실행을 알려 준다. 세 실행이 서로 다르면 판정하지 않는다."""
    staged = _changed(tmp_path, baselines, lambda seed, log: log["metadata"]["run_config"].update({key: "바뀐 값"}))
    note = [f"{label} 변경됨 (이 게이트가 판정하려는 변경)"]
    assert g.evaluate(staged, crit)["notes"] == g.evaluate(baselines, crit, base_paths=staged)["notes"] == note
    with pytest.raises(g.GateError, match="후보 실행끼리"):
        g.evaluate([staged[0], *baselines[1:]], crit)


def test_every_pipeline_stage_is_watched():
    """처리 구성에 새 단계의 지문이 생겼는데 게이트가 모르면, 그 단계를 빠뜨린 후보를 알려 주지 못한다."""
    recorded = {k for p in PROMPTS for k in run_config(p, m2="v4", boundary=True, fix={"켬": 1})}
    assert {"m2", "boundary", "discard_fix_policy", "first_schema_sha256"} <= recorded <= {k for k, _ in g.CHANGE_NOTES}


def test_missing_seed_is_refused(crit, baselines):
    with pytest.raises(g.GateError, match="seed 구성"):
        g.evaluate(baselines[:2], crit)


def test_labels_for_other_inputs_are_refused(crit, tmp_path):
    labels = json.loads(g.DEV_LABELS.read_text(encoding="utf-8"))
    labels["items"][0]["input"]["body"] += " (수정)"
    with pytest.raises(g.GateError, match="정답표"):
        g.evaluate(CANDIDATES, crit, labels_path=_write(tmp_path, "labels.json", labels))


def test_criteria_typo_is_refused(tmp_path):
    text = GATE_CRITERIA.read_text(encoding="utf-8").replace("hallucination_max", "halucination_max")
    with pytest.raises(g.GateError, match="halucination_max"):
        g.load_criteria(_write(tmp_path, "criteria.toml", text))


def _cli(paths, *extra) -> int:
    return g.main([*sum((["--candidate", str(p)] for p in paths), []), "--no-write", *extra])


def test_cli_exit_codes(capsys):
    old = ("--criteria", str(GATE_CRITERIA))
    assert _cli(CANDIDATES, *old) == 0 and "PASS" in capsys.readouterr().out
    assert _cli(CANDIDATES[:1], *old) == 2 and "seed 구성" in capsys.readouterr().out


def test_service_gate_is_the_default_and_its_baseline_passes(capsys):
    """설계 의도 8 — 기준선이 자기 기준을 넘지 못하면 바꾼 것이 없는 후보도 떨어진다(ISSUE-017)."""
    crit = g.load_criteria(V23_GATE_CRITERIA)
    assert crit["meta"]["target_model"] == SERVICE["model"]
    baselines = [ROOT / p for p in crit["meta"]["baseline"]]
    for path in baselines:   # 기준선이 지금 서비스 구성으로 만든 기록이다
        cfg = json.loads(path.read_text(encoding="utf-8"))["metadata"]["run_config"]
        assert cfg["m2"] == SERVICE["m2"] and cfg["boundary"] and cfg["discard_fix_policy"]
    result = g.evaluate(baselines, crit)
    assert result["verdict"] == "PASS" and result["notes"] == []
    assert [r["candidate"]["n"] for r in result["per_seed"]] == [400] * 3
    assert all(not t["regressed"] and not t["fixed"] for t in result["item_change_totals"].values())
    assert _cli(baselines) == 0 and "[gemma4:12b] PASS" in capsys.readouterr().out   # --criteria 없이
    assert _cli(CANDIDATES) == 2   # 이전 구성의 기록은 기본 기준으로 판정하지 않는다


def test_older_labels_file_is_refused(crit, tmp_path):
    """설계 의도 6 — 입력이 같아도 기준 파일이 정한 판(v1.5)이 아닌 정답표로는 판정하지 않는다."""
    labels = json.loads(g.DEV_LABELS.read_text(encoding="utf-8"))
    labels["version"] = "v1.4"
    with pytest.raises(g.GateError, match="정답표 판"):
        g.evaluate(CANDIDATES, crit, labels_path=_write(tmp_path, "labels.json", labels))


def test_result_records_labels_fingerprint(crit):
    """정답표 판·지문이 구조 정리 전 판정과 같다 (경로는 폴더 한글화로 바뀌었다)."""
    result = g.evaluate(CANDIDATES, crit)
    assert result["labels"]["version"] == COMMITTED["labels"]["version"] == "v1.5"
    assert result["labels"]["sha256"] == COMMITTED["labels"]["sha256"]


@pytest.fixture(scope="module")
def crit16(crit):
    """v16 개발용 200건 기준 — 호출 집계가 없는 v1.6 기준선(qwen2.5:7b)으로 파일 짝만 시험한다."""
    logs = sorted(V16_BASELINE_DIR.glob("run_dev_*.json"))
    assert len(logs) == 3
    return {**crit, "meta": {**crit["meta"], "dataset": "v16", "labels": "v16", "baseline": [str(p) for p in logs]}}


def test_v16_criteria_pick_the_v16_set(crit16):
    """설계 의도 7 — 경로를 주지 않아도 기준 파일의 짝으로 고른다. 정답이 든 파일 하나가 입력도 겸한다."""
    assert json.loads(V16_DEV.read_text(encoding="utf-8"))["version"] == g.LABEL_VERSION["v16"] == "v1.6"
    result = g.evaluate([Path(p) for p in crit16["meta"]["baseline"]], crit16)
    assert result["labels"]["path"] == g.rel(V16_DEV) and result["labels"]["version"] == "v1.6"
    assert [r["candidate"]["n"] for r in result["per_seed"]] == [400] * 3
    assert result["notes"] == [] and all(not t["regressed"] and not t["fixed"] for t in result["item_change_totals"].values())


@pytest.mark.parametrize("dataset, labels", [("v14", "v16"), ("v16", "v15"), ("v18", "v18"), ("v16_final", "v16")])
def test_unsupported_dataset_pair_is_refused(crit, dataset, labels):
    """짝이 맞지 않으면 파일을 직접 줘도 판정하지 않는다."""
    other = {**crit, "meta": {**crit["meta"], "dataset": dataset, "labels": labels}}
    for paths in ({}, {"inputs_path": g.DEV_INPUTS, "labels_path": g.DEV_LABELS}):
        with pytest.raises(g.GateError, match="지원하지 않는 평가셋"):
            g.evaluate(CANDIDATES, other, **paths)


def test_each_path_falls_back_on_its_own(crit, tmp_path):
    """한쪽만 줘도 그 파일을 쓰고, 나머지는 기준 파일의 짝으로 고른다."""
    labels = _write(tmp_path, "labels.json", g.DEV_LABELS.read_text(encoding="utf-8"))
    assert g.evaluate(CANDIDATES, crit, labels_path=labels)["labels"]["path"] == g.rel(labels)
    inputs = json.loads(g.DEV_INPUTS.read_text(encoding="utf-8"))
    assert g.evaluate(CANDIDATES, crit, inputs_path=_write(tmp_path, "inputs.json", inputs))["labels"]["path"] == g.rel(g.DEV_LABELS)
    inputs["items"][0]["input"]["body"] += " (수정)"
    with pytest.raises(g.GateError, match="정답표가 실행 입력과 맞지 않음"):
        g.evaluate(CANDIDATES, crit, inputs_path=_write(tmp_path, "changed.json", inputs))


def test_real_method_change_fails_and_is_reported(crit):
    """체크리스트 없이(M0) 실행한 실제 기록 3건 — 방법 변경으로 알리고, Critical 을 더 놓쳐 FAIL 이다."""
    m0 = sorted((LOGS / "게이트_재현").glob("v14_dev_m0_*.json"))
    assert len(m0) == 3
    result = g.evaluate(m0, crit)
    assert result["verdict"] == "FAIL"
    assert any("방법 변경됨" in n for n in result["notes"])
    assert any(not c["passed"] and c["name"] == "X-1 Critical 미상신" for r in result["per_seed"] for c in r["checks"])
