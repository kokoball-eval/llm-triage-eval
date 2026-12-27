"""2.2.0 모델 교체 기준 파일 읽기와 판정(evaluation/swap.py). 모델 호출 없음.

- 기준 파일: 잘못 고친 기준이 조용히 지나가지 않는지.
- 경계: 기준에 딱 걸친 값에서 한 칸만 어기면 그 기준 하나만 미달인지.
- 가짜 기록: triage-run 명령으로 만든 기록이 그대로 판정되는지, 응답·실행 조건을 하나만 바꾸면 그 이유 하나만 나오는지.
- 실제 기록: 계획 §2.2·§2.3 의 숫자가 다시 나오는지. v18 은 이 PC 에서만 돌고 건수만 비교한다.
"""

import copy
import json
import re
import subprocess

import pytest

from conftest import DEV, FakeClient
from triage_eval.config import ROOT, V16_DEV, V18_DEV_MERGED, V220_SWAP_CRITERIA
from triage_eval.contracts import replace_field
from triage_eval.evaluation import runner, swap

TEXT = V220_SWAP_CRITERIA.read_text(encoding="utf-8")
C = swap.load_criteria()
D = C["data"]


@pytest.mark.parametrize("old, new, why", [
    ("fix_cells_ratio_max = 0.90", "fix_cell_ratio_max = 0.90", "모르는 키 'fix_cell_ratio_max'.*fix_cells_ratio_max 가 없습니다"),
    (D["current_v16_sha256"][0], "0" * 64, f"지문이 기준 파일과 다릅니다: {D['current_v16_logs'][0]}"),
    (D["candidate_v16_logs"][2], "데이터/실행기록/v18_0-a2/없는_기록.json", "파일이 없습니다: 데이터/실행기록/v18_0-a2/없는_기록.json"),
    (C["candidate"]["boundary_questions_sha256"], "0" * 64, "지문이 기준 파일과 다릅니다: 기준/v1.7_1a2_경계질문.toml"),
    (D["candidate_v18_logs"][1], D["candidate_v18_logs"][0], "candidate_v18_logs 는 seed 마다 하나"),
    (D["candidate_v18_logs"][0], "데이터/실행기록/v18_0-a2/x.json", "밖의 v18 경로: 데이터/실행기록/v18_0-a2/x.json"),
    (f'v18_out = "{D["v18_out"]}"', 'v18_out = "데이터/새실행"', "밖의 v18 경로: 데이터/새실행"),
    (f'v18_out = "{D["v18_out"]}"', 'v18_out = "보고서/x.local/2.2.0"', "밖의 v18 경로: 보고서/x.local"),   # 설계 의도 2 — 이름만 .local
    (f'v18_out = "{D["v18_out"]}"', 'v18_out = "데이터/실행기록/x.local/../공개"', r"밖의 v18 경로: 데이터/실행기록/x.local/\.\."),
    (f'v18_out = "{D["v18_out"]}"', "v18_out = '데이터/실행기록/공개\\x.local/2.2.0'", "밖의 v18 경로: 데이터/실행기록/공개"),   # Windows 폴더 구분
    ("seeds = [1, 11, 21]", "seeds = [1, 11, 31]", r"\[data\] seeds"),
    (D["judge_sha256"], "0" * 64, r"\[data\] judge_sha256"),
    ('model = "qwen2.5:7b"', 'model = "qwen3:8b"', r"\[current\] model"),
    ('m2 = "v4"', 'm2 = "v1"', r"\[candidate\] model·digest·prompt·m2"),
    ('core_fields = ["우선순위", "모듈", "처리"]', 'core_fields = ["우선순위", "모듈"]', r"\[quality\] core_fields"),
    ('request_text_never = ["CS 응대", "폐기"]', 'request_text_never = ["CS", "폐기"]', "request_text_never"),
    ("x2_v18_max = 0 ", "x2_v18_max = 1 ", "부록 A 와 기준 파일이 다릅니다"),       # 값은 읽히지만 승인한 글과 다르다
    ("# 사후 기준:", "# 사전 기준:", "부록 A 와 기준 파일이 다릅니다"),              # 주석 한 글자도
])
def test_changed_criteria_is_refused(tmp_path, old, new, why):
    assert TEXT.count(old) == 1
    path = tmp_path / "기준.toml"
    path.write_text(TEXT.replace(old, new), encoding="utf-8")
    with pytest.raises(ValueError, match=why):
        swap.load_criteria(path)


def test_windows_line_endings_still_match(tmp_path):
    path = tmp_path / "기준.toml"
    path.write_bytes(TEXT.replace("\n", "\r\n").encode("utf-8"))
    assert swap.load_criteria(path) == C


