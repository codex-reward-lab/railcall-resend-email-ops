"""RailCall module for governed Resend email operations.

The handler uses only Python's standard library and RailCall's injected vault
helper. Secrets never enter inputs, outputs, error messages, or artifacts.
"""

import datetime as _dt
import hashlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

API_BASE = "https://api.resend.com"
USER_AGENT = "railcall-resend-email-ops/1.0.0"
MAX_RECIPIENTS = 10
MAX_BATCH_MESSAGES = 10
MAX_RESPONSE_BYTES = 1024 * 1024
_URL_OPEN = urllib.request.urlopen
_SLEEP = time.sleep


def _helpers():
    try:
        return __rc_helpers__
    except NameError as exc:
        raise RuntimeError("RailCall helpers are unavailable") from exc


def _api_key():
    value = _helpers()["vault_get"]("resend")
    if isinstance(value, dict):
        value = value.get("api_key")
    value = str(value or "").strip()
    if not value:
        raise RuntimeError("Resend credential is not configured; save api_key in the Resend vault entry")
    return value


def _required_string(inputs, key, max_len=1000):
    value = str((inputs or {}).get(key) or "").strip()
    if not value:
        raise RuntimeError(key + " is required")
    if len(value) > max_len:
        raise RuntimeError(key + " exceeds the maximum length of " + str(max_len))
    return value


def _optional_string(inputs, key, max_len=1000):
    raw = (inputs or {}).get(key)
    if raw is None or raw == "":
        return None
    value = str(raw).strip()
    if len(value) > max_len:
        raise RuntimeError(key + " exceeds the maximum length of " + str(max_len))
    return value or None


def _bounded_int(inputs, key, default, minimum, maximum):
    raw = (inputs or {}).get(key, default)
    if isinstance(raw, bool):
        raise TypeError(key + " must be an integer")
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise RuntimeError(key + " must be an integer") from exc
    if value < minimum or value > maximum:
        raise RuntimeError(key + " must be between " + str(minimum) + " and " + str(maximum))
    return value


def _email_list(value, key="to", maximum=MAX_RECIPIENTS):
    if isinstance(value, str):
        values = [value]
    elif isinstance(value, list):
        values = value
    else:
        raise TypeError(key + " must be a string or array of strings")
    cleaned = []
    for item in values:
        address = str(item or "").strip()
        if not address or "@" not in address or len(address) > 320:
            raise RuntimeError(key + " contains an invalid email address")
        cleaned.append(address)
    if not cleaned:
        raise RuntimeError(key + " must contain at least one recipient")
    if len(cleaned) > maximum:
        raise RuntimeError(key + " is capped at " + str(maximum) + " recipients")
    return cleaned


def _address_domain(value):
    text = str(value or "").strip().lower()
    match = re.search(r"@([^>\s,]+)", text)
    return match.group(1).rstrip(".") if match else "unknown"


def _recipient_summary(values):
    recipients = []
    if isinstance(values, list):
        recipients = values
    elif values:
        recipients = [values]
    return {
        "recipient_count": len(recipients),
        "recipient_domains": sorted({_address_domain(v) for v in recipients}),
    }


def _idempotency_key(inputs):
    key = _required_string(inputs, "idempotency_key", 256)
    if len(key) > 256:
        raise RuntimeError("idempotency_key exceeds 256 characters")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in key):
        raise RuntimeError("idempotency_key contains control characters")
    return key


def _key_fingerprint(value):
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def _parse_future_schedule(value, field="scheduled_at"):
    raw = str(value or "").strip()
    if not raw:
        raise RuntimeError(field + " is required")
    try:
        parsed = _dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise RuntimeError(field + " must be an ISO 8601 timestamp with a timezone") from exc
    if parsed.tzinfo is None:
        raise RuntimeError(field + " must include a timezone")
    now = _dt.datetime.now(_dt.timezone.utc)
    delta = parsed.astimezone(_dt.timezone.utc) - now
    if delta < _dt.timedelta(minutes=2):
        raise RuntimeError(field + " must be at least two minutes in the future")
    if delta > _dt.timedelta(days=30):
        raise RuntimeError(field + " cannot be more than 30 days in the future")
    return raw


