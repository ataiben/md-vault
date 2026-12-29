"""Verified snapshot previews and selective recovery using the active vault's key."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List
from uuid import uuid4

from core.crypto import CryptoEngine, CryptoIntegrityError, VALID_VERIFIERS, VERIFIER_AAD
from core.markdown_codec import decrypt_entry_for_view, encrypt_entry_for_storage, seal_document_entries
from core.models import AccountEntry, VaultDocument, now_timestamp


FIELD_LABELS = {
    "title": "标题", "category": "分类", "platform": "平台", "favorite": "星标",
    "tags": "标签", "username": "登录账号", "password": "登录密码",
    "password_changed_at": "密码变更时间", "phone": "手机", "recovery_email": "辅助邮箱",
    "login_via": "第三方登录", "expires_on": "凭据到期日",
    "pending_password": "待确认密码", "status": "账号状态", "aliases": "搜索别名",
    "url": "网址", "origins": "关联站点", "notes": "备注", "security_questions": "密保问答",
    "totp_secret": "动态码密钥", "two_fa_recovery": "恢复信息",
    "custom_fields": "自定义字段", "private_fields": "私密字段",
}


def changed_fields(current: AccountEntry, old: AccountEntry) -> List[str]:
    return [key for key in FIELD_LABELS if getattr(current, key) != getattr(old, key)]


@dataclass
class BackupPreview:
    filename: str
    current: VaultDocument
    snapshot: VaultDocument
    preview_id: str = field(default_factory=lambda: uuid4().hex)

    def verify(self, crypto: CryptoEngine, old_password: str) -> List[Dict[str, Any]]:
        """Validate all fields before allowing any write. Retain only sealed entries."""
        header = self.snapshot.header
        if not header.salt or not header.verifier:
            raise ValueError("缺少密码库校验信息，无法验证该快照")
        same_key = header.salt == self.current.header.salt
        reader = crypto if same_key else CryptoEngine.unlock_existing(
            old_password, header.salt, header.verifier, header.kdf_iterations
        )
        try:
            if same_key and reader.decrypt_token(header.verifier, aad=VERIFIER_AAD) not in VALID_VERIFIERS:
                raise CryptoIntegrityError("快照主密码校验失败")
            seal_document_entries(self.snapshot, reader)
            current = {e.id: e for e in self.current.entries}
            changes = []
            for index, sealed in enumerate(self.snapshot.entries):
                old = decrypt_entry_for_view(sealed, reader)
                if not same_key:
                    self.snapshot.entries[index] = encrypt_entry_for_storage(old, crypto)
                live = current.pop(old.id, None)
                keys = changed_fields(decrypt_entry_for_view(live, crypto), old) if live else []
                if live and not keys:
                    continue
                changes.append({
                    "id": old.id, "title": old.title, "category": old.category,
                    "kind": "deleted" if not live or (live.status == "trash" and old.status != "trash") else "changed",
                    "fields": [FIELD_LABELS[k] for k in keys],
                    "can_restore_password": bool(old.password and "password" in keys),
                })
            for live in current.values():
                changes.append({
                    "id": live.id, "title": live.title, "category": live.category,
                    "kind": "current_only", "fields": [], "can_restore_password": False,
                })
            # A data restore must not roll back the current master password or device key.
            self.snapshot.header = self.current.header.model_copy(deep=True)
            self.snapshot.header.vault_name = header.vault_name
            self.snapshot.header.saved_tags = header.saved_tags
            return changes
        finally:
            if not same_key:
                reader.lock()

    def candidate(self, entry_id: str, password_only: bool) -> VaultDocument:
        if not entry_id:
            if password_only:
                raise ValueError("请选择要恢复密码的账号")
            return self.snapshot.model_copy(deep=True)

        old = next((e for e in self.snapshot.entries if e.id == entry_id), None)
        if old is None:
            raise ValueError("该快照中没有所选账号")
        candidate = self.current.model_copy(deep=True)
        index = next((i for i, e in enumerate(candidate.entries) if e.id == entry_id), None)
        if password_only:
            if index is None or not old.password:
                raise ValueError("恢复密码需要当前账号和历史密码同时存在")
            entry = candidate.entries[index]
            entry.password = old.password
            entry.password_changed_at = old.password_changed_at
        else:
            entry = old.model_copy(deep=True)
            if index is None:
                candidate.entries.insert(0, entry)
            else:
                candidate.entries[index] = entry
            if entry.category not in candidate.categories:
                candidate.categories.append(entry.category)
        entry.updated_at = now_timestamp()
        return candidate
