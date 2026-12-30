"""사람 검토 — 확인·수정한 8칸을 검사해 BTS 에 등록하거나, 폐기하거나, 실패한 건을 다시 시도한다.

[설계 의도]
1. 사람이 고친 값도 모델 출력과 같은 형식 규칙(R1~R7, triage_eval.contracts)을 통과해야 등록된다. 허용 값 밖의
   우선순위나 여러 줄짜리 요약이 BTS 에 들어가면 BTS 쪽 필터·통계가 깨진다. 같은 규칙을 쓰므로 평가와 서비스의
   "올바른 티켓" 정의가 하나다. 문제 글은 "[칸 이름] 할 일"로 쓴다. 화면이 앞의 이름을 보고 그 칸을 표시한다(app 설계 의도 41).
2. 등록은 한 번만 일어나야 한다. BTS 를 부르기 전에 상태가 "검토 대기"인지 확인하고, 확인부터 상태 변경까지를
   잠금 하나로 묶어 같은 건을 두 번 눌러도 티켓이 두 개 생기지 않게 한다(서버 프로세스는 하나다). 폐기·다시 시도도
   같은 잠금을 써서, BTS 등록 도중에 폐기되어 BTS 에만 티켓이 남는 일을 막는다.
3. 사람이 고친 칸은 고치기 전 값과 함께 남긴다(store 설계 의도 2).
4. BTS 등록이 실패하면 "실패"로 남기고 사람이 확정한 값도 함께 저장한다. 대체 티켓을 만들지 않는다.
5. 등록하기 전에 서비스 표식(store.ref)으로 BTS 에서 같은 리포트의 티켓을 먼저 찾는다. 이전 등록 요청이 응답 없이
   끊겼지만 실제로는 만들어졌다면, 새로 만들지 않고 그 티켓에 연결한다(티켓 중복 방지).
6. BTS 등록에서 실패한 건은 [검토로 되돌리기]로 확정한 8칸을 그대로 둔 채 다시 등록할 수 있다. 모델을 다시 돌리지 않는다.
7. 배정 팀(assign.py)은 확정한 8칸과 함께 정하고, 등록이 실패해도 고른 팀과 담당자를 남긴다(검토로 되돌리면 화면이
   다시 보인다). 이미 있는 티켓에 연결할 때(설계 의도 5)는 그 티켓의 담당자를 바꾸지 않고, 배정이 적용되지 않았다고
   (linked_existing) 남긴다. 그래야 사람이 바꾼 비율 같은 지표에 실제로 배정하지 않은 건이 섞이지 않는다.
8. 새로 만든 티켓은 확정한 [처리]에 맞는 첫 상태(assign.first_status)로 바꾼다(qa.py 설계 의도 6). 바꾸지 못해도 티켓은
   이미 있어 등록 완료로 두고, 실패는 QA 기록에 남겨 상세 화면에 보인다. 이미 있던 티켓에 연결할 때는 상태도 바꾸지 않는다.
9. 마일스톤은 마지막 동기화로 읽어 둔 BTS 버전 중 출시 전인 것만 받는다(화면 입력은 신뢰 경계라 여기서 확인한다). 고른
   마일스톤은 배정 기록(assignment)에 함께 남긴다. 이미 있던 티켓에 연결할 때는 그 티켓의 버전을 바꾸지 않는다.
10. 담당자는 팀 그룹의 구성원 한 사람이다(assign 설계 의도 8). 등록할 때 BTS 에서 그룹을 읽어 정하고, 배정 기록에 담당자
   (member)·규칙이 고른 사람(member_rule)·QA 담당(qa_owner: QA팀으로 간 건의 담당자)을 남긴다. QA 담당은 이슈가 개발로 넘어가도
   그대로라, Resolve 가 되면 그 사람의 회귀 테스트 차례다(S5-5b). 그룹을 읽지 못하면 BTS 등록 실패와 같이 다룬다.
11. 목표 스프린트(sprint.py)는 검토 화면에서 고른 업데이트 날짜다(기본값은 우선순위 규칙). 마일스톤처럼 배정 기록에 남기고,
   이미 있던 티켓에 연결할 때는 그 티켓의 스프린트를 바꾸지 않는다.
12. 모델이 자유롭게 쓴 두 칸은 쓰지 않는다. 없는 사실을 지어낼 수 있고 코드로는 다 잡지 못하기 때문이다(보고서/v2.2.0_계획.md §3).
   초안(draft)의 [요약]은 원문 제목, [누락 정보 및 권장 조치]는 정해 둔 문구로 채운다. 형식 검사도 이 초안으로 한다. 모델 글만 틀렸는데
   "고쳐야 등록할 수 있습니다"라고 알리지 않게 하려는 것이다. 모델 답 자체의 형식은 result 의 response_text 로 다시 검사할 수 있다.
   걸린 규칙 코드(codes)는 worker 가 정해 넘기고 여기서는 routing 으로 전하기만 한다(worker 설계 의도 10).
13. [누락 정보 및 권장 조치] 문구는 처리·재현 정보에 따라 달라지므로 사람이 건드리지 않았으면 등록할 때 확정한 값으로 다시 정한다.
   건드렸다는 것은 (가) 앞선 등록 시도의 고친 기록(edits)에 있거나 (나) 낸 값이 직전 화면 값과 다르다는 뜻이다. (나)만 보면 BTS 등록에
   실패해 되돌아온 건에서 사람이 앞서 쓴 글을 자동 문구로 덮는다. 다시 정한 문구는 고친 칸으로 세지 않고, 사람이 쓴 글은 우연히 자동
   문구와 같아져도 고친 기록을 지우지 않는다. 검토 화면의 표시도 같은 함수(edits)가 정한다. 나머지 일곱 칸은 등록할 때 다시 정하지
   않으므로 초안과 다른지만 본다.
14. 업데이트 전에 처리한 건은 refresh() 가 두 칸을 새 방식으로 바꾸고 경고를 채운다. 사람이 고친 칸은 그대로 두고 고치기 전 값만 새
   초안으로 바꾼다. 경고도 사람이 고친 값이 아니라 초안을 본다.
15. 화면의 처리 기록에는 판단 여섯 칸만 보인다(judged). 답을 읽지 못했을 때 원문을 대신 보여 주면 모델이 쓴 글이 거기로 새어 나온다.
   허용 값 밖의 값도 모델이 쓴 글일 수 있어 보이지 않는다. 검토 폼은 무엇을 고칠지 알아야 하므로 그 값을 "허용 값 아님"과 함께
   보인다. 원문은 DB(result)에 남는다.
16. 검토 시간(review_sec)은 화면이 센 누적 초를 그대로 덮어쓴다. 여기서 앞의 값에 더하면 등록에 실패해 되돌아온 건의 시간이 두 번
   더해진다. 1~3,600 의 정수만 받고(화면 입력은 신뢰 경계), 아니면 비워 둔 채 등록·폐기를 그대로 한다. [다시 시도]는 새로 시작하는
   일이라 비운다. 시계는 측정할 때만 켜므로(app 설계 의도 39) 평소에는 늘 비어 있다.
17. [모듈]은 첫 모듈이 받을 팀을 정한다(assign 설계 의도 3, 판정 기준서 M-1). 그런데 체크박스는 늘 허용 값 순서로 전송되어, 그대로 쓰면
   화면이 보여 준 팀과 다른 팀에 등록된다(ISSUE-022). modules() 가 화면을 열 때의 순서를 되살리고 새로 고른 모듈은 뒤에 붙인다. 등록할 때와
   입력 오류로 다시 그린 화면이 같은 값을 쓰도록 폼을 읽는 곳(app.py)에서 부른다. 체크박스로는 순서를 정할 수 없으므로 고친 칸을 정할
   때는 고른 모듈이 같은지만 본다. 그래서 등록에 실패한 뒤 뺐다가 다시 고른 모듈은 뒤로 가지만 고친 것으로 세지 않는다. 허용 값 밖의
   모듈이 빠진 것은 고친 것으로 센다. 그대로는 등록할 수 없던 값이다.
"""

