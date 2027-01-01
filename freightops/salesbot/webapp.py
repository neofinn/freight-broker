"""Web front-end: chat with the Manager and manage the team from a browser."""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import hashlib
import hmac
import logging
import os
import html
import re
import secrets
import time
from contextlib import asynccontextmanager
from importlib import resources
from typing import Any, Literal

import httpx
from fastapi import Body, Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel

from .agents import Team
from . import freight
from .apps import AppSpec
from .apps.icons import icon_png
from .apps.native import project_zip
from .apps.pwa import SERVICE_WORKER, head_tags, manifest
from .commands import run_command
from .connections import PROVIDER_LABELS
from .freight import desk, sources
from . import updates
from .kokal import NAMES as KOKAL, PUBLIC, Kokal
from .llm import Message
from .llm.hunter import hunt, load_hunt
from .media.video import from_dict as video_from_dict
from .media.video import render_mp4

from .tools import ToolContext, ToolError, apps, openclaw, quo
from .tools.freight import send_batch

log = logging.getLogger(__name__)
COOKIE = "salesbot_token"
PKCE_COOKIE = "salesbot_or_verifier"
OPENROUTER_AUTH = "https://openrouter.ai/auth"
OPENROUTER_KEYS = "https://openrouter.ai/api/v1/auth/keys"
CHAT_ID = "web"
CHAT_WAIT = 25  # seconds one chat request waits for the reply

