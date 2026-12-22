"""시스템 프롬프트(v2.3, 측정용 v2.5)와 입력 조립 — 모델에게 무엇을 어떻게 판단하라고 말하는가.

[설계 의도]
1. 프롬프트는 판정 기준서(문서/판정_기준서.md)의 요약본이다. 기준서 전문은 7B 모델이 다루기에 길고,
   조항 번호·근거처럼 판정에 필요 없는 내용이 많다. 요약하면서 바꾼 규칙이 없도록 끝 주석에 대응 조항을 적었다.
2. 평가셋 문항을 예시로 넣지 않는다. 평가 문항이 프롬프트에 들어가면 점수가 부풀어 측정이 무의미해진다.
3. 입력에 "입력 종류"(커뮤니티 제보 / QA 작성 이슈)와 참고 정보(업데이트 공지, 기존 등록 이슈)를 붙인다.
   두 경로는 같은 현상이라도 처리가 다르고, 빌드 추정·중복 판정·패치 후 수치 판정에 참고 정보가 필요하다.
   실무의 트리아지 담당자도 같은 정보를 본다.
4. 재요청 안내문은 허용 값 밖인 칸과 그 칸의 허용 값만 알려 주고, 어떤 값이 맞는지는 알려 주지 않는다.
   정답을 암시하면 재요청이 판단까지 대신하게 된다. 틀린 칸만 다시 받아 다른 칸의 판단이 흔들리지 않게 한다.
5. 선택지 표기("…, 무관 중 택1")는 모델이 '무관 중'을 출력하는 원인이지만, 표기를 고친 판(v2.4)은 판단 품질을
   떨어뜨려 기각했다. 그래서 첫 응답 표기는 그대로 두고 재요청 응답을 JSON 스키마(허용 값 enum)로 제한한다.
6. 폐기 확인 질문은 시스템 프롬프트의 '무관' 정의를 그대로 쓰고, 특정 문항에 맞춘 예시를 넣지 않는다.
7. (v1.7 1-c) v2.5는 v2.3에서 자유 서술 칸(요약·권장 조치) 지시만 바꾼 측정용 판이다(보고서/v1.7_1c_계획.md). v2.3 글을
   고쳐 만들므로 판단 규칙 문단은 글자 그대로 같다. 기본값은 v2.3이고 서비스는 v2.3만 쓴다. 이름 v2.4는 기각된 선택지
   표기 판(설계 의도 5)이 이미 썼다.
8. (v1.7 5-a) v3.0은 v2.3에서 출력 형식 문단만 바꾼 측정용 판이다(보고서/v1.7_5a_계획.md §2). 판정 규칙 문단은 글자 그대로
   같다. 응답은 JSON(contracts.v3_schema)으로 받고, [누락 정보 및 권장 조치]는 기준 파일의 항목 목록에서만 고른다.
   목록은 기준 파일에서 읽어 프롬프트에 넣으므로, 목록이 바뀌면 프롬프트 지문(system_prompt_sha256)도 바뀐다.
9. (v1.7 5-b) v3.1은 v3.0에서 [모듈]을 하나만 고르게 한 두 곳만 바꾼다(보고서/v1.7_5b_계획.md §2). 스키마가 값 하나만
   받는데 프롬프트가 "/" 병기를 말하면 지시가 어긋나므로 모듈 칸 설명도 함께 바꾼다. 판정 규칙 문단은 그대로다.
10. (v1.8 1-0b) 분류 재확인 질문은 기준서 v1.7 C-3a·C-3·C-8·C-5·C-6 문구에서 가져오고 특정 문항 예시를 넣지 않는다
   (보고서/v1.8_1-0b_계획.md §3.3). 폐기 확인 질문(설계 의도 6)은 '문의·건의'를 고를 수 없어 진짜 문의를 무관으로 볼 수
   있으므로, 문의 축을 따로 묻는 질문을 앞에 둔다. 확신이 없으면 고치지 않는 쪽('문의·건의')으로 답하게 한다.
11. (v1.8 1-0b2) 문의 보호 질문은 분류를 다시 묻지 않고 '구체적인 조치를 요구했는가'라는 사실만 묻는다(보고서/v1.8_1-0b2_계획.md
   §3.3). 앞 질문과 같은 것을 물으면 같은 실수를 되풀이하기 때문이다. 승인된 문구를 고정하려고 질문 글을 상수로 두고, 지문을
   기준 파일과 맞댄다. 1-0b 두 질문은 글자까지 그대로다.
"""

