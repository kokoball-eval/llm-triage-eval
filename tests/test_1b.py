"""(v1.7 1-b) 판단 종류 허용 목록과 R8 — 모델 호출 없음. 절반 1 숫자는 보지 않는다(계획 §2)."""

import pytest

from triage_eval.config import LOGS, V16_DEV
from triage_eval.contracts import ENUMS
from triage_eval.evaluation import allowlist as al
from triage_eval.evaluation.performance import route_logs
from triage_eval.triage import route

C0 = sorted((LOGS / "v17_1a2").glob("boundary_run_dev_*.json"))
ONE = C0[:1]


def test_kind_is_classification_and_action():
    text = "[분류]: 무관\n[처리]: 폐기\n[우선순위]: 해당 없음"
    assert route.kind(text) == ("무관", "폐기")


def test_without_allowlist_output_unchanged():
    """옵션이 없으면 R8 이 없고 '빼면' 목록도 그대로다 — 기존 보고서 숫자를 다시 낼 수 있다."""
    r = route_logs(ONE, V16_DEV)[0]
    assert "R8" not in r["all"]["rule_hits"] and list(r["without"]) == ["R2", "R3", "R4", "R5", "R6", "R7"]


def test_r8_only_touches_auto_responses():
    base = route_logs(ONE, V16_DEV)[0]["all"]
    every = {(a, b) for a in ENUMS["분류"] for b in ENUMS["처리"]}
    full = route_logs(ONE, V16_DEV, allowlist={"tau": 0, "kinds": every})[0]
    assert full["all"]["auto"] == base["auto"] and "R8" not in full["all"]["rule_hits"]
    empty = route_logs(ONE, V16_DEV, allowlist={"tau": 1, "kinds": set()})[0]
    assert empty["all"]["auto"] == 0 and empty["all"]["rule_hits"]["R8"] == base["auto"]
    assert empty["without"]["R8"]["auto"] == base["auto"]


def test_allowed_rule():
    stats = {("a", "1"): {"n": 10, "ok": 9, "x": 0}, ("b", "2"): {"n": 10, "ok": 10, "x": 1},
             ("c", "3"): {"n": 5, "ok": 5, "x": 0}, ("d", "4"): {"n": 6, "ok": 4, "x": 0}}
    assert al.allowed(stats, 0.9) == {("a", "1")}                       # X 있음·응답 6 미만은 빠짐
    assert al.allowed(stats, 0.6) == {("a", "1"), ("d", "4")}


def test_half0_stats_count_only_half0_auto():
    stats = al.half0_stats(C0, V16_DEV)
    assert sum(s["n"] for s in stats.values()) == sum(r["halves"][0]["auto"] for r in route_logs(C0, V16_DEV))


def test_toml_roundtrip_and_validation(tmp_path):
    kinds = {("결함", "등록(재현 대기)"), ("무관", "폐기")}
    stats = {k: {"n": 6, "ok": 6, "x": 0} for k in kinds}
    p = tmp_path / "a.toml"
    p.write_text(al.toml_text(stats, 0.8, kinds, C0, V16_DEV), encoding="utf-8")
    assert route.load_allowlist(p) == {"tau": 0.8, "kinds": kinds}
    p.write_text(p.read_text(encoding="utf-8").replace('"폐기"]', '"페기"]', 1), encoding="utf-8")
    with pytest.raises(SystemExit, match="값 목록 밖"):
        route.load_allowlist(p)
