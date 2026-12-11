"""첫 실행 마법사의 규칙 — 입력 검사, BTS 연결 확인, 설정 파일 만들기와 한 번에 저장하기 (서비스_설계 S8).

[설계 의도]
1. 마법사는 계정 파일(config.USERS_PATH)이 없을 때만 쓴다(needed). 계정이 하나라도 있으면 지금처럼 로그인부터 한다 — 계정이 있는
   서버에서 마법사가 열리면 같은 망의 누구나 관리자를 하나 더 만들 수 있기 때문이다. 이 PC 에서만 열리는 조건은 화면
   (web/setup_app.py)이 지킨다. 다른 설치에서 옮겨 올 때는 네 파일(MOVE_FILES)을 복사하면 계정이 이미 있어 마법사가 열리지 않는다.
2. BTS 를 먼저 확인하고 계정을 나중에 만든다. 계정의 BTS 칸은 토큰 주인(tracker.me())으로 채워 사람이 계정 ID 를 적다 틀리지 않게
   한다. 연결이 실패하면 아무 파일도 생기지 않는다. 이미 BTS 설정 파일(.local.toml 또는 TRIAGE_BTS_MAPPING)이 있으면 그 설정으로
   확인만 한다(from_existing).
3. 만드는 BTS 설정은 최소 칸이고 자동 배정([assign])은 넣지 않는다 — 없는 그룹이 적힌 채로 돌면 등록할 때 실패한다. 우선순위는
   BTS 에 8칸과 같은 이름이 있으면 그 값, 없으면 BTS 기본 우선순위로 적고 경고한다(판단보류·해당 없음 대응은 예시 파일과 같다).
4. 저장은 마지막에 한 번(save). 이미 있는 파일은 덮어쓰지 않고(.env 는 없는 키만 덧붙임), 임시 파일에 쓴 뒤 바꿔치기한다. 저장한
   뒤 서버가 시작할 때와 같은 환경(시스템 환경 변수 위에 .env 를 setdefault 로 얹은 것)과 검사(settings.load·auth.load_users)로 다시
   읽고, 실패하면 이번에 만든 것만 되돌린다. .env 나 시스템 환경 변수에 같은 이름의 다른 토큰이 이미 있으면 — 빈 값 줄도 — 서버가
   그 값을 쓰게 되므로 저장하지 않고 알린다.
5. 토큰·비밀번호는 오류 문구에 넣지 않는다(연결 오류 문구에서 토큰 글자를 지운다).
"""

import json
import os
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from triage_service import auth, config
from triage_service.bts import make_tracker, settings
from triage_service.contracts import Project
from triage_service.store import Store

KINDS = {"jira": "Jira Cloud", "redmine": "Redmine", "fake": "가짜 BTS(시연)"}
LEVELS = ("Critical", "Major", "Minor", "Trivial")
EXTRA = {"판단보류": "Minor", "해당 없음": "Trivial"}   # 예시 설정 파일(bts_매핑.toml)과 같은 대응
KEY_FIELD = {"jira": "project_key", "redmine": "project_id"}
URL = re.compile(r"https?://[A-Za-z0-9.-]+(:\d{1,5})?(/[^\s?#]*)?")
TIMEOUT_SEC = 10
MOVE_FILES = ("설정/사용자.local.toml", "설정/bts_매핑.local.toml", ".env", "데이터/서비스/service.db")   # 설계 의도 1


class SetupError(Exception):
    """사람에게 그대로 보여 줄 문제. 토큰·비밀번호는 담지 않는다(설계 의도 5)."""


@dataclass
class Connection:
    kind: str
    settings: dict          # 만들 때는 base_url·timeout_sec, 이미 있는 설정이면 그 설정 전체
    secrets: dict
    me: str                 # 토큰 주인의 BTS 계정 ID (설계 의도 2)
    projects: list[Project] = field(default_factory=list)
    existing: Path | None = None   # 이미 있는 BTS 설정 파일로 확인했으면 그 경로


def needed() -> bool:
    return not config.USERS_PATH.is_file()


def existing_mapping() -> Path | None:
    path = config.mapping_path()
    return None if path == config.MAPPING_PATH else path


def control(text: str) -> bool:
    return any(ch < " " or ch == "\x7f" for ch in text)


def scrub(text: str, secrets: dict) -> str:
    for v in secrets.values():
        if v:
            text = text.replace(v, "***")
    return text