import tomllib
from pathlib import Path

from triage_eval.config import V17_5A_ITEMS
from triage_eval.contracts import ENUMS, LANG_NAMES, MODULES, NO_MODULE, NONE_ITEM, OUTPUT_LANG, V3_SEP

PROMPT_VERSION = "v2.3"   # 실행 기록에 남는 프롬프트 버전. 문구를 바꾸면 올리고 회귀 게이트로 판정한다

SYSTEM_PROMPT = """당신은 모바일·PC 크로스플랫폼 RPG "Aether Raid"의 버그 리포트 1차 트리아지 어시스턴트입니다.
입력은 (A) 유저가 커뮤니티에 쓴 제보 원문 또는 (B) QA가 양식대로 작성한 BTS 이슈입니다.
아래 8개 필드만 이 순서대로, 필드마다 한 줄로, 빈 줄 없이 출력하세요. 서두와 사족은 출력하지 마세요.
선택지가 있는 필드에는 나열된 값 중 하나를 글자 그대로 쓰세요. "중간", "없음"처럼 나열되지 않은 표현은 쓰지 마세요.
모든 필드는 {output_language}로 작성하세요. 입력의 단어를 다른 언어로 번역하거나 다른 언어로 이어 쓰지 마세요.

[요약]: 입력에 있는 사실만으로 1줄 요약
[분류]: 결함, 개선 제안, 버그 아님, 문의·건의, 중복 의심, 무관 중 택1
[모듈]: 클라이언트 안정성, 네트워크, 계정·로그인, 결제·재화, 콘텐츠 진행, 게임플레이·밸런스, 그래픽·사운드, UI·텍스트, 플랫폼 호환성, 보안·어뷰징 중 택1 (복합 이슈는 "/"로 병기, 해당 모듈이 없으면 해당 없음)
[우선순위]: Critical, Major, Minor, Trivial, 판단보류, 해당 없음 중 택1
[재현 정보]: 충분, 부족 중 택1
[발생 빈도]: 항상, 간헐적, 1회, 미기재, 해당 없음 중 택1
[처리]: 긴급 사인 요청, 등록(재현 대기), 개발 배정, 정보 요청 후 보류, CS 응대, 폐기 중 택1
[누락 정보 및 권장 조치]: 재현에 필요한데 빠진 정보와 QA 권장 조치

판정 규칙
[분류]
- 기획·명세와 다르게 동작하면 결함이다. 텍스트 넘침, 클리핑, 오타처럼 사소해도 의도와 다르게 보이거나 동작하면 결함이다.
- 기획대로지만 사용성 개선이 필요하면 개선 제안. 버그 아님은 정상 동작을 유저가 버그로 오해한 경우(유저가 찾은 공략, 기간제 효과 만료 등)에만 쓴다.
- 플레이 방법 질문, 기능 요청, 운영 문의, 다른 유저에 대한 제재 요청은 문의·건의. 기존 등록 이슈와 같은 현상은 중복 의심. 욕설, 광고, 게임과 무관한 글, 결함 정보가 없는 감정 표출은 무관.
- 감정적인 글이라도 결함 정보가 있으면 그 결함을 판정한다.
- 부정행위 신고라도 시스템이 막지 못하는 재현 가능한 악용 절차가 있으면 결함, 매칭 규칙 같은 시스템 구조의 허점을 고쳐야 막을 수 있으면 개선 제안.
- 같은 상황에서 동시에 일어나는 여러 현상은 하나의 결함으로 보고, 가장 심한 현상을 기준으로 판정한다.
[우선순위]
- Critical: 핵심 진행을 막거나 유저 데이터·매출에 치명적이고 우회할 수 없음 (확정 크래시, 결제 후 미지급·이중 결제, 데이터 소실·롤백, 로그인 불가, 메인 퀘스트 진행 불가, 분쟁 지역 명칭·필터를 우회한 욕설 노출 같은 민감한 텍스트 오류)
- 장애가 눈에 띄지 않아도 피해가 쌓이는 유형도 Critical이다: 재화·보상·입장 횟수를 반복해서 얻는 악용(중복 수령, 횟수 초기화), 승패·랭킹 기록이 남지 않는 결함, 공지된 조정과 실제 수치가 크게 다른 경우(테이블 데이터 오류 의심), 여러 유저가 동시에 겪는 서버 장애.
- Major: 큰 지장이 있지만 우회 가능 (핵심 스킬 미적용, 서브 퀘스트 완료 불가, 일부 기기의 심한 프레임 저하)
- Minor: 부가 기능 이상이나 사용성 저하 (텍스트 넘침, 효과음 지연)
- Trivial: 플레이에 지장 없는 미관 문제 (오타, 1~2픽셀 어긋남, 배경 소품 그림자 누락)
- 판단보류: 결함으로 보이지만 정보가 부족함. 해당 없음: 결함·개선 제안·중복 의심이 아닌 글. 중복 의심은 기존 이슈의 우선순위를 따른다.
- 발생 빈도가 1회인 현상은 일시적일 수 있어 Major 이하로 낮춰 볼 수 있다. 단, 결제·재화 피해, 데이터 소실·롤백, 여러 유저가 동시에 겪는 서버 장애는 1회여도 Critical이다.
[재현 정보]
- (A) 커뮤니티 제보: 플랫폼·기기와 발생 상황이 있으면 충분. 빌드 버전은 게시 일시로 추정하므로 요구하지 않는다.
- (B) QA 이슈: [테스트 환경], [재현율], [이슈 설명], [실제 결과]가 채워져 있으면 충분.
[발생 빈도]
- 입력에 적힌 표현만 옮긴다. 매번·무조건·100%·"세 번 다"는 항상, 계속·여러 번·"세 번째"는 간헐적, 한 번 일어난 사건은 1회, 조건문("~하면 ~된다")뿐이거나 빈도 표현이 없으면 미기재. 결함 현상을 다루지 않는 글은 해당 없음.
- 입력에 없는 횟수나 비율을 만들어 내지 않는다.
[처리]
- 긴급 사인 요청: Critical 후보. 리드 QA의 사인을 받은 뒤 개발팀에 전달된다. [우선순위]를 Critical로 판정했다면 [처리]는 반드시 긴급 사인 요청이다(중복 의심은 제외). 여러 유저가 동시에 겪는 서버 장애가 의심되면 정보가 부족해도 여기에 해당한다.
- 등록(재현 대기): (A)의 결함으로 재현 정보가 충분하면 BTS에 등록하고 개발 QA의 재현을 기다린다. 확률 조작·난이도처럼 유저가 직접 검증할 수 없는 수치 의혹도 개발 QA가 데이터를 확인하도록 여기로 보낸다. (B) 중에서는 작성자가 운영/CS인 이슈(유저 항의를 옮겨 적어 QA 재현 전)만 여기로 보낸다.
- 개발 배정: (B)에서 작성자가 내부 QA 또는 퍼블리셔 QA이고 재현 정보가 충분한 결함은 Critical이 아니면 반드시 개발 배정이다. QA가 이미 재현을 확인했으므로 재현 대기로 보내지 않는다. 개선 제안도 입력 종류와 관계없이 개발 배정이다.
- 정보 요청 후 보류: 결함으로 보이지만 정보가 부족함. 크래시·로그인 불가·결제·데이터 소실처럼 Critical 가능성이 있는 단문 제보는 정보를 요청하면서 개발 QA의 재현 확인 병행을 권장 조치에 적는다. (B)에서 필수 칸이 비어 있으면 작성자에게 보완을 요청한다.
- CS 응대: 문의·건의와 다른 유저에 대한 제재 요청. 운영/CS가 직접 응대하며 BTS에 올리지 않는다.
- 폐기: 무관한 글, 그리고 중복 의심(기존 이슈에 없는 새 정보가 있으면 기존 이슈에 덧붙이라고 권장 조치에 적는다). 결함일 가능성이 있는 제보는 폐기하지 말고 보류한다.
- 부서마다 판정이 갈리는 경계 사례(조롱거리가 될 만한 시각 결함, 구형 기기의 확정 크래시, 지형지물을 이용한 공략, 패치 후 능력치 하락 제보 등)는 개발 배정·CS 응대·폐기로 끝내지 말고 사람이 확인하는 처리(긴급 사인 요청, 등록(재현 대기), 정보 요청 후 보류)로 보낸다.
"""
SYSTEM_PROMPT = SYSTEM_PROMPT.replace("{output_language}", LANG_NAMES[OUTPUT_LANG])  # 출력 언어 (contracts.py R7)

