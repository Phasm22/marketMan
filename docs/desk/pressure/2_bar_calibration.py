import sys, pathlib; sys.path.insert(0, str(pathlib.Path(__file__).parent))
from core import *
np.seterr(all="ignore")
P=panel(["SPY","QQQ"],"2014-01-01","2021-12-31"); T=len(P["C"]); tr=rsi2(P); H=[np.array([x-e for e,x in t]) for t in tr]
g=np.random.default_rng(7); N=null(P,tr,20000,99)
print("A. in-sample pass rate per bar, random entries (G-002 trade count + holds) with a planted edge; 1000 each")
for a in(0,10,20,40,80,130,200):
    V=[bars(P,[rand_trades(g,T,h) for h in H],alpha=a/1e4,nul=N)[5] for _ in range(1000)]
    d=pd.DataFrame(V).astype(float); 
    skill=(d.null); print(a,"bps",d.mean().round(3).to_dict(),"ALL",round(d.all(axis=1).mean(),3))
rt=[P["O"][x if x<T else T-1,i]/P["O"][e,i]-1 for _ in range(300) for i,h in enumerate(H) for e,x in rand_trades(g,T,h)]
print("random-entry mean trade bps",round(np.mean(rt)*1e4,1),"sd",round(np.std(rt)*1e4,1))
print("B. 60-trading-day forward: random windows, 2 trades/symbol of 4d")
def fwd(L,syms_P,k,a,R=1500,q=.95):
    out=[]
    full=syms_P; TT=len(full["C"])
    for _ in range(R):
        s=g.integers(1,TT-L); W=dict(O=full["O"][s:s+L],C=full["C"][s:s+L],rf=full["rf"][s:s+L]); 
        t=[rand_trades(g,L,np.full(k,4)) for _ in range(W["O"].shape[1])]
        out.append(bars(W,t,seed=int(g.integers(1e9)),n=300,alpha=a/1e4)[5])
    d=pd.DataFrame(out).astype(float); return d.mean().round(3).to_dict(),round(d.all(axis=1).mean(),3)
for a in(0,20,40,80): print(a,"bps",*fwd(60,P,2,a,600))
print("C. SPY judged by the overfit guard against itself (IS 8y, holdout 3y)")
f=load("SPY"); r=np.log(f.adj).diff().dropna(); rf=load("%5EIRX").close.reindex(r.index).ffill()/100/D
x=(r-rf).to_numpy(); sh=lambda z:z.mean()/z.std()*D**.5
R=[(sh(x[i:i+8*D]),sh(x[i+8*D:i+11*D])) for i in range(0,len(x)-11*D,21)]; R=np.array(R); print("windows",len(R),"SPY passes",round((R[:,1]>=.5*R[:,0]).mean(),3))
print("D. kill switch at 1.5x benchmark drawdown: killed within 60 days")
def kill(kind,R=2000,floor=0.):
    c=0;days=[]
    for _ in range(R):
        s=g.integers(1,T-60); W=dict(O=P["O"][s:s+60],C=P["C"][s:s+60],rf=P["rf"][s:s+60]); b=hold(W)
        r=hold(W,1) if kind=="hold QQQ" else hold(W)-g.normal(0,1e-3,60) if kind=="SPY +-10bp noise" else port(W,[rand_trades(g,60,np.full(2,4)) for _ in range(2)])
        dd=lambda z:np.maximum.accumulate(1-np.cumprod(1+z)/np.maximum.accumulate(np.r_[1,np.cumprod(1+z)])[1:])
        k=dd(r)>np.maximum(1.5*dd(b),floor); 
        if k.any(): c+=1;days.append(int(k.argmax())+1)
    return round(c/R,3),"median day",np.median(days) if days else None
for k in("SPY +-10bp noise","hold QQQ","random 2x2 trades"): print(k,kill(k),"with 5% floor",kill(k,floor=.05))
print("E. family error, zero edge: trial rule 1-.05/t, best of n")
Z=g.random((200000,100)); 
for n in(1,5,10,20,100):
    t=np.arange(1,n+1); print(n,"trials: spec rule",round((Z[:,:n]>1-.05/t).any(1).mean(),3),"| .05/budget",round((Z[:,:n]>1-.05/n).any(1).mean(),3),"| n concurrent goals, 1 trial each",round((Z[:,:n]>.95).any(1).mean(),3))
