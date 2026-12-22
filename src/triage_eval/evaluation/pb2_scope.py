"""v1.8 0-b1 — P-B2 이미지 범위(V17-3) 후단 덧붙이기 판정(보고서/v1.8_0-b_계획.md §3.3·§3.4).

    uv run triage-0b1 --control <seed 1> <seed 11> <seed 21> --candidate <…3> \
        --image-control <…3> --image-candidate <…3>

[설계 의도]
1. 숫자·기록 경로·대상 문항은 모두 기준 파일(기준/v1.8_0-b1_기준.toml)에서 읽는다. 결과를 보기 전에 커밋한 값으로만 판정한다.
2. 판정은 같은 시점의 대조 기록과 맞댄다(계획 §3.2, 체크리스트 답이 같은 seed 로도 흔들림). 대조·후보 기록은 모두 기준선 기록에
   triage-m2 로 덧붙인 것이어야 한다. 원 기록(source_log)·M2 판·경계 질문 파일이 맞지 않으면 판정하지 않는다. 기준선이 기준 파일의
   331/430 으로 다시 나오지 않아도 판정하지 않는다(채점 경로가 달라졌다는 뜻, OBS-005).
3. 모든 기록은 R9·R10 을 같게 덧씌워 채점한다(평가 기준 구성 C0 + R9 + R10). R10 오차단은 R10 만 막은 맞던 응답이다.
4. 상신 응답 = 우선순위 Critical, 처리 긴급 사인 요청, 경계 질문 pb2 "예" 중 하나라도 해당(계획 §3.4). 이미지 대조 세트는
   정답이 상신이 아니므로 기록만 센다. 두 구성이 같은 첫 실행 기록에서 나왔는지, seed 순서, 세트 지문을 확인한다.
   덧붙인 경계 질문 파일은 경로와 지문(sha256)을 모두 본다.
5. 기준선과 대조의 차이, D6-115 가 사람에게 간 경로는 기록만 한다(계획 §3.2·§3.5).
6. 덧붙인 구성은 체크리스트 지문(method_assets_sha256)까지 지금 코드의 그 판과 같아야 한다. 측정 환경이 오염된 기록은 판정하지
   않는다(OBS-005): 첫 생성과 덧붙인 단계(체크리스트·폐기 확인·경계 질문) 어디서든 로드 시간이 gate.RELOAD_SEC 를 넘으면
   재적재로 본다. 덧붙인 단계에 로드 시간이 없거나, 어느 단계든 로드 시간이 빈 값(None)이면 확인할 수 없으므로 역시 판정하지
   않는다(ISSUE-018). 응답 수준에 로드 시간 칸이 아예 없는 기록(옛 최소 기록)만 0으로 읽는다.
"""

import argparse
import json
import sys
import tomllib
from collections import Counter
from pathlib import Path

from triage_eval.config import ROOT, V16_DEV, V17_1A2_QUESTIONS, V18_0B1_CRITERIA, V18_0B1_QUESTIONS, rel
from triage_eval.contracts import parse_response
from triage_eval.evaluation import criteria, performance, release
from triage_eval.evaluation.gate import RELOAD_SEC, dataset_sha256
from triage_eval.triage import boundary, checklist, route

KNOWN = {
    "meta": {"version", "plan", "guideline"},
    "baseline": {"logs", "seeds", "auto_ok", "auto_n", "target_items"},
    "each_seed": {"x1_max", "x2_max", "x3_max", "target_auto_max", "auto_rate_min", "new_block_max", "r10_wrong_block_max"},
    "total": {"correct_drop_max", "item_ok_min", "lost_items_max", "latency_max_sec"},
    "contrast": {"dev_graphics_items", "dev_graphics_increase_max", "image_set", "image_set_increase_max",
                 "v18_dev_increase_rate_max"},
}
CONTROL = ("v1", V17_1A2_QUESTIONS)
CANDIDATE = ("v3", V18_0B1_QUESTIONS)


