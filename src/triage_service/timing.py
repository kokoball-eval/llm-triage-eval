"""절약 시간 실측 — 배정, 측정용 DB, 측정 화면, 집계 (보고서/v2.2.0_계획.md §5, 기준 파일 [timing]).

    uv run triage-timing prepare --draft candidate          # 한 번만. 출시할 구성(candidate 또는 current)을 적는다
    uv run triage-timing serve                              # 브라우저에서 /measure 를 열고 한 글씩 잰다
    uv run triage-timing report --reassign-sec 41 38 ...    # 다 잰 뒤. 재배정 초시계 10건(초)

모델은 부르지 않는다. 서비스 조건의 초안은 저장된 v18 실행 기록에서 읽는다.

[설계 의도]
1. 아직 다시 보지 않은 글(미열람 14건)의 번호를 코드에 적지 않는다. 적으면 그 글을 다시 보게 되고, 공개 저장소에도 남는다. 대신 계획을
   확정한 커밋(PLAN_COMMIT)의 문서에 번호가 나온 글과 라벨을 다시 고른 글을 뺀다. 지금 파일이 아니라 그 커밋을 읽으므로 나중에 보고서가
   늘어도 결과가 같다. 건수가 계획 §5.2 와 다르면 멈춘다. git 은 prepare 에서만 부르고, 배정 함수(allocate)는 번호 묶음을 인자로 받는다.
2. "직접" 건에는 모델의 답·경고·처리 기록을 넣지 않는다(계획 §5.1). 자동으로 채운 요약과, 제목에서 문자를 뺐다는 안내는 두 조건에 똑같이
   넣는다. 안내가 한쪽에만 나오면 모델 초안 말고도 다른 점이 생긴다.
3. 초안을 가져올 구성은 기본값 없이 꼭 적게 한다. 운용 점검이 끝나야 출시할 구성이 정해지므로, 기본값이 있으면 틀린 초안으로 잴 수 있다.
4. 측정 서버는 작업자를 켜지 않는다. 켜면 시작할 때 "직접" 건의 빈 칸을 형식 오류로 보고 경고를 채운다(worker 설계 의도 8·10). BTS 는 늘
   저장소의 예시 설정(가짜 BTS)을 쓴다. 개인 설정을 읽으면 시험 티켓이 진짜 BTS 로 갈 수 있다.
5. 한 글씩 차례로만 연다. 목록과 다른 글은 막아, 미리 보거나 두 번 재는 일이 없다. 글을 끝내면 다른 일로 끊겼는지 답해야 다음 글이 열린다.
   걸린 시간은 보이지 않는다. 시간을 보고 뺄 글을 고르게 되기 때문이다. 시간이 비었다는 것도 답한 뒤에만 알린다.
6. 배정표와 끊김 표시는 DB 가 아니라 같은 폴더의 파일(config.TIMING_PLAN)에 둔다. 서비스 DB 에는 정수 칸 하나만 더하기로 했다(계획 §5.5).
   파일에 DB 고유값을 적어 다른 DB 와 짝지어지면 멈춘다. 폴더는 기준 파일이 정한 git 제외 폴더뿐이고 명령에서 바꿀 수 없다. 리뷰 원문이
   들어 있어 다른 곳에 만들면 공개 저장소에 올라갈 수 있다.
7. 계획에 적혀 있지 않은 것은 측정 전에 이렇게 정했다(2026-12-28 승인). 시간이 비어 버린 글은 집계에서 빼고 끊김과 따로 센다. 폐기는
   티켓을 받을 팀이 없으므로 허용 팀에 넣지 않는다. 그래서 폐기만 정답인 글을 등록하면 어떤 처리로 등록했든 재배정 1건이다. 화면의
   [배정 팀]·[QA 재현 필요]는 보지 않고 확정한 8칸으로 정해지는 팀만 본다.
8. 하나라도 남았으면 집계하지 않는다(중간 결과를 보지 않게, 계획 §5.3). 출력은 건수·평균·구간뿐이고 원문·제목·문항 번호는 적지 않는다.
9. 측정 화면(/measure)은 이 측정에만 쓰는 두 문장짜리라 서비스 화면(web/)에 넣지 않고 여기에 둔다.
"""

