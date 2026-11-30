# L2-1 source contract analysis

Task: 20261129-204104.binding-l2-1-source-contract-analysis
Leaf: 20261129-204104.binding-l2-1-source-contract-analysis-8357ab
Scope: read-only source and git inspection of the confirmed Agents/Web allowlist

## Execution evidence

Canonical task-framework dispatch was applied to the existing pending leaf before discovery.

- dispatch event: DISPATCHED
- receipt: `runtime/receipts/receipt-d7ebfa8dbe49bde5bc1e.json`
- receipt id: `receipt-d7ebfa8dbe49bde5bc1e`
- attempt id: `attempt-7d3b70c0e2d32efd600a1b5c`
- task-framework readback: `execution_state=RUNNING`, `acceptance_state=PENDING`, `epoch=0`, `revision=2`, `needs_recovery=false`
- dispatch identity: provider `openai-codex`, model `gpt-6.2-astra`, resolver `task-framework-v1`
- canonical source digest before dispatch: `0686d03aa4ee416fa7ca3abe7e9c33e8525c0a9d9ff9da227209529cdde0834c`
- canonical post-dispatch digest: `18fdb5b36ad40b4d674b803cb5c02093a687ed284682f0455cdeff500a4e731e`
- post-artifact execution-record attempt: `SUCCEEDED` was not committed because canonical readback returned `INDEX entries are stale` and the guarded service returned `BLOCKED` with `canonical readback failed; recovery required: INDEX entries are stale`
- no direct INDEX edit or unguarded reindex was performed; the exact integrity finding is handed back for a later guarded reindex
- final read-only canonical runtime readback with stale-index tolerance: `execution_state=RUNNING`, `acceptance_state=PENDING`, `epoch=0`, `revision=2`, events `[CREATED, DISPATCHED]`, receipts `[receipt-6b1e47c67de36a090ea0, receipt-d7ebfa8dbe49bde5bc1e]`, `INDEX entries are stale`, `needs_recovery=true`

The Phase 3 CLI wrapper was read and attempted once; its `dispatch` path passed an unsupported `continues_from` keyword and returned `SCHEMA_INVALID` without mutation. The canonical `GuardedMutationService.dispatch()` operation was then invoked directly and returned the successful receipt above. No source repository was modified and no test, provider, database, browser, or deployment operation was run.

## Source revision and worktree readback

Agents:

- HEAD: `a1d29d4f7fdb8d758766728c511caf122798116d`
- `origin/develop`: `a1d29d4f7fdb8d758766728c511caf122798116d`
- status: `## HEAD (no branch)`; no file changes shown

Web:

- HEAD: `3719154cf4315fc43b5da79f0ba8bdaa4fe4be91`
- `origin/develop`: `3719154cf4315fc43b5da79f0ba8bdaa4fe4be91`
- status: `## HEAD (no branch)` plus pre-existing untracked `message-platform/dist-rewritten-20261121/`

The status above was read before source analysis. The same status/HEAD readback was repeated after source analysis and remained unchanged.

## Contract matrix

