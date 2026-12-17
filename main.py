"""Hydrova demonstration API. No live pump is connected."""
import re, os, secrets, hashlib, hmac, sqlite3, time, csv, io, asyncio, logging
from dotenv import load_dotenv
from pathlib import Path
from datetime import datetime, timezone, timedelta
from contextlib import contextmanager, asynccontextmanager
from typing import Literal
from fastapi import FastAPI, HTTPException, Depends, Header
from fastapi.responses import FileResponse, Response
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials, APIKeyHeader
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
import push_support as push

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / '.env')
DB = Path(os.environ.get('HYDROVA_DB', str(ROOT/'hydrova.db')))
LIVE_INTERVAL = 3
SESSION_SECONDS = 30 * 86400  # Persistent, time-limited sign-in
IST = timezone(timedelta(hours=5, minutes=30))
DEMO = os.environ.get('HYDROVA_DEMO', '1') == '1'

def now(): return datetime.now(timezone.utc).isoformat(timespec='seconds')
@contextmanager
def db(building=None):
    path=DB if building is None else DB.parent / (DB.stem+'-buildings') / (building+'.db')
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path, timeout=10); c.row_factory=sqlite3.Row
    try:
        yield c; c.commit()
    except Exception:
        c.rollback(); raise
    finally: c.close()

def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    return salt + ':' + hashlib.pbkdf2_hmac('sha256',password.encode(),bytes.fromhex(salt),260000).hex()

def verify(password, encoded):
    return hmac.compare_digest(hash_password(password,encoded.split(':')[0]),encoded)

def log(c, kind, message):
    c.execute('INSERT INTO events(kind,message,created) VALUES(?,?,?)',(kind,message,now()))

def initialize():
    with db() as c:
        c.executescript('''
        CREATE TABLE IF NOT EXISTS users(email TEXT PRIMARY KEY, password TEXT NOT NULL, role TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, email TEXT NOT NULL, expires INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS state(id INTEGER PRIMARY KEY CHECK(id=1), overhead REAL, underground REAL, pump INTEGER, mode TEXT, supply INTEGER, overhead_capacity INTEGER, underground_capacity INTEGER, daily_usage INTEGER, start_level INTEGER, stop_level INTEGER, reserve_level INTEGER, updated TEXT);
        CREATE TABLE IF NOT EXISTS readings(id INTEGER PRIMARY KEY, overhead REAL, underground REAL, created TEXT);
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, kind TEXT, message TEXT, created TEXT);
        CREATE TABLE IF NOT EXISTS buildings(id TEXT PRIMARY KEY, name TEXT NOT NULL, invite_hash TEXT UNIQUE NOT NULL, device_hash TEXT UNIQUE);
        CREATE TABLE IF NOT EXISTS memberships(email TEXT PRIMARY KEY, building TEXT NOT NULL, name TEXT NOT NULL, auth_type TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS google_identities(subject TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL REFERENCES users(email));
        CREATE TABLE IF NOT EXISTS device_readings(id INTEGER PRIMARY KEY, overhead REAL, underground REAL, pump INTEGER, supply INTEGER, created TEXT);
        CREATE TABLE IF NOT EXISTS tanker_plans(id INTEGER PRIMARY KEY, litres INTEGER, note TEXT, status TEXT, created TEXT);
        ''')
        if DEMO:
            for email,pwd,role in [('owner@hydrova.demo','HydrovaOwner123','owner'),('resident@hydrova.demo','HydrovaResident123','resident')]:
                if not c.execute('SELECT 1 FROM users WHERE email=?',(email,)).fetchone():
                    c.execute('INSERT INTO users VALUES(?,?,?)',(email,hash_password(pwd),role))
        else:
            for role in ('owner','resident'):
                email=os.getenv(f'HYDROVA_{role.upper()}_EMAIL'); pwd=os.getenv(f'HYDROVA_{role.upper()}_PASSWORD')
                if email and pwd and len(pwd)>=12:
                    c.execute('INSERT OR IGNORE INTO users VALUES(?,?,?)',(email.lower(),hash_password(pwd),role))
        if not c.execute('SELECT 1 FROM state').fetchone():
            c.execute('INSERT INTO state VALUES(1,720,2600,0,\'auto\',0,1000,5000,1600,30,95,10,?)',(now(),))
            log(c,'info','Hydrova initialized in simulation mode. No physical motor is connected.')
            c.execute('INSERT INTO readings(overhead,underground,created) VALUES(?,?,?)',(720,2600,now()))

@asynccontextmanager
async def lifespan(app):
    initialize()
    with db() as c:
        push.init(c); automation(c); buildings=[r['id'] for r in c.execute('SELECT id FROM buildings')]
    for building in buildings:
        with db(building) as c: automation(c)
    stop=asyncio.Event()
    task=asyncio.create_task(simulation_worker(stop))
    push_task=asyncio.create_task(push_worker(stop))
    try: yield
    finally:
        stop.set(); await task; await push_task
app=FastAPI(title='Hydrova API',version='3.5.3',lifespan=lifespan)
app.mount('/static',StaticFiles(directory=ROOT/'static'),name='static')
@app.get('/',include_in_schema=False)
def home(): return FileResponse(ROOT/'static'/'index.html')

class Login(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=256)
class Control(BaseModel):
    mode: Literal['auto','manual','scheduled'] | None = None
    pump: bool | None = None
class Settings(BaseModel):
    daily_usage: int = Field(ge=1,le=100000)
    start_level: int = Field(ge=5,le=80)
    stop_level: int = Field(ge=20,le=100)
    reserve_level: int = Field(ge=1,le=80)
class Simulation(BaseModel):
    action: Literal['consume','supply','tick','tanker','supply_off']

@app.post('/api/login')
def login(data: Login):
    if not DEMO and data.email.strip().lower().endswith('@hydrova.demo'): raise HTTPException(403,'Demo sign-in disabled')
    with db() as c:
        u=c.execute('SELECT * FROM users WHERE email=?',(data.email.strip().lower(),)).fetchone()
        if not u or not u['password'] or not verify(data.password,u['password']): raise HTTPException(401,'Invalid email or password')
        token=secrets.token_urlsafe(32)
        push.init(c)
        c.execute('DELETE FROM push_subscriptions WHERE session IN (SELECT token FROM sessions WHERE expires<=?)',(int(time.time()),))
        c.execute('DELETE FROM sessions WHERE expires<=?',(int(time.time()),))
        c.execute('INSERT INTO sessions VALUES(?,?,?)',(hashlib.sha256(token.encode()).hexdigest(),u['email'],int(time.time())+SESSION_SECONDS))
        return {'token':token,'role':u['role'],'email':u['email']}

