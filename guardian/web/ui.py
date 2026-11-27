"""The operator's web UI: trace, experiments, proposals, and every question the pipeline asks.

Server rendered, no frontend framework, no build step. Reads the database; the only writes are an answer to an ask, and the
kill switch. Every state-changing route goes through `_guard`, the one place that checks Host, CSRF and who is answering
(`current_approver`, so GitHub login in Phase 5 changes one function).
"""
from __future__ import annotations

import json
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

import contextvars

from ..gateway.core import WRITE_REGISTRY
from ..runner import loop as runner_loop
from ..runner.asks import AskRefused, AskStore, ack_required, current_approver
from ..runner.nextstep import NEXT_STEP, TERMINAL, WAITING_FOR
from ..store import audit, db
from . import auth as authmod
from .channel import DIFF_LINES, FOOTER, STYLE, _diff_html, _esc

LOCAL_HOSTS = ("127.0.0.1", "localhost", "[::1]", "::1", "testserver")
MAIN_PATH = [("PENDING_APPROVAL", "A1 ask"), ("APPROVED", "approved"), ("SHIFTING", "applying"), ("VERIFIED", "verified"),
             ("CLEANUP_OFFERED", "A2 ask"), ("CLEANUP_RUNNING", "cleaning"), ("PR_PENDING_APPROVAL", "A3 ask"),
             ("PR_RAISED", "PR open"), ("PR_MERGED", "A4 ask"), ("FLAG_DELETED", "done")]
GROUP = {"ENDING": "SHIFTING", "APPLIED": "SHIFTING", "PARTIAL": "SHIFTING"}
IRREVERSIBLE = {"A1": "this ends the experiment and cannot be undone", "A2": "reversible: a local worktree only, nothing leaves this machine",
                "A3": "this becomes public once pushed", "A4": "this deletes the flag and its evaluation data, and cannot be undone"}
MONITOR_NODES = {"init_run", "bootstrap_clients", "discover_experiments", "select_next", "fetch_evidence", "evaluate",
                 "reconcile_open_proposal", "create_rollout_proposal", "create_rollback_proposal", "notify_inbox",
                 "notify_only", "record_no_decision", "wrap_up_cycle", "wait_and_loop"}
MONITOR_EVENTS = {"EVALUATED", "PROPOSAL_CREATED", "CYCLE_DONE", "INBOX_ENTRY", "NOTIFIED", "FETCH_FAILED", "SKIPPED_COMPLETED",
                  "VERDICT_CHANGED_WHILE_ACTIVE", "RUN_STARTED"}
EXTRA_CSS = """
.banner{padding:8px 16px;font-weight:700;letter-spacing:.04em;text-align:center}.dry{background:#1b5e8a;color:#fff}
.live{background:#b00020;color:#fff}.red{background:#b00020;color:#fff;padding:10px 16px;margin-bottom:12px;border-radius:6px}
nav{display:flex;gap:16px;flex-wrap:wrap;margin:0 0 20px;padding-bottom:10px;border-bottom:1px solid var(--line)}
nav a{color:var(--fg);text-decoration:none;font-weight:600}nav a.on{border-bottom:2px solid var(--fg)}
table{width:100%;border-collapse:collapse;font-size:13px}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--mut);font-weight:600}.mut{color:var(--mut)}.pill{display:inline-block;padding:1px 8px;border-radius:10px;border:1px solid var(--line);font-size:12px}
.pill.bad{border-color:var(--warn);color:var(--warn)}.pill.good{border-color:var(--ok);color:var(--ok)}
.strip{display:flex;gap:4px;flex-wrap:wrap}.strip span{font-size:11px;padding:2px 6px;border:1px solid var(--line);border-radius:4px;color:var(--mut)}
.strip span.here{background:var(--fg);color:var(--bg);border-color:var(--fg)}main{max-width:1100px}
a{color:inherit}.btn{display:inline-block;padding:8px 14px;border:1px solid var(--line);border-radius:6px;text-decoration:none;font-weight:600;background:var(--card)}
.row{display:flex;gap:12px;flex-wrap:wrap;align-items:center}button.rej{background:var(--bg);color:var(--warn);border-color:var(--warn)}
button.sec{background:var(--bg);color:var(--fg)}.warnbox{border:1px solid var(--warn);color:var(--warn);padding:10px;border-radius:6px;margin:10px 0}
"""
POLL_JS = """(function(){var v=null;function dirty(){var a=document.activeElement;if(a&&/INPUT|TEXTAREA|SELECT/.test(a.tagName))return true;
var f=document.querySelectorAll('form[data-ask] input[type=text],form[data-ask] textarea');for(var i=0;i<f.length;i++){if(f[i].value)return true}return false}
function tick(){fetch('/api/version',{cache:'no-store'}).then(function(r){return r.json()}).then(function(j){
if(v!==null&&j.v!==v&&!dirty()){location.reload();return}v=j.v}).catch(function(){})}tick();setInterval(tick,3000)})();"""


def _parse(iso) -> datetime | None:
    try:
        d = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _offset(d: datetime) -> str:
    z = d.strftime("%z") or "+0000"
    return "UTC" if z == "+0000" else f"UTC{z[:3]}:{z[3:]}"


