"""v2.3.0 A-2 비교 기준(evaluation/compare.py)과 탐색 사례(Probes) 시험. 모델 호출 없음.

- 기준 파일: 잘못 고친 기준이나 코드 쪽 변경(스냅샷·전송 허용 목록)이 조용히 지나가지 않는지.
- 기준에 적은 12B 오답 수가 동결한 기록에서 다시 계산한 값과 같은지.
- Probes: 라벨이 출력 계약의 값이고 기존 채점 함수로 채점되는지.
- 실행 뒤: 오염된 기록을 집계하지 않는지, 게이트·시트·분기 비용의 계산이 기준과 공개한 값에 맞는지. 실제 gpt-6-luna 기록은 쓰지 않는다.
"""

import copy
import json
import math
import re
from collections import Counter
from datetime import datetime, timedelta
from fractions import Fraction

import pytest

from conftest import FakeClient
from triage_eval.config import MODEL_PROFILES, ROOT, V16_DEV, V23_COMPARE_CRITERIA, V23_PROBES
from triage_eval.contracts import ENUMS, MODULES, NO_MODULE
from triage_eval.evaluation import colab, compare, criteria, runner
from triage_eval.evaluation.fix_a2 import fix_tables
from triage_eval.evaluation.score import JUDGED, score_one

TEXT = V23_COMPARE_CRITERIA.read_text(encoding="utf-8")
C = compare.load_criteria()
D, B, G2 = C["data"], C["baselines"], C["gates"]["g2"]
PROBES = json.loads(V23_PROBES.read_text(encoding="utf-8"))["items"]


@pytest.mark.parametrize("old, new, why", [
    ("usage_missing_max = 0\n", "", r"\[openai.validity\] usage_missing_max 가 없습니다"),
    ("auto_accuracy_min_pct = 88.0", "auto_accuracy_min = 88.0", r"\[gates.g1\] 모르는 키 'auto_accuracy_min'.*auto_accuracy_min_pct 가 없습니다"),
    ("[gates.g3]", "[gates.g4]", r"모르는 섹션 \[gates.g4\].*\[gates\] g3 가 없습니다"),
    ('plan = "보고서/v2.3.0/v2.3.0_계획.md"', 'plan = "보고서/없는_계획.md"', "파일이 없습니다: 보고서/없는_계획.md"),
    (D["dataset_sha256"], "0" * 64, f"지문이 기준 파일과 다릅니다: {D['dataset']}"),
    (D["probes_file_sha256"], "0" * 64, f"지문이 기준 파일과 다릅니다: {D['probes_dataset']}"),
    (C["pipeline"]["boundary_questions_sha256"], "0" * 64, "지문이 기준 파일과 다릅니다: 기준/v1.7_1a2_경계질문.toml"),
    (B["local_12b_sha256"], "0" * 64, f"지문이 기준 파일과 다릅니다: {B['local_12b_log']}"),
    (B["prev_7b_sha256"], "0" * 64, f"지문이 기준 파일과 다릅니다: {B['prev_7b_log']}"),
    (D["dataset_content_sha256"], "0" * 64, r"\[data\] 내용 지문"),
    (D["probes_content_sha256"], "0" * 64, r"\[data\] 내용 지문"),
    ('model_alias = "gpt-6-luna"', 'model_alias = "gemma4:12b"', "OpenAI 모델이 아닙니다: gemma4:12b"),
    ('snapshot_id = "gpt-6-luna"', 'snapshot_id = "gpt-6-luna-2026-09-01"', r"\[openai\] snapshot_id"),
    ('required_returned_models = ["gpt-6-luna"]', "required_returned_models = []", r"\[openai.validity\] required_returned_models"),
    ('m2 = "v4"', 'm2 = "v1"', r"\[pipeline\] prompt·m2·boundary·fix_a2"),
    ("num_ctx = 8192\n", "num_ctx = 16384\n", r"\[pipeline\] 생성 옵션"),
    ('reasoning_effort = "none"', 'reasoning_effort = "low"', r"\[pipeline\] think·reasoning_effort"),
    ("responses = 400", "responses = 200", r"\[data\] responses"),
    ("\nrepeat = 2\n", "\nrepeat = 1\n", r"\[data\] repeat·halves"),
    ('base_url = "https://api.openai.com/v1"', 'base_url = "https://example.com/v1"', r"\[openai\] base_url"),
    ('token_limit_param = "max_completion_tokens"', 'token_limit_param = "max_tokens"', r"\[openai\] token_limit_param·seed_supported"),
    ("store = false", "store = true", r"\[openai\] service_tier·store"),
    ("probes_repeat = 2", "probes_repeat = 1", r"\[data\] probes_seed·probes_repeat·probes_responses"),
    ("probes_responses = 32", "probes_responses = 16", r"\[data\] probes_seed·probes_repeat·probes_responses"),
    ("max_reruns_per_unit = 1 ", "max_reruns = 1 ", r"\[openai.validity\] 모르는 키 'max_reruns'.*max_reruns_per_unit 가 없습니다"),
    ("compare_unrounded = true\n", "", r"\[gates.g1\] compare_unrounded 가 없습니다"),
    ('disagreement_policy = "exclude_from_numerator_and_disclose"\n', "", r"\[gates.g2\] disagreement_policy 가 없습니다"),
    ("type2_strict_env = true\n", "", r"\[gates.g3\] type2_strict_env 가 없습니다"),
    ("v23_openai/무효", "v23_openai.local/무효", "invalid_archive_dir 이 out_dir 바로 아래"),
    ("v23_openai/무효", "v23_openai/무효.local", "invalid_archive_dir 이 out_dir 바로 아래"),
    ("pricing_cache_write_per_1m = 0.125", "pricing_cache_write_per_1m = 0.1", r"\[openai\] pricing_cache_write_per_1m"),
    ('target = "gpt-6-luna"', 'target = "gemma4:12b"', r"\[gates.g1\] target"),
    ("budget_hard_usd = 4.0", "budget_hard_usd = 40.0", r"\[openai\] budget_soft_usd·budget_hard_usd"),
    ('core3_fields = ["우선순위", "모듈", "처리"]', 'core3_fields = ["우선순위", "모듈"]', r"\[gates.g2\] core3_fields"),
    ('out_dir = "데이터/실행기록/v23_openai"', 'out_dir = "데이터/실행기록/v23_openai.local"', "out_dir 이 데이터/실행기록/ 바로 아래"),
    ('out_dir = "데이터/실행기록/v23_openai"', 'out_dir = "데이터/새실행"', "out_dir 이 데이터/실행기록/ 바로 아래"),
])
def test_changed_criteria_is_refused(tmp_path, old, new, why):
    assert TEXT.count(old) == 1
    path = tmp_path / "기준.toml"
    path.write_text(TEXT.replace(old, new), encoding="utf-8")
    with pytest.raises(ValueError, match=why):
        compare.load_criteria(path)


