package eu.vega109.app;

import android.app.*;
import android.content.Intent;
import android.content.SharedPreferences;
import android.media.MediaMetadata;
import android.media.VolumeProvider;
import android.media.session.MediaSession;
import android.media.session.PlaybackState;
import android.os.*;
import org.json.JSONObject;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import static eu.vega109.app.MainActivity.*;

/** Optional controller for a network device. No local playback or audio focus. */
public final class RemoteService extends Service {
    private static final String CHANNEL="vega_remote";
    private static final String OFF="Vega · включите пульт в меню";
    static boolean running;
    private static java.lang.ref.WeakReference<VegaClient> requested;

    static void authorize(VegaClient source) { requested=new java.lang.ref.WeakReference<>(source); }
    static String controlId="";
    static String widgetTitle=OFF, widgetAction="", widgetInput="ВЕГА 109";
    static int widgetVolume=-1;
    static boolean widgetMuted;
    static Runnable tileRefresh;
    private String room;
    private final ExecutorService worker=Executors.newSingleThreadExecutor();
    private final Handler main=new Handler(Looper.getMainLooper());
    private MediaSession media;
    private SharedPreferences prefs;
    private VegaClient client;
    private VegaClient.EventStream events;
    private JSONObject latest;
    private VolumeProvider volume;
    private String previousDisplay;

    @Override public IBinder onBind(Intent intent) { return null; }

    @Override public int onStartCommand(Intent intent,int flags,int id) {
        String action=intent==null?null:intent.getAction();
        if (action!=null && (!running || !("vega-control:"+controlId).equals(intent.getDataString()))) {
            if (!running) stopSelf();
            return START_NOT_STICKY;
        }
        if ("close".equals(action)) stopSelf();
        else if (running) { if (action!=null) dispatch(action); }
        else if (action!=null) stopSelf();
        else connect();
        return START_NOT_STICKY;
    }

    private void connect() {
        prefs=getSharedPreferences("vega",MODE_PRIVATE);
        SavedPlayers saved=new SavedPlayers(prefs);
        String url=saved.active();
        room=saved.alias(url);
        if(room.isEmpty()) room="ВЕГА 109";
        VegaClient source=requested==null?null:requested.get();
        requested=null;
        if(source==null || !source.origin().equals(url) || (client=source.forControls())==null) {
            stopSelf();
            return;
        }
        controlId=java.util.UUID.randomUUID().toString();
        running=true;
        if (Build.VERSION.SDK_INT>=26) getSystemService(NotificationManager.class)
                .createNotificationChannel(new NotificationChannel(CHANNEL,"Пульт Vega",NotificationManager.IMPORTANCE_LOW));
        media=new MediaSession(this,"Vega");
        media.setCallback(new MediaSession.Callback(){
            public void onPlay() { dispatch("play"); }
            public void onPause() { dispatch("pause"); }
            public void onStop() { dispatch("stop"); }
            public void onSkipToPrevious() { dispatch("previous"); }
            public void onSkipToNext() { dispatch("next"); }
        },main);
        render(null);
        events=client.new EventStream();
        events.start(s->main.post(()->render(s)),()->main.post(()->render(null)),
                ()->main.post(this::stopSelf));
    }

    private void dispatch(String action) {
        if (latest==null) return;
        JSONObject level=object(latest,"volume");
        if ("quieter".equals(action) || "louder".equals(action)) {
            if (!level.has("percent")) return;
            int amount=level.optInt("percent")+("louder".equals(action)?1:-1);
            post("/api/volume",json("volume",Math.max(0,Math.min(level.optInt("max",100),amount))));
            return;
        }
        if ("mute".equals(action) || "unmute".equals(action)) {
            post("/api/volume",json("muted","mute".equals(action)));
            return;
        }
        if (!object(latest,"music").optString("active","").isEmpty()) {
            if ("stop".equals(action)) post("/api/music",json("action","stop"));
            return;
        }
        if ("stop".equals(action)) action="pause";
        if (!("play".equals(action)||"pause".equals(action)||"previous".equals(action)||"next".equals(action))) return;
        if ("bluetooth".equals(object(latest,"source").optString("active")))
            post("/api/bluetooth/action",json("action",action));
        else post("/api/player/"+action,json());
    }

    private void post(String path,JSONObject body) {
        if (worker.isShutdown()) return;
        worker.execute(()->{
            if (!client.origin().equals(prefs.getString(SavedPlayers.ACTIVE,""))) return;
            try { client.request(path,body); }
            catch (java.io.IOException | org.json.JSONException error) {
                main.post(()->{ if (media!=null) android.widget.Toast.makeText(this,
                        "Vega не приняла команду",android.widget.Toast.LENGTH_SHORT).show(); });
            }
        });
    }

    private void setVolume(JSONObject level) {
        int max=level.optInt("max",100), n=level.optInt("percent");
        int mode=prefs.getBoolean("volume_keys",false) && latest!=null ?
                VolumeProvider.VOLUME_CONTROL_ABSOLUTE : VolumeProvider.VOLUME_CONTROL_FIXED;
        if (volume!=null && volume.getMaxVolume()==max && volume.getVolumeControl()==mode) {
            if (n!=volume.getCurrentVolume()) volume.setCurrentVolume(n);
            return;
        }
        volume=new VolumeProvider(mode,max,n){
            @Override public void onSetVolumeTo(int value) {
                main.post(()->{
                    if (volume==this && latest!=null && mode==VOLUME_CONTROL_ABSOLUTE)
                        post("/api/volume",json("volume",Math.max(0,Math.min(max,value))));
                });
            }
            @Override public void onAdjustVolume(int direction) {
                if (Math.abs(direction)==1) onSetVolumeTo(getCurrentVolume()+direction);
            }
        };
        media.setPlaybackToRemote(volume);
    }

