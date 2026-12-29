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
   뒤 서버가 시작할 때와 같은 환경(시스템 환경 변수 위에 .env 를 setdefault 로 얹은 것)과 검사(check_settings·auth.load_users)로 다시
   읽고, 실패하면 이번에 만든 것만 되돌린다. .env 나 시스템 환경 변수에 같은 이름의 다른 토큰이 이미 있으면 — 빈 값 줄도 — 서버가
   그 값을 쓰게 되므로 저장하지 않고 알린다.
5. 토큰·비밀번호는 오류 문구에 넣지 않는다(연결 오류 문구에서 토큰 글자를 지운다).
6. 계정 없이 쓸 때 티켓이 어디에 만들어지는지는 서버가 읽을 설정 파일의 BTS 종류로 말한다(practice). 예시 파일(bts_매핑.toml)을 고쳐
   실제 BTS 를 적어 둔 사람에게 "가짜 BTS 에만"이라고 하면 연습 삼아 진짜 티켓을 만들게 된다(독립 검토에서 발견).
7. 연결이 안 되면 사람이 할 일로 풀어 쓴다(refused). "401"이나 "ConnectError"만 보여서는 개발을 모르는 사람이 무엇을 고칠지 알 수 없다.
   원래 문구는 도와줄 사람을 위해 detail 에 남긴다(토큰은 지운다).
8. 주소는 주소창에서 통째로 복사한 것도 받는다(site_url). Jira 는 https 를 붙이고 사이트 주소만 남긴다. Redmine 은 회사 안에서 http 로
   쓰는 곳이 많아 어느 쪽인지 짐작하지 않고, 잘못 짐작하면 접근키가 암호화 없이 나가므로 그대로 복사해 달라고 한다.
9. 마법사를 닫기 전에 서버가 시작할 때 읽을 BTS·출처 설정을 먼저 읽어 본다(check_settings). 닫은 뒤에 문제가 드러나면 서버가 끝나
   이유를 볼 화면이 없다(ISSUE-021). 계정 없이 써 보기와 저장(4)이 같은 검사를 쓴다 — 출처 설정이 깨진 채 계정만 저장되면 마법사도
   다시 열리지 않는다. 시작할 때의 검사(cli)는 그대로 둔다.
