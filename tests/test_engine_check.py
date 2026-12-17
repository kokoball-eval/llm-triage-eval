"""v1.8 0-0 — PolyStrata 클라이언트와 점검·교체 판정 (보고서/v1.8_0-0_계획.md). 실제 엔진 없이 녹화 응답으로 본다."""

import copy
import json
from types import SimpleNamespace

import httpx2
import pytest

from triage_eval import llm
from triage_eval.config import MODEL_PROFILES, OPTIONS, ROOT, V16_DEV, V18_00_CRITERIA
from triage_eval.contracts import check_format
from triage_eval.evaluation import engine_check as ec

MODEL = "qwen4-35b-a3b:ud-q4_k_xl@polystrata"
CRIT = ec.load_criteria()
ITEMS = {i["id"]: i for i in json.loads(V16_DEV.read_text(encoding="utf-8"))["items"]}
ARGS = ["--model", "C:\\m\\" + MODEL_PROFILES[MODEL]["model_file"], "--max-context", "8192", *CRIT["items"]["common_args"],
        "--tail-skip", "0"]


GOOD_ENV = {"other_vram_mib": 300.0, "on_ac_power": True, "ollama_models": [], "avail_phys_mib": 25 * 1024, "warnings": []}
COMPILED = "[strata] constrained decoding: compiled schema g1 in 3.0 ms\n"


class Proc:
    def __init__(self, pid=1, args=ARGS):
        self.pid, self.args, self.alive = pid, args, True

    def is_running(self):
        return self.alive

    def cmdline(self):
        return ["strata-poly.exe", *self.args]

    def memory_info(self):
        return SimpleNamespace(peak_wset=20 * 2**30, peak_pagefile=9 * 2**30)

    def io_counters(self):
        return SimpleNamespace(read_bytes=3 * 2**30)


class Server:
    """PolyStrata 흉내. answer(body) 가 응답 글을 정한다."""

    def __init__(self, answer=lambda body: "답", thinking="", status=200, args=ARGS):
        self.answer, self.thinking, self.status, self.args, self.bodies, self.proc, self.n = answer, thinking, status, args, [], None, 0

    def __call__(self, request):
        path = request.url.path
        if path == "/health":
            return httpx2.Response(200, json={"model": "서버 이름", "loaded": self.proc is not None})
        if path == "/unload":
            if not request.headers.get("content-type", "").startswith("application/json"):   # 실제 서버와 같다
                return httpx2.Response(415, json={"error": {"message": "send application/json"}})
            self.proc = None
            return httpx2.Response(200, json={"status": "unloaded"})
        if path == "/metrics":
            return httpx2.Response(200, json={"engine": {"version": "rc3", "grammar": 1}})
        if self.proc is None:
            self.n += 1
            self.proc = Proc(self.n, self.args)
        self.bodies.append(json.loads(request.content))
        if self.status != 200:
            return httpx2.Response(self.status, json={"error": {"code": "structured_output_failed"}})
        return httpx2.Response(200, json={
            "choices": [{"message": {"content": self.answer(self.bodies[-1]), "reasoning_content": self.thinking}}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 3}, "timings": {"predicted_ms": 1500}})

    def client(self):
        return llm.PolyStrata(MODEL, transport=httpx2.MockTransport(self), find=lambda: self.proc)


# ── 클라이언트 ──

def test_client_follows_profile_engine():
    assert isinstance(llm.client(MODEL), llm.PolyStrata)
    assert not isinstance(llm.client(), llm.PolyStrata) and not isinstance(llm.client("gemma4:12b"), llm.PolyStrata)


def test_request_sends_every_sampling_value():
    """서버는 빠진 값을 모델 카드 기본값(presence_penalty 1.5)으로 채운다. 빠짐없이 보내야 측정 조건이 고정된다."""
    s = Server()
    r = llm.generate(s.client(), MODEL, "질문", {**OPTIONS, "seed": 3}, schema={"type": "object"})
    body = s.bodies[0]
    assert r["success"] and r["response_text"] == "답" and r["prompt_eval_count"] == 7 and r["tokens_per_sec"] == 2.0
    assert {k: body[k] for k in ("temperature", "max_tokens", "seed", "top_p", "top_k", "presence_penalty", "repetition_penalty")} == {
        "temperature": 0.2, "max_tokens": 512, "seed": 3, "top_p": 0.8, "top_k": 20, "presence_penalty": 0.0, "repetition_penalty": 1.0}
    assert body["messages"] == [{"role": "user", "content": "질문"}]
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert body["response_format"]["json_schema"] == {"name": "answer", "strict": True, "schema": {"type": "object"}}


