import json, os, sys, re, subprocess, threading, base64, tempfile, datetime, math, uuid, zipfile, shutil
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import db
import auth
from pipeline_lib import probe, find_ffmpeg
from libcheck import check_dir
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
app = FastAPI(title='SplitStudio')
ROOT=os.path.dirname(os.path.abspath(__file__))
CFGF=os.path.join(ROOT,'..','config.json')
DATA=os.path.join(ROOT,'..','data')
PY=sys.executable
PROCS={}
CHECKS={}
CUTS={}
UPROOT=os.path.join(DATA,'uploads')
UPID_RE=re.compile(r'^[0-9a-f]{32}$')
UP_EXTS=('.zip','.mp4','.mkv')
VID_EXTS=('.mp4','.mkv','.avi','.mov','.ts','.flv','.wmv')

# ---------- 鉴权中间件：全部 /api 仅管理员可用（/api/auth 放行） ----------
AUDIT_SKIP={'/api/upload/chunk','/api/upload/init','/api/upload/status'}
@app.middleware('http')
async def auth_guard(request, call_next):
    p=request.url.path
    if p.startswith('/api/') and not p.startswith('/api/auth/'):
        u=auth.authenticate(request)
        if not u:
            return JSONResponse({'error':'未登录或登录已过期'},status_code=401)
        if u.get('role')!='admin':
            return JSONResponse({'error':'仅管理员可使用本系统'},status_code=403)
        request.state.user=u
        if request.method in ('POST','PUT','DELETE') and p not in AUDIT_SKIP:
            db.audit(u['username'],'%s %s'%(request.method,p),str(request.url.query or ''))
    return await call_next(request)

# ---------- 登录/会话 ----------
@app.post('/api/auth/login')
async def api_login(req: Request):
    b=await req.json()
    un=(b.get('username') or '').strip(); pw=b.get('password') or ''
    if not un or not pw: return JSONResponse({'error':'请输入用户名和密码'},status_code=400)
    info,err=auth.center_login(un,pw)
    if err: return JSONResponse({'error':err},status_code=401)
    if info['role']!='admin':
        return JSONResponse({'error':'仅管理员可登录本系统（当前角色：%s）'%info['role']},status_code=403)
    u=db.upsert_user(info['username'],info['display_name'],info['role'],info['org_code'])
    tok=auth.issue_token(u)
    db.audit(u['username'],'login','委托用户中心登录')
    resp=JSONResponse({'token':tok,'user':auth.public_user(u)})
    resp.set_cookie('ss_token',tok,max_age=43200,httponly=False,samesite='lax')
    return resp
@app.get('/api/auth/me')
def api_me(req: Request):
    u=auth.authenticate(req)
    if not u: return JSONResponse({'error':'未登录'},status_code=401)
    return {'user':auth.public_user(u)}
@app.post('/api/auth/logout')
def api_logout():
    resp=JSONResponse({'ok':True})
    resp.delete_cookie('ss_token')
    return resp
@app.get('/api/audit')
def api_audit(limit: int = 300):
    return {'items':db.list_audit(min(limit,2000))}


def kill_tree(proc):
    # Windows 下 terminate() 只杀父进程，ffmpeg 等子进程会成孤儿继续占内存/显存；用 taskkill /T 杀整棵树
    if proc is None:
        return
    try:
        if proc.poll() is None:
            subprocess.run(['taskkill', '/F', '/T', '/PID', str(proc.pid)], capture_output=True)
    except Exception:
        pass

db.recover_stale()
def cfg():
    return json.load(open(CFGF,encoding='utf-8-sig'))
def save_cfg(c):
    json.dump(c,open(CFGF,'w',encoding='utf-8'),ensure_ascii=False,indent=1)
def sources_dir():
    d=cfg().get('sources_dir') or os.path.join(DATA,'sources')
    os.makedirs(d,exist_ok=True); return d
def libraries_root():
    d=cfg().get('libraries_root') or os.path.join(DATA,'libraries')
    os.makedirs(d,exist_ok=True); return d
def lib_clips_dir(lid):
    d=os.path.join(libraries_root(),'lib_%d'%lid)
    os.makedirs(d,exist_ok=True); return d
@app.get('/api/config')
def api_cfg_get():
    c=cfg(); k=c.get('ai',{})
    k['api_key']='***' if k.get('api_key') else ''
    return {'lib_dir':c.get('lib_dir'),'out_dir':c.get('out_dir'),'ai':k,
            'has_key':bool(c.get('ai',{}).get('api_key')),
            'media_dirs':c.get('media_dirs') or []}
