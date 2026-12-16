"""Critical 체크리스트(방법 M2) — 첫 응답 뒤 예/아니오 질문 6개를 묻고, Critical 로 올릴지는 코드가 정한다.

방법 비교(v1.4)에서 판정 예시를 넣는 방법(M1)과 함께 시험해 채택된 방법이다. 7B 모델은 Critical 을 놓치는 일이 많은데,
"Critical 인가?"를 통째로 묻는 대신 기준서의 Critical 조건을 사실 질문으로 쪼개 물으면 놓침이 줄었다.

[설계 의도]
1. 질문 문구는 판정 기준서의 Critical 조건(§4.1, F-2)을 그대로 옮긴 6문항이다. 6번은 서버 장애와 민감한 텍스트를 함께 묻되
   답을 "서버 장애 / 민감한 텍스트 / 아니오" 중 하나로 받는다. 재현 정보가 부족할 때 서버 장애만 예외로 올리는 규칙
   (기준서 H-3a·H-1b)을 적용하려면 이 구분이 필요하다.
2. 올리기만 한다. 첫 응답이 이미 Critical 이면 답을 기록만 하고 바꾸지 않는다. [우선순위] 줄만 바꾸고,
   바뀐 우선순위는 후처리 안전장치 H-1 이 긴급 사인 요청으로 보낸다.
3. 판단 칸(분류·우선순위·재현 정보)이 허용 값 밖이면 바꾸지 않는다. 허용 값 밖인 값을 Critical 로 덮으면 형식 위반이 가려진다.
4. 질문·스키마의 지문(assets_sha256)을 실행 기록에 남긴다. 회귀 게이트는 기준선과 이 값이 다르면 "방법 구성 변경"으로 알린다.
5. (v1.7 M2 보완, 보고서/v1.7_M2_계획.md §2) v2 는 질문 7(기준서 §4.1 앱 재실행 규칙)을 더하고 모든 응답에 묻는다.
   질문 1은 "우회 방법이 없는가"를 묻지만, 기준서는 반복 크래시면 우회할 수 있어도 Critical 이라 따로 묻는다.
   7번만 예일 때는 빈도를 본다(기준서 "1회면 F-2대로 Major"): 결함이면 항상·간헐적일 때만 올리고, 결함이 아니면 1회일 때만 뺀다.
6. v2 에서 분류가 결함이 아닌데 예가 나오면 응답을 고치지 않고 flag 만 세운다(채점의 R7, 사람에게).
   코드가 분류·우선순위를 바꾸면 "해당 없음인데 Critical" 같은 앞뒤가 맞지 않는 응답이 생긴다. 답을 읽지 못하면 v1 과 같이
   아무것도 바꾸지 않는다(계획은 "예가 하나라도 있으면"만 정했다). v1 은 지금 기준 구성이라 그대로 둔다.
"""

import hashlib

from triage_eval.contracts import ENUMS, replace_field

YES, NO = "예", "아니오"
Q6_CHOICES = ["서버 장애", "민감한 텍스트", NO]
CHECKLIST = [
    "이 현상 때문에 게임 실행·로그인·메인 진행을 할 수 없고, 우회 방법이 없는가?",
    "결제 후 미지급·이중 결제처럼 유료 결제에 피해가 있는가?",
    "캐릭터·아이템·재화 데이터가 사라지거나 이전 상태로 되돌아갔는가?",
    "재화·보상·입장 기회를 반복해서 얻는 악용이 가능하거나, 승패·랭킹 기록이 남지 않는가?",
    "공지된 조정 내용과 실제 수치가 크게 다른가?",
    "여러 유저가 동시에 겪는 서버 장애로 보이는가, 또는 분쟁 지역 명칭·필터를 우회한 욕설처럼 민감한 텍스트 오류인가?",
]
KEYS = [f"q{i}" for i in range(1, 7)]
SCHEMA = {
    "type": "object",
    "properties": {**{k: {"type": "string", "enum": [YES, NO]} for k in KEYS[:5]},
                   "q6": {"type": "string", "enum": Q6_CHOICES}},
    "required": KEYS,
}
POLICY = {"asked_when": "분류=결함", "rule": "upgrade_only", "num_predict": 96}

