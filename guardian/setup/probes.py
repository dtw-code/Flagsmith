"""Real callers for the wizard's validators. The only place in setup that touches the network.

Kept apart from `wizard.py` on purpose: the wizard takes `Probes` as data, so its tests inject
fakes and never reach a network (plan section 7.3). This module is what `guardian setup` passes in.

The MCP caller uses `gateway/mcp_client.McpTransport` - Mini-Graph 1's transport, the one
proved against the live server (I3, D-I0-06).
"""
from __future__ import annotations

import json
import subprocess
import urllib.error
import urllib.request
from typing import Any

from .wizard import Probes

OPENAPI_SUFFIX = "/api/v1/swagger.json"
GITHUB_API = "https://api.github.com"
USER_AGENT = "experiment-guardian"          # generic on purpose: no user or project details


class ProbeError(Exception):
    pass


def _json_request(url: str, *, headers: dict[str, str], data: bytes | None = None,
                  method: str = "GET", timeout: float = 30.0) -> Any:
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"User-Agent": USER_AGENT, "Accept": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:200] if hasattr(e, "read") else ""
        raise ProbeError(f"HTTP error {e.code}: {e.reason} - {detail}") from None
    except urllib.error.URLError as e:
        raise ProbeError(f"could not reach {url.split('//')[-1].split('/')[0]}: {e.reason}") from None
    return json.loads(body) if body.strip() else {}


# --------------------------------------------------------------------------- MCP
def mcp_caller(url: str):
    """(tool, args, key) -> payload. Takes the key as a third argument, so the wizard can
    validate a key the person has just typed and not yet stored."""
    def call(tool: str, args: dict, key: str | None = None) -> Any:
        from ..gateway.mcp_client import McpTransport, TransportError
        if not key:
            raise ProbeError("no Flagsmith key given")
        try:
            tp = McpTransport(url, key)
        except TransportError as e:
            raise ProbeError(str(e)) from None
        try:
            res = tp.call(tool, args)
        finally:
            tp.close()
        if not res.ok:
            raise ProbeError(res.text or "the call failed")
        return res.data
    return call


# --------------------------------------------------------------------------- Flagsmith edge
def edge_probe(identity: str = "guardian-setup-check"):
    """One client-SDK flag evaluation, the probe verified in B1."""
    def probe(client_key: str) -> Any:
        from ..adapters.sandbox import EdgeProber
        return EdgeProber._http(client_key, identity)
    return probe


def openapi_fetcher(api_url: str):
    """The instance's own OpenAPI document; served without auth (B1)."""
    def fetch() -> Any:
        base = (api_url or "https://api.flagsmith.com").rstrip("/")
        url = base if base.endswith(".json") else base.split("/api/")[0] + OPENAPI_SUFFIX
        return _json_request(url, headers={})
    return fetch


# --------------------------------------------------------------------------- GitHub
def github_caller():
    """("GET /repos/owner/name", args, token) -> payload."""
    def call(path: str, args: dict, token: str | None = None) -> Any:
        if not token:
            raise ProbeError("no GitHub token given")
        method, _, rest = path.partition(" ")
        query = ""
        if args:
            from urllib.parse import urlencode
            query = "?" + urlencode(args)
        return _json_request(GITHUB_API + rest + query, method=method or "GET",
                             headers={"Authorization": f"Bearer {token}",
                                      "X-GitHub-Api-Version": "2022-11-28"})
    return call


# --------------------------------------------------------------------------- local commands
def command_runner(timeout: float = 600.0):
    """Returns the exit code for a check command, or captured stdout for a `git rev-parse`.

    `validators.target_repo` wants text from git; `validators.baseline_command` wants an exit
    code. One runner serves both: git read-only queries return their output, everything else
    returns the exit status.
    """
    READ_ONLY_GIT = {"rev-parse", "remote", "status", "ls-remote", "config"}

    def run(cmd: list[str]) -> Any:
        if not cmd:
            raise ProbeError("empty command")
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if cmd[0] == "git" and any(part in READ_ONLY_GIT for part in cmd[1:4]):
            if r.returncode != 0:
                raise ProbeError((r.stderr or "git failed").strip()[:200])
            return r.stdout.strip()
        return r.returncode
    return run


# --------------------------------------------------------------------------- LLM
def llm_caller(api_key: str, base_url: str = "https://openrouter.ai/api/v1"):
    """One tiny JSON call per model id (wizard step 8).

    `response_format` is sent only to a model that declares it, and the answer is read from `content` or from
    `reasoning`, exactly as `coder.OpenRouterCoder` does. Otherwise setup would reject a model the coder can drive
    perfectly well: `nvidia/nemotron-3.5-lightning:free` declares no `response_format` and, being a reasoning model,
    can leave `content` empty (`D-I9-08`).
    """
    from ..coder import MODELS_URL, OpenRouterCoder, first_json_object

    cache: dict[str, set[str]] = {}

    def params_for(model: str) -> set[str]:
        if model not in cache:
            try:
                listing = _json_request(MODELS_URL, headers={})
            except ProbeError:
                cache[model] = set()                     # could not ask: assume the smaller feature set
            else:
                found = next((m for m in (listing or {}).get("data", []) if m.get("id") == model), None)
                cache[model] = set((found or {}).get("supported_parameters") or [])
        return cache[model]

    def call(model: str) -> Any:
        payload_body: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": 'Reply with exactly {"ok":true} and nothing else.'}],
            "max_tokens": 2048,                          # a reasoning model needs room before it answers
        }
        if "response_format" in params_for(model):
            payload_body["response_format"] = {"type": "json_object"}
        payload = _json_request(base_url.rstrip("/") + "/chat/completions", method="POST",
                                data=json.dumps(payload_body).encode(),
                                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"})
        text = OpenRouterCoder.message_text(payload or {})
        got = first_json_object(text)
        if got is None:
            raise ProbeError(f"{model} did not return JSON: {text[:80] or '(empty answer)'}")
        return got
    return call


def slack_poster():
    """(text, token, channel) -> payload. The credentials are arguments, not captured at build time,
    because step 10 asks for them and must verify them before storing anything. Built unconditionally
    for that reason: wiring it from stored credentials meant it was always `None` in a real run."""
    def post(text: str, token: str, channel: str) -> Any:
        body = json.dumps({"channel": channel, "text": text}).encode()
        return _json_request("https://slack.com/api/chat.postMessage", method="POST", data=body,
                             headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    return post


# --------------------------------------------------------------------------- assembly
def live_probes(mcp_url: str, api_url: str = "", *, openrouter_key: str = "") -> Probes:
    """What `guardian setup` passes to the wizard when a person runs it for real."""
    return Probes(
        mcp_call=mcp_caller(mcp_url),
        edge_probe=edge_probe(),
        fetch_openapi=openapi_fetcher(api_url),
        github_call=github_caller(),
        run_cmd=command_runner(),
        llm_call=llm_caller(openrouter_key) if openrouter_key else None,
        slack_post=slack_poster(),
    )
