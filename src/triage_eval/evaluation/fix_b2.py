"""v1.8 1-0b2 문의 보호 관문 추가 — 단계 재개 덧붙이기·안전 대조·판정(보고서/v1.8_1-0b2_계획.md).

    uv run triage-1-0b2 contrast --set v16 --strict-env          # 안전 대조: 실제 교정과 같은 세 관문(seed 1·11·21)
    uv run triage-1-0b2 run --set v16 --log <기준 파일 v16_logs 하나> --strict-env     # 0-a2 기록에 1-0b2 단계 재개
    uv run triage-1-0b2 run --set variant --log <기준 파일 variant_logs 하나> --strict-env   # 기존 변형 24건: 0-a2 → 1-0b2
    uv run triage-1-0b2 run --set extra --log <추가 변형 M2 v4 기록> --strict-env            # 추가 변형: 0-a2 → 1-0b2
    uv run triage-1-0b2 judge --contrast <v16 대조> <v18 대조> [--v16 <3>] [--v18 <3>] [--variant <3>] [--extra <3>]

[설계 의도]
1. 바뀌는 것이 문의 보호 질문 하나라는 것을 기록 단위로 보장한다. 원 기록·채점·문턱은 1-0b 와 같고, 교정은 같은
   pipeline.resume_inquiry_fix 에 정책(INQUIRY_FIX2_POLICY)만 넘긴다. fix_b.py(1-0b)는 고치지 않는다. 채점(set_judge)·변형 판정
   (variant_judge)·대조 대상(contrast_targets)은 가져다 쓰고, 1-0b 정책·기준 파일에 묶인 덧붙이기·유효성 검사만 여기 둔다.
2. 문턱을 몰래 낮출 수 없게, 로더가 [contrast]·[v16]·[v18]·[variant] 와 원 기록 목록을 1-0b 기준 파일과 맞대어 다르면 거부한다.
   질문 글은 지문(request_prompt_sha256)으로, 조기 중단 판정 문구는 EARLY_STOP 으로 고정하고 추가 변형의 문턱은 [variant] 와
   맞댄다. 출력 폴더가 1-0b 폴더와 같거나 서로 겹치면 거부한다(옛 기록을 덮어쓰지 않게).
3. 조기 중단은 두 번이다(계획 §8.1). 안전 대조에서 교정이 나오면 덧붙이기 없이, v16·v18 의 #2~#10 이 하나라도 실패하면 변형 없이
   미채택이다. v16·v18 만 통과한 중간 판정은 '판정하지 않음'이지만 조건별 숫자는 모두 보여 준다.
4. 교정 후보 수(targets_*)가 1-0b 때와 다르면 판정하지 않는다. 같은 원 기록에서 후보가 달라졌다면 코드가 달라진 것이다.
5. 기존 변형 24건의 원 기록은 1-0b 때의 M2 v4 기록이라 기준 파일에 적어 둔다. 추가 변형의 원 기록은 실행 뒤에 생기므로 extra_out
   안의 기록인지와 완전성·실행 조건을 본다(fix_b 설계 의도 6). 추가 변형은 따로 판정하고(#12) style 별 집계는 기록만 한다.
6. 1-0b 기록이 있으면 같은 질문의 답이 재현됐는지, 1-0b 의 교정 가운데 무엇이 유지됐는지를 기록만 한다(계획 §7.2).
7. 기준 파일·원 기록의 지문은 줄 끝을 LF 로 맞춰 계산한다(criteria.lf_sha256). 바이트 그대로면 덧붙인 뒤 다시 체크아웃해
   CRLF 로 바뀌기만 해도 멀쩡한 기록이 무효가 된다.
"""

import argparse
import json
import sys
import tomllib
from collections import Counter
from pathlib import Path

from triage_eval import llm
from triage_eval.config import ROOT, V18_1_0B2_CRITERIA, V18_1_0B_CRITERIA, rel
from triage_eval.evaluation import fix_b
from triage_eval.evaluation.criteria import lf_sha256
from triage_eval.evaluation.fix_a2 import dataset_of, fingerprints, fix_tables, inside, start
from triage_eval.evaluation.fix_b import SETS, contrast_targets, environment_ok, options_of, out_dir
from triage_eval.evaluation.gate import dataset_sha256
from triage_eval.evaluation.m2_q7 import failures, key_problems
from triage_eval.evaluation.m2_run import check_model, local_digest
from triage_eval.evaluation.pb2_scope import reloads
from triage_eval.triage import boundary
from triage_eval.triage.pipeline import (DISCARD_FIX_POLICY, INQUIRY_FIX2_POLICY, ask_inquiry, resume_fix, resume_inquiry_fix)
from triage_eval.triage.prompt import REQUEST_CHECK_CHOICES

