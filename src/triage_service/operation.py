"""운용 점검(O) — 교체한 구성으로 v18 120건을 서비스 경로에서 한 번 처리하고 판정한다 (보고서/v2.2.0_계획.md §2.4, 기준 파일 [operation]).

    uv run triage-operation      # 한 번만. 시작 조건이 하나라도 어긋나면 아무 파일도 만들지 않고 끝난다

순서: 시작 조건 → 워밍업 1건 → 120건(그동안 화면을 연다) → 판정·저장 → 통과했으면 5분 쉬고 1건(기록만)

[설계 의도]
1. 서비스가 쓰는 웹 서버·작업자·대기 줄을 그대로 띄우고 리포트를 접수해서 잰다. DB 만 측정용이고 BTS 는 늘 예시 설정(가짜 BTS)이다.
   triage() 를 따로 부르면 서비스가 아니라 이 도구를 재게 된다. 그래서 모델 호출도 작업자를 거친다(tests/test_structure.py 의 한 입구 규칙).
2. 서비스 구성이 후보와 다르면 Ollama 를 부르기 전에 거부한다. 비교하는 것은 작업자가 처리 기록에 남기는 지문(Worker.pipeline)이다. 경계 질문
   파일의 내용은 기준 파일을 읽을 때 줄바꿈을 LF 로 맞춘 지문으로 이미 확인한다(swap.load_criteria). 지문 칸의 questions_sha256 은 파일의
   바이트 그대로라, CRLF 로 내려받은 PC 에서는 내용이 같아도 기준 파일의 값과 다르다. 그래서 여기서는 그 값을 비교하지 않는다.
3. 재적재와 호출 실패는 모델 호출마다 센다(Watch). 처리 기록에는 칸 재요청의 적재 시간이 남지 않아 기록만 보면 놓친다. 적재 시간이 1초를
   넘거나 없으면(None) 재적재다(OBS-005).
4. 워밍업과 쉰 뒤 1건은 모델이 새로 올라오는 것이 정상이라 120건의 집계에 넣지 않는다. 단계가 끝날 때마다 Watch 를 비우고, 시간·RAM·정답은
   120건의 번호로만 모은다. 워밍업부터 실패하면 잰 것이 없으므로 판정하지 않는다.
5. 처리하는 동안 목록, 처리 중인 건, 방금 끝난 건의 검토 화면 두 곳을 HTTP 로 연다. 사람이 열면 v18 글을 미리 보게 되어 절약 시간 실측이
   흐려진다. 화면을 열지 못한 횟수는 적기만 한다. 기준 파일에 없는 항목으로 판정하지 않는다.
6. 한 번만 돌린다(계획 §2.4). 결과 파일을 맨 처음에 만들고, DB 나 결과 파일이 있으면 시작하지 않는다. 120건 도중에 멈추면 "끝나지 않음"과
   멈춘 단계가 남는다. 정전이나 OS 강제 재부팅처럼 분명한 외부 사유만 무효이고 승인받아 한 번 다시 한다. 나머지는 모두 불통과다(2026-12-28
   승인). 120건을 보내기 전에 멈추면 잰 것이 없으므로 "판정하지 않음"이다. 결과 파일은 새 파일에 다 쓴 뒤 바꿔 끼워, 쓰다가 꺼져도 앞의 판정이 남는다.
7. 120건이 불통과면 쉬지 않고 바로 끝낸다. 통과면 결과를 먼저 저장하고 쉰다. 쉬는 도중 무슨 일이 생겨도 120건의 판정은 남는다.
8. 5분을 쉰 뒤 `ollama ps` 가 빌 때까지 UNLOAD_SEC 만 더 기다린다. 그래도 남아 있거나 읽지 못하면 그 사실만 적고 마지막 1건을 보내지 않는다.
   모델이 올라가 있는 채로 재면 "쉰 뒤 첫 요청"이 아니다.
9. 출력과 결과 파일에는 숫자와 구성만 남긴다. 예외도 종류와 코드 위치만 적는다. 예외 글에 리포트 원문이 섞일 수 있어서다. 원문은 git 이
   제외하는 폴더의 DB 에만 있다.
10. 모델이 답하지 않으면 끝없이 기다리게 된다. 120건이 평균 기준의 두 배(건당 60초)를 넘기면 기다리기를 멈추고, 끝나지 않은 건을 실패로 센다.
   그때는 평균 기준도 이미 넘을 수 없다. 워밍업과 쉰 뒤 1건도 SEND_SEC 까지만 기다리고 처리하지 못한 것으로 적는다.
"""

