package eu.vega109.app;

import android.app.Activity;
import android.app.PendingIntent;
import android.content.Context;
import android.content.SharedPreferences;
import android.os.Bundle;
import android.widget.LinearLayout;
import android.widget.TextView;
import java.util.UUID;
import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

/** Runs only inside the isolated test APK. No production preferences or real server. */
public final class ControlsTest extends Activity {
    private void check(boolean ok) {
        if(!ok) throw new AssertionError("Unexpected remote state");
    }

    private void profiles() throws Exception {
        SharedPreferences test=getSharedPreferences("controls-test", Context.MODE_PRIVATE);
        String a=VegaClient.normalize("Music.LOCAL:80");
        String b=VegaClient.normalize("music.local");
        String secure=VegaClient.normalize("https://music.local:443");
        check(!a.equals(b) && !a.equals(secure));
        for(String url:new String[]{a,b,secure,VegaClient.normalize("http://[::1]:80")})
            check(url.equals(VegaClient.normalize(SavedPlayers.address(url))));
        String token=UUID.randomUUID().toString();
        test.edit().clear().putString("server_url",b).putString("session_origin",a)
                .putString("vega_session",token).putLong("session_expires",1234).apply();
        SavedPlayers saved=new SavedPlayers(test);
        check(saved.active().equals(b) && saved.ordered().size()==2);
        check(!test.contains("vega_session") && !test.contains("session_origin"));
        check(token.equals(test.getString(SavedPlayers.tokenKey(a),"")));
        check(test.getLong(SavedPlayers.expiryKey(a),0)==1234);
        check(!test.contains(SavedPlayers.tokenKey(b)));
        check(!saved.wifiRetry(b) && saved.wifiRetry(secure));
        saved.edit(b,"Кухня",true);
        saved.select(b);
        saved.select(a);
        saved=new SavedPlayers(test);
        check(saved.ordered().get(0).equals(a) && saved.ordered().size()==2);
        saved.forget(a);
        check(saved.active().isEmpty() && saved.ordered().size()==1);
        check(!test.contains(SavedPlayers.tokenKey(a)) && !test.contains(SavedPlayers.expiryKey(a)));
        check(saved.alias(b).equals("Кухня") && saved.wifiRetry(b));
        saved.forget(b);
        check(!saved.wifiRetry(b));
        test.edit().clear().apply();
    }

    private void sealedSession() throws Exception {
        SharedPreferences test=getSharedPreferences("controls-test", Context.MODE_PRIVATE);
        String a=VegaClient.normalize("one.example.org");
        String b=VegaClient.normalize("two.example.org");
        long expiry=System.currentTimeMillis()+60000;
        String token=UUID.randomUUID().toString();
        test.edit().clear().putString(SavedPlayers.tokenKey(a),token)
                .putLong(SavedPlayers.expiryKey(a),expiry).apply();
        SecretKey key=KeyGenerator.getInstance("AES").generateKey();
        Cipher write=Cipher.getInstance("AES/GCM/NoPadding");
        write.init(Cipher.ENCRYPT_MODE,key);
        VegaClient first=new VegaClient(a,test);
        first.protect(write);
        first.close();
        check(!test.contains(SavedPlayers.tokenKey(a)));
        String encrypted=test.getString(SavedPlayers.sealedKey(a),"");
        check(!encrypted.isEmpty() && !encrypted.contains(token));
        VegaClient locked=new VegaClient(a,test);
        check(locked.protectedLogin() && locked.canUnlock() && locked.forControls()==null);
        test.edit().putString(SavedPlayers.sealedKey(b),encrypted)
                .putLong(SavedPlayers.expiryKey(b),expiry).apply();
        VegaClient other=new VegaClient(b,test);
        Cipher bad=Cipher.getInstance("AES/GCM/NoPadding");
        bad.init(Cipher.DECRYPT_MODE,key,new GCMParameterSpec(128,other.nonce()));
        try {
            other.unlock(bad);
            throw new AssertionError("Session accepted by a different player");
        } catch(javax.crypto.AEADBadTagException expected) {
            check(other.forControls()==null);
        }
        Cipher read=Cipher.getInstance("AES/GCM/NoPadding");
        read.init(Cipher.DECRYPT_MODE,key,new GCMParameterSpec(128,locked.nonce()));
        locked.unlock(read);
        check(locked.forControls()!=null);
        locked.forgetSession();
        check(new VegaClient(a,test).protectedLogin() && !new VegaClient(a,test).canUnlock());
        new SavedPlayers(test).forget(a);
        check(!test.contains(SavedPlayers.sealedKey(a)));
        test.edit().clear().apply();
    }

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        try {
            profiles();
            sealedSession();
            if(!RemoteService.running) {
                RemoteService.controlId=UUID.randomUUID().toString();
                PendingIntent old=RemoteWidget.send(this,"pause");
                RemoteService.controlId=UUID.randomUUID().toString();
                check(!old.equals(RemoteWidget.send(this,"pause")));
                RemoteService.widgetTitle="Кино · Спокойная ночь";
                RemoteService.widgetInput="Гостиная  ·  WebDAV";
                RemoteService.widgetAction="pause";
                RemoteService.widgetVolume=38;
            }
            LinearLayout panel=new LinearLayout(this);
            panel.setOrientation(LinearLayout.VERTICAL);
            panel.setPadding(dp(16),dp(40),dp(16),0);
            for(boolean expanded:new boolean[]{false,true}) {
                TextView caption=new TextView(this);
                caption.setText(expanded?"4 × 2":"4 × 1");
                panel.addView(caption,-1,dp(54));
                panel.addView(RemoteWidget.views(this,expanded).apply(this,panel),-1,dp(expanded?128:56));
            }
            TextView passed=new TextView(this);
            passed.setText("Vega controls OK");
            panel.addView(passed,-1,dp(52));
            setContentView(panel);
        } catch(Exception error) { throw new AssertionError(error); }
    }

    private int dp(int value) {
        return Math.round(value*getResources().getDisplayMetrics().density);
    }
}
