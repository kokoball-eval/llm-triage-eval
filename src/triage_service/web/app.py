"""작업 페이지 화면 — 리포트 넣기 → 트리아지 진행 상태 → 8칸 확인·수정 → BTS 등록, 대시보드.

실행: uv run triage-serve (cli.py)

[설계 의도]
1. FastAPI 가 HTML 을 만들어 보내는 서버 렌더링이다. 별도 프런트 빌드가 없어 Python 하나로 유지보수한다(문서/서비스_설계.md §3).
2. 화면은 얇게 둔다. 입력 검사는 intake/paste.py, 링크 미리보기·접수 확인은 intake/reception.py, 등록·폐기 규칙은
   review.py, 상태 규칙은 flow.py, 지표는 metrics.py 에 있고 이 파일은 그 결과를 보여 주기만 한다.
3. 템플릿은 자동 이스케이프한다(Jinja2 기본). 리포트 원문은 외부 유저가 쓴 글이라 HTML·스크립트가 들어 있을 수 있다.
4. 트리아지가 끝날 때까지 상세 화면은 브라우저 기본 기능(meta refresh)으로 다시 읽고, 대시보드는 기간을 바꾸면 페이지를
   다시 읽는다. 부분 갱신(HTMX)이 필요한 곳이 없어 넣지 않았다. 막대 그래프는 HTML·CSS 라 CDN 없이 사내망에서 동작한다.
5. create_app() 이 저장소·작업자·BTS·출처를 인자로 받아, 시험에서 임시 DB·가짜 모델로 같은 화면을 돌린다.
6. 링크 가져오기·등록은 네트워크(BTS·게시판)를 기다리는 동안 다른 화면 요청을 막지 않도록 스레드에서 실행한다.
   허용되지 않은 동작(이미 등록된 건의 폐기 등)은 오류 JSON 이 아니라 상세 화면에 이유를 보여 준다.
7. 다른 사이트에서 보낸 요청을 막는다. 이 PC 에서 열어 둔 다른 사이트가 브라우저를 통해 몰래 [등록]·[폐기]를 보내면
   실제 BTS 토큰으로 티켓이 생긴다. 상태를 바꾸는 요청(POST)은 Origin(없으면 Referer)이 이 서버와 같을 때만 받는다.
   로그인 쿠키를 쓰지 않으므로 토큰 방식보다 이 확인이 단순하고 충분하다. Host 머리글도 127.0.0.1·localhost 만 받는다
   (외부 도메인이 이 PC 를 가리키게 만드는 DNS 리바인딩 차단, config 설계 의도 7).
8. 첫 화면(/)은 하고 싶은 일을 고르는 입구 카드이고, 리포트 표는 /reports 다. 입구마다 단계 표시를 붙여 다음에 무엇이
   일어나는지 미리 보인다. 색·모서리 같은 디자인 값은 base.html 의 :root 한 곳에서만 정한다. 외부 글꼴·이미지를 쓰지
   않아 사내망에서도 같게 보이고, 최근 5건은 store.list() 결과를 자를 뿐이라 새 규칙이 없다.
9. 새 리포트 화면(/new)은 채팅형 접수 한 곳이다. 입력 한 칸에 링크나 리포트 내용을 넣으면(POST /fetch, 구분은
   reception 설계 의도 4) 확인 카드에 칸을 채워 보여 주고, 사람이 고친 뒤 [트리아지 시작](POST /reports)을 누르면
   상세 화면으로 간다. 진행·결과·8칸 검토는 상세 화면 한 곳에서만 보이고 채팅 안에 다시 그리지 않는다(같은 정보를 두
   곳에 두지 않기, 문서/서비스_설계.md §11.4). 지난 리포트 기록도 리포트 메뉴에 맡긴다. 모두 보통 폼 전송이라
   자바스크립트 없이 동작하고, Enter 로 보내기만 작은 스크립트가 더한다(한글 조합 중 Enter 는 보내지 않음).
   가져오기가 실패하거나 중복이면 이유를 봇 말풍선으로 보이고 입력 칸에 넣은 말을 남겨 바로 본문을 붙여 넣을 수 있다.
   카드의 칸 이름과 전송 주소는 예전 붙여넣기 폼과 같아 입력 검사·접수 규칙은 그대로다.
   버튼은 어느 화면에서든 누를 수 있게 메뉴 맨 앞에 두고, 화면은 내 업무의 오른쪽 패널에 그린다(설계 의도 26 과 같은 자리라 처리할
   일 목록이 보인다). 메뉴 버튼을 다시 누르거나 [닫기]를 누르면 접힌다(설계 의도 38).
10. 검토 화면은 원문(왼쪽)과 8칸 폼(오른쪽)을 두 단으로 놓아 원문을 보며 바로 고친다. 내 업무의 처리 패널도 같다. 폼을 내려도 원문은
   옆에 붙어 있고, 좁은 화면에서는 한 단이 되어 원문이 위에서 정해진 높이 안에서만 스크롤된다. 이 화면만 폭 제한(1040px)을 푼다.
   칸은 AI 가 고른 선택지 → 모듈 → 글 순서로 놓고, 규칙이 채우는 배정·일정 칸(팀·담당자·QA 재현·마일스톤·스프린트)은 접어 지금 값만
   한 줄로 보인다. 칸이 구분 없이 길게 이어져 등록 버튼까지 두 화면 넘게 내려가야 했다(v2.3.0 계획 §2.3). 모델이
   낸 값과 달라진 칸은 테두리와 칸 아래 "처음 값: …"으로 표시하고(어느 칸인지는 review.edits 가 정한다), 모델이 고른 판단 여섯 칸이 든
   처리 기록(review.judged)은 검토에 필요한 정보가 아니라 접는다. 모델이 쓴 두 칸은 등록 전 화면에 보이지 않는다(review 설계 의도 12·15). 대시보드의
   카드·막대 스타일은 base.html 로 옮겨 첫 화면과 같은 틀을 쓰고, 맨 위 핵심 숫자는 metrics.compute() 결과를 그대로 보인다.
11. 화면은 BTS 에서 읽어 둔 상태(sync.py)를 보여 주기만 한다(설계 의도 20 의 홈·내 업무). BTS 를 부르는 것은 [지금 동기화]
   (POST /qa/sync)뿐이고, 네트워크를 기다리는 동안 다른 요청을 막지 않도록 스레드에서 실행한다(설계 의도 6).
12. QA 동작은 상세 화면에서만 누른다(POST /reports/{id}/qa). 원문과 확정한 8칸을 보며 판단하게 하려는 것이다. 버튼은 마지막으로
   읽은 BTS 상태에서 할 수 있는 동작만 보이고, 실제 허용 여부는 qa.act 가 BTS 를 다시 읽어 정한다. 결과는 QA 기록 표로 보인다.
13. 첫 화면 맨 위에 마일스톤 성과 카드를 둔다(QA 성과는 마일스톤 단위로 몇 건을 Closed 했는가다). 마일스톤 목록과 티켓은
   동기화로 읽어 둔 값을 보인다(S5-4d 부터는 열 때 오래됐으면 뒤에서 동기화한다, 설계 의도 15). 검토 화면의 마일스톤 칸도 읽어 둔 출시 전 버전만
   보이고 기본값은 현재 마일스톤이다(sync 설계 의도 9).
14. 대시보드의 QA 지표도 마일스톤 단위다(metrics 설계 의도 8). 고른 마일스톤이 없거나 모르는 이름이면 현재 마일스톤이고,
   (S5-5c 에서 기간 필터는 트리아지 품질 화면으로 옮겨 대시보드에는 마일스톤만 남았다.) 모든 마일스톤을 출시했으면 첫 화면과
   대시보드는 마지막 마일스톤을 보인다(읽어 둔 마일스톤이 있는데 "없다"고 안내하지 않게, 독립 검토에서 발견).
15. 홈·내 업무·대시보드는 열 때 마지막 동기화가 오래됐으면 뒤에서 동기화를 시작하고(sync 설계 의도 10), 읽어 둔 값으로
   바로 연다. 도는 동안은 상세 화면처럼 자동으로 다시 읽어 끝난 값을 보인다. 모든 화면 머리에 BTS 연결 표시(sync 설계 의도 12)를
   두고, 누르면 그 자리에서 마지막 결과와 [지금 동기화]가 펴진다(끝나면 누른 화면으로 돌아온다, SYNC_FROM).
   쓰던 내용이 있으면 먼저 묻는다(설계 의도 33). 설계 의도 11 의 "BTS 를 부르는 것은 버튼뿐"은 이것으로 바뀌었다.
   등록과 QA 동작은 동기화와 같은 잠금 안에서 한다(sync 설계 의도 11).
16. 검토 화면에서 규칙의 팀 그룹 구성원과 각자의 미해결 수를 보이고 담당자를 고르게 한다(assign 설계 의도 8·9). BTS 를
   부르므로 검토 대기 건을 열 때만 읽고, 읽지 못해도 화면은 열며 등록할 때 다시 읽는다. 고른 팀이나 처리·모듈·분류·재현이 바뀌어 받을
   팀이 달라지면 담당자 목록도 그 팀으로 바꾼다. 새 팀은 assign.table 에서 찾고, 구성원은 동기화가 읽어 둔 표(sync 설계 의도 16)의 이름만
   보인다(미해결 수는 다시 읽어야 안다). 읽어 둔 표가 없으면(계정 없이 쓰기, 측정 화면) "규칙대로"로 되돌리고 고르지 못하게 한다. 긴급
   사인 요청은 QA팀장으로 고정이라 역시 고르지 못한다. 서버는 화면이 보낸 사람을 늘 그대로 넘기고, 받을 팀의 구성원이 아니면 등록하지
   않는다(긴급 사인 요청과 배정 안 함은 화면이 무엇을 보내든 규칙대로다).
17. 대시보드(/dashboard)는 QA팀 대응 현황(마일스톤 진행·스프린트 현황·대응 흐름·팀별·구성원별 부하·회귀 테스트), 트리아지
   품질(/triage)은 모델과 검토 지표(기간별)로 나눈다(S5-5c, metrics 설계 의도 9). 보는 사람과 질문이 다르기 때문이다 — QA 리드는
   "지금 어디서 막혔나", 모델 운영자는 "모델이 얼마나 맞히나"를 본다.
   2026-12-11(검토자 요청): 둘 다 리더가 보는 분석 화면이라 메뉴는 '대시보드' 하나로 합치고, 안에서 탭 두 개(QA 대응 /dashboard,
   트리아지 품질 /triage)로 나눈다. 주소를 그대로 둬 북마크와 권한 표(auth.LEADER_ONLY)가 바뀌지 않는다. 재오픈률은 도넛, 일자별 유입은
   세로 막대로 그리고(_charts.html), 모두 CSS 만 써서 외부 파일 없이 사내망에서도 같게 보인다. 단계별 건수는 카드에 한 번만 적는다 — 막대와
   카드에 같은 건수가 두 번 나와 화면만 길었다. 트리아지 품질의 읽는 법과 분포는 접어 두되 지표는 빼지 않는다.
18. 검토 화면에서 목표 스프린트(sprint.py)를 고른다. 기본값은 리포트를 받은 날과 우선순위로 정한 규칙의 업데이트이고,
   선택지는 지금 진행 중인 업데이트부터 6주다. 대시보드는 고른 스프린트(기본: 지금 진행 중)의 목표 이슈 완료 현황을 보인다.
   스프린트 표식은 마일스톤 티켓에서 읽으므로 마일스톤이 없는 티켓은 세지 않는다.
19. 망 접속 모드(cli --lan, auth.py)에서는 로그인하지 않은 요청을 로그인 화면으로 보낸다. 이 PC 자신(127.0.0.1)에서 온 요청은
   지금처럼 받는다. 로그인 화면과 휴대폰 접속 화면(주소·QR)은 망 접속 모드에서만 있다. 받는 주소 목록과 다른 사이트 요청 차단은
   그대로라, 휴대폰은 이 PC 의 와이파이 주소로만 들어온다.
20. 메뉴는 홈·내 업무·리포트·대시보드 네 개다(2026-11-26 검토자 요청, 트리아지 품질은 대시보드의 탭 — 설계 의도 17, 문서/서비스_설계.md §11).
   홈은 QA 업무 현황만(현재 마일스톤·이번 스프린트·QA Review 이슈와 담당자), 내 업무는 지금 처리할 일(내 QA Review·
   회귀 테스트, 검토 대기·실패 리포트 — 버튼이 그 처리 칸으로 데려간다)과 내가 넘긴 이슈다. 예전 QA 보드(/qa)는
   홈으로 넘긴다. [새 리포트]는 메뉴가 아니라 메뉴 맨 앞의 버튼이고, 화면(/new)은 내 업무의 오른쪽 패널이다(설계 의도 9).
21. 사람별 로그인(auth 설계 의도 5)이면 요청마다 로그인한 사람을 확인해 이 PC 에서도 로그인을 받는다. 내 업무의 "나"와 긴급 사인
   확인은 로그인한 사람의 BTS 계정이고, 등록·QA 동작에는 누른 사람의 이름을 남긴다(배정 기록 by, QA 동작 기록 actor, BTS 코멘트
   "(실행: 이름)"). BTS 에 쓰는 토큰은 서비스 공용이라 BTS 화면에는 공용 계정으로 보인다 — 누가 했는지는 이 기록으로 안다.
   메뉴·동작을 역할(리더·실무자)로 나누는 것은 다음 단계다.
22. 역할(auth 설계 의도 6): 리더만 대시보드·트리아지 품질을 열고(실무자에게는 메뉴에서 숨기고, 주소로 와도 "권한이 없습니다"),
   내 업무에서 QA팀 구성원을 골라 그 사람의 일을 보고(?who=), 긴급 사인·담당 바꾸기를 한다. 담당 바꾸기의 사람은 동기화로 읽은
   BTS 구성원 표에서만 받는다(화면 입력은 신뢰 경계). 사람별 로그인이 아니면 역할이 없어 예전처럼 모두 열린다.
23. 내 업무의 지금 처리할 일은 할 일 종류별 탭(?tab=, MINE_TABS)으로 나누고 첫 탭은 전체다(2026-12-11 검토자 요청). 줄마다
   <details> 로 접어 두고 펼치면 요약(무슨 일인지) → 네 칸(어떻게 판단했는지) → 원문 앞부분(근거) → BTS 링크 순서로 보여, 상세 화면에
   가기 전에 판단하게 한다. 사람이 확정하기 전 네 칸에는 "모델 작성 · 확인 전"을 붙인다(요약은 원문 제목이라 붙이지 않는다). 처리 버튼은 접힌 줄에서는 오른쪽 끝, 펼치면 내용
   맨 아래에 하나만 보인다 — 다 읽은 뒤 윗줄로 되돌아가지 않게 한다(2026-12-24). 초록으로 채운 버튼은 사인이 필요하거나 우선순위가
   Critical 인 건뿐이다(모델이 제안한 Critical 과 실패한 Critical 포함) — 모두 채우면 무엇이 급한지 드러나지 않는다. 모두 자바스크립트 없이 동작하고, 모르는 tab 값은 전체로 간다.
24. 리포트 목록의 상태는 두 가지다. 등록 전은 이 서비스의 처리 단계(flow.STATES: 접수·트리아지 중·검토 대기·폐기·실패 —
   BTS 에 아직 티켓이 없어 BTS 상태로 말할 수 없다), 등록한 뒤에는 동기화로 읽은 BTS 상태(QA Review 등 다섯 단계)를 보인다.
   '등록 완료'에서 멈춰 보여 티켓이 지금 어디 있는지 알 수 없던 문제(2026-12-11 검토자 지적)를 고친 것이다. 거르기도 두 줄이다.
   한 리포트에는 둘 중 하나만 뜻이 있어 목록에서는 '상태' 한 칸에 보인다(설계 의도 36). 검색(?q=)은 제목·티켓 번호의 일부나 리포트 번호로
   찾고, 거르기·정렬·페이지를 옮겨도 남는다. 거르기 옆의 건수도 찾은 것만 센다. 숫자만 넣으면 그 숫자가 든 티켓 번호도 함께 나오므로,
   리포트 하나만 보려면 #12 처럼 넣는다.
25. 내가 넘긴 이슈는 "지금 처리할 일" 위에 한 줄로 접어 둔다. 넘긴 뒤 어떻게 되고 있는지가 가장 궁금한데 아래에 두면 할 일이 많을 때
   한참 내려가야 한다(2026-12-24). 접힌 줄에 개발 대응·보류·기준 초과·오늘 바뀜 건수를 적어 펼치지 않고도 알게 하고, 펼치면
   다른 목록처럼 한 건이 한 줄이다. 줄을 누르면 날짜가 있는 진행 과정(sync.steps)과 목표 업데이트·이월 횟수가 나온다.
26. 화면 틀은 확장 레일(왼쪽 메뉴, 1440px 이상이면 이름까지 펼침, 좁은 화면은 아래 메뉴 줄) + 내 업무 푸시 드로어다(2026-12-11 검토자
   승인). 내 업무에서 처리 버튼을 누르면 상세 화면으로 가지 않고 ?open=번호 로 오른쪽 처리 패널이 목록 옆에 열린다. 패널의 폼은
   상세 화면과 같은 부품(_review_form·_qa_forms·_failed_box, 값은 work_ctx)이고 보내는 곳·서버 검사도 같아서, 사람 확인 단계와
   모델 입력(paste.from_form 검사)이 그대로다. 폼은 back(돌아갈 내 업무 주소)을 함께 보내고, 서버는 /mine 으로 시작하는 주소만
   받는다(화면 입력은 신뢰 경계 — 열린 리다이렉트 방지). 끝나면 back?next=1 로 돌아가 그 탭의 첫 건(방금 처리한 건은 빠졌으니
   다음 건)을 열고, 오류면 패널에 오류와 쓴 값을 다시 그린다. 레일의 내 업무 배지는 지금 처리할 일 수(todo_count)다.
   무엇을 끝냈는지는 그 위에 알린다(설계 의도 42).
   스크립트 없이 주소와 CSS 만으로 동작한다(HTMX 미사용 결정 유지). 팝업(모달)은 주소가 남지 않고 휴대폰에서 다루기 어려워 쓰지 않았다.
   패널을 연 동안에는 자동 새로 고침을 끄고(쓰던 코멘트·8칸 보호), 되돌린 건의 사람이 고른 팀·담당자는 상세 화면과 같이 보인다(saved_choice).
27. 기다림 표시(2026-12-11 검토자 승인): 트리아지 중은 위쪽 흐르는 막대 + 접수 뒤 지난 초(모델 응답 시간은 미리 알 수 없어 퍼센트는
   보이지 않는다 — 없는 진행률을 지어내지 않기), 보내기 버튼은 누르면 스피너와 함께 잠가 두 번 눌러 BTS 티켓이 두 번 생기는 일을
   화면에서 먼저 막고(서버의 상태 검사는 그대로), BTS 동기화 중에는 연결 표시의 점이 깜빡인다. 모두 CSS 와 작은 스크립트 하나
   (base.html)이고 스크립트가 없어도 제출은 그대로 된다. 동작 줄이기(prefers-reduced-motion)를 켠 사람에게는 움직이지 않는다.
28. 길 찾기 보조(2026-12-11 검토자 승인): 상세 화면은 네 곳(리포트·홈·내 업무·새 리포트)에서 들어오므로 맨 위에 "리포트 › #번호 제목"
   브레드크럼을 둔다. BTS 상태 이름에는 뜻을 브라우저 기본 툴팁(abbr title)으로 단다(_status.html). 툴팁은 보조
   설명이라 휴대폰에서 안 보여도 되고, 업무에 꼭 필요한 뜻(대시보드 흐름·내 업무 단계)은 화면에 글로 적혀 있다.
29. 계정 없이 둘러보는 중(계정 파일 없음, 이 PC 만)에는 머리줄에 [계정 만들기]를 둔다(2026-12-11 검토자 승인). 누르면 cli 가 이 서버를
   멈추고 같은 주소에 첫 실행 마법사를 다시 띄운다(cli 설계 의도 9) — 프로그램을 다시 실행하지 않아도 시작 화면으로 돌아간다.
   트리아지 중인 건은 그대로 이어진다(작업자를 넘겨 씀). BTS 동기화가 도는 중이면 거절하고, 아니면 동기화 잠금을 쥔 채 멈춘다 —
   멈추는 서버의 동기화와 다음 서버의 동기화가 BTS 에 함께 쓰지 않게(배정·이월 코멘트).
30. 현재 마일스톤의 진행 상황은 머리 바로 아래 한 줄(.ms-strip)로 붙여 스크롤해도 보이게 한다. 홈에는 같은 숫자의 마일스톤 카드가 있어
   넣지 않는다. 값은 홈 카드와 같은 metrics.milestone_summary 이고, 어느 마일스톤인지는 sync 설계 의도 9 의 규칙이다.
31. 목록에서 내가 담당한 이슈는 바탕색·왼쪽 선과 [내 담당]으로 알린다. 이름을 한 줄씩 읽어 찾지 않게 하려는 것이고, 색만으로 구분하지
   않게 글자를 함께 둔다. 개발이 끝나 내 회귀 테스트로 돌아온 건은 BTS 담당자가 개발자라 이름 뒤에 [내 차례]를 붙인다(my_turn).
32. 홈·내 업무·리포트의 이슈 목록은 칸 이름을 누르면 정렬된다(?sort=칸, 내림차순은 앞에 -). 누를 때마다 첫 방향 → 반대 → 기본 순서로 돌고, 값은 주소에
   남아 새로 고침·처리 뒤에도 이어진다. 정렬은 서버가 전체 줄로 한다(ordered) — 한 페이지 안에서만 바뀌면 급한 이슈를 놓친다.
33. 지워지거나 되돌릴 수 없을 때만 되묻는다. 어느 화면에서든 [지금 동기화]·메뉴를 누를 수 있어 쓰던 코멘트가 사라질 수 있기 때문이다.
   묻는 곳은 넷이다: 폼에 쓰던 내용이 있는데 다른 곳으로 갈 때(base.html 의 스크립트), 코멘트 없이 한 번에 끝나는 [사인 후 개발 전달]·
   [회귀 테스트 통과], [폐기], 확정한 8칸을 지우는 다시 시도. 자주 물으면 읽지 않고 누르게 되므로 사유를 적어야 하는 동작에는 묻지 않는다.
   묻는 창은 base.html 의 dialog 하나이고 문장은 버튼의 data-ask 에 적는다. 처음 초점은 [취소]에 있고, 취소하면 보내기를 막은 채로 끝나 보내기
   잠금(설계 의도 27)도 시작되지 않는다. 새로 고침과 창 닫기는 브라우저가 정한 창으로만 물을 수 있다.
   검토 폼은 요약 칸에서 Enter 를 눌러도 등록되지 않는다.
34. 우선순위는 화살표가 위로 많을수록 급한 아이콘과 글자로 보인다(PRIO). 모양과 글자가 있어 색을 구분하지 못해도 읽히고, 모델이 채운 뒤
   사람이 확인하기 전 값은 흐리게·점선 밑줄로 그려 확정한 값과 섞이지 않게 한다.
35. 진행 막대는 칸 안에 한글 단계 이름과 건수를 적는다(STATUS_STEP, _charts.html stack). 색과 범례만으로는 무엇이 몇 건인지 맞춰 봐야
   했다. 0건인 단계도 자리를 지켜 순서가 바뀌지 않는다. 다른 화면과 안내 문장도 한글 이름을 먼저 쓴다(contracts 설계 의도 11).
36. 이슈 목록은 네 화면(홈·내 업무·리포트·대시보드)이 같은 칸 이름·순서·모양을 쓴다. 칸은 COLS, 화면마다 보일 칸은 LISTS 가 정하고
   그리는 부품은 _status.html 하나다. 화면마다 따로 그리다 보니 같은 정보가 다른 이름과 자리에 있었다. 모두 같은 값인 칸은 뺀다
   (홈의 상태, 내 업무의 담당자).
37. 이슈 목록은 한 페이지에 config.PAGE_SIZE 줄이고 아래에 번호를 둔다(?page=, 내가 넘긴 이슈는 ?handed=). 3,000건을 한 화면에 그리면
   3MB 가 넘었다. 걸러 정렬한 다음에 나누고, 처리 뒤에는 보던 페이지로 돌아온다. shortcut: 이슈를 모두 읽은 뒤 자르므로 여는 시간은 건수를
   따라 는다(3,000건에서 1초 남짓). 더 늘면 DB 에서 나눠 읽는다.
38. 접고 펴기는 모두 서랍처럼 밀려 나온다(2026-12-24 검토자 선택, base.html). 오른쪽 패널은 옆에서, 접힌 줄은 위에서 나오고 닫으면 반대로
   들어가, 무엇이 어디서 나왔는지 눈으로 이어진다. 자주 여는 화면이라 0.5초를 넘기지 않는다. 오류로 다시 그린 패널은 움직이지 않는다
   (새로 연 것이 아니다). CSS 만으로 움직이고, 닫을 때만 base.html 의 스크립트가 들어가는 움직임을 보인 뒤 옮겨 간다.
39. 검토 시간 시계(_review_form.html)는 review_idle_sec 를 넘길 때만 붙는다. 넘기는 곳은 절약 시간 실측(timing.py)뿐이다. 넘기지 않으면
   화면이 보낸 값도 버린다. 시계는 탭이 보이고 마지막 입력에서 그 초가 지나지 않은 동안만 더한다. 화면은 늘 그 건의 누적을 보내고
   서버는 덮어쓴다(review 설계 의도 16). 입력 오류로 다시 그릴 때는 받은 값을 돌려주고, 등록에 실패하면 저장한 값에서 잇는다. 새로 고침이나
   탭을 닫은 경우를 위해 브라우저에도 남기되, 두 값은 더하지 않고 셀 때마다 큰 쪽을 쓴다. 이름에 DB 고유값·번호·마지막 변경 시각을 넣어 다른 DB 나
   [다시 시도] 앞의 시간이 섞이지 않는다. 버튼을 누르는 순간 값을 정한다. [폐기]의 되묻는 창보다 먼저이고 창의 버튼은
   검토 폼 밖에 있어, 폐기를 확정하면 창에 머문 시간이 들어가지 않는다(취소하면 계속 검토한 것으로 보고 센다). 0.5초 만에 버린 글이 빈 값이 되지 않게 가장 작은 값은 1초다.
40. 작업자가 AI 모델을 기다리는 동안(worker 설계 의도 12) 모든 화면 위에 안내를 붙인다. 화면은 Ollama 에 묻지 않고 작업자가 마지막으로 본
   상태(worker.model)만 읽는다. 작업자를 켜지 않는 측정 화면(timing.py)은 상태가 없어 안내도 없다. [모델 받기]는 서버를 켠 PC 에서만
   나오고, 사람별 로그인이면 그 PC 의 리더만 누른다(may_pull). 몇 GB 를 받는 일이라 다른 기기에서 시작하지 못하게 했다. 버튼만 숨기면
   주소로 보낼 수 있어 서버도 404 로 막고, 받기에 실패한 이유는 이 PC 의 정보가 섞일 수 있어 누를 수 있는 사람에게만 보인다.
   모델이 이미 있으면 옛 화면에 남은 버튼을 눌러도 받지 않는다. 같은 이름의 새 판이 나와 있으면 판정한 모델이 바뀌기 때문이다.
41. 검토 폼의 입력 오류는 칸에서 바로 보인다. 위쪽 글로만 알리면 어느 칸인지 찾느라 막혔다(2.2.0-D 의 98번째 글). 빈 칸은 브라우저의
   required 가 보내기 전에 막는다. 스크립트로 막지 않으므로 보내기 잠금(설계 의도 27)과 시계(39)가 시작되지 않는다. 모듈·허용 값·공백처럼
   서버만 아는 오류는 422 로 다시 그리면서 "[칸 이름] 할 일"의 이름을 보고 그 칸을 붉게 표시하고 할 일을 칸 아래에 적는다. 접힌 배정·일정
   칸에는 required 를 붙이지 않고(가려진 칸으로는 옮겨 가지 못해 버튼이 먹통처럼 보인다), 오류가 있으면 펴서 보인다.
42. 등록·폐기·QA 동작·검토로 되돌리기·다시 시도를 마치면 무엇이 끝났는지 알린다(_done.html). 내 업무의 처리 패널은 끝나자마자 다음 건을 열어,
   방금 한 일이 됐는지 알 수 없었고 BTS 등록에 실패해도 지나치기 쉬웠다. 주소에는 동작 이름과 번호(?done=, ?on=)만 받고 문장은 저장된 값으로
   만든다. 저장된 상태가 그 동작과 맞지 않으면 보이지 않는다(되돌리기와 다시 시도는 지금 상태만 보므로 주소를 고치면 보일 수 있다). 한 번
   보이면 주소에서 지우고, 안내가 있는 화면은 1초마다 다시 읽지 않는다(읽기 전에 사라진다). 상세 화면의 트리아지 중·실패와, 실패한 건이 그대로
   다시 열린 패널에는 같은 내용이 이미 크게 보여 붙이지 않는다. QA 동작 뒤 담당자는 다시 읽지 못하면 앞서 읽은 값이라 "BTS에서 읽은"이라고 적는다.
"""