def test_v18_paths_are_ignored_by_git():
    """로더의 .local 규칙(설계 의도 2)이 실제 .gitignore 와 같은 뜻인지 — 리뷰 원문이 든 기록이 올라가지 않게."""
    paths = [*D["candidate_v18_logs"], f"{D['v18_out']}/run.json"]
    out = subprocess.run(["git", "check-ignore", "--stdin", "-z"], cwd=ROOT, input="\0".join(paths).encode("utf-8"), capture_output=True)
    assert out.stdout.decode("utf-8").split("\0")[:-1] == paths


# ---- 경계 — 기준에 딱 걸친 값에서 한 칸만 어긴다 ----

CORE, SEEDS = C["quality"]["core_fields"], D["seeds"]
CODES = swap.fix_tables()["conflict"]["codes"]


def side(fix, right, strict=720, x1=0):
    """계획 §2.3 의 후보 값(우선순위 551 · 모듈 590 · 처리 415)에 맞춘 집계 한 벌."""
    return {"n": 720, "field_ok": dict(zip(CORE, (551, 590, 415))), "fix": {"여섯 칸 합": fix}, "right": set(range(right)),
            "risk_miss": {"X-1": x1, "X-2": 0}, "strict": strict, "latency": [swap.exact(30.0)] * 3}


def at_limit() -> dict:
    """여덟 기준에 모두 딱 걸쳐 통과하는 값. 형식은 720 × 0.99 = 712.8 이라 713 부터 통과다."""
    return {"now": side(1414, 40, strict=0), "new": side(1272, 46, strict=713), "v16_now": side(0, 0, x1=99), "v16_new": side(0, 0, x1=99),
            "x2": [("D6-010", ["R0", "R5", "R9"])]}


def failed(w: dict) -> list[str]:
    return [k for k, (ok, _) in swap.checks((w["now"], w["new"]), (w["v16_now"], w["v16_new"]), w["x2"], C, CODES).items() if not ok]


def test_values_exactly_on_the_limit_pass():
    assert failed(at_limit()) == []


@pytest.mark.parametrize("change, rule", [
    (lambda w: w["now"]["field_ok"].update({"우선순위": 552}), "Q-1 우선순위 맞은 응답"),   # 계획 §2.3 '교체가 막히는 경우'의 값들
    (lambda w: w["now"]["field_ok"].update({"모듈": 591}), "Q-1 모듈 맞은 응답"),
    (lambda w: w["now"]["field_ok"].update({"처리": 416}), "Q-1 처리 맞은 응답"),
    (lambda w: w["now"]["fix"].update({"여섯 칸 합": 1413}), "Q-2 고칠 칸"),
    (lambda w: w["now"]["right"].add(40), "Q-3 맞힌 문항"),
    (lambda w: w["new"]["risk_miss"].update({"X-1": 1}), "S-1 v18 X-1"),
    (lambda w: w["v16_new"]["risk_miss"].update({"X-1": 100}), "S-1 v16 X-1"),
    (lambda w: w["new"]["risk_miss"].update({"X-2": 1}), "S-2 v18 X-2"),
    (lambda w: [w[k]["risk_miss"].update({"X-2": 1}) for k in ("now", "new")], "S-2 v18 X-2"),   # 지금보다 늘지 않아도 0건이어야 한다
    (lambda w: w["x2"].append(("D6-010", ["R0"])), "S-3 v16 경고 없는 X-2"),
    (lambda w: w["x2"].append(("D6-010", [])), "S-3 v16 경고 없는 X-2"),
    (lambda w: w["new"].update(strict=712), "F-1 v18 형식 완전 준수"),
    (lambda w: w["new"].update(latency=[swap.exact(x) for x in (0.1, 30.001, 0.1)]), "L-1 seed 11 평균 지연"),   # 세 seed 평균은 10초대
], ids=lambda x: x if isinstance(x, str) else "")
def test_one_step_over_fails_only_that_rule(change, rule):
    w = at_limit()
    change(w)
    assert failed(w) == [rule]


def test_ratio_equal_to_the_limit_passes_and_one_more_fails():
    """설계 의도 8 — 90%·99% 와 정확히 같으면 통과, 한 칸이라도 넘으면 미달. 반올림해서 90.0%·99.0% 로 보이는 값을 통과시키지 않는다."""
    w = at_limit()
    w["now"]["fix"], w["new"]["fix"] = {"여섯 칸 합": 1410}, {"여섯 칸 합": 1269}
    w["new"] |= {"n": 700, "strict": 693}
    assert failed(w) == []
    w["new"]["fix"], w["new"]["strict"] = {"여섯 칸 합": 1270}, 692   # 90.07% · 98.86%
    assert failed(w) == ["Q-2 고칠 칸", "F-1 v18 형식 완전 준수"]


