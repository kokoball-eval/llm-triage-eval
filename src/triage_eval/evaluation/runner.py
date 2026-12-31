"""평가셋 실행 — 평가셋의 문항을 트리아지 파이프라인에 넣고 응답을 실행 기록으로 저장한다.

사용법:
    uv run triage-run --seed 1 --strict-env                  # 이전 구성(qwen2.5:7b), 개발용 63건 × 2회. 회귀 게이트 후보의 명령은 gate.py 사용법
    uv run triage-run --seed 1 --dataset <평가셋.json> --split final --final   # 최종 평가용 — 한 번만

출력: config.RUNS_DIR/run_<분할>_<시각>.json (항상 새 파일). 채점은 triage-eval, 회귀 판정은 triage-gate.

[설계 의도]
1. 기본 대상은 개발용(dev)이다. 최종 평가용(final·test)은 --final 을 함께 줘야만 실행된다. 프롬프트를 고치면서
   최종 평가 점수를 보면 그 문항에 맞춰 고치게 되어 최종 수치를 믿을 수 없게 된다. 실수를 사람의 주의가 아니라 실행 조건으로 막는다.
2. 실행 전후로 모델을 메모리에서 내린다. 같은 seed라도 직전에 다른 프롬프트를 처리했으면 응답이 재현되지 않고,
   남은 모델은 다음 실행의 환경 점검에서 다른 프로그램의 VRAM 사용으로 잡힌다.
3. 워밍업 1회를 본 실행과 따로 기록한다. 첫 호출에는 모델 로드 시간이 섞여 지연 통계를 왜곡한다.
4. seed 를 주면 1회차는 seed N, 2회차는 N+1 로 고정한다. 같은 구성·같은 문항 순서·실행 도중 재로드 없음이면
   날짜가 달라도 같은 응답이 나온다. 회귀 게이트는 seed 고정 실행만 판정한다.
5. 실행 조건(run_config)에 평가셋 지문·문항·옵션·모델 digest·처리 구성 지문·측정 환경을 남긴다.
   회귀 게이트는 이 값으로 기준선과 비교할 수 있는 실행인지 확인한다.
6. 입력 토큰 수와 출력 상한을 함께 본다. 입력+출력 상한이 num_ctx 를 넘을 수 있거나 출력이 num_predict 에서 잘린 회차를
   세어 알린다. 잘린 응답은 형식 채점에서 칸 누락으로 드러난다.
7. (v1.6 A4) --model 로 실행할 모델을 고른다. 이름은 config.MODEL_PROFILES 에 있어야 한다. 후보를 돌리려고 설정 파일을
   고치면 그 사실이 실행 기록에 남지 않기 때문이다. 실행 조건에 프로필·모델 세부(양자화)·Ollama 버전을 남긴다.
8. (v1.7 5-a) --half 0|1 은 1-a 규칙 파일의 묶음 2분할(release.halves, 채점의 --route 와 같은 함수·seed) 중 한 절반만
   돌린다. 싼 1차 스크리닝에서 떨어지면 나머지 절반에 GPU 시간을 쓰지 않기 위해서다(5-a 계획 §3). 실행 조건에 남는다.
9. (v1.7 2-1) --think 는 첫 생성에만 생각을 켠다(pipeline 설계 의도 7). 실행 조건에 first_think 로 남기고,
   상한 판정(hit_num_predict)은 첫 생성의 상한(THINK_NUM_PREDICT)으로 본다. 기록의 eval_count 가 첫 생성 값이기 때문이다.
10. (v1.7 3) --cases K 는 첫 생성에 사례 K건을 넣고(pipeline 설계 의도 8), --boundary 는 경계 질문(R6)을 실시간으로 묻는다
   (설계 의도 9). 사례 묶음은 읽을 때 개발용·최종용과 누수 검사를 거친다(cases 설계 의도 1). 실행 조건에 사례 파일·설정
   해시와 K, 질문 파일 해시를 남긴다.
11. (v1.8 0-0) 엔진 정보를 알려 주는 클라이언트(llm.PolyStrata)면 모델을 내리기 전에 engine 으로 남긴다. 실행 도중 재적재와
   시작 옵션을 나중에 확인할 수 있어야 하고, Ollama 실행의 기록 모양은 바뀌지 않아야 하기 때문이다.
12. (v1.8 1-c) run() 은 M2 판(m2)과 0-a2 교정(fix)을 그대로 파이프라인에 넘긴다. 학습한 모델은 첫 생성부터 새로 부르므로, 기록에 단계를
   덧붙이지 않고 평가 기준 구성을 한 번에 돌리기 위해서다(triage-1-c 가 쓴다). 기본값이면 부르는 단계와 run_config 가 예전과 같다.
13. (v2.3.0) --m2·--fix 는 설계 의도 12의 두 인자를 명령줄에 잇기만 한다. 서비스와 같은 구성(--m2 v4 --boundary --fix)을 다른 모델·다른
   PC(Colab)에서 재려고 실행 코드를 따로 만들면, 무엇이 결과를 바꿨는지 알 수 없기 때문이다.
14. (v2.3.0) 본 루프의 모든 모델 호출을 세어 metadata 의 subcall_audit 에 남긴다. 문항별 기록에는 재요청의 로드 시간과 첫 생성 말고
   다른 호출의 생각 글자 수가 없어, 재적재(OBS-005)와 생각 누수가 0건이었는지 나중에 확인할 수 없다. pipeline 의 기록 모양은 서비스도
   쓰므로 바꾸지 않고, 호출을 그대로 넘기는 클라이언트(CallAudit)로 센다. 워밍업은 모델을 올리는 호출이라 세지 않는다.
15. (v2.3.0 A-1) 외부 API 클라이언트(is_remote)면 모델을 부르기 전에 평가셋의 내용 해시를 알려, 허용한 평가셋이 아니면 여기서 멈추게 한다
   (llm 설계 의도 12). 올릴 모델이 없으므로 워밍업은 하지 않고 warmup_runs 를 0 으로 남긴다. 로컬 모델의 실행과 기록은 그대로다.
"""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from triage_eval import llm
from triage_eval.config import DEV_INPUTS, MODEL, MODEL_PROFILES, OPTIONS, REPEAT, RUNS_DIR, THINK_NUM_PREDICT, rel
from triage_eval.evaluation import release
from triage_eval.evaluation.environment import snapshot
from triage_eval.evaluation.fix_a2 import fix_tables
from triage_eval.evaluation.gate import RELOAD_SEC, dataset_sha256
from triage_eval.triage.pipeline import run_config, triage
from triage_eval.triage import boundary as boundary_q, cases as case_q, checklist, route
from triage_eval.triage.prompt import PROMPT_VERSION, PROMPTS


