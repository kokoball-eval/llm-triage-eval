"""트리아지 작업자 — 접수된 리포트를 한 번에 한 건씩 측정한 파이프라인(triage)에 넣는다.

[설계 의도]
1. 작업자는 하나이고 차례대로 처리한다. 8GB GPU 에 모델 하나를 올려 쓰므로 동시에 여러 건을 부르면 느려지고,
   실행 조건(동시 요청)도 측정 때와 달라진다. 화면은 접수만 하고 바로 돌아오며, 상세 화면이 상태를 다시 읽는다.
2. 트리아지는 triage_eval.triage.pipeline.triage() 를 그대로 호출한다. 프롬프트·체크리스트·안전장치를 서비스에서
   고치지 않는다. 처리 구성 지문(run_config)을 결과와 함께 저장해, 어떤 구성이 낸 판정인지 남긴다. 구성(setup, config.SERVICE)과 지문은
   작업자를 만들 때 한 번만 정하고, 처리와 기록이 같은 setup 을 쓴다. 따로 적으면 처리한 구성과 기록이 달라질 수 있다. 경계 질문
   (boundary)과 폐기 확인 교정(fix)에는 경고(10)가 읽은 것과 같은 규칙을 넘긴다.
3. 실패는 숨기지 않는다. 모델 호출 실패(success=False)나 예외는 "실패" 상태와 오류 내용으로 남기고 다음 건으로 넘어간다.
4. 서버가 꺼지면 "트리아지 중"이던 한 건과 "접수"로 기다리던 건이 남는다. 다시 켤 때 처리하던 건은 "실패"(중단됨)로 바꿔
   사람이 [다시 시도]로 처리하게 한다. 그 건이 중단 원인일 수 있어 조용히 다시 돌리지 않는다. 기다리던 건은 시작하지도 않았으니
   들어온 순서대로 다시 줄 세운다. 처음에는 모두 실패로 바꿨는데, 수백 건이 밀려 있으면 사람이 하나씩 다시 눌러야 했다.
5. 작업자 스레드는 죽으면 안 된다. 상태 기록(DB 잠김 등)까지 실패해도 그 건만 실패로 남기거나 기록을 남기고 다음 건으로
   넘어간다. 스레드가 멈추면 뒤에 들어온 리포트가 모두 "접수"에 쌓인 채 아무 표시 없이 멈추기 때문이다.
6. 첫 실행 설정이 모델 준비를 미리 알린다(model_state). 확인하지 않으면 설정을 다 마치고 넣은 첫 리포트가 "실패"로 나와야 모델이
   없는 줄 안다. 모델을 부르지 않고 설치 목록만 읽는다. 모델 서버를 아는 곳을 늘리지 않으려고 여기에 둔다(tests/test_structure.py).
   Ollama 가 연결만 받고 답하지 않아도 화면이 멈추지 않게 3초까지만 기다린다.
7. 첫 실행 설정의 [모델 받기]는 터미널을 모르는 사람도 모델을 받게 한다(2026-12-24 검토자 결정). 사람이 눌렀을 때만 뒤에서 받고 화면은
   진행률을 읽기만 한다. 한 번에 하나만 돌고(두 번 눌러도 하나), 설정을 마쳐 서버가 바뀌어도 같은 프로세스라 이어진다(DOWNLOAD).
   프로그램을 끄면 멈춘다. 다시 누르면 Ollama 가 받던 곳부터 잇는다.
8. 모델이 쓴 글 두 칸은 초안에 넣지 않는다(review 설계 의도 12). 업데이트 전에 처리해 검토 대기나 등록 실패로 남은 건은 옛 모델 글을
   갖고 있어, 서버를 켤 때 화면 요청을 받기 전에 새 방식으로 바꾼다. 등록 완료·폐기는 이력이라 바꾸지 않는다. 달라지는 칸만 저장해
   여러 번 켜도 결과가 같다.
9. 고정 문구 파일은 작업자를 만들 때 읽는다. 작업자 스레드를 켜지 않는 시험에서도 등록 화면이 같은 문구를 쓰게 하려는 것이다.
10. 검토하는 사람에게 먼저 확인할 곳을 알리려고 걸린 경로 규칙의 코드를 모은다(_hits). 규칙은 평가가 쓴 route.py 의 함수와 파일을
   그대로 부르고, 조건도 평가(evaluation/performance.log_routes)와 같다. R1 만 다르다. 평가는 모델 답 전체의 형식을 보고, 여기서는 새로
   채운 초안의 형식을 본다(보고서/v2.2.0_계획.md §4.2). 여기서는 판정만 하고 문장은 routing.py 가 정한다. 규칙 파일도 작업자를 만들 때
   읽어, 파일이 깨졌으면 서버를 시작하기 전에 멈춘다(cli 설계 의도 11). 업데이트 전에 처리한 건에도 채운다. 경고는 모델의 첫 제안을
   보는 것이라 사람이 칸을 고쳐도 다시 계산하지 않고 등록을 막지도 않는다.
11. 규칙 파일의 표 자리에 숫자나 글이 있으면 읽는 함수가 TypeError·AttributeError 를 낸다. 그대로 두면 cli 가 잡지 못해 이유 없이 멈춘다.
   어느 파일이 왜 틀렸는지 담은 ValueError 로 바꾼다(_read). 읽는 함수는 평가와 함께 쓰는 측정 코드라 고치지 않는다.
12. AI 모델이 없거나 Ollama 가 꺼져 있으면 처리를 시작하지 않고 "접수"로 기다린다(보고서/v2.2.0_계획.md §2.5). 업데이트로 모델이 바뀌면 이미 쓰던
   PC 에는 새 모델이 없어, 그대로 두면 모든 접수가 "실패"가 된다. config.MODEL_CHECK_SEC 마다 설치 목록만 보다가(model_state) 모델이 보이면
   들어온 순서대로 처리한다. 건을 줄에서 꺼내기 전에 기다리므로 다시 넣을 것이 없고, 화면이 아니라 직접 받아도 같다. 한 번 확인한 뒤에는
   다시 보지 않는다. 그 뒤에 Ollama 가 꺼지면 "실패"로 남기고 사람이 [다시 시도]를 누른다(3). 마지막으로 본 상태는 model 에 두고 화면은 이
   값만 읽는다. 요청마다 확인하면 Ollama 가 답하지 않을 때 모든 화면이 3초씩 멈춘다.
"""

