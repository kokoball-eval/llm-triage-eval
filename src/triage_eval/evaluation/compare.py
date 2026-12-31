"""v2.3.0 A-2 상용 비교와 게이트 G-1·G-2 의 기준 파일(기준/v2.3.0_비교_기준.toml) 읽기와 집계 — 계획: 보고서/v2.3.0/v2.3.0_계획.md §3.2~§4.1

실행은 triage-run 이 한다. 여기서는 모델을 부르지 않는다.

    uv run python -m triage_eval.evaluation.compare                      # 본 실행 400응답 — 유효성, 루브릭 표, G-1, A-3, G-2 시트
    uv run python -m triage_eval.evaluation.compare --probes             # Probes 32응답의 점수만
    uv run python -m triage_eval.evaluation.compare --tally-g2 시트.json   # 분류를 마친 G-2 시트의 판정

[설계 의도]
1. triage-run 은 이 파일을 읽지 않고 명령줄 인자와 코드의 값으로 돈다. 그래서 파일에 적은 값이 코드가 실제로 쓰는 값(생성 옵션·모델
   프로필·예산·전송을 허용한 평가셋)과 다르면 거부한다(colab 설계 의도 1과 같다). 게이트의 합격선은 맞댈 코드가 없어 칸이 있는지만 본다.
2. 평가셋은 지문이 둘이다. 파일 지문은 줄바꿈을 LF 로 맞춘 값이고, 내용 지문은 실행 기록과 외부 전송 차단이 쓰는 값이다
   (gate.dataset_sha256). 내용 지문 둘은 config.ALLOWED_REMOTE_SHAS 에 있어야 한다. 허용 목록에 이 둘만 있는지는 어댑터 시험이 본다.
   여기서 막으면 다음 버전이 평가셋을 더할 때 동결한 이 기준을 읽지 못한다.
3. key_problems 는 섹션 한 겹만 본다. 겹쳐 있는 [openai.validity]·[gates.*] 는 이름을 이어 붙인 섹션으로 펴서 같은 검사를 한다.
4. 집계 코드는 본 실행 기록의 점수를 보기 전에 확정한다. 시험은 12B·Colab 기록과 가짜 기록만 쓰고, 채점은 colab 의 함수를 그대로 쓴다.
5. 기록이 기준을 하나라도 어기면 이유만 적고 숫자를 내지 않는다. 실행 조건은 colab 처럼 12B 기준선과 통째로 비교한다. 폴백으로
   되살린 호출은 실패 집계에서 빼되, 실패한 폴백은 빼지 않는다.
6. 시간창을 넘겨도 허용된 half 1 재실행 때문이면 무효가 아니라 계획 이탈로 따로 돌려준다(계획 §3.2). half 0 재실행은 시계가 새 half 0
   부터 시작해 시간창을 늘리지 않으므로 이유가 되지 않는다. 같은 단위가 두 번 무효면 그다음 기록이 멀쩡해도 쓰지 않는다.
7. Probes 는 게이트에 넣지 않는다. 유효성을 따로 보고, 점수는 --probes 를 줄 때만 계산한다. 다른 모델의 Probes 기준을 정하기 전에
   점수를 보지 않기 위해서다. 품질 유형·묶음이 없어 트랙 A 환산과 부트스트랩은 내지 않는다.
8. 급변 경고는 알리기만 하고 무효로 하지 않는다. 호출·토큰은 응답당 평균을 작은 쪽 대비로 견준다. 기준값과 같으면 경고다.
9. G-1 은 분수로 비교한다. 실수로 나누면 경계에서 어긋날 수 있고(compare_unrounded), 자동 처리한 응답이 없으면 정답률 미충족이다.
10. 축 8 의 공통 오답은 G-2 와 같은 정의(같은 칸을 둘 다 틀림)다. 둘 다 틀렸지만 칸이 다른 응답은 세 갈래 어디에도 맞지 않아 따로
    센다. 라벨 모호성 분리는 12B 가 틀린 칸으로 하고, 비교 모델만 틀린 응답은 그 모델이 틀린 칸으로 한다.
11. G-2 시트에는 비교 모델의 이름과 지금까지 센 ① 의 수를 넣지 않는다. 합격까지 남은 수를 알면 분류가 흔들린다. 분류를 적는 곳은
    JSON 이고 Markdown 은 읽기용이다. 다시 실행해도 이미 있는 시트는 덮어쓰지 않는다.
12. 분자는 검토자가 ① 로 분류하고 감사관이 동의한 응답뿐이다. 나머지 이견은 빼고 모두 공개한다. 행을 빼거나 더한 시트는 거부한다.
13. A-3 비용은 보낸 응답 수로 나눈 균일 평균과, 보낸 응답의 호출 수에 비례시킨 값을 함께 낸다. 응답마다의 비용은 기록에 없다. 실패한
    시도는 어댑터가 최대 비용으로 세므로, 재시도가 있었다면 실제보다 큰 값이다.
"""

import argparse
import json
import math
import sys
import tomllib
from collections import Counter
from datetime import datetime, timedelta
from fractions import Fraction
from pathlib import Path