"""

import json
import os
import re
import tomllib
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from triage_service import auth, config
from triage_service.bts import make_tracker, settings
from triage_service.contracts import Project, TrackerError
from triage_service.intake import settings as intake_settings
from triage_service.store import Store

KINDS = {"jira": "Jira Cloud", "redmine": "Redmine", "fake": "연습용 (실제 등록 안 함)"}
LEVELS = ("Critical", "Major", "Minor", "Trivial")
EXTRA = {"판단보류": "Minor", "해당 없음": "Trivial"}   # 예시 설정 파일(bts_매핑.toml)과 같은 대응
KEY_FIELD = {"jira": "project_key", "redmine": "project_id"}
URL = re.compile(r"https?://[A-Za-z0-9.-]+(:\d{1,5})?(/[^\s?#]*)?")
REDMINE_PAGE = re.compile(r"(?<=[^/])/(projects|issues|my|login|users|activity|news|search|admin|versions|time_entries|welcome)(/.*)?$")   # 설계 의도 8
TIMEOUT_SEC = 10
MOVE_FILES = ("설정/사용자.local.toml", "설정/bts_매핑.local.toml", ".env", "데이터/서비스/service.db")   # 설계 의도 1


class SetupError(Exception):
    """사람에게 그대로 보여 줄 문제. 토큰·비밀번호는 담지 않는다(설계 의도 5). detail 은 도와줄 사람이 볼 원래 문구(설계 의도 7)."""

    def __init__(self, message: str, detail: str = ""):
        super().__init__(message)
        self.detail = detail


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


def practice() -> bool:
    """설계 의도 6 — 계정 없이 써도 가짜 BTS 만 쓰는지. 설정 파일을 읽지 못하면 실제 BTS 로 본다."""
    try:
        return tomllib.loads(config.mapping_path().read_text(encoding="utf-8"))["bts"]["use"] == "fake"
    except (OSError, ValueError, KeyError, TypeError):
        return False


def control(text: str) -> bool:
    return any(ch < " " or ch == "\x7f" for ch in text)


def scrub(text: str, secrets: dict) -> str:
    for v in secrets.values():
        if v:
            text = text.replace(v, "***")
    return text


def site_url(kind: str, text: str) -> str:
    """설계 의도 8 — 사이트 주소만 남긴다."""
    url = text.strip()
    if kind == "jira" and "://" not in url:
        url = "https://" + url
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        host = ""
    if kind == "jira" and host.endswith(".atlassian.net"):
        url = "https://" + host
    elif kind == "redmine":
        url = REDMINE_PAGE.sub("", url.split("?")[0].split("#")[0])
    url = url.rstrip("/")
    if not URL.fullmatch(url):
        raise SetupError(f"사이트 주소를 확인해 주세요. 브라우저에서 연 {kind.capitalize()} 의 주소를 그대로 복사해 넣으면 됩니다(http 로 시작하는 주소).")
    return url


def refused(e: Exception, kind: str, secrets: dict, not_found: str = "") -> SetupError:
    """설계 의도 7 — 연결·확인 실패를 사람이 할 일로. 답이 Jira·Redmine 의 것이 아니면(읽지 못하면) 주소가 틀린 것으로 본다."""
    code = e.code if isinstance(e, TrackerError) else 404 if isinstance(e, (ValueError, LookupError, TypeError, AttributeError)) else "pc"
    if code in (401, 403) and kind == "redmine":
        say = "API 접근키가 맞지 않습니다. 다시 복사해 넣어 주세요. 그래도 안 되면 Redmine 관리자에게 REST API 를 켜 달라고 하세요."
    elif code == 401:
        say = "이메일이나 API 토큰이 맞지 않습니다. 토큰을 만든 창을 이미 닫았다면 새로 만들어 넣어 주세요."
    elif code == 403:
        say = "이 계정에는 볼 권한이 없습니다. 브라우저에서 같은 계정으로 들어가지는지 확인해 주세요."
    elif code == 404 and not_found:
        say = not_found
    elif code == 404:
        say = f"그 주소에서 {KINDS[kind]} 사이트를 찾지 못했습니다. 브라우저에서 연 첫 화면의 주소를 그대로 복사해 넣어 주세요."
        if kind == "jira":
            say += " 회사 서버에 직접 설치한 Jira 는 아직 쓸 수 없습니다."
    elif code == "network":
        say = "사이트에 연결하지 못했습니다. 주소에 오타가 없는지, 인터넷이 되는지 확인해 주세요."
    elif code == "pc":   # 처리 기록 파일을 열지 못한 것 등
        say = "이 PC 에서 문제가 생겼습니다. 설치해 준 사람에게 이 화면을 보여 주세요."
    else:
        say = "사이트가 지금 답하지 않습니다. 잠시 뒤 다시 눌러 주세요."
    return SetupError(say, scrub(f"{type(e).__name__}: {e}", secrets))


def connect(kind: str, base_url: str = "", email: str = "", token: str = "", store: Store | None = None) -> Connection:
    """새 연결 확인 — 토큰 주인과 볼 수 있는 프로젝트 목록을 읽는다."""
    if kind not in KINDS:
        raise SetupError("어떤 도구를 쓰는지 고르세요")
    cfg, secrets = {}, {}
    if kind != "fake":
        url, email, token = site_url(kind, base_url), email.strip(), token.strip()
        if not token or (kind == "jira" and not email):
            raise SetupError("이메일과 API 토큰을 모두 넣어 주세요" if kind == "jira" else "API 접근키를 넣어 주세요")
        if not token.isascii():
            raise SetupError("토큰에 한글이나 보이지 않는 글자가 섞여 있습니다. 토큰만 다시 복사해 넣어 주세요.")
        if control(token + email):
            raise SetupError("이메일·토큰에 줄바꿈 같은 제어 문자를 넣을 수 없습니다")
        cfg = {"base_url": url, "timeout_sec": TIMEOUT_SEC}
        secrets = {"JIRA_EMAIL": email, "JIRA_API_TOKEN": token} if kind == "jira" else {"REDMINE_API_KEY": token}
    try:
        tracker = make_tracker({"use": kind, "settings": cfg, "secrets": secrets}, store or Store(config.DB_PATH))
        conn = Connection(kind, cfg, secrets, tracker.me(), tracker.projects())
    except Exception as e:
        raise refused(e, kind, secrets)
    if not conn.projects:
        raise SetupError(f"연결은 됐지만 이 계정으로 볼 수 있는 프로젝트가 없습니다. {kind.capitalize()} 에서 프로젝트에 초대받았는지 확인해 주세요.")
    return conn


def prepared(e: Exception, secrets: dict | None = None) -> SetupError:
    """이미 있는 설정의 문제 — 화면에 고칠 칸이 없으니 설정을 넣은 사람에게 보여 주게 한다(설계 의도 7)."""
    return SetupError("이 PC 에 미리 넣어 둔 연결 설정으로 연결하지 못했습니다. 설치해 준 사람에게 이 화면을 보여 주세요.", scrub(str(e), secrets or {}))


def check_settings() -> None:
    """설계 의도 9 — 서버가 시작할 때와 같은 환경(설계 의도 4)으로 BTS·출처 설정을 읽어 본다. 문제가 있으면 SetupError."""
    env, path = {**env_file(), **os.environ}, config.mapping_path()
    try:
        settings.load(path, env=env)
        intake_settings.load(config.sources_path(), path, env=env)
    except settings.SettingsError as e:
        raise prepared(e)


def from_existing(store: Store | None = None) -> Connection:
    """설계 의도 2 — 이미 있는 BTS 설정 파일로 토큰 주인만 읽는다."""
    path = existing_mapping()
    try:
        loaded = settings.load(path)
    except settings.SettingsError as e:
        raise prepared(e)
    try:
        tracker = make_tracker(loaded, store or Store(config.DB_PATH))
        return Connection(loaded["use"], loaded["settings"], loaded["secrets"], tracker.me(), existing=path)
    except Exception as e:
        raise prepared(e, loaded["secrets"])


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
    lacks = [lvl for lvl in LEVELS if lvl not in by_name]
    return out, [f"{', '.join(lacks)} 우선순위가 없습니다(지금은 {default_name} 로 등록됩니다)"] if lacks else []


def review(conn: Connection, key: str = "", store: Store | None = None) -> tuple[dict, list[str]]:
    """고른 프로젝트 확인 — (우선순위 대응, BTS 에서 맞출 것). 다섯 상태 검사는 --check 와 같다. 경고일 뿐 막지 않는다."""
    cfg = conn.settings if conn.existing else {**conn.settings, KEY_FIELD.get(conn.kind, "project"): project(conn, key).key}
    try:
        tracker = make_tracker({"use": conn.kind, "settings": cfg, "secrets": conn.secrets}, store or Store(config.DB_PATH))
        warnings = tracker.check_statuses()
        found = [] if conn.existing else tracker.priorities()
    except Exception as e:
        raise prepared(e, conn.secrets) if conn.existing else refused(
            e, conn.kind, conn.secrets, "이 프로젝트를 읽지 못했습니다. 다른 프로젝트를 고르거나, 이 프로젝트에 초대받았는지 확인해 주세요.")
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
            raise SetupError("이 PC 에 다른 토큰이 이미 저장돼 있어 새 설정을 저장하지 않았습니다. 설치해 준 사람에게 이 화면을 보여 주세요.",
                             f".env 나 시스템 환경 변수에 다른(빈 값 포함) {', '.join(clash)} 가 이미 있습니다 — 서버는 그 값을 쓰므로, 그 줄을 지우거나 같은 값을 넣으세요")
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
        check_settings()
        auth.load_users(config.USERS_PATH)
    except Exception as e:
        for path in created:
            path.unlink(missing_ok=True)
        for path, old in restore.items():
            if old is not None:
                _write(path, old)
        raise e if isinstance(e, SetupError) else SetupError(f"저장한 설정을 다시 읽다가 문제가 생겨 되돌렸습니다: {scrub(str(e), conn.secrets)}")
