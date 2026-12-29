"""첫 실행 마법사 화면 — 규칙은 setup.py, 여기는 순서와 보여 주기만 (서비스_설계 S8).

[설계 의도]
1. 계정 파일이 없을 때 cli 가 작업 페이지 대신 이 앱을 먼저 띄운다. 이 PC(127.0.0.1·::1)에서 온 요청만 받고, 다른 사이트에서 보낸
   POST 는 거절한다(작업 페이지와 같은 검사). 계정 파일이 생기면 모든 요청에 404 — 마법사가 다시 열리지 않는다(setup 설계 의도 1).
2. 할 일은 모델 준비 → BTS 연결 → 프로젝트 → 계정이고 한 화면에 목록으로 보인다. 한 번에 한 단계만 열고, 마치면 다음 단계를 연다
   (2026-12-24 검토자 요청). 단계 사이의 값(토큰 포함)은 이 프로세스
   메모리에만 두고 화면에 다시 쓰지 않는다. 한 사람이 한 번 쓰는 화면이라 세션을 두지 않는다. 화면을 새로 열면 메모리의 값으로
   하던 단계를 잇는다(reached). 창을 둘 열어 두고 한쪽에서 프로젝트를 바꿨으면 다른 쪽의 [완료]는 저장하지 않고 다시 묻는다.
3. [완료]나 [연습용으로 먼저 써 보기]를 누르면 on_done 을 불러 cli 가 이 앱을 멈추고, 설정을 다시 읽어 평소처럼 시작한다. 작업 페이지를
   켠 채로 설정을 바꿔 끼우지 않아 서버가 시작할 때의 검사를 그대로 거친다. 설정에 문제가 있으면 닫지 않고 이유를 보인다(setup 설계 의도 9).
   이유는 모델 단계에 띄우지 않는다. 모델을 받는 동안 그 단계는 5초마다 새로 열려(5) 이유가 사라진다.
4. 소개 화면을 따로 두지 않는다(2026-12-24 검토자 결정) — 저장소나 소개 글을 보고 설치한 사람이 여는 화면이라 바로 설정하게 한다.
   모델 준비는 화면을 열 때와 [완료]를 누를 때 확인한다(Ollama 가 꺼져 있으면 2초쯤 걸린다). 준비돼 있으면 바로 다음 단계가 열리고, 없으면 여기서
   멈추되 [나중에 하기]로 넘길 수 있다. 모델을 받는 데 오래 걸려도 나머지 설정을 막지 않는다.
5. 개발을 모르는 사람도 혼자 마칠 수 있게 쓴다(2026-12-24 검토자 요청). 단계마다 BTS·.env·명령어 같은 말을 쓰지 않고, 모델은 버튼으로
   받는다(worker 설계 의도 7). 이 화면에서 고칠 수 없는 문제는 설치해 준 사람에게 보여 주게 한다. 받는 동안은 모델 단계만 5초마다 화면을 다시 연다 — 입력 칸이 없는 단계라 쓰던 글이 지워지지 않는다.
   파일과 명령어를 써야 하는 일(팀원 추가·자동 배정)은 마지막 화면에만 접어 둔다. 읽을 시간이 있게 저절로 넘기지 않는다.
"""

from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from triage_eval.config import SERVICE
from triage_service import config, setup
from triage_service.store import Store
from triage_service.web.app import templates
from triage_service.worker import DOWNLOAD, Download, model_state

LOCAL = ("127.0.0.1", "::1")