    private void render(JSONObject state) {
        if (media==null) return;
        latest=state;
        JSONObject s=state==null?json():state;
        setVolume(object(s,"volume"));
        JSONObject music=object(s,"music");
        boolean external=!music.optString("active","").isEmpty();
        boolean bt="bluetooth".equals(object(s,"source").optString("active"));
        JSONObject p=bt?object(object(s,"bluetooth"),"avrcp"):object(s,"player");
        JSONObject t=object(p,"track");
        boolean playing=external || (bt?"playing".equals(p.optString("status")):p.optBoolean("playing"));
        boolean control=state!=null && (external || (bt?p.optBoolean("available"):p.optJSONObject("track")!=null));
        String title=state==null?"Соединение с Vega…":external?music.optString("label"):
                value(t,"title",bt?"Bluetooth":"Вега-109");
        String artist=external?"Эфир":value(t,"artist","");
        String action=!control?"":external?"stop":playing?"pause":"play";
        long durationMs = bt ? Math.round(t.optDouble("duration", 0) * 1000) : 0;
        long positionMs = bt ? p.optLong("position", PlaybackState.PLAYBACK_POSITION_UNKNOWN)
                : PlaybackState.PLAYBACK_POSITION_UNKNOWN;
        String input=external?music.optString("label","Эфир"):bt?"Bluetooth":
                t.has("source")?RemoteChrome.libraryName(t.optString("source")):"";
        String caption=input.isEmpty()?room:room+"  ·  "+input;
        int percent=object(s,"volume").optInt("percent",-1);
        boolean muted=object(s,"volume").optBoolean("muted");
        boolean volumeChanged=widgetVolume!=percent || widgetMuted!=muted;
        widgetVolume=percent;
        widgetMuted=muted;
        String display=json("input",caption,"title",title,"artist",artist,"action",action,"bt",bt,"playing",playing,
                "duration", durationMs).toString();
        boolean unchanged = display.equals(previousDisplay);
        if (unchanged && volumeChanged) RemoteWidget.update(this);
        if (unchanged && !bt) return;
        long actions=!control?0:external?PlaybackState.ACTION_STOP:
                PlaybackState.ACTION_PLAY | PlaybackState.ACTION_PAUSE | PlaybackState.ACTION_PLAY_PAUSE |
                PlaybackState.ACTION_SKIP_TO_PREVIOUS | PlaybackState.ACTION_SKIP_TO_NEXT;
        media.setPlaybackState(new PlaybackState.Builder().setActions(actions)
                .setState(playing?PlaybackState.STATE_PLAYING:PlaybackState.STATE_PAUSED,
                        positionMs,playing?1f:0f).build());
        if (unchanged) return;
        previousDisplay=display;
        MediaMetadata.Builder metadata = new MediaMetadata.Builder().putString(MediaMetadata.METADATA_KEY_TITLE,title)
                .putString(MediaMetadata.METADATA_KEY_ARTIST,artist);
        if (durationMs > 0) metadata.putLong(MediaMetadata.METADATA_KEY_DURATION, durationMs);
        media.setMetadata(metadata.build());
        media.setActive(control);
        Notification.Builder b=Build.VERSION.SDK_INT>=26?new Notification.Builder(this,CHANNEL):new Notification.Builder(this);
        b.setSmallIcon(android.R.drawable.ic_media_play).setContentTitle(title).setContentText(artist)
            .setContentIntent(RemoteWidget.open(this)).setShowWhen(false).setOnlyAlertOnce(true)
            .setDeleteIntent(RemoteWidget.send(this,"close")).setOngoing(true);
        if (control) {
            if (!external) b.addAction(android.R.drawable.ic_media_previous,"Назад",RemoteWidget.send(this,"previous"));
            b.addAction(external?android.R.drawable.ic_delete:playing?android.R.drawable.ic_media_pause:
                    android.R.drawable.ic_media_play,external?"Стоп":playing?"Пауза":"Играть",RemoteWidget.send(this,action));
            if (!external) b.addAction(android.R.drawable.ic_media_next,"Вперёд",RemoteWidget.send(this,"next"));
            b.setStyle(new Notification.MediaStyle().setMediaSession(media.getSessionToken())
                    .setShowActionsInCompactView(external?new int[]{0}:new int[]{0,1,2}));
        }
        b.addAction(android.R.drawable.ic_menu_close_clear_cancel,"Закрыть пульт",RemoteWidget.send(this,"close"));
        startForeground(109,b.build());
        widgetTitle=artist.isEmpty()?title:artist+" · "+title;
        widgetAction=action;
        widgetInput=caption;
        RemoteWidget.update(this);
        if(tileRefresh!=null) tileRefresh.run();
    }

    @Override public void onDestroy() {
        running=false;
        controlId="";
        if (events!=null) events.stop();
        if (client!=null) client.close();
        worker.shutdownNow();
        if (media!=null) { media.release(); media=null; }
        stopForeground(true);
        widgetTitle=OFF;
        widgetAction="";
        widgetInput="ВЕГА 109";
        widgetVolume=-1;
        widgetMuted=false;
        RemoteWidget.update(this);
        if(tileRefresh!=null) tileRefresh.run();
        super.onDestroy();
    }
}
