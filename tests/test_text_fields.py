"""글 두 칸 시험 — 모델이 쓴 요약·누락 정보가 검토 화면과 티켓에 나오지 않는다(보고서/v2.2.0_계획.md §3, 출시 조건 T). 모델은 호출하지 않는다.

conftest 의 가짜 모델은 요약을 원문 제목과 같게 답해 모델 글과 새 글을 구분하지 못한다. 여기서는 표식이 든 글로 답하게 해서(Marked) 찾는다.
v18 기록은 저장소에 없어 이 PC 에서만 돌고, 실패해도 문항 번호나 글이 나오지 않게 건수만 비교한다.
"""

import json
import tomllib
from collections import Counter

import pytest
from fastapi.testclient import TestClient

from conftest import FakeClient
from test_bts import FlakyTracker
from test_service import DEV_ITEMS, report_from_item, store, triaged   # noqa: F401 — store 는 픽스처
from triage_eval import ticket
from triage_eval.config import ROOT, V16_DEV, V18_DEV_MERGED, V220_SWAP_CRITERIA
from triage_eval.contracts import FIELDS, check_format, parse_response, replace_field, split_modules
from triage_eval.ticket import MISSING, NO_TITLE, SUMMARY
from triage_eval.triage import route
from triage_service import assign, flow, metrics, review
from triage_service.bts.fake import FakeTracker
from triage_service.contracts import Report
from triage_service.store import connect
from triage_service.web.app import create_app
from triage_service.worker import Worker

TPL = route.load_ticket()
CRITERIA = tomllib.loads(V220_SWAP_CRITERIA.read_text(encoding="utf-8"))
ASK_A, NONE = "자동 안내: " + " / ".join(TPL["missing"]["track_a"]), "없음"
MARKS = ("모델이쓴요약", "모델이쓴누락정보")
JUDGED = [f for f in FIELDS if f not in (SUMMARY, MISSING)]


# ── 글을 채우는 함수 ─────────────────────────────────────────

@pytest.mark.parametrize("title, body, want", [
    ("결제 오류", "본문", ("결제 오류", "제목", 0)),
    ("🔥 결제  오류\u3000발생 😡", "본문", ("결제 오류 발생", "제목", 2)),        # 전각 공백은 한 칸으로, 빼고 남은 공백은 다시 정리
    ("결제 😡 오류", "본문", ("결제 오류", "제목", 1)),
    ("결제 오류 ❤️ 👨‍👩‍👧", "본문", ("결제 오류", "제목", 4)),                       # 딸린 결합 문자와 이음 문자는 빼되 세지 않는다
    ("결제\u200b오류", "본문", ("결제오류", "제목", 0)),                           # 보이지 않는 문자만 뺐으면 알릴 것이 없다
    ("★결제 오류★", "본문", ("★결제 오류★", "제목", 0)),                          # R7 이 허용하는 기호는 그대로
    ("ㅋㅋ", "본문입니다", ("ㅋㅋ", "제목", 0)),                                   # 자모도 글자로 센다
    ("ㅋ!", "\n !! \n 로그인이\t안 돼요 🔥\n둘째 줄", ("로그인이 안 돼요", "본문 첫 줄", 1)),
    ("😡😡😡", "로그인 오류\n둘째 줄", ("로그인 오류", "본문 첫 줄", 0)),               # 버린 제목에서 뺀 문자는 세지 않는다
    ("\u3164\u3164", "\u115f\u1160\n로그인 오류", ("로그인 오류", "본문 첫 줄", 0)),   # 글자로 분류되지만 빈칸으로 보이는 문자
    ("漢字", "😡\n。", (NO_TITLE, "", 0)),
    ("", "", (NO_TITLE, "", 0)),
])
def test_title(title, body, want):
    assert ticket.title({"title": title, "body": body}, TPL) == want


def test_title_length_comes_from_the_ticket_file():
    body = "가" * 254 + " 나" * 30
    assert ticket.title({"title": "?", "body": body}, TPL)[0] == "가" * 254                # 255자에서 자르고 끝 공백을 뺀다
    assert ticket.title({"title": "결제 오류 발생", "body": ""}, {"summary": {"max_chars": 5}})[0] == "결제 오류"


