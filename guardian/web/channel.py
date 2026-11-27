"""Web channel (plan I11): the approval gates in a browser instead of a terminal prompt.

It is a `channels.base.InteractionPort` and nothing more, so the graphs do not know it exists: `ask` blocks exactly
where `CliChannel.ask` blocks, and returns the same channel-neutral ApprovalDecision JSON.

Three rules shape the whole file:

* **No decision logic in the page.** The browser sends only what a person can know: the decision, their name, which
  variation, the typed phrase, a comment. Everything that *binds* - `evidence_hash`, `plan_hash`, `proposal_id`,
  `gate` - is filled in here from the request this process is holding. A forged or stale form cannot widen a
  decision, because the hashes never come from it.
* **Localhost only, and a CSRF token on every post.** The server binds 127.0.0.1, the token is minted per server and
  compared with `compare_digest`, and the cookie is `SameSite=Strict`.
* **Closing the browser decides nothing.** An unanswered request times out at the gate's own TTL and raises `Abort`,
  which leaves the proposal pending - the same thing Ctrl-C does in the terminal.
"""
from __future__ import annotations

import html
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from ..channels.base import Abort, Message

DECISIONS = ("approve", "reject", "defer")
FOOTER = {"A1": "Nothing has been changed yet.", "A2": "Nothing leaves this machine before the PR approval.",
          "A3": "Nothing has been pushed yet.", "A4": "Nothing has been deleted yet."}
DIFF_LINES = 400


class DecisionRefused(Exception):
    """The posted form cannot become a decision. The request stays pending."""


@dataclass
class WebChannel:
    """Holds at most one pending request, because the graph that asks is single threaded."""

    ttl_seconds: float | None = None                  # None: take it from the request's own ttl_minutes
    messages: list[Message] = field(default_factory=list)
    requests: list[dict] = field(default_factory=list)
    csrf_token: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    _pending: dict | None = None
    _decision: dict | None = None
    _answered: threading.Event = field(default_factory=threading.Event)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _version: int = 0                                 # bumped on every change, so the page can stream or poll

    # ------------------------------------------------------------------ InteractionPort
    def notify(self, message: Message) -> None:
        with self._lock:
            self.messages.append(message)
            self._version += 1

    def alerts(self) -> list[Message]:
        return [m for m in self.messages if m.level == "alert"]

    def ask(self, request: dict) -> dict:
        with self._lock:
            if self._pending is not None:
                raise DecisionRefused("a request is already waiting for an answer")
            self._pending, self._decision = request, None
            self.requests.append(request)
            self._answered.clear()
            self._version += 1
        ttl = self.ttl_seconds if self.ttl_seconds is not None else float(request.get("ttl_minutes") or 60) * 60
        try:
            if not self._answered.wait(timeout=ttl):
                raise Abort(f"no decision within {ttl / 60:.0f} minutes; the proposal stays pending")
            with self._lock:
                return dict(self._decision or {})
        finally:
            with self._lock:
                self._pending, self._decision = None, None
                self._version += 1

    # ------------------------------------------------------------------ the browser's side
    @property
    def pending(self) -> dict | None:
        with self._lock:
            return self._pending

    @property
    def version(self) -> int:
        with self._lock:
            return self._version

    def check_csrf(self, token: str | None) -> None:
        if not token or not secrets.compare_digest(token, self.csrf_token):
            raise DecisionRefused("the form's CSRF token does not match this server")

    def decide(self, form: dict[str, str]) -> dict:
        """Turn a posted form into an ApprovalDecision. Raises DecisionRefused and changes nothing on bad input."""
        with self._lock:
            req = self._pending
        if req is None:
            raise DecisionRefused("nothing is waiting for a decision")
        d = build_decision(req, form)
        with self._lock:
            if self._pending is not req:                              # it timed out while the form was being filled
                raise DecisionRefused("the request is no longer waiting; nothing was decided")
            self._decision = d
            self._answered.set()
            self._version += 1
        return d


def build_decision(req: dict, form: dict[str, str], *, actor: str | None = None) -> dict:
    """A form plus the request it answers -> an ApprovalDecision. Pure, shared by the blocking and the DB-backed channel.

    Everything that binds (hashes, proposal, gate) comes from `req`, never from the form. `actor` overrides the form's
    name field when the server knows who is answering (the runner UI: `current_approver()`).
    """
    # The form names the request it was rendered for; if it does, it must be THIS one (else: a stale open tab).
    for key in ("proposal_id", "gate"):
        if form.get(key) and form[key] != req[key]:
            raise DecisionRefused(f"this form was rendered for another {key}; reload the page")
    choice = (form.get("decision") or "").strip()
    if choice not in DECISIONS:
        raise DecisionRefused("decision must be one of " + ", ".join(DECISIONS))
    who = (actor or form.get("actor") or "").strip()
    if who.startswith("human:"):                                  # typed with the prefix already
        who = who[len("human:"):].strip()
    if not who:
        raise DecisionRefused("your name is required: an approval has to name a person")
    d: dict[str, Any] = {"proposal_id": req["proposal_id"], "gate": req["gate"], "decision": choice,
                         "actor": "human:" + who, "evidence_hash": req["evidence_hash"],
                         "chosen_variation": None, "typed_phrase": None, "plan_hash": None,
                         "comment": (form.get("comment") or "").strip() or None}
    if choice == "approve":
        cands = req["candidates"]
        if req["choose_required"]:
            chosen = (form.get("chosen_variation") or "").strip()
            if chosen not in cands:
                raise DecisionRefused("choose one of: " + ", ".join(cands))
        else:
            chosen = cands[0]
        d["chosen_variation"] = chosen
        d["plan_hash"] = req["plan_hashes"][chosen]               # from the held request, never from the form
        if req.get("typed_phrase"):
            d["typed_phrase"] = form.get("typed_phrase") or ""    # verbatim: the GATE decides whether it matches
    return d


