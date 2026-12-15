"""기준서 사례 주입(v1.7 3) — 사례 묶음을 읽고, 누수를 검사하고, 리포트와 비슷한 사례 k건을 BM25로 찾아 프롬프트 블록으로 만든다.

[설계 의도]
1. 사례 묶음은 개발용·최종용과 겹치면 안 된다(보고서/v1.7_3_계획.md §2.4). 읽을 때마다 묶음 번호, 문장 정규화 해시,
   글자 3-그램 자카드 유사도로 두 세트와 대조하고 하나라도 걸리면 멈춘다. 걸린 경우 사례 번호와 세트 이름만 내고
   상대 문항의 글은 내지 않는다(봉인 최종용).
2. 검색은 가장 단순한 BM25부터(v1.7 계획 §5 순서). 형태소 분석기 없이 낱말 안의 글자 2-그램으로 자르고, 조절 값은
   교과서 값으로 고정한다. 같은 트랙의 사례만 찾는다. 점수가 같으면 사례 번호 순이라 결과가 늘 같다.
3. 사례의 정답 8칸은 라벨로만 만든다. [요약]은 사례 제목 한 줄, [누락 정보 및 권장 조치]는 7-a 양식(route.auto_ticket 과
   같은 함수)이다. 사례에 자유 서술이 없어야 모델이 사례 글을 리포트 답에 옮겨 쓰는 날조가 생기지 않는다.
"""

import hashlib
import json
import math
import re
import tomllib
import unicodedata
from collections import Counter
from pathlib import Path

from triage_eval.config import V16_DEV, V16_FINAL, V17_3_CASES, V17_3_RETRIEVAL, V17_7A_TICKET
from triage_eval.contracts import ENUMS, FIELDS, MODULES, NO_MODULE
from triage_eval.triage import route
from triage_eval.triage.prompt import build_input

JUDGE = ["분류", "우선순위", "모듈", "재현 정보", "발생 빈도", "처리"]
KNOWN = {"meta": {"plan", "version"}, "bm25": {"ngram", "k1", "b", "same_track"},
         "prompt": {"header", "note"}, "leak": {"ngram", "jaccard_max", "group_prefix"}}


def load_settings(path: Path = V17_3_RETRIEVAL) -> dict:
    c = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    problems = [f"모르는 섹션 [{s}]" for s in c if s not in KNOWN]
    problems += [f"[{s}] 모르는 키 {k!r}" for s, body in c.items() if s in KNOWN for k in body if k not in KNOWN[s]]
    problems += [f"[{s}] {k} 가 없습니다" for s, keys in KNOWN.items() for k in keys if k not in c.get(s, {})]
    if problems:
        raise ValueError("사례 검색 설정 오류 → " + "; ".join(problems))
    return c


def norm(text: str) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text)).lower()


def text_of(item: dict) -> str:
    return (item["input"].get("title") or "") + "\n" + (item["input"].get("body") or "")


def grams(text: str, n: int) -> set[str]:
    t = norm(text)
    return {t[i:i + n] for i in range(len(t) - n + 1)}


def leak_problems(cases: list[dict], others: dict[str, list[dict]], s: dict) -> list[str]:
    """설계 의도 1 — others = {"개발용": [...], "최종용": [...]}. 걸린 사례 번호와 세트 이름만."""
    lk, problems = s["leak"], []
    for name, items in others.items():
        groups = {i.get("group") for i in items}
        hashes = {hashlib.sha256(norm(text_of(i)).encode()).hexdigest() for i in items}
        other_grams = [grams(text_of(i), lk["ngram"]) for i in items]
        for c in cases:
            g = grams(text_of(c), lk["ngram"])
            if c["group"] in groups:
                problems.append(f"{c['id']}: 묶음 번호가 {name}와 겹침")
            if hashlib.sha256(norm(text_of(c)).encode()).hexdigest() in hashes:
                problems.append(f"{c['id']}: 정규화 본문이 {name} 문항과 같음")
            if any(len(g & o) / len(g | o) >= lk["jaccard_max"] for o in other_grams if g | o):
                problems.append(f"{c['id']}: {name} 문항과 비슷한 문장(자카드 {lk['jaccard_max']} 이상)")
    return problems


