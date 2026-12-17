"""Public published ATS board reads only; no authenticated APIs or applications."""
from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from html import unescape
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import time
from urllib.parse import quote
from urllib.request import Request, urlopen

PROVIDERS = ("greenhouse", "lever", "ashby", "smartrecruiters")
class Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts=[]
    def handle_data(self,data):
        self.parts.append(data)
    def handle_starttag(self,tag,attrs):
        if tag in ("p","br","li","div","h1","h2","h3"):
            self.parts.append("\n")
def html_text(value):
    p=Text()
    p.feed(unescape(str(value or "")))
    return "".join(p.parts)

def get_json(url, timeout):
    req=Request(url,headers={"Accept":"application/json","User-Agent":"VacancyFeedEngine/1.0"})
    with urlopen(req, timeout=timeout) as response:
        return json.load(response)

class PartialBoard(Exception):
    def __init__(self,jobs,cause):
        self.jobs=jobs; self.cause=cause
        super().__init__(str(cause))

def fetch_board(board, deadline):
    provider=board["provider"]
    slug=board["slug"]
    if provider not in PROVIDERS or not re.fullmatch(r"[a-zA-Z0-9_-]+",slug):
        raise ValueError("Invalid provider/slug")
    def get(url):
        remaining=deadline-time.monotonic()
        if remaining<=0:
            raise TimeoutError("ATS budget")
        return get_json(url,min(20,remaining))
    slug=quote(slug,safe="")
    if provider=="greenhouse":
        return get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true")["jobs"]
    if provider=="ashby":
        return get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true")["jobs"]
    # Lever official posting API: continue through pages; repeated page signals failure.
    jobs=[]; seen=set(); offset=0
    while True:
        try:
            if provider=="smartrecruiters":
                page=get(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?destination=PUBLIC&offset={offset}&limit=100")["content"]
            else:
                page=get(f"https://api.lever.co/v0/postings/{slug}?mode=json&skip={offset}&limit=100")
            if not isinstance(page,list): raise ValueError("Invalid paginated ATS response")
            if not page:return jobs
            marker=tuple(str(j.get("id")) for j in page)
            if marker in seen: raise ValueError("Repeated ATS page")
        except Exception as e:
            if not jobs: raise
            raise PartialBoard(jobs,e) from e
        seen.add(marker)
        jobs.extend(page)
        if len(page)<100:return jobs
        offset+=len(page)
        time.sleep(1)

def raw_row(board,j):
    p=board["provider"]
    x={"site":"ats_"+p,"company":board["company"],"id":board["slug"]+"|"+str(j.get("id") or j.get("jobUrl") or "")}
    if p=="greenhouse":
        x.update(title=j.get("title"),location=(j.get("location") or {}).get("name"),
                 job_url=j.get("absolute_url"),job_url_direct=j.get("absolute_url"),description=html_text(j.get("content")))
        # updated_at is not a publication date.
    elif p=="lever":
        cat=j.get("categories") or {}
        x.update(title=j.get("text"),location=cat.get("location"),job_url=j.get("hostedUrl"),
                 job_url_direct=j.get("applyUrl"),job_type=cat.get("commitment"),is_remote=(j.get("workplaceType")=="remote") if j.get("workplaceType") else None,
                 description=(j.get("descriptionPlain") or html_text(j.get("description")))+"\n"+ "\n".join(html_text(v.get("content")) for v in (j.get("lists") or [])))
    elif p=="smartrecruiters":
        loc=j.get("location") or {}
        posting_id=str(j.get("id") or "")
        url=j.get("postingUrl") or ("https://jobs.smartrecruiters.com/"+board["slug"]+"/"+posting_id if posting_id.isdigit() else "")
        x.update(title=j.get("name"),location=", ".join(str(loc[k]) for k in ("city","region","country") if loc.get(k)),
                 job_url=url,job_url_direct=j.get("applyUrl"),date_posted=j.get("releasedDate"),
                 job_type=(j.get("typeOfEmployment") or {}).get("label"),is_remote=loc.get("remote"),
                 description="Provider level (not years): "+str((j.get("experienceLevel") or {}).get("label") or "")+"; reference: "+str(j.get("refNumber") or ""))
    else:
        x.update(title=j.get("title"),location=j.get("location"),job_url=j.get("jobUrl"),
                 job_url_direct=j.get("applyUrl"),job_type=j.get("employmentType"),
                 date_posted=j.get("publishedAt"), is_remote=j.get("isRemote"),
                 description="Compensation (provider data; basis not inferred): "+str(j.get("compensation") or "")+"\n"+(j.get("descriptionPlain") or html_text(j.get("descriptionHtml"))))
    return x

def collect_ats(config,out,started,smoke,normalize):
    registry=Path(config.get("registry_path", str(Path(__file__).with_name("companies.json"))))
    boards=json.loads(registry.read_text())["boards"]
    boards=list({(b["provider"],b["slug"]):b for b in boards}.values())
    statefile=out/"ats_cursor.json"
    cursor=(json.loads(statefile.read_text()).get("cursor",0) if statefile.exists() else 0) % max(1,len(boards))
    ordered=boards[cursor:]+boards[:cursor]
    if smoke:
        ordered=list({b["provider"]:b for b in reversed(ordered)}.values())
    budget=time.monotonic()+min(config.get("ats_budget_seconds",120),config["runtime_budget_seconds"])
    limit=len(PROVIDERS) if smoke else config.get("ats_active_boards",100)
    concurrency=1 if smoke else min(3,max(1,config.get("ats_concurrency",1)))
    rows=[]; coverage=[]; attempted=0; blocked=set(); active=set()
    def query(board):
        return {"term":"all published roles: "+board["company"],"location":"Employer board","remote":False}
    def read(board):
        source="ats_"+board["provider"]
        q=query(board)
        stop=False
        try:
            status="returned"; note="Published board snapshot; may include older or non-India roles"
            try:
                jobs=fetch_board(board,budget)
            except PartialBoard as e:
                jobs=e.jobs; status="partial"; note=f"Partial board: {type(e.cause).__name__}"
                stop=getattr(e.cause,"code",None) in (401,403,429)
            current=[r for j in jobs if (r:=normalize(raw_row(board,j),q,started)) is not None]
            entry={**q,"status":status,"source_counts":{source:len(current)},"raw_count":len(jobs),"invalid_count":len(jobs)-len(current),"cap_hits":[],"zero_sources":[source] if not current else [],"note":note}
        except Exception as e:
            code=getattr(e,"code",None)
            stop=code in (401,403,429)
            current=[]
            entry={**q,"status":"error","source_counts":{source:0},"cap_hits":[],"note":f"Board retrieval failed: {type(e).__name__} {code or ''}"}
        # Same provider remains occupied during cooldown, including failures.
        if not smoke:time.sleep(1)
        return current,entry,stop
    queue=list(enumerate(ordered)); attempted_indices=set(); inflight={}
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        while queue or inflight:
            while (len(inflight)<concurrency and attempted<limit and budget-time.monotonic()>=5):
                pos=next((i for i,(_,b) in enumerate(queue) if b["provider"] not in active|blocked),None)
                if pos is None:break
                i,board=queue.pop(pos)
                provider=board["provider"];active.add(provider)
                attempted+=1;attempted_indices.add(i)
                inflight[pool.submit(read,board)]=provider
            if not inflight:break
            done,_=wait(inflight,return_when=FIRST_COMPLETED)
            for f in done:
                provider=inflight.pop(f);active.remove(provider)
                r,c,stop=f.result()
                rows.extend(r);coverage.append(c)
                if stop:blocked.add(provider)
    for _,board in queue:
        source="ats_"+board["provider"]
        coverage.append({**query(board),"status":"deferred","source_counts":{source:0},"cap_hits":[],"note":"Rotating board queue, time budget or provider block"})
    if not smoke:
        # Rotate from the first unattempted board rather than skipping it when
        # parallel providers complete out of order. If all attempted, advance.
        first=next((i for i in range(len(ordered)) if i not in attempted_indices),None)
        step=first if first is not None and first>0 else max(1,attempted)
        statefile.parent.mkdir(parents=True,exist_ok=True)
        statefile.write_text(json.dumps({"cursor":(cursor+step)%max(1,len(boards))})+"\n")
    return rows,coverage
