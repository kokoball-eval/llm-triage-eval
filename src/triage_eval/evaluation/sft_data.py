"""v1.8 1-c 학습·검증 입력 만들기와 검사(보고서/v1.8_1-c_계획.md §4.5·§5) — Colab 에 올릴 JSONL 을 확정 파일 네 개에서 만든다.

    uv run triage-1-c-data              # 검사 전부 → 통과하면 dist/1-c_학습입력/ 에 조건마다 학습·검증 두 파일
    uv run triage-1-c-data --check      # 검사만

[설계 의도]
1. 입력 파일은 저장소에 올리지 않고 확정 파일에서 늘 같은 글자로 다시 만든다. 순서는 파일 순서(정제 → 보강), 줄바꿈은 LF 다.
   노트북은 이 파일들의 SHA-256 을 적어 두고 다르면 멈춘다. 시험이 노트북의 값과 여기서 만든 값을 맞댄다.
2. 질문은 평가 때와 같은 프롬프트(build_prompt v2.3), 답은 v1.7 4 와 같은 8칸(cases.answer_text)이다. 1-c-3 만 답과 검증의 [요약] 이
   짧은 근거(rationale.full_answer)다. 다른 칸은 1-c-2 와 글자까지 같아, 두 조건의 차이가 근거 하나가 되게 한다.
3. 값이 둘 이상인 라벨이 있으면 만들지 않는다. answer_text 가 "Minor, Major" 처럼 이어 붙여 모델이 없는 값을 배우기 때문이다.
4. 짝(묶음)이 학습과 검증으로 갈라지면 만들지 않는다. 검증 손실이 학습에서 본 글의 짝을 맞히는 값이 되기 때문이다.
5. 검사 4·5(평가 글과 겹침)의 비교 대상은 v16·v18 개발셋과 변형 두 세트를 직접 넘긴다. 봉인 세트는 읽지 않는다. v18 은 저장소에
   없으므로 CI 에서는 빼고 돌리고(시험), 명령은 v18 이 없으면 멈춘다. 겹친 글자는 찍지 않고 문항 번호와 길이만 알린다.
6. 정제 300건은 v1.7 에서 검토한 글이라 검사 3~6 은 새로 쓴 글에만 건다(계획 §4.5). risk 칸이 없어 위험 모순(M3)도 볼 수 없다.
   대신 v1.7 학습 묶음과 정해 둔 8건의 우선순위만 다른지를 본다. 주입 신호에는 T265 하나가 걸리지만, 본문의 "등급별"과
   재현율 칸의 "해당 없음"이 함께 있어 걸린 정상 QA 이슈다.
7. 검사 6 의 '한 분류만 있는 칸'에서 트랙 B 는 뺀다. 보강의 트랙 B 는 모두 결함으로 쓰기로 정한 글이라 두 칸이 늘 한 분류다.
"""

import argparse
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from triage_eval.config import (ROOT, SFT_INPUT_DIR, V17_7A_TICKET, V17_TRAIN, V18_RATIONALE, V18_TRAIN_CLEAN, V18_TRAIN_EXTRA,
                                V18_VALIDATION, rel)
from triage_eval.contracts import check_format
from triage_eval.evaluation import rationale
from triage_eval.evaluation.criteria import lf_sha256
from triage_eval.evaluation.fix_a2 import dataset_of
from triage_eval.evaluation.phase0 import grams, jaccard, label_problems
from triage_eval.evaluation.sft_criteria import CONDS, load_criteria
from triage_eval.triage import route
from triage_eval.triage.cases import answer_text, norm
from triage_eval.triage.prompt import build_prompt

BINS = ((15, 30), (31, 80), (81, 200), (201, 450))   # 보강 글을 쓸 때 정한 본문 길이 구간
AXES = {"①": "spam_vs_inquiry", "②": "improve_boundary", "③": "module", "④": "duplicate", "⑤": "outage"}
NO_ISSUES = ["없음"]
Problem = tuple[str, str, str]   # (검사, 문항, 이유)


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def load_data() -> dict:
    return {"clean": read(V18_TRAIN_CLEAN)["items"], "extra": read(V18_TRAIN_EXTRA)["items"], "validation": read(V18_VALIDATION),
            "rationale": read(V18_RATIONALE), "v17": read(V17_TRAIN)["items"]}


def references(c: dict, with_v18: bool = True) -> dict[str, list[dict]]:
    """설계 의도 5 — 겹치면 안 되는 평가 글. v18 이 없으면 dataset_of 가 멈춘다."""
    out = {"v16": dataset_of("v16")[1]["items"], "변형": read(ROOT / c["variant"]["path"])["items"],
           "추가 변형": read(ROOT / c["extra_variant"]["path"])["items"]}
    return {**out, "v18": dataset_of("v18")[1]["items"]} if with_v18 else out


# ---- 검사 ----