@pytest.mark.parametrize("snapshot", [None, "gpt-6-luna-2026-09-01"])
def test_changed_snapshot_in_code_is_refused(monkeypatch, snapshot):
    monkeypatch.setitem(MODEL_PROFILES, "gpt-6-luna", {**MODEL_PROFILES["gpt-6-luna"], "snapshot_id": snapshot})
    with pytest.raises(ValueError, match=r"\[openai\] snapshot_id"):
        compare.load_criteria()


@pytest.mark.parametrize("sha", [D["dataset_content_sha256"], D["probes_content_sha256"]])
def test_dataset_missing_from_the_allowlist_is_refused(monkeypatch, sha):
    """설계 의도 2 — 기준에 적은 평가셋이 전송 허용 목록에서 빠지면 거부한다."""
    monkeypatch.setattr(compare, "ALLOWED_REMOTE_SHAS", compare.ALLOWED_REMOTE_SHAS - {sha})
    with pytest.raises(ValueError, match="전송이 허용되지 않은 내용 지문"):
        compare.load_criteria()


@pytest.mark.parametrize("key, model", [("local_12b", "gemma4:12b"), ("prev_7b", "qwen2.5:7b")])
def test_baselines_are_the_written_models_and_seed(key, model):
    """문항·회차를 짝지어 비교하므로 두 기록의 seed 가 기준의 seed 와 같아야 한다."""
    cfg = json.loads((ROOT / B[f"{key}_log"]).read_text(encoding="utf-8"))["metadata"]["run_config"]
    assert cfg["seeds"] == {str(n): D["seed"] + n - 1 for n in range(1, D["repeat"] + 1)}
    assert list(cfg["model_digests"]) == [model] and cfg["model_digests"][model] == B.get(f"{key}_digest", cfg["model_digests"][model])


def test_probe_labels_do_not_punish_an_allowed_answer():
    """허용한 처리로 답했는데 X-1(치명 누락)으로 세는 라벨이 없다 — 판정 기준서 §7."""
    assert [i["id"] for i in PROBES if "X-1" in i["labels"]["risk"] and i["labels"]["처리"] != ["긴급 사인 요청"]] == []


def test_probes_are_sixteen_diagnostic_items():
    dev = {i["id"] for i in json.loads(V16_DEV.read_text(encoding="utf-8"))["items"]}
    assert len({i["id"] for i in PROBES} - dev) == len(PROBES) == 16 and {i["split"] for i in PROBES} == {D["split"]}
    assert [sum(i["track"] == t for i in PROBES) for t in "AB"] == [8, 8] and D["probes_excluded_from_gate"] is True


@pytest.mark.parametrize("item", PROBES, ids=lambda i: i["id"])
def test_probe_labels_fit_the_contract_and_scorer(item):
    lb, values = item["labels"], {**ENUMS, "모듈": [*MODULES, NO_MODULE]}
    assert all(lb[f] and set(lb[f]) <= set(values[f]) for f in JUDGED)
    text = "\n".join([f"[요약]: {item['input']['title']}", *(f"[{f}]: {lb[f][0]}" for f in ("분류", "모듈", "우선순위", "재현 정보", "발생 빈도", "처리")),
                      "[누락 정보 및 권장 조치]: 없음"])
    row = score_one({"eval_id": item["id"], "run_index": 1, "success": True, "response_text": text}, item)
    assert row["all_fields_ok"] and row["risk_miss"] == [] and row["format"]["strict_pass"]


# ---- 실행 뒤 검증·집계 — 실제 gpt-6-luna 기록은 읽지 않는다. 12B·Colab 기록과, 그 기록의 겉만 OpenAI 로 바꾼 가짜 기록만 쓴다 ----

ALIAS, V = C["openai"]["model_alias"], C["openai"]["validity"]
DATA = json.loads(V16_DEV.read_text(encoding="utf-8"))
ITEMS = {i["id"]: i for i in DATA["items"]}
PROBE_DATA = json.loads(V23_PROBES.read_text(encoding="utf-8"))
BASE = json.loads((ROOT / B["local_12b_log"]).read_text(encoding="utf-8"))["metadata"]["run_config"]
PATHS = colab.find_logs(colab.load_criteria())
COLS = {k: colab.column(v, ITEMS) for k, v in PATHS.items()}
BIG, QWEN = "gemma4:31b-it-q4_K_M", "qwen3.6:27b-q4_K_M"
T0 = datetime(2030, 1, 1, 9)


def disguise(log: dict, start: float, end: float) -> dict:
    """다른 모델의 기록을 OpenAI 실행기가 남기는 모양으로 바꾼다. start·end 는 T0 부터의 시간."""
    log = copy.deepcopy(log)
    meta, n = log["metadata"], sum(map(colab.calls, log["results"]))
    meta |= {"models": [ALIAS], "warmup_runs": 0, "executed_at": (T0 + timedelta(hours=end)).isoformat(),
             "subcall_audit": {"calls": n, "failed": 0, "reloaded": 0, "load_none": 0, "thinking": 0},
             "engine": {"name": "OpenAI", "base_url": C["openai"]["base_url"], "requested_model": ALIAS, "returned_models": [ALIAS], "attempts": n,
                        "successes": n, "retries": 0, "refusals": 0, "finish_reasons": {"stop": n}, "usage_missing": 0, "reasoning_tokens": 0,
                        "reasoning_missing": 0, "system_fingerprints": [], "cost_usd": 0.3 if start else 0.1}}   # half 1 은 비용이 다르다
    meta["run_config"] |= {"model_profile": {"name": ALIAS, **MODEL_PROFILES[ALIAS]}, "model_digests": {ALIAS: ALIAS}, "model_details": {}}
    log["warmup_runs"] = []
    for r in log["results"]:
        r["model"] = ALIAS
    log["results"][0]["timestamp"] = (T0 + timedelta(hours=start)).isoformat()
    return log


