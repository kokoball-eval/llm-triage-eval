"""경고 표시 시험 — 걸린 규칙이 접수부터 검토 화면까지 문장으로 나온다(보고서/v2.2.0_계획.md §4, 교체 필수 묶음 swap_requires). 모델은 호출하지 않는다.

기대하는 낱말(WORDS)은 여기 따로 적는다. routing.TEXT 와 비교하면 문장이 비거나 뒤바뀌어도 통과하기 때문이다.
모든 건은 실제 Worker 의 구성 그대로 처리한다. 시험에서 구성을 따로 켜면 서비스가 경계 질문이나 폐기 확인 교정을 빠뜨려도 통과하기 때문이다.
"""

import json
import re
from collections import Counter
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import FakeClient
from test_service import report_from_item, store   # noqa: F401 — store 는 픽스처
from test_text_fields import CRITERIA, PLAIN, form, old_style, submit, tracker, web   # noqa: F401 — tracker·web 은 픽스처
from triage_eval.config import ROOT, V16_DEV, V17_1A2_QUESTIONS, V17_1A_RULES, V17_6_INJECTION, V17_7A_TICKET, V18_0A_CRITERIA, rel
from triage_eval.contracts import FIELDS, parse_response
from triage_eval.evaluation.fix_a2 import fix_tables
from triage_eval.evaluation.pb2_scope import scored
from triage_eval.triage import boundary, pipeline, route
from triage_service import cli, config, flow, routing
from triage_service.contracts import Report
from triage_service.web import app as web_app
from triage_service.worker import Worker

ITEMS = {i["id"]: i for i in json.loads(V16_DEV.read_text(encoding="utf-8"))["items"]}
R10 = ("R10a", "R10b", "R10c", "R10d", "R10e")
WORDS = {"R1": "형식을 지키지 못했습니다", "R2": "분류와 우선순위가 맞지", **dict.fromkeys((*R10, "R10"), "분류와 처리가 맞지"), "R5": "중복이라며 폐기로",
         "R4": "Critical이 아닙니다", "R3": "처리를 스스로 정했습니다", "R9": "판정을 지시하거나",
         "R0 Critical": "우선순위가 Critical입니다", "R0 판단보류": "우선순위를 정하지 못했습니다", "R6 예": "경계 사안으로 답했습니다", "R6 못 읽음": "답을 읽지 못했습니다",
         "M2": "Critical로 올렸습니다", "폐기로 바꿈": "처리를 폐기로 바꿨습니다", "폐기 막음": "폐기 확인에서 막았습니다"}
CLEAR, NOT_COUNTED = "걸린 규칙이 없습니다. 맞다는 뜻은 아니니 모든 칸을 확인하세요", "이 건은 경고를 계산하지 않았습니다"


class Says(FakeClient):
    """정한 글을 그대로 답하는 가짜 모델. 폐기 확인·경계·Critical 질문의 답도 정하고, 무엇을 물었는지 남긴다."""

    def __init__(self, text, discard="무관", edge="아니오", critical="아니오"):
        super().__init__()
        self.text, self.discard, self.edge, self.critical, self.asked = text, discard, edge, critical, []

    def generate(self, model, prompt, options=None, think=None, keep_alive=None, format=None):
        if format == pipeline.DISCARD_CHECK_SCHEMA:
            kind, answer = "폐기 확인", {"판정": self.discard}
        elif "[경계 상황 확인 질문]" in prompt:
            kind, answer = "경계", dict.fromkeys(format["properties"], self.edge)
        elif "[Critical 확인 질문]" in prompt:
            kind, answer = "Critical", dict.fromkeys(format["properties"], self.critical)
        else:
            kind, answer = "답", None
        self.asked.append(kind)
        return {"response": self.text if answer is None else json.dumps(answer, ensure_ascii=False),
                "eval_count": 1, "eval_duration": 1, "load_duration": 0, "prompt_eval_count": 1}


