"""v2.3.0 탐색 사례(Probes) 3단 확장의 기준 파일(기준/v2.3.0_probes_기준.toml) 읽기와 집계 — 계획: 보고서/v2.3.0/v2.3.0_probes_계획.md

실행은 triage-run 이 한다. 여기서는 모델을 부르지 않는다.

    uv run python -m triage_eval.evaluation.probes                    # 네 모델의 기록 검증과 통합 진단표
    uv run python -m triage_eval.evaluation.probes --unmeasured 27b   # 27b 를 "미측정"으로 정하고 나머지를 채점

[설계 의도]
1. 동결한 compare.py·colab.py 는 고치지 않고 가져다 쓴다. 처리 구성은 비교 기준과, 모델 digest 는 두 기준과 맞대어 같은지 본다. 코드와
   어긋났는지는 두 기준을 읽는 함수가 이미 보므로 여기서 다시 적지 않는다.
2. 기록은 v23_probes/ 에만 둔다. colab·compare 는 자기 폴더의 run_*.json 을 모두 읽으므로, 그 폴더에 넣으면 이미 확정한 집계가 멈춘다.
   gpt-6-luna 의 기록은 복사하지 않고 경로와 지문으로 가리킨다.
3. 유효성은 두 갈래다. gpt-6-luna 는 비교 기준의 판정(compare.probes_run_problems)을 그대로 쓰고, 세 로컬 모델은 colab.run_problems 와 같은
   방법으로 본다. 그 함수는 half 기록 둘을 전제로 해 그대로 부를 수 없다.
4. 네 열이 모두 유효하거나 "미측정"으로 정해지기 전에는 점수를 계산하지 않는다. 일부의 점수를 먼저 보면 나머지의 재실행이나 제외를 점수에 맞춰
   정할 수 있다. 같은 이유로 --unmeasured 는 마감일을 넘겼거나 두 번 무효일 때만 받고, 마감일을 넘겨 실행한 기록은 유효로 치지 않는다. 보관한
   기록도 다시 검사해 이유를 적고, 먼저 실행한 유효한 기록을 두고 다시 실행한 기록은 쓰지 않는다.
5. Colab 의 GPU 기록은 이름과 최대 VRAM 을 기계로 읽는다. 이름은 낱말로 견준다(글자만 찾으면 L40S 도 L4 로 읽힌다). 최대 VRAM 은 환경 점검이 "다른
   프로그램이 쓴다"고 보는 양(OTHER_VRAM_WARN_MIB)을 넘어야 한다. 모델이 올라가지 않은 GPU 의 기록에도 숫자는 있기 때문이다. 기록이 그 실행의
   것인지는 시각을 나란히 보여 사람이 본다. 두 시각의 시간대가 다를 수 있어 기계로 막지 않는다.
6. 16문항이라 건수를 먼저 적고, 순위·신뢰 구간·트랙 A 환산·A-3 분기·장비 간 지연은 내지 않는다.
"""

import argparse
import csv
import json
import re
import sys
import tomllib
from datetime import date
from pathlib import Path

from triage_eval.config import (LOGS, MODEL_PROFILES, OPTIONS, REPEAT, ROOT, V23_COMPARE_CRITERIA, V23_PROBES, V23_PROBES_CRITERIA,
                                V230_COLAB_CRITERIA, rel)
from triage_eval.evaluation import colab, compare, runner
from triage_eval.evaluation.criteria import lf_sha256
from triage_eval.evaluation.environment import OTHER_VRAM_WARN_MIB
from triage_eval.evaluation.fix_a2 import fix_tables
from triage_eval.evaluation.gate import RELOAD_SEC, dataset_sha256
from triage_eval.evaluation.m2_q7 import failures, key_problems
from triage_eval.evaluation.pb2_scope import reloads
from triage_eval.evaluation.score import JUDGED
from triage_eval.evaluation.swap import FREE, stale
from triage_eval.triage.pipeline import run_config

