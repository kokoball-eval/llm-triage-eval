"""[모듈] 칸 시험 — 화면이 보여 준 팀과 등록한 팀이 같고, 손대지 않은 모듈을 고친 것으로 세지 않는다(ISSUE-022).

체크박스 값은 브라우저처럼 화면에 놓인 순서로 보낸다. 다른 시험은 모델이 쓴 순서대로 보내고 있어 이 결함을 잡지 못했다.
"""

import json
import re

import pytest
from fastapi.testclient import TestClient

from test_bts import MAPPING, FlakyTracker
from triage_eval.contracts import FIELDS, MODULES, NO_MODULE, split_modules
from triage_service import assign, flow, metrics, review
from triage_service.bts.fake import FakeTracker
from triage_service.contracts import Report
from triage_service.store import Store
from triage_service.web.app import create_app

NET, ART, UI = "네트워크", "그래픽·사운드", "UI·텍스트"   # 체크박스 순서. 예시 설정의 팀은 서버 · 아트 · 클라
UNKNOWN = "매칭 시스템"
FILLED = {"요약": "제목", "분류": "결함", "우선순위": "Major", "재현 정보": "충분", "발생 빈도": "항상", "처리": "개발 배정", "누락 정보 및 권장 조치": "없음"}


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "service.db")


def add(store, module: str | None) -> int:
    """모델이 [모듈]을 module 로 답한 검토 대기 건. None 이면 그 칸이 없다."""
    rid = store.add(Report(track="A", title="제목", body="본문"))
    store.move(rid, flow.TRIAGING)
    store.move(rid, flow.REVIEW, model_fields=FILLED if module is None else {**FILLED, "모듈": module}, routing={"reason": "", "notes": [], "warnings": []})
    return rid


def web(store, tracker=None):
    app = create_app(store, tracker=tracker or FakeTracker(store.path), assign_rules=MAPPING["assign"], sources=[], start_worker=False)
    return TestClient(app, base_url="http://127.0.0.1", follow_redirects=False)


def checked(html: str) -> list[str]:
    """화면에 놓인 순서대로, 체크된 모듈."""
    return re.findall(r'<input type="checkbox" name="모듈" value="([^"]+)" checked', html)


def team(html: str) -> str:
    return re.search(r'name="team".*?규칙대로 — ([^<]+)</option>', html, re.S)[1].strip()


def send(c, rid, picked, **changed):
    return c.post(f"/reports/{rid}/register", data={**FILLED, **changed, "모듈": [m for m in [*MODULES, NO_MODULE] if m in picked]})


@pytest.mark.parametrize("module, final, to", [
    (f"{UI}/{NET}", f"{UI} / {NET}", "클라"),     # 체크박스와 반대 순서
    (f"{UI} / {NET}", f"{UI} / {NET}", "클라"),
    (f"{NET}/{UI}", f"{NET} / {UI}", "서버"),     # 띄어쓰기만 다름
    (f"{NET}, {UI}", f"{NET} / {UI}", "서버"),
    (f"{NET}/{NET}", NET, "서버"),
    (NET, NET, "서버"),
])
def test_untouched_modules_go_to_the_team_on_the_page(store, module, final, to):
    """처음 연 화면, 내 업무 처리 패널, 다른 칸의 입력 오류로 다시 그린 화면, 등록한 결과의 팀이 모두 같다."""
    rid = add(store, module)
    with web(store) as c:
        page = c.get(f"/reports/{rid}").text
        again = send(c, rid, checked(page), 우선순위="")
        panel = c.get(f"/mine?open={rid}").text   # 내 업무 처리 패널
        for html in (page, panel, again.text):   # 칸을 고칠 때 스크립트가 찾아보는 값도 같은 순서·같은 팀이다(app 설계 의도 16)
            d = json.loads(re.search(r"d = (\{.*\});", html)[1])
            assert (list(dict.fromkeys(d["first"])), d["start"]) == (final.split(" / "), to)
        assert again.status_code == 422 and team(page) == team(panel) == team(again.text) == to and f"처음 값: {module}" not in again.text
        assert send(c, rid, checked(again.text)).status_code == 303
    rec = store.get(rid)
    assert (rec["final_fields"]["모듈"], rec["assignment"]["team"], rec["edits"]) == (final, to, [])