bearer=HTTPBearer(auto_error=False)
def user(authorization: HTTPAuthorizationCredentials | None=Depends(bearer)):
    if not authorization: raise HTTPException(401,'Sign in required')
    key=hashlib.sha256(authorization.credentials.encode()).hexdigest()
    with db() as c:
        u=c.execute('SELECT u.email,u.role FROM users u JOIN sessions s ON u.email=s.email WHERE s.token=? AND s.expires>?',(key,int(time.time()))).fetchone()
        if not u or (not DEMO and u['email'].endswith('@hydrova.demo')): raise HTTPException(401,'Session expired')
        identity=c.execute('SELECT 1 FROM google_identities WHERE email=?',(u['email'],)).fetchone()
        member=c.execute('SELECT * FROM memberships WHERE email=?',(u['email'],)).fetchone()
        if identity and not member and u['email'] not in allowed_emails(u['role']): raise HTTPException(403,'Google account access revoked; sign in again')
        return dict(u)|{'session':key,'building':member['building'] if member else None}

@app.post('/api/session/restore')
def restore_session(u=Depends(user)):
    stamp=int(time.time())
    with db() as c:
        changed=c.execute('UPDATE sessions SET expires=? WHERE token=? AND expires>?',(stamp+SESSION_SECONDS,u['session'],stamp)).rowcount
        if not changed: raise HTTPException(401,'Session expired')
    return {'email':u['email'],'role':u['role']}

def owner(u=Depends(user)):
    if u['role']!='owner': raise HTTPException(403,'Owner access required')
    return u

@app.post('/api/logout')
def logout(u=Depends(user)):
    with db() as c:
        push.init(c); c.execute('DELETE FROM push_subscriptions WHERE session=?',(u['session'],))
        c.execute('DELETE FROM sessions WHERE token=?',(u['session'],))
    return {'ok':True}

def get_state(c): return dict(c.execute('SELECT * FROM state WHERE id=1').fetchone())
def levels(s): return 100*s['overhead']/s['overhead_capacity'],100*s['underground']/s['underground_capacity']
def safe(s):
    a,b=levels(s); return a<s['stop_level'] and b>s['reserve_level']
def automation(c):
    # Additive migration of the existing per-building automation table.
    c.execute("CREATE TABLE IF NOT EXISTS automation (id INTEGER PRIMARY KEY CHECK(id=1), live INTEGER NOT NULL DEFAULT 1, start TEXT NOT NULL DEFAULT '06:00', end TEXT NOT NULL DEFAULT '08:00', window_key TEXT NOT NULL DEFAULT '', emergency INTEGER NOT NULL DEFAULT 0)") if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='automation'").fetchone() else None
    if 'emergency' not in {r['name'] for r in c.execute('PRAGMA table_info(automation)')}:
        c.execute('ALTER TABLE automation ADD COLUMN emergency INTEGER NOT NULL DEFAULT 0')
    if 'sump_wait' not in {r['name'] for r in c.execute('PRAGMA table_info(automation)')}:
        c.execute('ALTER TABLE automation ADD COLUMN sump_wait INTEGER NOT NULL DEFAULT 0')
    row=c.execute('SELECT * FROM automation WHERE id=1').fetchone()
    if not row:
        c.execute('INSERT OR IGNORE INTO automation(id) VALUES(1)')
        row=c.execute('SELECT * FROM automation WHERE id=1').fetchone()
    return dict(row)

def schedule_window(cfg, at=None):
    local=(at or datetime.now(timezone.utc)).astimezone(IST)
    clock=local.strftime('%H:%M'); start,end=cfg['start'],cfg['end']
    active=(start<=clock<end) if start<end else (clock>=start or clock<end)
    day=local.date()-timedelta(days=1) if start>end and clock<end else local.date()
    return active, day.isoformat()+' '+start if active else ''

def restart_level(s):
    # Hysteresis: 10% reserve -> 30% recovery, configurable with reserve.
    return min(100, s['reserve_level']+20)

def auto_refill(s,cfg):
    # Virtual incoming water only. Never controls a physical supply valve.
    return bool(cfg['sump_wait'] and s['mode'] in ('auto','scheduled') and not cfg['emergency'])

def apply_control(s,c,at=None):
    cfg=automation(c); a,b=levels(s)
    waiting=bool(cfg['sump_wait']); recovered=False
    if b<=s['reserve_level'] and not waiting:
        c.execute('UPDATE automation SET sump_wait=1 WHERE id=1')
        waiting=True
        log(c,'warning',f"Sump reserve reached. Pump locked until sump recovers to {restart_level(s)}%.")
        push.queue(c,'low-sump','Hydrova · Pump protection (simulation)','Underground reserve reached. Simulated pump stopped.',role='owner',cooldown=120)
    elif waiting and b>=restart_level(s):
        c.execute('UPDATE automation SET sump_wait=0 WHERE id=1')
        waiting=False; recovered=True
        log(c,'info','Underground tank recovered; automatic refill cycle may resume when safe.')
        push.queue(c,'sump-recovered','Hydrova · Water recovery (simulation)','Underground tank recovered. Check the pump status.',role='owner',cooldown=120)
    if cfg['emergency'] or waiting:
        s['pump']=0; return s
    if s['mode']=='scheduled':
        active,key=schedule_window(cfg,at)
        if not active:
            s['pump']=0; return s
        fresh=key!=cfg['window_key']
        if fresh: c.execute('UPDATE automation SET window_key=? WHERE id=1',(key,))
        if not safe(s): s['pump']=0
        elif fresh or recovered or a<=s['start_level']: s['pump']=1
    elif not safe(s): s['pump']=0
    elif s['mode']=='auto' and (recovered or a<=s['start_level']): s['pump']=1
    return s