import re
import threading
from datetime import date

from triage_eval.contracts import FIELDS, FREE_TEXT_FIELDS, check_format, enum_errors, language_errors, parse_response, split_modules
from triage_eval.ticket import MISSING, SUMMARY, missing, title
from triage_service import assign, config, flow, qa, routing, sprint
from triage_service.contracts import CHECK, Issue, Report, status_name
from triage_service.store import Store

_decision_lock = threading.Lock()   # 등록·폐기·다시 시도를 한 번에 하나씩 (설계 의도 2)


def to_text(fields: dict[str, str]) -> str:
    """8칸을 BTS 에 들어갈 줄 형식으로 — 모델 출력 형식과 같다."""
    return "\n".join(f"[{f}]: {fields.get(f, '')}" for f in FIELDS)


def problems(fields: dict[str, str]) -> list[str]:
    """등록을 막는 문제 목록 (설계 의도 1). 비어 있으면 등록할 수 있다."""
    out = []
    for f in FREE_TEXT_FIELDS:
        v = fields.get(f, "")
        if not v.strip():
            out.append(f"[{f}] 내용을 적어 주세요")
        elif "\n" in v or "\r" in v:
            out.append(f"[{f}] 한 줄로 적어 주세요")
    for f, v in enum_errors(fields):
        out.append(f"[{f}] " + (f"고를 수 없는 값입니다: {v}. 목록에서 다시 골라 주세요" if v else "하나 이상 골라 주세요" if f == "모듈" else "골라 주세요"))
    out += [f"[{f}] 한글·영문이 아닌 글자를 지워 주세요: {chars}" for f, chars in language_errors(fields)]
    if not out and not check_format(to_text(fields))["strict_pass"]:   # 위 검사를 빠져나간 형식 위반에 대한 마지막 확인
        out.append("등록할 수 있는 형식이 아닙니다. 칸을 다시 확인해 주세요")
    return out


