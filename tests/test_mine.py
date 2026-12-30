"""내 담당 화면 시험 (S5-5b) — sync.mine 의 분류·병목 계산과 /mine 화면, 동기화가 기억하는 "나".

실제 BTS 는 부르지 않는다(가짜 BTS).
"""

from datetime import datetime
from types import SimpleNamespace

from test_milestone import RULES, fake, register, store, web   # noqa: F401 — store 는 픽스처
from triage_service import store as store_mod, sync
from triage_service.contracts import CHECK, CLOSED, IN_DEV, QA_REVIEW, RESOLVE, Member

ME = Member("u1", "김하루")
AT = datetime.fromisoformat("2026-11-25T12:00:00").astimezone()


def tk(key, status, assignee="", updated="2026-11-25T11:00:00", team=""):
    return {"key": key, "title": f"제목 {key}", "status": status, "assignee": assignee, "updated": updated, "team": team}


def rec(rid, key, status, assignee="", owner=None, updated="2026-11-25T11:00:00"):
    return {"id": rid, "ticket_key": key, "report": SimpleNamespace(title=f"리포트 {key}"), "assignment": {"team": "QA", "qa_owner": owner},
            "bts": {"status": status, "assignee": assignee, "updated": updated, "synced_at": updated}}


def test_mine_classifies_turn_and_handed():
    me = {"id": "u1", "name": "김하루"}
    records = [rec(1, "A", QA_REVIEW, "김하루"),                      # 내 차례: QA Review 담당자가 나
               rec(2, "B", QA_REVIEW, "박가온"),                     # 남의 차례
               rec(3, "C", RESOLVE, "서버담당", owner=me),            # 내 차례: 개발에 갔다 돌아온 건은 QA 담당이 나
               rec(4, "D", RESOLVE, "김하루", owner={"id": "u2", "name": "박가온"}),   # BTS 담당자는 나여도 QA 담당은 남
               rec(5, "E", IN_DEV, "서버담당", owner=me),             # 넘긴 이슈
               rec(6, "F", CHECK, "김하루", owner=me),                 # 넘긴 이슈(보류)
               rec(7, "G", CLOSED, "김하루", owner=me)]                # 끝난 건은 없다
    tickets = [tk("H", RESOLVE, "김하루"),                            # 서비스를 거치지 않음 → BTS 담당자가 나이면 내 차례
               tk("I", IN_DEV, "김하루"),                             # 서비스를 거치지 않은 In Dev 는 넘긴 이슈가 아니다
               tk("A", QA_REVIEW, "김하루", team="서버")]              # 리포트와 같은 키면 리포트 쪽이 이긴다
    m = sync.mine(records, tickets, {}, {}, ME, AT)
    assert [r["key"] for r in m["mine"]] == ["A", "C", "H"] or sorted(r["key"] for r in m["mine"]) == ["A", "C", "H"]
    assert sorted(r["key"] for r in m["handed"]) == ["E", "F"]
    assert {r["key"]: r["title"] for r in m["mine"]}["A"] == "리포트 A" and m["me"] == "김하루"
    assert {r["key"]: r["action"] for r in m["mine"]} == {"A": "repro", "C": "retest", "H": "retest"}   # 화면이 고를 버튼


def test_mine_days_and_bottleneck():
    records = [rec(1, "A", QA_REVIEW, "김하루", updated="2026-11-20T12:00:00"),   # BTS 변경 시각은 5일 전
               rec(2, "B", RESOLVE, "김하루", updated="2026-11-25T00:00:00")]    # 12시간
    changes = {"A": [("2026-11-24T12:00:00", None, QA_REVIEW)]}               # 변화 기록이 있으면 그 시각(1일 전)이 이긴다
    m = sync.mine(records, [], changes, {}, ME, AT)
    a, b = {r["key"]: r for r in m["mine"]}["A"], {r["key"]: r for r in m["mine"]}["B"]
    assert (a["days"], a["late"], b["days"], b["late"]) == (1.0, False, 0.5, False)
    changes = {"A": [("2026-11-22T12:00:00", None, QA_REVIEW)]}                 # 3일 > 기준 2일
    m = sync.mine(records, [], changes, {}, ME, AT)
    assert [r["late"] for r in m["mine"]] == [True, False] and m["mine"][0]["key"] == "A"   # 오래 머문 순, 기준 초과 표시


