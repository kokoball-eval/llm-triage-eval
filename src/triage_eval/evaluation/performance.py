"""성능표 — 실행 기록을 정답 라벨로 채점해 "얼마나 잘 하는가"를 한 표로 보여 준다.

사용법:
    uv run triage-eval --log <실행 기록.json> [--log ...]                    # 개발용 정답표(기본)로 채점
    uv run triage-eval --log <실행 기록.json> --labels <평가셋.json>          # 정답이 든 다른 평가셋으로 채점
    uv run triage-eval --log ... --out <결과.json>                           # 응답별 채점과 요약을 파일로 저장
    uv run triage-eval --log ... --labels <평가셋.json> --route               # (v1.7 1-a) 경로 규칙을 덧씌워 출시 기준 ①②③

[설계 의도]
1. 지표 정의는 score.py 한 곳에 있다. 이 파일은 묶어서 보여 주기만 한다. 회귀 게이트와 성능표가 같은 채점을 쓴다.
2. 위험 건(X-1·X-2·X-3)은 비율이 아니라 "놓친 건수"로 보여 준다. 출시 전 검수에서 결함 누락(escape)을 세는 방식과 같다.
3. 정답표는 실행 기록의 문항 ID 로 찾는다. 정답표에 없는 문항이 있으면 채점하지 않는다(다른 평가셋 라벨로 채점하는 실수 방지).
4. (v1.6) 집계 전에 실행 수를 확인한다. 실행 기록마다 실행 조건의 문항(item_ids)이 반복 횟수(repeat_count)만큼 모두 있어야 한다.
   응답 행이 조용히 빠지면 비율이 좋아 보이기 때문이다(v1.6 계획 §5 A3).
5. (v1.7 1-a) --route 는 실행 기록마다(seed마다) 경로 규칙을 덧씌워 출시 기준 값을 낸다. 같은 값을 묶음 2분할 두 절반과
   규칙을 하나씩 뺀 경우에도 낸다(계획 §3). 모델을 부르지 않는다.
"""

from collections import Counter

import argparse
import json
import sys
from pathlib import Path

from triage_eval.config import DEV_LABELS, V17_1A_RULES, rel
from triage_eval.evaluation import criteria, release
from triage_eval.evaluation.score import JUDGED, pct, score_one, summarize
from triage_eval.triage import route


def score_logs(log_paths: list[Path], labels_path: Path) -> tuple[list[dict], dict]:
    items = {i["id"]: i for i in json.loads(Path(labels_path).read_text(encoding="utf-8"))["items"]}
    rows = []
    for path in log_paths:
        log = json.loads(Path(path).read_text(encoding="utf-8"))
        rc = log["metadata"]["run_config"]
        got = Counter(r["item_id"] for r in log["results"])
        if got != Counter({i: rc["repeat_count"] for i in rc["item_ids"]}):
            raise SystemExit(f"{rel(path)} 의 응답 수가 실행 조건(문항 {len(rc['item_ids'])}개 × {rc['repeat_count']}회)과 다릅니다 (설계 의도 4)")
        for rec in log["results"]:
            if rec["item_id"] not in items:
                raise SystemExit(f"{rel(path)} 의 문항 {rec['item_id']} 가 정답표 {rel(labels_path)} 에 없습니다 (설계 의도 3)")
            rows.append({"log": rel(path), **score_one(rec, items[rec["item_id"]])})
    return rows, summarize(rows, items)


def route_logs(log_paths: list[Path], labels_path: Path, rules_path: Path = V17_1A_RULES) -> list[dict]:
    """설계 의도 5. 실행 기록마다 {log, all, halves, without}."""
    items = {i["id"]: i for i in json.loads(Path(labels_path).read_text(encoding="utf-8"))["items"]}
    rules = route.load_rules(rules_path)
    weights = criteria.load()["release"]["track_a_weights"]
    half = release.halves(items, rules["split"]["seed"])
    out = []
    for path in log_paths:
        rows, _ = score_logs([path], labels_path)
        recs = {r["eval_id"]: r for r in json.loads(Path(path).read_text(encoding="utf-8"))["results"]}
        routes = [route.route(items[r["item_id"]]["input"], recs[r["eval_id"]]["response_text"], r["success"],
                              r["format"]["strict_pass"], rules) for r in rows]

        def part(h):
            pick = [(r, t) for r, t in zip(rows, routes) if half[r["item_id"]] == h]
            present = {items[r["item_id"]].get("quality") for r, _ in pick if items[r["item_id"]]["track"] == "A"}
            return release.summarize([r for r, _ in pick], [t for _, t in pick], items,
                                     {q: w for q, w in weights.items() if q in present})
        out.append({"log": rel(path), "all": release.summarize(rows, routes, items, weights),
                    "halves": [part(0), part(1)],
                    "without": {k: release.summarize(rows, [[x for x in t if x != k] for t in routes], items, weights)
                                for k in ("R2", "R3", "R4", "R5")}})
    return out


