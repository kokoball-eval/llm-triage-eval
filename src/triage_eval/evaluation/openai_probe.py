"""OpenAI API 더미 프로브 — 평가셋을 보내기 전에 비교 모델의 호출 조건과 비용을 더미 글 1건으로 확인한다.

    uv run triage-openai-probe        # OPENAI_API_KEY 환경 변수가 있어야 한다

[설계 의도]
1. (v2.3.0 A-1) 평가셋은 한 글자도 보내지 않는다. 보낼 글은 이 파일의 DUMMY_PROMPTS 뿐이고, 클라이언트가 글자까지 같은지 확인한다
   (llm 설계 의도 12). 앞 응답을 다음 질문에 붙이면 글이 매번 달라지므로, 확인 질문에는 미리 적은 판정(DUMMY_ANSWER)을 쓴다.
2. 성공 3회 안에서 7항목을 모두 봐야 해서 호출은 셋이다. ① 8칸 첫 생성, ② M2 v4 확인 질문(실제 형식 그대로), ③ 경계 질문 형식에
   재요청 형식의 한글·공백 칸(재현 정보)과 한 줄 글 칸(요약, pattern)을 더한 것. ③은 두 형식의 칸을 고치지 않고 합치기만 했다.
3. 매개변수를 거부하는 400 이면 그 매개변수만 바꿔 같은 글을 다시 보낸다(출력 상한 이름, seed, temperature, pattern). 바꾼 내용은 결과에
   남긴다. 추론 끄기(reasoning_effort)를 거부하면 바꾸지 않고 멈춘다. 추론을 켜면 비교 조건과 출력 상한이 달라진다.
4. 본 실행 예상 비용은 높게 잡는다. 호출 수는 계획의 약 860회이고, 호출마다 프로브에서 가장 비쌌던 값에 입력 전부가 캐시에 새로
   쓰였을 때의 단가를 쓴다. 이 값이 STOP_USD 를 넘으면 종료 코드 1 로 알린다.
5. 도중에 멈춰도 그때까지의 결과를 저장한다. 성공 횟수가 정해져 있어 같은 것을 다시 확인하려고 호출을 더 쓸 수 없다.
   확인하지 못한 것(추론 토큰 수가 오지 않음, 날짜가 붙은 모델 ID 가 오지 않음)은 통과로 보이지 않게 문제로 알린다.
"""

import json
import sys
from datetime import datetime

from triage_eval import llm
from triage_eval.config import MODEL_PROFILES, OPENAI_DIR, OPENAI_URL, OPENAI_WARN_USD, OPTIONS, rel
from triage_eval.triage import boundary, checklist
from triage_eval.triage.pipeline import parse_json, retry_schema
from triage_eval.triage.prompt import build_prompt

MODEL = "gpt-6-luna"
RUN_CALLS = 860              # 400응답의 예상 호출 수 — 보고서/v2.3.0/v2.3.0_계획.md §3.3 (응답당 평균 2.15회)
STOP_USD = OPENAI_WARN_USD   # 예상 비용이 이보다 크면 본 실행을 시작하지 않는다
DUMMY_ITEM = {"track": "A", "input": {
    "board": "연습용 게시판", "posted_at": "2026-01-01 12:00", "title": "[더미] 연습용 버튼을 누르면 화면이 멈춥니다",
    "body": "연결 확인용으로 지어낸 글입니다. 연습용 화면에서 파란 버튼을 두 번 누르면 화면이 멈춥니다. 기기는 연습용 태블릿이고 세 번 해서 세 번 모두 멈췄습니다.",
    "context": {"update_note": "연습용 공지: 변경 없음", "known_issues": ["[UI·텍스트] 연습용 화면 제목 오타"]}}}
DUMMY_ANSWER = "\n".join(["[요약]: 연습용 버튼을 두 번 누르면 화면이 멈춤", "[분류]: 결함", "[모듈]: UI·텍스트", "[우선순위]: Major", "[재현 정보]: 충분",
                          "[발생 빈도]: 항상", "[처리]: 개발 배정", "[누락 정보 및 권장 조치]: 없음"])
QS = boundary.load_questions()
BASE = build_prompt(DUMMY_ITEM, "v2.3")


def mixed_schema(use_pattern: bool = True) -> dict:
    """설계 의도 2 — ③의 형식."""
    a, b = boundary.schema(QS), retry_schema(["재현 정보", "요약"], use_pattern)
    return {"type": "object", "properties": {**a["properties"], **b["properties"]}, "required": a["required"] + b["required"]}


CALLS = [   # (이름, 글, 출력 상한, 형식)
    ("첫 생성", BASE, OPTIONS["num_predict"], None),
    ("M2 v4", checklist.build_prompt(BASE, DUMMY_ANSWER, "v4"), checklist.POLICY["num_predict"], checklist.spec("v4")["schema"]),
    ("경계 질문 + 한글·공백 칸", boundary.build_prompt(BASE, DUMMY_ANSWER, QS) + "\n재현 정보(충분 또는 부족)와 요약(한 줄)도 같은 JSON 에 넣으세요.",
     256, mixed_schema()),
]
DUMMY_PROMPTS = frozenset(prompt for _, prompt, _, _ in CALLS)


