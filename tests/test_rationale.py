"""(v1.8 1-c-3) 짧은 근거 규칙·확정 파일 검사·모델 응답 검사. 지어낸 글과 가짜 추출로만 돌고, 작성 때 쓴 .local 파일은 필요 없다."""

import copy
import re

import pytest

from triage_eval.config import V17_7A_TICKET, V18_RATIONALE
from triage_eval.evaluation import rationale as c
from triage_eval.triage import route

TPL = route.load_ticket(V17_7A_TICKET)
CASES = c.cases()
IT = {"title": "낚시터 오류", "body": "15초 뒤 매번 화면이 까매져요. 길드원도 그렇대요\n고쳐 주세요 10/10 (100%) 😀"}
N, X = "없음", "안 적힘"
R = lambda *v: dict(zip(c.SLOTS, v))   # noqa: E731


@pytest.mark.parametrize("v, bad", [
    ("화면이 까매져요", False), ("낚시터 오류", False), ("100%", False), ("없음", False), ("10/10", True), ("화면 까매짐", True),
    ("면이 까매져요", True), ("5초 뒤", True), ("00%", True), ("10", True), ("100", True), (". 길드원도", True), ("그렇대요\n고쳐", True),
    ("😀", True), ("안 적힘", True), ("", True), (" 매번", True), ("15초 뒤 매번 화면이 까매져요. 길드", True)])
def test_piece(v, bad):
    assert bool(c.piece_errors("현상", v, IT)) == bad


Q = {"title": "저장 오류", "body": "설정에서 '저장' 버튼이 안 눌림. '저장'이 눌림 표시도 없음 '7일차' 보상"}


@pytest.mark.parametrize("v, bad", [("'저장' 버튼이 안 눌림", False), ("'저장'이 눌림", False), ("'7일차' 보상", False), ("저장' 버튼이", False),
                                    ("'이 눌림", True), ("' 버튼이 안 눌림", True), ("'장' 버튼이", True), ("장' 버튼이", True), ("'", True)])
def test_piece_with_quote(v, bad):
    assert bool(c.piece_errors("현상", v, Q)) == bad


@pytest.mark.parametrize("a, b, want", [
    ("매번 화면이 까매져요", "화면이 까매져요", "매번 화면이 까매져요"), ("매번", "길드원도", None), (N, "매번", None), (N, N, N),
    ("뒤 매번 화면이", "화면이 까매져요", None), ("매번 화면이", "화면이 까매져요", "화면이 까매져요"),
    ("매번 화면이", "화면이 까매", "매번 화면이"), ("15초 뒤 매번", "매번 화면이 까매져요", None), ("낚시터", "오류", None)])
def test_merge(a, b, want):
    assert c.merge("현상", a, b, IT)[0] == want and c.merge("현상", b, a, IT)[0] == want


def test_same_word_in_other_place_is_not_agreement():
    assert c.merge("현상", "튕겨요 그리고", "또 튕겨요", {"title": "가", "body": "튕겨요 그리고 또 튕겨요"})[0] is None


def case(kind, freq, multi=False):
    return {"labels": {"분류": [kind], "발생 빈도": [freq]}, "pair": {"axis": "⑤ 접속", "side": "여러 유저" if multi else "1인"}}


@pytest.mark.parametrize("r, k, slots", [
    (R(N, N, X, X), case("결함", "미기재"), {"현상"}), (R(N, N, X, X), case("중복 의심", "항상"), {"현상", "재현"}),
    (R("가", "나", X, X), case("무관", "해당 없음"), {"현상", "요구"}), (R(N, N, X, X), case("문의·건의", "해당 없음"), {"요구"}),
    (R(N, N, X, X), case("개선 제안", "해당 없음"), {"요구"}), (R("가", N, X, "다"), case("결함", "미기재"), {"재현"}),
    (R("가", N, X, X), case("결함", "1회"), {"재현"}), (R("가", N, X, X), case("결함", "미기재", True), {"범위"}),
    (R("가", N, X, "다"), case("결함", "간헐적"), set()), (R("가", N, X, "재접속해도 그대로"), case("결함", "1회"), {"재현"}),
    (R("가", N, X, "최초 1회"), case("결함", "1회"), set()), (R("가", N, X, "11회"), case("결함", "1회"), {"재현"}),
    (R(N, "나", "다들", X), case("문의·건의", "해당 없음"), {"범위"}), (R(N, N, X, X), case("무관", "해당 없음"), set())])