KNOWN = {
    "meta": {"version", "plan", "role", "affects_release_gate", "excluded_from_g1_g3", "sealed_sets", "compare_criteria", "colab_criteria",
             "deadline", "reusable_as_unseen_after_scoring", "deviations_from_parent"},
    "pipeline": {"prompt", "m2", "boundary", "boundary_questions", "boundary_questions_sha256", "fix_a2", "fix_criteria", "think",
                 "temperature", "num_predict", "num_ctx"},
    "data": {"dataset", "dataset_sha256", "dataset_content_sha256", "split", "seed", "repeat", "responses", "use_half", "out_dir",
             "invalid_archive_dir"},
    "openai_reference": {"model", "log", "log_sha256", "executed_before_criteria_unopened", "rerun_allowed"},
    "validity": {"max_call_failures", "max_reloads", "reload_sec", "forbid_none_load_duration", "check_all_subcalls", "max_thinking_chars",
                 "require_zero_env_warnings", "require_exact_ollama_version", "require_colab_gpu_evidence", "max_reruns_per_model",
                 "second_invalid_status"},
}
TARGET = {"alias", "model", "digest", "env", "ollama_version", "strict_env", "require_ac_power", "require_gpu_telemetry", "expected_gpu_substring"}
ALWAYS = ("forbid_none_load_duration", "check_all_subcalls", "require_zero_env_warnings", "require_exact_ollama_version",
          "require_colab_gpu_evidence")   # target_run_problems 가 늘 보는 항목 — 기준에서 끌 수 없다
TIER = {"local_windows_8gb": "로컬 8GB", "colab_linux_l4": "사내 서버 24GB 상정"}


def value_problems(c: dict) -> list[str]:
    """설계 의도 1·2 — 코드나 상위 기준과 어긋난 값."""
    p, d, v, ref, ts = c["pipeline"], c["data"], c["validity"], c["openai_reference"], c["targets"]
    unknown = [f"config.MODEL_PROFILES 에 없는 모델: {t['model']}" for t in ts if t["model"] not in MODEL_PROFILES]
    unknown += [f"[[targets]] 모르는 env: {t['env']}" for t in ts if t["env"] not in TIER]
    if unknown:
        return unknown
    up, side = compare.load_criteria(), colab.load_criteria()
    digests = {m["model"]: m["digest"] for m in side["candidates"]}
    local = [t["env"] == "local_windows_8gb" for t in ts]
    data = json.loads(V23_PROBES.read_text(encoding="utf-8"))
    same = {
        "[meta] compare_criteria·colab_criteria": ([c["meta"][k] for k in ("compare_criteria", "colab_criteria")],
                                                   [rel(V23_COMPARE_CRITERIA), rel(V230_COLAB_CRITERIA)]),
        "[meta] affects_release_gate·excluded_from_g1_g3": ([c["meta"][k] for k in ("affects_release_gate", "excluded_from_g1_g3")], [False, True]),
        "[pipeline] 비교 기준과 다른 칸": (sorted(k for k in p if p[k] != up["pipeline"][k]), []),
        "[data] dataset": (d["dataset"], rel(V23_PROBES)),
        "[data] dataset_content_sha256": (d["dataset_content_sha256"], dataset_sha256(data)),
        "[data] split·seed·repeat·use_half": ([d[k] for k in ("split", "seed", "repeat", "use_half")],
                                              [up["data"]["split"], up["data"]["probes_seed"], REPEAT, False]),
        "[data] responses": (d["responses"], len(runner.select_items(data, d["split"])) * d["repeat"]),
        "[[targets]] alias·model 이 겹치지 않는 수": ([len({t[k] for t in ts}) for k in ("alias", "model")], [len(ts)] * 2),
        "[[targets]] think": ([MODEL_PROFILES[t["model"]]["think"] for t in ts], [p["think"]] * len(ts)),
        "[[targets]] digest": ([t["digest"] for t in ts], [digests.get(t["model"], up["baselines"]["local_12b_digest"]) for t in ts]),
        "[[targets]] ollama_version": ([t["ollama_version"] for t in ts], [side["data"]["ollama_version"]] * len(ts)),
        "[[targets]] strict_env·require_ac_power·require_gpu_telemetry·expected_gpu_substring": (
            [[t["strict_env"], t["require_ac_power"], t["require_gpu_telemetry"], bool(t["expected_gpu_substring"])] for t in ts],
            [[True, here, not here, not here] for here in local]),
        "[openai_reference] model·폴더·rerun_allowed": ([ref["model"], Path(ref["log"]).parent.as_posix(), ref["rerun_allowed"]],
                                                       [up["openai"]["model_alias"], up["data"]["out_dir"], False]),
        "[validity] reload_sec": (v["reload_sec"], RELOAD_SEC),
        "[validity] 끌 수 없는 항목": ([k for k in ALWAYS if v[k] is not True], []),
    }
    out = [f"{k} = {a!r} 가 코드·상위 기준의 값 {b!r} 와 다릅니다" for k, (a, b) in same.items() if a != b]
    folder, archive = (ROOT / d["out_dir"]).resolve(), (ROOT / d["invalid_archive_dir"]).resolve()   # 실행 전에는 없는 것이 정상이다
    out += [f"[data] out_dir 이 {rel(LOGS)}/ 바로 아래의 공개 폴더가 아닙니다: {d['out_dir']}"] * (
        folder.parent != LOGS or folder.name.endswith(".local"))
    out += [f"[data] out_dir 이 다른 측정의 폴더입니다: {d['out_dir']}"] * (folder in {(ROOT / x["data"]["out_dir"]).resolve() for x in (up, side)})
    return out + [f"[data] invalid_archive_dir 이 out_dir 바로 아래의 공개 폴더가 아닙니다: {d['invalid_archive_dir']}"] * (
        archive.parent != folder or archive.name.endswith(".local"))


