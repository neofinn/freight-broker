# freight-broker

An AI team that does the daily work of a freight brokerage in the USA and Canada. The agents find companies that import and export, draft the first email to the right person, open loads, price them, find carriers, track trucks and prepare the billing. A person approves every price, truck, invoice, payment and email.

| Agent | What it does |
|---|---|
| Operations Lead | Takes your request, gives work to the others, reports what you must decide |
| Lead Researcher | Finds who handles freight at a company, and how to reach them |
| Sales Rep | Drafts sales emails and follow-ups, records replies and opt-outs |
| Customer Desk | Opens loads from customer requests, drafts emails |
| Pricing Analyst | Prices from the firm's own lane history |
| Carrier Desk | Finds qualified carriers, checks compliance and customs |
| Track and Trace | Dispatch, check calls, delays and problems |
| Billing | Delivery papers, extra charges, invoices, carrier payments |

The agents have no tool that approves, sends, pays, or edits a customer or carrier record. The rules live in ordinary code, so an agent cannot talk its way past them. [docs/compliance.md](docs/compliance.md) lists them.

**[FreightOps](freightops/README.md)** is the sales desk as a web app on its own subdomain: it finds shippers, writes the emails, plans the calls and uses OpenClaw to find who books the freight. It runs separately from the tools below.

## Try it

Needs Python 3.11 or later.

```
pip install -e .
broker demo
```

The demo takes one invented load from Toronto to Chicago, from request to final payment. It uses no AI and no account.

## Set it up for a real firm

1. `broker init` creates `data/firm.json`. Fill it in truthfully. The office refuses loads the firm is not licensed for.
2. Add customers and verified carriers. Copy the files in `examples/`, then run `broker customer FILE` and `broker carrier FILE`. Run the same command again to update a record.
3. Sign in to Claude and create the team:

```
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
broker setup-team --web
```

`--web` lets the Lead Researcher search the internet for contacts. Leave it off and it will ask you for them instead. Run the same command again after updating this code.

## Finding customers

**1. Find companies.** Search by product. The Canadian and ImportYeti searches also take the start of an [HS code](https://www.wcoomd.org/en/topics/nomenclature/overview/what-is-the-harmonized-system.aspx).

```
broker find-leads canada 0207 --region ON     Ontario companies importing US poultry. Free
broker find-leads us-fleets food --region TX  Texas food companies with their own trucks. Free
broker find-leads us-usda beef                beef suppliers to USDA. Free
broker find-leads us-plants paper             US paper mills. Free
broker tenders                                open government freight contracts. Free
broker find-leads us-import 9403 --limit 50   US furniture importers, from ImportYeti
broker find-leads us-export 4407 --limit 50   US lumber exporters, from ImportYeti
broker import-leads export.csv --source ImportGenius
```

| Source | What it shows | Cost |
|---|---|---|
| Canadian Importers Database | The main Canadian importers of each product, by country of origin. Much of what comes from the US moves by truck. 2024 data, no shipment counts, and the city may be a head office | Free, downloaded for you |
| [FMCSA company census](https://data.transportation.gov/d/az4n-8mr2) (`us-fleets`) | US companies hauling their own goods, with phone and usually email. They ship by truck and may need more capacity | Free |
| [USAspending](https://www.usaspending.gov) (`us-usda`) | Companies USDA buys food from | Free |
| [EPA Toxics Release Inventory](https://www.epa.gov/toxics-release-inventory-tri-program) (`us-plants`) | Factories by industry, with addresses. 2024 data, no contacts | Free, 62 MB |
| [SAM.gov](https://sam.gov) and [CanadaBuys](https://canadabuys.canada.ca) (`tenders`) | Open freight contracts, with the buyer's contact. Read the full notice: most need registration, and some are only for small businesses or may not accept brokers | Free, about 220 MB each time |
| [ImportYeti](https://docs.importyeti.com/docs/credits) | US importers and exporters by ocean shipments in the last year, often with email and phone | 1 credit per 10 companies. Set `IMPORTYETI_API_KEY` |
| [ImportGenius](https://www.importgenius.com/pricing) | US ocean shipments, from $183 a month in December 2026. Its API is Enterprise only, so export a CSV | Your subscription |
| Panjiva, Datamyne, Volza and others | Export a CSV | Your subscription |

US company-level data covers ocean freight. It shows who receives containers at a port and may need trucks from there, not who already ships by truck.

**2. Find the person.** Ask the team, or look them up in a tool such as Clay:

```
broker work "Find shipping contacts for our 10 biggest new leads"
broker leads --status new --csv leads.csv     a list to look up elsewhere
broker import-contacts contacts.csv           columns: company, name, title, email, phone, basis, source
```

**3. Write to them.** `broker work "Draft first emails to the leads we can contact"`, then approve each one. The office adds your name, address and opt-out line. When someone says stop, run `broker opt-out ann@example.com`, or use a domain for the whole company.

## A working day

```
broker board                                  what needs attention
broker work "New request from Acme: ..."      give the team a job
broker work - < email.txt                     or hand it a whole email
broker approvals                              what is waiting for you
broker approve 12                             read it, then type yes
broker outbox                                 approved emails, ready to send
broker accepted 7 --note "Yes by email"       the customer took the quote
broker customer-paid 7 2400 --on 2027-02-01 --ref ACH-881
broker record 7                               the load's transaction record
```

`broker --help` lists every command.

## What it does not do yet

- **Make phone calls, or send email.** Approved emails wait in `broker outbox`. You send them, then run `broker sent ID`.
- **Move money.** It approves and records payments. You make them at your bank.
- **Look up carriers.** You check authority, safety and insurance with FMCSA or the province, and record the date. The check expires after 7 days.
- **Connect to load boards, market rates, GPS or accounting software.**

## Cost and data

The team runs on Claude Opus 5.6 through Claude Managed Agents, which is in beta. You pay for model use plus session time. Each new session stops starting new work at $10 unless you pass `--budget`.

The firm's records stay in `data/` on your machine. What you type, and what the tools return about the loads being worked on, goes to Anthropic, and session history is kept there until you delete it. Claude Opus 5.6 requires 30-day data retention.

Back up `data/`. US brokers must keep transaction records for three years.

## Tests

```
pip install -e ".[dev]"
pytest
```

The tests run the real Anthropic SDK against a local stand-in for the API, so they need no account.