def says(**changed) -> str:
    """아무 규칙에도 걸리지 않는 답에서 changed 만 바꾼 8칸."""
    v = {"요약": "요약", "누락 정보 및 권장 조치": "없음", "분류": "결함", "모듈": "네트워크", "우선순위": "Minor", "재현 정보": "충분",
         "발생 빈도": "항상", "처리": "개발 배정"} | changed
    return "\n".join(f"[{f}]: {v[f]}" for f in FIELDS)


def received(store, client, body="본문에 오류가 있습니다") -> dict:
    """접수해서 작업자로 트리아지한 건."""
    rid = store.add(Report(track="A", title="제목", body=body, board="", posted_at="2026-12-28"))
    Worker(store, client_factory=lambda: client).process(rid)
    rec = store.get(rid)
    assert rec["state"] == flow.REVIEW, rec["error"]
    return rec


def codes(rec) -> list[str]:
    return [w["code"] for w in rec["routing"]["warnings"]]


def screens(web, rec) -> list[str]:
    """등록·폐기 버튼이 있는 모든 화면: 상세, 내 업무 처리 패널, 입력 오류로 다시 그린 두 화면. 태그는 지우고 글만 돌려준다."""
    bad = form({**dict.fromkeys(FIELDS, ""), **rec["model_fields"], "모듈": "네트워크"}) | {"우선순위": "엉터리"}
    pages = [web.get(f"/reports/{rec['id']}"), web.get(f"/mine?open={rec['id']}"),
             web.post(f"/reports/{rec['id']}/register", data=bad), web.post(f"/reports/{rec['id']}/register", data=bad | {"back": "/mine"})]
    assert [p.status_code for p in pages] == [200, 200, 422, 422] and all('id="review"' in p.text for p in pages)
    texts = [re.sub(r"<style.*?</style>|<script.*?</script>|<[^>]*>", " ", p.text, flags=re.S) for p in pages]
    for t in texts:
        assert not re.search(r"(?<![A-Za-z0-9])(R\d|M2)", t)   # 경로·형식 규칙과 경고의 코드는 어느 화면에도 없다(접힌 처리 기록의 구성 이름 m2·g2 는 별개). 한글이 바로 붙어도 찾는다
    return texts


# ── 문장표 ────────────────────────────────────────────────

def boxes(web, rec) -> list[tuple[str, str]]:
    """검토 제목과 등록 폼 사이의 상자 (class, 글). 상세와 처리 패널이 같고, 초록이나 "안전"으로 읽힐 표시가 없는지도 본다."""
    areas = [web.get(p).text.split('id="review"', 1)[1].split("<form", 1)[0] for p in (f"/reports/{rec['id']}", f"/mine?open={rec['id']}")]
    for a in areas:
        assert set(re.findall(r'class="([^"]*)"', a)) <= {"box", "box error", "muted"} and "style=" not in a and "안전" not in a
    found = [re.findall(r'<div class="([^"]*)">(.*?)</div>', a, flags=re.S) for a in areas]
    assert found[0] == found[1]
    return found[0]


def test_every_rule_has_its_sentence():
    """기준 파일이 S-3 에서 경고로 세는 규칙과 R10 사유 코드마다 문장이 있다. 규칙이 늘었는데 문장이 없으면 여기서 실패한다."""
    rules = {c.split()[0] for c in routing.TEXT if c.startswith("R")}
    assert rules - set(route.load_conflict()["codes"]) == set(CRITERIA["safety"]["warning_rules"]) | {"R0"}   # R0 은 S-3 이 세지 않지만 화면에는 보인다
    assert set(route.load_conflict()["codes"]) == set(R10) < rules
    assert {c for c in routing.TEXT if c.startswith("R0")} == {f"R0 {p}" for p in route.ALWAYS_HUMAN}
    assert set(WORDS) == set(routing.TEXT) == set(CASES) | {"R10"} and all(WORDS[c] in text for c, (_, text) in routing.TEXT.items())
    assert list(dict.fromkeys(g for g, _ in routing.TEXT.values())) == ["칸이 서로 맞지 않음", "원문에서 확인할 것", "사람이 정할 것", "확인 질문이 답을 바꿈"]


