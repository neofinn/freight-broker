"""Compliance rules. Each returns (blocks, warnings).

A block stops the action, and no approval overrides it. A warning is shown to the
person who approves. Missing information is a block: unknown is never "fine".
These are conservative operating rules, not legal advice. See docs/compliance.md.
"""

from datetime import date

from .money import OfficeError, convert

# Lowest coverage the firm may configure for general freight: 49 CFR 387.9 (USD).
US_MINIMUM_AUTO_LIABILITY = 750_000_00
HAZMAT_AUTO_LIABILITY = 5_000_000_00


def lane_type(load) -> str:
    countries = (load["origin_country"], load["dest_country"])
    if countries == ("US", "US"):
        return "us_domestic"
    if countries == ("CA", "CA"):
        return "ca_domestic"
    return "us_to_ca" if countries == ("US", "CA") else "ca_to_us"


def touches_us(load) -> bool:
    return "US" in (load["origin_country"], load["dest_country"])


def touches_ontario(load, firm) -> bool:
    return (
        ("CA", "ON") in ((load["origin_country"], load["origin_region"]), (load["dest_country"], load["dest_region"]))
        or (firm.get("country"), firm.get("region")) == ("CA", "ON")
    )


def touches_quebec(load, firm) -> bool:
    return (
        ("CA", "QC") in ((load["origin_country"], load["origin_region"]), (load["dest_country"], load["dest_region"]))
        or (firm.get("country"), firm.get("region")) == ("CA", "QC")
    )


def firm_check(firm, load) -> tuple[list[str], list[str]]:
    """May this firm broker this load at all?"""
    blocks, warnings = [], []
    if touches_us(load):
        if not firm.get("us_broker_authority"):
            blocks.append("Firm has no active FMCSA broker authority recorded, and this load touches the US")
        if not firm.get("us_bond_or_trust_active"):
            blocks.append("Firm has no active $75,000 BMC-84 bond or BMC-85 trust recorded")
    if touches_ontario(load, firm) and not firm.get("ontario_trust_account"):
        blocks.append("Ontario load: carrier money must be held in a trust account, and none is recorded")
    if touches_quebec(load, firm) and not firm.get("quebec_intermediary_registration"):
        warnings.append("Quebec load: confirm whether the firm must register as a transport services intermediary")
    return blocks, warnings


def carrier_check(firm, carrier, load, today: date) -> tuple[list[str], list[str]]:
    """May this carrier haul this load?"""
    blocks, warnings = [], []
    lane = lane_type(load)

    if carrier["do_not_use"]:
        blocks.append("Carrier is on the do-not-use list")
    if not carrier["agreement_signed_on"]:
        blocks.append("No signed broker-carrier agreement")
    if not carrier["callback_verified_on"]:
        blocks.append("Identity not verified by calling the phone number on the government record")

    max_age = firm["carrier_verification_days"]
    if not carrier["verified_on"]:
        blocks.append("Authority, safety and insurance were never verified")
    else:
        age = (today - date.fromisoformat(carrier["verified_on"])).days
        if age < 0 or age > max_age:
            blocks.append(f"Verification dated {carrier['verified_on']} is not within the last {max_age} days")

    if lane != "ca_domestic":
        if not (carrier["usdot"] and carrier["us_authority"]):
            blocks.append("No active US for-hire authority with a USDOT number")
    if lane != "us_domestic":
        if not (carrier["nsc"] and carrier["ca_authority"]):
            blocks.append("No active Canadian operating authority with an NSC number")
    if lane == "us_domestic" and carrier["country"] != "US":
        blocks.append("Cabotage: a Canadian carrier may not haul a US domestic load")
    if lane == "ca_domestic" and carrier["country"] != "CA":
        blocks.append("Cabotage: a US carrier may not haul a Canadian domestic load")

    if carrier["safety_rating"] == "unsatisfactory":
        blocks.append("Unsatisfactory safety rating")
    elif carrier["safety_rating"] == "conditional":
        warnings.append("Conditional safety rating")

    if not carrier["authority_since"]:
        blocks.append("Authority start date is unknown")
    elif (today - date.fromisoformat(carrier["authority_since"])).days < 90:
        warnings.append("Authority is under 90 days old, a common sign of freight fraud")

    if load["equipment"] not in carrier["equipment"]:
        blocks.append(f"Carrier does not list {load['equipment']} equipment")
    if load["hazmat"] and not carrier["hazmat_authorized"]:
        blocks.append("Hazmat load, and carrier is not recorded as hazmat authorized")

    blocks += _insurance_blocks(firm, carrier, load)
    return blocks, warnings


def _insurance_blocks(firm, carrier, load) -> list[str]:
    if not carrier["insurance_expires"]:
        return ["No insurance on file"]
    blocks = []
    if carrier["insurance_expires"] < load["delivery_date"]:
        blocks.append(f"Insurance expires {carrier['insurance_expires']}, before delivery")
    need_auto = max(firm["min_auto_liability"] * 100, US_MINIMUM_AUTO_LIABILITY)
    if load["hazmat"]:
        need_auto = max(need_auto, HAZMAT_AUTO_LIABILITY)
    code = carrier["insurance_currency"]
    try:
        # Canadian domestic minimums are read in CAD; anything touching the US is read in USD.
        base = "USD" if touches_us(load) else "CAD"
        if convert(carrier["auto_liability_cents"], code, base, firm["usd_cad"]) < need_auto:
            blocks.append(f"Auto liability is under {need_auto // 100:,} {base}")
        need_cargo = max(
            convert(load["declared_value_cents"], load["value_currency"], base, firm["usd_cad"]),
            firm["min_cargo_insurance"] * 100,
        )
        if convert(carrier["cargo_cents"], code, base, firm["usd_cad"]) < need_cargo:
            blocks.append(f"Cargo insurance is under {need_cargo // 100:,} {base}")
    except OfficeError as error:
        blocks.append(str(error))
    return blocks


def dispatch_blocks(load, documents) -> list[str]:
    """What must be in the file before a truck rolls."""
    blocks = []
    if "signed_rate_con" not in documents:
        blocks.append("Carrier has not returned the signed rate confirmation")
    lane = lane_type(load)
    if lane in ("us_to_ca", "ca_to_us") and not load["customs_broker"]:
        blocks.append("Cross-border load with no customs broker")
    if lane == "ca_to_us" and "paps" not in documents:
        blocks.append("Entering the US without a PAPS number on file")
    if lane == "us_to_ca" and "pars" not in documents:
        blocks.append("Entering Canada without a PARS number on file")
    return blocks
