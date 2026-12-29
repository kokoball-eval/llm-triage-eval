"""첫 실행 마법사 시험 (setup.py · web/setup_app.py · cli 설계 의도 8). 가짜 BTS 와 녹화 응답(MockTransport)만 쓴다."""

import json
import sqlite3
import threading

import httpx2
import pytest
from starlette.testclient import TestClient

from conftest import FakeClient
from test_milestone import fake, store   # noqa: F401 — store 는 픽스처
from triage_eval.config import SERVICE
from triage_service import auth, cli, config, setup, worker
from triage_service.bts import make_tracker, settings
from triage_service.web.app import create_app
from triage_service.web import setup_app
from triage_service.web.setup_app import create_setup_app
from triage_service.worker import Download, Worker, model_state

TOKEN = "jira-secret-token-123"
PASSWORD = "admin-pass-1234"


@pytest.fixture
def paths(tmp_path, monkeypatch):
    """계정·BTS 설정·.env·DB 를 모두 임시 폴더로. 이 PC 의 실제 설정·토큰이 시험에 끼어들지 않게 한다."""
    monkeypatch.setattr(config, "USERS_PATH", tmp_path / "설정" / "사용자.local.toml")
    monkeypatch.setattr(config, "LOCAL_MAPPING_PATH", tmp_path / "설정" / "bts_매핑.local.toml")
    monkeypatch.setattr(config, "LOCAL_SOURCES_PATH", tmp_path / "설정" / "출처.local.toml")
    monkeypatch.setattr(config, "ENV_PATH", tmp_path / ".env")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "service.db")
    for k in ("TRIAGE_BTS_MAPPING", "JIRA_EMAIL", "JIRA_API_TOKEN", "REDMINE_API_KEY", "DISCORD_BOT_TOKEN"):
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


def opened(page: str) -> str:
    """열려 있는 단계의 이름 — 언제나 하나뿐이어야 한다."""
    assert page.count('aria-current="step"') == page.count('class="open') == 1
    return page.split('aria-current="step"')[1].split("<strong>")[1].split("</strong>")[0]


def test_first_screen_opens_only_the_step_to_do_now(paths, monkeypatch):
    monkeypatch.setattr(setup_app, "model_state", lambda: "ready")
    page = client(create_setup_app()).get("/setup").text
    assert opened(page) == "Jira 나 Redmine 연결"   # 모델이 준비돼 있으면 그 단계는 끝난 것으로 접힌다
    assert '<header id="top">' not in page and 'class="setup card"' in page   # 메뉴가 없는 화면 — 머리줄 없이 가운데 카드
    assert "네 가지만 하면" in page and [t in page for t in ("AI 모델 준비", "Jira 나 Redmine 연결", "프로젝트 고르기", "관리자 계정 만들기")] == [True] * 4
    assert 'name="token"' in page and 'name="password2"' not in page   # 지금 할 일의 칸만 펼친다
    assert 'value="skip"' in page and 'value="have"' in page


class Listing:
    """설치 목록만 있는 가짜 Ollama."""

    def __init__(self, *names):
        self.names = names

    def list(self):
        return {"models": [{"model": n} for n in self.names]}


def test_model_state_reads_only_the_installed_list():
    assert model_state(lambda: Listing("qwen2.5:7b", SERVICE["model"])) == "ready"
    assert model_state(lambda: Listing("qwen2.5:7b", SERVICE["model"] + "-q8")) == "missing"   # 옛 모델이나 이름이 비슷한 모델만 있는 PC
    assert model_state() == "off"   # 연결 실패(시험에서는 실제 HTTP 가 막혀 있다)


def test_model_state_does_not_wait_forever_for_a_stuck_server(monkeypatch):
    asked = []
    monkeypatch.setattr(worker.llm.ollama, "Client", lambda **k: asked.append(k) or Listing(SERVICE["model"]))
    assert model_state() == "ready" and asked == [{"timeout": 3}]


