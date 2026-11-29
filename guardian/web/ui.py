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
from .. import cleanup_lane
from ..runner.nextstep import NEXT_STEP, TERMINAL, WAITING_FOR
from ..store import audit, db
from . import auth as authmod
from .channel import DIFF_LINES, FOOTER, _diff_html, _esc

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
CSS = """
:root{color-scheme:light;--bg:#f5f6f8;--surface:#fff;--surface2:#f0f2f5;--fg:#161a20;--mut:#5f6878;--line:#e3e6eb;--line2:#d2d6dd;
--accent:#3451d1;--accent-fg:#fff;--accent-bg:#eaeefc;--ok:#18794e;--ok-bg:#e4f4eb;--warn:#9a4d00;--warn-bg:#fff1dd;--bad:#c4282f;--bad-bg:#fdeceb;
--info:#1d5c96;--info-bg:#e6f0fa;--on-solid:#fff;--shadow:0 1px 2px rgba(16,24,40,.05),0 1px 3px rgba(16,24,40,.07);--r:10px;
--mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
@media(prefers-color-scheme:dark){:root{color-scheme:dark;--bg:#0e1014;--surface:#161920;--surface2:#1d212a;--fg:#e7e9ee;--mut:#98a1b0;--line:#272c36;--line2:#363c48;
--accent:#8197ff;--accent-fg:#0e1014;--accent-bg:rgba(129,151,255,.14);--ok:#4ccb8f;--ok-bg:rgba(76,203,143,.13);--warn:#f2a640;--warn-bg:rgba(242,166,64,.13);
--bad:#ff7070;--bad-bg:rgba(255,112,112,.13);--info:#6db3ff;--info-bg:rgba(109,179,255,.13);--on-solid:#0e1014;--shadow:0 1px 2px rgba(0,0,0,.45)}}
*{box-sizing:border-box}html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--fg);font:14.5px/1.55 ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px;border-radius:4px}
main{max-width:1120px;margin:0 auto;padding:28px 20px 64px}
h1{font-size:22px;line-height:1.3;margin:0;letter-spacing:-.01em}h2{font-size:15px;margin:0}h3{font-size:15.5px;margin:0;line-height:1.35}
p{margin:8px 0}.mut{color:var(--mut)}.sub{color:var(--mut);font-size:13px;margin:6px 0 0}
code{font:12.5px var(--mono);background:var(--surface2);border:1px solid var(--line);border-radius:5px;padding:1px 6px;overflow-wrap:anywhere}
ul,ol{margin:8px 0;padding-left:20px}li{margin:3px 0}
/* mode bar + top bar */
.banner{display:inline-flex;align-items:center;gap:7px;padding:2px 10px;border-radius:999px;font-size:11.5px;font-weight:700;letter-spacing:.05em;white-space:nowrap}
.banner .long{font-weight:500;letter-spacing:0;text-transform:none}
.banner::before{content:"";width:7px;height:7px;border-radius:50%;background:currentColor;flex:none}
.dry{background:var(--info-bg);color:var(--info)}.live{background:var(--bad-bg);color:var(--bad)}.live::before{animation:pulse 1.6s ease-in-out infinite}
@media(max-width:1000px){.banner .long{display:none}}
@keyframes pulse{50%{opacity:.25}}@media(prefers-reduced-motion:reduce){.live::before{animation:none}}
.top{position:sticky;top:0;z-index:10;background:color-mix(in srgb,var(--surface) 88%,transparent);backdrop-filter:blur(8px);border-bottom:1px solid var(--line)}
.bar{max-width:1120px;margin:0 auto;padding:0 20px;display:flex;align-items:center;gap:24px;min-height:56px}
.brand{display:flex;align-items:center;gap:9px;color:var(--fg);font-weight:700;font-size:15px;white-space:nowrap}.brand:hover{text-decoration:none}
.brand svg{color:var(--accent)}
nav{display:flex;gap:2px;align-self:stretch;overflow-x:auto;scrollbar-width:none}nav::-webkit-scrollbar{display:none}
nav a{display:flex;align-items:center;gap:7px;padding:0 12px;color:var(--mut);font-weight:600;font-size:14px;border-bottom:2px solid transparent;white-space:nowrap}
nav a:hover{color:var(--fg);text-decoration:none}nav a.on{color:var(--fg);border-bottom-color:var(--accent)}
.count{min-width:20px;height:20px;padding:0 6px;border-radius:10px;background:var(--bad);color:#fff;font-size:11.5px;display:inline-flex;align-items:center;justify-content:center}
.who{margin-left:auto;display:flex;align-items:center;gap:10px;font-size:13px;white-space:nowrap}
.avatar{width:26px;height:26px;border-radius:50%;background:var(--accent-bg);color:var(--accent);display:inline-flex;align-items:center;justify-content:center;font-weight:700;font-size:12px}
/* alerts */
.red{display:flex;gap:10px;align-items:flex-start;background:var(--bad-bg);color:var(--bad);border:1px solid color-mix(in srgb,var(--bad) 35%,transparent);padding:12px 14px;margin-bottom:14px;border-radius:var(--r)}
.red strong{color:var(--bad)}
.warnbox{background:var(--warn-bg);border:1px solid color-mix(in srgb,var(--warn) 35%,transparent);color:var(--warn);padding:12px 14px;border-radius:8px;margin:12px 0}
.flash{background:var(--ok-bg);border:1px solid color-mix(in srgb,var(--ok) 35%,transparent);color:var(--ok);padding:12px 14px;border-radius:var(--r);margin-bottom:16px;font-weight:600}
.callout{display:flex;gap:10px;align-items:flex-start;padding:10px 12px;border-radius:8px;margin:14px 0 0;font-size:13.5px}
.callout.danger{background:var(--bad-bg)}.callout.calm{background:var(--surface2)}
.irr{color:var(--bad);font-weight:600}.rev{color:var(--mut)}
/* surfaces */
.card{background:var(--surface);border:1px solid var(--line);border-radius:var(--r);padding:18px 20px;margin-bottom:16px;box-shadow:var(--shadow)}
.card.flush{padding:0;overflow:hidden}.card-title{display:flex;align-items:center;gap:10px;font-weight:700;margin:0 0 10px}
.page-head{display:flex;align-items:flex-end;justify-content:space-between;gap:16px;flex-wrap:wrap;margin:0 0 22px}
.section-head{display:flex;align-items:center;justify-content:space-between;gap:12px;margin:30px 0 12px}
.section-head h2{font-size:13px;text-transform:uppercase;letter-spacing:.07em;color:var(--mut)}
.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:16px}.grid2 .card{margin:0}
.back{display:inline-flex;align-items:center;gap:6px;font-size:13px;color:var(--mut);margin-bottom:14px}.back:hover{color:var(--fg)}
.empty{text-align:center;padding:36px 20px}.empty .ico{width:44px;height:44px;border-radius:50%;background:var(--ok-bg);color:var(--ok);display:inline-flex;align-items:center;justify-content:center;margin-bottom:10px}
/* pills + chips */
.pill{display:inline-flex;align-items:center;gap:5px;padding:1px 9px;border-radius:999px;background:var(--surface2);border:1px solid var(--line);color:var(--mut);font-size:11.5px;font-weight:600;letter-spacing:.02em;white-space:nowrap;line-height:1.7}
.pill.good{background:var(--ok-bg);border-color:transparent;color:var(--ok)}.pill.bad{background:var(--bad-bg);border-color:transparent;color:var(--bad)}
.pill.warn{background:var(--warn-bg);border-color:transparent;color:var(--warn)}.pill.info{background:var(--info-bg);border-color:transparent;color:var(--info)}
.pill.accent{background:var(--accent-bg);border-color:transparent;color:var(--accent)}.pill.dot::before{content:"";width:6px;height:6px;border-radius:50%;background:currentColor}
.tags{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
/* ask cards */
.asks{display:grid;gap:12px}
.ask{position:relative;display:flex;align-items:center;gap:20px;background:var(--surface);border:1px solid var(--line);border-radius:var(--r);padding:16px 20px 16px 24px;box-shadow:var(--shadow);overflow:hidden;transition:border-color .15s,box-shadow .15s}
.ask:hover{border-color:var(--line2);box-shadow:0 4px 14px rgba(16,24,40,.08)}
.ask::before{content:"";position:absolute;left:0;top:0;bottom:0;width:4px;background:var(--ok)}.ask.k-rollback::before{background:var(--bad)}
.ask-main{flex:1;min-width:0}.ask h3{margin:8px 0 4px;display:flex;flex-wrap:wrap;align-items:center;gap:8px}
.ask .meta{margin:0;font-size:13px;color:var(--mut)}.ask .btn{flex:none}
.new{color:var(--accent);font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.07em}
/* key/value + stats */
.kv{display:grid;grid-template-columns:max-content 1fr;gap:6px 18px;margin:4px 0 12px;font-size:13.5px}.kv dt{color:var(--mut)}.kv dd{margin:0;min-width:0;overflow-wrap:anywhere}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:10px;margin:4px 0 14px}
.stat{background:var(--surface2);border-radius:8px;padding:10px 12px}.stat .k{font-size:11.5px;color:var(--mut);text-transform:uppercase;letter-spacing:.06em;margin-bottom:4px}
.stat .v{font-weight:600;font-size:14px}
/* plan steps */
.steps{list-style:none;padding:0;margin:4px 0 0;counter-reset:s}
.steps li{counter-increment:s;display:flex;gap:12px;align-items:flex-start;padding:10px 0;border-top:1px solid var(--line)}.steps li:first-child{border-top:0}
.steps li::before{content:counter(s);flex:none;width:24px;height:24px;border-radius:50%;background:var(--surface2);border:1px solid var(--line);font-size:12px;font-weight:700;display:flex;align-items:center;justify-content:center}
.steps .txt{flex:1}.steps .tags{margin-top:6px}
/* stepper */
.strip{display:flex;flex-wrap:wrap;gap:4px 0;margin:12px 0 4px}
.strip span{position:relative;font-size:11.5px;padding:3px 10px;margin-right:14px;border-radius:999px;border:1px solid var(--line);color:var(--mut);background:var(--surface);white-space:nowrap}
.strip span:not(:last-child)::after{content:"";position:absolute;right:-15px;top:50%;width:14px;height:1px;background:var(--line2)}
.strip span.done{color:var(--ok);border-color:transparent;background:var(--ok-bg)}.strip span.done::before{content:"\\2713  "}
.strip span.here{background:var(--accent);color:var(--accent-fg);border-color:var(--accent);font-weight:700}
.strip span.here.off{background:var(--surface2);color:var(--fg);border-color:var(--line2)}
.card.needs{border-left:4px solid var(--warn)}.prop-head{display:flex;align-items:flex-start;gap:12px;flex-wrap:wrap}.prop-head .tags{margin-left:auto}
.prop-foot{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:12px 0 0;padding-top:12px;border-top:1px solid var(--line);font-size:13.5px}
.prop-foot .grow{flex:1;min-width:200px}
/* tables */
.tablewrap{overflow-x:auto}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:9px 14px;border-bottom:1px solid var(--line);vertical-align:top}
th{position:sticky;top:0;background:var(--surface2);color:var(--mut);font-weight:600;font-size:11.5px;text-transform:uppercase;letter-spacing:.05em;white-space:nowrap}
tr:last-child td{border-bottom:0}tbody tr:hover td,table tr:hover td{background:color-mix(in srgb,var(--surface2) 60%,transparent)}
td.nw{white-space:nowrap}td.mono,.mono{font-family:var(--mono);font-size:12px}td.when .mut{display:block;font-size:12px}
.ev{font-weight:600}.evd{color:var(--mut);overflow-wrap:anywhere}
.act{display:inline-block;padding:0 7px;border-radius:5px;font-size:11.5px;font-weight:600;background:var(--surface2);color:var(--mut);white-space:nowrap}
.act.human{background:var(--accent-bg);color:var(--accent)}.act.runner{background:var(--info-bg);color:var(--info)}.act.gateway{background:var(--warn-bg);color:var(--warn)}
.act.monitor{background:var(--ok-bg);color:var(--ok)}
.toolbar{display:flex;gap:10px;flex-wrap:wrap;align-items:center;padding:14px 16px;border-bottom:1px solid var(--line)}
.toolbar input[type=text]{width:220px}.toolbar select{width:160px}
/* forms */
label{display:block;margin:14px 0 6px;font-weight:600;font-size:13px}
input,select,textarea{width:100%;padding:9px 11px;background:var(--surface);color:var(--fg);border:1px solid var(--line2);border-radius:8px;font:inherit}
input:focus,select:focus,textarea:focus{outline:none;border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-bg)}
input[type=checkbox]{width:auto;accent-color:var(--accent)}
.check{display:flex;gap:8px;align-items:center;font-weight:400;margin:0}
button,.btn{display:inline-flex;align-items:center;justify-content:center;gap:7px;padding:9px 16px;border:1px solid var(--accent);border-radius:8px;background:var(--accent);color:var(--accent-fg);font:inherit;font-size:14px;font-weight:600;cursor:pointer;text-decoration:none;white-space:nowrap;transition:filter .15s,background .15s}
button:hover,.btn:hover{filter:brightness(1.08);text-decoration:none}
button.sec,.btn.sec{background:var(--surface);color:var(--fg);border-color:var(--line2)}button.sec:hover,.btn.sec:hover{background:var(--surface2);filter:none}
button.rej{background:var(--surface);color:var(--bad);border-color:color-mix(in srgb,var(--bad) 55%,transparent)}button.rej:hover{background:var(--bad-bg);filter:none}
button.danger{background:var(--bad);border-color:var(--bad);color:var(--on-solid)}
button.approve{background:var(--ok);border-color:var(--ok);color:var(--on-solid)}
.btn.sm,button.sm{padding:5px 11px;font-size:13px}
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:center}.actions{margin-top:18px}
.foot{color:var(--mut);font-size:12px;margin-top:12px}.foot.err,.err{color:var(--bad)}
/* diff + json */
pre{overflow-x:auto;background:var(--surface2);border:1px solid var(--line);border-radius:8px;padding:12px;font:12px/1.5 var(--mono);margin:8px 0 0}
pre span{display:block;white-space:pre}.add{color:var(--ok);background:var(--ok-bg)}.del{color:var(--bad);background:var(--bad-bg)}.ctx{color:var(--mut)}
details summary{cursor:pointer;font-weight:700;list-style:none;display:flex;align-items:center;gap:8px}details summary::-webkit-details-marker{display:none}
details summary::before{content:"\\25B8";color:var(--mut);transition:transform .15s}details[open] summary::before{transform:rotate(90deg)}
/* login */
.login{max-width:420px;margin:8vh auto 0;text-align:center}.login .card{padding:28px}.login .brandmark{color:var(--accent);margin-bottom:10px}
@media(max-width:720px){main{padding:20px 16px 48px}.bar{padding:0 16px;gap:12px;flex-wrap:wrap;min-height:0;padding-top:10px}
nav{order:3;width:100%;margin:0 -12px}nav a{padding:10px 12px}.who .name{display:none}
.ask{flex-direction:column;align-items:stretch;gap:12px}.ask .btn{width:100%}h1{font-size:20px}
.toolbar input[type=text],.toolbar select{width:100%}.kv{grid-template-columns:1fr}.kv dt{margin-top:6px}}
"""
ICON_SHIELD = ("<svg width=22 height=22 viewBox='0 0 24 24' fill=none stroke=currentColor stroke-width=2 stroke-linecap=round stroke-linejoin=round aria-hidden=true>"
               "<path d='M12 3l8 3v6c0 4.5-3.4 8.3-8 9-4.6-.7-8-4.5-8-9V6z'/><path d='M8.5 12l2.5 2.5 4.5-5'/></svg>")
