"""v1.8 Phase 0 — 게임 단위 분할, 2인 IAA 시트, IAA 집계 (보고서/v1.8_phase0_계획.md). LLM 을 부르지 않는다.

사용법:
    uv run triage-phase0 split     # 정제 풀 → 봉인 최종용 100건·개발용 120건(.local.json) + 분할 기록(.md). 한 번만
    uv run triage-phase0 sheet     # IAA 시트(라벨러 B 50건·라벨러 A 신규 20건)와 연습 4건 시트
    uv run triage-phase0 iaa --a <라벨러 A 시트> --b <라벨러 B 시트>   # 칸별 일치율·κ·구간·판정
    uv run triage-phase0 merge     # P0-D 라벨 병합 → 봉인 100건·개발 120건 라벨 파일(.local.json). 한 번만

[설계 의도]
1. 숫자는 모두 기준 파일(기준/v1.8_phase0_기준.toml)에서 읽는다. 정제 풀의 해시·건수·게임 수가 기준과 다르면 분할하지 않는다.
2. 게임 이름은 group_hint 가 아니라 source_meta 에서 읽는다. group_hint 는 '게임::주제' 인데 라벨 안의 '::' 때문에
   잘린 문항이 있다(계획 §6.1). 원본 파일은 고치지 않는다.
3. 난수기는 단계마다 "시드:단계" 문자열로 새로 만든다. 하나를 이어 쓰면 앞 단계 후보가 하나만 바뀌어도 뒤 단계 추첨이
   모두 바뀐다(계획 §3.2). 후보는 번호 순으로 정렬한 뒤 뽑는다.
4. 추첨은 한 번만 한다. 결과 파일이 이미 있으면 덮어쓰지 않고 멈춘다. 교차 유사 중복을 뺀 봉인 후보가 모자라면 조합을
   다시 고르지 않고 멈춘다.
5. 시트의 입력 문안은 모델 입력과 같은 prompt.build_input 으로 만든다. 트랙과 배경 정보가 있어야 기준서 H-2b·H-2c·H-5 를
   판정할 수 있다. domain_tag·group_hint·욕설 표시·출처·원래 번호는 넣지 않는다.
6. IAA 의 일치율과 κ 는 칸마다 첫 값(최선 답)으로만 센다. 모듈은 첫 모듈, 비면 '해당 없음'. 집합·허용 범위 일치는 참고값.
   라벨러가 적은 값은 신뢰 경계 밖이므로 값 목록 밖 글자와 빈칸을 막는다. 모듈도 빈칸을 막는다(빼먹은 행이 '해당 없음'으로
   숨지 않게). 해당 모듈이 없으면 '해당 없음'을 적는다. 원래 블라인드 라벨의 빈 모듈 목록만 '해당 없음'으로 맞춘다.
7. κ 편중 경고는 합산과 신규 묶음을 모두 본다. 비버그가 많은 신규 실제 리뷰의 편중을 기존 30건이 가리지 않게.
8. (P0-D merge) 라벨을 세트에 합쳐 개발용 200건과 같은 모양(input·track·split·labels)의 새 파일을 만든다. 원래 세트·라벨
   파일은 고치지 않는다. 입력은 라벨러가 본 시트와 같은 new_item_input 이다. 출처 파일의 지문(앞 16자)이 커밋된 기록
   (분할 기록·IAA 결과)에 있어야 합친다 — 기준 파일은 결과를 본 뒤 고치지 않으므로 기대 건수를 새로 넣지 않고, 라벨 파일이
   기록 때와 같은지를 지문으로 본다. 문항 하나라도 칸 누락·값 목록 밖·위험 모순·R10 모순이면 아무 파일도 쓰지 않는다.
   봉인 세트의 문제는 문항 번호와 규칙 코드만 출력한다(본문·라벨 값을 밖으로 내지 않음). 라벨이 없는 정답표 칸
   (must_facts·forbidden 등)은 빈 값이고, 채점은 이 칸이 비면 그 지표를 0건으로 센다. 문항별 text_sha256 은 외부 정제
   단계의 계산이라 여기서 다시 계산하지 않는다. 세트 파일 전체 지문이 분할 기록과 같으면 문항 글도 같다(그대로 옮겨 적음).
   기대 건수(봉인 risk 11·Critical 0 등)는 판정하지 않고 출력하며, 기록과 맞는지는 사람이 본다. 지문을 찾는 기록 파일은
   config 가 가리키는 저장소 문서다. IAA risk 보충 파일은 새로 만드는 것이라 기록 대신 병합 결과에 지문을 남긴다.
9. (P0-D merge) group 은 문항 번호 하나로 둔다. 게임(개발 5개라 2분할이 2:3으로 기움)이나 group_hint(메타데이터 재유입)를
   쓰지 않고, 라벨 메모의 '유사: <번호>' 쌍만 같은 묶음으로 묶는다(계획 §6.2). 봉인 메모는 '유사'와 번호를 콜론 없이
   적었으므로, 메모에 '유사'가 있으면 그 메모의 C번호를 모두 묶는다('유사하지 않음'·'유사 아님' 같은 부정은 묶지 않음). 봉인은 split final 이라 runner 가 --final
   없이 돌리지 않는다.
10. (P0-D merge) P0-D 시트는 위험이 없는 문항을 risk ["없음"]으로 적었다. 라벨 파일과 분할 기록 지문을 바꾸지 않으려고
   병합이 ["없음"] 단독만 [] 로 읽고 그 건수를 출력한다. 섞이거나 겹친 값·null 은 그대로 M2·M1 이다. --check 는 같은
   검사를 하고 파일을 쓰지 않는다(미커밋 코드로 병합 파일이 생기지 않게). 첫 분류·첫 우선순위의 R2 모순도 M4 로 본다.
   규칙은 route.priority_conflict 를 그대로 불러 라우팅과 같은 판단을 쓴다(R2·R10 은 코드를 나눠 둘 다 출력).
   다만 기준서 §1 이 허용한 '문의·건의 + 판단보류'(결함 확인 전 문의)는 라벨 검사에서만 통과시킨다. route 는 그대로 둔다
   (판단보류는 R0 로 어차피 사람에게 가고, v1.7 숫자를 같은 명령으로 다시 내야 한다).
"""