def advance_simulation(c,seconds=LIVE_INTERVAL,at=None):
    """One authoritative, accelerated simulation step per building; no offline catch-up."""
    c.execute('BEGIN IMMEDIATE'); s=get_state(c); old=s.copy(); cfg=automation(c)
    if cfg['live']:
        # One real second represents one simulated minute of resident demand.
        s['overhead']=max(0,s['overhead']-s['daily_usage']/1440*seconds)
    apply_control(s,c,at)
    cfg=automation(c); was_waiting=bool(cfg['sump_wait'])
    if cfg['live'] and (s['supply'] or auto_refill(s,cfg)):
        s['underground']=min(s['underground_capacity'],s['underground']+20*seconds)
    apply_control(s,c,at)
    recovered=was_waiting and not automation(c)['sump_wait']
    if cfg['live'] and s['pump'] and not recovered:
        target=s['overhead_capacity']*s['stop_level']/100
        reserve=s['underground_capacity']*s['reserve_level']/100
        amount=max(0,min(30*seconds,target-s['overhead'],s['underground']-reserve))
        s['overhead']+=amount; s['underground']-=amount
    apply_control(s,c,at)
    changed=any(s[k]!=old[k] for k in ('overhead','underground','pump','supply'))
    if changed:
        last=c.execute('SELECT created FROM readings ORDER BY id DESC LIMIT 1').fetchone()
        record=not last or (datetime.now(timezone.utc)-datetime.fromisoformat(last['created'])).total_seconds()>=15 or s['pump']!=old['pump']
        save(c,s,old,record)

def simulation_round():
    with db() as c: buildings=[r['id'] for r in c.execute('SELECT id FROM buildings')]
    for building in [None,*buildings]:
        if building is None and not DEMO:
            # Legacy shared workspace may still contain configured users.
            with db() as c:
                if not c.execute("SELECT 1 FROM users WHERE email NOT LIKE '%@hydrova.demo' AND email NOT IN (SELECT email FROM memberships) LIMIT 1").fetchone(): continue
        try:
            with db(building) as c: advance_simulation(c)
        except Exception: logging.exception('Hydrova simulation step failed for workspace %s',building)

async def simulation_worker(stop):
    if LIVE_INTERVAL<=0: return
    while not stop.is_set():
        try: await asyncio.wait_for(stop.wait(),timeout=LIVE_INTERVAL)
        except asyncio.TimeoutError:
            try: await asyncio.to_thread(simulation_round)
            except Exception: logging.exception('Hydrova simulation loop failed')

def save(c,s,old,record=False):
    s['updated']=now()
    cols=['overhead','underground','pump','mode','supply','daily_usage','start_level','stop_level','reserve_level','updated']
    c.execute('UPDATE state SET '+','.join(k+'=?' for k in cols)+' WHERE id=1',[s[k] for k in cols])
    a,b=levels(s); oa,ob=levels(old)
    if s['pump']!=old['pump']: log(c,'info','Simulated pump '+('started.' if s['pump'] else 'stopped.'))
    if a<=s['start_level'] and oa>old['start_level']:
        log(c,'warning','Overhead tank is low.')
        push.queue(c,'low-overhead','Hydrova · Low water (simulation)','Overhead tank is low. Open Hydrova for details.',cooldown=120)
    if b<=s['reserve_level'] and ob>old['reserve_level']: log(c,'warning','Underground tank reserve reached. Pump protection active.')
    if a>=s['stop_level'] and oa<old['stop_level']:
        log(c,'info','Overhead stop level reached. Overflow protection active.')
        push.queue(c,'tank-full','Hydrova · Tank filled (simulation)','Overhead stop level reached. Simulated pump stopped.',role='owner',cooldown=120)
    if s['supply']!=old['supply']: log(c,'info','Simulated incoming supply '+('available.' if s['supply'] else 'stopped.'))
    if record: c.execute('INSERT INTO readings(overhead,underground,created) VALUES(?,?,?)',(s['overhead'],s['underground'],s['updated']))

def dashboard(c,role):
    s=get_state(c); a,b=levels(s)
    usable=s['overhead']+max(0,s['underground']-s['reserve_level']/100*s['underground_capacity'])
    hours=round(usable/s['daily_usage']*24,1)
    alerts=[]
    if a<=s['start_level']: alerts.append('Overhead tank is low.')
    if b<=s['reserve_level']: alerts.append('Underground reserve reached; pump blocked.')
    if a>=s['stop_level']: alerts.append('Overhead tank at stop level.')
    if hours<=24: alerts.append('Estimated water reserve is 24 hours or less.')
    history=[dict(r) for r in c.execute('SELECT overhead,underground,created FROM readings ORDER BY id DESC LIMIT 30')][::-1]
    events=[dict(r) for r in c.execute('SELECT kind,message,created FROM events ORDER BY id DESC LIMIT 20')]
    result={'role':role,'simulation':True,'overhead':{'litres':round(s['overhead'],1),'capacity':s['overhead_capacity'],'percent':round(a,1)},'underground':{'litres':round(s['underground'],1),'capacity':s['underground_capacity'],'percent':round(b,1)},'pump':bool(s['pump']),'mode':s['mode'],'supply':bool(s['supply']),'updated':s['updated'],'alerts':alerts,'history':history,'events':events,'hours_remaining':hours}
    cfg=automation(c); active,_=schedule_window(cfg)
    result['live_simulation']=bool(cfg['live'])
    result['sump_recovery']={'waiting':bool(cfg['sump_wait'] or b<=s['reserve_level']),'restart_percent':restart_level(s),'automatic_refill':auto_refill(s,cfg),'refilling':bool(cfg['live'] and (s['supply'] or auto_refill(s,cfg)) and b<100)}
    if cfg['sump_wait'] and b>s['reserve_level']: result['alerts'].append(f"Pump waiting for sump to reach {restart_level(s)}%.")
    if cfg['emergency']: result['alerts'].insert(0,'Motor emergency stop is active. Pump operation is locked.')
    if role=='owner': result['emergency_stop']=bool(cfg['emergency'])
    if role=='owner': result['schedule']={'start':cfg['start'],'end':cfg['end'],'timezone':'Asia/Kolkata','active_window':active}
    if role=='owner': result['settings']={k:s[k] for k in ('daily_usage','start_level','stop_level','reserve_level')}; result['tanker_recommended']=hours<=24
    return result

@app.get('/api/dashboard')
def read_dashboard(u=Depends(user)):
    with db(u['building']) as c:
        c.execute('BEGIN'); return dashboard(c,u['role'])

