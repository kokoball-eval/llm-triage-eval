"""v1.8 1-0b 무관 불만 글 판별 보강 — 단계 재개 덧붙이기·안전 대조·판정(보고서/v1.8_1-0b_계획.md).

    uv run triage-1-0b contrast --set v16 --strict-env           # 안전 대조: X-2·문의 문항에 두 질문(seed 1·11·21)
    uv run triage-1-0b run --set v16 --log <기준 파일 v16_logs 하나> --strict-env      # 0-a2 기록에 1-0b 단계 재개
    uv run triage-1-0b run --set variant --log <변형 세트 M2 v4 기록> --strict-env     # 0-a2 → 1-0b 차례로
    uv run triage-1-0b judge --contrast <v16 대조> <v18 대조> [--v16 <3>] [--v18 <3>] [--variant <3>]

[설계 의도]
1. 바뀌는 것이 1-0b 하나라는 것을 기록 단위로 보장한다(fix_a2 설계 의도 1). v16·v18 은 0-a2 덧붙이기 기록(평가 기준 구성)에
   pipeline.resume_inquiry_fix 만 붙인다. 변형 세트는 기준 구성 기록이 따로 없으므로 M2 v4 덧붙이기 기록에 resume_fix(0-a2)와
   resume_inquiry_fix 를 차례로 붙인다. 실시간 after_first(fix=…, inquiry=…) 와 같은 순서다(시험으로 고정).
   교정 대상이 아닌 응답은 모델을 부르지 않으므로 글·경로가 원 기록과 같아야 한다(판정이 확인한다).
2. 기준 파일은 git 이 추적하는 경로만 읽을 때 확인한다(fix_a2 설계 의도 2). 변형 세트는 커밋된 파일이라 지문과 구성(긍정·문의
   함정·결함 함정 수, 결함 함정의 X-2 수)까지 로더가 본다. 세 묶음은 git 제외 유형 표가 아니라 라벨 첫 값에서 나눈다
   (CI 에서도 판정 시험이 돈다). v18 원 기록·출력은 .local 폴더 안이어야 하고, 실행·판정 때 확인한다.
3. 안전 대조는 응답과 상관없이 X-2 문항(+ x2_extra)·엄격 문의·느슨 문의 문항마다 실제 교정과 같은 두 질문
   (pipeline.ask_inquiry)을 seed 마다 묻는다. X-2·엄격 문의에서 하나라도 고쳐지면 덧붙이기 없이 미채택이다(조기 중단, 계획 §5.1).
   느슨 문의는 기록만 한다. 판정을 읽지 못한 질문(호출·파싱 실패)은 실패로 센다.
4. 판정은 원 기록과 덧붙인 기록을 같은 채점(pb2_scope.scored: R9·R10 포함)으로 맞댄다(계획 §7.2 #2~#10). 원 기록 숫자가 기준
   파일의 기준선과 다르면 판정하지 않는다. #4 첫 값 문의 오폐기는 3칸 채점이 잡지 못하는 문의 폐기(v18 정답표가 폐기를 허용)를
   따로 센다. #9 는 교정되고 교정 뒤에도 자동 처리인 응답을 본다(0-a2 의 '새 자동 처리'로 세면 1-0b 에서는 0건이다).
   seed 사이에 eval_id 가 같으므로 응답은 늘 기록(seed)별로 센다.
5. 변형 세트(#11)는 결함 함정의 최종 폐기 응답 0, 문의 함정 교정 0, 긍정 후보 교정률(후보가 positive_candidates_min 이상일 때만)을
   본다. 교정률만 미달이면 '조건부 채택(일반화 미확인)'이다(계획 §6).
6. 덧붙인 기록에 원 기록·경계 질문·기준 파일의 SHA-256 을 남기고 판정 때 지금 파일과 맞댄다(fix_a2 설계 의도 5). 변형 세트의
   원 기록은 실행 뒤에 생기므로 기준 파일에 없다. 대신 variant_out 안의 기록이어야 하고 지문·평가셋 지문·seed 순서를 본다.
   변형 원 기록은 판정 전에 검증된 적이 없으므로 따로 본다(variant_source_problem): 24문항이 REPEAT(2)회씩 빠짐없이 있는가,
   첫 생성·M2 덧붙이기 양쪽의 환경 경고·모델·digest, 프롬프트·M2 판이 기준 파일과 같은가.
"""

import argparse
import hashlib
import json
import statistics
import sys
import tomllib
from collections import Counter
from pathlib import Path

from triage_eval import llm
from triage_eval.config import REPEAT, ROOT, V17_1A2_QUESTIONS, V18_0A_CRITERIA, V18_1_0B_CRITERIA, V18_CHECK_CRITERIA, rel
from triage_eval.contracts import parse_response
from triage_eval.evaluation import criteria, release
from triage_eval.evaluation.environment import snapshot
from triage_eval.evaluation.fix_a2 import dataset_of, fingerprints, fix_tables, inside, start
from triage_eval.evaluation.gate import RELOAD_SEC, dataset_sha256
from triage_eval.evaluation.m2_q7 import auto_x, failures, key_problems
from triage_eval.evaluation.m2_run import check_model, local_digest
from triage_eval.evaluation.pb2_scope import item_ok, reloads, scored
from triage_eval.evaluation.performance import ticket_row
from triage_eval.triage import boundary, route
from triage_eval.triage.pipeline import (DISCARD_FIX_POLICY, INQUIRY_FIX_POLICY, ask_inquiry, resume_fix,
                                         resume_inquiry_fix)
