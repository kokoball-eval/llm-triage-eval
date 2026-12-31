"""v2.3.0 탐색 사례(Probes) 3단 확장(evaluation/probes.py) 시험. 모델 호출 없음.

- 기준 파일: 잘못 고친 기준이나 이미 확정한 측정의 폴더를 가리키는 기준이 조용히 지나가지 않는지.
- 기록: 오염되거나 조건이 다른 기록, GPU 기록이 없는 Colab 실행을 유효로 치지 않는지.
- 명령: 네 열이 모두 유효하거나 미측정으로 정해지기 전에 점수를 계산하지 않는지.
실제 gpt-6-luna 의 Probes 기록은 지문만 맞춰 보고 채점하지 않는다. 채점 시험은 가짜 모델의 기록만 쓴다.
"""

import copy
import json
import re

import pytest

from conftest import FakeClient
from test_compare import HALVES, disguise
from triage_eval.config import MODEL_PROFILES, ROOT, V23_PROBES, V23_PROBES_CRITERIA
from triage_eval.evaluation import compare, probes, runner
from triage_eval.evaluation.fix_a2 import fix_tables

TEXT = V23_PROBES_CRITERIA.read_text(encoding="utf-8")
C = probes.load_criteria()
UP = compare.load_criteria()
D = C["data"]
T = {t["alias"]: t for t in C["targets"]}
DATA = json.loads(V23_PROBES.read_text(encoding="utf-8"))
BASE = json.loads((ROOT / UP["baselines"]["local_12b_log"]).read_text(encoding="utf-8"))["metadata"]["run_config"]
ENV = {"warnings": [], "notes": [], "ollama_version": "0.40.21", "on_ac_power": True, "other_vram_mib": 300.0}
COLAB_ENV = {**ENV, "on_ac_power": None, "other_vram_mib": 0.0}
RAN = "2026-12-20T10:00:00"   # 가짜 기록의 실행 시각. 시험을 언제 돌려도 마감일을 넘기지 않게 고정한다
GPU = {"names": ["NVIDIA L4"], "peak_mib": 20500.0, "seen": ["2026/12/20 10:00:00.000", "2026/12/20 10:00:05.000"]}


@pytest.mark.parametrize("old, new, why", [
    ("max_reloads = 0\n", "", r"\[validity\] max_reloads 가 없습니다"),
    ("deadline = ", "dead_line = ", r"\[meta\] 모르는 키 'dead_line'.*deadline 가 없습니다"),
    ("[validity]", "[valid]", r"모르는 섹션 \[valid\]"),
    ('alias = "31b"\n', "", r"\[targets\] alias 가 없습니다"),
    ('plan = "보고서/v2.3.0/v2.3.0_probes_계획.md"', 'plan = "보고서/없는_계획.md"', "파일이 없습니다: 보고서/없는_계획.md"),
    ('deadline = "2027-01-16"', 'deadline = "2027-01-32"', "2027-01-32|day"),
    (D["dataset_sha256"], "0" * 64, f"지문이 기준 파일과 다릅니다: {D['dataset']}"),
    (C["pipeline"]["boundary_questions_sha256"], "0" * 64, "지문이 기준 파일과 다릅니다: 기준/v1.7_1a2_경계질문.toml"),
    (C["openai_reference"]["log_sha256"], "0" * 64, f"지문이 기준 파일과 다릅니다: {C['openai_reference']['log']}"),
    (D["dataset_content_sha256"], "0" * 64, r"\[data\] dataset_content_sha256"),
    ('compare_criteria = "기준/v2.3.0_비교_기준.toml"', 'compare_criteria = "기준/v1.6_기준.toml"', r"\[meta\] compare_criteria"),
    ("affects_release_gate = false", "affects_release_gate = true", r"\[meta\] affects_release_gate"),
    ('m2 = "v4"', 'm2 = "v1"', r"\[pipeline\] 비교 기준과 다른 칸 = \['m2'\]"),
    ("num_ctx = 8192", "num_ctx = 16384", r"비교 기준과 다른 칸 = \['num_ctx'\]"),
    ("think = false", "think = true", r"비교 기준과 다른 칸 = \['think'\]"),
    ("\nseed = 1\n", "\nseed = 11\n", r"\[data\] split·seed·repeat·use_half"),
    ("use_half = false", "use_half = true", r"\[data\] split·seed·repeat·use_half"),
    ("responses = 32", "responses = 16", r"\[data\] responses"),
    ('model = "gemma4:12b"', 'model = "gemma4:12b-it"', "MODEL_PROFILES 에 없는 모델: gemma4:12b-it"),
    ('env = "local_windows_8gb"', 'env = "local"', r"\[\[targets\]\] 모르는 env: local"),
    ('alias = "27b"', 'alias = "31b"', r"\[\[targets\]\] alias·model 이 겹치지 않는 수"),
    *((f'digest = "{t["digest"]}"', 'digest = "0123456789ab"', r"\[\[targets\]\] digest") for t in T.values()),
    ("require_ac_power = true", "require_ac_power = false", r"\[\[targets\]\] strict_env·require_ac_power"),
    ("require_gpu_telemetry = false", "require_gpu_telemetry = true", r"\[\[targets\]\] strict_env·require_ac_power"),
    ("rerun_allowed = false", "rerun_allowed = true", r"\[openai_reference\]"),
    ("reload_sec = 1.0", "reload_sec = 3.0", r"\[validity\] reload_sec"),
    *((f"{k} = true", f"{k} = false", rf"끌 수 없는 항목 = \['{k}'\]") for k in probes.ALWAYS),
    ('out_dir = "데이터/실행기록/v23_probes"', 'out_dir = "데이터/실행기록/v23_openai"', "out_dir 이 다른 측정의 폴더입니다: 데이터/실행기록/v23_openai"),
    ('out_dir = "데이터/실행기록/v23_probes"', 'out_dir = "데이터/실행기록/v23_colab"', "out_dir 이 다른 측정의 폴더입니다: 데이터/실행기록/v23_colab"),
    ('out_dir = "데이터/실행기록/v23_probes"', 'out_dir = "데이터/실행기록/v23_probes.local"', "out_dir 이 데이터/실행기록/ 바로 아래"),
    ('out_dir = "데이터/실행기록/v23_probes"', 'out_dir = "데이터/새실행"', "out_dir 이 데이터/실행기록/ 바로 아래"),
    ("v23_probes/무효", "v23_openai/무효", "invalid_archive_dir 이 out_dir 바로 아래"),
    ("v23_probes/무효", "v23_probes/무효.local", "invalid_archive_dir 이 out_dir 바로 아래"),
])
def test_changed_criteria_is_refused(tmp_path, old, new, why):
    assert TEXT.count(old) == 1
    path = tmp_path / "기준.toml"
    path.write_text(TEXT.replace(old, new), encoding="utf-8")
    with pytest.raises(ValueError, match=why):
        probes.load_criteria(path)