def test_mine_bad_time_does_not_break():
    m = sync.mine([rec(1, "A", QA_REVIEW, "김하루", updated="")], [], {}, {}, ME, AT)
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
    assert f"open={rid}#drawer" in page and ">확인하고 등록</a>" in page
    assert f'href="/reports/{failed}"' in page and "모델 응답 없음" in page
    for path in ("/", "/mine", "/reports", "/dashboard", "/triage"):   # 접수는 새 리포트 한 곳, 버튼은 어느 화면에서든 메뉴 맨 앞에
        assert client.get(path).text.count('<a class="new" href="/new">') == 1, path
    assert '<a class="new" href="/mine" aria-expanded="true">' in client.get("/new").text   # 열려 있을 때 다시 누르면 닫힌다
    assert 'action="/fetch"' not in page and 'action="/reports"' not in page



def test_web_asks_before_irreversible_buttons_and_enter_never_registers(store):
    """되돌릴 수 없고 코멘트도 필요 없는 버튼에만 물음을 달고, 검토 칸의 Enter 로는 등록되지 않는다 (app 설계 의도 33)."""
    import re
    from test_service import DEV_ITEMS, triaged
    from triage_service import flow
    tracker = fake(store)
    client = web(store, tracker)
    asks = lambda page: {m[1]: "data-ask" in m[0] for m in re.finditer(r'<button[^>]*name="action" value="(\w+)"[^>]*>', page)}
    normal, sign = register(store, tracker), register(store, tracker, 처리="긴급 사인 요청")
    client.post("/qa/sync")
    page = client.get(f"/reports/{sign['id']}").text
    assert asks(page) == {"sign": True, "hold": False, "comment": False} and "(사인 후 개발 전달 말고는 꼭 적어 주세요 ·" in page
    assert "(꼭 적어 주세요 ·" in client.get(f"/reports/{normal['id']}").text              # 재현 확인·보류·코멘트는 모두 필수다(qa 설계 의도 4)
    tracker.set_status(normal["ticket_key"], RESOLVE)
    client.post("/qa/sync")
    page = client.get(f"/reports/{normal['id']}").text
    assert asks(page) == {"pass": True, "fail": False, "hold": False, "comment": False} and f'{normal["ticket_key"]} 이슈를 완료(Closed)로 닫습니다' in page
    assert "(회귀 테스트 통과 말고는 꼭 적어 주세요 ·" in page
    assert " data-keep" not in page.split("<main")[1]
    kept = client.post(f"/reports/{normal['id']}/qa", data={"action": "repro", "comment": "쓰던 말"}).text
    assert " data-keep" in kept.split("<main")[1] and "쓰던 말" in kept          # 거절돼 다시 그린 코멘트도 아직 보내지 않은 내용이다

    rid = triaged(store, DEV_ITEMS[0])
    form = client.get(f"/reports/{rid}").text.split(f'action="/reports/{rid}/register"')[1]
    assert re.search(r"<button[^>]*>", form)[0] == '<button type="submit" disabled hidden>'   # 첫 제출 버튼이 꺼져 있으면 Enter 가 듣지 않는다
    for step, asked in (("트리아지", False), ("등록", True)):
        bad = triaged(store, DEV_ITEMS[1])
        store.move(bad, flow.FAILED, error="x", failed_step=step)
        assert ("확정한 내용이 지워지고" in client.get(f"/reports/{bad}").text) is asked, step


def test_web_lists_show_priority_icon_and_sort_by_it(store):
    """목록 세 곳 모두 우선순위 아이콘을 보이고 높은 순으로 정렬한다. 확인 전 모델 값은 따로 표시한다 (app 설계 의도 32·34)."""
    import re
    from test_service import DEV_ITEMS, triaged
    from triage_service import review
    tracker = fake(store)
    client = web(store, tracker)
    for p in ("Minor", "Critical"):
        rid = triaged(store, DEV_ITEMS[0])
        review.register(store, tracker, rid, {**store.get(rid)["model_fields"], "처리": "등록(재현 대기)", "우선순위": p}, RULES, milestone="0.0.1")
    client.post("/qa/sync")
    shown = lambda path: re.findall(r'class="prio(?! inline)[^"]*"[^>]*title="(\w+)', client.get(path).text.split("<main")[1])
    assert shown("/mine") == ["Minor"]                                   # 다른 한 건은 다른 팀원 담당
    for path in ("/?sort=-prio", "/reports?sort=-prio"):
        assert shown(path) == ["Critical", "Minor"] and shown(path.replace("-prio", "prio")) == ["Minor", "Critical"], path
    assert "확인 전" not in client.get("/reports").text
    triaged(store, DEV_ITEMS[0])
    assert client.get("/reports").text.count('class="prio draft') == 1 and len(shown("/mine")) == 2