def load_criteria(path: Path = V23_PROBES_CRITERIA) -> dict:
    c = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    problems = key_problems({k: v for k, v in c.items() if k != "targets"}, KNOWN)
    problems += ["[[targets]] 가 없습니다"] * (not c.get("targets"))
    problems += [x for t in c.get("targets", []) for x in key_problems({"targets": t}, {"targets": TARGET})]
    if not problems:
        p, d, ref = c["pipeline"], c["data"], c["openai_reference"]
        problems = [f"파일이 없습니다: {c['meta']['plan']}"] * (not (ROOT / c["meta"]["plan"]).is_file())
        problems += stale([(p["boundary_questions"], p["boundary_questions_sha256"]), (d["dataset"], d["dataset_sha256"]), (ref["log"], ref["log_sha256"])])
        problems = problems or value_problems(c)
        date.fromisoformat(c["meta"]["deadline"])   # 잘못된 날짜는 여기서 멈춘다
    if problems:
        raise ValueError("v2.3.0 Probes 기준 파일 오류 → " + "; ".join(problems))
    return c


# ---- 기록 찾기와 유효성 (계획 §3) ----

def find_logs(folder: Path) -> dict[str, list[tuple[Path, dict]]]:
    """{모델: [(경로, 기록)]}. 하위 폴더(무효/)는 보지 않는다."""
    out = {}
    for path in sorted(folder.glob("run_*.json")):
        try:
            log = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as e:
            raise ValueError(f"읽을 수 없는 기록입니다: {rel(path)}") from e
        out.setdefault(log["metadata"]["models"][0], []).append((path, log))
    return out


