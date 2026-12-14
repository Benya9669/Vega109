package eu.vega109.app;

public class ReleaseVersionTest {
    public static void main(String[] args) {
        assert ReleaseVersion.newer("1.0.0-rc10","1.0.0-rc9");
        assert ReleaseVersion.newer("1.0.0","1.0.0-rc19");
        assert ReleaseVersion.newer("1.1.0-rc1","1.0.9");
        assert !ReleaseVersion.newer("1.0.0-rc20","1.0.0");
        assert !ReleaseVersion.newer("1.0.0","1.0.0");
        assert !ReleaseVersion.newer("1.0.1/other","1.0.0");
    }
}
