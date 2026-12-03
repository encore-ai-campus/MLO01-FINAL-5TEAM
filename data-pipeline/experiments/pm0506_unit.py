import json, sys, unittest
sys.path.insert(0,'/opt/data06/tests')
names=('test_checkpoint_paths','test_recovery_seed_contract','test_recovery_storage_contract')
suite=unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromName(n) for n in names)
result=unittest.TextTestRunner(verbosity=2).run(suite)
print('PM0506_UNIT '+json.dumps({'tests':result.testsRun,'errors':len(result.errors),'failures':len(result.failures)}),flush=True)
raise SystemExit(0 if result.wasSuccessful() else 1)