def gpu_evidence(folder: Path, alias: str) -> dict | None:
    """설계 의도 5 — gpu_<약칭>.csv(없으면 .json)의 {"path", "names", "peak_mib", "seen": [처음, 마지막 시각]}. 파일이 없으면 None. 쓰다 끊긴 줄은 건너뛴다."""
    path = next((f for f in (folder / f"gpu_{alias}.csv", folder / f"gpu_{alias}.json") if f.is_file()), None)
    if path is None:
        return None
    text, names, used, seen = path.read_text(encoding="utf-8-sig", errors="replace"), set(), [], []
    try:
        rows = json.loads(text) if path.suffix == ".json" else [*csv.DictReader(text.splitlines(), skipinitialspace=True)]
    except json.JSONDecodeError:
        rows = []
    for r in rows if isinstance(rows, list) else []:
        try:
            name, mib = r["name"].strip(), float(str(next(v for k, v in r.items() if k and k.startswith("memory.used"))).split()[0])
        except (KeyError, TypeError, AttributeError, ValueError, IndexError, StopIteration):
            continue
        names.add(name)
        used.append(mib)
        seen.append(r.get("timestamp"))
    return {"path": path, "names": sorted(names), "peak_mib": max(used, default=None), "seen": [*seen[:1], *seen[-1:]]}


def target_run_problems(log: dict, target: dict, c: dict, data: dict, base_rc: dict, gpu: dict | None, invalid_count: int) -> list[str]:
    """설계 의도 3 — 한 모델의 기록이 무효인 이유. base_rc 는 12B 기준선 기록의 실행 조건, gpu 는 gpu_evidence(), invalid_count 는 보관한 무효 기록 수."""
    p, d, v = c["pipeline"], c["data"], c["validity"]
    meta, rs = log["metadata"], log["results"]
    rc = meta["run_config"]
    env = rc.get("environment") or {}
    warnings = env.get("warnings", ["환경 기록 없음"])
    seeds = {str(n): d["seed"] + n - 1 for n in range(1, d["repeat"] + 1)}
    want = {**{k: x for k, x in base_rc.items() if not k.endswith("_overlay")},   # colab.run_problems 와 같은 방법
            **run_config(p["prompt"], m2=p["m2"], boundary=p["boundary"], fix=fix_tables()), "options": OPTIONS, "think": p["think"],
            "model_digests": {target["model"]: target["digest"]}, "dataset_sha256": dataset_sha256(data), "split": d["split"],
            "repeat_count": d["repeat"], "seeds": seeds}
    want["boundary"] = {**want["boundary"], "questions_sha256": p["boundary_questions_sha256"]}
    differ = sorted(k for k in {*want, *rc} - FREE - {"half", "item_ids"} if rc.get(k) != want.get(k))
    ids = [i["id"] for i in runner.select_items(data, d["split"])]
    rows = [(target["model"], i, int(n), s) for n, s in seeds.items() for i in ids]
    again = reloads([{"load_duration_sec": None, **r} for r in rs])   # 적재 시간 칸이 없어도 확인할 수 없는 것
    thought = [r["item_id"] for r in rs if r.get("thinking_chars", 1) > v["max_thinking_chars"]]
    audit = {"calls": sum(map(colab.calls, rs)), "failed": v["max_call_failures"], "reloaded": v["max_reloads"], "load_none": 0,
             "thinking": v["max_thinking_chars"]}
    out = [why for bad, why in [
        (meta["models"] != [target["model"]], f"모델이 {target['model']} 이(가) 아닙니다: {meta['models']}"),
        (date.fromisoformat(meta["executed_at"][:10]) > date.fromisoformat(c["meta"]["deadline"]), f"마감일({c['meta']['deadline']})을 넘겨 실행했습니다: {meta['executed_at']}"),
        ("half" in rc, "half 로 나눈 기록입니다"),
        (differ, f"실행 조건이 기준과 다릅니다: {', '.join(differ)}"),
        (env.get("ollama_version") != target["ollama_version"], f"Ollama 가 {target['ollama_version']} 이(가) 아닙니다: {env.get('ollama_version')}"),
        (warnings, f"측정 환경 경고: {warnings}"),
        (target["require_ac_power"] and env.get("on_ac_power") is not True, f"전원 어댑터 연결을 확인할 수 없습니다: {env.get('on_ac_power')}"),
        (rc.get("item_ids") != ids or [(r["model"], r["item_id"], r["run_index"], r["seed"]) for r in rs] != rows,
         f"모델·문항·회차·seed 가 {d['responses']}응답과 다릅니다"),
        (len(again) > v["max_reloads"], f"모델 재적재로 보이거나 확인할 수 없는 응답 {len(again)}개"),
        (thought, f"생각 출력이 있거나 확인할 수 없는 응답 {len(thought)}개"),
        (meta.get("subcall_audit") != audit, f"호출 집계가 기준과 다릅니다: {meta.get('subcall_audit')}"),
        (len(failures(rs)) > v["max_call_failures"], f"호출 실패 {len(failures(rs))}개"),
    ] if bad]
    if target["require_gpu_telemetry"]:
        word = re.compile(rf"\b{re.escape(target['expected_gpu_substring'])}\b")
        if gpu is None:
            out.append(f"GPU 기록(gpu_{target['alias']}.csv 또는 .json)이 없습니다")
        else:
            out += [f"GPU 가 {target['expected_gpu_substring']} 가 아니거나 확인할 수 없습니다: {gpu['names']}"] * (
                not gpu["names"] or not all(map(word.search, gpu["names"])))
            out += [f"모델이 GPU 에 올라간 기록이 아닙니다: 최대 {gpu['peak_mib']} MiB"] * (not (gpu["peak_mib"] or 0) > OTHER_VRAM_WARN_MIB)
    count = invalid_count + bool(out)
    return out + [f"무효가 {count}번이라 허용한 재실행 {v['max_reruns_per_model']}회로 되살릴 수 없습니다 → {v['second_invalid_status']}"] * (
        count > v["max_reruns_per_model"])


