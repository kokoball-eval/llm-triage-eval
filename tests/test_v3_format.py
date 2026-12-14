"""v1.7 5-a 출력 형식 v3 — JSON 첫 생성, 누락 항목 선택, 8칸 글로 변환(보고서/v1.7_5a_계획.md §2·§5)."""

import json

import pytest

from triage_eval.config import V16_DEV, V17_5A_ITEMS
from triage_eval.contracts import (ENUMS, FIELDS, MODULES, NO_MODULE, NONE_ITEM, check_format, parse_response,
                                   render_v3, v3_schema)
from triage_eval.evaluation import release
from triage_eval.evaluation.hallucination import detect
from triage_eval.evaluation.runner import select_items
from triage_eval.triage import checklist, route
from triage_eval.triage.pipeline import (DISCARD_CHECK_SCHEMA, JSON_PROMPTS, critical_check, discard_check,
                                         first_answer, run_config)
from triage_eval.triage.prompt import MISSING_ITEMS, PROMPTS, SYSTEM_PROMPT, load_missing_items

TEXTS = [i["text"] for i in MISSING_ITEMS]
DEV = json.loads(V16_DEV.read_text(encoding="utf-8"))


def render(raw):
    return render_v3(raw, TEXTS)


def answer(**kw):
    v = {"요약": "보스가 너무 셈", "분류": "결함", "모듈": ["게임플레이·밸런스"], "우선순위": "Major", "재현 정보": "충분",
         "발생 빈도": "항상", "처리": "등록(재현 대기)", "누락 정보 및 권장 조치": ["기기 모델"]}
    return json.dumps(v | kw, ensure_ascii=False)


# ── 항목 파일 ──

@pytest.mark.parametrize("old, new, msg", [
    ('text = "발생 빈도"', 'text = "기기 모델"', "겹친 항목"),
    ('source = "R-5"', 'source = ""', "출처가 없는"),
    ('kind = "정보 요청"\ntext = "기기 모델"', 'kind = "기타"\ntext = "기기 모델"', "kind"),
    ('text = "이슈 분할 등록"', 'text = "이슈; 분할"', "쓸 수 없는"),
    ('text = "이슈 분할 등록"', 'text = "없음"', "쓸 수 없는"),
    ('version = 1', 'version = 1\nextra = 1', "모르는 키"),
])
def test_load_missing_items_rejects_bad_files(tmp_path, old, new, msg):
    src = V17_5A_ITEMS.read_text(encoding="utf-8")
    assert old in src
    bad = tmp_path / "items.toml"
    bad.write_text(src.replace(old, new, 1), encoding="utf-8")
    with pytest.raises(ValueError, match=msg):
        load_missing_items(bad)


def test_items_come_with_guideline_sources():
    assert len(MISSING_ITEMS) == 18 and all(i["source"] for i in MISSING_ITEMS)


# ── 스키마와 변환 ──

def test_schema_uses_contract_values_in_field_order():
    s = v3_schema(TEXTS)
    assert list(s["properties"]) == FIELDS and s["required"] == FIELDS
    for f, allowed in ENUMS.items():
        assert s["properties"][f]["enum"] == allowed
    assert s["properties"]["모듈"]["items"]["enum"] == MODULES + [NO_MODULE]
    assert s["properties"]["누락 정보 및 권장 조치"]["items"]["enum"] == TEXTS + [NONE_ITEM]
    assert "oneOf" not in json.dumps(s)   # 단순 배열 + enum (contracts 설계 의도 5)


def test_render_gives_strict_eight_lines():
    text = render(answer())
    assert check_format(text)["strict_pass"]
    assert parse_response(text)["누락 정보 및 권장 조치"] == "기기 모델"


def test_render_all_items_passes_format_and_is_not_flagged():
    text = render(answer(**{"누락 정보 및 권장 조치": TEXTS}))
    assert check_format(text)["strict_pass"]
    assert not detect(text, "보스가 너무 셈")["hallucinated"]


@pytest.mark.parametrize("picked, shown", [
    ([NONE_ITEM], NONE_ITEM),
    ([NONE_ITEM, "기기 모델"], "기기 모델"),                       # 없음은 혼자만
    (["기기 모델", "기기 모델", "서버팀 로그 확인"], "기기 모델; 서버팀 로그 확인"),
])
def test_render_missing_items(picked, shown):
    assert parse_response(render(answer(**{"누락 정보 및 권장 조치": picked})))["누락 정보 및 권장 조치"] == shown


