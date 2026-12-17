"""Configurable public vacancy feed discovery with auditable partial coverage."""
from __future__ import annotations

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import uuid4

UTC = dt.timezone.utc
SHARD_BYTES = 35_000
SCHEMA = 1

def now():
    return dt.datetime.now(UTC)

def dump(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n", encoding="utf-8")

def clean(value):
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return ""
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    return str(value).strip()

def canonical(url):
    if not url:
        return ""
    try:
        u = urlsplit(url)
        if u.scheme not in ("http", "https") or not u.hostname:
            return ""
        host = u.hostname.lower()
        if host.endswith(".linkedin.com") or host == "linkedin.com":
            m = re.search(r"/jobs/view/(?:[^/]*-)?(\d+)/?", u.path)
            if m:
                return "https://www.linkedin.com/jobs/view/" + m.group(1)
        keep = [(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True)
                if not k.lower().startswith("utm_") and k.lower() not in
                {"trk", "trackingid", "refid", "ref", "from", "source", "campaign", "fbclid", "gclid"}]
        return urlunsplit((u.scheme.lower(), u.netloc.lower(), u.path.rstrip("/"), urlencode(sorted(keep)), ""))
    except ValueError:
        return ""

def snippet(description):
    # Excerpts include experience-related lines even when below the leading excerpt.
    desc = clean(description)
    lines = desc.splitlines()
    matches = [line.strip() for line in lines if re.search(r"\b(?:years?|yrs?|experience)\b", line, re.I)]
    evidence = "\n".join(dict.fromkeys(matches))[:1600]
    return (desc[:2000] + ("\n\nExperience excerpts (original wording):\n" + evidence if evidence else ""))[:3700]

def normalize(raw, query, received):
    source = clean(raw.get("site")).lower()
    url = canonical(clean(raw.get("job_url")))
    sid = clean(raw.get("id"))
    # Require a real listing URL, not a search result or invented ID.
    if not source or not url or not clean(raw.get("title")):
        return None
    key = source + "|" + (sid or url)
    salary = {k: clean(raw.get(k)) for k in ("min_amount", "max_amount", "currency", "interval", "salary_source")}
    return {
        "key": "JobSpy|" + hashlib.sha256(key.encode()).hexdigest()[:32],
        "source": source, "source_id": sid, "title": clean(raw.get("title")),
        "company": clean(raw.get("company")), "location": clean(raw.get("location")),
        "posted_date": clean(raw.get("date_posted")), "date_precision": "provider_reported_date" if clean(raw.get("date_posted")) else "unknown",
        "first_seen_utc": received, "url": url, "direct_url": canonical(clean(raw.get("job_url_direct"))),
        "experience_range": clean(raw.get("experience_range")),
        "description_excerpt": snippet(raw.get("description")),
        "salary": salary, "remote": clean(raw.get("is_remote")), "job_type": clean(raw.get("job_type")),
        "query": query["term"], "search_location": query["location"]
    }

def plan(config, smoke):
    if smoke:
        return [{"term": config.get("smoke_term", "software engineer"), "location": config.get("smoke_location", "United States"), "remote": False}]
    # Interleave national aliases and hub searches so a timeout does not entirely lose either group.
    nationwide = [{"term": t, "location": config.get("national_location", "United States"), "remote": False} for t in config["nationwide_terms"]]
    hubs = [{"term": t, "location": h, "remote": False} for t in config.get("hub_terms", [config["hub_term"]]) for h in config["hubs"]]
    remote = [{"term": t, "location": config.get("national_location", "United States"), "remote": True} for t in config["remote_terms"]]
    from itertools import zip_longest
    return [q for group in zip_longest(nationwide, hubs, remote) for q in group if q]

def fetch_child(query, config, limit, target):
    from jobspy import scrape_jobs
    frame = scrape_jobs(
        site_name=config["sources"], search_term=query["term"], location=query["location"],
        country_indeed=config.get("country_indeed", "USA"), results_wanted=limit, hours_old=query.get("window_hours",config["hours_old"]),
        is_remote=query["remote"], verbose=1,
        offset=query.get("offset", 0),
    )
    # Pandas to_json handles NaN/NaT/date fields without fabricating values.
    target.write_text(json.dumps({"rows": json.loads(frame.to_json(orient="records", date_format="iso")),
        "errors": frame.attrs.get("errors", {}), "warnings": frame.attrs.get("warnings", {})}, default=str), encoding="utf-8")

def fetch_query(query, config, limit, timeout):
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "result.json"
        args = [sys.executable, str(Path(__file__).resolve()), "--child", json.dumps(query), json.dumps(config), str(limit), str(target)]
        try:
            p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return [], "timeout", "Query exceeded time limit"
        log = (p.stderr + "\n" + p.stdout).strip()
        # Never print request headers or environment; only short diagnostics.
        warnings = [re.sub(r"https?://\S+", "[URL]", x)[:300] for x in log.splitlines()
                    if re.search(r"error|warn|failed|429|403|captcha", x, re.I)]
        note = " | ".join(warnings)[:900]
        if p.returncode or not target.exists():
            return [], "error", note or f"Collector subprocess exit {p.returncode}"
        payload = json.loads(target.read_text())
        structured = str(payload.get("errors", {})) + " " + str(payload.get("warnings", {}))
        if payload.get("errors") or payload.get("warnings"):
            note = (note + " | " + re.sub(r"https?://\S+", "[URL]", structured))[:900]
        return payload["rows"], "partial" if warnings or payload.get("errors") or payload.get("warnings") else "returned", note

def write_run(out, run_id, started, mode, records, coverage, config):
    prefix = f"runs/{run_id}"
    from preprocess import annotate, summarize
    policy=config.get("preprocessing")
    by_key = {}
    variants = {}
    for row in records:
        if policy and policy.get("mode")=="shadow":
            row={**row,"preprocessing":annotate(row,policy,started,config["hours_old"])}
            # Preserve materially distinct eligibility evidence across identical
            # source keys. Conflicts must not turn into silent exclusions.
            variant=row["preprocessing"]
            saved=variants.setdefault(row["key"],[])
            if variant not in saved:saved.append(variant)
        old = by_key.get(row["key"])
        if old is None or len(row["description_excerpt"]) > len(old["description_excerpt"]):
            by_key[row["key"]] = row
    unique = list(by_key.values())
    if policy and policy.get("mode")=="shadow":
        urls={}
        for row in unique:
            alternatives=variants[row["key"]]
            annotation=row["preprocessing"]
            if len(alternatives)>1:
                annotation={**annotation,"classification":"review","proposed_exclusion_axes":[],
                            "alternate_annotations":alternatives,"conflicting_source_evidence":True}
                row["preprocessing"]=annotation
            # Exact matching URL is a *hint*, never a removal across source IDs.
            if row["url"] in urls:
                annotation["exact_url_duplicate_hint"]=urls[row["url"]]
            else:urls[row["url"]]=row["key"]
    shards = []
    batch = []
    def flush():
        if batch:
            rel = f"{prefix}/jobs-{len(shards)+1:03}.json"
            dump(out / rel, batch)
            shards.append({"path": "data/" + rel, "count": len(batch)})
    for row in unique:
        candidate = batch + [row]
        if batch and len(json.dumps(candidate, ensure_ascii=False, separators=(",", ":")).encode()) > SHARD_BYTES:
            flush()
            batch = []
        batch.append(row)
    flush()
    manifest = {
        "schema": SCHEMA, "run_id": run_id, "mode": mode, "started_utc": started, "finished_utc": now().isoformat(),
        "sources": config["sources"], "hours_old": config["hours_old"], "raw_count": len(records), "unique_count": len(unique),
        "shards": shards, "coverage": coverage,
        "notice": "Provider-reported dates/results may be incomplete; zero, saturated batches, repeated pages, logged warnings, deferred queries, or capped catch-up windows are not proof of complete coverage. No experience or salary filtering."
    }
    if policy and policy.get("mode")=="shadow":
        manifest["preprocessing"]={"schema":1,"mode":"shadow","counts":summarize(unique),"raw_records_removed":0}
    path = f"{prefix}/manifest.json"
    dump(out / path, manifest)
    indexpath = out / "latest.json"
    previous = json.loads(indexpath.read_text()).get("runs", []) if indexpath.exists() else []
    index = [{"run_id": run_id, "path": "data/" + path, "mode": mode, "unique_count": len(unique), "started_utc": started}]
    index.extend(item for item in previous if item["run_id"] != run_id)
    dump(indexpath, {"schema": SCHEMA, "runs": index[:16]})
    # Only prune old managed run directories. Git history still preserves all runs.
    import shutil
    keep = {item["run_id"] for item in index[:16]}
    for directory in (out / "runs").iterdir():
        if directory.is_dir() and re.fullmatch(r"\d{8}T\d{6}Z-[a-f0-9]{8}", directory.name) and directory.name not in keep:
            shutil.rmtree(directory)
    return manifest

def query_key(q):
    return q["term"], q["location"], q["remote"]

def catchup_window(started, anchor, normal, maximum):
    """Include the missed prior window after an incomplete or delayed search.
    Bound catch-up workload; explicitly log gaps beyond this bound.
    """
    if not anchor:
        return normal, False
    try:
        elapsed = max(0, (dt.datetime.fromisoformat(started)-dt.datetime.fromisoformat(anchor)).total_seconds()/3600)
    except (TypeError,ValueError):
        return normal, True
    needed=normal+math.ceil(elapsed)
    return min(maximum,needed), needed>maximum

def source_queue(queries, pending, started=None, normal=15, maximum=48, missed_anchor=None):
    # Give fresh high-priority partitions a chance each run, even with a long
    # backlog. A provider offset is only meaningful within that same query
    # execution; restart from page zero across runs rather than skipping new jobs.
    if started is None:  # Compatibility for callers inspecting the queue.
        valid = {query_key(q) for q in queries}
        result, seen = deque(), set()
        for q in [*pending,*queries]:
            key=query_key(q)
            if key in valid and key not in seen:
                seen.add(key); result.append(q)
        return result
    valid={query_key(q):q for q in queries}
    old={query_key(q):q for q in pending if query_key(q) in valid}
    order=[]
    # Interleave current plan (especially first high-priority entries) and old
    # work, so neither past deferred partitions nor fresh postings starve.
    from itertools import zip_longest
    for pair in zip_longest(queries,old.values()):
        order.extend(q for q in pair if q is not None)
    result,seen=deque(),set()
    for q in order:
        key=query_key(q)
        if key in seen:continue
        seen.add(key)
        previous=old.get(key,{})
        anchor=previous.get("anchor",missed_anchor) or missed_anchor
        hours,gap=catchup_window(started,anchor,normal,maximum)
        result.append({**valid[key],"offset":0,"anchor":anchor or started,"window_hours":hours,"catchup_capped":gap,
                       "resumed":bool(previous) or bool(missed_anchor)})
    return result

def collect_site(source, config, queries, pending, deadline, started, smoke):
    queue = source_queue(queries, pending, started if not smoke else None, config["hours_old"], config.get("catchup_max_hours",48), config.get("missed_anchor"))
    rows, coverage, retry = [], [], []
    limit = 5 if smoke else config["batch_size"]
    single = {**config, "sources": [source]}
    # A provider gets its own worker, so a slow board cannot consume another's budget.
    while queue and deadline - time.monotonic() >= 8:
        query = queue.popleft()
        offset = query.get("offset", 0)
        remaining = deadline - time.monotonic()
        raw, status, note = fetch_query(query, single, limit, min(config["query_timeout_seconds"], remaining))
        current = [x for r in raw if (x := normalize(r, query, started)) is not None]
        current = [r for r in current if r["source"] == source]
        page_keys = sorted({r["key"] for r in current})
        fingerprint = hashlib.sha256(json.dumps(page_keys).encode()).hexdigest()
        repeated = bool(page_keys) and fingerprint == query.get("previous_page")
        saturated = len(raw) >= limit
        blocked = bool(re.search(r"429|403|captcha|blocked|rate.limit|unauthori[sz]ed", note, re.I))
        rows.extend(current)
        entry = {**{k: query[k] for k in ("term","location","remote")}, "offset": offset, "window_hours":query.get("window_hours",config["hours_old"]),
                 "catchup_capped":query.get("catchup_capped",False), "resumed":query.get("resumed",False),
                 "status": "repeated_page" if repeated else status, "source_counts": {source:len(current)},
                 "raw_count": len(raw), "invalid_count": len(raw)-len(current),
                 "note": note, "cap_hits": [source] if saturated else [],
                 "zero_sources": [source] if not current else []}
        coverage.append(entry)
        if not smoke:
            if blocked:
                # Respect a provider block; retry at the next scheduled opportunity,
                # and do not circumvent via credentials, proxies or rapid retry.
                queue.append(query)
                break
            if status in ("error","timeout","partial"):
                # Partial data is published; retry partition in next run without
                # an immediate loop. A cursor is not proof of a stable result set.
                retry.append(query)
                time.sleep(1)
                continue
            if saturated and not repeated:
                # Continue paging on saturation, but rotate behind other partitions.
                queue.append({**query, "offset":offset+len(raw), "previous_page":fingerprint})
            if repeated:
                entry["note"] = (note+" | Provider returned repeated page; offset unverified; partition needs alternative narrower search").strip(" |")
            time.sleep(1)
        print(f"{source}: {query['term']} / {query['location']} / offset={offset}: {entry['status']}, {len(current)}", flush=True)
    if not smoke:
        queue.extend(retry)
        for q in queue:
            coverage.append({**{k:q[k] for k in ("term","location","remote")},"offset":q.get("offset",0), "window_hours":q.get("window_hours",config["hours_old"]),
                "catchup_capped":q.get("catchup_capped",False), "status":"deferred","source_counts":{source:0},"note":"Pending next run; no completeness claim","cap_hits":[]})
    return rows, coverage, list(queue)

def run(config, out, smoke=False):
    started = now()
    run_id = started.strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
    deadline = time.monotonic() + config["runtime_budget_seconds"]
    queries = plan(config, smoke)
    statepath = out / "pending.json"
    state = json.loads(statepath.read_text()) if statepath.exists() else {}
    # Missing scheduled scans are exceptional. Widen only when actual elapsed
    # time between runs exceeds the configured rolling window.
    indexpath=out/"latest.json"
    if not smoke and indexpath.exists():
        latest=next((r for r in json.loads(indexpath.read_text()).get("runs",[]) if r.get("mode")=="scheduled"),None)
        if latest and latest.get("started_utc"):
            prev=dt.datetime.fromisoformat(latest["started_utc"])
            if (started-prev).total_seconds()>config["hours_old"]*3600:
                config={**config,"missed_anchor":latest["started_utc"]}
    rows, coverage, pending = [], [], {}
    with ThreadPoolExecutor(max_workers=len(config["sources"])+1) as pool:
        from ats import collect_ats, PROVIDERS
        ats_future = pool.submit(collect_ats,config,out,started.isoformat(),smoke,normalize)
        futures = {s:pool.submit(collect_site,s,config,queries,state.get(s,[]) if not smoke else [],deadline,started.isoformat(),smoke) for s in config["sources"]}
        for source, future in futures.items():
            r,c,q = future.result()
            rows.extend(r); coverage.extend(c); pending[source]=q
        ats_rows, ats_coverage = ats_future.result()
        rows.extend(ats_rows)
        coverage.extend(ats_coverage)
    if not smoke:
        dump(statepath, pending)
    manifested = {**config, "sources":config["sources"]+["ats_"+p for p in PROVIDERS]}
    return write_run(out, run_id, started.isoformat(), "smoke" if smoke else "scheduled", rows, coverage, manifested)

def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--child":
        _, _, query, config, limit, target = sys.argv
        fetch_child(json.loads(query), json.loads(config), int(limit), Path(target))
        return
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=Path(__file__).with_name("config.json"))
    parser.add_argument("--output-dir", type=Path, default=Path(__file__).with_name("data"))
    parser.add_argument("--registry", type=Path, help="Employer board registry; defaults to sample registry")
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    config = json.loads(args.config.read_text())
    if args.registry:
        config["registry_path"] = str(args.registry.resolve())
    manifest = run(config, args.output_dir, args.smoke)
    print(json.dumps({k: manifest[k] for k in ("run_id", "mode", "raw_count", "unique_count", "shards")}, ensure_ascii=False))

if __name__ == "__main__":
    main()
