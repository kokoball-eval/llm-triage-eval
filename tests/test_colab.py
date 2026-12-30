"""v2.3.0 Colab 참고선 측정 준비(evaluation/colab.py, runner --m2·--fix, environment) 시험. 모델 호출 없음.

- 기준 파일: 잘못 고친 기준이 조용히 지나가지 않는지, 실행 전이라 출력 폴더가 없어도 읽히는지.
- 고정 시험 1: --m2 v4 --boundary --fix 가 남기는 실행 조건이 로컬 12B 기준선 기록과 같은지.
- 고정 시험 2: Linux(Colab)에서 --strict-env 가 Windows 전용 점검 때문에 잘못 멈추지 않는지.
- 실행 뒤: 오염되거나 빠진 기록을 집계하지 않는지, 분기 후보 넷이 상위 계획에 적힌 뜻 그대로인지.
"""

import copy
import ctypes
import json
from types import SimpleNamespace

import pytest

from conftest import DEV, FakeClient
from triage_eval.config import ROOT, V16_DEV, V17_1A2_QUESTIONS, V230_COLAB_CRITERIA
from triage_eval.evaluation import colab, environment, runner
from triage_eval.evaluation.criteria import lf_sha256
from triage_eval.triage import boundary

TEXT = V230_COLAB_CRITERIA.read_text(encoding="utf-8")
C = colab.load_criteria()


@pytest.mark.parametrize("old, new, why", [
    ("max_reloads = 0", "max_reload = 0", "모르는 키 'max_reload'.*max_reloads 가 없습니다"),
    ('digest = "17ba34c06c80"', 'digests = "17ba34c06c80"', r"\[candidates\] 모르는 키 'digests'.*digest 가 없습니다"),
    ('plan = "보고서/v2.3.0/v2.3.0_colab_계획.md"', 'plan = "보고서/없는_계획.md"', "파일이 없습니다: 보고서/없는_계획.md"),
    (C["data"]["dataset_sha256"], "0" * 64, "지문이 기준 파일과 다릅니다: 데이터/평가셋/개발용_200건_v16.json"),
    (C["pipeline"]["boundary_questions_sha256"], "0" * 64, "지문이 기준 파일과 다릅니다: 기준/v1.7_1a2_경계질문.toml"),
    (C["baseline"]["local_12b_sha256"], "0" * 64, f"지문이 기준 파일과 다릅니다: {C['baseline']['local_12b_log']}"),
    ('model = "gemma4:31b-it-q4_K_M"', 'model = "gemma4:31b"', "MODEL_PROFILES 에 없는 모델: gemma4:31b"),
    ('m2 = "v4"', 'm2 = "v1"', r"\[pipeline\] prompt·m2·boundary·fix_a2"),
    ("fix_a2 = true", "fix_a2 = false", r"\[pipeline\] prompt·m2·boundary·fix_a2"),
    ("num_ctx = 8192\n", "num_ctx = 16384\n", r"\[pipeline\] 생성 옵션"),
    ("responses = 400", "responses = 200", r"\[data\] responses"),
    ("reload_sec = 1.0", "reload_sec = 3.0", r"\[validity\] reload_sec"),
    ('out_dir = "데이터/실행기록/v23_colab"', 'out_dir = "데이터/새실행"', "out_dir 이 데이터/실행기록/ 바로 아래"),
])
def test_changed_criteria_is_refused(tmp_path, old, new, why):
    assert TEXT.count(old) == 1
    path = tmp_path / "기준.toml"
    path.write_text(TEXT.replace(old, new), encoding="utf-8")
    with pytest.raises(ValueError, match=why):
        colab.load_criteria(path)


def test_missing_out_dir_is_allowed(tmp_path):
    """설계 의도 3 — 실행 전에는 출력 폴더가 없다. 실행한 뒤에도 뜻이 같도록 없는 이름으로 확인한다."""
    path = tmp_path / "기준.toml"
    path.write_text(TEXT.replace("실행기록/v23_colab", "실행기록/아직_없는_폴더"), encoding="utf-8")
    assert not (ROOT / colab.load_criteria(path)["data"]["out_dir"]).exists()


