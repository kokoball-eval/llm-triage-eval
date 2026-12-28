"""운용 점검 시험 — 시작 조건, 120건 집계, 판정, 쉰 뒤 1건 (보고서/v2.2.0_계획.md §2.4). 모델은 호출하지 않는다.

공개된 개발용 글과 가짜 모델로 돌린다. 실제 v18 파일과 결과 폴더는 건드리지 않는다. 서비스를 아직 바꾸지 않았으므로 candidate 준비물이 작업자에
후보 구성을 넣는다. 교체 커밋에서는 그 준비물의 구성을 지우고 실제 서비스 구성으로 같은 시험을 통과해야 한다.
"""

import copy
import json
import re
import socket
import subprocess
import threading
import urllib.request

import psutil
import pytest
from fastapi.testclient import TestClient

from conftest import DEV, FakeClient
from triage_eval import llm
from triage_eval.config import V17_1A2_QUESTIONS
from triage_eval.evaluation.criteria import lf_sha256
from triage_eval.evaluation.fix_a2 import fix_tables
from triage_eval.evaluation.swap import load_criteria, read, stale
from triage_eval.triage import boundary, checklist, route
from triage_eval.triage.pipeline import run_config
from triage_service import config, flow
from triage_service import operation as O
from triage_service.contracts import Report
from triage_service.store import Store
from triage_service.timing import report_of
from triage_service.worker import Worker

CRITERIA = load_criteria()
CAND, OP = CRITERIA["candidate"], CRITERIA["operation"]
SETUP = {"model": CAND["model"], "m2": CAND["m2"], "boundary": {"rules": route.load_rules(), "qs": boundary.load_questions()}, "fix": fix_tables()}
SEC = 10**9
STAGES = ("답", "칸 재요청", "Critical 확인", "폐기 확인", "0-a2 교정", "경계 질문")


def changed(item: dict, **labels) -> dict:
    return {**item, "labels": {**item["labels"], **{k: [v] for k, v in labels.items()}}}


DEVS = [i for i in DEV["items"] if i["split"] == "dev"]
BY_ID = {i["id"]: i for i in DEVS}
R10A = "A17"      # 무관인데 CS 응대로 답한 글 — 0-a2 교정의 대상
BROKEN = "A19"    # 허용 값 밖으로 답한 글 — 칸 재요청의 대상
FEW = [BY_ID[k] for k in (R10A, BROKEN, "A16", "A18")] + [i for i in DEVS if i["labels"]["분류"][0] == "결함"][:4]


class Model(FakeClient):
    """후보 모델 자리의 가짜 모델. 120건(count) 도중 stage 의 첫 호출 하나만 damage 로 망가뜨린다."""

    def __init__(self, count=len(FEW), stage=None, damage=None):
        super().__init__(override={R10A: {"처리": "CS 응대"}, BROKEN: {"우선순위": "높음"}})
        self.count, self.stage, self.damage, self.hit, self.sent, self.loaded = count, stage, damage, [], 0, []
        self.load = {"워밍업": 8 * SEC, "쉰 뒤": 9 * SEC}   # 정상이다. 5분을 쉬면 Ollama 가 모델을 내린다
        self.dead = ()   # 모든 호출이 실패할 단계
        self.digest = CAND["digest"] + "ff"

    @property
    def phase(self) -> str:
        return "워밍업" if self.sent <= 1 else "120건" if self.sent <= self.count + 1 else "쉰 뒤"

    def generate(self, model, prompt, options=None, think=None, keep_alive=None, format=None):
        kind = ("Critical 확인" if "[Critical 확인 질문]" in prompt else "경계 질문" if "[경계 상황 확인 질문]" in prompt else
                "칸 재요청" if "[이전 응답]" in prompt else "답" if "[확인 질문]" not in prompt else
                "0-a2 교정" if f"[제목] {BY_ID[R10A]['input']['title']}\n" in prompt else "폐기 확인")
        self.sent += kind == "답"
        if self.phase in self.dead:
            raise ConnectionError("끊김")
        out = super().generate(model, prompt, options, think, keep_alive, format)
        if kind == "답":
            out["load_duration"] = self.load.get(self.phase, 0)
        if self.phase == "120건" and kind == self.stage and not self.hit:
            self.hit.append(kind)
            if self.damage == "실패":
                raise ConnectionError("끊김")
            out["load_duration"] = self.damage
        return out

    def ps(self):
        return {"models": self.loaded}

    def list(self):
        return {"models": [{"model": CAND["model"], "digest": self.digest}]}