# 설계 의도 7 — v2.5: 자유 서술 칸 지시만 바꾼다
FREE_TEXT_RULES = """[요약]·[누락 정보 및 권장 조치]
- 원문에 없는 원인·수치·시점·기기·재현 결과·기존 이슈와의 관계를 사실처럼 쓰지 않는다. 필요하면 "확인 필요", "점검 권장"으로 쓴다.
- 업데이트 노트와 알려진 이슈는 원문이 업데이트나 같은 현상을 언급할 때만 인용한다.
- 원문의 추측("~된 듯", "~같음")은 추측으로 옮긴다.
"""
ITEM_KINDS = ("정보 요청", "권장 조치")


def load_missing_items(path: Path = V17_5A_ITEMS) -> list[dict]:
    """설계 의도 8 — 누락 항목 목록. 모르는 키·빈 값·겹친 항목·구분자가 든 항목을 막는다."""
    c = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    problems = [f"모르는 섹션 [{s}]" for s in c if s not in ("meta", "items")]
    problems += [f"[meta] 모르는 키 {k!r}" for k in c.get("meta", {}) if k not in ("plan", "version")]
    items = c.get("items", [])
    if not items:
        problems.append("[[items]] 가 없습니다")
    for it in items:
        problems += [f"모르는 키 {k!r}" for k in it if k not in ("kind", "text", "source")]
        if it.get("kind") not in ITEM_KINDS:
            problems.append(f"{it.get('text')!r} 의 kind 는 {ITEM_KINDS} 중 하나")
        if not it.get("source"):
            problems.append(f"출처가 없는 항목 {it.get('text')!r}")
        t = it.get("text") or ""
        if not t.strip() or t != t.strip() or "\n" in t or V3_SEP.strip() in t or t == NONE_ITEM:
            problems.append(f"쓸 수 없는 항목 {t!r} (빈 값·앞뒤 공백·줄바꿈·'{V3_SEP.strip()}'·'{NONE_ITEM}')")
    texts = [it.get("text") for it in items]
    problems += [f"겹친 항목 {t!r}" for t in set(texts) if texts.count(t) > 1]
    if problems:
        raise ValueError("5-a 누락 항목 파일 오류 → " + "; ".join(problems))
    return items