@app.post('/api/control')
def control(data:Control,u=Depends(owner)):
    with db(u['building']) as c:
        c.execute('BEGIN IMMEDIATE'); s=get_state(c); old=s.copy()
        if data.mode is not None and s['mode']!=data.mode:
            s['mode']=data.mode; s['pump']=0
            if s['mode']=='scheduled': automation(c); c.execute("UPDATE automation SET window_key='' WHERE id=1")
        if data.pump is not None:
            if s['mode']!='manual': raise HTTPException(400,'Switch to manual mode before requesting pump operation')
            if data.pump and automation(c)['emergency']: raise HTTPException(409,'Emergency stop active. Reset it before starting the pump.')
            if data.pump and (not safe(s) or (automation(c)['sump_wait'] and levels(s)[1]<restart_level(s))): raise HTTPException(409,'Pump blocked by tank safety limits')
            s['pump']=int(data.pump)
        apply_control(s,c); save(c,s,old)
        return dashboard(c,'owner')

@app.put('/api/settings')
def settings(data:Settings,u=Depends(owner)):
    if data.start_level>=data.stop_level: raise HTTPException(422,'Start level must be below stop level')
    with db(u['building']) as c:
        c.execute('BEGIN IMMEDIATE'); s=get_state(c); old=s.copy(); s.update(data.model_dump()); apply_control(s,c); save(c,s,old)
        log(c,'info','Owner updated operating thresholds.')
        return dashboard(c,'owner')

@app.post('/api/simulate')
def simulate(data:Simulation,u=Depends(owner)):
    if not DEMO: raise HTTPException(403,'Simulation lab disabled')
    with db(u['building']) as c:
        c.execute('BEGIN IMMEDIATE'); s=get_state(c); old=s.copy()
        if data.action=='consume': s['overhead']=max(0,s['overhead']-250)
        elif data.action=='supply': s['supply']=1; s['underground']=min(s['underground_capacity'],s['underground']+700)
        elif data.action=='supply_off': s['supply']=0
        elif data.action=='tanker':
            s['underground']=min(s['underground_capacity'],s['underground']+2000); log(c,'info','Simulated tanker delivery recorded (up to 2,000 L).')
        elif data.action=='tick':
            apply_control(s,c)
            if s['pump']:
                target=s['overhead_capacity']*s['stop_level']/100
                reserve=s['underground_capacity']*s['reserve_level']/100
                amount=max(0,min(300,target-s['overhead'],s['underground']-reserve))
                s['overhead']+=amount; s['underground']-=amount
        apply_control(s,c); save(c,s,old,True)
        return dashboard(c,'owner')

class DailySchedule(BaseModel):
    start: str = Field(pattern=r'^([01][0-9]|2[0-3]):[0-5][0-9]$')
    end: str = Field(pattern=r'^([01][0-9]|2[0-3]):[0-5][0-9]$')

class LiveSimulation(BaseModel):
    enabled: bool

@app.get('/api/schedule')
def get_schedule(u=Depends(owner)):
    with db(u['building']) as c:
        cfg=automation(c); active,_=schedule_window(cfg)
        return {'start':cfg['start'],'end':cfg['end'],'timezone':'Asia/Kolkata','active_window':active,'mode':get_state(c)['mode']}

@app.put('/api/schedule')
def set_schedule(data:DailySchedule,u=Depends(owner)):
    if data.start==data.end: raise HTTPException(422,'Choose different start and stop times')
    with db(u['building']) as c:
        c.execute('BEGIN IMMEDIATE'); automation(c); s=get_state(c); old=s.copy()
        c.execute("UPDATE automation SET start=?,end=?,window_key='' WHERE id=1",(data.start,data.end))
        s['mode']='scheduled'; s['pump']=0; apply_control(s,c); save(c,s,old)
        log(c,'info',f'Owner set daily simulated pump schedule {data.start}–{data.end} IST.')
        return dashboard(c,'owner')

@app.put('/api/simulation/live')
def set_live_simulation(data:LiveSimulation,u=Depends(owner)):
    with db(u['building']) as c:
        c.execute('BEGIN IMMEDIATE'); automation(c)
        c.execute('UPDATE automation SET live=? WHERE id=1',(int(data.enabled),))
        log(c,'info','Continuous simulation '+('resumed.' if data.enabled else 'paused.'))
        return dashboard(c,'owner')

def init_building(building):
    with db(building) as c:
        c.executescript('        CREATE TABLE IF NOT EXISTS state(id INTEGER PRIMARY KEY CHECK(id=1), overhead REAL, underground REAL, pump INTEGER, mode TEXT, supply INTEGER, overhead_capacity INTEGER, underground_capacity INTEGER, daily_usage INTEGER, start_level INTEGER, stop_level INTEGER, reserve_level INTEGER, updated TEXT);\n        CREATE TABLE IF NOT EXISTS readings(id INTEGER PRIMARY KEY, overhead REAL, underground REAL, created TEXT);\n        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, kind TEXT, message TEXT, created TEXT);\n        CREATE TABLE IF NOT EXISTS device_readings(id INTEGER PRIMARY KEY, overhead REAL, underground REAL, pump INTEGER, supply INTEGER, created TEXT);\n        CREATE TABLE IF NOT EXISTS tanker_plans(id INTEGER PRIMARY KEY, litres INTEGER, note TEXT, status TEXT, created TEXT);')
        c.execute("INSERT INTO state VALUES(1,720,2600,0,'auto',0,1000,5000,1600,30,95,10,?)",(now(),))
        c.execute('INSERT INTO readings(overhead,underground,created) VALUES(?,?,?)',(720,2600,now()))
        log(c,'info','New building initialized with simulated readings.')
        automation(c)

# Google Identity Services: Google accounts are provisioned only for configured emails.
def google_client(): return os.getenv('GOOGLE_CLIENT_ID','').strip()
def allowed_emails(role): return {x.strip().lower() for x in os.getenv('HYDROVA_GOOGLE_'+role.upper()+'_EMAILS','').split(',') if x.strip()}
class GoogleLogin(BaseModel):
    credential: str = Field(min_length=1,max_length=12000)
def verify_google(credential):
    from google.oauth2 import id_token
    from google.auth.transport.requests import Request
    return id_token.verify_oauth2_token(credential,Request(),google_client())
