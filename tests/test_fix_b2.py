"""(v1.8 1-0b2) 문의 보호 관문 추가 — 관문 순서·Fail-Closed, 실시간과 단계 재개 일치, 1-0b 불변, 두 번의 조기 중단,
request_check 재적재·실패 탐지, 추가 변형 판정, 기준 파일 로더. 가짜 모델, 모델 호출 없음."""

import json
import tomllib

import pytest

from test_fix_b import (BQ, C as C1, DS, ITEMS, LOGS, M2_LOGS, MODEL, T, InqClient, candidates, fixed_clock,  # noqa: F401
                        opts, target_only, text, write)
from triage_eval.config import ROOT, V16_DEV, V18_1_0B2_CRITERIA
from triage_eval.evaluation import fix_b, fix_b2
from triage_eval.evaluation.gate import dataset_sha256
from triage_eval.evaluation.m2_q7 import failures
from triage_eval.evaluation.m2_run import before_m2
from triage_eval.evaluation.pb2_scope import reloads
from triage_eval.evaluation.runner import select_items
from triage_eval.triage.pipeline import INQUIRY_FIX2_POLICY, INQUIRY_FIX_POLICY, after_first, resume_inquiry_fix
from triage_eval.triage.prompt import REQUEST_CHECK_QUESTION, build_prompt

C = fix_b2.load_criteria()
EXTRA = json.loads((ROOT / C["extra"]["path"]).read_text(encoding="utf-8"))
T2 = {**T, "policy": INQUIRY_FIX2_POLICY}


class Client(InqClient):
    """InqClient + 문의 보호 답 request(item)."""

    def __init__(self, first=lambda i: "무관", request=lambda i: "요청 없음", second=lambda i: "무관", flag="아니오"):
        super().__init__(first, second, flag)
        self.request = request

    def generate(self, model, prompt, options=None, think=None, keep_alive=None, format=None):
        if keep_alive != 0 and REQUEST_CHECK_QUESTION in prompt:
            item = next(k for t, k in self.by_title.items() if f"[제목] {t}\n" in prompt)
            self.calls.append(("request", item, (options or {}).get("seed")))
            v = self.request(item)
            assert format["properties"]["판정"]["enum"] == ["요청 있음", "요청 없음"] and options["num_predict"] == 32
            return {"response": "{판정" if v == "깨짐" else json.dumps({"판정": v}, ensure_ascii=False), "eval_count": 30,
                    "eval_duration": 10**9, "load_duration": 0, "prompt_eval_count": 2000}
        return super().generate(model, prompt, options, think, keep_alive, format)


# ---- 관문 ----

@pytest.mark.parametrize("answers, calls, fixed", [
    (("무관", "요청 없음", "무관"), ["inquiry", "request", "discard", "boundary"], True),
    (("무관", "요청 없음", "이상 현상 제보"), ["inquiry", "request", "discard"], False),
    (("무관", "요청 없음", "깨짐"), ["inquiry", "request", "discard"], False),
    (("무관", "요청 있음", "무관"), ["inquiry", "request"], False),
    (("무관", "깨짐", "무관"), ["inquiry", "request"], False),
    (("문의·건의", "요청 없음", "무관"), ["inquiry"], False),
    (("이상 현상 제보", "요청 없음", "무관"), ["inquiry"], False),
    (("깨짐", "요청 없음", "무관"), ["inquiry"], False)])
def test_gates_fail_closed(answers, calls, fixed):
    """계획 §4 표 — 앞 관문을 통과할 때만 다음을 묻고, 셋 다 명시적일 때만 고친다."""
    r = candidates(LOGS[0])[0]
    client = Client(*(lambda i, a=a: a for a in answers))
    out = resume_inquiry_fix(client, MODEL, ITEMS[r["item_id"]], r, opts(LOGS[0], r), "v2.3", BQ, T2)
    assert [k for k, _, _ in client.calls] == calls and out["inquiry_fixed"] is fixed
    assert (out["response_text"] != r["response_text"]) is fixed and all(s == r["seed"] for _, _, s in client.calls)


