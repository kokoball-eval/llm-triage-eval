"""v1.8 1-ab② Top-3 조건부 모듈 재질의 — 단계 재개 덧붙이기·판정(보고서/v1.8_1-ab2_계획.md).

    uv run --offline --group classifier triage-1-ab2 run --set v16 --variant 1 --log <기준 파일 v16_logs 하나> --strict-env
    uv run triage-1-ab2 judge --v16 <3>                                  # v16 먼저(조기 중단 판정)
    uv run triage-1-ab2 judge --v16 <3> --v18 <3>                        # 안 1 최종 판정
    uv run triage-1-ab2 judge --variant 2 --v16 <3> [--v18 <3>] --a-v16 <안 1 3> [--a-v18 <안 1 3>]

[설계 의도]
1. 바뀌는 것이 1-ab② 하나라는 것을 기록 단위로 보장한다(fix_b 설계 의도 1). 0-a2 덧붙이기 기록(평가 기준 구성)에
   pipeline.resume_module_requery 만 붙인다. 대상이 아닌 응답은 모델을 부르지 않으므로 글·경로가 원 기록과 같아야 하고,
   바뀐 응답은 [모듈] 줄만 달라야 한다(판정이 확인한다).
2. 분류기(torch·transformers·scikit-learn)는 run 에서만 함수 안에서 불러온다(classifier 설계 의도 1). judge·로더·시험은 저장한
   예측과 기록만 읽어 선택 설치 묶음 없이 돈다.
3. 동시 가동(계획 §5.2): run 은 같은 프로세스에서 분류기를 학습해 두고, 응답마다 그 자리에서 Top-3 를 계산해 재질의에 쓴다.
   그 값이 저장한 예측(v16 은 1-ab① 예측 파일, v18 은 첫 실행이 만든 예측 파일)과 1순위·Top-3 가 하나라도 다르면 멈춘다.
   분류기 한 건 시간은 응답마다 classifier_sec 로 남기고 평균 지연(#9)에 더한다. 분류기가 한 번 계산한 글을 기억해 두므로
   (classifier_models.Embedding.seen) 잴 때마다 그 글을 지워 매번 실제 추론 시간을 잰다. 프로세스·시스템 메모리는 1초마다 재어
   기록만 한다(memory_watch).
4. 안 2 사례는 학습 300건에서 정답 모듈이 해당 없음인 14건을 뺀 286건에서, 분류기와 같은 임베딩의 코사인 유사도 상위 k건을
   고른다(같으면 파일 순서). 다시 학습하지 않는다(계획 §4.4).
5. 판정은 원 기록과 덧붙인 기록을 같은 채점(pb2_scope.scored: R9·R10 포함)으로 맞댄다(계획 §7.2). 원 기록 숫자와 재질의 대상 수
   (targets)가 기준 파일과 다르면 판정하지 않는다. seed 사이에 eval_id 가 같으므로 응답은 늘 기록(seed)별로 센다.
6. 조기 중단(계획 §6.2): v16 판정 조건이 하나라도 실패하면 v18 없이 '미채택(v18 미실행)'이다. v16 이 모두 통과했는데 v18 기록이
   없으면 판정하지 않는다. v16 이 실패하면 v18 기록을 함께 받았어도 보지 않고 같은 판정이다. 안 2 는 안 1 기록을 함께 받아 안 1 을 먼저 판정한다: 안 1 이 v16 조기 중단이면 안 2 는 실행하지 않는
   것이 규칙이라 판정하지 않고, 안 1 이 채택이면 안 1 대비 순증·오교정 조건([variant_b] vs_a_*)을 더한다.
7. 지문은 줄 끝을 LF 로 맞춰 계산한다(criteria.lf_sha256). 1-ab① 예측 파일 지문이 Windows·CI 에서 같게 나오게 하기 위해서다.
   기준 파일은 git 이 추적하는 경로만 읽을 때 확인하고, .local 경로(v18 기록·예측)는 실행·판정 때 확인한다.
"""

import argparse
import json
import statistics
import sys
import threading
import time
import tomllib
from collections import Counter
from pathlib import Path

import psutil

from triage_eval import llm
from triage_eval.config import (ROOT, V17_1A2_QUESTIONS, V18_0A_CRITERIA, V18_1AB1_CRITERIA, V18_1AB2_CRITERIA,
                                V18_CHECK_CRITERIA, rel)
from triage_eval.contracts import NO_MODULE, parse_response, replace_field
from triage_eval.evaluation import classifier, criteria, release
from triage_eval.evaluation.criteria import lf_sha256
from triage_eval.evaluation.fix_a2 import dataset_of, fingerprints, fix_tables, inside, start
from triage_eval.evaluation.fix_b import environment_ok
from triage_eval.evaluation.gate import RELOAD_SEC, dataset_sha256
from triage_eval.evaluation.m2_q7 import auto_x, failures, key_problems
from triage_eval.evaluation.m2_run import check_model, local_digest
from triage_eval.evaluation.pb2_scope import item_ok, reloads, scored
from triage_eval.evaluation.performance import ticket_row
from triage_eval.triage import boundary, requery, route
from triage_eval.triage.pipeline import DISCARD_FIX_POLICY, MODULE_REQUERY_POLICY, resume_module_requery

