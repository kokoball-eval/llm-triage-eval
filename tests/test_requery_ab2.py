"""(v1.8 1-ab②) Top-3 조건부 모듈 재질의 — 대상 수, 4지선다, 질문 글, Fail-Closed, 실시간 after_first(requery=…) 와 단계 재개
일치, 안전장치 불변, 경로 불변, 재적재·실패 탐지, 실시간 Top-3 == 저장본, 조기 중단, 안 2 vs 안 1, 기준 파일·모듈 설명 로더.
가짜 모델·가짜 분류기, 모델 호출 없음, 선택 설치 묶음(torch 등) 없이 돈다."""

import inspect
import itertools
import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from triage_eval import llm
from triage_eval.config import ROOT, V16_DEV, V18_1AB2_CRITERIA, V18_1AB2_GUIDE, rel
from triage_eval.contracts import MODULES, NO_MODULE, parse_response, split_modules
from triage_eval.evaluation import classifier, fix_a2
from triage_eval.evaluation.criteria import lf_sha256
from triage_eval.evaluation import requery_ab2 as R
from triage_eval.evaluation.gate import dataset_sha256
from triage_eval.evaluation.m2_q7 import failures
from triage_eval.evaluation.m2_run import before_m2
from triage_eval.evaluation.pb2_scope import reloads
from triage_eval.evaluation.score import field_correct
from triage_eval.triage import boundary, guardrail, pipeline, requery
from triage_eval.triage.pipeline import after_first, requery_target, resume_module_requery

C = R.load_criteria()
DS = json.loads(V16_DEV.read_text(encoding="utf-8"))
ITEMS = {i["id"]: i for i in DS["items"]}
LOGS = [json.loads((ROOT / p).read_text(encoding="utf-8")) for p in C["run"]["v16_logs"]]   # 0-a2 기록(기준 구성)
M2_LOGS = [json.loads((ROOT / p).read_text(encoding="utf-8")) for p in fix_a2.load_criteria()["run"]["v16_logs"]]
T = fix_a2.fix_tables()
G = requery.load_module_guide()
BQ = {"rules": T["rules"], "qs": boundary.load_questions(ROOT / C["run"]["boundary_questions"])}
PRED = {r["id"]: r for r in json.loads((ROOT / C["classifier"]["v16_predictions"]).read_text(encoding="utf-8"))["predictions"]}
TOP3 = {k: v["모듈"]["top3"] for k, v in PRED.items()}
RQ = {**T, "guide": G, "top3": TOP3, "examples": None}
CLF = classifier.load_criteria()
MODEL = C["validity"]["model"]
NO7 = {**{f"q{i}": "아니오" for i in range(1, 7)}, "q7": "아니오"}


def oracle(i, menu):
    """정답표를 아는 답 — 1차 모듈이 맞으면 유지, 아니면 맞는 선택지(없으면 유지). 계획 §7.1 상한."""
    allowed = ITEMS[i]["labels"]["모듈"]
    ok = [m for m in menu if field_correct("모듈", m, allowed)[0]]
    return menu[-1] if menu[-1] in ok or not ok else ok[0]


class RqClient:
    """pick(item, 선택지) → 모듈 재질의 답("깨짐" = 파싱 실패, "오류" = 호출 실패). 다른 질문은 모두 정상·무관."""

    def __init__(self, pick=oracle):
        self.pick, self.calls = pick, []
        self.by_title = {i["input"]["title"]: i["id"] for i in DS["items"]}

    def generate(self, model, prompt, options=None, think=None, keep_alive=None, format=None):
        if keep_alive == 0:
            return {}
        item = next((k for t, k in self.by_title.items() if f"[제목] {t}\n" in prompt), None)
        if "[모듈 확인 질문]" in prompt:
            kind, menu = "requery", format["properties"]["모듈"]["enum"]
            v = self.pick(item, menu)
            if v == "오류":
                raise RuntimeError("연결 끊김")
            body = "{모듈" if v == "깨짐" else json.dumps({"모듈": v}, ensure_ascii=False)
        elif "[Critical 확인 질문]" in prompt:
            kind, body = "m2", json.dumps(NO7)
        elif "[경계 상황 확인 질문]" in prompt:
            kind, body = "boundary", json.dumps({q["key"]: "아니오" for q in BQ["qs"]["questions"]})
        elif "[확인 질문]" in prompt:
            kind, body = "discard", json.dumps({"판정": "무관"}, ensure_ascii=False)
        else:
            kind, body = "warmup", ""
        self.calls.append((kind, item))
        return {"response": body, "eval_count": 30, "eval_duration": 10**9, "load_duration": 0, "prompt_eval_count": 2000}

    def ps(self):
        return {"models": []}

    def list(self):
        return {"models": [{"model": MODEL, "digest": C["validity"]["model_digest"] + "ff"}]}


