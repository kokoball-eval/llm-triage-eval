"""B1 실행 점검 — 후보 모델이 이 PC에서 B2 측정을 견디는지 본다(정확도는 보지 않는다, v1.6 계획 §6).

    uv run triage-b1 --model <프로필 이름>

[설계 의도]
1. 기준은 기준/v1.6_기준.toml [b1] 을 criteria.load 로 읽는다. 결과를 본 뒤 바꾸지 않는다.
2. 점검 문항은 개발용 200건을 id 순으로 정렬해 20건마다 하나(10건)다. 결과를 보기 전에 정한 규칙이고(2026-12-10 검토자 결정),
   트랙·유형이 고르게 섞인다. 문항 수는 [b1] items 에서 읽는다.
3. 응답은 runner.run 으로 만든다(seed 1, 1회). 프롬프트·재요청·M2·폐기 확인·안전장치가 B2 측정과 같아야 속도·형식 점검이 의미 있다.
4. 정답률은 계산하지 않는다. B1 에서 정답을 보면 어느 후보를 B2 에 올릴지가 정확도에 끌려간다.
5. 적재는 추정하지 않고 잰다. 워밍업으로 모델을 올린 뒤 ollama ps(전체·GPU 크기), nvidia-smi, Windows 메모리 상태를 남긴다.
   gemma4 계열은 ps 크기를 작게 보고하므로(OBS-003) nvidia-smi 값을 함께 둔다.
6. 다른 모델이 Ollama 에 올라가 있거나 측정 환경 경고가 있으면 점검하지 않는다(종료 2). 이전 모델이 남으면 메모리 측정이 오염된다.
7. 메모리 부족·호출 실패는 오류로 멈추지 않고 점검 결과(불통과)로 기록한다.
8. 디스크 페이징은 모델을 올린 상태에서 남은 실제 메모리로 판단한다(512MiB 아래면 페이징). 처음에는 "커밋 메모리가 실제 메모리를
   넘으면 페이징"도 함께 봤지만, 이 PC는 모델을 올리기 전에도 커밋이 실제 메모리에 가깝고(qwen2.5:7b 적재 때 29.4GB / 32.2GB),
   커밋은 페이지 파일에 예약만 된 양까지 세므로 실제 페이징이 아니어도 넘는다. gemma4:12b 점검에서 남은 실제 메모리가 12.6GB인데
   불통과로 나와 이 조건을 빼고 기록만 한다(2026-12-10, v1.6 B1 보고서에 기록).
9. 워밍업에 실패해 문항을 실행하지 못하면 속도·형식·생각 끄기는 통과도 불통과도 아닌 None(실행 안 함)으로 남긴다.
   빈 결과로 계산하면 응답 시간 0초가 '속도 통과'로 기록되어 오해를 산다.
"""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from triage_eval import llm
from triage_eval.config import B1_DIR, MODEL_PROFILES, OPTIONS, V16_DEV, rel
from triage_eval.contracts import check_format
from triage_eval.evaluation import criteria
from triage_eval.evaluation.environment import gpu_used_mib, memory_status, snapshot
from triage_eval.evaluation.runner import run
from triage_eval.triage.prompt import SYSTEM_PROMPT

PAGING_MARGIN_MIB = 512   # 남은 실제 메모리가 이보다 적으면 페이징이 시작된 것으로 본다


def pick_items(dataset: dict, n: int) -> list[dict]:
    """설계 의도 2 — id 순 정렬 뒤 같은 간격으로 n건."""
    items = sorted(dataset["items"], key=lambda i: i["id"])
    step = len(items) // n
    return items[::step][:n]


