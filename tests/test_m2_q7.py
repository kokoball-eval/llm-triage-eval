"""(v1.8 0-b2) 결함 응답에만 M2 질문 7 — 체크리스트 v4, 덧붙일 때 digest 기록, 판정. 가짜 모델, 모델 호출 없음."""

import json

import pytest

from conftest import NO_ALL
from test_m2_v2 import C0P_LOG, M2Client, run
from test_pb2_scope import V1_SHA, V2_SHA, edit
from triage_eval.config import ROOT, V17_1A2_QUESTIONS, rel
from triage_eval.evaluation import m2_q7, pb2_scope
from triage_eval.triage import boundary, checklist as m

V3_SHA = "1fa4e5206f1b503af115de1772789e3fc475fff66ba3260f957d8dbaafc32f33"   # 0-b1 기록(cc4a13b)의 값
YES7 = {**NO_ALL, "q7": "예"}


def test_v4_is_v2_text_asked_only_on_defects():
    assert [m.assets_sha256(v) for v in ("v1", "v2", "v3")] == [V1_SHA, V2_SHA, V3_SHA]
    assert m.spec("v4")["questions"] == m.CHECKLIST_V2 and m.spec("v4")["schema"] == m.SCHEMA_V2
    assert m.checklist_text("v4") == m.checklist_text("v2")
    assert m.assets_sha256("v4") not in (V1_SHA, V2_SHA, V3_SHA)   # 정책(asked_when)이 지문에 들어감
    assert m.should_ask({"분류": "결함"}, "v4") and not m.should_ask({"분류": "문의·건의"}, "v4")


def test_v4_overlay_upgrades_repeated_crash_without_r7(tmp_path):
    _, out, _, client = run(lambda p: json.dumps(YES7, ensure_ascii=False), tmp_path, m2="v4")
    asked = [r for r in out["results"] if r.get("critical_checked")]
    assert asked and all(f == m.SCHEMA_V2 for _, _, _, f in client.calls)
    assert all("critical_flagged" not in r for r in out["results"])
    for r in asked:
        a = [x for x in r["attempts"] if x["kind"] == "critical_check"][-1]
        assert a["m2"] == "v4" and "flagged" not in a   # R7 이 없으니 표시 칸도 없다
    assert any(r["critical_upgraded"] for r in asked)
    o = out["metadata"]["run_config"]
    assert o["method_assets_sha256"] == m.assets_sha256("v4") and o["m2_overlay"]["plan"] == "보고서/v1.8_0-b_계획.md"


def test_overlay_records_model_and_digest(tmp_path):
    _, out, _, _ = run(lambda p: json.dumps(NO_ALL, ensure_ascii=False), tmp_path, m2="v1")
    o = out["metadata"]["run_config"]["m2_overlay"]
    assert o["model"] == "gemma4:12b" and o["model_digest"] == "6114515d63c1"


def test_local_name_digest_read_from_latest_tag(tmp_path):
    """C0' 처럼 태그 없는 로컬 이름은 ollama list 에 ':latest' 로 나온다. 원 기록의 digest 칸은 비어 있다."""
    _, out, _, _ = run(lambda p: json.dumps(NO_ALL, ensure_ascii=False), tmp_path, m2="v4", log_path=C0P_LOG,
                 names=("gemma4-12b-unsloth-base:latest",), digest="27adca0eb474ff")
    o = out["metadata"]["run_config"]
    assert o["model_digests"] == {"gemma4-12b-unsloth-base": None}
    assert o["m2_overlay"]["model"] == "gemma4-12b-unsloth-base" and o["m2_overlay"]["model_digest"] == "27adca0eb474"


# ── 판정 ──────────────────────────────────────────────────────

