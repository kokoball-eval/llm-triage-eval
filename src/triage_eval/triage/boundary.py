"""경계 유형 확인 질문(v1.7 1-a-②) — 1-a 가 자동 처리로 정한 응답에 "기준서 경계 상황에 해당하나"를 한 번 더 묻는다.

[설계 의도]
1. 질문 문구는 판정 기준서 §4.2 경계 규칙 표의 "상황" 칸 글자 그대로다(보고서/v1.7_1a2_계획.md §2). 질문 파일에 두고
   읽을 때 기준서에 그대로 있는지 확인한다. 개발용 문항의 글이 질문에 섞이면 그 문항에 맞춘 질문이 되기 때문이다.
2. 묻는 대상은 1-a 가 자동 처리로 정했고 [처리]가 X-3 가 생기는 처리(개발 배정·CS 응대·폐기)인 응답뿐이다.
   P-B5 는 기준서에서 "개발 배정, 사람 검토 표시 없음"이라 묻지 않는다(파일에 넣으면 읽을 때 막는다).
3. 답은 경로만 정하고 응답을 고치지 않는다(route 설계 의도 3). 하나라도 예, 또는 답을 읽지 못하면 사람에게(R6, fail-closed).
4. 프롬프트는 M2(checklist.build_prompt)와 같은 꼴이다: 같은 시스템 프롬프트·리포트 뒤에 최종 판정 8칸과 질문.
"""

import hashlib
import tomllib
from pathlib import Path

from triage_eval.config import GUIDELINE, V17_1A2_QUESTIONS
from triage_eval.contracts import ENUMS

YES, NO = "예", "아니오"
KNOWN = {"meta": {"plan", "version"}, "ask": {"actions", "num_predict"}}
Q_KEYS = {"key", "clause", "text"}


def load_questions(path: Path = V17_1A2_QUESTIONS, guideline: Path = GUIDELINE) -> dict:
    """설계 의도 1·2 — 모르는·빠진 키, 기준서에 없는 문구, P-B5, 겹친 키, 처리 값이 아닌 대상을 막는다."""
    c = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    problems = [f"모르는 섹션 [{s}]" for s in c if s not in KNOWN and s != "questions"]
    problems += [f"[{s}] 모르는 키 {k!r}" for s, body in c.items() if s in KNOWN for k in body if k not in KNOWN[s]]
    problems += [f"[{s}] {k} 가 없습니다" for s, keys in KNOWN.items() for k in keys if k not in c.get(s, {})]
    qs = c.get("questions", [])
    if not qs:
        problems.append("[[questions]] 가 없습니다")
    guide = Path(guideline).read_text(encoding="utf-8").replace("**", "")
    for q in qs:
        problems += [f"질문 키가 맞지 않음 {sorted(q)}"] * (set(q) != Q_KEYS)
        problems += [f"기준서에 글자 그대로 없는 문구 {q.get('text')!r}"] * (not q.get("text") or q["text"] not in guide)
        problems += ["P-B5 는 묻지 않는다(설계 의도 2)"] * (q.get("clause") == "P-B5")
    keys = [q.get("key") for q in qs]
    problems += [f"겹친 키 {k!r}" for k in set(keys) if keys.count(k) > 1]
    problems += [f"[ask] 처리 값이 아님 {a!r}" for a in c.get("ask", {}).get("actions", []) if a not in ENUMS["처리"]]
    if problems:
        raise ValueError("1-a-② 질문 파일 오류 → " + "; ".join(problems))
    return c


def schema(qs: dict) -> dict:
    keys = [q["key"] for q in qs["questions"]]
    return {"type": "object", "properties": {k: {"type": "string", "enum": [YES, NO]} for k in keys}, "required": keys}


def question_text(qs: dict) -> str:
    keys = ", ".join(q["key"] for q in qs["questions"])
    lines = ["", "[경계 상황 확인 질문]",
             "위 리포트와 최종 판정을 보고, 리포트에 적힌 내용만으로 답하세요. 확실하지 않으면 아니오입니다.",
             "이 리포트가 아래 상황에 해당합니까?"]
    lines += [f"{q['key']}. {q['text']}" for q in qs["questions"]]
    lines.append(f"JSON으로 답하세요. 키는 {keys}이고, 값은 예 또는 아니오입니다.")
    return "\n".join(lines)


def build_prompt(base_prompt: str, final_response: str, qs: dict) -> str:
    """설계 의도 4."""
    return f"{base_prompt}\n\n[최종 판정]\n{final_response.strip()}\n{question_text(qs)}"


def should_ask(pred: dict, auto: bool, qs: dict) -> bool:
    """설계 의도 2 — auto 는 1-a 가 자동 처리로 정했는가."""
    return auto and pred.get("처리") in qs["ask"]["actions"]


def flagged(answers: dict, qs: dict) -> bool:
    """설계 의도 3 — 하나라도 예, 또는 답이 모자라거나 값이 예·아니오가 아니면 사람에게."""
    keys = [q["key"] for q in qs["questions"]]
    return any(answers.get(k) not in (YES, NO) for k in keys) or any(answers[k] == YES for k in keys)


def assets_sha256(path: Path = V17_1A2_QUESTIONS) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
