"""Synthesize one event with an isolated v7 source copy. No desktop or network."""
import json,tempfile,sys,shutil,os,threading
from pathlib import Path
from unittest.mock import patch,Mock
import server
from engine import Engine

def test_bridge():
    old=Path.cwd()
    source=old.parent/'wechat-weflow-bridge-ob11'
    if not source.is_dir(): source=old/'bridge'
    with tempfile.TemporaryDirectory(dir=old) as temp:
        root=Path(temp)
        (root/'runtime').mkdir()
        br=root/'bridge'
        br.mkdir()
        for p in source.glob('*.py'):shutil.copy(p,br)
        shutil.copy(source/'config.example.json',br)
        shutil.copy(old/'example.json',root)
        (root/'runtime/local.json').write_text(json.dumps(dict(base='https://example.invalid/v1',owner='wxid_example',private_terms=['testprivate'],bridge=str(br),api_key='mock')))
        sys.path.insert(0,str(br))
        import main,config,state,bridge_core
        import senders,uia_sender,moments_sender,moments_social_sender
        assert isinstance(main.create_sender(),uia_sender.UiaSender)
        assert isinstance(senders.create_moments_sender(),moments_sender.MomentsSender)
        assert isinstance(senders.create_moments_social_sender(),moments_social_sender.MomentsSocialSender)
        config.BOT_WXID='wxid_fake'
        outputs=[]
        class Panel:
            def serve_forever(self):
                import time
                from moments_v8 import Moments
                e=Engine(':memory:',dict(owner='x',private_terms=['testprivate'],base='mock',moments_contacts=['wxid_test'],moments_write=True),None,None)
                e.shadow=False
                m=Moments(e,state,config)
                assert isinstance(m.sender,moments_social_sender.MomentsSocialSender)
                m.feed.fetch=Mock(return_value=[dict(post_id='1234567890',author_id='wxid_test',identity_verified=True,
                    created_at=int(time.time()),content='test',comments=[],liked_by_self=False)])
                m.sender=Mock()
                m.sender.execute_interaction.return_value=dict(status='pending',submit_attempted=True,outcome_uncertain=True)
                e.ask=lambda role,ctx:json.dumps(dict(action='moment',anchor=ctx['moments'][0]['id']))
                m.scan()
                m.feed.fetch.assert_not_called()
                e.cfg['moments_enabled']=True
                m.scan()
                m.next_scan=0
                m.scan()
                assert m.sender.execute_interaction.call_count==1
                assert m.store.pending_snapshot()
                e.db.close()
                b=state.bridge_instance
                assert bridge_core._group_author_prefix({})==''
                b.add_to_buffer(dict(sessionId='wxid_other',senderUsername='wxid_other',type=1,content='ignore',id='561'))
                assert not b.pending_buffers
                b.add_to_buffer(dict(sessionId='wxid_example',sourceName='A',senderUsername='wxid_example',type=1,content='test',id='991'))
                b.process_sender('wxid_example')
                assert outputs==['ok'],outputs
            def server_close(self):pass
        def start(**kw):
            main.initialize_runtime()
            state.running=True
            state.send_cancel.clear()
            state.bridge_instance=bridge_core.WeFlowBridge(None)
        try:
            with patch.object(server,'ROOT',root),patch.object(server,'panel',return_value=Panel()),patch.object(main,'_start_bridge',start),patch.object(main,'_stop_bridge'),patch.object(Engine,'ask',return_value='{"action":"reply","text":"ok"}'),patch.object(bridge_core.WeFlowBridge,'_send',lambda self,m,c,t,**kw: outputs.append(t) or True),patch.object(sys,'argv',['server.py','--live']):
                assert server.account_matches('wxid_fake','wxid_fake_4d0f')
                assert not server.account_matches('wxid_fake','wxid_other')
                with patch('weflow_image._get_weflow_wxid',return_value='wxid_fake'),patch('story.Story.start'):
                    server.launch()
        finally:
            os.chdir(old)
            if state.bridge_instance:state.bridge_instance.close()
            if state.memory_store:state.memory_store.close()
            if state.outbox:state.outbox.close()
            import gc
            import logging
            logging.shutdown()
            gc.collect()

if __name__=='__main__':
    with patch('adapters.Pi.start'): test_bridge()
    print('bridge integration passed')