def test_render_modules_like_v23():
    """모듈은 고치지 않고 "/"로 잇는다. 해당 없음 + 다른 모듈은 v2.3 과 같이 R6 위반."""
    text = render(answer(모듈=["네트워크", "UI·텍스트"]))
    assert parse_response(text)["모듈"] == "네트워크/UI·텍스트" and check_format(text)["strict_pass"]
    assert parse_response(render(answer(모듈=[NO_MODULE])))["모듈"] == NO_MODULE
    assert not check_format(render(answer(모듈=["네트워크", NO_MODULE])))["strict_pass"]


@pytest.mark.parametrize("raw", ["", "{", "[]", json.dumps({"요약": "x"}, ensure_ascii=False)])
def test_render_broken_json_is_empty(raw):
    assert render(raw) == ""


def test_render_does_not_fix_bad_values():
    """허용 값 밖이면 고치지 않고 그대로 써서 형식 실패(R6)로 드러난다."""
    assert not check_format(render(answer(모듈=[1, 2])))["strict_pass"]
    assert not check_format(render(answer(우선순위="중간")))["strict_pass"]


@pytest.mark.parametrize("bad", ["원인은 서버 버그", [], [1], ["원인은 서버 버그임"], ["기기 모델", "서버 문제로 인한 현상"]])
def test_render_rejects_missing_items_outside_list(bad):
    """누락 칸은 R6 가 보지 않으므로 목록 밖이면 빈 글(형식 실패)로 만든다(contracts 설계 의도 5)."""
    assert render(answer(**{"누락 정보 및 권장 조치": bad})) == ""
    assert not check_format(render(answer(**{"누락 정보 및 권장 조치": bad})))["strict_pass"]


# ── 프롬프트 ──

def test_v3_keeps_v23_judgment_rules_verbatim():
    rules = SYSTEM_PROMPT[SYSTEM_PROMPT.index("판정 규칙"):]
    assert PROMPTS["v3.0"].endswith(rules) and PROMPTS["v2.3"] == SYSTEM_PROMPT
    assert all(t in PROMPTS["v3.0"] for t in TEXTS) and "JSON" in PROMPTS["v3.0"]


def test_no_dataset_text_leaks_into_v3_prompt():
    """v3.0 이 v2.3 에 더한 글(출력 형식·항목 목록)에 개발용 문항의 제목이 없다(한 글자 제목 '핑' 같은 것은 뺀다)."""
    from triage_eval.triage.prompt import V3_HEAD, V3_MISSING
    added = V3_HEAD + V3_MISSING
    assert not [i["input"]["title"] for i in DEV["items"] if len(i["input"]["title"]) > 3 and i["input"]["title"] in added]


# ── 파이프라인 ──

class Recorder:
    """부를 때 준 스키마를 남기고, 스키마별로 정해 둔 답을 돌려준다."""

    def __init__(self, first, discard="이상 현상 제보"):
        self.formats, self.first, self.discard = [], first, discard

    def generate(self, model, prompt, options=None, think=None, keep_alive=None, format=None):
        self.formats.append(format)
        if format == DISCARD_CHECK_SCHEMA:
            r = json.dumps({"판정": self.discard}, ensure_ascii=False)
        elif format == checklist.SCHEMA:
            r = json.dumps({k: "아니오" for k in checklist.SCHEMA["properties"]}, ensure_ascii=False)
        else:
            r = self.first
        return {"response": r, "eval_count": 1, "eval_duration": 1}

    def ps(self):
        return {"models": []}


ITEM = DEV["items"][0]


def test_v3_first_call_uses_schema_and_renders():
    c = Recorder(answer())
    res = first_answer(c, "m", ITEM, {}, "v3.0")
    assert c.formats == [JSON_PROMPTS["v3.0"]]
    assert res["first_json"] == answer() and check_format(res["response_text"])["strict_pass"]


def test_v3_schema_only_on_first_call():
    """M2·폐기 확인은 각자의 스키마를 쓰고 v3 스키마를 받지 않는다."""
    c = Recorder(answer(처리="폐기", 분류="결함"))
    res = first_answer(c, "m", ITEM, {}, "v3.0")
    res = critical_check(c, "m", ITEM, res, {}, "v3.0")
    res = discard_check(c, "m", ITEM, res, {}, "v3.0")
    assert c.formats[0] == JSON_PROMPTS["v3.0"] and c.formats[1:] == [checklist.SCHEMA, DISCARD_CHECK_SCHEMA]


def test_v23_first_call_has_no_schema():
    c = Recorder(render(answer()))
    first_answer(c, "m", ITEM, {}, "v2.3")
    assert c.formats == [None]


def test_run_config_records_schema_only_for_v3():
    assert "first_schema_sha256" in run_config("v3.0") and "first_schema_sha256" not in run_config("v2.3")


# ── --half ──