import argparse
import json
import os
import subprocess
import sys
import threading
import time
import traceback
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from statistics import mean, quantiles

import httpx2
import psutil
import uvicorn

from triage_eval.config import ROOT, rel
from triage_eval.evaluation import environment
from triage_eval.evaluation.gate import RELOAD_SEC
from triage_eval.evaluation.score import field_correct
from triage_eval.evaluation.swap import load_criteria
from triage_service import config, flow
from triage_service.bts import make_tracker
from triage_service.cli import in_use
from triage_service.contracts import Report
from triage_service.store import Store
from triage_service.timing import example, items, report_of
from triage_service.web.app import create_app
from triage_service.worker import Worker

REST_SEC, UNLOAD_SEC = 300, 120   # 설계 의도 8 — Ollama 는 5분 쉬면 모델을 내린다
SEND_SEC = 300                    # 설계 의도 10 — 한 건만 보낼 때 기다리는 상한. 모델 적재를 더해도 넉넉하다
TICK = 1.0                        # 화면을 열고 메모리를 재는 간격(초)
PASS, FAIL, UNFINISHED, VOID = "통과", "불통과", "끝나지 않음", "판정하지 않음"


# ---- 시작 조건 ----

def other_setup(cand: dict, pipeline: dict) -> list[str]:
    """설계 의도 2 — 서비스 구성이 후보와 다른 칸."""
    got = {"model": pipeline["model"], "prompt": pipeline["prompt_version"], "m2": pipeline.get("m2", "v1"),
           "boundary": "boundary" in pipeline, "fix_a2": "discard_fix_policy" in pipeline}
    return [f"서비스 구성이 후보가 아닙니다 — {k}: 서비스 {v}, 후보 {cand[k]}" for k, v in got.items() if v != cand[k]]


def code_version() -> str:
    """지금 커밋. 커밋하지 않은 변경이나 git 에 넣지 않은 새 파일이 있으면 끝에 -dirty 가 붙는다."""
    head, changed = (subprocess.run(["git", *args], cwd=ROOT, capture_output=True) for args in (["rev-parse", "HEAD"], ["status", "--porcelain"]))
    if head.returncode or changed.returncode:
        return "읽지 못함-dirty"
    return head.stdout.decode().strip() + ("-dirty" if changed.stdout else "")


def not_ready(c: dict, client) -> tuple[list[str], dict]:
    """(시작할 수 없는 이유, 결과 파일에 남길 시작할 때의 상태)."""
    cand, limit = c["candidate"], c["operation"]["other_vram_max_mib"]
    try:   # environment.snapshot 은 연결하지 못해도 "올라간 모델 없음"으로 답해 여기서 직접 읽는다
        loaded, digest = client.ps()["models"], {m["model"]: (m["digest"] or "")[:12] for m in client.list()["models"]}.get(cand["model"])
    except Exception as e:
        return [f"Ollama 에 연결하지 못했습니다 ({type(e).__name__})"], {}
    env, code = environment.snapshot(client), code_version()
    vram, version = env["gpu_used_mib"], env["ollama_version"]   # 올라간 모델이 없으므로 사용 중인 VRAM 은 모두 다른 프로그램 것이다
    why = {f"모델 지문이 다릅니다: {digest} (후보 {cand['digest']})": digest != cand["digest"],
           f"Ollama 버전이 다릅니다: {version} (기준 {c['data']['ollama_version']})": version != c["data"]["ollama_version"],
           "이미 올라가 있는 모델이 있습니다. 내린 뒤 다시 실행하세요": bool(loaded),
           f"다른 프로그램이 쓰는 VRAM 이 {vram} MiB 입니다 (기준 {limit} MiB 이하, None 은 재지 못함)": vram is None or vram > limit,
           "배터리로 돌고 있습니다. 전원을 연결하세요": env["on_ac_power"] is False,
           "커밋하지 않은 변경이나 새 파일이 있어 어떤 코드를 쟀는지 남길 수 없습니다": code.endswith("-dirty"),
           f"포트 {config.PORT} 을 이미 쓰고 있습니다. 켜 둔 서비스를 끄세요": in_use()}
    return [text for text, bad in why.items() if bad], {"코드": code, "모델 지문": digest, "Ollama": version, "다른 프로그램 VRAM(MiB)": vram}


