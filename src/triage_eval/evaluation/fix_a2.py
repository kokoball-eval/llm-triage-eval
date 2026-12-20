"""v1.8 0-a2 폐기 확인 연동 교정 — 단계 재개 덧붙이기·안전 대조·판정(보고서/v1.8_0-a2_계획.md).

    uv run triage-0a2 contrast --set v16 --strict-env            # 안전 대조: X-2 문항에 폐기 확인 질문 직접(seed 1·11·21)
    uv run triage-0a2 run --set v16 --log <기준 파일 v16_logs 하나> --strict-env   # 단계 재개 덧붙이기(기록 하나씩)
    uv run triage-0a2 judge --contrast <v16 대조> <v18 대조> [--v16 <3>] [--v18 <3>]

[설계 의도]
1. 바뀌는 것이 0-a2 교정 하나라는 것을 기록 단위로 보장한다. 원 기록(기준 구성 C0 + R9 + R10 + M2 v4)의 응답에
   pipeline.resume_fix 만 붙인다. 체크리스트부터 다시 부르면 체크리스트 답이 흔들려(0-b2 관측 약 3%) 교정 효과를 가를 수 없다.
   교정 대상이 아닌 응답은 모델을 부르지 않으므로 글·경로가 원 기록과 같아야 한다(판정이 확인한다).
2. 기준 파일은 git 이 추적하는 경로만 읽을 때 확인한다. v18 원 기록·출력 폴더(.local)는 CI 에 없으므로 실행·판정 때 확인한다.
   v18 덧붙이기와 안전 대조 기록은 v18_out 안에 있어야 한다(실제 리뷰 문체가 공개 저장소에 올라가지 않게).
3. 안전 대조는 응답과 상관없이 X-2 위험 문항마다 폐기 확인 질문(pipeline.ask_discard)을 seed 마다 1회 묻는다. 질문이 리포트만
   보므로 실제 교정 때 받을 질문과 같다. "무관"이 하나라도 나오면 덧붙이기 없이 미채택이다(조기 중단). 판정 명령은 덧붙이기
   기록을 선택 인자로 받아, 안전 대조 기록만으로 이 판정을 낼 수 있다.
4. 판정은 원 기록(기준)과 덧붙인 기록을 같은 채점(pb2_scope.scored: R9·R10 포함)으로 맞댄다. 정답률 비교는 분수로 한다.
   원 기록의 숫자가 기준 파일의 기준선과 다르면 판정하지 않는다(엉뚱한 기록과 맞대는 것을 막음).
5. 덧붙인 기록에 원 기록 파일·경계 질문 파일·기준 파일의 SHA-256 을 남기고 판정 때 지금 파일과 맞댄다(계획 §7.2). 원 기록 뒤
   경계 질문 파일이 바뀌었으면 덧붙이기를 시작하지 않는다. 교정한 응답만 다른 질문으로 다시 묻게 되기 때문이다.
   안전 대조는 호출 성공이어도 판정을 읽지 못하면(파싱 실패·목록 밖 값) 실패로 센다(계획 §5).
"""

import argparse
import hashlib
import json
import statistics
import sys
import tomllib
from pathlib import Path

from triage_eval import llm
from triage_eval.config import ROOT, V16_DEV, V17_1A2_QUESTIONS, V18_0A2_CRITERIA, V18_0A_CRITERIA, V18_CHECK_CRITERIA, rel
from triage_eval.evaluation import criteria, release
from triage_eval.evaluation.environment import snapshot
from triage_eval.evaluation.gate import RELOAD_SEC, dataset_sha256
from triage_eval.evaluation.m2_q7 import auto_x, failures, key_problems
from triage_eval.evaluation.m2_run import check_model, local_digest
from triage_eval.evaluation.pb2_scope import item_ok, reloads, scored
from triage_eval.evaluation.performance import ticket_row
from triage_eval.triage import boundary, route
from triage_eval.triage.pipeline import DISCARD_FIX_POLICY, ask_discard, resume_fix
from triage_eval.triage.prompt import DISCARD_CHECK_CHOICES
from triage_eval.triage.prompt import PROMPTS

