import os, sqlite3, secrets, io, re
from datetime import datetime, timezone, timedelta
from pathlib import Path
from contextlib import contextmanager
from fastapi import FastAPI, Request, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import letter

BASE=Path(__file__).parent
DB=Path(os.getenv('DATABASE_PATH',str(BASE/'lltoolj.sqlite3')))
ADMIN_TOKEN=os.getenv('ADMIN_TOKEN','')
STRIPE_KEY=os.getenv('STRIPE_SECRET_KEY','')
STRIPE_WEBHOOK_SECRET=os.getenv('STRIPE_WEBHOOK_SECRET','')
PUBLIC_URL=os.getenv('PUBLIC_URL','http://localhost:8000').rstrip('/')
PRICE_CENTS=int(os.getenv('REPORT_PRICE_CENTS','6900'))
app=FastAPI(title='LLTOOLJ | Loans, Liens, Taxes & Judgments')
app.mount('/static',StaticFiles(directory=str(BASE/'static')),name='static')
templates=Jinja2Templates(directory=str(BASE/'templates'))
CATEGORIES=('loans','liens','taxes','judgments')
STATUSES=('not_checked','no_issue_identified','issue_identified','needs_review')

def now(): return datetime.now(timezone.utc).isoformat(timespec='seconds')
@contextmanager
def db():
    DB.parent.mkdir(parents=True,exist_ok=True)
    con=sqlite3.connect(DB);con.row_factory=sqlite3.Row
    con.execute('PRAGMA foreign_keys=ON')
    try:
        yield con;con.commit()
    finally: con.close()

def init():
    with db() as con:
        con.executescript('''CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY,address TEXT NOT NULL,apn TEXT,email TEXT NOT NULL,access_token TEXT NOT NULL,payment_status TEXT NOT NULL DEFAULT 'unpaid',created_at TEXT NOT NULL,updated_at TEXT NOT NULL,badge_status TEXT NOT NULL DEFAULT 'not_eligible',records_checked_at TEXT,badge_updated_at TEXT,review_due_at TEXT);
        CREATE TABLE IF NOT EXISTS findings(id INTEGER PRIMARY KEY AUTOINCREMENT,order_id TEXT NOT NULL,category TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'not_checked',details TEXT NOT NULL DEFAULT '',source_url TEXT NOT NULL DEFAULT '',source_checked_at TEXT,UNIQUE(order_id,category),FOREIGN KEY(order_id) REFERENCES orders(id));''')
        if 'badge_public' not in {r[1] for r in con.execute('PRAGMA table_info(orders)')}:
            con.execute('ALTER TABLE orders ADD COLUMN badge_public INTEGER NOT NULL DEFAULT 0')
init()

def get_order(order_id):
    with db() as con:
        row=con.execute('SELECT * FROM orders WHERE id=?',(order_id,)).fetchone()
        return dict(row) if row else None

def get_findings(order_id):
    with db() as con: return [dict(r) for r in con.execute('SELECT * FROM findings WHERE order_id=? ORDER BY id',(order_id,))]

def badge_active(o):
    return bool(o and o['payment_status']=='paid' and o['badge_status']=='no_issues_identified_in_reviewed_records' and o['review_due_at'] and o['review_due_at']>now())

def authorized(order,token): return order and secrets.compare_digest(order['access_token'],token or '')
def require_admin(token):
    if not ADMIN_TOKEN or not secrets.compare_digest(token,ADMIN_TOKEN): raise HTTPException(403,'Admin token required')
def admin(request):
    require_admin(request.headers.get('x-admin-token') or request.query_params.get('admin_token',''))

def view(request,name,**context): return templates.TemplateResponse(request,name,context)

@app.middleware('http')
async def privacy_headers(request,call_next):
    response=await call_next(request)
    response.headers['Referrer-Policy']='no-referrer'
    if request.url.path.startswith(('/admin','/order','/report','/verify','/certificate')):
        response.headers['Cache-Control']='no-store'
        response.headers['X-Robots-Tag']='noindex'
    return response

@app.get('/',response_class=HTMLResponse)
@app.get('/index.html',response_class=HTMLResponse)
def home(request:Request): return view(request,'home.html',price=PRICE_CENTS/100)