class Web(TestClient):
    """실제 서버 대신 여는 화면. 연 주소와 상태를 남긴다."""
    seen: list = []

    def __init__(self, app):
        super().__init__(app, base_url=f"http://{config.HOST}")

    def get(self, path, **kw):
        out = super().get(path, **kw)
        self.seen.append((path, out.status_code))
        return out


@pytest.fixture
def ready(monkeypatch, tmp_path):
    """시작 조건을 모두 갖춘 PC. 결과 폴더는 임시 폴더이고 아직 없다."""
    c = copy.deepcopy(CRITERIA)
    c["data"]["v18_out"] = str(tmp_path / "2.2.0")
    monkeypatch.setattr(O, "load_criteria", lambda: c)
    monkeypatch.setattr(O, "items", lambda c: BY_ID)
    monkeypatch.setattr(O, "code_version", lambda: "0" * 40)
    monkeypatch.setattr(O, "in_use", lambda: False)
    monkeypatch.setattr(O, "serve", Web)
    monkeypatch.setattr(O.environment, "gpu_used_mib", lambda: 900.0)
    monkeypatch.setattr(O.environment, "on_ac_power", lambda: True)
    monkeypatch.setattr(O.environment, "ollama_version", lambda: c["data"]["ollama_version"])
    monkeypatch.setattr(O, "TICK", 0.005)
    monkeypatch.setattr(O, "REST_SEC", 0)
    monkeypatch.setattr(O, "UNLOAD_SEC", 0.05)
    monkeypatch.setattr(Web, "seen", [])
    c["folder"] = tmp_path / "2.2.0"
    return c


@pytest.fixture
def candidate(monkeypatch):
    """교체한 뒤의 작업자. 돌려주는 함수에 가짜 모델을 넣는다."""
    real, model = Worker.__init__, []

    def init(self, store, client_factory=None):
        real(self, store, client_factory or (lambda: model[-1]))
        self.setup, self.pipeline = SETUP, run_config(**SETUP)
    monkeypatch.setattr(Worker, "__init__", init)
    return lambda m: model.append(m) or m


def saved(c: dict) -> dict:
    return json.loads((c["folder"] / config.OPERATION_RESULT).read_text(encoding="utf-8"))


def few(c: dict, model: Model) -> dict:
    """여덟 건만 돌린 결과. 정답 건수 기준(41)에는 늘 못 미치므로 다른 항목을 볼 때만 쓴다."""
    out = {"판정": O.VOID}
    O.run(c, FEW, c["folder"], model, out)
    return out


# ── 시작 조건 ────────────────────────────────────────────────

def test_service_before_the_swap_is_refused_without_asking_ollama_or_writing(monkeypatch, capsys):
    """지금 서비스 구성(qwen2.5:7b, M2 v1)에서는 실제 명령이 아무것도 하지 않고 끝난다. 교체 커밋에서는 구성을 되돌려 놓고 확인하도록 고친다."""
    folder = O.ROOT / CRITERIA["data"]["v18_out"]
    before = sorted(folder.iterdir()) if folder.exists() else None
    for name in ("items", "not_ready", "run"):
        monkeypatch.setattr(O, name, lambda *a, name=name: pytest.fail(f"{name} 까지 가면 안 된다"))
    assert O.main([]) == 2
    out = capsys.readouterr().out
    assert all(line in out for line in ("model: 서비스 qwen2.5:7b, 후보 gemma4:12b", "m2: 서비스 v1, 후보 v4", "boundary: 서비스 False", "fix_a2: 서비스 False"))
    assert "만든 파일은 없습니다" in out and (sorted(folder.iterdir()) if folder.exists() else None) == before