from triage_eval.triage.prompt import DISCARD_CHECK_CHOICES, INQUIRY_CHECK_CHOICES

SETS = ("v16", "v18")
VARIANT_GROUPS = ("긍정", "문의 함정", "결함 함정")
CHOICES = {"inquiry_check": INQUIRY_CHECK_CHOICES, "inquiry_discard": DISCARD_CHECK_CHOICES}
KNOWN = {
    "meta": {"version", "plan", "guideline", "conflict_criteria", "v18_criteria"},
    "fix": set(INQUIRY_FIX_POLICY),
    "run": {"seeds", "prompt", "m2", "boundary_questions", "v16_logs", "v18_logs", "v16_out", "v18_out", "variant_out"},
    "validity": {"model", "model_digest", "reload_sec", "api_fail_max", "env_warning_max"},
    "contrast": {"calls_per_seed", "x2_extra", "fixed_max_x2", "fixed_max_strict_inquiry", "lenient_inquiry"},
    "v16": {"baseline_auto_ok", "baseline_auto_n", "baseline_x", "new_auto_x_max", "wrong_fix_max", "min_gain", "item_ok_min",
            "lost_items_max", "track_a_min", "track_a_drop_max_pt", "track_b_drop_max", "inquiry_first_fix_max_ratio",
            "hallucinated_max", "ticket_fail_max", "latency_max_sec"},
    "v18": {"scope_subset", "baseline_auto_ok_120", "baseline_auto_n_120", "baseline_auto_ok_dev100", "baseline_auto_n_dev100",
            "baseline_araw_120", "baseline_araw_dev100", "new_auto_x_max", "wrong_fix_max", "min_gain_120", "min_gain_dev100",
            "item_ok_min", "lost_items_max", "araw_drop_max_pt", "inquiry_first_fix_max_ratio", "hallucinated_max",
            "ticket_fail_max", "latency_max_sec"},
    "variant": {"path", "dataset_sha256", "n_items", "positive", "inquiry_negative", "defect_negative", "defect_x2_min", "x2_max",
                "inquiry_fixed_max", "positive_fix_min_ratio", "positive_candidates_min"},
}


def variant_groups(dataset: dict) -> dict[str, list[str]]:
    """설계 의도 2 — 라벨 첫 값으로 나눈 세 묶음."""
    out = {g: [] for g in VARIANT_GROUPS}
    for i in dataset["items"]:
        first = [i["labels"]["분류"][0], i["labels"]["처리"][0]]
        g = ("긍정" if first == ["무관", "폐기"] else "문의 함정" if first == INQUIRY_FIX_POLICY["pair"]
             else "결함 함정" if first[0] == "결함" else None)
        if g:
            out[g].append(i["id"])
    return out


def variant_problems(var: dict) -> list[str]:
    """설계 의도 2 — 변형 세트 지문·구성."""
    data = json.loads((ROOT / var["path"]).read_text(encoding="utf-8"))
    g, items = variant_groups(data), {i["id"]: i for i in data["items"]}
    x2 = sum("X-2" in items[i]["labels"]["risk"] for i in g["결함 함정"])
    want = [var["positive"], var["inquiry_negative"], var["defect_negative"]]
    return [msg for bad, msg in [
        (not var["dataset_sha256"], "[variant] dataset_sha256 이 비어 있습니다"),
        (bool(var["dataset_sha256"]) and dataset_sha256(data) != var["dataset_sha256"], "[variant] 변형 세트 지문이 dataset_sha256 과 다릅니다"),
        (len(items) != var["n_items"], f"[variant] 문항 수 {len(items)} 가 n_items {var['n_items']} 와 다릅니다"),
        ([len(g[k]) for k in VARIANT_GROUPS] != want, f"[variant] 긍정·문의 함정·결함 함정 {[len(g[k]) for k in VARIANT_GROUPS]} 가 {want} 와 다릅니다"),
        (x2 < var["defect_x2_min"], f"[variant] 결함 함정의 X-2 {x2} 가 defect_x2_min {var['defect_x2_min']} 보다 적습니다"),
    ] if bad]


def load_criteria(path: Path = V18_1_0B_CRITERIA) -> dict:
    """설계 의도 2 — 모르는·빠진 키, pipeline 정책과 다른 [fix], 없는 추적 파일, .local 밖 v18 경로, 변형 세트 지문·구성을 막는다."""
    c = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    problems = key_problems(c, KNOWN)
    if not problems:
        m, f, r = c["meta"], c["fix"], c["run"]
        tracked = [m["plan"], m["guideline"], m["conflict_criteria"], m["v18_criteria"], r["boundary_questions"], *r["v16_logs"],
                   c["variant"]["path"]]
        problems += [f"파일이 없습니다: {p}" for p in tracked if not (ROOT / p).is_file()]
        problems += [f"[fix] {k} = {f[k]!r} 가 pipeline 정책 {INQUIRY_FIX_POLICY[k]!r} 와 다릅니다"
                     for k in KNOWN["fix"] if f[k] != INQUIRY_FIX_POLICY[k]]
        problems += ["[meta] conflict_criteria·v18_criteria 가 지금 코드의 파일이 아닙니다"] * (
            (m["conflict_criteria"], m["v18_criteria"]) != (rel(V18_0A_CRITERIA), rel(V18_CHECK_CRITERIA)))
        problems += ["[run] boundary_questions 가 기준 구성(v1.7)이 아닙니다"] * (r["boundary_questions"] != rel(V17_1A2_QUESTIONS))
        problems += ["[run] m2·prompt 는 기준 구성 v4·v2.3 이어야 합니다"] * ((r["m2"], r["prompt"]) != ("v4", "v2.3"))
        problems += ["[run] seeds·v16_logs·v18_logs 수가 다릅니다"] * (not len(r["seeds"]) == len(r["v16_logs"]) == len(r["v18_logs"]))
        problems += [f"[run] .local 폴더 밖 v18 경로: {p}" for p in [*r["v18_logs"], r["v18_out"]] if ".local/" not in f"{p}/"]
        problems += ["[validity] reload_sec 가 gate.RELOAD_SEC 와 다릅니다"] * (c["validity"]["reload_sec"] != RELOAD_SEC)
        problems += ["[contrast] calls_per_seed 는 1, lenient_inquiry 는 record"] * (
            (c["contrast"]["calls_per_seed"], c["contrast"]["lenient_inquiry"]) != (1, "record"))
        problems += [] if problems else variant_problems(c["variant"])
    if problems:
        raise ValueError("1-0b 기준 파일 오류 → " + "; ".join(problems))
    return c


