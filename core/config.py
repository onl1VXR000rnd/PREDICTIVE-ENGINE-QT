"""Konfigurasi engine: Settings (Pydantic), Template Registry, dan ConfigStore.

Tanggung jawab:
- load + validasi config/settings.yaml dan config/templates/*.json
- update settings dari WebUI dengan validasi ulang + penulisan atomik + diff
- menyediakan fallback sesi trading dan daftar indikator EA
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, ValidationInfo, field_validator, model_validator

from core import HOST, PORT

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_DIR = REPO_ROOT / "config"

Timeframe = Literal["M5", "M15", "M30", "H1", "H4", "D1"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]

# Baseline yang sudah punya implementasi nyata di fase ini.
# Template dengan baseline lain ditandai tidak valid (jujur), bukan dijalankan sebagai stub.
SUPPORTED_BASELINES: frozenset[str] = frozenset({"vol_regime_only", "trend_follow", "mean_reversion", "breakout"})

SETTINGS_HEADER = (
    "# =============================================================================\n"
    "# PREDICTIVE ENGINE - runtime settings (ditulis otomatis oleh engine)\n"
    "# Perubahan lewat WebUI disimpan atomik ke file ini; komentar manual akan hilang.\n"
    "# =============================================================================\n"
)


class ConfigError(RuntimeError):
    """Konfigurasi tidak bisa dimuat (file hilang, YAML rusak, nilai tidak valid)."""


class SettingsValidationError(ValueError):
    """Settings hasil edit WebUI ditolak; fields berisi pesan per path field."""

    def __init__(self, fields: dict[str, str]) -> None:
        self.fields = dict(fields)
        super().__init__("settings validation failed: " + "; ".join(f"{k}: {v}" for k, v in self.fields.items()))


def atomic_write_text(path: Path, text: str) -> None:
    """Tulis file secara atomik: *.tmp di direktori yang sama -> flush + fsync -> os.replace()."""

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    finally:
        # Bersihkan sisa tmp bila penulisan gagal sebelum replace.
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _format_validation_errors(exc: ValidationError) -> dict[str, str]:
    fields: dict[str, str] = {}
    for err in exc.errors():
        loc = ".".join(str(part) for part in err.get("loc", ())) or "<root>"
        message = str(err.get("msg", "invalid value"))
        fields[loc] = f"{fields[loc]}; {message}" if loc in fields else message
    return fields


class GeneralSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    port: int = Field(default=PORT, ge=1024, le=65535)
    # Lock keamanan: server hanya bind loopback.
    host: Literal["127.0.0.1"] = "127.0.0.1"
    settle_delay_seconds: int = Field(default=2, ge=0, le=30)
    log_level: LogLevel = "INFO"
    open_browser_on_start: bool = True
    auto_start_engine: bool = True
    data_dir: str = Field(default="data", pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

    @field_validator("port")
    @classmethod
    def _port_is_locked(cls, value: int) -> int:
        if value != PORT:
            raise ValueError(f"port is locked to {PORT}")
        return value


class SymbolSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(default="XAUUSD", pattern=r"^[A-Z0-9][A-Z0-9._#-]{1,31}$")
    timeframe: Timeframe = "M15"
    broker_suffix: str = Field(default="", pattern=r"^[A-Za-z0-9._-]{0,12}$")
    horizon_bars: int = Field(default=4, ge=1, le=64)
    backfill_bars: int = Field(default=30000, ge=500, le=200000)
    bars_required: int = Field(default=500, ge=50, le=50000)

    @field_validator("bars_required")
    @classmethod
    def _bars_required_within_backfill(cls, value: int, info: ValidationInfo) -> int:
        backfill = info.data.get("backfill_bars")
        if backfill is not None and value > backfill:
            raise ValueError("bars_required must be <= backfill_bars")
        return value


class StrategySettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    template: str = Field(default="vol_regime_only", pattern=r"^[a-z0-9_]{2,32}$")
    signal_policy: Literal["validated_only", "directional_provisional"] = "validated_only"


class DecisionSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    theta_dir: float = Field(default=0.55, ge=0.50, le=0.95)
    theta_margin: float = Field(default=0.05, ge=0.0, le=0.50)
    theta_ev_pips: float = Field(default=0.0, ge=-10.0, le=50.0)
    cooldown_bars: int = Field(default=4, ge=0, le=100)

    @field_validator("theta_margin")
    @classmethod
    def _margin_relation(cls, value: float, info: ValidationInfo) -> float:
        theta_dir = info.data.get("theta_dir")
        if theta_dir is not None and theta_dir + value > 1.0:
            raise ValueError("theta_dir + theta_margin must be <= 1.0")
        return value


class RiskSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    risk_pct: float = Field(default=0.5, ge=0.01, le=10.0)
    max_daily_dd_pct: float = Field(default=2.0, ge=0.1, le=50.0)
    max_positions: int = Field(default=1, ge=0, le=100)
    spread_max_pips: float = Field(default=4.0, ge=0.1, le=100.0)
    vol_min_ratio: float = Field(default=0.5, ge=0.1, le=5.0)
    vol_max_ratio: float = Field(default=3.0, ge=0.1, le=10.0)
    commission_per_lot_override: float | None = Field(default=None, ge=0.0, le=1000.0)
    lot_min: float = Field(default=0.01, gt=0.0, le=100.0)
    lot_step: float = Field(default=0.01, gt=0.0, le=10.0)
    mc_paths: int = Field(default=5000, ge=2000, le=10000)
    mc_seed: int = Field(default=42, ge=0, le=2147483647)
    mc_student_t_df: float = Field(default=5.0, gt=2.0, le=30.0)
    max_dd_breach_prob: float = Field(default=0.20, ge=0.0, le=1.0)

    @field_validator("vol_max_ratio")
    @classmethod
    def _vol_relation(cls, value: float, info: ValidationInfo) -> float:
        vol_min = info.data.get("vol_min_ratio")
        if vol_min is not None and value <= vol_min:
            raise ValueError("vol_max_ratio must be greater than vol_min_ratio")
        return value


class EaSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    heartbeat_seconds: int = Field(default=5, ge=1, le=60)
    timeout_seconds: int = Field(default=15, ge=3, le=300)
    snapshot_interval_seconds: int = Field(default=60, ge=10, le=3600)
    request_snapshot: bool = False
    use_socket: bool = True
    socket_host: Literal["127.0.0.1"] = "127.0.0.1"
    socket_port: int = Field(default=18089, ge=1024, le=65535)

    @model_validator(mode="before")
    @classmethod
    def _legacy_socket_enabled(cls, data: Any) -> Any:
        if isinstance(data, dict) and "socket_enabled" in data:
            payload = dict(data)
            legacy = payload.pop("socket_enabled")
            payload.setdefault("use_socket", legacy)
            return payload
        return data

    @field_validator("timeout_seconds")
    @classmethod
    def _timeout_relation(cls, value: int, info: ValidationInfo) -> int:
        heartbeat = info.data.get("heartbeat_seconds")
        if heartbeat is not None and value < 2 * heartbeat:
            raise ValueError("timeout_seconds must be >= 2 x heartbeat_seconds")
        return value

    @field_validator("socket_port")
    @classmethod
    def _socket_port_distinct_from_engine(cls, value: int) -> int:
        if value == PORT:
            raise ValueError(f"socket_port must differ from engine port {PORT}")
        return value


class CalendarMt5Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    interval_seconds: int = Field(default=900, ge=60, le=86400)


class AlphaVantageSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    api_key_obfuscated: str = Field(default="", max_length=128)
    interval_seconds: int = Field(default=3600, ge=60, le=86400)
    cache_ttl_seconds: int = Field(default=86400, ge=60, le=604800)


class OsintSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    interval_seconds: int = Field(default=1800, ge=60, le=86400)
    feeds: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("feeds")
    @classmethod
    def _clean_feeds(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in value:
            text = item.strip()
            if not text:
                raise ValueError("feed names must not be empty")
            if len(text) > 64:
                raise ValueError("feed names must be <= 64 characters")
            cleaned.append(text)
        return cleaned


class MarketDataSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    auto_reconnect_mt5: bool = True
    mt5_reconnect_interval_seconds: int = Field(default=30, ge=5, le=600)
    calendar_mt5: CalendarMt5Settings = Field(default_factory=CalendarMt5Settings)
    alpha_vantage: AlphaVantageSettings = Field(default_factory=AlphaVantageSettings)
    osint: OsintSettings = Field(default_factory=OsintSettings)


class ControlSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    command_ttl_seconds: int = Field(default=15, ge=5, le=600)


class LoggingSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level: LogLevel = "INFO"
    max_lines: int = Field(default=2000, ge=100, le=100000)
    retain_days: int = Field(default=14, ge=1, le=365)


class MarketStateSettings(BaseModel):
    """Phase 2 (L1) market-state model parameters."""

    model_config = ConfigDict(extra="forbid")

    ewma_lambda: float = Field(default=0.94, ge=0.80, le=0.995)
    garch_window_bars: int = Field(default=750, ge=100, le=50000)
    garch_min_observations: int = Field(default=250, ge=80, le=5000)
    garch_refit_interval_bars: int = Field(default=48, ge=1, le=1000)
    hmm_window_bars: int = Field(default=500, ge=80, le=50000)
    hmm_min_observations: int = Field(default=120, ge=80, le=5000)
    hmm_refit_interval_bars: int = Field(default=96, ge=1, le=1000)
    hmm_n_iter: int = Field(default=60, ge=10, le=500)
    kalman_window_bars: int = Field(default=750, ge=30, le=50000)
    kalman_q_level: float = Field(default=1e-5, gt=0.0, le=1.0)
    kalman_q_slope: float = Field(default=1e-8, gt=0.0, le=1.0)
    kalman_r_obs: float = Field(default=1e-6, gt=0.0, le=1.0)
    kalman_z_threshold: float = Field(default=1.5, gt=0.0, le=10.0)
    eval_window_bars: int = Field(default=250, ge=50, le=5000)
    eval_refit_interval_bars: int = Field(default=96, ge=1, le=1000)

    @field_validator("garch_min_observations")
    @classmethod
    def _garch_min_within_window(cls, value: int, info: ValidationInfo) -> int:
        window = info.data.get("garch_window_bars")
        if window is not None and value > window:
            raise ValueError("garch_min_observations must be <= garch_window_bars")
        return value

    @field_validator("hmm_min_observations")
    @classmethod
    def _hmm_min_within_window(cls, value: int, info: ValidationInfo) -> int:
        window = info.data.get("hmm_window_bars")
        if window is not None and value > window:
            raise ValueError("hmm_min_observations must be <= hmm_window_bars")
        return value


class BacktestSettings(BaseModel):
    """Phase 3 (L2) walk-forward protocol and release gate thresholds."""

    model_config = ConfigDict(extra="forbid")

    dev_fraction: float = Field(default=0.8, ge=0.5, le=0.95)
    folds: int = Field(default=3, ge=2, le=10)
    min_train_bars: int = Field(default=200, ge=50, le=5000)
    embargo_bars: int = Field(default=96, ge=0, le=5000)
    risk_per_trade_pct: float = Field(default=0.5, gt=0.0, le=5.0)
    min_trades_dev: int = Field(default=30, ge=5, le=10000)
    min_test_samples: int = Field(default=50, ge=10, le=100000)
    pf_min_dev: float = Field(default=1.15, ge=0.0, le=10.0)
    sharpe_min_dev: float = Field(default=0.5, ge=-10.0, le=10.0)
    max_dd_max_dev_pct: float = Field(default=10.0, gt=0.0, le=100.0)
    win_rate_min: float = Field(default=0.45, ge=0.0, le=1.0)
    avg_trade_min_pips: float = Field(default=0.0, ge=-10.0, le=100.0)
    holdout_pf_min: float = Field(default=1.10, ge=0.0, le=10.0)
    holdout_sharpe_min: float = Field(default=0.0, ge=-10.0, le=10.0)
    ece_bins: int = Field(default=10, ge=2, le=50)
    ml_min_rows: int = Field(default=80, ge=20, le=10000)
    ml_calibration_fraction: float = Field(default=0.25, ge=0.05, le=0.5)
    ml_min_isotonic_samples: int = Field(default=500, ge=20, le=100000)
    ml_bootstrap_models: int = Field(default=4, ge=0, le=12)
    ml_seed: int = Field(default=42, ge=0, le=2**31 - 1)
    ml_ablation_enabled: bool = True

    @field_validator("ml_min_isotonic_samples")
    @classmethod
    def _isotonic_within_min_rows(cls, value: int, info: ValidationInfo) -> int:
        min_rows = info.data.get("ml_min_rows")
        if min_rows is not None and value <= min_rows:
            raise ValueError("ml_min_isotonic_samples must be > ml_min_rows")
        return value


class ForwardSettings(BaseModel):
    """Phase 6: uji maju demo - scoreboard, kalibrasi forward, drift vs OOS."""

    model_config = ConfigDict(extra="forbid")

    min_resolved: int = Field(default=20, ge=1, le=10000)
    drift_min_samples: int = Field(default=20, ge=5, le=2000)
    rolling_window: int = Field(default=50, ge=5, le=2000)
    drift_margin: float = Field(default=0.08, ge=0.0, le=1.0)
    ece_bins: int = Field(default=10, ge=2, le=50)
    bar_limit: int = Field(default=6000, ge=500, le=20000)

    @field_validator("rolling_window")
    @classmethod
    def _window_covers_min_samples(cls, value: int, info: ValidationInfo) -> int:
        min_samples = info.data.get("drift_min_samples")
        if min_samples is not None and value < min_samples:
            raise ValueError("rolling_window must be >= drift_min_samples")
        return value


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0.0"] = "1.0.0"
    general: GeneralSettings = Field(default_factory=GeneralSettings)
    symbol: SymbolSettings = Field(default_factory=SymbolSettings)
    strategy: StrategySettings = Field(default_factory=StrategySettings)
    decision: DecisionSettings = Field(default_factory=DecisionSettings)
    risk: RiskSettings = Field(default_factory=RiskSettings)
    ea: EaSettings = Field(default_factory=EaSettings)
    control: ControlSettings = Field(default_factory=ControlSettings)
    market_data: MarketDataSettings = Field(default_factory=MarketDataSettings)
    logging: LoggingSettings = Field(default_factory=LoggingSettings)
    market_state: MarketStateSettings = Field(default_factory=MarketStateSettings)
    backtest: BacktestSettings = Field(default_factory=BacktestSettings)
    forward: ForwardSettings = Field(default_factory=ForwardSettings)

    @model_validator(mode="before")
    @classmethod
    def _legacy_command_ttl(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        ea = data.get("ea")
        if not isinstance(ea, dict) or "command_ttl_seconds" not in ea:
            return data
        payload = dict(data)
        ea_copy = dict(ea)
        legacy = ea_copy.pop("command_ttl_seconds")
        payload["ea"] = ea_copy
        control = dict(payload.get("control") or {})
        control.setdefault("command_ttl_seconds", legacy)
        payload["control"] = control
        return payload


class BaselineSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str = Field(pattern=r"^[a-z0-9_]{2,32}$")
    params: dict[str, Any] = Field(default_factory=dict)


class LabelingSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    k_tp: float = Field(gt=0.0, le=20.0)
    k_sl: float = Field(gt=0.0, le=20.0)
    barrier_atr: int = Field(ge=2, le=200)
    cost_model: Literal["spread_plus_commission", "spread_only"]


class MlSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    model: str | None = None
    calibration: str | None = None
    min_train_bars: int = Field(default=5000, ge=0)


class FeaturesSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    include_ea_indicators: list[str] = Field(default_factory=list, max_length=50)
    include_regime: bool = True


class StrategyTemplate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9_]{2,32}$")
    version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)
    default_symbol: str = Field(pattern=r"^[A-Z0-9][A-Z0-9._#-]{1,31}$")
    default_timeframe: Timeframe
    horizon_bars: int = Field(ge=1, le=64)
    baseline: BaselineSpec
    labeling: LabelingSpec
    ml: MlSpec
    decision: DecisionSettings
    risk: RiskSettings
    features: FeaturesSpec
    status: Literal["validated", "candidate", "rejected"]


class SessionWindow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    day: int = Field(ge=0, le=6)  # konvensi MQL5: 0=Minggu .. 6=Sabtu
    from_min: int = Field(ge=0, le=1439)
    to_min: int = Field(ge=0, le=1439)

    @field_validator("to_min")
    @classmethod
    def _window_order(cls, value: int, info: ValidationInfo) -> int:
        start = info.data.get("from_min")
        if start is not None and value < start:
            raise ValueError("to_min must be >= from_min")
        return value


class SessionFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0.0"]
    source: str
    timezone: Literal["UTC"]
    description: str = ""
    sessions: list[SessionWindow]


class EaIndicatorsFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0.0"]
    description: str = ""
    indicators: list[dict[str, Any]] = Field(default_factory=list, max_length=50)


class TemplateRegistry:
    """Memuat semua template di config/templates/ beserta status validasinya."""

    def __init__(self, templates_dir: Path) -> None:
        self.templates_dir = templates_dir
        self._templates: dict[str, StrategyTemplate] = {}
        self._entries: list[dict[str, Any]] = []

    def load(self) -> None:
        self._templates.clear()
        self._entries.clear()
        files = sorted(self.templates_dir.glob("*.json")) if self.templates_dir.is_dir() else []
        for path in files:
            entry: dict[str, Any] = {
                "file": path.name,
                "id": path.stem,
                "name": None,
                "version": None,
                "status": None,
                "baseline_type": None,
                "valid": False,
                "error": None,
            }
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                template = StrategyTemplate.model_validate(raw)
            except json.JSONDecodeError as exc:
                entry["error"] = f"invalid JSON: {exc.msg}"
                self._entries.append(entry)
                continue
            except ValidationError as exc:
                fields = _format_validation_errors(exc)
                entry["error"] = "; ".join(f"{k}: {v}" for k, v in fields.items())
                self._entries.append(entry)
                continue
            except OSError as exc:
                entry["error"] = f"cannot read file: {exc}"
                self._entries.append(entry)
                continue

            entry.update(
                id=template.id,
                name=template.name,
                version=template.version,
                status=template.status,
                baseline_type=template.baseline.type,
            )
            if template.id != path.stem:
                entry["error"] = f"template id '{template.id}' does not match filename '{path.stem}'"
            elif template.baseline.type not in SUPPORTED_BASELINES:
                entry["error"] = f"baseline type '{template.baseline.type}' is not implemented"
            elif template.id in self._templates:
                entry["error"] = f"duplicate template id '{template.id}'"
            else:
                entry["valid"] = True
                self._templates[template.id] = template
            self._entries.append(entry)

    @property
    def templates(self) -> dict[str, StrategyTemplate]:
        return dict(self._templates)

    def has(self, template_id: str) -> bool:
        return template_id in self._templates

    def get(self, template_id: str) -> StrategyTemplate:
        try:
            return self._templates[template_id]
        except KeyError as exc:
            raise ConfigError(f"strategy template '{template_id}' is not available") from exc

    def summary(self) -> list[dict[str, Any]]:
        return [dict(entry) for entry in self._entries]


def flatten_diff(old: Any, new: Any, prefix: str = "") -> list[dict[str, Any]]:
    """Bandingkan dua dokumen settings menjadi daftar {path, old, new} per leaf field."""

    diffs: list[dict[str, Any]] = []
    if isinstance(old, dict) and isinstance(new, dict):
        for key in sorted(set(old) | set(new)):
            path = f"{prefix}.{key}" if prefix else str(key)
            if key not in old:
                diffs.append({"path": path, "old": None, "new": new[key]})
            elif key not in new:
                diffs.append({"path": path, "old": old[key], "new": None})
            else:
                diffs.extend(flatten_diff(old[key], new[key], path))
    elif old != new:
        diffs.append({"path": prefix, "old": old, "new": new})
    return diffs


class ConfigStore:
    """Penyimpan settings + template yang thread-safe untuk server dan engine."""

    def __init__(self, config_dir: Path | str | None = None) -> None:
        self.config_dir = Path(config_dir) if config_dir is not None else DEFAULT_CONFIG_DIR
        self.settings_path = self.config_dir / "settings.yaml"
        self.templates_dir = self.config_dir / "templates"
        self.sessions_path = self.config_dir / "sessions_default.json"
        self.ea_indicators_path = self.config_dir / "ea_indicators.json"
        self._lock = threading.RLock()
        self._settings: Settings | None = None
        self._sessions_default: SessionFile | None = None
        self.registry = TemplateRegistry(self.templates_dir)
        self.load()

    def load(self) -> None:
        with self._lock:
            if not self.settings_path.is_file():
                raise ConfigError(f"settings file not found: {self.settings_path}")
            try:
                raw = yaml.safe_load(self.settings_path.read_text(encoding="utf-8"))
            except yaml.YAMLError as exc:
                raise ConfigError(f"cannot parse {self.settings_path.name}: {exc}") from exc
            if not isinstance(raw, dict):
                raise ConfigError(f"{self.settings_path.name} must contain a YAML mapping")

            self.registry.load()
            if not self.registry.templates:
                details = "; ".join(f"{e['file']}: {e['error']}" for e in self.registry.summary()) or "no template files"
                raise ConfigError(f"no valid strategy template found in {self.templates_dir} ({details})")

            try:
                settings = Settings.model_validate(raw)
            except ValidationError as exc:
                fields = _format_validation_errors(exc)
                raise ConfigError(f"invalid settings.yaml: " + "; ".join(f"{k}: {v}" for k, v in fields.items())) from exc

            if not self.registry.has(settings.strategy.template):
                raise ConfigError(f"active template '{settings.strategy.template}' is not available or invalid")

            self._settings = settings
            self._sessions_default = None

    @property
    def settings(self) -> Settings:
        with self._lock:
            if self._settings is None:
                raise ConfigError("config store is not loaded")
            return self._settings.model_copy(deep=True)

    def raw_settings(self) -> dict[str, Any]:
        return self.settings.model_dump(mode="json")

    def update_settings(self, payload: Any) -> tuple[Settings, list[dict[str, Any]]]:
        """Validasi payload settings penuh, tulis atomik, dan kembalikan (settings, diff)."""

        if not isinstance(payload, dict):
            raise SettingsValidationError({"<root>": "settings payload must be a JSON object"})
        try:
            candidate = Settings.model_validate(payload)
        except ValidationError as exc:
            raise SettingsValidationError(_format_validation_errors(exc)) from exc

        with self._lock:
            if self._settings is None:
                raise ConfigError("config store is not loaded")
            fields: dict[str, str] = {}
            if candidate.general.host != self._settings.general.host:
                fields["general.host"] = "read-only; server is locked to 127.0.0.1"
            if candidate.general.port != self._settings.general.port:
                fields["general.port"] = f"read-only; server is locked to {HOST}:{PORT}"

            # Muat ulang daftar template agar template baru di disk langsung dikenali.
            self.registry.load()
            if not self.registry.has(candidate.strategy.template):
                fields["strategy.template"] = f"template '{candidate.strategy.template}' is unknown or invalid"
            if fields:
                raise SettingsValidationError(fields)

            old = self._settings.model_dump(mode="json")
            new = candidate.model_dump(mode="json")
            diff = flatten_diff(old, new)
            self._write_settings(candidate)
            self._settings = candidate
            return candidate.model_copy(deep=True), diff

    def _write_settings(self, settings: Settings) -> None:
        data = settings.model_dump(mode="json")
        text = SETTINGS_HEADER + yaml.safe_dump(
            data,
            sort_keys=False,
            allow_unicode=True,
            default_flow_style=False,
        )
        atomic_write_text(self.settings_path, text)

    def templates_summary(self) -> tuple[list[dict[str, Any]], str]:
        """Muat ulang direktori template lalu kembalikan (ringkasan, template aktif)."""

        with self._lock:
            self.registry.load()
            active = self._settings.strategy.template if self._settings is not None else ""
            return self.registry.summary(), active

    def sessions_default(self) -> SessionFile:
        with self._lock:
            if self._sessions_default is None:
                if not self.sessions_path.is_file():
                    raise ConfigError(f"sessions fallback file not found: {self.sessions_path}")
                try:
                    raw = json.loads(self.sessions_path.read_text(encoding="utf-8"))
                    self._sessions_default = SessionFile.model_validate(raw)
                except (json.JSONDecodeError, ValidationError, OSError) as exc:
                    raise ConfigError(f"invalid sessions fallback file: {exc}") from exc
            return self._sessions_default.model_copy(deep=True)

    def ea_indicators(self) -> EaIndicatorsFile:
        if not self.ea_indicators_path.is_file():
            return EaIndicatorsFile(schema_version="1.0.0")
        try:
            raw = json.loads(self.ea_indicators_path.read_text(encoding="utf-8"))
            return EaIndicatorsFile.model_validate(raw)
        except (json.JSONDecodeError, ValidationError, OSError) as exc:
            raise ConfigError(f"invalid ea_indicators.json: {exc}") from exc
