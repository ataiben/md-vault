from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, List, Optional, Tuple

import yaml

from core.browser_bridge import validate_origins
from core.crypto import (
    ACCOUNT_VERIFIER,
    PRIVATE_VERIFIER,
    VERIFIER_AAD,
    VERIFIER_PLAINTEXT,
    CryptoEngine,
    CryptoError,
    build_field_aad,
    is_encrypted_token,
    is_v2_encrypted_token,
)
from core.models import (
    ACCOUNT_STATUS,
    AccountEntry,
    SecurityQA,
    validate_aliases,
    VaultDocument,
    VaultHeader,
    generate_entry_id,
    now_timestamp,
    validate_private_fields,
)
from core.totp import extract_totp_from_text, recovery_codes, recovery_notes

ID_COMMENT_RE = re.compile(r"^<!--\s*id:\s*([A-Za-z0-9_\-]+)\s*-->$")
BULLET_KV_RE = re.compile(r"^-\s+\*\*(.+?)\*\*:\s*(.*)$")
EMPTY_CAT_MARKER = "_暂无账号记录_"
TOC_HEADING = "目录索引"
PRIVATE_LABEL = "私密字段 · "
QUOTED_NOTES = "#### 备注说明 <!-- md-vault:quote -->"


MAIN_FIELDS = {
    alias: field
    for field, aliases in {
        "platform": ("服务/平台", "平台", "服务"),
        "tags": ("分区/标签", "标签", "地区", "分区"),
        "favorite": ("收藏星标", "收藏", "星标"),
        "username": ("登录账号", "账号", "用户名"),
        "password": ("登录密码", "密码"),
        "totp_secret": ("动态码密钥", "动态口令"),
        "phone": ("绑定手机", "手机号", "手机"),
        "recovery_email": ("辅助邮箱", "绑定邮箱", "恢复邮箱"),
        "login_via": ("第三方登录",),
        "expires_on": ("凭据到期日",),
        "url": ("网址/入口", "网址", "链接", "URL"),
        "password_changed_at": ("密码变更时间",),
        "updated_at": ("更新日期", "更新时间"),
    }.items()
    for alias in aliases
}


def _main_field(label: str) -> Optional[str]:
    return "totp_secret" if "TOTP" in label.upper() else MAIN_FIELDS.get(label)


def validate_custom_fields(fields: object) -> Dict[str, str]:
    if not isinstance(fields, dict):
        raise ValueError("自定义字段必须是名称与内容的键值对")
    for key, value in fields.items():
        if (not isinstance(key, str) or not key or key != key.strip() or "**" in key
                or _main_field(key) or key.startswith(PRIVATE_LABEL)):
            raise ValueError("自定义字段名为空、无效或与内置字段重名")
        if not isinstance(value, str) or any(c in key + value for c in "\r\n"):
            raise ValueError("自定义字段名称和内容应为单行文本")
    return fields


def _strip_single_backticks(val: str) -> str:
    val = val.strip()
    wrapped = re.fullmatch(r"(`{2,}) (.*) \1", val)
    if wrapped:
        return wrapped[2]
    if len(val) >= 2 and val.startswith("`") and val.endswith("`") and "`" not in val[1:-1]:
        return val[1:-1]
    return val


def _wrap_inline_code(val: str) -> str:
    if not val:
        return ""
    if "`" in val:
        fence = "`" * (1 + max(map(len, re.findall(r"`+", val))))
        return f"{fence} {val} {fence}"
    return f"`{val}`"


def _parse_tags(raw: str) -> List[str]:
    if not raw.strip():
        return []
    # Extract backticked items first if present, otherwise split by comma/Chinese comma
    backticked = re.findall(r"(`+)(.*?)\1", raw)
    if backticked:
        return [t.strip() for _, t in backticked if t.strip()]
    parts = re.split(r"[,，、;；]+", raw)
    return [p.strip() for p in parts if p.strip()]


