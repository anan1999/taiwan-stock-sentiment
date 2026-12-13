from unittest import TestCase
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json
import aspects


class AspectTest(TestCase):
    names={'2330':'台積電','2317':'鴻海','6568':'宏觀'}

    def select(self,title,body=''):
        return aspects.select(title,body,self.names,aspects.matcher(self.names))

    def test_contrast(self):
        self.assertEqual(self.select('看好台積電，但看空鴻海'),{'2330':100,'2317':-100})
        self.assertEqual(self.select('看好台積電和鴻海'),{})
        self.assertEqual(self.select('台積電看多','台積電看空'),{'2330':None})

    def test_uncertainty(self):
        for title in ['台積電看多？','不看好台積電','反串看好鴻海','台積電營收優於鴻海','宏觀經濟衰退','台積電帶動台股大漲']:
            with self.subTest(title=title):
                self.assertFalse(self.select(title))

    def test_body(self):
        self.assertEqual(self.select('產業報告','鴻海營收成長。台積電虧損'),{'2317':'鴻海營收成長','2330':'台積電虧損'})

    def test_cache_only(self):
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'scores.json'
            path.write_text(json.dumps({'台積電營收成長':42.5}),encoding='utf8')
            row=['','',['2330','2317']]
            with patch.object(aspects,'SCORES',path),patch.object(aspects,'clauses',return_value=[{'2330':'台積電營收成長'}]):
                aspects.enrich({'rows':[row]})
            self.assertEqual(row[-1],{'2330':42.5,'2317':None})
