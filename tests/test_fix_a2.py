"""(v1.8 0-a2) 폐기 확인 연동 교정 — 실시간 after_first(fix=…) 와 단계 재개 덧붙이기 일치, Fail-Closed, 안전 대조 조기 중단,
기준 파일 로더. 가짜 모델, 모델 호출 없음."""

import itertools
import json
import tomllib

import pytest

from triage_eval import llm
from triage_eval.config import ROOT, V16_DEV, V18_0A2_CRITERIA
from triage_eval.contracts import parse_response
from triage_eval.evaluation import fix_a2
from triage_eval.evaluation.m2_run import before_m2
from triage_eval.triage import boundary, guardrail
from triage_eval.triage.pipeline import after_first, fix_target, resume_fix

C = fix_a2.load_criteria()
DS = json.loads(V16_DEV.read_text(encoding="utf-8"))
ITEMS = {i["id"]: i for i in DS["items"]}
LOGS = [json.loads((ROOT / p).read_text(encoding="utf-8")) for p in C["run"]["v16_logs"]]
FIX = fix_a2.fix_tables()
BQ = {"rules": FIX["rules"], "qs": boundary.load_questions(ROOT / C["run"]["boundary_questions"])}
NO7 = {**{f"q{i}": "아니오" for i in range(1, 7)}, "q7": "아니오"}


class FixClient:
    """verdict(item_id) → 폐기 확인 답: "무관" · "이상 현상 제보" · "깨짐"(파싱 실패). 경계 질문은 모두 아니오."""

    def __init__(self, verdict=lambda i: "무관", flag="아니오"):
        self.verdict, self.flag, self.calls = verdict, flag, []
        self.by_title = {i["input"]["title"]: i["id"] for i in DS["items"]}

    def generate(self, model, prompt, options=None, think=None, keep_alive=None, format=None):
        if keep_alive == 0:
            return {}
        item = next((k for t, k in self.by_title.items() if f"[제목] {t}\n" in prompt), None)
        if "[Critical 확인 질문]" in prompt:
            kind, body = "m2", json.dumps(NO7, ensure_ascii=False)
        elif "[경계 상황 확인 질문]" in prompt:
            kind, body = "boundary", json.dumps({q["key"]: self.flag for q in BQ["qs"]["questions"]}, ensure_ascii=False)
        elif "[확인 질문]" in prompt:
            v = self.verdict(item)
            kind, body = "discard", "{판정" if v == "깨짐" else json.dumps({"판정": v}, ensure_ascii=False)
        else:
            kind, body = "warmup", ""
        self.calls.append((kind, item, (options or {}).get("seed")))
        return {"response": body, "eval_count": 30, "eval_duration": 10**9, "load_duration": 0, "prompt_eval_count": 2000}

    def ps(self):
        return {"models": []}

    def list(self):
        return {"models": [{"model": C["run"]["model"], "digest": C["run"]["digest"] + "ff"}]}


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    """호출마다 0.0625초 — 지연 합계를 실시간·덧붙이기에서 똑같이 비교한다."""
    tick = itertools.count(step=0.0625)
    monkeypatch.setattr(llm.time, "perf_counter", lambda: next(tick))


def targets(log):
    return [r for r in log["results"] if fix_target(ITEMS[r["item_id"]], r, FIX)]


def opts(log, r):
    return {**log["metadata"]["run_config"]["options"], "seed": r["seed"]}


VERDICT = {"A16": "무관", "A19": "이상 현상 제보", "D6-083": "깨짐", "D6-087": "무관", "D6-091": "무관"}


def test_targets_match_plan():
    """계획 §6 — v16 기준 구성의 교정 대상은 R10a 단독·모듈 해당 없음 30응답(A17 6응답은 모듈 보안·어뷰징이라 빠짐)."""
    ts = [r for log in LOGS for r in targets(log)]
    assert len(ts) == 30 and "A17" not in {r["item_id"] for r in ts}
    assert {r["item_id"] for r in targets(LOGS[0])} == set(VERDICT)


