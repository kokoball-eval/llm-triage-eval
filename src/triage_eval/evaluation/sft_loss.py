"""v1.8 1-c 검증 손실 — 네 칸의 값 토큰만 골라 체크포인트 하나를 정하는 순수 계산(보고서/v1.8_1-c_계획.md §5).

학습 노트북(실험/노트북/1_c_학습.ipynb)이 이 설명 아래의 코드를 글자 그대로 담고 있다(tests/test_sft_loss.py 가 확인).

[설계 의도]
1. 노트북 안에만 두면 시험할 수 없는 계산이라 여기에 둔다. 한 토큰 밀리거나 콜론·공백·줄바꿈이 섞여도 손실은 그럴듯한 숫자로 나와서,
   틀린 체크포인트를 고르고도 알 수 없다. 그래서 torch 없이 글자 위치와 번호만 다루고, 확률 계산만 노트북이 torch 로 한다.
2. 값의 자리는 답 안에서만 찾는다. 프롬프트에도 '[분류]:' 로 시작하는 양식 줄이 있다.
3. 토큰은 값 글자와 한 글자라도 겹치면 값 토큰이다. 이 토크나이저는 앞 공백을 낱말에 붙이므로(' 결함'), 완전히 들어가는 것만 세면
   첫 토큰이 빠진다. 대괄호·콜론만 있는 토큰과 줄바꿈 토큰은 겹치지 않아 빠진다.
4. i 번째 토큰은 i-1 번째 자리의 출력이 예측한다(logits[:-1] 과 labels[1:]). 이 자리 맞춤은 shift_pairs 한 곳에서만 한다.
5. 한 칸의 손실은 검증 글 전체의 값 토큰 평균이고, 고르는 값은 네 칸의 같은 비중 평균이다. 값이 긴 칸이 결과를 끌고 가지 않는다.
   가장 낮은 값과 5% 안이면 앞 단계를 고른다. 더 오래 배운 쪽이 낫다는 근거가 없으면 덜 배운 쪽이 외우기의 위험이 작다.
"""

import math
import re


def answer_start(text: str, response_part: str) -> int:
    """대화 글에서 답이 시작하는 자리. 답 표시가 정확히 하나여야 한다."""
    if text.count(response_part) != 1:
        raise ValueError(f"답 표시가 {text.count(response_part)}개다")
    return text.index(response_part) + len(response_part)


def value_spans(text: str, start: int, fields: list[str]) -> dict[str, tuple[int, int]]:
    """칸 → 답 안 '[칸]: 값' 줄에서 값 글자의 [처음, 끝). 앞뒤 공백과 줄바꿈은 뺀다."""
    out = {}
    for f in fields:
        hits = list(re.compile(rf"^\[{re.escape(f)}\]:[ \t]*(\S(?:[^\n]*\S)?)[ \t]*$", re.M).finditer(text, start))
        if len(hits) != 1:
            raise ValueError(f"[{f}] 줄이 {len(hits)}개다")
        out[f] = hits[0].span(1)
    return out


def positions(offsets: list[tuple[int, int]], span: tuple[int, int]) -> list[int]:
    """글자 구간과 한 글자라도 겹치는 토큰 번호. 길이 0 인 특수 토큰은 겹치지 않는다."""
    found = [i for i, (a, b) in enumerate(offsets) if max(a, span[0]) < min(b, span[1])]
    if not found or found[0] == 0:
        raise ValueError(f"구간 {span} 의 토큰을 찾지 못했거나 앞 토큰이 없다")
    return found


def shift_pairs(ids: list[int], where: list[int]) -> list[tuple[int, int]]:
    """토큰 번호 → (예측한 출력의 자리, 맞혀야 할 토큰) = (i-1, ids[i])."""
    return [(i - 1, ids[i]) for i in where]


def token_nll(row: list[float], target: int) -> float:
    """출력 한 줄(어휘 전체의 점수)에서 정답 토큰의 -log 확률. 노트북의 torch 계산을 첫 글에서 맞대는 데 쓴다."""
    top = max(row)
    return top + math.log(sum(math.exp(x - top) for x in row)) - row[target]


def select_loss(per_text: list[dict[str, list[float]]], fields: list[str]) -> dict:
    """글마다 {칸: 값 토큰 손실들} → {"칸별": 칸마다 토큰 평균, "선별": 칸들의 같은 비중 평균}."""
    by_field = {}
    for f in fields:
        losses = [x for t in per_text for x in t[f]]
        by_field[f] = sum(losses) / len(losses)
    return {"칸별": by_field, "선별": sum(by_field.values()) / len(fields)}


def pick_checkpoint(loss: dict[int, float], tie_ratio: float) -> int:
    """가장 낮은 손실과의 차이가 tie_ratio 안인 것 중 가장 앞 단계."""
    if not loss or not all(math.isfinite(x) for x in loss.values()):
        raise ValueError(f"손실이 비었거나 숫자가 아니다: {loss}")
    return min(step for step, x in loss.items() if x <= min(loss.values()) * (1 + tie_ratio))
