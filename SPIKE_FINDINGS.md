# SPIKE_FINDINGS.md (merged)

**One merged copy** (plan rule 10). Facts about Flagsmith, from live calls and recorded
fixtures. Precedence: live `tools/list` and recorded responses > this file > the docs pages >
the plans. Anything here overrides every plan.

## Provenance

| Section | Source | Note |
| --- | --- | --- |
| B0 (Q1-Q8) | Both sub-projects | The two copies were **byte-identical** (verified at I0), so one copy is kept |
| B1 | Phase 2b only | The only source for the S4 end-experiment route, S5, S6, S7, S9, and the feature-delete route |

Fixtures referenced below live in `fixtures/real/` (the **redacted** Phase 2b copies — 2b D-2B-10;
Mini-Graph 1 held unredacted duplicates, dropped at I0, see INTEGRATION_MAP V6).

---

# SPIKE_FINDINGS (B0) — from live calls, 2026-11-25

Transport: Streamable HTTP at `https://mcp.flagsmith.com`, header `Authorization: Api-Key <key>`. 54 tools; every tool has `annotations.read_only_hint` (31 true). `tools/list` works even with a bad key; failures show at call time.

## Q1 Tool names / params
- `list_organizations()` -> `{count,next,previous,results:[{id,name,...}]}`
- `list_projects_in_organization(id)` -> `{"result":[{id,name,...}]}` (plain lists are wrapped in `result`)
- `list_project_environments(id=<project_id>)` -> `{"result":[{id,name,api_key,project,...}]}`
- `list_experiments(environment_api_key, page?, page_size?, q?, status?)` — **keyed by environment client API key, NOT project_id**. Paginated (`count,next,previous,results,status_counts`).
- `get_experiment(environment_api_key, experiment_id)`, `get_experiment_exposures(...)`, `get_experiment_results(...)` same args.
- **Project/environment answer:** project_id -> `list_project_environments` -> one `api_key` per environment -> list experiments per environment. Test project 55611 (org 41666): envs Production (119157, key PHdJ…) and Development (119158, key LKzQ…). Only Development has experiments.

## Q2 Status values
Lowercase in payloads: `created`, `running`, `paused`, `completed` (`status_counts` confirms). Tool description says DRAFT/RUNNING/PAUSED/COMPLETED for the filter — **UNVERIFIED** whether filter is case-insensitive. Default report: all statuses.

## Q3 Details payload
`id, name, hypothesis, status, feature{id,name,type,multivariate_options[{id,key,string_value,default_percentage_allocation}]}, metrics[{id,metric,metric_name,aggregation,direction,expected_direction}], experiment_rollout{enabled,rollout_percentage,feature_state_value,multivariate_feature_state_values[{multivariate_feature_option,percentage_allocation}],audience}, created_at, started_at, ended_at, rollout_decision, rollout_variant`. `experiment_rollout` only on get_experiment (not in list). expected_direction seen: `increase`.

## Q4 Results payload
`{"results": {as_of, last_error_at, refresh_requested_at, is_final, payload:{metrics:[{metric_id, variants:{<arm>:{n,sum,sum_squares}}, inference:{<arm>:{lift,ci_low,ci_high,chance_to_win}}, conversions_timeseries}], srm_p_value, exposures_timeseries}}}`.
- Control arm is keyed `control` (no explicit flag; inference has no entry for control).
- SRM: only `srm_p_value` (null in sample). No boolean SRM flag seen -> srm_warning stays unknown.
- No "collecting data" field, no `is_primary`, no per-metric expected direction in results (direction comes from get_experiment metrics, matched by `metric` == `metric_id`). UNVERIFIED.
- Exposures: `{"exposures":{as_of,payload:{timeseries:{points:[{bucket,new_identities:{arm:n}}],granularity},excluded_identities},is_final}}`.

## Q5 Semantics (recorded, not interpreted)
Exp 438: control n=502 sum=271, Variant_2 n=500 sum=282, lift=0.04475. 282/500=0.564, 271/502=0.5398 -> (0.564-0.5398)/0.5398=0.0447, so **lift is relative** and metric value = sum/n (rate, aggregation `occurrence`). chance_to_win 0.774 — direction semantics UNVERIFIED (expected_direction here is increase). CI is on the lift.