LOGIN_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>FreightOps</title>
<style>body{font:15px system-ui,sans-serif;display:grid;place-items:center;min-height:100vh;margin:0;
background:#f6f7f9;color:#1b1f24}form{background:#fff;padding:28px;border-radius:12px;
box-shadow:0 1px 3px #0002;display:grid;gap:12px;width:min(320px,90vw)}input,button{font:inherit;
padding:10px;border-radius:8px;border:1px solid #ccd}button{background:#2457d6;color:#fff;border:0}
p{color:#b42318;margin:0}</style></head><body><form method="post" action="/login">
<h2 style="margin:0">FreightOps</h2>{error}<input type="hidden" name="next" value="{next}"><input type="password" name="token" placeholder="Access token"
autofocus required><button>Sign in</button></form></body></html>"""


class ChatIn(BaseModel):
    text: str


class HireIn(BaseModel):
    job_description: str


class TeamIn(BaseModel):
    name: str
    description: str = ""


class TeamMemberIn(BaseModel):
    agent: str


class TestIn(BaseModel):
    provider: str


class AppIn(BaseModel):
    kind: str
    ref: str
    values: dict[str, str] = {}


class FindIn(BaseModel):
    source: str
    product: str
    state: str = ""
    limit: int = 50


class TouchIn(BaseModel):
    lead_id: int
    outcome: str
    note: str = ""
    follow_up: str = ""


class BatchIn(BaseModel):
    subject: str
    body: str
    limit: int = 25


class IdsIn(BaseModel):
    ids: list[int]


class AutoIn(BaseModel):
    auto: bool


class LessonIn(BaseModel):
    lesson: str


def create_app(team: Team, kokal: Kokal | None = None) -> FastAPI:
    token = team.settings.web_token
    kokal = kokal or Kokal(team.settings, team.store)

    async def hunt_daily() -> None:
        """Refresh the free API hunter's picks once a day while the router is in use."""
        while True:
            await asyncio.sleep(60)
            last = load_hunt(team.settings).get("hunted_at")
            if "router" in team.settings.default_model or not last:
                try:
                    stamp = time.mktime(time.strptime(last, "%Y-%m-%d %H:%M UTC")) if last else 0
                    if time.time() - stamp > 86400:
                        await hunt(team.settings, team.gateway)
                except Exception:  # never let the background job take the app down
                    logging.getLogger(__name__).exception("free API hunt failed")
            await asyncio.sleep(3600)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await team.store.open()
        await team.load_settings()
        await team.refresh_freight()
        task = asyncio.create_task(hunt_daily())
        kokal.use(team.settings)
        kokal.start()
        yield
        task.cancel()
        await kokal.stop()
        await team.store.close()

    app = FastAPI(title="FreightOps", lifespan=lifespan, docs_url=None, redoc_url=None)

    def authorized(request: Request) -> bool:
        if not token:
            return True
        supplied = request.cookies.get(COOKIE) or request.headers.get("authorization", "").removeprefix("Bearer ")
        return hmac.compare_digest(supplied.encode(), token.encode())

    def require_auth(request: Request) -> None:
        if not authorized(request):
            raise HTTPException(status_code=401, detail="Not signed in")

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request) -> Any:
        if not authorized(request):
            return HTMLResponse(login_page())
        return HTMLResponse(resources.files("salesbot").joinpath("web/index.html").read_text())

    def login_page(error: str = "", next_path: str = "/") -> str:
        return LOGIN_PAGE.replace("{error}", error).replace("{next}", next_path)

    @app.post("/login")
    async def login(token_in: str = Form(alias="token"), next_path: str = Form("/", alias="next")) -> Any:
        # Only redirect within this site.
        next_path = next_path if re.fullmatch(r"/[A-Za-z0-9/_-]*", next_path or "") else "/"
        if not token or not hmac.compare_digest(token_in.encode(), token.encode()):
            return HTMLResponse(login_page("<p>Wrong token.</p>", next_path), status_code=401)
        resp = RedirectResponse(next_path, status_code=303)
        resp.set_cookie(COOKIE, token, httponly=True, samesite="lax", max_age=60 * 60 * 24 * 30)
        return resp

    # --- the built-in CRM and TMS ------------------------------------------------

    async def manage(path: str, request: Request) -> Any:
        name = request.url.path.split("/")[1]
        if not kokal.enabled:
            raise HTTPException(status_code=404, detail=f"The {name.upper()} is not installed here")
        if not authorized(request) and not PUBLIC[name].fullmatch(path):
            if request.method == "GET" and not path:
                return HTMLResponse(login_page(next_path=f"/{name}/"))
            raise HTTPException(status_code=401, detail="Not signed in")
        return await kokal.serve(name, path, request)

    for name in KOKAL:
        app.add_api_route(f"/{name}/{{path:path}}", manage, methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"], response_model=None)

    # --- mobile apps: instant install (web app) and native projects ------------

    async def app_spec(slug: str) -> AppSpec:
        data = await team.store.get_app(slug)
        if data is None:
            raise HTTPException(status_code=404, detail="No such app")
        return AppSpec.from_dict(data)

    @app.get("/sw.js")
    async def service_worker() -> Response:
        return Response(SERVICE_WORKER, media_type="application/javascript", headers={"Service-Worker-Allowed": "/"})

    @app.get("/app/{slug}/manifest.webmanifest")
    async def app_manifest(slug: str) -> JSONResponse:
        return JSONResponse(manifest(await app_spec(slug)), media_type="application/manifest+json")

    @app.get("/app/{slug}/icon-{size}.png")
    async def app_icon(slug: str, size: int) -> Response:
        if size not in (180, 192, 512):
            raise HTTPException(status_code=404)
        spec = await app_spec(slug)
        return Response(icon_png(size, spec.color, spec.letter), media_type="image/png",
                        headers={"Cache-Control": "public, max-age=3600"})

    @app.get("/app/{slug}", response_class=HTMLResponse)
    async def app_page(slug: str, request: Request) -> Any:
        """The team's web app, branded and installable as this business's app."""
        spec = await app_spec(slug)
        tags = head_tags(spec)
        if not authorized(request):
            return HTMLResponse(login_page(next_path=f"/app/{slug}").replace("<title>FreightOps</title>", tags))
        page = resources.files("salesbot").joinpath("web/index.html").read_text()
        page = re.sub(r"<title>.*?</title>", "", page, count=1).replace("</head>", tags + "</head>", 1)
        return HTMLResponse(page.replace("<h1>FreightOps</h1>", f"<h1>{html.escape(spec.name)}</h1>", 1))

    @app.post("/logout")
    async def logout() -> Any:
        resp = RedirectResponse("/", status_code=303)
        resp.delete_cookie(COOKIE)
        return resp

    api = [Depends(require_auth)]

    @app.get("/api/history", dependencies=api)
    async def history() -> list[dict[str, str]]:
        return [{"role": r, "text": t} for r, t in await team.store.recent_chat(CHAT_ID, limit=100)]

    @app.post("/api/refine", dependencies=api)
    async def refine(body: ChatIn) -> dict[str, str]:
        text = body.text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="Empty message")
        try:
            return {"prompt": await team.refine(text, CHAT_ID)}
        except Exception as exc:  # the owner can always send the original
            log.exception("refine failed")
            raise HTTPException(status_code=502, detail=f"Couldn't refine: {exc}") from exc

    @app.post("/api/chat", dependencies=api)
    async def chat(body: ChatIn) -> dict[str, str]:
        text = body.text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="Empty message")

        async def work() -> str:
            try:
                reply = await run_command(team, CHAT_ID, text)
                return await team.handle(CHAT_ID, text) if reply is None else reply
            except Exception as exc:
                log.exception("chat failed")
                return f"Something went wrong: {type(exc).__name__}: {exc}"

        job = secrets.token_hex(8)
        jobs[job] = asyncio.create_task(work())
        return await answer(job)

    # Browsing takes minutes, longer than a browser or proxy keeps one request open. So the page asks again until the
    # reply is there, and the work goes on if the page is closed.
    jobs: dict[str, asyncio.Task[str]] = {}

    async def answer(job: str) -> dict[str, str]:
        done, _ = await asyncio.wait([jobs[job]], timeout=CHAT_WAIT)
        if not done:
            return {"job": job}
        asyncio.get_running_loop().call_later(120, jobs.pop, job, None)  # in case this answer is lost on the way
        return {"reply": jobs[job].result()}

    @app.get("/api/chat/{job}", dependencies=api)
    async def chat_reply(job: str) -> dict[str, str]:
        if job not in jobs:
            raise HTTPException(status_code=404, detail="FreightOps restarted while it was working on this. Send it again.")
        return await answer(job)

    @app.get("/api/team", dependencies=api)
    async def roster() -> list[dict[str, Any]]:
        return [
            {"name": b.name, "role": b.role, "model": b.model, "tools": b.tools} for b in await team.roster()
        ]

    @app.get("/api/teams", dependencies=api)
    async def teams() -> list[dict[str, Any]]:
        return [
            {"name": t["name"], "description": t["description"],
             "members": [b.name for b in await team.store.list_team_agents(t["name"])]}
            for t in await team.store.list_teams()
        ]

    @app.post("/api/teams", dependencies=api)
    async def add_team(body: TeamIn) -> dict[str, Any]:
        return {"result": await team.add_team(body.name, body.description)}

    @app.delete("/api/teams/{name}", dependencies=api)
    async def delete_team(name: str) -> dict[str, Any]:
        return {"result": await team.delete_team(name)}

    @app.post("/api/teams/{name}/members", dependencies=api)
    async def add_member(name: str, body: TeamMemberIn) -> dict[str, Any]:
        return {"result": await team.add_to_team(name, body.agent)}

    @app.delete("/api/teams/{name}/members/{agent}", dependencies=api)
    async def remove_member(name: str, agent: str) -> dict[str, Any]:
        return {"result": await team.remove_from_team(name, agent)}

    @app.post("/api/team/hire", dependencies=api)
    async def hire(body: HireIn) -> dict[str, str]:
        return {"result": await team.hire(body.job_description)}

    @app.post("/api/team/{name}/fire", dependencies=api)
    async def fire(name: str) -> dict[str, str]:
        return {"result": await team.fire(name)}

    @app.get("/api/pending", dependencies=api)
    async def pending() -> list[dict[str, Any]]:
        return await team.store.list_pending()

    @app.post("/api/pending/{action_id}/approve", dependencies=api)
    async def approve(action_id: int) -> dict[str, str]:
        return {"result": await team.approve(action_id)}

    @app.post("/api/pending/{action_id}/reject", dependencies=api)
    async def reject(action_id: int) -> dict[str, str]:
        return {"result": await team.reject(action_id)}

    @app.get("/api/leads", dependencies=api)
    async def leads(q: str = "", status: str = "") -> list[dict[str, Any]]:
        return await team.store.find_leads(q, status, limit=500)

    @app.get("/api/status", dependencies=api)
    async def status() -> dict[str, Any]:
        s = team.settings
        return {
            "default_model": s.default_model,
            "providers": team.gateway.configured(),
            "require_approval": s.require_approval,
            "email": bool(s.smtp_host),
            "quo": bool(s.quo_api_key),
            "apps": [a["title"] for a in await apps.listed(team.store)],
            "web_search": bool(s.brave_api_key),
            "openclaw": bool(s.openclaw_url and s.openclaw_token),
            "manage": kokal.enabled,
        }

    # --- connections ----------------------------------------------------------

    @app.get("/api/connections", dependencies=api)
    async def get_connections() -> dict[str, Any]:
        configured = set(team.gateway.configured())
        return {
            "fields": await team.describe_settings(),
            "providers": [
                {"name": name, "label": label, "connected": name in configured}
                for name, label in PROVIDER_LABELS.items()
            ],
            "default_model": team.settings.default_model,
            "default_model_auto": team.base_settings.default_model_auto,
        }

    @app.put("/api/connections", dependencies=api)
    async def put_connections(values: dict[str, Any] = Body(...)) -> dict[str, Any]:
        before = team.settings
        try:
            await team.save_settings(values)
            kokal.use(team.settings)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        note = {}
        if team.settings.quo_api_key != before.quo_api_key and before.quo_api_key:
            await quo.disconnect(before, team.store)
        if team.settings.quo_api_key and (team.settings.quo_api_key, team.settings.quo_number) != (before.quo_api_key, before.quo_number):
            note["quo"] = await test_quo()
        return await get_connections() | note

    async def test_quo() -> dict[str, Any]:
        try:
            return {"ok": True, "reply": await quo.connect(team.settings, team.store)}
        except ToolError as exc:
            return {"ok": False, "error": str(exc)}

    @app.post("/hooks/quo")
    async def quo_event(request: Request) -> dict[str, bool]:
        """Calls and texts from Quo. Not behind the sign-in: the signature says who sent it."""
        if int(request.headers.get("content-length") or 0) > 2_000_000:
            raise HTTPException(status_code=413)
        if not await quo.receive(team.store, request.headers, await request.body()):
            raise HTTPException(status_code=401, detail="Bad signature")
        return {"ok": True}

    # --- apps added from the search bar ----------------------------------------

    sign_in_problem = [""]

    @app.get("/api/connected", dependencies=api)
    async def connected() -> dict[str, Any]:
        return {"apps": await apps.listed(team.store), "problem": sign_in_problem[0]}

    @app.get("/api/connected/search", dependencies=api)
    async def search_apps(q: str = "") -> dict[str, Any]:
        return await apps.search(team.settings, q)

    @app.post("/api/connected", dependencies=api)
    async def connect_app(body: AppIn, request: Request) -> dict[str, Any]:
        here = (team.settings.public_url or str(request.base_url)).rstrip("/")
        try:
            return await apps.connect(team.settings, team.store, body.kind, body.ref, body.values, f"{here}/connect/app/callback")
        except ToolError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/connected/{app_id}", dependencies=api)
    async def remove_app(app_id: str) -> dict[str, Any]:
        await apps.remove(team.store, app_id)
        return await connected()

    @app.get("/connect/app/callback", dependencies=api)
    async def app_callback(state: str = "", code: str = "", iss: str = "", error: str = "") -> Any:
        sign_in_problem[0] = ""
        try:
            await apps.finish_sign_in(team.store, state, code, iss, error)
        except ToolError as exc:
            sign_in_problem[0] = str(exc)
        return RedirectResponse(f"/?connect=app-{'failed' if sign_in_problem[0] else 'ok'}", status_code=303)

    @app.post("/api/connections/test", dependencies=api)
    async def test_connection(body: TestIn) -> dict[str, Any]:
        if body.provider == "openclaw":
            try:
                quick = dataclasses.replace(team.settings, openclaw_timeout=120)
                return {"ok": True, "reply": (await openclaw.ask(quick, [{"role": "user", "content": openclaw.PING}], "freightops:test"))[:200]}
            except ToolError as exc:
                return {"ok": False, "error": str(exc)}
        if body.provider == "quo":
            return await test_quo()
        if body.provider not in PROVIDER_LABELS:
            raise HTTPException(status_code=400, detail="Unknown provider")
        try:
            resp = await asyncio.wait_for(
                team.gateway.complete(
                    body.provider,
                    "You are a connection test. Reply with exactly: OK",
                    [Message(role="user", text="ping")],
                    [],
                ),
                timeout=120,
            )
        except Exception as exc:  # report any provider failure to the UI
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:500]}
        return {"ok": True, "reply": resp.text[:200]}

    # --- updates --------------------------------------------------------------

    @app.exception_handler(updates.UpdateError)
    async def update_error(request: Request, exc: updates.UpdateError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.get("/api/updates", dependencies=api)
    async def update_status() -> dict[str, Any]:
        return updates.status()

    @app.post("/api/updates/{kind}", dependencies=api)
    async def ask_update(kind: Literal["update", "check"]) -> dict[str, Any]:
        return updates.request(kind)

    @app.put("/api/updates/auto", dependencies=api)
    async def auto_update(body: AutoIn) -> dict[str, Any]:
        return updates.set_auto(body.auto)

    # --- freight sales ----------------------------------------------------------

    @app.exception_handler(desk.FreightError)
    async def freight_error(request: Request, exc: desk.FreightError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.get("/api/freight", dependencies=api)
    async def freight_home() -> dict[str, Any]:
        store = team.store
        return {
            "started": await store.get_agent(freight.NAMES[0]) is not None,
            "missing": desk.setup_problems(team.settings),
            "results": await desk.results(store),
            "due": await desk.due(store, 25),
            "lessons": await desk.lessons(store),
            "chapters": list(freight.CHAPTERS),
            "cargo": list(sources.CARGO),
            "email": {"subject": desk.SUBJECT, "body": desk.BODY},
        }

    @app.post("/api/freight/start", dependencies=api)
    async def freight_start() -> dict[str, str]:
        return {"result": await team.start_freight()}

    @app.post("/api/freight/find", dependencies=api)
    async def freight_find(body: FindIn) -> dict[str, int]:
        added = await desk.find(team.store, team.settings, body.source, body.product, body.state, body.limit)
        credits = sources.importyeti_credits(team.settings) if body.source == "us_importers" else ""
        return {"added": added, "credits": credits}

    @app.post("/api/freight/call", dependencies=api)
    async def freight_call(body: TouchIn) -> dict[str, Any]:
        if body.outcome == "opt_out":
            return {"status": "lost", "next": None, "result": await desk.opt_out(team.store, lead_id=body.lead_id)}
        return await desk.log(team.store, body.lead_id, "call", body.outcome, body.note, body.follow_up)

    @app.post("/api/freight/emails", dependencies=api)
    async def freight_emails(body: BatchIn) -> dict[str, str]:
        ctx = ToolContext(team.settings, team.store, "owner")
        try:
            return {"result": await send_batch(ctx, body.subject, body.body, body.limit)}
        except ToolError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/freight/approve", dependencies=api)
    async def freight_approve(body: IdsIn) -> dict[str, str]:
        return {"result": await team.approve_freight(body.ids)}

    @app.post("/api/freight/lessons", dependencies=api)
    async def freight_teach(body: LessonIn) -> dict[str, int]:
        return {"id": await desk.teach(team.store, body.lesson)}

    @app.delete("/api/freight/lessons/{lesson_id}", dependencies=api)
    async def freight_forget(lesson_id: int) -> dict[str, bool]:
        return {"ok": await desk.forget(team.store, lesson_id)}

    @app.get("/api/freight/playbook/{chapter}", dependencies=api)
    async def freight_playbook(chapter: str) -> dict[str, str]:
        if chapter not in freight.CHAPTERS:
            raise HTTPException(status_code=404, detail="No such chapter")
        return {"text": freight.chapter(chapter)}

    # --- the Scribe's notes and the Video Producer's videos ----------------------

    @app.get("/api/notes", dependencies=api)
    async def list_notes() -> list[dict[str, Any]]:
        return [await team.store.get_note(n["id"]) for n in await team.store.list_notes()]

    @app.delete("/api/notes/{note_id}", dependencies=api)
    async def delete_note(note_id: int) -> dict[str, bool]:
        if not await team.store.delete_note(note_id):
            raise HTTPException(status_code=404, detail="No such note")
        return {"ok": True}

    @app.get("/api/videos", dependencies=api)
    async def list_videos() -> list[dict[str, Any]]:
        return await team.store.list_videos()

    @app.get("/api/videos/{video_id}.mp4", dependencies=api)
    async def video_file(video_id: int) -> FileResponse:
        video = await team.store.get_video(video_id)
        path = team.video_path(video_id)
        if video is None or not video["file"] or not os.path.exists(path):
            raise HTTPException(status_code=404, detail="No rendered video")
        return FileResponse(path, media_type="video/mp4")

    @app.post("/api/videos/{video_id}/render", dependencies=api)
    async def render_video(video_id: int) -> dict[str, Any]:
        video = await team.store.get_video(video_id)
        if video is None:
            raise HTTPException(status_code=404, detail="No such video")
        try:
            await render_mp4(video_from_dict(video), team.video_path(video_id), video.get("brand", ""))
        except RuntimeError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        await team.store.set_video_file(video_id, f"{video_id}.mp4")
        return await team.store.get_video(video_id)

    @app.delete("/api/videos/{video_id}", dependencies=api)
    async def delete_video(video_id: int) -> dict[str, bool]:
        if not await team.store.delete_video(video_id):
            raise HTTPException(status_code=404, detail="No such video")
        try:
            os.remove(team.video_path(video_id))
        except FileNotFoundError:
            pass
        return {"ok": True}

    # --- API router and free API hunter ---------------------------------------

    @app.get("/api/apps", dependencies=api)
    async def list_apps(request: Request) -> list[dict[str, Any]]:
        return [team.app_links(AppSpec.from_dict(a), base_url(request)) for a in await team.store.list_apps()]

    @app.get("/api/apps/{slug}/native.zip", dependencies=api)
    async def app_native(slug: str, request: Request) -> Response:
        spec = await app_spec(slug)
        try:
            data = project_zip(spec, spec.server_url or base_url(request))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return Response(data, media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{slug}-native.zip"'})

    def base_url(request: Request) -> str:
        return team.settings.public_url or str(request.base_url).rstrip("/")

    @app.get("/api/router", dependencies=api)
    async def router_status() -> dict[str, Any]:
        hunted = load_hunt(team.settings)
        return {**team.gateway.provider("router").status(), "hunt": hunted,
                "explicit": bool(team.settings.router_models.strip()), "prefer": team.settings.router_prefer}

    @app.post("/api/router/hunt", dependencies=api)
    async def router_hunt() -> dict[str, Any]:
        await hunt(team.settings, team.gateway)
        return await router_status()

    @app.get("/connect/openrouter", dependencies=api)
    async def connect_openrouter(request: Request) -> Any:
        """Start OpenRouter's OAuth (PKCE) sign-in; it returns an API key for this app."""
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        callback = str(request.url_for("openrouter_callback"))
        url = httpx.URL(
            OPENROUTER_AUTH,
            params={"callback_url": callback, "code_challenge": challenge, "code_challenge_method": "S256"},
        )
        resp = RedirectResponse(str(url), status_code=303)
        resp.set_cookie(PKCE_COOKIE, verifier, httponly=True, samesite="lax", max_age=600)
        return resp

    @app.get("/connect/openrouter/callback", name="openrouter_callback", dependencies=api)
    async def openrouter_callback(request: Request, code: str = "") -> Any:
        verifier = request.cookies.get(PKCE_COOKIE, "")
        if not code or not verifier:
            return RedirectResponse("/?connect=openrouter-failed", status_code=303)
        async with httpx.AsyncClient(timeout=30) as client:
            r = await client.post(
                OPENROUTER_KEYS,
                json={"code": code, "code_verifier": verifier, "code_challenge_method": "S256"},
            )
        key = r.json().get("key") if r.status_code < 400 else None
        if not key:
            log.warning("OpenRouter key exchange failed: %s %s", r.status_code, r.text[:200])
            return RedirectResponse("/?connect=openrouter-failed", status_code=303)
        await team.save_settings({"openrouter_api_key": key})
        kokal.use(team.settings)
        resp = RedirectResponse("/?connect=openrouter-ok", status_code=303)
        resp.delete_cookie(PKCE_COOKIE)
        return resp

    return app


def serve(team: Team) -> None:
    import uvicorn

    s = team.settings
    if s.web_host not in ("127.0.0.1", "localhost", "::1") and not s.web_token:
        raise SystemExit("Set SALESBOT_WEB_TOKEN before exposing the web app beyond localhost.")
    # Trust X-Forwarded-* from the hosting platform's proxy so OAuth callback URLs use https.
    uvicorn.run(create_app(team), host=s.web_host, port=s.web_port, proxy_headers=True, forwarded_allow_ips="*")
