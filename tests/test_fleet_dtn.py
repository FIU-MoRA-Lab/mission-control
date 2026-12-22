"""BPv7 corruption and archive-before-delete boundary tests."""
from io import BytesIO
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
from backend.fleet import bpv7
from backend.fleet.dtn import DtnNode, _drain_daemon_log
from backend.fleet.store import Store

class DtnTest(unittest.TestCase):
    def test_daemon_log_caps_legacy_and_continued_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "dtnd.log"
            path.write_bytes(b"old " * 10 + b"old tail")
            _drain_daemon_log(BytesIO(b""), path, limit=8)
            self.assertEqual(path.read_bytes(), b"old tail")

            _drain_daemon_log(BytesIO(b"first...second..third..."), path, limit=8)
            self.assertEqual(path.read_bytes(), b"third...")
            self.assertEqual(path.with_suffix(".log.1").read_bytes(), b"second..")

    def test_crc_and_corruption(self):
        self.assertEqual(bpv7.crc32c(b'123456789').hex(), 'e3069283')
        bid,packet=bpv7.create('dtn://a/', 'dtn://b/fleet', 1, b'float=1.25')
        self.assertEqual(bpv7.decode(packet)['id'],bid)
        self.assertEqual(bpv7.decode(packet)['payload'],b'float=1.25')
        with self.assertRaises(ValueError):
            bpv7.decode(packet.replace(b'1.25',b'2.25'))

    def test_retention_needs_body_or_completed_tombstone(self):
        import urllib.error
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'source','a')
            try:
                node=DtnNode(store,b'k'*32,dict(node='a',peers=['b'],dtn7=dict(binary='unused',workdir=tmp,api_port=3300,cla_port=4556)))
                bid,packet=bpv7.create('dtn://a/','dtn://b/fleet',1,b'frame')
                class Api:
                    status='ForwardPending'
                    body=None
                    def json(self,path):return [bid+' {'+self.status+'}']
                    def call(self,*args,**kwargs):
                        if self.body is None:raise urllib.error.HTTPError('local',404,'missing',{},None)
                        return self.body
                api=Api();node.api=api
                self.assertFalse(node._confirmed(bid))
                api.body=packet;self.assertTrue(node._confirmed(bid))
                api.body=None;api.status='Deleted';self.assertTrue(node._confirmed(bid))
            finally:store.close()

    def test_unconfirmed_api_handoff_renews_id_without_replaying_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'source','a')
            try:
                node=DtnNode(store,b'k'*32,dict(node='a',peers=['b'],dtn7=dict(binary='unused',workdir=tmp,api_port=3300,cla_port=4556)))
                store.append('sensor',{'v':1.25},destination='b')
                node.stage();node._batch_since-=1;node.stage()
                before=store.db.execute('SELECT * FROM dtn_outbox').fetchone()
                class Api:
                    confirmed=False
                    def json(self,path):
                        row=store.db.execute('SELECT bid FROM dtn_outbox').fetchone()
                        return [row['bid']+' {Deleted}'] if self.confirmed else []
                    def call(self,*args,**kwargs):return b''
                api=Api();node.api=api
                with patch('backend.fleet.dtn.HANDOFF_TIMEOUT',0):
                    with self.assertRaisesRegex(RuntimeError,'fresh local bundle ID'):node.submit()
                after=store.db.execute('SELECT * FROM dtn_outbox').fetchone()
                self.assertNotEqual(before['bid'],after['bid'])
                self.assertEqual(bpv7.decode(before['packet'])['payload'],bpv7.decode(after['packet'])['payload'])
                self.assertEqual(after['handed_off'],0)
                self.assertEqual(store.tip,1)
                api.confirmed=True;self.assertTrue(node.submit())
                self.assertEqual(store.db.execute('SELECT packet FROM dtn_outbox').fetchone()[0],None)
                self.assertFalse(node.submit())
            finally:store.close()

    def test_archive_failure_keeps_native_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            a=Store(Path(tmp)/'a','a'); b=Store(Path(tmp)/'b','b')
            def node(store,peer):
                return DtnNode(store,b'k'*32,dict(node=store.node,peers=[peer],dtn7=dict(binary='unused',workdir=tmp,api_port=3300,cla_port=4556)))
            try:
                source=node(a,'b'); sink=node(b,'a')
                a.append('sensor',{'v':1.25},destination='b')
                source.stage(); source._batch_since-=1; source.stage()
                row=a.db.execute('SELECT bid,packet FROM dtn_outbox').fetchone()
                class Api:
                    deleted=False
                    def json(self,path):return [row['bid']]
                    def call(self,path,data=None,**kw):
                        if path.startswith('/delete'):self.deleted=True;return b''
                        return row['packet']
                api=Api();sink.api=api
                original=b._insert
                def fail(*args,**kw):raise OSError('disk failure')
                b._insert=fail
                with self.assertRaises(OSError):sink.receive()
                self.assertFalse(api.deleted)
                self.assertEqual(b.tip,0)
                b._insert=original
                sink.receive()
                self.assertTrue(api.deleted)
                self.assertEqual(b.records()[0]['sample'],{'v':1.25})
                sink.receive()
                self.assertEqual(b.tip,1)
                self.assertEqual(b.db.execute('SELECT count(*) FROM dtn_outbox').fetchone()[0],1)
            finally:a.close();b.close()

if __name__=='__main__':unittest.main()