@app.get('/api/config')
def config(): return {'google_client_id':google_client(),'google_enabled':bool(google_client()),'demo_enabled':DEMO,'hardware_control':False}
@app.get('/api/health')
def health():
    with db() as c: c.execute('SELECT 1')
    return {'status':'ok','version':'3.5.3','pump_control':'simulation only'}
@app.post('/api/auth/google')
def google_login(data:GoogleLogin):
    if not google_client(): raise HTTPException(503,'Google sign-in is not configured')
    try: claims=verify_google(data.credential)
    except ImportError: raise HTTPException(503,'Install Google authentication dependencies')
    except Exception: raise HTTPException(401,'Google credential verification failed')
    email=str(claims.get('email','')).lower(); subject=str(claims.get('sub',''))
    if not subject or claims.get('email_verified') is not True or not (email.endswith('@gmail.com') or claims.get('hd')):
        raise HTTPException(403,'A verified Gmail or Google Workspace account is required')
    role='owner' if email in allowed_emails('owner') else 'resident' if email in allowed_emails('resident') else None
    
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        link=c.execute('SELECT email FROM google_identities WHERE subject=?',(subject,)).fetchone()
        existing=c.execute('SELECT * FROM users WHERE email=?',(email,)).fetchone()
        if link and link['email']!=email: raise HTTPException(403,'Account email changed; contact administrator')
        if existing and not link: raise HTTPException(409,'Account already exists. Sign in with email; Google linking is not enabled.')
        member=c.execute('SELECT * FROM memberships WHERE email=?',(email,)).fetchone()
        if member and existing: role=existing['role']
        if not role and not existing: return {'onboarding_required':True,'email':email,'name':str(claims.get('name',''))[:100]}
        if not role: raise HTTPException(403,'Account not authorized')
        if not existing:
            c.execute('INSERT INTO users VALUES(?,?,?)',(email,'',role))
            c.execute('INSERT INTO google_identities VALUES(?,?)',(subject,email))
        elif existing['role']!=role:
            c.execute('UPDATE users SET role=? WHERE email=?',(role,email));c.execute('DELETE FROM sessions WHERE email=?',(email,))
        token=secrets.token_urlsafe(32)
        c.execute('INSERT INTO sessions VALUES(?,?,?)',(hashlib.sha256(token.encode()).hexdigest(),email,int(time.time())+SESSION_SECONDS))
        return {'token':token,'role':role,'email':email}

class Registration(BaseModel):
    name: str=Field(min_length=1,max_length=100)
    email: str=Field(default='',max_length=254)
    password: str=Field(default='',max_length=256)
    credential: str=Field(default='',max_length=12000)
    role: Literal['owner','resident']
    building_name: str=Field(default='',max_length=100)
    invite_code: str=Field(default='',max_length=100)

def digest(value): return hashlib.sha256(value.encode()).hexdigest()

@app.post('/api/register',status_code=201)
def register(data:Registration):
    email=data.email.strip().lower(); name=data.name.strip(); subject=None
    if not name: raise HTTPException(422,'Enter your name')
    if data.credential:
        if not google_client(): raise HTTPException(503,'Google sign-in is not configured')
        try: claims=verify_google(data.credential)
        except Exception: raise HTTPException(401,'Google verification failed; sign in again')
        email=str(claims.get('email','')).lower();subject=str(claims.get('sub',''))
        if not subject or claims.get('email_verified') is not True or not (email.endswith('@gmail.com') or claims.get('hd')): raise HTTPException(403,'Verified Google account required')
    elif len(data.password)<12: raise HTTPException(422,'Use at least 12 password characters')
    if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',email) or len(email)>254 or email.endswith('@hydrova.demo'): raise HTTPException(422,'Enter a valid email address')
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        if c.execute('SELECT 1 FROM users WHERE email=?',(email,)).fetchone() or (subject and c.execute('SELECT 1 FROM google_identities WHERE subject=?',(subject,)).fetchone()): raise HTTPException(409,'Account already exists. Sign in instead.')
        if data.role=='owner':
            if not data.building_name.strip(): raise HTTPException(422,'Enter your building name')
            building=secrets.token_hex(16); invite=secrets.token_urlsafe(18)
            c.execute('INSERT INTO buildings(id,name,invite_hash) VALUES(?,?,?)',(building,data.building_name.strip(),digest(invite)))
            init_building(building)
        else:
            row=c.execute('SELECT id FROM buildings WHERE invite_hash=?',(digest(data.invite_code.strip()),)).fetchone()
            if not row: raise HTTPException(403,'Invalid building invitation code. Ask your owner for a current code.')
            building=row['id'];invite=None
        c.execute('INSERT INTO users VALUES(?,?,?)',(email,'' if subject else hash_password(data.password),data.role))
        c.execute('INSERT INTO memberships VALUES(?,?,?,?)',(email,building,name,'google' if subject else 'email'))
        if subject: c.execute('INSERT INTO google_identities VALUES(?,?)',(subject,email))
        token=secrets.token_urlsafe(32)
        c.execute('INSERT INTO sessions VALUES(?,?,?)',(digest(token),email,int(time.time())+SESSION_SECONDS))
        return {'token':token,'email':email,'role':data.role,'invite_code':invite}

@app.get('/api/building')
def building_info(u=Depends(user)):
    if not u['building']: return {'name':'Existing / demo building','managed':False}
    with db() as c:
        row=c.execute('SELECT name FROM buildings WHERE id=?',(u['building'],)).fetchone()
        return {'name':row['name'],'managed':True}

@app.get('/api/building/directory')
def building_directory(u=Depends(user)):
    # The authenticated membership determines the building; clients cannot select another building.
    target_role='resident' if u['role']=='owner' else 'owner'
    with db() as c:
        if u['building']:
            building=c.execute('SELECT name FROM buildings WHERE id=?',(u['building'],)).fetchone()
            if not building: raise HTTPException(404,'Building not found')
            rows=c.execute("SELECT m.name, u.email FROM memberships m JOIN users u ON u.email=m.email WHERE m.building=? AND u.role=? ORDER BY m.name COLLATE NOCASE,u.email",(u['building'],target_role)).fetchall()
            return {'building_name':building['name'],'managed':True,'people':[dict(r) for r in rows]}
        # Legacy accounts without memberships cannot enumerate other unassigned users.
        if DEMO and u['email'] in ('owner@hydrova.demo','resident@hydrova.demo'):
            email=f'{target_role}@hydrova.demo'
            exists=c.execute('SELECT 1 FROM users WHERE email=? AND role=?',(email,target_role)).fetchone()
            return {'building_name':'Demo building','managed':False,'people':[{'name':f'Demo {target_role.title()}','email':email}] if exists else []}
        return {'building_name':'Existing / legacy building','managed':False,'people':[]}

