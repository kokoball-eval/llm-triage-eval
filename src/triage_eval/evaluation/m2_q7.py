"""v1.8 0-b2 — 결함 응답에만 M2 질문 7(R7 없음) 후단 덧붙이기 판정(보고서/v1.8_0-b_계획.md §4).

    uv run triage-0b2 --control <seed 1> <seed 11> <seed 21> --candidate <…3> \
        [--shaken-control <흔든 기록 순서대로 2 또는 5> --shaken-candidate <…>]
    uv run triage-0b2 --v18-check --control <v1 덧붙이기 seed 순서 3> --candidate <v4 덧붙이기 3>   # 채택 뒤 확인(§4.5)

[설계 의도]
1. 숫자·기록 경로·모델 digest 는 모두 기준 파일(기준/v1.8_0-b2_기준.toml)에서 읽는다. 결과를 보기 전에 커밋한 값으로만 판정한다.
   덧붙인 기록의 확인(원 기록·판·지문·재적재)과 R9·R10 채점은 0-b1 판정(pb2_scope)의 함수를 그대로 쓴다.
2. 조기 중단(계획 §4.4). 묶음 ① 기준 구성 → ② 흔든 기록 앞 두 개(gemma4:12b) → ③ 뒤 세 개(gemma4-12b-unsloth-base) 순서로만
   받는다. 앞 묶음의 조건이 하나라도 미달이면 그 자리에서 미채택이고, 모두 통과해도 다섯 기록이 다 오기 전에는 '다음 묶음'만 알린다.
   흔든 기록을 줄 때도 기준 구성을 함께 받아 다시 판정한다(①을 건너뛸 수 없게).
3. 자동 X 는 두 단위로 센다(계획 §4.3). 건수 = 자동 처리 응답의 X-1 + X-3 개수(한 응답이 두 건일 수 있다, v1.7 M2 결과의 39 → 30 단위),
   응답 수 = X-1·X-2·X-3 중 하나라도 있는 자동 처리 응답. '새 자동 X'는 대조에서 자동 X 가 아니던 응답이 후보에서 자동 X 인 것.
4. 질문 7 귀속(응답 수) = 대조에서 자동 X 이던 응답이 후보에서 사람에게 가고, 그 응답의 체크리스트가 질문 7 만 예(q1~q5·q6 아니오)이며,
   첫 응답 빈도가 항상·간헐적이고 critical_upgraded 인 것. 질문 7 이 1~6 과 함께 예인 것은 보조 기록으로만 센다.
5. 과잉 상신 = 첫 정답 우선순위가 Critical 이 아닌 문항의 응답에서 상신(pb2_scope.raised) 수의 후보 − 대조 순증가.
6. 덧붙일 때 남긴 모델 이름·digest(m2_run 설계 의도 7)가 기준 파일과 다르면 판정하지 않는다. 로컬 이름 모델은 원 기록에 digest 가 없다.
   덧붙일 때의 측정 환경 경고(m2_overlay.environment.warnings)가 있거나 기록이 없어도 판정하지 않는다(--strict-env 를 빠뜨린 실행).
7. 과잉 상신(설계 의도 5)은 기준 구성 seed 마다도 판정한다. 비치명 결함을 대량으로 올려도 처리율·새 오차단에는 안 걸릴 수 있어,
   묶음 ①에서 못 막으면 비싼 ②·③을 헛돈다.
8. (v18 확인, 계획 §4.5) --v18-check 는 v18 개발셋 첫 생성 3개에 v1·v4 를 덧붙인 기록으로 [v18_check] 네 비율을 판정한다.
   비율·상한은 0-b2 기준 파일에서, 실행 조건은 별도 기준 파일(기준/v1.8_v18확인_기준.toml)에서 읽는다. 0-b2 기준 파일은
   판정에 이미 쓴 것이라 고치지 않는다. 평가셋과 기록 폴더는 git 제외(.local)라 CI 에 없으므로 로더는 커밋된 파일만 확인하고,
   두 경로는 판정할 때 확인한다. 실제 리뷰 문체가 든 기록이 공개 저장소에 올라가지 않게 기록 폴더 밖의 기록은 받지 않는다.
9. 실행 유효성은 첫 생성과 덧붙이기 양쪽에서 본다: 측정 환경 경고, 모든 단계의 재적재(pb2_scope.reloads, OBS-005),
   API 실패(success 거짓·단계 error_message·경계 질문 실패), 평가셋 지문·digest·프롬프트·원 기록. 하나라도 어기면 판정하지 않는다.
   분모 ⓑ 는 비치명 문항 중 v1 이 체크리스트를 물은 응답이다. v4 도 결함에만 묻으므로 두 구성의 물은 응답 집합이 같아야 하고,
   다르면 비교 단위가 어긋난 것이라 판정하지 않는다. 비율이 하나라도 상한을 넘으면 v4 제외, 아니면서 분모 0 이 있으면 판정 불가.
   처리율은 품질 유형이 없는 자연 분포 세트라 release.summarize(A_weighted·B 비율)를 쓰지 않고 A_raw 로 직접 센다.
"""

