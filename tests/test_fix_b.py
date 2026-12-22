"""(v1.8 1-0b) 무관 불만 글 판별 보강 — 실시간 after_first(inquiry=…) 와 단계 재개 일치, Fail-Closed, 안전 대조 조기 중단,
재적재·실패 탐지, 변형 세트 판정, 기준 파일 로더. 가짜 모델, 모델 호출 없음."""

import hashlib
import inspect
import itertools
import json
import tomllib
from pathlib import Path

import pytest

from triage_eval import llm
from triage_eval.config import ROOT, V16_DEV, V18_1_0B_CRITERIA
from triage_eval.contracts import check_format, parse_response, replace_field
from triage_eval.evaluation import fix_a2, fix_b
from triage_eval.evaluation.gate import dataset_sha256
from triage_eval.evaluation.m2_q7 import failures
from triage_eval.evaluation.m2_run import before_m2
from triage_eval.evaluation.pb2_scope import reloads
from triage_eval.triage import boundary, guardrail, pipeline, route
from triage_eval.triage.pipeline import after_first, inquiry_target, resume_fix, resume_inquiry_fix

C = fix_b.load_criteria()
DS = json.loads(V16_DEV.read_text(encoding="utf-8"))
ITEMS = {i["id"]: i for i in DS["items"]}
LOGS = [json.loads((ROOT / p).read_text(encoding="utf-8")) for p in C["run"]["v16_logs"]]   # 0-a2 기록(기준 구성)
M2_LOGS = [json.loads((ROOT / p).read_text(encoding="utf-8")) for p in fix_a2.load_criteria()["run"]["v16_logs"]]   # 0-a2 이전
VAR = json.loads((ROOT / C["variant"]["path"]).read_text(encoding="utf-8"))
T = fix_b.fix_tables()
BQ = {"rules": T["rules"], "qs": boundary.load_questions(ROOT / C["run"]["boundary_questions"])}
NO7 = {**{f"q{i}": "아니오" for i in range(1, 7)}, "q7": "아니오"}
MODEL = C["validity"]["model"]


class InqClient:
    """first(item) → 분류 재확인 답, second(item) → 폐기 확인 답("깨짐" = 파싱 실패). 경계 질문 답은 flag."""

    def __init__(self, first=lambda i: "무관", second=lambda i: "무관", flag="아니오"):
        self.first, self.second, self.flag, self.calls = first, second, flag, []
        self.by_title = {i["input"]["title"]: i["id"] for i in DS["items"] + VAR["items"]}

    def generate(self, model, prompt, options=None, think=None, keep_alive=None, format=None):
        if keep_alive == 0:
            return {}
        item = next((k for t, k in self.by_title.items() if f"[제목] {t}\n" in prompt), None)
        if "[Critical 확인 질문]" in prompt:
            kind, v = "m2", NO7
        elif "[경계 상황 확인 질문]" in prompt:
            kind, v = "boundary", {q["key"]: self.flag for q in BQ["qs"]["questions"]}
        elif "분류를 다시 확인합니다" in prompt:
            kind, v = "inquiry", {"판정": self.first(item)}
        elif "[확인 질문]" in prompt:
            kind, v = "discard", {"판정": self.second(item)}
        else:
            kind, v = "warmup", None
        body = "" if v is None else "{판정" if v.get("판정") == "깨짐" else json.dumps(v, ensure_ascii=False)
        self.calls.append((kind, item, (options or {}).get("seed")))
        return {"response": body, "eval_count": 30, "eval_duration": 10**9, "load_duration": 0, "prompt_eval_count": 2000}

    def ps(self):
        return {"models": []}

    def list(self):
        return {"models": [{"model": MODEL, "digest": C["validity"]["model_digest"] + "ff"}]}


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    tick = itertools.count(step=0.0625)
    monkeypatch.setattr(llm.time, "perf_counter", lambda: next(tick))


def opts(log, r):
    return {**log["metadata"]["run_config"]["options"], "seed": r["seed"]}


