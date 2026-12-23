"""v1.8 1-c 기준 파일(기준/v1.8_1-c_기준.toml) 읽기 — 학습 입력(sft_data)·실행(sft_run)·판정(sft_judge)이 같은 값을 쓴다.

[설계 의도]
1. 빈 값이 남은 기준 파일은 읽지 않는다. 지문이나 제외 목록이 빈 채로 학습이나 판정이 시작되면 무엇으로 쟀는지 나중에 알 수 없다.
   빈 문자열은 어느 칸이든, 빈 목록은 overlap_exclude 에서 거부한다(x2_extra.v18 과 ticket_format_exempt 는 비어 있는 것이 뜻이 있다).
2. git 이 추적하는 파일만 있는지와 지문을 본다(fix_a2 설계 의도 2). .local 경로(v18 출력)는 이름만 확인하고, 실제 기록은 실행·판정
   때 본다. 학습 파일 네 개의 지문은 LF 기준이라 Windows 와 CI 가 같은 값을 낸다.
3. 코드에 따로 박힌 값과 어긋나면 거부한다: 파이프라인 판(v2.3·M2 v4·경계 질문·반복 수), 모델 프로필 이름, 근거 형식(rationale),
   학습 단계 수(학습 건수 ÷ 배치). 한쪽만 고친 채 측정하는 일을 막는다.
"""

import json
import math
import tomllib
from pathlib import Path

from triage_eval.config import (MODEL_PROFILES, REPEAT, ROOT, V17_1A2_QUESTIONS, V18_0A2_CRITERIA, V18_0A_CRITERIA, V18_1_0B_CRITERIA,
                                V18_1C_CRITERIA, V18_CHECK_CRITERIA, V18_RATIONALE, V18_TRAIN_CLEAN, V18_TRAIN_EXTRA, V18_VALIDATION, rel)
from triage_eval.contracts import FIELDS
from triage_eval.evaluation import rationale
from triage_eval.evaluation.criteria import lf_sha256
from triage_eval.evaluation.gate import RELOAD_SEC, dataset_sha256
from triage_eval.evaluation.m2_q7 import key_problems

