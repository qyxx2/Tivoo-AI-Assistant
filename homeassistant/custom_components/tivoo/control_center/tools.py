"""Bounded local service facts and typed HA results, never transcript guesses.

A successful result means HA intent/service execution succeeded. It does not
claim an additional physical device state verification; no readbacks are made.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from math import isfinite

from .models import ToolRecord

_MAX_TARGETS = 32
_MAX_TEXT = 256
_TARGET_KEYS = ("entity_id", "device_id", "area_id", "floor_id")
_POWER_DOMAINS = {
    "homeassistant",
    "light",
    "switch",
    "fan",
    "input_boolean",
    "automation",
    "scene",
    "media_player",
}


def format_local_tool(
    domain: str, service: str, service_data: Mapping, targets: Sequence[str]
) -> str:
    """Map only known services with sufficient real target/argument evidence."""
    internal = f"{domain}.{service}"
    if domain in _POWER_DOMAINS and targets and service in {"turn_on", "turn_off"}:
        verb = "打开" if service == "turn_on" else "关闭"
        return f"{verb} {', '.join(targets)}"[:_MAX_TEXT]
    if domain == "tivoo":
        field_name = {"set_brightness": "value", "set_volume": "volume"}.get(service)
        if field_name:
            value = service_data.get(field_name)
            if type(value) in (int, float) and isfinite(value) and 0 <= value <= 100:
                label = "亮度" if service == "set_brightness" else "音量"
                return f"Tivoo {label}设为 {value}%"
        if service == "set_screen_power" and type(service_data.get("value")) is bool:
            return "打开 Tivoo 屏幕" if service_data["value"] else "关闭 Tivoo 屏幕"
    return internal


@dataclass(slots=True)
class LocalToolCall:
    """Small active-turn fact; no arbitrary service payload survives capture."""

    domain: str
    service: str
    target_keys: tuple[tuple[str, str], ...]
    data: dict = field(default_factory=dict)
    targets_complete: bool = True

    @classmethod
    def capture(cls, domain: str, service: str, data: Mapping):
        targets = []
        complete = True
        for key in _TARGET_KEYS:
            raw = data.get(key, ())
            values = (raw,) if isinstance(raw, str) else raw
            if not isinstance(values, (tuple, list)):
                complete = False
                continue
            if len(values) > _MAX_TARGETS:
                complete = False
            for value in values[:_MAX_TARGETS]:
                if isinstance(value, str) and 0 < len(value) <= 128:
                    item = (key.removesuffix("_id"), value)
                    if item not in targets:
                        if len(targets) < _MAX_TARGETS:
                            targets.append(item)
                        else:
                            complete = False
                else:
                    complete = False
        preview = {}
        if domain == "tivoo":
            key = {
                "set_brightness": "value",
                "set_volume": "volume",
                "set_screen_power": "value",
            }.get(service)
            value = data.get(key) if key else None
            if key and type(value) in (int, float, bool) and isfinite(value):
                preview[key] = value
        return cls(domain, service, tuple(targets), preview, complete)

    def record(self, call_id: str, response=None) -> ToolRecord:
        """Per-target typed facts outrank overall status; missing facts stay unknown."""
        outcomes = {}
        names = {}
        kind = response.response_type.value if response is not None else None
        if kind in {"action_done", "partial_action_done", "error"}:
            wanted = set(self.target_keys)
            for result, values in (
                ("success", response.success_results),
                ("failed", response.failed_results),
            ):
                for target in values:
                    key = (target.type, target.id)
                    if key in wanted:
                        outcomes[key] = result
                        if isinstance(target.name, str) and target.name:
                            names[key] = target.name[:128]
        results = [outcomes.get(key, "unknown") for key in self.target_keys]
        unique = set(results)
        if not self.targets_complete:
            unique.add("unknown")
        if unique == {"success"}:
            result = "success"
        elif unique == {"failed"}:
            result = "failed"
        elif "success" in unique and "failed" in unique:
            result = "partial"
        else:
            result = "unknown"
        details = "; ".join(
            f"{names.get(key, key[1])}: {'成功' if outcomes[key] == 'success' else '失败'}"
            for key in self.target_keys
            if key in outcomes
        )
        return ToolRecord(
            tool_call_id=call_id,
            source="local",
            internal_name=f"{self.domain}.{self.service}",
            display_text=format_local_tool(
                self.domain,
                self.service,
                self.data,
                [names.get(key, key[1]) for key in self.target_keys],
            ),
            result=result,
            targets=tuple(key[1] for key in self.target_keys),
            result_summary=details[:_MAX_TEXT] or "已调用",
        )


def _duration(value) -> int | None:
    """Accept finite nonnegative numeric evidence, excluding bools/strings."""
    if type(value) in (int, float) and isfinite(value) and value >= 0:
        return round(value)
    return None


@dataclass(slots=True)
class QwenToolCall:
    """One callId lifecycle; retain only allowlisted display facts, never payloads."""

    call_id: str
    name: str = "unknown"
    args: dict = field(default_factory=dict)
    started: float | None = None
    ended: float | None = None
    terminal: str | None = None
    duration: int | None = None
    summary: str | None = None

    def update(self, event: Mapping, mono: float) -> None:
        if self.terminal is not None:
            return
        name = event.get("name")
        if isinstance(name, str) and name:
            self.name = name[:_MAX_TEXT]
        args = event.get("args")
        if isinstance(args, Mapping):
            for key in (
                "name",
                "entity_id",
                "device_id",
                "area_id",
                "floor_id",
                "value",
                "volume",
            ):
                value = args.get(key)
                if isinstance(value, str) and value:
                    self.args[key] = value[:128]
                elif key in _TARGET_KEYS and isinstance(value, (tuple, list)):
                    self.args[key] = tuple(
                        item[:128]
                        for item in value[:_MAX_TARGETS]
                        if isinstance(item, str) and item
                    )
                elif type(value) in (int, float, bool) and isfinite(value):
                    self.args[key] = value
        status = event["status"]
        if status in {"received", "running"}:
            if self.started is None:
                self.started = mono
            return
        self.terminal = status
        self.ended = mono
        self.duration = _duration(event.get("durationMs"))
        if self.duration is None and self.started is not None and mono >= self.started:
            self.duration = round((mono - self.started) * 1000)
        # Successful MCP results may be huge. Failures get a short scalar
        # explanation only; nested content/JSON is never copied or serialized.
        if status == "failed":
            result = event.get("result")
            if isinstance(result, Mapping):
                result = result.get("message") or result.get("error")
            if isinstance(result, str):
                self.summary = result[:_MAX_TEXT]

    def record(self) -> ToolRecord:
        targets = []
        for key in _TARGET_KEYS:
            raw = self.args.get(key, ())
            values = (raw,) if isinstance(raw, str) else raw
            if isinstance(values, (tuple, list)):
                targets.extend(values[: _MAX_TARGETS - len(targets)])
        label = self.args.get("name")
        labels = (label,) if isinstance(label, str) and label else targets
        # Only exact known names have semantics; unknown names remain visible.
        verb = {
            "mcp__homeassistant__HassTurnOn": "打开",
            "mcp__homeassistant__HassTurnOff": "关闭",
            "HassTurnOn": "打开",
            "HassTurnOff": "关闭",
        }.get(self.name)
        display = (
            f"{verb} {', '.join(labels)}"[:_MAX_TEXT] if verb and labels else self.name
        )
        if self.name == "SetBrightness":
            value = self.args.get("value")
            if type(value) in (int, float) and isfinite(value) and 0 <= value <= 100:
                display = f"Tivoo 亮度设为 {value}%"
        return ToolRecord(
            tool_call_id=f"qwen:{self.call_id}",
            source="qwen",
            internal_name=self.name,
            display_text=display,
            result={"completed": "success", "failed": "failed"}.get(
                self.terminal, "unknown"
            ),
            targets=tuple(targets),
            duration_ms=self.duration,
            result_summary=self.summary,
        )
