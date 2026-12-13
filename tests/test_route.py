"""1-a 경로 규칙 — 규칙 파일 검사(모델 호출 없음)."""

import pytest

from triage_eval.config import V17_1A_RULES
from triage_eval.triage import route


@pytest.mark.parametrize("old, new, msg", [
    ('word = "컷신"', 'word = "컷 신"', "공백·대문자"),
    ('word = "구형"', 'word = "컷신"', "겹친 낱말"),
    ('seed = 20261213', 'seed = 20261213\nsize = 2', "모르는 키"),
    ('source = "외부 BUG-003"', 'source = ""', "출처가 없는"),
])
def test_load_rules_rejects_bad_files(tmp_path, old, new, msg):
    text = V17_1A_RULES.read_text(encoding="utf-8")
    assert text.count(old) == 1
    bad = tmp_path / "rules.toml"
    bad.write_text(text.replace(old, new), encoding="utf-8")
    with pytest.raises(ValueError, match=msg):
        route.load_rules(bad)
