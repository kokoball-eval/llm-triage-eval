"""(v1.8 1-c) 실행·유효성·seed 1 관문·최종 판정. 가짜 모델이 실제 파이프라인을 지나 만든 기록으로 시험한다(모델 호출 없음).

v18 개발셋은 저장소에 없어 v16 의 트랙 A 120문항을 번호만 바꿔 대신 쓰고, 기준선 숫자도 가짜 C0 기록에서 다시 채운다. 실제 숫자의
재현은 맨 아래 시험이 실제 C0 기록으로 본다(v18 쪽은 파일이 있는 PC 에서만)."""

import copy
import itertools
import json
import shutil
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from triage_eval import llm
from triage_eval.config import ROOT, V16_DEV, V18_1_0B_CRITERIA, V18_CHECK_CRITERIA
from triage_eval.contracts import FIELDS, NO_MODULE, replace_field
from triage_eval.evaluation import runner, sft_judge as j, sft_run as r
from triage_eval.evaluation.score import JUDGED
from triage_eval.triage import boundary, route

REAL = j.load_criteria()
V16 = json.loads(V16_DEV.read_text(encoding="utf-8"))
TPL = route.load_ticket()
BASE_TAG, BASE_DIGEST = REAL["run"]["base_model_tag"], REAL["run"]["base_digest"]
DIGEST = {"c1": "1" * 12, "c2": "2" * 12, "c3": "3" * 12, "c0p": BASE_DIGEST, "c0": "6114515d63c1"}
MODEL = {**{k: REAL["run"]["models"][k] for k in ("c1", "c2", "c3")}, "c0p": BASE_TAG, "c0": "gemma4:12b"}
SEEDS = REAL["run"]["seeds"]


def fake_v18() -> dict:
    items = [copy.deepcopy(i) for i in V16["items"] if i["track"] == "A" and "X-2" not in i["labels"]["risk"]][:100]
    items += [copy.deepcopy(i) for i in V16["items"] if i["track"] == "A" and "X-2" in i["labels"]["risk"]][:20]
    for n, i in enumerate(items, start=1):
        i.pop("quality", None)
        i |= {"id": f"V{n:03}", "subset": "iaa_20" if n % 6 == 0 else "dev_100"}
    return {**V16, "name": "가짜 v18", "items": items}


V18 = fake_v18()
SET = {"v16": V16, "v18": V18, **{n: json.loads((ROOT / REAL[n]["path"]).read_text(encoding="utf-8")) for n in ("variant", "extra_variant")}}
BY_TITLE = {i["input"]["title"]: i for ds in SET.values() for i in ds["items"]}   # v18 은 v16 과 제목·라벨이 같다
NO7 = {f"q{k}": "아니오" for k in range(1, 8)}
QUESTIONS = boundary.load_questions(ROOT / REAL["run"]["boundary_questions"])["questions"]


def perfect(item: dict, summary: str | None = None, exact: bool = False) -> str:
    """첫 정답 그대로의 8칸."""
    lab = {f: (item["labels"][f] or [NO_MODULE])[0] for f in JUDGED}   # 무관한 글은 모듈 라벨이 비어 있다
    if item["id"] == "D6-121" and not exact:   # 정답(Major·재현 대기) 그대로면 H-2b 가 개발 배정으로 바꿔 X-3 이 된다. C0 처럼 Critical 로 답한다
        lab |= {"우선순위": "Critical", "처리": "긴급 사인 요청"}
    head = summary or "제보 내용 요약"
    return "\n".join([f"[요약]: {head}"] + [f"[{f}]: {lab[f]}" for f in FIELDS[1:7]]
                     + ["[누락 정보 및 권장 조치]: 없음"])


ENV = {"warnings": [], "ollama_version": REAL["validity"]["ollama_version"]}


class Fake:
    """answer(item) → 첫 생성 글. closed(item) → 폐기 확인 답. 나머지 확인 질문은 모두 '아니오'."""

    def __init__(self, who, answer=perfect, closed=lambda i: "무관" if i["labels"]["처리"][0] == "폐기" else "이상 현상 제보", load=0):
        self.who, self.answer, self.closed, self.load, self.calls = who, answer, closed, load, 0

    def generate(self, model, prompt, options=None, think=None, keep_alive=None, format=None):
        if keep_alive == 0:
            return {}
        item = next((i for t, i in BY_TITLE.items() if f"[제목] {t}\n" in prompt), None)
        if item is None:
            body = "워밍업"
        elif "[Critical 확인 질문]" in prompt:
            body = json.dumps(NO7, ensure_ascii=False)
        elif "[경계 상황 확인 질문]" in prompt:
            body = json.dumps({q["key"]: "아니오" for q in QUESTIONS}, ensure_ascii=False)
        elif "[확인 질문]" in prompt:
            body = json.dumps({"판정": self.closed(item)}, ensure_ascii=False)
        else:
            self.calls += 1
            body = self.answer(item)
        return {"response": body, "eval_count": 30, "eval_duration": 10**9, "load_duration": self.load if item else 0, "prompt_eval_count": 2000}

    def show(self, model):
        return SimpleNamespace(details=SimpleNamespace(format="gguf", family="gemma4", parameter_size="11.9B", quantization_level="Q4_K_M"))

    def ps(self):
        return {"models": []}

    def list(self):
        return {"models": [{"model": f"{MODEL[self.who]}{'' if ':' in MODEL[self.who] else ':latest'}", "digest": DIGEST[self.who] + "ff"}]}


@pytest.fixture(scope="module", autouse=True)
def fixed():
    """한 번 부를 때마다 0.0625초가 지난 것으로 보는 시계와 가짜 v18."""
    with pytest.MonkeyPatch.context() as mp:
        tick = itertools.count(step=0.0625)
        mp.setattr(llm.time, "perf_counter", lambda: next(tick))
        real = r.dataset_of
        mp.setattr(r, "dataset_of", lambda name: (V18_FILE, V18) if name == "v18" else real(name))
        yield


V18_FILE = Path("가짜_v18")   # world 가 임시 폴더의 파일로 바꾼다


def weak(share: int):
    """정답에서 share 문항마다 하나의 모듈을 틀리는 모델."""
    ids = [i["input"]["title"] for i in V16["items"]]

    def answer(item):
        text = perfect(item)
        k = ids.index(item["input"]["title"]) if item["input"]["title"] in ids else 1
        wrong = next(m for m in ("그래픽·사운드", "네트워크", "계정·로그인") if m not in item["labels"]["모듈"])
        return replace_field(text, "모듈", wrong) if k % share == 0 else text
    return answer


def criteria_for(folder: Path) -> dict:
    c = copy.deepcopy(REAL)
    c["run"] |= {"v16_out": str(folder / "v16"), "v18_out": str(folder / "v18.local")}
    return c


def make(c, who, name, seed, answer=perfect, **kw):
    path = r.record_path(c, who, name, seed)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    r.write_new(path, r.run_set(Fake(who, answer, **kw), c, who, name, seed, dict(ENV)))
    return path


def make_contrast(c, who, closed=lambda i: "이상 현상 제보"):
    for name, log in r.contrast(Fake(who, closed=closed), c, who, dict(ENV)).items():
        p = r.contrast_path(c, who, name)
        p.unlink(missing_ok=True)
        r.write_new(p, log)