@pytest.mark.parametrize("state, said", [("missing", "[모델 받기]를 누르면"), ("off", "Ollama 를 켜세요")])
def test_missing_model_opens_its_step_first_and_can_be_done_later(paths, monkeypatch, state, said):
    now = [state]
    monkeypatch.setattr(setup_app, "model_state", lambda: now[0])
    c = client(create_setup_app())
    page = c.get("/setup").text
    assert opened(page) == "AI 모델 준비" and said in page and "0 / 4" in page and 'name="kind"' not in page
    act = 'value="pull"' if state == "missing" else 'href="/setup?again=1"'   # [모델 받기] 또는 [다시 확인]
    assert 'value="later"' in page and act in page and "opening" in page.split("<body")[1]   # 버튼이 화면에 있어야 막히지 않는다
    assert "아직 Ollama 가 켜져 있지 않습니다" not in page
    assert ("아직 Ollama 가 켜져 있지 않습니다" in c.get("/setup?again=1").text) == (state == "off")   # [다시 확인]을 누르면 결과를 말한다
    page = c.post("/setup/start", data={"choice": "later"}).text   # 받는 데 오래 걸려도 설정은 이어진다
    assert opened(page) == "Jira 나 Redmine 연결" and "아직 준비되지 않았습니다" in page and said not in page
    assert 'value="model"' in page
    page = c.post("/setup/bts", data={"kind": "fake"}).text
    assert opened(page) == "프로젝트 고르기" and "1 / 4" in page and opened(c.get("/setup").text) == "프로젝트 고르기"
    page = c.post("/setup/start", data={"choice": "model"}).text   # [이어 하기]
    assert opened(page) == "AI 모델 준비" and said in page and "연습용 (실제 등록 안 함)" in page and opened(c.get("/setup").text) == "AI 모델 준비"
    now[0] = "ready"
    page = c.get("/setup").text   # [다시 확인] — 하던 단계로 이어진다
    assert opened(page) == "프로젝트 고르기" and f"{SERVICE['model']} 준비됨" in page and "2 / 4" in page


def test_continuing_after_the_model_arrived_does_not_say_it_is_missing(paths, monkeypatch):
    now = ["missing"]
    monkeypatch.setattr(setup_app, "model_state", lambda: now[0])
    c = client(create_setup_app())
    c.get("/setup")
    c.post("/setup/start", data={"choice": "later"})
    c.post("/setup/bts", data={"kind": "fake"})
    c.post("/setup/project", data={"key": "FAKE"})
    c.post("/setup/start", data={"choice": "model"})
    c.post("/setup/start", data={"choice": "project"})   # 모델을 보러 갔다가 프로젝트를 바꿔도
    c.post("/setup/project", data={"key": "FAKE"})
    assert opened(c.get("/setup").text) == "관리자 계정 만들기"   # 새로 열면 하던 단계
    now[0] = "ready"   # 그사이 다 받았다
    done = c.post("/setup/finish", data={"key": "FAKE", "id": "lead", "name": "리드", "password": PASSWORD, "password2": PASSWORD}).text
    assert "4 / 4" in done and "AI 모델이 아직" not in done


class Pulling:
    """조각 두 개를 받는 가짜 Ollama — go 를 켤 때까지 첫 조각에서 멈춰 있다. 실제로 내려받지 않는다."""

    def __init__(self, fail=""):
        self.asked, self.go, self.halfway, self.fail = [], threading.Event(), threading.Event(), fail

    def pull(self, model, stream):
        self.asked.append((model, stream))
        yield {"status": "pulling manifest"}
        yield {"digest": "a", "total": 3_000_000_000, "completed": 1_000_000_000}
        yield {"digest": "b", "total": 1_000_000_000}   # 아직 받기 시작하지 않은 조각은 completed 가 없다
        self.halfway.set()
        assert self.go.wait(5)
        if self.fail:
            raise RuntimeError(self.fail)
        yield {"digest": "a", "total": 3_000_000_000, "completed": 3_000_000_000}
        yield {"digest": "b", "total": 1_000_000_000, "completed": 1_000_000_000}


def finish_pulling(site):
    site.go.set()
    for t in threading.enumerate():
        if t.name == "model-download":
            t.join(5)


