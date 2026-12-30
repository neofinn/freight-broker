# Compliance rules

These are cautious operating rules, not legal advice. Have a transportation lawyer review them before the firm brokers real freight, and check the sources for changes.

A **block** cannot be approved by anyone until the facts change. A **warning** is shown to the person approving. Rules are checked when an agent asks, and again when a person approves.

## The firm

| Rule | Effect | Basis |
|---|---|---|
| FMCSA broker authority for any load touching the US | Block | [FMCSA registration](https://www.fmcsa.dot.gov/registration) |
| $75,000 bond (BMC-84) or trust (BMC-85) for any load touching the US | Block | [49 CFR 387.307](https://www.law.cornell.edu/cfr/text/49/387.307) |
| Trust account for carrier money, when the firm, pickup or delivery is in Ontario | Block | Ontario Highway Traffic Act, s. 191.0.1(3) |
| Intermediary registration for Quebec loads | Warning | Quebec's heavy vehicle act and its register. Not confirmed against the official text |

Since January 16, 2026, a US broker whose security falls below $75,000 has seven business days after FMCSA's notice to restore it, or its authority is suspended ([FMCSA overview](https://www.fmcsa.dot.gov/registration/broker-and-freight-forwarder-financial-responsibility-rule-overview-and-compliance)). The office cannot see this happen. If it does, set `us_bond_or_trust_active` to `false`.

The Ontario rule was read from secondary sources. Confirm it at [ontario.ca/laws](https://www.ontario.ca/laws/statute/90h08).

## The carrier

Blocks:
- On the do-not-use list, or no signed broker-carrier agreement
- Identity not confirmed by calling the number on the government record
- Authority, safety and insurance not verified in the last 7 days
- No active US authority for a load touching the US, or no Canadian authority and NSC number for a load touching Canada
- Cabotage: a Canadian carrier on a US domestic load, or a US carrier on a Canadian domestic load. The law has narrow exceptions, and this blocks them too
- Unsatisfactory safety rating
- Insurance that ends before delivery
- Auto liability under $1,000,000 (the setting cannot go below the $750,000 federal minimum in 49 CFR 387.9), or $5,000,000 for hazmat
- Cargo insurance under $100,000 or the declared value, whichever is higher
- Wrong equipment, or hazmat without hazmat authorization

Warnings: conditional safety rating, and authority under 90 days old.

Canadian domestic loads are checked with the same numbers read as Canadian dollars. The $5,000,000 hazmat rule is stricter than the law for some goods.

## The load

- Dispatch needs the signed rate confirmation. Border loads also need a customs broker, plus a PAPS number into the US or a PARS number into Canada.
- An invoice needs the bill of lading and proof of delivery. A carrier payment needs the proof of delivery and a carrier invoice that matches the agreed amount.
- Canadian domestic invoices need a sales tax rate for the destination, set by you in `canadian_tax_pct_by_destination`, for example `{"ON": 13}`. No rate is ever assumed. Cross-border invoices carry no tax. Ask an accountant to confirm both.

## Sales email

US rules come from the [FTC's CAN-SPAM guide](https://www.ftc.gov/business-guidance/resources/can-spam-act-compliance-guide-business), which covers business-to-business email. Canadian rules come from the [CRTC's guidance on implied consent](https://crtc.gc.ca/eng/com500/guide.htm) and [section 11 of the Act](https://laws-lois.justice.gc.ca/eng/acts/E-1.6/section-11.html).

- Every email carries the firm's name, mailing address, reply address, a notice that it is advertising, and a way to opt out. It is blocked if the firm's details are missing.
- **Canada needs consent first.** Emails to Canadian leads and `.ca` addresses are blocked unless the company published the address for business contact, the person gave it to the firm, or there is an existing relationship. An address from a data provider or a government list is not consent. You must be able to prove it, so the source is kept and shown at approval.
- A published address does not count if the page says no marketing. The email must also relate to that person's job. Check both before approving.
- Opt-outs block future email at once and drop approved emails that are not marked sent. The law allows 10 business days. Someone must read the reply inbox for this to work.
- At most three emails to a person, at least five days apart. This is house policy, not law.

Texts and calls have their own rules, which the office does not check.

## Containers

Broker authority covers trucking a container inland. In the US, booking the ocean leg for others needs a separate [Federal Maritime Commission licence](https://www.fmc.gov/licensing-and-certification/) and bond. The office does not check for it.

## Records

`broker record LOAD` prints the transaction record [49 CFR 371.3](https://www.law.cornell.edu/cfr/text/49/371.3) requires. US brokers keep it for three years, and each party to the load may review it. No command deletes a load.

FMCSA has proposed changes to this rule (RIN 2126-AC63). As of December 2026 they were not final.
