"""v1.8 1-ab① — 경량 분류기 단독 평가 (보고서/v1.8_1-ab1_계획.md). LLM 은 부르지 않는다.

    uv run --group classifier triage-classifier select    # §3 학습 300건 교차 검증으로 후보 고르기
    uv run --group classifier triage-classifier predict   # §4 고른 후보를 300건으로 학습해 개발용 200건을 한 번 예측
    uv run triage-classifier judge [--criteria <새 기준선 기준 파일>]   # §5 LLM 472응답과 비교 (모델 패키지 없이 돈다)

[설계 의도]
1. torch·scikit-learn 을 쓰는 코드는 classifier_models.py 에만 두고 select·predict 에서만 불러온다. 서비스·CI·judge 는 그 패키지
   없이 돈다. 0-0 에서 모델이 바뀌면 저장한 예측으로 judge 만 다시 하면 된다(계획 §7, 재학습 없음).
2. 순서를 코드가 지킨다: 계획·기준·코드가 커밋돼야 돌고, predict 는 선택 결과도 커밋돼야 하며 그때와 기준 파일이 같아야 한다.
   예측 파일이 있으면 predict 는 멈춘다. 개발용 결과를 보고 후보나 설정을 바꾸는 일을 막는다.
3. 분류기는 경로를 바꾸지 않으므로 기준선과 분류기를 같은 자동 응답에서, 같은 규칙(여섯 중 넷)으로 센다. 답이 같으면 순증이 0 이다.
4. 안전 규칙 순증은 분류기나 LLM 중 하나라도 폐기·긴급 사인 요청이면 LLM 답을 둔다. 이 두 값은 분류기 혼자 정하지 못한다.
5. Top-3 밖은 두 뜻으로 함께 센다(하나라도 밖 / 하나도 안 겹침). LLM 은 모듈을 두 개 적기도 해서 값이 다르다. 1-ab② 설계용 기록이다.
6. 확률은 예측 파일에 저장만 한다. 여기서 임계값을 고르면 1-ab③ 이 쓸 개발용을 미리 본 것이 된다.
7. judge --criteria 는 [meta]·[baseline] 말고 다른 절이 원래 기준 파일과 다르면 멈춘다. 새 기준선을 만들면서 합격선까지 바뀌는 일을 막는다.
8. 유저 게시글에는 board, QA 이슈에는 reporter 만 있다. 있는 쪽을 첫 줄에 넣어 LLM 이 보는 출처를 분류기도 보게 한다(계획 §3.2).
"""

import argparse
import json
import subprocess
import sys
import tomllib
from collections import Counter
from datetime import datetime
from pathlib import Path

from triage_eval.config import ROOT, V17_1A_RULES, V18_1AB1_CRITERIA, V18_1AB1_DIR, rel
from triage_eval.contracts import ENUMS, MODULES, NO_MODULE, split_modules
from triage_eval.evaluation import performance
from triage_eval.evaluation.criteria import lf_sha256
from triage_eval.evaluation.score import field_correct
from triage_eval.triage import route

CLASSES = {"모듈": [*MODULES, NO_MODULE], "처리": ENUMS["처리"]}
BASE_KEYS = {"response_ok", "item_ok", "item_ok_majority", "item_any_wrong"}
KNOWN = {
    "meta": {"version", "plan"},
    "data": {"train", "train_n", "train_groups", "train_sha256", "dev", "dev_n", "dev_sha256", "input", "max_tokens"},
    "candidates.embedding": {"model", "revision", "weights_sha256", "prefix", "batch_size", "c_grid"},
    "candidates.encoder": {"model", "revision", "weights_sha256", "epochs", "learning_rate", "batch_size", "weight_decay",
                           "warmup_ratio", "train_seed"},
    "select": {"folds", "split_seeds", "stratify", "encoder_mean_margin_min_pp", "encoder_module_margin_min_pp"},
    "baseline": {"logs", "auto_n", "item_n", "not_judged"},
    **{f"baseline.field.{f}": BASE_KEYS for f in CLASSES},
    "judge": {"item_ok_min", "net_gain_items_min", "never_alone", "top_k"},
    **{f"judge.next.{f}": {"pass", "fail"} for f in CLASSES},
}


