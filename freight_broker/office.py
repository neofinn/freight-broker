"""The back office: every fact, rule and money movement in the brokerage.

Agents call the methods in the "Work agents may do" section. Anything that commits the firm
(a price, a truck, an invoice, a payment, an email) only becomes an approval request there.
`decide`, and the methods under "Only a person", are never exposed to agents.
"""

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from . import documents, rules
from .money import OfficeError, cents, convert, currency, scale, show
from .sales import Sales
from .store import Store

EQUIPMENT = ("dry_van", "reefer", "flatbed", "step_deck", "straight_truck")
SAFETY_RATINGS = ("satisfactory", "conditional", "unsatisfactory", "unrated")
DOCUMENT_KINDS = ("signed_rate_con", "paps", "pars", "bol", "pod", "carrier_invoice")
NEXT_STATUS = {"dispatched": "covered", "in_transit": "dispatched", "delivered": "in_transit"}
OPEN_CREDIT = "('booked', 'covered', 'dispatched', 'in_transit', 'delivered', 'invoiced')"


def _day(value, label) -> str:
    try:
        return date.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        raise OfficeError(f"{label} must be a date like 2027-01-31, not {value!r}") from None


def _text(value, label) -> str:
    if not isinstance(value, str) or not value.strip():
        raise OfficeError(f"{label} is required")
    return value.strip()