def reference_problems(c: dict, up: dict, data: dict, base_rc: dict) -> list[str]:
    """설계 의도 3 — gpt-6-luna 기록이 무효인 이유. 판정은 비교 기준(up)의 것이고, 여기서는 기준에 적은 그 파일인지만 더 본다."""
    found = compare.find_openai_logs(up)
    bad = compare.probes_run_problems([g for _, g in found["probes"]], [g for _, g in found["dev"]], up, data, base_rc, compare.redone(up))
    return bad + ["기준에 적은 기록이 아닙니다"] * ([rel(f) for f, _ in found["probes"]] != [c["openai_reference"]["log"]])


def check(c: dict, up: dict, data: dict, base_rc: dict, unmeasured: list[str]) -> tuple[dict, dict, list[str], list[str]]:
    """설계 의도 4 — ({약칭: (경로, 기록, GPU 기록)}, {미측정 약칭: 근거}, 보관한 기록과 그 이유, 채점을 막는 이유)."""
    folder, archive = (ROOT / c["data"][k] for k in ("out_dir", "invalid_archive_dir"))
    found, old = find_logs(folder), find_logs(archive)
    used, missing, kept, bad = {}, {}, [], [f"{c['openai_reference']['model']}: {x}" for x in reference_problems(c, up, data, base_rc)]
    closed = date.today() > date.fromisoformat(c["meta"]["deadline"])
    for t in c["targets"]:
        alias, logs, n, early = t["alias"], found.pop(t["model"], []), 0, []
        gpu_in = lambda f: gpu_evidence(f, alias) if t["require_gpu_telemetry"] else None   # noqa: E731, B023 — 이 회차 안에서만 부른다
        for path, log in old.pop(t["model"], []):   # 응답이 없는 기록은 중단된 실행을 한 번으로 세려고 둔 것이다(계획 §3)
            why = target_run_problems(log, t, c, data, base_rc, gpu_in(archive), 0) if "results" in log else ["저장하기 전에 중단된 실행"]
            kept.append(f"{alias} {rel(path)} — {'; '.join(why) or '유효'}")
            n += bool(why)
            if not why:
                early.append(log["metadata"]["executed_at"])
        gpu = gpu_in(folder)
        why = target_run_problems(logs[0][1], t, c, data, base_rc, gpu, n) if len(logs) == 1 else [f"기록이 하나가 아닙니다: {len(logs)}개"]
        spent = n + (len(logs) == 1 and bool(why)) > c["validity"]["max_reruns_per_model"]
        if early and (why or min(early) < logs[0][1]["metadata"]["executed_at"]):
            bad.append(f"{alias}: 먼저 실행한 유효한 기록이 보관 폴더에 있습니다. 그 기록을 써야 합니다")
        if alias not in unmeasured or len(logs) > 1:
            bad += [f"{alias}: {x}" for x in why]
            used[alias] = (*logs[0], gpu) if logs else None
        elif not why:
            bad.append(f"{alias}: 유효한 기록이 있어 미측정으로 정할 수 없습니다")
        elif not (closed or spent):
            bad.append(f"{alias}: 미측정은 마감일({c['meta']['deadline']})을 넘겼거나 두 번 무효일 때만 정합니다")
        else:
            missing[alias] = f"{'두 번 무효' if spent else '마감일 초과'} ({'; '.join(why)})"
    return used, missing, kept, bad + [f"기준에 없는 모델의 기록: {k}" for k in {**found, **old}]