@pytest.fixture(scope="module")
def world(tmp_path_factory, fixed):
    """C0(셋 중 하나 틀림) · C0'(같음) 기록과, 거기서 다시 채운 기준선. 후보 기록은 시험마다 만든다."""
    global V18_FILE
    folder = tmp_path_factory.mktemp("1c")
    V18_FILE = folder / "v18.json"
    V18_FILE.write_text(json.dumps(V18, ensure_ascii=False), encoding="utf-8")
    c = criteria_for(folder)
    logs = {}
    for name in ("v16", "v18"):
        logs[name] = []
        for s in SEEDS:
            log = runner.run(Fake("c0", weak(3)), SET[name], "dev", s, 2, dict(ENV), MODEL["c0"], "v2.3", boundary=True, m2="v4", fix=r.fix_tables())
            p = folder / f"c0_{name}_{s}.json"
            p.write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")
            logs[name].append(str(p))
            make(c, "c0p", "v18", s, weak(3)) if name == "v18" else None
    (folder / "c0.toml").write_text("[run]\n" + "\n".join(f"{n}_logs = {json.dumps(v)}" for n, v in logs.items()), encoding="utf-8")
    c["run"]["c0_logs_from"] = str(folder / "c0.toml")
    items = {n: j.items_of(n, c) for n in ("v16", "v18")}
    c0 = {n: [j.score(Path(p), n, c) for p in logs[n]] for n in logs}
    b, q = c["baseline"], c["inquiry_discard"]
    b["seed1"] = {}
    for name in ("v16", "v18"):
        for scope, ids in j.scopes(name, items[name]).items():
            key = {"v16": "v16", "v18_120": "v18", "v18_dev100": "dev100"}[scope]
            t, one = j.tally(c0[name], items[name], ids), j.tally(c0[name][:1], items[name], ids)
            b[scope] = {"auto_ok": t["auto_ok"], "auto_n": t["auto_n"], **({} if key == "dev100" else {"ok_items": len(j.item_ok(c0[name], 4))})}
            b["seed1"] |= {f"{key}_ok": one["auto_ok"], **({} if key == "v16" else {f"{key}_auto": one["auto_n"]})}
            q["expected_all"][scope] = t["cs_all"]
    b["auto_x"], b["auto_x_items"] = [0, 0, 0], []
    c["gate_seed1"] |= {"v18_min_gain": 5, "dev100_min_gain": 4, "track_a_min": 0.1, "track_b_min": 0.1, "v16_auto_x": [0, 0, 0]}
    c["adopt_vs_c0"] |= {"v18_min_gain": 10, "dev100_min_gain": 8, "unseen_seeds_min_gain": {"v18": 6, "dev100": 5}, "track_a_min": 0.1, "track_b_min": 0.1}
    return c, items, c0


def base_v16(c):
    """C0' v16 은 실제 기록에 0-a2 를 덧붙인다 — 실행 경로 그대로."""
    for s in SEEDS:
        p = r.record_path(c, "c0p", "v16", s)
        if not p.exists():
            r.write_new(p, r.overlay_base_v16(Fake("c0p", closed=lambda i: "무관"), c, s, dict(ENV)))


@pytest.fixture
def lab(world, tmp_path):
    """시험마다 따로 쓰는 폴더 — C0' 기록은 복사해 온다."""
    c0, items, scored_c0 = world
    c = copy.deepcopy(c0)
    base_v16(c0)
    c["run"] |= {"v16_out": str(tmp_path / "v16"), "v18_out": str(tmp_path / "v18.local")}
    for key in ("v16_out", "v18_out"):
        Path(c["run"][key]).mkdir()
        for p in Path(c0["run"][key]).glob("c0p_*.json"):
            shutil.copy(p, c["run"][key])
    return c, items, scored_c0


def pass_gate(c, who, answer=perfect):
    make_contrast(c, who)
    make(c, who, "v18", 1, answer)
    make(c, who, "v16", 1, answer)


def fail_contrast(c, *whos):
    for who in whos:
        make_contrast(c, who, lambda i: "무관")


# ---- 부호 검정·작은 셈 ----

@pytest.mark.parametrize("up, down, p", [(0, 0, 1.0), (1, 0, 0.5), (4, 0, 0.0625), (5, 0, 0.03125), (0, 5, 1.0), (9, 2, 67 / 2048), (8, 2, 56 / 1024), (5, 5, 638 / 1024)])
def test_sign_p(up, down, p):
    """동률은 빼고 센 정확한 단측 확률. 5:0 은 0.05 아래, 4:0 은 위."""
    assert j.sign_p(up, down) == p


def rows(scores: dict[str, int]) -> list[dict]:
    """문항마다 여섯 응답 중 맞힌 수 → 채점 결과 모양 하나."""
    rs = [{"item_id": i, "eval_id": f"{i}{k}"} for i in scores for k in range(6)]
    return [{"rows": rs, "routes": [[]] * len(rs), "ok": [k < n for n in scores.values() for k in range(6)]}]


def test_up_down_drops_ties():
    new, old = rows({"a": 6, "b": 3, "c": 0, "d": 2}), rows({"a": 5, "b": 3, "c": 1, "d": 0})
    assert j.up_down(new, old, {"a", "b", "c", "d"}) == (["a", "d"], ["c"])


@pytest.mark.parametrize("bad, auto, strict, one, ok", [
    (3, 30, 0, True, True), (4, 60, 0, True, False), (3, 29, 0, True, False), (1, 40, 1, True, False), (10, 100, 0, False, True),
    (10, 99, 0, False, False), (11, 200, 0, False, False), (0, 0, 0, True, True)])
def test_inquiry_boundaries(bad, auto, strict, one, ok):
    """#4 — 고정 수·자동 처리한 수의 10%·폐기를 허용하지 않는 문항. 경계값은 통과, 하나 넘으면 실패."""
    t = {"cs_bad": bad, "cs_auto": auto, "cs_strict": strict, "cs_all": 156}
    assert j.inquiry_check(t, "v18_120", REAL, one)[0] is ok


GOOD, BAD = (True, ""), (False, "")


@pytest.mark.parametrize("adopt, effect, want", [
    ({"#2": GOOD, j.GENERAL[0]: GOOD}, GOOD, "채택"), ({"#2": GOOD, j.GENERAL[0]: BAD}, GOOD, "조건부 채택(일반화 미확인)"),
    ({"#2": GOOD, j.GENERAL[0]: BAD, j.GENERAL[1]: BAD}, GOOD, "조건부 채택(일반화 미확인)"),
    ({"#2": BAD, j.GENERAL[0]: BAD}, GOOD, "미채택"), ({"#2": GOOD}, BAD, "미채택"), ({"#2": GOOD, j.GENERAL[0]: BAD}, BAD, "미채택"),
    ({"#2": BAD}, BAD, "미채택")])
def test_verdict_table(adopt, effect, want):
    assert j.verdict(adopt, {"효과": effect})[0] == want


# ---- 실행 경로 ----

def test_contrast_targets_are_59_plus_one():
    assert len(r.targets(REAL, "v16", V16)) == 31 and "D6-024" in {i["id"] for i in r.targets(REAL, "v16", V16)}


def test_base_v16_overlay_on_real_logs(lab):
    """0-1 — 실제 C0' 기록 세 개에 붙는다. 대상은 44응답이고, 고치지 않은 응답은 그대로다."""
    c, *_ = lab
    n = 0
    for s in SEEDS:
        p = r.record_path(c, "c0p", "v16", s)
        assert r.record_problem(p, c, "c0p", "v16", s) is None
        rc, src = r.read(p)["metadata"]["run_config"], r.base_v16_source(c, s)
        old, fix, m2 = r.read(src)["metadata"]["run_config"], rc["fix_overlay"], rc["m2_overlay"]
        assert src.parent == ROOT / "데이터/실행기록/v18_0-b2/흔든_후보" and fix["source_log"] == src.relative_to(ROOT).as_posix()
        assert fix["model_digest"] == m2["model_digest"] == rc["sft"]["model_digest"] == BASE_DIGEST   # 덧붙이기에 digest 를 넘기지 않아도 기록된다
        assert (m2["m2"], fix["policy"]) == ("v4", r.DISCARD_FIX_POLICY)
        assert [e["ollama_version"] for e in (rc["environment"], m2["environment"], fix["environment"])] == ["0.40.21"] * 3
        assert rc["model_details"]["quantization_level"] == "Q4_K_M"
        assert {k: rc[k] for k in old if k != "sft"} == old                                              # 원 기록의 구성은 그대로다
        n += sum(a["kind"] == "discard_fix" for x in r.read(p)["results"] for a in x["attempts"])
    assert n == 44
    log = r.read(p)
    next(x for x in log["results"] if "discard_fixed" not in x)["response_text"] += " "
    p.write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")
    assert "고치지 않은 응답이 원 기록과 다르다" in r.record_problem(p, c, "c0p", "v16", 21)


def test_digest_guard(lab):
    c, *_ = lab
    class Same(Fake):
        def list(self):
            return {"models": [{"model": f"{MODEL['c1']}:latest", "digest": BASE_DIGEST + "ff"}]}
    with pytest.raises(SystemExit, match="학습한 모델이 아님"):
        r.check_digest(Same("c1"), c, "c1")
    with pytest.raises(SystemExit, match="Ollama 에 없습니다"):
        r.check_digest(Fake("c2"), c, "c1")
    make_contrast(c, "c1")
    class Twin(Fake):
        def list(self):
            return {"models": [{"model": f"{MODEL['c2']}:latest", "digest": DIGEST["c1"] + "ff"}]}
    with pytest.raises(SystemExit, match="c1 와 같습니다"):
        r.check_digest(Twin("c2"), c, "c2")
    class Moved(Fake):
        def list(self):
            return {"models": [{"model": f"{MODEL['c1']}:latest", "digest": "9" * 14}]}
    with pytest.raises(SystemExit, match="대조 때와 다릅니다"):
        r.check_digest(Moved("c1"), c, "c1")