@app.post('/api/config')
async def api_cfg_set(req: Request):
    b=await req.json(); c=cfg()
    for k in ('lib_dir','out_dir'):
        if b.get(k): c[k]=b[k]
    ai=b.get('ai',{})
    if not c.get('ai'): c['ai']={}
    for k in ('api_base','model'):
        if ai.get(k): c['ai'][k]=ai[k]
    if ai.get('api_key') and ai['api_key']!='***': c['ai']['api_key']=ai['api_key']
    if isinstance(b.get('media_dirs'),list):
        c['media_dirs']=[str(x).strip() for x in b['media_dirs'] if str(x).strip()]
    save_cfg(c)
    return {'saved':True}

# ---------- 外挂媒体资源库：扫描 + 引用式入库 ----------
MEDIA_SCAN_EXTS=VID_EXTS+('.zip',)
def _normcase(p): return os.path.normcase(os.path.normpath(os.path.abspath(p)))
def _scan_media(dirpath,depth=3,cap=2000):
    out=[]
    for root,dirs,files in os.walk(dirpath):
        rel_depth=len(os.path.relpath(root,dirpath).split(os.sep))
        if os.path.relpath(root,dirpath)=='.': rel_depth=0
        if rel_depth>=depth:
            dirs[:] = []
        dirs[:] = [d for d in dirs if not d.startswith('.')]
        for f in files:
            if f.startswith('.'): continue
            fp=os.path.join(root,f)
            if os.path.splitext(f)[1].lower() not in MEDIA_SCAN_EXTS: continue
            try: sz=os.path.getsize(fp); mt=int(os.path.getmtime(fp))
            except OSError: continue
            out.append({'path':fp,'name':f,'size':sz,'mtime':mt})
            if len(out)>=cap: return out
    return out
@app.get('/api/media/list')
def api_media_list(dir: str = ''):
    dirs=[d for d in (cfg().get('media_dirs') or []) if d]
    if not dir or dir not in dirs:
        if dir and os.path.isdir(dir): pass  # 允许扫描任意存在的目录（管理员）
        elif dirs: dir=dirs[0]
        else: return {'dirs':[], 'current':'', 'items':[]}
    if not os.path.isdir(dir): return {'dirs':dirs,'current':dir,'error':'目录不存在'}
    files=_scan_media(dir)
    reg={_normcase(s['path']):s for s in db.list_sources()}
    items=[]
    for f in sorted(files,key=lambda x:-x['mtime']):
        r=reg.get(_normcase(f['path']))
        items.append({'path':f['path'],'name':f['name'],'size':f['size'],'mtime':f['mtime'],
                      'in_db':bool(r),'src_id':r['id'] if r else None,
                      'lib_id':r['lib_id'] if r else None})
    return {'dirs':dirs,'current':dir,'items':items}
@app.post('/api/media/import')
async def api_media_import(req: Request):
    b=await req.json()
    lid=int(b.get('lib_id') or 0)  # 可选：导入后关联到该片库
    if lid and not db.get_library(lid): return JSONResponse({'error':'片库不存在'},status_code=404)
    paths=b.get('paths') or []
    if not paths: return JSONResponse({'error':'未选择文件'},status_code=400)
    sroot=sources_dir()
    reg={_normcase(s['path']) for s in db.list_all_sources()}
    added,skipped,extracted,new_ids=0,[],0,[]
    for p in paths:
        p=os.path.normpath(str(p))
        if not os.path.exists(p): skipped.append(p+' (文件不存在)'); continue
        ext=os.path.splitext(p)[1].lower()
        if ext=='.zip':
            # zip：抽取内部视频到片源库（与上传流程一致），zip 本体不删
            try:
                with zipfile.ZipFile(p) as z:
                    for zi in z.infolist():
                        if zi.is_dir(): continue
                        bn=os.path.basename(zi.filename)
                        if not bn or bn.startswith('.') or not bn.lower().endswith(VID_EXTS): continue
                        try: bn.encode('cp437')
                        except Exception: pass
                        else:
                            for enc in ('utf-8','gbk'):
                                try: bn=zi.filename.encode('cp437').decode(enc); break
                                except Exception: continue
                        bn=os.path.basename(bn)
                        fp=_unique_dest(sroot,bn)
                        with z.open(zi) as src, open(fp,'wb') as out: shutil.copyfileobj(src,out,1024*1024)
                        new_ids.append(_register_video(fp,None)); added+=1; extracted+=1
            except Exception as e:
                skipped.append(os.path.basename(p)+' (zip 解压失败: %s)'%str(e)[:80])
        elif ext in VID_EXTS:
            if _normcase(p) in reg:
                skipped.append(os.path.basename(p)+' (已入库)'); continue
            new_ids.append(_register_video(p,None)); added+=1
        else:
            skipped.append(os.path.basename(p)+' (不支持的格式)')
    if lid and new_ids:
        ids=set(db.list_lib_source_ids(lid))|set(new_ids)
        db.set_lib_sources(lid,sorted(ids))
    db.audit(req.state.user['username'],'media_import','%d 个登记到片源库(%d zip 抽取, 关联 lib%s)'%(added,extracted,lid or '-'))
    return {'added':added,'extracted':extracted,'skipped':skipped}