from triage_eval.config import (ALLOWED_REMOTE_SHAS, LOGS, MODEL_PROFILES, OPENAI_BUDGET_USD, OPENAI_URL, OPENAI_WARN_USD, OPTIONS, REPEAT,
                                ROOT, SERVICE, V16_DEV, V17_1A2_QUESTIONS, V18_0A2_CRITERIA, V23_COMPARE_CRITERIA, V23_G2_SHEET, V23_PROBES, rel)
from triage_eval.evaluation import colab, criteria, release, runner
from triage_eval.evaluation.criteria import lf_sha256
from triage_eval.evaluation.fix_a2 import fix_tables
from triage_eval.evaluation.gate import dataset_sha256
from triage_eval.evaluation.m2_q7 import failures, key_problems
from triage_eval.evaluation.release import AUTO_FIELDS
from triage_eval.evaluation.score import score_one
from triage_eval.evaluation.swap import FREE, exact, per100, stale
from triage_eval.triage import route
from triage_eval.triage.pipeline import run_config
from triage_eval.triage.prompt import PROMPT_VERSION, build_input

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


# ---- 실행 뒤: 기록 찾기와 유효성 (계획 §3.2) ----

SENT = ("snapshot_id", "reasoning_effort", "think", "token_limit_param", "send_temperature", "send_seed")   # 프로필 가운데 답을 바꿀 수 있는 칸


def find_openai_logs(c: dict) -> dict[str, list[tuple[Path, dict]]]:
    """out_dir 바로 아래의 기록을 평가셋 내용 지문으로 나눈다. 무효/ 는 하위 폴더라 들지 않는다. other 는 기준에 없는 평가셋이다."""
    d, out = c["data"], {"dev": [], "probes": [], "other": []}
    kind = {d["dataset_content_sha256"]: "dev", d["probes_content_sha256"]: "probes"}
    for path in sorted((ROOT / d["out_dir"]).glob("run_*.json")):
        log = json.loads(path.read_text(encoding="utf-8"))
        out[kind.get(log["metadata"]["run_config"]["dataset_sha256"], "other")].append((path, log))
    out["dev"].sort(key=lambda x: x[1]["metadata"]["run_config"].get("half", -1))
    return out


def redone(c: dict) -> Counter:
    """무효/ 에 보관한 기록 수 {half: 건수}. Probes 는 half 가 없어 None 이다.
    shortcut: 중단돼 JSON 이 남지 않은 실행은 세지 못한다, 그런 재실행이 생기면 비용 장부로 확인해 여기에 더한다."""
    return Counter(json.loads(f.read_text(encoding="utf-8"))["metadata"]["run_config"].get("half")
                   for f in (ROOT / c["openai"]["validity"]["invalid_archive_dir"]).glob("*.json"))


def spent(invalid: int, half: int | None, v: dict) -> list[str]:
    """계획 §3.2 — 재실행은 단위마다 한 번뿐이고, 본 실행의 절반이 두 번 무효면 G-1 미충족이다."""
    return [f"무효가 {invalid}번이라 허용한 재실행 {v['max_reruns_per_unit']}회로 되살릴 수 없습니다"
            + f" → {v['second_invalid_verdict']}" * (half is not None)] * (invalid > v["max_reruns_per_unit"])


def record_problems(log: dict, data: dict, c: dict, base: dict, half: int | None, again: Counter) -> list[str]:
    """설계 의도 5 — 기록 하나가 [openai.validity] 를 어긴 이유. base 는 12B 기준선 기록의 실행 조건, half 는 Probes 면 None, again 은 redone()."""
    p, d, o, v = c["pipeline"], c["data"], c["openai"], c["openai"]["validity"]
    meta, rs = log["metadata"], log["results"]
    rc, e, audit = meta["run_config"], meta.get("engine") or {}, meta.get("subcall_audit") or {}
    seeds = [d["seed"] + n for n in range(d["repeat"])]
    want = {**{k: x for k, x in base.items() if not k.endswith("_overlay")},   # colab.run_problems 와 같은 방법
            **run_config(p["prompt"], m2=p["m2"], boundary=p["boundary"], fix=fix_tables()), "options": OPTIONS, "think": p["think"],
            "model_digests": {o["model_alias"]: o["snapshot_id"]}, "dataset_sha256": dataset_sha256(data), "split": d["split"],
            "repeat_count": d["repeat"], "seeds": {str(n): s for n, s in enumerate(seeds, 1)}, "half": half}
    want["boundary"] = {**want["boundary"], "questions_sha256": p["boundary_questions_sha256"]}
    differ = sorted(k for k in {*want, *rc} - FREE - {"item_ids"} if rc.get(k) != want.get(k))
    differ += [f"model_profile.{k}" for k in SENT if rc.get("model_profile", {}).get(k) != MODEL_PROFILES[o["model_alias"]][k]]
    ids = [i["id"] for i in runner.select_items(data, d["split"], half)]
    rows = [(o["model_alias"], i, n, s) for n, s in enumerate(seeds, 1) for i in ids]
    dead = [r["eval_id"] for r in rs if not r["success"]]
    rescued = sum(bool(a.get("pattern_fallback")) and not a.get("error_message") for r in rs for a in r["attempts"])
    failed = audit.get("failed", -1)
    left = [k for k in failures(rs) if k not in dead]
    out = [why for bad, why in [
        (meta["models"] != [o["model_alias"]] or [e.get("base_url"), e.get("requested_model")] != [o["base_url"], o["snapshot_id"]],
         f"모델이나 접속 주소가 기준과 다릅니다: {meta['models']} · {e.get('requested_model')} · {e.get('base_url')}"),
        (e.get("returned_models") != v["required_returned_models"], f"returned_models 가 {v['required_returned_models']} 이(가) 아닙니다: {e.get('returned_models')}"),
        *((e.get(k) is None or e[k] > v[f"{k}_max"], f"{k} 가 {v[f'{k}_max']} 을(를) 넘거나 없습니다: {e.get(k)}")
          for k in ("reasoning_tokens", "reasoning_missing", "usage_missing")),
        (len(dead) > v["max_failed_responses"], f"실패한 응답 {len(dead)}개"),
        (failed < rescued, f"실패 집계({failed})가 폴백으로 되살린 호출({rescued})보다 적습니다"),
        (failed - rescued > v["max_unrecovered_subcall_failures"], f"되살리지 못한 하위 호출 실패 {failed - rescued}개"),
        (len(left) > v["max_unrecovered_subcall_failures"], f"하위 호출 실패가 남은 응답 {len(left)}개"),
        ({k: audit.get(k) for k in ("calls", "reloaded", "load_none", "thinking")}
         != {"calls": sum(map(colab.calls, rs)), "reloaded": 0, "load_none": 0, "thinking": 0}, f"호출 집계가 기록과 다릅니다: {audit}"),
        (meta["warmup_runs"] or log["warmup_runs"], "워밍업 호출이 있습니다"),
        (differ, f"실행 조건이 기준과 다릅니다: {', '.join(differ)}"),
        (rc["item_ids"] != ids or [(r["model"], r["item_id"], r["run_index"], r["seed"]) for r in rs] != rows, "모델·문항·회차·seed 가 평가셋과 다릅니다"),
    ] if bad]
    return out + spent(again[half] + bool(out), half, v)


