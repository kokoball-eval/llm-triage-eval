"""v2.3.0 A-2 비교 기준(evaluation/compare.py)과 탐색 사례(Probes) 시험. 모델 호출 없음.

- 기준 파일: 잘못 고친 기준이나 코드 쪽 변경(스냅샷·전송 허용 목록)이 조용히 지나가지 않는지.
- 기준에 적은 12B 오답 수가 동결한 기록에서 다시 계산한 값과 같은지.
- Probes: 라벨이 출력 계약의 값이고 기존 채점 함수로 채점되는지.
"""

import json
import math

import pytest

from triage_eval.config import MODEL_PROFILES, ROOT, V16_DEV, V23_COMPARE_CRITERIA, V23_PROBES
from triage_eval.contracts import ENUMS, MODULES, NO_MODULE
from triage_eval.evaluation import colab, compare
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


def test_g2_numbers_come_from_the_frozen_records():
    """분모(12B 오답)와 Colab 참고선(라벨 모호성을 기계 분리한 뒤 남는 공통 오답)을 계획 §4.1 의 정의로 다시 센다."""
    items = {i["id"]: i for i in json.loads(V16_DEV.read_text(encoding="utf-8"))["items"]}

    def wrong(paths):   # {(문항, 회차): 틀린 핵심 칸}
        rows = colab.column(paths, items)["rows"]
        assert len(rows) == D["responses"]
        return {(r["item_id"], r["run_index"]): {f for f in G2["core3_fields"] if not r["fields"][f]["ok"]} for r in rows}
    logs = colab.find_logs(colab.load_criteria())
    local = wrong([ROOT / B["local_12b_log"]])
    assert sum(map(bool, local.values())) == G2["denominator_responses"]
    assert G2["min_numerator_responses"] == math.ceil(G2["denominator_responses"] * G2["min_ratio_pct"] / 100)
    clear = {k: bad for k, bad in local.items() if all(len(items[k[0]]["labels"][f]) < 2 for f in bad)}   # 빈 목록은 "해당 없음" 하나다
    for key, model in (("gemma4_31b", "gemma4:31b-it-q4_K_M"), ("qwen36_27b", "qwen3.6:27b-q4_K_M")):
        other = wrong(logs[model])
        assert sum(bool(bad & other[k]) for k, bad in clear.items()) == G2["colab_reference_common_errors"][key]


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