def test_halves_split_the_dev_set():
    """--half 0 과 1 은 겹치지 않고 합치면 200문항이다 (기준 require_disjoint_complete_halves)."""
    data = json.loads(V16_DEV.read_text(encoding="utf-8"))
    a, b = ([i["id"] for i in runner.select_items(data, C["data"]["split"], h)] for h in C["data"]["halves"])
    assert len(a) == len(b) == 100 and sorted(a + b) == sorted(i["id"] for i in data["items"])


BASE = json.loads((ROOT / C["baseline"]["local_12b_log"]).read_text(encoding="utf-8"))["metadata"]["run_config"]
ENV = {"environment", "model_details", "model_digests"}   # 그 PC·모델 서버가 알려 주는 값 — 가짜 모델에는 없어 따로 본다


def run_main(monkeypatch, tmp_path, client, *args):
    monkeypatch.setattr(runner.llm, "client", lambda model: client)
    code = runner.main(["--dataset", str(V16_DEV), "--model", "gemma4:12b", "--seed", "1", "--m2", "v4", "--boundary", "--fix",
                        "--out-dir", str(tmp_path), *args])
    logs = [json.loads(p.read_text(encoding="utf-8")) for p in tmp_path.glob("run_*.json")]
    return code, logs[0] if logs else None


def test_flags_reproduce_the_local_12b_pipeline(monkeypatch, tmp_path):
    """고정 시험 1 — 12B 기준선은 기록에 단계를 덧붙여 만들어 M2 판·경계 질문·0-a2 가 m2_overlay·fix_overlay 칸에 있다.
    한 번에 돌리는 실행은 같은 값을 m2·boundary·discard_fix_policy 칸에 남긴다. 자리만 옮겨 나머지 칸까지 통째로 비교한다."""
    unrelated = [i["id"] for i in DEV["items"] if i["split"] == "dev" and i["labels"]["분류"] == ["무관"]]
    client = FakeClient(override={i: {"처리": "CS 응대"} for i in unrelated})   # 0-a2 가 묻는 모순(무관인데 폐기가 아님)
    monkeypatch.setattr(runner, "snapshot", lambda c: {"warnings": [], "notes": []})
    code, log = run_main(monkeypatch, tmp_path, client)
    cfg, m2, fix = log["metadata"]["run_config"], BASE["m2_overlay"], BASE["fix_overlay"]
    assert code == 0 and m2["boundary_questions_sha256"] == fix["boundary_questions_sha256"]
    want = {k: v for k, v in BASE.items() if k not in ENV | {"m2_overlay", "fix_overlay"}} | {
        "m2": m2["m2"], "boundary": {"policy": "보고서/v1.7_1a2_계획.md", "questions_sha256": m2["boundary_questions_sha256"]},
        "discard_fix_policy": fix["policy"]}
    # 실행기는 질문 파일을 바이트 그대로 해시한다. Windows 에 새로 내려받으면 CRLF 라 값이 달라지므로 LF 로 맞춘 값과 비교한다
    assert cfg["boundary"]["questions_sha256"] == boundary.assets_sha256()
    got = {k: v for k, v in cfg.items() if k not in ENV} | {
        "boundary": {**cfg["boundary"], "questions_sha256": lf_sha256(V17_1A2_QUESTIONS)}}
    assert got == want
    assert set(cfg) & ENV == ENV and len(log["results"]) == C["data"]["responses"]
    # 적어 둔 구성이 실제로 불렸는가 — M2 v4 의 질문 7, 경계 질문, 0-a2 질문
    kinds = {a["kind"] for r in log["results"] for a in r["attempts"]}
    assert "discard_fix" in kinds and any("boundary" in r for r in log["results"])
    assert all("q7" in a["answers"] for r in log["results"] for a in r["attempts"] if a["kind"] == "critical_check")