def test_missing_adds_only_the_no_request_condition():
    assert list(ticket.NO_REQUEST) == CRITERIA["ticket"]["request_text_never"]
    for track in "AB":
        for act in ("긴급 사인 요청", "등록(재현 대기)", "개발 배정", "정보 요청 후 보류", "CS 응대", "폐기"):
            for repro in ("충분", "부족"):
                f = {"처리": act, "재현 정보": repro}
                assert ticket.missing(track, f, TPL) == (NONE if act in ("CS 응대", "폐기") else route.ticket_missing(track, f, TPL)), f


# ── 출시 조건 T 1·2 — 기록 전체에 새 방식을 입힌다 ─────────────────────

def within(text: str, line: str) -> bool:
    """text 의 글자가 모두 line 에 같은 순서로 있는가."""
    left = iter(line)
    return all(c in left for c in text.replace(" ", ""))


def overlay(set_path, logs) -> tuple[Counter, set]:
    """(건수, 원래 형식 실패가 남은 문항). 서비스가 초안을 만드는 함수(review.draft)를 그대로 쓴다."""
    items = {i["id"]: i for i in json.loads(set_path.read_text(encoding="utf-8"))["items"]}
    fixed = {NONE, *(TPL["missing"]["prefix"] + TPL["missing"]["sep"].join(TPL["missing"][k]) for k in ("track_a", "track_b"))}
    n, failed = Counter(), set()
    for path in logs:
        for r in json.loads((ROOT / path).read_text(encoding="utf-8"))["results"]:
            item, model = items[r["item_id"]], parse_response(r["response_text"])
            new = review.draft(report_from_item(item), model, r, TPL, [])
            f, before, after = new["model_fields"], check_format(r["response_text"])["strict_pass"], new["result"]["format"]["strict_pass"]
            lines = [item["input"]["title"], *item["input"]["body"].splitlines()]   # 여러 줄에 흩어진 글자를 이어 맞추지 못하게 한 줄 안에서만 찾는다
            asks = f.get("처리") not in ("CS 응대", "폐기") and (f.get("처리") == "정보 요청 후 보류" or f.get("재현 정보") == "부족")
            n += Counter({"응답": 1, "날조": (f[SUMMARY] != NO_TITLE and not any(within(f[SUMMARY], l) for l in lines)) or f[MISSING] not in fixed,
                          "새 형식 실패": before and not after, "값과 문구가 어긋남": (f[MISSING] != NONE) != asks,
                          "판단 칸이 바뀜": any(f.get(k) != model.get(k) for k in JUDGED), "등록을 막는 글 칸": any(p.startswith((f"[{SUMMARY}]", f"[{MISSING}]")) for p in review.problems(f)),
                          "원래 형식 실패가 남음": not before and not after, "대체 문구": f[SUMMARY] == NO_TITLE})
            if not after:
                failed.add(r["item_id"])
    return n, failed


@pytest.mark.parametrize("key, left", [("current_v16_logs", set()), ("candidate_v16_logs", {"D6-026"})], ids=["지금", "후보"])
def test_v16_records_make_no_invented_or_broken_ticket(key, left):
    """D6-026 의 2응답은 모델이 발생 빈도 칸을 빠뜨려 원래부터 형식 실패다(계획 §3.4). 글 칸을 바꿔도 판단 칸은 고치지 않으므로 그대로 남는다."""
    n, failed = overlay(V16_DEV, CRITERIA["data"][key])
    assert +n == Counter({"응답": 1200, "원래 형식 실패가 남음": 2 if left else 0}) + Counter() and failed == left


@pytest.mark.skipif(not V18_DEV_MERGED.is_file(), reason="v18 개발셋은 저장소에 없음")
@pytest.mark.parametrize("key, left", [("current", 2), ("candidate", 0)], ids=["지금", "후보"])
def test_v18_records_make_no_invented_or_broken_ticket(key, left):
    c = CRITERIA["data"]
    logs = c["candidate_v18_logs"] if key == "candidate" else sorted((ROOT / c["v18_out"]).glob("run_dev_*.json"))
    n = overlay(V18_DEV_MERGED, logs)[0]
    assert +n == Counter({"응답": 720, "원래 형식 실패가 남음": left}) + Counter()