def test_realtime_equals_stage_resume():
    """설계 의도 12 — 같은 입력이면 실시간 after_first(fix=…) == 경계 질문까지 끝난 기록에 resume_fix.
    원 경계 질문이 더 느렸던 기록(0.5초)이어도 지연은 떼어 낸 만큼 빠진다. 대상 밖 응답은 그대로."""
    log = LOGS[0]
    picked = targets(log) + [r for r in log["results"] if not fix_target(ITEMS[r["item_id"]], r, FIX)][:20]
    client = FixClient(lambda i: VERDICT.get(i, "무관"))
    fixed = kept = 0
    for r in picked:
        item, o, pre = ITEMS[r["item_id"]], opts(log, r), before_m2(r)
        live = after_first(client, "gemma4:12b", item, pre, o, "v2.3", BQ, "v4", FIX)
        done = after_first(client, "gemma4:12b", item, pre, o, "v2.3", BQ, "v4")
        if "boundary" in done:
            done = {**done, "elapsed_sec": round(done["elapsed_sec"] + 0.5, 3),
                    "boundary": {**done["boundary"], "elapsed_sec": round(done["boundary"]["elapsed_sec"] + 0.5, 3)}}
        n = len(client.calls)
        again = resume_fix(client, "gemma4:12b", item, done, o, "v2.3", BQ, FIX)
        new_calls = client.calls[n:]
        assert all(seed == r["seed"] for _, _, seed in new_calls)                           # 원 seed
        if again.get("discard_fixed"):
            fixed += 1
            assert again == live
            assert [k for k, _, _ in new_calls] == ["discard", "boundary"]                  # 교정한 응답만 경계 질문 다시
            assert parse_response(again["response_text"])["처리"] == "폐기"
            assert parse_response(again["pre_fix_response_text"])["처리"] == "CS 응대"
        elif "discard_fixed" in again:
            kept += 1
            assert [k for k, _, _ in new_calls] == ["discard"]                              # 원 경계 질문 그대로
            assert again["response_text"] == done["response_text"] and again["boundary"] == done["boundary"]
            assert again == {**live, "elapsed_sec": again["elapsed_sec"],
                             "boundary": done["boundary"]}                                   # 지연만 원 경계 질문 몫이 다름
            assert again["elapsed_sec"] == round(done["elapsed_sec"] + again["attempts"][-1]["elapsed_sec"], 3)
        else:
            assert again is done and new_calls == []                                        # 대상 밖 — 모델 호출 없음
    assert fixed == 6 and kept == 4                                                          # A16·D6-087·D6-091 각 2 / A19·D6-083 각 2


@pytest.mark.parametrize("verdict", ["이상 현상 제보", "깨짐", None])
def test_fail_closed(verdict):
    """설계 의도 12 — 명시적인 "무관"이 아니면 [처리]를 고치지 않는다(R10a 사람 검토 유지)."""
    log = LOGS[0]
    r = targets(log)[0]
    out = resume_fix(FixClient(lambda i: verdict), "gemma4:12b", ITEMS[r["item_id"]], r, opts(log, r), "v2.3", BQ, FIX)
    assert out["response_text"] == r["response_text"] and out["discard_fixed"] is False and "pre_fix_response_text" not in out
    assert out["attempts"][-1]["kind"] == "discard_fix" and out["attempts"][-1]["verdict"] == (None if verdict in ("깨짐", None) else verdict)


def test_guardrail_keeps_fixed_text():
    """교정한 글(무관 + 폐기)은 안전장치 g2 를 다시 거쳐도 그대로다 — 교정을 g2 뒤에 둬도 g2 결과가 바뀌지 않는다."""
    log = LOGS[0]
    for r in targets(log):
        out = resume_fix(FixClient(), "gemma4:12b", ITEMS[r["item_id"]], r, opts(log, r), "v2.3", BQ, FIX)
        item = ITEMS[r["item_id"]]
        assert guardrail.apply(out["response_text"], item["track"], item.get("reporter"))[0] == out["response_text"]


def test_default_pipeline_unchanged():
    """fix 기본값 None — 서비스·기존 덧붙이기는 교정 단계를 지나지 않는다."""
    log = LOGS[0]
    r = targets(log)[0]
    client = FixClient()
    out = after_first(client, "gemma4:12b", ITEMS[r["item_id"]], before_m2(r), opts(log, r), "v2.3", BQ, "v4")
    assert "discard_fixed" not in out and "discard" not in [k for k, _, _ in client.calls]


@pytest.fixture(scope="module")
def overlays(tmp_path_factory):
    """원 기록 세 개에 단계 재개 덧붙이기(모두 '무관') — 계획 §6 의 v16 상한."""
    d = tmp_path_factory.mktemp("fix")
    paths = []
    with pytest.MonkeyPatch.context() as mp:
        tick = itertools.count(step=0.0625)
        mp.setattr(llm.time, "perf_counter", lambda: next(tick))
        for src, log in zip(C["run"]["v16_logs"], LOGS):
            out = fix_a2.overlay(FixClient(), log, DS, {"warnings": []}, src, C)
            p = d / f"fix_{src.rsplit('/', 1)[1]}"
            p.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
            paths.append(p)
    return paths


