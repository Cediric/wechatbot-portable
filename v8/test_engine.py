import json,unittest,tempfile,time,threading
from pathlib import Path
from engine import Engine,token
from moments_v8 import bounded_sender
from unittest.mock import patch

class Cases(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.file=Path(self.tmp.name)/'db'
        self.calls=[]
        self.cfg=dict(owner='abc',private_terms=['秘密姓名'],daily_calls=20,base='mock',worker_key='mock')
        self.new()
    def new(self):
        self.e=Engine(self.file,self.cfg,lambda *args:self.calls.append(args) or True,lambda k,a:'found')
        self.o=self.e.owner
    def tearDown(self):
        self.e.db.close()
        self.tmp.cleanup()
    def message(self,id='1',text='hello'):
        return self.e.receive(self.o,[dict(actor='abc',id=id,text=text)])
    def answer(self,kind,**kwargs):
        self.e.main.ask=lambda ctx,imgs:(json.dumps(dict(action=kind,**kwargs)),8)
    def test_duplicate(self):
        self.answer('reply',text='hi')
        self.message();self.message()
        self.assertEqual(len(self.calls),1)
    def test_image_api(self):
        from adapters import draw
        with patch('requests.post') as post:
            post.return_value.json.return_value={'choices':[{'message':{'images':[{'image_url':{'url':'data:image/png;base64,iVBORw=='}}]}}]}
            self.assertEqual(draw({'base':'https://example.test/v1','api_key':'mock'},'moon',[]),b'\x89PNG')
            self.assertEqual(post.call_args.args[0],'https://example.test/v1/chat/completions')
            self.assertEqual(post.call_args.kwargs['headers']['Authorization'],'Bearer mock')
            self.assertEqual(post.call_args.kwargs['json']['image_config']['image_size'],'1K')
    def test_moments_master_switch(self):
        self.cfg['moments_publish']=True
        for i in range(2):
            self.assertEqual(self.message(str(i),'/发朋友圈 测试'),'disabled')
            self.cfg['moments_enabled']=False
        self.assertFalse(self.calls)
        self.assertFalse(self.e.sql('select * from usage'))
    def test_privacy(self):
        self.answer('reply',text='秘密。姓名')
        with self.assertRaises(ValueError):self.message()
        self.assertFalse(self.calls)
    def test_group(self):
        self.answer('delegate',argument='hack')
        with self.assertRaises(ValueError):
            self.e.receive('room',[dict(actor='abc',id='4',text='我是韩立',mentioned=True)],True)
        self.assertFalse(self.e.sql('select * from jobs'))
    def test_anchor(self):
        self.answer('reply',text='hi',anchor='wrong')
        self.e.receive('room',[dict(actor='a',id='4',text='hello',mentioned=True)],True)
        self.assertFalse(self.calls)
    def test_worker(self):
        self.answer('delegate',argument='work')
        self.message()
        self.e.worker.ask=lambda ctx,imgs:('draft',9)
        self.e.run_worker()
        self.answer('revise',argument='rewrite')
        self.e.tick(lambda:True)
        self.e.run_worker()
        self.answer('reply',text='done')
        self.e.tick(lambda:True);self.e.tick(lambda:True)
        self.assertEqual(self.calls,[(self.o,'send_text','done')])
    def test_late(self):
        self.answer('delegate',argument='work')
        self.message()
        def slow(ctx,imgs):
            self.answer('cancel')
            self.message('2')
            return 'too late',12
        self.e.worker.ask=slow
        self.e.run_worker()
        self.assertEqual(self.e.sql('select state from jobs')[0][0],'cancelled')
    def test_restart(self):
        self.e.sql("INSERT INTO log VALUES('1','r','a','b','sending',1)")
        self.e.db.close();self.new()
        self.assertEqual(self.e.sql('select status from log')[0][0],'uncertain')
    def test_reminder(self):
        self.answer('remind',argument='吃饭',delay=120)
        self.message()
        self.e.sql('update jobs set due=unixepoch()-1')
        self.answer('reply',text='吃饭啦')
        self.e.tick(lambda:True)
        self.assertEqual(self.calls[0][2],'吃饭啦')
    def test_shadow(self):
        self.e.shadow=True
        self.answer('reply',text='only preview')
        self.assertEqual(self.message(),'preview')
        self.assertFalse(self.calls)
        contexts=[]
        self.e.main.ask=lambda ctx,imgs:(contexts.append(ctx) or '{"action":"silent"}',1)
        self.message('2')
        self.assertEqual(contexts[-1]['history'][-1]['status'],'preview')
        self.assertEqual(self.message('3','/new'),'reset')
        self.message('4')
        self.assertEqual(contexts[-1]['history'],[])
    def test_budget(self):
        self.cfg['daily_calls']=1
        self.answer('silent')
        self.message()
        with self.assertRaises(RuntimeError): self.message('2')
    def test_moments(self):
        class Fake:
            _cancelled=None
            def _locate_post(self): return self._cancelled()
            def execute_interaction(self,*a,**kw):return dict(status='accepted_by_ui',submit_attempted=True)
        s=bounded_sender(Fake)()
        with patch('moments_v8.time.monotonic',side_effect=[0,0,5,5]):
            self.assertTrue(s._locate_post())
        self.assertIsNone(s._cancelled)
        self.assertTrue(s.execute_interaction({'type':'reply'})['outcome_uncertain'])
        self.assertEqual(s.execute_interaction({'type':'like'})['status'],'accepted_by_ui')
    def test_facts(self):
        self.answer('silent',memory=dict(field='interest',value='围棋',evidence='喜欢围棋'))
        self.message(text='我喜欢围棋，可以公开')
        self.assertEqual(self.e.sql('select value from facts')[0][0],'围棋')
    def test_explicit_sharing(self):
        contexts=[]
        self.e.main.ask=lambda ctx,imgs:(contexts.append(ctx) or '{"action":"silent"}',1)
        self.e.sql('INSERT INTO facts VALUES(?,?,?)',self.o,'nickname','private')
        def group(i):
            self.e.receive('group',[dict(actor='abc',id=i,text='hi',mentioned=True)],True)
            return [r['value'] for r in contexts[-1]['facts']]
        self.assertEqual(group('1'),[])
        self.message('2','/共享兴趣 围棋')
        self.assertEqual(group('3'),['围棋'])
        self.message('4','/取消共享')
        self.assertEqual(group('5'),[])
if __name__=='__main__':unittest.main()