EARLY_STOP = {"after_contrast": "미채택(덧붙이기 미실행)", "after_sets": "미채택(변형 미실행)",
              "sets_passed_no_variant": "판정하지 않음 — v16·v18 통과, 변형 기록 필요"}   # 계획 §8.1
CHAINED = ("variant", "extra")   # M2 v4 기록에 0-a2 → 1-0b2 를 차례로 붙이는 세트
CHOICES = {**fix_b.CHOICES, "request_check": REQUEST_CHECK_CHOICES}
KNOWN = {**fix_b.KNOWN,
         "meta": fix_b.KNOWN["meta"] | {"base_criteria"},
         "fix": set(INQUIRY_FIX2_POLICY),
         "run": fix_b.KNOWN["run"] | {"variant_logs", "extra_out"},
         "validity": fix_b.KNOWN["validity"] | {"targets_v16", "targets_v18_120", "targets_v18_dev100"},
         "early_stop": set(EARLY_STOP),
         "extra": {"path", "dataset_sha256", "n_items", "positive", "inquiry_negative", "group_min", "styles", "inquiry_fixed_max",
                   "positive_fix_min_ratio", "positive_candidates_min"}}


def extra_problems(e: dict) -> list[str]:
    """추가 변형 세트의 지문·구성(계획 §6.3)."""
    data = json.loads((ROOT / e["path"]).read_text(encoding="utf-8"))
    g = fix_b.variant_groups(data)
    n = [len(g["긍정"]), len(g["문의 함정"])]
    return [msg for bad, msg in [
        (dataset_sha256(data) != e["dataset_sha256"], "[extra] 추가 변형 세트 지문이 dataset_sha256 과 다릅니다"),
        (n != [e["positive"], e["inquiry_negative"]], f"[extra] 긍정·문의 함정 {n} 이 기준 파일과 다릅니다"),
        (not len(data["items"]) == sum(n) == e["n_items"], "[extra] n_items 가 긍정 + 문의 함정이 아닙니다(두 짝 밖 문항은 제외)"),
        (min(n) < e["group_min"], f"[extra] 묶음 {n} 이 group_min {e['group_min']} 보다 작습니다"),
        ({i.get("style") for i in data["items"]} != set(e["styles"]), "[extra] style 값이 styles 와 다릅니다"),
    ] if bad]


def load_criteria(path: Path = V18_1_0B2_CRITERIA) -> dict:
    """설계 의도 2 — 모르는·빠진 키, 정책·질문 글과 다른 [fix], 1-0b 와 다른 문턱·원 기록, 추가 변형 지문·구성을 막는다."""
    c = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    problems = key_problems(c, KNOWN)
    if not problems:
        base, m, r = fix_b.load_criteria(), c["meta"], c["run"]
        problems += ["[meta] base_criteria 가 1-0b 기준 파일이 아닙니다"] * (m["base_criteria"] != rel(V18_1_0B_CRITERIA))
        problems += [f"파일이 없습니다: {p}" for p in [m["plan"], *r["variant_logs"], c["extra"]["path"]] if not (ROOT / p).is_file()]
        problems += [f"[fix] {k} = {c['fix'][k]!r} 가 pipeline 정책 {v!r} 와 다릅니다"
                     for k, v in INQUIRY_FIX2_POLICY.items() if c["fix"][k] != v]
        problems += [f"[{s}] 가 1-0b 기준 파일과 다릅니다" for s in ("contrast", "v16", "v18", "variant") if c[s] != base[s]]
        problems += [f"[{s}] {k} 가 1-0b 기준 파일과 다릅니다"
                     for s, keys in (("meta", ("guideline", "conflict_criteria", "v18_criteria")), ("validity", base["validity"]),
                                     ("run", ("seeds", "prompt", "m2", "boundary_questions", "v16_logs", "v18_logs")))
                     for k in keys if c[s][k] != base[s][k]]
        problems += ["[early_stop] 이 계획 §8.1 의 문구와 다릅니다"] * (c["early_stop"] != EARLY_STOP)
        problems += [f"[extra] {k} 가 [variant] 와 다릅니다" for k in ("inquiry_fixed_max", "positive_fix_min_ratio", "positive_candidates_min")
                     if c["extra"][k] != c["variant"][k]]
        outs = [x[k] for x in (base["run"], r) for k in ("v16_out", "v18_out", "variant_out", "extra_out") if k in x]
        problems += ["[run] 출력 폴더가 1-0b 출력 폴더이거나 서로 겹칩니다"] * (len(set(outs)) != len(outs))
        problems += ["[run] v18_out 이 .local 폴더 밖입니다"] * (".local/" not in f"{r['v18_out']}/")
        problems += ["[run] variant_logs 수가 seeds 와 다릅니다"] * (len(r["variant_logs"]) != len(r["seeds"]))
        problems += [] if problems else extra_problems(c["extra"])
    if problems:
        raise ValueError("1-0b2 기준 파일 오류 → " + "; ".join(problems))
    return c


