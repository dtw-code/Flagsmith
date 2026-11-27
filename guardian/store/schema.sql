-- Guardian store (Phase 2 section 9). Plain SQLite: ports to sqflite unchanged.
-- No secrets are ever stored here: only hashes of tokens, redacted arguments, ids.

CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY, started_at TEXT NOT NULL, mode TEXT NOT NULL,
  policy_version INTEGER NOT NULL, policy_hash TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS proposals (
  proposal_id TEXT PRIMARY KEY, kind TEXT NOT NULL,                 -- ROLLOUT_WINNER | ROLLBACK
  experiment_id INTEGER NOT NULL, environment_id INTEGER NOT NULL,
  feature_id INTEGER NOT NULL, feature_name TEXT NOT NULL,
  verdict TEXT NOT NULL, priority TEXT NOT NULL,
  status TEXT NOT NULL,
  candidates_json TEXT, chosen_variation TEXT,
  from_state_json TEXT, to_state_json TEXT,
  plan_json TEXT, plan_hash TEXT, evidence_id TEXT, evidence_hash TEXT,
  dedupe_key TEXT UNIQUE, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, expires_at TEXT
);
CREATE INDEX IF NOT EXISTS proposals_exp ON proposals(experiment_id, status);

CREATE TABLE IF NOT EXISTS action_log (                              -- append-only
  action_id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL, proposal_id TEXT, step_no INTEGER,
  actor TEXT NOT NULL, tool TEXT NOT NULL, target TEXT,
  args_redacted_json TEXT, idempotency_key TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('PLANNED','STARTED','SUCCEEDED','FAILED','SKIPPED','COMPENSATED')),
  dry_run INTEGER NOT NULL, result_ref TEXT, error TEXT, duration_ms INTEGER
);
CREATE INDEX IF NOT EXISTS action_log_idem ON action_log(idempotency_key, status);
CREATE TRIGGER IF NOT EXISTS action_log_no_update BEFORE UPDATE ON action_log BEGIN SELECT RAISE(ABORT,'append-only'); END;
CREATE TRIGGER IF NOT EXISTS action_log_no_delete BEFORE DELETE ON action_log BEGIN SELECT RAISE(ABORT,'append-only'); END;

