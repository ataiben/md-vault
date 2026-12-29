from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Dict, List, Optional

from pydantic import BaseModel, Field


def generate_entry_id() -> str:
    """Generate a short, readable, unique account entry ID."""
    return f"acc_{uuid.uuid4().hex[:8]}"


def now_timestamp() -> str:
    """Return formatted local timestamp string."""
    return datetime.now().strftime("%Y-%m-%d %H:%M")


PRIVATE_NOTE = "私密备注"


def validate_private_fields(fields: object) -> Dict[str, str]:
    """Names are public Markdown labels and part of each value's authenticated context."""
    if not isinstance(fields, dict):
        raise ValueError("私密字段必须是名称与内容的键值对")
    for name, value in fields.items():
        if not isinstance(name, str) or not name or name.strip() != name or any(
            sep in name for sep in ("\n", "\r", "**")
        ):
            raise ValueError("私密字段名不能为空、带首尾空格、换行或连续两个星号")
        if not isinstance(value, str) or not value:
            raise ValueError("请填写私密字段内容或移除空字段")
    return fields


def validate_expiry_date(value: str) -> str:
    if value:
        try:
            if date.fromisoformat(value).isoformat() != value:
                raise ValueError
        except ValueError as exc:
            raise ValueError("到期日无效，请填写有效的 YYYY-MM-DD 日期") from exc
    return value


ACCOUNT_STATUS = {"active": "使用中", "archived": "已归档", "closed": "已注销", "trash": "回收站"}


def validate_aliases(values: object) -> List[str]:
    if not isinstance(values, list) or not all(isinstance(v, str) and v.strip() and
            not any(ch in v for ch in "\r\n,，") for v in values):
        raise ValueError("别名不能为空，多个别名请用逗号分隔")
    return list(dict.fromkeys(v.strip() for v in values))


class SecurityQA(BaseModel):
    question: str = ""
    answer: str = ""


class AccountEntry(BaseModel):
    id: str = Field(default_factory=generate_entry_id)
    category: str = "未分类"
    title: str
    platform: str = ""
    tags: List[str] = Field(default_factory=list)
    favorite: bool = False
    username: str = ""
    password: str = ""
    pending_password: str = ""
    password_changed_at: Optional[str] = None
    phone: str = ""
    recovery_email: str = ""
    login_via: str = ""
    expires_on: str = ""
    url: str = ""
    origins: List[str] = Field(default_factory=list)
    aliases: List[str] = Field(default_factory=list)
    status: str = "active"
    security_questions: List[SecurityQA] = Field(default_factory=list)
    totp_secret: str = ""
    two_fa_recovery: str = ""
    notes: str = ""
    custom_fields: Dict[str, str] = Field(default_factory=dict)
    private_fields: Dict[str, str] = Field(default_factory=dict)
    updated_at: str = Field(default_factory=now_timestamp)


class VaultHeader(BaseModel):
    vault_version: int = 1
    vault_name: str = "我的账号密码库"
    kdf: str = "pbkdf2-sha256"
    kdf_iterations: int = 600000
    salt: str = ""
    verifier: str = ""
    saved_tags: Optional[Dict[str, List[str]]] = None
    updated_at: str = Field(default_factory=now_timestamp)


class VaultDocument(BaseModel):
    header: VaultHeader = Field(default_factory=VaultHeader)
    categories: List[str] = Field(default_factory=list)
    entries: List[AccountEntry] = Field(default_factory=list)