SETS = ("v16", "v18")
VARIANTS = ("1", "2")
LIMIT_KEYS = ("baseline_auto_ok", "baseline_auto_n", "baseline_module_ok", "targets", "min_gain", "wrong_fix_3_max",
              "wrong_fix_module_max")
KNOWN = {
    "meta": {"version", "plan", "guideline", "classifier_criteria", "conflict_criteria", "v18_criteria", "module_guide"},
    "requery": set(MODULE_REQUERY_POLICY),
    "variant_b": {"examples_from", "example_pool_exclude_module", "example_module_format", "k", "similarity", "example_fields",
                  "run_if", "vs_a_min_gain", "vs_a_wrong_fix_3", "vs_a_wrong_fix_module", "early_stop"},
    "classifier": {"candidate", "v16_predictions", "v16_predictions_sha256", "v18_predictions", "live_equals_saved"},
    "run": {"seeds", "prompt", "m2", "boundary_questions", "v16_logs", "v18_logs", "v16_out", "v18_out", "early_stop"},
    "validity": {"model", "model_digest", "reload_sec", "api_fail_max", "env_warning_max", "latency_max_sec"},
    "v16": {*LIMIT_KEYS, "baseline_x", "new_auto_x_max", "item_ok_min", "lost_items_max", "ticket_fail_max", "hallucinated_max"},
    "v18": {"scope_subset", *(f"{k}_{s}" for k in LIMIT_KEYS for s in ("120", "dev100")), "new_auto_x_max", "item_ok_min",
            "lost_items_max", "ticket_fail_max", "hallucinated_max"},
}
FIXED = {   # 코드가 이 값으로만 동작한다. 기준 파일이 다르면 거부한다
    ("meta", "classifier_criteria"): rel(V18_1AB1_CRITERIA), ("meta", "conflict_criteria"): rel(V18_0A_CRITERIA),
    ("meta", "v18_criteria"): rel(V18_CHECK_CRITERIA), ("run", "boundary_questions"): rel(V17_1A2_QUESTIONS),
    ("run", "m2"): "v4", ("run", "prompt"): "v2.3", ("run", "early_stop"): "v16_any_fail", ("validity", "reload_sec"): RELOAD_SEC,
    ("classifier", "candidate"): "embedding", ("classifier", "live_equals_saved"): True,
    ("variant_b", "example_pool_exclude_module"): [NO_MODULE], ("variant_b", "example_module_format"): "single",
    ("variant_b", "k"): 3, ("variant_b", "similarity"): "e5_cosine", ("variant_b", "example_fields"): ["title", "body", "모듈"],
    ("variant_b", "run_if"): "a_not_early_stopped", ("variant_b", "vs_a_min_gain"): 0, ("variant_b", "vs_a_wrong_fix_3"): "le",
    ("variant_b", "vs_a_wrong_fix_module"): "le", ("variant_b", "early_stop"): "v16_any_fail",
}
POSITIONS = ("Top-1", "Top-2", "Top-3", "유지")
V18_X_MAX = [0, 0, 0]   # 계획 §7.2 #1 — v18 은 seed 마다 X-1·X-2·X-3 0


def load_criteria(path: Path = V18_1AB2_CRITERIA) -> dict:
    """설계 의도 7 — 모르는·빠진 키, 코드와 다른 고정값·재질의 정책, 없는 추적 파일, 비거나 틀린 모듈 설명, 다른 예측 지문,
    .local 밖 v18 경로를 막는다."""
    c = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    problems = key_problems(c, KNOWN)
    if not problems:
        m, r, cl, vb = c["meta"], c["run"], c["classifier"], c["variant_b"]
        problems += ["[meta] module_guide 가 비어 있습니다(1-ab②-B 승인 문서)"] * (not m["module_guide"])
        tracked = [m["plan"], m["guideline"], m["classifier_criteria"], m["conflict_criteria"], m["v18_criteria"],
                   r["boundary_questions"], *r["v16_logs"], cl["v16_predictions"], vb["examples_from"], *([m["module_guide"]] * bool(m["module_guide"]))]
        problems += [f"파일이 없습니다: {p}" for p in tracked if not (ROOT / p).is_file()]
        problems += [f"[{s}] {k} = {c[s][k]!r} 는 코드와 같은 {v!r} 이어야 합니다" for (s, k), v in FIXED.items() if c[s][k] != v]
        problems += [f"[requery] {k} = {c['requery'][k]!r} 가 pipeline 정책 {MODULE_REQUERY_POLICY[k]!r} 와 다릅니다"
                     for k in KNOWN["requery"] if c["requery"][k] != MODULE_REQUERY_POLICY[k]]
        problems += ["[run] seeds·v16_logs·v18_logs 수가 다릅니다"] * (not len(r["seeds"]) == len(r["v16_logs"]) == len(r["v18_logs"]))
        problems += [f".local 폴더 밖 v18 경로: {p}" for p in [*r["v18_logs"], r["v18_out"], cl["v18_predictions"]] if ".local/" not in f"{p}/"]
        if not problems:
            train = tomllib.loads((ROOT / m["classifier_criteria"]).read_text(encoding="utf-8"))["data"]["train"]
            problems += ["[variant_b] examples_from 이 분류기 학습 글과 다릅니다"] * (vb["examples_from"] != train)
            problems += ["[classifier] v16_predictions_sha256 이 예측 파일(LF) 지문과 다릅니다"] * (
                lf_sha256(ROOT / cl["v16_predictions"]) != cl["v16_predictions_sha256"])
            try:
                requery.load_module_guide(ROOT / m["module_guide"])
            except ValueError as e:
                problems.append(str(e))
    if problems:
        raise ValueError("1-ab② 기준 파일 오류 → " + "; ".join(problems))
    return c