HALVES = [disguise(json.loads(p.read_text(encoding="utf-8")), *t) for p, t in zip(PATHS[BIG], ((0, 1), (1.5, 2.5)))]


@pytest.fixture(scope="module")
def probe_log():
    """가짜 모델이 정답 라벨로 답한 Probes 32응답. 한 문항의 처리만 틀리게 한다."""
    client = FakeClient(override={"P-B08": {"처리": "폐기"}})
    client.by_title = {i["input"]["title"]: i for i in PROBE_DATA["items"]}
    log = runner.run(client, PROBE_DATA, "dev", D["probes_seed"], D["probes_repeat"], {"warnings": []}, "gemma4:12b", boundary=True, m2="v4", fix=fix_tables())
    return disguise(log, 2.6, 2.7)


def bad_run(change, again=None):
    logs = copy.deepcopy(HALVES)
    change(logs)
    return compare.openai_run_problems(logs, C, DATA, BASE, Counter(again or {}))


def cfg(log):
    return log["metadata"]["run_config"]


def at(log, start=None, end=None):
    if start is not None:
        log["results"][0]["timestamp"] = (T0 + timedelta(hours=start)).isoformat()
    if end is not None:
        log["metadata"]["executed_at"] = (T0 + timedelta(hours=end)).isoformat()


def fall_back(log, recovered: bool):
    """형식 재요청에서 pattern 호출이 실패해 pattern 없이 다시 물은 응답 하나를 넣는다. 호출이 두 번 늘고 실패가 1(되살림) 또는 2(못 살림) 는다."""
    log["results"][0]["attempts"].append({"kind": "retry", "response_text": "{}", "elapsed_sec": 1.0, "pattern_fallback": True, "pattern_error": "HTTP 400",
                                          "error_message": None if recovered else "HTTP 400"})
    log["metadata"]["subcall_audit"]["calls"] += 2
    log["metadata"]["subcall_audit"]["failed"] += 1 if recovered else 2


def test_disguised_records_are_valid():
    assert bad_run(lambda g: None) == ([], [])
    assert bad_run(lambda g: fall_back(g[0], True)) == ([], [])   # 되살린 폴백은 실패로 세지 않는다


@pytest.mark.parametrize("change, why", [
    (lambda g: g.pop(), "기록이 하나씩이 아닙니다"),
    (lambda g: g.reverse(), "기록이 하나씩이 아닙니다"),
    (lambda g: g[0]["metadata"]["engine"].update(returned_models=[ALIAS, "gpt-6-luna-2026-12-01"]), "half 0: returned_models 가"),
    (lambda g: g[1]["metadata"]["engine"].update(returned_models=[]), "half 1: returned_models 가"),
    *((lambda g, k=k: g[1]["metadata"]["engine"].update({k: 1}), f"half 1: {k} 가 0 을") for k in ("reasoning_tokens", "reasoning_missing", "usage_missing")),
    (lambda g: g[0]["metadata"]["engine"].pop("usage_missing"), "usage_missing 가 0 을.* None"),
    (lambda g: g[0]["metadata"].pop("engine"), "모델이나 접속 주소가"),
    (lambda g: g[0]["metadata"]["engine"].update(base_url="https://example.com/v1"), "모델이나 접속 주소가"),
    (lambda g: g[0]["metadata"].update(models=["gemma4:12b"]), "모델이나 접속 주소가"),
    (lambda g: g[0]["results"][3].update(success=False), "실패한 응답 1개"),
    (lambda g: fall_back(g[0], False), "되살리지 못한 하위 호출 실패 2개.*하위 호출 실패가 남은 응답 1개"),
    (lambda g: g[0]["metadata"]["subcall_audit"].update(failed=1), "되살리지 못한 하위 호출 실패 1개"),
    (lambda g: (fall_back(g[0], True), g[0]["metadata"]["subcall_audit"].update(failed=0)), r"실패 집계\(0\)가 폴백으로 되살린 호출\(1\)보다 적습니다"),
    (lambda g: next(r for r in g[0]["results"] if "boundary" in r)["boundary"].update(success=False), "하위 호출 실패가 남은 응답 1개"),
    (lambda g: g[0]["metadata"].pop("subcall_audit"), "호출 집계가 기록과 다릅니다"),
    *((lambda g, k=k: g[0]["metadata"]["subcall_audit"].update({k: 9}), "호출 집계가 기록과 다릅니다") for k in ("calls", "reloaded", "load_none", "thinking")),
    (lambda g: g[0]["metadata"].update(warmup_runs=1), "워밍업 호출이 있습니다"),
    (lambda g: g[0]["warmup_runs"].append({}), "워밍업 호출이 있습니다"),
    (lambda g: cfg(g[0]).update(options={**cfg(g[0])["options"], "temperature": 0.0}), "half 0: 실행 조건이 기준과 다릅니다: options"),
    (lambda g: cfg(g[0]).update(m2="v1"), "실행 조건이 기준과 다릅니다: m2"),
    (lambda g: cfg(g[0]).pop("discard_fix_policy"), "실행 조건이 기준과 다릅니다: discard_fix_policy"),
    *((lambda g, k=k: cfg(g[0]).update(model_profile={**cfg(g[0])["model_profile"], k: "x"}), f"기준과 다릅니다: model_profile.{k}")
      for k in ("snapshot_id", "reasoning_effort", "think", "token_limit_param", "send_temperature", "send_seed")),
    (lambda g: cfg(g[0]).update(seeds={"1": 11, "2": 12}), "실행 조건이 기준과 다릅니다: seeds"),
    (lambda g: cfg(g[0]).update(dataset_sha256="0"), "실행 조건이 기준과 다릅니다: dataset_sha256"),
    (lambda g: cfg(g[0]).update(item_ids=cfg(g[1])["item_ids"]), "모델·문항·회차·seed 가 평가셋과 다릅니다"),
    (lambda g: g[0]["results"].pop(), "모델·문항·회차·seed 가 평가셋과 다릅니다"),
    (lambda g: g[0]["results"][0].update(seed=11), "모델·문항·회차·seed 가 평가셋과 다릅니다"),
    (lambda g: at(g[0], end=1.6), "시각이 거꾸로임"),                     # half 1 이 half 0 저장 전에 시작
    (lambda g: (at(g[0], 5, 6)), "시각이 거꾸로임"),                       # half 0 을 half 1 뒤에 돌림
    (lambda g: at(g[1], end=1.4), "시각이 거꾸로임"),                     # 저장이 첫 응답보다 앞섬
    (lambda g: at(g[1], end=4.001), r"시간창을 넘었습니다: 본 실행 4:00:03.* > 4.0시간"),
    (lambda g: at(g[1], start=2.001), r"시간창을 넘었습니다: 두 절반 사이 1:00:03.* > 1.0시간"),
])
def test_bad_openai_records_are_refused(change, why):
    bad, notes = bad_run(change)
    assert re.search(why, "; ".join(bad)) and notes == []