import argparse
import csv
import hashlib
import io
import itertools
import json
import random
import re
import sys
import tomllib
from collections import Counter
from pathlib import Path

from triage_eval.config import (ROOT, V16_BLIND_LABELS, V16_DEV, V18_DEV, V18_DEV_LABELS, V18_DEV_MERGED, V18_IAA_FINAL,
                                V18_IAA_KEY, V18_IAA_RESULT, V18_IAA_RISK, V18_IAA_SHEET_A, V18_IAA_SHEET_B,
                                V18_PHASE0_CRITERIA, V18_POOL, V18_PRACTICE_KEY, V18_PRACTICE_SHEET, V18_SEALED,
                                V18_SEALED_LABELS, V18_SEALED_MERGED, V18_SPLIT_RECORD, rel)
from triage_eval.contracts import ENUMS, MODULES, NO_MODULE
from triage_eval.evaluation.gate import dataset_sha256
from triage_eval.evaluation.score import JUDGED
from triage_eval.triage import route
from triage_eval.triage.prompt import build_input

KNOWN = {
    "meta": {"version", "plan", "guideline"},
    "pool": {"sha256", "track_a", "track_b", "track_a_games", "track_b_games"},
    "split": {"seed", "sealed_games", "sealed_n", "iaa_new_n", "dev_n", "never_sealed", "sealed_profanity_min",
              "sealed_profanity_max", "risk_rate_band", "risk_topics", "expected_eligible"},
    "dedup": {"ngram", "jaccard_min"},
    "sealed_floor": {"risk_items_min", "critical_first_min"},
    "iaa": {"existing_n", "new_n", "existing_track_a", "existing_track_b", "practice_n", "core_fields",
            "record_fields", "low", "high", "kappa_warn", "bootstrap"},
}
VALUES = {f: MODULES + [NO_MODULE] if f == "모듈" else ENUMS[f] for f in JUDGED}


def load_criteria(path: Path = V18_PHASE0_CRITERIA) -> dict:
    """모르는·빠진 섹션과 키, 칸 이름 오류를 막는다."""
    c = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    problems = [f"모르는 섹션 [{s}]" for s in c if s not in KNOWN]
    problems += [f"[{s}] 모르는 키 {k!r}" for s, body in c.items() if s in KNOWN for k in body if k not in KNOWN[s]]
    problems += [f"[{s}] {k} 가 없습니다" for s, keys in KNOWN.items() for k in sorted(keys) if k not in c.get(s, {})]
    if not problems:
        i = c["iaa"]
        if sorted(i["core_fields"] + i["record_fields"]) != sorted(JUDGED):
            problems.append(f"[iaa] core_fields + record_fields 가 6칸 {JUDGED} 와 다릅니다")
        if not 0 < i["low"] < i["high"] <= 1:
            problems.append("[iaa] low < high 가 아닙니다")
        if i["existing_track_a"] + i["existing_track_b"] != i["existing_n"]:
            problems.append("[iaa] existing_track_a + existing_track_b ≠ existing_n")
        if not (ROOT / c["meta"]["plan"]).is_file():
            problems.append(f"파일이 없습니다: {c['meta']['plan']}")
    if problems:
        raise ValueError("v1.8 Phase 0 기준 파일 오류 → " + "; ".join(problems))
    return c


def rng(crit: dict, stage: str) -> random.Random:
    """설계 의도 3."""
    return random.Random(f"{crit['split']['seed']}:{stage}")


def game_of(row: dict) -> str:
    """설계 의도 2. 트랙 A 'appid=…(게임)', 트랙 B 'repo=소유자/저장소#…'."""
    m = re.match(r"appid=\d+\((.+)\)$", row["source_meta"]) or re.match(r"repo=([^#]+)", row["source_meta"])
    if not m:
        raise ValueError(f"{row['clean_id']}: source_meta 에서 게임을 읽지 못함")
    return m.group(1)


def read_pool(crit: dict, path: Path = V18_POOL) -> list[dict]:
    """설계 의도 1."""
    raw = Path(path).read_bytes()
    p = crit["pool"]
    if hashlib.sha256(raw).hexdigest() != p["sha256"]:
        raise SystemExit(f"정제 풀 해시가 기준과 다릅니다: {path}")
    rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
    for r in rows:
        r["game"] = game_of(r)
        r["topic"] = r["group_hint"].rsplit("::", 1)[-1]
    for t, n, g in (("A", p["track_a"], p["track_a_games"]), ("B", p["track_b"], p["track_b_games"])):
        mine = [r for r in rows if r["track_hint"] == t]
        if len(mine) != n or len({r["game"] for r in mine}) != g:
            raise SystemExit(f"트랙 {t}: {len(mine)}건·게임 {len({r['game'] for r in mine})}개, 기준 {n}건·{g}개")
    return rows


