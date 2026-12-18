"""v1.8 Phase 0 — 기준 파일 검사, 게임 읽기, 유사도, 분할, 시트, IAA 집계(가짜 풀·가짜 라벨만, 실제 정제 풀은 읽지 않음)."""

import copy
import csv
import hashlib
import io
import json

import pytest

from triage_eval.config import V18_PHASE0_CRITERIA
from triage_eval.contracts import NO_MODULE
from triage_eval.evaluation import phase0
from triage_eval.evaluation.score import JUDGED

CRIT = phase0.load_criteria()
# 계획 §2 표: 게임 → (건수, 위험 후보, 욕설)
GAMES = {"CookieRunKingdom": (65, 21, 0), "BrawlStars": (65, 21, 0), "Roblox": (65, 12, 0), "StarRail": (65, 24, 3),
         "ClashRoyale": (65, 28, 1), "Genshin": (46, 12, 3), "WildRift": (29, 15, 2)}
REPOS = {"Anuken/Mindustry": 50, "veloren/veloren": 40, "OpenMW/openmw": 40, "xonotic/xonotic-data.pk3dir": 28,
         "yairm210/Unciv": 20, "OpenRA/OpenRA": 15}


def fake_pool(tmp_path, dup=None):
    """계획 §2 메타데이터와 같은 분포의 가짜 풀. 본문은 서로 겹치지 않는 해시 문자열."""
    rows, k = [], 0
    for g, (n, risk, prof) in GAMES.items():
        for i in range(n):
            k += 1
            rows.append({"clean_id": f"C{k:04d}", "track_hint": "A", "source_meta": f"appid={k}({g})",
                         "group_hint": f"{g}::{'payment_item' if i < risk else 'general'}",
                         "profanity_flag": "1" if i < prof else "0", "title": "t",
                         "body": hashlib.sha256(f"{g}{i}".encode()).hexdigest()})
    for repo, n in REPOS.items():
        for i in range(n):
            k += 1
            hint = "translations)::general" if repo.startswith("xonotic") and i == 0 else f"{repo}::crash_freeze"
            rows.append({"clean_id": f"C{k:04d}", "track_hint": "B", "source_meta": f"repo={repo}#labels=a::b",
                         "group_hint": hint, "profanity_flag": "0", "title": "t", "body": f"b{k}"})
    if dup:
        rows[dup[1]]["body"] = rows[dup[0]]["body"]
    for r in rows:
        r |= {"pool_id": r["clean_id"], "source": "x", "lang": "ko", "domain_tag": "x", "text_sha256": "x"}
    out = io.StringIO()
    w = csv.DictWriter(out, fieldnames=list(rows[0]))
    w.writeheader()
    w.writerows(rows)
    path = tmp_path / "pool.csv"
    path.write_text(out.getvalue(), encoding="utf-8")
    crit = copy.deepcopy(CRIT)
    crit["pool"]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    return path, crit


@pytest.mark.parametrize("old, new, msg", [
    ("[meta]", "[extra]\nx = 1\n\n[meta]", "모르는 섹션"),
    ("dev_n = 100", "dev_n = 100\ndev_m = 1", "모르는 키"),
    ("kappa_warn = 0.60", "", "kappa_warn 가 없습니다"),
    ('core_fields = ["처리", "모듈"]', 'core_fields = ["처리", "모듈", "분류"]', "6칸"),
    ("low = 0.75", "low = 0.95", "low < high"),
    ("existing_track_b = 14", "existing_track_b = 13", "existing_n"),
])
def test_load_criteria_rejects_bad_files(tmp_path, old, new, msg):
    text = V18_PHASE0_CRITERIA.read_text(encoding="utf-8")
    assert text.count(old) == 1
    bad = tmp_path / "c.toml"
    bad.write_text(text.replace(old, new), encoding="utf-8")
    with pytest.raises(ValueError, match=msg):
        phase0.load_criteria(bad)


def test_game_from_source_meta_not_group_hint():
    """계획 §6.1 — group_hint 가 잘린 문항도 저장소 이름으로 읽는다."""
    assert phase0.game_of({"clean_id": "x", "source_meta": "appid=1517783697(Genshin)"}) == "Genshin"
    row = {"clean_id": "x", "source_meta": "repo=xonotic/xonotic-data.pk3dir#labels=Issue Type::Feature Request"}
    assert phase0.game_of(row) == "xonotic/xonotic-data.pk3dir"
    with pytest.raises(ValueError):
        phase0.game_of({"clean_id": "x", "source_meta": "?"})


def test_grams_and_jaccard_edges():
    assert phase0.grams("ㅋ ㅋ!", 3) == set()                   # 정제 뒤 2자 → 3-gram 없음
    assert phase0.jaccard(set(), {"abc"}) == 0.0                 # 0 나눗셈 없이 0
    assert phase0.jaccard(phase0.grams("가나다라", 3), phase0.grams("가나다 라!", 3)) == 1.0


