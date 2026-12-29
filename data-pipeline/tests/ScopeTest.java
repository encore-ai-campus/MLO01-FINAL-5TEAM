package team5.live;

import java.net.URI;

public final class ScopeTest {
    private static void check(String path, boolean overwrite, boolean expected) {
        if (ChangelogScope.enabled(URI.create(path), overwrite) != expected) {
            throw new AssertionError(path + " overwrite=" + overwrite);
        }
    }

    public static void main(String[] args) {
        String root = "s3a://team5-shop-test/checkpoints/data08-crossvm/live-inline-v2/"
                + "split/live-web-20261214/decision-spark-checkpoint/";
        String valid = root + "state/1/0/123.changelog";
        check(valid, true, true);
        check(valid, false, false);
        check(valid.replace("s3a:", "file:"), true, false);
        check(valid.replace("team5-shop-test", "another"), true, false);
        check(valid.replace("live-inline-v2", "live-inline-v20"), true, false);
        check(valid.replace("20261214", "20261215"), true, false);
        check(valid.replace("/0/", "/../"), true, false);
        check(valid.replace(".changelog", ".zip"), true, false);
        check(root + "offsets/123", true, false);
        check(root + "commits/123", true, false);
        check(root + "state/0/1/default/4.uuid.changelog", true, true);
    }
}