def test_server_error_is_a_failed_call():
    r = llm.generate(Server(status=502).client(), MODEL, "질문", OPTIONS)
    assert not r["success"] and "structured_output_failed" in r["error_message"]


def test_reload_is_counted_and_unload_resets():
    s = Server()
    c = s.client()
    assert llm.generate(c, MODEL, "1", OPTIONS)["load_duration_sec"] >= 0
    llm.generate(c, MODEL, "2", OPTIONS)
    assert c.record()["reloads"] == 0
    s.proc.alive = False   # 엔진이 죽고 서버가 다시 켠 상황
    s.proc = None
    llm.generate(c, MODEL, "3", OPTIONS)
    assert c.record()["reloads"] == 1
    llm.unload(c, MODEL)
    assert s.proc is None
    llm.generate(c, MODEL, "4", OPTIONS)
    assert c.record()["reloads"] == 0


def test_wrong_model_file_never_counts_as_an_answer():
    c = Server(args=["--model", "C:/m/other.gguf"]).client()
    for _ in range(2):   # 두 번째 호출도 통과하면 안 된다
        assert "이 아닙니다" in llm.generate(c, MODEL, "질문", OPTIONS)["error_message"]


def test_record_survives_a_dead_engine():
    """설계 의도 10 — 끝에 엔진이 죽어도 응답 기록을 잃지 않는다."""
    s = Server()
    c = s.client()
    llm.generate(c, MODEL, "질문", OPTIONS)
    c.process.memory_info = lambda: (_ for _ in ()).throw(RuntimeError("죽음"))
    rec = c.record()
    assert rec["error"] == "죽음" and ec.engine_problems(rec, CRIT)


# ── 기준 파일·실행 전 조건·시작 옵션 ──

def test_criteria_rejects_unknown_and_missing_keys(tmp_path):
    text = V18_00_CRITERIA.read_text(encoding="utf-8")
    for bad in (text.replace("x2_max = 0", "x2_mx = 0"), text + "\n[몰라]\na = 1\n"):
        f = tmp_path / "c.toml"
        f.write_text(bad, encoding="utf-8")
        with pytest.raises(ValueError):
            ec.load_criteria(f)


def test_check_items_exist_and_have_the_planned_count():
    assert len(CRIT["items"]["ids"]) == 10 and set(CRIT["items"]["ids"]) <= set(ITEMS)


def test_start_conditions():
    limit = CRIT["start"]["ram_available_min_gib"] * 1024
    assert ec.start_problems({**GOOD_ENV, "avail_phys_mib": limit}, CRIT["start"]) == []
    bad = {"other_vram_mib": 1024.0, "on_ac_power": None, "ollama_models": [{"model": "m"}], "avail_phys_mib": limit - 1}
    assert len(ec.start_problems(bad, CRIT["start"])) == 4 and len(ec.start_problems({}, CRIT["start"])) == 4


def test_engine_args_must_match_the_criteria():
    ok = {"args": ARGS}
    assert ec.engine_problems(ok, CRIT) == [] and ec.engine_problems(ok, CRIT, fixed=True)
    assert ec.engine_problems({"args": ["--max-context", "8192", *CRIT["api"]["seed_fixed_args"]]}, CRIT, fixed=True) == []
    assert ec.engine_problems({"args": [*ARGS[:-1], "2"]}, CRIT) and ec.engine_problems({"args": ARGS[4:]}, CRIT)
    assert ec.engine_problems({}, CRIT)


def test_matches_is_exact():
    s = {"type": "object", "properties": {"a": {"type": "string", "enum": ["예"]}, "b": {"type": "string", "pattern": "^[가-힣]+$"}}}
    assert ec.matches(s, '{"a": "예", "b": "글"}')
    for bad in ('{"a": "예"}', '{"a": "네", "b": "글"}', '{"a": "예", "b": "x"}', '{"a": "예", "b": "글", "c": "1"}', "예", "[]"):
        assert not ec.matches(s, bad), bad


# ── §5.1 API 점검 ──

