package eu.vega109.app;

import android.app.AlertDialog;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInfo;
import android.content.pm.PackageInstaller;
import android.content.pm.PackageManager;
import android.content.pm.Signature;
import android.net.Uri;
import android.os.Build;
import android.provider.Settings;
import android.widget.Toast;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.URL;
import java.security.MessageDigest;
import java.util.Locale;
import java.util.concurrent.atomic.AtomicBoolean;
import javax.net.ssl.HttpsURLConnection;
import org.json.JSONArray;
import org.json.JSONObject;

/** Explicit checks against the Vega release repository, independent of the paired player. */
final class AppUpdate {
    private static final String REPO="Benya9669/Vega109";
    private static final String APK="vega-109-android.apk";
    private static final AtomicBoolean busy=new AtomicBoolean();
    private final MainActivity a;

    AppUpdate(MainActivity activity) { a=activity; }

    @SuppressWarnings("deprecation")
    private PackageInfo installed() throws PackageManager.NameNotFoundException {
        return a.getPackageManager().getPackageInfo(a.getPackageName(),flags());
    }

    String version() {
        try { return installed().versionName; }
        catch(PackageManager.NameNotFoundException ex) { return ""; }
    }

    private static int flags() {
        return Build.VERSION.SDK_INT>=28 ? PackageManager.GET_SIGNING_CERTIFICATES : PackageManager.GET_SIGNATURES;
    }

    private static Signature[] signers(PackageInfo info) {
        if(Build.VERSION.SDK_INT<28) return info.signatures;
        return info.signingInfo==null ? null : info.signingInfo.getApkContentsSigners();
    }

    private static void fetch(String address,int limit,OutputStream out) throws IOException {
        URL url=new URL(address);
        long deadline=android.os.SystemClock.elapsedRealtime()+90000;
        for(int hops=0;hops<5;hops++) {
            String host=url.getHost();
            if(!"https".equals(url.getProtocol()) || url.getUserInfo()!=null || url.getPort()!=-1 ||
               !("api.github.com".equals(host)||"github.com".equals(host)||
                 "release-assets.githubusercontent.com".equals(host)||"objects.githubusercontent.com".equals(host)))
                throw new IOException("Unexpected redirect");
            HttpsURLConnection c=(HttpsURLConnection)url.openConnection();
            c.setInstanceFollowRedirects(false);
            c.setConnectTimeout(12000);
            c.setReadTimeout(18000);
            c.setRequestProperty("User-Agent","Vega109-Android");
            try {
                int code=c.getResponseCode();
                if(code==301 || code==302 || code==303 || code==307 || code==308) {
                    url=new URL(url,c.getHeaderField("Location"));
                    continue;
                }
                if(code!=200 || c.getContentLength()>limit) throw new IOException("Release unavailable");
                try(InputStream in=c.getInputStream()) {
                    byte[] buf=new byte[32768];
                    int n;
                    while((n=in.read(buf))!=-1) {
                        if((limit-=n)<0 || android.os.SystemClock.elapsedRealtime()>deadline)
                            throw new IOException("Release too large or slow");
                        out.write(buf,0,n);
                    }
                }
                return;
            } finally { c.disconnect(); }
        }
        throw new IOException("Too many redirects");
    }

    private static String text(String address,int limit) throws IOException {
        ByteArrayOutputStream out=new ByteArrayOutputStream();
        fetch(address,limit,out);
        return out.toString("UTF-8");
    }

    private String latest(boolean testing) throws Exception {
        JSONArray rows=new JSONArray(text("https://api.github.com/repos/"+REPO+"/releases?per_page=50",2*1024*1024));
        String current=version(), best=current;
        for(int i=0;i<rows.length();i++) {
            JSONObject r=rows.getJSONObject(i);
            String tag=r.optString("tag_name");
            if(r.optBoolean("draft") || !tag.startsWith("v") ||
               (!testing && (r.optBoolean("prerelease") || tag.contains("-rc")))) continue;
            String candidate=tag.substring(1);
            if(!ReleaseVersion.newer(candidate,best)) continue;
            boolean found=false,hash=false;
            JSONArray assets=r.getJSONArray("assets");
            for(int j=0;j<assets.length();j++) {
                String name=assets.getJSONObject(j).optString("name");
                found|=APK.equals(name);
                hash|=(APK+".sha256").equals(name);
            }
            if(found && hash) best=candidate;
        }
        return best.equals(current) ? "" : best;
    }

    private void tell(String message) {
        a.runOnUiThread(()->Toast.makeText(a.getApplicationContext(),message,Toast.LENGTH_LONG).show());
    }

