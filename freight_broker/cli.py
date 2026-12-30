"""`broker`: the owner's side of the desk."""

import argparse
import asyncio
import csv
import json
import os
import re
import sys
from pathlib import Path

from . import demo, leads, tenders
from .money import OfficeError
from .office import Office
from .store import FIRM_TEMPLATE, Store, load_firm


def clean(text) -> str:
    """Outsiders' words end up in summaries, so drop control characters that could disguise them on screen."""
    return "".join(ch for ch in str(text) if ch == "\n" or ch.isprintable())


def out(text="") -> None:
    print(clean(text), flush=True)


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="broker", description="Run the brokerage: give the team work, and approve what it prepares.")
    root.add_argument("--data", type=Path, default=Path(os.environ.get("BROKER_DATA", "data")),
                      help="folder with the firm's records (default: ./data)")
    commands = root.add_subparsers(dest="command", required=True, metavar="command")

    def add(name, help_text, *arguments):
        command = commands.add_parser(name, help=help_text)
        for flags, options in arguments:
            command.add_argument(*flags, **options)

    def arg(*flags, **options):
        return flags, options

    load, ident = arg("load", type=int), arg("id", type=int)
    note, file = arg("--note", default=""), arg("file", type=Path)
    paid = (load, arg("amount"), arg("--on", required=True, metavar="YYYY-MM-DD"), arg("--ref", required=True))

    add("demo", "walk one load through the office, with no AI and no setup")
    add("init", "create the records folder and firm.json")
    add("setup-team", "create or update the AI team in your Claude account",
        arg("--web", action="store_true", help="let the Lead Researcher search and read the internet"))
    add("find-leads", "find companies that ship a product",
        arg("where", choices=["canada", "us-fleets", "us-usda", "us-plants", "us-import", "us-export"],
            help="free government records, except us-import and us-export, which use ImportYeti credits"),
        arg("product", help="a word such as poultry. canada, us-import and us-export also take the start of an HS code"),
        arg("--region", type=str.upper, help="two-letter state or province"),
        arg("--limit", type=int, default=50, help="most companies to look at (default 50)"))
    add("tenders", "list open US and Canadian government freight contracts",
        arg("--csv", type=Path, help="save them to a file, with contacts and links"))
    add("import-leads", "add leads from an ImportGenius, Panjiva or other CSV export", file,
        arg("--source", required=True, help="where the file came from"))
    add("import-contacts", "add contacts from a CSV: company, name, title, email, phone, basis, source", file)
    add("leads", "list leads, biggest first", arg("--status"), arg("--limit", type=int, default=25),
        arg("--csv", type=Path, help="save them to a file instead, for example to look up contacts in Clay"))
    add("lead", "show everything on one lead", ident)
    add("won", "mark a lead as a customer", ident, arg("--note", required=True))
    add("opt-out", "never email an address or company domain again", arg("address"), arg("--note", default="asked us to stop"))
    add("work", "give the team a job", arg("message", help="what you need, or - to read it from standard input"),
        arg("--session", help="continue an earlier session"),
        arg("--budget", type=int, default=10, help="most to spend on a new session, in US dollars (default 10)"))
    add("board", "what needs attention today")
    add("loads", "list loads", arg("--status"))
    add("load", "show everything on one load", load)
    add("approvals", "show what is waiting for you")
    add("approve", "approve a request", ident, note)
    add("reject", "turn down a request", ident, note)
    add("accepted", "record that the customer accepted the quote", load, arg("--note", required=True))
    add("fell-off", "the carrier backed out before pickup", load, arg("--note", required=True))
    add("cancel", "cancel a load that has no carrier", load, arg("--note", required=True))
    add("customer-paid", "record money received from the customer", *paid)
    add("carrier-paid", "record money sent to the carrier", *paid)
    add("resolve", "close an issue", ident, arg("--note", required=True))
    add("outbox", "show approved emails to send")
    add("sent", "mark an email as sent", ident)
    add("record", "print a load's transaction record", load)
    add("customer", "add or update a customer from a JSON file", file)
    add("carrier", "add or update a carrier you have verified, from a JSON file", file)
    return root


def show_approval(office: Office, approval_id: int) -> dict:
    row = office.review(approval_id)
    out(f"#{row['id']} {row['kind']}: {row['summary']}")
    for problem in row["blocks"]:
        out(f"   BLOCKED: {problem}")
    for warning in row["warnings"]:
        out(f"   WARNING: {warning}")
    return row


