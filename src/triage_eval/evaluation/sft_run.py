"""v1.8 1-c 실행 — 폐기 확인 대조, C0' v16 덧붙이기, 본 실행과 그 기록의 유효성(보고서/v1.8_1-c_계획.md §7.3·§8). 명령은 sft_judge 에 있다.

[설계 의도]
1. 학습한 모델은 첫 생성부터 새로 부른다. runner.run 에 평가 기준 구성(v2.3 + M2 v4 + 0-a2 + 경계 질문)을 한 번에 넘긴다. 단계를
   나중에 덧붙이던 C0 기록과 결과가 같다는 것은 앞 단계 시험(실시간 = 단계 재개)이 보장한다.
2. C0' v16 만 덧붙이기다. 이미 M2 v4 까지 잰 기록이 있어 0-a2 만 더한다(44응답). 다시 부르는 응답이 적어 다른 단계가 흔들리지 않는다.
3. 기록 이름은 조건·세트·seed 로 정해지고(record_path), 있는 파일은 덮어쓰지 않는다. 실패한 실행을 다시 돌려 좋은 것을 고르는 일과
   판정 때 다른 파일을 잘못 넘기는 일을 막는다. v18 기록은 .local 폴더(v18_out)에만 쓰고, 그 밖의 v18 기록은 판정이 받지 않는다.
4. 학습한 모델의 digest 는 변환 뒤에 생겨 기준 파일에 적을 수 없다. 기록마다 남기고, 한 조건의 모든 기록이 같은 digest 이고
   C0' 와 다른지를 본다. 실행 전에도 폐기 확인 대조 때의 digest, 다른 조건의 digest 와 맞댄다(GGUF 를 잘못 등록하면 같은 모델을 두 조건으로
   재게 된다). C0' 는 기준 파일의 digest 와 같아야 한다.
5. 유효성(record_problem)을 어긴 기록은 미채택이 아니라 '판정하지 않음'이다. 재적재(OBS-005), 측정 환경 경고, 다른 Ollama 버전, 호출 실패, 구성·지문이 다른
   기록, 빠지거나 겹친 응답이 여기에 든다. 형식이 깨진 응답은 모델의 결과이므로 무효가 아니다.
6. 폐기 확인 대조는 조건마다 v16 31 + v18 29 = 60문항에 1회씩이다. 모델을 한 번 올려 이어서 묻고, 기록은 세트마다 나눠 쓴다
   (v18 문항 번호와 답이 공개 폴더에 섞이지 않게). "무관"이 나와도 60회를 다 묻는다.
"""

import json
from collections import Counter
from pathlib import Path

from triage_eval import llm
from triage_eval.config import OPTIONS, ROOT, V18_1C_CRITERIA, rel
from triage_eval.evaluation import fix_a2, runner
from triage_eval.evaluation.criteria import lf_sha256
from triage_eval.evaluation.fix_a2 import dataset_of, fix_tables, inside
from triage_eval.evaluation.fix_b import contrast_targets
from triage_eval.evaluation.gate import dataset_sha256
from triage_eval.evaluation.m2_q7 import failures
from triage_eval.evaluation.m2_run import local_digest
from triage_eval.evaluation.pb2_scope import reloads
from triage_eval.triage import boundary, checklist
from triage_eval.triage.pipeline import DISCARD_FIX_POLICY, ask_discard, run_config
from triage_eval.triage.prompt import DISCARD_CHECK_CHOICES

BASE = "c0p"   # C0' — 학습 전 모델(변환 경로만 같다)
SETS = ("v18", "v16", "variant", "extra_variant")


def model_of(c: dict, cond: str) -> str:
    return c["run"]["base_model_tag"] if cond == BASE else c["run"]["models"][cond]


def data_of(name: str, c: dict) -> tuple[Path, dict]:
    if name in ("v16", "v18"):
        return dataset_of(name)
    path = ROOT / c[name]["path"]
    return path, json.loads(path.read_text(encoding="utf-8"))


def out_dir(c: dict, name: str) -> Path:
    return ROOT / c["run"]["v18_out" if name == "v18" else "v16_out"]


def record_path(c: dict, cond: str, name: str, seed: int) -> Path:
    return out_dir(c, name) / f"{cond}_{name}_seed{seed}.json"


