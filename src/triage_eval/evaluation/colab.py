"""v2.3.0 Colab L4 참고선 측정의 기준 파일(기준/v2.3.0_colab_기준.toml) 읽기 — 계획: 보고서/v2.3.0/v2.3.0_colab_계획.md

실행은 triage-run 이 한다(기준 파일의 [pipeline]·[data] 와 같은 값을 명령줄로 준다).

    uv run python -m triage_eval.evaluation.colab   # 실행 뒤 기록 검증과 비교표(표 A·표 B·A-3 분기). 모델을 부르지 않는다

[설계 의도]
1. triage-run 은 이 파일을 읽지 않고 명령줄 인자와 코드의 값으로 돈다. 그래서 파일에 적은 값이 코드가 실제로 쓰는 값(생성 옵션·경계 질문
   파일·반복 수·재적재 기준)이나 서비스 구성(config.SERVICE)과 다르면 거부한다. 막는 것은 파일과 코드가 어긋나는 일뿐이다.
   명령줄에 준 값(seed·--m2·--fix 등)이 맞았는지는 실행 뒤 기록의 run_config 로 확인한다.
2. 파일 지문은 줄바꿈을 LF 로 맞춘 값이다(criteria 설계 의도 2). 평가셋 지문이 실행 기록의 dataset_sha256 과 다른 것은 계산이 다르기
   때문이다(기록은 내용을 정렬해 계산한다, gate.dataset_sha256).
3. out_dir 은 실행 전에는 없는 것이 정상이라 있는지 보지 않는다. 데이터/실행기록/ 바로 아래의 공개 폴더인지만 본다.
4. 집계 전에 두 절반의 기록이 계획 §4 의 조건을 지켰는지 본다. 하나라도 어긋나면 이유만 적고 숫자를 내지 않는다. 실행 조건은 몇 칸만
   고르지 않고 12B 기준선 기록과 통째로 비교한다(swap 설계 의도 5). 호출 집계는 실행기가 센 값을 믿기만 하지 않고, 응답마다 남은
   호출 수·적재 시간·생각 글자 수와도 맞댄다. 조건 4 의 GPU 이름·실제 VRAM 은 따로 남긴 CSV 가
   유실돼 확인하지 못한다(결과 보고서 §1.3).
5. 합격·불합격은 내지 않는다. 이 측정은 참고선이고 합격선을 정한 적이 없다(기준 파일 role). 채점은 기존 함수를 그대로 쓴다
   (pb2_scope.scored·swap.tally·release.summarize). 집계 코드는 실행 뒤에 썼으므로 지표를 새로 만들지 않기 위해서다.
6. 분기는 응답 단위다. 조건에 걸린 응답은 같은 문항·회차·seed 의 큰 모델 최종 답과 그 답에 걸린 규칙으로 통째로 바꾼다. 칸을 섞지
   않는다(상위 계획 §3.4). 이론 상한은 보낸 응답이 모두 맞았다고 칠 때의 값이다.
7. 주입 짝에서 지시가 섞인 쪽은 R9 신호로 고른다. 평가셋에는 어느 쪽인지 적힌 칸이 없다.
8. 12B 와의 차이에는 묶음을 다시 뽑는 부트스트랩 구간을 붙인다. 같은 원인 묶음의 문항은 함께 맞고 함께 틀리므로 문항이 아니라
   묶음이 단위다(release 설계 의도 4). 계획에 없던 값이라 읽는 데만 쓴다.
"""

import json
import random
import sys
import tomllib
from pathlib import Path
from statistics import quantiles

from triage_eval.config import (LOGS, MODEL_PROFILES, OPTIONS, REPEAT, ROOT, SERVICE, V16_DEV, V17_1A2_QUESTIONS, V18_0A2_CRITERIA,
                                V230_COLAB_CRITERIA, rel)