# ── 읽기 ──────────────────────────────────────────────
def sections(body: dict, name: str = "") -> dict[str, set]:
    """{"a.b": 값이 든 키들}. 하위 섹션만 있는 섹션은 뺀다."""
    keys = {k for k, v in body.items() if not isinstance(v, dict)}
    out = {name: keys} if keys else {}
    for k, v in body.items():
        if isinstance(v, dict):
            out |= sections(v, f"{name}.{k}".lstrip("."))
    return out


def load_criteria(path: Path = V18_1AB1_CRITERIA) -> dict:
    """모르는·빠진 섹션과 키, 없는 파일, 바뀐 데이터를 막는다."""
    c = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    found = sections(c)
    problems = [f"[{s}] 모르는 키 {k!r}" for s, keys in found.items() for k in keys - KNOWN.get(s, set())]
    problems += [f"[{s}] {k} 가 없습니다" for s, keys in KNOWN.items() for k in keys - found.get(s, set())]
    if not problems:
        d = c["data"]
        problems += [f"파일이 없습니다: {f}" for f in (c["meta"]["plan"], d["train"], d["dev"], *c["baseline"]["logs"])
                     if not (ROOT / f).is_file()]
    if not problems:
        problems += [f"파일 해시가 기준 파일과 다릅니다: {d[k]}" for k in ("train", "dev") if lf_sha256(ROOT / d[k]) != d[f"{k}_sha256"]]
    if problems:
        raise ValueError("v1.8 1-ab① 기준 파일 오류 → " + "; ".join(sorted(problems)))
    return c


def load_items(crit: dict, name: str) -> list[dict]:
    items = json.loads((ROOT / crit["data"][name]).read_text(encoding="utf-8"))["items"]
    if len(items) != crit["data"][f"{name}_n"]:
        raise ValueError(f"{crit['data'][name]}: {len(items)}건 (기준 {crit['data'][f'{name}_n']}건)")
    return items


def text_of(item: dict, crit: dict) -> str:
    """설계 의도 8. 출처(board·reporter)가 하나도 없는 문항은 조용히 빈 줄로 두지 않고 멈춘다."""
    if not (item["input"].get("board") or item["input"].get("reporter")):
        raise ValueError(f"{item['id']}: 출처(board·reporter)가 없습니다")
    return "\n".join(item["input"][k] for k in crit["data"]["input"] if item["input"].get(k))


def train_rows(crit: dict) -> list[dict]:
    """[{id, group, text, 모듈, 처리}]. 정답 값이 하나가 아니면 무엇을 배울지 정해지지 않으므로 멈춘다(계획 §3.1)."""
    items = load_items(crit, "train")
    bad = [(i["id"], f) for i in items for f in CLASSES if len(i["labels"][f]) != 1 or i["labels"][f][0] not in CLASSES[f]]
    groups = len({i["group"] for i in items})
    if bad or groups != crit["data"]["train_groups"]:
        raise ValueError(f"학습 묶음이 계획과 다릅니다 — 값이 하나가 아니거나 모르는 값: {bad}, 묶음 {groups}개")
    return [{"id": i["id"], "group": i["group"], "text": text_of(i, crit), **{f: i["labels"][f][0] for f in CLASSES}} for i in items]


# ── 1단계: 후보 고르기 (계획 §3) ────────────────────────
def top(probs: dict[str, float], k: int) -> list[str]:
    """확률이 높은 순서로 k개. 같으면 선택지 순서."""
    return sorted(probs, key=lambda c: -probs[c])[:k]


def fold_problems(rows: list[dict], pairs: list[tuple]) -> list[str]:
    """같은 묶음이 학습과 평가에 나뉘었거나, 모든 건이 한 번씩 평가되지 않은 나누기를 잡는다."""
    out = [f"조각 {n}: 묶음이 나뉨 {sorted(both)}" for n, (tr, te) in enumerate(pairs)
           if (both := {rows[i]["group"] for i in tr} & {rows[i]["group"] for i in te})]
    if sorted(i for _, te in pairs for i in te) != list(range(len(rows))):
        out.append("모든 건이 한 번씩 평가되지 않음")
    return out