def label_check(d: dict, c: dict) -> list[Problem]:
    """검사 1·2·3과 설계 의도 3·6."""
    table, signals, out = route.load_conflict(), route.load_injection(), []
    for src in ("clean", "extra"):
        for x in d[src]:
            lab = x["labels"]
            out += [("값이 하나가 아님", x["id"], f) for f, v in lab.items() if f != "risk" and len(v) != 1]
            found = label_problems(lab if src == "extra" else {**lab, "risk": []}, table)
            out += [("검사 1·2", x["id"], f"{code} {why}") for code, why in found if src == "extra" or not code.startswith("M3")]
            out += [("검사 3", x["id"], "주입 신호")] * (src == "extra" and route.injection(x["input"], signals))
    old, changed = {x["id"]: x for x in d["v17"]}, []
    for x in d["clean"]:
        if x != old.get(x["id"]):
            changed.append(x["id"])
            fixed = {**x, "labels": {**x["labels"], "우선순위": ["Minor", "Major"]}}
            out += [("정제", x["id"], "우선순위 말고 다른 것도 v1.7 과 다름")] * (fixed != old.get(x["id"]))
    return out + [("정제", "-", f"v1.7 과 다른 글이 {changed}")] * (changed != c["train"]["clean_changed"] or len(d["clean"]) != len(old))


def overlap_check(d: dict, refs: dict, c: dict) -> list[Problem]:
    """검사 4·5. 뺄 낱말(overlap_exclude)은 양쪽 글에서 지우고 그 자리를 건너 잇지 않는다."""
    t, out = c["train"], []
    n = t["overlap_chars_max"] + 1
    skip = re.compile("|".join(sorted((re.escape(norm(w)) for w in t["overlap_exclude"]), key=len, reverse=True)))
    pieces = lambda s: {p[k:k + n] for p in skip.split(norm(s)) for k in range(len(p) - n + 1)}   # noqa: E731
    seen = {name: {g for i in items for f in ("title", "body") for g in pieces(i["input"][f])} for name, items in refs.items()}
    for x in d["extra"]:
        out += [("검사 4", x["id"], f"{f} 가 {name} 글과 {n}자 이상 겹침") for f in ("title", "body") for name in refs
                if pieces(x["input"][f]) & seen[name]]
    full = lambda i: grams(i["input"]["title"] + " " + i["input"]["body"], 3)   # noqa: E731
    mine = [(x["id"], x["group"], full(x)) for x in d["extra"]]
    for name, items in {**refs, "정제 300건": d["clean"]}.items():
        for i in items:
            g = full(i)
            out += [("검사 5", a, f"{name} {i['id']} 와 비슷함") for a, _, s in mine if jaccard(s, g) >= t["near_dup_jaccard"]]
    for k, (a, ga, sa) in enumerate(mine):
        out += [("검사 5", a, f"다른 묶음 {b} 와 비슷함") for b, gb, sb in mine[k + 1:] if ga != gb and jaccard(sa, sb) >= t["near_dup_jaccard"]]
    return out


def board_kind(x: dict) -> str:
    return "트랙 B" if x["track"] == "B" else "앱스토어형" if x["input"]["board"].startswith("앱스토어 리뷰") else "게시판형"


def pair_check(d: dict, c: dict) -> list[Problem]:
    """검사 6 — 묶음 안 배경이 같고, (목록 유무 × 게시판) 칸마다 분류가 둘 이상."""
    t, out, groups, table = c["train"], [], defaultdict(list), defaultdict(set)
    size = lambda x: next((b for b in BINS if b[0] <= len(x["input"]["body"]) <= b[1]), None)   # noqa: E731
    same = {"길이 구간": size, "게시판": lambda x: x["input"].get("board"), "트랙": lambda x: x["track"],
            "기존 이슈 목록": lambda x: tuple(x["input"]["context"]["known_issues"]), "공지": lambda x: x["input"]["context"]["update_note"]}
    for x in d["extra"]:
        groups[x["group"]].append(x)
        table[(x["input"]["context"]["known_issues"] == NO_ISSUES, board_kind(x))].add(x["labels"]["분류"][0])
        out += [("검사 6", x["id"], "본문 길이가 구간 밖")] * (size(x) is None)
        if x["pair"]["axis"][0] == "④" and x["pair"]["side"] == "중복":
            tag = f"[{x['labels']['모듈'][0]}]"
            out += [("검사 6", x["id"], "중복 글의 모듈이 목록에 없음")] * (not any(k.startswith(tag) for k in x["input"]["context"]["known_issues"]))
    out += [("검사 6", g, f"묶음 안에서 {name} 이 다름") for g, xs in groups.items() for name, f in same.items() if len({f(x) for x in xs}) != 1]
    out += [("검사 6", str(k), "한 분류만 있는 칸") for k, v in table.items() if k[1] != "트랙 B" and len(v) < 2]
    got = dict(Counter(AXES[x["pair"]["axis"][0]] for x in d["extra"]))
    out += [("검사 6", "-", f"유형별 건수 {got}")] * (got != t["extra_counts"])
    n = sum(x["input"]["context"]["known_issues"] == NO_ISSUES for x in d["extra"])
    return out + [("검사 6", "-", f"목록 없음 {n}건")] * (n != t["no_known_issues_n"])


