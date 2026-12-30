"""절약 시간 실측 시험 — 검토 시간 칸, 배정, 측정 화면, 집계(보고서/v2.2.0_계획.md §5). 모델은 호출하지 않는다.

공개된 v16 글로 만든 배정과 DB 를 임시 폴더에 두고 잰다. 실제 v18 파일과 계획을 확정한 커밋이 필요한 시험은 이 PC 에서만 돌고, 실패해도
문항 번호나 글이 나오지 않게 건수만 비교한다. 브라우저의 시계는 CI 에서 돌릴 수 없어, 폼에 무엇이 들어가는지까지만 본다.
"""

import json
import random
import re
import sqlite3
import subprocess
import threading
from collections import Counter

import pytest
from fastapi.testclient import TestClient

from test_bts import FlakyTracker
from triage_eval.config import ROOT, V16_DEV, V18_DEV_MERGED
from triage_eval.evaluation.score import JUDGED
from triage_eval.evaluation.swap import load_criteria, read
from triage_eval.ticket import MISSING, SUMMARY
from triage_service import config, flow, metrics, review
from triage_service import timing as T
from triage_service.bts.fake import FakeTracker
from triage_service.web.app import create_app
from triage_service.worker import Worker

CRITERIA = load_criteria()
TIMING, RULES = CRITERIA["timing"], T.example()["assign"]
ITEMS = {i["id"]: i for i in read(V16_DEV)["items"]}
KEYS = sorted(ITEMS, key=lambda k: (ITEMS[k]["labels"]["처리"][0] != "폐기", k))   # 폐기가 정답인 글을 앞에 두어 배정의 층이 모두 채워진다
REPLIES = {r["item_id"]: r for r in read(CRITERIA["data"]["candidate_v16_logs"][0])["results"] if r["run_index"] == 1}
HAND, SERVICE = T.ARMS
LOCAL = {"base_url": "http://127.0.0.1", "follow_redirects": False}


def fields(key: str, **changed) -> dict:
    """정답표의 첫 값으로 채운 8칸."""
    labels = ITEMS[key]["labels"]
    return {SUMMARY: "제목", MISSING: "없음", **{f: (labels[f] or ["해당 없음"])[0] for f in JUDGED}, **changed}


def plan_rows(*arms, practice=1) -> list[dict]:
    return [{"item": k, "arm": a, "stratum": T.PRACTICE if n < practice else "그 밖 · 긴 글"} for n, (k, a) in enumerate(zip(KEYS, arms))]


@pytest.fixture
def folder(tmp_path):
    """연습 1건(직접) 뒤에 서비스·직접·서비스 한 건씩."""
    T.build(tmp_path, plan_rows(HAND, SERVICE, HAND, SERVICE), ITEMS, REPLIES, "candidate")
    return tmp_path


@pytest.fixture
def store(folder):
    return T.load(folder)[0]


def app(store, idle=None, tracker=None):
    return create_app(store, tracker=tracker or FakeTracker(store.path), assign_rules=RULES, sources=[], start_worker=False, review_idle_sec=idle)


def carried(html: str) -> str:
    return re.search(r'name="review_sec" value="(\d+)"', html)[1]


# ── 검토 시간 칸 ─────────────────────────────────────────────

SECONDS = [("1", 1), ("37", 37), ("3600", 3600), ("0", None), ("3601", None), ("-5", None), ("1.5", None), ("", None), ("둘", None), ("+7", None),
           (" 7", None), ("7\n", None), ("٣", None), ("007", None), ("9" * 40, None)]


@pytest.mark.parametrize("text, want", SECONDS)
def test_only_whole_seconds_up_to_an_hour(text, want):
    assert review.seconds(text) == want


@pytest.mark.parametrize("text, want", SECONDS)
def test_discard_goes_through_whatever_the_time_is(store, text, want):
    with TestClient(app(store, idle=30), **LOCAL) as c:
        assert c.post("/reports/1/discard", data={"review_sec": text}).status_code == 303
    assert (store.get(1)["state"], store.get(1)["review_sec"]) == (flow.DISCARDED, want)