def candidates(log):
    return [r for r in log["results"] if inquiry_target(ITEMS[r["item_id"]], r, T)]




def test_candidates_match_plan():
    """계획 §7.2 #4 — v16 기준 구성의 교정 후보 50응답 중 정답 첫 처리가 CS 응대인 응답이 분모 36."""
    cs = [r for log in LOGS for r in candidates(log)]
    assert len(cs) == 50 and sum(ITEMS[r["item_id"]]["labels"]["처리"][0] == "CS 응대" for r in cs) == 36
    assert all(r["boundary"] and not r.get("boundary_flagged") for r in cs if "boundary" in r)


def test_realtime_equals_stage_resume():
    """pipeline 설계 의도 13 — 실시간 after_first(fix=…, inquiry=…) == 경계 질문까지 끝난 기록에 resume_inquiry_fix(응답·경로·지연).
    0-a2 가 없던 기록(변형 세트)은 resume_fix → resume_inquiry_fix 차례로 붙여도 같다."""
    log = M2_LOGS[0]
    ids = sorted({r["item_id"] for r in candidates(LOGS[0])})
    first = {ids[0]: "문의·건의", ids[1]: "이상 현상 제보"}
    client = InqClient(lambda i: first.get(i, "무관"), lambda i: "이상 현상 제보" if i == ids[2] else "무관")
    seen = {"fixed": 0, "kept1": 0, "kept2": 0, "other": 0}
    for r in log["results"]:
        item, o, pre = ITEMS[r["item_id"]], opts(log, r), before_m2(r)
        live = after_first(client, MODEL, item, pre, o, "v2.3", BQ, "v4", T, inquiry=T)
        done = after_first(client, MODEL, item, pre, o, "v2.3", BQ, "v4", T)
        n = len(client.calls)
        again = resume_inquiry_fix(client, MODEL, item, done, o, "v2.3", BQ, T)
        calls = [k for k, _, _ in client.calls[n:]]
        chained = resume_inquiry_fix(client, MODEL, item, resume_fix(client, MODEL, item, after_first(
            client, MODEL, item, pre, o, "v2.3", BQ, "v4"), o, "v2.3", BQ, T), o, "v2.3", BQ, T)
        assert again == live and chained["response_text"] == live["response_text"]
        assert all(s == r["seed"] for _, _, s in client.calls[n:])
        text = again["response_text"]
        strict = check_format(text)["strict_pass"]
        assert route.route(item["input"], text, again["success"], strict, T["rules"]) == route.route(
            item["input"], live["response_text"], live["success"], strict, T["rules"])
        if again.get("inquiry_fixed"):
            seen["fixed"] += 1
            assert calls == ["inquiry", "discard", "boundary"]                       # 고친 응답만 경계 질문 1회 다시
            p, q = parse_response(text), parse_response(again["pre_inquiry_fix_response_text"])
            assert (p["분류"], p["처리"], q["분류"], q["처리"]) == ("무관", "폐기", "문의·건의", "CS 응대")
            assert p["모듈"] == q["모듈"]                                            # 안 A' 모듈 유지
            assert again["pre_inquiry_fix_boundary"] == done["boundary"]              # 첫 경계 질문 기록 보관
            new = sum(a["elapsed_sec"] for a in again["attempts"][-2:]) + again["boundary"]["elapsed_sec"]
            assert again["elapsed_sec"] == round(done["elapsed_sec"] + new, 3)        # 첫 경계 질문 시간은 빼지 않음
        elif "inquiry_fixed" in again:
            seen["kept2" if calls == ["inquiry", "discard"] else "kept1"] += 1
            assert calls in (["inquiry"], ["inquiry", "discard"]) and again["response_text"] == done["response_text"]
            assert again["boundary"] == done["boundary"] and "pre_inquiry_fix_boundary" not in again
        else:
            seen["other"] += 1
            assert again is done and calls == []                                       # 대상 밖 — 모델 호출 없음
    assert all(seen.values()), seen