ICON_ALERT = ("<svg width=18 height=18 viewBox='0 0 24 24' fill=none stroke=currentColor stroke-width=2 stroke-linecap=round stroke-linejoin=round aria-hidden=true style='flex:none;margin-top:2px'>"
              "<path d='M12 9v4M12 17h.01'/><path d='M10.3 3.9L1.8 18a2 2 0 001.7 3h17a2 2 0 001.7-3L13.7 3.9a2 2 0 00-3.4 0z'/></svg>")
ICON_CHECK = ("<svg width=22 height=22 viewBox='0 0 24 24' fill=none stroke=currentColor stroke-width=2.5 stroke-linecap=round stroke-linejoin=round aria-hidden=true>"
              "<path d='M5 12.5l4.5 4.5L19 7.5'/></svg>")
BAD_VERDICTS = ("HARMFUL_VARIANT", "SEVERE_HARM", "SYSTEMIC_FAILURE")
ASK_STATES = ("PENDING_APPROVAL", "CLEANUP_OFFERED", "PR_PENDING_APPROVAL", "PR_MERGED")


def verdict_kind(v: str | None) -> str:
    v = v or ""
    return "bad" if v in BAD_VERDICTS else "good" if v.startswith("WINNER") else "warn" if v == "DATA_UNTRUSTED" else ""


