"""v1.8 0-a — R10(분류·처리 칸 모순)을 v1.7 마감 기록에 덧씌워 판정한다(보고서/v1.8_0-a_계획.md §4·§5).

    uv run triage-eval --log <seed 1> --log <seed 11> --log <seed 21> --labels 데이터/평가셋/개발용_200건_v16.json \
        --route --ticket --injection --conflict

[설계 의도]
1. 숫자와 기록 경로는 모두 기준 파일(기준/v1.8_0-a_기준.toml)에서 읽는다. 결과를 보기 전에 커밋한 값으로만 판정한다.
2. 비교 대상은 마감 구성 C0 + R9(R0~R6·R9)다. --injection 을 주지 않았어도 판정은 R9 를 넣어 계산한다. 기준선이 기준 파일의
   정답 수(331/472)로 다시 나오지 않거나 기록·정답표가 다르면 판정하지 않는다(잘못 잰 값으로 채택하지 않음, OBS-005).
3. R10 은 막기만 하므로 정답률은 분모만 줄어도 오른다. 그래서 맞힌 수, 전체 대비 맞힌 비율, 치명 없는 실질 자동화율,
   오차단(새로 막은 정답 응답)과 잃은 정답 문항을 함께 낸다(계획 §4).
4. Risk-Coverage 는 기준 파일의 코드 순서대로 하나씩 더한 점이다. 순서를 결과를 보고 고르지 않는다(계획 §4의 8).
5. 정답 문항은 0-0 과 같은 규칙(여섯 응답 중 "자동 처리 + 세 칸 정답"이 item_ok_min 이상)으로 센다.
"""

import json
from collections import Counter
from pathlib import Path

from triage_eval.config import ROOT, V16_DEV, rel
from triage_eval.contracts import NO_MODULE, parse_response
from triage_eval.evaluation import criteria, performance, release
from triage_eval.triage import route

TRACKS = ("A", "B")


def correct(row: dict) -> bool:
    return all(row["fields"][f]["ok"] for f in release.AUTO_FIELDS)


def metrics(rows: list[dict], routes: list[list[str]], items: dict, weights: dict) -> dict:
    """설계 의도 3. release.summarize 값에 분자 중심 지표를 더한다."""
    s = release.summarize(rows, routes, items, weights)
    auto = [r for r, t in zip(rows, routes) if not t]
    n_by = Counter(items[r["item_id"]]["track"] for r in rows)
    safe_by = Counter(items[r["item_id"]]["track"] for r in auto if not r["risk_miss"])
    ok, n = s["auto_accuracy"]
    return {**s, "correct_share": (ok, len(rows)), "fatal_responses": sum(bool(r["risk_miss"]) for r in auto),
            "nonfatal_rate": {t: (safe_by[t], n_by[t]) for t in TRACKS}}


def by_item(rows: list[dict], routes: list[list[str]]) -> dict[str, list[bool]]:
    out: dict[str, list[bool]] = {}
    for r, t in zip(rows, routes):
        if not t:
            out.setdefault(r["item_id"], []).append(correct(r))
    return out


