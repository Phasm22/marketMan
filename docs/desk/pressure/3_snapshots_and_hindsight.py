import sys, pathlib; sys.path.insert(0, str(pathlib.Path(__file__).parent))
from core import *
import hashlib
print("1. raw OHLC + events stable across fetches? own adjustment vs Yahoo")
def raw(s,d):
    j=json.load(open(f"{d}/{s}.json"));q=j["indicators"]["quote"][0]
    rows=[(t//86400,)+tuple(round(q[k][i],4) for k in("open","high","low","close"))+(q["volume"][i],) for i,t in enumerate(j["timestamp"])]
    ev=sorted((e,int(k)//86400,round(v.get("amount",0) or v.get("numerator",0)/v.get("denominator",1),6)) for e,x in j.get("events",{}).items() for k,v in x.items())
    return rows,ev
for s in("SPY","QQQ"):
    (a,ea),(b,eb)=raw(s,"data"),raw(s,"data2"); h=lambda z:hashlib.sha256(repr(z).encode()).hexdigest()[:12]
    print(s,"sha",h((a,ea)),h((b,eb)),"rows differing",sum(x!=y for x,y in zip(a,b)))
    f=load(s); c=f.close.to_numpy(); fac=np.ones(len(c)); day=np.array([x[0] for x in a])
    for e,t,v in ea:
        if e=="dividends":
            i=np.searchsorted(day,t); 
            if 0<i<len(c): fac[:i]*=1-v/c[i-1]
    print("  max |own adj/yahoo adj -1| bps",round(np.abs(c*fac/f.adj.to_numpy()-1).max()*1e4,3))
print("2. zero-edge random timing on today's winners vs SPY, 2014-2021 (4d holds, 60% invested)")
g=np.random.default_rng(3)
for u in(["NVDA","AAPL","MSFT"],["XLE","XLF","XLK"],["IWM","EFA","TLT"]):
    P=panel(["SPY"]+u,"2014-01-01","2021-12-31"); Q=dict(O=P["O"][:,1:],C=P["C"][:,1:],rf=P["rf"]); b=met(hold(P),P["rf"]); T=len(P["C"]); k=int(T*.6/4)
    Rr=[met(port(Q,[rand_trades(g,T,np.full(k,4)) for _ in u],cost=5e-4),P["rf"]) for _ in range(300)]
    print(u,"beats SPY CAGR",np.mean([r["cagr"]>=b["cagr"] for r in Rr]).round(3),"beats Sharpe",np.mean([r["sharpe"]>=b["sharpe"] for r in Rr]).round(3))