@app.post('/order')
def order(address:str=Form(...),email:str=Form(...),apn:str=Form('')):
    address=address.strip();email=email.strip().lower();apn=apn.strip()
    if not (5<=len(address)<=180) or not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+',email) or len(apn)>40: raise HTTPException(422,'Invalid address, email or APN')
    oid=secrets.token_hex(8).upper();token=secrets.token_urlsafe(24);t=now()
    with db() as con:
        con.execute('INSERT INTO orders(id,address,apn,email,access_token,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',(oid,address,apn,email,token,t,t))
        con.executemany('INSERT INTO findings(order_id,category) VALUES(?,?)',[(oid,c) for c in CATEGORIES])
    return RedirectResponse(f'/order/{oid}?token={token}',303)

@app.get('/order/{oid}',response_class=HTMLResponse)
def order_page(request:Request,oid:str,token:str=''):
    o=get_order(oid)
    if not authorized(o,token): raise HTTPException(404,'Order not found')
    return view(request,'order.html',o=o,findings=get_findings(oid),token=token,price=PRICE_CENTS/100,eligible=badge_active(o),public_url=f'{PUBLIC_URL}/verify/{oid}')

@app.post('/checkout/{oid}')
def checkout(oid:str,token:str=Form(...)):
    o=get_order(oid)
    if not authorized(o,token): raise HTTPException(404)
    if o['payment_status']=='paid': return RedirectResponse(f'/order/{oid}?token={token}',303)
    if not STRIPE_KEY: raise HTTPException(503,'Payments not configured. Set STRIPE_SECRET_KEY.')
    import stripe
    stripe.api_key=STRIPE_KEY
    session=stripe.checkout.Session.create(mode='payment',line_items=[{'price_data':{'currency':'usd','unit_amount':PRICE_CENTS,'product_data':{'name':'LLTOOLJ property research report'}},'quantity':1}],success_url=f'{PUBLIC_URL}/order/{oid}?token={token}',cancel_url=f'{PUBLIC_URL}/order/{oid}?token={token}',metadata={'order_id':oid,'app':'lltoolj','price_cents':str(PRICE_CENTS)})
    return RedirectResponse(session.url,303)

@app.post('/stripe/webhook')
async def stripe_webhook(request:Request):
    if not STRIPE_WEBHOOK_SECRET: raise HTTPException(503,'Webhook not configured')
    import stripe
    payload=await request.body()
    try: event=stripe.Webhook.construct_event(payload,request.headers.get('stripe-signature',''),STRIPE_WEBHOOK_SECRET)
    except Exception: raise HTTPException(400,'Invalid webhook signature')
    if event['type'] in ('checkout.session.completed','checkout.session.async_payment_succeeded'):
        obj=event['data']['object'];meta=obj.get('metadata',{});oid=meta.get('order_id')
        if oid and meta.get('app')=='lltoolj' and obj.get('payment_status')=='paid' and obj.get('currency')=='usd' and str(obj.get('amount_total'))==meta.get('price_cents'):
            with db() as con: con.execute("UPDATE orders SET payment_status='paid',updated_at=? WHERE id=? AND payment_status!='paid'",(now(),oid))
    return {'received':True}

@app.get('/admin',response_class=HTMLResponse)
def admin_page(request:Request):
    admin(request)
    with db() as con: orders=[dict(r) for r in con.execute('SELECT * FROM orders ORDER BY created_at DESC LIMIT 100')]
    return view(request,'admin.html',orders=orders,admin_token=request.query_params.get('admin_token',''))

@app.get('/admin/{oid}',response_class=HTMLResponse)
def admin_detail(request:Request,oid:str):
    admin(request);o=get_order(oid)
    if not o: raise HTTPException(404)
    return view(request,'admin_detail.html',o=o,findings=get_findings(oid),admin_token=request.query_params.get('admin_token',''),statuses=STATUSES)

