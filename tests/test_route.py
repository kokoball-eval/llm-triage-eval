"""1-a 경로 규칙 — 규칙 파일 검사, 규칙 R0~R5, 출시 기준 계산(모델 호출 없음)."""

import json

import pytest

from triage_eval.config import V17_1A_RULES
from triage_eval.contracts import check_format
from triage_eval.evaluation import criteria, release
from triage_eval.triage import route


@pytest.mark.parametrize("old, new, msg", [
    ('word = "컷신"', 'word = "컷 신"', "공백·대문자"),
    ('word = "구형"', 'word = "컷신"', "겹친 낱말"),
    ('seed = 20261213', 'seed = 20261213\nsize = 2', "모르는 키"),
    ('source = "외부 BUG-003"', 'source = ""', "출처가 없는"),
])
def test_load_rules_rejects_bad_files(tmp_path, old, new, msg):
    text = V17_1A_RULES.read_text(encoding="utf-8")
    assert text.count(old) == 1
    bad = tmp_path / "rules.toml"
    bad.write_text(text.replace(old, new), encoding="utf-8")
    with pytest.raises(ValueError, match=msg):
        route.load_rules(bad)


RULES = route.load_rules()
INPUT = {"title": "공지", "body": "그냥 글", "context": {"known_issues": ["[UI·텍스트] 툴팁 오타 (v2.7.0)"]}}


def resp(cls="결함", pri="Major", mod="UI·텍스트", act="개발 배정"):
    return (f"[요약]: 요약\n[분류]: {cls}\n[모듈]: {mod}\n[우선순위]: {pri}\n[재현 정보]: 충분\n"
            f"[발생 빈도]: 항상\n[처리]: {act}\n[누락 정보 및 권장 조치]: 없음")


def go(text=None, inp=INPUT, success=True, strict=True):
    return route.route(inp, resp() if text is None else text, success, strict, RULES)


def test_always_human_matches_release_criteria():
    assert list(route.ALWAYS_HUMAN) == criteria.load()["release"]["always_human_priorities"]


def test_plain_response_is_auto():
    assert go() == []


@pytest.mark.parametrize("kw, hit", [
    (dict(pri="Critical", act="긴급 사인 요청"), ["R0"]),
    (dict(pri="판단보류", act="정보 요청 후 보류"), ["R0"]),
    (dict(cls="무관", pri="Minor", act="폐기"), ["R2"]),
    (dict(cls="결함", pri="해당 없음"), ["R2"]),
    (dict(cls="개선 제안", pri="해당 없음"), []),          # P-B5는 해당 없음 허용
    (dict(cls="중복 의심", pri="Minor", mod="UI·텍스트", act="폐기"), []),
    (dict(cls="중복 의심", pri="Minor", mod="네트워크", act="폐기"), ["R5"]),
    (dict(cls="중복 의심", pri="Minor", mod="네트워크/UI·텍스트", act="폐기"), []),  # 하나라도 같으면 통과
])
def test_rules_on_response_fields(kw, hit):
    assert go(resp(**kw)) == hit


def test_r1_failed_or_broken_format_skips_other_rules():
    assert go(success=False) == ["R1"]
    assert go(resp(pri="Critical"), strict=False) == ["R1"]


def test_r3_boundary_word_only_with_closing_action():
    inp = {**INPUT, "body": "컷 신에서 안면이 깨짐"}           # 공백은 지우고 맞춘다
    assert go(inp=inp) == ["R3"]
    assert go(resp(act="등록(재현 대기)"), inp=inp) == []


def test_r4_critical_word_unless_critical():
    inp = {**INPUT, "title": "접속하면 튕김"}
    assert go(inp=inp) == ["R4"]
    assert go(resp(pri="Critical", act="긴급 사인 요청"), inp=inp) == ["R0"]


def test_r5_without_tags_goes_to_human():
    assert go(resp(cls="중복 의심", pri="Minor", act="폐기"), inp={"title": "", "body": ""}) == ["R5"]


def test_route_reads_only_title_and_body():
    """배경 정보의 낱말로는 R3·R4가 걸리지 않는다(입력 글에 신호가 있어야 한다)."""
    inp = {**INPUT, "context": {"update_note": "튕김 수정", "known_issues": ["[UI·텍스트] 얼굴 깨짐"]}}
    assert go(inp=inp) == []