def test_label(r, k, slots):
    assert {s for s, _ in c.label_errors(r, k)} == slots


def test_only_empty_once_slot_can_be_waived():
    """설계 의도 8 — 재현을 채웠는데 한 번이라는 말이 없으면 사람 확인으로도 풀리지 않는다."""
    empty = c.label_errors(R("가", N, X, X), case("결함", "1회"))
    filled = c.label_errors(R("가", N, X, "재접속해도 그대로"), case("결함", "1회"))
    assert [m for _, m in empty] == [c.ONCE_EMPTY] and len(filled) == 1 and filled[0][1] != c.ONCE_EMPTY


def test_known_issue_text_is_not_a_source():
    """설계 의도 2 — 등록 이슈 목록에서 따온 조각은 막는다."""
    n = 0
    for x in CASES.values():
        for k in x["input"]["context"]["known_issues"]:
            w = re.sub(r"^\[[^\]]*\]\s*", "", k)[:12].strip()
            if w and w != N and not c.FORBIDDEN & set(w) and not c.in_source(w, x["input"]):
                n += 1
                assert "원문에 없음" in c.piece_errors("현상", w, x["input"])
    assert n > 100


def test_answer_and_hallucination():
    x = CASES["T001"]
    assert c.answer_errors(R(N, N, X, X), x, TPL) == []
    assert any("hallucinated_rule" in e for e in c.answer_errors(R("갤럭시 S99", N, X, X), x, TPL))
    assert any("R7" in e for e in c.answer_errors(R("😀", N, X, X), x, TPL))


# ---- 확정 파일 ----

DATA = c.read(V18_RATIONALE)


def test_confirmed_file_has_no_violation():
    """커밋된 540건 전수 — 지문·번호·원문 조각(검사 7)·라벨·형식·날조."""
    bad, note = c.check_confirmed(DATA, CASES)
    assert bad == [] and note == {"건수": 540, "칸": 2160, "1회이고 재현이 빈 글(사람이 확인함)": 37}
    assert c.main(["check"]) == 0


def once_filled():
    """발생 빈도 1회이고 재현이 채워진 글, 그리고 그 글 안의 횟수와 상관없는 조각(= 현상 칸)."""
    return next(x for x in DATA["items"] if CASES[x["id"]]["labels"]["발생 빈도"] == ["1회"] and x["재현"] != X and not c.ONCE.search(x["현상"]))


@pytest.mark.parametrize("change, why", [
    (lambda d: d["source_sha256"].update({"v18_학습_보강240건.json": "0" * 64}), "source_sha256"),
    (lambda d: d["items"].pop(), "번호가"), (lambda d: d["items"].append(d["items"][0]), "번호가"),
    (lambda d: d["items"].insert(0, d["items"].pop(1)), "번호가"),
    (lambda d: d["items"][0].update(현상="원문에 없는 말"), "현상 원문에 없음"),
    (lambda d: d["items"][0].update(메모="x"), "칸 이름이 다름"),
    (lambda d: d["items"][0].update(현상=N), "결함·중복 의심인데 현상 없음"),
    (lambda d: next(x for x in d["items"] if x["id"] == once_filled()["id"]).update(재현=once_filled()["현상"]), "한 번이라는 말이 없는 조각")])
def test_confirmed_file_violations_are_caught(change, why):
    d = copy.deepcopy(DATA)
    change(d)
    assert any(why in m for _, m in c.check_confirmed(d, CASES)[0])


def test_check_returns_failure_code(monkeypatch):
    d = copy.deepcopy(DATA)
    d["items"][0]["현상"] = "원문에 없는 말"
    real = c.read
    monkeypatch.setattr(c, "read", lambda p: d if p == V18_RATIONALE else real(p))
    assert c.main(["check"]) == 1