def test_web_lists_share_column_names_order_and_look(store):
    """같은 정보는 어느 목록에서나 이름·순서·모양이 같다 (app 설계 의도 36)."""
    import re
    from triage_service.web.app import COLS
    tracker = fake(store)
    client = web(store, tracker)
    register(store, tracker)
    client.post("/qa/sync")
    names, cells = [label for label, _ in COLS.values()], {}
    for path, head in (("/", "<thead>.*?</thead>"), ("/reports", "<thead>.*?</thead>"), ("/mine", '<nav class="irow mine head".*?</nav>')):
        body = client.get(path).text.split("<main")[1]
        shown = [w.strip() for w in re.split(r"<[^>]*>|[▲▼↕]", re.search(head, body, re.S)[0]) if w.strip()]
        assert len(shown) >= 5 and shown == [n for n in names if n in shown], path
        for k, html in re.findall(r'<(?:td|span) class="c-(prio|status|milestone|days|assignee)(?: opt)?">(.*?)</(?:td>|span>(?=<span class="c-|</span>))', re.split(head, body, flags=re.S)[1], re.S):
            cells.setdefault(k, set()).add(html)
    assert {k: len(v) for k, v in cells.items()} == {"prio": 1, "status": 1, "milestone": 1, "days": 1, "assignee": 1}, cells


def test_web_lists_are_split_into_numbered_pages(store, monkeypatch):
    """목록은 정렬한 뒤 페이지로 나누고, 정렬·거르기와 처리 뒤 돌아갈 곳에 페이지가 남는다 (app 설계 의도 37)."""
    import re
    from test_service import DEV_ITEMS, triaged
    from triage_service import config
    from triage_service.web.app import paged
    monkeypatch.setattr(config, "PAGE_SIZE", 2)
    client = web(store, fake(store))
    ids = [triaged(store, DEV_ITEMS[0]) for _ in range(5)]
    rows = lambda path: [int(n) for n in re.findall(r'<td class="c-title"><[^#]*?href="/reports/(\d+)"', client.get(path).text)]
    assert rows("/reports?sort=created") == ids[:2] and rows("/reports?sort=created&page=3") == ids[4:] == rows("/reports?sort=created&page=99")
    page = client.get("/reports?state=검토 대기&sort=created&page=2").text
    assert "전체 5건 중 3–4" in page and '<strong aria-current="page">2</strong>' in page and "&amp;sort=created&amp;page=3" in page
    opened = lambda path: [int(n) for n in dict.fromkeys(re.findall(r"open=(\d+)#drawer", client.get(path).text))]   # 버튼은 접힌 줄과 펼친 내용에 하나씩
    assert len(opened("/mine?tab=review&page=2")) == 2
    last = opened("/mine?tab=review&page=3")[0]
    page = client.get(f"/mine?tab=review&open={last}").text   # 페이지를 적지 않아도 연 건이 있는 페이지를 보인다
    assert '<strong aria-current="page">3</strong>' in page and 'name="back" value="/mine?tab=review&amp;page=3"' in page
    page = client.get("/mine?tab=review&page=2&next=1").text        # 처리 뒤에는 보던 페이지의 첫 건이 열린다
    assert f"<h2>#{opened('/mine?tab=review&page=2')[0]} " in page and '<strong aria-current="page">2</strong>' in page
    assert "class=\"pages\"" not in client.get("/").text           # 한 페이지에 다 들어가면 번호를 그리지 않는다
    part, p = paged(list(range(40)), 10, "/x")
    assert part == [18, 19] and p["show"] == [1, 8, 9, 10, 11, 12, 20] and p["href"][1] == "/x" and p["href"][20] == "/x?page=20"
    assert paged([], 5, "/x")[1]["pages"] == 1