# ── 출시 조건 T 3 — 모델이 쓴 두 칸이 화면과 티켓에 없다 ────────────────────

class Marked(FakeClient):
    """글 두 칸에 표식이 든 글을 쓰는 가짜 모델. fields 로 판단 칸의 답도 정한다."""

    def __init__(self, **fields):
        super().__init__()
        self.fields = {SUMMARY: MARKS[0], MISSING: MARKS[1], **{k.replace("_", " "): v for k, v in fields.items()}}

    def generate(self, model, prompt, options=None, think=None, keep_alive=None, format=None):
        r = super().generate(model, prompt, options, think, keep_alive, format)
        if r and "[Critical 확인 질문]" not in prompt:
            for f, v in self.fields.items():
                r["response"] = replace_field(r["response"], f, v)
        return r


PLAIN = {"처리": "등록(재현 대기)", "재현_정보": "충분", "분류": "결함", "우선순위": "Minor", "모듈": "네트워크"}   # 누락 문구가 "없음"인 답
HOLD = PLAIN | {"처리": "정보 요청 후 보류"}                                                       # 누락 문구가 요청 항목인 답


@pytest.fixture
def tracker(store):
    return FlakyTracker(store.path)   # down 이면 BTS 등록이 실패한다


@pytest.fixture
def web(store, tracker):
    """작업자 스레드를 켜지 않은 실제 등록 화면. 문구는 작업자가 만들어질 때 읽은 것을 쓴다."""
    with TestClient(create_app(store, Worker(store, client_factory=FakeClient), tracker, start_worker=False,
                               allowed_hosts=("testserver",), sources=[])) as c:
        yield c


def old_style(store, item=DEV_ITEMS[0], failed_final: dict | None = None, **fields) -> int:
    """업데이트 전 방식으로 저장한 건: 초안과 형식 검사가 모델 답 그대로다. failed_final 이면 그렇게 고쳐 등록하다 실패한 건."""
    rid = triaged(store, item, Marked(**fields))
    rec = store.get(rid)
    model = parse_response(rec["result"]["response_text"])
    store.rewrite(rid, flow.REVIEW, model_fields=model, routing={"queue": "검토", "reason": "이유"},
                  result={**rec["result"], "format": check_format(rec["result"]["response_text"])})
    if failed_final is not None:
        final = {**model, **failed_final}
        store.move(rid, flow.FAILED, final_fields=final, failed_step="등록", error="BTS 등록 실패", assignment={"team": "", "suggested": ""},
                   edits=[{"field": f, "before": model[f], "after": final[f]} for f in FIELDS if model[f] != final[f]])
    return rid


def form(fields: dict) -> dict:
    return {**{f: fields[f] for f in FIELDS if f != "모듈"}, "모듈": split_modules(fields["모듈"])}


def submit(web, store, rid, **changes):
    """화면에 보인 값에서 changes 만 고쳐 등록한다."""
    rec = store.get(rid)
    return web.post(f"/reports/{rid}/register", data=form({**(rec["final_fields"] or rec["model_fields"]), **changes}))


def failed_once(web, store, tracker, rid, **changes) -> dict:
    """BTS 가 멈춰 등록에 실패하고 [검토로 되돌리기]를 누른 건."""
    tracker.down = True
    submit(web, store, rid, **changes)
    assert store.get(rid)["state"] == flow.FAILED
    web.post(f"/reports/{rid}/back-to-review")
    tracker.down = False
    return store.get(rid)


def edited(rec) -> list[str]:
    return [e["field"] for e in rec["edits"]]


