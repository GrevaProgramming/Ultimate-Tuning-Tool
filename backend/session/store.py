"""SQLite + compressed NPZ session and trace store under %LOCALAPPDATA%\\RewCarTuner."""

from __future__ import annotations

import io
import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Optional
import uuid
import zipfile

import numpy as np

from backend.paths import get_projects_dir, get_user_data_dir
from backend.rew_bridge.models import DistortionData, MeasurementBundle
from backend.session.models import (
    DspMode,
    PresetSnapshotRecord,
    STAGE_LABELS,
    TraceRecord,
    TraceStage,
    TuningMode,
    TuningSession,
    build_topology_channels,
)


def _extract_harmonic_percent(dist: DistortionData, order: int) -> Optional[np.ndarray]:
    """Extract H2/H3/H5 from REW harmonics_db as percent arrays (dB relative or SPL, or %)."""
    if not dist.harmonics_db or not dist.frequencies_hz:
        return None
    n = len(dist.frequencies_hz)
    prefixes = {2: ("h2", "2nd"), 3: ("h3", "3rd"), 5: ("h5", "5th")}.get(order, (f"h{order}",))

    matched_key: Optional[str] = None
    matched_vals: Optional[list[float]] = None
    for key, vals in dist.harmonics_db.items():
        low = key.strip().lower()
        if any(low == p or low.startswith(p + " ") or low.startswith(p + "(") or low.startswith(p + "_") for p in prefixes):
            if len(vals) == n:
                matched_key = low
                matched_vals = vals
                break
    if matched_key is None or matched_vals is None:
        return None

    arr = np.asarray(matched_vals, dtype=np.float64)
    has_pct_header = any("%" in str(h).lower() or "percent" in str(h).lower() for h in dist.headers)
    if (
        "%" in matched_key
        or "percent" in matched_key
        or ("db" not in matched_key and (len(dist.thd_percent) == n or has_pct_header))
    ):
        return np.clip(arr, 0.0, 100.0).astype(np.float32)

    if "dbr" in matched_key or "rel" in matched_key:
        rel_db = arr
    elif len(dist.fundamental_db) == n:
        fund = np.asarray(dist.fundamental_db, dtype=np.float64)
        med_fund = float(np.nanmedian(fund))
        med_harm = float(np.nanmedian(arr))
        # Positive fundamental SPL + non-negative harmonic values (or explicit SPL column) -> absolute SPL (dB).
        if "spl" in matched_key or (med_fund > 20.0 and med_harm >= 0.0):
            rel_db = arr - fund
        else:
            rel_db = arr
    else:
        rel_db = arr
    pct = 100.0 * np.power(10.0, np.clip(rel_db, -120.0, 0.0) / 20.0)
    return np.clip(pct, 0.0, 100.0).astype(np.float32)


def _is_safe_id(value: Optional[str]) -> bool:
    """Return True if value is a safe single path-segment identifier with no traversal."""
    if not isinstance(value, str) or not value or value in (".", ".."):
        return False
    if any(ch in value for ch in ("/", "\\", "\x00", ":")):
        return False
    if ".." in value:
        return False
    try:
        if Path(value).is_absolute():
            return False
    except Exception:
        return False
    return True


def _validate_safe_id(value: str, label: str = "id") -> str:
    if not _is_safe_id(value):
        raise ValueError(f"Unsafe {label}: {value!r}")
    return value


def _safe_path_under(base_dir: Path, *parts: str) -> Path:
    resolved_base = base_dir.resolve()
    candidate = resolved_base.joinpath(*parts).resolve()
    if not candidate.is_relative_to(resolved_base):
        raise ValueError(f"Path '{candidate}' escapes base directory '{resolved_base}'.")
    return candidate


def _sanitize_filename(name: Optional[str], fallback: str = "file.bin") -> str:
    raw = str(name or "").strip()
    leaf = PureWindowsPath(PurePosixPath(raw).name).name
    safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in leaf)
    if not safe or safe in (".", "..") or ".." in safe:
        return fallback
    return safe


def _validate_zip_member(member_name: str) -> PurePosixPath:
    if not member_name or "\x00" in member_name or "\\" in member_name or member_name.startswith("/"):
        raise ValueError(f"Unsafe zip member path: {member_name!r}")
    posix_path = PurePosixPath(member_name)
    win_path = PureWindowsPath(member_name)
    if posix_path.is_absolute() or win_path.is_absolute() or bool(win_path.drive):
        raise ValueError(f"Unsafe absolute zip member path: {member_name!r}")
    if ".." in posix_path.parts:
        raise ValueError(f"Unsafe zip member traversal path: {member_name!r}")
    return posix_path