def _anchor_slug(category: str) -> str:
    # GitHub/Obsidian compatible anchor slug
    slug = re.sub(r"[^\w\u4e00-\u9fff\s\-]", "", category.strip().lower())
    return re.sub(r"\s+", "-", slug)


def upgrade_header(doc: VaultDocument, crypto: CryptoEngine) -> bool:
    """A distinct verifier keeps incompatible clients from rewriting new fields."""
    if any(e.origins or e.pending_password or e.aliases or e.status != "active" for e in doc.entries):
        version, marker = 4, ACCOUNT_VERIFIER
    elif any(e.private_fields for e in doc.entries):
        version, marker = 3, PRIVATE_VERIFIER
    else:
        return False
    if doc.header.vault_version >= version:
        return False
    doc.header.verifier = crypto.encrypt_value(marker, aad=VERIFIER_AAD)
    doc.header.vault_version = version
    return True


def seal_document_entries(
    doc: VaultDocument, crypto: CryptoEngine, upgrade_v1: bool = False
) -> bool:
    """
    Ensure all sensitive fields in doc.entries are encrypted with AAD-bound ENC[v2:...].
    Existing valid ENC[v1:...] fields remain readable unless upgrade_v1=True.
    Returns True if any sensitive field was newly sealed or upgraded.
    """
    modified = False
    for entry in doc.entries:
        if not entry.id:
            entry.id = generate_entry_id()
            modified = True

        if entry.password:
            sealed, changed = crypto.seal_if_plaintext(
                entry.password,
                aad=build_field_aad(entry.id, "password"),
                upgrade_v1=upgrade_v1,
            )
            entry.password = sealed
            modified = modified or changed

        if entry.pending_password and not is_v2_encrypted_token(entry.pending_password):
            if entry.pending_password.startswith("ENC["):
                raise CryptoError(f"条目 {entry.id} 的待确认密码密文格式无效")
            entry.pending_password = crypto.encrypt_value(
                entry.pending_password, aad=build_field_aad(entry.id, "pending_password")
            )
            modified = True

        if entry.totp_secret:
            sealed, changed = crypto.seal_if_plaintext(
                entry.totp_secret,
                aad=build_field_aad(entry.id, "totp_secret"),
                upgrade_v1=upgrade_v1,
            )
            entry.totp_secret = sealed
            modified = modified or changed

        if entry.two_fa_recovery:
            sealed, changed = crypto.seal_if_plaintext(
                entry.two_fa_recovery,
                aad=build_field_aad(entry.id, "two_fa_recovery"),
                upgrade_v1=upgrade_v1,
            )
            entry.two_fa_recovery = sealed
            modified = modified or changed

        for name, value in entry.private_fields.items():
            if value.startswith("ENC["):
                if not is_v2_encrypted_token(value):
                    raise CryptoError(f"条目 {entry.id} 的私密字段密文格式无效")
            else:
                entry.private_fields[name] = crypto.encrypt_value(
                    value, aad=build_field_aad(entry.id, f"private:{name}")
                )
                modified = True

        qa_aad = build_field_aad(entry.id, "security_qa")
        for qa in entry.security_questions:
            if qa.answer:
                sealed, changed = crypto.seal_if_plaintext(
                    qa.answer,
                    aad=qa_aad,
                    upgrade_v1=upgrade_v1,
                )
                qa.answer = sealed
                modified = modified or changed

    # If any entry uses v2 encryption, ensure header verifier is also v2-protected
    # so older v1-only binaries refuse to unlock instead of double-encrypting v2 tokens.
    has_any_v2_field = any(
        is_v2_encrypted_token(e.password)
        or is_v2_encrypted_token(e.totp_secret)
        or is_v2_encrypted_token(e.two_fa_recovery)
        or any(is_v2_encrypted_token(qa.answer) for qa in e.security_questions)
        for e in doc.entries
    )
    if (
        has_any_v2_field
        and doc.header.salt
        and doc.header.verifier
        and not is_v2_encrypted_token(doc.header.verifier)
    ):
        doc.header.verifier = crypto.encrypt_value(VERIFIER_PLAINTEXT, aad=VERIFIER_AAD)
        doc.header.vault_version = max(doc.header.vault_version, 2)
        modified = True

    return upgrade_header(doc, crypto) or modified