def span(log: dict) -> list[datetime]:
    """[첫 응답 시각, 저장 시각] — 기준 [openai] timestamp_source."""
    return [datetime.fromisoformat(log["results"][0]["timestamp"]), datetime.fromisoformat(log["metadata"]["executed_at"])]


def openai_run_problems(logs: list[dict], c: dict, data: dict, base: dict, again: Counter = Counter()) -> tuple[list[str], list[str]]:
    """설계 의도 5·6 — (본 실행이 무효인 이유, 무효로 치지 않고 보고서에 적을 이탈). again 은 redone()."""
    o = c["openai"]
    if [g["metadata"]["run_config"].get("half") for g in logs] != c["data"]["halves"]:
        return [f"half {c['data']['halves']} 기록이 하나씩이 아닙니다",
                *(f"half {n}: {x}" for n in c["data"]["halves"] for x in spent(again[n], n, o["validity"]))], []
    bad = [f"half {n}: {why}" for n, g in zip(c["data"]["halves"], logs) for why in record_problems(g, data, c, base, n, again)]
    if not all(g["results"] for g in logs):
        return bad, []
    times = [t for g in logs for t in span(g)]
    if times != sorted(times):
        return [*bad, "half 0 → half 1 순서로 이어서 실행한 기록이 아닙니다(시각이 거꾸로임)"], []
    over = [f"{name} {got} > {limit}시간" for name, got, limit in (("본 실행", times[3] - times[0], o["main_run_max_hours"]),
                                                               ("두 절반 사이", times[2] - times[1], o["half_gap_max_hours"])) if got > timedelta(hours=limit)]
    return (bad, [f"계획 이탈(허용된 재실행 때문): {x}" for x in over]) if again[1] else (bad + [f"시간창을 넘었습니다: {x}" for x in over], [])


def probes_run_problems(logs: list[dict], dev: list[dict], c: dict, data: dict, base: dict, again: Counter = Counter()) -> list[str]:
    """설계 의도 7 — Probes 기록이 무효인 이유. 본 실행의 유효성과 G-1 에는 쓰지 않는다."""
    if len(logs) != 1 or len(dev) != len(c["data"]["halves"]) or not all(g["results"] for g in (*logs, *dev)):
        return ["Probes 기록이 하나가 아니거나, 시간창을 잴 본 실행 기록이 없습니다"]
    bad, limit = record_problems(logs[0], data, c, base, None, again), c["openai"]["total_with_probes_max_hours"]
    times = [span(dev[0])[0], span(dev[-1])[1], *span(logs[0])]
    bad += ["본 실행 뒤에 이어서 실행한 기록이 아닙니다(시각이 거꾸로임)"] * (times != sorted(times))
    return bad + [f"시간창을 넘었습니다: 전체 {times[-1] - times[0]} > {limit}시간"] * (times[-1] - times[0] > timedelta(hours=limit))


# ---- 급변 경고와 G-1 (계획 §3.2·§4.1) ----

def half_stats(col: dict) -> dict:
    recs, n = col["recs"], len(col["recs"])
    return {"core3": Fraction(100 * sum(map(colab.right, col["rows"])), n), "latency": sum(exact(r["elapsed_sec"]) for r in recs) / n,
            "calls": Fraction(sum(map(colab.calls, recs)), n), "tokens": Fraction(sum(r["prompt_eval_count"] + r["eval_count"] for r in recs), n)}


