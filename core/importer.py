from __future__ import annotations

import csv
import io
import json
import re
from typing import Any, Dict, Iterable, List, Set, Tuple
from urllib.parse import urlparse

from core.browser_bridge import validate_origins
from core.health import parse_password_date, scan_plaintext_notes_risks
from core.history import FIELD_LABELS, changed_fields
from core.markdown_codec import validate_custom_fields
from core.models import (
    PRIVATE_NOTE, AccountEntry, SecurityQA, now_timestamp, validate_aliases, validate_expiry_date, validate_private_fields,
)
from core.totp import parse_totp_config

CSV_EXPORT_COLUMNS = [
    "category",
    "title",
    "platform",
    "username",
    "password",
    "totp_secret",
    "url",
    "phone",
    "recovery_email",
    "login_via",
    "expires_on",
    "tags",
    "favorite",
    "two_fa_recovery",
    "notes",
    "md_vault_origins",
    "md_vault_aliases",
    "md_vault_custom_fields",
    "md_vault_security_questions",
    "md_vault_private_fields",
    "password_changed_at",
    "updated_at",
]


def decode_csv_bytes(raw_bytes: bytes) -> str:
    """Decode CSV bytes supporting UTF-8 (with/without BOM) and GB18030/GBK."""
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ValueError("CSV 编码无效，请另存为 UTF-8 或 GB18030 后重试")


def _pick_col(row_lower: Dict[str, str], candidates: Iterable[str]) -> str:
    for key in candidates:
        val = row_lower.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""


def _infer_platform_from_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = "https://" + raw
    try:
        host = (urlparse(raw).hostname or "").lower()
    except Exception:
        return ""
    if host.startswith("www."):
        host = host[4:]
    return host


def _detect_source_format(headers_lower: Set[str]) -> str:
    if {"login_uri", "login_username", "login_password"}.issubset(headers_lower):
        return "Bitwarden CSV"
    if {"title", "url", "username", "password", "otpauth"}.issubset(headers_lower):
        return "1Password CSV"
    if {"httpRealm".lower(), "formActionOrigin".lower()}.intersection(headers_lower):
        return "Firefox CSV"
    if {"name", "url", "username", "password"}.issubset(headers_lower):
        return "Chrome / Edge CSV"
    if {"category", "title", "username", "password"}.issubset(headers_lower):
        return "MD-Vault CSV"
    return "通用 CSV"


def login_key(entry: AccountEntry) -> Tuple[str, str]:
    host = _infer_platform_from_url(entry.url)
    return (host or entry.title.casefold(), entry.username.casefold())


def _row_key(entry: AccountEntry) -> tuple:
    # Preserve different recovery codes and notes even if the basic login is identical.
    return (entry.title, entry.platform, entry.username, entry.password, entry.url, entry.category,
            entry.phone, entry.recovery_email, entry.login_via, entry.expires_on,
            tuple(entry.tags), tuple(entry.origins), tuple(entry.aliases), entry.favorite, entry.notes, entry.password_changed_at,
            entry.totp_secret, entry.two_fa_recovery, tuple(sorted(entry.private_fields.items())),
            tuple(sorted(entry.custom_fields.items())), tuple((q.question, q.answer) for q in entry.security_questions))


def _parse_qa(raw: str) -> List[SecurityQA]:
    items = json.loads(raw)
    if not isinstance(items, list):
        raise ValueError("密保问答必须是列表")
    questions = []
    for item in items:
        if (not isinstance(item, dict) or set(item) != {"question", "answer"}
                or not all(isinstance(value, str) for value in item.values())
                or "\n" in item["question"] or "\r" in item["question"]):
            raise ValueError("密保问答需包含单行问题和文字答案")
        questions.append(SecurityQA(**item))
    return questions