def decrypt_entry_for_view(entry: AccountEntry, crypto: CryptoEngine) -> AccountEntry:
    """Return a copy of AccountEntry with sensitive fields decrypted (verifying AAD on v2)."""
    copy_entry = entry.model_copy(deep=True)
    eid = copy_entry.id or "unknown"
    copy_entry.password = crypto.decrypt_if_needed(
        copy_entry.password, aad=build_field_aad(eid, "password")
    )
    if entry.pending_password:
        copy_entry.pending_password = crypto.decrypt_token(
            entry.pending_password, aad=build_field_aad(eid, "pending_password")
        )
    copy_entry.totp_secret = crypto.decrypt_if_needed(
        copy_entry.totp_secret, aad=build_field_aad(eid, "totp_secret")
    )
    copy_entry.two_fa_recovery = crypto.decrypt_if_needed(
        copy_entry.two_fa_recovery, aad=build_field_aad(eid, "two_fa_recovery")
    )
    qa_aad = build_field_aad(eid, "security_qa")
    copy_entry.private_fields = {
        name: crypto.decrypt_token(value, aad=build_field_aad(eid, f"private:{name}"))
        for name, value in entry.private_fields.items()
    }
    for qa in copy_entry.security_questions:
        qa.answer = crypto.decrypt_if_needed(qa.answer, aad=qa_aad)
    return copy_entry


def redact_entry_for_list(
    entry: AccountEntry, crypto: Optional[CryptoEngine] = None
) -> Dict[str, Any]:
    """
    Serialize non-secret metadata for UI list/detail rendering without exposing secrets.
    Computes accurate boolean flags (`has_totp`, `has_two_fa`) for the unified 2FA/TOTP field.
    """
    raw_has_totp_field = bool(entry.totp_secret and entry.totp_secret.strip())
    raw_has_two_fa_field = bool(entry.two_fa_recovery and entry.two_fa_recovery.strip())
    has_totp = raw_has_totp_field
    has_two_fa = raw_has_two_fa_field

    code_status = []
    if crypto is not None and crypto.is_unlocked and raw_has_two_fa_field:
        two_fa_plain = crypto.decrypt_if_needed(
            entry.two_fa_recovery, aad=build_field_aad(entry.id, "two_fa_recovery")
        )
        code_status = [used for used, _ in recovery_codes(two_fa_plain)]
        seed = None if raw_has_totp_field else extract_totp_from_text(two_fa_plain)
        has_totp = has_totp or bool(seed)
        has_two_fa = bool(recovery_notes(two_fa_plain, seed))

    return {
        "id": entry.id,
        "category": entry.category,
        "title": entry.title,
        "platform": entry.platform,
        "tags": list(entry.tags),
        "favorite": bool(entry.favorite),
        "username": entry.username,
        "password": "",
        "has_password": bool(entry.password and entry.password.strip()),
        "has_pending_password": bool(entry.pending_password),
        "phone": entry.phone,
        "recovery_email": entry.recovery_email,
        "login_via": entry.login_via,
        "expires_on": entry.expires_on,
        "url": entry.url,
        "origins": list(entry.origins),
        "aliases": list(entry.aliases),
        "security_questions": [
            {
                "question": qa.question,
                "answer": "",
                "has_answer": bool(qa.answer and qa.answer.strip()),
            }
            for qa in entry.security_questions
        ],
        "totp_secret": "",
        "has_totp": has_totp,
        "two_fa_recovery": "",
        "has_two_fa": has_two_fa,
        "recovery_code_used": code_status,
        "notes": entry.notes,
        "custom_fields": dict(entry.custom_fields),
        "private_field_names": list(entry.private_fields),
        "password_changed_at": entry.password_changed_at,
        "updated_at": entry.updated_at,
    }