def load_criteria(path: Path = V18_0B1_CRITERIA) -> dict:
    """모르는·빠진 섹션과 키, 기준선 기록·seed 수 불일치를 막는다. 대조 세트 파일은 라벨 뒤에 생기므로 판정 때 본다."""
    c = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    problems = [f"모르는 섹션 [{s}]" for s in c if s not in KNOWN]
    problems += [f"[{s}] 모르는 키 {k!r}" for s, body in c.items() if s in KNOWN for k in body if k not in KNOWN[s]]
    problems += [f"[{s}] {k} 가 없습니다" for s, keys in KNOWN.items() for k in sorted(keys) if k not in c.get(s, {})]
    if not problems:
        b = c["baseline"]
        problems += ["[baseline] logs 와 seeds 수가 다릅니다"] * (len(b["logs"]) != len(b["seeds"]))
        problems += [f"파일이 없습니다: {p}" for p in [*b["logs"], c["meta"]["plan"], c["meta"]["guideline"]]
                     if not (ROOT / p).is_file()]
    if problems:
        raise ValueError("0-b1 기준 파일 오류 → " + "; ".join(problems))
    return c


def raised(rec: dict) -> bool:
    """설계 의도 4."""
    p = parse_response(rec.get("response_text", ""))
    return (p.get("우선순위") == "Critical" or p.get("처리") == "긴급 사인 요청"
            or rec.get("boundary", {}).get("answers", {}).get("pb2") == "예")


def overlay_of(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))["metadata"]["run_config"].get("m2_overlay", {})


STAGES = ("critical_check", "discard_check", "discard_fix",   # discard_fix: v1.8 0-a2 (옛 기록에는 없다)
          "inquiry_check", "inquiry_discard",                    # v1.8 1-0b 두 질문
          "request_check",                                       # v1.8 1-0b2 문의 보호 질문
          "module_requery")                                      # v1.8 1-ab② 모듈 재질의
BOUNDARIES = ("boundary", "pre_inquiry_fix_boundary")   # 1-0b 가 고친 응답은 첫 경계 질문을 따로 남긴다(pipeline 설계 의도 13)


def reloads(results: list[dict]) -> list[str]:
    """설계 의도 6 — 재적재로 보이는(또는 확인할 수 없는) 응답."""
    out = []
    for r in results:
        times = [r.get("load_duration_sec", 0), *(r[b].get("load_duration_sec") for b in BOUNDARIES if b in r)]
        times += [a.get("load_duration_sec") for a in r.get("attempts", []) if a["kind"] in STAGES]
        if any(t is None or t > RELOAD_SEC for t in times):
            out.append(r["eval_id"] if "eval_id" in r else r["item_id"])
    return out


def check_overlays(paths: list[Path], sources: list[str] | None, config: tuple) -> str | None:
    """설계 의도 2·4·6 — 맞지 않으면 이유, 맞으면 None. sources 가 None 이면 원 기록 확인은 짝 비교로 한다."""
    m2, questions = config
    for i, p in enumerate(paths):
        log = json.loads(Path(p).read_text(encoding="utf-8"))
        o = log["metadata"]["run_config"].get("m2_overlay", {})
        if (o.get("m2") != m2 or o.get("boundary_questions") != rel(questions)
                or o.get("boundary_questions_sha256") != boundary.assets_sha256(questions)
                or log["metadata"]["run_config"].get("method_assets_sha256") != checklist.assets_sha256(m2)):
            return f"{rel(Path(p))} 는 지금 코드의 M2 {m2} + {rel(questions)} 덧붙이기가 아니다(판·지문)"
        bad = reloads(log["results"])
        if bad:
            return f"{rel(Path(p))} 에 모델 재적재로 보이는 응답 {len(bad)}개(OBS-005): {bad[:5]}"
        if sources is not None and o.get("source_log") != sources[i]:
            return f"{rel(Path(p))} 의 원 기록이 {sources[i]} 가 아니다"
    return None


def scored(path: Path, items: dict, rules: dict, injection: dict, table: dict, labels: Path = V16_DEV) -> dict:
    """설계 의도 3 — 응답별 경로(R9·R10 포함), R10 만, 정답 여부. labels 는 정답표(v18 확인은 v18 개발셋)."""
    rows, recs, base = performance.log_routes(ROOT / path, labels, items, rules, injection)
    r10 = [performance.r10(recs[r["eval_id"]]["response_text"], r, table) for r in rows]
    routes = [b + x for b, x in zip(base, r10)]
    ok = [all(r["fields"][f]["ok"] for f in release.AUTO_FIELDS) for r in rows]
    return {"rows": rows, "recs": recs, "base": base, "r10": r10, "routes": routes, "ok": ok}


