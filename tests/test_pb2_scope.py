"""(v1.8 0-b1) P-B2 이미지 범위(V17-3) — 체크리스트 v3, 새 경계 질문 파일, 덧붙이기 연결, 판정. 가짜 모델, 모델 호출 없음."""

import json
import re
import shutil
import tomllib

import pytest

from conftest import NO_ALL
from test_m2_v2 import C0_LOG, M2Client
from triage_eval.config import GUIDELINE, ROOT, V16_DEV, V17_1A2_QUESTIONS, V18_0B1_QUESTIONS, rel
from triage_eval.evaluation import m2_run, pb2_scope
from triage_eval.evaluation.gate import dataset_sha256
from triage_eval.triage import boundary, checklist as m

# 0-b1-A 전 커밋(602021e)의 지문 — v1·v2 는 기준 구성·서비스·지난 측정 기록이 쓰는 판이라 1바이트도 바뀌면 안 된다
V1_SHA = "a9425d6e3373eb297c256664546820a0dec28a5a1227fed7a216b2de0f631775"
V2_SHA = "171adb0e49912c06385ba9d3f49dce1ae7cd583b381b028a0e5937e9dee17896"
OLD_PB2 = "개발사가 넣은 텍스트의 민감한 오류 (분쟁 지역 명칭 오기, 오타가 욕설이 된 경우)"
DEFECT = {"분류": "결함"}


def section(title: str) -> str:
    """기준서에서 제목 줄부터 다음 같은 급 이상 제목 전까지(굵은 글씨 표시는 뺌)."""
    text = GUIDELINE.read_text(encoding="utf-8").replace("**", "")
    start = text.index(title)
    nxt = re.search(r"^#{2,3} ", text[start + len(title):], re.M)
    return text[start:start + len(title) + (nxt.start() if nxt else len(text))]


def pb2(path):
    return next(q["text"] for q in tomllib.loads(path.read_text(encoding="utf-8"))["questions"] if q["key"] == "pb2")


# ── 경계 질문 파일 ──────────────────────────────────────────────

def test_new_pb2_is_in_section_4_2_and_not_the_old_text():
    """load_questions 는 기준서 전체(§8 변경 이력 포함)를 보므로 옛 문구도 통과한다. 새 파일의 pb2 는 §4.2 본문에서 따로 확인한다."""
    new, body = pb2(V18_0B1_QUESTIONS), section("### 4.2 경계 규칙")
    assert pb2(V17_1A2_QUESTIONS) == OLD_PB2 and new != OLD_PB2
    assert new in body and OLD_PB2 not in body
    assert "이미지" in new and "민감하지 않은 그래픽 오류" in new


def test_old_pb2_survives_only_in_change_history():
    """옛 파일(대조 기록용)은 §8 변경 이력의 옛 문구 덕에 계속 읽힌다."""
    assert OLD_PB2 in section("## 8. 변경 이력")
    boundary.load_questions(V17_1A2_QUESTIONS)


def test_only_pb2_differs_between_question_files():
    old, new = (tomllib.loads(p.read_text(encoding="utf-8")) for p in (V17_1A2_QUESTIONS, V18_0B1_QUESTIONS))
    assert old["ask"] == new["ask"]
    diff = [(a["key"], b["key"]) for a, b in zip(old["questions"], new["questions"]) if a != b]
    assert diff == [("pb2", "pb2")] and len(old["questions"]) == len(new["questions"])


# ── 체크리스트 v3 ──────────────────────────────────────────────

def test_v1_v2_assets_unchanged():
    assert m.assets_sha256("v1") == V1_SHA and m.assets_sha256("v2") == V2_SHA


@pytest.mark.parametrize("call", [m.spec, m.checklist_text, m.assets_sha256, lambda v: m.should_ask(DEFECT, v),
                                  lambda v: m.build_prompt("리포트", "응답", v)])
def test_unknown_version_refused(call):
    with pytest.raises(ValueError, match="모르는 체크리스트 판"):
        call("v9")   # v4 는 0-b2 에서 생겼다


def test_v3_changes_only_question_6():
    v1, v3 = m.checklist_text("v1"), m.checklist_text("v3")
    assert v1.splitlines()[:-2] == v3.splitlines()[:-2]           # 안내·질문 1~5 같음
    assert m.Q6_V3 in v3 and "민감한 텍스트" not in v3 and "민감한 제작물" in v3.splitlines()[-1]
    assert all(w in m.Q6_V3 for w in ("분쟁 지역 명칭", "오타가 욕설", "국기", "종교·혐오 상징", "그림"))   # 기준서 v1.7 P-B2 예시
    assert "필터를 우회한" not in m.Q6_V3                                                 # 기준서상 P-B2 아님
    assert m.SCHEMA_V3["properties"]["q6"]["enum"] == ["서버 장애", "민감한 제작물", "아니오"]
    assert {k: v for k, v in m.SCHEMA_V3["properties"].items() if k != "q6"} == \
        {k: v for k, v in m.SCHEMA["properties"].items() if k != "q6"}
    assert m.assets_sha256("v3") not in (V1_SHA, V2_SHA)
    assert m.should_ask(DEFECT, "v3") and not m.should_ask({"분류": "문의·건의"}, "v3")


