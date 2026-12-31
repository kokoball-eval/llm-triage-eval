"""OpenAI 어댑터 시험 — 가짜 서버(MockTransport)로 전송 허용·비용 장부·재시도·즉시 중단을 확인한다 (llm 설계 의도 12~16).

[설계 의도]
1. 실제 API 는 부르지 않는다. 장부는 임시 폴더에 쓰고, 대기(sleep)는 시간만 적어 시험이 기다리지 않게 한다.
2. 외부로 글이 나가거나 돈이 드는 길을 막는 규칙이므로, 막힌 경우에는 오류뿐 아니라 "요청이 0번 나갔는가"를 함께 본다.
"""

import copy
import json

import httpx2
import pytest

from conftest import FakeClient
from triage_eval import llm
from triage_eval.config import ALLOWED_REMOTE_SHAS, MODEL_PROFILES, OPTIONS, V16_DEV, V23_PROBES
from triage_eval.contracts import parse_response
from triage_eval.evaluation import environment, openai_probe as probe, runner
from triage_eval.evaluation.gate import dataset_sha256
from triage_eval.triage.pipeline import retry_schema

M = "gpt-6-luna"
KEY = "sk-test-0123456789"
SHA = "74141c34e71a0801f72c1a2cbb4e1a6a9192e576fa3030d0032ea6cd61186702"
PROBES_SHA = "95cbf042ec0ee09f8fadd172dfa5cc9ac320445488b5836c97043523a3faa6d3"
OPT = {**OPTIONS, "seed": 1}
USAGE = {"prompt_tokens": 2000, "completion_tokens": 100, "prompt_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
         "completion_tokens_details": {"reasoning_tokens": 0}}


def ok(content="답", usage=USAGE, **message):
    return httpx2.Response(200, json={"model": "gpt-6-luna-2026-09-01", "system_fingerprint": "fp_1", "usage": usage,
                                      "choices": [{"message": {"content": content, **message}, "finish_reason": "stop"}]})


def err(status, code=None, param=None, message="거부", kind=None, **headers):
    return httpx2.Response(status, headers=headers, json={"error": {"code": code, "param": param, "message": message, "type": kind}})


class Server:
    """차례대로 답한다. 답이 하나 남으면 그것을 되풀이하고, 예외면 던진다."""

    def __init__(self, *answers):
        self.answers, self.requests, self.bodies = list(answers) or [ok()], [], []

    def __call__(self, request):
        self.requests.append(request)
        self.bodies.append(json.loads(request.content))
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        a = a(self.bodies[-1]) if callable(a) else a
        if isinstance(a, Exception):
            raise a
        return httpx2.Response(a.status_code, headers=a.headers, content=a.content)