@pytest.mark.parametrize("picked, final, to", [
    ([UI], UI, "클라"),
    ([NET], NET, "서버"),
    ([ART], ART, "아트"),
    ([NET, ART, UI], f"{UI} / {NET} / {ART}", "클라"),   # 더한 모듈은 뒤로 가고 첫 모듈은 그대로다
    ([NET, ART], f"{NET} / {ART}", "서버"),
])
def test_changed_modules_are_edits_and_keep_the_rest_in_order(store, picked, final, to):
    rid = add(store, f"{UI}/{NET}")
    with web(store) as c:
        send(c, rid, picked)
    rec = store.get(rid)
    assert (rec["final_fields"]["모듈"], rec["assignment"]["team"]) == (final, to)
    assert rec["edits"] == [{"field": "모듈", "before": f"{UI}/{NET}", "after": final}]


@pytest.mark.parametrize("module, picked", [(f"{NET}/{UNKNOWN}", NET), (UNKNOWN, UI), (f"{NET}/{NO_MODULE}", NET)])
def test_dropping_a_value_that_could_not_be_registered_is_an_edit(store, module, picked):
    rid = add(store, module)
    with web(store) as c:
        assert f"처음 값: {module}" in send(c, rid, [picked], 우선순위="").text
        assert send(c, rid, [picked]).status_code == 303
    assert store.get(rid)["edits"] == [{"field": "모듈", "before": module, "after": picked}]


@pytest.mark.parametrize("module", [f"{UNKNOWN}/{NET}", f"{NET}/{UNKNOWN}", f"{UNKNOWN}/{UI}/{NET}"])
def test_unknown_module_does_not_decide_the_team_on_the_page(store, module):
    """모르는 모듈은 체크박스가 없어 전송되지 않는다. 맨 앞에 있어도 화면의 팀은 등록될 모듈로 정한다."""
    rid = add(store, module)
    with web(store) as c:
        page = c.get(f"/reports/{rid}").text
        send(c, rid, checked(page))
    assert team(page) == store.get(rid)["assignment"]["team"] == ("클라" if UI in module else "서버")


def test_later_handover_to_development_uses_the_same_first_module(store):
    """재현을 확인해 개발로 넘길 때의 기본 팀도 확정한 첫 모듈로 정해진다."""
    rid = add(store, f"{UI}/{NET}")
    with web(store) as c:
        send(c, rid, [NET, UI], 처리="등록(재현 대기)")
    rec = store.get(rid)
    assert rec["assignment"]["team"] == "QA" and assign.dev_team(MAPPING["assign"], rec["final_fields"]) == "클라"


@pytest.mark.parametrize("module", ["", None])
def test_empty_draft_uses_the_checkbox_order(store, module):
    """실측의 "직접" 조건(빈 칸)과, 모델 답에서 [모듈]을 읽지 못한 건."""
    rid = add(store, module)
    with web(store) as c:
        assert checked(c.get(f"/reports/{rid}").text) == []
        empty = send(c, rid, [])
        assert empty.status_code == 422 and "처음 값" not in empty.text
        send(c, rid, [UI, NET])
    assert store.get(rid)["final_fields"]["모듈"] == f"{NET} / {UI}"
    assert store.get(rid)["edits"] == [{"field": "모듈", "before": module, "after": f"{NET} / {UI}"}]


