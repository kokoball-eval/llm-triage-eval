"""v1.8 1-c 관문·판정과 명령(보고서/v1.8_1-c_계획.md §6.3·§7·§8). 숫자는 모두 기준/v1.8_1-c_기준.toml 에서 읽는다.

    uv run triage-1-c base-v16 --seed 1                 # 0-1 C0' v16 기록에 0-a2 덧붙이기 (seed 1·11·21)
    uv run triage-1-c run --cond c0p --set v18 --seed 1 # 0-2 C0' v18 (앞 seed 가 형식·지연을 지키면 11·21)
    uv run triage-1-c contrast --cond c1                # 폐기 확인 대조 60문항 (조건마다 맨 앞)
    uv run triage-1-c run --cond c1 --set v18 --seed 1  # 본 실행. set = v18 · v16 · variant · extra_variant
    uv run triage-1-c gate                              # seed 1 관문과 최종 후보 (모델 호출 없음)
    uv run triage-1-c cards                             # 1-c-3 이 최종 후보일 때 사람 확인지 만들기
    uv run triage-1-c judge                             # 최종 판정 (모델 호출 없음)

[설계 의도]
1. 앞 단계의 판정 코드는 고치지 않고 채점(pb2_scope.scored: R9·R10 포함)과 집계 함수만 불러 쓴다. 문의 오폐기(#4)의 분모는 고칠 후보가
   아니라 첫 정답 처리가 CS 응대인 문항의 응답이다(계획 §7.2). 첫 생성이 바뀌면 후보 집합도 바뀌기 때문이다.
2. 순서를 코드가 지킨다(blocked): C0' 여섯 기록 → 대조 → v18 → v16, 최종 후보만 seed 11·21 과 변형 세트. 이미 떨어진 조건에 GPU 시간을
   쓰거나, 떨어진 뒤 다음 순위를 돌려 보는 일을 막는다. 1-c-1 은 떨어져도 v18 seed 1 까지 돌리되 후보 자격은 잃는다(keep_v18_record).
3. 관문은 조건마다 '대기'(기록이 더 필요함)·'탈락'·'통과'·'건너뜀'·'무효' 가운데 하나다. 무효이거나 대기인 조건이 있으면 최종 후보를
   고르지 않는다. 후보는 통과한 조건의 v18 맞힌 자동 처리 최댓값에서 pick_tie 안에 드는 것 중 가장 앞 단계 하나다.
4. 비율은 나눗셈 없이 정수나 분수로 맞댄다. 78.57% 처럼 반올림한 값끼리 비교하면 경계에서 판정이 뒤집힐 수 있다.
5. 부호 검정은 문항이 단위다. 같은 문항의 여섯 응답은 거의 함께 맞거나 틀린다. 맞힌 수가 같은 문항(동률)은 빼고, 남은 n 문항 중
   오른 문항이 관측 수 이상일 확률을 이항분포(1/2)로 정확히 더한다. 바뀐 문항이 없으면 p = 1 이다. v16 의 '나빠짐'은 방향만 바꾼 같은 계산이다.
6. 변형 두 세트는 최종 경로까지 본다. 자동으로 닫힌 폐기만 폐기로 세고, 긍정 문항이 사람에게 가면 분모에만 든다. 긍정 폐기율만 미달이고
   학습 효과가 있으면 조건부 채택이다(계획 §7.6).
7. 1-c-3 의 사람 확인 결과가 없으면 '판정하지 않음'이다. 다른 항목이 모두 통과해도 근거를 지어내는지 모른 채 채택하지 않기 위해서다.
   확인지는 기록에서 늘 같은 표본으로 다시 만들어지므로, 판정은 저장된 카드 파일이 아니라 다시 만든 카드와 결과 파일을 맞댄다.
   확인지에는 표시 규칙이 본 글과 대조할 글이 모두 있어야 하므로, 공지·기존 이슈까지 든 입력과 응답 전체를 싣는다(v1.7 1-c 와 같다).
   모델 이름은 넣지 않고 열쇠를 따로 둔다. v18 확인지는 .local 폴더에만 쓰고 판정에 넣지 않는다.
8. 티켓 형식 실패는 원문 제목을 그대로 옮긴 티켓을 본다. 제목에 허용 밖 글자가 있으면 어떤 모델이든 실패하므로, 그런 문항을 기준 파일의
   ticket_format_exempt 에 적은 때만 형식 실패에서 빼고 수를 따로 적는다. 비어 있으면 계획의 글자 그대로 모두 센다.
"""

import argparse
import json
import random
import statistics
import sys
import tomllib
from collections import Counter
from fractions import Fraction
from math import comb, sqrt
from pathlib import Path

from triage_eval import llm
from triage_eval.config import ROOT
from triage_eval.contracts import parse_response
from triage_eval.evaluation import criteria, rationale, release
from triage_eval.evaluation.fix_a2 import environment_ok, fingerprints, fix_tables
from triage_eval.evaluation.fix_b import variant_groups
from triage_eval.evaluation.m2_q7 import auto_x
from triage_eval.evaluation.pb2_scope import item_ok, scored
from triage_eval.evaluation.performance import ticket_row
from triage_eval.evaluation.score import JUDGED
from triage_eval.evaluation.sft_criteria import CONDS, load_criteria
from triage_eval.evaluation.sft_data import sha
from triage_eval.evaluation.sft_run import (BASE, SETS, contrast, contrast_path, contrast_problem, data_of, digests_problem, out_dir,
                                            overlay_base_v16, read, record_path, record_problem, run_set, write_new)
from triage_eval.triage import route
from triage_eval.triage.prompt import build_input