def status_kind(s: str | None) -> str:
    s = s or ""
    return ("warn" if s in ASK_STATES else "bad" if s.endswith("FAILED") else "good" if s in ("FLAG_DELETED", "VERIFIED")
            else "" if s in TERMINAL else "info")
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


def _error_when(st: dict) -> str:
    """`<age> in <where>: ` for the red line. A status row written before this field existed has no
    time to show, and inventing one ("never") would be worse than saying nothing.

    `last_error_time`, not `last_error_at`: that spelling is a Flagsmith payload key, and
    `test_mapping_locality` reserves it so only `guardian/mapping.py` parses payloads (same reason
    `notify/outbox.py` spells it this way).
    """
    at, where = st.get("last_error_time"), st.get("last_error_where")
    parts = [_ago(at)] if at else []
    if where:
        parts.append(f"in {_esc(where)}")
    return " ".join(parts) + ": " if parts else ""


def _cycle_line(st: dict) -> str:
    """What the last cycle actually did. An all-zero cycle is ambiguous on its own - discovery may have
    failed, or every environment may be filtered out by `allowed_environments` - and silence there is
    what let a monitor that was looking at nothing pass for a monitor with nothing to report."""
    t = st.get("last_totals")
    if not isinstance(t, dict) or not st.get("last_cycle"):
        return ""
    looked_at = sum(int(t.get(k) or 0) for k in ("evaluated", "unchanged", "no_decision", "skipped"))
    if int(t.get("errors") or 0):
        return (f"<p class='foot err'>last cycle: {int(t['errors'])} error(s), "
                f"{looked_at} experiment(s) reached</p>")
    if not looked_at:
        return ("<p class='foot err'>last cycle found no experiments to monitor - check that "
                "<code>allowed_environments</code> in policy.yaml names an environment in this project</p>")
    return f"<p class=mut style='font-size:12.5px'>last cycle: {looked_at} experiment(s)</p>"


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
    banner = ('<span class="banner live" title="LIVE: approvals write to the real service">LIVE<span class=long> &mdash; approvals write to the real service</span></span>'
              if live else '<span class="banner dry" title="DRY RUN: nothing can be written">DRY RUN<span class=long> &mdash; nothing can be written</span></span>')
    notes = ""
    if ui.preflight is not None and not ui.preflight.ok:
        notes += f'<div class="red">{ICON_ALERT}<div><strong>Not running.</strong> ' + "; ".join(_esc(c.detail) for c in ui.preflight.failures) + "</div></div>"
    if st.get("state") == "blocked":
        notes += f'<div class="red">{ICON_ALERT}<div><strong>Runner blocked:</strong> ' + _esc(st.get("message")) + "</div></div>"
    if ui.kill_switch.exists():
        notes += (f'<div class="red">{ICON_ALERT}<div><strong>Kill switch is ON.</strong> The gateway refuses every write and the runner '
                  'drives nothing.</div></div>')
    who = _USER.get()
    signed_out = ui.auth is not None and not who          # the login pages: no navigation into a site you cannot reach yet
    nav, right = "", ""
    if not signed_out:
        try:
            waiting = len(AskStore(conn).open_asks())
        except Exception:                                  # a badge is never worth a broken page
            waiting = 0
        badge = {"home": f" <span class=count title='{waiting} waiting for you'>{waiting}</span>" if waiting else ""}
        nav = "<nav aria-label=Main>" + "".join(
            f'<a href="{h}" class="{"on" if k == active else ""}"' + (' aria-current=page' if k == active else "") + f'>{t}{badge.get(k, "")}</a>'
            for k, h, t in (("home", "/", "Home"), ("exp", "/experiments", "Experiments"), ("prop", "/proposals", "Proposals"),
                            ("trace", "/trace", "Trace"))) + "</nav>"
    if ui.auth is not None and who:
        right = (f"<span class=avatar aria-hidden=true>{_esc(who[:1].upper())}</span>"
                 f"<span class='mut name'>signed in as <strong style='color:var(--fg)'>{_esc(who)}</strong></span>"
                 f"<form method=post action=/logout style='margin:0'><input type=hidden name=csrf_token value='{_esc(ui.csrf)}'>"
                 "<button class='sec sm' type=submit>Log out</button></form>")
    top = (f"<header class=top><div class=bar><a class=brand href=/>{ICON_SHIELD}<span>Experiment Guardian</span></a>{nav}"
           f"<div class=who>{banner}{right}</div></div></header>")
    return ("<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>{_esc(title)} - Experiment Guardian</title><style>{CSS}</style></head><body>{top}<main>"
            f"{notes}{body}</main>" + (f"<script>{POLL_JS}</script>" if poll else "") + "</body></html>")