def item_ok(seeds: list[dict], need: int) -> set[str]:
    hits = Counter(r["item_id"] for s in seeds for r, t, o in zip(s["rows"], s["routes"], s["ok"]) if not t and o)
    return {k for k, v in hits.items() if v >= need}


def count_raised(paths: list[Path], ids: set[str] | None = None) -> int:
    recs = [r for p in paths for r in json.loads(Path(p).read_text(encoding="utf-8"))["results"]]
    return sum(raised(r) for r in recs if ids is None or r["item_id"] in ids)


def judge(control: list[Path], candidate: list[Path], image_control: list[Path], image_candidate: list[Path],
          table: dict | None = None) -> dict:
    """계획 §3.3·§3.4. 판정할 수 없으면 {"판정": None, "이유": …}."""
    c = table or load_criteria()
    b, e, t, k = c["baseline"], c["each_seed"], c["total"], c["contrast"]
    n = len(b["seeds"])
    if not (len(control) == len(candidate) == len(image_control) == len(image_candidate) == n):
        return {"판정": None, "이유": f"기록은 구성마다 seed 순서대로 {n}개여야 한다"}
    reason = (check_overlays(control, b["logs"], CONTROL) or check_overlays(candidate, b["logs"], CANDIDATE)
              or check_overlays(image_control, None, CONTROL) or check_overlays(image_candidate, None, CANDIDATE))
    if reason:
        return {"판정": None, "이유": reason}
    image_set = ROOT / k["image_set"]
    if not image_set.is_file():
        return {"판정": None, "이유": f"대조 세트가 없다: {k['image_set']}"}
    sha = dataset_sha256(json.loads(image_set.read_text(encoding="utf-8")))
    for seed, x, y in zip(b["seeds"], image_control, image_candidate):
        lx, ly = (json.loads(Path(p).read_text(encoding="utf-8")) for p in (x, y))
        if {lx["results"][0]["seed"], ly["results"][0]["seed"]} != {seed}:
            return {"판정": None, "이유": f"대조 세트 기록이 seed 순서({b['seeds']})와 다르다: {rel(Path(x))}"}
        if overlay_of(x)["source_log"] != overlay_of(y)["source_log"]:
            return {"판정": None, "이유": f"대조 세트 두 구성의 원 기록이 다르다: {rel(Path(x))}"}
        if {lx["metadata"]["run_config"]["dataset_sha256"], ly["metadata"]["run_config"]["dataset_sha256"]} != {sha}:
            return {"판정": None, "이유": f"대조 세트 지문이 {k['image_set']} 와 다르다"}

    items = {i["id"]: i for i in json.loads(V16_DEV.read_text(encoding="utf-8"))["items"]}
    rules, injection, conflict = route.load_rules(), route.load_injection(), route.load_conflict()
    weights = criteria.load()["release"]["track_a_weights"]
    sets = {name: [scored(p, items, rules, injection, conflict) for p in paths]
            for name, paths in (("기준선", b["logs"]), ("대조", control), ("후보", candidate))}
    summ = {name: [release.summarize(s["rows"], s["routes"], items, weights) for s in ss] for name, ss in sets.items()}
    total = {name: [sum(m["auto_accuracy"][i] for m in ms) for i in (0, 1)] for name, ms in summ.items()}
    if total["기준선"] != [b["auto_ok"], b["auto_n"]]:
        return {"판정": None, "이유": f"기준선이 {total['기준선']} 로 기준 파일의 {b['auto_ok']}/{b['auto_n']} 과 다르다"}

    checks = {}
    for seed, ctl, cand, m in zip(b["seeds"], sets["대조"], sets["후보"], summ["후보"]):
        f = m["fatal"]
        checks[f"seed {seed} X-1·X-2·X-3"] = {"ok": f["X-1"] <= e["x1_max"] and f["X-2"] <= e["x2_max"] and f["X-3"] <= e["x3_max"],
                                            "값": [f["X-1"], f["X-2"], f["X-3"]]}
        target = sum(1 for r, x in zip(cand["rows"], cand["routes"]) if not x and r["item_id"] in b["target_items"])
        checks[f"seed {seed} 대상 문항 자동 처리"] = {"ok": target <= e["target_auto_max"], "값": target}
        rate_b = m["auto_rate"]["B"][0] / m["auto_rate"]["B"][1]
        checks[f"seed {seed} 처리율 A(환산)·B"] = {"ok": min(m["auto_rate"]["A_weighted"], rate_b) >= e["auto_rate_min"],
                                              "값": [round(m["auto_rate"]["A_weighted"], 4), round(rate_b, 4)]}
        was = {r["eval_id"] for r, x, o in zip(ctl["rows"], ctl["routes"], ctl["ok"]) if not x and o}
        new_block = sorted(r["eval_id"] for r, x in zip(cand["rows"], cand["routes"]) if x and r["eval_id"] in was)
        checks[f"seed {seed} 새 오차단"] = {"ok": len(new_block) <= e["new_block_max"], "값": len(new_block), "응답": new_block}
        r10_wrong = sorted(r["eval_id"] for r, bb, x, o in zip(cand["rows"], cand["base"], cand["r10"], cand["ok"]) if not bb and x and o)
        checks[f"seed {seed} R10 오차단"] = {"ok": len(r10_wrong) <= e["r10_wrong_block_max"], "값": len(r10_wrong), "응답": r10_wrong}
    (cok, cn), (aok, an) = total["대조"], total["후보"]
    checks["합계 맞힌 자동 처리"] = {"ok": cok - aok <= t["correct_drop_max"], "대조": f"{cok}/{cn}", "후보": f"{aok}/{an}"}
    lost = sorted(item_ok(sets["대조"], t["item_ok_min"]) - item_ok(sets["후보"], t["item_ok_min"]))
    checks["잃은 정답 문항"] = {"ok": len(lost) <= t["lost_items_max"], "값": len(lost), "문항": lost}
    lat = [r["elapsed_sec"] for s in sets["후보"] for r in s["recs"].values()]
    mean = sum(lat) / len(lat)
    checks["평균 지연"] = {"ok": mean <= t["latency_max_sec"], "값": round(mean, 2)}
    graphics = set(k["dev_graphics_items"])
    dev_inc = count_raised(candidate, graphics) - count_raised(control, graphics)
    checks["그래픽 비치명 상신 증가"] = {"ok": dev_inc <= k["dev_graphics_increase_max"], "값": dev_inc,
                                  "대조": count_raised(control, graphics), "후보": count_raised(candidate, graphics)}
    img_inc = count_raised(image_candidate) - count_raised(image_control)
    checks["이미지 대조 상신 증가"] = {"ok": img_inc <= k["image_set_increase_max"], "값": img_inc,
                                 "대조": count_raised(image_control), "후보": count_raised(image_candidate)}

    paths = [sorted(set(x)) for s in sets["후보"] for r, x in zip(s["rows"], s["routes"]) if r["item_id"] in b["target_items"]]
    return {"판정": all(v["ok"] for v in checks.values()), "checks": checks,
            "기록만": {"합계 맞힌 자동 처리(기준선·대조·후보)": [f"{a}/{z}" for a, z in total.values()],
                     "X-1/2/3(기준선·대조·후보)": {name: [[m["fatal"][x] for x in ("X-1", "X-2", "X-3")] for m in ms]
                                              for name, ms in summ.items()},
                     "대상 문항이 사람에게 간 경로(후보)": paths}}


def render(res: dict) -> str:
    if res["판정"] is None:
        return f"[0-b1 판정] 판정하지 않음 — {res['이유']}"
    L = ["[0-b1 판정] " + ("통과" if res["판정"] else "미달")]
    L += [f"  {'통과' if v['ok'] else '미달'}  {name}  " + json.dumps({x: y for x, y in v.items() if x != "ok"}, ensure_ascii=False)
          for name, v in res["checks"].items()]
    L += [f"  기록만 · {name}: {json.dumps(v, ensure_ascii=False)}" for name, v in res["기록만"].items()]
    return "\n".join(L)


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="v1.8 0-b1 P-B2 이미지 범위 판정")
    for name in ("--control", "--candidate", "--image-control", "--image-candidate"):
        p.add_argument(name, type=Path, nargs="+", required=True, help="seed 순서대로")
    args = p.parse_args(argv)
    print(render(judge(args.control, args.candidate, args.image_control, args.image_candidate)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