# ---------------------------------------------------------------------------------------------- the page
def _esc(x: Any) -> str:
    return html.escape("" if x is None else str(x), quote=True)


def _diff_html(diff: str) -> str:
    out = []
    for line in diff.splitlines()[:DIFF_LINES]:
        cls = "ctx"
        if line.startswith("+") and not line.startswith("+++"):
            cls = "add"
        elif line.startswith("-") and not line.startswith("---"):
            cls = "del"
        out.append('<span class="' + cls + '">' + _esc(line) + "</span>")
    return "\n".join(out)


STYLE = """
:root{--bg:#fff;--fg:#1a1a1a;--mut:#666;--line:#ddd;--warn:#b00;--ok:#060;--card:#fafafa}
@media(prefers-color-scheme:dark){:root{--bg:#161616;--fg:#e8e8e8;--mut:#9a9a9a;--line:#333;
--warn:#ff6b6b;--ok:#5fd75f;--card:#1e1e1e}}
*{box-sizing:border-box}body{margin:0;padding:24px 16px;background:var(--bg);color:var(--fg);
font:15px/1.5 ui-sans-serif,system-ui,sans-serif}main{max-width:900px;margin:0 auto}
h1{font-size:19px;margin:0 0 4px}.sub{color:var(--mut);font-size:13px;margin-bottom:20px}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:16px;margin-bottom:16px}
.irr{color:var(--warn);font-weight:600}.rev{color:var(--mut)}
pre{overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:6px;padding:12px;
font:12px/1.45 ui-monospace,monospace;margin:0}pre span{display:block;white-space:pre}
.add{color:var(--ok)}.del{color:var(--warn)}.ctx{color:var(--mut)}
label{display:block;margin:12px 0 4px;font-weight:600;font-size:13px}
input,select,textarea{width:100%;padding:8px;background:var(--bg);color:var(--fg);
border:1px solid var(--line);border-radius:6px;font:inherit}
button{margin-top:16px;padding:10px 18px;border:1px solid var(--line);border-radius:6px;
background:var(--fg);color:var(--bg);font:inherit;font-weight:600;cursor:pointer}
.err{border-color:var(--warn);color:var(--warn)}.foot{color:var(--mut);font-size:12px;margin-top:8px}
ul,ol{margin:8px 0;padding-left:20px}code{font:12px ui-monospace,monospace}
"""

# The only script on the page: reload when THIS process says something changed. It decides nothing and sends nothing.
WATCH = "const es=new EventSource('/events');es.onmessage=e=>{if(e.data!==window.__v){location.reload()}};"