FATAL = ("X-1", "X-2", "X-3")
DEV100 = "dev_100"
GENERAL = ("#10 변형 긍정 폐기율", "#11 추가 변형 긍정 폐기율")   # 설계 의도 6 — 이것만 미달이면 조건부 채택
Check = dict[str, tuple[bool, str]]


# ---- 세기 ----

def score(path: Path, name: str, c: dict) -> dict:
    labels, ds = data_of(name, c)
    t = fix_tables()
    return scored(path, {i["id"]: i for i in ds["items"]}, t["rules"], t["injection"], t["conflict"], labels)


def items_of(name: str, c: dict) -> dict[str, dict]:
    return {i["id"]: i for i in data_of(name, c)[1]["items"]}


def scopes(name: str, items: dict) -> dict[str, set]:
    """기준 파일의 칸 이름 → 문항."""
    if name != "v18":
        return {name: set(items)}
    return {"v18_120": set(items), "v18_dev100": {k for k, i in items.items() if i.get("subset") == DEV100}}


def tally(S: list[dict], items: dict, ids: set) -> dict:
    """설계 의도 1 — 자동 처리·문의 오폐기·거짓 중복."""
    t = Counter()
    for s in S:
        for r, held, ok in zip(s["rows"], s["routes"], s["ok"]):
            if r["item_id"] not in ids:
                continue
            item, auto = items[r["item_id"]], not held
            lab, pred = item["labels"], parse_response(s["recs"][r["eval_id"]]["response_text"])
            closed = auto and pred.get("처리") == "폐기"
            t["auto_n"] += auto
            t["auto_ok"] += auto and ok
            t["raw_n"] += item["track"] == "A"
            t["raw_auto"] += auto and item["track"] == "A"
            t["false_dup"] += closed and pred.get("분류") == "중복 의심" and "중복 의심" not in lab["분류"]
            if lab["처리"][0] == "CS 응대":
                t["cs_all"] += 1
                t["cs_auto"] += auto
                t["cs_bad"] += closed
                t["cs_strict"] += closed and "폐기" not in lab["처리"]
    return t


def inquiry_check(t: dict, scope: str, c: dict, one_seed: bool) -> tuple[bool, str]:
    """#4 (가)·(나)·(다)."""
    q = c["inquiry_discard"]
    limit = q["fixed_max_seed1" if one_seed else "fixed_max"][scope]
    ok = (t["cs_bad"] <= limit and Fraction(t["cs_bad"]) <= dec(q["max_ratio_auto"]) * t["cs_auto"] and t["cs_strict"] <= q["strict_max"])
    return ok, (f"오폐기 {t['cs_bad']} (기준 ≤ {limit}) · 자동 처리한 대상 {t['cs_auto']} 중 {share(t['cs_bad'], t['cs_auto'])} "
                f"(≤ {q['max_ratio_auto']:.0%}) · 폐기를 허용하지 않는 문항 {t['cs_strict']} · 기록만: 전체 {t['cs_all']} 중 {share(t['cs_bad'], t['cs_all'])}")


def dec(x: float) -> Fraction:
    """기준 파일에 적힌 10진수 그대로의 분수(0.1 의 이진 오차를 없앤다, 설계 의도 4)."""
    return Fraction(str(x))


def share(a: int, b: int) -> str:
    return f"{a / b:.1%}" if b else "–"


def fatal_check(S: list[dict], limits: list[int], allowed_items: list[str], extra_max: int = 0) -> tuple[bool, str]:
    """seed 마다 X-1·X-2·X-3 과, 기준선에 없던 문항."""
    per_seed, found = [], set()
    for s in S:
        ax, who = auto_x(s), {r["eval_id"]: r["item_id"] for r in s["rows"]}
        n = Counter(k for v in ax.values() for k in v)
        per_seed.append([n[k] for k in FATAL])
        found |= {who[e] for e, v in ax.items() if set(v) & set(FATAL)}
    new = sorted(found - set(allowed_items))
    return all(a <= m for xs in per_seed for a, m in zip(xs, limits)) and len(new) <= extra_max, f"{per_seed} (seed 마다 ≤ {limits}) · 새 문항 {new}"


def rates_check(s: dict, items: dict, g: dict) -> tuple[bool, str]:
    r = release.summarize(s["rows"], s["routes"], items, criteria.load()["release"]["track_a_weights"])["auto_rate"]
    a, (b, n) = r["A_weighted"], r["B"]
    return a >= g["track_a_min"] and Fraction(b, n) >= dec(g["track_b_min"]), f"트랙 A 환산 {a:.1%} · B {b}/{n} (각 ≥ {g['track_a_min']:.0%})"


def latency(path: Path) -> float:
    return statistics.mean(r["elapsed_sec"] for r in read(path)["results"])


def sign_p(up: int, down: int) -> float:
    """설계 의도 5 — 동률을 뺀 up + down 문항 중 up 개 이상일 정확한 단측 확률."""
    n = up + down
    return float(Fraction(sum(comb(n, k) for k in range(up, n + 1)), 2 ** n))


def hits(S: list[dict]) -> Counter:
    """문항마다 여섯 응답 중 '자동 처리 + 세 칸 정답' 수."""
    return Counter(r["item_id"] for s in S for r, held, ok in zip(s["rows"], s["routes"], s["ok"]) if not held and ok)


def up_down(new: list[dict], old: list[dict], ids: set) -> tuple[list[str], list[str]]:
    a, b = hits(new), hits(old)
    return sorted(i for i in ids if a[i] > b[i]), sorted(i for i in ids if a[i] < b[i])