import argparse
import json
import os
import random
import subprocess
import sys
from collections import Counter, defaultdict
from itertools import product
from pathlib import Path
from statistics import mean, median, quantiles

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from triage_eval.config import ROOT, V18_DEV_LABELS, V18_DEV_MERGED, rel
from triage_eval.contracts import NO_MODULE, parse_response
from triage_eval.evaluation.gate import dataset_sha256
from triage_eval.evaluation.score import JUDGED, field_correct
from triage_eval.evaluation.swap import load_criteria, read, stale
from triage_service import assign, config, flow, review
from triage_service.bts import make_tracker, settings
from triage_service.cli import in_use
from triage_service.contracts import Report
from triage_service.store import Store
from triage_service.web.app import create_app
from triage_service.worker import Worker

HAND, SERVICE = ARMS = ("직접", "서비스")
PRACTICE, UNSEEN = "연습", "미열람"   # 배정표의 층 이름
PLAN_COMMIT = "272000d"   # 계획과 기준 파일을 확정한 커밋 (설계 의도 1)
PLAN_COUNTS = {"문서에 나온 글": 59, "라벨을 다시 고른 글": 38, "둘 다 아닌 글": 14, "본문 길이 중앙값": 83}   # 계획 §5.2
# 지금 구성의 seed 1 기록과 지문(보고서/v2.2.0_B_결과.md). 후보의 기록은 기준 파일에 있다
CURRENT_LOG = ("데이터/실행기록/v18_dev.local/2.2.0/run_dev_20261227_134155.json", "4997cf1d99b5958f13bee069ccbc93f45e600a7b577427638cdc05e628ac57bd")


# ---- 배정 ----