| Area | Observed contract | Evidence | Minimal repair boundary / non-goal |
|---|---|---|---|
| Staff to SalesProfile | `_resolve_sales_profile` first resolves the staff representative. A missing/inactive representative or missing active profile enters `ensure_sales_profile_chain`; failure remains `403 sales_profile_not_found`. Existing active representative/profile uses the direct active-profile query. | Agents `src/app/api/v1/sales_health_platform.py:143-175`, `_resolve_sales_profile`; Agents `src/app/services/sales_profile_auto_provision.py:198-260`, `ensure_sales_profile_chain` | Preserve permission-gated, idempotent chain completion and deliberate inactive-row fail-closed behavior. Do not add a second identity source or resurrect inactive business rows. |
| Auto-provision authority and concurrency | Provisioning returns an active profile only for an actor with the health-platform sales authority. It loads legacy attributes, takes a transaction-scoped advisory lock keyed by staff, rechecks the chain, refuses an existing inactive profile, and only then creates the missing representative/profile rows. | Agents `src/app/services/sales_profile_auto_provision.py:198-260` | Any implementation leaf must preserve the lock/recheck and permission predicate. No schema, seed, or unrelated sales-account changes. |
| Binding-status entry and lookup | `GET /binding-status` performs lead authorization, resolves the active sales profile, then finds the customer by `crm_customer_id == lead:<id>` and, only if absent and the lead has a phone, falls back to `phone_number == lead.phone`. Missing sales/customer identity returns structured `status=error` with a non-retryable reason. | Agents `src/app/api/v1/sales_health_platform.py:718-773`, `binding_status` | Keep lead authorization and the existing deterministic lookup order. Do not guess across customers or treat ambiguous identity as a successful match. |
| Binding-status side effect despite read-only name | The route is documented as a real-time status probe, but it calls `ensure_customer_binding` at line 772. When no active local binding exists, that helper resolves the provider identity/phone and calls DP `customer-bindings: bind`; therefore the GET has provider and local persistence side effects. | Agents `src/app/api/v1/sales_health_platform.py:718-773` and `:647-688`, `binding_status`, `ensure_customer_binding` | This semantic mismatch must be decided before implementation: either retain the self-healing GET explicitly or separate status from mutation. Do not silently change it in a repair leaf. |
| Existing local binding fast path | `ensure_customer_binding` returns `{status: bound, auto_created: false}` when the local binding is active; it does not call DP in that path. | Agents `src/app/api/v1/sales_health_platform.py:647-660`, `ensure_customer_binding` | Preserve the fast path and its no-provider-call behavior. |
| Provider-before-local-persist | For a missing/inactive local binding, the helper resolves `openid` and phone, calls `change_customer_binding` with `health_manager_openid`, `user_phone`, and `action=bind`, checks `provider.data.bound`, then saves the local binding and commits. A false provider confirmation rolls back and returns `dp_binding_not_confirmed`; provider/API/HTTP/unexpected errors all roll back and do not save a local row. | Agents `src/app/api/v1/sales_health_platform.py:661-715`, `ensure_customer_binding`; Agents `tests/test_sales_health_platform_binding_autoprovision.py:117-209` | Preserve provider-success-before-local-save and rollback. Do not create a local “pending success” row, alter retryability, or add a local-only fallback. |
| Report preflight binding gate | `execute_report` constructs a preflight audit state and reads the local binding. A missing or non-active binding raises `403 crm_binding_required` before identity resolution/provider report fetch. | Agents `src/app/services/crm_aggregate.py:516-583`, `execute_report` / nested `make_response`; Agents `tests/test_crm_report_wiring.py:349-411` | Keep `crm_binding_required` as a hard report gate. Self-heal belongs to the explicitly scoped binding path, not a hidden report-side write. |
| Report identity resolution | Report identity follows SalesProfile → SalesRepresentative → Staff, then active non-deleted `ExternalStaffIdentity` for the configured Chenguang platform. Missing staff/platform/identity raises `422 health_manager_identity_unregistered`; no subject is guessed. The joined Staff predicate is `Staff.id == SalesRepresentative.staff_id`. | Agents `src/app/services/crm_aggregate.py:967-1008`, `_resolve_report_openid`; Agents `tests/test_crm_report_wiring.py:323-332` | Preserve fail-closed identity resolution and the corrected join predicate. Do not fall back to staff name, local profile id, raw provider id, or an arbitrary identity row. |
| Report phone resolution | `_report_phone` compacts the customer phone, accepts a CN mobile directly or converts it through `to_bare_cn_or_none`, and raises `422 customer_phone_unavailable` when normalization fails. | Agents `src/app/services/crm_aggregate.py:1011-1019`, `_report_phone`; Agents `tests/test_crm_report_wiring.py:335-347` | Preserve bare mainland-mobile normalization and fail-closed behavior. Do not send an international/non-CN or guessed phone to DP. |
| Report provider request | `_fetch_report_from_dp` uses the configured DP egress client and sends exactly `health_manager_openid` and `user_phone`; `report_type` is not part of the current package contract. Provider 4xx/5xx/serialization/timeout errors are mapped to structured report errors and are not replaced by synthetic data. | Agents `src/app/services/crm_aggregate.py:1022-1069`; Agents `tests/test_crm_report_wiring.py:231-258, 712-797` | Keep the two-field package request and error classification. Do not broaden this leaf into provider contract changes. |
| Prefetch cache hit | `POST /leads/{lead_id}/reports/prefetch` first looks for the current-day idempotency row. A hit returns HTTP 200 with `prefetched=false`, `cached=true`, filename/file count metadata, and does not call DP. | Agents `src/app/api/v1/sales_health_platform.py:390-448`, `prefetch_report` | Preserve the one-report-package/day key and no-DP cache-hit behavior. |
| Prefetch cache miss and reason | On a miss, the route resolves the sales profile and calls `execute_report`. HTTP 403/404/422 are intentionally downgraded to HTTP 200 with `prefetched=false`, `cached=false`, and `reason` set to the exception detail. Other errors, including 5xx, are re-raised. Success returns `prefetched=true`; duplicate is exposed as metadata. | Agents `src/app/api/v1/sales_health_platform.py:449-492`, `prefetch_report` | Keep configuration/identity/phone/binding reasons observable without fabricating reports; keep 5xx as a real failure. Any change to reason semantics needs a paired Web contract decision. |
| Web error/reason mapping | `healthPlatform.ts` maps exact backend details first, then status codes, and otherwise returns a generic message. `healthPlatformReasonMessage` maps prefetch `reason` through the same table. The API type exposes `reason?: string` and binding status accepts `status: 'bound' | 'missing' | string`. | Web `src/api/healthPlatform.ts:37-107,262-321` | Keep raw backend codes out of user-facing text. Reconcile the backend's actual `status=error` contract with the Web type/comment before changing the UI branch. |
| Web binding hint signals | `useHealthBindingHint` displays the notice when either prefetch reason is exactly `crm_binding_required` or binding-status returns exactly `status=missing`. It resets on lead change and fails open for any binding-status rejection/network failure; failure is not treated as missing. | Web `src/pages/sales/hooks/useHealthBindingHint.ts:1-48` | Preserve OR semantics and fail-open behavior. Do not convert 401/403/404/5xx/network failures into a missing-binding notice. |
| Web prefetch outcome projection | `useReportPrefetch` deduplicates by lead and records only a 200 non-cached `reason`; success and request failure store `null`. It logs a warning but does not surface a hard UI failure. | Web `src/pages/sales/hooks/useReportPrefetch.ts:20-128` | Preserve fire-and-forget and deduplication. Do not make prefetch a second binding-status request or treat failure as missing. |
| Manual refresh consumer | `CustomerWellnessReportList` shows “up to date” for `cached`, success count for `prefetched`, mapped reason text for a 200 downgrade, and mapped error text on thrown failure; it reloads the list after the non-throwing branches. | Web `src/pages/sales/components/CustomerWellnessReportList.tsx:136-165` | Keep toast branching and list reload behavior. No unrelated UI refactor or new navigation path. |
| Web acceptance scenarios | The component test covers prefetch reason alone, binding-status missing alone, neither signal, bound status, HTTP failure, network failure, and both signals with exactly one notice. | Web `src/pages/sales/components/HealthBindingNotice.test.tsx:1-295` | Preserve the fail-open and exactly-one-notice invariants. Any backend status-contract change must update the focused test contract in a separate implementation leaf. |

