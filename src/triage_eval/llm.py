"""모델 호출 입구 — Ollama 를 부르는 코드는 이 파일에만 있다.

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
"""

import hashlib
import time

import ollama
import psutil

from triage_eval.config import MODEL_PROFILES, THINK


def client() -> ollama.Client:
    return ollama.Client()


def generate(client, model: str, prompt: str, options: dict, schema: dict | None = None, think: bool | None = None) -> dict:
    """완성된 프롬프트로 1회 생성한다."""
    start = time.perf_counter()
    try:
        extra, given = ({"format": schema} if schema else {}), think is not None
        if think is None:   # 설계 의도 7
            think = MODEL_PROFILES[model]["think"] if model in MODEL_PROFILES else THINK   # 설계 의도 5
        r = client.generate(model=model, prompt=prompt, options=options, think=think, **extra)
        eval_ns = r.get("eval_duration", 0)
        return {
            "success": True,
            "response_text": r.get("response", "").strip(),
            "elapsed_sec": round(time.perf_counter() - start, 3),
            "load_duration_sec": round(r.get("load_duration", 0) / 1e9, 3),
            "prompt_eval_count": r.get("prompt_eval_count"),
            "eval_count": r.get("eval_count", 0),
            "tokens_per_sec": round(r.get("eval_count", 0) / (eval_ns / 1e9), 2) if eval_ns > 0 else None,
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
