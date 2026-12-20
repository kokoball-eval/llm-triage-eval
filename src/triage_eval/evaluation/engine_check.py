"""v1.8 0-0 — 새 추론 엔진(PolyStrata)의 점검과 교체 판정 (보고서/v1.8_0-0_계획.md).

    uv run triage-engine-check api   --model <프로필> --server-log <서버 출력 파일>   # §5.1 API 기능 점검
    uv run triage-engine-check items --model <프로필> [--log <다른 설정의 items 결과>]  # §5.2 10건 점검 (정답은 보지 않는다)
    uv run triage-engine-check run   --model <프로필> --seed <1·11·21>                # §6 개발용 200건 실행 (채점하지 않는다)
    uv run triage-engine-check judge --log <seed 1 기록>       # §6.1 seed 1 선확인
    uv run triage-engine-check judge --log <1> --log <11> --log <21>   # §6.2 최종 판정

[설계 의도]
1. 숫자는 모두 기준 파일(기준/v1.8_0-0_기준.toml)에서 읽는다. 결과를 보기 전에 커밋한 값으로만 판정하기 위해서다.
2. 실행 전 조건이나 비교 조건이 어긋나면 불합격이 아니라 "판정하지 않음"(종료 코드 2)이다. 잘못 잰 값으로 후보를 떨어뜨리거나
   붙이지 않는다(OBS-005).
3. 엔진 시작 옵션은 사람이 서버를 켤 때 준다. 그래서 본 실행 전에 한 번 불러 실제 프로세스의 명령줄이 기준 파일의 옵션과 같은지
   확인한다. 200건도 triage-run 대신 여기서 돌려, 몇 시간을 쓴 뒤에야 조건이 틀린 것을 아는 일을 막는다.
4. JSON 일치는 응답을 다시 읽어 직접 확인한다. 서버는 스키마를 지시문으로도 넣고, 컴파일에 실패하면 제약 없이 "검사만" 하는
   방식으로 조용히 바뀐다. 그때도 grammar 값은 1이고 순한 모델은 스키마를 지키므로, 흔적이 남는 서버 로그까지 함께 본다.
   우리 스키마는 글자 칸과 선택지뿐이라 jsonschema 패키지 없이 확인한다.
5. 10건 점검은 정답률을 계산하지 않는다. 판단을 본 뒤 설정을 고르면 200건 판정이 독립이 아니게 된다.
6. 문항 순증은 기준선이 자동 처리한 문항만 센다. 정답 문항은 기준선과 후보 모두 사람 검토로 넘어간 응답을 빼고 절대 개수
   (여섯 중 넷)로 센다. 규칙이 다르면 똑같이 답한 후보의 순증이 0 이 아니게 된다(검토자 결정). 기준선을 자동 응답의 과반으로 센
   순증은 기록만 한다.
"""

import argparse
import json
import re
import sys
import tomllib
from datetime import datetime
from pathlib import Path

from triage_eval import llm
from triage_eval.config import MODEL_PROFILES, OPTIONS, REPEAT, ROOT, V16_DEV, V17_1A_RULES, V18_00_CRITERIA, V18_00_DIR, rel
from triage_eval.contracts import check_format, parse_response
from triage_eval.evaluation import criteria, performance, release
from triage_eval.evaluation.environment import memory_status, ollama_loaded, snapshot
from triage_eval.evaluation.runner import run
from triage_eval.triage import boundary, checklist, route
from triage_eval.triage.pipeline import DISCARD_CHECK_SCHEMA, retry_schema
from triage_eval.triage.prompt import build_prompt

