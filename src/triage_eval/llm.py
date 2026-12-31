"""모델 호출 입구 — 모델 서버(Ollama, PolyStrata, OpenAI API)를 부르는 코드는 이 파일에만 있다.

[설계 의도]
1. 호출이 한 곳에 모여 있어야 모델 서버를 바꾸거나(다른 로컬 런타임, 사내 API) 시험에서 가짜 모델로 바꿔 끼우기 쉽다.
   함수는 client 를 인자로 받으므로 generate(model, prompt, options, think, format, keep_alive)·ps()·list() 가 있는 객체면
   무엇이든 된다. list() 가 없으면 모델 digest 가 비어 기록되고, 회귀 게이트는 기준선과 digest 가 달라 판정하지 않는다.
2. 호출 한 번의 실패로 실행 전체가 멈추지 않게, 예외는 실패 기록(success=False)으로 바꿔 돌려준다.
3. 응답과 함께 지연·입력 토큰 수·모델 로드 시간·VRAM 을 남긴다. 입력 토큰 수는 num_ctx 를 넘는지 확인하는 데,
   로드 시간은 실행 도중 모델이 다시 로드되어 측정이 오염됐는지 확인하는 데 쓴다(evaluation/gate.py).
4. schema 를 주면 응답을 그 JSON 스키마로 제한한다(Ollama 구조화 출력). 첫 응답에는 쓰지 않고 재요청·확인 질문에만 쓴다.
5. (v1.6 A4) 생각 끄기는 모델 프로필(config.MODEL_PROFILES)의 값을 쓴다. 프로필에 없는 이름(시험의 가짜 모델)은 config.THINK.
   모델 세부(양자화·크기)를 실행 기록에 남긴다. 같은 이름이라도 양자화가 다르면 응답이 달라진다.
6. (v1.7 2-0) 호출마다 생각 출력 글자 수, 올라간 모델 전체 크기(vram_mib 와 함께 보면 VRAM 밖에 있는 몫), 남은 실제 메모리를
   남긴다. 두 모델을 한 PC에 함께 올리면 지연·재적재가 메모리 배치 때문인지 가려야 하고(2-b), 생각 길이 상한은 2-1 에서 정한다.
   판정에 쓰는 값(응답 글)은 바뀌지 않는다.
7. (v1.7 2-1) think 를 주면 프로필 값 대신 그 값으로 부른다(첫 생성에만 생각을 켜기 위해). 생각 글은 thinking 으로 돌려주고,
   기록에 남길지는 부르는 쪽(pipeline)이 정한다. think 를 주지 않은 호출의 결과는 지금과 같다(thinking 칸 없음).
8. (v1.8 0-0) PolyStrata 는 Ollama 클라이언트와 같은 모양(generate·ps·list·show)으로 OpenAI 호환 서버를 부른다. 파이프라인·
   프롬프트·경로 규칙이 엔진을 모르게 해서 "엔진과 모델만 바뀐 비교"를 지킨다. 어느 쪽을 쓸지는 프로필의 engine 이 정한다.
9. PolyStrata 는 호출마다 엔진 프로세스를 확인한다. 엔진이 죽으면 서버가 조용히 다시 켜므로 응답만 봐서는 재적재를 알 수 없다.
   올라간 파일이 프로필의 model_file 이 아니면 호출을 실패로 만든다(다른 모델의 답을 이 모델 기록으로 남기지 않는다).
   프로세스가 바뀐 호출은 걸린 시간 전체를 load_duration 으로 적는다(서버가 적재 시간만 따로 알려 주지 않아 상한값이다).
10. 엔진 정보(record)를 읽지 못해도 예외를 내지 않고 error 로 적는다. 실행이 끝난 뒤 엔진이 죽어 있다고 몇 시간짜리 응답 기록을
   잃으면 안 된다. 정보가 빠진 기록은 판정 쪽(engine_check)이 거른다.
11. (ISSUE-018) 서버가 숫자 칸을 비워(None) 보내도 응답을 잃지 않는다. 토큰 수·생성 시간은 0으로 읽는다. 로드 시간만은
   None 그대로 남긴다. 0으로 덮으면 재적재를 확인할 수 없는 응답이 재적재 검사(OBS-005)를 통과하기 때문이다.
12. (v2.3.0 A-1) OpenAIClient 는 OpenAI API 를 Ollama 클라이언트와 같은 모양으로 부르는 비교 측정용 클라이언트다. 이 PC 밖으로 글을
   보내므로 막는 쪽이 기본이다. 실행기가 set_dataset_sha256 으로 알린 평가셋이 config.ALLOWED_REMOTE_SHAS 에 있을 때만 보내고, 알리지
   않았으면 보내지 않는다. 이것은 실행기 경로의 차단이다(글 한 건마다 어느 평가셋에서 왔는지 검사하지는 않는다).
   allow_dummy=True 면 반대로 프로브 모듈에 고정한 더미 글(DUMMY_PROMPTS)과 글자까지 같은 것만, 정한 횟수 안에서 보낸다.
13. FatalClientError 는 계속하면 안 되는 오류다(허용하지 않은 평가셋, 예산, 인증, 할당량, 연속 실패). 설계 의도 2의 예외로, generate 가
   실패 기록으로 바꾸지 않고 그대로 올려 실행을 멈춘다. HTTP 400 한 번은 여기에 넣지 않는다. pipeline 의 재요청이 pattern 을 뺀 형식으로
   한 번 더 묻는 길을 막기 때문이다.
14. 비용은 시도마다(재시도·시간 초과 포함) 장부(BudgetLedger)에 한 줄씩 적는다. 실행 기록은 끝날 때 한 번만 저장되어, 도중에 멈추면 쓴
   돈을 알 수 없다. 요청 직전에 "장부 합계 + 이번 호출의 최대 비용"이 상한을 넘으면 보내지 않는다. 최대 비용은 요청 본문의 바이트 수를
   입력 토큰 수로 보고(토큰 하나는 1바이트 이상이다) 출력 상한을 더한 값이다. 사용량이 오지 않은 시도도 이 값으로 적는다.
15. 429·5xx·시간 초과만 클라이언트 안에서 다시 시도한다. 여기서 하지 않으면 일시 오류가 pipeline 에 "pattern 미지원"으로 잘못 남는다.
   앞선 시도와 대기에 쓴 시간(retry_wait_sec)은 elapsed_sec 에서 뺀다. 지연 비교가 재시도 때문에 흔들리지 않게 하기 위해서다.
16. API 키는 환경 변수에서만 읽고 어디에도 적지 않는다. 인증 오류 본문에는 키 일부가 들어 있을 수 있어 옮기지 않고, 연결 오류는 종류만
   적는다. 프록시 환경 변수도 따르지 않는다(공식 주소로 직접만 보낸다).
"""