def test_web_report_search(store, monkeypatch):
    """제목·티켓 번호·리포트 번호로 찾고, 거르기·정렬·페이지를 옮겨도 검색어가 남는다 (app 설계 의도 24)."""
    import html
    import re
    from test_service import DEV_ITEMS, triaged
    from triage_service import config
    tracker = fake(store)
    client = web(store, tracker)
    key = register(store, tracker)["ticket_key"]                          # 1번: 등록한 건
    client.post("/qa/sync")
    for _ in range(11):                                                    # 2~12번
        triaged(store, DEV_ITEMS[0])
    monkeypatch.setattr(config, "PAGE_SIZE", 5)
    with store_mod.connect(store.path) as c:
        c.execute("UPDATE reports SET report = json_set(report, '$.title', iif(id = 1, 'Shop 50% <b>할인</b> & 환불', '전투 화면'))")
    get = lambda **q: client.get("/reports", params=q).text.split("<main")[1]
    rows = lambda **q: [int(n) for n in re.findall(r'<td class="c-title"><[^#]*?href="/reports/(\d+)"', get(**q))]
    counts = lambda page: re.findall(r"(접수|검토 대기|등록 완료|재현 필요|완료) (\d+)</", page)
    assert rows(q="shop") == rows(q=" SHOP ") == rows(q="<b>") == rows(q="0% <") == rows(q="& 환") == [1]   # 일부만, 대소문자·앞뒤 빈칸 무시
    assert rows(q=key) == rows(q=key.lower()) == [1] and len(rows(q="")) == 5
    assert rows(q="2") == rows(q="#2") == [2] and rows(q="#12") == [12] and 1 in rows(q="1") and 11 not in rows(q="1")   # 번호는 같을 때만
    page = get(q="<b>")
    assert "<b>" not in page and 'value="&lt;b&gt;"' in page and "‘&lt;b&gt;’</strong> 검색 결과 1건" in page
    page = get(q="전투", state="검토 대기", sort="created")
    assert "검색 결과 11건" in page and dict(counts(page)) == {"접수": "0", "검토 대기": "11", "등록 완료": "0", "재현 필요": "0", "완료": "0"}   # 건수도 찾은 것만
    links = [html.unescape(a) for a in re.findall(r'href="(/reports\?[^"]*)"', page)]
    word = "q=%EC%A0%84%ED%88%AC"
    assert len(links) > 15 and [a for a in links if word not in a] == ["/reports?state=%EA%B2%80%ED%86%A0+%EB%8C%80%EA%B8%B0&sort=created"]   # [검색 지우기]만 검색어를 뺀다
    assert f"/reports?bts=Closed&{word}&sort=created" in links and f"/reports?{word}&sort=created" in links
    assert client.get(next(a for a in links if "page=2" in a)).text.count("전체 11건 중 6–10") == 1
    assert 'name="state" value="검토 대기"' in page and 'name="sort" value="created"' in page and 'name="bts"' not in page   # 다시 찾아도 거르기·정렬이 남는다
    assert 'name="bts" value="QA Review"' in get(q="shop", bts="QA Review") and rows(q="shop", bts="QA Review") == [1] and rows(q="전투", bts="QA Review") == []
    assert "맞는 리포트가 없습니다" in get(q="없는 말") and "검색 결과" not in get(q="  ")


def test_web_my_work_fills_only_urgent_buttons(store):
    """초록으로 채운 버튼은 사인이 필요하거나 Critical 인 건뿐이다. 모델이 제안한 Critical 과 실패한 Critical 도 든다 (app 설계 의도 23)."""
    import re
    from test_service import DEV_ITEMS, triaged
    from triage_service import flow, review
    tracker = fake(store)
    client = web(store, tracker)
    def model(prio, state=flow.REVIEW):
        rid = triaged(store, DEV_ITEMS[0])
        with store_mod.connect(store.path) as c:
            c.execute("UPDATE reports SET model_fields = json_set(model_fields, '$.우선순위', ?) WHERE id = ?", (prio, rid))
        if state == flow.FAILED:
            store.move(rid, state, failed_step="등록", error="x", final_fields=store.get(rid)["model_fields"])
        return rid
    def mine(todo, prio):   # 등록해서 QA팀장(나)에게 온 건
        rid = triaged(store, DEV_ITEMS[0])
        review.register(store, tracker, rid, {**store.get(rid)["model_fields"], "처리": todo, "우선순위": prio}, RULES, milestone="0.0.1", member="QA팀장")
        return rid
    plain = {mine("등록(재현 대기)", "Major"), model("Major"), model("Major", flow.FAILED)}
    urgent = {mine("긴급 사인 요청", "Major"), mine("등록(재현 대기)", "Critical"), model("Critical"), model("Critical", flow.FAILED)}
    client.post("/qa/sync")
    page = client.get("/mine").text
    shown = lambda cls: {int(n) for n in re.findall(rf'<a class="{cls}" href="[^"]*open=(\d+)#drawer"', page)}
    assert shown("button primary") == urgent and shown("button") == plain


def test_web_next_opens_an_item_on_a_later_page(store, monkeypatch):
    """서비스에서 처리할 수 없는 줄(BTS 에서 직접 만든 이슈)이 첫 페이지를 채워도 다음 건이 열린다 (app 설계 의도 26·37)."""
    from test_service import DEV_ITEMS, triaged
    from triage_service import config
    from triage_service.contracts import BtsState, BtsTicket
    monkeypatch.setattr(config, "PAGE_SIZE", 1)
    tracker = fake(store)
    client = web(store, tracker)
    client.post("/qa/sync")
    store.save_tickets("0.0.1", [BtsTicket("EXT-1", "직접 만든 이슈", BtsState(QA_REVIEW, client.app.state.syncer.me.name, "2026-11-25T11:00:00"), "", "")], "t")
    rid = triaged(store, DEV_ITEMS[2])
    page = client.get("/mine?next=1").text
    assert f"<h2>#{rid} " in page and '<strong aria-current="page">2</strong>' in page