def judge(log_paths: list[Path], labels_path: Path, table: dict) -> dict:
    """계획 §5. 판정할 수 없으면 {"판정": None, "이유": …}."""
    base_cfg = table["baseline"]
    if [rel(Path(p)) for p in log_paths] != base_cfg["logs"] or Path(labels_path).resolve() != V16_DEV.resolve():
        return {"판정": None, "이유": "기준 파일의 기록 세 개(seed 순서대로)와 개발용 200건 정답표로만 판정한다"}
    items = {i["id"]: i for i in json.loads(V16_DEV.read_text(encoding="utf-8"))["items"]}
    rules, injection = route.load_rules(), route.load_injection()
    weights = criteria.load()["release"]["track_a_weights"]
    codes = list(table["codes"])
    seeds = []
    for path in log_paths:
        rows, recs, base = performance.log_routes(ROOT / path, V16_DEV, items, rules, injection)
        r10 = [performance.r10(recs[r["eval_id"]]["response_text"], r, table) for r in rows]
        seeds.append({"log": rel(Path(path)), "rows": rows, "recs": recs, "base": base, "r10": r10})

    def routes_with(s, keep):
        return [b + [c for c in x if c in keep] for b, x in zip(s["base"], s["r10"])]

    for s in seeds:
        s["before"] = metrics(s["rows"], s["base"], items, weights)
        s["after"] = metrics(s["rows"], routes_with(s, codes), items, weights)
        s["wrong_block"] = sorted(r["item_id"] for r, b, x in zip(s["rows"], s["base"], s["r10"]) if not b and x and correct(r))
    total = lambda key: [sum(s[key]["auto_accuracy"][i] for s in seeds) for i in (0, 1)]   # noqa: E731
    (bok, bn), (aok, an) = total("before"), total("after")
    if (bok, bn) != (base_cfg["auto_ok"], base_cfg["auto_n"]):
        return {"판정": None, "이유": f"기준선이 {bok}/{bn} 로 기준 파일의 {base_cfg['auto_ok']}/{base_cfg['auto_n']} 과 다르다"}

    e, t = table["each_seed"], table["total"]
    checks = {}
    for seed, s in zip(base_cfg["seeds"], seeds):
        b, a = s["before"], s["after"]
        rate_b = a["auto_rate"]["B"][0] / a["auto_rate"]["B"][1]
        checks[f"seed {seed} 처리율 A(환산)·B"] = {"ok": min(a["auto_rate"]["A_weighted"], rate_b) >= e["auto_rate_min"],
                                              "값": [round(a["auto_rate"]["A_weighted"], 4), round(rate_b, 4)]}
        checks[f"seed {seed} X-2"] = {"ok": a["fatal"]["X-2"] <= e["x2_max"], "값": a["fatal"]["X-2"]}
        checks[f"seed {seed} X 늘지 않음"] = {"ok": all(a["fatal"][k] - b["fatal"][k] <= e["fatal_increase_max"] for k in ("X-1", "X-2", "X-3")),
                                          "기준선": [b["fatal"][k] for k in ("X-1", "X-2", "X-3")],
                                          "R10": [a["fatal"][k] for k in ("X-1", "X-2", "X-3")]}
        checks[f"seed {seed} 오차단"] = {"ok": len(s["wrong_block"]) <= e["wrong_block_max"], "값": len(s["wrong_block"]),
                                      "문항": s["wrong_block"]}
    if t["accuracy_must_exceed_baseline"]:
        checks["합계 정답률"] = {"ok": an > 0 and aok * bn > bok * an, "기준선": f"{bok}/{bn}", "R10": f"{aok}/{an}"}
    need = t["item_ok_min"]
    b_items: dict[str, list[bool]] = {}
    a_items: dict[str, list[bool]] = {}
    for s in seeds:
        for k, v in by_item(s["rows"], s["base"]).items():
            b_items.setdefault(k, []).extend(v)
        for k, v in by_item(s["rows"], routes_with(s, codes)).items():
            a_items.setdefault(k, []).extend(v)
    b_ok = {k for k, v in b_items.items() if sum(v) >= need}
    a_ok = {k for k, v in a_items.items() if sum(v) >= need}
    lost = sorted(b_ok - a_ok)
    checks["잃은 정답 문항"] = {"ok": len(lost) <= t["lost_items_max"], "값": len(lost), "문항": lost,
                           "기준선 정답 문항": len(b_ok), "R10 정답 문항": len(a_ok)}

    curve = []
    for k in range(len(codes) + 1):
        ms = [metrics(s["rows"], routes_with(s, codes[:k]), items, weights) for s in seeds]
        ok, n = (sum(m["auto_accuracy"][i] for m in ms) for i in (0, 1))
        curve.append({"더한 코드": codes[:k], "자동": n, "전체": sum(m["n"] for m in ms), "정답": ok,
                      "치명 응답": sum(m["fatal_responses"] for m in ms)})
    hits = Counter(c for s in seeds for x in s["r10"] for c in x)
    overlap = Counter(c for s in seeds for b, x in zip(s["base"], s["r10"]) for c in x if b)
    unrelated_module = sum(1 for s in seeds for r, b in zip(s["rows"], s["base"]) if not b
                           and parse_response(s["recs"][r["eval_id"]]["response_text"]).get("분류") == "무관"
                           and parse_response(s["recs"][r["eval_id"]]["response_text"]).get("모듈") != NO_MODULE)
    return {"판정": all(c["ok"] for c in checks.values()), "checks": checks,
            "seeds": [{"log": s["log"], "기준선": strip(s["before"]), "R10": strip(s["after"]), "오차단": s["wrong_block"]}
                      for s in seeds],
            "risk_coverage": curve, "코드별 걸린 수": dict(hits), "다른 규칙과 겹친 수": dict(overlap),
            "무관인데 모듈이 채워진 자동 처리(기준선)": unrelated_module}


def strip(m: dict) -> dict:
    keys = ("n", "auto", "auto_accuracy", "correct_share", "auto_rate", "nonfatal_rate", "fatal", "fatal_responses")
    return {k: m[k] for k in keys}


def render(res: dict) -> str:
    if res["판정"] is None:
        return f"[0-a 판정] 판정하지 않음 — {res['이유']}"
    pct = lambda a, b: f"{a}/{b} = {a / b:.1%}" if b else f"{a}/0"   # noqa: E731
    L = ["[0-a 판정] " + ("통과" if res["판정"] else "미달")]
    for s in res["seeds"]:
        L.append(f"  {s['log']}")
        for name in ("기준선", "R10"):
            m = s[name]
            ar, nf, f = m["auto_rate"], m["nonfatal_rate"], m["fatal"]
            L.append(f"    {name:<4} 정답 {pct(*m['auto_accuracy'])} · 전체 대비 맞힌 자동 {pct(*m['correct_share'])} · "
                     f"A(환산) {ar['A_weighted']:.1%} · A {pct(*ar['A_raw'])} · B {pct(*ar['B'])} · "
                     f"치명 없는 자동 A {pct(*nf['A'])} · B {pct(*nf['B'])} · X-1/2/3 {f['X-1']}/{f['X-2']}/{f['X-3']}")
        L.append(f"    오차단 {len(s['오차단'])} {s['오차단']}")
    L.append("  Risk-Coverage (세 seed 합계)")
    L += [f"    +{'·'.join(c['더한 코드']) or '없음':<24} 자동 {pct(c['자동'], c['전체'])} · 정답 {pct(c['정답'], c['자동'])} · "
          f"치명 응답 {c['치명 응답']}" for c in res["risk_coverage"]]
    L.append(f"  코드별 걸린 수 {res['코드별 걸린 수']} · 다른 규칙과 겹침 {res['다른 규칙과 겹친 수']} · "
             f"무관인데 모듈 채움(기준선 자동) {res['무관인데 모듈이 채워진 자동 처리(기준선)']}")
    L += [f"  {'통과' if c['ok'] else '미달'}  {k}  " + json.dumps({x: y for x, y in c.items() if x != 'ok'}, ensure_ascii=False)
          for k, c in res["checks"].items()]
    return "\n".join(L)