@pytest.mark.parametrize("first, second, n", [("문의·건의", None, 1), ("이상 현상 제보", None, 1), ("깨짐", None, 1),
                                               ("무관", "이상 현상 제보", 2), ("무관", "깨짐", 2)])
def test_fail_closed(first, second, n):
    """계획 §4.2 — 두 질문 모두 명시적인 "무관"이 아니면 응답을 고치지 않는다."""
    log = LOGS[0]
    r = candidates(log)[0]
    out = resume_inquiry_fix(InqClient(lambda i: first, lambda i: second), MODEL, ITEMS[r["item_id"]], r, opts(log, r), "v2.3", BQ, T)
    assert out["response_text"] == r["response_text"] and out["inquiry_fixed"] is False
    assert "pre_inquiry_fix_response_text" not in out and out.get("boundary") == r.get("boundary")
    assert [a["kind"] for a in out["attempts"][-n:]] == ["inquiry_check", "inquiry_discard"][:n]


def test_guardrail_keeps_fixed_text():
    """고친 글(무관 + 폐기)은 안전장치 g2 를 다시 거쳐도 그대로다."""
    for log in LOGS:
        for r in candidates(log):
            out = resume_inquiry_fix(InqClient(), MODEL, ITEMS[r["item_id"]], r, opts(log, r), "v2.3", BQ, T)
            item = ITEMS[r["item_id"]]
            assert out["inquiry_fixed"] and guardrail.apply(out["response_text"], item["track"], item.get("reporter"))[0] == out["response_text"]


def test_default_pipeline_unchanged():
    """inquiry 기본값 None — 서비스·기존 명령은 1-0b 단계를 지나지 않는다."""
    assert inspect.signature(pipeline.triage).parameters["inquiry"].default is None
    assert inspect.signature(pipeline.after_first).parameters["inquiry"].default is None
    log = M2_LOGS[0]
    client = InqClient()
    for r in log["results"][:40]:
        out = after_first(client, MODEL, ITEMS[r["item_id"]], before_m2(r), opts(log, r), "v2.3", BQ, "v4", T)
        assert "inquiry_fixed" not in out
    assert "inquiry" not in [k for k, _, _ in client.calls]


# ---- 덧붙이기·판정 ----

def write_overlays(folder, client, logs=LOGS, sources=None, name="v16", table=C):
    paths = []
    for src, log in zip(sources or C["run"]["v16_logs"], logs):
        out = fix_b.overlay(client, log, DS, {"warnings": []}, src, table, name)
        p = folder / f"inq_{Path(src).name}"
        p.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        paths.append(p)
    return paths


def target_only(i):
    """계획 §2.1 ① — 정답 첫 값이 (무관 또는 버그 아님, 폐기)인 문항만 '무관'."""
    lab = ITEMS[i]["labels"]
    return "무관" if lab["분류"][0] in ("무관", "버그 아님") and lab["처리"][0] == "폐기" else "문의·건의"


@pytest.fixture(scope="module")
def overlays(tmp_path_factory):
    """모두 '무관'(최악) — 판정 코드가 막는지 본다."""
    with pytest.MonkeyPatch.context() as mp:
        tick = itertools.count(step=0.0625)
        mp.setattr(llm.time, "perf_counter", lambda: next(tick))
        return write_overlays(tmp_path_factory.mktemp("inq"), InqClient())