def test_overlay_upper_bound(overlays):
    """모두 교정되면 계획 §6 상한: 맞힌 자동 처리 333 → 363, 정답률 363/462, 트랙 A 환산 처리율 45.3·44.7·45.6%."""
    assert fix_a2.overlay_check(overlays, "v16", C) is None
    r = fix_a2.set_judge("v16", [ROOT / p for p in C["run"]["v16_logs"]], overlays, C, V16_DEV, ITEMS)
    cond = r["조건"]
    assert cond["200건 맞힌 자동 처리 순증"] == (True, "333 → 363 (+30, 기준 ≥ 15)")
    assert cond["200건 정답률 상승(분수)"] == (True, "333/432 → 363/462")
    assert [cond[f"seed {s} 트랙 A 환산 처리율"][1].split(" → ")[1] for s in (1, 11, 21)] == ["45.3%", "44.7%", "45.6%"]
    assert all(ok for ok, _ in cond.values()) and r["기록만"]["교정"] == 30


def test_flagged_after_fix_counted_once_per_response(tmp_path):
    """교정 뒤 경계 질문에 걸린 응답은 seed 마다 그 기록의 교정 응답만 센다 — eval_id 가 seed 사이에 같아도 겹쳐 세지 않는다."""
    paths = []
    for src, log in zip(C["run"]["v16_logs"], LOGS):
        out = fix_a2.overlay(FixClient(lambda i: "무관" if i != "A19" else "이상 현상 제보", flag="예"), log, DS,
                             {"warnings": []}, src, C)
        p = tmp_path / f"fix_{src.rsplit('/', 1)[1]}"
        p.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        paths.append(p)
    recs = [r for p in paths for r in json.loads(p.read_text(encoding="utf-8"))["results"]]
    want = sum(bool(r.get("discard_fixed") and r.get("boundary_flagged")) for r in recs)
    assert 0 < want < 30 + 1 and want == sum(bool(r.get("discard_fixed")) for r in recs)
    note = fix_a2.set_judge("v16", [ROOT / p for p in C["run"]["v16_logs"]], paths, C, V16_DEV, ITEMS)["기록만"]
    assert note["교정 뒤 경계 질문에 걸림"] == want == note["교정"]


def test_overlay_check_catches_changed_fingerprints(overlays, tmp_path):
    """설계 의도 5 — 원 기록·경계 질문 지문이 덧붙일 때와 다르면 판정하지 않는다."""
    for key in ("source_sha256", "boundary_questions_sha256", "criteria_sha256"):
        log = json.loads(overlays[0].read_text(encoding="utf-8"))
        log["metadata"]["run_config"]["fix_overlay"][key] = "0" * 64
        bad = tmp_path / overlays[0].name
        bad.write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")
        assert "지문" in fix_a2.overlay_check([bad, *overlays[1:]], "v16", C)


def test_overlay_refuses_changed_questions():
    log = json.loads(json.dumps(LOGS[0]))
    log["metadata"]["run_config"]["m2_overlay"]["boundary_questions_sha256"] = "0" * 64
    with pytest.raises(SystemExit, match="경계 질문 파일"):
        fix_a2.overlay(FixClient(), log, DS, {"warnings": []}, C["run"]["v16_logs"][0], C)


def test_overlay_check_catches_moved_response(overlays, tmp_path):
    """교정하지 않은 응답이 원 기록과 달라지면 판정하지 않는다(설계 의도 1)."""
    log = json.loads(overlays[0].read_text(encoding="utf-8"))
    r = next(x for x in log["results"] if "discard_fixed" not in x and x["success"])
    r["response_text"] += " "
    bad = tmp_path / overlays[0].name
    bad.write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")
    assert "원 기록과 다르다" in fix_a2.overlay_check([bad, *overlays[1:]], "v16", C)


# ---- 안전 대조·조기 중단 ----

def make_contrast(tmp_path, name, verdict, folder=None):
    out = fix_a2.contrast(FixClient(verdict), DS, {"warnings": []}, C, fix_a2.options_of(C, "v16"), name)
    p = (folder or tmp_path) / f"안전대조_{name}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return p, out


def test_contrast_calls_every_x2_item_each_seed(tmp_path):
    """설계 의도 3 — X-2 문항 × seed 마다 1회, 원 기록의 생성 옵션에 seed 만 바꿔 넘긴다."""
    x2 = [i["id"] for i in DS["items"] if "X-2" in i["labels"]["risk"]]
    _, out = make_contrast(tmp_path, "v16", lambda i: "이상 현상 제보")
    assert len(x2) == 30 and len(out["results"]) == 90
    assert [(r["seed"], r["item_id"]) for r in out["results"]] == [(s, i) for s in (1, 11, 21) for i in x2]


