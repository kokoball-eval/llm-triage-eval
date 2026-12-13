"""v1.7 1-a 경로 규칙 — 응답을 자동 처리할지 사람에게 보낼지 정한다(보고서/v1.7_1a_계획.md §2).

지금은 규칙 파일(기준/v1.7_1a_규칙.toml)을 읽고 검사하는 부분만 있다. 규칙 R0~R5는 날조 확인 다음 단계에서 넣는다.

[설계 의도]
1. 낱말 목록은 기록에 규칙을 덧씌우기 전에 커밋하고, 결과를 본 뒤 바꾸지 않는다(계획 §2). 그래서 목록은 코드가 아니라
   기준 파일에 두고, 읽을 때 모르는 섹션·키·빠진 키를 막는다(criteria.load 와 같은 방식).
2. 낱말은 공백을 지우고 소문자로 맞춘 글에 부분 일치로 찾는다. 목록에 공백·대문자가 있으면 절대 맞지 않으므로 읽을 때 막는다.
"""

import tomllib
from pathlib import Path

from triage_eval.config import V17_1A_RULES

KNOWN = {
    "meta": {"version", "created", "plan"},
    "split": {"seed"},
    "r3": {"closing_actions", "words"},
    "r4": {"words"},
    "excluded": {"common", "not_in_source"},
}


def load_rules(path: Path = V17_1A_RULES) -> dict:
    c = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    problems = [f"모르는 섹션 [{s}]" for s in c if s not in KNOWN]
    problems += [f"[{s}] 모르는 키 {k!r}" for s, body in c.items() if s in KNOWN for k in body if k not in KNOWN[s]]
    problems += [f"[{s}] {k} 가 없습니다" for s, keys in KNOWN.items() for k in keys if k not in c.get(s, {})]
    if not problems:
        for s in ("r3", "r4"):
            words = [w.get("word", "") for w in c[s]["words"]]
            problems += [f"[{s}] 출처가 없는 낱말 {w.get('word')!r}" for w in c[s]["words"] if not w.get("source")]
            problems += [f"[{s}] 공백·대문자가 있는 낱말 {w!r}" for w in words if not w or w != w.replace(" ", "").lower()]  # 설계 의도 2
            problems += [f"[{s}] 겹친 낱말 {w!r}" for w in set(words) if words.count(w) > 1]
    if problems:
        raise ValueError("1-a 규칙 파일 오류 → " + "; ".join(problems))
    return c
