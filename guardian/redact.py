"""Secret redaction for everything that is logged or stored (I11).

Known secret values (API keys from the environment) are removed wherever they appear; keys whose name looks
sensitive are masked; environment API keys are replaced by a short hash so rows can still be correlated.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any

MASK = "***"
SENSITIVE_KEY = re.compile(r"(api[_-]?key|token|secret|password|authorization|credential|hmac)", re.I)
ENV_KEY_FIELDS = {"environment_api_key", "client_environment_key", "x-environment-key"}
PATTERNS = (
    re.compile(r"(Api-Key|Bearer|Token)\s+[A-Za-z0-9._\-]{6,}", re.I),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
)
MIN_SECRET_LEN = 6


def env_key_tag(value: str) -> str:
    return "<env-key:" + hashlib.sha256(str(value).encode()).hexdigest()[:8] + ">"


class Redactor:
    def __init__(self, secrets: list[str] | tuple[str, ...] = ()):
        self._secrets = sorted({s for s in secrets if s and len(s) >= MIN_SECRET_LEN}, key=len, reverse=True)

    def add(self, *values: str) -> None:
        self._secrets = sorted({*self._secrets, *[v for v in values if v and len(v) >= MIN_SECRET_LEN]}, key=len, reverse=True)

    def contains_secret(self, s: str) -> bool:
        return any(sec in s for sec in self._secrets)

    def text(self, s: str) -> str:
        for sec in self._secrets:
            s = s.replace(sec, MASK)
        for pat in PATTERNS:
            s = pat.sub(lambda m: (m.group(1) + " " + MASK) if m.lastindex else MASK, s)
        return s

    def obj(self, o: Any) -> Any:
        if isinstance(o, dict):
            out = {}
            for k, v in o.items():
                if str(k).lower() in ENV_KEY_FIELDS and isinstance(v, str):
                    out[k] = env_key_tag(v)
                elif SENSITIVE_KEY.search(str(k)) and not isinstance(v, (dict, list)):
                    out[k] = MASK
                else:
                    out[k] = self.obj(v)
            return out
        if isinstance(o, (list, tuple)):
            return [self.obj(v) for v in o]
        if isinstance(o, str):
            return self.text(o)
        return o
