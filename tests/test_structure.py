"""구조 시험 — 영역 사이의 의존 방향과 시험 환경의 안전장치를 확인한다.

[설계 의도]
1. 의존 방향은 코드의 import 를 읽어 확인한다(ast, 실행하지 않음). AGENTS.md 의 "한 입구" 규칙(모델 호출·트리아지,
   BTS 어댑터)과 층 구분(계약이 가장 아래, 화면이 가장 위)을 사람이 기억하지 않아도 시험이 지키게 한다.
   KANT 4차 프로젝트의 저장소 규약 시험에서 가져온 방식이다(문서/고도화_후보.md 후보 14).
2. 측정 패키지(triage_eval)는 서비스를 부르지 않는다. 측정은 서비스와 상관없이 재현돼야 하기 때문이다.
3. 시험 중 실제 HTTP 차단(conftest.no_real_http)이 정말 동작하는지도 여기서 확인한다. 차단이 조용히 풀리면 시험이
   실제 Jira 에 티켓을 만들어도 알 수 없다(후보 12).
"""

import ast
from pathlib import Path

import httpx
import httpx2
import pytest

SRC = Path(__file__).resolve().parent.parent / "src"


def imports() -> dict[str, set[str]]:
    """{모듈 이름: 그 모듈이 부르는 이름들}. `from a.b import c` 는 a.b 와 a.b.c 를 모두 적는다(c 가 모듈일 수 있다)."""
    found = {}
    for path in SRC.rglob("*.py"):
        mod = ".".join(path.relative_to(SRC).with_suffix("").parts).removesuffix(".__init__")
        names = found.setdefault(mod, set())
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level:
                RELATIVE.append(f"{mod}: from {'.' * node.level}{node.module or ''} import ...")
            elif isinstance(node, ast.ImportFrom) and node.module:
                names.add(node.module)
                names.update(f"{node.module}.{a.name}" for a in node.names)
    return found


RELATIVE: list[str] = []
GRAPH = imports()


def test_no_relative_imports():
    """상대 import 는 위 규칙들이 읽지 못한다. 하나라도 생기면 규칙이 조용히 통과하므로 막는다(지금 코드는 모두 절대 import)."""
    assert RELATIVE == []


def callers(target: str) -> set[str]:
    """target(또는 그 아래 모듈)을 부르는 모듈들."""
    return {m for m, names in GRAPH.items() if any(n == target or n.startswith(target + ".") for n in names)}


def test_eval_package_does_not_use_service():
    assert {m for m in callers("triage_service") if m.startswith("triage_eval")} == set()


@pytest.mark.parametrize("target", ["triage_eval.llm", "triage_eval.triage"])
def test_model_and_triage_have_one_entrance(target):
    assert {m for m in callers(target) if m.startswith("triage_service")} == {"triage_service.worker"}


def test_web_is_the_top_layer():
    assert {m for m in callers("triage_service.web") if not m.startswith("triage_service.web")} == {
        "triage_service.cli", "triage_service.timing", "triage_service.operation"}   # 뒤의 둘은 측정용 서버(timing 설계 의도 4, operation 설계 의도 1)


@pytest.mark.parametrize("adapter", ["jira", "redmine", "fake", "common"])   # clients(접속 클라이언트)는 링크 가져오기(intake/bts.py)가 같은 토큰·주소로 이슈를 읽으려고 함께 쓴다
def test_bts_adapters_only_inside_bts_package(adapter):
    inside = lambda m: m == "triage_service.bts" or m.startswith("triage_service.bts.")   # noqa: E731
    assert {m for m in callers(f"triage_service.bts.{adapter}") if not inside(m)} == set()


def test_contracts_is_the_bottom_layer():
    assert {n for n in GRAPH["triage_service.contracts"] if n.startswith("triage_service")} == set()


@pytest.mark.parametrize("mod", [httpx, httpx2], ids=["httpx", "httpx2"])
def test_real_http_is_refused_in_tests(mod):
    with pytest.raises(RuntimeError, match="시험 중 실제 HTTP 금지"):
        mod.Client().get("http://127.0.0.1:3000/issues.json")


def test_openai_adapter_cannot_reach_the_network_in_tests(monkeypatch, tmp_path):
    """(v2.3.0 A-1) 키가 있는 PC 에서 시험을 돌려도 OpenAI 로 요청이 나가지 않는다."""
    from triage_eval import llm
    from triage_eval.evaluation.openai_probe import BASE
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    client = llm.OpenAIClient("gpt-6-luna", allow_dummy=True, ledger=llm.BudgetLedger(tmp_path / "장부.jsonl"))
    with pytest.raises(RuntimeError, match="시험 중 실제 HTTP 금지: POST https://api.openai.com/v1/chat/completions"):
        client.generate("gpt-6-luna", BASE, {"temperature": 0.2, "num_predict": 8})