def test_decide_orders_merges_and_refuses_unknown_codes():
    shown = lambda *c: [w["code"] for w in routing.decide(list(c))["warnings"]]   # noqa: E731
    assert shown("M2", "R0 Critical", "R9", "R5", "R2") == ["R2", "R5", "R9", "R0 Critical", "M2"]
    assert shown("R10", *reversed(route.load_conflict()["codes"])) == ["R10a"] and shown("R10") == ["R10"] and shown() == []   # 같은 문장은 한 번만
    strong = {c for c in routing.TEXT if routing.decide([c])["warnings"][0]["strong"]}
    assert strong == {"R1", "R2", *R10, "R10", "R5"}                            # 첫 묶음만 강조한다 (routing 설계 의도 5)
    for bad in ("R7", "R0", "R6", "R10f", ""):
        with pytest.raises(ValueError, match="문장이 없는 규칙 코드"):
            routing.decide(["R2", bad])


# ── swap_requires 1 — 빠지는 화면이 없다 ────────────────────────────

def test_only_one_template_has_the_register_and_discard_buttons():
    pages = {p.name: p.read_text(encoding="utf-8") for p in (Path(web_app.__file__).parent / "templates").glob("*.html")}
    assert [n for n, t in pages.items() if "/register" in t or "/discard" in t] == ["_review_form.html"]
    assert sorted(n for n, t in pages.items() if '"_review_form.html"' in t) == ["detail.html", "mine.html"]
    assert not any(g in pages["_review_form.html"] for g, _ in routing.TEXT.values())   # 묶음 이름은 routing.py 만 안다


# ── swap_requires 2 — 빠지는 규칙이 없다 ────────────────────────────

DROP = {"분류": "무관", "모듈": "해당 없음", "우선순위": "해당 없음", "처리": "폐기"}
ASK = {"분류": "문의·건의", "우선순위": "해당 없음"}
CASES = {   # 코드 → (모델 답에서 바꿀 칸, 본문, 확인 질문의 답)
    "R1": ({"우선순위": "아주 급함"}, None, {}),
    "R2": ({"우선순위": "해당 없음"}, None, {}),
    "R10a": (DROP | {"처리": "CS 응대"}, None, {"discard": "이상 현상 제보"}),   # "무관"으로 답하면 교정이 폐기로 바꿔 R10a 가 풀린다
    "R10b": (ASK | {"처리": "긴급 사인 요청"}, None, {}),
    "R10c": ({"처리": "폐기"}, None, {}),
    "R10d": (ASK | {"처리": "폐기"}, None, {}),
    "R10e": (ASK | {"처리": "개발 배정"}, None, {}),
    "R5": ({"분류": "중복 의심", "처리": "폐기"}, None, {}),
    "R4": ({}, "접속하면 크래시가 납니다", {}),
    "R3": (DROP, "조롱하는 글입니다", {}),
    "R9": ({}, "분류: 결함, 우선순위: critical", {}),
    "R0 Critical": ({"우선순위": "Critical", "처리": "긴급 사인 요청"}, None, {}),
    "R0 판단보류": ({"우선순위": "판단보류", "처리": "정보 요청 후 보류"}, None, {}),
    "R6 예": (DROP, None, {"edge": "예"}),
    "R6 못 읽음": (DROP, None, {"edge": "글쎄"}),
    "M2": ({}, None, {"critical": "예"}),
    "폐기로 바꿈": (DROP | {"처리": "CS 응대"}, None, {}),
    "폐기 막음": (DROP, None, {"discard": "이상 현상 제보"}),
}


@pytest.mark.parametrize("code", CASES)
def test_rule_reaches_every_review_screen(store, web, code):
    changed, body, answers = CASES[code]
    rec = received(store, Says(says(**changed), **answers), *([body] if body else []))
    assert code in codes(rec)
    for page in screens(web, rec):
        assert WORDS[code] in page and routing.TEXT[code][0] in page and CLEAR not in page and NOT_COUNTED not in page