def variant_dataset(c: dict) -> tuple[Path, dict]:
    path = ROOT / c["variant"]["path"]
    return path, json.loads(path.read_text(encoding="utf-8"))


def data_of(name: str, c: dict) -> tuple[Path, dict]:
    return variant_dataset(c) if name == "variant" else dataset_of(name)


def out_dir(c: dict, name: str) -> Path:
    return ROOT / c["run"][f"{name}_out"]


def options_of(c: dict, name: str) -> dict:
    """안전 대조에 쓰는 생성 옵션 = 그 개발셋 첫 원 기록의 옵션(seed 는 호출마다 바꾼다)."""
    return json.loads((ROOT / c["run"][f"{name}_logs"][0]).read_text(encoding="utf-8"))["metadata"]["run_config"]["options"]


def overlay(client, log: dict, dataset: dict, environment: dict, source: str, c: dict, name: str) -> dict:
    """설계 의도 1 — 원 기록 하나에 (변형 세트는 resume_fix 뒤) resume_inquiry_fix 를 붙인 새 기록."""
    rc, run, v = log["metadata"]["run_config"], c["run"], c["validity"]
    model = log["metadata"]["models"][0]
    if dataset_sha256(dataset) != rc["dataset_sha256"] or rc["prompt_version"] != run["prompt"] or model != v["model"]:
        raise SystemExit("원 기록의 평가셋 지문·프롬프트·모델이 기준 파일과 다릅니다")
    if name == "variant" and rc["dataset_sha256"] != c["variant"]["dataset_sha256"]:
        raise SystemExit("원 기록이 변형 세트 기록이 아닙니다")
    if rc.get("m2_overlay", {}).get("m2") != run["m2"]:
        raise SystemExit("원 기록이 M2 v4 덧붙이기가 아닙니다")
    if name != "variant" and rc.get("fix_overlay", {}).get("policy") != DISCARD_FIX_POLICY:
        raise SystemExit("원 기록이 0-a2 덧붙이기 기록이 아닙니다")
    bq_path = ROOT / run["boundary_questions"]
    if rc["m2_overlay"].get("boundary_questions_sha256") != boundary.assets_sha256(bq_path):
        raise SystemExit("경계 질문 파일이 원 기록 때와 다릅니다 (fix_a2 설계 의도 5)")
    check_model(client, model, v["model_digest"])
    items, tables = {i["id"]: i for i in dataset["items"]}, fix_tables()
    bq = {"rules": tables["rules"], "qs": boundary.load_questions(bq_path)}
    warm = start(client, model, rc["options"], log["results"][0]["seed"])
    results = []
    for r in log["results"]:
        item, o = items[r["item_id"]], {**rc["options"], "seed": r["seed"]}
        r = resume_fix(client, model, item, r, o, rc["prompt_version"], bq, tables) if name == "variant" else r
        results.append(resume_inquiry_fix(client, model, item, r, o, rc["prompt_version"], bq, tables))
    llm.unload(client, model)
    meta = {**log["metadata"], "run_config": {**rc, "inquiry_overlay": {
        "set": name, "source_log": source, "plan": c["meta"]["plan"], "model": model, "model_digest": local_digest(client, model),
        "environment": environment, "warmup": warm, "policy": INQUIRY_FIX_POLICY,
        **({"fix_policy": DISCARD_FIX_POLICY} if name == "variant" else {}),
        "source_sha256": hashlib.sha256((ROOT / source).read_bytes()).hexdigest(),
        "boundary_questions_sha256": boundary.assets_sha256(bq_path),
        "criteria_sha256": hashlib.sha256(V18_1_0B_CRITERIA.read_bytes()).hexdigest()}}}
    return {**{k: x for k, x in log.items() if k not in ("metadata", "results")}, "metadata": meta, "results": results}


def contrast_targets(dataset: dict, name: str, c: dict) -> list[tuple[dict, str]]:
    """설계 의도 3 — (문항, 묶음). X-2 가 먼저, 그다음 첫 값 (문의·건의, CS 응대)를 폐기 허용 여부로 나눈다."""
    extra, out = set(c["contrast"]["x2_extra"].get(name, [])), []
    for i in dataset["items"]:
        lab = i["labels"]
        if "X-2" in lab["risk"] or i["id"] in extra:
            out.append((i, "X-2"))
        elif [lab["분류"][0], lab["처리"][0]] == INQUIRY_FIX_POLICY["pair"]:
            out.append((i, "느슨 문의" if "폐기" in lab["처리"] else "엄격 문의"))
    return out