import re
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from markupsafe import Markup
import segno
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from triage_eval.config import SERVICE
from triage_eval.contracts import ENUMS, FIELDS, MODULES, NO_MODULE, split_modules
from triage_eval.ticket import MISSING
from triage_service import assign, auth, config, flow, metrics, qa, review, sync
from triage_service import sprint as sprint_mod   # 대시보드의 sprint 매개변수와 이름이 겹치지 않게
from triage_service.bts import make_tracker, settings
from triage_service.contracts import REPORTERS, STATUS_STEP, STATUSES, TRACKS, Member, status_name
from triage_service import intake
from triage_service.intake import reception
from triage_service.intake import settings as intake_settings
from triage_service.intake.paste import InputError
from triage_service.store import Store
from triage_service.worker import DOWNLOAD, Worker

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.globals.update(URGENT=assign.URGENT, APP_NAME=config.APP_NAME, APP_NAME_EN=config.APP_NAME_EN, TITLE_MAX=config.TITLE_MAX, BODY_MAX=config.BODY_MAX, split_modules=split_modules, FIELDS=FIELDS, MISSING=MISSING, ENUMS=ENUMS, MODULES=MODULES, NO_MODULE=NO_MODULE, TRACKS=TRACKS, REPORTERS=REPORTERS,
                             STATES=flow.STATES, PENDING=flow.PENDING, REVIEW=flow.REVIEW, FAILED=flow.FAILED, REGISTERED=flow.REGISTERED, STATUSES=STATUSES,
                             STATUS_TONES={"QA Review": "info", "In Dev": "warn", "Resolve": "violet", "Check": "muted", "Closed": "ok"},   # BTS 상태 색(base.html 토큰)
                             STATUS_HELP={"QA Review": "QA 재현 확인 필요", "In Dev": "개발 대응 중", "Resolve": "수정 완료 — 회귀 테스트 필요",
                                          "Check": "보류 — 사유 코멘트 필수", "Closed": "완료"},   # 상태 이름 툴팁(설계 의도 28)
                             STATUS_STEP=STATUS_STEP, status_name=status_name,   # 화면에 먼저 보이는 상태 이름(설계 의도 35)
                             PRIO={"Critical": ("M3 8l5-5 5 5M3 13l5-5 5 5", "bad", "진행 차단이나 데이터·매출 피해, 바로 수정"),   # 우선순위 아이콘·색·뜻(판정 기준서 §4, 설계 의도 34)
                                   "Major": ("M3 10.5l5-5 5 5", "warn", "핵심 기능에 큰 지장, 다음 정기 업데이트 전 수정"),
                                   "Minor": ("M3 6h10M3 10h10", "info", "부가 기능이나 사용 불편, 여유 있을 때 수정"),
                                   "Trivial": ("M3 5.5l5 5 5-5", "muted", "플레이에 지장 없음"),
                                   "판단보류": ("M5.5 6a2.5 2.5 0 1 1 3.7 2.2C8.3 8.7 8 9.2 8 10M8 13v.01", "muted", "우선순위를 정할 정보가 부족"),
                                   "해당 없음": ("M4 8h8", "muted", "결함이 아님")},
                             REFRESH=config.STATUS_REFRESH_SEC, MODEL_CHECK=config.MODEL_CHECK_SEC, model_name=SERVICE["model"], PORT=config.PORT, BOTTLENECK_DAYS=config.BOTTLENECK_DAYS, AUTO_SYNC=config.AUTO_SYNC_MINUTES, ROLES=auth.ROLES, can=auth.can)


