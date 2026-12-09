"""Silent background diagnostics, structured rotating logs, and forensic crash/bundle capture."""

from __future__ import annotations

from collections import deque
from contextlib import contextmanager
import contextvars
from datetime import datetime, timezone
import json
from logging.handlers import RotatingFileHandler
import logging
from pathlib import Path
import platform
import re
import sys
import threading
import traceback
from typing import Any, Iterator, Optional
import uuid
import zipfile

from backend.config import AppConfig, load_config
from backend.paths import get_user_data_dir, is_frozen
from backend.updater import APP_VERSION

_MAX_BYTES = 5 * 1024 * 1024
_BACKUP_COUNT = 4
_RING_MAXLEN = 2000

_SCENARIO_ID_VAR: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("utt_scenario_id", default=None)
_SESSION_ID_VAR: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("utt_session_id", default=None)


@contextmanager
def diagnostic_context(
    scenario_id: Optional[str] = None,
    session_id: Optional[str] = None,
) -> Iterator[None]:
    """Attach scenario_id / session_id onto all background diagnostic events within scope."""
    t_scen = _SCENARIO_ID_VAR.set(scenario_id) if scenario_id else None
    t_sess = _SESSION_ID_VAR.set(session_id) if session_id else None
    try:
        yield
    finally:
        if t_sess is not None:
            _SESSION_ID_VAR.reset(t_sess)
        if t_scen is not None:
            _SCENARIO_ID_VAR.reset(t_scen)


def _sanitize_value(val: Any, depth: int = 0) -> Any:
    if depth >= 5:
        return "<depth_limit>"
    if val is None or isinstance(val, (bool, int, float)):
        return val
    if isinstance(val, str):
        if len(val) > 2000:
            return val[:2000] + f"...<truncated:{len(val)}chars>"
        return val
    if isinstance(val, Path):
        return str(val)
    if isinstance(val, dict):
        out: dict[str, Any] = {}
        for idx, (k, v) in enumerate(val.items()):
            if idx >= 64:
                out["<truncated_keys>"] = len(val) - 64
                break
            out[str(k)] = _sanitize_value(v, depth + 1)
        return out
    if isinstance(val, (list, tuple, set)):
        items = list(val)
        sliced = [_sanitize_value(x, depth + 1) for x in items[:32]]
        if len(items) > 32:
            sliced.append(f"...<{len(items) - 32} more items>")
        return sliced
    return str(val)[:500]


