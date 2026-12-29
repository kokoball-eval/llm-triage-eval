"""작업 페이지 실행 명령 — uv run triage-serve [--check].

[설계 의도]
1. 설정(BTS·출처)이 잘못되면 서버를 시작하지 않고 문제를 출력한다(bts/settings.py, intake/settings.py). 토큰은 .env 를
   먼저 읽은 뒤 검사한다. .env 를 읽지 못할 때(UTF-8 이 아님)도 안내를 출력하고 끝낸다(load_env).
2. --check 는 서버를 띄우지 않고 규칙·문구 파일(11), BTS 연결(설정·토큰·검색 권한), 켜진·꺼진 출처만 확인한다. 실제 BTS 에 연결하기 전에
   설정이 맞는지 먼저 보기 위해서다.
3. 자동 배정을 쓰면 --check 가 팀마다 설정한 계정이 BTS 에서 담당자가 될 수 있는지도 확인한다. 계정이 틀리면 등록할
   때마다 BTS 가 거절하기 때문이다.
4. --check 는 BTS 워크플로에 다섯 상태(contracts.STATUSES)가 있는지도 본다. 없으면 첫 상태·QA 동작이 BTS 에서 거절된다.
5. --lan 은 같은 와이파이의 휴대폰이 접속하는 망 접속 모드다(auth.py). 시연 비밀번호(.env 의 TRIAGE_DEMO_PASSWORD, 8자 이상)가
   없으면 시작하지 않는다. 와이파이가 바뀌면 이 PC 의 주소도 바뀌므로 켤 때마다 찾아 받는 주소에 더하고, 휴대폰으로 열 주소와
   QR 코드를 터미널에 보인다. 주소는 psutil 로 네트워크 카드마다 읽고, 카드 이름으로 휴대폰용(Wi-Fi)·PC용(유선)·가상 망을
   짐작해 주소 옆에 적는다(2026-11-26 검토자 요청). 노트북이 유선과 와이파이에 함께 붙어 있으면 주소가 여럿이고 서버는 휴대폰이 어느
   망에 있는지 모른다(실제 시연 준비에서 QR 이 유선 주소를 가리켜 휴대폰이 접속하지 못했다). 그래서 하나만 고르지 않고 모두 보여
   주며, 주소가 둘 이상이면 QR 은 /connect 화면에서 주소별로 본다. shortcut: 카드 이름 단어로 짐작하는 것이라 낯선 이름은
   "알 수 없음"으로 나온다 — 그런 이름이 나오면 kind_of 의 단어를 더한다.
7. 사람별 계정 파일(config.USERS_PATH, auth 설계 의도 5)이 있으면 그 사람들로 로그인한다 — 이 PC 에서도, --lan 에서도(공용 시연
   비밀번호는 쓰지 않는다). 파일이 틀리면 시작하지 않는다. --check 는 사람마다 적은 BTS 계정이 자동 배정 팀 그룹의 구성원인지
   본다 — 틀리면 그 사람의 내 업무가 비어 보이기 때문이다.
8. 계정 파일이 없으면(setup.needed) 평소 작업 페이지 전에 첫 실행 마법사(web/setup_app.py)를 같은 주소로 띄운다. 마법사가 끝나면 그
   서버를 멈추고 .env·설정을 다시 읽어 평소처럼 시작한다 — 실행 중에 설정을 바꿔 끼우지 않아 시작 검사를 그대로 거친다. --check 와
   --lan 에서는 띄우지 않는다(--lan 은 지금처럼 공용 시연 비밀번호, 마법사를 망에 열지 않기). Ctrl+C 로 닫으면 시작하지 않고 끝낸다.
   계정은 있는데 처리 기록(DB)이 없으면 다른 설치에서 옮기다 빠뜨렸을 수 있어 한 줄 경고한다(setup 설계 의도 1).
9. 계정 없이 둘러보는 중(계정 파일 없음, --lan 아님)에는 작업 페이지의 [계정 만들기](app 설계 의도 29)가 이 서버를 멈추게 하고,
   main 을 처음부터 다시 돌려 첫 실행 마법사로 돌아간다. 이때만 uvicorn.Server 로 띄워 멈출 손잡이(should_exit)를 쥔다.
   작업자(Worker)는 다시 돌 때도 같은 것을 넘겨 쓴다 — 작업자 스레드는 멈출 수 없어서, 새로 만들면 돌던 트리아지와 새 작업자가
   모델을 동시에 부르고 새 작업자의 복구가 그 건을 '중단됨'으로 덮는다(worker 설계 의도 1·4).
10. 포트를 이미 쓰고 있으면 작업자를 시작하기 전에 끝낸다(in_use). uvicorn 은 포트를 잡기 전에 작업자부터 시작해서, 실수로 두 번 켜면
   곧 꺼질 두 번째 실행이 첫 서버가 처리하던 건을 '중단됨'으로 바꾸고 기다리던 건을 가져갔다(독립 검토에서 발견). shortcut: 포트를
   바꿔 같은 DB 로 켜는 것은 막지 못한다. 그렇게 쓸 일이 생기면 DB 에 켜진 서버를 적는다.
11. 작업자는 --check 와 --lan 준비보다 먼저 만든다. 만들 때 규칙·문구 파일을 읽으므로(worker 설계 의도 9·10) 깨진 파일을 --check 로도
   찾고, QR 코드를 보인 뒤에 멈추지 않는다. 만드는 것은 파일 읽기뿐이고 DB 의 건을 건드리거나 모델을 부르지 않는다. 그 일은 서버가 뜰
   때 start() 가 하므로 설계 의도 10 은 그대로다.
12. 서버를 띄우기 직전에 AI 모델이 준비됐는지 한 번 보고, 아니면 작업 화면과 같은 안내를 이 창에도 적는다(app 설계 의도 40). 멈추지는 않는다.
   작업자가 기다렸다가 이어서 처리하기 때문이다(worker 설계 의도 12). 둘러보다 돌아와 넘겨받은 작업자(9)가 이미 모델을 확인했으면 적지 않는다.
   그 작업자는 더 기다리지 않아, 그사이 Ollama 가 꺼졌어도 "켜면 저절로 처리합니다"가 틀린 말이 된다.
"""