@app.post('/api/building/invite')
def rotate_invite(u=Depends(owner)):
    if not u['building']: raise HTTPException(403,'Create a new owner account to manage invitations')
    code=secrets.token_urlsafe(18)
    with db() as c: c.execute('UPDATE buildings SET invite_hash=? WHERE id=?',(digest(code),u['building']))
    return {'invite_code':code}

@app.post('/api/building/device-key')
def rotate_device(u=Depends(owner)):
    if not u['building']: raise HTTPException(403,'Configure the existing building device key in .env')
    key=secrets.token_urlsafe(32)
    with db() as c: c.execute('UPDATE buildings SET device_hash=? WHERE id=?',(digest(key),u['building']))
    return {'device_key':key}

@app.get('/api/me')
def me(u=Depends(user)): return {k:u[k] for k in ('email','role')}
# Hardware telemetry is independent of simulation. Never forward simulated commands to a real motor.
class Telemetry(BaseModel):
    overhead_percent: float=Field(ge=0,le=100)
    underground_percent: float=Field(ge=0,le=100)
    pump_running: bool
    incoming_supply: bool

device_header=APIKeyHeader(name='X-Device-Key',auto_error=False)
def device_auth(x_device_key: str | None=Depends(device_header)):
    expected=os.getenv('HYDROVA_DEVICE_KEY','')
    if len(expected)>=32 and hmac.compare_digest(expected,x_device_key or ''): return None
    if x_device_key:
        with db() as c: row=c.execute('SELECT id FROM buildings WHERE device_hash=?',(digest(x_device_key),)).fetchone()
        if row: return row['id']
    if len(expected)<32 and not x_device_key: raise HTTPException(503,'Device API is not configured')
    raise HTTPException(401,'Invalid device key')
@app.post('/api/device/telemetry')
def telemetry(data:Telemetry,building=Depends(device_auth)):
    with db(building) as c:
        prior=c.execute('SELECT * FROM device_readings ORDER BY id DESC LIMIT 1').fetchone()
        state=get_state(c)
        if data.underground_percent<=state['reserve_level'] and (not prior or prior['underground']>state['reserve_level']):
            push.queue(c,'device-low-sump','Hydrova · Device low-water warning','Hardware reported low underground water. Check device status.',role='owner',cooldown=120)
        if data.overhead_percent<=state['start_level'] and (not prior or prior['overhead']>state['start_level']):
            push.queue(c,'device-low-overhead','Hydrova · Device low-water warning','Hardware reported low overhead water. Check device status.',role='owner',cooldown=120)
        c.execute('INSERT INTO device_readings(overhead,underground,pump,supply,created) VALUES(?,?,?,?,?)',(data.overhead_percent,data.underground_percent,int(data.pump_running),int(data.incoming_supply),now()))
    return {'accepted':True,'physical_motor_commands_enabled':False}
@app.get('/api/device/status')
def device_status(u=Depends(owner)):
    with db(u['building']) as c:
        r=c.execute('SELECT overhead,underground,pump,supply,created FROM device_readings ORDER BY id DESC LIMIT 1').fetchone()
        if not r: return {'connected':False,'reading':None}
        age=(datetime.now(timezone.utc)-datetime.fromisoformat(r['created'])).total_seconds()
        return {'connected':age<120,'reading':dict(r),'age_seconds':round(age)}
@app.get('/api/history/export')
def export(u=Depends(user)):
    with db(u['building']) as c:
        f=io.StringIO();w=csv.writer(f);w.writerow(['time_utc','overhead_litres','underground_litres'])
        w.writerows(tuple(r) for r in c.execute('SELECT created,overhead,underground FROM readings ORDER BY id DESC'))
    return Response(f.getvalue(),media_type='text/csv',headers={'Content-Disposition':'attachment; filename="hydrova-simulated-history.csv"'})
class TankerPlan(BaseModel):
    litres: int=Field(ge=100,le=100000)
    note: str=Field(default='',max_length=250)
@app.get('/api/tankers')
def tankers(u=Depends(owner)):
    with db(u['building']) as c: return [dict(r) for r in c.execute('SELECT * FROM tanker_plans ORDER BY id DESC LIMIT 100')]
@app.post('/api/tankers')
def plan(data:TankerPlan,u=Depends(owner)):
    with db(u['building']) as c:
        row=c.execute('INSERT INTO tanker_plans(litres,note,status,created) VALUES(?,?,?,?)',(data.litres,data.note,'planned',now()))
        log(c,'info',f'Tanker plan recorded: {data.litres} L. No vendor booking made.')
        return {'id':row.lastrowid,'status':'planned'}
@app.patch('/api/tankers/{plan_id}')
def cancel_plan(plan_id:int,u=Depends(owner)):
    with db(u['building']) as c:
        if not c.execute("UPDATE tanker_plans SET status='cancelled' WHERE id=? AND status='planned'",(plan_id,)).rowcount: raise HTTPException(404,'Active plan not found')
    return {'status':'cancelled'}


# Resident issue reports are stored in the existing building-specific database.
# CREATE IF NOT EXISTS also upgrades databases created by Hydrova 3.0.
class IssueReport(BaseModel):
    category: Literal['No water','Low water pressure','Water leakage','Water quality','Other']
    message: str = Field(min_length=1, max_length=1000)

class IssueUpdate(BaseModel):
    status: Literal['open','in_progress','resolved']
    reply: str = Field(default='', max_length=1000)

def ensure_issues(c):
    c.execute("""CREATE TABLE IF NOT EXISTS resident_issues (
        id INTEGER PRIMARY KEY, sender_email TEXT NOT NULL, sender_name TEXT NOT NULL,
        category TEXT NOT NULL, message TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
        reply TEXT NOT NULL DEFAULT '', created TEXT NOT NULL, updated TEXT NOT NULL)""")
    c.execute('CREATE INDEX IF NOT EXISTS issues_sender ON resident_issues(sender_email,id)')