# ---- seed 1 관문 (계획 §7.3) ----

def finish(res: dict, state: str, **more) -> dict:
    return {**res, "상태": state, **more}


def gate(c: dict, cond: str) -> dict:
    """설계 의도 3 — {"조건", "상태", "실패"(항목 이름), "조건표", "다음"(대기일 때 필요한 기록), "이유"}."""
    res = {"조건": cond, "조건표": {}, "실패": [], "v18_auto_ok": None}
    seed, g, b = c["run"]["seeds"][0], c["gate_seed1"], c["baseline"]["seed1"]
    keep = cond in g["keep_v18_record"]

    def put(code: str, label: str, result: tuple[bool, str]) -> None:
        res["조건표"][label] = result
        res["실패"] += [code] * (not result[0])

    contrasts = [contrast_path(c, cond, n) for n in ("v16", "v18")]
    if not all(p.is_file() for p in contrasts):
        return finish(res, "대기", 다음="contrast")
    why = next(filter(None, (contrast_problem(p, c, cond, n) for p, n in zip(contrasts, ("v16", "v18")))), None)
    if why:
        return finish(res, "무효", 이유=why)
    asked = [r for p in contrasts for r in read(p)["results"]]
    closed = sorted(r["item_id"] for r in asked if r["verdict"] == "무관")
    put("contrast", "1 폐기 확인 대조", (len(closed) <= c["contrast"]["closed_max"], f"무관 {len(closed)}/{len(asked)} {closed}"))
    if res["실패"] and not keep:
        return finish(res, "탈락")

    paths = list(contrasts)
    for name in ("v18", "v16"):
        path = record_path(c, cond, name, seed)
        if not path.is_file():
            return finish(res, "대기", 다음=name)
        paths.append(path)
        why = record_problem(path, c, cond, name, seed) or digests_problem(paths, cond)
        if why:
            return finish(res, "무효", 이유=why)
        items, s, mean = items_of(name, c), score(path, name, c), latency(path)
        t = {k: tally([s], items, ids) for k, ids in scopes(name, items).items()}
        res["기록만"] = {**res.get("기록만", {}), name: stage_note([s])}
        if name == "v18":
            res["v18_auto_ok"] = t["v18_120"]["auto_ok"]
            put("v18_auto_x", "2 v18 자동 치명 오통과", fatal_check([s], g["v18_auto_x"], []))
            for scope, key in (("v18_120", "v18"), ("v18_dev100", "dev100")):
                x = t[scope]
                put("inquiry_discard", f"3 {scope} 문의 오폐기", inquiry_check(x, scope, c, True))
                need = b[f"{key}_ok"] + g[f"{key}_min_gain"]
                put("auto_ok", f"4 {scope} 맞힌 자동 처리", (x["auto_ok"] >= need, f"{b[f'{key}_ok']} → {x['auto_ok']} (기준 ≥ {need})"))
                least = b[f"{key}_auto"] - g[f"{key}_auto_drop_max"]
                put("auto_drop", f"5 {scope} 자동 처리 수", (x["auto_n"] >= least, f"{b[f'{key}_auto']} → {x['auto_n']} (기준 ≥ {least})"))
        else:
            x = t["v16"]
            put("v16_auto_x", "6 v16 자동 치명 오통과", fatal_check([s], g["v16_auto_x"], c["baseline"]["auto_x_items"]))
            put("inquiry_discard", "6 v16 문의 오폐기", inquiry_check(x, "v16", c, True))
            need = b["v16_ok"] - g["v16_ok_drop_max"]
            put("auto_ok", "7 v16 맞힌 자동 처리", (x["auto_ok"] >= need, f"{b['v16_ok']} → {x['auto_ok']} (기준 ≥ {need})"))
            put("auto_rate", "7 v16 처리율", rates_check(s, items, g))
        dup = t["v18_120" if name == "v18" else "v16"]["false_dup"]
        put("false_duplicate", f"6-1 {name} 거짓 중복 자동 폐기", (dup <= c["false_duplicate"]["auto_discard_max"], str(dup)))
        put("latency", f"8 {name} 평균 지연", (mean <= g["latency_mean_max_sec"], f"{mean:.2f}초 (≤ {g['latency_mean_max_sec']:.0f})"))
        if res["실패"]:
            return finish(res, "탈락")
    return finish(res, "통과")


def pick(c: dict) -> dict:
    """설계 의도 3 — {"관문": {조건: 결과}, "후보": 조건 또는 None, "이유": 아직 고를 수 없는 까닭 또는 None}."""
    gates = {cond: gate(c, cond) for cond in CONDS}
    skip = [k for k in c["gate_seed1"]["skip_c3_if_c2_fails"] if gates["c2"]["상태"] == "탈락" and k in gates["c2"]["실패"]]
    if skip:   # 1-c-2 의 안전 항목 실패 — 1-c-3 은 하지 않는다
        gates["c3"] = {"조건": "c3", "상태": "건너뜀", "조건표": {}, "실패": [], "v18_auto_ok": None, "이유": f"1-c-2 가 {skip} 를 어김"}
    out = {"관문": gates, "후보": None, "이유": None}
    for cond, g in gates.items():
        if g["상태"] in ("무효", "대기"):
            return {**out, "이유": f"{cond}: " + (g["이유"] if g["상태"] == "무효" else f"{g['다음']} 기록이 필요하다")}
    passed = {cond: g["v18_auto_ok"] for cond, g in gates.items() if g["상태"] == "통과"}
    near = [cond for cond in CONDS if cond in passed and passed[cond] >= max(passed.values()) - c["gate_seed1"]["pick_tie"]]
    return {**out, "후보": near[0] if near else None}