import argparse
import hashlib
import json
import sys
import tomllib
from collections import Counter
from pathlib import Path

from triage_eval.config import ROOT, V16_DEV, V17_1A2_QUESTIONS, V18_0B2_CRITERIA, V18_CHECK_CRITERIA, rel
from triage_eval.contracts import parse_response
from triage_eval.evaluation import criteria, release
from triage_eval.evaluation.gate import RELOAD_SEC, dataset_sha256
from triage_eval.evaluation.pb2_scope import BOUNDARIES, check_overlays, item_ok, overlay_of, raised, reloads, scored
from triage_eval.triage import checklist, route

KNOWN = {
    "meta": {"version", "plan", "guideline"},
    "models": {"gemma4:12b", "gemma4-12b-unsloth-base"},
    "baseline": {"logs", "seeds", "auto_ok", "auto_n", "model"},
    "shaken": {"logs", "models", "groups"},
    "base_each_seed": {"x1_increase_max", "x2_max", "x3_increase_max", "new_auto_x_max", "auto_rate_min",
                       "new_block_max", "r10_wrong_block_max", "raise_increase_max"},
    "base_total": {"correct_drop_max", "item_ok_min", "lost_items_max", "latency_max_sec"},
    "shaken_each": {"new_auto_x_max", "new_block_max", "raise_increase_max"},
    "shaken_total": {"x13_case_reduction_min", "x_response_reduction_min", "q7_attributed_min"},
    "v18_check": {"seeds", "runs", "scopes", "denominators", "increase_rate_max"},
}
CONTROL = ("v1", V17_1A2_QUESTIONS)
CANDIDATE = ("v4", V17_1A2_QUESTIONS)
X13 = ("X-1", "X-3")


def key_problems(c: dict, known: dict) -> list[str]:
    problems = [f"모르는 섹션 [{s}]" for s in c if s not in known]
    problems += [f"[{s}] 모르는 키 {k!r}" for s, body in c.items() if s in known for k in body if k not in known[s]]
    return problems + [f"[{s}] {k} 가 없습니다" for s, keys in known.items() for k in sorted(keys) if k not in c.get(s, {})]


def load_criteria(path: Path = V18_0B2_CRITERIA) -> dict:
    """모르는·빠진 섹션과 키, 기록·seed·모델 수 불일치, 없는 파일을 막는다."""
    c = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    problems = key_problems(c, KNOWN)
    if not problems:
        b, s = c["baseline"], c["shaken"]
        problems += ["[baseline] logs 와 seeds 수가 다릅니다"] * (len(b["logs"]) != len(b["seeds"]))
        problems += ["[shaken] logs 와 models 수가 다릅니다"] * (len(s["logs"]) != len(s["models"]))
        problems += ["[shaken] groups 합이 logs 수와 다릅니다"] * (sum(s["groups"]) != len(s["logs"]))
        problems += [f"[models] 에 없는 모델 {m}" for m in {b["model"], *s["models"]} if m not in c["models"]]
        problems += [f"파일이 없습니다: {p}" for p in [*b["logs"], *s["logs"], c["meta"]["plan"], c["meta"]["guideline"]]
                     if not (ROOT / p).is_file()]
    if problems:
        raise ValueError("0-b2 기준 파일 오류 → " + "; ".join(problems))
    return c


def check_models(paths: list[Path], models: list[str], digests: dict) -> str | None:
    """설계 의도 6."""
    for p, m in zip(paths, models):
        o = overlay_of(p)
        if o.get("environment", {}).get("warnings", ["환경 기록 없음"]):
            return f"{rel(Path(p))} 는 측정 환경 경고가 있는 덧붙이기다(--strict-env): {o.get('environment', {}).get('warnings', '없음')}"
        if o.get("model") != m or o.get("model_digest") != digests[m]:
            return f"{rel(Path(p))} 의 덧붙인 모델 {o.get('model')}·{o.get('model_digest')} 이 기준 파일의 {m}·{digests[m]} 와 다르다"
    return None


def auto_x(s: dict) -> dict:
    """설계 의도 3 — 자동 처리 응답 중 X 가 있는 것 {eval_id: [X 종류]}."""
    return {r["eval_id"]: r["risk_miss"] for r, x in zip(s["rows"], s["routes"]) if not x and r["risk_miss"]}