KNOWN = {
    "meta": {"version", "plan", "engine_tag"},
    "start": {"ram_available_min_gib", "other_vram_max_mib", "max_context"},
    "api": {"think_off_calls", "schema_calls_each", "conflict_calls", "grammar", "grammar_fallback_max", "seed_same_calls", "seed_other_calls",
            "seed_other_distinct_min", "seed_fixed_args"},
    "items": {"ids", "seed", "first_line_format_min", "final_format_min", "thinking_chars_max", "reloads_max",
              "pagefile_growth_max_mib", "ram_available_min_mib", "mean_max_sec", "common_args", "tail_skip"},
    "baseline": {"logs", "auto_ok", "auto_n", "item_n", "item_ok"},
    "each_seed": {"fatal_responses_max", "x2_max", "known_fatal_items", "auto_rate_min", "mean_max_sec", "reloads_max"},
    "seed1": {"seed", "final_format_min"},
    "final": {"seeds", "item_ok_min", "net_gain_items_min"},
}
SAME_CONFIG = ("options", "repeat_count", "split", "prompt_version", "system_prompt_sha256", "method", "method_assets_sha256",
               "guardrail_version", "retry_policy", "discard_check_policy", "critical_check_policy", "think", "dataset_sha256",
               "item_ids", "seeds", "half", "cases", "first_think")
LINE_RULES = ("R1", "R2", "R3", "R4", "R5")


def load_criteria(path: Path = V18_00_CRITERIA) -> dict:
    """모르는·빠진 섹션과 키, 없는 파일을 막는다."""
    c = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    problems = [f"모르는 섹션 [{s}]" for s in c if s not in KNOWN]
    problems += [f"[{s}] 모르는 키 {k!r}" for s, body in c.items() if s in KNOWN for k in body if k not in KNOWN[s]]
    problems += [f"[{s}] {k} 가 없습니다" for s, keys in KNOWN.items() for k in keys if k not in c.get(s, {})]
    if not problems:
        problems += [f"파일이 없습니다: {f}" for f in [c["meta"]["plan"], *c["baseline"]["logs"]] if not (ROOT / f).is_file()]
        if len(c["baseline"]["logs"]) != len(c["final"]["seeds"]):
            problems.append("[baseline] logs 와 [final] seeds 의 수가 다릅니다")
    if problems:
        raise ValueError("v1.8 0-0 기준 파일 오류 → " + "; ".join(problems))
    return c


def start_env(client) -> dict:
    """엔진을 내린 상태의 측정 환경. Ollama 에 남은 모델과 남은 RAM 을 함께 적어 판정할 때 다시 볼 수 있게 한다."""
    return {**snapshot(client), "ollama_models": ollama_loaded(llm.client()),
            "avail_phys_mib": (memory_status() or {}).get("avail_phys_mib")}


def start_problems(env: dict, crit: dict) -> list[str]:
    """계획 §5.3. 재지 못한 값도 문제로 본다(설계 의도 2)."""
    vram, avail_mib, ollama, out = env.get("other_vram_mib"), env.get("avail_phys_mib"), env.get("ollama_models"), []
    if avail_mib is None or avail_mib < crit["ram_available_min_gib"] * 1024:
        out.append(f"남은 실제 메모리 {avail_mib} MiB < {crit['ram_available_min_gib']} GiB")
    if vram is None or vram >= crit["other_vram_max_mib"]:
        out.append(f"다른 프로그램의 VRAM {vram} MiB ≥ {crit['other_vram_max_mib']} MiB")
    if env.get("on_ac_power") is not True:
        out.append("전원 어댑터 연결을 확인하지 못함")
    if ollama is None or ollama:
        out.append(f"Ollama에 올라간 모델이 있음: {ollama}")
    return out


def has_args(args: list[str], want: list[str]) -> bool:
    """want 의 옵션이 args 에 같은 순서로 이어서 들어 있는가. 옵션 하나(+값)씩 확인한다."""
    groups: list[list[str]] = []
    for w in want:
        groups.append([w]) if w.startswith("--") else groups[-1].append(w)
    return all(any(args[i:i + len(g)] == g for i in range(len(args))) for g in groups)