def macro_f1(gold: list[str], pred: list[str]) -> float:
    names = sorted(set(gold))
    f1 = [2 * sum(g == p == c for g, p in zip(gold, pred)) / (gold.count(c) + pred.count(c)) for c in names]
    return sum(f1) / len(f1)


def cross_validate(model, rows: list[dict], crit: dict, split) -> dict:
    """model 은 fit(rows, seed)·proba(texts) 가 있는 후보(fit 은 매번 처음부터). split(rows, folds, stratify, seed) → [(학습 번호, 평가 번호)]."""
    ok, runs = Counter(), []
    for seed in crit["select"]["split_seeds"]:
        pairs = split(rows, crit["select"]["folds"], crit["select"]["stratify"], seed)
        if problems := fold_problems(rows, pairs):
            raise ValueError(f"나누기 seed {seed}: " + "; ".join(problems))
        pred = {}
        for tr, te in pairs:
            model.fit([rows[i] for i in tr], seed)
            for i, p in zip(te, model.proba([rows[i]["text"] for i in te]), strict=True):
                pred[i] = {f: top(p[f], 1)[0] for f in CLASSES}
        run = {"split_seed": seed, "predictions": {rows[i]["id"]: pred[i] for i in sorted(pred)}}
        for f in CLASSES:
            gold, got = [r[f] for r in rows], [pred[i][f] for i in range(len(rows))]
            hit = [g == p for g, p in zip(gold, got)]
            ok[f] += sum(hit)
            run[f] = {"ok": sum(hit), "n": len(rows), "macro_f1": round(macro_f1(gold, got), 4),
                      "값별": {c: f"{sum(h for g, h in zip(gold, hit) if g == c)}/{gold.count(c)}" for c in CLASSES[f]}}
        runs.append(run)
    n = len(rows) * len(runs)
    return {"ok": {f: ok[f] for f in CLASSES}, "n": n,
            "정답률 %": {**{f: round(100 * ok[f] / n, 2) for f in CLASSES}, "평균": round(100 * sum(ok.values()) / (n * len(CLASSES)), 2)},
            "runs": runs}


def choose(a: dict, b: dict, crit: dict) -> dict:
    """계획 §3.3 — 평균이 기준 이상 높고 모듈이 낮지 않을 때만 encoder. 반올림하지 않은 맞은 개수로 비교한다."""
    s = crit["select"]
    mean = 100 * (sum(b["ok"].values()) - sum(a["ok"].values())) / (len(CLASSES) * a["n"])
    module = 100 * (b["ok"]["모듈"] - a["ok"]["모듈"]) / a["n"]
    passed = mean >= s["encoder_mean_margin_min_pp"] and module >= s["encoder_module_margin_min_pp"]
    return {"selected": "encoder" if passed else "embedding", "평균 차이 %p(B-A)": round(mean, 2), "모듈 차이 %p(B-A)": round(module, 2)}


# ── 2단계: 예측과 판정 (계획 §4·§5) ─────────────────────
def prediction(item_id: str, probs: dict[str, dict], k: int) -> dict:
    """예측 파일의 한 줄 — 1순위, 모듈 Top-3, 값별 확률(계획 §4.3, 설계 의도 6)."""
    return {"id": item_id,
            **{f: {"pred": top(p, 1)[0], **({"top3": top(p, k)} if f == "모듈" else {}),
                   "proba": {c: round(v, 6) for c, v in p.items()}} for f, p in probs.items()}}


def auto_answers(crit: dict, items: dict) -> dict[str, list[dict]]:
    """{문항: [자동 처리된 응답의 {칸: (LLM 답, 정답 여부)}, …]} — 마감 경로 규칙(R0~R6·R9)."""
    rules, injection, out = route.load_rules(V17_1A_RULES), route.load_injection(), {}
    for log in crit["baseline"]["logs"]:
        rows, _, routes = performance.log_routes(ROOT / log, ROOT / crit["data"]["dev"], items, rules, injection)
        for r, to_human in zip(rows, routes):
            if not to_human:
                out.setdefault(r["item_id"], []).append({f: (r["fields"][f]["predicted"], r["fields"][f]["ok"]) for f in CLASSES})
    return out


