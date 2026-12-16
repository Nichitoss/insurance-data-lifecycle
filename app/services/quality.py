import re
from collections import Counter
from datetime import date, datetime

from sqlalchemy.orm import Session

from ..models import (
    CLAIM_STATUSES, INSURANCE_TYPES, PAYMENT_METHODS, POLICY_STATUSES,
    ClaimRecord, ClientRecord, PaymentRecord, PolicyRecord,
)
from ..utils import now

RE_CLIENT = re.compile(r"^CL-\d{5}$")
RE_PHONE = re.compile(r"^\+7\d{10}$")
RE_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
RE_POLICY = re.compile(r"^[A-Z]{3}-\d{6}$")
RE_CLAIM = re.compile(r"^CLM-\d{6}$")
RE_PAYMENT = re.compile(r"^PAY-\d{6}$")


def _val(value) -> str:
    return (value or "").strip()


def _num(value):
    text = str(value or "").strip().replace(",", ".")
    if text == "":
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _date(value):
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return None


def _iqr_bounds(values: list[float], k: float = 3.0):
    vals = sorted(values)
    if len(vals) < 8:
        return None, None

    def quantile(q: float) -> float:
        idx = (len(vals) - 1) * q
        lo = int(idx)
        hi = min(lo + 1, len(vals) - 1)
        frac = idx - lo
        return vals[lo] * (1 - frac) + vals[hi] * frac

    q1, q3 = quantile(0.25), quantile(0.75)
    iqr = q3 - q1
    return q1 - k * iqr, q3 + k * iqr


def _flag_categories(flags: list[str]) -> set[str]:
    return {f.split(":", 1)[0] for f in flags}


