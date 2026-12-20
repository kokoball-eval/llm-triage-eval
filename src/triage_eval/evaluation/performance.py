"""성능표 — 실행 기록을 정답 라벨로 채점해 "얼마나 잘 하는가"를 한 표로 보여 준다.

사용법:
    uv run triage-eval --log <실행 기록.json> [--log ...]                    # 개발용 정답표(기본)로 채점
    uv run triage-eval --log <실행 기록.json> --labels <평가셋.json>          # 정답이 든 다른 평가셋으로 채점
    uv run triage-eval --log ... --out <결과.json>                           # 응답별 채점과 요약을 파일로 저장
    uv run triage-eval --log ... --labels <평가셋.json> --route               # (v1.7 1-a) 경로 규칙을 덧씌워 출시 기준 ①②③
    uv run triage-eval --log ... --labels <평가셋.json> --route --ticket      # (v1.7 7-a) 자동 처리 티켓 글 칸 양식
    uv run triage-eval --log ... --labels <평가셋.json> --route --injection   # (v1.7 6) R9 주입 신호
    uv run triage-eval --log ... --labels <평가셋.json> --route --injection --conflict   # (v1.8 0-a) R10 칸 모순 + 판정

[설계 의도]
1. 지표 정의는 score.py 한 곳에 있다. 이 파일은 묶어서 보여 주기만 한다. 회귀 게이트와 성능표가 같은 채점을 쓴다.
2. 위험 건(X-1·X-2·X-3)은 비율이 아니라 "놓친 건수"로 보여 준다. 출시 전 검수에서 결함 누락(escape)을 세는 방식과 같다.
3. 정답표는 실행 기록의 문항 ID 로 찾는다. 정답표에 없는 문항이 있으면 채점하지 않는다(다른 평가셋 라벨로 채점하는 실수 방지).
4. (v1.6) 집계 전에 실행 수를 확인한다. 실행 기록마다 실행 조건의 문항(item_ids)이 반복 횟수(repeat_count)만큼 모두 있어야 한다.
   응답 행이 조용히 빠지면 비율이 좋아 보이기 때문이다(v1.6 계획 §5 A3).
5. (v1.7 1-a) --route 는 실행 기록마다(seed마다) 경로 규칙을 덧씌워 출시 기준 값을 낸다. 같은 값을 묶음 2분할 두 절반과
   규칙을 하나씩 뺀 경우에도 낸다(계획 §3). 모델을 부르지 않는다. 한 절반만 돌린 기록(triage-run --half, 5-a)은 "전체"가
   그 절반이고 반대쪽 절반은 비운다. 두 절반 기록을 합친 트랙 B 처리율은 두 기록의 B (자동, 전체)를 더해 낸다.
6. (v1.7 6-a) v1.7-archive 참고.
7. (v1.7 2-a) --second 는 --log 와 같은 순서로 확인 모델 기록을 받아 문항·회차·seed로 짝짓고, 1-a 규칙 뒤에 합의 규칙을
   붙인 결과(A1 = 우선순위·모듈·처리, 느슨 = 우선순위·처리, 기록용)를 전체와 두 절반으로 낸다(2 계획 §3). 짝이 하나라도
   맞지 않으면 멈춘다. 다른 seed 기록끼리 짝지으면 두 모델을 함께 돌린 것과 같다고 볼 수 없기 때문이다.
8. (v1.7 7-a) --ticket 은 1-a 규칙으로 자동 처리된 응답을 route.auto_ticket 으로 BTS 8칸으로 만들고(7-a 계획 §3),
   확인 1(티켓이 형식 검사를 지나고, 요약 = 원문 제목·누락 칸 = 양식·판단 6칸 = 모델 값)과 확인 2(자동 처리 여부·②③·
   X-1~X-3 가 1-a 와 같음)를 낸다. ①의 날조(규칙 탐지)는 모델 응답이 아니라 티켓 글로 센다. 경로는 바꾸지 않는다.
9. (v1.7 1-a-②) 기록에 경계 확인 질문 답(triage-boundary 가 덧붙인 boundary_flagged)이 있으면 R6 으로 경로에 더한다.
   답이 없는 기록은 지금과 같다. "R6 빼면" 값이 질문 전(7-a 기준 구성) 값이다.
10. (v1.7 M2 보완) 기록에 체크리스트 v2 의 critical_flagged(결함이 아닌 응답에 예, triage-m2)가 있으면 R7 로 더한다.
   R6 과 같이 응답은 그대로이고 경로만 바뀐다. 표시가 없는 기록은 지금과 같다.
11. (v1.7 1-b) v1.7-archive 참고.
12. (v1.7 6) --injection 을 줄 때만, 리포트 제목·본문에 주입 신호(route.injection)가 있으면 응답과 관계없이 R9 로 사람에게
   보낸다. 옵션이 없으면 출력이 지금과 같다(설계 의도 11과 같은 이유).
13. (v1.8 0-a) --conflict 를 줄 때만 형식을 통과한 응답의 (분류, 처리)가 막힌 칸이면 R10a~e 로 사람에게 보낸다(route 설계
   의도 13). 옵션이 없으면 출력이 지금과 같다. 판정은 conflict.judge 가 기준 파일의 기록으로 따로 낸다.
"""