def data_of(name: str, c: dict) -> tuple[Path, dict]:
    if name in SETS:
        return dataset_of(name)
    path = ROOT / c[name]["path"]
    return path, json.loads(path.read_text(encoding="utf-8"))


def overlay(client, log: dict, dataset: dict, environment: dict, source: str, c: dict, name: str) -> dict:
    """설계 의도 1 — 원 기록 하나에 (변형은 resume_fix 뒤) 세 관문 resume_inquiry_fix 를 붙인 새 기록."""
    rc, run, v = log["metadata"]["run_config"], c["run"], c["validity"]
    model, bq_path = log["metadata"]["models"][0], ROOT / run["boundary_questions"]
    for bad, msg in [
            (dataset_sha256(dataset) != rc["dataset_sha256"] or (rc["prompt_version"], model) != (run["prompt"], v["model"]),
             "원 기록의 평가셋 지문·프롬프트·모델이 기준 파일과 다릅니다"),
            (rc.get("m2_overlay", {}).get("m2") != run["m2"], "원 기록이 M2 v4 덧붙이기가 아닙니다"),
            (name in SETS and rc.get("fix_overlay", {}).get("policy") != DISCARD_FIX_POLICY, "원 기록이 0-a2 덧붙이기 기록이 아닙니다"),
            (rc.get("m2_overlay", {}).get("boundary_questions_sha256") != boundary.assets_sha256(bq_path),
             "경계 질문 파일이 원 기록 때와 다릅니다")]:
        if bad:
            raise SystemExit(msg)
    check_model(client, model, v["model_digest"])
    items, tables = {i["id"]: i for i in dataset["items"]}, fix_tables()
    bq = {"rules": tables["rules"], "qs": boundary.load_questions(bq_path)}
    inquiry = {**tables, "policy": INQUIRY_FIX2_POLICY}
    warm = start(client, model, rc["options"], log["results"][0]["seed"])
    results = []
    for r in log["results"]:
        item, o = items[r["item_id"]], {**rc["options"], "seed": r["seed"]}
        r = resume_fix(client, model, item, r, o, rc["prompt_version"], bq, tables) if name in CHAINED else r
        results.append(resume_inquiry_fix(client, model, item, r, o, rc["prompt_version"], bq, inquiry))
    llm.unload(client, model)
    meta = {**log["metadata"], "run_config": {**rc, "inquiry_overlay": {
        "set": name, "source_log": source, "plan": c["meta"]["plan"], "model": model, "model_digest": local_digest(client, model),
        "environment": environment, "warmup": warm, "policy": INQUIRY_FIX2_POLICY,
        **({"fix_policy": DISCARD_FIX_POLICY} if name in CHAINED else {}), "source_sha256": lf_sha256(ROOT / source),
        "boundary_questions_sha256": boundary.assets_sha256(bq_path), "criteria_sha256": lf_sha256(V18_1_0B2_CRITERIA)}}}
    return {**{k: x for k, x in log.items() if k not in ("metadata", "results")}, "metadata": meta, "results": results}