# v2 (설계 의도 5·6) — 질문 7은 기준서 §4.1 앱 재실행 규칙 문장을 옮겼다
Q7 = "버그 때문에 화면 멈춤·터치 무반응·앱 꺼짐이 생겨 앱을 다시 실행해야 하는 일이 반복되는가? 다른 곳에서는 괜찮아도 같다."
CHECKLIST_V2 = CHECKLIST + [Q7]
KEYS_V2 = KEYS + ["q7"]
SCHEMA_V2 = {**SCHEMA, "properties": {**SCHEMA["properties"], "q7": {"type": "string", "enum": [YES, NO]}},
             "required": KEYS_V2}
POLICY_V2 = {"asked_when": "모든 응답", "rule": "upgrade_only(결함) · flag R7(결함 아님)", "num_predict": 96}
REPEATED = ("항상", "간헐적")


def checklist_text(version: str = "v1") -> str:
    qs, last = (CHECKLIST_V2, "q7") if version == "v2" else (CHECKLIST, "q6")
    lines = ["", "[Critical 확인 질문]",
             "위 리포트와 1차 판정을 보고, 리포트에 적힌 내용만으로 답하세요. 확실하지 않으면 아니오입니다."]
    lines += [f"{n}. {q}" for n, q in enumerate(qs, start=1)]
    lines.append(f"JSON으로 답하세요. 키는 q1~{last}입니다. q1~q5" + (", q7" if version == "v2" else "") +
                 "의 값은 예 또는 아니오, q6의 값은 서버 장애, 민감한 텍스트, 아니오 중 하나입니다.")
    return "\n".join(lines)


def build_prompt(base_prompt: str, first_response: str, version: str = "v1") -> str:
    return f"{base_prompt}\n\n[1차 판정]\n{first_response.strip()}\n{checklist_text(version)}"


def should_ask(pred: dict, version: str = "v1") -> bool:
    return version == "v2" or pred.get("분류") == "결함"


def decide_v2(pred: dict, answers: dict) -> tuple[bool, bool, str]:
    """설계 의도 5·6 — (올릴지, 사람에게 보낼지(R7), 사유). answers 는 q1~q7 값."""
    if not answers or any(k not in answers for k in KEYS_V2):
        return False, False, "체크리스트 답 없음"
    hits = [k for k in KEYS[:5] if answers[k] == YES] + ["q6"] * (answers["q6"] != NO) + ["q7"] * (answers["q7"] == YES)
    freq = pred.get("발생 빈도")
    if pred.get("분류") != "결함":
        if not hits or (hits == ["q7"] and freq == "1회"):
            return False, False, "결함 아님 — 예 없음" if not hits else "결함 아님 — 7번만 예, 1회"
        return False, True, f"결함 아님 — {','.join(hits)} 예, 사람에게 (R7)"
    upgraded, reason = decide_upgrade(pred, answers, repeated_crash="q7" in hits and freq in REPEATED)
    return upgraded, False, reason


def decide_upgrade(pred: dict, answers: dict, repeated_crash: bool = False) -> tuple[bool, str]:
    """설계 의도 2·3 — (올릴지, 사유). answers 는 q1~q6 값. repeated_crash 는 v2 질문 7(설계 의도 5)."""
    if any(pred.get(f) not in ENUMS[f] for f in ("분류", "우선순위", "재현 정보")):
        return False, "판단 필드 허용 값 밖 — 변경 안 함"
    if pred["우선순위"] == "Critical":
        return False, "이미 Critical — 기록만"
    if not answers or any(k not in answers for k in KEYS):
        return False, "체크리스트 답 없음"
    server = answers["q6"] == "서버 장애"
    any_yes = any(answers[k] == YES for k in KEYS[:5]) or answers["q6"] != NO or repeated_crash
    if pred["재현 정보"] == "부족":
        return (True, "재현 정보 부족이지만 서버 장애 의심 (H-1b)") if server else (False, "재현 정보 부족 (H-3a)")
    return (True, "체크리스트 '예' — Critical") if any_yes else (False, "체크리스트 모두 아니오")


def apply_upgrade(text: str) -> str:
    return replace_field(text, "우선순위", "Critical")


def assets_sha256(version: str = "v1") -> str:
    """설계 의도 4. 계산식은 방법 비교 때와 같다(예시 블록 자리는 빈 문자열) — 기준선 실행 기록의 값과 비교되기 때문이다."""
    parts = ["", checklist_text(version), repr(SCHEMA_V2 if version == "v2" else SCHEMA)]
    return hashlib.sha256("\x00".join(parts).encode("utf-8")).hexdigest()