def grams(text: str, n: int) -> set[str]:
    """공백·문장부호를 지운 글자 n-gram. n 자 미만이면 빈 집합(계획 §6.2)."""
    s = re.sub(r"[\W_]+", "", text.lower())
    return {s[i:i + n] for i in range(len(s) - n + 1)}


def jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def near_dups(rows: list[dict], crit: dict) -> list[tuple[str, str, float]]:
    """번호와 점수만 낸다. 본문은 밖으로 내지 않는다."""
    n, cut = crit["dedup"]["ngram"], crit["dedup"]["jaccard_min"]
    g = {r["clean_id"]: grams(r["title"] + r["body"], n) for r in rows}
    return [(a, b, round(s, 3)) for a, b in itertools.combinations(sorted(g), 2) if (s := jaccard(g[a], g[b])) >= cut]


def eligible(rows: list[dict], crit: dict) -> list[tuple[str, ...]]:
    """계획 §3.2 배제 조건을 통과하는 게임 조합(트랙 A, 이름 순)."""
    s = crit["split"]
    a = [r for r in rows if r["track_hint"] == "A"]
    risk = lambda rs: sum(r["topic"] in s["risk_topics"] for r in rs) / len(rs)   # noqa: E731
    overall, games = risk(a), sorted({r["game"] for r in a} - set(s["never_sealed"]))
    out = []
    for combo in itertools.combinations(games, s["sealed_games"]):
        pick = [r for r in a if r["game"] in combo]
        prof = sum(r["profanity_flag"] == "1" for r in pick)
        if s["sealed_profanity_min"] <= prof <= s["sealed_profanity_max"] and abs(risk(pick) - overall) <= s["risk_rate_band"]:
            out.append(combo)
    return out


def split(rows: list[dict], crit: dict) -> dict:
    """계획 §3.2 절차 1~3. 설계 의도 3·4."""
    s, key = crit["split"], (lambda r: r["clean_id"])
    combos = eligible(rows, crit)
    if len(combos) != s["expected_eligible"]:
        raise SystemExit(f"배제 조건을 통과한 조합 {len(combos)}개, 기준 {s['expected_eligible']}개 — 추첨하지 않음")
    combo = rng(crit, "combo").choice(combos)
    a = [r for r in rows if r["track_hint"] == "A"]
    pairs = near_dups(a, crit)
    side = {r["clean_id"]: r["game"] in combo for r in a}
    cross = {x for p in pairs if side[p[0]] != side[p[1]] for x in p[:2] if side[x]}
    cand = sorted((r for r in a if side[r["clean_id"]] and r["clean_id"] not in cross), key=key)
    if len(cand) < s["sealed_n"]:
        raise SystemExit(f"교차 유사 중복을 뺀 봉인 후보 {len(cand)}건 < {s['sealed_n']}건 — 멈춤(조합을 다시 고르지 않음)")
    sealed = sorted(rng(crit, "sealed").sample(cand, s["sealed_n"]), key=key)
    dev_pool = sorted((r for r in a if not side[r["clean_id"]]), key=key)
    iaa_new = sorted(rng(crit, "iaa_new").sample(dev_pool, s["iaa_new_n"]), key=key)
    rest = [r for r in dev_pool if r not in iaa_new]
    dev = sorted(rng(crit, "dev").sample(rest, s["dev_n"]), key=key)
    short = sum(not grams(r["title"] + r["body"], crit["dedup"]["ngram"]) for r in a)
    return {"combo": list(combo), "sealed": sealed, "iaa_new": iaa_new, "dev": dev, "pairs": pairs,
            "cross_removed": sorted(cross), "short_texts": short,
            "sealed_leftover": sorted(r["clean_id"] for r in a if side[r["clean_id"]] and r not in sealed)}


ITEM_KEYS = ("clean_id", "pool_id", "game", "source", "lang", "title", "body", "text_sha256")


def write_new(path: Path, text: str) -> None:
    """설계 의도 4 — 있는 파일은 덮어쓰지 않는다."""
    if path.exists():
        raise SystemExit(f"이미 있습니다(한 번만 만든다): {path}")
    path.write_text(text, encoding="utf-8-sig" if path.suffix == ".csv" else "utf-8", newline="")