def test_half_selection_matches_scoring_halves():
    part = release.halves({i["id"]: i for i in DEV["items"]}, route.load_rules()["split"]["seed"])
    h0, h1 = select_items(DEV, "dev", 0), select_items(DEV, "dev", 1)
    assert {i["id"] for i in h0} == {k for k, v in part.items() if v == 0}
    assert len(h0) + len(h1) == len(select_items(DEV, "dev")) and not {i["id"] for i in h0} & {i["id"] for i in h1}


def test_route_scores_a_half_only_log(tmp_path):
    """--half 로 만든 기록도 --route 로 집계한다. "전체"는 그 절반, 반대쪽 절반은 비운다."""
    from triage_eval.config import V16_BASELINE_DIR
    from triage_eval.evaluation.performance import render_route, route_logs
    src = sorted(V16_BASELINE_DIR.glob("*.json"))[0]
    full = route_logs([src], V16_DEV)[0]
    log = json.loads(src.read_text(encoding="utf-8"))
    part = release.halves({i["id"]: i for i in DEV["items"]}, route.load_rules()["split"]["seed"])
    rc = log["metadata"]["run_config"]
    rc["item_ids"] = [i for i in rc["item_ids"] if part[i] == 0]
    rc["half"] = 0
    log["results"] = [r for r in log["results"] if part[r["item_id"]] == 0]
    half_log = tmp_path / "half0.json"
    half_log.write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")
    r = route_logs([half_log], V16_DEV, second_paths=[half_log])[0]
    assert r["halves"][1] is None and r["all"]["auto"] == r["halves"][0]["auto"] == full["halves"][0]["auto"]
    assert r["all"]["auto_rate"]["B"] == full["halves"][0]["auto_rate"]["B"]
    assert r["second"]["A1"]["all"]["auto"] == r["all"]["auto"] and "절반 1" not in render_route([r])


def test_half_needs_groups(capsys):
    from triage_eval.config import DEV_INPUTS
    from triage_eval.evaluation.runner import main
    assert main(["--dataset", str(DEV_INPUTS), "--half", "0"]) == 2
    assert "group" in capsys.readouterr().out


# ── v3.1 (5-b): 모듈 하나·누락 항목 개수 상한 (보고서/v1.7_5b_계획.md §2·§5) ──

def test_v31_schema_single_module_and_max_items():
    s = v3_schema(TEXTS, single_module=True, max_items=8)
    assert s["properties"]["모듈"] == {"type": "string", "enum": MODULES + [NO_MODULE]}
    assert s["properties"]["누락 정보 및 권장 조치"]["maxItems"] == 8
    assert JSON_PROMPTS["v3.1"] == s and "oneOf" not in json.dumps(s)


def test_v30_schema_unchanged():
    """5-a 기록을 같은 코드로 다시 낼 수 있게 v3.0 스키마는 그대로다."""
    s = JSON_PROMPTS["v3.0"]
    assert s["properties"]["모듈"]["type"] == "array" and "maxItems" not in s["properties"]["누락 정보 및 권장 조치"]


def test_v31_render_module_string_as_is():
    text = render(answer(모듈="네트워크"))
    assert parse_response(text)["모듈"] == "네트워크" and check_format(text)["strict_pass"]
    assert not check_format(render(answer(모듈="네트워크/해당 없음")))["strict_pass"]   # 고치지 않고 R6
    assert parse_response(render(answer(모듈="네트워크", **{"누락 정보 및 권장 조치": ["기기 모델"] * 8})))[
        "누락 정보 및 권장 조치"] == "기기 모델"


def test_v31_prompt_changes_only_module_wording():
    from triage_eval.triage.prompt import V31_LIST, V31_LIST_OLD, V31_MODULE, V31_MODULE_OLD
    rules = SYSTEM_PROMPT[SYSTEM_PROMPT.index("판정 규칙"):]
    v31 = PROMPTS["v3.1"]
    assert v31.endswith(rules) and V31_MODULE in v31 and V31_LIST in v31 and '"/"로 병기' not in v31
    assert v31.replace(V31_LIST, V31_LIST_OLD, 1).replace(V31_MODULE, V31_MODULE_OLD, 1) == PROMPTS["v3.0"]


def test_v31_schema_only_on_first_call():
    c = Recorder(answer(모듈="네트워크", 처리="폐기", 분류="결함"))
    res = first_answer(c, "m", ITEM, {}, "v3.1")
    res = critical_check(c, "m", ITEM, res, {}, "v3.1")
    res = discard_check(c, "m", ITEM, res, {}, "v3.1")
    assert c.formats[0] == JSON_PROMPTS["v3.1"] and c.formats[1:] == [checklist.SCHEMA, DISCARD_CHECK_SCHEMA]
    assert "first_schema_sha256" in run_config("v3.1")
    assert run_config("v3.1")["first_schema_sha256"] != run_config("v3.0")["first_schema_sha256"]