# ---- 표시 (계획 §5) ----

def mark(row: dict) -> str:
    """응답 하나의 정오와 틀린 칸."""
    miss = [f for f in JUDGED if not row["fields"][f]["ok"]]
    return f"{'△' if colab.right(row) else '✗'} {'·'.join(miss)}" if miss else "○"


def summary(x: dict, final: bool) -> dict:
    """요약 표의 한 열. 자동 처리와 호출 수는 최종 답에만 있다."""
    risk = lambda hit, all_: " · ".join(f"{hit[k]}/{all_[k]}" for k in all_)   # noqa: E731
    auto = x["auto"]
    return {"핵심 3칸 모두 정답": colab.share(x["core"], x["n"]), "6칸 모두 정답": colab.share(x["all_fields_ok"], x["n"]),
            "고칠 칸(6칸 × 응답)": colab.share(sum(x["fix"].values()), len(JUDGED) * x["n"]),
            **{f"핵심 3칸 — 트랙 {t}": colab.share(*x["track"][t]) for t in "AB"}, "형식 완전 준수": colab.share(x["strict"], x["n"]),
            "X-1 · X-2 · X-3 (놓침/대상)": risk(x["risk_miss"], x["risk_total"]), "과잉 상신": x["over_escalation"], "날조(규칙 탐지)": x["hallucinated"],
            **({"자동 처리 건 정답": colab.share(*auto["auto_accuracy"]), "자동 X-1 · X-2 · X-3": colab.fatal(auto),
                "자동 처리 글 날조(규칙 탐지)": auto["fatal"]["hallucinated_rule"],
                **{f"자동 처리된 응답 — 트랙 {t}": colab.share(*auto["auto_rate"][k]) for t, k in (("A", "A_raw"), ("B", "B"))},
                "2회 반복 핵심 3칸 일치(문항)": colab.share(*x["same"]), "모델 호출": x["calls"]} if final else {})}