def fmt_dt(iso) -> str:
    """'27 Nov 2026, 19:35:09 (UTC+05:30)': the operator's own clock, with the offset spelled out."""
    d = _parse(iso)
    if d is None:
        return "unknown"
    d = d.astimezone()
    return d.strftime("%d %b %Y, %H:%M:%S") + f" ({_offset(d)})"


def when(iso) -> str:
    """An absolute date and time plus how long ago; the raw ISO value is the tooltip."""
    if not iso:
        return '<span class=mut>not yet</span>'
    return f'<time datetime="{_esc(iso)}" title="{_esc(iso)}">{_esc(fmt_dt(iso))}</time> <span class=mut>({_esc(_ago(iso))})</span>'


def _ago(iso: str | None) -> str:
    if not iso:
        return "never"
    try:
        s = max(0, int(time.time() - _parse(iso).timestamp()))
    except (ValueError, AttributeError):
        return str(iso)
    return f"{s}s ago" if s < 120 else f"{s // 60}m ago" if s < 7200 else f"{s // 3600}h {(s % 3600) // 60}m ago"


def _short(h: str | None) -> str:
    return (h or "")[:10] or "-"


_USER: contextvars.ContextVar = contextvars.ContextVar("guardian_user", default=None)
PUBLIC = ("/login", "/auth/start", "/auth/callback")


class Ui:
    """State the UI needs that is not in the database: the CSRF token, the database path and how to wake the runner."""

    def __init__(self, db_path: str, *, kill_switch: str = ".guardian_stop", wake=None, preflight=None, mode: str = "dry_run", auth=None):
        self.auth = auth
        self.db_path, self.kill_switch, self.wake, self.preflight, self.mode = db_path, Path(kill_switch), wake, preflight, mode
        self.csrf = secrets.token_urlsafe(32)

    def conn(self):
        return db.connect(self.db_path)


# ---------------------------------------------------------------------------------------------- pieces
def layout(ui: Ui, conn, title: str, body: str, active: str, *, poll: bool = True) -> str:
    st = runner_loop.get_status(conn)
    live = (st.get("mode") or ui.mode) == "live"
    banner = ('<div class="banner live">LIVE &mdash; approvals write to the real service</div>' if live
              else '<div class="banner dry">DRY RUN &mdash; nothing can be written</div>')
    notes = ""
    if ui.preflight is not None and not ui.preflight.ok:
        notes += '<div class="red"><strong>Not running.</strong> ' + "; ".join(_esc(c.detail) for c in ui.preflight.failures) + "</div>"
    if st.get("state") == "blocked":
        notes += '<div class="red"><strong>Runner blocked:</strong> ' + _esc(st.get("message")) + "</div>"
    if ui.kill_switch.exists():
        notes += '<div class="red"><strong>Kill switch is ON.</strong> The gateway refuses every write and the runner drives nothing.</div>'
    nav = "".join(f'<a href="{h}" class="{"on" if k == active else ""}">{t}</a>' for k, h, t in
                  (("home", "/", "Home"), ("exp", "/experiments", "Experiments"), ("prop", "/proposals", "Proposals"),
                   ("trace", "/trace", "Trace")))
    who = _USER.get()
    if ui.auth is not None and who:
        nav += (f"<span class=mut style='margin-left:auto'>signed in as <strong>{_esc(who)}</strong></span>"
                f"<form method=post action=/logout style='margin:0'><input type=hidden name=csrf_token value='{_esc(ui.csrf)}'>"
                "<button class=sec type=submit style='margin:0;padding:2px 10px'>Log out</button></form>")
    return ("<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>{_esc(title)} - Experiment Guardian</title><style>{STYLE}{EXTRA_CSS}</style></head><body>{banner}<main>"
            f"<nav>{nav}</nav>{notes}{body}</main>" + (f"<script>{POLL_JS}</script>" if poll else "") + "</body></html>")


def _pill(text: str, kind: str = "") -> str:
    return f'<span class="pill {kind}">{_esc(text)}</span>'


def notices_line(st: dict) -> str:
    """One line about Slack on the Runner card.

    A notifier that is off says so plainly, and one that is configured but failing says that in red.
    The thing this exists to prevent is an operator believing Slack will tell them about a gate when a
    revoked token means it will not: a silently dead notifier is worse than no notifier.
    """
    state = st.get("notices")
    if not state or state == "off":
        return ""
    counts = st.get("notices_counts") or {}
    bits = [f"Slack {state}"]
    if counts.get("sent"):
        bits.append(f"{counts['sent']} sent")
    if counts.get("pending"):
        bits.append(f"{counts['pending']} queued")
    if counts.get("failed"):
        bits.append(f"{counts['failed']} failed")
    cls = "foot err" if state in ("broken", "incomplete") or counts.get("failed") else "mut"
    detail = counts.get("last_error") or (st.get("notices_reason") if state != "ready" else "")
    return f"<p class='{cls}'>{_esc(' - '.join(bits))}" + (f" - {_esc(detail)}" if detail else "") + "</p>"