@app.get('/api/issues')
def list_issues(u=Depends(user)):
    with db(u['building']) as c:
        ensure_issues(c)
        if u['role']=='owner':
            rows=c.execute('SELECT * FROM resident_issues ORDER BY id DESC LIMIT 200')
        else:
            rows=c.execute('SELECT * FROM resident_issues WHERE sender_email=? ORDER BY id DESC LIMIT 200',(u['email'],))
        return [dict(r) for r in rows]

@app.post('/api/issues',status_code=201)
def create_issue(data:IssueReport,u=Depends(user)):
    if u['role']!='resident': raise HTTPException(403,'Resident access required')
    message=data.message.strip()
    if not message: raise HTTPException(422,'Enter an issue description')
    with db() as c:
        member=c.execute('SELECT name FROM memberships WHERE email=?',(u['email'],)).fetchone()
    name=member['name'] if member else u['email']
    with db(u['building']) as c:
        ensure_issues(c)
        c.execute('BEGIN IMMEDIATE')
        # Avoid accidental repeat submissions and basic flooding.
        recent=c.execute('SELECT COUNT(*) FROM resident_issues WHERE sender_email=? AND created>=?',(u['email'],datetime.fromtimestamp(time.time()-60,timezone.utc).isoformat(timespec='seconds'))).fetchone()[0]
        if recent>=5: raise HTTPException(429,'Too many reports. Please try again in a minute.')
        stamp=now()
        row=c.execute('INSERT INTO resident_issues(sender_email,sender_name,category,message,created,updated) VALUES(?,?,?,?,?,?)',(u['email'],name,data.category,message,stamp,stamp))
        push.queue(c,'resident-issue','Hydrova · Resident report','A resident reported a water issue. Open the inbox.',role='owner')
        return dict(c.execute('SELECT * FROM resident_issues WHERE id=?',(row.lastrowid,)).fetchone())

@app.patch('/api/issues/{issue_id}')
def update_issue(issue_id:int,data:IssueUpdate,u=Depends(owner)):
    with db(u['building']) as c:
        ensure_issues(c)
        row=c.execute('UPDATE resident_issues SET status=?,reply=?,updated=? WHERE id=?',(data.status,data.reply.strip(),now(),issue_id))
        if not row.rowcount: raise HTTPException(404,'Report not found')
        report=dict(c.execute('SELECT * FROM resident_issues WHERE id=?',(issue_id,)).fetchone())
        push.queue(c,'issue-reply','Hydrova · Report update','Your building owner updated your report.',role='resident',email=report['sender_email'])
        return report

@app.get('/api/issues/count')
def issue_count(u=Depends(owner)):
    with db(u['building']) as c:
        ensure_issues(c)
        return {'open':c.execute("SELECT COUNT(*) FROM resident_issues WHERE status!='resolved'").fetchone()[0]}


@app.post('/api/emergency/stop')
def emergency_stop(u=Depends(owner)):
    with db(u['building']) as c:
        c.execute('BEGIN IMMEDIATE'); cfg=automation(c); s=get_state(c); old=s.copy()
        c.execute('UPDATE automation SET emergency=1 WHERE id=1')
        s['pump']=0; save(c,s,old)
        if not cfg['emergency']:
            log(c,'warning','Owner activated emergency motor stop. All pump modes locked.')
            push.queue(c,'emergency','Hydrova · Emergency stop (simulation)','Motor operation is locked. Check the owner dashboard.',role='owner')
        return dashboard(c,'owner')

@app.post('/api/emergency/reset')
def emergency_reset(u=Depends(owner)):
    with db(u['building']) as c:
        c.execute('BEGIN IMMEDIATE'); cfg=automation(c); s=get_state(c); old=s.copy()
        if cfg['emergency']:
            # Explicit reset never starts the motor; owner must select a mode again.
            c.execute("UPDATE automation SET emergency=0,window_key='' WHERE id=1")
            s['mode']='manual'; s['pump']=0; save(c,s,old)
            log(c,'info','Owner reset emergency stop. Pump remains off in manual mode.')
        return dashboard(c,'owner')

class NoticeCreate(BaseModel):
    title: str = Field(min_length=1,max_length=100)
    message: str = Field(min_length=1,max_length=1500)
    category: Literal['Water interruption','Maintenance','Tanker delivery','General update'] = 'General update'
    start: str | None = Field(default=None,max_length=16)
    end: str | None = Field(default=None,max_length=16)

def notice_time(value):
    if not value: return None
    try:
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}',value): raise ValueError()
        return datetime.strptime(value,'%Y-%m-%dT%H:%M').replace(tzinfo=IST).astimezone(timezone.utc).isoformat(timespec='seconds')
    except ValueError: raise HTTPException(422,'Enter a valid date and time in IST')

def ensure_notices(c):
    c.execute("""CREATE TABLE IF NOT EXISTS building_notices (
        id INTEGER PRIMARY KEY, title TEXT NOT NULL, message TEXT NOT NULL,
        category TEXT NOT NULL, start TEXT, end TEXT, created TEXT NOT NULL,
        withdrawn INTEGER NOT NULL DEFAULT 0)""")

@app.get('/api/notices')
def list_notices(u=Depends(user)):
    with db(u['building']) as c:
        ensure_notices(c)
        if u['role']=='owner': rows=c.execute('SELECT * FROM building_notices ORDER BY id DESC LIMIT 200')
        else: rows=c.execute('SELECT * FROM building_notices WHERE withdrawn=0 AND (end IS NULL OR end>?) ORDER BY id DESC LIMIT 200',(now(),))
        return [dict(r) for r in rows]

@app.post('/api/notices',status_code=201)
def create_notice(data:NoticeCreate,u=Depends(owner)):
    title,message=data.title.strip(),data.message.strip()
    if not title or not message: raise HTTPException(422,'Enter a title and message')
    start,end=notice_time(data.start),notice_time(data.end)
    if start and end and start>=end: raise HTTPException(422,'End time must be after start time')
    if end and end<=now(): raise HTTPException(422,'End time must be in the future')
    with db(u['building']) as c:
        c.execute('BEGIN IMMEDIATE'); ensure_notices(c)
        row=c.execute('INSERT INTO building_notices(title,message,category,start,end,created) VALUES(?,?,?,?,?,?)',(title,message,data.category,start,end,now()))
        push.queue(c,'building-notice','Hydrova · Building notice','Your owner posted a new '+data.category.lower()+ ' notice. Open Hydrova to read it.',role='resident')
        return dict(c.execute('SELECT * FROM building_notices WHERE id=?',(row.lastrowid,)).fetchone())