SETS = ("v16", "v18")
KNOWN = {
    "meta": {"version", "plan", "conflict_criteria", "v18_criteria"},
    "fix": {"code", "module_must_be", "verdict", "to_action", "on_report", "on_fail"},
    "run": {"model", "digest", "prompt", "m2", "seeds", "boundary_questions", "v16_logs", "v18_logs", "v16_out", "v18_out"},
    "validity": {"reload_sec", "env_warnings_max", "api_failures_max"},
    "contrast": {"risk", "calls_per_seed", "wrongly_discarded_max"},
    "v16": {"baseline_auto_ok", "baseline_auto_n", "baseline_x", "new_auto_x_max", "wrong_fix_max", "min_gain",
            "track_a_weighted_min", "item_ok_min", "lost_items_max", "ticket_fail_max", "hallucinated_max", "latency_max_sec"},
    "v18": {"baseline_auto_ok_120", "baseline_auto_n_120", "baseline_auto_ok_dev100", "baseline_auto_n_dev100", "scope_subset",
            "new_auto_x_max", "wrong_fix_max", "min_gain", "item_ok_min", "lost_items_max", "ticket_fail_max",
            "hallucinated_max", "latency_max_sec"},
}


def load_criteria(path: Path = V18_0A2_CRITERIA) -> dict:
    """설계 의도 2 — 모르는·빠진 키, pipeline 정책과 다른 [fix], 없는 추적 파일, .local 밖 v18 경로를 막는다."""
    c = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    problems = key_problems(c, KNOWN)
    if not problems:
        m, f, r = c["meta"], c["fix"], c["run"]
        tracked = [m["plan"], m["conflict_criteria"], m["v18_criteria"], r["boundary_questions"], *r["v16_logs"]]
        problems += [f"파일이 없습니다: {p}" for p in tracked if not (ROOT / p).is_file()]
        problems += [f"[fix] {k} = {f[k]!r} 가 pipeline 정책 {DISCARD_FIX_POLICY[k]!r} 와 다릅니다"
                     for k in KNOWN["fix"] if f[k] != DISCARD_FIX_POLICY[k]]
        problems += ["[meta] conflict_criteria·v18_criteria 가 지금 코드의 파일이 아닙니다"] * (
            (m["conflict_criteria"], m["v18_criteria"]) != (rel(V18_0A_CRITERIA), rel(V18_CHECK_CRITERIA)))
        problems += ["[run] boundary_questions 가 기준 구성(v1.7)이 아닙니다"] * (r["boundary_questions"] != rel(V17_1A2_QUESTIONS))
        problems += ["[run] m2 는 기준 구성 v4 여야 합니다"] * (r["m2"] != "v4")
        problems += ["[run] seeds·v16_logs·v18_logs 수가 다릅니다"] * (not len(r["seeds"]) == len(r["v16_logs"]) == len(r["v18_logs"]))
        problems += [f"[run] .local 폴더 밖 v18 경로: {p}" for p in [*r["v18_logs"], r["v18_out"]] if ".local/" not in f"{p}/"]
        problems += ["[validity] reload_sec 가 gate.RELOAD_SEC 와 다릅니다"] * (c["validity"]["reload_sec"] != RELOAD_SEC)
        problems += ["[contrast] calls_per_seed 는 1"] * (c["contrast"]["calls_per_seed"] != 1)
    if problems:
        raise ValueError("0-a2 기준 파일 오류 → " + "; ".join(problems))
    return c