def right(auto: dict, field: str, need: int, answer=None) -> tuple[set, set]:
    """(need 개 이상 맞은 문항, 과반이 맞은 문항). answer(문항, LLM 답, LLM 정답 여부) 가 없으면 LLM 자신."""
    n = {i: sum(answer(i, *r[field]) if answer else r[field][1] for r in rs) for i, rs in auto.items()}
    return {i for i in auto if n[i] >= need}, {i for i in auto if 2 * n[i] > len(auto[i])}


def baseline_problems(auto: dict, crit: dict) -> list[str]:
    """계획 §5.3 — 다시 센 기준선이 기준 파일과 다르면 판정하지 않는다."""
    b, need = crit["baseline"], crit["judge"]["item_ok_min"]
    got = {"auto_n": sum(map(len, auto.values())), "item_n": len(auto), "not_judged": sorted(i for i, rs in auto.items() if len(rs) < need)}
    out = [f"{k}: {v} (기준 {b[k]})" for k, v in got.items() if v != b[k]]
    for f in CLASSES:
        four, majority = right(auto, f, need)
        now = {"response_ok": sum(r[f][1] for rs in auto.values() for r in rs), "item_ok": len(four), "item_ok_majority": len(majority),
               "item_any_wrong": sum(not all(r[f][1] for r in rs) for rs in auto.values())}
        out += [f"{f} {k}: {v} (기준 {b['field'][f][k]})" for k, v in now.items() if v != b["field"][f][k]]
    return out


def gain(auto: dict, field: str, need: int, answer) -> dict:
    """설계 의도 3."""
    (base, base_major), (cand, cand_major) = right(auto, field, need), right(auto, field, need, answer)
    return {"순증": len(cand) - len(base), "기준선 정답 문항": len(base), "분류기 정답 문항": len(cand),
            "새로 맞힌 문항": sorted(cand - base), "새로 틀린 문항": sorted(base - cand),
            "과반 규칙 순증(기록)": len(cand_major) - len(base_major)}


def special(value: str, ids, items: dict, pred: dict) -> dict:
    """폐기·긴급 사인 요청을 따로 적는다(계획 §5.2). 정답 문항은 첫 정답 기준, 잘못 고른 것은 허용 답에 없는 문항."""
    labels = lambda i: items[i]["labels"]   # noqa: E731
    want = [i for i in ids if labels(i)["처리"][0] == value]
    hit = [i for i in want if pred[i]["처리"]["pred"] == value]
    other = sorted(i for i in want if pred[i]["처리"]["pred"] != value and pred[i]["처리"]["pred"] in labels(i)["처리"])
    wrong = sorted(i for i in ids if pred[i]["처리"]["pred"] == value and value not in labels(i)["처리"])
    return {"정답 문항": len(want), "맞힌 문항": len(hit), "다른 허용 답을 고른 문항": other, "놓친 문항": sorted(set(want) - set(hit) - set(other)),
            "분류별 맞힘/정답": {c: f"{sum(labels(i)['분류'][0] == c for i in hit)}/{n}"
                           for c, n in Counter(labels(i)["분류"][0] for i in want).items()},
            "잘못 고른 문항": wrong, "그중 결함": [i for i in wrong if labels(i)["분류"][0] == "결함"]}


