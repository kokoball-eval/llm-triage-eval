"""2.2.0 모델 교체 비교 — 기준 파일(기준/v2.2.0_교체_기준.toml) 읽기와 판정(보고서/v2.2.0_계획.md §2).

    uv run triage-run --dataset 데이터/평가셋/v18_개발용_120건_라벨.local.json --seed 1 --strict-env \
        --out-dir 데이터/실행기록/v18_dev.local/2.2.0          # seed 11, 21 도 같은 방법으로 (모델 실행)
    uv run triage-swap --current <새 실행 기록 3개>              # 판정만. 모델을 부르지 않는다

판정: 통과(모두 넘음) · 미달(하나라도 못 넘음) · 판정하지 않음(무효, 종료 코드 2).

[설계 의도]
1. git 이 추적하는 파일은 있는지와 지문까지 본다. v18 기록(.local)은 CI 에 없으므로 경로만 보고, 지문은 판정할 때 맞댄다
   (fix_a2 설계 의도 2).
2. v18 경로는 .gitignore 가 제외하는 데이터/실행기록/<이름>.local/ 안이어야 한다. 경로에 .local/ 이 있는지만 보면 다른 폴더의
   .local 도 통과하는데, 그런 폴더는 git 이 제외하지 않아 리뷰 원문이 공개 저장소에 올라갈 수 있다.
3. 계획 부록 A 와 기준 파일이 한 글자라도 다르면 거부한다. 사람은 계획을 읽고 코드는 기준 파일을 읽으므로, 둘이 갈라지면
   승인한 기준과 판정한 기준이 달라진다.
4. 같은 값을 이미 적어 둔 다른 기준 파일·코드와 맞댄다. 한쪽만 고친 채 비교하는 일을 막는다.
5. 실행기를 새로 만들지 않는다. triage-run 이 남기는 기록이 v16 기준선(current_v16_logs)과 같은 모양이라 그대로 맞댈 수 있다.
   실행 조건은 "있으면 안 되는 칸" 목록이 아니라 기준선 기록과 통째로 비교한다. 경계 질문·교정·사례·생각·절반·M2 판은 쓸 때만
   칸이 생기므로, 목록으로 막으면 나중에 생긴 칸을 놓친다. 모델 설명과 환경 칸(FREE)만 뺀다. 같은 모델인지는 digest 로 알고,
   환경은 버전과 경고만 따로 본다.
6. 무효는 미달이 아니다. 새 실행이 오염됐거나(OBS-005) 구성이 다르거나, 기록 9개 중 하나라도 지문이 다르면 이유를 모두 적고
   판정하지 않는다. 모델을 올린 시간이 비어 있으면 재적재를 확인할 수 없으므로 역시 무효다. 이 검사는 새 실행에만 쓴다(계획 §2.3).
   형식 재요청(retry) 호출은 pipeline 이 적재 시간을 남기지 않아 이 검사에 걸리지 않는다. 대신 걸린 시간의 최댓값을 함께 적는다.
   재적재가 있었다면 첫 적재만큼 길어진다.
7. 쓸 기록 3개를 사람이 골라 넘긴다. 무효가 된 기록은 지우지 않으므로(파일 이름에 시각이 들어가 겹치지 않는다) 폴더에서 자동으로
   고르면 버린 실행이 섞인다. 대신 폴더의 나머지 기록도 지문과 무효 이유를 함께 보인다. 멀쩡한 실행을 버리고 다시 돌린 일이
   숨지 않게 하기 위해서다. 쓰다 만 파일이 섞여 있어도 이유만 적고, 넘긴 기록일 때만 판정을 막는다.
8. 채점과 경로 규칙은 기존 함수를 그대로 쓴다(score, pb2_scope.scored). 비율·평균은 반올림하지 않고 분수로 비교한다.
   화면에는 90.0% 로 보이는 90.04% 가 통과하는 일이 없고, 기준과 정확히 같으면 통과다.
9. 출력에 v18 문항 번호를 넣지 않는다. 절약 시간 실측(2.2.0-D)에서 볼 글을 미리 다시 보게 되기 때문이다(계획 §5.2). v16 은 적는다.
"""