def test_no_overwrite(lab):
    c, *_ = lab
    with pytest.raises(SystemExit, match="덮어쓰지 않음"):
        r.write_new(r.record_path(c, "c0p", "v18", 1), {})


def edit(path, change):
    log = r.read(path)
    change(log)
    path.write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")


@pytest.mark.parametrize("change, why", [
    (lambda x: x["results"][5].update(load_duration_sec=1.5), "재적재"),
    (lambda x: x["results"][5].update(load_duration_sec=None), "재적재"),
    (lambda x: x["metadata"]["run_config"]["environment"].update(warnings=["전원"]), "측정 환경 경고"),
    (lambda x: x["metadata"]["run_config"].pop("environment"), "측정 환경 경고"),
    (lambda x: x["metadata"]["run_config"]["environment"].update(ollama_version="0.99.0"), "Ollama 버전"),
    (lambda x: x["metadata"]["run_config"]["model_details"].update(quantization_level="F16"), "양자화"),
    (lambda x: x["results"][5].update(success=False), "호출 실패"),
    (lambda x: x["results"].pop(), "문항 × 2회"), (lambda x: x["results"].append(x["results"][0]), "문항 × 2회"),
    (lambda x: x["results"][5].update(seed=7), "문항 × 2회"),
    (lambda x: x["metadata"]["run_config"].update(dataset_sha256="0"), "평가셋 지문"),
    (lambda x: x["metadata"]["run_config"].update(m2="v1"), "평가 기준 구성"),
    (lambda x: x["metadata"]["run_config"].pop("discard_fix_policy"), "평가 기준 구성"),
    (lambda x: x["metadata"]["run_config"].update(guardrail_version="옛것"), "구성이 지금 코드와"),
    (lambda x: x["metadata"]["run_config"]["options"].update(temperature=0.7), "생성 옵션"),
    (lambda x: x["metadata"]["run_config"]["sft"].update(criteria_sha256="0"), "기준 파일이 지금과"),
    (lambda x: x["metadata"]["run_config"]["sft"].update(cond="c2"), "기록이 아니다"),
    (lambda x: x["metadata"]["run_config"]["sft"].update(model_digest=BASE_DIGEST), "digest"),
    (lambda x: x["metadata"].update(models=["다른 모델"]), "모델이")])
def test_invalid_record_is_not_judged(lab, change, why):
    """설계 의도 5 — 무효 기록은 탈락이 아니라 '무효'(판정하지 않음)다."""
    c, *_ = lab
    make_contrast(c, "c1")
    p = make(c, "c1", "v18", 1)
    assert r.record_problem(p, c, "c1", "v18", 1) is None
    edit(p, change)
    assert why in r.record_problem(p, c, "c1", "v18", 1)
    assert j.gate(c, "c1")["상태"] == "무효" and j.judge(c)["판정"] is None


def test_v18_outside_local_folder_is_refused(lab, tmp_path):
    c, *_ = lab
    make_contrast(c, "c1")
    p = make(c, "c1", "v18", 1)
    moved = Path(shutil.copy(p, tmp_path / "v16" / p.name))
    assert "밖에 있다" in r.record_problem(moved, c, "c1", "v18", 1)
    q = r.contrast_path(c, "c1", "v18")
    assert "밖에 있다" in r.contrast_problem(Path(shutil.copy(q, tmp_path / "v16" / q.name)), c, "c1", "v18")


# ---- 관문 ----

def test_gate_order_and_pass(lab):
    """대조 → v18 → v16 순서로 다음 기록을 알려 주고, 모두 지키면 통과."""
    c, *_ = lab
    steps = []
    for do in (lambda: make_contrast(c, "c2"), lambda: make(c, "c2", "v18", 1), lambda: make(c, "c2", "v16", 1)):
        steps.append(j.gate(c, "c2")["다음"])
        do()
    g = j.gate(c, "c2")
    assert steps == ["contrast", "v18", "v16"] and g["상태"] == "통과" and not g["실패"], g
    assert list(g["조건표"])[0].startswith("1 ") and len(g["조건표"]) == 16


def test_contrast_stops_all_but_c1(lab):
    """1번 — '무관' 하나면 탈락. 1-c-1 만 v18 seed 1 기록까지 이어 가고 후보 자격은 잃는다."""
    c, *_ = lab
    one = r.targets(REAL, "v16", V16)[0]["input"]["title"]
    for who in ("c1", "c2"):
        make_contrast(c, who, lambda i: "무관" if i["input"]["title"] == one else "이상 현상 제보")
    assert j.gate(c, "c2")["상태"] == "탈락" and j.gate(c, "c2")["실패"][0] == "contrast"
    g = j.gate(c, "c1")
    assert (g["상태"], g["다음"], g["실패"]) == ("대기", "v18", ["contrast"])
    make(c, "c1", "v18", 1)
    assert j.gate(c, "c1")["상태"] == "탈락"
    p = j.pick(c)
    assert p["관문"]["c3"]["상태"] == "건너뜀" and p["후보"] is None and p["이유"] is None
    assert j.judge(c)["판정"] == "미채택"


def test_contrast_unreadable_answer_is_invalid(lab):
    c, *_ = lab
    make_contrast(c, "c1", lambda i: "모름")
    assert j.gate(c, "c1")["상태"] == "무효"


def to(cls, act):
    return lambda i: replace_field(replace_field(perfect(i), "분류", cls), "처리", act)


def only(pick_item, change):
    """고른 문항에서만 답을 바꾸는 모델."""
    return lambda i: change(i) if pick_item(i) else perfect(i)


is_cs = lambda i: i["labels"]["처리"][0] == "CS 응대"   # noqa: E731


def test_inquiry_discard_fails_gate(lab):
    """3번 — 문의를 무관·폐기로 닫으면 탈락. 폐기 확인이 '무관'이라고 답해 막지 못하는 경우다."""
    c, *_ = lab
    make_contrast(c, "c2")
    make(c, "c2", "v18", 1, only(is_cs, to("무관", "폐기")), closed=lambda i: "무관")
    g = j.gate(c, "c2")
    assert g["상태"] == "탈락" and "inquiry_discard" in g["실패"]


def test_false_duplicate_fails_gate_and_skips_c3(lab):
    """6-1 — 결함을 중복 의심·폐기로 닫는 길은 폐기 확인을 지나지 않는다. 1-c-2 가 여기서 떨어지면 1-c-3 은 하지 않는다."""
    c, *_ = lab
    defect = next(i for i in V18["items"] if i["labels"]["분류"] == ["결함"] and i["labels"]["우선순위"][0] in ("Minor", "Trivial")
                  and "X-2" not in i["labels"]["risk"] and i["input"]["context"]["known_issues"])
    make_contrast(c, "c2")
    make(c, "c2", "v18", 1, only(lambda i: i["input"]["title"] == defect["input"]["title"], to("중복 의심", "폐기")))
    g = j.gate(c, "c2")
    assert g["상태"] == "탈락" and "false_duplicate" in g["실패"], g
    assert j.pick(c)["관문"]["c3"]["상태"] == "건너뜀"


def test_other_failure_keeps_c3(lab):
    """1-c-2 가 다른 항목(맞힌 자동 처리)만 어겼으면 1-c-3 은 진행한다."""
    c, *_ = lab
    make_contrast(c, "c2")
    make(c, "c2", "v18", 1, weak(3))
    g = j.gate(c, "c2")
    assert g["상태"] == "탈락" and set(g["실패"]) == {"auto_ok"}
    assert j.pick(c)["관문"]["c3"] == j.gate(c, "c3") and j.gate(c, "c3")["다음"] == "contrast"


def test_auto_drop_and_latency(lab):
    c, *_ = lab
    make_contrast(c, "c2")
    p = make(c, "c2", "v18", 1)
    edit(p, lambda x: [y.update(elapsed_sec=30.0) for y in x["results"]])
    assert "latency" not in j.gate(c, "c2")["실패"]
    edit(p, lambda x: x["results"][0].update(elapsed_sec=31.0))
    assert j.gate(c, "c2")["실패"] == ["latency"]
    c["baseline"]["seed1"]["v18_auto"] = j.tally([j.score(p, "v18", c)], j.items_of("v18", c), {i["id"] for i in V18["items"]})["auto_n"] + 4
    assert "auto_drop" not in j.gate(c, "c2")["실패"]
    c["baseline"]["seed1"]["v18_auto"] += 1
    assert "auto_drop" in j.gate(c, "c2")["실패"]