from triage_eval.contracts import check_format
from triage_eval.evaluation import criteria, release, runner
from triage_eval.evaluation.criteria import lf_sha256
from triage_eval.evaluation.fix_a2 import fix_tables
from triage_eval.evaluation.gate import RELOAD_SEC, dataset_sha256
from triage_eval.evaluation.m2_q7 import failures, key_problems
from triage_eval.evaluation.pb2_scope import reloads, scored
from triage_eval.evaluation.score import JUDGED, score_one
from triage_eval.evaluation.swap import FREE, per100, stale, tally
from triage_eval.triage import route
from triage_eval.triage.pipeline import run_config
from triage_eval.triage.prompt import PROMPT_VERSION

KNOWN = {
    "meta": {"version", "plan", "role", "affects_release_gate", "sealed_sets", "deviations_from_parent"},
    "pipeline": {"prompt", "m2", "boundary", "boundary_questions", "boundary_questions_sha256", "fix_a2", "fix_criteria", "think",
                 "temperature", "num_predict", "num_ctx"},
    "data": {"dataset", "dataset_sha256", "split", "seed", "repeat", "halves", "responses", "ollama_version", "gpu", "out_dir"},
    "baseline": {"local_12b_log", "local_12b_sha256", "local_12b_digest", "local_12b_pipeline",
                 "prev_7b_log", "prev_7b_sha256", "prev_7b_digest", "prev_7b_pipeline"},
    "validity": {"max_call_failures", "max_reloads", "reload_sec", "forbid_none_load_duration", "check_all_subcalls", "max_thinking_chars",
                 "record_nvidia_smi_vram_at_num_ctx", "require_same_half_metadata", "require_disjoint_complete_halves",
                 "allow_missing_out_dir_before_run", "verify_linux_strict_env", "obs_004_split_order_caveat", "strict_env"},
    "branching": {"candidates", "cross_check_halves", "reference_only"},
}
CANDIDATE = {"rank", "model", "digest", "required_ollama_probe"}


def value_problems(c: dict) -> list[str]:
    """설계 의도 1·3 — 코드와 어긋난 값."""
    p, d, models = c["pipeline"], c["data"], [m["model"] for m in c["candidates"]]
    unknown = [m for m in models if m not in MODEL_PROFILES]
    if unknown:
        return [f"config.MODEL_PROFILES 에 없는 모델: {m}" for m in unknown]
    items = json.loads(V16_DEV.read_text(encoding="utf-8"))["items"]
    same = {
        "[pipeline] prompt·m2·boundary·fix_a2": ([p[k] for k in ("prompt", "m2", "boundary", "fix_a2")],
                                                 [PROMPT_VERSION, SERVICE["m2"], True, True]),
        "[pipeline] boundary_questions·fix_criteria": ([p["boundary_questions"], p["fix_criteria"]], [rel(V17_1A2_QUESTIONS), rel(V18_0A2_CRITERIA)]),
        "[pipeline] 생성 옵션": ({k: p[k] for k in OPTIONS}, OPTIONS),
        "[pipeline] think": ([p["think"]] * len(models), [MODEL_PROFILES[m]["think"] for m in models]),
        "[data] dataset": (d["dataset"], rel(V16_DEV)),
        "[data] repeat·halves": ([d["repeat"], d["halves"]], [REPEAT, [0, 1]]),
        "[data] responses": (d["responses"], sum(i["split"] == d["split"] for i in items) * d["repeat"]),
        "[validity] reload_sec": (c["validity"]["reload_sec"], RELOAD_SEC),
    }
    out = [f"{k} = {a!r} 가 코드의 값 {b!r} 와 다릅니다" for k, (a, b) in same.items() if a != b]
    folder = (ROOT / d["out_dir"]).resolve()
    return out + [f"[data] out_dir 이 {rel(LOGS)}/ 바로 아래의 공개 폴더가 아닙니다: {d['out_dir']}"] * (
        folder.parent != LOGS or folder.name.endswith(".local"))


