import tempfile,unittest
from pathlib import Path
from story import Story
from engine import Engine
import json

def episode(n,gist='一段已经播出的测试情节',day='2026-01-01'):
    return f'<li id="ep-{n}"><a href="/zh/episodes/{n}/"><span class="gist">{gist}</span></a><span class="date">{day}</span></li>'

class TestStory(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.book=Story(Path(self.temp.name)/'anime.json')
        self.base=''.join(episode(n) for n in range(1,205))

    def test_personal(self):
        for query,ep in [('当年怎么跟了韩立',150),('谁替你疗伤',196),('降灵符',204)]:
            hit=self.book.context(query)['events'][0]
            self.assertEqual(hit['episode'],ep)
            self.assertIn('personal',hit)
        self.assertNotIn('personal',self.book.context('第58集')['events'][0])

    def test_updates(self):
        self.book.update(self.base+episode(205,'银月出手护住同伴。')+episode(206,day='2099-01-01'))
        self.assertEqual(self.book.latest,205)
        self.assertTrue(self.book.context('第206集')['beyond_known'])
        self.assertIn('personal',self.book.context('第205集')['events'][0])
        with self.assertRaises(ValueError):self.book.update(self.base)
        with self.assertRaises(ValueError):self.book.update('<html></html>')
        self.assertEqual(Story(self.book.path).latest,205)

    def test_gap(self):
        self.book.update(self.base+episode(206))
        self.assertEqual(self.book.latest,204)

    def test_realm(self):
        self.book.update(self.base+episode(205,'韩立参加元婴中期修士的会议。'))
        self.assertEqual(self.book.context('境界')['realm'],'元婴初期')
        self.book.update(self.base+episode(205,'韩立成功进阶元婴中期。'))
        self.assertEqual(self.book.context('境界')['realm'],'元婴中期')

    def test_separation(self):
        e=Engine(':memory:',dict(owner='a',private_terms=['privatename'],base='mock',daily_calls=10),None,None)
        self.addCleanup(e.db.close)
        e.story=self.book
        calls=[]
        def ask(ctx,imgs):
            calls.append(ctx)
            return '{"action":"silent"}',1
        e.main.ask=e.worker.ask=ask
        e.receive(e.owner,[dict(actor='a',id='1',text='降灵符')])
        self.book.update(self.base+episode(205))
        e.receive(e.owner,[dict(actor='a',id='2',text='然后呢')])
        self.assertEqual(calls[1]['story']['episode'],205)
        self.assertEqual(calls[1]['story']['events'][0]['episode'],204)
        self.assertEqual(calls[1]['history'][0]['text'],'降灵符')
        e.ask('worker',{'task':'hello'})
        self.assertNotIn('story',calls[-1])

if __name__=='__main__':unittest.main()