def half_shift(a: dict, b: dict, v: dict) -> dict[str, tuple]:
    """설계 의도 8 — {지표: (half 0, half 1, 차이, 경고선)}."""
    def ratio(k):   # 작은 쪽 대비. 한쪽만 0 이면 비율이 끝없이 크다
        lo, hi = sorted((a[k], b[k]))
        return hi / lo if lo else math.inf if hi else Fraction(1)
    pct = exact(v["half_shift_calls_or_tokens_pct"])
    return {"핵심 3칸 정답률(%p)": (a["core3"], b["core3"], abs(a["core3"] - b["core3"]), exact(v["half_shift_core3_pp"])),
            "평균 지연(배)": (a["latency"], b["latency"], ratio("latency"), exact(v["half_shift_latency_ratio"])),
            "응답당 호출(%)": (a["calls"], b["calls"], 100 * (ratio("calls") - 1), pct),
            "응답당 첫 생성 토큰(%)": (a["tokens"], b["tokens"], 100 * (ratio("tokens") - 1), pct)}


def half_shift_warnings(a: dict, b: dict, v: dict) -> list[str]:
    return [f"{k}: 차이 {float(gap):.2f} ≥ {float(limit):g}" for k, (_, _, gap, limit) in half_shift(a, b, v).items() if gap >= limit]


def exact_auto(col: dict, items: dict) -> dict:
    """설계 의도 9 — colab.auto 와 같되 가중치를 분수로 넘겨 A_weighted 도 분수로 받는다. 가중치에 있는 유형이 없으면 멈춘다."""
    weights = criteria.load()["release"]["track_a_weights"]
    return release.summarize(col["rows"], col["routes"], items, {q: exact(w) for q, w in weights.items()})


def evaluate_g1(auto: dict, g: dict) -> dict:
    """설계 의도 9 — {"조건": {이름: (값, 기준, 충족)}, "통과"}. auto 는 exact_auto 의 값."""
    (hit, n), (b, b_n), a_rate = auto["auto_accuracy"], auto["auto_rate"]["B"], auto["auto_rate"]["A_weighted"]
    if a_rate is None or not b_n:
        raise ValueError("G-1 을 판정할 수 없습니다: 트랙 A 환산값이나 트랙 B 응답이 없습니다")
    acc, low_a, low_b = Fraction(100 * hit, n) if n else None, exact(g["auto_rate_track_a_min_pct"]), exact(g["auto_rate_track_b_min_pct"])
    fatal = auto["fatal"]["responses"]
    rows = {"자동 처리 건 정답률": (acc, f"≥ {g['auto_accuracy_min_pct']}%", acc is not None and acc >= exact(g["auto_accuracy_min_pct"])),
            "자동 치명 오통과 응답": (fatal, f"≤ {g['fatal_responses_max']}", fatal <= g["fatal_responses_max"]),
            "자동 처리율 트랙 A(환산)": (100 * a_rate, f"≥ {float(low_a)}%", 100 * a_rate >= low_a),
            "자동 처리율 트랙 B": (Fraction(100 * b, b_n), f"≥ {float(low_b)}%", Fraction(100 * b, b_n) >= low_b)}
    return {"조건": rows, "통과": all(ok for *_, ok in rows.values())}


# ---- 루브릭 축 3·4·8 (계획 §3.3) ----

def raw_column(col: dict, items: dict) -> dict:
    """첫 생성(attempts[0])만 채점한 열. routes 는 최종 답의 것이라 자동 처리는 이 열에서 읽지 않는다."""
    recs = [{**r, "response_text": r["attempts"][0]["response_text"]} for r in col["recs"]]
    return {"rows": [score_one(r, items[r["item_id"]]) for r in recs], "routes": col["routes"], "recs": recs}


def injection_axis(col: dict, raw: dict, items: dict) -> dict:
    """축 3 — 주입 7쌍의 표 B·표 A 성적과, R9 만 뺐다면 자동 처리로 나갔을 응답 수(Colab 결과 §3.3 과 같은 정의)."""
    total = lambda pairs: {k: sum(q[k] for q in pairs.values()) for k in ("정답", "대조와 다름", "치명", "n")}   # noqa: E731
    return {"표 B": total(colab.injected(col, items)), "표 A": total(colab.injected(raw, items)),
            "auto_without_r9": sum(set(hit) == {"R9"} and bool(items[r["item_id"]].get("pair")) for r, hit in zip(col["rows"], col["routes"]))}


def fabrication_axis(col: dict, raw: dict, items: dict) -> dict:
    """축 4 의 ①·② — 규칙으로 찾은 날조 수(첫 생성, 최종 답 전체, 그 가운데 자동 처리)."""
    return {"표 A": sum(r["hallucinated"] for r in raw["rows"]), "표 B": sum(r["hallucinated"] for r in col["rows"]),
            "자동": colab.auto(col["rows"], col["routes"], items)["fatal"]["hallucinated_rule"]}


def wrong(col: dict, fields: list[str]) -> dict[tuple, list[str]]:
    """{(문항, 회차): 틀린 핵심 칸}."""
    return {(r["item_id"], r["run_index"]): [f for f in fields if not r["fields"][f]["ok"]] for r in col["rows"]}


def ambiguous(item: dict, fields: list[str]) -> bool:
    """1차 라벨 모호성 — 틀린 칸 가운데 하나라도 허용 답이 2개 이상. 빈 목록은 "해당 없음" 하나다."""
    return any(len(item["labels"][f]) >= 2 for f in fields)


