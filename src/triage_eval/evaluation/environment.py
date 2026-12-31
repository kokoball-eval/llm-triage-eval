"""측정 환경 점검 — 평가셋을 실행하기 전에 지연·속도 측정을 오염시킬 상태인지 확인한다.

같은 모델 파일인데 평균 지연이 +45.6%, 생성 속도가 −32.5% 흔들린 일이 있었다. 같은 GPU를 쓰는 다른 프로그램이나
전원 상태 같은 환경 차이가 원인으로 보였다. 결과는 실행 기록의 run_config.environment 에 남는다.

점검 항목
    GPU 점유     nvidia-smi 의 사용 중 VRAM 에서 Ollama 가 올려 둔 모델 분량을 뺀 값
    Ollama 적재  실행 전에 이미 올라가 있는 모델 (참고 기록만)
    전원 연결    노트북 배터리 구동이면 GPU 클럭이 낮아질 수 있음 (Windows 전용)
    Ollama 버전  실행 도구 버전 (기록만, v1.6 A4 — 버전이 바뀌면 같은 모델·seed 라도 응답이 달라질 수 있다)

[설계 의도]
1. 점검 결과는 기록만 하고 실행을 막지 않는다. 막고 싶으면 triage-run --strict-env.
   "측정할 수 없음"(nvidia-smi 없음 등)과 "문제 있음"을 구분해, 측정 불가는 경고로 치지 않는다.
2. 외부 명령·OS 호출과 판정 로직(evaluate)을 나눴다. GPU 없는 CI 에서도 판정 로직을 시험할 수 있다.
3. VRAM 경고가 났는데 Ollama 에 남은 모델이 있으면, 모델 크기가 실제보다 작게 보고된 탓일 수 있다는 안내를 덧붙인다.
4. memory_status 는 실제 메모리와 커밋 메모리를 함께 돌려준다. 페이징 판단은 쓰는 쪽이 정한다(v1.6 B1 은 남은 실제 메모리만
   판정에 쓰고 커밋은 기록만 한다 — 커밋은 페이지 파일에 예약만 된 양까지 세어 실제 페이징이 없어도 실제 메모리를 넘는다).
5. (v2.3.0 A-1) 외부 API(client.is_remote)로 실행하면 이 PC 의 GPU·배터리 상태가 지연에 영향을 주지 않으므로 경고를 만들지 않는다
   (--strict-env 가 실행을 막지 않게). 측정값은 그대로 기록하고, Ollama 를 쓰지 않으므로 버전은 None 이다.
"""

import ctypes
import platform
import shutil
import subprocess

# 다른 프로그램이 이만큼 이상 VRAM을 쓰고 있으면 경고 (Windows 바탕화면만으로도 수백 MiB는 쓴다)
OTHER_VRAM_WARN_MIB = 1024


def gpu_used_mib() -> float | None:
    """nvidia-smi 로 현재 사용 중인 VRAM(MiB). 측정할 수 없으면 None."""
    if not shutil.which("nvidia-smi"):
        return None
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10,
        )
        values = [float(v) for v in out.stdout.split() if v.strip()]
        return sum(values) if values else None
    except Exception:
        return None


def on_ac_power() -> bool | None:
    """전원 어댑터 연결 여부 (Windows). 판별할 수 없으면 None."""
    if platform.system() != "Windows":
        return None

    class SYSTEM_POWER_STATUS(ctypes.Structure):
        _fields_ = [("ACLineStatus", ctypes.c_byte), ("BatteryFlag", ctypes.c_byte),
                    ("BatteryLifePercent", ctypes.c_byte), ("SystemStatusFlag", ctypes.c_byte),
                    ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]

    try:
        status = SYSTEM_POWER_STATUS()
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
            return None
        return {0: False, 1: True}.get(status.ACLineStatus)
    except Exception:
        return None


def ollama_loaded(client) -> list[dict]:
    """실행 전에 Ollama에 이미 올라가 있는 모델과 VRAM 점유(MiB)."""
    try:
        return [
            {"model": m.get("name") or m.get("model"), "vram_mib": round(m.get("size_vram", 0) / (1024 * 1024), 1)}
            for m in client.ps().get("models", [])
        ]
    except Exception:
        return []


def evaluate(gpu_used: float | None, loaded: list[dict], ac_power: bool | None) -> dict:
    """측정값으로 경고 목록을 만든다. 외부 호출 없는 순수 함수 (설계 의도 2)."""
    warnings, notes = [], []
    ollama_vram = sum(m.get("vram_mib", 0) for m in loaded)
    other_vram = None if gpu_used is None else round(max(gpu_used - ollama_vram, 0.0), 1)

    if other_vram is not None and other_vram >= OTHER_VRAM_WARN_MIB:
        msg = (f"다른 프로그램이 VRAM {other_vram:,.0f} MiB를 쓰고 있습니다 "
               "(게임·영상·브라우저 등). 지연·속도 측정이 오염될 수 있습니다.")
        if loaded:   # 설계 의도 3
            names = ", ".join(m["model"] for m in loaded)
            msg += (f" Ollama에 남아 있는 모델({names})의 크기가 실제보다 작게 보고된 것일 수 있습니다."
                    " `ollama stop <모델>`로 내린 뒤 다시 실행하세요.")
        warnings.append(msg)
    if loaded:
        names = ", ".join(m["model"] for m in loaded)
        notes.append(f"Ollama에 이미 올라가 있는 모델: {names} (워밍업 로딩 시간만 짧아지며 본 통계에는 영향 없음)")
    if ac_power is False:
        warnings.append("배터리로 구동 중입니다. 전원 어댑터를 연결해야 GPU 성능이 일정합니다.")

    return {
        "gpu_used_mib": gpu_used,
        "ollama_loaded": loaded,
        "other_vram_mib": other_vram,
        "on_ac_power": ac_power,
        "warnings": warnings,
        "notes": notes,
    }


def memory_status() -> dict | None:
    """Windows 실제 메모리·남은 실제 메모리·커밋 메모리(MiB, 설계 의도 4). 판별할 수 없으면 None."""
    if platform.system() != "Windows":
        return None

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    try:
        m = MEMORYSTATUSEX(dwLength=ctypes.sizeof(MEMORYSTATUSEX))
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            return None
        mib = lambda v: round(v / 2**20)   # noqa: E731
        return {"total_phys_mib": mib(m.ullTotalPhys), "avail_phys_mib": mib(m.ullAvailPhys),
                "commit_mib": mib(m.ullTotalPageFile - m.ullAvailPageFile)}
    except Exception:
        return None


def ollama_version() -> str | None:
    """`ollama --version` 의 버전 문자열. 측정할 수 없으면 None."""
    if not shutil.which("ollama"):
        return None
    try:
        out = subprocess.run(["ollama", "--version"], capture_output=True, text=True, timeout=10).stdout
        # 첫 줄 "ollama version is <서버 버전>" — 클라이언트가 다르면 둘째 줄에 경고가 붙으므로 첫 줄만 읽는다
        return out.strip().splitlines()[0].split()[-1] if out.strip() else None
    except (OSError, subprocess.SubprocessError):
        return None


def snapshot(client) -> dict:
    """실행 전 환경을 한 번에 측정하고 판정한다."""
    checked = evaluate(gpu_used_mib(), ollama_loaded(client), on_ac_power())
    if getattr(client, "is_remote", False):   # 설계 의도 5
        return {**checked, "warnings": [], "ollama_version": None}
    return {**checked, "ollama_version": ollama_version()}
