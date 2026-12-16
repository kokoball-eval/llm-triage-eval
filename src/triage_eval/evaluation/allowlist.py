"""판단 종류 허용 목록 만들기(v1.7 1-b) — 절반 0만 보고 τ를 골라 기준 파일로 쓴다.

사용법:
    uv run triage-1b --log <C0 seed 1> --log <seed 11> --log <seed 21>     # 기준/v1.7_1b_허용목록.toml 을 씀

확인(절반 1)은 이 도구가 하지 않는다: uv run triage-eval --log ... --labels <평가셋> --route --allowlist <허용 목록>

[설계 의도]
1. 고르는 데는 절반 0(1-a 규칙 파일의 [split] seed 2분할)만 쓴다(보고서/v1.7_1b_계획.md §2). 화면에도 절반 0 숫자만
   찍는다. 고르는 사람이 절반 1을 보지 않고 허용 목록을 커밋하게 하기 위해서다.
2. 판단 종류별 정답률·X·응답 수는 1-a·R6(·R7)을 지나 자동 처리된 응답을 세 seed 합쳐 센다. R8 이 그 뒤에 붙기 때문이다.
3. τ 후보는 계획에 고정한 넷이고, 세 seed 모두 절반 0 두 트랙 처리율 하한(v1.6 [release].auto_rate_min)을 지키는
   가장 큰 τ를 기계적으로 고른다. 하나도 없으면 파일을 쓰지 않는다(계획 §2 "1-b 미채택").
4. 허용 목록 파일에는 고른 τ와 종류 목록 외에 절반 0 통계와 원 기록 이름을 남긴다. 나중에 같은 기록으로 다시 만들어
   같은 파일이 나오는지 확인할 수 있다.
"""

import argparse
import json
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

from triage_eval.config import V16_DEV, V17_1B_ALLOWLIST, rel
from triage_eval.evaluation import criteria, release
from triage_eval.evaluation.performance import log_routes, route_logs
from triage_eval.triage import route

PLAN = "보고서/v1.7_1b_계획.md"
TAUS = (0.9, 0.8, 0.7, 0.6)   # 계획 §2 — 큰 값부터 본다
MIN_N = 6
FATAL = ("X-1", "X-2", "X-3")


def half0_stats(log_paths: list[Path], labels_path: Path) -> dict:
    """설계 의도 1·2 — {(분류, 처리): {"n", "ok", "x"}} (절반 0, 자동 처리, 세 seed 합)."""
    items = {i["id"]: i for i in json.loads(Path(labels_path).read_text(encoding="utf-8"))["items"]}
    rules = route.load_rules()
    half = release.halves(items, rules["split"]["seed"])
    stats = defaultdict(lambda: {"n": 0, "ok": 0, "x": 0})
    for path in log_paths:
        rows, recs, routes = log_routes(path, labels_path, items, rules)
        for r, t in zip(rows, routes):
            if t or half[r["item_id"]] != 0:
                continue
            s = stats[route.kind(recs[r["eval_id"]]["response_text"])]
            s["n"] += 1
            s["ok"] += all(r["fields"][f]["ok"] for f in release.AUTO_FIELDS)
            s["x"] += any(k in FATAL for k in r["risk_miss"])
    return dict(stats)


def allowed(stats: dict, tau: float) -> set:
    return {k for k, s in stats.items() if s["n"] >= MIN_N and s["x"] == 0 and s["ok"] / s["n"] >= tau}


def rates_ok(h: dict, floor: float) -> bool:
    b_auto, b_n = h["auto_rate"]["B"]
    return h["auto_rate"]["A_weighted"] >= floor and b_auto / b_n >= floor


def choose(log_paths: list[Path], labels_path: Path) -> tuple[dict, float | None, list]:
    """설계 의도 3 — (절반 0 통계, 고른 τ 또는 None, τ별 절반 0 요약)."""
    floor = criteria.load()["release"]["auto_rate_min"]
    stats = half0_stats(log_paths, labels_path)
    seen = []
    for tau in TAUS:
        kinds = allowed(stats, tau)
        halves0 = [r["halves"][0] for r in route_logs(log_paths, labels_path, allowlist={"tau": tau, "kinds": kinds})]
        seen.append((tau, kinds, halves0))
        if all(rates_ok(h, floor) for h in halves0):
            return stats, tau, seen
    return stats, None, seen


def toml_text(stats: dict, tau: float, kinds: set, log_paths: list[Path], labels_path: Path) -> str:
    q = lambda s: json.dumps(s, ensure_ascii=False)  # noqa: E731
    L = ["# v1.7 1-b 판단 종류 허용 목록 — triage-1b 가 절반 0만 보고 만들었다(보고서/v1.7_1b_계획.md §2).",
         "# 절반 1 확인 전에 커밋한다. 결과를 본 뒤 고치지 않는다.", "",
         "[meta]", f"plan = {q(PLAN)}", f"created = {q(date.today().isoformat())}",
         f"labels = {q(rel(labels_path))}", f"logs = [{', '.join(q(rel(p)) for p in log_paths)}]",
         f"tau_candidates = [{', '.join(str(t) for t in TAUS)}]", f"min_n = {MIN_N}", "",
         "[allow]", f"tau = {tau}", "kinds = ["]
    L += [f"  [{q(a)}, {q(b)}]," for a, b in sorted(kinds)]
    L += ["]", "", "# 절반 0, 1-a·R6 뒤 자동 처리 응답, 세 seed 합 (기록만)"]
    for (a, b), s in sorted(stats.items(), key=lambda kv: -kv[1]["n"]):
        L += ["[[half0]]", f"kind = [{q(a)}, {q(b)}]", f"n = {s['n']}", f"ok = {s['ok']}", f"x = {s['x']}"]
    return "\n".join(L) + "\n"


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="판단 종류 허용 목록 만들기 (v1.7 1-b, 절반 0)")
    p.add_argument("--log", type=Path, action="append", required=True)
    p.add_argument("--labels", type=Path, default=V16_DEV)
    p.add_argument("--out", type=Path, default=V17_1B_ALLOWLIST)
    args = p.parse_args(argv)
    stats, tau, seen = choose(args.log, args.labels)
    print("절반 0 판단 종류 (응답 수 · 정답 · X):")
    for k, s in sorted(stats.items(), key=lambda kv: -kv[1]["n"]):
        print(f"  {k[0]} · {k[1]}: {s['n']} · {s['ok']} ({s['ok'] / s['n']:.0%}) · {s['x']}")
    for t, kinds, hs in seen:
        print(f"τ {t}: 허용 {len(kinds)}종 · " + " / ".join(
            f"자동 {h['auto']} 정답 {h['auto_accuracy'][0]} A {h['auto_rate']['A_weighted']:.1%} "
            f"B {h['auto_rate']['B'][0] / h['auto_rate']['B'][1]:.1%}" for h in hs))
    if tau is None:
        print("처리율을 지키는 τ가 없습니다 — 허용 목록을 쓰지 않습니다 (계획 §2: 1-b 미채택)")
        return 1
    kinds = next(k for t, k, _ in seen if t == tau)
    args.out.write_text(toml_text(stats, tau, kinds, args.log, args.labels), encoding="utf-8")
    print(f"고른 τ = {tau} → {rel(args.out)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