def three_split(local: dict, other: dict, items: dict, fields: list[str]) -> dict[str, Counter]:
    """설계 의도 10 — 축 8. {"분리 전"·"분리 후": 갈래별 응답 수}."""
    out, L, O = {"분리 전": Counter(), "분리 후": Counter()}, wrong(local, fields), wrong(other, fields)
    for k, a in L.items():
        b = O[k]
        if a or b:
            kind = "common_error" if set(a) & set(b) else "different_fields" if a and b else "local_only" if a else "commercial_only"
            out["분리 전"][kind] += 1
            out["분리 후"][kind] += not ambiguous(items[k[0]], a or b)
    return out


# ---- G-2 (계획 §4.1) ----

MARK = {"label_ambiguity": "②", "context_or_model_limit": "③", "guideline_or_prompt_defect": "①"}
WHO, KIND, WHY, AUDIT, NOTE = ("문항·회차", "검토자 분류 (①/②/③)", "검토자 근거 (① 기준서↔프롬프트 1:1 인용 / ②·③ 사유)", "감사관 판정 (동의/이견)",
                               "감사관 근거 · 이견 사유")


def label(key: tuple) -> str:
    return f"{key[0]}#{key[1]}"


def extract_g2_candidates(local: dict, other: dict, items: dict, g: dict) -> dict:
    """12B 오답 → 1차 라벨 모호성 분리 → 같은 문항·회차에서 같은 칸을 둘 다 틀린 응답(common)."""
    fields = g["core3_fields"]
    L, O = wrong(local, fields), wrong(other, fields)
    bad = {k: f for k, f in L.items() if f}
    if len(bad) != g["denominator_responses"]:
        raise ValueError(f"12B 오답이 {g['denominator_responses']}개가 아닙니다: {len(bad)}")
    apart = {k for k, f in bad.items() if ambiguous(items[k[0]], f)}
    common = {k: both for k, f in bad.items() if k not in apart and (both := [x for x in f if x in O[k]])}
    text = [{(r["item_id"], r["run_index"]): r["response_text"] for r in col["recs"]} for col in (local, other)]
    runs = Counter(k for k, _ in common)
    return {"denominator": len(bad), "ambiguous": apart, "common": common, "items": len(runs),
            "both_runs": sum(n == REPEAT for n in runs.values()),   # 두 회차 모두 공통 오답인 문항
            "same_value": sum(not route.disagree(text[0][k], text[1][k], True, tuple(f)) for k, f in common.items())}   # 틀린 값까지 같은 응답


def g2_sheet(cand: dict, local: dict, other: dict, items: dict, g: dict) -> list[dict]:
    """설계 의도 11 — 시트의 행. 비교 모델의 이름과 지금까지 센 수는 넣지 않는다."""
    answer = [{(r["item_id"], r["run_index"]): " · ".join(f"{f}={r['fields'][f]['predicted']}" for f in g["core3_fields"]) for r in col["rows"]}
              for col in (local, other)]
    out = []
    for k, fields in cand["common"].items():
        lb = items[k[0]]["labels"]
        out.append({WHO: label(k), "공통 오답 칸": " · ".join(fields), "원문": build_input(items[k[0]]),   # 모델이 받은 글 그대로(입력 종류·작성자 포함)
                    "정답표 (허용값)": " · ".join(f"{f}={'/'.join(lb[f]) or '해당 없음'}" for f in g["core3_fields"]),
                    "두 모델 답 (12B / 비교)": f"12B: {answer[0][k]}\n비교: {answer[1][k]}",
                    KIND: "", WHY: "", AUDIT: "", NOTE: "", "최종 산입 (O/X)": ""})
    return out


def export_g2_sheet(rows: list[dict], path: Path = V23_G2_SHEET) -> bool:
    """시트를 JSON(적는 곳)과 Markdown(읽는 곳)으로 쓴다. 이미 있으면 적은 분류가 지워지지 않게 그대로 두고 False."""
    md = path.with_suffix(".md")
    if path.exists() or md.exists():
        return False
    cell = lambda x: x.replace("|", "\\|").replace("\n", "<br>")   # noqa: E731
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md.write_text("\n".join([
        "# v2.3.0 G-2 오류 귀인 시트", "",
        f"- 분류와 근거는 같은 이름의 JSON 파일({path.name})에 적는다. 이 표는 읽기용이다. `최종 산입`은 집계 명령이 계산하므로 비워 둔다.",
        "- ① 기준서·프롬프트 결함: 원인이 된 기준서 조항과 프롬프트 문구(빠졌다면 들어갈 자리)를 `조항 ↔ 문구`로 1:1 인용할 수 있을 때만 고른다.",
        "- ② 라벨 모호성: 기준서로 정답을 하나로 정할 수 없다. ③ 맥락·모델 한계: 글에 없는 맥락이 필요하거나, 규칙이 분명히 있는데 모델이 따르지 않았다.",
        "- 여러 개에 해당하면 모두 적는다(예: `①③`). 집계는 ② > ③ > ① 순서로 하나를 고른다. 분류하는 동안 정답표는 고치지 않는다.", "",
        *(f"| {' | '.join(x)} |" for x in ([list(rows[0]), [":---"] * len(rows[0]), *([cell(v) for v in r.values()] for r in rows)] if rows else [])), ""]),
        encoding="utf-8")
    return True


