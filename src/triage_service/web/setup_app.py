"""첫 실행 마법사 화면 — 규칙은 setup.py, 여기는 순서와 보여 주기만 (서비스_설계 S8).

[설계 의도]
1. 계정 파일이 없을 때 cli 가 작업 페이지 대신 이 앱을 먼저 띄운다. 이 PC(127.0.0.1·::1)에서 온 요청만 받고, 다른 사이트에서 보낸
   POST 는 거절한다(작업 페이지와 같은 검사). 계정 파일이 생기면 모든 요청에 404 — 마법사가 다시 열리지 않는다(setup 설계 의도 1).
2. 단계는 시작 → BTS 연결 → 프로젝트 → 계정. 단계 사이의 값(토큰 포함)은 이 프로세스 메모리에만 두고 화면에 다시 쓰지 않는다.
   한 사람이 한 번 쓰는 화면이라 세션을 두지 않는다.
3. [완료]나 [계정 없이 둘러보기]를 누르면 on_done 을 불러 cli 가 이 앱을 멈추고, 설정을 다시 읽어 평소처럼 시작한다. 작업 페이지를
   켠 채로 설정을 바꿔 끼우지 않아 서버가 시작할 때의 검사를 그대로 거친다.
"""

from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from triage_service import config, setup
from triage_service.store import Store
from triage_service.web.app import templates

LOCAL = ("127.0.0.1", "::1")


def create_setup_app(store: Store | None = None, on_done=lambda finished: None) -> FastAPI:
    """on_done(finished): finished 는 계정을 만들었으면 True, 계정 없이 둘러보기면 False."""
    app = FastAPI(title="첫 실행 설정")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(config.ALLOWED_HOSTS))
    state: dict = {}   # 설계 의도 2 — conn(setup.Connection), key, priority, warnings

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
        return templates.TemplateResponse(request, "setup.html", {"guest": True, "bts": None, "lan": False, "user": None, "todo_count": 0,
                                                                   "me_name": "", "step": step, "conn": conn, "kinds": setup.KINDS,
                                                                   "move_files": setup.MOVE_FILES, "existing": setup.existing_mapping(),
                                                                   **ctx}, status_code=status_code)

    @app.get("/")
    def root():
        return RedirectResponse("/setup", status_code=303)

    @app.get("/setup", response_class=HTMLResponse)
    def start(request: Request):
        return page(request, "start")

    @app.post("/setup/start", response_class=HTMLResponse)
    async def choose(request: Request):
        choice = _str(await request.form(), "choice")
        if choice == "skip":
            on_done(False)
            return page(request, "skipped")
        if choice == "have":
            return page(request, "have")
        return page(request, "bts")

    @app.post("/setup/bts", response_class=HTMLResponse)
    async def bts(request: Request):
        form = await request.form()
        state.clear()   # 뒤로 가기로 다시 연결하면 지난 프로젝트·우선순위를 버린다
        try:
            if setup.existing_mapping():   # setup 설계 의도 2 — 이미 있는 설정은 확인만
                state["conn"] = await run_in_threadpool(setup.from_existing, store)
                state["priority"], state["warnings"] = await run_in_threadpool(setup.review, state["conn"], "", store)
                return page(request, "account", warnings=state["warnings"])
            state["conn"] = await run_in_threadpool(setup.connect, _str(form, "kind"), _str(form, "base_url"),
                                                    _str(form, "email"), _str(form, "token"), store)
        except setup.SetupError as e:
            return page(request, "bts", 400, error=str(e), form={k: _str(form, k) for k in ("kind", "base_url", "email")})
        return page(request, "project")

    @app.post("/setup/project", response_class=HTMLResponse)
    async def project(request: Request):
        if "conn" not in state:
            return page(request, "bts")
        key = _str(await request.form(), "key")
        try:
            chosen = setup.project(state["conn"], key)
            state["priority"], state["warnings"] = await run_in_threadpool(setup.review, state["conn"], key, store)
        except setup.SetupError as e:
            return page(request, "project", 400, error=str(e))
        state["key"] = chosen.key
        return page(request, "account", chosen=chosen, warnings=state["warnings"])

    @app.post("/setup/finish", response_class=HTMLResponse)
    async def finish(request: Request):
        if "priority" not in state:
            return page(request, "bts")
        form = await request.form()
        conn, key, chosen = state["conn"], state.get("key", ""), None
        try:
            chosen = None if conn.existing else setup.project(conn, key)
            await run_in_threadpool(setup.save, conn, key, _str(form, "issue_type"), state["priority"], _str(form, "id"),
                                    _str(form, "name"), _str(form, "password"), _str(form, "password2"))
        except setup.SetupError as e:
            return page(request, "account", 400, error=str(e), chosen=chosen, warnings=state["warnings"],
                        form={k: _str(form, k) for k in ("id", "name", "issue_type")})
        state.clear()   # 토큰을 메모리에 더 두지 않는다
        on_done(True)
        return page(request, "done")

    return app
