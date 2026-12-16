"""Invoke the actual feedback worker with a callback-to-commit timing wrapper."""
import json
import time
import feedback

original=feedback.write_feedback
def measured(batch,path):
    entered=time.time_ns()//1_000_000
    positions=[r.asDict() for r in batch.select('partition','offset','broker_ms').collect()]
    original(batch,path)
    done=time.time_ns()//1_000_000
    print('VM_FEEDBACK_MEASURE '+json.dumps({'callback_entry_ms':entered,'merge_done_ms':done,
                                           'positions':positions}),flush=True)
feedback.write_feedback=measured
feedback.main()