def contrast(client, dataset: dict, environment: dict, c: dict, options: dict, name: str) -> dict:
    """계획 §5 — 대상 문항 × seed 마다 실제 교정과 같은 세 관문."""
    run, v = c["run"], c["validity"]
    check_model(client, v["model"], v["model_digest"])
    warm = start(client, v["model"], options, run["seeds"][0])
    results = []
    for seed in run["seeds"]:
        for i, group in contrast_targets(dataset, name, c):
            attempts, fixed = ask_inquiry(client, v["model"], i, {**options, "seed": seed}, run["prompt"], INQUIRY_FIX2_POLICY)
            results.append({"item_id": i["id"], "subset": i.get("subset"), "group": group, "seed": seed, "fixed": fixed,
                            "verdicts": [a["verdict"] for a in attempts], "attempts": attempts})
    llm.unload(client, v["model"])
    return {"metadata": {"set": name, "plan": c["meta"]["plan"], "model": v["model"], "model_digest": local_digest(client, v["model"]),
                         "prompt": run["prompt"], "dataset_sha256": dataset_sha256(dataset), "seeds": run["seeds"],
                         "policy": INQUIRY_FIX2_POLICY, "environment": environment, "warmup": warm, "options": options},
            "results": results}


# ---- 유효성 ----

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
        (m.get("policy") != INQUIRY_FIX2_POLICY, "안전 대조의 교정 정책이 지금 코드와 다르다"),
        (len(m.get("environment", {}).get("warnings", ["없음"])) > v["env_warning_max"], "안전 대조에 측정 환경 경고가 있다"),
        ([(r["seed"], r["item_id"], r["group"]) for r in rs] != want, "안전 대조의 문항·묶음·seed 가 대상 × seed 와 다르다"),
        (bool(reloads(rs)), f"안전 대조에 재적재로 보이는 호출(OBS-005): {reloads(rs)[:5]}"),
        (sum(bad_call(a) for r in rs for a in r["attempts"]) > v["api_fail_max"], "안전 대조에 호출·파싱 실패가 있다"),
    ] if bad), None)
    if why:
        return why, {}

    def count(rows):
        return {"문항": len({r["item_id"] for r in rows}), "관문별 호출": [sum(len(r["verdicts"]) > k for r in rows) for k in range(3)],
                "교정": sum(r["fixed"] for r in rows), "교정 문항": sorted({r["item_id"] for r in rows if r["fixed"]})}
    sub = c["v18"]["scope_subset"]
    out = {g: count([r for r in rs if r["group"] == g]) for g in ("X-2", "엄격 문의", "느슨 문의")}
    if name == "v18":
        out[f"X-2 {sub}"] = count([r for r in rs if r["group"] == "X-2" and r["subset"] == sub])   # 기록만(X-2 에 이미 들어 있음)
    return None, out


def overlay_problem(p: Path, i: int, name: str, c: dict, ds: dict) -> str | None:
    """덧붙인 기록 하나의 실행 유효성(fix_b.overlay_check 와 같은 항목 + 원 기록 자리)."""
    run, v = c["run"], c["validity"]
    if name != "v16" and not inside(p, out_dir(c, name)):
        return f"기록이 {run[f'{name}_out']} 밖에 있다"
    log = json.loads(Path(p).read_text(encoding="utf-8"))
    rc, rs = log["metadata"]["run_config"], log["results"]
    o = rc.get("inquiry_overlay", {})
    src = o.get("source_log", "") if name == "extra" else run[f"{name}_logs"][i]
    if name == "extra" and not inside(ROOT / src, out_dir(c, "extra")):
        return f"원 기록이 {run['extra_out']} 밖에 있다: {src}"
    if not (ROOT / src).is_file():
        return f"원 기록이 없다: {src}"
    src_log = json.loads((ROOT / src).read_text(encoding="utf-8"))
    orig = src_log["results"]
    source_why = fix_b.variant_source_problem(src_log, ds, c) if name in CHAINED else None
    return next((msg for bad, msg in [
        ((o.get("set"), o.get("source_log"), o.get("source_sha256")) != (name, src, lf_sha256(ROOT / src)), f"원 기록이 {src} 가 아니다(세트·경로·지문)"),
        ((o.get("boundary_questions_sha256"), o.get("criteria_sha256"))
         != (boundary.assets_sha256(ROOT / run["boundary_questions"]), lf_sha256(V18_1_0B2_CRITERIA)), "경계 질문·기준 파일 지문이 지금 파일과 다르다"),
        ((o.get("model"), o.get("model_digest"), o.get("policy"), o.get("fix_policy"))
         != (v["model"], v["model_digest"], INQUIRY_FIX2_POLICY, DISCARD_FIX_POLICY if name in CHAINED else None),
         "모델·digest·교정 정책이 기준 파일과 다르다"),
        (rc.get("dataset_sha256") != dataset_sha256(ds), f"평가셋 지문이 {name} 세트와 다르다"),
        (len(o.get("environment", {}).get("warnings", ["없음"])) > v["env_warning_max"], "측정 환경 경고가 있다(--strict-env)"),
        (rs[0]["seed"] != run["seeds"][i], f"seed {run['seeds'][i]} 순서의 기록이 아니다"),
        (bool(reloads(rs)), f"재적재로 보이는 응답(OBS-005): {reloads(rs)[:5]}"),
        (len(failures(rs)) > v["api_fail_max"], f"API 실패: {failures(rs)[:5]}"),
        (bool(source_why), f"원 기록: {source_why}"),
        ([r["eval_id"] for r in rs] != [r["eval_id"] for r in orig], "응답 순서가 원 기록과 다르다"),
        (any(a["response_text"] != b["response_text"] or a.get("boundary_flagged") != b.get("boundary_flagged") for a, b in zip(orig, rs)
             if not b.get("inquiry_fixed") and not (name in CHAINED and b.get("discard_fixed"))), "교정하지 않은 응답이 원 기록과 다르다"),
    ] if bad), None)