def test_web_progress_bar_names_each_step_in_words(store):
    """진행 막대는 칸 안에 한글 단계와 건수를 적고, 0건인 단계도 보인다 (app 설계 의도 35)."""
    import re
    tracker = fake(store)
    client = web(store, tracker)
    register(store, tracker)
    client.post("/qa/sync")
    for path in ("/", "/mine"):
        bar = client.get(path).text.split('<div class="stack">')[-1].split("</ol>")[0]
        words = [re.sub(r"<[^>]*>", "", li).strip() for li in re.findall(r"<li.*?</span>(?=<small>)", bar, re.S)]
        assert words == ["재현 필요 1", "개발 대응 0", "회귀 테스트 0", "보류 0", "완료 0"] and "<small>QA Review</small>" in bar, path


def test_web_milestone_strip_my_tags_late_mark_and_theme_button(store, monkeypatch):
    """현재 마일스톤 줄은 홈이 아닌 화면에만, 내 이슈·기준 초과는 색 말고 글자로도 알린다 (app 설계 의도 30·31)."""
    from triage_service import config
    tracker = fake(store)
    client = web(store, tracker)
    key = register(store, tracker)["ticket_key"]                      # 담당자가 나
    client.post("/qa/sync")
    pages = {p: client.get(p).text for p in ("/", "/mine", "/reports", "/dashboard", "/triage", "/new")}
    assert [p for p, t in pages.items() if '<a class="ms-strip"' not in t] == ["/"]
    assert all(t.count('<button class="theme" type="button" hidden>') == 1 for t in pages.values())   # 스크립트가 있을 때만 드러난다
    assert '<span class="tag my">내 담당</span>' in pages["/"] and pages["/"].count('class="clock"') == 1   # 안내 문구의 것 하나뿐
    monkeypatch.setitem(config.BOTTLENECK_DAYS, QA_REVIEW, -1)
    assert client.get("/").text.count('class="clock"') == 2
    tracker.set_status(key, RESOLVE)
    store.save_bts({1: {**store.get(1)["bts"], "status": RESOLVE, "assignee": "서버담당"}})   # 개발이 끝나 돌아온 건은 BTS 담당자가 개발자다
    assert '내 차례</span>' in client.get("/reports").text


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
    first = page.split('<h2 id="todo">')[1].split('<details class="item">')[1]
    assert first.split("</summary>")[0].count("#drawer") == 1 == first.split("</summary>")[1].split("상세 화면")[0].count("#drawer")   # 펼친 내용의 맨 아래에도 처리 버튼
    assert '<details class="item">' in page and '<dl class="kv">' in page and key in page and f"#{rid}" in page
    review = client.get("/mine?tab=review").text
    assert f"open={rid}#drawer" in review and key not in review.split('<h2 id="todo">')[1]
    assert "재현 확인하기" in client.get("/mine?tab=repro").text and "이 종류의 처리할 일이 없습니다" in client.get("/mine?tab=retest").text
    assert client.get("/mine?tab=엉뚱").text.count('class="on" aria-current="true"') == 1   # 모르는 값은 전체
    assert '<details class="more section" id="handed">' in page and "내가 넘긴 이슈" in page


def test_handed_shows_steps_and_puts_late_then_recent_first():
    """넘긴 이슈: 진행 과정, 오늘 바뀐 것, 기준 초과 먼저 그다음 최근 바뀐 순 (sync 설계 의도 13)."""
    me = {"id": "u1", "name": "김하루"}
    records = [rec(n, k, s, "서버담당", owner=me) for n, k, s in ((1, "OLD", IN_DEV), (2, "MID", IN_DEV), (3, "HOLD", CHECK), (4, "SENT", IN_DEV), (5, "NONE", IN_DEV))]
    changes = {"OLD": [("2026-11-10T09:00:00", None, QA_REVIEW), ("2026-11-11T09:00:00", QA_REVIEW, IN_DEV)],
               "MID": [("2026-11-23T12:00:00", QA_REVIEW, IN_DEV)],
               "HOLD": [("2026-11-24T09:00:00", QA_REVIEW, IN_DEV), ("2026-11-25T09:00:00", IN_DEV, CHECK)],
               "SENT": [("2026-11-25T11:30:00", QA_REVIEW, IN_DEV)]}
    m = sync.mine(records, [dict(tk("OLD", IN_DEV), sprint="2026-11-26")], changes, {}, ME, AT)
    assert [(r["key"], r["late"], r["fresh"]) for r in m["handed"]] == [("OLD", True, False), ("HOLD", False, True), ("SENT", False, False),
                                                                        ("NONE", False, False), ("MID", False, False)]   # 방금 넘긴 SENT 는 새 소식이 아니다
    rows = {r["key"]: r for r in m["handed"]}
    assert rows["OLD"]["sprint"] == "2026-11-26" and rows["MID"]["sprint"] == ""
    assert rows["OLD"]["steps"] == [("2026-11-10T09:00:00", QA_REVIEW, "done"), ("2026-11-11T09:00:00", IN_DEV, "now"), ("", RESOLVE, "next"), ("", CLOSED, "next")]
    assert [s for _, s, _ in rows["HOLD"]["steps"]] == [IN_DEV, CHECK, IN_DEV, RESOLVE, CLOSED]
    assert rows["NONE"]["steps"][0] == ("", IN_DEV, "now")            # 변화 기록이 없으면 지금 단계부터


