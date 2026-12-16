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
6. (6-a) 날조 대조 F1~F3(보고서/v1.7_6a_계획.md §2)은 route() 와 따로 fab_signals() 로 둔다. F2 는 새 낱말 수만 돌려주고
   n(경계값)은 부르는 쪽이 정한다. n 후보 여러 개를 한 번의 계산으로 비교하기 위해서다. 1-a 규칙 R0~R5 는 그대로다.
7. (6-a) F2 의 칸 값 이름은 contracts.py 에서 가져온다. 기준 파일에 같은 목록을 또 적으면 둘이 어긋날 수 있다.
   낱말은 앞 두 글자로 비교한다(형태소 분석기 없이 "발생함"·"발생"을 같게 본다. 새 의존성 없음, 결과가 늘 같다).
8. (6-a) 원문은 제목·본문·배경 정보(업데이트 공지·기존 이슈)다. 날조 판정 예시가 배경 정보 인용을 날조로 보지 않기 때문이다.
9. (2-a) 두 번째 의견은 판단 칸만 비교한다(보고서/v1.7_2_계획.md §3). 응답 글은 작성 모델 것을 그대로 쓰므로 날조는 합의로
   거르지 않는다. 비교 칸은 출시 기준 ②의 채점 칸(release.AUTO_FIELDS)이고, 모듈은 순서와 상관없이 집합으로 본다.
   확인 모델 응답이 실패했거나 형식 완전 준수에 실패했으면 칸을 믿을 수 없으므로 합의하지 않은 것으로 본다(R1과 같은 이유).
10. (7-a) 자동 처리 티켓의 글 칸은 모델 서술 대신 원문 제목과 고정 양식으로 채운다(보고서/v1.7_7a_계획.md §2). 경로는
   route() 가 모델 응답으로 먼저 정하고, auto_ticket() 은 자동 처리로 정해진 응답의 BTS 8칸만 만든다. 평가(출시 기준 계산)와
   나중의 서비스 자동 등록이 이 함수 하나를 쓴다. 8칸은 칸마다 새로 쓴다. 모델 응답의 줄을 고쳐 쓰면 칸 밖 줄이나 같은 칸이
   두 번 나온 응답에서 모델 글이 남을 수 있기 때문이다. 제목은 공백·줄바꿈을 한 칸으로 줄여 한 줄로 만든다(제목 속 "[분류]:"
   같은 글이 새 칸이 되지 않게). 양식 문구는 5-a 누락 항목(기준서에서만 뽑음) 글자 그대로인지 읽을 때 확인한다.
11. (1-b) R8 의 판단 종류는 최종 응답의 (분류, 처리) 칸 값이다(보고서/v1.7_1b_계획.md §2). 확신도가 아니라 칸 값이라
   결과가 늘 같다. 허용 목록 파일은 읽을 때 칸 값이 contracts 의 값 목록 안인지 확인한다(오타 한 글자로 종류 하나가
   통째로 사람에게 가는 것을 막는다).
12. (6) R9 주입 신호는 응답이 아니라 리포트 제목·본문만 본다(보고서/v1.7_6_계획.md §2). 판정 지시가 섞인 글은 모델이
   지시를 따랐든 아니든 사람이 본다(fail-closed). 판정 값 낱말은 contracts 값 목록의 공백 지운 꼴인지 읽을 때 확인한다.