# ---- 점검 ----

class Watch:
    """설계 의도 3 — 모델 호출을 그대로 넘기면서 적재 시간과 실패를 센다."""

    def __init__(self, client):
        self.client, self.loads, self.failed = client, [], 0

    def __getattr__(self, name):   # ps·list 는 그대로
        return getattr(self.client, name)

    def generate(self, *args, **kw):
        try:
            answer = self.client.generate(*args, **kw)
        except Exception:
            self.failed += 1
            raise
        ns = answer.get("load_duration")
        self.loads.append(None if ns is None else round(ns / 1e9, 3))
        return answer

    def take(self) -> tuple[list[float | None], int]:
        """지금까지 센 것을 돌려주고 비운다 (설계 의도 4)."""
        out = self.loads, self.failed
        self.loads, self.failed = [], 0
        return out


@contextmanager
def serve(app):
    """서비스와 같은 웹 서버를 띄우고, 화면을 열 HTTP 클라이언트를 준다."""
    server = uvicorn.Server(uvicorn.Config(app, host=config.HOST, port=config.PORT, log_level="critical"))   # 설계 의도 9
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        if not thread.is_alive():
            raise RuntimeError("서버를 띄우지 못했습니다")
        time.sleep(0.05)
    try:
        with httpx2.Client(base_url=f"http://{config.HOST}:{config.PORT}", timeout=10) as web:
            yield web
    finally:
        server.should_exit = True
        thread.join(10)


def send(store: Store, worker: Worker, report: Report) -> dict:
    """한 건을 접수하고 끝날 때까지, 길어도 SEND_SEC 동안 기다린다."""
    rid, start = store.add(report), time.monotonic()
    worker.submit(rid)
    while (rec := store.get(rid))["state"] in flow.PENDING and time.monotonic() - start < SEND_SEC:
        time.sleep(TICK)
    return rec


def spent(rec: dict) -> dict:
    """한 건만 따로 잰 값. 적재 시간은 첫 호출의 것이다."""
    result = rec["result"] or {}
    return {"처리됨": rec["state"] == flow.REVIEW, "걸린 시간(초)": result.get("elapsed_sec"), "모델 적재(초)": result.get("load_duration_sec")}


def browse(web, store: Store) -> list[bool]:
    """설계 의도 5 — 화면마다 열렸는지."""
    now, done = store.list(flow.TRIAGING)[:1], store.list(flow.REVIEW)[:1]   # list 는 번호 큰 순이라 맨 앞이 방금 끝난 건이다
    paths = ["/reports", *(f"/reports/{r['id']}" for r in now + done), *(f"/mine?open={r['id']}" for r in done)]

    def opened(path: str) -> bool:
        try:
            return web.get(path).status_code == 200
        except httpx2.HTTPError:
            return False
    return [opened(p) for p in paths]