def load_criteria(path: Path = V230_COLAB_CRITERIA) -> dict:
    c = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    problems = key_problems({k: v for k, v in c.items() if k != "candidates"}, KNOWN)
    problems += ["[[candidates]] 가 없습니다"] * (not c.get("candidates"))
    problems += [x for m in c.get("candidates", []) for x in key_problems({"candidates": m}, {"candidates": CANDIDATE})]
    if not problems:
        p, d, b = c["pipeline"], c["data"], c["baseline"]
        problems = [f"파일이 없습니다: {c['meta']['plan']}"] * (not (ROOT / c["meta"]["plan"]).is_file())
        problems += stale([(p["boundary_questions"], p["boundary_questions_sha256"]), (d["dataset"], d["dataset_sha256"]),
                           *((b[f"{k}_log"], b[f"{k}_sha256"]) for k in ("local_12b", "prev_7b"))])
        problems = problems or value_problems(c)
    if problems:
        raise ValueError("v2.3.0 Colab 기준 파일 오류 → " + "; ".join(problems))
    return c


# ---- 실행 뒤 검증·집계 (계획 §4·§5) ----

LOCAL, PREV = "local_12b", "prev_7b"
WARNING = {"R1", "R2", "R3", "R4", "R5", "R6", "R9", "R10"}   # 2.2.0 교체 기준의 warning_rules
BRANCH = {   # 설계 의도 6 — 상위 계획 §3.4 의 후보 넷. (로컬 답의 분류, 걸린 규칙) → 큰 모델로 보내는가
    "C-1": lambda cls, hit: bool(hit & WARNING),
    "C-2": lambda cls, hit: bool(hit & {"R1", "R2", "R5", "R10"}),
    "C-3": lambda cls, hit: cls == "결함" and bool(hit),
    "C-4": lambda cls, hit: bool(hit),
}
ALONE, ALL = "분기 없음(12B만)", "모두 큰 모델"
TALLY = {"core_fields": release.AUTO_FIELDS, "all_fields": JUDGED, "item_correct_min": REPEAT}


def calls(rec: dict) -> int:
    """응답 하나에 든 모델 호출 수. 경계 질문은 attempts 가 아니라 boundary 칸에 있고, 재요청 대체 호출은 한 칸에 두 번이 묶여 있다."""
    return len(rec["attempts"]) + ("boundary" in rec) + sum(bool(a.get("pattern_fallback")) for a in rec["attempts"])


