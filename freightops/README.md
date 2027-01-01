# FreightOps

The sales desk of the freight brokerage, on its own subdomain. Three bots find shippers with full truckloads (FTL) and
containers (FCL), email them, prepare calls, follow up and coach you. **OpenClaw** is their browser: it opens company
websites to find who books the freight.

A **CRM** and a **TMS** are built in for managing what it collects, see below.

It is a separate app with its own data, login and contacts. It started as a copy of
[Salesbot](https://github.com/neofinn/salesbot) (the Python package is still called `salesbot`), and the two do not
share anything at run time.

## Install or update

On the server that runs Caddy and OpenClaw, as root:

```
curl -fsSL https://raw.githubusercontent.com/neofinn/freight-broker/main/freightops/deploy/install.sh | bash -s -- freightops.example.com
```

First add a DNS A record for the address, pointing to the server. The installer:

1. puts the code in `/opt/freightops` and makes a sign-in token, printed at the end;
2. starts the `freightops` container, reachable only from the server itself;
3. finds the OpenClaw container, turns on its task endpoint (`gateway.http.endpoints.chatCompletions`), and links the two
   over a private network. An older OpenClaw may restart once for this;
4. adds the address to the Caddy already running. It backs up the Caddyfile and puts it back if Caddy refuses the change.
   A small job repeats steps 3 and 4 every 10 minutes if needed, because updating another app can undo them.

The endpoint can do anything OpenClaw can, so keep OpenClaw's token private. FreightOps asks it for research only: no
logins, messages or purchases.

After that, update in **Settings, Updates**: **Update now**, or leave nightly updates on (03:40 server time, on by default).
Each update first copies the data to `/var/backups/freightops` (the last 7 are kept, readable by root only), and goes back
to the version you had if the new one does not start.

## First day

1. Sign in, open **Settings**, connect an AI model (a ScaleMax key is enough) and Email, and fill in **Freight brokerage** (company, address, reply
   contact, broker authority). No freight email goes out without those.
2. **Freight, Find shippers:** pick a source, product and state. **US importers** uses your ImportYeti API key from
   Settings and costs 1 credit per 10 companies read, at most 10 credits a search and 20 a day unless you change it.
   The same search again goes on where it stopped.
3. **Find who books freight (OpenClaw):** the prospector checks five companies at a time and saves contacts with the page
   they came from.
4. **Email everyone due today**, then read and send from Approvals.
5. Work **Reach today**: call, press what happened, and the next follow-up is set.
6. **Teach the team** your own way of selling. The bots read it, with the playbook in `salesbot/freight/playbook/`, before
   every task.

Rules built in: anyone who opts out is blocked for every bot; Canadian companies are not emailed until you record their
consent; three days between emails to one company; 50 freight emails a day unless you change it. Replies are not read
automatically, so press **Do not contact** when someone asks to stop.

## Apps, APIs and MCP servers

**Settings** has one search bar for everything that can be added, and shows only what is connected. It searches what is
built in (Quo, ImportYeti, OpenClaw, Brave, AI services), companies' own MCP servers, the public
[MCP registry](https://registry.modelcontextprotocol.io) and the [APIs.guru](https://apis.guru) directory of web APIs. You
can also paste the https address of an MCP server or of an OpenAPI document in JSON.

Connect signs you in on the app's own page or asks for its key. Then ask the Manager, e.g. "look in Notion for our lane
rates". Reading answers at once. Anything that could change something waits in Approvals. Anyone can publish in the MCP
registry, so connect only what you trust; keys go only to the app they belong to.

## Quo (calls and texts)

Search Quo in Settings and paste the key from Quo's workspace settings, API. Then:

- Texts go out from your Quo number, through Approvals. US texts also need carrier registration in Quo.
- Calls you make or get in Quo, texts, voicemails and Quo's call summaries are logged on the prospect with that phone
  number. Nobody else's are kept. An unanswered call sets the next follow-up; after a real talk, press how it went.
- Someone who texts STOP is never contacted again, by email either.

This needs the server's public https address, which the installer sets.

## OpenClaw

The bots give OpenClaw one browsing task at a time and wait for its report. It only reads and reports; emails still go
through Approvals. OpenClaw thinks with its own AI model, so it needs a key of its own. **Test** under OpenClaw in Settings asks it
for a reply and says what is wrong. To let it use the ScaleMax key saved in FreightOps, run on the server:

    bash /opt/freightops/freightops/deploy/openclaw.sh --scalemax

## CRM and TMS

The CRM and TMS tabs are FreightOps's own copies of [Kokal CRM](https://github.com/neofinn/kokal-crm) and
[Kokal TMS](https://github.com/neofinn/kokal-tms). They start empty and share nothing with any other Kokal you run. One
login opens everything; they listen only inside the container.

- Every shipper found appears in the CRM as a lead within a minute. What you change in the CRM stays as you left it.
- **Won**, pressed here or as an active account in the CRM, makes the shipper a customer in the TMS, ready for loads.
- **Do not contact** and unsubscribes stop both sides.
- Canadian shippers without recorded consent are in the CRM without their email address, so no campaign can reach them.
- One **Settings** for all three: the AI, email and company details saved there are passed to the CRM and TMS, which no
  longer ask for them. Options only one of them has (sending hours, document terms) open from the same place.
- CRM campaigns are separate from the emails in Approvals: they send when you start them, through the same mailbox, with
  their own warm-up and daily limit.

To move to a newer CRM or TMS, change the commits at the top of the `Dockerfile` and install again. Their data is in
`/data/crm` and `/data/tms`.

## Develop

```
pip install -e '.[dev]' && pytest
KOKAL_DIR=/path/with/crm-and-tms pytest tests/test_kokal.py   # with the real CRM and TMS (npm ci in both)
python -m salesbot web     # http://127.0.0.1:8000
```

| Look at | Command, in `/opt/freightops/freightops` |
|---|---|
| Logs | `docker compose logs -f` |
| OpenClaw link | `bash deploy/openclaw.sh` |
| HTTPS | `bash deploy/caddy.sh` |
| Last update | `cat /var/lib/freightops-update/last.log` |