def test_web_handed_steps_keep_the_name_of_an_unknown_status(store):
    """BTS 워크플로에 다섯 상태 밖의 이름이 있으면 진행 과정에 그 이름을 그대로 보인다."""
    tracker = fake(store)
    client = web(store, tracker)
    key = register(store, tracker)["ticket_key"]
    for status in ("할 일", IN_DEV):
        client.post("/qa/sync")
        tracker.set_status(key, status)
    client.post("/qa/sync")
    assert "할 일</span></li>" in client.get("/mine").text


def test_web_handed_is_folded_above_todo_with_its_progress(store, monkeypatch):
    """넘긴 이슈는 할 일 위에 접혀 있고, 접힌 줄에 건수가, 펼친 줄에 진행 과정이 있다 (app 설계 의도 25)."""
    from triage_service import config
    monkeypatch.setattr(config, "PAGE_SIZE", 1)
    tracker = fake(store)
    client = web(store, tracker)
    recs = [register(store, tracker) for _ in range(4)]               # QA 둘에게 번갈아 배정된다
    keys = [r["ticket_key"] for r in recs if r["assignment"]["qa_owner"]["name"] == recs[0]["assignment"]["qa_owner"]["name"]]
    client.post("/qa/sync")
    store.save_milestones(tracker.versions(), "t")
    for k in keys:
        tracker.set_status(k, IN_DEV)
    client.post("/qa/sync")
    tracker.set_status(keys[0], CHECK)
    client.post("/qa/sync")
    page = client.get("/mine").text
    assert '<details class="more section" id="handed">' in page and page.index('id="handed"') < page.index('id="todo"')
    assert "개발 대응 1</span>" in page and "보류 1</span>" in page
    assert '<ol class="track" aria-label="진행 과정">' in page and "(내 차례)" in page and "일째" in page
    second = client.get("/mine?handed=2").text                        # 페이지를 넘기면 펼친 채로 열린다
    assert '<details class="more section" id="handed" open>' in second and "/mine?handed=1#handed" in second


def test_ordered_directions_unknown_and_missing_values():
    """정렬: 오름차순·내림차순, 모르는 칸은 받은 순서, 값이 없는 줄은 늘 맨 뒤 (app 설계 의도 32)."""
    from triage_service.web.app import ordered
    rows, keys = [{"d": 2}, {"d": None}, {"d": 0}, {"d": 5}], {"d": lambda r: r["d"]}
    assert [r["d"] for r in ordered(rows, "d", keys)[0]] == [0, 2, 5, None]
    assert [r["d"] for r in ordered(rows, "-d", keys)[0]] == [5, 2, 0, None]
    assert ordered(rows, "--d", keys) == (rows, "") and ordered(rows, "x&y", keys) == (rows, "")