@pytest.mark.parametrize("old", [False, True], ids=["새 건", "업데이트 전 건"])
def test_model_text_is_nowhere_before_and_after_registration(store, web, tracker, old):
    rid = old_style(store, **HOLD) if old else triaged(store, client=Marked(**HOLD))
    if old:
        assert MARKS[0] in web.get(f"/reports/{rid}").text   # 옮기기 전에는 보인다 — 아래 확인이 빈 검사가 아니다
        Worker(store).recover()
    pages = []

    def look(state):
        assert store.get(rid)["state"] == state
        pages.extend(web.get(p) for p in (f"/reports/{rid}", f"/mine?open={rid}", "/mine", "/reports", "/", "/triage", "/dashboard"))

    look(flow.REVIEW)
    pages.append(submit(web, store, rid, 우선순위="엉터리"))                                       # 422 로 다시 그린 상세
    pages.append(web.post(f"/reports/{rid}/register", data=form(store.get(rid)["model_fields"]) | {"우선순위": "엉터리", "back": "/mine"}))   # 처리 패널
    pages.append(web.post(f"/reports/{rid}/back-to-review"))                                      # 409
    assert [p.status_code for p in pages[-3:]] == [422, 422, 409]
    submit(web, store, rid)
    look(flow.FAILED)
    web.post(f"/reports/{rid}/back-to-review")
    look(flow.REVIEW)
    tracker.down = False
    submit(web, store, rid)
    look(flow.REGISTERED)
    rec = store.get(rid)
    pages.append(web.get(rec["ticket_url"]))
    assert all(p.status_code in (200, 409, 422) and not any(m in p.text for m in MARKS) for p in pages)
    assert all(m in rec["result"]["response_text"] for m in MARKS)                                # 모델 답은 DB 에만 남는다
    assert tracker.get(rec["ticket_key"])["fields"] == rec["final_fields"]
    assert (rec["final_fields"][SUMMARY], rec["final_fields"][MISSING], rec["edits"]) == (DEV_ITEMS[0]["input"]["title"], ASK_A, [])


@pytest.mark.parametrize("answer, success", [
    ("죄송합니다. " + " ".join(MARKS), True),                               # 8칸이 아닌 답
    (f"[요약]: {MARKS[0]} [분류]: 결함 [처리]: 폐기 {MARKS[1]}", True),          # 한 줄에 이어 쓴 답
    (f"[요약]: {MARKS[0]}\n[분류]: 결함", False),                             # 모델 호출 실패인데 답 일부가 남은 건
], ids=["파싱 불가", "한 줄", "트리아지 실패"])
def test_log_never_falls_back_to_the_raw_answer(store, web, answer, success):
    """처리 기록은 읽을 수 없는 답에서도 원문을 대신 보여 주지 않는다 (review 설계 의도 15)."""
    rid = store.add(report_from_item(DEV_ITEMS[0]))
    store.move(rid, flow.TRIAGING)
    result = {"success": success, "response_text": answer, "raw_response_text": answer, "elapsed_sec": 1.0}
    if success:
        store.move(rid, flow.REVIEW, **review.draft(store.get(rid)["report"], parse_response(answer), result, TPL, []))
    else:
        store.move(rid, flow.FAILED, result=result, failed_step="트리아지", error="모델 호출 실패: 시간 초과")
    page = web.get(f"/reports/{rid}").text
    assert '<details class="log">' in page and not any(m in page for m in MARKS)
    assert ("빠졌거나 허용 값이 아님" in page) == success and ("트리아지에 실패해" in page) == (not success)


def test_log_shows_what_the_model_chose_before_the_guardrail():
    raw = "\n".join(f"[{f}]: {v}" for f, v in {**PLAIN, "재현 정보": f"충분 {MARKS[1]}", "발생 빈도": "항상"}.items() if f in FIELDS)
    shown = review.judged({"success": True, "raw_response_text": raw, "response_text": raw.replace("등록(재현 대기)", "폐기")})
    assert list(shown) == JUDGED and shown["처리"] == "등록(재현 대기)" and shown["재현 정보"] == "빠졌거나 허용 값이 아님"   # 허용 밖 값에도 모델 글이 섞일 수 있다
    assert review.judged(None) == review.judged({"success": False, "response_text": raw}) == {}


# ── 초안과 검토 화면 ─────────────────────────────────────────