CONDS = ("c1", "c2", "c3")   # 1-c-1 · 1-c-2 · 1-c-3 (앞 단계부터)
TRAIN_FILES = {"clean": V18_TRAIN_CLEAN, "extra": V18_TRAIN_EXTRA, "validation": V18_VALIDATION, "rationale": V18_RATIONALE}
KNOWN = {
    "meta": {"version", "plan", "guideline", "conflict_criteria", "fix_criteria", "v18_criteria"},
    "train": {"clean_path", "clean_sha256", "clean_changed", "extra_path", "extra_sha256", "extra_counts", "validation_path",
              "validation_sha256", "rationale_path", "rationale_sha256", "validation_n", "validation_seed", "train_n",
              "overlap_chars_max", "near_dup_jaccard", "blind_n", "blind_agree_min", "blind_field_min", "blind_boundary", "blind_retry",
              "overlap_scope", "overlap_exclude", "no_known_issues_n"},
    "sft": {"base_model", "base_revision", "epochs", "learning_rate", "batch", "lora_r", "lora_alpha", "max_seq", "seed",
            "checkpoint_steps", "select_fields", "select_tie_ratio", "llama_cpp_commit", "imatrix_sha256", "gguf_per_condition"},
    "run": {"seeds", "repeat", "prompt", "m2", "boundary_questions", "base_model_tag", "base_digest", "models", "v16_out", "c0_logs_from",
            "c0prime_v16_dir", "c0prime_format_fail_max_ratio", "v18_out"},
    "validity": {"reload_sec", "api_fail_max", "env_warning_max", "ollama_version", "quantization"},
    "baseline": {"v16", "v18_120", "v18_dev100", "seed1", "auto_x", "auto_x_items"},
    "contrast": {"x2_extra", "closed_max"},
    "inquiry_discard": {"target", "bad", "fixed_max", "fixed_max_seed1", "max_ratio_auto", "report_ratio_all", "strict_max", "expected_all"},
    "false_duplicate": {"auto_discard_max"},
    "gate_seed1": {"v18_auto_x", "v16_auto_x", "track_a_min", "track_b_min", "latency_mean_max_sec", "keep_v18_record",
                   "skip_c3_if_c2_fails", "v18_min_gain", "dev100_min_gain", "v18_auto_drop_max", "dev100_auto_drop_max",
                   "v16_ok_drop_max", "pick", "pick_tie", "runner_up"},
    "adopt_vs_c0": {"new_auto_x_items_max", "v16_min_gain", "v18_min_gain", "dev100_min_gain", "unseen_seeds_min_gain",
                    "v16_rate_not_below_baseline", "wrong_auto_max", "track_a_min", "track_b_min", "araw_drop_max_pt", "item_ok_min",
                    "lost_not_more_than_gained", "ticket_fail_max", "ticket_format_exempt", "hallucinated_rule_auto_max",
                    "latency_mean_max_sec"},
    "effect_vs_c0prime": {"v18_min_gain", "sign_unit", "v18_sign_p_max", "v16_worse_p_min"},
    "variant": {"path", "dataset_sha256", "defect_discard_max", "inquiry_discard_max", "positive_discard_min_ratio"},
    "extra_variant": {"path", "dataset_sha256", "inquiry_discard_max", "positive_discard_min_ratio"},
    "rationale": {"slots", "fixed_values", "sep", "slot_chars_max", "forbidden_chars", "format_ok_min_ratio", "hit_num_predict_max",
                  "piece_not_in_source_max_ratio", "flag_rule", "human_cards", "estimate_not_above_control", "cards_seed", "v18_cards"},
}
# 판정 코드가 구현한 한 가지 뜻. 다른 값을 적으면 조용히 무시되지 않게 거부한다.
FIXED = {("inquiry_discard", "target"): "정답 첫 처리 = CS 응대", ("inquiry_discard", "bad"): "최종 경로가 자동이고 처리 = 폐기",
         ("inquiry_discard", "report_ratio_all"): True, ("gate_seed1", "pick"): "v18_auto_ok", ("gate_seed1", "runner_up"): False,
         ("adopt_vs_c0", "v16_rate_not_below_baseline"): True, ("adopt_vs_c0", "lost_not_more_than_gained"): True,
         ("effect_vs_c0prime", "sign_unit"): "item", ("rationale", "flag_rule"): ["hallucinated_rule", "forbidden"],
         ("rationale", "estimate_not_above_control"): True, ("train", "overlap_scope"): "extra_title_body",
         ("run", "prompt"): "v2.3", ("run", "m2"): "v4", ("run", "repeat"): REPEAT, ("validity", "reload_sec"): RELOAD_SEC,
         ("sft", "epochs"): 1, ("sft", "gguf_per_condition"): 1}


def blanks(value, where: str = "") -> list[str]:
    """설계 의도 1 — 빈 문자열이 있는 자리."""
    if isinstance(value, dict):
        return [p for k, v in value.items() for p in blanks(v, f"{where}.{k}" if where else k)]
    if isinstance(value, list):
        return [p for v in value for p in blanks(v, where)]
    return [where] if isinstance(value, str) and not value.strip() else []


def file_problems(c: dict) -> list[str]:
    """설계 의도 2 — 추적 파일의 존재와 지문."""
    m, t, r = c["meta"], c["train"], c["run"]
    paths = {"plan": m["plan"], "guideline": m["guideline"]}
    out = [f"파일이 없습니다: {p}" for p in paths.values() if not (ROOT / p).is_file()]
    want = [(m["conflict_criteria"], V18_0A_CRITERIA), (m["fix_criteria"], V18_0A2_CRITERIA), (m["v18_criteria"], V18_CHECK_CRITERIA),
            (r["boundary_questions"], V17_1A2_QUESTIONS), (r["c0_logs_from"], V18_1_0B_CRITERIA),
            *((t[f"{k}_path"], p) for k, p in TRAIN_FILES.items())]
    out += [f"지금 코드가 쓰는 파일({rel(p)})이 아닙니다: {s}" for s, p in want if s != rel(p)]
    out += [f"파일이 없습니다: {rel(p)}" for _, p in want if not p.is_file()]
    out += [f"[train] {k}_sha256 이 {rel(p)} 의 지문과 다릅니다" for k, p in TRAIN_FILES.items()
            if p.is_file() and lf_sha256(p) != t[f"{k}_sha256"]]
    for k in ("variant", "extra_variant"):
        p = ROOT / c[k]["path"]
        if not p.is_file():
            out.append(f"파일이 없습니다: {c[k]['path']}")
        elif dataset_sha256(json.loads(p.read_text(encoding="utf-8"))) != c[k]["dataset_sha256"]:
            out.append(f"[{k}] dataset_sha256 이 파일과 다릅니다")
    return out + [f"폴더가 없습니다: {r['c0prime_v16_dir']}"] * (not (ROOT / r["c0prime_v16_dir"]).is_dir())