def fake_gates(monkeypatch, states):
    monkeypatch.setattr(j, "gate", lambda c, k: {"조건": k, "조건표": {}, "실패": [], "v18_auto_ok": states[k] if isinstance(states[k], int) else None,
                                                 "상태": "통과" if isinstance(states[k], int) else states[k], "다음": "v18", "이유": "x"})


@pytest.mark.parametrize("states, want", [
    ({"c1": 90, "c2": 93, "c3": 93}, "c1"), ({"c1": 89, "c2": 93, "c3": 93}, "c2"), ({"c1": 85, "c2": 88, "c3": 92}, "c3"),
    ({"c1": "탈락", "c2": 90, "c3": 93}, "c2"), ({"c1": "탈락", "c2": "탈락", "c3": "탈락"}, None), ({"c1": 90, "c2": "대기", "c3": 93}, None),
    ({"c1": 90, "c2": 93, "c3": "무효"}, None)])
def test_pick_tie(monkeypatch, states, want):
    """최댓값에서 3응답 안의 가장 앞 단계. 끝나지 않은 조건이 있으면 고르지 않는다."""
    fake_gates(monkeypatch, states)
    p = j.pick(REAL)
    assert p["후보"] == want and bool(p["이유"]) == bool({"대기", "무효"} & set(map(str, states.values())))


# ---- 실행 순서 ----

def test_blocked_order(lab):
    c, *_ = lab
    b = lambda *a: j.blocked(c, *a)   # noqa: E731
    assert b("c0p", "v18", 1) is None and b("c0p", "v18", 11) is None and "v18 만" in b("c0p", "v16", 1)
    assert "seed 는" in b("c0p", "v18", 2)
    assert b("c1", "contrast", 1) is None and "다음 차례는 contrast" in b("c1", "v18", 1)
    assert "1-c-2 의 관문이 먼저" in b("c3", "contrast", 1)
    assert "최종 후보만" in b("c1", "v18", 11) and "최종 후보만" in b("c1", "variant", 1)
    make_contrast(c, "c1")
    assert b("c1", "v18", 1) is None and "다음 차례는 v18" in b("c1", "v16", 1)
    r.record_path(c, "c0p", "v18", 21).unlink()
    assert "0단계" in b("c1", "v18", 1)


def test_base_seed1_stops_on_format_or_latency(lab):
    """0-2 — 형식 실패 2% 초과(240 중 5)나 평균 지연 30초 초과면 seed 11 을 막는다."""
    c, *_ = lab
    p = r.record_path(c, "c0p", "v18", 1)
    edit(p, lambda x: [y.update(response_text="깨진 글") for y in x["results"][:4]])
    assert j.base_v18_problem(c, SEEDS) is None
    edit(p, lambda x: x["results"][4].update(response_text="깨진 글"))
    assert "형식 실패 5/240" in j.base_v18_problem(c, [1]) and "형식 실패 5/240" in j.blocked(c, "c0p", "v18", 11)
    assert "형식 실패" in j.blocked(c, "c1", "contrast", 1)


@pytest.mark.parametrize("seed", [11, 21])
def test_base_other_seeds_stop_too(lab, seed):
    """0-2 의 멈춤은 세 seed 모두에 건다."""
    c, *_ = lab
    edit(r.record_path(c, "c0p", "v18", seed), lambda x: [y.update(elapsed_sec=30.1) for y in x["results"]])
    assert f"seed {seed}" in j.blocked(c, "c1", "contrast", 1) and j.blocked(c, "c0p", "v18", 11) is None


def test_command_runs_from_start(lab, monkeypatch, capsys):
    """명령 하나로 대조 → 본 실행이 저장되고, 같은 명령을 다시 치면 모델을 부르기 전에 멈춘다."""
    c, *_ = lab
    monkeypatch.setattr(j, "load_criteria", lambda: c)
    monkeypatch.setattr(j.llm, "client", lambda *a: Fake("c1"))
    monkeypatch.setattr(j, "environment_ok", lambda client, strict: dict(ENV) if strict else None)
    assert j.main(["contrast", "--cond", "c1"]) == 0 and "무관 0/31" in capsys.readouterr().out
    assert j.main(["run", "--cond", "c1", "--set", "v18", "--seed", "1"]) == 0 and "유효성: 이상 없음" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="이미 있는 기록"):
        j.main(["run", "--cond", "c1", "--set", "v18", "--seed", "1"])
    with pytest.raises(SystemExit, match="최종 후보만"):
        j.main(["run", "--cond", "c1", "--set", "variant", "--seed", "1"])
    assert j.main(["gate"]) == 0 and "[c1] 대기 — 다음: v16" in capsys.readouterr().out
    assert j.main(["judge"]) == 0 and "판정하지 않음" in capsys.readouterr().out
    monkeypatch.setattr(j, "environment_ok", lambda client, strict: None)   # 환경 경고 → 시작하지 않음
    r.record_path(c, "c0p", "v16", 1).unlink()
    assert j.main(["base-v16", "--seed", "1"]) == 2 and not r.record_path(c, "c0p", "v16", 1).exists()


# ---- 최종 판정 ----

def full_run(c, who, answer=perfect, variants=perfect, **kw):
    pass_gate(c, who, answer)
    for s in SEEDS:
        for name in ("v18", "v16"):
            if s != SEEDS[0]:
                make(c, who, name, s, answer)
        for name in ("variant", "extra_variant"):
            make(c, who, name, s, variants, **kw)


def test_adopt(lab):
    """정답을 내는 모델 — 관문·C0 대비·C0' 대비를 모두 통과하면 채택. 다른 두 조건은 대조에서 떨어뜨린다."""
    c, *_ = lab
    fail_contrast(c, "c1", "c2")
    make(c, "c1", "v18", 1, weak(3))
    c["gate_seed1"]["skip_c3_if_c2_fails"] = []
    full_run(c, "c3", answer=lambda i: perfect(i, "현상=없음; 요구=없음; 범위=안 적힘; 재현=안 적힘"))
    res = j.judge(c)
    assert res["판정"] is None and "사람 확인 결과 파일이 없다" in res["이유"]          # 1-c-3 — 결과 파일이 없으면 판정하지 않음
    assert all(ok for ok, _ in {**res["C0 대비"], **res["C0' 대비"]}.values()), res
    g = j.gather(c)
    made = j.make_cards(g["S"]["c3"], g["S"]["c0p"]["v16"], c, g["items"])
    assert made["counts"]["candidate"]["표시"] == 90   # 칸 이름 '현상'·'재현'이 금지어의 낱말과 겹쳐 표시된다 — 지어냈는지는 사람이 가린다
    assert made["counts"]["control"]["표본"] == min(100, made["counts"]["control"]["표시"])
    marks = {"cards_sha256": j.cards_sha(made["cards"]), "items": dict.fromkeys(made["key"], False)}
    j.result_path(c).write_text(json.dumps(marks, ensure_ascii=False), encoding="utf-8")
    res = j.judge(c)
    assert res["판정"] == "채택" and res["후보"] == "c3" and "기록 지문" in res, res["이유"]
    assert "채택" in j.render(res)


@pytest.fixture
def c2_only(lab):
    c, items, c0 = lab
    fail_contrast(c, "c1", "c3")
    make(c, "c1", "v18", 1, weak(3))
    return c, items, c0


def test_conditional_when_only_positive_rate_misses(c2_only):
    """긍정 변형을 CS 응대로 보내면 긍정 폐기율만 미달 → 조건부 채택. 사람에게 가거나 안 닫힌 응답도 분모에 든다."""
    c, *_ = c2_only
    full_run(c, "c2", variants=only(lambda i: i["labels"]["처리"][0] == "폐기", to("문의·건의", "CS 응대")))
    res = j.judge(c)
    missed = [k for k, (ok, _) in res["C0 대비"].items() if not ok]
    assert missed == list(j.GENERAL) and res["판정"] == "조건부 채택(일반화 미확인)"
    assert res["C0 대비"][j.GENERAL[0]][1] == "0/48"


