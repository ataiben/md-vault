from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from watchfiles import watch

DEFAULT_AUTO_LOCK_MINUTES = 15
BACKUP_STAMP_RE = re.compile(r"_(\d{8}_\d{6}(?:_\d{1,6})?)\.md$")


def _snapshot_paths(directory: Path, stem: str) -> List[Path]:
    # Match the entire suffix, so "work" never reads or prunes snapshots of "work_old".
    return [
        p for p in directory.iterdir()
        if p.name.startswith(stem) and BACKUP_STAMP_RE.fullmatch(p.name[len(stem):]) and p.is_file()
    ]


class ExternalConflictError(Exception):
    """Raised when the on-disk .md file changed externally before a write."""


class VaultStorage:
    """Handles atomic Markdown persistence, tiered backups, and external edit detection."""

    def __init__(self, project_root: Path):
        self._project_root = project_root
        self._prefs_path = project_root / ".vault_prefs.json"
        self._default_vault_path = project_root / "data" / "accounts_vault.md"
        self._vault_path: Path = self._load_saved_vault_path()
        self._last_written_hash: str = ""
        self._external_changed: bool = False
        self._stop_event: Optional[threading.Event] = None
        self._watch_thread: Optional[threading.Thread] = None
        self._on_external_change: Optional[Callable[[], None]] = None

        self._choosing_new = False
        self.open_error = ""
        if self._vault_path.is_file():
            try:
                self._last_written_hash = self._compute_file_hash(self._vault_path)
            except OSError as exc:
                self.open_error = f"无法读取上次打开的密码库，请检查文件是否已下载并有读取权限。{exc}"

    def _read_prefs(self) -> dict:
        self.prefs_error = ""
        try:
            data = json.loads(self._prefs_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("偏好文件的内容应为对象")
            return data
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            self.prefs_error = f"无法读取 .vault_prefs.json，请先检查或修复偏好文件。{exc}"
            return {}

    def _write_prefs(self, updates: dict) -> None:
        merged = self._read_prefs()
        if self.prefs_error:
            raise OSError(self.prefs_error)
        merged.update(updates)
        tmp = None
        try:
            # One replace keeps related choices together even if the write fails.
            with tempfile.NamedTemporaryFile(
                dir=self._project_root, prefix=".prefs-", delete=False, mode="w", encoding="utf-8"
            ) as output:
                tmp = Path(output.name)
                json.dump(merged, output, ensure_ascii=False, indent=2)
                output.flush()
                os.fsync(output.fileno())
            tmp.replace(self._prefs_path)
        except OSError as exc:
            raise OSError(f"无法保存 .vault_prefs.json，请检查写入权限和磁盘空间。{exc}") from exc
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)

    def _load_saved_vault_path(self) -> Path:
        saved = self._read_prefs().get("vault_path", "")
        if saved:
            return Path(saved)
        return self._default_vault_path

    @property
    def recent_vaults(self) -> List[str]:
        values = self._read_prefs().get("recent_vaults", [])
        if not isinstance(values, list):
            raise ValueError("最近密码库列表格式无效")
        return [v for v in values if isinstance(v, str) and Path(v).is_absolute()
                and Path(v).suffix.lower() == ".md" and Path(v) != self._vault_path][:5]

    def forget_recent_vault(self, path: str) -> None:
        self._write_prefs({"recent_vaults": [p for p in self.recent_vaults if p != path]})
        if path in self.recent_vaults:
            raise OSError("无法从最近列表移除此路径，请检查偏好文件的写入权限")

    @property
    def auto_check_updates(self) -> bool:
        return bool(self._read_prefs().get("auto_check_updates", True))

    @property
    def quick_search_shortcut(self) -> str:
        return self._read_prefs().get("quick_search_shortcut", "K")

    @property
    def global_search_enabled(self) -> bool:
        return self._read_prefs().get("global_search_enabled") is True

    @property
    def continuous_login(self) -> bool:
        return self._read_prefs().get("continuous_login") is True

    def set_quick_search_shortcut(self, shortcut: str, global_enabled: bool, continuous: bool) -> None:
        self._write_prefs({
            "quick_search_shortcut": shortcut, "global_search_enabled": global_enabled,
            "continuous_login": continuous,
        })
        if self.quick_search_shortcut != shortcut or self.global_search_enabled != global_enabled:
            raise OSError("无法保存快捷键，请检查 .vault_prefs.json 写入权限")

    @property
    def close_action(self) -> str:
        return self._read_prefs().get("close_action", "ask")

    def set_close_action(self, action: str) -> None:
        if action not in ("ask", "background", "quit"):
            raise ValueError("请选择每次询问、后台运行或退出程序")
        self._write_prefs({"close_action": action})
        if self.close_action != action:
            raise OSError("无法保存关闭行为，请检查 .vault_prefs.json 写入权限")

    def set_auto_check_updates(self, enabled: bool) -> None:
        self._write_prefs({"auto_check_updates": bool(enabled)})

    @property
    def auto_lock_minutes(self) -> int:
        raw = self._read_prefs().get("auto_lock_minutes", DEFAULT_AUTO_LOCK_MINUTES)
        try:
            val = int(raw)
        except (TypeError, ValueError):
            val = DEFAULT_AUTO_LOCK_MINUTES
        return max(0, min(1440, val))

    def set_auto_lock(self, minutes: int, lock_on_minimize: bool) -> None:
        self._write_prefs({
            "auto_lock_minutes": max(0, min(1440, int(minutes))),
            "lock_on_minimize": bool(lock_on_minimize),
        })

    @property
    def lock_on_minimize(self) -> bool:
        return bool(self._read_prefs().get("lock_on_minimize", False))

    @property
    def vault_path(self) -> Path:
        return self._vault_path

    @property
    def backup_dir(self) -> Path:
        return self._vault_path.parent / ".vault_backups"

    @property
    def external_changed(self) -> bool:
        return self._external_changed

    def clear_external_changed(self) -> None:
        self._external_changed = False

    def set_vault_path(self, new_path: Path) -> None:
        target = new_path.resolve()
        revision = self._compute_file_hash(target)
        recent = [Path(p) for p in self.recent_vaults if Path(p) != target]
        if self._vault_path != target and self.exists():
            recent.insert(0, self._vault_path)
        updates = {"vault_path": str(target), "recent_vaults": [str(p) for p in recent[:5]]}
        self._write_prefs(updates)
        prefs = self._read_prefs()
        if any(prefs.get(k) != v for k, v in updates.items()):
            raise OSError("无法保存密码库路径，请检查偏好文件的写入权限")
        self.stop_watching()
        self._vault_path = target
        self._choosing_new = not target.is_file() or target.stat().st_size == 0
        self.accept_revision(revision)
        self.start_watching(self._on_external_change)

    def exists(self) -> bool:
        return self._vault_path.is_file() and self._vault_path.stat().st_size > 0

    def missing_reason(self) -> str:
        """Distinguish a known library that disappeared from a new portable installation."""
        if self._choosing_new or self.exists():
            return ""
        if self._vault_path.exists():
            return "当前路径不是有效的非空密码库文件。请检查文件大小或选择其他位置。"
        prefs = self._read_prefs()
        if self.prefs_error:
            return self.prefs_error
        if (self._last_written_hash or prefs.get("vault_path") or prefs.get("default_vault_used")
                or self.list_backups()):
            return "上次使用的密码库不在原位置。请检查同步盘、外接设备或文件是否已移动。"
        return ""

    def mark_vault_opened(self) -> None:
        self._choosing_new = False
        if self._vault_path == self._default_vault_path and not self._read_prefs().get("default_vault_used"):
            self._write_prefs({"default_vault_used": True})

    def remember_backup(self, target: Path) -> None:
        records = self._read_prefs().get("independent_backups", {})
        if not isinstance(records, dict):
            raise OSError("独立备份记录格式无效")
        key = str(self._vault_path)
        records[key] = {"path": str(target), "time": time.strftime("%Y-%m-%d %H:%M:%S")}
        recent = [key, *self.recent_vaults]
        self._write_prefs({"independent_backups": {p: records[p] for p in recent if p in records}})

    def backup_status(self) -> dict:
        records = self._read_prefs().get("independent_backups", {})
        if not isinstance(records, dict):
            raise ValueError("独立备份记录格式无效")
        recent = records.get(str(self._vault_path))
        if recent:
            if not isinstance(recent, dict) or not all(isinstance(recent.get(k), str) for k in ("path", "time")):
                raise ValueError("独立备份路径或时间格式无效")
            recent = {**recent, "available": Path(recent["path"]).is_file()}
        snapshots = self.list_backups()
        return {
            "vault_path": str(self._vault_path),
            "available": self.exists(),
            "latest_snapshot": snapshots[0]["created_at"] if snapshots else "",
            "snapshot_count": len(snapshots),
            "last_backup": recent,
        }

    @staticmethod
    def _compute_file_hash(path: Path) -> str:
        try:
            return hashlib.sha256(path.read_bytes()).hexdigest()
        except FileNotFoundError:
            return ""

    def has_external_conflict(self) -> bool:
        self._external_changed = self._compute_file_hash(self._vault_path) != self._last_written_hash
        return self._external_changed

    def read_snapshot(self) -> Tuple[str, str]:
        """Read a candidate revision without accepting it on failed reload or cancelled merge."""
        raw = self._vault_path.read_bytes()
        return raw.decode("utf-8"), hashlib.sha256(raw).hexdigest()

    def accept_revision(self, revision: str) -> None:
        self.open_error = ""
        self._last_written_hash = revision
        self._external_changed = False

    def read_markdown(self) -> str:
        content, revision = self.read_snapshot()
        self.accept_revision(revision)
        return content

    @staticmethod
    def _parse_backup_datetime(path: Path) -> datetime:
        """Extract timestamp from backup filename, falling back to file mtime."""
        m = BACKUP_STAMP_RE.search(path.name)
        if m:
            stamp = m.group(1)
            for fmt in ("%Y%m%d_%H%M%S_%f", "%Y%m%d_%H%M%S"):
                try:
                    return datetime.strptime(stamp, fmt)
                except ValueError:
                    continue
        try:
            return datetime.fromtimestamp(path.stat().st_mtime)
        except Exception:
            return datetime.min

    @classmethod
    def prune_backups(
        cls,
        backup_dir: Path,
        stem: str,
        *,
        keep_recent: int = 10,
        keep_hourly: int = 24,
        keep_daily: int = 30,
        keep_weekly: int = 12,
    ) -> List[Path]:
        """
        Prune snapshots using tiered retention (recent + hourly + daily + weekly buckets).
        Returns the sorted list (newest first) of retained backup files.
        """
        if not backup_dir.exists():
            return []

        candidates = [(cls._parse_backup_datetime(p), p) for p in _snapshot_paths(backup_dir, stem)]

        candidates.sort(key=lambda item: (item[0], item[1].name), reverse=True)
        keep_set: Set[Path] = set()

        # Tier 1: unconditional recent burst protection
        for _, p in candidates[: max(0, keep_recent)]:
            keep_set.add(p)

        # Tier 2: newest snapshot per distinct hour bucket
        seen_hours: Set[Tuple[int, int, int, int]] = set()
        for dt, p in candidates:
            if len(seen_hours) >= max(0, keep_hourly):
                break
            bucket_h = (dt.year, dt.month, dt.day, dt.hour)
            if bucket_h not in seen_hours:
                seen_hours.add(bucket_h)
                keep_set.add(p)

        # Tier 3: newest snapshot per distinct calendar day bucket
        seen_days: Set[Tuple[int, int, int]] = set()
        for dt, p in candidates:
            if len(seen_days) >= max(0, keep_daily):
                break
            bucket_d = (dt.year, dt.month, dt.day)
            if bucket_d not in seen_days:
                seen_days.add(bucket_d)
                keep_set.add(p)

        # Tier 4: newest snapshot per distinct ISO week bucket
        seen_weeks: Set[Tuple[int, int]] = set()
        for dt, p in candidates:
            if len(seen_weeks) >= max(0, keep_weekly):
                break
            iso = dt.isocalendar()
            bucket_w = (int(iso[0]), int(iso[1]))
            if bucket_w not in seen_weeks:
                seen_weeks.add(bucket_w)
                keep_set.add(p)

        retained: List[Path] = []
        for _, p in candidates:
            if p in keep_set:
                retained.append(p)
            else:
                p.unlink(missing_ok=True)
        return retained

    def list_backups(self) -> List[Dict[str, Any]]:
        """List available backup snapshots for the current vault (newest first)."""
        bdir = self.backup_dir
        if not bdir.exists():
            return []
        stem = self._vault_path.stem
        items = [(self._parse_backup_datetime(p), p) for p in _snapshot_paths(bdir, stem)]

        items.sort(key=lambda item: (item[0], item[1].name), reverse=True)
        result: List[Dict[str, Any]] = []
        for dt, p in items:
            try:
                size = p.stat().st_size
            except Exception:
                size = 0
            result.append(
                {
                    "filename": p.name,
                    "created_at": dt.strftime("%Y-%m-%d %H:%M:%S") if dt != datetime.min else "-",
                    "size_bytes": size,
                }
            )
        return result

    def read_backup_markdown(self, filename: str) -> str:
        """Safely read a backup snapshot file belonging to the current vault."""
        clean_name = (filename or "").strip()
        if not clean_name or Path(clean_name).name != clean_name or not clean_name.endswith(".md"):
            raise ValueError("无效的备份文件名")
        stem = self._vault_path.stem
        if not clean_name.startswith(stem) or not BACKUP_STAMP_RE.fullmatch(clean_name[len(stem):]):
            raise ValueError("备份文件与当前密码库不匹配")
        bdir = self.backup_dir.resolve()
        candidate = (bdir / clean_name).resolve()
        if candidate.parent != bdir or not candidate.is_file():
            raise FileNotFoundError("未找到指定的历史快照文件")
        return candidate.read_text(encoding="utf-8")

    def write_markdown(
        self,
        content: str,
        *,
        force: bool = False,
        expected_revision: Optional[str] = None,
        sealed_backup: Optional[str] = None,
        keep_recent: int = 10,
        keep_hourly: int = 24,
        keep_daily: int = 30,
        keep_weekly: int = 12,
    ) -> None:
        target = self._vault_path
        target.parent.mkdir(parents=True, exist_ok=True)

        expected = self._last_written_hash if expected_revision is None else expected_revision
        # Back up the exact revision we checked, never a later edit reopened by path.
        try:
            previous = target.read_bytes()
            old_hash = hashlib.sha256(previous).hexdigest()
        except FileNotFoundError:
            previous = b""
            old_hash = ""
        if not force and old_hash != expected:
            self._external_changed = True
            raise ExternalConflictError("文件已在外部修改，为防止覆盖已中止保存")
        encoded = content.encode("utf-8")
        new_hash = hashlib.sha256(encoded).hexdigest()
        if old_hash == new_hash:
            self.accept_revision(new_hash)
            return

        if previous:
            bdir = self.backup_dir
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            backup_file = bdir / f"{target.stem}_{stamp}.md"
            try:
                bdir.mkdir(parents=True, exist_ok=True)
                with backup_file.open("xb") as snapshot:
                    snapshot.write(previous if sealed_backup is None else sealed_backup.encode("utf-8"))
                    snapshot.flush()
                    os.fsync(snapshot.fileno())
                self.prune_backups(
                    bdir, target.stem, keep_recent=keep_recent, keep_hourly=keep_hourly,
                    keep_daily=keep_daily, keep_weekly=keep_weekly,
                )
            except OSError as exc:
                raise OSError(f"写入历史快照失败，已中止保存: {exc}") from exc

        fp = tempfile.NamedTemporaryFile(dir=target.parent, prefix=f".{target.name}.", delete=False)
        tmp_path = Path(fp.name)
        try:
            with fp:
                fp.write(encoded)
                fp.flush()
                os.fsync(fp.fileno())

            last_err: Optional[Exception] = None
            for attempt in range(3):
                try:
                    # Recheck after backup creation and on every retry, even after an explicit overwrite.
                    if self._compute_file_hash(target) != old_hash:
                        self._external_changed = True
                        raise ExternalConflictError("保存期间文件再次变化，请重新确认")
                    os.replace(tmp_path, target)
                    last_err = None
                    break
                except PermissionError as exc:
                    last_err = exc
                    if attempt < 2:
                        time.sleep(0.03)
            if last_err is not None:
                raise last_err
        finally:
            tmp_path.unlink(missing_ok=True)

        self.accept_revision(new_hash)

    def start_watching(self, on_external_change: Optional[Callable[[], None]] = None) -> None:
        self._on_external_change = on_external_change
        self.stop_watching()

        watch_dir = self._vault_path.parent
        if not watch_dir.exists():
            return

        stop_event = threading.Event()
        self._stop_event = stop_event
        target_resolved = self._vault_path.resolve()

        def _worker() -> None:
            try:
                for changes in watch(watch_dir, stop_event=stop_event, debounce=400):
                    for _, changed_path in changes:
                        try:
                            p = Path(changed_path).resolve()
                        except Exception:
                            continue
                        if p == target_resolved:
                            current_hash = self._compute_file_hash(p)
                            if current_hash != self._last_written_hash:
                                self._external_changed = True
                                if self._on_external_change:
                                    try:
                                        self._on_external_change()
                                    except Exception:
                                        pass
            except Exception:
                pass

        thread = threading.Thread(target=_worker, name="VaultFileWatcher", daemon=True)
        self._watch_thread = thread
        thread.start()

    def stop_watching(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
            self._stop_event = None
        self._watch_thread = None
