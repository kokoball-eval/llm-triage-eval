"""v1.8 1-ab① — 분류기 후보 선택과 판정 (보고서/v1.8_1-ab1_계획.md). 모델 패키지 없이 가짜 후보로 본다."""

import copy
import json

import pytest

from triage_eval.config import V18_1AB1_CRITERIA
from triage_eval.evaluation import classifier as cl

CRIT = cl.load_criteria()
ROWS = cl.train_rows(CRIT)
DEV = {i["id"]: i for i in cl.load_items(CRIT, "dev")}
AUTO = cl.auto_answers(CRIT, DEV)
NEED = CRIT["judge"]["item_ok_min"]


def one_hot(**answer):
    return {f: {c: float(c == answer[f]) for c in cl.CLASSES[f]} for f in cl.CLASSES}


def gold_predictions():
    """개발용 첫 정답을 그대로 답하는 예측. 모듈 정답이 빈 문항(무관한 글)은 '해당 없음'."""
    first = lambda i, f: (i["labels"][f] or [cl.NO_MODULE])[0]   # noqa: E731
    return [cl.prediction(k, one_hot(모듈=first(i, "모듈"), 처리=first(i, "처리")), 3) for k, i in DEV.items()]


# ── 기준 파일과 데이터 ─────────────────────────────────
@pytest.mark.parametrize("old, new, message", [
    ("folds = 5", "folds = 5\nfold = 5", "모르는 키 'fold'"),
    ("encoder_module_margin_min_pp = 0.0", "", "encoder_module_margin_min_pp 가 없습니다"),
    ('train_sha256 = "3c12', 'train_sha256 = "0000', "해시가 기준 파일과 다릅니다"),
    ('[judge.next."처리"]', '[judge.next."분류"]', "judge.next.처리"),
])
def test_criteria_rejects_mistakes(tmp_path, old, new, message):
    text = V18_1AB1_CRITERIA.read_text(encoding="utf-8")
    assert old in text
    path = tmp_path / "c.toml"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        cl.load_criteria(path)


def test_train_labels_have_one_value():
    """계획 §3.1 — 300건 모두 모듈·처리 값이 하나다."""
    assert len(ROWS) == 300 and all(r[f] in cl.CLASSES[f] for r in ROWS for f in cl.CLASSES)


def test_train_rows_stop_on_multiple_labels(monkeypatch):
    items = copy.deepcopy(cl.load_items(CRIT, "train"))
    items[0]["labels"]["모듈"].append("네트워크")
    monkeypatch.setattr(cl, "load_items", lambda *_: items)
    with pytest.raises(ValueError, match="값이 하나가 아니거나"):
        cl.train_rows(CRIT)


@pytest.mark.parametrize("item_id, source", [("A01", "board"), ("B01", "reporter")])
def test_text_starts_with_source_and_skips_known_issues(item_id, source):
    """QA 이슈(트랙 B)에는 게시판이 없다. 출처가 빈 줄이 되면 분류기만 출처를 모르게 된다."""
    item = DEV[item_id]
    text = cl.text_of(item, CRIT)
    assert text.split("\n")[:2] == [item["input"][source], item["input"]["title"]]
    assert not any(k in text for k in item["input"]["context"]["known_issues"])
    with pytest.raises(ValueError, match="출처"):
        cl.text_of({"id": "x", "input": {"title": "제목", "body": "본문"}}, CRIT)


# ── 1단계 ─────────────────────────────────────────────
def group_split(rows, folds, _stratify, seed):
    groups = sorted({r["group"] for r in rows})
    fold = {g: (n + seed) % folds for n, g in enumerate(groups)}
    return [([i for i, r in enumerate(rows) if fold[r["group"]] != k], [i for i, r in enumerate(rows) if fold[r["group"]] == k])
            for k in range(folds)]


class Oracle:
    """글을 보면 정답을 아는 가짜 후보. 평가할 글을 학습에서 봤으면 실패한다."""

    def __init__(self, wrong_module=0):
        self.answers, self.wrong = {r["text"]: r for r in ROWS}, {r["text"] for r in ROWS[:wrong_module]}

    def fit(self, rows, seed):
        self.trained = {r["id"] for r in rows}

    def proba(self, texts):
        assert not self.trained & {self.answers[t]["id"] for t in texts}
        return [one_hot(모듈="플랫폼 호환성" if t in self.wrong else self.answers[t]["모듈"], 처리=self.answers[t]["처리"]) for t in texts]


def test_cross_validation_scores_every_item_once_per_split():
    got = cl.cross_validate(Oracle(wrong_module=9), ROWS, CRIT, group_split)
    assert got["n"] == 900 and got["ok"] == {"모듈": 900 - 27, "처리": 900}
    assert got["정답률 %"] == {"모듈": 97.0, "처리": 100.0, "평균": 98.5}
    assert [len(r["predictions"]) for r in got["runs"]] == [300] * 3