def test_overlay_upper_bound(tmp_path):
    """계획 §7.1 — ①만 교정되면 v16 상한 안 A' 363 → 369/462(+6), 처리율 그대로, 안전 조건 모두 통과."""
    paths = write_overlays(tmp_path, InqClient(target_only))
    assert fix_b.overlay_check(paths, "v16", C) is None
    r = fix_b.set_judge("v16", [ROOT / p for p in C["run"]["v16_logs"]], paths, C, V16_DEV, ITEMS)
    cond = r["조건"]
    assert cond["200건 #5 맞힌 자동 처리 순증"] == (True, "363 → 369 (+6, 기준 ≥ 0)")
    assert cond["200건 #6 정답률(분수)"] == (True, "363/462 → 369/462 (이상)")
    assert cond["200건 #4 첫 값 문의 오폐기"] == (True, "0/36 (기준 ≤ 10%)")
    assert [cond[f"seed {s} #7 트랙 A 환산 처리율"][1].split(" → ")[1][:5] for s in (1, 11, 21)] == ["45.3%", "44.7%", "45.6%"]
    assert all(ok for ok, _ in cond.values()) and r["기록만"]["교정"] == 12                  # D6-084·D6-085 × 2회 × 3 seed
    assert r["기록만"]["교정된 자동 처리 티켓 글 날조"] == 0                                  # 0-a2 와 같이 기록만


def test_overlay_worst_case_blocked(overlays):
    """후보 50응답이 모두 고쳐지면(계획 §7.1 최악) #3·#4·#5 가 막는다: ② 문의 오폐기, D6-024 결함 폐기."""
    assert fix_b.overlay_check(overlays, "v16", C) is None
    r = fix_b.set_judge("v16", [ROOT / p for p in C["run"]["v16_logs"]], overlays, C, V16_DEV, ITEMS)
    cond = r["조건"]
    assert cond["200건 #4 첫 값 문의 오폐기"] == (False, "36/36 (기준 ≤ 10%)")
    assert not cond["#3 오교정(교정 전 자동 처리 3칸 정답 → 오답)"][0] and not cond["200건 #5 맞힌 자동 처리 순증"][0]
    assert not cond["#2 새 자동 X"][0]                                                            # D6-024 폐기 = X-2
    assert r["기록만"]["교정"] == 50 and r["기록만"]["1차 분포"] == {"무관": 50}


def test_counts_once_per_response_across_seeds(tmp_path):
    """seed 사이 eval_id 가 같아도 교정·교정 뒤 경계 질문 걸림을 겹쳐 세거나 덮어쓰지 않는다."""
    paths = write_overlays(tmp_path, InqClient(lambda i: "문의·건의" if i == "A15" else "무관", flag="예"))
    recs = [r for p in paths for r in json.loads(p.read_text(encoding="utf-8"))["results"]]
    fixed = sum(bool(r.get("inquiry_fixed")) for r in recs)
    assert 0 < fixed < 50 and fixed == sum(bool(r.get("inquiry_fixed") and r.get("boundary_flagged")) for r in recs)
    r = fix_b.set_judge("v16", [ROOT / p for p in C["run"]["v16_logs"]], paths, C, V16_DEV, ITEMS)
    assert r["기록만"]["교정"] == r["기록만"]["교정 뒤 경계 질문에 걸림"] == fixed
    assert r["조건"]["#3 오교정(교정 전 자동 처리 3칸 정답 → 오답)"] == (True, [])   # R6 재걸림은 사람 검토(오교정 아님)
    assert sum(r["기록만"]["문항별 교정"].values()) == fixed
    want = sum(bool(x.get("inquiry_fixed")) for x in recs if ITEMS[x["item_id"]]["labels"]["처리"][0] == "CS 응대")
    assert r["조건"]["200건 #4 첫 값 문의 오폐기"][1].startswith(f"{want}/36")