def write_split(res: dict, crit: dict, sealed_path: Path = V18_SEALED, dev_path: Path = V18_DEV,
                record_path: Path = V18_SPLIT_RECORD) -> None:
    pick = lambda rs, **extra: [{k: r[k] for k in ITEM_KEYS} | extra for r in rs]   # noqa: E731
    sealed = json.dumps({"plan": crit["meta"]["plan"], "items": pick(res["sealed"])}, ensure_ascii=False, indent=1)
    dev = json.dumps({"plan": crit["meta"]["plan"],
                      "items": pick(res["iaa_new"], iaa=True) + pick(res["dev"], iaa=False)}, ensure_ascii=False, indent=1)
    sha = lambda t: hashlib.sha256(t.encode("utf-8")).hexdigest()   # noqa: E731
    ids = lambda rs: ", ".join(r["clean_id"] for r in rs)   # noqa: E731
    games = lambda rs: dict(sorted(Counter(r["game"] for r in rs).items()))   # noqa: E731
    record = "\n".join([
        "# v1.8 Phase 0 분할 기록", "",
        f"[Phase 0 계획](../../{crit['meta']['plan']}) §3.2에 따라 `triage-phase0 split`이 만든 기록이다. 본문이 든 세트 파일은 "
        "저장소에 올리지 않고, 번호·게임·지문(SHA-256)만 남긴다.", "",
        f"- 시드 `{crit['split']['seed']}`(단계별), 정제 풀 SHA-256 `{crit['pool']['sha256']}`",
        f"- 봉인 게임: {', '.join(res['combo'])} · 봉인 {len(res['sealed'])}건 {games(res['sealed'])}",
        f"- 봉인 게임 잔여(사용 금지) {len(res['sealed_leftover'])}건: {', '.join(res['sealed_leftover'])}",
        f"- 개발 쪽: IAA 신규 {len(res['iaa_new'])}건 {games(res['iaa_new'])} · 개발 {len(res['dev'])}건 {games(res['dev'])}",
        f"- 유사 중복 쌍(3-gram 자카드 ≥ {crit['dedup']['jaccard_min']}) {len(res['pairs'])}개: "
        + (", ".join(f"{a}–{b} ({s})" for a, b, s in res["pairs"]) or "없음"),
        f"- 교차 중복으로 봉인 후보에서 뺀 문항: {', '.join(res['cross_removed']) or '없음'} · 3자 미만 글 {res['short_texts']}건", "",
        "| 파일 | 건수 | SHA-256 |", "| :--- | ---: | :--- |",
        f"| `{sealed_path.name}` | {len(res['sealed'])} | `{sha(sealed)}` |",
        f"| `{dev_path.name}` | {len(res['iaa_new']) + len(res['dev'])} | `{sha(dev)}` |", "",
        f"- 봉인 문항: {ids(res['sealed'])}",
        f"- IAA 신규 문항: {ids(res['iaa_new'])}",
        f"- 개발 문항: {ids(res['dev'])}", ""])
    for path in (sealed_path, dev_path, record_path):
        if path.exists():
            raise SystemExit(f"이미 있습니다(한 번만 만든다): {path}")
    write_new(sealed_path, sealed)
    write_new(dev_path, dev)
    write_new(record_path, record)


def new_item_input(item: dict) -> dict:
    """신규 문항을 build_input 이 읽는 모양으로(계획 §5.2: 트랙 A, 배경 정보 '없음')."""
    return {"track": "A", "input": {"board": f"앱스토어 리뷰 — {item['game']}", "posted_at": "미기재",
                                    "title": item["title"], "body": item["body"],
                                    "context": {"update_note": "없음", "known_issues": ["없음"]}}}


def existing_items(crit: dict, blind_path: Path = V16_BLIND_LABELS, dev_path: Path = V16_DEV) -> tuple[list, dict]:
    """(개발용 200건 중 블라인드 문항, 그 문항의 2026-12-10 라벨). 계획 §5.1 실물 조건을 확인한다."""
    blind = {lab["id"]: lab for d in json.loads(Path(blind_path).read_text(encoding="utf-8"))["days"] for lab in d["labels"]}
    dev = [i for i in json.loads(Path(dev_path).read_text(encoding="utf-8"))["items"] if i["id"] in blind]
    i = crit["iaa"]
    tracks = Counter(x["track"] for x in dev)
    if len(dev) != i["existing_n"] or tracks != {"A": i["existing_track_a"], "B": i["existing_track_b"]}:
        raise SystemExit(f"블라인드 ∩ 개발용 {len(dev)}건 {dict(tracks)} — 기준과 다름, 시트를 만들지 않음")
    return sorted(dev, key=lambda x: x["id"]), {x["id"]: blind[x["id"]] for x in dev}


def sheet_csv(rows: list[tuple[int, str]]) -> str:
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["번호", "입력", *JUDGED, "메모"])
    w.writerows([n, text, *[""] * len(JUDGED), ""] for n, text in rows)
    return out.getvalue()