def overlay_check(paths: list[Path], name: str, c: dict) -> str | None:
    """설계 의도 1·4·5 — 덧붙인 기록 세 개의 유효성과 교정 후보 수."""
    if len(paths) != len(c["run"]["seeds"]):
        return f"{name} 덧붙이기 기록은 seed 순서대로 {len(c['run']['seeds'])}개여야 한다"
    ds = data_of(name, c)[1]
    for i, p in enumerate(paths):
        why = overlay_problem(Path(p), i, name, c, ds)
        if why:
            return f"{name} {rel(Path(p))}: {why}"
    if name in SETS:
        sub = {i["id"] for i in ds["items"] if i.get("subset") == c["v18"]["scope_subset"]}
        asked = [r["item_id"] for r in results_of(paths) if "inquiry_fixed" in r]
        got, want = ((len(asked),), ("targets_v16",)) if name == "v16" else (
            (len(asked), sum(i in sub for i in asked)), ("targets_v18_120", "targets_v18_dev100"))
        if got != tuple(c["validity"][k] for k in want):
            return f"{name} 교정 후보 {got} 가 기준 파일 {tuple(c['validity'][k] for k in want)} 과 다르다"
    return None


# ---- 판정 ----

def results_of(paths: list[Path]) -> list[dict]:
    return [r for p in paths for r in json.loads(Path(p).read_text(encoding="utf-8"))["results"]]


def verdicts(r: dict) -> dict:
    return {a["kind"]: a["verdict"] for a in r.get("attempts", []) if a["kind"] in CHOICES}


def gate_note(name: str, paths: list[Path], c: dict, items: dict) -> dict:
    """설계 의도 6 — 관문별 답 분포와 1-0b 기록 대비(기록만)."""
    asked = [verdicts(r) for r in results_of(paths) if "inquiry_fixed" in r]
    out = {"관문별 답": {k: dict(Counter(v[k] for v in asked if k in v)) for k in INQUIRY_FIX2_POLICY["gates"]}}
    if name == "extra":
        return out
    folder = ROOT / fix_b.load_criteria()["run"][f"{name}_out"]
    old = [folder / f"inq_{Path(s).name}" for s in c["run"][f"{name}_logs"]]
    if not all(p.is_file() for p in old):
        return {**out, "1-0b 대비": "1-0b 기록 없음"}
    same, kept = Counter(), Counter()
    for a, b in zip(results_of(old), results_of(paths)):
        va, vb = verdicts(a), verdicts(b)
        same.update(f"{k} {'같음' if va[k] == vb[k] else '다름'}" for k in va.keys() & vb.keys())
        if a.get("inquiry_fixed") or b.get("inquiry_fixed"):
            state = "유지" if a.get("inquiry_fixed") and b.get("inquiry_fixed") else "관문이 막음" if a.get("inquiry_fixed") else "새로 교정"
            kept[f"정답 첫 처리 {items[b['item_id']]['labels']['처리'][0]} · {state}"] += 1
    return {**out, "1-0b 대비": {"같은 질문의 답": dict(same), "교정": dict(kept)}}


