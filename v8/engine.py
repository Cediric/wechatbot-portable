"""Durable social loop. Each verified account uses a separate DB."""
import datetime, hashlib, json, os, re, sqlite3, threading, time, uuid
from collections import defaultdict
from adapters import Pi, render
from privacy_guard import check_batch
from story import Story

def token(s):
    return hashlib.sha256(s.encode()).hexdigest()[:20]

class Engine:
    def __init__(self,path,cfg,send,lookup):
        self.cfg,self.send,self.lookup=cfg,send,lookup
        self.main,self.worker=Pi(cfg),Pi(cfg,True)
        self.db=sqlite3.connect(path,check_same_thread=False,isolation_level=None,timeout=10)
        self.db.row_factory=sqlite3.Row
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS log(id TEXT PRIMARY KEY,room TEXT,actor TEXT,body TEXT,status TEXT,at INTEGER);
        CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,room TEXT,kind TEXT,body TEXT,due INTEGER,state TEXT,result TEXT,revisions INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS facts(actor TEXT,field TEXT,value TEXT,PRIMARY KEY(actor,field));
        CREATE TABLE IF NOT EXISTS shared_facts(actor TEXT,field TEXT,value TEXT,PRIMARY KEY(actor,field));
        CREATE TABLE IF NOT EXISTS usage(day TEXT,kind TEXT,n INTEGER,tokens INTEGER,PRIMARY KEY(day,kind));
        UPDATE log SET status='uncertain' WHERE status='sending';
        UPDATE jobs SET state='review' WHERE state IN ('working','reviewing');
        """)
        self.rooms=defaultdict(threading.RLock)
        self.lock=threading.RLock()
        self.owner=token(cfg['owner'])
        self.terms=cfg['private_terms']
        if not cfg['owner'] or not self.terms: raise ValueError('缺少身份或隐私设置')
        self.paused=False
        self.story=Story()

    def sql(self,q,*a):
        with self.lock: return self.db.execute(q,a).fetchall()

    def safe(self,text):
        check_batch([text],terms=self.terms)
        return text

    def clean(self,text):
        try: return self.safe(text)
        except ValueError: return '（涉及隐私，已隐藏）'

    def reserve(self,kind,limit):
        day=datetime.date.today().isoformat()
        rows=self.sql("""INSERT INTO usage VALUES(?,?,1,0) ON CONFLICT(day,kind)
        DO UPDATE SET n=n+1 WHERE n<? RETURNING n""",day,kind,limit) if limit>0 else []
        if not rows: raise RuntimeError('quota')
        return day

    def ask(self,role,ctx,imgs=()):
        if role=='main':
            query=' '.join(m['text'] for m in ctx.get('current',[]))
            if not query: query=(ctx.get('task') or {}).get('body','')
            if len(query)<=12 and any(w in query for w in ('那','后来','当时','之后','接着','然后','他','她')):
                query+=' '+' '.join(m['text'] for m in ctx.get('history',[])[-3:])
            ctx={**ctx,'story':self.story.context(query)}
        if getattr(self,role).billing_blocked: raise RuntimeError('billing')
        self.safe(json.dumps(ctx,ensure_ascii=False))
        day=self.reserve(role,self.cfg.get('daily_'+role,self.cfg['daily_calls']))
        answer,n=getattr(self,role).ask(ctx,imgs)
        self.sql('UPDATE usage SET tokens=tokens+? WHERE day=? AND kind=?',n,day,role)
        return self.safe(answer)

    def receive(self,room,records,group=False,imgs=(),current=lambda:True):
        with self.rooms[room]:
            batch=[]
            if self.paused: return
            for r in records:
                if not r['id'] or not r['actor']: continue
                row=dict(id=token(room+r['actor']+r['id']),actor=token(r['actor']),text=self.clean(r['text'][:4000]),mentioned=bool(r.get('mentioned')),card=bool(r.get('card')))
                if self.sql("INSERT OR IGNORE INTO log VALUES(?,?,?,?,'in',unixepoch()) RETURNING id",row['id'],room,row['actor'],row['text']):
                    batch.append(row)
            if not batch: return
            if not group and len(batch)==1 and not batch[0]['card'] and batch[0]['text'].strip() in ('/reset','/new'):
                self.sql("UPDATE log SET status='reset' WHERE id=?",batch[0]['id'])
                return 'reset'
            if not group and room==self.owner and len(batch)==1 and batch[0]['actor']==room and not batch[0]['card']:
                message=batch[0]['text'].strip()
                if message=='/取消共享':
                    self.sql('DELETE FROM shared_facts WHERE actor=?',room)
                    return 'revoked'
                match=re.fullmatch(r'/共享(兴趣|称呼) +([^\r\n]{1,48})',message)
                if match:
                    field='interest' if match[1]=='兴趣' else 'nickname'
                    self.sql('INSERT OR REPLACE INTO shared_facts VALUES(?,?,?)',room,field,match[2])
                    return 'shared'
            if group and not any(r['mentioned'] for r in batch):
                if self.cfg.get('groups','mention')!='batch': return
                if self.sql("SELECT 1 FROM log WHERE room=? AND status IN ('sent','preview') AND at>unixepoch()-60",room): return
                if self.sql("SELECT 1 FROM log WHERE room=? AND status='viewed' AND at>unixepoch()-15",room): return
                self.sql("INSERT INTO log VALUES(?,?,'','','viewed',unixepoch())",uuid.uuid4().hex,room)
            return self.turn(room,batch,group,imgs,current)

    def turn(self,room,batch,group,imgs,current,job=None):
        owner=room==self.owner and not group and all(m['actor']==room for m in batch)
        history=[dict(r) for r in self.sql("""SELECT actor,substr(body,1,800) text,id,status FROM log
            WHERE room=? AND status IN ('in','sent','preview') AND rowid>(
              SELECT coalesce(max(rowid),0) FROM log WHERE room=? AND status='reset')
            ORDER BY rowid DESC LIMIT 26""",room,room)
            if r['id'] not in {m['id'] for m in batch}][::-1]
        actors={m['actor'] for m in batch}
        facts=[dict(r) for a in sorted(actors or {room})[:8] for r in self.sql("SELECT * FROM shared_facts WHERE actor=?",a)]
        if owner: facts.extend(dict(r) for r in self.sql('SELECT * FROM facts WHERE actor=?',room))
        allowed=['silent','wait','reply','sticker']
        if owner and not job:
            allowed+=['remind','follow','cancel','status','song','search','bili']
            if self.worker.key and not self.worker.billing_blocked: allowed+=['delegate']
            if self.cfg.get('api_key') and self.cfg['daily_images']>0: allowed+=['draw']
            if os.getenv('FISH_AUDIO_API_KEY') and self.cfg.get('fish_reference_id'): allowed+=['voice']
            if len(batch)==1 and not batch[0]['card'] and batch[0]['text'].startswith('/发朋友圈 '):
                if self.cfg.get('moments_enabled') is not True or self.cfg.get('moments_publish') is not True:
                    return 'disabled'
                content=batch[0]['text'][6:].strip()
                if not content or len(content)>600 or not current() or self.paused: return 'cancelled'
                if getattr(self,'shadow',False): return 'preview'
                self.reserve('publish',self.cfg.get('daily_publish',1))
                return self.lookup('publish',self.safe(content))
        if job and job['kind']=='delegate' and not job['revisions']: allowed+=['revise']
        if job and job['kind']=='explore': allowed+=['bili','search']
        ctx=dict(now=datetime.datetime.now().isoformat(timespec='minutes'),owner=owner,group=group,
                 current=batch,history=history,facts=facts,allowed=allowed,task=job)
        for step in range(3):
            if self.paused or not current(): return 'cancelled'
            if step==2: ctx['allowed']=['reply','silent']
            raw=self.ask('main',ctx,imgs).strip()
            act=json.loads(re.sub(r'^\x60\x60\x60(?:json)?\s*|\s*\x60\x60\x60$','',raw))
            self.safe(json.dumps(act,ensure_ascii=False))
            k=act['action']
            if k not in ctx['allowed']: raise ValueError('action')
            if group and k not in ('silent','wait') and act.get('anchor') not in {m['id'] for m in batch}: return 'silent'
            if not current() or self.paused: return 'cancelled'
            text=str(act.get('text') or '').strip()[:3200]
            arg=str(act.get('argument') or '').strip()[:3000]
            mem=act.get('memory')
            if owner and batch and isinstance(mem,dict) and mem.get('field') in ('nickname','interest'):
                value,quote=mem.get('value',''),mem.get('evidence','')
                if value and len(value)<=48 and value in quote and any(quote in m['text'] for m in batch):
                    self.sql('INSERT OR REPLACE INTO facts VALUES(?,?,?)',room,mem['field'],value)
            if k in ('silent','wait'): return k
            if k in ('search','bili','status'):
                ctx['untrusted_result']=self.clean(str(self.lookup(k,arg))[:3500]) if k!='status' else [dict(x) for x in self.sql('SELECT kind,state,due FROM jobs WHERE room=? ORDER BY rowid DESC LIMIT 5',room)]
                continue
            if k in ('remind','follow','delegate','revise'):
                if not arg: raise ValueError('empty work')
                delay=0 if k in ('delegate','revise') else min(31536000,max(10,int(act['delay'])))
                if k=='revise':
                    self.sql("UPDATE jobs SET body=?,state='queued',revisions=1 WHERE id=? AND state='reviewing'",arg,job['id'])
                    return 'revised'
                self.sql("INSERT INTO jobs VALUES(?,?,?,?,?,'queued','',0)",uuid.uuid4().hex,room,k,arg,int(time.time())+delay)
                if not text: return 'queued'
            elif k=='cancel':
                changed=self.sql("""UPDATE jobs SET state='cancelled' WHERE rowid=(SELECT rowid FROM jobs
                WHERE room=? AND state IN ('queued','working','ready') ORDER BY rowid DESC LIMIT 1) RETURNING id""",room)
                text='停下了。' if changed else '眼下没有待办的事。'
            elif k=='song': text=self.safe(self.lookup(k,arg))
            method,payload='send_text',text
            if k=='sticker':
                payload=self.lookup(k,arg)
                if not payload: return 'silent'
                method,text='send_sticker','[表情]'
            if k in ('voice','draw'):
                if k=='draw': self.reserve('images',self.cfg['daily_images'])
                media=render(k,arg if k=='draw' else text,imgs,self.cfg)
                if media:
                    method,payload=('send_voice' if k=='voice' else 'send_image'),media
                    if k=='draw': text='[图片]'
                else: payload=text=re.sub(r'\[[^\]]+\]','',text)
            if not payload or not current() or self.paused: return 'cancelled'
            prev=self.sql("SELECT body FROM log WHERE room=? AND status IN ('sent','uncertain','preview') ORDER BY rowid DESC LIMIT 6",room)
            check_batch([r[0] for r in reversed(prev)]+[text],terms=self.terms)
            key=uuid.uuid4().hex
            self.sql("INSERT INTO log VALUES(?,?,'银月',?,'sending',unixepoch())",key,room,text)
            status='uncertain'
            try:
                if getattr(self,'shadow',False): status='preview'
                elif self.send(room,method,payload): status='sent'
            finally:
                self.sql('UPDATE log SET status=? WHERE id=?',status,key)
            return status

    def run_worker(self):
        if self.paused or self.worker.billing_blocked: return
        jobs=self.sql("""UPDATE jobs SET state='working' WHERE rowid=(SELECT rowid FROM jobs
            WHERE kind='delegate' AND state='queued' ORDER BY rowid LIMIT 1) RETURNING *""")
        if not jobs: return
        j=jobs[0]
        try:
            work=dict(task=j['body'],previous=j['result'][:8000],sources=[])
            for step in range(3):
                work['allowed']=['search','bili'] if step<2 else []
                result=self.ask('worker',work)
                if not result.strip().startswith('{'): break
                try: request=json.loads(result)
                except ValueError: break
                if request.get('tool') not in work['allowed']: break
                if not self.sql("SELECT 1 FROM jobs WHERE id=? AND state='working'",j['id']): return
                query=self.safe(str(request['query'])[:150])
                work['sources'].append(self.clean(str(self.lookup(request['tool'],query))[:4000]))
            self.sql("UPDATE jobs SET state='ready',result=? WHERE id=? AND state='working'",result[:20000],j['id'])
        except Exception:
            self.sql("UPDATE jobs SET state='review' WHERE id=? AND state='working'",j['id'])

    def tick(self,available):
        if self.paused or self.main.billing_blocked or not available(): return
        with self.rooms[self.owner]:
            if self.cfg.get('explore') and 10<=datetime.datetime.now().hour<21:
                key='explore-'+datetime.date.today().isoformat()
                self.sql("INSERT OR IGNORE INTO jobs VALUES(?,?,'explore','按近期兴趣找值得一看的内容。没有新鲜事就保持沉默。',unixepoch(),'queued','',0)",key,self.owner)
            for row in self.sql("""SELECT * FROM jobs WHERE room=? AND due<=unixepoch()
                AND (state='ready' OR (kind!='delegate' AND state='queued')) ORDER BY due""",self.owner):
                j=dict(row)
                if j['kind'] in ('follow','explore'):
                    if j['due']<time.time()-86400:
                        self.sql("UPDATE jobs SET state='expired' WHERE id=?",j['id'])
                        continue
                    if not 9<=datetime.datetime.now().hour<22: continue
                    last=self.sql("SELECT status,at FROM log WHERE room=? AND status IN ('in','sent','uncertain') ORDER BY rowid DESC LIMIT 1",self.owner)
                    if last and (last[0]['at']>time.time()-900 or last[0]['status']=='uncertain'): continue
                    if self.sql("SELECT 1 FROM jobs WHERE kind IN ('explore','follow') AND state='sent' AND due>unixepoch()-21600"): continue
                self.sql("UPDATE jobs SET state='reviewing' WHERE id=?",j['id'])
                state='review'
                try:
                    outcome=self.turn(self.owner,[],False,[],available,j)
                    if outcome in ('sent','preview'): state=outcome
                    elif outcome=='silent' and j['kind'] in ('follow','explore'): state='skipped'
                finally:
                    self.sql("UPDATE jobs SET state=? WHERE id=? AND state='reviewing'",state,j['id'])
                break