@app.post('/admin/{oid}/finding/{category}')
def save_finding(request:Request,oid:str,category:str,status:str=Form(...),details:str=Form(''),source_url:str=Form(''),source_checked_at:str=Form(''),admin_token:str=Form('')):
    require_admin(request.headers.get('x-admin-token') or admin_token)
    if category not in CATEGORIES or status not in STATUSES or not get_order(oid): raise HTTPException(422)
    if len(details)>3000 or len(source_url)>1000 or (source_url and not source_url.startswith('https://')): raise HTTPException(422)
    checked=None
    if status!='not_checked':
        try:
            dt=datetime.fromisoformat(source_checked_at.replace('Z','+00:00')) if source_checked_at else datetime.now(timezone.utc)
            if not dt.tzinfo or dt>datetime.now(timezone.utc): raise ValueError()
            checked=dt.astimezone(timezone.utc).isoformat(timespec='seconds')
        except ValueError: raise HTTPException(422,'Use a valid, non-future ISO 8601 timestamp including timezone')
    with db() as con:
        con.execute('UPDATE findings SET status=?,details=?,source_url=?,source_checked_at=? WHERE order_id=? AND category=?',(status,details,source_url,checked,oid,category))
        con.execute("UPDATE orders SET badge_status='not_eligible',badge_public=0,records_checked_at=NULL,review_due_at=NULL,badge_updated_at=?,updated_at=? WHERE id=?",(now(),now(),oid))
    return RedirectResponse(f'/admin/{oid}?admin_token={admin_token}',303)

@app.post('/admin/{oid}/evaluate')
def evaluate(request:Request,oid:str,admin_token:str=Form('')):
    require_admin(request.headers.get('x-admin-token') or admin_token)
    o=get_order(oid)
    if not o: raise HTTPException(404)
    f=get_findings(oid)
    # Badge requires all four categories checked, current evidence, and no flagged issues.
    current=datetime.now(timezone.utc)
    cutoff=(current-timedelta(days=30)).isoformat(timespec='seconds')
    complete=len(f)==len(CATEGORIES) and all(x['status']=='no_issue_identified' and x['source_url'] and x['source_checked_at'] and cutoff<x['source_checked_at']<=now() for x in f)
    badge='no_issues_identified_in_reviewed_records' if complete and o['payment_status']=='paid' else 'not_eligible'
    t=now()
    oldest=min(x['source_checked_at'] for x in f) if complete else None
    review_due=(datetime.fromisoformat(oldest)+timedelta(days=30)).isoformat(timespec='seconds') if badge!='not_eligible' else None
    with db() as con: con.execute('UPDATE orders SET badge_status=?,records_checked_at=?,badge_updated_at=?,review_due_at=?,updated_at=? WHERE id=?',(badge,t if complete else None,t,review_due,t,oid))
    return RedirectResponse(f'/admin/{oid}?admin_token={admin_token}',303)

@app.get('/verify/{oid}',response_class=HTMLResponse)
def verify(request:Request,oid:str):
    o=get_order(oid)
    if not o: raise HTTPException(404)
    active=badge_active(o) and bool(o['badge_public'])
    return view(request,'verify.html',o=o,findings=get_findings(oid),active=active)

@app.post('/order/{oid}/share')
def share_badge(oid:str,token:str=Form(...),publish:bool=Form(...)):
    o=get_order(oid)
    if not authorized(o,token): raise HTTPException(404)
    if publish and not badge_active(o): raise HTTPException(403,'An active research badge is required')
    with db() as con:
        con.execute('UPDATE orders SET badge_public=?,updated_at=? WHERE id=?',(int(publish),now(),oid))
    return RedirectResponse(f'/order/{oid}?token={token}',303)