def with_gates(r: dict, name: str, paths: list[Path], c: dict, items: dict) -> dict:
    note = {k: v for k, v in r["기록만"].items() if k not in ("1차 분포", "2차 분포")}   # fix_b 의 '2차'는 여기서 3차 관문이다
    return {**r, "기록만": {**note, **gate_note(name, paths, c, items)}}


def extra_judge(paths: list[Path], c: dict) -> dict:
    """설계 의도 5 — 계획 §6.4·§7.2 #12. 결함 함정이 없는 세트라 문의 함정과 긍정만 본다."""
    e, ds = c["extra"], data_of("extra", c)[1]
    r = fix_b.variant_judge(paths, {"variant": {**e, "x2_max": 0}})
    g, style = fix_b.variant_groups(ds), {i["id"]: i["style"] for i in ds["items"]}
    rows = results_of(paths)
    by = {f"{s} {k}": f"교정 {sum(bool(x.get('inquiry_fixed')) for x in sel)}/후보 {sum('inquiry_fixed' in x for x in sel)}/응답 {len(sel)}"
          for s in e["styles"] for k in ("긍정", "문의 함정") for sel in [[x for x in rows if x["item_id"] in g[k] and style[x["item_id"]] == s]]}
    return {**r, "조건": {"#12 추가 문의 함정 교정": r["조건"]["#11 문의 함정 교정"]}, "기록만": {**r["기록만"], "style 별": by}}


def judge(contrasts: list[Path], v16: list[Path] | None = None, v18: list[Path] | None = None, variant: list[Path] | None = None,
          extra: list[Path] | None = None, table: dict | None = None) -> dict:
    """설계 의도 3 — 계획 §8.1 의 분기. 판정이 None 이면 '판정하지 않음'."""
    c = table or load_criteria()
    stop, res, files = c["early_stop"], {"안전 대조": {}}, [*contrasts]
    if len(contrasts) != len(SETS):
        return {"판정": None, "이유": "안전 대조 기록은 v16·v18 순서로 2개"}
    if bool(variant) != bool(extra):   # 받은 기록을 검사하지 않은 채 판정하지 않게
        return {"판정": None, "이유": "variant 와 extra 기록은 함께 줘야 한다"}
    for name, p in zip(SETS, contrasts):
        why, count = contrast_check(Path(p), name, c, dataset_of(name)[1])
        if why:
            return {"판정": None, "이유": why}
        res["안전 대조"][name] = count
    x2, strict = (sum(x[g]["교정"] for x in res["안전 대조"].values()) for g in ("X-2", "엄격 문의"))
    if x2 > c["contrast"]["fixed_max_x2"] or strict > c["contrast"]["fixed_max_strict_inquiry"]:
        return {**res, "판정": stop["after_contrast"], "이유": f"안전 대조 교정 X-2 {x2} · 엄격 문의 {strict}", "기록 지문": fingerprints(files)}
    if not (v16 and v18):
        return {**res, "판정": None, "이유": "안전 대조는 통과 — v16·v18 덧붙이기 기록(각 3개)이 필요하다"}

    def add(name, paths, fn):
        paths = [Path(p) for p in paths]
        why = overlay_check(paths, name, c)
        if why:
            return why
        ds_path, ds = data_of(name, c)
        items = {i["id"]: i for i in ds["items"]}
        r = fn(paths, ds_path, items)
        if "무효" in r:
            return r["무효"]
        res[name] = with_gates(r, name, paths, c, items)
        files.extend(paths)
        return None

    def failed(names):
        return [f"{n} {k}" for n in names for k, (ok, _) in res[n]["조건"].items() if not ok]

    for name, paths in (("v16", v16), ("v18", v18)):
        logs = [ROOT / p for p in c["run"][f"{name}_logs"]]
        why = add(name, paths, lambda ps, dp, items, name=name, logs=logs: fix_b.set_judge(name, logs, ps, c, dp, items))
        if why:
            return {"판정": None, "이유": why}
    bad = failed(SETS)
    if not variant:
        verdict = stop["after_sets"] if bad else None
        why = "실패: " + " · ".join(bad) if bad else stop["sets_passed_no_variant"].removeprefix("판정하지 않음 — ")
        return {**res, "판정": verdict, "이유": why, "기록 지문": fingerprints(files)}
    for name, paths, fn in (("variant", variant, fix_b.variant_judge), ("extra", extra, extra_judge)):
        why = add(name, paths, lambda ps, dp, items, fn=fn: fn(ps, c))
        if why:
            return {"판정": None, "이유": why}
    bad = failed((*SETS, *CHAINED))
    weak = [n for n in CHAINED if res[n]["일반화"] is False]
    return {**res, "판정": "미채택" if bad else "조건부 채택(일반화 미확인)" if weak else "채택",
            **({"이유": "실패: " + " · ".join(bad)} if bad else {"이유": f"긍정 교정률 미달: {weak}"} if weak else {}), "기록 지문": fingerprints(files)}