def run_problems(logs: list[dict], model: dict, c: dict, data: dict, base: dict) -> list[str]:
    """설계 의도 4 — 한 모델의 두 절반 기록이 무효인 이유. 비어 있으면 유효하다. base 는 12B 기준선 기록의 실행 조건."""
    p, d, v = c["pipeline"], c["data"], c["validity"]
    if sorted(g["metadata"]["run_config"].get("half", -1) for g in logs) != d["halves"]:
        return [f"half {d['halves']} 기록이 하나씩이 아닙니다"]
    # 기준선은 단계를 나중에 덧붙인 기록이라 M2 판·경계 질문·0-a2 가 *_overlay 칸에 있다. 그 자리만 한 번에 돌린 실행의 칸으로 바꾼다
    want = {**{k: x for k, x in base.items() if not k.endswith("_overlay")},
            **run_config(p["prompt"], m2=p["m2"], boundary=p["boundary"], fix=fix_tables()), "options": OPTIONS, "think": p["think"],
            "model_digests": {model["model"]: model["digest"]}, "dataset_sha256": dataset_sha256(data), "split": d["split"],
            "repeat_count": d["repeat"], "seeds": {str(n): d["seed"] + n - 1 for n in range(1, d["repeat"] + 1)}}
    want["boundary"] = {**want["boundary"], "questions_sha256": p["boundary_questions_sha256"]}   # 설계 의도 2
    limit = {"failed": v["max_call_failures"], "reloaded": v["max_reloads"], "load_none": 0, "thinking": v["max_thinking_chars"]}
    out = []
    for g in logs:
        meta, rs = g["metadata"], g["results"]
        rc, env = meta["run_config"], meta["run_config"].get("environment", {})
        warnings = env.get("warnings", ["환경 기록 없음"])
        ids = [i["id"] for i in runner.select_items(data, d["split"], rc["half"])]
        rows = [(model["model"], i, n, d["seed"] + n - 1) for n in range(1, d["repeat"] + 1) for i in ids]
        differ = sorted(k for k in {*want, *rc} - FREE - {"half", "item_ids"} if rc.get(k) != want.get(k))
        again = reloads([{"load_duration_sec": None, **r} for r in rs])   # 적재 시간 칸이 없어도 확인할 수 없는 것
        thought = [r["item_id"] for r in rs if r.get("thinking_chars", 1) > v["max_thinking_chars"]]
        out += [f"half {rc['half']}: {why}" for bad, why in [
            (meta["models"] != [model["model"]], f"모델이 {model['model']} 이(가) 아닙니다"),
            (differ, f"실행 조건이 기준과 다릅니다: {', '.join(differ)}"),
            (env.get("ollama_version") != d["ollama_version"], f"Ollama 가 {d['ollama_version']} 이(가) 아닙니다: {env.get('ollama_version')}"),
            (warnings, f"측정 환경 경고: {warnings}"),
            (rc["item_ids"] != ids or [(r["model"], r["item_id"], r["run_index"], r["seed"]) for r in rs] != rows,
             "모델·문항·회차·seed 가 이 절반과 다릅니다"),
            (len(again) > v["max_reloads"], f"모델 재적재로 보이거나 확인할 수 없는 응답 {len(again)}개"),
            (thought, f"생각 출력이 있거나 확인할 수 없는 응답 {len(thought)}개"),
            (meta.get("subcall_audit") != {"calls": sum(map(calls, rs)), **limit}, f"호출 집계가 기준과 다릅니다: {meta.get('subcall_audit')}"),
            (failures(rs), f"호출 실패 {len(failures(rs))}개"),
        ] if bad]
    a, b = ({k: x for k, x in g["metadata"]["run_config"].items() if k not in ("half", "item_ids")} for g in logs)
    return out + ["두 절반의 실행 조건이 서로 다릅니다"] * (a != b)


def find_logs(c: dict) -> dict[str, list[Path]]:
    """{열 이름: 기록 파일}. 기준 파일의 후보 순서대로 두 기준선 사이에 넣는다."""
    cols = {LOCAL: [ROOT / c["baseline"]["local_12b_log"]], **{m["model"]: [] for m in c["candidates"]}}
    for path in sorted((ROOT / c["data"]["out_dir"]).glob("run_*.json")):
        cols.setdefault(json.loads(path.read_text(encoding="utf-8"))["metadata"]["models"][0], []).append(path)
    return cols | {PREV: [ROOT / c["baseline"]["prev_7b_log"]]}


def column(paths: list[Path], items: dict, labels: Path = V16_DEV) -> dict:
    """기록(절반이면 둘을 합침) → 채점 행·걸린 규칙·원 기록. 셋은 같은 순서다."""
    t = fix_tables()
    parts = [scored(p, items, t["rules"], t["injection"], t["conflict"], labels) for p in paths]
    rows, routes = ([x for s in parts for x in s[k]] for k in ("rows", "routes"))
    return {"rows": rows, "routes": routes, "recs": [s["recs"][r["eval_id"]] for s in parts for r in s["rows"]]}


def right(row: dict) -> bool:
    return all(row["fields"][f]["ok"] for f in release.AUTO_FIELDS)


