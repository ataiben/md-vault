from __future__ import annotations

import base64
import csv
import json
import os
import re
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse
from uuid import uuid4

from core import desktop, global_search, quick_unlock
from core.browser_bridge import local_root, validate_origins
from core.browser_settings import BrowserLink
from core.crypto import (
    ACCOUNT_VERIFIER,
    PRIVATE_VERIFIER,
    VALID_VERIFIERS,
    VERIFIER_AAD,
    VERIFIER_PLAINTEXT,
    CryptoEngine,
    CryptoError,
    CryptoIntegrityError,
    InvalidMasterPasswordError,
    build_field_aad,
    is_v2_encrypted_token,
)
from core.health import (
    audit_vault_health,
    evaluate_password_strength,
    scan_plaintext_notes_risks,
    validate_master_password_policy,
)
from core.history import BackupPreview, FIELD_LABELS, changed_fields
from core.importer import (
    decode_csv_bytes,
    export_entries_to_csv,
    parse_imported_csv,
)
from core.markdown_codec import (
    decrypt_entry_for_view,
    dumps_vault,
    encrypt_entry_for_storage,
    loads_vault,
    redact_entry_for_list,
    seal_document_entries,
    upgrade_header,
)
from core.merge import ConflictMode, FieldConflict, merge_entries
from core.models import (
    AccountEntry,
    SecurityQA,
    VaultDocument,
    VaultHeader,
    generate_entry_id,
    now_timestamp,
    validate_aliases,
    validate_expiry_date,
    validate_private_fields,
)
from core.organization import compare_accounts, duplicate_groups, phonetic_terms
from core.password_gen import generate_password
from core.storage import ExternalConflictError, VaultStorage
from core.qr import decode_totp_image
from core.totp import (
    extract_totp_from_text, generate_totp_token, parse_totp_config, recovery_codes, recovery_notes,
    set_code_used,
)
from core.transfer import encode_backup, verify_backup, write_new_file
from core.updater import apply_update_and_prepare_restart, check_for_updates
from core.version import __version__


def _read_existing_vault(markdown: str) -> VaultDocument:
    doc = loads_vault(markdown)
    if bool(doc.header.salt) != bool(doc.header.verifier):
        raise ValueError("密码库头部缺少盐值或校验信息，请从完整备份恢复")
    # Plain Markdown headings also parse as categories and entries. Initializing
    # such a note would replace its unrecognized paragraphs with an empty vault.
    if not doc.header.salt and not any(
        e.username or e.password or e.totp_secret or e.two_fa_recovery or e.private_fields
        or e.security_questions or e.login_via or e.phone or e.recovery_email
        for e in doc.entries
    ):
        raise ValueError("未找到密码库头部或可识别的账号字段。请选择原密码库或加密备份。")
    return doc


def _build_starter_entries(crypto: CryptoEngine) -> tuple[List[str], List[AccountEntry]]:
    """Build helpful categorized starter templates for common account types."""
    categories = [
        "开发与云服务",
        "工作与个人邮箱",
        "常用软件与网站",
        "社交与娱乐",
    ]
    raw_entries = [
        AccountEntry(
            category="开发与云服务",
            title="GitHub · 个人主力账号（示例）",
            platform="GitHub",
            tags=["主力", "个人", "开源"],
            favorite=True,
            username="dev_demo@example.com",
            password="Demo#GitHub_2026!",
            recovery_email="backup_mail@example.com",
            url="https://github.com",
            two_fa_recovery="TOTP: JBSWY3DPEHPK3PXP\n备用码: RK9X-72LM-99PA-44QW",
            notes="已开启两步验证（内置 TOTP 动态口令演示）与通行密钥（Passkey）。\n可直接编辑此示例为您真实的账号，或删除此示例。",
        ),
        AccountEntry(
            category="工作与个人邮箱",
            title="Gmail · 个人核心主邮箱（示例）",
            platform="Google / Gmail",
            tags=["主力", "重要绑定"],
            favorite=True,
            username="my_main_mail@gmail.com",
            password="Demo#Gmail_Master_88!",
            phone="+86 138-0000-0000",
            recovery_email="backup_mail@outlook.com",
            url="https://mail.google.com",
            two_fa_recovery="1928 3746 / 5647 3829 / 9182 7364",
            notes="核心绑定邮箱，已开启 Authenticator 动态口令验证。",
        ),
        AccountEntry(
            category="开发与云服务",
            title="云服务 · 控制台管理号（示例）",
            platform="Cloud Console",
            tags=["工作", "运维"],
            favorite=False,
            username="ops_admin@example.com",
            password="Demo#Cloud_Ops_2026!",
            phone="+86 139-0000-0000",
            url="https://console.example.com",
            security_questions=[
                SecurityQA(question="你少年时代最好的朋友叫什么名字？", answer="Alex"),
                SecurityQA(question="你的第一份工作是在哪个城市？", answer="Shenzhen"),
                SecurityQA(question="你理想的工作是什么？", answer="Architect"),
            ],
            notes="用于日常云服务器与域名解析维护。",
        ),
        AccountEntry(
            category="社交与娱乐",
            title="Steam · 游戏娱乐账号（示例）",
            platform="Steam",
            tags=["个人", "娱乐"],
            favorite=False,
            username="player_demo",
            password="Demo#Steam_Play_2026!",
            recovery_email="my_main_mail@gmail.com",
            url="https://store.steampowered.com",
            notes="已绑定手机令牌 Steam Guard。",
        ),
    ]
    encrypted_entries = [encrypt_entry_for_storage(e, crypto) for e in raw_entries]
    return categories, encrypted_entries


