"""Prototype of the desk spec's evaluator (2026-12-27), for pressure testing the bars. numpy/pandas only."""
import json, numpy as np, pandas as pd
D=252
def load(sym,d="data"):
    j=json.load(open(f"{d}/{sym}.json")); q=j["indicators"]["quote"][0]
    ix=pd.to_datetime(np.array(j["timestamp"])+j["meta"]["gmtoffset"],unit="s").normalize()
    f=pd.DataFrame({k:q[k] for k in("open","high","low","close","volume")},index=ix)
    f["adj"]=j["indicators"].get("adjclose",[{"adjclose":q["close"]}])[0]["adjclose"]
    f=f[~f.index.duplicated(keep="last")].dropna(subset=["open","close","adj"])
    f["ao"]=f.open*f.adj/f.close
    return f
def panel(syms,a,b,d="data"):
    fs=[load(s,d) for s in syms]; ix=fs[0].index
    for f in fs[1:]: ix=ix.intersection(f.index)
    O=np.column_stack([f.ao.reindex(ix) for f in fs]); C=np.column_stack([f.adj.reindex(ix) for f in fs])
    r=load("%5EIRX",d).close.reindex(ix).ffill().bfill().to_numpy()/100
    m=(ix>=a)&(ix<=b)
    return dict(ix=ix[m],O=O[m],C=C[m],rf=r[m]/D,full=(ix,O,C,m))
def sleeve(o,c,trades,rf,cost,alpha=0.0):
    """daily returns of one sleeve; trades=[(e,x)] fill at open e / open x (x<=T; x==T means still open at end). alpha=planted edge per trade."""
    T=len(c); pc=np.r_[o[0],c[:-1]]; r=rf.copy()
    for e,x in trades:
        h=max(x-e,1)
        r[e]=c[e]/o[e]*(1-cost)-1
        if x>e+1: r[e+1:x]=c[e+1:x]/pc[e+1:x]-1
        r[e:min(e+h,T)]+=alpha/h
        if x<T: 
            g=o[x]/pc[x]*(1-cost)
            r[x]=g*(1+rf[x])-1 if x!=e else r[x]
    # back to back exit+entry on the same open: entry overwrote exit; callers keep a gap >=1
    return r
def port(P,tr,cost=5e-4,alpha=0.0,rf=None):
    rf=P["rf"] if rf is None else rf; n=P["O"].shape[1]
    eq=np.column_stack([np.cumprod(1+sleeve(P["O"][:,i],P["C"][:,i],tr[i],rf,cost,alpha)) for i in range(n)]).mean(1)
    return np.r_[eq[0]-1,eq[1:]/eq[:-1]-1]
def met(r,rf):
    e=np.cumprod(1+r); y=len(r)/D; x=r-rf; pk=np.maximum.accumulate(np.r_[1,e])[1:]
    return dict(tot=e[-1]-1,cagr=e[-1]**(1/y)-1,sharpe=x.mean()/x.std()*D**.5 if x.std()>0 else 0.,dd=(1-e/pk).max(),vol=r.std()*D**.5)
def expo(P,tr): T=len(P["C"]); return np.mean([sum(x-e for e,x in t)/T for t in tr])
def hold(P,i=0,cost=5e-4): return sleeve(P["O"][:,i],P["C"][:,i],[(0,len(P["C"]))],P["rf"],cost)
def rand_trades(g,T,holds):
    """uniform non-overlapping placement with >=1 flat day between trades"""
    h=g.permutation(holds); k=len(h); free=T-h.sum()-k
    if free<0: raise ValueError("too dense")
    cuts=np.sort(g.integers(0,free+1,k)); s=cuts+np.r_[0,np.cumsum(h[:-1]+1)]
    return [(int(a),int(a+b)) for a,b in zip(s,h)]
def fast_total(P,tr,cost=5e-4,alpha=0.):
    lo=P.setdefault("lo",np.log(P["O"])); lc=np.log(P["C"][-1]); crf=P.setdefault("crf",np.r_[0,np.cumsum(np.log1p(P["rf"]))]); T=len(P["C"]); out=[]
    for i,t in enumerate(tr):
        if not t: out.append(np.exp(crf[-1])); continue
        a=np.array(t); e,x=a[:,0],a[:,1]; op=x>=T; xx=np.minimum(x,T-1)
        g=np.where(op,lc[i],lo[xx,i])-lo[e,i]+np.log1p(-cost)*(2-op)+alpha
        held=(crf[np.minimum(x,T)]-crf[e]).sum(); out.append(np.exp(g.sum()+crf[-1]-held))
    return np.mean(out)-1
def null(P,tr,n,seed,cost=5e-4):
    g=np.random.default_rng(seed); T=len(P["C"]); H=[np.array([x-e for e,x in t]) for t in tr]
    return np.array([fast_total(P,[rand_trades(g,T,h) if len(h) else [] for h in H],cost) for _ in range(n)])
def rsi2(P,lo=10,maxh=10,sma=200,up=5):
    ix,O,C,m=P["full"]; off=np.argmax(m); T=m.sum(); out=[]
    for i in range(C.shape[1]):
        c=pd.Series(C[:,i]); d=c.diff(); u=d.clip(lower=0).ewm(alpha=.5,adjust=False).mean(); v=(-d.clip(upper=0)).ewm(alpha=.5,adjust=False).mean()
        rsi=(100-100/(1+u/v)).to_numpy(); ent=(rsi<lo)&(c>c.rolling(sma).mean()).to_numpy(); ex=(c>c.rolling(up).mean()).to_numpy()
        t=[];e=None
        for k in range(off-1,off+T-1):
            if e is None:
                if ent[k]: e=k+1
            elif k>=e and (ex[k] or k-e+1>=maxh): t.append((e-off,k+1-off)); e=None
        if e is not None: t.append((e-off,T))
        out.append(t)
    return out
def bars(P,tr,seed=1,n=1000,trials=1,alpha=0.,nul=None,cost=5e-4):
    r=port(P,tr,cost,alpha); m=met(r,P["rf"]); bh=hold(P); b=met(bh,P["rf"]); w=expo(P,tr)
    em=met(w*bh+(1-w)*P["rf"],P["rf"]); N=null(P,tr,n,seed,cost) if nul is None else nul
    ft=m["tot"]; pct=(N<ft).mean()
    v=dict(bh_sharpe=m["sharpe"]>=b["sharpe"],bh_cagr=m["cagr"]>=b["cagr"],expo=ft>em["tot"],null=pct>=1-.05/trials,dd=m["dd"]<=b["dd"])
    return m,b,em,w,pct,v