@pytest.mark.parametrize("sent, want", [({"review_sec": "3601"}, None), ({}, None), ({"review_sec": "41"}, 41)])
def test_register_goes_through_whatever_the_time_is(store, sent, want):
    with TestClient(app(store, idle=30), **LOCAL) as c:
        assert c.post("/reports/1/register", data={**fields(KEYS[0]), **sent}).status_code == 303
    assert (store.get(1)["state"], store.get(1)["review_sec"]) == (flow.REGISTERED, want)


def test_time_continues_but_is_never_added_twice(store):
    """입력 오류와 등록 실패 뒤의 화면은 받은 누적을 그대로 돌려주고, 서버는 다음에 온 누적으로 덮어쓴다."""
    tracker = FlakyTracker(store.path)
    with TestClient(app(store, idle=30, tracker=tracker), **LOCAL) as c:
        assert carried(c.get("/reports/1").text) == "0"
        again = c.post("/reports/1/register", data={**fields(KEYS[0]), "우선순위": "", "review_sec": "20"})
        assert again.status_code == 422 and carried(again.text) == "20" and store.get(1)["review_sec"] is None
        c.post("/reports/1/register", data={**fields(KEYS[0]), "review_sec": "35"})
        assert (store.get(1)["state"], store.get(1)["review_sec"]) == (flow.FAILED, 35)
        c.post("/reports/1/back-to-review")
        assert carried(c.get("/reports/1").text) == "35"
        tracker.down = False
        c.post("/reports/1/register", data={**fields(KEYS[0]), "review_sec": "50"})
    assert (store.get(1)["state"], store.get(1)["review_sec"]) == (flow.REGISTERED, 50)


def test_retry_starts_from_nothing(store):
    review.register(store, FlakyTracker(store.path), 1, fields(KEYS[0]), RULES, review_sec=35)
    assert store.get(1)["review_sec"] == 35
    review.retry(store, Worker(store), 1)
    assert store.get(1)["state"] == flow.RECEIVED and store.get(1)["review_sec"] is None


def test_ordinary_server_has_no_clock_and_drops_the_time(store):
    """평소 서버: 시계가 없고, 화면이 시간을 보내도 등록·폐기 모두 남기지 않으며, 이미 든 값도 화면과 지표에 나오지 않는다."""
    review.discard(store, 1, 2749)
    with TestClient(app(store), **LOCAL) as c:
        for page in (c.get("/reports/2").text, c.get("/mine?open=2").text):
            assert "/reports/2/register" in page and "review_sec" not in page and "clock-" not in page
        c.post("/reports/2/discard", data={"review_sec": "55"})
        c.post("/reports/3/register", data={**fields(KEYS[2]), "review_sec": "55"})
        assert [(store.get(n)["state"], store.get(n)["review_sec"]) for n in (2, 3)] == [(flow.DISCARDED, None), (flow.REGISTERED, None)]
        for url in ("/", "/reports", "/mine", "/dashboard", "/triage", "/triage?period=all", "/reports/1", "/reports/3"):
            assert "2749" not in c.get(url).text, url
    shown = str(metrics.compute(store.list(), store.history(), "all"))
    assert "2749" not in shown and "review_sec" not in shown


