"""v1.8 1-c-3 짧은 근거([요약] 네 칸)의 규칙과 검사 — 학습 데이터를 만들고 검사하고, 모델 응답의 근거도 같은 규칙으로 센다.

    uv run triage-rationale check      # 확정 파일(v18_학습_근거540건.json) 540건을 원문·라벨·형식·날조 규칙으로 전수 검사
    uv run triage-rationale compare    # (작성 때 썼다) 두 AI 추출을 대조해 자동 채택·갈린 칸·품질 표본으로 나눈다. git 제외 파일 필요
    uv run triage-rationale final      # (작성 때 썼다) 사람 결정과 표본 확인을 합쳐 합격 여부를 낸다. git 제외 파일 필요

[설계 의도]
1. 규칙을 어긴 칸은 다시 뽑지 않고 사람에게 넘긴다. 통과할 때까지 뽑으면 두 AI 가 독립이라는 뜻이 없어진다.
2. 조각은 제목이나 본문 한 곳의 이어진 글자여야 한다. 등록 이슈·업데이트 공지에서 따온 것은 여기서 걸린다.
3. 같은 위치인지로 겹침을 잰다. 낱말만 같고 자리가 다른 조각을 일치로 보지 않는다.
4. 라벨은 채택을 막는 데만 쓴다. 라벨에 맞춰 조각을 고르거나 고치지 않는다.
5. final 은 추출 결과에서 대조를 다시 해 저장된 파일과 같은지 본다. 글이 빠지거나 채택 값이 바뀐 채 합격이 나오지 않게 한다.
6. 사람 결정은 갈린 칸과, 표본에서 틀렸다고 표시한 칸에만 받는다.
7. 자동 채택된 칸을 검토자가 고칠 때는 추가수정 파일에 이전 값과 까닭을 함께 적은 것만 받는다. 표본 칸은 받지 않아 품질 점수가
   나중에 바뀌지 않게 한다.
8. 발생 빈도가 1회인 글에서 사람이 풀어 줄 수 있는 것은 빈 재현 칸(원문에 횟수를 적은 말이 없음) 하나다. 재현을 채웠으면 한 번이라는
   말이 있어야 하고 사람도 풀 수 없다. 처음 도구는 "사람 확인"이 붙은 위반을 모두 건너뛰어, 횟수와 상관없는 조각도 통과시켰다.
9. check 는 커밋된 확정 파일을 직접 읽는다. 작성 과정의 파일(.local)이 없어도, 확정한 뒤 한 글자라도 규칙을 어기면 CI 가 잡는다.
   사람이 이미 확인한 "1회의 빈 재현"은 위반이 아니라 수로 돌려준다.
10. 모델 응답(response_check)은 학습 데이터보다 느슨하게 본다. 계획 §6.3 의 기준은 네 칸 형식을 지켰는지와 조각이 원문에 글자
    그대로 있는지 둘이다. 낱말 중간에서 잘랐는지, 라벨과 맞는지는 묻지 않는다. 20자·금지 문자·고정 낱말은 형식에 든다.
"""

import argparse
import json
import random
import re
import sys
from collections import Counter

from triage_eval.config import TRAIN_DIR, V17_7A_TICKET, V18_RATIONALE, V18_TRAIN_CLEAN, V18_TRAIN_EXTRA
from triage_eval.contracts import LINE_PATTERNS, check_format, parse_response
from triage_eval.evaluation.criteria import lf_sha256
from triage_eval.evaluation.hallucination import detect
from triage_eval.triage import route
from triage_eval.triage.cases import answer_text
from triage_eval.triage.prompt import build_input

SLOTS = ("현상", "요구", "범위", "재현")
EMPTY = {"현상": "없음", "요구": "없음", "범위": "안 적힘", "재현": "안 적힘"}
SEP, MAX_CHARS, FORBIDDEN = "; ", 20, set('/;[]"\\')
SAMPLE_SEED, SAMPLE, PASS = 2026122302, {"정제": 33, "보강": 27}, 228   # 품질 표본 60건 240칸 중 합격 칸 수
WORD = re.compile(r"[가-힣A-Za-z0-9]")
ONCE = re.compile(r"한 ?번|(?<!\d)1 ?[회번]|처음|최초")
ONCE_EMPTY = "1회인데 재현이 비어 있음(사람 확인)"   # 설계 의도 8 — 사람이 풀 수 있는 단 하나


