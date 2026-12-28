"""pytest 공통 준비물.

- src/ 는 pyproject.toml 의 [tool.pytest.ini_options] pythonpath 설정으로 import 경로에 들어간다.
- 시험은 저장소의 실제 기록을 "읽기만" 한다. 파일이 필요하면 pytest 가 주는 임시 폴더(tmp_path)에 쓴다.
- 화면을 열 때의 자동 동기화(sync 설계 의도 10)는 기본으로 끈다. 뒤에서 도는 동기화가 시험 도중 DB 를 바꾸면 결과가
  실행마다 달라진다. 자동 동기화 시험(test_auto_sync.py)만 켠다.
- 시험은 실제 HTTP 를 보내지 않는다(no_real_http). 실수로 실제 Jira·Redmine 에 티켓을 만들거나 Ollama 를 부르지 않게
  httpx·httpx2 의 실제 전송을 막는다. 소켓이 아니라 전송 단계에서 막는 것은 Windows 의 비동기 처리가 내부적으로
  127.0.0.1 에 접속하기 때문이다(127.0.0.1 을 열어 두면 로컬 Redmine 도 열린다). 녹화 응답(MockTransport)·화면 시험
  (TestClient)은 다른 전송이라 그대로 돈다.
- 작업자가 처리하기 전에 보는 모델 준비 확인(worker 설계 의도 12)은 "준비됨"으로 답한다(model_is_ready). 실제로 물으면 위의 차단 때문에
  "off" 가 되어 작업자가 끝없이 기다린다. 작업자가 부르는 이름만 바꾸므로, 함수를 가져다 부르는 시험(test_setup.py)·첫 실행 화면·cli 는 실제
  함수를 본다. 기다리는 시험(test_model_wait.py)은 이 값을 다시 바꾼다.
"""

import json
from pathlib import Path

import httpx
import httpx2
import pytest

from triage_eval.config import DEV_INPUTS
DEV = json.loads(DEV_INPUTS.read_text(encoding="utf-8"))
NO_ALL = {f"q{i}": "아니오" for i in range(1, 7)}


@pytest.fixture(autouse=True)
def no_auto_sync(monkeypatch):
    from triage_service import config
    monkeypatch.setattr(config, "AUTO_SYNC_MINUTES", None)
    monkeypatch.setattr(config, "USERS_PATH", config.ROOT / "설정" / "시험에서는_없는_사용자.toml")   # 이 PC 의 실제 사용자 파일이 시험에 끼지 않게


@pytest.fixture(autouse=True)
def model_is_ready(monkeypatch):
    from triage_service import worker
    monkeypatch.setattr(worker, "model_state", lambda: "ready")


def _refuse(self, request, *args, **kwargs):
    raise RuntimeError(f"시험 중 실제 HTTP 금지: {request.method} {request.url}")


@pytest.fixture(autouse=True)
def no_real_http(monkeypatch):
    for mod in (httpx, httpx2):
        monkeypatch.setattr(mod.HTTPTransport, "handle_request", _refuse)
        monkeypatch.setattr(mod.AsyncHTTPTransport, "handle_async_request", _refuse)


class FakeClient:
    """정답 라벨로 응답하는 가짜 모델. 체크리스트·경계 질문에는 answers 로, answers 에 없는 칸은 "아니오"로 답한다."""

    def __init__(self, answers=None, override=None, answers_for=None):
        self.answers = answers or NO_ALL
        self.answers_for = answers_for or {}   # 문항별 체크리스트 답 (없으면 answers)
        self.override = override or {}
        self.prompts = []
        self.by_title = {i["input"]["title"]: i for i in DEV["items"] if i["split"] == "dev"}

    def generate(self, model, prompt, options=None, think=None, keep_alive=None, format=None):
        if keep_alive == 0:
            return {}
        self.prompts.append(prompt)
        report = prompt.rsplit("\n[리포트]\n", 1)[1]
        item = next((it for t, it in self.by_title.items() if f"[제목] {t}\n" in report), None)
        if "[Critical 확인 질문]" in prompt or "[경계 상황 확인 질문]" in prompt:
            ans = self.answers_for.get(item["id"], self.answers) if item else self.answers
            ans = {k: ans.get(k, "아니오") for k in format["properties"]}   # 판마다 묻는 칸이 다르다(v4 는 질문 7까지)
            return {"response": json.dumps(ans, ensure_ascii=False), "eval_count": 10, "eval_duration": 10**8,
                    "load_duration": 0, "prompt_eval_count": 3000}
        if item is None:
            text = "[요약]: 워밍업"
        else:
            lb = item["labels"]
            v = {f: lb[f][0] if lb[f] else "해당 없음" for f in ["분류", "모듈", "우선순위", "재현 정보", "발생 빈도", "처리"]}
            v.update(self.override.get(item["id"], {}))
            text = "\n".join([f"[요약]: {item['input']['title']}"] + [f"[{k}]: {x}" for k, x in v.items()]
                             + ["[누락 정보 및 권장 조치]: " + (" / ".join(lb["must_request"] + lb["must_recommend"]) or "없음")])
        return {"response": text, "eval_count": 100, "eval_duration": 10**9, "load_duration": 0, "prompt_eval_count": 2000}

    def ps(self):
        return {"models": []}

    def list(self):
        return {"models": []}


@pytest.fixture
def write_json(tmp_path):
    """dict 를 임시 폴더의 JSON 파일로 저장하고 경로를 돌려주는 도우미."""
    def _write(name: str, payload: dict) -> Path:
        path = tmp_path / name
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path
    return _write