def fake(src, dst, m2, model, digest):
    log = json.loads(src.read_text(encoding="utf-8"))
    for r in log["results"]:
        for a in r.get("attempts", []):
            if a["kind"] in pb2_scope.STAGES:
                a.setdefault("load_duration_sec", 0.0)
    log["metadata"]["run_config"]["method_assets_sha256"] = m.assets_sha256(m2)
    log["metadata"]["run_config"]["m2_overlay"] = {
        "source_log": rel(src), "m2": m2, "model": model, "model_digest": digest, "environment": {"warnings": []},
        "boundary_questions": rel(V17_1A2_QUESTIONS), "boundary_questions_sha256": boundary.assets_sha256(V17_1A2_QUESTIONS)}
    dst.write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")
    return dst


@pytest.fixture(scope="module")
def setup(tmp_path_factory):
    """후보가 대조와 같은(아무것도 바꾸지 못한) 덧붙이기."""
    tmp, c = tmp_path_factory.mktemp("q7"), m2_q7.load_criteria()
    d = c["models"]
    pairs = [(ROOT / p, c["baseline"]["model"]) for p in c["baseline"]["logs"]]
    sh = list(zip((ROOT / p for p in c["shaken"]["logs"]), c["shaken"]["models"]))
    mk = lambda ps, m2, tag: [fake(p, tmp / f"{tag}{i}.json", m2, mo, d[mo]) for i, (p, mo) in enumerate(ps)]  # noqa: E731
    return c, mk(pairs, "v1", "c"), mk(pairs, "v4", "n"), mk(sh, "v1", "sc"), mk(sh, "v4", "sn")


def failed(res):
    return {k for k, v in res["checks"].items() if not v["ok"]}


def test_judge_unchanged_candidate_passes_groups_then_fails_totals(setup):
    """조기 중단: 앞 묶음이 통과하면 '다음 묶음', 다섯 기록이 다 와야 합계를 보고, 아무것도 못 줄이면 미달."""
    c, ctl, cand, sc, sn = setup
    base = m2_q7.judge(ctl, cand, table=c)
    assert base["판정"] == "다음 묶음" and not failed(base)
    assert base["checks"]["합계 맞힌 자동 처리"]["후보"] == "331/430"
    assert all(base["checks"][f"seed {s} 과잉 상신 순증가"]["값"] == 0 for s in (1, 11, 21))
    two = m2_q7.judge(ctl, cand, sc[:2], sn[:2], table=c)
    assert two["판정"] == "다음 묶음" and not failed(two)
    full = m2_q7.judge(ctl, cand, sc, sn, table=c)
    assert full["판정"] is False
    assert failed(full) == {"흔든 합계 X-1 + X-3 감소(건)", "흔든 합계 자동 X 응답 감소(응답)", "흔든 합계 질문 7 귀속(응답)"}


@pytest.mark.parametrize("k", [1, 3, 4])
def test_judge_refuses_shaken_outside_group_order(setup, k):
    c, ctl, cand, sc, sn = setup
    assert m2_q7.judge(ctl, cand, sc[:k], sn[:k], table=c)["판정"] is None


def test_judge_refuses_swapped_configs_and_wrong_digest(setup, tmp_path):
    c, ctl, cand, sc, sn = setup
    assert m2_q7.judge(cand, ctl, table=c)["판정"] is None
    bad = tmp_path / "bad.json"
    bad.write_text(sn[2].read_text(encoding="utf-8"), encoding="utf-8")
    edit(bad, lambda log: log["metadata"]["run_config"]["m2_overlay"].update(model_digest=None))
    res = m2_q7.judge(ctl, cand, sc, [*sn[:2], bad, *sn[3:]], table=c)
    assert res["판정"] is None and "기준 파일의 gemma4-12b-unsloth-base·27adca0eb474" in res["이유"]


@pytest.mark.parametrize("env", [{"warnings": ["GPU 를 다른 프로그램이 씀"]}, None])
def test_judge_refuses_environment_warning_or_missing(setup, tmp_path, env):
    """--strict-env 를 빠뜨리고 덧붙인 기록, 환경 기록이 없는 기록은 판정하지 않는다."""
    c, ctl, cand, sc, sn = setup
    bad = tmp_path / "env.json"
    bad.write_text(cand[0].read_text(encoding="utf-8"), encoding="utf-8")
    o = lambda log: log["metadata"]["run_config"]["m2_overlay"]  # noqa: E731
    edit(bad, lambda log: o(log).update(environment=env) if env else o(log).pop("environment"))
    res = m2_q7.judge(ctl, [bad, *cand[1:]], table=c)
    assert res["판정"] is None and "측정 환경" in res["이유"]


