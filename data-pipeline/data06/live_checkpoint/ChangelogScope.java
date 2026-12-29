package team5.live;

import java.net.URI;
import java.util.regex.Pattern;

final class ChangelogScope {
    private static final String ROOT = "/checkpoints/data08-crossvm/live-inline-v2/"
            + "split/live-web-20261214/decision-spark-checkpoint/state/";
    private static final Pattern CHANGELOG = Pattern.compile(Pattern.quote(ROOT)
            + "[0-9]+/[0-9]+/(?:[A-Za-z0-9_-]+/)?[0-9]+(?:[.][A-Za-z0-9_-]+)?[.]changelog");

    private ChangelogScope() {}

    static boolean enabled(URI uri, boolean overwrite) {
        return overwrite && "s3a".equals(uri.getScheme())
                && "team5-shop-test".equals(uri.getRawAuthority())
                && uri.getRawQuery() == null && uri.getRawFragment() == null
                && CHANGELOG.matcher(uri.getRawPath()).matches();
    }
}