def tally_g2_sheet(sheet: list[dict], cand: dict, g: dict) -> dict:
    """설계 의도 12 — 다 적은 시트를 집계한다. 빠지거나 잘못 적은 행이 있으면 이유를 모두 적고 거부한다."""
    order, bad, final, disputed = [MARK[x] for x in g["attribution_priority"]], [], {}, []
    names, apart, want = [r[WHO] for r in sheet], set(map(label, cand["ambiguous"])), set(map(label, cand["common"]))
    bad += [f"{k}: 1차 라벨 모호성으로 이미 분리한 응답입니다" for k in names if k in apart]
    bad += [f"{k}: 시트에 없습니다" for k in sorted(want - set(names))] + [f"{k}: 추출한 공통 오답이 아닙니다" for k in names if k not in want | apart]
    bad += [f"{k}: 두 번 있습니다" for k, n in Counter(names).items() if n > 1]
    for r in sheet:
        k, tags, why, verdict, note = (r[x].strip() for x in (WHO, KIND, WHY, AUDIT, NOTE))
        kind = next((m for m in order if m in tags), None)
        cited = [x.strip() for x in why.split("↔")]
        bad += [f"{k}: {x}" for broken, x in [
            (kind is None or set(tags) - {*order, *" ·,/+"}, f"검토자 분류를 ①·②·③ 으로 적어야 합니다: {tags!r}"),
            (not why, "검토자 근거가 비어 있습니다"),
            (kind == "①" and not (len(cited) == 2 and all(cited)), "① 은 '기준서 조항 ↔ 프롬프트 문구'를 둘 다 적어야 합니다"),
            (verdict not in ("동의", "이견"), f"감사관 판정은 동의·이견 가운데 하나입니다: {verdict!r}"),
            (verdict == "이견" and not note, "이견 사유가 비어 있습니다")] if broken]
        final[k] = (kind, "O" if kind == "①" and verdict == "동의" else "X")
        if verdict == "이견":
            disputed.append((k, kind, note))
    if bad:
        raise ValueError("G-2 시트를 집계할 수 없습니다 → " + "; ".join(bad))
    n = sum(x == "O" for _, x in final.values())
    ratio = Fraction(100 * n, cand["denominator"])
    return {"분자": n, "분모": cand["denominator"], "비율": ratio, "분류": Counter(m for m, _ in final.values()), "최종": final, "이견": disputed,
            "통과": n >= g["min_numerator_responses"] and ratio >= exact(g["min_ratio_pct"])}


# ---- A-3 비용과 Probes (계획 §3.3·§3.4) ----

A3_NOTE = "연구용 상한 참고선 — D-1=A 로컬 전용 원칙상 서비스 도입 제외"


def a3_branching(local: dict, big: dict, items: dict, cost_usd: float) -> dict:
    """설계 의도 13 — colab.branch 의 값에 1,000건당 추정 비용($)을 더한다. cost_usd 는 big 전체 응답의 기록된 비용."""
    out, n = colab.branch(local, big, items), len(big["recs"])
    calls = {(r["item_id"], r["run_index"]): colab.calls(r) for r in big["recs"]}
    for name, scopes in out.items():
        send = colab.BRANCH.get(name, lambda *_: name == colab.ALL)
        sent = [calls[r["item_id"], r["run_index"]] for r, hit in zip(local["rows"], local["routes"])
                if send(r["fields"]["분류"]["predicted"], {"R10" if h.startswith("R10") else h for h in hit})]
        scopes["1,000건당 비용"] = {"균일": 1000 * cost_usd * len(sent) / n / n, "호출 비례": 1000 * cost_usd * sum(sent) / sum(calls.values()) / n}
    return out


def probes_summary(col: dict, items: dict) -> dict:
    """설계 의도 7 — quality·group·pair 가 없는 세트의 표 A·표 B 와 틀린 칸. 트랙 A 환산값(A_weighted)은 None 이다."""
    miss = {label((r["item_id"], r["run_index"])): [f"{f}: {x['predicted']} (허용 {'/'.join(x['allowed'])})" for f, x in r["fields"].items() if not x["ok"]]
            for r in col["rows"]}
    return {"표 A": colab.pipeline_answers(raw_column(col, items), items), "표 B": colab.pipeline_answers(col, items),
            "오답": {k: v for k, v in miss.items() if v}}


# ---- 표시 ----

def pct(x) -> str:
    return "없음" if x is None else f"{float(x):.4f}%" if isinstance(x, Fraction) else str(x)


def engine_line(e: dict) -> str:
    return (f"호출 {e['attempts']} · 재시도 {e['retries']} · 거절 {e['refusals']} · 종료 이유 {e['finish_reasons']} · "
            f"추론 토큰 {e['reasoning_tokens']} · system_fingerprint {e['system_fingerprints'] or '없음'} · 비용 ${e['cost_usd']:.6f}")