def parse_imported_csv(
    csv_text: str,
    existing_entries: Iterable[AccountEntry] = (),
    default_category: str = "外部导入",
    existing_plain_entries: Iterable[AccountEntry] = (),
) -> Dict[str, Any]:
    """
    Parse mainstream password manager / browser CSV exports into AccountEntry instances.
    Automatically skips blank rows and exact duplicate credentials.
    """
    cleaned = (csv_text or "").lstrip("\ufeff\r\n")
    if not cleaned.strip():
        raise ValueError("CSV 文件内容为空")

    reader = csv.DictReader(io.StringIO(cleaned, newline=""), strict=True)
    if not reader.fieldnames:
        raise ValueError("无法识别 CSV 表头，请确认文件为标准逗号分隔格式")

    headers_lower = {str(h).strip().lower() for h in reader.fieldnames if h}
    if len(headers_lower) != len(reader.fieldnames) or "" in headers_lower:
        raise ValueError("CSV 表头含空列名或重复列名，请检查后重新导入")
    detected_format = _detect_source_format(headers_lower)
    native = detected_format == "MD-Vault CSV"

    recognized_any = headers_lower.intersection(
        {
            "name",
            "title",
            "account",
            "url",
            "login_uri",
            "username",
            "login_username",
            "login name",
            "password",
            "login_password",
            "标题",
            "账号",
            "登录账号",
            "密码",
            "登录密码",
        }
    )
    if not recognized_any:
        raise ValueError("未找到可识别的账号或密码列（支持 Chrome / Edge / Firefox / Bitwarden / 1Password / 通用 CSV）")

    known = [*existing_entries, *existing_plain_entries]
    seen_rows = {_row_key(e) for e in known}
    by_login = {login_key(e): e for e in known}
    rows = []
    imported: List[AccountEntry] = []
    skipped_duplicates = 0
    skipped_empty = 0
    protected_notes = 0
    fallback_cat = (default_category or "外部导入").strip() or "外部导入"

    for raw_row in reader:
        if not raw_row:
            skipped_empty += 1
            continue
        if None in raw_row:
            raise ValueError(f"CSV 第 {reader.line_num} 行列数超过表头，请检查引号和分隔符")
        row_lower = {
            str(k).strip().lower(): (v if v is not None else "")
            for k, v in raw_row.items()
            if k is not None
        }

        # Skip non-login Bitwarden items unless they carry credentials
        bw_type = _pick_col(row_lower, ("type",))
        url = _pick_col(
            row_lower,
            ("url", "login_uri", "website", "web site", "uri", "origin", "网址", "网址/入口"),
        )
        username = _pick_col(
            row_lower,
            ("username", "login_username", "login name", "user", "email", "登录账号", "账号", "用户名"),
        )
        password = row_lower.get("password") or row_lower.get("login_password") or row_lower.get("登录密码") or row_lower.get("密码") or ""
        title_raw = _pick_col(
            row_lower, ("title", "name", "account", "service", "标题", "条目名称", "名称")
        )
        notes = (
            row_lower.get("notes")
            or row_lower.get("note")
            or row_lower.get("comments")
            or row_lower.get("extra")
            or row_lower.get("备注")
            or row_lower.get("备注说明")
            or ""
        ).strip()

        if bw_type and bw_type.lower() not in ("login", "1") and not password and not username:
            skipped_empty += 1
            continue

        raw_private = row_lower.get("md_vault_private_fields", "")
        private_fields = {}
        if raw_private:
            try:
                private_fields = validate_private_fields(json.loads(raw_private))
            except ValueError as exc:
                raise ValueError(f"CSV 第 {reader.line_num} 行的私密字段无效: {exc}") from exc
        try:
            custom = validate_custom_fields(json.loads(row_lower.get("md_vault_custom_fields") or "{}"))
            questions = _parse_qa(row_lower.get("md_vault_security_questions") or "[]")
        except ValueError as exc:
            raise ValueError(f"CSV 第 {reader.line_num} 行的自定义字段或密保问答无效: {exc}") from exc
        protect_notes = bool(scan_plaintext_notes_risks(notes))
        if protect_notes:
            prior = private_fields.get(PRIVATE_NOTE)
            private_fields[PRIVATE_NOTE] = f"{prior}\n\n{notes}" if prior else notes
            notes = ""

        if not any([title_raw, username, password, url, notes, private_fields, questions, custom]):
            skipped_empty += 1
            continue

        inferred_host = _infer_platform_from_url(url)
        platform = _pick_col(row_lower, ("platform", "服务/平台", "平台"))
        if not native:
            platform = platform or title_raw or inferred_host
        title = title_raw or inferred_host or username or "未命名导入账号"

        category = (
            _pick_col(row_lower, ("category", "folder", "group", "分类", "所属分类"))
            or fallback_cat
        )
        if not native:
            category = re.sub(r"\s*/\s*", " · ", category).strip() or fallback_cat

        raw_tags = _pick_col(row_lower, ("tags", "标签", "分区/标签"))
        if "\n" in raw_tags or "\r" in raw_tags:
            raise ValueError(f"CSV 第 {reader.line_num} 行的标签不能包含换行")
        parts = (next(csv.reader([raw_tags], skipinitialspace=True, strict=True))
                 if native else re.split(r"[,，;；]+", raw_tags))
        tags = [t.strip() for t in parts if t.strip()]

        fav_raw = _pick_col(row_lower, ("favorite", "收藏", "星标")).lower()
        favorite = fav_raw in ("1", "true", "yes", "是", "y")

        totp_candidate = _pick_col(
            row_lower,
            ("totp_secret", "login_totp", "otpauth", "totp", "otp", "动态码密钥"),
        )
        valid_totp = ""
        two_fa_recovery = _pick_col(row_lower, ("two_fa_recovery", "2fa", "恢复码"))
        if totp_candidate:
            try:
                parse_totp_config(totp_candidate)
                valid_totp = totp_candidate
            except ValueError:
                # Preserve non-standard 2FA text inside encrypted two_fa_recovery so nothing is lost!
                two_fa_recovery = (
                    f"{two_fa_recovery}\n{totp_candidate}".strip()
                    if two_fa_recovery
                    else totp_candidate
                )

        try:
            expires_on = validate_expiry_date(_pick_col(row_lower, ("expires_on", "凭据到期日", "到期日期")))
            origins = validate_origins(json.loads(row_lower.get("md_vault_origins") or "[]"))
            aliases = validate_aliases(json.loads(row_lower.get("md_vault_aliases") or "[]"))
        except ValueError as exc:
            raise ValueError(f"CSV 第 {reader.line_num} 行的{exc}") from exc
        changed = _pick_col(row_lower, ("password_changed_at", "密码变更时间"))
        if changed and not parse_password_date(changed):
            raise ValueError(f"CSV 第 {reader.line_num} 行密码变更时间无效，请使用 YYYY-MM-DD HH:MM")
        entry = AccountEntry(
            category=category, title=title, platform=platform, tags=tags, favorite=favorite,
            username=username, password=password, url=url, totp_secret=valid_totp,
            two_fa_recovery=two_fa_recovery, notes=notes, private_fields=private_fields,
            custom_fields=custom, security_questions=questions,
            phone=_pick_col(row_lower, ("phone", "绑定手机", "手机号")),
            recovery_email=_pick_col(row_lower, ("recovery_email", "辅助邮箱")),
            login_via=_pick_col(row_lower, ("login_via", "第三方登录")),
            expires_on=expires_on, origins=origins, aliases=aliases,
            password_changed_at=(changed or None) if password else None,
            updated_at=_pick_col(row_lower, ("updated_at", "更新日期")) or now_timestamp(),
        )
        for attr in ("category", "title", "platform", "username", "url", "phone", "recovery_email", "login_via", "updated_at"):
            if "\n" in getattr(entry, attr) or "\r" in getattr(entry, attr):
                raise ValueError(f"CSV 第 {reader.line_num} 行的 {attr} 列不能包含换行")
        key = _row_key(entry)
        login = login_key(entry)
        existing = by_login.get(login)
        kind = "duplicate" if key in seen_rows else "conflict" if existing else "new"
        rows.append({
            "id": entry.id, "line": reader.line_num, "title": title, "username": username,
            "category": category, "kind": kind, "protected_notes": protect_notes,
            "has_private_fields": bool(private_fields),
            "origins": origins, "aliases": aliases,
            "different": [FIELD_LABELS[k] for k in changed_fields(existing, entry)] if kind == "conflict" else [],
        })
        if kind == "duplicate":
            skipped_duplicates += 1
            continue
        seen_rows.add(key)
        by_login.setdefault(login, entry)
        if protect_notes:
            protected_notes += 1
        imported.append(entry)

    return {
        "entries": imported,
        "rows": rows,
        "imported_count": len(imported),
        "skipped_duplicates": skipped_duplicates,
        "skipped_empty": skipped_empty,
        "protected_notes": protected_notes,
        "detected_source": detected_format,
        "detected_format": detected_format,
    }


