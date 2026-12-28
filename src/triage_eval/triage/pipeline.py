"""리포트 1건 처리 — 첫 응답 → 칸 재요청 → Critical 체크리스트 → 폐기 확인 → 후처리 안전장치.

    처리 결과 = triage(client, item)

평가(평가셋 실행)가 이 함수를 쓰고, 서비스(링크로 들어온 리포트, 문서/서비스_설계.md)도 이 함수를 쓰도록 설계했다.
평가에서 잰 성능이 곧 서비스의 성능이 되도록 두 경로가 같은 코드를 지나게 하기 위해서다.

[설계 의도]
1. 칸 재요청: 응답이 허용 값(R6)이나 출력 언어(R7)를 어기면 틀린 칸만 1회 다시 묻는다.
   - 응답 전체를 다시 생성하면 형식에 문제가 없던 칸의 판단까지 바뀐다(프롬프트 개정 실험에서 응답 64개 중 29~49개가 바뀌었다).
   - 분류·우선순위·재현 정보 중 하나가 틀렸으면 [처리]도 함께 다시 정하게 한다. 처리는 그 판단에서 정해지므로,
     분류만 고치면 "결함인데 폐기" 같은 앞뒤가 맞지 않는 응답이 남는다.
   - 재요청 응답은 JSON 스키마로 제한한다. 선택지 칸은 허용 값 enum, 자유 서술 칸은 허용 문자 패턴(한 줄)이다.
     텍스트로만 다시 물으면 모델이 '무관 중', '과熱' 같은 틀린 값을 그대로 되풀이했다.
   - 받은 값은 다시 검증해, 허용 값일 때만 첫 응답의 그 줄에 넣는다. 코드가 비슷한 값으로 고쳐 주지 않는다.
   - 실행 환경이 pattern 을 지원하지 않아 호출이 실패하면 pattern 없이 한 번 더 부르고 그 사실을 기록한다.
   - 첫 응답은 제한하지 않는다. 8칸 전체를 JSON 으로 받으면 출력 형식 자체가 바뀐다.
2. Critical 체크리스트(checklist.py)는 재요청 뒤, 폐기 확인 앞에 묻는다. 형식이 고쳐진 판단을 보고 묻기 위해서다.
3. 폐기 확인: 최종 [처리]가 폐기이고 [분류]가 중복 의심이 아니면, 폐기 직전에 "이상 현상 제보 / 무관"을 1회 묻는다.
   폐기는 되돌릴 수 없고 아무도 다시 보지 않는 처리라 이 처리에만 확인 단계를 둔다(기준서 H-9). "이상 현상 제보"면
   [처리]를 정보 요청 후 보류로 바꾸고 [분류]는 그대로 둔다. 중복 의심은 기존 이슈에 덧붙이고 폐기하는 것이 규칙이라 제외한다.
4. 모든 호출(첫 응답·재요청·확인 질문)을 attempts 에 남기고, 지연은 호출 시간의 합으로 기록한다.
   재요청·확인에 드는 시간도 실제 운영에서 드는 비용이다.
5. 후처리 안전장치(guardrail.py)는 마지막에 적용하고, 모델 원본은 raw_response_text 로 남긴다.
6. (v1.7 5-a·5-b) 프롬프트 v3.0·v3.1 이면 첫 생성만 JSON 스키마(contracts.v3_schema)로 받고 곧바로 8칸 글로 바꾼다(render_v3).
   그 뒤 칸 재요청·체크리스트·폐기 확인·안전장치는 v2.3 과 같은 코드를 지난다. 모델이 낸 JSON 원문은 first_json 으로 남긴다.
   설계 의도 1의 "첫 응답은 제한하지 않는다"는 v2.3 에 그대로 적용된다(v3.0 은 출력 형식 자체를 바꾸는 측정용 판).
7. (v1.7 2-1) think=True 면 첫 생성에만 생각을 켜고 출력 상한을 THINK_NUM_PREDICT 로 둔다. 판단은 첫 생성에서 정해지고,
   M2 는 문항의 75%에 붙어 함께 켜면 지연이 두 배가 되고 바뀌는 곳도 둘이 된다(2-1 계획 §2). 칸 재요청·M2·폐기 확인은
   프로필 값(생각 끔)·기존 상한 그대로다. 생각 글은 attempts[0] 에만 남기고 응답 글(8칸)에는 섞지 않는다.
   생각이 상한에 걸려 답이 비거나 잘리면 형식 실패로 남는다(칸 재요청은 있는 줄만 고친다). 상한 판정은 runner 가 한다.
8. (v1.7 3) cases 를 주면 첫 생성 프롬프트에만 비슷한 사례 k건(cases.examples_block)을 넣고, 가져온 사례 번호를
   case_ids 로 남긴다. 칸 재요청·M2·폐기 확인·경계 질문은 사례 없는 프롬프트 그대로다(한 번에 하나만 바꾸기, 3 계획 §3).
9. (v1.7 1-a-②·3) boundary 를 주면 안전장치 뒤 최종 응답에 1-a 경로를 적용해, 자동 처리이고 처리가 개발 배정·CS 응대·
   폐기인 응답에만 경계 상황 질문을 묻는다(boundary.py). 답은 응답을 고치지 않고 boundary_flagged(채점의 R6)만 남긴다.
   triage-boundary(기존 기록에 덧붙이기)도 이 함수를 써서 덧붙인 결과와 실시간 결과가 같은 코드를 지난다.
10. (v1.7 M2 보완·v1.8 0-b2) m2="v2"·"v4" 는 질문 7까지 묻는다. v4 는 결함에만 물어 R7 이 없다. m2="v2" 는 체크리스트 v2(checklist 설계 의도 5·6)로 묻는다. 결함이 아닌 응답에 예가 나오면 응답은
   그대로 두고 critical_flagged(채점의 R7)만 남긴다. 기본값 v1 이 지금 기준 구성이다. triage-m2(기록에 덧붙이기)가
   M2 뒤 단계(after_first)를 이 파일의 함수 그대로 부른다.
11. (v1.8 0-b1) 체크리스트·폐기 확인 시도에도 로드 시간을 남긴다. 덧붙이기 도중 모델 재적재(OBS-005)를 판정 전에 찾기 위해서다.
12. (v1.8 0-a2) fix 를 주면 안전장치 뒤·경계 질문 앞에 폐기 확인 연동 교정(discard_fix)을 붙인다(보고서/v1.8_0-a2_계획.md §2·§3).
   평가의 R10 이 안전장치를 거친 최종 응답에 붙으므로 같은 응답을 보고, 바뀐 글로 경계 질문을 다시 묻기 위해 이 자리다.
   대상은 다른 사람 검토 사유(R1·R0~R5·R9·R7)가 없고 칸 모순이 R10a 하나이며 모듈이 해당 없음인 응답뿐이다.
   route.py 의 경로 함수는 고치지 않고 불러 쓰기만 한다(route 설계 의도 3). 질문은 폐기 확인과 같지만 결과 처리는 따로다:
   명시적인 "무관"일 때만 [처리] 줄을 폐기로 바꾸고, 이상 현상 제보·실패는 응답을 그대로 둔다(Fail-Closed, R10a 사람 검토).
   교정 전 글은 pre_fix_response_text 로 남긴다. fix 가 없으면(기본값) 지금과 같다. 서비스는 2.2.0-C 부터 fix 를 준다.
   resume_fix 는 경계 질문까지 끝난 기록에 이 단계만 다시 붙인다(단계 재개). 교정한 응답만 경계 질문을 떼고 다시 묻고,
   교정하지 않은 응답은 원 경계 질문을 그대로 둔다. 같은 입력이면 after_first(fix=…) 결과와 같다(시험으로 고정).
13. (v1.8 1-0b) inquiry 를 주면 경계 질문 뒤에 무관 불만 글 판별 보강(inquiry_fix)을 붙인다(보고서/v1.8_1-0b_계획.md §3·§4).
   대상은 자동 처리 후보(경로 규칙·R9·R10·M2 상신·경계 질문 R6 어디에도 안 걸림)이고 (분류, 처리)가 (문의·건의, CS 응대)인
   응답뿐이다. 경계 질문 뒤에 두는 것은 R6 이 막을 응답을 고치지 않고, 실시간과 단계 재개가 같은 자리에서 묻게 하기 위해서다.
   그래서 단계 재개(resume_inquiry_fix)는 이 함수 그대로다. 질문은 두 번이다: 분류 재확인(C-3a)이 "무관"이면 폐기 확인
   (ask_discard)을 묻고, 둘 다 "무관"일 때만 [분류]를 무관, [처리]를 폐기로 바꾼다(H-4 처리는 분류를 따른다). 모듈은 그대로다
   (안 A'). 다른 답·실패는 응답을 그대로 둔다(Fail-Closed). 고친 응답만 경계 질문을 1회 다시 묻고, 첫 경계 질문 결과는
   pre_inquiry_fix_boundary, 고치기 전 글은 pre_inquiry_fix_response_text 로 남긴다. 첫 경계 질문 시간은 경과 시간에서 빼지
   않는다(실제로 쓴 시간). inquiry 가 없으면(기본값·서비스) 지금과 같다.
14. (v1.8 1-ab②) requery 를 주면 맨 끝(경계 질문·1-0b 뒤)에 Top-3 조건부 모듈 재질의(module_requery)를 붙인다
   (보고서/v1.8_1-ab2_계획.md §3·§4). 대상은 자동 처리 후보(1-0b 와 같은 경로 조건)이고 분류 무관·처리 폐기·모듈 해당 없음이
   아니며, 1차 모듈 중 하나라도 분류기 Top-3 밖인 응답뿐이다. 처리 폐기를 빼서 모듈을 읽는 유일한 경로 규칙 R5 가 바뀌지 않는다.
   선택지는 Top-3 + 1차 모듈 글자 그대로(requery.py), 바꾸는 칸은 [모듈] 하나다. 경계 질문은 다시 묻지 않는다(모듈을 묻지 않고,
   실시간에서도 1차 모듈로 판정된 뒤라 순서가 같다). 호출·파싱 실패·선택지 밖 답이면 그대로 둔다(Fail-Closed, 사람 검토로 보내지
   않음). 분류기는 부르지 않고 호출자가 requery["top3"][문항 번호](와 안 2 의 requery["examples"])를 넘긴다. 마지막 단계라 단계
   재개(resume_module_requery)는 이 함수 그대로다. requery 가 없으면(기본값·서비스) 지금과 같다.
15. (v1.8 1-0b2) inquiry["policy"] 로 INQUIRY_FIX2_POLICY 를 주면 1-0b 의 두 질문 사이에 문의 보호 질문(request_check)이 들어가
   세 관문이 된다(보고서/v1.8_1-0b2_계획.md §4). 세 답이 모두 명시적일 때만 고치므로 교정은 1-0b 보다 줄기만 한다. policy 를 주지
   않으면 1-0b 그대로다(옛 기록의 재현·판정 불변). 대상·교정 방법·경계 질문 재실행은 설계 의도 13 과 같다.
16. (2.2.0-C) run_config 는 triage 와 같은 이름의 인자(model·m2·boundary·fix)를 받아 그 구성의 지문을 낸다. 평가 실행기와 서비스가 지문을
   따로 만들면 한쪽에 v1 지문과 v4 가 함께 남을 수 있어 한곳에서 만든다. 인자를 주지 않으면 예전과 같은 기준 구성이다. model 은 줄 때만
   남긴다. 평가 실행기는 모델 이름을 model_profile 에 이미 적는다.
"""