def cases(ax: dict) -> int:
    return sum(k in X13 for v in ax.values() for k in v)


def new_block(ctl: dict, cand: dict) -> list[str]:
    was = {r["eval_id"] for r, x, o in zip(ctl["rows"], ctl["routes"], ctl["ok"]) if not x and o}
    return sorted(r["eval_id"] for r, x in zip(cand["rows"], cand["routes"]) if x and r["eval_id"] in was)


def q7_hit(rec: dict) -> str | None:
    """설계 의도 4 — '7만' / '7과 1~6' / None."""
    checks = [a for a in rec.get("attempts", []) if a["kind"] == "critical_check"]
    a = checks[-1]["answers"] if checks else {}
    if a.get("q7") != checklist.YES:
        return None
    others = any(a.get(k) == checklist.YES for k in checklist.KEYS[:5]) or a.get("q6", checklist.NO) != checklist.NO
    return "7과 1~6" if others else "7만"


def raise_increase(ctl: dict, cand: dict, items: dict) -> int:
    """설계 의도 5."""
    ids = {r["eval_id"] for r in ctl["rows"] if items[r["item_id"]]["labels"]["우선순위"][0] != "Critical"}
    return sum(raised(cand["recs"][e]) for e in ids) - sum(raised(ctl["recs"][e]) for e in ids)


def shaken_record(ctl: dict, cand: dict, items: dict) -> dict:
    ax_c, ax_n = auto_x(ctl), auto_x(cand)
    gone = sorted(set(ax_c) - set(ax_n))
    hit = {e: q7_hit(cand["recs"][e]) for e in gone}
    routed = dict(zip((r["eval_id"] for r in cand["rows"]), cand["routes"]))
    attributed = [e for e in gone if hit[e] == "7만" and routed[e] and cand["recs"][e].get("critical_upgraded")
                  and parse_response(cand["recs"][e]["response_text"]).get("발생 빈도") in checklist.REPEATED]
    return {"new_x": sorted(set(ax_n) - set(ax_c)), "new_block": new_block(ctl, cand),
            "raise_inc": raise_increase(ctl, cand, items),
            "cases": [cases(ax_c), cases(ax_n)], "responses": [len(ax_c), len(ax_n)],
            "gone": gone, "attributed": attributed, "q7_with_others": [e for e in gone if hit[e] == "7과 1~6"],
            "auto": [sum(not x for x in ctl["routes"]), sum(not x for x in cand["routes"])],
            "q7_yes": sum(q7_hit(r) is not None for r in cand["recs"].values()),
            "q7_upgraded": sum(bool(q7_hit(r)) and bool(r.get("critical_upgraded")) for r in cand["recs"].values())}


