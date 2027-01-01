"""Quo (formerly OpenPhone): texts go out from the owner's number, and calls and texts with prospects are logged here.

Quo API 2026-03-30: https://www.quo.com/docs/2026-03-30/introduction. Calls are made in the Quo app; its webhook tells us
how they went. Only people on the prospect list are recorded.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import re
import time
from typing import Any

import httpx

from ..config import Settings
from ..freight import desk
from ..store import Store
from .base import ToolError

log = logging.getLogger(__name__)
API = "https://api.quo.com"
HEADERS = {"Quo-Api-Version": "2026-03-30"}
EVENTS = ["message.received", "message.optedout", "call.completed", "call.summary.completed", "call.voicemail.completed"]
STOP = {"stop", "stopall", "unsubscribe", "cancel", "end", "quit", "revoke", "optout"}
MAX_AGE = 300  # seconds a signed delivery stays valid


async def _call(settings: Settings, method: str, path: str, **kwargs: Any) -> Any:
    if not settings.quo_api_key:
        raise ToolError("Quo is not connected. Add its API key in Settings.")
    async with httpx.AsyncClient(base_url=API, timeout=30, headers=HEADERS | {"Authorization": settings.quo_api_key}) as client:
        for wait in (1, 2, 4, 0):
            try:
                response = await client.request(method, path, **kwargs)
            except httpx.HTTPError as exc:
                raise ToolError(f"Could not reach Quo: {type(exc).__name__}") from exc
            if response.status_code != 429 or not wait:
                break
            await asyncio.sleep(wait)
    if response.status_code == 401:
        raise ToolError("Quo did not accept the API key. Copy it again from Quo: workspace settings, API.")
    if response.is_error:
        try:
            body = response.json()
            problem = f"{body.get('title', '')}: {body.get('message', '')}"
        except ValueError:
            problem = response.text[:200]
        error = ToolError(f"Quo error {response.status_code}. {problem}"[:400])
        error.status = response.status_code  # type: ignore[attr-defined]
        raise error
    return response.json() if response.content else {}


def e164(number: str) -> str:
    digits = re.sub(r"\D", "", number)
    if len(digits) == 10:
        digits = "1" + digits
    elif not number.strip().startswith("+") and not (len(digits) == 11 and digits[0] == "1"):
        digits = ""
    if not 8 <= len(digits) <= 15:
        raise ToolError(f"{number!r} is not a phone number. Use one like +15551234567.")
    return f"+{digits}"


async def _numbers(settings: Settings) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    after = None
    while True:
        page = await _call(settings, "GET", "/phone-numbers", params={"limit": 50} | ({"after": after} if after else {}))
        found += page["data"]
        after = page.get("nextCursor")
        if not after:
            return found


def _ours(settings: Settings, numbers: list[dict[str, Any]]) -> dict[str, Any]:
    """The number texts go out from."""
    listed = ", ".join(f"{n['phoneNumber']} ({n['name']})" for n in numbers)
    if settings.quo_number:
        wanted = e164(settings.quo_number)
        for number in numbers:
            if number["phoneNumber"] == wanted:
                return number
        raise ToolError(f"{wanted} is not in your Quo workspace. It has: {listed or 'no numbers'}.")
    if len(numbers) != 1:
        raise ToolError(f"Choose the number to text from in Settings, Quo: {listed}." if numbers else "Your Quo workspace has no numbers yet.")
    return numbers[0]


async def send(settings: Settings, payload: dict[str, Any]) -> str:
    to = e164(payload["to"])
    ours = _ours(settings, await _numbers(settings))
    await _call(settings, "POST", "/messages", json={"content": payload["body"][:1600], "from": ours["id"], "to": [to]})
    return f"Text sent to {to} from {ours['phoneNumber']}."


# --- the webhook ------------------------------------------------------------


async def _saved(store: Store) -> dict[str, str]:
    return json.loads((await store.get_settings()).get("quo_webhook", "{}"))


async def connect(settings: Settings, store: Store) -> str:
    """Check the key and number, and have Quo report calls and texts here. Safe to repeat."""
    numbers = await _numbers(settings)
    try:
        ours = _ours(settings, numbers)
        sending = f"Texts go out from {ours['phoneNumber']}."
    except ToolError as exc:
        if settings.quo_number or not numbers:
            raise
        ours, sending = None, str(exc)
    if not settings.public_url.startswith("https://"):
        return f"Connected. {sending} Calls and texts are not logged until this server has a public https address."
    url = f"{settings.public_url.rstrip('/')}/hooks/quo"
    want = {"url": url, "number": ours["id"] if ours and settings.quo_number else "*",
            "account": hashlib.sha256(settings.quo_api_key.encode()).hexdigest()}
    hooks = [h for h in (await _call(settings, "GET", "/webhooks"))["data"] if h["url"] == url]
    saved = await _saved(store)
    if not (saved.items() >= want.items() and any(h["id"] == saved["id"] and h["status"] == "enabled" for h in hooks)):
        for hook in hooks:  # ours from before: their signing key is only shown once
            await _call(settings, "DELETE", f"/webhooks/{hook['id']}")
        body = {"url": url, "label": "FreightOps", "events": EVENTS, "resourceIds": [want["number"]]}
        try:
            made = await _call(settings, "POST", "/webhooks", json=body)
        except ToolError as exc:
            if getattr(exc, "status", 0) != 400:
                raise
            # message.optedout is documented but not in the API's own list of events. A STOP text is caught either way.
            made = await _call(settings, "POST", "/webhooks", json=body | {"events": [e for e in EVENTS if e != "message.optedout"]})
        await store.set_settings({"quo_webhook": json.dumps(want | {"id": made["data"]["id"], "key": made["data"]["key"]})})
    return f"Connected. {sending} Calls and texts with your prospects are logged here."


async def disconnect(settings: Settings, store: Store) -> None:
    """Take our webhook out of Quo before the key is removed here."""
    saved = await _saved(store)
    if saved.get("id") and settings.quo_api_key:
        try:
            await _call(settings, "DELETE", f"/webhooks/{saved['id']}")
        except ToolError as exc:
            log.warning("The webhook stays in Quo, delete it there: %s", exc)
    await store.set_settings({"quo_webhook": None})


def signed(key: str, headers: Any, raw: bytes) -> bool:
    """Whether Quo sent this, just now."""
    delivery, stamp = headers.get("webhook-id", ""), headers.get("webhook-timestamp", "")
    if not key or not delivery or not re.fullmatch(r"\d{1,12}", stamp) or abs(time.time() - int(stamp)) > MAX_AGE:
        return False
    secret = base64.b64decode(key.removeprefix("whsec_"))
    expected = base64.b64encode(hmac.new(secret, f"{delivery}.{stamp}.".encode() + raw, hashlib.sha256).digest())
    given = [part[3:] for part in headers.get("webhook-signature", "").split() if part.startswith("v1,")]
    return any(hmac.compare_digest(expected, g.encode()) for g in given)


async def receive(store: Store, headers: Any, raw: bytes) -> bool:
    """Record one delivery. False: it is not from Quo."""
    if not signed((await _saved(store)).get("key", ""), headers, raw):
        return False
    delivery, now = headers["webhook-id"], time.time()
    await store.db.execute("DELETE FROM quo_deliveries WHERE at < ?", (now - 3 * 86400,))
    added = await store.db.execute("INSERT OR IGNORE INTO quo_deliveries (id, at) VALUES (?, ?)", (delivery, now))
    await store.db.commit()
    if added.rowcount:
        try:
            await _record(store, json.loads(raw))
        except Exception:
            await store.db.execute("DELETE FROM quo_deliveries WHERE id = ?", (delivery,))  # Quo sends it again
            await store.db.commit()
            raise
    return True


async def _record(store: Store, event: dict[str, Any]) -> None:
    kind, data = event.get("type", ""), event.get("data") or {}
    it, context = data.get("resource") or {}, data.get("context") or {}
    if kind == "message.optedout":
        await desk.opt_out(store, it["phoneNumber"], reason="opted out of texts in Quo")
        return
    if kind == "message.received":
        sender, text = context.get("senderIdentifier") or "", (it.get("text") or "").strip()
        if re.sub(r"[^a-z]", "", text.lower()) in STOP:
            if len(re.sub(r"\D", "", sender)) >= 10:
                await desk.opt_out(store, sender, reason="texted STOP")
        elif row := await desk.by_phone(store, sender):
            await _heard(store, row, "other", f"Text from them: {text[:500] or 'a picture'}")
        return
    outside = (context.get("participants") or {}).get("external") or []
    row = await desk.by_phone(store, outside[0]) if len(outside) == 1 else None
    if not row:
        return
    if kind == "call.completed":
        length = it.get("duration") or 0
        spoke = f"{max(1, round(length / 60))} min" if length else ""
        answered = it.get("status") in ("answered", "ai-handled", "forwarded")
        if it.get("direction") == "incoming":
            if answered:
                await desk.touch(store, row["lead_id"], "other", "called_us", f"They called us, {spoke}".rstrip(", "), "quo")
            else:
                await desk.touch(store, row["lead_id"], "other", "missed_call", "Missed call from them", "quo", due=True)
        elif await desk.called_today(store, row["lead_id"]):
            pass  # the owner was quicker and already said how this call went
        elif answered:  # a person or their voicemail: Quo can't tell, so the owner says how it went
            await desk.touch(store, row["lead_id"], "call", "called", f"Called, {spoke}".rstrip(", "), "quo")
        elif it.get("status") in ("unanswered", "abandoned"):
            if row["status"] in ("won", "lost"):
                await desk.touch(store, row["lead_id"], "call", "no_answer", by="quo")
            else:
                await desk.log(store, row["lead_id"], "call", "no_answer", by="quo")
    elif kind == "call.summary.completed" and it.get("summary"):
        later = f" Next: {' '.join(it['nextSteps'])}" if it.get("nextSteps") else ""
        await desk.update(store, row["lead_id"], note=f"Call, Quo's summary {desk.today()}: {' '.join(it['summary'])}{later}"[:1500])
    elif kind == "call.voicemail.completed" and it.get("direction") == "incoming":
        await desk.touch(store, row["lead_id"], "other", "voicemail_from_them",
                         f"Voicemail from them: {(it.get('transcript') or 'listen to it in Quo')[:1000]}", "quo", due=True)


async def _heard(store: Store, row: dict[str, Any], channel: str, note: str) -> None:
    if row["status"] in ("won", "lost"):
        await desk.touch(store, row["lead_id"], channel, "replied", note, "quo")
    else:
        await desk.log(store, row["lead_id"], channel, "replied", note, desk.today().isoformat(), "quo")