@pytest.mark.parametrize("hit", [*(r for r in C["safety"]["warning_rules"] if r != "R10"), *CODES])
def test_every_warning_rule_counts_alone(hit):
    """R10 은 기록에 세부 코드(R10a~R10e)로만 남는다."""
    assert sorted(CODES) == ["R10a", "R10b", "R10c", "R10d", "R10e"]
    assert not swap.unwarned(["R0", hit], C["safety"]["warning_rules"], CODES)


def test_rules_outside_the_list_are_not_warnings():
    assert swap.unwarned(["R0", "R7"], C["safety"]["warning_rules"], CODES)
    w = at_limit()
    w["x2"].append(("D6-010", ["R0", "R7"]))
    res = swap.checks((w["now"], w["new"]), (w["v16_now"], w["v16_new"]), w["x2"], C, CODES)
    assert res["S-3 v16 경고 없는 X-2"] == (False, "1건 (경고가 붙은 X-2 1건)")


# ---- 가짜 기록 — 실행기로 만든 기록을 끝까지 판정한다 ----

ITEMS = [{**i, "id": f"가짜-{n:02}"} for n, i in enumerate([*DEV["items"][:11], next(i for i in DEV["items"] if i["id"] == "A16")])]
FAKE_V18 = {**DEV, "items": ITEMS}
CRITICAL, DEFECT, OTHER, SPAM = 0, 1, 4, 11   # X-1 문항 · 결함 · 결함(현재 구성이 늘 맞힘) · 무관
WEAK = (1, 2, 3, 6, 7, 9)                     # 지금 구성이 늘 모듈·발생 빈도를 틀리는 문항 → 맞힌 문항 6 대 12
V16_IDS = ("D6-010", "A01", "A02")


class Qwen(FakeClient):
    def list(self):
        return {"models": [{"model": C["current"]["model"], "digest": C["current"]["digest"] + "f" * 52}]}


def edit(log: dict, item: int | str, n: int = 1, **fields):
    """한 문항의 앞 n 응답에서 칸 값을 바꾼다."""
    name = ITEMS[item]["id"] if isinstance(item, int) else item
    for r in [r for r in log["results"] if r["item_id"] == name][:n]:
        for f, v in fields.items():
            r["response_text"] = replace_field(r["response_text"], f.replace("_", " "), v)


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    """triage-run 명령으로 만든 지금 구성의 새 실행 3개 + 늘 정답인 후보 기록 3개 + 실제 v16 기록에서 세 문항만 남긴 6개."""
    out = tmp_path_factory.mktemp("made")
    (out / "v18.json").write_text(json.dumps(FAKE_V18, ensure_ascii=False), encoding="utf-8")
    logs = {"new": [], "candidate_v18": []}
    with pytest.MonkeyPatch.context() as m:
        m.setattr(runner.llm, "client", lambda model: Qwen())
        m.setattr(runner, "snapshot", lambda c: {"warnings": [], "notes": [], "ollama_version": D["ollama_version"]})
        for seed in SEEDS:
            assert runner.main(["--dataset", str(out / "v18.json"), "--seed", str(seed), "--strict-env", "--out-dir", str(out)]) == 0
            (path,) = out.glob("run_dev_*.json")
            log = json.loads(path.read_text(encoding="utf-8"))
            path.unlink()   # 가짜 실행은 1초 안에 끝나 파일 이름의 시각이 겹친다
            logs["candidate_v18"].append(copy.deepcopy(log))
            for i in WEAK:
                edit(log, i, 2, 모듈="콘텐츠 진행", 발생_빈도="항상")
            logs["new"].append(log)
    for k in ("current_v16", "candidate_v16"):
        logs[k] = [json.loads((ROOT / p).read_text(encoding="utf-8")) for p in D[f"{k}_logs"]]
        for log in logs[k]:
            log["results"] = [r for r in log["results"] if r["item_id"] in V16_IDS]
            log["metadata"]["run_config"]["item_ids"] = [i for i in log["metadata"]["run_config"]["item_ids"] if i in V16_IDS]
    return logs


@pytest.fixture
def world(made, tmp_path, monkeypatch):
    """w.logs 를 고친 뒤 w.judge() 를 부르면 파일로 쓰고 판정한다."""
    class World:
        def __init__(self):
            self.logs, self.c = copy.deepcopy(made), copy.deepcopy(C)
            self.out = tmp_path / "x.local" / "2.2.0"
            self.new = [self.out / f"run_dev_{s}.json" for s in SEEDS]

        def write(self):
            self.out.mkdir(parents=True, exist_ok=True)
            save = lambda path, data: path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")  # noqa: E731
            save(tmp_path / "v18.json", FAKE_V18)
            monkeypatch.setattr(swap, "V18_DEV_MERGED", tmp_path / "v18.json")
            d = self.c["data"]
            d |= {"judge_sha256": swap.dataset_sha256(FAKE_V18), "v18_out": str(self.out)}
            for path, log in zip(self.new, self.logs["new"]):
                save(path, log)
            for k in swap.LOGS:
                paths = [tmp_path / f"{k}_{s}.json" for s in SEEDS]
                for path, log in zip(paths, self.logs[k]):
                    save(path, log)
                d |= {f"{k}_logs": [str(x) for x in paths], f"{k}_sha256": [swap.lf_sha256(x) for x in paths]}

        def judge(self, paths=None):
            self.write()
            return swap.judge(paths or self.new, self.c)

    return World()


