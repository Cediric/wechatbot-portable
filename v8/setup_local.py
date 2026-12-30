"""Import only identity binding and private filter locally. No provider secrets from v7."""
import json,sys,zipfile,re
from pathlib import Path
root=Path(__file__).resolve().parent
local=root/'runtime/local.json'
local.parent.mkdir(exist_ok=True)
cfg=json.loads((local if local.exists() else root/'example.json').read_text('utf8'))
src=Path(sys.argv[1])
if src.is_dir():
    old=json.loads((src/'config.json').read_text('utf-8-sig'))
else:
    with zipfile.ZipFile(src) as z:
        old=json.loads(z.read('微信bot/wechat-weflow-bridge-ob11/config.json').decode('utf-8-sig'))
ids=old.get('bot_owner_wechat_ids',[])
if isinstance(ids,str): ids=ids.split(',')
ids=[v.strip() for v in ids if v.strip()]
if len(ids)==1 and not cfg.get('owner'): cfg['owner']=ids[0]
if src.is_dir(): cfg['bridge']=str(src.resolve())
local.write_text(json.dumps(cfg,indent=2),encoding='utf8')
print('Owner configured:',bool(cfg.get('owner')), 'Privacy configured:',bool(cfg.get('private_terms')))