    void check(boolean testing) {
        if(!busy.compareAndSet(false,true)) { tell("Проверка уже выполняется"); return; }
        tell("Проверяем обновления пульта…");
        new Thread(()->{
            try {
                String target=latest(testing);
                if(target.isEmpty()) tell("Новых версий пульта нет");
                else a.runOnUiThread(()->{
                    if(a.isFinishing()||a.isDestroyed()) return;
                    new AlertDialog.Builder(a).setTitle("Пульт Vega "+target)
                        .setMessage("Скачать APK с GitHub и проверить подпись? Установку нужно подтвердить в Android.")
                        .setNegativeButton("Отмена",null).setPositiveButton("Обновить",(d,n)->start(target)).show();
                });
            } catch(Exception ex) { tell("Не удалось проверить выпуски пульта на GitHub"); }
            finally { busy.set(false); }
        },"vega-release-check").start();
    }

    private void start(String target) {
        if(Build.VERSION.SDK_INT>=26 && !a.getPackageManager().canRequestPackageInstalls()) {
            tell("Разрешите установку из этого источника и повторите обновление пульта.");
            try { a.startActivity(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,Uri.parse("package:"+a.getPackageName()))); }
            catch(android.content.ActivityNotFoundException ex) { tell("Откройте настройки установки приложений Android"); }
            return;
        }
        if(!busy.compareAndSet(false,true)) return;
        tell("Загружаем и проверяем APK…");
        new Thread(()->{
            File file=null;
            try {
                file=File.createTempFile("update-",".apk",a.getCacheDir());
                String url="https://github.com/"+REPO+"/releases/download/v"+target+"/"+APK;
                String checksum=text(url+".sha256",256).trim();
                MessageDigest digest=MessageDigest.getInstance("SHA-256");
                try(OutputStream out=new java.security.DigestOutputStream(new FileOutputStream(file),digest)) {
                    fetch(url,32*1024*1024,out);
                }
                StringBuilder hex=new StringBuilder();
                for(byte b:digest.digest()) hex.append(String.format(Locale.ROOT,"%02x",b&255));
                if(!checksum.equals(hex+"  "+APK)) throw new IOException("Checksum mismatch");
                PackageInfo next=a.getPackageManager().getPackageArchiveInfo(file.getPath(),flags());
                PackageInfo old=installed();
                if(next==null || !old.packageName.equals(next.packageName) || !target.equals(next.versionName)
                        || next.versionCode<=old.versionCode) throw new IOException("Wrong APK");
                Signature[] current=signers(old), incoming=signers(next);
                if(current==null || incoming==null || current.length!=1 || incoming.length!=1
                        || !current[0].equals(incoming[0])) throw new IOException("Signer mismatch");
                commit(file);
            } catch(Exception ex) { tell("Обновление отменено. Проверьте сеть, версию и подпись пульта."); }
            finally {
                if(file!=null && !file.delete()) file.deleteOnExit();
                busy.set(false);
            }
        },"vega-apk").start();
    }

    private void commit(File file) throws IOException {
        PackageInstaller installer=a.getPackageManager().getPackageInstaller();
        PackageInstaller.SessionParams params=new PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL);
        params.setAppPackageName(a.getPackageName());
        params.setSize(file.length());
        int id=installer.createSession(params);
        boolean committed=false;
        try(PackageInstaller.Session session=installer.openSession(id)) {
            try(InputStream in=new FileInputStream(file); OutputStream out=session.openWrite("base.apk",0,file.length())) {
                byte[] buf=new byte[32768];
                int n;
                while((n=in.read(buf))!=-1) out.write(buf,0,n);
                session.fsync(out);
            }
            int flags=PendingIntent.FLAG_UPDATE_CURRENT;
            if(Build.VERSION.SDK_INT>=31) flags|=PendingIntent.FLAG_MUTABLE;
            PendingIntent reply=PendingIntent.getBroadcast(a,id,new Intent(a,Result.class),flags);
            session.commit(reply.getIntentSender());
            committed=true;
        } finally { if(!committed) installer.abandonSession(id); }
    }

    public static final class Result extends BroadcastReceiver {
        @Override public void onReceive(Context context,Intent intent) {
            int status=intent.getIntExtra(PackageInstaller.EXTRA_STATUS,PackageInstaller.STATUS_FAILURE);
            if(status==PackageInstaller.STATUS_PENDING_USER_ACTION) {
                Intent confirm=intent.getParcelableExtra(Intent.EXTRA_INTENT);
                if(confirm!=null) {
                    try { context.startActivity(confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)); return; }
                    catch(android.content.ActivityNotFoundException | SecurityException ex) { /* Report below. */ }
                }
            }
            Toast.makeText(context,status==PackageInstaller.STATUS_SUCCESS?"Пульт обновлён":"Android не установил обновление пульта",Toast.LENGTH_LONG).show();
        }
    }
}