class _DiagnosticsManager:
    """Thread-safe rotating JSONL writer + ring buffer scoped to active user data dir."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.run_id: str = uuid.uuid4().hex[:10]
        self._ring: deque[dict[str, Any]] = deque(maxlen=_RING_MAXLEN)
        self._handler: Optional[RotatingFileHandler] = None
        self._log_dir: Optional[Path] = None
        self._logger = logging.getLogger("utt.diagnostics")
        self._logger.setLevel(logging.INFO)
        self._logger.propagate = False
        self._hooks_installed = False

    def _ensure_handler(self) -> Path:
        target_dir = get_user_data_dir() / "logs"
        target_dir.mkdir(parents=True, exist_ok=True)
        if self._handler is None or self._log_dir != target_dir:
            if self._handler is not None:
                self._logger.removeHandler(self._handler)
                try:
                    self._handler.close()
                except Exception:
                    pass
                self._handler = None
            log_path = target_dir / "utt_events.jsonl"
            handler = RotatingFileHandler(
                log_path,
                maxBytes=_MAX_BYTES,
                backupCount=_BACKUP_COUNT,
                encoding="utf-8",
            )
            handler.setFormatter(logging.Formatter("%(message)s"))
            self._logger.addHandler(handler)
            self._handler = handler
            self._log_dir = target_dir
        return target_dir

    def close(self) -> None:
        with self._lock:
            if self._handler is not None:
                self._logger.removeHandler(self._handler)
                try:
                    self._handler.close()
                except Exception:
                    pass
                self._handler = None
                self._log_dir = None

    def record_event(
        self,
        category: str,
        event: str,
        data: Optional[dict[str, Any]] = None,
        level: str = "INFO",
    ) -> Optional[dict[str, Any]]:
        try:
            clean_data = _sanitize_value(data or {})
            ctx_scenario = _SCENARIO_ID_VAR.get()
            ctx_session = (
                clean_data.get("session_id")
                if isinstance(clean_data, dict) and clean_data.get("session_id")
                else _SESSION_ID_VAR.get()
            )
            entry = {
                "ts": datetime.now(timezone.utc).isoformat(),
                "run_id": self.run_id,
                "level": level.upper(),
                "category": category,
                "event": event,
                "scenario_id": ctx_scenario,
                "session_id": ctx_session,
                "data": clean_data,
            }
            line = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
            with self._lock:
                self._ensure_handler()
                self._logger.info(line)
                if self._handler is not None:
                    self._handler.flush()
                self._ring.append(entry)
            return entry
        except Exception:
            return None

    def recent_events(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._ring)
        return items[-max(1, limit) :]


_MANAGER = _DiagnosticsManager()


def close_diagnostics_handlers() -> None:
    """Close active file handlers cleanly (used by shutdown or test teardown)."""
    _MANAGER.close()


def record_event(
    category: str,
    event: str,
    data: Optional[dict[str, Any]] = None,
    level: str = "INFO",
) -> Optional[dict[str, Any]]:
    """Record a single structured event into the silent background JSONL log."""
    return _MANAGER.record_event(category=category, event=event, data=data, level=level)


def collect_environment_snapshot(config: Optional[AppConfig] = None) -> dict[str, Any]:
    """Gather OS, runtime, REW config, and audio interface inventory without throwing."""
    cfg = config or load_config()
    data_dir = get_user_data_dir()
    audio_info: dict[str, Any] = {"available": False}
    try:
        from backend.audio.devices import list_audio_devices

        devs = list_audio_devices()
        inputs = devs.get("inputs", [])
        outputs = devs.get("outputs", [])
        audio_info = {
            "available": True,
            "input_count": len(inputs),
            "output_count": len(outputs),
            "inputs": [str(getattr(d, "name", None) or (d.get("name", "") if isinstance(d, dict) else "")) for d in inputs[:12]],
            "outputs": [str(getattr(d, "name", None) or (d.get("name", "") if isinstance(d, dict) else "")) for d in outputs[:12]],
        }
    except Exception as exc:
        audio_info = {"available": False, "error": str(exc)}

    return {
        "app_version": APP_VERSION,
        "run_id": _MANAGER.run_id,
        "platform": platform.platform(),
        "python_version": sys.version.split()[0],
        "frozen": is_frozen(),
        "user_data_dir": str(data_dir),
        "log_dir": str(data_dir / "logs"),
        "rew_base_url": cfg.rew_base_url,
        "rew_executable_path": cfg.rew_executable_path,
        "trigger_mode": cfg.trigger_mode.value,
        "audio_devices": audio_info,
    }


def record_crash(
    source: str,
    exc: BaseException,
    extra: Optional[dict[str, Any]] = None,
) -> Optional[Path]:
    """Persist an unhandled exception forensic report into logs/crash_*.json silently."""
    try:
        log_dir = get_user_data_dir() / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        crash_path = log_dir / f"crash_{stamp}_{uuid.uuid4().hex[:6]}.json"
        payload = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "run_id": _MANAGER.run_id,
            "source": source,
            "exception_type": type(exc).__name__,
            "exception_message": str(exc),
            "traceback": "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
            "extra": _sanitize_value(extra or {}),
            "recent_events": _MANAGER.recent_events(50),
            "environment": collect_environment_snapshot(),
        }
        crash_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        record_event(
            "crash",
            source,
            {
                "exception_type": type(exc).__name__,
                "message": str(exc),
                "crash_file": crash_path.name,
                **_sanitize_value(extra or {}),
            },
            level="ERROR",
        )
        return crash_path
    except Exception:
        return None


def install_global_exception_hooks() -> None:
    """Install sys.excepthook and threading.excepthook once to capture silent crash dumps."""
    if _MANAGER._hooks_installed:
        return
    _MANAGER._hooks_installed = True

    orig_sys_hook = sys.excepthook
    orig_thread_hook = threading.excepthook

    def _sys_hook(exc_type: type[BaseException], exc_val: BaseException, exc_tb: Any) -> None:
        if not issubclass(exc_type, KeyboardInterrupt):
            record_crash("sys.excepthook", exc_val)
        orig_sys_hook(exc_type, exc_val, exc_tb)

    def _thread_hook(args: threading.ExceptHookArgs) -> None:
        if args.exc_value is not None and not issubclass(args.exc_type, KeyboardInterrupt):
            tname = getattr(args.thread, "name", "unknown")
            record_crash("threading.excepthook", args.exc_value, {"thread": tname})
        orig_thread_hook(args)

    sys.excepthook = _sys_hook
    threading.excepthook = _thread_hook


def get_diagnostics_summary(config: Optional[AppConfig] = None) -> dict[str, Any]:
    """Return paths, environment, crash file names, and recent events (internal use only)."""
    log_dir = get_user_data_dir() / "logs"
    crash_files = sorted(p.name for p in log_dir.glob("crash_*.json")) if log_dir.is_dir() else []
    return {
        "run_id": _MANAGER.run_id,
        "log_dir": str(log_dir),
        "log_file": str(log_dir / "utt_events.jsonl"),
        "crash_files": crash_files,
        "recent_events": _MANAGER.recent_events(50),
        "environment": collect_environment_snapshot(config),
    }


def query_events(
    session_id: Optional[str] = None,
    scenario_id: Optional[str] = None,
    category: Optional[str] = None,
    level: Optional[str] = None,
    limit: int = 500,
) -> list[dict[str, Any]]:
    """Query JSONL events scoped by session_id, scenario_id, category, or level."""
    log_path = get_user_data_dir() / "logs" / "utt_events.jsonl"
    raw_entries: list[dict[str, Any]] = []
    if log_path.is_file():
        try:
            for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
                if not line.strip():
                    continue
                try:
                    raw_entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        except Exception:
            raw_entries = _MANAGER.recent_events(_RING_MAXLEN)
    else:
        raw_entries = _MANAGER.recent_events(_RING_MAXLEN)

    level_u = level.upper() if level else None
    matched: list[dict[str, Any]] = []
    for entry in raw_entries:
        if session_id is not None:
            e_sess = entry.get("session_id") or (entry.get("data") or {}).get("session_id")
            if e_sess != session_id:
                continue
        if scenario_id is not None and entry.get("scenario_id") != scenario_id:
            continue
        if category is not None and entry.get("category") != category:
            continue
        if level_u is not None and str(entry.get("level", "")).upper() != level_u:
            continue
        matched.append(entry)
    return matched[-max(1, limit) :]


def _build_sessions_summary(store: Any) -> list[dict[str, Any]]:
    sessions_out: list[dict[str, Any]] = []
    if store is None:
        return sessions_out
    try:
        for sess in store.list_sessions():
            sessions_out.append(
                {
                    "session_id": sess.session_id,
                    "name": sess.name,
                    "vehicle": sess.vehicle,
                    "topology_preset": sess.topology_preset,
                    "dsp_mode": sess.dsp_mode.value,
                    "current_step": sess.current_step,
                    "completed_steps": list(sess.completed_steps),
                    "dirty_steps": list(sess.dirty_steps),
                    "selected_target_curve_id": sess.selected_target_curve_id,
                    "max_boost_db": sess.max_boost_db,
                    "timing_ref_channel_id": sess.timing_ref_channel_id,
                    "ambient_noise_floor_db": sess.ambient_noise_floor_db,
                    "channels": [
                        {
                            "id": c.id,
                            "driver_type": c.driver_type.value,
                            "dsp_state": c.dsp_state.model_dump(),
                        }
                        for c in sess.channels
                    ],
                    "peq_band_counts": {k: len(v) for k, v in sess.peq_bands_by_channel.items()},
                    "change_log": sess.change_log[-25:],
                }
            )
    except Exception as exc:
        sessions_out.append({"error": str(exc)})
    return sessions_out


def export_diagnostic_bundle(
    output_path: Optional[Path] = None,
    store: Any = None,
    config: Optional[AppConfig] = None,
) -> Path:
    """Package logs, crashes, environment snapshot, and session metadata into a .zip bundle."""
    log_dir = get_user_data_dir() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    if output_path is None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        output_path = log_dir / f"utt_diag_{stamp}.zip"
    else:
        output_path.parent.mkdir(parents=True, exist_ok=True)

    env_json = json.dumps(collect_environment_snapshot(config), indent=2, ensure_ascii=False)
    sess_json = json.dumps(_build_sessions_summary(store), indent=2, ensure_ascii=False)

    with zipfile.ZipFile(output_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("environment.json", env_json)
        zf.writestr("sessions_summary.json", sess_json)
        for p in sorted(log_dir.glob("utt_events.jsonl*")):
            if p.is_file():
                zf.write(p, arcname=f"logs/{p.name}")
        for p in sorted(log_dir.glob("crash_*.json")):
            if p.is_file():
                zf.write(p, arcname=f"crashes/{p.name}")

    record_event("diagnostics", "bundle_exported", {"bundle_path": str(output_path)})
    return output_path


_SESSION_PATH_RE = re.compile(r"^/api/sessions/([^/]+)(?:/|$)")


def extract_session_id_from_path(path: str) -> Optional[str]:
    """Extract session_id from /api/sessions/{id}/... paths cleanly."""
    m = _SESSION_PATH_RE.match(path)
    if not m:
        return None
    seg = m.group(1)
    if seg in ("import",):
        return None
    return seg


if __name__ == "__main__":
    from backend.session.store import SessionStore

    cfg = load_config()
    st = SessionStore()
    out = export_diagnostic_bundle(store=st, config=cfg)
    print(json.dumps({"bundle_path": str(out), "size_bytes": out.stat().st_size}))