def _export_tags(tags: List[str]) -> str:
    """Preserve commas within a tag using the same quoting rules as the enclosing CSV."""
    buf = io.StringIO()
    csv.writer(buf, lineterminator="").writerow(tags)
    return buf.getvalue()


def export_entries_to_csv(plain_entries: Iterable[AccountEntry]) -> str:
    """Serialize decrypted AccountEntry objects into a standard UTF-8 CSV string."""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_EXPORT_COLUMNS, lineterminator="\n")
    writer.writeheader()
    for ent in plain_entries:
        writer.writerow(
            {
                "category": ent.category,
                "title": ent.title,
                "platform": ent.platform,
                "username": ent.username,
                "password": ent.password,
                "totp_secret": ent.totp_secret,
                "url": ent.url,
                "md_vault_origins": json.dumps(ent.origins) if ent.origins else "",
                "md_vault_aliases": json.dumps(ent.aliases, ensure_ascii=False) if ent.aliases else "",
                "phone": ent.phone,
                "recovery_email": ent.recovery_email,
                "login_via": ent.login_via,
                "expires_on": ent.expires_on,
                "tags": _export_tags(ent.tags),
                "favorite": "1" if ent.favorite else "0",
                "two_fa_recovery": ent.two_fa_recovery,
                "notes": ent.notes,
                "md_vault_custom_fields": json.dumps(ent.custom_fields, ensure_ascii=False) if ent.custom_fields else "",
                "md_vault_security_questions": (
                    json.dumps([qa.model_dump() for qa in ent.security_questions], ensure_ascii=False)
                    if ent.security_questions else ""
                ),
                "md_vault_private_fields": (
                    json.dumps(ent.private_fields, ensure_ascii=False) if ent.private_fields else ""
                ),
                "password_changed_at": ent.password_changed_at,
                "updated_at": ent.updated_at,
            }
        )
    return buf.getvalue()