import os
import socket
import sys
from collections import Counter

import psutil
import segno
import uvicorn

from triage_eval.config import SERVICE
from triage_service import assign, auth, config, intake, setup
from triage_service.contracts import STATUSES
from triage_service.bts import make_tracker, settings
from triage_service.intake import settings as intake_settings
from triage_service.store import Store
from triage_service.web.app import create_app
from triage_service.web.setup_app import create_setup_app
from triage_service.worker import DOWNLOAD, Worker, model_state


def main(argv: list[str] | None = None, worker: Worker | None = None) -> int:
    """uv run triage-serve [--check | --lan]. --check 는 서버를 띄우지 않고 규칙·문구 파일과 BTS 연결(설정·토큰·검색 권한)만 확인한다."""
    argv = sys.argv[1:] if argv is None else argv
    sys.stdout.reconfigure(encoding="utf-8")
    if not load_env():
        return 2
    if not {"--check", "--lan"} & set(argv) and setup.needed():   # 설계 의도 8
        if not run_setup():
            return 0
        if not load_env():
            return 2
    try:   # 설계 의도 1
        loaded = settings.load(config.mapping_path())
        loaded_sources = intake_settings.load(config.sources_path(), config.mapping_path())
        users, hashes = auth.load_users(config.USERS_PATH) if config.USERS_PATH.is_file() else ({}, {})   # 설계 의도 7
    except (settings.SettingsError, auth.UsersError) as e:
        print(e)
        return 2
    if users and not config.DB_PATH.exists():   # 설계 의도 8
        print(f"경고: 계정은 있는데 처리 기록({config.DB_PATH.name})이 없습니다 — 다른 설치에서 옮겼다면 그 파일도 복사하세요")
    store = Store(config.DB_PATH)
    try:   # 설계 의도 11
        worker = worker or Worker(store)
    except (ValueError, OSError) as e:
        print(f"규칙·문구 파일(기준 폴더)을 읽지 못해 시작하지 않습니다 — {e}")
        return 2
    if "--check" in argv:
        try:
            tracker = make_tracker(loaded, store)
            tracker.find("triage-connection-check")
            missing = tracker.check_assignees() if loaded["assign"] else []   # 설계 의도 3
            no_status = tracker.check_statuses()   # 설계 의도 4
            versions = tracker.versions()
        except Exception as e:
            print(f"BTS 연결 실패 ({loaded['use']}): {e}")
            return 1
        print(f"BTS 연결 확인 ({loaded['use']}): 설정·토큰·검색 권한 정상")
        if loaded["assign"]:   # 내 업무 화면은 담당자를 표시 이름으로 비교한다(sync 설계 의도 13)
            names = Counter(m.name for m in tracker.members(loaded["assign"]["qa"]))
            if same := sorted(n for n, c in names.items() if c > 1):
                print(f"경고: QA팀 그룹에 표시 이름이 같은 구성원이 있습니다: {', '.join(same)} — 내 업무 화면이 서로 구분하지 못하니 이름을 다르게 하세요")
        if missing:
            print("자동 배정 계정 문제:\n- " + "\n- ".join(missing))
            return 1
        teams = assign.teams(loaded["assign"])
        print(f"자동 배정: 팀 {', '.join(teams)} — 그룹·구성원·팀장 확인" if teams else "자동 배정: 쓰지 않음([assign] 없음)")
        if no_status:
            print("BTS 상태 문제:\n- " + "\n- ".join(no_status))
            return 1
        print(f"BTS 상태: {' · '.join(STATUSES)} 확인")
        print("마일스톤(BTS 버전): " + (" · ".join(f"{v.name}({v.release or '출시일 없음'}{', 출시함' if v.released else ''})" for v in versions)
                                      or "없음 — BTS 에 버전을 만들면 첫 화면에 마일스톤 성과가 보입니다"))
        if users:   # 설계 의도 7 — 사람마다 적은 BTS 계정이 팀 그룹 구성원인지
            known = {m.id for team in assign.teams(loaded["assign"]) for m in tracker.members(team)} if loaded["assign"] else set()
            strangers = [f"{u.id}({u.bts})" for u in users.values() if u.bts not in known]
            if strangers:
                print("사용자 파일 문제 — BTS 팀 그룹에 없는 계정: " + ", ".join(strangers))
                return 1
            print(f"사용자: {len(users)}명(리더 {sum(u.role == 'leader' for u in users.values())}명) — 모두 BTS 팀 그룹 구성원")
        on = [s.name for s in intake.make_sources(loaded_sources)]
        print(f"링크 출처: 켜짐 {on or '없음'}" + "".join(f" · {k} 꺼짐({v})" for k, v in loaded_sources["off"].items()))
        return 0
    login = auth.Login(users=users, hashes=hashes) if users else None   # 설계 의도 7
    hosts, urls, host = config.ALLOWED_HOSTS, [], config.HOST
    if "--lan" in argv:   # 설계 의도 5
        password = os.environ.get("TRIAGE_DEMO_PASSWORD", "")
        if not users and len(password) < config.PASSWORD_MIN:
            print("망 접속 모드에는 .env 의 TRIAGE_DEMO_PASSWORD(시연 비밀번호) 줄이 필요합니다" if not password else
                  f"TRIAGE_DEMO_PASSWORD 가 {len(password)}자입니다 — {config.PASSWORD_MIN}자 이상으로 바꾸세요")
            return 2
        found = lan_addresses()
        if not found:
            print("이 PC 의 와이파이 주소를 찾지 못했습니다 — 와이파이나 핫스팟에 연결했는지 확인하세요")
            return 2
        urls = [(f"http://{ip}:{config.PORT}", kind) for ip, kind in found]
        login = login or auth.Login(password)
        hosts, host = (*config.ALLOWED_HOSTS, *(ip for ip, _ in found)), config.LAN_HOST
        print(f"망 접속 모드 — 휴대폰이 붙은 망의 주소로 여세요 ({'사람별 계정으로' if users else '공용 시연 비밀번호로'} 로그인, 암호화하지 않는 HTTP):")
        for u, kind in urls:
            print(f"  {u}   [{config.KINDS[kind]}]")
        if len(urls) == 1:
            segno.make(urls[0][0]).terminal(compact=True)
        else:   # 유선·와이파이·가상 망이 함께 있으면 어느 주소가 휴대폰의 망인지 서버는 모른다 — QR 은 화면에서 주소별로 본다
            print(f"망이 여러 개입니다. 노트북 브라우저에서 http://127.0.0.1:{config.PORT}/connect 를 열면 주소별 QR 코드가 있습니다.")
    if users:
        print(f"사람별 로그인: {len(users)}명 ({config.USERS_PATH.name})")
    if in_use():
        print(f"포트 {config.PORT} 을 이미 쓰고 있습니다 — 이 서비스가 켜져 있으면 그 화면을 쓰고, 다른 프로그램이면 끈 뒤 다시 실행하세요")
        return 2
    if worker.model != "ready" and (state := model_state()) != "ready":   # 설계 의도 12
        print(("Ollama 가 꺼져 있어 리포트를 처리하지 못합니다 — 켜면" if state == "off" else
               "AI 모델을 받는 중입니다 — 다 받으면" if DOWNLOAD.running else
               f"AI 모델({SERVICE['model']})이 없어 리포트를 처리하지 못합니다 — 작업 페이지 위쪽의 [모델 받기]로 받으면")
              + " 기다리던 리포트부터 저절로 처리합니다")
    print(f"작업 페이지: http://{config.HOST}:{config.PORT}  · BTS: {loaded['use']} ({config.mapping_path().name})  (종료: Ctrl+C)")
    again = {}

    def setup_again() -> None:   # 설계 의도 9
        again["yes"] = True
        server.should_exit = True

    offer = not users and "--lan" not in argv
    app = create_app(store, worker, tracker=make_tracker(loaded, store), sources=intake.make_sources(loaded_sources),
                     sources_off=loaded_sources["off"], assign_rules=loaded["assign"], allowed_hosts=hosts, login=login, lan_urls=urls,
                     setup_again=setup_again if offer else None)
    if not offer:
        uvicorn.run(app, host=host, port=config.PORT, proxy_headers=login is None)   # 로그인이 있으면 X-Forwarded-For 로 이 PC 인 척하는 것을 막는다
        return 0
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=config.PORT, proxy_headers=True))
    try:
        server.run()
    except KeyboardInterrupt:
        return 0
    return main(argv, worker) if again else 0