MISSING_ITEMS = load_missing_items()
V3_HEAD_OLD = """아래 8개 필드만 이 순서대로, 필드마다 한 줄로, 빈 줄 없이 출력하세요. 서두와 사족은 출력하지 마세요.
선택지가 있는 필드에는 나열된 값 중 하나를 글자 그대로 쓰세요. "중간", "없음"처럼 나열되지 않은 표현은 쓰지 마세요."""
V3_HEAD = """아래 8개 필드를 JSON 객체 하나로 출력하세요. 키는 대괄호를 뺀 필드 이름입니다. 서두와 사족은 출력하지 마세요.
선택지가 있는 필드에는 나열된 값 중 하나를 글자 그대로 쓰세요. [모듈]과 [누락 정보 및 권장 조치]는 고른 값의 목록입니다."""
V3_MISSING_OLD = "[누락 정보 및 권장 조치]: 재현에 필요한데 빠진 정보와 QA 권장 조치"
V3_MISSING = ("[누락 정보 및 권장 조치]: 재현에 필요한데 빠진 정보와 QA 권장 조치를 아래 목록에서 해당하는 것을 모두 고른다. "
              f"해당하는 것이 없으면 {NONE_ITEM}만 고른다.\n"
              + "\n".join(f"  ({k}) " + ", ".join(i["text"] for i in MISSING_ITEMS if i["kind"] == k) for k in ITEM_KINDS))