class VaultApi:
    """In-process Python backend API exposed to the pywebview desktop window."""

    def __init__(self, project_root: Path):
        self._project_root = project_root
        self._storage = VaultStorage(project_root)
        self._crypto: Optional[CryptoEngine] = None
        self._doc: Optional[VaultDocument] = None
        self._base_doc: Optional[VaultDocument] = None
        self._window: Any = None
        self._window_controls = None
        self._global_search = None
        self._browser_link: Optional[BrowserLink] = None
        self._backup_preview: Optional[BackupPreview] = None
        self._transfer = None
        self._csv_preview = None
        self._undo = None
        self._duplicate_preview = None
        self._clipboard_timer: Optional[threading.Timer] = None
        self._clipboard_owner = None
        self._latest_update_info: Optional[Dict[str, Any]] = None
        self._lock = threading.RLock()

        self._storage.start_watching(self._notify_frontend_external_change)

    def _bind_window(self, window: Any) -> None:
        self._window = window
        window.events.minimized += lambda: self._on_background(minimized=True)

    def initialize_window(self) -> Dict[str, Any]:
        """Install the title-bar handler once the WebView can display the close prompt."""
        with self._lock:
            status = self.get_status()
            if self._window_controls is None:
                try:
                    self._window_controls = desktop.install(self._window, self._on_background, self.quit_app)
                except Exception as exc:
                    status["close_error"] = f"无法设置关闭行为，关闭窗口将退出程序。{exc}"
            status["close_supported"] = self._window_controls is not None
            status["prefs_error"] = self._storage.prefs_error
            return status

    def set_close_action(self, action: str) -> Dict[str, Any]:
        with self._lock:
            try:
                self._storage.set_close_action(action)
            except (ValueError, OSError) as exc:
                return {"ok": False, "error": str(exc)}
            return {"ok": True}

    def run_in_background(self) -> Dict[str, Any]:
        if self._window_controls is None:
            return {"ok": False, "error": "当前窗口不支持后台运行"}
        try:
            self._window_controls.background()
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True}

    def _on_background(self, force_lock: bool = False, *, minimized: bool = False) -> None:
        """Run off the GUI thread so WebView can process the resulting JS notification."""
        with self._lock:
            should_lock = self._doc is not None and (force_lock or self._storage.lock_on_minimize)
            if should_lock:
                self.lock_vault()
        if should_lock:
            self._window.evaluate_js(
                "window.onBackendAutoLocked('密码库已锁定'); void 0"
            )
        else:
            self._window.evaluate_js(f"window.onWindowHidden({json.dumps(minimized)}); void 0")

    def quit_app(self) -> None:
        """Detach the close-to-tray handler before an explicit quit or updater restart."""
        with self._lock:
            self._clear_owned_clipboard()
            if self._window_controls:
                self._window_controls.close()
                self._window_controls = None
            if self._global_search:
                self._global_search.close()
                self._global_search = None
        self._window.destroy()

    def _start_browser_link(self, resources: Path) -> None:
        self._browser_link = BrowserLink(local_root(), Path(sys.executable), resources, self._open_site_search)

    def _open_site_search(self, origin: str) -> bool:
        if self._window is None or not self._window.evaluate_js(f"window.onBrowserSearch({json.dumps(origin)})"):
            return False
        self._window.restore()
        self._window.show()
        return True

    def browser_settings(self) -> Dict[str, Any]:
        link = self._browser_link
        return {
            "available": link is not None, "pairs": link.pairs if link else {},
            "errors": link.errors if link else {},
        }

    def set_browser_pairing(self, browser: str, extension_id: str) -> Dict[str, Any]:
        with self._lock:
            if self._doc is None or self._browser_link is None:
                return {"ok": False, "error": "请在打包版客户端解锁后操作"}
            if not isinstance(extension_id, str):
                return {"ok": False, "error": "无效的扩展 ID"}
            try:
                self._browser_link.update(browser, extension_id)
                return {"ok": True, **self.browser_settings()}
            except (OSError, ValueError) as exc:
                return {"ok": False, "error": f"更新浏览器配对失败: {exc}"}

    def prepare_browser_extension(self, open_folder: bool) -> Dict[str, Any]:
        with self._lock:
            if self._doc is None or self._browser_link is None:
                return {"ok": False, "error": "请在打包版客户端解锁后操作"}
            try:
                folder = self._browser_link.prepare_extension(open_folder)
                return {"ok": True, "folder": str(folder)}
            except (OSError, subprocess.SubprocessError) as exc:
                return {"ok": False, "error": f"无法准备浏览器扩展: {exc}"}

    def _shutdown(self) -> None:
        self._clear_owned_clipboard()
        if self._browser_link:
            self._browser_link.close()
        if self._global_search:
            self._global_search.close()
        self._storage.stop_watching()

    def _notify_frontend_external_change(self) -> None:
        if self._window is not None:
            try:
                self._window.evaluate_js(
                    "window.onExternalVaultChanged && window.onExternalVaultChanged();"
                )
            except Exception:
                pass

    @staticmethod
    def _ensure_saved_tags(doc: VaultDocument) -> bool:
        """Initialize per-category saved_tags from existing entries if absent in frontmatter."""
        if doc.header.saved_tags is not None:
            return False
        seeded: Dict[str, List[str]] = {}
        for entry in doc.entries:
            cat = (entry.category or "未分类").strip()
            bucket = seeded.setdefault(cat, [])
            for t in entry.tags:
                clean_t = t.strip()
                if clean_t and clean_t not in bucket:
                    bucket.append(clean_t)
        doc.header.saved_tags = seeded
        return True

    @staticmethod
    def _merge_tags_into_saved(doc: VaultDocument, category: str, tags: List[str]) -> None:
        if doc.header.saved_tags is None:
            doc.header.saved_tags = {}
        bucket = doc.header.saved_tags.setdefault(category, [])
        for t in tags:
            clean_t = t.strip()
            if clean_t and clean_t not in bucket:
                bucket.append(clean_t)

    @staticmethod
    def _three_way_merge_docs(
        base: VaultDocument, local: VaultDocument, remote: VaultDocument, crypto: CryptoEngine,
        revision: str, choices: Dict[str, str],
    ) -> VaultDocument:
        merged_entries = merge_entries(base, local, remote, crypto, revision, choices)

        # Merge categories respecting deletions and additions on both sides
        base_cats = set(base.categories)
        deleted_remote_cats = base_cats - set(remote.categories)
        surviving_entry_cats = {e.category for e in merged_entries}

        merged_cats: List[str] = []
        for c in local.categories:
            if c in deleted_remote_cats and c not in surviving_entry_cats:
                continue
            if c not in merged_cats:
                merged_cats.append(c)
        for c in remote.categories:
            if c not in base_cats and c not in merged_cats:
                merged_cats.append(c)
        for e in merged_entries:
            if e.category not in merged_cats:
                merged_cats.append(e.category)

        # Merge saved quick tags
        base_tags = base.header.saved_tags or {}
        local_tags = local.header.saved_tags or {}
        remote_tags = remote.header.saved_tags or {}
        merged_saved_tags: Dict[str, List[str]] = {}
        all_tag_cats = list(dict.fromkeys([*local_tags.keys(), *remote_tags.keys()]))
        for cat_k in all_tag_cats:
            b_set = set(base_tags.get(cat_k, []))
            l_list = list(local_tags.get(cat_k, []))
            r_list = list(remote_tags.get(cat_k, []))
            deleted_in_remote = b_set - set(r_list)
            bucket: List[str] = [t for t in l_list if t not in deleted_in_remote]
            for t in r_list:
                if t not in b_set and t not in bucket:
                    bucket.append(t)
            if bucket:
                merged_saved_tags[cat_k] = bucket

        merged_header = local.header.model_copy(deep=True)
        if remote.header.vault_version > merged_header.vault_version:
            merged_header.vault_version = remote.header.vault_version
            merged_header.verifier = remote.header.verifier
        if (
            remote.header.vault_name != base.header.vault_name
            and local.header.vault_name == base.header.vault_name
        ):
            merged_header.vault_name = remote.header.vault_name
        merged_header.saved_tags = merged_saved_tags
        merged_header.updated_at = now_timestamp()

        merged = VaultDocument(
            header=merged_header,
            categories=merged_cats,
            entries=merged_entries,
        )
        upgrade_header(merged, crypto)
        return merged

    @staticmethod
    def _conflict_error_response(exc: ExternalConflictError) -> Dict[str, Any]:
        result = {"ok": False, "conflict": True, "external_changed": True, "error": str(exc)}
        if isinstance(exc, FieldConflict):
            result.update(field_conflicts=exc.conflicts, revision=exc.revision)
        return result

    def _read_external(self) -> tuple[VaultDocument, str, bool]:
        assert self._crypto is not None and self._doc is not None
        raw, revision = self._storage.read_snapshot()
        remote = loads_vault(raw)
        if not remote.header.verifier or remote.header.salt != self._doc.header.salt:
            raise CryptoIntegrityError("外部文件缺少验证信息或已更换主密码，请先锁定并重新解锁")
        if self._crypto.decrypt_token(remote.header.verifier, aad=VERIFIER_AAD) not in VALID_VERIFIERS:
            raise CryptoIntegrityError("外部密码库校验失败")
        return remote, revision, seal_document_entries(remote, self._crypto)

    def _resolve_external(
        self, candidate: VaultDocument, mode: ConflictMode
    ) -> tuple[VaultDocument, Optional[str], Optional[str]]:
        """Bind the pending write and its pre-edit snapshot to the same disk revision."""
        if mode == "abort":
            return candidate, None, None
        if mode not in ("merge", "overwrite") and not isinstance(mode, dict):
            raise ValueError("无法识别的冲突处理方式")
        if mode == "overwrite" and not self._storage.vault_path.exists():
            return candidate, "", None
        assert self._base_doc is not None and self._crypto is not None
        remote, revision, sealed = self._read_external()
        sealed_backup = dumps_vault(remote) if sealed else None
        if mode == "overwrite":
            return candidate, revision, sealed_backup
        choices = {}
        if isinstance(mode, dict):
            if mode.get("revision") != revision:
                raise ExternalConflictError("选择冲突字段期间文件再次变化，请重新合并")
            choices = mode.get("choices")
            if not isinstance(choices, dict) or any(v not in ("local", "remote") for v in choices.values()):
                raise ValueError("合并选项无效，请重新选择")
        merged = self._three_way_merge_docs(
            self._base_doc, candidate, remote, self._crypto, revision, choices
        )
        self._ensure_saved_tags(merged)
        return merged, revision, sealed_backup

    def _commit_doc_mutation(
        self, candidate_doc: VaultDocument, conflict_mode: ConflictMode = "abort"
    ) -> bool:
        """Accept a new baseline only after every conflict is settled and the disk write succeeds."""
        assert self._crypto is not None and self._crypto.is_unlocked
        mode = conflict_mode if isinstance(conflict_mode, dict) else (conflict_mode or "abort").strip().lower()
        candidate_doc, revision, backup = self._resolve_external(candidate_doc, mode)
        if candidate_doc.header.verifier and not is_v2_encrypted_token(candidate_doc.header.verifier):
            candidate_doc.header.verifier = self._crypto.encrypt_value(VERIFIER_PLAINTEXT, aad=VERIFIER_AAD)
            candidate_doc.header.vault_version = max(candidate_doc.header.vault_version, 2)
        upgrade_header(candidate_doc, self._crypto)
        candidate_doc.header.updated_at = now_timestamp()
        self._storage.write_markdown(
            dumps_vault(candidate_doc), expected_revision=revision, sealed_backup=backup
        )
        self._undo = self._duplicate_preview = None
        self._doc = candidate_doc
        self._base_doc = candidate_doc.model_copy(deep=True)
        return backup is not None

    def _serialize_unlocked_state(self, auto_sealed: bool = False) -> Dict[str, Any]:
        if self._doc is None or self._crypto is None or not self._crypto.is_unlocked:
            raise CryptoError("密码库尚未解锁")

        # On-demand (lazy) decryption: expose only metadata + presence flags to list/DOM state
        active = [e for e in self._doc.entries if e.status == "active"]
        redacted_entries = [
            {**redact_entry_for_list(e, crypto=self._crypto), "phonetic": phonetic_terms(e)}
            for e in active
        ]
        inactive = [
            e.model_dump(include={"id", "status", "title", "username", "category", "platform", "updated_at"})
            for e in self._doc.entries if e.status != "active"
        ]
        # Collect tag frequency preserving appearance order
        tag_counts: Dict[str, int] = {}
        for e in active:
            for t in e.tags:
                tag_counts[t] = tag_counts.get(t, 0) + 1

        categories: List[str] = list(self._doc.categories)
        for e in self._doc.entries:
            if e.category not in categories:
                categories.append(e.category)

        return {
            "ok": True,
            "is_unlocked": True,
            "app_version": __version__,
            "auto_check_updates": self._storage.auto_check_updates,
            "auto_lock_minutes": self._storage.auto_lock_minutes,
            "lock_on_minimize": self._storage.lock_on_minimize,
            "vault_path": str(self._storage.vault_path),
            "vault_name": self._doc.header.vault_name,
            "vault_version": self._doc.header.vault_version,
            "updated_at": self._doc.header.updated_at,
            "categories": categories,
            "entries": redacted_entries,
            "inactive": inactive,
            "duplicate_groups": duplicate_groups(active),
            "tag_counts": tag_counts,
            "saved_tags": dict(self._doc.header.saved_tags or {}),
            "auto_sealed": auto_sealed,
            "external_changed": self._storage.external_changed,
        }

    def get_status(self) -> Dict[str, Any]:
        """Return initial boot status of the vault."""
        with self._lock:
            exists = self._storage.exists()
            issue = ""
            vault_name = "我的账号密码库"
            doc = self._doc
            if self._doc is not None:
                vault_name = self._doc.header.vault_name
            elif exists:
                try:
                    doc = _read_existing_vault(self._storage.read_markdown())
                    vault_name = doc.header.vault_name
                except OSError as exc:
                    issue = self._storage.open_error or f"无法读取文件，请检查同步状态和权限。{exc}"
                except UnicodeDecodeError:
                    issue = "文件不是 UTF-8 格式的 Markdown 密码库，请核对文件。"
                except ValueError as exc:
                    issue = str(exc)
            else:
                try:
                    issue = self._storage.missing_reason()
                except OSError as exc:
                    issue = f"无法检查密码库位置，请检查磁盘权限。{exc}"
            return {
                "ok": True,
                "exists": exists,
                "vault_issue": issue,
                "quick_unlock": quick_unlock.status(doc.header.salt if doc else ""),
                "quick_search_shortcut": self._storage.quick_search_shortcut,
                "close_action": self._storage.close_action,
                "global_search_enabled": self._storage.global_search_enabled,
                "continuous_login": self._storage.continuous_login,
                "global_search_supported": sys.platform in ("win32", "darwin"),
                "is_unlocked": bool(self._crypto and self._crypto.is_unlocked),
                "app_version": __version__,
                "auto_check_updates": self._storage.auto_check_updates,
                "auto_lock_minutes": self._storage.auto_lock_minutes,
                "lock_on_minimize": self._storage.lock_on_minimize,
                "vault_path": str(self._storage.vault_path),
                "vault_name": vault_name,
                "external_changed": self._storage.external_changed,
            }

    def set_quick_search_shortcut(
        self, shortcut: str, global_enabled: Optional[bool] = None, continuous: Optional[bool] = None
    ) -> Dict[str, Any]:
        # Ctrl / Command is implied on each platform.
        if not isinstance(shortcut, str) or not re.fullmatch(r"(Shift[+])?[A-Z0-9]", shortcut):
            return {"ok": False, "error": "请使用字母或数字组合键"}
        if shortcut in {
            "F", "N", "S", "L", "A", "C", "V", "X", "Z", "Y", "W", "Q", "R",
            "Shift+V", "Shift+Z", "Shift+R", "Shift+W", "Shift+Q",
        }:
            return {"ok": False, "error": "该快捷键已保留，请换一个组合"}
        if global_enabled is not None and not isinstance(global_enabled, bool):
            return {"ok": False, "error": "系统快捷键开关必须是布尔值"}
        with self._lock:
            saved = self._storage.global_search_enabled
            enabled = saved if global_enabled is None else global_enabled
            follow = self._storage.continuous_login if continuous is None else bool(continuous)
            new_registration = None
            if enabled and self._global_search is None:
                if self._window is None:
                    return {"ok": False, "error": "桌面窗口尚未就绪"}
                try:
                    new_registration = global_search.register(self._window, self._on_background)
                except OSError as exc:
                    return {"ok": False, "error": f"无法开启全局快捷键。{exc}"}
            try:
                if (enabled != saved or shortcut != self._storage.quick_search_shortcut
                        or follow != self._storage.continuous_login):
                    self._storage.set_quick_search_shortcut(shortcut, enabled, follow)
            except OSError as exc:
                if new_registration:
                    new_registration.close()
                return {"ok": False, "error": str(exc)}
            if new_registration:
                self._global_search = new_registration
            if not enabled and self._global_search:
                self._global_search.close()
                self._global_search = None
            return {"ok": True}

    def set_login_window(self, compact: bool) -> Dict[str, Any]:
        if not self._window_controls:
            return {"ok": False, "error": "当前系统不支持置顶小窗"}
        if compact and self._doc is None:
            return {"ok": False, "error": "密码库已锁定"}
        try:
            self._window_controls.compact(compact)
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": f"无法切换窗口大小：{exc}"}

    def finish_global_search(self, return_focus: bool) -> None:
        if self._global_search:
            self._global_search.finish(return_focus)

    def set_auto_lock_prefs(
        self, auto_lock_minutes: int, lock_on_minimize: bool = False
    ) -> Dict[str, Any]:
        """Configure idle auto-lock timeout (minutes, 0 = disabled) and lock-on-minimize."""
        with self._lock:
            try:
                self._storage.set_auto_lock(auto_lock_minutes, lock_on_minimize)
            except OSError as exc:
                return {"ok": False, "error": str(exc)}
            return {
                "ok": True,
                "auto_lock_minutes": self._storage.auto_lock_minutes,
                "lock_on_minimize": self._storage.lock_on_minimize,
            }

    def check_password_strength(
        self, password: str, username: str = ""
    ) -> Dict[str, Any]:
        """Evaluate password entropy and strength label without persisting anything."""
        return {"ok": True, **evaluate_password_strength(password or "", username=username or "")}

    def create_vault(
        self,
        master_password: str,
        vault_name: str = "我的账号密码库",
        use_starter_template: bool = True,
    ) -> Dict[str, Any]:
        """Initialize a brand-new encrypted single-file Markdown vault."""
        with self._lock:
            pwd = master_password or ""
            policy_err = validate_master_password_policy(pwd)
            if policy_err:
                return {"ok": False, "error": policy_err}

            engine, salt_b64, verifier = CryptoEngine.create_new(pwd)
            clean_name = (vault_name or "我的账号密码库").strip()

            if use_starter_template:
                categories, entries = _build_starter_entries(engine)
            else:
                categories = ["开发与云服务", "工作与个人邮箱", "常用软件与网站"]
                entries = []

            doc = VaultDocument(
                header=VaultHeader(
                    vault_version=2,
                    vault_name=clean_name,
                    salt=salt_b64,
                    verifier=verifier,
                    saved_tags=None,
                    updated_at=now_timestamp(),
                ),
                categories=categories,
                entries=entries,
            )
            self._ensure_saved_tags(doc)
            md_text = dumps_vault(doc)
            try:
                if self._storage.exists():
                    raise FileExistsError("目标已存在，请打开已有库或选择空文件")
                if self._storage.missing_reason():
                    raise OSError("请先检查原密码库，或明确选择新文件位置再建库")
                self._storage.write_markdown(md_text)
            except (OSError, ExternalConflictError) as exc:
                engine.lock()
                return {"ok": False, "error": f"创建密码库失败: {exc}"}
            self._storage.start_watching(self._notify_frontend_external_change)

            self._crypto = engine
            self._doc = doc
            self._base_doc = doc.model_copy(deep=True)
            return self._opened_state()

    def _opened_state(self, auto_sealed: bool = False) -> Dict[str, Any]:
        self._transfer = None
        result = self._serialize_unlocked_state(auto_sealed)
        try:
            self._storage.mark_vault_opened()
        except OSError as exc:
            result["warning"] = f"已打开，但未能记住此密码库。{exc}"
        return result

    def unlock_vault(self, master_password: str) -> Dict[str, Any]:
        """Unlock existing Markdown vault and auto-seal any plaintext credentials."""
        with self._lock:
            if not self._storage.exists():
                return {"ok": False, "error": "当前路径下尚未创建密码库文件"}

            try:
                raw_md, revision = self._storage.read_snapshot()
                doc = _read_existing_vault(raw_md)
            except (OSError, ValueError) as exc:
                return {"ok": False, "error": f"解析 Markdown 文件失败: {exc}"}

            # Support unlocking a hand-crafted Markdown file that hasn't initialized salt/verifier yet
            if not doc.header.salt:
                policy_error = validate_master_password_policy(master_password)
                if policy_error:
                    return {"ok": False, "error": policy_error}
                engine, salt_b64, verifier = CryptoEngine.create_new(master_password)
                doc.header.salt = salt_b64
                doc.header.verifier = verifier
                return self._finish_unlock(doc, engine, revision, initializing=True)

            try:
                engine = CryptoEngine.unlock_existing(
                    master_password=master_password,
                    salt_b64=doc.header.salt,
                    verifier_token=doc.header.verifier,
                    iterations=doc.header.kdf_iterations,
                )
            except InvalidMasterPasswordError as exc:
                return {"ok": False, "error": str(exc)}
            except CryptoError as exc:
                return {"ok": False, "error": f"加密校验异常: {exc}"}

            return self._finish_unlock(doc, engine, revision)

    def _finish_unlock(
        self, doc: VaultDocument, engine: CryptoEngine, revision: str, initializing: bool = False
    ) -> Dict[str, Any]:
        # Verify entries can decrypt cleanly & auto-seal any external plaintext edits
        try:
            was_sealed = seal_document_entries(doc, engine)
            for entry in doc.entries:
                decrypt_entry_for_view(entry, engine)
        except CryptoError as exc:
            engine.lock()
            return {"ok": False, "error": f"部分加密字段损坏或与当前主密码不匹配: {exc}"}

        tags_seeded = self._ensure_saved_tags(doc)
        if initializing or was_sealed or tags_seeded:
            doc.header.updated_at = now_timestamp()
            try:
                content = dumps_vault(doc)
                self._storage.write_markdown(
                    content, expected_revision=revision,
                    sealed_backup=content if initializing or was_sealed else None,
                )
            except (OSError, ValueError, ExternalConflictError) as exc:
                engine.lock()
                return {"ok": False, "error": f"无法保存密码库，请重新解锁: {exc}"}
        else:
            self._storage.accept_revision(revision)

        self._crypto = engine
        self._doc = doc
        self._base_doc = doc.model_copy(deep=True)
        return self._opened_state(auto_sealed=initializing or was_sealed)

    def unlock_with_device(self) -> Dict[str, Any]:
        with self._lock:
            if self._doc is not None:
                return {"ok": False, "error": "密码库已解锁"}
            try:
                raw, revision = self._storage.read_snapshot()
                doc = loads_vault(raw)
                if not doc.header.verifier or not doc.header.salt:
                    return {"ok": False, "error": "请先使用主密码初始化密码库"}
                engine = quick_unlock.unlock(doc.header)
                if self._storage.read_snapshot()[1] != revision:
                    engine.lock()
                    return {"ok": False, "error": "验证期间密码库已变化，请重新解锁"}
            except subprocess.TimeoutExpired:
                return {"ok": False, "error": "系统验证超时，请输入主密码"}
            except (OSError, ValueError, CryptoError) as exc:
                return {"ok": False, "error": f"快捷解锁未完成，请使用主密码。{exc}"}
            return self._finish_unlock(doc, engine, revision)

    def configure_quick_unlock(
        self, enabled: bool, automatic: bool, master_password: str = ""
    ) -> Dict[str, Any]:
        with self._lock:
            if self._doc is None or self._crypto is None:
                return {"ok": False, "error": "请先解锁密码库"}
            header = self._doc.header
            try:
                if not enabled:
                    quick_unlock.disable(header.salt)
                elif quick_unlock.status(header.salt)["enabled"]:
                    quick_unlock.set_automatic(header.salt, automatic)
                else:
                    verified = CryptoEngine.unlock_existing(
                        master_password, header.salt, header.verifier, header.kdf_iterations
                    )
                    try:
                        quick_unlock.enable(header, verified, automatic)
                    finally:
                        verified.lock()
            except subprocess.TimeoutExpired:
                return {"ok": False, "error": "系统验证超时"}
            except (OSError, ValueError, CryptoError) as exc:
                return {"ok": False, "error": f"快捷解锁设置失败。{exc}"}
            return {"ok": True, "quick_unlock": quick_unlock.status(header.salt)}

    def lock_vault(self) -> Dict[str, Any]:
        """Lock vault and purge key and entries from memory."""
        with self._lock:
            if self._crypto is not None:
                self._crypto.lock()
                self._crypto = None
            self._doc = None
            self._base_doc = None
            self._backup_preview = None
            self._transfer = None
            self._csv_preview = None
            self._undo = self._duplicate_preview = None
            return self.get_status()

    def reload_from_disk(self) -> Dict[str, Any]:
        """Re-parse the .md file from disk while unlocked (handling external editor changes)."""
        with self._lock:
            if self._crypto is None or not self._crypto.is_unlocked:
                return {"ok": False, "error": "密码库已锁定，请先解锁"}
            try:
                doc, revision, was_sealed = self._read_external()
                for entry in doc.entries:
                    decrypt_entry_for_view(entry, self._crypto)
                tags_seeded = self._ensure_saved_tags(doc)
                if was_sealed or tags_seeded:
                    doc.header.updated_at = now_timestamp()
                    content = dumps_vault(doc)
                    self._storage.write_markdown(
                        content, expected_revision=revision, sealed_backup=content if was_sealed else None,
                    )
                else:
                    self._storage.accept_revision(revision)
                self._undo = self._duplicate_preview = None
                self._doc = doc
                self._base_doc = doc.model_copy(deep=True)
                return self._serialize_unlocked_state(auto_sealed=was_sealed)
            except Exception as exc:
                return {"ok": False, "error": f"重新读取本地文件失败: {exc}"}

    def list_backups(self, entry_id: str = "") -> Dict[str, Any]:
        """With an entry ID, show only versions relevant to that account."""
        with self._lock:
            if self._doc is None or self._crypto is None or not self._crypto.is_unlocked:
                return {"ok": False, "error": "密码库已锁定"}
            self._backup_preview = None
            current = self._find_entry(entry_id) if entry_id else None
            if entry_id and not current:
                return {"ok": False, "error": "账号已不存在，请从历史快照中找回"}
            live = decrypt_entry_for_view(current, self._crypto) if current else None
            last = live
            enriched = []
            for item in self._storage.list_backups():
                try:
                    parsed = loads_vault(self._storage.read_backup_markdown(item["filename"]))
                    item["entry_count"] = len(parsed.entries)
                    item["requires_password"] = parsed.header.salt != self._doc.header.salt
                    if live:
                        old = next((e for e in parsed.entries if e.id == entry_id), None)
                        if not old:
                            continue
                        if not item["requires_password"]:
                            plain = decrypt_entry_for_view(old, self._crypto)
                            if not changed_fields(last, plain):
                                continue
                            last = plain
                            fields = changed_fields(live, plain)
                            if not fields:
                                continue
                            item["fields"] = [FIELD_LABELS[k] for k in fields]
                except (OSError, ValueError, CryptoError) as exc:
                    item["error"] = f"快照无法读取（{type(exc).__name__}）"
                enriched.append(item)
            return {"ok": True, "backups": enriched}

    def preview_backup(self, filename: str, backup_password: str = "") -> Dict[str, Any]:
        """Authenticate a snapshot and describe changes without exposing secret values."""
        with self._lock:
            if self._doc is None or self._crypto is None or not self._crypto.is_unlocked:
                return {"ok": False, "error": "密码库已锁定"}
            self._backup_preview = None
            try:
                snapshot = loads_vault(self._storage.read_backup_markdown(filename))
                if snapshot.header.salt and snapshot.header.salt != self._doc.header.salt and not backup_password:
                    return {"ok": False, "requires_backup_password": True, "error": "请输入创建快照时的主密码"}
                preview = BackupPreview(filename, self._doc, snapshot)
                changes = preview.verify(self._crypto, backup_password)
            except InvalidMasterPasswordError:
                return {"ok": False, "requires_backup_password": True, "error": "历史主密码不正确或快照校验失败"}
            except (OSError, ValueError, CryptoError) as exc:
                return {"ok": False, "error": f"无法验证该快照: {exc}"}
            self._backup_preview = preview
            return {
                "ok": True, "preview_id": preview.preview_id, "changes": changes,
                "entry_count": len(snapshot.entries), "vault_name": snapshot.header.vault_name,
            }

    def restore_backup(
        self, filename: str, entry_id: str = "", password_only: bool = False, preview_id: str = ""
    ) -> Dict[str, Any]:
        """Restore the verified snapshot version the user inspected, or verify a direct restore."""
        with self._lock:
            if self._doc is None or self._crypto is None or not self._crypto.is_unlocked:
                return {"ok": False, "error": "密码库已锁定"}
            if not isinstance(entry_id, str) or not isinstance(password_only, bool):
                return {"ok": False, "error": "无效的恢复范围"}
            if not preview_id:
                result = self.preview_backup(filename)
                if not result["ok"]:
                    return result
                preview_id = result["preview_id"]
            preview = self._backup_preview
            if (not preview or preview.preview_id != preview_id or preview.filename != filename
                    or preview.current is not self._doc):
                return {"ok": False, "error": "预览已失效，请重新选择快照"}
            try:
                candidate = preview.candidate(entry_id, password_only)
                self._ensure_saved_tags(candidate)
                if entry_id and not password_only:
                    restored = next(e for e in candidate.entries if e.id == entry_id)
                    self._merge_tags_into_saved(candidate, restored.category, restored.tags)
                self._commit_doc_mutation(candidate)
            except ExternalConflictError as exc:
                return self._conflict_error_response(exc)
            except (OSError, ValueError, CryptoError) as exc:
                return {"ok": False, "error": f"恢复快照失败: {exc}"}
            self._backup_preview = None
            return {**self._serialize_unlocked_state(), "restored": True, "saved_id": entry_id}

    def get_vault_data(self) -> Dict[str, Any]:
        """Return unlocked metadata state (with sensitive secrets redacted for on-demand access)."""
        with self._lock:
            try:
                return self._serialize_unlocked_state()
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

    def _find_entry(self, entry_id: str) -> Optional[AccountEntry]:
        if self._doc is None:
            return None
        target = (entry_id or "").strip()
        for ent in self._doc.entries:
            if ent.id == target and ent.status == "active":
                return ent
        return None

    def _resolve_entry_totp_secret(self, entry: AccountEntry) -> tuple[str, str]:
        """
        Resolve effective TOTP secret for a single entry.
        Prefers dedicated entry.totp_secret; falls back to extracting a valid Base32 / otpauth://
        seed from entry.two_fa_recovery so existing accounts work immediately without re-editing.
        Returns (secret_str, source_field) where source_field is 'totp_secret', 'two_fa_recovery', or ''.
        """
        assert self._crypto is not None and self._crypto.is_unlocked
        if entry.totp_secret and entry.totp_secret.strip():
            raw = self._crypto.decrypt_if_needed(
                entry.totp_secret, aad=build_field_aad(entry.id, "totp_secret")
            )
            if raw.strip():
                return raw.strip(), "totp_secret"

        if entry.two_fa_recovery and entry.two_fa_recovery.strip():
            two_fa_plain = self._crypto.decrypt_if_needed(
                entry.two_fa_recovery, aad=build_field_aad(entry.id, "two_fa_recovery")
            )
            extracted = extract_totp_from_text(two_fa_plain)
            if extracted:
                return extracted, "two_fa_recovery"

        return "", ""

    def _decrypt_single_field(self, entry: AccountEntry, field_key: str) -> str:
        assert self._crypto is not None and self._crypto.is_unlocked
        key = (field_key or "").strip()
        if key == "pending_password":
            if not entry.pending_password:
                raise ValueError("没有待确认的新密码")
            return self._crypto.decrypt_token(entry.pending_password, aad=build_field_aad(entry.id, key))
        if key == "password":
            return self._crypto.decrypt_if_needed(
                entry.password, aad=build_field_aad(entry.id, "password")
            )
        if key in ("totp", "totp_secret"):
            secret_raw, _ = self._resolve_entry_totp_secret(entry)
            return secret_raw
        if key in ("2fa", "two_fa_recovery"):
            return self._crypto.decrypt_if_needed(
                entry.two_fa_recovery, aad=build_field_aad(entry.id, "two_fa_recovery")
            )
        if key == "recovery_text":
            text = self._decrypt_single_field(entry, "2fa")
            return recovery_notes(text, None if entry.totp_secret else extract_totp_from_text(text))
        if key.startswith("recovery:"):
            index = int(key[len("recovery:"):])
            codes = recovery_codes(self._decrypt_single_field(entry, "2fa"))
            if not 0 <= index < len(codes):
                raise ValueError("未找到这条恢复码")
            return codes[index][1]
        if key.startswith("private:"):
            name = key[len("private:"):]
            if name not in entry.private_fields:
                raise ValueError("未找到私密字段")
            return self._crypto.decrypt_token(
                entry.private_fields[name], aad=build_field_aad(entry.id, key)
            )
        if key.startswith("qa_"):
            try:
                idx = int(key.split("_", 1)[1])
            except ValueError as exc:
                raise ValueError("无效的密保问题索引") from exc
            if idx < 0 or idx >= len(entry.security_questions):
                raise ValueError("密保问题索引超出范围")
            return self._crypto.decrypt_if_needed(
                entry.security_questions[idx].answer,
                aad=build_field_aad(entry.id, "security_qa"),
            )
        raise ValueError(f"不支持的加密字段标识: {key}")

    def reveal_entry_secret(self, entry_id: str, field_key: str) -> Dict[str, Any]:
        """Decrypt a single sensitive field on demand when user clicks the eye button."""
        with self._lock:
            if self._doc is None or self._crypto is None or not self._crypto.is_unlocked:
                return {"ok": False, "error": "密码库已锁定"}
            entry = self._find_entry(entry_id)
            if entry is None:
                return {"ok": False, "error": "未找到对应账号记录"}
            try:
                plain_val = self._decrypt_single_field(entry, field_key)
                return {"ok": True, "entry_id": entry.id, "field_key": field_key, "value": plain_val}
            except Exception as exc:
                return {"ok": False, "error": f"解密字段失败: {exc}"}

    def copy_entry_secret(
        self, entry_id: str, field_key: str, auto_clear_seconds: int = 30
    ) -> Dict[str, Any]:
        """
        Decrypt a single sensitive field in Python and copy directly to OS clipboard
        with privacy shielding, without ever sending the plaintext secret to WebView JS.
        """
        with self._lock:
            if self._doc is None or self._crypto is None or not self._crypto.is_unlocked:
                return {"ok": False, "error": "密码库已锁定"}
            entry = self._find_entry(entry_id)
            if entry is None:
                return {"ok": False, "error": "未找到对应账号记录"}
            try:
                plain_val = self._decrypt_single_field(entry, field_key)
            except Exception as exc:
                return {"ok": False, "error": f"解密字段失败: {exc}"}
            if not plain_val:
                return {"ok": False, "error": "该字段内容为空"}
            return self.copy_to_clipboard(
                plain_val, auto_clear_seconds=max(0, int(auto_clear_seconds)), sensitive=True
            )

    @staticmethod
    def _editor_two_fa(totp: str, recovery: str) -> str:
        if not totp or extract_totp_from_text(recovery) == totp:
            return recovery
        return f"TOTP: {totp}\n{recovery}" if recovery else totp

    def get_entry_for_edit(self, entry_id: str) -> Dict[str, Any]:
        """Decrypt and return a single entry payload when entering edit/duplicate mode."""
        with self._lock:
            if self._doc is None or self._crypto is None or not self._crypto.is_unlocked:
                return {"ok": False, "error": "密码库已锁定"}
            entry = self._find_entry(entry_id)
            if entry is None:
                return {"ok": False, "error": "未找到对应账号记录"}
            try:
                decrypted = decrypt_entry_for_view(entry, self._crypto).model_dump(exclude={"pending_password"})
                decrypted["has_pending_password"] = bool(entry.pending_password)
                decrypted["two_fa_recovery"] = self._editor_two_fa(
                    decrypted["totp_secret"].strip(), decrypted["two_fa_recovery"].strip()
                )
                decrypted["totp_secret"] = ""
                return {"ok": True, "entry": decrypted}
            except Exception as exc:
                return {"ok": False, "error": f"读取编辑数据失败: {exc}"}

    def import_totp_qr(self, current: str, pasted: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            session = self._crypto
            if session is None or not session.is_unlocked:
                return {"ok": False, "error": "密码库已锁定"}
        try:
            if pasted is None:
                if self._window is None:
                    return {"ok": False, "error": "窗口尚未就绪"}
                import webview

                picker = webview.FileDialog.OPEN if hasattr(webview, "FileDialog") else webview.OPEN_DIALOG
                selected = self._window.create_file_dialog(
                    picker, allow_multiple=False, file_types=("二维码图片 (*.png;*.jpg;*.jpeg;*.webp;*.bmp)",),
                )
                if not selected:
                    return {"ok": False, "cancelled": True}
                source = Path(selected[0] if isinstance(selected, (list, tuple)) else selected)
            else:
                if not isinstance(pasted, str) or not pasted or len(pasted) > 45_000_000:
                    raise ValueError("图片无效或过大，请裁剪后重试")
                source = base64.b64decode(pasted, validate=True)
            uri = decode_totp_image(source)
        except ImportError as exc:
            return {"ok": False, "error": f"缺少二维码依赖，请安装 requirements.txt 中的 Pillow 和 zxing-cpp。{exc}"}
        except (OSError, ValueError, RuntimeError) as exc:
            return {"ok": False, "error": f"二维码读取失败: {exc}"}
        with self._lock:
            if self._crypto is not session or not session.is_unlocked:
                return {"ok": False, "error": "已锁定或切换密码库，请重新选择图片"}
            previous = extract_totp_from_text(current)
            lines = current.splitlines()
            if previous:
                for i, line in enumerate(lines):
                    if previous in line and extract_totp_from_text(line) == previous:
                        lines[i] = line.replace(previous, uri, 1)
                        break
            else:
                lines.insert(0, uri)
            return {"ok": True, "value": "\n".join(lines), "replacing": bool(previous)}

    def mark_recovery_code(
        self, entry_id: str, index: int, used: bool, conflict_mode: ConflictMode = "abort"
    ) -> Dict[str, Any]:
        with self._lock:
            if self._doc is None or self._crypto is None or not self._crypto.is_unlocked:
                return {"ok": False, "error": "密码库已锁定"}
            if type(index) is not int or index < 0 or not isinstance(used, bool):
                return {"ok": False, "error": "无效的恢复码标记"}
            candidate = self._doc.model_copy(deep=True)
            entry = next((e for e in candidate.entries if e.id == entry_id), None)
            if not entry:
                return {"ok": False, "error": "未找到对应账号"}
            try:
                text = set_code_used(self._decrypt_single_field(entry, "2fa"), index, used)
                entry.two_fa_recovery = self._crypto.encrypt_value(
                    text, aad=build_field_aad(entry.id, "two_fa_recovery")
                )
                entry.updated_at = now_timestamp()
                sealed = self._commit_doc_mutation(candidate, conflict_mode)
            except ExternalConflictError as exc:
                return self._conflict_error_response(exc)
            except (OSError, ValueError, CryptoError) as exc:
                return {"ok": False, "error": f"更新恢复码失败: {exc}"}
            return self._serialize_unlocked_state(sealed)

    def preview_totp_secret(self, raw_secret: str) -> Dict[str, Any]:
        """Validate unified 2FA/TOTP text in the editor form and preview live code if a TOTP seed is present."""
        cleaned = (raw_secret or "").strip()
        if not cleaned:
            return {"ok": False, "empty": True}
        if cleaned.lower().startswith("otpauth://"):
            try:
                token_info = generate_totp_token(cleaned.splitlines()[0])
                return {"ok": True, **token_info}
            except ValueError as exc:
                return {"ok": False, "invalid_uri": True, "error": str(exc)}
        extracted = extract_totp_from_text(cleaned)
        if extracted:
            try:
                token_info = generate_totp_token(extracted)
                return {"ok": True, **token_info}
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
        return {"ok": False, "backup_only": True}

    def get_entry_totp(self, entry_id: str) -> Dict[str, Any]:
        """Compute current RFC 6238 TOTP code & countdown for an entry without exposing its secret."""
        with self._lock:
            if self._doc is None or self._crypto is None or not self._crypto.is_unlocked:
                return {"ok": False, "error": "密码库已锁定"}
            entry = self._find_entry(entry_id)
            if entry is None:
                return {"ok": False, "error": "未找到对应账号记录"}
            try:
                secret_raw, source_field = self._resolve_entry_totp_secret(entry)
                if not secret_raw:
                    return {"ok": False, "no_totp": True, "error": "该账号尚未配置 TOTP 密钥"}
                token_info = generate_totp_token(secret_raw)
                return {
                    "ok": True,
                    "entry_id": entry.id,
                    "source": source_field,
                    **token_info,
                }
            except Exception as exc:
                return {"ok": False, "error": f"生成动态验证码失败: {exc}"}

    def copy_entry_totp(
        self, entry_id: str, auto_clear_seconds: int = 30, avoid_expiring: bool = False
    ) -> Dict[str, Any]:
        """Let the UI offer a fresh token before writing a nearly expired code."""
        with self._lock:
            res = self.get_entry_totp(entry_id)
            if not res.get("ok"):
                return res
            if avoid_expiring and res["expires_at"] - time.time() < 5:
                return {"ok": False, "expiring": True, "expires_at": res["expires_at"]}
            copy_res = self.copy_to_clipboard(
                res["code"], auto_clear_seconds=max(0, int(auto_clear_seconds)), sensitive=True
            )
        if not copy_res.get("ok"):
            return copy_res
        return {"ok": True, "remaining": res.get("remaining"), "period": res.get("period")}

    def manage_password_change(self, entry_id: str, action: str, value: str = "") -> Dict[str, Any]:
        """Keep both encrypted passwords until the user explicitly confirms the site change."""
        with self._lock:
            if self._doc is None or self._crypto is None:
                return {"ok": False, "error": "密码库已锁定"}
            candidate = self._doc.model_copy(deep=True)
            entry = next((e for e in candidate.entries if e.id == entry_id and e.status == "active"), None)
            if entry is None:
                return {"ok": False, "error": "未找到对应账号"}
            try:
                if action == "stage":
                    if entry.pending_password:
                        raise ValueError("已有待确认的新密码，请先确认或放弃上一次修改")
                    if not value or value == self._decrypt_single_field(entry, "password"):
                        raise ValueError("新密码不能为空或与当前密码相同")
                    entry.pending_password = self._crypto.encrypt_value(
                        value, aad=build_field_aad(entry.id, "pending_password")
                    )
                elif action in ("confirm", "discard"):
                    if not entry.pending_password:
                        raise ValueError("没有待确认的新密码")
                    if action == "confirm":
                        plain = self._decrypt_single_field(entry, "pending_password")
                        entry.password = self._crypto.encrypt_value(
                            plain, aad=build_field_aad(entry.id, "password")
                        )
                        entry.password_changed_at = now_timestamp()
                    entry.pending_password = ""
                else:
                    raise ValueError("未知的改密操作")
                entry.updated_at = now_timestamp()
                # A stale confirmation should never apply to a different pending password.
                self._commit_doc_mutation(candidate)
            except ExternalConflictError:
                return {"ok": False, "error": "密码库已被外部修改，请先同步并核对待确认密码"}
            except (OSError, ValueError, CryptoError) as exc:
                return {"ok": False, "error": f"无法保存改密操作：{exc}"}
            return self._serialize_unlocked_state()

    def save_entry(
        self,
        payload: Dict[str, Any],
        conflict_mode: ConflictMode = "abort",
        allow_risky_notes: bool = False,
    ) -> Dict[str, Any]:
        """Create or update an account entry and persist to the single Markdown file."""
        with self._lock:
            if self._doc is None or self._crypto is None or not self._crypto.is_unlocked:
                return {"ok": False, "error": "密码库已锁定"}

            title = str(payload.get("title", "")).strip()
            if not title:
                return {"ok": False, "error": "请填写账号条目名称（例如：GitHub · 个人主力账号）"}

            totp_secret = str(payload.get("totp_secret", "")).strip()
            if totp_secret:
                try:
                    parse_totp_config(totp_secret)
                except ValueError as exc:
                    return {"ok": False, "error": f"TOTP 动态码配置无效：{exc}"}

            notes_text = str(payload.get("notes", "")).rstrip()
            allow_notes = bool(allow_risky_notes or payload.get("allow_risky_notes", False))
            if notes_text and not allow_notes:
                risks = scan_plaintext_notes_risks(notes_text)
                if risks:
                    return {
                        "ok": False,
                        "notes_warning": True,
                        "risks": risks,
                        "error": "检测到「备注说明」中包含疑似高敏密钥或密码（备注在 .md 文件中为明文存储）",
                    }

            category = str(payload.get("category", "")).strip() or "未分类"
            entry_id = str(payload.get("id", "")).strip()

            raw_tags = payload.get("tags", [])
            if isinstance(raw_tags, str):
                tags = [t.strip() for t in raw_tags.replace("，", ",").split(",") if t.strip()]
            else:
                tags = [str(t).strip() for t in raw_tags if str(t).strip()]

            try:
                expires_on = validate_expiry_date(str(payload.get("expires_on", "")).strip())
            except ValueError as exc:
                return {"ok": False, "error_field": "expires_on", "error": str(exc)}

            try:
                private_fields = validate_private_fields(payload.get("private_fields", {}))
                login_via = str(payload.get("login_via", "")).strip()
                if len(login_via.splitlines()) > 1:
                    raise ValueError("第三方登录信息不能包含换行")
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}

            raw_qas = payload.get("security_questions", []) or []
            qas: List[SecurityQA] = []
            for item in raw_qas:
                if isinstance(item, dict):
                    q = str(item.get("question", "")).strip()
                    a = str(item.get("answer", "")).strip()
                    if q or a:
                        qas.append(SecurityQA(question=q, answer=a))

            candidate_doc = self._doc.model_copy(deep=True)
            existing_custom: Dict[str, str] = {}
            existing_idx: Optional[int] = None
            if entry_id:
                for idx, ent in enumerate(candidate_doc.entries):
                    if ent.id == entry_id:
                        existing_idx = idx
                        existing_custom = dict(ent.custom_fields)
                        break

            plain_entry = AccountEntry(
                id=entry_id or generate_entry_id(),
                category=category,
                title=title,
                platform=str(payload.get("platform", "")).strip(),
                tags=tags,
                favorite=bool(payload.get("favorite", False)),
                username=str(payload.get("username", "")).strip(),
                password=str(payload.get("password", "")),
                phone=str(payload.get("phone", "")).strip(),
                recovery_email=str(payload.get("recovery_email", "")).strip(),
                login_via=login_via,
                expires_on=expires_on,
                url=str(payload.get("url", "")).strip(),
                totp_secret=totp_secret,
                security_questions=qas,
                two_fa_recovery=str(payload.get("two_fa_recovery", "")).strip(),
                notes=notes_text,
                custom_fields=payload.get("custom_fields") or existing_custom,
                private_fields=private_fields,
                updated_at=now_timestamp(),
            )

            previous = candidate_doc.entries[existing_idx] if existing_idx is not None else None
            if previous and previous.status != "active":
                return {"ok": False, "error": "此账号已移出使用列表，请先恢复账号"}
            try:
                plain_entry.aliases = validate_aliases(payload.get("aliases", previous.aliases if previous else []))
                plain_entry.origins = validate_origins(payload.get("origins", previous.origins if previous else []))
            except ValueError as exc:
                return {"ok": False, "error_field": "origins", "error": str(exc)}
            if previous and previous.totp_secret and not plain_entry.totp_secret:
                # The editor presents a single box. A note edit must not move an existing TOTP
                # seed into a second field and conflict with an unrelated external update.
                prior = decrypt_entry_for_view(previous, self._crypto)
                edited = plain_entry.two_fa_recovery
                first_line, _, remainder = edited.partition("\n")
                if self._editor_two_fa(prior.totp_secret, prior.two_fa_recovery) == edited:
                    plain_entry.totp_secret = prior.totp_secret
                    plain_entry.two_fa_recovery = prior.two_fa_recovery
                elif first_line in (prior.totp_secret, f"TOTP: {prior.totp_secret}"):
                    # Editing only the recovery section must keep the original standalone seed.
                    plain_entry.totp_secret = prior.totp_secret
                    plain_entry.two_fa_recovery = remainder
            if plain_entry.password:
                if previous and self._decrypt_single_field(previous, "password") == plain_entry.password:
                    plain_entry.password_changed_at = previous.password_changed_at
                else:
                    plain_entry.password_changed_at = plain_entry.updated_at

            encrypted_entry = encrypt_entry_for_storage(plain_entry, self._crypto)
            if previous and previous.pending_password:
                if plain_entry.password == self._decrypt_single_field(previous, "password"):
                    encrypted_entry.pending_password = previous.pending_password
                elif (not payload.get("confirm_pending")
                      or plain_entry.password != self._decrypt_single_field(previous, "pending_password")):
                    return {"ok": False, "error": "请在「安全改密」中先确认或放弃待处理的新密码"}
            elif payload.get("confirm_pending"):
                return {"ok": False, "error": "待确认密码已变化，请重新打开账号并核对"}
            if existing_idx is not None and "private_fields" not in payload:
                encrypted_entry.private_fields = candidate_doc.entries[existing_idx].private_fields

            if category not in candidate_doc.categories:
                candidate_doc.categories.append(category)

            # Auto-save user-entered tags under this category's quick-tags list
            self._merge_tags_into_saved(candidate_doc, category, tags)

            if existing_idx is not None:
                candidate_doc.entries[existing_idx] = encrypted_entry
            else:
                candidate_doc.entries.insert(0, encrypted_entry)

            try:
                was_sealed = self._commit_doc_mutation(candidate_doc, conflict_mode=conflict_mode)
            except ExternalConflictError as exc:
                return self._conflict_error_response(exc)
            except Exception as exc:
                return {"ok": False, "error": f"保存失败: {exc}"}

            res = self._serialize_unlocked_state(auto_sealed=was_sealed)
            res["saved_id"] = encrypted_entry.id
            return res

    def batch_update_entries(
        self, entry_ids: List[str], category: str, add_tags: List[str], remove_tags: List[str],
        conflict_mode: ConflictMode = "abort",
    ) -> Dict[str, Any]:
        """Apply one metadata-only edit in a single transaction and snapshot."""
        with self._lock:
            if self._doc is None or self._crypto is None or not self._crypto.is_unlocked:
                return {"ok": False, "error": "密码库已锁定"}
            if not all(isinstance(items, list) and all(isinstance(x, str) and x.strip() for x in items)
                       for items in (entry_ids, add_tags, remove_tags)) or not entry_ids:
                return {"ok": False, "error": "请选择有效账号并填写有效的标签"}
            if not isinstance(category, str) or (category and category not in self._doc.categories):
                return {"ok": False, "error": "所选分类已不存在"}
            if any(re.search(r"[\r\n`,，]", tag) for tag in add_tags):
                return {"ok": False, "error": "标签不能包含换行、逗号或反引号"}
            added = list(dict.fromkeys(t.strip() for t in add_tags))
            removed = {t.strip() for t in remove_tags}
            if removed.intersection(added):
                return {"ok": False, "error": "同一标签不能同时添加和移除"}
            selected = set(entry_ids)
            if len(selected) != len(entry_ids) or not selected.issubset({e.id for e in self._doc.entries if e.status == "active"}):
                return {"ok": False, "error": "批量选择已失效，请重新选择账号"}
            candidate = self._doc.model_copy(deep=True)
            count = 0
            for entry in candidate.entries:
                if entry.id not in selected:
                    continue
                target = category or entry.category
                tags = [t for t in dict.fromkeys([*entry.tags, *added]) if t not in removed]
                if (target, tags) == (entry.category, entry.tags):
                    continue
                entry.category, entry.tags = target, tags
                entry.updated_at = now_timestamp()
                self._merge_tags_into_saved(candidate, target, tags)
                count += 1
            if not count:
                return {"ok": False, "error": "当前选择没有需要修改的内容"}
            result = self._commit_organization(candidate, conflict_mode)
            if result["ok"]:
                result["changed_count"] = count
            return result

    def _commit_organization(
        self, candidate: VaultDocument, conflict_mode: ConflictMode = "abort", *, reversible: bool = True
    ) -> Dict[str, Any]:
        before = self._doc
        try:
            sealed = self._commit_doc_mutation(candidate, conflict_mode)
        except ExternalConflictError as exc:
            return self._conflict_error_response(exc)
        except (OSError, ValueError, CryptoError) as exc:
            return {"ok": False, "error": f"整理账号失败：{exc}"}
        result = self._serialize_unlocked_state(sealed)
        # Reverting a merge would also revert the other device's work.
        if reversible and conflict_mode == "abort":
            token = uuid4().hex
            self._undo = (token, time.monotonic() + 15, self._doc, before)
            result["undo_id"] = token
        return result

    def undo_organization(self, undo_id: str) -> Dict[str, Any]:
        with self._lock:
            if (not self._undo or self._undo[0] != undo_id or self._undo[1] < time.monotonic()
                    or self._undo[2] is not self._doc):
                return {"ok": False, "error": "撤销已过期或密码库有新的修改"}
            previous = self._undo[3].model_copy(deep=True)
            previous.header.vault_version = self._doc.header.vault_version
            previous.header.verifier = self._doc.header.verifier
            return self._commit_organization(previous, reversible=False)

    def unify_platform(self, entry_ids: List[str], name: str) -> Dict[str, Any]:
        with self._lock:
            if self._doc is None:
                return {"ok": False, "error": "密码库已锁定"}
            selected = set(entry_ids)
            candidate = self._doc.model_copy(deep=True)
            group = [e for e in candidate.entries if e.id in selected and e.status == "active"]
            if len(group) != len(entry_ids) or not name or name not in {e.platform for e in group}:
                return {"ok": False, "error": "账号或平台名称有变化，请重新检查"}
            providers = {}
            for entry in group:
                if entry.platform == name:
                    continue
                if entry.username:
                    key = f"{entry.platform} · {entry.username}".lower()
                    providers[key] = f"{name} · {entry.username}"
                entry.platform = name
                entry.updated_at = now_timestamp()
            for entry in candidate.entries:
                key = entry.login_via.lower()
                if entry.status == "active" and key in providers:
                    entry.login_via = providers[key]
                    entry.updated_at = now_timestamp()
            return self._commit_organization(candidate)

    def preview_duplicate(self, left_id: str, right_id: str) -> Dict[str, Any]:
        with self._lock:
            self._duplicate_preview = None
            a, b = self._find_entry(left_id), self._find_entry(right_id)
            if not a or not b:
                return {"ok": False, "error": "请解锁密码库并重新选择账号"}
            try:
                fields, _ = compare_accounts(
                    decrypt_entry_for_view(a, self._crypto), decrypt_entry_for_view(b, self._crypto)
                )
            except (CryptoError, ValueError) as exc:
                return {"ok": False, "error": str(exc)}
            token = uuid4().hex
            self._duplicate_preview = (token, self._doc, left_id, right_id)
            return {"ok": True, "preview_id": token, "fields": fields}

    def merge_duplicate(self, preview_id: str, choices: Dict[str, str]) -> Dict[str, Any]:
        with self._lock:
            preview = self._duplicate_preview
            if not preview or preview[0] != preview_id or preview[1] is not self._doc:
                return {"ok": False, "error": "账号已变化，请重新对比"}
            if not isinstance(choices, dict):
                return {"ok": False, "error": "请逐项选择要保留的内容"}
            _, _, left_id, right_id = preview
            candidate = self._doc.model_copy(deep=True)
            indices = {e.id: i for i, e in enumerate(candidate.entries)}
            a = candidate.entries[indices[left_id]]
            b = candidate.entries[indices[right_id]]
            try:
                _, merged = compare_accounts(
                    decrypt_entry_for_view(a, self._crypto), decrypt_entry_for_view(b, self._crypto), choices
                )
                merged.updated_at = b.updated_at = now_timestamp()
                b.status = "trash"
                candidate.entries[indices[left_id]] = encrypt_entry_for_storage(merged, self._crypto)
                self._merge_tags_into_saved(candidate, merged.category, merged.tags)
            except (CryptoError, ValueError) as exc:
                return {"ok": False, "error": str(exc)}
            return self._commit_organization(candidate)

    def delete_entry(self, entry_id: str, conflict_mode: ConflictMode = "abort") -> Dict[str, Any]:
        """Move a record to the recycle bin. Purging is a separate, explicit operation."""
        return self.move_accounts([entry_id], "trash", conflict_mode)

    def move_accounts(
        self, entry_ids: List[str], destination: str, conflict_mode: ConflictMode = "abort"
    ) -> Dict[str, Any]:
        with self._lock:
            if self._doc is None:
                return {"ok": False, "error": "密码库已锁定"}
            if destination not in ("active", "archived", "closed", "trash"):
                return {"ok": False, "error": "未知的账号状态"}
            candidate = self._doc.model_copy(deep=True)
            ids = set(entry_ids)
            chosen = [e for e in candidate.entries if e.id in ids]
            if not chosen or len(chosen) != len(entry_ids):
                return {"ok": False, "error": "所选账号已变化，请重新选择"}
            for entry in chosen:
                if entry.status == destination or (entry.status != "active" and destination != "active"):
                    return {"ok": False, "error": "账号状态已变化，请先恢复或重新选择"}
                if entry.pending_password and destination != "active":
                    return {"ok": False, "error": "所选账号有待确认密码，请先完成或放弃改密"}
                entry.status = destination
                entry.updated_at = now_timestamp()
            return self._commit_organization(candidate, conflict_mode)

    def purge_trash_entry(self, entry_id: str) -> Dict[str, Any]:
        with self._lock:
            if self._doc is None:
                return {"ok": False, "error": "密码库已锁定"}
            candidate = self._doc.model_copy(deep=True)
            entry = next((e for e in candidate.entries if e.id == entry_id and e.status == "trash"), None)
            if not entry:
                return {"ok": False, "error": "这条记录已不在回收站中"}
            candidate.entries.remove(entry)
            return self._commit_organization(candidate, reversible=False)

    def toggle_favorite(self, entry_id: str, conflict_mode: ConflictMode = "abort") -> Dict[str, Any]:
        """Toggle favorite star on an account entry."""
        with self._lock:
            if self._doc is None or self._crypto is None or not self._crypto.is_unlocked:
                return {"ok": False, "error": "密码库已锁定"}
            candidate_doc = self._doc.model_copy(deep=True)
            found = False
            for ent in candidate_doc.entries:
                if ent.id == entry_id:
                    ent.favorite = not ent.favorite
                    ent.updated_at = now_timestamp()
                    found = True
                    break
            if not found:
                return {"ok": False, "error": "未找到对应账号"}
            try:
                was_sealed = self._commit_doc_mutation(candidate_doc, conflict_mode=conflict_mode)
            except ExternalConflictError as exc:
                return self._conflict_error_response(exc)
            except Exception as exc:
                return {"ok": False, "error": f"更新星标失败: {exc}"}
            return self._serialize_unlocked_state(auto_sealed=was_sealed)

    def add_category(self, name: str, conflict_mode: ConflictMode = "abort") -> Dict[str, Any]:
        """Add a new category heading to the Markdown vault."""
        with self._lock:
            if self._doc is None or self._crypto is None or not self._crypto.is_unlocked:
                return {"ok": False, "error": "密码库已锁定"}
            clean = (name or "").strip()
            if not clean:
                return {"ok": False, "error": "分类名称不能为空"}
            if clean in self._doc.categories:
                return {"ok": False, "error": f"分类「{clean}」已存在"}
            candidate_doc = self._doc.model_copy(deep=True)
            candidate_doc.categories.append(clean)
            try:
                was_sealed = self._commit_doc_mutation(candidate_doc, conflict_mode=conflict_mode)
            except ExternalConflictError as exc:
                return self._conflict_error_response(exc)
            except Exception as exc:
                return {"ok": False, "error": f"添加分类失败: {exc}"}
            return self._serialize_unlocked_state(auto_sealed=was_sealed)

    def rename_category(
        self, old_name: str, new_name: str, conflict_mode: ConflictMode = "abort"
    ) -> Dict[str, Any]:
        """Rename an existing category and update all its entries."""
        with self._lock:
            if self._doc is None or self._crypto is None or not self._crypto.is_unlocked:
                return {"ok": False, "error": "密码库已锁定"}
            old_c = (old_name or "").strip()
            new_c = (new_name or "").strip()
            if not new_c:
                return {"ok": False, "error": "新分类名称不能为空"}
            if old_c == new_c:
                return self._serialize_unlocked_state()

            candidate_doc = self._doc.model_copy(deep=True)
            updated_cats: List[str] = []
            for c in candidate_doc.categories:
                mapped = new_c if c == old_c else c
                if mapped not in updated_cats:
                    updated_cats.append(mapped)
            if new_c not in updated_cats:
                updated_cats.append(new_c)
            candidate_doc.categories = updated_cats

            for ent in candidate_doc.entries:
                if ent.category == old_c:
                    ent.category = new_c

            if candidate_doc.header.saved_tags is not None and old_c in candidate_doc.header.saved_tags:
                old_tags = candidate_doc.header.saved_tags.pop(old_c)
                self._merge_tags_into_saved(candidate_doc, new_c, old_tags)

            return self._commit_organization(candidate_doc, conflict_mode)

    def delete_category(
        self, name: str, move_to: str = "未分类", conflict_mode: ConflictMode = "abort"
    ) -> Dict[str, Any]:
        """Delete a category; if it has entries, move them to fallback category."""
        with self._lock:
            if self._doc is None or self._crypto is None or not self._crypto.is_unlocked:
                return {"ok": False, "error": "密码库已锁定"}
            candidate_doc = self._doc.model_copy(deep=True)
            target = (name or "").strip()
            has_entries = any(e.category == target for e in candidate_doc.entries)
            candidate_doc.categories = [c for c in candidate_doc.categories if c != target]
            fallback = (move_to or "未分类").strip()
            if fallback == target:
                fallback = "未分类"
            if has_entries:
                if fallback not in candidate_doc.categories:
                    candidate_doc.categories.append(fallback)
                for ent in candidate_doc.entries:
                    if ent.category == target:
                        ent.category = fallback
            if (
                candidate_doc.header.saved_tags is not None
                and target in candidate_doc.header.saved_tags
            ):
                moved_tags = candidate_doc.header.saved_tags.pop(target)
                if has_entries:
                    self._merge_tags_into_saved(candidate_doc, fallback, moved_tags)

            return self._commit_organization(candidate_doc, conflict_mode)

    def add_saved_tag(
        self, category: str, tag: str, conflict_mode: ConflictMode = "abort"
    ) -> Dict[str, Any]:
        """Save a quick tag under a specific category."""
        with self._lock:
            if self._doc is None or self._crypto is None or not self._crypto.is_unlocked:
                return {"ok": False, "error": "密码库已锁定"}
            clean_cat = (category or "未分类").strip()
            clean_tag = (tag or "").strip()
            if not clean_tag:
                return {"ok": False, "error": "标签不能为空"}
            candidate_doc = self._doc.model_copy(deep=True)
            self._merge_tags_into_saved(candidate_doc, clean_cat, [clean_tag])
            try:
                was_sealed = self._commit_doc_mutation(candidate_doc, conflict_mode=conflict_mode)
            except ExternalConflictError as exc:
                return self._conflict_error_response(exc)
            except Exception as exc:
                return {"ok": False, "error": f"保存标签失败: {exc}"}
            return self._serialize_unlocked_state(auto_sealed=was_sealed)

    def delete_saved_tag(
        self, category: str, tag: str, conflict_mode: ConflictMode = "abort"
    ) -> Dict[str, Any]:
        """Remove a saved quick tag from a category (or across all if category is empty)."""
        with self._lock:
            if self._doc is None or self._crypto is None or not self._crypto.is_unlocked:
                return {"ok": False, "error": "密码库已锁定"}
            clean_cat = (category or "").strip()
            clean_tag = (tag or "").strip()
            candidate_doc = self._doc.model_copy(deep=True)
            if candidate_doc.header.saved_tags is None:
                self._ensure_saved_tags(candidate_doc)
            assert candidate_doc.header.saved_tags is not None

            if clean_cat:
                if clean_cat in candidate_doc.header.saved_tags:
                    candidate_doc.header.saved_tags[clean_cat] = [
                        t for t in candidate_doc.header.saved_tags[clean_cat] if t != clean_tag
                    ]
            else:
                for cat_key in list(candidate_doc.header.saved_tags.keys()):
                    candidate_doc.header.saved_tags[cat_key] = [
                        t for t in candidate_doc.header.saved_tags[cat_key] if t != clean_tag
                    ]

            try:
                was_sealed = self._commit_doc_mutation(candidate_doc, conflict_mode=conflict_mode)
            except ExternalConflictError as exc:
                return self._conflict_error_response(exc)
            except Exception as exc:
                return {"ok": False, "error": f"删除标签失败: {exc}"}
            return self._serialize_unlocked_state(auto_sealed=was_sealed)

    def generate_random_password(self, options: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Generate a strong random password with customizable rules."""
        opts = options or {}
        pwd = generate_password(
            length=int(opts.get("length", 18)),
            use_upper=bool(opts.get("use_upper", True)),
            use_lower=bool(opts.get("use_lower", True)),
            use_digits=bool(opts.get("use_digits", True)),
            use_symbols=bool(opts.get("use_symbols", True)),
            exclude_ambiguous=bool(opts.get("exclude_ambiguous", True)),
        )
        return {"ok": True, "password": pwd}

    def change_master_password(
        self, current_password: str, new_password: str, conflict_mode: ConflictMode = "abort"
    ) -> Dict[str, Any]:
        """Verify current master password and re-encrypt entire vault with a new key & salt."""
        with self._lock:
            if self._doc is None or self._crypto is None or not self._crypto.is_unlocked:
                return {"ok": False, "error": "密码库已锁定"}
            new_pwd = new_password or ""
            policy_err = validate_master_password_policy(new_pwd)
            if policy_err:
                return {"ok": False, "error": policy_err}

            # Verify current password against header
            try:
                CryptoEngine.unlock_existing(
                    master_password=current_password,
                    salt_b64=self._doc.header.salt,
                    verifier_token=self._doc.header.verifier,
                    iterations=self._doc.header.kdf_iterations,
                )
            except InvalidMasterPasswordError:
                return {"ok": False, "error": "当前主密码输入错误"}

            mode = conflict_mode if isinstance(conflict_mode, dict) else (conflict_mode or "abort").strip().lower()
            if mode == "abort" and self._storage.has_external_conflict():
                return self._conflict_error_response(ExternalConflictError("外部文件有变化，已暂停修改主密码"))
            try:
                source_doc, revision, backup = self._resolve_external(self._doc, mode)
            except ExternalConflictError as exc:
                return self._conflict_error_response(exc)
            except (OSError, ValueError, CryptoError) as exc:
                return {"ok": False, "error": f"读取外部修改失败: {exc}"}

            # Decrypt all entries in memory using old engine
            plain_entries = [decrypt_entry_for_view(e, self._crypto) for e in source_doc.entries]

            # Create brand-new engine, salt, and verifier
            new_engine, new_salt, new_verifier = CryptoEngine.create_new(
                new_pwd, iterations=source_doc.header.kdf_iterations
            )
            re_encrypted = [encrypt_entry_for_storage(e, new_engine) for e in plain_entries]

            next_doc = source_doc.model_copy(deep=True)
            next_doc.header.salt = new_salt
            next_doc.header.verifier = (
                new_engine.encrypt_value(
                    ACCOUNT_VERIFIER if source_doc.header.vault_version >= 4 else PRIVATE_VERIFIER, aad=VERIFIER_AAD
                )
                if source_doc.header.vault_version >= 3 else new_verifier
            )
            next_doc.header.updated_at = now_timestamp()
            next_doc.entries = re_encrypted

            try:
                self._storage.write_markdown(
                    dumps_vault(next_doc), expected_revision=revision, sealed_backup=backup
                )
            except ExternalConflictError as exc:
                new_engine.lock()
                return self._conflict_error_response(exc)
            except Exception as exc:
                new_engine.lock()
                return {"ok": False, "error": f"写入新加密库失败: {exc}"}

            old_salt = self._doc.header.salt
            old_engine = self._crypto
            self._undo = self._duplicate_preview = None
            self._doc = next_doc
            self._base_doc = next_doc.model_copy(deep=True)
            self._crypto = new_engine
            old_engine.lock()

            result = self._serialize_unlocked_state(auto_sealed=backup is not None)
            if quick_unlock.status(old_salt)["enabled"]:
                try:
                    quick_unlock.disable(old_salt)
                except (OSError, ValueError) as exc:
                    result["warning"] = f"主密码已更改，但旧快照的快捷解锁凭据清理失败。{exc}"
            return result

    def get_password_health_report(self, stale_days: int = 180) -> Dict[str, Any]:
        """Run offline password security health check entirely in Python without exposing passwords."""
        with self._lock:
            if self._doc is None or self._crypto is None or not self._crypto.is_unlocked:
                return {"ok": False, "error": "密码库已锁定"}
            try:
                plain_entries = [
                    decrypt_entry_for_view(e, self._crypto) for e in self._doc.entries if e.status == "active"
                ]
                report = audit_vault_health(plain_entries, stale_days=max(30, int(stale_days)))
                return {"ok": True, "report": report}
            except Exception as exc:
                return {"ok": False, "error": f"密码体检分析失败: {exc}"}

    def preview_csv_content(self, csv_text: str, default_category: str = "外部导入") -> Dict[str, Any]:
        """Parse once, returning only non-secret labels; keep pending credentials encrypted."""
        with self._lock:
            if self._doc is None or self._crypto is None or not self._crypto.is_unlocked:
                return {"ok": False, "error": "密码库已锁定"}
            self._csv_preview = None
            try:
                parsed = parse_imported_csv(
                    csv_text, default_category=default_category,
                    existing_entries=(decrypt_entry_for_view(e, self._crypto) for e in self._doc.entries
                                      if e.status == "active"),
                )
            except (ValueError, csv.Error, CryptoError) as exc:
                return {"ok": False, "error": f"解析 CSV 失败: {exc}"}
            entries = [encrypt_entry_for_storage(e, self._crypto) for e in parsed.pop("entries")]
            preview_id = uuid4().hex
            self._csv_preview = (preview_id, self._doc, entries, parsed)
            return {"ok": True, "preview_id": preview_id, **parsed}

    def cancel_csv_import(self, preview_id: str) -> None:
        with self._lock:
            if self._csv_preview and self._csv_preview[0] == preview_id:
                self._csv_preview = None

    def confirm_csv_import(
        self, preview_id: str, selected_ids: List[str], conflict_mode: ConflictMode = "abort"
    ) -> Dict[str, Any]:
        with self._lock:
            if self._doc is None or self._crypto is None or not self._crypto.is_unlocked:
                return {"ok": False, "error": "密码库已锁定"}
            batch = self._csv_preview
            if not batch or batch[0] != preview_id or batch[1] is not self._doc:
                return {"ok": False, "error": "预览已失效，请重新选择 CSV"}
            _, _, entries, parsed = batch
            if not isinstance(selected_ids, list) or not all(isinstance(v, str) for v in selected_ids):
                return {"ok": False, "error": "请选择有效的导入记录"}
            selected = set(selected_ids)
            chosen = [entry for entry in entries if entry.id in selected]
            if len(chosen) != len(selected_ids):
                return {"ok": False, "error": "选中记录重复或已失效，请重新预览"}
            was_sealed = False
            if chosen:
                candidate_doc = self._doc.model_copy(deep=True)
                for ent in chosen:
                    if ent.category not in candidate_doc.categories:
                        candidate_doc.categories.append(ent.category)
                    if ent.tags:
                        self._merge_tags_into_saved(candidate_doc, ent.category, ent.tags)
                candidate_doc.entries = chosen + candidate_doc.entries
                try:
                    was_sealed = self._commit_doc_mutation(candidate_doc, conflict_mode)
                except ExternalConflictError as exc:
                    return self._conflict_error_response(exc)
                except (OSError, ValueError, CryptoError) as exc:
                    return {"ok": False, "error": f"写入导入记录失败: {exc}"}
            self._csv_preview = None
            return {
                **self._serialize_unlocked_state(auto_sealed=was_sealed),
                "imported_count": len(chosen),
                "skipped_duplicates": parsed["skipped_duplicates"],
                "skipped_empty": parsed["skipped_empty"],
                "protected_notes": sum(row["protected_notes"] for row in parsed["rows"] if row["id"] in selected),
                "detected_source": parsed["detected_source"],
            }

    def import_csv_content(
        self, csv_text: str, default_category: str = "外部导入", conflict_mode: ConflictMode = "abort"
    ) -> Dict[str, Any]:
        """Import all distinct rows for callers explicitly supplying CSV content."""
        with self._lock:
            preview = self.preview_csv_content(csv_text, default_category)
            if not preview["ok"]:
                return preview
            ids = [row["id"] for row in preview["rows"] if row["kind"] != "duplicate"]
            return self.confirm_csv_import(preview["preview_id"], ids, conflict_mode)

    def preview_csv_file(self, default_category: str = "外部导入") -> Dict[str, Any]:
        """Open the system picker without handing a CSV path or its secrets to the webview."""
        with self._lock:
            current = self._doc
            if current is None:
                return {"ok": False, "error": "密码库已锁定"}
        if self._window is None:
            return {"ok": False, "error": "窗口尚未就绪"}
        import webview

        open_mode = (
            webview.FileDialog.OPEN if hasattr(webview, "FileDialog") else webview.OPEN_DIALOG
        )
        dialog_dir = Path.home() / "Downloads"
        if not dialog_dir.exists():
            dialog_dir = Path.home()

        result = self._window.create_file_dialog(
            open_mode,
            directory=str(dialog_dir),
            allow_multiple=False,
            file_types=("CSV 密码导出文件 (*.csv)", "所有文件 (*.*)"),
        )
        if not result:
            return {"ok": False, "cancelled": True}

        chosen = Path(result[0] if isinstance(result, (list, tuple)) else result)
        try:
            raw_bytes = chosen.read_bytes()
            csv_text = decode_csv_bytes(raw_bytes)
        except Exception as exc:
            return {"ok": False, "error": f"读取 CSV 文件失败: {exc}"}

        with self._lock:
            if current is not self._doc:
                return {"ok": False, "error": "密码库已切换或锁定，请重新选择 CSV"}
            res = self.preview_csv_content(csv_text, default_category)
        res["source_file"] = chosen.name
        return res

    def export_csv_content(self, master_password: str) -> Dict[str, Any]:
        """Re-verify master password and serialize all entries to standard CSV."""
        with self._lock:
            if self._doc is None or self._crypto is None or not self._crypto.is_unlocked:
                return {"ok": False, "error": "密码库已锁定"}
            if not master_password:
                return {"ok": False, "error": "导出明文 CSV 前必须输入当前主密码进行二次验证"}

            try:
                verify_engine = CryptoEngine.unlock_existing(
                    master_password=master_password,
                    salt_b64=self._doc.header.salt,
                    verifier_token=self._doc.header.verifier,
                    iterations=self._doc.header.kdf_iterations,
                )
                verify_engine.lock()
            except InvalidMasterPasswordError:
                return {"ok": False, "error": "主密码验证失败，已拒绝导出明文 CSV"}
            except CryptoError as exc:
                return {"ok": False, "error": f"加密校验失败: {exc}"}

            plain_entries = [decrypt_entry_for_view(e, self._crypto) for e in self._doc.entries if e.status == "active"]
            csv_text = export_entries_to_csv(plain_entries)
            return {
                "ok": True,
                "csv_text": csv_text,
                "entry_count": len(plain_entries),
            }

    def backup_status(self) -> Dict[str, Any]:
        with self._lock:
            if self._doc is None:
                return {"ok": False, "error": "密码库已锁定"}
            try:
                status = self._storage.backup_status()
            except (OSError, ValueError) as exc:
                return {"ok": False, "error": f"读取备份状态失败：{exc}"}
            return {"ok": True, **status, "updated_at": self._doc.header.updated_at,
                    "entry_count": len(self._doc.entries)}

    def choose_backup_file(self, snapshots: bool = False) -> Dict[str, Any]:
        """Only files explicitly selected in the native dialog may be checked."""
        import webview

        directory = self._storage.backup_dir if snapshots else self._storage.vault_path.parent
        if snapshots and not directory.is_dir():
            return {"ok": False, "error": "原目录中未找到本机快照，请选择其他位置的备份"}
        token = uuid4().hex
        with self._lock:
            self._transfer = (token, None, None)
        chosen = self._window.create_file_dialog(
            webview.FileDialog.OPEN if hasattr(webview, "FileDialog") else webview.OPEN_DIALOG,
            directory=str(directory if directory.is_dir() else Path.home()),
            allow_multiple=False, file_types=("Markdown 备份 (*.md)",),
        )
        with self._lock:
            if not self._transfer or self._transfer[0] != token:
                return {"ok": False, "error": "密码库状态已变化，请重新选择备份"}
            if not chosen:
                self._transfer = None
                return {"ok": False, "cancelled": True}
            path = Path(chosen[0] if isinstance(chosen, (tuple, list)) else chosen)
            self._transfer = (token, path, None)
            return {"ok": True, "token": token, "path": str(path)}

    def cancel_transfer(self, token: str) -> None:
        with self._lock:
            if self._transfer and self._transfer[0] == token:
                self._transfer = None

    def check_backup(self, token: str, password: str) -> Dict[str, Any]:
        with self._lock:
            if not self._transfer or self._transfer[0] != token or not self._transfer[1]:
                return {"ok": False, "error": "请重新选择要检查的备份"}
            path = self._transfer[1]
            self._transfer = (token, path, None)
            try:
                verified = verify_backup(path, password)
            except (ValueError, OSError, CryptoError) as exc:
                return {"ok": False, "error": f"验证备份失败：{exc}"}
            self._transfer = (token, path, verified)
            return {"ok": True, **verified.summary}

    def restore_backup_copy(self, token: str) -> Dict[str, Any]:
        import webview

        with self._lock:
            if not self._transfer or self._transfer[0] != token or not self._transfer[2]:
                return {"ok": False, "error": "请先验证备份"}
            verified = self._transfer[2]
            directory = self._storage.vault_path.parent
        chosen = self._window.create_file_dialog(
            webview.FileDialog.SAVE if hasattr(webview, "FileDialog") else webview.SAVE_DIALOG,
            directory=str(directory if directory.is_dir() else Path.home()),
            save_filename="accounts_restored.md", file_types=("Markdown 密码库 (*.md)",),
        )
        if not chosen:
            return {"ok": False, "cancelled": True}
        target = Path(chosen[0] if isinstance(chosen, (tuple, list)) else chosen)
        if target.suffix.lower() != ".md":
            target = target.with_suffix(".md")
        with self._lock:
            if not self._transfer or self._transfer[2] is not verified:
                return {"ok": False, "error": "恢复预览已失效，请重新验证备份"}
            try:
                verified.restore_as(target)
            except (OSError, ValueError) as exc:
                return {"ok": False, "error": f"未能恢复到新文件：{exc}"}
            result = self._switch_vault_path(target)
            if not result["ok"]:
                result["error"] = f"副本已保存到 {target}，{result['error']}"
            return result

    def export_vault_file(
        self, export_format: str = "encrypted_md", master_password: str = ""
    ) -> Dict[str, Any]:
        """Export vault to an encrypted .md backup or a master-password-verified .csv file."""
        fmt = (export_format or "encrypted_md").strip().lower()
        with self._lock:
            if self._doc is None or self._crypto is None or not self._crypto.is_unlocked:
                return {"ok": False, "error": "密码库已锁定"}
            if fmt not in ("plaintext_csv", "encrypted_md"):
                return {"ok": False, "error": f"不支持的导出格式: {export_format}"}
            current = self._doc

        if self._window is None:
            return {"ok": False, "error": "窗口尚未就绪"}
        import webview

        save_mode = (
            webview.FileDialog.SAVE if hasattr(webview, "FileDialog") else webview.SAVE_DIALOG
        )
        dialog_dir = self._storage.vault_path.parent
        if not dialog_dir.exists():
            dialog_dir = Path.home()

        stamp = time.strftime("%Y%m%d_%H%M%S")
        if fmt == "plaintext_csv":
            default_name = f"md_vault_export_{stamp}.csv"
            file_types = ("CSV 表格文件 (*.csv)",)
            suffix = ".csv"

        else:
            default_name = f"{self._storage.vault_path.stem}_backup_{stamp}.md"
            file_types = ("加密 Markdown 备份 (*.md)",)
            suffix = ".md"


        result = self._window.create_file_dialog(
            save_mode,
            directory=str(dialog_dir),
            save_filename=default_name,
            file_types=file_types,
        )
        if not result:
            return {"ok": False, "cancelled": True}

        chosen_str = result[0] if isinstance(result, (list, tuple)) else result
        chosen = Path(chosen_str)
        if chosen.suffix.lower() != suffix:
            chosen = chosen.with_suffix(suffix)

        with self._lock:
            if current is not self._doc:
                return {"ok": False, "error": "密码库已修改、锁定或切换，请重新导出"}
            try:
                if fmt == "plaintext_csv":
                    csv_res = self.export_csv_content(master_password)
                    if not csv_res["ok"]:
                        return csv_res
                    entry_count = csv_res["entry_count"]
                    payload = csv_res["csv_text"].encode("utf-8-sig")
                else:
                    entry_count = len(current.entries)
                    payload = encode_backup(current, self._crypto)
                write_new_file(chosen, payload)
            except (OSError, ValueError, CryptoError) as exc:
                return {"ok": False, "error": f"导出文件失败：{exc}"}
            response = {"ok": True, "export_path": str(chosen), "entry_count": entry_count, "format": fmt}
            if fmt == "encrypted_md":
                try:
                    self._storage.remember_backup(chosen)
                except OSError as exc:
                    response["warning"] = f"备份已保存，但未能记住此次备份位置。{exc}"
            return response

    def copy_to_clipboard(
        self,
        text: str,
        auto_clear_seconds: int = 0,
        sensitive: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """
        Copy text to OS clipboard, excluding sensitive items from OS clipboard history & cloud sync,
        and optionally auto-clearing after N seconds if unchanged.
        """
        if text is None:
            return {"ok": False, "error": "复制内容为空"}
        is_sensitive = (
            bool(auto_clear_seconds and auto_clear_seconds > 0)
            if sensitive is None
            else bool(sensitive)
        )
        with self._lock:
            try:
                stamp = self._set_clipboard_text(str(text), sensitive=is_sensitive)
            except Exception as exc:
                return {"ok": False, "error": f"写入剪贴板失败: {exc}"}
            if self._clipboard_timer is not None:
                self._clipboard_timer.cancel()
                self._clipboard_timer = None
            self._clipboard_owner = None
            if auto_clear_seconds and auto_clear_seconds > 0:
                # A per-copy marker distinguishes even two copies of identical text.
                self._clipboard_owner = stamp if stamp is not None else str(text)
                timer = threading.Timer(float(auto_clear_seconds), lambda: self._clear_owned_clipboard(timer))
                timer.daemon = True
                self._clipboard_timer = timer
                timer.start()
            return {"ok": True}

    def _clear_owned_clipboard(self, timer=None) -> None:
        with self._lock:
            if timer and self._clipboard_timer is not timer:
                return
            owner = self._clipboard_owner
            if owner is None:
                return
            try:
                if isinstance(owner, str):
                    if self._get_clipboard_text() == owner:
                        self._set_clipboard_text("", sensitive=True)
                elif sys.platform == "win32":
                    self._win32_set_clipboard("", expected_owner=owner)
                elif sys.platform == "darwin":
                    from AppKit import NSPasteboard
                    pb = NSPasteboard.generalPasteboard()
                    if pb.changeCount() == owner:
                        pb.clearContents()
            except (OSError, RuntimeError) as exc:
                # Keep the ownership marker for another cleanup attempt on shutdown.
                if timer and self._window:
                    self._window.evaluate_js("window.onClipboardClearFailed(); void 0")
                else:
                    import warnings
                    warnings.warn(f"无法清理剪贴板：{exc}", RuntimeWarning)
                return
            self._clipboard_owner = None
            if self._clipboard_timer:
                self._clipboard_timer.cancel()
                self._clipboard_timer = None

    @staticmethod
    def _set_clipboard_text(value: str, sensitive: bool = False) -> int | bytes | None:
        if sys.platform == "darwin":
            if sensitive:
                from AppKit import NSPasteboard, NSPasteboardTypeString  # type: ignore

                pb = NSPasteboard.generalPasteboard()
                pb.clearContents()
                for marker in ("org.nspasteboard.ConcealedType", "org.nspasteboard.TransientType"):
                    if pb.setString_forType_("", marker) is False:
                        raise RuntimeError(f"无法设置剪贴板隐私标记 {marker}")
                if pb.setString_forType_(value, NSPasteboardTypeString) is False:
                    raise RuntimeError("无法写入系统剪贴板")
                return int(pb.changeCount())
            env = {**os.environ, "LANG": "en_US.UTF-8", "LC_CTYPE": "UTF-8"}
            subprocess.run(["pbcopy"], input=value.encode("utf-8"), env=env, check=True)
            return

        if sys.platform == "win32":
            return VaultApi._win32_set_clipboard(value, sensitive=sensitive)

        import tkinter as tk

        root = tk.Tk()
        root.withdraw()
        root.clipboard_clear()
        root.clipboard_append(value)
        root.update()
        root.destroy()

    @staticmethod
    def _get_clipboard_text() -> str:
        if sys.platform == "darwin":
            env = {**os.environ, "LANG": "en_US.UTF-8", "LC_CTYPE": "UTF-8"}
            res = subprocess.run(["pbpaste"], capture_output=True, env=env, check=True)
            return res.stdout.decode("utf-8", errors="replace")

        if sys.platform == "win32":
            try:
                return VaultApi._win32_get_clipboard()
            except Exception:
                pass

        import tkinter as tk

        root = tk.Tk()
        root.withdraw()
        try:
            val = root.clipboard_get()
        except Exception:
            val = ""
        root.destroy()
        return val

    @staticmethod
    def _win32_set_clipboard(
        value: str, sensitive: bool = False, *, expected_owner: Optional[bytes] = None
    ) -> Optional[bytes]:
        import ctypes

        CF_UNICODETEXT = 13
        GMEM_MOVEABLE = 0x0002

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        user32.OpenClipboard.restype = ctypes.c_int
        user32.EmptyClipboard.argtypes = []
        user32.EmptyClipboard.restype = ctypes.c_int
        user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
        user32.SetClipboardData.restype = ctypes.c_void_p
        user32.GetClipboardData.argtypes = [ctypes.c_uint]
        user32.GetClipboardData.restype = ctypes.c_void_p
        user32.RegisterClipboardFormatW.argtypes = [ctypes.c_wchar_p]
        user32.RegisterClipboardFormatW.restype = ctypes.c_uint
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = ctypes.c_int

        kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.restype = ctypes.c_int
        kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
        kernel32.GlobalFree.restype = ctypes.c_void_p

        kernel32.GlobalSize.argtypes = [ctypes.c_void_p]
        kernel32.GlobalSize.restype = ctypes.c_size_t

        def format_id(name: str) -> int:
            fmt = user32.RegisterClipboardFormatW(name)
            if not fmt:
                raise RuntimeError(f"无法注册剪贴板格式 {name}")
            return fmt

        def write_format(fmt: int, data: bytes, label: str) -> None:
            block = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
            if not block:
                raise MemoryError("剪贴板内存分配失败")
            ptr = kernel32.GlobalLock(block)
            if not ptr:
                kernel32.GlobalFree(block)
                raise MemoryError("剪贴板内存锁定失败")
            try:
                ctypes.memmove(ptr, data, len(data))
            finally:
                kernel32.GlobalUnlock(block)
            if not user32.SetClipboardData(fmt, block):
                kernel32.GlobalFree(block)
                raise RuntimeError(f"无法写入剪贴板数据 {label}")

        marker = format_id("MD-Vault.CopyId")
        opened = False
        for _ in range(5):
            if user32.OpenClipboard(None):
                opened = True
                break
            time.sleep(0.01)
        if not opened:
            raise RuntimeError("无法打开系统剪贴板")

        try:
            # CloseClipboard can advance Windows' sequence number. Compare a random
            # copy ID while holding the same clipboard lock used to clear it.
            if expected_owner is not None:
                block = user32.GetClipboardData(marker)
                if not block or kernel32.GlobalSize(block) < len(expected_owner):
                    return None
                ptr = kernel32.GlobalLock(block)
                if not ptr:
                    raise RuntimeError("无法读取剪贴板归属标记")
                try:
                    if ctypes.string_at(ptr, len(expected_owner)) != expected_owner:
                        return None
                finally:
                    kernel32.GlobalUnlock(block)

            if not user32.EmptyClipboard():
                raise RuntimeError("无法清空系统剪贴板")
            if expected_owner is not None:
                return None
            if sensitive:
                for name in ("ExcludeClipboardContentFromMonitorProcessing",
                             "CanIncludeInClipboardHistory", "CanUploadToCloudClipboard"):
                    write_format(format_id(name), bytes(4), name)
            owner = uuid4().bytes
            write_format(marker, owner, "归属标记")
            write_format(CF_UNICODETEXT, value.encode("utf-16-le") + bytes(2), "文本")
            return owner
        finally:
            user32.CloseClipboard()

    @staticmethod
    def _win32_get_clipboard() -> str:
        import ctypes

        CF_UNICODETEXT = 13
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        user32.OpenClipboard.restype = ctypes.c_int
        user32.IsClipboardFormatAvailable.argtypes = [ctypes.c_uint]
        user32.IsClipboardFormatAvailable.restype = ctypes.c_int
        user32.GetClipboardData.argtypes = [ctypes.c_uint]
        user32.GetClipboardData.restype = ctypes.c_void_p
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = ctypes.c_int

        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.restype = ctypes.c_int

        opened = False
        for _ in range(5):
            if user32.OpenClipboard(None):
                opened = True
                break
            time.sleep(0.01)
        if not opened:
            return ""

        try:
            if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
                return ""
            h_data = user32.GetClipboardData(CF_UNICODETEXT)
            if not h_data:
                return ""
            ptr = kernel32.GlobalLock(h_data)
            if not ptr:
                return ""
            try:
                return ctypes.wstring_at(ptr)
            finally:
                kernel32.GlobalUnlock(h_data)
        finally:
            user32.CloseClipboard()

    def _switch_vault_path(self, chosen: Path) -> Dict[str, Any]:
        with self._lock:
            try:
                self._storage.set_vault_path(chosen)
            except (OSError, ValueError) as exc:
                return {"ok": False, "error": f"切换密码库失败: {exc}"}
            return self.lock_vault()

    def recent_vaults(self) -> Dict[str, Any]:
        with self._lock:
            if self._doc is None:
                return {"ok": False, "error": "请先解锁密码库"}
            return {"ok": True, "paths": self._storage.recent_vaults}

    def switch_recent_vault(self, path: str) -> Dict[str, Any]:
        with self._lock:
            if self._doc is None or path not in self._storage.recent_vaults:
                return {"ok": False, "error": "该路径不在最近密码库列表中"}
            if not Path(path).is_file():
                return {"ok": False, "error": "文件已移动或不可用，请手动重新选择"}
            return self._switch_vault_path(Path(path))

    def forget_recent_vault(self, path: str) -> Dict[str, Any]:
        with self._lock:
            if self._doc is None:
                return {"ok": False, "error": "请先解锁密码库"}
            try:
                self._storage.forget_recent_vault(path)
            except (OSError, ValueError) as exc:
                return {"ok": False, "error": str(exc)}
            return self.recent_vaults()

    def choose_existing_vault_file(self) -> Dict[str, Any]:
        """Open native OS file picker to mount an existing .md vault file."""
        if self._window is None:
            return {"ok": False, "error": "窗口尚未就绪"}
        import webview

        open_mode = webview.FileDialog.OPEN if hasattr(webview, "FileDialog") else webview.OPEN_DIALOG
        dialog_dir = self._storage.vault_path.parent
        if not dialog_dir.exists():
            dialog_dir = Path.home()

        result = self._window.create_file_dialog(
            open_mode,
            directory=str(dialog_dir),
            allow_multiple=False,
            file_types=("Markdown 文件 (*.md)", "所有文件 (*.*)"),
        )
        if not result:
            return {"ok": False, "cancelled": True}

        chosen = Path(result[0] if isinstance(result, (list, tuple)) else result)
        if not chosen.is_file():
            return {"ok": False, "error": "所选文件已不可用，请检查同步盘或重新选择"}
        try:
            _read_existing_vault(chosen.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": f"无法打开所选文件，原密码库未切换。{exc}"}
        return self._switch_vault_path(chosen)

    def choose_new_vault_location(self) -> Dict[str, Any]:
        """Open native OS save dialog to choose where a new .md vault will be saved."""
        if self._window is None:
            return {"ok": False, "error": "窗口尚未就绪"}
        import webview

        save_mode = webview.FileDialog.SAVE if hasattr(webview, "FileDialog") else webview.SAVE_DIALOG
        dialog_dir = self._storage.vault_path.parent
        if not dialog_dir.is_dir():
            dialog_dir = Path.home()

        result = self._window.create_file_dialog(
            save_mode,
            directory=str(dialog_dir),
            save_filename="accounts_vault.md",
            file_types=("Markdown 文件 (*.md)",),
        )
        if not result:
            return {"ok": False, "cancelled": True}

        chosen_str = result[0] if isinstance(result, (list, tuple)) else result
        chosen = Path(chosen_str)
        if chosen.suffix.lower() != ".md":
            chosen = chosen.with_suffix(".md")

        return self._switch_vault_path(chosen)

    def reveal_vault_in_explorer(self) -> Dict[str, Any]:
        """Open OS file manager (Windows Explorer / macOS Finder) and highlight the .md file."""
        target = self._storage.vault_path
        folder = target.parent if target.parent.exists() else self._project_root
        try:
            if sys.platform == "win32":
                if target.exists():
                    subprocess.Popen(["explorer.exe", f"/select,{target}"])
                else:
                    subprocess.Popen(["explorer.exe", str(folder)])
            elif sys.platform == "darwin":
                if target.exists():
                    subprocess.Popen(["open", "-R", str(target)])
                else:
                    subprocess.Popen(["open", str(folder)])
            else:
                subprocess.Popen(["xdg-open", str(folder)])
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def open_external_url(self, url: str) -> Dict[str, Any]:
        """Open an HTTP/HTTPS URL safely in the user's default system browser."""
        raw = (url or "").strip()
        if not raw:
            return {"ok": False, "error": "网址为空"}
        # Prepend https:// only when no URI scheme (excluding host:port) is present
        if "://" not in raw and not re.match(r"^[a-zA-Z][a-zA-Z0-9+\-.]*:(?!\d)", raw):
            raw = "https://" + raw
        try:
            parsed = urlparse(raw)
            if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
                return {"ok": False, "error": "仅支持打开有效的 http / https 网页链接"}
            # urllib validates the port only when it is accessed.
            _ = parsed.port
        except ValueError:
            return {"ok": False, "error": "网址格式不正确，请检查主机名和端口"}
        try:
            if not webbrowser.open(raw):
                return {"ok": False, "error": "无法打开网站，请检查系统默认浏览器设置"}
            return {"ok": True, "url": raw}
        except Exception as exc:
            return {"ok": False, "error": f"打开浏览器失败: {exc}"}

    def set_auto_check_updates(self, enabled: bool) -> Dict[str, Any]:
        """Enable or disable automatic GitHub Release update check on startup."""
        with self._lock:
            try:
                self._storage.set_auto_check_updates(bool(enabled))
            except OSError as exc:
                return {"ok": False, "error": str(exc)}
            return {"ok": True, "auto_check_updates": self._storage.auto_check_updates}

    def check_app_update(self) -> Dict[str, Any]:
        """Check GitHub Releases for a newer version of MD-Vault."""
        res = check_for_updates(self._project_root, current_version=__version__)
        with self._lock:
            if res.get("ok"):
                self._latest_update_info = dict(res)
            res["auto_check_updates"] = self._storage.auto_check_updates
        return res

    def install_app_update(self) -> Dict[str, Any]:
        """Download, verify SHA-256, stage update, and restart into the new version."""
        with self._lock:
            info = self._latest_update_info

        if not info or not info.get("has_update"):
            info = check_for_updates(self._project_root, current_version=__version__)
            if not info.get("ok"):
                return info
            with self._lock:
                self._latest_update_info = dict(info)

        def _emit_progress(message: str, percent: int) -> None:
            if self._window is not None:
                payload_json = json.dumps(
                    {"message": message, "percent": int(percent)}, ensure_ascii=False
                )
                try:
                    self._window.evaluate_js(
                        f"window.onUpdateProgress && window.onUpdateProgress({payload_json});"
                    )
                except Exception:
                    pass

        res = apply_update_and_prepare_restart(
            self._project_root,
            info,
            progress_cb=_emit_progress,
        )
        if res.get("ok") and res.get("restart"):
            with self._lock:
                if self._crypto is not None:
                    self._crypto.lock()
                    self._crypto = None
                self._doc = None
                self._base_doc = None
                self._storage.stop_watching()

            self._clear_owned_clipboard()

            def _force_exit() -> None:
                os._exit(0)

            def _close_for_restart() -> None:
                # Watchdog ensures prompt exit even if WebView2 / GUI teardown lingers
                force_timer = threading.Timer(0.8, _force_exit)
                force_timer.daemon = True
                force_timer.start()
                if self._window is not None:
                    try:
                        self.quit_app()
                        return
                    except Exception:
                        pass
                os._exit(0)

            t = threading.Timer(0.35, _close_for_restart)
            t.daemon = True
            t.start()

        return res