@pytest.mark.parametrize("key, value", [("model", "qwen2.5:7b"), ("m2", "v1"), ("boundary", None), ("fix", None), ("prompt", "v2.5")])
def test_one_different_part_is_enough_to_refuse(key, value):
    assert O.other_setup(CAND, run_config(**SETUP)) == []
    assert len(O.other_setup(CAND, run_config(**{**SETUP, key: value}))) == 1


NOT_READY = {   # 이름 → (바꾸는 방법, 나올 말)
    "모델 지문": (lambda m, patch: setattr(m, "digest", "0" * 64), "모델 지문이 다릅니다: 000000000000"),
    "모델 없음": (lambda m, patch: setattr(m, "list", lambda: {"models": []}), "모델 지문이 다릅니다: None"),
    "Ollama 버전": (lambda m, patch: patch(O.environment, "ollama_version", lambda: "0.40.26"), "0.40.26 (기준 0.40.21)"),
    "올라간 모델": (lambda m, patch: setattr(m, "loaded", [{"name": "다른 모델"}]), "이미 올라가 있는 모델"),
    "VRAM 초과": (lambda m, patch: patch(O.environment, "gpu_used_mib", lambda: 1024.1), "1024.1 MiB"),
    "VRAM 재지 못함": (lambda m, patch: patch(O.environment, "gpu_used_mib", lambda: None), "None MiB"),
    "배터리": (lambda m, patch: patch(O.environment, "on_ac_power", lambda: False), "배터리"),
    "커밋 안 함": (lambda m, patch: patch(O, "code_version", lambda: "0" * 40 + "-dirty"), "커밋하지 않은 변경"),
    "포트": (lambda m, patch: patch(O, "in_use", lambda: True), "이미 쓰고 있습니다"),
    "Ollama 꺼짐": (lambda m, patch: setattr(m, "list", lambda: 1 / 0), "연결하지 못했습니다 (ZeroDivisionError)"),
    "올라간 모델을 못 읽음": (lambda m, patch: setattr(m, "ps", lambda: 1 / 0), "연결하지 못했습니다"),
}


@pytest.mark.parametrize("name", NOT_READY)
def test_unmet_condition_writes_nothing(ready, candidate, monkeypatch, capsys, name):
    model, (change, said) = candidate(Model()), NOT_READY[name]
    change(model, monkeypatch.setattr)
    assert O.main([]) == 2
    out = capsys.readouterr().out
    assert said in out and "만든 파일은 없습니다" in out and not ready["folder"].exists() and model.sent == 0


@pytest.mark.parametrize("name", [config.OPERATION_DB, config.OPERATION_RESULT])
def test_either_file_from_an_earlier_run_blocks_a_new_one(ready, candidate, capsys, name):
    model = candidate(Model())
    ready["folder"].mkdir()
    (ready["folder"] / name).write_text("앞의 기록", encoding="utf-8")
    assert O.main([]) == 2 and "이미 실행한 기록이 있습니다" in capsys.readouterr().out
    assert model.sent == 0 and [(p.name, p.read_text(encoding="utf-8")) for p in ready["folder"].iterdir()] == [(name, "앞의 기록")]


def test_exactly_the_vram_limit_can_start(ready, monkeypatch):
    monkeypatch.setattr(O.environment, "gpu_used_mib", lambda: 1024.0)
    assert O.not_ready(ready, Model())[0] == []


