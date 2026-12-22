# SplitStudio 鉴权模块：二级用户中心
# 登录委托 hai-v2b 用户中心（与主系统 LocalMiniDrama 同一套）；同时支持主系统自签 JWT 直接过场
# token 三通道：Authorization Bearer / ?token= / Cookie（ss_token 优先，兼容主系统 lmd_token）
import os, json, sqlite3, hashlib, secrets, datetime
import urllib.request, http.cookiejar
import jwt

ROOT=os.path.dirname(os.path.abspath(__file__))
DATA=os.path.join(ROOT,'..','data')
CFGF=os.path.join(ROOT,'..','config.json')
KEYF=os.path.join(DATA,'auth_secret.key')

# hai-v2b 角色 -> 本系统角色（与主系统 ROLE_MAP 一致）
ROLE_MAP={'platform':'admin','admin':'admin','maker':'user','viewer':'user','source_creator':'user'}

def _cfg():
    return json.load(open(CFGF,encoding='utf-8-sig'))

def _auth_cfg():
    return _cfg().get('auth',{}) or {}

def _secret():
    if os.path.exists(KEYF):
        s=open(KEYF).read().strip()
        if s: return s
    os.makedirs(DATA,exist_ok=True)
    s=secrets.token_hex(48)
    open(KEYF,'w').write(s)
    return s

def issue_token(user):
    payload={'uid':user['id'],'role':user['role'],'username':user['username'],
             'exp':datetime.datetime.utcnow()+datetime.timedelta(hours=12)}
    return jwt.encode(payload,_secret(),algorithm='HS256')

def verify_own(token):
    import db
    try:
        p=jwt.decode(token,_secret(),algorithms=['HS256'])
    except Exception:
        return None
    u=db.get_user_by_id(p.get('uid')) if p.get('uid') else None
    if not u and p.get('username'): u=db.get_user(p['username'])
    return u

def _main_secret():
    p=_auth_cfg().get('main_secret_path','')
    if p and os.path.exists(p): return open(p).read().strip()
    return None

def verify_main(token):
    # 验证主系统 LocalMiniDrama 的 JWT（payload: uid, role）
    sec=_main_secret()
    if not sec: return None
    try: return jwt.decode(token,sec,algorithms=['HS256'])
    except Exception: return None

def _main_db_user(uid):
    # 只读查询主系统 users 表，解析影子账号资料
    p=_auth_cfg().get('main_db_path','')
    if not p or not os.path.exists(p): return None
    try:
        c=sqlite3.connect('file:%s?mode=ro'%p.replace('\\','/'),uri=True)
        c.row_factory=sqlite3.Row
        r=c.execute('SELECT * FROM users WHERE id=? AND deleted_at IS NULL',(uid,)).fetchone()
        c.close()
        return dict(r) if r else None
    except Exception:
        return None

def extract_token(request):
    h=request.headers.get('authorization','')
    if h.lower().startswith('bearer '): return h[7:].strip()
    q=request.query_params.get('token')
    if q: return q.strip()
    return request.cookies.get('ss_token') or request.cookies.get('lmd_token') or ''

def authenticate(request):
    tok=extract_token(request)
    if not tok: return None
    u=verify_own(tok)
    if u: return u
    p=verify_main(tok)
    if not p: return None
    import db
    mu=_main_db_user(p.get('uid'))
    if not mu: return None
    return db.upsert_user(mu.get('username') or '',mu.get('display_name') or '',
                          mu.get('role') or 'user',mu.get('org_code') or '')

def public_user(u):
    return {'id':u['id'],'username':u['username'],'display_name':u['display_name'],'role':u['role']}

def center_login(username,password):
    # 委托 hai-v2b 用户中心校验账号密码（HTTP 委托登录，与主系统 authService 同一模式）
    au=_auth_cfg()
    base=(au.get('center_url') or 'https://v2b.imar.xin').rstrip('/')
    cj=http.cookiejar.CookieJar()
    op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    H={'Content-Type':'application/json','x-v2b':'studio'}
    def post(path,obj):
        req=urllib.request.Request(base+path,data=json.dumps(obj).encode(),headers=H)
        with op.open(req,timeout=30) as resp: return json.loads(resp.read().decode())
    try:
        r=post('/api/auth/login',{'username':username,'password':password})
    except urllib.error.HTTPError as e:
        if e.code in (401,403,400): return None,'用户名或密码错误'
        return None,'用户中心异常：HTTP %d'%e.code
    except Exception as e:
        return None,'用户中心不可达：%s'%str(e)[:200]
    if not r.get('ok'):
        return None,'用户名或密码错误'
    choose=r.get('choose') or []
    pick=None
    for c in choose:
        if ROLE_MAP.get(c.get('role'))=='admin': pick=c; break
    if choose and not pick: pick=choose[0]
    if pick:
        try: post('/api/auth/switch',{'code':pick.get('code',''),'role':pick.get('role')})
        except Exception: pass
    try:
        with op.open(urllib.request.Request(base+'/api/me',headers=H),timeout=30) as resp:
            me=json.loads(resp.read().decode())
    except Exception:
        me={}
    role=ROLE_MAP.get(me.get('role') or (pick or {}).get('role') or 'maker','user')
    return {'username':me.get('username') or username,
            'display_name':me.get('displayName') or username,
            'role':role,'org_code':me.get('code') or ''},None
