"""AI 모델을 기다리는 동안의 시험 — 접수 유지와 순서, 모든 화면의 안내, [모델 받기] 권한 (보고서/v2.2.0_계획.md §2.5). 모델은 호출하지 않는다.

작업자가 보는 상태(worker.model_state)를 시험이 정한다. 화면이 이 함수를 부르는지는 부르면 실패하는 함수로 바꿔 확인한다. 절약 시간을 재는
화면에 안내가 끼어들지 않는지는 tests/test_timing.py 가 본다.
"""

import re
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from conftest import FakeClient
from test_service import DEV_ITEMS, report_from_item, store   # noqa: F401 — store 는 픽스처
from test_setup import PASSWORD, Pulling, client, finish_pulling, paths   # noqa: F401 — paths 는 픽스처
from triage_eval.config import SERVICE
from triage_service import auth, cli, config, flow, worker
from triage_service.bts import make_tracker
from triage_service.timing import example
from triage_service.web import app as web_app
from triage_service.web import setup_app
from triage_service.web.app import create_app
from triage_service.worker import INTERRUPTED, Download, Worker

HERE, PHONE = "127.0.0.1", "192.168.0.9"   # 서버를 켠 PC, 같은 망의 다른 기기
NONE, OFF, PULLING = "없어 리포트를 처리하지 못합니다", "Ollama 가 꺼져 있어", "AI 모델을 받는 중입니다"


def until(ok, sec: float = 5) -> bool:
    end = time.time() + sec
    while not ok() and time.time() < end:
        time.sleep(0.005)
    return ok()


@pytest.fixture
def ollama(monkeypatch):
    """작업자가 보는 Ollama. state 를 바꾸면 다음 확인부터 그렇게 보인다. seen 은 확인한 횟수, slept 는 확인 사이에 쉰 초."""
    o = SimpleNamespace(state="missing", seen=0, slept=set(), workers=[])

    def look() -> str:
        o.seen += 1
        return o.state

    def sleep(sec) -> None:
        o.slept.add(sec)
        time.sleep(0.002)

    def start(store, client_factory) -> Worker:
        o.workers.append(Worker(store, client_factory=client_factory))
        o.workers[-1].start()
        return o.workers[-1]
    o.start = start
    monkeypatch.setattr(worker, "model_state", look)
    monkeypatch.setattr(worker, "time", SimpleNamespace(sleep=sleep))
    yield o
    o.state = "ready"   # 기다리는 스레드가 다음 시험까지 남아 실제 Ollama 를 보지 않게 풀어 준다
    assert until(lambda: all(w.model == "ready" for w in o.workers))


class Order(FakeClient):
    """어느 건을 어떤 모델로 물었는지 순서대로 남기는 가짜 모델. down 이면 연결이 끊긴다."""
    down = False

    def __init__(self):
        super().__init__()
        self.models, self.order = set(), []

    def generate(self, model, prompt, *a, **kw):
        if self.down:
            raise ConnectionError("Ollama 에 연결할 수 없음")
        self.models.add(model)
        n = next(i for i, item in enumerate(DEV_ITEMS) if f"[제목] {item['input']['title']}\n" in prompt)
        self.order += [n] if self.order[-1:] != [n] else []
        return super().generate(model, prompt, *a, **kw)


def add(store, *numbers) -> list[int]:
    return [store.add(report_from_item(DEV_ITEMS[n])) for n in numbers]


def states(store, rids) -> list[str]:
    return [store.get(r)["state"] for r in rids]


# ── 접수로 기다렸다가 순서대로 ─────────────────────────────────

def test_reports_wait_and_then_run_in_order(store, ollama):
    """모델이 없거나 Ollama 가 꺼져 있으면 접수로 남고, 준비되면 사람이 누르지 않아도 들어온 순서대로 처리한다."""
    model = Order()
    rids = add(store, 0, 1)                                                    # 서버를 켜기 전부터 기다리던 두 건
    w = ollama.start(store, lambda: model)
    rids += add(store, 2)
    w.submit(rids[2])                                                          # 기다리는 동안 새로 들어온 건
    for state in ("missing", "off", "missing"):
        ollama.state = state
        assert until(lambda: w.model == state)
        now = ollama.seen
        assert until(lambda: ollama.seen > now + 3) and states(store, rids) == [flow.RECEIVED] * 3 and model.order == []
    ollama.state = "ready"
    assert until(lambda: states(store, rids) == [flow.REVIEW] * 3) and model.order == [0, 1, 2]
    assert model.models == {SERVICE["model"]} and w.model == "ready"
    assert ollama.slept == {config.MODEL_CHECK_SEC} == {10}