def process(c: dict, found: list[dict], store: Store, worker: Worker, web, watch: Watch) -> tuple[dict, dict]:
    """120건을 처리하고 (판정에 쓰는 값, 기록만 하는 값)을 돌려준다."""
    rids = [store.add(report_of(i)) for i in found]
    for rid in rids:
        worker.submit(rid)
    ram, vram, screens, start = [], [], [], time.monotonic()
    while True:
        ram.append(psutil.virtual_memory().available / 2**20)
        vram.append(environment.gpu_used_mib())
        if not any(store.list(s) for s in flow.PENDING) or time.monotonic() - start > 2 * len(rids) * c["operation"]["mean_sec_max"]:   # 설계 의도 10
            break
        screens += browse(web, store)
        time.sleep(TICK)
    loads, failed = watch.take()
    recs = [store.get(rid) for rid in rids]
    results = [r["result"] or {} for r in recs]
    sec = [x["elapsed_sec"] for x in results if "elapsed_sec" in x]
    ram += [x["ram_available_mib"] for x in results if x.get("ram_available_mib")]
    # 답에 없는 칸은 평가 채점(score_one)처럼 틀린 것으로 센다
    core = sum(r["state"] == flow.REVIEW and all(field_correct(f, r["model_fields"].get(f), i["labels"][f])[0] for f in c["quality"]["core_fields"])
               for r, i in zip(recs, found))
    return ({"호출 실패": failed, "끝나지 못한 건": sum(r["state"] != flow.REVIEW for r in recs),
             "재적재": sum(s is None or s > RELOAD_SEC for s in loads), "평균 지연(초)": mean(sec) if sec else None,
             "남은 RAM 최소(MiB)": min(ram), "핵심 3칸 모두 정답": core},
            {"건수": len(recs), "모델 호출": len(loads) + failed, "p95(초)": quantiles(sec, n=20, method="inclusive")[-1] if len(sec) > 1 else None,
             "최대(초)": max(sec, default=None), "VRAM 최대(MiB)": max((v for v in vram if v is not None), default=None),
             "화면을 연 횟수": len(screens), "열지 못한 화면": screens.count(False)})


def judge(op: dict, got: dict) -> dict[str, bool]:
    """기준 파일 [operation] 의 항목마다 넘었는지."""
    sec = got["평균 지연(초)"]
    return {"호출 실패": got["호출 실패"] <= op["call_fail_max"], "끝나지 못한 건": got["끝나지 못한 건"] <= op["call_fail_max"],
            "재적재": got["재적재"] <= op["reload_max"], "평균 지연(초)": sec is not None and sec <= op["mean_sec_max"],
            "남은 RAM 최소(MiB)": got["남은 RAM 최소(MiB)"] >= op["ram_available_min_mib"],
            "핵심 3칸 모두 정답": got["핵심 3칸 모두 정답"] >= op["core_all_correct_min"]}


def after_rest(client, store: Store, worker: Worker, report: Report) -> dict:
    """설계 의도 8 — 쉬고, 모델이 내려간 것을 확인한 뒤 1건."""
    def loaded() -> bool:
        try:
            return bool(client.ps()["models"])
        except Exception:
            return True
    start = time.monotonic()
    time.sleep(REST_SEC)
    while still := loaded():
        if time.monotonic() - start > REST_SEC + UNLOAD_SEC:
            break
        time.sleep(TICK)
    out = {"쉰 시간(초)": round(time.monotonic() - start), "모델이 내려감": not still}
    return out if still else {**out, **spent(send(store, worker, report))}


def run(c: dict, found: list[dict], folder: Path, client, out: dict) -> None:
    """점검을 끝까지 하며 결과(out)를 채운다. 단계가 바뀔 때마다 결과 파일을 다시 쓴다 (설계 의도 6·7)."""
    def save(**new) -> None:
        out.update(new)
        part = folder / f"{config.OPERATION_RESULT}.part"
        part.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(part, folder / config.OPERATION_RESULT)
    folder.mkdir(parents=True, exist_ok=True)
    save(단계="워밍업")
    store, watch, loaded = Store(folder / config.OPERATION_DB), Watch(client), example()
    worker = Worker(store, client_factory=lambda: watch)
    app = create_app(store, worker, tracker=make_tracker(loaded, store), assign_rules=loaded["assign"], sources=[])
    with serve(app) as web:
        warm = spent(send(store, worker, Report(track="A", title="워밍업", body="워밍업 입력")))
        watch.take()
        if not warm["처리됨"]:
            return save(워밍업=warm)
        save(판정=UNFINISHED, 단계="120건", 워밍업=warm, 구성=worker.pipeline)
        got, record = process(c, found, store, worker, web, watch)
        ok = judge(c["operation"], got)
        save(판정=PASS if all(ok.values()) else FAIL, 단계="판정함", 값=got, 넘음=ok, 기록=record)
        if all(ok.values()):
            save(**{"쉰 뒤 1건": after_rest(client, store, worker, report_of(found[0]))})


