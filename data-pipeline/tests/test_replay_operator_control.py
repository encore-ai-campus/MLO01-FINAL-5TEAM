import json
from pathlib import Path
import sys
import unittest
import uuid
sys.path[:0]=[str(Path(__file__).resolve().parents[1]),str(Path(__file__).resolve().parents[1]/'data06')]
try:
 import fakeredis
except ImportError:
 fakeredis=None
from reco.replay_control import submit,OperatorControl,keys
from reco.replay_parquet import ReplayClock

@unittest.skipUnless(fakeredis is not None, 'fakeredis with Lua support is needed for operator tests')
class OperatorTests(unittest.TestCase):
 def setUp(self):
  self.client=fakeredis.FakeRedis(decode_responses=True)
  self.run='operator-test';self.now=[0.0]
  self.clock=ReplayClock(1572566400,10,now=lambda:self.now[0])
  self.client.hset('rec:clock:current',mapping={'replay_run_id':self.run,'status':'replaying'})
  self.control=OperatorControl(self.client,self.run)
 def command(self,cmd):
  rid=str(uuid.uuid4());submit(self.client,self.run,cmd,rid);return rid
 def test_pause_stops_logical_time_resume_continues(self):
  self.now[0]=2;self.command('pause');self.control.poll(self.clock);before=self.clock.status()['replay_time']
  self.now[0]=200;self.assertEqual(before,self.clock.status()['replay_time'])
  self.command('resume');self.control.poll(self.clock);self.now[0]=201;self.assertNotEqual(before,self.clock.status()['replay_time'])
 def test_duplicate_request_applies_once(self):
  rid=self.command('pause');self.control.poll(self.clock)
  self.assertEqual(submit(self.client,self.run,'pause',rid),'duplicate')
  self.assertIsNone(self.control.poll(self.clock));self.assertEqual(self.client.hlen(keys(self.run)[2]),1)
 def test_wrong_run_rejected_and_no_new_state(self):
  with self.assertRaises(Exception):submit(self.client,'wrong-run','pause',str(uuid.uuid4()))
  self.assertFalse(self.client.exists(keys('wrong-run')[0]));self.assertFalse(self.clock.paused)
 def test_same_id_different_command_rejected(self):
  rid=self.command('pause')
  with self.assertRaises(Exception):submit(self.client,self.run,'resume',rid)
 def test_clock_change_before_poll_does_not_apply(self):
  self.command('pause');self.client.hset('rec:clock:current','replay_run_id','another-run')
  self.assertIsNone(self.control.poll(self.clock));self.assertFalse(self.clock.paused)
 def test_crash_after_clock_apply_retries_once(self):
  rid=self.command('pause')
  def crash():raise RuntimeError('after apply, before ack')
  with self.assertRaises(RuntimeError):self.control.poll(self.clock,after_apply=crash)
  self.assertTrue(self.clock.paused);self.assertIsNone(self.client.hget(keys(self.run)[2],rid))
  new=OperatorControl(self.client,self.run);receipt=new.poll(self.clock)
  self.assertEqual(receipt['logical_apply_count'],1);self.assertEqual(self.client.hlen(keys(self.run)[2]),1)
 def test_new_controller_restores_applied_pause(self):
  self.command('pause');self.control.poll(self.clock)
  clock=ReplayClock(1572566400,10,now=lambda:self.now[0]);self.assertFalse(clock.paused)
  OperatorControl(self.client,self.run).poll(clock);self.assertTrue(clock.paused)
 def test_status_restores_pause_before_first_publication(self):
  from reco.replay_status import RedisReplayStatus
  self.command('pause');self.control.poll(self.clock)
  new_clock=ReplayClock(1572566400,10,now=lambda:self.now[0])
  status=RedisReplayStatus(self.client,self.run,lambda:{'0':0},interval=60,no_day_pause=True,behavior_topic='test-actions',operator_control=True)
  try:
   status.start(new_clock)
   self.assertTrue(new_clock.paused)
   self.assertEqual(self.client.hget(status.key,'status'),'operator_paused')
  finally:status.close()
 def test_resume_does_not_bypass_daily_boundary(self):
  self.clock.batch_wait=True;rid=self.command('resume');receipt=self.control.poll(self.clock)
  self.assertEqual(receipt['state'],'rejected');self.assertTrue(self.clock.batch_wait)
  self.assertIsNone(self.client.hget(keys(self.run)[3],'last_command'))
 def test_speed_control_is_not_accepted(self):
  with self.assertRaises(ValueError):submit(self.client,self.run,'speed',str(uuid.uuid4()))
 def test_actual_status_heartbeat_applies_operator_commands(self):
  import time
  from reco.replay_status import RedisReplayStatus
  status=RedisReplayStatus(self.client,self.run,lambda:{'0':0},interval=.01,no_day_pause=True,behavior_topic='test-actions',operator_control=True)
  status.start(self.clock)
  try:
   rid=self.command('pause');deadline=time.monotonic()+2
   while not self.client.hget(keys(self.run)[2],rid) and time.monotonic()<deadline:time.sleep(.01)
   self.assertTrue(self.clock.paused)
   rid=self.command('resume');deadline=time.monotonic()+2
   while not self.client.hget(keys(self.run)[2],rid) and time.monotonic()<deadline:time.sleep(.01)
   self.assertFalse(self.clock.paused)
  finally:status.close()

if __name__=='__main__':unittest.main()