def test_web_mine_sort_carries_to_links_and_next(store):
    """고른 순서는 목록·탭·패널 링크에 남고, 처리 뒤 열리는 다음 건도 보이는 순서의 첫 건이다 (app 설계 의도 26·32)."""
    import re
    from test_service import DEV_ITEMS, triaged
    client = web(store, fake(store))
    first, second = (triaged(store, i) for i in sorted(DEV_ITEMS[:2], key=lambda i: i["input"]["title"]))   # 제목 순
    order = lambda page: [int(n) for n in dict.fromkeys(re.findall(r"open=(\d+)#drawer", page))]
    assert order(client.get("/mine?tab=review&sort=title").text) == [first, second]
    page = client.get("/mine?tab=review&sort=-title").text
    assert order(page) == [second, first] and "/mine?tab=failed&amp;sort=-title" in page
    assert f'id="drawer"' in client.get("/mine?tab=review&sort=title&next=1").text
    for sort, rid in (("title", first), ("-title", second)):
        assert f"<h2>#{rid} " in client.get(f"/mine?tab=review&sort={sort}&next=1").text
    assert "sort=엉뚱" not in client.get("/mine?sort=엉뚱").text
    for path in ("/reports?sort=title", "/reports?bts=Closed&sort=-created", "/?sort=-days"):
        assert client.get(path).status_code == 200, path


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
    assert '<aside class="drawer slide" id="drawer"' in page and f'action="/reports/{a}/register"' in page   # 처음 열 때만 밀려 나온다(app 설계 의도 38)
    assert '<input type="hidden" name="back" value="/mine?tab=review">' in page and '<main class="wide">' in page
    assert 'http-equiv="refresh"' not in page                          # 패널을 연 동안은 자동 새로 고침 없음(쓰던 값 보호)
    bad = client.post(f"/reports/{rid}/qa", data={"action": "repro", "comment": "", "back": "/mine?tab=repro"})
    assert bad.status_code == 422 and '<aside class="drawer" id="drawer"' in bad.text and "처리할 수 없습니다" in bad.text   # 코멘트 빠짐 → 패널에 다시
    assert bad.text.count('aria-current="page">') == 1 and "<span>내 업무</span>" in bad.text.split('aria-current="page">')[1].split("</a>")[0]   # 메뉴도 내 업무 그대로
    done = client.post(f"/reports/{rid}/qa", data={"action": "repro", "comment": "재현 3/3", "back": "/mine?tab=repro"}, follow_redirects=False)
    assert done.headers["location"] == f"/mine?tab=repro&next=1&done=qa&on={rid}#drawer"
    form = {k: v for k, v in store.get(a)["model_fields"].items() if k != "모듈"} | {"back": "/mine?tab=review"}
    gone = client.post(f"/reports/{a}/discard", data=form, follow_redirects=False)
    assert gone.headers["location"] == f"/mine?tab=review&next=1&done=discard&on={a}#drawer"
    assert f'action="/reports/{b}/register"' in client.get(gone.headers["location"]).text   # 다음 검토 대기 건이 열린다
    evil = client.post(f"/reports/{b}/discard", data={"back": "https://evil.example/mine"}, follow_redirects=False)
    assert evil.headers["location"] == f"/reports/{b}?done=discard"    # 내 업무 밖 주소는 받지 않는다


def test_web_tells_what_was_just_finished(store, monkeypatch):
    """처리를 마치면 티켓 번호와 담당자를 알린다. 문장은 저장된 값으로 만들고, 저장된 상태가 그 동작과 맞지 않으면 보이지 않는다 (app 설계 의도 42)."""
    import re
    from test_service import DEV_ITEMS, triaged
    from triage_service import flow
    tracker = fake(store)
    client = web(store, tracker)
    notice = lambda page: " ".join(re.sub(r"<[^>]+>", " ", m[1]).split()) if (m := re.search(r'<div class="finished[^>]*>(.*?)</div>', page, re.S)) else ""
    send = lambda rid, what, **data: client.post(f"/reports/{rid}/{what}", data=data).text   # 돌아간 화면까지 따라간다
    confirmed = lambda rid: {**store.get(rid)["model_fields"], "처리": "등록(재현 대기)", "milestone": "0.0.1"}
    a, b, c = (triaged(store, DEV_ITEMS[i]) for i in range(3))

    page = send(a, "register", **confirmed(a), back="/mine?tab=review")
    key, who = store.get(a)["ticket_key"], store.get(a)["assignment"]["member"]["name"]
    assert notice(page).startswith(f"{key} 등록했습니다 {store.get(a)['report'].title}") and f"담당자 {who} {key} 열기" in notice(page)
    assert f'action="/reports/{c}/register"' in page.split('id="drawer"')[1] and 'class="finished' in page.split('id="drawer"')[1]   # 다음 건이 열린 패널 안에 있다
    page = send(a, "qa", action="repro", comment="재현 3/3")
    assert notice(page).startswith(f"{key} [재현 확인] 처리했습니다") and f"지금 개발 대응(In Dev) · BTS에서 읽은 담당자 {tracker.snapshot([key])[key].assignee} {key} 열기" in notice(page)

    monkeypatch.setattr(tracker, "create", lambda issue: (_ for _ in ()).throw(RuntimeError("BTS 꺼짐")))
    page = send(b, "register", **confirmed(b), back="/mine?tab=review")
    assert f"#{b} BTS에 등록하지 못했습니다" in notice(page) and "BTS 꺼짐" in notice(page) and 'class="finished bad"' in page   # 다음 건이 열려도 실패를 지나치지 않는다
    assert notice(client.get(f"/reports/{b}?done=register").text) == ""                            # 상세 화면은 실패 상자가 이미 알린다
    again = client.get(f"/mine?open={b}&done=register&on={b}").text                                  # 그 건이 그대로 다시 열려도 같다
    assert "BTS 꺼짐" in again.split('id="drawer"')[1] and notice(again) == ""
    assert f"#{b} 검토로 되돌렸습니다" in notice(send(b, "back-to-review", back="/mine?tab=failed"))
    store.move(b, flow.FAILED, error="x", failed_step="트리아지")
    assert f"#{b} 처음부터 다시 트리아지합니다" in notice(send(b, "retry", back="/mine?tab=failed"))

    page = send(c, "discard", back="/mine?tab=review")
    assert f"#{c} 폐기했습니다" in notice(page) and "BTS에는 등록하지 않았습니다" in notice(page) and 'id="drawer"' not in page   # 남은 건이 없으면 목록 위에
    assert 'searchParams.delete("done")' in page and "history.replaceState(" in page                  # 새로 고침하면 다시 뜨지 않는다
    assert 'name="back" value="/mine?tab=review&amp;next=1"' in page                               # 동기화하고 돌아와도 다시 뜨지 않는다
    with client.app.state.syncer.lock:                                                              # 동기화가 도는 동안
        assert 'http-equiv="refresh"' in client.get("/mine").text and 'http-equiv="refresh"' not in client.get(f"/mine?done=discard&on={c}").text   # 읽기 전에 사라지지 않는다
    for path in (f"/mine?done=register&on={c}", f"/mine?done=qa&on={c}", f"/mine?done=discard&on={a}", "/mine?done=register&on=999", f"/mine?done=x&on={a}", f"/reports/{a}?done=back"):
        assert notice(client.get(path).text) == "", path