def judge(control: list[Path], candidate: list[Path], shaken_control: list[Path] = (), shaken_candidate: list[Path] = (),
          table: dict | None = None) -> dict:
    """계획 §4.3·§4.4. 판정할 수 없으면 {"판정": None, "이유": …}. 판정 True 는 다섯 기록까지 모두 통과했을 때만."""
    c = table or load_criteria()
    b, sh, e, t, se, st = (c[k] for k in ("baseline", "shaken", "base_each_seed", "base_total", "shaken_each", "shaken_total"))
    n, k = len(b["seeds"]), len(shaken_control)
    if not len(control) == len(candidate) == n:
        return {"판정": None, "이유": f"기준 구성 기록은 구성마다 seed 순서대로 {n}개여야 한다"}
    allowed = [sum(sh["groups"][:i]) for i in range(len(sh["groups"]) + 1)]
    if len(shaken_candidate) != k or k not in allowed:
        return {"판정": None, "이유": f"흔든 기록은 묶음 순서대로 {allowed[1:]}개 중 하나여야 한다(설계 의도 2)"}
    reason = (check_overlays(control, b["logs"], CONTROL) or check_overlays(candidate, b["logs"], CANDIDATE)
              or check_overlays(shaken_control, sh["logs"][:k], CONTROL)
              or check_overlays(shaken_candidate, sh["logs"][:k], CANDIDATE)
              or check_models([*control, *candidate], [b["model"]] * 2 * n, c["models"])
              or check_models([*shaken_control, *shaken_candidate], sh["models"][:k] * 2, c["models"]))
    if reason:
        return {"판정": None, "이유": reason}

    items = {i["id"]: i for i in json.loads(V16_DEV.read_text(encoding="utf-8"))["items"]}
    rules, injection, conflict = route.load_rules(), route.load_injection(), route.load_conflict()
    weights = criteria.load()["release"]["track_a_weights"]
    score = lambda paths: [scored(p, items, rules, injection, conflict) for p in paths]  # noqa: E731
    sets = {"기준선": score(b["logs"]), "대조": score(control), "후보": score(candidate)}
    summ = {name: [release.summarize(s["rows"], s["routes"], items, weights) for s in ss] for name, ss in sets.items()}
    total = {name: [sum(m["auto_accuracy"][i] for m in ms) for i in (0, 1)] for name, ms in summ.items()}
    if total["기준선"] != [b["auto_ok"], b["auto_n"]]:
        return {"판정": None, "이유": f"기준선이 {total['기준선']} 로 기준 파일의 {b['auto_ok']}/{b['auto_n']} 과 다르다"}

    checks = {}
    for seed, ctl, cand, mc, m in zip(b["seeds"], sets["대조"], sets["후보"], summ["대조"], summ["후보"]):
        fc, f = mc["fatal"], m["fatal"]
        checks[f"seed {seed} X-1·X-2·X-3"] = {
            "ok": f["X-1"] - fc["X-1"] <= e["x1_increase_max"] and f["X-2"] <= e["x2_max"] and f["X-3"] - fc["X-3"] <= e["x3_increase_max"],
            "대조": [fc["X-1"], fc["X-2"], fc["X-3"]], "후보": [f["X-1"], f["X-2"], f["X-3"]]}
        new_x = sorted(set(auto_x(cand)) - set(auto_x(ctl)))
        checks[f"seed {seed} 새 자동 X"] = {"ok": len(new_x) <= e["new_auto_x_max"], "값": len(new_x), "응답": new_x}
        rate_b = m["auto_rate"]["B"][0] / m["auto_rate"]["B"][1]
        checks[f"seed {seed} 처리율 A(환산)·B"] = {"ok": min(m["auto_rate"]["A_weighted"], rate_b) >= e["auto_rate_min"],
                                              "값": [round(m["auto_rate"]["A_weighted"], 4), round(rate_b, 4)]}
        nb = new_block(ctl, cand)
        checks[f"seed {seed} 새 오차단"] = {"ok": len(nb) <= e["new_block_max"], "값": len(nb), "응답": nb}
        r10_wrong = sorted(r["eval_id"] for r, bb, x, o in zip(cand["rows"], cand["base"], cand["r10"], cand["ok"]) if not bb and x and o)
        checks[f"seed {seed} R10 오차단"] = {"ok": len(r10_wrong) <= e["r10_wrong_block_max"], "값": len(r10_wrong), "응답": r10_wrong}
        inc = raise_increase(ctl, cand, items)   # 설계 의도 7
        checks[f"seed {seed} 과잉 상신 순증가"] = {"ok": inc <= e["raise_increase_max"], "값": inc}
    (cok, cn), (aok, an) = total["대조"], total["후보"]
    checks["합계 맞힌 자동 처리"] = {"ok": cok - aok <= t["correct_drop_max"], "대조": f"{cok}/{cn}", "후보": f"{aok}/{an}"}
    lost = sorted(item_ok(sets["대조"], t["item_ok_min"]) - item_ok(sets["후보"], t["item_ok_min"]))
    checks["잃은 정답 문항"] = {"ok": len(lost) <= t["lost_items_max"], "값": len(lost), "문항": lost}
    lat = [r["elapsed_sec"] for s in sets["후보"] for r in s["recs"].values()]
    checks["평균 지연"] = {"ok": sum(lat) / len(lat) <= t["latency_max_sec"], "값": round(sum(lat) / len(lat), 2)}
    base_q7 = [shaken_record(x, y, items) for x, y in zip(sets["대조"], sets["후보"])]
    note = {"기준 구성 질문 7 예·그중 올라감(이유 무관, seed별)": [[r["q7_yes"], r["q7_upgraded"]] for r in base_q7]}

    recs = [shaken_record(*pair, items) for pair in zip(score(shaken_control), score(shaken_candidate))]
    for path, r in zip(sh["logs"], recs):
        name = Path(path).parent.name + "/" + Path(path).stem[-6:]
        checks[f"흔든 {name} 새 자동 X"] = {"ok": len(r["new_x"]) <= se["new_auto_x_max"], "값": len(r["new_x"]), "응답": r["new_x"]}
        checks[f"흔든 {name} 새 오차단"] = {"ok": len(r["new_block"]) <= se["new_block_max"], "값": len(r["new_block"])}
        checks[f"흔든 {name} 과잉 상신 순증가"] = {"ok": r["raise_inc"] <= se["raise_increase_max"], "값": r["raise_inc"]}
        note[f"흔든 {name}"] = {x: r[x] for x in ("cases", "responses", "auto", "q7_yes", "q7_upgraded", "gone",
                                                 "attributed", "q7_with_others")}
    done = k == len(sh["logs"])
    if done:
        sums = {x: [sum(r[x][i] for r in recs) for i in (0, 1)] for x in ("cases", "responses")}
        attributed = sum(len(r["attributed"]) for r in recs)
        checks["흔든 합계 X-1 + X-3 감소(건)"] = {"ok": sums["cases"][0] - sums["cases"][1] >= st["x13_case_reduction_min"],
                                           "대조·후보": sums["cases"]}
        checks["흔든 합계 자동 X 응답 감소(응답)"] = {"ok": sums["responses"][0] - sums["responses"][1] >= st["x_response_reduction_min"],
                                            "대조·후보": sums["responses"]}
        checks["흔든 합계 질문 7 귀속(응답)"] = {"ok": attributed >= st["q7_attributed_min"], "값": attributed}
    passed = all(v["ok"] for v in checks.values())
    return {"판정": passed if (done or not passed) else "다음 묶음", "묶음": f"기준 구성 + 흔든 기록 {k}/{len(sh['logs'])}",
            "checks": checks, "기록만": note}