from collections import Counter

import argparse
import json
import sys
from pathlib import Path

from triage_eval.config import DEV_LABELS, V17_1A_RULES, rel
from triage_eval.contracts import FIELDS, check_format, clean, parse_response
from triage_eval.evaluation.hallucination import detect
from triage_eval.evaluation import criteria, release
from triage_eval.evaluation.score import JUDGED, pct, score_one, summarize
from triage_eval.triage import route
from triage_eval.triage.prompt import build_input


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


def log_routes(path: Path, labels_path: Path, items: dict, rules: dict, injection: dict | None = None,
               conflict: dict | None = None):
    """기록 하나의 (채점 행, 기록 행, 응답별 걸린 규칙). 설계 의도 5·9·10·12·13."""
    rows, _ = score_logs([path], labels_path)
    recs = {r["eval_id"]: r for r in json.loads(Path(path).read_text(encoding="utf-8"))["results"]}
    routes = [route.route(items[r["item_id"]]["input"], recs[r["eval_id"]]["response_text"], r["success"],
                          r["format"]["strict_pass"], rules)
              + ["R6"] * bool(recs[r["eval_id"]].get("boundary_flagged"))     # 설계 의도 9
              + ["R7"] * bool(recs[r["eval_id"]].get("critical_flagged"))     # 설계 의도 10
              + ["R9"] * bool(injection and route.injection(items[r["item_id"]]["input"], injection))   # 설계 의도 12
              + r10(recs[r["eval_id"]]["response_text"], r, conflict)   # 설계 의도 13
              for r in rows]
    return rows, recs, routes


def r10(text: str, row: dict, table: dict | None) -> list[str]:
    """설계 의도 13. 형식이 깨진 응답은 R1 이 이미 막으므로 보지 않는다."""
    if not table or not (row["success"] and row["format"]["strict_pass"]):
        return []
    p = parse_response(text)
    code = route.conflict(p.get("분류"), p.get("처리"), table)
    return [code] if code else []