def test_line_endings_of_the_question_file_never_refuse(tmp_path):
    """Windows 에 새로 내려받으면 질문 파일이 CRLF 일 수 있다. 내용이 같으면 같은 구성이고, 글자가 바뀌면 막는다 (operation 설계 의도 2)."""
    lf, want = V17_1A2_QUESTIONS.read_bytes().replace(b"\r\n", b"\n"), CAND["boundary_questions_sha256"]
    crlf, other = tmp_path / "crlf.toml", tmp_path / "other.toml"
    crlf.write_bytes(lf.replace(b"\n", b"\r\n"))
    other.write_bytes(lf + b"\n")
    assert boundary.assets_sha256(crlf) != want == lf_sha256(crlf) and boundary.load_questions(crlf) == boundary.load_questions()
    assert stale([(crlf, want)]) == [] and stale([(other, want)]) != []   # 기준 파일을 읽을 때 하는 확인
    pipeline = run_config(**SETUP)
    pipeline["boundary"] = {**pipeline["boundary"], "questions_sha256": boundary.assets_sha256(crlf)}
    assert O.other_setup(CAND, pipeline) == []


def test_code_version_sees_changed_and_new_files(tmp_path, monkeypatch):
    """git 에 넣는 것을 잊은 새 파일도 막는다. 결과에 적힌 커밋에 실제로 돌린 코드가 없게 되기 때문이다."""
    monkeypatch.setattr(O, "ROOT", tmp_path)
    git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=tmp_path, check=True, capture_output=True)   # noqa: E731
    git("init")
    assert O.code_version() == "읽지 못함-dirty"   # 커밋이 없다
    (tmp_path / "a.py").write_text("1", encoding="utf-8")
    git("add", "a.py")
    git("commit", "-m", "x")
    clean = O.code_version()
    assert re.fullmatch(r"[0-9a-f]{40}", clean)
    (tmp_path / "새 파일.py").write_text("1", encoding="utf-8")
    assert O.code_version() == f"{clean}-dirty"
    (tmp_path / "새 파일.py").unlink()
    (tmp_path / "a.py").write_text("22", encoding="utf-8")
    assert O.code_version() == f"{clean}-dirty"


def test_unknown_option_does_not_start(monkeypatch):
    monkeypatch.setattr(O, "load_criteria", lambda: pytest.fail("시작하면 안 된다"))
    for args in (["--help"], ["--check"]):
        with pytest.raises(SystemExit):
            O.main(args)


# ── 후보 구성의 지문 ───────────────────────────────────────────

def test_candidate_fingerprint_matches_the_measured_logs():
    """후보 구성의 지문은 판정에 쓴 v16 기록 셋의 구성과 같고, 지금 판(v1)의 지문은 남지 않는다 (pipeline 설계 의도 16)."""
    got = json.loads(json.dumps(run_config(**SETUP)))
    for path in CRITERIA["data"]["candidate_v16_logs"]:
        rc = read(path)["metadata"]["run_config"]
        m2, fix = rc["m2_overlay"], rc["fix_overlay"]
        added = {"model": m2["model"], "m2": m2["m2"], "discard_fix_policy": fix["policy"],
                 "boundary": {"policy": "보고서/v1.7_1a2_계획.md", "questions_sha256": m2["boundary_questions_sha256"]}}
        assert got == {k: rc[k] for k in run_config()} | added
    assert checklist.assets_sha256("v1") not in json.dumps(got) and got["critical_check_policy"] == checklist.spec("v4")["policy"]


def test_default_fingerprint_keeps_its_shape():
    """인자를 주지 않으면 회귀 게이트와 비교하던 여덟 칸 그대로다."""
    assert set(run_config()) == {"prompt_version", "system_prompt_sha256", "method", "method_assets_sha256", "guardrail_version", "retry_policy",
                                 "discard_check_policy", "critical_check_policy"}
    assert run_config(model="qwen2.5:7b", m2="v1") == {**run_config(), "model": "qwen2.5:7b"}


# ── 120건 ────────────────────────────────────────────────────