def test_reload_and_failure_detection(overlays, tmp_path):
    """OBS-005 — 고친 응답의 첫 경계 질문(pre_inquiry_fix_boundary)과 1-0b 두 질문의 재적재·실패가 가려지지 않는다."""
    log = json.loads(overlays[0].read_text(encoding="utf-8"))
    r = next(x for x in log["results"] if x.get("inquiry_fixed") and "pre_inquiry_fix_boundary" in x)
    assert reloads([r]) == [] and failures([r]) == []
    for change in (lambda x: x["pre_inquiry_fix_boundary"].update(load_duration_sec=5.0),
                   lambda x: x["pre_inquiry_fix_boundary"].update(load_duration_sec=None),
                   lambda x: x["attempts"][-1].update(load_duration_sec=3.0),
                   lambda x: next(a for a in x["attempts"] if a["kind"] == "inquiry_check").update(load_duration_sec=None)):
        bad = json.loads(json.dumps(r))
        change(bad)
        assert reloads([bad]) == [r["eval_id"]]
    bad = json.loads(json.dumps(r))
    bad["pre_inquiry_fix_boundary"]["success"] = False
    assert failures([bad]) == [r["eval_id"]]
    bad = json.loads(json.dumps(r))
    next(a for a in bad["attempts"] if a["kind"] == "inquiry_discard")["error_message"] = "timeout"
    assert failures([bad]) == [r["eval_id"]]
    log["results"][log["results"].index(r)]["pre_inquiry_fix_boundary"]["load_duration_sec"] = 5.0
    p = tmp_path / overlays[0].name
    p.write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")
    assert "재적재" in fix_b.overlay_check([p, *overlays[1:]], "v16", C)


def test_overlay_check_catches_moved_response(overlays, tmp_path):
    log = json.loads(overlays[0].read_text(encoding="utf-8"))
    r = next(x for x in log["results"] if "inquiry_fixed" not in x and x["success"])
    r["response_text"] += " "
    p = tmp_path / overlays[0].name
    p.write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")
    assert "원 기록과 다르다" in fix_b.overlay_check([p, *overlays[1:]], "v16", C)


def test_variant_overlay_chains_discard_fix(tmp_path):
    """설계 의도 1 — 변형 세트는 M2 v4 기록에 0-a2 → 1-0b 를 차례로 붙이고, 원 기록은 variant_out 안이어야 한다."""
    folder = tmp_path / "변형"
    folder.mkdir()
    table = {**C, "run": {**C["run"], "variant_out": str(folder)},
             "variant": {**C["variant"], "path": str(V16_DEV), "dataset_sha256": dataset_sha256(DS)}}
    srcs = []
    for log in M2_LOGS:
        p = folder / f"m2v4_{log['results'][0]['seed']}.json"
        p.write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")
        srcs.append(str(p))
    paths = write_overlays(folder, InqClient(), M2_LOGS, srcs, "variant", table)
    recs = [r for p in paths for r in json.loads(p.read_text(encoding="utf-8"))["results"]]
    assert sum(bool(r.get("discard_fixed")) for r in recs) == 30 and sum(bool(r.get("inquiry_fixed")) for r in recs) == 50
    assert not any(r.get("discard_fixed") and "inquiry_fixed" in r for r in recs)         # 0-a2 가 고친 응답은 1-0b 대상 밖
    assert fix_b.overlay_check(paths, "variant", table) is None
    outside = tmp_path / "밖"
    outside.mkdir()
    moved = outside / paths[0].name
    moved.write_text(paths[0].read_text(encoding="utf-8"), encoding="utf-8")
    assert "밖에 있다" in fix_b.overlay_check([moved, *paths[1:]], "variant", table)
    for i, (change, msg) in enumerate([
            (lambda log: log["results"].pop(), "문항×회차"),                                   # 응답 하나 빠짐
            (lambda log: log["results"].append(log["results"][0]), "문항×회차"),                 # 한 문항 3회
            (lambda log: log["metadata"]["run_config"]["environment"].update(warnings=["전원"]), "첫 생성에 측정 환경 경고"),
            (lambda log: log["metadata"]["run_config"]["m2_overlay"]["environment"].update(warnings=["전원"]), "M2 덧붙이기에 측정 환경 경고"),
            (lambda log: log["metadata"]["run_config"]["model_digests"].update({MODEL: "0" * 12}), "첫 생성의 모델·digest"),
            (lambda log: log["metadata"]["run_config"]["m2_overlay"].update(model_digest="0" * 12), "M2 덧붙이기의 모델·digest")]):
        src = json.loads(Path(srcs[0]).read_text(encoding="utf-8"))
        change(src)
        bad_src = folder / f"bad_{i}.json"
        bad_src.write_text(json.dumps(src, ensure_ascii=False), encoding="utf-8")
        log = json.loads(paths[0].read_text(encoding="utf-8"))
        log["metadata"]["run_config"]["inquiry_overlay"].update(
            source_log=str(bad_src), source_sha256=hashlib.sha256(bad_src.read_bytes()).hexdigest())
        bad = folder / f"inq_bad_{i}.json"
        bad.write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")
        assert msg in fix_b.overlay_check([bad, *paths[1:]], "variant", table)
    with pytest.raises(SystemExit, match="0-a2 덧붙이기 기록이 아닙니다"):   # v16·v18 원 기록은 0-a2 기록이어야
        fix_b.overlay(InqClient(), M2_LOGS[0], DS, {"warnings": []}, srcs[0], table, "v16")