def load_cases(path: Path = V17_3_CASES, settings: dict | None = None,
               against: dict[str, Path] | None = None) -> list[dict]:
    """사례 묶음 읽기 — 라벨 값·번호·누수를 검사한다(설계 의도 1)."""
    s = settings or load_settings()
    cases = json.loads(Path(path).read_text(encoding="utf-8"))["items"]
    allowed = {**ENUMS, "모듈": MODULES + [NO_MODULE]}
    problems = [f"{c['id']}: {f} 값 {v!r}" for c in cases for f in JUDGE for v in c["labels"].get(f, [None])
                if v not in allowed[f]]
    problems += [f"{c['id']}: 묶음 번호는 {s['leak']['group_prefix']} 로 시작" for c in cases
                 if not c["group"].startswith(s["leak"]["group_prefix"])]
    ids = [c["id"] for c in cases]
    problems += [f"겹친 번호 {i}" for i in set(ids) if ids.count(i) > 1]
    against = {"개발용": V16_DEV, "최종용": V16_FINAL} if against is None else against
    others = {n: json.loads(Path(p).read_text(encoding="utf-8"))["items"] for n, p in against.items()}
    problems += leak_problems(cases, others, s)
    if problems:
        raise ValueError("사례 묶음 오류 → " + "; ".join(problems))
    return cases


def tokens(text: str, n: int) -> list[str]:
    """설계 의도 2 — 낱말 안의 글자 n-그램(n보다 짧은 낱말은 그대로)."""
    words = re.findall(r"\w+", unicodedata.normalize("NFKC", text).lower())
    return [w[i:i + n] for w in words for i in range(max(len(w) - n + 1, 1))]


def build_index(cases: list[dict], settings: dict | None = None) -> dict:
    s = settings or load_settings()
    n = s["bm25"]["ngram"]
    docs = [(c, Counter(tokens(text_of(c), n))) for c in cases]
    df = Counter(t for _, tf in docs for t in tf)
    avgdl = sum(sum(tf.values()) for _, tf in docs) / len(docs)
    return {"settings": s, "docs": docs, "df": df, "avgdl": avgdl, "n_docs": len(docs),
            "ticket": route.load_ticket(V17_7A_TICKET)}


def search(index: dict, item: dict, k: int) -> list[dict]:
    """설계 의도 2 — BM25 상위 k건. 같은 트랙만, 동점은 사례 번호 순."""
    bm = index["settings"]["bm25"]
    q = Counter(tokens(text_of(item), bm["ngram"]))
    N, avgdl = index["n_docs"], index["avgdl"]

    def score(tf: Counter) -> float:
        dl = sum(tf.values())
        return sum(math.log(1 + (N - index["df"][t] + 0.5) / (index["df"][t] + 0.5))
                   * tf[t] * (bm["k1"] + 1) / (tf[t] + bm["k1"] * (1 - bm["b"] + bm["b"] * dl / avgdl))
                   for t in q if t in tf)
    pool = [(c, tf) for c, tf in index["docs"] if not bm["same_track"] or c["track"] == item["track"]]
    return [c for c, _ in sorted(pool, key=lambda p: (-score(p[1]), p[0]["id"]))[:k]]


def answer_text(case: dict, tpl: dict) -> str:
    """설계 의도 3 — 라벨만으로 만든 정답 8칸."""
    pred = {f: ", ".join(case["labels"][f]) for f in JUDGE}
    text = {**pred, "요약": route.ticket_title(case["input"], tpl),
            "누락 정보 및 권장 조치": route.ticket_missing(case["track"], pred, tpl)}
    return "\n".join(f"[{f}]: {text[f]}" for f in FIELDS)


def examples_block(index: dict, item: dict, k: int) -> tuple[str, list[str]]:
    """프롬프트에 넣을 [참고 사례] 블록과 가져온 사례 번호."""
    found = search(index, item, k)
    p = index["settings"]["prompt"]
    parts = [p["header"], p["note"]]
    for n, c in enumerate(found, start=1):
        parts += ["", f"(사례 {n})", build_input(c), "(사례 정답)", answer_text(c, index["ticket"])]
    return "\n".join(parts) + "\n", [c["id"] for c in found]


def assets_sha256() -> dict:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (V17_3_CASES, V17_3_RETRIEVAL)}
