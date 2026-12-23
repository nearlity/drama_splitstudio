# 后台切片执行器：python cut_runner.py <sid>
# 进度写 data/src_<sid>/cut.json，被 /api/cut/stop 用 taskkill /T 终止后不会留下孤儿 ffmpeg
import json, os, sys, subprocess, datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, r'C:\Users\nearl\.codebuddy\skills\video-split-selection\scripts')
import db
from pipeline_lib import find_ffmpeg, gpu_err

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, '..', 'data')
sid = int(sys.argv[1])
sdir = os.path.join(DATA, 'src_%d' % sid)
cj = os.path.join(sdir, 'cut.json')


def state(**kw):
    st = {}
    if os.path.exists(cj):
        try:
            st = json.load(open(cj, encoding='utf-8'))
        except Exception:
            st = {}
    st.update(kw)
    st['ts'] = datetime.datetime.now().isoformat(timespec='seconds')
    json.dump(st, open(cj, 'w', encoding='utf-8'), ensure_ascii=False)


try:
    s = db.get_source(sid)
    if not s:
        state(running=False, finished=True, error='source not found')
        sys.exit(0)
    segs = [x for x in db.get_segments(sid) if x['accepted']]
    if not segs:
        state(running=False, finished=True, error='no accepted segments')
        sys.exit(0)
    cfg = json.load(open(os.path.join(ROOT, '..', 'config.json'), encoding='utf-8-sig'))
    # 分片产物物理隔离：落到所属片库的文件夹；未关联片库则回退 out_dir
    libs = db.list_source_libs(sid)
    lid = libs[0]['id'] if libs else None
    if lid:
        outdir = os.path.join(DATA, 'libraries', 'lib_%d' % lid)
    else:
        outdir = cfg.get('out_dir')
    os.makedirs(outdir, exist_ok=True)
    exe = find_ffmpeg()
    gerr = gpu_err(exe)
    if gerr:
        state(running=False, finished=True, error='GPU 环境不可用：%s（导出强制要求 GPU，不回退 CPU）'%gerr)
        print('cut aborted: %s' % gerr, flush=True)
        sys.exit(0)
    results = []
    state(running=True, finished=False, stopped=False, done=0, total=len(segs), overall=0.0,
          msg='开始导出', lib_id=lid, outdir=outdir)
    print('cut start sid=%d segs=%d outdir=%s lib=%s' % (sid, len(segs), outdir, lid), flush=True)
    for i, sg in enumerate(segs):
        tag = 'Case%07d' % (db.max_clip_index() + 1)
        fp = os.path.join(outdir, tag + '.mp4')
        state(cur=tag, msg='切片 %s（%.1fs–%.1fs）' % (tag, sg['start'], sg['end']),
              done=i, overall=round(i / len(segs) * 100, 1))
        r = subprocess.run([exe, '-y', '-nostdin', '-hwaccel', 'cuda', '-ss', '%.3f' % sg['start'], '-i', s['path'],
                            '-t', '%.3f' % sg['dur'], '-c:v', 'h264_nvenc', '-preset', 'p5', '-cq', '19',
                            '-c:a', 'aac', fp],
                           capture_output=True, text=True, encoding='utf-8', errors='ignore')
        results.append({'case': tag, 'file': fp, 'rc': r.returncode})
        if r.returncode == 0 and lid:
            try:
                db.add_clip(lid, sid, fp, tag, sg['start'], sg['end'], sg['dur'], os.path.getsize(fp))
            except Exception as ce:
                print('add_clip failed: %s' % ce, flush=True)
        print('CMD rc=%d %s' % (r.returncode, tag), flush=True)
        state(done=i + 1, overall=round((i + 1) / len(segs) * 100, 1))
    ok = sum(1 for x in results if x['rc'] == 0)
    state(running=False, finished=True, stopped=False, msg='完成：%d/%d 条成功' % (ok, len(segs)),
          results=results, outdir=outdir)
    print('cut done ok=%d/%d' % (ok, len(segs)), flush=True)
except Exception as e:
    import traceback
    traceback.print_exc()
    state(running=False, finished=True, error=str(e)[:300])