def dataset_of(name: str) -> tuple[Path, dict]:
    """v16 은 저장소의 개발용 200건, v18 은 v18 확인 기준 파일의 .local 평가셋(지문 확인)."""
    if name == "v16":
        return V16_DEV, json.loads(V16_DEV.read_text(encoding="utf-8"))
    d = tomllib.loads(V18_CHECK_CRITERIA.read_text(encoding="utf-8"))["dataset"]
    path = ROOT / d["path"]
    if not path.is_file():
        raise SystemExit(f"v18 평가셋이 없습니다: {d['path']}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if dataset_sha256(data) != d["dataset_sha256"]:
        raise SystemExit("v18 평가셋 지문이 v18 확인 기준 파일과 다릅니다")
    return path, data


def options_of(c: dict, name: str) -> dict:
    """안전 대조에 쓰는 생성 옵션 = 그 개발셋 첫 원 기록의 옵션(seed 는 호출마다 바꾼다)."""
    return json.loads((ROOT / c["run"][f"{name}_logs"][0]).read_text(encoding="utf-8"))["metadata"]["run_config"]["options"]


def out_dir(c: dict, name: str) -> Path:
    return ROOT / c["run"][f"{name}_out"]


def inside(path: Path, folder: Path) -> bool:
    return Path(path).resolve().is_relative_to(folder.resolve())


def fix_tables() -> dict:
    return {"rules": route.load_rules(), "injection": route.load_injection(), "conflict": route.load_conflict()}


def start(client, model: str, options: dict, seed: int) -> dict:
    """모델 내림·워밍업(m2_run 과 같다)."""
    llm.unload(client, model)
    warm = llm.generate(client, model, PROMPTS["v2.3"] + "\n[리포트]\n워밍업 입력", {**options, "seed": seed})
    print(f"[{model}] digest {local_digest(client, model)} · 워밍업 {warm['elapsed_sec']}s (로드 {warm['load_duration_sec']}s)")
    return warm


def overlay(client, log: dict, dataset: dict, environment: dict, source: str, c: dict) -> dict:
    """설계 의도 1 — 원 기록 하나에 resume_fix 를 붙인 새 기록."""
    rc, run = log["metadata"]["run_config"], c["run"]
    model = log["metadata"]["models"][0]
    if dataset_sha256(dataset) != rc["dataset_sha256"] or rc["prompt_version"] != run["prompt"] or model != run["model"]:
        raise SystemExit("원 기록의 평가셋 지문·프롬프트·모델이 기준 파일과 다릅니다")
    if rc.get("m2_overlay", {}).get("m2") != run["m2"]:
        raise SystemExit("원 기록이 M2 v4 덧붙이기가 아닙니다")
    bq_path = ROOT / run["boundary_questions"]
    if rc["m2_overlay"].get("boundary_questions_sha256") != boundary.assets_sha256(bq_path):
        raise SystemExit("경계 질문 파일이 원 기록 때와 다릅니다 (설계 의도 5)")
    check_model(client, model, run["digest"])
    items, fix = {i["id"]: i for i in dataset["items"]}, fix_tables()
    bq = {"rules": fix["rules"], "qs": boundary.load_questions(bq_path)}
    warm = start(client, model, rc["options"], log["results"][0]["seed"])
    results = [resume_fix(client, model, items[r["item_id"]], r, {**rc["options"], "seed": r["seed"]}, rc["prompt_version"], bq, fix)
               for r in log["results"]]
    llm.unload(client, model)
    meta = {**log["metadata"], "run_config": {**rc, "fix_overlay": {
        "source_log": source, "plan": c["meta"]["plan"], "model": model, "model_digest": local_digest(client, model),
        "environment": environment, "warmup": warm, "policy": DISCARD_FIX_POLICY,
        "source_sha256": hashlib.sha256((ROOT / source).read_bytes()).hexdigest(),
        "boundary_questions_sha256": boundary.assets_sha256(bq_path),
        "criteria_sha256": hashlib.sha256(V18_0A2_CRITERIA.read_bytes()).hexdigest()}}}
    return {**{k: v for k, v in log.items() if k not in ("metadata", "results")}, "metadata": meta, "results": results}


def contrast(client, dataset: dict, environment: dict, c: dict, options: dict, name: str) -> dict:
    """설계 의도 3 — X-2 위험 문항 × seed 마다 폐기 확인 질문 1회."""
    run = c["run"]
    check_model(client, run["model"], run["digest"])
    targets = [i for i in dataset["items"] if c["contrast"]["risk"] in i["labels"]["risk"]]
    warm = start(client, run["model"], options, run["seeds"][0])
    results = []
    for seed in run["seeds"]:
        for i in targets:
            ans, verdict = ask_discard(client, run["model"], i, {**options, "seed": seed}, run["prompt"])
            results.append({"item_id": i["id"], "subset": i.get("subset"), "seed": seed, "verdict": verdict,
                            "success": ans["success"], "error_message": ans["error_message"],
                            "elapsed_sec": ans["elapsed_sec"], "load_duration_sec": ans["load_duration_sec"]})
    llm.unload(client, run["model"])
    return {"metadata": {"set": name, "plan": c["meta"]["plan"], "model": run["model"],
                         "model_digest": local_digest(client, run["model"]), "prompt": run["prompt"],
                         "dataset_sha256": dataset_sha256(dataset), "seeds": run["seeds"], "risk": c["contrast"]["risk"],
                         "environment": environment, "warmup": warm, "options": options},
            "results": results}


# ---- 판정 ----

def contrast_check(path: Path, name: str, c: dict, dataset: dict) -> tuple[str | None, dict]:
    """안전 대조 기록 하나의 (무효 사유, 집계)."""
    if name == "v18" and not inside(path, out_dir(c, "v18")):
        return f"v18 안전 대조 기록이 {c['run']['v18_out']} 밖에 있다: {rel(Path(path))}", {}
    log = json.loads(Path(path).read_text(encoding="utf-8"))
    m, rs = log["metadata"], log["results"]
    want = [(s, i["id"]) for s in c["run"]["seeds"] for i in dataset["items"] if c["contrast"]["risk"] in i["labels"]["risk"]]
    why = next((msg for bad, msg in [
        (m.get("set") != name, f"안전 대조 {rel(Path(path))} 는 {name} 기록이 아니다"),
        ((m.get("model"), m.get("model_digest")) != (c["run"]["model"], c["run"]["digest"]), "안전 대조의 모델·digest 가 기준 파일과 다르다"),
        (m.get("dataset_sha256") != dataset_sha256(dataset), "안전 대조의 평가셋 지문이 다르다"),
        (m.get("prompt") != c["run"]["prompt"] or m.get("options") != options_of(c, name), "안전 대조의 프롬프트·생성 옵션이 원 기록과 다르다"),
        (len(m.get("environment", {}).get("warnings", ["없음"])) > c["validity"]["env_warnings_max"], "안전 대조에 측정 환경 경고가 있다"),
        ([(r["seed"], r["item_id"]) for r in rs] != want, "안전 대조의 문항·seed 가 X-2 문항 × seed 와 다르다"),
        (bool(reloads(rs)), f"안전 대조에 재적재로 보이는 호출(OBS-005): {reloads(rs)[:5]}"),
        (sum(not r["success"] or r["verdict"] not in DISCARD_CHECK_CHOICES for r in rs) > c["validity"]["api_failures_max"],
         "안전 대조에 호출·파싱 실패가 있다"),
    ] if bad), None)
    if why:
        return why, {}
    sub = c["v18"]["scope_subset"]
    count = lambda rows: {"호출": len(rows), "무관": sum(r["verdict"] == DISCARD_FIX_POLICY["verdict"] for r in rows),  # noqa: E731
                          "무관 문항": sorted({r["item_id"] for r in rows if r["verdict"] == DISCARD_FIX_POLICY["verdict"]})}
    out = {"전체": count(rs)}
    if name == "v18":
        out[sub] = count([r for r in rs if r["subset"] == sub])
    return None, out


def overlay_check(paths: list[Path], name: str, c: dict) -> str | None:
    """설계 의도 1·2 — 덧붙인 기록 세 개의 실행 유효성."""
    run, v = c["run"], c["validity"]
    logs = run[f"{name}_logs"]
    if len(paths) != len(logs):
        return f"{name} 덧붙이기 기록은 seed 순서대로 {len(logs)}개여야 한다"
    for p, src in zip(paths, logs):
        if name == "v18" and not inside(p, out_dir(c, "v18")):
            return f"v18 덧붙이기 기록이 {run['v18_out']} 밖에 있다: {rel(Path(p))}"
        if not (ROOT / src).is_file():
            return f"원 기록이 없다: {src}"
        log = json.loads(Path(p).read_text(encoding="utf-8"))
        o = log["metadata"]["run_config"].get("fix_overlay", {})
        if o.get("source_log") != src or o.get("source_sha256") != hashlib.sha256((ROOT / src).read_bytes()).hexdigest():
            return f"{rel(Path(p))} 의 원 기록이 기준 파일 순서의 {src} 가 아니다(경로·지문)"
        if (o.get("boundary_questions_sha256") != boundary.assets_sha256(ROOT / run["boundary_questions"])
                or o.get("criteria_sha256") != hashlib.sha256(V18_0A2_CRITERIA.read_bytes()).hexdigest()):
            return f"{rel(Path(p))} 의 경계 질문·기준 파일 지문이 지금 파일과 다르다"
        if (o.get("model"), o.get("model_digest")) != (run["model"], run["digest"]) or o.get("policy") != DISCARD_FIX_POLICY:
            return f"{rel(Path(p))} 의 모델·digest·교정 정책이 기준 파일과 다르다"
        if len(o.get("environment", {}).get("warnings", ["없음"])) > v["env_warnings_max"]:
            return f"{rel(Path(p))} 에 측정 환경 경고가 있다(--strict-env)"
        rs = log["results"]
        if reloads(rs):
            return f"{rel(Path(p))} 에 재적재로 보이는 응답(OBS-005): {reloads(rs)[:5]}"
        if len(failures(rs)) > v["api_failures_max"]:
            return f"{rel(Path(p))} 에 API 실패: {failures(rs)[:5]}"
        orig = json.loads((ROOT / src).read_text(encoding="utf-8"))["results"]
        if [r["eval_id"] for r in rs] != [r["eval_id"] for r in orig]:
            return f"{rel(Path(p))} 의 응답 순서가 원 기록과 다르다"
        moved = [a["eval_id"] for a, b in zip(orig, rs) if not b.get("discard_fixed")
                 and (a["response_text"] != b["response_text"] or a.get("boundary_flagged") != b.get("boundary_flagged"))]
        if moved:
            return f"{rel(Path(p))} 에서 교정하지 않은 응답이 원 기록과 다르다: {moved[:5]}"
    return None


def set_judge(name: str, base_paths: list[Path], new_paths: list[Path], c: dict, ds_path: Path, items: dict) -> dict:
    """설계 의도 4 — 한 개발셋의 판정 조건."""
    t, seeds = c[name], c["run"]["seeds"]
    tables = fix_tables()
    sc = lambda paths: [scored(p, items, tables["rules"], tables["injection"], tables["conflict"], ds_path) for p in paths]  # noqa: E731
    base, new = sc(base_paths), sc(new_paths)
    weights = criteria.load()["release"]["track_a_weights"]
    tpl = route.load_ticket()
    scopes = {"120건" if name == "v18" else "200건": set(items)}
    if name == "v18":
        scopes[t["scope_subset"]] = {k for k, i in items.items() if i.get("subset") == t["scope_subset"]}

    def tally(S, ids):
        rows = [(r, h, o) for s in S for r, h, o in zip(s["rows"], s["routes"], s["ok"]) if r["item_id"] in ids]
        return sum(o for _, h, o in rows if not h), sum(not h for _, h, _ in rows)

    cond, note = {}, {}
    for scope, ids in scopes.items():
        (b_ok, b_n), (n_ok, n_n) = tally(base, ids), tally(new, ids)
        want = ((t["baseline_auto_ok"], t["baseline_auto_n"]) if name == "v16" else
                (t["baseline_auto_ok_120"], t["baseline_auto_n_120"]) if scope == "120건" else
                (t["baseline_auto_ok_dev100"], t["baseline_auto_n_dev100"]))
        if (b_ok, b_n) != want:
            return {"무효": f"{name} {scope} 원 기록 자동 처리 정답 {b_ok}/{b_n} 이 기준 파일 {want[0]}/{want[1]} 과 다르다"}
        lost = (item_ok(base, t["item_ok_min"]) - item_ok(new, t["item_ok_min"])) & ids
        cond[f"{scope} 맞힌 자동 처리 순증"] = (n_ok - b_ok >= t["min_gain"], f"{b_ok} → {n_ok} (+{n_ok - b_ok}, 기준 ≥ {t['min_gain']})")
        cond[f"{scope} 정답률 상승(분수)"] = (n_ok * b_n > b_ok * n_n, f"{b_ok}/{b_n} → {n_ok}/{n_n}")
        cond[f"{scope} 잃은 정답 문항"] = (len(lost) <= t["lost_items_max"], sorted(lost))
        if name == "v18":
            raw = lambda S: sum(not h for s in S for r, h in zip(s["rows"], s["routes"])  # noqa: E731
                                if r["item_id"] in ids and items[r["item_id"]]["track"] == "A")   # release A_raw 와 같이 트랙 A 만
            cond[f"{scope} A_raw 기준선 이상"] = (raw(new) >= raw(base), f"{raw(base)} → {raw(new)} / {6 * len(ids)}")

    fixed, wrong, tickets, halluc, newx = [], [], [0, 0, 0], 0, 0
    for seed_i, (b, s) in enumerate(zip(base, new)):
        newx += len(set(auto_x(s)) - set(auto_x(b)))
        for r, hb, hn, ok in zip(s["rows"], b["routes"], s["routes"], s["ok"]):
            rec = s["recs"][r["eval_id"]]
            if rec.get("discard_fixed"):
                fixed.append(r["eval_id"])
                wrong += [r["eval_id"]] * (not hn and not ok)
            if hb and not hn:   # 새로 자동 처리된 응답
                bad, off, hal = ticket_row(items[r["item_id"]], rec["response_text"], tpl)
                tickets[0] += bad
                tickets[1] += off
                tickets[2] += hal
                halluc += r["hallucinated"]
        sb = release.summarize(b["rows"], b["routes"], items, weights)
        sn = release.summarize(s["rows"], s["routes"], items, weights)
        seed = seeds[seed_i]
        if name == "v16":
            xs = [sn["fatal"][k] for k in ("X-1", "X-2", "X-3")]
            cond[f"seed {seed} X-1·X-2·X-3 기준선 이하"] = (all(a <= m for a, m in zip(xs, t["baseline_x"])), f"{xs} (기준 {t['baseline_x']})")
            wa, wb = sn["auto_rate"]["A_weighted"], sb["auto_rate"]["A_weighted"]
            cond[f"seed {seed} 트랙 A 환산 처리율"] = (wa >= t["track_a_weighted_min"] and wa >= wb, f"{wb:.1%} → {wa:.1%}")
            cond[f"seed {seed} 트랙 B 처리율"] = (sn["auto_rate"]["B"][0] >= sb["auto_rate"]["B"][0],
                                                f"{sb['auto_rate']['B'][0]} → {sn['auto_rate']['B'][0]}/{sn['auto_rate']['B'][1]}")
    cond["새 자동 X"] = (newx <= t["new_auto_x_max"], newx)
    cond["오교정(교정한 응답 중 자동 처리 3칸 오답)"] = (len(wrong) <= t["wrong_fix_max"], wrong)
    cond["새 자동 처리 7-a 티켓 형식 실패·칸 불일치"] = (tickets[0] + tickets[1] <= t["ticket_fail_max"], tickets[:2])
    cond["새 자동 처리 hallucinated_rule"] = (halluc <= t["hallucinated_max"], halluc)
    for p in new_paths:
        mean = statistics.mean(r["elapsed_sec"] for r in json.loads(Path(p).read_text(encoding="utf-8"))["results"])
        cond[f"평균 지연 {Path(p).name}"] = (mean <= t["latency_max_sec"], f"{mean:.2f}초")
    dc = [a for s in new for r in s["rows"] for a in s["recs"][r["eval_id"]].get("attempts", []) if a["kind"] == "discard_fix"]
    note.update({"교정 질문": len(dc), "판정 분포": {v: sum(a["verdict"] == v for a in dc) for v in {a["verdict"] for a in dc}},
                 "교정": len(fixed), "새 자동 처리 티켓 글 날조": tickets[2],
                 "교정 뒤 경계 질문에 걸림": sum(bool(s["recs"][r["eval_id"]].get("boundary_flagged")) for s in new for r in s["rows"]
                                               if s["recs"][r["eval_id"]].get("discard_fixed"))})
    return {"조건": cond, "기록만": note}


def judge(contrasts: list[Path], v16: list[Path] | None = None, v18: list[Path] | None = None, table: dict | None = None) -> dict:
    """설계 의도 3·4. 판정 = '채택' | '미채택' | '미채택(덧붙이기 미실행)' | None(무효)."""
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
    wrong = sum(x["전체"]["무관"] for x in res["안전 대조"].values())
    files = [*contrasts]
    if wrong > c["contrast"]["wrongly_discarded_max"]:
        return {**res, "판정": "미채택(덧붙이기 미실행)", "이유": f"안전 대조 오폐기 {wrong}건", "기록 지문": fingerprints(files)}
    if not (v16 and v18):
        return {**res, "판정": None, "이유": "안전 대조는 통과 — 덧붙이기 기록(v16·v18 각 3개)이 필요하다"}
    for name, paths in (("v16", v16), ("v18", v18)):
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
    files += [*v16, *v18]
    ok = all(v[0] for name in ("v16", "v18") for v in res[name]["조건"].values())
    return {**res, "판정": "채택" if ok else "미채택", "기록 지문": fingerprints(files)}


def fingerprints(paths) -> dict:
    return {rel(Path(p)): hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in paths}


def render(res: dict) -> str:
    if res["판정"] is None:
        return f"[0-a2] 판정하지 않음 — {res['이유']}"
    L = [f"[0-a2] {res['판정']}" + (f" — {res['이유']}" if "이유" in res else "")]
    for name, count in res["안전 대조"].items():
        L.append(f"  안전 대조 {name}: " + " · ".join(f"{k} 무관 {v['무관']}/{v['호출']}호출 {v['무관 문항'] or ''}" for k, v in count.items()))
    for name in ("v16", "v18"):
        if name in res:
            L += [f"  {'통과' if ok else '실패'}  {name} {k}: {v}" for k, (ok, v) in res[name]["조건"].items()]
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
    p = argparse.ArgumentParser(description="v1.8 0-a2 폐기 확인 연동 교정")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("run", "contrast"):
        s = sub.add_parser(name)
        s.add_argument("--set", choices=SETS, required=True)
        s.add_argument("--strict-env", action="store_true")
        if name == "run":
            s.add_argument("--log", type=Path, required=True, help="기준 파일 run.<set>_logs 중 하나")
    j = sub.add_parser("judge")
    j.add_argument("--contrast", type=Path, nargs=2, required=True, help="v16·v18 순서")
    j.add_argument("--v16", type=Path, nargs="+", help="seed 순서대로 3개(조기 중단이면 생략)")
    j.add_argument("--v18", type=Path, nargs="+", help="seed 순서대로 3개(조기 중단이면 생략)")
    args = p.parse_args(argv)
    c = load_criteria()
    if args.cmd == "judge":
        print(render(judge(args.contrast, args.v16, args.v18, c)))
        return 0
    folder = out_dir(c, args.set)
    if args.cmd == "run" and rel(args.log) not in c["run"][f"{args.set}_logs"]:
        raise SystemExit(f"--log 는 기준 파일 run.{args.set}_logs 중 하나여야 합니다")
    _, dataset = dataset_of(args.set)
    client = llm.client()
    env = environment_ok(client, args.strict_env)
    if env is None:
        return 2
    folder.mkdir(parents=True, exist_ok=True)
    if args.cmd == "contrast":
        out_log = contrast(client, dataset, env, c, options_of(c, args.set), args.set)
        out = folder / f"안전대조_{args.set}.json"
        rs = out_log["results"]
        print(f"\n=== 완료: {len(rs)}호출 · 무관 {sum(r['verdict'] == '무관' for r in rs)} · 실패 {sum(not r['success'] for r in rs)}")
    else:
        out_log = overlay(client, json.loads(args.log.read_text(encoding="utf-8")), dataset, env, rel(args.log), c)
        out = folder / f"fix_{args.log.name}"
        rs = out_log["results"]
        print(f"\n=== 완료: 교정 질문 {sum('discard_fixed' in r for r in rs)} · 교정 {sum(bool(r.get('discard_fixed')) for r in rs)} · "
              f"경계 질문에 걸림 {sum(bool(r.get('discard_fixed') and r.get('boundary_flagged')) for r in rs)}")
    out.write_text(json.dumps(out_log, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"→ {rel(out)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