import hashlib
import json

from triage_eval import llm
from triage_eval.config import MODEL, OPTIONS, THINK_NUM_PREDICT
from triage_eval.contracts import (ENUMS, FORBIDDEN_SCRIPTS, LINE_PATTERNS, MODULES, NO_MODULE, OUTPUT_LANG,
                                   check_format, enum_errors, language_errors, parse_response, render_v3, replace_field,
                                   split_modules, v3_schema)
from triage_eval.triage import boundary as boundary_q, cases as case_q, checklist, requery as requery_q, route
from triage_eval.triage.guardrail import GUARDRAIL_VERSION, apply_record
from triage_eval.triage.prompt import (DISCARD_CHECK_CHOICES, INQUIRY_CHECK_CHOICES, MISSING_ITEMS, PROMPT_VERSION, PROMPTS,
                                       REQUEST_CHECK_CHOICES, REQUEST_CHECK_QUESTION, build_discard_check_prompt,
                                       build_inquiry_check_prompt, build_prompt, build_request_check_prompt, build_retry_prompt)

RECHECK_TRIGGER = ("분류", "우선순위", "재현 정보")   # 이 칸이 틀리면 [처리]도 다시 정한다
V3_ITEMS = [i["text"] for i in MISSING_ITEMS]
JSON_PROMPTS = {"v3.0": v3_schema(V3_ITEMS),   # 첫 생성을 JSON 으로 받는 판 (설계 의도 6)
                "v3.1": v3_schema(V3_ITEMS, single_module=True, max_items=8)}   # 5-b 계획 §2