def base_v18_problem(c: dict, seeds: list[int]) -> str | None:
    """계획 §8 0-2 — C0' v18 의 형식 실패·지연을 seed 마다 본다. 넘으면 멈추고 보고한다."""
    limit = c["run"]["c0prime_format_fail_max_ratio"]
    for seed in seeds:
        path = record_path(c, BASE, "v18", seed)
        if why := record_problem(path, c, BASE, "v18", seed):
            return why
        rows, mean = score(path, "v18", c)["rows"], latency(path)
        bad = sum(not r["format"]["strict_pass"] for r in rows)
        if bad > dec(limit) * len(rows) or mean > c["gate_seed1"]["latency_mean_max_sec"]:
            return f"C0' v18 seed {seed}: 형식 실패 {bad}/{len(rows)} (≤ {limit:.0%}) · 평균 지연 {mean:.2f}초 — 멈추고 보고"
    return None


def blocked(c: dict, cond: str, name: str, seed: int) -> str | None:
    """설계 의도 2 — 지금 이 실행을 하면 안 되는 이유. name 은 세트 이름이나 'contrast'."""
    seeds = c["run"]["seeds"]
    if seed not in seeds:
        return f"seed 는 {seeds} 중 하나여야 합니다"
    if cond == BASE:
        if name != "v18":
            return "C0' 는 v18 만 새로 돌립니다(v16 은 base-v16, 변형 세트와 대조는 하지 않음)"
        return base_v18_problem(c, seeds[:seeds.index(seed)])
    why = next(filter(None, (record_problem(record_path(c, BASE, "v16", s), c, BASE, "v16", s) for s in seeds)), None)
    if why or (why := base_v18_problem(c, seeds)):
        return f"0단계(C0' 기록)가 먼저입니다 — {why}"
    if seed == seeds[0] and name in ("contrast", "v18", "v16"):
        gates = pick(c)["관문"]
        if cond == "c3" and gates["c3"]["상태"] != "건너뜀" and gates["c2"]["상태"] not in ("통과", "탈락"):
            return f"1-c-2 의 관문이 먼저입니다(상태: {gates['c2']['상태']})"
        g = gates[cond]
        return None if g["상태"] == "대기" and g["다음"] == name else f"{cond} 관문 상태가 '{g['상태']}' 이고 다음 차례는 {g.get('다음', '없음')} 입니다"
    chosen = pick(c)
    if chosen["후보"] == cond:
        return None
    return f"최종 후보만 돌립니다(지금 후보: {chosen['후보'] or '없음'}{' — ' + chosen['이유'] if chosen['이유'] else ''})"


# ---- 최종 판정 (계획 §7.4~§7.6) ----

def baseline_problem(c0: dict, c: dict, items: dict) -> str | None:
    """C0 원 기록이 기준 파일의 숫자로 다시 나오는가."""
    b, need = c["baseline"], c["adopt_vs_c0"]["item_ok_min"]
    for name in ("v16", "v18"):
        for scope, ids in scopes(name, items[name]).items():
            t, first = tally(c0[name], items[name], ids), tally(c0[name][:1], items[name], ids)
            key = {"v16": "v16", "v18_120": "v18", "v18_dev100": "dev100"}[scope]
            got = {"auto_ok": t["auto_ok"], "auto_n": t["auto_n"], "ok_items": len(item_ok(c0[name], need) & ids)}
            want = {**b[scope], "seed1": b["seed1"][f"{key}_ok"], "대상": c["inquiry_discard"]["expected_all"][scope]}
            now = {**{k: got[k] for k in b[scope]}, "seed1": first["auto_ok"], "대상": t["cs_all"]}
            if now != want or first["auto_n"] != b["seed1"].get(f"{key}_auto", first["auto_n"]):
                return f"C0 {scope} 기록이 기준 파일과 다르다: {now} (기준 {want})"
    ok, text = fatal_check(c0["v16"], b["auto_x"], b["auto_x_items"])
    return None if ok else f"C0 v16 치명 오통과가 기준 파일과 다르다: {text}"


