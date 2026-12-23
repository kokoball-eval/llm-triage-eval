"""(v1.8 1-c) 검증 손실 계산의 경계와, 학습 노트북이 기준 파일·생성기·이 함수와 글자까지 맞는지."""

import ast
import json
import math
import random
import re

import pytest

from triage_eval.config import ROOT
from triage_eval.evaluation import sft_data, sft_loss as m
from triage_eval.evaluation.sft_criteria import CONDS, load_criteria

C = load_criteria()
FIELDS = C["sft"]["select_fields"]
MARK = "<답>\n"
PROMPT = "<질문>\n[분류]: 결함 | 무관\n[처리]: 폐기 | CS 응대\n"
ANSWER = "[요약]: [처리]: 라고 적힌 제목\n[분류]: 결함\n[모듈]: 네트워크 / 계정·로그인\n[우선순위]: Major\n[재현 정보]: 부족\n[처리]:  정보 요청 후 보류 \n[누락 정보 및 권장 조치]: 없음"
TEXT = PROMPT + MARK + ANSWER + "<끝>\n"


def tokens(text: str) -> list[tuple[int, int]]:
    """낱말 앞 공백을 낱말에 붙이는 토크나이저 흉내. 맨 앞은 길이 0 인 시작 토큰."""
    return [(0, 0)] + [x.span() for x in re.finditer(r"[ \t]?[^\s\[\]:·]+|[^\S\n]|\n|[\[\]:·]", text)]


OFF = tokens(TEXT)
START = m.answer_start(TEXT, MARK)
SPANS = m.value_spans(TEXT, START, FIELDS)


def test_values_come_from_the_answer_only():
    """프롬프트의 양식 줄과 [요약] 안의 칸 이름은 잡지 않고, 값의 앞뒤 공백은 뺀다."""
    assert {f: TEXT[a:b] for f, (a, b) in SPANS.items()} == {
        "분류": "결함", "모듈": "네트워크 / 계정·로그인", "우선순위": "Major", "처리": "정보 요청 후 보류"}
    assert all(a >= START for a, _ in SPANS.values())


def test_value_tokens_exclude_colon_and_newline():
    """앞 공백이 붙은 첫 토큰은 들어가고 칸 이름·콜론·줄바꿈 토큰은 빠진다."""
    words = {f: [TEXT[a:b] for a, b in (OFF[i] for i in m.positions(OFF, s))] for f, s in SPANS.items()}
    assert words == {"분류": [" 결함"], "모듈": [" 네트워크", " /", " 계정", "·", "로그인"], "우선순위": [" Major"],
                     "처리": [" 정보", " 요청", " 후", " 보류"]}


@pytest.mark.parametrize("span, want", [((2, 4), [2]), ((1, 4), [1, 2]), ((3, 5), [2, 3]), ((4, 6), [3])])
def test_positions_boundaries(span, want):
    """맞닿기만 한 토큰(끝 = 시작)은 겹치지 않고, 한 글자만 겹쳐도 든다. 길이 0 토큰은 들지 않는다."""
    assert m.positions([(0, 0), (0, 2), (2, 4), (4, 6), (6, 6)], span) == want


def test_errors_instead_of_plausible_numbers():
    for text in (TEXT.replace("[분류]: 결함\n[모듈]", "[모듈]"), TEXT.replace("[우선순위]: Major", "[우선순위]: Major\n[분류]: 무관"),
                 TEXT.replace("[분류]: 결함\n[모듈]", "[분류]:\n[모듈]")):   # 줄 없음 · 두 줄 · 빈 값
        with pytest.raises(ValueError, match="분류"):
            m.value_spans(text, START, FIELDS)
    for bad in (PROMPT, TEXT + MARK):
        with pytest.raises(ValueError, match="답 표시"):
            m.answer_start(bad, MARK)
    with pytest.raises(ValueError):
        m.positions(OFF, (len(TEXT) + 5, len(TEXT) + 6))
    with pytest.raises(ValueError):
        m.positions([(0, 2)], (0, 2))                    # 앞 토큰이 없으면 예측한 출력도 없다


def test_shift_is_exactly_one_token():
    """logits[:-1] 과 labels[1:] 을 맞댄 값과 같고, 밀지 않거나 두 칸 민 값과는 다르다."""
    rng = random.Random(0)
    ids = [rng.randrange(7) for _ in OFF]
    logits = [[rng.uniform(-3, 3) for _ in range(7)] for _ in OFF]
    where = m.positions(OFF, SPANS["모듈"])
    labels = [t if i in where else -100 for i, t in enumerate(ids)]
    standard = [m.token_nll(row, t) for row, t in zip(logits[:-1], labels[1:]) if t != -100]
    pairs = m.shift_pairs(ids, where)
    assert [m.token_nll(logits[r], t) for r, t in pairs] == standard
    assert [t for _, t in pairs] == [ids[i] for i in where] and [r for r, _ in pairs] == [i - 1 for i in where]
    for off_by in (1, -1):
        assert [m.token_nll(logits[r + off_by], t) for r, t in pairs] != standard


