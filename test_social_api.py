from datetime import datetime,timedelta
import unittest
from unittest.mock import patch
import social_api as api

START=datetime(2026,12,12,9,tzinfo=api.TAIPEI)
END=START+timedelta(days=1)


class ApiTest(unittest.TestCase):
    @patch('social_api.fetch')
    def test_post_window_dedupe(self, fetch):
        post=dict(timestamp=START.isoformat(),text='好消息',id='123')
        fetch.side_effect=[{'data':[post],'paging':{'next':'unused','cursors':{'after':'a'}}},
                           {'data':[post,dict(post,id='124',timestamp=END.isoformat())]}]
        rows=api.threads('公司','fake',START,END,2)
        self.assertEqual(1,len(rows))
        self.assertNotIn(post['text'],rows[0]['title'])
        self.assertEqual('a', fetch.call_args.args[1]['after'])

    @patch('social_api.fetch')
    def test_comments(self,fetch):
        def top(i,t):
            return dict(snippet=dict(topLevelComment=dict(id=i,snippet=dict(textDisplay='推',publishedAt=t.isoformat()))))
        fetch.return_value={'items':[top(1,START),top(1,START),top(2,END)]}
        rows=api.youtube('video','fake',START,END,1)
        self.assertEqual(['推'],rows[0]['comments'])
        self.assertNotIn('推',rows[0]['title'])

    @patch('social_api.requests.get')
    def test_no_request_without_opt_in(self,get):
        with patch('sys.argv',['social_api.py','--youtube','abcdefghijk','--authorized']),patch('sys.stderr'):
            with self.assertRaises(SystemExit):
                api.main()
        get.assert_not_called()

    @patch('social_api.requests.get')
    def test_dont_leak(self,get):
        get.return_value.status_code=403
        with self.assertRaisesRegex(RuntimeError,'403') as error:
            api.fetch('https://example.org',{}, {'Authorization':'fake'})
        self.assertNotIn('fake',str(error.exception))


    def test_ephemeral_cleanup_after_failure(self):
        from tempfile import TemporaryDirectory
        import dashboard, watch_data
        with TemporaryDirectory() as tmp:
            cache = api.Path(tmp)
            summary = cache/'summary.json'
            summary.write_text('{"local":1}',encoding='utf8')
            def build():
                self.assertEqual(list(api.batches())[-1][1],[{'source':'test'}])
                summary.write_text('{"local":2}',encoding='utf8')
            with patch.object(api,'ROOT',cache), patch.object(dashboard,'CACHE',cache), patch.object(watch_data,'build',build), patch.object(dashboard,'publish',side_effect=RuntimeError):
                with self.assertRaises(RuntimeError):
                    api.publish_live([{'source':'test'}])
                self.assertEqual(list(api.batches()),[])
                self.assertEqual(api.json.loads(summary.read_bytes()),{'local':1})