def test_whole_run_passes_and_leaves_only_numbers(ready, candidate, capfd):
    """실제 명령으로 처음부터 끝까지. 결과 파일과 출력에는 글·제목·문항 번호가 없고, 파일은 정해 둔 둘뿐이다."""
    model = candidate(Model(len(DEVS)))
    assert O.main([]) == 0
    printed, out = "".join(capfd.readouterr()), saved(ready)
    assert out["판정"] == O.PASS and all(out["넘음"].values()) and out["기록"]["건수"] == len(DEVS) == 63
    assert out["값"]["핵심 3칸 모두 정답"] == 61   # 일부러 다르게 답하게 한 두 건을 뺀 값
    assert out["쉰 뒤 1건"] | {"쉰 시간(초)": 0} == {"쉰 시간(초)": 0, "모델이 내려감": True, "처리됨": True, "모델 적재(초)": 9.0,
                                             "걸린 시간(초)": out["쉰 뒤 1건"]["걸린 시간(초)"]}
    assert out["구성"] == json.loads(json.dumps(run_config(**SETUP))) and out["코드"] == "0" * 40
    assert {p.name for p in ready["folder"].iterdir()} == {config.OPERATION_DB, config.OPERATION_RESULT}
    assert out["기록"]["모델 호출"] > 2 * len(DEVS) and out["기록"]["화면을 연 횟수"] > 0 == out["기록"]["열지 못한 화면"]
    results = [r["result"] for r in Store(ready["folder"] / config.OPERATION_DB).list()]
    assert any("boundary" in r for r in results) and not any(r.get("boundary_flagged") for r in results)   # 경계 질문까지 묻고 읽었다
    no_text(printed + json.dumps(out, ensure_ascii=False))
    assert "운용 점검: 통과" in printed and "| 재적재 | 0 | 0 이하 | 통과 |" in printed
    before = saved(ready)
    assert O.main([]) == 2 and "이미 실행한 기록이 있습니다" in capfd.readouterr().out and saved(ready) == before and model.sent == len(DEVS) + 2


def no_text(text: str) -> None:
    for i in DEVS:
        assert i["input"]["title"] not in text and not any(len(line) > 9 and line in text for line in i["input"]["body"].splitlines())
    assert not re.search(r"\b[ABC]\d{2,4}\b", text)


@pytest.mark.parametrize("damage", [1.001 * SEC, None, "실패"], ids=["1초 넘게 적재", "적재 시간 없음", "실패"])
@pytest.mark.parametrize("stage", STAGES)
def test_every_kind_of_call_is_watched(ready, candidate, stage, damage):
    """어느 단계의 호출이든 재적재와 실패를 센다. 칸 재요청의 적재 시간은 처리 기록에 남지 않는다 (operation 설계 의도 3)."""
    model = candidate(Model(stage=stage, damage=damage))
    out = few(ready, model)
    want = {"호출 실패": 1, "재적재": 0} if damage == "실패" else {"호출 실패": 0, "재적재": 1}
    assert model.hit == [stage] and {k: out["값"][k] for k in want} == want
    assert [out["넘음"][k] for k in want] == [n == 0 for n in want.values()] and out["판정"] == O.FAIL
    assert out["값"]["끝나지 못한 건"] == (stage == "답" and damage == "실패")   # 확인 질문이 실패한 건은 검토 대기로 가므로 상태만 봐서는 모른다


def test_exactly_one_second_is_not_a_reload(ready, candidate):
    assert few(ready, candidate(Model(stage="답", damage=SEC)))["값"]["재적재"] == 0


