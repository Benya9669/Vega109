package eu.vega109.app;

public final class SharedUrlTest {
    public static void main(String[] args) {
        String feed="https://radio.example.org/news%20day.xml?quality=1&lang=ru";
        SharedUrl shared=SharedUrl.parse("Выпуск дня\n"+feed+"\n");
        assert shared!=null && feed.equals(shared.url) && "radio.example.org".equals(shared.host);
        assert SharedUrl.parse("HTTP://Stream.Example.com:8000/music")!=null;
        for(String invalid:new String[]{null,"","https://","file:///tmp/link","content://abc.com",
                "http://127.0.0.1:8080/music","http://[::1]/","http://device.local/feed",
                "https://user@example.com","https://site.test:4040/file","https://a.test/#b",
                feed+" https://other.example.com", "https://example.com/\u202Efile",
                "https://example.org/"+"x".repeat(2050)}) {
            assert SharedUrl.parse(invalid)==null;
        }
    }
}