def in_use() -> bool:
    """설계 의도 10 — 이 PC 의 그 포트에서 응답하는 서버가 있는지."""
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex((config.HOST, config.PORT)) == 0


def load_env() -> bool:
    """설계 의도 1 — .env 를 환경 변수로 읽는다. 읽지 못하면 안내를 적고 False."""
    try:
        config.load_env()
    except UnicodeDecodeError:
        print(f".env 를 UTF-8 로 읽을 수 없어 시작하지 않습니다 — UTF-8 로 저장한 뒤 다시 켜세요: {config.ENV_PATH}")
        return False
    return True


def run_setup() -> bool:
    """설계 의도 8 — 첫 실행 마법사를 띄우고 끝나기를 기다린다. 계정을 만들었거나 둘러보기를 골랐으면 True, Ctrl+C 로 닫으면 False."""
    result = {}

    def done(finished: bool) -> None:
        result["done"] = finished
        server.should_exit = True

    server = uvicorn.Server(uvicorn.Config(create_setup_app(on_done=done), host=config.HOST, port=config.PORT, log_level="warning"))
    print(f"첫 실행 설정: 브라우저에서 http://{config.HOST}:{config.PORT} 를 여세요 (계정 파일이 아직 없습니다)  (종료: Ctrl+C)")
    try:
        server.run()
    except KeyboardInterrupt:   # uvicorn 은 잡아 둔 Ctrl+C 를 닫은 뒤 다시 일으킨다
        return False
    return "done" in result