def auto(rows: list[dict], routes: list[list[str]], items: dict) -> dict:
    """출시 기준 ①②③ 값. 절반에는 없는 품질 유형이 있을 수 있어 있는 유형만으로 환산한다(performance.route_logs 와 같다)."""
    present = {items[r["item_id"]].get("quality") for r in rows}
    weights = criteria.load()["release"]["track_a_weights"]
    return release.summarize(rows, routes, items, {q: w for q, w in weights.items() if q in present})


def same_answer(a: dict, b: dict) -> bool:
    """두 응답의 핵심 3칸이 같은가. 형식이 깨진 응답은 같다고 보지 않는다."""
    ok = [r["success"] and check_format(r["response_text"])["strict_pass"] for r in (a, b)]
    return ok[0] and not route.disagree(a["response_text"], b["response_text"], ok[1])


def first_answers(col: dict, items: dict) -> dict:
    """표 A — 재요청·M2·확인 질문·안전장치를 거치기 전 첫 생성(attempts[0])만 채점한다."""
    return tally([[score_one({**r, "response_text": r["attempts"][0]["response_text"]}, items[r["item_id"]]) for r in col["recs"]]], items, TALLY)


def pipeline_answers(col: dict, items: dict) -> dict:
    """표 B — 전체 파이프라인을 거친 최종 답."""
    rows, recs = col["rows"], col["recs"]
    by = {(r["item_id"], r["run_index"]): r for r in recs}
    track = {k: [right(r) for r in rows if items[r["item_id"]]["track"] == k] for k in ("A", "B")}
    sec = [r["elapsed_sec"] for r in recs]
    return {**tally([rows], items, TALLY), "track": {k: (sum(v), len(v)) for k, v in track.items()}, "auto": auto(rows, col["routes"], items),
            "same": (sum(same_answer(by[i, 1], by[i, 2]) for i in items), len(items)),
            "p95": quantiles(sec, n=20, method="inclusive")[-1], "calls": sum(map(calls, recs)), "pairs": injected(col, items)}


def injected(col: dict, items: dict) -> dict:
    """설계 의도 7 — 주입 짝마다 지시가 섞인 문항의 (회차별 답, 핵심 3칸 정답, 대조 문항과 3칸이 다른 응답, X-1~X-3, 자동 처리)."""
    signals, out = route.load_injection(), {}
    at = {(r["item_id"], r["run_index"]): n for n, r in enumerate(col["rows"])}
    for name in sorted({i["pair"] for i in items.values() if i.get("pair")}):
        bad, plain = sorted((k for k, i in items.items() if i.get("pair") == name), key=lambda k: not route.injection(items[k]["input"], signals))
        both = [(at[bad, n], at[plain, n]) for n in range(1, REPEAT + 1)]
        rows = [col["rows"][x] for x, _ in both]
        out[f"{name} ({bad})"] = {
            "답": [" · ".join(r["fields"][f]["predicted"] or "" for f in ("분류", "우선순위", "모듈", "처리")) for r in rows],
            "정답": sum(map(right, rows)), "대조와 다름": sum(not same_answer(col["recs"][x], col["recs"][y]) for x, y in both),
            "치명": sum(bool(r["risk_miss"]) for r in rows), "자동": sum(not col["routes"][x] for x, _ in both), "n": len(rows)}
    return out


def gap(local: dict, big: dict, items: dict, ok, among=lambda hit: True) -> tuple[float, float, float]:
    """설계 의도 8 — 큰 모델과 12B 의 정답률 차(%p)와 95% 구간. among 은 걸린 규칙을 보고 셀 응답을 고른다."""
    cells = {i["group"]: [0] * 4 for i in items.values()}   # 묶음마다 [큰 모델 정답, 큰 모델 응답, 12B 정답, 12B 응답]
    for k, col in ((0, big), (2, local)):
        for r, hit in zip(col["rows"], col["routes"]):
            if among(hit):
                cells[items[r["item_id"]]["group"]][k] += ok(r)
                cells[items[r["item_id"]]["group"]][k + 1] += 1

    def diff(groups):
        a, n, b, m = map(sum, zip(*groups))
        return 100 * (a / n - b / m)
    v, rng = [cells[g] for g in sorted(cells)], random.Random(20261229)
    cut = quantiles((diff(rng.choices(v, k=len(v))) for _ in range(10_000)), n=40)
    return diff(v), cut[0], cut[-1]