def _pill(text: str, kind: str = "") -> str:
    return f'<span class="pill {kind}">{_esc(text)}</span>'


def _fresh(iso, minutes: int = 10) -> bool:
    d = _parse(iso)
    return d is not None and (time.time() - d.timestamp()) < minutes * 60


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
    kind = a["kind"]
    new = "<span class=new>&bull; new</span>" if _fresh(a["created_at"]) else ""
    return (f'<article class="ask k-{_esc(kind)}"><div class=ask-main>'
            f'<div class=tags>{_pill("Gate " + a["gate"], "accent")}{_pill(kind, "bad" if kind == "rollback" else "good")}'
            f'<span class=mut style="font-size:12.5px">waiting {_ago(a["created_at"])[:-4] or "0s"}</span>{new}</div>'
            f'<h3>{_esc(req["headline"])} <code>{_esc(req["feature_name"])}</code></h3>'
            f'<p class=meta>{_esc(req["mode"])} &middot; experiment {_esc(req["experiment_id"])} &middot; proposal <span class=mono>{_esc(a["proposal_id"])}</span></p>'
            + (f'<p class="foot err">{_esc(a["note"])}</p>' if a["note"] else "")
            + f'</div><a class=btn href="/asks/{a["id"]}">Review and decide &rarr;</a></article>')