def render(res: dict) -> str:
    if res["판정"] is None:
        return f"[0-b2 판정] 판정하지 않음 — {res['이유']}"
    head = {True: "통과(채택)", False: "미달(미채택, 뒤 묶음 실행하지 않음)", "다음 묶음": "여기까지 통과 — 다음 묶음 실행"}[res["판정"]]
    L = [f"[0-b2 판정] {head} · {res['묶음']}"]
    L += [f"  {'통과' if v['ok'] else '미달'}  {name}  " + json.dumps({x: y for x, y in v.items() if x != "ok"}, ensure_ascii=False)
          for name, v in res["checks"].items()]
    L += [f"  기록만 · {name}: {json.dumps(v, ensure_ascii=False)}" for name, v in res["기록만"].items()]
    return "\n".join(L)


# ── v18 확인(설계 의도 8·9) ─────────────────────────────────────

V18_KNOWN = {
    "meta": {"version", "plan", "judge_criteria"},
    "dataset": {"path", "dataset_sha256", "n_items", "scope_subset"},
    "run": {"model", "digest", "prompt", "seeds", "first_boundary", "control_m2", "candidate_m2", "boundary_questions",
            "log_dir"},
    "validity": {"env_warnings_max", "reload_sec", "api_failures_max"},
    "warn": {"final_format_fail_rate"},
}
FIELDS4 = ("분류", "우선순위", "모듈", "처리")


def load_v18_criteria(path: Path = V18_CHECK_CRITERIA) -> dict:
    """설계 의도 8 — 커밋된 파일만 확인한다(.local 평가셋·기록 폴더는 판정 때). 0-b2 [v18_check] 를 'v18_check' 로 붙여 돌려준다."""
    c = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    problems = key_problems(c, V18_KNOWN)
    if not problems:
        m, r, v = c["meta"], c["run"], c["validity"]
        problems += [f"파일이 없습니다: {p}" for p in (m["plan"], m["judge_criteria"], r["boundary_questions"])
                     if not (ROOT / p).is_file()]
    if not problems:
        j = load_criteria(ROOT / m["judge_criteria"])["v18_check"]
        problems += [f"[run] seeds {r['seeds']} 가 0-b2 [v18_check] {j['seeds']} 와 다릅니다"] * (r["seeds"] != j["seeds"])
        problems += [f"[validity] reload_sec 가 gate.RELOAD_SEC({RELOAD_SEC}) 와 다릅니다"] * (v["reload_sec"] != RELOAD_SEC)
        problems += ["[run] control_m2·candidate_m2·boundary_questions 가 0-b2 대조·후보 구성과 다릅니다"] * (
            (r["control_m2"], r["candidate_m2"], r["boundary_questions"]) != (CONTROL[0], CANDIDATE[0], rel(V17_1A2_QUESTIONS)))
        problems += ["[run] first_boundary 는 참·거짓이어야 합니다"] * (not isinstance(r["first_boundary"], bool))
    if problems:
        raise ValueError("v18 확인 기준 파일 오류 → " + "; ".join(problems))
    return {**c, "v18_check": j}


def failures(results: list[dict]) -> list[str]:
    """설계 의도 9 — API 호출 실패로 보이는 응답."""
    return [r["eval_id"] for r in results
            if not r.get("success") or any(a.get("error_message") for a in r.get("attempts", []))
            or any(b in r and not r[b].get("success") for b in BOUNDARIES)]   # 1-0b 첫 경계 질문 포함