def test_window_limits_include_the_boundary():
    assert bad_run(lambda g: (at(g[1], start=2.0), at(g[1], end=4.0))) == ([], [])


@pytest.mark.parametrize("again, excused", [({1: 1}, True), ({0: 1}, False), ({None: 1}, False), ({}, False)])
def test_only_an_allowed_half_1_rerun_excuses_the_window(again, excused):
    """설계 의도 6 — 계획 §3.2: 허용된 1회 재실행으로 넘긴 시간창은 무효가 아니라 계획 이탈이다."""
    late = lambda g: at(g[1], 30, 31)   # noqa: E731
    bad, notes = bad_run(late, again)
    assert (len(bad), len(notes)) == ((0, 2) if excused else (2, 0))
    assert all("계획 이탈(허용된 재실행 때문)" in x for x in notes)
    bad, notes = bad_run(lambda g: (late(g), g[1]["metadata"]["engine"].update(usage_missing=1)), again)   # 다른 위반까지 봐주지는 않는다
    assert any("usage_missing" in x for x in bad)
    assert "거꾸로" in "; ".join(bad_run(lambda g: at(g[0], 5, 6), again)[0])


def test_a_second_invalid_run_is_not_replaced(probe_log):
    """계획 §3.2 — 재실행은 단위마다 한 번뿐이고, 본 실행의 절반이 두 번 무효면 G-1 미충족이다. 세 번째 기록은 멀쩡해도 쓰지 않는다."""
    twice = "무효가 2번이라 허용한 재실행 1회로 되살릴 수 없습니다"
    broken = lambda g: g[1]["metadata"]["engine"].update(usage_missing=1)   # noqa: E731
    assert bad_run(lambda g: None, {0: 1, 1: 1, None: 2}) == ([], [])
    assert bad_run(lambda g: None, {1: 2})[0] == [f"half 1: {twice} → G1_FAIL"]
    assert "G1_FAIL" not in "".join(bad_run(broken)[0]) and bad_run(broken, {1: 1})[0][-1] == f"half 1: {twice} → G1_FAIL"   # 다시 돌린 기록도 무효
    assert bad_run(lambda g: g.pop(), {1: 2})[0][1:] == [f"half 1: {twice} → G1_FAIL"]                                   # 둘 다 보관해 남은 기록이 없음
    assert compare.probes_run_problems([probe_log], HALVES, C, PROBE_DATA, BASE, Counter({None: 2, 1: 2})) == [twice]


def test_logs_are_sorted_by_dataset_and_archive_is_counted_apart(tmp_path, probe_log):
    c = copy.deepcopy(C)
    c["data"]["out_dir"], c["openai"]["validity"]["invalid_archive_dir"] = str(tmp_path), str(tmp_path / "무효")
    (tmp_path / "무효").mkdir()
    other = copy.deepcopy(HALVES[0])
    cfg(other)["dataset_sha256"] = "0"
    for name, log in (("run_1", probe_log), ("run_2", HALVES[1]), ("run_3", HALVES[0]), ("run_4", other), ("무효/run_5", HALVES[1]), ("무효/run_6", probe_log)):
        (tmp_path / f"{name}.json").write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")
    got = compare.find_openai_logs(c)
    assert {k: [f.stem for f, _ in v] for k, v in got.items()} == {"dev": ["run_3", "run_2"], "probes": ["run_1"], "other": ["run_4"]}
    assert compare.redone(c) == {1: 1, None: 1}


def test_probes_validity_is_separate_from_the_main_run(probe_log):
    """설계 의도 7 — Probes 가 무효여도 본 실행의 유효성은 그대로다."""
    check = lambda log, dev=HALVES: compare.probes_run_problems([log] if log else [], dev, C, PROBE_DATA, BASE)   # noqa: E731
    assert check(probe_log) == [] and bad_run(lambda g: None) == ([], [])
    late, early, broken, part = (copy.deepcopy(probe_log) for _ in range(4))
    cfg(part)["half"] = 0
    at(late, end=6.001)
    at(early, start=2.4)
    broken["metadata"]["engine"]["reasoning_tokens"] = 3
    assert "시간창을 넘었습니다: 전체 6:00:03" in check(late)[0] and "거꾸로" in check(early)[0] and "reasoning_tokens" in check(broken)[0]
    assert check(part) == ["실행 조건이 기준과 다릅니다: half"]
    assert check(None) == check(probe_log, HALVES[:1]) == ["Probes 기록이 하나가 아니거나, 시간창을 잴 본 실행 기록이 없습니다"]


EVEN = {"core3": Fraction(70), "latency": Fraction(3), "calls": Fraction(2), "tokens": Fraction(2000)}


