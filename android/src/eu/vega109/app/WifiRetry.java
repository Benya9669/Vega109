package eu.vega109.app;

import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.NetworkRequest;
import android.os.Build;
import android.os.Handler;

/** A single retry when the foreground phone switches to a different Wi-Fi network. */
final class WifiRetry {
    private final ConnectivityManager manager;
    private final Handler main;
    private ConnectivityManager.NetworkCallback listener;
    private Network failed;
    private Runnable pending;

    WifiRetry(ConnectivityManager manager,Handler main) {
        this.manager=manager;
        this.main=main;
    }

    Network current() {
        return manager==null?null:manager.getActiveNetwork();
    }

    void arm(Network attempt,Runnable retry) {
        cancel();
        failed=attempt;
        pending=retry;
    }

    void listen() {
        if(pending==null || listener!=null || manager==null) return;
        listener=new ConnectivityManager.NetworkCallback() {
            @Override public void onCapabilitiesChanged(Network network,NetworkCapabilities capabilities) {
                if(!capabilities.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)) return;
                main.post(()->{
                    if(listener!=this || network.equals(failed) || !network.equals(current())) return;
                    Runnable retry=pending;
                    cancel();
                    retry.run();
                });
            }
        };
        if(Build.VERSION.SDK_INT>=24) manager.registerDefaultNetworkCallback(listener);
        else manager.registerNetworkCallback(new NetworkRequest.Builder()
                .addTransportType(NetworkCapabilities.TRANSPORT_WIFI).build(),listener);
    }

    void pause() {
        if(listener!=null) manager.unregisterNetworkCallback(listener);
        listener=null;
    }

    void cancel() {
        pause();
        failed=null;
        pending=null;
    }
}
