"""The tools agents get. Nothing here can approve, pay, send, or change a carrier or customer record."""

import json
from typing import Literal

from anthropic import beta_async_tool
from anthropic.lib.tools import ToolError

from .money import OfficeError
from .office import Office

Equipment = Literal["dry_van", "reefer", "flatbed", "step_deck", "straight_truck"]
Country = Literal["US", "CA"]
Currency = Literal["USD", "CAD"]


def build_tools(office: Office) -> dict:
    """Every tool by name, bound to one office."""
    tools = {}

    def tool(func):
        async def run(**arguments):
            try:
                return json.dumps(func(**arguments), default=str)
            except OfficeError as error:
                raise ToolError(str(error)) from None

        # The SDK reads the name, docstring and type hints to write the schema the agent sees.
        run.__name__, run.__doc__, run.__wrapped__ = func.__name__, func.__doc__, func
        run.__annotations__ = func.__annotations__
        tools[func.__name__] = beta_async_tool(run)
        return func

    @tool
    def office_board():
        """What needs attention today across every load: late trucks, missing papers, unpaid invoices, open issues, and requests waiting for a person."""
        return office.board()

    @tool
    def list_loads(status: str | None = None):
        """List loads, optionally only those with one status.

        Args:
            status: new, quoted, booked, covered, dispatched, in_transit, delivered, invoiced, closed or cancelled.
        """
        return office.list_loads(status)

    @tool
    def view_load(load_id: int):
        """The full file on one load: lane, prices, carrier, papers, history, issues and pending requests."""
        return office.load_file(load_id)

    @tool
    def list_customers():
        """Customers with their ids, billing currency, credit limit and credit used."""
        return office.list_customers()

    @tool
    def create_load(
        customer_id: int, customer_ref: str, origin_city: str, origin_region: str, origin_country: Country,
        shipper_name: str, shipper_address: str, dest_city: str, dest_region: str, dest_country: Country,
        consignee_name: str, consignee_address: str, pickup_date: str, delivery_date: str, equipment: Equipment,
        commodity: str, weight_lb: int, miles: int, declared_value: float, value_currency: Currency, hazmat: bool,
        customs_broker: str | None = None,
    ):
        """Open a file for a customer's shipment. It commits the firm to nothing. Use only facts the customer gave: if something is missing, ask for it rather than guess.

        Args:
            customer_ref: The customer's own reference or PO number. It stops the same shipment being opened twice.
            origin_region: Two-letter state or province code.
            dest_region: Two-letter state or province code.
            pickup_date: YYYY-MM-DD.
            delivery_date: YYYY-MM-DD.
            miles: Road miles, not kilometres.
            hazmat: True for any dangerous goods.
            customs_broker: Needed before a cross-border load can dispatch.
        """
        return {"load_id": office.create_load(
            customer_id=customer_id, customer_ref=customer_ref, origin_city=origin_city, origin_region=origin_region,
            origin_country=origin_country, shipper_name=shipper_name, shipper_address=shipper_address,
            dest_city=dest_city, dest_region=dest_region, dest_country=dest_country, consignee_name=consignee_name,
            consignee_address=consignee_address, pickup_date=pickup_date, delivery_date=delivery_date,
            equipment=equipment, commodity=commodity, weight_lb=weight_lb, miles=miles, declared_value=declared_value,
            value_currency=value_currency, hazmat=hazmat, customs_broker=customs_broker)}

    @tool
    def set_customs_broker(load_id: int, name: str):
        """Record who clears customs for a cross-border load."""
        office.set_customs_broker(load_id, name)
        return "Recorded"

    @tool
    def price_guidance(load_id: int):
        """What the firm paid carriers on this lane in the last 90 days, and the price at target margin. Says so when there is no history."""
        return office.price_guidance(load_id)

    @tool
    def request_quote(load_id: int, price: float, expected_cost: float, cost_basis: str):
        """Ask a person to approve a price for the customer. Both amounts are in the customer's billing currency.

        Args:
            expected_cost: What a carrier is expected to charge.
            cost_basis: Where the expected cost came from, for example "3 loads on this lane since October". Never invent a source.
        """
        return office.request_quote(load_id, price, expected_cost, cost_basis)

    @tool
    def find_carriers(load_id: int):
        """Carriers on file with the right equipment, best first, each with the reasons it can or cannot haul this load."""
        return office.find_carriers(load_id)

    @tool
    def compliance_report(load_id: int):
        """Everything that blocks this load: the firm's own authority, the carrier's authority and insurance, customs and papers."""
        return office.compliance_report(load_id)

    @tool
    def request_tender(load_id: int, carrier_id: int, rate: float, currency: Currency):
        """Ask a person to approve giving a booked load to a carrier at an agreed all-in rate."""
        return office.request_tender(load_id, carrier_id, rate, currency)

    @tool
    def record_document(
        load_id: int, kind: Literal["signed_rate_con", "paps", "pars", "bol", "pod", "carrier_invoice"],
        reference: str, amount: float | None = None,
    ):
        """Record a paper you were actually given for a load. Never record one that has not arrived.

        Args:
            reference: The number printed on it.
            amount: The invoiced total, for carrier_invoice only, in the currency of the carrier's rate.
        """
        office.record_document(load_id, kind, reference, amount)
        return "Recorded"

    @tool
    def update_status(
        load_id: int, status: Literal["dispatched", "in_transit", "delivered"], note: str, on: str | None = None
    ):
        """Move a covered load forward, once the carrier has reported it.

        Args:
            note: Who reported it and what they said, with driver and truck when dispatching.
            on: The date it happened, YYYY-MM-DD. Today if left out.
        """
        office.update_status(load_id, status, note, on)
        return f"Load {load_id} is now {status}"

    @tool
    def check_call(load_id: int, note: str):
        """Log where the truck is, its ETA, and who said so."""
        office.check_call(load_id, note)
        return "Logged"

    @tool
    def open_issue(
        load_id: int, kind: Literal["delay", "damage", "shortage", "refused", "breakdown", "fraud", "billing", "other"],
        note: str,
    ):
        """Record a problem on a load. It stays visible until a person resolves it."""
        return {"issue_id": office.open_issue(load_id, kind, note)}

    @tool
    def request_charge(load_id: int, side: Literal["customer", "carrier"], description: str, amount: float):
        """Ask a person to approve an extra charge such as detention, layover or lumper. Billing the customer and paying the carrier are two separate requests.

        Args:
            side: customer to bill it, carrier to pay it.
        """
        return office.request_charge(load_id, side, description, amount)

    @tool
    def request_invoice(load_id: int):
        """Ask a person to approve invoicing the customer for a delivered load. Needs the BOL and POD on file."""
        return office.request_invoice(load_id)

    @tool
    def request_carrier_payment(load_id: int):
        """Ask a person to approve paying the carrier. The carrier's invoice must match the agreed amount."""
        return office.request_carrier_payment(load_id)

    @tool
    def request_message(load_id: int, to: Literal["customer", "carrier"], subject: str, body: str):
        """Draft an email about a load for a person to approve. It goes to the address on the customer's or carrier's record."""
        return office.request_message(load_id, to, subject, body)

    @tool
    def request_task(subject: str, details: str, load_id: int | None = None):
        """Ask a person to do something agents cannot, such as verify a new carrier, find a market rate or add a customer."""
        return office.request_task(subject, details, load_id)

    @tool
    def list_leads(
        status: Literal["new", "contacted", "interested", "not_now", "not_interested", "customer"] | None = None,
        limit: int = 25,
    ):
        """Companies that might need freight moved, biggest first, with what they import or export."""
        return office.list_leads(status, limit)

    @tool
    def view_lead(lead_id: int):
        """One lead in full: what they ship, the people known there, whether each may be emailed and why not, and the history."""
        return office.lead_file(lead_id)

    @tool
    def add_contact(
        lead_id: int, name: str, title: str, source: str,
        basis: Literal["published", "gave_it_to_us", "existing_relationship", "public_record", "data_provider"],
        email: str = "", phone: str = "",
    ):
        """Record a person or business address at a lead. Only record details you actually saw. Never work out an address from a pattern.

        Args:
            name: The person, or empty for a general address such as shipping@.
            source: The exact web page, or who supplied it.
            basis: published only when the company shows it on its own page for business contact, with no notice refusing marketing.
        """
        return {"contact_id": office.add_contact(lead_id, name, title, email, phone, basis, source)}

    @tool
    def request_outreach(lead_id: int, contact_id: int, subject: str, body: str):
        """Ask a person to approve a sales email to a lead. The firm's name, address and opt-out line are added for you."""
        return office.request_outreach(lead_id, contact_id, subject, body)

    @tool
    def log_reply(lead_id: int, outcome: Literal["interested", "not_now", "not_interested"], note: str):
        """Record what a lead answered."""
        office.log_reply(lead_id, outcome, note)
        return "Recorded"

    @tool
    def opt_out(address: str, reason: str):
        """Stop all sales email to an address, or to a whole company by its domain. Use it at once when anyone asks, in any words.

        Args:
            address: An email address, or a domain such as example.com.
        """
        office.opt_out(address, reason)
        return "They will not be emailed again"

    return tools