def select_items(dataset: dict, split: str, half: int | None = None) -> list[dict]:
    items = dataset["items"]
    items = items if split == "all" else [i for i in items if i["split"] == split]
    if half is None:
        return items
    part = release.halves({i["id"]: i for i in dataset["items"]}, route.load_rules()["split"]["seed"])   # 설계 의도 8
    return [i for i in items if part[i["id"]] == half]


def blocked_split(split: str, final: bool) -> str | None:
    """설계 의도 1 — 막을 때는 이유를 돌려준다."""
    if split in ("test", "final", "all") and not final:
        return ("최종 평가용 문항은 최종 측정 때만 실행합니다. 프롬프트 개선은 --split dev 로 하고, "
                "최종 측정이면 --final 을 함께 주세요.")
    return None


def options_for(seed: int | None, run_idx: int) -> dict:
    return dict(OPTIONS) if seed is None else {**OPTIONS, "seed": seed + run_idx - 1}


class CallAudit:
    """설계 의도 14 — 모델 호출을 그대로 넘기면서 호출 수·실패·재적재·비어 있는 로드 시간·생각 출력을 센다."""

    def __init__(self, client):
        self.client = client
        self.counts = {"calls": 0, "failed": 0, "reloaded": 0, "load_none": 0, "thinking": 0}

    def __getattr__(self, name):   # ps 등은 그대로
        return getattr(self.client, name)

    def generate(self, *args, **kw):
        self.counts["calls"] += 1
        try:
            answer = self.client.generate(*args, **kw)
        except Exception:
            self.counts["failed"] += 1
            raise   # 실패 기록은 llm.generate 가 남긴다
        load = answer.get("load_duration", 0)   # llm.generate 와 같은 규칙 — None 은 재적재를 확인할 수 없는 호출(ISSUE-018)
        self.counts["load_none"] += load is None
        self.counts["reloaded"] += load is not None and round(load / 1e9, 3) > RELOAD_SEC
        self.counts["thinking"] += bool(answer.get("thinking"))
        return answer