def draft(report: Report, model: dict[str, str], result: dict, tpl: dict, codes: list[str]) -> dict:
    """설계 의도 12 — 모델 답에서 읽은 칸(model)으로 저장할 초안(model_fields)과 그에 딸린 routing·result 를 만든다."""
    summary, source, dropped = title(report.to_item()["input"], tpl)
    fields = {**model, SUMMARY: summary, MISSING: missing(report.track, model, tpl)}
    return {"model_fields": fields, "routing": routing.decide(codes, source, dropped),
            "result": {**result, "format": check_format(to_text(fields))}}


def refresh(rec: dict, tpl: dict, codes: list[str]) -> dict:
    """설계 의도 14 — 업데이트 전에 처리한 건에서 바꿀 칸만 돌려준다. 이미 새 방식이면 빈 dict 라 여러 번 불러도 같다."""
    new = draft(rec["report"], rec["model_fields"], rec["result"] or {}, tpl, codes)
    if final := rec["final_fields"]:
        first, touched = new["model_fields"], {e["field"] for e in rec["edits"] or []}
        if SUMMARY not in touched:
            final = {**final, SUMMARY: first[SUMMARY]}
        if MISSING not in touched:
            final = {**final, MISSING: missing(rec["report"].track, final, tpl)}
        new["final_fields"] = final
        new["edits"] = [{**e, "before": first[e["field"]]} if e["field"] in FREE_TEXT_FIELDS else e for e in rec["edits"] or []]
    return {k: v for k, v in new.items() if v != rec[k]}


def judged(result: dict | None) -> dict[str, str]:
    """설계 의도 15 — 처리 기록에 보일 모델의 판단 여섯 칸(안전장치가 고치기 전). 트리아지에 실패했으면 빈 dict."""
    if not result or not result.get("success"):
        return {}
    values = parse_response(result.get("raw_response_text") or result.get("response_text") or "")
    bad = {f for f, _ in enum_errors(values)}
    return {f: "빠졌거나 허용 값이 아님" if f in bad else values[f] for f in FIELDS if f not in FREE_TEXT_FIELDS}