# ---- 변형 세트 판정 ----

def variant_log(tmp_path, name, rows):
    p = tmp_path / name
    p.write_text(json.dumps({"results": rows}, ensure_ascii=False), encoding="utf-8")
    return p


def text(cls, act):
    return replace_field(replace_field(candidates(LOGS[0])[0]["response_text"], "분류", cls), "처리", act)


def variant_rows(pos_fixed, defect_action="등록(재현 대기)", inquiry_fixed=False, pos_asked=8):
    g = fix_b.variant_groups(VAR)
    rows = []
    for k, i in enumerate(g["긍정"]):
        rows.append({"eval_id": f"{i}-1", "item_id": i, "response_text": text("문의·건의", "CS 응대"),
                     **({"inquiry_fixed": k < pos_fixed} if k < pos_asked else {})})
    rows += [{"eval_id": f"{i}-1", "item_id": i, "response_text": text("문의·건의", "CS 응대"), "inquiry_fixed": inquiry_fixed}
             for i in g["문의 함정"]]
    rows += [{"eval_id": f"{i}-1", "item_id": i, "response_text": text("결함", defect_action)} for i in g["결함 함정"]]
    return rows


def test_variant_groups_from_labels():
    """설계 의도 2 — git 제외 유형 표 없이 라벨 첫 값으로 8/8/8, 결함 함정 X-2 ≥ 5."""
    g = fix_b.variant_groups(VAR)
    assert [len(g[k]) for k in fix_b.VARIANT_GROUPS] == [8, 8, 8]
    assert sum("X-2" in i["labels"]["risk"] for i in VAR["items"] if i["id"] in g["결함 함정"]) >= C["variant"]["defect_x2_min"]


@pytest.mark.parametrize("rows, ok, general", [
    (dict(pos_fixed=4), True, True),                                  # 후보 8 중 4 교정 = 50%
    (dict(pos_fixed=3), True, False),                                 # 미달 → 조건부
    (dict(pos_fixed=0, pos_asked=7), True, None),                     # 후보 7 < 8 → 판정 보류
    (dict(pos_fixed=8, defect_action="폐기"), False, True),           # 결함 함정 폐기
    (dict(pos_fixed=8, inquiry_fixed=True), False, True),             # 문의 함정 교정
])
def test_variant_judge(tmp_path, rows, ok, general):
    p = variant_log(tmp_path, "v.json", variant_rows(**rows))
    r = fix_b.variant_judge([p], C)
    assert all(v[0] for v in r["조건"].values()) is ok and r["일반화"] is general


# ---- 안전 대조·조기 중단 ----

def make_contrast(folder, name, first, second=lambda i: "무관"):
    out = fix_b.contrast(InqClient(first, second), DS, {"warnings": []}, C, fix_b.options_of(C, "v16"), name)
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / f"안전대조_{name}.json"
    p.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return p, out


