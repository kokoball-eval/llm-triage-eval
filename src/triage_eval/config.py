"""설정 — 모델·생성 옵션·파일 위치를 이 파일 한 곳에서만 정한다.

[설계 의도]
1. 값이 여러 파일에 흩어져 있으면 한쪽만 바뀌어 실행 조건과 기록이 어긋난다. 다른 모듈은 이 파일에서 읽기만 한다.
2. 저장소 루트는 이 파일의 위치에서 한 번만 계산한다(<루트>/src/triage_eval/config.py → parents[2]).
3. 생성 옵션의 근거: num_ctx 8192는 판정 규칙이 든 프롬프트(약 3,000자)와 출력이 4,096 토큰 기본값을 넘을 수 있어서다.
   Ollama는 넘친 앞부분을 조용히 잘라 내므로, 잘린 채 실행되면 "규칙을 못 지킨 모델"로 잘못 측정된다.
   num_predict 512는 8칸 출력이 잘리지 않는 길이다. temperature 0.2와 seed 고정으로 같은 입력에 같은 응답을 얻는다.
4. think=False — 생각 과정을 먼저 출력하는 모델은 8칸 형식과 지연이 모두 달라진다. qwen2.5:7b 는 이 인자를 거부하지 않는다.
5. (v1.6 A4) 모델 프로필 — 모델마다 생각을 끄는 방법이 달라 프로필에 적는다. 생성 옵션은 모든 모델에 OPTIONS 를 그대로 쓴다.
   모델 선발(B2)은 "파이프라인 고정, 모델만 비교"라 옵션까지 바꾸면 무엇이 결과를 바꿨는지 알 수 없다(2026-12-10 검토자 결정).
   모델 카드의 권장 옵션은 card_options 에 기록만 한다. 후보는 B1에서 모델 카드를 확인하며 추가한다.
   think 가 None 이면 think 인자를 보내지 않는다(생각 모드가 없는 모델). commercial 은 상업 이용 가능 여부(B1 점검 항목).
6. (v1.7 2-1) THINK_NUM_PREDICT 는 생각을 켠 첫 생성의 출력 상한(생각 + 답)이다. gemma4:12b 는 생각 길이 예산을 받지 않아
   num_predict 가 유일한 상한이다. 생각을 끈 첫 생성은 B2에서 512에 닿은 적이 없어(최대 154) 상한만 올리면 응답이 같다.
   A4 "생성 옵션 공통"의 예외로 2-1 계획 §2·§9에 등록했다. 값은 결과를 보기 전에 정한 하나다.
7. (v1.8 0-0) engine 이 "polystrata" 인 프로필은 Ollama 가 아니라 POLYSTRATA_URL 의 로컬 서버로 부른다(llm.PolyStrata).
   sampling 은 공통 OPTIONS 에 없는 값만 적는다. 이 서버는 요청에 없는 값을 모델 카드 기본값으로 채우는데, 그중
   presence_penalty 1.5 는 이미 쓴 낱말을 피하게 해 정해진 칸 이름을 쓰는 출력에 맞지 않아 0 으로 명시한다(0-0 계획 §5.3).
   model_file 은 서버가 다른 모델을 올린 채 측정하는 것을 막는 데 쓴다.
8. (2.2.0-C) 서비스가 쓰는 구성(SERVICE)은 MODEL 과 따로 둔다. MODEL 은 이전 구성으로 실행할 때의 기본값이고 2.2.0 교체 기준
   검사(swap.py)와 시험이 이 값에 기댄다. 그래서 서비스 모델을 바꿔도 MODEL 은 고치지 않는다. 게이트는 둘 다 읽지 않고 기준 파일의
   target_model 을 본다. 키는 triage() 와 run_config() 의 인자 이름 그대로다. 규칙 파일을 읽어야 하는 경계 질문(boundary)과
   폐기 확인 교정(fix)은 서비스 작업자가 더한다(triage_service/worker.py 설계 의도 2). 그래서 이전 모델로 되돌릴 때는 교체한 커밋을 통째로
   되돌린다. 이 값만 되돌리면 옛 모델에 두 단계가 붙은, 재지 않은 구성이 된다.
9. (v2.3.0 A-1) engine 이 "openai" 인 프로필은 OpenAI API 로 부르는 비교용 모델이다(llm.OpenAIClient). 서비스에는 쓰지 않는다.
   pricing_per_1m 은 100만 토큰당 달러(표준 등급)다. 이 API 는 캐시에 처음 쓰는 입력을 일반 입력보다 비싸게(1.25배) 받으므로 cache_write 를
   함께 적는다. 빠뜨리면 호출 전에 계산하는 최대 비용이 실제보다 작아진다.
   외부로 보내도 되는 평가셋은 ALLOWED_REMOTE_SHAS 에 내용 해시로 적은 것뿐이다. 파일 해시는 줄바꿈만 달라도 바뀌어 쓰지 않는다.
   비용 장부는 *.local/ 폴더에 두어 저장소에 올라가지 않는다.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# ── 모델 ──────────────────────────────────────────────
MODEL = "qwen2.5:7b"        # 평가 실행기(triage-run)의 기본값. 이전 회귀 게이트(GATE_CRITERIA) 기준선의 모델과 같다
SERVICE = {"model": "gemma4:12b", "m2": "v4"}   # 설계 의도 8 — 서비스가 쓰는 처리 구성
MODEL_PROFILES = {          # 설계 의도 5 — triage-run --model 은 여기 있는 이름만 받는다
    "qwen2.5:7b": {"think": False, "license": "Apache-2.0", "commercial": True, "card": "https://huggingface.co/Qwen/Qwen2.5-7B-Instruct",
                   "card_options": "temperature 0.7, top_p 0.8, top_k 20, repetition_penalty 1.05 (기록만)"},
    # v1.6 B1 후보 — 라이선스·권장값은 2026-12-10 모델 카드에서 확인
    "qwen3.5:9b": {"think": False, "license": "Apache-2.0", "commercial": True, "card": "https://huggingface.co/Qwen/Qwen3.5-9B",
                   "card_options": "temperature 0.7, top_p 0.8, top_k 20, min_p 0, presence_penalty 1.5 (생각 끔 권장값, 기록만)"},
    "gemma4:12b": {"think": False, "license": "Apache-2.0", "commercial": True,
                   "card": "https://huggingface.co/google/gemma-4-12B-it", "card_options": "temperature 1.0 (기록만)"},
    "qwen3.6:35b-a3b": {"think": False, "license": "Apache-2.0", "commercial": True,
                        "card": "https://huggingface.co/Qwen/Qwen3.6-35B-A3B", "card_options": "temperature 0.7, top_p 0.8, top_k 20, min_p 0, presence_penalty 1.5 (생각 끔 권장값, 기록만)"},
    "qwen3.5:35b": {"think": False, "license": "Apache-2.0", "commercial": True,
                    "card": "https://huggingface.co/Qwen/Qwen3.5-35B-A3B", "card_options": "temperature 0.7, top_p 0.8, top_k 20, min_p 0, presence_penalty 1.5 (생각 끔 권장값, 기록만)"},
    # Ollama 공식 4비트(36GB)는 이 PC에 들어가지 않아 unsloth UD-IQ2_XXS(2비트). 두 조각 파일이라 Ollama 가 직접 받지 못해
    # 받은 뒤 llama.cpp gguf-split 으로 합치고 `ollama create`(FROM 만, 대화 틀은 GGUF 안의 것)로 등록한 로컬 이름
    "qwen4-35b-a3b:ud-iq2_xxs": {
        "think": False, "license": "Apache-2.0", "commercial": True, "card": "https://huggingface.co/Qwen/Qwen4-35B-A3B",
        "card_options": "temperature 0.7, top_p 0.8, top_k 20, min_p 0, presence_penalty 1.5 (생각 끔 권장값, 기록만)"},
    # 이미 설치된 소형 모델(내려받기 없음). EXAONE 3.5 는 라이선스가 상업 목적 사용을 금지해 넣지 않는다
    "qwen3:8b": {"think": False, "license": "Apache-2.0", "commercial": True, "card": "https://huggingface.co/Qwen/Qwen3-8B"},
    "qwen3.5:4b": {"think": False, "license": "Apache-2.0", "commercial": True, "card": "https://huggingface.co/Qwen/Qwen3.5-4B"},
    "qwen3:4b-instruct-2507-q4_K_M": {"think": False, "license": "Apache-2.0", "commercial": True,
                                      "card": "https://huggingface.co/Qwen/Qwen3-4B-Instruct-2507"},
    "llama3.1:8b": {"think": False, "license": "Llama 3.1 Community License (월 7억 명 이상이면 별도 허가)", "commercial": True,
                    "card": "https://huggingface.co/meta-llama/Llama-3.1-8B-Instruct"},
    "granite4:tiny-h": {"think": False, "license": "Apache-2.0", "commercial": True, "card": "https://huggingface.co/ibm-granite/granite-4.0-h-tiny"},
    "gemma4:e4b": {"think": False, "license": "Apache-2.0", "commercial": True, "card": "https://huggingface.co/google/gemma-4-E4B-it"},
    "gemma3:4b": {"think": False, "license": "Gemma Terms of Use (금지 용도 정책 준수)", "commercial": True,
                  "card": "https://huggingface.co/google/gemma-3-4b-it"},
    # 한국어 모델 — 사내 사용은 허용, 대규모 서비스·외부 제공은 별도 계약(조건은 B1 보고서에 적는다)
    "hf.co/deul/Kanana-2-30b-a3b-instruct-2601-GGUF:Q4_K_M": {
        "think": False, "license": "Kanana License (월 1천만 명 이상·제3자 제공 시 별도 계약)", "commercial": True,
        "card": "https://huggingface.co/kakaocorp/kanana-2-30b-a3b-instruct-2601"},
    "hf.co/naver-ellm/HyperCLOVAX-SEED-Think-32B-GGUF:Q4_K_M": {
        "think": False, "license": "HyperCLOVA X SEED License (월 1천만 명 이상 시 별도 계약)", "commercial": True,
        "card": "https://huggingface.co/naver-hyperclovax/HyperCLOVAX-SEED-Think-32B"},
    # 추가 탐색 후보(2026-12-10 검토자 승인) — Ollama 공식 목록에 한 파일로 있는 것, 라이선스는 모델 카드에서 확인
    "qwen3:30b-a3b-instruct-2507-q4_K_M": {"think": False, "license": "Apache-2.0", "commercial": True,
                                           "card": "https://huggingface.co/Qwen/Qwen3-30B-A3B-Instruct-2507"},
    "gemma4:26b-a4b-it-q4_K_M": {"think": False, "license": "Apache-2.0", "commercial": True, "card": "https://huggingface.co/google/gemma-4-26B-A4B-it"},
    "glm-4.7-flash:q4_K_M": {"think": False, "license": "MIT", "commercial": True, "card": "https://huggingface.co/zai-org/GLM-4.7-Flash"},
    "granite4:small-h": {"think": False, "license": "Apache-2.0", "commercial": True, "card": "https://huggingface.co/ibm-granite/granite-4.0-h-small"},
    "nemotron-3-nano:30b-a3b-q4_K_M": {"think": False, "license": "NVIDIA Nemotron Open Model License (상업 이용 허용)", "commercial": True,
                                       "card": "https://huggingface.co/nvidia/NVIDIA-Nemotron-3-Nano-30B-A3B-BF16"},
    "gpt-oss:20b": {"think": False, "license": "Apache-2.0", "commercial": True, "card": "https://huggingface.co/openai/gpt-oss-20b"},
    "mistral-small3.2:24b": {"think": False, "license": "Apache-2.0", "commercial": True,
                             "card": "https://huggingface.co/mistralai/Mistral-Small-3.2-24B-Instruct-2506"},
    "qwen3.6:27b-q4_K_M": {"think": False, "license": "Apache-2.0", "commercial": True, "card": "https://huggingface.co/Qwen/Qwen3.6-27B"},
    "qwen3.5:27b-q4_K_M": {"think": False, "license": "Apache-2.0", "commercial": True, "card": "https://huggingface.co/Qwen/Qwen3.5-27B"},
    "gemma4:31b-it-q4_K_M": {"think": False, "license": "Apache-2.0", "commercial": True, "card": "https://huggingface.co/google/gemma-4-31B-it"},
    # v1.7 4-2 C0' — 4-0의 (a)를 imatrix Q4_K_M 으로 다시 변환해 `ollama create` 로 등록한 로컬 이름(보고서/v1.7_40_결과.md §3)
    "gemma4-12b-unsloth-base": {"think": False, "license": "Apache-2.0", "commercial": True,
                                "card": "https://huggingface.co/google/gemma-4-12B-it", "card_options": "temperature 1.0 (기록만)"},
    # v1.7 4-2 학습 체크포인트(절반 19단계·끝 38단계) — C0'와 같은 imatrix Q4_K_M, 같은 Modelfile(보고서/v1.7_4_계획.md §4.2)
    "gemma4-12b-v17-half": {"think": False, "license": "Apache-2.0", "commercial": True,
                            "card": "https://huggingface.co/google/gemma-4-12B-it", "card_options": "temperature 1.0 (기록만)"},
    "gemma4-12b-v17-end":  {"think": False, "license": "Apache-2.0", "commercial": True,
                            "card": "https://huggingface.co/google/gemma-4-12B-it", "card_options": "temperature 1.0 (기록만)"},
    # v1.8 1-c 학습 체크포인트(조건마다 하나, 1-c-1·1-c-2·1-c-3) — C0'와 같은 imatrix Q4_K_M, 같은 Modelfile(보고서/v1.8_1-c_계획.md §5)
    **{f"gemma4-12b-v18-1c{n}": {"think": False, "license": "Apache-2.0", "commercial": True,
                                 "card": "https://huggingface.co/google/gemma-4-12B-it", "card_options": "temperature 1.0 (기록만)"}
       for n in (1, 2, 3)},
    # v1.8 0-0 (설계 의도 7) — 시험판 엔진. 0-0 탐색에만 쓰고 서비스에는 쓰지 않는다
    **{f"qwen4-35b-a3b:{q.lower()}@polystrata": {
        "think": False, "license": "Apache-2.0 (엔진 MIT)", "commercial": True, "card": "https://huggingface.co/Qwen/Qwen4-35B-A3B",
        "engine": "polystrata", "model_file": f"Qwen4-35B-A3B-{q}-00001-of-00002.gguf", "sha256": sha, "quantization": q,
        "sampling": {"top_p": 0.8, "top_k": 20, "min_p": 0.0, "presence_penalty": 0.0, "repetition_penalty": 1.0}}
       for q, sha in (("UD-Q4_K_XL", "df7f699db92f4950ec820c89925eb40d912ea6a4c3f0388610b37ffe8a9421e6"),
                      ("UD-IQ2_XXS", "a3279790ac5ed52479275f9d7877f473f98261620541184d51a46d4414e2cc3b"))},
    # v2.3.0 A-1 (설계 의도 9) — 상용 경량 비교 모델. 측정 비교에만 쓴다
    "gpt-6-luna": {
        "think": False, "license": "Proprietary (OpenAI API)", "commercial": True,
        "card": "https://openai.com/index/introducing-gpt-6-sol-and-luna/", "engine": "openai", "reasoning_effort": "none",
        # 날짜 고정 스냅샷과 system_fingerprint 를 주지 않아(더미 프로브 2026-12-31, 공식 모델 문서) 이름으로 고정한다. 제공자가 같은 이름의
        # 모델을 바꿔도 기록으로 알 수 없으므로 half 0 → half 1 → Probes 를 정한 시간 안에 이어서 실행한다(계획 §3.2). 비우면 본 실행이 막힌다
        "snapshot_id": "gpt-6-luna",
        "token_limit_param": "max_completion_tokens", "send_temperature": True, "send_seed": True,   # 더미 프로브(2026-12-31)에서 받아들인 값
        "pricing_per_1m": {"input": 0.10, "cached_input": 0.01, "cache_write": 0.125, "output": 0.50}, "pricing_checked_at": "2026-12-30"},
}
THINK = MODEL_PROFILES[MODEL]["think"]
POLYSTRATA_URL = "http://127.0.0.1:8080"   # 설계 의도 7 — 이 PC 안에서만
OPENAI_URL = "https://api.openai.com/v1"   # 설계 의도 9 — 공식 주소만
OPENAI_BUDGET_USD, OPENAI_WARN_USD = 4.00, 3.50   # 더미 프로브·본 실행·재시도를 모두 합친 상한과 알림
OPTIONS = {"temperature": 0.2, "num_predict": 512, "num_ctx": 8192}
THINK_NUM_PREDICT = 2048    # 설계 의도 6 — 생각을 켠 첫 생성에만 (triage-run --think)
OUTPUT_LANG = "ko"          # 응답 언어 — BTS를 쓰는 팀이 읽는 언어 (contracts.py R7)

# ── 평가 ──────────────────────────────────────────────
REPEAT = 2                  # seed 하나당 반복 횟수 (1회차 seed N, 2회차 N+1)
DATA = ROOT / "데이터"
SETS = DATA / "평가셋"
DEV_INPUTS = SETS / "개발용_63건_입력.json"      # 개발용 63건 + v1.4 최종 평가용 25건 — 모델이 보는 입력 (v1.4 평가셋)
DEV_LABELS = SETS / "개발용_63건_정답표.json"    # 같은 88건의 정답표 (기준서 v1.5)
FINAL_SET = SETS / "최종용_60건.json"            # 최종 평가용 60건 — 이미 한 번 사용함, 성능표 근거로만 쓴다
TEST_V13 = SETS / "시험용_v13.json"              # v1.3 평가셋 — 안전장치·형식 규칙 시험만 읽는다
GATE_CRITERIA = ROOT / "기준" / "회귀_게이트_기준.toml"   # 이전 구성(qwen2.5:7b, 63건)의 게이트 기준
# v1.6 — 정답이 든 평가셋 파일 하나가 실행 입력도 겸한다(모델은 input 칸만 본다). 기준선(A5)부터 쓴다
V16_DEV = SETS / "개발용_200건_v16.json"         # 개발용 200건 (기존 63 + 새 137)
ALLOWED_REMOTE_SHAS = frozenset({   # 설계 의도 9 — 외부 API 로 보내도 되는 평가셋의 내용 해시(gate.dataset_sha256)
    "74141c34e71a0801f72c1a2cbb4e1a6a9192e576fa3030d0032ea6cd61186702",     # V16_DEV
    "95cbf042ec0ee09f8fadd172dfa5cc9ac320445488b5836c97043523a3faa6d3"})   # V23_PROBES
V23_PROBES = SETS / "v2.3.0_탐색사례_probes.json"   # v2.3.0 A-2 가상 탐색 사례 16건 — 진단용, 게이트 판정에 넣지 않는다 (보고서/v2.3.0/v2.3.0_계획.md §3.2)
V16_FINAL = SETS / "최종용_100건_v16.json"       # 최종용 100건 — 봉인, D단계에서 한 번만 (--final)
V16_CRITERIA = ROOT / "기준" / "v1.6_기준.toml"
V17_1A_RULES = ROOT / "기준" / "v1.7_1a_규칙.toml"   # v1.7 1-a 경로 규칙 낱말 목록 (보고서/v1.7_1a_계획.md)
V17_6_INJECTION = ROOT / "기준" / "v1.7_6_주입신호.toml"   # v1.7 6 프롬프트 주입 신호 낱말 (보고서/v1.7_6_계획.md)
V17_5A_ITEMS = ROOT / "기준" / "v1.7_5a_누락항목.toml"   # v1.7 5-a 누락 정보 항목 목록 (보고서/v1.7_5a_계획.md)
V17_7A_TICKET = ROOT / "기준" / "v1.7_7a_자동티켓.toml"   # v1.7 7-a 자동 처리 티켓 글 칸 양식 (보고서/v1.7_7a_계획.md)
V17_1A2_QUESTIONS = ROOT / "기준" / "v1.7_1a2_경계질문.toml"   # v1.7 1-a-② 경계 유형 확인 질문 (보고서/v1.7_1a2_계획.md)
GUIDELINE = ROOT / "문서" / "판정_기준서.md"                  # 판정 기준서 — 1-a-② 질문 문구가 여기 글자 그대로 있는지 확인
V18_0B1_QUESTIONS = ROOT / "기준" / "v1.8_0-b1_경계질문.toml"   # v1.8 0-b1 경계 질문 — pb2 만 기준서 v1.7 P-B2 (보고서/v1.8_0-b_계획.md §3.1)
V18_0B1_CRITERIA = ROOT / "기준" / "v1.8_0-b1_기준.toml"       # v1.8 0-b1 판정 기준 (계획 §3.3·§3.4)
V18_0B2_CRITERIA = ROOT / "기준" / "v1.8_0-b2_기준.toml"       # v1.8 0-b2 판정 기준 (계획 §4)
V18_CHECK_CRITERIA = ROOT / "기준" / "v1.8_v18확인_기준.toml"  # v1.8 0-b2 [v18_check] 실행 조건·사전 점검 (계획 §4.5, 기록 폴더 log_dir 포함)
V18_00_CRITERIA = ROOT / "기준" / "v1.8_0-0_기준.toml"        # v1.8 0-0 엔진 점검·교체 기준 (보고서/v1.8_0-0_계획.md)
V18_1AB1_CRITERIA = ROOT / "기준" / "v1.8_1-ab1_기준.toml"    # v1.8 1-ab① 분류기 단독 평가 기준 (보고서/v1.8_1-ab1_계획.md)
V18_0A_CRITERIA = ROOT / "기준" / "v1.8_0-a_기준.toml"        # v1.8 0-a 분류·처리 칸 모순 표(R10)와 재생 판정 기준 (보고서/v1.8_0-a_계획.md)
V18_0A2_CRITERIA = ROOT / "기준" / "v1.8_0-a2_기준.toml"      # v1.8 0-a2 폐기 확인 연동 교정 판정 기준 (보고서/v1.8_0-a2_계획.md)
V18_1_0B_CRITERIA = ROOT / "기준" / "v1.8_1-0b_기준.toml"     # v1.8 1-0b 무관 불만 글 판별 보강 판정 기준 (보고서/v1.8_1-0b_계획.md)
V18_1_0B2_CRITERIA = ROOT / "기준" / "v1.8_1-0b2_기준.toml"   # v1.8 1-0b2 문의 보호 관문 추가 판정 기준 (보고서/v1.8_1-0b2_계획.md)
V18_1AB2_CRITERIA = ROOT / "기준" / "v1.8_1-ab2_기준.toml"    # v1.8 1-ab② Top-3 조건부 모듈 재질의 판정 기준 (보고서/v1.8_1-ab2_계획.md)
V18_1AB2_GUIDE = ROOT / "기준" / "v1.8_1-ab2_모듈설명.toml"    # v1.8 1-ab② 모듈 설명·포함/제외 기준 11개 (계획 §4.3)
V18_1C_CRITERIA = ROOT / "기준" / "v1.8_1-c_기준.toml"        # v1.8 1-c 학습(SFT) 세 조건의 관문·채택 기준 (보고서/v1.8_1-c_계획.md)
V220_SWAP_CRITERIA = ROOT / "기준" / "v2.2.0_교체_기준.toml"   # 2.2.0 서비스 모델 교체·절약 시간 실측 기준 (보고서/v2.2.0_계획.md)
V230_COLAB_CRITERIA = ROOT / "기준" / "v2.3.0_colab_기준.toml"   # v2.3.0 Colab L4 참고선 측정 기준 (보고서/v2.3.0/v2.3.0_colab_계획.md)
V23_GATE_CRITERIA = ROOT / "기준" / "v2.3.0_회귀_게이트_기준.toml"   # v2.3.0 A-0 서비스 구성 회귀 게이트 기준 (보고서/v2.3.0/v2.3.0_계획.md §3.1) — triage-gate 의 기본값
V23_COMPARE_CRITERIA = ROOT / "기준" / "v2.3.0_비교_기준.toml"   # v2.3.0 A-2 상용 비교와 게이트 G-1~G-3 기준 (보고서/v2.3.0/v2.3.0_계획.md §3.3·§4.1)
V23_PROBES_CRITERIA = ROOT / "기준" / "v2.3.0_probes_기준.toml"   # v2.3.0 탐색 사례(Probes) 3단 확장 기준 (보고서/v2.3.0/v2.3.0_probes_계획.md)
V23_G2_SHEET = ROOT / "보고서" / "v2.3.0" / "v2.3.0_G2_시트.json"   # v2.3.0 A-2 오류 귀인 시트 — 분류를 적는 파일(읽기용 .md 는 옆에). 이미 있으면 덮어쓰지 않는다
TRAIN_DIR = DATA / "학습"
V17_TRAIN = TRAIN_DIR / "v17_학습_300건.json"                 # v1.7 4 학습 묶음 (고치지 않음)
V18_TRAIN_CLEAN = TRAIN_DIR / "v18_학습_정제300건.json"       # v1.8 1-c 정제 300건
V18_TRAIN_EXTRA = TRAIN_DIR / "v18_학습_보강240건.json"       # v1.8 1-c 합성 대조 쌍 240건
V18_VALIDATION = TRAIN_DIR / "v18_학습_검증60건.json"         # v1.8 1-c 검증 묶음 60건의 번호
V18_RATIONALE = TRAIN_DIR / "v18_학습_근거540건.json"         # v1.8 1-c-3 짧은 근거 540건
SFT_INPUT_DIR = ROOT / "dist" / "1-c_학습입력"                # Colab 에 올릴 학습·검증 입력 (git 제외, triage-1-c-data 가 다시 만든다)
# v1.8 Phase 0 — 게임 단위 분할·2인 IAA (보고서/v1.8_phase0_계획.md). 본문이 든 파일은 모두 git 제외(.local)
V18_PHASE0_CRITERIA = ROOT / "기준" / "v1.8_phase0_기준.toml"
V18_POOL = DATA / "외부" / "v18_정제풀.local.csv"            # 실제 문체 정제 풀 593건 (저장소 밖 원문)
V16_BLIND_LABELS = SETS / "v16_블라인드_라벨.local.json"    # 2026-12-10 블라인드 라벨 50건 원본 (라벨러 A, IAA 기존 30건)
V18_SEALED = SETS / "v18_봉인_최종용_100건.local.json"      # 신설 실제 문체 봉인 최종용 — Phase 4 전 실행 금지
V18_DEV = SETS / "v18_개발용_120건.local.json"              # 신규 실제 문체 개발셋 (IAA 신규 20 + 개발 100)
V18_SPLIT_RECORD = SETS / "v18_분할_기록.md"                # 분할 결과: 문항 번호·게임·해시만 (커밋)
V18_IAA_SHEET_B = SETS / "v18_IAA_시트_B.local.csv"         # 라벨러 B 시트 50건
V18_IAA_SHEET_A = SETS / "v18_IAA_시트_A.local.csv"         # 라벨러 A 시트 신규 20건
V18_IAA_KEY = SETS / "v18_IAA_키.local.json"                # 시트 번호 → 문항 번호 (라벨러에게 주지 않음)
V18_PRACTICE_SHEET = SETS / "v18_연습_시트.local.csv"       # 라벨러 B 연습 4건 (답은 V18_PRACTICE_KEY)
V18_PRACTICE_KEY = SETS / "v18_연습_답.local.json"
V18_SEALED_LABELS = SETS / "v18_봉인_100건_라벨.local.json"   # P0-D 봉인 100건 라벨(라벨러 A 블라인드) — 본문·라벨 값 출력 금지
V18_DEV_LABELS = SETS / "v18_개발_100건_라벨.local.json"      # P0-D 개발 100건 라벨
V18_IAA_FINAL = SETS / "v18_IAA_신규20_최종.local.json"       # IAA 신규 20건 최종 라벨(6칸, risk 없음)
V18_IAA_RISK = SETS / "v18_IAA_신규20_risk.local.json"        # IAA 신규 20건 risk 보충 라벨
V18_IAA_RESULT = ROOT / "보고서" / "v1.8_iaa_결과.md"         # IAA 최종 라벨 파일 지문(앞 16자)이 적힌 기록
V18_SEALED_MERGED = SETS / "v18_봉인_최종용_100건_라벨.local.json"   # 병합 봉인 100건(split final) — Phase 4 전 실행 금지
V18_DEV_MERGED = SETS / "v18_개발용_120건_라벨.local.json"    # 병합 개발 120건(subset iaa_20·dev_100)
V17_3_CASES = DATA / "사례" / "v17_사례_48건.json"           # v1.7 3 사례 묶음 48건 (보고서/v1.7_3_계획.md)
V17_3_RETRIEVAL = ROOT / "기준" / "v1.7_3_사례검색.toml"      # v1.7 3 사례 검색·주입 설정

LOGS = DATA / "실행기록"
BASELINE_DIR = LOGS / "기준선"                   # 이전 구성의 게이트 기준선 (seed 1·11·21)
B1_DIR = LOGS / "b1_점검"                        # v1.6 B1 후보 실행 점검 기록 (triage-b1)
V18_00_DIR = LOGS / "v18_0-0"                    # v1.8 0-0 점검 기록 (triage-engine-check)
V18_1AB1_DIR = LOGS / "v18_1-ab1"                # v1.8 1-ab① 후보 선택·예측·판정 (triage-classifier)
V16_BASELINE_DIR = LOGS / "기준선_v16"          # v1.6 기준선 (A5, 개발용 200건 × seed 1·11·21, Ollama 0.40.21) — B2 비교 기준
OPENAI_DIR = LOGS / "v23_openai.local"           # v2.3.0 A-1 비용 장부와 더미 프로브 결과 — git 제외(*.local/)
OPENAI_LEDGER = OPENAI_DIR / "비용장부.jsonl"
V23_BASELINE_DIR = LOGS / "기준선_v23"          # v2.3.0 A-0 새 일괄 기준선 (gemma4:12b, 개발용 200건 × seed 1·11·21, Ollama 0.40.21)
FINAL_RUNS_DIR = LOGS / "최종용"                 # 최종 평가용 세트 실행 360응답
REFERENCE_DIR = DATA / "기준결과"                # 구조 정리 전 도구가 낸 판정·채점 (재현 시험의 정답)
RUNS_DIR = DATA / "새실행"                       # triage-run 실행 기록
GATE_DIR = DATA / "게이트결과"                   # triage-gate 판정 결과


def rel(path: Path) -> str:
    """저장소 안이면 루트 기준 상대 경로, 밖이면(시험 임시 폴더 등) 그대로."""
    try:
        return Path(path).resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)
