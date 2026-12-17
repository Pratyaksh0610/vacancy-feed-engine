"""Narrow private-feed transport; never log private data or credentials."""
import argparse
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT=Path(__file__).resolve().parent
RID=re.compile(r"\d{8}T\d{6}Z-[a-f0-9]{8}")
SHARD=re.compile(r"jobs-\d{3,}\.json")
REPO=re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")

def private_url():
    repo=os.environ.get("PRIVATE_REPOSITORY","")
    if not REPO.fullmatch(repo): raise ValueError("Missing or invalid private destination")
    return "https://github.com/"+repo+".git"

def auth_env():
    token=os.environ.get("PRIVATE_REPOSITORY_TOKEN","")
    if not token: raise ValueError("Missing private repository credential")
    encoded=base64.b64encode(("x-access-token:"+token).encode()).decode()
    env={k:v for k,v in os.environ.items() if not k.startswith("GIT_CONFIG_")}
    env.update(GIT_TERMINAL_PROMPT="0",GIT_CONFIG_COUNT="1",GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",GIT_CONFIG_VALUE_0="AUTHORIZATION: basic "+encoded)
    env.pop("PRIVATE_REPOSITORY_TOKEN",None)
    return env

def call(args,cwd=None,env=None):
    p=subprocess.run(args,cwd=cwd,env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,check=False)
    if p.returncode: raise RuntimeError("Command failed; private diagnostics suppressed")
    return p.stdout

def jread(path):
    if not path.is_file() or path.is_symlink(): raise ValueError("Missing or unsafe JSON file")
    return json.loads(path.read_text())

def validate_feed(store):
    root=store/"data"
    if root.is_symlink() or not root.is_dir(): raise ValueError("Invalid data directory")
    index=jread(root/"latest.json")
    if index["schema"]!=1 or not index["runs"]: raise ValueError("Invalid index")
    latest=index["runs"][0]
    rid=latest["run_id"]
    if not RID.fullmatch(rid): raise ValueError("Invalid run identifier")
    runpath=root/"runs"/rid
    if runpath.is_symlink() or runpath.parent.is_symlink(): raise ValueError("Unsafe run path")
    expected="data/runs/"+rid+"/manifest.json"
    if latest["path"]!=expected: raise ValueError("Invalid manifest reference")
    m=jread(runpath/"manifest.json")
    if m["schema"]!=1 or m["run_id"]!=rid or m["mode"]!=latest["mode"]: raise ValueError("Invalid manifest")
    keys=set(); count=0; paths=set(); annotations={}
    for shard in m["shards"]:
        path=Path(shard["path"])
        if str(path.parent)!="data/runs/"+rid or not SHARD.fullmatch(path.name) or str(path) in paths:
            raise ValueError("Invalid shard path")
        paths.add(str(path))
        rows=jread(runpath/path.name)
        if not isinstance(rows,list) or len(rows)!=shard["count"]: raise ValueError("Invalid shard contents")
        for row in rows:
            k=row.get("key","")
            if not re.fullmatch(r"JobSpy\|[a-f0-9]{32}",k) or k in keys: raise ValueError("Invalid or duplicate key")
            keys.add(k)
            if m.get("preprocessing"):
                a=row.get("preprocessing",{})
                label=a.get("classification")
                if a.get("schema")!=1 or a.get("mode")!="shadow" or label not in ("candidate","review","proposed_exclusion"):
                    raise ValueError("Invalid row annotation")
                annotations[label]=annotations.get(label,0)+1
        count+=len(rows)
    if count!=m["unique_count"] or count!=latest["unique_count"] or m["raw_count"]<count: raise ValueError("Count mismatch")
    pre=m.get("preprocessing")
    if pre:
        if pre.get("schema")!=1 or pre.get("mode")!="shadow" or pre.get("raw_records_removed")!=0 or sum(pre["counts"].values())!=count or pre["counts"]!=annotations:
            raise ValueError("Invalid preprocessing summary")
    return rid

def checkout(store):
    if store.exists(): raise ValueError("Private workspace already exists")
    call(["git","clone","--quiet","--branch","main","--depth","1",private_url(),str(store)],env=auth_env())
    # No credentials or HTTP headers persisted to git config.
    if call(["git","remote","get-url","origin"],cwd=store).strip()!=private_url(): raise ValueError("Wrong private destination")
    print("Private configuration and state retrieved.")

def collect(store,smoke):
    cfg=jread(store/"config.json")
    jread(store/"companies.json")
    for key in ("country_indeed","national_location","smoke_location"):
        if not isinstance(cfg.get(key),str) or not cfg[key]: raise ValueError("Private country configuration required")
    if not 0<cfg["runtime_budget_seconds"]<=6300 or not 0<cfg["ats_budget_seconds"]<=3600:
        raise ValueError("Configured collector budget exceeds approved bounds")
    if not 1<=cfg.get("ats_concurrency",1)<=3 or not 1<=cfg.get("ats_active_boards",100)<=500:
        raise ValueError("Configured board limits exceed approved bounds")
    policy=cfg.get("preprocessing")
    if policy and (policy.get("mode")!="shadow" or not isinstance(policy.get("target_years"),(int,float))):
        raise ValueError("Only validated shadow-mode annotations are allowed")
    if (store/"data").is_symlink(): raise ValueError("Unsafe output path")
    prior=None
    idx=store/"data"/"latest.json"
    if idx.exists():
        prior=jread(idx)["runs"][0]["run_id"]
    args=[sys.executable,str(ROOT/"collector.py"),"--config",str(store/"config.json"),"--registry",str(store/"companies.json"),"--output-dir",str(store/"data")]
    if smoke: args.append("--smoke")
    env={k:v for k,v in os.environ.items() if k not in ("PRIVATE_REPOSITORY_TOKEN","PRIVATE_REPOSITORY","GITHUB_TOKEN","GH_TOKEN")}
    call(args,env=env)
    rid=validate_feed(store)
    if rid==prior: raise ValueError("No new validated run")
    print("Collection completed; raw results retained only in the private workspace.")

def publish(store):
    validate_feed(store)
    if call(["git","remote","get-url","origin"],cwd=store).strip()!=private_url(): raise ValueError("Wrong private target")
    call(["git","config","user.name","github-actions[bot]"],cwd=store)
    call(["git","config","user.email","41898282+github-actions[bot]@users.noreply.github.com"],cwd=store)
    call(["git","add","--","data"],cwd=store)
    changed=call(["git","diff","--cached","--name-only","-z"],cwd=store).split("\0")
    changed=[p for p in changed if p]
    if not changed or any(not p.startswith("data/") for p in changed): raise ValueError("No new managed data or unexpected changes")
    call(["git","commit","--quiet","-m","Publish private vacancy feed run"],cwd=store)
    # No force or automatic retry. A concurrent update rejects the push.
    call(["git","push","--quiet","origin","HEAD:main"],cwd=store,env=auth_env())
    print("Validated feed committed to private destination.")

def main():
    p=argparse.ArgumentParser()
    p.add_argument("action",choices=["checkout","collect","publish"])
    p.add_argument("--store",required=True,type=Path)
    p.add_argument("--smoke",choices=["true","false"],default="true")
    a=p.parse_args()
    # Prevent writing into the public checkout, even by misconfiguration.
    store=a.store.resolve()
    if store==ROOT or ROOT in store.parents: raise SystemExit("Private workspace must be outside public checkout")
    try:
        if a.action=="checkout": checkout(store)
        elif a.action=="collect": collect(store,a.smoke=="true")
        else: publish(store)
    except Exception:
        print("Private feed step failed; no private diagnostics printed.",file=sys.stderr)
        raise SystemExit(1)

if __name__=="__main__":
    main()