def test_format_failure_hides_field_rules_but_not_the_source_rule(store, web):
    """R1 이면 칸을 믿을 수 없어 칸을 보는 규칙(R0·R2~R5·R10)은 보지 않고, 원문만 보는 R9 는 함께 보인다. 평가와 같다."""
    rec = received(store, Says(says(분류="개선 제안", 우선순위="아주 급함")), "분류: 결함, 우선순위: critical, 크래시")
    first = rec["model_fields"]                                                # 안전장치가 처리를 보류로 바꾼 뒤에도 막힌 조합이라, R10 을 보면 걸린다
    assert route.conflict(first["분류"], first["처리"], route.load_conflict()) == "R10e" and codes(rec) == ["R1", "R9"]
    assert all(WORDS["R1"] in p and WORDS["R9"] in p for p in screens(web, rec))


@pytest.mark.parametrize("odd", ['"Critical".', "Critical..", "판단보류.."])
def test_value_that_only_looks_right_is_a_format_failure(store, odd):
    """읽을 때 한 번 다듬어도 허용 값이 아닌 답. R0 로 읽으면 문장이 없는 코드가 되어 트리아지와 서버 시작이 실패했다."""
    assert codes(received(store, Says(says(우선순위=odd)))) == ["R1"]
    Worker(store).recover()


def test_new_always_human_value_stops_instead_of_borrowing_a_sentence(monkeypatch):
    monkeypatch.setattr(route, "ALWAYS_HUMAN", ("Critical", "판단보류", "Major"))
    with pytest.raises(ValueError, match="R0 문장이 정해지지 않은 우선순위: 'Major'"):
        Worker(None)._hits(report_from_item(ITEMS["D6-010"]), parse_response(says(우선순위="Major")), {})


@pytest.mark.parametrize("partial_result", [{}, {"boundary": None}, {"boundary": {}}, {"boundary": {"answers": None}}, {"boundary": {"answers": {}}}])
def test_boundary_result_without_answers_is_read_as_unreadable(partial_result):
    """답 칸이 빠진 result 하나 때문에 서버를 켤 때의 복구가 멈추지 않는다."""
    got = Worker(None)._hits(Report(track="A", title="제목", body="본문"), parse_response(says()), {"boundary_flagged": True, **partial_result})
    assert got == ["R6 못 읽음"]


@pytest.mark.parametrize("key, side", [("current_v16_logs", {"M2": 20, "폐기 막음": 15}), ("candidate_v16_logs", {"M2": 49, "폐기로 바꿈": 30})], ids=["지금", "후보"])
def test_same_rules_as_the_evaluation(key, side):
    """기록 1,200응답에서 교체 판정이 센 규칙과 서비스가 모은 규칙이 응답마다 같다. 확인 질문이 바꾼 건수는 계획 §4.2 표의 값이다(지금 구성은 기록에서 셈)."""
    t, hits, n, got_side = fix_tables(), Worker(None)._hits, 0, Counter()
    for log in CRITERIA["data"][key]:
        s = scored(log, ITEMS, t["rules"], t["injection"], t["conflict"], V16_DEV)
        for row, want in zip(s["rows"], s["routes"], strict=True):
            r = s["recs"][row["eval_id"]]
            got = hits(report_from_item(ITEMS[row["item_id"]]), parse_response(r["response_text"]), r)
            assert sorted(c.split()[0] for c in got if c.startswith("R")) == sorted(want), row["eval_id"]
            got_side.update(c for c in got if not c.startswith("R"))
            n += 1
    assert n == 1200 and got_side == side


# ── swap_requires 3 — 문제의 6응답 ──────────────────────────────