def test_a_perfect_model_scores_zero_only_with_the_right_shift():
    """바로 다음 토큰을 늘 맞히는 출력이면 손실이 0 에 가깝다. 밀지 않고 재면 크다."""
    ids = list(range(len(OFF)))
    logits = [[50.0 if t == i + 1 else 0.0 for t in ids] for i in ids]
    where = m.positions(OFF, SPANS["처리"])
    assert max(m.token_nll(logits[r], t) for r, t in m.shift_pairs(ids, where)) < 1e-9
    assert min(m.token_nll(logits[i], ids[i]) for i in where) > 40


def test_token_nll():
    assert m.token_nll([0.0] * 4, 2) == pytest.approx(math.log(4))
    assert m.token_nll([1000.0, 0.0], 0) == pytest.approx(0) and m.token_nll([1000.0, 0.0], 1) == pytest.approx(1000)


def test_select_loss_weighs_fields_equally():
    """칸 안에서는 토큰 평균, 칸끼리는 같은 비중 — 토큰이 많은 칸이 끌고 가지 않는다."""
    got = m.select_loss([{"가": [1.0], "나": [0.0] * 9}, {"가": [3.0], "나": [0.0]}], ["가", "나"])
    assert got == {"칸별": {"가": 2.0, "나": 0.0}, "선별": 1.0}


@pytest.mark.parametrize("loss, want", [
    ({9: 1.05, 17: 1.0, 26: 1.2, 34: 1.1}, 9), ({9: 1.0501, 17: 1.0, 26: 1.0, 34: 1.0}, 17), ({9: 4.0, 17: 3.0, 26: 2.0, 34: 1.0}, 34),
    ({34: 1.0, 9: 1.0}, 9)])
def test_pick_checkpoint(loss, want):
    assert m.pick_checkpoint(loss, C["sft"]["select_tie_ratio"]) == want


def test_pick_checkpoint_refuses_nan():
    for bad in ({}, {9: 1.0, 17: math.nan}):
        with pytest.raises(ValueError):
            m.pick_checkpoint(bad, 0.05)


def test_every_validation_answer_has_four_values():
    """실제 검증 입력 60건 × 세 조건에서 네 칸의 값이 라벨과 같게 뽑힌다."""
    built = sft_data.build(sft_data.load_data(), C)
    for cond in CONDS:
        for row in map(json.loads, built[cond]["val"].splitlines()):
            answer = row["messages"][1]["content"]
            text = row["messages"][0]["content"] + MARK + answer
            spans = m.value_spans(text, m.answer_start(text, MARK), FIELDS)
            lines = dict(re.findall(r"^\[(.+?)\]: (.*)$", answer, re.M))
            assert {f: text[a:b] for f, (a, b) in spans.items()} == {f: lines[f] for f in FIELDS}, row["id"]


# ---- 노트북 ----

NOTEBOOK = ROOT / "실험" / "노트북" / "1_c_학습.ipynb"
CELLS = ["".join(x["source"]) for x in json.loads(NOTEBOOK.read_text(encoding="utf-8"))["cells"]]
CODE = [re.sub(r"^!.*$", "pass", s, flags=re.M) for s in CELLS[1:]]   # '!' 줄은 Colab 명령


def constants(cond: str) -> dict:
    """1번 칸의 상수만 계산한다(파일 올리기 앞까지). COND 는 고를 조건으로 바꾼다."""
    out = {}
    for node in ast.parse(CODE[0].split("import hashlib")[0]).body:
        if isinstance(node, ast.Assign) and not isinstance(node.targets[0], ast.Subscript):
            exec(compile(ast.Module([node], []), "칸1", "exec"), out)   # noqa: S102 — 저장소 안의 상수 줄
            if "COND" in ast.unparse(node.targets[0]):
                out["COND"] = cond
    return out


def test_notebook_carries_the_same_functions():
    module = (ROOT / "src" / "triage_eval" / "evaluation" / "sft_loss.py").read_text(encoding="utf-8")
    body = module.split('"""\n', 1)[1].strip("\n")
    assert [s for s in CELLS if "def shift_pairs" in s] == [CELLS[5]] and CELLS[5].split("\n", 1)[1] == body


@pytest.mark.parametrize("cond", CONDS)
def test_notebook_constants_equal_criteria(cond):
    n, s = constants(cond), C["sft"]
    built = sft_data.build(sft_data.load_data(), C)[cond]
    names = sft_data.names(cond, C)
    assert n["EXPECTED"][cond] == {p: (names[p], len(built[p].splitlines()), sft_data.sha(built[p])) for p in ("train", "val")}
    assert n["STEPS"] == s["checkpoint_steps"][cond] and n["STEPS"][-1] == math.ceil(C["train"]["train_n"][cond] / s["batch"])
    assert (n["SELECT_FIELDS"], n["TIE_RATIO"], n["BASE_MODEL"], n["BASE_REVISION"], n["LLAMA_CPP_COMMIT"], n["IMATRIX_SHA256"]) == (
        s["select_fields"], s["select_tie_ratio"], s["base_model"], s["base_revision"], s["llama_cpp_commit"], s["imatrix_sha256"])
    assert (n["SEED"], n["MAX_SEQ"], n["GRAD_ACC"], n["LR"]) == (s["seed"], s["max_seq"], s["batch"], s["learning_rate"])
    assert n["DRIVE_OUT"] == "/content/drive/MyDrive/triage_v18_1_c"