def _unwrap_if_already_encrypted(value: str, crypto: CryptoEngine, aad: bytes) -> str:
    if not value:
        return ""
    if is_encrypted_token(value):
        try:
            return crypto.decrypt_if_needed(value, aad=aad)
        except CryptoError:
            return value
    return value


def encrypt_entry_for_storage(entry: AccountEntry, crypto: CryptoEngine) -> AccountEntry:
    """Encrypt plaintext sensitive fields from UI form into AAD-bound ENC[v2:...] storage form."""
    stored = entry.model_copy(deep=True)
    if not stored.id:
        stored.id = generate_entry_id()
    eid = stored.id
    pwd_aad = build_field_aad(eid, "password")
    totp_aad = build_field_aad(eid, "totp_secret")
    twofa_aad = build_field_aad(eid, "two_fa_recovery")
    qa_aad = build_field_aad(eid, "security_qa")

    pwd_plain = _unwrap_if_already_encrypted(stored.password, crypto, pwd_aad)
    totp_plain = _unwrap_if_already_encrypted(stored.totp_secret, crypto, totp_aad)
    twofa_plain = _unwrap_if_already_encrypted(stored.two_fa_recovery, crypto, twofa_aad)

    stored.password = crypto.encrypt_value(pwd_plain, aad=pwd_aad) if pwd_plain else ""
    if stored.pending_password:
        stored.pending_password = crypto.encrypt_value(
            stored.pending_password, aad=build_field_aad(eid, "pending_password")
        )
    stored.totp_secret = crypto.encrypt_value(totp_plain, aad=totp_aad) if totp_plain else ""
    stored.two_fa_recovery = (
        crypto.encrypt_value(twofa_plain, aad=twofa_aad) if twofa_plain else ""
    )

    new_qas: List[SecurityQA] = []
    for qa in stored.security_questions:
        q = qa.question.strip()
        a_plain = _unwrap_if_already_encrypted(qa.answer, crypto, qa_aad)
        if q or a_plain:
            new_qas.append(
                SecurityQA(
                    question=q,
                    answer=crypto.encrypt_value(a_plain, aad=qa_aad) if a_plain else "",
                )
            )
    stored.private_fields = {
        name: crypto.encrypt_value(value, aad=build_field_aad(eid, f"private:{name}"))
        for name, value in entry.private_fields.items()
    }
    stored.security_questions = new_qas
    return stored


