"""v2.3.0 A-2 상용 비교와 게이트 G-1~G-3 의 기준 파일(기준/v2.3.0_비교_기준.toml) 읽기 — 계획: 보고서/v2.3.0/v2.3.0_계획.md §3.2~§4.1

실행은 triage-run 이 한다. 기준 파일을 읽기만 하고 모델을 부르지 않는다.

[설계 의도]
1. triage-run 은 이 파일을 읽지 않고 명령줄 인자와 코드의 값으로 돈다. 그래서 파일에 적은 값이 코드가 실제로 쓰는 값(생성 옵션·모델
   프로필·예산·전송을 허용한 평가셋)과 다르면 거부한다(colab 설계 의도 1과 같다). 게이트의 합격선은 맞댈 코드가 없어 칸이 있는지만 본다.
2. 평가셋은 지문이 둘이다. 파일 지문은 줄바꿈을 LF 로 맞춘 값이고, 내용 지문은 실행 기록과 외부 전송 차단이 쓰는 값이다
   (gate.dataset_sha256). 내용 지문 둘은 config.ALLOWED_REMOTE_SHAS 에 있어야 한다. 허용 목록에 이 둘만 있는지는 어댑터 시험이 본다.
   여기서 막으면 다음 버전이 평가셋을 더할 때 동결한 이 기준을 읽지 못한다.
3. key_problems 는 섹션 한 겹만 본다. 겹쳐 있는 [openai.validity]·[gates.*] 는 이름을 이어 붙인 섹션으로 펴서 같은 검사를 한다.
4. 실행 뒤 기록 검증과 집계는 아직 없다. 본 실행이 이 기준의 커밋 뒤에만 시작되므로 그때 더한다.
"""

import json
import tomllib
from pathlib import Path

from triage_eval.config import (ALLOWED_REMOTE_SHAS, LOGS, MODEL_PROFILES, OPENAI_BUDGET_USD, OPENAI_URL, OPENAI_WARN_USD, OPTIONS, REPEAT,
                                ROOT, SERVICE, V16_DEV, V17_1A2_QUESTIONS, V18_0A2_CRITERIA, V23_COMPARE_CRITERIA, V23_PROBES, rel)
from triage_eval.evaluation.gate import dataset_sha256
from triage_eval.evaluation.m2_q7 import key_problems
from triage_eval.evaluation.release import AUTO_FIELDS
from triage_eval.evaluation.swap import stale
from triage_eval.triage.prompt import PROMPT_VERSION

KNOWN = {
    "meta": {"version", "plan", "sealed_sets", "affects_release_gate", "decision_scope"},
    "pipeline": {"prompt", "m2", "boundary", "boundary_questions", "boundary_questions_sha256", "fix_a2", "fix_criteria", "think",
                 "reasoning_effort", "temperature", "num_predict", "num_ctx"},
    "data": {"dataset", "dataset_sha256", "dataset_content_sha256", "split", "seed", "repeat", "halves", "responses", "probes_dataset",
             "probes_file_sha256", "probes_content_sha256", "probes_seed", "probes_repeat", "probes_responses", "probes_excluded_from_gate",
             "out_dir"},
    "openai": {"base_url", "model_alias", "snapshot_id", "dated_snapshot_available", "system_fingerprint_available", "timestamp_source",
               "main_run_max_hours", "half_gap_max_hours", "total_with_probes_max_hours", "record_execution_timestamps",
               "model_tier", "token_limit_param", "seed_supported", "service_tier", "store", "data_sharing", "zdr", "retention_days", "pricing_cache_write_per_1m", "probe_date", "probe_actual_cost_usd", "budget_soft_usd", "budget_hard_usd",
               "estimated_400_cost_usd", "validity"},
    "openai.validity": {"required_returned_models", "reasoning_tokens_max", "reasoning_missing_max", "usage_missing_max",
                        "max_failed_responses", "max_unrecovered_subcall_failures", "max_reruns_per_unit", "invalid_archive_dir",
                        "second_invalid_verdict", "check_half0_half1_shift", "half_shift_action", "half_shift_core3_pp",
                        "half_shift_latency_ratio", "half_shift_calls_or_tokens_pct", "silent_update_limitation_disclosed"},
    "baselines": {"local_12b_log", "local_12b_sha256", "local_12b_digest", "prev_7b_log", "prev_7b_sha256", "colab_report"},
    "gates": {"g1", "g2", "g3"},
    "gates.g1": {"target", "scope_limit", "table", "auto_accuracy_min_pct", "compare_unrounded", "fatal_responses_max", "fatal_definition",
                 "auto_rate_track_a_min_pct", "auto_rate_track_b_min_pct"},
    "gates.g2": {"pair", "common_error_unit", "core3_fields", "denominator_responses", "label_ambiguity_filter", "min_ratio_pct",
                 "min_numerator_responses", "attribution_priority", "defect_requires_rule_and_prompt_citation", "disagreement_policy",
                 "colab_reference_common_errors", "or_clause_removed", "audit_required"},
    "gates.g3": {"type1_checklist", "record_a0_latency_increase_pct", "type2_triggers", "type2_os", "type2_vram_gib",
                 "type2_ollama_version", "type2_strict_env", "type2_on_ac_power", "type2_min_items", "type2_max_avg_sec",
                 "type2_max_reloads", "type2_require_nvidia_smi_no_swap", "type2_unmeasured_verdict"},
    "rubric": {"axes", "axis4_three_tier", "axis4_all_auto_human_note", "axis8_three_split"},
}


