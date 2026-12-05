"""Context assembly with enforced visibility policies (spec §7.3).

The pre-design critic must NOT see the user's proposed method or preference
expressions. This is enforced structurally here — fields are filtered out of the
assembled context and the filtering itself is recorded for audit
(`context_visibility` on the AgentInvocation).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# Context keys that carry the user's proposed method / preference anchoring.
PROPOSED_METHOD_KEYS: set[str] = {
    "proposed_method",
    "proposed_method_mechanism",
    "user_proposed_method",
    "proposal",
    "proposed_idea",
    "user_preference",
    "user_endorsement",
    "method_patch",
}

# Free-text fields scanned for preference expressions in blind mode.
PREFERENCE_PATTERNS = [
    re.compile(r"我认为(这个|该)?(方向|方法|方案)?(是)?正确的"),
    re.compile(r"i (believe|think) (this|the) (approach|method|direction) is (right|correct)", re.I),
    re.compile(r"请直接(实现|采用|按照)"),
]


@dataclass
class BuiltContext:
    payload: dict[str, Any]
    visibility: dict[str, Any] = field(default_factory=dict)


def build_context(
    raw: dict[str, Any],
    *,
    policy: str,
    untrusted_texts: list[dict[str, str]] | None = None,
) -> BuiltContext:
    """Assemble agent-visible context under a visibility policy.

    policy: "full" | "blind_to_user_proposed_method"
    """
    visibility: dict[str, Any] = {"policy": policy, "removed_keys": [], "redacted_fields": []}
    if policy == "full":
        payload = dict(raw)
    elif policy == "blind_to_user_proposed_method":
        payload = {}
        for key, value in raw.items():
            if key in PROPOSED_METHOD_KEYS:
                visibility["removed_keys"].append(key)
                continue
            if isinstance(value, str):
                for pat in PREFERENCE_PATTERNS:
                    if pat.search(value):
                        payload[key] = pat.sub("[REDACTED_PREFERENCE]", value)
                        visibility["redacted_fields"].append(key)
                        break
                else:
                    payload[key] = value
            elif isinstance(value, dict):
                inner = {k: v for k, v in value.items() if k not in PROPOSED_METHOD_KEYS}
                removed = set(value.keys()) - set(inner.keys())
                if removed:
                    visibility["removed_keys"].extend(f"{key}.{k}" for k in removed)
                payload[key] = inner
            else:
                payload[key] = value
    else:
        raise ValueError(f"未知上下文可见性策略: {policy}")

    if untrusted_texts:
        from security.injection import scan_untrusted_text, wrap_untrusted

        wrapped = []
        for item in untrusted_texts:
            scan = scan_untrusted_text(item["text"])
            if scan.suspicious:
                visibility.setdefault("injection_flags", []).append(
                    {"source": item.get("source", "unknown"), "patterns": scan.matched_patterns}
                )
            wrapped.append(
                {"source": item.get("source", "unknown"),
                 "text": wrap_untrusted(item["text"], source=item.get("source", "unknown"))}
            )
        payload["untrusted_materials"] = wrapped
    return BuiltContext(payload=payload, visibility=visibility)