@app.get('/certificate/{oid}.pdf')
def certificate(oid:str,token:str=''):
    o=get_order(oid)
    if not authorized(o,token): raise HTTPException(404)
    if not badge_active(o) or not o['badge_public']:
        raise HTTPException(403,'Activate public sharing of an eligible badge first')
    from reportlab.lib import colors
    from reportlab.lib.utils import simpleSplit
    from reportlab.graphics.barcode.qr import QrCodeWidget
    from reportlab.graphics.shapes import Drawing
    from reportlab.graphics import renderPDF
    buf=io.BytesIO();c=canvas.Canvas(buf,pagesize=letter)
    c.setTitle('LLTOOLJ Property Records Reviewed Certificate')
    navy=colors.HexColor('#0b2438');teal=colors.HexColor('#087d80')
    c.setStrokeColor(teal);c.setLineWidth(2);c.roundRect(32,32,548,728,14,stroke=1,fill=0)
    c.setFillColor(navy);c.setFont('Helvetica-Bold',25);c.drawCentredString(306,712,'LLTOOLJ.com')
    c.setFillColor(teal);c.setFont('Helvetica-Bold',15);c.drawCentredString(306,675,'PROPERTY RECORDS REVIEWED')
    c.setFillColor(navy);c.setFont('Helvetica-Bold',22);c.drawCentredString(306,640,'Seller Research Certificate')
    c.setFont('Helvetica',10);c.drawCentredString(306,615,'No issues identified in the reviewed records')
    y=578
    for part in simpleSplit(o['address'],'Helvetica-Bold',15,480):
        c.setFont('Helvetica-Bold',15);c.drawCentredString(306,y,part);y-=19
    c.setFont('Helvetica',11);c.drawCentredString(306,y-5,f'APN: {o["apn"] or "Not supplied"}')
    y-=38
    c.setStrokeColor(colors.HexColor('#dce5eb'));c.line(64,y,548,y);y-=24
    for f in get_findings(oid):
        c.setFont('Helvetica-Bold',11);c.drawString(72,y,f['category'].title())
        c.setFont('Helvetica',10);c.drawRightString(540,y,'No issues identified | '+f['source_checked_at'][:10])
        y-=20
    c.setFont('Helvetica',10);c.drawCentredString(306,y-10,'Reviewed: '+o['records_checked_at'][:10]+'   |   Review due: '+o['review_due_at'][:10])
    c.drawCentredString(306,y-29,'Verification ID: '+oid)
    url=f'{PUBLIC_URL}/verify/{oid}'
    qr=QrCodeWidget(url);x0,y0,x1,y1=qr.getBounds();size=94
    d=Drawing(size,size,transform=[size/(x1-x0),0,0,size/(y1-y0),0,0]);d.add(qr)
    renderPDF.draw(d,c,259,155)
    c.setFillColor(navy);c.setFont('Helvetica-Bold',10);c.drawCentredString(306,142,'Scan to check current badge status')
    c.setFont('Helvetica',9);c.drawCentredString(306,128,url)
    c.linkURL(url,(55,121,557,140),relative=0)
    disclaimer='Private research summary, not a government certification, title examination, legal opinion, title insurance, or guarantee of clear title. Records may be incomplete, delayed, or changed. Buyers should obtain independent title review.'
    c.setFont('Helvetica',10)
    for i,part in enumerate(simpleSplit(disclaimer,'Helvetica',10,468)):
        c.drawCentredString(306,99-i*13,part)
    c.save();buf.seek(0)
    return StreamingResponse(buf,media_type='application/pdf',headers={'Content-Disposition':f'attachment; filename="LLTOOLJ-Certificate-{oid}.pdf"'})

@app.get('/report/{oid}.pdf')
def report(oid:str,token:str=''):
    o=get_order(oid)
    if not authorized(o,token): raise HTTPException(404)
    if o['payment_status']!='paid': raise HTTPException(403,'Payment required')
    findings=get_findings(oid)
    buf=io.BytesIO();c=canvas.Canvas(buf,pagesize=letter);y=750
    def line(text,size=10):
        nonlocal y
        from reportlab.lib.utils import simpleSplit
        for chunk in simpleSplit(str(text),'Helvetica',size,522) or ['']:
            if y<80: c.showPage();y=750
            c.setFont('Helvetica',size);c.drawString(45,y,chunk);y-=16
    line('LLTOOLJ | Property Records Research',17);y-=12
    for s in (f'Order: {oid}',f'Property: {o["address"]}',f'APN: {o["apn"] or "Not supplied"}',f'Report generated: {now()}',f'Badge status: {o["badge_status"]}',f'Records last checked: {o["records_checked_at"] or "Not fully checked"}') : line(s)
    y-=14
    for f in findings:
        line(f['category'].upper(),13)
        for s in (f'Status: {f["status"]}',f'Source checked: {f["source_checked_at"] or "Not checked"}',f'Source: {f["source_url"] or "Not supplied"}',f'Notes: {f["details"] or "No findings entered"}'):line(s)
        y-=10
    line('DISCLAIMER',12)
    for s in ('Private public-record research summary, not a government certification.', 'Not a title examination, title insurance, legal opinion, payoff quote, or guarantee of clear title.', 'Records can be incomplete, delayed or changed. Obtain professional title review before purchase.') :line(s)
    c.save();buf.seek(0)
    return StreamingResponse(buf,media_type='application/pdf',headers={'Content-Disposition':f'attachment; filename="LLTOOLJ-{oid}.pdf"'})