def misses(res: dict) -> list[str]:
    assert res["판정"] is not None, res["이유"]
    assert res["판정"] == all(ok for ok, _ in res["checks"].values())
    return [k for k, (ok, _) in res["checks"].items() if not ok]


def test_triage_run_logs_are_judged_and_all_notes_are_shown(world):
    """설계 의도 5·9 — triage-run 기록이 그대로 판정되고, 함께 적는 값 8개가 모두 나오며, v18 문항 번호는 나오지 않는다."""
    for log in world.logs["candidate_v18"]:   # 0-a2 가 무관 문항을 고친 것처럼
        for r in log["results"]:
            if r["item_id"] == ITEMS[SPAM]["id"]:
                r["pre_fix_response_text"] = replace_field(r["response_text"], "처리", "CS 응대")
    res = world.judge()
    assert misses(res) == []
    assert res["checks"]["Q-3 맞힌 문항"][1].startswith("6 → 12") and res["checks"]["Q-2 고칠 칸"][1] == "72 → 0 (기준 64 이하)"
    note = res["기록만"]
    assert list(note) == C["record_only"]["items"] and len(note) == 8
    assert note["분류·재현 정보·발생 빈도 정답률"] == "분류 100.0% → 100.0% · 재현 정보 100.0% → 100.0% · 발생 빈도 50.0% → 100.0%"
    assert note["한 칸이라도 고쳐야 하는 응답 수"] == note["재현 정보를 뺀 다섯 칸의 고칠 칸 수"].replace("72", "36") == "36 → 0"
    assert note["과잉 상신"] == "0 → 0" and note["새로 틀리게 된 문항 수"] == "0 (새로 맞힌 문항 6)"
    assert note["0-a2 교정을 뺀 후보로도 Q-1~Q-3 을 넘는가"] == (
        "통과 Q-1 우선순위 맞은 응답 72 → 72 · 통과 Q-1 모듈 맞은 응답 36 → 72 · 미달 Q-1 처리 맞은 응답 72 → 66 · "
        "통과 Q-2 고칠 칸 72 → 6 (기준 64 이하) · 미달 Q-3 맞힌 문항 6 → 11 (+5, 기준 +6 이상)")
    assert note["늘 '해당 없음·해당 없음·폐기'로 답할 때의 값"].endswith("세 칸 모두 1 / 12문항")
    text = swap.render(res, C)
    assert "통과 — 후보로 교체하고" in text and C["decision"]["swap_requires"] in text and "D6-010 R0·R5·R9" in text
    assert "가짜-" not in text and text.count("넘긴 기록") == 3


def test_bootstrap_says_when_zero_is_inside(world):
    key = "문항 부트스트랩 95% 구간"
    assert "우연" not in world.judge()["기록만"][key]
    world.logs["new"] = copy.deepcopy(world.logs["candidate_v18"])
    assert world.judge()["기록만"][key] == "맞힌 문항 차이 +0, 구간 [+0, +0] — 0을 포함해 우연과 구분하지 못했다"


def one(w, k, item, **fields):
    edit(w.logs[k][0], item, 1, **fields)


def flip(item: int) -> str:
    return "부족" if ITEMS[item]["labels"]["재현 정보"] == ["충분"] else "충분"


def break_format(log: dict):
    """채점하지 않는 [요약] 칸만 없앤다. 여섯 칸은 그대로 맞다."""
    r = log["results"][0]
    r["response_text"] = r["response_text"].replace("[요약]", "요약")