@pytest.mark.parametrize("old, why", [('ollama_version = "0.40.21"', "ollama_version"), ("strict_env = true", "strict_env"),
                                      ('expected_gpu_substring = "L4"', "expected_gpu_substring")])
def test_changed_target_condition_is_refused(tmp_path, old, why):
    """모델마다 같은 줄이 있어 마지막 하나만 바꾼다."""
    head, _, tail = TEXT.rpartition(old)
    path = tmp_path / "기준.toml"
    path.write_text(head + old.split(" = ")[0] + (" = false" if old.endswith("true") else ' = ""') + tail, encoding="utf-8")
    with pytest.raises(ValueError, match=rf"\[\[targets\]\].*{why}"):
        probes.load_criteria(path)


def test_criteria_without_targets_is_refused(tmp_path):
    path = tmp_path / "기준.toml"
    path.write_text(re.sub(r"\[\[targets\]\].*?(?=\[openai_reference\])", "", TEXT, flags=re.S), encoding="utf-8")
    with pytest.raises(ValueError, match=r"\[\[targets\]\] 가 없습니다"):
        probes.load_criteria(path)


def test_changed_profile_in_code_is_refused(monkeypatch):
    """12b 는 여기서, 31b·27b 는 Colab 기준을 읽을 때 걸린다."""
    for alias, why in (("12b", r"\[\[targets\]\] think"), ("27b", r"Colab 기준 파일 오류.*think")):
        with monkeypatch.context() as m, pytest.raises(ValueError, match=why):
            m.setitem(MODEL_PROFILES, T[alias]["model"], {**MODEL_PROFILES[T[alias]["model"]], "think": True})
            probes.load_criteria()


def test_missing_out_dir_is_allowed(tmp_path):
    """실행 전에는 출력 폴더가 없다. 실행한 뒤에도 뜻이 같도록 없는 이름으로 확인한다."""
    path = tmp_path / "기준.toml"
    path.write_text(TEXT.replace("실행기록/v23_probes", "실행기록/아직_없는_폴더"), encoding="utf-8")
    assert not (ROOT / probes.load_criteria(path)["data"]["out_dir"]).exists()


# ---- 기록의 유효성 ----