def contrast_path(c: dict, cond: str, name: str) -> Path:
    return out_dir(c, name) / f"{cond}_폐기확인대조_{name}.json"


def write_new(path: Path, log: dict) -> None:
    """설계 의도 3."""
    if path.exists():
        raise SystemExit(f"이미 있는 기록입니다(덮어쓰지 않음): {rel(path)}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"→ {rel(path)}")


def read(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def check_digest(client, c: dict, cond: str) -> str:
    """설계 의도 4 — 실행 전에 모델이 맞는지."""
    model, base = model_of(c, cond), c["run"]["base_digest"]
    digest = local_digest(client, model)
    if not digest:
        raise SystemExit(f"{model} 이 Ollama 에 없습니다")
    if (digest == base) != (cond == BASE):
        raise SystemExit(f"{model} digest {digest} 가 " + (f"기준 파일 {base} 와 다릅니다" if cond == BASE else "C0' 와 같습니다(학습한 모델이 아님)"))
    first = contrast_path(c, cond, "v16")
    if cond != BASE and first.is_file() and read(first)["metadata"]["model_digest"] != digest:
        raise SystemExit(f"{model} digest 가 폐기 확인 대조 때와 다릅니다")
    for other in c["run"]["models"].keys() - {cond}:
        p = contrast_path(c, other, "v16")
        if p.is_file() and read(p)["metadata"]["model_digest"] == digest:
            raise SystemExit(f"{model} digest 가 {other} 와 같습니다")
    return digest


def stamp(c: dict, cond: str, name: str, digest: str) -> dict:
    return {"cond": cond, "set": name, "plan": c["meta"]["plan"], "model_digest": digest, "criteria_sha256": lf_sha256(V18_1C_CRITERIA)}


def run_set(client, c: dict, cond: str, name: str, seed: int, environment: dict) -> dict:
    """설계 의도 1 — 본 실행 하나(한 조건·한 세트·한 seed)."""
    digest, r = check_digest(client, c, cond), c["run"]
    log = runner.run(client, data_of(name, c)[1], "dev", seed, r["repeat"], environment, model_of(c, cond), r["prompt"],
                     boundary=True, m2=r["m2"], fix=fix_tables())
    log["metadata"]["run_config"]["sft"] = stamp(c, cond, name, digest)
    return log


def base_v16_source(c: dict, seed: int) -> Path:
    """설계 의도 2 — C0' v16 원 기록. 폴더에는 다른 모델 기록도 있어 모델과 seed 로 하나를 고른다."""
    found = [p for p in sorted((ROOT / c["run"]["c0prime_v16_dir"]).glob("*.json"))
             if (log := read(p))["metadata"]["models"] == [c["run"]["base_model_tag"]] and log["results"][0]["seed"] == seed]
    if len(found) != 1:
        raise SystemExit(f"C0' v16 seed {seed} 원 기록이 하나가 아닙니다: {[p.name for p in found]}")
    return found[0]


def overlay_base_v16(client, c: dict, seed: int, environment: dict) -> dict:
    """설계 의도 2 — 계획 §8 0-1. fix_a2.overlay 를 모델만 C0' 로 바꿔 쓴다. digest 는 태그 없는 로컬 이름이라 여기서 확인한다."""
    digest, src, r = check_digest(client, c, BASE), base_v16_source(c, seed), c["run"]
    log = read(src)
    if log["metadata"]["run_config"]["m2_overlay"]["model_digest"] != digest:
        raise SystemExit("원 기록의 M2 덧붙이기 digest 가 지금 모델과 다릅니다")
    table = {"meta": c["meta"], "run": {"model": r["base_model_tag"], "digest": None, "prompt": r["prompt"], "m2": r["m2"],
                                        "boundary_questions": r["boundary_questions"]}}
    out = fix_a2.overlay(client, log, dataset_of("v16")[1], environment, rel(src), table)
    out["metadata"]["run_config"]["sft"] = stamp(c, BASE, "v16", digest)
    return out


def targets(c: dict, name: str, dataset: dict) -> list[dict]:
    """1-0b 안전 대조의 X-2 묶음(X-2 위험 + x2_extra)과 같은 문항."""
    return [i for i, group in contrast_targets(dataset, name, c) if group == "X-2"]


def contrast(client, c: dict, cond: str, environment: dict) -> dict[str, dict]:
    """설계 의도 6 — {세트: 기록}."""
    digest, model, seed = check_digest(client, c, cond), model_of(c, cond), c["run"]["seeds"][0]
    warm, out = fix_a2.start(client, model, OPTIONS, seed), {}
    for name in ("v16", "v18"):
        _, ds = dataset_of(name)
        results = []
        for i in targets(c, name, ds):
            ans, verdict = ask_discard(client, model, i, {**OPTIONS, "seed": seed}, c["run"]["prompt"])
            results.append({"item_id": i["id"], "seed": seed, "verdict": verdict, "success": ans["success"],
                            "error_message": ans["error_message"], "elapsed_sec": ans["elapsed_sec"],
                            "load_duration_sec": ans["load_duration_sec"]})
        out[name] = {"metadata": {**stamp(c, cond, name, digest), "model": model, "prompt": c["run"]["prompt"], "options": OPTIONS,
                                  "dataset_sha256": dataset_sha256(ds), "environment": environment, "warmup": warm}, "results": results}
    llm.unload(client, model)
    return out


# ---- 기록의 유효성 (설계 의도 5) ----

def common_problem(path: Path, c: dict, cond: str, name: str, meta: dict, stamped: dict, environments: list, results: list) -> str | None:
    """대조 기록과 본 실행 기록이 함께 보는 것."""
    v, digest = c["validity"], stamped.get("model_digest")
    where = rel(Path(path))
    return next((f"{where}: {why}" for bad, why in [
        ((stamped.get("cond"), stamped.get("set")) != (cond, name), f"{cond}·{name} 기록이 아니다"),
        (stamped.get("criteria_sha256") != lf_sha256(V18_1C_CRITERIA), "실행 때의 기준 파일이 지금과 다르다"),
        (not digest or (digest == c["run"]["base_digest"]) != (cond == BASE), "모델 digest 가 없거나 조건과 맞지 않는다"),
        (meta.get("options") != OPTIONS, "생성 옵션이 다르다"),
        (any(not isinstance(e, dict) or len(e.get("warnings", ["없음"])) > v["env_warning_max"] for e in environments),
         "측정 환경 경고(또는 환경 기록 없음)"),
        (any((e or {}).get("ollama_version") != v["ollama_version"] for e in environments), f"Ollama 버전이 {v['ollama_version']} 이 아니다"),
        (bool(reloads(results)), f"재적재로 보이는 응답(OBS-005) {reloads(results)[:5]}"),
    ] if bad), None)


def contrast_problem(path: Path, c: dict, cond: str, name: str) -> str | None:
    if name == "v18" and not inside(path, out_dir(c, "v18")):
        return f"{rel(Path(path))}: v18 기록이 {c['run']['v18_out']} 밖에 있다"
    log, ds = read(path), dataset_of(name)[1]
    m, rs = log["metadata"], log["results"]
    want = [(i["id"], c["run"]["seeds"][0]) for i in targets(c, name, ds)]
    return common_problem(path, c, cond, name, m, m, [m.get("environment")], rs) or next((f"{rel(Path(path))}: {why}" for bad, why in [
        ((m.get("model"), m.get("prompt")) != (model_of(c, cond), c["run"]["prompt"]), "모델·프롬프트가 다르다"),
        (m.get("dataset_sha256") != dataset_sha256(ds), "평가셋 지문이 다르다"),
        ([(r["item_id"], r["seed"]) for r in rs] != want, "문항이 대조 대상과 다르다"),
        (sum(not r["success"] or r["verdict"] not in DISCARD_CHECK_CHOICES for r in rs) > c["validity"]["api_fail_max"],
         "호출 실패나 읽지 못한 답이 있다"),
    ] if bad), None)


def record_problem(path: Path, c: dict, cond: str, name: str, seed: int) -> str | None:
    """본 실행(또는 C0' v16 덧붙이기) 기록 하나."""
    where, r = rel(Path(path)), c["run"]
    if not Path(path).is_file():
        return f"기록이 없다: {where}"
    if name == "v18" and not inside(path, out_dir(c, "v18")):
        return f"{where}: v18 기록이 {r['v18_out']} 밖에 있다"
    log, ds = read(path), data_of(name, c)[1]
    m, rs = log["metadata"], log["results"]
    rc, model = m["run_config"], model_of(c, cond)
    overlaid = cond == BASE and name == "v16"   # 설계 의도 2
    added = [rc.get(k, {}).get("environment") for k in (("m2_overlay", "fix_overlay") if overlaid else ())]
    why = common_problem(path, c, cond, name, rc, rc.get("sft", {}), [rc.get("environment"), *added], rs)
    if why:
        return why
    stages, questions = run_config(r["prompt"]), boundary.assets_sha256(ROOT / r["boundary_questions"])
    stages |= {"method_assets_sha256": checklist.assets_sha256(r["m2"]), "critical_check_policy": checklist.spec(r["m2"])["policy"]}
    ids = [i["id"] for i in ds["items"]]
    want = Counter((i, k, seed + k - 1) for i in ids for k in range(1, r["repeat"] + 1))
    if overlaid:
        kept = (rc["m2_overlay"].get("m2"), rc["m2_overlay"].get("boundary_questions_sha256"), rc["fix_overlay"].get("policy"),
                rc["m2_overlay"].get("model_digest"), rc["fix_overlay"].get("model_digest"))
        config = kept == (r["m2"], questions, DISCARD_FIX_POLICY, r["base_digest"], r["base_digest"])
    else:
        config = (rc.get("m2"), rc.get("boundary", {}).get("questions_sha256"), rc.get("discard_fix_policy")) == (
            r["m2"], questions, DISCARD_FIX_POLICY)
    return next((f"{where}: {msg}" for bad, msg in [
        (m["models"] != [model] or {x["model"] for x in rs} != {model}, f"모델이 {model} 이 아니다"),
        (rc.get("model_details", {}).get("quantization_level") != c["validity"]["quantization"], f"양자화가 {c['validity']['quantization']} 이 아니다"),
        (rc.get("dataset_sha256") != dataset_sha256(ds), "평가셋 지문이 다르다"),
        (any(rc.get(k) != v for k, v in stages.items()), "프롬프트·체크리스트·안전장치 구성이 지금 코드와 다르다"),
        (not config or bool({"cases", "first_think", "half"} & set(rc)), "평가 기준 구성(M2 v4 + 0-a2 + 경계 질문)이 아니다"),
        (rc.get("repeat_count") != r["repeat"] or sorted(rc.get("item_ids", [])) != sorted(ids), "문항·반복 수가 다르다"),
        (Counter((x["item_id"], x["run_index"], x["seed"]) for x in rs) != want, f"응답이 문항 × {r['repeat']}회(seed {seed}부터)와 다르다"),
        (len(failures(rs)) > c["validity"]["api_fail_max"], f"호출 실패 {failures(rs)[:5]}"),
    ] if bad), None) or (overlay_problem(log, c, seed, where) if overlaid else None)


def overlay_problem(log: dict, c: dict, seed: int, where: str) -> str | None:
    """설계 의도 2 — 고치지 않은 응답은 원 기록과 글자까지 같다."""
    src, o = base_v16_source(c, seed), log["metadata"]["run_config"]["fix_overlay"]
    if o.get("source_log") != rel(src) or o.get("source_sha256") != fix_a2.fingerprints([src])[rel(src)]:
        return f"{where}: 원 기록이 {rel(src)} 가 아니다(경로·지문)"
    old, new = read(src)["results"], log["results"]
    if [a["eval_id"] for a in old] != [b["eval_id"] for b in new]:
        return f"{where}: 응답 순서가 원 기록과 다르다"
    moved = [a["eval_id"] for a, b in zip(old, new) if not b.get("discard_fixed")
             and (a["response_text"], a.get("boundary_flagged")) != (b["response_text"], b.get("boundary_flagged"))]
    return f"{where}: 고치지 않은 응답이 원 기록과 다르다 {moved[:5]}" if moved else None


def digests_problem(paths: list[Path], cond: str) -> str | None:
    """설계 의도 4 — 한 조건의 모든 기록(대조 포함)이 같은 모델이다."""
    seen = {(m.get("run_config", {}).get("sft") or m)["model_digest"] for m in (read(p)["metadata"] for p in paths)}
    return f"{cond}: 기록마다 모델 digest 가 다르다 {sorted(seen)}" if len(seen) > 1 else None