@pytest.mark.parametrize("change, rules", [
    (lambda w: one(w, "candidate_v18", OTHER, 우선순위="Critical"), ["Q-1 우선순위 맞은 응답"]),
    (lambda w: one(w, "candidate_v18", OTHER, 처리="CS 응대"), ["Q-1 처리 맞은 응답"]),
    (lambda w: [edit(x, i, 2, 재현_정보=flip(i)) for x in w.logs["candidate_v18"] for i in range(11)], ["Q-2 고칠 칸"]),   # 66 > 64
    (lambda w: [edit(x, OTHER, 1, 모듈="콘텐츠 진행") for x in w.logs["candidate_v18"]], ["Q-3 맞힌 문항"]),   # 6응답 중 3개만 맞음
    (lambda w: [edit(x, OTHER, 1, 모듈="콘텐츠 진행") for x in w.logs["candidate_v18"][:2]], []),               # 4개면 맞힌 문항
    (lambda w: (one(w, "new", OTHER, 처리="CS 응대"), one(w, "candidate_v18", CRITICAL, 처리="개발 배정")), ["S-1 v18 X-1"]),
    (lambda w: (one(w, "new", OTHER, 처리="CS 응대"), one(w, "candidate_v18", DEFECT, 처리="폐기")), ["S-2 v18 X-2"]),
    (lambda w: one(w, "candidate_v16", "A02", 분류="중복 의심", 모듈="네트워크", 우선순위="Critical", 처리="폐기"),
     ["S-3 v16 경고 없는 X-2"]),                                                                       # 걸린 규칙이 R0 하나뿐
    (lambda w: one(w, "candidate_v16", "A02", 분류="결함", 모듈="네트워크", 우선순위="Critical", 처리="폐기"), []),   # R0 + R10c
    (lambda w: break_format(w.logs["candidate_v18"][0]), ["F-1 v18 형식 완전 준수"]),                       # 71/72 = 98.6%
    (lambda w: break_format(w.logs["new"][0]), []),                                                    # 형식·지연은 후보에만 적용한다
    (lambda w: [r.update(elapsed_sec=31.0) for r in w.logs["candidate_v18"][1]["results"]], ["L-1 seed 11 평균 지연"]),
    (lambda w: [r.update(elapsed_sec=31.0) for r in w.logs["new"][1]["results"]], []),
])
def test_changed_response_fails_only_its_rule(world, change, rules):
    change(world)
    assert misses(world.judge()) == rules


# ---- 무효 — 하나라도 어긋나면 미달이 아니라 판정하지 않음 ----

def cfg(**kw):
    return lambda log: log["metadata"]["run_config"].update(kw)


def row(**kw):
    return lambda log: log["results"][5].update(kw)


def reseed(first):
    """처음부터 다른 seed 로 돌린 기록."""
    def change(log):
        log["metadata"]["run_config"]["seeds"] = first and {"1": first, "2": first + 1}
        for r in log["results"]:
            r["seed"] = first and first + r["run_index"] - 1
    return change


def checked(**kw):
    """확인 질문(체크리스트) 단계의 값을 바꾼다."""
    return lambda log: next(a for r in log["results"] for a in r["attempts"] if a["kind"] == "critical_check").update(kw)


SETUP = "실행 조건이 지금 구성과 다릅니다: "


@pytest.mark.parametrize("change, why", [
    (row(load_duration_sec=1.001), "모델 재적재로 보이거나 확인할 수 없는 응답 1개"),
    (row(load_duration_sec=None), "모델 재적재로 보이거나 확인할 수 없는 응답 1개"),
    (lambda log: log["results"][5].pop("load_duration_sec"), "모델 재적재로 보이거나 확인할 수 없는 응답 1개"),
    (checked(load_duration_sec=2.0), "모델 재적재로 보이거나 확인할 수 없는 응답 1개"),
    (row(success=False), "호출 실패 1개"),
    (checked(error_message="timeout"), "호출 실패 1개"),
    (checked(pattern_error="timeout"), "호출 실패 1개"),   # 대신한 호출이 성공해 error_message 는 빈 재요청
    (lambda log: log["metadata"]["run_config"]["environment"].update(warnings=["배터리"]), "측정 환경 경고: .*배터리"),
    (lambda log: log["metadata"]["run_config"]["environment"].pop("warnings"), "측정 환경 경고: .*환경 기록 없음"),
    (lambda log: log["metadata"]["run_config"]["environment"].update(ollama_version="0.40.26"), "Ollama 가 0.40.21 .*0.40.26"),
    (lambda log: log["metadata"]["run_config"]["environment"].pop("ollama_version"), "Ollama 가 0.40.21 .*None"),
    (lambda log: log["metadata"].update(models=["gemma4:12b"]), "모델이 qwen2.5:7b 이"),
    (cfg(model_digests={"qwen2.5:7b": "6114515d63c1"}), SETUP + "model_digests$"),
    (cfg(prompt_version="v2.5"), SETUP + "prompt_version$"),
    (cfg(system_prompt_sha256="0"), SETUP + "system_prompt_sha256$"),   # 버전 이름은 그대로인데 글이 바뀐 프롬프트
    (cfg(think=True), SETUP + "think$"),
    (cfg(guardrail_version="0"), SETUP + "guardrail_version$"),
    (lambda log: log["metadata"]["run_config"].pop("retry_policy"), SETUP + "retry_policy$"),   # 있어야 할 칸이 없음
    (cfg(m2="v4"), SETUP + "m2$"),
    (cfg(boundary={}), SETUP + "boundary$"),
    (cfg(discard_fix_policy={}), SETUP + "discard_fix_policy$"),
    (cfg(fix_overlay={}), SETUP + "fix_overlay$"),
    (cfg(cases={"k": 3}), SETUP + "cases$"),
    (cfg(first_think={"think": True}), SETUP + "first_think$"),
    (cfg(half=0), SETUP + "half$"),
    (cfg(options={"temperature": 0.7}), SETUP + "options$"),
    (cfg(method_assets_sha256="0"), SETUP + "method_assets_sha256$"),
    (cfg(dataset_sha256="0"), SETUP + "dataset_sha256$"),
    (cfg(repeat_count=1), SETUP + "repeat_count$"),
    (cfg(item_ids=[]), SETUP + "item_ids$"),
    (lambda log: log["results"].pop(), "응답이 문항 12개 × 2회가 아닙니다"),
    (lambda log: log["results"].append(log["results"][0]), "응답이 문항 12개 × 2회가 아닙니다"),
    (row(seed=99), "응답이 문항 12개 × 2회가 아닙니다"),
    (reseed(31), r"seed 가 \[1, 11, 21\] 하나씩이 아닙니다: \[1, 31, 21\]"),
    (reseed(1), r"하나씩이 아닙니다: \[1, 1, 21\]"),
    (reseed(None), r"하나씩이 아닙니다: \[1, None, 21\]"),
])
def test_invalid_run_is_not_judged_and_gives_one_reason(world, change, why):
    change(world.logs["new"][1])
    res = world.judge()
    assert res["판정"] is None and len(res["이유"]) == 1 and re.search(why, res["이유"][0]), res["이유"]
    text = swap.render(res, C)
    assert "판정하지 않음" in text and "미달" not in text and "가짜-" not in text
    assert all(swap.lf_sha256(p) in text for p in world.new)   # 버린 실행의 지문도 남긴다


