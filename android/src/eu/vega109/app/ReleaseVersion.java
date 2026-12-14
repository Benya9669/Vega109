package eu.vega109.app;

import java.util.regex.Matcher;
import java.util.regex.Pattern;

final class ReleaseVersion {
    private static final Pattern VERSION=Pattern.compile("1\\.(\\d{1,5})\\.(\\d{1,5})(?:-rc(\\d{1,6}))?");

    static boolean newer(String candidate,String current) {
        Matcher left=VERSION.matcher(candidate),right=VERSION.matcher(current);
        if(!left.matches()||!right.matches()) return false;
        for(int i=1;i<=3;i++) {
            int x=left.group(i)==null?1000000:Integer.parseInt(left.group(i));
            int y=right.group(i)==null?1000000:Integer.parseInt(right.group(i));
            if(x!=y) return x>y;
        }
        return false;
    }
}