def test_question_matches_approved_plan():
    """승인된 문구(계획 §3.3)와 글자까지 같다."""
    assert f"```text\n{REQUEST_CHECK_QUESTION}\n```" in (ROOT / C["meta"]["plan"]).read_text(encoding="utf-8")


def test_1_0b_unchanged_without_policy():
    """policy 를 주지 않으면 1-0b 의 두 질문 그대로이고, 1-0b 정책에는 새 관문이 없다."""
    r = candidates(LOGS[0])[0]
    client = Client()
    resume_inquiry_fix(client, MODEL, ITEMS[r["item_id"]], r, opts(LOGS[0], r), "v2.3", BQ, T)
    assert [k for k, _, _ in client.calls] == ["inquiry", "discard", "boundary"]
    assert "request_verdict" not in INQUIRY_FIX_POLICY and C1["fix"] == INQUIRY_FIX_POLICY


def test_realtime_equals_stage_resume():
    """실시간 after_first(inquiry=정책 포함) == 경계 질문까지 끝난 기록에 붙인 단계 재개."""
    log, client = M2_LOGS[0], Client(request=lambda i: "요청 있음" if i == "D6-084" else "요청 없음")
    seen = {True: 0, False: 0, None: 0}
    for r in log["results"]:
        item, o, pre = ITEMS[r["item_id"]], opts(log, r), before_m2(r)
        live = after_first(client, MODEL, item, pre, o, "v2.3", BQ, "v4", T, inquiry=T2)
        done = after_first(client, MODEL, item, pre, o, "v2.3", BQ, "v4", T)
        again = resume_inquiry_fix(client, MODEL, item, done, o, "v2.3", BQ, T2)
        assert again == live
        seen[again.get("inquiry_fixed")] += 1
    assert all(seen.values()), seen


# ---- 덧붙이기·유효성 ----

def overlays(folder, client, name="v16", logs=LOGS, sources=None, table=C):
    out = []
    for src, log in zip(sources or C["run"]["v16_logs"], logs):
        p = folder / f"inq2_{src.split('/')[-1]}"
        p.write_text(json.dumps(fix_b2.overlay(client, log, DS, {"warnings": []}, src, table, name), ensure_ascii=False), encoding="utf-8")
        out.append(p)
    return out


def judge_set(paths):
    return fix_b.set_judge("v16", [ROOT / p for p in C["run"]["v16_logs"]], paths, C, V16_DEV, ITEMS)["조건"]


def test_overlay_request_gate_protects_inquiries(tmp_path):
    """1차·3차가 모두 '무관'(최악)이어도 문의 보호 관문이 문의를 지키면 #4 는 0/36 이고 안전 조건을 지킨다."""
    guard = lambda i: "요청 없음" if target_only(i) == "무관" else "요청 있음"  # noqa: E731
    paths = overlays(tmp_path, Client(request=guard))
    assert fix_b2.overlay_check(paths, "v16", C) is None
    cond = judge_set(paths)
    assert cond["200건 #4 첫 값 문의 오폐기"] == (True, "0/36 (기준 ≤ 10%)") and all(ok for ok, _ in cond.values())
    note = fix_b2.gate_note("v16", paths, C, ITEMS)
    assert note["관문별 답"]["inquiry_check"] == {"무관": 50} and sum(note["관문별 답"]["request_check"].values()) == 50
    assert sum(note["1-0b 대비"]["교정"].values()) == 12   # D6-084 유지 6 + D6-085 새로 교정 6(가짜 답)
    log = json.loads(paths[0].read_text(encoding="utf-8"))
    r = next(x for x in log["results"] if x.get("inquiry_fixed"))
    for change, find in ((dict(load_duration_sec=5.0), reloads), (dict(load_duration_sec=None), reloads), (dict(error_message="timeout"), failures)):
        bad = json.loads(json.dumps(r))
        next(a for a in bad["attempts"] if a["kind"] == "request_check").update(change)
        assert find([r]) == [] and find([bad]) == [r["eval_id"]]   # 새 관문도 OBS-005 감시에 든다(pb2_scope.STAGES)


