"""내 담당 화면 시험 (S5-5b) — sync.mine 의 분류·병목 계산과 /mine 화면, 동기화가 기억하는 "나".

실제 BTS 는 부르지 않는다(가짜 BTS).
"""

from datetime import datetime
from types import SimpleNamespace

from test_milestone import RULES, fake, register, store, web   # noqa: F401 — store 는 픽스처
from triage_service import sync
from triage_service.contracts import CHECK, CLOSED, IN_DEV, QA_REVIEW, RESOLVE, Member

ME = Member("u1", "경민")
AT = datetime.fromisoformat("2026-11-25T12:00:00").astimezone()


def tk(key, status, assignee="", updated="2026-11-25T11:00:00", team=""):
    return {"key": key, "title": f"제목 {key}", "status": status, "assignee": assignee, "updated": updated, "team": team}


def rec(rid, key, status, assignee="", owner=None, updated="2026-11-25T11:00:00"):
    return {"id": rid, "ticket_key": key, "report": SimpleNamespace(title=f"리포트 {key}"), "assignment": {"team": "QA", "qa_owner": owner},
            "bts": {"status": status, "assignee": assignee, "updated": updated, "synced_at": updated}}


def test_mine_classifies_turn_and_handed():
    me = {"id": "u1", "name": "경민"}
    records = [rec(1, "A", QA_REVIEW, "경민"),                      # 내 차례: QA Review 담당자가 나
               rec(2, "B", QA_REVIEW, "박대무"),                     # 남의 차례
               rec(3, "C", RESOLVE, "서버담당", owner=me),            # 내 차례: 개발에 갔다 돌아온 건은 QA 담당이 나
               rec(4, "D", RESOLVE, "경민", owner={"id": "u2", "name": "박대무"}),   # BTS 담당자는 나여도 QA 담당은 남
               rec(5, "E", IN_DEV, "서버담당", owner=me),             # 넘긴 이슈
               rec(6, "F", CHECK, "경민", owner=me),                 # 넘긴 이슈(보류)
               rec(7, "G", CLOSED, "경민", owner=me)]                # 끝난 건은 없다
    tickets = [tk("H", RESOLVE, "경민"),                            # 서비스를 거치지 않음 → BTS 담당자가 나이면 내 차례
               tk("I", IN_DEV, "경민"),                             # 서비스를 거치지 않은 In Dev 는 넘긴 이슈가 아니다
               tk("A", QA_REVIEW, "경민", team="서버")]              # 리포트와 같은 키면 리포트 쪽이 이긴다
    m = sync.mine(records, tickets, {}, {}, ME, AT)
    assert [r["key"] for r in m["mine"]] == ["A", "C", "H"] or sorted(r["key"] for r in m["mine"]) == ["A", "C", "H"]
    assert sorted(r["key"] for r in m["handed"]) == ["E", "F"]
    assert {r["key"]: r["title"] for r in m["mine"]}["A"] == "리포트 A" and m["me"] == "경민"
    assert {r["key"]: r["action"] for r in m["mine"]} == {"A": "repro", "C": "retest", "H": "retest"}   # 화면이 고를 버튼


def test_mine_days_and_bottleneck():
    records = [rec(1, "A", QA_REVIEW, "경민", updated="2026-11-20T12:00:00"),   # BTS 변경 시각은 5일 전
               rec(2, "B", RESOLVE, "경민", updated="2026-11-25T00:00:00")]    # 12시간
    changes = {"A": [("2026-11-24T12:00:00", None, QA_REVIEW)]}               # 변화 기록이 있으면 그 시각(1일 전)이 이긴다
    m = sync.mine(records, [], changes, {}, ME, AT)
    a, b = {r["key"]: r for r in m["mine"]}["A"], {r["key"]: r for r in m["mine"]}["B"]
    assert (a["days"], a["late"], b["days"], b["late"]) == (1.0, False, 0.5, False)
    changes = {"A": [("2026-11-22T12:00:00", None, QA_REVIEW)]}                 # 3일 > 기준 2일
    m = sync.mine(records, [], changes, {}, ME, AT)
    assert [r["late"] for r in m["mine"]] == [True, False] and m["mine"][0]["key"] == "A"   # 오래 머문 순, 기준 초과 표시


def test_mine_bad_time_does_not_break():
    m = sync.mine([rec(1, "A", QA_REVIEW, "경민", updated="")], [], {}, {}, ME, AT)
    assert m["mine"][0]["days"] == 0 and not m["mine"][0]["late"]


def test_syncer_remembers_me(store):
    tracker = fake(store)
    syncer = sync.Syncer(store, tracker, RULES["qa"])
    syncer.now()
    assert syncer.me == Member("QA팀장", "QA팀장")          # 가짜 BTS 의 토큰 주인
    assert sync.Syncer(store, tracker).me is None           # 자동 배정 설정이 없으면 알 수 없다


def test_syncer_me_none_when_not_qa_member(store):
    tracker = fake(store)
    tracker.me = lambda: "누군가"
    syncer = sync.Syncer(store, tracker, RULES["qa"])
    syncer.now()
    assert syncer.me is None


def test_syncer_keeps_old_me_when_read_fails(store):
    tracker = fake(store)
    syncer = sync.Syncer(store, tracker, RULES["qa"])
    syncer.now()

    def boom():
        raise RuntimeError("BTS 끊김")
    tracker.me = boom
    result = syncer.now()
    assert syncer.me is not None and syncer.me_error == "BTS 끊김" and not result["errors"]   # 연결 표시는 건드리지 않는다


