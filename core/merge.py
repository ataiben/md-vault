"""Three-way comparison against the last accepted vault, preserving sealed values."""
from __future__ import annotations

from typing import Any, Dict, List, Union

from core.crypto import CryptoEngine
from core.history import FIELD_LABELS, changed_fields
from core.markdown_codec import decrypt_entry_for_view
from core.models import AccountEntry, VaultDocument, now_timestamp
from core.storage import ExternalConflictError

ConflictMode = Union[str, Dict[str, Any]]
_SECRET_KEYS = {"password", "pending_password", "totp_secret", "two_fa_recovery", "security_questions", "private_fields"}


class FieldConflict(ExternalConflictError):
    def __init__(self, revision: str, conflicts: List[Dict[str, str]]):
        super().__init__("同一字段在两处发生了修改，请选择要保留的内容")
        self.revision = revision
        self.conflicts = conflicts


def _describe(key, value):
    if value is None:
        return "已删除"
    if key in _SECRET_KEYS:
        return "已设置（内容隐藏）" if value else "未设置"
    if key == "favorite":
        return "已收藏" if value else "未收藏"
    return str(value) or "空"


def merge_entries(
    base: VaultDocument, local: VaultDocument, remote: VaultDocument, crypto: CryptoEngine,
    revision: str, choices: Dict[str, str],
) -> List[AccountEntry]:
    originals = {e.id: e for e in base.entries}
    left = {e.id: e for e in local.entries}
    right = {e.id: e for e in remote.entries}
    result = []
    conflicts = []

    def use_remote(entry, key, label, before, ours, theirs, subkey=""):
        if ours == theirs or theirs == before:
            return False
        if ours == before:
            return True
        token = f"{entry.id}:{key}:{subkey}"
        choice = choices.get(token)
        if choice not in ("local", "remote"):
            conflicts.append({
                "key": token, "title": entry.title, "label": label,
                "local": _describe(key, ours), "remote": _describe(key, theirs),
            })
        return choice == "remote"

    for eid in dict.fromkeys([*left, *right]):
        b = originals.get(eid)
        l = left.get(eid)
        r = right.get(eid)
        # Compare plaintext only within this account. Never return credentials in the diff.
        theirs = decrypt_entry_for_view(r, crypto) if r else None
        if b is None:
            if l and r and changed_fields(decrypt_entry_for_view(l, crypto), theirs):
                chosen = r if use_remote(l, "entry", "同 ID 新增", None, "保留本地账号", "保留外部账号") else l
            else:
                chosen = l or r
            result.append(chosen.model_copy(deep=True))
            continue
        before = decrypt_entry_for_view(b, crypto)
        ours = decrypt_entry_for_view(l, crypto) if l else None
        if not l or not r:
            if not changed_fields(before, ours or theirs):
                continue  # An unmodified entry was deleted on the other side.
            keep_remote = use_remote(b, "entry", "删除与编辑冲突", "原记录",
                                     "保留本地修改" if l else None, "保留外部修改" if r else None)
            chosen = r if keep_remote else l
            if chosen:
                result.append(chosen.model_copy(deep=True))
            continue
        # Moving to the bin is still a deletion for the other device's pending edits.
        if before.status != "trash" and (l.status == "trash") != (r.status == "trash"):
            left_deleted = l.status == "trash"
            survivor = theirs if left_deleted else ours
            if changed_fields(before, survivor):
                take_right = use_remote(b, "entry", "删除与编辑冲突", "原记录",
                                        None if left_deleted else "保留本地修改",
                                        "保留外部修改" if left_deleted else None)
                result.append((r if take_right else l).model_copy(deep=True))
                continue
        if not changed_fields(before, ours):
            result.append(r.model_copy(deep=True))
            continue
        if not changed_fields(before, theirs):
            result.append(l.model_copy(deep=True))
            continue
        merged = l.model_copy(deep=True)
        # A concurrent confirmation and a rejection must never be silently combined.
        rotating = any(e.pending_password for e in (before, ours, theirs))
        if rotating:
            pairs = [(e.password, e.pending_password) for e in (before, ours, theirs)]
            if use_remote(l, "password", "登录密码与待确认密码", *pairs):
                merged.password = r.password
                merged.pending_password = r.pending_password
                merged.password_changed_at = r.password_changed_at
        for key, label in FIELD_LABELS.items():
            if rotating and key in ("password", "pending_password", "password_changed_at"):
                continue
            a, x, y = (getattr(e, key) for e in (before, ours, theirs))
            if key in ("tags", "origins", "aliases"):
                removed = (set(a) - set(x)) | (set(a) - set(y))
                setattr(merged, key, [t for t in dict.fromkeys([*x, *y]) if t not in removed])
            elif key in ("private_fields", "custom_fields"):
                dest = getattr(merged, key)
                for name in dict.fromkeys([*x, *y]):
                    if use_remote(l, key, f"{label} · {name}", a.get(name), x.get(name), y.get(name), name):
                        if name in y:
                            dest[name] = getattr(r, key)[name]
                        else:
                            dest.pop(name, None)
            elif key == "password_changed_at" and ours.password != theirs.password:
                continue  # A password and its date must come from the same side.
            elif key == "password_changed_at" and ours.password != before.password:
                merged.password_changed_at = x or y
            elif use_remote(l, key, label, a, x, y):
                setattr(merged, key, getattr(r, key))
                if key == "password":
                    merged.password_changed_at = r.password_changed_at
        merged.updated_at = now_timestamp()
        result.append(merged)

    if conflicts:
        raise FieldConflict(revision, conflicts)
    return result