## Q6 Not computed
Experiment 410 (status created): `{"results": null}` and `{"exposures": null}`, is_error false. Whether calls trigger computation: 438 had `refresh_requested_at` seconds before `as_of`, suggesting the call requests a refresh (UNVERIFIED).

## Q7 Errors
Tool errors are `is_error:true` with text like `HTTP error 404: Not Found - {'detail': ...}` (unknown experiment id) and `HTTP error 401: Unauthorized - {'detail': 'Valid Master API Key not found.'}` (bad key). 429/timeouts not observed.

## Q8 Tool list stability
Same 54 tools across the runs this session; re-read every run anyway.


# B1 spikes (live, 2026-11-25, Development env 119158 only; throwaway flag `guardian_demo_spike` id 303919, experiments 469/470/471; all removed)
Fixtures: `fixtures/real/b1_*.json`, `openapi_swagger.json` (instance OpenAPI, `/api/v1/swagger.json`).

## Tools (all 54)
31 read / 23 write, every tool annotated. No end-experiment and no delete-feature tool. `update_experiment` is unusable for status: it is a full PUT (needs feature, name, hypothesis) and rejects `feature` with "Cannot change the feature of an existing experiment" (tried int and string). Removed from the write allow-list.

## Environments
Production (119157) and Development (119158) both have `use_v2_feature_versioning: true`, so the v2 sequence applies.

## S4 End experiment: SOLVED via Management API (not MCP)
`POST /api/v1/environments/{env_key}/experiments/{id}/complete/` body `{"rollout_decision": "control|variant|disable", "rollout_variant": <multivariate OPTION id>}`, auth `Api-Key`. Result: `status: completed`, `ended_at`, `rollout_decision`, `rollout_variant` set. Also `/start/` (verified), `/pause/` (UNVERIFIED), `/rollout/` PATCH (verified).
**It also decides what the flag serves.** With `variant`, a new live version is published whose base state has that option at allocation 100 and the experiment's segment override is removed: 12 of 12 probes got the variant. With `control`: 12 of 12 got control. So end + serve-to-everyone is one atomic call (DECISIONS 6).

## S5 Contain (rollout 0): SOLVED, reversible
`PATCH .../rollout/` needs the FULL body (`enabled`, `rollout_percentage`, `feature_state_value{type,value}`, `multivariate_feature_state_values`), otherwise 400 naming the missing fields. At percentage 0 all probes fall to the base state.

## S6 Serve one variation to everyone (v2): SOLVED, mechanism (a)
`create_environment_feature_version` (draft) -> `get_environment_feature_version_states` -> `update_environment_feature_version_state` (FULL body, `feature_state_value` required, else 400) with the option's `percentage_allocation` 100 (or 0 for control) -> `publish_environment_feature_version`. Verified by probes both ways. A failed update does not stop a later publish, so the graph must stop at the first failed step (I8).
Shapes: version create `{uuid, published:false, ...}`; states `{"result":[state...]}`; publish `{"live_from": ...}`.

## S9 Experiment lock
The API does NOT reject flag writes while the experiment runs. But a running experiment is a segment override (`feature_segment.priority 0`, 50% allocation) that outranks the base state: with the base at 100% variant, probes still split about 50/50. A base-state shift only takes effect after complete or contain.
Pre-flight consequence: `list_feature_segments` and the version states show the experiment's own override; it must be recognised as such, not warned about as a foreign override.

## S7 Code references
`get_feature_code_references` returns `{"result": []}` (no Code References GitHub Action). Local grep is the main path.

## Other
- `expected_direction` enum (from the create_experiment schema): `increase`, `decrease`, `not_increase`, `not_decrease`. Slice finding 8 is VERIFIED.
- Variation `key` (label): `create_feature` with `multivariate_options[].key` returned `key: null`. The Phase 1 option has `key: "Variant_2"`, so labels exist, but how to set them is UNVERIFIED. Pre-flight "every variation has a label" is a real check.
- `rollout_variant` is the option id, not the key.
- Client probe: `GET https://edge.api.flagsmith.com/api/v1/identities/?identifier=<id>` with header `X-Environment-Key` works; changes were visible within seconds.
- Flag delete: `DELETE /api/v1/projects/{project_pk}/features/{id}/` returns 204; `list_project_features(search=...)` then shows count 0.
- The OpenAPI document is served at `https://api.flagsmith.com/api/v1/swagger.json` (no auth).
- Git Bash on Windows rewrites a leading `/api/...` argument; use `MSYS_NO_PATHCONV=1`.