def evaluate(db: Session, persist: bool = True) -> dict:
    clients = db.query(ClientRecord).order_by(ClientRecord.id).all()
    policies = db.query(PolicyRecord).order_by(PolicyRecord.id).all()
    claims = db.query(ClaimRecord).order_by(ClaimRecord.id).all()
    payments = db.query(PaymentRecord).order_by(PaymentRecord.id).all()

    today = date.today()

    from ..security import decrypt_value

    # --- Клиенты ---
    cf = {r.id: [] for r in clients}
    client_refs = {_val(r.client_ref) for r in clients if _val(r.client_ref)}
    ref_counts = Counter(_val(r.client_ref) for r in clients if _val(r.client_ref))
    for r in clients:
        f = cf[r.id]
        for field in ("client_ref", "full_name", "birth_date", "phone", "email", "region"):
            if not _val(getattr(r, field)):
                f.append(f"empty:{field}")
        ref = decrypt_value(_val(r.client_ref))
        if ref and not RE_CLIENT.match(ref):
            f.append("format:client_ref")
        if r.is_anonymized:
            if ref and ref_counts[ref] > 1:
                f.append("contradiction:duplicate_client_ref")
            continue
        phone = decrypt_value(_val(r.phone))
        if phone and not RE_PHONE.match(phone):
            f.append("format:phone")
        email = decrypt_value(_val(r.email))
        if email and not RE_EMAIL.match(email):
            f.append("format:email")
        birth_text = _val(r.birth_date)
        if birth_text:
            birth = _date(birth_text)
            if birth is None:
                f.append("format:birth_date")
            else:
                age = (today - birth).days / 365.25
                if age < 18 or age > 100:
                    f.append("logic:age_out_of_range")
        if ref and ref_counts[ref] > 1:
            f.append("contradiction:duplicate_client_ref")

    # --- Договоры ---
    pf = {r.id: [] for r in policies}
    policy_numbers = Counter(_val(r.policy_number) for r in policies if _val(r.policy_number))
    premiums = [x for x in (_num(r.premium) for r in policies) if x is not None and x > 0]
    _, prem_hi = _iqr_bounds(premiums)
    policies_map: dict[str, PolicyRecord] = {}
    for r in policies:
        pn = _val(r.policy_number)
        if pn and RE_POLICY.match(pn) and pn not in policies_map:
            policies_map[pn] = r
    for r in policies:
        f = pf[r.id]
        for field in ("policy_number", "client_ref", "insurance_type", "start_date", "end_date",
                      "insured_sum", "premium", "status", "department"):
            if not _val(getattr(r, field)):
                f.append(f"empty:{field}")
        pn = _val(r.policy_number)
        if pn and not RE_POLICY.match(pn):
            f.append("format:policy_number")
        start = _date(_val(r.start_date))
        end = _date(_val(r.end_date))
        if _val(r.start_date) and start is None:
            f.append("format:start_date")
        if _val(r.end_date) and end is None:
            f.append("format:end_date")
        insured = _num(r.insured_sum)
        premium = _num(r.premium)
        if _val(r.insured_sum) and insured is None:
            f.append("format:insured_sum")
        if _val(r.premium) and premium is None:
            f.append("format:premium")
        if start and end and end <= start:
            f.append("logic:end_before_start")
        if insured is not None and insured <= 0:
            f.append("logic:insured_sum_nonpositive")
        if premium is not None and premium <= 0:
            f.append("logic:premium_nonpositive")
        if premium is not None and insured is not None and premium > 0 and insured > 0 and premium >= insured:
            f.append("logic:premium_ge_sum")
        itype = _val(r.insurance_type)
        if itype and itype not in INSURANCE_TYPES:
            f.append("logic:unknown_insurance_type")
        status = _val(r.status)
        if status and status not in POLICY_STATUSES:
            f.append("logic:unknown_status")
        cref = _val(r.client_ref)
        if cref and cref not in client_refs:
            f.append("contradiction:unknown_client")
        if pn and policy_numbers[pn] > 1:
            f.append("contradiction:duplicate_policy_number")
        if premium is not None and premium > 0 and prem_hi is not None and premium > prem_hi:
            f.append("anomaly:premium_outlier")

    # --- Убытки ---
    clf = {r.id: [] for r in claims}
    claim_numbers = Counter(_val(r.claim_number) for r in claims if _val(r.claim_number))
    claim_amounts = [x for x in (_num(r.claim_amount) for r in claims) if x is not None and x > 0]
    _, claim_hi = _iqr_bounds(claim_amounts)
    payout_amounts = [x for x in (_num(r.payout_amount) for r in claims) if x is not None and x > 0]
    _, payout_hi = _iqr_bounds(payout_amounts)
    for r in claims:
        f = clf[r.id]
        for field in ("claim_number", "policy_number", "event_date", "claim_amount",
                      "payout_amount", "status", "reason"):
            if not _val(getattr(r, field)):
                f.append(f"empty:{field}")
        cn = _val(r.claim_number)
        if cn and not RE_CLAIM.match(cn):
            f.append("format:claim_number")
        if _val(r.event_date) and _date(r.event_date) is None:
            f.append("format:event_date")
        claim_amt = _num(r.claim_amount)
        payout = _num(r.payout_amount)
        if _val(r.claim_amount) and claim_amt is None:
            f.append("format:claim_amount")
        if _val(r.payout_amount) and payout is None:
            f.append("format:payout_amount")
        if claim_amt is not None and claim_amt <= 0:
            f.append("logic:claim_amount_nonpositive")
        if payout is not None and payout < 0:
            f.append("logic:payout_negative")
        status = _val(r.status)
        if status and status not in CLAIM_STATUSES:
            f.append("logic:unknown_status")
        if claim_amt is not None and payout is not None and payout > claim_amt and claim_amt > 0:
            f.append("contradiction:payout_exceeds_claim")
        policy_number = _val(r.policy_number)
        if policy_number:
            pol = policies_map.get(policy_number)
            if pol is None:
                f.append("contradiction:unknown_policy")
            else:
                pol_sum = _num(pol.insured_sum)
                if claim_amt is not None and pol_sum is not None and claim_amt > pol_sum:
                    f.append("contradiction:claim_exceeds_sum")
        if cn and claim_numbers[cn] > 1:
            f.append("contradiction:duplicate_claim_number")
        if claim_amt is not None and claim_amt > 0 and claim_hi is not None and claim_amt > claim_hi:
            f.append("anomaly:claim_amount_outlier")
        if payout is not None and payout > 0 and payout_hi is not None and payout > payout_hi:
            f.append("anomaly:payout_amount_outlier")

    # --- Платежи ---
    payf = {r.id: [] for r in payments}
    payment_numbers = Counter(_val(r.payment_number) for r in payments if _val(r.payment_number))
    pay_amounts = [x for x in (_num(r.amount) for r in payments) if x is not None and x > 0]
    _, pay_hi = _iqr_bounds(pay_amounts)
    for r in payments:
        f = payf[r.id]
        for field in ("payment_number", "policy_number", "payment_date", "amount", "method"):
            if not _val(getattr(r, field)):
                f.append(f"empty:{field}")
        pnum = _val(r.payment_number)
        if pnum and not RE_PAYMENT.match(pnum):
            f.append("format:payment_number")
        if _val(r.payment_date) and _date(r.payment_date) is None:
            f.append("format:payment_date")
        amount = _num(r.amount)
        if _val(r.amount) and amount is None:
            f.append("format:amount")
        if amount is not None and amount <= 0:
            f.append("logic:amount_nonpositive")
        method = _val(r.method)
        if method and method not in PAYMENT_METHODS:
            f.append("logic:unknown_method")
        policy_number = _val(r.policy_number)
        if policy_number and policy_number not in policies_map:
            f.append("contradiction:unknown_policy")
        if pnum and payment_numbers[pnum] > 1:
            f.append("contradiction:duplicate_payment_number")
        if amount is not None and amount > 0 and pay_hi is not None and amount > pay_hi:
            f.append("anomaly:amount_outlier")

    tables = [
        ("clients", "Клиенты (ПДн)", clients, cf, lambda r: _val(r.client_ref) or f"id={r.id}"),
        ("policies", "Договоры", policies, pf, lambda r: _val(r.policy_number) or f"id={r.id}"),
        ("claims", "Убытки", claims, clf, lambda r: _val(r.claim_number) or f"id={r.id}"),
        ("payments", "Платежи", payments, payf, lambda r: _val(r.payment_number) or f"id={r.id}"),
    ]

    by_table: dict[str, dict] = {}
    problems: list[dict] = []
    totals = {"total": 0, "empty": 0, "verify": 0, "anomaly": 0}

    for tname, label, records, fmap, keyfn in tables:
        stats = {"label": label, "total": len(records), "empty": 0, "verify": 0,
                 "contradiction": 0, "anomaly": 0, "anomaly_group": 0, "flagged": 0}
        for r in records:
            flags = list(dict.fromkeys(fmap[r.id]))
            if persist:
                r.quality_flags = ",".join(flags)
            cats = _flag_categories(flags)
            is_empty = "empty" in cats
            is_verify = "format" in cats or "logic" in cats
            is_contr = "contradiction" in cats
            is_anom = "anomaly" in cats
            stats["empty"] += int(is_empty)
            stats["verify"] += int(is_verify)
            stats["contradiction"] += int(is_contr)
            stats["anomaly"] += int(is_anom)
            stats["anomaly_group"] += int(is_contr or is_anom)
            stats["flagged"] += int(bool(flags))
            if flags:
                problems.append({"table": tname, "table_label": label, "record_id": r.id,
                                 "key": keyfn(r), "flags": flags})
        by_table[tname] = stats
        totals["total"] += stats["total"]
        totals["empty"] += stats["empty"]
        totals["verify"] += stats["verify"]
        totals["anomaly"] += stats["anomaly_group"]

    if persist:
        db.commit()

    total = totals["total"]

    def share(x: int) -> float:
        return x / total if total else 0.0

    return {
        "generated_at": now(),
        "total_records": total,
        "by_table": by_table,
        "totals": totals,
        "shares": {
            "empty": share(totals["empty"]),
            "verify": share(totals["verify"]),
            "anomaly": share(totals["anomaly"]),
        },
        "problems": problems,
    }