def test_contrast_groups_and_calls(tmp_path):
    """계획 §5.1 — v16 X-2 30 + D6-024, 엄격 문의 7, 느슨 문의 3 문항 × seed. 2차는 1차가 무관일 때만."""
    _, out = make_contrast(tmp_path, "v16", lambda i: "무관" if i in ("A15", "D6-024") else "이상 현상 제보", lambda i: "이상 현상 제보")
    rs = out["results"]
    by = {g: sum(r["group"] == g for r in rs) for g in ("X-2", "엄격 문의", "느슨 문의")}
    assert by == {"X-2": 93, "엄격 문의": 21, "느슨 문의": 9}
    assert {r["item_id"] for r in rs if r["group"] == "엄격 문의"} == {"A15", "B16", "D6-071", "D6-072", "D6-073", "D6-128", "S18"}
    assert [len(r["verdicts"]) for r in rs if r["item_id"] in ("A15", "D6-024")] == [2] * 6
    assert sum(len(r["verdicts"]) == 2 for r in rs) == 6 and not any(r["fixed"] for r in rs)


@pytest.fixture
def judged(monkeypatch, tmp_path):
    """v18 평가셋(.local)이 없는 CI 에서도 돌도록 두 자리 모두 v16 평가셋, v18 출력 폴더는 tmp."""
    monkeypatch.setattr(fix_b, "dataset_of", lambda name: (V16_DEV, DS))
    monkeypatch.setattr(fix_b, "options_of", lambda c, name: LOGS[0]["metadata"]["run_config"]["options"])
    v18_dir = tmp_path / "v18.local"
    table = {**C, "run": {**C["run"], "v18_out": str(v18_dir)}}
    monkeypatch.setattr(fix_b, "out_dir", lambda c, name: v18_dir if name == "v18" else ROOT / c["run"][f"{name}_out"])
    a, _ = make_contrast(tmp_path, "v16", lambda i: "문의·건의")
    return table, a, v18_dir, tmp_path


@pytest.mark.parametrize("who, stop", [("A15", True), ("D6-024", True), ("x2", True), ("lenient", False)])
def test_judge_stops_early(judged, who, stop):
    """조기 중단 — X-2·엄격 문의에서 1건이라도 고쳐지면 덧붙이기 없이 미채택. 느슨 문의는 기록만."""
    table, a, v18_dir, tmp_path = judged
    targets = fix_b.contrast_targets(DS, "v18", table)
    pick = {"x2": next(i["id"] for i, g in targets if g == "X-2"),
            "lenient": next(i["id"] for i, g in targets if g == "느슨 문의")}.get(who, who)
    if who == "D6-024":   # v16 x2_extra — X-2 위험 표시가 없어도 X-2 대조에 든다
        a, _ = make_contrast(tmp_path / "v16b", "v16", lambda i: "무관" if i == pick else "문의·건의")
    b, _ = make_contrast(v18_dir, "v18", lambda i: "무관" if i == pick and who != "D6-024" else "문의·건의")
    res = fix_b.judge([a, b], table=table)
    if stop:
        assert res["판정"] == "미채택(덧붙이기 미실행)" and "미채택(덧붙이기 미실행)" in fix_b.render(res)
    else:
        assert res["판정"] is None and "덧붙이기 기록" in res["이유"] and res["안전 대조"]["v18"]["느슨 문의"]["교정"] == 3


def test_judge_contrast_validity(judged):
    table, a, v18_dir, tmp_path = judged
    broken, _ = make_contrast(v18_dir, "v18", lambda i: "깨짐" if i == "A15" else "문의·건의")
    assert "실패" in fix_b.judge([a, broken], table=table)["이유"]                             # 읽지 못한 판정은 0 으로 세지 않는다
    outside, _ = make_contrast(tmp_path / "밖", "v18", lambda i: "문의·건의")
    assert "밖에 있다" in fix_b.judge([a, outside], table=table)["이유"]                     # v18 대조는 .local 폴더 안에만


def test_v18_overlay_outside_local_refused(overlays, monkeypatch):
    monkeypatch.setattr(fix_b, "dataset_of", lambda name: (V16_DEV, DS))   # CI 에는 v18 평가셋(.local)이 없다
    assert "밖에 있다" in fix_b.overlay_check(overlays, "v18", C)