def test_v3_q6_sensitive_asset_upgrades():
    pred = {"분류": "결함", "우선순위": "Major", "재현 정보": "충분"}
    assert m.decide_upgrade(pred, {**NO_ALL, "q6": "민감한 제작물"})[0]
    assert not m.decide_upgrade(pred, NO_ALL)[0]


# ── 덧붙이기 연결 ──────────────────────────────────────────────

def overlay(tmp_path, m2, questions, name):
    log = json.loads(C0_LOG.read_text(encoding="utf-8"))
    client = M2Client(lambda p: json.dumps(NO_ALL, ensure_ascii=False))
    out = m2_run.overlay(client, log, json.loads(V16_DEV.read_text(encoding="utf-8")), {"warnings": []}, "원 기록", m2, questions)
    return out, client


def test_v3_overlay_uses_v3_schema_and_new_questions(tmp_path):
    out, client = overlay(tmp_path, "v3", V18_0B1_QUESTIONS, "v3")
    assert client.calls and all(f == m.SCHEMA_V3 and m.Q6_V3 in p for _, p, _, f in client.calls)
    o = out["metadata"]["run_config"]
    assert o["method_assets_sha256"] == m.assets_sha256("v3") and o["m2_overlay"]["plan"] == "보고서/v1.8_0-b_계획.md"
    assert all(a.get("m2") == "v3" for r in out["results"] for a in r.get("attempts", []) if a["kind"] == "critical_check")
    assert o["m2_overlay"]["boundary_questions"] == rel(V18_0B1_QUESTIONS)
    assert o["m2_overlay"]["boundary_questions_sha256"] == boundary.assets_sha256(V18_0B1_QUESTIONS)


def test_default_overlay_records_v17_questions(tmp_path):
    out, client = overlay(tmp_path, "v1", m2_run.V17_1A2_QUESTIONS, "v1")
    assert all(f == m.SCHEMA for _, _, _, f in client.calls)
    assert out["metadata"]["run_config"]["m2_overlay"]["boundary_questions"] == rel(V17_1A2_QUESTIONS)


# ── 판정 ──────────────────────────────────────────────────────

def fake_overlay(src, dst, m2, questions, source=None):
    """덧붙인 단계의 로드 시간은 0 으로 채운다(옛 기록에는 없음)."""
    log = json.loads(src.read_text(encoding="utf-8"))
    for r in log["results"]:
        for a in r.get("attempts", []):
            if a["kind"] in pb2_scope.STAGES:
                a.setdefault("load_duration_sec", 0.0)
    log["metadata"]["run_config"]["method_assets_sha256"] = m.assets_sha256(m2)
    log["metadata"]["run_config"]["m2_overlay"] = {"source_log": source or rel(src), "m2": m2,
                                                   "boundary_questions": rel(questions),
                                                   "boundary_questions_sha256": boundary.assets_sha256(questions)}
    dst.write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")
    return dst


@pytest.fixture
def setup(tmp_path):
    table = pb2_scope.load_criteria()
    base = [ROOT / p for p in table["baseline"]["logs"]]
    ctl = [fake_overlay(p, tmp_path / f"c{i}.json", "v1", V17_1A2_QUESTIONS) for i, p in enumerate(base)]
    cand = [fake_overlay(p, tmp_path / f"n{i}.json", "v3", V18_0B1_QUESTIONS) for i, p in enumerate(base)]
    image = {"items": [{"id": "IC-01", "input": {}}]}
    (tmp_path / "set.json").write_text(json.dumps(image, ensure_ascii=False), encoding="utf-8")
    ic, inn = [], []
    for i, seed in enumerate((1, 11, 21)):
        first = {"metadata": {"run_config": {"dataset_sha256": dataset_sha256(image)}},
                 "results": [{"item_id": "IC-01", "seed": seed, "response_text": "[우선순위]: Minor"}]}
        (tmp_path / f"first{i}.json").write_text(json.dumps(first, ensure_ascii=False), encoding="utf-8")
        ic.append(fake_overlay(tmp_path / f"first{i}.json", tmp_path / f"ic{i}.json", "v1", V17_1A2_QUESTIONS, f"첫{i}"))
        inn.append(fake_overlay(tmp_path / f"first{i}.json", tmp_path / f"in{i}.json", "v3", V18_0B1_QUESTIONS, f"첫{i}"))
    table = {**table, "contrast": {**table["contrast"], "image_set": str(tmp_path / "set.json")}}
    return table, ctl, cand, ic, inn


def test_judge_unchanged_candidate_fails_on_target_item(setup):
    """후보가 대조와 같으면(아무것도 못 바꿈) D6-115 X-3 가 남아 미달이다. 기준선 331/430 이 다시 나와야 판정한다."""
    table, ctl, cand, ic, inn = setup
    res = pb2_scope.judge(ctl, cand, ic, inn, table)
    assert res["판정"] is False, res.get("이유")
    failed = {k for k, v in res["checks"].items() if not v["ok"]}
    assert failed == {f"seed {s} {c}" for s in (1, 11, 21) for c in ("X-1·X-2·X-3", "대상 문항 자동 처리")}
    assert res["checks"]["합계 맞힌 자동 처리"]["후보"] == "331/430"
    assert res["checks"]["그래픽 비치명 상신 증가"]["값"] == 0 and res["checks"]["이미지 대조 상신 증가"]["값"] == 0