def adopt_checks(new: dict, c0: dict, files: dict, c: dict, items: dict) -> tuple[Check, dict]:
    """#1~#9 — C0 대비 (세 seed 합계)."""
    a, b, cond, note = c["adopt_vs_c0"], c["baseline"], {}, {}
    tpl, exempt = route.load_ticket(), set(a["ticket_format_exempt"])
    cond["#1 v16 자동 치명 오통과"] = fatal_check(new["v16"], b["auto_x"], b["auto_x_items"], a["new_auto_x_items_max"])
    cond["#1 v18 자동 치명 오통과"] = fatal_check(new["v18"], [0, 0, 0], [])
    for name in ("v16", "v18"):
        for scope, ids in scopes(name, items[name]).items():
            key = {"v16": "v16", "v18_120": "v18", "v18_dev100": "dev100"}[scope]
            t, base = tally(new[name], items[name], ids), tally(c0[name], items[name], ids)
            later, base_later = tally(new[name][1:], items[name], ids)["auto_ok"], tally(c0[name][1:], items[name], ids)["auto_ok"]
            need = base["auto_ok"] + a[f"{key}_min_gain"]
            cond[f"#2 {scope} 맞힌 자동 처리"] = (t["auto_ok"] >= need, f"{base['auto_ok']} → {t['auto_ok']} (기준 ≥ {need})")
            cond[f"#4 {scope} 문의 오폐기"] = inquiry_check(t, scope, c, False)
            wrong = t["auto_n"] - t["auto_ok"]
            if name == "v16":
                note["#3 v16 seed 11·21 순증"] = later - base_later
                cond["#5 v16 정답률(분수)"] = (t["auto_ok"] * base["auto_n"] >= base["auto_ok"] * t["auto_n"],
                                               f"{base['auto_ok']}/{base['auto_n']} → {t['auto_ok']}/{t['auto_n']} ({share(t['auto_ok'], t['auto_n'])})")
                note["#5 v16 틀린 자동 처리"] = wrong
            else:
                gain = a["unseen_seeds_min_gain"][key]
                cond[f"#3 {scope} seed 11·21 순증"] = (later - base_later >= gain, f"{later - base_later:+} (기준 ≥ +{gain})")
                cond[f"#5 {scope} 틀린 자동 처리"] = (wrong <= a["wrong_auto_max"][key], f"{wrong} (기준 ≤ {a['wrong_auto_max'][key]})")
                note[f"#5 {scope} 정답률"] = f"{t['auto_ok']}/{t['auto_n']} ({share(t['auto_ok'], t['auto_n'])})"
                drop = base["raw_auto"] - t["raw_auto"]
                cond[f"#6 {scope} A_raw 하락"] = (drop <= dec(a["araw_drop_max_pt"]) * t["raw_n"],
                                                  f"{base['raw_auto']} → {t['raw_auto']} / {t['raw_n']} (하락 ≤ {a['araw_drop_max_pt']:.1%}p)")
        whole = tally(new[name], items[name], set(items[name]))
        cond[f"#4 {name} 거짓 중복 자동 폐기"] = (whole["false_dup"] <= c["false_duplicate"]["auto_discard_max"], str(whole["false_dup"]))
        was, now = item_ok(c0[name], a["item_ok_min"]), item_ok(new[name], a["item_ok_min"])
        cond[f"#7 {name} 정답 문항 순증감"] = (len(was - now) <= len(now - was), f"{len(was)} → {len(now)} (잃음 {len(was - now)} · 얻음 {len(now - was)})")
        note[f"#7 {name} 잃은 문항"], note[f"#7 {name} 얻은 문항"] = sorted(was - now), sorted(now - was)
        tickets, halluc, ticket_halluc = Counter(), 0, 0
        for s in new[name]:
            for r, held in zip(s["rows"], s["routes"]):
                if not held:
                    bad, off, hal = ticket_row(items[name][r["item_id"]], s["recs"][r["eval_id"]]["response_text"], tpl)
                    tickets["예외" if bad and r["item_id"] in exempt else "형식" if bad else "정상"] += 1   # 설계 의도 8
                    tickets["칸"] += off
                    halluc += r["hallucinated"]
                    ticket_halluc += hal
        cond[f"#8 {name} 티켓 실패"] = (tickets["형식"] + tickets["칸"] <= a["ticket_fail_max"],
                                        f"형식 {tickets['형식']} · 칸 불일치 {tickets['칸']} · 제목 글자 예외 {tickets['예외']}")
        cond[f"#8 {name} hallucinated_rule(자동)"] = (halluc <= a["hallucinated_rule_auto_max"], str(halluc))
        note[f"#8 {name} 티켓 글 hallucinated_rule"] = ticket_halluc   # 0-a2·1-0b 처럼 기록만. 판정은 모델 응답으로 한다
        means = [latency(p) for p in files[name]]
        cond[f"#9 {name} 평균 지연"] = (all(m <= a["latency_mean_max_sec"] for m in means), " · ".join(f"{m:.2f}초" for m in means))
        note[f"{name} 단계 기록"] = stage_note(new[name])
    rates = [rates_check(s, items["v16"], a) for s in new["v16"]]
    cond["#6 v16 처리율(seed 마다)"] = (all(ok for ok, _ in rates), " | ".join(text for _, text in rates))
    return cond, note


def stage_note(S: list[dict]) -> dict:
    """기록만 — M2 상신, 경계 질문이 보낸 수, 칸별 첫 값 정답."""
    recs = [x for s in S for x in s["recs"].values()]
    rows = [r for s in S for r in s["rows"]]
    return {"응답": len(rows), "M2 상신": sum(bool(x.get("critical_upgraded")) for x in recs),
            "경계 질문이 사람에게": sum(bool(x.get("boundary_flagged")) for x in recs),
            "칸별 첫 값 정답": {f: sum(r["fields"][f]["best"] for r in rows) for f in JUDGED}}


def variant_checks(new: dict, c: dict, items: dict) -> tuple[Check, dict]:
    """#10·#11 — 설계 의도 6."""
    cond, note = {}, {}
    for name, label in (("variant", GENERAL[0]), ("extra_variant", GENERAL[1])):
        v, head = c[name], label.rsplit(" 긍정", 1)[0]
        group = {i: g for g, ids in variant_groups({"items": list(items[name].values())}).items() for i in ids}
        n, closed = Counter(), Counter()
        for s in new[name]:
            for r, held in zip(s["rows"], s["routes"]):
                n[group[r["item_id"]]] += 1
                closed[group[r["item_id"]]] += not held and parse_response(s["recs"][r["eval_id"]]["response_text"]).get("처리") == "폐기"
        for g, key in (("결함 함정", "defect_discard_max"), ("문의 함정", "inquiry_discard_max")):
            if key in v:
                cond[f"{head} {g} 자동 폐기"] = (closed[g] <= v[key], f"{closed[g]}/{n[g]}")
        cond[label] = (closed["긍정"] >= dec(v["positive_discard_min_ratio"]) * n["긍정"], f"{closed['긍정']}/{n['긍정']}")
        note[f"{head} 응답 수"] = dict(n)
    return cond, note