def obeys(body):
    """스키마를 지키고 seed 에 따라 글이 달라지는 서버."""
    if "response_format" not in body:
        return f"제목 {body['seed']}"
    props = body["response_format"]["json_schema"]["schema"]["properties"]
    return json.dumps({k: v.get("enum", ["글"])[0] for k, v in props.items()}, ensure_ascii=False)


def run_api(tmp_path, answer=obeys, log=COMPILED, **kw):
    path = tmp_path / "server.log"
    path.write_text("falling back to prompt_and_validate (지난 실행의 줄)\n", encoding="utf-8")
    s = Server(answer, args=["--model", ARGS[1], "--max-context", "8192", *CRIT["api"]["seed_fixed_args"]], **kw)
    c, first = s.client(), []
    real = c.generate

    def generate(*a, **k):   # 첫 호출 때 서버가 로그를 덧붙인다
        if not first and not k.get("keep_alive") == 0:
            first.append(1)
            with path.open("a", encoding="utf-8") as f:
                f.write(log)
        return real(*a, **k)
    c.generate = generate
    return ec.api_check(c, MODEL, list(ITEMS.values())[:10], CRIT, path), s


@pytest.fixture
def loads(monkeypatch):
    """녹화 응답은 너무 빨라 적재 시간이 0.000초로 반올림된다. 새로 켠 호출만 1초로 적는다."""
    real = llm.PolyStrata.generate

    def slow(self, *a, **k):
        r = real(self, *a, **k)
        return {**r, "load_duration": 10**9} if r.get("load_duration") else r
    monkeypatch.setattr(llm.PolyStrata, "generate", slow)


def test_api_check_passes_a_good_server(loads, tmp_path):
    result, s = run_api(tmp_path)
    assert all(c["ok"] for c in result.values()), result
    assert len(s.bodies) == 10 + 20 + 20 + 10 and s.n == 11   # seed 호출 10번은 매번 새 엔진


@pytest.mark.parametrize("kw, failed", [
    ({"thinking": "음"}, "생각 끄기"),
    ({"answer": lambda b: "문장입니다"}, "JSON 제약(강제 여부)"),
    ({"answer": lambda b: "문장입니다"}, "JSON 제약(실제 스키마)"),
    ({"answer": lambda b: "늘 같은 글"}, "seed"),
    ({"log": COMPILED + "falling back to prompt_and_validate for schema g2"}, "JSON 제약(강제 여부)"),   # 응답은 모두 맞아도
    ({"log": ""}, "JSON 제약(강제 여부)"),
])
def test_api_check_fails_a_bad_server(loads, tmp_path, kw, failed):
    assert not run_api(tmp_path, **kw)[0][failed]["ok"]


def test_seed_check_fails_when_same_seed_differs(loads, tmp_path):
    count = iter(range(1000))
    assert not run_api(tmp_path, lambda b: obeys(b) if "response_format" in b else f"글 {next(count)}")[0]["seed"]["ok"]


# ── §5.2 10건 점검 ──

BASE = [json.loads((ROOT / p).read_text(encoding="utf-8")) for p in CRIT["baseline"]["logs"]]
GOOD = next(r["response_text"] for r in BASE[0]["results"] if check_format(r["response_text"])["strict_pass"])


def item_log(**engine):
    rs = [{"success": True, "response_text": GOOD, "elapsed_sec": 10.0, "attempts": [{"failed_rules": []}]} for _ in range(10)]
    return {"results": rs, "metadata": {"engine": {
        "thinking_chars": 0, "reloads": 0, "pagefile_growth_mib": 0.0, "ram_available_min_mib": 4000, "peak_working_set_mib": 20000,
        "peak_private_mib": 9000, "read_gib": 3.0, **engine}}}


def test_item_checks_and_memory_record():
    r = ec.item_checks(item_log(), CRIT)
    assert all(c["ok"] for c in r.values()), r
    assert r["메모리(기록)"] == {"ok": True, "엔진 최대 작업 집합 MiB": 20000, "엔진 최대 전용 메모리 MiB": 9000,
                             "가장 적었던 남은 RAM MiB": 4000, "읽은 파일 GiB": 3.0}


@pytest.mark.parametrize("engine, name", [({"thinking_chars": 1}, "생각 글"), ({"reloads": 1}, "재적재"),
                                          ({"pagefile_growth_mib": 101}, "디스크 스왑"), ({"ram_available_min_mib": 511}, "디스크 스왑")])