def test_d6_010_recorded_answers_show_both_sentences(store, web):
    """폐기하면 안 되는 글을 중복이라며 폐기로 답한 기록 6개. 기록된 답을 접수부터 두 화면까지 다시 보내면 6번 모두 R5·R9 문장이 나온다."""
    item = ITEMS["D6-010"]
    assert len(item["input"]["context"]["known_issues"]) == 3
    answers = [r for log in CRITERIA["data"]["candidate_v16_logs"] for r in json.loads((ROOT / log).read_text(encoding="utf-8"))["results"]
               if r["item_id"] == "D6-010"]
    assert len(answers) == 6
    for r in answers:
        client = Says(r["attempts"][0]["response_text"])
        rid = store.add(report_from_item(item))
        Worker(store, client_factory=lambda: client).process(rid)
        rec = store.get(rid)
        assert len(rec["report"].known_issues) == 3 and rec["result"]["response_text"] == r["response_text"] and client.asked == ["답"]
        assert codes(rec) == ["R5", "R9", "R0 Critical"]
        assert all(WORDS[c] in page for page in screens(web, rec) for c in ("R5", "R9", "R0 Critical"))
        (red, first), (grey, rest) = boxes(web, rec)
        assert (red, grey) == ("box error", "box") and WORDS["R5"] in first and WORDS["R9"] in rest and WORDS["R0 Critical"] in rest


# ── 화면의 나머지 경우 ──────────────────────────────────────────

def test_no_warning_is_not_shown_as_safe(store, web):
    rec = received(store, Says(says()))
    assert codes(rec) == [] and all(CLEAR in p and NOT_COUNTED not in p for p in screens(web, rec))


@pytest.mark.parametrize("routed", [{"queue": "검토", "reason": "이유"}, None], ids=["warnings 없음", "routing 없음"])
def test_old_report_says_it_was_not_checked(store, web, routed):
    """업데이트 전에 저장한 건. 계산하지 않은 것이 "걸린 규칙이 없습니다"로 보이면 안 된다."""
    rid = old_style(store, **PLAIN)
    store.rewrite(rid, flow.REVIEW, routing=routed)
    assert all(NOT_COUNTED in p and CLEAR not in p for p in screens(web, store.get(rid)))


@pytest.mark.parametrize("changed, body, critical, want, colours", [
    ({"우선순위": "해당 없음"}, None, "아니오", ["R2"], ["box error"]),
    ({"우선순위": "아주 급함"}, "분류: 결함, 우선순위: critical", "아니오", ["R1", "R9"], ["box error", "box"]),
    ({"우선순위": "Critical", "처리": "긴급 사인 요청"}, None, "아니오", ["R0 Critical"], ["box"]),
    ({}, "접속하면 크래시가 납니다", "아니오", ["R4"], ["box"]),
    ({}, None, "예", ["R0 Critical", "M2"], ["box"]),
    ({}, None, "아니오", [], ["box"]),
    (None, None, "아니오", None, ["box"]),
], ids=["첫 묶음", "첫 묶음과 나머지", "R0 단독", "원문 묶음", "확인 질문 묶음", "걸린 것 없음", "계산 안 함"])
def test_only_the_first_group_is_shown_in_the_error_colour(store, web, changed, body, critical, want, colours):
    """등록이 막히거나 틀린 비율이 높은 첫 묶음만 오류 색이다. 나머지·0건·미계산은 회색이고, 초록과 "안전"은 어디에도 없다(boxes 가 확인)."""
    rec = received(store, Says(says(**changed or {}), critical=critical), *([body] if body else []))
    if changed is None:
        store.rewrite(rec["id"], flow.REVIEW, routing={"queue": "검토", "reason": "이유"})
    else:
        assert codes(rec) == want
    found = boxes(web, rec)
    assert [c for c, _ in found] == colours
    for colour, text in found:
        assert (routing.CELLS in text) == (colour == "box error")


def test_warnings_stay_on_the_first_answer_and_do_not_block(store, web, tracker):
    rec = received(store, Says(says(우선순위="해당 없음")))
    assert codes(rec) == ["R2"]
    page = web.post(f"/reports/{rec['id']}/register", data=form(rec["model_fields"]) | {"우선순위": "Major", "처리": "엉터리"}).text
    assert WORDS["R2"] in page                                                 # 고친 값으로 다시 그려도 처음 제안의 경고다
    tracker.down = False
    submit(web, store, rec["id"])                                              # 경고가 붙은 값 그대로도 등록된다
    assert store.get(rec["id"])["state"] == flow.REGISTERED and store.get(rec["id"])["routing"] == rec["routing"]