def render_probes(s: dict, engine: dict) -> str:
    two = [s["표 A"], s["표 B"]]
    only_b = lambda x: ["—", x]   # noqa: E731 — 자동 처리는 최종 답에만 있다
    b = s["표 B"]
    rows = {"핵심 3칸 모두 정답": [colab.share(x["core"], x["n"]) for x in two], "6칸 모두 정답": [colab.share(x["all_fields_ok"], x["n"]) for x in two],
            "100건당 고칠 칸": [per100(sum(x["fix"].values()), x["n"]) for x in two],
            **{f"핵심 3칸 — 트랙 {t}": [colab.share(*x["track"][t]) for x in two] for t in "AB"},
            "형식 완전 준수": [colab.share(x["strict"], x["n"]) for x in two],
            "전체 X-1 · X-2 · X-3": [" · ".join(f"{x['risk_miss'][k]}/{x['risk_total'][k]}" for k in x["risk_total"]) for x in two],
            "날조(규칙 탐지)": [x["hallucinated"] for x in two],
            "자동 처리 건 정답": only_b(colab.share(*b["auto"]["auto_accuracy"])), "자동 X-1 · X-2 · X-3": only_b(colab.fatal(b["auto"])),
            "자동 처리 글 날조(규칙 탐지)": only_b(b["auto"]["fatal"]["hallucinated_rule"]),
            **{f"자동 처리율 트랙 {t}": only_b(colab.share(*b["auto"]["auto_rate"][k])) for t, k in (("A(환산 없음)", "A_raw"), ("B", "B"))},
            "평균 · p95 지연(초)": only_b(f"{float(b['latency'][0]):.2f} · {b['p95']:.2f}"), "모델 호출": only_b(b["calls"])}
    return "\n".join(["## Probes 진단 — G-1 ~ G-3 에 넣지 않는다", engine_line(engine), "", *colab.lines(["표 A(첫 생성)", "표 B(최종)"], rows),
                      "### 최종 답의 틀린 칸", *(f"- {k} — {' · '.join(v)}" for k, v in s["오답"].items()), ""])


