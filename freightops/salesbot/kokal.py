"""The built-in CRM and TMS: FreightOps's own, separate copies of Kokal CRM and Kokal TMS, for managing what it collects.

They run inside this container, listen on localhost only and have no login of their own. The web app serves them at
/crm and /tms behind the FreightOps login. Shippers found here appear in the CRM, a won one becomes a customer in the
TMS, and an opt-out on either side stops both.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import Request
from fastapi.responses import Response, StreamingResponse

from .config import Settings
from .freight import desk
from .store import Store

log = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)  # an open CRM page asks for news every 5 seconds

BRIDGE = Path(__file__).resolve().with_name("kokal_bridge.mjs")
NAMES = ("crm", "tms")
# Links in emails and carriers' rate confirmations open without a login. Everything else needs one.
PUBLIC = {"crm": re.compile(r"t/o/[a-f0-9]{24}\.gif|t/c/[a-f0-9]{24}|u/[a-f0-9]{24}"), "tms": re.compile(r"rc/[A-Za-z0-9_-]{16,}")}
ABSOLUTE = re.compile(rb"""(["'`])/(?=(?:api|print)[/?$`"']|(?:styles\.css|app\.js)["'])""")
REQUEST_HEADERS = ("content-type", "content-length", "accept", "user-agent", "range", "if-none-match", "if-modified-since",
                   "x-forwarded-for", "x-forwarded-proto")
DROPPED = {"set-cookie", "connection", "keep-alive", "transfer-encoding", "server", "date"}
BATCH = 200
SENT = "l.name || '|' || l.company || '|' || l.email || '|' || l.phone || '|' || l.status || '|' || p.products || '|' ||" \
       " p.lanes || '|' || p.trailer || '|' || p.volume || '|' || p.email_basis || '|' || p.city || '|' || p.state"


class Kokal:
    def __init__(self, settings: Settings, store: Store, ports: tuple[int, int, int] = (3000, 3001, 3100)) -> None:
        self.settings, self.store = settings, store
        self.crm_port, self.bridge_port, self.tms_port = ports
        self.url = {"crm": f"http://127.0.0.1:{self.crm_port}", "tms": f"http://127.0.0.1:{self.tms_port}"}
        self.client = httpx.AsyncClient(timeout=httpx.Timeout(300, connect=5), trust_env=False)
        self.tasks: list[asyncio.Task[None]] = []

    @property
    def enabled(self) -> bool:
        return bool(self.settings.kokal_dir)

    # --- running them ---------------------------------------------------------

    def start(self) -> None:
        if self.enabled:
            self.tasks = [asyncio.create_task(job) for job in (self._run("crm"), self._run("tms"), self._keep_in_step())]

    async def stop(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.client.aclose()

    def _env(self, name: str) -> dict[str, str]:
        """Only what they need: none of FreightOps's keys."""
        base = self.settings.public_url or f"http://127.0.0.1:{self.settings.web_port}"
        env = {k: os.environ[k] for k in ("PATH", "HOME", "TZ") if k in os.environ}
        env |= {"NODE_ENV": "production", "KOKAL_NO_AUTH": "1", "HOST": "127.0.0.1", "PUBLIC_URL": f"{base}/{name}",
                "PORT": str(self.crm_port if name == "crm" else self.tms_port),
                "DATA_DIR": str(Path(self.settings.data_dir).resolve() / name)}
        return env | ({"BRIDGE_PORT": str(self.bridge_port)} if name == "crm" else {})

    async def _run(self, name: str) -> None:
        """Keep one of them running until FreightOps stops."""
        bridge = ("--import", BRIDGE.as_uri()) if name == "crm" else ()
        while True:
            process = await asyncio.create_subprocess_exec(
                "node", "--disable-warning=ExperimentalWarning", *bridge, "src/server.js",
                cwd=Path(self.settings.kokal_dir) / name, env=self._env(name))
            try:
                log.error("The %s stopped (exit %s). Starting it again.", name.upper(), await process.wait())
            finally:
                if process.returncode is None:
                    process.terminate()
                    await process.wait()
            await asyncio.sleep(5)

    # --- keeping them in step ---------------------------------------------------

    async def _keep_in_step(self) -> None:
        linked = failed = False
        while True:
            try:
                if not linked:
                    await self.link()
                    linked = True
                more = await self.sync()
                failed = False
            except (httpx.HTTPError, desk.FreightError) as exc:
                more = False
                if linked and not failed:  # said once; at start-up they need a few seconds
                    log.warning("The CRM did not take the latest changes, trying again: %s", exc)
                failed = linked
            await asyncio.sleep(0 if more else 30 if linked else 2)

    async def _json(self, method: str, url: str, body: Any = None) -> Any:
        response = await self.client.request(method, url, json=body)
        response.raise_for_status()
        return response.json()

    async def link(self) -> None:
        """Join this CRM to this TMS, so customers go across by themselves."""
        crm, tms = f"{self.url['crm']}/api/tms", f"{self.url['tms']}/api/crm"
        link: dict[str, str] = {"url": self.url["tms"]}
        if not ((await self._json("GET", crm))["connected"] and (await self._json("GET", tms))["connected"]):
            link["secret"] = (await self._json("POST", f"{tms}/secret"))["secret"]
        await self._json("PUT", crm, link)
        if self.settings.public_url:
            await self._json("PUT", tms, {"url": f"{self.settings.public_url}/crm"})

    async def sync(self) -> bool:
        """Send new and changed shippers and opt-outs to the CRM, and take back wins and unsubscribes. True: more to send."""
        rows = await desk._all(self.store, f"SELECT p.*, l.name, l.company, l.email, l.phone, l.status, {SENT} AS sent"
                               " FROM freight_prospects p JOIN leads l ON l.id = p.lead_id"
                               f" LEFT JOIN crm_sent c ON c.lead_id = p.lead_id WHERE c.sent IS NULL OR c.sent != {SENT}"
                               " ORDER BY p.lead_id LIMIT ?", BATCH)
        since = float((await self.store.get_settings()).get("crm_opt_outs_sent", 0))
        stops = await desk._all(self.store, "SELECT value, created_at FROM opt_outs WHERE created_at > ? ORDER BY created_at", since)
        answer = await self._json("POST", f"http://127.0.0.1:{self.bridge_port}/", {
            "prospects": [company(row) for row in rows], "stops": [s["value"] for s in stops if "." in s["value"]]})
        for row in rows:
            await self.store.db.execute("INSERT OR REPLACE INTO crm_sent (lead_id, sent) VALUES (?, ?)", (row["lead_id"], row["sent"]))
        await self.store.db.commit()
        if stops:
            await self.store.set_settings({"crm_opt_outs_sent": repr(stops[-1]["created_at"])})
        open_leads = {r["lead_id"] for r in await desk._all(self.store, f"{desk.JOINED} WHERE l.status NOT IN ('won', 'lost')")}
        for lead_id in open_leads & set(answer["customers"]):
            await desk.log(self.store, lead_id, "other", "won", "Made an active account in the CRM", by="crm")
        for email in answer["stops"]:
            if not await self.store.opted_out(email):
                await desk.opt_out(self.store, email, reason="stopped in the CRM")
        return len(rows) == BATCH

    # --- showing them -----------------------------------------------------------

    async def serve(self, name: str, path: str, request: Request) -> Response:
        """Pass a request on, and make the answer work under /crm or /tms. FreightOps's own cookie stays here."""
        url = f"{self.url[name]}/{quote(path)}" + (f"?{request.url.query}" if request.url.query else "")
        headers = {k: v for k in REQUEST_HEADERS if (v := request.headers.get(k))} | {"accept-encoding": "identity"}
        body = None if request.method in ("GET", "HEAD") else request.stream()
        try:
            upstream = await self.client.send(self.client.build_request(request.method, url, headers=headers, content=body), stream=True)
        except httpx.TransportError:
            return Response(f"The {name.upper()} is starting. Try again in a few seconds.", 503, {"Retry-After": "3"})
        out = {k: v for k, v in upstream.headers.items() if k not in DROPPED}
        if out.get("location", "").startswith("/"):
            out["location"] = f"/{name}{out['location']}"
        kind = out.get("content-type", "")
        if not ("text/html" in kind or "javascript" in kind or (name == "crm" and "json" in kind)):
            async def chunks():
                try:
                    async for chunk in upstream.aiter_raw():
                        yield chunk
                finally:
                    await upstream.aclose()
            return StreamingResponse(chunks(), upstream.status_code, out)
        try:
            content = await upstream.aread()
        finally:
            await upstream.aclose()
        if "json" in kind:
            content = content.replace(self.url["tms"].encode(), b"/tms")  # "Open in TMS" links
        else:
            content = ABSOLUTE.sub(rb"\1/" + name.encode() + rb"/", content)
        for header in ("content-length", "etag", "last-modified"):
            out.pop(header, None)
        return Response(content if request.method != "HEAD" else b"", upstream.status_code, out)


def company(row: dict[str, Any]) -> dict[str, Any]:
    """A prospect the way the CRM keeps it. Someone we may not email yet goes without the address, so no campaign can."""
    named = row["name"] and row["name"] != "Shipping manager"
    phone_first = desk.needs_consent(row)
    facts = {"Ships": row["products"], "Lanes": row["lanes"], "Trailer": row["trailer"], "Volume": row["volume"],
             "Contact": row["name"] if named and (phone_first or not row["email"]) else "", "Found in": row["source"],
             "Email": "Canada needs their consent first, so phone them" if phone_first and row["email"] else ""}
    country = {"US": "USA", "CA": "Canada"}.get(row["country"], row["country"])
    return {"id": row["lead_id"], "name": row["company"], "phone": row["phone"], "industry": row["products"], "size": row["size"],
            "location": ", ".join(filter(None, (row["city"], row["state"], country))), "status": row["status"],
            "notes": "\n".join(f"{k}: {v}" for k, v in facts.items() if v), "email": "" if phone_first else row["email"],
            "contact": row["name"] if named else "", "title": "" if named else "Shipping manager"}