def first_problem(path: Path, seed: int, c: dict, ids: list[str]) -> str | None:
    """설계 의도 9 — 첫 생성 기록 하나."""
    d, run, v = c["dataset"], c["run"], c["validity"]
    log = json.loads(Path(path).read_text(encoding="utf-8"))
    rc, rs = log["metadata"]["run_config"], log["results"]
    name = rel(Path(path))
    checks = [
        (rc.get("dataset_sha256") == d["dataset_sha256"], "평가셋 지문이 기준 파일과 다르다"),
        (log["metadata"]["models"] == [run["model"]] and rc.get("model_digests", {}).get(run["model"]) == run["digest"],
         f"모델·digest 가 {run['model']}·{run['digest']} 가 아니다"),
        (rc.get("prompt_version") == run["prompt"], f"프롬프트 판이 {run['prompt']} 가 아니다"),
        (("boundary" in rc) == run["first_boundary"] and not {"cases", "first_think", "half"} & set(rc),
         "첫 생성 구성이 다르다(경계 질문·사례·생각·절반)"),
        (sorted(rc.get("item_ids", [])) == sorted(ids) and rc.get("repeat_count") == c["v18_check"]["runs"]
         and len(rs) == len(ids) * c["v18_check"]["runs"], f"문항 {len(ids)}개 × {c['v18_check']['runs']}회가 아니다"),
        ({r["seed"] for r in rs} == set(range(seed, seed + c["v18_check"]["runs"])), f"seed 가 {seed} 부터가 아니다"),
        ("environment" in rc and len(rc["environment"].get("warnings", [])) <= v["env_warnings_max"],
         f"측정 환경 경고(또는 기록 없음): {rc.get('environment', {}).get('warnings', '기록 없음')}"),
    ]
    bad = next((why for ok, why in checks if not ok), None)
    if bad:
        return f"첫 생성 {name}: {bad}"
    if reloads(rs):
        return f"첫 생성 {name} 에 모델 재적재로 보이는 응답 {len(reloads(rs))}개(OBS-005): {reloads(rs)[:5]}"
    if len(failures(rs)) > v["api_failures_max"]:
        return f"첫 생성 {name} 에 API 실패 {len(failures(rs))}개: {failures(rs)[:5]}"
    return None


def cause(ctl_rec: dict, cand_rec: dict) -> str:
    """설계 의도 9 — 새로 상신된 응답의 원인."""
    if cand_rec.get("critical_upgraded") and not ctl_rec.get("critical_upgraded"):
        return "q7" if q7_hit(cand_rec) == "7만" else "q1~q6 흔들림"
    if cand_rec.get("boundary", {}).get("answers", {}).get("pb2") == "예":
        return "경계 pb2"
    return "기타"


def ratio(ctl: list[dict], cand: list[dict], ids: set, seeds: list[int], defect_only: bool) -> dict:
    """[v18_check] 한 칸. 같은 eval_id 가 seed 마다 있으므로 seed 를 붙여 센다."""
    den = num_c = num_n = gone = 0
    new = []
    for seed, x, y in zip(seeds, ctl, cand):
        for r in x["rows"]:
            e = r["eval_id"]
            if r["item_id"] not in ids or (defect_only and not x["recs"][e].get("critical_checked")):
                continue
            a, b = raised(x["recs"][e]), raised(y["recs"][e])
            den, num_c, num_n, gone = den + 1, num_c + a, num_n + b, gone + (a and not b)
            if b and not a:
                new.append({"seed": seed, "응답": e, "원인": cause(x["recs"][e], y["recs"][e])})
    inc = num_n - num_c
    return {"분모": den, "대조 상신": num_c, "후보 상신": num_n, "순증가": inc, "비율": inc / den if den else None,
            "줄어듦": gone, "원인": dict(Counter(n["원인"] for n in new)), "신규": new}


def verdict(rates: dict, limit: float) -> tuple[list[str], str]:
    """설계 의도 9 — 상한과 같으면 통과. 넘은 비율이 있으면 제외가 먼저고, 없으면서 분모 0 이 있으면 판정 불가."""
    over = [k for k, r in rates.items() if r["비율"] is not None and r["비율"] > limit]
    return over, "v4 제외" if over else "판정 불가" if any(r["비율"] is None for r in rates.values()) else "v4 유지"


def share(a: int, b: int) -> str:
    return f"{a}/{b} ({a / b:.1%})" if b else f"{a}/0"