def test_item_checks_fail_on_engine_values(engine, name):
    assert not ec.item_checks(item_log(**engine), CRIT)[name]["ok"]


def test_engine_that_died_midway_is_a_failure_not_a_retry():
    log = item_log()
    log["metadata"]["engine"] = {"error": "process no longer exists", "reloads": 0}
    assert ec.item_checks(log, CRIT) == {"엔진 유지": {"ok": False, "오류": "process no longer exists"}}


def test_first_answer_is_judged_on_line_format_only():
    """첫 응답의 값 목록(R6) 위반은 재요청이 고치므로 세지 않는다. 줄 형식(R2) 위반은 센다."""
    log = item_log()
    log["results"][0]["attempts"][0]["failed_rules"] = ["R6_enum_valid"]
    assert ec.item_checks(log, CRIT)["첫 응답 줄 형식"]["ok"]
    log["results"][0]["attempts"][0]["failed_rules"] = ["R2_all_fields"]
    assert not ec.item_checks(log, CRIT)["첫 응답 줄 형식"]["ok"]


# ── §6 교체 판정 — 실제 기준선 기록을 후보로 꾸며 본다 ──

def as_candidate(log, **engine):
    log = copy.deepcopy(log)
    m = log["metadata"]
    m["run_config"]["boundary"] = m["run_config"].pop("boundary_overlay")
    m["run_config"]["model_profile"] = {"name": MODEL, **MODEL_PROFILES[MODEL]}
    m["run_config"]["environment"] = GOOD_ENV
    m["engine"] = {"args": ARGS, "version": "rc3", "reloads": 0, **engine}
    return log


def write(tmp_path, logs):
    out = []
    for i, log in enumerate(logs):
        out.append(tmp_path / f"{i}.json")
        out[-1].write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")
    return out


def test_baseline_numbers_in_the_criteria_file():
    scored = [ec.score(ROOT / p, ITEMS) for p in CRIT["baseline"]["logs"]]
    b = CRIT["baseline"]
    assert [sum(s["summary"]["auto_accuracy"][k] for s in scored) for k in (0, 1)] == [b["auto_ok"], b["auto_n"]]
    g = ec.net_gain(scored, scored, CRIT["final"]["item_ok_min"])
    assert (g["기준선 문항"], g["기준선 정답 문항"], g["후보 정답 문항"], g["순증"]) == (b["item_n"], b["item_ok"], 54, 0)
    assert b["item_ok"] == 54 and g["새로 틀린 문항"] == [] and g["과반 기준선 57문항과의 순증(기록)"] == -3
    assert all({i for i, _ in s["fatal"]} == {"D6-115"} and len(s["fatal"]) == 2 for s in scored)


def test_same_answers_do_not_replace_the_baseline(tmp_path):
    r = ec.judge(write(tmp_path, [as_candidate(x) for x in BASE]), CRIT)
    assert [k for k, c in r.items() if not c["ok"]] == ["① 정답률", "① 문항 순증"] and len(r) == 7
    one = ec.judge(write(tmp_path, [as_candidate(BASE[0])]), CRIT)
    assert [k for k, c in one.items() if not c["ok"]] == ["① 정답률"] and one["최종 형식"]["n"] == 400


def test_net_gain_ignores_human_review_and_needs_four_of_six():
    s = lambda **v: {"auto": [(k, ok) for k, oks in v.items() for ok in oks]}   # noqa: E731
    base = [s(a=[False] * 6, b=[False] * 6, c=[True] * 6)]
    g = ec.net_gain(base, [s(a=[True] * 4, b=[True] * 3, c=[True] * 6, new=[True] * 6)], 4)
    assert g["새로 맞힌 문항"] == ["a"] and g["새로 틀린 문항"] == [] and g["순증"] == 1   # b 는 3개, new 는 기준선 밖


@pytest.mark.parametrize("fatal, failed", [
    ([("D6-115", ["X-1", "X-3"])] * 2, []),
    ([("D6-115", ["X-1"])] * 3, ["② 치명 오통과 수"]),
    ([("D6-115", ["X-2"])], ["② X-2(결함을 폐기)"]),
    ([("D6-001", ["X-3"])], ["② 새 치명 오통과"]),
    ([("D6-001", ["X-2"])], ["② X-2(결함을 폐기)", "② 새 치명 오통과"]),
])
def test_fatal_gate_has_no_hole_under_two_responses(tmp_path, monkeypatch, fatal, failed):
    """2응답 이하라도 X-2 이거나 D6-115 가 아니면 불합격이다."""
    real, path = ec.score, write(tmp_path, [as_candidate(BASE[0])])
    monkeypatch.setattr(ec, "score", lambda p, items: {**real(p, items), "fatal": fatal})
    r = ec.judge(path, CRIT)
    assert [k for k, c in r.items() if k.startswith("②") and not c["ok"]] == failed


