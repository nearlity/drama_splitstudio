import json, os, subprocess, threading, time, re, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from pipeline_lib import find_ffmpeg
import numpy as np
from ultralytics import YOLO
import torch
base=sys.argv[2] if len(sys.argv)>2 else '.'
vid=sys.argv[1]
if not torch.cuda.is_available():
    print('FATAL: GPU 不可用（CUDA 未启用），本流程强制要求 GPU，不回退 CPU'); sys.exit(3)
model=YOLO('yolov8n.pt')
cmd=[find_ffmpeg(),
 '-i',vid,'-an','-t','1800','-vf','scale=480:-2,showinfo','-f','rawvideo','-pix_fmt','bgr24','-']
proc=subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
pts=[]
def er():
    for line in iter(proc.stderr.readline,b''):
        m=re.search(rb'pts_time:([\d.]+)',line)
        if m: pts.append(float(m.group(1)))
th=threading.Thread(target=er,daemon=True); th.start()
fw,fh=480,270
fsize=fw*fh*3
per_frame={}; cuts=[]
prev_hist=None; prev_ts=0.0; gmax=0.0
i=0; t0=time.time()
while True:
    buf=proc.stdout.read(fsize)
    if len(buf)<fsize: break
    ts=pts[i] if i<len(pts) else i/23.98
    i+=1
    arr=np.frombuffer(buf,dtype=np.uint8).reshape(fh,fw,3)
    gl=float(np.mean(arr))/255.0
    # scene score (luma hist diff)
    small=arr[::8,::8,0]
    hist=np.histogram(small,bins=32,range=(0,255))[0].astype(np.float32)
    hist/=hist.sum()+1e-6
    score=0.0
    if prev_hist is not None:
        score=float(np.abs(hist-prev_hist).sum())
        gmax=max(gmax,score)
        if score>0.12 and ts-prev_ts>0.5: cuts.append([round(ts,2),round(score,3)])
        prev_ts=ts
    prev_hist=hist
    # YOLO track every 2nd frame (ids for distinct-person count)
    if i%2==0:
        r=model.track(arr,persist=True,verbose=False,classes=[0],conf=0.35,imgsz=480,device=0,tracker='bytetrack.yaml')[0]
        ids=[];boxes=[]
        if r.boxes is not None and r.boxes.id is not None:
            for bx,bid in zip(r.boxes,r.boxes.id):
                x1,y1,x2,y2=[float(v) for v in bx.xyxy[0].tolist()]
                if (x2-x1)*(y2-y1)<400: continue
                ids.append(int(bid))
                x1i,y1i,x2i,y2i=int(x1),int(y1),int(x2),int(y2)
                g2=arr[y1i:y2i,x1i:x2i].mean(axis=2)/255.0
                pl=float(g2.mean());pc=float(g2.std());con=float(abs(pl-gl))
                area=float((x2-x1)*(y2-y1)/(fw*fh))
                sc=min(pl/0.35,1.0)*0.35+min(pc/0.18,1.0)*0.3+min(con/0.12,1.0)*0.2+min(area/0.05,1.0)*0.15
                boxes.append({'v':round(sc,3),'a':round(area,4),'id':int(bid)})
        bgl=arr.mean(axis=2)/255.0
        # color signature for scene clustering: 3 rows x 8 bins of luma
        rows=[]
        for rr in range(3):
            band=arr[rr*fh//3:(rr+1)*fh//3].mean(axis=2)/255.0
            rows+=list(np.histogram(band,bins=8,range=(0,1))[0]/ (fh//3*fw) )
        ent={'n':len(boxes),'ids':ids[:8],'gl':round(gl,3),'edge':round(float(np.abs(np.diff(bgl,axis=1)).mean()),4),
             'hist':[round(float(x),3) for x in rows]}
        if boxes:
            ent['v']=max(b['v'] for b in boxes)
            ent['area']=max(b['a'] for b in boxes)
        per_frame[round(ts,2)]=ent
    if i%500==0: print('frame',i,'ts',round(ts,1),'cuts',len(cuts),'elapsed',round(time.time()-t0,0),flush=True)
proc.wait(); time.sleep(0.5)
print('scan v5 done:',i,'frames,',len(cuts),'cuts,',len(per_frame),'yolo entries in',round(time.time()-t0,0),'s')
# 注意：不再覆盖 scene_cuts_full.json（切点以 scan_transnet 的神经检测结果为准，
# 本脚本的直方图 cuts 存在去重时序 bug：prev_ts 每帧刷新导致恒为 0 切点）
json.dump(per_frame,open(os.path.join(base,'frame_stats.json'),'w'))
print('saved')
