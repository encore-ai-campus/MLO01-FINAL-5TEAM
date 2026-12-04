"""Finish a trial report on the VM even when the laptop disconnects."""
import fcntl,hashlib,json,os,sys,time,zipfile
from datetime import datetime,timezone
from pathlib import Path
run=sys.argv[1];preview='--preview' in sys.argv
assert run=='vm167day-582ef7cfc0'
state=Path('/opt/team5-vm-test/state');folder=state/'data01-day'/run;home=Path('/home/infra-admin/data01-final-20261203')
lock=(folder/'finalizer.lock').open('a');fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
manifest=home/(run+'-finalization.json');deadline=time.monotonic()+16*3600
while True:
 try:p=json.loads((folder/'progress.json').read_text())
 except (FileNotFoundError,json.JSONDecodeError):time.sleep(5);continue
 status={'run_id':run,'stage':'watching','trial_stage':p['stage'],'complete_conditions':list(p.get('cases',{})),'updated_at_utc':datetime.now(timezone.utc).isoformat()}
 manifest.write_text(json.dumps(status,indent=2));manifest.chmod(0o644)
 if preview or p.get('complete') or (p.get('stage')=='failed' and (p.get('recovery_exhausted') or not p.get('recovery_manager_enabled'))) or time.monotonic()>deadline:break
 time.sleep(30)
complete=bool(p.get('complete')) and set(p.get('cases',{}))=={'asap','500ms','1s'}
records=[]
for event in p.get('automatic_restarts',[]):
 if 'at_utc' not in event:continue
 name=event['container'];case,role=name.rsplit('-',1);log=state/'split'/case/'vm-logs'/(role+'.log');cause='unclassified worker exit';evidence=[]
 if log.exists():
  chunks=log.read_text(errors='replace').split('DATA01_AUTOMATIC_RESTART ')
  segment=chunks[0]
  for index,chunk in enumerate(chunks[1:],1):
   try:marker=json.loads(chunk.splitlines()[0])
   except (ValueError,IndexError):continue
   if marker.get('at_utc')==event['at_utc']:segment=chunks[index-1];break
  if 'java.lang.OutOfMemoryError: Java heap space' in segment:cause='Delta/Spark Java heap exhaustion'
  elif 'Kafka did not acknowledge all decisions' in segment:cause='Kafka publish acknowledgement timeout'
  evidence=[line[:1000] for line in segment.splitlines() if any(t in line for t in ['OutOfMemoryError','Kafka did not acknowledge all decisions','Failed to acquire transactional PID'])][-6:]
 records.append({**event,'cause':cause,'evidence':evidence,'source':str(log)})
rows=[];values={}
for label in ['asap','500ms','1s']:
 c=p.get('cases',{}).get(label)
 if not c:rows.append(f'| {label} | 미완료 | 미확정 | 미확정 | 미확정 | 미확정 |');continue
 i=c['integrity'];t=c['latency']['kafka_to_redis'];goals=c['targets'];normal=bool(c.get('normal_comparison_qualified')) and label!='500ms'
 values[label]={'p95_seconds':t['p95_ms']/1000,'p99_seconds':t['p99_ms']/1000,'integrity':i,'targets':goals,'decision_counts':c.get('decision_counts'),'measured_events':c['measured_events'],'applied_measured_events':c['applied_measured_events'],'normal_comparison_qualified':normal,'verification':c}
 rows.append(f"| {label} | 완료·무장애비교 {'가능' if normal else '제외'} | {t['p95_ms']/1000:.3f} | {t['p99_ms']/1000:.3f} | {i['redis_missing']}/{i['redis_duplicate_applications']} | {i['delta_missing']}/{i['delta_duplicate_positions']} |")