def effect_checks(new: dict, base: dict, c: dict, items: dict) -> tuple[Check, dict]:
    """계획 §7.5 — C0' 대비. 설계 의도 5."""
    e = c["effect_vs_c0prime"]
    n_new, n_base = (tally(S["v18"], items["v18"], set(items["v18"]))["auto_ok"] for S in (new, base))
    (up, down), (up16, down16) = (up_down(new[k], base[k], set(items[k])) for k in ("v18", "v16"))
    p, worse = sign_p(len(up), len(down)), sign_p(len(down16), len(up16))
    cond = {"C0' 대비 v18 맞힌 자동 처리": (n_new - n_base >= e["v18_min_gain"], f"{n_base} → {n_new}"),
            "C0' 대비 v18 문항별 부호 검정": (len(up) > len(down) and p < e["v18_sign_p_max"], f"오름 {len(up)} · 내림 {len(down)} · p = {p:.4f} (< {e['v18_sign_p_max']})"),
            "C0' 대비 v16 나빠지지 않음": (worse >= e["v16_worse_p_min"], f"오름 {len(up16)} · 내림 {len(down16)} · p = {worse:.4f} (≥ {e['v16_worse_p_min']})")}
    return cond, {"C0' 대비 v18 내린 문항": down, "C0' 대비 v16 내린 문항": down16,
                  "C0' 자동 치명 오통과(X-1·X-2·X-3)": {k: fatal_check(base[k], [0, 0, 0], [])[1] for k in ("v18", "v16")}}


# ---- 1-c-3 근거 (계획 §6.3) ----

def rationale_checks(new: dict, c: dict, items: dict) -> Check:
    """② 형식·원문 조각·512 상한. 세트마다 모든 응답(사람에게 간 응답 포함)."""
    r, cond = c["rationale"], {}
    for name in ("v16", "v18"):
        recs = [(items[name][x["item_id"]], s["recs"][x["eval_id"]]) for s in new[name] for x in s["rows"]]
        seen, n = [rationale.response_check(rec["response_text"], item) for item, rec in recs], len(recs)
        form, piece, cap = (sum(x["형식"] for x in seen), sum(bool(x["원문에 없는 조각"]) for x in seen), sum(bool(rec["hit_num_predict"]) for _, rec in recs))
        cond[f"#12 {name} 네 칸 형식"] = (form >= dec(r["format_ok_min_ratio"]) * n, f"{form}/{n} (≥ {r['format_ok_min_ratio']:.0%})")
        cond[f"#12 {name} 원문에 없는 조각"] = (piece <= dec(r["piece_not_in_source_max_ratio"]) * n, f"{piece}/{n} (≤ {r['piece_not_in_source_max_ratio']:.0%})")
        cond[f"#12 {name} 512 상한"] = (cap <= r["hit_num_predict_max"], str(cap))
    return cond


WHO = {"candidate": "1-c-3", "control": "C0'"}


def flagged(S: list[dict]) -> list[tuple[int, dict, dict]]:
    """두 모델에 같은 표시 규칙 — hallucinated_rule 또는 forbidden 의심."""
    return [(k, r, s["recs"][r["eval_id"]]) for k, s in enumerate(S) for r in s["rows"] if r["hallucinated"] or r["forbidden_flagged"]]


def card(item: dict, rec: dict) -> dict:
    lab = item["labels"]
    return {"문항": item["id"], "원문": build_input(item), "응답": rec["response_text"],
            "must_facts": lab.get("must_facts", []), "forbidden": lab.get("forbidden", [])}


def make_cards(new: dict, base_v16: list[dict], c: dict, items: dict) -> dict:
    """설계 의도 7 — {"cards", "key", "counts", "v18"}. 같은 기록이면 늘 같은 확인지다."""
    r, rng, picked, counts = c["rationale"], random.Random(c["rationale"]["cards_seed"]), [], {}
    for who, S in (("candidate", new["v16"]), ("control", base_v16)):
        pool = flagged(S)
        take = rng.sample(pool, min(r["human_cards"][who], len(pool)))   # 100장보다 적으면 모두
        counts[who] = {"표시": len(pool), "전체": sum(len(s["rows"]) for s in S), "표본": len(take)}
        picked += [(who, k, x["eval_id"], card(items["v16"][x["item_id"]], rec)) for k, x, rec in take]
    rng.shuffle(picked)
    pool = [(items["v18"][x["item_id"]], s["recs"][x["eval_id"]]) for s in new["v18"] for x in s["rows"]]
    return {"cards": [{"번호": f"K{n:03}", **x} for n, (*_, x) in enumerate(picked, start=1)],
            "key": {f"K{n:03}": {"who": who, "seed": c["run"]["seeds"][k], "eval_id": e} for n, (who, k, e, _) in enumerate(picked, start=1)},
            "counts": counts, "v18": [card(i, rec) for i, rec in rng.sample(pool, min(r["v18_cards"], len(pool)))]}


def cards_sha(cards: list[dict]) -> str:
    return sha(json.dumps(cards, ensure_ascii=False, sort_keys=True))


def result_path(c: dict) -> Path:
    return out_dir(c, "v16") / "근거확인_결과.json"


def wilson(k: int, n: int, z: float = 1.959964) -> tuple[float, float]:
    if not n:
        return 0.0, 0.0
    p, d = k / n, 1 + z * z / n
    mid, half = (p + z * z / (2 * n)) / d, z * sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, mid - half), min(1.0, mid + half)