def dumps_vault(doc: VaultDocument) -> str:
    """Serialize VaultDocument into a single, human-readable Markdown string."""
    header_dict: Dict[str, object] = {
        "vault_version": doc.header.vault_version,
        "vault_name": doc.header.vault_name,
        "kdf": doc.header.kdf,
        "kdf_iterations": doc.header.kdf_iterations,
        "salt": doc.header.salt,
        "verifier": doc.header.verifier,
    }
    if doc.header.saved_tags is not None:
        header_dict["saved_tags"] = doc.header.saved_tags
    header_dict["updated_at"] = doc.header.updated_at or now_timestamp()
    fm_yaml = yaml.safe_dump(
        header_dict,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    ).strip()

    # Build ordered category list preserving empty categories + any categories on entries
    ordered_categories: List[str] = []
    for cat in doc.categories:
        c = cat.strip()
        if c and c not in ordered_categories:
            ordered_categories.append(c)

    grouped: Dict[str, List[AccountEntry]] = {cat: [] for cat in ordered_categories}
    for entry in doc.entries:
        cat = (entry.category or "未分类").strip()
        if cat not in grouped:
            grouped[cat] = []
            ordered_categories.append(cat)
        grouped[cat].append(entry)

    lines: List[str] = [
        "---",
        fm_yaml,
        "---",
        "",
        f"# {doc.header.vault_name}",
        "",
        "> 本文件由 **MD-Vault** 本地维护，支持使用任意 Markdown 编辑器直接查阅与修改。",
        "> `ENC[v2:...]` 为主密码（AES-256-GCM + AAD 绑定）加密字段；请保留条目下方的 `<!-- id: ... -->` 注释。若在外部直接填入明文密码，下次解锁将自动加密落盘。",
        "",
    ]

    if ordered_categories:
        lines.append(f"## {TOC_HEADING}")
        lines.append("")
        for cat in ordered_categories:
            count = len(grouped.get(cat, []))
            lines.append(f"- [{cat} ({count})](#{_anchor_slug(cat)})")
        lines.append("")
        lines.append("---")
        lines.append("")

    for cat_idx, cat in enumerate(ordered_categories):
        lines.append(f"## {cat}")
        lines.append("")
        cat_entries = grouped.get(cat, [])
        if not cat_entries:
            lines.append(EMPTY_CAT_MARKER)
            lines.append("")
        else:
            for ent_idx, entry in enumerate(cat_entries):
                lines.append(f"### {entry.title.strip()}")
                lines.append(f"<!-- id: {entry.id} -->")
                if entry.favorite:
                    lines.append("- **收藏星标**: 是")
                if entry.platform.strip():
                    lines.append(f"- **服务/平台**: {entry.platform.strip()}")
                if entry.tags:
                    tags_fmt = ", ".join(_wrap_inline_code(t) for t in entry.tags if t.strip())
                    if tags_fmt:
                        lines.append(f"- **分区/标签**: {tags_fmt}")
                if entry.username.strip():
                    lines.append(f"- **登录账号**: {_wrap_inline_code(entry.username.strip())}")
                if entry.password.strip():
                    lines.append(f"- **登录密码**: {_wrap_inline_code(entry.password.strip())}")
                    if entry.password_changed_at:
                        lines.append(f"- **密码变更时间**: {entry.password_changed_at}")
                if entry.phone.strip():
                    lines.append(f"- **绑定手机**: {_wrap_inline_code(entry.phone.strip())}")
                if entry.recovery_email.strip():
                    lines.append(
                        f"- **辅助邮箱**: {_wrap_inline_code(entry.recovery_email.strip())}"
                    )
                if entry.login_via:
                    lines.append(f"- **第三方登录**: {entry.login_via}")
                if entry.expires_on:
                    lines.append(f"- **凭据到期日**: {entry.expires_on}")
                if entry.url.strip():
                    lines.append(f"- **网址/入口**: {entry.url.strip()}")
                for c_key, c_val in validate_custom_fields(entry.custom_fields).items():
                    lines.append(f"- **{c_key}**: {c_val.strip()}")
                lines.append(f"- **更新日期**: {entry.updated_at or now_timestamp()}")
                lines.append("")

                if entry.origins or entry.pending_password or entry.aliases or entry.status != "active":
                    lines.append("#### MD-Vault · 账号管理")
                    if entry.status != "active":
                        lines.append(f"- **账号状态**: {ACCOUNT_STATUS[entry.status]}")
                    for alias in validate_aliases(entry.aliases):
                        lines.append(f"- **搜索别名**: {_wrap_inline_code(alias)}")
                    if entry.pending_password:
                        if not is_v2_encrypted_token(entry.pending_password):
                            raise ValueError(f"条目 {entry.id} 的待确认密码尚未加密，已中止写入")
                        lines.append(f"- **待确认密码**: {_wrap_inline_code(entry.pending_password)}")
                    for origin in validate_origins(entry.origins):
                        lines.append(f"- **关联站点**: {_wrap_inline_code(origin)}")
                    lines.append("")

                has_security = (
                    bool(entry.security_questions)
                    or bool(entry.totp_secret.strip())
                    or bool(entry.two_fa_recovery.strip())
                    or bool(entry.private_fields)
                )
                if has_security:
                    lines.append("#### 密保与恢复信息")
                    for name, value in entry.private_fields.items():
                        if not is_v2_encrypted_token(value):
                            raise ValueError(f"条目 {entry.id} 含未加密的私密字段，已中止写入")
                        lines.append(f"- **{PRIVATE_LABEL}{name}**: {_wrap_inline_code(value)}")
                    for q_idx, qa in enumerate(entry.security_questions, start=1):
                        q_text = qa.question.strip() or f"问题 {q_idx}"
                        a_text = _wrap_inline_code(qa.answer.strip()) if qa.answer.strip() else ""
                        lines.append(f"- **密保问题 {q_idx}**: {q_text} :: {a_text}".rstrip())
                    if entry.totp_secret.strip():
                        lines.append(
                            f"- **TOTP 密钥**: {_wrap_inline_code(entry.totp_secret.strip())}"
                        )
                    if entry.two_fa_recovery.strip():
                        lines.append(
                            f"- **2FA / 恢复码**: {_wrap_inline_code(entry.two_fa_recovery.strip())}"
                        )
                    lines.append("")

                if entry.notes.strip():
                    body = entry.notes.rstrip().split("\n")
                    # Quote only notes that can be mistaken for vault headings or dividers.
                    if any(re.match(r"^#{1,4} ", ln) or ln.strip() == "---" for ln in body):
                        lines.append(QUOTED_NOTES)
                        lines.extend("> " + ln for ln in body)
                    else:
                        lines.append("#### 备注说明")
                        lines.extend(body)
                    lines.append("")

                if ent_idx < len(cat_entries) - 1:
                    lines.append("---")
                    lines.append("")

        if cat_idx < len(ordered_categories) - 1:
            lines.append("---")
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