@app.delete('/api/notices/{notice_id}')
def withdraw_notice(notice_id:int,u=Depends(owner)):
    with db(u['building']) as c:
        c.execute('BEGIN IMMEDIATE'); ensure_notices(c)
        row=c.execute('UPDATE building_notices SET withdrawn=1 WHERE id=?',(notice_id,))
        if not row.rowcount: raise HTTPException(404,'Notice not found')
        return {'ok':True}


async def push_worker(stop):
    if LIVE_INTERVAL<=0: return
    while not stop.is_set():
        try: await asyncio.wait_for(stop.wait(),timeout=5)
        except asyncio.TimeoutError:
            try: await asyncio.to_thread(push.dispatch,db,DEMO)
            except Exception: logging.exception('Hydrova notification worker failed')

@app.get('/manifest.webmanifest',include_in_schema=False)
def manifest(): return FileResponse(ROOT/'static'/'manifest.webmanifest',media_type='application/manifest+json')
@app.get('/sw.js',include_in_schema=False)
def service_worker(): return FileResponse(ROOT/'static'/'sw.js',media_type='application/javascript',headers={'Cache-Control':'no-cache'})

@app.get('/api/push/config')
def push_config(u=Depends(user)):
    if not push.available(): return {'enabled':False,'reason':'Server needs HYDROVA_PUSH_EMAIL and pywebpush.'}
    with db() as c: return {'enabled':True,'public_key':push.keypair(c)['public']}

@app.post('/api/push/subscribe')
def push_subscribe(data:push.Subscription,u=Depends(user)):
    if not push.available(): raise HTTPException(503,'Push is not configured on the server')
    push.validate_subscription(data)
    with db() as c:
        push.init(c)
        c.execute('BEGIN IMMEDIATE')
        count=c.execute('SELECT COUNT(*) FROM push_subscriptions WHERE email=? AND endpoint!=?',(u['email'],data.endpoint)).fetchone()[0]
        if count>=10: raise HTTPException(429,'Too many subscribed devices')
        c.execute('''INSERT INTO push_subscriptions VALUES(?,?,?,?,?,?) ON CONFLICT(endpoint) DO UPDATE SET email=excluded.email, session=excluded.session, p256dh=excluded.p256dh, auth=excluded.auth, created=excluded.created WHERE push_subscriptions.email!=excluded.email OR push_subscriptions.session!=excluded.session OR push_subscriptions.p256dh!=excluded.p256dh OR push_subscriptions.auth!=excluded.auth''',(data.endpoint,u['email'],u['session'],data.keys.p256dh,data.keys.auth,time.time()))
    return {'subscribed':True}

@app.post('/api/push/status')
def push_status(data:push.Endpoint,u=Depends(user)):
    with db() as c:
        push.init(c)
        return {'subscribed':bool(c.execute('SELECT 1 FROM push_subscriptions WHERE endpoint=? AND email=? AND session=?',(data.endpoint,u['email'],u['session'])).fetchone())}

@app.post('/api/push/unsubscribe')
def push_unsubscribe(data:push.Endpoint,u=Depends(user)):
    with db() as c:
        push.init(c); c.execute('DELETE FROM push_subscriptions WHERE endpoint=? AND email=?',(data.endpoint,u['email']))
    return {'subscribed':False}

@app.post('/api/push/test')
def push_test(data:push.Endpoint,u=Depends(user)):
    if not push.available(): raise HTTPException(503,'Push is not configured on the server')
    with db() as c:
        push.init(c)
        if not c.execute('SELECT 1 FROM push_subscriptions WHERE endpoint=? AND email=?',(data.endpoint,u['email'])).fetchone(): raise HTTPException(404,'Enable notifications first')
    with db(u['building']) as c:
        if not push.queue(c,'test','Hydrova · Test notification','Notifications are connected to Hydrova.',email=u['email'],endpoint=data.endpoint,cooldown=15): raise HTTPException(429,'Wait before sending another test')
    return {'queued':True}


@app.post('/api/push/test-now')
def push_test_now(data:push.Endpoint,u=Depends(user)):
    if not push.available(): raise HTTPException(503,'Server push disabled: check HYDROVA_PUSH_EMAIL and pywebpush installation.')
    with db() as c:
        push.init(c)
        sub=c.execute('SELECT * FROM push_subscriptions WHERE endpoint=? AND email=? AND session=?',(data.endpoint,u['email'],u['session'])).fetchone()
        if not sub: raise HTTPException(404,'Enable notifications again on this device.')
        sub=dict(sub); key=push.keypair(c)['private']
    with db(u['building']) as c:
        c.execute('BEGIN IMMEDIATE')
        if not push.queue(c,'test-now','Hydrova test','',email=u['email'],endpoint=data.endpoint,cooldown=15): raise HTTPException(429,'Wait 15 seconds before another test.')
        c.execute('UPDATE push_queue SET dispatched=1 WHERE id=last_insert_rowid()')
    try:
        push.send(sub,{'title':'Hydrova · Test notification','body':'Notifications are connected to Hydrova.','tag':'test','url':'/#app/events'},key)
    except Exception as exc:
        response=getattr(exc,'response',None)
        status=getattr(response,'status_code',None)
        logging.warning('Hydrova test push failed: %s HTTP %s',type(exc).__name__,status)
        if status in (404,410):
            with db() as c: c.execute('DELETE FROM push_subscriptions WHERE endpoint=? AND email=? AND session=? AND created=?',(data.endpoint,u['email'],u['session'],sub['created']))
            raise HTTPException(502,'Push subscription expired. Disable notifications, then enable them again.')
        if status in (401,403): raise HTTPException(502,f'Push service rejected authentication (HTTP {status}). Disable and enable notifications again; check the administrator email and server keys.')
        if status: raise HTTPException(502,f'Push service rejected the test (HTTP {status}).')
        raise HTTPException(502,f'Push failed: {type(exc).__name__}. Check server internet connectivity and installed push libraries.')
    return {'accepted':True}