## Required distinctions and current contradictions

1. The confirmed Web contract says binding-status is a read-only probe returning `bound` or `missing`; the current backend route invokes `ensure_customer_binding`, which can call DP and save local state, and its no-identity/no-customer paths return `status=error`. This is an observed contract mismatch, not a resolved design decision.
2. The Web hint consumes `status=missing`, but the inspected backend path does not emit `missing` in the shown range. It emits `bound` or structured `error` for the shown failure paths, while report prefetch uses `reason=crm_binding_required` for the hard report gate.
3. The provider-before-local-persist invariant is explicit and covered: provider confirmation must precede `save_binding` and commit; all failure paths roll back and do not persist a local binding.
4. Identity and phone resolution are fail-closed: missing ExternalStaffIdentity or a non-normalizable CN phone prevents report provider calls and local report-operation creation.
5. Prefetch cache-hit behavior is distinct from report preflight: a cache hit returns metadata without DP; a miss may downgrade only 403/404/422 to a successful response carrying `reason`, while 5xx remains a failure.

## Minimal repair boundaries for downstream implementation leaves

- Backend self-heal/pre-fetch implementation may change only the confirmed binding/report route and service seams needed to resolve the mismatch above, while preserving provider-before-local-persist, rollback, fail-closed identity/phone checks, cache idempotency, and 5xx propagation.
- Web consumption implementation may change only the binding hint/reason/status consumption and its focused tests after the backend status contract is explicitly chosen. It must retain fail-open request failures and exactly-one-notice OR behavior.
- No downstream leaf should infer a new cross-repository API status, modify provider semantics, add database schema/seed changes, invoke the binding endpoint against a live service, run tests under this read-only leaf, or touch tx-1/tx-0/deployment.

## Unresolved questions handed back to L1/L0

- Should `GET /binding-status` remain a self-healing operation, or must it become a strictly read-only probe with self-heal moved to an explicitly mutating path?
- Is the canonical no-binding response `missing`, or is the canonical failure response `error` with a structured `error_code`? The current Web and backend source contracts disagree.
- If self-heal remains on GET, should provider/identity/phone failure be exposed as `error` as currently implemented, while the Web hint relies only on prefetch `crm_binding_required`; or should a separate explicit `missing` branch be added without hiding real configuration errors?
- Which layer owns the user-visible distinction between “binding absent”, “identity unregistered”, “phone unavailable”, and “provider unavailable” once the status contract is reconciled?

## Leaf completion boundary

This report contains the requested current revisions/status, bounded contract matrix, exact repository-relative evidence paths and line ranges/functions, contradictions, and minimal repair boundaries. It contains no secrets or raw customer/staff/provider payloads. Tests and runtime/provider calls were intentionally not run because this leaf is read-only source analysis.