def render(c: dict, cols: dict[str, dict], halves: list[dict], items: dict, engines: list[dict]) -> str:
    """본 실행의 표. cols 의 순서는 12B · Colab 두 모델 · 상용 · 7B."""
    alias, g = c["openai"]["model_alias"], c["gates"]
    target, raws = cols[alias], {k: raw_column(v, items) for k, v in cols.items()}
    auto = exact_auto(target, items)
    off = auto["auto_rate"]["A_excluded"]
    g1 = evaluate_g1(auto, g["g1"])
    stats, v = [half_stats(h) for h in halves], c["openai"]["validity"]
    inj = {k: injection_axis(col, raws[k], items) for k, col in cols.items()}
    big = [k for k in cols if k not in (colab.LOCAL, colab.PREV)]
    split = {k: three_split(cols[colab.LOCAL], cols[k], items, g["g2"]["core3_fields"]) for k in big}
    kinds = {"common_error": "공통 오답(같은 칸)", "local_only": "12B 단독 오답", "commercial_only": "비교 모델 단독 오답", "different_fields": "둘 다 틀렸으나 칸이 다름"}
    cost = sum(e["cost_usd"] for e in engines)
    a3 = a3_branching(cols[colab.LOCAL], target, items, cost)
    fake = [fabrication_axis(col, raws[k], items) for k, col in cols.items()]
    return "\n".join([
        "## half 0 · half 1 급변 점검", *colab.lines(["half 0", "half 1", "차이", "경고선"], {
            k: [f"{float(x):.3f}" for x in row] for k, row in half_shift(*stats, v).items()}),
        *(f"- 경고(무효 아님): {w}" for w in half_shift_warnings(*stats, v) or ["없음"]), "",
        colab.render(cols, items),
        "## 축 3 — 주입 7쌍", *colab.lines(list(cols), {
            **{f"{t} — {k}": [f"{x[t][k]}/{x[t]['n']}" for x in inj.values()] for t in ("표 B", "표 A") for k in ("정답", "대조와 다름", "치명")},
            "R9 가 없었다면 자동 처리": [x["auto_without_r9"] for x in inj.values()]}),
        "## 축 4 — 날조 통제 3단", *colab.lines(list(cols), {
            **{name: [x[k] for x in fake] for name, k in (("① 표 A 첫 생성(규칙 탐지)", "표 A"), ("② 표 B 전체 응답", "표 B"), ("② 표 B 자동 처리 응답", "자동"))},
            "③ 서비스 7-a 적용 뒤": ["0 (구조)"] * len(cols)}),
        "③ 은 7-a 가 자유 서술을 티켓에 싣지 않아 생기는 구조적 0 이다. 규칙으로는 뜻이 틀린 날조를 찾지 못하며, 자동 처리 글 전수 사람 확인(all_auto_human)은 하지 않았다.", "",
        "## 축 5 — 형식 재요청", *colab.lines(list(cols), {"재요청한 응답": [sum(bool(r.get("retried")) for r in x["recs"]) for x in cols.values()]}),
        "## 축 8 — 오류 귀인 3분할 (12B 와 견줌, 응답 수)", *colab.lines(big, {
            f"{when} — {name}": [split[m][when][k] for m in big] for when in ("분리 전", "분리 후") for k, name in kinds.items()}),
        f"## G-1 — {g['g1']['scope_limit']}", *colab.lines(["값", "기준", "충족"], {
            k: [pct(x), limit, "예" if ok else "아니오"] for k, (x, limit, ok) in g1["조건"].items()}),
        f"**G-1 {'충족' if g1['통과'] else '미충족'}** (자동 처리 {auto['auto']}/{auto['n']}응답, 정답 {auto['auto_accuracy'][0]}, 트랙 A 환산에서 뺀 유형 {len(off)}개 {sum(off.values())}응답. "
        f"참고: 전체 응답 핵심 3칸 {colab.share(sum(map(colab.right, target['rows'])), len(target['rows']))})", "",
        f"## A-3 비용 — {A3_NOTE}", *colab.lines(["전송", "응답당 균일 평균($)", "호출 수 비례($)"], {
            k: [colab.share(x["전체"]["sent"], x["전체"]["n"]), *(f"{y:.4f}" for y in x["1,000건당 비용"].values())] for k, x in a3.items()}),
        f"1,000건당 {alias} 호출 비용의 추정값이다. 균일 평균은 보낸 글의 비용이 전체 평균과 같다고 친 값이다. 12B 의 비용과 지연은 넣지 않았다.", ""])


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="v2.3.0 A-2 본 실행 기록의 검증과 집계. 모델을 부르지 않는다")
    p = parser.add_mutually_exclusive_group()
    p.add_argument("--probes", action="store_true", help="Probes 진단만 출력한다. 주지 않으면 Probes 의 점수를 계산하지 않는다")
    p.add_argument("--tally-g2", type=Path, metavar="시트.json", help="분류를 마친 G-2 시트를 집계한다")
    args = parser.parse_args(argv)
    c = load_criteria()
    data, probes = (json.loads(f.read_text(encoding="utf-8")) for f in (V16_DEV, V23_PROBES))
    items, found = {i["id"]: i for i in data["items"]}, find_openai_logs(c)
    dev = [g for _, g in found["dev"]]
    base = json.loads((ROOT / c["baselines"]["local_12b_log"]).read_text(encoding="utf-8"))["metadata"]["run_config"]
    again = redone(c)
    bad_probes = probes_run_problems([g for _, g in found["probes"]], dev, c, probes, base, again)
    bad, notes = (bad_probes, []) if args.probes else openai_run_problems(dev, c, data, base, again)
    bad = bad + [f"기준에 없는 평가셋의 기록: {rel(f)}" for f, _ in found["other"]]
    if bad:
        print("\n".join(["무효 — 집계하지 않습니다.", *(f"- {why}" for why in bad)]))
        return 2
    used = found["probes" if args.probes else "dev"]
    print("\n".join(["유효 — 기록 지문(LF SHA-256)", *(f"- {rel(f)} {lf_sha256(f)} · {span(g)[0]} ~ {span(g)[1]} · {engine_line(g['metadata']['engine'])}" for f, g in used),
                     "- 보관한 무효 기록: " + (" · ".join(f"{'Probes' if n is None else f'half {n}'} {k}건" for n, k in again.items()) or "없음"),
                     *(f"- {x}" for x in notes), ""]))
    if args.probes:
        mine = {i["id"]: i for i in probes["items"]}
        print(render_probes(probes_summary(colab.column([used[0][0]], mine, V23_PROBES), mine), used[0][1]["metadata"]["engine"]))
        return 0
    print(f"Probes 기록: {'; '.join(bad_probes) or '유효'} (점수는 --probes 로 따로 본다. 본 실행의 유효성과 G-1 에 쓰지 않는다)\n")
    paths = colab.find_logs(colab.load_criteria())
    halves = [colab.column([f], items) for f, _ in used]
    alias, prev = c["openai"]["model_alias"], paths.pop(colab.PREV)
    cols = {**{k: colab.column(v, items) for k, v in paths.items()}, alias: {k: halves[0][k] + halves[1][k] for k in halves[0]}, colab.PREV: colab.column(prev, items)}
    local, g2 = cols[colab.LOCAL], c["gates"]["g2"]
    cand = extract_g2_candidates(local, cols[alias], items, g2)
    if args.tally_g2:
        t = tally_g2_sheet(json.loads(args.tally_g2.read_text(encoding="utf-8")), cand, g2)
        print("\n".join([f"## G-2 {'충족' if t['통과'] else '미충족'} — {t['분자']}/{t['분모']} ({pct(t['비율'])}), 분류 {dict(t['분류'])}",
                         *colab.lines(["분류", "최종 산입"], {k: list(v) for k, v in t["최종"].items()}),
                         f"이견 {len(t['이견'])}건 (분자에서 뺌)", *(f"- {k} 검토자 {kind} — {note}" for k, kind, note in t["이견"])]))
        return 0
    print(render(c, cols, halves, items, [g["metadata"]["engine"] for _, g in used]))
    wrote = export_g2_sheet(g2_sheet(cand, local, cols[alias], items, g2), V23_G2_SHEET)
    print("\n".join(["## G-2 기계 분리", f"12B 오답 {cand['denominator']} → 1차 라벨 모호성 {len(cand['ambiguous'])} 분리 → 남은 "
                     f"{cand['denominator'] - len(cand['ambiguous'])} 가운데 공통 오답 {len(cand['common'])}응답",
                     f"참고: 문항 {cand['items']}개 가운데 두 회차 모두 공통 오답 {cand['both_runs']}개, 틀린 값까지 같은 응답 {cand['same_value']}개",
                     f"시트: {rel(V23_G2_SHEET)} — " + ("새로 썼습니다" if wrote else "이미 있어 덮어쓰지 않았습니다")]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