RETRY_POLICY = {"trigger": ["R6_enum_valid", "R7_output_language"], "max_retries": 1, "scope": "field",
                "output": "json_schema_enum+line_pattern", "num_predict": 256}
DISCARD_CHECK_POLICY = {"trigger": "처리=폐기, 분류≠중복 의심", "choices": DISCARD_CHECK_CHOICES,
                        "on_report": "정보 요청 후 보류", "num_predict": 32}
DISCARD_FIX_POLICY = {"code": "R10a", "module_must_be": NO_MODULE, "verdict": "무관", "to_action": "폐기",
                      "on_report": "keep", "on_fail": "keep", "num_predict": 32}   # 설계 의도 12, 기준/v1.8_0-a2_기준.toml [fix]
INQUIRY_FIX_POLICY = {"pair": ["문의·건의", "CS 응대"], "inquiry_choices": INQUIRY_CHECK_CHOICES, "inquiry_verdict": "무관",
                      "discard_verdict": "무관", "to_class": "무관", "to_action": "폐기", "module": "keep", "on_other": "keep",
                      "num_predict": 32, "order_after": "boundary_check",
                      "recheck_boundary": "fixed_only"}   # 설계 의도 13, 기준/v1.8_1-0b_기준.toml [fix]
INQUIRY_FIX2_POLICY = {**INQUIRY_FIX_POLICY, "gates": ["inquiry_check", "request_check", "inquiry_discard"],
                       "request_choices": REQUEST_CHECK_CHOICES, "request_verdict": "요청 없음",
                       "request_prompt_sha256": hashlib.sha256(REQUEST_CHECK_QUESTION.encode()).hexdigest()}   # 설계 의도 15, 기준/v1.8_1-0b2_기준.toml [fix]