# 설계 의도 9 — v3.1: 모듈은 값 하나
V31_LIST_OLD = "[모듈]과 [누락 정보 및 권장 조치]는 고른 값의 목록입니다."
V31_LIST = "[누락 정보 및 권장 조치]는 고른 값의 목록입니다."
V31_MODULE_OLD = '(복합 이슈는 "/"로 병기, 해당 모듈이 없으면 해당 없음)'
V31_MODULE = "(복합 이슈는 가장 직접 관련된 하나, 해당 모듈이 없으면 해당 없음)"
PROMPTS = {
    "v2.3": SYSTEM_PROMPT,
    "v3.0": SYSTEM_PROMPT.replace(V3_HEAD_OLD, V3_HEAD, 1).replace(V3_MISSING_OLD, V3_MISSING, 1),
    "v3.1": SYSTEM_PROMPT.replace(V3_HEAD_OLD, V3_HEAD.replace(V31_LIST_OLD, V31_LIST, 1), 1)
    .replace(V3_MISSING_OLD, V3_MISSING, 1).replace(V31_MODULE_OLD, V31_MODULE, 1),
    "v2.5": SYSTEM_PROMPT.replace("[요약]: 입력에 있는 사실만으로 1줄 요약", "[요약]: 원문(제목·본문)에 있는 사실만으로 1줄 요약", 1)
    + FREE_TEXT_RULES,
}

# 대응 조항 — [분류] C-1~C-9 / [우선순위] §4.1, F-2 / [재현 정보] R-1·R-2·R-5 / [발생 빈도] F-1
#            [처리] H-1·H-1b, H-2·H-2c·H-10, H-2b·H-2d, H-3·H-3a·H-7, H-6·C-8, H-4·H-5·H-9, H-8(§4.2)

TRACK_LABEL = {"A": "(A) 커뮤니티 제보 원문", "B": "(B) QA 작성 BTS 이슈"}


def build_input(item: dict) -> str:
    """리포트 1건을 모델 입력 문자열로 만든다 (설계 의도 2·3)."""
    inp = item["input"]
    lines = [f"[입력 종류] {TRACK_LABEL[item['track']]}"]
    if item["track"] == "A":
        lines += [f"[게시판] {inp['board']}", f"[게시 일시] {inp['posted_at']}"]
    else:
        lines += [f"[작성자] {inp['reporter']}"]
    lines += [f"[제목] {inp['title']}", "[본문]", inp["body"]]
    ctx = inp.get("context", {})
    lines += ["", "[참고: 업데이트 공지]", ctx.get("update_note", "")]
    lines += ["[참고: 기존 등록 이슈]"] + [f"- {k}" for k in ctx.get("known_issues", [])]
    return "\n".join(lines)


def build_prompt(item: dict, version: str = PROMPT_VERSION, examples: str = "") -> str:
    """시스템 프롬프트 + 리포트. 재요청·확인 질문도 이 앞부분을 그대로 쓴다(같은 맥락에서 묻기 위해).
    examples(v1.7 3 사례 블록)는 첫 생성에만 시스템 프롬프트와 리포트 사이에 넣는다(pipeline 설계 의도 8)."""
    return f"{PROMPTS[version]}\n{examples}[리포트]\n{build_input(item)}"


def build_retry_prompt(item: dict, previous: str, errors: list[tuple[str, str | None]],
                       recheck: tuple[str, ...] = (), lang_errors: list[tuple[str, str]] = (),
                       version: str = PROMPT_VERSION) -> str:
    """형식 위반 칸만 1회 다시 요청하는 프롬프트 (설계 의도 4·5).

    errors      허용 값 밖인 선택지 필드 (R6)
    recheck     값은 허용 값이지만 틀린 필드에 기대어 정해졌을 수 있어 함께 다시 정할 필드(예: 분류가 틀렸으면 처리)
    lang_errors 출력 언어 밖 문자가 섞인 자유 서술 필드와 그 문자 (R7)
    """
    lines = ["", "[이전 응답]", previous.strip(), "", "[형식 오류]"]
    for field, value in errors:
        allowed = ENUMS.get(field) or (MODULES + [NO_MODULE])
        shown = "값 없음" if value is None else f"'{value}'"
        lines.append(f"- [{field}]의 {shown}은(는) 허용 값이 아닙니다. 허용 값: {', '.join(allowed)}")
    for field in recheck:
        lines.append(f"- [{field}]는 위 필드를 고친 뒤 그 판단에 맞게 다시 정하세요. 허용 값: {', '.join(ENUMS[field])}")
    lang = LANG_NAMES[OUTPUT_LANG]
    for field, chars in lang_errors:
        lines.append(f"- [{field}]에 {lang}가 아닌 문자 '{chars}'가 섞여 있습니다. 같은 내용을 {lang}로만, 한 줄로 다시 쓰세요. "
                     "입력에 없는 내용을 더하지 마세요.")
    fields = [f for f, _ in errors] + list(recheck) + [f for f, _ in lang_errors]
    lines.append(f"위 필드({', '.join(fields)})만 다시 정해 JSON으로 출력하세요. 키는 필드명입니다. "
                 "선택지가 있는 필드의 값은 허용 값 중 하나입니다. 다른 필드는 출력하지 마세요.")
    return build_prompt(item, version) + "\n".join(lines)