def test_read_pool_checks_hash_counts_and_games(tmp_path):
    path, crit = fake_pool(tmp_path)
    rows = phase0.read_pool(crit, path)
    assert len({r["game"] for r in rows if r["track_hint"] == "B"}) == 6   # translations 아님
    bad = copy.deepcopy(crit)
    bad["pool"]["sha256"] = "0" * 64
    with pytest.raises(SystemExit, match="해시"):
        phase0.read_pool(bad, path)
    bad = copy.deepcopy(crit)
    bad["pool"]["track_a"] = 401
    with pytest.raises(SystemExit, match="트랙 A"):
        phase0.read_pool(bad, path)


def test_eligible_matches_plan_ten_combos(tmp_path):
    path, crit = fake_pool(tmp_path)
    combos = phase0.eligible(phase0.read_pool(crit, path), crit)
    assert len(combos) == 10
    assert ("Genshin", "StarRail") not in combos and ("Genshin", "Roblox") not in combos   # 욕설 6 · 위험 21.6%
    assert not any("WildRift" in c for c in combos)


def test_split_is_repeatable_by_game_and_disjoint(tmp_path):
    path, crit = fake_pool(tmp_path)
    rows = phase0.read_pool(crit, path)
    res, again = phase0.split(rows, crit), phase0.split(rows, crit)
    assert [r["clean_id"] for r in res["sealed"]] == [r["clean_id"] for r in again["sealed"]]
    sealed_games = {r["game"] for r in res["sealed"]}
    assert sealed_games == set(res["combo"]) and len(res["sealed"]) == 100
    dev = res["iaa_new"] + res["dev"]
    assert len(res["iaa_new"]) == 20 and len(res["dev"]) == 100
    assert not sealed_games & {r["game"] for r in dev}
    assert len({r["clean_id"] for r in dev}) == 120
    assert res["pairs"] == [] and res["short_texts"] == 0


def test_split_stages_use_their_own_random(tmp_path):
    """설계 의도 3 — 개발 수를 바꿔도 봉인·IAA 추첨은 그대로."""
    path, crit = fake_pool(tmp_path)
    rows = phase0.read_pool(crit, path)
    other = copy.deepcopy(crit)
    other["split"]["dev_n"] = 50
    a, b = phase0.split(rows, crit), phase0.split(rows, other)
    assert a["sealed"] == b["sealed"] and a["iaa_new"] == b["iaa_new"]


def test_split_removes_cross_duplicates_and_stops_when_short(tmp_path):
    path, crit = fake_pool(tmp_path)
    combo = phase0.split(phase0.read_pool(crit, path), crit)["combo"]
    order = list(GAMES)
    s_idx = sum(GAMES[g][0] for g in order[:order.index(combo[0])])          # 봉인 게임 첫 문항
    d_game = next(g for g in order if g not in combo)
    d_idx = sum(GAMES[g][0] for g in order[:order.index(d_game)])            # 개발 쪽 게임 첫 문항
    path, crit = fake_pool(tmp_path, dup=(d_idx, s_idx))
    res = phase0.split(phase0.read_pool(crit, path), crit)
    assert len(res["pairs"]) == 1 and res["cross_removed"] == [f"C{s_idx + 1:04d}"]
    assert res["cross_removed"][0] not in {r["clean_id"] for r in res["sealed"]}
    crit["split"]["sealed_n"] = 200
    with pytest.raises(SystemExit, match="멈춤"):
        phase0.split(phase0.read_pool(crit, path), crit)


def test_split_refuses_unexpected_combo_count(tmp_path):
    path, crit = fake_pool(tmp_path)
    crit["split"]["expected_eligible"] = 9
    with pytest.raises(SystemExit, match="추첨하지 않음"):
        phase0.split(phase0.read_pool(crit, path), crit)


def test_write_split_writes_ids_only_record_and_never_overwrites(tmp_path):
    path, crit = fake_pool(tmp_path)
    res = phase0.split(phase0.read_pool(crit, path), crit)
    paths = [tmp_path / "s.local.json", tmp_path / "d.local.json", tmp_path / "rec.md"]
    phase0.write_split(res, crit, *paths)
    record = paths[2].read_text(encoding="utf-8")
    assert res["sealed"][0]["clean_id"] in record and res["sealed"][0]["body"] not in record
    assert len(json.loads(paths[1].read_text(encoding="utf-8"))["items"]) == 120
    with pytest.raises(SystemExit, match="이미 있습니다"):
        phase0.write_split(res, crit, *paths)