def test_after_one_check_a_lost_connection_is_a_failure(store, ollama):
    """한 번 확인한 뒤에는 설치 목록을 다시 보지 않는다. 그 뒤에 꺼지면 실패로 남고, 다시 켠 뒤 [다시 시도]로 처리한다."""
    ollama.state, model = "ready", Order()
    w = ollama.start(store, lambda: model)
    assert until(lambda: w.model == "ready")
    ollama.state, model.down = "off", True
    rid, = add(store, 0)
    w.submit(rid)
    assert until(lambda: states(store, [rid]) == [flow.FAILED]) and "Ollama 에 연결할 수 없음" in store.get(rid)["error"]
    page = site(store, w).get(f"/reports/{rid}").text
    assert f'action="/reports/{rid}/retry"' in page and OFF not in page
    model.down = False
    site(store, w).post(f"/reports/{rid}/retry")
    assert until(lambda: states(store, [rid]) == [flow.REVIEW]) and ollama.seen == 1


def test_restart_while_waiting_keeps_the_order(store, ollama):
    """기다리다 서버를 껐다 켜도 처리하던 건만 실패이고, 기다리던 건은 순서대로 줄을 다시 서서 기다린다 (worker 설계 의도 4)."""
    model, rids = Order(), add(store, 0, 1, 2)
    store.move(rids[0], flow.TRIAGING)
    ollama.start(store, lambda: model)
    assert until(lambda: ollama.seen > 3) and states(store, rids) == [flow.FAILED, flow.RECEIVED, flow.RECEIVED] and store.get(rids[0])["error"] == INTERRUPTED
    ollama.state = "ready"
    assert until(lambda: states(store, rids[1:]) == [flow.REVIEW] * 2) and model.order == [1, 2]


def test_button_downloads_and_the_waiting_report_goes_on(store, ollama, monkeypatch):
    """[모델 받기] → 받는 중 안내 → 다 받으면 기다리던 건이 저절로 처리된다. 두 번 눌러도 하나만 받고, 누른 화면으로 돌아온다."""
    pulling = Pulling()
    monkeypatch.setattr(web_app, "DOWNLOAD", Download(lambda: pulling))
    rid, = add(store, 0)
    w = ollama.start(store, Order)
    assert until(lambda: w.model == "missing")
    c = site(store, w)
    back = re.search(r'action="/model".*?name="back" value="([^"]*)"', c.get(f"/reports/{rid}").text)[1]
    for _ in range(2):
        r = c.post("/model", data={"back": back}, follow_redirects=False)
        assert (r.status_code, r.headers["location"]) == (303, f"/reports/{rid}")
    assert pulling.halfway.wait(5) and pulling.asked == [(SERVICE["model"], True)]
    page = c.get("/reports").text
    assert f"{PULLING}(25%)" in page and 'action="/model"' not in page and NONE not in page
    finish_pulling(pulling)
    page = c.get("/reports").text                                              # 다 받았지만 작업자가 아직 다시 보지 않은 10초
    assert w.model == "missing" and f"{PULLING}(100%)" in page and 'action="/model"' not in page and NONE not in page
    ollama.state = "ready"
    assert until(lambda: states(store, [rid]) == [flow.REVIEW])
    assert not any(said in c.get("/reports").text for said in (NONE, OFF, PULLING))
    assert c.post("/model", data={"back": "https://evil.example/"}, follow_redirects=False).headers["location"] == "/"
    assert len(pulling.asked) == 1                                             # 옛 화면에 남은 버튼을 눌러도 이미 있는 모델을 다시 받지 않는다


# ── 화면 안내 ────────────────────────────────────────────────