# 설계 의도 32 — 목록마다 고를 수 있는 정렬 칸 {이름: 줄 → 값}. 우선순위는 높은 쪽이 큰 값이다
PRIO_RANK = lambda p: -ENUMS["우선순위"].index(p) if p in ENUMS["우선순위"] else None
PRIO_OF = lambda r: ((r["final_fields"] or r["model_fields"] or {}) if r else {}).get("우선순위", "")
# 설계 의도 36 — 이슈 목록의 칸 {이름: (화면에 보이는 말, 처음 누를 때 정렬 방향)}. 칸 순서도 이 표가 정한다. LISTS 는 화면마다 보일 칸
COLS = {"prio": ("우선순위", "-"), "title": ("이슈", ""), "status": ("상태", ""), "assignee": ("담당자", ""), "milestone": ("마일스톤", ""),
        "days": ("머문 기간", "-"), "todo": ("할 일", "-"), "track": ("입력 종류", ""), "created": ("접수", "-"), "carry": ("이월", "-")}
LISTS = {"home": ("prio", "title", "assignee", "milestone", "days", "todo"),            # 상태는 모두 QA Review 라 뺀다
         "mine": ("prio", "title", "status", "milestone", "days"),                       # 담당자는 모두 나라 뺀다
         "handed": ("prio", "title", "status", "assignee", "milestone", "days"),
         "reports": ("prio", "title", "status", "assignee", "milestone", "track", "created"),
         "carry": ("prio", "title", "status", "assignee", "carry")}
