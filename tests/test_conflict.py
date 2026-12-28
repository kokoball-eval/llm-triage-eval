"""v1.8 0-a 칸 모순(R10) — 기준 파일 검사, 36칸 판정, 경로 연결, 자동 판정(모델 호출 없음, 실제 기록 재생 없음)."""

import json
from collections import Counter

import pytest

from triage_eval.config import V18_0A_CRITERIA
from triage_eval.contracts import ENUMS
from triage_eval.evaluation import conflict, performance, release
from triage_eval.triage import route

TABLE = route.load_conflict()


@pytest.mark.parametrize("old, new, msg", [
    ('[meta]', '[extra]\nx = 1\n\n[meta]', "모르는 섹션"),
    ('wrong_block_max = 2', 'wrong_block_max = 2\nwrong_block_min = 0', "모르는 키"),
    ('lost_items_max = 0', '', "lost_items_max 가 없습니다"),
    ('auto_ok = 331', '', "auto_ok 가 없습니다"),
    ('"CS 응대" = ["문의·건의"]', '', "CS 응대 가 없습니다"),
    ('"폐기" = ["무관", "중복 의심", "버그 아님"]', '"폐기" = ["무관", "중복", "버그 아님"]', "분류 값이 아님"),
    ('R10c = { classes = ["결함"]', 'R10c = { classes = ["무관"]', "허용 칸을 가리킴"),
    ('R10e = { classes = [], actions = ["등록(재현 대기)", "개발 배정", "정보 요청 후 보류"]',
     'R10e = { classes = [], actions = ["등록(재현 대기)", "개발 배정"]', "막힌 칸에 코드가 없음"),
    ('about = "그 밖의 닫는 처리 모순', 'note = "x", about = "그 밖의 닫는 처리 모순', "R10d 모르는 키"),
])
def test_load_conflict_rejects_bad_files(tmp_path, old, new, msg):
    text = V18_0A_CRITERIA.read_text(encoding="utf-8")
    assert text.count(old) == 1
    bad = tmp_path / "c.toml"
    bad.write_text(text.replace(old, new), encoding="utf-8")
    with pytest.raises(ValueError, match=msg):
        route.load_conflict(bad)


def test_load_conflict_reports_a_missing_codes_section(tmp_path):
    text = V18_0A_CRITERIA.read_text(encoding="utf-8")
    bad = tmp_path / "c.toml"
    bad.write_text(text.split("[codes]")[0] + "[baseline]" + text.split("[baseline]")[1], encoding="utf-8")
    with pytest.raises(ValueError, match="코드가 없습니다"):
        route.load_conflict(bad)


def test_table_matches_plan_counts():
    """계획 §2.2 — 허용 16칸, 차단 20칸, 코드별 칸 수."""
    got = Counter(route.conflict(c, a, TABLE) for c in ENUMS["분류"] for a in ENUMS["처리"])
    assert got == {None: 16, "R10e": 9, "R10d": 6, "R10b": 3, "R10c": 1, "R10a": 1}


@pytest.mark.parametrize("cls, act, code", [
    ("무관", "CS 응대", "R10a"), ("문의·건의", "긴급 사인 요청", "R10b"), ("결함", "폐기", "R10c"),
    ("개선 제안", "폐기", "R10d"), ("결함", "CS 응대", "R10d"), ("무관", "등록(재현 대기)", "R10e"),
    ("결함", "개발 배정", None), ("무관", "폐기", None), ("중복 의심", "긴급 사인 요청", None), ("문의·건의", "CS 응대", None),
    (None, "폐기", None), ("결함", None, None),
])
def test_conflict_codes(cls, act, code):
    assert route.conflict(cls, act, TABLE) == code


def text(cls, act, mod="UI·텍스트", pri="해당 없음"):
    return (f"[요약]: 요약\n[분류]: {cls}\n[모듈]: {mod}\n[우선순위]: {pri}\n[재현 정보]: 부족\n"
            f"[발생 빈도]: 해당 없음\n[처리]: {act}\n[누락 정보 및 권장 조치]: 없음")