class Office(Sales):
    def __init__(self, store: Store, firm: dict, today=None):
        self.store = store
        self.firm = firm
        self._today = today or date.today

    @property
    def today(self) -> date:
        return self._today()

    # ---- Reading -------------------------------------------------------------------------

    def load(self, load_id: int) -> dict:
        row = self.store.one("SELECT * FROM loads WHERE id = ?", load_id)
        if not row:
            raise OfficeError(f"There is no load {load_id}")
        return row

    def customer(self, customer_id: int) -> dict:
        row = self.store.one("SELECT * FROM customers WHERE id = ?", customer_id)
        if not row:
            raise OfficeError(f"There is no customer {customer_id}")
        return row

    def carrier(self, carrier_id: int) -> dict:
        row = self.store.one("SELECT * FROM carriers WHERE id = ?", carrier_id)
        if not row:
            raise OfficeError(f"There is no carrier {carrier_id}")
        row["equipment"] = json.loads(row["equipment"])
        return row

    def documents_for(self, load_id: int) -> dict[str, dict]:
        rows = self.store.all("SELECT * FROM documents WHERE load_id = ?", load_id)
        return {row["kind"]: row for row in rows}

    def charges_for(self, load_id: int, side: str) -> list[dict]:
        return self.store.all("SELECT * FROM charges WHERE load_id = ? AND side = ? ORDER BY id", load_id, side)

    def paid(self, load_id: int, side: str) -> int:
        return self.store.one(
            "SELECT COALESCE(SUM(amount_cents), 0) AS total FROM payments WHERE load_id = ? AND side = ?", load_id, side
        )["total"]

    def customer_total(self, load) -> int:
        """Everything the customer owes for a load, tax included, in the selling currency."""
        extras = sum(charge["amount_cents"] for charge in self.charges_for(load["id"], "customer"))
        return (load["sell_cents"] or 0) + extras + load["tax_cents"]

    def carrier_total(self, load) -> int:
        """Everything the carrier is owed for a load, in the buying currency."""
        extras = sum(charge["amount_cents"] for charge in self.charges_for(load["id"], "carrier"))
        return (load["buy_cents"] or 0) + extras

    def credit_used(self, customer) -> int:
        """Booked and unpaid work, in the customer's own currency."""
        used = 0
        for load in self.store.all(
            f"SELECT * FROM loads WHERE customer_id = ? AND status IN {OPEN_CREDIT}", customer["id"]
        ):
            owed = self.customer_total(load) - self.paid(load["id"], "customer")
            used += convert(owed, load["sell_currency"], customer["currency"], self.firm["usd_cad"])
        return used

    def load_file(self, load_id: int) -> dict:
        """The whole file on one load."""
        load = self.load(load_id)
        view = {key: value for key, value in load.items() if not key.endswith("_cents")}
        view["customer"] = self.customer(load["customer_id"])["name"]
        view["carrier"] = self.carrier(load["carrier_id"])["name"] if load["carrier_id"] else None
        view["lane_type"] = rules.lane_type(load)
        view["declared_value"] = show(load["declared_value_cents"], load["value_currency"])
        if load["sell_cents"] is not None:
            view["customer_price"] = show(load["sell_cents"], load["sell_currency"])
            view["customer_total"] = show(self.customer_total(load), load["sell_currency"])
            view["customer_paid"] = show(self.paid(load_id, "customer"), load["sell_currency"])
        if load["buy_cents"] is not None:
            view["carrier_rate"] = show(load["buy_cents"], load["buy_currency"])
            view["carrier_total"] = show(self.carrier_total(load), load["buy_currency"])
            view["carrier_paid"] = show(self.paid(load_id, "carrier"), load["buy_currency"])
        view["documents"] = {kind: doc["reference"] for kind, doc in self.documents_for(load_id).items()}
        view["events"] = self.store.all(
            "SELECT at, actor, kind, note FROM events WHERE load_id = ? ORDER BY id", load_id
        )
        view["open_issues"] = self.store.all(
            "SELECT id, kind, note, opened_on FROM issues WHERE load_id = ? AND resolved_on IS NULL", load_id
        )
        view["pending_approvals"] = [row["summary"] for row in self.approvals(load_id=load_id)]
        return view

    def list_loads(self, status: str | None = None) -> list[dict]:
        rows = self.store.all(
            "SELECT l.id, l.status, c.name AS customer, l.customer_ref, l.origin_city, l.origin_region, l.dest_city, "
            "l.dest_region, l.pickup_date, l.delivery_date, l.equipment FROM loads l "
            "JOIN customers c ON c.id = l.customer_id ORDER BY l.pickup_date, l.id"
        )
        return [row for row in rows if status in (None, row["status"])]

    def list_customers(self) -> list[dict]:
        result = []
        for row in self.store.all("SELECT * FROM customers ORDER BY name"):
            try:
                used = show(self.credit_used(row), row["currency"])
            except OfficeError as error:
                used = f"unknown: {error}"
            result.append({
                "customer_id": row["id"], "name": row["name"], "approved": bool(row["approved"]),
                "currency": row["currency"], "terms_days": row["terms_days"],
                "credit_limit": show(row["credit_limit_cents"], row["currency"]), "credit_used": used,
            })
        return result

    def approvals(self, status: str = "pending", load_id: int | None = None) -> list[dict]:
        rows = self.store.all("SELECT * FROM approvals WHERE status = ? ORDER BY id", status)
        rows = [row for row in rows if load_id in (None, row["load_id"])]
        for row in rows:
            row["payload"] = json.loads(row["payload"])
        return rows

    def board(self) -> dict:
        """What needs attention today."""
        today = self.today.isoformat()
        soon = (self.today + timedelta(days=30)).isoformat()
        attention = []

        def flag(load_id, problem):
            attention.append({"load_id": load_id, "problem": problem})

        for load in self.store.all("SELECT * FROM loads WHERE status NOT IN ('closed', 'cancelled') ORDER BY id"):
            status, load_id = load["status"], load["id"]
            papers = self.documents_for(load_id)
            if status in ("new", "quoted") and load["pickup_date"] < today:
                flag(load_id, f"Pickup date {load['pickup_date']} passed and the load was never booked")
            if status == "booked":
                flag(load_id, f"Needs a carrier for pickup {load['pickup_date']}")
            if status == "covered":
                missing = rules.dispatch_blocks(load, papers)
                flag(load_id, "Covered, not dispatched. " + ("; ".join(missing) or "Ready to dispatch"))
            if status in ("covered", "dispatched") and load["pickup_date"] < today:
                flag(load_id, f"Late pickup: was due {load['pickup_date']}")
            if status == "in_transit":
                last = self.store.one("SELECT MAX(at) AS at FROM events WHERE load_id = ?", load_id)["at"]
                if last[:10] < today:
                    flag(load_id, f"No update since {last[:10]}")
                if load["delivery_date"] < today:
                    flag(load_id, f"Late delivery: was due {load['delivery_date']}")
            if status == "delivered":
                missing = [kind for kind in ("bol", "pod") if kind not in papers]
                flag(load_id, f"Delivered, missing {' and '.join(missing)}" if missing else "Ready to invoice")
            if status in ("delivered", "invoiced"):
                if "carrier_invoice" in papers and not load["carrier_payment_approved_on"]:
                    flag(load_id, "Carrier invoice is in and payment is not approved")
                elif load["carrier_payment_approved_on"] and self.paid(load_id, "carrier") < self.carrier_total(load):
                    flag(load_id, "Carrier payment approved but not recorded as paid")
            if status == "invoiced" and load["due_on"] < today:
                owed = self.customer_total(load) - self.paid(load_id, "customer")
                if owed > 0:
                    flag(load_id, f"Customer owes {show(owed, load['sell_currency'])}, due {load['due_on']}")
        return {
            "today": today,
            "needs_attention": attention,
            "open_issues": self.store.all("SELECT id, load_id, kind, note FROM issues WHERE resolved_on IS NULL"),
            "waiting_for_approval": [{"approval_id": a["id"], "summary": a["summary"]} for a in self.approvals()],
            "leads_to_follow_up": self.follow_ups(),
            "carrier_insurance_expiring": self.store.all(
                "SELECT id AS carrier_id, name, insurance_expires FROM carriers "
                "WHERE insurance_expires <= ? AND do_not_use = 0", soon
            ),
        }

    # ---- Work agents may do --------------------------------------------------------------

    def create_load(self, **given) -> int:
        """Open a file for a customer's shipment. Commits nothing."""
        customer = self.customer(given["customer_id"])
        row = {"customer_id": customer["id"]}
        for name in ("customer_ref", "origin_city", "origin_region", "shipper_name", "shipper_address",
                     "dest_city", "dest_region", "consignee_name", "consignee_address", "commodity"):
            row[name] = _text(given[name], name)
        for name in ("origin_region", "dest_region"):
            row[name] = row[name].upper()
            if len(row[name]) != 2:
                raise OfficeError(f"{name} must be a two-letter state or province code")
        for name in ("origin_country", "dest_country"):
            if given[name] not in ("US", "CA"):
                raise OfficeError(f"{name} must be US or CA")
            row[name] = given[name]
        row["pickup_date"] = _day(given["pickup_date"], "pickup_date")
        row["delivery_date"] = _day(given["delivery_date"], "delivery_date")
        if row["pickup_date"] < self.today.isoformat():
            raise OfficeError("The pickup date is in the past")
        if row["delivery_date"] < row["pickup_date"]:
            raise OfficeError("Delivery is before pickup")
        if given["equipment"] not in EQUIPMENT:
            raise OfficeError(f"equipment must be one of {', '.join(EQUIPMENT)}")
        row["equipment"] = given["equipment"]
        for name in ("weight_lb", "miles"):
            if given[name] <= 0:
                raise OfficeError(f"{name} must be more than zero")
            row[name] = int(given[name])
        row["declared_value_cents"] = cents(given["declared_value"])
        row["value_currency"] = currency(given["value_currency"])
        row["hazmat"] = int(given["hazmat"])
        row["customs_broker"] = (given.get("customs_broker") or "").strip() or None
        with self.store.transaction():
            existing = self.store.one(
                "SELECT id FROM loads WHERE customer_id = ? AND customer_ref = ?", customer["id"], row["customer_ref"]
            )
            if existing:
                raise OfficeError(f"Already on file as load {existing['id']}: same customer and reference")
            load_id = self.store.insert("loads", status="new", **row)
            self._event(load_id, "agent", "created", f"Opened for {customer['name']}")
        return load_id

    def price_guidance(self, load_id: int) -> dict:
        """What this lane has cost the firm in the last 90 days."""
        load = self.load(load_id)
        since = (self.today - timedelta(days=90)).isoformat()
        rows = self.store.all(
            "SELECT buy_cents, buy_currency, miles, covered_on FROM loads WHERE carrier_id IS NOT NULL AND id != ? "
            "AND status != 'cancelled' AND covered_on >= ? AND origin_region = ? AND origin_country = ? "
            "AND dest_region = ? AND dest_country = ? AND equipment = ?",
            load_id, since, load["origin_region"], load["origin_country"],
            load["dest_region"], load["dest_country"], load["equipment"],
        )
        result = {
            "load_id": load_id, "miles": load["miles"], "past_loads_on_lane": len(rows),
            "target_margin_pct": self.firm["target_margin_pct"], "minimum_margin_pct": self.firm["minimum_margin_pct"],
        }
        if not rows:
            return result | {"note": "No recent history on this lane. A current market rate is needed from a person"}
        money = self.customer(load["customer_id"])["currency"]
        per_mile = [
            Decimal(convert(row["buy_cents"], row["buy_currency"], money, self.firm["usd_cad"])) / row["miles"]
            for row in rows
        ]
        cost = scale(load["miles"], sum(per_mile) / len(per_mile))
        price = scale(cost, 1 / (1 - Decimal(str(self.firm["target_margin_pct"])) / 100))
        return result | {
            "expected_carrier_cost": show(cost, money), "price_at_target_margin": show(price, money),
            "latest_load": max(row["covered_on"] for row in rows),
        }

    def find_carriers(self, load_id: int) -> list[dict]:
        """Every carrier on file with the right equipment, best first, with reasons it can or cannot haul."""
        load = self.load(load_id)
        result = []
        for row in self.store.all("SELECT id FROM carriers"):
            carrier = self.carrier(row["id"])
            if load["equipment"] not in carrier["equipment"]:
                continue
            blocks, warnings = rules.carrier_check(self.firm, carrier, load, self.today)
            lane_loads = self.store.one(
                "SELECT COUNT(*) AS n FROM loads WHERE carrier_id = ? AND origin_region = ? AND dest_region = ? "
                "AND status IN ('delivered', 'invoiced', 'closed')",
                carrier["id"], load["origin_region"], load["dest_region"],
            )["n"]
            result.append({"carrier_id": carrier["id"], "name": carrier["name"], "can_haul": not blocks,
                           "blocks": blocks, "warnings": warnings, "past_loads_on_lane": lane_loads})
        return sorted(result, key=lambda c: (not c["can_haul"], len(c["warnings"]), -c["past_loads_on_lane"], c["name"]))

    def compliance_report(self, load_id: int) -> dict:
        load = self.load(load_id)
        blocks, warnings = rules.firm_check(self.firm, load)
        report = {"load_id": load_id, "lane_type": rules.lane_type(load), "firm_blocks": blocks,
                  "firm_warnings": warnings,
                  "missing_before_dispatch": rules.dispatch_blocks(load, self.documents_for(load_id))}
        if load["carrier_id"]:
            carrier = self.carrier(load["carrier_id"])
            found = rules.carrier_check(self.firm, carrier, load, self.today)
            report |= {"carrier": carrier["name"], "carrier_blocks": found[0], "carrier_warnings": found[1]}
        return report

    def set_customs_broker(self, load_id: int, name: str) -> None:
        with self.store.transaction():
            load = self.load(load_id)
            if load["status"] not in ("new", "quoted", "booked", "covered"):
                raise OfficeError(f"Load {load_id} is already {load['status']}")
            self.store.update("loads", load_id, customs_broker=_text(name, "customs broker"))
            self._event(load_id, "agent", "customs_broker", name)

    def record_document(self, load_id: int, kind: str, reference: str, amount=None) -> None:
        """Note that a paper is in the file. A corrected paper replaces the old one, and both stay in the log."""
        if kind not in DOCUMENT_KINDS:
            raise OfficeError(f"kind must be one of {', '.join(DOCUMENT_KINDS)}")
        reference = _text(reference, "reference")
        if (kind == "carrier_invoice") != (amount is not None):
            raise OfficeError("An amount goes with a carrier_invoice, and only with that")
        with self.store.transaction():
            load = self.load(load_id)
            if load["status"] in ("new", "quoted", "booked", "cancelled"):
                raise OfficeError(f"Load {load_id} is {load['status']}: no carrier papers belong on it yet")
            if kind == "pod" and load["status"] not in ("delivered", "invoiced"):
                raise OfficeError("A proof of delivery needs the load marked delivered first")
            if kind == "carrier_invoice" and load["carrier_payment_approved_on"]:
                raise OfficeError("Payment to this carrier is already approved, so its invoice cannot change")
            if load["status"] in ("invoiced", "closed") and kind != "carrier_invoice":
                raise OfficeError("The customer was invoiced on these papers, so they cannot change")
            self.store.db.execute(
                "INSERT OR REPLACE INTO documents VALUES (?, ?, ?, ?, ?)",
                (load_id, kind, reference, None if amount is None else cents(amount), self.today.isoformat()),
            )
            self._event(load_id, "agent", "document", f"{kind} {reference}")

    def update_status(self, load_id: int, status: str, note: str, on: str | None = None) -> None:
        """Move a covered load to dispatched, in_transit, then delivered."""
        if status not in NEXT_STATUS:
            raise OfficeError(f"status must be one of {', '.join(NEXT_STATUS)}")
        note = _text(note, "note")
        on = _day(on or self.today.isoformat(), "on")
        if on > self.today.isoformat():
            raise OfficeError("That date is in the future")
        with self.store.transaction():
            load = self.load(load_id)
            if load["status"] != NEXT_STATUS[status]:
                raise OfficeError(f"Load {load_id} is {load['status']}, so it cannot become {status}")
            if status == "dispatched":
                carrier = self.carrier(load["carrier_id"])
                blocks = rules.dispatch_blocks(load, self.documents_for(load_id))
                blocks += rules.carrier_check(self.firm, carrier, load, self.today)[0]
                if blocks:
                    raise OfficeError("Cannot dispatch: " + "; ".join(blocks))
            changes = {"delivered_on": on} if status == "delivered" else {}
            self.store.update("loads", load_id, status=status, **changes)
            self._event(load_id, "agent", status, f"{on}: {note}")

    def check_call(self, load_id: int, note: str) -> None:
        load = self.load(load_id)
        if load["status"] not in ("covered", "dispatched", "in_transit"):
            raise OfficeError(f"Load {load_id} is {load['status']}, so there is nothing to track")
        self._event(load_id, "agent", "check_call", _text(note, "note"))

    def open_issue(self, load_id: int, kind: str, note: str) -> int:
        self.load(load_id)
        note = _text(note, "note")
        same = self.store.one(
            "SELECT id FROM issues WHERE load_id = ? AND kind = ? AND note = ? AND resolved_on IS NULL",
            load_id, kind, note,
        )
        if same:
            return same["id"]
        return self.store.insert("issues", load_id=load_id, kind=kind, note=note, opened_on=self.today.isoformat())

    # Requests. Each checks the rules now, and `decide` checks them again on approval.

    def request_quote(self, load_id: int, price, expected_cost, cost_basis: str) -> dict:
        load = self.load(load_id)
        money = self.customer(load["customer_id"])["currency"]
        return self._request("quote", load_id, {
            "price_cents": cents(price), "currency": money,
            "cost_cents": cents(expected_cost), "cost_basis": _text(cost_basis, "cost_basis")})

    def request_tender(self, load_id: int, carrier_id: int, rate, code: str) -> dict:
        self.carrier(carrier_id)
        return self._request("tender", load_id, {
            "carrier_id": carrier_id, "rate_cents": cents(rate), "currency": currency(code)})

    def request_charge(self, load_id: int, side: str, description: str, amount) -> dict:
        if side not in ("customer", "carrier"):
            raise OfficeError("side must be customer or carrier")
        return self._request("charge", load_id, {
            "side": side, "description": _text(description, "description"), "amount_cents": cents(amount)})

    def request_invoice(self, load_id: int) -> dict:
        return self._request("invoice", load_id, {})

    def request_carrier_payment(self, load_id: int) -> dict:
        return self._request("carrier_payment", load_id, {})

    def request_message(self, load_id: int, to: str, subject: str, body: str) -> dict:
        """Email the load's own customer or carrier. The address always comes from the record."""
        if to not in ("customer", "carrier"):
            raise OfficeError("to must be customer or carrier")
        return self._request("message", load_id, {
            "to": to, "subject": _text(subject, "subject"), "body": _text(body, "body")})

    def request_task(self, subject: str, details: str, load_id: int | None = None) -> dict:
        """Ask a person to do or find out something."""
        return self._request("task", load_id, {
            "subject": _text(subject, "subject"), "details": _text(details, "details")})

    def _request(self, kind: str, load_id: int | None, payload: dict) -> dict:
        with self.store.transaction():
            load = self.load(load_id) if load_id is not None else None
            blocks, warnings, summary = getattr(self, f"_check_{kind}")(load, payload)
            if blocks:
                raise OfficeError(f"Refused: {'; '.join(blocks)}")
            saved = json.dumps(payload, sort_keys=True)
            for row in self.store.all(
                "SELECT id, payload FROM approvals WHERE kind = ? AND load_id IS ? AND status = 'pending'", kind, load_id
            ):
                if row["payload"] == saved:
                    return {"approval_id": row["id"], "status": "already waiting for a person", "warnings": warnings}
                if kind in ("quote", "tender"):
                    raise OfficeError(
                        f"Approval {row['id']} is already waiting for a different {kind} on this load. "
                        "A person must decide it first"
                    )
            approval_id = self.store.insert(
                "approvals", kind=kind, load_id=load_id, payload=saved, summary=summary,
                status="pending", created_at=self._now())
        return {"approval_id": approval_id, "status": "waiting for a person", "summary": summary, "warnings": warnings}

    # ---- What each approval checks and does ----------------------------------------------

    def _margin(self, sell_cents, sell_code, buy_cents, buy_code) -> tuple[int, Decimal]:
        profit = sell_cents - convert(buy_cents, buy_code, sell_code, self.firm["usd_cad"])
        pct = Decimal(profit) / sell_cents * 100 if sell_cents else Decimal(-100)
        return profit, pct

    def _margin_warnings(self, pct: Decimal, mixed: bool) -> list[str]:
        warnings = []
        if pct < Decimal(str(self.firm["minimum_margin_pct"])):
            warnings.append(f"Margin {pct:.1f}% is below the firm's {self.firm['minimum_margin_pct']}% minimum")
        if mixed:
            as_of = self.firm["usd_cad_as_of"]
            if not as_of or (self.today - date.fromisoformat(_day(as_of, "usd_cad_as_of"))).days > 3:
                warnings.append(f"Exchange rate is old or undated (as of {as_of})")
        return warnings

    def _check_quote(self, load, p):
        customer = self.customer(load["customer_id"])
        blocks, warnings = rules.firm_check(self.firm, load)
        if load["status"] not in ("new", "quoted"):
            blocks.append(f"Load is already {load['status']}")
        if p["price_cents"] == 0:
            blocks.append("The price is zero")
        blocks += self._credit_blocks(customer, p["price_cents"])
        profit, pct = self._margin(p["price_cents"], p["currency"], p["cost_cents"], p["currency"])
        warnings += self._margin_warnings(pct, False)
        summary = (f"Quote {show(p['price_cents'], p['currency'])} to {customer['name']} on load {load['id']}. "
                   f"Expected cost {show(p['cost_cents'], p['currency'])} ({p['cost_basis']}), "
                   f"margin {show(profit, p['currency'])}, {pct:.1f}%")
        return blocks, warnings, summary

    def _credit_blocks(self, customer, new_cents) -> list[str]:
        if not customer["approved"]:
            return [f"{customer['name']} is not an approved customer"]
        room = customer["credit_limit_cents"] - self.credit_used(customer)
        if new_cents > room:
            return [f"Over {customer['name']}'s credit limit: {show(room, customer['currency'])} is left"]
        return []

    def _do_quote(self, load, p, approval_id):
        self.store.update("loads", load["id"], status="quoted", sell_cents=p["price_cents"], sell_currency=p["currency"])
        load = self.load(load["id"])
        customer = self.customer(load["customer_id"])
        self._outbox(approval_id, customer["email"], f"Quote for {load['customer_ref']}",
                     documents.quote(self.firm, load, customer))

    def _check_tender(self, load, p):
        carrier = self.carrier(p["carrier_id"])
        blocks, warnings = rules.firm_check(self.firm, load)
        if load["status"] != "booked":
            blocks.append(f"Load is {load['status']}, and only a booked load can be tendered")
            return blocks, warnings, ""
        carrier_blocks, carrier_warnings = rules.carrier_check(self.firm, carrier, load, self.today)
        blocks += carrier_blocks
        if p["rate_cents"] == 0:
            blocks.append("The rate is zero")
        profit, pct = self._margin(load["sell_cents"], load["sell_currency"], p["rate_cents"], p["currency"])
        warnings += carrier_warnings + self._margin_warnings(pct, p["currency"] != load["sell_currency"])
        summary = (f"Give load {load['id']} to {carrier['name']} at {show(p['rate_cents'], p['currency'])}. "
                   f"Customer pays {show(load['sell_cents'], load['sell_currency'])}, "
                   f"margin {show(profit, load['sell_currency'])}, {pct:.1f}%")
        return blocks, warnings, summary

    def _do_tender(self, load, p, approval_id):
        self.store.update("loads", load["id"], status="covered", carrier_id=p["carrier_id"],
                          buy_cents=p["rate_cents"], buy_currency=p["currency"], covered_on=self.today.isoformat())
        load = self.load(load["id"])
        carrier = self.carrier(p["carrier_id"])
        self._outbox(approval_id, carrier["email"], f"Rate confirmation, load {load['id']}",
                     documents.rate_confirmation(self.firm, load, carrier))

    def _check_charge(self, load, p):
        blocks = []
        if load["status"] not in ("covered", "dispatched", "in_transit", "delivered", "invoiced"):
            blocks.append(f"Load is {load['status']}, so it cannot take extra charges")
        if p["amount_cents"] == 0:
            blocks.append("The amount is zero")
        if p["side"] == "customer" and load["invoiced_on"]:
            blocks.append("The customer was already invoiced")
        if p["side"] == "carrier" and load["carrier_payment_approved_on"]:
            blocks.append("Payment to the carrier is already approved")
        code = load["sell_currency"] if p["side"] == "customer" else load["buy_currency"]
        verb = "Bill the customer" if p["side"] == "customer" else "Pay the carrier"
        summary = f"{verb} an extra {show(p['amount_cents'], code or 'USD')} for {p['description']} on load {load['id']}"
        return blocks, [], summary

    def _do_charge(self, load, p, approval_id):
        self.store.insert("charges", load_id=load["id"], **p)

    def _tax(self, load) -> int:
        """Sales tax on Canadian domestic freight, at the rate the firm set for the destination."""
        if rules.lane_type(load) != "ca_domestic":
            return 0
        rate = self.firm["canadian_tax_pct_by_destination"].get(load["dest_region"])
        if rate is None:
            raise OfficeError(f"No sales tax rate is set for {load['dest_region']} "
                              "(canadian_tax_pct_by_destination in firm.json)")
        return scale(self.customer_total(load), Decimal(str(rate)) / 100)

    def _check_invoice(self, load, p):
        if load["status"] != "delivered":
            return [f"Load is {load['status']}, and only a delivered load can be invoiced"], [], ""
        papers = self.documents_for(load["id"])
        blocks = [f"No {kind.upper()} on file" for kind in ("bol", "pod") if kind not in papers]
        warnings = self._open_issue_warnings(load) + self._pending_charge_warnings(load, "customer")
        try:
            tax = self._tax(load)
        except OfficeError as error:
            return [*blocks, str(error)], warnings, ""
        customer = self.customer(load["customer_id"])
        summary = (f"Invoice {customer['name']} {show(self.customer_total(load) + tax, load['sell_currency'])} "
                   f"for load {load['id']}, tax included {show(tax, load['sell_currency'])}")
        return blocks, warnings, summary

    def _do_invoice(self, load, p, approval_id):
        customer = self.customer(load["customer_id"])
        due = self.today + timedelta(days=customer["terms_days"])
        self.store.update("loads", load["id"], status="invoiced", tax_cents=self._tax(load),
                          invoiced_on=self.today.isoformat(), due_on=due.isoformat())
        load = self.load(load["id"])
        self._outbox(approval_id, customer["email"], f"Invoice {load['id']} for {load['customer_ref']}",
                     documents.invoice(self.firm, load, customer, self.charges_for(load["id"], "customer"),
                                       self.documents_for(load["id"]), self.customer_total(load)))

    def _check_carrier_payment(self, load, p):
        if load["carrier_payment_approved_on"]:
            return ["This carrier payment was already approved"], [], ""
        if load["status"] not in ("delivered", "invoiced"):
            return [f"Load is {load['status']}, and a carrier is paid only after delivery"], [], ""
        papers = self.documents_for(load["id"])
        blocks = [f"No {kind} on file" for kind in ("pod", "carrier_invoice") if kind not in papers]
        owed = self.carrier_total(load)
        if "carrier_invoice" in papers and papers["carrier_invoice"]["amount_cents"] != owed:
            blocks.append(f"Carrier invoiced {show(papers['carrier_invoice']['amount_cents'], load['buy_currency'])}, "
                          f"but {show(owed, load['buy_currency'])} was agreed")
        carrier = self.carrier(load["carrier_id"])
        warnings = self._open_issue_warnings(load) + self._pending_charge_warnings(load, "carrier")
        reference = papers["carrier_invoice"]["reference"] if "carrier_invoice" in papers else "none"
        return blocks, warnings, (f"Pay {carrier['name']} {show(owed, load['buy_currency'])} for load {load['id']}, "
                                  f"carrier invoice {reference}")

    def _do_carrier_payment(self, load, p, approval_id):
        self.store.update("loads", load["id"], carrier_payment_approved_on=self.today.isoformat())

    def _open_issue_warnings(self, load) -> list[str]:
        rows = self.store.all("SELECT kind, note FROM issues WHERE load_id = ? AND resolved_on IS NULL", load["id"])
        return [f"Open {row['kind']} issue: {row['note']}" for row in rows]

    def _pending_charge_warnings(self, load, side) -> list[str]:
        return [f"Undecided extra charge (approval {a['id']}): {a['summary']}"
                for a in self.approvals(load_id=load["id"]) if a["kind"] == "charge" and a["payload"]["side"] == side]

    def _check_message(self, load, p):
        if p["to"] == "carrier" and not load["carrier_id"]:
            return ["This load has no carrier yet"], [], ""
        party = self.customer(load["customer_id"]) if p["to"] == "customer" else self.carrier(load["carrier_id"])
        return [], [], f"Email {party['name']} <{party['email']}> about load {load['id']}: {p['subject']}\n\n{p['body']}"

    def _do_message(self, load, p, approval_id):
        party = self.customer(load["customer_id"]) if p["to"] == "customer" else self.carrier(load["carrier_id"])
        self._outbox(approval_id, party["email"], p["subject"], p["body"])

    def _check_task(self, load, p):
        return [], [], f"To do: {p['subject']}\n\n{p['details']}"

    def _do_task(self, load, p, approval_id):
        pass

    # ---- Only a person -------------------------------------------------------------------

    def review(self, approval_id: int) -> dict:
        """The approval as it stands right now, with every rule checked again."""
        row = self.store.one("SELECT * FROM approvals WHERE id = ?", approval_id)
        if not row:
            raise OfficeError(f"There is no approval {approval_id}")
        payload = json.loads(row["payload"])
        load = self.load(row["load_id"]) if row["load_id"] is not None else None
        if row["status"] == "pending":
            row["blocks"], row["warnings"], summary = getattr(self, f"_check_{row['kind']}")(load, payload)
            row["summary"] = summary or row["summary"]
        else:
            row["blocks"], row["warnings"] = [], []
        return row | {"payload": payload, "load": load}

    def decide(self, approval_id: int, approve: bool, note: str = "", seen: str | None = None) -> dict:
        """Approve or reject. `seen` is the summary the person read: if the facts moved since, nothing happens."""
        with self.store.transaction():
            row = self.review(approval_id)
            if row["status"] != "pending":
                raise OfficeError(f"Approval {approval_id} was already {row['status']}")
            if approve:
                if row["blocks"]:
                    raise OfficeError(f"Cannot approve: {'; '.join(row['blocks'])}")
                if seen is not None and seen != row["summary"]:
                    raise OfficeError("The details changed since you looked. Read it again and decide")
                getattr(self, f"_do_{row['kind']}")(row["load"], row["payload"], approval_id)
            status = "approved" if approve else "rejected"
            self.store.update("approvals", approval_id, status=status, decided_at=self._now(), note=note,
                              summary=row["summary"])
            if row["load_id"] is not None:
                self._event(row["load_id"], "person", status, row["summary"].split("\n")[0] + (f" ({note})" if note else ""))
        return row | {"status": status}

    def save_customer(self, record: dict) -> int:
        known = {"name", "address", "email", "approved", "credit_limit", "currency", "terms_days"}
        self._exact_fields(record, known, set())
        terms = record["terms_days"]
        if type(terms) is not int or terms < 0:
            raise OfficeError("terms_days must be a whole number of days")
        return self._save("customers", {
            "name": _text(record["name"], "name"), "address": _text(record["address"], "address"),
            "email": _text(record["email"], "email"), "approved": self._flag(record, "approved"),
            "credit_limit_cents": cents(record["credit_limit"]), "currency": currency(record["currency"]),
            "terms_days": terms})

    def save_carrier(self, record: dict) -> int:
        """Add or replace a carrier. These are facts a person checked, so agents never call this."""
        dates = ("authority_since", "insurance_expires", "verified_on", "callback_verified_on", "agreement_signed_on")
        flags = ("us_authority", "ca_authority", "hazmat_authorized", "do_not_use")
        required = {"name", "address", "email", "country", "safety_rating", "auto_liability", "cargo_insurance",
                    "insurance_currency", "equipment", *flags}
        self._exact_fields(record, required, {"usdot", "mc", "nsc", *dates})
        if record["country"] not in ("US", "CA"):
            raise OfficeError("country must be US or CA")
        if record["safety_rating"] not in SAFETY_RATINGS:
            raise OfficeError(f"safety_rating must be one of {', '.join(SAFETY_RATINGS)}")
        equipment = record["equipment"]
        if not isinstance(equipment, list) or not equipment or set(equipment) - set(EQUIPMENT):
            raise OfficeError(f"equipment must be a list from {', '.join(EQUIPMENT)}")
        return self._save("carriers", {
            "name": _text(record["name"], "name"), "address": _text(record["address"], "address"),
            "email": _text(record["email"], "email"), "country": record["country"],
            **{name: record.get(name) or None for name in ("usdot", "mc", "nsc")},
            **{name: self._flag(record, name) for name in flags},
            **{name: _day(record[name], name) if record.get(name) else None for name in dates},
            "safety_rating": record["safety_rating"], "auto_liability_cents": cents(record["auto_liability"]),
            "cargo_cents": cents(record["cargo_insurance"]),
            "insurance_currency": currency(record["insurance_currency"]), "equipment": json.dumps(equipment)})

    def customer_accepted(self, load_id: int, note: str) -> None:
        """The customer said yes to the quote."""
        with self.store.transaction():
            load = self.load(load_id)
            if load["status"] != "quoted":
                raise OfficeError(f"Load {load_id} is {load['status']}, not quoted")
            blocks = self._credit_blocks(self.customer(load["customer_id"]), load["sell_cents"])
            if blocks:
                raise OfficeError("; ".join(blocks))
            self.store.update("loads", load_id, status="booked")
            self._event(load_id, "person", "booked", _text(note, "note"))

    def carrier_fell_off(self, load_id: int, reason: str) -> None:
        """The carrier backed out before pickup. The load needs a new one."""
        with self.store.transaction():
            load = self.load(load_id)
            if load["status"] not in ("covered", "dispatched"):
                raise OfficeError(f"Load {load_id} is {load['status']}")
            if self.charges_for(load_id, "carrier"):
                raise OfficeError("This carrier has approved extra charges on the load. Settle those by hand first")
            name = self.carrier(load["carrier_id"])["name"]
            self._reject_pending(load_id, f"{name} fell off", keep=("task",))
            # The old carrier's papers would let the next one dispatch without its own.
            self.store.db.execute("DELETE FROM documents WHERE load_id = ?", (load_id,))
            self.store.update("loads", load_id, status="booked", carrier_id=None, buy_cents=None, buy_currency=None,
                              covered_on=None)
            self._event(load_id, "person", "carrier_fell_off", f"{name}: {_text(reason, 'reason')}")

    def cancel(self, load_id: int, reason: str) -> None:
        with self.store.transaction():
            load = self.load(load_id)
            if load["status"] not in ("new", "quoted", "booked"):
                raise OfficeError(f"Load {load_id} is {load['status']}. Release its carrier first, if it has not picked up")
            self._reject_pending(load_id, "Load cancelled")
            self.store.update("loads", load_id, status="cancelled")
            self._event(load_id, "person", "cancelled", _text(reason, "reason"))

    def record_payment(self, load_id: int, side: str, amount, on: str, reference: str) -> None:
        """Money that actually moved: `customer` paid the firm, or the firm paid the `carrier`."""
        amount_cents, on = cents(amount), _day(on, "on")
        if on > self.today.isoformat():
            raise OfficeError("That date is in the future")
        reference = _text(reference, "reference")
        with self.store.transaction():
            load = self.load(load_id)
            if side == "customer" and not load["invoiced_on"]:
                raise OfficeError("This load has not been invoiced")
            if side == "carrier" and not load["carrier_payment_approved_on"]:
                raise OfficeError("Payment to this carrier has not been approved")
            total = self.customer_total(load) if side == "customer" else self.carrier_total(load)
            code = load["sell_currency"] if side == "customer" else load["buy_currency"]
            left = total - self.paid(load_id, side)
            if amount_cents == 0 or amount_cents > left:
                raise OfficeError(f"{show(amount_cents, code)} does not fit: {show(left, code)} is outstanding")
            if self.store.one("SELECT id FROM payments WHERE load_id = ? AND side = ? AND reference = ?",
                              load_id, side, reference):
                raise OfficeError(f"Payment {reference} is already recorded")
            self.store.insert("payments", load_id=load_id, side=side, amount_cents=amount_cents, paid_on=on,
                              reference=reference)
            self._event(load_id, "person", f"{side}_payment", f"{show(amount_cents, code)} on {on}, {reference}")
            if (self.paid(load_id, "customer") == self.customer_total(load) and load["invoiced_on"]
                    and self.paid(load_id, "carrier") == self.carrier_total(load)):
                self.store.update("loads", load_id, status="closed")

    def resolve_issue(self, issue_id: int, resolution: str) -> None:
        if not self.store.one("SELECT id FROM issues WHERE id = ? AND resolved_on IS NULL", issue_id):
            raise OfficeError(f"There is no open issue {issue_id}")
        self.store.update("issues", issue_id, resolved_on=self.today.isoformat(),
                          resolution=_text(resolution, "resolution"))

    def outbox(self) -> list[dict]:
        return self.store.all("SELECT * FROM outbox WHERE sent_at IS NULL ORDER BY id")

    def mark_sent(self, message_id: int) -> None:
        if not self.store.one("SELECT id FROM outbox WHERE id = ? AND sent_at IS NULL", message_id):
            raise OfficeError(f"There is no unsent message {message_id}")
        self.store.update("outbox", message_id, sent_at=self._now())

    def transaction_record(self, load_id: int) -> str:
        """The record 49 CFR 371.3 requires a US broker to keep for three years."""
        load = self.load(load_id)
        if not load["carrier_id"]:
            raise OfficeError(f"Load {load_id} has no carrier, so there is no brokered transaction to record")
        profit, _ = self._margin(self.customer_total(load) - load["tax_cents"], load["sell_currency"],
                                 self.carrier_total(load), load["buy_currency"])
        payments = self.store.all("SELECT * FROM payments WHERE load_id = ? ORDER BY paid_on, id", load_id)
        return documents.transaction_record(
            self.firm, load, self.customer(load["customer_id"]), self.carrier(load["carrier_id"]),
            self.documents_for(load_id), self.charges_for(load_id, "customer"), self.charges_for(load_id, "carrier"),
            payments, profit)

    # ---- Helpers -------------------------------------------------------------------------

    def _now(self) -> str:
        return datetime.combine(self.today, datetime.now(timezone.utc).time()).isoformat(timespec="seconds")

    def _event(self, load_id, actor, kind, note) -> None:
        self.store.insert("events", load_id=load_id, at=self._now(), actor=actor, kind=kind, note=note)

    def _outbox(self, approval_id, recipient, subject, body) -> None:
        self.store.insert("outbox", approval_id=approval_id, recipient=recipient, subject=subject, body=body,
                          created_at=self._now())

    def _reject_pending(self, load_id, note, keep=()) -> None:
        for row in self.approvals(load_id=load_id):
            if row["kind"] not in keep:
                self.store.update("approvals", row["id"], status="rejected", decided_at=self._now(), note=note)

    def _save(self, table, row) -> int:
        with self.store.transaction():
            existing = self.store.one(f"SELECT * FROM {table} WHERE name = ?", row["name"])
            if existing:
                if table == "customers" and existing["currency"] != row["currency"]:
                    raise OfficeError("A customer's currency cannot change. Add a second customer record instead")
                self.store.update(table, existing["id"], **row)
                return existing["id"]
            return self.store.insert(table, **row)

    @staticmethod
    def _flag(record, name) -> int:
        if type(record[name]) is not bool:
            raise OfficeError(f"{name} must be true or false")
        return int(record[name])

    @staticmethod
    def _exact_fields(record, required, optional) -> None:
        if not isinstance(record, dict):
            raise OfficeError("Each record must be a set of named fields")
        missing, unknown = required - record.keys(), record.keys() - required - optional
        if missing:
            raise OfficeError(f"Missing: {', '.join(sorted(missing))}")
        if unknown:
            raise OfficeError(f"Not recognized: {', '.join(sorted(unknown))}")
