"""Deterministic, opt-in eligibility annotations; never removes raw records."""
from __future__ import annotations
import datetime as dt
import re
import unicodedata
from collections import Counter

NUM = r"\d+(?:\.\d+)?"
DASH = r"(?:-|–|—|to)"
YR = r"(?:years?|yrs?)"

def clean(v):
    return unicodedata.normalize("NFKC", str(v if v is not None else "")).strip()

def result(status, reason, evidence=""):
    return {"status": status, "reason": reason, "evidence": evidence}

def combine(items, unknown="insufficient_explicit_evidence"):
    if not items:
        return result("unknown", unknown)
    if any(i["status"] != items[0]["status"] for i in items) or any(i["status"] == "unknown" for i in items):
        return result("unknown", "ambiguous_or_conflicting_evidence", " | ".join(dict.fromkeys(i["evidence"] for i in items)))
    return result(items[0]["status"],items[0]["reason"]," | ".join(dict.fromkeys(i["evidence"] for i in items)))

def exact_experience(value, target):
    s=clean(value).lower()
    if not s:
        return None
    # Only match whole provider field or explicitly labeled requirement.
    if re.search(r"\b(?:preferred|desired|ideally|flexible|or equivalent|negotiable|advantage)\b",s):
        return result("unknown","soft_requirement",value)
    s=re.sub(r"^minimum experience\s*:\s*","minimum ",s)
    s=re.sub(r"^(?:required experience|experience required|experience|work experience|years of experience)\s*:\s*","",s)
    s=re.sub(r"\s+(?:of (?:professional |relevant |work )?experience|experience)(?:\s+required)?\.?$","",s)
    s=s.rstrip(".")
    m=re.fullmatch(rf"({NUM})\s*(?:{YR}\s*)?{DASH}\s*({NUM})\s*(?:{YR})?",s)
    if m:
        lo,hi=map(float,m.groups())
        if lo>hi:return result("unknown","invalid_range",value)
    elif (m:=re.fullmatch(rf"(?:minimum\s+|at least\s+)?({NUM})\s*(?:\+\s*(?:{YR})?|{YR}\s*\+|{YR}\s+or more)",s)):
        lo,hi=float(m.group(1)),float("inf")
    elif (m:=re.fullmatch(rf"(?:minimum|at least)\s+({NUM})\s*(?:{YR})?",s)):
        lo,hi=float(m.group(1)),float("inf")
    elif (m:=re.fullmatch(rf"(?:maximum|up to|at most)\s+({NUM})\s*(?:{YR})?",s)):
        lo,hi=0,float(m.group(1))
    else:
        # A lone number in a provider field may mean a minimum. A number in
        # prose is not interpreted as an exact hard maximum.
        return result("unknown","not_an_explicit_range",value)
    if isinstance(target, tuple):
        lower, upper = target
        ok = lo <= upper and hi >= lower
    else:
        ok = lo <= target <= hi
    return result("pass" if ok else "exclude","experience_in_range" if ok else "experience_outside_range",value)

def labeled(lines, labels):
    pattern=r"^(?:"+labels+r")\s*:\s*(.+)$"
    return [m.group(1) for line in lines if (m:=re.fullmatch(pattern,line,re.I))]

def classify_experience(row,lines,target):
    items=[]
    if row.get("experience_range"):
        items.append(exact_experience(row["experience_range"],target))
    for line in lines:
        if re.fullmatch(r"(?:required experience|experience required|experience|minimum experience|work experience|years of experience)\s*:\s*.+",line,re.I):
            hit=exact_experience(line,target)
            if hit:items.append(hit)
        elif re.fullmatch(rf"(?:minimum|at least)\s+{NUM}\s*{YR}(?:\s+of (?:professional |relevant |work )?experience|\s+experience)(?:\s+required)?\.?",line,re.I):
            hit=exact_experience(line,target)
            if hit:items.append(hit)
    # Other prose could qualify the requirement; never treat soft/alternate
    # experience evidence as a definitive exclusion.
    if any(re.search(r"\b(?:years?|yrs?)\b",l,re.I) and re.search(r"\b(?:preferred|desired|ideally|flexible|or equivalent|negotiable)\b",l,re.I) for l in lines):
        items.append(result("unknown","soft_or_alternative_experience","Soft/alternative requirement in description"))
    return combine([i for i in items if i])

NOT_PERMANENT={"contract","contractor","fixed term","fixed-term","temporary","internship","intern","part time","part-time","freelance","seasonal","casual","full time contract","full-time contract","temporary full-time","full-time temporary","contract to hire","contract-to-hire"}
PERMANENT={"permanent full-time","full-time permanent","permanent, full-time","full-time, permanent","permanent full time","full time permanent","regular full-time","full-time regular"}

def employment(value):
    s=clean(value).lower().replace("_"," ").strip(".")
    if s in NOT_PERMANENT:return result("exclude","explicit_non_permanent_or_part_time",value)
    if s in PERMANENT:return result("pass","explicit_permanent_full_time",value)
    return result("unknown","permanence_or_hours_unconfirmed",value)

