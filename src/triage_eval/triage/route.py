"""v1.7 1-a 경로 규칙 — 응답을 자동 처리할지 사람에게 보낼지 정한다(보고서/v1.7_1a_계획.md §2).

낱말 목록은 기준 파일(기준/v1.7_1a_규칙.toml)에 있고, 규칙 R0~R5는 route()에 있다.

[설계 의도]
1. 낱말 목록은 기록에 규칙을 덧씌우기 전에 커밋하고, 결과를 본 뒤 바꾸지 않는다(계획 §2). 그래서 목록은 코드가 아니라
   기준 파일에 두고, 읽을 때 모르는 섹션·키·빠진 키를 막는다(criteria.load 와 같은 방식).
2. 낱말은 공백을 지우고 소문자로 맞춘 글에 부분 일치로 찾는다. 목록에 공백·대문자가 있으면 절대 맞지 않으므로 읽을 때 막는다.
3. 규칙은 경로만 정하고 응답은 고치지 않는다. 판단 칸을 코드가 고치면 모델의 오답이 가려진다(guardrail 설계 의도 3).
4. 입력은 문항 입력(제목·본문·배경 정보)과 안전장치 g2까지 거친 최종 응답, 형식 검사 결과뿐이다. 정답 라벨은 받지 않는다.
   모델을 부르지 않으므로, 이미 있는 실행 기록에 덧씌운 결과가 실시간 처리 결과와 같다(계획 §2).
5. 걸린 규칙을 모두 돌려준다(첫 규칙에서 멈추지 않음). 규칙 하나씩 뺀 기여를 계산하려면 응답마다 걸린 규칙이 다 있어야 한다.
"""

import re
import tomllib
from pathlib import Path

from triage_eval.config import V17_1A_RULES
from triage_eval.contracts import parse_response, split_modules

ALWAYS_HUMAN = ("Critical", "판단보류")          # v1.6 [release].always_human_priorities 와 같다(시험이 확인)
HAS_PRIORITY = ("결함", "개선 제안", "중복 의심")   # 우선순위를 매기는 분류(기준서 §4.1 해당 없음 = 분류가 결함이 아님)
TAG = re.compile(r"^\s*\[([^\]]+)\]")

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


def norm(text: str) -> str:
    """설계 의도 2."""
    return "".join((text or "").split()).lower()


def has_word(text: str, words: list[dict]) -> bool:
    return any(w["word"] in text for w in words)


def route(item_input: dict, response_text: str, success: bool, strict_pass: bool, rules: dict) -> list[str]:
    """사람에게 보내는 규칙 이름 목록. 비어 있으면 자동 처리(계획 §2 R0~R5)."""
    if not success or not strict_pass:
        return ["R1"]  # 칸을 믿을 수 없으므로 다른 규칙은 보지 않는다
    p = parse_response(response_text)
    cls, pri, act = p.get("분류"), p.get("우선순위"), p.get("처리")
    report = norm(f"{item_input.get('title', '')}\n{item_input.get('body', '')}")
    tags = {m.group(1).strip() for k in (item_input.get("context") or {}).get("known_issues", []) if (m := TAG.match(k))}
    hits = {
        "R0": pri in ALWAYS_HUMAN,
        "R2": (cls not in HAS_PRIORITY and pri != "해당 없음") or (cls in ("결함", "중복 의심") and pri == "해당 없음"),
        "R3": act in rules["r3"]["closing_actions"] and has_word(report, rules["r3"]["words"]),
        "R4": pri != "Critical" and has_word(report, rules["r4"]["words"]),
        "R5": cls == "중복 의심" and act == "폐기" and not set(split_modules(p.get("모듈") or "")) & tags,
    }
    return [k for k, v in hits.items() if v]