import copy
import hashlib
import json
import os
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import httpx2
import ollama
import psutil

from triage_eval.config import (ALLOWED_REMOTE_SHAS, MODEL_PROFILES, OPENAI_BUDGET_USD, OPENAI_LEDGER, OPENAI_URL, OPENAI_WARN_USD,
                                POLYSTRATA_URL, THINK)

ENGINE_EXE = "strata-poly.exe"
QUOTA_CODES = {"insufficient_quota", "credit_balance_exhausted", "organization_spend_limit_exceeded", "project_spend_limit_exceeded",
               "api_key_spend_limit_exceeded", "organization_usage_limit_exceeded"}   # 429 중 다시 보내도 풀리지 않는 것(OpenAI 오류 문서)


class FatalClientError(RuntimeError):
    """설계 의도 13 — 실행을 멈춰야 하는 오류."""


class RemoteError(RuntimeError):
    """원격 API 호출 한 번의 실패. retry 면 다시 시도할 수 있는 오류다(설계 의도 15)."""

    def __init__(self, message: str, status: int | None = None, param: str | None = None, retry: bool = False, retry_after: float | None = None):
        super().__init__(message)
        self.status, self.param, self.retry, self.retry_after = status, param, retry, retry_after


def client(model: str | None = None):
    """모델 프로필의 engine 에 맞는 클라이언트. 이름을 주지 않으면 Ollama (설계 의도 8)."""
    engine = MODEL_PROFILES.get(model, {}).get("engine")
    if engine == "polystrata":
        return PolyStrata(model)
    if engine == "openai":
        return OpenAIClient(model)
    return ollama.Client()