@pytest.mark.parametrize("first", [None, {}, {"모듈": None}, {"모듈": ""}])
def test_unreadable_answer_is_read_as_no_module(monkeypatch, first):
    """답을 한 칸도 읽지 못한 건. split_modules 에는 늘 글자를 넘긴다(None 을 받아 주는지에 기대지 않는다)."""
    def strict(value):
        assert isinstance(value, str)
        return split_modules(value)
    monkeypatch.setattr(review, "split_modules", strict)
    rec = {"model_fields": first, "final_fields": None, "edits": None}
    assert review.modules(rec, []) == "" and review.modules(rec, [NET, UI]) == f"{NET} / {UI}"
    for values in ({}, {"모듈": None}, {"모듈": ""}):
        assert "모듈" not in [e["field"] for e in review.edits(rec, values)]
    assert review.edits(rec, {"모듈": NET})[-1] == {"field": "모듈", "before": (first or {}).get("모듈"), "after": NET}


def test_order_survives_a_failed_registration(store):
    rid, tracker = add(store, f"{UI}/{NET}"), FlakyTracker(store.path)
    with web(store, tracker) as c:
        send(c, rid, [NET, ART, UI])
        assert store.get(rid)["state"] == flow.FAILED
        c.post(f"/reports/{rid}/back-to-review")
        page = c.get(f"/reports/{rid}").text
        assert team(page) == "클라" and checked(page) == [NET, ART, UI] and f"처음 값: {UI}/{NET}" in page   # 하나를 더했으므로 고친 칸이다
        tracker.down = False
        send(c, rid, checked(page))
    rec = store.get(rid)
    assert (rec["state"], rec["final_fields"]["모듈"], rec["assignment"]["team"]) == (flow.REGISTERED, f"{UI} / {NET} / {ART}", "클라")


def test_record_that_failed_before_the_update_keeps_the_team_on_the_page(store):
    """업데이트 전에 순서가 바뀐 채 등록에 실패한 건은 화면이 확정 값의 순서로 팀을 보인다. 모델의 순서로 되돌리면 화면과 또 달라진다."""
    rid, old = add(store, f"{UI}/{NET}"), {**FILLED, "모듈": f"{NET} / {UI}"}
    store.move(rid, flow.FAILED, final_fields=old, failed_step="등록", edits=[{"field": "모듈", "before": f"{UI}/{NET}", "after": old["모듈"]}])
    with web(store) as c:
        c.post(f"/reports/{rid}/back-to-review")
        page = c.get(f"/reports/{rid}").text
        assert team(page) == "서버" and "처음 값: " not in page
        send(c, rid, checked(page))
    rec = store.get(rid)
    assert (rec["final_fields"]["모듈"], rec["assignment"]["team"], rec["edits"]) == (old["모듈"], "서버", [])


def test_member_on_the_page_can_be_chosen(store):
    """화면이 보여 준 팀의 구성원을 고르면 "그 팀 구성원이 아닙니다"로 막히지 않는다."""
    rid = add(store, f"{UI}/{NET}")
    with web(store) as c:
        page = c.get(f"/reports/{rid}").text
        member = re.search(r'<option value="([^"]+)" ?>[^<]*\(미해결', page)[1]
        assert send(c, rid, checked(page), member=member).status_code == 303
    assert (store.get(rid)["assignment"]["team"], store.get(rid)["assignment"]["member"]["id"]) == ("클라", member)


def test_past_records_are_not_rewritten(store):
    """전에 등록한 건의 고친 기록은 새 기준으로 다시 세지 않는다. 서버를 다시 켜고 화면을 열어도 그대로다."""
    rid, old = add(store, f"{UI}/{NET}"), [{"field": "모듈", "before": f"{UI}/{NET}", "after": f"{NET} / {UI}"}]
    store.move(rid, flow.REGISTERED, final_fields={**FILLED, "모듈": f"{NET} / {UI}"}, edits=old)
    again = Store(store.path)
    with web(again) as c:
        assert c.get(f"/reports/{rid}").status_code == 200
    assert again.get(rid)["edits"] == old and again.get(rid)["final_fields"]["모듈"] == f"{NET} / {UI}"
    assert metrics.compute(again.list(), again.history(), "all")["edited_by_field"]["모듈"]["n"] == 1
