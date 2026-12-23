# 片库检查（精简版）：只做片头元数据检查 + 抽样帧人工复核
# 保留项：封装 / 画幅(横屏) / 分辨率(短边≥1080) / 帧率(≥24fps) / 视频编码 / 字幕流 / 硬字幕人工确认
# 全部走片头信息（ffprobe 一次调用），不做全片解码/count_frames/VFR/黑边/码率/音轨检测
import sys, os, re, json, time, shutil, subprocess, hashlib, datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import db
from pipeline_lib import find_ffmpeg, gpu_err

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, '..', 'data')
FPS_FLOOR = 24.0
SAMPLE_FRAMES = 6


def cfg():
    try:
        return json.load(open(os.path.join(ROOT, '..', 'config.json'), encoding='utf-8-sig'))
    except Exception:
        return {}


def safe_name(path):
    key = os.path.normpath(path).lower()
    h = hashlib.sha1(key.encode('utf-8')).hexdigest()[:10]
    base = os.path.splitext(os.path.basename(path))[0]
    base = re.sub(r'[^\w\u4e00-\u9fff\-]+', '_', base)[:60]
    return (base or 'video') + '_' + h


def check_dir(path):
    return os.path.join(DATA, 'libcheck', safe_name(path))


def find_ffprobe():
    manual = cfg().get('ffprobe_path')
    if manual and os.path.exists(manual):
        return manual
    w = shutil.which('ffprobe')
    if w:
        return w
    try:
        ff = find_ffmpeg()
    except Exception:
        ff = 'ffmpeg'
    for root in (os.path.dirname(ff), os.path.dirname(os.path.dirname(ff))):
        if root and os.path.isdir(root):
            for f in sorted(os.listdir(root)):
                if os.path.splitext(f)[0].lower() == 'ffprobe':
                    return os.path.join(root, f)
    return None


def rat(s):
    try:
        s = str(s)
        if '/' not in s:
            return None
        n, d = s.split('/')
        n, d = int(n), int(d)
        return n / d if d else None
    except Exception:
        return None


def run(args):
    return subprocess.run(args, capture_output=True, text=True, encoding='utf-8', errors='ignore')


