import sys, pathlib; here = pathlib.Path(__file__).parent; sys.path[:0] = [str(here), str(here.parents[2])]
import numpy as np
from core import *
from desk import data as dd,strategy as ds,engine as de,evaluate as ev
W=("2014-01-01","2021-12-31"); sn=dd.load(dd.latest())
for f in("rsi2-spy-qqq","rsi2-nine-etfs"):
    s=ds.load(f"{here.parents[2]}/strategies/{f}.yaml"); syms=s.symbols; p=dd.panel(sn,syms,*W); P=panel(syms,*W)
    assert list(p.dates)==[str(d.date()) for d in P["ix"]]
    sc=de.schedule(p,s); mine=rsi2(P); T=len(p.dates)
    print(f,"same trades",all([(a,b if b is not None else T) for a,b in sc[x]]==mine[i] for i,x in enumerate(syms)),sum(map(len,mine)))
    if f.endswith("qqq"):
        r=de.run(p,s); m=ev.metrics(r.equity,p.rf.loc[p.dates],r.trades,r.held); q=met(port(P,mine),P["rf"])
        print({k:(round(m[a],5),round(float(q[k]),5)) for k,a in(("tot","total"),("sharpe","sharpe"),("dd","max_drawdown"))})
        print("null pct codex",ev.null(p,r,20000,1)["percentile"],"mine",(null(P,mine,20000,2)<q["tot"]).mean())