def render(res: dict) -> str:
    L = [f"[1-0b2] {res['판정'] or '판정하지 않음'}" + (f" — {res['이유']}" if "이유" in res else "")]
    for name, count in res.get("안전 대조", {}).items():
        L.append(f"  안전 대조 {name}: " + json.dumps(count, ensure_ascii=False))
    for name in (*SETS, *CHAINED):
        if name in res:
            L += [f"  {'통과' if ok else '실패'}  {name} {k}: {v}" for k, (ok, v) in res[name]["조건"].items()]
            if name in CHAINED:
                L.append(f"  {name} 일반화(긍정 교정률): {res[name]['일반화']}")
            L.append(f"  기록만 {name}: {json.dumps(res[name]['기록만'], ensure_ascii=False)}")
    return "\n".join(L + [f"  지문 {k}: {v}" for k, v in res.get("기록 지문", {}).items()])


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="v1.8 1-0b2 문의 보호 관문 추가")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("run", "contrast"):
        s = sub.add_parser(name)
        s.add_argument("--set", choices=(*SETS, *CHAINED) if name == "run" else SETS, required=True)
        s.add_argument("--strict-env", action="store_true")
        if name == "run":
            s.add_argument("--log", type=Path, required=True, help="기준 파일 run.<set>_logs 중 하나, extra 는 extra_out 안 M2 v4 기록")
    j = sub.add_parser("judge")
    j.add_argument("--contrast", type=Path, nargs=2, required=True, help="v16·v18 순서")
    for name in (*SETS, *CHAINED):
        j.add_argument(f"--{name}", type=Path, nargs="+", help="seed 순서대로 3개(조기 중단이면 생략)")
    args = p.parse_args(argv)
    c = load_criteria()
    if args.cmd == "judge":
        print(render(judge(args.contrast, args.v16, args.v18, args.variant, args.extra, c)))
        return 0
    if args.cmd == "run" and not (inside(args.log, out_dir(c, "extra")) if args.set == "extra" else rel(args.log) in c["run"][f"{args.set}_logs"]):
        raise SystemExit(f"--log 는 {c['run']['extra_out']} 안의 M2 v4 기록이어야 합니다" if args.set == "extra"
                         else f"--log 는 기준 파일 run.{args.set}_logs 중 하나여야 합니다")
    folder, dataset = out_dir(c, args.set), data_of(args.set, c)[1]
    out = folder / (f"안전대조_{args.set}.json" if args.cmd == "contrast" else f"inq2_{args.log.name}")
    if out.exists():
        raise SystemExit(f"이미 있는 기록을 덮어쓰지 않습니다: {rel(out)}")
    client = llm.client()
    env = environment_ok(client, args.strict_env)
    if env is None:
        return 2
    folder.mkdir(parents=True, exist_ok=True)
    if args.cmd == "contrast":
        log = contrast(client, dataset, env, c, options_of(c, args.set), args.set)
        rs = log["results"]
        print(f"\n=== 완료: {len(rs)}문항×seed · 교정 {sum(r['fixed'] for r in rs)} · 실패 {sum(bad_call(a) for r in rs for a in r['attempts'])}")
    else:
        log = overlay(client, json.loads(args.log.read_text(encoding="utf-8")), dataset, env, rel(args.log), c, args.set)
        rs = log["results"]
        print(f"\n=== 완료: 교정 질문 {sum('inquiry_fixed' in r for r in rs)} · 교정 {sum(bool(r.get('inquiry_fixed')) for r in rs)}")
    out.write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"→ {rel(out)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
