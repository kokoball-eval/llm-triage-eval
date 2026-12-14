"""2-0 관측 로깅 — 호출마다 생각 글자 수·모델 크기·남은 실제 메모리를 남긴다(보고서/v1.7_2_계획.md §2)."""

from triage_eval import llm


class Fake:
    def __init__(self, fail=False):
        self.fail = fail

    def generate(self, **k):
        if self.fail:
            raise RuntimeError("연결 끊김")
        return {"response": "답", "thinking": "생각 다섯자", "eval_count": 1, "eval_duration": 1}

    def ps(self):
        return {"models": [{"name": "m:1b", "size": 3 * 2**30, "size_vram": 2 * 2**30}]}


def test_generate_records_thinking_and_memory():
    r = llm.generate(Fake(), "m:1b", "p", {})
    assert r["thinking_chars"] == 6 and r["vram_mib"] == 2048 and r["model_size_mib"] == 3072
    assert r["ram_available_mib"] > 0


def test_failed_call_keeps_the_same_fields():
    r = llm.generate(Fake(fail=True), "m:1b", "p", {})
    assert not r["success"] and r["thinking_chars"] == 0 and r["model_size_mib"] == 3072


def test_memory_without_ps_is_zero():
    class NoPs:
        def ps(self):
            raise RuntimeError
    assert llm.memory(NoPs(), "m:1b")["model_size_mib"] == 0.0


def test_memory_prefers_exact_name():
    class Two:
        def ps(self):
            return {"models": [{"name": "qwen3.5:35b", "size": 9 * 2**30}, {"name": "qwen3:4b", "size": 2**30}]}
    assert llm.memory(Two(), "qwen3:4b")["model_size_mib"] == 1024
