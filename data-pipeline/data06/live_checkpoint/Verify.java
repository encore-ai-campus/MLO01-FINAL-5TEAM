package team5.live;

import java.io.DataInputStream;
import java.io.IOException;
import java.util.UUID;
import org.apache.hadoop.conf.Configuration;
import org.apache.hadoop.fs.CommonPathCapabilities;
import org.apache.hadoop.fs.FileSystem;
import org.apache.hadoop.fs.Path;
import org.apache.hadoop.fs.statistics.IOStatisticsSource;
import org.apache.hadoop.fs.statistics.StoreStatisticNames;

public final class Verify {
    private static long lists(FileSystem fs) {
        return ((IOStatisticsSource) fs).getIOStatistics().counters()
                .getOrDefault(StoreStatisticNames.OBJECT_LIST_REQUEST, 0L);
    }

    private static void verifyValue(FileSystem fs, Path p, int expected) throws IOException {
        try (DataInputStream stream = fs.open(p)) {
            if (stream.readInt() != expected || stream.read() != -1) {
                throw new AssertionError("unexpected checkpoint contents");
            }
        }
    }

    public static void main(String[] args) throws Exception {
        Configuration conf = new Configuration();
        Path dir = new Path("s3a://team5-shop-test/checkpoints/data08-crossvm/live-verify-471-"
                + UUID.fromString(System.getProperty("probe.id")) + "/state/0/0");
        Path file = new Path(dir, "1.changelog");
        if (!ChangelogScope.enabled(file.toUri(), true)) {
            throw new IllegalStateException("Run verify.sh with its isolated scope");
        }
        FileSystem fs = dir.getFileSystem(conf);
        if (!fs.hasPathCapability(file, CommonPathCapabilities.ABORTABLE_STREAM)) {
            throw new AssertionError("not abortable");
        }
        DirectCheckpoint old = new DirectCheckpoint(dir, conf);
        BoundedCheckpoint next = new BoundedCheckpoint(dir, conf);
        try {
            try (var out = old.createAtomic(file, false)) { out.writeInt(1); }
            try (var in = next.open(file)) { if (in.readInt() != 1) throw new AssertionError(); }
            long before = lists(fs);
            old.createAtomic(file, true).cancel();
            long baseline = lists(fs) - before;
            before = lists(fs);
            var cancelled = next.createAtomic(file, true);
            long optimized = lists(fs) - before;
            cancelled.writeInt(2);
            cancelled.cancel();
            cancelled.close();
            verifyValue(fs, file, 1);
            try (var out = next.createAtomic(file, true)) { out.writeInt(3); }
            try (var in = old.open(file)) { if (in.readInt() != 3) throw new AssertionError(); }
            verifyValue(fs, file, 3);
            System.out.println("create LIST old=" + baseline + " new=" + optimized);
            if (optimized != 0) throw new AssertionError("unexpected LIST");
            System.out.println("PASS old-read, cancel, commit, rollback-read");
        } finally {
            if (!fs.delete(file, false) && fs.exists(file)) throw new IOException("probe cleanup failed");
        }
    }
}