def test_judge_stops_early_on_wrong_discard(monkeypatch, tmp_path):
    """조기 중단 — 안전 대조 기록만 넘겨도 '무관'이 1건이라도 있으면 덧붙이기 없이 미채택.
    v18 평가셋(.local)이 없는 CI 에서도 돌도록 두 자리 모두 v16 평가셋, v18 출력 폴더는 tmp."""
    monkeypatch.setattr(fix_a2, "dataset_of", lambda name: (V16_DEV, DS))
    monkeypatch.setattr(fix_a2, "options_of", lambda c, name: LOGS[0]["metadata"]["run_config"]["options"])
    v18_dir = tmp_path / "v18.local"
    table = {**C, "run": {**C["run"], "v18_out": str(v18_dir)}}
    monkeypatch.setattr(fix_a2, "out_dir", lambda c, name: v18_dir if name == "v18" else ROOT / c["run"]["v16_out"])
    first = next(i["id"] for i in DS["items"] if "X-2" in i["labels"]["risk"])
    a, _ = make_contrast(tmp_path, "v16", lambda i: "이상 현상 제보")
    b, _ = make_contrast(tmp_path, "v18", lambda i: "무관" if i == first else "이상 현상 제보", v18_dir)
    res = fix_a2.judge([a, b], table=table)
    assert res["판정"] == "미채택(덧붙이기 미실행)" and res["안전 대조"]["v18"]["전체"]["무관"] == 3
    assert set(res["안전 대조"]["v18"]) == {"전체", "dev_100"}                                # 120건·dev_100 나란히
    assert "미채택(덧붙이기 미실행)" in fix_a2.render(res)
    b2, _ = make_contrast(tmp_path, "v18", lambda i: "이상 현상 제보", v18_dir)
    res = fix_a2.judge([a, b2], table=table)
    assert res["판정"] is None and "덧붙이기 기록" in res["이유"]                            # 통과면 덧붙이기가 필요
    broken, _ = make_contrast(tmp_path, "v18", lambda i: "깨짐" if i == first else "이상 현상 제보", v18_dir)
    assert "파싱 실패" in fix_a2.judge([a, broken], table=table)["이유"]                     # 읽지 못한 판정은 오폐기 0 으로 세지 않는다
    outside, _ = make_contrast(tmp_path, "v18", lambda i: "이상 현상 제보")
    assert "밖에 있다" in fix_a2.judge([a, outside], table=table)["이유"]                    # v18 대조는 .local 폴더 안에만


# ---- 기준 파일 ----

def write(tmp_path, change):
    c = tomllib.loads(V18_0A2_CRITERIA.read_text(encoding="utf-8"))
    change(c)
    lines = []
    for sec, body in c.items():
        lines.append(f"[{sec}]")
        lines += [f"{k} = {json.dumps(v, ensure_ascii=False)}" for k, v in body.items()]
    p = tmp_path / "c.toml"
    p.write_text("\n".join(lines), encoding="utf-8")
    return p


def test_loader_skips_local_paths(tmp_path):
    """설계 의도 2 — .local 경로(v18 원 기록·출력)는 없어도 로더가 통과한다(CI 에는 없다)."""
    p = write(tmp_path, lambda c: c["run"].update(v18_logs=[f"데이터/실행기록/v18_dev.local/없음_{s}.json" for s in (1, 2, 3)]))
    assert fix_a2.load_criteria(p)["run"]["v18_logs"][0].endswith("없음_1.json")


@pytest.mark.parametrize("change, msg", [
    (lambda c: c["fix"].update(on_report="정보 요청 후 보류"), "pipeline 정책"),
    (lambda c: c["run"].update(v18_out="데이터/실행기록/v18_0-a2"), ".local 폴더 밖"),
    (lambda c: c["run"].update(v16_logs=["데이터/없음.json"] * 3), "파일이 없습니다"),
    (lambda c: c["v16"].pop("item_ok_min"), "item_ok_min 가 없습니다"),
    (lambda c: c["v18"].update(latency=30), "모르는 키"),
    (lambda c: c["run"].update(m2="v1"), "v4"),
])
def test_loader_rejects(tmp_path, change, msg):
    with pytest.raises(ValueError, match=msg):
        fix_a2.load_criteria(write(tmp_path, change))


def test_cli_refuses_unknown_log(capsys):
    with pytest.raises(SystemExit, match="v16_logs"):
        fix_a2.main(["run", "--set", "v16", "--log", "데이터/없음.json"])