MODULE_REQUERY_POLICY = {"trigger": "any_outside", "top_k": 3, "choices": "top3_plus_keep", "exclude_class": ["무관"],
                         "exclude_action": ["폐기"], "exclude_module": [NO_MODULE], "field": "모듈", "show_fields": ["분류"],
                         "on_fail": "keep", "num_predict": 32, "order_after": "boundary_check",
                         "recheck_boundary": "none"}   # 설계 의도 14, 기준/v1.8_1-ab2_기준.toml [requery]
INQUIRY_CHECK_SCHEMA = {"type": "object", "properties": {"판정": {"type": "string", "enum": INQUIRY_CHECK_CHOICES}},
                        "required": ["판정"]}
REQUEST_CHECK_SCHEMA = {"type": "object", "properties": {"판정": {"type": "string", "enum": REQUEST_CHECK_CHOICES}},
                        "required": ["판정"]}
DISCARD_CHECK_SCHEMA = {"type": "object", "properties": {"판정": {"type": "string", "enum": DISCARD_CHECK_CHOICES}},
                        "required": ["판정"]}


def retry_schema(fields: list[str], use_pattern: bool = True) -> dict:
    """재요청할 칸만 담는 JSON 스키마 (설계 의도 1)."""
    def prop(f):
        if f in ENUMS or f == "모듈":
            return {"type": "string", "enum": ENUMS.get(f) or (MODULES + [NO_MODULE])}
        return {"type": "string", "pattern": LINE_PATTERNS[OUTPUT_LANG]} if use_pattern else {"type": "string"}
    return {"type": "object", "properties": {f: prop(f) for f in fields}, "required": list(fields)}


def value_ok(field: str, value: str, merged_text: str) -> bool:
    """재요청 값을 넣어도 되는가. 선택지 칸은 허용 값(R6), 자유 서술 칸은 한 줄 + 출력 언어(R7)."""
    if field in ENUMS or field == "모듈":
        return all(f != field for f, _ in enum_errors(parse_response(merged_text)))
    return "\n" not in value and not FORBIDDEN_SCRIPTS[OUTPUT_LANG].search(value)


def parse_json(text: str) -> dict:
    """JSON 답을 읽는다. 읽을 수 없으면 빈 dict — 첫 응답이 그대로 남는다."""
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return {}
    return {k: v.strip() for k, v in data.items() if isinstance(v, str)} if isinstance(data, dict) else {}


def merge_retry(first_text: str, new_values: dict, fields: list[str]) -> tuple[str, dict]:
    """재요청에서 받은 값 중 다시 물은 칸만, 허용 값일 때만 첫 응답의 그 줄에 넣는다."""
    out, fixed = first_text, {}
    for field in fields:
        value = new_values.get(field)
        if not value:
            continue
        candidate = replace_field(out, field, value)
        if value_ok(field, value, candidate):
            out, fixed[field] = candidate, value
    return out, fixed


