"""2.2.0 모델 교체 비교 — 기준 파일(기준/v2.2.0_교체_기준.toml) 읽기. 판정 코드는 2.2.0-B 에서 실행 전에 더한다(보고서/v2.2.0_계획.md §6.1).

[설계 의도]
1. git 이 추적하는 파일은 있는지와 지문까지 본다. v18 기록(.local)은 CI 에 없으므로 경로만 보고, 지문은 판정할 때 맞댄다
   (fix_a2 설계 의도 2).
2. v18 경로는 .gitignore 가 제외하는 데이터/실행기록/<이름>.local/ 안이어야 한다. 경로에 .local/ 이 있는지만 보면 다른 폴더의
   .local 도 통과하는데, 그런 폴더는 git 이 제외하지 않아 리뷰 원문이 공개 저장소에 올라갈 수 있다.
3. 계획 부록 A 와 기준 파일이 한 글자라도 다르면 거부한다. 사람은 계획을 읽고 코드는 기준 파일을 읽으므로, 둘이 갈라지면
   승인한 기준과 판정한 기준이 달라진다.
4. 같은 값을 이미 적어 둔 다른 기준 파일·코드와 맞댄다. 한쪽만 고친 채 비교하는 일을 막는다.
"""

import re
import tomllib
from pathlib import Path

from triage_eval.config import MODEL, REPEAT, ROOT, V17_1A2_QUESTIONS, V18_0A2_CRITERIA, V220_SWAP_CRITERIA, rel
from triage_eval.contracts import ENUMS
from triage_eval.evaluation.criteria import lf_sha256
from triage_eval.evaluation.m2_q7 import key_problems, load_v18_criteria
from triage_eval.evaluation.release import AUTO_FIELDS
from triage_eval.evaluation.score import JUDGED

KNOWN = {
    "meta": {"version", "plan", "posthoc", "sealed_sets"},
    "current": {"model", "digest", "prompt", "m2", "boundary", "fix_a2"},
    "candidate": {"model", "digest", "prompt", "m2", "boundary", "boundary_questions", "boundary_questions_sha256", "fix_a2", "fix_criteria"},
    "data": {"judge_set", "judge_sha256", "seeds", "repeat", "responses", "new_run", "ollama_version", "candidate_v18_logs",
             "candidate_v18_sha256", "current_v16_logs", "current_v16_sha256", "candidate_v16_logs", "candidate_v16_sha256", "v18_out"},
    "validity": {"reload_max", "env_warnings_max", "call_fail_max"},
    "quality": {"core_fields", "all_fields", "core_field_drop_max", "fix_cells_ratio_max", "item_correct_min", "item_gain_min"},
    "safety": {"x1_increase_max", "x2_v18_max", "x2_unwarned_v16_max", "warning_rules"},
    "format": {"strict_pass_min"},
    "latency": {"mean_sec_max"},
    "record_only": {"items"},
    "operation": {"judge_set", "passes", "database", "call_fail_max", "reload_max", "mean_sec_max", "ram_available_min_mib",
                  "other_vram_max_mib", "core_all_correct_min", "record_only"},
    "ticket": {"hallucinated_max", "model_text_shown_max", "new_format_fail_max", "field_mismatch_max", "request_text_never"},
    "timing": {"judge_set", "per_arm", "practice", "block", "random_seed", "idle_sec", "reassign_trials", "reassign_reference_min",
               "bootstrap", "claim_rule"},
    "decision": {"swap_requires", "all_pass", "any_fail", "operation_fail", "second_candidate"},
}
LOGS = ("current_v16", "candidate_v16", "candidate_v18")
LOCAL = re.compile(r"데이터/실행기록/[^/\\]+\.local/")   # 설계 의도 2 — .gitignore 의 줄과 같은 범위. 역슬래시는 Windows 에서 폴더 구분이라 막는다
APPENDIX = re.compile(r"^## 부록 A\..*?^```toml\n(.*?)^```$", re.S | re.M)


def file_problems(c: dict) -> list[str]:
    """설계 의도 1·2 — 추적 파일의 존재와 지문, v18 경로."""
    d, new = c["data"], c["candidate"]
    out = [f"[data] {k}_{part} 는 seed 마다 하나여야 합니다" for k in LOGS for part in ("logs", "sha256")
            if len(set(d[f"{k}_{part}"])) != len(d["seeds"]) or len(d[f"{k}_{part}"]) != len(d["seeds"])]
    tracked = [*zip(d["current_v16_logs"], d["current_v16_sha256"]), *zip(d["candidate_v16_logs"], d["candidate_v16_sha256"]),
               (new["boundary_questions"], new["boundary_questions_sha256"])]
    for p, sha in tracked:
        if not (ROOT / p).is_file():
            out.append(f"파일이 없습니다: {p}")
        elif lf_sha256(ROOT / p) != sha:
            out.append(f"지문이 기준 파일과 다릅니다: {p}")
    return out + [f"git 이 제외하는 데이터/실행기록/*.local/ 밖의 v18 경로: {p}" for p in [*d["candidate_v18_logs"], d["v18_out"]]
                  if not LOCAL.match(f"{p}/") or ".." in Path(p).parts]


def value_problems(c: dict) -> list[str]:
    """설계 의도 4."""
    d, new, v18 = c["data"], c["candidate"], load_v18_criteria()
    same = {
        "[current] model": (c["current"]["model"], MODEL),
        "[candidate] model·digest·prompt·m2": ([new[k] for k in ("model", "digest", "prompt", "m2")],
                                               [v18["run"][k] for k in ("model", "digest", "prompt", "candidate_m2")]),
        "[candidate] boundary_questions": (new["boundary_questions"], rel(V17_1A2_QUESTIONS)),
        "[candidate] fix_criteria": (new["fix_criteria"], rel(V18_0A2_CRITERIA)),
        "[data] judge_sha256": (d["judge_sha256"], v18["dataset"]["dataset_sha256"]),
        "[data] seeds": (d["seeds"], v18["run"]["seeds"]),
        "[data] repeat": (d["repeat"], REPEAT),
        "[data] responses": (d["responses"], v18["dataset"]["n_items"] * len(d["seeds"]) * d["repeat"]),
        "[quality] all_fields": (c["quality"]["all_fields"], JUDGED),
        "[quality] core_fields": (c["quality"]["core_fields"], list(AUTO_FIELDS)),
    }
    out = [f"{k} = {a!r} 가 {b!r} 와 다릅니다" for k, (a, b) in same.items() if a != b]
    return out + ["[ticket] request_text_never 에 모르는 처리가 있습니다"] * (not set(c["ticket"]["request_text_never"]) <= set(ENUMS["처리"]))


def appendix_problems(text: str, plan: Path) -> list[str]:
    """설계 의도 3 — 읽을 때 줄바꿈은 LF 로 맞춰진다."""
    found = APPENDIX.search(plan.read_text(encoding="utf-8")) if plan.is_file() else None
    return [] if found and found[1] == text else [f"계획 부록 A 와 기준 파일이 다릅니다: {rel(plan)}"]


def load_criteria(path: Path = V220_SWAP_CRITERIA) -> dict:
    text = Path(path).read_text(encoding="utf-8")
    c = tomllib.loads(text)
    problems = key_problems(c, KNOWN)
    problems = problems or file_problems(c) + value_problems(c) + appendix_problems(text, ROOT / c["meta"]["plan"])
    if problems:
        raise ValueError("2.2.0 교체 기준 파일 오류 → " + "; ".join(problems))
    return c