STATUS_ORDER = (flow.RECEIVED, flow.TRIAGING, flow.REVIEW, flow.FAILED, flow.REGISTERED, *STATUSES, flow.DISCARDED)   # 상태 정렬: 이슈가 지나는 순서
STATUS_RANK = lambda s: STATUS_ORDER.index(s) if s in STATUS_ORDER else None
sort_keys = lambda name: {k: SORT[k] for k in LISTS[name]}
SORT = {**{k: lambda r, k=k: r.get(k) for k in COLS}, "prio": lambda r: PRIO_RANK(r["prio"]), "status": lambda r: STATUS_RANK(r.get("status") or r.get("state")),
        "todo": lambda r: r["urgent"], "created": lambda r: r["rid"]}
templates.env.globals.update(COLS=COLS, LISTS=LISTS)
SYNC_FROM = r"/|/mine|/new|/reports(?:/[0-9]+(?:/bts-status)?)?|/dashboard|/triage"   # 설계 의도 15 — [지금 동기화]가 끝나고 돌아갈 수 있는 화면
MINE_TABS = {"": "전체", "repro": "재현 필요", "retest": "회귀 테스트", "review": "AI 결과 검토", "failed": "실패"}   # 설계 의도 23


def ordered(rows: list, sort: str, keys: dict) -> tuple[list, str]:
    """설계 의도 32 — (정렬한 줄, 쓴 sort). sort 는 칸 이름이고 앞에 - 가 붙으면 내림차순이다. 모르는 값이면 받은 순서 그대로("").
    값이 없는 줄은 방향과 상관없이 맨 뒤에 둔다."""
    key = keys.get(sort.removeprefix("-"))
    if key is None:
        return rows, ""
    empty = [r for r in rows if key(r) in (None, "")]
    return sorted((r for r in rows if key(r) not in (None, "")), key=key, reverse=sort.startswith("-")) + empty, sort


def link(base: str, **q) -> str:
    """base 주소에 값이 있는 것만 붙인다."""
    q = urlencode({k: v for k, v in q.items() if v})
    return base + ("&" if "?" in base else "?") + q if q else base


