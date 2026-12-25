"""첫 실행 마법사 시험 (setup.py · web/setup_app.py · cli 설계 의도 8). 가짜 BTS 와 녹화 응답(MockTransport)만 쓴다."""

import json

import httpx2
import pytest
from starlette.testclient import TestClient

from conftest import FakeClient
from test_milestone import fake, store   # noqa: F401 — store 는 픽스처
from triage_service import auth, cli, config, setup
from triage_service.bts import make_tracker, settings
from triage_service.web.app import create_app
from triage_service.web.setup_app import create_setup_app
from triage_service.worker import Worker

TOKEN = "jira-secret-token-123"
PASSWORD = "admin-pass-1234"


@pytest.fixture
def paths(tmp_path, monkeypatch):
    """계정·BTS 설정·.env·DB 를 모두 임시 폴더로. 이 PC 의 실제 설정·토큰이 시험에 끼어들지 않게 한다."""
    monkeypatch.setattr(config, "USERS_PATH", tmp_path / "설정" / "사용자.local.toml")
    monkeypatch.setattr(config, "LOCAL_MAPPING_PATH", tmp_path / "설정" / "bts_매핑.local.toml")
    monkeypatch.setattr(config, "ENV_PATH", tmp_path / ".env")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "service.db")
    for k in ("TRIAGE_BTS_MAPPING", "JIRA_EMAIL", "JIRA_API_TOKEN", "REDMINE_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    return tmp_path


def jira_site(seen=None):
    """Jira 녹화 응답 — 프로젝트 KAN(유형 작업·하위 작업), 다섯 상태, 우선순위 Trivial 없음."""
    statuses = [{"id": str(i), "name": n} for i, n in enumerate(("QA Review", "In Dev", "Resolve", "Check"))]
    statuses.append({"id": "9", "name": "종료", "statusCategory": {"key": "done"}})

    def handle(req):
        if seen is not None:
            seen.append(req)
        body = {"/rest/api/3/myself": {"accountId": "acc-lead"},
                "/rest/api/3/project/search": {"values": [{"key": "KAN", "name": "LLM-Triage",
                                                           "issueTypes": [{"name": "작업"}, {"name": "하위 작업", "subtask": True}]}]},
                "/rest/api/3/project/KAN/statuses": [{"statuses": statuses}],
                "/rest/api/3/priority/search": {"values": [{"name": n, "isDefault": n == "Medium"} for n in ("Critical", "Major", "Medium", "Minor")]},
                }.get(req.url.path)
        return httpx2.Response(200, json=body) if body is not None else httpx2.Response(401, json={"errorMessages": [f"bad {TOKEN}"]})
    return handle


def use_site(monkeypatch, handler):
    monkeypatch.setattr(setup, "make_tracker", lambda loaded, store, http=None: make_tracker(
        loaded, store, httpx2.Client(base_url=loaded["settings"].get("base_url", "https://x"), transport=httpx2.MockTransport(handler))))


def client(app, host="127.0.0.1"):
    return TestClient(app, base_url="http://127.0.0.1:8000", client=(host, 50000))


def test_setup_opens_only_without_accounts_and_only_on_this_pc(paths):
    app = create_setup_app()
    assert client(app).get("/setup").status_code == 200
    assert client(app, "192.168.0.5").get("/setup").status_code == 403   # 같은 망의 다른 기기
    evil = client(app).post("/setup/start", data={"choice": "new"}, headers={"origin": "http://evil.example"})
    assert evil.status_code == 403
    config.USERS_PATH.parent.mkdir(parents=True)
    config.USERS_PATH.write_text("", encoding="utf-8")
    assert client(app).get("/setup").status_code == 404   # 계정 파일이 생기면 다시 열리지 않는다


def test_start_page_introduces_the_service_without_the_work_header(paths):
    page = client(create_setup_app()).get("/setup").text
    assert '<header id="top">' not in page and 'class="setup card"' in page   # 메뉴가 없는 화면 — 머리줄 없이 가운데 카드
    assert "사람이 확인해 BTS 에 등록" in page and "준비물" in page and 'value="skip"' in page
    bts = client(create_setup_app()).post("/setup/start", data={"choice": "new"}).text
    assert '<header id="top">' not in bts and "첫 실행 설정" in bts


def test_fake_flow_creates_leader_linked_to_token_owner(paths):
    done = []
    c = client(create_setup_app(on_done=done.append))
    assert "BTS 종류" in c.post("/setup/start", data={"choice": "new"}).text
    page = c.post("/setup/bts", data={"kind": "fake"}).text
    assert "QA팀장" in page and 'value="FAKE"' in page
    assert "관리자 계정" in c.post("/setup/project", data={"key": "FAKE"}).text
    r = c.post("/setup/finish", data={"id": "lead", "name": "QA 리드", "password": PASSWORD, "password2": PASSWORD})
    assert r.status_code == 200 and "설정을 저장했습니다" in r.text and done == [True]
    users, hashes = auth.load_users(config.USERS_PATH)
    assert users["lead"].role == "leader" and users["lead"].bts == "QA팀장" and auth.verify(PASSWORD, hashes["lead"])
    assert settings.load(config.LOCAL_MAPPING_PATH)["use"] == "fake" and not config.ENV_PATH.exists()
    assert PASSWORD not in config.USERS_PATH.read_text(encoding="utf-8")   # 해시만 남는다


def test_jira_flow_writes_settings_appends_env_and_never_shows_token(paths, monkeypatch):
    use_site(monkeypatch, jira_site())
    config.ENV_PATH.write_text("OTHER=1", encoding="utf-8")   # 끝 줄바꿈이 없는 기존 .env
    c = client(create_setup_app())
    pages = [c.post("/setup/bts", data={"kind": "jira", "base_url": "https://kokoball.example/", "email": "a@b.c", "token": TOKEN}).text]
    pages.append(c.post("/setup/project", data={"key": "KAN"}).text)
    assert "acc-lead" in pages[0] and "LLM-Triage" in pages[0]
    assert "Trivial 우선순위가 없어 기본 우선순위(Medium)" in pages[1] and "하위 작업" not in pages[1]
    pages.append(c.post("/setup/finish", data={"issue_type": "작업", "id": "lead", "name": "리드", "password": PASSWORD, "password2": PASSWORD}).text)
    assert all(TOKEN not in p for p in pages)
    loaded = settings.load(config.LOCAL_MAPPING_PATH, env={"JIRA_EMAIL": "a@b.c", "JIRA_API_TOKEN": TOKEN})
    s = loaded["settings"]
    assert (s["base_url"], s["project_key"], s["issue_type"], loaded["assign"]) == ("https://kokoball.example", "KAN", "작업", None)
    assert s["priority"]["Trivial"] == "Medium" and s["priority"]["판단보류"] == "Minor"
    assert config.ENV_PATH.read_text(encoding="utf-8") == f"OTHER=1\nJIRA_EMAIL=a@b.c\nJIRA_API_TOKEN={TOKEN}\n"
    assert auth.load_users(config.USERS_PATH)[0]["lead"].bts == "acc-lead"


def test_connection_failure_hides_token_and_writes_nothing(paths, monkeypatch):
    use_site(monkeypatch, lambda req: httpx2.Response(401, json={"errorMessages": [f"token {TOKEN} rejected"]}))
    r = client(create_setup_app()).post("/setup/bts", data={"kind": "jira", "base_url": "https://x.example", "email": "a@b.c", "token": TOKEN})
    assert r.status_code == 400 and "BTS 연결 실패" in r.text and TOKEN not in r.text and "***" in r.text
    assert not any(p.exists() for p in (config.USERS_PATH, config.LOCAL_MAPPING_PATH, config.ENV_PATH))


@pytest.mark.parametrize("url", ["kokoball.example", "javascript:alert(1)", "https://a b.example"])
def test_site_address_must_be_http(paths, url):
    with pytest.raises(setup.SetupError, match="http://"):
        setup.connect("jira", url, "a@b.c", TOKEN)


def jira_conn(paths, monkeypatch):
    use_site(monkeypatch, jira_site())
    conn = setup.connect("jira", "https://x.example", "a@b.c", TOKEN)
    priority, _ = setup.review(conn, "KAN")
    return conn, priority


def test_failed_check_rolls_back_only_what_it_made(paths, monkeypatch):
    conn, priority = jira_conn(paths, monkeypatch)
    config.ENV_PATH.write_text("OTHER=1\n", encoding="utf-8")
    monkeypatch.setattr(setup.auth, "load_users", lambda path: (_ for _ in ()).throw(auth.UsersError("깨짐")))
    with pytest.raises(setup.SetupError, match="되돌렸습니다"):
        setup.save(conn, "KAN", "작업", priority, "lead", "리드", PASSWORD, PASSWORD)
    assert not config.USERS_PATH.exists() and not config.LOCAL_MAPPING_PATH.exists()
    assert config.ENV_PATH.read_text(encoding="utf-8") == "OTHER=1\n"   # 원래 있던 .env 는 그대로


def test_different_token_already_in_env_is_refused(paths, monkeypatch):
    conn, priority = jira_conn(paths, monkeypatch)
    monkeypatch.setenv("JIRA_API_TOKEN", "older-token")
    with pytest.raises(setup.SetupError, match="JIRA_API_TOKEN"):
        setup.save(conn, "KAN", "작업", priority, "lead", "리드", PASSWORD, PASSWORD)
    assert not config.USERS_PATH.exists() and not config.LOCAL_MAPPING_PATH.exists()


@pytest.mark.parametrize("uid, name, pw2, said", [("Lead!", "리드", PASSWORD, "로그인 이름"), ("lead", "리\n드", PASSWORD, "표시 이름"),
                                                  ("lead", "리드", "different-pass", "비밀번호")])
def test_account_fields_are_checked(paths, monkeypatch, uid, name, pw2, said):
    conn, priority = jira_conn(paths, monkeypatch)
    with pytest.raises(setup.SetupError, match=said):
        setup.save(conn, "KAN", "작업", priority, uid, name, PASSWORD, pw2)


def test_existing_mapping_is_only_checked_not_rewritten(paths):
    config.LOCAL_MAPPING_PATH.parent.mkdir(parents=True)
    config.LOCAL_MAPPING_PATH.write_text('[bts]\nuse = "fake"\n# 손으로 쓴 설정\n', encoding="utf-8")
    c = client(create_setup_app())
    assert "이미 BTS 설정 파일이 있습니다" in c.post("/setup/start", data={"choice": "new"}).text
    assert "관리자 계정" in c.post("/setup/bts", data={}).text
    c.post("/setup/finish", data={"id": "lead", "name": "리드", "password": PASSWORD, "password2": PASSWORD})
    assert "손으로 쓴 설정" in config.LOCAL_MAPPING_PATH.read_text(encoding="utf-8") and config.USERS_PATH.exists()


def test_redmine_priorities_map_by_number():
    mapping, warn = setup.priority_map([(1, "Trivial", False), (2, "Minor", True), (3, "Major", False), (5, "Critical", False)])
    assert mapping == {"Critical": 5, "Major": 3, "Minor": 2, "Trivial": 1, "판단보류": 2, "해당 없음": 1} and warn == []
    assert json.loads(setup.q("따옴표\"와\n줄")) == "따옴표\"와\n줄" and setup.q(3) == "3"


def test_cli_runs_setup_only_without_accounts(paths, monkeypatch, capsys):
    monkeypatch.setattr(config, "load_env", lambda: None)
    monkeypatch.setattr(cli.uvicorn, "run", lambda *a, **k: pytest.fail("평소 서버를 띄우면 안 된다"))
    calls = []
    monkeypatch.setattr(cli, "run_setup", lambda: calls.append(1) or False)
    assert cli.main([]) == 0 and calls == [1]   # 마법사를 Ctrl+C 로 닫으면 시작하지 않는다
    assert cli.main(["--check"]) == 0 and calls == [1]   # --check 는 마법사를 띄우지 않는다
    capsys.readouterr()
    setup.save(setup.connect("fake"), "FAKE", "", {}, "lead", "리드", PASSWORD, PASSWORD)
    config.DB_PATH.unlink(missing_ok=True)
    cli.main(["--check"])
    assert "처리 기록(service.db)이 없습니다" in capsys.readouterr().out and calls == [1]


def browsing(store, setup_again=None):
    app = create_app(store, Worker(store, client_factory=FakeClient), fake(store), start_worker=False,
                     allowed_hosts=("127.0.0.1",), sources=[], setup_again=setup_again)
    return client(app)


def test_browsing_without_accounts_can_go_back_to_setup(store):
    called = []
    c = browsing(store, lambda: called.append(1))
    assert 'action="/setup/again"' in c.get("/").text and "LLM 트리아지" in c.get("/").text
    r = c.post("/setup/again")
    assert r.status_code == 200 and "시작 화면을 다시 띄우는 중" in r.text and called == [1]
    assert client(c.app, "192.168.0.5").post("/setup/again").status_code == 404   # 이 PC 에서만
    plain = browsing(store)   # 계정이 있거나 --lan 이면 cli 가 콜백을 넘기지 않는다
    assert 'action="/setup/again"' not in plain.get("/").text and plain.post("/setup/again").status_code == 404


def test_go_back_to_setup_refused_while_syncing(store):
    called = []
    c = browsing(store, lambda: called.append(1))
    c.app.state.syncer.lock.acquire()   # 뒤에서 동기화가 도는 중
    r = c.post("/setup/again")
    assert r.status_code == 409 and "BTS 동기화 중" in r.text and called == []


def test_cli_back_to_setup_reruns_wizard(paths, monkeypatch):
    monkeypatch.setattr(config, "load_env", lambda: None)
    monkeypatch.setenv("TRIAGE_BTS_MAPPING", str(config.MAPPING_PATH))
    monkeypatch.setattr(cli.uvicorn, "run", lambda *a, **k: pytest.fail("계정이 없으면 멈출 수 있는 서버로 띄운다"))
    wizard, runs = [], []
    monkeypatch.setattr(cli, "run_setup", lambda: wizard.append(1) or len(wizard) < 3)   # 둘러보기 두 번, 세 번째는 Ctrl+C

    class Server:
        def __init__(self, conf):
            self.app = conf.app

        def run(self):
            runs.append(1)
            assert client(self.app).post("/setup/again").status_code == 200   # [계정 만들기]

    workers = []
    monkeypatch.setattr(cli, "Worker", lambda store: workers.append(Worker(store, client_factory=FakeClient)) or workers[-1])
    monkeypatch.setattr(cli, "in_use", lambda: False)   # 이 PC 에서 서비스를 켜 둔 채 시험해도 흔들리지 않게
    monkeypatch.setattr(cli.uvicorn, "Server", Server)
    assert cli.main([]) == 0 and wizard == [1, 1, 1] and runs == [1, 1]
    assert len(workers) == 1   # 다시 돌 때도 작업자는 하나 — 모델을 동시에 부르지 않게


def test_empty_token_line_in_env_is_a_clash(paths, monkeypatch):
    """빈 값 줄(예시를 복사한 .env)이 있으면 서버는 빈 값을 쓴다 — 저장하지 않고 그 줄을 지우라고 알린다."""
    conn, priority = jira_conn(paths, monkeypatch)
    config.ENV_PATH.write_text("JIRA_EMAIL=\nJIRA_API_TOKEN=\n", encoding="utf-8")
    with pytest.raises(setup.SetupError, match="빈 값"):
        setup.save(conn, "KAN", "작업", priority, "lead", "리드", PASSWORD, PASSWORD)
    assert not config.USERS_PATH.exists() and not config.LOCAL_MAPPING_PATH.exists()


def test_write_failure_leaves_no_temp_file(paths, monkeypatch):
    monkeypatch.setattr(setup.os, "replace", lambda a, b: (_ for _ in ()).throw(PermissionError("잠김")))
    target = paths / ".env"
    with pytest.raises(PermissionError):
        setup._write(target, f"JIRA_API_TOKEN={TOKEN}\n")
    assert list(paths.glob("*.tmp")) == [] and not target.exists()


def test_reconnecting_drops_previous_project(paths, monkeypatch):
    use_site(monkeypatch, jira_site())
    c = client(create_setup_app())
    c.post("/setup/bts", data={"kind": "jira", "base_url": "https://x.example", "email": "a@b.c", "token": TOKEN})
    c.post("/setup/project", data={"key": "KAN"})
    c.post("/setup/bts", data={"kind": "fake"})   # 뒤로 가서 다른 BTS 로
    r = c.post("/setup/finish", data={"issue_type": "작업", "id": "lead", "name": "리드", "password": PASSWORD, "password2": PASSWORD})
    assert r.status_code == 200 and not config.USERS_PATH.exists()   # 500 이 아니라 처음 단계로