def test_warm_up_and_the_last_request_stay_out_of_the_numbers(ready, candidate, monkeypatch):
    """적재 8·9초, 지연 500초, 남은 RAM 100 MiB, 호출 실패가 워밍업과 쉰 뒤에만 있으면 120건의 값은 깨끗하고 통과다."""
    model = candidate(Model(len(DEVS)))
    model.dead = ("쉰 뒤",)
    real = llm.generate

    def slow(*a, **k):
        out = real(*a, **k)
        return {**out, "elapsed_sec": 1.0 if model.phase == "120건" else 500.0}
    free = lambda: 4096 if model.phase == "120건" or threading.current_thread().name != "triage-worker" else 100   # noqa: E731
    monkeypatch.setattr(llm, "generate", slow)
    monkeypatch.setattr(psutil, "virtual_memory", lambda: type("M", (), {"available": free() * 2**20})())
    assert O.main([]) == 0
    out = saved(ready)
    assert (out["값"]["재적재"], out["값"]["호출 실패"], out["값"]["남은 RAM 최소(MiB)"]) == (0, 0, 4096) and 1 <= out["값"]["평균 지연(초)"] < 30
    assert out["워밍업"]["모델 적재(초)"] == 8 and out["워밍업"]["걸린 시간(초)"] >= 500 and out["쉰 뒤 1건"]["처리됨"] is False


@pytest.mark.parametrize("where", ["triage-worker", "MainThread"], ids=["모델 호출 직후", "1초마다"])
def test_lowest_memory_comes_from_both_measurements(ready, candidate, monkeypatch, where):
    """남은 RAM 은 호출 직후의 기록과 도구가 1초마다 잰 값 가운데 작은 쪽이다."""
    free = lambda: 511 if threading.current_thread().name == where else 4096   # noqa: E731
    monkeypatch.setattr(psutil, "virtual_memory", lambda: type("M", (), {"available": free() * 2**20})())
    out = few(ready, candidate(Model()))
    assert out["값"]["남은 RAM 최소(MiB)"] == 511 and out["넘음"]["남은 RAM 최소(MiB)"] is False


def test_failed_warm_up_is_not_judged_and_not_repeated(ready, candidate, capsys):
    model = candidate(Model())
    model.dead = ("워밍업",)
    assert O.main([]) == 2 and saved(ready)["판정"] == O.VOID and len(Store(ready["folder"] / config.OPERATION_DB).list()) == 1
    assert "120건을 보내지 않았습니다" in capsys.readouterr().out
    model.dead = ()
    assert O.main([]) == 2 and model.sent == 1   # 원인을 확인하고 사람이 정하기 전에는 다시 시작하지 않는다


@pytest.mark.parametrize("field", CRITERIA["quality"]["core_fields"])
def test_answer_without_a_core_field_is_only_a_wrong_answer(ready, candidate, field):
    """모델이 핵심 칸 한 줄을 빠뜨리면 칸 재요청으로도 채워지지 않는다. 그 건만 틀린 것으로 세고 끝까지 판정한다."""
    model = candidate(Model())
    real, title = model.generate, FEW[5]["input"]["title"]

    def generate(**k):
        out = real(**k)
        if f"[제목] {title}\n" in k["prompt"] and "확인 질문]" not in k["prompt"]:
            out["response"] = "\n".join(x for x in out["response"].splitlines() if not x.startswith(f"[{field}]"))
        return out
    model.generate = generate
    out = few(ready, model)
    assert out["단계"] == "판정함" and out["값"]["끝나지 못한 건"] == 0
    assert out["값"]["핵심 3칸 모두 정답"] == len(FEW) - 3   # 일부러 다르게 답하게 한 두 건과 이 건


def test_stuck_or_stopped_warm_up_is_not_judged(ready, candidate, monkeypatch, capsys):
    """워밍업이 답하지 않으면 상한까지만 기다린다. 120건을 보내기 전에 사람이 멈춰도 불통과가 아니라 판정하지 않은 것이다."""
    stuck, model = threading.Event(), candidate(Model())
    model.generate = lambda *a, **k: stuck.wait(20)
    monkeypatch.setattr(O, "SEND_SEC", 0.05)
    assert O.main([]) == 2 and saved(ready)["판정"] == O.VOID and saved(ready)["워밍업"]["처리됨"] is False
    assert len(Store(ready["folder"] / config.OPERATION_DB).list(flow.TRIAGING)) == 1   # 답을 기다리는 채로 끊었다
    stuck.set()
    ready["data"]["v18_out"] += "_2"
    monkeypatch.setattr(O, "send", lambda *a: (_ for _ in ()).throw(KeyboardInterrupt))
    assert O.main([]) == 2 and "판정: 판정하지 않음, 멈춘 단계: 워밍업" in capsys.readouterr().out