def test_screens_call_statuses_by_work_and_never_say_eight_fields(store):
    """BTS 상태는 한글 이름과 함께만 나오고, "8칸"과 모든 건이 같은 라우팅 이유는 화면에 없다. 동작 이름과 BTS 코멘트는 그대로다 (contracts 설계 의도 11)."""
    import re
    from test_service import DEV_ITEMS, triaged
    from triage_service import flow, qa, routing
    from triage_service.contracts import STATUS_STEP, STATUSES, status_name
    tracker = fake(store)
    client = web(store, tracker)
    review, failed = triaged(store, DEV_ITEMS[0]), triaged(store, DEV_ITEMS[1])
    store.move(failed, flow.FAILED, error="x", failed_step="등록")
    at = {s: register(store, tracker) for s in (QA_REVIEW, CLOSED, IN_DEV, RESOLVE, CHECK)}             # QA 둘에게 번갈아 배정돼 내가 넘긴 이슈도 생긴다
    direct = register(store, tracker, 처리="개발 배정")                                               # QA 담당이 없어 동기화가 넘긴다
    assert qa.act(store, tracker, at[IN_DEV]["id"], "repro", "3/3")["ok"]
    for s, r in at.items():
        tracker.set_status(r["ticket_key"], s)
    tracker.set_status(direct["ticket_key"], RESOLVE)
    client.post("/qa/sync")
    page = client.get("/mine").text
    assert "개발이 고쳐 회귀 테스트(Resolve)로 넘기면" in page and "회귀 테스트(Resolve)로 넘어온 개발 배정 건을" in page

    names = "|".join(STATUSES)
    for path in ("/", "/mine", "/mine?tab=repro", f"/mine?open={review}", f"/mine?open={at[QA_REVIEW]['id']}", f"/mine?open={failed}", "/reports", "/dashboard", "/triage",
                 f"/reports/{review}", f"/reports/{failed}", *(f"/reports/{r['id']}?done=qa" for r in at.values())):
        page = client.get(path)
        text = re.sub(r"<script.*?</script>", "", page.text.split("</head>")[1], flags=re.S)
        assert page.status_code == 200 and "8칸" not in text and routing.REASON not in text, path
        text = re.sub(r"<[^>]*>", " ", re.sub(rf"<small>({names})</small>|\(({names})\)", "", text))
        assert not re.search(names, text), (path, re.search(rf".{{0,40}}({names}).{{0,40}}", text))
    assert set(STATUS_STEP) == set(STATUSES) and status_name("Reopened") == "Reopened"                    # 다섯 상태 밖의 이름은 그대로

    head = client.get(f"/reports/{at[CHECK]['id']}").text.split("<h1>")[0]
    assert len(re.findall(r'<time datetime="[^"]+T[^"]+" title="[^"T]+">\d+/\d+ \d\d:\d\d</time>', head)) == 3      # 동기화·접수·마지막 변경 시각은 짧게
    page = client.get(f"/mine?tab=repro&open={at[QA_REVIEW]['id']}").text
    assert 'aria-current="true">재현 필요' in page and ">재현 확인 → 개발 대응</button>" in page and ">보류</button>" in page and "재현 확인하기" in page
    assert tracker.get(at[IN_DEV]["ticket_key"])["comments"][0].startswith("[트리아지 서비스 · 재현 확인] 3/3")