def test_clock_is_tied_to_this_database_and_fixed_before_the_question(store):
    """브라우저에 남기는 이름에 DB 고유값·번호·마지막 변경 시각이 있고, 폐기의 되묻기보다 먼저(capture) 시간을 정하며, 두 값은 더하지 않는다."""
    with TestClient(app(store, idle=30), **LOCAL) as c:
        html = c.get("/reports/2").text
    script = re.search(r"<script>\s*\(\(\) => \{\s*const form = .*?</script>", html, re.S)[0]
    assert f'"clock-{store.instance}-2-{store.get(2)["updated_at"]}"' in script and "idle = 30 * 1000" in script
    assert "let ms = box.value * 1000;" in script and "ms = Math.max(ms, localStorage[key] || 0);" in script and script.count("ms +=") == 1
    assert "if (on) ms += Math.max(0, Math.min(now, input + idle) - last);" in script   # 가려진 탭과, 마지막 입력에서 idle 이 지난 뒤는 세지 않는다
    assert "{ add(); input = last; }" in script and 'on = !sent && document.visibilityState === "visible"' in script
    fixing = script[script.index('form.addEventListener("click"'):script.index('form.addEventListener("submit"')]
    assert "box.value = Math.max(1, Math.round(ms / 1000))" in fixing and fixing.rstrip().endswith("}, true);")
    button = re.search(r"<button[^>]*/discard[^>]*>", html)[0]
    assert "data-ask=" in button and "onclick" not in button and "confirm(" not in html   # 창은 보내기(submit) 때 뜨므로 누를 때(click) 정한 시간이 먼저다
    assert html.index('<dialog id="ask"') < html.index("</dialog>") < html.index("<main")   # 창의 버튼은 검토 폼 밖이라 시간을 다시 정하지 않는다


def test_question_window_stops_first_and_repeats_only_on_yes(store):
    """되묻는 창은 보내기를 먼저 막고 뜨며, 확인을 눌러야 막아 둔 동작을 다시 한다(app 설계 의도 33). 여기서는 글자만 보고, 누르는 것은 브라우저에서 직접 확인했다."""
    with TestClient(app(store, idle=30), **LOCAL) as c:
        html = c.get("/reports/2").text
    assert "<button type=\"button\" autofocus>취소</button>" in html
    script = html[html.index('const box = document.getElementById("ask")'):]
    order = [script.index(x) for x in ("e.preventDefault(); e.stopImmediatePropagation();", "box.showModal();", 'no.addEventListener("click", () => box.close());',
                                       'yes.addEventListener("click", () => { box.close(); sure = true; again(); sure = false; });', "() => a.click())", "() => e.target.requestSubmit(e.submitter))")]
    assert order == sorted(order) and script.count("if (!sure && ") == 2


# ── 배정 ────────────────────────────────────────────────

def dev_and_practice() -> tuple[dict, list[str]]:
    return {k: ITEMS[k] for k in KEYS[:100]}, KEYS[100:120]


def test_allocation(monkeypatch):
    """git 과 v18 파일 없이 돈다. 미열람 14건은 7건씩, 층마다 차이는 1건 이하, 순서는 5건씩 직접·서비스·서비스·직접이다."""
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("배정 함수가 git 을 불렀다"))
    dev, practice = dev_and_practice()
    mentioned, again = set(KEYS[:60]), set(KEYS[48:86])
    rows = T.allocate(dev, practice, mentioned, again, TIMING)
    assert rows == T.allocate(dict(reversed(dev.items())), practice[::-1], mentioned, again, TIMING)
    assert rows != T.allocate(dev, practice, mentioned, again, {**TIMING, "random_seed": 1})
    first, main = rows[:5], rows[5:]
    assert [(r["stratum"], r["arm"]) for r in first] == [(T.PRACTICE, a) for a in (HAND, SERVICE, HAND, SERVICE, HAND)] and {r["item"] for r in first} <= set(practice)
    assert sorted(r["item"] for r in main) == sorted(dev) and [r["arm"] for r in main] == [a for a in (HAND, SERVICE, SERVICE, HAND) * 5 for _ in range(5)]
    count = Counter((r["stratum"], r["arm"]) for r in main)
    assert {r["item"] for r in main if r["stratum"] == T.UNSEEN} == set(KEYS[86:100]) and count[T.UNSEEN, HAND] == count[T.UNSEEN, SERVICE] == 7
    assert len(count) == 10 and all(abs(count[s, HAND] - count[s, SERVICE]) <= 1 for s, _ in count)
    for r in main:
        if r["stratum"] != T.UNSEEN:
            labels, body = dev[r["item"]]["labels"], dev[r["item"]]["input"]["body"]
            assert r["stratum"] == f"{'폐기' if labels['처리'][0] == '폐기' else '그 밖'} · {'긴' if len(body) > T.body_median(dev) else '짧은'} 글"
    with pytest.raises(ValueError, match="50건이 아닙니다"):
        T.allocate(dict(list(dev.items())[:99]), practice, mentioned, again, TIMING)