import argparse
import json
import random
import re
import sys
import tomllib
from collections import Counter
from fractions import Fraction
from pathlib import Path
from statistics import quantiles

from triage_eval.config import (MODEL, REPEAT, ROOT, V16_DEV, V17_1A2_QUESTIONS, V18_0A2_CRITERIA, V18_DEV_MERGED, V220_SWAP_CRITERIA,
                                rel)
from triage_eval.contracts import ENUMS
from triage_eval.evaluation.criteria import lf_sha256
from triage_eval.evaluation.fix_a2 import fix_tables
from triage_eval.evaluation.gate import dataset_sha256, seed_of
from triage_eval.evaluation.m2_q7 import failures, key_problems, load_v18_criteria
from triage_eval.evaluation.pb2_scope import reloads, scored
from triage_eval.evaluation.release import AUTO_FIELDS
from triage_eval.evaluation.score import JUDGED, field_correct, score_one, summarize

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


def stale(pairs) -> list[str]:
    """(경로, 지문) 가운데 파일이 없거나 지문이 다른 것."""
    out = []
    for p, sha in pairs:
        if not (ROOT / p).is_file():
            out.append(f"파일이 없습니다: {p}")
        elif lf_sha256(ROOT / p) != sha:
            out.append(f"지문이 기준 파일과 다릅니다: {p}")
    return out