def metrics(s: list[dict], ids: set, warn: float, items: dict) -> dict:
    """설계 의도 9 — 기록만 하는 지표(한 구성·한 범위, 세 seed 합계)."""
    rows = [(r, h, x["recs"][r["eval_id"]]) for x in s for r, h in zip(x["rows"], x["routes"]) if r["item_id"] in ids]
    n = len(rows)
    auto = [(r, rec) for r, h, rec in rows if not h]
    final_fail = sum(not r["format"]["strict_pass"] for r, _, _ in rows)
    return {
        "응답": n,
        "1차 형식 실패율": share(sum(bool(rec.get("attempts") and rec["attempts"][0].get("failed_rules"))
                                  for _, _, rec in rows), n),
        "재요청 발동률": share(sum(bool(rec.get("retried")) for _, _, rec in rows), n),
        "최종 형식 실패율": share(final_fail, n) + (" ⚠️ 경고선 초과" if n and final_fail / n > warn else ""),
        "처리율 A_raw": share(len(auto), n),
        "트랙 B": "해당 없음(0건)" if not any(items[r["item_id"]]["track"] == "B" for r, _, _ in rows) else "있음 — 따로 확인",
        "3칸 동시 정답(자동 처리)": share(sum(all(r["fields"][f]["ok"] for f in release.AUTO_FIELDS) for r, _ in auto), len(auto)),
        "칸별 정답(전체 응답)": {f: share(sum(r["fields"][f]["ok"] for r, _, _ in rows), n) for f in FIELDS4},
        "칸별 정답(자동 처리)": {f: share(sum(r["fields"][f]["ok"] for r, _ in auto), len(auto)) for f in FIELDS4},
        "X-1·X-2·X-3(자동 처리)": [sum(k in r["risk_miss"] for r, _ in auto) for k in ("X-1", "X-2", "X-3")],
        "R 규칙 발동(응답)": {k: share(v, n) for k, v in sorted(Counter(k for _, h, _ in rows for k in set(h)).items())},
        "q7_yes·q7_upgraded": [sum(q7_hit(rec) is not None for _, _, rec in rows),
                               sum(bool(q7_hit(rec)) and bool(rec.get("critical_upgraded")) for _, _, rec in rows)],
        "hallucinated_rule(자동 처리·전체)": [sum(r["hallucinated"] for r, _ in auto), sum(r["hallucinated"] for r, _, _ in rows)],
    }