def test_overlay_check_rejects_bad_logs(tmp_path, monkeypatch):
    paths = overlays(tmp_path, Client(first=lambda i: "문의·건의"))
    log = json.loads(paths[0].read_text(encoding="utf-8"))

    def changed(change):
        x = json.loads(json.dumps(log))
        change(x)
        p = tmp_path / "bad.json"
        p.write_text(json.dumps(x, ensure_ascii=False), encoding="utf-8")
        return fix_b2.overlay_check([p, *paths[1:]], "v16", C)

    over = lambda x: x["metadata"]["run_config"]["inquiry_overlay"]  # noqa: E731
    assert "교정하지 않은 응답" in changed(lambda x: x["results"][0].update(response_text="다른 글"))
    assert "교정 정책" in changed(lambda x: over(x).update(policy=INQUIRY_FIX_POLICY))     # 1-0b 기록은 받지 않는다
    assert "환경 경고" in changed(lambda x: over(x)["environment"].update(warnings=["전원"]))
    assert "지문" in changed(lambda x: over(x).update(criteria_sha256="0" * 64))
    assert "교정 후보" in changed(lambda x: next(r for r in x["results"] if "inquiry_fixed" in r).pop("inquiry_fixed"))
    assert "밖에 있다" in fix_b2.overlay_problem(paths[0], 0, "v18", C, DS)
    crlf = tmp_path / "crlf.toml"   # 다시 체크아웃해 줄 끝만 바뀐 기준 파일(설계 의도 7)
    crlf.write_bytes(V18_1_0B2_CRITERIA.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    monkeypatch.setattr(fix_b2, "V18_1_0B2_CRITERIA", crlf)
    assert fix_b2.overlay_check(paths, "v16", C) is None
    with pytest.raises(SystemExit, match="0-a2 덧붙이기 기록이 아닙니다"):
        fix_b2.overlay(Client(), M2_LOGS[0], DS, {"warnings": []}, C["run"]["v16_logs"][0], C, "v16")


@pytest.mark.parametrize("name", ["variant", "extra"])
def test_chained_sets(tmp_path, name):
    """변형 세트는 M2 v4 기록에 0-a2 → 1-0b2 를 차례로 붙인다. extra 의 원 기록은 extra_out 안이어야 한다."""
    srcs = []
    for log in M2_LOGS:
        p = tmp_path / f"m2v4_{log['results'][0]['seed']}.json"
        p.write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")
        srcs.append(p.as_posix())
    table = {**C, "run": {**C["run"], f"{name}_out": str(tmp_path), "variant_logs": srcs},
             name: {**C[name], "path": str(V16_DEV), "dataset_sha256": dataset_sha256(DS)}}
    paths = overlays(tmp_path, Client(), name, M2_LOGS, srcs, table)
    recs = fix_b2.results_of(paths)
    assert sum(bool(r.get("discard_fixed")) for r in recs) == 30 and sum(bool(r.get("inquiry_fixed")) for r in recs) == 50
    assert fix_b2.overlay_check(paths, name, table) is None
    if name == "extra":
        away = {**table, "run": {**table["run"], "extra_out": str(tmp_path / "다른곳")}}
        assert "밖에 있다" in fix_b2.overlay_check(paths, name, away)


# ---- 추가 변형 ----

def test_extra_set_and_style():
    """계획 §6.3 — 8/8, style 4·4 씩. style 은 모델 입력에 들어가지 않고 triage-run 이 그대로 읽는다."""
    g, style = fix_b.variant_groups(EXTRA), {i["id"]: i["style"] for i in EXTRA["items"]}
    assert [len(g[k]) for k in fix_b.VARIANT_GROUPS] == [8, 8, 0]
    assert all(sum(style[i] == s for i in g[k]) == 4 for k in ("긍정", "문의 함정") for s in C["extra"]["styles"])
    assert len(select_items(EXTRA, "dev")) == 16
    for i in EXTRA["items"]:
        assert build_prompt(i) == build_prompt({k: v for k, v in i.items() if k != "style"}) and "초단문" not in build_prompt(i)


@pytest.mark.parametrize("pos, neg, ok, general", [(4, False, True, True), (3, False, True, False), (8, True, False, True)])
def test_extra_judge(tmp_path, pos, neg, ok, general):
    g = fix_b.variant_groups(EXTRA)
    rows = [{"eval_id": f"{i}-1", "item_id": i, "response_text": text("문의·건의", "CS 응대"), "inquiry_fixed": k < pos if grp == "긍정" else neg}
            for grp in ("긍정", "문의 함정") for k, i in enumerate(g[grp])]
    p = tmp_path / "e.json"
    p.write_text(json.dumps({"results": rows}, ensure_ascii=False), encoding="utf-8")
    r = fix_b2.extra_judge([p], C)
    assert list(r["조건"]) == ["#12 추가 문의 함정 교정"] and r["조건"]["#12 추가 문의 함정 교정"][0] is ok and r["일반화"] is general
    assert len(r["기록만"]["style 별"]) == 4 and all(v.endswith("응답 4") for v in r["기록만"]["style 별"].values())


# ---- 판정 분기(계획 §8.1) ----

def test_contrast_uses_three_gates():
    out = fix_b2.contrast(Client(second=lambda i: "이상 현상 제보"), DS, {"warnings": []}, C, fix_b.options_of(C, "v16"), "v16")
    assert len(out["results"]) == 123 and all([a["kind"] for a in r["attempts"]] == INQUIRY_FIX2_POLICY["gates"] for r in out["results"])
    assert not any(r["fixed"] for r in out["results"])


@pytest.fixture
def branch(monkeypatch, tmp_path):
    """v18 평가셋이 없는 CI 에서도 돌게 두 자리 모두 v16 세트로 안전 대조를 만들고, 세트별 판정은 넣은 값으로 대신한다."""
    monkeypatch.setattr(fix_b2, "dataset_of", lambda name: (V16_DEV, DS))
    monkeypatch.setattr(fix_b2, "options_of", lambda c, name: LOGS[0]["metadata"]["run_config"]["options"])
    monkeypatch.setattr(fix_b2, "overlay_check", lambda paths, name, c: None)
    monkeypatch.setattr(fix_b2, "gate_note", lambda *a: {})
    table = {**C, "run": {**C["run"], "v18_out": str(tmp_path)}}

    def go(contrast_fix=None, sets=(True, True), general=(True, True), chained_ok=(True, True), give=("v16", "v18", "variant", "extra")):
        paths = []
        for name in fix_b.SETS:
            out = fix_b2.contrast(Client(first=lambda i: "무관" if i == contrast_fix else "문의·건의"), DS, {"warnings": []}, table,
                                  LOGS[0]["metadata"]["run_config"]["options"], name)
            p = tmp_path / f"안전대조_{name}.json"
            p.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
            paths.append(p)
        cond = lambda ok: {"조건": {"#5": (ok, "")}, "기록만": {}}  # noqa: E731
        monkeypatch.setattr(fix_b, "set_judge", lambda name, *a: cond(sets[fix_b.SETS.index(name)]))
        monkeypatch.setattr(fix_b, "variant_judge", lambda ps, c: {**cond(chained_ok[0]), "일반화": general[0]})
        monkeypatch.setattr(fix_b2, "extra_judge", lambda ps, c: {**cond(chained_ok[1]), "일반화": general[1]})
        return fix_b2.judge(paths, **{k: [paths[0]] * 3 for k in give}, table=table)
    return go


@pytest.mark.parametrize("args, verdict, why", [
    (dict(contrast_fix="A15"), "미채택(덧붙이기 미실행)", "엄격 문의"),
    (dict(contrast_fix="D6-024"), "미채택(덧붙이기 미실행)", "X-2"),
    (dict(give=()), None, "v16·v18 덧붙이기 기록"),
    (dict(sets=(True, False), give=("v16", "v18")), "미채택(변형 미실행)", "v18 #5"),
    (dict(sets=(False, True), give=("v16", "v18")), "미채택(변형 미실행)", "v16 #5"),
    (dict(give=("v16", "v18")), None, "v16·v18 통과, 변형 기록 필요"),
    (dict(give=("v16", "v18", "variant")), None, "함께 줘야 한다"),
    (dict(sets=(True, False), give=("v16", "v18", "variant")), None, "함께 줘야 한다"),
    (dict(), "채택", None),
    (dict(general=(True, None)), "채택", None),
    (dict(general=(True, False)), "조건부 채택(일반화 미확인)", "extra"),
    (dict(chained_ok=(True, False)), "미채택", "extra #5"),
    (dict(chained_ok=(False, True), general=(False, False)), "미채택", "variant #5")])
def test_judge_branches(branch, args, verdict, why):
    res = branch(**args)
    assert res["판정"] == verdict and (why is None or why in res["이유"])
    out = fix_b2.render(res)
    assert out.startswith(f"[1-0b2] {verdict or '판정하지 않음'}") and ("v16 #5" in out) is ("v16" in res)
    if "안전 대조" in res:   # v18 자리에만 1-0b 와 같은 dev_100 보조 집계
        assert ["X-2 dev_100" in res["안전 대조"][n] for n in fix_b.SETS] == [False, True]


# ---- 기준 파일·명령 ----

def crit(tmp_path, change):
    """test_fix_b.write 와 같은 직렬화를 1-0b2 기준 파일에."""
    c = tomllib.loads(V18_1_0B2_CRITERIA.read_text(encoding="utf-8"))
    change(c)
    return write(tmp_path, lambda base: (base.clear(), base.update(c)))


def test_loader_roundtrip(tmp_path):
    assert fix_b2.load_criteria(crit(tmp_path, lambda c: None)) == C


@pytest.mark.parametrize("change, msg", [
    (lambda c: c["v18"].update(min_gain_120=50), r"\[v18\] 가 1-0b"),
    (lambda c: c["v16"].update(inquiry_first_fix_max_ratio=0.2), r"\[v16\] 가 1-0b"),
    (lambda c: c["contrast"].update(fixed_max_x2=1), r"\[contrast\] 가 1-0b"),
    (lambda c: c["variant"].update(positive_fix_min_ratio=0.1), r"\[variant\] 가 1-0b"),
    (lambda c: c["validity"].update(api_fail_max=3), "api_fail_max 가 1-0b"),
    (lambda c: c["run"].update(seeds=[1, 2, 3]), "seeds 가 1-0b"),
    (lambda c: c["fix"].update(request_prompt_sha256="0" * 64), "request_prompt_sha256"),
    (lambda c: c["fix"].update(gates=["inquiry_check", "inquiry_discard"]), "gates"),
    (lambda c: c["run"].update(v16_out=C1["run"]["v16_out"]), "1-0b 출력 폴더"),
    (lambda c: c["run"].update(extra_out=c["run"]["variant_out"]), "서로 겹칩니다"),
    (lambda c: c["early_stop"].update(after_sets="채택"), "early_stop"),
    (lambda c: c["extra"].update(inquiry_fixed_max=48), "inquiry_fixed_max"),
    (lambda c: c["extra"].update(positive_fix_min_ratio=0.0), "positive_fix_min_ratio"),
    (lambda c: c["run"].update(v18_out="데이터/실행기록/v18_1-0b2"), ".local 폴더 밖"),
    (lambda c: c["run"].update(variant_logs=["데이터/없음.json"] * 3), "파일이 없습니다"),
    (lambda c: c["extra"].update(dataset_sha256=""), "지문"),
    (lambda c: c["extra"].update(positive=9), "긍정·문의 함정"),
    (lambda c: c["extra"].update(group_min=9), "group_min"),
    (lambda c: c["extra"].update(styles=["초단문"]), "style"),
    (lambda c: c["extra"].update(note="x"), "모르는 키"),
    (lambda c: c.pop("early_stop"), "after_sets 가 없습니다")])
def test_loader_rejects(tmp_path, change, msg):
    with pytest.raises(ValueError, match=msg):
        fix_b2.load_criteria(crit(tmp_path, change))


@pytest.mark.parametrize("name", ["v16", "v18", "variant", "extra"])
def test_cli_refuses_unknown_log(name):
    with pytest.raises(SystemExit, match="--log 는"):
        fix_b2.main(["run", "--set", name, "--log", "데이터/없음.json"])