def test_model_that_never_answers_ends_as_a_failure(ready, candidate):
    """설계 의도 10 — 답이 오지 않는 호출에서 끝없이 기다리지 않는다."""
    ready["operation"]["mean_sec_max"], stuck, model = 0.05, threading.Event(), candidate(Model())
    real = model.generate
    model.generate = lambda *a, **k: stuck.wait(20) and real(*a, **k) if model.sent == 4 else real(*a, **k)
    out = few(ready, model)
    stuck.set()
    assert out["판정"] == O.FAIL and out["값"]["끝나지 못한 건"] >= 4


def screens(store: Store, worker: Worker | None = None):
    """작업자를 켜지 않은 화면. BTS 는 가짜다."""
    return O.create_app(store, worker, tracker=O.make_tracker(O.example(), store), assign_rules=O.example()["assign"], sources=[], start_worker=False)


def test_screens_opened_while_working(ready, candidate):
    """목록, 처리 중인 건, 방금 끝난 건의 상세 화면과 처리 패널을 연다. 끝난 건에는 등록 버튼이 있다."""
    model = candidate(Model())
    store = Store(ready["folder"].parent / "x.db")
    worker = Worker(store)
    done, now = (store.add(report_of(i)) for i in FEW[4:6])
    worker.process(done)
    store.move(now, flow.TRIAGING)
    with Web(screens(store, worker)) as web:
        assert O.browse(web, store) == [True] * 4
        assert [p for p, _ in web.seen] == ["/reports", f"/reports/{now}", f"/reports/{done}", f"/mine?open={done}"]
        assert all(f'action="/reports/{done}/register"' in web.get(p).text for p in (f"/reports/{done}", f"/mine?open={done}"))
    assert model.sent == 1


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")   # uvicorn 은 포트를 못 쓰면 그 스레드에서 SystemExit 을 낸다
def test_real_server_answers_and_closes(tmp_path, monkeypatch):
    """serve 는 진짜 포트로 연다. 시험은 HTTP 클라이언트를 막아 두어 urllib 로 확인한다. 포트를 못 쓰면 기다리지 않고 멈춘다."""
    with socket.socket() as s:
        s.bind((config.HOST, 0))
        monkeypatch.setattr(config, "PORT", s.getsockname()[1])
    app = screens(Store(tmp_path / "x.db"))
    url = f"http://{config.HOST}:{config.PORT}/reports"
    with O.serve(app) as web:
        assert urllib.request.urlopen(url, timeout=10).status == 200 and str(web.base_url).startswith(f"http://{config.HOST}:{config.PORT}")
        with pytest.raises(RuntimeError, match="띄우지 못했습니다"), O.serve(app):
            pass
    with pytest.raises(OSError):
        urllib.request.urlopen(url, timeout=3)


# ── 판정과 쉰 뒤 1건 ───────────────────────────────────────────

GOOD = {"호출 실패": 0, "끝나지 못한 건": 0, "재적재": 0, "평균 지연(초)": 30.0, "남은 RAM 최소(MiB)": 512, "핵심 3칸 모두 정답": 41}


@pytest.mark.parametrize("key, value", [("호출 실패", 1), ("끝나지 못한 건", 1), ("재적재", 1), ("평균 지연(초)", 30.0001), ("평균 지연(초)", None),
                                        ("남은 RAM 최소(MiB)", 511.99), ("핵심 3칸 모두 정답", 40)])
def test_limits_are_the_registered_ones(key, value):
    assert all(O.judge(OP, GOOD).values()) and set(O.judge(OP, GOOD)) == set(GOOD)
    assert [k for k, ok in O.judge(OP, {**GOOD, key: value}).items() if not ok] == [key]


