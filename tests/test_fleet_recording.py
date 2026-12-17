"""Canonical recorder archive, safe Rerun replay, and multi-agent mailbox checks."""
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from backend.fleet.recording import ArchiveFeed, RecorderArchive, project_record
from boats.bluerobotics.backend.logger.records import input_record, sensor_record
from boats.bluerobotics.backend.logger.session_recorder import SessionRecorder
from rerun.chunk import RrdReader


class FleetRecordingTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = self.root/'node.json'
        self.config.write_text(json.dumps(dict(node='pi', database='archive.sqlite',key_file='key',
            transport='dtn7',peers=['gcs','relay'],destination='gcs',
            dtn7=dict(binary='unused',workdir='sled',api_port=3000,cla_port=4556))))

    def recorder(self, **kw):
        return SessionRecorder(self.root/'capture',formats=('sqlite',),fleet_config=self.config,fleet_agent='boat_a',**kw)

    def test_full_records_commit_then_project_without_feedback(self):
        records = [sensor_record('water',{'float':21.5,'channels':[1.0,2.0],'valid':True},
                     timestamp_ns=123,clock='sensor_boot',metadata={'units':{'float':'degC'}}),
                   input_record({'nan':float('nan'),'state':None})]
        with self.recorder() as recorder:
            for record in records:recorder.write(record)
            recorder.flush()
            self.assertEqual(recorder.fleet_archive.committed,2)
            feed=ArchiveFeed(self.config,after=0)
            self.addCleanup(feed.close)
            projected=[];feed.poll(projected.append)
            self.assertEqual(len(projected),2)
            self.assertEqual(projected[0].timestamp_ns,123)
            self.assertEqual(projected[0].payload['sensor_metadata'],records[0].payload['sensor_metadata'])
            self.assertTrue(math.isnan(projected[1].payload['data']['nan']))
            self.assertEqual(projected[0].topic,'/agents/pi/boat_a/gcs/sensors/water')
            for record in projected:recorder.write(record)
            recorder.flush()
            self.assertEqual(recorder.fleet_archive.committed,2)
            self.assertEqual(recorder.fleet_archive.store.tip,2)

    def test_sql_failure_does_not_publish_a_committed_record(self):
        with self.recorder() as recorder:
            observed=[];recorder.subscribe(observed.append)
            with patch.object(recorder.fleet_archive,'write_many',side_effect=OSError('disk full')):
                recorder.write(input_record({'x':1}))
                with self.assertRaisesRegex(RuntimeError,'uncommitted'):recorder.flush()
            self.assertEqual(observed,[])
            self.assertEqual(recorder.msg_count,0)
            self.assertEqual(recorder.fleet_archive.store.tip,0)
            self.assertEqual(len(recorder._failed_records),1)
            with self.assertRaises(RuntimeError):recorder.write(input_record({'x':2}))

    def test_pause_and_explicit_mailbox_recipient_and_expiry(self):
        recorder=self.recorder();recorder.open(defer_files=True)
        self.addCleanup(recorder.close)
        recorder.write(input_record({'x':1}));recorder.flush();self.assertEqual(recorder.fleet_archive.store.tip,1)
        self.assertFalse((self.root/'capture.jsonl').exists())
        recorder.send_message('pi',{'task':'survey'},recipient='worker')
        recorder.send_message('pi',{'task':'wrong recipient'},recipient='other')
        recorder.send_message('pi',{'task':'expired'},recipient='worker',ttl=.000001)
        worker=RecorderArchive(self.config,agent='worker');self.addCleanup(worker.close)
        rows=worker.messages()
        self.assertEqual([r['sample']['data'] for r in rows],[{'task':'survey'}])
        self.assertEqual(worker.messages(after=rows[-1]['index']),[])
        with self.assertRaises(ValueError):recorder.send_message('unknown',{})
        recorder.set_recording(True);recorder.write(input_record({'x':2}));recorder.flush()
        self.assertEqual(recorder.fleet_archive.committed,2)

    def test_save_seals_files_but_archive_keeps_running(self):
        r=SessionRecorder(self.root/'manual',formats=('jsonl',),fleet_config=self.config,fleet_agent='boat_a')
        try:
            r.open(defer_files=True)
            r.write(input_record({'phase':'paused'}));r.flush()
            self.assertFalse((self.root/'manual.jsonl').exists())
            r.set_recording(True);r.write(input_record({'phase':'recording'}));r.flush()
            r.save_files()
            saved=(self.root/'manual.jsonl').read_bytes()
            r.write(input_record({'phase':'saved'}));r.flush()
            self.assertEqual((self.root/'manual.jsonl').read_bytes(),saved)
            self.assertEqual(r.fleet_archive.committed,3)
            self.assertFalse(r._closed)
            self.assertTrue(r._files_saved)
        finally:r.close()

    def test_reader_retries_failed_projection_and_fanout_is_scoped(self):
        archive=RecorderArchive(self.config,agent='boat_a',destinations=['gcs','relay']);self.addCleanup(archive.close)
        archive.write(sensor_record('water',{'v':1.5}))
        feed=ArchiveFeed(self.config,after=0);self.addCleanup(feed.close)
        with self.assertRaises(OSError):feed.poll(lambda _:(_ for _ in ()).throw(OSError('viewer unavailable')))
        self.assertEqual(feed.after,0)
        records=[];feed.poll(records.append)
        self.assertEqual(len(records),2)
        self.assertEqual(len({r.topic for r in records}),2)
        self.assertEqual(feed.poll(records.append),0)

    def test_actual_rerun_export_retains_source_clock_and_namespace(self):
        with self.recorder() as recorder:
            recorder.write(sensor_record('water',{'v':1.5},timestamp_ns=12,clock='sensor_boot'))
            recorder.flush()
        output=self.root/'history.rrd'
        result=subprocess.run([sys.executable,'-m','backend.fleet','--config',str(self.config),'rerun','--output',str(output)],capture_output=True,text=True,timeout=30)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(json.loads(result.stdout)['records'],1)
        paths=set();clocks=set()
        for chunk in RrdReader(output).stream():
            paths.add(chunk.entity_path);clocks.update(chunk.to_record_batch().schema.names)
        self.assertIn('/agents/pi/boat_a/gcs/sensors/water/v',paths)
        self.assertTrue(any(clock.startswith('sensor_boot_water_') for clock in clocks))
        check=subprocess.run([sys.executable,'-m','rerun','rrd','verify',str(output)],capture_output=True,text=True,timeout=20)
        self.assertEqual(check.returncode,0,check.stderr)

    def test_sqlite_only_recorder_needs_no_viewer_or_mavlink(self):
        code="""import sys
from boats.bluerobotics.backend.logger.session_recorder import SessionRecorder
from boats.bluerobotics.backend.logger.records import sensor_record
with SessionRecorder(formats=('sqlite',),auto_path=False,fleet_config=sys.argv[1],fleet_agent='sensor') as r:
 r.write(sensor_record('water',{'v':2.5}));r.flush()
assert not any(name in sys.modules for name in ['rerun','pymavlink','mcap'])
"""
        result=subprocess.run([sys.executable,'-c',code,str(self.config)],capture_output=True,text=True,timeout=15)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_workspace_save_and_new_session_keep_continuous_archive(self):
        import os
        from boats.bluerobotics.backend.vehicle.vehicle import Vehicle
        from boats.bluerobotics.backend.application.workspace import MissionWorkspace
        from backend.mapping.tiles import RasterTiles
        root=Path(__file__).resolve().parents[1]
        with patch.dict(os.environ, {'MISSION_CONTROL_DATA_DIR':str(self.root/'data')}):
            r=SessionRecorder(self.root/'workspace',fleet_config=self.config,fleet_agent='boat_a')
            vehicle=Vehicle(recorder=r)
            workspace=MissionWorkspace(vehicle,RasterTiles(root/'assets/fiu-basemap',self.root/'cache'),None,demo=True,inputs=False)
            try:
                r.open(defer_files=True)
                r.log_sensor('water',{'phase':1});r.flush()
                self.assertEqual(r.fleet_archive.committed,1)
                workspace.command('recording_control',{'operation':'record'})
                r.log_sensor('water',{'phase':2});r.flush()
                workspace.command('recording_control',{'operation':'save'})
                self.assertFalse(r._closed)
                r.log_sensor('water',{'phase':3});r.flush()
                self.assertEqual(r.fleet_archive.committed,3)
                workspace.command('recording_control',{'operation':'record'})
                current=vehicle.recorder
                self.assertIsNot(current,r)
                current.log_sensor('water',{'phase':4});current.flush()
                self.assertEqual(len(current.fleet_archive.store.records()),4)
                workspace._fleet_feed.poll(current.write)
                current.flush()
                self.assertEqual(len(current.fleet_archive.store.records()),4)
                self.assertFalse(vehicle.is_armed)
                self.assertIsNone(vehicle.master)
            finally:workspace.close()

    def test_surveyor_save_keeps_archive_and_history_projection(self):
        from boats.surveyor.backend.recording import SurveyorRecorder
        from boats.surveyor.backend.visualization import SurveyorVisualization
        r=SurveyorRecorder(self.root/'surveyor-continuous.jsonl',fleet_config=self.config)
        v=SurveyorVisualization(r)
        try:
            r.open(defer_files=True)
            self.assertTrue(r.record('sensor_sample',sensor='water',data={'v':1.5}));r.flush()
            r.set_recording(True)
            r.record('sensor_sample',sensor='water',data={'v':2.5});r.flush()
            r.save_files();v.save_files()
            saved=r.output_path.read_bytes()
            self.assertTrue(r.record('sensor_sample',sensor='water',data={'v':3.5}));r.flush()
            self.assertEqual(r.output_path.read_bytes(),saved)
            self.assertEqual(len(r.fleet_archive.store.records()),3)
            v._fleet_feed.poll(v._fleet_record)
            self.assertTrue(any(path.startswith('/agents/pi/surveyor/') for path in v.fields))
        finally:r.close();v.close()

    def test_surveyor_uses_the_same_archive(self):
        from boats.surveyor.backend.recording import SurveyorRecorder
        r=SurveyorRecorder(self.root/'surveyor.jsonl',fleet_config=self.config)
        try:
            r.open();self.assertTrue(r.record('sensor_sample',sensor='water',data={'v':3.25}));r.flush()
            rows=r.fleet_archive.store.records()
            self.assertEqual(rows[0]['sample']['agent'],'surveyor')
            restored=project_record(rows[0])
            self.assertEqual(restored.payload['data']['data']['v'],3.25)
            self.assertEqual(json.loads(restored.payload['surveyor_event'])['event'],'sensor_sample')
        finally:r.close()

if __name__=='__main__':unittest.main()