## Not done / open
- S3 `chance_to_win` direction semantics: needs a running experiment with real traffic. UNVERIFIED (policy switch plus gate G5).
- S8 change-history cross-link: skipped (optional).
- S10 identity overrides: not listable through MCP.
- S11 GitHub: `gh` not installed; user chose a fake GitHub until B8.
- S12 OpenRouter model ids: not provided; LLM stays scripted until B7.

---

## Still open at I0 (nothing new verified in I0 — it changed no code)

| # | Question | Milestone |
| --- | --- | --- |
| ~~S3~~ | **SETTLED at I4** — yes, the good direction. See below | done |
| S9b | What is served in the seconds right after `complete/`? | **I8** (needs a write; deferred from I4) |
| ~~S10~~ | **SETTLED at I4** — segment overrides are listable and identifiable | done |
| — | 429 and timeout behaviour never observed; the read gateway retries nothing below HTTP 500, so a 429 is not retried (INTEGRATION_MAP V7) | I4 |
| — | Server-side `status` filter casing (docs say UPPER, payloads are lower); filtered client-side for now | I3 |
| — | Variation `key` labels exist but cannot be set through the API | pre-flight check only, I7 |
| — | Re-list the 54 tools and diff against the B1 list | I4 |

## S3 SETTLED (I4, 2026-11-26): `chance_to_win` is in the metric's GOOD direction

Two experiments were created in the Flagsmith UI for this, in project 55611 / Development, and
driven to inference in both arms:

| id | name | metric | direction | control | variant | lift | ci | chance_to_win |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 661 | Guardian Payment Failure Test | 381 Payment Failure Rate | **decrease** | n=236 sum=117 (49.58%) | n=254 sum=216 (**85.04%**) | **+0.7153** | [+0.4770, +0.9536] | **0.0000** |
| 657 | Parity Check A/A Test | 643 parity_payment_success | increase | n=254 sum=146 (57.48%) | n=247 sum=143 (57.89%) | +0.0072 | [-0.1442, +0.1586] | 0.5372 |

**The argument, in four numbers from 661.** The variant made the failure rate *worse* — 85.04%
against 49.58% — on a metric whose good direction is **down**. The relative lift is **+0.7153** and
its interval excludes zero, so the metric is unambiguously higher in the variant. Flagsmith reports
`chance_to_win = 0.0000`. A `chance_to_win` meaning "probability the metric is higher" would have to
be near **1**. It is **0**. Therefore `chance_to_win` is the probability that the variant is
**better**, in the metric's own declared good direction. `win_probability_semantics: good_direction`
is now set with evidence, and the UNVERIFIED markers it gated are cleared.

**The second finding, which is the easier one to get wrong.** `lift` does **not** follow that
convention. It is the **raw** relative change in the metric: positive means *higher*, not *better*.
On a decrease metric the two fields therefore disagree in sign — here `lift` is +0.72 while
`chance_to_win` is 0.00, both describing the same bad variant. Anything reading one of these without
the metric's direction in hand will be wrong half the time. `stats.normalise` absorbs exactly this,
and it is why it takes `sign` separately for the interval and for the probability.

**G5 is a real guard, and this proves it.** Read the same payload as `metric_higher` and the
interval (variant clearly worse) and the probability (now 1.0, variant clearly better) disagree
about which way is better: gate G5 raises `direction_semantics` and the ladder lands on
**DATA_UNTRUSTED**, taking the no-action branch rather than acting on a contradiction. So a
mis-set policy fails closed instead of inverting every harm verdict. Both readings are pinned in
`tests/fixtures/test_s3_semantics.py` against the recorded payloads
(`fixtures/real/i4_s3_evidence_661.json`, `..._657.json`).

**What the A/A test contributes.** 657 is an `increase` metric, so by construction it cannot settle
S3 — both readings agree there, as at I3. Its job is the opposite: lift +0.0072 with
`chance_to_win` 0.5372 shows the instrument sits near a coin flip at the null, which is what makes
the 0.0000 in 661 a real signal rather than an artefact of how the traffic was generated. Under
both semantics it reads INCONCLUSIVE with no G5 complaint.