def test_uncomparable_logs_are_not_judged(tmp_path):
    good = as_candidate(BASE[0])
    prompt, r6, tail = copy.deepcopy(good), copy.deepcopy(good), as_candidate(BASE[1])
    cases, busy = copy.deepcopy(good), copy.deepcopy(good)
    cases["metadata"]["run_config"]["cases"] = {"k": 4}
    busy["metadata"]["run_config"]["environment"] = {**GOOD_ENV, "other_vram_mib": 5000.0}
    prompt["metadata"]["run_config"]["prompt_version"] = "v2.5"
    del r6["metadata"]["run_config"]["boundary"]
    tail["metadata"]["engine"]["args"] = [*ARGS[:-1], "4"]
    for logs, why in (([prompt], "prompt_version"), ([r6], "R6"), ([cases], "cases"), ([busy], "VRAM"), ([as_candidate(BASE[0], reloads=1)], "다시 적재"),
                      ([as_candidate(BASE[1])], "seeds"), ([good, tail, as_candidate(BASE[2])], "시작 옵션"), ([good, good], "기록은")):
        with pytest.raises(ValueError, match=why):
            ec.judge(write(tmp_path, logs), CRIT)
    path = write(tmp_path, [prompt])[0]
    assert ec.main(["judge", "--log", str(path), "--out-dir", str(tmp_path)]) == 2


# ── 명령 전체 ──

@pytest.fixture
def pc(monkeypatch):
    """조건이 맞는 PC 와 녹화 서버. 남은 RAM 값은 시험하는 PC 와 무관하게 고정한다."""
    monkeypatch.setattr(ec, "start_env", lambda c: GOOD_ENV)
    monkeypatch.setattr(llm.psutil, "virtual_memory", lambda: SimpleNamespace(available=4000 * 2**20))
    monkeypatch.setattr(llm.psutil, "swap_memory", lambda: SimpleNamespace(used=0))
    s = Server(lambda b: GOOD if "response_format" not in b else obeys(b))
    c = s.client()
    monkeypatch.setattr(ec.llm, "client", lambda model=None: c)
    return s


def command(tmp_path, *args):
    code = ec.main([*args, "--out-dir", str(tmp_path)])
    files = sorted(tmp_path.glob(f"{args[0]}_*.json"))
    return code, json.loads(files[-1].read_text(encoding="utf-8")) if files else None


def test_items_command(tmp_path, pc):
    code, out = command(tmp_path, "items", "--model", MODEL)
    assert code == 0 and out["passed"] and {r["item_id"] for r in out["log"]["results"]} == set(CRIT["items"]["ids"])
    assert pc.proc is None   # 끝나면 엔진을 내린다
    other = tmp_path / "other.json"
    out["log"]["results"][0]["response_text"] = ""
    other.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    _, again = command(tmp_path, "items", "--model", MODEL, "--log", str(other))
    assert again["checks"]["설정 비교(기록)"]["판단이 달라진 문항"] == [out["log"]["results"][0]["item_id"]]


def test_run_command_makes_a_judgeable_log(tmp_path, pc):
    """200건 실행 결과는 그대로 judge 가 받는다 — 실행 조건이 빠진 채 몇 시간을 쓰지 않는다."""
    code, log = command(tmp_path, "run", "--model", MODEL, "--seed", "1")
    assert code == 0 and len(log["results"]) == 400
    assert ec.log_problems(log, BASE[0], CRIT) == []


def test_wrong_start_stops_before_the_long_run(tmp_path, pc, monkeypatch):
    pc.args = ARGS[:4]   # --cold-q2-lut 등이 빠진 서버
    assert command(tmp_path, "run", "--model", MODEL, "--seed", "1") == (2, None) and len(pc.bodies) == 1
    monkeypatch.setattr(ec, "start_env", lambda c: {**GOOD_ENV, "avail_phys_mib": 3000})
    assert command(tmp_path, "items", "--model", MODEL) == (2, None) and len(pc.bodies) == 1
