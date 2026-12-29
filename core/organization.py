"""Local search keys and explicit, redacted comparisons for duplicate accounts."""
from __future__ import annotations

import re
from collections import defaultdict

from core.history import FIELD_LABELS
from core.importer import login_key
from core.models import AccountEntry


def phonetic_terms(entry: AccountEntry) -> str:
    fields = [entry.title, entry.platform, entry.category, *entry.aliases, *entry.tags]
    words = re.findall(r"[\u3400-\u9fff]+", " ".join(fields))
    if not words:
        return ""
    from pypinyin import lazy_pinyin

    terms = []
    for word in dict.fromkeys(words):
        syllables = lazy_pinyin(word)
        terms.extend(("".join(syllables), "".join(part[0] for part in syllables)))
    return " ".join(terms)


def duplicate_groups(entries: list[AccountEntry]) -> list[list[str]]:
    groups = defaultdict(list)
    for entry in entries:
        if entry.username.strip():
            groups[login_key(entry)].append(entry.id)
    return [ids for ids in groups.values() if len(ids) > 1]


def compare_accounts(left: AccountEntry, right: AccountEntry, choices=None) -> tuple:
    """Inputs are decrypted copies. Return displayable options and a single merged entry."""
    if left.pending_password or right.pending_password:
        raise ValueError("请先完成或放弃待确认的密码修改")
    if left.id == right.id or not duplicate_groups([left, right]):
        raise ValueError("请选择同一站点、同一登录账号的两条不同记录")
    combined = left.model_copy(deep=True)
    differences = []

    def choose(key, label, a, b, *, private=False):
        if a == b:
            return False

        def describe(value):
            if not value:
                return "未填写"
            if private:
                return "已填写（隐藏内容）"
            return "、".join(value) if isinstance(value, list) else str(value)

        differences.append({
            "key": key, "label": label, "left": describe(a), "right": describe(b),
            "default": "right" if not a else "left",
        })
        return choices is not None and choices.get(key) == "right"

    for key in ("title", "category", "platform", "username", "url", "origins", "login_via", "phone",
                "recovery_email", "expires_on", "notes", "password", "security_questions"):
        if choose(key, FIELD_LABELS[key], getattr(left, key), getattr(right, key),
                  private=key in ("password", "security_questions")):
            setattr(combined, key, getattr(right, key))
            if key == "password":
                combined.password_changed_at = right.password_changed_at
    def two_factor(entry):
        pair = (entry.totp_secret, entry.two_fa_recovery)
        return pair if any(pair) else ()

    if choose("2fa", "动态码与恢复信息", two_factor(left), two_factor(right), private=True):
        combined.totp_secret = right.totp_secret
        combined.two_fa_recovery = right.two_fa_recovery

    for key in ("private_fields", "custom_fields"):
        a, b = getattr(left, key), getattr(right, key)
        merged = getattr(combined, key)
        for name in dict.fromkeys([*a, *b]):
            if name not in a:
                merged[name] = b[name]
            elif name in b and choose(f"{key}:{name}", f"{FIELD_LABELS[key]} · {name}",
                                      a[name], b[name], private=key == "private_fields"):
                merged[name] = b[name]
    if choices is not None and (set(choices) != {d["key"] for d in differences}
                                or any(v not in ("left", "right") for v in choices.values())):
        raise ValueError("请选择每一项差异要保留的内容")
    combined.favorite = left.favorite or right.favorite
    combined.tags = list(dict.fromkeys([*left.tags, *right.tags]))
    combined.aliases = list(dict.fromkeys([*left.aliases, *right.aliases]))
    return differences, combined