def ask_summary(a) -> str:
    req = json.loads(a["payload_json"])
    return (f'<div class=card><div class=row><strong>{_esc(req["headline"])}</strong> <code>{_esc(req["feature_name"])}</code> {_pill(a["gate"] + " " + a["kind"])}'
            f' <span class=mut>waiting {_ago(a["created_at"])[:-4] or "0s"}</span></div>'
            f'<p class=mut>{_esc(req["mode"])} &middot; experiment {_esc(req["experiment_id"])} &middot; proposal {_esc(a["proposal_id"])}</p>'
            + (f'<p class="foot err">{_esc(a["note"])}</p>' if a["note"] else "")
            + f'<a class=btn href="/asks/{a["id"]}">Review and decide</a></div>')


def ask_card(ui: Ui, a, error: str = "", flash: str = "") -> str:
    req = json.loads(a["payload_json"])
    gate = req["gate"]
    steps = []
    for s in req["steps"]:
        tag = '<span class=mut>reversible</span>' if s["reversible"] else '<span class=irr>IRREVERSIBLE</span>'
        sim = " <em>simulated (dummy experiment, no Flagsmith call)</em>" if s.get("simulated") else ""
        steps.append(f"<li>{_esc(s['text'])} &mdash; {tag}{sim}</li>")
    ev = "".join(f"<li>{_esc(x)}</li>" for x in req["evidence_lines"] if str(x).strip())
    status = ""
    if a["status"] == "answered":
        d = json.loads(a["answer_json"])
        status = f'<div class="card">Answered: <strong>{_esc(d["decision"])}</strong> by {_esc(a["answered_by"])} {_ago(a["answered_at"])}. The runner takes it from here.</div>'
    elif a["status"] == "withdrawn":
        status = f'<div class="warnbox">This question was withdrawn: {_esc(a["note"])}. A new one appears on the home page if it still applies.</div>'
    head = (f"<h1>{_esc(req['headline'])}</h1><p class=sub>Gate {_esc(gate)} &middot; {_esc(a['kind'])} &middot; priority {_esc(req['priority'])} "
            f"&middot; proposal {_esc(a['proposal_id'])} &middot; mode {_esc(req['mode'])}</p>")
    irr = f'<p class=irr>{_esc(IRREVERSIBLE.get(gate, ""))}</p>' if gate != "A2" else f'<p class=mut>{_esc(IRREVERSIBLE["A2"])}</p>'
    what = (f"<div class=card>Experiment {_esc(req['experiment_id'])} ({_esc(req['experiment_name'])}), feature {_esc(req['feature_name'])}, "
            f"environment {_esc(req['environment_id'])}<ul>{ev}</ul>{irr}</div>")
    plan = f"<div class=card><strong>Plan &mdash; exactly what runs once you approve</strong><ol>{''.join(steps)}</ol></div>"
    diff = ""
    if req.get("diff"):
        n = len(req["diff"].splitlines())
        diff = ("<div class=card><strong>Diff &mdash; exactly what the pull request will contain</strong><pre>" + _diff_html(req["diff"])
                + "</pre>" + (f"<p class=foot>First {DIFF_LINES} of {n} lines shown.</p>" if n > DIFF_LINES else "") + "</div>")
    note = f'<div class=warnbox>Your previous answer was not accepted: {_esc(a["note"])}</div>' if a["note"] and a["status"] == "open" else ""
    form = ""
    if a["status"] == "open":
        choose = ""
        if req["choose_required"]:
            opts = "".join(f"<option value='{_esc(c)}'>{_esc(c)}</option>" for c in req["candidates"])
            choose = f"<label for=cv>Several variations qualify &mdash; choose one</label><select id=cv name=chosen_variation><option value=''></option>{opts}</select>"
        typed = ""
        if req.get("typed_phrase"):
            typed = (f"<label for=tp>To approve, type <code>{_esc(req['typed_phrase'])}</code></label>"
                     "<input id=tp type=text name=typed_phrase autocomplete=off>")
        ack = ""
        if ack_required(req):
            ack = ('<div class=warnbox><strong>Fewer tests pass after this change.</strong> Lost coverage, not a regression. '
                   '<label style="display:flex;gap:8px;align-items:center;font-weight:400"><input style="width:auto" type=checkbox name=ack value=1> '
                   "I have read this and approve anyway</label></div>")
        form = (f"<div class=card><form method=post action=/asks/{a['id']}/answer data-ask=1>"
                f"<input type=hidden name=csrf_token value='{_esc(ui.csrf)}'>"
                f"<input type=hidden name=proposal_id value='{_esc(a['proposal_id'])}'><input type=hidden name=gate value='{_esc(gate)}'>"
                + (f"<p class='foot err'>{_esc(error)}</p>" if error else "") + choose + typed + ack
                + "<label for=cm>Comment (optional)</label><textarea id=cm name=comment rows=2></textarea>"
                  "<div class=row><button type=submit name=decision value=approve>Approve</button>"
                  "<button class=rej type=submit name=decision value=reject>Reject</button></div>"
                  f"<p class=foot>Answering as {_esc(current_approver())} &middot; plan {_esc(_short(a['plan_hash']))} &middot; "
                  f"evidence {_esc(_short(a['evidence_hash']))} &middot; {_esc(FOOTER.get(gate, ''))} "
                  "If the plan or the evidence changes, this approval is void and you are asked again.</p></form></div>")
    return layout(ui, ui.conn(), req["headline"], (f'<div class="card">{_esc(flash)}</div>' if flash else "") + status + head + note + what + plan + diff + form, "home")