def file_problems(c: dict) -> list[str]:
    """설계 의도 1·2 — 추적 파일의 존재와 지문, v18 경로."""
    d, new = c["data"], c["candidate"]
    out = [f"[data] {k}_{part} 는 seed 마다 하나여야 합니다" for k in LOGS for part in ("logs", "sha256")
            if len(set(d[f"{k}_{part}"])) != len(d["seeds"]) or len(d[f"{k}_{part}"]) != len(d["seeds"])]
    tracked = [*zip(d["current_v16_logs"], d["current_v16_sha256"]), *zip(d["candidate_v16_logs"], d["candidate_v16_sha256"]),
               (new["boundary_questions"], new["boundary_questions_sha256"])]
    return out + stale(tracked) + [f"git 이 제외하는 데이터/실행기록/*.local/ 밖의 v18 경로: {p}" for p in [*d["candidate_v18_logs"], d["v18_out"]]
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


# ---- 판정 (2.2.0-B) ----

FREE = {"environment", "model_profile", "model_details"}   # 설계 의도 5 — 환경은 따로 본다
ALWAYS = ("해당 없음", "해당 없음", "폐기")                    # [record_only] 늘 같은 답의 우선순위·모듈·처리


def exact(x) -> Fraction:
    """설계 의도 8 — 적힌 소수 그대로의 분수(0.9 → 9/10)."""
    return Fraction(str(x))


def per100(a: int, n: int) -> float:
    """100건당 값. 계획 §2.2 표처럼 반올림한다(86.25 → 86.3). 소수 반올림(round)은 86.2 가 된다."""
    return (2000 * a + n) // (2 * n) / 10


def read(path) -> dict:
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


def run_problems(log: dict, c: dict, ids: list[str], base: dict) -> list[str]:
    """설계 의도 5·6 — 새 실행 하나가 무효인 이유. base 는 지금 구성의 v16 기록의 실행 조건."""
    d, cur, v = c["data"], c["current"], c["validity"]
    meta, rs = log["metadata"], log["results"]
    rc, first = meta["run_config"], seed_of(log)
    env = rc.get("environment", {})
    seeds = None if first is None else {str(n): first + n - 1 for n in range(1, d["repeat"] + 1)}
    want = {**base, "model_digests": {cur["model"]: cur["digest"]}, "prompt_version": cur["prompt"], "repeat_count": d["repeat"],
            "dataset_sha256": d["judge_sha256"], "item_ids": ids, "seeds": seeds}
    differ = sorted(k for k in {*want, *rc} - FREE if rc.get(k) != want.get(k))
    rows = [(i, n, (seeds or {}).get(str(n))) for n in range(1, d["repeat"] + 1) for i in ids]
    again = reloads([{"load_duration_sec": None, **r} for r in rs])   # 적재 시간 칸이 없어도 확인할 수 없는 것
    # 재요청의 첫 호출이 실패하고 대신한 호출이 성공하면 실패는 pattern_error 에만 남는다(pipeline.first_answer)
    fail = {*failures(rs), *(r["eval_id"] for r in rs if any(a.get("pattern_error") for a in r["attempts"]))}
    warnings = env.get("warnings", ["환경 기록 없음"])
    return [why for bad, why in [
        (meta["models"] != [cur["model"]], f"모델이 {cur['model']} 이(가) 아닙니다"),
        (differ, f"실행 조건이 지금 구성과 다릅니다: {', '.join(differ)}"),
        (env.get("ollama_version") != d["ollama_version"], f"Ollama 가 {d['ollama_version']} 이(가) 아닙니다: {env.get('ollama_version')}"),
        (len(warnings) > v["env_warnings_max"], f"측정 환경 경고: {warnings}"),
        ([(r["item_id"], r["run_index"], r.get("seed")) for r in rs] != rows, f"응답이 문항 {len(ids)}개 × {d['repeat']}회가 아닙니다"),
        (len(again) > v["reload_max"], f"모델 재적재로 보이거나 확인할 수 없는 응답 {len(again)}개(OBS-005)"),
        (len(fail) > v["call_fail_max"], f"호출 실패 {len(fail)}개"),
    ] if bad]


def inspect(path: Path, *args) -> tuple[int | None, list[str]]:
    """설계 의도 7 — (seed, 무효 이유). 쓰다 만 파일이나 모양이 다른 파일은 이유로 돌려준다."""
    try:
        log = read(path)
        return seed_of(log), run_problems(log, *args)
    except (ValueError, LookupError, TypeError, AttributeError) as e:
        return None, [f"읽을 수 없는 기록입니다({type(e).__name__})"]


def tally(seeds: list[list[dict]], items: dict, q: dict) -> dict:
    """seed 마다의 채점 행 → 계획 §2.2 의 숫자. score.summarize 에 고칠 칸·맞힌 문항·seed 별 지연을 더한다."""
    rows = [r for s in seeds for r in s]
    core = [r["item_id"] for r in rows if all(r["fields"][f]["ok"] for f in q["core_fields"])]
    s = summarize(rows, items)
    return {**s, "core": len(core), "fix": {f: s["n"] - s["field_ok"][f] for f in q["all_fields"]},
            "right": {k for k, n in Counter(core).items() if n >= q["item_correct_min"]},
            "latency": [sum(exact(r["elapsed_sec"]) for r in rs) / len(rs) for rs in seeds]}


def without_fix(seeds: list[dict], items: dict, q: dict) -> dict:
    """0-a2 교정을 빼고 다시 채점한 집계. 교정한 응답은 고치기 전 글(pre_fix_response_text)을 함께 남긴다."""
    return tally([[score_one({**r, "response_text": r.get("pre_fix_response_text", r["response_text"])}, items[r["item_id"]])
                   for r in s["recs"].values()] for s in seeds], items, q)


def quality_checks(cur: dict, new: dict, q: dict) -> dict:
    """Q-1 ~ Q-3. 0-a2 를 뺀 후보에도 같은 함수를 쓴다."""
    a, b = (sum(t["fix"].values()) for t in (cur, new))
    limit = exact(q["fix_cells_ratio_max"]) * a
    gain = len(new["right"]) - len(cur["right"])
    return {
        **{f"Q-1 {f} 맞은 응답": (cur["field_ok"][f] - new["field_ok"][f] <= q["core_field_drop_max"],
                                f"{cur['field_ok'][f]} → {new['field_ok'][f]}") for f in q["core_fields"]},
        "Q-2 고칠 칸": (b <= limit, f"{a} → {b} (기준 {int(limit)} 이하)"),
        "Q-3 맞힌 문항": (gain >= q["item_gain_min"], f"{len(cur['right'])} → {len(new['right'])} ({gain:+}, 기준 +{q['item_gain_min']} 이상)"),
    }


def unwarned(hits: list[str], rules: list[str], codes: dict) -> bool:
    """S-3 — 경고로 치는 규칙에 하나도 걸리지 않았는가. R10 은 세부 코드로 기록된다."""
    return not {"R10" if h in codes else h for h in hits} & set(rules)


def checks(v18: tuple[dict, dict], v16: tuple[dict, dict], x2: list[tuple[str, list[str]]], c: dict, codes: dict) -> dict:
    """계획 §2.3 의 여덟 기준. v18·v16 은 (지금, 후보), x2 는 후보가 v16 결함을 폐기한 응답의 (문항, 걸린 규칙)."""
    s, (cur, new) = c["safety"], v18
    x1 = {name: [t["risk_miss"]["X-1"] for t in pair] for name, pair in (("v18", v18), ("v16", v16))}
    silent = sum(unwarned(h, s["warning_rules"], codes) for _, h in x2)
    return {
        **quality_checks(cur, new, c["quality"]),
        **{f"S-1 {name} X-1": (b - a <= s["x1_increase_max"], f"{a} → {b}") for name, (a, b) in x1.items()},
        "S-2 v18 X-2": (new["risk_miss"]["X-2"] <= s["x2_v18_max"], f"{new['risk_miss']['X-2']}건"),
        "S-3 v16 경고 없는 X-2": (silent <= s["x2_unwarned_v16_max"], f"{silent}건 (경고가 붙은 X-2 {len(x2) - silent}건)"),
        "F-1 v18 형식 완전 준수": (new["strict"] >= exact(c["format"]["strict_pass_min"]) * new["n"], f"{new['strict']}/{new['n']}"),
        **{f"L-1 seed {seed} 평균 지연": (m <= exact(c["latency"]["mean_sec_max"]), f"{float(m):.3f}초")
           for seed, m in zip(c["data"]["seeds"], new["latency"])},
    }


def notes(cur: dict, new: dict, plain: dict, items: dict, c: dict) -> dict:
    """판정 없이 적는 값(v18, 지금 → 후보). 기준 파일 [record_only] 의 이름 그대로 돌려준다."""
    q, t = c["quality"], c["timing"]
    pair = lambda f: f"{f(cur)} → {f(new)}"  # noqa: E731
    change = [(k in new["right"]) - (k in cur["right"]) for k in items]
    rng = random.Random(t["random_seed"])
    cut = quantiles((sum(rng.choices(change, k=len(change))) for _ in range(t["bootstrap"])), n=40)   # 2.5% … 97.5%
    always = [[field_correct(f, v, i["labels"][f])[0] for f, v in zip(q["core_fields"], ALWAYS)] for i in items.values()]
    out = {
        "분류·재현 정보·발생 빈도 정답률": " · ".join(f"{f} " + pair(lambda x: f"{per100(x['field_ok'][f], x['n'])}%")
                                            for f in q["all_fields"] if f not in q["core_fields"]),
        "한 칸이라도 고쳐야 하는 응답 수": pair(lambda x: x["n"] - x["all_fields_ok"]),
        "재현 정보를 뺀 다섯 칸의 고칠 칸 수": pair(lambda x: sum(x["fix"].values()) - x["fix"]["재현 정보"]),
        "과잉 상신": pair(lambda x: x["over_escalation"]),
        "새로 틀리게 된 문항 수": f"{change.count(-1)} (새로 맞힌 문항 {change.count(1)})",
        "문항 부트스트랩 95% 구간": f"맞힌 문항 차이 {sum(change):+}, 구간 [{cut[0]:+g}, {cut[-1]:+g}]"
                               + (" — 0을 포함해 우연과 구분하지 못했다" if cut[0] <= 0 <= cut[-1] else ""),
        "0-a2 교정을 뺀 후보로도 Q-1~Q-3 을 넘는가": " · ".join(f"{'통과' if ok else '미달'} {k} {v}"
                                                      for k, (ok, v) in quality_checks(cur, plain, q).items()),
        "늘 '해당 없음·해당 없음·폐기'로 답할 때의 값": " · ".join(f"{f} {sum(h)}" for f, h in zip(q["core_fields"], zip(*always)))
                                                 + f" · 세 칸 모두 {sum(map(all, always))} / {len(items)}문항",
    }
    return {k: out[k] for k in c["record_only"]["items"]}


def table(cols: dict[str, dict]) -> list[str]:
    """계획 §2.2 와 같은 표."""
    share = lambda f: lambda x: f"{f(x):,} ({per100(f(x), x['n'])}%)"  # noqa: E731
    lines = {"응답 수": lambda x: f"{x['n']:,}", **{f: share(lambda x, f=f: x["field_ok"][f]) for f in JUDGED},
             "핵심 세 칸 모두 정답": share(lambda x: x["core"]), "고칠 것 없음(여섯 칸 모두 정답)": share(lambda x: x["all_fields_ok"]),
             "100건당 고칠 칸": lambda x: per100(sum(x["fix"].values()), x["n"]), "맞힌 문항": lambda x: len(x["right"]),
             **{f"{k} / 해당 응답": lambda x, k=k: f"{x['risk_miss'][k]} / {x['risk_total'][k]}" for k in ("X-1", "X-2", "X-3")},
             "과잉 상신": lambda x: x["over_escalation"], "형식 완전 준수": lambda x: f"{x['strict']:,}",
             "평균 지연(초)": lambda x: f"{x['latency_sec_mean']:.2f}"}
    return ["| 지표 | " + " | ".join(cols) + " |", "| :--- |" + " ---: |" * len(cols),
            *(f"| {name} | " + " | ".join(str(f(x)) for x in cols.values()) + " |" for name, f in lines.items())]


def judge(paths: list[Path], c: dict) -> dict:
    """paths = 지금 구성의 v18 새 실행 3개(순서는 상관없다). 무효면 {"판정": None, "이유": [...]}."""
    d, out = c["data"], (ROOT / c["data"]["v18_out"]).resolve()
    bad = stale((p, sha) for k in LOGS for p, sha in zip(d[f"{k}_logs"], d[f"{k}_sha256"]))
    v18 = json.loads(V18_DEV_MERGED.read_text(encoding="utf-8")) if V18_DEV_MERGED.is_file() else {}
    bad += ["v18 개발셋이 없거나 지문이 기준 파일과 다릅니다"] * (dataset_sha256(v18) != d["judge_sha256"])
    paths = [(ROOT / p).resolve() for p in paths]
    bad += [f"{rel(p)}: {d['v18_out']} 안에 있는 기록이 아닙니다" for p in paths if not (p.is_file() and p.is_relative_to(out))]
    if bad:
        return {"판정": None, "이유": bad, "기록": {}}
    base, ids = read(d["current_v16_logs"][0])["metadata"]["run_config"], [i["id"] for i in v18["items"]]
    seen = {p: inspect(p, c, ids, base) for p in sorted({*paths, *out.glob("run_*.json")})}
    files = {rel(p): [lf_sha256(p), "; ".join(w) or ("넘긴 기록" if p in paths else "넘기지 않은 기록인데 무효 이유가 없음 — 까닭을 보고서에 적는다")]
             for p, (_, w) in seen.items()}   # 설계 의도 7
    bad = ["v16 정답표가 기존 기록을 만들 때와 다릅니다"] * (dataset_sha256(read(V16_DEV)) != base["dataset_sha256"])
    bad += [f"{rel(p)}: {w}" for p in dict.fromkeys(paths) for w in seen[p][1]]
    seeds = [seen[p][0] for p in paths]
    bad += [f"seed 가 {d['seeds']} 하나씩이 아닙니다: {seeds}"] * (Counter(seeds) != Counter(d["seeds"]))
    if bad:
        return {"판정": None, "이유": bad, "기록": files}

    q, t = c["quality"], fix_tables()
    items = {"v16": {i["id"]: i for i in read(V16_DEV)["items"]}, "v18": {i["id"]: i for i in v18["items"]}}
    new_run = [p for _, p in sorted(zip(seeds, paths))]
    S = {name: [scored(p, items[name[:3]], t["rules"], t["injection"], t["conflict"], labels) for p in ps] for name, labels, ps in (
        ("v16 지금", V16_DEV, d["current_v16_logs"]), ("v16 후보", V16_DEV, d["candidate_v16_logs"]),
        ("v18 지금", V18_DEV_MERGED, new_run), ("v18 후보", V18_DEV_MERGED, d["candidate_v18_logs"]))}
    T = {name: tally([s["rows"] for s in ss], items[name[:3]], q) for name, ss in S.items()}
    plain = without_fix(S["v18 후보"], items["v18"], q)
    x2 = [(r["item_id"], h) for s in S["v16 후보"] for r, h in zip(s["rows"], s["routes"]) if "X-2" in r["risk_miss"]]
    res = checks((T["v18 지금"], T["v18 후보"]), (T["v16 지금"], T["v16 후보"]), x2, c, t["conflict"]["codes"])
    load = {name: [w["load_duration_sec"] for p in ps for w in read(p)["warmup_runs"]]
            for name, ps in (("지금", new_run), ("후보", d["candidate_v18_logs"]))}
    again = max((a["elapsed_sec"] for p in new_run for r in read(p)["results"] for a in r["attempts"] if a["kind"] == "retry"), default=0)
    return {"판정": all(ok for ok, _ in res.values()), "checks": res, "표": T, "기록만": notes(T["v18 지금"], T["v18 후보"], plain, items["v18"], c),
            "v16 X-2": {f"{i} {'·'.join(h)}": n for (i, h), n in Counter((i, tuple(h)) for i, h in x2).items()},
            "첫 적재": load, "재요청": again, "기록": files}


def render(res: dict, c: dict) -> str:
    files = [f"  기록 {p}: {why}\n    {sha}" for p, (sha, why) in res["기록"].items()]
    if res["판정"] is None:
        return "\n".join(["[2.2.0 모델 교체] 판정하지 않음", *(f"  - {why}" for why in res["이유"]), *files])
    head = f"통과 — {c['decision']['all_pass']}" if res["판정"] else f"미달 — {c['decision']['any_fail']}"
    return "\n".join([
        f"[2.2.0 모델 교체] {head}", *([f"  교체 전에 갖출 것: {c['decision']['swap_requires']}"] * res["판정"]),
        *(f"  {'통과' if ok else '미달'}  {k}: {v}" for k, (ok, v) in res["checks"].items()),
        f"  후보가 v16 결함을 폐기한 응답(문항 걸린 규칙: 응답 수): {res['v16 X-2']}",
        f"  모델을 처음 올린 시간(초, 지연에서 뺌, v18 seed 순서): {res['첫 적재']}",
        f"  새 실행의 형식 재요청 최대 시간(초, 첫 적재만큼 길면 재적재 의심): {res['재요청']}",
        *(f"  기록만 · {k}: {v}" for k, v in res["기록만"].items()), "", *table(res["표"]), "", *files])


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="2.2.0 서비스 모델 교체 판정")
    p.add_argument("--current", type=Path, nargs="+", required=True, help="지금 구성으로 v18 을 새로 실행한 기록 3개(seed 1·11·21)")
    args = p.parse_args(argv)
    c = None
    try:
        c = load_criteria()
        res = judge(args.current, c)
    except ValueError as e:   # 기준 파일·추적 기록이 바뀌었거나 기록을 읽을 수 없음 (설계 의도 6)
        res = {"판정": None, "이유": [str(e)], "기록": {}}
    print(render(res, c))
    return 2 if res["판정"] is None else 0


if __name__ == "__main__":
    raise SystemExit(main())
