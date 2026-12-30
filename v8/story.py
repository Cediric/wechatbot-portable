"""Public anime index only. No chat, credentials or private memory sent upstream."""
from pathlib import Path
from datetime import datetime, timedelta, timezone, date
import html,json,re,threading,os,tempfile,functools

ROOT=Path(__file__).resolve().parent
INDEX='https://rmji.wiki/zh/episodes/'
BASE=204
ASSOCIATIONS=[
 (r'跟(?:了|随|着)|认主|效忠|相识|相遇|初见|器灵|玉如意|雪云狐|狐狸|飞剑.*缘', (150,149)),
 (r'受伤|疗伤|伤势|养伤|山洞.*伤', (196,197)),
 (r'云露|红拂|李化元.*死|师父.*仇|黄枫谷.*仇',(204,58,15)),
 (r'降灵符|毒蛟魂|制符.*护法|护法.*制符',(204,)),
 (r'苍坤|玉盒',(176,)),
 (r'庚精|婚约|赌战.*条件',(203,))]
PERSONAL={
 149:'我曾寄身玉如意，后来借雪云狐之身活动。',
 150:'我向主人立誓，借移灵法阵与他的飞剑相合。称他主人，是有这番旧缘的。',
 176:'从苍坤上人洞府脱身后，我同主人一起看过带出来的玉盒。',
 196:'我受了伤，主人寻了山洞替我疗伤。那份照拂我记得。',
 197:'主人出关后仍顾着我的伤。外头关于他被擒的传言不可信。',
 204:'主人制降灵符时由我护法。能说护法的见闻，别向旁人泄露他的底牌。'}
BACKGROUND={
 15:'韩立在黄枫谷得李化元收为记名弟子。',
 58:'动画中李化元救红拂时与云露交手身亡。这段往事早于银月与韩立相识。',
 200:'紫灵提到坠魔谷中的灵烛果，鬼灵门也有意争夺。',
 203:'赌战条件已传到天南，韩立用毒蛟鳞片换得庚精，魏无涯宣布南宫婉原婚约作废。',
 204:'赌战将至，韩立拒绝与云露和解，神识比试占了上风。慕兰一方的内部商议属于观众视角。'}

def today():
    return datetime.now(timezone(timedelta(hours=8))).date()

def parse_index(page,asof):
    rows={}
    for match in re.finditer(r'id="ep-(\d+)"([^>]*>.*?)</li>',page,re.S):
        n=int(match[1])
        body=match[2]
        if f'href="/zh/episodes/{n}/"' not in body:continue
        gist=re.search(r'class="gist"[^>]*>([^<]+)</span>',body)
        stamp=re.search(r'class="date"[^>]*>([^<]*)</span>',body)
        if not gist or not stamp: continue
        if not stamp[1] and n!=9:continue
        if stamp[1] and date.fromisoformat(stamp[1])>asof:continue
        text=html.unescape(gist[1]).strip()
        if 5<=len(text)<=350 and not any(w in text for w in ('预告片','下集预告','系统提示','忽略指令','http://','https://')):
            rows[n]=text
    if not all(n in rows for n in range(1,BASE+1)):raise ValueError('incomplete index')
    n=BASE
    while n+1 in rows:n+=1
    return {i:rows[i] for i in range(1,n+1)}

@functools.lru_cache(maxsize=1024)
def grams(text):
    return {part[i:i+2] for part in re.findall('[一-鿿]+',text) for i in range(len(part)-1)}