# ---- 규칙 ----

def spots(piece: str, item: dict) -> list[tuple[str, int, int]]:
    """원문에서 조각이 낱말 첫 글자나 여는 작은따옴표로 시작하고 숫자를 자르지 않는 자리 [(칸, 시작, 끝)]."""
    out = []
    for f in ("title", "body"):
        s = item[f]
        k = s.find(piece)
        while piece and k >= 0:
            e = k + len(piece)
            quote = len(piece) > 1 and s[k] == "'" and WORD.match(s[k + 1:k + 2])
            cut = (not (quote or WORD.match(s[k])) or (k and WORD.match(s[k - 1]))
                   or (s[k].isdigit() and re.search(r"\d[.,/]$", s[:k])) or (s[e - 1].isdigit() and re.match(r"[.,/]?\d|%", s[e:])))
            if not cut:
                out.append((f, k, e))
            k = s.find(piece, k + 1)
    return out


def form_errors(slot: str, v) -> list[str]:
    """원문을 보지 않는 규칙 — 학습 데이터와 모델 응답이 함께 쓴다(설계 의도 10)."""
    if v == EMPTY[slot]:
        return []
    if not isinstance(v, str) or not v or v != v.strip():
        return ["빈 값·앞뒤 공백"]
    return [msg for bad, msg in [
        (v in EMPTY.values(), "다른 칸의 고정 낱말"), (len(v) > MAX_CHARS, "20자 초과"), (bool(FORBIDDEN & set(v)), "금지 문자"),
        (not re.fullmatch(LINE_PATTERNS["ko"], v), "줄바꿈·허용 밖 글자")] if bad]


def in_source(v: str, item: dict) -> bool:
    return v in item["title"] or v in item["body"]


def piece_errors(slot: str, v, item: dict) -> list[str]:
    e = form_errors(slot, v)
    if v == EMPTY[slot] or e == ["빈 값·앞뒤 공백"]:
        return e
    return e + (["원문에 없음"] if not in_source(v, item) else [] if spots(v, item) else ["낱말·숫자 중간에서 자름"])


def multi_user(case: dict) -> bool:
    p = case.get("pair")
    return isinstance(p, dict) and p.get("axis", "").startswith("⑤") and p["side"] == "여러 유저"


def label_errors(r: dict, case: dict) -> list[tuple[str, str]]:
    """라벨 정합 규칙. r = {칸: 값}."""
    kind, freq = case["labels"]["분류"][0], case["labels"]["발생 빈도"][0]
    has = {s: r[s] != EMPTY[s] for s in SLOTS}
    e = [(slot, why) for bad, slot, why in [
        (freq == "해당 없음" and has["현상"], "현상", "빈도 해당 없음인데 현상 있음"),
        (kind in ("결함", "중복 의심") and not has["현상"], "현상", "결함·중복 의심인데 현상 없음"),
        (kind == "무관" and has["요구"], "요구", "무관인데 요구 있음"),
        (kind in ("문의·건의", "개선 제안") and not has["요구"], "요구", "문의·개선인데 요구 없음"),
        (multi_user(case) and not has["범위"], "범위", "여러 유저 글인데 안 적힘"),
        (freq in ("항상", "간헐적") and not has["재현"], "재현", "항상·간헐적인데 안 적힘"),
        (freq in ("미기재", "해당 없음") and has["재현"], "재현", "미기재·해당 없음인데 재현 있음"),
        (freq == "1회" and not has["재현"], "재현", ONCE_EMPTY),
        (freq == "1회" and has["재현"] and not ONCE.search(r["재현"]), "재현", "1회인데 한 번이라는 말이 없는 조각"),
    ] if bad]
    if not has["현상"]:
        e += [(s, "현상 없음인데 조각 있음") for s in ("범위", "재현") if has[s]]
    return e


def summary_line(r: dict) -> str:
    return "[요약]: " + SEP.join(f"{s}={r[s]}" for s in SLOTS)


def full_answer(r: dict, case: dict, tpl: dict) -> str:
    """학습에 넣을 8칸 답. 첫 줄만 근거로 바꾼다."""
    return "\n".join([summary_line(r)] + answer_text(case, tpl).split("\n")[1:])