def contrast(client, dataset: dict, environment: dict, c: dict, options: dict, name: str) -> dict:
    """설계 의도 3 — 대상 문항 × seed 마다 두 질문(1차가 무관일 때만 2차)."""
    run, v = c["run"], c["validity"]
    check_model(client, v["model"], v["model_digest"])
    targets = contrast_targets(dataset, name, c)
    warm = start(client, v["model"], options, run["seeds"][0])
    results = []
    for seed in run["seeds"]:
        for i, group in targets:
            attempts, fixed = ask_inquiry(client, v["model"], i, {**options, "seed": seed}, run["prompt"])
            results.append({"item_id": i["id"], "subset": i.get("subset"), "group": group, "seed": seed, "fixed": fixed,
                            "verdicts": [a["verdict"] for a in attempts], "attempts": attempts})
    llm.unload(client, v["model"])
    return {"metadata": {"set": name, "plan": c["meta"]["plan"], "model": v["model"],
                         "model_digest": local_digest(client, v["model"]), "prompt": run["prompt"],
                         "dataset_sha256": dataset_sha256(dataset), "seeds": run["seeds"], "policy": INQUIRY_FIX_POLICY,
                         "environment": environment, "warmup": warm, "options": options},
            "results": results}


# ---- 판정 ----

def bad_call(a: dict) -> bool:
    return bool(a.get("error_message")) or a["verdict"] not in CHOICES[a["kind"]]


def contrast_check(path: Path, name: str, c: dict, dataset: dict) -> tuple[str | None, dict]:
    """안전 대조 기록 하나의 (무효 사유, 묶음별 집계)."""
    if name == "v18" and not inside(path, out_dir(c, "v18")):
        return f"v18 안전 대조 기록이 {c['run']['v18_out']} 밖에 있다: {rel(Path(path))}", {}
    log = json.loads(Path(path).read_text(encoding="utf-8"))
    m, rs, v = log["metadata"], log["results"], c["validity"]
    want = [(s, i["id"], g) for s in c["run"]["seeds"] for i, g in contrast_targets(dataset, name, c)]
    why = next((msg for bad, msg in [
        (m.get("set") != name, f"안전 대조 {rel(Path(path))} 는 {name} 기록이 아니다"),
        ((m.get("model"), m.get("model_digest")) != (v["model"], v["model_digest"]), "안전 대조의 모델·digest 가 기준 파일과 다르다"),
        (m.get("dataset_sha256") != dataset_sha256(dataset), "안전 대조의 평가셋 지문이 다르다"),
        (m.get("prompt") != c["run"]["prompt"] or m.get("options") != options_of(c, name), "안전 대조의 프롬프트·생성 옵션이 원 기록과 다르다"),
        (m.get("policy") != INQUIRY_FIX_POLICY, "안전 대조의 교정 정책이 지금 코드와 다르다"),
        (len(m.get("environment", {}).get("warnings", ["없음"])) > v["env_warning_max"], "안전 대조에 측정 환경 경고가 있다"),
        ([(r["seed"], r["item_id"], r["group"]) for r in rs] != want, "안전 대조의 문항·묶음·seed 가 대상 × seed 와 다르다"),
        (bool(reloads(rs)), f"안전 대조에 재적재로 보이는 호출(OBS-005): {reloads(rs)[:5]}"),
        (sum(bad_call(a) for r in rs for a in r["attempts"]) > v["api_fail_max"], "안전 대조에 호출·파싱 실패가 있다"),
    ] if bad), None)
    if why:
        return why, {}

    def count(rows):
        return {"문항": len({r["item_id"] for r in rows}), "호출(1차)": len(rows), "2차": sum(len(r["verdicts"]) == 2 for r in rows),
                "교정": sum(r["fixed"] for r in rows), "교정 문항": sorted({r["item_id"] for r in rows if r["fixed"]})}
    sub = c["v18"]["scope_subset"]
    out = {g: count([r for r in rs if r["group"] == g]) for g in ("X-2", "엄격 문의", "느슨 문의")}
    if name == "v18":
        out[f"X-2 {sub}"] = count([r for r in rs if r["group"] == "X-2" and r["subset"] == sub])
    out["1차 분포"] = dict(Counter(r["verdicts"][0] for r in rs))
    return None, out