def run(client, dataset: dict, split: str, seed: int | None, repeat: int, environment: dict, model: str = MODEL,
        prompt: str = PROMPT_VERSION, half: int | None = None, think: bool = False, cases_k: int = 0,
        boundary: bool = False, m2: str = "v1", fix: dict | None = None) -> dict:
    """문항 × 반복 횟수만큼 처리하고 실행 기록(dict)을 돌려준다."""
    remote = getattr(client, "is_remote", False)   # 설계 의도 15
    if remote:
        if cases_k:   # 사례 묶음은 평가셋 밖의 글이라 내용 해시로 확인되지 않는다
            raise llm.FatalClientError("외부 API 실행에는 사례(--cases)를 붙일 수 없습니다")
        client.set_dataset_sha256(dataset_sha256(dataset))
    items = select_items(dataset, split, half)
    first_cap = THINK_NUM_PREDICT if think else OPTIONS["num_predict"]   # 설계 의도 9
    config = {
        "contract": "v2", "options": OPTIONS, "repeat_count": repeat, "split": split,
        "set": "all", **run_config(prompt, m2=m2, boundary=boundary, fix=fix), "think": MODEL_PROFILES[model]["think"],
        "model_profile": {"name": model, **MODEL_PROFILES[model]}, "model_details": llm.model_details(client, model),
        "dataset_sha256": dataset_sha256(dataset), "item_ids": [i["id"] for i in items],
        "model_digests": llm.model_digests(client, [model]),
        "seeds": None if seed is None else {str(i): seed + i - 1 for i in range(1, repeat + 1)},
        "environment": environment, **({"half": half} if half is not None else {}),
        **({"first_think": {"think": True, "num_predict": THINK_NUM_PREDICT}} if think else {}),
        **({"cases": {"k": cases_k, "assets_sha256": case_q.assets_sha256()}} if cases_k else {}),
    }
    cases = {"index": case_q.build_index(case_q.load_cases()), "k": cases_k} if cases_k else None   # 설계 의도 10
    bq = {"rules": route.load_rules(), "qs": boundary_q.load_questions()} if boundary else None
    warmups = []
    llm.unload(client, model)   # 설계 의도 2
    if not remote:
        warmup = llm.generate(client, model, PROMPTS[prompt] + "\n[리포트]\n워밍업 입력", options_for(seed, 1))
        print(f"[{model}] 워밍업 {warmup['elapsed_sec']}s (로드 {warmup['load_duration_sec']}s)")
        warmups.append({"model": model, "is_warmup": True, **warmup})
    results, audit = [], CallAudit(client)   # 설계 의도 14
    for run_idx in range(1, repeat + 1):
        opts = options_for(seed, run_idx)
        for n, item in enumerate(items, start=1):
            res = triage(audit, item, opts, model, prompt, think, cases, bq, m2, fix)
            results.append({
                "eval_id": f"{model.replace(':', '_')}_{item['id']}_run{run_idx}",
                "model": model, "run_index": run_idx, "item_id": item["id"],
                "set": item.get("set"), "track": item["track"], "split": item["split"],
                "seed": opts.get("seed"), "timestamp": datetime.now().isoformat(),
                "hit_num_predict": res.get("eval_count", 0) >= first_cap,
                "context_near_limit": (res.get("prompt_eval_count") or 0) + first_cap > OPTIONS["num_ctx"],
                **res,
            })
            status = "성공" if res["success"] else f"실패 - {res['error_message']}"
            print(f"[Run {run_idx}] ({n}/{len(items)}) {item['id']}: {status} ({res['elapsed_sec']}s)")
    engine = {"engine": client.record()} if hasattr(client, "record") else {}   # 설계 의도 11
    llm.unload(client, model)   # 설계 의도 2
    return {
        "metadata": {"project": dataset["name"], "dataset_version": dataset["version"],
                     "executed_at": datetime.now().isoformat(), "models": [model],
                     "total_formal_runs": len(results), "warmup_runs": len(warmups), "run_config": config,
                     "subcall_audit": audit.counts, **engine},
        "warmup_runs": warmups,
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="평가셋 실행")
    p.add_argument("--dataset", type=Path, default=DEV_INPUTS, help="평가셋 파일 (기본: 개발용 63건)")
    p.add_argument("--split", choices=["dev", "test", "final", "all"], default="dev")
    p.add_argument("--final", action="store_true", help="최종 평가용 문항 실행 허용 — 최종 측정 때만")
    p.add_argument("--seed", type=int, default=None, help="seed 고정 (1회차 N, 2회차 N+1)")
    p.add_argument("--repeat", type=int, default=REPEAT)
    p.add_argument("--model", choices=sorted(MODEL_PROFILES), default=MODEL, help=f"모델 프로필 이름 (기본: {MODEL})")
    p.add_argument("--prompt", choices=sorted(PROMPTS), default=PROMPT_VERSION,
                   help=f"프롬프트 판 (기본: {PROMPT_VERSION}, v2.5는 v1.7 1-c, v3.0은 5-a, v3.1은 5-b 측정용)")
    p.add_argument("--half", type=int, choices=[0, 1], default=None, help="(v1.7 5-a) 묶음 2분할의 한 절반만 실행")
    p.add_argument("--think", action="store_true", help="(v1.7 2-1) 첫 생성에만 생각을 켬")
    p.add_argument("--cases", type=int, default=0, help="(v1.7 3) 첫 생성에 비슷한 사례 K건을 넣음")
    p.add_argument("--boundary", action="store_true", help="(v1.7 3) 경계 상황 질문(R6)을 실시간으로 묻기")
    p.add_argument("--m2", choices=sorted(checklist.VERSIONS), default="v1", help="(v2.3.0) Critical 확인 질문(M2)의 판 (기본: v1, 서비스는 v4)")
    p.add_argument("--fix", action="store_true", help="(v2.3.0) 폐기 확인 연동 교정(0-a2)을 실시간으로 묻기")
    p.add_argument("--strict-env", action="store_true", help="측정 환경 경고가 있으면 실행하지 않음")
    p.add_argument("--out-dir", type=Path, default=RUNS_DIR)
    args = p.parse_args(argv)

    reason = blocked_split(args.split, args.final)
    if reason:
        print(reason)
        return 2
    if not args.dataset.is_file():
        print(f"평가셋 파일이 없습니다: {args.dataset} (평가셋 파일 경로를 주세요. 기본값은 개발용 {rel(DEV_INPUTS)})")
        return 2
    dataset = json.loads(args.dataset.read_text(encoding="utf-8"))
    if args.half is not None and any("group" not in i for i in dataset["items"]):
        print(f"--half 는 묶음(group)이 있는 평가셋에서만 씁니다: {rel(args.dataset)} (예: 데이터/평가셋/개발용_200건_v16.json)")
        return 2
    items = select_items(dataset, args.split, args.half)
    if not items:
        print(f"{rel(args.dataset)} 에 {args.split} 문항이 없어 실행하지 않습니다.")
        return 2
    client = llm.client(args.model)
    environment = snapshot(client)
    print("=== 측정 환경 점검 ===")
    for w in environment["warnings"]:
        print(f"  ⚠️  {w}")
    if environment["warnings"] and args.strict_env:
        print("--strict-env: 측정 환경 경고가 있어 실행하지 않습니다.")
        return 2
    if not environment["warnings"]:
        print("  ✅ 경고 없음")

    print(f"\n=== {args.model} × {len(items)}문항({args.split}) × {args.repeat}회 ===")
    log = run(client, dataset, args.split, args.seed, args.repeat, environment, args.model, args.prompt, args.half, args.think,
              args.cases, args.boundary, args.m2, fix_tables() if args.fix else None)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    out = args.out_dir / f"run_{args.split}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding="utf-8")

    rs = log["results"]
    print(f"\n=== 완료: {len(rs)}회 → {rel(out)}")
    print(f"  형식 재요청 {sum(bool(r.get('retried')) for r in rs)}건 · Critical 확인 {sum(bool(r.get('critical_checked')) for r in rs)}건 · "
          f"폐기 확인 {sum(bool(r.get('discard_checked')) for r in rs)}건 · 안전장치 적용 {sum(bool(r['guardrail']['applied']) for r in rs)}건")
    if any(r["context_near_limit"] for r in rs):
        print("  ⚠️  입력+출력 상한이 num_ctx 를 넘을 수 있는 회차가 있습니다 — 프롬프트 길이를 확인하세요")
    if any(r["hit_num_predict"] for r in rs):
        cap = THINK_NUM_PREDICT if args.think else OPTIONS["num_predict"]
        print(f"  ⚠️  첫 생성 출력이 num_predict({cap}) 상한에 걸린 회차가 있습니다")
    print("채점: uv run triage-eval --log " + rel(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