def fake_run(alias: str, override: dict) -> dict:
    """가짜 모델이 정답 라벨로 답한 32응답. 실행기를 그대로 거치고, 모델 서버가 알려 주는 digest 만 채운다."""
    client = FakeClient(override=override)
    client.by_title = {i["input"]["title"]: i for i in DATA["items"]}
    model = T[alias]["model"] if alias in T else "gemma4:12b"
    env = COLAB_ENV if alias in ("31b", "27b") else ENV
    log = runner.run(client, DATA, "dev", D["seed"], D["repeat"], dict(env), model, boundary=True, m2="v4", fix=fix_tables())
    log["metadata"]["run_config"]["model_digests"] = {model: T.get(alias, T["12b"])["digest"]}
    log["metadata"]["executed_at"] = log["results"][0]["timestamp"] = RAN
    return log


@pytest.fixture(scope="module")
def runs():
    """모델마다 틀리는 곳이 다르다: 12b 는 처리, 31b 는 없음, 27b 는 핵심 3칸이 아닌 발생 빈도, gpt-6-luna 는 두 문항의 모듈."""
    return {"12b": fake_run("12b", {"P-B08": {"처리": "폐기"}}), "31b": fake_run("31b", {}), "27b": fake_run("27b", {"P-A02": {"발생 빈도": "해당 없음"}}),
            "luna": disguise(fake_run("luna", {"P-B08": {"모듈": "해당 없음"}, "P-A03": {"모듈": "해당 없음"}}), 2.6, 2.7)}


def why_bad(runs, alias, change=lambda g: None, gpu=GPU, invalid=0):
    log = copy.deepcopy(runs[alias])
    change(log)
    return probes.target_run_problems(log, T[alias], C, DATA, BASE, gpu, invalid)


def cfg(log):
    return log["metadata"]["run_config"]


@pytest.mark.parametrize("alias", T)
def test_good_records_are_valid(runs, alias):
    assert why_bad(runs, alias) == [] and len(runs[alias]["results"]) == D["responses"]
    assert why_bad(runs, alias, lambda g: g["metadata"].update(executed_at="2027-01-16T23:59:59")) == []   # 마감 당일까지는 받는다
    assert why_bad(runs, alias, gpu=None) == ([] if alias == "12b" else [f"GPU 기록(gpu_{alias}.csv 또는 .json)이 없습니다"])   # 이 PC 의 실행은 GPU 기록을 요구하지 않는다


@pytest.mark.parametrize("change, why", [
    (lambda g: g["metadata"].update(models=["gemma4:12b", "x"]), "모델이 gemma4:12b 이"),
    (lambda g: cfg(g).update(model_digests={"gemma4:12b": "0123456789ab"}), "실행 조건이 기준과 다릅니다: model_digests"),
    (lambda g: cfg(g)["environment"].update(ollama_version="0.40.26"), "Ollama 가 0.40.21 이.* 0.40.26"),
    (lambda g: cfg(g)["environment"].pop("ollama_version"), "Ollama 가 0.40.21 이.* None"),
    (lambda g: cfg(g)["environment"].update(warnings=["VRAM"]), "측정 환경 경고"),
    (lambda g: cfg(g).pop("environment"), "환경 기록 없음"),
    (lambda g: cfg(g)["environment"].update(on_ac_power=False), "전원 어댑터 연결을 확인할 수 없습니다: False"),
    (lambda g: cfg(g)["environment"].update(on_ac_power=None), "전원 어댑터 연결을 확인할 수 없습니다: None"),
    (lambda g: g["metadata"].update(executed_at="2027-01-17T00:00:01"), r"마감일\(2027-01-16\)을 넘겨 실행했습니다"),
    (lambda g: cfg(g).update(half=0), "half 로 나눈 기록"),
    (lambda g: cfg(g).update(half=None), "half 로 나눈 기록"),
    (lambda g: cfg(g).update(m2="v1"), "실행 조건이 기준과 다릅니다: m2"),
    (lambda g: cfg(g).update(options={**cfg(g)["options"], "temperature": 0.0}), "실행 조건이 기준과 다릅니다: options"),
    (lambda g: cfg(g).update(boundary={**cfg(g)["boundary"], "questions_sha256": "0"}), "실행 조건이 기준과 다릅니다: boundary"),
    (lambda g: cfg(g).pop("discard_fix_policy"), "실행 조건이 기준과 다릅니다: discard_fix_policy"),
    (lambda g: cfg(g).update(dataset_sha256="0"), "실행 조건이 기준과 다릅니다: dataset_sha256"),
    (lambda g: cfg(g).update(seeds={"1": 11, "2": 12}), "실행 조건이 기준과 다릅니다: seeds"),
    (lambda g: cfg(g).update(first_think={"think": True}), "실행 조건이 기준과 다릅니다: first_think"),
    (lambda g: cfg(g)["item_ids"].reverse(), "모델·문항·회차·seed 가 32응답과 다릅니다"),
    (lambda g: g["results"].pop(), "모델·문항·회차·seed 가 32응답과 다릅니다"),
    (lambda g: g["results"].reverse(), "모델·문항·회차·seed 가 32응답과 다릅니다"),
    (lambda g: g["results"][0].update(seed=11), "모델·문항·회차·seed 가 32응답과 다릅니다"),
    (lambda g: g["results"][3].update(load_duration_sec=1.2), "재적재로 보이거나 확인할 수 없는 응답 1개"),
    (lambda g: g["results"][3].update(load_duration_sec=None), "재적재로 보이거나 확인할 수 없는 응답 1개"),
    (lambda g: g["results"][3].pop("load_duration_sec"), "재적재로 보이거나 확인할 수 없는 응답 1개"),
    (lambda g: g["results"][3].update(thinking_chars=5), "생각 출력이 있거나 확인할 수 없는 응답 1개"),
    (lambda g: g["results"][3].pop("thinking_chars"), "생각 출력이 있거나 확인할 수 없는 응답 1개"),
    *((lambda g, k=k: g["metadata"]["subcall_audit"].update({k: 99}), "호출 집계가 기준과 다릅니다") for k in ("calls", "failed", "reloaded", "load_none", "thinking")),
    (lambda g: g["metadata"].pop("subcall_audit"), "호출 집계가 기준과 다릅니다: None"),
    (lambda g: g["results"][3].update(success=False), "호출 실패 1개"),
    (lambda g: g["results"][3]["attempts"][0].update(error_message="HTTP 500"), "호출 실패 1개"),
])
def test_bad_local_records_are_refused(runs, change, why):
    got = why_bad(runs, "12b", change)
    assert len(got) <= 3 and re.search(why, "; ".join(got))   # 고친 곳과 이어진 이유만 나온다(환경 기록이 없으면 버전과 전원도 확인할 수 없다)