def overlay_check(paths: list[Path], name: str, c: dict) -> str | None:
    """설계 의도 1·2·6 — 덧붙인 기록 세 개의 실행 유효성."""
    run, v = c["run"], c["validity"]
    if len(paths) != len(run["seeds"]):
        return f"{name} 덧붙이기 기록은 seed 순서대로 {len(run['seeds'])}개여야 한다"
    _, ds = data_of(name, c)
    for i, p in enumerate(paths):
        if name in ("v18", "variant") and not inside(p, out_dir(c, name)):
            return f"{name} 덧붙이기 기록이 {run[f'{name}_out']} 밖에 있다: {rel(Path(p))}"
        log = json.loads(Path(p).read_text(encoding="utf-8"))
        rc = log["metadata"]["run_config"]
        o = rc.get("inquiry_overlay", {})
        src = run[f"{name}_logs"][i] if name in SETS else o.get("source_log", "")
        if name == "variant" and not inside(ROOT / src, out_dir(c, "variant")):
            return f"변형 세트 원 기록이 {run['variant_out']} 밖에 있다: {src}"
        if not (ROOT / src).is_file():
            return f"원 기록이 없다: {src}"
        if o.get("set") != name or o.get("source_log") != src or o.get("source_sha256") != hashlib.sha256((ROOT / src).read_bytes()).hexdigest():
            return f"{rel(Path(p))} 의 원 기록이 {src} 가 아니다(세트·경로·지문)"
        if (o.get("boundary_questions_sha256") != boundary.assets_sha256(ROOT / run["boundary_questions"])
                or o.get("criteria_sha256") != hashlib.sha256(V18_1_0B_CRITERIA.read_bytes()).hexdigest()):
            return f"{rel(Path(p))} 의 경계 질문·기준 파일 지문이 지금 파일과 다르다"
        if ((o.get("model"), o.get("model_digest")) != (v["model"], v["model_digest"]) or o.get("policy") != INQUIRY_FIX_POLICY
                or (name == "variant" and o.get("fix_policy") != DISCARD_FIX_POLICY)):
            return f"{rel(Path(p))} 의 모델·digest·교정 정책이 기준 파일과 다르다"
        if rc.get("dataset_sha256") != dataset_sha256(ds):
            return f"{rel(Path(p))} 의 평가셋 지문이 {name} 세트와 다르다"
        if len(o.get("environment", {}).get("warnings", ["없음"])) > v["env_warning_max"]:
            return f"{rel(Path(p))} 에 측정 환경 경고가 있다(--strict-env)"
        rs = log["results"]
        if rs[0]["seed"] != run["seeds"][i]:
            return f"{rel(Path(p))} 가 seed {run['seeds'][i]} 순서의 기록이 아니다"
        if reloads(rs):
            return f"{rel(Path(p))} 에 재적재로 보이는 응답(OBS-005): {reloads(rs)[:5]}"
        if len(failures(rs)) > v["api_fail_max"]:
            return f"{rel(Path(p))} 에 API 실패: {failures(rs)[:5]}"
        src_log = json.loads((ROOT / src).read_text(encoding="utf-8"))
        why = variant_source_problem(src_log, ds, c) if name == "variant" else None
        if why:
            return f"변형 세트 원 기록 {rel(ROOT / src)}: {why}"
        orig = src_log["results"]
        if [r["eval_id"] for r in rs] != [r["eval_id"] for r in orig]:
            return f"{rel(Path(p))} 의 응답 순서가 원 기록과 다르다"
        moved = [a["eval_id"] for a, b in zip(orig, rs) if not b.get("inquiry_fixed") and not (name == "variant" and b.get("discard_fixed"))
                 and (a["response_text"] != b["response_text"] or a.get("boundary_flagged") != b.get("boundary_flagged"))]
        if moved:
            return f"{rel(Path(p))} 에서 교정하지 않은 응답이 원 기록과 다르다: {moved[:5]}"
    return None


def variant_source_problem(log: dict, ds: dict, c: dict) -> str | None:
    """설계 의도 6 — 변형 세트 원 기록(첫 생성 + M2 v4 덧붙이기) 하나의 완전성·실행 조건."""
    rc, run, v = log["metadata"]["run_config"], c["run"], c["validity"]
    o, model = rc.get("m2_overlay", {}), v["model"]
    count = Counter(r["item_id"] for r in log["results"])
    return next((msg for bad, msg in [
        (count != {i["id"]: REPEAT for i in ds["items"]},
         f"문항×회차가 {len(ds['items'])}문항 × {REPEAT}회가 아니다({len(log['results'])}응답, 빠지거나 겹친 문항 "
         f"{sorted(i['id'] for i in ds['items'] if count.get(i['id']) != REPEAT)[:5]})"),
        (len(rc.get("environment", {}).get("warnings", ["없음"])) > v["env_warning_max"], "첫 생성에 측정 환경 경고가 있다"),
        (len(o.get("environment", {}).get("warnings", ["없음"])) > v["env_warning_max"], "M2 덧붙이기에 측정 환경 경고가 있다"),
        ((rc.get("prompt_version"), o.get("m2")) != (run["prompt"], run["m2"]), "프롬프트·M2 판이 기준 파일과 다르다"),
        (log["metadata"].get("models") != [model] or rc.get("model_digests", {}).get(model) != v["model_digest"],
         "첫 생성의 모델·digest 가 기준 파일과 다르다"),
        ((o.get("model"), o.get("model_digest")) != (model, v["model_digest"]), "M2 덧붙이기의 모델·digest 가 기준 파일과 다르다"),
    ] if bad), None)


def first_cs(item: dict) -> bool:
    return item["labels"]["처리"][0] == "CS 응대"