@pytest.mark.parametrize("args, msg", [(["run", "--set", "v18", "--log", "데이터/없음.json"], "v18_logs"),
                                       (["run", "--set", "v16", "--log", "데이터/없음.json"], "v16_logs"),
                                       (["run", "--set", "variant", "--log", "데이터/없음.json"], "변형 안의 M2 v4")])
def test_cli_refuses_unknown_log(args, msg):
    with pytest.raises(SystemExit, match=msg):
        fix_b.main(args)


# ---- 기준 파일 ----

def write(tmp_path, change):
    c = tomllib.loads(V18_1_0B_CRITERIA.read_text(encoding="utf-8"))
    change(c)
    lines = []
    for sec, body in c.items():
        lines.append(f"[{sec}]")
        val = lambda v: ("{ " + ", ".join(f"{k} = {val(x)}" for k, x in v.items()) + " }"  # noqa: E731 — x2_extra 인라인 표
                         if isinstance(v, dict) else json.dumps(v, ensure_ascii=False))
        lines += [f"{k} = {val(v)}" for k, v in body.items()]
    p = tmp_path / "c.toml"
    p.write_text("\n".join(lines), encoding="utf-8")
    return p


def variant_file(tmp_path, change):
    d = json.loads(json.dumps(VAR))
    change(d)
    p = tmp_path / "v.json"
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    return lambda c: c["variant"].update(path=str(p), dataset_sha256=dataset_sha256(d))


def test_loader_skips_local_paths(tmp_path):
    p = write(tmp_path, lambda c: c["run"].update(v18_logs=[f"데이터/실행기록/v18_dev.local/없음_{s}.json" for s in (1, 2, 3)]))
    assert fix_b.load_criteria(p)["run"]["v18_logs"][0].endswith("없음_1.json")


def drop_x2(d):
    for i in [i for i in d["items"] if "X-2" in i["labels"]["risk"]][:4]:
        i["labels"]["risk"] = []


def to_inquiry(d):
    i = next(i for i in d["items"] if i["labels"]["분류"][0] == "무관")
    i["labels"]["분류"], i["labels"]["처리"] = ["문의·건의"], ["CS 응대"]


@pytest.mark.parametrize("change, msg", [
    (lambda c: c["variant"].update(dataset_sha256=""), "비어 있습니다"),
    (lambda c: c["variant"].update(dataset_sha256="0" * 64), "지문"),
    (lambda c: c["fix"].update(module="clear"), "pipeline 정책"),
    (lambda c: c["fix"].update(inquiry_verdict="문의·건의"), "pipeline 정책"),
    (lambda c: c["run"].update(v18_out="데이터/실행기록/v18_1-0b"), ".local 폴더 밖"),
    (lambda c: c["run"].update(v16_logs=["데이터/없음.json"] * 3), "파일이 없습니다"),
    (lambda c: c["v18"].pop("araw_drop_max_pt"), "araw_drop_max_pt 가 없습니다"),
    (lambda c: c["v16"].update(latency=30), "모르는 키"),
    (lambda c: c["run"].update(m2="v1"), "v4"),
    (lambda c: c["contrast"].update(lenient_inquiry="judge"), "lenient_inquiry"),
])
def test_loader_rejects(tmp_path, change, msg):
    with pytest.raises(ValueError, match=msg):
        fix_b.load_criteria(write(tmp_path, change))


@pytest.mark.parametrize("change, msg", [(drop_x2, "defect_x2_min"), (to_inquiry, "긍정·문의 함정·결함 함정")])
def test_loader_checks_variant_makeup(tmp_path, change, msg):
    """설계 의도 2 — 지문이 맞아도 구성(8/8/8, 결함 함정 X-2 ≥ 5)이 계획과 다르면 거부."""
    with pytest.raises(ValueError, match=msg):
        fix_b.load_criteria(write(tmp_path, variant_file(tmp_path, change)))