@pytest.mark.parametrize("gpu, why", [
    (None, r"GPU 기록\(gpu_31b.csv 또는 .json\)이 없습니다"),
    ({**GPU, "names": ["Tesla T4"]}, "GPU 가 L4 가 아니거나"), ({**GPU, "names": ["NVIDIA L40S"]}, "GPU 가 L4 가 아니거나"),
    ({**GPU, "names": ["NVIDIA L4", "Tesla T4"]}, "GPU 가 L4 가 아니거나"), ({"names": [], "peak_mib": None}, "GPU 가 L4 가 아니거나.*최대 None MiB"),
    ({**GPU, "peak_mib": 3.0}, "모델이 GPU 에 올라간 기록이 아닙니다: 최대 3.0 MiB"), ({**GPU, "peak_mib": 1024.0}, "모델이 GPU 에 올라간 기록이 아닙니다"),
])
def test_colab_run_needs_l4_evidence(runs, gpu, why):
    assert re.search(why, "; ".join(why_bad(runs, "31b", gpu=gpu)))


def test_a_second_invalid_run_is_not_replaced(runs):
    """계획 §3 — 재실행은 모델마다 한 번이다. 두 번 무효면 세 번째 기록은 멀쩡해도 쓰지 않는다."""
    twice, broken = "무효가 2번이라 허용한 재실행 1회로 되살릴 수 없습니다 → 미측정", lambda g: cfg(g).update(half=0)
    assert why_bad(runs, "12b", invalid=1) == [] and why_bad(runs, "12b", invalid=2) == [twice]
    assert why_bad(runs, "12b", broken) == ["half 로 나눈 기록입니다"] and why_bad(runs, "12b", broken, invalid=1) == ["half 로 나눈 기록입니다", twice]


CSV = "timestamp, name, memory.used [MiB], memory.total [MiB], utilization.gpu [%], ollama_ps\n"


def test_gpu_evidence_reads_csv_and_json(tmp_path):
    assert probes.gpu_evidence(tmp_path, "31b") is None
    (tmp_path / "gpu_31b.csv").write_text(CSV + "2026/12/20 10:00:00.000, NVIDIA L4, 3 MiB, 23034 MiB, 0 %, \n"
                                          "2026/12/20 10:00:05.000, NVIDIA L4, 20500 MiB, 23034 MiB, 97 %, \"gemma4:31b, 100% GPU\"\n"
                                          "2026/12/20 10:00:10.000, NVIDIA L4, [N/A], 23034 MiB, 0 %, \n2026/12/20 10:0", encoding="utf-8")   # 읽지 못한 값과 쓰다 끊긴 줄
    assert probes.gpu_evidence(tmp_path, "31b") == {"path": tmp_path / "gpu_31b.csv", **GPU}
    (tmp_path / "gpu_27b.json").write_text(json.dumps([{"name": "NVIDIA L4", "memory.used [MiB]": 17000}, {"name": "NVIDIA L4", "memory.used [MiB]": "12 MiB"}, "x"]), encoding="utf-8")
    assert probes.gpu_evidence(tmp_path, "27b") == {"path": tmp_path / "gpu_27b.json", "names": ["NVIDIA L4"], "peak_mib": 17000.0, "seen": [None, None]}