def test_current_log_is_the_one_in_the_report():
    name, sha = T.CURRENT_LOG
    assert re.search(rf"seed 1\s+{re.escape(name.split('/')[-1])}\s+{sha}", (ROOT / "보고서" / "v2.2.0_B_결과.md").read_text(encoding="utf-8"))


@pytest.mark.skipif(not (V18_DEV_MERGED.is_file() and config.TIMING_OLD_LABELS.is_file()), reason="v18 파일은 저장소에 없다")
def test_plan_counts_on_the_real_set():
    found = T.items(CRITERIA)
    dev = {k: i for k, i in found.items() if i["subset"] == "dev_100"}
    mentioned, again = T.seen(dev)   # 계획의 건수와 다르면 여기서 멈춘다
    rows = T.allocate(dev, [k for k in found if k not in dev], mentioned, again, TIMING)
    picked = {r["item"] for r in rows}
    got = len(rows), len(picked), *(len(picked - set(T.answers(CRITERIA, which))) for which in ("candidate", "current"))
    assert got == (105, 105, 0, 0)   # 숫자끼리만 견준다. 번호 묶음을 assert 안에 두면 실패할 때 pytest 가 번호를 펼쳐 보인다


def test_draft_comes_from_the_named_log(monkeypatch):
    """구성이 뒤바뀌거나 기록·라벨이 바뀐 채로 재지 않는다. 공개된 v16 기록으로 확인한다."""
    d = CRITERIA["data"]
    logs = {w: (d[f"{w}_v16_logs"][0], d[f"{w}_v16_sha256"][0]) for w in ("candidate", "current")}
    monkeypatch.setattr(T, "CURRENT_LOG", logs["current"])
    c = {"data": {"candidate_v18_logs": [logs["candidate"][0]], "candidate_v18_sha256": [logs["candidate"][1]], "judge_sha256": "0" * 64}}
    for which, (path, _) in logs.items():
        assert T.answers(c, which) == {r["item_id"]: r for r in read(path)["results"] if r["run_index"] == 1}
    assert T.answers(c, "candidate") != T.answers(c, "current")
    c["data"]["candidate_v18_sha256"] = ["0" * 64]
    monkeypatch.setattr(T, "CURRENT_LOG", (logs["current"][0], "0" * 64))
    monkeypatch.setattr(T, "V18_DEV_MERGED", V16_DEV)
    for load in (lambda: T.answers(c, "candidate"), lambda: T.answers(c, "current"), lambda: T.items(c)):
        with pytest.raises(ValueError):
            load()


def test_wrong_counts_stop_the_preparation(monkeypatch):
    dev, _ = dev_and_practice()
    monkeypatch.setattr(T, "read", lambda p: {"items": [{"id": k} for k in dev]})
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, "", ""))
    with pytest.raises(ValueError, match="건수와 다릅니다"):
        T.seen(dev)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 128, "", "커밋 없음"))   # 얕게 받은 저장소
    with pytest.raises(ValueError, match="272000d"):
        T.seen(dev)


# ── 측정용 DB ─────────────────────────────────────────────

def test_hand_items_hold_nothing_from_the_model(store):
    hand, service = store.get(1), store.get(2)
    assert all(hand["model_fields"][f] == "" for f in JUDGED) and hand["model_fields"][MISSING] == "없음"
    assert hand["result"] is None and hand["pipeline"] is None and "warnings" not in hand["routing"]
    assert all(service["model_fields"][f] for f in JUDGED) and service["result"]["response_text"] and "warnings" in service["routing"]


def test_both_arms_get_the_same_note_about_the_title(tmp_path):
    item = ITEMS[KEYS[0]]
    item = {**item, "input": {**item["input"], "title": "제목 😀😀 접속 안 됨"}}
    T.build(tmp_path, [{"item": KEYS[0], "arm": a, "stratum": "층"} for a in T.ARMS], {KEYS[0]: item}, REPLIES, "candidate")
    hand, service = (T.load(tmp_path)[0].get(n) for n in (1, 2))
    assert hand["routing"] == {k: v for k, v in service["routing"].items() if k != "warnings"} and len(hand["routing"]["notes"]) == 1
    assert hand["model_fields"][SUMMARY] == service["model_fields"][SUMMARY] == "제목 접속 안 됨"


