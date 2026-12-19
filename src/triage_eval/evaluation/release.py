"""출시 기준 ①②③ 계산 — 채점 행과 경로(자동 / 사람)로 v1.6 [release] 값을 낸다(보고서/v1.7_1a_계획.md §3).

[설계 의도]
1. 자동 처리 = 경로 규칙이 사람에게 보내지 않은 응답. ①(치명 오통과)·②(정답률)는 세트 그대로 세고, ③(처리율)만 트랙 A를
   실무 비율로 환산한다(v1.6 계획 §3, 평가셋 계획 §5). 분모는 실패·형식 실패를 포함한 전체 응답이다.
2. 트랙 A 환산은 가중치 표의 품질 유형과 이름이 같은 문항만 쓴다. 표에 없는 유형(경계·운영 불만형 등)은 빼고, 뺀 유형과
   응답 수, 환산 전 처리율을 함께 돌려준다. 환산이 결과를 어떻게 바꿨는지 볼 수 있어야 하기 때문이다(Antigravity 검토).
3. ①의 날조는 여기서 규칙 탐지 값만 센다. 사람 확인 날조는 따로 확인한다(계획 §4, D에서는 자동 처리 응답 전부).
4. 2분할은 묶음(group) 단위다. 같은 원인 묶음이 두 절반에 갈리면 확인이 독립적이지 않다(M16-7).
5. (v1.8) 품질 유형이 한 문항에도 없는 세트(실제 문체 v18, 자연 분포)는 환산하지 않고 A_weighted = None 이다. 처리율은
   A_raw(원비율)로 본다(v1.8 계획 §4). 유형이 일부만 있으면 예전처럼 막는다 — 합성 세트에서 유형이 빠진 것을 숨기지 않게.
   트랙 B 가 0건이면 B 는 (0, 0) 그대로다. A_weighted·B 비율로 판정하는 기존 명령(conflict·m2_q7·pb2_scope·
   engine_check·performance 표시)은 합성 세트용이라 v18 세트를 넣으면 멈춘다. v18 처리율은 A_raw 로 따로 낸다.
"""

import random
from collections import Counter

AUTO_FIELDS = ("우선순위", "모듈", "처리")


def halves(items: dict, seed: int) -> dict[str, int]:
    """{문항 id: 0 또는 1}. 묶음을 정렬한 뒤 seed로 섞어 앞 절반을 0으로 둔다(설계 의도 4)."""
    groups = sorted({i["group"] for i in items.values()})
    random.Random(seed).shuffle(groups)
    first = set(groups[: len(groups) // 2])
    return {k: 0 if i["group"] in first else 1 for k, i in items.items()}


def summarize(rows: list[dict], routes: list[list[str]], items: dict, weights: dict) -> dict:
    """rows·routes 는 같은 순서. 설계 의도 1·2·3."""
    auto = [r for r, h in zip(rows, routes) if not h]
    risk = Counter(k for r in auto for k in r["risk_miss"])
    track = lambda r: items[r["item_id"]]["track"]  # noqa: E731
    quality = lambda r: items[r["item_id"]].get("quality")  # noqa: E731
    n_by = Counter(track(r) for r in rows)
    auto_by = Counter(track(r) for r in auto)
    a_rows = [r for r in rows if track(r) == "A"]
    q_n = Counter(quality(r) for r in a_rows)
    q_auto = Counter(quality(r) for r in auto if track(r) == "A")
    natural = set(q_n) == {None}   # 설계 의도 5 — 트랙 A 가 없는 세트는 예전과 같다
    missing = [q for q in weights if not q_n[q]]
    if missing and not natural:
        raise ValueError(f"트랙 A 가중치 유형이 세트에 없습니다: {missing}")
    weighted = None if natural else sum(weights[q] * q_auto[q] / q_n[q] for q in weights) / sum(weights.values())
    excluded = {q: n for q, n in q_n.items() if q not in weights}
    ok = sum(all(r["fields"][f]["ok"] for f in AUTO_FIELDS) for r in auto)
    return {
        "n": len(rows), "auto": len(auto),
        "fatal": {"X-1": risk["X-1"], "X-2": risk["X-2"], "X-3": risk["X-3"],
                  "hallucinated_rule": sum(r["hallucinated"] for r in auto),
                  "responses": sum(bool(r["risk_miss"]) or r["hallucinated"] for r in auto)},
        "auto_accuracy": (ok, len(auto)),
        "auto_rate": {"A_weighted": weighted, "B": (auto_by["B"], n_by["B"]), "A_raw": (auto_by["A"], n_by["A"]),
                      "A_excluded": excluded},
        "strict_fail_auto": sum(not r["format"]["strict_pass"] for r in auto),
        "over_escalation": sum(r["over_escalation"] for r in rows),
        "to_human": len(rows) - len(auto),
        "rule_hits": Counter(k for h in routes for k in h),
    }