def test_web_mine(store):
    tracker = fake(store)
    client = web(store, tracker)
    assert "내 계정을 읽는 중" in client.get("/mine").text              # 동기화 전
    key = register(store, tracker)["ticket_key"]                     # 재현 대기 → QA팀 구성원(미해결이 같으면 첫 사람 = 팀장)
    client.post("/qa/sync")
    page = client.get("/mine").text
    assert "내 업무" in page and key in page and "재현 확인하기" in page and "open=" in page and "#drawer" in page   # 처리 패널(푸시 드로어)을 여는 버튼
    tracker.set_status(key, IN_DEV)
    client.post("/qa/sync")
    page = client.get("/mine").text
    assert "지금 처리할 일이 없습니다" in page and "내가 넘긴 이슈" in page and key in page   # QA 담당은 나라 넘긴 이슈에


def test_web_mine_lists_review_and_failed_reports_and_new_button(store):
    from test_service import DEV_ITEMS, triaged
    from triage_service import flow
    tracker = fake(store)
    client = web(store, tracker)
    rid = triaged(store, DEV_ITEMS[0])                              # 모델이 8칸을 채워 검토 대기
    failed = triaged(store, DEV_ITEMS[1])
    store.move(failed, flow.FAILED, error="모델 응답 없음", failed_step="트리아지")
    page = client.get("/mine").text
    assert f"&amp;open={rid}#drawer" in page and "8칸 확인하고 등록" in page
    assert f'href="/reports/{failed}"' in page and "모델 응답 없음" in page
    assert '<a class="button primary" href="/new">+ 새 리포트</a>' in page   # 접수는 새 리포트 한 곳, 내 업무에는 버튼만
    assert 'action="/fetch"' not in page and 'action="/reports"' not in page



def test_web_mine_tabs_and_expandable_rows(store):
    """할 일 종류별 탭(첫 탭 전체)과 줄 펼치기, 접힌 넘긴 이슈 (app 설계 의도 23)."""
    from test_service import DEV_ITEMS, triaged
    from triage_service import flow
    tracker = fake(store)
    client = web(store, tracker)
    key = register(store, tracker)["ticket_key"]                      # 재현 확인 차례
    rid = triaged(store, DEV_ITEMS[2])                                # 검토 대기
    failed = triaged(store, DEV_ITEMS[3])
    store.move(failed, flow.FAILED, error="모델 응답 없음", failed_step="트리아지")
    client.post("/qa/sync")
    page = client.get("/mine").text
    assert '<a href="/mine?tab=" class="on" aria-current="true">전체 <span class="count">3</span></a>' in page
    assert '<details class="item">' in page and '<dl class="kv">' in page and key in page and f"#{rid}" in page
    review = client.get("/mine?tab=review").text
    assert f"open={rid}#drawer" in review and key not in review.split("</nav>", 1)[1].split('<details class="more section">')[0]
    assert "재현 확인하기" in client.get("/mine?tab=repro").text and "이 종류의 처리할 일이 없습니다" in client.get("/mine?tab=retest").text
    assert client.get("/mine?tab=엉뚱").text.count('class="on" aria-current="true"') == 1   # 모르는 값은 전체
    assert '<details class="more section">' in page and "내가 넘긴 이슈" in page


def test_web_mine_without_rules(store):
    from fastapi.testclient import TestClient
    from test_service import FakeClient
    from triage_service.web.app import create_app
    from triage_service.worker import Worker
    app = create_app(store, Worker(store, client_factory=FakeClient), fake(store), start_worker=False,
                     allowed_hosts=("testserver",), sources=[], assign_rules=None)
    assert "자동 배정 설정" in TestClient(app).get("/mine").text


def test_web_mine_drawer_processes_in_place_and_opens_next(store):
    """내 업무 처리 패널(푸시 드로어): 같은 폼·같은 서버 검사, 오류는 패널에 다시, 끝나면 그 탭의 다음 건 (app 설계 의도 26)."""
    from test_service import DEV_ITEMS, triaged
    tracker = fake(store)
    client = web(store, tracker)
    rid = register(store, tracker)["id"]                              # 재현 확인 차례
    a, b = triaged(store, DEV_ITEMS[2]), triaged(store, DEV_ITEMS[3])   # 검토 대기 두 건
    client.post("/qa/sync")
    page = client.get(f"/mine?tab=review&open={a}").text
    assert '<aside class="drawer" id="drawer"' in page and f'action="/reports/{a}/register"' in page
    assert '<input type="hidden" name="back" value="/mine?tab=review">' in page and '<main class="wide">' in page
    assert 'http-equiv="refresh"' not in page                          # 패널을 연 동안은 자동 새로 고침 없음(쓰던 값 보호)
    bad = client.post(f"/reports/{rid}/qa", data={"action": "repro", "comment": "", "back": "/mine?tab=repro"})
    assert bad.status_code == 422 and '<aside class="drawer"' in bad.text and "처리할 수 없습니다" in bad.text   # 코멘트 빠짐 → 패널에 다시
    done = client.post(f"/reports/{rid}/qa", data={"action": "repro", "comment": "재현 3/3", "back": "/mine?tab=repro"}, follow_redirects=False)
    assert done.headers["location"] == "/mine?tab=repro&next=1#drawer"
    form = {k: v for k, v in store.get(a)["model_fields"].items() if k != "모듈"} | {"back": "/mine?tab=review"}
    gone = client.post(f"/reports/{a}/discard", data=form, follow_redirects=False)
    assert gone.headers["location"] == "/mine?tab=review&next=1#drawer"
    assert f'action="/reports/{b}/register"' in client.get(gone.headers["location"]).text   # 다음 검토 대기 건이 열린다
    evil = client.post(f"/reports/{b}/discard", data={"back": "https://evil.example/mine"}, follow_redirects=False)
    assert evil.headers["location"] == f"/reports/{b}"                 # 내 업무 밖 주소는 받지 않는다
