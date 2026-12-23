import unittest
from unittest.mock import patch
import news
from datetime import datetime,timezone
now=datetime(2026,12,23,tzinfo=timezone.utc)
url='https://bitcoincore.org/en/test/'
sample=news.event('Bitcoin Core',now,'test',url)
def xml(day,link):
    return f'<rss><item><title>Update</title><link>{link}</link><pubDate>{day}</pubDate></item></rss>'.encode()

class Monitor(unittest.TestCase):
    def test_source(self):
        for day,link,count in [('2026-12-22T00:00:00Z',url,1),('2026-12-24T00:00:00Z',url,0),('2026-12-22T00:00:00Z',url.replace('.org','.org.evil'),0)]:
            with patch.object(news,'get',return_value=xml(day,link)):
                self.assertEqual(len(news.feed('Bitcoin Core',now,set())[0]),count)
    def test_media(self):
        with patch.object(news,'get',return_value=b'<a href="https://localhost/private">Quantum</a>'):
            self.assertIsNone(news.trace('Decrypt',now,'Quantum','https://decrypt.co/test'))
        with patch.object(news,'get',side_effect=[b'<article><a href="https://www.nist.gov/news/item"></a></article>',b'<title>NIST post-quantum update</title>']):
            self.assertEqual(news.trace('Decrypt',now,'Quantum','https://decrypt.co/test')['url'],'https://www.nist.gov/news/item')
    def test_old_preserved(self):
        with patch.object(news,'FEEDS',{}),patch.object(news,'github',side_effect=[OSError(),([],[])]):
            rows,status=news.scan([sample],now)
            self.assertEqual(rows,[sample])
            self.assertEqual(status['errors'],['Anthropic'])
    def test_repeat_and_incomplete(self):
        doc={'events':[]}
        for _ in range(2):
            news.merge(doc,[sample],[[now.timestamp()*1000,1,1,1,1]],now)
        self.assertEqual(len(doc['events']),1)
        self.assertIsNone(doc['events'][0]['close'])

if __name__=='__main__': unittest.main()