def measure_load(client, model: str) -> dict:
    """설계 의도 5 — 모델을 올린 상태의 적재·메모리."""
    warm = llm.generate(client, model, SYSTEM_PROMPT + "\n[리포트]\n워밍업 입력", {**OPTIONS, "num_predict": 8})
    ps = next((m for m in client.ps().get("models", []) if (m.get("name") or m.get("model")) == model), {})
    return {"warmup_ok": warm["success"], "warmup_error": warm["error_message"], "load_sec": warm["load_duration_sec"],
            "ps_size_mib": round(ps.get("size", 0) / 2**20), "ps_vram_mib": round(ps.get("size_vram", 0) / 2**20),
            "gpu_used_mib": gpu_used_mib(), "memory": memory_status()}


def checks(load: dict, results: list[dict], profile: dict, crit: dict) -> dict:
    mem = load["memory"]
    paging = None if mem is None else mem["avail_phys_mib"] < PAGING_MARGIN_MIB   # 설계 의도 8 — 커밋은 기록만
    fits = load["ps_size_mib"] <= (crit["vram_gib"] + crit["ram_gib"]) * 1024
    mean_sec = round(sum(r["elapsed_sec"] for r in results) / len(results), 2)
    fmt_pct = round(100 * sum(r["success"] and check_format(r["response_text"])["strict_pass"] for r in results) / len(results), 1)
    think_leak = any("<think>" in r.get("raw_response_text", r["response_text"]) for r in results)
    speed_ok = mean_sec <= crit["mean_max_sec"]
    ran = bool(load["warmup_ok"])   # 설계 의도 9
    return {
        "적재": {"ok": bool(load["warmup_ok"] and fits and paging is False), "paging": paging, "fits": fits},
        "속도": {"ok": speed_ok if ran else None, "mean_sec": mean_sec, "max_sec": max(r["elapsed_sec"] for r in results)},
        "형식": {"ok": fmt_pct >= crit["format_success_min_pct"] if ran else None, "pct": fmt_pct},
        "생각 끄기": {"ok": ((profile["think"] is False and not think_leak) or (profile["think"] is not False and speed_ok))
                         if ran else None,
                   "think": profile["think"], "think_leak": think_leak},
        "라이선스": {"ok": profile.get("commercial") is True, "license": profile.get("license")},
    }


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="B1 후보 모델 실행 점검")
    p.add_argument("--model", choices=sorted(MODEL_PROFILES), required=True)
    p.add_argument("--out-dir", type=Path, default=B1_DIR)
    args = p.parse_args(argv)
    crit = criteria.load()["b1"]
    client = llm.client()
    env = snapshot(client)
    if env["warnings"] or env["ollama_loaded"]:   # 설계 의도 6
        print("점검하지 않습니다 — 측정 환경 경고 또는 Ollama 에 남은 모델:", env["warnings"], env["ollama_loaded"])
        return 2
    dataset = json.loads(V16_DEV.read_text(encoding="utf-8"))
    items = pick_items(dataset, crit["items"])
    load = measure_load(client, args.model)
    log = run(client, {**dataset, "items": items}, "dev", 1, 1, env, args.model) if load["warmup_ok"] else None
    results = log["results"] if log else [{"success": False, "response_text": "", "elapsed_sec": 0.0}]
    result = checks(load, results, MODEL_PROFILES[args.model], crit)
    passed = all(c["ok"] for c in result.values())
    args.out_dir.mkdir(parents=True, exist_ok=True)
    out = args.out_dir / f"b1_{args.model.replace(':', '_').replace('/', '_')}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps({"model": args.model, "profile": MODEL_PROFILES[args.model], "criteria": crit, "load": load,
                               "checks": result, "passed": passed, "item_ids": [i["id"] for i in items], "log": log},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    for name, c in result.items():
        print(f"  {'통과' if c['ok'] else '실행 안 함' if c['ok'] is None else '불통과'}  {name}  {json.dumps({k: v for k, v in c.items() if k != 'ok'}, ensure_ascii=False)}")
    print(f"{args.model}: {'B1 통과' if passed else 'B1 불통과'} → {rel(out)}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