def make_sheets(crit: dict, dev_path: Path = V18_DEV, blind_path: Path = V16_BLIND_LABELS,
                v16_path: Path = V16_DEV, out: dict | None = None) -> dict:
    """설계 의도 5. 칸에는 '최선 답 | 허용 답 …' 으로 적는다."""
    out = out or {"b": V18_IAA_SHEET_B, "a": V18_IAA_SHEET_A, "key": V18_IAA_KEY,
                  "practice": V18_PRACTICE_SHEET, "practice_key": V18_PRACTICE_KEY}
    old, _ = existing_items(crit, blind_path, v16_path)
    new = [x for x in json.loads(Path(dev_path).read_text(encoding="utf-8"))["items"] if x["iaa"]]
    if len(new) != crit["iaa"]["new_n"]:
        raise SystemExit(f"IAA 신규 {len(new)}건 — 기준 {crit['iaa']['new_n']}건")
    entries = [(x["id"], "기존", build_input(x)) for x in old]
    entries += [(x["clean_id"], "신규", build_input(new_item_input(x))) for x in sorted(new, key=lambda x: x["clean_id"])]
    rng(crit, "sheet").shuffle(entries)
    key = {str(n): {"id": i, "group": g} for n, (i, g, _) in enumerate(entries, 1)}
    v16 = json.loads(Path(v16_path).read_text(encoding="utf-8"))["items"]
    blind_ids = {lab["id"] for d in json.loads(Path(blind_path).read_text(encoding="utf-8"))["days"] for lab in d["labels"]}
    pool = sorted((x for x in v16 if x["id"] not in blind_ids), key=lambda x: x["id"])
    practice = rng(crit, "practice").sample(pool, crit["iaa"]["practice_n"])
    write_new(out["b"], sheet_csv([(n, t) for n, (_, _, t) in enumerate(entries, 1)]))
    write_new(out["a"], sheet_csv([(n, t) for n, (_, g, t) in enumerate(entries, 1) if g == "신규"]))
    write_new(out["key"], json.dumps(key, ensure_ascii=False, indent=1))
    write_new(out["practice"], sheet_csv([(n, build_input(x)) for n, x in enumerate(practice, 1)]))
    write_new(out["practice_key"], json.dumps(
        {str(n): {"id": x["id"], "labels": {f: x["labels"][f] for f in JUDGED}, "rationale": x.get("rationale")}
         for n, x in enumerate(practice, 1)}, ensure_ascii=False, indent=1))
    return key


def parse_cell(field: str, cell: str) -> list[str]:
    """설계 의도 6. '최선 | 허용 …'. 모든 칸에서 빈칸은 오류."""
    vals = [v.strip() for v in (cell or "").split("|") if v.strip()]
    if not vals or any(v not in VALUES[field] for v in vals) or len(set(vals)) != len(vals):
        raise ValueError(f"{field}: {cell!r} — 값 목록 밖이거나 비었거나 중복")
    return vals


def read_sheet(path: Path) -> dict[str, dict]:
    """채운 시트 → {시트 번호: {칸: [값…]}}. 오류는 모아서 한 번에 알린다."""
    rows = list(csv.DictReader(io.StringIO(Path(path).read_text(encoding="utf-8-sig"))))
    out, problems = {}, []
    for r in rows:
        try:
            out[r["번호"]] = {f: parse_cell(f, r.get(f, "")) for f in JUDGED}
        except ValueError as e:
            problems.append(f"{r['번호']}번 {e}")
    if problems:
        raise ValueError(f"{path}: " + "; ".join(problems))
    return out


def best(vals: list[str]) -> str:
    return vals[0] if vals else NO_MODULE


def kappa(pairs: list[tuple[str, str]]) -> float | None:
    """Cohen's κ. 우연 일치가 1이면(두 사람 모두 한 범주만 씀) 계산할 수 없어 None."""
    n = len(pairs)
    if not n:
        return None
    po = sum(a == b for a, b in pairs) / n
    ca, cb = Counter(a for a, _ in pairs), Counter(b for _, b in pairs)
    pe = sum(ca[c] * cb[c] for c in ca) / n / n
    return None if pe == 1 else (po - pe) / (1 - pe)


def interval(values: list[float]) -> tuple[float, float] | None:
    v = sorted(x for x in values if x is not None)
    return (v[int(0.025 * (len(v) - 1))], v[int(0.975 * (len(v) - 1))]) if v else None


def field_stats(a: list[list[str]], b: list[list[str]], field: str, crit: dict, group: str = "") -> dict:
    """한 칸, 한 묶음. 설계 의도 6. 허용 범위 일치 = 서로의 최선 답이 상대 목록 안(모듈은 집합 겹침과 같다)."""
    pairs = [(best(x), best(y)) for x, y in zip(a, b)]
    n = len(pairs)
    r = rng(crit, f"bootstrap:{group}:{field}")
    boot = [[pairs[r.randrange(n)] for _ in range(n)] for _ in range(crit["iaa"]["bootstrap"])]
    out = {"n": n, "일치": sum(x == y for x, y in pairs), "κ": kappa(pairs),
           "일치율 구간": interval([sum(x == y for x, y in s) / n for s in boot]),
           "κ 구간": interval([kappa(s) for s in boot]),
           "허용 범위 일치": sum(best(x) in y and best(y) in x for x, y in zip(a, b))}
    out["일치율"] = out["일치"] / n
    if field == "모듈":
        out["집합 완전 일치"] = sum(set(x) == set(y) for x, y in zip(a, b))
    return out


def band(rate: float, crit: dict) -> str:
    i = crit["iaa"]
    return "75% 미만" if rate < i["low"] else "75~90%" if rate < i["high"] else "90% 이상"