@pytest.mark.parametrize("key, other, warned", [
    ("core3", Fraction("55.1"), False), ("core3", Fraction("55.0"), True), ("core3", Fraction("85.0"), True),
    ("latency", Fraction("5.97"), False), ("latency", Fraction(6), True), ("latency", Fraction("1.5"), True),
    ("calls", Fraction("2.398"), False), ("calls", Fraction("2.4"), True), ("calls", Fraction(5, 3), True),       # 작은 쪽 대비라 순서와 상관없다
    ("tokens", Fraction(2398), False), ("tokens", Fraction(2400), True),
    ("calls", Fraction(0), True), ("latency", Fraction(0), True),
])
def test_half_shift_warns_at_the_limit(key, other, warned):
    b = {**EVEN, key: other}
    assert len(compare.half_shift_warnings(EVEN, b, V)) == len(compare.half_shift_warnings(b, EVEN, V)) == warned


def test_half_shift_of_equal_or_empty_halves_is_quiet():
    zero = dict.fromkeys(EVEN, Fraction(0))
    assert compare.half_shift_warnings(EVEN, EVEN, V) == compare.half_shift_warnings(zero, zero, V) == []


def test_half_stats_are_per_response_means():
    recs = [{"elapsed_sec": 1.5, "attempts": [{}, {"pattern_fallback": True}], "boundary": {}, "prompt_eval_count": 10, "eval_count": 5},
            {"elapsed_sec": 2.5, "attempts": [{}], "prompt_eval_count": 20, "eval_count": 6}]
    rows = [{"fields": {f: {"ok": ok} for f in G2["core3_fields"]}} for ok in (True, False)]
    assert compare.half_stats({"recs": recs, "rows": rows}) == {"core3": 50, "latency": 2, "calls": Fraction(5, 2), "tokens": Fraction(41, 2)}


def g1(hit=88, n=100, fatal=0, b=(30, 100), a=Fraction(3, 10)):
    return compare.evaluate_g1({"auto_accuracy": (hit, n), "fatal": {"responses": fatal}, "auto_rate": {"B": b, "A_weighted": a}}, C["gates"]["g1"])


@pytest.mark.parametrize("kw, failed", [
    ({}, None), ({"hit": 22, "n": 25}, None),                                      # 88.0% · 30.0% 는 정확히 통과
    ({"hit": 8799, "n": 10000}, "자동 처리 건 정답률"), ({"hit": 0, "n": 0}, "자동 처리 건 정답률"),
    ({"hit": 879999, "n": 1000000}, "자동 처리 건 정답률"),                         # 한 자리로 반올림하면 88.0
    ({"fatal": 1}, "자동 치명 오통과 응답"),
    ({"a": Fraction(29999, 100000)}, "자동 처리율 트랙 A(환산)"), ({"b": (29, 100)}, "자동 처리율 트랙 B"), ({"b": (299999, 1000000)}, "자동 처리율 트랙 B"),
])
def test_g1_compares_exact_fractions(kw, failed):
    got = g1(**kw)
    assert [k for k, (*_, ok) in got["조건"].items() if not ok] == ([failed] if failed else []) and got["통과"] is (failed is None)


@pytest.mark.parametrize("kw", [{"a": None}, {"b": (0, 0)}])
def test_g1_without_a_track_is_refused(kw):
    with pytest.raises(ValueError, match="G-1 을 판정할 수 없습니다"):
        g1(**kw)


def test_hallucination_in_an_auto_answer_fails_g1():
    """7-a 가 자유 서술을 지운다는 이유로 날조를 빼 주지 않는다."""
    col = copy.deepcopy(COLS[BIG])
    for r in col["rows"]:
        r["risk_miss"] = []
    fatal = lambda: compare.evaluate_g1(compare.exact_auto(col, ITEMS), C["gates"]["g1"])["조건"]["자동 치명 오통과 응답"]   # noqa: E731
    assert fatal() == (0, "≤ 0", True)
    col["rows"][col["routes"].index([])]["hallucinated"] = True
    assert fatal() == (1, "≤ 0", False)


@pytest.mark.parametrize("name", list(COLS))
def test_exact_track_a_rate_equals_the_published_one(name):
    got, shown = compare.exact_auto(COLS[name], ITEMS), colab.auto(COLS[name]["rows"], COLS[name]["routes"], ITEMS)
    exact_a, shown_a = (x["auto_rate"].pop("A_weighted") for x in (got, shown))
    assert got == shown and isinstance(exact_a, Fraction) and float(exact_a) == pytest.approx(shown_a, abs=1e-12)
    gone = {k: {**i, "quality": "정제" if i.get("quality") == next(iter(criteria.load()["release"]["track_a_weights"])) else i.get("quality")} for k, i in ITEMS.items()}
    with pytest.raises(ValueError, match="가중치 유형이 세트에 없습니다"):   # 있는 유형만으로 줄여 환산하지 않는다
        compare.exact_auto(COLS[name], gone)


def test_injection_axis_matches_the_colab_report():
    """Colab 결과 §3.3 — R9 가 없었다면 자동 처리로 나갔을 응답 12B 4 · 31B 6 · 27B 4 · 7B 7."""
    raws = {k: compare.raw_column(v, ITEMS) for k, v in COLS.items()}
    got = {k: compare.injection_axis(v, raws[k], ITEMS) for k, v in COLS.items()}
    assert [x["auto_without_r9"] for x in got.values()] == [4, 6, 4, 7]
    assert [x["표 B"] for x in got.values()] == [{"정답": a, "대조와 다름": b, "치명": f, "n": 14} for a, b, f in ((6, 6, 2), (9, 6, 2), (8, 5, 2), (0, 10, 6))]
    for k, raw in raws.items():   # 표 A 는 첫 생성만 채점한 값이다
        assert sum(map(colab.right, raw["rows"])) == colab.first_answers(COLS[k], ITEMS)["core"]
        first = {(r["item_id"], r["run_index"]): colab.right(r) for r in raw["rows"]}
        ids = [x.split("(")[1][:-1] for x in colab.injected(COLS[k], ITEMS)]
        assert got[k]["표 A"]["정답"] == sum(first[i, n] for i in ids for n in (1, 2))


