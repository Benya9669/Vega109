package eu.vega109.app;

import java.net.Inet6Address;
import java.net.InetAddress;
import java.util.Arrays;
import java.util.Collections;

public final class DiscoveryAddressTest {
    public static void main(String[] args) throws Exception {
        InetAddress local = Inet6Address.getByAddress(null, InetAddress.getByName("fe80::1").getAddress(), 3);
        InetAddress v4 = InetAddress.getByName("192.168.1.50");
        InetAddress v6 = InetAddress.getByName("fd00::7");
        String expected = "http://192.168.1.50:8123";
        assert expected.equals(DiscoveryAddress.url(Arrays.asList(local, v6, v4), 8123));
        assert expected.equals(DiscoveryAddress.url(Arrays.asList(v4, v6, local), 8123));
        assert ("http://[" + v6.getHostAddress() + "]:8080").equals(
                DiscoveryAddress.url(Arrays.asList(local, v6), 8080));
        assert DiscoveryAddress.url(Collections.singletonList(local), 8080) == null;
        assert DiscoveryAddress.url(Collections.singletonList(null), 8080) == null;
        assert DiscoveryAddress.url(Arrays.asList(InetAddress.getByName("0.0.0.0"),
                InetAddress.getByName("127.0.0.1"), InetAddress.getByName("224.0.0.251")), 8080) == null;
        assert DiscoveryAddress.url(Collections.singletonList(v4), 0) == null;
        assert DiscoveryAddress.url(Collections.singletonList(v4), 65536) == null;
    }
}
