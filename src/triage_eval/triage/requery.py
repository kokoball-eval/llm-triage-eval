"""(v1.8 1-ab②) Top-3 조건부 모듈 재질의 — 모듈 설명 문서 읽기, 선택지, 질문 글 (보고서/v1.8_1-ab2_계획.md §3.3·§4.3·§4.4).

[설계 의도]
1. 분류기는 여기서도 pipeline 에서도 부르지 않는다. 호출자가 Top-3 목록(과 안 2 의 사례)을 넘긴다. 그래서 서비스·CI 는
   torch·transformers·scikit-learn 없이 돈다(계획 §5.3).
2. 선택지 = Top-3(확률 순) + 1차 모듈 글자 그대로(4지선다). Top-3 만 주면 맞던 모듈이 Top-3 밖인 응답이 반드시 틀린다(계획 §3.3).
   확률·'분류기 추천'·1차 응답의 우선순위·처리는 넣지 않는다. 분류만 보여 준다(show_fields).
3. 설명은 선택지에 나온 모듈만 넣는다. 1차 모듈이 복합(A/B)이면 A·B 설명과 [composite] 해석 안내를 함께 넣는다(계획 §4.3).
4. 안 2 사례는 제목·본문·정답 모듈만 보인다. 분류·우선순위·처리·위험 표시는 받지도 않는다(계획 §4.4). 줄 머리를 리포트의
   '[제목]'과 다르게 써서 사례 글이 리포트로 읽히지 않게 한다.
5. 모듈 설명 문서는 분류기 선택지와 같은 11개(10개 모듈 + 해당 없음) 전원이어야 하고, 빈 설명을 막는다. 지문은 줄 끝을
   LF 로 맞춰 계산한다(Windows·CI 에서 같은 값).
"""

import hashlib
import tomllib
from pathlib import Path

from triage_eval.config import ROOT, V18_1AB2_GUIDE
from triage_eval.contracts import MODULES, NO_MODULE, split_modules
from triage_eval.triage.prompt import PROMPT_VERSION, build_prompt as report_prompt

GUIDE_KNOWN = {"meta": {"version", "plan", "guideline"}, "common": {"rules"}, "composite": {"note"}, "modules": set()}
SIDES = ("include", "exclude")


def texts_ok(v) -> bool:
    return isinstance(v, list) and bool(v) and all(isinstance(x, str) and x.strip() for x in v)


def load_module_guide(path: Path = V18_1AB2_GUIDE) -> dict:
    """설계 의도 5 — 모르는·빠진 섹션과 키, 11개가 아닌 모듈, 빈 원칙·안내·설명, 없는 계획·기준서를 막는다."""
    g = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    problems = [f"모르는 섹션 [{s}]" for s in g if s not in GUIDE_KNOWN]
    problems += [f"[{s}] 모르는 키 {k!r}" for s, keys in GUIDE_KNOWN.items() if keys for k in g.get(s, {}) if k not in keys]
    problems += [f"[{s}] {k} 가 없습니다" for s, keys in GUIDE_KNOWN.items() for k in sorted(keys) if k not in g.get(s, {})]
    mods = g.get("modules", {})
    want = [*MODULES, NO_MODULE]
    problems += [f"[modules] 11개(10개 모듈 + {NO_MODULE})와 다릅니다: 빠짐 {[m for m in want if m not in mods]}, "
                 f"모름 {[m for m in mods if m not in want]}"] * (set(mods) != set(want))
    problems += [f"[modules.{m}] 키는 include·exclude 뿐이어야 합니다" for m, body in mods.items() if set(body) != set(SIDES)]
    problems += [f"[modules.{m}] {side} 가 비었거나 빈 줄이 있습니다" for m, body in mods.items() for side in SIDES
                 if side in body and not texts_ok(body[side])]
    problems += [f"[{s}] {k} 가 비었거나 빈 줄이 있습니다" for s, k in (("common", "rules"), ("composite", "note"))
                 if k in g.get(s, {}) and not texts_ok(g[s][k])]
    problems += [f"파일이 없습니다: {g['meta'][k]}" for k in ("plan", "guideline")
                 if k in g.get("meta", {}) and not (ROOT / g["meta"][k]).is_file()]
    if problems:
        raise ValueError("1-ab② 모듈 설명 오류 → " + "; ".join(problems))
    return g


def assets_sha256(path: Path = V18_1AB2_GUIDE) -> str:
    """설계 의도 5."""
    return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def choices(top3: list[str], keep: str) -> list[str]:
    """설계 의도 2 — Top-3(확률 순) 뒤에 1차 모듈. 같은 글자는 한 번만."""
    return list(dict.fromkeys([*top3, keep]))


def schema(options: list[str]) -> dict:
    return {"type": "object", "properties": {"모듈": {"type": "string", "enum": options}}, "required": ["모듈"]}


def examples_block(examples: list[dict]) -> list[str]:
    """설계 의도 4 — 사례마다 제목·본문(한 줄로)·정답 모듈."""
    out = ["", "[참고 사례] 비슷한 리포트와 승인된 모듈입니다."]
    for n, e in enumerate(examples, 1):
        out += [f"사례 {n}", f"- 제목: {e['title']}", f"- 본문: {' '.join(e['body'].split())}", f"- 모듈: {e['모듈']}"]
    return out


def build_prompt(item: dict, cls: str, options: list[str], keep: str, guide: dict, version: str = PROMPT_VERSION,
                 examples: list[dict] | None = None) -> str:
    """설계 의도 2~4. options 는 choices() 결과, keep 은 1차 [모듈] 글자 그대로."""
    shown = list(dict.fromkeys(m for o in options for m in split_modules(o)))
    lines = ["", "[모듈 확인 질문]", f"위 리포트의 [분류] 판정은 '{cls}'입니다. [모듈]을 아래 선택지 중 하나로 다시 고릅니다.",
             "판단 원칙:", *[f"- {r}" for r in guide["common"]["rules"]]]
    if len(split_modules(keep)) > 1:
        lines += ["복합 모듈 선택지:", *[f"- {r}" for r in guide["composite"]["note"]]]
    lines.append("선택지별 기준:")
    for m in shown:
        body = guide["modules"][m]
        lines += [f"- {m}", f"  고르는 글: {' / '.join(body['include'])}", f"  다른 모듈로 가는 글: {' / '.join(body['exclude'])}"]
    lines += examples_block(examples) if examples else []
    lines += ["", "선택지: " + ", ".join(f"'{o}'" for o in options),
              "JSON으로 답하세요. 키는 모듈, 값은 선택지 중 하나를 글자 그대로 씁니다."]
    return report_prompt(item, version) + "\n".join(lines)