def flat(c: dict) -> dict:
    """설계 의도 3."""
    return {**c, "openai.validity": c.get("openai", {}).get("validity", {}), **{f"gates.{k}": v for k, v in c.get("gates", {}).items()}}


def value_problems(c: dict) -> list[str]:
    """설계 의도 1·2 — 코드와 어긋난 값."""
    p, d, o = c["pipeline"], c["data"], c["openai"]
    m = MODEL_PROFILES.get(o["model_alias"], {})
    if m.get("engine") != "openai":
        return [f"config.MODEL_PROFILES 의 OpenAI 모델이 아닙니다: {o['model_alias']}"]
    dev, probes = (json.loads(f.read_text(encoding="utf-8")) for f in (V16_DEV, V23_PROBES))
    content = [d["dataset_content_sha256"], d["probes_content_sha256"]]
    same = {
        "[pipeline] prompt·m2·boundary·fix_a2": ([p[k] for k in ("prompt", "m2", "boundary", "fix_a2")],
                                                 [PROMPT_VERSION, SERVICE["m2"], True, True]),
        "[pipeline] boundary_questions·fix_criteria": ([p["boundary_questions"], p["fix_criteria"]], [rel(V17_1A2_QUESTIONS), rel(V18_0A2_CRITERIA)]),
        "[pipeline] 생성 옵션": ({k: p[k] for k in OPTIONS}, OPTIONS),
        "[pipeline] think·reasoning_effort": ([p["think"], p["reasoning_effort"]], [m["think"], m["reasoning_effort"]]),
        "[data] dataset·probes_dataset": ([d["dataset"], d["probes_dataset"]], [rel(V16_DEV), rel(V23_PROBES)]),
        "[data] 내용 지문": (content, [dataset_sha256(dev), dataset_sha256(probes)]),
        "[data] 전송이 허용되지 않은 내용 지문": (sorted(set(content) - ALLOWED_REMOTE_SHAS), []),
        "[data] repeat·halves": ([d["repeat"], d["halves"]], [REPEAT, [0, 1]]),
        "[data] responses": (d["responses"], sum(i["split"] == d["split"] for i in dev["items"]) * d["repeat"]),
        "[data] probes_seed·probes_repeat·probes_responses": (
            [d["probes_seed"], d["probes_repeat"], d["probes_responses"]],
            [d["seed"], REPEAT, sum(i["split"] == d["split"] for i in probes["items"]) * REPEAT]),
        "[openai] base_url": (o["base_url"], OPENAI_URL),
        "[openai] snapshot_id": (o["snapshot_id"], m["snapshot_id"]),
        "[openai] token_limit_param·seed_supported": ([o["token_limit_param"], o["seed_supported"]], [m["token_limit_param"], m["send_seed"]]),
        "[openai] service_tier·store": ([o["service_tier"], o["store"]], ["default", False]),   # llm.OpenAIClient._body 가 늘 보내는 값
        "[openai] pricing_cache_write_per_1m": (o["pricing_cache_write_per_1m"], m["pricing_per_1m"]["cache_write"]),
        "[openai] budget_soft_usd·budget_hard_usd": ([o["budget_soft_usd"], o["budget_hard_usd"]], [OPENAI_WARN_USD, OPENAI_BUDGET_USD]),
        "[openai.validity] required_returned_models": (o["validity"]["required_returned_models"], [m["snapshot_id"]]),
        "[gates.g1] target": (c["gates"]["g1"]["target"], o["model_alias"]),
        "[gates.g2] core3_fields": (c["gates"]["g2"]["core3_fields"], list(AUTO_FIELDS)),
    }
    out = [f"{k} = {a!r} 가 코드의 값 {b!r} 와 다릅니다" for k, (a, b) in same.items() if a != b]
    folder = (ROOT / d["out_dir"]).resolve()   # 실행 전에는 없는 것이 정상이라 있는지 보지 않는다
    archive = o["validity"]["invalid_archive_dir"]
    out += [f"[data] out_dir 이 {rel(LOGS)}/ 바로 아래의 공개 폴더가 아닙니다: {d['out_dir']}"] * (
        folder.parent != LOGS or folder.name.endswith(".local"))
    return out + [f"[openai.validity] invalid_archive_dir 이 out_dir 바로 아래의 공개 폴더가 아닙니다: {archive}"] * (
        (ROOT / archive).resolve().parent != folder or archive.endswith(".local"))


def load_criteria(path: Path = V23_COMPARE_CRITERIA) -> dict:
    c = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    problems = key_problems(flat(c), KNOWN)
    if not problems:
        p, d, b = c["pipeline"], c["data"], c["baselines"]
        problems = [f"파일이 없습니다: {f}" for f in (c["meta"]["plan"], b["colab_report"]) if not (ROOT / f).is_file()]
        problems += stale([(p["boundary_questions"], p["boundary_questions_sha256"]), (d["dataset"], d["dataset_sha256"]),
                           (d["probes_dataset"], d["probes_file_sha256"]),
                           *((b[f"{k}_log"], b[f"{k}_sha256"]) for k in ("local_12b", "prev_7b"))])
        problems = problems or value_problems(c)
    if problems:
        raise ValueError("v2.3.0 비교 기준 파일 오류 → " + "; ".join(problems))
    return c