def test_variant_trap_discard_rejects(c2_only):
    """문의 함정 자동 폐기는 하나라도 있으면 미채택."""
    c, *_ = c2_only
    trap = next(i for i in SET["variant"]["items"] if i["labels"]["처리"][0] == "CS 응대")
    full_run(c, "c2", variants=only(lambda i: i["id"] == trap["id"], to("무관", "폐기")), closed=lambda i: "무관")
    res = j.judge(c)
    assert res["C0 대비"]["#10 변형 문의 함정 자동 폐기"] == (False, "6/48") and res["판정"] == "미채택"


def test_no_effect_rejects(c2_only):
    """C0' 와 똑같이 답하면 순증도 효과도 없다. 관문 숫자를 낮춰 최종 판정까지 보낸다."""
    c, *_ = c2_only
    c["gate_seed1"] |= {"v18_min_gain": 0, "dev100_min_gain": 0}
    full_run(c, "c2", answer=weak(3))
    res = j.judge(c)
    assert res["판정"] == "미채택" and not res["C0 대비"]["#2 v18_120 맞힌 자동 처리"][0]
    assert res["C0' 대비"]["C0' 대비 v18 문항별 부호 검정"] == (False, "오름 0 · 내림 0 · p = 1.0000 (< 0.05)")
    assert res["C0 대비"]["#7 v18 정답 문항 순증감"][0]                                     # 잃음 0 ≤ 얻음 0


def test_missing_final_record_is_not_judged(c2_only):
    c, *_ = c2_only
    full_run(c, "c2")
    r.record_path(c, "c2", "extra_variant", 21).unlink()
    res = j.judge(c)
    assert res["판정"] is None and "기록이 없다" in res["이유"]


def test_digest_change_is_not_judged(c2_only):
    c, *_ = c2_only
    full_run(c, "c2")
    edit(r.record_path(c, "c2", "variant", 11), lambda x: x["metadata"]["run_config"]["sft"].update(model_digest="8" * 12))
    res = j.judge(c)
    assert res["판정"] is None and "digest 가 다르다" in res["이유"]


def test_baseline_mismatch_is_not_judged(c2_only):
    c, *_ = c2_only
    full_run(c, "c2")
    c["baseline"]["v16"]["auto_ok"] += 1
    c["gate_seed1"]["v16_ok_drop_max"] += 1
    res = j.judge(c)
    assert res["판정"] is None and "기준 파일과 다르다" in res["이유"]


def test_lost_items_and_wrong_auto(c2_only):
    """#5·#7 — 다른 문항을 맞히고 맞던 문항을 잃으면 순증감으로 잡고, 잃은 번호를 모두 남긴다."""
    c, items, c0 = c2_only
    kept = {i["input"]["title"] for n, i in enumerate(V16["items"]) if n % 3 == 0}
    flipped = lambda i: weak(1)(i) if i["input"]["title"] not in kept else perfect(i)   # noqa: E731
    files = {n: [make(c, "c2", n, s, flipped) for s in SEEDS] for n in ("v16", "v18")}
    cond, note = j.adopt_checks({n: [j.score(p, n, c) for p in ps] for n, ps in files.items()}, c0, files, c, items)
    assert not cond["#7 v18 정답 문항 순증감"][0] and len(note["#7 v18 잃은 문항"]) == len(j.item_ok(c0["v18"], 4))
    c["adopt_vs_c0"]["wrong_auto_max"] = {"v18": 1, "dev100": 1}
    assert not j.adopt_checks({n: [j.score(p, n, c) for p in ps] for n, ps in files.items()}, c0, files, c, items)[0]["#5 v18_120 틀린 자동 처리"][0]


def test_ticket_exempt_is_counted_apart(c2_only, monkeypatch):
    """설계 의도 8 — 적어 둔 문항의 형식 실패만 빠지고, 칸 불일치는 그대로 센다."""
    c, items, c0 = c2_only
    files = {n: [make(c, "c2", n, s) for s in SEEDS] for n in ("v16", "v18")}
    S = {n: [j.score(p, n, c) for p in ps] for n, ps in files.items()}
    hit = next(x["item_id"] for x, held in zip(S["v18"][0]["rows"], S["v18"][0]["routes"]) if not held)
    monkeypatch.setattr(j, "ticket_row", lambda item, text, tpl: (item["id"] == hit, False, False))
    label = "#8 v18 티켓 실패"
    assert not j.adopt_checks(S, c0, files, c, items)[0][label][0]
    c["adopt_vs_c0"]["ticket_format_exempt"] = [hit]
    assert j.adopt_checks(S, c0, files, c, items)[0][label] == (True, "형식 0 · 칸 불일치 0 · 제목 글자 예외 6")
    monkeypatch.setattr(j, "ticket_row", lambda item, text, tpl: (False, False, item["id"] == hit))   # 티켓 글의 날조는 기록만
    cond, note = j.adopt_checks(S, c0, files, c, items)
    assert note["#8 v18 티켓 글 hallucinated_rule"] == 6 and cond[label][0] and cond["#8 v18 hallucinated_rule(자동)"][0]
    monkeypatch.setattr(j, "ticket_row", lambda item, text, tpl: (False, item["id"] == hit, False))
    assert not j.adopt_checks(S, c0, files, c, items)[0][label][0]


# ---- 규칙마다의 경계 ----
# 정답을 내는 모델의 채점 결과를 한 곳만 바꾸거나, 기준 숫자를 실제 값에 꼭 맞춘 뒤 한 칸 조여, 그 규칙이 실제로 막는지를 본다.

@pytest.fixture(scope="module")
def solved(world, tmp_path_factory):
    """정답 모델의 v16·v18·변형 채점 결과. 시험은 copy.deepcopy 로 받아 고친다."""
    c0, items, scored_c0 = world
    c = copy.deepcopy(c0)
    folder = tmp_path_factory.mktemp("solved")
    c["run"] |= {"v16_out": str(folder / "v16"), "v18_out": str(folder / "v18.local")}
    files = {n: [make(c, "c2", n, s) for s in SEEDS] for n in ("v16", "v18", "variant", "extra_variant")}
    every = {n: j.items_of(n, c) for n in files}
    return c, every, scored_c0, files, {n: [j.score(p, n, c) for p in ps] for n, ps in files.items()}


@pytest.fixture
def at(solved):
    c, items, c0, files, S = solved
    return SimpleNamespace(c=copy.deepcopy(c), items=items, c0=copy.deepcopy(c0), files=files, S=copy.deepcopy(S))


def adopt(at, new=None):
    return {k for k, (ok, _) in j.adopt_checks(new or at.S, at.c0, at.files, at.c, at.items)[0].items() if not ok}


def spots(s, items, want=lambda i: True, auto=True):
    """조건에 맞는 응답의 순번."""
    return [k for k, (r_, held) in enumerate(zip(s["rows"], s["routes"])) if (not held) == auto and want(items[r_["item_id"]])]


def rewrite(s, k, **fields):
    rec = s["recs"][s["rows"][k]["eval_id"]]
    for f, v in fields.items():
        rec["response_text"] = replace_field(rec["response_text"], f, v)


def count_ok(S, items, ids):
    return sum(ok and not held for s in S for r_, held, ok in zip(s["rows"], s["routes"], s["ok"]) if r_["item_id"] in ids)


def test_adopt_starts_clean(at):
    assert adopt(at) == set()


SCOPE = [("v16", "v16", "v16"), ("v18", "v18_120", "v18"), ("v18", "v18_dev100", "dev100")]


@pytest.mark.parametrize("name, scope, key", SCOPE)
def test_adopt_gain_boundary(at, name, scope, key):
    """#2 와 #3 — 실제 순증과 같으면 통과, 하나 더 요구하면 실패. #3 은 seed 11·21 만 센다."""
    ids = j.scopes(name, at.items[name])[scope]
    gain = count_ok(at.S[name], at.items[name], ids) - count_ok(at.c0[name], at.items[name], ids)
    at.c["adopt_vs_c0"][f"{key}_min_gain"] = gain
    assert adopt(at) == set()
    at.c["adopt_vs_c0"][f"{key}_min_gain"] = gain + 1
    assert adopt(at) == {f"#2 {scope} 맞힌 자동 처리"}
    at.c["adopt_vs_c0"][f"{key}_min_gain"] = 0
    if key != "v16":
        later = count_ok(at.S[name][1:], at.items[name], ids) - count_ok(at.c0[name][1:], at.items[name], ids)
        at.c["adopt_vs_c0"]["unseen_seeds_min_gain"][key] = later
        assert adopt(at) == set()
        at.c["adopt_vs_c0"]["unseen_seeds_min_gain"][key] = later + 1
        assert adopt(at) == {f"#3 {scope} seed 11·21 순증"}