@pytest.mark.parametrize("name, text", [("gpu_31b.csv", ""), ("gpu_31b.csv", CSV), ("gpu_31b.csv", "nvidia-smi: command not found\n"), ("gpu_31b.json", '[{"name": '),
                                        ("gpu_31b.json", "{}"), ("gpu_31b.json", "3")])
def test_unreadable_gpu_evidence_is_empty(tmp_path, name, text):
    (tmp_path / name).write_text(text, encoding="utf-8")
    assert probes.gpu_evidence(tmp_path, "31b") == {"path": tmp_path / name, "names": [], "peak_mib": None, "seen": []}


# ---- 명령 ----

@pytest.fixture
def cli(monkeypatch, tmp_path, runs):
    """가짜 기록이 든 임시 폴더를 보는 명령. 마감일은 아직 지나지 않은 날로 둔다."""
    up, c = copy.deepcopy(UP), copy.deepcopy(C)
    luna, mine = tmp_path / "openai", tmp_path / "probes"
    up["data"]["out_dir"], up["openai"]["validity"]["invalid_archive_dir"] = str(luna), str(luna / "무효")
    c["data"]["out_dir"], c["data"]["invalid_archive_dir"] = str(mine), str(mine / "무효")
    c["openai_reference"]["log"], c["meta"]["deadline"] = str(luna / "run_2.json"), "2999-01-01"
    monkeypatch.setattr(compare, "load_criteria", lambda: up)
    monkeypatch.setattr(probes, "load_criteria", lambda: c)
    for path, log in ((luna / "run_0", HALVES[0]), (luna / "run_1", HALVES[1]), (luna / "run_2", runs["luna"]), *((mine / f"run_{a}", runs[a]) for a in T)):
        save(path.with_suffix(".json"), log)
    for a in ("31b", "27b"):
        (mine / f"gpu_{a}.csv").write_text(CSV + "2026/12/20 10:00:00.000, NVIDIA L4, 20500 MiB, 23034 MiB, 97 %, \n", encoding="utf-8")
    return mine, c


def save(path, log):
    path.parent.mkdir(exist_ok=True)   # 무효/ 는 처음 보관할 때 생긴다
    path.write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")


def closed(monkeypatch, capsys, *args):
    """점수를 계산하지 않고 끝났는지 보고 화면에 나온 이유를 돌려준다."""
    for name in ("probes_summary", "render_probes"):
        monkeypatch.setattr(compare, name, lambda *_: pytest.fail("미완비인데 점수를 계산했다"))
    monkeypatch.setattr(probes.colab, "column", lambda *_: pytest.fail("미완비인데 채점했다"))
    assert probes.main(list(args)) == 2
    out = capsys.readouterr().out
    assert out.startswith("미완비 — 점수를 계산하지 않습니다.") and not re.search("%|○|△|✗", out)
    return out


def test_four_columns_are_scored_together(cli, capsys):
    assert probes.main([]) == 0
    out = capsys.readouterr().out
    first, a, b = re.split("### 표 [AB] ", out)
    assert "| 문항 | gemma4:12b (로컬 8GB) | gemma4:31b-it-q4_K_M (사내 서버 24GB 상정) | qwen3.6:27b-q4_K_M (사내 서버 24GB 상정) | gpt-6-luna (상용 경량) |" in first
    assert len(re.findall(r"^\| P-[AB]\d\d \|", first, re.M)) == 16
    for line in ("| P-A01 | ○ / ○ | ○ / ○ | ○ / ○ | ○ / ○ |", "| P-A02 | ○ / ○ | ○ / ○ | △ 발생 빈도 / △ 발생 빈도 | ○ / ○ |",
                 "| P-B08 | ✗ 처리 / ✗ 처리 | ○ / ○ | ○ / ○ | ✗ 모듈 / ✗ 모듈 |"):
        assert line in first
    core = "| 핵심 3칸 모두 정답 | 30/32 (93.8%) | 32/32 (100.0%) | 32/32 (100.0%) | 28/32 (87.5%) |"
    assert core in a and core in b and "| 6칸 모두 정답 | 30/32 (93.8%) | 32/32 (100.0%) | 30/32 (93.8%) | 28/32 (87.5%) |" in b
    assert "| 고칠 칸(6칸 × 응답) | 2/192 (1.0%) | 0/192 (0.0%) | 2/192 (1.0%) | 4/192 (2.1%) |" in b
    assert "자동 처리 건 정답" in b and "자동 처리 건 정답" not in a and "- gemma4:12b (로컬 8GB) P-B08#1 — 처리: 폐기 (허용 " in b and "- gpt-6-luna (상용 경량) P-A03#2 — 모듈: 해당 없음 (허용 " in b
    assert "1응답이 3.1%p" in out and "이미 본 세트" in out and "미측정" not in out
    assert "GPU NVIDIA L4 최대 20500 MiB, 2026/12/20 10:00:00.000 ~ 2026/12/20 10:00:00.000" in out and " · 2026-12-20 10:00:00 ~ 2026-12-20 10:00:00" in out
    assert "- 보관한 기록: 없음" in out
    assert not re.search("지연|신뢰 구간|(?<!우선)순위|환산|C-1", out)   # 설계 의도 6


