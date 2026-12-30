"""Standalone v8 entry point. Run under the existing bridge Python environment."""
import argparse, json, os, sys, threading, time, logging
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from adapters import ROOT, image_parts
from engine import Engine,token

def account_matches(expected,selected):
    import re
    return bool(expected) and (expected==selected or bool(re.fullmatch(re.escape(expected)+r'_[a-fA-F0-9]{4}',selected)))

def panel(engine,mode,port):
    class Panel(BaseHTTPRequestHandler):
        def log_message(self,*args): pass
        def do_GET(self):
            if self.headers.get('Host') not in (f'127.0.0.1:{port}',f'localhost:{port}'):
                return self.send_error(403)
            if self.path=='/':
                raw=(ROOT/'panel.html').read_bytes()
                mime='text/html'
            elif self.path=='/status':
                from moments_v8 import TIMINGS
                from adapters import LATENCY
                data=dict(mode=mode,paused=engine.paused,moments_enabled=engine.cfg.get('moments_enabled') is True,
                  latency=list(LATENCY)[-12:][::-1],
                  billing=[k for k in ('main','worker') if getattr(engine,k).billing_blocked],
                  story=dict(latest=engine.story.latest,status=engine.story.status,checked=engine.story.checked),
                  moments=list(TIMINGS)[-12:][::-1],
                  usage=[dict(x) for x in engine.sql("SELECT * FROM usage ORDER BY day DESC LIMIT 6")],
                  jobs=[dict(x) for x in engine.sql("SELECT kind,state,due FROM jobs ORDER BY rowid DESC LIMIT 15")],
                  activity=[dict(x) for x in engine.sql("SELECT status,at FROM log ORDER BY rowid DESC LIMIT 20")])
                raw=json.dumps(data).encode()
                mime='application/json'
            else: return self.send_error(404)
            self.send_response(200)
            self.send_header('Content-Type',mime+'; charset=utf-8')
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Frame-Options','DENY')
            self.end_headers()
            self.wfile.write(raw)
        def do_POST(self):
            if self.headers.get('Origin')!=f'http://127.0.0.1:{port}' or self.path not in ('/pause','/resume') or self.headers.get('X-Local')!='1':
                return self.send_error(403)
            engine.paused=self.path=='/pause'
            self.send_response(204)
            self.end_headers()
    return ThreadingHTTPServer(('127.0.0.1',port),Panel)