def labels(cls="결함", mod=("UI·텍스트",), act="개발 배정"):
    return {"분류": [cls], "우선순위": ["Minor"], "모듈": list(mod), "재현 정보": ["부족"], "발생 빈도": ["미기재"], "처리": [act]}


@pytest.fixture
def iaa_files(tmp_path):
    """기존 문항 3건(A 2·B 1) + 가짜 개발 세트(신규 2건) + 블라인드 라벨(F6 1건은 개발용 밖)."""
    crit = copy.deepcopy(CRIT)
    crit["iaa"] |= {"existing_n": 3, "existing_track_a": 2, "existing_track_b": 1, "new_n": 2, "practice_n": 1,
                    "bootstrap": 50}
    ctx = {"update_note": "공지", "known_issues": ["기존 이슈 1"]}
    a_in = lambda i: {"board": "버그", "posted_at": "2027-01-01", "title": f"제목{i}", "body": f"본문{i}", "context": ctx}   # noqa: E731
    v16 = [{"id": "D1", "track": "A", "input": a_in(1), "labels": labels()},
           {"id": "D2", "track": "A", "input": a_in(2), "labels": labels()},
           {"id": "D3", "track": "B", "input": {"reporter": "QA", "title": "제목3", "body": "본문3", "context": ctx},
            "labels": labels()},
           {"id": "D4", "track": "A", "input": a_in(4), "labels": labels(), "rationale": "연습"}]
    blind = {"days": [{"labels": [{"id": "D1", **labels(mod=())}, {"id": "D2", **labels(mod=("UI·텍스트", "네트워크"))},
                                  {"id": "D3", **labels(act="등록(재현 대기)")}, {"id": "F6-001", **labels()}]}]}
    dev = {"items": [{"clean_id": "C1", "game": "Roblox", "title": "리뷰1", "body": "튕김", "iaa": True,
                      "domain_tag": "bug_report"},
                     {"clean_id": "C2", "game": "Roblox", "title": "리뷰2", "body": "좋아요", "iaa": True},
                     {"clean_id": "C3", "game": "Roblox", "title": "리뷰3", "body": "x", "iaa": False}]}
    paths = {k: tmp_path / f"{k}.json" for k in ("v16", "blind", "dev")}
    for k, v in (("v16", {"items": v16}), ("blind", blind), ("dev", dev)):
        paths[k].write_text(json.dumps(v, ensure_ascii=False), encoding="utf-8")
    out = {k: tmp_path / f"{k}.local.{'json' if 'key' in k else 'csv'}" for k in ("b", "a", "key", "practice", "practice_key")}
    return crit, paths, out


def test_sheets_carry_track_and_background_but_no_hints(iaa_files):
    crit, paths, out = iaa_files
    key = phase0.make_sheets(crit, paths["dev"], paths["blind"], paths["v16"], out)
    assert sorted(v["id"] for v in key.values()) == ["C1", "C2", "D1", "D2", "D3"]
    b = out["b"].read_text(encoding="utf-8-sig")
    assert "[입력 종류]" in b and "기존 이슈 1" in b and "앱스토어 리뷰 — Roblox" in b
    assert "bug_report" not in b and "C1" not in b and "D1" not in b and "F6-001" not in b
    rows = list(csv.DictReader(io.StringIO(out["a"].read_text(encoding="utf-8-sig"))))
    assert len(rows) == 2 and list(rows[0]) == ["번호", "입력", *JUDGED, "메모"]
    assert json.loads(out["practice_key"].read_text(encoding="utf-8"))["1"]["id"] == "D4"   # 블라인드가 아닌 문항
    with pytest.raises(SystemExit, match="이미 있습니다"):
        phase0.make_sheets(crit, paths["dev"], paths["blind"], paths["v16"], out)


def test_sheets_refuse_when_existing_items_differ(iaa_files):
    crit, paths, out = iaa_files
    crit["iaa"]["existing_track_a"], crit["iaa"]["existing_track_b"] = 1, 2
    with pytest.raises(SystemExit, match="기준과 다름"):
        phase0.make_sheets(crit, paths["dev"], paths["blind"], paths["v16"], out)


@pytest.mark.parametrize("field, cell, want", [
    ("처리", "폐기 | CS 응대", ["폐기", "CS 응대"]), ("모듈", "해당 없음", [NO_MODULE]), ("모듈", "네트워크|결제·재화", ["네트워크", "결제·재화"]),
])
def test_parse_cell(field, cell, want):
    assert phase0.parse_cell(field, cell) == want


@pytest.mark.parametrize("field, cell", [("처리", ""), ("처리", "버림"), ("분류", "결함 | 결함"), ("모듈", "UI"), ("모듈", ""), ("모듈", " | ")])
def test_parse_cell_rejects(field, cell):
    with pytest.raises(ValueError):
        phase0.parse_cell(field, cell)