def iaa(a_sheet: Path, b_sheet: Path, crit: dict, key_path: Path = V18_IAA_KEY,
        blind_path: Path = V16_BLIND_LABELS, v16_path: Path = V16_DEV) -> dict:
    """계획 §5.3·§5.5. 기존 30건의 라벨러 A 값은 2026-12-10 원래 블라인드 라벨."""
    key = json.loads(Path(key_path).read_text(encoding="utf-8"))
    _, blind = existing_items(crit, blind_path, v16_path)
    a_new, b = read_sheet(a_sheet), read_sheet(b_sheet)
    a = {n: {f: blind[k["id"]][f] or [NO_MODULE] for f in JUDGED} if k["group"] == "기존" else a_new.get(n)
         for n, k in key.items()}   # 설계 의도 6: 빈 모듈 목록 → 해당 없음
    missing = [f"A {n}" for n, v in a.items() if v is None] + [f"B {n}" for n in key if n not in b]
    if missing:
        raise ValueError(f"라벨이 빠진 시트 번호: {missing}")
    groups = {"합산": list(key), "기존": [n for n, k in key.items() if k["group"] == "기존"],
              "신규": [n for n, k in key.items() if k["group"] == "신규"]}
    stats = {g: {f: field_stats([a[n][f] for n in ns], [b[n][f] for n in ns], f, crit, g) for f in JUDGED}
             for g, ns in groups.items()}
    i, verdict = crit["iaa"], {}
    for f in i["core_fields"]:
        rate = min(stats["합산"][f]["일치율"], stats["신규"][f]["일치율"])
        ks = [stats[g][f]["κ"] for g in ("합산", "신규")]   # 설계 의도 7
        verdict[f] = {"판정 값": rate, "구간": band(rate, crit),
                      "κ 경고": any(k is None or k < i["kappa_warn"] for k in ks)}
    return {"stats": stats, "verdict": verdict}


def render(res: dict) -> str:
    pct = lambda x: f"{x:.1%}"   # noqa: E731
    ci = lambda c: f"[{c[0]:.2f}, {c[1]:.2f}]" if c else "—"   # noqa: E731
    lines = []
    for g, fields in res["stats"].items():
        lines.append(f"[{g}]")
        for f, s in fields.items():
            extra = f" · 집합 완전 일치 {s['집합 완전 일치']}" if f == "모듈" else ""
            k = "계산 불가" if s["κ"] is None else f"{s['κ']:.2f}"
            lines.append(f"  {f:6s} 일치 {s['일치']}/{s['n']} = {pct(s['일치율'])} {ci(s['일치율 구간'])} · κ {k} "
                         f"{ci(s['κ 구간'])} · 허용 범위 {s['허용 범위 일치']}{extra}")
    for f, v in res["verdict"].items():
        lines.append(f"[판정] {f}: min(합산, 신규) {pct(v['판정 값'])} → {v['구간']}"
                     + (" · κ 편중 경고 — 불일치 원인을 먼저 점검" if v["κ 경고"] else ""))
    return "\n".join(lines)


RISKS = ("X-1", "X-2", "X-3")
R2_GUIDE_OK = ("문의·건의", "판단보류")   # 설계 의도 10 — 기준서 §1 예외(확인 전 문의·건의)
NOT_SIMILAR = re.compile(r"유사\s*(하지\s*않|아님|없)|비유사|유사.{0,3}아니")   # 설계 의도 9 — 부정 표현은 묶지 않음


def label_problems(lab: dict, table: dict) -> list[tuple[str, str]]:
    """설계 의도 8 — [(규칙 코드, 자세한 내용)]. 첫 값으로 R10 모순을 본다."""
    out = []
    for f in (*JUDGED, "risk"):
        vals, allowed = lab.get(f), RISKS if f == "risk" else VALUES[f]
        if not isinstance(vals, list) or (f != "risk" and not vals):
            out.append(("M1 칸 누락", f))
        elif any(v not in allowed for v in vals) or len(set(vals)) != len(vals):
            out.append(("M2 값 목록 밖·중복", f"{f}={vals}"))
    if out:
        return out
    if "X-1" in lab["risk"] and "Critical" not in lab["우선순위"]:
        out.append(("M3 위험 모순", "X-1 인데 우선순위에 Critical 없음"))
    if lab["우선순위"][0] == "Critical" and "X-1" not in lab["risk"]:
        out.append(("M3 위험 모순", "첫 우선순위 Critical 인데 X-1 없음"))
    if {"X-1", "X-2"} & set(lab["risk"]) and "결함" not in lab["분류"]:
        out.append(("M3 위험 모순", "X-1·X-2 인데 분류에 결함 없음"))
    first = (lab["분류"][0], lab["우선순위"][0])
    if route.priority_conflict(*first) and first != R2_GUIDE_OK:
        out.append(("M4 R2 모순", f"{lab['분류'][0]}·{lab['우선순위'][0]}"))
    if code := route.conflict(lab["분류"][0], lab["처리"][0], table):
        out.append(("M4 R10 모순", f"{lab['분류'][0]}·{lab['처리'][0]} → {code}"))
    return out


def similar_groups(ids: list[str], notes: dict[str, str]) -> tuple[dict[str, str], list[tuple[str, str]]]:
    """설계 의도 9 — ({문항: 묶음}, [세트 밖을 가리킨 (문항, 번호)]). 묶음 이름은 사슬 안 가장 작은 번호."""
    g = {i: i for i in ids}
    pairs = [(i, j) for i, n in notes.items() if "유사" in (n or "") and not NOT_SIMILAR.search(n)
             for j in re.findall(r"C\d+", n) if j != i]
    for _ in pairs:   # 쌍 수만큼 돌면 사슬 끝까지 퍼진다
        for a, b in pairs:
            if a in g and b in g:
                g[a] = g[b] = min(g[a], g[b])
    return g, [(a, b) for a, b in pairs if b not in g]


