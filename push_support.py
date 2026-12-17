"""Opt-in web push for Hydrova. Delivery is best effort, not a safety interlock."""
import base64, json, os, re, time, logging
from urllib.parse import urlsplit
from fastapi import HTTPException
from pydantic import BaseModel, Field


def b64(value): return base64.urlsafe_b64encode(value).decode().rstrip('=')
def decode(value): return base64.urlsafe_b64decode(value+'='*(-len(value)%4))
def contact():
    email=os.getenv('HYDROVA_PUSH_EMAIL','').strip()
    return 'mailto:'+email if re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',email) else ''
def available():
    if not contact(): return False
    try:
        import pywebpush, cryptography
        return True
    except ImportError: return False

def init(c):
    c.execute('CREATE TABLE IF NOT EXISTS push_keys(id INTEGER PRIMARY KEY CHECK(id=1), private TEXT NOT NULL, public TEXT NOT NULL)')
    c.execute('CREATE TABLE IF NOT EXISTS push_subscriptions(endpoint TEXT PRIMARY KEY, email TEXT NOT NULL, session TEXT NOT NULL, p256dh TEXT NOT NULL, auth TEXT NOT NULL, created REAL NOT NULL)')

def keypair(c):
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives import serialization
    init(c)
    row=c.execute('SELECT * FROM push_keys WHERE id=1').fetchone()
    if not row:
        key=ec.generate_private_key(ec.SECP256R1())
        private=b64(key.private_bytes(serialization.Encoding.DER,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
        public=b64(key.public_key().public_bytes(serialization.Encoding.X962,serialization.PublicFormat.UncompressedPoint))
        c.execute('INSERT OR IGNORE INTO push_keys VALUES(1,?,?)',(private,public))
        row=c.execute('SELECT * FROM push_keys WHERE id=1').fetchone()
    return dict(row)

class PushKeys(BaseModel):
    p256dh: str=Field(max_length=120)
    auth: str=Field(max_length=64)
class Subscription(BaseModel):
    endpoint: str=Field(max_length=2048)
    keys: PushKeys
class Endpoint(BaseModel):
    endpoint: str=Field(max_length=2048)

def validate_endpoint(endpoint):
    try:
        u=urlsplit(endpoint); host=u.hostname or ''
        allowed=host in ('fcm.googleapis.com','updates.push.services.mozilla.com','web.push.apple.com','push.services.mozilla.com') or host.endswith(('.push.apple.com','.notify.windows.com'))
        if u.scheme!='https' or not allowed or u.username or u.password or u.port not in (None,443) or not u.path or u.fragment or any(x in endpoint for x in ('\\','\n','\r','\t')): raise ValueError()
    except ValueError: raise HTTPException(422,'Unsupported browser push endpoint')

def validate_subscription(sub):
    validate_endpoint(sub.endpoint)
    try:
        from cryptography.hazmat.primitives.asymmetric import ec
        if not all(re.fullmatch(r'[A-Za-z0-9_-]+={0,2}',v) for v in (sub.keys.p256dh,sub.keys.auth)): raise ValueError()
        p=decode(sub.keys.p256dh); a=decode(sub.keys.auth)
        if len(p)!=65 or len(a)!=16: raise ValueError()
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(),p)
    except Exception: raise HTTPException(422,'Invalid push subscription keys')

def ensure_queue(c):
    c.execute('CREATE TABLE IF NOT EXISTS push_queue(id INTEGER PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL, role TEXT, email TEXT, endpoint TEXT, created REAL NOT NULL, dispatched INTEGER NOT NULL DEFAULT 0)')

def queue(c,kind,title,body,role=None,email=None,endpoint=None,cooldown=0):
    ensure_queue(c); stamp=time.time()
    if cooldown and c.execute('SELECT 1 FROM push_queue WHERE kind=? AND created>? AND email IS ? AND endpoint IS ? LIMIT 1',(kind,stamp-cooldown,email,endpoint)).fetchone(): return False
    c.execute('INSERT INTO push_queue(kind,title,body,role,email,endpoint,created) VALUES(?,?,?,?,?,?,?)',(kind,title,body,role,email,endpoint,stamp)); return True

def send(sub,payload,key):
    import requests
    from pywebpush import webpush
    from py_vapid import Vapid
    from cryptography.hazmat.primitives import serialization
    validate_endpoint(sub['endpoint'])
    class NoRedirect(requests.Session):
        def request(self,*a,**kw):
            kw['allow_redirects']=False
            return super().request(*a,**kw)
    # VAPID object avoids treating a long private key as a filename.
    private=serialization.load_der_private_key(decode(key),password=None)
    vapid=Vapid.from_pem(private.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.TraditionalOpenSSL,serialization.NoEncryption()))
    with NoRedirect() as http:
        webpush(subscription_info={'endpoint':sub['endpoint'],'keys':{'p256dh':sub['p256dh'],'auth':sub['auth']}},data=json.dumps(payload),vapid_private_key=vapid,vapid_claims={'sub':contact()},ttl=300,timeout=8,requests_session=http)


def dispatch(db, demo):
    if not available(): return
    with db() as c:
        init(c)
        subs=[dict(r) for r in c.execute('SELECT p.*,u.role,m.building FROM push_subscriptions p JOIN users u ON u.email=p.email JOIN sessions s ON s.token=p.session AND s.email=p.email LEFT JOIN memberships m ON m.email=p.email WHERE s.expires>?',(int(time.time()),)) if demo or not r['email'].endswith('@hydrova.demo')]
        buildings=[r['id'] for r in c.execute('SELECT id FROM buildings')]
        key=keypair(c)['private'] if subs else None
    # Bounded, best-effort queue; never block the simulation loop.
    for building in [None,*buildings]:
        with db(building) as c:
            ensure_queue(c)
            c.execute('DELETE FROM push_queue WHERE created<?',(time.time()-86400,))
            c.execute('UPDATE push_queue SET dispatched=1 WHERE dispatched=0 AND created<?',(time.time()-300,))
            events=[dict(r) for r in c.execute('SELECT * FROM push_queue WHERE dispatched=0 ORDER BY id LIMIT 20')]
            for event in events: c.execute('UPDATE push_queue SET dispatched=1 WHERE id=?',(event['id'],))
        for event in events:
            for sub in subs:
                if sub['building']!=building or sub['created']>event['created'] or (event['role'] and event['role']!=sub['role']) or (event['email'] and event['email']!=sub['email']) or (event['endpoint'] and event['endpoint']!=sub['endpoint']): continue
                # Recheck after logout or a changed subscription.
                with db() as c:
                    current=c.execute('SELECT 1 FROM push_subscriptions p JOIN sessions s ON s.token=p.session AND s.email=p.email WHERE p.endpoint=? AND p.email=? AND p.session=? AND p.created=? AND s.expires>?',(sub['endpoint'],sub['email'],sub['session'],sub['created'],int(time.time()))).fetchone()
                if not current: continue
                try: send(sub,{'title':event['title'],'body':event['body'],'tag':event['kind'],'url':'/#app/events'},key)
                except Exception as exc:
                    response=getattr(exc,'response',None)
                    if response is not None and response.status_code in (404,410):
                        with db() as c: c.execute('DELETE FROM push_subscriptions WHERE endpoint=? AND created=?',(sub['endpoint'],sub['created']))
                    else: logging.warning('Hydrova push delivery failed (%s, HTTP %s)',type(exc).__name__,getattr(response,'status_code',None))
