"""One-way outbound notices (K1).

The system asks a person at every gate and waits. Nothing tells them an ask is open unless they are
watching the web UI, so this package carries a message *out* - and only out. There is no inbound
route: Slack cannot approve, reject or defer anything, which is why "nothing is ever auto-approved"
stays true by construction rather than by a check.

Two rules shape it:

* **A notice is queued, never sent inline.** `outbox.Outbox` writes a row; the runner drains it.
  A Slack outage, a revoked token or a 429 retries with backoff and is audited, and no graph ever
  sees the failure. Notifying is not part of doing the work.
* **No secrets and no authority in a message.** The text is scrubbed by the gateway redactor before
  it is stored, and the formatter never includes a token, a hash, a typed phrase or a diff. The link
  is plain; the web UI's login, CSRF and Host checks still decide who may answer.
"""
from .outbox import KINDS, Outbox, PermanentError, SendError, Sent
from .slack import RecordingSink, SlackSink, alert_text, ask_text, reminder_text, withdrawn_text

__all__ = ["KINDS", "Outbox", "PermanentError", "RecordingSink", "SendError", "Sent", "SlackSink",
           "alert_text", "ask_text", "reminder_text", "withdrawn_text"]