def find_engine() -> psutil.Process | None:
    """PolyStrata 엔진 프로세스. 둘 이상이면 무엇을 재는지 알 수 없어 멈춘다."""
    found = [p for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower() == ENGINE_EXE]
    if len(found) > 1:
        raise RuntimeError(f"{ENGINE_EXE} 가 {len(found)}개 떠 있습니다")
    return found[0] if found else None


class PolyStrata:
    """설계 의도 8·9 — PolyStrata 서버를 Ollama 클라이언트처럼 부른다."""

    def __init__(self, model: str, url: str = POLYSTRATA_URL, transport=None, find=find_engine):
        self.model, self.profile, self.find = model, MODEL_PROFILES[model], find
        self.http = httpx2.Client(base_url=url, timeout=600, transport=transport)
        self._reset()

    def _reset(self) -> None:
        self.process, self.processes, self.thinking_chars, self.samples = None, [], 0, []

    def _json(self, method: str, path: str, **kw) -> dict:
        r = self.http.request(method, path, **kw)
        if r.status_code != 200:
            raise RuntimeError(f"PolyStrata {path} {r.status_code}: {r.text[:300]}")
        return r.json()

    def _check_process(self) -> bool:
        """엔진 프로세스가 새로 떴으면 올라간 파일을 확인하고 적은 뒤 True."""
        if self.process is not None and self.process.is_running():
            return False
        found = self.find()
        if found is None:
            raise RuntimeError("PolyStrata 엔진 프로세스가 없습니다")
        if not any(a.replace("\\", "/").endswith("/" + self.profile["model_file"]) for a in found.cmdline()):
            raise RuntimeError(f"엔진에 올라간 파일이 {self.profile['model_file']} 이 아닙니다")
        self.process = found
        self.processes.append(found.pid)
        return True

    def generate(self, model, prompt, options=None, think=None, format=None, keep_alive=None) -> dict:
        if keep_alive == 0:   # 엔진을 내린다. 다음 호출이 새 프로세스로 올린다
            self._json("POST", "/unload", params={"wait": 60}, json={})   # 서버는 JSON 요청만 받는다(본문이 없으면 415)
            self._reset()
            return {}
        o = options or {}
        body = {"model": self._json("GET", "/health")["model"], "messages": [{"role": "user", "content": prompt}],
                "temperature": o["temperature"], "max_tokens": o["num_predict"], **self.profile["sampling"]}
        if "seed" in o:
            body["seed"] = o["seed"]
        if think is not None:
            body["chat_template_kwargs"] = {"enable_thinking": think}
        if format:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": format}}
        start = time.perf_counter()
        r = self._json("POST", "/v1/chat/completions", json=body)
        took = time.perf_counter() - start
        new = self._check_process()
        self.samples.append((psutil.swap_memory().used / 2**20, psutil.virtual_memory().available / 2**20))
        msg, use, timing = r["choices"][0]["message"], r.get("usage") or {}, r.get("timings") or {}
        thinking = msg.get("reasoning_content") or ""
        self.thinking_chars += len(thinking)
        return {"response": msg.get("content") or "", "thinking": thinking, "load_duration": int(took * 1e9) if new else 0,
                "prompt_eval_count": use.get("prompt_tokens"), "eval_count": use.get("completion_tokens", 0),
                "eval_duration": int((timing.get("predicted_ms") or 0) * 1e6)}

    def ps(self) -> dict:
        """올라간 모델 이름만 알린다. 서버가 크기를 알려 주지 않아 0 이고, GPU 메모리는 nvidia-smi 로 잰다."""
        return {"models": [{"name": self.model, "size": 0, "size_vram": 0}] if self._json("GET", "/health")["loaded"] else []}

    def list(self) -> dict:
        return {"models": [{"model": self.model, "digest": self.profile["sha256"]}]}

    def show(self, model) -> SimpleNamespace:
        return SimpleNamespace(details=SimpleNamespace(format="gguf", family="qwen4", parameter_size=None,
                                                       quantization_level=self.profile["quantization"]))

    def record(self) -> dict:
        """실행 기록에 남기는 엔진 정보. 엔진을 내리기 전에 부른다 (설계 의도 9·10)."""
        out = {"name": "PolyStrata", "processes": self.processes, "reloads": max(len(self.processes) - 1, 0),
               "thinking_chars": self.thinking_chars}
        if self.samples:   # 첫 값은 워밍업 직후다
            swap, ram = zip(*self.samples)
            out |= {"pagefile_growth_mib": round(max(swap) - swap[0], 1), "ram_available_min_mib": round(min(ram))}
        try:
            info, mem = self._json("GET", "/metrics")["engine"], self.process.memory_info()
            out |= {"version": info.get("version"), "grammar": info.get("grammar"), "args": self.process.cmdline()[1:],
                    "peak_working_set_mib": round(mem.peak_wset / 2**20), "peak_private_mib": round(mem.peak_pagefile / 2**20),
                    "read_gib": round(self.process.io_counters().read_bytes / 2**30, 1)}
        except Exception as e:
            out["error"] = str(e) or type(e).__name__
        return out