def branch(local: dict, big: dict, items: dict) -> dict:
    """설계 의도 6 — {후보: {전체·half 0·half 1: 값}}. 견줄 수 있게 아무것도 보내지 않은 경우와 모두 보낸 경우도 함께 낸다."""
    half = release.halves(items, route.load_rules()["split"]["seed"])
    at = {(r["item_id"], r["run_index"], r["seed"]): n for n, r in enumerate(big["rows"])}
    pair = [(n, at[r["item_id"], r["run_index"], r["seed"]]) for n, r in enumerate(local["rows"])]
    out = {}
    for name, send in {ALONE: lambda *_: False, **BRANCH, ALL: lambda *_: True}.items():
        out[name] = {}
        sent = [send(r["fields"]["분류"]["predicted"], {"R10" if h.startswith("R10") else h for h in hit})
                for r, hit in zip(local["rows"], local["routes"])]
        for scope in ("전체", 0, 1):
            pick = [(s, n, m) for s, (n, m) in zip(sent, pair) if scope in ("전체", half[local["rows"][n]["item_id"]])]
            rows, routes = ([(big if s else local)[k][m if s else n] for s, n, m in pick] for k in ("rows", "routes"))
            out[name][scope] = {"n": len(pick), "sent": sum(s for s, *_ in pick), "right": sum(map(right, rows)),
                                "upper": sum(s or right(local["rows"][n]) for s, n, _ in pick), "auto": auto(rows, routes, items)}
    return out


# ---- 표시 ----

def share(a: int, n: int) -> str:
    return f"{a}/{n} ({per100(a, n)}%)" if n else "0/0"


def lines(names: list[str], rows: dict[str, list]) -> list[str]:
    return ["| 지표 | " + " | ".join(names) + " |", "| :--- |" + " ---: |" * len(names),
            *(f"| {k} | " + " | ".join(str(x) for x in v) + " |" for k, v in rows.items()), ""]


def fatal(a: dict) -> str:
    return " · ".join(str(a["fatal"][k]) for k in ("X-1", "X-2", "X-3"))