def test_first_answers_are_scored_apart(cli, runs, capsys):
    """표 A 는 첫 생성만 채점한다 — 31b 의 첫 생성 하나를 틀리게 하면 표 A 만 바뀐다."""
    log = copy.deepcopy(runs["31b"])
    first = log["results"][0]["attempts"][0]
    first["response_text"] = re.sub(r"\[처리\]: .*", "[처리]: 폐기", first["response_text"])
    save(cli[0] / "run_31b.json", log)
    assert probes.main([]) == 0
    a, b = re.split("### 표 [AB] ", capsys.readouterr().out)[1:]
    assert "| 핵심 3칸 모두 정답 | 30/32 (93.8%) | 31/32 (96.9%) |" in a and "| 핵심 3칸 모두 정답 | 30/32 (93.8%) | 32/32 (100.0%) |" in b


def test_each_run_is_shown_in_its_own_place(cli, runs, capsys):
    """칸은 1회 / 2회 순서다 — 2회차의 최종 답만 틀리게 한다."""
    log = copy.deepcopy(runs["31b"])
    second = log["results"][16]
    assert (second["item_id"], second["run_index"]) == ("P-A01", 2)
    second["response_text"] = re.sub(r"\[처리\]: .*", "[처리]: 폐기", second["response_text"])
    save(cli[0] / "run_31b.json", log)
    assert probes.main([]) == 0 and "| P-A01 | ○ / ○ | ○ / ✗ 처리 | ○ / ○ | ○ / ○ |" in capsys.readouterr().out


def test_nothing_is_scored_until_every_record_is_ready(cli, monkeypatch, capsys):
    mine, _ = cli
    (mine / "run_27b.json").unlink()
    assert "- 27b: 기록이 하나가 아닙니다: 0개" in closed(monkeypatch, capsys)
    (mine / "gpu_31b.csv").unlink()
    assert "- 31b: GPU 기록(gpu_31b.csv 또는 .json)이 없습니다" in closed(monkeypatch, capsys)


@pytest.mark.parametrize("name, why", [("run_12b_2", "12b: 기록이 하나가 아닙니다: 2개"), ("run_x", "기준에 없는 모델의 기록: qwen2.5:7b"),
                                       ("무효/run_x", "기준에 없는 모델의 기록: qwen2.5:7b")])
def test_extra_records_are_refused(cli, monkeypatch, capsys, runs, name, why):
    log = copy.deepcopy(runs["12b"])
    log["metadata"]["models"] = ["qwen2.5:7b"] if name.endswith("run_x") else log["metadata"]["models"]
    save(cli[0] / f"{name}.json", log)
    assert why in closed(monkeypatch, capsys)


def test_reference_record_must_be_valid_and_the_written_one(cli, monkeypatch, capsys, runs):
    luna, broken = cli[0].parent / "openai" / "run_2.json", copy.deepcopy(runs["luna"])
    broken["metadata"]["engine"]["usage_missing"] = 1
    save(luna, broken)
    assert "gpt-6-luna: usage_missing 가 0 을" in closed(monkeypatch, capsys)
    save(luna, runs["luna"])
    luna.rename(luna.with_name("run_3.json"))
    assert "gpt-6-luna: 기준에 적은 기록이 아닙니다" in closed(monkeypatch, capsys)