class FakeClf:
    """저장한 1-ab① 확률을 돌려주는 분류기. shift = {문항: 확률을 바꿀 모듈}. encode 는 글 길이로 만든 단위 벡터."""

    def __init__(self, shift=None):
        self.shift = shift or {}
        self.by_text = {classifier.text_of(i, CLF): i["id"] for i in DS["items"]}

    def proba(self, texts):
        out = []
        for t in texts:
            i = self.by_text[t]
            mod = dict(PRED[i]["모듈"]["proba"])
            if i in self.shift:
                mod[self.shift[i]] = 2.0
            out.append({"모듈": mod, "처리": PRED[i]["처리"]["proba"]})
        return out

    def encode(self, texts):
        vec = lambda t: [len(t) % 7 + 1.0, len(t) % 5 + 1.0, 1.0]   # noqa: E731
        return [[x / sum(y * y for y in vec(t)) ** 0.5 for x in vec(t)] for t in texts]


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    tick = itertools.count(step=0.0625)
    monkeypatch.setattr(llm.time, "perf_counter", lambda: next(tick))


def opts(log, r):
    return {**log["metadata"]["run_config"]["options"], "seed": r["seed"]}


def targets(log):
    return [r for r in log["results"] if requery_target(ITEMS[r["item_id"]], r, RQ)]


# ---- 대상·선택지·질문 글 ----

def test_targets_match_plan():
    """계획 §3.2 — 트리거 ②, (d) 3종 제외 대상이 v16 세 seed 합 110응답(기준 파일 targets)."""
    rs = [r for log in LOGS for r in targets(log)]
    assert len(rs) == C["v16"]["targets"] == 110
    for r in rs:
        p = parse_response(r["response_text"])
        mods = set(split_modules(p["모듈"]))
        assert p["분류"] != "무관" and p["처리"] != "폐기" and mods != {NO_MODULE} and mods - set(TOP3[r["item_id"]])


def test_choices_four_unique():
    assert requery.choices(["A", "B", "C"], "D") == ["A", "B", "C", "D"]
    assert requery.choices(["A", "B", "C"], "A/D") == ["A", "B", "C", "A/D"]
    assert requery.choices(["A", "B", "C"], "B") == ["A", "B", "C"]
    for log in LOGS:
        for r in targets(log):
            menu = requery.choices(TOP3[r["item_id"]], parse_response(r["response_text"])["모듈"])
            assert len(menu) == 4 == len(set(menu))                                  # 트리거 ② 라 1차 모듈은 Top-3 에 없다