def strip(status: str) -> str:
    here = GROUP.get(status, status)
    out = "".join(f'<span class="{"here" if k == here else ""}">{_esc(t)}</span>' for k, t in MAIN_PATH)
    if status in TERMINAL and status != "FLAG_DELETED":
        out += f'<span class="here">{_esc(status)}</span>'
    return f'<div class=strip>{out}</div>'


def trace_rows(conn, *, proposal: str | None = None, actor: str | None = None, reads: bool = False, limit: int = 150) -> list[dict]:
    rows: list[dict] = []
    q, a = "SELECT * FROM audit_events", []
    if proposal:
        q, a = q + " WHERE proposal_id=?", [proposal]
    for e in conn.execute(q + " ORDER BY event_id DESC LIMIT ?", (*a, limit * 3)).fetchall():
        who = e["actor"]
        kind = ("human" if who.startswith("human:") else "runner" if who == "runner" else
                "monitor" if e["event_type"] in MONITOR_EVENTS or e["node"] in MONITOR_NODES else
                f"graph:{e['node']}" if e["node"] else "graph" if who in ("system", "graph") else who)
        p = json.loads(e["payload_json"]) if e["payload_json"] else {}
        what = e["event_type"] + (_detail(p))
        rows.append({"ts": e["ts"], "id": f"a{e['event_id']}", "proposal": e["proposal_id"], "actor": kind, "who": who, "what": what,
                     "tool": "", "step": "", "outcome": str(p.get("decision") or p.get("verdict") or p.get("outcome") or p.get("to") or ""),
                     "sim": ""})
    q, a = "SELECT * FROM action_log", []
    cond = []
    if proposal:
        cond.append("proposal_id=?"), a.append(proposal)
    if not reads:
        cond.append("idempotency_key NOT LIKE 'read:%'")
    if cond:
        q += " WHERE " + " AND ".join(cond)
    gates = {t: (b, g) for (b, t), (g, _e) in WRITE_REGISTRY.items()}
    for r in conn.execute(q + " ORDER BY action_id DESC LIMIT ?", (*a, limit * 3)).fetchall():
        b, g = gates.get(r["tool"], ("read" if r["idempotency_key"].startswith("read:") else "?", ""))
        err = f" - {r['error']}" if r["error"] else ""
        rows.append({"ts": r["ts"], "id": f"g{r['action_id']}", "proposal": r["proposal_id"], "actor": "gateway", "who": r["actor"],
                     "what": f"{b}.{r['tool']}" + (f" ({g})" if g else "") + err, "tool": r["tool"], "step": r["step_no"] if r["step_no"] is not None else "",
                     "outcome": {"SKIPPED": "SKIPPED", "FAILED": "FAILED"}.get(r["status"], r["status"]) + (" NEEDS_RECONCILE" if "NEEDS_RECONCILE" in (r["error"] or "") else ""),
                     "sim": "SIMULATED" if r["dry_run"] else "real"})
    if actor:
        rows = [x for x in rows if x["actor"] == actor or x["actor"].startswith(actor + ":")]
    rows.sort(key=lambda x: ((_parse(x["ts"]) or datetime.min.replace(tzinfo=timezone.utc)).timestamp(), int(x["id"][1:])), reverse=True)   # newest first
    return rows[:limit]


def _detail(p: dict) -> str:
    keys = [k for k in ("gate", "from", "to", "verdict", "decision", "reason", "outcome", "ask_id", "error", "tool", "step", "title", "message") if p.get(k) not in (None, "")]
    return " " + ", ".join(f"{k}={str(p[k])[:90]}" for k in keys[:6]) if keys else ""


def _t(iso) -> str:
    d = _parse(iso)
    return d.astimezone().strftime("%d %b %H:%M:%S") if d else str(iso)


def trace_table(rows: list[dict]) -> str:
    if not rows:
        return "<p class=mut>Nothing recorded yet.</p>"
    body = "".join(
        f"<tr><td style='white-space:nowrap'><time datetime='{_esc(r['ts'])}' title='{_esc(r['ts'])}'>{_esc(_t(r['ts']))}</time></td><td><a href='/trace?proposal={quote(str(r['proposal']))}'>{_esc(r['proposal'] or '')}</a></td>"
        f"<td>{_esc(r['actor'])}</td><td>{_esc(r['what'])}</td><td>{_esc(r['step'])}</td>"
        f"<td>{_pill(r['outcome'], 'bad' if r['outcome'].startswith('FAILED') or 'RECONCILE' in r['outcome'] else '') if r['outcome'] else ''}</td>"
        f"<td class=mut>{_esc(r['sim'])}</td></tr>" for r in rows)
    return ("<table><tr><th>when (newest first)</th><th>proposal</th><th>actor</th><th>what happened</th><th>step</th><th>outcome</th><th></th></tr>"
            + body + "</table>")