def main():
    vid = os.path.abspath(sys.argv[1])
    ckd = check_dir(vid)
    frames = os.path.join(ckd, 'frames')
    os.makedirs(frames, exist_ok=True)
    progf = os.path.join(ckd, 'progress.txt')
    open(progf, 'w', encoding='utf-8').close()
    progjf = os.path.join(ckd, 'progress.json')
    STATE = {'stage': 1, 'stages': 3, 'frac': 0.0, 'ind': False, 'msg': '启动', 't0': time.time(),
             'ts': datetime.datetime.now().isoformat(timespec='seconds')}

    def prog(m, stage=None, frac=None, ind=None):
        print(m, flush=True)
        with open(progf, 'a', encoding='utf-8') as f:
            f.write(m + '\n')
        STATE['msg'] = m
        STATE['ts'] = datetime.datetime.now().isoformat(timespec='seconds')
        if stage is not None:
            STATE['stage'] = stage
        if frac is not None:
            STATE['frac'] = max(0.0, min(frac, 1.0))
            STATE['ind'] = False
        if ind is not None:
            STATE['ind'] = ind
        st = dict(STATE)
        st['elapsed'] = round(time.time() - STATE['t0'], 1)
        st['overall'] = round(((STATE['stage'] - 1 + (0 if STATE['ind'] else STATE['frac'])) / STATE['stages']) * 100, 1)
        try:
            json.dump(st, open(progjf, 'w', encoding='utf-8'))
        except Exception:
            pass

    try:
        name = os.path.basename(vid)
        if not os.path.exists(vid):
            db.set_check(vid, name, 'error', ckd, '{"error":"file not found"}')
            prog('文件不存在，检查终止')
            return
        ffmpeg = find_ffmpeg()
        ffprobe = find_ffprobe()
        # GPU 预检：检片抽样帧解码强制走 GPU，不可用直接报错
        gerr = gpu_err(ffmpeg)
        if gerr:
            db.set_check(vid, name, 'error', ckd, json.dumps({'error': 'GPU 环境不可用：' + gerr}, ensure_ascii=False))
            prog('GPU 环境不可用，检查终止：%s' % gerr)
            return
        prog('[1/3] 读取片头元数据 (ffprobe)...', stage=1, frac=0.1)
        rep = {'path': vid, 'name': name, 'checked_at': datetime.datetime.now().isoformat(timespec='seconds'),
               'methods': {'ffmpeg': ffmpeg, 'ffprobe': ffprobe or ''}, 'cmds': [], 'samples': [], 'human_review': []}
        tech = {}
        st_au = None
        meta_ok = False
        if ffprobe:
            r = run([ffprobe, '-v', 'error', '-show_streams', '-show_format', '-of', 'json', vid])
            rep['cmds'].append({'cmd': 'ffprobe -v error -show_streams -show_format -of json', 'rc': r.returncode})
            open(os.path.join(ckd, 'ffprobe_raw.json'), 'w', encoding='utf-8').write(r.stdout or '')
            try:
                meta = json.loads(r.stdout)
                st_v = next((s for s in meta.get('streams', []) if s.get('codec_type') == 'video'), None)
                st_au = next((s for s in meta.get('streams', []) if s.get('codec_type') == 'audio'), None)
                fmt = meta.get('format', {})
                tech['subtitles'] = [s.get('codec_name') or '?' for s in meta.get('streams', []) if s.get('codec_type') == 'subtitle']
                meta_ok = st_v is not None
            except Exception:
                st_v = None
                fmt = {}
        if not meta_ok:
            # 降级：ffmpeg -i 解析（证据降级为待确认口径）
            prog('   ffprobe 缺失/失败，降级 ffmpeg -i 解析')
            r = run([ffmpeg, '-i', vid])
            rep['cmds'].append({'cmd': 'ffmpeg -i (降级元数据)', 'rc': r.returncode})
            err = r.stderr or ''
            fm = re.search(r'Duration:\s*(\d+):(\d+):([\d.]+)', err)
            fmt = {'duration': int(fm.group(1)) * 3600 + int(fm.group(2)) * 60 + float(fm.group(3))} if fm else {}
            cm = re.search(r"Input #0,\s*([\w ,]+?),\s*from", err)
            if cm:
                fmt['format_name'] = cm.group(1)
            try:
                fmt.setdefault('size', os.path.getsize(vid))
            except OSError:
                pass
            sm = re.search(r'(\d{3,5})x(\d{3,5})', err)
            fpsm = re.search(r'([\d.]+) fps', err)
            st_v = {'width': int(sm.group(1)) if sm else 0, 'height': int(sm.group(2)) if sm else 0,
                    'codec_name': (re.search(r'Video:\s*(\w+)', err).group(1) if re.search(r'Video:', err) else '?'),
                    'r_frame_rate': (fpsm.group(1) + '/1') if fpsm else None, 'avg_frame_rate': None,
                    'bit_rate': None, 'profile': None}
            tech['subtitles'] = re.findall(r'Subtitle:\s*(\w+)', err)
        if st_v:
            tech['w'] = int(st_v.get('width') or 0)
            tech['h'] = int(st_v.get('height') or 0)
            tech['codec'] = st_v.get('codec_name')
            tech['profile'] = st_v.get('profile')
            tech['r_fps'] = st_v.get('r_frame_rate')
            tech['r_fps_v'] = rat(st_v.get('r_frame_rate'))
            if tech['r_fps_v'] is None:
                tech['r_fps_v'] = rat(st_v.get('avg_frame_rate'))
            tech['fps_rational'] = ('/' in str(st_v.get('r_frame_rate') or ''))
        if fmt:
            tech['container'] = fmt.get('format_name')
            try:
                tech['size'] = int(fmt['size']) if str(fmt.get('size') or '').isdigit() else None
            except Exception:
                tech['size'] = None
            tech['fmt_dur'] = float(fmt['duration']) if fmt.get('duration') else None
        dp = tech.get('fmt_dur')
        tech['duration_precise'] = dp
        prog('   %dx%d %s %s' % (tech.get('w'), tech.get('h'), tech.get('codec'), tech.get('r_fps')), frac=1.0)

        # ---- stage 2: 抽样帧（供人工确认硬字幕/画质/水印）----
        prog('[2/3] 抽取抽样帧 (%d 张)...' % SAMPLE_FRAMES, stage=2, frac=0.05)
        durr = dp or 0
        want = [('f_%02d.jpg' % i, durr * (i + 0.5) / SAMPLE_FRAMES) for i in range(SAMPLE_FRAMES)] if durr > 0 else []
        for ti, (fn, t) in enumerate(want):
            fp = os.path.join(frames, fn)
            r = run([ffmpeg, '-y', '-nostdin', '-hwaccel', 'cuda', '-ss', '%.2f' % max(t, 0.0), '-i', vid,
                     '-frames:v', '1', '-vf', 'scale=640:-2', fp])
            if os.path.exists(fp) and os.path.getsize(fp) > 0:
                rep['samples'].append('frames/' + fn)
            else:
                try:
                    os.remove(fp)
                except OSError:
                    pass
            prog('   抽帧 %d/%d' % (ti + 1, max(len(want), 1)), frac=0.05 + 0.95 * (ti + 1) / max(len(want), 1))

        # ---- stage 3: 逐项判定（全部基于片头信息）----
        prog('[3/3] 生成判定报告...', stage=3, frac=0.5)
        items = []

        def add(iid, label, value, level, conc, note=''):
            items.append({'id': iid, 'label': label, 'value': str(value), 'level': level, 'conc': conc, 'note': note})

        ext = os.path.splitext(vid)[1].lower().lstrip('.')
        cn = str(tech.get('container') or '').lower()
        extmap = {'mkv': 'matroska', 'webm': 'matroska', 'mp4': 'mp4', 'm4v': 'mp4', 'mov': 'mov',
                  'avi': 'avi', 'ts': 'mpegts', 'flv': 'flv', 'wmv': 'asf'}
        if cn:
            ok = extmap.get(ext, '') in cn
            add('container', '封装 (实际容器)', cn, 'info' if ok else 'pending',
                '实际封装与扩展名一致' if ok else '扩展名 .%s 与实际封装不一致，人工核实' % ext)
        else:
            add('container', '封装 (实际容器)', '未知', 'pending', '无法读取封装格式')
        w, h = tech.get('w') or 0, tech.get('h') or 0
        if w and h:
            add('landscape', '画幅 (横屏)', '%dx%d' % (w, h), 'pass' if w > h else 'fail',
                '横屏画幅' if w > h else '交付要求横屏（宽>高）')
            if min(w, h) >= 1080:
                add('resolution', '分辨率 (短边≥1080)', '%dx%d，短边 %d' % (w, h, min(w, h)), 'pass',
                    '短边≥1080，切片可满足参考/目标视频分辨率要求')
            else:
                add('resolution', '分辨率 (短边≥1080)', '%dx%d，短边 %d' % (w, h, min(w, h)), 'fail',
                    '短边 %d<1080，切片将不满足短边≥1080，建议更换高分辨率片源' % min(w, h))
        else:
            add('resolution', '分辨率 (短边≥1080)', '未知', 'pending', '无法读取分辨率')
        fps = tech.get('r_fps_v')
        if fps:
            near = abs(fps - 24000 / 1001) < 0.002
            if fps < FPS_FLOOR:
                conc = ('24000/1001=23.976<24，不得四舍五入为 24；保留原帧率与最低帧率条款冲突，提交处置（可走切片转 24fps 路径）'
                        if near else '%.3f fps 低于 24fps 下限' % fps)
                add('fps', '帧率 (≥24fps)', '%s = %.3f fps' % (tech.get('r_fps'), fps), 'fail', conc)
            else:
                add('fps', '帧率 (≥24fps)', '%s = %.3f fps' % (tech.get('r_fps'), fps), 'pass',
                    '≥24fps，保留原始帧率' if tech.get('fps_rational')
                    else '≥24fps（帧率来自 ffmpeg 输出解析，非有理数证据，降级）')
        else:
            add('fps', '帧率 (≥24fps)', '未知', 'pending', '无法读取帧率')
        codec = str(tech.get('codec') or '?').lower()
        if codec in ('h264', 'hevc', 'h265'):
            add('codec', '视频编码', codec + (' / ' + tech['profile'] if tech.get('profile') else ''), 'pass',
                'H.264 源编码，输出合规' if codec == 'h264' else 'H.265 允许（十月标准 D 表）')
        else:
            add('codec', '视频编码', codec, 'pending', '非 H.264/H.265；切片重编码为 H.264 后输出可合规')
        subs = tech.get('subtitles') or []
        if subs:
            add('subs', '字幕流', '%d 条 (%s)' % (len(subs), ','.join(sorted(set(subs)))), 'info',
                '软字幕轨（隐藏轨道，播放默认不显示，不影响画面）；切片时不映射即可')
        else:
            add('subs', '字幕流', '无', 'info', '无字幕流，切片无字幕冲突')

        hr = ['内嵌硬字幕（烧录在画面里的）：自动检查无法识别，查看抽样帧人工确认',
              '画面质量：压缩噪声/伪影/模糊/水印/马赛克 — 查看抽样帧人工判定（切片会继承原片画质）',
              '来源授权与使用权限：自动检查无法核实，需人工确认片源合法可用（十月标准 A 节）']
        rep['human_review'] = hr
        lv = [i['level'] for i in items]
        verdict = 'fail' if 'fail' in lv else ('pending' if 'pending' in lv else 'pass')
        rep['items'] = items
        rep['verdict'] = verdict
        rep['verdict_cn'] = {'pass': '通过', 'pending': '待确认', 'fail': '打回'}[verdict]
        rep['tech'] = tech
        rep['disclaimer'] = ('精简检片：仅基于片头元数据（封装/画幅/分辨率/帧率/编码/字幕流）+ 抽样帧人工复核提示；'
                             '不做全片解码、码率、音轨、VFR、黑边检测。打回项需处理后复检。')
        json.dump(rep, open(os.path.join(ckd, 'report.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
        summary = {'w': w, 'h': h, 'fps': round(fps, 3) if fps else None, 'r_fps': tech.get('r_fps'),
                   'dur': round(dp, 1) if dp else None, 'codec': tech.get('codec'),
                   'container': tech.get('container'), 'fail': lv.count('fail'), 'pending': lv.count('pending')}
        db.set_check(vid, name, verdict, ckd, json.dumps(summary, ensure_ascii=False))
        # 检片顺带回填片源登记的分辨率/帧率/时长（本地识别登记时 probe 可能失败留空）
        try:
            src = db.get_source_by_path(vid)
            if src and (not src.get('w') or not src.get('dur')):
                db.set_source(src['id'], w=w or None, h=h or None,
                              fps=round(fps, 3) if fps else None,
                              dur=round(dp, 1) if dp else None)
        except Exception:
            pass
        prog('[3/3] 完成：判定 %s（%s）| 打回 %d / 待确认 %d' % (verdict, rep['verdict_cn'], lv.count('fail'), lv.count('pending')), frac=1.0)
        print('REPORT:' + os.path.join(ckd, 'report.json'), flush=True)
    except Exception as e:
        import traceback
        traceback.print_exc()
        prog('检查异常终止: %s' % e)
        try:
            db.set_check(vid, os.path.basename(sys.argv[1]), 'error', ckd, json.dumps({'error': str(e)[:200]}, ensure_ascii=False))
        except Exception:
            pass


if __name__ == '__main__':
    main()
