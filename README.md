# freight-broker

An AI team that does the daily work of a freight brokerage in the USA and Canada. The agents open loads, price them, find carriers, track trucks and prepare the billing. A person approves every price, truck, invoice, payment and email.

| Agent | What it does |
|---|---|
| Operations Lead | Takes your request, gives work to the others, reports what you must decide |
| Customer Desk | Opens loads from customer requests, drafts emails |
| Pricing Analyst | Prices from the firm's own lane history |
| Carrier Desk | Finds qualified carriers, checks compliance and customs |
| Track and Trace | Dispatch, check calls, delays and problems |
| Billing | Delivery papers, extra charges, invoices, carrier payments |

The agents have no tool that approves, sends, pays, or edits a customer or carrier record. The rules live in ordinary code, so an agent cannot talk its way past them. [docs/compliance.md](docs/compliance.md) lists them.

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
broker setup-team
```

Run `broker setup-team` again after updating this code.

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

- **Send email.** Approved emails wait in `broker outbox`. You send them, then run `broker sent ID`.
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