def connect(kind: str, base_url: str = "", email: str = "", token: str = "", store: Store | None = None) -> Connection:
    """새 연결 확인 — 토큰 주인과 볼 수 있는 프로젝트 목록을 읽는다."""
    if kind not in KINDS:
        raise SetupError("BTS 종류를 고르세요")
    cfg, secrets = {}, {}
    if kind != "fake":
        url, email, token = base_url.strip().rstrip("/"), email.strip(), token.strip()
        if not URL.fullmatch(url):
            raise SetupError("사이트 주소는 http:// 또는 https:// 로 시작하는 주소를 넣습니다")
        if not token or (kind == "jira" and not email):
            raise SetupError("Jira 는 이메일과 API 토큰을, Redmine 은 API 키를 넣습니다")
        if control(token + email):
            raise SetupError("이메일·토큰에 줄바꿈 같은 제어 문자를 넣을 수 없습니다")
        cfg = {"base_url": url, "timeout_sec": TIMEOUT_SEC}
        secrets = {"JIRA_EMAIL": email, "JIRA_API_TOKEN": token} if kind == "jira" else {"REDMINE_API_KEY": token}
    try:
        tracker = make_tracker({"use": kind, "settings": cfg, "secrets": secrets}, store or Store(config.DB_PATH))
        conn = Connection(kind, cfg, secrets, tracker.me(), tracker.projects())
    except Exception as e:
        raise SetupError(f"BTS 연결 실패: {scrub(str(e), secrets)}")
    if not conn.projects:
        raise SetupError("이 계정으로 볼 수 있는 프로젝트가 없습니다 — BTS 에서 프로젝트 구성원인지 확인하세요")
    return conn


def from_existing(store: Store | None = None) -> Connection:
    """설계 의도 2 — 이미 있는 BTS 설정 파일로 토큰 주인만 읽는다."""
    path = existing_mapping()
    try:
        loaded = settings.load(path)
    except settings.SettingsError as e:
        raise SetupError(str(e))
    try:
        tracker = make_tracker(loaded, store or Store(config.DB_PATH))
        return Connection(loaded["use"], loaded["settings"], loaded["secrets"], tracker.me(), existing=path)
    except Exception as e:
        raise SetupError(f"BTS 연결 실패: {scrub(str(e), loaded['secrets'])}")


def project(conn: Connection, key: str) -> Project:
    found = next((p for p in conn.projects if p.key == key), None)
    if found is None:
        raise SetupError("목록에 있는 프로젝트를 고르세요")
    return found


