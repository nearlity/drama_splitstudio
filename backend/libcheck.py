# 片库检查（原片准入自检）：判定依据 = 自检工具/r2v-triad-check 技能 + 十月验收标准 D/A/E 节
# 只读检查：不修改源文件，产物（报告 JSON / ffprobe 原始 JSON / 抽样帧）落在 data/libcheck/<片名_hash>/
import sys, os, re, json, time, shutil, subprocess, hashlib, datetime, threading
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, r'C:\Users\nearl\.codebuddy\skills\video-split-selection\scripts')
import db
from pipeline_lib import find_ffmpeg

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, '..', 'data')
ERR_PAT = re.compile(r'(error|corrupt|damaged|invalid|could not|failed to|no frame)', re.I)
ERR_EXC = ('non-monotonous', 'nonmonotonic', 'deprecated', 'last message repeated', 'estimating duration', 'hwaccel')
FPS_FLOOR = 24.0
BITRATE_FLOOR = 18000000  # 十进制 18,000,000 bit/s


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
    STATE = {'stage': 1, 'stages': 6, 'frac': 0.0, 'ind': False, 'msg': '启动', 't0': time.time(),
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
        prog('[0/6] 工具定位: ffmpeg=%s | ffprobe=%s' % (ffmpeg, ffprobe or '未找到(降级模式)'), stage=1, frac=0.05)
        fv = run([ffmpeg, '-version'])
        methods = {'ffmpeg': ffmpeg, 'ffmpeg_version': fv.stdout.split('\n')[0] if fv.stdout else '?', 'ffprobe': ffprobe or ''}
        if ffprobe:
            pv = run([ffprobe, '-version'])
            methods['ffprobe_version'] = pv.stdout.split('\n')[0] if pv.stdout else '?'
        print('CMD: ffmpeg -version | rc=%s' % fv.returncode, flush=True)
        rep = {'path': vid, 'name': name, 'checked_at': datetime.datetime.now().isoformat(timespec='seconds'),
               'methods': methods, 'cmds': [], 'samples': [], 'human_review': []}
        tech = {}
        audio = None
        items = []
        degraded = False

        # ---- stage 1: 元数据（ffprobe 全量 JSON 留证；缺失则 ffmpeg -i 降级解析）----
        prog('[1/6] 读取媒体元数据 (ffprobe)...', stage=1, frac=0.3)
        st = au = None
        fmt = {}
        if ffprobe:
            r = run([ffprobe, '-v', 'error', '-show_streams', '-show_format', '-of', 'json', vid])
            rep['cmds'].append({'cmd': 'ffprobe -v error -show_streams -show_format -of json', 'rc': r.returncode})
            open(os.path.join(ckd, 'ffprobe_raw.json'), 'w', encoding='utf-8').write(r.stdout or '')
            try:
                meta = json.loads(r.stdout)
                st = next((s for s in meta.get('streams', []) if s.get('codec_type') == 'video'), None)
                au = next((s for s in meta.get('streams', []) if s.get('codec_type') == 'audio'), None)
                fmt = meta.get('format', {})
                tech['subtitles'] = [s.get('codec_name') or '?' for s in meta.get('streams', []) if s.get('codec_type') == 'subtitle']
            except Exception:
                st = au = None
                fmt = {}
        if st is None:
            degraded = True
            prog('   ffprobe 缺失/失败，降级 ffmpeg -i 解析（部分项证据降级为待确认）')
            r = run([ffmpeg, '-i', vid])
            rep['cmds'].append({'cmd': 'ffmpeg -i (降级元数据)', 'rc': r.returncode})
            err = r.stderr or ''
            fm = re.search(r'Duration:\s*(\d+):(\d+):([\d.]+)', err)
            if fm:
                fmt = {'duration': int(fm.group(1)) * 3600 + int(fm.group(2)) * 60 + float(fm.group(3))}
            cm = re.search(r"Input #0,\s*([\w ,]+?),\s*from", err)
            if cm:
                fmt['format_name'] = cm.group(1)
            try:
                fmt.setdefault('size', os.path.getsize(vid))
            except OSError:
                pass
            sm = re.search(r'(\d{3,5})x(\d{3,5})', err)
            fpsm = re.search(r'([\d.]+) fps', err)
            st = {'width': int(sm.group(1)) if sm else 0, 'height': int(sm.group(2)) if sm else 0,
                  'codec_name': (re.search(r'Video:\s*(\w+)', err).group(1) if re.search(r'Video:', err) else '?'),
                  'r_frame_rate': (fpsm.group(1) + '/1') if fpsm else None, 'avg_frame_rate': None,
                  'nb_frames': None, 'duration_ts': None, 'time_base': None,
                  'start_pts': None, 'start_time': None, 'bit_rate': None, 'pix_fmt': None, 'profile': None}
            audline = next((ln for ln in err.splitlines() if 'Audio:' in ln), '')
            tech['subtitles'] = re.findall(r'Subtitle:\s*(\w+)', err)
            am = re.search(r'Audio:\s*(\w+)(?:\s*\([^)]*\))*,\s*(\d+) Hz,\s*([\w.]+)', audline)
            if am:
                ch = am.group(3)
                ab = re.search(r'(\d+)\s*kb/s', audline)
                au = {'codec_name': am.group(1), 'sample_rate': am.group(2),
                      'channels': 2 if 'stereo' in ch else (1 if 'mono' in ch else None),
                      'channel_layout': ch, 'bit_rate': (int(ab.group(1)) * 1000) if ab else None}
        if st:
            tech['w'] = int(st.get('width') or 0)
            tech['h'] = int(st.get('height') or 0)
            tech['codec'] = st.get('codec_name')
            tech['profile'] = st.get('profile')
            tech['pix_fmt'] = st.get('pix_fmt')
            tech['r_fps'] = st.get('r_frame_rate')
            tech['avg_fps'] = st.get('avg_frame_rate')
            tech['r_fps_v'] = rat(st.get('r_frame_rate'))
            if tech['r_fps_v'] is None:
                tech['r_fps_v'] = rat(st.get('avg_frame_rate'))
            tech['fps_rational'] = ('/' in str(st.get('r_frame_rate') or '')) and not degraded
            tech['time_base'] = st.get('time_base')
            tech['duration_ts'] = st.get('duration_ts')
            tech['start_pts'] = st.get('start_pts')
            tech['start_time'] = st.get('start_time')
            tech['nb_frames_header'] = st.get('nb_frames')
            tech['vbps'] = int(st['bit_rate']) if str(st.get('bit_rate') or '').isdigit() else None
        if fmt:
            tech['container'] = fmt.get('format_name')
            tech['size'] = int(fmt['size']) if str(fmt.get('size') or '').isdigit() else None
            tech['fmt_dur'] = float(fmt['duration']) if fmt.get('duration') else None
        if au:
            audio = {'codec': au.get('codec_name'),
                     'hz': int(au['sample_rate']) if str(au.get('sample_rate') or '').isdigit() else None,
                     'channels': au.get('channels'), 'layout': au.get('channel_layout'),
                     'bps': int(au['bit_rate']) if str(au.get('bit_rate') or '').isdigit() else None}
            tech['audio'] = audio
        tb, dts = tech.get('time_base'), tech.get('duration_ts')
        dp, dp_src = None, None
        if tb and dts and rat(tb) and str(dts).isdigit():
            dp = int(dts) * rat(tb)
            dp_src = 'duration_ts×time_base'
        elif tech.get('fmt_dur'):
            dp = tech['fmt_dur']
            dp_src = '容器时长(降级)'
        tech['duration_precise'] = dp
        tech['dur_src'] = dp_src
        prog('   %dx%d %s %s' % (tech.get('w'), tech.get('h'), tech.get('codec'), tech.get('r_fps')), frac=1.0)

        # ---- 分辨率 / 字幕 预检：不过关直接出打回报告，跳过其余全部检查 ----
        pre_fail = []
        w, h = tech.get('w') or 0, tech.get('h') or 0
        subs = tech.get('subtitles') or []
        if w and h and min(w, h) < 1080:
            pre_fail.append({'id': 'resolution', 'label': '分辨率 (短边≥1080)', 'value': '%dx%d，短边 %d' % (w, h, min(w, h)),
                             'level': 'fail', 'conc': '短边 %d<1080，切片将不满足短边≥1080，建议更换高分辨率片源' % min(w, h), 'note': ''})
        if pre_fail:
            prog('预检不合格（%s），跳过其余全部检查' % '、'.join(x['id'] for x in pre_fail), stage=6, frac=0.5)
            rep['items'] = pre_fail
            rep['verdict'] = 'fail'
            rep['verdict_cn'] = '打回'
            rep['tech'] = tech
            rep['human_review'] = []
            rep['skipped'] = True
            rep['disclaimer'] = '预检（分辨率）不合格，已提前终止；其余检查项未执行。'
            json.dump(rep, open(os.path.join(ckd, 'report.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
            fps0 = tech.get('r_fps_v')
            summary = {'w': w, 'h': h, 'fps': round(fps0, 3) if fps0 else None, 'r_fps': tech.get('r_fps'),
                       'dur': round(dp, 1) if dp else None, 'vbps': tech.get('vbps'), 'codec': tech.get('codec'),
                       'container': tech.get('container'), 'fail': len(pre_fail), 'pending': 0,
                       'frames': None, 'hwaccel': False, 'skipped': True}
            db.set_check(vid, name, 'fail', ckd, json.dumps(summary, ensure_ascii=False))
            prog('[6/6] 完成：判定 fail（打回）| 预检不合格 %d 项，其余检查已跳过' % len(pre_fail), frac=1.0)
            print('REPORT:' + os.path.join(ckd, 'report.json'), flush=True)
            return

        # ---- stage 2: 全片解码完整性 + 720p 代理生成（黑帧属切片/评审阶段，此处不做）----
        total_est = int(round(dp * tech['r_fps_v'])) if (dp and tech.get('r_fps_v')) else 0
        prog('[2/6] 全片解码完整性 + 720p 代理生成...', stage=2, frac=0.0)

        # 已分片过的影片已有代理：只做完整性解码
        proxy_out = os.path.join(ckd, 'proxy_720p.mp4')
        try:
            c = db.conn()
            srow = c.execute('SELECT proxy_path FROM sources WHERE path=?', (vid,)).fetchone()
            c.close()
            if srow and srow['proxy_path'] and os.path.exists(srow['proxy_path']) and os.path.getsize(srow['proxy_path']) > 100000:
                proxy_out = None
                prog('   该影片已有分片代理，本次检查不再重复编码代理')
        except Exception:
            pass

        def decode_pass(hw, proxy_target):
            cmd = [ffmpeg, '-nostdin']
            if hw:
                cmd += ['-hwaccel', 'cuda']
            cmd += ['-i', vid]
            if proxy_target:
                cmd += ['-map', '0:v:0', '-map', '0:a?', '-sn', '-dn', '-vf', 'scale=1280:-2']
                if hw:
                    cmd += ['-c:v', 'h264_nvenc', '-preset', 'p4', '-cq', '25']
                else:
                    cmd += ['-c:v', 'libx264', '-crf', '23', '-preset', 'fast']
                cmd += ['-c:a', 'aac', proxy_target]
            else:
                cmd += ['-an', '-f', 'null', '-']
            print('CMD: %s | (rc 待结束)' % subprocess.list2cmdline(cmd), flush=True)
            p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                 text=True, encoding='utf-8', errors='ignore')
            errs, n, last = [], 0, 0.0
            for line in p.stderr:
                line = line.strip()
                if ERR_PAT.search(line) and not any(x in line.lower() for x in ERR_EXC):
                    errs.append(line[:300])
                mf = re.search(r'frame=\s*(\d+)', line)
                if mf:
                    n = int(mf.group(1))
                    if time.time() - last > 3:
                        frac = min(n / total_est, 0.995) if total_est else 0
                        prog('   全片解码 %d/%s 帧（%.0f%%）' % (n, total_est or '?', frac * 100), frac=frac)
                        last = time.time()
            p.wait()
            print('CMD rc=%d, decode_errors=%d, frames_seen=%d' % (p.returncode, len(errs), n), flush=True)
            return p.returncode, errs, n

        hw = False
        try:
            tq = run([ffmpeg, '-nostdin', '-hwaccel', 'cuda', '-t', '3', '-i', vid, '-f', 'null', '-'])
            hw = tq.returncode == 0
        except Exception:
            hw = False
        print('hwaccel cuda precheck: %s' % hw, flush=True)
        rc1, errs, decf = decode_pass(hw, proxy_out)
        if rc1 != 0 and hw:
            prog('   GPU 解码/编码失败(rc=%d)，回退 CPU 重跑' % rc1)
            if proxy_out and os.path.exists(proxy_out):
                try: os.remove(proxy_out)
                except OSError: pass
            rc1, errs, decf = decode_pass(False, proxy_out)
        if rc1 != 0 and proxy_out:
            prog('   代理编码失败(rc=%d)，纯检测模式兜底' % rc1)
            if os.path.exists(proxy_out):
                try: os.remove(proxy_out)
                except OSError: pass
            rc1, errs, decf = decode_pass(False, None)
        proxy_generated = bool(proxy_out and os.path.exists(proxy_out) and os.path.getsize(proxy_out) > 100000)
        rep['integrity'] = {'rc': rc1, 'decode_errors': len(errs), 'error_lines': errs[:15],
                            'decoded_frames': decf, 'hwaccel': hw, 'proxy_generated': proxy_generated}

        # ---- stage 3: 精确帧数（标准要求 count_frames 实读，不信头部 nb_frames）----
        nb, nb_method = None, None
        if ffprobe and cfg().get('check_count_frames', True):
            prog('[3/6] 精确帧数统计 (count_frames 全片解码，无中间百分比，每10s心跳)', stage=3, ind=True)
            stop = threading.Event()

            def hb():
                t0 = time.time()
                while not stop.wait(10):
                    prog('   精确帧数统计中… 已运行 %ds（全片解码无中间进度，未卡死）' % int(time.time() - t0), ind=True)

            threading.Thread(target=hb, daemon=True).start()
            r = run([ffprobe, '-v', 'error', '-select_streams', 'v:0', '-count_frames',
                     '-show_entries', 'stream=nb_read_frames,nb_frames', '-of', 'json', vid])
            stop.set()
            prog('   count_frames 完成', stage=3, frac=1.0)
            rep['cmds'].append({'cmd': 'ffprobe -v error -select_streams v:0 -count_frames -show_streams -show_format -of json', 'rc': r.returncode})
            try:
                nb = int(json.loads(r.stdout)['streams'][0]['nb_read_frames'])
                nb_method = 'ffprobe -count_frames (nb_read_frames)'
            except Exception:
                pass
        else:
            prog('[3/6] 跳过 count_frames（ffprobe 缺失或配置关闭），帧数用第2阶段全解码统计', stage=3, frac=1.0)
        if nb is None and decf > 0:
            nb, nb_method = decf, 'ffmpeg 全解码 frame= 统计(降级)'
        tech['frames_read'] = nb
        cross = ''
        if nb is not None and dp and tech.get('r_fps_v'):
            est = round(dp * tech['r_fps_v'])
            if abs(est - nb) / max(est, 1) > 0.02:
                cross = '；与 时长×帧率 估算 %d 帧差异>2%%' % est

        # ---- stage 4: VFR 抽样（逐帧 PTS 采样 + r/avg 对比）----
        prog('[4/6] VFR 抽样检测...', stage=4, frac=0.5)
        vfr = {'suspect': False, 'method': '未检测'}
        if ffprobe and tech.get('r_fps_v'):
            r = run([ffprobe, '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'packet=pts_time',
                     '-of', 'csv=p=0', '-read_intervals', '%+#4000', vid])
            rep['cmds'].append({'cmd': 'ffprobe packet pts_time 采样 %+#4000', 'rc': r.returncode})
            ts = []
            for ln in (r.stdout or '').splitlines():
                ln = ln.strip()
                if ln:
                    try:
                        ts.append(float(ln))
                    except ValueError:
                        pass
            ds = [b - a for a, b in zip(ts, ts[1:]) if b - a > 0]
            ideal = 1.0 / tech['r_fps_v']
            irr = None
            if ds:
                irr = sum(1 for d in ds if abs(d - ideal) > ideal * 0.25) / len(ds)
            rv, av = tech.get('r_fps'), tech.get('avg_fps')
            same = bool(rv and av and rat(rv) is not None and rat(av) is not None
                        and abs(rat(rv) - rat(av)) <= max(rat(rv), 0.001) * 0.005)
            vfr = {'method': 'ffprobe 包时间戳采样(片头 %d 间隔)' % len(ds),
                   'irregular_pct': round(irr * 100, 2) if irr is not None else None,
                   'r_vs_avg': 'match' if same else ('mismatch' if rv and av else 'unknown'),
                   'sample': len(ds)}
            if (irr is not None and irr > 0.02) or vfr['r_vs_avg'] == 'mismatch':
                vfr['suspect'] = True
        else:
            vfr = {'suspect': False, 'method': 'ffprobe 缺失或帧率未知，未检测'}

        # ---- stage 5: 抽样帧（12 张均匀，供人工复核画质）----
        prog('[5/6] 抽取抽样帧 (12 张均匀)...', stage=5, frac=0.05)
        durr = dp or tech.get('fmt_dur') or 0
        want = [('f_%02d.jpg' % i, durr * (i + 0.5) / 12) for i in range(12)] if durr > 0 else []
        for ti, (fn, t) in enumerate(want):
            fp = os.path.join(frames, fn)
            r = run([ffmpeg, '-y', '-nostdin', '-ss', '%.2f' % max(t, 0.0), '-i', vid,
                     '-frames:v', '1', '-vf', 'scale=640:-2', fp])
            if os.path.exists(fp) and os.path.getsize(fp) > 0:
                rep['samples'].append('frames/' + fn)
            else:
                try:
                    os.remove(fp)
                except OSError:
                    pass
            prog('   抽帧 %d/%d' % (ti + 1, max(len(want), 1)), frac=0.05 + 0.95 * (ti + 1) / max(len(want), 1))
        print('thumbs: %d' % len(rep['samples']), flush=True)

        # ---- stage 6: 逐项判定 + 汇总（表格口径：项=实测，结论=处置）----
        prog('[6/6] 生成判定报告...', stage=6, frac=0.5)

        # 黑边（letterbox）抽样检测：分析抽样帧上下 4% 行均值
        bars = None
        try:
            from PIL import Image
            checked, found = 0, []
            for f in rep['samples']:
                fp = os.path.join(ckd, f.replace('/', os.sep))
                try:
                    im = Image.open(fp).convert('L')
                    iw, ih = im.size
                    px = im.load()
                    band = max(2, int(ih * 0.04))
                    top = [px[x, y] for y in range(band) for x in range(0, iw, 8)]
                    bot = [px[x, y] for y in range(ih - band, ih) for x in range(0, iw, 8)]
                    mid = [px[x, y] for y in range(int(ih * 0.3), int(ih * 0.7), 4) for x in range(0, iw, 8)]
                    if mid and sum(mid) / len(mid) > 30 and (sum(top) / len(top) < 16 or sum(bot) / len(bot) < 16):
                        found.append(os.path.basename(f))
                    checked += 1
                except Exception:
                    pass
            bars = {'checked': checked, 'frames_with_bars': found}
        except Exception:
            bars = None
        rep['letterbox'] = bars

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
            rv, av = tech.get('r_fps'), tech.get('avg_fps')
            if rv and av and rat(rv) is not None and rat(av) is not None and abs(rat(rv) - rat(av)) > max(rat(rv), 0.001) * 0.005:
                add('fps_avg', '平均/标称帧率一致', 'r=%s，avg=%s' % (rv, av), 'pending',
                    '标称与平均帧率冲突，不能只取其一判定通过')
            else:
                add('fps_avg', '平均/标称帧率一致', 'r=avg' if (rv and av) else 'avg 缺失', 'info',
                    '标称与平均帧率一致' if (rv and av) else '平均帧率字段缺失')
        else:
            add('fps', '帧率 (≥24fps)', '未知', 'pending', '无法读取帧率')
        codec = str(tech.get('codec') or '?').lower()
        if codec in ('h264', 'hevc', 'h265'):
            add('codec', '视频编码', codec + (' / ' + tech['profile'] if tech.get('profile') else ''), 'pass',
                'H.264 源编码，输出合规' if codec == 'h264' else 'H.265 允许（十月标准 D 表）')
        else:
            add('codec', '视频编码', codec, 'pending', '非 H.264/H.265；切片重编码为 H.264 后输出可合规')
        sb = tech.get('vbps')
        if sb is not None:
            if sb >= BITRATE_FLOOR:
                add('vbitrate', '视频流码率 (≥18Mbps)', '%.1f Mbps' % (sb / 1e6), 'pass', '视频流 ≥18Mbps（十进制）')
            else:
                add('vbitrate', '视频流码率 (≥18Mbps)', '%.1f Mbps' % (sb / 1e6), 'fail',
                    '低于 18Mbps（十进制 18,000,000 bit/s），切片无法真实达到，建议更换高码率片源')
        else:
            est = (tech['size'] * 8 / dp) if (tech.get('size') and dp) else None
            if est is not None and est < BITRATE_FLOOR:
                add('vbitrate', '视频流码率 (≥18Mbps)', '缺失；总码率估算 %.1f Mbps(含音频)' % (est / 1e6), 'fail',
                    '总码率(含音频)估算已低于 18Mbps，视频流必然不满足')
            elif est is not None:
                add('vbitrate', '视频流码率 (≥18Mbps)', '缺失；总码率估算 %.1f Mbps(含音频)' % (est / 1e6), 'pending',
                    '源未提供视频流码率，估算不作为精确证据，需人工核实')
            else:
                add('vbitrate', '视频流码率 (≥18Mbps)', '缺失', 'pending', '码率缺失，需人工核实')
        if audio:
            probs = []
            if audio.get('codec') and audio['codec'] != 'aac':
                probs.append('编码 %s' % audio['codec'])
            if audio.get('hz') and audio['hz'] < 44100:
                probs.append('采样率 %dHz' % audio['hz'])
            if audio.get('channels') is not None and audio['channels'] != 2:
                probs.append('%d 声道' % audio['channels'])
            if audio.get('bps') and audio['bps'] < 320000:
                probs.append('%dkbps' % (audio['bps'] // 1000))
            aval = '%s %sHz %sch%s' % (audio.get('codec') or '?', audio.get('hz') or '?',
                                       audio['channels'] if audio.get('channels') is not None else '?',
                                       (' ' + str(audio['bps'] // 1000) + 'kbps') if audio.get('bps') else '')
            pos = '；AAC 无法核实制作位深，不以下载样本格式反推' if audio.get('codec') == 'aac' else ''
            if probs:
                add('audio', '音轨', aval, 'pending',
                    '交付必须转 AAC 48 kHz、2 声道、320 kb/s；切片导出时显式 -c:a aac -ar 48000 -ac 2 -b:a 320k（实测偏差：'
                    + '、'.join(probs) + '）' + pos, '；'.join(probs))
            else:
                add('audio', '音轨', aval, 'pass', '满足 AAC/立体声/≥44.1kHz/320kbps 交付要求' + pos)
        else:
            add('audio', '音轨', '无音频流', 'info', '无音频流，音频交付要求不适用（不要求补音）')
        if nb is not None:
            hhdr = tech.get('nb_frames_header')
            mism = bool(hhdr and str(hhdr).isdigit() and int(hhdr) != nb)
            add('frames', '准确帧数', '实读 %d 帧 / 头部 %s' % (nb, hhdr if hhdr else '?'), 'pass',
                ('头部与实读不一致，属常见封装现象，以实读为准' + cross) if mism else ('count_frames 实读取证' + cross),
                nb_method)
        else:
            add('frames', '准确帧数', '无法确认', 'fail', 'count_frames 与全解码统计均失败，按标准不可通过')
        if dp:
            ddiff = bool(tech.get('fmt_dur') and abs(tech['fmt_dur'] - dp) > 1.0)
            add('duration', '精确时长 (%s)' % (dp_src or '?'), '%.3f s' % dp, 'pending' if ddiff else 'info',
                ('与容器时长 %.2fs 差异>1s，人工核对' % tech['fmt_dur']) if ddiff else '按 %s 精确计算' % (dp_src or ''),
                'start_pts=%s start_time=%s' % (tech.get('start_pts'), tech.get('start_time')))
        else:
            add('duration', '精确时长', '缺失', 'pending', 'duration_ts/time_base 缺失，无法精确计算')
        ig = rep['integrity']
        if ig['rc'] != 0 and not ig['decoded_frames']:
            add('decode', '解码完整性', '解码失败 rc=%d' % ig['rc'], 'fail', '无法完整解码，按标准不可通过')
        elif ig['decode_errors']:
            add('decode', '解码完整性', '%d 处解码错误' % ig['decode_errors'], 'pending',
                '存在解码错误，需人工核看抽样帧', ('样例: ' + ' | '.join(ig['error_lines'][:3]))[:200])
        else:
            add('decode', '解码完整性', '全片无错误', 'pass', '全片解码无错误（%s解码）' % ('GPU ' if ig.get('hwaccel') else 'CPU '))
        if vfr.get('suspect'):
            add('vfr', '恒定帧率 (CFR)', '疑似 VFR：异常间隔 %s%% / r-avg %s' % (vfr.get('irregular_pct'), vfr.get('r_vs_avg')),
                'pending', '疑似 VFR，切片前须转 CFR 避免时间轴错位')
        elif vfr.get('irregular_pct') is not None:
            add('vfr', '恒定帧率 (CFR)', '异常间隔 %.2f%%（采样 %s 间隔）' % (vfr['irregular_pct'], vfr.get('sample')),
                'info', '未检出 VFR，恒定帧率')
        else:
            add('vfr', '恒定帧率 (CFR)', '未检测', 'pending', vfr.get('method') or 'ffprobe 缺失，未检测')
        if bars and bars.get('checked'):
            if bars.get('frames_with_bars'):
                add('letterbox', '黑边 (抽样)', '%d/%d 帧检出上下黑边' % (len(bars['frames_with_bars']), bars['checked']),
                    'info', '抽样检出上下黑边（多为宽银幕内容内嵌），切片按有效画面取景')
            else:
                add('letterbox', '黑边 (抽样)', '%d 帧未见黑边' % bars['checked'], 'pass',
                    '抽样帧未见上下黑边，宽银幕有效画面')
        else:
            add('letterbox', '黑边 (抽样)', '未检测', 'info', 'PIL 缺失或无抽样帧，未检测')
        subs = tech.get('subtitles') or []
        if subs:
            add('subs', '字幕流', '%d 条 (%s)' % (len(subs), ','.join(sorted(set(subs)))), 'info',
                '软字幕轨（隐藏轨道，播放默认不显示，不影响画面）；切片时不映射即可')
        else:
            add('subs', '字幕流', '无', 'info', '无字幕流，切片无字幕冲突')
        if dp:
            dh, dm, ds = int(dp // 3600), int(dp % 3600 // 60), int(dp % 60)
            durstr = ('%d:%02d:%02d' % (dh, dm, ds)) if dh else ('%d:%02d' % (dm, ds))
            add('delivery', '片长与交付形态', durstr, 'info',
                '不能整片交付，必须切成 15–40 秒片段（选片目标 15s；「开始分片」即按此执行）')

        hr = ['画面质量：压缩噪声/伪影/模糊/水印/马赛克 — 查看抽样帧人工判定（切片会继承原片画质）',
              '内嵌硬字幕（烧录在画面里的）：自动检查无法识别，查看抽样帧人工确认',
              '黑帧：交付片严禁黑帧，黑帧避让在切片/评审阶段处理',
              '选片适用性：应能选出 15–40 秒、横屏、完整动作/事件、高信息量动态的片段（十月标准 E 节，选片目标 15s）',
              '来源授权与使用权限：自动检查无法核实，需人工确认片源合法可用（十月标准 A 节）']
        rep['human_review'] = hr
        lv = [i['level'] for i in items]
        verdict = 'fail' if 'fail' in lv else ('pending' if 'pending' in lv else 'pass')
        rep['items'] = items
        rep['verdict'] = verdict
        rep['verdict_cn'] = {'pass': '通过', 'pending': '待确认', 'fail': '打回'}[verdict]
        rep['tech'] = tech
        rep['vfr'] = vfr
        rep['disclaimer'] = ('本报告仅覆盖可自动探测的技术项（判定依据：r2v-triad-check 技能 / 十月验收标准 D·A·E 节）；'
                             '不代表内容质量、来源授权或全面视觉验收结论。打回项需处理后复检，待确认项需人工复核。')
        json.dump(rep, open(os.path.join(ckd, 'report.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
        summary = {'w': w, 'h': h, 'fps': round(fps, 3) if fps else None, 'r_fps': tech.get('r_fps'),
                   'dur': round(dp, 1) if dp else None, 'vbps': sb, 'codec': tech.get('codec'),
                   'container': tech.get('container'), 'fail': lv.count('fail'), 'pending': lv.count('pending'),
                   'frames': nb, 'hwaccel': hw}
        db.set_check(vid, name, verdict, ckd, json.dumps(summary, ensure_ascii=False))
        prog('[6/6] 完成：判定 %s（%s）| 打回 %d / 待确认 %d' % (verdict, rep['verdict_cn'], lv.count('fail'), lv.count('pending')), frac=1.0)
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
