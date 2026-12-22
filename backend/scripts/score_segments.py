import json, os, sys
import numpy as np
base=sys.argv[1] if len(sys.argv)>1 else '.'
cuts=json.load(open(os.path.join(base,'scene_cuts_full.json')))
fs=json.load(open(os.path.join(base,'frame_stats.json')))
frames=sorted((float(k),v) for k,v in fs.items())
dur=frames[-1][0]+2.0
bounds=[t for t,_ in cuts]+[dur]
shots=[]; prev=0.0
for t in bounds:
    shots.append((prev,t)); prev=t
segs=[]; i=0
while i<len(shots):
    j=i; t0=shots[i][0]; best=None
    while j<len(shots) and shots[j][1]-t0<=25.0:
        L=shots[j][1]-t0; nsh=j-i+1
        if L>=15.0:
            sc=(3.0 if 15<=L<=25 else 0)+0.3*nsh
            best=(j,sc,L,nsh)
        j+=1
    if best:
        jj,sc,L,nsh=best
        segs.append((t0,shots[jj][1],nsh)); i=jj+1
    else:
        j2=i
        while j2<len(shots) and shots[j2][1]-t0<15.0: j2+=1
        if j2>i:
            endt=shots[j2][1] if j2<len(shots) else dur
            segs.append((t0,endt,j2-i+1))
        i=j2+1
# trim tiny tail shots (<3s): segment ends at previous cut
fixed=[]
for (a,b,nsh) in segs:
    inseg=[(s0,s1) for s0,s1 in shots if s0>=a-0.01 and s1<=b+0.01]
    if len(inseg)>=2 and (inseg[-1][1]-inseg[-1][0])<3.0:
        b=inseg[-1][0]; nsh=max(1,nsh-1)
    if b-a>=10.0: fixed.append((a,b,nsh))
segs=fixed
print('shots:',len(shots),'segments:',len(segs))
out=[]
for si,(a,b,nsh) in enumerate(segs):
    fr=[v for k,v in frames if a<=k<b]
    if not fr: continue
    ns=[x['n'] for x in fr]
    pres=len([n for n in ns if n>0])/len(ns)
    mp=max(ns)
    ids=set()
    for x in fr: ids.update(x.get('ids',[]))
    nppeople=len(ids) if ids else mp
    vs=[x['v'] for x in fr if x['n']>0]
    V=float(np.mean(vs)) if vs else 0.0
    B=min(float(np.mean([x['edge'] for x in fr]))/0.10,1.0)
    scenes=1+sum(1 for t,s in cuts if a<=t<b and s>2.0)
    act_edge=float(np.mean([x['edge'] for x in fr]))
    mots=[]; prevh=None
    for x in fr:
        hh2=np.array(x.get('hist',[0]*24),dtype=np.float32)
        if prevh is not None: mots.append(float(np.abs(hh2-prevh).sum()))
        prevh=hh2
    mot=float(np.mean(mots)) if mots else 0.0
    ar_std=float(np.std([x.get('area',0) for x in fr if x['n']>0])) if any(x['n']>0 for x in fr) else 0.0
    areas=[x.get('area',0) for x in fr]
    act=0.15 if pres<0.3 else (0.3 if np.std(areas)<0.01 else (0.5 if np.std(areas)<0.03 else 0.7))
    S=min(scenes/4.0,1.0)
    C=0.7 if (nsh>=3 and B>0.5) else (0.35 if nsh>=2 else 0.15)
    P=0.8 if mp>=3 else (0.5 if mp==2 else 0.25)
    D=round(100*(0.25*(1-V)+0.20*act+0.13*C+0.08*P+0.15*B+0.10*0.3+0.10*S),1)
    flags=[]
    if nsh<2 and nppeople<=1: flags.append('EXCLUDE:单人单镜')
    if mot>0.12: flags.append('EXCLUDE:高速运动段(追逐/动作)')
    elif pres<0.6: flags.append('EXCLUDE:空镜占比高('+str(round((1-pres)*100))+'%)')
    if V<0.3 and mp>0: flags.append('WARN:人物清晰度低')
    if scenes>=3: flags.append('WARN:跨多场景')
    R=0 if any(f.startswith('EXCLUDE') for f in flags) else round(100-D,1)
    out.append({'idx':si,'start':round(a,1),'end':round(b,1),'dur':round(b-a,1),'shots':nsh,
        'max_persons':mp,'distinct_persons':nppeople,'presence':round(pres,2),'scenes':scenes,
        'V':round(V,3),'B':round(B,2),'D':D,'R':R,'flags':flags})
out.sort(key=lambda x:-x['R'])
json.dump(out,open(os.path.join(base,'scored_segments.json'),'w'),ensure_ascii=False,indent=1)
exc=len([x for x in out if x['R']==0])
print('scored:',len(out),'| excluded:',exc,'| accepted:',len(out)-exc)
for x in out[:10]:
    print(' #'+str(x['idx']+1),x['start'],'-',x['end'],x['dur'],'s | 镜',x['shots'],'| 同帧人',x['max_persons'],'| 出场人',x['distinct_persons'],'| 场景',x['scenes'],'| V',x['V'],'| R',x['R'],x['flags'])