# ---------- 分片（短片产物，物理文件在片库文件夹） ----------
@app.get('/api/clips/{lid}')
def api_clips(lid: int):
    if not db.get_library(lid): return JSONResponse({'error':'not found'},status_code=404)
    return {'items':db.list_clips(lid)}
@app.delete('/api/clips/{cid}')
def api_clip_del(cid: int):
    # 删除分片 = 硬删除短片文件；源视频不做任何删除
    c=db.get_clip(cid)
    if not c: return JSONResponse({'error':'not found'},status_code=404)
    p=c['path']
    if os.path.exists(p):
        try: os.remove(p)
        except OSError as e: return JSONResponse({'error':'文件删除失败：%s'%str(e)[:150]},status_code=500)
    db.delete_clip(cid)
    return {'deleted':True,'path':p}
@app.get('/api/library')
def api_library():
    lib=cfg()['lib_dir']
    exts=('.mkv','.mp4','.avi','.mov','.ts','.flv','.wmv')
    items=[]
    if os.path.isdir(lib):
        for f in sorted(os.listdir(lib)):
            if f.lower().endswith(exts):
                items.append({'path':os.path.join(lib,f),'name':f})
    return {'items':items,'sources':db.list_sources(),'checks':db.list_checks()}
@app.get('/api/probe')
def api_probe(path: str):
    exe=find_ffmpeg(); info=probe(path,exe)
    return {'fps':info['fps'],'dur':round(info['dur'],1),'w':info['w'],'h':info['h'],'audio':info['audio']}
@app.get('/api/thumb')
def api_thumb(path: str):
    exe=find_ffmpeg()
    fp=os.path.join(tempfile.gettempdir(),'thumb.jpg')
    subprocess.run([exe,'-y','-ss','60','-i',path,'-frames:v','1','-vf','scale=320:-2',fp],capture_output=True)
    if not os.path.exists(fp):
        subprocess.run([exe,'-y','-i',path,'-frames:v','1','-vf','scale=320:-2',fp],capture_output=True)
    if os.path.exists(fp): return FileResponse(fp,media_type='image/jpeg')
    return JSONResponse({'error':'no thumb'},status_code=404)
import urllib.request
def b64frame(path,frac):
    exe=find_ffmpeg(); r=probe(path,exe)
    t=max(1.0,r['dur']*frac)
    fp=os.path.join(tempfile.gettempdir(),'idf_%d.jpg'%int(frac*1000))
    subprocess.run([exe,'-y','-ss','%.2f'%t,'-i',path,'-frames:v','1','-vf','scale=640:-2',fp],capture_output=True)
    if not os.path.exists(fp): return None
    b=base64.b64encode(open(fp,'rb').read()).decode(); os.remove(fp)
    return 'data:image/jpeg;base64,'+b
@app.post('/api/identify')
async def api_identify(req: Request):
    b=await req.json(); path=b['path']
    ai=cfg().get('ai',{})
    if not ai.get('api_key') or not ai.get('api_base') or not ai.get('model'):
        return JSONResponse({'error':'AI 未配置：请先在设置里填 api_base / api_key / model'},status_code=400)
    imgs=[b64frame(path,f) for f in (0.05,0.25,0.5)]
    imgs=[x for x in imgs if x]
    if not imgs: return JSONResponse({'error':'无法抽帧'},status_code=400)
    content=[{'type':'text','text':'识别这是哪部电影/剧集。返回 JSON：{"title":"片名(中文或原文)","year":"年份(未知填未知)","confidence":"high/mid/low","note":"一句话画面描述"}。只返回 JSON。'}]
    for u in imgs: content.append({'type':'image_url','image_url':{'url':u}})
    body=json.dumps({'model':ai['model'],'messages':[{'role':'user','content':content}]}).encode()
    req2=urllib.request.Request(ai['api_base'].rstrip('/')+'/chat/completions',data=body,headers={'Content-Type':'application/json','Authorization':'Bearer '+ai['api_key']})
    try:
        with urllib.request.urlopen(req2,timeout=120) as resp:
            d=json.loads(resp.read().decode())
        txt=d['choices'][0]['message']['content']
        m=re.search(r'\{.*\}',txt,re.S)
        return {'info':json.loads(m.group(0)) if m else {'title':'解析失败','note':txt[:200]}}
    except Exception as e:
        return JSONResponse({'error':str(e)[:300]},status_code=500)