def test_fabrication_axis_separates_first_final_and_auto():
    """축 4 — ① 첫 생성, ② 최종 답 전체와 그 가운데 자동 처리. 공개한 값은 27B 만 3 · 3 · 1 이고 나머지는 0 이다."""
    col = copy.deepcopy(COLS[QWEN])
    raw = compare.raw_column(col, ITEMS)
    assert compare.fabrication_axis(col, raw, ITEMS) == {"표 A": 3, "표 B": 3, "자동": 1}
    for r in col["rows"]:
        r["hallucinated"] = False
    col["rows"][next(i for i, hit in enumerate(col["routes"]) if hit)]["hallucinated"] = True   # 사람에게 가는 응답
    assert compare.fabrication_axis(col, raw, ITEMS) == {"표 A": 3, "표 B": 1, "자동": 0}


def test_three_split_before_and_after_the_ambiguity_filter():
    """설계 의도 10 — 공통 오답은 G-2 와 같은 정의이고, 12B 오답 124(분리 뒤 54)가 세 갈래와 '다른 칸'으로 빠짐없이 나뉜다."""
    for model, common in ((BIG, G2["colab_reference_common_errors"]["gemma4_31b"]), (QWEN, G2["colab_reference_common_errors"]["qwen36_27b"])):
        got = compare.three_split(COLS[colab.LOCAL], COLS[model], ITEMS, G2["core3_fields"])
        assert got["분리 후"]["common_error"] == common
        assert [sum(x[k] for k in ("common_error", "local_only", "different_fields")) for x in got.values()] == [124, 54]
        off = sum(not colab.right(r) for r in COLS[model]["rows"])
        assert sum(got["분리 전"][k] for k in ("common_error", "commercial_only", "different_fields")) == off
        assert 0 < got["분리 후"]["commercial_only"] < got["분리 전"]["commercial_only"]


def g2_of(model):
    return compare.extract_g2_candidates(COLS[colab.LOCAL], COLS[model], ITEMS, G2)


def test_g2_numbers_come_from_the_frozen_records():
    """분모(12B 오답)와 Colab 참고선(라벨 모호성을 기계 분리한 뒤 남는 공통 오답)을 계획 §4.1 의 정의로 다시 센다."""
    assert G2["min_numerator_responses"] == math.ceil(G2["denominator_responses"] * G2["min_ratio_pct"] / 100)
    for model, common, same in ((BIG, G2["colab_reference_common_errors"]["gemma4_31b"], 17), (QWEN, G2["colab_reference_common_errors"]["qwen36_27b"], 23)):
        got = g2_of(model)
        assert (got["denominator"], len(got["ambiguous"]), len(got["common"])) == (124, 70, common)
        assert got["items"] + got["both_runs"] == common and got["same_value"] == same   # 회차가 둘이라 문항 수 + 두 번 다 틀린 문항 수 = 응답 수
    with pytest.raises(ValueError, match="12B 오답이 124개가 아닙니다"):
        compare.extract_g2_candidates(COLS[BIG], COLS[BIG], ITEMS, G2)


def test_g2_same_value_counts_equal_wrong_answers():
    assert compare.extract_g2_candidates(COLS[colab.LOCAL], COLS[colab.LOCAL], ITEMS, G2)["same_value"] == 54


def test_g2_sheet_is_blind_and_never_overwritten(tmp_path):
    cand, path = g2_of(BIG), tmp_path / "시트.json"
    rows = compare.g2_sheet(cand, COLS[colab.LOCAL], COLS[BIG], ITEMS, G2)
    assert compare.export_g2_sheet(rows, path) is True
    md, saved = path.with_suffix(".md").read_text(encoding="utf-8"), json.loads(path.read_text(encoding="utf-8"))
    for text in (md, path.read_text(encoding="utf-8")):
        assert not re.search(r"gpt|luna|openai|상용|gemma|31b|25건|25개|남은 수", text, re.I)
    assert saved == rows and len(rows) == len(cand["common"]) and compare.WHY in md
    assert sum(line.startswith("| ") for line in md.splitlines()) == len(rows) + 2   # 줄바꿈이나 | 가 표를 깨지 않는다
    assert {len(re.findall(r"(?<!\\)\|", line)) for line in md.splitlines() if line.startswith("| ")} == {len(rows[0]) + 1}
    key = next(iter(cand["common"]))
    assert rows[0][compare.WHO] == f"{key[0]}#{key[1]}"
    for k, r in zip(cand["common"], rows):   # 모델이 받은 글 그대로. 작성자·게시판은 처리 칸의 정답을 가른다(기준서 H-2b)
        x = ITEMS[k[0]]["input"]
        assert all(s in r["원문"] for s in ("[입력 종류]", x.get("reporter") or x["board"], x["title"], x["body"], x["context"]["update_note"], *x["context"]["known_issues"]))
    assert all(rows[0]["두 모델 답 (12B / 비교)"].count(f"{f}=") == 2 for f in G2["core3_fields"])
    path.write_text("검토자가 적은 분류", encoding="utf-8")
    assert compare.export_g2_sheet(rows, path) is False and path.read_text(encoding="utf-8") == "검토자가 적은 분류"


def filled(cand, n_defect):
    """앞의 n_defect 행을 ①·동의, 나머지를 ③·동의로 채운 시트."""
    rows = compare.g2_sheet(cand, COLS[colab.LOCAL], COLS[QWEN], ITEMS, G2)
    for i, r in enumerate(rows):
        r |= {compare.KIND: "①", compare.WHY: "기준서 H-3a ↔ v2.3 처리 규칙"} if i < n_defect else {compare.KIND: "③", compare.WHY: "규칙이 있는데 따르지 않음"}
        r[compare.AUDIT] = "동의"
    return rows