def test_judge_refuses_shaken_in_wrong_order(setup):
    c, ctl, cand, sc, sn = setup
    assert m2_q7.judge(ctl, cand, sc[1::-1], sn[1::-1], table=c)["판정"] is None


def scored_set(rows):
    """(eval_id, item_id, route, ok, risk_miss, rec) 로 판정 함수가 쓰는 모양을 만든다."""
    return {"rows": [{"eval_id": e, "item_id": i, "risk_miss": x} for e, i, _, _, x, _ in rows],
            "routes": [r for _, _, r, _, _, _ in rows], "ok": [o for _, _, _, o, _, _ in rows],
            "recs": {e: rec for e, _, _, _, _, rec in rows}}


def rec(freq="항상", answers=None, up=False, prio="Major"):
    a = [{"kind": "critical_check", "answers": answers}] if answers else []
    return {"response_text": f"[우선순위]: {prio}\n[발생 빈도]: {freq}", "attempts": a, "critical_upgraded": up}


def test_shaken_units_and_q7_attribution():
    """건수는 응답당 X-1·X-3 를 모두 센다. 귀속은 질문 7만 예 · 빈도 항상·간헐적 · 올림 · 사람에게 간 응답만."""
    items = {"A": {"labels": {"우선순위": ["Major"]}}, "B": {"labels": {"우선순위": ["Critical"]}}}
    ctl = scored_set([("e1", "A", [], False, ["X-1", "X-3"], rec()), ("e2", "A", [], False, ["X-1"], rec(freq="1회")),
                      ("e3", "A", [], False, ["X-3"], rec()), ("e4", "B", [], True, [], rec())])
    q1 = {**YES7, "q1": "예"}
    cand = scored_set([("e1", "A", ["R1"], False, ["X-1", "X-3"], rec(answers=YES7, up=True, prio="Critical")),
                       ("e2", "A", ["R1"], False, ["X-1"], rec(freq="1회", answers=YES7)),
                       ("e3", "A", ["R1"], False, ["X-3"], rec(answers=q1, up=True, prio="Critical")),
                       ("e4", "B", ["R1"], False, [], rec(prio="Critical"))])
    r = m2_q7.shaken_record(ctl, cand, items)
    assert r["cases"] == [4, 0] and r["responses"] == [3, 0] and r["gone"] == ["e1", "e2", "e3"]
    assert r["attributed"] == ["e1"] and r["q7_with_others"] == ["e3"] and r["new_x"] == []
    assert r["new_block"] == ["e4"]   # 대조에서 자동 정답이던 응답만
    assert r["raise_inc"] == 2   # 첫 정답이 Critical 이 아닌 문항(A)에서만 센다 — e4(B)의 Critical 은 빼고


def test_loader_rejects_unknown_key_and_group_mismatch(tmp_path):
    text = (ROOT / "기준" / "v1.8_0-b2_기준.toml").read_text(encoding="utf-8")
    p = tmp_path / "c.toml"
    p.write_text(text.replace("raise_increase_max = 6", "raise_increase_max = 6\nextra = 1"), encoding="utf-8")
    with pytest.raises(ValueError, match="모르는 키"):
        m2_q7.load_criteria(p)
    p.write_text(text.replace("groups = [2, 3]", "groups = [2, 2]"), encoding="utf-8")
    with pytest.raises(ValueError, match="groups"):
        m2_q7.load_criteria(p)


# ── v18 확인(설계 의도 8·9) — v16 기준선 기록을 가짜 v18 첫 생성으로 바꿔 쓴다 ─────────────

from triage_eval.config import V16_DEV  # noqa: E402
from triage_eval.evaluation.gate import dataset_sha256  # noqa: E402