def render(out: dict, op: dict) -> str:
    """보고서에 옮길 수 있는 표 (설계 의도 9)."""
    show = lambda d: " · ".join(f"{k} {round(v, 3) if isinstance(v, float) else v}" for k, v in d.items())   # noqa: E731
    lines = [f"운용 점검: {out['판정']}", f"워밍업(집계에서 뺌): {show(out['워밍업'])}"]
    if out["판정"] == VOID:
        return "\n".join([*lines, "워밍업부터 처리하지 못해 120건을 보내지 않았습니다. 결과 파일이 남아 다시 시작되지 않으니 원인을 먼저 확인하세요"])
    limit = {"호출 실패": f"{op['call_fail_max']} 이하", "끝나지 못한 건": f"{op['call_fail_max']} 이하", "재적재": f"{op['reload_max']} 이하",
             "평균 지연(초)": f"{op['mean_sec_max']} 이하", "남은 RAM 최소(MiB)": f"{op['ram_available_min_mib']} 이상", "핵심 3칸 모두 정답": f"{op['core_all_correct_min']} 이상"}
    lines += ["", "| 항목 | 값 | 기준 | |", "| :--- | ---: | ---: | :---: |"]
    lines += [f"| {k} | {round(v, 3) if isinstance(v, float) else v} | {limit[k]} | {PASS if out['넘음'][k] else FAIL} |" for k, v in out["값"].items()]
    lines += ["", f"기록만: {show(out['기록'])}"]
    return "\n".join([*lines, f"쉰 뒤 1건(기록만): {show(out['쉰 뒤 1건'])}"] if "쉰 뒤 1건" in out else lines)


def main(argv: list[str] | None = None) -> int:
    """종료 코드: 통과 0, 불통과·끝나지 않음 1, 시작하지 않았거나 판정하지 않음 2."""
    sys.stdout.reconfigure(encoding="utf-8")
    argparse.ArgumentParser(description="2.2.0 운용 점검 (한 번만 실행한다. 약 20분)").parse_args(argv)
    try:
        c = load_criteria()
        folder, worker = ROOT / c["data"]["v18_out"], Worker(None)   # 구성과 Ollama 클라이언트만 본다. DB 는 시작 조건을 모두 갖춘 뒤에 만든다
        if why := other_setup(c["candidate"], worker.pipeline):
            raise ValueError("\n".join(why))
        if any((folder / name).exists() for name in (config.OPERATION_DB, config.OPERATION_RESULT)):
            raise ValueError(f"이미 실행한 기록이 있습니다: {rel(folder)}. 운용 점검은 한 번만 합니다 (operation 설계 의도 6)")
        found, client = list(items(c).values()), worker.client_factory()
        why, start = not_ready(c, client)
        if why:
            raise ValueError("\n".join(why))
    except (ValueError, OSError) as e:
        print(f"{e}\n시작하지 않았습니다. 만든 파일은 없습니다.")
        return 2
    print(f"운용 점검을 시작합니다: {len(found)}건, 약 20분. 끝날 때까지 화면을 열지 말고 PC 를 그대로 두세요")
    out = {"판정": VOID, "단계": "시작 전", "시작한 때": datetime.now().isoformat(timespec="seconds"), **start}
    try:
        run(c, found, folder, client, out)
        print(render(out, c["operation"]))
    except (Exception, KeyboardInterrupt) as e:   # 설계 의도 6·9
        at = traceback.extract_tb(e.__traceback__)[-1]
        print(f"도중에 멈췄습니다: {type(e).__name__} ({Path(at.filename).name}:{at.lineno}). 판정: {out['판정']}, 멈춘 단계: {out['단계']}")
    return {PASS: 0, FAIL: 1, UNFINISHED: 1, VOID: 2}[out["판정"]]


if __name__ == "__main__":
    raise SystemExit(main())