import queue
import threading
import time
from pathlib import Path

from triage_eval import llm
from triage_eval.config import SERVICE, V17_1A2_QUESTIONS, V17_1A_RULES, V17_6_INJECTION, V17_7A_TICKET, V18_0A_CRITERIA, rel
from triage_eval.contracts import enum_errors, parse_response
from triage_eval.triage import boundary, route
from triage_eval.triage.pipeline import run_config, triage
from triage_service import config, flow, review
from triage_service.contracts import Report
from triage_service.store import Store

INTERRUPTED = "서버가 처리 도중 다시 시작되어 중단됨 — [다시 시도]로 다시 처리하세요"


def model_state(client_factory=lambda: llm.ollama.Client(timeout=3)) -> str:
    """설계 의도 6 — "ready"(설치됨) | "missing"(모델 없음) | "off"(Ollama 에 연결하지 못함)."""
    try:
        return "ready" if any(m["model"] == SERVICE["model"] for m in client_factory().list()["models"]) else "missing"
    except Exception:
        return "off"


class Download:
    """설계 의도 7 — running 이면 받는 중. done·total 은 바이트, error 는 마지막 실패 이유."""

    def __init__(self, client_factory=llm.client):
        self.client_factory = client_factory
        self.lock = threading.Lock()
        self.running, self.done, self.total, self.error = False, 0, 0, ""

    @property
    def percent(self) -> int:
        return self.done * 100 // self.total if self.total else 0

    def start(self) -> None:
        with self.lock:
            if self.running:
                return
            self.running, self.done, self.total, self.error = True, 0, 0, ""
        threading.Thread(target=self._run, name="model-download", daemon=True).start()

    def _run(self) -> None:
        parts = {}   # 조각(digest)마다 (받은 양, 전체) — 조각이 차례로 나타나 합쳐서 센다
        try:
            for p in self.client_factory().pull(SERVICE["model"], stream=True):
                if p.get("digest") and p.get("total"):
                    parts[p["digest"]] = (p.get("completed") or 0, p["total"])
                    self.done, self.total = (sum(x) for x in zip(*parts.values()))
        except Exception as e:
            self.error = str(e)[:300] or type(e).__name__
        finally:
            self.running = False


DOWNLOAD = Download()


def _read(load, path: Path):
    """설계 의도 11 — path 는 load 가 기본으로 읽는 파일이다. 오류에 이름을 적는 데만 쓴다."""
    try:
        return load()
    except (TypeError, AttributeError) as e:
        raise ValueError(f"{rel(path)} 의 모양이 다릅니다 ({type(e).__name__}: {e})") from e