def test_judge_refuses_swapped_configs(setup):
    table, ctl, cand, ic, inn = setup
    assert pb2_scope.judge(cand, ctl, ic, inn, table)["판정"] is None
    assert pb2_scope.judge(ctl, cand, inn, ic, table)["판정"] is None
    assert pb2_scope.judge(ctl[:2], cand[:2], ic[:2], inn[:2], table)["판정"] is None
    assert "seed 순서" in pb2_scope.judge(ctl, cand, ic[::-1], inn[::-1], table)["이유"]


def edit(path, fn):
    log = json.loads(path.read_text(encoding="utf-8"))
    fn(log)
    path.write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")


def test_judge_refuses_other_checklist_fingerprint(setup):
    table, ctl, cand, ic, inn = setup
    edit(cand[1], lambda log: log["metadata"]["run_config"].update(method_assets_sha256=m.assets_sha256("v1")))
    assert "지문" in pb2_scope.judge(ctl, cand, ic, inn, table)["이유"]


@pytest.mark.parametrize("where", ["result", "stage", "boundary", "missing"])
def test_judge_refuses_reload(setup, where):
    """OBS-005 — 첫 생성·덧붙인 단계·경계 질문 어디서든 재적재, 또는 덧붙인 단계의 로드 시간이 없으면 판정하지 않는다."""
    table, ctl, cand, ic, inn = setup

    def spoil(log):
        r = next(r for r in log["results"] if "boundary" in r and any(a["kind"] == "critical_check" for a in r["attempts"]))
        stage = next(a for a in r["attempts"] if a["kind"] == "critical_check")
        if where == "result":
            r["load_duration_sec"] = 5.0
        elif where == "stage":
            stage["load_duration_sec"] = 5.0
        elif where == "boundary":
            r["boundary"]["load_duration_sec"] = 5.0
        else:
            del stage["load_duration_sec"]
    edit(cand[2], spoil)
    assert "재적재" in pb2_scope.judge(ctl, cand, ic, inn, table)["이유"]


def test_overlay_records_stage_load_time(tmp_path):
    out, _ = overlay(tmp_path, "v3", V18_0B1_QUESTIONS, "v3")
    stages = [a for r in out["results"] for a in r.get("attempts", []) if a["kind"] in pb2_scope.STAGES]
    assert stages and all("load_duration_sec" in a for a in stages) and not pb2_scope.reloads(out["results"])


def test_judge_refuses_edited_question_file(setup, tmp_path):
    table, ctl, cand, ic, inn = setup
    log = json.loads(cand[0].read_text(encoding="utf-8"))
    log["metadata"]["run_config"]["m2_overlay"]["boundary_questions_sha256"] = "0" * 64
    cand[0].write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")
    assert pb2_scope.judge(ctl, cand, ic, inn, table)["판정"] is None


def test_judge_refuses_other_source_or_missing_set(setup, tmp_path):
    table, ctl, cand, ic, inn = setup
    other = fake_overlay(ctl[0], tmp_path / "x.json", "v3", V18_0B1_QUESTIONS, source="다른 기록")
    assert "원 기록" in pb2_scope.judge(ctl, [other, *cand[1:]], ic, inn, table)["이유"]
    gone = {**table, "contrast": {**table["contrast"], "image_set": str(tmp_path / "없음.json")}}
    assert "대조 세트가 없다" in pb2_scope.judge(ctl, cand, ic, inn, gone)["이유"]


@pytest.mark.parametrize("rec, up", [({"response_text": "[우선순위]: Critical"}, True),
                                     ({"response_text": "[처리]: 긴급 사인 요청"}, True),
                                     ({"response_text": "[우선순위]: Minor", "boundary": {"answers": {"pb2": "예"}}}, True),
                                     ({"response_text": "[우선순위]: Minor", "boundary": {"answers": {"pb1": "예"}}}, False)])
def test_raised(rec, up):
    assert pb2_scope.raised(rec) is up


def test_loader_rejects_unknown_key(tmp_path):
    path = tmp_path / "c.toml"
    shutil.copy(pb2_scope.V18_0B1_CRITERIA, path)
    path.write_text(path.read_text(encoding="utf-8") + "\n[extra]\nx = 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="모르는 섹션"):
        pb2_scope.load_criteria(path)


def test_reloads_catches_unknown_first_load():
    """ISSUE-018 — 첫 생성의 로드 시간이 빈 값이면 재적재를 확인할 수 없다. 칸이 아예 없는 옛 최소 기록은 그대로 통과."""
    assert pb2_scope.reloads([{"eval_id": "a", "load_duration_sec": None}]) == ["a"]
    assert pb2_scope.reloads([{"eval_id": "b", "load_duration_sec": 0.01}, {"eval_id": "c"}]) == []