def classify_employment(row,lines):
    values=[row["job_type"]] if row.get("job_type") else []
    values+=labeled(lines,r"employment type|job type|contract type|employment status")
    # Full-time alone does not contradict a more explicit full-time contract.
    particular=[employment(v) for v in values if clean(v).lower().replace("_"," ") not in {"full time","full-time","fulltime","permanent","regular"}]
    return combine(particular) if particular else result("unknown","permanence_or_hours_unconfirmed"," | ".join(values))

def classify_location(row,lines,policy):
    loc=clean(row.get("location"))
    components={x.strip().lower() for x in re.split(r"[,;]",loc)}
    allowed={clean(x).lower() for x in policy.get("eligible_country_aliases",[])}
    foreign={clean(x).lower() for x in policy.get("other_country_aliases",[])}
    if components&allowed and not components&foreign:
        return result("pass","eligible_country_evidence",loc)
    # Never infer that a remote role permits/forbids an applicant's country.
    # Restrict exclusion to one explicit foreign country and explicit non-remote.
    if len(components&foreign)==1 and not components&allowed and clean(row.get("remote")).lower()=="false":
        if not any(re.search(r"\b(?:remote|relocat|worldwide|global|hybrid)\w*\b",l,re.I) for l in [loc,*lines]):
            return result("exclude","explicit_foreign_non_remote_location",loc)
    return result("unknown","country_or_remote_eligibility_unconfirmed",loc)

def classify_salary(row,lines,policy):
    currency="|".join(re.escape(clean(c)) for c in policy.get("fixed_currency_aliases",[]) if clean(c))
    units=policy.get("annual_salary_units",{})
    floor=policy.get("minimum_fixed_annual")
    if not currency or not units or not isinstance(floor,(int,float)):
        return result("unknown","fixed_salary_policy_unconfigured")
    unitnames="|".join(re.escape(u) for u in sorted(units,key=len,reverse=True))
    pat=rf"(?:{currency})\s*({NUM})\s*(?:{DASH}\s*(?:(?:{currency})\s*)?({NUM})\s*)?({unitnames})"
    items=[]
    for v in labeled(lines,r"fixed salary|fixed pay|annual fixed salary|annual fixed pay|fixed annual salary|fixed annual pay"):
        m=re.fullmatch(pat,v.strip().rstrip("."),re.I)
        if not m:
            items.append(result("unknown","fixed_amount_not_explicit",v)); continue
        lo=float(m.group(1)); hi=float(m.group(2)) if m.group(2) else lo
        max_annual=hi*units[m.group(3).lower()]
        if hi<lo:
            items.append(result("unknown","invalid_fixed_range",v));continue
        items.append(result("exclude" if max_annual<floor else "pass","fixed_max_below_floor" if max_annual<floor else "fixed_max_meets_floor",v))
    # Provider generic min/max/interval and total CTC never establish fixed pay.
    return combine(items,"fixed_pay_not_explicit")

def freshness(row,started,hours):
    posted=clean(row.get("posted_date"))
    if not posted:return "unknown"
    try:
        seen=dt.datetime.fromisoformat(started.replace("Z","+00:00"))
        if len(posted)==10:
            day=dt.date.fromisoformat(posted)
            return "older_date_only" if day<(seen-dt.timedelta(hours=hours)).date() else "recent_or_uncertain_date_only"
        # Provider date-only precision normally lacks a reliable time; avoid
        # presenting serialization at midnight as a precise publication timestamp.
        if row.get("date_precision")!="verified_timestamp":
            day=dt.date.fromisoformat(posted[:10])
            return "older_date_only" if day<(seen-dt.timedelta(hours=hours)).date() else "recent_or_uncertain_date_only"
        date=dt.datetime.fromisoformat(posted.replace("Z","+00:00"))
        if date.tzinfo is None or seen.tzinfo is None or date>seen:return "unknown"
        return "recent" if seen-date<=dt.timedelta(hours=hours) else "older"
    except (ValueError,TypeError):
        return "unknown"

def annotate(row,policy,started,hours):
    lines=[clean(x).strip("• ").strip() for x in clean(row.get("description_excerpt")).splitlines() if clean(x)]
    axes={"experience":classify_experience(row,lines,(policy.get("minimum_target_years",policy["target_years"]),policy["target_years"])),
          "employment":classify_employment(row,lines),
          "location":classify_location(row,lines,policy),
          "compensation":classify_salary(row,lines,policy)}
    flags=[k for k,v in axes.items() if v["status"]=="exclude"]
    status="proposed_exclusion" if flags else "review" if any(v["status"]=="unknown" for v in axes.values()) else "candidate"
    return {"schema":1,"mode":"shadow","classification":status,"proposed_exclusion_axes":flags,"axes":axes,"freshness":freshness(row,started,hours)}

def summarize(records):
    return dict(Counter(r["preprocessing"]["classification"] for r in records if "preprocessing" in r))