**Note on 657's metric id 643** (`parity_payment_success`): it is not in `policy.primary_metric_map`,
so the verdict also carries `no_primary_metric`. That is expected — the map stays a placeholder
until I5 — but it means a new metric needs a policy entry before the ladder can reach a WINNER on it.

### Side finding: the Management API refuses identity listing to the master key

`GET /api/v1/environments/{client_key}/identities/` returns **403**
`{"detail":"You do not have permission to perform this action."}` with a valid `Api-Key` master
key. So identities cannot be enumerated with the credential this project holds, and the simulator's
own traffic cannot be confirmed from the API side. Consequence: `timestamp_unit` in
`guardian/sim/traffic.py` stays **UNVERIFIED** (seconds by default, `--timestamp-unit milliseconds`
available). It affects only the test instrument, never the decision path.

## Which environment key (settled at I2, from the recorded payload and a live run)

`list_project_environments` returns **one** key field per environment: `api_key`, 22 characters,
no prefix (e.g. `PHdJeihFuN7pb3DwibkJof`). That is the **client-side** environment key, and it is
the value every experiment tool takes as `environment_api_key` (B0 Q1). The payload contains **no**
server-side key at all; server-side keys are a separate resource and always start with `ser.`.

**The trap:** the identity probe endpoint
`GET https://edge.api.flagsmith.com/api/v1/identities/?identifier=<id>` with header
`X-Environment-Key` accepts **both** kinds, so a server-side key probes successfully and looks
correct. It then fails `list_experiments`, which needs the client-side value. A server-side key is
also a secret granting full environment access, where the client-side key is safe to expose.
Confirmed live: a `ser.`-prefixed key returned 7 flags from the probe.

So `FLAGSMITH_CLIENT_ENV_KEY` is the **client-side** key (Flagsmith UI: Environment settings >
Keys > "Client-side Environment Key"). `validators.client_env_key` now rejects a `ser.` prefix on
shape, before making any call, and wizard step 4 prefers the `api_key` straight from the live
payload, which is the right kind by construction.

## First live read (I3, 2026-11-26): 5 experiments in project 55611, Development

`guardian report --project 55611` through `McpResultsSource`, 0 errors. The project now holds more
than the two recorded in B0:

| id | name | status | metric direction | control | variant | lift | chance_to_win |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 496 | Instant REFUND | running | decrease | n=256 sum=0 | n=248 sum=47 | — | **inference not computed** |
| 495 | CHECKOUT CONFIG | running | increase | n=225 sum=140 | n=279 sum=166 | -0.0438 | 0.2619 |
| 494 | PROMO BANNER | running | increase | n=254 sum=149 | n=270 sum=157 | -0.0087 | 0.4525 |
| 438 | payment_broski | running | increase | n=502 sum=271 | n=500 sum=282 | +0.0448 | 0.7738 |
| 410 | Payment Button A/B | created | — | — | — | — | results null |

**On S3, and an important limit.** The three `increase` metrics are monotone and sign-consistent:
positive lift goes with `chance_to_win` > 0.5, negative lift with < 0.5. That confirms
`chance_to_win` is a probability about the *variant versus control* and is not inverted.