def adapt(profile: dict, e: llm.RemoteError, schema: dict | None) -> tuple[dict, dict | None, str] | None:
    """설계 의도 3 — (바꾼 프로필, 바꾼 형식, 바꾼 내용). 바꿀 것이 없으면 None."""
    if e.status != 400:
        return None
    if e.param in ("max_completion_tokens", "max_tokens") and profile["token_limit_param"] == "max_completion_tokens":
        return {**profile, "token_limit_param": "max_tokens"}, schema, "출력 상한 이름을 max_tokens 로 바꿈"
    for name in ("seed", "temperature"):
        if e.param == name and profile[f"send_{name}"]:
            return {**profile, f"send_{name}": False}, schema, f"{name} 를 보내지 않음"
    if schema == mixed_schema() and (e.param or "").startswith("response_format"):
        return profile, mixed_schema(use_pattern=False), "pattern 을 뺌"
    return None


def probe(client, out: dict) -> None:
    """세 호출을 보내고 결과를 out 에 바로 적는다(설계 의도 5). 바꿀 수 없는 오류는 그대로 올린다."""
    for name, prompt, cap, schema in CALLS:
        while True:
            before = client.cost_usd
            try:
                r = client.generate(MODEL, prompt, {**OPTIONS, "num_predict": cap, "seed": 1}, think=False, format=schema)
                break
            except llm.RemoteError as e:
                changed = adapt(client.profile, e, schema)
                if changed is None:
                    raise
                client.profile, schema, what = changed
                out["changes"].append({"call": name, "what": what, "error": str(e)})
        keys_ok = None if schema is None else set(parse_json(r["response"])) == set(schema["required"])
        out["calls"].append({"name": name, "prompt_tokens": r["prompt_eval_count"], "completion_tokens": r["eval_count"], "cap": cap,
                             "cost_usd": round(client.cost_usd - before, 6), "keys_ok": keys_ok, "response": r["response"]})


def summary(client, out: dict) -> dict:
    """7항목 (작업 순서는 v2.3.0 계획 §3.2)."""
    p, price, calls = client.profile, client.profile["pricing_per_1m"], out["calls"]
    counted = [c for c in calls if c["prompt_tokens"] is not None]
    per_call = max((c["prompt_tokens"] * price["cache_write"] + c["completion_tokens"] * price["output"] for c in counted), default=None)
    return {
        "1_접속": f"{OPENAI_URL}/chat/completions 성공 {client.successes}회 / 시도 {client.attempts}회",
        "2_응답 모델(스냅샷)": sorted(client.returned_models),
        "3_reasoning_effort": {"보낸 값": p["reasoning_effort"], "추론 토큰": None if client.reasoning_missing else client.reasoning_tokens},
        "4_temperature": OPTIONS["temperature"] if p["send_temperature"] else "거부됨",
        "5_출력 상한 이름": p["token_limit_param"],
        "6_seed": "받아들임(같은 응답을 보장하지는 않음)" if p["send_seed"] else "거부됨",
        "7_구조화 출력": {c["name"]: c["keys_ok"] for c in calls if c["keys_ok"] is not None},
        "400응답 예상 비용(높게 잡은 값, $)": None if per_call is None or len(counted) < len(calls) else round(per_call * RUN_CALLS / 1e6, 4),
        "바꾼 것": out["changes"], "이번 실행 비용($)": round(client.cost_usd, 6), "장부 누적($)": round(client.ledger.total(), 6),
    }


def problems(items: dict) -> list[str]:
    cost = items["400응답 예상 비용(높게 잡은 값, $)"]
    models, reasoning = items["2_응답 모델(스냅샷)"], items["3_reasoning_effort"]["추론 토큰"]
    return ([] if len(models) == 1 and models[0] != MODEL else [f"날짜가 붙은 모델 ID 하나를 확인하지 못했습니다: {models}"]) \
        + ([] if reasoning == 0 else ["추론 토큰 수가 오지 않아 추론이 꺼졌는지 확인하지 못했습니다" if reasoning is None else f"추론 토큰이 {reasoning}개입니다"]) \
        + [f"구조화 출력의 칸이 요청과 다릅니다: {k}" for k, ok in items["7_구조화 출력"].items() if not ok] \
        + (["사용량이 오지 않아 예상 비용을 계산할 수 없습니다"] if cost is None else
           [f"400응답 예상 비용 ${cost} 가 ${STOP_USD:.2f} 를 넘습니다 — 본 실행을 시작하지 않습니다"] if cost > STOP_USD else [])


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    out, error = {"calls": [], "changes": []}, None
    try:
        client = llm.OpenAIClient(MODEL, allow_dummy=True)
    except llm.FatalClientError as e:
        print(f"프로브를 시작하지 못했습니다: {e}")
        return 1
    try:
        probe(client, out)
    except (llm.FatalClientError, llm.RemoteError) as e:
        error = str(e)
    items = summary(client, out)
    OPENAI_DIR.mkdir(parents=True, exist_ok=True)
    path = OPENAI_DIR / f"프로브_{datetime.now():%Y%m%d_%H%M%S}.json"
    path.write_text(json.dumps({"model": MODEL, "profile": MODEL_PROFILES[MODEL], "error": error, "items": items, **out, "record": client.record()},
                               ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(items, ensure_ascii=False, indent=2))
    found = ([f"도중에 멈췄습니다({len(out['calls'])}/{len(CALLS)} 호출 완료): {error}"] if error else []) + problems(items)
    print("\n".join(f"  ⚠️  {x}" for x in found) or "  ✅ 확인할 문제 없음")
    print(f"→ {rel(path)}")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