def test_every_summary_row_matches_the_frozen_report(cli, runs, capsys):
    """값이 줄마다 다른 가짜 gpt-6-luna 기록의 요약을 동결한 compare.render_probes 와 맞댄다. 채점한 뒤에는 이 표를 고칠 수 없다."""
    log = copy.deepcopy(runs["luna"])
    bad = {"P-A01": {"우선순위": "Minor", "처리": "등록"}, "P-A05": {"처리": "긴급 사인 요청", "우선순위": "Critical"}, "P-B01": {"모듈": "해당 없음"}, "P-B04": {"처리": "긴급 사인 요청"}}
    for n, r in enumerate(log["results"]):
        fix = bad.get(r["item_id"], {}) if n < 20 else {}   # 1회차 전부와 2회차 앞쪽
        first = r["attempts"][0]
        for k, v in fix.items():
            r["response_text"] = re.sub(rf"\[{k}\]: .*", f"[{k}]: {v}", r["response_text"])
        first["response_text"] = r["response_text"] if n % 5 else "형식이 깨진 답"
        if r["item_id"] in ("P-A01", "P-B02", "P-B03"):
            r["response_text"] = r["response_text"].replace("[요약]: ", "[요약]: 9.9.9 버전 갤럭시 S99 에서 ")   # 원문에 없는 버전과 기기
    path = cli[0].parent / "openai" / "run_2.json"
    save(path, log)
    items = {i["id"]: i for i in DATA["items"]}
    s = compare.probes_summary(probes.colab.column([path], items, V23_PROBES), items)
    cells = lambda text: {x[0]: x[1:] for x in (line.strip("| ").split(" | ") for line in text.splitlines() if line.startswith("| "))}   # noqa: E731
    frozen = cells(compare.render_probes(s, log["metadata"]["engine"]))
    assert probes.main([]) == 0
    mine = [cells(x) for x in re.split("### 표 [AB] ", capsys.readouterr().out)[1:]]
    names = {"X-1 · X-2 · X-3 (놓침/대상)": "전체 X-1 · X-2 · X-3", "자동 처리된 응답 — 트랙 A": "자동 처리율 트랙 A(환산 없음)", "자동 처리된 응답 — 트랙 B": "자동 처리율 트랙 B"}
    for n, (table, key) in enumerate(zip(mine, ("표 A", "표 B"))):
        own = {"고칠 칸(6칸 × 응답)": f"{sum(s[key]['fix'].values())}/192", "과잉 상신": str(s[key]["over_escalation"]), "2회 반복 핵심 3칸 일치(문항)": f"{s['표 B']['same'][0]}/16"}
        got = {k: v[3] for k, v in table.items() if k not in ("지표", ":---")}
        assert {k: v.split(" ")[0] if k in own else v for k, v in got.items()} == {k: own.get(k) or frozen[names.get(k, k)][n] for k in got}
    b, auto = s["표 B"], s["표 B"]["auto"]   # 맞댄 값이 서로 달라야 줄이 바뀐 것을 알 수 있다
    assert len({b["core"], b["all_fields_ok"], *(x[0] for x in b["track"].values())}) >= 3 and b["over_escalation"] and b["risk_miss"]["X-1"]
    assert b["hallucinated"] > s["표 A"]["hallucinated"] and 0 < auto["fatal"]["hallucinated_rule"] < b["hallucinated"]
    assert auto["auto_rate"]["A_raw"] != auto["auto_rate"]["B"] and b["same"][0] < 16 and s["표 A"]["strict"] < b["strict"]


def test_discarding_a_valid_record_is_refused(cli, monkeypatch, capsys, runs):
    """점수를 보지 않았더라도 유효한 기록을 버리고 다시 뽑은 기록은 쓰지 않는다. 먼저 실행한 쪽이 유효하다."""
    mine, _ = cli
    later = copy.deepcopy(runs["12b"])
    later["metadata"]["executed_at"] = "2026-12-20T12:00:00"
    save(mine / "run_12b.json", later)
    save(mine / "무효" / "run_1.json", runs["12b"])
    out = closed(monkeypatch, capsys)
    assert "- 12b: 먼저 실행한 유효한 기록이 보관 폴더에 있습니다" in out and re.search("- 보관한 기록: 12b .*run_1.json — 유효", out)
    (mine / "run_12b.json").unlink()
    assert "먼저 실행한 유효한 기록이 보관 폴더에" in closed(monkeypatch, capsys, "--unmeasured", "12b")