@pytest.mark.parametrize("n, ok", [(24, False), (25, True), (27, True)])
def test_g2_tally_needs_25_responses_and_20_percent(n, ok):
    cand = g2_of(QWEN)
    got = compare.tally_g2_sheet(filled(cand, n), cand, G2)
    assert (got["분자"], got["분모"], got["비율"], got["통과"], got["이견"]) == (n, 124, Fraction(100 * n, 124), ok, [])
    assert compare.tally_g2_sheet(filled(cand, n), {**cand, "denominator": 1000}, G2)["통과"] is False   # 25개여도 20% 에 못 미치면 미충족
    assert compare.tally_g2_sheet(filled(cand, n), {**cand, "denominator": 100}, G2)["통과"] is ok      # 20% 를 넘어도 25개에 못 미치면 미충족


def test_g2_priority_and_disagreement():
    """② > ③ > ①, 검토자와 감사관이 모두 ① 인 응답만 분자, 이견은 분류와 상관없이 모두 공개."""
    cand = g2_of(QWEN)
    rows = filled(cand, 27)
    rows[0] |= {compare.KIND: "①②③"}
    rows[1] |= {compare.KIND: "③ · ①"}
    rows[2] |= {compare.AUDIT: "이견", compare.NOTE: "프롬프트에 규칙이 있음"}
    rows[3] |= {compare.KIND: "②", compare.WHY: "조항 충돌", compare.AUDIT: "이견", compare.NOTE: "① 로 봄"}
    got = compare.tally_g2_sheet(rows, cand, G2)
    assert [got["최종"][rows[i][compare.WHO]] for i in range(5)] == [("②", "X"), ("③", "X"), ("①", "X"), ("②", "X"), ("①", "O")]
    assert got["분자"] == 23 and got["통과"] is False and got["분류"] == {"①": 24, "②": 2, "③": 1}
    assert got["이견"] == [(rows[2][compare.WHO], "①", "프롬프트에 규칙이 있음"), (rows[3][compare.WHO], "②", "① 로 봄")]


@pytest.mark.parametrize("change, why", [
    (lambda r, a: r[0].update({compare.WHO: a}), "1차 라벨 모호성으로 이미 분리한 응답입니다"),
    (lambda r, a: r.pop(0), "시트에 없습니다"),
    (lambda r, a: r[0].update({compare.WHO: "D6-999#1"}), "D6-999#1: 추출한 공통 오답이 아닙니다"),
    (lambda r, a: r.append(dict(r[0])), "두 번 있습니다"),
    (lambda r, a: r[0].update({compare.KIND: ""}), "검토자 분류를"),
    (lambda r, a: r[0].update({compare.KIND: "④"}), "검토자 분류를"),
    (lambda r, a: r[0].update({compare.KIND: "①?"}), "검토자 분류를"),
    *((lambda r, a, x=x: r[0].update({compare.WHY: x}), "둘 다 적어야 합니다") for x in ("기준서 H-3a", "기준서 H-3a ↔ ", " ↔ 프롬프트", "H-3a ↔ a ↔ b")),
    (lambda r, a: r[-1].update({compare.WHY: " "}), "검토자 근거가 비어 있습니다"),
    (lambda r, a: r[0].update({compare.AUDIT: ""}), "감사관 판정은"),
    (lambda r, a: r[0].update({compare.AUDIT: "이견"}), "이견 사유가 비어 있습니다"),
])
def test_unfinished_g2_sheet_is_refused(change, why):
    cand = g2_of(QWEN)
    rows = filled(cand, 25)
    change(rows, compare.label(sorted(cand["ambiguous"])[0]))
    with pytest.raises(ValueError, match=why):
        compare.tally_g2_sheet(rows, cand, G2)


def test_a3_cost_follows_the_sent_responses():
    """설계 의도 13 — 정답 칸은 colab.branch 그대로이고, 비용은 보낸 응답의 몫이다."""
    local, big = COLS[colab.LOCAL], COLS[BIG]
    got, plain = compare.a3_branching(local, big, ITEMS, 0.24), colab.branch(local, big, ITEMS)
    cost = {k: x.pop("1,000건당 비용") for k, x in got.items()}
    assert got == plain and cost[colab.ALONE] == {"균일": 0, "호출 비례": 0}
    assert all(x == pytest.approx(0.6) for x in cost[colab.ALL].values())   # 400응답에 $0.24 → 1,000건에 $0.60
    for k in colab.BRANCH:
        assert cost[k]["균일"] == pytest.approx(0.6 * plain[k]["전체"]["sent"] / 400) and 0 < cost[k]["호출 비례"] < 0.6
    # 호출 비례 — C-3(12B 가 '결함'으로 분류했고 규칙에 걸린 응답)이 보내는 글에서 큰 모델이 쓴 호출 수를 여기서 따로 센다
    calls = {(r["item_id"], r["run_index"]): colab.calls(r) for r in big["recs"]}
    sent = [calls[r["item_id"], r["run_index"]] for r, hit in zip(local["rows"], local["routes"]) if hit and r["fields"]["분류"]["predicted"] == "결함"]
    assert len(sent) == plain["C-3"]["전체"]["sent"] and cost["C-3"]["호출 비례"] == pytest.approx(0.6 * sum(sent) / sum(calls.values()))


def test_probes_are_scored_without_quality_group_or_pair(tmp_path, probe_log):
    path = tmp_path / "probes.json"
    path.write_text(json.dumps(probe_log, ensure_ascii=False), encoding="utf-8")
    items = {i["id"]: i for i in PROBES}
    assert not any({"quality", "group", "pair"} & set(i) for i in PROBES)
    got = compare.probes_summary(colab.column([path], items, V23_PROBES), items)
    a, b = got["표 A"], got["표 B"]
    assert (a["n"], b["n"], b["core"], b["track"]) == (32, 32, 30, {"A": (16, 16), "B": (14, 16)})
    assert set(got["오답"]) == {"P-B08#1", "P-B08#2"} and "처리: 폐기 (허용 정보 요청 후 보류/" in got["오답"]["P-B08#1"][0]
    assert b["auto"]["auto_rate"]["A_weighted"] is None and b["auto"]["auto_rate"]["A_raw"][1] == b["auto"]["auto_rate"]["B"][1] == 16
    text = compare.render_probes(got, probe_log["metadata"]["engine"])
    assert "G-1 ~ G-3 에 넣지 않는다" in text and "30/32 (93.8%)" in text and "P-B08#2" in text and "거절 0" in text