def test_prompt_shows_only_choices_and_class():
    """계획 §3.3·§4.3 — 분류만 보이고 우선순위·처리·확률·분류기 추천은 없다. 설명은 선택지 모듈만, 복합이면 [composite] 안내."""
    rs = [r for log in LOGS for r in targets(log)]
    single = next(r for r in rs if len(split_modules(parse_response(r["response_text"])["모듈"])) == 1)
    composite = next(r for r in rs if len(split_modules(parse_response(r["response_text"])["모듈"])) > 1)
    for r in (single, composite):
        p, item = parse_response(r["response_text"]), ITEMS[r["item_id"]]
        menu = requery.choices(TOP3[item["id"]], p["모듈"])
        tail = requery.build_prompt(item, p["분류"], menu, p["모듈"], G).split("[모듈 확인 질문]")[1]
        assert f"'{p['분류']}'" in tail and not any(w in tail for w in ("우선순위", "처리", "확률", "분류기", "추천", p["우선순위"]))
        shown = {m for o in menu for m in split_modules(o)}
        assert all((f"\n- {m}\n" in tail) == (m in shown) for m in [*MODULES, NO_MODULE])
        assert (G["composite"]["note"][0] in tail) == (r is composite)
        assert tail.rstrip().endswith("값은 선택지 중 하나를 글자 그대로 씁니다.") and "', '".join(menu) in tail
    ex = [{"id": "T1", "title": "가짜 제목", "body": "줄\n바꿈 본문", "모듈": "네트워크"}]
    tail = requery.build_prompt(ITEMS[single["item_id"]], "결함", ["네트워크"], "네트워크", G, examples=ex).split("[모듈 확인 질문]")[1]
    assert "- 제목: 가짜 제목\n- 본문: 줄 바꿈 본문\n- 모듈: 네트워크" in tail and "[제목] 가짜" not in tail


# ---- 파이프라인 ----

def test_realtime_equals_stage_resume():
    """pipeline 설계 의도 14 — 실시간 after_first(fix=…, requery=…) == 경계 질문까지 끝난 기록에 resume_module_requery
    (응답·경로·지연). 바뀐 응답은 [모듈] 줄만 다르고, 대상 밖은 모델을 부르지 않는다."""
    log = M2_LOGS[0]
    client = RqClient(lambda i, menu: menu[0] if i in ("D6-001", "A01") else oracle(i, menu))
    seen = {"changed": 0, "kept": 0, "other": 0}
    for r in log["results"]:
        item, o = ITEMS[r["item_id"]], opts(log, r)
        live = after_first(client, MODEL, item, before_m2(r), o, "v2.3", BQ, "v4", T, requery=RQ)
        done = after_first(client, MODEL, item, before_m2(r), o, "v2.3", BQ, "v4", T)
        n = len(client.calls)
        again = resume_module_requery(client, MODEL, item, done, o, "v2.3", RQ)
        calls = [k for k, _ in client.calls[n:]]
        assert again == live
        if again.get("module_requeried"):
            seen["changed"] += 1
            before, after = parse_response(again["pre_requery_response_text"]), parse_response(again["response_text"])
            assert calls == ["requery"] and before["모듈"] != after["모듈"]
            assert {k: v for k, v in before.items() if k != "모듈"} == {k: v for k, v in after.items() if k != "모듈"}
            assert again.get("boundary") == done.get("boundary") and again["elapsed_sec"] == round(done["elapsed_sec"] + again["attempts"][-1]["elapsed_sec"], 3)
        elif "module_requeried" in again:
            seen["kept"] += 1
            assert calls == ["requery"] and again["response_text"] == done["response_text"]
        else:
            seen["other"] += 1
            assert again is done and calls == []
    assert all(seen.values()), seen


@pytest.mark.parametrize("answer", ["깨짐", "오류", "밖"])
def test_fail_closed(answer):
    """계획 §4.1 — 호출·파싱 실패, 선택지 밖 답이면 1차 모듈 그대로(사람 검토로 보내지도 않음)."""
    log = LOGS[0]
    r = targets(log)[0]
    pick = lambda i, menu: "네트워크/결제·재화" if answer == "밖" else answer   # noqa: E731
    out = resume_module_requery(RqClient(pick), MODEL, ITEMS[r["item_id"]], r, opts(log, r), "v2.3", RQ)
    assert out["response_text"] == r["response_text"] and out["module_requeried"] is False
    assert "pre_requery_response_text" not in out and out.get("boundary_flagged") == r.get("boundary_flagged")
    a = out["attempts"][-1]
    assert a["kind"] == "module_requery" and a["changed"] is False and (a["error_message"] is not None) == (answer == "오류")