def value_problems(c: dict) -> list[str]:
    """설계 의도 3 — 코드와 어긋난 값."""
    r, s, g, x = c["run"], c["sft"], c["gate_seed1"], c["rationale"]
    out = [f"[{a}] {k} = {c[a][k]!r} 는 판정 코드가 구현한 값 {v!r} 이 아닙니다" for (a, k), v in FIXED.items() if c[a][k] != v]
    out += [f"[{a}] {k} 의 조건 이름이 {list(CONDS)} 가 아닙니다" for a, k in (("run", "models"), ("train", "train_n"), ("sft", "checkpoint_steps"))
            if list(c[a][k]) != list(CONDS)]
    if out:
        return out
    out += [f"config.MODEL_PROFILES 에 없는 모델: {m}" for m in (r["base_model_tag"], *r["models"].values()) if m not in MODEL_PROFILES]
    out += ["[run] models 가 서로 다르지 않습니다"] * (len({r["base_model_tag"], *r["models"].values()}) != 4)
    out += [f"[sft] checkpoint_steps.{k} 가 오름차순이 아니거나 마지막이 {math.ceil(c['train']['train_n'][k] / s['batch'])} 단계가 아닙니다"
            for k, v in s["checkpoint_steps"].items()
            if v != sorted(set(v)) or v[-1:] != [math.ceil(c["train"]["train_n"][k] / s["batch"])]]
    out += ["[sft] select_fields 에 모르는 칸이 있습니다"] * (not s["select_fields"] or not set(s["select_fields"]) <= set(FIELDS))
    out += ["[run] v18_out 이 .local 폴더 안이 아닙니다"] * (".local/" not in f"{r['v18_out']}/")
    out += ["[run] v16_out 이 .local 폴더 안입니다"] * (".local" in r["v16_out"])
    out += ["[run] seeds 가 서로 다른 세 값이 아닙니다"] * (len(set(r["seeds"])) != 3)
    out += ["[gate_seed1] keep_v18_record 는 조건 이름이어야 합니다"] * (not set(g["keep_v18_record"]) <= set(CONDS))
    out += ["[gate_seed1] skip_c3_if_c2_fails 에 모르는 항목이 있습니다"] * (
        not set(g["skip_c3_if_c2_fails"]) <= {"contrast", "v18_auto_x", "false_duplicate"})
    out += ["[rationale] 형식이 검사 코드(rationale.py)와 다릅니다"] * (
        (tuple(x["slots"]), x["fixed_values"], x["sep"], x["slot_chars_max"], set(x["forbidden_chars"]))
        != (rationale.SLOTS, rationale.EMPTY, rationale.SEP, rationale.MAX_CHARS, rationale.FORBIDDEN))
    return out


def load_criteria(path: Path = V18_1C_CRITERIA) -> dict:
    c = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    problems = key_problems(c, KNOWN)
    problems += [f"빈 값이 남았습니다: {p}" for p in blanks(c)]
    problems += ["빈 목록입니다: train.overlap_exclude"] * (c.get("train", {}).get("overlap_exclude") == [])
    problems = problems or value_problems(c) + file_problems(c)
    if problems:
        raise ValueError("1-c 기준 파일 오류 → " + "; ".join(problems))
    return c
