"""v1.8 1-ab① 후보 분류기 — 무작위로 만든 아주 작은 모델로 학습·예측 경로만 본다(내려받기 없음).

선택 설치 묶음 classifier 가 없으면 건너뛴다. CI 에서는 돌지 않으므로 패키지를 설치한 뒤 ①-B 전에 이 PC 에서 돌린다(계획 §10).
"""

import copy

import pytest

torch = pytest.importorskip("torch")
pytest.importorskip("sklearn")
transformers = pytest.importorskip("transformers")
tokenizers = pytest.importorskip("tokenizers")

from triage_eval.evaluation import classifier as cl   # noqa: E402
from triage_eval.evaluation import classifier_models as cm   # noqa: E402

CRIT = copy.deepcopy(cl.load_criteria())
CRIT["candidates"]["encoder"] |= {"learning_rate": 5e-3, "epochs": 20}   # 작은 무작위 모델이 배울 수 있는 값(시험에서만)
CRIT["candidates"]["embedding"]["prefix"] = ""
WORDS = {"접속": ("네트워크", "등록(재현 대기)"), "글자": ("UI·텍스트", "개발 배정"), "광고": ("해당 없음", "폐기")}
ROWS = [{"id": f"{w}{n}", "group": f"{w}{n // 2}", "text": " ".join([w] * (n % 5 + 1)), "모듈": m, "처리": a}
        for w, (m, a) in WORDS.items() for n in range(20)]


def tokenizer():
    vocab = {w: i for i, w in enumerate(["[PAD]", "[UNK]", "[CLS]", "[SEP]", *WORDS])}
    tok = tokenizers.Tokenizer(tokenizers.models.WordLevel(vocab, unk_token="[UNK]"))
    tok.pre_tokenizer = tokenizers.pre_tokenizers.Whitespace()
    tok.post_processor = tokenizers.processors.TemplateProcessing(single="[CLS] $A [SEP]", special_tokens=[("[CLS]", 2), ("[SEP]", 3)])
    return transformers.PreTrainedTokenizerFast(tokenizer_object=tok, pad_token="[PAD]", unk_token="[UNK]", cls_token="[CLS]", sep_token="[SEP]")


def body():
    return transformers.BertModel(transformers.BertConfig(vocab_size=7, hidden_size=16, num_hidden_layers=1, num_attention_heads=2,
                                                          intermediate_size=32, max_position_embeddings=512))


def make(name):
    torch.manual_seed(0)
    return cm.MODELS[name](CRIT, tokenizer(), body)


def test_padding_follows_longest_text_in_batch():
    """512 로 채우지 않고 배치마다 가장 긴 글에 맞춘다. 긴 글은 상한에서 자른다."""
    texts = ["접속", "접속 접속 접속", "글자", "글자 글자"]
    assert [tuple(b["input_ids"].shape) for b in cm.batches(tokenizer(), texts, 2, 512)] == [(2, 5), (2, 4)]
    assert next(cm.batches(tokenizer(), ["접속 " * 900], 1, 512))["input_ids"].shape == (1, 512)


def test_padding_does_not_change_embedding():
    alone, together = make("embedding"), make("embedding")
    a, b = alone.encode(["접속"])[0], together.encode(["접속", "글자 글자 글자 글자"])[0]
    assert abs(a - b).max() < 1e-5


@pytest.mark.parametrize("name", cm.MODELS)
def test_candidate_learns_and_returns_all_classes(name):
    model = make(name)
    model.fit(ROWS, 1)
    got = model.proba(["접속 접속", "글자", "광고 광고 광고"])
    assert [(cl.top(p["모듈"], 1)[0], cl.top(p["처리"], 1)[0]) for p in got] == list(WORDS.values())
    for p in got:
        assert all(list(p[f]) == cl.CLASSES[f] and sum(p[f].values()) == pytest.approx(1, abs=1e-5) for f in cl.CLASSES)


@pytest.mark.parametrize("name", cm.MODELS)
def test_fit_starts_from_scratch(name):
    """앞 조각에서 배운 것이 다음 조각에 남으면 교차 검증이 새는 것이다."""
    torch.manual_seed(0)
    start = body().state_dict()

    def same_body():
        b = body()
        b.load_state_dict(start)
        return b
    model = cm.MODELS[name](CRIT, tokenizer(), same_body)
    model.fit(ROWS[::2], 1)
    first = model.proba(["접속 글자"])
    model.fit(ROWS[::-1], 1)
    model.fit(ROWS[::2], 1)
    assert model.proba(["접속 글자"])[0]["모듈"] == pytest.approx(first[0]["모듈"], abs=1e-6)


@pytest.mark.parametrize("seed", [1, 11, 21])
def test_real_split_keeps_groups_together(seed):
    rows = cl.train_rows(CRIT)
    pairs = cm.split(rows, 5, "처리", seed)
    assert cl.fold_problems(rows, pairs) == []
    assert all(sum(rows[i]["처리"] == "폐기" for i in te) for _, te in pairs)


def test_fit_and_predict_measures_one_by_one():
    probs, measured = cm.fit_and_predict(make("embedding"), ROWS, ["접속", "글자 글자", "접속 " * 900], CRIT)
    assert len(probs) == 3 and measured["잘린 글"] == 1 and set(measured["고른 C"]) == set(cl.CLASSES)


def test_changed_weights_are_refused(tmp_path, monkeypatch):
    path = tmp_path / "model.safetensors"
    path.write_bytes(b"other")
    monkeypatch.setattr(cm, "cached_file", lambda *a, **k: str(path))
    with pytest.raises(ValueError, match="가중치 해시"):
        cm.load("embedding", CRIT)