def test_model_is_downloaded_by_a_button_while_setup_goes_on(paths, monkeypatch):
    now, site = ["missing"], Pulling()
    monkeypatch.setattr(setup_app, "model_state", lambda: now[0])
    c = client(create_setup_app(download=Download(lambda: site)))
    page = c.get("/setup").text
    assert 'value="pull"' in page and "ollama pull" not in page and 'http-equiv="refresh"' not in page and site.asked == []   # 누르기 전에는 받지 않는다
    c.post("/setup/start", data={"choice": "pull"})
    assert site.halfway.wait(5)
    page = c.post("/setup/start", data={"choice": "pull"}).text   # 두 번 눌러도 하나만 받는다
    assert site.asked == [(SERVICE["model"], True)] and opened(page) == "AI 모델 준비"
    assert 'value="25"' in page and "1.0 / 4.0GB" in page and 'content="5;url=/setup"' in page and 'value="pull"' not in page
    page = c.post("/setup/start", data={"choice": "later"}).text   # [받는 동안 나머지 먼저 하기]
    assert opened(page) == "Jira 나 Redmine 연결" and "받는 중 25%" in page and "진행 보기" in page and 'http-equiv="refresh"' not in page   # 쓰던 글이 지워지지 않게
    finish_pulling(site)
    now[0] = "ready"
    assert f"{SERVICE['model']} 준비됨" in c.get("/setup").text


def test_check_download_and_screen_follow_the_service_model(paths, monkeypatch):
    """설치 확인·[모델 받기]·첫 실행 화면이 모두 SERVICE 의 모델을 본다. 평가 기본값(MODEL)을 보면 교체한 뒤 옛 모델을 받는다."""
    monkeypatch.setitem(SERVICE, "model", "새모델:1b")
    assert model_state(lambda: Listing("새모델:1b")) == "ready" and model_state(lambda: Listing("qwen2.5:7b")) == "missing"
    site = Pulling()
    Download(lambda: site).start()
    finish_pulling(site)
    assert site.asked == [("새모델:1b", True)]
    monkeypatch.setattr(setup_app, "model_state", lambda: "ready")
    assert "새모델:1b 준비됨" in client(create_setup_app()).get("/setup").text


def test_failed_download_says_why_and_can_be_retried(paths, monkeypatch):
    site = Pulling(fail="no space left on device")
    monkeypatch.setattr(setup_app, "model_state", lambda: "missing")
    c = client(create_setup_app(download=Download(lambda: site)))
    c.post("/setup/start", data={"choice": "pull"})
    finish_pulling(site)
    page = c.get("/setup").text
    assert "모델을 받지 못했습니다" in page and "no space left on device" in page and 'value="pull"' in page and 'http-equiv="refresh"' not in page
    site.fail = ""
    c.post("/setup/start", data={"choice": "pull"})
    finish_pulling(site)
    assert len(site.asked) == 2 and "모델을 받지 못했습니다" not in c.get("/setup").text


def test_done_page_waits_for_the_person_and_says_the_model_is_still_coming(paths, monkeypatch):
    site = Pulling()
    monkeypatch.setattr(setup_app, "model_state", lambda: "missing")
    c = client(create_setup_app(download=Download(lambda: site)))
    c.post("/setup/start", data={"choice": "pull"})
    assert site.halfway.wait(5)
    c.post("/setup/bts", data={"kind": "fake"})
    c.post("/setup/project", data={"key": "FAKE"})
    done = c.post("/setup/finish", data={"key": "FAKE", "id": "lead", "name": "리드", "password": PASSWORD, "password2": PASSWORD}).text
    finish_pulling(site)
    assert "받는 중입니다(25%)" in done and "검은 창을 닫으면" in done and "ollama pull" not in done
    assert 'http-equiv="refresh"' not in done and 'href="/"' in done and "나중에 할 일" in done


def test_each_finished_step_opens_the_next_one(paths, monkeypatch):
    monkeypatch.setattr(setup_app, "model_state", lambda: "ready")
    c = client(create_setup_app())
    pages = [c.get("/setup").text, c.post("/setup/bts", data={"kind": "fake"}).text, c.post("/setup/project", data={"key": "FAKE"}).text]
    assert [opened(p) for p in pages] == ["Jira 나 Redmine 연결", "프로젝트 고르기", "관리자 계정 만들기"]
    assert [f"{n} / 4" in p for n, p in enumerate(pages, 1)] == [True] * 3
    failed = c.post("/setup/finish", data={"key": "FAKE", "id": "lead", "name": "리드", "password": PASSWORD, "password2": "다른 비밀번호"}).text
    assert opened(failed) == "관리자 계정 만들기" and 'role="alert"' in failed and "opening" not in failed.split("<body")[1]   # 오류는 그 단계 안에, 다시 펼치는 움직임 없이
    done = c.post("/setup/finish", data={"key": "FAKE", "id": "lead", "name": "리드", "password": PASSWORD, "password2": PASSWORD}).text
    assert "4 / 4" in done and 'aria-current="step"' not in done and 'class="open' not in done


