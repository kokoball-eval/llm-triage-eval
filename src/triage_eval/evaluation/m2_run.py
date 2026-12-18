"""Critical 체크리스트 덧붙이기(v1.7 M2 보완) — 기존 실행 기록의 M2 직전 응답에서 M2 → 폐기 확인 → 안전장치 → 경계 질문을
다시 부르고 새 기록을 쓴다. 첫 생성은 다시 돌리지 않는다.

사용법:
    uv run triage-m2 --log <실행 기록.json> --m2 v2 --strict-env      # 기록 하나(seed 하나)씩. 대조는 --m2 v1
    uv run triage-m2 --log <기록> --m2 v3 --questions 기준/v1.8_0-b1_경계질문.toml --strict-env   # (v1.8 0-b1) 후보

출력: <out-dir>/m2<판>_<원 기록 이름>.json (원 기록은 고치지 않음). 채점은 triage-eval --route --ticket (R7 포함).

[설계 의도]
1. 바뀌는 것이 M2 하나라는 것을 기록 단위로 보장한다(보고서/v1.7_M2_계획.md §3.1). M2 직전 응답은 기록의 첫 응답에 재요청이
   받아들인 칸(fixed)을 같은 순서로 넣어 복원한다. 파이프라인의 merge_retry 가 한 일과 같다. 원 기록의 M2·폐기 확인 결과를 이
   복원 응답에 다시 적용하면 raw_response_text 와 같아야 한다(시험으로 확인).
2. M2 뒤 단계는 실시간 파이프라인과 같은 함수(pipeline.after_first)다. v1·v2 를 같은 경로로 덧붙여 대조군으로 쓴다.
3. 원 기록과 같은 조건인지 먼저 확인한다: 평가셋 지문, 프롬프트 판, 모델. 모델은 원 기록에 digest 가 있으면 digest 로,
   로컬 이름이라 비어 있으면 Ollama 에 같은 이름(`:latest` 포함)이 있는지로 본다(계획 §3.1). 생성 옵션은 원 기록의 것에
   그 회차의 seed 를 쓴다.
4. 지연은 복원한 첫 응답·재요청 시간에 새로 부른 단계의 시간을 더한 값이다(pipeline 설계 의도 4).
5. 측정 환경 점검·모델 내림·워밍업은 triage-boundary 와 같다.
6. (v1.8 0-b1) --questions 로 경계 질문 파일을 고른다(기본은 지금 기준 구성의 v1.7 파일). 대조(v1 + 옛 pb2)와 후보(v3 + 새 pb2),
   기여 분리(계획 §3.5)를 같은 명령으로 만든다. 기록의 질문 파일 지문과 경로는 실제로 읽은 파일의 것이다. 출력 이름에 질문 파일
   이름을 붙여 같은 원 기록에서 만든 두 구성이 서로 덮어쓰지 않게 한다.
7. (v1.8 0-b2) 덧붙인 시점의 모델 digest 를 m2_overlay.model_digest 에 남긴다. 로컬 이름 모델(gemma4-12b-unsloth-base 등)은
   원 기록의 digest 칸이 비어 있어(설계 의도 3) 판정이 기준 파일의 digest 와 대조할 값이 따로 필요하다. 원 run_config 는 고치지 않는다.
"""

import argparse
import json
import sys
from pathlib import Path

from triage_eval import llm
from triage_eval.config import RUNS_DIR, V16_DEV, V17_1A2_QUESTIONS, rel
from triage_eval.contracts import replace_field
from triage_eval.evaluation.environment import snapshot
from triage_eval.evaluation.gate import dataset_sha256
from triage_eval.triage import boundary, checklist, route
from triage_eval.triage.pipeline import after_first
from triage_eval.triage.prompt import PROMPTS

PLAN = "보고서/v1.7_M2_계획.md"
PLAN_V3 = "보고서/v1.8_0-b_계획.md"   # v3(0-b1)·v4(0-b2)
# M2 뒤 단계가 남긴 칸 — 다시 부르기 전에 지운다
AFTER_KEYS = ("critical_checked", "critical_upgraded", "critical_flagged", "discard_checked", "discard_held",
              "raw_response_text", "guardrail", "boundary", "boundary_flagged", "elapsed_sec_before_boundary")


def before_m2(rec: dict) -> dict:
    """설계 의도 1·4 — M2 직전 상태의 기록(첫 응답·재요청까지)."""
    base = {k: v for k, v in rec.items() if k not in AFTER_KEYS}
    if not rec.get("success"):
        return base
    kept = [a for a in rec["attempts"] if a["kind"] in ("first", "retry")]
    text = kept[0]["response_text"]
    for field, value in next((a["fixed"] for a in kept if a["kind"] == "retry"), {}).items():
        text = replace_field(text, field, value)
    return {**base, "response_text": text, "attempts": kept,
            "elapsed_sec": round(sum(a["elapsed_sec"] for a in kept), 3)}


def check_model(client, model: str, recorded: str | None) -> None:
    """설계 의도 3."""
    if recorded:
        if llm.model_digests(client, [model])[model] != recorded:
            raise SystemExit(f"{model} digest 가 원 기록과 다릅니다 (설계 의도 3)")
        return
    names = {m.get("model") or m.get("name", "") for m in client.list().get("models", [])}
    if model not in names and f"{model}:latest" not in names:
        raise SystemExit(f"{model} 이 Ollama 에 없습니다 (설계 의도 3)")