def test_unneeded_later_run_and_archived_failure_are_reported(cli, capsys, runs):
    mine, _ = cli
    later, broken = copy.deepcopy(runs["12b"]), copy.deepcopy(runs["31b"])
    later["metadata"]["executed_at"] = "2026-12-20T12:00:00"
    broken["results"][3]["load_duration_sec"] = 9.0
    for name in ("run_1", "run_3"):   # 유효한 보관 기록은 무효로 세지 않는다
        save(mine / "무효" / f"{name}.json", later)
    save(mine / "무효" / "run_2.json", broken)
    (mine / "gpu_12b.csv").write_text("읽을 수 없는 GPU 기록", encoding="utf-8")   # 이 PC 의 실행은 GPU 기록을 쓰지 않는다
    assert probes.main([]) == 0
    out = capsys.readouterr().out
    assert re.search("- 보관한 기록: 12b .*run_1.json — 유효", out)
    assert re.search(r"- 보관한 기록: 31b .*run_2.json — 모델 재적재로 보이거나 확인할 수 없는 응답 1개; .*GPU 기록\(gpu_31b.csv 또는 .json\)이 없습니다", out)


def test_unreadable_record_names_the_file(cli):
    (cli[0] / "run_x.json").write_text('{"metadata": ', encoding="utf-8")
    with pytest.raises(ValueError, match="읽을 수 없는 기록입니다: .*run_x.json"):
        probes.main([])


def test_unmeasured_needs_a_reason(cli, monkeypatch, capsys, runs):
    """설계 의도 4 — 마감 전에 기록이 없는 모델을 빼고 나머지 점수를 먼저 보는 길을 막는다."""
    mine, c = cli
    assert "27b: 유효한 기록이 있어 미측정으로 정할 수 없습니다" in closed(monkeypatch, capsys, "--unmeasured", "27b")
    (mine / "run_27b.json").unlink()
    assert "27b: 미측정은 마감일(2999-01-01)을 넘겼거나 두 번 무효일 때만 정합니다" in closed(monkeypatch, capsys, "--unmeasured", "27b")
    save(mine / "무효" / "run_중단_1.json", {"metadata": {"models": [T["27b"]["model"]]}})   # 저장하기 전에 끊긴 실행도 한 번이다
    assert "27b: 미측정은 마감일" in closed(monkeypatch, capsys, "--unmeasured", "27b")
    c["meta"]["deadline"] = probes.date.today().isoformat()   # 마감 당일까지는 실행할 수 있다
    assert "27b: 미측정은 마감일" in closed(monkeypatch, capsys, "--unmeasured", "27b")
    c["meta"]["deadline"] = "2026-12-25"
    for n in (1, 2):
        save(mine / f"run_27b_{n}.json", runs["27b"])
    assert "27b: 기록이 하나가 아닙니다: 2개" in closed(monkeypatch, capsys, "--unmeasured", "27b")   # 유효한 기록이 섞여 있을 수 있다
    with pytest.raises(SystemExit):
        probes.main(["--unmeasured", "luna"])


@pytest.mark.parametrize("reason", ["마감", "두 번 무효", "보관 1 + 무효 기록", "중단 1 + 무효 기록"])
def test_unmeasured_column_is_shown_as_such(cli, capsys, runs, reason):
    mine, c = cli
    broken = copy.deepcopy(runs["27b"])
    cfg(broken)["half"] = 0
    (mine / "run_27b.json").unlink()
    if reason == "마감":
        c["meta"]["deadline"] = "2026-12-25"
    for n in range({"마감": 0, "두 번 무효": 2}.get(reason, 1)):
        save(mine / "무효" / f"run_{n}.json", broken if reason[:2] != "중단" else {"metadata": {"models": [T["27b"]["model"]]}})
    if reason.endswith("기록"):
        save(mine / "run_27b.json", broken)
    assert probes.main(["--unmeasured", "27b"]) == 0
    out = capsys.readouterr().out
    assert f"- qwen3.6:27b-q4_K_M (사내 서버 24GB 상정): 미측정 — {'마감일 초과' if reason == '마감' else '두 번 무효'} (" in out
    assert out.count("- 보관한 기록: 27b ") == {"마감": 0, "두 번 무효": 2}.get(reason, 1) and "| P-A01 | ○ / ○ | ○ / ○ | 미측정 | ○ / ○ |" in out
    assert out.count("| 핵심 3칸 모두 정답 | 30/32 (93.8%) | 32/32 (100.0%) | 미측정 | 28/32 (87.5%) |") == 2


def test_records_are_found_by_model(cli, runs):
    mine, _ = cli
    count = lambda folder: {k: len(v) for k, v in probes.find_logs(folder).items()}   # noqa: E731
    assert count(mine / "무효") == {}
    save(mine / "무효" / "run_1.json", runs["12b"])
    save(mine / "무효" / "gpu_31b.json", [])   # 함께 보관한 GPU 기록은 실행 기록이 아니다
    assert count(mine / "무효") == {"gemma4:12b": 1} and count(mine) == {t["model"]: 1 for t in C["targets"]}