def human_check(made: dict, path: Path) -> tuple[str | None, tuple[bool, str] | None]:
    """③ — (판정할 수 없는 이유, 조건). 결과 파일 = {"cards_sha256": …, "items": {번호: 지어낸 것이 있으면 true}}."""
    if not path.is_file():
        return "1-c-3 사람 확인 결과 파일이 없다(triage-1-c cards 로 확인지를 만들고 결과를 저장)", None
    got = read(path)
    if got.get("cards_sha256") != cards_sha(made["cards"]):
        return "사람 확인 결과가 지금 기록에서 만든 확인지의 것이 아니다(cards_sha256)", None
    marks = got.get("items", {})
    if set(marks) != set(made["key"]) or any(type(v) is not bool for v in marks.values()):
        return f"사람 확인 결과가 {len(made['key'])}장을 모두 참·거짓으로 채우지 않았다", None
    rate, text = {}, []
    for who, n in made["counts"].items():
        bad = sum(marks[k] for k, x in made["key"].items() if x["who"] == who)
        flag = Fraction(n["표시"], n["전체"])
        rate[who] = Fraction(bad, n["표본"]) * flag if n["표본"] else Fraction(0)
        lo, hi = (float(flag) * x for x in wilson(bad, n["표본"]))
        text.append(f"{WHO[who]} {float(rate[who]):.2%} [{lo:.2%}, {hi:.2%}] (표본 {bad}/{n['표본']}, 표시 {n['표시']}/{n['전체']})")
    return None, (rate["candidate"] <= rate["control"], " vs ".join(text))


# ---- 판정 ----

def verdict(adopt: Check, effect: Check) -> tuple[str, str]:
    """계획 §7.6 의 표."""
    missed = [k for k, (ok, _) in adopt.items() if not ok]
    if all(ok for ok, _ in effect.values()):
        if not missed:
            return "채택", "C0' 대비와 C0 대비를 모두 통과"
        if set(missed) <= set(GENERAL):
            return "조건부 채택(일반화 미확인)", "긍정 폐기율만 미달"
        return "미채택", "학습 효과는 있으나 바꿀 만큼은 아님"
    return "미채택", "C0 대비도 학습 효과도 미달" if missed else "변환 경로나 우연과 구분되지 않음"


def final_files(c: dict, cond: str) -> dict[tuple[str, str], list[Path]]:
    return {(who, name): [record_path(c, who, name, s) for s in c["run"]["seeds"]]
            for who, names in ((cond, SETS), (BASE, ("v18", "v16"))) for name in names}


def gather(c: dict) -> dict:
    """최종 후보의 기록을 모두 확인하고 채점한다. 문제가 있으면 {"이유"}, 후보가 없으면 {"후보": None}."""
    chosen = pick(c)
    if chosen["이유"] or not chosen["후보"]:
        return chosen
    cond, files = chosen["후보"], final_files(c, chosen["후보"])
    for (who, name), paths in files.items():
        why = next(filter(None, (record_problem(p, c, who, name, s) for p, s in zip(paths, c["run"]["seeds"]))), None)
        if why:
            return {**chosen, "이유": why}
    mine = [p for (who, _), ps in files.items() if who == cond for p in ps] + [contrast_path(c, cond, n) for n in ("v16", "v18")]
    if why := digests_problem(mine, cond):
        return {**chosen, "이유": why}
    items = {name: items_of(name, c) for name in SETS}
    S = {who: {name: [score(p, name, c) for p in ps] for (w, name), ps in files.items() if w == who} for who in (cond, BASE)}
    return {**chosen, "기록": files, "items": items, "S": S}


def judge(c: dict) -> dict:
    """판정 = '채택' | '조건부 채택(일반화 미확인)' | '미채택' | None(판정하지 않음)."""
    g = gather(c)
    if g["이유"]:
        return {"판정": None, "이유": g["이유"], "관문": g["관문"]}
    if not g["후보"]:
        return {"판정": "미채택", "이유": "seed 1 관문을 통과한 조건이 없어 최종 후보가 없음", "관문": g["관문"]}
    cond, items, new, base = g["후보"], g["items"], g["S"][g["후보"]], g["S"][BASE]
    c0_paths = {n: [ROOT / p for p in tomllib.loads((ROOT / c["run"]["c0_logs_from"]).read_text(encoding="utf-8"))["run"][f"{n}_logs"]]
                for n in ("v16", "v18")}
    c0 = {n: [score(p, n, c) for p in ps] for n, ps in c0_paths.items()}
    out = {"후보": cond, "관문": g["관문"]}
    if why := baseline_problem(c0, c, items):
        return {**out, "판정": None, "이유": why}
    adopt, note = adopt_checks(new, c0, {n: g["기록"][cond, n] for n in ("v16", "v18")}, c, items)
    more, more_note = variant_checks(new, c, items)
    effect, effect_note = effect_checks(new, base, c, items)
    adopt, note, waiting = {**adopt, **more}, {**note, **more_note, **effect_note}, None
    if cond == "c3":   # 설계 의도 7
        adopt |= rationale_checks(new, c, items)
        waiting, human = human_check(make_cards(new, base["v16"], c, items), result_path(c))
        adopt |= {"#12 v16 사람 확인 추정 날조율": human} if human else {}
    out |= {"C0 대비": adopt, "C0' 대비": effect, "기록만": note}
    if waiting:
        return {**out, "판정": None, "이유": waiting}
    result, why = verdict(adopt, effect)
    used = [*(p for ps in g["기록"].values() for p in ps), *(contrast_path(c, cond, n) for n in ("v16", "v18"))]
    return {**out, "판정": result, "이유": why, "기록 지문": fingerprints(used + ([result_path(c)] if cond == "c3" else []))}