def site(store, w, host: str = HERE, login=None, **kw) -> TestClient:
    """작업자를 켜지 않은 작업 화면. BTS 는 가짜다."""
    app = create_app(store, w, make_tracker(example(), store), start_worker=False, sources=[],
                     assign_rules=example()["assign"], login=login, **kw)
    return client(app, host)


def waiting(store, state) -> Worker:
    w = Worker(store, client_factory=FakeClient)
    w.model = state
    return w


@pytest.fixture
def asked(monkeypatch):
    """화면이 Ollama 에 물으면 실패한다. 답하지 않는 Ollama 라면 요청마다 3초씩 멈추기 때문이다."""
    for module in (worker, setup_app):
        monkeypatch.setattr(module, "model_state", lambda: pytest.fail("화면이 Ollama 에 물었다"))


@pytest.mark.parametrize("state, said", [("missing", NONE), ("off", OFF), ("ready", None), (None, None)])
def test_every_screen_shows_the_notice_without_asking_ollama(store, asked, state, said):
    rid, = add(store, 0)
    c = site(store, waiting(store, state))
    for path in ("/", "/mine", "/new", "/reports", f"/reports/{rid}", "/dashboard", "/triage"):
        page = c.get(path)
        assert page.status_code == 200 and [s for s in (NONE, OFF, PULLING) if s in page.text] == ([said] if said else []), path
        assert ('action="/model"' in page.text) == (state == "missing"), path     # Ollama 가 꺼져 있으면 받을 수도 없다
        assert (SERVICE["model"] in page.text) == (state == "missing"), path


@pytest.mark.parametrize("state, said, sec", [("missing", "AI 모델을 기다리는 중", 10), ("off", "AI 모델을 기다리는 중", 10), ("ready", "응답 목표 30초 이내", 1), (None, "응답 목표 30초 이내", 1)])
def test_waiting_report_does_not_promise_thirty_seconds(store, asked, state, said, sec):
    rid, = add(store, 0)
    page = site(store, waiting(store, state)).get(f"/reports/{rid}").text
    assert f"({said} · 이 화면은 {sec}초마다 다시 읽습니다)" in page and f'<meta http-equiv="refresh" content="{sec}">' in page
    assert ("응답 목표" in page) == ("기다리는 중" not in page)


# ── [모델 받기] 권한 ─────────────────────────────────────────

WHO = {   # 이름 → (기기, 로그인, 받을 수 있는가)
    "이 PC, 로그인 없음": (HERE, None, True), "이 PC, IPv6": ("::1", None, True), "이 PC, --lan 이고 로그인 전": (HERE, "로그인 전", True),
    "이 PC, 공용 비밀번호": (HERE, "공용", True), "이 PC, 리더": (HERE, "leader", True), "이 PC, 실무자": (HERE, "member", False),
    "다른 기기, 공용 비밀번호": (PHONE, "공용", False), "다른 기기, 리더": (PHONE, "leader", False), "다른 기기, 실무자": (PHONE, "member", False),
}


@pytest.mark.parametrize("name", WHO)
def test_only_the_server_pc_can_download(store, asked, monkeypatch, name):
    """버튼만 숨기지 않고 서버도 막는다. 안내는 누구에게나 보이고, 받기에 실패한 이유는 누를 수 있는 사람에게만 보인다."""
    host, who, allowed = WHO[name]
    started, download = [], Download(lambda: pytest.fail("받으면 안 된다"))
    download.error, download.start = "C:/Users/kim 에 저장할 수 없음", lambda: started.append(1)
    monkeypatch.setattr(web_app, "DOWNLOAD", download)
    person = {"공용": auth.SHARED}.get(who) or auth.User("kim", "김", who, "QA팀장")
    login = None if who is None else auth.Login(PASSWORD) if who in ("공용", "로그인 전") else auth.Login(users={"kim": person}, hashes={})
    c = site(store, waiting(store, "missing"), host, login, lan_urls=[("http://192.168.0.23:8000", "phone")] if login else None)
    if who not in (None, "로그인 전"):
        c.cookies.set(auth.COOKIE, login.token(person))
    page = c.get("/reports")
    assert page.status_code == 200 and NONE in page.text
    assert ('action="/model"' in page.text, "C:/Users/kim" in page.text, "서버를 켠 PC 의 http://127.0.0.1:8000 에서" in page.text) == (allowed, allowed, not allowed)
    assert ("리더가 받을 수" in page.text) == (who in ("leader", "member") and not allowed)
    assert c.post("/model", follow_redirects=False).status_code == (303 if allowed else 404) and len(started) == allowed
    assert c.post("/model", headers={"origin": "http://evil.example"}, follow_redirects=False).status_code == 403 and len(started) == allowed