def paged(rows: list, page: int, href: str, key: str = "page", to: str = "") -> tuple[list, dict]:
    """설계 의도 37 — (이 페이지의 줄, 페이지 번호 줄에 그릴 값). 없는 페이지를 부르면 가장 가까운 페이지다."""
    size = config.PAGE_SIZE
    pages = max(1, -(-len(rows) // size))
    page = min(max(page, 1), pages)
    start = (page - 1) * size
    return rows[start:start + size], {"page": page, "pages": pages, "total": len(rows), "first": start + 1, "last": min(start + size, len(rows)),
                                      "show": [n for n in range(1, pages + 1) if n in (1, pages) or abs(n - page) <= 2],
                                      "href": {n: link(href, **{key: n if n > 1 else ""}) + to for n in range(1, pages + 1)}}


def when(at: str) -> str:
    """접수 시각을 짧게 — 12/24 15:19, 다른 해면 연도까지. 전체 시각은 마우스를 올리면 뜬다."""
    d = datetime.fromisoformat(at)
    return f"{'' if d.year == date.today().year else f'{d.year}/'}{d.month}/{d.day} {d:%H:%M}"


templates.env.filters["when"] = when


def create_app(store: Store | None = None, worker: Worker | None = None, tracker=None,
               start_worker: bool = True, allowed_hosts=config.ALLOWED_HOSTS,
               sources: list | None = None, sources_off: dict | None = None, assign_rules: dict | None = None,
               login: auth.Login | None = None, lan_urls: list[tuple[str, str]] | None = None, setup_again=None,
               review_idle_sec: int | None = None) -> FastAPI:
    """assign_rules: 자동 배정 규칙(설정 [assign], 없으면 배정하지 않음). tracker 를 넘기지 않으면 설정 파일에서 둘 다 읽는다.
    login·lan_urls: 망 접속 모드(cli --lan)의 로그인과 휴대폰으로 열 수 있는 (주소, 종류) 목록 — 없으면 지금처럼 이 PC 만 받는다(설계 의도 19).
    setup_again: 계정 없이 둘러보는 중일 때 첫 실행 마법사로 돌아가게 하는 콜백(설계 의도 29, cli 가 넘긴다).
    review_idle_sec: 검토 시간을 재는 측정 서버에서만 넘긴다 — 마지막 입력 뒤 시계를 멈추는 초(설계 의도 39)."""
    store = store or Store(config.DB_PATH)
    worker = worker or Worker(store)
    if tracker is None:
        loaded = settings.load(config.mapping_path())
        tracker, assign_rules = make_tracker(loaded, store), loaded["assign"]
    if sources is None:
        loaded = intake_settings.load(config.sources_path(), config.mapping_path())
        sources, sources_off = intake.make_sources(loaded), loaded["off"]
    sources_off = sources_off or {}
    review_clock = {"key": f"clock-{store.instance}", "idle": review_idle_sec} if review_idle_sec else None   # 설계 의도 39

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if start_worker:
            worker.start()
        yield

    app = FastAPI(title=config.APP_NAME, lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(allowed_hosts))

    @app.middleware("http")
    async def same_origin_only(request: Request, call_next):   # 설계 의도 7
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            source = request.headers.get("origin") or request.headers.get("referer")
            if source and urlsplit(source).netloc != request.headers.get("host"):
                return PlainTextResponse("다른 사이트에서 보낸 요청은 받지 않습니다", status_code=403)
        return await call_next(request)

    @app.middleware("http")
    async def login_required(request: Request, call_next):   # 설계 의도 19·21
        user = login.valid(request.cookies.get(auth.COOKIE)) if login else None
        request.state.user = user
        here = request.client.host in ("127.0.0.1", "::1") and not login.users if login else True   # 사람별 로그인이면 이 PC 도 로그인
        if login and user is None and not here and request.url.path not in ("/login", "/logout"):
            return RedirectResponse("/login", status_code=303)
        return await call_next(request)

    people_teams = tuple(assign.teams(assign_rules)) if login and login.users and assign_rules else ()   # sync 설계 의도 16
    syncer = app.state.syncer = sync.Syncer(store, tracker, assign_rules["qa"] if assign_rules else "", people_teams)   # app.state: 시험이 뒤에서 도는 동기화를 기다릴 수 있게

    def page(request: Request, name: str, status_code: int = 200, **ctx) -> HTMLResponse:
        turn = [] if ctx.get("guest") else my_turn(request)
        here = request.url.remove_query_params(["done", "on"])   # 동기화하고 돌아왔을 때 끝낸 일 안내가 다시 뜨지 않게(설계 의도 42)
        return templates.TemplateResponse(request, name, {"now_ms": None if ctx.get("guest") else metrics.milestone_summary(store, sync.current(store.milestones())),   # 설계 의도 30
                                                          "bts": syncer.status(), "sync_result": syncer.last and syncer.last["result"],
                                                          "sync_back": here.path + ("?" + here.query if here.query else "") if request.method == "GET" else "", "lan": bool(lan_urls), "user": getattr(request.state, "user", None),
                                                          "todo_count": 0 if ctx.get("guest") else len(turn) + (n := counts())[flow.REVIEW] + n[flow.FAILED],   # 설계 의도 26
                                                          "me_name": "" if ctx.get("guest") or not syncer.me else syncer.me.name,
                                                          "my_name": "" if ctx.get("guest") or not (me := person(request)) else me.name, "my_keys": {t["key"] for t in turn},   # 설계 의도 31
                                                          "setup_again": bool(setup_again) and not ctx.get("guest"), "review_clock": review_clock,
                                                          "waiting": None if ctx.get("guest") or worker.model == "ready" else worker.model,   # 설계 의도 40
                                                          "download": DOWNLOAD, "may_pull": may_pull(request), **ctx}, status_code=status_code)

    def may_pull(request: Request) -> bool:
        """설계 의도 40 — 서버를 켠 PC 이고, 사람별 로그인이면 리더인가."""
        return request.client.host in ("127.0.0.1", "::1") and auth.can(request.state.user, "model")

    def my_turn(request: Request) -> list[dict]:
        """설계 의도 26·31 — 내 차례 티켓. 레일의 내 업무 배지 수와 표의 [내 차례] 표시에 쓴다. 읽어 둔 DB 값만 쓴다."""
        me = person(request) if assign_rules else None
        return sync.mine(sync.targets(store), store.tickets(), store.ticket_changes(), store.qa_log(), me)["mine"] if me else []

    def synced_page(request: Request, name: str, **ctx) -> HTMLResponse:
        """설계 의도 15 — 홈·내 업무·대시보드: 때가 됐으면 뒤에서 동기화하고 읽어 둔 값으로 바로 연다."""
        syncer.start()
        return page(request, name, auto_refresh=True, **ctx)

    def candidates(rec: dict, values: dict, suggested: str) -> dict:
        """설계 의도 16 — 검토 화면의 담당자 미리 보기. BTS 를 부르므로 검토 대기 건에서만, 실패해도 화면은 연다."""
        if rec["state"] != flow.REVIEW or not assign_rules or not suggested or values.get("처리") == assign.URGENT:
            return {}
        try:
            cands = assign.candidates(tracker, suggested)
        except Exception as e:
            return {"cands_error": str(e)}
        return {"cands": cands, "rule_member": assign.least_busy(cands, assign.recent(store.list(flow.REGISTERED)))}

    def detail_page(request: Request, rec: dict, values: dict, problems: list, status_code: int = 200,
                    team: str = assign.AUTO, repro: str = assign.AUTO, milestone: str | None = None,
                    member: str = assign.AUTO, sprint_: str | None = None, back: str = "", **ctx) -> HTMLResponse:
        c = work_ctx(request, rec, values, problems, team, repro, milestone, member, sprint_, **ctx)
        if back:   # 설계 의도 26 — 내 업무 처리 패널에서 보낸 것이면 오류도 패널에 다시 그린다(쓴 값 그대로)
            q = parse_qs(urlsplit(back).query)
            return mine_page(request, q.get("who", [""])[0], q.get("tab", [""])[0], rec["id"], drawer=c, status_code=status_code, sort=q.get("sort", [""])[0], menu="/mine")
        return page(request, "detail.html", status_code=status_code, judged=review.judged(rec["result"]), **c)

    def work_ctx(request: Request, rec: dict, values: dict, problems: list, team: str = assign.AUTO, repro: str = assign.AUTO,
                 milestone: str | None = None, member: str = assign.AUTO, sprint_: str | None = None, **ctx) -> dict:
        """상세 화면과 내 업무 처리 패널이 함께 쓰는 처리 칸의 값(검토 폼·QA 동작 폼, 설계 의도 26)."""
        repro_now = assign.cs_repro(values, repro)
        real = " / ".join(m for m in split_modules(values.get("모듈") or "") if m in MODULES)   # 허용 값 밖의 모듈은 체크박스가 없어 등록되지 않는다
        suggested = assign.suggest(assign_rules, {**values, "모듈": real}, repro_now)
        milestones = store.milestones()   # 설계 의도 13
        elapsed = int((datetime.now() - datetime.fromisoformat(rec["created_at"])).total_seconds()) if rec["state"] in flow.PENDING else None
        found = candidates(rec, values, suggested)
        return dict(rec=rec, values=values, problems=problems, elapsed=elapsed,
                    bad={m[1]: m[2] for p in problems if (m := re.match(r"\[(.+?)\] (.+)", p))},   # 설계 의도 41
                    lookup={**assign.table(assign_rules), "choice": assign.REPRO_CHOICES, "auto": assign.AUTO, "urgent": assign.URGENT, "none": NO_MODULE,
                            "first": review.shown_modules(rec), "start": suggested, "member": member, "counted": "cands" in found,
                            "people": {t: [[p.id, p.name] for p in ps] for t, ps in syncer.groups.items()}},   # 설계 의도 16
                    first_values={e["field"]: e["before"] for e in review.edits(rec, values)},   # 설계 의도 10
                    teams=assign.teams(assign_rules), team=team, AUTO=assign.AUTO, repro=repro, REPRO_CHOICES=assign.REPRO_CHOICES,
                    repro_default=assign.cs_repro(values), suggested=suggested, member=member,
                    urgent=qa.urgent(rec) and bool(assign_rules), **found,
                    allowed=qa.allowed, ACTIONS=qa.ACTIONS, members=reassignable(request, rec),
                    dev_team=assign.dev_team(assign_rules, rec["final_fields"] or {}),
                    qa_log=store.qa_log(rec["id"]).get(rec["id"], []),
                    open_milestones=[m for m in milestones if not m["released"]],
                    milestone=sync.current(milestones) if milestone is None else milestone,
                    sprints=sprint_mod.window(date.today()), sprint_label=sprint_mod.label,   # 설계 의도 18
                    sprint_=sprint_mod.default(date.fromisoformat(rec["created_at"][:10]), values.get("우선순위", ""),
                                           values.get("처리") == assign.URGENT) if sprint_ is None else sprint_, **ctx)

    def back_of(form, allowed: str = "/mine") -> str:
        """설계 의도 26 — 처리 뒤 돌아갈 곳. 화면 입력이라 정해 둔 화면 주소만 받는다(다른 사이트로 보내는 열린 리다이렉트를 막는다)."""
        v = _str(form, "back")
        return v if re.fullmatch(rf"(?:{allowed})(?:\?[^\\\r\n]*)?", v) else ""

    def get_or_404(rid: int) -> dict:
        rec = store.get(rid)
        if rec is None:
            raise HTTPException(404, "리포트가 없습니다")
        return rec

    def go(rid: int, back: str = "", done: str = "") -> RedirectResponse:   # 설계 의도 26·42 — 내 업무에서 처리했으면 그 탭의 다음 건을 연다
        return RedirectResponse(link(back, next=1, done=done, on=rid) + "#drawer" if back else link(f"/reports/{rid}", done=done), status_code=303)

    def finished(what: str, rid: int) -> dict | None:
        """설계 의도 42 — 방금 끝낸 일 안내의 값. 저장된 상태가 그 동작과 맞지 않으면 None."""
        rec = store.get(rid) if what else None
        if rec is None:
            return None
        last = store.qa_log(rid).get(rid, [None])[-1]
        true = {"register": rec["state"] == flow.REGISTERED or rec["failed_step"] == "등록", "qa": last and not last["error"],
                "discard": rec["state"] == flow.DISCARDED, "back": rec["state"] == flow.REVIEW, "retry": rec["state"] in flow.PENDING}
        return {"what": what, "rec": rec, "last": last} if true.get(what) else None

    def counts() -> dict:
        return {s: 0 for s in flow.STATES} | store.counts()

    def _str(form, key: str, default: str = "") -> str:
        v = form.get(key, default)
        return v if isinstance(v, str) else default

    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request):
        if not login:
            raise HTTPException(404)
        return page(request, "login.html", lan=False, bts=None, guest=True, named=bool(login.users))   # 로그인 전에는 메뉴·BTS 연결 상태(주소·오류 문구)를 보이지 않는다

    @app.post("/login")
    async def login_post(request: Request):   # 설계 의도 19 — 비밀번호 비교·실패 제한은 auth.Login
        if not login:
            raise HTTPException(404)
        form = await request.form()
        password, user_id = _str(form, "password"), _str(form, "id")
        ok = await run_in_threadpool(login.check, password, request.client.host, user_id.strip())   # scrypt(약 40ms)가 다른 요청을 막지 않게
        if not ok:
            error = "너무 많이 틀렸습니다. 1분 뒤에 다시 시도하세요" if ok is None else                 "이름 또는 비밀번호가 맞지 않습니다" if login.users else "비밀번호가 맞지 않습니다"
            return page(request, "login.html", status_code=429 if ok is None else 401, error=error, lan=False, bts=None, guest=True,
                        named=bool(login.users), user_id=user_id)
        done = RedirectResponse("/", status_code=303)
        done.set_cookie(auth.COOKIE, login.token(ok), max_age=config.LOGIN_HOURS * 3600, httponly=True, samesite="lax")
        return done

    @app.post("/logout")
    def logout():
        done = RedirectResponse("/login", status_code=303)
        done.delete_cookie(auth.COOKIE)
        return done

    @app.post("/model")
    async def pull_model(request: Request):   # 설계 의도 40 — 받기는 뒤에서 돌고 바로 보던 화면으로 돌아간다
        if not may_pull(request):
            raise HTTPException(404)
        back = back_of(await request.form(), SYNC_FROM)
        if worker.model == "missing":
            DOWNLOAD.start()
        return RedirectResponse(back or "/", status_code=303)

    @app.post("/setup/again", response_class=HTMLResponse)
    def back_to_setup(request: Request):   # 설계 의도 29
        if not setup_again or request.client.host not in ("127.0.0.1", "::1"):
            raise HTTPException(404)
        if not syncer.lock.acquire(blocking=False):   # 놓지 않는다 — 이 서버는 곧 멈춘다
            return page(request, "setup.html", status_code=409, step="busy", guest=True, error="BTS 동기화 중입니다 — 끝난 뒤 다시 누르세요.")
        setup_again()
        return page(request, "setup.html", step="again", guest=True)

    @app.get("/connect", response_class=HTMLResponse)
    def connect(request: Request):   # 설계 의도 19 — 휴대폰으로 열 주소와 QR 코드
        if not lan_urls:
            raise HTTPException(404)
        return page(request, "connect.html", urls=[(u, Markup(segno.make(u).svg_inline(scale=6)), kind) for u, kind in lan_urls], kinds=config.KINDS,
                    named=bool(login and login.users))

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request, milestone: str = "", sort: str = "", page_: int = Query(1, alias="page")):   # 설계 의도 8·13·32·37
        milestones = store.milestones()
        name = shown(milestones, milestone)
        ctx = {}
        if name:   # 설계 의도 20 — 홈은 QA 업무 현황만: 이번 스프린트(먼저)·마일스톤·QA Review 이슈(metrics 설계 의도 13)
            everything, this_sprint = store.tickets(), sprint_mod.current(date.today()).isoformat()
            rows, sort = ordered(metrics.qa_review(everything, sync.targets(store), store.ticket_changes(), sprint=this_sprint), sort, sort_keys("home"))
            base = link("/", milestone=milestone)
            rows, pager = paged(rows, page_, link(base, sort=sort), to="#review")
            ctx = {"summary": metrics.milestone_summary(store, name),
                   "sp": metrics.sprint(everything, this_sprint, store.carries()),
                   "review": rows, "pager": pager, "sort": sort, "base": base}
        return synced_page(request, "home.html", milestones=milestones, sprint_label=sprint_mod.label, **ctx)

    @app.get("/reports", response_class=HTMLResponse)
    def index(request: Request, state: str | None = None, bts: str = "", sort: str = "", page_: int = Query(1, alias="page"),
              find: str = Query("", alias="q")):   # 설계 의도 24·32·36·37
        if state is not None and state not in flow.STATES:
            state = None
        find = find.strip()
        everything = [r for r in store.list() if matches(r, find)]   # 거르기 옆의 건수도 찾은 것만 센다
        registered = [r for r in everything if r["state"] == flow.REGISTERED]
        bts_of = lambda r: (r["bts"] or {}).get("status", "")
        bts_counts = {s: sum(1 for r in registered if bts_of(r) == s) for s in STATUSES}
        if bts in STATUSES:
            state, rows, q = None, [r for r in registered if bts_of(r) == bts], {"bts": bts}
        else:
            bts, rows, q = "", [r for r in everything if state in (None, r["state"])], {"state": state} if state else {}
        milestones, base = {t["key"]: t["milestone"] for t in store.tickets()}, link("/reports", **q, q=find)
        rows, sort = ordered([line(r, milestones) for r in rows], sort, sort_keys("reports"))
        rows, pager = paged(rows, page_, link(base, sort=sort))
        return page(request, "list.html", reports=rows, pager=pager, state=state, bts_filter=bts, find=find, sort=sort, base=base,
                    counts={s: sum(1 for r in everything if r["state"] == s) for s in flow.STATES}, bts_counts=bts_counts,
                    keep=lambda **p: link("/reports", **p, q=find, sort=sort), clear=link("/reports", **q, sort=sort))

    def matches(r: dict, find: str) -> bool:
        """설계 의도 24 — 제목과 티켓 번호는 일부만 맞아도, 리포트 번호는 그 번호와 같을 때만(12 또는 #12) 찾은 것으로 본다."""
        find = find.casefold()
        return find in r["report"].title.casefold() or find in (r["ticket_key"] or "").casefold() or find.removeprefix("#") == str(r["id"])

    def line(r: dict, milestones: dict | None = None) -> dict:
        """설계 의도 36 — 리포트 한 건을 목록 한 줄로. 마일스톤은 BTS 에서 읽은 값, 아직 읽기 전이면 등록할 때 고른 값."""
        b = r["bts"] or {}
        return {"rid": r["id"], "key": r["ticket_key"] or "", "url": r["ticket_url"], "title": r["report"].title, "state": r["state"],
                "status": b.get("status", ""), "assignee": b.get("assignee", ""), "track": TRACKS[r["report"].track], "created": r["created_at"],
                "milestone": (milestones or {}).get(r["ticket_key"], "") if b else (r["assignment"] or {}).get("milestone", ""),
                "prio": PRIO_OF(r), "draft": not r["final_fields"]}

    def new_page(request: Request, form: dict, status_code: int = 200, error=None, notice=None, existing=None):
        on = sorted({s.name for s in sources})
        return mine_page(request, "", "", status_code=status_code, menu="/mine",   # 내 업무 오른쪽 패널에 그린다(메뉴도 내 업무)
                         new=dict(form=form, error=error, notice=notice, existing=existing, sources_on=on, sources_off=sources_off))

    @app.get("/qa")
    def qa_board():   # 설계 의도 20 — QA 보드는 홈(QA Review)과 내 업무로 나눠 옮겼다. 예전 링크는 홈으로
        return RedirectResponse("/", status_code=303)

    @app.get("/mine", response_class=HTMLResponse)
    def mine(request: Request, who: str = "", tab: str = "", open: int = 0, next: int = 0, sort: str = "", page: int = 0, handed: int = 0,
             done: str = "", on: int = 0):   # 설계 의도 20·22·23·26·32·37·42
        return mine_page(request, who, tab, open, bool(next), sort=sort, page_=page, handed_=handed, done=finished(done, on))

    def mine_page(request: Request, who: str, tab: str, open_: int = 0, next_: bool = False, drawer: dict | None = None,
                  status_code: int = 200, new: dict | None = None, sort: str = "", page_: int = 0, handed_: int = 0, **extra) -> HTMLResponse:
        """sync 설계 의도 13 — 화면은 읽어 둔 값만 보여 준다. open_ 이 있으면 그 건의 처리 패널(푸시 드로어)을, next_ 면 지금 탭의
        첫 건을 연다(방금 처리한 건은 목록에서 빠지므로 그다음 건이 된다, 설계 의도 26)."""
        tickets, records = store.tickets(), sync.targets(store)
        people = syncer.groups.get(assign_rules["qa"], []) if assign_rules and auth.can(user_of(request), "team") else []
        me = next((p for p in people if p.id == who), None) or person(request)   # 리더는 팀원을 골라 본다(설계 의도 22)
        m = me and sync.mine(records, tickets, store.ticket_changes(), store.qa_log(), me)
        tab = tab if tab in MINE_TABS else ""
        review, failed = store.list(flow.REVIEW), store.list(flow.FAILED)
        recs, at = {r["id"]: r for r in records}, datetime.now().astimezone()
        todo = sorted((dict(r, kind="retest" if r["action"] == "retest" else "repro", prio=PRIO_OF(recs.get(r["rid"]))) for r in (m["mine"] if m else [])),
                      key=lambda r: r["kind"] == "retest")   # 재현 확인·사인 먼저, 그 안은 오래 머문 순 그대로
        todo += [{**line(r), "kind": k, "rec": r, "note": r["error"], "days": round(metrics.stay_days([], r["state"], r["updated_at"], at), 1)}
                 for k, rs in (("review", review), ("failed", failed)) for r in rs]
        counts_ = {k: sum(1 for r in todo if k in ("", r["kind"])) for k in MINE_TABS}
        rows, sort = ordered([r for r in todo if tab in ("", r["kind"])], sort, sort_keys("mine"))
        viewing = me.id if me else ""
        base = link("/mine", tab=tab, who=who if people else "")
        if next_ and not open_:   # 보던 페이지부터 찾고, 없으면 앞쪽에서 찾는다
            start = max(page_ - 1, 0) * config.PAGE_SIZE
            if open_ := next((r["rid"] for r in rows[start:] + rows[:start] if r["rid"]), 0):
                page_ = 0
        page_ = page_ or next((i // config.PAGE_SIZE + 1 for i, r in enumerate(rows) if open_ and r["rid"] == open_), 1)   # 연 건이 있는 페이지
        rows, pager = paged(rows, page_, link(base, sort=sort), to="#todo")
        back = link(base, sort=sort, page=pager["page"] if pager["page"] > 1 else "")
        carries = store.carries()
        handed, handed_pager = paged([dict(r, prio=PRIO_OF(recs.get(r["rid"])), carry=len(carries.get(r["key"], []))) for r in (m["handed"] if m else [])],
                                     handed_, back, key="handed", to="#handed")
        handed_pager["href"][1] = link(back, handed=1) + "#handed"   # 첫 페이지로 돌아가도 펼친 채로
        own = person(request)
        other = bool(people and me and own and me.id != own.id)   # 리더가 팀원의 일을 보는 중
        if drawer is None and open_ and (rec := store.get(open_)):
            drawer = work_ctx(request, rec, rec["final_fields"] or rec["model_fields"] or {}, [], **saved_choice(rec))
        ctx = dict(drawer or {}, m=m, rules=bool(assign_rules), synced=syncer.last is not None, me_error=syncer.me_error,
                   rows=rows, pager=pager, handed=handed, handed_pager=handed_pager, handed_open=bool(handed_), sprint_label=sprint_mod.label, counts=counts_, sort=sort, base=base, people=people, viewing=viewing, tab=tab, tabs=MINE_TABS,
                   recs=recs, drawer=bool(drawer or new), open=open_ if drawer else 0, back=back, other=other, new=bool(new), **(new or {}), **extra)
        if status_code != 200 or drawer or new or extra.get("done"):   # 패널을 열었거나 안내가 있으면 자동 새로 고침을 끈다 — 쓰던 코멘트·8칸이 지워지지 않게
            return page(request, "mine.html", status_code=status_code, **ctx)
        return synced_page(request, "mine.html", **ctx)

    @app.post("/qa/sync")
    async def qa_sync(request: Request):   # 결과는 모든 화면의 연결 표시가 보인다(syncer.last)
        back = back_of(await request.form(), SYNC_FROM)
        await run_in_threadpool(syncer.now)
        return RedirectResponse(back or "/", status_code=303)

    def reassignable(request: Request, rec: dict) -> list:
        """설계 의도 22 — 담당 바꾸기 후보: 리더에게만, 그 이슈의 지금 담당 팀 그룹 구성원(팀은 그대로 두므로 다른 팀 사람에게 주면
        BTS 팀 표식과 회귀 실패 때 돌려줄 팀이 어긋난다)."""
        if not auth.can(user_of(request), "reassign"):
            return []
        return sorted(syncer.groups.get(qa.team_now(rec, store.qa_log(rec["id"]).get(rec["id"], [])), []), key=lambda p: p.name)

    def user_of(request: Request):
        return getattr(request.state, "user", None)

    def forbidden(request: Request, what: str) -> HTMLResponse:
        """설계 의도 22 — 역할로 막힌 화면·동작."""
        return page(request, "forbidden.html", status_code=403, what=auth.LEADER_ONLY[what])

    def person(request: Request):
        """설계 의도 21 — 내 업무의 "나". 사람별 로그인이면 로그인한 사람의 BTS 계정, 아니면 BTS 토큰 주인(sync 설계 의도 13·16)."""
        user = getattr(request.state, "user", None)
        if not (login and login.users and user):
            return syncer.me
        return syncer.people.get(user.bts) or Member(user.bts, user.name)

    def actor(request: Request) -> tuple[str, str]:
        """설계 의도 21 — (BTS 계정, 이름) 누른 사람. 사람별 로그인이 아니면 ("", "") — 예전처럼 토큰 주인으로 본다."""
        user = getattr(request.state, "user", None)
        return (user.bts, user.name) if login and login.users and user else ("", "")

    def shown(milestones: list[dict], wanted: str) -> str:
        """설계 의도 13·14 — 고른 마일스톤, 없으면 현재, 모두 출시했으면 마지막 마일스톤."""
        if wanted in {m["name"] for m in milestones}:
            return wanted
        return sync.current(milestones) or (milestones[-1]["name"] if milestones else "")

    @app.get("/dashboard", response_class=HTMLResponse)
    def dashboard(request: Request, milestone: str = "", sprint: str = "", page_: int = Query(1, alias="page")):   # 설계 의도 14·17·18·37 — QA팀 대응 현황
        if not auth.can(user_of(request), "/dashboard"):   # 설계 의도 22
            return forbidden(request, "/dashboard")
        milestones = store.milestones()
        name = shown(milestones, milestone)
        sprints, now_ = sprint_mod.window(date.today(), before=2, after=3), sprint_mod.current(date.today()).isoformat()
        chosen = sprint if sprint in sprints else now_
        ctx = {}
        if name:
            tickets, changes = store.tickets(name), store.ticket_changes()
            everything = store.tickets()
            ctx = {"ms": metrics.milestone_summary(store, name), "q": metrics.qa(tickets, changes), "r": metrics.response(tickets, changes),
                   "sp": metrics.sprint(everything, chosen, store.carries())}
            recs = {r["ticket_key"]: r for r in sync.targets(store)}
            repeat = [dict(t, carry=t["n"], rid=(r := recs.get(t["key"])) and r["id"], prio=PRIO_OF(r)) for t in ctx["sp"]["repeat"]]
            ctx["repeat"], ctx["pager"] = paged(repeat, page_, link("/dashboard", milestone=milestone, sprint=sprint if sprint == chosen else ""), to="#carry")
        return synced_page(request, "dashboard.html", milestones=milestones, milestone=name, sprints=sprints, sprint=chosen, sprint_now=now_,
                           sprint_label=sprint_mod.label, **ctx)

    @app.get("/triage", response_class=HTMLResponse)
    def triage_quality(request: Request, period: str = "30"):   # 설계 의도 17 — BTS 를 읽지 않는 화면이라 자동 동기화하지 않는다
        if not auth.can(user_of(request), "/triage"):   # 설계 의도 22
            return forbidden(request, "/triage")
        return page(request, "triage.html", m=metrics.compute(store.list(), store.history(), period))

    @app.get("/new", response_class=HTMLResponse)
    def new(request: Request):   # 설계 의도 9
        return new_page(request, {"track": "A"})

    @app.post("/fetch")
    async def fetch(request: Request):
        form = await request.form()
        said = _str(form, "link").strip()   # 채팅 입력 한 칸 — 링크 또는 리포트 내용(설계 의도 9)
        try:
            prefill, notice = await run_in_threadpool(reception.from_message, sources, store, said)
        except reception.Duplicate as e:
            return await run_in_threadpool(new_page, request, {"track": "A", "said": said}, 409, error=str(e), existing=e.existing)
        except InputError as e:
            return await run_in_threadpool(new_page, request, {"track": "A"}, 422, error=str(e))
        except intake.IntakeError as e:
            return await run_in_threadpool(new_page, request, {"track": "A", "said": said}, 422, error=f"가져오지 못했습니다: {e}")
        return await run_in_threadpool(new_page, request, prefill, notice=notice)   # 설계 의도 6 — 내 업무 전체를 그린다

    @app.post("/reports")
    async def create(request: Request):
        form = dict(await request.form())
        try:
            report = reception.accept(sources, store, form)
        except reception.Duplicate as e:
            return await run_in_threadpool(new_page, request, form, 409, error=str(e), existing=e.existing)
        except (InputError, intake.IntakeError) as e:
            return await run_in_threadpool(new_page, request, form, 422, error=str(e))
        rid = store.add(report)
        worker.submit(rid)
        return go(rid)

    @app.get("/reports/{rid}", response_class=HTMLResponse)
    def detail(request: Request, rid: int, done: str = ""):
        rec = get_or_404(rid)
        return detail_page(request, rec, rec["final_fields"] or rec["model_fields"] or {}, [], done=finished(done, rid), **saved_choice(rec))

    def saved_choice(rec: dict) -> dict:
        """등록 실패 후 검토로 되돌린 건은 사람이 고른 팀과 담당자를 그대로 보인다 (review 설계 의도 7) — 상세 화면과 처리 패널이 같이 쓴다."""
        a = rec["assignment"] or {}
        who = (a.get("member") or {}).get("id")
        return {"team": a["team"] if a and a["team"] != a["suggested"] else assign.AUTO,
                "member": who if who and who != a.get("member_rule") else assign.AUTO}

    def spent(form) -> int | None:
        """설계 의도 39 — 시계를 켜지 않은 서버는 화면이 보낸 시간을 받지 않는다."""
        return review.seconds(_str(form, "review_sec")) if review_clock else None

    @app.post("/reports/{rid}/register")
    async def register(request: Request, rid: int):
        rec = get_or_404(rid)
        form = await request.form()
        values = {f: _str(form, f) for f in FIELDS if f != "모듈"}
        values["모듈"] = review.modules(rec, [m for m in form.getlist("모듈") if isinstance(m, str)])   # review 설계 의도 17
        team = _str(form, "team", assign.AUTO)
        repro = _str(form, "repro", assign.AUTO)
        milestone = _str(form, "milestone")
        member = _str(form, "member", assign.AUTO)
        sprint_ = _str(form, "sprint")
        try:   # DB·BTS 호출은 기다리는 동안 다른 요청을 막지 않게 스레드에서 (설계 의도 6)
            await run_in_threadpool(syncer.hold, review.register, store, tracker, rid, values, assign_rules, team, repro, milestone, member, sprint_,
                                    actor(request)[1], worker.ticket, spent(form))
        except ValueError as e:   # 다시 그릴 때도 구성원을 BTS 에서 읽으므로 스레드에서 (설계 의도 6)
            return await run_in_threadpool(detail_page, request, {**store.get(rid), "review_sec": spent(form)}, values, e.args[0], 422, team, repro, milestone, member, sprint_,
                                           back_of(form))
        except flow.FlowError as e:
            return await run_in_threadpool(refused, request, rid, e, back_of(form))
        return go(rid, back_of(form), "register")

    def refused(request: Request, rid: int, e: Exception, back: str = "") -> HTMLResponse:
        rec = store.get(rid)
        return detail_page(request, rec, rec["final_fields"] or rec["model_fields"] or {}, [str(e)], 409, back=back)

    @app.post("/reports/{rid}/qa")
    async def qa_action(request: Request, rid: int):   # 설계 의도 12
        get_or_404(rid)
        form = await request.form()
        action, comment, team, chosen = (_str(form, k, d) for k, d in (("action", ""), ("comment", ""), ("team", assign.AUTO), ("assignee", "")))
        user = user_of(request)
        if action in ("sign", "reassign") and not auth.can(user, action):   # 설계 의도 22 — 서버가 역할로 거절
            return forbidden(request, action)
        picked = next((p for p in reassignable(request, get_or_404(rid)) if p.id == chosen), None) if action == "reassign" else None
        if action == "reassign" and picked is None:   # 화면 입력은 신뢰 경계 — 동기화로 읽은 구성원만
            return await run_in_threadpool(qa_refused, request, rid, ["담당자는 이 이슈의 지금 담당 팀 그룹 구성원 중에서 고르세요(위쪽 연결 표시에서 [지금 동기화]를 누르면 목록이 새로 읽힙니다)"], 422, comment, team, back_of(form))
        try:
            result = await run_in_threadpool(syncer.hold, qa.act, store, tracker, rid, action, comment, team, assign_rules,
                                             *actor(request), auth.is_leader(user),
                                             picked.id if picked else "", picked.name if picked else "")
        except ValueError as e:
            return await run_in_threadpool(qa_refused, request, rid, e.args[0], 422, comment, team, back_of(form))
        except qa.Conflict as e:
            return await run_in_threadpool(qa_refused, request, rid, [str(e)], 409, comment, team, back_of(form))
        if not result["ok"]:
            return await run_in_threadpool(qa_refused, request, rid, [result["error"]], 502, comment, team, back_of(form))
        return go(rid, back_of(form), "qa")

    def qa_refused(request: Request, rid: int, problems: list, status_code: int, comment: str, team: str, back: str = "") -> HTMLResponse:
        rec = store.get(rid)   # 쓴 코멘트와 고른 팀을 그대로 돌려준다
        return detail_page(request, rec, rec["final_fields"] or {}, problems, status_code, comment=comment, qa_team=team, back=back)

    @app.post("/reports/{rid}/discard")
    async def discard(request: Request, rid: int):   # 설계 의도 26 — 내 업무 처리 패널에서 보냈으면 그리로 돌아간다
        get_or_404(rid)
        form = await request.form()
        back = back_of(form)
        try:
            await run_in_threadpool(review.discard, store, rid, spent(form))
        except flow.FlowError as e:
            return await run_in_threadpool(refused, request, rid, e, back)
        return go(rid, back, "discard")

    @app.post("/reports/{rid}/back-to-review")
    async def back_to_review(request: Request, rid: int):   # 설계 의도 26 — 내 업무 처리 패널에서 보냈으면 그리로 돌아간다
        get_or_404(rid)
        back = back_of(await request.form())
        try:
            await run_in_threadpool(review.back_to_review, store, rid)
        except flow.FlowError as e:
            return await run_in_threadpool(refused, request, rid, e, back)
        return go(rid, back, "back")

    @app.get("/reports/{rid}/bts-status", response_class=HTMLResponse)
    def bts_status(request: Request, rid: int):
        rec = get_or_404(rid)
        if not rec["ticket_key"]:
            return go(rid)
        try:
            status, problems = tracker.status(rec["ticket_key"]), []
        except Exception as e:
            status, problems = None, [f"BTS 상태를 가져오지 못했습니다: {e}"]
        return detail_page(request, rec, rec["final_fields"] or {}, problems, bts_status=status)

    @app.post("/reports/{rid}/retry")
    async def retry(request: Request, rid: int):   # 설계 의도 26 — 내 업무 처리 패널에서 보냈으면 그리로 돌아간다
        get_or_404(rid)
        back = back_of(await request.form())
        try:
            await run_in_threadpool(review.retry, store, worker, rid)
        except flow.FlowError as e:
            return await run_in_threadpool(refused, request, rid, e, back)
        return go(rid, back, "retry")

    @app.get("/fake-bts/{key}", response_class=HTMLResponse)
    def fake_ticket(request: Request, key: str):
        if getattr(tracker, "name", "") != "fake":
            raise HTTPException(404)
        try:
            ticket = tracker.get(key)
        except Exception:
            raise HTTPException(404, "티켓이 없습니다")
        return page(request, "fake_ticket.html", ticket=ticket)

    return app