def test_format_box_checks_the_draft_not_the_model_text(store, web):
    """모델 글 칸만 틀린 답은 고칠 것이 없으므로 "고쳐야 등록할 수 있습니다"를 보이지 않는다. 판단 칸이 틀리면 보인다."""
    ok, bad = triaged(store, client=Marked(요약="漢字 要約")), triaged(store, client=Marked(우선순위="아주 급함"))
    assert not check_format(store.get(ok)["result"]["response_text"])["strict_pass"] and store.get(ok)["result"]["format"]["strict_pass"]
    assert "형식을 지키지 못했습니다" not in web.get(f"/reports/{ok}").text
    assert "형식을 지키지 못했습니다" in web.get(f"/reports/{bad}").text


def test_review_form_tells_what_was_filled_in(store, web):
    item = json.loads(json.dumps(DEV_ITEMS[0], ensure_ascii=False))
    item["input"]["title"] += " 😡🔥"
    client = Marked(**PLAIN)
    client.by_title[item["input"]["title"]] = item
    rid = triaged(store, item, client)
    page = web.get(f"/reports/{rid}").text
    assert "제목에서 등록할 수 없는 문자 2개를 뺐습니다. 원문은 티켓 본문에 있습니다" in page and store.get(rid)["routing"]["reason"] not in page   # 이유는 저장만 한다(routing 설계 의도 2)
    assert "그대로 두면 등록할 때" in page and "권장 조치는 자동으로" not in page
    page = web.post(f"/reports/{rid}/register", data=form(store.get(rid)["model_fields"]) | {"처리": assign.URGENT, "우선순위": "엉터리"}).text
    assert "권장 조치는 자동으로 채우지 않습니다" in page and "그대로 두면 등록할 때" in page
    assert "뺐습니다" not in web.get(f"/reports/{triaged(store, client=Marked())}").text


def test_mine_marks_only_the_judged_fields_as_model_values(store, web, tracker):
    rid = triaged(store, client=Marked())
    page = web.get("/mine").text
    summary, after = page.split('<p class="sum">', 1)[1].split("</p>", 1)
    assert summary == DEV_ITEMS[0]["input"]["title"] and after.index("모델 작성 · 확인 전") < after.index('<dl class="kv">')
    failed_once(web, store, tracker, rid)
    assert "모델 작성 · 확인 전" not in web.get("/mine").text                                     # 사람이 한 번 확정한 값이다


def test_quality_page_says_text_rates_changed_meaning(web):
    page = web.get("/triage").text
    assert "[모듈]은 손대지 않아도" in page and "이 세 칸과 위의" in page and "이전 기간과 비교하지 않습니다" in page


def test_long_body_line_registers_within_the_title_limit(store, web, tracker):
    """실제 등록 화면에서도 255자 상한이 지켜진다. 상한은 7-a 문구 파일의 값이고, 어댑터가 자르는 길이와 같다."""
    tracker.down = False
    rid = store.add(Report(track="A", title="ㅋ", body="가나" * 200 + "\n둘째 줄", board="미기재", posted_at="2026-12-27"))
    model = parse_response("\n".join(f"[{f}]: {v}" for f, v in {**PLAIN, "재현 정보": "충분", "발생 빈도": "항상"}.items()))
    store.move(rid, flow.TRIAGING)
    store.move(rid, flow.REVIEW, **review.draft(store.get(rid)["report"], model, {"success": True}, TPL, []))
    submit(web, store, rid)
    sent = tracker.get(store.get(rid)["ticket_key"])["fields"][SUMMARY]
    assert sent == ("가나" * 200)[:255] and TPL["summary"]["max_chars"] == 255


# ── 등록할 때 다시 정하기와 사람 글 보호 ───────────────────────────────

def test_untouched_text_follows_the_confirmed_values(store, web, tracker):
    """건드리지 않은 누락 정보는 확정한 처리로 다시 정하고, 고친 칸으로 세지 않는다. 앞뒤 공백만 다른 것은 건드린 것이 아니다."""
    tracker.down = False
    for changes, want in (({"처리": "정보 요청 후 보류"}, ASK_A), ({"처리": "CS 응대", "재현 정보": "부족"}, NONE),
                          ({"처리": "정보 요청 후 보류", MISSING: f" {NONE} "}, ASK_A)):
        rid = triaged(store, client=Marked(**PLAIN))
        assert store.get(rid)["model_fields"][MISSING] == NONE
        submit(web, store, rid, **changes)
        rec = store.get(rid)
        assert rec["final_fields"][MISSING] == tracker.get(rec["ticket_key"])["fields"][MISSING] == want
        assert edited(rec) == [f for f in FIELDS if f in changes and f != MISSING]