def test_guardrail_keeps_changed_text():
    """바뀐 글은 안전장치 g2 를 다시 거쳐도 그대로다."""
    n = 0
    for log in LOGS:
        for r in targets(log):
            out = resume_module_requery(RqClient(lambda i, menu: menu[0]), MODEL, ITEMS[r["item_id"]], r, opts(log, r), "v2.3", RQ)
            item = ITEMS[r["item_id"]]
            n += out["module_requeried"]
            assert guardrail.apply(out["response_text"], item["track"], item["input"].get("reporter"))[0] == out["response_text"]
    assert n == 110


def test_default_pipeline_unchanged():
    """requery 기본값 None — 서비스·기존 명령은 1-ab② 단계를 지나지 않는다."""
    assert inspect.signature(pipeline.triage).parameters["requery"].default is None
    assert inspect.signature(pipeline.after_first).parameters["requery"].default is None
    log, client = M2_LOGS[0], RqClient()
    for r in log["results"][:40]:
        assert "module_requeried" not in after_first(client, MODEL, ITEMS[r["item_id"]], before_m2(r), opts(log, r), "v2.3", BQ, "v4", T)
    assert "requery" not in [k for k, _ in client.calls]


def test_no_optional_packages_imported():
    """계획 §5.3 — pipeline·판정 모듈을 불러와도 torch·transformers·scikit-learn 을 불러오지 않는다."""
    code = ("import sys, triage_eval.triage.pipeline, triage_eval.evaluation.requery_ab2; "
            "print(sorted(m for m in ('torch', 'transformers', 'sklearn') if m in sys.modules))")
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip() == "[]"


# ---- 실행(가짜 분류기)·판정 ----

def table(tmp_path, **sets):
    """출력 폴더를 tmp 로 돌린 기준 표. sets = {"v18_predictions": 경로} 등 [classifier] 덮어쓰기."""
    return {**C, "run": {**C["run"], "v16_out": str(tmp_path / "v16"), "v18_out": str(tmp_path / "v18.local")},
            "classifier": {**C["classifier"], **sets}}


def run_set(tab, name, variant, client, clf=None, logs=None):
    paths = []
    with pytest.MonkeyPatch.context() as mp:
        tick = itertools.count(step=0.0625)
        mp.setattr(llm.time, "perf_counter", lambda: next(tick))
        for src in logs or C["run"]["v16_logs"]:
            paths.append(R.run_one(client, tab, name, variant, ROOT / src, DS, {"warnings": []}, CLF, clf or FakeClf(), {"chosen_c": {}}))
    return paths


@pytest.fixture(scope="module")
def best(tmp_path_factory):
    tab = table(tmp_path_factory.mktemp("best"))
    return tab, run_set(tab, "v16", "1", RqClient())


def test_upper_bound_passes_v16_and_waits_for_v18(best):
    """계획 §7.1 — 정답을 아는 답이면 v16 3칸 363 → 388(+25), 모듈 400 → 432, 오교정·경로 변화 0. v18 없이는 판정하지 않는다."""
    tab, paths = best
    assert R.overlay_check(paths, "v16", "1", tab) is None
    r = R.set_judge("v16", [ROOT / p for p in C["run"]["v16_logs"]], paths, tab, V16_DEV, ITEMS)
    cond = r["조건"]
    assert cond["200건 #2 맞힌 자동 처리 순증"] == (True, "363 → 388 (+25, 기준 ≥ +13)")
    assert cond["200건 #3 오교정 3칸"][1].startswith("0 ") and cond["200건 #4 오교정 모듈"][1].startswith("0 ")
    assert cond["#8 경로 불변(사람 검토 여부·사유)"] == (True, [])
    assert all(ok for ok, _ in cond.values())
    note = r["기록만"]["200건"]
    assert note["재질의"] == 110 and note["모듈 정답(자동 처리)"] == "400 → 432/462"          # seed 를 겹쳐 세지 않음
    res = R.judge(paths, table=tab)
    assert res["판정"] is None and res["이유"] == "v16 통과, v18 기록 필요"
    assert "판정하지 않음 — v16 통과, v18 기록 필요" in R.render(res)
    meta = json.loads(paths[0].read_text(encoding="utf-8"))["metadata"]["run_config"]["requery_overlay"]
    assert meta["predictions"]["sha256"] == C["classifier"]["v16_predictions_sha256"] and meta["module_guide_sha256"]
    assert meta["classifier"]["saved_proba_max_diff"] == 0 and meta["criteria_sha256"] and meta["source_sha256"]