BACKUP_MARKER = "# md-vault-backup-sha256: "


def unpack_markdown(markdown_text: str) -> tuple[str, bool]:
    """Also check a portable backup opened directly through the normal file picker."""
    text = markdown_text.removeprefix("\ufeff").replace("\r\n", "\n")
    if not text.startswith("---\n" + BACKUP_MARKER):
        return text, False
    marker, _, body = text[4:].partition("\n")
    text = "---\n" + body
    if marker != BACKUP_MARKER + hashlib.sha256(text.encode("utf-8")).hexdigest():
        raise ValueError("备份校验失败，文件不完整或已被编辑，请重新复制原备份")
    return text, True


def loads_vault(markdown_text: str) -> VaultDocument:
    """Parse a single Markdown vault file back into a structured VaultDocument."""
    text, _ = unpack_markdown(markdown_text)
    header = VaultHeader()
    body = text

    # 1. Extract YAML frontmatter if present
    if text.startswith("---\n"):
        end_fm = text.find("\n---\n", 4)
        if end_fm < 0:
            raise ValueError("密码库头部不完整，请检查文件是否已完整同步")
        raw_yaml = text[4:end_fm]
        try:
            loaded = yaml.safe_load(raw_yaml) or {}
        except yaml.YAMLError as exc:
            # YAML exceptions can include a source line containing private data.
            raise ValueError("密码库头部的 YAML 格式错误，请核对文件或从备份恢复") from exc
        if not isinstance(loaded, dict):
            raise ValueError("密码库头部应为 YAML 键值表")
        try:
            version = int(loaded.get("vault_version", 1))
            iterations = int(loaded.get("kdf_iterations", 600000))
        except (ValueError, TypeError, OverflowError) as exc:
            raise ValueError("密码库格式版本或迭代次数无效") from exc
        if version > 4:
            raise ValueError("此密码库使用更新的格式，请先升级 MD-Vault")
        if not 1 <= iterations <= 2_147_483_647:
            raise ValueError("密码库头部的迭代次数无效")
        raw_saved = loaded.get("saved_tags", None)
        parsed_saved_tags: Optional[Dict[str, List[str]]] = None
        if isinstance(raw_saved, dict):
            parsed_saved_tags = {}
            for k, v in raw_saved.items():
                cat_key = str(k).strip()
                if cat_key and isinstance(v, list):
                    parsed_saved_tags[cat_key] = [
                        str(item).strip() for item in v if str(item).strip()
                    ]
        header = VaultHeader(
            vault_version=version,
            vault_name=str(loaded.get("vault_name", "我的账号密码库")),
            kdf=str(loaded.get("kdf", "pbkdf2-sha256")),
            kdf_iterations=iterations,
            salt=str(loaded.get("salt", "")),
            verifier=str(loaded.get("verifier", "")),
            saved_tags=parsed_saved_tags,
            updated_at=str(loaded.get("updated_at", now_timestamp())),
        )
        body = text[end_fm + 5 :]

    categories: List[str] = []
    entries: List[AccountEntry] = []

    current_category: Optional[str] = None
    in_toc = False
    current_entry: Optional[AccountEntry] = None
    current_sub = "main"
    note_lines: List[str] = []
    seen_ids: set[str] = set()

    def finalize_entry() -> None:
        nonlocal current_entry, note_lines, current_sub
        if current_entry is None:
            return
        if note_lines:
            # Trim leading/trailing blank lines and trailing horizontal rule divider
            while note_lines and not note_lines[0].strip():
                note_lines.pop(0)
            while note_lines and (
                not note_lines[-1].strip() or note_lines[-1].strip() == "---"
            ):
                note_lines.pop()
            if current_sub == "quoted_notes":
                note_lines = [ln.removeprefix("> ") for ln in note_lines]
            current_entry.notes = "\n".join(note_lines)
        if not current_entry.id or current_entry.id in seen_ids:
            current_entry.id = generate_entry_id()
        # A handwritten replacement may still carry the previous password's date.
        if not is_encrypted_token(current_entry.password):
            current_entry.password_changed_at = None
        validate_private_fields(current_entry.private_fields)
        seen_ids.add(current_entry.id)
        entries.append(current_entry)
        current_entry = None
        note_lines = []
        current_sub = "main"

    for line in body.split("\n"):
        stripped = line.strip()

        # Top-level H1 vault title
        if line.startswith("# ") and not line.startswith("## "):
            h1_title = line[2:].strip()
            if h1_title and header.vault_name == "我的账号密码库":
                header.vault_name = h1_title
            continue

        # Category H2
        if line.startswith("## ") and not line.startswith("### "):
            finalize_entry()
            h2_title = line[3:].strip()
            if h2_title == TOC_HEADING and not in_toc and not categories:
                in_toc = True
                current_category = None
            else:
                in_toc = False
                current_category = h2_title
                if current_category and current_category not in categories:
                    categories.append(current_category)
            continue

        if in_toc:
            if not line.startswith("### "):
                continue
            # A handwritten vault can use the TOC title for an actual category.
            current_category = TOC_HEADING
            in_toc = False

        # Entry H3
        if line.startswith("### ") and not line.startswith("#### "):
            finalize_entry()
            ent_title = line[4:].strip()
            cat_name = current_category or "未分类"
            if cat_name not in categories:
                categories.append(cat_name)
            current_entry = AccountEntry(
                id="",
                category=cat_name,
                title=ent_title or "未命名账号",
                updated_at=now_timestamp(),
            )
            current_sub = "main"
            continue

        if current_entry is None:
            continue

        # Entry Subsections H4
        if line.startswith("#### "):
            sub_title = line[5:].strip()
            if (
                "密保" in sub_title
                or "恢复" in sub_title
                or "2FA" in sub_title.upper()
                or "TOTP" in sub_title.upper()
            ):
                current_sub = "security"
            elif line == "#### MD-Vault · 账号管理":
                current_sub = "management"
            elif line == QUOTED_NOTES:
                current_sub = "quoted_notes"
            elif "备注" in sub_title or "说明" in sub_title:
                current_sub = "notes"
            else:
                current_sub = "notes"
                note_lines.append(line)
            continue

        # Inside Notes subsection
        if current_sub in ("notes", "quoted_notes"):
            note_lines.append(line)
            continue

        # ID HTML comment
        id_match = ID_COMMENT_RE.match(stripped)
        if id_match:
            current_entry.id = id_match.group(1)
            continue

        if not stripped or stripped == "---" or stripped == EMPTY_CAT_MARKER:
            continue

        # Bullet key-value pairs
        kv_match = BULLET_KV_RE.match(stripped)
        if kv_match:
            key = kv_match.group(1).strip()
            raw_val = kv_match.group(2).strip()

            if current_sub == "management":
                if key == "关联站点":
                    current_entry.origins.extend(validate_origins([_strip_single_backticks(raw_val)]))
                elif key == "搜索别名":
                    current_entry.aliases.extend(validate_aliases([_strip_single_backticks(raw_val)]))
                elif key == "账号状态":
                    states = {label: status for status, label in ACCOUNT_STATUS.items()}
                    if raw_val not in states:
                        raise ValueError("条目状态无效，请检查归档与回收站标记")
                    current_entry.status = states[raw_val]
                elif key == "待确认密码":
                    if current_entry.pending_password:
                        raise ValueError(f"条目 {current_entry.id} 的待确认密码重复")
                    current_entry.pending_password = _strip_single_backticks(raw_val)
                else:
                    raise ValueError(f"未知的账号管理字段：{key}，请检查文件或升级客户端")
            elif current_sub == "security":
                if key.startswith(PRIVATE_LABEL):
                    name = key[len(PRIVATE_LABEL):]
                    if name in current_entry.private_fields:
                        raise ValueError(f"条目 {current_entry.id} 的私密字段名重复")
                    current_entry.private_fields[name] = _strip_single_backticks(raw_val)
                elif key.startswith("密保问题") or key.lower().startswith("question"):
                    q_part = raw_val
                    a_part = ""
                    if " :: " in raw_val:
                        q_part, a_part = raw_val.rsplit(" :: ", 1)
                    elif "::" in raw_val:
                        q_part, a_part = raw_val.rsplit("::", 1)
                    elif " -> " in raw_val:
                        q_part, a_part = raw_val.rsplit(" -> ", 1)
                    current_entry.security_questions.append(
                        SecurityQA(
                            question=q_part.strip(),
                            answer=_strip_single_backticks(a_part),
                        )
                    )
                elif "TOTP" in key.upper() or "动态码" in key or "动态口令" in key:
                    current_entry.totp_secret = _strip_single_backticks(raw_val)
                elif "2FA" in key.upper() or "恢复码" in key:
                    current_entry.two_fa_recovery = _strip_single_backticks(raw_val)
                else:
                    current_entry.custom_fields[key] = raw_val
            else:
                attr = _main_field(key)
                if attr == "tags":
                    current_entry.tags = _parse_tags(raw_val)
                elif attr == "favorite":
                    current_entry.favorite = raw_val.lower() in ("是", "true", "yes", "1", "⭐")
                elif attr == "login_via":
                    current_entry.login_via = raw_val
                elif attr == "password_changed_at":
                    current_entry.password_changed_at = _strip_single_backticks(raw_val) or None
                elif attr:
                    setattr(current_entry, attr, _strip_single_backticks(raw_val))
                else:
                    current_entry.custom_fields[key] = raw_val

    finalize_entry()
    return VaultDocument(header=header, categories=categories, entries=entries)