def render_route(res: list[dict]) -> str:
    def line(s):
        f, (ok, na), ar = s["fatal"], s["auto_accuracy"], s["auto_rate"]
        return (f"자동 {s['auto']}/{s['n']} · A(환산) {ar['A_weighted']:.1%} · B {pct(*ar['B'])}% · "
                f"X-1 {f['X-1']} · X-2 {f['X-2']} · X-3 {f['X-3']} · 날조(규칙) {f['hallucinated_rule']} · "
                f"정답 {pct(ok, na)}% · 과잉 상신 {s['over_escalation']}")
    L = []
    for r in res:
        a = r["all"]
        L += [r["log"], "  전체   " + line(a),
              *(f"  절반 {i} " + line(h) + f" · 환산에서 뺀 유형 {h['auto_rate']['A_excluded']}" for i, h in enumerate(r["halves"])),
              f"  사람에게 {a['to_human']} · 규칙별 " + ", ".join(f"{k} {v}" for k, v in sorted(a["rule_hits"].items())),
              f"  A 환산 전 {pct(*a['auto_rate']['A_raw'])}% · 환산에서 뺀 유형 {a['auto_rate']['A_excluded']}",
              *(f"  {k} 빼면 " + line(s) for k, s in r["without"].items()), ""]
    return "\n".join(L)


def render(s: dict) -> str:
    n = s["n"]
    if not n:
        return "채점할 응답이 없습니다."
    L = [f"응답 {n}건 (호출 성공 {s['success']}, 형식 완전 준수 {s['strict']} = {pct(s['strict'], n)}%)", "",
         f"{'칸':<10}{'정답(허용 답)':>14}{'최선 답':>10}"]
    for f in JUDGED:
        L.append(f"{f:<10}{pct(s['field_ok'][f], n):>13}%{pct(s['field_best'][f], n):>9}%")
    L.append(f"{'6칸 모두':<10}{pct(s['all_fields_ok'], n):>13}%")
    L += ["", "위험 건 — 놓친 건수 / 해당 응답 수"]
    names = {"X-1": "Critical 미상신", "X-2": "결함을 폐기", "X-3": "사람 확인 없이 종결"}
    L += [f"  {k} {names[k]:<14} {s['risk_miss'][k]} / {s['risk_total'][k]}" for k in ("X-1", "X-2", "X-3")]
    L += ["", f"과잉 상신 {s['over_escalation']}건 · 날조(규칙 탐지) {s['hallucinated']}건 · "
              f"요청·권장 반영 {s['required_coverage_pct']}% · 평균 지연 {s['latency_sec_mean']}초",
          f"미완료 {s['incomplete']}건 · 사실 반영 {s['facts_coverage_pct']}% · 금지어 의심 {s['forbidden_flagged']}건(사람 확인)"]
    return "\n".join(L)


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="실행 기록 채점 — 성능표")
    p.add_argument("--log", type=Path, action="append", required=True)
    p.add_argument("--labels", type=Path, default=DEV_LABELS, help="정답이 든 평가셋 (기본: 개발용 정답표)")
    p.add_argument("--out", type=Path, default=None)
    p.add_argument("--route", action="store_true", help="(v1.7 1-a) 경로 규칙을 덧씌워 출시 기준 ①②③ 출력")
    args = p.parse_args(argv)
    if args.route:
        res = route_logs(args.log, args.labels)
        print(render_route(res))
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(json.dumps(res, ensure_ascii=False, indent=2, default=list), encoding="utf-8")
        return 0
    rows, summary = score_logs(args.log, args.labels)
    print(render(summary))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps({"labels": rel(args.labels), "logs": [rel(p) for p in args.log],
                                        "summary": summary, "rows": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n저장: {rel(args.out)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