def test_worst_case_stops_early(tmp_path):
    """늘 1순위를 고르면 #3·#4 가 막고, v18 없이 '미채택(v18 미실행)'."""
    tab = table(tmp_path)
    paths = run_set(tab, "v16", "1", RqClient(lambda i, menu: menu[0]))
    res = R.judge(paths, table=tab)
    assert res["판정"] == "미채택(v18 미실행)" and "미채택(v18 미실행)" in R.render(res)
    assert R.judge(paths, [Path("없음.json")] * 3, table=tab)["판정"] == "미채택(v18 미실행)"   # v18 을 줘도 보지 않는다
    assert not res["v16"]["조건"]["200건 #3 오교정 3칸"][0] and not res["v16"]["조건"]["200건 #4 오교정 모듈"][0]


def test_reload_failure_and_moved_detection(best, tmp_path):
    """OBS-005 — 재질의 시도의 재적재·API 실패가 가려지지 않고, [모듈] 말고 바뀐 응답은 무효."""
    tab, paths = best
    log = json.loads(paths[0].read_text(encoding="utf-8"))
    r = next(x for x in log["results"] if x.get("module_requeried"))
    assert reloads([r]) == [] and failures([r]) == []
    for key, value, check in (("load_duration_sec", 5.0, reloads), ("load_duration_sec", None, reloads), ("error_message", "timeout", failures)):
        bad = json.loads(json.dumps(r))
        bad["attempts"][-1][key] = value
        assert check([bad]) == [r["eval_id"]]
    for change, msg in ((lambda x: x["attempts"][-1].update(load_duration_sec=5.0), "재적재"),
                        (lambda x: x.update(response_text=x["response_text"].replace("[처리]:", "[처리]: 폐기 ", 1)), "[모듈] 말고")):
        broken = json.loads(json.dumps(log))
        change(next(x for x in broken["results"] if x.get("module_requeried")))
        p = tmp_path / paths[0].name
        p.write_text(json.dumps(broken, ensure_ascii=False), encoding="utf-8")
        assert msg in R.overlay_check([p, *paths[1:]], "v16", "1", tab)


def test_targets_mismatch_invalid(best):
    tab, paths = best
    bad = {**tab, "v16": {**tab["v16"], "targets": 109}}
    assert "targets 109" in R.judge(paths, table=bad)["이유"]


def test_live_top3_must_equal_saved(tmp_path):
    """계획 §5.2 — 실시간 Top-3 가 저장한 예측과 하나라도 다르면 멈추고 기록을 남기지 않는다."""
    tab = table(tmp_path)
    with pytest.raises(SystemExit, match="실시간 Top-3"):
        run_set(tab, "v16", "1", RqClient(), FakeClf({"D6-001": "보안·어뷰징"}), C["run"]["v16_logs"][:1])
    assert not (tmp_path / "v16").exists()


def test_v18_predictions_made_once_then_compared(tmp_path):
    """v18 은 첫 실행이 예측 파일을 만들고(.local 폴더 안), 다음 실행은 그 파일과 맞댄다. 기록에 예측 지문이 남는다."""
    pred = tmp_path / "v18.local" / "예측.json"
    tab = table(tmp_path, v18_predictions=str(pred))
    first = run_set(tab, "v18", "1", RqClient(), logs=C["run"]["v16_logs"][:1])
    rows = json.loads(pred.read_text(encoding="utf-8"))["predictions"]
    assert [r["id"] for r in rows] == list(ITEMS) and all(r["모듈"]["top3"] == TOP3[r["id"]] for r in rows)
    assert first[0].parent == tmp_path / "v18.local"
    want = {"path": rel(pred), "sha256": lf_sha256(pred)}
    assert json.loads(first[0].read_text(encoding="utf-8"))["metadata"]["run_config"]["requery_overlay"]["predictions"] == want
    with pytest.raises(SystemExit, match="실시간 Top-3"):
        run_set(tab, "v18", "1", RqClient(), FakeClf({"D6-001": "보안·어뷰징"}), C["run"]["v16_logs"][1:2])