all_latency=complete and all(v['targets']['T_LAT_02_p95_3s'] and v['targets']['p99_5s'] for v in values.values())
all_integrity=complete and all(all(v['integrity'][k]==0 for k in ['redis_missing','redis_duplicate_applications','delta_missing','delta_duplicate_positions']) for v in values.values())
recovery_path=Path('/home/infra-admin/data01-failures-20261204/500ms-failed-batch-recovery.json');recovery=json.loads(recovery_path.read_text()) if recovery_path.exists() else None
report={'run_id':run,'trial_complete':complete,'trial_stage':p['stage'],'all_latency_targets_passed':all_latency,'all_integrity_checks_passed':all_integrity,'conditions':values,'spontaneous_worker_restarts_this_run':records,'manual_adoption_starts':[e for e in p.get('automatic_restarts',[]) if 'at_utc' not in e],'500ms_failed_batch_recovery':recovery,'shared_quality_workload_during_500ms':True,'broker_root_cause_unconfirmed':True,'producer_recovery_policy':p.get('comparison_note'),'generated_at_utc':datetime.now(timezone.utc).isoformat(),'error':p.get('error') if p['stage']=='failed' else None,'finalization_timeout':time.monotonic()>deadline,'done_or_target_waiver_not_applied':True}
table='\n'.join(['| 조건 | 상태 | p95초 | p99초 | Redis누락/중복 | Delta누락/중복 |','|---|---|---:|---:|---:|---:|',*rows])
text=f"# 세 조건·장애 복구 최종 보고서\n\n실행 `{run}` · 생성 UTC {report['generated_at_utc']}\n\n**세 조건 전체 완료: {complete}. p95≤3초·p99≤5초 모두 통과: {all_latency}. 전체 누락·중복0 확인: {all_integrity}.**\n\n{table}\n\n## 장애·복구\n\n"
for event in records:text+=f"- {event['at_utc']} / {event['container']}: {event['cause']}. 자동재시작 시도 {event.get('attempt')}.\n"
text+='\n감독재연결에 따른 작업3개 시작은 추가 자연장애로 세지 않는다. 이전 별도시도 vm167day-3973674b23의 Delta OOM·수동복구는 별첨 장애보고서에 구분했다.\n'
if recovery:text+=f"\n0.5초의 Kafka발행 실패 배치107건: Redis/정제Delta/피처이력 누락·중복0. 재시작감지→Redis {recovery['restart_detection_to_redis_target_applied_seconds']:.3f}초, Spark배치커밋 {recovery['restart_detection_to_decision_commit_seconds']:.3f}초. 이107건 증빙과 각조건 하루전체검증은 구분한다.\n"
text+='''
## 조건과 판정 한계

- 같은 공용2% 하루119424건·10배속, 워밍업20건은 지연집계제외. Redis직접읽기, Delta30초/4000, 드라이버1536MiB·앱별실행기2개/각768MiB, 상태2파티션, RustFS체크포인트·NFS Delta 시험표.
- Delta의 Java heap space와 판정의 Kafka 확인타임아웃은 다른 장애다. Kafka 내부 코디네이터 원인은 미확정이다. 자동복구 성공은 무장애 안정성이나 지연목표 충족을 뜻하지 않는다.
- 기본 지연은 통과한 요청의 측정값이다. 늦음/중복 등 제외 건수, 전체입력분모의 신선도, 공통통과·동일세션 대상 비교는 각 verification.json과 trigger_comparison에 별도 기록한다.
- 0.5초 중 같은 VM의 ML05품질검사와 S3검증도구가 병렬실행되어 완전격리비교가 아니다. 장애·수동복구 조건과 함께 정상무장애 비교에서 분리한다. 병렬부하가 Kafka오류의 직접원인이라는 주장은 하지 않는다.
- 시계교정을 별도 실시하지 않았다. 구간별음수값과 목표판정은 원본보고서에 그대로 보존한다. 단일구간p95를 합해 전체p95로 계산하지 않는다.
- 목표미달·미완료를 성공으로 바꾸거나 카드Done·PR병합·타인메시지 게시를 하지 않는다. Python컨슈머가 Redis에서 안정적이었다는 사실만으로 Spark의 모든역할을 대체할 수 있다고 결론 내리지 않는다.
'''
if not complete:text+='\n**미완료/중단:** '+str(report.get('error') or p['stage'])+' . 아래 ZIP은 확보된 증빙이며 세조건 완주로 표시하지 않는다.\n'
(folder/'최종_보고서.json').write_text(json.dumps(report,ensure_ascii=False,indent=2));(folder/'최종_보고서.md').write_text(text)
if preview:
 print(json.dumps({'preview':True,'trial_complete':complete,'condition_count':len(values),'natural_restarts':len(records),'report_path':str(folder/'최종_보고서.md')}));sys.exit(0)
status.update(stage='archiving',trial_complete=complete);manifest.write_text(json.dumps(status,indent=2))
zip_path=home/(run+'-final-report.zip');temp=zip_path.with_suffix('.tmp.zip');hashes={}
with zipfile.ZipFile(temp,'w',zipfile.ZIP_DEFLATED,compresslevel=3,strict_timestamps=False) as archive:
 sources=[]
 for f in folder.rglob('*'):
  if f.is_file() and not f.name.endswith(('.lock','.tmp')):sources.append((f,'report/'+f.relative_to(folder).as_posix()))
 for parent in [state/'releases'/run,*sorted((state/'split').glob(run+'-case*'))]:
  for f in parent.rglob('*'):
   if f.is_file() and '_temporary' not in f.parts and not any(t in f.name.lower() for t in ['credentials','password','token']):sources.append((f,'VM/'+f.relative_to(state).as_posix()))
 support=home/'prior-failure-report.zip'
 if support.exists():sources.append((support,'prior-failure-report.zip'))
 for source,name in sources:
  digest=hashlib.sha256()
  with source.open('rb') as src,archive.open(name,'w') as target:
   while block:=src.read(1024*1024):target.write(block);digest.update(block)
  hashes[name]=digest.hexdigest()
 archive.writestr('SHA256.json',json.dumps(hashes,ensure_ascii=False,indent=2).encode())
with zipfile.ZipFile(temp) as archive:
 if archive.testzip() is not None:raise RuntimeError('Final ZIP CRC failed')
os.replace(temp,zip_path);zip_path.chmod(0o644)
digest=hashlib.sha256()
with zip_path.open('rb') as stream:
 while block:=stream.read(1024*1024):digest.update(block)
status.update(stage='ready',trial_complete=complete,zip_path=str(zip_path),sha256=digest.hexdigest(),bytes=zip_path.stat().st_size,all_latency_targets_passed=all_latency,all_integrity_checks_passed=all_integrity)
manifest.write_text(json.dumps(status,indent=2));manifest.chmod(0o644)
