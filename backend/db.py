import sqlite3, os, json, datetime
DB=os.path.join(os.path.dirname(os.path.abspath(__file__)),'..','data','splitstudio.db')
def _now(): return datetime.datetime.now().isoformat(timespec='seconds')
def migrate():
    c=conn()
    cols=[r[1] for r in c.execute('PRAGMA table_info(sources)')]
    if 'lib_id' not in cols: c.execute('ALTER TABLE sources ADD COLUMN lib_id INTEGER')
    c.execute('CREATE TABLE IF NOT EXISTS libraries(id INTEGER PRIMARY KEY, name TEXT NOT NULL, desc TEXT DEFAULT "", type TEXT DEFAULT "movie", created_by TEXT DEFAULT "", created_at TEXT, updated_at TEXT, deleted_at TEXT)')
    c.execute('CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT UNIQUE, display_name TEXT DEFAULT "", role TEXT DEFAULT "user", org_code TEXT DEFAULT "", created_at TEXT, last_login TEXT, deleted_at TEXT)')
    c.execute('CREATE TABLE IF NOT EXISTS audit_log(id INTEGER PRIMARY KEY, ts TEXT, username TEXT, action TEXT, detail TEXT)')
    c.execute('CREATE TABLE IF NOT EXISTS lib_sources(lib_id INT, src_id INT, PRIMARY KEY(lib_id,src_id))')
    c.execute('CREATE TABLE IF NOT EXISTS clips(id INTEGER PRIMARY KEY, lib_id INT, src_id INT, path TEXT UNIQUE, tag TEXT, start REAL, end REAL, dur REAL, size INT, created_at TEXT)')
    # 迁移：片源元数据列（标题/国家/影片类型）
    for col,ddl in (('title','TEXT DEFAULT ""'),('country','TEXT DEFAULT ""'),('genre','TEXT DEFAULT ""')):
        cols=[x[1] for x in c.execute('PRAGMA table_info(sources)')]
        if col not in cols: c.execute('ALTER TABLE sources ADD COLUMN %s %s'%(col,ddl))
    # 迁移：旧 sources.lib_id 单向归属 → lib_sources 关联表
    for r in c.execute('SELECT id,lib_id FROM sources WHERE lib_id IS NOT NULL').fetchall():
        try:
            c.execute('INSERT OR IGNORE INTO lib_sources(lib_id,src_id) VALUES(?,?)',(r['lib_id'],r['id']))
            c.execute('UPDATE sources SET lib_id=NULL WHERE id=?',(r['id'],))
        except Exception:
            pass
    c.commit(); c.close()
def conn():
    c=sqlite3.connect(DB)
    c.row_factory=sqlite3.Row
    c.execute('CREATE TABLE IF NOT EXISTS sources(id INTEGER PRIMARY KEY, path TEXT UNIQUE, name TEXT, status TEXT DEFAULT "new", fps REAL, dur REAL, w INT, h INT, audio TEXT, progress TEXT)')
    c.execute('CREATE TABLE IF NOT EXISTS segments(id INTEGER PRIMARY KEY, src_id INT, start REAL, end REAL, dur REAL, shots INT, max_persons INT, distinct_persons INT, scenes INT, V REAL, B REAL, D REAL, R REAL, flags TEXT, accepted INT DEFAULT 0)')
    c.execute('CREATE TABLE IF NOT EXISTS libchecks(path TEXT PRIMARY KEY, name TEXT, verdict TEXT, dir TEXT, summary TEXT, checked_at TEXT)')
    return c
def add_source(path,name,fps,dur,w,h,audio,lib_id=None):
    c=conn()
    cur=c.execute('INSERT OR IGNORE INTO sources(path,name,status,fps,dur,w,h,audio,lib_id) VALUES(?,?,?,?,?,?,?,?,?)',(path,name,'new',fps,dur,w,h,audio,lib_id))
    c.commit()
    row=c.execute('SELECT id FROM sources WHERE path=?',(path,)).fetchone()
    if lib_id is not None:
        c.execute('UPDATE sources SET lib_id=? WHERE id=?',(lib_id,row['id'])); c.commit()
    c.close(); return row['id']
def get_source_by_path(path):
    c=conn()
    r=c.execute('SELECT * FROM sources WHERE path=?',(path,)).fetchone()
    if not r:
        r=c.execute('SELECT * FROM sources WHERE path=?',(os.path.normpath(path),)).fetchone()
    c.close()
    return dict(r) if r else None
def get_source(sid):
    c=conn(); r=c.execute('SELECT * FROM sources WHERE id=?',(sid,)).fetchone(); c.close()
    return dict(r) if r else None
def set_source(sid,**kw):
    c=conn(); sets=','.join(k+'=?' for k in kw)
    c.execute('UPDATE sources SET '+sets+' WHERE id=?',tuple(kw.values())+(sid,)); c.commit(); c.close()