def test_without_login_nobody_reaches_the_button(store, asked, monkeypatch):
    """로그인하지 않은 요청은 로그인 화면으로 가고, 그 화면에는 안내도 실패 이유도 없다."""
    monkeypatch.setattr(web_app, "DOWNLOAD", SimpleNamespace(start=lambda: pytest.fail("받으면 안 된다"), error="이유", running=False, percent=0))
    people = auth.Login(users={"kim": auth.User("kim", "김", "leader", "QA팀장")}, hashes={})
    for host, login in ((PHONE, auth.Login(PASSWORD)), (PHONE, people), (HERE, people)):
        c = site(store, waiting(store, "missing"), host, login)
        assert c.post("/model", follow_redirects=False).headers["location"] == "/login"
        assert NONE not in c.get("/login").text


# ── 실행 창과 첫 실행 화면 ─────────────────────────────────────

@pytest.mark.parametrize("args", [[], ["--lan"]], ids=["평소", "lan"])
@pytest.mark.parametrize("state, pulling, seen, said", [
    ("missing", False, None, f"AI 모델({SERVICE['model']})이 없어"), ("missing", True, None, PULLING), ("off", False, None, OFF), ("ready", False, None, None),
    ("off", False, "missing", OFF), ("off", False, "ready", None),   # 둘러보다 돌아와 넘겨받은 작업자 — 이미 확인했으면 더 기다리지 않는다
])
def test_start_window_says_the_same_and_still_starts(tmp_path, monkeypatch, capsys, state, pulling, seen, said, args):
    monkeypatch.setenv("TRIAGE_BTS_MAPPING", str(config.MAPPING_PATH))
    monkeypatch.setenv("TRIAGE_DEMO_PASSWORD", PASSWORD)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "service.db")
    monkeypatch.setattr(config, "load_env", lambda: None)
    monkeypatch.setattr(cli, "model_state", lambda: state)
    monkeypatch.setattr(cli, "DOWNLOAD", SimpleNamespace(running=pulling))
    monkeypatch.setattr(cli, "run_setup", lambda: True)
    monkeypatch.setattr(cli, "in_use", lambda: False)
    monkeypatch.setattr(cli, "lan_addresses", lambda: [("192.168.0.23", "phone")])
    ran = []
    monkeypatch.setattr(cli.uvicorn, "run", lambda *a, **kw: ran.append(1))
    monkeypatch.setattr(cli.uvicorn, "Server", lambda conf: SimpleNamespace(run=lambda: ran.append(1)))
    assert cli.main(args, seen and waiting(None, seen)) == 0 and ran == [1]
    out = capsys.readouterr().out
    assert ("기다리던 리포트부터 저절로" in out, "[모델 받기]" in out) == (bool(said), state == "missing" and not pulling)
    assert not said or out.index(said) < out.index("작업 페이지: http")


@pytest.mark.parametrize("state", ["missing", "off"])
def test_setup_ends_by_pointing_to_the_notice(paths, monkeypatch, state):   # noqa: F811
    """설정을 마친 화면이 터미널 명령 대신, 로그인하면 보이는 안내를 가리킨다."""
    monkeypatch.setattr(setup_app, "model_state", lambda: state)
    c = client(setup_app.create_setup_app())
    c.post("/setup/start", data={"choice": "later"})
    c.post("/setup/bts", data={"kind": "fake"})
    c.post("/setup/project", data={"key": "FAKE"})
    done = c.post("/setup/finish", data={"key": "FAKE", "id": "lead", "name": "리드", "password": PASSWORD, "password2": PASSWORD}).text
    assert "로그인하면 화면 위쪽에 할 일이 나옵니다" in done and "ollama pull" not in done and NONE not in done