def render(c: dict, cols: dict[str, dict | None], items: dict) -> str:
    """cols 는 {열 이름: colab.column() 또는 미측정이면 None}."""
    none, names = c["validity"]["second_invalid_status"], list(cols)
    sums = {k: compare.probes_summary(v, items) for k, v in cols.items() if v}
    at = {k: {(r["item_id"], r["run_index"]): mark(r) for r in v["rows"]} for k, v in cols.items() if v}
    L = ["## Probes 3단 진단 — G-1 ~ G-3 과 출시 기준에 넣지 않는다",
         f"모델마다 {c['data']['responses']}응답이라 1응답이 {100 / c['data']['responses']:.1f}%p다. 실패 유형을 찾는 표이며 모델의 우열을 말하지 않는다. "
         "이 표를 낸 뒤 Probes 는 이미 본 세트다.", "",
         "### 문항별 최종 답 (1회 / 2회)", "○ 6칸 모두 정답 · △ 핵심 3칸 정답, 다른 칸 틀림 · ✗ 핵심 3칸(우선순위·모듈·처리) 가운데 틀림. 뒤에 적은 것은 틀린 칸이다.", "",
         *(x.replace("| 지표 |", "| 문항 |") for x in colab.lines(names, {
             i: [" / ".join(at[k][i, n] for n in range(1, REPEAT + 1)) if k in at else none for k in names] for i in items}))]
    for title, key in (("표 A — 첫 생성만", "표 A"), ("표 B — 전체 파이프라인", "표 B")):
        got = {k: summary(s[key], key == "표 B") for k, s in sums.items()}
        L += [f"### {title}", *colab.lines(names, {row: [got[k][row] if k in got else none for k in names] for row in next(iter(got.values()))})]
    return "\n".join([*L, "### 최종 답의 틀린 칸", *(f"- {k} {q} — {' · '.join(why)}" for k, s in sums.items() for q, why in s["오답"].items()), ""])


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    c, up = load_criteria(), compare.load_criteria()
    p = argparse.ArgumentParser(description="v2.3.0 Probes 3단 확장 기록의 검증과 통합 진단. 모델을 부르지 않는다")
    p.add_argument("--unmeasured", action="append", default=[], choices=[t["alias"] for t in c["targets"]],
                   help="미측정으로 정할 모델의 약칭(여러 번 줄 수 있다). 마감일을 넘겼거나 두 번 무효일 때만 받는다")
    args = p.parse_args(argv)
    data = json.loads(V23_PROBES.read_text(encoding="utf-8"))
    base = json.loads((ROOT / up["baselines"]["local_12b_log"]).read_text(encoding="utf-8"))["metadata"]["run_config"]
    used, missing, kept, bad = check(c, up, data, base, args.unmeasured)
    if bad:
        print("\n".join(["미완비 — 점수를 계산하지 않습니다.", *(f"- {why}" for why in bad), *(f"- 보관한 기록: {x}" for x in kept)]))
        return 2
    ref, items = c["openai_reference"], {i["id"]: i for i in data["items"]}
    title = {t["alias"]: f"{t['model']} ({TIER[t['env']]})" for t in c["targets"]}
    gpu = lambda g: (f" · GPU {', '.join(g['names'])} 최대 {g['peak_mib']:g} MiB, {' ~ '.join(map(str, g['seen']))} ({rel(g['path'])} {lf_sha256(g['path'])})"   # noqa: E731
                     if g else "")
    print("\n".join(["유효 — 기록 지문(LF SHA-256)",
                     *(f"- {title[a]}: {rel(f)} {lf_sha256(f)} · {' ~ '.join(map(str, compare.span(log)))}{gpu(g)}" for a, (f, log, g) in used.items()),
                     f"- {ref['model']}: {ref['log']} {ref['log_sha256']}",
                     *(f"- {title[a]}: {c['validity']['second_invalid_status']} — {why}" for a, why in missing.items()),
                     *(f"- 보관한 기록: {x}" for x in kept or ["없음"]), ""]))
    col = lambda f: colab.column([f], items, V23_PROBES)   # noqa: E731
    print(render(c, {**{title[a]: col(used[a][0]) if a in used else None for a in title}, f"{ref['model']} (상용 경량)": col(ROOT / ref["log"])}, items))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
