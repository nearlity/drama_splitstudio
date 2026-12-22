import subprocess, re, hashlib

def find_ffmpeg():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return 'ffmpeg'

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