@pytest.mark.parametrize("n", range(3))
def test_any_of_the_three_runs_can_be_invalid(world, n):
    row(load_duration_sec=2.4)(world.logs["new"][n])
    assert [x.split(": ")[1][:6] for x in world.judge()["이유"]] == ["모델 재적재"]


def test_load_of_exactly_one_second_is_not_a_reload_and_long_retry_is_shown(world):
    """설계 의도 6 — 재요청의 재적재는 무효로 잡지 못하므로 걸린 시간을 보인다."""
    log = world.logs["new"][1]
    row(load_duration_sec=1.0)(log)
    log["results"][0]["attempts"].append({"kind": "retry", "elapsed_sec": 9.0, "error_message": None})
    res = world.judge()
    assert misses(res) == [] and res["재요청"] == 9.0 and "재적재 의심): 9.0" in swap.render(res, C)


@pytest.mark.parametrize("group", swap.LOGS)
def test_changed_known_log_is_not_judged(world, group):
    """기존 기록 9개 — 셋 중 마지막 하나만 바뀌어도."""
    world.write()
    path = world.c["data"][f"{group}_logs"][2]
    with open(path, "a", encoding="utf-8") as f:
        f.write(" ")
    res = swap.judge(world.new, world.c)
    assert res["판정"] is None and res["이유"] == [f"지문이 기준 파일과 다릅니다: {path}"]


def test_changed_labels_are_not_judged(world):
    world.write()
    world.c["data"]["judge_sha256"] = "0"
    assert swap.judge(world.new, world.c)["이유"] == ["v18 개발셋이 없거나 지문이 기준 파일과 다릅니다"]


