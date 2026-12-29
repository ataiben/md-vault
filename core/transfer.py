"""Portable Markdown backups. Verify the selected file without opening it for writing."""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

from core.crypto import CryptoEngine
from core.markdown_codec import (
    BACKUP_MARKER, decrypt_entry_for_view, dumps_vault, loads_vault, seal_document_entries,
    unpack_markdown,
)
from core.models import VaultDocument


def encode_backup(doc: VaultDocument, crypto: CryptoEngine) -> bytes:
    text = dumps_vault(doc)
    reread = loads_vault(text)
    if {e.id for e in reread.entries} != {e.id for e in doc.entries} or len(reread.entries) != len(doc.entries):
        raise ValueError("备份账号清单与当前库不一致")
    for entry in reread.entries:
        decrypt_entry_for_view(entry, crypto)
    # A YAML comment keeps the file readable as a normal vault. Check the original
    # bytes on transfer so a truncated last record cannot silently disappear.
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return (text[:4] + BACKUP_MARKER + digest + "\n" + text[4:]).encode("utf-8")


def write_new_file(target: Path, payload: bytes) -> None:
    try:
        stream = target.open("xb")
    except FileExistsError as exc:
        raise FileExistsError("目标已存在，请另选新文件名。现有文件未被覆盖。") from exc
    try:
        with stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if target.read_bytes() != payload:
            raise OSError("写入后回读内容不一致")
    except OSError:
        target.unlink(missing_ok=True)
        raise


@dataclass
class VerifiedBackup:
    source: Path
    raw: bytes
    vault_bytes: bytes
    summary: dict

    def restore_as(self, path: Path) -> None:
        if self.source.read_bytes() != self.raw:
            raise ValueError("备份在验证后发生变化，请重新检查")
        write_new_file(path, self.vault_bytes)


def verify_backup(path: Path, password: str) -> VerifiedBackup:
    raw = path.read_bytes()
    text, checked = unpack_markdown(raw.decode("utf-8"))
    doc = loads_vault(text)
    h = doc.header
    if not h.salt or not h.verifier:
        raise ValueError("没有找到完整的密码库验证信息，请选用加密 Markdown 备份")
    engine = CryptoEngine.unlock_existing(password, h.salt, h.verifier, h.kdf_iterations)
    try:
        if seal_document_entries(doc, engine):
            raise ValueError("备份含未封存或需升级的字段，请先用「打开已有库」核对文件副本并重新备份")
        for entry in doc.entries:
            decrypt_entry_for_view(entry, engine)
        summary = {
            "vault_name": h.vault_name, "vault_version": h.vault_version,
            "updated_at": h.updated_at, "entry_count": len(doc.entries),
            "inactive_count": sum(e.status != "active" for e in doc.entries),
            "pending_count": sum(bool(e.pending_password) for e in doc.entries),
            "checksum": checked,
        }
        return VerifiedBackup(path, raw, text.encode("utf-8"), summary)
    finally:
        engine.lock()