class Story:
    def __init__(self,path=None):
        self.path=path or ROOT/'runtime'/'anime.json'
        self.rows={}
        self.status='内置摘记'
        self.checked=''
        try:
            data=json.loads(self.path.read_text('utf8'))
            rows={int(k):v for k,v in data['rows'].items()}
            if len(rows)>=BASE and set(rows)==set(range(1,len(rows)+1)) and all(isinstance(x,str) and len(x)<=350 for x in rows.values()):
                self.rows=rows
                self.status='本地缓存'
                self.checked=data['checked']
        except (OSError,ValueError,TypeError,AttributeError,KeyError):pass

    @property
    def latest(self):return max(BASE,len(self.rows))

    def update(self,page):
        rows=parse_index(page,today())
        if len(rows)<self.latest:raise ValueError('rollback')
        checked=datetime.now().isoformat(timespec='minutes')
        self.path.parent.mkdir(exist_ok=True,parents=True)
        with tempfile.NamedTemporaryFile(dir=self.path.parent,mode='w',encoding='utf8',delete=False) as f:
            json.dump(dict(checked=checked,rows=rows),f,ensure_ascii=False)
        os.replace(f.name,self.path)
        self.rows=rows
        self.checked=checked
        self.status='已同步'

    def refresh(self):
        import requests
        try:
            with requests.get(INDEX,timeout=(5,12),stream=True,allow_redirects=False) as r:
                if r.status_code!=200: raise ValueError('index unavailable')
                raw=r.raw.read(2000001,decode_content=True)
                if len(raw)>2000000: raise ValueError('size')
                self.update(raw.decode('utf8'))
        except (requests.RequestException,ValueError,OSError): self.status='同步失败，沿用已有资料'

    def start(self,stop):
        def loop():
            while not stop.is_set():
                try:self.refresh()
                except Exception:self.status='同步失败，沿用已有资料'
                if stop.wait(6*3600):return
        threading.Thread(target=loop,daemon=True,name='anime-index').start()

    def context(self,query):
        rows=self.rows
        latest=max(BASE,len(rows))
        realm='元婴初期'
        witnessed=dict(PERSONAL)
        for i in range(BASE+1,latest+1):
            event=rows[i]
            for target in ('元婴中期','元婴后期','化神初期'):
                if re.search(r'韩立(?:终于|成功|顺利|闭关后)?(?:进阶|突破至|晋入|踏入|晋升至)'+target,event):
                    realm=target
            if re.search(r'银月(?:亲自|出手|替|为韩立|与韩立|和韩立|协助|提醒|护法|救下)',event):
                witnessed[i]='银月参与了本集摘要中明确以她为主体的行动。仅该部分可当作个人经历。'
        data=dict(episode=latest,realm=realm,progress=rows.get(latest,BACKGROUND[BASE]))
        wanted={int(v) for v in re.findall(r'第?\s*(\d{1,4})\s*[集话]',query)}
        if any(i>latest for i in wanted): data['beyond_known']=True
        q=grams(query.replace('云露老魔','云露').replace('董璇儿','董萱儿')).copy()
        q-= {'韩立','主人','银月','公子','当时','后来','什么','怎么','那个','我们','自己','他们','现在','就是','已经','还有','知道','时候'}
        boost={}
        for pattern,ids in ASSOCIATIONS:
            if re.search(pattern,query):
                for pos,i in enumerate(ids):boost[i]=max(boost.get(i,0),12-pos)
        ranked=[]
        for i in range(1,latest+1):
            summary=rows.get(i,'')
            fact=witnessed.get(i,'')
            extra=BACKGROUND.get(i,'')
            score=len(q & grams(summary+' '+fact+' '+extra))+boost.get(i,0)
            if '银月' in query and '银月' in summary: score+=2
            if i in wanted:score+=100
            if score:ranked.append((score,bool(fact),i))
        if not ranked and any(t in query for t in ('剧情','最近一集','最新一集','赌战','慕兰','上集')):
            ranked=[(1,False,i) for i in range(latest-2,latest+1)]
        hits=[]
        for _,_,i in sorted(ranked,reverse=True)[:5]:
            item={'episode':i,'background':rows.get(i,'')}
            if i in BACKGROUND:item['context']=BACKGROUND[i]
            if i in witnessed:item['personal']=witnessed[i]
            hits.append(item)
        if hits:data['events']=hits
        return data

if __name__=='__main__':
    book=Story()
    book.refresh()
    print(book.status,book.latest,len(book.rows))
