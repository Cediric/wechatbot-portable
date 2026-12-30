import base64, concurrent.futures, json, os, subprocess, threading, uuid
import time
from collections import deque
LATENCY=deque(maxlen=50)
from pathlib import Path

ROOT=Path(__file__).resolve().parent
MODELS=json.loads((ROOT/'models.json').read_text('utf8'))

class Pi:
    def __init__(self, cfg, worker=False):
        self.lock=threading.RLock()
        self.pending={}
        self.proc=None
        self.billing_blocked=False
        self.worker=worker
        self.key=(os.getenv('YINYUE_WORKER_KEY') or cfg.get('worker_key')) if worker else cfg.get('api_key')
        self.base=cfg.get('worker_base','') if worker else cfg['base']
        self.model=cfg.get('worker_model','') if worker else MODELS['main']['model']

    def start(self):
        if not self.key:
            raise RuntimeError("missing credential")
        env={k:v for k,v in os.environ.items() if k.upper() in {
            'SYSTEMROOT','PATH','PATHEXT','USERPROFILE','HOME','TEMP','TMP','WINDIR','COMSPEC','APPDATA','LOCALAPPDATA'}}
        env.update(PI_ENDPOINT=self.base, PI_MODEL=self.model, **({'PI_SECRET':self.key} if self.base else {'GEMINI_API_KEY':self.key}))
        proc=subprocess.Popen(['node',str(ROOT/'pi.mjs')]+(['--worker'] if self.worker else []),
            cwd=ROOT,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,encoding='utf8',
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        self.proc=proc
        def read():
            try:
                for line in proc.stdout:
                    try: data=json.loads(line)
                    except ValueError: continue
                    with self.lock:
                        f=self.pending.pop(data.get('id'),None)
                        if f: f.set_result(data)
            finally:
                proc.wait()
                proc.stdin.close()
                proc.stdout.close()
                with self.lock:
                    if self.proc is proc:
                        for f in self.pending.values(): f.set_exception(RuntimeError("pi stopped"))
                        self.pending.clear()
                        self.proc=None
        threading.Thread(target=read,daemon=True).start()

    def ask(self,context,images=()):
        if self.billing_blocked: raise RuntimeError('billing')
        started=time.monotonic()
        key=uuid.uuid4().hex
        f=concurrent.futures.Future()
        try:
            with self.lock:
                if not self.proc: self.start()
                self.pending[key]=f
                self.proc.stdin.write(json.dumps(dict(id=key,context=context,images=images),ensure_ascii=False)+'\n')
                self.proc.stdin.flush()
            data=f.result(timeout=180 if self.worker else 95)
            if data.get('error')=='billing': self.billing_blocked=True
            if not data.get('answer'): raise RuntimeError('pi failed')
            LATENCY.append(dict(kind='worker' if self.worker else 'main',first=data.get('firstMs'),
                                total=round((time.monotonic()-started)*1000),api=data.get('totalMs')))
            return data['answer'],data.get('usage',0)
        finally:
            with self.lock: self.pending.pop(key,None)

    def close(self):
        with self.lock:
            if self.proc:
                self.proc.terminate()
                self.proc.wait(timeout=5)

def image_parts(paths):
    result=[]
    total=0
    for item in paths:
        p=Path(item)
        if not p.is_file() or p.stat().st_size>6000000: continue
        raw=p.read_bytes()
        mime='image/png' if raw.startswith(b'\x89PNG') else 'image/jpeg' if raw.startswith(b'\xff\xd8') else None
        if not mime or total+len(raw)>9000000: continue
        total+=len(raw)
        result.append(dict(type='image',mimeType=mime,data=base64.b64encode(raw).decode()))
        if len(result)>=6: break
    return result

def draw(cfg,script,images):
    import requests,re
    v=MODELS['image']
    parts=[{'type':'text','text':script}]
    for x in images[:1]:
        parts.append({'type':'image_url','image_url':{'url':'data:'+x['mimeType']+';base64,'+x['data']}})
    response=requests.post(cfg['base'].rstrip('/')+'/chat/completions',
        headers={'Authorization':'Bearer '+cfg['api_key']},
        json={'model':v['model'],'messages':[{'role':'user','content':parts}],
              'modalities':['image','text'],'image_config':{'image_size':'1K'},'stream':False},
        allow_redirects=False,timeout=(12,155))
    response.raise_for_status()
    result=response.json()
    message=result['choices'][0]['message']
    for item in [*(message.get('images') or []),message.get('content')]:
        for chunk in (item if isinstance(item,list) else [item]):
            if isinstance(chunk,dict):
                field=chunk.get('image_url') or chunk.get('url') or chunk.get('text')
                chunk=field.get('url') if isinstance(field,dict) else field
            if isinstance(chunk,str):
                m=re.search(r'data:image/(?:png|jpeg|webp);base64,([A-Za-z0-9+/=]+)',chunk)
                if m: return base64.b64decode(m[1],validate=True)
    raise ValueError('Missing inline image')

def render(kind,script,images,cfg):
    import requests
    started=time.monotonic()
    if kind=='voice':
        v=MODELS['voice']
        response=requests.post('https://api.fish.audio/v1/tts',
            headers={**v['headers'],'Authorization':'Bearer '+os.environ['FISH_AUDIO_API_KEY']},
            json={**v['body_defaults'],'reference_id':cfg['fish_reference_id'],'text':script},allow_redirects=False,timeout=45)
        if response.status_code in (402,429): return None
        response.raise_for_status()
        raw=response.content
        if not (raw.startswith(b'ID3') or raw[:1]==b'\xff'): raise ValueError('bad audio')
        ext='.mp3'
    else:
        raw=draw(cfg,script,images)
        if raw.startswith(b'\x89PNG'): ext='.png'
        elif raw.startswith(b'\xff\xd8'): ext='.jpg'
        elif raw[:4]==b'RIFF' and raw[8:12]==b'WEBP': ext='.webp'
        else: raise ValueError('bad image')
    path=ROOT/'runtime'/(uuid.uuid4().hex+ext)
    path.write_bytes(raw)
    LATENCY.append(dict(kind=kind,first=None,total=round((time.monotonic()-started)*1000)))
    return str(path)