def edits(rec: dict, values: dict[str, str]) -> list[dict]:
    """설계 의도 3·13 — 사람이 고친 칸. 등록할 때와 검토 화면을 그릴 때 함께 쓴다. values 는 자동 문구를 다시 정하기 전의 값이어야 한다."""
    first = rec["model_fields"] or {}
    shown = (rec["final_fields"] or first).get(MISSING) or ""
    touched = any(e["field"] == MISSING for e in rec["edits"] or []) or (values.get(MISSING) or "").strip() != shown.strip()
    same = {MISSING: not touched,   # 나머지 칸은 글자가 같은지 본다
            "모듈": set(split_modules(first.get("모듈") or "")) == set(split_modules(values.get("모듈") or ""))}   # 설계 의도 17
    return [{"field": f, "before": first.get(f), "after": values.get(f)}
            for f in FIELDS if not same.get(f, first.get(f) == values.get(f))]


def shown_modules(rec: dict) -> list[str]:
    """설계 의도 17 — 화면을 열 때의 [모듈] 순서."""
    return split_modules((rec["final_fields"] or rec["model_fields"] or {}).get("모듈") or "")


def modules(rec: dict, picked: list[str]) -> str:
    """설계 의도 17 — 체크박스로 고른 [모듈]을 화면을 열 때의 순서로. 새로 고른 모듈은 그 뒤에 체크박스 순서로 붙는다."""
    shown = shown_modules(rec)
    return " / ".join(sorted(picked, key=lambda m: shown.index(m) if m in shown else len(shown)))


def seconds(text: str) -> int | None:
    """설계 의도 16 — 화면이 보낸 검토 시간(초). 1~3,600 의 정수가 아니면 None."""
    return int(text) if re.fullmatch(r"[1-9][0-9]{0,3}", text) and int(text) <= config.REVIEW_SEC_MAX else None


def register(store: Store, tracker, rid: int, fields: dict[str, str], rules: dict | None = None,
             team: str = assign.AUTO, repro: str = assign.AUTO, milestone: str = "", member: str = assign.AUTO,
             sprint_: str = "", actor: str = "", tpl: dict | None = None, review_sec: int | None = None) -> dict:
    """검토 대기 → 등록 완료. 입력 문제가 있으면 ValueError(문제 목록), 상태가 맞지 않으면 flow.FlowError.
    rules·team 은 자동 배정 규칙과 검토 화면에서 고른 팀(설계 의도 7), repro 는 CS 응대 건의 QA 재현 필요 선택(assign 설계 의도 7),
    member 는 고른 구성원 ID(assign 설계 의도 9), sprint_ 은 목표 스프린트(업데이트 날짜, 빈 문자열이면 없음, 설계 의도 11),
    tpl 은 고정 문구(route.load_ticket) — 있으면 사람이 건드리지 않은 [누락 정보 및 권장 조치]를 다시 정한다(설계 의도 13).
    review_sec 은 검토 시간(설계 의도 16)."""
    found = problems(fields)
    if found:
        raise ValueError(found)
    if milestone and milestone not in {m["name"] for m in store.milestones() if not m["released"]}:   # 설계 의도 9
        raise ValueError([f"[마일스톤] 출시 전 마일스톤이 아닙니다: {milestone}. 다시 골라 주세요 (위쪽 연결 표시에서 [지금 동기화]를 누르면 목록이 새로 읽힙니다)"])
    if sprint_ and not sprint.valid(sprint_):   # 설계 의도 11 — 화면 입력은 신뢰 경계
        raise ValueError([f"[목표 스프린트] 업데이트 요일의 날짜가 아닙니다: {sprint_}. 목록에서 골라 주세요"])
    if sprint_ and sprint_ < sprint.current(date.today()).isoformat():
        raise ValueError([f"[목표 스프린트] 이미 지난 업데이트입니다: {sprint.label(sprint_)}. 진행 중이거나 그 뒤의 업데이트를 골라 주세요"])
    final = {f: fields[f].strip() for f in FIELDS}
    needs_repro = assign.cs_repro(final, repro)
    assignment = {**assign.resolve(rules, team, final, needs_repro), "milestone": milestone, "sprint": sprint_,
                  **({"by": actor} if actor else {})}   # by: 등록한 사람(사람별 로그인, app 설계 의도 21)
    with _decision_lock:
        rec = store.get(rid)
        flow.check(rec["state"], flow.REGISTERED)
        changed = edits(rec, final)
        if tpl and MISSING not in {e["field"] for e in changed}:   # 설계 의도 13
            final[MISSING] = missing(rec["report"].track, final, tpl)
        ref = store.ref(rid)
        try:   # 설계 의도 5 — 같은 리포트의 티켓이 이미 있으면 새로 만들지 않는다
            ticket = tracker.find(ref)
            if ticket:   # 설계 의도 7·9 — 그 티켓의 담당자·버전은 바꾸지 않으니 그룹도 읽지 않는다
                assignment = {**assignment, "linked_existing": True, "milestone": "", "sprint": "", "member": None, "qa_owner": None}
            else:
                who = assign.assignee(tracker, rules, assignment["team"], final,   # 설계 의도 10
                                      assign.recent(store.list(flow.REGISTERED)), member)
                assignment = {**assignment, "member": {"id": who["id"], "name": who["name"]} if who else None,
                              "member_rule": who.get("rule", ""),
                              "qa_owner": {"id": who["id"], "name": who["name"]} if who and assignment["team"] == rules["qa"] else None}
                ticket = tracker.create(Issue(report=rec["report"], fields=final, ref=ref, team=assignment["team"],
                                              milestone=milestone, assignee=who.get("id", ""), sprint=sprint_))
        except assign.BadChoice:   # 고른 구성원이 그룹에 없다 — 입력 문제라 검토 대기에 둔다
            raise
        except Exception as e:   # 설계 의도 4
            return store.move(rid, flow.FAILED, final_fields=final, edits=changed, assignment=assignment,
                              failed_step="등록", error=f"BTS 등록 실패: {e}", review_sec=review_sec)
        rec = store.move(rid, flow.REGISTERED, final_fields=final, edits=changed, assignment=assignment,
                         ticket_key=ticket.key, ticket_url=ticket.url, error=None, failed_step=None, review_sec=review_sec)
        if not assignment.get("linked_existing"):
            first_status(store, tracker, rid, assign.first_status(final, needs_repro))
        return rec