def test_kappa_known_values():
    assert phase0.kappa([("a", "a"), ("b", "b")]) == 1.0
    assert phase0.kappa([("a", "a"), ("a", "a")]) is None                     # 우연 일치 1 → 계산 불가
    # 일치 8/10, 두 사람 모두 a 5·b 5 → pe 0.5, κ 0.6
    pairs = [("a", "a")] * 4 + [("b", "b")] * 4 + [("a", "b"), ("b", "a")]
    assert phase0.kappa(pairs) == pytest.approx(0.6)


def fill(path, rows):
    out = io.StringIO()
    w = csv.DictWriter(out, fieldnames=["번호", "입력", *JUDGED, "메모"])
    w.writeheader()
    for n, lab in rows.items():
        w.writerow({"번호": n, "입력": "", **{f: " | ".join(v) for f, v in lab.items()}, "메모": ""})
    path.write_text(out.getvalue(), encoding="utf-8-sig")


def test_iaa_uses_original_blind_labels_min_rule_and_kappa_warning(iaa_files, tmp_path):
    crit, paths, out = iaa_files
    key = phase0.make_sheets(crit, paths["dev"], paths["blind"], paths["v16"], out)
    blind_act = {"D1": "개발 배정", "D2": "개발 배정", "D3": "등록(재현 대기)"}
    # 라벨러 B: 기존 3건은 원래 블라인드 처리와 같게, 신규 2건은 A와 1건만 같게
    b = {n: labels(act=blind_act.get(k["id"], "폐기")) for n, k in key.items()}
    a = {n: labels(act="폐기" if k["id"] == "C1" else "CS 응대") for n, k in key.items() if k["group"] == "신규"}
    fill(tmp_path / "a.csv", a)
    fill(tmp_path / "b.csv", b)
    res = phase0.iaa(tmp_path / "a.csv", tmp_path / "b.csv", crit, out["key"], paths["blind"], paths["v16"])
    s = res["stats"]
    assert s["기존"]["처리"]["일치"] == 3 and s["신규"]["처리"]["일치"] == 1 and s["합산"]["처리"]["일치"] == 4
    assert res["verdict"]["처리"]["판정 값"] == 0.5 and res["verdict"]["처리"]["구간"] == "75% 미만"   # min(4/5, 1/2)
    assert s["기존"]["모듈"]["집합 완전 일치"] == 1                     # D1 빈 목록 → 해당 없음, D2 는 모듈 2개
    assert res["verdict"]["모듈"]["κ 경고"] is True                     # 모두 같은 모듈 → κ 계산 불가
    assert "κ 편중 경고" in phase0.render(res)


def test_iaa_reports_missing_and_bad_cells(iaa_files, tmp_path):
    crit, paths, out = iaa_files
    key = phase0.make_sheets(crit, paths["dev"], paths["blind"], paths["v16"], out)
    fill(tmp_path / "a.csv", {})
    fill(tmp_path / "b.csv", {n: labels() for n in key})
    with pytest.raises(ValueError, match="빠진"):
        phase0.iaa(tmp_path / "a.csv", tmp_path / "b.csv", crit, out["key"], paths["blind"], paths["v16"])
    fill(tmp_path / "b.csv", {n: labels(act="버림") for n in key})
    with pytest.raises(ValueError, match="값 목록 밖"):
        phase0.read_sheet(tmp_path / "b.csv")


def test_kappa_warning_catches_new_group_only(iaa_files, tmp_path):
    """설계 의도 7 — 합산 κ 는 0.60 이상이어도 신규 20건 κ 가 낮으면 경고."""
    crit, paths, out = iaa_files
    key = phase0.make_sheets(crit, paths["dev"], paths["blind"], paths["v16"], out)
    blind_act = {"D1": "개발 배정", "D2": "개발 배정", "D3": "등록(재현 대기)"}
    new = sorted(n for n, k in key.items() if k["group"] == "신규")
    b = {n: labels(act=blind_act.get(k["id"], "폐기")) for n, k in key.items()}
    b[new[1]] = labels(act="CS 응대")
    a = {new[0]: labels(act="폐기"), new[1]: labels(act="폐기")}       # 신규: 라벨러 A는 폐기만 씀 → κ 0
    fill(tmp_path / "a.csv", a)
    fill(tmp_path / "b.csv", b)
    res = phase0.iaa(tmp_path / "a.csv", tmp_path / "b.csv", crit, out["key"], paths["blind"], paths["v16"])
    assert res["stats"]["합산"]["처리"]["κ"] >= 0.60 and res["stats"]["신규"]["처리"]["κ"] < 0.60
    assert res["verdict"]["처리"]["κ 경고"] is True
