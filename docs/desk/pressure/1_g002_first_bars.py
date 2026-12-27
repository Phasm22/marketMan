import sys, pathlib; sys.path.insert(0, str(pathlib.Path(__file__).parent))
from core import *
P=panel(["SPY","QQQ"],"2014-01-01","2021-12-31"); f=lambda d:{k:round(float(v),4) for k,v in d.items()}
tr=rsi2(P); print("bars",len(P["ix"]),"trades",[len(t) for t in tr],"avg hold",np.mean([x-e for t in tr for e,x in t]))
assert abs(met(port(P,tr),P["rf"])["tot"]-fast_total(P,tr))<2e-3,(met(port(P,tr),P["rf"])["tot"],fast_total(P,tr))
m,b,em,w,p,v=bars(P,tr); print("G-002 IS",f(m),"\nSPY",f(b),"\nexpo-matched",f(em),"\nexposure",round(w,3),"null pct",p,v)
rt=[P["O"][min(x,len(P["C"])-1),i]/P["O"][e,i]-1 for i,t in enumerate(tr) for e,x in t]; print("win rate",np.mean(np.array(rt)>0),"avg trade bps",np.mean(rt)*1e4,"sd",np.std(rt)*1e4)
# breakeven alpha/trade so that CAGR bar is met
for a in range(0,400,10):
    if met(port(P,tr,alpha=a/1e4),P["rf"])["cagr"]>=b["cagr"]: print("extra bps/trade needed for CAGR bar",a);break
# buy hold control
n=len(P["C"]); PP=panel(["SPY"],"2014-01-01","2021-12-31"); 
try: print("G-001 control",bars(PP,[[(0,n)]])[4:])
except Exception as e: print("G-001 null error:",repr(e))
# constant 4% yield
rf4=np.full(n,.04/D); print("G-002 CAGR with real T-bill",f(m)["cagr"],"with constant 4%",round(met(port(P,tr,rf=rf4),rf4)["cagr"],4),"mean tbill",P["rf"].mean()*D)