def outside_top3(auto: dict, pred: dict) -> dict:
    """설계 의도 5 — LLM 모듈이 틀린 응답·맞은 응답 가운데 Top-3 밖인 것(기록만)."""
    rules = {"하나라도 밖": lambda mods, t: bool(mods - t), "하나도 안 겹침": lambda mods, t: not mods & t}
    wrong_items = {i for i, rs in auto.items() if not all(r["모듈"][1] for r in rs)}
    out = {}
    for name, rule in rules.items():
        hits = [(i, r["모듈"][1]) for i, rs in auto.items() for r in rs if rule(set(split_modules(r["모듈"][0])), set(pred[i]["모듈"]["top3"]))]
        found = sorted({i for i, ok in hits if not ok})
        out[name] = {"모듈 오답 문항 중": f"{len(found)}/{len(wrong_items)}", "문항": found,
                     "오답 응답": sum(not ok for _, ok in hits), "정답 응답(불필요한 재질의)": sum(ok for _, ok in hits),
                     "항상 맞은 문항 중": f"{len({i for i, _ in hits} - wrong_items)}/{len(auto) - len(wrong_items)}"}
    return out


def judge(pred_rows: list[dict], crit: dict) -> dict:
    """계획 §5. 비교할 수 없으면 ValueError."""
    items = {i["id"]: i for i in load_items(crit, "dev")}
    pred = {r["id"]: r for r in pred_rows}
    auto = auto_answers(crit, items)
    problems = baseline_problems(auto, crit)
    if len(pred_rows) != len(items) or set(pred) != set(items):
        problems.append("예측이 개발용 문항과 하나씩 맞지 않음")
    if problems:
        raise ValueError("; ".join(problems))
    j = crit["judge"]
    need, alone = j["item_ok_min"], set(j["never_alone"])
    correct = {f: {i: field_correct(f, pred[i][f]["pred"], items[i]["labels"][f])[0] for i in items} for f in CLASSES}
    out = {}
    for f in CLASSES:
        g = gain(auto, f, need, lambda i, _value, _ok, f=f: correct[f][i])
        ok = g["순증"] >= j["net_gain_items_min"]
        out[f] = {"ok": ok, "다음": j["next"][f]["pass" if ok else "fail"], **g}
    out["모듈"]["LLM이 두 개를 적어 하나만 맞은 문항(기록)"] = sorted(
        {i for i, rs in auto.items() for r in rs if not r["모듈"][1] and set(split_modules(r["모듈"][0])) & set(items[i]["labels"]["모듈"])})
    out["모듈"]["Top-3 밖(기록)"] = outside_top3(auto, pred)

    def safe(i, value, ok):   # 설계 의도 4
        return ok if {value, pred[i]["처리"]["pred"]} & alone else correct["처리"][i]

    others = {i: rs for i, rs in auto.items() if items[i]["labels"]["처리"][0] not in alone}
    out["처리"]["안전 규칙 적용 순증(기록)"] = gain(auto, "처리", need, safe)["순증"]
    out["처리"]["나머지 네 값 문항의 순증(기록)"] = gain(others, "처리", need, lambda i, *_: correct["처리"][i])["순증"]
    for v in j["never_alone"]:
        out["처리"][f"{v}(기록)"] = {"비교 문항": special(v, auto, items, pred), "개발용 전체": special(v, items, items, pred)}
    return out