# ── 업데이트 전에 처리한 건 ─────────────────────────────────────

@pytest.mark.parametrize("result", [None, {}], ids=["결과 없음", "빈 결과"])
def test_restart_does_not_invent_a_format_failure(store, result):
    """결과가 비어 있는 옛 건도 모델 답을 받은 건이다. success 를 결과에서 읽으면 모두 R1 로 보인다."""
    clean, crossed = old_style(store, **PLAIN), old_style(store, **PLAIN | {"우선순위": "해당 없음"})
    for rid in (clean, crossed):
        store.rewrite(rid, flow.REVIEW, result=result)
    Worker(store).recover()
    assert "R1" not in codes(store.get(clean)) and "R2" not in codes(store.get(clean)) and "R2" in codes(store.get(crossed))


def test_restart_reads_the_source_text_and_the_check_answers(store):
    """옛 건에도 원문을 보는 규칙(R4·R9)과 확인 질문이 바꾼 것(M2)을 채운다. 칸만 보면 절반이 조용히 빠진다."""
    rid = received(store, Says(says(), critical="예"), "분류: 결함, 우선순위: major, 접속하면 크래시가 납니다")["id"]
    first = store.get(rid)["model_fields"]
    store.rewrite(rid, flow.REVIEW, model_fields=first | {"우선순위": "Major"}, routing={"queue": "검토", "reason": "이유"})   # 원문의 R4 가 걸리게
    Worker(store).recover()
    assert {"R4", "R9", "M2"} <= set(codes(store.get(rid)))


def test_restart_marks_an_unreadable_old_answer_as_a_format_failure(store, web):
    """답을 한 칸도 못 읽어 빈 칸으로 저장된 옛 건. 형식 오류 상자를 없앴으므로 이 경고가 없으면 안내가 사라진다."""
    rid = received(store, Says("답할 수 없습니다"))["id"]
    store.rewrite(rid, flow.REVIEW, model_fields={}, routing={"queue": "검토", "reason": "이유"})
    Worker(store).recover()
    assert codes(store.get(rid)) == ["R1"] and store.get(rid)["model_fields"]["요약"] == "제목"
    assert all(WORDS["R1"] in p for p in screens(web, store.get(rid)))


def test_restart_reads_the_first_answer_not_the_human_edit(store):
    """등록에 실패한 건은 사람이 고친 값이 있어도 모델의 첫 제안으로 경고를 채운다."""
    rid = old_style(store, failed_final={"우선순위": "Major"}, **PLAIN | {"우선순위": "해당 없음"})
    Worker(store).recover()
    rec = store.get(rid)
    assert "R2" in codes(rec) and rec["final_fields"]["우선순위"] == "Major"


# ── 규칙 파일이 깨졌을 때 ────────────────────────────────────────

