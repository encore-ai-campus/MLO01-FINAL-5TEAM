"""Release completed Delta batch references without modifying durable state."""
import gc
import json
import os
from time import perf_counter


def cleanup_interval(environ=None):
    values = os.environ if environ is None else environ
    value = int(values.get('DATA06_DELTA_CACHE_RELEASE_BATCHES', '5'))
    if value < 1:
        raise ValueError('DATA06_DELTA_CACHE_RELEASE_BATCHES must be positive')
    return value


def release_batch(spark, batch_id, paths, *, interval):
    """Call only after all batch writes and blocking unpersist have finished.

    Invalidation targets this sink's DeltaLog entries, not files/checkpoints or
    another Spark application's cache. A later read reconstructs its snapshot.
    """
    started = perf_counter()
    spark.catalog.dropTempView('incoming_refined')
    released = []
    if (int(batch_id) + 1) % interval == 0:
        jvm = spark.sparkContext._jvm
        for path in sorted({str(path) for path in paths}):
            jvm.org.apache.spark.sql.delta.DeltaLog.invalidateCache(
                spark._jsparkSession, jvm.org.apache.hadoop.fs.Path(path))
            released.append(path)
    collected = gc.collect()
    jvm = spark.sparkContext._jvm
    usage = jvm.java.lang.management.ManagementFactory.getMemoryMXBean().getHeapMemoryUsage()
    pools = jvm.java.lang.management.ManagementFactory.getGarbageCollectorMXBeans()
    gc_count = sum(max(0, pools.get(i).getCollectionCount()) for i in range(pools.size()))
    gc_ms = sum(max(0, pools.get(i).getCollectionTime()) for i in range(pools.size()))
    result = {
        'batch': int(batch_id), 'heap_used_bytes': usage.getUsed(),
        'heap_committed_bytes': usage.getCommitted(), 'heap_max_bytes': usage.getMax(),
        'gc_count': gc_count, 'gc_ms': gc_ms,
        'cached_rdds': spark.sparkContext._jsc.sc().getPersistentRDDs().size(),
        'invalidated_tables': len(released), 'python_collected': collected,
        'cleanup_ms': round((perf_counter() - started) * 1000, 2),
    }
    # Read-only instrumentation: never clear Spark scheduler maps manually.
    if os.getenv('DATA06_DELTA_SCHEDULER_METRICS', '0') == '1':
        scheduler = spark.sparkContext._jsc.sc().dagScheduler()
        query_jobs = scheduler.activeQueryToJobs()
        entries = query_jobs.entrySet().iterator()
        jobs = 0
        while entries.hasNext():
            jobs += entries.next().getValue().size()
        result.update(retained_query_groups=query_jobs.size(),
                      retained_query_jobs=jobs,
                      retained_job_ids=scheduler.jobIdToQueryExecutionId().size())
    print('DATA06_DELTA_MEMORY ' + json.dumps(result), flush=True)
    return result