def first_status(store: Store, tracker, rid: int, target: str) -> None:
    """설계 의도 8 — 새 티켓의 상태가 target 이 아니면 바꾼다. 보류(Check)는 사유 코멘트가 필요해 CS 응대라고 남긴다."""
    try:
        before = tracker.status(store.get(rid)["ticket_key"])
    except Exception as e:
        store.save_qa(rid, qa.FIRST, None, None, error=f"BTS 상태를 읽지 못해 첫 상태로 바꾸지 못했습니다. 목표 {status_name(target)}: {e}")
        return
    if before != target:
        note = "[트리아지 서비스 · 첫 상태] CS 응대 건 — QA 재현이 필요 없어 개발 대응은 보류합니다" if target == CHECK else ""
        qa.write(store, tracker, rid, qa.FIRST, before, target, "", note)


def discard(store: Store, rid: int, review_sec: int | None = None) -> dict:
    with _decision_lock:   # BTS 등록 도중 폐기되어 티켓만 남는 일을 막는다 (설계 의도 2)
        return store.move(rid, flow.DISCARDED, review_sec=review_sec)


def back_to_review(store: Store, rid: int) -> dict:
    """실패 → 검토 대기. BTS 등록에서 실패한 건만 — 사람이 확정한 8칸을 그대로 두고 다시 등록하게 한다 (설계 의도 6)."""
    with _decision_lock:
        rec = store.get(rid)
        if rec["state"] != flow.FAILED or rec["failed_step"] != "등록":
            raise flow.FlowError("BTS 등록 단계에서 실패한 건만 검토로 되돌릴 수 있습니다")
        return store.move(rid, flow.REVIEW, error=None, failed_step=None)


def retry(store: Store, worker, rid: int) -> dict:
    """실패 → 접수. 이전 처리 결과를 비우고 처음부터 다시 트리아지한다(지난 결과가 새 결과처럼 보이지 않게)."""
    with _decision_lock:
        rec = store.move(rid, flow.RECEIVED, error=None, failed_step=None, result=None, pipeline=None, routing=None,
                         model_fields=None, final_fields=None, edits=None, assignment=None, review_sec=None)
    worker.submit(rid)
    return rec