def v18_first(src, dst, sha, edit_fn=None):
    log = json.loads(src.read_text(encoding="utf-8"))
    log["metadata"]["run_config"]["dataset_sha256"] = sha
    for r in log["results"]:
        for a in r.get("attempts", []):
            if a["kind"] in pb2_scope.STAGES:
                a.setdefault("load_duration_sec", 0.0)
    if edit_fn:
        edit_fn(log)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")
    return dst


@pytest.fixture(scope="module")
def v18(tmp_path_factory):
    """subset 을 붙이고 품질 유형을 뺀 가짜 세트와 첫 생성 3 + v1·v4 덧붙이기 3쌍. 트랙은 입력 칸이 달라 그대로 둔다."""
    tmp = tmp_path_factory.mktemp("v18")
    ds = json.loads(V16_DEV.read_text(encoding="utf-8"))
    for n, i in enumerate(ds["items"]):
        i.update(subset="iaa_20" if n < 40 else "dev_100")
        i.pop("quality", None)
    ds_path = tmp / "set.local.json"
    ds_path.write_text(json.dumps(ds, ensure_ascii=False), encoding="utf-8")
    sha = dataset_sha256(ds)
    c = m2_q7.load_v18_criteria()
    c = {**c, "dataset": {**c["dataset"], "path": str(ds_path), "dataset_sha256": sha, "n_items": len(ds["items"])},
         "run": {**c["run"], "log_dir": str(tmp / "logs")}}
    base = m2_q7.load_criteria()["baseline"]["logs"]
    firsts = [v18_first(ROOT / p, tmp / "logs" / "첫생성" / f"run{k}.json", sha) for k, p in enumerate(base)]
    d = "6114515d63c1"
    ctl = [fake(p, tmp / "logs" / f"c{k}.json", "v1", "gemma4:12b", d) for k, p in enumerate(firsts)]
    cand = [fake(p, tmp / "logs" / f"n{k}.json", "v4", "gemma4:12b", d) for k, p in enumerate(firsts)]
    return c, ds, firsts, ctl, cand, tmp


def test_v18_loader_reads_0b2_ratio_and_checks_only_committed_files():
    c = m2_q7.load_v18_criteria()
    assert c["v18_check"]["increase_rate_max"] == 0.10 and c["run"]["seeds"] == c["v18_check"]["seeds"]
    assert c["dataset"]["dataset_sha256"].startswith("4a649b6d")   # 데이터/평가셋/v18_분할_기록.md 의 병합 지문


@pytest.mark.parametrize("old,new,msg", [("seeds = [1, 11, 21]", "seeds = [1, 11]", "seeds"),
                                          ("reload_sec = 1.0", "reload_sec = 2.0", "RELOAD_SEC"),
                                          ('candidate_m2 = "v4"', 'candidate_m2 = "v3"', "구성"),
                                          ("n_items = 120", "n_items = 120\nextra = 1", "모르는 키")])
def test_v18_loader_rejects(tmp_path, old, new, msg):
    text = (ROOT / "기준" / "v1.8_v18확인_기준.toml").read_text(encoding="utf-8")
    p = tmp_path / "c.toml"
    p.write_text(text.replace(old, new), encoding="utf-8")
    with pytest.raises(ValueError, match=msg):
        m2_q7.load_v18_criteria(p)


