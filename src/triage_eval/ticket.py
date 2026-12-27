"""티켓의 글 두 칸([요약]·[누락 정보 및 권장 조치])을 원문 제목과 정해 둔 문구로 채우는 순수 함수 — 모델을 부르지 않는다.

[설계 의도]
1. 서비스의 review.py 가 등록할 때 이 함수를 써야 하는데, 구조 시험이 triage_eval.triage 를 worker.py 에서만 부르게 막는다. 그래서
   모델 없이 도는 함수만 따로 둔다(보고서/v2.2.0_계획.md §3.1). 문구 파일은 triage/route.py 의 load_ticket() 이 읽고 검사한다.
2. ticket_missing() 은 v1.7 7-a 판정에 쓴 함수를 route.py 에서 그대로 옮긴 것이다. 지난 판정을 다시 계산할 때 쓰므로 고치지 않는다.
   서비스에서 달라지는 조건은 missing() 에만 더한다: CS 응대·폐기는 보고한 사람에게 되물을 것이 없어 늘 "없음"이다(계획 §3.3).
3. title() 은 7-a 의 route.ticket_title() 과 따로다. 등록 검사(R7)가 막는 문자를 빼고, 글자·숫자가 2자 미만이면 본문에서 쓸 만한 첫 줄로
   넘어간다(계획 §3.2). 공백을 먼저 한 칸으로 바꾼 뒤 문자를 뺀다. 순서를 바꾸면 전각 공백이 사라져 낱말이 붙는다.
   한글 채움 문자는 글자로 분류되지만 화면에서는 빈칸이라 공백으로 본다. 그대로 두면 제목이 비어 보이는 티켓이 등록된다.
4. 뺀 문자 수는 요약에 실제로 쓴 줄에서만 센다. 버린 제목에서 뺀 문자는 화면에 보이는 요약과 상관이 없다. 이모지에 딸린 결합 문자처럼
   눈에 보이지 않는 문자는 빼기만 하고 세지 않는다. 길이 상한은 7-a 문구 파일의 max_chars 하나다.
"""

import unicodedata

from triage_eval.config import OUTPUT_LANG
from triage_eval.contracts import FORBIDDEN_SCRIPTS, FREE_TEXT_FIELDS

SUMMARY, MISSING = FREE_TEXT_FIELDS
NO_REQUEST = ("CS 응대", "폐기")                     # 기준/v2.2.0_교체_기준.toml [ticket].request_text_never 와 같다(시험이 확인)
NO_TITLE = "제목을 옮길 수 없음 (원문 참고)"
INVISIBLE = ("Mn", "Me", "Cf", "Cc")               # 결합 문자·이모지 이음 문자·제어 문자 (설계 의도 4)
FILLERS = str.maketrans(dict.fromkeys("\u115f\u1160\u3164\uffa0", " "))   # 한글 채움 문자 (설계 의도 3)


def title(item_input: dict, tpl: dict) -> tuple[str, str, int]:
    """설계 의도 3·4 — (요약에 쓸 글, 가져온 곳, 뺀 문자 수). 쓸 줄이 없으면 정해 둔 문구다."""
    one_line = lambda t: " ".join((t or "").translate(FILLERS).split())   # noqa: E731
    lines = [("제목", item_input.get("title")), *(("본문 첫 줄", l) for l in (item_input.get("body") or "").splitlines())]
    for source, line in lines:
        line = one_line(line)
        kept = one_line(FORBIDDEN_SCRIPTS[OUTPUT_LANG].sub("", line))
        if sum(c.isalnum() for c in kept) >= 2:
            dropped = [c for c in FORBIDDEN_SCRIPTS[OUTPUT_LANG].findall(line) if unicodedata.category(c) not in INVISIBLE]
            return kept[: tpl["summary"]["max_chars"]].rstrip(), source, len(dropped)
    return NO_TITLE, "", 0


def ticket_missing(track: str, pred: dict, tpl: dict) -> str:
    """7-a 의 [누락 정보 및 권장 조치] 고정 양식 (설계 의도 2, route.py 설계 의도 10)."""
    m = tpl["missing"]
    if pred.get("처리") in m["when_action"] or pred.get("재현 정보") in m["when_repro"]:
        return m["prefix"] + m["sep"].join(m["track_a"] if track == "A" else m["track_b"])
    return m["none"]


def missing(track: str, fields: dict, tpl: dict) -> str:
    """서비스가 쓰는 [누락 정보 및 권장 조치] (설계 의도 2)."""
    return tpl["missing"]["none"] if fields.get("처리") in NO_REQUEST else ticket_missing(track, fields, tpl)