def test_split_group_is_refused():
    """조건 하나만 다른 쌍이 학습과 평가로 갈라지면 멈춘다."""
    by_item = lambda rows, folds, _s, _seed: [([i for i in range(len(rows)) if i % folds != k], list(range(k, len(rows), folds)))   # noqa: E731
                                              for k in range(folds)]
    with pytest.raises(ValueError, match="묶음이 나뉨"):
        cl.cross_validate(Oracle(), ROWS, CRIT, by_item)
    assert cl.fold_problems(ROWS, group_split(ROWS, 5, "", 1)[:4]) == ["모든 건이 한 번씩 평가되지 않음"]


@pytest.mark.parametrize("module, action, selected", [
    (600 + 27, 600 + 27, "encoder"),       # 평균 +3.0%p 정확히, 모듈도 높음
    (600, 600 + 54, "encoder"),            # 평균 +3.0%p, 모듈은 같음
    (599, 600 + 60, "embedding"),          # 평균은 충분하지만 모듈이 1건 낮음
    (600 + 27, 600 + 26, "embedding"),     # 평균이 1건 모자람
])
def test_encoder_needs_mean_margin_and_module_not_lower(module, action, selected):
    a = {"ok": {"모듈": 600, "처리": 600}, "n": 900}
    assert cl.choose(a, {"ok": {"모듈": module, "처리": action}, "n": 900}, CRIT)["selected"] == selected


# ── 2단계 ─────────────────────────────────────────────
def test_prediction_keeps_top3_and_all_probabilities():
    probs = {"모듈": {c: (n + 1) / 66 for n, c in enumerate(cl.CLASSES["모듈"])}, "처리": one_hot(모듈="", 처리="폐기")["처리"]}
    got = cl.prediction("A01", probs, 3)
    assert got["모듈"]["pred"] == "해당 없음" and got["모듈"]["top3"] == ["해당 없음", "보안·어뷰징", "플랫폼 호환성"]
    assert set(got["모듈"]["proba"]) == set(cl.CLASSES["모듈"]) and set(got["처리"]["proba"]) == set(cl.CLASSES["처리"])
    assert got["처리"]["pred"] == "폐기" and "top3" not in got["처리"]


def test_baseline_recount_matches_criteria():
    assert cl.baseline_problems(AUTO, CRIT) == []
    changed = copy.deepcopy(CRIT)
    changed["baseline"]["field"]["모듈"]["item_ok"] = 65
    assert cl.baseline_problems(AUTO, changed) == ["모듈 item_ok: 66 (기준 65)"]


@pytest.mark.parametrize("field", cl.CLASSES)
def test_same_answers_give_zero_gain(field):
    """설계 의도 3 — LLM 과 똑같이 답한 후보의 순증은 어느 규칙으로 세도 0."""
    got = cl.gain(AUTO, field, NEED, lambda _i, _value, ok: ok)
    assert got["순증"] == got["과반 규칙 순증(기록)"] == 0 and not got["새로 맞힌 문항"] and not got["새로 틀린 문항"]


def test_judge_with_perfect_classifier():
    """다 맞혀도 처리 칸은 안전 규칙을 지키면 순증이 0 이다(계획 §1)."""
    got = cl.judge(gold_predictions(), CRIT)
    assert got["모듈"]["순증"] == 12 and got["모듈"]["다음"] == "1-ab② 직접 교체 실험" and "D6-055" not in got["모듈"]["새로 맞힌 문항"]
    assert got["처리"]["순증"] == 13 and "직접 교체하지 않음" in got["처리"]["다음"]
    assert got["처리"]["안전 규칙 적용 순증(기록)"] == 0 and got["처리"]["나머지 네 값 문항의 순증(기록)"] == 0
    drop = got["처리"]["폐기(기록)"]
    assert drop["비교 문항"]["맞힌 문항"] == drop["비교 문항"]["정답 문항"] == 19 and drop["개발용 전체"]["정답 문항"] == 28
    assert drop["비교 문항"]["분류별 맞힘/정답"]["중복 의심"].split("/")[0] != "0"


def test_judge_separates_defects_thrown_away():
    """모두 폐기로 답하면 결함을 폐기한 문항이 따로 드러난다(X-2 위험)."""
    rows = [cl.prediction(k, one_hot(모듈="네트워크", 처리="폐기"), 3) for k in DEV]
    got = cl.judge(rows, CRIT)
    assert not got["모듈"]["ok"] and got["모듈"]["다음"] == "1-ab② Top-3 조건부 재질의" and got["처리"]["다음"] == "쓰지 않음"
    drop = got["처리"]["폐기(기록)"]["비교 문항"]
    assert "D6-115" in drop["그중 결함"] and all(DEV[i]["labels"]["분류"][0] == "결함" for i in drop["그중 결함"])
    assert got["처리"]["안전 규칙 적용 순증(기록)"] == 0