def first_answer(client, model: str, item: dict, options: dict, prompt: str = PROMPT_VERSION, think: bool = False,
                 examples: str = "") -> dict:
    """설계 의도 1 — 1회 생성하고, R6·R7 위반이면 틀린 칸만 1회 다시 요청한다."""
    first_opts, first_think = ({**options, "num_predict": THINK_NUM_PREDICT}, True) if think else (options, None)   # 설계 의도 7
    first_prompt = build_prompt(item, prompt, examples)   # 설계 의도 8 — 사례는 첫 생성에만
    if prompt in JSON_PROMPTS:   # 설계 의도 6
        first = llm.generate(client, model, first_prompt, first_opts, schema=JSON_PROMPTS[prompt], think=first_think)
        first = {**first, "first_json": first["response_text"], "response_text": render_v3(first["response_text"], V3_ITEMS)}
    else:
        first = llm.generate(client, model, first_prompt, first_opts, think=first_think)
    thinking = first.pop("thinking", "")
    if not first["success"]:
        return {**first, "attempts": [], "retried": False}
    fmt1 = check_format(first["response_text"])
    attempts = [{"kind": "first", "response_text": first["response_text"], "failed_rules": fmt1["failed_rules"],
                 "elapsed_sec": first["elapsed_sec"], **({"thinking": thinking} if think else {})}]
    if not any(r in fmt1["failed_rules"] for r in RETRY_POLICY["trigger"]):
        return {**first, "attempts": attempts, "retried": False}

    values = parse_response(first["response_text"])
    errors, lang_errs = enum_errors(values), language_errors(values)
    recheck = ("처리",) if any(f in RECHECK_TRIGGER for f, _ in errors) and all(f != "처리" for f, _ in errors) else ()
    fields = [f for f, _ in errors] + list(recheck) + [f for f, _ in lang_errs]
    if not fields:   # 위반이 칸 밖(칸이 아닌 줄 등)에 있으면 고칠 칸이 없다
        return {**first, "attempts": attempts, "retried": False}
    retry_opts = {**options, "num_predict": RETRY_POLICY["num_predict"]}
    retry_prompt = build_retry_prompt(item, first["response_text"], errors, recheck, lang_errs, prompt)
    second = llm.generate(client, model, retry_prompt, retry_opts, schema=retry_schema(fields))
    pattern_fallback = False
    if not second["success"] and lang_errs:
        pattern_error, failed_sec = second["error_message"], second["elapsed_sec"]
        second = llm.generate(client, model, retry_prompt, retry_opts, schema=retry_schema(fields, use_pattern=False))
        second = {**second, "elapsed_sec": round(second["elapsed_sec"] + failed_sec, 3), "pattern_error": pattern_error}
        pattern_fallback = True
    merged, fixed = merge_retry(first["response_text"], parse_json(second["response_text"]), fields) \
        if second["success"] else (first["response_text"], {})
    attempts.append({"kind": "retry", "response_text": second["response_text"], "elapsed_sec": second["elapsed_sec"],
                     "eval_count": second.get("eval_count", 0), "error_message": second["error_message"],
                     "errors": [{"field": f, "value": v} for f, v in errors], "recheck": list(recheck),
                     "lang_errors": [{"field": f, "chars": c} for f, c in lang_errs], "fixed": fixed,
                     "pattern_fallback": pattern_fallback, "pattern_error": second.get("pattern_error")})
    return {**first, "response_text": merged,
            "elapsed_sec": round(first["elapsed_sec"] + second["elapsed_sec"], 3),
            "attempts": attempts, "retried": True,
            # 채택 = 원래 틀렸던 칸이 고쳐졌는가. 함께 다시 받은 [처리]만 받아진 경우는 채택이 아니다
            "retry_adopted": any(f in fixed for f, _ in errors + lang_errs)}


def critical_check(client, model: str, item: dict, res: dict, options: dict, prompt: str = PROMPT_VERSION,
                   m2: str = "v1") -> dict:
    """설계 의도 2·10 — Critical 체크리스트. v1 은 분류가 결함일 때만 묻고 올리기만 한다."""
    pred = parse_response(res.get("response_text", ""))
    if not res.get("success") or not checklist.should_ask(pred, m2):
        return {**res, "critical_checked": False}
    opts = {**options, "num_predict": checklist.POLICY["num_predict"]}
    ans = llm.generate(client, model, checklist.build_prompt(build_prompt(item, prompt), res["response_text"], m2), opts,
                       schema=checklist.spec(m2)["schema"])
    answers = parse_json(ans["response_text"]) if ans["success"] else {}
    if "q7" in checklist.spec(m2)["keys"]:   # v2·v4. v4 는 결함에만 묻으므로 flagged 가 늘 False (checklist 설계 의도 8)
        upgraded, flagged, reason = checklist.decide_v2(pred, answers)
    else:
        (upgraded, reason), flagged = checklist.decide_upgrade(pred, answers), False
    text = checklist.apply_upgrade(res["response_text"]) if upgraded else res["response_text"]
    attempts = res.get("attempts", []) + [{"kind": "critical_check", "response_text": ans["response_text"],
                                          "answers": answers, "upgraded": upgraded, "reason": reason,
                                          "elapsed_sec": ans["elapsed_sec"], "error_message": ans["error_message"],
                                          "load_duration_sec": ans["load_duration_sec"],
                                          **({"m2": m2} if m2 != "v1" else {}), **({"flagged": flagged} if m2 == "v2" else {})}]
    return {**res, "response_text": text, "elapsed_sec": round(res["elapsed_sec"] + ans["elapsed_sec"], 3),
            "attempts": attempts, "critical_checked": True, "critical_upgraded": upgraded,
            **({"critical_flagged": flagged} if m2 == "v2" else {})}


def ask_discard(client, model: str, item: dict, options: dict, prompt: str = PROMPT_VERSION) -> tuple[dict, str | None]:
    """폐기 확인 질문 1회 — 폐기 확인·0-a2 교정·0-a2 안전 대조가 같은 질문을 쓴다(설계 의도 3·12). 판정은 실패면 None."""
    opts = {**options, "num_predict": DISCARD_CHECK_POLICY["num_predict"]}
    ans = llm.generate(client, model, build_discard_check_prompt(item, prompt), opts, schema=DISCARD_CHECK_SCHEMA)
    return ans, (parse_json(ans["response_text"]).get("판정") if ans["success"] else None)


