"""Opt-in native DTN7 relay/restart test; no external services are changed."""
import base64
import os
from pathlib import Path
import socket
import tempfile
import time
import unittest
from backend.fleet.dtn import DtnNode
from backend.fleet.store import Store
from backend.fleet.recording import RecorderArchive, project_record
from boats.bluerobotics.backend.logger.records import sensor_record

@unittest.skipUnless(os.environ.get('FLEET_DTND'), 'set FLEET_DTND to a sled-enabled dtnd binary')
class DtnNetworkTest(unittest.TestCase):
    def test_relay_carries_fragments_after_source_disconnect_and_relay_restart(self):
        def port():
            with socket.socket() as s:s.bind(('127.0.0.1',0));return s.getsockname()[1]
        def wait(fn):
            deadline=time.monotonic()+60
            while time.monotonic()<deadline:
                value=fn()
                if value:return value
                time.sleep(.1)
            self.fail('DTN7 relay transition timed out')
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); stores={name:Store(root/name/'archive',name) for name in ['source','relay','gcs']}
            ports={name:(port(),port()) for name in stores}; configs={};nodes=[]
            for name in stores:
                configs[name]=dict(node=name,transport='dtn7',database=str(root/name/'archive'),peers=[other for other in stores if other!=name],bytes_per_second=1000000,
                    dtn7=dict(binary=str(Path(os.environ['FLEET_DTND']).resolve()),workdir=str(root/name/'sled'),api_port=ports[name][0],cla_port=ports[name][1],peers=[]))
            def peer(name):return f'tcp://127.0.0.1:{ports[name][1]}/{name}'
            configs['source']['dtn7']['peers']=[peer('relay')]
            configs['relay']['dtn7']['peers']=[peer('source')]
            configs['gcs']['dtn7']['peers']=[peer('relay')]
            def start(name):
                node=DtnNode(stores[name],b'k'*32,configs[name]);nodes.append(node);node.start();return node
            try:
                relay=start('relay');source=start('source')
                # Incompressible payload forces fragmentation below TCPCL's 64k MRU.
                values=[{'v':i/3} for i in range(3)]+[{'base64':base64.b64encode(os.urandom(150000)).decode()}]
                archive=RecorderArchive(configs['source'],store=stores['source'],agent='worker')
                archive.write_many([sensor_record('sensor', value, timestamp_ns=123, clock='sensor_boot') for value in values])
                ids=wait(lambda:relay.api.json('/status/bundles'))
                wait(lambda:len(relay.api.json('/status/bundles'))>=4)
                bids=relay.api.json('/status/bundles')
                import urllib.parse
                filtered=relay.api.json('/status/store?' + urllib.parse.urlencode({'bid':bids[0]}))
                self.assertEqual(len(filtered),1)
                self.assertTrue(filtered[0].startswith(bids[0]+' '))
                self.assertEqual(relay.api.json('/status/store?bid=missing'),[])
                source.close()
                ids=relay.api.json('/status/bundles');self.assertGreaterEqual(len(ids),4)
                relay.close()
                configs['relay']['dtn7']['peers']=[peer('gcs')]
                shore=start('gcs');relay=start('relay')
                wait(lambda:len(stores['gcs'].records())==4)
                self.assertEqual([project_record(r).payload['data'] for r in stores['gcs'].records()],values)
                self.assertTrue(all(project_record(r).timestamp_ns==123 for r in stores['gcs'].records()))
                self.assertEqual(stores['relay'].tip,0, 'Transit data belongs to native DTN7, not the relay application journal')
                # Return acknowledgements through the relay after the source returns.
                relay.close();configs['relay']['dtn7']['peers']=[peer('gcs'),peer('source')]
                relay=start('relay');source=start('source')
                wait(lambda:stores['source'].status()['pending']==0)
                self.assertEqual(stores['gcs'].tip,4)
                planner=RecorderArchive(configs['gcs'],store=stores['gcs'],agent='planner',destinations=['source'])
                planner.send_message('source',{'task':'resume'},recipient='worker')
                rows=wait(lambda:archive.messages())
                self.assertEqual(rows[0]['sample']['data'],{'task':'resume'})
                wait(lambda:stores['gcs'].status()['pending']==0)
            finally:
                for node in reversed(nodes):node.close()
                for store in stores.values():store.close()

if __name__=='__main__':unittest.main()