import re as _re
@app.post('/api/analyze')
async def api_analyze(req: Request):
    b=await req.json(); video=os.path.normpath(b['path'])
    if not os.path.exists(video): return JSONResponse({'error':'not found'},status_code=404)
    exe=find_ffmpeg(); info=probe(video,exe)
    sid=db.add_source(video,os.path.basename(video),info['fps'],info['dur'],info['w'],info['h'],json.dumps(info['audio']))
    outdir=os.path.join(DATA,'src_'+str(sid)); os.makedirs(outdir,exist_ok=True)
    db.set_source(sid,status='scanning',progress='启动...')
    proc=subprocess.Popen([PY,os.path.join(ROOT,'runner.py'),str(sid),video,outdir],stdout=open(os.path.join(outdir,'runner.log'),'w',encoding='utf-8'),stderr=subprocess.STDOUT)
    PROCS[sid]=proc
    return {'started':True,'src_id':sid}
@app.post('/api/stop')
async def api_stop(req: Request):
    b=await req.json(); sid=b['src_id']
    proc=PROCS.pop(sid,None)
    kill_tree(proc)
    s=db.get_source(sid)
    if s and s.get('proxy_path') and os.path.exists(s['proxy_path']):
        # 停止时代理可能是残缺文件，删掉防止下次被"复用"
        try: os.remove(s['proxy_path'])
        except OSError: pass
    db.set_source(sid,status='stopped',progress='用户停止')
    return {'stopped':True}
@app.get('/api/status/{sid}')
def api_status(sid: int):
    p=PROCS.get(sid)
    if p is not None and p.poll() is not None:
        PROCS.pop(sid,None)
    s=db.get_source(sid)
    outdir=os.path.join(DATA,'src_'+str(sid)); log=''
    lp=os.path.join(outdir,'scan.log')
    if os.path.exists(lp):
        lines=open(lp,encoding='utf-8',errors='ignore').read().strip().split('\n')
        log=lines[-1] if lines else ''
    return {'source':s,'log_tail':log,'running':bool(p and p.poll() is None)}
@app.get('/api/playfile/{sid}')
def api_playfile(sid: int):
    s=db.get_source(sid)
    if not s: return JSONResponse({'error':'not found'},status_code=404)
    pp=s.get('proxy_path')
    if pp and os.path.exists(pp):
        return FileResponse(pp,media_type='video/mp4')
    return FileResponse(s['path'],media_type='video/x-matroska' if s['path'].endswith('.mkv') else 'video/mp4')

@app.get('/api/segments/{sid}')
def api_segments(sid: int):
    return {'segments':db.get_segments(sid),'source':db.get_source(sid)}
@app.put('/api/segment/{segid}')
async def api_update(segid: int, req: Request):
    b=await req.json(); db.update_segment(segid,b['start'],b['end']); return {'updated':True}
@app.post('/api/segment/{segid}/accept')
async def api_accept(segid: int, req: Request):
    b=await req.json(); db.set_accepted(segid,b['accepted']); return {'saved':True}
@app.get('/api/vfile')
def api_vfile(path: str):
    if not os.path.exists(path): return JSONResponse({'error':'not found'},status_code=404)
    return FileResponse(path,media_type='video/x-matroska' if path.endswith('.mkv') else 'video/mp4')

@app.get('/api/video/{sid}')
def api_video(sid: int):
    s=db.get_source(sid)
    if not s: return JSONResponse({'error':'not found'},status_code=404)
    return FileResponse(s['path'],media_type='video/x-matroska' if s['path'].endswith('.mkv') else 'video/mp4')
@app.post('/api/cut/stop')
async def api_cut_stop(req: Request):
    b=await req.json(); sid=b.get('sid')
    p=CUTS.pop(sid,None)
    kill_tree(p)
    cfp=os.path.join(DATA,'src_%d'%sid,'cut.json')
    st={}
    if os.path.exists(cfp):
        try: st=json.load(open(cfp,encoding='utf-8'))
        except Exception: st={}
    st['running']=False; st['finished']=True; st['stopped']=True
    st['msg']='用户停止'; st['ts']=datetime.datetime.now().isoformat(timespec='seconds')
    json.dump(st,open(cfp,'w',encoding='utf-8'),ensure_ascii=False)
    return {'stopped':True}

@app.post('/api/cut/{sid}')
def api_cut(sid: int):
    s=db.get_source(sid)
    if not s: return JSONResponse({'error':'not found'},status_code=404)
    segs=[x for x in db.get_segments(sid) if x['accepted']]
    if not segs: return JSONResponse({'error':'no accepted segments'},status_code=400)
    old=CUTS.get(sid)
    if old is not None and old.poll() is not None:
        CUTS.pop(sid,None)
    if CUTS.get(sid) is not None: return {'running':True}
    outdir=cfg()['out_dir']; os.makedirs(outdir,exist_ok=True)
    sdir=os.path.join(DATA,'src_%d'%sid); os.makedirs(sdir,exist_ok=True)
    env=dict(os.environ); env['PYTHONIOENCODING']='utf-8'
    p=subprocess.Popen([PY,os.path.join(ROOT,'cut_runner.py'),str(sid)],stdout=open(os.path.join(sdir,'cut.log'),'w',encoding='utf-8'),stderr=subprocess.STDOUT,env=env)
    CUTS[sid]=p
    return {'started':True,'total':len(segs),'outdir':outdir}