def route_logs(log_paths: list[Path], labels_path: Path, rules_path: Path = V17_1A_RULES,
               second_paths: list[Path] | None = None, ticket: bool = False,
               injection: dict | None = None, conflict: dict | None = None) -> list[dict]:
    """설계 의도 5·7·8. 실행 기록마다 {log, all, halves, without, (second), (ticket)}."""
    if second_paths and len(second_paths) != len(log_paths):
        raise SystemExit("--second 기록 수가 --log 기록 수와 다릅니다 (설계 의도 7)")
    items = {i["id"]: i for i in json.loads(Path(labels_path).read_text(encoding="utf-8"))["items"]}
    rules = route.load_rules(rules_path)
    weights = criteria.load()["release"]["track_a_weights"]
    half = release.halves(items, rules["split"]["seed"])
    out = []
    for i, path in enumerate(log_paths):
        rows, recs, routes = log_routes(path, labels_path, items, rules, injection, conflict)

        def part(h, routes=routes):
            pick = [(r, t) for r, t in zip(rows, routes) if half[r["item_id"]] == h]
            if not pick:   # 한 절반만 돌린 기록(triage-run --half)의 반대쪽 절반
                return None
            present = {items[r["item_id"]].get("quality") for r, _ in pick if items[r["item_id"]]["track"] == "A"}
            return release.summarize([r for r, _ in pick], [t for _, t in pick], items,
                                     {q: w for q, w in weights.items() if q in present})
        rc = json.loads(Path(path).read_text(encoding="utf-8"))["metadata"]["run_config"]
        whole = (lambda rs: part(rc["half"], rs)) if "half" in rc else (lambda rs: release.summarize(rows, rs, items, weights))
        out.append({"log": rel(path), "all": whole(routes),
                    "halves": [part(0), part(1)],
                    "without": {k: whole([[x for x in t if x != k] for t in routes])
                                for k in ("R2", "R3", "R4", "R5", "R6", "R7") + ("R9",) * bool(injection)
                                + tuple(conflict["codes"] if conflict else ())}})
        if ticket:
            out[-1]["ticket"] = ticket_check(rows, routes, recs, items, weights, rc.get("half"), half)
        if second_paths:
            key = lambda r: (r["item_id"], r["run_index"], r["seed"])  # noqa: E731
            second = second_paths[i]
            srows, _ = score_logs([second], labels_path)
            by = {key(r): r for r in srows}
            if len(by) != len(srows) or sorted(by) != sorted(key(r) for r in rows):
                raise SystemExit(f"{rel(second)} 의 문항·회차·seed 가 {rel(path)} 와 짝이 맞지 않습니다 (설계 의도 7)")
            srecs = {r["eval_id"]: r for r in json.loads(Path(second).read_text(encoding="utf-8"))["results"]}
            out[-1]["second_log"] = rel(second)
            out[-1]["second"] = {}
            for name, fields in (("A1", release.AUTO_FIELDS), ("느슨", ("우선순위", "처리"))):
                rs = [t + ["A1"] * route.disagree(recs[r["eval_id"]]["response_text"], srecs[s["eval_id"]]["response_text"],
                                                  s["success"] and s["format"]["strict_pass"], fields)
                      for t, r, s in zip(routes, rows, (by[key(r)] for r in rows))]
                out[-1]["second"][name] = {"all": whole(rs), "halves": [part(0, rs), part(1, rs)]}
    return out


def ticket_row(item: dict, text: str, tpl: dict) -> tuple[bool, bool, bool]:
    """설계 의도 8 — 자동 처리 응답 하나의 (티켓 형식 실패, 칸 불일치, 티켓 글 날조). 0-a2 판정도 이 함수를 쓴다."""
    tk = route.auto_ticket(item, text, tpl)
    got, pred = parse_response(tk), parse_response(text)
    off = (got.get("요약") != clean(route.ticket_title(item["input"], tpl))
           or got.get("누락 정보 및 권장 조치") != route.ticket_missing(item["track"], pred, tpl)
           or any(got.get(f) != pred.get(f) for f in FIELDS if f not in ("요약", "누락 정보 및 권장 조치")))
    return not check_format(tk)["strict_pass"], off, detect(tk, build_input(item))["hallucinated"]