def merge_set(rows: list[dict], labels: dict[str, dict], notes: dict[str, str], split: str, table: dict,
              subset: dict[str, str] | None = None) -> tuple[list[dict], list[tuple[str, str, str]]]:
    """설계 의도 8·9 — (문항 목록, 문제 [(문항, 규칙 코드, 내용)])."""
    ids = [r["clean_id"] for r in rows]
    problems = [(i, "M0 문항 불일치", "라벨 없음") for i in ids if i not in labels]
    problems += [(i, "M0 문항 불일치", "세트에 없음") for i in labels if i not in ids]
    problems += [(i, c, d) for i in ids if i in labels for c, d in label_problems(labels[i], table)]
    group, stray = similar_groups(ids, notes)
    problems += [(a, "M5 유사 번호가 세트 밖", b) for a, b in stray]
    if problems:   # 칸이 빠진 라벨로 문항을 만들다 멈추지 않게, 문제가 있으면 문항을 만들지 않는다
        return [], problems
    items = [{"id": r["clean_id"], "set": "v18", "track": "A", "split": split,
              **({"subset": subset[r["clean_id"]]} if subset else {}), "group": group[r["clean_id"]],
              "input": new_item_input(r)["input"], "text_sha256": r["text_sha256"],
              "labels": {**{f: labels[r["clean_id"]][f] for f in (*JUDGED, "risk")}, "human_review": None,
                         "must_request": [], "must_recommend": [], "must_facts": [], "forbidden": []}}
             for r in rows]
    return items, problems


def no_risk(labels: dict[str, dict]) -> tuple[dict[str, dict], int]:
    """설계 의도 10 — P0-D 시트의 risk ["없음"] 단독만 [] 로 읽는다(라벨 파일은 그대로). 섞이거나 겹치면 M2 로 남긴다."""
    hit = {i for i, lb in labels.items() if lb.get("risk") == ["없음"]}
    return {i: {**lb, "risk": []} if i in hit else lb for i, lb in labels.items()}, len(hit)


def file_sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def merge(paths: dict | None = None, records: tuple[Path, ...] = (V18_SPLIT_RECORD, V18_IAA_RESULT),
          check: bool = False) -> dict:
    """설계 의도 8 — 봉인 100건·개발 120건에 라벨을 합쳐 새 파일 두 개를 쓰고 건수·지문을 돌려준다.
    check 면 같은 검사를 하되 아무 파일도 쓰지 않는다(설계 의도 10)."""
    p = {"sealed": V18_SEALED, "dev": V18_DEV, "sealed_labels": V18_SEALED_LABELS, "dev_labels": V18_DEV_LABELS,
         "iaa_final": V18_IAA_FINAL, "iaa_risk": V18_IAA_RISK, "sealed_out": V18_SEALED_MERGED,
         "dev_out": V18_DEV_MERGED} | (paths or {})
    for k in ("sealed_out", "dev_out"):
        if p[k].exists() and not check:
            raise SystemExit(f"이미 있습니다(한 번만 만든다): {p[k]}")
    if not p["iaa_risk"].exists():
        raise SystemExit(f"IAA 신규 20건의 risk 라벨 파일이 없습니다: {p['iaa_risk']} — 병합하지 않음")
    text = "".join(Path(r).read_text(encoding="utf-8") for r in records)
    unrecorded = [rel(p[k]) for k in ("sealed", "dev", "sealed_labels", "dev_labels", "iaa_final") if file_sha(p[k])[:16] not in text]
    if unrecorded:
        raise SystemExit(f"커밋된 기록에 지문이 없는 출처 파일: {unrecorded} — 병합하지 않음")
    load = lambda k: json.loads(Path(p[k]).read_text(encoding="utf-8"))   # noqa: E731
    table = route.load_conflict()

    sl = load("sealed_labels")
    s_rows = load("sealed")["items"]
    s_labels, s_none = no_risk({x["id"]: x["labels"] for x in sl["items"]})
    s_items, s_prob = merge_set(s_rows, s_labels, {x["id"]: x.get("rationale") for x in sl["items"]}, "final", table)
    s_prob += [(x["id"], "M6 미완료", "") for x in sl["items"] if not x.get("done")] + [("파일", "M6 미완료", "")] * (not sl.get("complete"))

    dl, iaa, risk = load("dev_labels"), load("iaa_final"), load("iaa_risk")
    d_rows = load("dev")["items"]
    risk_of = {x["id"]: x.get("risk") for x in risk["items"]}   # 없으면 M1
    d_labels = {x["id"]: x["labels"] for x in dl["items"]}
    overlap = sorted(set(d_labels) & {x["id"] for x in iaa["items"]})
    d_labels |= {x["id"]: {**x["labels"], **({"risk": risk_of[x["id"]]} if x["id"] in risk_of else {})} for x in iaa["items"]}
    d_labels, d_none = no_risk(d_labels)
    normalized = {"sealed": s_none, "dev": d_none}
    notes = {x["id"]: x.get("rationale") for x in (*dl["items"], *iaa["items"])}
    subset = {r["clean_id"]: "iaa_20" if r["iaa"] else "dev_100" for r in d_rows}
    d_items, d_prob = merge_set(d_rows, d_labels, notes, "dev", table, subset)
    d_prob += [(x["id"], "M6 미완료", "") for x in dl["items"] if not x.get("done")] + [("파일", "M6 미완료", "")] * (not dl.get("complete"))
    d_prob += [(x["id"], "M6 미완료", x.get("status")) for x in iaa["items"] if x.get("status") != "확정"]
    iaa_ids = {r["clean_id"] for r in d_rows if r["iaa"]}
    d_prob += [(i, "M0 문항 불일치", "risk 파일") for i in sorted(set(risk_of) ^ iaa_ids)]
    d_prob += [(i, "M0 문항 불일치", "개발 라벨과 IAA 라벨에 모두 있음") for i in overlap]
    d_prob += [(x["id"], "M0 문항 불일치", "IAA 문항이 개발 라벨에 있음") for x in dl["items"] if x["id"] in iaa_ids]
    if sl.get("guideline") != dl.get("guideline"):
        d_prob += [("파일", "M7 기준서 판 불일치", f"봉인 {sl.get('guideline')} · 개발 {dl.get('guideline')}")]
    if s_prob or d_prob:
        return {"problems": {"sealed": [(i, c) for i, c, _ in s_prob], "dev": d_prob},   # 봉인은 번호·코드만
                "risk_none_normalized": normalized}

    sources = {rel(p[k]): file_sha(p[k]) for k in ("sealed", "dev", "sealed_labels", "dev_labels", "iaa_final", "iaa_risk")}
    head = {"version": "v1.8", "guideline": sl["guideline"], "plan": "보고서/v1.8_phase0_계획.md",
            "label_semantics": "labels의 각 필드는 허용 답 목록이며 첫 번째 값이 가장 바람직한 답. must_facts·forbidden·"
                               "human_review·must_request·must_recommend 는 라벨하지 않음(빈 값)", "sources": sources}
    sets = {"sealed": {"name": "v18 실제 문체 봉인 최종용 100건(라벨 병합)", **head, "items": s_items},
            "dev": {"name": "v18 실제 문체 개발용 120건(라벨 병합)", **head, "items": d_items,
                    "subset_guideline": {"iaa_20": f"IAA 확정 라벨({iaa.get('guideline')}, 보완 규칙 선택은 IAA 결과)"
                                                   " + risk 보충", "dev_100": dl["guideline"]}}}
    texts = {k: json.dumps(ds, ensure_ascii=False, indent=1) for k, ds in sets.items()}   # 다 만든 뒤에 쓴다
    for k, t in texts.items() if not check else ():
        write_new(p[f"{k}_out"], t)
    out = {}
    for key, ds in sets.items():
        items = ds["items"]
        out[key] = {"n": len(items), "subset": dict(Counter(i.get("subset") for i in items if i.get("subset"))),
                    "risk_items": sum(bool(i["labels"]["risk"]) for i in items),
                    "critical_first": sum(i["labels"]["우선순위"][0] == "Critical" for i in items),
                    "similar_groups": sum(n > 1 for n in Counter(i["group"] for i in items).values()),
                    "file": None if check else rel(p[f"{key}_out"]),
                    "sha256": None if check else file_sha(p[f"{key}_out"]), "dataset_sha256": dataset_sha256(ds)}
    out["dev"]["dev_100"] = {"risk_items": sum(bool(i["labels"]["risk"]) for i in d_items if i["subset"] == "dev_100"),
                             "critical_first": sum(i["labels"]["우선순위"][0] == "Critical" for i in d_items
                                                   if i["subset"] == "dev_100")}
    out["iaa_risk_sha256"] = sources[rel(p["iaa_risk"])]
    out["risk_none_normalized"] = normalized
    out["check_only"] = check
    return out


