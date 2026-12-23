import json, os, sys, subprocess, shutil
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import db
from pipeline_lib import find_ffmpeg, gpu_err

_here=os.path.join(os.path.dirname(os.path.abspath(__file__)),'scripts')
SK=_here if os.path.isdir(_here) else r'C:\Users\nearl\.codebuddy\skills\video-split-selection\scripts'

def main():
    sid=int(sys.argv[1]); video=sys.argv[2]
    outdir=sys.argv[3] if len(sys.argv)>3 else os.path.join(os.path.dirname(os.path.abspath(__file__)),'..','data','src_'+str(sid))
    os.makedirs(outdir,exist_ok=True)
    PY=sys.executable
    exe=find_ffmpeg()
    def stage(n,a): return [PY,os.path.join(SK,n)]+a
    log=open(os.path.join(outdir,'scan.log'),'w',encoding='utf-8')
    log.write('runner=%s\nSK=%s\n'%(os.path.abspath(__file__),SK)); log.flush()
    # GPU 预检：分片全流程必须 GPU，不可用直接报错（不回退 CPU）
    gerr=gpu_err(exe)
    if gerr:
        log.write('GPU PRECHECK FAILED: %s\n'%gerr); log.flush()
        db.set_source(sid,status='error',progress='GPU 环境不可用：%s'%gerr)
        return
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
                log.write('NVENC proxy FAILED (GPU required, no CPU fallback)\n'); log.flush()
                db.set_source(sid,status='error',progress='GPU 环境不可用：NVENC 代理转码失败（见 scan.log）')
                log.close(); print('runner done',sid); return
        db.set_source(sid,proxy_path=proxy)
        # stage 1-3: analyze on PROXY（任一阶段失败则标 error，不再误标 ready）
        db.set_source(sid,status='scanning',progress='TransNetV2 切点检测 (吃720p代理)...')
        r1=subprocess.run(stage('scan_transnet.py',[proxy,outdir]),stdout=log,stderr=subprocess.STDOUT)
        if r1.returncode!=0:
            log.write('scan_transnet FAILED rc=%d\n'%r1.returncode); log.flush()
            db.set_source(sid,status='error',progress='TransNetV2 切点检测失败（见 scan.log）')
            return
        db.set_source(sid,progress='YOLO 人物跟踪 (吃720p代理)...')
        r2=subprocess.run(stage('scan_persons.py',[proxy,outdir]),stdout=log,stderr=subprocess.STDOUT)
        if r2.returncode!=0:
            log.write('scan_persons FAILED rc=%d\n'%r2.returncode); log.flush()
            db.set_source(sid,status='error',progress='YOLO 人物跟踪失败（见 scan.log）')
            return
        db.set_source(sid,progress='聚合打分...')
        r3=subprocess.run(stage('score_segments.py',[outdir]),stdout=log,stderr=subprocess.STDOUT)
        sp=os.path.join(outdir,'scored_segments.json')
        if r3.returncode!=0 or not os.path.exists(sp):
            log.write('score_segments FAILED rc=%d\n'%r3.returncode); log.flush()
            db.set_source(sid,status='error',progress='聚合打分失败（见 scan.log）')
            return
        segs=json.load(open(sp,encoding='utf-8'))
        db.replace_segments(sid,segs)
        db.set_source(sid,status='ready',progress='完成：'+str(len(segs))+' 段')
    except Exception as e:
        db.set_source(sid,status='error',progress=str(e)[:200])
    log.close()
    print('runner done',sid)

if __name__=='__main__':
    main()