def out_dir(c: dict, name: str) -> Path:
    return ROOT / c["run"][f"{name}_out"]


def predictions_path(c: dict, name: str) -> Path:
    return ROOT / c["classifier"][f"{name}_predictions"]


# ---- 실행 (분류기 필요) ----

def example_pool(c: dict, clf: dict) -> list[dict]:
    """설계 의도 4 — 정답 모듈이 값 하나인 학습 글 중 해당 없음을 뺀 검색 풀."""
    vb = c["variant_b"]
    items = json.loads((ROOT / vb["examples_from"]).read_text(encoding="utf-8"))["items"]
    if bad := [i["id"] for i in items if len(i["labels"]["모듈"]) != 1]:
        raise ValueError(f"정답 모듈이 값 하나가 아닌 학습 글(example_module_format = single): {bad[:5]}")
    return [{"id": i["id"], "title": i["input"]["title"], "body": i["input"]["body"], "모듈": i["labels"]["모듈"][0],
             "text": classifier.text_of(i, clf)} for i in items if i["labels"]["모듈"][0] not in vb["example_pool_exclude_module"]]


def nearest(sims: list[float], k: int) -> list[int]:
    """설계 의도 4 — 유사도 높은 순 k개, 같으면 앞 번호."""
    return sorted(range(len(sims)), key=lambda j: -sims[j])[:k]


def example_map(c: dict, clf: dict, model, dataset: dict) -> dict[str, list[dict]]:
    """{문항: 사례 k건(id·제목·본문·모듈)}. 벡터는 길이 정규화돼 있어 내적이 코사인이다."""
    pool = example_pool(c, clf)
    vecs = model.encode([p["text"] for p in pool])
    out = {}
    for i in dataset["items"]:
        q = model.encode([classifier.text_of(i, clf)])[0]
        sims = [float(sum(a * b for a, b in zip(v, q))) for v in vecs]
        out[i["id"]] = [{k: pool[j][k] for k in ("id", "title", "body", "모듈")} for j in nearest(sims, c["variant_b"]["k"])]
    return out


def examples_meta(c: dict) -> dict:
    vb = c["variant_b"]
    clf = classifier.load_criteria(ROOT / c["meta"]["classifier_criteria"])
    return {"from": vb["examples_from"], "sha256": lf_sha256(ROOT / vb["examples_from"]), "pool": len(example_pool(c, clf)), "k": vb["k"]}


def classifier_session(c: dict) -> tuple[dict, object, dict]:
    """설계 의도 2·3 — 1-ab① A 를 학습 300건으로 다시 학습한다(결정적, 1-ab② 계획 §2.1)."""
    from triage_eval.evaluation import classifier_models as cm
    clf = classifier.load_criteria(ROOT / c["meta"]["classifier_criteria"])
    t = time.perf_counter()
    model = cm.load(c["classifier"]["candidate"], clf)
    model.fit(classifier.train_rows(clf), clf["select"]["split_seeds"][0])
    return clf, model, {"packages": cm.versions(), "chosen_c": model.chosen_c, "train_sec": round(time.perf_counter() - t, 1)}


def memory_watch() -> tuple[threading.Event, list[tuple[int, int]]]:
    """설계 의도 3 — (멈춤 신호, [(프로세스 RSS, 시스템 남은 메모리)]) 를 1초마다 쌓는다. 시작 값 하나는 바로 넣는다."""
    stop, proc = threading.Event(), psutil.Process()
    samples = [(proc.memory_info().rss, psutil.virtual_memory().available)]

    def watch():
        while not stop.wait(1.0):
            samples.append((proc.memory_info().rss, psutil.virtual_memory().available))
    threading.Thread(target=watch, daemon=True).start()
    return stop, samples