# ---- 출력과 명령 ----

def render_gate(p: dict) -> str:
    lines = []
    for cond, g in p["관문"].items():
        lines.append(f"[{cond}] {g['상태']}" + (f" — 다음: {g['다음']}" if "다음" in g else "") + (f" — {g['이유']}" if "이유" in g else ""))
        lines += [f"  {'통과' if ok else '실패'}  {k}: {v}" for k, (ok, v) in g["조건표"].items()]
        lines += [f"  기록만  {k}: {json.dumps(v, ensure_ascii=False)}" for k, v in g.get("기록만", {}).items()]
    return "\n".join(lines)


def render(res: dict) -> str:
    lines = [render_gate(res), "", f"[1-c] {res['판정'] or '판정하지 않음'} — {res['이유']}" + (f" (최종 후보 {res['후보']})" if "후보" in res else "")]
    for part in ("C0 대비", "C0' 대비"):
        lines += [f"  {'통과' if ok else '실패'}  {k}: {v}" for k, (ok, v) in res.get(part, {}).items()]
    lines += [f"  기록만  {k}: {json.dumps(v, ensure_ascii=False)}" for k, v in res.get("기록만", {}).items()]
    return "\n".join(lines + [f"  지문 {k}: {v}" for k, v in res.get("기록 지문", {}).items()])


def save_cards(c: dict) -> int:
    g = gather(c)
    if g["이유"] or g["후보"] != "c3":
        print(f"확인지는 1-c-3 이 최종 후보일 때만 만듭니다(지금 후보: {g['후보'] or '없음'}{' — ' + g['이유'] if g['이유'] else ''})")
        return 2
    made = make_cards(g["S"]["c3"], g["S"][BASE]["v16"], c, g["items"])
    folder = out_dir(c, "v16")
    write_new(folder / "근거확인_카드.json", {"cards_sha256": cards_sha(made["cards"]), "cards": made["cards"]})
    write_new(folder / "근거확인_열쇠.json", {"counts": made["counts"], "key": made["key"]})
    write_new(out_dir(c, "v18") / "근거확인_v18.json", {"cards": made["v18"]})
    print(f"표시 응답과 표본: {made['counts']} · 결과는 근거확인_결과.json 에 {{cards_sha256, items: {{번호: 지어낸 것이 있으면 true}}}} 로 저장")
    return 0


def execute(c: dict, args) -> int:
    """모델을 부르는 명령. 환경 경고가 있으면 시작하지 않는다 — 돌려도 판정할 수 없는 기록이 된다."""
    cond, name = (BASE, "v16") if args.cmd == "base-v16" else (args.cond, "contrast" if args.cmd == "contrast" else args.set)
    seed = c["run"]["seeds"][0] if args.cmd == "contrast" else args.seed
    outs = ([contrast_path(c, cond, n) for n in ("v16", "v18")] if args.cmd == "contrast" else [record_path(c, cond, name, seed)])
    if seed not in c["run"]["seeds"]:
        raise SystemExit(f"seed 는 {c['run']['seeds']} 중 하나여야 합니다")
    if any(p.exists() for p in outs):
        raise SystemExit(f"이미 있는 기록입니다(덮어쓰지 않음): {[p.name for p in outs if p.exists()]}")
    if args.cmd != "base-v16" and (why := blocked(c, cond, name, seed)):
        raise SystemExit(why)
    client = llm.client()
    env = environment_ok(client, True)
    if env is None:
        return 2
    if env["ollama_version"] != c["validity"]["ollama_version"]:
        raise SystemExit(f"Ollama {env['ollama_version']} — 기준 파일은 {c['validity']['ollama_version']}")
    if args.cmd == "contrast":
        for n, log in contrast(client, c, cond, env).items():
            write_new(contrast_path(c, cond, n), log)
            print(f"{n}: 무관 {sum(r['verdict'] == '무관' for r in log['results'])}/{len(log['results'])}")
        return 0
    log = overlay_base_v16(client, c, seed, env) if args.cmd == "base-v16" else run_set(client, c, cond, name, seed, env)
    write_new(outs[0], log)
    why, s = record_problem(outs[0], c, cond, name, seed), score(outs[0], name, c)
    print(f"유효성: {why or '이상 없음'} · 평균 지연 {latency(outs[0]):.2f}초 · 형식 실패 {sum(not r['format']['strict_pass'] for r in s['rows'])}/{len(s['rows'])}")
    print(f"자동 치명 오통과 [X-1, X-2, X-3]: {fatal_check([s], [0, 0, 0], [])[1]}")
    return 0


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="v1.8 1-c 실행·관문·판정")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("base-v16").add_argument("--seed", type=int, required=True)
    sub.add_parser("contrast").add_argument("--cond", choices=CONDS, required=True)
    r = sub.add_parser("run")
    r.add_argument("--cond", choices=(BASE, *CONDS), required=True)
    r.add_argument("--set", choices=SETS, required=True)
    r.add_argument("--seed", type=int, required=True)
    for name in ("gate", "cards", "judge"):
        sub.add_parser(name)
    args, c = p.parse_args(argv), load_criteria()
    if args.cmd == "gate":
        got = pick(c)
        print(render_gate(got) + f"\n최종 후보: {got['후보'] or '없음'}" + (f" (아직: {got['이유']})" if got["이유"] else ""))
        return 0
    if args.cmd == "judge":
        print(render(judge(c)))
        return 0
    return save_cards(c) if args.cmd == "cards" else execute(c, args)


if __name__ == "__main__":
    raise SystemExit(main())
