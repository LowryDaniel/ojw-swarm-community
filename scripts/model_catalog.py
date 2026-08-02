#!/usr/bin/env python3
"""Discover the live Codex model catalogue with bounded local fallbacks."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

try:
    from .codex_worker import sanitize_environment
except ImportError:  # direct script execution
    from codex_worker import sanitize_environment

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_POLICY_PATH = ROOT / "config" / "model-routing-policy.json"
DEFAULT_CACHE_PATH = Path.home() / ".cache" / "ojw-swarm" / "model-catalog.json"
MIN_CACHE_TTL_SECONDS = 30
MAX_CACHE_TTL_SECONDS = 86_400
MAX_STALE_BOUND_SECONDS = 604_800


class CatalogUnavailableError(RuntimeError):
    """Raised when the live app-server catalogue cannot be read."""


class UnsupportedRouteError(ValueError):
    """Raised when a requested model/effort pair is unavailable."""


# Compatibility aliases keep controller imports concise without weakening linted names.
CatalogUnavailable = CatalogUnavailableError
UnsupportedRoute = UnsupportedRouteError


@dataclass(frozen=True)
class ModelInfo:
    id: str
    default_reasoning_effort: str
    supported_reasoning_efforts: tuple[str, ...]
    hidden: bool = False
    is_default: bool = False
    source: str = "live"

    def to_cache_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "default_reasoning_effort": self.default_reasoning_effort,
            "supported_reasoning_efforts": list(self.supported_reasoning_efforts),
            "hidden": self.hidden,
            "is_default": self.is_default,
        }


@dataclass(frozen=True)
class ModelSelection:
    model: str
    effort: str
    catalog_source: str


def parse_model_list(payload: Mapping[str, Any], *, source: str) -> list[ModelInfo]:
    """Normalize one app-server ``model/list`` result page."""
    items = payload.get("data")
    if not isinstance(items, list):
        raise CatalogUnavailable("model/list response did not contain data")
    models: list[ModelInfo] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        model_id = item.get("id") or item.get("model")
        if not isinstance(model_id, str) or not model_id:
            continue
        efforts: list[str] = []
        raw_efforts = item.get("supportedReasoningEfforts") or []
        if isinstance(raw_efforts, list):
            for raw_effort in raw_efforts:
                if isinstance(raw_effort, dict):
                    effort = raw_effort.get("reasoningEffort")
                else:
                    effort = raw_effort
                if isinstance(effort, str) and effort and effort not in efforts:
                    efforts.append(effort)
        default_effort = item.get("defaultReasoningEffort")
        if not isinstance(default_effort, str) or not default_effort:
            default_effort = efforts[0] if efforts else "medium"
        if default_effort not in efforts:
            efforts.append(default_effort)
        models.append(
            ModelInfo(
                id=model_id,
                default_reasoning_effort=default_effort,
                supported_reasoning_efforts=tuple(efforts),
                hidden=bool(item.get("hidden", False)),
                is_default=bool(item.get("isDefault", False)),
                source=source,
            )
        )
    return models


def _parse_cached_models(items: Any, *, source: str) -> list[ModelInfo]:
    if not isinstance(items, list):
        return []
    models: list[ModelInfo] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        model_id = item.get("id")
        efforts = item.get("supported_reasoning_efforts")
        default_effort = item.get("default_reasoning_effort")
        if not isinstance(model_id, str) or not isinstance(efforts, list):
            continue
        normalized_efforts = tuple(
            value for value in efforts if isinstance(value, str) and value
        )
        if not normalized_efforts:
            continue
        if not isinstance(default_effort, str) or default_effort not in normalized_efforts:
            default_effort = normalized_efforts[0]
        models.append(
            ModelInfo(
                id=model_id,
                default_reasoning_effort=default_effort,
                supported_reasoning_efforts=normalized_efforts,
                hidden=bool(item.get("hidden", False)),
                is_default=bool(item.get("is_default", False)),
                source=source,
            )
        )
    return models


class ModelCatalog:
    """Cache-aware facade over the Codex app-server ``model/list`` method."""

    def __init__(
        self,
        *,
        cache_path: Path = DEFAULT_CACHE_PATH,
        policy_path: Path = DEFAULT_POLICY_PATH,
        ttl_seconds: int | None = None,
        max_stale_seconds: int | None = None,
        codex_bin: str = "codex",
        request_timeout_seconds: int | None = None,
        live_fetcher: Callable[[], list[ModelInfo]] | None = None,
        base_environment: Mapping[str, str] | None = None,
        now: Callable[[], float] = time.time,
        profile: str | None = None,
    ) -> None:
        self.cache_path = Path(cache_path).expanduser().resolve()
        self.policy_path = Path(policy_path).expanduser().resolve()
        self.policy = self._load_policy()
        self._profile_name, self._profile = self._resolve_profile(profile)
        self.catalog_source = str(self._profile.get("catalog_source", "codex_appserver"))
        cache_policy = self.policy.get("cache", {})
        requested_ttl = ttl_seconds or int(cache_policy.get("ttl_seconds", 900))
        self.ttl_seconds = min(
            MAX_CACHE_TTL_SECONDS, max(MIN_CACHE_TTL_SECONDS, requested_ttl)
        )
        requested_stale = max_stale_seconds or int(
            cache_policy.get("max_stale_seconds", 86_400)
        )
        self.max_stale_seconds = min(
            MAX_STALE_BOUND_SECONDS, max(self.ttl_seconds, requested_stale)
        )
        self.max_pages = min(10, max(1, int(cache_policy.get("max_pages", 4))))
        self.request_timeout_seconds = min(
            60,
            max(
                2,
                request_timeout_seconds
                or int(cache_policy.get("request_timeout_seconds", 10)),
            ),
        )
        self.codex_bin = codex_bin
        self._live_fetcher = live_fetcher or self._fetch_live
        self._base_environment = dict(base_environment or os.environ)
        self._now = now

    def list_models(self, *, force_refresh: bool = False) -> list[ModelInfo]:
        # A profile whose catalogue is declared statically (any provider without a
        # ``model/list`` RPC, e.g. the Claude CLI) must never spawn the Codex
        # app-server. Dan may not have Codex installed while that profile is active.
        if self.catalog_source == "declared":
            declared = _parse_cached_models(self._profile.get("catalog"), source="declared")
            if declared:
                return declared
            return self._policy_models()

        cached_age, cached_models = self._read_cache()
        if (
            not force_refresh
            and cached_models
            and cached_age is not None
            and cached_age <= self.ttl_seconds
        ):
            return [replace(item, source="cache") for item in cached_models]

        try:
            live_models = self._live_fetcher()
            if not live_models:
                raise CatalogUnavailable("live model catalogue was empty")
            live_models = [replace(item, source="live") for item in live_models]
            self._write_cache(live_models)
            return live_models
        except (CatalogUnavailable, OSError, subprocess.SubprocessError):
            if (
                cached_models
                and cached_age is not None
                and cached_age <= self.max_stale_seconds
            ):
                return [replace(item, source="stale_cache") for item in cached_models]
            return self._policy_models()

    def resolve(
        self, model: str, effort: str, *, allow_ultra: bool = True
    ) -> ModelSelection:
        # ``allow_ultra`` remains as a compatibility argument. Ultra is an
        # ordinary highest reasoning effort in v3 and is independent of topology.
        available = {item.id: item for item in self.list_models()}
        selected = available.get(model)
        if selected is None:
            raise UnsupportedRoute(f"model {model!r} is not present in the catalogue")
        if effort not in selected.supported_reasoning_efforts:
            raise UnsupportedRoute(f"model {model!r} does not support effort {effort!r}")
        return ModelSelection(
            model=model,
            effort=effort,
            catalog_source=selected.source,
        )

    def _load_policy(self) -> dict[str, Any]:
        try:
            policy = json.loads(self.policy_path.read_text())
        except (OSError, json.JSONDecodeError) as exc:
            raise CatalogUnavailable(f"invalid model policy: {self.policy_path}") from exc
        if not isinstance(policy, dict) or not isinstance(
            policy.get("fallback_catalog"), list
        ):
            raise CatalogUnavailable("model policy is missing fallback_catalog")
        return policy

    def _resolve_profile(self, explicit: str | None) -> tuple[str, dict[str, Any]]:
        """Pick the active routing profile, tolerating a pre-profile policy file."""
        profiles = self.policy.get("profiles")
        if not isinstance(profiles, dict) or not profiles:
            return "codex", {"catalog_source": "codex_appserver"}
        name = explicit or os.environ.get("OJW_ROUTING_PROFILE", "").strip()
        if not name:
            active = self.policy.get("active_profile")
            name = active.strip() if isinstance(active, str) and active.strip() else "codex"
        selected = profiles.get(name)
        if not isinstance(selected, dict):
            raise CatalogUnavailable(f"routing profile {name!r} is not defined")
        return name, selected

    def _policy_models(self) -> list[ModelInfo]:
        models = _parse_cached_models(self._profile.get("catalog"), source="policy")
        if not models:
            models = _parse_cached_models(
                self.policy.get("fallback_catalog"), source="policy"
            )
        if not models:
            raise CatalogUnavailable("model policy fallback_catalog is empty")
        return models

    def _read_cache(self) -> tuple[float | None, list[ModelInfo]]:
        try:
            payload = json.loads(self.cache_path.read_text())
            fetched_at = float(payload["fetched_at"])
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
            return None, []
        age = max(0.0, self._now() - fetched_at)
        return age, _parse_cached_models(payload.get("models"), source="cache")

    def _write_cache(self, models: list[ModelInfo]) -> None:
        payload = {
            "schema_version": "1.0",
            "fetched_at": self._now(),
            "models": [item.to_cache_dict() for item in models],
        }
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.cache_path.with_name(
            f".{self.cache_path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        )
        temporary.write_text(json.dumps(payload, sort_keys=True))
        temporary.replace(self.cache_path)

    def _fetch_live(self) -> list[ModelInfo]:
        command = [
            self.codex_bin,
            "app-server",
            "--listen",
            "stdio://",
            "--disable",
            "hooks",
        ]
        process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            env=sanitize_environment(self._base_environment),
            shell=False,
            start_new_session=True,
        )
        if process.stdin is None or process.stdout is None:
            process.kill()
            raise CatalogUnavailable("app-server pipes were unavailable")

        lines: queue.Queue[str | None] = queue.Queue()

        def read_stdout() -> None:
            assert process.stdout is not None
            for line in process.stdout:
                lines.put(line)
            lines.put(None)

        reader = threading.Thread(target=read_stdout, daemon=True)
        reader.start()
        try:
            self._send(
                process,
                {
                    "method": "initialize",
                    "id": 1,
                    "params": {
                        "clientInfo": {
                            "name": "ojw_swarm",
                            "title": "OJW Swarm",
                            "version": "0.2.0",
                        }
                    },
                },
            )
            self._wait_for_response(lines, response_id=1)
            self._send(process, {"method": "initialized", "params": {}})

            models: list[ModelInfo] = []
            cursor: str | None = None
            for page in range(self.max_pages):
                request_id = 10 + page
                params: dict[str, Any] = {"limit": 100, "includeHidden": True}
                if cursor:
                    params["cursor"] = cursor
                self._send(
                    process,
                    {"method": "model/list", "id": request_id, "params": params},
                )
                result = self._wait_for_response(lines, response_id=request_id)
                models.extend(parse_model_list(result, source="live"))
                next_cursor = result.get("nextCursor")
                if not isinstance(next_cursor, str) or not next_cursor:
                    break
                cursor = next_cursor
            deduplicated = {item.id: item for item in models}
            return list(deduplicated.values())
        finally:
            with suppress(OSError):
                process.stdin.close()
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=2)

    @staticmethod
    def _send(process: subprocess.Popen[str], payload: Mapping[str, Any]) -> None:
        if process.stdin is None:
            raise CatalogUnavailable("app-server stdin closed")
        try:
            process.stdin.write(json.dumps(payload) + "\n")
            process.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise CatalogUnavailable("app-server stdin failed") from exc

    def _wait_for_response(
        self, lines: queue.Queue[str | None], *, response_id: int
    ) -> dict[str, Any]:
        deadline = time.monotonic() + self.request_timeout_seconds
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CatalogUnavailable(
                    f"app-server response {response_id} exceeded timeout"
                )
            try:
                raw_line = lines.get(timeout=remaining)
            except queue.Empty as exc:
                raise CatalogUnavailable(
                    f"app-server response {response_id} exceeded timeout"
                ) from exc
            if raw_line is None:
                raise CatalogUnavailable("app-server exited before responding")
            try:
                message = json.loads(raw_line)
            except json.JSONDecodeError:
                continue
            if not isinstance(message, dict) or message.get("id") != response_id:
                continue
            if "error" in message:
                raise CatalogUnavailable(f"app-server error for request {response_id}")
            result = message.get("result")
            if not isinstance(result, dict):
                raise CatalogUnavailable(
                    f"app-server response {response_id} had no result"
                )
            return result