def seen(dev: dict) -> tuple[set[str], set[str]]:
    """설계 의도 1 — (계획을 확정할 때 문서에 번호가 나온 글, 라벨을 다시 고른 글)."""
    git = subprocess.run(["git", "grep", "-ohE", "C[0-9]{4}", PLAN_COMMIT, "--", "보고서", "문서"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    if git.returncode:
        raise ValueError(f"커밋 {PLAN_COMMIT} 의 문서를 읽지 못했습니다: {git.stderr.strip()}")
    old, new = ({r["id"]: r for r in read(p)["items"]} for p in (config.TIMING_OLD_LABELS, V18_DEV_LABELS))
    mentioned, again = set(git.stdout.split()) & set(dev), {k for k in dev if old[k] != new[k]}
    got = dict(zip(PLAN_COUNTS, (len(mentioned), len(again), len(set(dev) - mentioned - again), body_median(dev))))
    if got != PLAN_COUNTS:
        raise ValueError(f"계획 §5.2 의 건수와 다릅니다: {got}")
    return mentioned, again


def body_median(dev: dict) -> float:
    return median(len(i["input"]["body"]) for i in dev.values())


def allocate(dev: dict, practice: list[str], mentioned: set[str], again: set[str], t: dict) -> list[dict]:
    """계획 §5.2·§5.3 — 재는 순서대로 [{"item", "arm", "stratum"}]. 층 안에서 섞어 두 조건에 번갈아 나누고, 조건마다 다시 섞어 묶음으로 늘어놓는다."""
    rng, cut, strata = random.Random(t["random_seed"]), body_median(dev), defaultdict(list)
    for k in sorted(dev):
        kind = "폐기" if dev[k]["labels"]["처리"][0] == "폐기" else "그 밖"
        length = "긴 글" if len(dev[k]["input"]["body"]) > cut else "짧은 글"
        strata[f"{kind} · {length}" if k in mentioned | again else UNSEEN].append(k)
    line = [(k, s) for s in sorted(strata) for k in rng.sample(strata[s], len(strata[s]))]   # 이어 붙여 번갈아 나눈다 — 홀수인 층이 둘이어도 전체가 반반이 된다
    arms = {a: [{"item": k, "arm": a, "stratum": s} for k, s in line[n::2]] for n, a in enumerate(ARMS)}
    if any(len(rows) != t["per_arm"] for rows in arms.values()):
        raise ValueError(f"조건마다 {t['per_arm']}건이 아닙니다")
    for rows in arms.values():
        rng.shuffle(rows)
    main = []
    while any(arms.values()):
        for a in (HAND, SERVICE, SERVICE, HAND):
            main += arms[a][:t["block"]]
            arms[a] = arms[a][t["block"]:]
    first = rng.sample(sorted(practice), t["practice"])
    return [{"item": k, "arm": ARMS[n % 2], "stratum": PRACTICE} for n, k in enumerate(first)] + main


# ---- 측정용 DB ----

def items(c: dict) -> dict[str, dict]:
    """v18 개발 120건 {번호: 문항}. 기준 파일의 지문과 다르면 멈춘다 — 측정한 뒤에 라벨을 고친 것도 여기서 걸린다(계획 §5.3)."""
    data = read(V18_DEV_MERGED)
    if dataset_sha256(data) != c["data"]["judge_sha256"]:
        raise ValueError("v18 개발 120건이 기준 파일의 지문과 다릅니다")
    return {i["id"]: i for i in data["items"]}


def answers(c: dict, which: str) -> dict[str, dict]:
    """설계 의도 3 — 고른 구성의 seed 1 기록에서 1회차 답 {번호: 결과}."""
    d = c["data"]
    log = CURRENT_LOG if which == "current" else (d["candidate_v18_logs"][0], d["candidate_v18_sha256"][0])
    if bad := stale([log]):
        raise ValueError("; ".join(bad))
    return {r["item_id"]: r for r in read(log[0])["results"] if r["run_index"] == 1}


def report_of(item: dict) -> Report:
    inp = item["input"]
    ctx = inp.get("context", {})
    return Report(track=item["track"], title=inp["title"], body=inp["body"], board=inp.get("board", ""), posted_at=inp.get("posted_at", ""),
                  reporter=inp.get("reporter", ""), update_note=ctx.get("update_note", ""), known_issues=tuple(ctx.get("known_issues", [])))


def draft(worker: Worker, report: Report, answer: dict | None) -> dict:
    """검토 대기로 보낼 때 저장할 칸. answer 가 없으면 "직접" 조건이다 (설계 의도 2)."""
    if answer is None:
        new = review.draft(report, dict.fromkeys(JUDGED, ""), {}, worker.ticket, [])
        return {"model_fields": new["model_fields"], "routing": {k: v for k, v in new["routing"].items() if k != "warnings"}}
    model = parse_response(answer["response_text"])
    return review.draft(report, model, answer, worker.ticket, worker._hits(report, model, answer))


def build(folder: Path, rows: list[dict], found: dict, replies: dict, which: str) -> None:
    """측정용 DB 와 배정표를 만든다. 리포트 번호가 곧 재는 순서다."""
    db, plan = folder / config.TIMING_DB, folder / config.TIMING_PLAN
    if db.exists() or plan.exists():
        raise ValueError(f"이미 있습니다: {rel(folder)}. 한 번 만든 배정은 다시 만들지 않습니다(아직 재기 전이면 {db.name}·{plan.name} 을 지우고 다시 만드세요)")
    part = db.with_suffix(".part")   # 만들다 멈춘 DB 로 재지 않게, 다 만든 뒤에 이름을 바꾼다
    part.unlink(missing_ok=True)
    store = Store(part)
    worker = Worker(store)
    for row in rows:
        report = report_of(found[row["item"]])
        rid = store.add(report)
        store.move(rid, flow.TRIAGING)
        store.move(rid, flow.REVIEW, **draft(worker, report, replies[row["item"]] if row["arm"] == SERVICE else None))
    save(folder, {"instance": store.instance, "draft": which, "rows": rows, "marks": {}})
    part.rename(db)


def save(folder: Path, plan: dict) -> None:
    """배정표를 통째로 바꿔 쓴다. 쓰다가 멈춰도 앞의 파일이 남는다."""
    part = folder / f"{config.TIMING_PLAN}.part"
    part.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(part, folder / config.TIMING_PLAN)


def load(folder: Path) -> tuple[Store, dict]:
    db, plan = folder / config.TIMING_DB, folder / config.TIMING_PLAN
    if not (db.is_file() and plan.is_file()):
        raise ValueError(f"측정용 DB 나 배정표가 없습니다: {rel(folder)}. prepare 를 먼저 실행하세요")
    store, data = Store(db), json.loads(plan.read_text(encoding="utf-8"))
    if store.instance != data["instance"]:
        raise ValueError("배정표가 이 DB 의 것이 아닙니다 (설계 의도 6)")
    return store, data


# ---- 측정 화면 ----

def example() -> dict:
    """설계 의도 4 — 저장소의 예시 BTS 설정(가짜 BTS, 예시 팀)."""
    return settings.load(config.MAPPING_PATH, env={})


def measure_app(folder: Path, idle_sec: int) -> FastAPI:
    store, plan = load(folder)
    loaded, rows = example(), plan["rows"]
    app = create_app(store, tracker=make_tracker(loaded, store), assign_rules=loaded["assign"], sources=[], start_worker=False, review_idle_sec=idle_sec)

    def current() -> tuple[int, bool]:
        """(지금 글의 번호, 끊겼는지 물을 차례인가). 모두 끝났으면 (0, False)."""
        rid = next((n for n in range(1, len(rows) + 1) if str(n) not in plan["marks"]), 0)
        return rid, bool(rid) and store.get(rid)["state"] in (flow.REGISTERED, flow.DISCARDED)

    @app.middleware("http")
    async def one_at_a_time(request: Request, call_next):   # 설계 의도 5
        rid, asking = current()
        allowed = {"/measure"} | ({f"/reports/{rid}{to}" for to in ("", "/register", "/discard", "/back-to-review")} if rid and not asking else set())
        if request.url.path not in allowed:
            return RedirectResponse("/measure", status_code=303)
        response = await call_next(request)
        return RedirectResponse("/measure", status_code=303) if response.status_code == 303 and current()[1] else response

    @app.get("/measure", response_class=HTMLResponse)
    def measure():
        rid, asking = current()
        practice = sum(r["stratum"] == PRACTICE for r in rows)
        where = f"연습 {rid}/{practice}" if rid <= practice else f"{rid - practice}/{len(rows) - practice}"
        if asking:   # 서버가 받은 뒤이므로 브라우저에 남긴 시간을 지운다. 누르자마자 지우면 전송에 실패했을 때 시간을 잃는다
            body = (f"<p>방금 글({where})을 보는 동안 다른 일로 끊겼나요?</p><form method='post' action='/measure'><input type='hidden' name='rid' value='{rid}'>"
                    "<button name='cut' value='0'>끊기지 않음</button> <button name='cut' value='1'>끊겼음 (집계에서 뺌)</button></form>"
                    f"<script>for (const k of Object.keys(localStorage)) if (k.startsWith('clock-{store.instance}-')) localStorage.removeItem(k)</script>")
        else:
            before = rid - 1 if rid else len(rows)   # 방금 답한 글
            lost = before > 0 and store.get(before)["review_sec"] is None
            body = "<p><strong>앞 글의 시간이 기록되지 않았습니다. 여기서 멈추고 원인을 확인하세요.</strong> 그 글은 집계에서 빠집니다.</p>" if lost else ""
            body += (f"<p>다음 글: {where} · {rows[rid - 1]['arm']} 조건</p><p>측정 중 [배정 팀]·[QA 재현 필요]는 '규칙대로' 그대로 두세요.</p>"
                     f"<p><a href='/reports/{rid}'>열기</a> (열면 시간을 재기 시작합니다)</p>") if rid else "<p>모두 끝났습니다. 서버를 끄고(Ctrl+C) 집계하세요.</p>"
        return ("<!doctype html><html lang='ko'><meta charset='utf-8'><meta name='viewport' content='width=device-width'><title>절약 시간 실측</title>"
                f"<body style='font: 16px/1.7 sans-serif; margin: 40px'>{body}</body></html>")

    @app.post("/measure")
    async def mark(request: Request):
        nonlocal plan
        rid, asking = current()
        form = await request.form()
        if asking and form.get("rid") == str(rid) and form.get("cut") in ("0", "1"):   # 번호가 다르면 앞서 띄워 둔 화면에서 보낸 것이다
            new = {**plan, "marks": {**plan["marks"], str(rid): form["cut"] == "1"}}
            save(folder, new)
            plan = new
        return RedirectResponse("/measure", status_code=303)

    return app


# ---- 집계 (계획 §5.4) ----

def teams(labels: dict, rules: dict) -> set[str]:
    """정답표의 허용 값으로 정해질 수 있는 팀 전부. 폐기는 받을 팀이 없어 넣지 않는다 (설계 의도 7)."""
    combos = product([v for v in labels["처리"] if v != "폐기"], labels["모듈"] or [NO_MODULE], labels["분류"])
    return {team({"처리": action, "모듈": module, "분류": kind}, rules) for action, module, kind in combos}


def team(fields: dict, rules: dict) -> str:
    return assign.suggest(rules, fields, assign.cs_repro(fields))


def scored(rec: dict, row: dict, labels: dict, rules: dict) -> dict:
    """끝낸 글 하나. 폐기한 글은 확정한 칸이 남지 않으므로 "처리 = 폐기"로만 채점한다(계획 §5.5)."""
    gone = rec["state"] == flow.DISCARDED
    fields = {"처리": "폐기"} if gone else rec["final_fields"]
    return {"arm": row["arm"], "stratum": row["stratum"], "sec": rec["review_sec"], "폐기": gone,
            "맞음": {f: field_correct(f, fields[f], labels[f])[0] for f in JUDGED if f in fields},
            "재배정": not gone and team(fields, rules) not in teams(labels, rules), "잘못 버림": gone and "폐기" not in labels["처리"]}


def finished(store: Store, plan: dict, found: dict, rules: dict) -> tuple[list[dict], dict[str, Counter]]:
    """설계 의도 7·8 — (집계할 글, 뺀 까닭 → 조건별 건수). 연습은 넣지 않는다."""
    if left := len(plan["rows"]) - len(plan["marks"]):
        raise ValueError(f"아직 {left}건이 남아 집계하지 않습니다")
    kept, out = [], {"끊김": Counter(), "시간 없음": Counter()}
    for rid, row in enumerate(plan["rows"], 1):
        if row["stratum"] == PRACTICE:
            continue
        one = scored(store.get(rid), row, found[row["item"]]["labels"], rules)
        why = "끊김" if plan["marks"][str(rid)] else "시간 없음" if one["sec"] is None else None
        if why:
            out[why][row["arm"]] += 1
        else:
            kept.append(one)
    return kept, out


def saving(rows: list[dict], r_min: float) -> float:
    """100건당 절약(분). 재배정 비율의 분모는 폐기한 글까지 포함한 그 조건의 모든 글이다."""
    hand, service = ([x for x in rows if x["arm"] == a] for a in ARMS)
    avg = lambda xs, key: sum(x[key] for x in xs) / len(xs)   # noqa: E731
    return 100 * ((avg(hand, "sec") - avg(service, "sec")) / 60 + r_min * (avg(hand, "재배정") - avg(service, "재배정")))


def interval(rows: list[dict], r_min: float, t: dict) -> tuple[float, float]:
    """95% 구간 — (층 × 조건) 안에서 글을 다시 뽑는다. r 은 고정한 값으로 본다."""
    cells, rng = defaultdict(list), random.Random(t["random_seed"])
    for x in rows:
        cells[x["stratum"], x["arm"]].append(x)
    cut = quantiles((saving([x for c in cells.values() for x in rng.choices(c, k=len(c))], r_min) for _ in range(t["bootstrap"])), n=40)
    return cut[0], cut[-1]


def render(rows: list[dict], out: dict[str, Counter], reassign_sec: list[float], which: str, t: dict) -> str:
    """설계 의도 8 — 보고서에 그대로 옮길 수 있는 표. 문항마다의 값은 넣지 않는다."""
    r = median(reassign_sec) / 60
    lo, hi = interval(rows, r, t)
    verdict = ("구간이 0보다 큽니다 → README 에 절약 시간을 쓸 수 있습니다" if lo > 0 else
               "구간이 0보다 작습니다 → 서비스가 더 느립니다. README 에 절약 시간을 쓰지 않습니다" if hi < 0 else
               "구간이 0을 포함합니다 → 절약을 확인하지 못했습니다. README 에 절약 시간을 쓰지 않습니다")
    sec = lambda xs: f"{mean(x['sec'] for x in xs):.1f}초 ({len(xs)}건)" if xs else "없음"   # noqa: E731
    share = lambda hits, n: f"{hits}/{n} ({100 * hits / n:.1f}%)" if n else "없음"   # noqa: E731
    count = lambda key: lambda xs: share(sum(x[key] for x in xs), len(xs))   # noqa: E731
    right = lambda f: lambda xs: share(sum(x["맞음"].get(f, False) for x in xs), sum(f in x["맞음"] for x in xs))   # noqa: E731
    table = {"건당 평균 시간": sec, "폐기한 글의 시간": lambda xs: sec([x for x in xs if x["폐기"]]), "등록한 글의 시간": lambda xs: sec([x for x in xs if not x["폐기"]]),
             "재배정": count("재배정"), "잘못 버린 건": count("잘못 버림"), **{f"정답과 맞음: {f}": right(f) for f in JUDGED},
             "참고: 미열람 글의 시간(결론을 내지 않음)": lambda xs: sec([x for x in xs if x["stratum"] == UNSEEN])}
    by = [[x for x in rows if x["arm"] == a] for a in ARMS]
    return "\n".join([
        f"서비스 초안: {which} · 집계한 글: " + " · ".join(f"{a} {len(xs)}건" for a, xs in zip(ARMS, by)),
        "뺀 글: " + " / ".join(f"{why} " + " · ".join(f"{a} {n[a]}건" for a in ARMS) for why, n in out.items()) + " (연습은 세지 않음)", "",
        f"| | {HAND} | {SERVICE} |", "| :--- | ---: | ---: |", *(f"| {name} | {f(by[0])} | {f(by[1])} |" for name, f in table.items()),
        "", "폐기한 글은 [처리]만 채점하므로 나머지 다섯 칸의 분모는 등록한 글이다.", "",
        f"100건당 절약 시간: {saving(rows, r):+.1f}분, 95% 구간 {lo:+.1f} ~ {hi:+.1f}분 (r = {r:.2f}분, 재배정 {len(reassign_sec)}건의 중앙값)", verdict,
        "참고(판정에 쓰지 않음): " + " · ".join(f"r = {m}분이면 {saving(rows, m):+.1f}분" for m in t["reassign_reference_min"])])


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="2.2.0 절약 시간 실측 (모델을 부르지 않는다)")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("prepare", help="배정과 측정용 DB 만들기 (한 번만)").add_argument(
        "--draft", choices=("candidate", "current"), required=True, help="서비스 초안을 가져올 구성 — 출시할 구성을 적는다")
    sub.add_parser("serve", help="측정 화면 띄우기")
    sub.add_parser("report", help="집계 (모두 잰 뒤)").add_argument("--reassign-sec", type=float, nargs="+", required=True, help="티켓 담당 팀·담당자를 바꾸는 데 걸린 초(10건)")
    args = p.parse_args(argv)
    try:
        c = load_criteria()
        t, folder = c["timing"], ROOT / c["data"]["v18_out"]
        if args.command == "prepare":
            found = items(c)
            dev = {k: i for k, i in found.items() if i["subset"] == "dev_100"}
            rows = allocate(dev, [k for k, i in found.items() if i["subset"] == "iaa_20"], *seen(dev), t)
            build(folder, rows, found, answers(c, args.draft), args.draft)
            count = Counter((r["stratum"], r["arm"]) for r in rows)
            print(f"측정용 DB 를 만들었습니다: {rel(folder / config.TIMING_DB)} (서비스 초안: {args.draft})")
            print("\n".join(f"  {s}: " + " · ".join(f"{a} {count[s, a]}건" for a in ARMS) for s in sorted({s for s, _ in count})))
        elif args.command == "serve":
            app = measure_app(folder, t["idle_sec"])
            if in_use():
                raise ValueError(f"포트 {config.PORT} 을 이미 쓰고 있습니다. 켜 둔 서비스를 끄고 다시 실행하세요")
            print(f"측정 화면: http://{config.HOST}:{config.PORT}/measure  (종료: Ctrl+C. 다시 켜면 남은 글부터 이어집니다)")
            uvicorn.run(app, host=config.HOST, port=config.PORT, log_level="warning")
        else:
            if len(args.reassign_sec) != t["reassign_trials"] or not all(0 < s <= config.REVIEW_SEC_MAX for s in args.reassign_sec):
                raise ValueError(f"--reassign-sec 는 0보다 큰 초 {t['reassign_trials']}개여야 합니다")
            store, plan = load(folder)
            print(render(*finished(store, plan, items(c), example()["assign"]), args.reassign_sec, plan["draft"], t))
    except (ValueError, OSError) as e:
        print(e)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
