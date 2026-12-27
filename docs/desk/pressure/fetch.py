import sys,time,json,requests
out=sys.argv[1]
for s in sys.argv[2:]:
    for h in("query1","query2"):
        r=requests.get(f"https://{h}.finance.yahoo.com/v8/finance/chart/{s}",params=dict(period1=0,period2=int(time.time()),interval="1d",events="div,splits"),headers={"User-Agent":"Mozilla/5.0"},timeout=30)
        if r.ok:break
        time.sleep(3)
    j=r.json()["chart"]["result"][0] if r.ok else None
    if j: json.dump(j,open(f"{out}/{s}.json","w"))
    print(s,r.status_code,len(j["timestamp"]) if j else r.text[:100]);time.sleep(1.2)