def split_check(d: dict, c: dict) -> list[Problem]:
    """설계 의도 4 — 검증 묶음의 번호·지문·건수와 갈라진 짝."""
    v, t, out = d["validation"], c["train"], []
    out += [("검증 묶음", "-", "source_sha256 이 지금 학습 파일과 다름")] * (
        v["source_sha256"] != {p.name: lf_sha256(p) for p in (V18_TRAIN_CLEAN, V18_TRAIN_EXTRA)})
    out += [("검증 묶음", "-", "시드가 기준 파일과 다름")] * (v["seed"] != t["validation_seed"])
    for src in ("clean", "extra"):
        ids, items = v[src], {x["id"]: x for x in d[src]}
        if len(items) != len(d[src]) or len(set(ids)) != len(ids) or not set(ids) <= set(items):
            out.append(("검증 묶음", src, "번호가 겹치거나 학습 파일에 없음"))
            continue
        held = {items[i]["group"] for i in ids}
        out += [("검증 묶음", x["id"], "짝이 학습과 검증으로 갈라짐") for x in d[src] if x["group"] in held and x["id"] not in ids]
    n = {"c1": len(d["clean"]) - len(v["clean"]), "c2": len(d["clean"]) + len(d["extra"]) - len(v["clean"]) - len(v["extra"])}
    out += [("검증 묶음", "-", f"건수가 기준 파일과 다름: {n}, 검증 {len(v['clean']) + len(v['extra'])}")] * (
        {**n, "c3": n["c2"]} != t["train_n"] or len(v["clean"]) + len(v["extra"]) != t["validation_n"])
    return out


def problems(d: dict, c: dict, refs: dict) -> list[Problem]:
    out = label_check(d, c) + split_check(d, c) + pair_check(d, c) + overlap_check(d, refs, c)
    return out + [("검사 7", i, why) for i, why in rationale.check_confirmed(d["rationale"], {x["id"]: x for x in d["clean"] + d["extra"]})[0]]


# ---- 만들기 ----

def line(x: dict, answer: str) -> str:
    """Colab 노트북이 읽는 한 줄(v1.7 4-2 입력과 같은 모양)."""
    strict = check_format(answer)
    if any(len(v) != 1 for f, v in x["labels"].items() if f != "risk") or not strict["strict_pass"]:   # 설계 의도 3
        raise SystemExit(f"{x['id']}: 값이 하나가 아니거나 답이 8칸 형식을 어깁니다 {strict['failed_rules']}")
    return json.dumps({"id": x["id"], "messages": [{"role": "user", "content": build_prompt(x, "v2.3")},
                                                   {"role": "assistant", "content": answer}]}, ensure_ascii=False) + "\n"


def names(cond: str, c: dict) -> dict[str, str]:
    k = CONDS.index(cond) + 1
    return {"train": f"1-c-{k}_학습_{c['train']['train_n'][cond]}건.jsonl", "val": f"1-c-{k}_검증_{c['train']['validation_n']}건.jsonl"}


def build(d: dict, c: dict) -> dict[str, dict[str, str]]:
    """설계 의도 1·2 — {조건: {"train": 글, "val": 글}}."""
    tpl, why = route.load_ticket(V17_7A_TICKET), {x["id"]: x for x in d["rationale"]["items"]}
    held = {*d["validation"]["clean"], *d["validation"]["extra"]}
    out = {}
    for cond in CONDS:
        answer = (lambda x: rationale.full_answer(why[x["id"]], x, tpl)) if cond == "c3" else (lambda x: answer_text(x, tpl))
        pool = d["clean"] + (d["extra"] if cond != "c1" else [])
        out[cond] = {"train": "".join(line(x, answer(x)) for x in pool if x["id"] not in held),
                     "val": "".join(line(x, answer(x)) for x in d["clean"] + d["extra"] if x["id"] in held)}
        want = {"train": c["train"]["train_n"][cond], "val": c["train"]["validation_n"]}
        if (got := {k: v.count("\n") for k, v in out[cond].items()}) != want:
            raise SystemExit(f"{cond}: 줄 수 {got} 가 기준 파일 {want} 과 다릅니다")
    return out


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="v1.8 1-c 학습·검증 입력 만들기")
    p.add_argument("--check", action="store_true", help="검사만 하고 파일은 만들지 않음")
    args = p.parse_args(argv)
    c, d = load_criteria(), load_data()
    bad = problems(d, c, references(c))
    print(f"검사(계획 §4.5): 위반 {len(bad)}건")
    for row in bad[:30]:
        print("  ", *row)
    if bad:
        return 1
    if args.check:
        return 0
    SFT_INPUT_DIR.mkdir(parents=True, exist_ok=True)
    for cond, files in build(d, c).items():
        for kind, text in files.items():
            path = SFT_INPUT_DIR / names(cond, c)[kind]
            path.write_text(text, encoding="utf-8", newline="")
            print(f"{rel(path)}  {text.count(chr(10))}줄  sha256 {sha(text)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