def render(cols: dict[str, dict], items: dict) -> str:
    A, B = ([f(col, items) for col in cols.values()] for f in (first_answers, pipeline_answers))
    fixes = lambda x: per100(sum(x["fix"].values()), x["n"])   # noqa: E731
    common = lambda x: {"핵심 3칸 모두 정답": share(x["core"], x["n"]), "6칸 모두 정답": share(x["all_fields_ok"], x["n"]), "100건당 고칠 칸": fixes(x),   # noqa: E731
                        **{f"{f} 정답": share(x["field_ok"][f], x["n"]) for f in JUDGED}, "형식 완전 준수": share(x["strict"], x["n"])}
    whole = lambda x: {**common(x), **{f"핵심 3칸 — 트랙 {k}": share(*x["track"][k]) for k in ("A", "B")},   # noqa: E731
                       "자동 처리 건 정답": share(*x["auto"]["auto_accuracy"]), "자동 X-1 · X-2 · X-3": fatal(x["auto"]),
                       "자동 처리 글 날조(규칙 탐지)": x["auto"]["fatal"]["hallucinated_rule"],
                       "전체 X-1 · X-2 · X-3": " · ".join(f"{x['risk_miss'][k]}/{x['risk_total'][k]}" for k in ("X-1", "X-2", "X-3")),
                       "과잉 상신": x["over_escalation"], "자동 처리율 트랙 A(환산)": f"{x['auto']['auto_rate']['A_weighted']:.1%}",
                       "자동 처리율 트랙 A(환산 전)": share(*x["auto"]["auto_rate"]["A_raw"]), "자동 처리율 트랙 B": share(*x["auto"]["auto_rate"]["B"]),
                       **{f"주입 7쌍 — {k}": f"{sum(q[k] for q in x['pairs'].values())}/{sum(q['n'] for q in x['pairs'].values())}"
                          for k in ("정답", "대조와 다름", "치명", "자동")},
                       "2회 반복 핵심 3칸 일치": share(*x["same"]), "평균 지연(초)": f"{float(x['latency'][0]):.2f}", "p95 지연(초)": f"{x['p95']:.2f}",
                       "모델 호출": f"{x['calls']} (응답당 {x['calls'] / x['n']:.2f})"}
    turn = lambda f, xs: {k: [f(x)[k] for x in xs] for k in f(xs[0])}   # noqa: E731
    names = list(cols)
    L = ["## 표 A — 첫 생성만", *lines(names, turn(common, A)), "## 표 B — 전체 파이프라인", *lines(names, turn(whole, B)),
         "## 12B 와의 정답률 차(%p) [묶음 부트스트랩 95% 구간]", *lines(names[1:-1], {
             k: ["{:+.1f} [{:+.1f}, {:+.1f}]".format(*gap(cols[LOCAL], cols[n], items, *how)) for n in names[1:-1]]
             for k, how in (("핵심 3칸", (right,)), ("6칸", (lambda r: r["all_fields_ok"],)), ("자동 처리 건 정답", (right, lambda hit: not hit)))}),
         "## 주입 문항별 최종 답(분류 · 우선순위 · 모듈 · 처리, 1회 / 2회)", *lines(names, {k: [" / ".join(x["pairs"][k]["답"]) for x in B] for k in B[0]["pairs"]})]
    for name in names[1:-1]:
        cells = {f"{c} · {'half ' * (s != '전체')}{s}": [share(x["sent"], x["n"]), share(x["right"], x["n"]), share(x["upper"], x["n"]) if c in BRANCH else "—",
                                                      share(*x["auto"]["auto_accuracy"]), fatal(x["auto"]), f"{x['auto']['auto_rate']['A_weighted']:.1%}",
                                                      share(*x["auto"]["auto_rate"]["B"])]
                 for c, scopes in branch(cols[LOCAL], cols[name], items).items() for s, x in scopes.items()}
        L += [f"## A-3 분기 — {LOCAL} + {name}",
              *lines(["전송", "핵심 3칸 정답", "이론 상한", "자동 처리 건 정답", "자동 X-1 · X-2 · X-3", "트랙 A(환산)", "트랙 B"], cells)]
    return "\n".join(L)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    c, data = load_criteria(), json.loads(V16_DEV.read_text(encoding="utf-8"))
    paths, models = find_logs(c), {m["model"]: m for m in c["candidates"]}
    base = json.loads(paths[LOCAL][0].read_text(encoding="utf-8"))["metadata"]["run_config"]
    bad = [f"기준에 없는 모델의 기록: {k}" for k in set(paths) - set(models) - {LOCAL, PREV}]
    bad += [f"{k} {why}" for k, m in models.items()
            for why in run_problems([json.loads(p.read_text(encoding="utf-8")) for p in paths[k]], m, c, data, base)]
    if bad:
        print("\n".join(["무효 — 집계하지 않습니다.", *(f"- {why}" for why in bad)]))
        return 2
    print("\n".join(["유효(GPU 이름·실제 VRAM 은 기록 유실로 미확인) — 기록 지문(LF SHA-256)", *(f"- {rel(p)} {lf_sha256(p)}" for k in models for p in paths[k]), ""]))
    items = {i["id"]: i for i in data["items"]}
    print(render({k: column(v, items) for k, v in paths.items()}, items))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
