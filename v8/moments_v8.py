"""Cache-first Moments. No automatic retries of an uncertain submission."""
import json,time,logging
from collections import deque
from contextlib import contextmanager

TIMINGS=deque(maxlen=30)

@contextmanager
def timing(name):
    start=time.monotonic()
    try: yield
    finally:
        ms=round(1000*(time.monotonic()-start))
        TIMINGS.append(dict(stage=name,ms=ms))
        logging.info("moments stage=%s ms=%d",name,ms)

def bounded_sender(base):
    class ShortVisit(base):
        def _verify_account(self,*args,**kwargs):
            with timing('account'): return super()._verify_account(*args,**kwargs)
        def _verify_author(self,*args,**kwargs):
            with timing('author'): return super()._verify_author(*args,**kwargs)
        def _open_feed(self,*args,**kwargs):
            with timing('open'): return super()._open_feed(*args,**kwargs)
        def _locate_post(self,*args,**kwargs):
            original=self._cancelled
            until=time.monotonic()+4
            self._cancelled=lambda: time.monotonic()>=until or bool(original and original())
            try:
                with timing('locate'): return super()._locate_post(*args,**kwargs)
            finally: self._cancelled=original

        def _comment_receipt(self,*args,**kwargs):
            # Leave the desktop lock. The parent catches this after the click and
            # records an uncertain submission, reconciled by the background scan.
            raise RuntimeError('等待后台核验')

        def execute_interaction(self,action,**kwargs):
            with timing('desktop'):
                result=super().execute_interaction(action,**kwargs)
            if action['type']!='like' and result.get('submit_attempted') and result.get('status')=='accepted_by_ui':
                result.update(ok=False,status='pending',outcome_uncertain=True,error='等待后台核验')
            logging.info('moments outcome=%s stage=%s',result.get('status'),result.get('stage'))
            return result
    return ShortVisit

class Moments:
    def __init__(self,engine,state,config):
        from moments_feed import MomentsFeedClient
        from moments_social_sender import MomentsSocialSender
        self.engine,self.state,self.bot=engine,state,config.BOT_WXID
        self.store=state.moments_interactions
        self.feed=MomentsFeedClient(state.identity_registry)
        self.sender=bounded_sender(MomentsSocialSender)(self.feed)
        self.next_scan=0
        self.contacts=set(engine.cfg.get('moments_contacts',[]))
        self.generation=state.bridge_generation
        self.engine.sql("CREATE TABLE IF NOT EXISTS viewed(candidate TEXT PRIMARY KEY,at INTEGER)")

    def is_set(self):
        return self.engine.paused or self.state.send_cancel.is_set() or self.generation!=self.state.bridge_generation

    def reconcile(self):
        from moments_feed import find_new_self_comment
        with self.store._connection() as db:
            row=db.execute("SELECT * FROM interactions WHERE status='pending' LIMIT 1").fetchone()
        if not row: return False
        if row['type']=='like' or time.time()-row['ts']>300: return True
        post=json.loads(row['source_json'])
        with timing('receipt'):
            fresh=self.feed.read_post_details(post,bot_id=self.bot,cancel_event=self,timeout=3)
        receipt=find_new_self_comment(post,fresh,bot_id=self.bot,text=row['text'],reply_comment_id=row['comment_id'] or '')
        if receipt:
            self.store._finish(row['intent_id'],'completed','WeFlow 已核验新增评论')
        return True

    def scan(self):
        if self.engine.cfg.get('moments_enabled') is not True: return
        if self.is_set() or not self.contacts or self.store._store_error: return
        if not self.engine.shadow and self.reconcile(): return
        if time.monotonic()<self.next_scan: return
        self.next_scan=time.monotonic()+300
        with timing('cache'):
            posts=self.feed.fetch(limit=20,bot_id=self.bot,cancel_event=self)
        def eligible():
            with self.store._connection() as db:
                return self.store._candidates(posts,self.bot,self.contacts,db,int(time.time()))
        candidates={}
        for a in eligible():
            key=a['candidate_id']
            if not self.engine.sql('SELECT 1 FROM viewed WHERE candidate=? AND at>unixepoch()-3600',key):
                candidates[key]=a
            if len(candidates)>=5: break
        if not candidates: return
        listing=[dict(id=k,kind=a['type'],post=self.engine.clean(a['source']['content'][:500]),
                      comment=self.engine.clean(a.get('comment',{}).get('content','')[:250])) for k,a in candidates.items()]
        with timing('decision'):
            raw=self.engine.ask('main',dict(allowed=['silent','moment'],moments=listing,owner=False))
            choice=json.loads(raw)
        for key in candidates:
            self.engine.sql('INSERT OR REPLACE INTO viewed VALUES(?,unixepoch())',key)
        if choice.get('action')!='moment' or self.is_set(): return
        key=choice.get('anchor')
        if key not in candidates: return
        action=candidates[key]
        action['text']='' if action['type']=='like' else self.engine.safe(str(choice.get('text','')).strip())
        if len(action['text'])>180 or (not action['text'] and action['type']!='like'): return
        if self.engine.shadow or not self.engine.cfg.get('moments_write'): return
        if self.engine.sql("SELECT 1 FROM log WHERE status='in' AND at>unixepoch()-30"): return
        if not any(a['candidate_id']==key for a in eligible()): return
        result=self.store._submit(action,self,self.generation,int(time.time()),sender=self.sender)
        logging.info("moments intent=%s",result.get('status'))
