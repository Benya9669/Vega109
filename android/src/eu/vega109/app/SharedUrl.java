package eu.vega109.app;

import java.net.URI;
import java.net.URISyntaxException;
import java.util.Locale;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** Only public feed / radio URLs. The board independently validates and resolves them. */
final class SharedUrl {
    private static final Pattern LINK=Pattern.compile("(?i)(?:^|\\s)(https?://\\S+)");
    private static final Pattern HOST=Pattern.compile("(?:[a-z0-9-]+\\.)+[a-z]{2,63}");

    final String url;
    final String host;

    private SharedUrl(String url,String host) {
        this.url=url;
        this.host=host;
    }

    static SharedUrl parse(String message) {
        if(message==null || message.length()>8192) return null;
        Matcher links=LINK.matcher(message);
        if(!links.find()) return null;
        String link=links.group(1);
        if(links.find() || link.length()>2048 || link.matches(".*[\\p{Cf}\\p{Cc}].*")) return null;
        try {
            URI uri=new URI(link);
            if(uri.getRawUserInfo()!=null || uri.getRawFragment()!=null || uri.getHost()==null) return null;
            String name=uri.getHost().toLowerCase(Locale.ROOT);
            int port=uri.getPort();
            if(port!=-1 && port!=80 && port!=443 && port!=8000 && port!=8080 && port!=8443) return null;
            if(!HOST.matcher(name).matches() || name.endsWith(".local") || name.endsWith(".internal")
                    || name.endsWith(".localhost")) return null;
            return new SharedUrl(link,name);
        } catch(URISyntaxException invalid) {
            return null;
        }
    }
}