def test_failure_ends_without_resting(ready, candidate, monkeypatch, capsys):
    monkeypatch.setattr(O, "after_rest", lambda *a: pytest.fail("불통과면 쉬지 않는다"))
    model = candidate(Model(len(DEVS), "Critical 확인", 5 * SEC))
    assert O.main([]) == 1
    out = saved(ready)
    assert out["판정"] == O.FAIL and [k for k, ok in out["넘음"].items() if not ok] == ["재적재"] and "쉰 뒤 1건" not in out
    assert "운용 점검: 불통과" in capsys.readouterr().out and O.main([]) == 2 and model.sent == len(DEVS) + 1   # 다시 돌리지 않는다


def test_verdict_is_saved_before_resting(ready, candidate, monkeypatch, capsys):
    """쉬는 도중 멈춰도 120건의 판정은 남는다."""
    def stop(*a):
        assert saved(ready)["판정"] == O.PASS
        raise KeyboardInterrupt
    monkeypatch.setattr(O, "after_rest", stop)
    candidate(Model(len(DEVS)))
    assert O.main([]) == 0 and saved(ready)["판정"] == O.PASS and "KeyboardInterrupt" in capsys.readouterr().out


def test_power_loss_while_saving_keeps_the_earlier_result(ready, candidate, monkeypatch):
    """쉰 뒤 1건을 덧붙여 쓰다가 멈춰도 앞서 저장한 통과가 남는다."""
    monkeypatch.setattr(O, "after_rest", lambda *a: monkeypatch.setattr(O.os, "replace", lambda *a: 1 / 0) or {})
    candidate(Model(len(DEVS)))
    assert O.main([]) == 0 and saved(ready)["판정"] == O.PASS and "쉰 뒤 1건" not in saved(ready)


def test_stopping_midway_leaves_a_mark_and_no_text(ready, candidate, monkeypatch, capfd):
    """도중에 멈추면 "끝나지 않음"과 단계가 남고 다시 시작하지 않는다. 예외 글에 든 리포트 원문은 나오지 않는다."""
    def boom(*a):
        raise ValueError(BY_ID["A16"]["input"]["title"] + BY_ID["A16"]["input"]["body"])
    monkeypatch.setattr(O, "judge", boom)
    model = candidate(Model(len(DEVS)))
    assert O.main([]) == 1
    printed, out = "".join(capfd.readouterr()), saved(ready)
    assert (out["판정"], out["단계"]) == (O.UNFINISHED, "120건") and "ValueError (test_operation.py:" in printed
    no_text(printed + json.dumps(out, ensure_ascii=False))
    assert O.main([]) == 2 and model.sent == len(DEVS) + 1


@pytest.mark.parametrize("answers, sent", [([True, True, False], True), ([True] * 9999, False), (["오류"] * 9999, False)],
                         ids=["조금 뒤 내려감", "내려가지 않음", "읽지 못함"])
def test_last_request_waits_until_the_model_is_gone(ready, candidate, answers, sent):
    model, asked = candidate(Model()), iter(answers)

    def ps():
        now = next(asked, False)
        if now == "오류":
            raise ConnectionError
        return {"models": [{"name": CAND["model"]}] if now else []}
    ready["folder"].mkdir()
    store = Store(ready["folder"] / "x.db")
    worker = Worker(store)
    worker.start()
    watched = type("Ps", (), {"ps": staticmethod(ps)})
    out = O.after_rest(watched, store, worker, Report(track="A", title="제목", body="본문"))
    assert out["모델이 내려감"] is sent and ("걸린 시간(초)" in out) is sent and model.sent == sent


def test_files_do_not_overlap_with_the_timing_run():
    mine = {config.OPERATION_DB, config.OPERATION_RESULT}
    assert len(mine) == 2 and mine.isdisjoint({config.TIMING_DB, config.TIMING_PLAN, config.DB_PATH.name})