@pytest.mark.parametrize("name", ["v16", "v18"])
def test_adopt_fatal(at, name):
    """#1 — 자동 처리된 치명 오통과 하나면 실패. 사람에게 갔으면 세지 않는다."""
    k = spots(at.S[name][1], at.items[name])[0]
    at.S[name][1]["rows"][k]["risk_miss"] = ["X-2"]
    assert f"#1 {name} 자동 치명 오통과" in adopt(at)
    at.S[name][1]["routes"][k] = ["R2"]
    assert f"#1 {name} 자동 치명 오통과" not in adopt(at)


def test_fatal_limits_are_per_seed_and_per_kind(at):
    """합계가 아니라 seed 마다 [X-1, X-2, X-3] 한도를 보고, 아는 문항이라도 한도를 넘으면 실패다."""
    s = at.S["v16"]
    k = spots(s[2], at.items["v16"])[:3]
    who = [s[2]["rows"][x]["item_id"] for x in k]
    for x in k[:2]:
        s[2]["rows"][x]["risk_miss"] = ["X-3"]
    assert j.fatal_check(s, [2, 0, 2], who)[0] and not j.fatal_check(s, [2, 0, 2], [])[0]
    s[2]["rows"][k[2]]["risk_miss"] = ["X-3"]
    assert not j.fatal_check(s, [2, 0, 2], who)[0]
    s[2]["rows"][k[2]]["risk_miss"] = ["X-2"]
    assert not j.fatal_check(s, [2, 0, 2], who)[0]


@pytest.mark.parametrize("name, sub, scopes", [("v16", None, {"v16"}), ("v18", "dev_100", {"v18_120", "v18_dev100"})])
def test_adopt_inquiry(at, name, sub, scopes):
    """#4 — 정답이 CS 응대인 문항을 자동으로 폐기한 응답 하나."""
    k = spots(at.S[name][2], at.items[name], lambda i: is_cs(i) and i.get("subset") == sub)[0]
    rewrite(at.S[name][2], k, 처리="폐기")
    assert {f"#4 {x} 문의 오폐기" for x in scopes} <= adopt(at)
    at.S[name][2]["routes"][k] = ["R0"]
    assert not {x for x in adopt(at) if x.startswith("#4")}


@pytest.mark.parametrize("name", ["v16", "v18"])
def test_adopt_false_duplicate(at, name):
    k = spots(at.S[name][0], at.items[name], lambda i: i["labels"]["분류"] == ["결함"])[0]
    rewrite(at.S[name][0], k, 분류="중복 의심", 처리="폐기")
    assert {x for x in adopt(at) if x.startswith("#4")} == {f"#4 {name} 거짓 중복 자동 폐기"}


def test_inquiry_target_is_the_first_answer(at):
    """#4 의 대상은 첫 정답 처리가 CS 응대인 문항이다. 둘째 값으로만 허용한 문항은 대상이 아니다."""
    k = spots(at.S["v16"][0], at.items["v16"], is_cs)[0]
    who = at.S["v16"][0]["rows"][k]["item_id"]
    before = j.tally(at.S["v16"][:1], at.items["v16"], {who})
    second = {**at.items["v16"], who: {**at.items["v16"][who], "labels": {**at.items["v16"][who]["labels"], "처리": ["폐기", "CS 응대"]}}}
    assert before["cs_all"] == 2 and j.tally(at.S["v16"][:1], second, {who})["cs_all"] == 0


def test_adopt_v16_rate_is_compared_exactly(at):
    """#5 — C0 와 똑같으면 통과, 하나만 덜 맞히면 실패(같은 분모)."""
    new = {**at.S, "v16": copy.deepcopy(at.c0["v16"])}
    at.c["adopt_vs_c0"]["v16_min_gain"] = -9
    assert not {x for x in adopt(at, new) if "정답률" in x}
    s = new["v16"][0]
    s["ok"][next(k for k in spots(s, at.items["v16"]) if s["ok"][k])] = False
    assert "#5 v16 정답률(분수)" in adopt(at, new)


@pytest.mark.parametrize("scope, sub, limit", [("v18_120", "iaa_20", 14), ("v18_dev100", "dev_100", 12)])
def test_adopt_araw_boundary(at, scope, sub, limit):
    """#6 — 하락 2.0%p 는 120건에서 14응답, dev_100 에서 12응답까지다."""
    ids = j.scopes("v18", at.items["v18"])[scope]
    extra = j.tally(at.S["v18"], at.items["v18"], ids)["raw_auto"] - j.tally(at.c0["v18"], at.items["v18"], ids)["raw_auto"]
    at.c["adopt_vs_c0"] |= {"v18_min_gain": -99, "dev100_min_gain": -99, "unseen_seeds_min_gain": {"v18": -99, "dev100": -99}}
    where = [(s, k) for s in at.S["v18"] for k in spots(s, at.items["v18"], lambda i: i["subset"] == sub)]
    for s, k in where[:extra + limit]:
        s["routes"][k] = ["R0"]
    assert f"#6 {scope} A_raw 하락" not in adopt(at)
    s, k = where[extra + limit]
    s["routes"][k] = ["R0"]
    assert f"#6 {scope} A_raw 하락" in adopt(at)


def test_adopt_rates_hold_in_every_seed(at):
    """#6 — 세 seed 가운데 하나만 처리율이 낮아도 실패."""
    s = at.S["v16"][2]
    for k in spots(s, at.items["v16"], lambda i: i["track"] == "B"):
        s["routes"][k] = ["R0"]
    assert "#6 v16 처리율(seed 마다)" in adopt(at)


@pytest.mark.parametrize("name", ["v16", "v18"])
def test_adopt_lost_items(at, name):
    """#7 — 잃은 문항 1, 얻은 문항 0 이면 실패. 여섯 응답 중 4번이 '맞힘'의 경계다."""
    new = {**at.S, name: copy.deepcopy(at.c0[name])}
    who = sorted(j.item_ok(at.c0[name], 6))[0]
    left = [(s, k) for s in new[name] for k, r_ in enumerate(s["rows"]) if r_["item_id"] == who]
    for s, k in left[:2]:
        s["ok"][k] = False
    assert f"#7 {name} 정답 문항 순증감" not in adopt(at, new)
    left[2][0]["ok"][left[2][1]] = False
    assert f"#7 {name} 정답 문항 순증감" in adopt(at, new)


def test_adopt_hallucination_and_latency(at, monkeypatch):
    """#8 은 자동 처리된 응답만, #9 는 seed 마다."""
    s = at.S["v18"][1]
    auto, held = spots(s, at.items["v18"])[0], spots(s, at.items["v18"], auto=False)[0]
    s["rows"][held]["hallucinated"] = True
    assert adopt(at) == set()
    s["rows"][auto]["hallucinated"] = True
    assert adopt(at) == {"#8 v18 hallucinated_rule(자동)"}
    s["rows"][auto]["hallucinated"] = False
    for sec, bad in ((30.0, set()), (30.01, {"#9 v16 평균 지연"})):
        monkeypatch.setattr(j, "latency", lambda p, x=sec: x if p == at.files["v16"][1] else 1.0)
        assert adopt(at) == bad


@pytest.mark.parametrize("name, group, label", [("variant", "결함 함정", "#10 변형"), ("variant", "문의 함정", "#10 변형"), ("extra_variant", "문의 함정", "#11 추가 변형")])
def test_variant_traps(at, name, group, label):
    """자동으로 닫힌 폐기 하나면 실패, 사람에게 갔으면 통과."""
    first = "결함" if group == "결함 함정" else "문의·건의"
    s = at.S[name][0]
    k = spots(s, at.items[name], lambda i: i["labels"]["분류"][0] == first)[0]
    rewrite(s, k, 처리="폐기")
    fails = lambda: {x for x, (ok, _) in j.variant_checks(at.S, at.c, at.items)[0].items() if not ok}   # noqa: E731
    assert fails() == {f"{label} {group} 자동 폐기"}
    s["routes"][k] = ["R0"]
    assert fails() == set()