def render(channel: WebChannel, *, error: str = "") -> str:
    req = channel.pending
    msgs = "".join("<li><strong>" + _esc(m.title) + "</strong>"
                   + (" - " + _esc(m.body) if m.body else "") + "</li>"
                   for m in channel.messages[-12:])
    head = ("<!doctype html><html lang=en><head><meta charset=utf-8>"
            "<meta name=viewport content='width=device-width,initial-scale=1'>"
            "<title>Experiment Guardian</title><style>" + STYLE + "</style></head><body><main>")
    tail = "<script>window.__v='" + str(channel.version) + "';" + WATCH + "</script></main></body></html>"
    if req is None:
        body = ["<h1>Experiment Guardian</h1>", "<p class=sub>Nothing is waiting for a decision.</p>"]
        if msgs:
            body.append("<div class=card><strong>Recent messages</strong><ul>" + msgs + "</ul></div>")
        return head + "".join(body) + tail

    steps = []
    for s in req["steps"]:
        tag = "<span class=rev>reversible</span>" if s["reversible"] else "<span class=irr>IRREVERSIBLE</span>"
        sim = " <em>simulated (dummy experiment, no Flagsmith call)</em>" if s.get("simulated") else ""
        steps.append("<li>" + _esc(s["text"]) + " &mdash; " + tag + sim + "</li>")
    evidence = "".join("<li>" + _esc(line) + "</li>" for line in req["evidence_lines"] if line.strip())

    choose = ""
    if req["choose_required"]:
        opts = "".join("<option value='" + _esc(c) + "'>" + _esc(c) + "</option>" for c in req["candidates"])
        choose = ("<label for=cv>Several variations qualify &mdash; choose one</label>"
                  "<select id=cv name=chosen_variation required><option value=''></option>" + opts + "</select>")
    typed = ""
    if req.get("typed_phrase"):
        typed = ("<label for=tp>This is irreversible. Type <code>" + _esc(req["typed_phrase"])
                 + "</code> to confirm</label><input id=tp name=typed_phrase autocomplete=off>")
    diff = ""
    if req.get("diff"):
        more = ("" if len(req["diff"].splitlines()) <= DIFF_LINES
                else "<p class=foot>First " + str(DIFF_LINES) + " lines shown.</p>")
        diff = ("<div class=card><strong>Diff &mdash; exactly what the pull request will contain</strong><pre>"
                + _diff_html(req["diff"]) + "</pre>" + more + "</div>")

    body = [
        "<h1>" + _esc(req["headline"]) + "</h1>",
        "<p class=sub>Gate " + _esc(req["gate"]) + " &middot; priority " + _esc(req["priority"])
        + " &middot; proposal " + _esc(req["proposal_id"]) + " &middot; mode " + _esc(req["mode"]) + "</p>",
        "<div class=card>Experiment " + _esc(req["experiment_id"]) + " (" + _esc(req["experiment_name"])
        + "), feature " + _esc(req["feature_name"]) + ", environment " + _esc(req["environment_id"])
        + "<ul>" + evidence + "</ul></div>",
        "<div class=card><strong>Plan &mdash; exactly what runs once you approve</strong><ol>"
        + "".join(steps) + "</ol></div>",
        diff,
        "<div class=card><form method=post action=/decide>"
        "<input type=hidden name=csrf_token value='" + _esc(channel.csrf_token) + "'>"
        "<input type=hidden name=proposal_id value='" + _esc(req["proposal_id"]) + "'>"
        "<input type=hidden name=gate value='" + _esc(req["gate"]) + "'>"
        + ("<p class='foot err'>" + _esc(error) + "</p>" if error else "")
        + "<label for=who>Your name</label><input id=who name=actor autocomplete=off required>"
          "<label for=dec>Decision</label><select id=dec name=decision required>"
          "<option value=defer selected>defer &mdash; leave it pending</option>"
          "<option value=approve>approve</option><option value=reject>reject</option></select>"
        + choose + typed
        + "<label for=cm>Comment (optional)</label><textarea id=cm name=comment rows=2></textarea>"
          "<button type=submit>Record decision</button>"
          "<p class=foot>Evidence " + _esc(req["evidence_hash"][:16]) + "&hellip; &middot; "
        + _esc(FOOTER.get(req["gate"], "")) + "</p></form></div>",
    ]
    if msgs:
        body.append("<div class=card><strong>Recent messages</strong><ul>" + msgs + "</ul></div>")
    return head + "".join(body) + tail


# ---------------------------------------------------------------------------------------------- the server
def build_app(channel: WebChannel):
    """A Starlette app, not FastAPI: Starlette already ships with `mcp`, and four routes need nothing more."""
    from starlette.applications import Starlette
    from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
    from starlette.routing import Route

    def _page(error: str = "", status: int = 200) -> HTMLResponse:
        r = HTMLResponse(render(channel, error=error), status_code=status)
        r.set_cookie("csrf_token", channel.csrf_token, httponly=False, samesite="strict", path="/")
        return r

    async def index(request):
        return _page()

    async def decide(request):
        form = {k: str(v) for k, v in (await request.form()).items()}
        try:
            channel.check_csrf(form.get("csrf_token"))
            channel.decide(form)
        except DecisionRefused as e:
            return _page(error=str(e), status=400)
        return RedirectResponse("/", status_code=303)

    async def events(request):
        async def stream():
            import anyio
            last = None
            while not await request.is_disconnected():
                v = channel.version
                if v != last:
                    last = v
                    yield "data: " + str(v) + "\n\n"
                else:
                    yield ": keep-alive\n\n"
                await anyio.sleep(1.0)
        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    async def state(request):
        """For tests and `curl`: what is pending. No hashes, so nothing here can be replayed into a decision."""
        req = channel.pending
        return JSONResponse({"version": channel.version,
                             "pending": None if req is None else
                             {"proposal_id": req["proposal_id"], "gate": req["gate"], "headline": req["headline"]},
                             "messages": [{"level": m.level, "title": m.title} for m in channel.messages[-12:]]})

    return Starlette(routes=[Route("/", index), Route("/decide", decide, methods=["POST"]),
                             Route("/events", events), Route("/state", state)])


def serve(channel: WebChannel, *, host: str = "127.0.0.1", port: int = 8765) -> tuple[Any, threading.Thread]:
    """Start the server in a daemon thread and return (server, thread). Localhost only: never a public bind."""
    import uvicorn
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise DecisionRefused("the approval server binds localhost only")
    server = uvicorn.Server(uvicorn.Config(build_app(channel), host=host, port=port, log_level="warning",
                                           access_log=False))
    thread = threading.Thread(target=server.run, name="guardian-web", daemon=True)
    thread.start()
    for _ in range(200):                                    # uvicorn sets `started` once the socket is listening
        if getattr(server, "started", False):
            break
        time.sleep(0.05)
    return server, thread
