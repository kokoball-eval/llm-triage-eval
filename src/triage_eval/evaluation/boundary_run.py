"""경계 유형 확인 질문 덧붙이기(v1.7 1-a-②) — 이미 있는 실행 기록에서 질문 대상 응답에만 질문을 부르고 새 기록을 쓴다.

사용법:
    uv run triage-boundary --log <실행 기록.json> --strict-env      # 기록 하나(seed 하나)씩

출력: config.RUNS_DIR/boundary_<원 기록 이름>.json (원 기록은 고치지 않음). 채점은 triage-eval --route --ticket.

[설계 의도]
1. 첫 응답부터 다시 돌리지 않는다(보고서/v1.7_1a2_계획.md §3). 질문은 응답을 고치지 않고 경로만 정하므로, 기록의 최종 응답에
   질문만 붙이면 된다. 대상은 1-a 가 자동 처리로 정했고 처리가 개발 배정·CS 응대·폐기인 응답이다(boundary 설계 의도 2).
2. 원 기록과 같은 조건인지 먼저 확인한다: 평가셋 지문, 모델 digest, 프롬프트 판. 다르면 멈춘다. 생성 옵션은 원 기록의 것에
   그 회차의 seed 를 쓰고, 출력 상한만 질문 파일 값(M2와 같은 96)으로 둔다.
3. 측정 환경 점검·모델 내림·워밍업은 runner 와 같다(runner 설계 의도 2·3). 질문 호출의 로드 시간도 응답마다 남겨
   실행 도중 재로드(OBS-005)를 확인한다.
4. 응답의 elapsed_sec 에 질문 시간을 더하고 원래 값은 elapsed_sec_before_boundary 로 남긴다. 파이프라인이 단계별 호출
   시간을 합쳐 지연으로 기록하는 것과 같게 하기 위해서다(pipeline 설계 의도 4). 채점의 평균 지연이 곧 판정 값이 된다.
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

from triage_eval import llm
from triage_eval.config import RUNS_DIR, V16_DEV, V17_1A2_QUESTIONS, rel
from triage_eval.contracts import check_format, parse_response
from triage_eval.evaluation.environment import snapshot
from triage_eval.evaluation.gate import dataset_sha256
from triage_eval.triage import boundary, route
from triage_eval.triage.pipeline import parse_json
from triage_eval.triage.prompt import PROMPTS, build_prompt


def overlay(client, log: dict, dataset: dict, environment: dict, source: str) -> dict:
    """설계 의도 1·2·3·4 — 질문을 덧붙인 새 기록(dict)."""
    rc = log["metadata"]["run_config"]
    model, prompt = log["metadata"]["models"][0], rc["prompt_version"]
    if dataset_sha256(dataset) != rc["dataset_sha256"]:
        raise SystemExit("평가셋 지문이 원 기록과 다릅니다 (설계 의도 2)")
    if llm.model_digests(client, [model]) != rc["model_digests"]:
        raise SystemExit(f"{model} digest 가 원 기록과 다릅니다 (설계 의도 2)")
    items = {i["id"]: i for i in dataset["items"]}
    rules, qs = route.load_rules(), boundary.load_questions()
    llm.unload(client, model)
    first_seed = log["results"][0]["seed"]
    warmup = llm.generate(client, model, PROMPTS[prompt] + "\n[리포트]\n워밍업 입력", {**rc["options"], "seed": first_seed})
    print(f"[{model}] 워밍업 {warmup['elapsed_sec']}s (로드 {warmup['load_duration_sec']}s)")
    results, asked = [], 0
    for r in log["results"]:
        item, text = items[r["item_id"]], r["response_text"]
        strict = r["success"] and check_format(text)["strict_pass"]
        auto = not route.route(item["input"], text, r["success"], strict, rules)
        if not boundary.should_ask(parse_response(text), auto, qs):
            results.append(r)
            continue
        opts = {**rc["options"], "seed": r["seed"], "num_predict": qs["ask"]["num_predict"]}
        ans = llm.generate(client, model, boundary.build_prompt(build_prompt(item, prompt), text, qs), opts,
                           schema=boundary.schema(qs))
        answers = parse_json(ans["response_text"]) if ans["success"] else {}
        hit = boundary.flagged(answers, qs)
        asked += 1
        results.append({**r, "elapsed_sec": round(r["elapsed_sec"] + ans["elapsed_sec"], 3),
                        "elapsed_sec_before_boundary": r["elapsed_sec"], "boundary_flagged": hit,
                        "boundary": {"answers": answers, "response_text": ans["response_text"], "success": ans["success"],
                                     "error_message": ans["error_message"], "elapsed_sec": ans["elapsed_sec"],
                                     "load_duration_sec": ans["load_duration_sec"], "eval_count": ans["eval_count"]}})
        print(f"({asked}) {r['eval_id']}: {'사람에게' if hit else '자동'} ({ans['elapsed_sec']}s)")
    llm.unload(client, model)
    meta = {**log["metadata"], "run_config": {**rc, "boundary_overlay": {
        "source_log": source, "plan": "보고서/v1.7_1a2_계획.md", "asked": asked, "environment": environment,
        "questions_sha256": hashlib.sha256(Path(V17_1A2_QUESTIONS).read_bytes()).hexdigest(),
        "warmup": warmup}}}
    return {**log, "metadata": meta, "results": results}


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="경계 유형 확인 질문 덧붙이기 (v1.7 1-a-②)")
    p.add_argument("--log", type=Path, required=True)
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
    out_log = overlay(client, log, dataset, environment, rel(args.log))
    args.out_dir.mkdir(parents=True, exist_ok=True)
    out = args.out_dir / f"boundary_{args.log.name}"
    out.write_text(json.dumps(out_log, ensure_ascii=False, indent=2), encoding="utf-8")
    rs = [r for r in out_log["results"] if "boundary" in r]
    print(f"\n=== 완료: 질문 {len(rs)}회 · 사람에게 {sum(r['boundary_flagged'] for r in rs)}회 · "
          f"호출 실패 {sum(not r['boundary']['success'] for r in rs)}회 → {rel(out)}")
    print("채점: uv run triage-eval --log " + rel(out) + " --labels " + rel(args.dataset) + " --route --ticket")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