@app.get('/api/cut/status/{sid}')
def api_cut_status(sid: int):
    p=CUTS.get(sid)
    if p is not None and p.poll() is not None:
        CUTS.pop(sid,None)
        p=None
    running=bool(p and p.poll() is None)
    st=None
    cfp=os.path.join(DATA,'src_%d'%sid,'cut.json')
    if os.path.exists(cfp):
        try: st=json.load(open(cfp,encoding='utf-8'))
        except Exception: st=None
    return {'running':running,'state':st}
@app.post('/api/export/{sid}')
def api_export(sid: int):
    import zipfile
    libs=db.list_source_libs(sid)
    clips=[c for c in (db.list_clips(libs[0]['id']) if libs else []) if c['src_id']==sid]
    outdir=(os.path.dirname(clips[0]['path']) if clips else cfg().get('out_dir',''))
    os.makedirs(outdir,exist_ok=True)
    zfp=os.path.join(outdir,'export_src%d.zip'%sid)
    with zipfile.ZipFile(zfp,'w',zipfile.ZIP_STORED) as z:
        for c in clips:
            if os.path.exists(c['path']): z.write(c['path'],c['tag']+'.mp4')
    return FileResponse(zfp,media_type='application/zip',filename='split_export_src%d.zip'%sid)
@app.post('/api/libcheck')
async def api_libcheck_start(req: Request):
    b=await req.json(); path=os.path.normpath(b.get('path',''))
    if not os.path.exists(path): return JSONResponse({'error':'file not found'},status_code=404)
    old=CHECKS.get(path)
    if old is not None and old.poll() is not None:
        CHECKS.pop(path,None)
    old=CHECKS.get(path)
    if old is not None: return {'running':True}
    ckd=check_dir(path); os.makedirs(ckd,exist_ok=True)
    # 清掉上一轮的报告/进度，避免新检片被旧产物干扰（running+旧报告会让卡死守卫失效）
    for f in ('report.json','progress.json','progress.txt'):
        try: os.remove(os.path.join(ckd,f))
        except OSError: pass
    db.set_check(path,os.path.basename(path),'running',ckd,'{}')
    env=dict(os.environ); env['PYTHONIOENCODING']='utf-8'
    p=subprocess.Popen([PY,os.path.join(ROOT,'libcheck.py'),path],stdout=open(os.path.join(ckd,'check.log'),'w',encoding='utf-8'),stderr=subprocess.STDOUT,env=env)
    CHECKS[path]=p
    return {'started':True}
@app.get('/api/libcheck/status')
def api_libcheck_status(path: str):
    path=os.path.normpath(path)
    ckd=check_dir(path); prog=''
    p=CHECKS.get(path)
    if p is not None and p.poll() is not None:
        CHECKS.pop(path,None)
    pp=os.path.join(ckd,'progress.txt')
    if os.path.exists(pp):
        lines=[x for x in open(pp,encoding='utf-8',errors='ignore').read().strip().split('\n') if x.strip()]
        prog=lines[-1] if lines else ''
    row=db.get_check(path)
    running=(p is not None and p.poll() is None)
    if not running and row and row['verdict']=='running' and not os.path.exists(os.path.join(ckd,'report.json')):
        # 子进程已退出但 verdict 仍挂 running（异常崩溃没写报告）：标 error 防止 UI 永久卡"检测中"
        db.set_check(path,os.path.basename(path),'error',ckd,
            json.dumps({'error':'检片子进程异常退出（未产出报告）'},ensure_ascii=False))
        row=db.get_check(path)
    rep=None
    rp=os.path.join(ckd,'report.json')
    if os.path.exists(rp):
        try: rep=json.load(open(rp,encoding='utf-8'))
        except Exception: rep=None
    pstate=None
    pjf=os.path.join(ckd,'progress.json')
    if os.path.exists(pjf):
        try: pstate=json.load(open(pjf,encoding='utf-8'))
        except Exception: pstate=None
    running=bool(path in CHECKS and CHECKS[path].poll() is None)
    return {'running':running,'progress':prog,'pstate':pstate,'verdict':(row or {}).get('verdict'),'report':rep}
@app.get('/api/libcheck/report')
def api_libcheck_report(path: str):
    path=os.path.normpath(path)
    rp=os.path.join(check_dir(path),'report.json')
    if not os.path.exists(rp): return JSONResponse({'error':'no report'},status_code=404)
    return FileResponse(rp,media_type='application/json',filename='libcheck_report.json')
