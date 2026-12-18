"""v1.8 0-b2 — 결함 응답에만 M2 질문 7(R7 없음) 후단 덧붙이기 판정(보고서/v1.8_0-b_계획.md §4).

    uv run triage-0b2 --control <seed 1> <seed 11> <seed 21> --candidate <…3> \
        [--shaken-control <흔든 기록 순서대로 2 또는 5> --shaken-candidate <…>]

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
"""

import argparse
import json
import sys
import tomllib
from pathlib import Path

from triage_eval.config import ROOT, V16_DEV, V17_1A2_QUESTIONS, V18_0B2_CRITERIA, rel
from triage_eval.contracts import parse_response
from triage_eval.evaluation import criteria, release
from triage_eval.evaluation.pb2_scope import check_overlays, item_ok, overlay_of, raised, scored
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


def load_criteria(path: Path = V18_0B2_CRITERIA) -> dict:
    """모르는·빠진 섹션과 키, 기록·seed·모델 수 불일치, 없는 파일을 막는다."""
    c = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    problems = [f"모르는 섹션 [{s}]" for s in c if s not in KNOWN]
    problems += [f"[{s}] 모르는 키 {k!r}" for s, body in c.items() if s in KNOWN for k in body if k not in KNOWN[s]]
    problems += [f"[{s}] {k} 가 없습니다" for s, keys in KNOWN.items() for k in sorted(keys) if k not in c.get(s, {})]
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


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="v1.8 0-b2 결함 응답에만 M2 질문 7 판정")
    for name in ("--control", "--candidate"):
        p.add_argument(name, type=Path, nargs="+", required=True, help="seed 순서대로")
    for name in ("--shaken-control", "--shaken-candidate"):
        p.add_argument(name, type=Path, nargs="+", default=[], help="기준 파일 [shaken] logs 순서대로 2 또는 5개")
    args = p.parse_args(argv)
    print(render(judge(args.control, args.candidate, args.shaken_control, args.shaken_candidate)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