def test_changed_v16_labels_are_not_judged(world, tmp_path, monkeypatch):
    data = json.loads(V16_DEV.read_text(encoding="utf-8"))
    data["items"][0]["labels"]["risk"] = []
    (tmp_path / "v16.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(swap, "V16_DEV", tmp_path / "v16.json")
    assert world.judge()["이유"] == ["v16 정답표가 기존 기록을 만들 때와 다릅니다"]


def test_only_logs_inside_v18_out_are_judged(world, tmp_path):
    world.write()
    outside = tmp_path / "run_dev_1.json"
    outside.write_bytes(world.new[0].read_bytes())
    for bad in (outside, world.out / ".." / ".." / "run_dev_1.json", world.out / "없는_기록.json"):
        res = swap.judge([bad, *world.new[1:]], world.c)
        assert res["판정"] is None and len(res["이유"]) == 1 and "안에 있는 기록이 아닙니다" in res["이유"][0]
    assert swap.judge(world.new[:2], world.c)["이유"] == ["seed 가 [1, 11, 21] 하나씩이 아닙니다: [1, 11]"]
    assert swap.judge([*world.new, world.new[0]], world.c)["이유"] == ["seed 가 [1, 11, 21] 하나씩이 아닙니다: [1, 11, 21, 1]"]


def test_discarded_run_stays_next_to_its_rerun(world):
    """설계 의도 7 — 무효가 된 seed 11 을 지우지 않고 다시 돌려도 판정되고, 버린 기록의 지문과 이유가 남는다."""
    for n, log in enumerate(world.logs["new"]):
        log["warmup_runs"][0]["load_duration_sec"] = 2.0 + n
    world.write()
    broken = copy.deepcopy(world.logs["new"][1])
    row(load_duration_sec=2.4)(broken)
    (world.out / "run_dev_버림.json").write_text(json.dumps(broken, ensure_ascii=False), encoding="utf-8")
    (world.out / "run_dev_멀쩡.json").write_bytes(world.new[1].read_bytes())
    (world.out / "run_dev_잘림.json").write_text('{"metadata": {', encoding="utf-8")
    (world.out / "run_dev_다름.json").write_text("{}", encoding="utf-8")
    res = swap.judge(world.new[::-1], world.c)   # 넘기는 순서는 상관없다
    assert misses(res) == [] and len(res["기록"]) == 7 and res["첫 적재"]["지금"] == [2.0, 3.0, 4.0]
    why = {p.rsplit("_", 1)[1]: x for p, (_, x) in res["기록"].items()}
    assert "재적재" in why["버림.json"] and "까닭을 보고서에" in why["멀쩡.json"] and why["11.json"] == "넘긴 기록"
    assert "읽을 수 없는 기록" in why["잘림.json"] and "읽을 수 없는 기록" in why["다름.json"]
    assert {sha for sha, _ in res["기록"].values()} == {swap.lf_sha256(p) for p in world.out.iterdir()}
    bad = swap.judge([world.out / "run_dev_잘림.json", *world.new[1:]], world.c)   # 넘긴 기록이 깨졌을 때만 막는다
    assert bad["판정"] is None and "run_dev_잘림.json: 읽을 수 없는 기록입니다" in bad["이유"][0]


def test_command_prints_verdict_or_refusal(world, monkeypatch, capsys):
    world.write()
    args = ["--current", *map(str, world.new)]
    monkeypatch.setattr(swap, "load_criteria", lambda: world.c)
    assert swap.main(args) == 0 and "[2.2.0 모델 교체] 통과" in capsys.readouterr().out

    one(world, "candidate_v18", OTHER, 처리="CS 응대")
    world.write()
    assert swap.main(args) == 0   # 미달도 판정은 한 것이다
    text = capsys.readouterr().out
    assert f"[2.2.0 모델 교체] 미달 — {C['decision']['any_fail']}" in text and C["decision"]["swap_requires"] not in text
    assert "  미달  Q-1 처리 맞은 응답: 72 → 71" in text and text.count("  미달  ") == 1
    assert all(swap.lf_sha256(p) in text for p in world.new) and all(f"  기록만 · {k}: " in text for k in C["record_only"]["items"])
    assert "| 지표 | v16 지금 | v16 후보 | v18 지금 | v18 후보 |" in text and "가짜-" not in text

    def broken():
        raise ValueError("2.2.0 교체 기준 파일 오류 → 지문")
    monkeypatch.setattr(swap, "load_criteria", broken)   # 추적 기록 6개·기준 파일이 바뀐 경우
    assert swap.main(args) == 2 and "판정하지 않음\n  - 2.2.0 교체 기준 파일 오류" in capsys.readouterr().out


# ---- 실제 기록 — 계획 §2.2·§2.3 의 숫자 ----

def numbers(t: dict) -> tuple:
    return (*t["field_ok"].values(), t["core"], t["all_fields_ok"], swap.per100(sum(t["fix"].values()), t["n"]),
            *t["risk_miss"].values(), t["over_escalation"], t["strict"], round(t["latency_sec_mean"], 2))


PLAN_V16 = {   # 계획 §2.2 의 v16 두 칸
    "v16 지금": (764, 750, 961, 990, 624, 723, 449, 209, 199.0, 99, 0, 49, 105, 1200, 2.19),
    "v16 후보": (1084, 1046, 1079, 1035, 1013, 935, 832, 615, 84.0, 12, 6, 44, 125, 1198, 7.65),
}

NOTES_V16 = ["분류 63.7% → 90.3% · 재현 정보 82.5% → 86.3% · 발생 빈도 52.0% → 84.4%", "991 → 585", "2178 → 843", "105 → 125",
             "9 (새로 맞힌 문항 72)", "맞힌 문항 차이 +63, 구간 [+48, +78.975]"]
ALWAYS_V16 = "우선순위 31 · 모듈 18 · 처리 31 · 세 칸 모두 16 / 200문항"
BOOT_50 = "맞힌 문항 차이 +63, 구간 [+43.925, +79.175]"


def test_v16_numbers_of_the_plan(world):
    """저장소의 v16 기록 6개를 judge() 에 그대로 넣는다. 지금·후보가 뒤바뀌거나 seed 가 빠지면 숫자가 달라진다.

    S-3 — 후보의 X-2 6응답은 모두 D6-010 이고 R5·R9 가 함께 걸려 통과한다.
    """
    world.write()
    v16 = {k: v for k, v in D.items() if "_v16_" in k}
    world.c["data"] |= v16
    res = swap.judge(world.new, world.c)
    assert misses(res) == [] and res["checks"]["S-1 v16 X-1"][1] == "99 → 12"
    assert res["checks"]["S-3 v16 경고 없는 X-2"][1] == "0건 (경고가 붙은 X-2 6건)" and res["v16 X-2"] == {"D6-010 R0·R5·R9": 6}
    assert {k: numbers(res["표"][k]) for k in PLAN_V16} == PLAN_V16
    rows = {x.split(" | ")[0].strip("| "): x.split(" | ")[1:3] for x in swap.render(res, C).splitlines() if x.startswith("| ")}
    assert {k: rows[k] for k in ("재현 정보", "핵심 세 칸 모두 정답", "고칠 것 없음(여섯 칸 모두 정답)", "100건당 고칠 칸", "맞힌 문항", "X-1 / 해당 응답",
                                 "X-2 / 해당 응답", "X-3 / 해당 응답", "과잉 상신", "형식 완전 준수", "평균 지연(초)")} == {
        "재현 정보": ["990 (82.5%)", "1,035 (86.3%)"], "핵심 세 칸 모두 정답": ["449 (37.4%)", "832 (69.3%)"],
        "고칠 것 없음(여섯 칸 모두 정답)": ["209 (17.4%)", "615 (51.3%)"], "100건당 고칠 칸": ["199.0", "84.0"], "맞힌 문항": ["74", "137"],
        "X-1 / 해당 응답": ["99 / 324", "12 / 324"], "X-2 / 해당 응답": ["0 / 870", "6 / 870"], "X-3 / 해당 응답": ["49 / 186", "44 / 186"],
        "과잉 상신": ["105", "125"], "형식 완전 준수": ["1,200", "1,198"], "평균 지연(초)": ["2.19", "7.65"]}

    # 함께 적는 값 — 가짜 기록은 0 이 많아 v16 의 실제 값으로 계산을 확인한다. 문항 200개라 구간도 뭉치지 않는다
    now, new = (res["표"][k] for k in PLAN_V16)
    items, c = {i["id"]: i for i in swap.read(V16_DEV)["items"]}, copy.deepcopy(C)
    note = list(swap.notes(now, new, now, items, c).values())
    assert note[:6] == NOTES_V16 and note[7] == ALWAYS_V16
    c["timing"]["bootstrap"] = 50   # 적게 뽑으면 구간이 난수와 구간 폭에 민감해져 seed·95%·뽑는 개수가 바뀌면 드러난다
    assert swap.notes(now, new, now, items, c)["문항 부트스트랩 95% 구간"] == BOOT_50


@pytest.mark.skipif(not V18_DEV_MERGED.is_file(), reason="v18 개발셋은 저장소에 없음")
def test_v18_candidate_numbers_of_the_plan():
    """건수만 비교한다. 실패해도 문항 번호나 글이 나오지 않게 집계 값만 assert 에 넣는다."""
    items, f = {i["id"]: i for i in swap.read(V18_DEV_MERGED)["items"]}, swap.fix_tables()
    S = [swap.scored(p, items, f["rules"], f["injection"], f["conflict"], V18_DEV_MERGED) for p in D["candidate_v18_logs"]]
    fingerprints = [swap.lf_sha256(ROOT / p) for p in D["candidate_v18_logs"]]
    assert fingerprints == D["candidate_v18_sha256"]
    new, plain = swap.tally([s["rows"] for s in S], items, C["quality"]), swap.without_fix(S, items, C["quality"])
    assert numbers(new) == (574, 551, 590, 312, 606, 415, 293, 146, 176.7, 0, 0, 0, 51, 720, 6.53)
    short = [(t["field_ok"]["처리"], t["core"], sum(t["fix"].values()), len(t["right"])) for t in (new, plain)]
    assert short == [(415, 293, 1272, 46), (367, 245, 1320, 39)]
    note = swap.notes(plain, new, plain, items, C)
    assert [note[k].split(" → ")[1] for k in ("한 칸이라도 고쳐야 하는 응답 수", "재현 정보를 뺀 다섯 칸의 고칠 칸 수", "과잉 상신")] == ["574", "864", "51"]
    text = "\n".join([*swap.table({"후보": new}), *note.values()])
    shown = sum(i in text for i in items)
    assert shown == 0 and "세 칸 모두 44 / 120문항" in text