def experiments(conn) -> list[dict]:
    out = []
    for e in conn.execute("SELECT * FROM evaluations WHERE eval_id IN (SELECT MAX(eval_id) FROM evaluations GROUP BY experiment_id) ORDER BY experiment_id").fetchall():
        reasons = json.loads(e["reasons_json"] or "[]")
        snap = conn.execute("SELECT * FROM evidence_snapshots WHERE evidence_id=?", (e["evidence_id"],)).fetchone() if e["evidence_id"] else None
        name, primary = None, None
        if snap and snap["raw_ref"] and Path(snap["raw_ref"]).exists():
            try:
                ex = (json.loads(Path(snap["raw_ref"]).read_text(encoding="utf-8")) or {}).get("experiment") or {}
                name = ex.get("name")
                m = (ex.get("metrics") or [{}])[0]
                primary = m.get("metric_name")
            except (OSError, ValueError):
                pass
        prop = conn.execute("SELECT * FROM proposals WHERE experiment_id=? ORDER BY created_at DESC LIMIT 1", (e["experiment_id"],)).fetchone()
        out.append({"id": e["experiment_id"], "name": name, "verdict": e["verdict"], "priority": e["priority"], "reasons": reasons,
                    "as_of": snap["results_as_of"] if snap else None, "trusted": e["verdict"] != "DATA_UNTRUSTED", "primary": primary,
                    "proposal": dict(prop) if prop else None, "evaluated": e["created_at"], "snap": dict(snap) if snap else None})
    return out