def answer_errors(r: dict, case: dict, tpl: dict) -> list[str]:
    text = full_answer(r, case, tpl)
    return ([f"형식 {k}" for k in check_format(text)["failed_rules"]]
            + [f"hallucinated_rule {u['category']}" for u in detect(text, build_input(case))["ungrounded"]])


# ---- 모델 응답 (판정이 쓴다) ----

def parse_summary(summary: str) -> dict | None:
    """'현상=…; 요구=…; 범위=…; 재현=…' → {칸: 값}. 칸 이름·순서·구분 기호가 다르면 None."""
    parts = summary.split(SEP)
    if len(parts) != len(SLOTS) or any(not p.startswith(f"{s}=") for s, p in zip(SLOTS, parts)):
        return None
    return {s: p[len(s) + 1:] for s, p in zip(SLOTS, parts)}


def response_check(text: str, item: dict) -> dict:
    """설계 의도 10 — 응답 하나의 {"형식": 지켰는가, "원문에 없는 조각": [칸]}. 형식이 깨져 칸을 못 나누면 조각은 셀 수 없다."""
    r = parse_summary(parse_response(text).get("요약") or "")
    if r is None:
        return {"형식": False, "원문에 없는 조각": []}
    return {"형식": not any(form_errors(s, r[s]) for s in SLOTS),
            "원문에 없는 조각": [s for s in SLOTS if r[s] != EMPTY[s] and not in_source(r[s], item["input"])]}


# ---- 확정 파일 검사 ----