class Worker:
    def __init__(self, store: Store, client_factory=llm.client):
        self.store = store
        self.client_factory = client_factory
        self.ticket = _read(route.load_ticket, V17_7A_TICKET)   # 설계 의도 9
        self.rules = _read(route.load_rules, V17_1A_RULES)   # 설계 의도 10
        self.injection, self.conflict = _read(route.load_injection, V17_6_INJECTION), _read(route.load_conflict, V18_0A_CRITERIA)
        self.setup = {**SERVICE, "boundary": {"rules": self.rules, "qs": _read(boundary.load_questions, V17_1A2_QUESTIONS)},   # 설계 의도 2
                      "fix": {"rules": self.rules, "injection": self.injection, "conflict": self.conflict}}
        self.pipeline = run_config(**self.setup)
        self.model: str | None = None   # 설계 의도 12 — 마지막으로 본 model_state(). None 은 아직 보지 않음
        self.client = None
        self.jobs: queue.Queue[int] = queue.Queue()
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        if self.thread and self.thread.is_alive():   # 설계 의도 1 — 두 번 불려도 작업자는 하나(GPU 동시 호출 금지)
            return
        self.recover()
        self.thread = threading.Thread(target=self._loop, name="triage-worker", daemon=True)
        self.thread.start()

    def submit(self, rid: int) -> None:
        self.jobs.put(rid)

    def _loop(self) -> None:
        """설계 의도 5·12 — 모델이 준비될 때까지 기다린 뒤 차례로 처리한다. 한 건에서 어떤 오류가 나도 다음 건으로 넘어간다."""
        while (state := model_state()) != "ready":
            self.model = state
            time.sleep(config.MODEL_CHECK_SEC)
        self.model = state
        while True:
            rid = self.jobs.get()
            try:
                self.process(rid)
            except Exception as e:
                print(f"[작업자] 리포트 {rid} 처리 중 기록 실패: {e!r}")

    def recover(self) -> None:
        """설계 의도 4·8·10 — 처리 중에 멈춘 건은 실패로 바꾸고, 업데이트 전에 처리한 건의 글 칸과 경고를 채우고, 기다리던 건은 다시 줄 세운다."""
        for rec in self.store.list(flow.TRIAGING):
            self.store.move(rec["id"], flow.FAILED, failed_step="트리아지", error=INTERRUPTED)
        for rec in self.store.list(flow.REVIEW) + self.store.list(flow.FAILED):
            if rec["model_fields"] is None:   # 트리아지에 실패한 건. 빈 {} 는 답을 한 칸도 못 읽은 건이라 형식 오류로 알려야 한다
                continue
            codes = self._hits(rec["report"], rec["model_fields"], rec["result"] or {})
            if new := review.refresh(rec, self.ticket, codes):
                self.store.rewrite(rec["id"], rec["state"], **new)
        for rec in reversed(self.store.list(flow.RECEIVED)):   # list 는 번호 큰 순
            self.submit(rec["id"])

    def _hits(self, report: Report, fields: dict[str, str], result: dict) -> list[str]:
        """설계 의도 10 — 모델이 채운 칸(fields)과 triage() 결과(result)에 걸린 규칙 코드. 코드마다 문장이 routing.TEXT 에 있다."""
        inp, strict = report.to_item()["input"], not enum_errors(fields)   # 글 두 칸은 초안이 늘 형식에 맞게 채우므로 판단 칸만 본다
        # 여기 온 건은 모두 답을 받은 건이다. 결과가 비어 있는 옛 건이 형식 오류(R1)로 보이지 않게 success 는 결과에서 읽지 않는다
        codes = route.route(inp, review.to_text(fields), success=True, strict_pass=strict, rules=self.rules)
        if "R0" in codes:   # 이유가 다른 두 값이라 문장도 둘이다. 셋째 값이 생기면 아무 문장이나 붙이지 않고 멈춘다
            if fields["우선순위"] not in ("Critical", "판단보류"):
                raise ValueError(f"R0 문장이 정해지지 않은 우선순위: {fields['우선순위']!r}")
            codes[codes.index("R0")] = f"R0 {fields['우선순위']}"
        if result.get("boundary_flagged"):
            codes.append("R6 예" if "예" in ((result.get("boundary") or {}).get("answers") or {}).values() else "R6 못 읽음")
        if route.injection(inp, self.injection):   # 원문만 보는 규칙이라 형식 오류(R1)와도 함께 걸린다
            codes.append("R9")
        if strict and (code := route.conflict(fields["분류"], fields["처리"], self.conflict)):   # R10a~R10e 가운데 하나
            codes.append(code)
        changed = (("M2", "critical_upgraded"), ("폐기로 바꿈", "discard_fixed"), ("폐기 막음", "discard_held"))
        return codes + [code for code, key in changed if result.get(key)]

    def process(self, rid: int) -> None:
        """한 건을 트리아지하고 검토 대기로 보낸다. 실패하면 실패 상태로 남긴다 (설계 의도 2·3)."""
        try:
            rec = self.store.move(rid, flow.TRIAGING)
            if self.client is None:
                self.client = self.client_factory()
            result = triage(self.client, rec["report"].to_item(), **self.setup)
            if not result.get("success"):
                self.store.move(rid, flow.FAILED, result=result, failed_step="트리아지",
                                error=f"모델 호출 실패: {result.get('error_message')}")
                return
            model = parse_response(result["response_text"])
            self.store.move(rid, flow.REVIEW, pipeline=self.pipeline,
                            **review.draft(rec["report"], model, result, self.ticket, self._hits(rec["report"], model, result)))
        except Exception as e:   # 설계 의도 3
            current = self.store.get(rid)
            if current and current["state"] in flow.PENDING:
                self.store.move(rid, flow.FAILED, failed_step="트리아지", error=f"트리아지 중 오류: {e}")