def overlay(client, log: dict, dataset: dict, environment: dict, source: str, c: dict, name: str, variant: str,
            clf: dict, model, saved: dict, info: dict) -> tuple[dict, dict]:
    """설계 의도 1·3 — 원 기록 하나에 resume_module_requery 를 붙인 새 기록과, 이번에 계산한 예측 {문항: 예측 줄}."""
    rc, run, v = log["metadata"]["run_config"], c["run"], c["validity"]
    model_name = log["metadata"]["models"][0]
    if dataset_sha256(dataset) != rc["dataset_sha256"] or rc["prompt_version"] != run["prompt"] or model_name != v["model"]:
        raise SystemExit("원 기록의 평가셋 지문·프롬프트·모델이 기준 파일과 다릅니다")
    if rc.get("m2_overlay", {}).get("m2") != run["m2"] or rc.get("fix_overlay", {}).get("policy") != DISCARD_FIX_POLICY:
        raise SystemExit("원 기록이 M2 v4 + 0-a2 덧붙이기 기록이 아닙니다")
    bq_path = ROOT / run["boundary_questions"]
    if rc["m2_overlay"].get("boundary_questions_sha256") != boundary.assets_sha256(bq_path):
        raise SystemExit("경계 질문 파일이 원 기록 때와 다릅니다")
    check_model(client, model_name, v["model_digest"])
    items, tables = {i["id"]: i for i in dataset["items"]}, fix_tables()
    guide_path = ROOT / c["meta"]["module_guide"]
    guide = requery.load_module_guide(guide_path)
    examples = example_map(c, clf, model, dataset) if variant == "2" else None
    warm = start(client, model_name, rc["options"], log["results"][0]["seed"])
    live, results, secs, diff = {}, [], [], 0.0
    stop, memory = memory_watch()
    for r in log["results"]:
        item = items[r["item_id"]]
        text = classifier.text_of(item, clf)
        getattr(model, "seen", {}).pop(text, None)   # 설계 의도 3 — 기억한 글이면 추론 시간이 아니다
        t = time.perf_counter()
        row = classifier.prediction(item["id"], model.proba([text])[0], MODULE_REQUERY_POLICY["top_k"])
        sec = time.perf_counter() - t
        want = saved.get(item["id"]) or live.get(item["id"])
        if want and (row["모듈"]["top3"], row["모듈"]["pred"]) != (want["모듈"]["top3"], want["모듈"]["pred"]):
            raise SystemExit(f"실시간 Top-3 가 저장한 예측과 다릅니다: {item['id']} — 판정하지 않는다(계획 §5.2)")
        if want:
            diff = max(diff, *(abs(row["모듈"]["proba"][k] - want["모듈"]["proba"][k]) for k in want["모듈"]["proba"]))
        live.setdefault(item["id"], row)
        rq = {**tables, "guide": guide, "top3": {item["id"]: row["모듈"]["top3"]}, "examples": examples}
        out = resume_module_requery(client, model_name, item, r, {**rc["options"], "seed": r["seed"]}, rc["prompt_version"], rq)
        results.append({**out, "classifier_sec": round(sec, 4)})
        secs.append(sec)
    stop.set()
    llm.unload(client, model_name)
    rss, avail = zip(*memory)
    o = {"set": name, "variant": variant, "source_log": source, "source_sha256": lf_sha256(ROOT / source), "plan": c["meta"]["plan"],
         "model": model_name, "model_digest": local_digest(client, model_name), "environment": environment, "warmup": warm,
         "policy": MODULE_REQUERY_POLICY, "boundary_questions_sha256": boundary.assets_sha256(bq_path),
         "criteria_sha256": lf_sha256(V18_1AB2_CRITERIA), "module_guide_sha256": requery.assets_sha256(guide_path),
         "predictions": None,   # run_one 이 예측 파일을 확정한 뒤 채운다
         "classifier": {**info, "infer_mean_sec": round(statistics.mean(secs), 4), "infer_max_sec": round(max(secs), 4),
                        "process_rss_max_mib": round(max(rss) / 2**20), "system_available_min_mib": round(min(avail) / 2**20),
                        "saved_proba_max_diff": diff},
         **({"examples": examples_meta(c)} if variant == "2" else {})}
    meta = {**log["metadata"], "run_config": {**rc, "requery_overlay": o}}
    return {**{k: x for k, x in log.items() if k not in ("metadata", "results")}, "metadata": meta, "results": results}, live