def test_missing_text_is_recounted_when_a_hand_item_is_registered(store):
    review.register(store, FakeTracker(store.path), 1, fields(KEYS[0], 처리="정보 요청 후 보류", **{"재현 정보": "부족"}), RULES, tpl=Worker(store).ticket)
    assert store.get(1)["final_fields"][MISSING] != "없음" and MISSING not in {e["field"] for e in store.get(1)["edits"]}


COLUMNS = ["id", "created_at", "updated_at", "state", "report", "result", "pipeline", "routing", "model_fields", "final_fields", "edits",
           "ticket_key", "ticket_url", "error", "failed_step", "assignment", "bts", "review_sec"]   # 끊김이나 조건을 담을 칸이 끼어들지 않게 이름을 모두 적는다


def test_plan_stays_out_of_the_service_database(folder, store):
    """배정표와 끊김 표시는 파일에 있고, DB 에는 정수 칸 하나만 늘었다."""
    plan = json.loads((folder / config.TIMING_PLAN).read_text(encoding="utf-8"))
    assert set(plan) == {"instance", "draft", "rows", "marks"} and set(plan["rows"][0]) == {"item", "arm", "stratum"}
    with sqlite3.connect(store.path) as c:
        assert [k for k, in c.execute("SELECT key FROM meta")] == ["instance"]
        columns = [r[1] for r in c.execute("PRAGMA table_info(reports)")]
        tables = {t for t, in c.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")}
    assert tables == {"reports", "meta", "transitions", "bts_milestones", "bts_tickets", "bts_ticket_changes", "sprint_carries", "qa_actions"}
    assert columns == COLUMNS
    with pytest.raises(ValueError, match="이미 있습니다"):
        T.build(folder, plan_rows(HAND), ITEMS, REPLIES, "candidate")
    T.save(folder, {**plan, "instance": "다른 DB"})
    with pytest.raises(ValueError, match="이 DB 의 것이 아닙니다"):
        T.load(folder)


# ── 측정 화면 ─────────────────────────────────────────────

def test_measuring_server_never_starts_the_worker(folder, store, monkeypatch):
    """작업자를 켜면 직접 건에 가짜 R1 이 붙는다. 그래서 켜지 않는다."""
    monkeypatch.setattr(Worker, "start", lambda self: pytest.fail("작업자를 켰다"))
    with TestClient(T.measure_app(folder, 30), **LOCAL) as c:
        assert "이 건은 경고를 계산하지 않았습니다" in c.get("/reports/1").text
    assert "warnings" not in store.get(1)["routing"]
    monkeypatch.undo()
    Worker(store).recover()
    assert [w["code"] for w in store.get(1)["routing"]["warnings"]] == ["R1"]


def test_one_item_at_a_time(folder, store):
    with TestClient(T.measure_app(folder, 30), **LOCAL) as c:
        to = lambda url: c.get(url).headers.get("location", url)   # noqa: E731
        page = c.get("/measure").text
        assert "연습 1/1 · 직접 조건" in page and "측정 중 [배정 팀]·[QA 재현 필요]는 '규칙대로' 그대로 두세요" in page
        assert to("/reports/1") == "/reports/1"
        assert {to(url) for url in ("/", "/mine", "/new", "/reports", "/dashboard", "/triage", "/reports/2", "/reports/1/bts-status")} == {"/measure"}
        c.post("/reports/2/discard", data={"review_sec": "5"})
        c.post("/reports/1/retry")
        assert store.get(2)["state"] == flow.REVIEW == store.get(1)["state"]
        assert c.post("/reports/1/discard", data={"review_sec": "41"}).headers["location"] == "/measure"
        page = c.get("/measure").text
        assert "끊겼나요" in page and "41" not in page.replace(store.instance, "") and f"k.startsWith('clock-{store.instance}-')) localStorage.removeItem(k)" in page
        assert to("/reports/1") == to("/reports/2") == "/measure"   # 답하기 전에는 아무 글도 열리지 않는다
        c.post("/measure", data={"cut": "1", "rid": "2"})
        assert T.load(folder)[1]["marks"] == {}
        c.post("/measure", data={"cut": "1", "rid": "1"})
        c.post("/measure", data={"cut": "0", "rid": "1"})
        assert T.load(folder)[1]["marks"] == {"1": True} and "1/3 · 서비스 조건" in c.get("/measure").text and to("/reports/2") == "/reports/2"
    with TestClient(T.measure_app(folder, 30), **LOCAL) as c:   # 껐다 켜도 남은 글부터
        assert "1/3 · 서비스 조건" in c.get("/measure").text


def test_missing_time_is_told_after_the_answer(folder):
    """시간이 비었다고 먼저 알리면 "끊겼음"을 고르게 만든다. 마지막 글에서도 알린다."""
    with TestClient(T.measure_app(folder, 30), **LOCAL) as c:
        for rid, sec in enumerate(("0", "12", "12", "9999"), 1):
            c.post(f"/reports/{rid}/discard", data={"review_sec": sec})
            assert "기록되지 않았습니다" not in c.get("/measure").text
            c.post("/measure", data={"cut": "0", "rid": str(rid)})
            assert ("기록되지 않았습니다. 여기서 멈추고" in c.get("/measure").text) == (rid in (1, 4))
        assert "모두 끝났습니다" in c.get("/measure").text


# ── 집계 ────────────────────────────────────────────────

def labels(**changed) -> dict:
    return {"분류": ["결함"], "우선순위": ["Major"], "모듈": ["네트워크"], "재현 정보": ["충분"], "발생 빈도": ["항상"], "처리": ["개발 배정"], **changed}


@pytest.mark.parametrize("answer, want", [
    (labels(), {"서버"}),
    (labels(모듈=["네트워크", "UI·텍스트"]), {"서버", "클라"}),
    (labels(모듈=[]), {"QA"}),
    (labels(처리=["개발 배정", "등록(재현 대기)"]), {"서버", "QA"}),
    (labels(처리=["CS 응대"], 분류=["문의·건의"]), {"운영"}),
    (labels(처리=["CS 응대"], 분류=["문의·건의", "결함"]), {"운영", "QA"}),
    (labels(처리=["폐기", "CS 응대"], 분류=["문의·건의"]), {"운영"}),
    (labels(처리=["폐기"], 분류=["무관"], 모듈=[]), set()),
])
def test_allowed_teams(answer, want):
    assert T.teams(answer, RULES) == want


ROW = {"item": "글", "arm": HAND, "stratum": "층"}


@pytest.mark.parametrize("action", ["개발 배정", "등록(재현 대기)", "정보 요청 후 보류", "긴급 사인 요청", "CS 응대", "폐기"])
def test_registering_a_discard_only_item_is_one_reassignment(action):
    """승인한 해석 — 폐기만 정답인 글은 허용 팀이 없으므로 어떤 처리로 등록했든 재배정 1건이다."""
    answer = labels(처리=["폐기"], 분류=["무관"], 모듈=[], 우선순위=["해당 없음"])
    rec = {"state": flow.REGISTERED, "review_sec": 30, "final_fields": {f: v[0] if v else "해당 없음" for f, v in answer.items()} | {"처리": action}}
    one = T.scored(rec, ROW, answer, RULES)
    assert one["재배정"] and not one["잘못 버림"] and one["맞음"]["처리"] == (action == "폐기")


@pytest.mark.parametrize("answer, right", [(labels(처리=["폐기"]), True), (labels(처리=["CS 응대", "폐기"]), True), (labels(), False)])
def test_discarded_items_are_scored_on_one_field(answer, right):
    """폐기하면 확정한 칸이 없다. 처리만 채점하고, 정답에 폐기가 없으면 재배정이 아니라 잘못 버린 건이다."""
    one = T.scored({"state": flow.DISCARDED, "review_sec": 4, "final_fields": None}, ROW, answer, RULES)
    assert one["맞음"] == {"처리": right} and one["잘못 버림"] is not right and one["재배정"] is False and one["폐기"]


def test_team_comes_from_the_eight_fields_not_the_chosen_team(store):
    """화면에서 다른 팀이나 [QA 재현 필요]를 골라도 채점은 확정한 8칸으로 정해지는 팀만 본다."""
    answer = labels(처리=["CS 응대"])
    review.register(store, FakeTracker(store.path), 1, fields(KEYS[0], 분류="결함", 처리="CS 응대"), RULES, team="아트", repro="필요 없음", review_sec=9)
    assert store.get(1)["assignment"]["team"] == "아트" and T.scored(store.get(1), ROW, answer, RULES)["재배정"] is False


def one(arm, sec, moved=False, gone=False, stratum="층"):
    return {"arm": arm, "stratum": stratum, "sec": sec, "폐기": gone, "재배정": moved, "잘못 버림": False, "맞음": {"처리": True}}


def test_saving_formula():
    """재배정 비율의 분모에는 폐기한 글도 들어간다: 직접 1/4, 서비스 0/2. 시간은 초에서 분으로, r 은 이미 분이다."""
    rows = [one(HAND, 120, moved=True), one(HAND, 120), one(HAND, 30, gone=True), one(HAND, 30, gone=True), one(SERVICE, 20), one(SERVICE, 10, gone=True)]
    assert T.saving(rows, 0) == pytest.approx(100 * (75 - 15) / 60)
    assert T.saving(rows, 2) == pytest.approx(100 * (75 - 15) / 60 + 100 * 2 * 1 / 4)


def many(gap, seed=0):
    rng = random.Random(seed)
    return [one(a, max(1, round(rng.gauss(60 + gap * (a == HAND), 25))), moved=rng.random() < .1, stratum=s) for a in T.ARMS for s in ("가", "나") for _ in range(25)]


@pytest.mark.parametrize("gap, says, claim", [(40, "0보다 큽니다", "쓸 수 있습니다"), (0, "0을 포함합니다", "쓰지 않습니다"), (-40, "0보다 작습니다", "쓰지 않습니다")])
def test_claim_needs_an_interval_above_zero(gap, says, claim):
    rows, t = many(gap), {**TIMING, "bootstrap": 2000}
    lo, hi = T.interval(rows, 1.0, t)
    assert lo < T.saving(rows, 1.0) < hi and (lo, hi) == T.interval(rows, 1.0, t)
    text = T.render(rows, {"끊김": Counter(), "시간 없음": Counter()}, [60.0] * 10, "candidate", t)
    assert says in text and claim in text and ("쓰지 않습니다" in text) == (gap <= 0)


def test_interval_draws_inside_each_stratum_and_arm():
    """층마다 값이 하나뿐이면 다시 뽑아도 같다. 층을 섞어 뽑으면 구간이 벌어진다."""
    rows = [one(a, {"가": 10, "나": 500}[s] + (a == HAND) * 60, stratum=s) for a in T.ARMS for s in ("가", "나") for _ in range(5)]
    assert T.interval(rows, 1.0, {**TIMING, "bootstrap": 200}) == pytest.approx((100, 100))


def test_nothing_is_counted_until_every_item_is_done(folder, store):
    found = lambda: T.finished(store, T.load(folder)[1], ITEMS, RULES)   # noqa: E731
    for rid, sec in enumerate((9, None, 50, 70), 1):
        review.discard(store, rid, sec)
    plan = T.load(folder)[1]
    for marks, left in (({}, 4), ({"1": False, "2": False, "3": True}, 1)):
        T.save(folder, {**plan, "marks": marks})
        with pytest.raises(ValueError, match=f"{left}건이 남아"):
            found()
    T.save(folder, {**plan, "marks": {"1": False, "2": False, "3": True, "4": False}})
    kept, out = found()
    assert [x["sec"] for x in kept] == [70] and out == {"끊김": {HAND: 1}, "시간 없음": {SERVICE: 1}}   # 연습(1번)은 어디에도 세지 않는다


def test_commands_print_only_counts(tmp_path, monkeypatch, capsys):
    """준비부터 집계까지 명령으로 돌려도 원문·제목·문항 번호가 출력과 측정 안내 화면에 나오지 않는다. 배정표는 정한 폴더에만 생긴다."""
    dev, practice = dev_and_practice()
    found = {k: {**ITEMS[k], "subset": "dev_100" if k in dev else "iaa_20"} for k in [*dev, *practice]}
    monkeypatch.setattr(T, "load_criteria", lambda: {**CRITERIA, "data": {**CRITERIA["data"], "v18_out": str(tmp_path)}, "timing": {**TIMING, "bootstrap": 200}})
    monkeypatch.setattr(T, "items", lambda c: found)
    monkeypatch.setattr(T, "answers", lambda c, which: REPLIES)
    monkeypatch.setattr(T, "seen", lambda dev: (set(KEYS[:60]), set(KEYS[48:86])))
    seconds = [str(s) for s in (90, 90, 90, 90, 90, 90, 90, 90, 1, 3000)]   # 중앙값 90초 = 1.5분
    assert T.main(["prepare", "--draft", "candidate"]) == 0
    assert T.main(["prepare", "--draft", "current"]) == 2 and T.main(["report", "--reassign-sec", *seconds]) == 2
    assert {p.name for p in tmp_path.iterdir()} == {config.TIMING_DB, config.TIMING_PLAN}
    store, plan = T.load(tmp_path)
    pages = ""
    with TestClient(T.measure_app(tmp_path, 30), **LOCAL) as c:
        for rid, row in enumerate(plan["rows"], 1):
            pages += c.get("/measure").text
            if rid % 3:
                c.post(f"/reports/{rid}/register", data={**fields(row["item"]), "review_sec": str(20 + rid % 7)})
            else:
                c.post(f"/reports/{rid}/discard", data={"review_sec": "6"})
            pages += c.get("/measure").text
            c.post("/measure", data={"cut": "0", "rid": str(rid)})
    assert T.main(["report", "--reassign-sec", *seconds[:9]]) == 2 and T.main(["report", "--reassign-sec", *seconds[:9], "0"]) == 2
    assert T.main(["report", "--reassign-sec", *seconds]) == 0
    text = capsys.readouterr().out
    assert "r = 1.50분" in text and f"{HAND} 50건 · {SERVICE} 50건" in text and "r = 3분이면" in text and "서비스 초안: candidate" in text
    for k, item in found.items():
        assert k not in text + pages and item["input"]["title"] not in text + pages and item["input"]["body"][:20] not in text + pages


def test_serve_uses_the_criteria(folder, monkeypatch):
    """명령으로 켠 서버가 기준 파일의 대기 초(30)를 쓰고 이 PC 에서만 열린다."""
    got = {}
    monkeypatch.setattr(T, "load_criteria", lambda: {**CRITERIA, "data": {**CRITERIA["data"], "v18_out": str(folder)}})
    monkeypatch.setattr(T, "in_use", lambda: False)
    monkeypatch.setattr(T.uvicorn, "run", lambda app, **kw: got.update(kw, app=app))
    asked, before = [], set(threading.enumerate())
    monkeypatch.setattr("triage_service.worker.model_state", lambda: asked.append(1) or "missing")
    assert T.main(["serve"]) == 0 and got["host"] == "127.0.0.1"
    with TestClient(got["app"], **LOCAL) as c:
        page = c.get("/reports/1").text
        assert not [t for t in set(threading.enumerate()) - before if t.name == "triage-worker"]
    assert "idle = 30 * 1000" in page
    assert asked == [] and "처리하지 못합니다" not in page and 'action="/model"' not in page   # 모델이 없는 PC 에서도 안내가 끼어들거나 느려지지 않는다


def test_draft_has_no_default(capsys):
    with pytest.raises(SystemExit):
        T.main(["prepare"])
    assert "--draft" in capsys.readouterr().err