# ---- 모델 응답 ----

def answer(summary):
    return f"[요약]: {summary}\n" + c.full_answer(R(N, N, X, X), CASES["T001"], TPL).split("\n", 1)[1]


@pytest.mark.parametrize("summary, form, out", [
    ("현상=화면이 까매져요; 요구=없음; 범위=길드원도; 재현=매번", True, []),
    ("현상=면이 까매져요; 요구=없음; 범위=안 적힘; 재현=안 적힘", True, []),            # 낱말 중간은 응답에서는 묻지 않는다
    ("현상=서버 장애; 요구=없음; 범위=안 적힘; 재현=세 번", True, ["현상", "재현"]),
    ("현상=없음; 요구=안 적힘; 범위=안 적힘; 재현=안 적힘", False, ["요구"]),            # 다른 칸의 고정 낱말
    ("현상=15초 뒤 매번 화면이 까매져요. 길드원도; 요구=없음; 범위=안 적힘; 재현=안 적힘", False, []),   # 20자 초과
    ("현상=; 요구=없음; 범위=안 적힘; 재현=안 적힘", False, []),
    ("현상=없음; 범위=안 적힘; 요구=없음; 재현=안 적힘", False, []), ("현상=없음, 요구=없음, 범위=안 적힘, 재현=안 적힘", False, []),
    ("낚시터 화면이 까매지는 오류", False, [])])
def test_response_check(summary, form, out):
    assert c.response_check(answer(summary), {"input": IT}) == {"형식": form, "원문에 없는 조각": out}


def test_response_check_accepts_training_answers():
    """학습 정답은 응답 검사도 모두 통과한다 — 학습 형식과 판정 형식이 갈라지지 않게."""
    for x in DATA["items"]:
        k = CASES[x["id"]]
        assert c.response_check(c.full_answer(x, k, TPL), k) == {"형식": True, "원문에 없는 조각": []}


# ---- 작성 도구의 흐름 (가짜 추출) ----

KEYS = {"items": [{"id": f"E{n:03}", "item_id": i, "batch": f"{(n - 1) // 30 + 1:02}"} for n, i in enumerate(CASES, start=1)]}


def fake(monkeypatch, b_change=None):
    """원문 첫 낱말을 따온 가짜 추출. 라벨 규칙은 라벨을 보고 맞춘다(도구 흐름만 시험)."""
    out, store = {}, {"v18_근거추출_번호표": KEYS}
    for k in KEYS["items"]:
        x = CASES[k["item_id"]]
        kind, freq = x["labels"]["분류"][0], x["labels"]["발생 빈도"][0]
        w = next((t for t in re.findall(r"[가-힣]{2,20}", x["input"]["body"]) if not c.piece_errors("현상", t, x["input"])), None)
        out[k["id"]] = R(N if freq == "해당 없음" else w, w if kind in ("문의·건의", "개선 제안") else N, w if c.multi_user(x) else X,
                         "" if freq == "1회" else w if freq in ("항상", "간헐적") else X)
    for side in "가나":
        o = copy.deepcopy(out)
        if side == "나" and b_change:
            b_change(o)
        for b in {k["batch"] for k in KEYS["items"]}:
            store[f"v18_근거추출_{side}_{b}"] = {"items": [{"id": k["id"], **o[k["id"]]} for k in KEYS["items"] if k["batch"] == b]}
    monkeypatch.setattr(c, "read_local", lambda n: store[n])
    monkeypatch.setattr(c, "write_local", store.__setitem__)
    return store