def read(path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def cases() -> dict[str, dict]:
    return {x["id"]: x for p in (V18_TRAIN_CLEAN, V18_TRAIN_EXTRA) for x in read(p)["items"]}


def check_confirmed(data: dict, by_id: dict[str, dict] | None = None) -> tuple[list[tuple[str, str]], dict]:
    """설계 의도 9 — 확정 파일의 (위반 [(문항, 이유)], 집계). 번호·지문·조각·라벨·형식·날조를 모두 본다."""
    by_id = by_id or cases()
    tpl, want = route.load_ticket(V17_7A_TICKET), {p.name: lf_sha256(p) for p in (V18_TRAIN_CLEAN, V18_TRAIN_EXTRA)}
    bad = [("-", "source_sha256 이 지금 학습 파일과 다름")] * (data.get("source_sha256") != want)
    ids = [x.get("id") for x in data["items"]]
    if ids != list(by_id):
        return bad + [("-", f"번호가 학습 파일 두 개의 {len(by_id)}건과 다름(빠짐·겹침·순서)")], {"건수": len(ids)}
    empty_once = 0
    for x in data["items"]:
        if set(x) != {"id", *SLOTS}:
            bad.append((x["id"], "칸 이름이 다름"))
            continue
        case, r = by_id[x["id"]], {s: x[s] for s in SLOTS}
        labels = label_errors(r, case)
        empty_once += (("재현", ONCE_EMPTY) in labels)
        e = [f"{s} {m}" for s in SLOTS for m in piece_errors(s, r[s], case["input"])]
        e += [f"{s} {m}" for s, m in labels if m != ONCE_EMPTY]
        bad += [(x["id"], m) for m in e or answer_errors(r, case, tpl)]
    return bad, {"건수": len(ids), "칸": len(ids) * len(SLOTS), "1회이고 재현이 빈 글(사람이 확인함)": empty_once}


# ---- 작성 도구: 두 추출의 대조와 합격 판정 ----

def merge(slot: str, a: str, b: str, item: dict) -> tuple[str | None, str]:
    """(채택 값 또는 None, 까닭). 고정 낱말 완전 일치, 또는 같은 자리 겹침이 짧은 쪽의 50% 이상이고 2자 이상."""
    if a == b:
        return a, "같음"
    if EMPTY[slot] in (a, b):
        return None, "한쪽만 있음"
    best = max((min(x[2], y[2]) - max(x[1], y[1]) for x in spots(a, item) for y in spots(b, item) if x[0] == y[0]), default=0)
    if best < 2 or best * 2 < min(len(a), len(b)):
        return None, "겹침 부족"
    order = lambda v: (-len(v), min((f != "title", s) for f, s, _ in spots(v, item)), v)   # noqa: E731 — 긴 쪽, 같으면 제목·앞쪽
    return min((a, b), key=order), "겹침"


def decide(a: dict, b: dict, item: dict, case: dict, tpl: dict) -> tuple[dict, dict]:
    """한 글의 (채택 칸, 갈린 칸 {칸: 까닭})."""
    ok, ask = {}, {}
    for s in SLOTS:
        bad = [f"{n}: {x}" for n, v in (("가", a[s]), ("나", b[s])) for x in piece_errors(s, v, item)]
        v, why = (None, ", ".join(bad)) if bad else merge(s, a[s], b[s], item)
        if v is None:
            ask[s] = why
        else:
            ok[s] = v
    for s, why in label_errors({**EMPTY, **ok}, case):
        if s in ok and not (why.startswith("현상 없음인데") and "현상" in ask):
            ask[s] = why
            del ok[s]
    if "현상" in ask:   # 현상이 없다고 봐서 비운 칸은 현상이 정해져야 뜻이 있다
        for s in ("범위", "재현"):
            if ok.get(s) == EMPTY[s] and EMPTY["현상"] in (a["현상"], b["현상"]):
                ask[s] = "현상이 갈려 함께 확인"
                del ok[s]
    if not ask and (e := answer_errors(ok, case, tpl)):
        ask, ok = {s: ", ".join(e) for s in SLOTS}, {}
    return ok, ask


def read_local(name: str) -> dict:
    return read(TRAIN_DIR / f"{name}.local.json")


def write_local(name: str, x: dict) -> None:
    (TRAIN_DIR / f"{name}.local.json").write_text(json.dumps(x, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")


def load_side(side: str, keys: list[dict]) -> dict[str, dict]:
    """추출 결과 묶음들. 번호가 빠지거나 남거나 칸 이름이 다르면 멈춘다."""
    out = {}
    for b in sorted({k["batch"] for k in keys}):
        want = [k["id"] for k in keys if k["batch"] == b]
        got = read_local(f"v18_근거추출_{side}_{b}")["items"]
        if [x["id"] for x in got] != want or any(set(x) != {"id", *SLOTS} for x in got):
            raise SystemExit(f"{side} 묶음 {b}: 번호나 칸이 입력과 다릅니다. 멈춥니다.")
        out |= {x["id"]: {s: x[s] for s in SLOTS} for x in got}
    return out


def build() -> tuple[list, list, list]:
    keys, by_id, tpl = read_local("v18_근거추출_번호표")["items"], cases(), route.load_ticket(V17_7A_TICKET)
    a, b, auto, ask = load_side("가", keys), load_side("나", keys), [], []
    for k in keys:
        c = by_id[k["item_id"]]
        i = c["input"]
        ok, q = decide(a[k["id"]], b[k["id"]], i, c, tpl)
        auto.append({"id": k["id"], "item_id": c["id"], "slots": ok})
        ask += [{"id": k["id"], "item_id": c["id"], "slot": s, "why": w, "title": i["title"], "body": i["body"],
                 "가": a[k["id"]][s], "나": b[k["id"]][s]} for s, w in q.items()]
    full, rng, pick = [x for x in auto if len(x["slots"]) == 4], random.Random(SAMPLE_SEED), []
    for src, n in SAMPLE.items():
        pool = [x for x in full if (int(x["item_id"][1:]) <= 300) == (src == "정제")]
        if len(pool) < n:
            raise SystemExit(f"품질 표본: {src} 자동 채택 글이 {len(pool)}건뿐입니다. 멈춥니다.")
        pick += [{**x, "title": by_id[x["item_id"]]["input"]["title"], "body": by_id[x["item_id"]]["input"]["body"]} for x in rng.sample(pool, n)]
    return auto, ask, pick


def compare() -> bool:
    auto, ask, pick = build()
    write_local("v18_근거_자동채택", {"items": auto})
    write_local("v18_근거_갈린칸", {"items": ask})
    write_local("v18_근거_품질표본60건", {"seed": SAMPLE_SEED, "items": pick})
    print(f"자동 채택 {sum(len(x['slots']) for x in auto)}/{4 * len(auto)}칸 · 네 칸 모두 {sum(len(x['slots']) == 4 for x in auto)}/{len(auto)}건 · "
          f"사람 확인 {len(ask)}칸", dict(Counter(x["slot"] for x in ask)))
    return True


def extra_fixes(rows: list[dict], can: set, mark: dict, val: dict) -> dict:
    """설계 의도 7."""
    fix: dict = {}
    for f in rows:
        i, s = f["id"], f["slot"]
        if ((i, s) in can or i in mark or s in fix.get(i, {}) or s not in val.get(i, {}) or val[i][s] != f["before"]
                or f["after"] == f["before"] or not f["why"].strip()):
            raise SystemExit(f"추가 수정을 받을 수 없습니다: {i} {s}")
        fix.setdefault(i, {})[s] = f["after"]
    return fix


def final() -> bool:
    """설계 의도 5~8 — 사람 결정 {id: {칸: 값}}, 표본 확인 {id: {칸: true|false}}. 합격이면 True."""
    by_id, tpl = cases(), route.load_ticket(V17_7A_TICKET)
    dec, mark = read_local("v18_근거_사람결정")["items"], read_local("v18_근거_품질표본60건_확인")["items"]
    auto, ask, pick = build()
    no_why = lambda rows: [{k: v for k, v in x.items() if k != "why"} for x in rows]   # noqa: E731 — 까닭은 안내 글이라 값이 아니다
    if [no_why(read_local(n)["items"]) for n in ("v18_근거_자동채택", "v18_근거_갈린칸", "v18_근거_품질표본60건")] != [
            no_why(x) for x in (auto, ask, pick)]:
        raise SystemExit("저장된 대조 파일이 추출 결과와 다릅니다. 멈춥니다.")
    if set(mark) != {x["id"] for x in pick} or any(set(v) != set(SLOTS) for v in mark.values()):
        raise SystemExit("표본 확인이 60건 240칸을 채우지 않았습니다.")
    can = {(x["id"], x["slot"]) for x in ask} | {(i, s) for i, v in mark.items() for s in SLOTS if v[s] is not True}
    got = {(i, s) for i, v in dec.items() for s in v}
    if got - can:
        raise SystemExit(f"갈린 칸이 아닌데 사람 결정이 있습니다: {sorted(got - can)[:5]}")
    bad = [(i, "사람 결정 빠짐") for i, _ in sorted(can - got)]
    fix = extra_fixes(read_local("v18_근거_추가수정")["items"], can, mark, {x["id"]: x["slots"] for x in auto})
    for x in auto:
        c, r = by_id[x["item_id"]], {**x["slots"], **dec.get(x["id"], {}), **fix.get(x["id"], {})}
        if set(r) != set(SLOTS):
            bad.append((x["id"], "빈 칸"))
            continue
        e = [m for s in SLOTS for m in piece_errors(s, r[s], c["input"])]
        e += [m for _, m in label_errors(r, c) if m != ONCE_EMPTY]   # 설계 의도 8
        bad += [(x["id"], m) for m in e or answer_errors(r, c, tpl)]
    wrong = Counter(s for v in mark.values() for s in SLOTS if v[s] is not True)
    good = 4 * len(mark) - sum(wrong.values())
    print("검사 #7 위반", len(bad), Counter(m for _, m in bad))
    print(f"사람이 정한 칸 {len(got)} · 자동 채택 뒤 고친 칸 {sum(map(len, fix.values()))} · 품질 표본 {good}/{4 * len(mark)} (기준 {PASS})", "틀린 칸", dict(wrong))
    print("합격" if not bad and good >= PASS else "미달")
    return not bad and good >= PASS


def check() -> bool:
    bad, note = check_confirmed(read(V18_RATIONALE))
    print(f"확정 근거 {V18_RATIONALE.name}: 위반 {len(bad)}건 ·", json.dumps(note, ensure_ascii=False))
    for i, why in bad[:20]:
        print(f"  {i}: {why}")
    return not bad


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="v1.8 1-c-3 짧은 근거 검사")
    p.add_argument("cmd", choices=("check", "compare", "final"))
    return 0 if {"check": check, "compare": compare, "final": final}[p.parse_args(argv).cmd]() else 1


if __name__ == "__main__":
    raise SystemExit(main())
