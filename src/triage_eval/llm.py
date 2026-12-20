"""모델 호출 입구 — 모델 서버(Ollama, PolyStrata)를 부르는 코드는 이 파일에만 있다.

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
"""

import hashlib
import time
from types import SimpleNamespace

import httpx2
import ollama
import psutil

from triage_eval.config import MODEL_PROFILES, POLYSTRATA_URL, THINK

ENGINE_EXE = "strata-poly.exe"


def client(model: str | None = None):
    """모델 프로필의 engine 에 맞는 클라이언트. 이름을 주지 않으면 Ollama (설계 의도 8)."""
    if MODEL_PROFILES.get(model, {}).get("engine") == "polystrata":
        return PolyStrata(model)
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


def generate(client, model: str, prompt: str, options: dict, schema: dict | None = None, think: bool | None = None) -> dict:
    """완성된 프롬프트로 1회 생성한다."""
    start = time.perf_counter()
    try:
        extra, given = ({"format": schema} if schema else {}), think is not None
        if think is None:   # 설계 의도 7
            think = MODEL_PROFILES[model]["think"] if model in MODEL_PROFILES else THINK   # 설계 의도 5
        r = client.generate(model=model, prompt=prompt, options=options, think=think, **extra)
        eval_ns, n, load_ns = r.get("eval_duration") or 0, r.get("eval_count") or 0, r.get("load_duration", 0)   # 설계 의도 11
        return {
            "success": True,
            "response_text": (r.get("response") or "").strip(),
            "elapsed_sec": round(time.perf_counter() - start, 3),
            "load_duration_sec": None if load_ns is None else round(load_ns / 1e9, 3),
            "prompt_eval_count": r.get("prompt_eval_count") or 0,
            "eval_count": n,
            "tokens_per_sec": round(n / (eval_ns / 1e9), 2) if eval_ns > 0 else None,
            "error_message": None,
            "thinking_chars": len(r.get("thinking") or ""), **memory(client, model),   # 설계 의도 6
            **({"thinking": r.get("thinking") or ""} if given else {}),   # 설계 의도 7
        }
    except Exception as e:  # 설계 의도 2
        return {
            "success": False, "response_text": "", "elapsed_sec": round(time.perf_counter() - start, 3),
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
