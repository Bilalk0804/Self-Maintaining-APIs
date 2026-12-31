# Radius — Scope Boundaries

This document records limitations that are intentional and must not be interpreted as
completed production behavior.

## Implementation language decision

Provider-specific ingestion, validation, parsing, and indexing stay inside the
existing Python application. Any future implementation must use the existing Python
domain contracts, PostgreSQL persistence, queue services, and fake GCP/gcloud boundaries.

Merchant source under scan is Python plus JavaScript and TypeScript. The surface map is
still derived from the Python SDK. Node spellings are a translation of those symbols, not
a second map built from `stripe-node`. Django, FastAPI, Flask, Express, and Next.js do not
get their own parsers. A server call written in Python or Node is scanned wherever it sits.
A 2026-11-26 scan of four public Stripe sample repositories parsed their server calls and
produced one finding against that month of spec changes. That scan is not a precision
audit. Outreach waits on review-desk labels from a person who did not write the matcher.

## Helper hop

A direct SDK call is resolved at confidence 1.0. One extra hop, in the same file, resolves
at 0.85. The hop applies when every return in a function is the same client or the same
SDK call. Arguments passed to that function, and a field read on a variable assigned from
it, belong to that call.

```python
def pay(body):
    return client.v1.charges.create(body)

pay(source="tok")          # source belongs to charges.create
charge = pay()
seen = charge.source       # source is a field of that call's result
```

The hop stops on purpose. These are not unfinished bugs:

- The function returns two different SDK calls.
- The function returns another helper. A second hop is out of scope.
- The value is rebuilt in a dict, or the field name is computed.

A missed wrapper costs one finding. A wrong finding costs the trust of the first teams
who try the product. The stop prefers the second risk.

## Still out of this version

Browser Stripe.js and React Stripe.js are inventoried separately, not matched to API
changes. The inventory recognizes imported calls/components such as `loadStripe`,
`Elements`, and `PaymentElement` from `@stripe/stripe-js` and
`@stripe/react-stripe-js`; it is review evidence, not a drift finding. Client SDK
version-diffing and a proven mapping from client symbols to API changes remain deferred
until the server matcher has an independently labeled real-repository audit. The scan
still does not execute the repository.

## Provider source adapters

The OpenAI and Razorpay adapters currently poll and watermark provider sources. They do not
yet perform provider-specific payload indexing.

Provider-specific payload indexing remains explicitly deferred because:

- OpenAI requires OpenAPI and SDK parsing decisions.
- Razorpay has no OpenAPI source and requires SDK-source parsing rules.
- Narrative changelog sources must not be treated as ground truth.

The adapters may identify that a source changed, but a changed source must not enter the
surface-diff pipeline until its payload has been parsed by a source-specific indexer that
produces the shared `SurfaceIndex` contract.

The first Python indexer slice now supports OpenAI OpenAPI JSON and provable Razorpay Python
SDK HTTP call literals. It intentionally quarantines malformed payloads and does not infer
operations from arbitrary prose, HTML, or unrecognized source shapes.

Durable raw snapshot persistence and a queue-backed indexing worker now connect this slice.
The worker marks malformed payloads as quarantined and retains the original bytes; provider
catalog setup and production object storage wiring remain separate deployment tasks.

Polling results are now connected through `SourcePollingCoordinator`: changed payloads are
persisted and enqueue an idempotent indexing job, while unchanged and failed attempts are
recorded separately. Full provider-catalog migration provisioning is still a deployment
task.

The provider catalog is now seeded through `migrations/003ProviderCatalog.sql`, and CI
provisions the catalog plus source-ingestion/index tables before integration tests. Real
object-storage offload and provider-specific production fixtures remain deferred.

## Ground-truth rule

Only sources marked as `ground_truth` may produce authoritative surface data. Narrative
documentation, changelogs, blog posts, and general API documentation may provide supporting
evidence, but they cannot independently create or confirm a detected API change.

## Fake cloud boundary

The current production wiring uses fake GCP/gcloud-compatible interfaces for local
development and CI. Real GCP services, credentials, service accounts, secret stores, and
deployment infrastructure are not included in the default test path.

## Deferred production integrations

The following remain outside the current implementation scope:

- Real provider-specific OpenAI and Razorpay indexers.
- Production OpenAI credentials and model selection.
- FastAPI deployment infrastructure.
- GitHub App installation-token flow.
- Real Slack, email, and webhook delivery.
- Stripe Billing checkout and webhook processing.
- Container or OS-level production sandbox isolation.
- Complete database-backed dashboard and billing workflows.
- Enabling worker GitHub publish before the real-repo precision audit clears ~0.8
  (``DRIFTWATCH_ENABLE_PUBLISH`` stays off by default).
- GitHub App installation-token minting (optional ``DRIFTWATCH_GITHUB_TOKEN`` is a stopgap).
- Mapping findings to the full ``change_record`` catalog FK (``finding.change_fingerprint``
  is stored as text until that join is provisioned).

##MVCC Rules
- MVCC rules should be counter checked after the desgin of the database.