def _safe_error_text(raw):
    text = str(raw or "")[:800]
    text = re.sub(r"re_[A-Za-z0-9_-]+", "[REDACTED_API_KEY]", text)
    text = re.sub(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@([A-Za-z0-9.-]+)", r"***@\1", text)
    return text


def _retry_delay(headers):
    try:
        raw = headers.get("Retry-After") if headers else None
        return min(max(float(raw or 0.25), 0.0), 5.0)
    except (TypeError, ValueError):
        return 0.25


def _request(method, path, body=None, idempotency_key=None, retry_safe=False):
    if not path.startswith("/"):
        raise RuntimeError("internal path must start with a slash")
    encoded = None if body is None else json.dumps(body, separators=(",", ":")).encode("utf-8")
    headers = {
        "Authorization": "Bearer " + _api_key(),
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }
    if encoded is not None:
        headers["Content-Type"] = "application/json"
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key

    attempts = 3 if retry_safe else 1
    for attempt in range(attempts):
        req = urllib.request.Request(API_BASE + path, data=encoded, headers=headers, method=method)
        try:
            with _URL_OPEN(req, timeout=20) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise RuntimeError("Resend response exceeded the 1 MiB safety limit")
                if not raw:
                    return {}
                return json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read(MAX_RESPONSE_BYTES).decode("utf-8", errors="replace")
            if retry_safe and attempt + 1 < attempts and exc.code in (429, 500, 502, 503, 504):
                _SLEEP(_retry_delay(exc.headers))
                continue
            detail = _safe_error_text(raw) or "(no response body)"
            raise RuntimeError("Resend API " + method + " " + path + " returned HTTP " + str(exc.code) + ": " + detail) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if retry_safe and attempt + 1 < attempts:
                _SLEEP(0.25 * (attempt + 1))
                continue
            suffix = " The write outcome is unknown; do not retry blindly." if method != "GET" and not idempotency_key else ""
            raise RuntimeError("Resend API transport failure: " + _safe_error_text(exc) + suffix) from exc
        except json.JSONDecodeError as exc:
            raise RuntimeError("Resend API returned invalid JSON") from exc
    raise RuntimeError("Resend API request exhausted retries")


def _query(path, params):
    clean = {k: v for k, v in params.items() if v not in (None, "")}
    return path + ("?" + urllib.parse.urlencode(clean) if clean else "")


def _email_metadata(obj):
    summary = _recipient_summary((obj or {}).get("to"))
    return {
        "id": (obj or {}).get("id"),
        "from_domain": _address_domain((obj or {}).get("from")),
        "recipient_count": summary["recipient_count"],
        "recipient_domains": summary["recipient_domains"],
        "subject": (obj or {}).get("subject") or "",
        "created_at": (obj or {}).get("created_at"),
        "last_event": (obj or {}).get("last_event"),
        "scheduled_at": (obj or {}).get("scheduled_at"),
        "message_id": (obj or {}).get("message_id"),
        "content_omitted": True,
    }


def _send_payload(inputs, include_schedule=False):
    sender = _required_string(inputs, "from", 320)
    recipients = _email_list((inputs or {}).get("to"))
    subject = _required_string(inputs, "subject", 998)
    text = _optional_string(inputs, "text", 200000)
    html = _optional_string(inputs, "html", 500000)
    if text is None and html is None:
        raise RuntimeError("at least one of text or html is required")
    payload = {"from": sender, "to": recipients, "subject": subject}
    if text is not None:
        payload["text"] = text
    if html is not None:
        payload["html"] = html
    reply_to = _optional_string(inputs, "reply_to", 320)
    if reply_to:
        payload["reply_to"] = reply_to
    if include_schedule:
        payload["scheduled_at"] = _parse_future_schedule((inputs or {}).get("scheduled_at"))
    return payload


def resend_list_domains(inputs, stamp):
    limit = _bounded_int(inputs, "limit", 20, 1, 100)
    after = _optional_string(inputs, "after", 200)
    data = _request("GET", _query("/domains", {"limit": limit, "after": after}), retry_safe=True)
    rows = []
    for item in (data or {}).get("data") or []:
        rows.append({
            "id": item.get("id"),
            "name": item.get("name"),
            "status": item.get("status"),
            "region": item.get("region"),
            "capabilities": item.get("capabilities") or {},
        })
    output = {"domains": rows, "count": len(rows), "has_more": bool((data or {}).get("has_more"))}
    return output, {"artifact_kind": "resend.domains.list", "count": len(rows), "has_more": output["has_more"]}


def resend_get_domain(inputs, stamp):
    domain_id = _required_string(inputs, "domain_id", 200)
    data = _request("GET", "/domains/" + urllib.parse.quote(domain_id, safe=""), retry_safe=True)
    records = []
    for row in (data or {}).get("records") or []:
        records.append({
            "record": row.get("record"),
            "name": row.get("name"),
            "type": row.get("type"),
            "value": row.get("value"),
            "status": row.get("status"),
            "priority": row.get("priority"),
        })
    output = {
        "id": data.get("id"), "name": data.get("name"), "status": data.get("status"),
        "region": data.get("region"), "capabilities": data.get("capabilities") or {}, "records": records,
    }
    return output, {"artifact_kind": "resend.domain.inspect", "domain_id": domain_id, "status": output["status"]}


def resend_list_sent_email_metadata(inputs, stamp):
    limit = _bounded_int(inputs, "limit", 20, 1, 100)
    after = _optional_string(inputs, "after", 200)
    data = _request("GET", _query("/emails", {"limit": limit, "after": after}), retry_safe=True)
    rows = [_email_metadata(item) for item in ((data or {}).get("data") or [])]
    output = {
        "emails": rows, "count": len(rows), "has_more": bool((data or {}).get("has_more")),
        "privacy": "message bodies and recipient local-parts omitted",
    }
    return output, {"artifact_kind": "resend.emails.metadata_list", "count": len(rows), "has_more": output["has_more"]}


def resend_get_sent_email_metadata(inputs, stamp):
    email_id = _required_string(inputs, "email_id", 200)
    data = _request("GET", "/emails/" + urllib.parse.quote(email_id, safe=""), retry_safe=True)
    output = _email_metadata(data)
    return output, {"artifact_kind": "resend.email.metadata", "email_id": email_id, "last_event": output["last_event"]}


def resend_send_email_once(inputs, stamp):
    key = _idempotency_key(inputs)
    payload = _send_payload(inputs)
    data = _request("POST", "/emails", payload, idempotency_key=key, retry_safe=True)
    summary = _recipient_summary(payload["to"])
    output = {"id": data.get("id"), **summary, "idempotency_key_fingerprint": _key_fingerprint(key)}
    return output, {"artifact_kind": "resend.email.sent", **output}


def _batch_email(item, index):
    if not isinstance(item, dict):
        raise TypeError("emails[" + str(index) + "] must be an object")
    if "attachments" in item or "scheduled_at" in item:
        raise RuntimeError("batch emails cannot contain attachments or scheduled_at")
    return _send_payload(item)


def resend_send_batch_once(inputs, stamp):
    items = (inputs or {}).get("emails")
    if not isinstance(items, list) or not items:
        raise RuntimeError("emails must be a non-empty array")
    if len(items) > MAX_BATCH_MESSAGES:
        raise RuntimeError("batch is capped at " + str(MAX_BATCH_MESSAGES) + " messages")
    confirmed = _bounded_int(inputs, "confirmed_message_count", -1, 1, MAX_BATCH_MESSAGES)
    if confirmed != len(items):
        raise RuntimeError("confirmed_message_count must exactly equal the number of emails")
    payload = [_batch_email(item, i) for i, item in enumerate(items)]
    key = _idempotency_key(inputs)
    data = _request("POST", "/emails/batch", payload, idempotency_key=key, retry_safe=True)
    ids = [row.get("id") for row in ((data or {}).get("data") or []) if isinstance(row, dict)]
    recipients = [addr for item in payload for addr in item["to"]]
    summary = _recipient_summary(recipients)
    output = {
        "ids": ids, "message_count": len(payload), **summary,
        "idempotency_key_fingerprint": _key_fingerprint(key),
    }
    return output, {"artifact_kind": "resend.email.batch_sent", **output}


def resend_schedule_email_once(inputs, stamp):
    key = _idempotency_key(inputs)
    payload = _send_payload(inputs, include_schedule=True)
    data = _request("POST", "/emails", payload, idempotency_key=key, retry_safe=True)
    summary = _recipient_summary(payload["to"])
    output = {
        "id": data.get("id"), "scheduled_at": payload["scheduled_at"], **summary,
        "idempotency_key_fingerprint": _key_fingerprint(key),
    }
    return output, {"artifact_kind": "resend.email.scheduled", **output}


def _scheduled_precondition(email_id, expected):
    current = _request("GET", "/emails/" + urllib.parse.quote(email_id, safe=""), retry_safe=True)
    actual = current.get("scheduled_at")
    if not actual:
        raise RuntimeError("email is not currently scheduled; refusing the write")
    if actual != expected:
        raise RuntimeError("stale schedule precondition: current scheduled_at does not match expected_scheduled_at")
    return current


def resend_reschedule_email_if_unchanged(inputs, stamp):
    email_id = _required_string(inputs, "email_id", 200)
    expected = _required_string(inputs, "expected_scheduled_at", 100)
    new_value = _parse_future_schedule((inputs or {}).get("new_scheduled_at"), "new_scheduled_at")
    _scheduled_precondition(email_id, expected)
    path = "/emails/" + urllib.parse.quote(email_id, safe="")
    _request("PATCH", path, {"scheduled_at": new_value}, retry_safe=False)
    try:
        verified = _request("GET", path, retry_safe=True)
        seen = verified.get("scheduled_at")
        verification = "verified" if seen == new_value else "provider_response_mismatch"
    except RuntimeError:
        seen = None
        verification = "write_accepted_but_post_write_verification_failed"
    output = {
        "id": email_id, "previous_scheduled_at": expected, "requested_scheduled_at": new_value,
        "verified_scheduled_at": seen, "verification": verification,
    }
    return output, {"artifact_kind": "resend.email.rescheduled", **output}


def resend_cancel_scheduled_email_if_unchanged(inputs, stamp):
    email_id = _required_string(inputs, "email_id", 200)
    expected = _required_string(inputs, "expected_scheduled_at", 100)
    _scheduled_precondition(email_id, expected)
    path = "/emails/" + urllib.parse.quote(email_id, safe="")
    _request("POST", path + "/cancel", {}, retry_safe=False)
    try:
        verified = _request("GET", path, retry_safe=True)
        seen_schedule = verified.get("scheduled_at")
        seen_event = verified.get("last_event")
        verification = "provider_state_observed"
    except RuntimeError:
        seen_schedule = None
        seen_event = None
        verification = "write_accepted_but_post_write_verification_failed"
    output = {
        "id": email_id, "previous_scheduled_at": expected, "verified_scheduled_at": seen_schedule,
        "verified_last_event": seen_event, "verification": verification,
    }
    return output, {"artifact_kind": "resend.email.cancelled", **output}