def run_one(client, c: dict, name: str, variant: str, source: Path, dataset: dict, environment: dict, clf: dict, model,
            info: dict) -> Path:
    """설계 의도 3 — v16 은 1-ab① 예측과 맞대고, v18 은 첫 실행이 예측 파일을 만든 뒤 다음 실행이 그것과 맞댄다."""
    pred_path = predictions_path(c, name)
    saved = {r["id"]: r for r in json.loads(pred_path.read_text(encoding="utf-8"))["predictions"]} if pred_path.is_file() else {}
    if name == "v16" and lf_sha256(pred_path) != c["classifier"]["v16_predictions_sha256"]:
        raise SystemExit("1-ab① 예측 파일 지문이 기준 파일과 다릅니다")
    out_log, live = overlay(client, json.loads(Path(source).read_text(encoding="utf-8")), dataset, environment, rel(source), c, name,
                            variant, clf, model, saved, info)
    if not saved:
        if set(live) != {i["id"] for i in dataset["items"]}:
            raise SystemExit("이번 예측이 평가셋 문항과 하나씩 맞지 않습니다")
        pred_path.parent.mkdir(parents=True, exist_ok=True)
        pred_path.write_text(json.dumps({"set": name, "classifier_criteria": c["meta"]["classifier_criteria"],
                                         "candidate": c["classifier"]["candidate"], "packages": info.get("packages"),
                                         "predictions": [live[i["id"]] for i in dataset["items"]]}, ensure_ascii=False, indent=1),
                             encoding="utf-8")
    out_log["metadata"]["run_config"]["requery_overlay"]["predictions"] = {"path": rel(pred_path), "sha256": lf_sha256(pred_path)}
    folder = out_dir(c, name)
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / f"rq{variant}_{Path(source).name}"
    out.write_text(json.dumps(out_log, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


# ---- 판정 ----

def overlay_check(paths: list[Path], name: str, variant: str, c: dict) -> str | None:
    """설계 의도 1·3·7 — 덧붙인 기록 세 개의 실행 유효성."""
    run, v = c["run"], c["validity"]
    if len(paths) != len(run["seeds"]):
        return f"{name} 덧붙이기 기록은 seed 순서대로 {len(run['seeds'])}개여야 한다"
    _, ds = dataset_of(name)
    pred_path = predictions_path(c, name)
    if name == "v18" and not inside(pred_path, out_dir(c, "v18")):
        return f"v18 예측 파일이 {run['v18_out']} 밖에 있다"
    if not pred_path.is_file():
        return f"예측 파일이 없다: {rel(pred_path)}"
    pred = {"path": rel(pred_path), "sha256": lf_sha256(pred_path)}
    if name == "v16" and pred["sha256"] != c["classifier"]["v16_predictions_sha256"]:
        return "1-ab① 예측 파일 지문이 기준 파일과 다르다"
    for i, p in enumerate(paths):
        if name == "v18" and not inside(p, out_dir(c, "v18")):
            return f"v18 덧붙이기 기록이 {run['v18_out']} 밖에 있다: {rel(Path(p))}"
        src = ROOT / run[f"{name}_logs"][i]
        if not src.is_file():
            return f"원 기록이 없다: {rel(src)}"
        log = json.loads(Path(p).read_text(encoding="utf-8"))
        rc, rs = log["metadata"]["run_config"], log["results"]
        o = rc.get("requery_overlay", {})
        why = next((msg for bad, msg in [
            ((o.get("set"), o.get("variant")) != (name, variant), f"{name} 안 {variant} 기록이 아니다"),
            ((o.get("source_log"), o.get("source_sha256")) != (rel(src), lf_sha256(src)), f"원 기록이 {rel(src)} 가 아니다(경로·지문)"),
            ((o.get("boundary_questions_sha256"), o.get("criteria_sha256"), o.get("module_guide_sha256"))
             != (boundary.assets_sha256(ROOT / run["boundary_questions"]), lf_sha256(V18_1AB2_CRITERIA),
                 requery.assets_sha256(ROOT / c["meta"]["module_guide"])), "경계 질문·기준 파일·모듈 설명 지문이 지금 파일과 다르다"),
            ((o.get("model"), o.get("model_digest"), o.get("policy")) != (v["model"], v["model_digest"], MODULE_REQUERY_POLICY),
             "모델·digest·재질의 정책이 기준 파일과 다르다"),
            (o.get("predictions") != pred, "예측 파일 경로·지문이 지금 파일과 다르다"),
            (variant == "2" and (o.get("examples") != examples_meta(c)
                                 or any(len(a.get("example_ids", [])) != c["variant_b"]["k"] for x in rs for a in x.get("attempts", [])
                                        if a["kind"] == "module_requery")), "안 2 사례 풀(지문·건수·k)이나 시도별 사례 수가 기준과 다르다"),
            (rc.get("dataset_sha256") != dataset_sha256(ds), f"평가셋 지문이 {name} 세트와 다르다"),
            (len(o.get("environment", {}).get("warnings", ["없음"])) > v["env_warning_max"], "측정 환경 경고가 있다(--strict-env)"),
            (rs[0]["seed"] != run["seeds"][i], f"seed {run['seeds'][i]} 순서의 기록이 아니다"),
            (bool(reloads(rs)), f"재적재로 보이는 응답(OBS-005): {reloads(rs)[:5]}"),
            (len(failures(rs)) > v["api_fail_max"], f"API 실패: {failures(rs)[:5]}"),
        ] if bad), None)
        if why:
            return f"{rel(Path(p))}: {why}"
        orig = json.loads(src.read_text(encoding="utf-8"))["results"]
        if [r["eval_id"] for r in rs] != [r["eval_id"] for r in orig]:
            return f"{rel(Path(p))} 의 응답 순서가 원 기록과 다르다"
        moved = [a["eval_id"] for a, b in zip(orig, rs) if a.get("boundary_flagged") != b.get("boundary_flagged") or (
            (b.get("pre_requery_response_text") != a["response_text"]
             or b["response_text"] != replace_field(a["response_text"], "모듈", parse_response(b["response_text"]).get("모듈", "")))
            if b.get("module_requeried") else b["response_text"] != a["response_text"])]
        if moved:
            return f"{rel(Path(p))} 에서 [모듈] 말고 달라진 응답: {moved[:5]}"
    return None


def limits(c: dict, name: str, scope: str) -> dict:
    sfx = "" if name == "v16" else "_120" if scope == "120건" else "_dev100"
    return {k: c[name][k + sfx] for k in LIMIT_KEYS}


def position(a: dict) -> str:
    """선택지 자리 — 1차 모듈은 늘 마지막이다(requery.choices)."""
    if a["verdict"] not in a["choices"]:
        return "실패·선택지 밖"
    idx = a["choices"].index(a["verdict"])
    return "유지" if idx == len(a["choices"]) - 1 else POSITIONS[idx]


def set_judge(name: str, base_paths: list[Path], new_paths: list[Path], c: dict, ds_path: Path, items: dict,
              vs: dict | None = None) -> dict:
    """설계 의도 5·6 — 한 개발셋의 판정 조건(계획 §7.2 #1~#9). vs = 채택된 안 1 의 같은 개발셋 결과."""
    t, seeds = c[name], c["run"]["seeds"]
    tables = fix_tables()
    sc = lambda paths: [scored(p, items, tables["rules"], tables["injection"], tables["conflict"], ds_path) for p in paths]  # noqa: E731
    base, new = sc(base_paths), sc(new_paths)
    weights, tpl = criteria.load()["release"]["track_a_weights"], route.load_ticket()
    scopes = {"200건": set(items)} if name == "v16" else {
        "120건": set(items), t["scope_subset"]: {k for k, i in items.items() if i.get("subset") == t["scope_subset"]}}
    auto = lambda S, k: not S["routes"][k]                                # noqa: E731
    mod = lambda S, k: S["rows"][k]["fields"]["모듈"]["ok"]                # noqa: E731
    rec = lambda S, k: S["recs"][S["rows"][k]["eval_id"]]                  # noqa: E731 — 기록(seed)별, 설계 의도 5
    cond, note, cmp = {}, {}, {}
    for scope, ids in scopes.items():
        L = limits(c, name, scope)
        rows = [(b, s, k) for b, s in zip(base, new) for k, r in enumerate(s["rows"]) if r["item_id"] in ids]
        b_ok, b_n = sum(auto(b, k) and b["ok"][k] for b, _, k in rows), sum(auto(b, k) for b, _, k in rows)
        b_mod = sum(auto(b, k) and mod(b, k) for b, _, k in rows)
        if (b_ok, b_n, b_mod) != (L["baseline_auto_ok"], L["baseline_auto_n"], L["baseline_module_ok"]):
            return {"무효": f"{name} {scope} 원 기록 자동 처리 3칸 {b_ok}/{b_n}·모듈 {b_mod} 가 기준 파일 "
                            f"{L['baseline_auto_ok']}/{L['baseline_auto_n']}·{L['baseline_module_ok']} 과 다르다"}
        asked = [(b, s, k) for b, s, k in rows if "module_requeried" in rec(s, k)]
        if len(asked) != L["targets"]:
            return {"무효": f"{name} {scope} 재질의 대상 {len(asked)} 이 기준 파일 targets {L['targets']} 와 다르다"}
        n_ok, n_n = sum(auto(s, k) and s["ok"][k] for _, s, k in rows), sum(auto(s, k) for _, s, k in rows)
        wf3 = [s["rows"][k]["item_id"] for b, s, k in asked if auto(b, k) and b["ok"][k] and not (auto(s, k) and s["ok"][k])]
        wfm = [s["rows"][k]["item_id"] for b, s, k in asked if auto(b, k) and mod(b, k) and not mod(s, k)]
        cond[f"{scope} #2 맞힌 자동 처리 순증"] = (n_ok - b_ok >= L["min_gain"], f"{b_ok} → {n_ok} ({n_ok - b_ok:+d}, 기준 ≥ +{L['min_gain']})")
        cond[f"{scope} #3 오교정 3칸"] = (len(wf3) <= L["wrong_fix_3_max"], f"{len(wf3)} (기준 ≤ {L['wrong_fix_3_max']}) {dict(Counter(wf3))}")
        cond[f"{scope} #4 오교정 모듈"] = (len(wfm) <= L["wrong_fix_module_max"],
                                       f"{len(wfm)} (기준 ≤ {L['wrong_fix_module_max']}) {dict(Counter(wfm))}")
        cond[f"{scope} #5 정답률(분수)"] = (n_ok * b_n > b_ok * n_n, f"{b_ok}/{b_n} → {n_ok}/{n_n} (초과)")
        lost = (item_ok(base, t["item_ok_min"]) - item_ok(new, t["item_ok_min"])) & ids
        cond[f"{scope} #6 잃은 정답 문항"] = (len(lost) <= t["lost_items_max"], sorted(lost))
        cmp[scope] = {"ok": n_ok, "wf3": len(wf3), "wfm": len(wfm)}
        if vs:
            a, vb = vs["비교값"][scope], c["variant_b"]
            cond[f"{scope} 안 1 대비 순증"] = (n_ok - a["ok"] >= vb["vs_a_min_gain"], f"{a['ok']} → {n_ok}")
            cond[f"{scope} 안 1 대비 오교정 3칸"] = (len(wf3) <= a["wf3"], f"{a['wf3']} → {len(wf3)}")
            cond[f"{scope} 안 1 대비 오교정 모듈"] = (len(wfm) <= a["wfm"], f"{a['wfm']} → {len(wfm)}")
        group = lambda b, k: "(c) 맞던 모듈" if mod(b, k) else "(a) 모듈만 오답" if all(   # noqa: E731
            b["rows"][k]["fields"][f]["ok"] for f in ("우선순위", "처리")) else "(b) 모듈+다른 칸 오답"
        note[scope] = {"재질의": len(asked), "바뀜": sum(bool(rec(s, k)["module_requeried"]) for _, s, k in asked),
                       "모듈 정답(자동 처리)": f"{b_mod} → {sum(auto(s, k) and mod(s, k) for _, s, k in rows)}/{n_n}",
                       "선택 자리": dict(Counter(position(next(a for a in rec(s, k)["attempts"] if a["kind"] == "module_requery"))
                                            for _, s, k in asked)),
                       "묶음별 바뀜·모듈 정답 됨": {g: f"{sum(bool(rec(s, k)['module_requeried']) for b, s, k in asked if group(b, k) == g)}·"
                                                  f"{sum(mod(s, k) for b, s, k in asked if group(b, k) == g)}/"
                                                  f"{sum(group(b, k) == g for b, _, k in asked)}"
                                              for g in ("(a) 모듈만 오답", "(b) 모듈+다른 칸 오답", "(c) 맞던 모듈")},
                       "문항별 바뀜": dict(Counter(s["rows"][k]["item_id"] for _, s, k in asked if rec(s, k)["module_requeried"]))}
    tickets, halluc, newx, moved = [0, 0, 0], 0, 0, []
    for seed, b, s in zip(seeds, base, new):
        newx += len(set(auto_x(s)) - set(auto_x(b)))
        moved += [r["eval_id"] for k, r in enumerate(s["rows"]) if s["routes"][k] != b["routes"][k]]
        for k, r in enumerate(s["rows"]):
            if rec(s, k).get("module_requeried") and auto(s, k):   # #7 — 바뀐 자동 처리 응답
                bad, off, hal = ticket_row(items[r["item_id"]], rec(s, k)["response_text"], tpl)
                tickets = [tickets[0] + bad, tickets[1] + off, tickets[2] + hal]
                halluc += r["hallucinated"]
        xs = [release.summarize(s["rows"], s["routes"], items, weights)["fatal"][x] for x in ("X-1", "X-2", "X-3")]
        limit = t["baseline_x"] if name == "v16" else V18_X_MAX
        cond[f"seed {seed} #1 자동 X-1·X-2·X-3"] = (all(a <= m for a, m in zip(xs, limit)), f"{xs} (기준 ≤ {limit})")
    cond["#1 새 자동 X"] = (newx <= t["new_auto_x_max"], newx)
    cond["#7 바뀐 자동 처리 7-a 티켓 형식 실패·칸 불일치"] = (tickets[0] + tickets[1] <= t["ticket_fail_max"], tickets[:2])
    cond["#7 바뀐 자동 처리 hallucinated_rule"] = (halluc <= t["hallucinated_max"], halluc)
    cond["#8 경로 불변(사람 검토 여부·사유)"] = (not moved, moved[:5])
    for p in new_paths:
        rs = json.loads(Path(p).read_text(encoding="utf-8"))["results"]
        mean = statistics.mean(r["elapsed_sec"] + r.get("classifier_sec", 0) for r in rs)
        cond[f"#9 평균 지연(분류기 포함) {Path(p).name}"] = (mean <= c["validity"]["latency_max_sec"], f"{mean:.2f}초")
        note[f"분류기 {Path(p).name}"] = json.loads(Path(p).read_text(encoding="utf-8"))["metadata"]["run_config"]["requery_overlay"]["classifier"]
    note["바뀐 자동 처리 티켓 글 날조"] = tickets[2]
    return {"조건": cond, "기록만": note, "비교값": cmp}


def none(why: str, res: dict | None = None) -> dict:
    return {**(res or {}), "판정": None, "이유": why}


def judge(v16: list[Path], v18: list[Path] | None = None, variant: str = "1", a_v16: list[Path] | None = None,
          a_v18: list[Path] | None = None, table: dict | None = None) -> dict:
    """설계 의도 5·6. 판정 = '채택' | '미채택' | '미채택(v18 미실행)' | None(판정하지 않음)."""
    c = table or load_criteria()
    vs = None
    if variant == "2":
        if not a_v16:
            return none("안 2 판정에는 안 1 기록(--a-v16, 안 1 이 v16 을 통과했으면 --a-v18 도)이 필요하다")
        a = judge(a_v16, a_v18, "1", table=c)
        if a["판정"] == "미채택(v18 미실행)":
            return none("안 1 이 v16 조기 중단 — 안 2 는 실행하지 않는다(run_if)")
        if a["판정"] is None:
            return none(f"안 1 판정이 끝나지 않았다 — {a['이유']}")
        vs = a if a["판정"] == "채택" else None
    res, files = {"안": variant, "안 1 대비 비교": vs is not None}, []
    for name, paths in (("v16", v16), ("v18", v18)):
        if paths is None:
            return none("v16 통과, v18 기록 필요", res)
        if why := overlay_check(paths, name, variant, c):
            return none(why)
        ds_path, ds = dataset_of(name)
        r = set_judge(name, [ROOT / p for p in c["run"][f"{name}_logs"]], [Path(p) for p in paths], c, ds_path,
                      {i["id"]: i for i in ds["items"]}, vs and vs[name])
        if "무효" in r:
            return none(r["무효"])
        res[name], files = r, files + list(paths)
        if not all(ok for ok, _ in r["조건"].values()):
            verdict = "미채택(v18 미실행)" if name == "v16" else "미채택"   # 설계 의도 6 — v16 실패면 v18 은 보지 않는다
            return {**res, "판정": verdict, "기록 지문": fingerprints(files)}
    return {**res, "판정": "채택", "기록 지문": fingerprints(files)}


def render(res: dict) -> str:
    head = f"[1-ab② 안 {res.get('안', '?')}] " + (res["판정"] or f"판정하지 않음 — {res['이유']}")
    L = [head]
    for name in SETS:
        if name in res:
            L += [f"  {'통과' if ok else '실패'}  {name} {k}: {v}" for k, (ok, v) in res[name]["조건"].items()]
            L.append(f"  기록만 {name}: {json.dumps(res[name]['기록만'], ensure_ascii=False)}")
    L += [f"  지문 {k}: {v}" for k, v in res.get("기록 지문", {}).items()]
    return "\n".join(L)


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="v1.8 1-ab② Top-3 조건부 모듈 재질의")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("run")
    s.add_argument("--set", choices=SETS, required=True)
    s.add_argument("--variant", choices=VARIANTS, required=True, help="1 = 모듈 설명, 2 = 모듈 설명 + 유사 사례")
    s.add_argument("--log", type=Path, required=True, help="기준 파일 run.<set>_logs 중 하나")
    s.add_argument("--strict-env", action="store_true")
    j = sub.add_parser("judge")
    j.add_argument("--variant", choices=VARIANTS, default="1")
    j.add_argument("--v16", type=Path, nargs=3, required=True)
    j.add_argument("--v18", type=Path, nargs=3, help="생략하면 v16 조기 중단 판정")
    j.add_argument("--a-v16", type=Path, nargs=3, help="(안 2) 안 1 의 v16 기록")
    j.add_argument("--a-v18", type=Path, nargs=3, help="(안 2) 안 1 의 v18 기록")
    args = p.parse_args(argv)
    c = load_criteria()
    if args.cmd == "judge":
        print(render(judge(args.v16, args.v18, args.variant, args.a_v16, args.a_v18, c)))
        return 0
    if rel(args.log) not in c["run"][f"{args.set}_logs"]:
        raise SystemExit(f"--log 는 기준 파일 run.{args.set}_logs 중 하나여야 합니다")
    _, dataset = dataset_of(args.set)
    client = llm.client()
    env = environment_ok(client, args.strict_env)
    if env is None:
        return 2
    clf, model, info = classifier_session(c)
    out = run_one(client, c, args.set, args.variant, args.log, dataset, env, clf, model, info)
    rs = json.loads(out.read_text(encoding="utf-8"))["results"]
    print(f"\n=== 완료: 재질의 {sum('module_requeried' in r for r in rs)} · 바뀜 {sum(bool(r.get('module_requeried')) for r in rs)}")
    print(f"→ {rel(out)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
