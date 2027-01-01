"""Email (SMTP), texts (Quo) and changes in connected apps, gated by the human approval queue."""

from __future__ import annotations

import asyncio
import smtplib
from email.message import EmailMessage
from typing import Any

from ..config import Settings
from ..freight import desk
from ..store import Store
from . import apps, quo
from .base import Tool, ToolContext, ToolError, schema, string


def _send_email_sync(settings: Settings, to: str, subject: str, body: str) -> None:
    msg = EmailMessage()
    msg["From"] = settings.smtp_from or settings.smtp_user
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    if settings.smtp_port == 465:
        with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=30) as smtp:
            if settings.smtp_user:
                smtp.login(settings.smtp_user, settings.smtp_password)
            smtp.send_message(msg)
    else:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30) as smtp:
            smtp.starttls()
            if settings.smtp_user:
                smtp.login(settings.smtp_user, settings.smtp_password)
            smtp.send_message(msg)


async def deliver_email(settings: Settings, payload: dict[str, Any]) -> str:
    if not settings.smtp_host:
        raise ToolError("Email is not configured (set SMTP_HOST and related settings).")
    await asyncio.to_thread(_send_email_sync, settings, payload["to"], payload["subject"], payload["body"])
    return f"Email sent to {payload['to']}."


DELIVERERS = {"email": deliver_email, "sms": quo.send}


async def queue_or_send(kind: str, payload: dict[str, Any], ctx: ToolContext) -> str:
    if await ctx.store.opted_out(payload["to"]):
        raise ToolError(f"{payload['to']} asked not to be contacted.")
    if ctx.settings.require_approval:
        action_id = await ctx.store.add_pending(kind, payload, ctx.agent_name)
        return (
            f"Queued {kind} to {payload['to']} for human approval as action #{action_id}. "
            "It will be sent once the owner approves it."
        )
    return await execute_action(ctx.settings, ctx.store, kind, payload)


async def execute_action(settings: Settings, store: Store, kind: str, payload: dict[str, Any]) -> str:
    """Send an email or text, unless they opted out while it waited. Freight emails are checked and logged."""
    if kind == "app":
        return f"{payload['to']}: {(await apps.use(store, payload['app'], payload['tool'], payload['arguments']))[:1500]}"
    if await store.opted_out(payload["to"]):
        raise ToolError(f"{payload['to']} asked not to be contacted.")
    lead_id = payload.get("lead_id")
    if lead_id:
        await desk.before_send(store, settings, payload)
    result = await DELIVERERS[kind](settings, payload)
    if lead_id:
        await desk.log(store, lead_id, "email", "sent", payload["subject"])
    elif kind == "sms" and (row := await desk.by_phone(store, payload["to"])):
        await desk.touch(store, row["lead_id"], "other", "sent", f"Text: {payload['body'][:500]}", "quo")
    return result


async def _send_email(args: dict[str, Any], ctx: ToolContext) -> str:
    payload = {"to": args["to"], "subject": args["subject"], "body": args["body"]}
    return await queue_or_send("email", payload, ctx)


async def _send_sms(args: dict[str, Any], ctx: ToolContext) -> str:
    return await queue_or_send("sms", {"to": args["to"], "body": args["body"]}, ctx)


SEND_EMAIL = Tool(
    "send_email",
    "Send an email. May be queued for the owner's approval before it goes out.",
    schema(
        {"to": string("Recipient email address"), "subject": string("Subject line"), "body": string("Plain-text body")},
        ["to", "subject", "body"],
    ),
    _send_email,
)

SEND_SMS = Tool(
    "send_sms",
    "Send a text message from the owner's Quo number. Only to someone who texted first or agreed to get texts, never a cold "
    "text. May be queued for the owner's approval before it goes out.",
    schema(
        {"to": string("Recipient phone number in E.164 format, e.g. +15551234567"), "body": string("Message text")},
        ["to", "body"],
    ),
    _send_sms,
)
