import subprocess, re, hashlib, shutil, os

def find_ffmpeg():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return 'ffmpeg'

def gpu_err(exe=None):
    """GPU 环境预检：返回 None 表示可用，否则返回错误文案。要求：NVIDIA GPU + ffmpeg NVENC 编码器。"""
    exe = exe or find_ffmpeg()
    try:
        r=subprocess.run(['nvidia-smi','-L'],capture_output=True,text=True,timeout=10)
    except FileNotFoundError:
        return '未找到 nvidia-smi（NVIDIA 驱动未安装或不在 PATH）'
    except Exception as e:
        return 'GPU 检测失败：%s'%str(e)[:100]
    if r.returncode!=0 or 'GPU' not in (r.stdout or ''):
        return '未检测到 NVIDIA GPU（nvidia-smi 输出异常）'
    try:
        e=subprocess.run([exe,'-hide_banner','-encoders'],capture_output=True,text=True,timeout=20)
        if 'nvenc' not in (e.stdout+e.stderr).lower():
            return 'ffmpeg 缺少 NVENC 编码器（%s）'%exe
    except Exception as e2:
        return 'ffmpeg 编码器检测失败：%s'%str(e2)[:100]
    return None

def probe(vid, exe):
    r=subprocess.run([exe,'-i',vid],capture_output=True,text=True,encoding='utf-8',errors='ignore')
    d=re.search(r'Duration: (\d+):(\d+):([\d.]+)',r.stderr)
    dur=int(d.group(1))*3600+int(d.group(2))*60+float(d.group(3)) if d else 0.0
    res=re.search(r'(\d{3,4})x(\d{3,4})',r.stderr)
    fps=re.search(r'([\d.]+) fps',r.stderr)
    aud=re.search(r'Audio: (\w+), (\d+) Hz, (\w+)',r.stderr)
    return {'dur':dur,'w':int(res.group(1)) if res else 0,'h':int(res.group(2)) if res else 0,
            'fps':float(fps.group(1)) if fps else 24.0,
            'audio':{'codec':aud.group(1),'hz':int(aud.group(2)),'ch':aud.group(3)} if aud else None}

def sha1_16(f):
    h=hashlib.sha1()
    with open(f,'rb') as fh:
        for b in iter(lambda:fh.read(1<<20),b''): h.update(b)
    return h.hexdigest()[:16]