def test_refilled_text_is_not_shown_as_edited_after_a_failed_registration(store, web, tracker):
    """경계 1 — 처리만 바꿔 문구가 다시 정해진 건을 되돌리면 초안과 글이 다르지만, 사람이 고친 칸으로 보이지 않는다."""
    rid = triaged(store, client=Marked(**PLAIN))
    rec = failed_once(web, store, tracker, rid, 처리="정보 요청 후 보류")
    assert rec["final_fields"][MISSING] == ASK_A != rec["model_fields"][MISSING] and edited(rec) == ["처리"]
    for page in (web.get(f"/reports/{rid}").text, web.get(f"/mine?open={rid}").text):
        assert page.count("처음 값:") == 1 and "처음 값: 등록(재현 대기)<" in page
        assert "그대로 두면 등록할 때" in page and "직접 고친 글이라" not in page
    submit(web, store, rid, 처리="등록(재현 대기)")
    assert store.get(rid)["final_fields"][MISSING] == NONE and store.get(rid)["edits"] == []


@pytest.mark.parametrize("wrote, first, second, chance", [
    ("서버 로그 확인", {}, {"처리": "정보 요청 후 보류"}, False),
    (NONE, {"처리": "개발 배정"}, {"처리": "정보 요청 후 보류"}, False),              # 1차에 쓴 글이 그때의 자동 문구와 같아도 2차에 덮지 않는다
    (NONE, {}, {"처리": "개발 배정"}, True),                                    # 2차의 자동 문구와 우연히 같아져도 고친 기록은 남는다
], ids=["다른 글", "1차에 우연히 같음", "2차에 우연히 같음"])
def test_human_text_survives_a_second_registration(store, web, tracker, wrote, first, second, chance):
    """경계 2 — 1차에서 고친 누락 정보를 2차에서 건드리지 않아도 그 글과 고친 기록이 남는다."""
    rid = triaged(store, client=Marked(**HOLD))
    rec = failed_once(web, store, tracker, rid, **first, **{MISSING: wrote})
    assert rec["final_fields"][MISSING] == wrote and MISSING in edited(rec)
    page = web.get(f"/reports/{rid}").text
    assert "직접 고친 글이라 그대로 등록합니다" in page and "그대로 두면 등록할 때" not in page
    submit(web, store, rid, **second)
    rec = store.get(rid)
    assert rec["state"] == flow.REGISTERED and rec["final_fields"][MISSING] == tracker.get(rec["ticket_key"])["fields"][MISSING] == wrote
    assert {"field": MISSING, "before": ASK_A, "after": wrote} in rec["edits"]
    assert (ticket.missing("A", rec["final_fields"], TPL) == wrote) == chance


def test_text_edited_on_a_rejected_form_is_still_human_text(store, web, tracker):
    """입력 오류로 다시 그린 화면도 지금 쓴 값으로 표시를 정하고, 그대로 다시 내면 사람 글로 등록한다."""
    tracker.down = False
    rid = triaged(store, client=Marked(**PLAIN))
    page = submit(web, store, rid, **{MISSING: f" {NONE} ", "우선순위": "엉터리"}).text
    assert "그대로 두면 등록할 때" in page and page.count("처음 값:") == 1                         # 앞뒤 공백만 다르면 고친 것이 아니다
    page = submit(web, store, rid, **{MISSING: "서버 로그 확인", "우선순위": "엉터리"}).text
    assert "직접 고친 글이라" in page and f"처음 값: {NONE}<" in page
    submit(web, store, rid, **{MISSING: "서버 로그 확인", "처리": "정보 요청 후 보류"})
    rec = store.get(rid)
    assert rec["final_fields"][MISSING] == "서버 로그 확인" and edited(rec) == ["처리", MISSING]


# ── 업데이트 전에 처리한 건 ─────────────────────────────────────

def dump(store) -> list:
    with connect(store.path) as c:
        return [[tuple(r) for r in c.execute(f"SELECT * FROM {t} ORDER BY 1")] for t in ("reports", "transitions")]