@pytest.fixture
def make(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    monkeypatch.setitem(MODEL_PROFILES, M, {**MODEL_PROFILES[M], "snapshot_id": "gpt-6-luna-2026-09-01"})

    def _make(server, sha=SHA, path=tmp_path / "장부.jsonl", **kw):
        c = llm.OpenAIClient(M, transport=httpx2.MockTransport(server), ledger=llm.BudgetLedger(path), sleep=lambda s: waits.append(s), **kw)
        if sha and not kw.get("allow_dummy"):
            c.set_dataset_sha256(sha)
        return c
    waits = _make.waits = []
    _make.path = tmp_path / "장부.jsonl"
    return _make


def rows(make):
    return [json.loads(x) for x in make.path.read_text(encoding="utf-8").splitlines()]


# ── 무엇을 보내는가 ──

def test_client_follows_profile_and_needs_a_key(monkeypatch, tmp_path):
    monkeypatch.setattr(llm.BudgetLedger.__init__, "__defaults__", (tmp_path / "장부.jsonl",))
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    assert isinstance(llm.client(M), llm.OpenAIClient)
    assert not isinstance(llm.client("gemma4:12b"), llm.OpenAIClient) and not isinstance(llm.client(), llm.OpenAIClient)
    for bad in ("", "  ", "sk-한글", "sk-a\nb"):
        monkeypatch.setenv("OPENAI_API_KEY", bad)
        with pytest.raises(llm.FatalClientError, match="OPENAI_API_KEY") as e:
            llm.client(M)
        assert not bad.strip() or bad not in str(e.value)


def test_request_body(make):
    s = Server()
    schema = {"type": "object", "properties": {"재현 정보": {"type": "string"}, "안": {"type": "object", "properties": {}}}, "required": ["재현 정보"]}
    before = copy.deepcopy(schema)
    r = llm.generate(make(s), M, "질문", OPT, schema=schema)
    b = s.bodies[0]
    assert r["success"] and r["response_text"] == "답" and r["prompt_eval_count"] == 2000 and r["eval_count"] == 100
    assert str(s.requests[0].url) == "https://api.openai.com/v1/chat/completions"
    assert {k: b[k] for k in ("reasoning_effort", "temperature", "max_completion_tokens", "seed", "service_tier", "store")} == {
        "reasoning_effort": "none", "temperature": 0.2, "max_completion_tokens": 512, "seed": 1, "service_tier": "default", "store": False}
    assert b["model"] == "gpt-6-luna-2026-09-01" and b["messages"] == [{"role": "user", "content": "질문"}]
    sent = b["response_format"]["json_schema"]
    assert sent["strict"] is True and sent["schema"]["additionalProperties"] is False
    assert sent["schema"]["properties"]["안"]["additionalProperties"] is False
    assert schema == before   # 원본을 고치지 않는다


def test_proxy_environment_is_ignored(make, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    c = llm.OpenAIClient(M, ledger=llm.BudgetLedger(make.path))
    assert c.http.trust_env is False and not c.http._mounts


# ── 보내도 되는가 (설계 의도 12) ──

def test_allowed_hashes_are_the_dev_set_and_probes_content():
    assert ALLOWED_REMOTE_SHAS == {SHA, PROBES_SHA}
    assert [dataset_sha256(json.loads(p.read_text(encoding="utf-8"))) for p in (V16_DEV, V23_PROBES)] == [SHA, PROBES_SHA]


def test_probes_can_be_sent(make):
    s = Server()
    assert llm.generate(make(s, sha=PROBES_SHA), M, "질문", OPT)["success"]
    assert len(s.requests) == 1 and rows(make)[0]["dataset_sha256"] == PROBES_SHA


@pytest.mark.parametrize("sha", [None, "", "0" * 64, "66c5d943"])
def test_other_datasets_are_refused(make, sha):
    s = Server()
    c = make(s, sha=None)
    with pytest.raises(llm.FatalClientError, match="허용되지 않은 평가셋"):
        c.set_dataset_sha256(sha)
    with pytest.raises(llm.FatalClientError, match="알리지 않아"):
        llm.generate(c, M, "질문", OPT)
    assert s.requests == [] and not make.path.exists()


def test_run_needs_a_confirmed_snapshot(make, monkeypatch):
    monkeypatch.setitem(MODEL_PROFILES, M, {**MODEL_PROFILES[M], "snapshot_id": None})
    with pytest.raises(llm.FatalClientError, match="snapshot_id"):
        make(Server())


def test_dummy_client_sends_only_fixed_prompts(make):
    s = Server()
    c = make(s, allow_dummy=True)
    c.set_dataset_sha256(SHA)   # 평가셋을 알려도 더미 전용은 그대로다
    for prompt in ("질문", probe.BASE + " ", probe.BASE[:-1]):
        with pytest.raises(llm.FatalClientError, match="고정된 더미 글"):
            c.generate(M, prompt, OPT)
    assert s.requests == []


def test_dummy_success_and_attempt_limits(make):
    s = Server()
    c = make(s, allow_dummy=True)
    for _ in range(3):
        c.generate(M, probe.BASE, OPT)
    with pytest.raises(llm.FatalClientError, match="더미 호출 상한"):
        c.generate(M, probe.BASE, OPT)
    assert len(s.requests) == 3

    s = Server(err(500))
    c = make(s, allow_dummy=True)
    with pytest.raises(llm.RemoteError):
        c.generate(M, probe.BASE, OPT)
    with pytest.raises(llm.RemoteError):
        c.generate(M, probe.BASE, OPT)
    with pytest.raises(llm.FatalClientError, match="더미 호출 상한"):
        c.generate(M, probe.BASE, OPT)
    assert len(s.requests) == 8 and c.successes == 0


@pytest.mark.parametrize("model,think", [("gemma4:12b", False), (M, True)])
def test_wrong_model_or_thinking_is_refused(make, model, think):
    s = Server()
    with pytest.raises(llm.FatalClientError):
        make(s).generate(model, "질문", OPT, think=think)
    assert s.requests == []


# ── 재시도와 즉시 중단 (설계 의도 13·15) ──

@pytest.mark.parametrize("first,wait", [
    (err(429, "rate_limit_exceeded", **{"retry-after": "7"}), 7.0), (err(429, "slow_down"), 1.0), (err(500), 1.0), (err(503), 1.0),
    (err(503, **{"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"}), 1.0), (httpx2.ReadTimeout("늦음"), 1.0)])
def test_temporary_errors_are_retried(make, first, wait):
    s = Server(first, ok())
    c = make(s)
    r = llm.generate(c, M, "질문", OPT)
    assert r["success"] and len(s.requests) == 2 and make.waits == [wait] and c.record()["retries"] == 1
    assert [x["cost_is_max"] for x in rows(make)] == [True, False]   # 실패한 시도도 최대 비용으로 적는다


def test_retry_wait_is_not_in_elapsed(make, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(llm.time, "perf_counter", lambda: now[0])

    def serve(request):
        now[0] += 2
        return err(500) if now[0] < 10 else ok()
    c = make(serve)
    c.sleep = lambda s: now.__setitem__(0, now[0] + 10)
    r = llm.generate(c, M, "질문", OPT)
    assert r["success"] and r["elapsed_sec"] == 2.0 and c.record()["retry_wait_sec"] == 12.0
    assert llm.generate(c, M, "질문", OPT)["elapsed_sec"] == 2.0 and c.record()["retry_wait_sec"] == 12.0


def test_retry_stops_at_the_limit_and_deadline(make):
    s = Server(err(500))
    assert not llm.generate(make(s), M, "질문", OPT)["success"]
    assert len(s.requests) == 4 and make.waits == [1.0, 2.0, 4.0]
    s = Server(err(429, **{"retry-after": "9999"}))
    assert not llm.generate(make(s), M, "질문", OPT)["success"]
    assert len(s.requests) == 1


def test_deadline_covers_every_attempt(make, monkeypatch):
    """시도마다 시간을 다 써도 전체 제한 시간을 넘지 않는다 — 남은 시간만큼만 기다린다."""
    now, given = [0.0], []
    monkeypatch.setattr(llm.time, "perf_counter", lambda: now[0])

    def serve(request):
        given.append(request.extensions["timeout"]["read"])
        now[0] += given[-1]
        raise httpx2.ReadTimeout("늦음")
    c = make(serve)
    c.sleep = lambda s: now.__setitem__(0, now[0] + s)
    assert not llm.generate(c, M, "질문", OPT)["success"]
    assert given == [60, 60, 57.0] and now[0] == 180.0


@pytest.mark.parametrize("error", [httpx2.ConnectError("끊김"), httpx2.DecodingError("압축")])
def test_other_connection_errors_are_not_retried_but_counted(make, error):
    s = Server(error)
    c = make(s)
    assert [llm.generate(c, M, "질문", OPT)["success"] for _ in range(2)] == [False, False] and make.waits == []
    with pytest.raises(llm.FatalClientError, match="연속 3회"):
        llm.generate(c, M, "질문", OPT)
    assert len(s.requests) == 3


@pytest.mark.parametrize("answer", [err(401), err(403), err(429, "insufficient_quota"), err(429, "credit_balance_exhausted", kind="insufficient_quota"),
                                    err(429, None, kind="insufficient_quota")])
def test_auth_and_quota_errors_stop_the_run(make, answer):
    s = Server(answer)
    with pytest.raises(llm.FatalClientError):
        llm.generate(make(s), M, "질문", OPT)
    assert len(s.requests) == 1 and make.waits == []


@pytest.mark.parametrize("status", [400, 404])
def test_three_rejections_in_a_row_stop_the_run(make, status):
    s = Server(err(status))
    c = make(s)
    assert [llm.generate(c, M, "질문", OPT)["success"] for _ in range(2)] == [False, False]
    with pytest.raises(llm.FatalClientError, match="연속 3회"):
        llm.generate(c, M, "질문", OPT)
    assert len(s.requests) == 3   # 다시 시도하지 않는다


def test_success_resets_the_streak(make):
    s = Server(err(400), err(400), ok(), err(400), err(400), ok())
    c = make(s)
    assert [llm.generate(c, M, "질문", OPT)["success"] for _ in range(6)] == [False, False, True, False, False, True]


def test_single_400_keeps_the_pattern_fallback(make):
    """재요청의 pattern 형식을 거부해도 실행이 멈추지 않고, pattern 을 뺀 형식으로 다시 묻는다(pipeline.first_answer)."""
    from triage_eval.triage.pipeline import first_answer
    bad = "\n".join(["[요약]: 화면이 止まる", "[분류]: 결함", "[모듈]: UI·텍스트", "[우선순위]: Major", "[재현 정보]: 충분", "[발생 빈도]: 항상",
                     "[처리]: 개발 배정", "[누락 정보 및 권장 조치]: 없음"])
    s = Server(ok(bad), err(400, param="response_format"), ok(json.dumps({"요약": "화면이 멈춤"}, ensure_ascii=False)))
    r = first_answer(make(s), M, probe.DUMMY_ITEM, OPT, "v2.3")
    assert r["success"] and r["attempts"][1]["pattern_fallback"] is True and parse_response(r["response_text"])["요약"] == "화면이 멈춤"
    sent = [b["response_format"]["json_schema"]["schema"]["properties"]["요약"] for b in s.bodies[1:]]
    assert "pattern" in sent[0] and "pattern" not in sent[1]


# ── 비용 (설계 의도 14) ──

def test_cost_is_counted_per_token_kind(make):
    u = {"prompt_tokens": 3000, "completion_tokens": 100, "prompt_tokens_details": {"cached_tokens": 1000, "cache_write_tokens": 1500}}
    c = make(Server(ok(usage=u), ok(usage={**u, "prompt_tokens_details": {"cached_tokens": 1000}})))
    c.generate(M, "질문", OPT)
    c.generate(M, "질문", OPT)
    assert [round(x["cost_usd"] * 1e6, 3) for x in rows(make)] == [50 + 10 + 187.5 + 50, 10 + 250 + 50]
    assert make.path.read_text(encoding="utf-8").count("질문") == 0   # 보낸 글은 장부에 남기지 않는다


def test_max_cost_is_an_upper_bound(make):
    c = make(Server())
    body = c._body("가" * 1000, OPT, retry_schema(["요약"]))
    assert c._max_cost(body) >= (3000 * 0.125 + 512 * 0.5) / 1e6
    worst = {"prompt_tokens": 3000, "completion_tokens": 512, "prompt_tokens_details": {"cache_write_tokens": 3000}}
    assert c._cost(worst) <= c._max_cost(body)


def test_ledger_survives_restart_and_blocks_before_sending(make):
    make(Server()).generate(M, "질문", OPT)
    spent = llm.BudgetLedger(make.path).total()
    assert spent > 0
    llm.BudgetLedger(make.path).add({"cost_usd": 3.9999 - spent})
    s = Server()
    c = make(s)   # 다시 시작한 클라이언트가 앞의 비용을 이어서 센다
    with pytest.raises(llm.FatalClientError, match="예산 상한"):
        llm.generate(c, M, "질문", OPT)
    assert s.requests == []


def test_soft_warning_is_printed_once(make, capsys):
    llm.BudgetLedger(make.path).add({"cost_usd": 3.4})
    make(Server()).generate(M, "질문", OPT)
    assert "누적 비용" not in capsys.readouterr().out
    llm.BudgetLedger(make.path).add({"cost_usd": 0.2})
    c = make(Server())
    c.generate(M, "질문", OPT)
    c.generate(M, "질문", OPT)
    assert capsys.readouterr().out.count("누적 비용") == 1


@pytest.mark.parametrize("line", ["깨진 줄", '{"at": 1}', '{"cost_usd": null}'])
def test_unreadable_ledger_stops(make, line):
    make.path.write_text(line + "\n", encoding="utf-8")
    with pytest.raises(llm.FatalClientError, match="비용 장부"):
        make(Server())


@pytest.mark.parametrize("usage", [None, {}, {"prompt_tokens": 5}])
def test_missing_usage_is_charged_at_max_and_opens_the_circuit(make, usage):
    c = make(Server(ok(usage=usage)))
    assert llm.generate(c, M, "질문", OPT)["success"] and rows(make)[0]["cost_is_max"] is True
    llm.generate(c, M, "질문", OPT)
    with pytest.raises(llm.FatalClientError, match="사용량"):
        llm.generate(c, M, "질문", OPT)
    assert len(rows(make)) == 3 and c.record()["usage_missing"] == 3


def test_usage_streak_resets_when_usage_comes(make):
    c = make(Server(ok(usage=None), ok(usage=None), ok(), ok(usage=None), ok(usage=None), ok()))
    assert all(llm.generate(c, M, "질문", OPT)["success"] for _ in range(6))


def test_interrupted_and_broken_responses_are_charged(make):
    with pytest.raises(KeyboardInterrupt):
        make(lambda request: (_ for _ in ()).throw(KeyboardInterrupt())).generate(M, "질문", OPT)
    c = make(lambda request: httpx2.Response(200, text="<html>"))
    r = llm.generate(c, M, "질문", OPT)
    assert not r["success"] and c.successes == 0 and [x["cost_is_max"] for x in rows(make)] == [True, True]


# ── 키 비노출 (설계 의도 16) ──

@pytest.mark.parametrize("answer", [ok(), err(400, message="나쁜 요청"), err(401, message=f"Incorrect API key provided: {KEY}"),
                                    httpx2.LocalProtocolError(f"Illegal header value 'Bearer {KEY}'"), httpx2.ReadTimeout(KEY)])
def test_key_never_appears(make, answer, capsys):
    c = make(Server(answer))
    try:
        text = json.dumps(llm.generate(c, M, "질문", OPT), ensure_ascii=False)
    except llm.FatalClientError as e:
        text = str(e) + repr(e)
    text += json.dumps(c.record(), ensure_ascii=False) + make.path.read_text(encoding="utf-8") + capsys.readouterr().out
    text += repr(c.http.headers) + repr(vars(c)) + json.dumps(MODEL_PROFILES[M], ensure_ascii=False)
    assert KEY not in text and KEY[8:] not in text


# ── 기록 (감사에 쓰는 값) ──

def test_error_text_is_kept_only_for_400(make):
    """다른 오류의 본문에는 조직 번호가 들어 있을 수 있고, 실행 기록은 공개 저장소에 올라간다."""
    r = llm.generate(make(Server(err(500, message="organization org-abc"))), M, "질문", OPT)
    assert not r["success"] and "org-abc" not in r["error_message"]
    assert "org-abc" not in make.path.read_text(encoding="utf-8")
    assert "이유" in llm.generate(make(Server(err(400, message="이유"))), M, "질문", OPT)["error_message"]


def test_reasoning_refusal_and_model_are_recorded(make):
    think = {**USAGE, "completion_tokens_details": {"reasoning_tokens": 64}}
    c = make(Server(ok(usage=think), ok(None, refusal="거절"), ok("  "), ok()))
    audit = runner.CallAudit(c)
    rs = [llm.generate(audit, M, "질문", OPT) for _ in range(4)]
    assert audit.counts == {"calls": 4, "failed": 0, "reloaded": 0, "load_none": 0, "thinking": 1}
    assert [r["load_duration_sec"] for r in rs] == [0.0] * 4 and rs[0]["thinking_chars"] > 0 and rs[1]["response_text"] == ""
    rec = c.record()
    assert rec["refusals"] == 2 and rec["reasoning_tokens"] == 64 and rec["returned_models"] == ["gpt-6-luna-2026-09-01"]
    assert rec["system_fingerprints"] == ["fp_1"] and rec["attempts"] == 4 and rec["finish_reasons"] == {"stop": 4}


def test_ollama_shaped_methods(make):
    s = Server()
    c = make(s)
    llm.unload(c, M)
    assert c.generate(M, "", keep_alive=0) == {} and c.ps() == {"models": []}
    assert set(llm.model_digests(c, [M])) == {M} and llm.model_details(c, M)["format"] == "api"
    assert s.requests == []


def test_snapshot_passes_strict_env(make, monkeypatch):
    monkeypatch.setattr(environment, "gpu_used_mib", lambda: 8000.0)
    monkeypatch.setattr(environment, "on_ac_power", lambda: False)
    monkeypatch.setattr(environment, "ollama_version", lambda: "0.40.21")
    e = environment.snapshot(make(Server()))
    assert e["warnings"] == [] and e["ollama_version"] is None and e["on_ac_power"] is False
    assert len(environment.snapshot(FakeClient())["warnings"]) == 2   # 로컬 모델의 경고는 그대로


# ── 실행기 ──

def small(dataset, n=2):
    return {**dataset, "items": dataset["items"][:n]}


def test_runner_refuses_other_datasets_before_any_call(make):
    s = Server()
    dev = json.loads(V16_DEV.read_text(encoding="utf-8"))
    with pytest.raises(llm.FatalClientError, match="허용되지 않은 평가셋"):
        runner.run(make(s, sha=None), small(dev), "dev", 1, 1, {}, M)
    assert s.requests == []


def test_runner_refuses_cases_from_outside_the_dataset(make):
    s = Server()
    with pytest.raises(llm.FatalClientError, match="--cases"):
        runner.run(make(s, sha=None), json.loads(V16_DEV.read_text(encoding="utf-8")), "dev", 1, 1, {}, M, cases_k=2)
    assert s.requests == []


def test_runner_skips_warmup_and_records_the_engine(make, monkeypatch):
    dev = json.loads(V16_DEV.read_text(encoding="utf-8"))
    monkeypatch.setattr(runner, "select_items", lambda *a: dev["items"][:2])
    fake = FakeClient()

    def serve(request):
        b = json.loads(request.content)
        r = fake.generate(M, b["messages"][0]["content"], format=(b.get("response_format") or {}).get("json_schema", {}).get("schema"))
        return ok(r["response"])
    log = runner.run(make(serve, sha=None), dev, "dev", 1, 1, {}, M, m2="v4")
    m = log["metadata"]
    assert log["warmup_runs"] == [] and m["warmup_runs"] == 0 and len(log["results"]) == 2 and all(r["success"] for r in log["results"])
    assert m["engine"]["name"] == "OpenAI" and m["engine"]["attempts"] == m["subcall_audit"]["calls"] and m["subcall_audit"]["load_none"] == 0
    assert KEY not in json.dumps(log, ensure_ascii=False)


def test_fatal_error_stops_the_runner(make):
    dev = json.loads(V16_DEV.read_text(encoding="utf-8"))
    s = Server(err(401))
    with pytest.raises(llm.FatalClientError, match="인증"):
        runner.run(make(s, sha=None), dev, "dev", 1, 1, {}, M)
    assert len(s.requests) == 1


# ── 더미 프로브 ──

def answer_for(body):
    fmt = body.get("response_format")
    if fmt is None:
        return ok(probe.DUMMY_ANSWER)
    props = fmt["json_schema"]["schema"]["properties"]
    return ok(json.dumps({k: v.get("enum", ["한 줄"])[0] for k, v in props.items()}, ensure_ascii=False))


def run_probe(make, monkeypatch, tmp_path, server):
    monkeypatch.setattr(probe, "OPENAI_DIR", tmp_path)
    monkeypatch.setattr(probe.llm, "OpenAIClient", lambda model, allow_dummy, C=llm.OpenAIClient: C(
        model, transport=httpx2.MockTransport(server), allow_dummy=allow_dummy, ledger=llm.BudgetLedger(make.path), sleep=lambda s: None))
    code = probe.main()
    saved = sorted(tmp_path.glob("프로브_*.json"))
    return code, json.loads(saved[-1].read_text(encoding="utf-8")) if saved else None


def test_probe_checks_seven_items_with_three_calls(make, monkeypatch, tmp_path):
    s = Server(answer_for)
    code, out = run_probe(make, monkeypatch, tmp_path, s)
    items = out["items"]
    assert code == 0 and len(s.requests) == 3 and items["2_응답 모델(스냅샷)"] == ["gpt-6-luna-2026-09-01"]
    assert items["7_구조화 출력"] == {"M2 v4": True, "경계 질문 + 한글·공백 칸": True} and items["바꾼 것"] == []
    assert items["400응답 예상 비용(높게 잡은 값, $)"] == round(860 * (2000 * 0.125 + 100 * 0.5) / 1e6, 4)
    assert KEY not in json.dumps(out, ensure_ascii=False) and {r["kind"] for r in rows(make)} == {"dummy"}


def test_probe_changes_only_the_rejected_parameter(make, monkeypatch, tmp_path):
    def serve(b):
        if "seed" in b:
            return err(400, "unsupported_parameter", "seed")
        if "pattern" in json.dumps(b.get("response_format", {})):
            return err(400, None, "response_format")
        return answer_for(b)
    s = Server(serve)
    code, out = run_probe(make, monkeypatch, tmp_path, s)
    assert code == 0 and [c["what"] for c in out["items"]["바꾼 것"]] == ["seed 를 보내지 않음", "pattern 을 뺌"]
    assert out["items"]["6_seed"] == "거부됨" and len(s.requests) == 5


def test_probe_stops_when_reasoning_cannot_be_turned_off(make, monkeypatch, tmp_path, capsys):
    s = Server(err(400, "unsupported_value", "reasoning_effort"))
    code, out = run_probe(make, monkeypatch, tmp_path, s)
    assert code == 1 and out["calls"] == [] and "reasoning_effort" in out["error"] and len(s.requests) == 1
    assert "도중에 멈췄습니다(0/3" in capsys.readouterr().out


def test_probe_keeps_results_when_a_later_call_fails(make, monkeypatch, tmp_path):
    def serve(b):
        return err(400, "invalid_json_schema", "response_format") if "재현 정보" in json.dumps(b.get("response_format", {}), ensure_ascii=False) else answer_for(b)
    code, out = run_probe(make, monkeypatch, tmp_path, Server(serve))
    assert code == 1 and [c["name"] for c in out["calls"]] == ["첫 생성", "M2 v4"] and "response_format" in out["error"]
    assert out["items"]["2_응답 모델(스냅샷)"] == ["gpt-6-luna-2026-09-01"] and out["record"]["attempts"] == 4


def test_probe_reports_what_it_could_not_confirm(make, monkeypatch, tmp_path, capsys):
    def serve(b):
        data = answer_for(b).json() | {"model": M, "usage": {"prompt_tokens": 2000, "completion_tokens": 100}}
        return httpx2.Response(200, json=data)
    code, _ = run_probe(make, monkeypatch, tmp_path, Server(serve))
    text = capsys.readouterr().out
    assert code == 1 and "날짜가 붙은 모델 ID" in text and "추론 토큰 수가 오지 않아" in text


def test_probe_reports_a_run_that_costs_too_much(make, monkeypatch, tmp_path):
    big = {"prompt_tokens": 40000, "completion_tokens": 100}
    code, out = run_probe(make, monkeypatch, tmp_path, Server(lambda b: ok(answer_for(b).json()["choices"][0]["message"]["content"], usage=big)))
    assert code == 1 and out["items"]["400응답 예상 비용(높게 잡은 값, $)"] > 3.5


def test_dummy_text_is_not_from_any_dataset():
    from triage_eval.triage.pipeline import check_format
    dev = V16_DEV.read_text(encoding="utf-8")
    assert probe.DUMMY_ITEM["input"]["title"] not in dev and probe.DUMMY_ITEM["input"]["body"] not in dev
    assert check_format(probe.DUMMY_ANSWER)["strict_pass"] and len(probe.DUMMY_PROMPTS) == 3