def row(item, eid, ok=True, risk=(), success=True, strict=True):
    return {"item_id": item, "eval_id": eid, "success": success, "format": {"strict_pass": strict},
            "fields": {f: {"ok": ok} for f in release.AUTO_FIELDS}, "risk_miss": list(risk),
            "hallucinated": False, "over_escalation": False}


def test_r10_skips_failed_or_broken_rows_and_no_table():
    t = text("무관", "CS 응대")
    assert performance.r10(t, row("X", "e"), TABLE) == ["R10a"]
    assert performance.r10(t, row("X", "e", success=False), TABLE) == []
    assert performance.r10(t, row("X", "e", strict=False), TABLE) == []
    assert performance.r10(t, row("X", "e"), None) == []


@pytest.fixture
def fake(tmp_path, monkeypatch):
    """기록 하나(seed 1). X1(트랙 A) 맞은 응답 6개, X2(트랙 B) (무관, CS 응대) 틀림 2개 + (문의·건의, 긴급) 맞음 1개."""
    labels = tmp_path / "labels.json"
    labels.write_text(json.dumps({"items": [{"id": "X1", "track": "A", "quality": "명확"},
                                            {"id": "X2", "track": "B"}]}), encoding="utf-8")
    rows = [row("X1", f"a{i}") for i in range(6)] + [row("X2", "b0", ok=False), row("X2", "b1", ok=False), row("X2", "b2")]
    recs = {f"a{i}": {"response_text": text("결함", "개발 배정", pri="Major")} for i in range(6)}
    recs |= {"b0": {"response_text": text("무관", "CS 응대")}, "b1": {"response_text": text("무관", "CS 응대")},
             "b2": {"response_text": text("문의·건의", "긴급 사인 요청")}}
    monkeypatch.setattr(conflict, "V16_DEV", labels)
    monkeypatch.setattr(conflict.performance, "log_routes", lambda *a, **k: (rows, recs, [[] for _ in rows]))
    monkeypatch.setattr(conflict.route, "load_rules", lambda: {})
    monkeypatch.setattr(conflict.route, "load_injection", lambda: {})
    monkeypatch.setattr(conflict.criteria, "load", lambda: {"release": {"track_a_weights": {"명확": 1}}})
    table = json.loads(json.dumps(TABLE))
    table["baseline"] |= {"logs": ["a.json"], "seeds": [1], "auto_ok": 7, "auto_n": 9}
    return labels, table


def test_judge_reads_criteria_and_reports_all_metrics(fake, monkeypatch):
    labels, table = fake
    monkeypatch.chdir(conflict.ROOT)
    res = conflict.judge(["a.json"], labels, table)
    s = res["seeds"][0]
    assert s["기준선"]["auto_accuracy"] == (7, 9) and s["R10"]["auto_accuracy"] == (6, 6)
    assert s["R10"]["correct_share"] == (6, 9)                                  # 분자는 늘지 않는다
    assert s["오차단"] == ["X2"]
    assert s["R10"]["nonfatal_rate"] == {"A": (6, 6), "B": (0, 3)}
    assert res["checks"]["seed 1 처리율 A(환산)·B"]["ok"] is False             # B 0% < 30%
    assert res["checks"]["seed 1 오차단"]["ok"] is True                         # 1 ≤ 2
    assert res["checks"]["합계 정답률"]["ok"] is True
    assert res["checks"]["잃은 정답 문항"] == {"ok": True, "값": 0, "문항": [], "기준선 정답 문항": 1, "R10 정답 문항": 1}
    assert res["판정"] is False
    assert [c["더한 코드"] for c in res["risk_coverage"]][:2] == [[], ["R10a"]]
    assert [c["자동"] for c in res["risk_coverage"]] == [9, 7, 6, 6, 6, 6]
    assert res["코드별 걸린 수"] == {"R10a": 2, "R10b": 1}
    assert "미달" in conflict.render(res)


def test_judge_refuses_other_logs_or_unreproduced_baseline(fake, monkeypatch):
    labels, table = fake
    monkeypatch.chdir(conflict.ROOT)
    assert conflict.judge(["b.json"], labels, table)["판정"] is None
    table["baseline"]["auto_ok"] = 8
    res = conflict.judge(["a.json"], labels, table)
    assert res["판정"] is None and "7/9" in res["이유"]
    assert "판정하지 않음" in conflict.render(res)