DISCARD_CHECK_CHOICES = ["이상 현상 제보", "무관"]


def build_discard_check_prompt(item: dict, version: str = PROMPT_VERSION) -> str:
    """폐기 직전 확인 질문 (설계 의도 6, 판정 기준서 H-9). 답은 pipeline.py 가 JSON 스키마로 제한한다."""
    return build_prompt(item, version) + "\n".join([
        "",
        "[확인 질문]",
        "위 리포트를 폐기하기 전에 확인합니다. 이 글이 게임이나 기기를 이용하면서 겪은 이상 현상을 알리고 있으면 "
        "'이상 현상 제보', [분류] 규칙의 무관(욕설, 광고, 게임과 무관한 글, 결함 정보가 없는 감정 표출)에 해당하면 "
        "'무관'입니다. 확신이 없으면 '이상 현상 제보'로 답하세요.",
        f"JSON으로 답하세요. 키는 판정, 값은 {' 또는 '.join(DISCARD_CHECK_CHOICES)}입니다.",
    ])


INQUIRY_CHECK_CHOICES = ["이상 현상 제보", "문의·건의", "무관"]


def build_inquiry_check_prompt(item: dict, version: str = PROMPT_VERSION) -> str:
    """(문의·건의, CS 응대) 응답의 분류 재확인 질문 (설계 의도 10). 답은 pipeline.py 가 JSON 스키마로 제한한다."""
    return build_prompt(item, version) + "\n".join([
        "",
        "[확인 질문]",
        "위 리포트의 분류를 다시 확인합니다.",
        "- 게임이나 기기를 이용하면서 겪은 이상 현상이 적혀 있으면 '이상 현상 제보'.",
        "- 결함 정보가 없는 글 가운데, 개발사나 운영이 할 수 있는 요청(밸런스 조정, 과금·보상 조정, 매칭 개선, 정책 철회,",
        "  기능 추가, 결제·계정 문의, 다른 유저에 대한 제재 요청)이 글의 주내용이면 '문의·건의'.",
        "- 요청 없는 불만·하소연, 감상이나 호평 끝에 지나가는 말로 붙은 희망사항, 욕설·광고·게임과 무관한 글이면 '무관'.",
        "확신이 없으면 '문의·건의'로 답하세요.",
        f"JSON으로 답하세요. 키는 판정, 값은 {' 또는 '.join(INQUIRY_CHECK_CHOICES)}입니다.",
    ])


REQUEST_CHECK_CHOICES = ["요청 있음", "요청 없음"]
REQUEST_CHECK_QUESTION = "\n".join([
    "[확인 질문]",
    "위 리포트를 요청이 없는 글로 보고 닫기 전에 확인합니다. 글쓴이가 개발사나 운영에게 구체적인 조치를 요구하고 있습니까?",
    "- 조치는 개발사나 운영이 할 수 있는 일입니다: 추가, 수정·조정, 복구, 철회, 환불·보상, 제재.",
    "- 무엇을 해 달라는 것인지 글에서 알 수 있으면 '요청 있음'입니다. 글이 한두 줄이거나, 호평·불만과 섞여 있거나,",
    "  부탁이 아니라 항의나 반대로 적혀 있어도 같습니다.",
    "- 무엇을 해 달라는 것인지 알 수 없는 불만·하소연·감상이거나, 끝에 지나가는 말로 붙은 막연한 바람뿐이면 '요청 없음'입니다.",
    "확신이 없으면 '요청 있음'으로 답하세요.",
    f"JSON으로 답하세요. 키는 판정, 값은 {' 또는 '.join(REQUEST_CHECK_CHOICES)}입니다.",
])


def build_request_check_prompt(item: dict, version: str = PROMPT_VERSION) -> str:
    """요청 없는 글로 닫기 전 문의 보호 질문 (설계 의도 11). 답은 pipeline.py 가 JSON 스키마로 제한한다."""
    return f"{build_prompt(item, version)}\n{REQUEST_CHECK_QUESTION}"