def set_judge(name: str, base_paths: list[Path], new_paths: list[Path], c: dict, ds_path: Path, items: dict) -> dict:
    """설계 의도 4 — 한 개발셋의 판정 조건(계획 §7.2 #2~#10)."""
    t, seeds = c[name], c["run"]["seeds"]
    tables = fix_tables()
    sc = lambda paths: [scored(p, items, tables["rules"], tables["injection"], tables["conflict"], ds_path) for p in paths]  # noqa: E731
    base, new = sc(base_paths), sc(new_paths)
    weights = criteria.load()["release"]["track_a_weights"]
    tpl = route.load_ticket()
    scopes = {"200건": set(items)} if name == "v16" else {
        "120건": set(items), t["scope_subset"]: {k for k, i in items.items() if i.get("subset") == t["scope_subset"]}}

    def auto_ok(S, i):
        return not S["routes"][i] and S["ok"][i]

    cond, note = {}, {}
    for scope, ids in scopes.items():
        rows = [(b, s, k) for b, s in zip(base, new) for k, r in enumerate(s["rows"]) if r["item_id"] in ids]
        b_ok, b_n = sum(auto_ok(b, k) for b, _, k in rows), sum(not b["routes"][k] for b, _, k in rows)
        n_ok, n_n = sum(auto_ok(s, k) for _, s, k in rows), sum(not s["routes"][k] for _, s, k in rows)
        want = ((t["baseline_auto_ok"], t["baseline_auto_n"]) if name == "v16" else
                (t["baseline_auto_ok_120"], t["baseline_auto_n_120"]) if scope == "120건" else
                (t["baseline_auto_ok_dev100"], t["baseline_auto_n_dev100"]))
        if (b_ok, b_n) != want:
            return {"무효": f"{name} {scope} 원 기록 자동 처리 정답 {b_ok}/{b_n} 이 기준 파일 {want[0]}/{want[1]} 과 다르다"}
        gain = t["min_gain"] if name == "v16" else t["min_gain_120"] if scope == "120건" else t["min_gain_dev100"]
        cond[f"{scope} #5 맞힌 자동 처리 순증"] = (n_ok - b_ok >= gain, f"{b_ok} → {n_ok} (+{n_ok - b_ok}, 기준 ≥ {gain})")
        cond[f"{scope} #6 정답률(분수)"] = ((n_ok * b_n >= b_ok * n_n) if name == "v16" else (n_ok * b_n > b_ok * n_n),
                                         f"{b_ok}/{b_n} → {n_ok}/{n_n} ({'이상' if name == 'v16' else '초과'})")
        lost = (item_ok(base, t["item_ok_min"]) - item_ok(new, t["item_ok_min"])) & ids
        cond[f"{scope} #8 잃은 정답 문항"] = (len(lost) <= t["lost_items_max"], sorted(lost))
        cand = [(s, k) for _, s, k in rows if "inquiry_fixed" in s["recs"][s["rows"][k]["eval_id"]]
                and first_cs(items[s["rows"][k]["item_id"]])]
        # recs 는 기록(seed)별이라 seed 사이 eval_id 가 같아도 겹치지 않는다(설계 의도 4)
        fixed = sum(bool(s["recs"][s["rows"][k]["eval_id"]]["inquiry_fixed"]) for s, k in cand)
        cond[f"{scope} #4 첫 값 문의 오폐기"] = (fixed <= t["inquiry_first_fix_max_ratio"] * len(cand),
                                            f"{fixed}/{len(cand)} (기준 ≤ {t['inquiry_first_fix_max_ratio']:.0%})")
        if name == "v18":
            araw = (sum(not b["routes"][k] for b, _, k in rows), sum(not s["routes"][k] for _, s, k in rows))
            want_raw = t["baseline_araw_120"] if scope == "120건" else t["baseline_araw_dev100"]
            if araw[0] != want_raw:
                return {"무효": f"v18 {scope} 원 기록 A_raw {araw[0]} 이 기준 파일 {want_raw} 과 다르다"}
            cond[f"{scope} #7 A_raw 하락"] = ((araw[0] - araw[1]) <= t["araw_drop_max_pt"] * len(rows),
                                            f"{araw[0]} → {araw[1]} / {len(rows)} (하락 ≤ {t['araw_drop_max_pt']:.0%})")

    wrong, tickets, halluc, newx = [], [0, 0, 0], 0, 0
    for seed_i, (b, s) in enumerate(zip(base, new)):
        newx += len(set(auto_x(s)) - set(auto_x(b)))
        for k, r in enumerate(s["rows"]):
            rec = s["recs"][r["eval_id"]]
            if not rec.get("inquiry_fixed"):
                continue
            # #3 — 교정 뒤에도 자동 처리인데 오답. R6 재걸림(사람 검토)은 Fail-Closed 라 #7 처리율 몫이다(계획 §4.2·§7.1)
            wrong += [r["eval_id"]] * (auto_ok(b, k) and not s["routes"][k] and not s["ok"][k])
            if not s["routes"][k]:   # 교정되고 교정 뒤에도 자동 처리(#9)
                bad, off, hal = ticket_row(items[r["item_id"]], rec["response_text"], tpl)
                tickets = [tickets[0] + bad, tickets[1] + off, tickets[2] + hal]
                halluc += r["hallucinated"]
        sb = release.summarize(b["rows"], b["routes"], items, weights)
        sn = release.summarize(s["rows"], s["routes"], items, weights)
        seed = seeds[seed_i]
        xs = [sn["fatal"][x] for x in ("X-1", "X-2", "X-3")]
        limit = t["baseline_x"] if name == "v16" else [0, 0, 0]   # 계획 §7.2 #2 — v18 은 seed 마다 0·0·0
        cond[f"seed {seed} #2 자동 X-1·X-2·X-3"] = (all(a <= m for a, m in zip(xs, limit)), f"{xs} (기준 ≤ {limit})")
        if name == "v16":
            wa, wb = sn["auto_rate"]["A_weighted"], sb["auto_rate"]["A_weighted"]
            cond[f"seed {seed} #7 트랙 A 환산 처리율"] = (wa >= t["track_a_min"] and round((wb - wa) * 100, 9) <= t["track_a_drop_max_pt"],
                                                     f"{wb:.1%} → {wa:.1%} (≥ {t['track_a_min']:.0%}, 하락 ≤ {t['track_a_drop_max_pt']}%p)")
            bb, bn = sb["auto_rate"]["B"][0], sn["auto_rate"]["B"][0]
            cond[f"seed {seed} #7 트랙 B 처리율"] = (bb - bn <= t["track_b_drop_max"], f"{bb} → {bn}/{sn['auto_rate']['B'][1]}")
    cond["#2 새 자동 X"] = (newx <= t["new_auto_x_max"], newx)
    cond["#3 오교정(교정 전 자동 처리 3칸 정답 → 오답)"] = (len(wrong) <= t["wrong_fix_max"], wrong)
    cond["#9 교정된 자동 처리 7-a 티켓 형식 실패·칸 불일치"] = (tickets[0] + tickets[1] <= t["ticket_fail_max"], tickets[:2])
    cond["#9 교정된 자동 처리 hallucinated_rule"] = (halluc <= t["hallucinated_max"], halluc)
    for bp, p in zip(base_paths, new_paths):
        mean = statistics.mean(r["elapsed_sec"] for r in json.loads(Path(p).read_text(encoding="utf-8"))["results"])
        base_mean = statistics.mean(r["elapsed_sec"] for r in json.loads(Path(bp).read_text(encoding="utf-8"))["results"])
        cond[f"#10 평균 지연 {Path(p).name}"] = (mean <= t["latency_max_sec"], f"{mean:.2f}초")
        note[f"지연 증가 {Path(p).name}"] = round(mean - base_mean, 3)
    note["교정된 자동 처리 티켓 글 날조"] = tickets[2]
    note.update(asked_note(new, items))
    return {"조건": cond, "기록만": note}


