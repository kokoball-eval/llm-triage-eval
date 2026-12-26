"""2.2.0 모델 교체 기준 파일 읽기(evaluation/swap.py) — 잘못 고친 기준 파일이 조용히 지나가지 않는지. 모델 호출 없음."""

import subprocess

import pytest

from triage_eval.config import ROOT, V220_SWAP_CRITERIA
from triage_eval.evaluation import swap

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
