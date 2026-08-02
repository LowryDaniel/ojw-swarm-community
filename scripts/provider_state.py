"""Provider-scoped quota circuit breaker for OJW v2."""

from __future__ import annotations

import fcntl
import json
import math
import os
import re
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

PROVIDER_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


@dataclass(frozen=True)
class ProviderState:
    provider: str
    status: str = "available"
    exhausted_at: str | None = None
    reset_at: str | None = None
    reason_code: str | None = None
    last_observed_at: str | None = None
    last_probe_at: str | None = None
    probe_status: str | None = None
    reset_source: str | None = None

    @property
    def available(self) -> bool:
        return self.status == "available"


class ProviderStateStore:
    """Persist quota state without sharing failure across providers."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = (path or Path.home() / ".codex" / "ojw" / "provider-state.json").resolve()
        self.lock_path = self.path.with_suffix(self.path.suffix + ".lock")

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(fd, "r+") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _load_unlocked(self) -> dict[str, dict[str, str | None]]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        providers = data.get("providers", {}) if isinstance(data, dict) else {}
        return providers if isinstance(providers, dict) else {}

    def _write_unlocked(self, providers: dict[str, dict[str, str | None]]) -> None:
        payload = {"schema_version": 1, "providers": providers}
        fd, temp_name = tempfile.mkstemp(prefix=".provider-state-", dir=self.path.parent)
        temp = Path(temp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temp, 0o600)
            os.replace(temp, self.path)
        finally:
            temp.unlink(missing_ok=True)

    @staticmethod
    def _validate_provider(provider: str) -> str:
        if not PROVIDER_RE.fullmatch(provider):
            raise ValueError(f"invalid provider name: {provider!r}")
        return provider

    def get(self, provider: str, *, now: datetime | None = None) -> ProviderState:
        provider = self._validate_provider(provider)
        with self._locked():
            providers = self._load_unlocked()
            raw = providers.get(provider, {})
            allowed = {
                "status",
                "exhausted_at",
                "reset_at",
                "reason_code",
                "last_observed_at",
                "last_probe_at",
                "probe_status",
                "reset_source",
            }
            values = {key: value for key, value in raw.items() if key in allowed} if isinstance(raw, dict) else {}
            state = ProviderState(provider=provider, **values) if values else ProviderState(provider)
            reset_at = _parse(state.reset_at)
            if state.status == "suspended" and reset_at and (now or _now()) >= reset_at:
                observed = now or _now()
                state = ProviderState(
                    provider=provider,
                    status="available",
                    exhausted_at=state.exhausted_at,
                    reset_at=state.reset_at,
                    reason_code="quota_probe_due",
                    last_observed_at=state.last_observed_at or state.exhausted_at,
                    last_probe_at=_iso(observed),
                    probe_status="due",
                    reset_source=state.reset_source,
                )
                providers[provider] = asdict(state) | {"provider": None}
                providers[provider].pop("provider", None)
                self._write_unlocked(providers)
            return state

    def suspend(
        self,
        provider: str,
        *,
        reset_at: datetime,
        reason_code: str = "quota_exhausted",
        reset_source: str = "provider_reported",
        probe_at: datetime | None = None,
        now: datetime | None = None,
    ) -> ProviderState:
        provider = self._validate_provider(provider)
        observed = now or _now()
        if reset_at <= observed:
            raise ValueError("reset_at must be in the future")
        state = ProviderState(
            provider=provider,
            status="suspended",
            exhausted_at=_iso(observed),
            reset_at=_iso(reset_at),
            reason_code=reason_code,
            last_observed_at=_iso(observed),
            last_probe_at=_iso(probe_at or reset_at),
            probe_status="scheduled",
            reset_source=reset_source,
        )
        with self._locked():
            providers = self._load_unlocked()
            record = asdict(state)
            record.pop("provider")
            providers[provider] = record
            self._write_unlocked(providers)
        return state

    def mark_available(
        self,
        provider: str,
        *,
        now: datetime | None = None,
        probe_status: str = "passed",
    ) -> ProviderState:
        provider = self._validate_provider(provider)
        observed = now or _now()
        state = ProviderState(
            provider=provider,
            status="available",
            last_observed_at=_iso(observed),
            last_probe_at=_iso(observed),
            probe_status=probe_status,
        )
        with self._locked():
            providers = self._load_unlocked()
            record = asdict(state)
            record.pop("provider")
            providers[provider] = record
            self._write_unlocked(providers)
        return state

    def disable(
        self,
        provider: str,
        *,
        reason_code: str = "credential_failure",
        now: datetime | None = None,
    ) -> ProviderState:
        """Disable one provider until a successful explicit probe repairs it."""
        provider = self._validate_provider(provider)
        observed = now or _now()
        state = ProviderState(
            provider=provider,
            status="disabled",
            reason_code=reason_code,
            last_observed_at=_iso(observed),
            probe_status="required",
        )
        with self._locked():
            providers = self._load_unlocked()
            record = asdict(state)
            record.pop("provider")
            providers[provider] = record
            self._write_unlocked(providers)
        return state

    def block_paid(
        self,
        provider: str,
        *,
        now: datetime | None = None,
    ) -> ProviderState:
        """Fail closed when a provider asks for credits or paid access."""
        return self.disable(provider, reason_code="paid_blocked", now=now)

    def note_probe(
        self,
        provider: str,
        *,
        probe_status: str,
        now: datetime | None = None,
    ) -> ProviderState:
        """Record a bounded post-reset or availability probe without suspending another provider."""
        provider = self._validate_provider(provider)
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", probe_status):
            raise ValueError("invalid probe status")
        observed = now or _now()
        with self._locked():
            providers = self._load_unlocked()
            raw = providers.get(provider, {})
            allowed = {
                "status",
                "exhausted_at",
                "reset_at",
                "reason_code",
                "last_observed_at",
                "last_probe_at",
                "probe_status",
                "reset_source",
            }
            values = {key: value for key, value in raw.items() if key in allowed} if isinstance(raw, dict) else {}
            previous = ProviderState(provider=provider, **values) if values else ProviderState(provider)
            state = ProviderState(
                provider=provider,
                status="available",
                exhausted_at=previous.exhausted_at,
                reset_at=previous.reset_at,
                reason_code=previous.reason_code,
                last_observed_at=_iso(observed),
                last_probe_at=_iso(observed),
                probe_status=probe_status,
                reset_source=previous.reset_source,
            )
            record = asdict(state)
            record.pop("provider")
            providers[provider] = record
            self._write_unlocked(providers)
        return state


LIMIT_KEYS = frozenset({"rpm", "rpd", "tpm", "tpd"})


@dataclass(frozen=True)
class BudgetDecision:
    allowed: bool
    reason: str = "available"
    remaining: dict[str, int] | None = None


class ProviderBudgetStore:
    """Track request/token windows with a configurable safety reserve."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = (path or Path.home() / ".codex" / "ojw" / "provider-budget.json").resolve()
        self.lock_path = self.path.with_suffix(self.path.suffix + ".lock")

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(fd, "r+") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _load_unlocked(self) -> dict[str, dict[str, object]]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        providers = data.get("providers", {}) if isinstance(data, dict) else {}
        return providers if isinstance(providers, dict) else {}

    def _write_unlocked(self, providers: dict[str, dict[str, object]]) -> None:
        payload = {"schema_version": 1, "providers": providers}
        fd, temp_name = tempfile.mkstemp(prefix=".provider-budget-", dir=self.path.parent)
        temp = Path(temp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temp, 0o600)
            os.replace(temp, self.path)
        finally:
            temp.unlink(missing_ok=True)

    @staticmethod
    def _model_key(provider: str, model: str) -> str:
        ProviderStateStore._validate_provider(provider)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/+\-]{0,159}", model):
            raise ValueError("invalid provider model")
        return f"{provider}:{model}"

    @staticmethod
    def _limits(values: dict[str, object] | None) -> dict[str, int]:
        clean: dict[str, int] = {}
        for key, value in (values or {}).items():
            if key in LIMIT_KEYS and isinstance(value, int) and value > 0:
                clean[key] = value
        return clean

    @staticmethod
    def _window_starts(now: datetime) -> tuple[str, str]:
        minute = now.replace(second=0, microsecond=0)
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return _iso(minute), _iso(day)

    @classmethod
    def _fresh_record(cls, raw: object, now: datetime) -> dict[str, object]:
        record = dict(raw) if isinstance(raw, dict) else {}
        minute_start, day_start = cls._window_starts(now)
        minute = record.get("minute") if isinstance(record.get("minute"), dict) else {}
        day = record.get("day") if isinstance(record.get("day"), dict) else {}
        if minute.get("started_at") != minute_start:
            minute = {"started_at": minute_start, "requests": 0, "tokens": 0}
        if day.get("started_at") != day_start:
            day = {"started_at": day_start, "requests": 0, "tokens": 0}
        record["minute"] = minute
        record["day"] = day
        return record

    @staticmethod
    def _merged_limits(record: dict[str, object], configured: dict[str, object]) -> dict[str, int]:
        merged = ProviderBudgetStore._limits(configured)
        observed = record.get("observed_limits")
        merged.update(ProviderBudgetStore._limits(observed if isinstance(observed, dict) else {}))
        return merged

    def can_consume(
        self,
        provider: str,
        model: str,
        *,
        limits: dict[str, object],
        estimated_tokens: int,
        reserve_ratio: float = 0.10,
        now: datetime | None = None,
    ) -> BudgetDecision:
        if not 0 <= reserve_ratio < 1:
            raise ValueError("reserve_ratio must be between zero and one")
        if estimated_tokens < 0:
            raise ValueError("estimated_tokens must be non-negative")
        key = self._model_key(provider, model)
        observed = now or _now()
        with self._locked():
            providers = self._load_unlocked()
            record = self._fresh_record(providers.get(key), observed)
            merged = self._merged_limits(record, limits)
            minute = record["minute"]
            day = record["day"]
            assert isinstance(minute, dict) and isinstance(day, dict)
            usage = {
                "rpm": int(minute.get("requests", 0)),
                "rpd": int(day.get("requests", 0)),
                "tpm": int(minute.get("tokens", 0)),
                "tpd": int(day.get("tokens", 0)),
            }
            remaining: dict[str, int] = {}
            for metric, limit in merged.items():
                safe_limit = math.floor(limit * (1 - reserve_ratio))
                cost = 1 if metric in {"rpm", "rpd"} else estimated_tokens
                remaining[metric] = max(0, safe_limit - usage[metric])
                if usage[metric] + cost > safe_limit:
                    providers[key] = record
                    self._write_unlocked(providers)
                    return BudgetDecision(False, f"{metric}_reserve", remaining)
            providers[key] = record
            self._write_unlocked(providers)
            return BudgetDecision(True, remaining=remaining)

    def record_attempt(
        self,
        provider: str,
        model: str,
        *,
        tokens: int,
        limits: dict[str, object],
        observed_limits: dict[str, object] | None = None,
        now: datetime | None = None,
    ) -> None:
        if tokens < 0:
            raise ValueError("tokens must be non-negative")
        key = self._model_key(provider, model)
        observed = now or _now()
        with self._locked():
            providers = self._load_unlocked()
            record = self._fresh_record(providers.get(key), observed)
            for window_name in ("minute", "day"):
                window = record[window_name]
                assert isinstance(window, dict)
                window["requests"] = int(window.get("requests", 0)) + 1
                window["tokens"] = int(window.get("tokens", 0)) + tokens
            record["configured_limits"] = self._limits(limits)
            clean_observed = self._limits(observed_limits)
            if clean_observed:
                record["observed_limits"] = clean_observed
            record["last_selected_at"] = _iso(observed)
            providers[key] = record
            self._write_unlocked(providers)

    def provider_last_selected(self, provider: str) -> datetime | None:
        ProviderStateStore._validate_provider(provider)
        latest: datetime | None = None
        with self._locked():
            providers = self._load_unlocked()
            for key, raw in providers.items():
                if not key.startswith(f"{provider}:") or not isinstance(raw, dict):
                    continue
                selected = _parse(str(raw.get("last_selected_at") or ""))
                if selected and (latest is None or selected > latest):
                    latest = selected
        return latest

    def snapshot(self) -> dict[str, dict[str, object]]:
        """Return quota metadata only; credentials and prompts are never stored here."""
        with self._locked():
            return self._load_unlocked()