def list_sources():
    c=conn(); rows=c.execute('SELECT * FROM sources ORDER BY id DESC').fetchall(); c.close()
    return [dict(r) for r in rows]
def replace_segments(src_id,segs):
    c=conn(); c.execute('DELETE FROM segments WHERE src_id=?',(src_id,))
    for s in segs:
        c.execute('INSERT INTO segments(src_id,start,end,dur,shots,max_persons,distinct_persons,scenes,V,B,D,R,flags,accepted) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (src_id,s['start'],s['end'],s['dur'],s.get('shots',0),s.get('max_persons',0),s.get('distinct_persons',0),s.get('scenes',1),s.get('V',0),s.get('B',0),s.get('D',0),s.get('R',0),json.dumps(s.get('flags',[]),ensure_ascii=False),s.get('accepted',0)))
    c.commit(); c.close()
def get_segments(src_id):
    c=conn(); rows=c.execute('SELECT * FROM segments WHERE src_id=? ORDER BY start',(src_id,)).fetchall(); c.close()
    out=[]
    for r in rows:
        d=dict(r); d['flags']=json.loads(d['flags'] or '[]'); out.append(d)
    return out
def update_segment(sid,start,end):
    c=conn(); c.execute('UPDATE segments SET start=?,end=?,dur=? WHERE id=?',(start,end,round(end-start,2),sid)); c.commit(); c.close()
def set_accepted(sid,acc):
    c=conn(); c.execute('UPDATE segments SET accepted=? WHERE id=?',(acc,sid)); c.commit(); c.close()
def set_check(path,name,verdict,ckdir,summary):
    c=conn()
    c.execute('INSERT OR REPLACE INTO libchecks(path,name,verdict,dir,summary,checked_at) VALUES(?,?,?,?,?,?)',
        (path,name,verdict,ckdir,summary,datetime.datetime.now().isoformat(timespec='seconds')))
    c.commit(); c.close()
def get_check(path):
    c=conn(); r=c.execute('SELECT * FROM libchecks WHERE path=?',(path,)).fetchone(); c.close()
    return dict(r) if r else None
def list_checks():
    c=conn(); rows=c.execute('SELECT * FROM libchecks').fetchall(); c.close()
    return [dict(r) for r in rows]
def recover_stale():
    # 服务重启后，中断的异步任务状态清干净，避免 UI 卡在"运行中"
    migrate()
    c=conn()
    c.execute('UPDATE sources SET status=?,progress=? WHERE status IN (?,?)',
        ('stopped','服务重启中断','scanning','proxy'))
    for r in c.execute('SELECT path FROM libchecks WHERE verdict=?',('running',)).fetchall():
        c.execute('UPDATE libchecks SET verdict=?,summary=? WHERE path=?',
            ('stopped','{"error":"服务重启中断"}',r['path']))
    c.commit(); c.close()

# ---------- 用户（二级用户中心影子账号） ----------
def upsert_user(username,display_name='',role='user',org_code=''):
    c=conn()
    c.execute('INSERT INTO users(username,display_name,role,org_code,created_at,last_login) VALUES(?,?,?,?,?,?) '
        'ON CONFLICT(username) DO UPDATE SET display_name=excluded.display_name,role=excluded.role,'
        'org_code=excluded.org_code,last_login=excluded.last_login,deleted_at=NULL',
        (username,display_name,role,org_code,_now(),_now()))
    c.commit()
    r=c.execute('SELECT * FROM users WHERE username=?',(username,)).fetchone(); c.close()
    return dict(r) if r else None
def get_user(username):
    c=conn(); r=c.execute('SELECT * FROM users WHERE username=? AND deleted_at IS NULL',(username,)).fetchone(); c.close()
    return dict(r) if r else None
def get_user_by_id(uid):
    c=conn(); r=c.execute('SELECT * FROM users WHERE id=? AND deleted_at IS NULL',(uid,)).fetchone(); c.close()
    return dict(r) if r else None

# ---------- 行为日志 ----------
def audit(username,action,detail=''):
    c=conn()
    c.execute('INSERT INTO audit_log(ts,username,action,detail) VALUES(?,?,?,?)',(_now(),username,action,detail))
    c.commit(); c.close()
def list_audit(limit=300):
    c=conn(); rows=c.execute('SELECT * FROM audit_log ORDER BY id DESC LIMIT ?',(limit,)).fetchall(); c.close()
    return [dict(r) for r in rows]

# ---------- 片库 ----------
def list_libraries():
    c=conn()
    rows=c.execute('SELECT l.*, (SELECT COUNT(*) FROM lib_sources ls WHERE ls.lib_id=l.id) src_count '
        'FROM libraries l WHERE l.deleted_at IS NULL ORDER BY l.id DESC').fetchall()
    c.close(); return [dict(r) for r in rows]
def get_library(lid):
    c=conn(); r=c.execute('SELECT * FROM libraries WHERE id=? AND deleted_at IS NULL',(lid,)).fetchone(); c.close()
    return dict(r) if r else None
def add_library(name,desc,typ,created_by):
    c=conn()
    cur=c.execute('INSERT INTO libraries(name,desc,type,created_by,created_at,updated_at) VALUES(?,?,?,?,?,?)',
        (name,desc,typ,created_by,_now(),_now()))
    c.commit(); lid=cur.lastrowid; c.close(); return lid
def update_library(lid,**kw):
    c=conn(); kw['updated_at']=_now()
    sets=','.join(k+'=?' for k in kw)
    c.execute('UPDATE libraries SET '+sets+' WHERE id=?',tuple(kw.values())+(lid,)); c.commit(); c.close()
def del_library(lid):
    c=conn(); c.execute('UPDATE libraries SET deleted_at=?,updated_at=? WHERE id=?',(_now(),_now(),lid)); c.commit(); c.close()
def list_library_sources(lid):
    c=conn(); rows=c.execute('SELECT * FROM sources WHERE lib_id=? ORDER BY id DESC',(lid,)).fetchall(); c.close()
    return [dict(r) for r in rows]
def delete_source(sid):
    c=conn(); r=c.execute('SELECT path FROM sources WHERE id=?',(sid,)).fetchone()
    if not r: c.close(); return None
    p=r['path']; c.execute('DELETE FROM segments WHERE src_id=?',(sid,)); c.execute('DELETE FROM sources WHERE id=?',(sid,))
    c.commit(); c.close(); return p
def first_source_path(lid):
    c=conn(); r=c.execute('SELECT s.path FROM sources s JOIN lib_sources ls ON ls.src_id=s.id WHERE ls.lib_id=? ORDER BY s.id LIMIT 1',(lid,)).fetchone(); c.close()
    return r['path'] if r else None

# ---------- 片库 ↔ 片源关联（多对多） ----------
def set_lib_sources(lid,src_ids):
    c=conn()
    c.execute('DELETE FROM lib_sources WHERE lib_id=?',(lid,))
    for sid in src_ids:
        c.execute('INSERT OR IGNORE INTO lib_sources(lib_id,src_id) VALUES(?,?)',(lid,int(sid)))
    c.commit(); c.close()
def list_lib_source_ids(lid):
    c=conn(); rows=c.execute('SELECT src_id FROM lib_sources WHERE lib_id=? ORDER BY src_id',(lid,)).fetchall(); c.close()
    return [r['src_id'] for r in rows]
def list_lib_sources_full(lid):
    c=conn(); rows=c.execute('SELECT s.* FROM sources s JOIN lib_sources ls ON ls.src_id=s.id WHERE ls.lib_id=? ORDER BY s.id DESC',(lid,)).fetchall(); c.close()
    return [dict(r) for r in rows]
def list_source_libs(src_id):
    c=conn(); rows=c.execute('SELECT l.id,l.name FROM libraries l JOIN lib_sources ls ON ls.lib_id=l.id WHERE ls.src_id=? AND l.deleted_at IS NULL',(src_id,)).fetchall(); c.close()
    return [dict(r) for r in rows]
def list_all_sources():
    c=conn(); rows=c.execute('SELECT * FROM sources ORDER BY id DESC').fetchall(); c.close()
    out=[]
    for r in rows:
        d=dict(r); d['libs']=list_source_libs(d['id']); out.append(d)
    return out

# ---------- 分片（短片产物，物理文件在片库文件夹） ----------
def add_clip(lib_id,src_id,path,tag,start,end,dur,size):
    c=conn()
    c.execute('INSERT OR REPLACE INTO clips(lib_id,src_id,path,tag,start,end,dur,size,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
        (lib_id,src_id,path,tag,start,end,dur,size,_now()))
    c.commit(); c.close()
def list_clips(lib_id):
    c=conn(); rows=c.execute('SELECT * FROM clips WHERE lib_id=? ORDER BY tag',(lib_id,)).fetchall(); c.close()
    return [dict(r) for r in rows]
def get_clip(cid):
    c=conn(); r=c.execute('SELECT * FROM clips WHERE id=?',(cid,)).fetchone(); c.close()
    return dict(r) if r else None
def delete_clip(cid):
    c=conn(); r=c.execute('SELECT path FROM clips WHERE id=?',(cid,)).fetchone()
    if not r: c.close(); return None
    c.execute('DELETE FROM clips WHERE id=?',(cid,)); c.commit(); c.close()
    return r['path']
def max_clip_index():
    c=conn(); r=c.execute('SELECT MAX(CAST(substr(tag,5) AS INT)) m FROM clips').fetchone(); c.close()
    return (r['m'] or 0)
def update_source_meta(sid,title,country,genre):
    c=conn()
    c.execute('UPDATE sources SET title=?,country=?,genre=? WHERE id=?',(title,country,genre,sid))
    c.commit(); c.close()
def rename_source_path(sid,new_path,new_name):
    c=conn()
    c.execute('UPDATE sources SET path=?,name=? WHERE id=?',(new_path,new_name,sid))
    c.commit(); c.close()
