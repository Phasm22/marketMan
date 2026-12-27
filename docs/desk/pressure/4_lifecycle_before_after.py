"""End-to-end lifecycle: spec v1 vs proposed v2, on strategies with known edge. IS 2008-15, holdout 2016-19, forward windows in 2020-21."""
import sys, pathlib; sys.path.insert(0, str(pathlib.Path(__file__).parent))
from core import *
g=np.random.default_rng(11)
def parked(P,tr,bo,bc,cost=5e-4,alpha=0.):
    """idle money sits in the benchmark instead of cash"""
    T=len(bc); pb=np.r_[bo[0],bc[:-1]]; br=bc/pb-1; eq=[]
    for i,t in enumerate(tr):
        o,c=P["O"][:,i],P["C"][:,i]; pc=np.r_[o[0],c[:-1]]; r=br.copy()
        for e,x in t:
            h=x-e; r[e]=(bo[e]/pb[e])*(1-cost)**2*c[e]/o[e]-1
            if x>e+1: r[e+1:x]=c[e+1:x]/pc[e+1:x]-1
            r[e:x]+=alpha/h
            if x<T: r[x]=o[x]/pc[x]*(1-cost)**2*bc[x]/bo[x]-1
        eq.append(np.cumprod(1+r))
    q=np.mean(eq,0); return np.r_[q[0]-1,q[1:]/q[:-1]-1]
def setup(u,a,b): 
    P=panel(["SPY"]+u,a,b); return P,dict(O=P["O"][:,1:],C=P["C"][:,1:],rf=P["rf"])
def sub(P,s,L): return dict(O=P["O"][s:s+L],C=P["C"][s:s+L],rf=P["rf"][s:s+L])
def trades(T,ns,rate=8.4): return [rand_trades(g,T,np.full(g.poisson(rate*T/D),4)) for _ in range(ns)]
def tstat(Q,tr,al,base):  # mean trade excess over the same-window random-entry mean, bps
    x=[]
    for i,t in enumerate(tr):
        for e,z in t: x.append((Q["O"][z,i] if z<len(Q["C"]) else Q["C"][-1,i])/Q["O"][e,i]-1-base[i]+al)
    return np.array(x)
def base(Q): return [np.mean(Q["O"][5:,i]/Q["O"][1:-4,i]-1) for i in range(Q["O"].shape[1])]
def run(name,u,R=400,budget=10):
    (A,a),(B,b),(F,f)=[setup(u,*w) for w in(("2008-01-01","2015-12-31"),("2016-01-01","2019-12-31"),("2020-01-01","2021-12-31"))]
    ns=len(u); L=60; res=[]
    ba,bb=base(a),base(b)
    for al in(0,10,20,40,80):
        v1=v2s=v2=0; st=dict(is1=0,ho1=0,fw1=0,is2=0,ho2=0)
        for _ in range(R):
            x=al/1e4; ta,tb=trades(len(a["C"]),ns),trades(len(b["C"]),ns); s=int(g.integers(1,len(f["C"])-L)); w,W=sub(f,s,L),sub(F,s,L); tw=trades(L,ns)
            def v1bars(Q,PP,t,n):
                r=port(Q,t,alpha=x);m=met(r,Q["rf"]);bh=hold(PP);bm=met(bh,Q["rf"]);wt=expo(Q,t);em=met(wt*bh+(1-wt)*Q["rf"],Q["rf"]);N=null(Q,t,n,int(g.integers(1e9)))
                p=(N<m["tot"]).mean();return m,p,(m["sharpe"]>=bm["sharpe"] and m["cagr"]>=bm["cagr"] and m["tot"]>em["tot"] and m["dd"]<=bm["dd"])
            ma,pa,oa=v1bars(a,A,ta,300); mb,pb,ob=v1bars(b,B,tb,300); mw,pw,ow=v1bars(w,W,tw,200)
            g1=oa and pa>=.95; g2=ob and pb>=.95 and mb["sharpe"]>=.5*ma["sharpe"]; g3=ow and pw>=.95
            v1+=g1 and g2 and g3; st["is1"]+=g1;st["ho1"]+=g2;st["fw1"]+=g3
            # v2: IS null at .05/budget; holdout null 95%; forward = not broken (one-sided 5% vs own IS distribution); worth-it on holdout, idle parked in benchmark
            q1=pa>=1-.05/budget if budget<=15 else None; q2=pb>=.95
            xa=tstat(a,ta,x,ba); xw=tstat(w,tw,x,base(w)); q3=len(xw)==0 or xw.mean()>=xa.mean()-1.645*xa.std()/len(xw)**.5
            pk=met(parked(b,tb,B["O"][:,0],B["C"][:,0],alpha=x),b["rf"]); bm=met(hold(B),b["rf"]); worth=pk["sharpe"]>=bm["sharpe"] and pk["cagr"]>=bm["cagr"] and pk["dd"]<=1.1*bm["dd"]
            sk=q1 and q2 and q3; v2s+=sk; v2+=sk and worth; st["is2"]+=q1; st["ho2"]+=q2
        print(f"{name} edge {al:>2}bp  v1 pass {v1/R:.3f}  v2 edge {v2s/R:.3f}  v2 beats-index {v2/R:.3f} ",{k:round(v/R,2) for k,v in st.items()},flush=True)
run("SPY+QQQ     ",["SPY","QQQ"]); run("9 ETFs      ",["QQQ","IWM","TLT","GLD","EFA","XLE","XLF","XLK","SPY"])