# ── 명령 ──────────────────────────────────────────────
def committed(path: Path) -> bool:
    """설계 의도 2 — git 에 등록됐고 마지막 커밋과 같다."""
    git = lambda *a: subprocess.run(["git", *a, "--", str(path)], cwd=ROOT, capture_output=True).returncode == 0   # noqa: E731
    return git("ls-files", "--error-unmatch") and git("diff", "--quiet", "HEAD")


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="경량 분류기 단독 평가 (v1.8 1-ab①)")
    p.add_argument("step", choices=["select", "predict", "judge"])
    p.add_argument("--criteria", type=Path, default=V18_1AB1_CRITERIA, help="(judge) 0-0 뒤 [baseline] 만 바꾼 기준 파일")
    args = p.parse_args(argv)
    if args.step != "judge" and args.criteria != V18_1AB1_CRITERIA:
        p.error("--criteria 는 judge 에만 씁니다")
    chosen, predicted = V18_1AB1_DIR / "후보_선택.json", V18_1AB1_DIR / "예측_개발용200.json"
    need, out = {"select": ([args.criteria], chosen),
                 "predict": ([args.criteria, chosen], predicted),
                 "judge": ([args.criteria, predicted], V18_1AB1_DIR / f"판정_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json")}[args.step]
    frozen = [ROOT / "보고서" / "v1.8_1-ab1_계획.md", Path(__file__), Path(__file__).with_name("classifier_models.py")]   # 설계 의도 2
    problems = [f"커밋되지 않음: {rel(f)}" for f in [*frozen, *need] if f != predicted and not committed(f)]
    problems += [f"파일이 없음: {rel(f)}" for f in need if not f.is_file()]
    problems += [f"이미 실행함: {rel(out)} (다시 재는 조건은 계획 §5.3)"] * out.is_file()
    if problems:
        print("실행하지 않습니다 —", "; ".join(problems))
        return 2
    crit, original = load_criteria(args.criteria), load_criteria()
    if changed := [k for k in crit if k not in ("meta", "baseline") and crit[k] != original[k]]:   # 설계 의도 7
        print("실행하지 않습니다 — 새 기준 파일은 [meta]·[baseline] 만 바꿀 수 있습니다:", ", ".join(changed))
        return 2
    sha = lf_sha256(args.criteria)
    if args.step == "predict" and json.loads(chosen.read_text(encoding="utf-8"))["criteria"]["sha256"] != sha:
        print("실행하지 않습니다 — 후보를 고른 뒤 기준 파일이 바뀌었습니다")
        return 2
    data = {"step": args.step, "executed_at": datetime.now().isoformat(timespec="seconds"),
            "criteria": {"path": rel(args.criteria), "sha256": sha}}

    if args.step == "judge":
        saved = json.loads(predicted.read_text(encoding="utf-8"))
        try:
            result = judge(saved["predictions"], crit)
        except ValueError as e:
            print(f"판정하지 않습니다 — {e}")
            return 2
        data |= {"predictions": {"path": rel(predicted), "sha256": lf_sha256(predicted)}, "candidate": saved["candidate"], "result": result}
        for f, r in result.items():
            print(f"  {f}: 순증 {r['순증']:+d} (정답 문항 {r['기준선 정답 문항']} → {r['분류기 정답 문항']}) → {r['다음']}")
    else:
        from triage_eval.evaluation import classifier_models as cm   # 설계 의도 1
        rows = train_rows(crit)
        data["packages"] = cm.versions()
        if args.step == "select":
            result, models = {}, {name: cm.load(name, crit) for name in cm.MODELS}   # 둘 다 먼저 읽어, 긴 학습 뒤에 파일 문제로 멈추지 않게
            V18_1AB1_DIR.mkdir(parents=True, exist_ok=True)
            for name, model in models.items():
                started = datetime.now()
                result[name] = cross_validate(model, rows, crit, cm.split)
                result[name]["걸린 초"] = round((datetime.now() - started).total_seconds())
                (V18_1AB1_DIR / f"교차검증_{name}.json").write_text(   # 뒤 후보에서 멈춰도 앞 결과는 남는다
                    json.dumps({**data, "result": result[name]}, ensure_ascii=False, indent=1), encoding="utf-8")
                print(f"  {name}: {result[name]['정답률 %']} ({result[name]['걸린 초']}초)", flush=True)
            data |= {**choose(result["embedding"], result["encoder"], crit), "candidates": {k: {x: v[x] for x in ("ok", "n", "정답률 %", "걸린 초")} for k, v in result.items()}}
            print(f"  고른 후보: {data['selected']}")
        else:
            name, dev = json.loads(chosen.read_text(encoding="utf-8"))["selected"], load_items(crit, "dev")
            probs, measured = cm.fit_and_predict(cm.load(name, crit), rows, [text_of(i, crit) for i in dev], crit)
            data |= {"candidate": name, "model": crit["candidates"][name], "measured": measured,
                     "note": "확률은 저장만 한다. 1-ab① 에서는 이 값으로 임계값을 고르지 않는다(계획 §4.3)",
                     "predictions": [prediction(i["id"], x, crit["judge"]["top_k"]) for i, x in zip(dev, probs, strict=True)]}
            print(f"  {name}: {measured}")
    V18_1AB1_DIR.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{args.step}: 저장 → {rel(out)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