# ---------------------------------------------------------------------------------------------- the app
def build_ui(ui: Ui):
    from starlette.applications import Starlette
    from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
    from starlette.routing import Route

    def html(request, text: str, status: int = 200) -> HTMLResponse:
        r = HTMLResponse(text, status_code=status, headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY",
                                                             "Content-Security-Policy": "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'none'"})
        r.set_cookie("csrf_token", ui.csrf, httponly=False, samesite="strict", path="/")
        return r

    def _host_ok(request) -> bool:
        host = (request.headers.get("host") or "").rsplit(":", 1)[0] if not (request.headers.get("host") or "").startswith("[") else "[::1]"
        return host in LOCAL_HOSTS

    def require_owner(request) -> str | None:
        """Who may change anything. Login off: the localhost stub. Login on: the verified GitHub admin, or nobody."""
        if ui.auth is None:
            return current_approver(request)
        return getattr(request.state, "user", None)

    async def _guard(request) -> tuple[dict, str] | Response:
        """Every state-changing route: require_owner, localhost Host (login off), same-origin, CSRF token, then who answers."""
        who = require_owner(request)
        if not who:
            return Response("login required", status_code=401)
        if ui.auth is None and not _host_ok(request):
            return Response("forbidden host", status_code=403)
        origin = request.headers.get("origin")
        if origin and ui.auth is None and origin.split("//", 1)[-1].rsplit(":", 1)[0] not in LOCAL_HOSTS:
            return Response("forbidden origin", status_code=403)
        if origin and ui.auth is not None and origin.rstrip("/") != ui.auth.cfg.base_url.rstrip("/"):
            return Response("forbidden origin", status_code=403)
        form = {k: str(v) for k, v in (await request.form()).items()}
        if not form.get("csrf_token") or not secrets.compare_digest(form["csrf_token"], ui.csrf):
            return Response("the form's CSRF token does not match this server; reload the page", status_code=403)
        return form, who

    async def home(request):
        c = ui.conn()
        asks = AskStore(c).open_asks()
        st = runner_loop.get_status(c)
        runner = (f"<div class=card><strong>Runner</strong> {_pill(st.get('state', 'not started'), 'bad' if st.get('state') in ('blocked', 'killed') else 'good')}"
                  f"<p class=mut>last cycle {_ago(st.get('last_cycle'))} &middot; cycles {st.get('cycles', 0)} &middot; polls every {st.get('poll_interval', '?')} s "
                  f"&middot; last tick {_ago(st.get('last_tick'))}</p>"
                  + (f"<p class='foot err'>{_esc(st.get('last_error'))}</p>" if st.get("last_error") else "")
                  + "".join(f"<p class='mut'>{_esc(e['at'][11:19])} {_esc(e['where'])}: {_esc(e['error'])}</p>" for e in (st.get("errors") or [])[-3:])
                  + notices_line(st) + "</div>")
        on = ui.kill_switch.exists()
        kill = ("<div class=card><strong>Kill switch</strong> " + _pill("ON" if on else "off", "bad" if on else "good")
                + f"<p class=mut>Creates or removes <code>{_esc(ui.kill_switch)}</code>, which the gateway already honours. Both are audited.</p>"
                f"<form method=post action=/killswitch/{'off' if on else 'on'}><input type=hidden name=csrf_token value='{_esc(ui.csrf)}'>"
                f"<button class={'sec' if on else 'rej'} type=submit>{'Remove kill switch' if on else 'Turn kill switch ON'}</button></form></div>")
        head = f"<h1>{len(asks)} waiting for you</h1>" if asks else "<h1>Nothing is waiting for you</h1>"
        recent = trace_table(trace_rows(c, limit=10))
        return html(request, layout(ui, c, "Home", head + "".join(ask_summary(a) for a in asks) + runner + kill
                                    + "<h2>Latest activity</h2>" + recent + '<p><a href="/trace">Full trace</a></p>', "home"))

    async def ask_page(request):
        c = ui.conn()
        a = AskStore(c).get(int(request.path_params["ask_id"]))
        if a is None:
            return html(request, layout(ui, c, "Not found", "<h1>No such question</h1>", "home"), 404)
        return html(request, ask_card(ui, a, flash=request.query_params.get("msg", "")))

    async def ask_answer(request):
        g = await _guard(request)
        if isinstance(g, Response):
            return g
        form, who = g
        ask_id = int(request.path_params["ask_id"])
        c = ui.conn()
        store = AskStore(c)
        try:
            res = store.answer(ask_id, form, who)
        except AskRefused as e:
            a = store.get(ask_id)
            return html(request, ask_card(ui, a, error=str(e)) if a else "no such ask", 409 if a and a["status"] == "withdrawn" else 400)
        if ui.wake:
            ui.wake.set()
        return RedirectResponse(f"/asks/{ask_id}?msg={quote(res.message)}", status_code=303)

    async def kill(request):
        g = await _guard(request)
        if isinstance(g, Response):
            return g
        _form, who = g
        if request.path_params["state"] not in ("on", "off"):
            return Response("not found", status_code=404)
        on = request.path_params["state"] == "on"
        c = ui.conn()
        if on:
            ui.kill_switch.write_text(f"stopped by {who} at {db.now_iso()}\n", encoding="utf-8")
        else:
            ui.kill_switch.unlink(missing_ok=True)
        audit.append(c, "KILL_SWITCH_ON" if on else "KILL_SWITCH_OFF", "human:" + who, payload={"file": str(ui.kill_switch)})
        return RedirectResponse("/", status_code=303)

    async def retry_cleanup(request):
        """A failed code cleanup is retryable by design (`D-I9-09`), but never automatically: a person asks for it here.

        It makes exactly the transition the cleanup graph itself makes on a retry (CLEANUP_FAILED -> CLEANUP_OFFERED), as
        a named human and audited. The runner then resumes the cleanup graph, which still asks A2 and A3 as usual.
        """
        g = await _guard(request)
        if isinstance(g, Response):
            return g
        _form, who = g
        pid = request.path_params["pid"]
        c = ui.conn()
        try:
            db.transition(c, pid, "CLEANUP_OFFERED", actor="human:" + who, node="retry_cleanup", payload={"retry": True, "requested_by": who})
        except (db.InvalidTransition, db.StoreError):
            row = db.get_proposal(c, pid)
            return Response(f"cannot retry: proposal is {row['status'] if row else 'unknown'}, not CLEANUP_FAILED", status_code=409)
        if ui.wake:
            ui.wake.set()
        return RedirectResponse("/proposals", status_code=303)

    async def exp_list(request):
        c = ui.conn()
        rows = experiments(c)
        body = "".join(
            f"<tr><td><a href='/experiments/{r['id']}'>{r['id']}</a></td><td>{_esc(r['name'] or '')}</td><td>{_pill(r['verdict'], 'bad' if r['verdict'] in ('HARMFUL_VARIANT', 'SEVERE_HARM', 'SYSTEMIC_FAILURE') else 'good' if r['verdict'].startswith('WINNER') else '')}</td>"
            f"<td>{'trusted' if r['trusted'] else _pill('untrusted: ' + ', '.join(x.get('code', '?') for x in r['reasons'][:3]), 'bad')}</td>"
            f"<td>{_esc(r['primary'] or '')}</td><td>{when(r['as_of'])}</td>"
            f"<td>{(_esc(r['proposal']['proposal_id']) + ' ' + _pill(r['proposal']['status'])) if r['proposal'] else ''}</td></tr>" for r in rows)
        return html(request, layout(ui, c, "Experiments", "<h1>Experiments</h1>" + (
            "<table><tr><th>id</th><th>name</th><th>verdict</th><th>data</th><th>primary metric</th><th>results as of</th><th>proposal</th></tr>" + body + "</table>"
            if rows else "<p class=mut>No experiment evaluated yet. The runner evaluates on its first cycle.</p>"), "exp"))

    async def exp_detail(request):
        c = ui.conn()
        eid = int(request.path_params["eid"])
        r = next((x for x in experiments(c) if x["id"] == eid), None)
        if r is None:
            return html(request, layout(ui, c, "Not found", "<h1>No such experiment</h1>", "exp"), 404)
        reasons = "".join(f"<li><code>{_esc(x.get('code'))}</code> {_esc(x.get('text') or x.get('message') or json.dumps(x, default=str)[:200])}</li>" for x in r["reasons"])
        wording = ""
        if r["proposal"]:
            ask = c.execute("SELECT payload_json FROM pending_asks WHERE proposal_id=? AND gate='A1' ORDER BY id DESC LIMIT 1", (r["proposal"]["proposal_id"],)).fetchone()
            if ask:
                req = json.loads(ask["payload_json"])
                wording = ("<div class=card><strong>Wording shown to you</strong> <span class=mut>(a convenience; the reasons above are the truth)</span>"
                           f"<p>{_esc(req['headline'])}</p><ul>{''.join('<li>' + _esc(x) + '</li>' for x in req['evidence_lines'] if str(x).strip())}</ul></div>")
        metrics = ""
        if r["snap"] and r["snap"].get("raw_ref") and Path(r["snap"]["raw_ref"]).exists():
            try:
                res = (json.loads(Path(r["snap"]["raw_ref"]).read_text(encoding="utf-8")) or {}).get("results")
                metrics = "<div class=card><strong>Metric numbers (as stored)</strong><pre>" + _esc(json.dumps(res, indent=1, default=str)[:6000]) + "</pre></div>"
            except (OSError, ValueError):
                pass
        prop = (f"<p>Proposal <a href='/trace?proposal={_esc(r['proposal']['proposal_id'])}'>{_esc(r['proposal']['proposal_id'])}</a> {_pill(r['proposal']['status'])}</p>"
                if r["proposal"] else "<p class=mut>No proposal.</p>")
        body = (f"<h1>Experiment {r['id']} {_esc(r['name'] or '')}</h1><p class=sub>evaluated {when(r['evaluated'])} &middot; results as of {when(r['as_of'])}</p>"
                f"<div class=card><strong>Verdict (from stats.py)</strong> {_pill(r['verdict'])} priority {_esc(r['priority'])} &middot; data {'trusted' if r['trusted'] else 'NOT trusted'}"
                f"<p class=mut>Deterministic reasons:</p><ul>{reasons or '<li class=mut>none recorded</li>'}</ul></div>{wording}{prop}{metrics}")
        return html(request, layout(ui, c, f"Experiment {eid}", body, "exp"))

    async def prop_list(request):
        c = ui.conn()
        store = AskStore(c)
        rows = c.execute("SELECT * FROM proposals ORDER BY created_at DESC LIMIT 100").fetchall()
        out = []
        for p in rows:
            wait = WAITING_FOR.get(p["status"]) if p["status"] not in TERMINAL else None
            ask = store.active(p["proposal_id"])
            extra = ""
            if p["status"] == "PR_RAISED":
                pr = c.execute("SELECT pr_url FROM pull_requests WHERE job_id=? ORDER BY rowid DESC LIMIT 1", (f"job_{p['proposal_id']}",)).fetchone()
                extra = f" <a href='{_esc(pr['pr_url'])}' target=_blank rel=noopener>open on GitHub</a>" if pr and pr["pr_url"] and str(pr["pr_url"]).startswith("https://") else ""
            if ask and ask["status"] == "open":
                extra += f" <a class=btn href='/asks/{ask['id']}'>answer</a>"
            if p["status"] == "CLEANUP_FAILED":
                why = c.execute("SELECT payload_json FROM audit_events WHERE proposal_id=? AND event_type='NOTICE' ORDER BY event_id DESC LIMIT 1",
                                (p["proposal_id"],)).fetchone()
                reason = (json.loads(why["payload_json"]).get("title") if why else None) or "the cleanup stopped"
                extra += (f"<div class=warnbox>{_esc(reason)}. Fix the cause (for the target repository: a committed cleanup.yaml with a test command), then retry. "
                          f"Nothing is retried automatically.</div>"
                          f"<form method=post action='/proposals/{_esc(p['proposal_id'])}/retry-cleanup'>"
                          f"<input type=hidden name=csrf_token value='{_esc(ui.csrf)}'><button class=sec type=submit>Retry cleanup</button></form>")
            if p["status"] == "APPROVED" and (runner_loop.get_status(c).get("mode") or ui.mode) == "dry_run":
                wait = "nothing: dry run records the preview and writes nothing"
            out.append(f"<div class=card><div class=row><strong>{_esc(p['feature_name'])}</strong> {_pill(p['verdict'])} {_pill(p['status'])} "
                       f"<span class=mut>{_esc(p['proposal_id'])} &middot; experiment {p['experiment_id']} &middot; created {when(p['created_at'])}</span></div>"
                       f"{strip(p['status'])}<p>{('Waiting for ' + _esc(wait)) if wait else 'Finished.'}{extra} &middot; <a href='/trace?proposal={_esc(p['proposal_id'])}'>trace</a></p></div>")
        return html(request, layout(ui, c, "Proposals", "<h1>Proposals</h1>" + ("".join(out) or "<p class=mut>None yet.</p>"), "prop"))

    async def trace(request):
        c = ui.conn()
        q = request.query_params
        rows = trace_rows(c, proposal=q.get("proposal") or None, actor=q.get("actor") or None, reads=q.get("reads") == "1")
        v = audit.verify(c)
        chain = _pill("audit chain: OK", "good") if v.ok else _pill("audit chain: BROKEN", "bad")
        opts = "".join(f"<option value='{a}' {'selected' if q.get('actor') == a else ''}>{a or 'any actor'}</option>" for a in ("", "monitor", "graph", "gateway", "human", "runner"))
        f = (f"<form method=get class=row><input type=text name=proposal placeholder='proposal id' value='{_esc(q.get('proposal') or '')}' style='width:200px'>"
             f"<select name=actor style='width:160px'>{opts}</select><label style='margin:0;font-weight:400'><input style='width:auto' type=checkbox name=reads value=1 {'checked' if q.get('reads') == '1' else ''}> include reads</label>"
             "<button class=sec type=submit style='margin:0'>Filter</button></form>")
        return html(request, layout(ui, c, "Trace", f"<h1>Trace</h1><p>{chain}</p>{f}{trace_table(rows)}", "trace"))

    async def version(request):
        c = ui.conn()
        last = c.execute("SELECT COALESCE(MAX(event_id),0) FROM audit_events").fetchone()[0]
        opens = ",".join(str(a["id"]) for a in AskStore(c).open_asks())
        return JSONResponse({"v": f"{last}:{opens}:{int(ui.kill_switch.exists())}"}, headers={"Cache-Control": "no-store"})

    # ---- login (only when GitHub login is on)
    def _login_page(message: str = "", status: int = 200) -> HTMLResponse:
        body = ("<h1>Experiment Guardian</h1>" + (f"<div class=card>{_esc(message)}</div>" if message else "")
                + "<div class=card><p>Sign in with GitHub. Only an owner or admin of the target repository gets in.</p>"
                  "<a class=btn href=/auth/start>Sign in with GitHub</a></div>")
        return html(None, layout(ui, ui.conn(), "Sign in", body, "", poll=False), status)

    async def login(request):
        return _login_page()

    async def auth_start(request):
        if ui.auth is None:
            return RedirectResponse("/", status_code=303)
        url, state = ui.auth.start()
        r = RedirectResponse(url, status_code=303)
        r.set_cookie(authmod.STATE_COOKIE, state, httponly=True, samesite="lax", secure=ui.auth.cfg.secure_cookies, max_age=authmod.STATE_TTL, path="/")
        return r

    async def auth_callback(request):
        if ui.auth is None:
            return RedirectResponse("/", status_code=303)
        q, c = request.query_params, ui.conn()
        try:
            login_name = ui.auth.finish(q.get("code"), q.get("state"), request.cookies.get(authmod.STATE_COOKIE))
        except authmod.NotAuthorised as e:
            audit.append(c, "AUTH_DENIED", "github:" + str(e), payload={"repo": ui.auth.cfg.repo})
            r = html(None, layout(ui, c, "Not authorised", "<h1>Not authorised</h1><p>This account is not an owner or admin of the target repository.</p>", "", poll=False), 403)
            r.delete_cookie(authmod.STATE_COOKIE, path="/")
            return r
        except authmod.AuthError as e:
            return _login_page(str(e), 400)
        audit.append(c, "AUTH_LOGIN", "human:" + login_name, payload={"repo": ui.auth.cfg.repo})
        r = RedirectResponse("/", status_code=303)
        r.set_cookie(authmod.SESSION_COOKIE, ui.auth.make_session(login_name), httponly=True, samesite="lax",
                     secure=ui.auth.cfg.secure_cookies, max_age=ui.auth.cfg.ttl_minutes * 60, path="/")
        r.delete_cookie(authmod.STATE_COOKIE, path="/")
        return r

    async def logout(request):
        g = await _guard(request)
        if isinstance(g, Response):
            return g
        audit.append(ui.conn(), "AUTH_LOGOUT", "human:" + g[1], payload={})
        r = RedirectResponse("/login", status_code=303)
        r.delete_cookie(authmod.SESSION_COOKIE, path="/")
        return r

    from starlette.middleware import Middleware
    from starlette.middleware.base import BaseHTTPMiddleware

    class LoginGate(BaseHTTPMiddleware):
        """Login on: nothing but the login routes is reachable without a verified session."""

        async def dispatch(self, request, call_next):
            if ui.auth is None or request.url.path in PUBLIC:
                return await call_next(request)
            user = ui.auth.user_of(request.cookies.get(authmod.SESSION_COOKIE))
            if not user:
                if request.method == "GET" and not request.url.path.startswith("/api/"):
                    return RedirectResponse("/login", status_code=303)
                return Response("login required", status_code=401)
            request.state.user = user
            token = _USER.set(user)
            try:
                return await call_next(request)
            finally:
                _USER.reset(token)

    return Starlette(middleware=[Middleware(LoginGate)], routes=[
        Route("/login", login), Route("/auth/start", auth_start), Route("/auth/callback", auth_callback),
        Route("/logout", logout, methods=["POST"]),
        Route("/", home), Route("/asks/{ask_id:int}", ask_page), Route("/asks/{ask_id:int}/answer", ask_answer, methods=["POST"]),
        Route("/killswitch/{state}", kill, methods=["POST"]), Route("/proposals/{pid}/retry-cleanup", retry_cleanup, methods=["POST"]), Route("/experiments", exp_list), Route("/experiments/{eid:int}", exp_detail),
        Route("/proposals", prop_list), Route("/trace", trace), Route("/api/version", version)])
