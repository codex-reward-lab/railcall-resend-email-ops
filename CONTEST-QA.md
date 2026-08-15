# Contest QA record

This file is completed before submission. It records literal rubric coverage,
adversarial findings, real-API smoke evidence, clean-install timing, public-link
checks, and payout/eligibility verification. No claim is marked passed without
evidence.

## RailCall rubric

- [ ] Clean install and first read complete in under five minutes
- [ ] Nine actions exercise real Resend endpoints
- [x] Every write has approval and receipt semantics
- [x] Idempotency, secrets, PII, rate limits, and ambiguous writes reviewed
- [x] README remains at or below 500 words
- [x] Public repository and Actions links return HTTP 200
- [ ] Marketplace lint has zero errors and zero warnings
- [x] Module signature verifies after the final file change
- [ ] Live Resend smoke test completed without sending unsolicited email

## Adversarial review

- [x] Literal requirements checked line by line
- [x] Strong-competitor comparison updated
- [x] Rejection risks enumerated and corrected
- [x] Reproducibility verified from a clean directory
- [x] No secrets, credentials, or personal data in repository/history/logs
- [x] Mexico eligibility and Freelancer payout path reconfirmed

## Evidence and remaining gates (2026-08-15)

- A fresh `railcall market install --from-path` verified the v2 tree signature
  and copied the module into the Station module directory. The running-Studio
  reload was intentionally skipped; it is not evidence of a failed install.
- Unit tests cover all nine contracts, validation boundaries, redaction,
  idempotency, retry policy, batch caps, and stale-write preconditions. Ruff and
  the public GitHub Actions workflow pass.
- The manifest declares approval and receipt semantics for every write. Reads
  return operational metadata only; bodies and recipient local-parts are omitted.
- README is 295 words. The public repository and Actions run were checked without
  an authenticated session.
- The implementation was compared with Resend's official API paths and SDK.
  Live provider calls remain deliberately unchecked until a human creates a free
  Resend account and enters its key into the local vault without exposing it.
- Remote Marketplace lint is unchecked: the public endpoint was intercepted by
  its WAF before application processing. It must be run through the official,
  authenticated publisher path instead of bypassing that control.
- Freelancer's current restricted-country list does not include Mexico. Its
  withdrawal documentation says method availability depends on country and that
  KYC is required; PayPal has a US$50 minimum. Final availability must still be
  confirmed inside the owner's account before submission.

## Rejection risks

1. A strong entry will include a real-provider smoke test and timed install; ours
   must not be submitted before those two checks pass.
2. Marketplace lint/review may surface schema expectations unavailable through
   the WAF-blocked unauthenticated endpoint; fix every reported item before entry.
3. A generic email wrapper would be weak. This module instead combines bounded
   batches, explicit idempotency, PII-minimized reads, approval-gated writes, and
   optimistic concurrency for destructive schedule changes.
4. A payout route that only appears after KYC is still a risk. Do not represent a
   prize as earned or collected until it is awarded and withdrawn.