ORDER = {kind: i for i, kind in enumerate(config.KINDS)}   # 휴대폰용을 앞에 둔다


def kind_of(card: str) -> str:
    """설계 의도 5 — 네트워크 카드 이름으로 주소의 종류(KINDS 의 키)를 짐작한다. 이름은 윈도우 언어마다 다르다(이더넷·Ethernet)."""
    name = card.lower()
    if any(w in name for w in ("vethernet", "wsl", "docker", "vmware", "virtualbox", "vbox", "hyper-v", "tailscale", "bluetooth")):
        return "virtual"
    if any(w in name for w in ("wi-fi", "wifi", "wlan", "wireless", "무선")):
        return "phone"
    return "pc" if any(w in name for w in ("ethernet", "이더넷", "eth")) else "other"


def lan_addresses() -> list[tuple[str, str]]:
    """설계 의도 5 — 이 PC 의 망 주소(IPv4, 루프백·자동 할당 제외)와 종류. 휴대폰용이 앞이다."""
    found = {}
    for card, addresses in psutil.net_if_addrs().items():
        for a in addresses:
            if a.family == socket.AF_INET and not a.address.startswith(("127.", "0.", "169.254.")):
                found.setdefault(a.address, kind_of(card))
    return sorted(found.items(), key=lambda item: ORDER[item[1]])


if __name__ == "__main__":
    raise SystemExit(main())