def read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except OSError as error:
        raise OfficeError(f"Cannot read {path}: {error.strerror}") from None
    except json.JSONDecodeError as error:
        raise OfficeError(f"{path} is not valid JSON: {error}") from None


def approve(office: Office, args) -> None:
    row = show_approval(office, args.id)
    if row["status"] != "pending":
        raise OfficeError(f"Approval {args.id} was already {row['status']}")
    if row["blocks"]:
        raise OfficeError("This cannot be approved until the blocks are fixed")
    if input("Type yes to approve: ").strip().lower() != "yes":
        out("Nothing was approved.")
        return
    office.decide(args.id, True, args.note, seen=row["summary"])
    out("Approved.")
    if row["kind"] in ("quote", "tender", "invoice", "message", "outreach"):
        out("The email is written. See `broker outbox` to send it.")
    if row["kind"] == "carrier_payment":
        out("Send the money from your bank, then record it with `broker carrier-paid`.")


def talk(office: Office, args) -> None:
    from anthropic import AnthropicError, AsyncAnthropic

    from . import team
    from .tools import build_tools

    tools = build_tools(office)
    path = args.data / "team.json"

    async def go():
        async with AsyncAnthropic(max_retries=5) as client:
            if args.command == "setup-team":
                await team.set_up(client, tools, path, args.web)
                out("The team is ready. Try: broker work \"What needs my attention today?\"")
                return
            if not path.exists():
                raise OfficeError("There is no team yet. Run `broker setup-team` first")
            message = sys.stdin.read() if args.message == "-" else args.message
            if not message.strip():
                raise OfficeError("The message is empty")
            if args.budget < 1:
                raise OfficeError("The budget must be at least 1 dollar")
            session = await team.work(client, tools, read_json(path), message, args.budget, args.session, out)
            waiting = len(office.approvals())
            out(f"\n{waiting} request(s) waiting for you: broker approvals")
            out(f"To continue this conversation: broker work --session {session} \"...\"")

    try:
        asyncio.run(go())
    except (AnthropicError, TypeError) as error:
        # The SDK raises TypeError when it finds no credentials at all.
        if isinstance(error, TypeError) and "authentication" not in str(error):
            raise
        raise OfficeError(f"Claude could not be reached: {error}") from None


def find_leads(office: Office, args) -> None:
    if args.limit < 1:
        raise OfficeError("The limit must be at least 1")
    if args.where == "canada":
        found = leads.from_canada(args.data, args.product, args.region, args.limit)
    elif args.where == "us-fleets":
        found = leads.from_fleets(args.product, args.region, args.limit)
    elif args.where == "us-usda":
        found = leads.from_usda(args.product, args.region, args.limit, office.today)
    elif args.where == "us-plants":
        found = leads.from_plants(args.data, args.product, args.region, args.limit)
    else:
        trade = args.where.removeprefix("us-")
        found, cost = leads.from_importyeti(trade, args.product, args.region, args.limit, office.today)
        out(cost)
    added, updated = office.save_leads(found)
    out(f"{added} new leads, {updated} already known. See `broker leads`")


def show_tenders(args) -> None:
    rows = tenders.open_tenders()
    if args.csv:
        save_csv(args.csv, tenders.COLUMNS, rows)
        out(f"Saved {len(rows)} tenders to {args.csv}")
        return
    for row in rows:
        out(f"{row['closes']}  {row['country']}  {row['title']}  ({row['buyer']}{', ' + row['set_aside'] if row['set_aside'] else ''})")
        out(f"            {row['link']}")


def save_csv(path: Path, columns, rows) -> None:
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, columns)
        writer.writeheader()
        for row in rows:
            # A leading = + - @ would run as a formula in Excel.
            writer.writerow({name: re.sub(r"^(?=[=+@-])", "'", str(row[name] or "")) for name in columns})


def show_leads(office: Office, args) -> None:
    rows = office.list_leads(args.status, args.limit)
    if args.csv:
        save_csv(args.csv, ["company", "website", "country", "region", "products"],
                 [row | {"company": row["name"]} for row in rows])
        out(f"Saved {len(rows)} leads to {args.csv}")
        return
    for row in rows:
        out(f"{row['lead_id']:>5}  {row['status']:<14} {row['country']} {row['region'] or '':<3} {row['name']}  "
            f"({row['volume']} {row['volume_unit']}, {row['contacts']} contacts)")