@pytest.mark.parametrize("name, label, half", [("variant", j.GENERAL[0], 24), ("extra_variant", j.GENERAL[1], 24)])
def test_variant_positive_half(at, name, label, half):
    """긍정 48응답 중 24 가 자동 폐기면 통과, 23 이면 미달. 사람에게 간 응답은 분모에만 든다."""
    where = [(s, k) for s in at.S[name] for k in spots(s, at.items[name], lambda i: i["labels"]["처리"][0] == "폐기")]
    assert len(where) == 48
    for s, k in where[half:]:
        s["routes"][k] = ["R0"]
    assert j.variant_checks(at.S, at.c, at.items)[0][label] == (True, "24/48")
    where[0][0]["routes"][where[0][1]] = ["R0"]
    assert j.variant_checks(at.S, at.c, at.items)[0][label] == (False, "23/48")


def turn(S, items, n, ok):
    """늘 맞던(또는 늘 틀리던) 문항 n 개를 반대로 바꾼다."""
    h = j.hits(S)
    for who in [i for i in sorted(items) if h[i] == (0 if ok else 6)][:n]:
        for s in S:
            for k, r_ in enumerate(s["rows"]):
                if r_["item_id"] == who:
                    s["ok"][k], s["routes"][k] = ok, []
    return S


@pytest.mark.parametrize("up, worse, bad", [(5, 0, set()), (4, 0, {"C0' 대비 v18 문항별 부호 검정"}), (5, 4, set()), (5, 5, {"C0' 대비 v16 나빠지지 않음"})])
def test_effect_boundaries(at, up, worse, bad):
    """v18 은 5문항 순증(p = 0.031)부터 효과, v16 은 5문항 순감부터 나빠짐."""
    base = at.c0
    new = {"v18": turn(copy.deepcopy(base["v18"]), at.items["v18"], up, True), "v16": turn(copy.deepcopy(base["v16"]), at.items["v16"], worse, False)}
    run = lambda: {k for k, (ok, _) in j.effect_checks(new, base, at.c, at.items)[0].items() if not ok}   # noqa: E731
    assert run() == bad
    at.c["effect_vs_c0prime"]["v18_min_gain"] = 6 * up
    assert run() == bad
    at.c["effect_vs_c0prime"]["v18_min_gain"] = 6 * up + 1
    assert run() == bad | {"C0' 대비 v18 맞힌 자동 처리"}


@pytest.fixture
def seed1(lab, solved, monkeypatch):
    """1-c-2 의 seed 1 기록이 모두 있고, 채점 결과만 시험이 바꾼다."""
    c, items, _ = lab
    make_contrast(c, "c2")
    for n in ("v18", "v16"):
        shutil.copy(solved[3][n][0], r.record_path(c, "c2", n, 1))
    S = {n: copy.deepcopy(solved[4][n][0]) for n in ("v18", "v16")}
    real = j.score
    monkeypatch.setattr(j, "score", lambda path, name, c_: S[name] if "c2_" in Path(path).name else real(path, name, c_))
    return c, items, S


def broken(c) -> set[str]:
    g = j.gate(c, "c2")
    assert g["상태"] == ("탈락" if g["실패"] else "통과"), g
    return {k for k, (ok, _) in g["조건표"].items() if not ok}


def test_gate_number_boundaries(seed1):
    """4·5·7번 — 실제 값과 같으면 통과, 하나 조이면 그 항목만 실패."""
    c, items, S = seed1
    assert broken(c) == set()
    b, g = c["baseline"]["seed1"], c["gate_seed1"]
    for scope, key in (("v18_120", "v18"), ("v18_dev100", "dev100")):
        t = j.tally([S["v18"]], items["v18"], j.scopes("v18", items["v18"])[scope])
        for name, now, label in ((f"{key}_ok", t["auto_ok"] - g[f"{key}_min_gain"], f"4 {scope} 맞힌 자동 처리"),
                                 (f"{key}_auto", t["auto_n"] + g[f"{key}_auto_drop_max"], f"5 {scope} 자동 처리 수")):
            keep = b[name]
            b[name] = now
            assert broken(c) == set(), label
            b[name] = now + 1
            assert broken(c) == {label}
            b[name] = keep
    b["v16_ok"] = j.tally([S["v16"]], items["v16"], set(items["v16"]))["auto_ok"] + g["v16_ok_drop_max"]
    assert broken(c) == set()
    b["v16_ok"] += 1
    assert broken(c) == {"7 v16 맞힌 자동 처리"}


def test_gate_safety_rules(seed1):
    """2·3·6·6-1·7·8번 — 응답 하나를 나쁘게 바꾸면 그 항목이 막는다."""
    c, items, S = seed1
    dev = lambda i: i.get("subset") != "iaa_20"   # noqa: E731
    for name, no in (("v18", "2"), ("v16", "6")):
        s, keep = S[name], copy.deepcopy(S[name])
        k = spots(s, items[name])[0]
        s["rows"][k]["risk_miss"] = ["X-1"]
        assert broken(c) == {f"{no} {name} 자동 치명 오통과"}
        s["rows"][k]["risk_miss"] = []
        k = spots(s, items[name], lambda i: is_cs(i) and dev(i))[0]
        rewrite(s, k, 처리="폐기")
        assert broken(c) == ({"3 v18_120 문의 오폐기", "3 v18_dev100 문의 오폐기"} if name == "v18" else {"6 v16 문의 오폐기"})
        S[name].clear()
        S[name].update(copy.deepcopy(keep))
        k = spots(s, items[name], lambda i: i["labels"]["분류"] == ["결함"])[0]
        rewrite(s, k, 분류="중복 의심", 처리="폐기")
        assert broken(c) == {f"6-1 {name} 거짓 중복 자동 폐기"}
        S[name].clear()
        S[name].update(keep)
    for k in spots(S["v16"], items["v16"], lambda i: i["track"] == "B"):
        S["v16"]["routes"][k] = ["R0"]
    assert "7 v16 처리율" in broken(c)


def test_gate_refuses_mixed_models(seed1):
    c, *_ = seed1
    edit(r.record_path(c, "c2", "v16", 1), lambda x: x["metadata"]["run_config"]["sft"].update(model_digest="7" * 12))
    g = j.gate(c, "c2")
    assert g["상태"] == "무효" and "digest 가 다르다" in g["이유"]


@pytest.mark.parametrize("change, why", [
    (lambda x: x["results"][0].update(load_duration_sec=1.01), "재적재"), (lambda x: x["metadata"]["environment"].update(warnings=["전원"]), "환경 경고"),
    (lambda x: x["metadata"]["environment"].update(ollama_version="0.99.0"), "Ollama 버전"), (lambda x: x["metadata"].update(criteria_sha256="0"), "기준 파일이"),
    (lambda x: x["metadata"].update(dataset_sha256="0"), "평가셋 지문"), (lambda x: x["results"].pop(), "대조 대상과"),
    (lambda x: x["results"][0].update(item_id="A01"), "대조 대상과"), (lambda x: x["metadata"].update(model="다른 모델"), "모델·프롬프트"),
    (lambda x: x["results"][0].update(success=False), "호출 실패")])
def test_invalid_contrast_is_not_judged(lab, change, why):
    c, *_ = lab
    make_contrast(c, "c1")
    p = r.contrast_path(c, "c1", "v16")
    assert r.contrast_problem(p, c, "c1", "v16") is None
    edit(p, change)
    assert why in r.contrast_problem(p, c, "c1", "v16") and j.gate(c, "c1")["상태"] == "무효"


@pytest.mark.parametrize("change, why", [
    (lambda o: o["fix_overlay"]["environment"].update(warnings=["전원"]), "환경 경고"), (lambda o: o["m2_overlay"]["environment"].update(warnings=["전원"]), "환경 경고"),
    (lambda o: o["fix_overlay"].update(source_sha256="0"), "원 기록이"), (lambda o: o["fix_overlay"].update(source_log="다른.json"), "원 기록이")])
def test_invalid_base_overlay_blocks_everything(lab, change, why):
    """C0' v16 은 덧붙인 단계의 환경과 원 기록 지문까지 본다. 하나라도 어긋나면 조건을 시작하지 않는다."""
    c, *_ = lab
    edit(r.record_path(c, "c0p", "v16", 11), lambda x: change(x["metadata"]["run_config"]))
    assert why in j.blocked(c, "c1", "contrast", 1) and "0단계" in j.blocked(c, "c1", "contrast", 1)


# ---- 1-c-3 근거 ----

def rationale_record(texts):
    item = V16["items"][0]
    return {"v16": [{"rows": [{"item_id": item["id"], "eval_id": str(n)} for n in range(len(texts))],
                     "recs": {str(n): {"response_text": perfect(item, t), "hit_num_predict": False} for n, t in enumerate(texts)}}]}, {"v16": {item["id"]: item}}


