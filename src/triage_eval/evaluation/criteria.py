"""v1.6 측정 기준 읽기 — 기준/v1.6_기준.toml 을 읽고, 값이 빠지거나 세트 파일이 바뀌었으면 멈춘다.

[설계 의도]
1. 회귀 게이트(gate.load_criteria)와 같은 방식으로 모르는 섹션·키와 빠진 키를 막는다. 오타 난 기준이 조용히 빠지는 일을 막는다.
2. 세트 파일의 해시를 줄바꿈을 LF로 맞춰 계산한다. 저장소에는 LF로 저장되지만 Windows 작업 폴더에서는 CRLF로 바뀌어
   같은 파일인데 해시가 달라지기 때문이다. 봉인한 최종용 파일이 한 글자라도 바뀌면 이 함수와 시험이 멈춘다.
3. 판정 도구(B2 교체, 출시 판정)는 아직 없다. 값만 먼저 고정하고, 도구는 그 단계에서 이 함수로 값을 읽는다.
"""

import hashlib
import tomllib
from pathlib import Path

from triage_eval.config import ROOT, V16_CRITERIA

KNOWN = {
    "meta": {"version", "plan", "dev_set", "dev_sha256", "final_set", "final_sha256", "seeds", "repeat", "baseline_model"},
    "release": {"critical_pass_max", "auto_accuracy_min", "auto_accuracy_fields", "auto_rate_min",
                "always_human_priorities", "compare_unrounded", "rule_of_three_unit", "track_a_weights"},
    "latency": {"mean_max_sec", "exclude_cold_load", "timeout_counts_as_limit", "p95_min_completed"},
    "b1": {"items", "vram_gib", "ram_gib", "mean_max_sec", "format_success_min_pct",
           "think_off_or_within_latency", "commercial_license"},
    "b2": {"success_rate_min", "hallucination_max", "x2_miss_max", "x3_miss_max", "language_violation_max",
           "enum_violation_max", "latency_mean_max_sec", "selection_order", "hallucination_method"},
    "hallucination": {"examples", "release_method", "disputed_counts_as_hallucination"},
}


def lf_sha256(path: Path) -> str:
    """설계 의도 2."""
    return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def load(path: Path = V16_CRITERIA) -> dict:
    c = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    problems = [f"모르는 섹션 [{s}]" for s in c if s not in KNOWN]
    problems += [f"[{s}] 모르는 키 {k!r}" for s, body in c.items() if s in KNOWN for k in body if k not in KNOWN[s]]
    problems += [f"[{s}] {k} 가 없습니다" for s, keys in KNOWN.items() for k in keys if k not in c.get(s, {})]
    if not problems:
        meta = c["meta"]
        if sum(c["release"]["track_a_weights"].values()) != 100:
            problems.append("[release.track_a_weights] 합이 100이 아닙니다")
        for key in ("dev", "final"):
            f = ROOT / meta[f"{key}_set"]
            if not f.is_file():
                problems.append(f"세트 파일이 없습니다: {meta[f'{key}_set']}")
            elif lf_sha256(f) != meta[f"{key}_sha256"]:
                problems.append(f"세트 파일 해시가 기준 파일과 다릅니다: {meta[f'{key}_set']}")
        for rel_path in (c["hallucination"]["examples"], meta["plan"]):
            if not (ROOT / rel_path).is_file():
                problems.append(f"파일이 없습니다: {rel_path}")
    if problems:
        raise ValueError("v1.6 기준 파일 오류 → " + "; ".join(problems))
    return c
