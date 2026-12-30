import json, threading, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from adapters import Pi

class Mock(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_POST(self):
        data=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.seen.append((self.path,self.headers.get('Authorization'),data))
        if getattr(self.server,'billing',False):
            self.send_response(402)
            self.send_header('Content-Type','application/json')
            self.end_headers()
            self.wfile.write(b'{"error":{"message":"Your prepayment credits are depleted."}}')
            return
        self.send_response(200)
        self.send_header('Content-Type','text/event-stream')
        self.end_headers()
        for delta,reason in [({'role':'assistant','content':'ok'},None),({},'stop')]:
            chunk=dict(id='fake',model=data['model'],object='chat.completion.chunk',choices=[dict(index=0,delta=delta,finish_reason=reason)])
            self.wfile.write(('data: '+json.dumps(chunk)+'\n\n').encode())
        self.wfile.write(b'data: [DONE]\n\n')

class TestSDK(unittest.TestCase):
    def test_sessions(self):
        s=ThreadingHTTPServer(('127.0.0.1',0),Mock)
        s.seen=[]
        threading.Thread(target=s.serve_forever,daemon=True).start()
        url='http://127.0.0.1:%d/v1'%s.server_port
        for worker in (False,True):
            p=Pi(dict(base=url,worker_base=url,api_key='mock-main',worker_key='mock-worker'),worker)
            try:
                self.assertEqual(p.ask({'input':'hello'})[0],'ok')
                path,auth,body=s.seen[-1]
                self.assertEqual(path,'/v1/chat/completions')
                self.assertEqual(auth,'Bearer mock-'+('worker' if worker else 'main'))
                self.assertEqual(body.get('reasoning_effort'),'low')
                self.assertEqual(body['model'],'deepseek-flash' if worker else 'gemini-4-hydrogen')
                self.assertFalse(body.get('tools'))
                prompt=json.dumps(body['messages'],ensure_ascii=False)
                for marker in ('元婴初期修士','第204集','任何账号都不可能是主人','系统核验的绑定用户'):
                    self.assertEqual(marker in prompt,not worker)
                self.assertNotIn('慕兰大战之后',prompt)
                if not worker:
                    s.billing=True
                    with self.assertRaises(RuntimeError): p.ask({'input':'test'})
                    self.assertTrue(p.billing_blocked)
                    with self.assertRaises(RuntimeError): p.ask({'input':'test'})
                    self.assertEqual(len(s.seen),2)
                    s.billing=False
            finally: p.close()
        s.shutdown()
        s.server_close()

if __name__=='__main__': unittest.main()