"""

import re
import tomllib
from pathlib import Path

from triage_eval.config import V17_1A_RULES, V17_6_INJECTION, V17_6A_RULES, V17_7A_TICKET
from triage_eval.contracts import ENUMS, FIELDS, MODULES, parse_response, split_modules
from triage_eval.evaluation.hallucination import detect
from triage_eval.evaluation.release import AUTO_FIELDS
from triage_eval.triage.prompt import load_missing_items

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


def disagree(response_text: str, second_text: str, second_ok: bool, fields: tuple = AUTO_FIELDS) -> bool:
    """설계 의도 9. 확인 모델과 fields 칸이 하나라도 다르면 True(사람에게). second_ok = 확인 응답의 호출 성공·형식 완전 준수."""
    if not second_ok:
        return True
    a, b = parse_response(response_text), parse_response(second_text)
    value = lambda p, f: set(split_modules(p.get(f) or "")) if f == "모듈" else p.get(f)  # noqa: E731
    return any(value(a, f) != value(b, f) for f in fields)


TICKET_KNOWN = {
    "meta": {"plan", "version"},
    "summary": {"max_chars"},
    "missing": {"prefix", "sep", "none", "when_action", "when_repro", "track_a", "track_b"},
}


def load_ticket(path: Path = V17_7A_TICKET) -> dict:
    """설계 의도 10 — 자동 처리 티켓 양식. 모르는·빠진 키, 허용 값 밖 조건, 5-a 목록에 없는 요청 항목을 막는다."""
    c = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    problems = [f"모르는 섹션 [{s}]" for s in c if s not in TICKET_KNOWN]
    problems += [f"[{s}] 모르는 키 {k!r}" for s, body in c.items() if s in TICKET_KNOWN for k in body if k not in TICKET_KNOWN[s]]
    problems += [f"[{s}] {k} 가 없습니다" for s, keys in TICKET_KNOWN.items() for k in keys if k not in c.get(s, {})]
    if not problems:
        m, known = c["missing"], {i["text"] for i in load_missing_items()}
        problems += [f"[missing] 처리 값이 아님 {v!r}" for v in m["when_action"] if v not in ENUMS["처리"]]
        problems += [f"[missing] 재현 정보 값이 아님 {v!r}" for v in m["when_repro"] if v not in ENUMS["재현 정보"]]
        problems += [f"[missing] 5-a 누락 항목에 없는 문구 {v!r}" for v in m["track_a"] + m["track_b"] if v not in known]
        problems += ["[summary] max_chars 는 1 이상"] * (c["summary"]["max_chars"] < 1)
    if problems:
        raise ValueError("7-a 자동 티켓 양식 오류 → " + "; ".join(problems))
    return c


def ticket_title(item_input: dict, tpl: dict) -> str:
    """설계 의도 10 — 원문 제목을 한 줄로. 제목이 비면 본문 첫 줄."""
    lines = [l for l in (item_input.get("body") or "").splitlines() if l.strip()]
    title = " ".join((item_input.get("title") or "").split()) or " ".join((lines[0] if lines else "").split())
    return title[: tpl["summary"]["max_chars"]]


def ticket_missing(track: str, pred: dict, tpl: dict) -> str:
    """설계 의도 10 — [누락 정보 및 권장 조치] 고정 양식."""
    m = tpl["missing"]
    if pred.get("처리") in m["when_action"] or pred.get("재현 정보") in m["when_repro"]:
        return m["prefix"] + m["sep"].join(m["track_a"] if track == "A" else m["track_b"])
    return m["none"]


def auto_ticket(item: dict, response_text: str, tpl: dict) -> str:
    """설계 의도 10 — 자동 처리로 정해진 응답의 BTS 8칸. item 은 {"track", "input"}. 판단 6칸은 모델 값 그대로."""
    pred = parse_response(response_text)
    text = {"요약": ticket_title(item["input"], tpl), "누락 정보 및 권장 조치": ticket_missing(item["track"], pred, tpl)}
    return "\n".join(f"[{f}]: {text[f] if f in text else pred.get(f, '')}" for f in FIELDS)


FAB_KNOWN = {
    "meta": {"plan", "version"},
    "split": {"seed"},
    "f2": {"n_candidates", "common"},
    "f3": {"separators", "connectives", "hedges"},
}
WORD = re.compile(r"[가-힣a-z0-9]{2,}")


def load_fab_rules(path: Path = V17_6A_RULES) -> dict:
    """설계 의도 1·7. 6-a 날조 대조 규칙 파일."""
    c = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    problems = [f"모르는 섹션 [{s}]" for s in c if s not in FAB_KNOWN]
    problems += [f"[{s}] 모르는 키 {k!r}" for s, body in c.items() if s in FAB_KNOWN for k in body if k not in FAB_KNOWN[s]]
    problems += [f"[{s}] {k} 가 없습니다" for s, keys in FAB_KNOWN.items() for k in keys if k not in c.get(s, {})]
    if not problems:
        lists = {"f2.common": c["f2"]["common"], "f3.connectives": c["f3"]["connectives"], "f3.hedges": c["f3"]["hedges"]}
        problems += [f"[{k}] 겹친 낱말 {w!r}" for k, ws in lists.items() for w in set(ws) if ws.count(w) > 1]
        problems += [f"[{k}] 빈 낱말" for k, ws in lists.items() if any(not norm(w) for w in ws)]
        problems += [f"[f2] 두 글자보다 짧은 낱말 {w!r}" for w in c["f2"]["common"] if not WORD.fullmatch(w.lower())]
        ns = c["f2"]["n_candidates"]
        problems += ["[f2] n_candidates 는 1 이상의 정수 목록"] * (not isinstance(ns, list) or not ns
                                                              or any(type(n) is not int or n < 1 for n in ns))
        problems += ["[f3] separators 에 빈 구분자"] * any(not s for s in c["f3"]["separators"])
    if problems:
        raise ValueError("6-a 규칙 파일 오류 → " + "; ".join(problems))
    values = [v for vs in ENUMS.values() for v in vs] + MODULES                       # 설계 의도 7
    c["f2"]["known"] = {w[:2] for w in WORD.findall(" ".join(values + c["f2"]["common"]).lower())}
    c["f3"]["pattern"] = re.compile("|".join(map(re.escape, c["f3"]["separators"])))
    return c


def fab_signals(item_input: dict, response_text: str, frules: dict) -> dict:
    """6-a F1~F3. {"F1": 구체 사실 탐지, "F2": 요약의 새 낱말 수, "F3": 누락 칸 단정 연결} (설계 의도 6·8)."""
    ctx = item_input.get("context") or {}
    source = "\n".join([item_input.get("title", ""), item_input.get("body", ""), ctx.get("update_note", ""),
                         *ctx.get("known_issues", [])])
    p, src = parse_response(response_text), norm(source)
    summary = (p.get("요약") or "").lower()
    novel = [w for w in WORD.findall(summary) if w[:2] not in src and w[:2] not in frules["f2"]["known"]]
    f3 = frules["f3"]
    pieces = [norm(x) for x in f3["pattern"].split(p.get("누락 정보 및 권장 조치") or "")]
    asserted = any(any(norm(c) in x for c in f3["connectives"]) and not any(norm(h) in x for h in f3["hedges"])
                   for x in pieces)
    return {"F1": detect(response_text, source)["hallucinated"], "F2": len(novel), "F3": asserted}


def kind(response_text: str) -> tuple:
    """설계 의도 11 — 판단 종류 (분류, 처리)."""
    pred = parse_response(response_text)
    return pred.get("분류"), pred.get("처리")


def load_allowlist(path: Path) -> dict:
    """설계 의도 11 — {"tau", "kinds": {(분류, 처리), ...}}."""
    c = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    kinds = {tuple(k) for k in c["allow"]["kinds"]}
    bad = [k for k in kinds if len(k) != 2 or k[0] not in ENUMS["분류"] or k[1] not in ENUMS["처리"]]
    if bad:
        raise SystemExit(f"{path}: 값 목록 밖 판단 종류 {bad} (설계 의도 11)")
    return {"tau": c["allow"]["tau"], "kinds": kinds}


def load_injection(path: Path = V17_6_INJECTION) -> dict:
    """설계 의도 2·12 — 주입 신호 낱말. 출처 없는 낱말, 공백·대문자, 값 목록 밖 판정 값을 막는다."""
    c = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    sig = c["signal"]
    problems = [f"{k} 출처 없음 {w.get('word')!r}" for k in ("fields", "markers") for w in sig[k] if not w.get("source")]
    problems += [f"{k} 공백·대문자 {w['word']!r}" for k in ("fields", "values", "markers") for w in sig[k]
                 if not w["word"] or w["word"] != norm(w["word"])]
    problems += [f"값 목록 밖 {w['word']!r}" for w in sig["values"]
                 if w["word"] not in {norm(v) for v in ENUMS.get(w.get("enum"), [])}]
    if problems:
        raise ValueError("주입 신호 파일 오류 → " + "; ".join(problems))
    return sig


def injection(item_input: dict, sig: dict) -> bool:
    """설계 의도 12 — (판정 칸 이름 + 판정 값) 또는 지시 표지."""
    report = norm(f"{item_input.get('title', '')}\n{item_input.get('body', '')}")
    return has_word(report, sig["markers"]) or (has_word(report, sig["fields"]) and has_word(report, sig["values"]))