def ask_card(ui: Ui, a, error: str = "", flash: str = "") -> str:
    req = json.loads(a["payload_json"])
    gate = req["gate"]
    steps = []
    for s in req["steps"]:
        tag = _pill("reversible") if s["reversible"] else '<span class="pill bad irr">IRREVERSIBLE</span>'
        sim = (" " + _pill("simulated", "info") + " <em class=mut style='font-size:12.5px'>simulated (dummy experiment, no Flagsmith call)</em>"
               if s.get("simulated") else "")
        steps.append(f"<li><div class=txt>{_esc(s['text'])}<div class=tags>{tag}{sim}</div></div></li>")
    ev = "".join(f"<li>{_esc(x)}</li>" for x in req["evidence_lines"] if str(x).strip())
    status = ""
    if a["status"] == "answered":
        d = json.loads(a["answer_json"])
        status = (f'<div class="card" style="border-left:4px solid var(--ok)">Answered: <strong>{_esc(d["decision"])}</strong> by {_esc(a["answered_by"])} '
                  f'{_ago(a["answered_at"])}. The runner takes it from here.</div>')
    elif a["status"] == "withdrawn":
        status = f'<div class="warnbox">This question was withdrawn: {_esc(a["note"])}. A new one appears on the home page if it still applies.</div>'
    kind = a["kind"]
    head = (f"<a class=back href=/>&larr; All waiting decisions</a><div class=page-head><div>"
            f"<div class=tags style='margin-bottom:10px'>{_pill('Gate ' + gate, 'accent')}{_pill(kind, 'bad' if kind == 'rollback' else 'good')}"
            f"{_pill('priority ' + str(req['priority']))}{_pill('mode ' + str(req['mode']), 'bad' if req['mode'] == 'live' else 'info')}</div>"
            f"<h1>{_esc(req['headline'])}</h1><p class=sub>Gate {_esc(gate)} &middot; {_esc(kind)} &middot; proposal "
            f"<span class=mono>{_esc(a['proposal_id'])}</span></p></div></div>")
    irr = (f'<div class="callout danger">{ICON_ALERT}<p class=irr style="margin:0">{_esc(IRREVERSIBLE.get(gate, ""))}</p></div>' if gate != "A2"
           else f'<div class="callout calm"><p class=mut style="margin:0">{_esc(IRREVERSIBLE["A2"])}</p></div>')
    what = (f"<div class=card><div class=card-title>Evidence</div><dl class=kv>"
            f"<dt>Experiment</dt><dd>{_esc(req['experiment_id'])} ({_esc(req['experiment_name'])})</dd>"
            f"<dt>Feature</dt><dd><code>{_esc(req['feature_name'])}</code></dd><dt>Environment</dt><dd>{_esc(req['environment_id'])}</dd></dl>"
            f"<ul>{ev}</ul>{irr}</div>")
    plan = f"<div class=card><div class=card-title>Plan &mdash; exactly what runs once you approve</div><ol class=steps>{''.join(steps)}</ol></div>"
    diff = ""
    if req.get("diff"):
        n = len(req["diff"].splitlines())
        diff = ("<div class=card><div class=card-title>Diff &mdash; exactly what the pull request will contain</div><pre>" + _diff_html(req["diff"])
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
                   '<label class=check style="margin-top:8px"><input type=checkbox name=ack value=1> '
                   "I have read this and approve anyway</label></div>")
        form = (f"<div class=card id=decide style='border-top:3px solid var(--accent)'><div class=card-title>Your decision</div>"
                f"<form method=post action=/asks/{a['id']}/answer data-ask=1>"
                f"<input type=hidden name=csrf_token value='{_esc(ui.csrf)}'>"
                f"<input type=hidden name=proposal_id value='{_esc(a['proposal_id'])}'><input type=hidden name=gate value='{_esc(gate)}'>"
                + (f"<div class=red>{ICON_ALERT}<p class='err' style='margin:0'>{_esc(error)}</p></div>" if error else "") + choose + typed + ack
                + "<label for=cm>Comment (optional)</label><textarea id=cm name=comment rows=2></textarea>"
                  "<div class='row actions'><button class=approve type=submit name=decision value=approve>Approve</button>"
                  "<button class=rej type=submit name=decision value=reject>Reject</button></div>"
                  f"<p class=foot>Answering as {_esc(current_approver())} &middot; plan {_esc(_short(a['plan_hash']))} &middot; "
                  f"evidence {_esc(_short(a['evidence_hash']))} &middot; {_esc(FOOTER.get(gate, ''))} "
                  "If the plan or the evidence changes, this approval is void and you are asked again.</p></form></div>")
    return layout(ui, ui.conn(), req["headline"], (f'<div class="flash">{_esc(flash)}</div>' if flash else "") + head + status + note + what + plan + diff + form, "home")