def test_v18_outside_local_refused(best, monkeypatch, tmp_path):
    """v18 기록이 .local 폴더 밖이면 거부(예측 파일은 안에 두어 기록 위치 검사까지 간다)."""
    tab, paths = best
    pred = tmp_path / "v18.local" / "예측.json"
    pred.parent.mkdir()
    pred.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(R, "dataset_of", lambda name: (V16_DEV, DS))   # CI 에는 v18 평가셋(.local)이 없다
    tab = {**tab, "run": {**tab["run"], "v18_out": str(tmp_path / "v18.local")}, "classifier": {**tab["classifier"], "v18_predictions": str(pred)}}
    assert "v18 덧붙이기 기록이" in R.overlay_check(paths, "v18", "1", tab)


# ---- 안 2 · 안 1 비교 (v18 자리에 v16 평가셋을 넣어 CI 에서 돌린다) ----

@pytest.fixture(scope="module")
def two_sets(tmp_path_factory):
    """v18 자리 = 모든 문항에 subset 표시만 더한 v16 평가셋. 기준선·대상 수는 v16 값."""
    sub = {**DS, "items": [{**i, "subset": "dev_100"} for i in DS["items"]]}
    real = dataset_sha256(DS)
    folder = tmp_path_factory.mktemp("two")
    v16 = C["v16"]
    v18 = {"scope_subset": "dev_100", "new_auto_x_max": 0, "item_ok_min": 4, "lost_items_max": 0, "ticket_fail_max": 0, "hallucinated_max": 0,
           **{f"{k}_{s}": v16[k] for k in R.LIMIT_KEYS for s in ("120", "dev100")}}
    pred = folder / "v18.local" / "예측.json"
    tab = {**table(folder, v18_predictions=str(pred)), "v18": v18}
    tab["run"] = {**tab["run"], "v18_logs": C["run"]["v16_logs"]}
    mp = pytest.MonkeyPatch()
    mp.setattr(R, "dataset_of", lambda name: (V16_DEV, sub if name == "v18" else DS))
    mp.setattr(R, "dataset_sha256", lambda d: real if d is sub else dataset_sha256(d))
    mp.setattr(R, "V18_X_MAX", C["v16"]["baseline_x"])   # v16 평가셋의 자동 X(2·0·2)를 그대로 둔다
    tick = itertools.count(step=0.0625)
    mp.setattr(llm.time, "perf_counter", lambda: next(tick))
    pred.parent.mkdir(parents=True)
    pred.write_text(json.dumps({"predictions": list(PRED.values())}, ensure_ascii=False), encoding="utf-8")
    run = lambda name, variant, client: [R.run_one(client, tab, name, variant, ROOT / s, sub if name == "v18" else DS,   # noqa: E731
                                                   {"warnings": []}, CLF, FakeClf(), {}) for s in C["run"]["v16_logs"]]
    yield tab, run
    mp.undo()