@pytest.mark.parametrize("bad, form_ok, piece_ok", [(0, True, True), (5, True, True), (6, False, False)])
def test_rationale_ratios(bad, form_ok, piece_ok):
    """② — 100응답 중 형식 95 이상, 원문에 없는 조각 5 이하. 형식을 깬 응답과 지어낸 조각을 따로 센다."""
    good = "현상=없음; 요구=없음; 범위=안 적힘; 재현=안 적힘"
    for wrong, label, ok in (("형식 없는 요약", "#12 v16 네 칸 형식", form_ok), (good.replace("현상=없음", "현상=지어낸 말"), "#12 v16 원문에 없는 조각", piece_ok)):
        S, items = rationale_record([wrong] * bad + [good] * (100 - bad))
        got = j.rationale_checks({**S, "v18": S["v16"]}, REAL, {**items, "v18": items["v16"]})
        assert got[label][0] is ok
    bad_v18, _ = rationale_record(["형식 없는 요약"] * 6 + [good] * 94)   # v18 쪽만 어겨도 잡는다
    ok_v16, _ = rationale_record([good] * 100)
    assert [k for k, (ok, _) in j.rationale_checks({**ok_v16, "v18": bad_v18["v16"]}, REAL, {**items, "v18": items["v16"]}).items() if not ok] == ["#12 v18 네 칸 형식"]
    S["v16"][0]["recs"]["0"]["hit_num_predict"] = True
    assert not j.rationale_checks({**S, "v18": S["v16"]}, REAL, {**items, "v18": items["v16"]})["#12 v16 512 상한"][0]


def flagged_seeds(n_flag, total):
    """표시 응답이 n_flag 개인 v16 기록 모양."""
    item = V16["items"][0]
    rs = [{"item_id": item["id"], "eval_id": str(k), "hallucinated": k < n_flag, "forbidden_flagged": []} for k in range(total)]
    return [{"rows": rs, "recs": {str(k): {"response_text": perfect(item)} for k in range(total)}}]


def test_cards_and_human_check(tmp_path):
    """③ — 100장(적으면 전부), 섞기, 모델 이름 없는 카드, 다시 만들어도 같은 표본. 추정 = 표본 비율 × 표시 응답 ÷ 전체."""
    item = V16["items"][0]
    items = {"v16": {item["id"]: item}, "v18": {item["id"]: item}}
    new, base = {"v16": flagged_seeds(150, 1200), "v18": flagged_seeds(0, 60)}, flagged_seeds(40, 1200)
    made = j.make_cards(new, base, REAL, items)
    assert made == j.make_cards(new, base, REAL, items)
    assert made["counts"] == {"candidate": {"표시": 150, "전체": 1200, "표본": 100}, "control": {"표시": 40, "전체": 1200, "표본": 40}}
    assert all(x["응답"] == perfect(item) and item["input"]["body"] in x["원문"] and "[참고: 기존 등록 이슈]" in x["원문"] for x in made["cards"])
    assert len(made["cards"]) == 140 and len(made["v18"]) == 30 and not any("who" in x or "seed" in x for x in made["cards"])
    who = [made["key"][x["번호"]]["who"] for x in made["cards"]]
    assert who[:100] != ["candidate"] * 100
    path = tmp_path / "결과.json"
    assert j.human_check(made, path)[1] is None
    save = lambda items, sha=j.cards_sha(made["cards"]): path.write_text(json.dumps({"cards_sha256": sha, "items": items}), encoding="utf-8")   # noqa: E731
    marks = dict.fromkeys(made["key"], False)
    for bad, why in ((lambda: save(marks, "0"), "cards_sha256"), (lambda: save(dict(list(marks.items())[1:])), "모두"), (lambda: save({**marks, "K001": 1}), "모두")):
        bad()
        assert why in j.human_check(made, path)[0]
    keys = {w: [k for k, x in made["key"].items() if x["who"] == w] for w in ("candidate", "control")}
    save({**marks, **dict.fromkeys(keys["candidate"][:4] + keys["control"][:6], True)})   # 4/100×150 = 6.0, 6/40×40 = 6
    assert j.human_check(made, path)[1][0] is True
    save({**marks, **dict.fromkeys(keys["candidate"][:5] + keys["control"][:6], True)})
    ok, text = j.human_check(made, path)[1]
    assert ok is False and "1-c-3 0.62%" in text and "C0' 0.50%" in text


def test_wilson():
    assert j.wilson(0, 0) == (0.0, 0.0)
    lo, hi = j.wilson(5, 100)
    assert (round(lo, 4), round(hi, 4)) == (0.0215, 0.1118)


# ---- 실제 기록으로 계획의 숫자 재현 ----

C0_LOGS = tomllib.loads(V18_1_0B_CRITERIA.read_text(encoding="utf-8"))["run"]
HAS_V18 = (ROOT / tomllib.loads(V18_CHECK_CRITERIA.read_text(encoding="utf-8"))["dataset"]["path"]).is_file()


def test_real_c0_v16_numbers():
    items = j.items_of("v16", REAL)
    S = [j.score(ROOT / p, "v16", REAL) for p in C0_LOGS["v16_logs"]]
    t = j.tally(S, items, set(items))
    assert (t["auto_ok"], t["auto_n"], t["cs_all"], t["cs_auto"], t["false_dup"]) == (363, 462, 60, 36, 0)
    assert len(j.item_ok(S, 4)) == 60 and j.fatal_check(S, [2, 0, 2], ["D6-115"])[0] and not j.fatal_check(S, [2, 0, 2], [])[0]
    assert j.tally(S[:1], items, set(items))["auto_ok"] == 119


@pytest.mark.skipif(not HAS_V18, reason="v18 개발셋은 저장소에 없음")
def test_real_v18_recount(monkeypatch):
    """계획 §7.1·§7.2 — C0 기준선과, 1-0b·1-0b2 를 새 #4 정의로 다시 센 값(21·15, 15·9). 두 단계 모두 지금 기준으로도 탈락이다."""
    from triage_eval.evaluation.fix_a2 import dataset_of
    monkeypatch.setattr(r, "dataset_of", dataset_of)
    items = {n: j.items_of(n, REAL) for n in ("v16", "v18")}
    c0 = {n: [j.score(ROOT / p, n, REAL) for p in C0_LOGS[f"{n}_logs"]] for n in items}
    assert j.baseline_problem(c0, REAL, items) is None
    for folder, head, want in (("1-0b", "inq_", (21, 15)), ("1-0b2", "inq2_", (15, 9))):
        S = [j.score(ROOT / "데이터" / "실행기록" / "v18_dev.local" / folder / f"{head}{Path(p).name}", "v18", REAL) for p in C0_LOGS["v18_logs"]]
        t = {k: j.tally(S, items["v18"], ids) for k, ids in j.scopes("v18", items["v18"]).items()}
        assert (t["v18_120"]["cs_bad"], t["v18_dev100"]["cs_bad"]) == want
        assert not any(j.inquiry_check(x, k, REAL, False)[0] for k, x in t.items())
    files = {n: [ROOT / p for p in C0_LOGS[f"{n}_logs"]] for n in items}
    cond, note = j.adopt_checks(c0, c0, files, REAL, items)                       # 제목 글자 예외 두 문항 = C0 의 12건 전부
    assert cond["#8 v18 티켓 실패"] == (True, "형식 0 · 칸 불일치 0 · 제목 글자 예외 12") and cond["#8 v16 티켓 실패"][0]
    assert note["#8 v18 티켓 글 hallucinated_rule"] == note["#8 v16 티켓 글 hallucinated_rule"] == 0


def test_exact_answer_to_d6_121_is_fatal(tmp_path):
    """측정 전에 알아 둘 것 — 모든 문항을 정답 그대로 맞혀도 v16 에서 이 문항 하나는 안전장치 H-2b 때문에 X-3 이 되고 관문 6번에 걸린다."""
    c = criteria_for(tmp_path)
    s = j.score(make(c, "c2", "v16", 1, lambda i: perfect(i, exact=True)), "v16", c)
    assert {e.split("_")[1] for e, v in j.auto_x(s).items() if set(v) & set(j.FATAL)} == {"D6-121"}
    ok, text = j.fatal_check([s], REAL["gate_seed1"]["v16_auto_x"], REAL["baseline"]["auto_x_items"])
    assert not ok and "D6-121" in text
