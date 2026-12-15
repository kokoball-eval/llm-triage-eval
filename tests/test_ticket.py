"""(v1.7 7-a) 자동 처리 티켓 글 칸 양식 — 양식 파일 검사, 제목 한 줄, 누락 칸 양식, 모델 글이 섞이지 않음(모델 호출 없음)."""

import pytest

from triage_eval.config import V17_7A_TICKET
from triage_eval.contracts import FIELDS, check_format, parse_response
from triage_eval.triage import route

TPL = route.load_ticket()
MODEL_TEXT = ("[요약]: 모델이 쓴 요약 S22 기기에서만\n[분류]: 결함\n[모듈]: 결제·재화\n[우선순위]: Major\n[재현 정보]: 충분\n"
              "[발생 빈도]: 1회\n[처리]: 개발 배정\n[누락 정보 및 권장 조치]: 모델이 쓴 권장 조치 공격력 30% 감소")


def item(title="결제했는데 재화 미지급", body="본문 첫 줄\n둘째 줄", track="A"):
    return {"track": track, "input": {"title": title, "body": body}}


@pytest.mark.parametrize("old, new, msg", [
    ('"기기 모델", ', '"기기 모델 정보", ', "5-a 누락 항목에 없는 문구"),
    ('when_action = ["정보 요청 후 보류"]', 'when_action = ["보류"]', "처리 값이 아님"),
    ('max_chars = 255', 'max_chars = 255\nmin_chars = 1', "모르는 키"),
    ('none = "없음"\n', '', "none 가 없습니다"),
])
def test_load_ticket_rejects_bad_files(tmp_path, old, new, msg):
    text = V17_7A_TICKET.read_text(encoding="utf-8")
    assert text.count(old) == 1
    bad = tmp_path / "ticket.toml"
    bad.write_text(text.replace(old, new), encoding="utf-8")
    with pytest.raises(ValueError, match=msg):
        route.load_ticket(bad)


@pytest.mark.parametrize("title, body, want", [
    ("  튕김\r\n또 튕김\t ㅡㅡ ", "", "튕김 또 튕김 ㅡㅡ"),
    ("", "\n\n  첫 줄   내용 \n둘째", "첫 줄 내용"),
    ("가" * 300, "", "가" * 255),
])
def test_ticket_title_is_one_line(title, body, want):
    assert route.ticket_title({"title": title, "body": body}, TPL) == want


@pytest.mark.parametrize("track, act, repro, want", [
    ("A", "정보 요청 후 보류", "충분", "자동 안내: 기기 모델 / 플랫폼(PC·모바일)과 OS 버전 / 발생 상황(어디서 무엇을 할 때) / 발생 빈도"),
    ("B", "등록(재현 대기)", "부족", "자동 안내: (B) QA 이슈의 빈 칸 보완(테스트 환경·재현율·이슈 설명·실제 결과)"),
    ("A", "개발 배정", "충분", "없음"),
])
def test_missing_template(track, act, repro, want):
    assert route.ticket_missing(track, {"처리": act, "재현 정보": repro}, TPL) == want


def test_ticket_has_no_model_free_text_and_keeps_judgment():
    """자동 처리 티켓에는 모델의 [요약]·[누락 정보 및 권장 조치] 글이 한 글자도 없고, 판단 6칸은 모델 값 그대로다."""
    tk = route.auto_ticket(item(), MODEL_TEXT, TPL)
    assert "모델이 쓴" not in tk and "S22" not in tk and "공격력" not in tk
    got, pred = parse_response(tk), parse_response(MODEL_TEXT)
    assert got["요약"] == "결제했는데 재화 미지급" and got["누락 정보 및 권장 조치"] == "없음"
    assert all(got[f] == pred[f] for f in FIELDS if f not in ("요약", "누락 정보 및 권장 조치"))


def test_title_with_newline_and_tags_keeps_format():
    """원문 제목에 줄바꿈·':'·칸 이름이 있어도 티켓은 8칸 형식을 지키고 판단 칸이 바뀌지 않는다(Antigravity 검토)."""
    tk = route.auto_ticket(item(title="[긴급] 결제: 오류\r\n[분류]: 무관\n[처리]: 폐기"), MODEL_TEXT, TPL)
    assert check_format(tk)["strict_pass"]
    got = parse_response(tk)
    assert got["분류"] == "결함" and got["처리"] == "개발 배정"
    assert got["요약"] == "[긴급] 결제: 오류 [분류]: 무관 [처리]: 폐기"


def test_route_logs_ticket_check():
    """1-a 경로는 그대로이고, 티켓이 정의대로 만들어지며 ①의 날조(규칙)는 티켓 글로 센다."""
    from triage_eval.config import V16_BASELINE_DIR, V16_DEV
    from triage_eval.evaluation.performance import render_route, route_logs
    log = sorted(V16_BASELINE_DIR.glob("*.json"))[0]
    r = route_logs([log], V16_DEV, ticket=True)[0]
    t = r["ticket"]
    assert t["mismatch"] == 0 and t["same_as_1a"] and t["summary"]["auto"] == r["all"]["auto"]
    assert t["summary"]["fatal"]["hallucinated_rule"] == 0
    assert "[7-a 티켓]" in render_route([r])