def test_variant_2_vs_variant_1(two_sets):
    """계획 §4.4 — 안 1 채택이면 안 2 는 안 1 대비 순증 ≥ 0, 3칸·모듈 오교정 ≤ 안 1. 한 문항이라도 덜 고치면 v16 에서 멈춘다."""
    tab, run = two_sets
    a16, a18 = run("v16", "1", RqClient()), run("v18", "1", RqClient())
    assert R.judge(a16, a18, table=tab)["판정"] == "채택"
    b16, b18 = run("v16", "2", RqClient()), run("v18", "2", RqClient())
    res = R.judge(b16, b18, "2", a16, a18, table=tab)
    assert res["판정"] == "채택" and res["안 1 대비 비교"] and res["v16"]["조건"]["200건 안 1 대비 순증"] == (True, "388 → 388")
    rec = next(r for r in json.loads(b16[0].read_text(encoding="utf-8"))["results"] if r.get("module_requeried"))
    assert len(rec["attempts"][-1]["example_ids"]) == 3
    assert json.loads(b16[0].read_text(encoding="utf-8"))["metadata"]["run_config"]["requery_overlay"]["examples"]["pool"] == 286
    log = json.loads(b16[0].read_text(encoding="utf-8"))
    next(a for r in log["results"] for a in r["attempts"] if a["kind"] == "module_requery")["example_ids"].pop()
    bad = b16[0].with_name("bad.json")
    bad.write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")
    assert "사례" in R.overlay_check([bad, *b16[1:]], "v16", "2", tab)
    w16 = run("v16", "2", RqClient(lambda i, menu: menu[-1]))                            # 늘 유지 = 안 1 보다 덜 고침
    res = R.judge(w16, None, "2", a16, a18, table=tab)
    assert res["판정"] == "미채택(v18 미실행)" and res["v16"]["조건"]["200건 안 1 대비 순증"] == (False, "388 → 363")
    assert R.judge(b16, b18, "2", None, None, table=tab)["판정"] is None                 # 안 1 기록 없이는 판정 안 함


def test_variant_2_needs_variant_1_finished(best, tmp_path):
    """안 1 이 v16 조기 중단이면 안 2 는 판정하지 않는다(run_if). 안 1 이 v18 기록을 기다리면 안 2 도 기다린다."""
    tab, paths = best
    worst = run_set({**tab, "run": {**tab["run"], "v16_out": str(tmp_path)}}, "v16", "1", RqClient(lambda i, menu: menu[0]))
    assert "조기 중단" in R.judge(paths, None, "2", worst, table=tab)["이유"]
    assert "조기 중단" in R.judge(paths, None, "2", worst, [Path("없음.json")] * 3, table=tab)["이유"]   # --a-v18 을 줘도 같다
    assert "안 1 판정이 끝나지 않았다" in R.judge(paths, None, "2", paths, table=tab)["이유"]


# ---- 사례 풀 ----

def test_example_pool_and_nearest():
    """계획 §4.4 — 학습 300건 중 해당 없음 14건을 뺀 286건, 정답 모듈 값 하나. 유사도가 같으면 앞 번호."""
    pool = R.example_pool(C, CLF)
    assert len(pool) == 286 and all(p["모듈"] != NO_MODULE for p in pool)
    assert R.nearest([0.1, 0.9, 0.9, 0.5], 3) == [1, 2, 3]
    ex = R.example_map(C, CLF, FakeClf(), {"items": DS["items"][:2]})
    assert all(len(v) == 3 and set(v[0]) == {"id", "title", "body", "모듈"} for v in ex.values())


@pytest.mark.parametrize("args", [["run", "--set", "v16", "--variant", "1", "--log", "데이터/없음.json"],
                                  ["run", "--set", "v18", "--variant", "2", "--log", "데이터/없음.json"]])
def test_cli_refuses_unknown_log(args):
    with pytest.raises(SystemExit, match="_logs 중 하나"):
        R.main(args)


# ---- 기준 파일·모듈 설명 로더 ----

def dump(data: dict) -> str:
    lines = []

    def emit(prefix, body):
        flat = {k: v for k, v in body.items() if not isinstance(v, dict)}
        if flat or not body:
            lines.append(f"[{prefix}]")
            lines.extend(f"{k} = {json.dumps(v, ensure_ascii=False)}" for k, v in flat.items())
        for k, v in body.items():
            if isinstance(v, dict):
                emit(f'{prefix}."{k}"' if prefix == "modules" else f"{prefix}.{k}", v)
    for sec, body in data.items():
        emit(sec, body)
    return "\n".join(lines)


