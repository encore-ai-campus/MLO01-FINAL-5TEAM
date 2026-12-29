package team5.live;

import java.io.IOException;
import java.io.UncheckedIOException;
import org.apache.hadoop.conf.Configuration;
import org.apache.hadoop.fs.CommonPathCapabilities;
import org.apache.hadoop.fs.FSDataOutputStream;
import org.apache.hadoop.fs.FileSystem;
import org.apache.hadoop.fs.Path;
import org.apache.spark.sql.execution.streaming.checkpointing.FileSystemBasedCheckpointFileManager;
import org.apache.spark.sql.execution.streaming.checkpointing.CheckpointFileManager.CancellableFSDataOutputStream;

/** Single writer only. Spark still commits the same bytes synchronously. */
public final class BoundedCheckpoint extends FileSystemBasedCheckpointFileManager {
    private final DirectCheckpoint original;
    private final Configuration config;

    public BoundedCheckpoint(Path path, Configuration conf) {
        super(path, conf);
        config = conf;
        original = new DirectCheckpoint(path, conf);
    }

    @Override
    public CancellableFSDataOutputStream createAtomic(Path path, boolean overwrite) {
        if (ChangelogScope.enabled(path.toUri(), overwrite)) {
            try {
                FileSystem fs = path.getFileSystem(config);
                if (fs.hasPathCapability(path, CommonPathCapabilities.ABORTABLE_STREAM)) {
                    // Known file with a single owner. Skip only the pre-create probes.
                    FSDataOutputStream stream = (FSDataOutputStream) fs.createFile(path).overwrite(true)
                            .opt("fs.s3a.create.performance", true).build();
                    return new DirectCheckpoint.Commit(stream);
                }
            } catch (IOException ex) {
                // A failed remote operation must fail this batch, never open a second writer.
                throw new UncheckedIOException(ex);
            }
        }
        return original.createAtomic(path, overwrite);
    }
}