def test_allowed_other_answer_is_not_a_miss():
    """첫 정답이 긴급이어도 허용된 다른 답을 고르면 놓친 문항이 아니다."""
    items = {"가": {"labels": {"분류": ["결함"], "처리": ["긴급 사인 요청", "등록(재현 대기)"]}}, "나": {"labels": {"분류": ["결함"], "처리": ["긴급 사인 요청"]}}}
    got = cl.special("긴급 사인 요청", items, items, dict.fromkeys(items, {"처리": {"pred": "등록(재현 대기)"}}))
    assert got["다른 허용 답을 고른 문항"] == ["가"] and got["놓친 문항"] == ["나"]


def test_judge_refuses_missing_prediction():
    with pytest.raises(ValueError, match="하나씩 맞지 않음"):
        cl.judge(gold_predictions()[1:], CRIT)


def test_outside_top3_counts_both_meanings():
    """두 개 적은 답이 Top-3 와 하나만 겹치면 '하나라도 밖'에만 걸린다."""
    top = {"모듈": {"top3": ["UI·텍스트", "네트워크", "결제·재화"]}}
    auto = {"가": [{"모듈": ("UI·텍스트/콘텐츠 진행", False)}] * 2, "나": [{"모듈": ("콘텐츠 진행", False)}],
            "다": [{"모듈": ("콘텐츠 진행", True)}], "라": [{"모듈": ("네트워크", True)}]}
    got = cl.outside_top3(auto, dict.fromkeys(auto, top))
    assert got["하나라도 밖"]["문항"] == ["가", "나"] and got["하나도 안 겹침"]["문항"] == ["나"]
    assert got["하나라도 밖"]["오답 응답"] == 3 and got["하나도 안 겹침"]["오답 응답"] == 1
    assert {v["항상 맞은 문항 중"] for v in got.values()} == {"1/2"} and {v["정답 응답(불필요한 재질의)"] for v in got.values()} == {1}


# ── 명령 순서 (설계 의도 2) ─────────────────────────────
@pytest.fixture
def out_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(cl, "V18_1AB1_DIR", tmp_path)
    return tmp_path


def test_select_needs_committed_criteria(out_dir, monkeypatch, capsys):
    monkeypatch.setattr(cl, "committed", lambda _: False)
    assert cl.main(["select"]) == 2 and "커밋되지 않음" in capsys.readouterr().out


def test_predict_needs_committed_choice_and_runs_once(out_dir, monkeypatch, capsys):
    monkeypatch.setattr(cl, "committed", lambda f: f.name != "후보_선택.json")
    (out_dir / "후보_선택.json").write_text("{}", encoding="utf-8")
    assert cl.main(["predict"]) == 2 and "후보_선택.json" in capsys.readouterr().out
    monkeypatch.setattr(cl, "committed", lambda _: True)
    (out_dir / "후보_선택.json").write_text('{"criteria": {"sha256": "다른 값"}}', encoding="utf-8")
    assert cl.main(["predict"]) == 2 and "기준 파일이 바뀌었습니다" in capsys.readouterr().out
    (out_dir / "예측_개발용200.json").write_text("{}", encoding="utf-8")
    assert cl.main(["predict"]) == 2 and "이미 실행함" in capsys.readouterr().out


@pytest.mark.parametrize("name", ["v1.8_1-ab1_계획.md", "v1.8_1-ab1_기준.toml", "classifier.py", "classifier_models.py"])
def test_every_frozen_file_must_be_committed(out_dir, monkeypatch, capsys, name):
    monkeypatch.setattr(cl, "committed", lambda f: f.name != name)
    assert cl.main(["select"]) == 2 and name in capsys.readouterr().out


def test_new_baseline_file_cannot_move_the_bar(out_dir, monkeypatch, capsys):
    """계획 §7 — 새 기준선 파일에서 합격선을 바꾸면 판정하지 않는다."""
    monkeypatch.setattr(cl, "committed", lambda _: True)
    (out_dir / "예측_개발용200.json").write_text("{}", encoding="utf-8")
    path = out_dir / "새_기준.toml"
    path.write_text(V18_1AB1_CRITERIA.read_text(encoding="utf-8").replace("net_gain_items_min = 5", "net_gain_items_min = 1"), encoding="utf-8")
    assert cl.main(["judge", "--criteria", str(path)]) == 2 and "바꿀 수 있습니다: judge" in capsys.readouterr().out


def test_judge_command_runs_without_model_packages(out_dir, monkeypatch, capsys):
    monkeypatch.setattr(cl, "committed", lambda _: True)
    (out_dir / "예측_개발용200.json").write_text(
        json.dumps({"candidate": "embedding", "predictions": gold_predictions()}, ensure_ascii=False), encoding="utf-8")
    assert cl.main(["judge"]) == 0 and "모듈: 순증 +12" in capsys.readouterr().out
    saved = json.loads(next(out_dir.glob("판정_*.json")).read_text(encoding="utf-8"))
    assert saved["result"]["모듈"]["ok"] and saved["candidate"] == "embedding"


def test_committed_reads_git(tmp_path):
    assert not cl.committed(cl.ROOT / "기준" / "없는_파일.toml")