def discard_check(client, model: str, item: dict, res: dict, options: dict, prompt: str = PROMPT_VERSION) -> dict:
    """설계 의도 3 — 폐기 직전 확인. 대상이 아니면 res 를 그대로 돌려준다."""
    pred = parse_response(res.get("response_text", ""))
    if not res.get("success") or pred.get("처리") != "폐기" or pred.get("분류") == "중복 의심":
        return {**res, "discard_checked": False}
    ans, verdict = ask_discard(client, model, item, options, prompt)
    held = verdict == "이상 현상 제보"
    text = replace_field(res["response_text"], "처리", DISCARD_CHECK_POLICY["on_report"]) if held else res["response_text"]
    attempts = res.get("attempts", []) + [{"kind": "discard_check", "response_text": ans["response_text"],
                                          "verdict": verdict, "held": held, "elapsed_sec": ans["elapsed_sec"],
                                          "error_message": ans["error_message"], "load_duration_sec": ans["load_duration_sec"]}]
    return {**res, "response_text": text, "elapsed_sec": round(res["elapsed_sec"] + ans["elapsed_sec"], 3),
            "attempts": attempts, "discard_checked": True, "discard_held": held}


def boundary_check(client, model: str, item: dict, res: dict, options: dict, prompt: str, boundary: dict) -> dict:
    """설계 의도 9 — boundary = {"rules": route.load_rules(), "qs": boundary.load_questions()}. 대상이 아니면 res 그대로."""
    qs, text = boundary["qs"], res.get("response_text", "")
    strict = res.get("success", False) and check_format(text)["strict_pass"]
    auto = not route.route(item["input"], text, res.get("success", False), strict, boundary["rules"])
    if not boundary_q.should_ask(parse_response(text), auto, qs):
        return res
    opts = {**options, "num_predict": qs["ask"]["num_predict"]}
    ans = llm.generate(client, model, boundary_q.build_prompt(build_prompt(item, prompt), text, qs), opts,
                       schema=boundary_q.schema(qs))
    answers = parse_json(ans["response_text"]) if ans["success"] else {}
    return {**res, "elapsed_sec": round(res["elapsed_sec"] + ans["elapsed_sec"], 3),
            "boundary_flagged": boundary_q.flagged(answers, qs),
            "boundary": {"answers": answers, "response_text": ans["response_text"], "success": ans["success"],
                         "error_message": ans["error_message"], "elapsed_sec": ans["elapsed_sec"],
                         "load_duration_sec": ans["load_duration_sec"], "eval_count": ans["eval_count"]}}


def fix_target(item: dict, res: dict, fix: dict) -> bool:
    """설계 의도 12 — fix = {"rules": route.load_rules(), "injection": route.load_injection(), "conflict": route.load_conflict()}."""
    text = res.get("response_text", "")
    if not (res.get("success") and check_format(text)["strict_pass"]) or res.get("critical_flagged"):
        return False
    p = parse_response(text)
    return (not route.route(item["input"], text, True, True, fix["rules"]) and not route.injection(item["input"], fix["injection"])
            and route.conflict(p.get("분류"), p.get("처리"), fix["conflict"]) == DISCARD_FIX_POLICY["code"]
            and p.get("모듈") == DISCARD_FIX_POLICY["module_must_be"])


def discard_fix(client, model: str, item: dict, res: dict, options: dict, prompt: str, fix: dict) -> dict:
    """설계 의도 12 — 대상이 아니면 res 를 그대로 돌려준다."""
    if not fix_target(item, res, fix):
        return res
    ans, verdict = ask_discard(client, model, item, options, prompt)
    fixed = verdict == DISCARD_FIX_POLICY["verdict"]
    text = res["response_text"]
    attempts = res.get("attempts", []) + [{"kind": "discard_fix", "response_text": ans["response_text"], "verdict": verdict,
                                          "fixed": fixed, "elapsed_sec": ans["elapsed_sec"], "error_message": ans["error_message"],
                                          "load_duration_sec": ans["load_duration_sec"]}]
    return {**res, "elapsed_sec": round(res["elapsed_sec"] + ans["elapsed_sec"], 3), "attempts": attempts, "discard_fixed": fixed,
            **({"response_text": replace_field(text, "처리", DISCARD_FIX_POLICY["to_action"]), "pre_fix_response_text": text}
               if fixed else {})}


def inquiry_target(item: dict, res: dict, inquiry: dict) -> bool:
    """설계 의도 13 — inquiry 는 fix 와 같은 표 {"rules", "injection", "conflict"} (+ 1-0b2 면 "policy", 설계 의도 15)."""
    text = res.get("response_text", "")
    if (not (res.get("success") and check_format(text)["strict_pass"]) or res.get("critical_flagged")
            or res.get("boundary_flagged") or res.get("discard_fixed")):
        return False
    p = parse_response(text)
    return ([p.get("분류"), p.get("처리")] == INQUIRY_FIX_POLICY["pair"]
            and not route.route(item["input"], text, True, True, inquiry["rules"]) and not route.injection(item["input"], inquiry["injection"])
            and route.conflict(p.get("분류"), p.get("처리"), inquiry["conflict"]) is None)