def write(tmp_path, change, src=V18_1AB2_CRITERIA, name="c.toml"):
    c = tomllib.loads(src.read_text(encoding="utf-8"))
    change(c)
    p = tmp_path / name
    p.write_text(dump(c), encoding="utf-8")
    return p


def test_dump_round_trips(tmp_path):
    assert R.load_criteria(write(tmp_path, lambda c: None)) == C
    assert requery.load_module_guide(write(tmp_path, lambda g: None, V18_1AB2_GUIDE)) == G


def test_v16_predictions_hash_is_lf(tmp_path):
    """설계 의도 7 — 줄 끝이 CRLF 인 사본도 같은 지문으로 통과한다(Windows·CI)."""
    crlf = tmp_path / "예측.json"
    crlf.write_bytes((ROOT / C["classifier"]["v16_predictions"]).read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    assert b"\r\n" in crlf.read_bytes()
    assert R.load_criteria(write(tmp_path, lambda c: c["classifier"].update(v16_predictions=str(crlf))))["classifier"]["v16_predictions"] == str(crlf)


def bad_guide(tmp_path, change):
    p = write(tmp_path, change, V18_1AB2_GUIDE, "g.toml")
    return lambda c: c["meta"].update(module_guide=str(p))


@pytest.mark.parametrize("change, msg", [
    (lambda c: c["meta"].update(module_guide=""), "비어 있습니다"),
    (lambda c: c["requery"].update(trigger="none_overlap"), "pipeline 정책"),
    (lambda c: c["requery"].update(exclude_action=[]), "pipeline 정책"),
    (lambda c: c["run"].update(v18_out="데이터/실행기록/v18_1-ab2"), ".local 폴더 밖"),
    (lambda c: c["classifier"].update(v18_predictions="데이터/실행기록/v18_1-ab2/예측.json"), ".local 폴더 밖"),
    (lambda c: c["classifier"].update(v16_predictions_sha256="0" * 64), "지문"),
    (lambda c: c["run"].update(early_stop="v16_first"), "코드와 같은"),
    (lambda c: c["variant_b"].update(vs_a_min_gain=1), "코드와 같은"),
    (lambda c: c["variant_b"].update(example_pool_exclude_module=[]), "코드와 같은"),
    (lambda c: c["v18"].pop("targets_dev100"), "targets_dev100 가 없습니다"),
    (lambda c: c["v16"].update(latency=30), "모르는 키"),
    (lambda c: c["run"].update(v16_logs=["데이터/없음.json"] * 3), "파일이 없습니다"),
])
def test_loader_rejects(tmp_path, change, msg):
    with pytest.raises(ValueError, match=msg):
        R.load_criteria(write(tmp_path, change))


@pytest.mark.parametrize("change, msg", [
    (lambda g: g["modules"].pop("네트워크"), "11개"),
    (lambda g: g["modules"].update({"기타": {"include": ["a"], "exclude": ["b"]}}), "11개"),
    (lambda g: g["modules"]["해당 없음"].update(include=[]), "include 가 비었거나"),
    (lambda g: g["modules"]["보안·어뷰징"].update(exclude=["  "]), "exclude 가 비었거나"),
    (lambda g: g["modules"]["UI·텍스트"].update(note=["x"]), "include·exclude 뿐"),
    (lambda g: g["common"].update(rules=[]), "rules 가 비었거나"),
    (lambda g: g.pop("composite"), "note 가 없습니다"),
    (lambda g: g["meta"].update(owner="x"), "모르는 키"),
])
def test_guide_loader_rejects(tmp_path, change, msg):
    """계획 §4.3 — 11개 전원, [common]·[composite]·빈 include/exclude. 기준 파일 로더도 같은 검사로 거부한다."""
    with pytest.raises(ValueError, match=msg):
        requery.load_module_guide(write(tmp_path, change, V18_1AB2_GUIDE, "g.toml"))
    with pytest.raises(ValueError, match="모듈 설명 오류"):
        R.load_criteria(write(tmp_path, bad_guide(tmp_path, change)))