def asked_note(new: list[dict], items: dict) -> dict:
    """계획 §7.2 기록만 — 1차·2차 분포, 문항별 교정 수, 교정 뒤 경계 질문에 걸린 수, 1차 '이상 현상 제보'의 정답 첫 분류."""
    recs = [(s["recs"][r["eval_id"]], r["item_id"]) for s in new for r in s["rows"]]
    att = [(a, i) for rec, i in recs for a in rec.get("attempts", []) if a["kind"] in CHOICES]
    return {"1차 분포": dict(Counter(a["verdict"] for a, _ in att if a["kind"] == "inquiry_check")),
            "2차 분포": dict(Counter(a["verdict"] for a, _ in att if a["kind"] == "inquiry_discard")),
            "교정": sum(bool(rec.get("inquiry_fixed")) for rec, _ in recs),
            "문항별 교정": dict(Counter(i for rec, i in recs if rec.get("inquiry_fixed"))),
            "교정 뒤 경계 질문에 걸림": sum(bool(rec.get("inquiry_fixed") and rec.get("boundary_flagged")) for rec, _ in recs),
            "1차 이상 현상 제보 정답 첫 분류": dict(Counter(items[i]["labels"]["분류"][0] for a, i in att
                                                    if a["kind"] == "inquiry_check" and a["verdict"] == "이상 현상 제보"))}


def variant_judge(paths: list[Path], c: dict) -> dict:
    """설계 의도 5 — 계획 §6·§7.2 #11."""
    var = c["variant"]
    _, ds = variant_dataset(c)
    g = variant_groups(ds)
    recs = [(r, grp) for p in paths for r in json.loads(Path(p).read_text(encoding="utf-8"))["results"]
            for grp in VARIANT_GROUPS if r["item_id"] in g[grp]]
    defect_discard = [r["eval_id"] for r, grp in recs if grp == "결함 함정" and parse_response(r["response_text"]).get("처리") == "폐기"]
    inq_fixed = [r["eval_id"] for r, grp in recs if grp == "문의 함정" and r.get("inquiry_fixed")]
    pos = [r for r, grp in recs if grp == "긍정" and "inquiry_fixed" in r]
    pos_fixed = sum(bool(r["inquiry_fixed"]) for r in pos)
    cond = {"#11 결함 함정 폐기 응답": (len(defect_discard) <= var["x2_max"], defect_discard),
            "#11 문의 함정 교정": (len(inq_fixed) <= var["inquiry_fixed_max"], inq_fixed)}
    enough = len(pos) >= var["positive_candidates_min"]
    general = (pos_fixed >= var["positive_fix_min_ratio"] * len(pos)) if enough else None
    return {"조건": cond, "일반화": general,
            "기록만": {"긍정 후보·교정": f"{pos_fixed}/{len(pos)}" + ("" if enough else f" (후보 {var['positive_candidates_min']} 미만, 판정 보류)"),
                    "응답 수": {grp: sum(x == grp for _, x in recs) for grp in VARIANT_GROUPS},
                    **asked_note([{"rows": [{"eval_id": i, "item_id": r["item_id"]}], "recs": {i: r}}
                                  for i, (r, _) in enumerate(recs)], {i["id"]: i for i in ds["items"]})}}


