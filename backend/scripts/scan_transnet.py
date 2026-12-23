import json, os, subprocess, threading, time, re, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from pipeline_lib import find_ffmpeg
import numpy as np
import torch
from transnetv2_pytorch.transnetv2_pytorch import TransNetV2
base=sys.argv[2] if len(sys.argv)>2 else '.'
vid=sys.argv[1]
model=TransNetV2().eval()
if not torch.cuda.is_available():
    print('FATAL: GPU 不可用（CUDA 未启用），本流程强制要求 GPU，不回退 CPU'); sys.exit(3)
model=model.cuda()
cmd=[find_ffmpeg(),
 '-i',vid,'-an','-vf','scale=48:27,showinfo','-f','rawvideo','-pix_fmt','rgb24','-']
proc=subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
pts=[]
def er():
    for line in iter(proc.stderr.readline,b''):
        m=re.search(rb'pts_time:([\d.]+)',line)
        if m: pts.append(float(m.group(1)))
th=threading.Thread(target=er,daemon=True); th.start()
fw,fh=48,27
fsize=fw*fh*3
frames=[]; ts=[]
i=0; t0=time.time()
while True:
    buf=proc.stdout.read(fsize)
    if len(buf)<fsize: break
    ts.append(pts[i] if i<len(pts) else i/23.98)
    frames.append(np.frombuffer(buf,dtype=np.uint8).reshape(fh,fw,3))
    i+=1
    if i%5000==0: print('decode',i,'ts',round(ts[-1],1),'elapsed',round(time.time()-t0,0),flush=True)
proc.wait(); time.sleep(0.5)
print('decoded:',i,'frames in',round(time.time()-t0,0),'s')
arr=np.stack(frames)
del frames
probs_single=[]; probs_all=[]
with torch.no_grad():
    step=200
    for s in range(0,len(arr),step):
        chunk=arr[s:s+step]
        t=torch.from_numpy(chunk).unsqueeze(0)
        if torch.cuda.is_available(): t=t.cuda()
        single,allp=model(t)
        pr=torch.sigmoid(single.squeeze()).cpu().numpy()
        probs_single+=list(np.atleast_1d(pr))
        if (s//step)%5==0: print('infer',s,'/',len(arr),'elapsed',round(time.time()-t0,0),flush=True)
print('inference done:',len(probs_single),'probs in',round(time.time()-t0,0),'s')
# cuts: prob>0.5 with 0.5s dedupe
cuts=[]; last=-1
for idx,p in enumerate(probs_single):
    if p>0.5 and ts[idx]-last>0.5:
        cuts.append([round(ts[idx],2),round(float(p),3)]); last=ts[idx]
print('TransNetV2 cuts:',len(cuts),'in 30min')
json.dump(cuts,open(os.path.join(base,'scene_cuts_full.json'),'w'))
json.dump({'probs':{str(round(ts[k],2)):round(float(p),4) for k,p in enumerate(probs_single) if p>0.1}},open(os.path.join(base,'transnet_probs.json'),'w'))
print('saved scene_cuts_full.json + transnet_probs.json')