def local_digest(client, model: str) -> str | None:
    """설계 의도 7 — ollama list 는 태그 없는 로컬 이름을 '<이름>:latest' 로 돌려준다."""
    d = llm.model_digests(client, [model, f"{model}:latest"])
    return d[model] or d[f"{model}:latest"]


def overlay(client, log: dict, dataset: dict, environment: dict, source: str, m2: str,
            questions: Path = V17_1A2_QUESTIONS) -> dict:
    """설계 의도 1~6 — M2 를 다시 부른 새 기록(dict)."""
    rc = log["metadata"]["run_config"]
    model, prompt = log["metadata"]["models"][0], rc["prompt_version"]
    if dataset_sha256(dataset) != rc["dataset_sha256"]:
        raise SystemExit("평가셋 지문이 원 기록과 다릅니다 (설계 의도 3)")
    if prompt not in PROMPTS:
        raise SystemExit(f"프롬프트 판 {prompt} 을 모릅니다 (설계 의도 3)")
    check_model(client, model, rc["model_digests"].get(model))
    items = {i["id"]: i for i in dataset["items"]}
    bq = {"rules": route.load_rules(), "qs": boundary.load_questions(questions)}
    llm.unload(client, model)
    warmup = llm.generate(client, model, PROMPTS[prompt] + "\n[리포트]\n워밍업 입력",
                          {**rc["options"], "seed": log["results"][0]["seed"]})
    print(f"[{model}] digest {local_digest(client, model)} · M2 {m2} · 워밍업 {warmup['elapsed_sec']}s "
          f"(로드 {warmup['load_duration_sec']}s)")   # 설계 의도 7 — 실행 시작에 기준 파일 값과 눈으로 맞춰 본다
    results = []
    for n, r in enumerate(log["results"], start=1):
        out = after_first(client, model, items[r["item_id"]], before_m2(r), {**rc["options"], "seed": r["seed"]},
                          prompt, bq, m2)
        results.append(out)
        if n % 50 == 0:
            print(f"  {n}/{len(log['results'])}")
    llm.unload(client, model)
    rc = {k: v for k, v in rc.items() if k != "boundary_overlay"}   # 경계 질문은 새로 불렀다 — 옛 덧붙이기 정보는 지운다
    meta = {**log["metadata"], "run_config": {
        **rc, "method_assets_sha256": checklist.assets_sha256(m2), "critical_check_policy": checklist.spec(m2)["policy"],
        "m2_overlay": {"source_log": source, "plan": PLAN_V3 if m2 in ("v3", "v4") else PLAN,
                       "model": model, "model_digest": local_digest(client, model), "m2": m2, "environment": environment,
                       "warmup": warmup,
                       "boundary_questions": rel(Path(questions)), "boundary_questions_sha256": boundary.assets_sha256(questions)}}}
    return {**{k: v for k, v in log.items() if k not in ("metadata", "results")}, "metadata": meta, "results": results}


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="Critical 체크리스트 덧붙이기 (v1.7 M2 보완)")
    p.add_argument("--log", type=Path, required=True)
    p.add_argument("--m2", choices=sorted(checklist.VERSIONS), required=True)
    p.add_argument("--questions", type=Path, default=V17_1A2_QUESTIONS, help="경계 질문 파일 (설계 의도 6)")
    p.add_argument("--dataset", type=Path, default=V16_DEV)
    p.add_argument("--strict-env", action="store_true", help="측정 환경 경고가 있으면 실행하지 않음")
    p.add_argument("--out-dir", type=Path, default=RUNS_DIR)
    args = p.parse_args(argv)
    log = json.loads(args.log.read_text(encoding="utf-8"))
    dataset = json.loads(args.dataset.read_text(encoding="utf-8"))
    client = llm.client()
    environment = snapshot(client)
    for w in environment["warnings"]:
        print(f"  ⚠️  {w}")
    if environment["warnings"] and args.strict_env:
        print("--strict-env: 측정 환경 경고가 있어 실행하지 않습니다.")
        return 2
    out_log = overlay(client, log, dataset, environment, rel(args.log), args.m2, args.questions)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    tag = "" if Path(args.questions).resolve() == V17_1A2_QUESTIONS.resolve() else f"_{Path(args.questions).stem}"
    out = args.out_dir / f"m2{args.m2}{tag}_{args.log.name}"
    out.write_text(json.dumps(out_log, ensure_ascii=False, indent=2), encoding="utf-8")
    rs = out_log["results"]
    print(f"\n=== 완료: M2 {sum(bool(r.get('critical_checked')) for r in rs)}회 · 올림 "
          f"{sum(bool(r.get('critical_upgraded')) for r in rs)} · R7 {sum(bool(r.get('critical_flagged')) for r in rs)} · "
          f"경계 질문 {sum('boundary' in r for r in rs)} → {rel(out)}")
    print("채점: uv run triage-eval --log " + rel(out) + " --labels " + rel(args.dataset) + " --route --ticket")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