def dispatch(args) -> None:
    if args.command == "demo":
        demo.run(out)
        return
    settings = args.data / "firm.json"
    if args.command == "init":
        args.data.mkdir(parents=True, exist_ok=True)
        if settings.exists():
            raise OfficeError(f"{settings} already exists")
        settings.write_text(json.dumps(FIRM_TEMPLATE, indent=2) + "\n")
        out(f"Created {settings}. Fill it in truthfully: the office blocks loads the firm is not licensed for.")
        return
    firm = load_firm(settings)
    office = Office(Store(args.data / "office.db"), firm)
    match args.command:
        case "setup-team" | "work":
            talk(office, args)
        case "board":
            board = office.board()
            for item in board["needs_attention"]:
                out(f"Load {item['load_id']}: {item['problem']}")
            for item in board["open_issues"]:
                out(f"Load {item['load_id']}: issue #{item['id']}, {item['kind']}: {item['note']}")
            for item in board["leads_to_follow_up"]:
                out(f"Lead {item['lead_id']}: {item['name']} has not answered since {item['last_email']}")
            for item in board["carrier_insurance_expiring"]:
                out(f"{item['name']}: insurance expires {item['insurance_expires']}")
            out(f"{len(board['waiting_for_approval'])} request(s) waiting for you, {len(office.outbox())} email(s) to send")
        case "find-leads":
            find_leads(office, args)
        case "tenders":
            show_tenders(args)
        case "import-leads":
            added, updated = office.save_leads(leads.from_csv(args.file, args.source))
            out(f"{added} new leads, {updated} already known.")
        case "import-contacts":
            saved, problems = office.save_contacts(leads.read_csv(args.file))
            for problem in problems:
                out(problem)
            out(f"{saved} contacts saved, {len(problems)} rows skipped.")
        case "leads":
            show_leads(office, args)
        case "lead":
            out(json.dumps(office.lead_file(args.id), indent=2, ensure_ascii=False))
        case "won":
            office.won(args.id, args.note)
            out("Marked as a customer. Add their billing record with `broker customer`.")
        case "opt-out":
            office.opt_out(args.address, args.note)
            out("They will not be emailed again.")
        case "loads":
            for row in office.list_loads(args.status):
                out(f"{row['id']:>5}  {row['status']:<11} {row['pickup_date']}  {row['origin_city']}, {row['origin_region']} "
                    f"to {row['dest_city']}, {row['dest_region']}  {row['customer']} {row['customer_ref']}")
        case "load":
            out(json.dumps(office.load_file(args.load), indent=2, ensure_ascii=False))
        case "approvals":
            rows = office.approvals()
            for row in rows:
                show_approval(office, row["id"])
            if not rows:
                out("Nothing is waiting for you.")
        case "approve":
            approve(office, args)
        case "reject":
            office.decide(args.id, False, args.note)
            out("Rejected.")
        case "accepted":
            office.customer_accepted(args.load, args.note)
            out(f"Load {args.load} is booked.")
        case "fell-off":
            office.carrier_fell_off(args.load, args.note)
            out(f"Load {args.load} needs a new carrier.")
        case "cancel":
            office.cancel(args.load, args.note)
            out(f"Load {args.load} is cancelled.")
        case "customer-paid" | "carrier-paid":
            office.record_payment(args.load, args.command.removesuffix("-paid"), args.amount, args.on, args.ref)
            out(f"Recorded. Load {args.load} is {office.load(args.load)['status']}.")
        case "resolve":
            office.resolve_issue(args.id, args.note)
            out("Closed.")
        case "outbox":
            rows = office.outbox()
            for row in rows:
                out(f"#{row['id']} To: {row['recipient']}\nSubject: {row['subject']}\n\n{row['body']}\n{'-' * 72}")
            if not rows:
                out("Nothing to send.")
        case "sent":
            office.mark_sent(args.id)
            out("Marked as sent.")
        case "record":
            out(office.transaction_record(args.load))
        case "customer":
            out(f"Saved as customer {office.save_customer(read_json(args.file))}.")
        case "carrier":
            out(f"Saved as carrier {office.save_carrier(read_json(args.file))}.")


def main() -> None:
    try:
        dispatch(parser().parse_args())
    except OfficeError as error:
        sys.exit(f"broker: {clean(error)}")
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nStopped.")


if __name__ == "__main__":
    main()