def create_setup_app(store: Store | None = None, on_done=lambda finished: None, download: Download = DOWNLOAD) -> FastAPI:
    """on_done(finished): finished 는 계정을 만들었으면 True, 계정 없이 둘러보기면 False."""
    app = FastAPI(title="첫 실행 설정")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(config.ALLOWED_HOSTS))
    state: dict = {}   # 설계 의도 2 — conn(setup.Connection), key, priority, warnings
    checked = {"model": "", "passed": False}   # 설계 의도 4 — passed: 모델 단계를 지났는지. BTS 를 다시 연결해도 남는다

    @app.middleware("http")
    async def guard(request: Request, call_next):   # 설계 의도 1
        if not setup.needed():
            return PlainTextResponse("이미 계정이 있습니다 — 작업 페이지를 다시 실행하세요", status_code=404)
        if request.client is None or request.client.host not in LOCAL:
            return PlainTextResponse("첫 실행 설정은 이 PC 에서만 엽니다", status_code=403)
        if request.method == "POST":
            source = request.headers.get("origin") or request.headers.get("referer")
            if source and urlsplit(source).netloc != request.headers.get("host"):
                return PlainTextResponse("다른 사이트에서 보낸 요청은 받지 않습니다", status_code=403)
        return await call_next(request)

    def _str(form, key: str, default: str = "") -> str:
        v = form.get(key, default)
        return v if isinstance(v, str) else default

    def page(request: Request, step: str, status_code: int = 200, **ctx) -> HTMLResponse:
        conn = state.get("conn")
        chosen = next((p for p in conn.projects if p.key == state.get("key")), None) if conn else None
        return templates.TemplateResponse(request, "setup.html", {"guest": True, "bts": None, "lan": False, "user": None, "todo_count": 0,
                                                                   "me_name": "", "step": step, "conn": conn, "kinds": setup.KINDS,
                                                                   "chosen": chosen, "warnings": state.get("warnings"), "reached": reached(),
                                                                   "model": checked["model"], "model_name": SERVICE["model"], "download": download,
                                                                   "move_files": setup.MOVE_FILES, "existing": setup.existing_mapping(),
                                                                   "practice": setup.practice(),
                                                                   **ctx}, status_code=status_code)

    def choosable() -> bool:
        """프로젝트를 고를 수 있는지 — 연결했고, 프로젝트가 이미 정해진 설정 파일이 아니다."""
        return "conn" in state and not state["conn"].existing

    def reached() -> str:
        """설계 의도 2 — 메모리의 값으로 모델 준비 다음에 할 단계를 정한다."""
        return "account" if "priority" in state else "project" if choosable() else "bts"

    @app.get("/")
    def root():
        return RedirectResponse("/setup", status_code=303)

    @app.get("/setup", response_class=HTMLResponse)
    def start(request: Request):
        checked["model"] = model_state()
        checked["passed"] = checked["passed"] or checked["model"] == "ready"
        return page(request, reached() if checked["passed"] else "model")

    @app.get("/setup/{step}")
    def reopen(step: str):   # 단계를 보낸 뒤의 주소(/setup/bts 등)를 다시 열어도 하던 단계로
        return RedirectResponse("/setup", status_code=303)

    @app.post("/setup/start", response_class=HTMLResponse)
    async def choose(request: Request):
        choice = _str(await request.form(), "choice")
        if choice == "skip":
            try:
                setup.check_settings()
            except setup.SetupError as e:   # 설계 의도 3
                return page(request, reached(), 400, error=str(e), detail=e.detail)
            on_done(False)
            return page(request, "skipped")
        if choice == "have":
            return page(request, "have")
        checked["passed"] = choice != "model"   # 설계 의도 4
        if choice == "pull":   # [모델 받기]
            checked["passed"] = False
            download.start()
        if choice in ("model", "pull"):   # [이어 하기] — 그사이 받았을 수 있으니 화면을 새로 열어 다시 확인한다
            return RedirectResponse("/setup", status_code=303)
        if choice == "later":
            return page(request, reached())
        return page(request, "project" if choice == "project" and choosable() else "bts")

    @app.post("/setup/bts", response_class=HTMLResponse)
    async def bts(request: Request):
        form = await request.form()
        state.clear()   # 뒤로 가기로 다시 연결하면 지난 프로젝트·우선순위를 버린다
        checked["passed"] = True
        try:
            if setup.existing_mapping():   # setup 설계 의도 2 — 이미 있는 설정은 확인만
                state["conn"] = await run_in_threadpool(setup.from_existing, store)
                state["priority"], state["warnings"] = await run_in_threadpool(setup.review, state["conn"], "", store)
                return page(request, "account")
            state["conn"] = await run_in_threadpool(setup.connect, _str(form, "kind"), _str(form, "base_url"),
                                                    _str(form, "email"), _str(form, "token"), store)
        except setup.SetupError as e:
            return page(request, "bts", 400, error=str(e), detail=e.detail, form={k: _str(form, k) for k in ("kind", "base_url", "email")})
        return page(request, "project")

    @app.post("/setup/project", response_class=HTMLResponse)
    async def project(request: Request):
        if not choosable():
            return page(request, reached())
        key = _str(await request.form(), "key")
        try:
            chosen = setup.project(state["conn"], key)
            state["priority"], state["warnings"] = await run_in_threadpool(setup.review, state["conn"], key, store)
        except setup.SetupError as e:
            return page(request, "project", 400, error=str(e), detail=e.detail)
        state["key"] = chosen.key
        return page(request, "account")

    @app.post("/setup/finish", response_class=HTMLResponse)
    async def finish(request: Request):
        if reached() != "account":
            return page(request, reached())
        form = await request.form()
        try:
            if _str(form, "key") != state.get("key", ""):   # 설계 의도 2
                raise setup.SetupError("그사이 프로젝트가 바뀌었습니다 — 아래 프로젝트가 맞는지 보고 다시 [완료]를 누르세요")
            await run_in_threadpool(setup.save, state["conn"], state.get("key", ""), _str(form, "issue_type"), state["priority"], _str(form, "id"),
                                    _str(form, "name"), _str(form, "password"), _str(form, "password2"))
        except setup.SetupError as e:
            return page(request, "account", 400, error=str(e), detail=e.detail, form={k: _str(form, k) for k in ("id", "name", "issue_type")})
        if checked["model"] != "ready":   # 설정하는 동안 받았을 수 있다
            checked["model"] = await run_in_threadpool(model_state)
        done = page(request, "done")
        state.clear()   # 토큰을 메모리에 더 두지 않는다
        on_done(True)
        return done

    return app
