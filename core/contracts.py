"""Validasi kontrak JSON: schema di schemas/ + aturan lintas-field.

Modul ini adalah satu-satunya gerbang validasi untuk:
- signal v1.0 (termasuk derivasi label dari Decision Object, blueprint 7.2)
- ea_snapshot v1.0
- broker_profile v1.0
- event v1.0
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_DIR = REPO_ROOT / "schemas"

TF_MINUTES: dict[str, int] = {
    "M5": 5,
    "M15": 15,
    "M30": 30,
    "H1": 60,
    "H4": 240,
    "D1": 1440,
}

SIGNAL_CONTRACTS: tuple[str, ...] = ("signal", "ea_snapshot", "broker_profile", "event")


class ContractError(ValueError):
    """Dokumen melanggar kontrak JSON (schema atau aturan lintas-field)."""

    def __init__(self, contract: str, errors: list[str]) -> None:
        self.contract = contract
        self.errors = list(errors)
        super().__init__(f"{contract} contract violation: " + "; ".join(self.errors))


def tf_minutes(timeframe: str) -> int:
    """Konversi nama timeframe MT5 ke menit; error bila tidak dikenal."""

    try:
        return TF_MINUTES[timeframe]
    except KeyError as exc:
        raise ValueError(f"Unsupported timeframe: {timeframe!r}") from exc


def parse_utc(value: str) -> datetime:
    """Parse string 'YYYY-MM-DDTHH:MM:SSZ' menjadi datetime UTC."""

    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def format_utc(dt: datetime) -> str:
    """Format datetime menjadi string UTC dengan sufiks 'Z' (tanpa mikrodetik)."""

    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def format_offset(minutes: int) -> str:
    """Format offset menit menjadi '+HH:MM' / '-HH:MM' untuk broker_time."""

    sign = "+" if minutes >= 0 else "-"
    minutes = abs(int(minutes))
    return f"{sign}{minutes // 60:02d}:{minutes % 60:02d}"


def schema_path(contract: str) -> Path:
    return SCHEMA_DIR / f"{contract}.schema.json"


def load_schema(contract: str) -> dict[str, Any]:
    path = schema_path(contract)
    if not path.is_file():
        raise ContractError(contract, [f"schema file not found: {path.name}"])
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=16)
def _validator(contract: str) -> Draft202012Validator:
    schema = load_schema(contract)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def _error_path(error: Any) -> str:
    parts = [str(p) for p in error.absolute_path]
    return ".".join(parts) if parts else "<root>"


def _signal_semantic_errors(doc: dict[str, Any]) -> list[str]:
    """Aturan lintas-field Signal JSON yang tidak bisa diungkap JSON Schema."""

    errors: list[str] = []

    prob = doc["probability"]
    total = float(prob["up"]) + float(prob["down"]) + float(prob["neutral"])
    if abs(total - 1.0) > 1e-6:
        errors.append(f"probability: values sum to {total:.6f}, expected 1.0")

    status = doc["status"]
    action = doc["action"]
    label = doc["action_label"]
    gate = doc["gate"]
    direction = doc["direction"]

    if status != "OK":
        if action != "HOLD" or gate != "WAIT" or label != status:
            errors.append(
                "decision: when status != OK, action must be HOLD, gate WAIT and action_label must equal status"
            )
    else:
        if label != action:
            errors.append("action_label: when status == OK, action_label must equal action")
        if direction == "UNCERTAIN" and action != "HOLD":
            errors.append("action: direction UNCERTAIN requires action HOLD")
        if action == "BUY" and direction != "UP":
            errors.append("action: BUY requires direction UP")
        if action == "SELL" and direction != "DOWN":
            errors.append("action: SELL requires direction DOWN")
        if gate == "LONG" and action != "BUY":
            errors.append("gate: LONG requires action BUY")
        if gate == "SHORT" and action != "SELL":
            errors.append("gate: SHORT requires action SELL")

    if (status != "OK" or label in ("BUY", "SELL")) and not doc["reasons"]:
        errors.append("reasons: must not be empty when status != OK or action_label is BUY/SELL")
    if action == "HOLD" and not doc.get("blockers"):
        errors.append("blockers: HOLD requires at least one explicit blocker")

    provisional = doc.get("provisional")
    if provisional is True:
        if doc.get("signal_policy") != "directional_provisional":
            errors.append("provisional: requires signal_policy 'directional_provisional'")
        label = doc.get("provisional_label")
        if not isinstance(label, str) or "PROVISIONAL" not in label or "belum tervalidasi" not in label:
            errors.append("provisional_label: must state 'PROVISIONAL — belum tervalidasi'")
    elif provisional is False and doc.get("provisional_label") is not None:
        errors.append("provisional_label: must be null when provisional is false")

    timeframe = doc["timeframe"]
    step = timedelta(minutes=tf_minutes(timeframe))
    bar_open = parse_utc(doc["as_of_bar_open_utc"])
    bar_close = parse_utc(doc["as_of_bar_close_utc"])
    expires = parse_utc(doc["expires_at_utc"])
    expected_horizon = int(doc["horizon_bars"]) * tf_minutes(timeframe)
    if int(doc["horizon_minutes"]) != expected_horizon:
        errors.append(f"horizon_minutes: expected {expected_horizon} for {doc['horizon_bars']} x {timeframe}")
    if bar_close - bar_open != step:
        errors.append("as_of_bar_open_utc: must equal as_of_bar_close_utc minus one timeframe")
    if expires != bar_close + timedelta(minutes=expected_horizon):
        errors.append("expires_at_utc: must equal as_of_bar_close_utc + horizon_minutes")

    prefix = f"{doc['symbol']}-{doc['timeframe']}-{doc['as_of_bar_close_utc']}-"
    if not doc["id"].startswith(prefix):
        errors.append(f"id: must start with '{prefix}'")

    regime = doc.get("regime")
    if regime is not None:
        regime_total = float(regime["calm"]) + float(regime["active"]) + float(regime["stress"])
        if abs(regime_total - 1.0) > 1e-6:
            errors.append(f"regime: probabilities sum to {regime_total:.6f}, expected 1.0")

    return errors


def validate_document(contract: str, doc: Any) -> None:
    """Validasi dokumen terhadap schema + aturan semantik; raise ContractError."""

    if contract not in SIGNAL_CONTRACTS:
        raise ContractError(contract, [f"unknown contract '{contract}'"])

    validator = _validator(contract)
    errors = [
        f"{_error_path(err)}: {err.message}"
        for err in sorted(validator.iter_errors(doc), key=lambda e: [str(p) for p in e.absolute_path])
    ]
    if not errors and contract == "signal":
        errors.extend(_signal_semantic_errors(doc))
    if errors:
        raise ContractError(contract, errors)