@app.get('/api/libcheck/frame')
def api_libcheck_frame(path: str, f: str):
    path=os.path.normpath(path)
    ckd=os.path.normpath(check_dir(path)); fp=os.path.normpath(os.path.join(ckd,f))
    if not fp.startswith(ckd+os.sep) or not os.path.exists(fp): return JSONResponse({'error':'no frame'},status_code=404)
    return FileResponse(fp,media_type='image/jpeg')
@app.post('/api/libcheck/stop')
async def api_libcheck_stop(req: Request):
    b=await req.json(); path=os.path.normpath(b.get('path',''))
    p=CHECKS.pop(path,None)
    kill_tree(p)
    db.set_check(path,os.path.basename(path),'stopped',check_dir(path),'{"error":"用户停止"}')
    return {'stopped':True}

# ---------- 片库管理 ----------
@app.get('/api/libraries')
def api_libraries():
    libs=db.list_libraries()
    for l in libs:
        l['cover']=db.first_source_path(l['id'])
    return {'items':libs}
@app.post('/api/libraries')
async def api_lib_add(req: Request):
    b=await req.json()
    name=(b.get('name') or '').strip()
    if not name: return JSONResponse({'error':'片库名不能为空'},status_code=400)
    typ=b.get('type') or 'movie'
    if typ not in ('movie','tv'): return JSONResponse({'error':'影片类型无效'},status_code=400)
    lid=db.add_library(name,(b.get('desc') or '').strip(),typ,req.state.user['username'])
    if isinstance(b.get('source_ids'),list):
        db.set_lib_sources(lid,[int(x) for x in b['source_ids'] if str(x).isdigit()])
    return {'id':lid}
@app.put('/api/libraries/{lid}')
async def api_lib_edit(lid: int, req: Request):
    if not db.get_library(lid): return JSONResponse({'error':'not found'},status_code=404)
    b=await req.json(); kw={}
    if b.get('name'): kw['name']=b['name'].strip()
    if 'desc' in b: kw['desc']=(b.get('desc') or '').strip()
    if b.get('type') in ('movie','tv'): kw['type']=b['type']
    db.update_library(lid,**kw)
    if isinstance(b.get('source_ids'),list):
        db.set_lib_sources(lid,[int(x) for x in b['source_ids'] if str(x).isdigit()])
    return {'updated':True}
@app.delete('/api/libraries/{lid}')
def api_lib_del(lid: int):
    if not db.get_library(lid): return JSONResponse({'error':'not found'},status_code=404)
    db.del_library(lid)
    return {'deleted':True}
@app.post('/api/libraries/{lid}/ai_desc')
async def api_lib_ai_desc(lid: int, req: Request):
    l=db.get_library(lid)
    if not l: return JSONResponse({'error':'not found'},status_code=404)
    b=await req.json()
    name=(b.get('name') or l['name']).strip()
    desc=(b.get('desc') if b.get('desc') is not None else l['desc'] or '').strip()
    ai=cfg().get('ai',{})
    if not ai.get('api_key') or not ai.get('api_base') or not ai.get('model'):
        return JSONResponse({'error':'AI 未配置：请先在设置里填 api_base / api_key / model'},status_code=400)
    typ='电视剧（可多集片源）' if l['type']=='tv' else '电影（单部片源）'
    prompt=('你是一名影视资料编辑。请根据下面的片库名称、影片类型和现有介绍，重写一段「片源介绍」。\n'
        '要求：\n'
        '1. 中文，不超过 300 字；\n'
        '2. 内容包含：题材/类型定位、剧情或内容概要、片源形态与价值点（如 4K、多集、画质特点等，仅依据现有信息，不要虚构）；\n'
        '3. 不要编造奖项、评分、票房等无法核实的信息；\n'
        '4. 只返回介绍正文本身，不要标题、引号或任何解释。\n\n'
        '片库名称：'+name+'\n影片类型：'+typ+'\n现有介绍：'+(desc or '（无，请根据片库名称合理撰写，不得虚构具体情节细节）'))
    body=json.dumps({'model':ai['model'],'messages':[{'role':'user','content':prompt}]}).encode()
    rq=urllib.request.Request(ai['api_base'].rstrip('/')+'/chat/completions',data=body,
        headers={'Content-Type':'application/json','Authorization':'Bearer '+ai['api_key']})
    try:
        with urllib.request.urlopen(rq,timeout=120) as resp:
            d=json.loads(resp.read().decode())
        txt=(d['choices'][0]['message']['content'] or '').strip()
        txt=re.sub(r'^["「『]+|["」』]+$','',txt).strip()
        if len(txt)>320: txt=txt[:300]+'…'
        db.audit(req.state.user['username'],'ai_desc','lib%d %s'%(lid,name))
        return {'desc':txt}
    except Exception as e:
        return JSONResponse({'error':'AI 调用失败：%s'%str(e)[:200]},status_code=500)