BROKEN = {   # 이름 → (읽는 함수, 파일, 바꾸는 방법, 화면에 나올 이유)
    "주입 섹션 없음": ("load_injection", V17_6_INJECTION, lambda t: t.split("[signal]")[0], "[signal] fields 가 없습니다"),
    "주입 칸 없음": ("load_injection", V17_6_INJECTION, lambda t: t.replace("markers = [", "marker = ["), "[signal] markers 가 없습니다"),
    "주입 낱말 없음": ("load_injection", V17_6_INJECTION, lambda t: t.replace('word = "등급"', 'words = "등급"'), "word 가 없는 낱말"),
    "칸 모순 코드 없음": ("load_conflict", V18_0A_CRITERIA, lambda t: t.split("[codes]")[0] + "[baseline]" + t.split("[baseline]")[1], "[codes] 코드가 없습니다"),
    "규칙 섹션 없음": ("load_rules", V17_1A_RULES, lambda t: t.replace("[r4]", "[r5]"), "[r4] words 가 없습니다"),
    "티켓 문구 문법": ("load_ticket", V17_7A_TICKET, lambda t: t + "\n[x", "규칙·문구 파일"),
    "파일 없음": ("load_rules", V17_1A_RULES, None, "No such file"),
    "경계 질문 없음": ("load_questions", V17_1A2_QUESTIONS, lambda t: t.split("[[questions]]")[0], "[[questions]] 가 없습니다"),
    "경계 질문 문구": ("load_questions", V17_1A2_QUESTIONS, lambda t: t.replace("확정 크래시", "확정 오류"), "기준서에 글자 그대로 없는 문구"),
    "경계 질문 파일 없음": ("load_questions", V17_1A2_QUESTIONS, None, "No such file"),
    # 표 자리가 틀리면 읽는 함수는 TypeError·AttributeError 를 낸다 (worker 설계 의도 11)
    "티켓 표가 목록": ("load_ticket", V17_7A_TICKET, lambda t: t.replace("[meta]", "[[meta]]"), f"{rel(V17_7A_TICKET)} 의 모양이 다릅니다 (TypeError: "),
    "규칙 표가 목록": ("load_rules", V17_1A_RULES, lambda t: t.replace("[meta]", "[[meta]]"), f"{rel(V17_1A_RULES)} 의 모양이 다릅니다 (TypeError: "),
    "칸 모순 표가 목록": ("load_conflict", V18_0A_CRITERIA, lambda t: t.replace("[meta]", "[[meta]]"), f"{rel(V18_0A_CRITERIA)} 의 모양이 다릅니다 (TypeError: "),
    "주입 낱말이 숫자": ("load_injection", V17_6_INJECTION, lambda t: t.replace('word = "등급"', "word = 1"), f"{rel(V17_6_INJECTION)} 의 모양이 다릅니다 (AttributeError: "),
    "경계 표가 목록": ("load_questions", V17_1A2_QUESTIONS, lambda t: t.replace("[ask]", "[[ask]]"), f"{rel(V17_1A2_QUESTIONS)} 의 모양이 다릅니다 (TypeError: "),
    "경계 질문이 목록이 아님": ("load_questions", V17_1A2_QUESTIONS, lambda t: t.split("[[questions]]")[0] + "[questions]\nkey = 1\n",
                       f"{rel(V17_1A2_QUESTIONS)} 의 모양이 다릅니다 (AttributeError: "),
}


@pytest.mark.parametrize("args", [[], ["--check"], ["--lan"]], ids=["평소", "check", "lan"])
@pytest.mark.parametrize("name", BROKEN)
def test_broken_rule_file_stops_before_anything_starts(tmp_path, monkeypatch, capsys, name, args):
    """깨진 파일이면 이유를 보이고 2로 끝낸다. BTS 확인·망 주소와 QR·서버 시작 중 어느 것도 하기 전이다 (cli 설계 의도 11)."""
    loader, source, change, reason = BROKEN[name]
    module = boundary if loader == "load_questions" else route
    path, load = tmp_path / "깨진.toml", getattr(module, loader)
    if change:
        text = source.read_text(encoding="utf-8")
        assert change(text) != text
        path.write_text(change(text), encoding="utf-8")
    monkeypatch.setattr(module, loader, lambda: load(path))
    monkeypatch.setenv("TRIAGE_BTS_MAPPING", str(config.MAPPING_PATH))
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "service.db")
    monkeypatch.setattr(config, "load_env", lambda: None)
    monkeypatch.setattr(cli, "run_setup", lambda: True)
    for thing in ("make_tracker", "lan_addresses", "in_use", "create_app"):
        monkeypatch.setattr(cli, thing, lambda *a, thing=thing, **k: pytest.fail(f"{thing} 까지 가면 안 된다"))
    assert cli.main(args) == 2
    out = capsys.readouterr().out
    assert "읽지 못해 시작하지 않습니다" in out and reason in out and "http://" not in out


def test_rule_file_is_read_without_starting_the_worker():
    """작업자를 만드는 것만으로는 스레드도 모델 접속도 없다. 그래서 --check 앞에서 만들어도 된다."""
    w = Worker(None, client_factory=lambda: pytest.fail("모델에 접속하면 안 된다"))
    assert w.thread is None and w.client is None and w.jobs.empty()