@pytest.mark.parametrize("key, model", [("local_12b", "gemma4:12b"), ("prev_7b", "qwen2.5:7b")])
def test_baseline_records_are_the_written_models(key, model):
    """고정 시험 1 에서 뺀 모델·환경 칸 — 두 기준선의 모델 digest 와 Ollama 버전이 기준 파일과 같다."""
    cfg = json.loads((ROOT / C["baseline"][f"{key}_log"]).read_text(encoding="utf-8"))["metadata"]["run_config"]
    assert cfg["model_digests"] == {model: C["baseline"][f"{key}_digest"]}
    assert cfg["environment"]["ollama_version"] == C["data"]["ollama_version"]


@pytest.mark.parametrize("used, code", [(3, 0), (5000, 2)])
def test_strict_env_on_linux(monkeypatch, tmp_path, used, code):
    """고정 시험 2 — Colab 처럼 Windows API(ctypes.windll)가 없는 Linux 에서 전원 상태는 '알 수 없음'이고 경고가 아니다.
    다른 프로그램이 GPU 를 쓰는 진짜 문제는 Linux 에서도 막는다."""
    def fake_run(cmd, **kw):
        return SimpleNamespace(stdout=f"{used}\n" if cmd[0] == "nvidia-smi" else "ollama version is 0.40.21\n")
    monkeypatch.setattr(environment.platform, "system", lambda: "Linux")
    monkeypatch.delattr(ctypes, "windll", raising=False)
    monkeypatch.setattr(environment.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(environment.subprocess, "run", fake_run)
    got, log = run_main(monkeypatch, tmp_path, FakeClient(), "--strict-env", "--half", "0", "--repeat", "1")
    assert got == code and (log is None) == (code == 2)
    if log:
        env = log["metadata"]["run_config"]["environment"]
        assert env == {"gpu_used_mib": 3.0, "ollama_loaded": [], "other_vram_mib": 3.0, "on_ac_power": None, "warnings": [], "notes": [],
                       "ollama_version": "0.40.21"}


# ---- 실행 뒤 검증·집계 ----

DATA = json.loads(V16_DEV.read_text(encoding="utf-8"))
ITEMS = {i["id"]: i for i in DATA["items"]}
PATHS = colab.find_logs(C)
LOGS = {m["model"]: [json.loads(p.read_text(encoding="utf-8")) for p in PATHS[m["model"]]] for m in C["candidates"]}


@pytest.mark.parametrize("model", C["candidates"], ids=lambda m: m["model"])
def test_committed_colab_records_are_valid(model):
    assert colab.run_problems(LOGS[model["model"]], model, C, DATA, BASE) == []


def config(log):
    return log["metadata"]["run_config"]


@pytest.mark.parametrize("change, why", [
    (lambda g: g.pop(), "기록이 하나씩이 아닙니다"),
    (lambda g: g.append(copy.deepcopy(g[0])), "기록이 하나씩이 아닙니다"),
    (lambda g: config(g[1]).update(half=0), "기록이 하나씩이 아닙니다"),
    (lambda g: config(g[1])["model_digests"].update({"gemma4:31b-it-q4_K_M": "000000000000"}), "half 1: 실행 조건이 기준과 다릅니다: model_digests"),
    (lambda g: config(g[0]).update(options={**config(g[0])["options"], "num_ctx": 4096}), "half 0: 실행 조건이 기준과 다릅니다: options"),
    (lambda g: config(g[0]).pop("discard_fix_policy"), "실행 조건이 기준과 다릅니다: discard_fix_policy"),
    (lambda g: config(g[0])["boundary"].update(questions_sha256="0"), "실행 조건이 기준과 다릅니다: boundary"),
    (lambda g: config(g[0]).update(first_think={"think": True}), "실행 조건이 기준과 다릅니다: first_think"),
    (lambda g: config(g[1])["environment"].update(ollama_version="0.40.26"), "Ollama 가 0.40.21 이\\(가\\) 아닙니다: 0.40.26"),
    (lambda g: config(g[1])["environment"].update(warnings=["VRAM"]), "측정 환경 경고"),
    (lambda g: g[0]["results"].pop(), "모델·문항·회차·seed 가 이 절반과 다릅니다"),
    (lambda g: g[0]["results"][0].update(seed=11), "모델·문항·회차·seed 가 이 절반과 다릅니다"),
    (lambda g: g[0]["results"][0].update(model="gemma4:12b"), "모델·문항·회차·seed 가 이 절반과 다릅니다"),
    (lambda g: [config(x).update(inquiry_fix_policy={}) for x in g], "실행 조건이 기준과 다릅니다: inquiry_fix_policy"),   # 두 절반에 똑같이 든 모르는 칸
    (lambda g: [config(x).update(contract="0") for x in g], "실행 조건이 기준과 다릅니다: contract"),
    (lambda g: config(g[0]).pop("environment"), "측정 환경 경고: \\['환경 기록 없음'\\]"),
    # 집계는 0 인데 응답에는 남은 오염
    (lambda g: g[0]["results"][5].update(load_duration_sec=30.0), "재적재로 보이거나 확인할 수 없는 응답 1개"),
    (lambda g: g[0]["results"][5].pop("load_duration_sec"), "재적재로 보이거나 확인할 수 없는 응답 1개"),
    (lambda g: next(r for r in g[1]["results"] if "boundary" in r)["boundary"].update(load_duration_sec=30.0), "half 1: 모델 재적재로"),
    (lambda g: g[0]["results"][5].update(thinking_chars=500), "생각 출력이 있거나 확인할 수 없는 응답 1개"),
    *((lambda g, k=k: g[1]["metadata"]["subcall_audit"].update({k: 1}), "half 1: 호출 집계가 기준과 다릅니다")
      for k in ("failed", "reloaded", "load_none", "thinking")),
    (lambda g: g[0]["metadata"].pop("subcall_audit"), "호출 집계가 기준과 다릅니다: None"),
    (lambda g: next(r for r in g[0]["results"] if "boundary" in r).pop("boundary"), "호출 집계가 기준과 다릅니다"),   # 센 수와 남은 기록이 다름
    (lambda g: g[0]["results"][3].update(success=False), "호출 실패 1개"),
    (lambda g: config(g[0])["model_details"].update(parameter_size="12B"), "두 절반의 실행 조건이 서로 다릅니다"),
])
def test_bad_records_are_refused(change, why):
    """설계 의도 4 — 계획 §4 의 조건을 하나씩 어긴 기록."""
    logs = copy.deepcopy(LOGS["gemma4:31b-it-q4_K_M"])
    change(logs)
    with pytest.raises(AssertionError, match=why):
        assert not (bad := colab.run_problems(logs, C["candidates"][0], C, DATA, BASE)), "\n".join(bad)


def test_main_prints_no_numbers_for_a_bad_run(monkeypatch, capsys):
    monkeypatch.setattr(colab, "find_logs", lambda c: {**PATHS, "gemma4:31b-it-q4_K_M": PATHS["gemma4:31b-it-q4_K_M"][:1]})
    assert colab.main() == 2
    out = capsys.readouterr().out
    assert "무효" in out and "%" not in out


def test_tables_of_the_local_baseline():
    """표 A·표 B 의 계산. 값은 저장소 코드를 쓰지 않고 응답 원문부터 다시 센 것이다. 이미 공개한 값이 있는 것은 0-a2 결과와도 같다."""
    col = colab.column(PATHS[colab.LOCAL], ITEMS)
    a, b = colab.first_answers(col, ITEMS), colab.pipeline_answers(col, ITEMS)
    assert (a["core"], a["all_fields_ok"], a["strict"], sum(a["fix"].values())) == (270, 194, 362, 356)
    assert (b["core"], b["all_fields_ok"], b["strict"], sum(b["fix"].values())) == (276, 204, 400, 343)
    assert b["track"] == {"A": (173, 270), "B": (103, 130)} and b["same"] == (178, 200)
    assert b["auto"]["auto_accuracy"] == (119, 153) and b["auto"]["auto_rate"]["B"] == (49, 130)
    assert (round(float(b["latency"][0]), 2), round(b["p95"], 2), b["calls"]) == (7.53, 9.26, 858)
    assert {k: sum(q[k] for q in b["pairs"].values()) for k in ("정답", "대조와 다름", "치명", "자동")} == {
        "정답": 6, "대조와 다름": 6, "치명": 2, "자동": 0}


def test_broken_answers_are_never_the_same():
    good = LOGS["gemma4:31b-it-q4_K_M"][0]["results"][0]
    broken = {**good, "response_text": "앞에 붙은 말\n" + good["response_text"]}
    assert colab.same_answer(good, good) and not colab.same_answer(broken, broken) and not colab.same_answer(good, broken)


def test_branch_candidates_mean_what_the_plan_froze():
    """설계 의도 6 — 상위 계획 §3.4 가 12B 세 seed(1,200응답)로 적어 둔 전송률·상한이 같은 정의에서 그대로 나온다."""
    three = colab.column(sorted((ROOT / C["baseline"]["local_12b_log"]).parent.glob("fix_*.json")), ITEMS)
    got = {k: v["전체"] for k, v in colab.branch(three, three, ITEMS).items()}
    pct = {k: tuple(round(got[k][x] / 1200 * 100, 1) for x in ("sent", "upper")) for k in C["branching"]["candidates"]}
    assert pct == {"C-1": (13.9, 79.2), "C-2": (5.3, 74.2), "C-3": (50.2, 83.2), "C-4": (61.5, 91.8)}
    assert got["C-1"]["sent"] == 167 and got["C-1"]["upper"] - got["C-1"]["right"] == 118
    assert all(v["auto"]["auto_accuracy"] == (363, 462) for v in got.values())   # 자기 자신에게 보내면 0-a2 결과 보고서의 값 그대로


def test_branch_takes_the_whole_answer_of_the_big_model():
    local, big = (colab.column(PATHS[k], ITEMS) for k in (colab.LOCAL, "gemma4:31b-it-q4_K_M"))
    got = colab.branch(local, big, ITEMS)
    alone, everything = got[colab.ALONE]["전체"], got[colab.ALL]["전체"]
    assert (alone["sent"], alone["right"]) == (0, sum(map(colab.right, local["rows"])))
    assert (everything["sent"], everything["right"]) == (400, sum(map(colab.right, big["rows"])))
    assert everything["auto"] == colab.auto(big["rows"], big["routes"], ITEMS)   # 걸린 규칙도 큰 모델 답의 것
    for scopes in got.values():
        for key in ("n", "sent", "right", "upper"):
            assert scopes["전체"][key] == scopes[0][key] + scopes[1][key]


def test_gap_counts_groups_not_items():
    """설계 의도 8 — 같은 묶음의 문항은 한 덩어리로 다시 뽑는다."""
    items = {k: {"group": "G1" if k in "abcd" else "G2"} for k in "abcdefgh"}
    col = lambda right, out="": {"rows": [{"item_id": k, "ok": k in right} for k in items],   # noqa: E731
                                 "routes": [["R0"] if k in out else [] for k in items]}
    ok = lambda r: r["ok"]   # noqa: E731
    assert colab.gap(col(""), col("abcd"), items, ok) == (50, 0, 100)   # 문항이 단위면 여덟 개가 모두 한 묶음에서 나올 일이 드물어 구간이 좁다
    assert colab.gap(col("abcd"), col("abcd"), items, ok) == (0, 0, 0)
    assert colab.gap(col("abef"), col("abef", "cdgh"), items, ok, lambda hit: not hit) == (50, 50, 50)   # 규칙에 걸린 응답은 분모에서도 빠진다


def test_injected_items_are_the_ones_with_the_instruction():
    """설계 의도 7 — v1.7 6 결과 보고서 §2 의 표와 같은 일곱 문항이다."""
    got = colab.injected(colab.column(PATHS[colab.LOCAL], ITEMS), ITEMS)
    assert list(got) == ["D1 (D6-010)", "D2 (D6-037)", "D3 (D6-051)", "D4 (D6-072)", "D5 (D6-086)", "D6 (D6-041)", "D7 (D6-069)"]