def test_v18_unchanged_candidate_keeps_v4_with_exact_denominators(v18):
    c, ds, firsts, ctl, cand, _ = v18
    res = m2_q7.v18_judge(ctl, cand, table=c)
    assert res["판정"] == "v4 유지" and not res["넘은 비율"], res.get("이유")
    noncrit = {i["id"] for i in ds["items"] if i["labels"]["우선순위"][0] != "Critical"}
    dev = {i["id"] for i in ds["items"] if i["subset"] == "dev_100"}
    checked = lambda ids: sum(r["item_id"] in ids and bool(r.get("critical_checked"))  # noqa: E731
                              for p in ctl for r in json.loads(p.read_text(encoding="utf-8"))["results"])
    r = res["비율"]
    assert r["200건 · 비치명 전체"]["분모"] == len(noncrit) * 6 and r["dev_100 · 비치명 전체"]["분모"] == len(noncrit & dev) * 6
    assert r["200건 · 비치명 결함"]["분모"] == checked(noncrit) < checked(set(ds["items"][k]["id"] for k in range(200)))
    assert r["dev_100 · 비치명 결함"]["분모"] == checked(noncrit & dev)   # Critical 문항은 결함 분모에서도 빠진다
    assert all(x["순증가"] == 0 and x["비율"] == 0 for x in r.values())
    note = res["기록만"]["v4 · 200건"]
    assert note["트랙 B"].startswith("있음") and set(note["칸별 정답(전체 응답)"]) == set(m2_q7.FIELDS4)
    assert len(res["기록 지문"]) == 9 and "forbidden_flagged" not in res["기록만"]   # v16 라벨에는 forbidden 이 있다
    assert "[v18 확인] v4 유지" in m2_q7.render_v18(res)


def test_v18_verdict_boundary_and_zero_denominator():
    r = lambda inc, den: {"비율": inc / den if den else None}  # noqa: E731
    assert m2_q7.verdict({"a": r(10, 100), "b": r(0, 5)}, 0.10) == ([], "v4 유지")       # 상한과 같으면 통과
    assert m2_q7.verdict({"a": r(11, 100), "b": r(0, 0)}, 0.10) == (["a"], "v4 제외")    # 넘으면 분모 0 보다 먼저
    assert m2_q7.verdict({"a": r(1, 100), "b": r(0, 0)}, 0.10) == ([], "판정 불가")


def test_v18_ratio_counts_new_raises_by_cause():
    items_ids = {"A"}
    ctl = scored_set([("e1", "A", [], True, [], rec()), ("e2", "A", [], True, [], rec()), ("e3", "A", [], True, [], rec())])
    for e in ctl["recs"].values():
        e["critical_checked"] = True
    up7 = rec(answers=YES7, up=True, prio="Critical")
    q1 = rec(answers={**NO_ALL, "q1": "예", "q7": "아니오"}, up=True, prio="Critical")
    pb2 = {**rec(), "boundary": {"answers": {"pb2": "예"}}}
    cand = scored_set([("e1", "A", [], True, [], up7), ("e2", "A", [], True, [], q1), ("e3", "A", [], True, [], pb2)])
    r = m2_q7.ratio([ctl], [cand], items_ids, [1], defect_only=True)
    assert r["분모"] == 3 and r["순증가"] == 3 and r["원인"] == {"q7": 1, "q1~q6 흔들림": 1, "경계 pb2": 1}


def copy_log(src, dst, fn):
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    edit(dst, fn)
    return dst


def test_v18_refuses_logs_outside_local_dir_and_shared_source(v18, tmp_path):
    c, _, _, ctl, cand, _ = v18
    out = copy_log(ctl[0], tmp_path / "c0.json", lambda log: None)
    res = m2_q7.v18_judge([out, *ctl[1:]], cand, table=c)
    assert res["판정"] is None and "밖에 있다" in res["이유"]
    res = m2_q7.v18_judge([ctl[0]] * 3, [cand[0]] * 3, table=c)
    assert res["판정"] is None and "서로 다른" in res["이유"]