@app.get('/api/libraries/{lid}')
def api_lib_detail(lid: int):
    l=db.get_library(lid)
    if not l: return JSONResponse({'error':'not found'},status_code=404)
    return {'library':l,'sources':db.list_lib_sources_full(lid),'checks':db.list_checks(),
            'clips':db.list_clips(lid),'assoc_ids':db.list_lib_source_ids(lid)}
@app.post('/api/libraries/{lid}/import')
def api_lib_import(lid: int):
    # 把片库目录里尚未入库的视频文件登记到片源库并关联到该片库
    l=db.get_library(lid)
    if not l: return JSONResponse({'error':'not found'},status_code=404)
    lib=cfg()['lib_dir']; added=[]; new_ids=[]
    if os.path.isdir(lib):
        known={_normcase(s['path']) for s in db.list_all_sources()}
        for f in sorted(os.listdir(lib)):
            fp=os.path.join(lib,f)
            if f.lower().endswith(VID_EXTS) and _normcase(fp) not in known:
                new_ids.append(db.add_source(fp,f,None,None,None,None,'[]'))
                added.append(f)
    ids=set(db.list_lib_source_ids(lid))|set(new_ids)
    db.set_lib_sources(lid,sorted(ids))
    return {'added':added}

# ---------- 分片断点续传上传（支持 4K 大文件，zip/mp4/mkv） ----------
def _updir(uid):
    if not UPID_RE.match(uid or ''): return None
    d=os.path.join(UPROOT,uid)
    return d if os.path.isdir(d) else None
def _unique_dest(directory,filename):
    fp=os.path.join(directory,filename)
    if not os.path.exists(fp): return fp
    stem,ext=os.path.splitext(filename); i=1
    while True:
        fp=os.path.join(directory,'%s(%d)%s'%(stem,i,ext))
        if not os.path.exists(fp): return fp
        i+=1
def _register_video(fp,lib_id):
    fp=os.path.normpath(fp)
    info={'fps':None,'dur':None,'w':None,'h':None,'audio':[]}
    try:
        exe=find_ffmpeg(); info=probe(fp,exe)
    except Exception:
        pass  # 残缺/无法解析的文件也先登记，分辨率时长留空
    return db.add_source(fp,os.path.basename(fp),info.get('fps'),info.get('dur'),info.get('w'),info.get('h'),json.dumps(info.get('audio') or []),lib_id=lib_id)
@app.post('/api/upload/init')
async def api_up_init(req: Request):
    b=await req.json()
    lid=int(b.get('lib_id') or 0)  # 可选：上传后自动关联到该片库
    if lid and not db.get_library(lid): return JSONResponse({'error':'片库不存在'},status_code=404)
    fn=os.path.basename(b.get('filename') or '')
    ext=os.path.splitext(fn)[1].lower()
    if ext not in UP_EXTS: return JSONResponse({'error':'仅支持 zip / mp4 / mkv'},status_code=400)
    size=int(b.get('size') or 0); chunk=int(b.get('chunk_size') or 8*1024*1024)
    if size<=0: return JSONResponse({'error':'文件大小无效'},status_code=400)
    uid=uuid.uuid4().hex
    d=os.path.join(UPROOT,uid); os.makedirs(d,exist_ok=True)
    json.dump({'lib_id':lid,'filename':fn,'size':size,'chunk_size':chunk},open(os.path.join(d,'meta.json'),'w',encoding='utf-8'))
    return {'upload_id':uid,'received':[],'chunks':math.ceil(size/chunk)}
@app.get('/api/upload/status')
def api_up_status(upload_id: str):
    d=_updir(upload_id)
    if not d: return JSONResponse({'error':'upload not found'},status_code=404)
    got=sorted(int(f.split('_')[1]) for f in os.listdir(d) if f.startswith('chunk_'))
    return {'received':got}
@app.post('/api/upload/chunk')
async def api_up_chunk(upload_id: str, index: int, req: Request):
    d=_updir(upload_id)
    if not d: return JSONResponse({'error':'upload not found'},status_code=404)
    body=await req.body()
    with open(os.path.join(d,'chunk_%d'%index),'wb') as f: f.write(body)
    return {'ok':True,'bytes':len(body)}