**It does not settle S3.** For an `increase` metric the two candidate semantics -
`good_direction` ("probability the variant is better") and `metric_higher` ("probability the metric
is higher") - give the **same** answer, because higher *is* better there. Only a `decrease` metric
can distinguish them. Experiment 496 is exactly that case and would answer it, but its inference is
not computed yet (control has 0 conversions, so there is nothing to infer from).
`win_probability_semantics` therefore stayed UNVERIFIED through I3 and G5 kept the no-action
branch, as planned. **Superseded at I4** — see "S3 SETTLED" above; experiment 661 provided exactly this case. **I4 needs a `decrease` metric with enough traffic in both arms for inference to appear** -
which is what the deliberately-bad-variant experiment is for.

Also confirmed live: `excluded_identities` is present and 0 (not missing); `srm_p_value` is null on
every running experiment, so SRM stays unknown and `allow_unknown_srm` governs; and a `created`
experiment returns null results exactly as B0 Q6 recorded.

## I4: how synthetic traffic actually reaches a metric (verified from the instance's own OpenAPI)

**Event ingestion is an SDK endpoint, not a Management API one.**

`POST /api/v1/events/`, header `X-Environment-Key: <CLIENT-side environment key>`.
Body is `SDKExperimentationEventBatch`: `{"events": [ ... ]}`. Each event is
`SDKExperimentationEvent`, **required** `event` (string) and `timestamp` (integer), optional
`feature_name`, `identifier`, `value`, `traits`, `metadata`. The security scheme is declared as
`apiKey` in header `X-Environment-Key`, described as "For SDK endpoints" - so the master key is
neither needed nor accepted here.

**The `event` string is the metric's `definition.event`, NOT its display name.** This is the part
that would silently produce nothing. `GET /api/v1/environments/{client_key}/experiment-metrics/`
(master key) returns, per metric, `{id, name, description, aggregation, direction, definition:
{event, version}, experiments: [...]}`. Recorded in `fixtures/real/b2_experiment_metrics.json`:

| id | direction | `definition.event` (send this) | display name | used by |
| --- | --- | --- | --- | --- |
| 363 | up | `payment_completed` | payment_completed_metric | 410 |
| 380 | up | `payment_success` | Payment Success Rate | 438, 494, 495 |
| 381 | **down** | `payment_failure` | Payment Failure Rate | **none** |
| 480 | **down** | `refund_requested` | Refunds Requested | 496 |

Note the metric carries its own `direction` (`up`/`down`), separate from the experiment's
`expected_direction`. **Metric 381 is a `down` metric attached to no experiment** - the natural
choice for the S3-settling experiment.

**An identity evaluation IS the exposure.** `GET .../identities/?identifier=` does not merely read:
it puts the identity into the exposures timeseries (`new_identities`, B0 Q4). So `guardian sim`
makes **no** call in a dry run, and its `--probe` option says in as many words that it adds
exposures to the experiment.

**Still UNVERIFIED:** whether `timestamp` is epoch seconds or milliseconds. The schema says only
`integer`. `guardian sim --timestamp-unit seconds|milliseconds` selects it, default seconds, and
the first real run against a metric count will settle it.

**Tool list re-checked against B1** (`fixtures/real/b2_tools_list_relisted.json`): **54 tools, 31
read-only, none added, none removed, none unannotated.** Stable since 2026-11-25.

## S10 SOLVED (I4): segment overrides are listable, and the experiment's own one is identifiable

`list_feature_segments` takes **`environment` (the numeric environment id) and `feature` (the
feature id)** - note **not** `environment_api_key`, unlike every experiment tool. Both are
required; the recorded `inputSchema` advertises no properties at all, so the argument names came
from the 400 the server returns:
`{'environment': ['This field is required.'], 'feature': [...]}`.

Live, for experiment 496's feature `instant_refund` (304707) in Development
(`fixtures/real/b2_s10_feature_segments.json`):

```json
{"id": 347488, "segment": 1204435, "priority": 0, "environment": 119158,
 "segment_name": "experiment-496-rollout",
 "is_feature_specific": false, "is_system_segment": true, "segment_managed_by": "experiment"}
```

**This closes the open item in `D-2B-29`** (pre-flight's foreign-override check, which the fixtures
could not serve). The experiment's own override is identified by **`segment_managed_by ==
"experiment"`** with `is_system_segment: true` - a far better discriminator than matching the name,
though `segment_name` follows `experiment-<experiment_id>-rollout` and tells you *which* experiment
owns it. Anything else at the same or higher priority is a genuine foreign override and must be
warned about. `priority: 0` confirms B1 S9: the experiment override outranks the base state, which
is why a base-state shift only takes effect after `complete` or containment.

B1's earlier note that overrides are "not listable through MCP" was about **identity** overrides;
**segment** overrides are listable, and they are the ones that matter for pre-flight.

## I6 - live soak facts

- **Events endpoint, new refusal:** `POST /api/v1/events/` with the client key returned
  `404 {"detail": "This environment does not store events in Flagsmith."}` on Development. The route
  and header from I4 are unchanged; the environment simply has event storage off (or it was never on
  for this key). Identity evaluation still counts as the exposure. Fix lives in the Flagsmith UI, not here.
- Experiment 661's arm has variation key `Variant_1` and string value `high_failure`; `guardian sim` prints
  the string value, the verdict table the key. Same arm. `--rate` takes the string value.

## I8 - the recompute route, and the first live 429

**Results do not refresh by themselves; there is a verified route to ask.** This is what `stale_results` was really
about. Both answered live on Development:

- `POST /api/v1/environments/{environment_api_key}/experiments/{experiment_id}/results/refresh/` -> **202**, empty body
- `POST /api/v1/environments/{environment_api_key}/experiments/{experiment_id}/exposures/refresh/` -> **202**

Auth `Authorization: Api-Key <master key>`. Send **`{}`**: the OpenAPI document declares a required `Experiment`
request body, and a populated one could overwrite the experiment's own configuration. An empty body is accepted.
Effect measured on 661: `as_of` moved `2026-11-26T13:59:00Z` -> `17:02:34Z` within seconds, and metric 381's counts
rose from 236/254 to 242/260, so the recompute really does pick up newly arrived events.

**First 429 ever observed in this project** (PROGRESS asked for its shape):

```
429 {"detail":"A refresh was requested recently. Try again later. Expected available in 102 seconds."}
```

Per experiment, roughly a 120 s cooldown, and the remaining seconds are in the message. It means a recompute is
already under way, which is what the caller wanted, so `guardian refresh` treats it as a note and still exits 0.

**Events reach Flagsmith through a warehouse connection, not `POST /api/v1/events/`.** Read-only:

- `GET /api/v1/environments/{environment_api_key}/warehouse-connections/` -> connection **11165**,
  `warehouse_type: "flagsmith"`, `status: "connected"`, `total_events_received: 15920`, `unique_events_count: 6`.
- `GET .../warehouse-connections/{connection_id}/events/` -> the distinct event names in the warehouse:
  `$flag_exposure`, `payment_failure`, `retry_clicked`, `payment_success`, `parity_payment_success`, `refund_requested`.

So `payment_failure` (661's metric) is arriving, from the person's own testing app through the SDK
(`Flagsmith(enable_events=True)`, `track_event`). `POST /api/v1/events/` still answers
`404 "This environment does not store events in Flagsmith."`, so **`guardian sim --send` remains the one broken
path** (`D-I8-10`) - and it is no longer needed, because the app supplies real traffic.

## I8 - S9b answered: the real end of a real experiment

Experiment **661 "Guardian Payment Failure Test"** was ended for good on 2026-11-26 at **17:24:42Z**, in Development
(119158), through the approved plan. Both calls and their timings came from the action log:

| step | call | result |
| --- | --- | --- |
| 1 | `PATCH .../experiments/661/rollout/` body `rollout_percentage: 0` (reversible contain) | 2,326 ms SUCCEEDED |
| 2 | `POST .../experiments/661/complete/` body `{"rollout_decision": "control"}` (irreversible) | 1,317 ms SUCCEEDED |

**S9b - what is served in the seconds right after `complete/`:**

- `get_experiment` immediately shows `status: "completed"`, `rollout_decision: "control"`, `rollout_variant: null`,
  `ended_at` set. No read-back retry was needed: the first read already agreed, so this instance has **no visible lag**
  on `complete/` (the bounded poll stayed unused, which is why it is a poll and not a fixed sleep).
- **`experiment_rollout` becomes `null`.** The experiment's own rollout object is removed by `complete/`, which
  confirms B1's note that the call also drops the experiment's segment override. Anything that reads
  `experiment_rollout` after an end must tolerate null - the plan builder already does (`build_plans` takes the
  `ended` branch and emits the v2 steps instead).
- **Every identity is served control at once, including identities never seen before.** The 20 probe identities and a
  separate set of four fresh ones (`verify-0..3`) all resolved to `control`. So the base state takes over immediately;
  there is no window in which an unseen identity still gets the variant.
- `list_experiments` reports 661 as `completed`, and the next monitor cycle skipped it (`SKIPPED_COMPLETED`) instead of
  proposing again.

Audit chain verified (45 events). The A1 token was consumed exactly once per step, 17:24:41 and 17:24:43.


## Mean-aggregation metrics (SETTLED live, 2026-11-28, experiment 1542)

`aggregation` is one of `count`, `sum`, `mean`, `occurrence` (the `create_metric` enum). Project 56888
Development carries one of each kind in use: 1611 `daily_return` and 1612 `lesson_completed` are
`occurrence`, **1613 `lesson_load_ms` is `aggregation: mean`, `direction: down`**, on running experiment
1542 "lesson loading" (3 arms, n = 77/77/74). Recorded in `fixtures/real/call_get_experiment*_1542.json`.

A mean metric's results block has the SAME shape as an occurrence one - `variants:{<arm>:{n,sum,sum_squares}}`
plus `inference:{<arm>:{lift,ci_low,ci_high,chance_to_win}}` - and every field is populated:

| fact | mean metric (1613) | occurrence metric (380) |
| --- | --- | --- |
| `inference` present | **yes**, for both treatment arms | yes |
| `sum_squares` | real second moment (212,948,038 vs sum 123,820) | `== sum` (0/1 squared is itself) |
| metric value | `sum/n`, in the metric's units (1608.05 ms) | `sum/n`, a rate in [0,1] |
| `lift` | relative to control | relative to control |
| interval | symmetric about the lift | symmetric about the lift |
| `chance_to_win` | the metric's GOOD direction (faster arm 1.0) | good direction (S3) |
| z behind the interval | **1.959963985**, the exact 95% quantile - not 1.96 | not measured |

So the four conventions the ladder was calibrated on hold for both families, and the interval is a
log-ratio delta method on the two means: `r = mean_arm/mean_control`,
`se_lift = r * sqrt((se_c/mean_c)^2 + (se_a/mean_a)^2)`, `P(higher) = Phi(lift/se_lift)`.
`guardian.aggregates` implements exactly that and reproduces Flagsmith's own numbers on this payload
(lift and probability to floating point, interval to 1e-11).

**What the SDK must send.** A mean metric aggregates the event's `value`, which `guardian sim` does not
send - it posts `{event, timestamp, identifier, feature_name}` only. So the simulator cannot generate data
for a mean metric as it stands; 1542's data did not come from it. `SDKExperimentationEvent` does declare an
optional `value`, so this is an addition to `sim`, not a limitation of the API.


## Creating a flag, a metric and an experiment through the API (SETTLED live, 2026-11-28, project 56888)

The whole lab in `checkpoints/LAB1.md` was created by `spikes/seed_lab.py`. Three things do not work
the way the tool list suggests, and each one fails in a way that looks like something else.

**1. `create_feature` accepts `multivariate_options[].key` and stores `null`.** B1 recorded this and it
is still true. It is not cosmetic: the SDK sends an exposure only when `flag.variant` is set
(`get_experiment_flag` checks it explicitly), so a null key means **Flagsmith receives no exposures at
all** and the experiment looks like a traffic problem rather than a configuration one.
`update_feature_multivariate_option` **does** accept `key` — full body, `project_pk` + `feature_pk` +
`id__path` + `feature`, pattern `^[-a-zA-Z0-9_]+$`. Set it in a second pass straight after creating the
feature, before starting the experiment. Results arms are then keyed `control`, `Variant_1`, ….

**2. MCP `create_metric` does not declare `definition`,** so the server strips it and the API answers
`400 {'definition': ['This field is required.']}`. There is no way to pass it through that tool. Use
`POST /api/v1/environments/{environment_api_key}/experiment-metrics/` with the full body:
`{name, description, aggregation, direction, definition: {event: "<event>", version: 1}}`.
`aggregation` ∈ `count|sum|mean|occurrence`, `direction` ∈ `up|down|informational`.

**3. `create_experiment` attaches inline `metrics` but does not echo them.** The create response shows
`"metrics": []` while `get_experiment` shows them attached, and re-posting to
`.../experiments/{id}/metrics/` answers `400 {"metric":["Metric is already attached to this
experiment."]}`. Read the experiment back; do not trust the create response. Inline `metrics[].metric`
is a **string** in `ExperimentMetricInline` and is accepted as one.

`experiment_rollout` on create takes the full object (`enabled`, `rollout_percentage`,
`feature_state_value {type, value}`, `multivariate_feature_state_values[]`, optional `audience`). For
one variant, `percentage_allocation: 50` leaves control the other half; `audience` omitted means all
identities. `POST .../experiments/{id}/start/` then answers `200` with `status: "running"`.

**Events still only arrive through the SDK.** `POST /api/v1/events/` answers
`404 "This environment does not store events in Flagsmith."` on this project too. A simulator learner
therefore costs one `get_identity_flags` plus one `track_exposure_event` per experiment — which is
exactly what `get_experiment_flag` does internally, so resolving the identity once and recording the
exposures by hand sends Flagsmith identical data at a fraction of the requests (`D-LAB-06`).