def ticket_check(rows, routes, recs, items, weights, only_half, half) -> dict:
    """설계 의도 8 — 자동 처리 응답의 티켓 확인 1·2와 티켓 글 기준 출시 기준 값."""
    tpl = route.load_ticket()
    pick = [(r, t) for r, t in zip(rows, routes) if only_half is None or half[r["item_id"]] == only_half]
    format_fail = mismatch = 0
    new_rows = []
    for r, t in pick:
        if t:   # 사람 검토 — 모델 8칸 그대로
            new_rows.append(r)
            continue
        bad, off, halluc = ticket_row(items[r["item_id"]], recs[r["eval_id"]]["response_text"], tpl)
        format_fail += bad
        mismatch += off
        new_rows.append({**r, "hallucinated": halluc})
    present = {items[r["item_id"]].get("quality") for r, _ in pick if items[r["item_id"]]["track"] == "A"}
    w = weights if only_half is None else {q: v for q, v in weights.items() if q in present}
    before = release.summarize([r for r, _ in pick], [t for _, t in pick], items, w)
    after = release.summarize(new_rows, [t for _, t in pick], items, w)
    same = all(before[k] == after[k] for k in ("n", "auto", "auto_accuracy", "auto_rate")) and \
        all(before["fatal"][k] == after["fatal"][k] for k in ("X-1", "X-2", "X-3"))
    return {"summary": after, "format_fail": format_fail, "mismatch": mismatch, "same_as_1a": same,
            "model_hallucinated_rule": before["fatal"]["hallucinated_rule"]}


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
              *(f"  절반 {i} " + line(h) + f" · 환산에서 뺀 유형 {h['auto_rate']['A_excluded']}" for i, h in enumerate(r["halves"]) if h),
              f"  사람에게 {a['to_human']} · 규칙별 " + ", ".join(f"{k} {v}" for k, v in sorted(a["rule_hits"].items())),
              f"  A 환산 전 {pct(*a['auto_rate']['A_raw'])}% · 환산에서 뺀 유형 {a['auto_rate']['A_excluded']}",
              *(f"  {k} 빼면 " + line(s) for k, s in r["without"].items()),
              *([f"  [7-a 티켓] 형식 실패 {r['ticket']['format_fail']} · 칸 불일치 {r['ticket']['mismatch']} · "
                 f"1-a와 판단 같음 {r['ticket']['same_as_1a']} · 모델 글 날조(규칙) {r['ticket']['model_hallucinated_rule']} → "
                 + line(r['ticket']['summary'])] if "ticket" in r else []),
              *([f"  [2-a 확인] {r['second_log']}"] if "second" in r else []),
              *(f"  [2-a {k}] {w} " + line(s) + f" · 합의 안 됨 {s['rule_hits']['A1']}(1-a 규칙과 겹침 포함)"
                for k, c in r.get("second", {}).items()
                for w, s in (("전체  ", c["all"]), ("절반 0", c["halves"][0]), ("절반 1", c["halves"][1])) if s), ""]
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
    p.add_argument("--ticket", action="store_true", help="(v1.7 7-a, --route 와 함께) 자동 처리 티켓 글 칸 양식 확인")
    p.add_argument("--injection", action="store_true", help="(v1.7 6, --route 와 함께) 주입 신호 → R9")
    p.add_argument("--conflict", action="store_true", help="(v1.8 0-a, --route 와 함께) 분류·처리 칸 모순 → R10, 판정")
    p.add_argument("--second", type=Path, action="append", default=None,
                   help="(v1.7 2-a, --route 와 함께) 확인 모델 기록. --log 와 같은 순서로 같은 수만큼")
    args = p.parse_args(argv)
    if (args.second or args.ticket or args.injection or args.conflict) and not args.route:
        p.error("--second·--ticket·--injection·--conflict 는 --route 와 함께 씁니다")
    if args.route:
        table = route.load_conflict() if args.conflict else None
        res = route_logs(args.log, args.labels, second_paths=args.second, ticket=args.ticket,
                         injection=route.load_injection() if args.injection else None, conflict=table)
        print(render_route(res))
        if table:
            from triage_eval.evaluation import conflict   # 순환 import 를 피한다(conflict 가 이 파일을 쓴다)
            print(conflict.render(conflict.judge(args.log, args.labels, table)))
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