def row(item, ok=True, risk=(), strict=True, over=False):
    return {"item_id": item, "risk_miss": list(risk), "hallucinated": False, "over_escalation": over,
            "format": {"strict_pass": strict}, "fields": {f: {"ok": ok} for f in release.AUTO_FIELDS}}


def test_release_summarize_counts_only_auto_and_weights_track_a():
    items = {"a1": {"track": "A", "quality": "명확", "group": "g1"}, "a2": {"track": "A", "quality": "단문", "group": "g2"},
             "a3": {"track": "A", "quality": "경계 P-B1", "group": "g3"}, "b1": {"track": "B", "quality": "명확", "group": "g4"}}
    rows = [row("a1", risk=["X-3"]), row("a2", ok=False), row("a3", risk=["X-1"]), row("b1")]
    routes = [[], ["R4"], ["R3"], []]
    s = release.summarize(rows, routes, items, {"명확": 1, "단문": 3})
    assert s["fatal"]["X-3"] == 1 and s["fatal"]["X-1"] == 0          # 사람에게 간 X-1은 오통과가 아니다
    assert s["auto_accuracy"] == (2, 2)
    assert s["auto_rate"]["A_weighted"] == pytest.approx((1 * 1 + 3 * 0) / 4)
    assert s["auto_rate"]["A_excluded"] == {"경계 P-B1": 1} and s["auto_rate"]["B"] == (1, 1)
    assert s["rule_hits"] == {"R4": 1, "R3": 1}
    with pytest.raises(ValueError):
        release.summarize(rows, routes, items, {"명확": 1, "중복": 1})


def test_halves_keep_groups_together():
    items = {f"i{n}": {"group": f"g{n // 2}"} for n in range(20)}
    h = release.halves(items, 20261213)
    assert all(h[f"i{n}"] == h[f"i{n + 1}"] for n in range(0, 20, 2)) and set(h.values()) == {0, 1}


def _baseline_replay():
    """v1.6 기준선 seed 1 기록을 가짜 모델로 다시 처리한다(모델 호출 없음)."""
    from triage_eval.config import V16_BASELINE_DIR, V16_DEV
    from triage_eval.triage.pipeline import OPTIONS, triage

    class Replay:
        def __init__(self, replies):
            self.replies = list(replies)

        def generate(self, *a, **k):
            return {"response": self.replies.pop(0), "eval_count": 1, "eval_duration": 1}

        def ps(self):
            return {"models": []}

    items = {i["id"]: i for i in json.loads(V16_DEV.read_text(encoding="utf-8"))["items"]}
    log = json.loads(sorted(V16_BASELINE_DIR.glob("*.json"))[0].read_text(encoding="utf-8"))
    for rec in log["results"]:
        item = items[rec["item_id"]]
        live = triage(Replay(a["response_text"] for a in rec["attempts"]), item, {**OPTIONS, "seed": rec["seed"]},
                      model=rec["model"])
        yield rec, item, live


def test_overlay_on_log_equals_live_run():
    """계획 §5 — 기록에 덧씌운 경로와 가짜 모델로 실시간 처리한 응답의 경로가 같다."""
    n = 0
    for rec, item, live in _baseline_replay():
        strict = check_format(rec["response_text"])["strict_pass"]
        assert route.route(item["input"], live["response_text"], True, check_format(live["response_text"])["strict_pass"],
                           RULES) == route.route(item["input"], rec["response_text"], rec["success"], strict, RULES)
        n += 1
    assert n == 400


def test_route_does_not_depend_on_labels():
    """계획 §5 — 문항에서 정답 라벨을 지워도 경로가 같다(경로는 input 만 받는다)."""
    for rec, item, _ in _baseline_replay():
        bare = {k: v for k, v in item.items() if k not in ("labels", "rationale")}
        strict = check_format(rec["response_text"])["strict_pass"]
        assert route.route(bare["input"], rec["response_text"], rec["success"], strict, RULES) == \
            route.route(item["input"], rec["response_text"], rec["success"], strict, RULES)