def test_reopening_the_screen_keeps_the_step_and_finished_steps_can_be_redone(paths, monkeypatch):
    use_site(monkeypatch, jira_site())
    c = client(create_setup_app())
    c.post("/setup/bts", data={"kind": "jira", "base_url": "https://x.example", "email": "a@b.c", "token": TOKEN})
    page = c.get("/setup").text   # [다시 확인]이나 새로 고침
    assert 'value="KAN"' in page and "Jira Cloud · https://x.example" in page and TOKEN not in page and 'name="token"' not in page
    assert client(c.app).get("/setup/bts").url.path == "/setup"   # 보낸 뒤의 주소를 다시 열어도 같은 화면
    c.post("/setup/project", data={"key": "KAN"})
    page = c.get("/setup").text
    assert 'name="password2"' in page and "Trivial 우선순위가 없습니다" in page and "LLM-Triage" in page and 'name="token"' not in page
    assert 'aria-label="Jira 나 Redmine 연결 바꾸기"' in page and 'aria-label="프로젝트 고르기 바꾸기"' in page
    assert "취소</a>" not in page
    for choice, field in (("new", 'name="token"'), ("project", 'name="key"')):   # 연결·프로젝트 [바꾸기]
        page = c.post("/setup/start", data={"choice": choice}).text
        assert field in page and "취소</a>" in page and opened(c.get("/setup").text) == "관리자 계정 만들기"   # 잘못 눌렀으면 [취소]로 하던 단계
    assert 'name="token"' in client(create_setup_app()).post("/setup/start", data={"choice": "project"}).text   # 연결 전이면 연결부터


def test_finish_from_a_stale_window_never_saves_another_project(paths, monkeypatch):
    use_site(monkeypatch, jira_site())
    c = client(create_setup_app())
    c.post("/setup/bts", data={"kind": "jira", "base_url": "https://x.example", "email": "a@b.c", "token": TOKEN})
    c.post("/setup/project", data={"key": "KAN"})
    sent = {"issue_type": "작업", "id": "lead", "name": "리드", "password": PASSWORD, "password2": PASSWORD}
    r = c.post("/setup/finish", data={**sent, "key": "OPS"})   # 다른 프로젝트를 고른 채 열려 있던 창
    assert r.status_code == 400 and "프로젝트가 바뀌었습니다" in r.text and PASSWORD not in r.text and not config.USERS_PATH.exists()
    assert c.post("/setup/finish", data={**sent, "key": "KAN"}).status_code == 200 and config.USERS_PATH.exists()


@pytest.mark.parametrize("text, safe", [('[bts]\nuse = "fake"\n', True), ('[bts]\nuse = "jira"\n', False), ("깨진 [파일", False)])
def test_skip_says_truly_where_tickets_go(paths, monkeypatch, text, safe):
    """예시 설정 파일을 직접 고쳐 실제 BTS 를 적어 둔 경우도 가짜 BTS 라고 하지 않는다 (setup 설계 의도 6)."""
    monkeypatch.setattr(config, "MAPPING_PATH", paths / "bts_매핑.toml")
    config.MAPPING_PATH.write_text(text, encoding="utf-8")
    page = client(create_setup_app()).get("/setup").text
    assert ("아무것도 등록되지 않습니다" in page) == ("연습용으로" in page) == safe and ("티켓이 실제로 만들어집니다" in page) == (not safe)


def test_skipping_opens_the_new_report_screen(paths):
    done = []
    page = client(create_setup_app(on_done=done.append)).post("/setup/start", data={"choice": "skip"}).text
    assert "url=/new" in page and done == [False]


