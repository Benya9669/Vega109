package eu.vega109.app;

import java.net.Inet4Address;
import java.net.Inet6Address;
import java.net.InetAddress;
import java.util.List;

final class DiscoveryAddress {
    private DiscoveryAddress() {}

    // Vega listens on IPv4 by default. Some custom installations also serve IPv6.
    static String url(List<InetAddress> addresses, int port) {
        if (port < 1 || port > 65535) return null;
        String ipv6 = null;
        for (InetAddress address : addresses) {
            if (address == null || address.isAnyLocalAddress() || address.isLoopbackAddress()
                    || address.isMulticastAddress() || address.isLinkLocalAddress()) continue;
            if (address instanceof Inet4Address) {
                return "http://" + address.getHostAddress() + ":" + port;
            }
            if (address instanceof Inet6Address && ipv6 == null) {
                String host = address.getHostAddress();
                int scope = host.indexOf('%');
                ipv6 = "http://[" + (scope < 0 ? host : host.substring(0, scope)) + "]:" + port;
            }
        }
        return ipv6;
    }
}