def calls(notebook, name: str) -> list[str]:
    """노트북 안에서 name 을 부르는 자리의 인자들(글자)."""
    out = []
    for c in json.loads(notebook.read_text(encoding="utf-8"))["cells"][1:]:
        for n in ast.walk(ast.parse(re.sub(r"^!.*$", "pass", "".join(c["source"]), flags=re.M))):
            if isinstance(n, ast.Call) and getattr(n.func, "attr", getattr(n.func, "id", "")) == name:
                out.append(ast.unparse(ast.Call(n.func, n.args, [k for k in n.keywords if k.arg != "callbacks"])))
    return out


@pytest.mark.parametrize("name", ["SFTConfig", "SFTTrainer", "get_peft_model", "from_pretrained", "train_on_responses_only", "get_chat_template",
                                  "apply_chat_template", "save_pretrained_gguf"])
def test_notebook_training_calls_equal_v17(name):
    """학습률(LR)과 체크포인트 저장만 다르다 — v1.7 4-2 에서 돌린 호출과 인자까지 같다."""
    got = calls(NOTEBOOK, name)
    assert got and got == calls(NOTEBOOK.with_name("4_2_학습.ipynb"), name)


def test_notebook_measures_with_the_shared_shift():
    """시프트를 거친 자리로만 손실을 재고, 그 값을 토큰 번호에 되돌려 붙인다. 양자화도 v1.7 과 같은 명령이다."""
    for line in ('pairs = shift_pairs(v["ids"], v["all"])', "lp = torch.log_softmax(logits[[r for r, _ in pairs]].float(), dim=-1)",
                 "nll = (-lp[range(len(pairs)), [t for _, t in pairs]]).tolist()", 'at = dict(zip(v["all"], nll))',
                 "per_text.append({f: [at[i] for i in w] for f, w in v[\"fields\"].items()})"):
        assert CELLS[10].count(line) == 1, line
    assert '"--imatrix", IMATRIX, bf[0], out, "Q4_K_M"]' in CELLS[11]


def test_notebook_smoke_check_runs_before_training():
    """학습 직전에 10번 칸과 같은 호출을 한 번 해 보고, 학습에 영향이 남지 않게 모두 되돌린다."""
    train = CELLS[9][CELLS[9].index("def train():"):]
    order = ["val0 = encode_all()[0]", 'os.environ["UNSLOTH_RETURN_LOGITS"] = "1"', "model.eval()", "with torch.no_grad():",
             "model(input_ids=_ids, attention_mask=torch.ones_like(_ids)).logits[0]", '_logits.shape[0] == len(val0["ids"])', "del _ids, _logits",
             'del os.environ["UNSLOTH_RETURN_LOGITS"]', "model.train()", "torch.cuda.empty_cache()", "torch.cuda.reset_peak_memory_stats()", "trainer.train()"]
    where = [train.index(x) for x in order]
    assert where == sorted(where)
    call = "(input_ids=ids, attention_mask=torch.ones_like(ids)).logits[0]"
    assert train.count(call.replace("ids)", "_ids)").replace("=ids,", "=_ids,")) == 1 == CELLS[10].count(call)
    assert CELLS[10].count("torch.no_grad()") == 1


def test_notebook_fixed_parts():
    """문법, LoRA·epoch 설정, 봉인 파일 이름 차단, 학습 뒤 평가, GGUF 하나, 출력 없음."""
    for s in CODE:
        ast.parse(s)
    everything = "\n".join(CODE)
    s = C["sft"]
    for line in (f"r={s['lora_r']}, lora_alpha={s['lora_alpha']}", f"num_train_epochs={s['epochs']}", '("최종용", "봉인", "final")', "m.eval()"):
        assert len(re.findall(rf"(?<![\w.]){re.escape(line)}", everything)) == 1, line
    assert "unsloth==2026.12.8" in CELLS[3]
    assert everything.count("export(PICK)") == 1 == len(re.findall(r"^export\(", everything, re.M)) == s["gguf_per_condition"]
    assert everything.index("trainer.train()") < everything.index("open(TRAINED, \"w\"") < everything.rindex("UNSLOTH_RETURN_LOGITS") < everything.index("PICK = pick_checkpoint") < everything.index("export(PICK)")
    assert not any(x.get("outputs") for x in json.loads(NOTEBOOK.read_text(encoding="utf-8"))["cells"])