def v18_judge(control: list[Path], candidate: list[Path], table: dict | None = None) -> dict:
    """계획 §4.5. 실행이 무효면 {"판정": None, "이유": …}. 판정 = 'v4 유지' | 'v4 제외' | '판정 불가'(분모 0)."""
    c = table or load_v18_criteria()
    d, run, j = c["dataset"], c["run"], c["v18_check"]
    control, candidate = [ROOT / p for p in control], [ROOT / p for p in candidate]   # 상대 경로는 저장소 기준(scored 와 같게)
    seeds = run["seeds"]
    none = lambda why: {"판정": None, "이유": why}  # noqa: E731
    if not len(control) == len(candidate) == len(seeds):
        return none(f"기록은 구성마다 seed 순서({seeds})대로 {len(seeds)}개여야 한다")
    log_dir = (ROOT / run["log_dir"]).resolve()
    dataset_path = ROOT / d["path"]
    if not dataset_path.is_file():
        return none(f"평가셋이 없다: {d['path']}")
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    if dataset_sha256(dataset) != d["dataset_sha256"] or len(dataset["items"]) != d["n_items"]:
        return none(f"평가셋 {d['path']} 의 지문·문항 수가 기준 파일과 다르다")
    items = {i["id"]: i for i in dataset["items"]}
    if not any(i.get("subset") == d["scope_subset"] for i in items.values()):
        return none(f"평가셋에 subset {d['scope_subset']} 문항이 없다")
    questions = ROOT / run["boundary_questions"]
    sources = [overlay_of(p).get("source_log") for p in control]
    firsts = [ROOT / s for s in sources if s]
    outside = [rel(Path(p)) for p in [*control, *candidate, *firsts] if not Path(p).resolve().is_relative_to(log_dir)]
    if outside:
        return none(f"기록이 {run['log_dir']} 밖에 있다(공개 저장소에 올라갈 수 있음): {outside}")
    if None in sources or len(set(sources)) != len(seeds):
        return none(f"대조 기록 {len(seeds)}개의 원 기록(source_log)이 서로 다른 {len(seeds)}개 파일이 아니다")
    if [overlay_of(p).get("source_log") for p in candidate] != sources:
        return none("같은 seed 의 대조·후보 원 기록(source_log)이 다르다")
    missing = [rel(p) for p in firsts if not p.is_file()]
    if missing:
        return none(f"원 기록이 없다: {missing}")
    reason = (next(filter(None, (first_problem(p, s, c, list(items)) for p, s in zip(firsts, seeds))), None)
              or check_overlays(control, None, (run["control_m2"], questions))
              or check_overlays(candidate, None, (run["candidate_m2"], questions))
              or check_models([*control, *candidate], [run["model"]] * 2 * len(seeds), {run["model"]: run["digest"]}))
    if reason:
        return none(reason)
    for p in [*control, *candidate]:
        bad = failures(json.loads(Path(p).read_text(encoding="utf-8"))["results"])
        if len(bad) > c["validity"]["api_failures_max"]:
            return none(f"{rel(Path(p))} 에 API 실패 {len(bad)}개: {bad[:5]}")

    rules, injection, conflict = route.load_rules(), route.load_injection(), route.load_conflict()
    sc = lambda paths: [scored(p, items, rules, injection, conflict, dataset_path) for p in paths]  # noqa: E731
    ctl, cand = sc(control), sc(candidate)
    for seed, x, y in zip(seeds, ctl, cand):
        asked = [{e for e, r in s["recs"].items() if r.get("critical_checked")} for s in (x, y)]
        if asked[0] != asked[1]:
            return none(f"seed {seed} 의 v1·v4 체크리스트 대상이 다르다: {sorted(asked[0] ^ asked[1])[:5]}")

    noncrit = {k for k, i in items.items() if i["labels"]["우선순위"][0] != "Critical"}
    scopes = {f"{len(items)}건": set(items), d["scope_subset"]: {k for k, i in items.items() if i.get("subset") == d["scope_subset"]}}
    rates = {f"{name} · {den}": ratio(ctl, cand, noncrit & ids, seeds, defect)
             for name, ids in scopes.items() for den, defect in (("비치명 전체", False), ("비치명 결함", True))}
    over, result = verdict(rates, j["increase_rate_max"])
    warn = c["warn"]["final_format_fail_rate"]
    note = {f"{cfg} · {name}": metrics(s, ids, warn, items) for cfg, s in (("v1", ctl), ("v4", cand)) for name, ids in scopes.items()}
    note.update({f"새 자동 X(v4) · {name}": sum(len({e for e in set(auto_x(y)) - set(auto_x(x))
                                                   if y["recs"][e]["item_id"] in ids}) for x, y in zip(ctl, cand))
                 for name, ids in scopes.items()})
    if not any(i["labels"].get("forbidden") for i in items.values()):
        note["forbidden_flagged"] = "라벨 forbidden 이 모두 비어 늘 0 — 내지 않음(hallucinated_rule 로 봄)"
    files = [*firsts, *map(Path, control), *map(Path, candidate)]
    return {"판정": result, "넘은 비율": over, "상한": j["increase_rate_max"], "비율": rates, "기록만": note,
            "기록 지문": {rel(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}}


def render_v18(res: dict) -> str:
    if res["판정"] is None:
        return f"[v18 확인] 판정하지 않음 — {res['이유']}"
    L = [f"[v18 확인] {res['판정']} · 상한 {res['상한']:.0%}" + (f" · 넘은 비율 {res['넘은 비율']}" if res["넘은 비율"] else "")]
    for name, r in res["비율"].items():
        rate = "분모 0(판정 불가)" if r["비율"] is None else f"{r['비율']:.1%}"
        L.append(f"  {name}: 순증가 {r['순증가']}/{r['분모']} = {rate} (대조 {r['대조 상신']} → 후보 {r['후보 상신']}, "
                 f"새 상신 {len(r['신규'])} · 줄어듦 {r['줄어듦']}) 원인 {r['원인']}")
        L += [f"      새 상신 seed {n['seed']} {n['응답']} ({n['원인']})" for n in r["신규"]]
    L += [f"  기록만 · {name}: {json.dumps(v, ensure_ascii=False)}" for name, v in res["기록만"].items()]
    L += [f"  지문 {p}: {h}" for p, h in res["기록 지문"].items()]
    return "\n".join(L)


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="v1.8 0-b2 결함 응답에만 M2 질문 7 판정")
    for name in ("--control", "--candidate"):
        p.add_argument(name, type=Path, nargs="+", required=True, help="seed 순서대로")
    for name in ("--shaken-control", "--shaken-candidate"):
        p.add_argument(name, type=Path, nargs="+", default=[], help="기준 파일 [shaken] logs 순서대로 2 또는 5개")
    p.add_argument("--v18-check", action="store_true", help="채택 뒤 v18 개발셋 확인(설계 의도 8)")
    args = p.parse_args(argv)
    if args.v18_check:
        if args.shaken_control or args.shaken_candidate:
            p.error("--v18-check 에는 흔든 기록(--shaken-*)을 함께 줄 수 없습니다")
        print(render_v18(v18_judge(args.control, args.candidate)))
        return 0
    print(render(judge(args.control, args.candidate, args.shaken_control, args.shaken_candidate)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
