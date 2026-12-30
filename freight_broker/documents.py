"""Plain-text papers the firm sends and keeps."""

from .money import show


def _lane(load) -> str:
    return (f"{load['origin_city']}, {load['origin_region']} {load['origin_country']} to "
            f"{load['dest_city']}, {load['dest_region']} {load['dest_country']}")


def _shipment(load) -> str:
    return f"""Lane:       {_lane(load)}
Pickup:     {load['pickup_date']}, {load['shipper_name']}, {load['shipper_address']}
Delivery:   {load['delivery_date']}, {load['consignee_name']}, {load['consignee_address']}
Equipment:  {load['equipment'].replace('_', ' ')}
Freight:    {load['commodity']}, {load['weight_lb']:,} lb{', HAZMAT' if load['hazmat'] else ''}"""


def quote(firm, load, customer) -> str:
    return f"""{customer['name']},

Our rate for your shipment {load['customer_ref']} is {show(load['sell_cents'], load['sell_currency'])}, before any sales tax.

{_shipment(load)}

Reply to this email to accept. Waiting time and other extra services are billed separately.

{firm['name']}"""


def rate_confirmation(firm, load, carrier) -> str:
    customs = f"\nCustoms:    {load['customs_broker'] or 'to be advised'}" if load["origin_country"] != load["dest_country"] else ""
    return f"""RATE CONFIRMATION, LOAD {load['id']}

Broker:     {firm['name']}, {firm['address']}
Carrier:    {carrier['name']}, {carrier['address']}
            USDOT {carrier['usdot'] or 'n/a'}, MC {carrier['mc'] or 'n/a'}, NSC {carrier['nsc'] or 'n/a'}

{_shipment(load)}{customs}

Agreed rate: {show(load['buy_cents'], load['buy_currency'])}, all in.

The carrier named above must haul this load on its own authority. It may not re-broker,
assign or interline it. Extra charges need the broker's written approval beforehand.
Send the signed bill of lading and proof of delivery with your invoice.
The signed broker-carrier agreement dated {carrier['agreement_signed_on']} applies.

Signed for the carrier: ______________________   Date: ____________"""


def _lines(first, amount, charges, code) -> str:
    rows = [(first, amount)] + [(charge["description"], charge["amount_cents"]) for charge in charges]
    return "\n".join(f"  {name:<40} {show(value, code):>18}" for name, value in rows)


def invoice(firm, load, customer, charges, papers, total) -> str:
    code = load["sell_currency"]
    tax = f"\n  {'Sales tax':<40} {show(load['tax_cents'], code):>18}" if load["tax_cents"] else ""
    return f"""INVOICE {load['id']}

From:       {firm['name']}, {firm['address']}
To:         {customer['name']}, {customer['address']}
Date:       {load['invoiced_on']}      Due: {load['due_on']}
Your ref:   {load['customer_ref']}
BOL:        {papers['bol']['reference']}      POD: {papers['pod']['reference']}

{_shipment(load)}

{_lines('Freight', load['sell_cents'], charges, code)}{tax}
  {'TOTAL DUE':<40} {show(total, code):>18}"""


def transaction_record(firm, load, customer, carrier, papers, customer_charges, carrier_charges, payments, profit) -> str:
    def paid(side, code):
        rows = [p for p in payments if p["side"] == side]
        return "\n".join(f"  {p['paid_on']}  {show(p['amount_cents'], code)}  {p['reference']}" for p in rows) or "  none"

    bol = papers["bol"]["reference"] if "bol" in papers else "NOT ON FILE"
    return f"""BROKER TRANSACTION RECORD (49 CFR 371.3), LOAD {load['id']}, {load['status'].upper()}

Broker:       {firm['name']}, {firm['us_broker_authority'] or 'no US authority recorded'}
Consignor:    {load['shipper_name']}, {load['shipper_address']}
Consignee:    {load['consignee_name']}, {load['consignee_address']}
Carrier:      {carrier['name']}, {carrier['address']}
              USDOT {carrier['usdot'] or 'n/a'}, MC {carrier['mc'] or 'n/a'}, NSC {carrier['nsc'] or 'n/a'}
Bill of lading: {bol}
Payer:        {customer['name']}, {customer['address']}

Charged to payer
{_lines('Freight', load['sell_cents'], customer_charges, load['sell_currency'])}
  {'Sales tax':<40} {show(load['tax_cents'], load['sell_currency']):>18}
Payable to carrier
{_lines('Freight', load['buy_cents'], carrier_charges, load['buy_currency'])}
Broker compensation, paid by {customer['name']}: {show(profit, load['sell_currency'])}

Collected from payer
{paid('customer', load['sell_currency'])}
Paid to carrier
{paid('carrier', load['buy_currency'])}"""