def broken(path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


JIRA_WITHOUT_TOKEN = b'[bts]\nuse = "jira"\n\n[jira]\nbase_url = "https://x.example"\n'


@pytest.mark.parametrize("name, data, said", [
    ("LOCAL_MAPPING_PATH", JIRA_WITHOUT_TOKEN, "환경 변수 JIRA_API_TOKEN 가 없습니다"),
    ("LOCAL_MAPPING_PATH", b"[bts\n", "문법 오류"),
    ("LOCAL_MAPPING_PATH", "# 한글\n".encode("cp949"), "UTF-8"),
    ("LOCAL_SOURCES_PATH", b"[fetch\n", "문법 오류"),
    ("LOCAL_SOURCES_PATH", "# 한글\n".encode("cp949"), "UTF-8"),
    ("ENV_PATH", "# 한글\n".encode("cp949"), "UTF-8"),
])
def test_skipping_with_broken_settings_says_why_and_stays_open(paths, name, data, said):
    """ISSUE-021 — 첫 실행 서버를 닫은 뒤에 설정 문제가 드러나면 이유를 볼 화면이 없다."""
    broken(getattr(config, name), data)
    done, download = [], Download()
    download.running = True   # 모델을 받는 중에도: 5초마다 새로 여는 모델 단계에 띄우면 이유가 사라진다
    c = client(create_setup_app(on_done=done.append, download=download))
    r = c.post("/setup/start", data={"choice": "skip"})
    assert r.status_code == 400 and said in r.text and done == []
    assert opened(r.text) == "Jira 나 Redmine 연결" and "http-equiv" not in r.text
    getattr(config, name).unlink()   # 고친 뒤 다시 누르면 넘어간다
    assert "url=/new" in c.post("/setup/start", data={"choice": "skip"}).text and done == [False]


def test_token_added_to_env_while_setup_is_open_is_enough_to_skip(paths, monkeypatch):
    """서버가 시작할 때 .env 를 다시 읽으므로, 마법사를 켠 뒤에 넣은 토큰도 있는 것으로 본다."""
    conn, priority = jira_conn(paths, monkeypatch)
    broken(config.LOCAL_MAPPING_PATH, setup.mapping_text(conn, "KAN", "작업", priority).encode("utf-8"))
    done = []
    c = client(create_setup_app(on_done=done.append))
    assert "JIRA_API_TOKEN" in c.post("/setup/start", data={"choice": "skip"}).text and done == []
    config.ENV_PATH.write_text(f"JIRA_EMAIL=a@b.c\nJIRA_API_TOKEN={TOKEN}\n", encoding="utf-8")
    c.post("/setup/start", data={"choice": "skip"})
    assert done == [False]


def test_finishing_with_broken_sources_leaves_nothing_behind(paths):
    """계정 파일만 남으면 마법사가 다시 열리지 않는데 서버도 시작하지 못한다."""
    broken(config.LOCAL_SOURCES_PATH, b"[fetch\n")
    with pytest.raises(setup.SetupError, match="설치해 준 사람에게") as e:
        setup.save(setup.connect("fake"), "FAKE", "", {}, "lead", "리드", PASSWORD, PASSWORD)
    assert "문법 오류" in e.value.detail
    assert not any(p.exists() for p in (config.USERS_PATH, config.LOCAL_MAPPING_PATH, config.ENV_PATH))


def test_fake_flow_creates_leader_linked_to_token_owner(paths):
    done = []
    c = client(create_setup_app(on_done=done.append))
    assert "어떤 도구를 쓰나요?" in c.post("/setup/start", data={"choice": "new"}).text
    page = c.post("/setup/bts", data={"kind": "fake"}).text
    assert "연습용 프로젝트" in page and 'value="FAKE"' in page
    assert 'name="password2"' in c.post("/setup/project", data={"key": "FAKE"}).text
    r = c.post("/setup/finish", data={"key": "FAKE", "id": "lead", "name": "QA 리드", "password": PASSWORD, "password2": PASSWORD})
    assert r.status_code == 200 and "설정을 저장했습니다" in r.text and "3 / 4" in r.text and done == [True]   # 모델만 남았다
    assert 'href="/setup"' not in r.text   # 계정이 생기면 설정 화면은 닫힌다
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
    assert "https://kokoball.example" in pages[0] and "LLM-Triage" in pages[0]
    assert "Trivial 우선순위가 없습니다(지금은 Medium 로 등록됩니다)" in pages[1] and "하위 작업" not in pages[1]
    assert '<option value="">고르세요</option>' in pages[1] and " selected" not in pages[1]   # 버그 유형을 못 찾으면 엉뚱한 유형으로 두지 않고 고르게 한다
    pages.append(c.post("/setup/finish", data={"key": "KAN", "issue_type": "작업", "id": "lead", "name": "리드", "password": PASSWORD, "password2": PASSWORD}).text)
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
    assert r.status_code == 400 and "새로 만들어 넣어 주세요" in r.text and "칸을 비워 두었으니" in r.text and TOKEN not in r.text and "***" in r.text and "401" in r.text.split("<details>")[1]
    assert not any(p.exists() for p in (config.USERS_PATH, config.LOCAL_MAPPING_PATH, config.ENV_PATH))


@pytest.mark.parametrize("kind, url", [("jira", "javascript:alert(1)"), ("jira", "https://a b.example"), ("jira", ""), ("jira", "https://[x"),
                                       ("redmine", "redmine.example")])   # Redmine 은 http 인지 https 인지 짐작하지 않는다
def test_unusable_site_address_is_refused_before_sending_the_token(paths, monkeypatch, kind, url):
    monkeypatch.setattr(setup, "make_tracker", lambda *a: pytest.fail("주소가 틀리면 토큰을 보내지 않는다"))
    with pytest.raises(setup.SetupError, match="사이트 주소를 확인"):
        setup.connect(kind, url, "a@b.c", TOKEN)


@pytest.mark.parametrize("kind, copied, used", [
    ("jira", "my-team.atlassian.net", "https://my-team.atlassian.net"),
    ("jira", " https://my-team.atlassian.net/jira/software/projects/KAN/boards/1?filter=me#x ", "https://my-team.atlassian.net"),
    ("jira", "http://my-team.atlassian.net/", "https://my-team.atlassian.net"),   # 토큰이 암호화 없이 나가지 않게
    ("jira", "https://jira.example/base/", "https://jira.example/base"),
    ("redmine", "http://redmine.example:3000/projects/game/issues?set_filter=1", "http://redmine.example:3000"),
    ("redmine", "https://tools.example/redmine/my/account", "https://tools.example/redmine"),
    ("redmine", "http://projects/", "http://projects")])
def test_address_copied_from_the_browser_is_cleaned(kind, copied, used):
    assert setup.site_url(kind, copied) == used


def raising(e):
    def handle(req):
        raise e
    return handle


@pytest.mark.parametrize("kind, answer, said", [
    ("jira", lambda r: httpx2.Response(401), "이메일이나 API 토큰이 맞지 않습니다"), ("redmine", lambda r: httpx2.Response(401), "API 접근키가 맞지 않습니다"),
    ("redmine", lambda r: httpx2.Response(403), "REST API 를 켜"),
    ("jira", lambda r: httpx2.Response(403), "볼 권한이 없습니다"), ("jira", lambda r: httpx2.Response(404), "Jira Cloud 사이트를 찾지 못했습니다"),
    ("redmine", lambda r: httpx2.Response(200, text="<html>다른 사이트</html>"), "Redmine 사이트를 찾지 못했습니다"),
    ("jira", lambda r: httpx2.Response(503), "잠시 뒤 다시"), ("jira", raising(httpx2.ConnectTimeout("t")), "잠시 뒤 다시"),
    ("jira", raising(httpx2.ConnectError("getaddrinfo failed")), "주소에 오타가 없는지")])
def test_connection_failure_says_what_to_do(paths, monkeypatch, kind, answer, said):
    use_site(monkeypatch, answer)
    with pytest.raises(setup.SetupError, match=said) as e:
        setup.connect(kind, "https://x.example", "a@b.c", TOKEN)
    assert "/myself" not in str(e.value) and e.value.detail   # 원래 문구는 접어 둔 칸에만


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
    with pytest.raises(setup.SetupError, match="다른 토큰이 이미") as e:
        setup.save(conn, "KAN", "작업", priority, "lead", "리드", PASSWORD, PASSWORD)
    assert "JIRA_API_TOKEN" in e.value.detail and TOKEN not in e.value.detail and "older-token" not in e.value.detail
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
    c.get("/setup")
    page = c.post("/setup/start", data={"choice": "later"}).text
    assert "이미 연결 설정이 있습니다" in page and "세 가지만 하면" in page and "프로젝트 고르기" not in page
    page = c.post("/setup/bts", data={}).text
    assert 'name="password2"' in page and "바꾸기</button>" not in page   # 정해진 설정이라 바꿀 것이 없다
    for path, data in (("/setup/start", {"choice": "project"}), ("/setup/project", {"key": "FAKE"})):   # 고를 프로젝트가 없는데 온 요청
        assert c.post(path, data=data).status_code == 200
    c.post("/setup/finish", data={"id": "lead", "name": "리드", "password": PASSWORD, "password2": PASSWORD})
    assert "손으로 쓴 설정" in config.LOCAL_MAPPING_PATH.read_text(encoding="utf-8") and config.USERS_PATH.exists()


def test_problems_that_are_not_the_address_do_not_blame_the_address(paths, monkeypatch):
    with pytest.raises(setup.SetupError, match="보이지 않는 글자"):
        setup.connect("redmine", "https://x.example", token="abc\u200b1")
    monkeypatch.setattr(setup, "Store", lambda path: (_ for _ in ()).throw(sqlite3.DatabaseError("file is not a database")))
    with pytest.raises(setup.SetupError, match="이 PC 에서 문제가"):
        setup.connect("fake")


def test_unreadable_project_asks_for_another_project(paths, monkeypatch):
    ok = jira_site()
    use_site(monkeypatch, lambda r: httpx2.Response(404) if r.url.path.endswith("/statuses") else ok(r))
    c = client(create_setup_app())
    c.post("/setup/bts", data={"kind": "jira", "base_url": "https://x.example", "email": "a@b.c", "token": TOKEN})
    r = c.post("/setup/project", data={"key": "KAN"})
    assert r.status_code == 400 and "다른 프로젝트를 고르거나" in r.text and opened(r.text) == "프로젝트 고르기"


def test_broken_prepared_settings_point_to_the_person_who_installed_it(paths, monkeypatch):
    """고칠 칸이 없는 화면에서 오류 문구만 보이면 막힌다 — 설정을 넣은 사람에게 보여 주게 한다."""
    config.LOCAL_MAPPING_PATH.parent.mkdir(parents=True)
    config.LOCAL_MAPPING_PATH.write_text('[bts]\nuse = "jira"\n', encoding="utf-8")
    monkeypatch.setattr(setup_app, "model_state", lambda: "ready")
    r = client(create_setup_app()).post("/setup/bts", data={})
    assert r.status_code == 400 and "설치해 준 사람에게" in r.text and opened(r.text) == "Jira 나 Redmine 연결" and "<details><summary>자세한 내용" in r.text


def test_finishing_without_the_model_is_warned_before_the_last_button(paths, monkeypatch):
    now = ["missing"]
    monkeypatch.setattr(setup_app, "model_state", lambda: now[0])
    c = client(create_setup_app())
    c.post("/setup/bts", data={"kind": "fake"})
    c.get("/setup")
    assert "완료하면 이 화면이 다시 열리지 않으니" in c.post("/setup/project", data={"key": "FAKE"}).text
    now[0] = "ready"
    assert "완료하면 이 화면이 다시 열리지 않으니" not in c.get("/setup").text


def test_redmine_priorities_map_by_number():
    mapping, warn = setup.priority_map([(1, "Trivial", False), (2, "Minor", True), (3, "Major", False), (5, "Critical", False)])
    assert mapping == {"Critical": 5, "Major": 3, "Minor": 2, "Trivial": 1, "판단보류": 2, "해당 없음": 1} and warn == []
    assert setup.priority_map([(1, "High", False), (2, "Medium", True), (3, "Major", False)])[1] == ["Critical, Minor, Trivial 우선순위가 없습니다(지금은 Medium 로 등록됩니다)"]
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


def test_cli_says_env_is_not_utf8(paths, monkeypatch, capsys):
    read, bad = config.load_env, lambda: broken(config.ENV_PATH, "# 한글\n".encode("cp949"))
    monkeypatch.setattr(config, "load_env", lambda: read(config.ENV_PATH))
    monkeypatch.setattr(cli, "run_setup", lambda: bad() or True)
    assert cli.main([]) == 2 and ".env" in capsys.readouterr().out   # 마법사를 연 동안 바뀐 .env
    monkeypatch.setattr(cli, "run_setup", lambda: pytest.fail("깨진 .env 로 마법사를 띄우면 안 된다"))
    assert cli.main([]) == 2 and "UTF-8" in capsys.readouterr().out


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
    with pytest.raises(setup.SetupError) as e:
        setup.save(conn, "KAN", "작업", priority, "lead", "리드", PASSWORD, PASSWORD)
    assert "빈 값" in e.value.detail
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