def test_restart_converts_waiting_reports_once_and_leaves_history(store):
    waiting = old_style(store, 요약="漢字 要約", **{k: v for k, v in HOLD.items() if k != "요약"})
    untouched = old_style(store, failed_final={"처리": "개발 배정"}, **HOLD)
    human = old_style(store, failed_final={SUMMARY: "사람이 쓴 요약", MISSING: "사람이 쓴 글"}, **HOLD)
    returned = old_style(store, failed_final={MISSING: "사람이 쓴 글"}, **HOLD)
    review.back_to_review(store, returned)
    done, dropped = old_style(store, **HOLD), old_style(store, **HOLD)
    review.register(store, FakeTracker(store.path), done, store.get(done)["model_fields"])
    review.discard(store, dropped)
    broken = store.add(report_from_item(DEV_ITEMS[0]))
    store.move(broken, flow.TRIAGING)
    store.move(broken, flow.FAILED, failed_step="트리아지", error="모델 호출 실패")
    with connect(store.path) as c:
        c.execute("UPDATE reports SET updated_at = '2026-12-01T00:00:00'")
    before, kept = dump(store), {i: store.get(i) for i in (done, dropped, broken)}
    assert not store.get(waiting)["result"]["format"]["strict_pass"]

    Worker(store).recover()
    after = dump(store)
    assert after[1] == before[1] and {i: store.get(i) for i in kept} == kept                     # 이력, 등록 완료·폐기·트리아지 실패는 그대로
    title = DEV_ITEMS[0]["input"]["title"]
    for rid in (waiting, untouched, human, returned):
        rec = store.get(rid)
        assert (rec["model_fields"][SUMMARY], rec["model_fields"][MISSING], rec["updated_at"]) == (title, ASK_A, "2026-12-01T00:00:00")
        assert rec["result"]["format"]["strict_pass"] and rec["routing"]["notes"] == [] == rec["routing"]["warnings"]   # 형식 검사와 경고도 새 초안으로 다시 한다
        assert not any(m in json.dumps([rec["model_fields"], rec["final_fields"], rec["edits"]], ensure_ascii=False) for m in MARKS)
    pick = lambda rid: [store.get(rid)["final_fields"][f] for f in (SUMMARY, MISSING)]   # noqa: E731
    assert (pick(untouched), pick(human), pick(returned)) == ([title, NONE], ["사람이 쓴 요약", "사람이 쓴 글"], [title, "사람이 쓴 글"])
    assert store.get(human)["edits"] == [{"field": SUMMARY, "before": title, "after": "사람이 쓴 요약"}, {"field": MISSING, "before": ASK_A, "after": "사람이 쓴 글"}]

    for _ in range(2):                                                                            # 몇 번을 다시 켜도 같다
        Worker(store).recover()
        assert dump(store) == after


def test_restart_keeps_the_edit_record_when_the_new_text_matches(store, web, tracker):
    """경계 2 — 사람이 쓴 글이 새 자동 문구와 같으면 고치기 전·후가 같아지지만, 고친 기록은 남고 2차 등록에서도 덮지 않는다."""
    rid = old_style(store, failed_final={MISSING: NONE}, **PLAIN)
    Worker(store).recover()
    assert store.get(rid)["edits"] == [{"field": MISSING, "before": NONE, "after": NONE}]
    review.back_to_review(store, rid)
    assert "직접 고친 글이라" in web.get(f"/reports/{rid}").text
    tracker.down = False
    submit(web, store, rid, 처리="정보 요청 후 보류")
    rec = store.get(rid)
    assert rec["final_fields"][MISSING] == NONE and edited(rec) == ["처리", MISSING]
    assert metrics.compute(store.list(), store.history(), "all")["edited_by_field"][MISSING]["n"] == 1


def test_rewrite_changes_columns_only_in_the_expected_state(store):
    rid = triaged(store)
    before = dump(store)
    store.rewrite(rid, flow.FAILED, routing={"queue": "다름"})
    assert dump(store) == before
    with pytest.raises(ValueError, match="모르는 칸"):
        store.rewrite(rid, flow.REVIEW, updated_at="2026-12-01")