@app.post('/api/upload/complete')
async def api_up_complete(req: Request):
    b=await req.json()
    d=_updir(b.get('upload_id') or '')
    if not d: return JSONResponse({'error':'upload not found'},status_code=404)
    meta=json.load(open(os.path.join(d,'meta.json'),encoding='utf-8'))
    size=meta['size']; cs=meta['chunk_size']; total=math.ceil(size/cs)
    got={int(f.split('_')[1]) for f in os.listdir(d) if f.startswith('chunk_')}
    missing=[i for i in range(total) if i not in got]
    if missing: return JSONResponse({'error':'分片缺失','missing':missing[:50]},status_code=400)
    sroot=sources_dir()
    dest=_unique_dest(sroot,meta['filename'])
    with open(dest,'wb') as out:
        for i in range(total):
            with open(os.path.join(d,'chunk_%d'%i),'rb') as f: shutil.copyfileobj(f,out,1024*1024)
    lid=meta.get('lib_id') or 0; ext=os.path.splitext(dest)[1].lower()
    src_ids=[]
    if ext=='.zip':
        # zip 片源：抽取内部视频文件作为多集片源
        with zipfile.ZipFile(dest) as z:
            for zi in z.infolist():
                if zi.is_dir(): continue
                bn=os.path.basename(zi.filename)
                if not bn or bn.startswith('.') or not bn.lower().endswith(VID_EXTS): continue
                # zip 内中文文件名按 cp437 误标时恢复 utf-8/gbk
                try: bn.encode('cp437')
                except Exception: pass
                else:
                    for enc in ('utf-8','gbk'):
                        try: bn=zi.filename.encode('cp437').decode(enc); break
                        except Exception: continue
                bn=os.path.basename(bn)
                fp=_unique_dest(sroot,bn)
                with z.open(zi) as src, open(fp,'wb') as out: shutil.copyfileobj(src,out,1024*1024)
                src_ids.append(_register_video(fp,None))
        try: os.remove(dest)
        except OSError: pass
    else:
        src_ids.append(_register_video(dest,None))
    if lid:
        ids=set(db.list_lib_source_ids(lid))|set(src_ids)
        db.set_lib_sources(lid,sorted(ids))
    shutil.rmtree(d,ignore_errors=True)
    db.audit(req.state.user['username'],'upload',os.path.basename(dest)+' -> sources(%s)'%('lib%d'%lid if lid else '未关联'))
    return {'files':len(src_ids),'src_ids':src_ids}

# ---------- 片源库（源长影片集中管理） ----------
@app.get('/api/sources/all')
def api_sources_all():
    items=[]
    for s in db.list_all_sources():
        d=dict(s)
        try: d['size']=os.path.getsize(s['path']) if os.path.exists(s['path']) else None
        except OSError: d['size']=None
        d['exists']=os.path.exists(s['path'])
        items.append(d)
    return {'items':items}
@app.delete('/api/sources/{sid}')
def api_source_del(sid: int, hard: int = 0):
    # 源片管理删除：hard=1 物理删除视频文件（二次确认后调用）；否则仅解除登记
    s=db.get_source(sid)
    if not s: return JSONResponse({'error':'not found'},status_code=404)
    p=s['path']
    if hard:
        try:
            if os.path.exists(p): os.remove(p)
        except OSError as e:
            return JSONResponse({'error':'文件删除失败：%s'%str(e)[:150]},status_code=500)
    db.delete_source(sid)
    return {'deleted':True,'hard':bool(hard),'path':p}
@app.put('/api/sources/{sid}/meta')
async def api_source_meta(sid: int, req: Request):
    s=db.get_source(sid)
    if not s: return JSONResponse({'error':'not found'},status_code=404)
    b=await req.json()
    db.update_source_meta(sid,(b.get('title') or '').strip(),(b.get('country') or '').strip(),(b.get('genre') or '').strip())
    return {'updated':True}
@app.post('/api/sources/{sid}/rename')
async def api_source_rename(sid: int, req: Request):
    # 物理重命名：磁盘文件直接改名，登记路径同步更新
    s=db.get_source(sid)
    if not s: return JSONResponse({'error':'not found'},status_code=404)
    b=await req.json()
    new_name=(b.get('new_name') or '').strip()
    if not new_name or new_name in ('.','..') or any(x in new_name for x in '\\/:*?"<>|'):
        return JSONResponse({'error':'文件名不合法'},status_code=400)
    old_ext=os.path.splitext(s['path'])[1].lower()
    if os.path.splitext(new_name)[1].lower()!=old_ext:
        new_name+=old_ext  # 保持扩展名不变
    d=os.path.dirname(s['path'])
    new_path=os.path.join(d,new_name)
    if _normcase(new_path)!=_normcase(s['path']) and os.path.exists(new_path):
        return JSONResponse({'error':'目标文件名已存在：%s'%new_name},status_code=400)
    try:
        os.rename(s['path'],new_path)
    except OSError as e:
        return JSONResponse({'error':'重命名失败：%s'%str(e)[:150]},status_code=500)
    db.rename_source_path(sid,new_path,new_name)
    db.audit(req.state.user['username'],'source_rename','%s -> %s'%(os.path.basename(s['path']),new_name))
    return {'renamed':True,'path':new_path,'name':new_name}

app.mount('/', StaticFiles(directory=os.path.join(ROOT,'..','frontend'),html=True), name='ui')