CREATE TABLE IF NOT EXISTS audit_events (                            -- append-only, hash chained
  event_id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,
  run_id TEXT, proposal_id TEXT, node TEXT, event_type TEXT NOT NULL,
  actor TEXT NOT NULL, payload_json TEXT, prev_hash TEXT, hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_proposal ON audit_events(proposal_id, event_id);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_events BEGIN SELECT RAISE(ABORT,'append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_events BEGIN SELECT RAISE(ABORT,'append-only'); END;

CREATE TABLE IF NOT EXISTS evidence_snapshots (
  evidence_id TEXT PRIMARY KEY, experiment_id INTEGER NOT NULL, fetched_at TEXT NOT NULL,
  results_as_of TEXT, evidence_hash TEXT NOT NULL, srm_warning INTEGER, raw_ref TEXT
);

CREATE TABLE IF NOT EXISTS evaluations (
  eval_id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, experiment_id INTEGER NOT NULL, evidence_id TEXT,
  verdict TEXT NOT NULL, priority TEXT NOT NULL, reasons_json TEXT NOT NULL, thresholds_json TEXT NOT NULL,
  policy_version INTEGER NOT NULL, consecutive_count INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL,
  prior_consecutive INTEGER NOT NULL DEFAULT 0, winner_seen INTEGER NOT NULL DEFAULT 0, policy_hash TEXT
);
CREATE INDEX IF NOT EXISTS evaluations_exp ON evaluations(experiment_id, eval_id);

CREATE TABLE IF NOT EXISTS approvals (
  approval_id INTEGER PRIMARY KEY AUTOINCREMENT, proposal_id TEXT NOT NULL, gate TEXT NOT NULL,
  decision TEXT NOT NULL, actor TEXT NOT NULL, comment TEXT, token_hash TEXT,
  issued_at TEXT, expires_at TEXT, typed_ok INTEGER
);

-- one row per (nonce, step): a nonce may be used once per step
CREATE TABLE IF NOT EXISTS token_uses (
  nonce TEXT NOT NULL, step_no INTEGER NOT NULL, proposal_id TEXT NOT NULL, used_at TEXT NOT NULL,
  PRIMARY KEY (nonce, step_no)
);

CREATE TABLE IF NOT EXISTS cleanup_jobs (
  job_id TEXT PRIMARY KEY, proposal_id TEXT NOT NULL, repo TEXT, base_sha TEXT, branch TEXT,
  worktree_path TEXT, retained_variation TEXT, status TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS code_references (
  job_id TEXT NOT NULL, source TEXT NOT NULL, path TEXT NOT NULL, line INTEGER, kind TEXT, snippet_hash TEXT
);
CREATE TABLE IF NOT EXISTS file_edits (
  job_id TEXT NOT NULL, path TEXT NOT NULL, diff_hash TEXT, lines_added INTEGER, lines_removed INTEGER
);
CREATE TABLE IF NOT EXISTS verification_runs (
  job_id TEXT NOT NULL, kind TEXT NOT NULL, command TEXT, exit_code INTEGER, output_ref TEXT, ts TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pull_requests (
  job_id TEXT NOT NULL, branch TEXT, head_sha TEXT, pr_number INTEGER, pr_url TEXT, status TEXT
);

-- Asks the web UI answers (plan: single-command pipeline). One OPEN ask per (proposal, gate), enforced by the index.
-- payload_json is exactly what the person is shown (the graph's ApprovalRequest): no secrets, never the token.
CREATE TABLE IF NOT EXISTS pending_asks (
  id INTEGER PRIMARY KEY AUTOINCREMENT, proposal_id TEXT NOT NULL, gate TEXT NOT NULL, kind TEXT NOT NULL,
  payload_json TEXT NOT NULL, plan_hash TEXT NOT NULL, evidence_hash TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('open','answered','withdrawn')),
  answer_json TEXT, answered_by TEXT, created_at TEXT NOT NULL, answered_at TEXT, consumed_at TEXT, note TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS pending_asks_one_open ON pending_asks(proposal_id, gate) WHERE status='open';
CREATE INDEX IF NOT EXISTS pending_asks_status ON pending_asks(status, id);

-- What the runner is doing, readable by the UI and by the next process after a crash.
CREATE TABLE IF NOT EXISTS runner_status (key TEXT PRIMARY KEY, value_json TEXT NOT NULL, updated_at TEXT NOT NULL);

-- Outbound one-way notices (K1). Slack is a NOTIFICATION path and nothing more: there is no inbound
-- route, so a message can never approve anything and carries no authority. A row is enqueued by the
-- thing that happened and drained by the runner, so a Slack outage or a bad token can never block or
-- fail a graph. The unique (kind, ref) index is what makes a restart send nothing twice.
-- No secrets: `text` is scrubbed by the gateway redactor before it is stored.
CREATE TABLE IF NOT EXISTS outbound_notices (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,                        -- ask | alert | reminder | info
  ref TEXT NOT NULL,                         -- dedupe key within the kind (e.g. the ask id)
  proposal_id TEXT, text TEXT NOT NULL,
  thread_ref TEXT,                           -- (kind,ref) of the notice to reply under, resolved to its ts at send
  status TEXT NOT NULL CHECK (status IN ('pending','sent','failed')),
  attempts INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL, next_try_at TEXT, sent_at TEXT, message_ts TEXT, error TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS outbound_notices_ref ON outbound_notices(kind, ref);
CREATE INDEX IF NOT EXISTS outbound_notices_due ON outbound_notices(status, next_try_at);