def test_flow(monkeypatch, capsys):
    label = lambda k: CASES[k["item_id"]]["labels"]   # noqa: E731
    split = next(k["id"] for k in KEYS["items"] if label(k)["분류"][0] == "결함" and label(k)["발생 빈도"][0] == "항상"
                 and not c.multi_user(CASES[k["item_id"]]))
    s = fake(monkeypatch, lambda o: o[split].update(현상="원문에 없는 말"))
    assert c.compare()
    asked = s["v18_근거_갈린칸"]["items"]
    assert [(x["id"], x["slot"]) for x in asked if x["가"]] == [(split, "현상")]
    once = {x["id"]: {"재현": X} for x in asked if not x["가"]}
    assert len(once) == 66
    picked = s["v18_근거_품질표본60건"]["items"]
    assert len(picked) == 60 and split not in {x["id"] for x in picked} and sum(int(x["item_id"][1:]) <= 300 for x in picked) == 33
    mark = {x["id"]: dict.fromkeys(c.SLOTS, True) for x in picked}
    s |= {"v18_근거_품질표본60건_확인": {"items": mark}, "v18_근거_사람결정": {"items": dict(once)}, "v18_근거_추가수정": {"items": []}}
    assert not c.final() and "미달" in capsys.readouterr().out                      # 갈린 칸 하나가 빠짐
    assert c.main(["final"]) == 1                                                  # 미달이면 실패 코드
    good = {**once, split: {"현상": next(x["가"] for x in asked if x["id"] == split)}}
    s["v18_근거_사람결정"] = {"items": good}
    assert c.final() and "합격" in capsys.readouterr().out and c.main(["final"]) == 0

    first = next(iter(once))                                                       # 설계 의도 8 — 사람이 정해도 막는 1회
    word = next(x["slots"]["현상"] for x in s["v18_근거_자동채택"]["items"] if x["id"] == first)
    s["v18_근거_사람결정"] = {"items": {**good, first: {"재현": word}}}
    assert not c.final() and "한 번이라는 말이 없는 조각" in capsys.readouterr().out
    s["v18_근거_사람결정"] = {"items": good}

    keep = s["v18_근거_자동채택"]["items"]
    s["v18_근거_자동채택"] = {"items": keep[:440]}
    with pytest.raises(SystemExit, match="추출 결과와 다릅니다"):
        c.final()
    s["v18_근거_자동채택"] = {"items": keep}
    for extra in ({picked[0]["id"]: {"요구": N}}, {"E999": {"현상": N}}):              # 맞다고 표시한 칸·없는 번호
        s["v18_근거_사람결정"] = {"items": {**good, **extra}}
        with pytest.raises(SystemExit, match="사람 결정이 있습니다"):
            c.final()
    s["v18_근거_사람결정"] = {"items": good}

    free = next(x for x in keep if len(x["slots"]) == 4 and x["id"] not in mark and x["slots"]["범위"] == X
                and CASES[x["item_id"]]["labels"]["발생 빈도"][0] == "미기재")
    g = {"id": free["id"], "slot": "범위", "before": X, "after": free["slots"]["현상"], "why": "시험"}
    s["v18_근거_추가수정"] = {"items": [g]}
    assert c.final() and "고친 칸 1" in capsys.readouterr().out
    s["v18_근거_추가수정"] = {"items": [{**g, "after": "원문에 없는 말"}]}
    assert not c.final()
    for rows in ([{**g, "before": "다른 값"}], [{**g, "why": " "}], [{**g, "after": X}], [{**g, "id": "E999"}],
                 [{**g, "id": picked[0]["id"]}], [{**g, "id": split, "slot": "현상"}], [g, g]):
        s["v18_근거_추가수정"] = {"items": rows}
        with pytest.raises(SystemExit, match="추가 수정을 받을 수 없습니다"):
            c.final()
    s["v18_근거_추가수정"] = {"items": []}
    capsys.readouterr()
    for x in picked[:13]:
        mark[x["id"]] = {**mark[x["id"]], "현상": False}
    assert not c.final() and "227/240" in capsys.readouterr().out


def test_missing_extraction_stops(monkeypatch):
    s = fake(monkeypatch)
    s["v18_근거추출_나_05"]["items"].pop()
    with pytest.raises(SystemExit, match="묶음 05"):
        c.compare()


def test_split_phenomenon_pulls_dependents():
    x, r = CASES["T218"], R(N, N, X, X)
    ok, ask = c.decide(r, r, x["input"], x, TPL)
    assert set(ask) == {"현상", "범위", "재현"} and set(ok) == {"요구"}