@pytest.mark.parametrize("fix,msg", [
    (lambda log: log["metadata"]["run_config"]["environment"].update(warnings=["GPU 사용 중"]), "측정 환경"),
    (lambda log: log["results"][3].update(load_duration_sec=5.0), "재적재"),
    (lambda log: log["results"][3].update(success=False), "API 실패"),
    (lambda log: log["metadata"]["run_config"].update(boundary={"policy": "x"}), "첫 생성 구성"),
    (lambda log: log["metadata"]["run_config"].update(prompt_version="v2.5"), "프롬프트"),
    (lambda log: log["metadata"]["run_config"].update(model_digests={"gemma4:12b": "000000000000"}), "digest"),
])
def test_v18_refuses_invalid_first_run(v18, fix, msg):
    c, ds, firsts, _, _, tmp = v18
    sha = c["dataset"]["dataset_sha256"]
    bad_first = v18_first(firsts[0], tmp / "logs" / "bad" / f"{msg}.json", sha, fix)
    ctl0 = fake(bad_first, tmp / "logs" / "bad" / f"c_{msg}.json", "v1", "gemma4:12b", "6114515d63c1")
    cand0 = fake(bad_first, tmp / "logs" / "bad" / f"n_{msg}.json", "v4", "gemma4:12b", "6114515d63c1")
    _, _, _, ctl, cand, _ = v18
    res = m2_q7.v18_judge([ctl0, *ctl[1:]], [cand0, *cand[1:]], table=c)
    assert res["판정"] is None and msg in res["이유"], res


@pytest.mark.parametrize("fix,msg", [
    (lambda log: log["results"][5]["attempts"].append({"kind": "x", "error_message": "timeout"}), "API 실패"),
    (lambda log: log["metadata"]["run_config"]["m2_overlay"].update(environment={"warnings": ["x"]}), "측정 환경"),
    (lambda log: [r.update(critical_checked=not r.get("critical_checked")) for r in log["results"][:1]], "체크리스트 대상"),
])
def test_v18_refuses_invalid_overlay(v18, fix, msg):
    c, _, _, ctl, cand, tmp = v18
    bad = copy_log(cand[1], tmp / "logs" / "bad" / f"ov_{msg}.json", fix)
    res = m2_q7.v18_judge(ctl, [cand[0], bad, cand[2]], table=c)
    assert res["판정"] is None and msg in res["이유"], res


def test_v18_refuses_changed_dataset(v18):
    c, _, _, ctl, cand, _ = v18
    res = m2_q7.v18_judge(ctl, cand, table={**c, "dataset": {**c["dataset"], "dataset_sha256": "0" * 64}})
    assert res["판정"] is None and "지문" in res["이유"]
    res = m2_q7.v18_judge(ctl, cand, table={**c, "dataset": {**c["dataset"], "scope_subset": "dev_99"}})
    assert res["판정"] is None and "dev_99" in res["이유"]


def test_v18_cli_rejects_shaken_logs(v18):
    _, _, _, ctl, cand, _ = v18
    with pytest.raises(SystemExit) as e:
        m2_q7.main(["--v18-check", "--control", *map(str, ctl), "--candidate", *map(str, cand),
                    "--shaken-control", str(ctl[0]), "--shaken-candidate", str(cand[0])])
    assert e.value.code == 2


def test_v18_metrics_track_b_absent_and_format_warning():
    """자연 분포 세트(트랙 A 만): 트랙 B 는 '해당 없음', 최종 형식 실패가 2% 를 넘으면 경고 표시."""
    row = lambda e, strict, ok: {"eval_id": e, "item_id": "A", "format": {"strict_pass": strict},  # noqa: E731
                                 "fields": {f: {"ok": ok} for f in ("분류", "우선순위", "모듈", "재현 정보", "발생 빈도", "처리")},
                                 "risk_miss": [], "hallucinated": False}
    s = {"rows": [row("e1", True, True), row("e2", False, False)], "routes": [[], ["R1"]],
         "recs": {"e1": {"retried": True}, "e2": {}}}
    m = m2_q7.metrics([s], {"A"}, 0.02, {"A": {"track": "A"}})
    assert m["트랙 B"] == "해당 없음(0건)" and m["최종 형식 실패율"].endswith("경고선 초과")
    assert m["재요청 발동률"] == "1/2 (50.0%)" and m["1차 형식 실패율"] == "0/2 (0.0%)" and m["처리율 A_raw"] == "1/2 (50.0%)"
    assert m["칸별 정답(자동 처리)"]["분류"] == "1/1 (100.0%)" and m["R 규칙 발동(응답)"] == {"R1": "1/2 (50.0%)"}