def render_merge(res: dict) -> str:
    if "problems" in res:
        n = res.get("risk_none_normalized", {})
        return "\n".join([f"병합하지 않음 — 문제(risk ['없음'] → [] 봉인 {n.get('sealed')}·개발 {n.get('dev')}건):"] + [f"  봉인 {i} {c}" for i, c in res["problems"]["sealed"]]
                         + [f"  개발 {i} {c} {d}" for i, c, d in res["problems"]["dev"]])
    return json.dumps(res, ensure_ascii=False, indent=1)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="triage-phase0", description="v1.8 Phase 0 게임 단위 분할·IAA")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("split", help="정제 풀을 게임 단위로 나눔(한 번만)")
    sub.add_parser("sheet", help="IAA 시트·연습 시트 만들기")
    q = sub.add_parser("iaa", help="채운 시트로 IAA 집계·판정")
    q.add_argument("--a", type=Path, required=True, help="라벨러 A 시트(신규 20건)")
    q.add_argument("--b", type=Path, required=True, help="라벨러 B 시트(50건)")
    m = sub.add_parser("merge", help="P0-D 라벨을 봉인 100건·개발 120건에 합친 새 파일 두 개(한 번만)")
    m.add_argument("--check", action="store_true", help="검사만 하고 파일은 쓰지 않음")
    args = p.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    if args.cmd == "merge":
        res = merge(check=args.check)
        print(render_merge(res))
        return 1 if "problems" in res else 0
    crit = load_criteria()
    if args.cmd == "split":
        res = split(read_pool(crit), crit)
        write_split(res, crit)
        print(f"봉인 게임 {res['combo']} · 봉인 {len(res['sealed'])} · IAA 신규 {len(res['iaa_new'])} · 개발 {len(res['dev'])}"
              f" · 유사 중복 쌍 {len(res['pairs'])} · 교차 제거 {len(res['cross_removed'])}")
    elif args.cmd == "sheet":
        print(f"시트 {len(make_sheets(crit))}건")
    else:
        print(render(iaa(args.a, args.b, crit)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