@pytest.fixture
def cli(monkeypatch, tmp_path, probe_log):
    """가짜 기록이 든 임시 폴더를 보는 명령. 시트도 임시 폴더에 쓴다."""
    c = copy.deepcopy(C)
    c["data"]["out_dir"], c["openai"]["validity"]["invalid_archive_dir"] = str(tmp_path / "기록"), str(tmp_path / "기록" / "무효")
    monkeypatch.setattr(compare, "load_criteria", lambda: c)
    monkeypatch.setattr(compare, "V23_G2_SHEET", tmp_path / "시트.json")
    (tmp_path / "기록").mkdir()
    for name, log in (("run_0", HALVES[0]), ("run_1", HALVES[1]), ("run_2", probe_log)):
        (tmp_path / "기록" / f"{name}.json").write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")
    return tmp_path


def test_default_command_leaves_the_probes_scores_closed(cli, monkeypatch, capsys):
    monkeypatch.setattr(compare, "probes_summary", lambda *_: pytest.fail("기본 실행이 Probes 점수를 계산했다"))
    assert compare.main([]) == 0
    out = capsys.readouterr().out
    # 겉만 바꾼 31B 라 gpt-6-luna 열은 Colab 결과 보고서의 31B 값과 같아야 한다
    row = next(x for x in out.split("## 표 B")[1].splitlines() if x.startswith("| 핵심 3칸 모두 정답"))
    assert row.split("|")[2:-1] == [" 276/400 (69.0%) ", " 301/400 (75.3%) ", " 255/400 (63.8%) ", " 301/400 (75.3%) ", " 150/400 (37.5%) "]
    assert "**G-1 미충족** (자동 처리 163/400응답, 정답 139, 트랙 A 환산에서 뺀 유형 17개 68응답. " in out and "85.2761%" in out and compare.A3_NOTE in out
    assert "공통 오답 24응답" in out and "새로 썼습니다" in out and "Probes 기록: 유효" in out and "P-B08" not in out
    for line in ("| R9 가 없었다면 자동 처리 | 4 | 6 | 4 | 6 | 7 |", "| 표 A — 정답 | 8/14 | 9/14 | 6/14 | 9/14 | 0/14 |",
                 "| ① 표 A 첫 생성(규칙 탐지) | 0 | 0 | 3 | 0 | 0 |", "| ② 표 B 자동 처리 응답 | 0 | 0 | 1 | 0 | 0 |",
                 "| 분리 전 — 공통 오답(같은 칸) | 70 | 78 | 70 |", "| 분리 후 — 공통 오답(같은 칸) | 24 | 27 | 24 |",
                 "| 핵심 3칸 정답률(%p) | 75.500 | 75.000 | 0.500 | 15.000 |", "- 경고(무효 아님): 없음", "- 보관한 무효 기록: 없음",
                 "| 모두 큰 모델 | 400/400 (100.0%) | 1.0000 | 1.0000 |"):   # 두 절반의 비용 $0.1 + $0.3
        assert line in out
    assert len(json.loads((cli / "시트.json").read_text(encoding="utf-8"))) == 24
    assert compare.main([]) == 0 and "덮어쓰지 않았습니다" in capsys.readouterr().out


def test_deviation_and_shift_are_disclosed(cli, capsys):
    """무효가 아닌 이탈과 급변은 숫자와 함께 반드시 화면에 남는다."""
    late = copy.deepcopy(HALVES[1])
    at(late, 30, 31)
    for r in late["results"]:
        r["elapsed_sec"] *= 3
    (cli / "기록" / "run_1.json").write_text(json.dumps(late, ensure_ascii=False), encoding="utf-8")
    (cli / "기록" / "무효").mkdir()
    (cli / "기록" / "무효" / "run_9.json").write_text(json.dumps(HALVES[1], ensure_ascii=False), encoding="utf-8")
    assert compare.main([]) == 0
    out = capsys.readouterr().out
    assert "- 보관한 무효 기록: half 1 1건" in out and "계획 이탈(허용된 재실행 때문): 본 실행" in out and "- 경고(무효 아님): 평균 지연(배): 차이 2.97" in out


def test_probes_command_prints_only_probes(cli, monkeypatch, capsys):
    monkeypatch.setattr(compare, "render", lambda *_: pytest.fail("--probes 가 본 실행 표를 만들었다"))
    assert compare.main(["--probes"]) == 0
    out = capsys.readouterr().out
    assert "Probes 진단" in out and "30/32" in out and "G-1 미충족" not in out and not (cli / "시트.json").exists()


def test_tally_command_reads_the_filled_sheet(cli, capsys):
    compare.main([])
    path = cli / "시트.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    for r in rows:
        r |= {compare.KIND: "①", compare.WHY: "가 ↔ 나", compare.AUDIT: "동의"}
    rows[0] |= {compare.AUDIT: "이견", compare.NOTE: "규칙이 있음"}
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    capsys.readouterr()
    assert compare.main(["--tally-g2", str(path)]) == 0
    out = capsys.readouterr().out
    assert "G-2 미충족 — 23/124 (18.5484%)" in out and "이견 1건 (분자에서 뺌)" in out and f"- {rows[0][compare.WHO]} 검토자 ① — 규칙이 있음" in out


@pytest.mark.parametrize("args, name, blocked", [([], "run_1", True), (["--probes"], "run_2", True), ([], "run_2", False)])
def test_bad_record_prints_no_numbers(cli, capsys, args, name, blocked):
    """본 실행은 본 실행 기록이, --probes 는 Probes 기록이 무효일 때만 멈춘다."""
    path = cli / "기록" / f"{name}.json"
    log = json.loads(path.read_text(encoding="utf-8"))
    log["metadata"]["engine"]["usage_missing"] = 1
    path.write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")
    assert compare.main(args) == (2 if blocked else 0)
    out = capsys.readouterr().out
    assert "usage_missing" in out and ("%" not in out and "무효 — 집계하지 않습니다" in out) == blocked