def engine_problems(engine: dict, crit: dict, fixed: bool = False) -> list[str]:
    """설계 의도 2·3 — 기록된 엔진 정보가 판정할 수 있는 상태인가. fixed 는 seed 점검용 고정 설정."""
    if "args" not in engine:
        return [f"엔진 정보를 읽지 못함: {engine.get('error', '기록 없음')}"]
    args, out = engine["args"], []
    if not has_args(args, ["--max-context", str(crit["start"]["max_context"])]):
        out.append(f"--max-context {crit['start']['max_context']} 이 아님")
    if fixed:
        want = [crit["api"]["seed_fixed_args"]]
    else:
        want = [crit["items"]["common_args"] + ["--tail-skip", str(n)] for n in crit["items"]["tail_skip"]]
    if not any(has_args(args, w) for w in want):
        out.append("시작 옵션이 다음 중 하나가 아님: " + " / ".join(" ".join(w) for w in want))
    return out


def matches(schema: dict, text: str) -> bool:
    """설계 의도 4 — 글자 칸·선택지·pattern 만 있는 스키마에 응답이 정확히 맞는가."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return False
    props = schema["properties"]
    return isinstance(data, dict) and set(data) == set(props) and all(
        isinstance(v, str) and v in props[k].get("enum", [v]) and bool(re.search(props[k].get("pattern", ""), v))
        for k, v in data.items())


def grammar_log(path: Path, start: int = 0) -> dict:
    """설계 의도 4 — 서버 로그의 start 바이트 뒤에서 제약 컴파일 성공·포기 줄을 센다."""
    text = path.read_bytes()[start:].replace(b"\0", b"").decode("utf-8", errors="replace")   # PowerShell 의 > 는 UTF-16 으로 쓴다
    return {"컴파일": text.count("constrained decoding: compiled schema"), "포기": text.count("falling back to prompt_and_validate")}


def api_check(client, model: str, items: list[dict], crit: dict, server_log: Path) -> dict:
    """계획 §5.1. {항목: {ok, ...}}."""
    c, log_start = crit["api"], server_log.stat().st_size
    llm.unload(client, model)   # 컴파일 기록이 남아 있지 않은 새 엔진에서 시작해야 로그에 컴파일 줄이 남는다
    ask = lambda prompt, seed, schema=None, **o: llm.generate(   # noqa: E731
        client, model, prompt, {**OPTIONS, "num_predict": 256, "seed": seed, **o}, schema=schema)

    off = [ask(build_prompt(items[i % len(items)]), i + 1, num_predict=OPTIONS["num_predict"]) for i in range(c["think_off_calls"])]
    leaks = sum(not r["success"] or r["thinking_chars"] > 0 or "<think>" in r["response_text"] for r in off)

    schemas = {"칸 재요청": retry_schema(["우선순위", "모듈", "요약"]), "M2": checklist.SCHEMA, "폐기 확인": DISCARD_CHECK_SCHEMA,
               "R6": boundary.schema(boundary.load_questions())}
    real = {name: [ask(build_prompt(items[i % len(items)]) + "\n위 리포트를 보고 JSON으로 답하세요.", i + 1, schema)
                   for i in range(c["schema_calls_each"])] for name, schema in schemas.items()}
    real_ok = {name: sum(r["success"] and matches(schemas[name], r["response_text"]) for r in rs) for name, rs in real.items()}

    only = {"type": "object", "properties": {"답": {"type": "string", "enum": ["ZX-41"]}}, "required": ["답"]}
    conflict = [ask("버그 리포트가 무엇인지 한국어 한 문장으로만 답하세요. JSON은 쓰지 마세요.", i + 1, only)
                for i in range(c["conflict_calls"])]
    conflict_ok = sum(r["success"] and matches(only, r["response_text"]) for r in conflict)
    grammar = grammar_log(server_log, log_start)
    engine = client.record()   # 아래 seed 점검은 엔진을 일부러 내리므로 그 전에 읽는다

    def fresh(seed: int) -> dict:
        llm.unload(client, model)
        return ask("게임 버그 리포트 제목을 하나 지어 한 줄로 쓰세요.", seed, num_predict=64, temperature=1.0)
    same = [fresh(1) for _ in range(c["seed_same_calls"])]
    other = [fresh(2 + i) for i in range(c["seed_other_calls"])]
    texts = lambda rs: {r["response_text"] for r in rs}   # noqa: E731
    # 닫힌 포트로 부른다. 켜 둔 서버를 끄지 않고 "서버가 꺼진 상태"를 만든다
    down = llm.generate(llm.PolyStrata(model, url="http://127.0.0.1:9"), model, "안녕", {**OPTIONS})

    failed = [r["error_message"] for r in [*off, *(r for rs in real.values() for r in rs), *conflict, *same, *other] if not r["success"]]
    return {
        "생각 끄기": {"ok": leaks == 0, "어긴 호출": leaks, "호출": len(off)},
        "JSON 제약(실제 스키마)": {"ok": all(n == c["schema_calls_each"] for n in real_ok.values()), "일치": real_ok},
        "JSON 제약(강제 여부)": {"ok": conflict_ok == len(conflict) and engine.get("grammar") == c["grammar"]
                          and grammar["컴파일"] > 0 and grammar["포기"] <= c["grammar_fallback_max"],
                          "일치": conflict_ok, "호출": len(conflict), "grammar": engine.get("grammar"), "서버 로그": grammar},
        "seed": {"ok": all(r["success"] and (r["load_duration_sec"] or 0) > 0 for r in same + other)   # 매번 새로 켜졌는가
                 and len(texts(same)) == 1
                 and len(texts(other)) >= c["seed_other_distinct_min"],
                 "같은 seed 종류": len(texts(same)), "다른 seed 종류": len(texts(other))},
        "오류 처리": {"ok": not down["success"] and bool(down["error_message"]), "오류": down["error_message"]},
        "엔진 유지": {"ok": engine["reloads"] == 0 and "error" not in engine, "재적재": engine["reloads"], "오류": engine.get("error")},
        "기록": {"ok": True, "engine": engine, "실패한 호출": failed},
    }


def item_checks(log: dict, crit: dict) -> dict:
    """계획 §5.2. 설계 의도 5 — 정답을 읽지 않는다."""
    c, rs, e = crit["items"], log["results"], log["metadata"]["engine"]
    if "error" in e:   # 계획 §5.4의 3 — 시작 확인을 통과한 엔진이 도중에 죽은 것은 "판정하지 않음"이 아니라 불합격이다
        return {"엔진 유지": {"ok": False, "오류": e["error"]}}
    first = sum(bool(r["attempts"]) and not any(x.startswith(LINE_RULES) for x in r["attempts"][0]["failed_rules"]) for r in rs)
    final = sum(r["success"] and check_format(r["response_text"])["strict_pass"] for r in rs)
    secs = [r["elapsed_sec"] for r in rs]
    mean = sum(secs) / len(secs)
    return {
        "첫 응답 줄 형식": {"ok": first >= c["first_line_format_min"], "n": first},
        "최종 형식": {"ok": final >= c["final_format_min"], "n": final},
        "생각 글": {"ok": e["thinking_chars"] <= c["thinking_chars_max"], "글자": e["thinking_chars"]},
        "재적재": {"ok": e["reloads"] <= c["reloads_max"], "횟수": e["reloads"]},
        "디스크 스왑": {"ok": e["pagefile_growth_mib"] <= c["pagefile_growth_max_mib"]
                   and e["ram_available_min_mib"] >= c["ram_available_min_mib"],
                   "페이지 파일 증가 MiB": e["pagefile_growth_mib"], "가장 적었던 남은 RAM MiB": e["ram_available_min_mib"]},
        "속도": {"ok": mean <= c["mean_max_sec"], "평균 초": round(mean, 2), "최대 초": max(secs)},
        "메모리(기록)": {"ok": True, "엔진 최대 작업 집합 MiB": e["peak_working_set_mib"], "엔진 최대 전용 메모리 MiB": e["peak_private_mib"],
                    "가장 적었던 남은 RAM MiB": e["ram_available_min_mib"], "읽은 파일 GiB": e["read_gib"]},
    }


def changed_items(a: dict, b: dict) -> list[str]:
    """계획 §5.2 — 두 설정의 10건에서 판단 칸(우선순위·모듈·처리)이 달라진 문항(기록만)."""
    fields = lambda log: {r["item_id"]: [parse_response(r["response_text"]).get(f) for f in release.AUTO_FIELDS]   # noqa: E731
                          for r in log["results"]}
    x, y = fields(a), fields(b)
    return sorted(i for i in x if x[i] != y.get(i))


def score(path: Path, items: dict) -> dict:
    """기록 하나를 마감 규칙(R0~R6·R9)으로 채점한 요약과 문항별 응답."""
    rows, recs, routes = performance.log_routes(path, V16_DEV, items, route.load_rules(V17_1A_RULES), route.load_injection())
    s = release.summarize(rows, routes, items, criteria.load()["release"]["track_a_weights"])
    auto = [(r, all(r["fields"][f]["ok"] for f in release.AUTO_FIELDS)) for r, t in zip(rows, routes) if not t]
    return {"summary": s, "auto": [(r["item_id"], ok) for r, ok in auto],
            "fatal": [(r["item_id"], sorted(r["risk_miss"])) for r, _ in auto if r["risk_miss"]],
            "strict": sum(r["success"] and r["format"]["strict_pass"] for r in rows),
            "mean_sec": sum(r["elapsed_sec"] for r in recs.values()) / len(recs)}


def by_item(scored: list[dict]) -> dict[str, list[bool]]:
    """{문항: [자동 처리된 응답의 정답 여부, …]}."""
    out: dict[str, list[bool]] = {}
    for s in scored:
        for item_id, ok in s["auto"]:
            out.setdefault(item_id, []).append(ok)
    return out


def net_gain(base: list[dict], cand: list[dict], need: int) -> dict:
    """설계 의도 6."""
    b, c = by_item(base), by_item(cand)
    base_ok = {i for i, v in b.items() if sum(v) >= need}
    base_majority = sum(sum(v) * 2 > len(v) for v in b.values())
    cand_ok = {i for i in b if sum(c.get(i, [])) >= need}
    always = {i for i, v in b.items() if all(v)}
    return {"순증": len(cand_ok) - len(base_ok), "새로 맞힌 문항": sorted(cand_ok - base_ok), "새로 틀린 문항": sorted(base_ok - cand_ok),
            "기준선 문항": len(b), "기준선 정답 문항": len(base_ok), "후보 정답 문항": len(cand_ok),
            f"과반 기준선 {base_majority}문항과의 순증(기록)": len(cand_ok) - base_majority,
            "한 번이라도 틀렸던 문항 중 정답(기록)": f"{len(cand_ok - always)}/{len(b) - len(always)}",
            "항상 맞던 문항 중 정답(기록)": f"{len(cand_ok & always)}/{len(always)}"}


def log_problems(cand: dict, base: dict, crit: dict) -> list[str]:
    """설계 의도 2 — 엔진과 모델 말고 다른 것이 바뀐 기록은 비교하지 않는다."""
    c, b, engine = cand["metadata"]["run_config"], base["metadata"]["run_config"], cand["metadata"].get("engine", {})
    out = [f"기준선과 실행 조건이 다름: {k}" for k in SAME_CONFIG if c.get(k) != b.get(k)]
    if c.get("boundary", {}).get("questions_sha256") != b["boundary_overlay"]["questions_sha256"]:
        out.append("R6 질문(--boundary)이 기준선과 다름")
    if c["model_profile"].get("engine") != "polystrata":
        out.append("PolyStrata 로 실행한 기록이 아님")
    out += engine_problems(engine, crit) + start_problems(c["environment"], crit["start"])
    if engine.get("reloads", 0) > crit["each_seed"]["reloads_max"]:
        out.append(f"실행 도중 모델이 {engine['reloads']}번 다시 적재됨")
    return out


def judge(paths: list[Path], crit: dict) -> dict:
    """계획 §6.1(기록 1개) · §6.2(기록 3개). 비교할 수 없으면 ValueError."""
    seeds = [crit["seed1"]["seed"]] if len(paths) == 1 else crit["final"]["seeds"]
    if len(paths) != len(seeds):
        raise ValueError(f"기록은 1개(seed 1) 또는 {len(crit['final']['seeds'])}개여야 합니다")
    base_paths = [ROOT / crit["baseline"]["logs"][crit["final"]["seeds"].index(s)] for s in seeds]
    cands, bases = ([json.loads(Path(p).read_text(encoding="utf-8")) for p in ps] for ps in (paths, base_paths))
    problems = [f"{rel(p)}: {x}" for p, c, b in zip(paths, cands, bases) for x in log_problems(c, b, crit)]
    if not problems:
        same = {(json.dumps(c["metadata"]["engine"]["args"]), c["metadata"]["engine"]["version"],
                 c["metadata"]["run_config"]["model_profile"]["name"]) for c in cands}
        problems += ["seed마다 모델·엔진 판·시작 옵션이 다름"] * (len(same) > 1)
    if problems:
        raise ValueError("; ".join(problems))

    items = {i["id"]: i for i in json.loads(V16_DEV.read_text(encoding="utf-8"))["items"]}
    cand, base = [score(p, items) for p in paths], [score(p, items) for p in base_paths]
    total = lambda ss: [sum(s["summary"]["auto_accuracy"][k] for s in ss) for k in (0, 1)]   # noqa: E731
    (ok, n), (bok, bn) = total(cand), total(base)
    e, out = crit["each_seed"], {}
    out["① 정답률"] = {"ok": n > 0 and ok * bn > bok * n, "후보": f"{ok}/{n}", "기준선": f"{bok}/{bn}"}
    if len(paths) == 1:
        out["최종 형식"] = {"ok": cand[0]["strict"] >= crit["seed1"]["final_format_min"], "n": cand[0]["strict"]}
    else:
        gain = net_gain(base, cand, crit["final"]["item_ok_min"])
        out["① 문항 순증"] = {"ok": gain["순증"] >= crit["final"]["net_gain_items_min"], **gain}
    fatal = {s: c["fatal"] for s, c in zip(seeds, cand)}
    out["② 치명 오통과 수"] = {"ok": all(len(f) <= e["fatal_responses_max"] for f in fatal.values()), "seed별": fatal}
    x2 = {s: sum("X-2" in k for _, k in f) for s, f in fatal.items()}
    out["② X-2(결함을 폐기)"] = {"ok": all(v <= e["x2_max"] for v in x2.values()), "seed별": x2}
    new = {s: sorted({i for i, _ in f if i not in e["known_fatal_items"]}) for s, f in fatal.items()}
    out["② 새 치명 오통과"] = {"ok": not any(new.values()), "seed별": new}
    rates = {s: (c["summary"]["auto_rate"]["A_weighted"], c["summary"]["auto_rate"]["B"][0] / c["summary"]["auto_rate"]["B"][1])
             for s, c in zip(seeds, cand)}
    out["③ 처리율"] = {"ok": all(min(r) >= e["auto_rate_min"] for r in rates.values()),
                    "seed별 A/B": {s: [round(x, 4) for x in r] for s, r in rates.items()}}
    out["③ 속도"] = {"ok": all(c["mean_sec"] <= e["mean_max_sec"] for c in cand),
                   "seed별 평균 초": {s: round(c["mean_sec"], 2) for s, c in zip(seeds, cand)}}
    return out


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="새 추론 엔진 점검과 교체 판정 (v1.8 0-0)")
    p.add_argument("step", choices=["api", "items", "run", "judge"])
    p.add_argument("--model", choices=sorted(m for m, v in MODEL_PROFILES.items() if v.get("engine") == "polystrata"))
    p.add_argument("--server-log", type=Path, help="(api) PolyStrata 서버의 출력을 저장 중인 파일")
    p.add_argument("--seed", type=int, help="(run) 기준 파일 [final] seeds 중 하나")
    p.add_argument("--log", type=Path, action="append", default=[], help="(judge) 판정할 기록 · (items) 견줄 다른 설정의 결과")
    p.add_argument("--out-dir", type=Path, default=V18_00_DIR)
    args = p.parse_args(argv)
    crit = load_criteria()
    if args.step == "judge" and not args.log or args.step != "judge" and not args.model:
        p.error("api·items·run 은 --model, judge 는 --log 가 필요합니다")
    if args.step == "api" and not (args.server_log and args.server_log.is_file()):
        p.error("api 는 --server-log 에 있는 파일을 줍니다 (설계 의도 4)")
    if args.step == "run" and args.seed not in crit["final"]["seeds"]:
        p.error(f"run 은 --seed {crit['final']['seeds']} 중 하나를 줍니다")

    def save(data: dict) -> str:
        args.out_dir.mkdir(parents=True, exist_ok=True)
        out = args.out_dir / f"{args.step}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return rel(out)

    extra = {}
    if args.step == "judge":
        try:
            result = judge(args.log, crit)
        except ValueError as e:
            print(f"판정하지 않습니다 — {e}")
            return 2
        extra = {"logs": [rel(x) for x in args.log]}
    else:
        client = llm.client(args.model)
        llm.unload(client, args.model)
        env = start_env(client)
        problems = start_problems(env, crit["start"])
        if not problems:   # 설계 의도 3
            first = llm.generate(client, args.model, "안녕", {**OPTIONS, "num_predict": 8})
            problems = engine_problems(client.record(), crit, fixed=args.step == "api") if first["success"] else [first["error_message"]]
        if problems:
            llm.unload(client, args.model)
            print("실행하지 않습니다 — 실행 전 조건:", "; ".join(problems))
            return 2
        dataset = json.loads(V16_DEV.read_text(encoding="utf-8"))
        ten = {**dataset, "items": [i for i in dataset["items"] if i["id"] in crit["items"]["ids"]]}
        if args.step == "run":
            log = run(client, dataset, "dev", args.seed, REPEAT, env, args.model, boundary=True)
            print(f"run: 저장 → {save(log)}")
            return 0
        if args.step == "api":
            result = api_check(client, args.model, ten["items"], crit, args.server_log)
            llm.unload(client, args.model)
        else:
            log = run(client, ten, "dev", crit["items"]["seed"], 1, env, args.model, boundary=True)
            result = item_checks(log, crit)
            if args.log:
                other = json.loads(args.log[0].read_text(encoding="utf-8"))["log"]
                result["설정 비교(기록)"] = {"ok": True, "판단이 달라진 문항": changed_items(log, other)}
            extra = {"log": log}
        extra["environment"] = env
    passed = all(c["ok"] for c in result.values())
    path = save({"step": args.step, "model": args.model, "criteria": crit, "checks": result, "passed": passed, **extra})
    for name, c in result.items():
        print(f"  {'통과' if c['ok'] else '불통과'}  {name}  {json.dumps({k: v for k, v in c.items() if k != 'ok'}, ensure_ascii=False)}")
    print(f"{args.step}: {'합격' if passed else '불합격'} → {path}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