def _atomic_write_bytes(dest_path: Path, data: bytes) -> None:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.parent / f".{dest_path.name}.{uuid.uuid4().hex}.tmp"
    try:
        tmp_path.write_bytes(data)
        os.replace(tmp_path, dest_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


class _ClosingConnection(sqlite3.Connection):
    """sqlite3.Connection that commits/rolls back and closes its file handle on context exit."""

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> Any:
        try:
            return super().__exit__(exc_type, exc_val, exc_tb)
        finally:
            self.close()


class SessionStore:
    """Persists tuning sessions in SQLite and measurement arrays as .npz blobs."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        projects_dir: Optional[Path] = None,
    ) -> None:
        self.db_path = db_path or (get_user_data_dir() / "sessions.db")
        self.projects_dir = projects_dir or get_projects_dir()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.projects_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0, factory=_ClosingConnection)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000;")
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS sessions (
                        session_id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        payload_json TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS traces (
                        trace_id TEXT PRIMARY KEY,
                        session_id TEXT NOT NULL,
                        channel_id TEXT NOT NULL,
                        stage TEXT NOT NULL,
                        pass_number INTEGER NOT NULL,
                        label TEXT NOT NULL,
                        rew_measurement_id TEXT,
                        trigger_method TEXT NOT NULL,
                        has_fr INTEGER NOT NULL,
                        has_impulse INTEGER NOT NULL,
                        has_distortion INTEGER NOT NULL,
                        peak_time_ms REAL,
                        current_hpf_hz REAL,
                        crossover_thd_pct REAL,
                        snr_passed INTEGER,
                        snr_margin_db REAL,
                        snr_warning TEXT,
                        tuning_mode TEXT,
                        npz_path TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
                    );
                    CREATE INDEX IF NOT EXISTS idx_traces_session ON traces(session_id, created_at);
                    CREATE TABLE IF NOT EXISTS preset_snapshots (
                        snapshot_id TEXT PRIMARY KEY,
                        session_id TEXT NOT NULL,
                        title TEXT NOT NULL,
                        step_tag TEXT NOT NULL,
                        original_filename TEXT NOT NULL,
                        size_bytes INTEGER NOT NULL,
                        starred INTEGER NOT NULL DEFAULT 0,
                        notes TEXT NOT NULL DEFAULT '',
                        file_path TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
                    );
                    CREATE INDEX IF NOT EXISTS idx_presets_session ON preset_snapshots(session_id, created_at);
                    CREATE TABLE IF NOT EXISTS app_settings (
                        key TEXT PRIMARY KEY,
                        value TEXT
                    );
                    """
                )
                existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(traces)").fetchall()}
                for col_name, col_type in (
                    ("current_hpf_hz", "REAL"),
                    ("crossover_thd_pct", "REAL"),
                    ("snr_passed", "INTEGER"),
                    ("snr_margin_db", "REAL"),
                    ("snr_warning", "TEXT"),
                    ("tuning_mode", "TEXT"),
                ):
                    if col_name not in existing_cols:
                        conn.execute(f"ALTER TABLE traces ADD COLUMN {col_name} {col_type}")

    def create_session(
        self,
        name: str,
        vehicle: str = "",
        topology_preset: str = "2way_front_sub",
        dsp_mode: DspMode = DspMode.MANUAL,
        tuning_mode: TuningMode = TuningMode.FRESH,
        eq_only_submode: str = "fresh",
    ) -> TuningSession:
        with self._lock:
            saved_in = self.get_setting("last_input_device")
            saved_out = self.get_setting("last_output_device")
            session = TuningSession(
                name=name.strip() or "New Car Audio Tune",
                vehicle=vehicle.strip(),
                topology_preset=topology_preset,
                dsp_mode=dsp_mode,
                tuning_mode=tuning_mode,
                eq_only_submode=eq_only_submode if eq_only_submode in ("fresh", "iterate") else "fresh",
                input_device=saved_in,
                output_device=saved_out,
                selected_target_curve_id="flat_studio" if tuning_mode == TuningMode.EQ_ONLY else "audiofrog_wehmeyer",
                current_step=0,
                channels=build_topology_channels(topology_preset),
            )
            return self.save_session(session)

    def get_setting(self, key: str) -> Optional[str]:
        """Read a global application setting persisted in SQLite."""
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
        if row is None:
            return None
        val = row["value"]
        return str(val) if val is not None and str(val).strip() else None

    def set_setting(self, key: str, value: Optional[str]) -> None:
        """Persist or clear a global application setting in SQLite."""
        cleaned = str(value).strip() if value is not None else ""
        with self._lock:
            with self._connect() as conn:
                if not cleaned:
                    conn.execute("DELETE FROM app_settings WHERE key = ?", (key,))
                else:
                    conn.execute(
                        """
                        INSERT INTO app_settings (key, value) VALUES (?, ?)
                        ON CONFLICT(key) DO UPDATE SET value = excluded.value
                        """,
                        (key, cleaned),
                    )

    def save_session(self, session: TuningSession) -> TuningSession:
        _validate_safe_id(session.session_id, "session_id")
        with self._lock:
            session.updated_at = datetime.now(timezone.utc).isoformat()
            payload = session.model_dump_json()
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO sessions (session_id, name, updated_at, payload_json)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(session_id) DO UPDATE SET
                        name = excluded.name,
                        updated_at = excluded.updated_at,
                        payload_json = excluded.payload_json
                    """,
                    (session.session_id, session.name, session.updated_at, payload),
                )
            return session

    def _repair_bleed_if_needed(self, session: TuningSession) -> TuningSession:
        """Read-path integrity: never mutate intentional stereo_2_0/stereo_2_1 sessions during GET."""
        return session

    def get_session(self, session_id: str) -> Optional[TuningSession]:
        _validate_safe_id(session_id, "session_id")
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        if not row:
            return None
        return TuningSession.model_validate_json(row["payload_json"])

    def list_sessions(self) -> list[TuningSession]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM sessions ORDER BY updated_at DESC"
            ).fetchall()
        return [TuningSession.model_validate_json(r["payload_json"]) for r in rows]

    def delete_session(self, session_id: str) -> bool:
        _validate_safe_id(session_id, "session_id")
        session_dir = _safe_path_under(self.projects_dir, session_id)
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))
                deleted = cur.rowcount > 0
            if deleted:
                if session_dir.exists():
                    for p in session_dir.rglob("*"):
                        if p.is_file():
                            p.unlink(missing_ok=True)
                    for p in sorted(session_dir.rglob("*"), reverse=True):
                        if p.is_dir():
                            p.rmdir()
                    session_dir.rmdir()
                for cal_root in {get_user_data_dir() / "calibrations", self.db_path.parent / "calibrations"}:
                    if cal_root.exists():
                        for cal_file in cal_root.iterdir():
                            if cal_file.is_file() and cal_file.name.startswith(f"{session_id}_"):
                                cal_file.unlink(missing_ok=True)
            return deleted

    def next_pass_number(self, session_id: str, channel_id: str, stage: TraceStage) -> int:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COALESCE(MAX(pass_number), 0) AS max_pass
                FROM traces
                WHERE session_id = ? AND channel_id = ? AND stage = ?
                """,
                (session_id, channel_id, stage.value),
            ).fetchone()
        return int(row["max_pass"]) + 1 if row else 1

    def format_trace_label(self, channel_id: str, stage: TraceStage, pass_number: int) -> str:
        stage_tag = STAGE_LABELS[stage]
        return f"{channel_id}_{stage_tag}_Pass{pass_number}"

    def save_trace(
        self,
        session_id: str,
        channel_id: str,
        stage: TraceStage,
        bundle: MeasurementBundle,
        trigger_method: str = "mock",
        pass_number: Optional[int] = None,
        current_hpf_hz: Optional[float] = None,
        crossover_thd_pct: Optional[float] = None,
        snr_passed: Optional[bool] = None,
        snr_margin_db: Optional[float] = None,
        snr_warning: Optional[str] = None,
        tuning_mode: Optional[str] = None,
    ) -> TraceRecord:
        """Persist measurement arrays into .npz and register structured trace metadata."""
        _validate_safe_id(session_id, "session_id")
        with self._lock:
            resolved_pass = pass_number
            if resolved_pass is None:
                if stage == TraceStage.LP_TA_PASS2:
                    resolved_pass = 2
                elif stage == TraceStage.LP_TA_PASS1:
                    existing = self.next_pass_number(session_id, channel_id, stage)
                    resolved_pass = existing
                else:
                    resolved_pass = self.next_pass_number(session_id, channel_id, stage)

            resolved_tuning_mode = tuning_mode
            if resolved_tuning_mode is None:
                with self._connect() as conn:
                    srow = conn.execute(
                        "SELECT payload_json FROM sessions WHERE session_id = ?",
                        (session_id,),
                    ).fetchone()
                if srow is not None:
                    try:
                        raw_tm = json.loads(srow["payload_json"]).get("tuning_mode")
                        if isinstance(raw_tm, str) and raw_tm.strip():
                            resolved_tuning_mode = raw_tm.strip()
                    except Exception:
                        pass

            label = self.format_trace_label(channel_id, stage, resolved_pass)
            record = TraceRecord(
                session_id=session_id,
                channel_id=channel_id,
                stage=stage,
                pass_number=resolved_pass,
                label=label,
                rew_measurement_id=bundle.summary.id,
                trigger_method=trigger_method,
                has_fr=bundle.frequency_response is not None,
                has_impulse=bundle.impulse_response is not None,
                has_distortion=bundle.distortion is not None,
                peak_time_ms=bundle.impulse_response.peak_time_ms if bundle.impulse_response else None,
                current_hpf_hz=current_hpf_hz,
                crossover_thd_pct=crossover_thd_pct,
                snr_passed=snr_passed,
                snr_margin_db=snr_margin_db,
                snr_warning=snr_warning,
                tuning_mode=resolved_tuning_mode,
            )
            _validate_safe_id(record.trace_id, "trace_id")

            traces_dir = _safe_path_under(self.projects_dir, session_id, "traces")
            traces_dir.mkdir(parents=True, exist_ok=True)
            npz_path = _safe_path_under(traces_dir, f"{record.trace_id}.npz")

            arrays: dict[str, np.ndarray] = {}
            if bundle.frequency_response is not None:
                fr = bundle.frequency_response
                arrays["fr_freqs"] = np.asarray(fr.frequencies_hz, dtype=np.float64)
                arrays["fr_mag"] = np.asarray(fr.magnitude_db, dtype=np.float32)
                arrays["fr_phase"] = np.asarray(fr.phase_deg, dtype=np.float32)
            if bundle.impulse_response is not None:
                ir = bundle.impulse_response
                arrays["ir_samples"] = np.asarray(ir.samples, dtype=np.float32)
                arrays["ir_meta"] = np.asarray(
                    [ir.sample_interval_s, ir.start_time_s, ir.peak_time_ms or 0.0, ir.timing_offset_ms or 0.0],
                    dtype=np.float64,
                )
            if bundle.distortion is not None:
                dist = bundle.distortion
                arrays["dist_freqs"] = np.asarray(dist.frequencies_hz, dtype=np.float64)
                arrays["dist_thd_pct"] = np.asarray(dist.thd_percent, dtype=np.float32)
                arrays["dist_fund_db"] = np.asarray(dist.fundamental_db, dtype=np.float32)
                arrays["dist_headers"] = np.asarray(json.dumps(dist.headers))
                for order, key_name in ((2, "dist_h2_pct"), (3, "dist_h3_pct"), (5, "dist_h5_pct")):
                    h_arr = _extract_harmonic_percent(dist, order)
                    if h_arr is not None:
                        arrays[key_name] = h_arr

            tmp_npz = traces_dir / f".{record.trace_id}.{uuid.uuid4().hex}.tmp.npz"
            try:
                np.savez_compressed(str(tmp_npz), **arrays)
                os.replace(tmp_npz, npz_path)
            except Exception:
                tmp_npz.unlink(missing_ok=True)
                raise

            try:
                with self._connect() as conn:
                    conn.execute(
                        """
                        INSERT INTO traces (
                            trace_id, session_id, channel_id, stage, pass_number, label,
                            rew_measurement_id, trigger_method, has_fr, has_impulse,
                            has_distortion, peak_time_ms, current_hpf_hz, crossover_thd_pct,
                            snr_passed, snr_margin_db, snr_warning, tuning_mode, npz_path, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            record.trace_id,
                            record.session_id,
                            record.channel_id,
                            record.stage.value,
                            record.pass_number,
                            record.label,
                            record.rew_measurement_id,
                            record.trigger_method,
                            int(record.has_fr),
                            int(record.has_impulse),
                            int(record.has_distortion),
                            record.peak_time_ms,
                            record.current_hpf_hz,
                            record.crossover_thd_pct,
                            (1 if record.snr_passed else 0) if record.snr_passed is not None else None,
                            record.snr_margin_db,
                            record.snr_warning,
                            record.tuning_mode,
                            str(npz_path),
                            record.created_at,
                        ),
                    )
            except Exception:
                npz_path.unlink(missing_ok=True)
                raise
            return record

    @staticmethod
    def _row_to_trace(r: sqlite3.Row) -> TraceRecord:
        keys = set(r.keys())
        snr_raw = r["snr_passed"] if "snr_passed" in keys else None
        return TraceRecord(
            trace_id=r["trace_id"],
            session_id=r["session_id"],
            channel_id=r["channel_id"],
            stage=TraceStage(r["stage"]),
            pass_number=r["pass_number"],
            label=r["label"],
            rew_measurement_id=r["rew_measurement_id"],
            trigger_method=r["trigger_method"],
            has_fr=bool(r["has_fr"]),
            has_impulse=bool(r["has_impulse"]),
            has_distortion=bool(r["has_distortion"]),
            peak_time_ms=r["peak_time_ms"],
            current_hpf_hz=r["current_hpf_hz"] if "current_hpf_hz" in keys else None,
            crossover_thd_pct=r["crossover_thd_pct"] if "crossover_thd_pct" in keys else None,
            snr_passed=bool(snr_raw) if snr_raw is not None else None,
            snr_margin_db=r["snr_margin_db"] if "snr_margin_db" in keys else None,
            snr_warning=r["snr_warning"] if "snr_warning" in keys else None,
            tuning_mode=r["tuning_mode"] if "tuning_mode" in keys else None,
            created_at=r["created_at"],
        )

    def update_trace_metadata(
        self,
        trace_id: str,
        *,
        current_hpf_hz: Optional[float] = None,
        crossover_thd_pct: Optional[float] = None,
        snr_passed: Optional[bool] = None,
        snr_margin_db: Optional[float] = None,
        snr_warning: Optional[str] = None,
    ) -> Optional[TraceRecord]:
        _validate_safe_id(trace_id, "trace_id")
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    UPDATE traces
                    SET current_hpf_hz = COALESCE(?, current_hpf_hz),
                        crossover_thd_pct = COALESCE(?, crossover_thd_pct),
                        snr_passed = ?,
                        snr_margin_db = ?,
                        snr_warning = ?
                    WHERE trace_id = ?
                    """,
                    (
                        current_hpf_hz,
                        crossover_thd_pct,
                        (1 if snr_passed else 0) if snr_passed is not None else None,
                        snr_margin_db,
                        snr_warning,
                        trace_id,
                    ),
                )
                row = conn.execute("SELECT * FROM traces WHERE trace_id = ?", (trace_id,)).fetchone()
            return self._row_to_trace(row) if row is not None else None

    def list_traces(
        self,
        session_id: str,
        channel_id: Optional[str] = None,
        stage: Optional[TraceStage] = None,
    ) -> list[TraceRecord]:
        _validate_safe_id(session_id, "session_id")
        query = "SELECT * FROM traces WHERE session_id = ?"
        params: list[object] = [session_id]
        if channel_id is not None:
            query += " AND channel_id = ?"
            params.append(channel_id)
        if stage is not None:
            query += " AND stage = ?"
            params.append(stage.value)
        query += " ORDER BY created_at ASC"

        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()

        return [self._row_to_trace(r) for r in rows]

    def load_trace_arrays(self, trace_id: str) -> dict[str, np.ndarray]:
        _validate_safe_id(trace_id, "trace_id")
        with self._connect() as conn:
            row = conn.execute(
                "SELECT npz_path FROM traces WHERE trace_id = ?",
                (trace_id,),
            ).fetchone()
        if not row:
            raise FileNotFoundError(f"Trace '{trace_id}' not found.")
        npz_path = Path(row["npz_path"])
        if not npz_path.is_file():
            raise FileNotFoundError(f"Trace array file missing: {npz_path}")
        with np.load(str(npz_path), allow_pickle=False) as data:
            return {key: data[key].copy() for key in data.files}

    def delete_channel_traces(
        self,
        session_id: str,
        channel_id: str,
        stage: TraceStage,
    ) -> int:
        """Delete all saved traces (SQLite rows + .npz files) for a single channel and stage."""
        _validate_safe_id(session_id, "session_id")
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT trace_id, npz_path FROM traces WHERE session_id = ? AND channel_id = ? AND stage = ?",
                    (session_id, channel_id, stage.value),
                ).fetchall()
                if not rows:
                    return 0
                conn.execute(
                    "DELETE FROM traces WHERE session_id = ? AND channel_id = ? AND stage = ?",
                    (session_id, channel_id, stage.value),
                )
            for r in rows:
                Path(r["npz_path"]).unlink(missing_ok=True)
            return len(rows)

    def export_session_archive(self, session_id: str) -> bytes:
        """Package a session, its traces, preset snapshots, and calibration into a portable .zip archive."""
        _validate_safe_id(session_id, "session_id")
        with self._lock:
            session = self.get_session(session_id)
            if session is None:
                raise FileNotFoundError(f"Session '{session_id}' not found.")
            traces = self.list_traces(session_id)
            with self._connect() as conn:
                preset_rows = conn.execute(
                    """
                    SELECT * FROM preset_snapshots
                    WHERE session_id = ?
                    ORDER BY created_at DESC, rowid DESC
                    """,
                    (session_id,),
                ).fetchall()

            buf = io.BytesIO()
            with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("session.json", session.model_dump_json(indent=2))
                zf.writestr("traces.json", json.dumps([t.model_dump() for t in traces], indent=2))
                for tr in traces:
                    if not _is_safe_id(tr.trace_id):
                        continue
                    npz_path = _safe_path_under(self.projects_dir, session_id, "traces", f"{tr.trace_id}.npz")
                    if npz_path.is_file():
                        zf.write(str(npz_path), arcname=f"traces/{tr.trace_id}.npz")

                presets_meta: list[dict[str, Any]] = []
                for prow in preset_rows:
                    rec = self._row_to_snapshot(prow)
                    meta = rec.model_dump()
                    safe_name = _sanitize_filename(rec.original_filename, fallback="preset.bin")
                    arc_preset = f"presets/{rec.snapshot_id}_{safe_name}"
                    pfile = Path(prow["file_path"])
                    if pfile.is_file():
                        zf.write(str(pfile), arcname=arc_preset)
                        meta["archive_path"] = arc_preset
                    presets_meta.append(meta)
                zf.writestr("presets.json", json.dumps(presets_meta, indent=2))

                if session.calibration_file is not None:
                    safe_cal_name = _sanitize_filename(session.calibration_file.filename, fallback="mic.cal")
                    cal_bytes: Optional[bytes] = None
                    if session.calibration_file.saved_path:
                        cal_path = Path(session.calibration_file.saved_path)
                        if cal_path.is_file():
                            cal_bytes = cal_path.read_bytes()
                    if cal_bytes is None and session.calibration_file.raw_content:
                        cal_bytes = session.calibration_file.raw_content.encode("utf-8")
                    if cal_bytes is not None:
                        zf.writestr(f"calibrations/{safe_cal_name}", cal_bytes)
            return buf.getvalue()

    def import_session_archive(self, zip_bytes: bytes) -> TuningSession:
        """Restore a portable .utt.zip session archive (validating paths and assigning fresh IDs on collision)."""
        with self._lock:
            buf = io.BytesIO(zip_bytes)
            with zipfile.ZipFile(buf, mode="r") as zf:
                infos = zf.infolist()
                names: set[str] = set()
                for info in infos:
                    _validate_zip_member(info.filename)
                    names.add(info.filename)

                if "session.json" not in names:
                    raise ValueError("Invalid UTT session backup: missing session.json.")
                session = TuningSession.model_validate_json(zf.read("session.json").decode("utf-8"))
                traces_raw: list[dict[str, object]] = (
                    json.loads(zf.read("traces.json").decode("utf-8")) if "traces.json" in names else []
                )
                presets_raw: list[dict[str, Any]] = (
                    json.loads(zf.read("presets.json").decode("utf-8")) if "presets.json" in names else []
                )

                old_session_id = session.session_id
                session_unsafe = not _is_safe_id(old_session_id)
                existing = None if session_unsafe else self.get_session(old_session_id)
                session_reassigned = session_unsafe or (existing is not None)
                if session_reassigned:
                    session.session_id = str(uuid.uuid4())
                    if existing is not None and not session.name.endswith("(Imported)"):
                        session.name = f"{session.name} (Imported)"
                _validate_safe_id(session.session_id, "session_id")
                _safe_path_under(self.projects_dir, session.session_id)

                trace_id_map: dict[str, str] = {}
                restored_traces: list[tuple[TraceRecord, Optional[bytes]]] = []
                with self._connect() as conn:
                    for raw in traces_raw:
                        tr = TraceRecord.model_validate(raw)
                        old_tid = tr.trace_id
                        tid_unsafe = not _is_safe_id(old_tid)
                        tid_exists = (
                            False
                            if tid_unsafe
                            else (
                                conn.execute(
                                    "SELECT 1 FROM traces WHERE trace_id = ?", (old_tid,)
                                ).fetchone()
                                is not None
                            )
                        )
                        if session_reassigned or tid_unsafe or tid_exists:
                            new_tid = str(uuid.uuid4())
                            if not tid_unsafe:
                                trace_id_map[old_tid] = new_tid
                            tr.trace_id = new_tid
                        _validate_safe_id(tr.trace_id, "trace_id")
                        tr.session_id = session.session_id
                        arc_npz = f"traces/{old_tid}.npz"
                        npz_data = zf.read(arc_npz) if (not tid_unsafe and arc_npz in names) else None
                        restored_traces.append((tr, npz_data))

                    restored_presets: list[tuple[PresetSnapshotRecord, Optional[bytes], str]] = []
                    for praw in presets_raw:
                        old_sid = str(praw.get("snapshot_id") or "")
                        sid_unsafe = not _is_safe_id(old_sid)
                        sid_exists = (
                            False
                            if sid_unsafe
                            else (
                                conn.execute(
                                    "SELECT 1 FROM preset_snapshots WHERE snapshot_id = ?",
                                    (old_sid,),
                                ).fetchone()
                                is not None
                            )
                        )
                        new_sid = str(uuid.uuid4()) if (session_reassigned or sid_unsafe or sid_exists) else old_sid
                        _validate_safe_id(new_sid, "snapshot_id")
                        orig_name = str(praw.get("original_filename") or "preset.bin")
                        safe_name = _sanitize_filename(orig_name, fallback="preset.bin")
                        arc_hint = praw.get("archive_path")
                        preset_bytes: Optional[bytes] = None
                        if isinstance(arc_hint, str) and arc_hint.startswith("presets/") and arc_hint in names:
                            preset_bytes = zf.read(arc_hint)
                        elif not sid_unsafe:
                            fallback_arc = f"presets/{old_sid}_{safe_name}"
                            if fallback_arc in names:
                                preset_bytes = zf.read(fallback_arc)
                        rec = PresetSnapshotRecord(
                            snapshot_id=new_sid,
                            session_id=session.session_id,
                            title=str(praw.get("title") or orig_name),
                            step_tag=str(praw.get("step_tag") or "manual"),
                            original_filename=orig_name,
                            size_bytes=len(preset_bytes) if preset_bytes is not None else int(praw.get("size_bytes") or 0),
                            starred=bool(praw.get("starred", False)),
                            notes=str(praw.get("notes") or ""),
                            created_at=str(praw.get("created_at") or datetime.now(timezone.utc).isoformat()),
                        )
                        restored_presets.append((rec, preset_bytes, safe_name))

                if session.ambient_baseline_trace_id and session.ambient_baseline_trace_id in trace_id_map:
                    session.ambient_baseline_trace_id = trace_id_map[session.ambient_baseline_trace_id]

                written_files: list[Path] = []
                try:
                    if session.calibration_file is not None:
                        safe_cal_name = _sanitize_filename(session.calibration_file.filename, fallback="mic.cal")
                        cal_arc = f"calibrations/{safe_cal_name}"
                        if cal_arc not in names:
                            cal_candidates = sorted(
                                n for n in names if n.startswith("calibrations/") and not n.endswith("/")
                            )
                            cal_arc = cal_candidates[0] if cal_candidates else ""
                        cal_bytes: Optional[bytes] = None
                        if cal_arc and cal_arc in names:
                            cal_bytes = zf.read(cal_arc)
                        elif session.calibration_file.raw_content:
                            cal_bytes = session.calibration_file.raw_content.encode("utf-8")
                        if cal_bytes is not None:
                            cal_dir = self.db_path.parent / "calibrations"
                            cal_dir.mkdir(parents=True, exist_ok=True)
                            dest_cal = _safe_path_under(cal_dir, f"{session.session_id}_{safe_cal_name}")
                            _atomic_write_bytes(dest_cal, cal_bytes)
                            written_files.append(dest_cal)
                            session.calibration_file.saved_path = str(dest_cal)
                            if not session.calibration_file.raw_content:
                                session.calibration_file.raw_content = cal_bytes.decode("utf-8", errors="replace")
                        else:
                            session.calibration_file.saved_path = None

                    traces_dir = _safe_path_under(self.projects_dir, session.session_id, "traces")
                    traces_dir.mkdir(parents=True, exist_ok=True)
                    presets_dir = _safe_path_under(self.projects_dir, session.session_id, "presets")
                    if restored_presets:
                        presets_dir.mkdir(parents=True, exist_ok=True)

                    trace_paths: list[Path] = []
                    for tr, npz_data in restored_traces:
                        npz_path = _safe_path_under(traces_dir, f"{tr.trace_id}.npz")
                        if npz_data is not None:
                            _atomic_write_bytes(npz_path, npz_data)
                            written_files.append(npz_path)
                        trace_paths.append(npz_path)

                    preset_paths: list[Path] = []
                    for rec, preset_bytes, safe_name in restored_presets:
                        dest_preset = _safe_path_under(presets_dir, f"{rec.snapshot_id}_{safe_name}")
                        if preset_bytes is not None:
                            _atomic_write_bytes(dest_preset, preset_bytes)
                            written_files.append(dest_preset)
                        preset_paths.append(dest_preset)

                    session.updated_at = datetime.now(timezone.utc).isoformat()
                    payload = session.model_dump_json()
                    with self._connect() as conn:
                        conn.execute(
                            """
                            INSERT INTO sessions (session_id, name, updated_at, payload_json)
                            VALUES (?, ?, ?, ?)
                            """,
                            (session.session_id, session.name, session.updated_at, payload),
                        )
                        for (tr, _npz_data), npz_path in zip(restored_traces, trace_paths):
                            conn.execute(
                                """
                                INSERT INTO traces (
                                    trace_id, session_id, channel_id, stage, pass_number, label,
                                    rew_measurement_id, trigger_method, has_fr, has_impulse,
                                    has_distortion, peak_time_ms, current_hpf_hz, crossover_thd_pct,
                                    snr_passed, snr_margin_db, snr_warning, tuning_mode, npz_path, created_at
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                (
                                    tr.trace_id,
                                    tr.session_id,
                                    tr.channel_id,
                                    tr.stage.value,
                                    tr.pass_number,
                                    tr.label,
                                    tr.rew_measurement_id,
                                    tr.trigger_method,
                                    int(tr.has_fr),
                                    int(tr.has_impulse),
                                    int(tr.has_distortion),
                                    tr.peak_time_ms,
                                    tr.current_hpf_hz,
                                    tr.crossover_thd_pct,
                                    (1 if tr.snr_passed else 0) if tr.snr_passed is not None else None,
                                    tr.snr_margin_db,
                                    tr.snr_warning,
                                    tr.tuning_mode,
                                    str(npz_path),
                                    tr.created_at,
                                ),
                            )
                        for (rec, _pbytes, _sname), dest_preset in zip(restored_presets, preset_paths):
                            conn.execute(
                                """
                                INSERT INTO preset_snapshots (
                                    snapshot_id, session_id, title, step_tag, original_filename,
                                    size_bytes, starred, notes, file_path, created_at
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                (
                                    rec.snapshot_id,
                                    rec.session_id,
                                    rec.title,
                                    rec.step_tag,
                                    rec.original_filename,
                                    rec.size_bytes,
                                    int(rec.starred),
                                    rec.notes,
                                    str(dest_preset),
                                    rec.created_at,
                                ),
                            )
                except Exception:
                    for wf in written_files:
                        wf.unlink(missing_ok=True)
                    raise
                return session

    # ---- DSP Preset Snapshot Vault (Rolling 20 + Star Protection) ----

    def _row_to_snapshot(self, row: sqlite3.Row) -> PresetSnapshotRecord:
        return PresetSnapshotRecord(
            snapshot_id=row["snapshot_id"],
            session_id=row["session_id"],
            title=row["title"],
            step_tag=row["step_tag"],
            original_filename=row["original_filename"],
            size_bytes=int(row["size_bytes"]),
            starred=bool(row["starred"]),
            notes=row["notes"] or "",
            created_at=row["created_at"],
        )

    def save_preset_snapshot(
        self,
        session_id: str,
        title: str,
        step_tag: str,
        original_filename: str,
        raw_bytes: bytes,
        *,
        starred: bool = False,
        notes: str = "",
        max_unstarred: int = 20,
    ) -> PresetSnapshotRecord:
        """Persist a DSP preset file and enforce a rolling unstarred cap (starred always kept)."""
        _validate_safe_id(session_id, "session_id")
        with self._lock:
            snapshot_id = str(uuid.uuid4())
            safe_name = _sanitize_filename(original_filename, fallback="preset.bin")
            presets_dir = _safe_path_under(self.projects_dir, session_id, "presets")
            presets_dir.mkdir(parents=True, exist_ok=True)
            dest_path = _safe_path_under(presets_dir, f"{snapshot_id}_{safe_name}")
            _atomic_write_bytes(dest_path, raw_bytes)

            created_at = datetime.now(timezone.utc).isoformat()
            try:
                with self._connect() as conn:
                    conn.execute(
                        """
                        INSERT INTO preset_snapshots (
                            snapshot_id, session_id, title, step_tag, original_filename,
                            size_bytes, starred, notes, file_path, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            snapshot_id,
                            session_id,
                            title.strip() or original_filename,
                            step_tag.strip() or "manual",
                            original_filename,
                            len(raw_bytes),
                            int(bool(starred)),
                            notes,
                            str(dest_path),
                            created_at,
                        ),
                    )
                    # Prune oldest unstarred snapshots above max_unstarred cap; starred snapshots stay untouched
                    unstarred_rows = conn.execute(
                        """
                        SELECT snapshot_id, file_path FROM preset_snapshots
                        WHERE session_id = ? AND starred = 0
                        ORDER BY created_at DESC, rowid DESC
                        """,
                        (session_id,),
                    ).fetchall()
                    if len(unstarred_rows) > max_unstarred:
                        for old_row in unstarred_rows[max_unstarred:]:
                            conn.execute(
                                "DELETE FROM preset_snapshots WHERE snapshot_id = ?",
                                (old_row["snapshot_id"],),
                            )
                            try:
                                Path(old_row["file_path"]).unlink(missing_ok=True)
                            except OSError:
                                pass
            except Exception:
                dest_path.unlink(missing_ok=True)
                raise

            return PresetSnapshotRecord(
                snapshot_id=snapshot_id,
                session_id=session_id,
                title=title.strip() or original_filename,
                step_tag=step_tag.strip() or "manual",
                original_filename=original_filename,
                size_bytes=len(raw_bytes),
                starred=bool(starred),
                notes=notes,
                created_at=created_at,
            )

    def list_preset_snapshots(
        self,
        session_id: str,
        *,
        starred_only: bool = False,
    ) -> list[PresetSnapshotRecord]:
        _validate_safe_id(session_id, "session_id")
        with self._connect() as conn:
            if starred_only:
                rows = conn.execute(
                    """
                    SELECT * FROM preset_snapshots
                    WHERE session_id = ? AND starred = 1
                    ORDER BY created_at DESC, rowid DESC
                    """,
                    (session_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM preset_snapshots
                    WHERE session_id = ?
                    ORDER BY created_at DESC, rowid DESC
                    """,
                    (session_id,),
                ).fetchall()
        return [self._row_to_snapshot(r) for r in rows]

    def get_preset_snapshot_file(
        self,
        session_id: str,
        snapshot_id: str,
    ) -> Optional[tuple[PresetSnapshotRecord, Path]]:
        _validate_safe_id(session_id, "session_id")
        _validate_safe_id(snapshot_id, "snapshot_id")
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM preset_snapshots WHERE session_id = ? AND snapshot_id = ?",
                (session_id, snapshot_id),
            ).fetchone()
        if not row:
            return None
        return self._row_to_snapshot(row), Path(row["file_path"])

    def update_preset_snapshot(
        self,
        session_id: str,
        snapshot_id: str,
        *,
        starred: Optional[bool] = None,
        title: Optional[str] = None,
        notes: Optional[str] = None,
    ) -> Optional[PresetSnapshotRecord]:
        _validate_safe_id(session_id, "session_id")
        _validate_safe_id(snapshot_id, "snapshot_id")
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM preset_snapshots WHERE session_id = ? AND snapshot_id = ?",
                    (session_id, snapshot_id),
                ).fetchone()
                if not row:
                    return None
                next_starred = int(starred) if starred is not None else int(row["starred"])
                next_title = title.strip() if title is not None and title.strip() else row["title"]
                next_notes = notes if notes is not None else row["notes"]
                conn.execute(
                    """
                    UPDATE preset_snapshots
                    SET starred = ?, title = ?, notes = ?
                    WHERE session_id = ? AND snapshot_id = ?
                    """,
                    (next_starred, next_title, next_notes, session_id, snapshot_id),
                )
                updated = conn.execute(
                    "SELECT * FROM preset_snapshots WHERE session_id = ? AND snapshot_id = ?",
                    (session_id, snapshot_id),
                ).fetchone()
            return self._row_to_snapshot(updated) if updated else None

    def delete_preset_snapshot(self, session_id: str, snapshot_id: str) -> bool:
        _validate_safe_id(session_id, "session_id")
        _validate_safe_id(snapshot_id, "snapshot_id")
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT file_path FROM preset_snapshots WHERE session_id = ? AND snapshot_id = ?",
                    (session_id, snapshot_id),
                ).fetchone()
                if not row:
                    return False
                conn.execute(
                    "DELETE FROM preset_snapshots WHERE session_id = ? AND snapshot_id = ?",
                    (session_id, snapshot_id),
                )
            try:
                Path(row["file_path"]).unlink(missing_ok=True)
            except OSError:
                pass
            return True
