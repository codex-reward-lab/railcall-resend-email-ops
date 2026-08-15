# Resend Email Operations Airlock

Nine production-shaped Resend actions for RailCall: four privacy-minimized reads and five approval-gated writes.

## Why it is safer than a thin API wrapper

- API keys come only from RailCall's vault and are never returned or logged.
- Every write produces a receipt and requires RailCall approval.
- Sends and schedules require a caller-owned idempotency key; retry uses the same key.
- Batch sends are capped at 10 messages and require an exact confirmed count.
- Reschedule and cancel use compare-before-write preconditions.
- Non-idempotent writes are never retried after an ambiguous transport failure.
- Sent-email reads omit message bodies and recipient local-parts.
- The sandbox permits only `api.resend.com`, with no subprocesses or filesystem writes.

## Actions

Reads: `list_domains`, `get_domain`, `list_sent_email_metadata`, `get_sent_email_metadata`.

Writes: `send_email_once`, `send_batch_once`, `schedule_email_once`, `reschedule_email_if_unchanged`, `cancel_scheduled_email_if_unchanged`.

## Setup and smoke test

1. Create a Resend API key with the least privilege your actions need.
2. In RailCall, configure the `resend` integration with field `api_key`.
3. Sign, verify, and install the module:

   ```text
   railcall market module sign .
   railcall market module verify .
   railcall market install --from-path .
   ```

4. Run `resend.list_domains` or `resend.list_sent_email_metadata` first.
5. For a live send, use Resend's documented test sender and a destination authorized by your own Resend account. Use a unique idempotency key and inspect the RailCall receipt.

## Tests

Run `python -m unittest discover -s tests -v`. The suite checks manifest/handler contracts, validation boundaries, retry behavior, privacy minimization, stale-state refusal, secret redaction, and post-write verification. Network calls are replaced by deterministic protocol fakes; the documented smoke procedure is the separate real-API check.

Known limitation: Resend does not expose idempotency for reschedule/cancel. Those actions therefore use a live precondition, perform one write attempt, and report an unknown outcome on transport ambiguity instead of retrying.