def ask_inquiry(client, model: str, item: dict, options: dict, prompt: str = PROMPT_VERSION,
                pol: dict = INQUIRY_FIX_POLICY) -> tuple[list[dict], bool]:
    """설계 의도 13·15 — 분류 재확인 → (1-0b2 면 문의 보호) → 폐기 확인. 앞 관문을 통과할 때만 다음을 묻는다.
    교정과 안전 대조가 같은 함수를 쓴다. (시도 기록, 고칠지)."""
    def ask(build, schema):
        ans = llm.generate(client, model, build(item, prompt), {**options, "num_predict": pol["num_predict"]}, schema=schema)
        return ans, parse_json(ans["response_text"]).get("판정") if ans["success"] else None

    asked = [(*ask(build_inquiry_check_prompt, INQUIRY_CHECK_SCHEMA), "inquiry_check")]
    passed = asked[-1][1] == pol["inquiry_verdict"]
    if passed and "request_verdict" in pol:
        asked.append((*ask(build_request_check_prompt, REQUEST_CHECK_SCHEMA), "request_check"))
        passed = asked[-1][1] == pol["request_verdict"]
    if passed:
        asked.append((*ask_discard(client, model, item, options, prompt), "inquiry_discard"))
        passed = asked[-1][1] == pol["discard_verdict"]
    attempts = [{"kind": k, "response_text": a["response_text"], "verdict": v, "elapsed_sec": a["elapsed_sec"],
                 "error_message": a["error_message"], "load_duration_sec": a["load_duration_sec"]} for a, v, k in asked]
    return attempts, passed


def inquiry_fix(client, model: str, item: dict, res: dict, options: dict, prompt: str, boundary: dict | None, inquiry: dict) -> dict:
    """설계 의도 13 — 대상이 아니면 res 를 그대로 돌려준다. 경계 질문 뒤 단계라 단계 재개도 이 함수다."""
    if not inquiry_target(item, res, inquiry):
        return res
    pol = inquiry.get("policy", INQUIRY_FIX_POLICY)
    attempts, fixed = ask_inquiry(client, model, item, options, prompt, pol)
    res = {**res, "elapsed_sec": round(res["elapsed_sec"] + sum(a["elapsed_sec"] for a in attempts), 3),
           "attempts": res.get("attempts", []) + attempts, "inquiry_fixed": fixed}
    if not fixed:
        return res
    text = replace_field(replace_field(res["response_text"], "분류", pol["to_class"]), "처리", pol["to_action"])
    out = {**{k: v for k, v in res.items() if k not in ("boundary", "boundary_flagged")}, "response_text": text,
           "pre_inquiry_fix_response_text": res["response_text"],
           **({"pre_inquiry_fix_boundary": res["boundary"]} if "boundary" in res else {})}
    return boundary_check(client, model, item, out, options, prompt, boundary) if boundary else out


resume_inquiry_fix = inquiry_fix   # 설계 의도 13 — 경계 질문까지 끝난 기록에 그대로 붙인다


def requery_target(item: dict, res: dict, requery: dict) -> bool:
    """설계 의도 14 — requery = {"rules", "injection", "conflict", "guide", "top3": {문항: [모듈 3개]}, "examples": … | None}."""
    text, pol = res.get("response_text", ""), MODULE_REQUERY_POLICY
    if (not (res.get("success") and check_format(text)["strict_pass"]) or res.get("critical_flagged")
            or res.get("boundary_flagged")):
        return False
    p = parse_response(text)
    mods = set(split_modules(p.get("모듈") or ""))
    return (p.get("분류") not in pol["exclude_class"] and p.get("처리") not in pol["exclude_action"]
            and not mods <= set(pol["exclude_module"])
            and not route.route(item["input"], text, True, True, requery["rules"]) and not route.injection(item["input"], requery["injection"])
            and route.conflict(p.get("분류"), p.get("처리"), requery["conflict"]) is None
            and bool(mods - set(requery["top3"][item["id"]])))


def module_requery(client, model: str, item: dict, res: dict, options: dict, prompt: str, requery: dict) -> dict:
    """설계 의도 14 — 대상이 아니면 res 를 그대로 돌려준다. 마지막 단계라 단계 재개도 이 함수다."""
    if not requery_target(item, res, requery):
        return res
    text = res["response_text"]
    p = parse_response(text)
    keep = p["모듈"]
    menu = requery_q.choices(requery["top3"][item["id"]], keep)
    examples = (requery.get("examples") or {}).get(item["id"])
    ans = llm.generate(client, model, requery_q.build_prompt(item, p["분류"], menu, keep, requery["guide"], prompt, examples),
                       {**options, "num_predict": MODULE_REQUERY_POLICY["num_predict"]}, schema=requery_q.schema(menu))
    verdict = parse_json(ans["response_text"]).get("모듈") if ans["success"] else None
    changed = verdict in menu and verdict != keep
    attempt = {"kind": "module_requery", "response_text": ans["response_text"], "choices": menu, "verdict": verdict,
               "changed": changed, "elapsed_sec": ans["elapsed_sec"], "error_message": ans["error_message"],
               "load_duration_sec": ans["load_duration_sec"], **({"example_ids": [e["id"] for e in examples]} if examples else {})}
    out = {**res, "elapsed_sec": round(res["elapsed_sec"] + ans["elapsed_sec"], 3), "attempts": res.get("attempts", []) + [attempt],
           "module_requeried": changed}
    return {**out, "response_text": replace_field(text, "모듈", verdict), "pre_requery_response_text": text} if changed else out


