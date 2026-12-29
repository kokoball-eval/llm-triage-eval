"""v2.3.0 Colab L4 참고선 측정의 기준 파일(기준/v2.3.0_colab_기준.toml) 읽기 — 계획: 보고서/v2.3.0/v2.3.0_colab_계획.md

실행은 triage-run 이 한다(기준 파일의 [pipeline]·[data] 와 같은 값을 명령줄로 준다). 판정 도구는 아직 없다.

[설계 의도]
1. triage-run 은 이 파일을 읽지 않고 명령줄 인자와 코드의 값으로 돈다. 그래서 파일에 적은 값이 코드가 실제로 쓰는 값(생성 옵션·경계 질문
   파일·반복 수·재적재 기준)이나 서비스 구성(config.SERVICE)과 다르면 거부한다. 막는 것은 파일과 코드가 어긋나는 일뿐이다.
   명령줄에 준 값(seed·--m2·--fix 등)이 맞았는지는 실행 뒤 기록의 run_config 로 확인한다.
2. 파일 지문은 줄바꿈을 LF 로 맞춘 값이다(criteria 설계 의도 2). 평가셋 지문이 실행 기록의 dataset_sha256 과 다른 것은 계산이 다르기
   때문이다(기록은 내용을 정렬해 계산한다, gate.dataset_sha256).
3. out_dir 은 실행 전에는 없는 것이 정상이라 있는지 보지 않는다. 데이터/실행기록/ 바로 아래의 공개 폴더인지만 본다.
"""

import json
import tomllib
from pathlib import Path

from triage_eval.config import (LOGS, MODEL_PROFILES, OPTIONS, REPEAT, ROOT, SERVICE, V16_DEV, V17_1A2_QUESTIONS, V18_0A2_CRITERIA,
                                V230_COLAB_CRITERIA, rel)
from triage_eval.evaluation.gate import RELOAD_SEC
from triage_eval.evaluation.m2_q7 import key_problems
from triage_eval.evaluation.swap import stale
from triage_eval.triage.prompt import PROMPT_VERSION

KNOWN = {
    "meta": {"version", "plan", "role", "affects_release_gate", "sealed_sets", "deviations_from_parent"},
    "pipeline": {"prompt", "m2", "boundary", "boundary_questions", "boundary_questions_sha256", "fix_a2", "fix_criteria", "think",
                 "temperature", "num_predict", "num_ctx"},
    "data": {"dataset", "dataset_sha256", "split", "seed", "repeat", "halves", "responses", "ollama_version", "gpu", "out_dir"},
    "baseline": {"local_12b_log", "local_12b_sha256", "local_12b_digest", "local_12b_pipeline",
                 "prev_7b_log", "prev_7b_sha256", "prev_7b_digest", "prev_7b_pipeline"},
    "validity": {"max_call_failures", "max_reloads", "reload_sec", "forbid_none_load_duration", "check_all_subcalls", "max_thinking_chars",
                 "record_nvidia_smi_vram_at_num_ctx", "require_same_half_metadata", "require_disjoint_complete_halves",
                 "allow_missing_out_dir_before_run", "verify_linux_strict_env", "obs_004_split_order_caveat", "strict_env"},
    "branching": {"candidates", "cross_check_halves", "reference_only"},
}
CANDIDATE = {"rank", "model", "digest", "required_ollama_probe"}


def value_problems(c: dict) -> list[str]:
    """설계 의도 1·3 — 코드와 어긋난 값."""
    p, d, models = c["pipeline"], c["data"], [m["model"] for m in c["candidates"]]
    unknown = [m for m in models if m not in MODEL_PROFILES]
    if unknown:
        return [f"config.MODEL_PROFILES 에 없는 모델: {m}" for m in unknown]
    items = json.loads(V16_DEV.read_text(encoding="utf-8"))["items"]
    same = {
        "[pipeline] prompt·m2·boundary·fix_a2": ([p[k] for k in ("prompt", "m2", "boundary", "fix_a2")],
                                                 [PROMPT_VERSION, SERVICE["m2"], True, True]),
        "[pipeline] boundary_questions·fix_criteria": ([p["boundary_questions"], p["fix_criteria"]], [rel(V17_1A2_QUESTIONS), rel(V18_0A2_CRITERIA)]),
        "[pipeline] 생성 옵션": ({k: p[k] for k in OPTIONS}, OPTIONS),
        "[pipeline] think": ([p["think"]] * len(models), [MODEL_PROFILES[m]["think"] for m in models]),
        "[data] dataset": (d["dataset"], rel(V16_DEV)),
        "[data] repeat·halves": ([d["repeat"], d["halves"]], [REPEAT, [0, 1]]),
        "[data] responses": (d["responses"], sum(i["split"] == d["split"] for i in items) * d["repeat"]),
        "[validity] reload_sec": (c["validity"]["reload_sec"], RELOAD_SEC),
    }
    out = [f"{k} = {a!r} 가 코드의 값 {b!r} 와 다릅니다" for k, (a, b) in same.items() if a != b]
    folder = (ROOT / d["out_dir"]).resolve()
    return out + [f"[data] out_dir 이 {rel(LOGS)}/ 바로 아래의 공개 폴더가 아닙니다: {d['out_dir']}"] * (
        folder.parent != LOGS or folder.name.endswith(".local"))


def load_criteria(path: Path = V230_COLAB_CRITERIA) -> dict:
    c = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    problems = key_problems({k: v for k, v in c.items() if k != "candidates"}, KNOWN)
    problems += ["[[candidates]] 가 없습니다"] * (not c.get("candidates"))
    problems += [x for m in c.get("candidates", []) for x in key_problems({"candidates": m}, {"candidates": CANDIDATE})]
    if not problems:
        p, d, b = c["pipeline"], c["data"], c["baseline"]
        problems = [f"파일이 없습니다: {c['meta']['plan']}"] * (not (ROOT / c["meta"]["plan"]).is_file())
        problems += stale([(p["boundary_questions"], p["boundary_questions_sha256"]), (d["dataset"], d["dataset_sha256"]),
                           *((b[f"{k}_log"], b[f"{k}_sha256"]) for k in ("local_12b", "prev_7b"))])
        problems = problems or value_problems(c)
    if problems:
        raise ValueError("v2.3.0 Colab 기준 파일 오류 → " + "; ".join(problems))
    return c
