import json, os, sys, subprocess, shutil
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, r'C:\Users\nearl\.codebuddy\skills\video-split-selection\scripts')
import db
from pipeline_lib import find_ffmpeg
sid=int(sys.argv[1]); video=sys.argv[2]
outdir=sys.argv[3] if len(sys.argv)>3 else os.path.join(os.path.dirname(os.path.abspath(__file__)),'..','data','src_'+str(sid))
os.makedirs(outdir,exist_ok=True)
PY=sys.executable
SK=r'C:\Users\nearl\.codebuddy\skills\video-split-selection\scripts'
exe=find_ffmpeg()
def stage(n,a): return [PY,os.path.join(SK,n)]+a
log=open(os.path.join(outdir,'scan.log'),'w',encoding='utf-8')
try:
    # stage 0: GPU proxy 720p (persist, reuse if exists)
    proxy=os.path.join(outdir,'proxy_720p.mp4')
    if not (os.path.exists(proxy) and os.path.getsize(proxy)>100000):
        # 优先复用片库检查顺带生成的代理（省一次全片解码+编码）
        try:
            from libcheck import check_dir
            cp=os.path.join(check_dir(video),'proxy_720p.mp4')
            if os.path.exists(cp) and os.path.getsize(cp)>100000:
                db.set_source(sid,progress='复用片库检查生成的 720p 代理...')
                log.write('proxy from libcheck: '+cp+'\n'); log.flush()
                shutil.copyfile(cp,proxy)
        except Exception as e:
            log.write('proxy reuse failed: %s\n'%e); log.flush()
    if os.path.exists(proxy) and os.path.getsize(proxy)>100000:
        db.set_source(sid,progress='复用已有 720p 代理')
        log.write('proxy reused: '+proxy+'\n'); log.flush()
    else:
        db.set_source(sid,status='proxy',progress='GPU 生成 720p 代理...')
        log.write('proxy gen (nvenc+cuvid): '+proxy+'\n'); log.flush()
        subprocess.run([exe,'-y','-hwaccel','cuda','-hwaccel_output_format','cuda','-i',video,
            '-vf','scale_cuda=1280:-2','-c:v','h264_nvenc','-preset','p4','-cq','25','-c:a','aac',proxy],
            stdout=log,stderr=subprocess.STDOUT)
        if not os.path.exists(proxy) or os.path.getsize(proxy)<100000:
            log.write('GPU proxy failed, fallback CPU\n'); log.flush()
            subprocess.run([exe,'-y','-i',video,'-vf','scale=1280:-2','-c:v','libx264','-crf','23','-preset','fast','-c:a','aac',proxy],stdout=log,stderr=subprocess.STDOUT)
    db.set_source(sid,proxy_path=proxy)
    # stage 1-3: analyze on PROXY
    db.set_source(sid,status='scanning',progress='TransNetV2 切点检测 (吃720p代理)...')
    subprocess.run(stage('scan_transnet.py',[proxy,outdir]),stdout=log,stderr=subprocess.STDOUT)
    db.set_source(sid,progress='YOLO 人物跟踪 (吃720p代理)...')
    subprocess.run(stage('scan_persons.py',[proxy,outdir]),stdout=log,stderr=subprocess.STDOUT)
    db.set_source(sid,progress='聚合打分...')
    subprocess.run(stage('score_segments.py',[outdir]),stdout=log,stderr=subprocess.STDOUT)
    sp=os.path.join(outdir,'scored_segments.json')
    segs=json.load(open(sp,encoding='utf-8')) if os.path.exists(sp) else []
    db.replace_segments(sid,segs)
    db.set_source(sid,status='ready',progress='完成：'+str(len(segs))+' 段')
except Exception as e:
    db.set_source(sid,status='error',progress=str(e)[:200])
log.close()
print('runner done',sid)
