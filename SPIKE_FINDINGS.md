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
| S3 | Is `chance_to_win` reported in the good direction? Gates policy `win_probability_semantics` and G5 | **I4** |
| S9b | What is served in the seconds right after `complete/`? | I4 |
| S10 | Segment / identity overrides listing | I4 |
| — | 429 and timeout behaviour never observed; the read gateway retries nothing below HTTP 500, so a 429 is not retried (INTEGRATION_MAP V7) | I4 |
| — | Server-side `status` filter casing (docs say UPPER, payloads are lower); filtered client-side for now | I3 |
| — | Variation `key` labels exist but cannot be set through the API | pre-flight check only, I7 |
| — | Re-list the 54 tools and diff against the B1 list | I4 |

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
`win_probability_semantics` therefore stays UNVERIFIED and G5 keeps the no-action branch, as
planned. **I4 needs a `decrease` metric with enough traffic in both arms for inference to appear** -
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
