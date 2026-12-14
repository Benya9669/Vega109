package eu.vega109.app;

public class ReleaseVersionTest {
    public static void main(String[] args) {
        String feed="<id>tag:github.com,2008:Repository/42/v1.0.0</id><id>tag:github.com,2008:Repository/42/v1.1.0-rc2</id>";
        assert ReleaseVersion.fromFeed(feed,"1.0.0-rc22",false).equals("1.0.0");
        assert ReleaseVersion.fromFeed(feed,"1.0.0-rc22",true).equals("1.1.0-rc2");
        assert ReleaseVersion.fromFeed(feed,"1.0.0",false).isEmpty();
        assert ReleaseVersion.newer("1.0.0-rc10","1.0.0-rc9");
        assert ReleaseVersion.newer("1.0.0","1.0.0-rc19");
        assert ReleaseVersion.newer("1.1.0-rc1","1.0.9");
        assert !ReleaseVersion.newer("1.0.0-rc20","1.0.0");
        assert !ReleaseVersion.newer("1.0.0","1.0.0");
        assert !ReleaseVersion.newer("1.0.1/other","1.0.0");
    }
}
