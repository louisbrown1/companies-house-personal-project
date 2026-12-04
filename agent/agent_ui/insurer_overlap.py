"""Source-sentence cues for insurer peers; risk classes are not retail products."""

import re

INSURER_CUES = {
    "property_insurance": r"\b(?:property|home|household|buildings?)\b.{0,60}\binsur|\binsur.{0,60}\b(?:property|home|household|buildings?)\b",
    "liability_insurance": r"\b(?:professional indemnity|public liability|employers.? liability|liability insurance)\b",
    "motor_insurance": r"\b(?:motor|vehicle|car)\b.{0,35}\binsur|\binsur.{0,35}\b(?:motor|vehicle)\b",
    "health_insurance": r"\b(?:health|medical)\b.{0,35}\binsur|\binsur.{0,35}\b(?:health|medical)\b",
    "life_insurance": r"\blife (?:insurance|assurance)\b",
    "commercial_policyholders": r"\b(?:commercial (?:insurance|lines|customers?|clients?|market)|SMEs?|small.{0,25}business(?:es)?|office[- ]based businesses|professionals)\b",
    "personal_policyholders": r"\b(?:personal (?:insurance|lines|customers?|clients?)|individuals|individual (?:policyholders?|customers?|clients?)|households?|homeowners?)\b",
    "charitable_policyholders": r"\b(?:charit(?:y|ies|able)|church(?:es)?|religious|faith)\b",
    "uk": r"\bUK\b|United Kingdom|Britain|British",
    "international": r"international|global|worldwide|overseas",
}
INSURER_PRODUCTS = {k for k in INSURER_CUES if k.endswith("_insurance")}
INSURER_GEOGRAPHIES = {"uk", "international"}
INSURER_CUSTOMERS = set(INSURER_CUES) - INSURER_PRODUCTS - INSURER_GEOGRAPHIES


def insurer_cues(sentence, cues):
    """Exclude incidental coverage, historic activity and unbound group descriptions."""
    if re.search(
        r"employees?|staff|directors?|biograph|career|\b(?:he|she|his|her)\b", sentence, re.I
    ):
        return set()
    if re.search(
        r"registered(?: and head)? office|registrar|auditors?|incorporat|domicil", sentence, re.I
    ):
        return set()
    if not re.search(
        r"underwrit|written|writes?|provid|offers?|serves?|operat|customers?|policyholders?|markets?|locations?|business|insurer of",
        sentence,
        re.I,
    ):
        cues = cues - INSURER_GEOGRAPHIES
    if not re.search(r"insur|underwrit|premiums?|policyholders?|customers?", sentence, re.I):
        cues = cues - INSURER_GEOGRAPHIES
    if re.search(
        r"\b(?:not|never|ceased|discontinued|formerly|previously|pension|employee benefits?|our own insurance|insurance purchased|subsidiar(?:y|ies)|parent company)\b",
        sentence,
        re.I,
    ):
        return set()
    if re.search(r"\b(?:purchases?|buys?|bought|maintains?)\b.{0,50}\binsurance\b", sentence, re.I):
        return set()
    if re.search(r"\b(?:the group|group's)\b", sentence, re.I) and not re.search(
        r"\bthe company\b", sentence, re.I
    ):
        return set()
    if not re.search(
        r"insur|underwrit|policyholders?|commercial lines|personal lines", sentence, re.I
    ):
        return cues - INSURER_PRODUCTS - INSURER_CUSTOMERS
    # Generic insurance or reinsurance does not establish a shared risk class.
    # Customer nouns need an insurance offering/customer context, not staffing.
    return cues


def retain_insurer_passages(records):
    """Reserve evidence space for all three overlap criteria within 16 passages."""
    selected = []
    for group, limit in ((INSURER_PRODUCTS, 6), (INSURER_CUSTOMERS, 5), (INSURER_GEOGRAPHIES, 5)):
        matches = [
            r
            for r in records
            if insurer_cues(
                r["text"], {k for k in group if re.search(INSURER_CUES[k], r["text"], re.I)}
            )
        ]
        # Reserve a slot per distinct facet before repeating a common one.
        diverse = []
        for code in sorted(group):
            match = next(
                (r for r in matches if re.search(INSURER_CUES[code], r["text"], re.I)), None
            )
            if match is not None and match not in diverse:
                diverse.append(match)
        ranked = diverse + [r for r in matches if r not in diverse]
        for record in ranked[:limit]:
            if record not in selected:
                selected.append(record)
    for record in records:
        if len(selected) >= 16:
            break
        if record not in selected:
            selected.append(record)
    return selected