def priority_map(found: list[tuple]) -> tuple[dict, list[str]]:
    """설계 의도 3 — ({8칸 우선순위: BTS 값}, 경고)."""
    by_name = {name: value for value, name, _ in found}
    default = next((v for v, _, d in found if d), found[len(found) // 2][0])
    default_name = next(n for v, n, _ in found if v == default)
    out = {lvl: by_name.get(lvl, default) for lvl in LEVELS}
    out.update({k: out[v] for k, v in EXTRA.items()})
    return out, [f"BTS 에 {lvl} 우선순위가 없어 기본 우선순위({default_name})로 등록합니다 — BTS 에서 이름을 맞춘 뒤 설정 파일의 "
                 f"우선순위 대응을 고치세요" for lvl in LEVELS if lvl not in by_name]


def review(conn: Connection, key: str = "", store: Store | None = None) -> tuple[dict, list[str]]:
    """고른 프로젝트 확인 — (우선순위 대응, BTS 에서 맞출 것). 다섯 상태 검사는 --check 와 같다. 경고일 뿐 막지 않는다."""
    cfg = conn.settings if conn.existing else {**conn.settings, KEY_FIELD.get(conn.kind, "project"): project(conn, key).key}
    try:
        tracker = make_tracker({"use": conn.kind, "settings": cfg, "secrets": conn.secrets}, store or Store(config.DB_PATH))
        warnings = tracker.check_statuses()
        found = [] if conn.existing else tracker.priorities()
    except Exception as e:
        raise SetupError(f"BTS 확인 실패: {scrub(str(e), conn.secrets)}")
    if conn.existing:
        return {}, warnings
    if not found:
        raise SetupError("BTS 우선순위 목록을 읽지 못했습니다")
    mapping, missing = priority_map(found)
    return mapping, warnings + missing


def q(value) -> str:
    """TOML 값 — 글자는 큰따옴표 문자열(JSON 이스케이프는 TOML 과 같다), 번호는 그대로."""
    return str(value) if isinstance(value, int) else json.dumps(value, ensure_ascii=False)


def mapping_text(conn: Connection, key: str, issue_type, priority: dict) -> str:
    lines = [f"# 첫 실행 마법사가 만든 BTS 설정({date.today()}). 자동 배정·모듈 필드 등은 설정/bts_매핑.toml 의 설명을 보고 덧붙입니다.",
             "", "[bts]", f"use = {q(conn.kind)}"]
    if conn.kind != "fake":
        lines += ["", f"[{conn.kind}]", f"base_url = {q(conn.settings['base_url'])}", f"{KEY_FIELD[conn.kind]} = {q(key)}"]
        lines += [f"issue_type = {q(issue_type)}", 'labels = ["triage"]'] if conn.kind == "jira" else [f"tracker_id = {q(issue_type)}"]
        lines += [f"timeout_sec = {TIMEOUT_SEC}", "", f"[{conn.kind}.priority]", *(f"{q(k)} = {q(v)}" for k, v in priority.items())]
    return "\n".join(lines) + "\n"


def env_file() -> dict[str, str]:
    """.env 의 KEY=VALUE (config.load_env 와 같은 읽기)."""
    if not config.ENV_PATH.is_file():
        return {}
    out = {}
    try:
        text = config.ENV_PATH.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise SetupError(".env 를 UTF-8 로 읽을 수 없습니다 — UTF-8 로 저장한 뒤 다시 하세요")
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            v = v.strip()
            out[k.strip()] = v[1:-1] if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'" else v
    return out


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_bytes(text.encode("utf-8"))
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)   # 토큰·해시가 든 임시 파일을 저장소에 남기지 않는다
        raise


def save(conn: Connection, key: str, issue_type: str, priority: dict, user_id: str, name: str, password: str, password2: str) -> None:
    """설계 의도 4 — 계정·BTS 설정·토큰을 한 번에 저장한다. 문제가 있으면 SetupError 이고 이번에 만든 것은 남지 않는다."""
    user_id, name = user_id.strip(), name.strip()
    if not re.fullmatch(r"[a-z0-9_-]{2,32}", user_id):
        raise SetupError("로그인 이름은 영문 소문자·숫자·_·- 2~32자입니다")
    if not name or control(name):
        raise SetupError("표시 이름을 넣습니다(줄바꿈 같은 제어 문자 없이)")
    if len(password) < config.PASSWORD_MIN or password != password2:
        raise SetupError(f"비밀번호는 {config.PASSWORD_MIN}자 이상이고 두 번 같게 넣습니다")
    writes = []   # (경로, 내용, 덧붙이기)
    if not conn.existing:
        if conn.kind != "fake":
            types = {str(v): v for v, _ in project(conn, key).types}
            if str(issue_type) not in types:
                raise SetupError("이슈 유형을 고르세요")
            issue_type = types[str(issue_type)]
        writes.append((config.LOCAL_MAPPING_PATH, mapping_text(conn, key, issue_type, priority), False))
        have = {**env_file(), **os.environ}
        clash = [k for k, v in conn.secrets.items() if k in have and have[k] != v]
        if clash:
            raise SetupError(f".env 나 시스템 환경 변수에 다른(빈 값 포함) {', '.join(clash)} 가 이미 있습니다 — 서버는 그 값을 쓰므로, 그 줄을 지우거나 같은 값을 넣으세요")
        add = "".join(f"{k}={v}\n" for k, v in conn.secrets.items() if k not in have)
        if add:
            writes.append((config.ENV_PATH, add, True))
    user = (f"[[user]]\nid = {q(user_id)}\nname = {q(name)}\nrole = \"leader\"\nbts = {q(conn.me)}\n"
            f"password = {q(auth.hash_password(password))}\n")
    writes.append((config.USERS_PATH, "# 첫 실행 마법사가 만든 계정 파일. 사람을 더하는 방법은 설정/사용자.예시.toml\n\n" + user, False))
    created, restore = [], {}
    try:
        for path, text, append in writes:
            if not append and path.exists():
                raise SetupError(f"{path.name} 이(가) 이미 있어 덮어쓰지 않았습니다")
            old = path.read_text(encoding="utf-8") if append and path.exists() else None
            _write(path, (old + ("" if old.endswith("\n") or not old else "\n") + text) if old is not None else text)
            restore[path] = old if old is not None else None
            if old is None:
                created.append(path)
        settings.load(conn.existing or config.LOCAL_MAPPING_PATH, env={**env_file(), **os.environ})   # 시작할 때와 같은 환경
        auth.load_users(config.USERS_PATH)
    except Exception as e:
        for path in created:
            path.unlink(missing_ok=True)
        for path, old in restore.items():
            if old is not None:
                _write(path, old)
        raise e if isinstance(e, SetupError) else SetupError(f"저장한 설정을 다시 읽다가 문제가 생겨 되돌렸습니다: {scrub(str(e), conn.secrets)}")