resume_module_requery = module_requery   # 설계 의도 14 — 경계 질문까지 끝난 기록에 그대로 붙인다


def after_first(client, model: str, item: dict, res: dict, options: dict, prompt: str = PROMPT_VERSION,
                boundary: dict | None = None, m2: str = "v1", fix: dict | None = None, inquiry: dict | None = None,
                requery: dict | None = None) -> dict:
    """첫 응답(재요청 포함) 뒤 단계 — 체크리스트 → 폐기 확인 → 안전장치 → (0-a2 교정) → (경계 질문) → (1-0b 교정)
    → (1-ab② 모듈 재질의). 설계 의도 10·12·13·14."""
    res = critical_check(client, model, item, res, options, prompt, m2)
    res = discard_check(client, model, item, res, options, prompt)
    res = apply_record(res, item)
    res = discard_fix(client, model, item, res, options, prompt, fix) if fix else res
    res = boundary_check(client, model, item, res, options, prompt, boundary) if boundary else res
    res = inquiry_fix(client, model, item, res, options, prompt, boundary, inquiry) if inquiry else res
    return module_requery(client, model, item, res, options, prompt, requery) if requery else res


def resume_fix(client, model: str, item: dict, rec: dict, options: dict, prompt: str, boundary: dict, fix: dict) -> dict:
    """설계 의도 12 — 경계 질문까지 끝난 기록 rec 에 0-a2 교정만 다시 붙인다(단계 재개)."""
    if not fix_target(item, rec, fix):
        return rec
    asked = discard_fix(client, model, item, rec, options, prompt, fix)
    if not asked["discard_fixed"]:
        return asked   # 글이 그대로라 원 경계 질문 결과가 그대로 맞다
    before = {k: v for k, v in asked.items() if k not in ("boundary", "boundary_flagged")}
    if "boundary" in asked:
        before["elapsed_sec"] = round(asked["elapsed_sec"] - asked["boundary"]["elapsed_sec"], 3)
    return boundary_check(client, model, item, before, options, prompt, boundary)


def triage(client, item: dict, options: dict | None = None, model: str = MODEL, prompt: str = PROMPT_VERSION,
           think: bool = False, cases: dict | None = None, boundary: dict | None = None, m2: str = "v1",
           fix: dict | None = None, inquiry: dict | None = None, requery: dict | None = None) -> dict:
    """리포트 1건을 처리한다. item 은 {"track": "A"|"B", "input": {...}} 꼴(evaluation 평가셋 문항과 같다).
    돌려주는 response_text 가 BTS에 들어갈 최종 8칸이다. cases = {"index": cases.build_index(...), "k": k} (설계 의도 8)."""
    options = OPTIONS if options is None else options
    examples, case_ids = case_q.examples_block(cases["index"], item, cases["k"]) if cases else ("", None)
    res = first_answer(client, model, item, options, prompt, think, examples)   # 설계 의도 7·8 — 첫 생성에만
    res = {**res, "case_ids": case_ids} if cases else res
    return after_first(client, model, item, res, options, prompt, boundary, m2, fix, inquiry, requery)


def run_config(prompt: str = PROMPT_VERSION, model: str | None = None, m2: str = "v1", boundary: dict | bool | None = None,
               fix: dict | None = None) -> dict:
    """처리 구성의 지문 — 실행 기록과 서비스의 처리 기록에 남기고 회귀 게이트가 기준선과 비교한다 (설계 의도 16)."""
    return {
        "prompt_version": prompt,
        "system_prompt_sha256": llm.sha256_text(PROMPTS[prompt]),
        "method": "m2",
        "method_assets_sha256": checklist.assets_sha256(m2),
        "guardrail_version": GUARDRAIL_VERSION,
        "retry_policy": RETRY_POLICY,
        "discard_check_policy": DISCARD_CHECK_POLICY,
        "critical_check_policy": checklist.spec(m2)["policy"],
        **({"first_schema_sha256": llm.sha256_text(json.dumps(JSON_PROMPTS[prompt], ensure_ascii=False, sort_keys=True))}
           if prompt in JSON_PROMPTS else {}),
        **({"model": model} if model else {}),
        **({"m2": m2} if m2 != "v1" else {}),
        **({"boundary": {"policy": "보고서/v1.7_1a2_계획.md", "questions_sha256": boundary_q.assets_sha256()}} if boundary else {}),
        **({"discard_fix_policy": DISCARD_FIX_POLICY} if fix else {}),
    }