def launch():
    parser=argparse.ArgumentParser()
    parser.add_argument('--live',action='store_true')
    parser.add_argument('--port',type=int,default=18761)
    args=parser.parse_args()
    cfg={**json.loads((ROOT/'example.json').read_text('utf8')),**json.loads((ROOT/'runtime/local.json').read_text('utf8'))}
    directory=Path(cfg['bridge']).resolve()
    if not (directory/'config.json').is_file(): raise SystemExit('请先用 setup_local.py 绑定服务器上已配置的 v7 桥接目录')
    if not cfg.get('api_key'): raise SystemExit('缺少主模型凭据')
    if not cfg['base'].startswith('https://'): raise SystemExit('请配置可信的 HTTPS 主接口 base')
    sys.path.insert(0,str(directory))
    os.chdir(directory)
    import main,config,state,stable_id,startup_control,bridge_core
    from bridge_core import WeFlowBridge
    if not config.BOT_WXID: raise SystemExit('必须先绑定机器人微信账号')
    if config.BOT_WXID==cfg.get('owner'): raise SystemExit('银月与公子不能绑定到同一账号')
    def account_changed():
        import weflow_image
        selected=weflow_image._get_weflow_wxid()
        return bool(selected and not account_matches(config.BOT_WXID,selected))
    if account_changed(): raise SystemExit('WeFlow 所选账号与银月不符，已停止启动')
    pid=str(directory/'bridge.pid')
    if not startup_control.acquire_pid(pid): raise SystemExit('旧桥接仍在运行')
    mode='live' if args.live else 'shadow'
    stopped=threading.Event()
    routes={}
    active=threading.local()
    def valid(room):
        if account_changed(): engine.paused=True
        if room not in routes or not state.running or state.paused.is_set(): return False
        bridge,sid,target,group,contact=routes[room]
        rec=(state.identity_registry.get_group_record if group else state.identity_registry.get_private_record)(target)
        return bridge._active() and rec.get('session_id')==sid and not engine.paused
    def send(room,method,payload):
        if not valid(room): return False
        if not args.live: return False
        br,sid,target,group,contact=routes[room]
        if getattr(active,'received',None):
            state.mark_response_started(target,br.generation,active.received)
        return br._send(method,contact,payload,target_id=target,is_group=group,reply_revision=getattr(active,'revision',None))
    def lookup(k,arg):
        if k=='publish':
            if cfg.get('moments_enabled') is not True or cfg.get('moments_publish') is not True: return 'disabled'
            import senders
            pub=state.autopilot
            if pub.pending_snapshot() or not valid(engine.owner): return 'review'
            if not pub.moments_sender: pub.moments_sender=senders.create_moments_sender()
            pub._submit_pending(arg,'',lambda:not valid(engine.owner),state.bridge_generation)
            return 'review' if pub.pending_snapshot() else 'submitted'
        import qq_music,sticker_selector,bili_video,tools
        if k=='song':
            request=qq_music.parse_song_request('点歌 '+arg)
            return qq_music.lookup_song_reply(request or qq_music.SongRequest(''))
        return dict(sticker=sticker_selector.select_sticker,bili=bili_video.public_search,search=tools.web_search)[k](arg)
    engine=Engine(ROOT/'runtime'/(mode+'-'+token(config.BOT_WXID)+'.db'),cfg,send,lookup)
    engine.shadow=not args.live
    previous_add=WeFlowBridge.add_to_buffer
    permitted={cfg['owner'],*cfg['allow']}
    def filtered_add(br,data):
        if account_changed(): engine.paused=True
        if engine.paused: return
        try: sid,_=br._route_identity(data)
        except (ValueError,TypeError): return
        if sid in permitted: return previous_add(br,data)
    def omit_chat_log(record):
        return not str(record.msg).startswith('📩')
    def receive(br,sender_id,entry,msgs):
        sid=entry['session_id_data']
        group=entry['is_group']
        if sid not in [cfg['owner'],*cfg['allow']] or (group and sid==cfg['owner']): return
        if not br._active() or engine.paused: return
        room=token(sid)
        target=stable_id.group_id(sid) if group else stable_id.user_id(sid,sid)
        records=entry['memory_records']
        revision=max((r['reply_revision'] for r in records if isinstance(r.get('reply_revision'),int)),default=None)
        active.revision=revision
        active.received=min((r['at'] for r in records if isinstance(r.get('at'),(float,int))),default=time.monotonic())
        routes[room]=(br,sid,target,group,entry['contact'])
        def current():
            return br._active() and (revision is None or state.reply_revision_active(target,group,br.generation,revision))
        try:
            rows=[dict(id=str(r.get('original_message_id') or ''),actor=r['sender_username'],text=r['text'],mentioned=r.get('mentioned_bot'),card=bool(r.get('share_card'))) for r in records]
            if not group and any(r['actor']!=sid for r in rows): return
            for row,record in zip(rows,records):
                if any(s.get('type')=='record' for s in record.get('segments',[])):
                    row['text']='[收到了语音，当前无转写，不能推断内容。需要时请对方补充文字。]'
            shares=[r for r in records if r.get('video_ref') or r.get('lookup_share')]
            if shares and len({r['actor'] for r in rows})==1:
                notes=br._attach_shared_videos(entry,shares,current)
                rows[-1]['text']+=' '+(' '.join(notes)).replace(shares[-1]['sender_username'],'发言者')
            paths=[s['data']['file'] for s in entry.get('forward_segments',[]) if s.get('type')=='image' and s.get('data',{}).get('file')]
            images=image_parts(paths) if len({r['actor'] for r in rows})==1 else []
            engine.receive(room,rows,group,images,current)
        except Exception as exc: logging.error('v8 receive: %s',type(exc).__name__)
        finally: active.revision=active.received=None
    def loop(fn,delay):
        while not stopped.wait(delay):
            try: fn()
            except Exception as exc: logging.error('v8 schedule: %s',type(exc).__name__)
    http=panel(engine,mode,args.port)
    try:
        config.AUTOPILOT_ENABLED=config.MOMENTS_INTERACTIONS_ENABLED=config.BILI_SHARE_ENABLED=False
        config.MEMORY_ENABLED=False
        config.GROUP_REPLY_MODE='batch' if cfg['groups']=='batch' else 'mention'
        main._run_ob_client=lambda *_:None
        bridge_core.log.addFilter(omit_chat_log)
        bridge_core._group_author_prefix=lambda ident:''
        WeFlowBridge.add_to_buffer=filtered_add
        WeFlowBridge._publish_event=lambda *_a,**_kw:True
        WeFlowBridge._process_sender_body=receive
        engine.main.start()
        main._start_bridge(supervised_boot=True)
        if cfg.get('anime_sync',True): engine.story.start(stopped)
        if cfg.get('moments_enabled') is True and cfg.get('moments_contacts'):
            from moments_v8 import Moments
            moments=Moments(engine,state,config)
            threading.Thread(target=loop,args=(moments.scan,10),daemon=True).start()
        for fn,delay in [(engine.run_worker,2),(lambda:engine.tick(lambda:valid(engine.owner)),8)]:
            threading.Thread(target=loop,args=(fn,delay),daemon=True).start()
        print('Yinyue',mode,f'http://127.0.0.1:{args.port}',flush=True)
        http.serve_forever()
    finally:
        engine.paused=True
        stopped.set()
        http.server_close()
        engine.main.close()
        engine.worker.close()
        main._stop_bridge(user_requested=False)
        with engine.lock:
            engine.db.close()
        startup_control.release_pid(pid)

if __name__=='__main__': launch()