class BudgetLedger:
    """설계 의도 14 — 비용 장부(JSONL). 합계는 부를 때마다 파일에서 다시 읽는다(나눠 돌린 실행의 비용도 바로 합쳐진다)."""

    def __init__(self, path: Path = OPENAI_LEDGER):
        self.path = Path(path)

    def total(self) -> float:
        """읽을 수 없는 줄이 있으면 멈춘다. 건너뛰면 쓴 돈을 적게 센다."""
        if not self.path.exists():
            return 0.0
        try:
            return sum(float(json.loads(line)["cost_usd"]) for line in self.path.read_text(encoding="utf-8").splitlines())
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise FatalClientError(f"비용 장부를 읽을 수 없습니다: {self.path.name} ({type(e).__name__})") from None

    def add(self, row: dict) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError as e:
            raise FatalClientError(f"비용 장부에 적을 수 없습니다: {self.path.name} ({type(e).__name__})") from None


def strict_schema(schema: dict) -> dict:
    """모든 object 에 additionalProperties=False 를 넣은 복사본. 원본을 고치면 질문 파일 지문과 기록 재생이 달라진다."""
    def close(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                node["additionalProperties"] = False
            for v in node.values():
                close(v)
        elif isinstance(node, list):
            for v in node:
                close(v)
        return node
    return close(copy.deepcopy(schema))


class OpenAIClient:
    """설계 의도 12~16 — OpenAI API 를 Ollama 클라이언트처럼 부른다."""

    is_remote = True
    # 다시 시도 3회(첫 시도까지 최대 4번), 호출 하나의 전체 제한 시간, 시도 하나에서 연결·읽기가 멈춰 있을 수 있는 시간.
    # shortcut: 답이 아주 조금씩 계속 오면 전체 제한을 넘을 수 있다. 본 실행에서 그런 호출이 보이면 답을 나눠 읽으며 끊는다
    max_retries, deadline_sec, timeout_sec = 3, 180, 60
    circuit = 3                                           # 연속 실패·연속 사용량 누락이 이만큼이면 멈춘다
    max_dummy_success, max_dummy_attempts = 3, 8

    def __init__(self, model: str, transport=None, allow_dummy: bool = False, ledger: BudgetLedger | None = None, sleep=time.sleep):
        key = os.environ.get("OPENAI_API_KEY", "").strip()
        if not key or not (key.isascii() and key.isprintable()):
            raise FatalClientError("OPENAI_API_KEY 환경 변수가 비어 있거나 쓸 수 없는 글자가 들어 있습니다")
        self.model, self.profile, self.sleep = model, MODEL_PROFILES[model], sleep
        self.ledger = ledger or BudgetLedger()
        self.ledger.total()   # 읽을 수 없는 장부면 시작하지 않는다
        self.http = httpx2.Client(base_url=OPENAI_URL, timeout=self.timeout_sec, transport=transport, trust_env=False,
                                  headers={"Authorization": f"Bearer {key}"})
        self.dataset, self.dummy = None, None
        if allow_dummy:
            from triage_eval.evaluation.openai_probe import DUMMY_PROMPTS   # 서비스가 llm 을 부를 때 프로브까지 읽지 않게 여기서 부른다
            self.dummy = DUMMY_PROMPTS
        self.attempts = self.successes = self.failed_in_row = self.no_usage_in_row = self.no_usage = 0
        self.retries = self.refusals = self.reasoning_tokens = self.reasoning_missing = 0
        self.retry_wait_sec = self.total_wait_sec = self.cost_usd = 0.0   # retry_wait_sec 은 마지막 호출의 값(설계 의도 15)
        self.returned_models, self.fingerprints, self.finishes, self.warned = set(), set(), Counter(), False

    def set_dataset_sha256(self, sha: str | None) -> None:
        """설계 의도 12 — 실행기가 첫 호출 전에 평가셋의 내용 해시를 알린다."""
        if not sha or sha not in ALLOWED_REMOTE_SHAS:
            raise FatalClientError(f"외부 전송이 허용되지 않은 평가셋입니다(내용 해시 {(sha or '없음')[:12]})")
        if not self.profile["snapshot_id"]:   # 이름만으로 부르면 어느 모델을 쟀는지 고정되지 않는다
            raise FatalClientError(f"{self.model} 프로필의 snapshot_id 가 비어 있습니다 — 어느 모델로 고정할지 정한 뒤 실행하세요")
        self.dataset = sha

    def _check_allowed(self, prompt: str) -> None:
        if self.dummy is None:
            if self.dataset not in ALLOWED_REMOTE_SHAS:
                raise FatalClientError("평가셋의 내용 해시를 알리지 않아 외부로 보내지 않습니다")
        elif prompt not in self.dummy:
            raise FatalClientError("더미 전용 클라이언트는 고정된 더미 글만 보냅니다")

    def _body(self, prompt: str, options: dict, schema: dict | None) -> dict:
        p = self.profile
        body = {"model": p["snapshot_id"] or self.model, "messages": [{"role": "user", "content": prompt}],
                "reasoning_effort": p["reasoning_effort"], p["token_limit_param"]: options["num_predict"],
                "service_tier": "default", "store": False}   # 표준 단가 고정, 응답을 대시보드에 저장하지 않음
        if p["send_temperature"]:
            body["temperature"] = options["temperature"]
        if p["send_seed"] and "seed" in options:
            body["seed"] = options["seed"]
        if schema:
            body["response_format"] = {"type": "json_schema",
                                       "json_schema": {"name": "answer", "strict": True, "schema": strict_schema(schema)}}
        return body

    def _max_cost(self, body: dict) -> float:
        price = self.profile["pricing_per_1m"]
        return (len(json.dumps(body, ensure_ascii=False).encode()) * max(price["input"], price["cache_write"])
                + body[self.profile["token_limit_param"]] * price["output"]) / 1e6

    def _cost(self, usage: dict) -> float:
        """캐시에 쓴 토큰 수가 오지 않으면 캐시에서 읽지 않은 입력 전부를 비싼 쪽(cache_write)으로 센다."""
        price, detail = self.profile["pricing_per_1m"], usage.get("prompt_tokens_details") or {}
        cached = detail.get("cached_tokens") or 0
        written = detail.get("cache_write_tokens")
        written = usage["prompt_tokens"] - cached if written is None else written
        return (max(usage["prompt_tokens"] - cached - written, 0) * price["input"] + cached * price["cached_input"]
                + written * price["cache_write"] + usage["completion_tokens"] * price["output"]) / 1e6

    def _error(self, r) -> Exception:
        """200 이 아닌 응답을 오류로 바꾼다 (설계 의도 13·15·16)."""
        if r.status_code in (401, 403):
            return FatalClientError(f"OpenAI 인증·권한 오류 HTTP {r.status_code}")
        try:
            err = r.json()["error"]
            code, kind, param, message = (err.get(k) for k in ("code", "type", "param", "message"))
        except (ValueError, KeyError, TypeError, AttributeError):
            code = kind = param = message = None
        if r.status_code == 429 and {code, kind} & QUOTA_CODES:
            return FatalClientError(f"OpenAI 할당량·한도 초과 HTTP 429 ({code or kind})")
        try:
            after = max(float(r.headers.get("retry-after", "")), 0.0)
        except ValueError:   # 없거나 날짜 형식이면 지수 대기를 쓴다
            after = None
        detail = f": {str(message or '')[:300]}" if r.status_code == 400 else ""   # 다른 오류의 본문에는 조직 번호가 들어 있을 수 있다
        return RemoteError(f"OpenAI HTTP {r.status_code} {code or kind or ''} {param or ''}".rstrip() + detail, r.status_code, param,
                           retry=r.status_code == 429 or r.status_code >= 500, retry_after=after)

    def _send(self, body: dict, timeout: float) -> dict:
        """요청 한 번. 결과가 무엇이든 장부에 한 줄을 적는다 (설계 의도 14)."""
        if self.dummy is not None and (self.successes >= self.max_dummy_success or self.attempts >= self.max_dummy_attempts):
            raise FatalClientError(f"더미 호출 상한에 닿았습니다(성공 {self.successes}회, 시도 {self.attempts}회)")
        worst, spent = self._max_cost(body), self.ledger.total()
        if spent + worst > OPENAI_BUDGET_USD:
            raise FatalClientError(f"예산 상한 ${OPENAI_BUDGET_USD:.2f} 를 넘을 수 있어 보내지 않습니다(누적 ${spent:.4f} + 이번 최대 ${worst:.4f})")
        if spent >= OPENAI_WARN_USD and not self.warned:
            print(f"  ⚠️  OpenAI 누적 비용 ${spent:.4f} — 상한 ${OPENAI_BUDGET_USD:.2f}")
            self.warned = True
        self.attempts += 1
        row = {"at": datetime.now().isoformat(), "kind": "run" if self.dummy is None else "dummy", "dataset_sha256": self.dataset,
               "model": body["model"], "status": None, "cost_usd": worst, "cost_is_max": True}
        try:
            r = self.http.post("/chat/completions", json=body, timeout=timeout)
            row["status"] = r.status_code
            if r.status_code != 200:
                raise self._error(r)
            data = r.json()
            choice, usage = data["choices"][0], data.get("usage") or {}
            row["finish_reason"] = choice.get("finish_reason")
            if all(type(usage.get(k)) is int for k in ("prompt_tokens", "completion_tokens")):
                row |= {"cost_usd": self._cost(usage), "cost_is_max": False, "usage": usage}
            row["returned_model"] = data.get("model")
            message = choice["message"]
            self.successes += 1   # 본문까지 읽어야 성공으로 센다
            return {"message": message, "finish": row["finish_reason"], "usage": row.get("usage"), "model": data.get("model"), "fingerprint": data.get("system_fingerprint")}
        except httpx2.TimeoutException:
            row["status"] = "timeout"
            raise RemoteError("OpenAI 응답 시간 초과", retry=True) from None
        except httpx2.RequestError as e:   # 연결 오류와 풀 수 없는 압축 본문까지
            row["status"] = type(e).__name__
            raise RemoteError(f"OpenAI 연결 실패 ({type(e).__name__})") from None
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as e:
            raise RemoteError(f"OpenAI 응답을 읽을 수 없습니다 ({type(e).__name__})", row["status"]) from None
        finally:
            self.cost_usd += row["cost_usd"]
            self.ledger.add(row)

    def _send_with_retry(self, body: dict) -> dict:
        """설계 의도 15. 한 번에 한 요청만 보내므로 대기 시간에 무작위 값을 섞지 않는다."""
        start = time.perf_counter()
        for n in range(self.max_retries + 1):
            try:
                answer = self._send(body, min(self.timeout_sec, max(self.deadline_sec - self.retry_wait_sec, 1.0)))
                self.failed_in_row = 0
                return answer
            except RemoteError as e:
                wait = 2.0 ** n if e.retry_after is None else e.retry_after
                if not e.retry or n == self.max_retries or time.perf_counter() - start + wait > self.deadline_sec:
                    self.failed_in_row += 1
                    if self.failed_in_row >= self.circuit:
                        raise FatalClientError(f"연속 {self.failed_in_row}회 실패해 멈춥니다 — 마지막 오류: {e}") from None
                    raise
                self.retries += 1
                self.sleep(wait)
                self.total_wait_sec += time.perf_counter() - start - self.retry_wait_sec
                self.retry_wait_sec = time.perf_counter() - start   # 마지막 시도 앞까지 쓴 시간

    def generate(self, model, prompt, options=None, think=None, format=None, keep_alive=None) -> dict:
        if keep_alive == 0:   # 내릴 모델이 없다
            return {}
        self.retry_wait_sec = 0.0
        if model != self.model:
            raise FatalClientError(f"{self.model} 클라이언트로 {model} 을 부를 수 없습니다")
        if think:
            raise FatalClientError("OpenAI 비교는 추론을 끈 구성으로만 합니다(--think 를 쓸 수 없음)")
        self._check_allowed(prompt)
        r = self._send_with_retry(self._body(prompt, options, format))
        text, usage = r["message"].get("content") or "", r["usage"]
        self.no_usage_in_row = 0 if usage else self.no_usage_in_row + 1
        self.no_usage += not usage
        if self.no_usage_in_row >= self.circuit:
            raise FatalClientError(f"연속 {self.no_usage_in_row}회 사용량이 오지 않아 멈춥니다")
        usage = usage or {}
        self.finishes[str(r["finish"])] += 1   # 빈 응답이 거절인지 잘림인지 나중에 가린다
        self.refusals += bool(r["message"].get("refusal") or not text.strip())
        reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
        self.reasoning_tokens += reasoning
        self.reasoning_missing += "reasoning_tokens" not in (usage.get("completion_tokens_details") or {})
        self.returned_models |= {r["model"]} - {None}
        self.fingerprints |= {r["fingerprint"]} - {None}
        # 적재 시간은 0 으로 적는다(None 은 재적재를 확인하지 못한 호출이라는 뜻, 설계 의도 11). 추론 글은 오지 않아 토큰 수로 알린다
        return {"response": text, "thinking": f"reasoning_tokens={reasoning}" if reasoning else "", "load_duration": 0, "eval_duration": 0,
                "prompt_eval_count": usage.get("prompt_tokens"), "eval_count": usage.get("completion_tokens", 0)}

    def ps(self) -> dict:
        return {"models": []}

    def list(self) -> dict:
        return {"models": [{"model": self.model, "digest": self.profile["snapshot_id"]}]}

    def show(self, model) -> SimpleNamespace:
        return SimpleNamespace(details=SimpleNamespace(format="api", family="openai", parameter_size=None, quantization_level=None))

    def record(self) -> dict:
        """실행 기록에 남기는 값. 장부를 다시 읽지 않는다(읽기에 실패해 응답 기록을 잃지 않게, 설계 의도 10)."""
        return {"name": "OpenAI", "base_url": OPENAI_URL, "requested_model": self.profile["snapshot_id"] or self.model,
                "returned_models": sorted(self.returned_models), "system_fingerprints": sorted(self.fingerprints),
                "attempts": self.attempts, "successes": self.successes, "retries": self.retries,
                "retry_wait_sec": round(self.total_wait_sec, 3), "refusals": self.refusals, "finish_reasons": dict(self.finishes),
                "usage_missing": self.no_usage, "reasoning_tokens": self.reasoning_tokens, "reasoning_missing": self.reasoning_missing, "cost_usd": round(self.cost_usd, 6),
                "not_applicable": ["재적재", "문맥 길이", "GPU"]}


def generate(client, model: str, prompt: str, options: dict, schema: dict | None = None, think: bool | None = None) -> dict:
    """완성된 프롬프트로 1회 생성한다."""
    start = time.perf_counter()
    took = lambda: round(time.perf_counter() - start - getattr(client, "retry_wait_sec", 0.0), 3)   # noqa: E731  설계 의도 15
    try:
        extra, given = ({"format": schema} if schema else {}), think is not None
        if think is None:   # 설계 의도 7
            think = MODEL_PROFILES[model]["think"] if model in MODEL_PROFILES else THINK   # 설계 의도 5
        r = client.generate(model=model, prompt=prompt, options=options, think=think, **extra)
        eval_ns, n, load_ns = r.get("eval_duration") or 0, r.get("eval_count") or 0, r.get("load_duration", 0)   # 설계 의도 11
        return {
            "success": True,
            "response_text": (r.get("response") or "").strip(),
            "elapsed_sec": took(),
            "load_duration_sec": None if load_ns is None else round(load_ns / 1e9, 3),
            "prompt_eval_count": r.get("prompt_eval_count") or 0,
            "eval_count": n,
            "tokens_per_sec": round(n / (eval_ns / 1e9), 2) if eval_ns > 0 else None,
            "error_message": None,
            "thinking_chars": len(r.get("thinking") or ""), **memory(client, model),   # 설계 의도 6
            **({"thinking": r.get("thinking") or ""} if given else {}),   # 설계 의도 7
        }
    except FatalClientError:   # 설계 의도 13
        raise
    except Exception as e:  # 설계 의도 2
        return {
            "success": False, "response_text": "", "elapsed_sec": took(),
            "load_duration_sec": 0.0, "prompt_eval_count": None, "eval_count": 0, "tokens_per_sec": None,
            **memory(client, model), "thinking_chars": 0, "error_message": str(e),
        }


def unload(client, model: str) -> None:
    """모델을 메모리에서 내린다(keep_alive=0). 같은 seed라도 직전에 다른 프롬프트를 처리했으면 응답이 재현되지 않아서
    실행 전후에 내린다. 내릴 모델이 없거나 실패해도 계속한다."""
    try:
        client.generate(model=model, prompt="", keep_alive=0)
    except Exception:
        pass


def memory(client, model: str) -> dict:
    """호출 직후 ollama ps 의 그 모델 VRAM 점유량·전체 크기와 남은 실제 메모리(MiB, 설계 의도 6). 못 읽은 값은 0."""
    out = {"vram_mib": 0.0, "model_size_mib": 0.0, "ram_available_mib": 0.0}
    try:
        models = client.ps().get("models", [])
        # 두 모델을 함께 올리면 앞부분만 같은 다른 모델(qwen3 ↔ qwen3.5)이 먼저 맞을 수 있어 정확한 이름을 먼저 찾는다
        for m in sorted(models, key=lambda m: m.get("name", "") != model):
            name = m.get("name", "")
            if name == model or name.startswith(model.split(":")[0]):
                out |= {"vram_mib": round(m.get("size_vram", 0) / 2**20, 2), "model_size_mib": round(m.get("size", 0) / 2**20, 2)}
                break
    except Exception:
        pass
    try:
        out["ram_available_mib"] = round(psutil.virtual_memory().available / 2**20, 2)
    except Exception:
        pass
    return out


def model_digests(client, models: list[str]) -> dict:
    """ollama list 의 모델별 digest 앞 12자리. 같은 태그라도 다시 받으면 바뀔 수 있어 실행 기록에 남긴다."""
    digests = {}
    try:
        for m in client.list().get("models", []):
            name = m.get("model") or m.get("name", "")
            if name in models:
                digests[name] = (m.get("digest") or "")[:12] or None
    except Exception:
        pass
    return {model: digests.get(model) for model in models}


def model_details(client, model: str) -> dict:
    """ollama show 의 모델 세부(형식·계열·크기·양자화). 읽지 못하면 빈 dict (설계 의도 5)."""
    try:
        d = client.show(model).details
        return {k: getattr(d, k, None) for k in ("format", "family", "parameter_size", "quantization_level")}
    except Exception:
        return {}


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