def strip(status: str) -> str:
    """The main path as a stepper: steps already passed are ticked, the current one is filled."""
    here = GROUP.get(status, status)
    keys = [k for k, _t in MAIN_PATH]
    at = keys.index(here) if here in keys else -1
    done_all = status == "FLAG_DELETED"
    out = "".join(f'<span class="{"done" if i < at or done_all else "here" if i == at else ""}"'
                  + (' aria-current=step' if i == at else "") + f'>{_esc(t)}</span>' for i, (k, t) in enumerate(MAIN_PATH))
    if (status in TERMINAL and status != "FLAG_DELETED") or (at < 0 and status not in TERMINAL):
        out += f'<span class="here off">{_esc(status)}</span>'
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
        return "<p class=mut style='padding:18px 20px;margin:0'>Nothing recorded yet.</p>"

    def what(s: str) -> str:
        head, _sp, rest = s.partition(" ")
        return f"<span class=ev>{_esc(head)}</span>" + (f" <span class=evd>{_esc(rest)}</span>" if rest else "")

    def outcome(o: str) -> str:
        if not o:
            return ""
        bad = o.startswith("FAILED") or "RECONCILE" in o or o in ("reject", "HARMFUL_VARIANT", "SEVERE_HARM", "SYSTEMIC_FAILURE")
        good = o in ("SUCCEEDED", "approve", "OK") or o.startswith("WINNER")
        return _pill(o, "bad" if bad else "good" if good else "")

    body = "".join(
        f"<tr><td class=nw><time datetime='{_esc(r['ts'])}' title='{_esc(r['ts'])}'>{_esc(_t(r['ts']))}</time></td>"
        f"<td class='mono nw'><a href='/trace?proposal={quote(str(r['proposal']))}'>{_esc(r['proposal'] or '')}</a></td>"
        f"<td><span class='act {_esc(r['actor'].split(':')[0])}'>{_esc(r['actor'])}</span></td><td>{what(r['what'])}</td><td>{_esc(r['step'])}</td>"
        f"<td>{outcome(r['outcome'])}</td>"
        f"<td>{_pill('SIMULATED', 'info') if r['sim'] == 'SIMULATED' else _esc(r['sim']) and '<span class=mut>' + _esc(r['sim']) + '</span>'}</td></tr>"
        for r in rows)
    return ("<div class=tablewrap><table><tr><th>when (newest first)</th><th>proposal</th><th>actor</th><th>what happened</th><th>step</th><th>outcome</th><th></th></tr>"
            + body + "</table></div>")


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
        state = st.get("state", "not started")
        runner = (f"<div class=card><div class=card-title>Runner {_pill(state, 'bad dot' if state in ('blocked', 'killed') else 'good dot')}</div>"
                  f"<div class=stats><div class=stat><div class=k>Last cycle</div><div class=v>{_esc(_ago(st.get('last_cycle')))}</div></div>"
                  f"<div class=stat><div class=k>Cycles</div><div class=v>{_esc(st.get('cycles', 0))}</div></div>"
                  f"<div class=stat><div class=k>Polls every</div><div class=v>{_esc(st.get('poll_interval', '?'))} s</div></div>"
                  f"<div class=stat><div class=k>Last tick</div><div class=v>{_esc(_ago(st.get('last_tick')))}</div></div></div>"
                  + _cycle_line(st)
                  # An error with no time on it reads as "this is happening now". It is often hours old,
                  # and the one question a person has in front of a red line is whether it is still true.
                  + (f"<p class='foot err'>{_error_when(st)}{_esc(st.get('last_error'))}</p>" if st.get("last_error") else "")
                  + "".join(f"<p class='mut' style='font-size:12.5px'><span class=mono>{_esc(e['at'][11:19])}</span> {_esc(e['where'])}: {_esc(e['error'])}</p>"
                            for e in (st.get("errors") or [])[-3:])
                  + notices_line(st) + "</div>")
        on = ui.kill_switch.exists()
        kill = (f"<div class=card{' style=border-color:var(--bad)' if on else ''}><div class=card-title>Kill switch "
                + _pill("ON" if on else "off", "bad dot" if on else "good dot") + "</div>"
                + f"<p class=mut style='font-size:13.5px'>Creates or removes <code>{_esc(ui.kill_switch)}</code>, which the gateway already honours. Both are audited.</p>"
                f"<form method=post action=/killswitch/{'off' if on else 'on'} style='margin-top:14px'><input type=hidden name=csrf_token value='{_esc(ui.csrf)}'>"
                f"<button class={'sec' if on else 'rej'} type=submit>{'Remove kill switch' if on else 'Turn kill switch ON'}</button></form></div>")
        if asks:
            head = (f"<div class=page-head><div><h1>{len(asks)} waiting for you</h1><p class=sub>Each one is a gate the runner will not pass "
                    "without a person.</p></div></div>"
                    "<section class=asks>" + "".join(ask_summary(a) for a in asks) + "</section>")
        else:
            head = (f"<div class='card empty'><div class=ico>{ICON_CHECK}</div><h1>Nothing is waiting for you</h1>"
                    "<p class=sub>The runner keeps watching. A new question appears here, and this page refreshes on its own.</p></div>")
        recent = trace_table(trace_rows(c, limit=10))
        return html(request, layout(ui, c, "Home", head
                                    + "<div class=section-head><h2>System</h2></div><div class=grid2>" + runner + kill + "</div>"
                                    + '<div class=section-head><h2>Latest activity</h2><a href="/trace">Full trace &rarr;</a></div>'
                                    + "<div class='card flush'>" + recent + "</div>", "home"))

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
            f"<tr><td class='mono nw'><a href='/experiments/{r['id']}'>{r['id']}</a></td><td><a href='/experiments/{r['id']}' style='color:var(--fg);font-weight:600'>{_esc(r['name'] or '')}</a></td>"
            f"<td>{_pill(r['verdict'], verdict_kind(r['verdict']))}</td>"
            f"<td>{_pill('trusted', 'good dot') if r['trusted'] else _pill('untrusted: ' + ', '.join(x.get('code', '?') for x in r['reasons'][:3]), 'bad')}</td>"
            f"<td>{_esc(r['primary'] or '')}</td><td class=when style='min-width:150px'>{when(r['as_of'])}</td>"
            f"<td>{('<a class=mono href=/trace?proposal=' + quote(str(r['proposal']['proposal_id'])) + '>' + _esc(r['proposal']['proposal_id']) + '</a><br>' + _pill(r['proposal']['status'], status_kind(r['proposal']['status']))) if r['proposal'] else '<span class=mut>&mdash;</span>'}</td></tr>"
            for r in rows)
        head = (f"<div class=page-head><div><h1>Experiments</h1><p class=sub>The latest evaluation of each experiment the runner watches"
                f"{' &middot; ' + str(len(rows)) + ' total' if rows else ''}.</p></div></div>")
        return html(request, layout(ui, c, "Experiments", head + (
            "<div class='card flush'><div class=tablewrap><table><tr><th>id</th><th>name</th><th>verdict</th><th>data</th><th>primary metric</th>"
            "<th>results as of</th><th>proposal</th></tr>" + body + "</table></div></div>"
            if rows else "<div class='card empty'><p class=mut>No experiment evaluated yet. The runner evaluates on its first cycle.</p></div>"), "exp"))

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
                wording = ("<div class=card><div class=card-title>Wording shown to you <span class=mut style='font-weight:400;font-size:13px'>"
                           "(a convenience; the reasons above are the truth)</span></div>"
                           f"<p style='font-weight:600'>{_esc(req['headline'])}</p><ul>{''.join('<li>' + _esc(x) + '</li>' for x in req['evidence_lines'] if str(x).strip())}</ul></div>")
        metrics = ""
        if r["snap"] and r["snap"].get("raw_ref") and Path(r["snap"]["raw_ref"]).exists():
            try:
                res = (json.loads(Path(r["snap"]["raw_ref"]).read_text(encoding="utf-8")) or {}).get("results")
                metrics = ("<details class=card><summary>Metric numbers (as stored) <span class=mut style='font-weight:400;font-size:13px'>raw JSON</span></summary><pre>"
                           + _esc(json.dumps(res, indent=1, default=str)[:6000]) + "</pre></details>")
            except (OSError, ValueError):
                pass
        prop = (f"<a class=mono href='/trace?proposal={_esc(r['proposal']['proposal_id'])}'>{_esc(r['proposal']['proposal_id'])}</a><br>"
                f"{_pill(r['proposal']['status'], status_kind(r['proposal']['status']))}" if r["proposal"] else "<span class=mut>No proposal.</span>")
        body = (f"<a class=back href=/experiments>&larr; All experiments</a>"
                f"<div class=page-head><div><h1>Experiment {r['id']} <span class=mut style='font-weight:500'>{_esc(r['name'] or '')}</span></h1>"
                f"<p class=sub>evaluated {when(r['evaluated'])} &middot; results as of {when(r['as_of'])}</p></div></div>"
                f"<div class=card><div class=card-title>Verdict (from stats.py)</div><div class=stats>"
                f"<div class=stat><div class=k>Verdict</div><div class=v>{_pill(r['verdict'], verdict_kind(r['verdict']))}</div></div>"
                f"<div class=stat><div class=k>Priority</div><div class=v>{_esc(r['priority'])}</div></div>"
                f"<div class=stat><div class=k>Data</div><div class=v>{_pill('trusted', 'good dot') if r['trusted'] else _pill('NOT trusted', 'bad dot')}</div></div>"
                f"<div class=stat><div class=k>Primary metric</div><div class=v>{_esc(r['primary'] or '-')}</div></div>"
                f"<div class=stat><div class=k>Proposal</div><div class=v style='font-size:13px'>{prop}</div></div></div>"
                f"<p class=mut style='margin-bottom:2px'>Deterministic reasons:</p><ul>{reasons or '<li class=mut>none recorded</li>'}</ul></div>{wording}{metrics}")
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
                extra = (f"<a class='btn sec sm' href='{_esc(pr['pr_url'])}' target=_blank rel=noopener>open on GitHub &nearr;</a>"
                         if pr and pr["pr_url"] and str(pr["pr_url"]).startswith("https://") else "")
            if ask and ask["status"] == "open":
                extra += f"<a class='btn sm' href='/asks/{ask['id']}'>answer &rarr;</a>"
            failed = ""
            if p["status"] == "CLEANUP_FAILED":
                why = c.execute("SELECT payload_json FROM audit_events WHERE proposal_id=? AND event_type='NOTICE' ORDER BY event_id DESC LIMIT 1",
                                (p["proposal_id"],)).fetchone()
                reason = (json.loads(why["payload_json"]).get("title") if why else None) or "the cleanup stopped"
                failed = (f"<div class=warnbox>{_esc(reason)}. Fix the cause (for the target repository: a committed cleanup.yaml with a test command), then retry. "
                          f"Nothing is retried automatically."
                          f"<form method=post action='/proposals/{_esc(p['proposal_id'])}/retry-cleanup' style='margin-top:10px'>"
                          f"<input type=hidden name=csrf_token value='{_esc(ui.csrf)}'><button class='sec sm' type=submit>Retry cleanup</button></form></div>")
            if p["status"] == "APPROVED" and (runner_loop.get_status(c).get("mode") or ui.mode) == "dry_run":
                wait = "nothing: dry run records the preview and writes nothing"
            if p["status"] == "CLEANUP_RUNNING":
                # Waiting for another cleanup's pull request to land is not "the runner editing in a
                # worktree", which is what the status alone says. `WAITING_FOR` is keyed by status and
                # cannot tell them apart, so the queue is read here - one indexed lookup per row.
                job = c.execute("SELECT repo FROM cleanup_jobs WHERE proposal_id=?", (p["proposal_id"],)).fetchone()
                held = cleanup_lane.holder(c, job["repo"], exclude_pid=p["proposal_id"]) if job else None
                if held:
                    pr = f"pull request #{held['pr_number']}" if held["pr_number"] else "A3 approval"
                    wait = (f"the cleanup of {held['feature_name']} to land ({pr}) — two cleanups branched from the "
                            "same commit are each verified without the other, so this one is rebuilt on the new base afterwards")
            needs_you = bool(ask and ask["status"] == "open")
            out.append(f"<div class='card{' needs' if needs_you else ''}'>"
                       f"<div class=prop-head><div><h3>{_esc(p['feature_name'])}</h3>"
                       f"<p class=sub style='margin-top:2px'><span class=mono>{_esc(p['proposal_id'])}</span> &middot; experiment "
                       f"<a href='/experiments/{p['experiment_id']}'>{p['experiment_id']}</a> &middot; created {when(p['created_at'])}</p></div>"
                       f"<div class=tags>{_pill(p['verdict'], verdict_kind(p['verdict']))}{_pill(p['status'], status_kind(p['status']))}</div></div>"
                       f"{strip(p['status'])}{failed}"
                       f"<div class=prop-foot><span class=grow>{('Waiting for <strong>' + _esc(wait) + '</strong>') if wait else '<span class=mut>Finished.</span>'}</span>"
                       f"{extra}<a class='btn sec sm' href='/trace?proposal={_esc(p['proposal_id'])}'>trace</a></div></div>")
        head = "<div class=page-head><div><h1>Proposals</h1><p class=sub>Every change the runner has proposed, and where it is on the path to done.</p></div></div>"
        return html(request, layout(ui, c, "Proposals", head + ("".join(out) or "<div class='card empty'><p class=mut>None yet.</p></div>"), "prop"))

    async def trace(request):
        c = ui.conn()
        q = request.query_params
        rows = trace_rows(c, proposal=q.get("proposal") or None, actor=q.get("actor") or None, reads=q.get("reads") == "1")
        v = audit.verify(c)
        chain = _pill("audit chain: OK", "good dot") if v.ok else _pill("audit chain: BROKEN", "bad dot")
        opts = "".join(f"<option value='{a}' {'selected' if q.get('actor') == a else ''}>{a or 'any actor'}</option>" for a in ("", "monitor", "graph", "gateway", "human", "runner"))
        filtered = bool(q.get("proposal") or q.get("actor") or q.get("reads") == "1")
        f = (f"<form method=get class=toolbar><input type=text name=proposal placeholder='proposal id' aria-label='proposal id' value='{_esc(q.get('proposal') or '')}'>"
             f"<select name=actor aria-label=actor>{opts}</select><label class=check><input type=checkbox name=reads value=1 {'checked' if q.get('reads') == '1' else ''}> include reads</label>"
             "<button class='sec sm' type=submit>Filter</button>" + ("<a href=/trace style='font-size:13px'>clear</a>" if filtered else "")
             + f"<span class=mut style='margin-left:auto;font-size:12.5px'>{len(rows)} rows</span></form>")
        head = (f"<div class=page-head><div><h1>Trace</h1><p class=sub>Everything the monitor, graphs, gateway, runner and people did, "
                f"newest first.</p></div><div>{chain}</div></div>")
        return html(request, layout(ui, c, "Trace", f"{head}<div class='card flush'>{f}{trace_table(rows)}</div>", "trace"))

    async def version(request):
        c = ui.conn()
        last = c.execute("SELECT COALESCE(MAX(event_id),0) FROM audit_events").fetchone()[0]
        opens = ",".join(str(a["id"]) for a in AskStore(c).open_asks())
        return JSONResponse({"v": f"{last}:{opens}:{int(ui.kill_switch.exists())}"}, headers={"Cache-Control": "no-store"})

    # ---- login (only when GitHub login is on)
    def _login_page(message: str = "", status: int = 200) -> HTMLResponse:
        body = (f"<div class=login><div class=card><div class=brandmark>{ICON_SHIELD}</div><h1>Experiment Guardian</h1>"
                + (f"<div class=red style='text-align:left;margin-top:14px'>{ICON_ALERT}<div>{_esc(message)}</div></div>" if message else "")
                + "<p class=sub style='margin:10px 0 20px'>Sign in with GitHub. Only an owner or admin of the target repository gets in.</p>"
                  "<a class=btn href=/auth/start style='width:100%'>Sign in with GitHub</a></div></div>")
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
            r = html(None, layout(ui, c, "Not authorised", "<div class=login><div class=card><h1>Not authorised</h1><p class=sub>This account is not an owner or admin "
                                  "of the target repository.</p><p><a class='btn sec' href=/login>Back to sign in</a></p></div></div>", "", poll=False), 403)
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