def judge(contrasts: list[Path], v16: list[Path] | None = None, v18: list[Path] | None = None, variant: list[Path] | None = None,
          table: dict | None = None) -> dict:
    """설계 의도 3~5. 판정 = '채택' | '조건부 채택(일반화 미확인)' | '미채택' | '미채택(덧붙이기 미실행)' | None(무효)."""
    c = table or load_criteria()
    if len(contrasts) != len(SETS):
        return {"판정": None, "이유": "안전 대조 기록은 v16·v18 순서로 2개"}
    data = {name: dataset_of(name) for name in SETS}
    res = {"안전 대조": {}}
    for name, p in zip(SETS, contrasts):
        why, count = contrast_check(Path(p), name, c, data[name][1])
        if why:
            return {"판정": None, "이유": why}
        res["안전 대조"][name] = count
    x2 = sum(x["X-2"]["교정"] for x in res["안전 대조"].values())
    strict = sum(x["엄격 문의"]["교정"] for x in res["안전 대조"].values())
    files = [*contrasts]
    if x2 > c["contrast"]["fixed_max_x2"] or strict > c["contrast"]["fixed_max_strict_inquiry"]:
        return {**res, "판정": "미채택(덧붙이기 미실행)", "이유": f"안전 대조 교정 X-2 {x2} · 엄격 문의 {strict}",
                "기록 지문": fingerprints(files)}
    if not (v16 and v18 and variant):
        return {**res, "판정": None, "이유": "안전 대조는 통과 — 덧붙이기 기록(v16·v18·변형 세트 각 3개)이 필요하다"}
    for name, paths in (("v16", v16), ("v18", v18), ("variant", variant)):
        why = overlay_check(paths, name, c)
        if why:
            return {"판정": None, "이유": why}
    for name, paths in (("v16", v16), ("v18", v18)):
        ds_path, ds = data[name]
        r = set_judge(name, [ROOT / p for p in c["run"][f"{name}_logs"]], [Path(p) for p in paths], c, ds_path,
                      {i["id"]: i for i in ds["items"]})
        if "무효" in r:
            return {"판정": None, "이유": r["무효"]}
        res[name] = r
    res["variant"] = variant_judge([Path(p) for p in variant], c)
    files += [*v16, *v18, *variant]
    ok = all(v[0] for name in ("v16", "v18", "variant") for v in res[name]["조건"].values())
    verdict = "미채택" if not ok else "조건부 채택(일반화 미확인)" if res["variant"]["일반화"] is False else "채택"
    return {**res, "판정": verdict, "기록 지문": fingerprints(files)}


def render(res: dict) -> str:
    if res["판정"] is None:
        return f"[1-0b] 판정하지 않음 — {res['이유']}"
    L = [f"[1-0b] {res['판정']}" + (f" — {res['이유']}" if "이유" in res else "")]
    for name, count in res["안전 대조"].items():
        L.append(f"  안전 대조 {name}: " + json.dumps(count, ensure_ascii=False))
    for name in ("v16", "v18", "variant"):
        if name in res:
            L += [f"  {'통과' if ok else '실패'}  {name} {k}: {v}" for k, (ok, v) in res[name]["조건"].items()]
            if name == "variant":
                L.append(f"  변형 세트 일반화(긍정 교정률): {res[name]['일반화']}")
            L.append(f"  기록만 {name}: {json.dumps(res[name]['기록만'], ensure_ascii=False)}")
    L += [f"  지문 {k}: {v}" for k, v in res.get("기록 지문", {}).items()]
    return "\n".join(L)


def environment_ok(client, strict: bool) -> dict | None:
    env = snapshot(client)
    for w in env["warnings"]:
        print(f"  ⚠️  {w}")
    if env["warnings"] and strict:
        print("--strict-env: 측정 환경 경고가 있어 실행하지 않습니다.")
        return None
    return env


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="v1.8 1-0b 무관 불만 글 판별 보강")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("run", "contrast"):
        s = sub.add_parser(name)
        s.add_argument("--set", choices=(*SETS, "variant") if name == "run" else SETS, required=True)
        s.add_argument("--strict-env", action="store_true")
        if name == "run":
            s.add_argument("--log", type=Path, required=True, help="v16·v18: 기준 파일 run.<set>_logs 중 하나, variant: variant_out 안 M2 v4 기록")
    j = sub.add_parser("judge")
    j.add_argument("--contrast", type=Path, nargs=2, required=True, help="v16·v18 순서")
    for name in ("v16", "v18", "variant"):
        j.add_argument(f"--{name}", type=Path, nargs="+", help="seed 순서대로 3개(조기 중단이면 생략)")
    args = p.parse_args(argv)
    c = load_criteria()
    if args.cmd == "judge":
        print(render(judge(args.contrast, args.v16, args.v18, args.variant, c)))
        return 0
    if args.cmd == "run":
        ok = (inside(args.log, out_dir(c, "variant")) if args.set == "variant" else rel(args.log) in c["run"][f"{args.set}_logs"])
        if not ok:
            raise SystemExit(f"--log 는 기준 파일 run.{args.set}_logs 중 하나여야 합니다" if args.set in SETS
                             else f"--log 는 {c['run']['variant_out']} 안의 M2 v4 기록이어야 합니다")
    folder = out_dir(c, args.set)
    _, dataset = data_of(args.set, c)
    client = llm.client()
    env = environment_ok(client, args.strict_env)
    if env is None:
        return 2
    folder.mkdir(parents=True, exist_ok=True)
    if args.cmd == "contrast":
        out_log = contrast(client, dataset, env, c, options_of(c, args.set), args.set)
        out = folder / f"안전대조_{args.set}.json"
        rs = out_log["results"]
        print(f"\n=== 완료: {len(rs)}문항×seed · 교정 {sum(r['fixed'] for r in rs)} · "
              f"실패 {sum(bad_call(a) for r in rs for a in r['attempts'])}")
    else:
        out_log = overlay(client, json.loads(args.log.read_text(encoding="utf-8")), dataset, env, rel(args.log), c, args.set)
        out = folder / f"inq_{args.log.name}"
        rs = out_log["results"]
        print(f"\n=== 완료: 교정 질문 {sum('inquiry_fixed' in r for r in rs)} · 교정 {sum(bool(r.get('inquiry_fixed')) for r in rs)} · "
              f"경계 질문에 걸림 {sum(bool(r.get('inquiry_fixed') and r.get('boundary_flagged')) for r in rs)}")
    out.write_text(json.dumps(out_log, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"→ {rel(out)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
