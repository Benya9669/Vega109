package eu.vega109.app;

import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.SeekBar;
import android.widget.TextView;

import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

import static eu.vega109.app.MainActivity.json;
import static eu.vega109.app.MainActivity.object;
import static eu.vega109.app.MainActivity.value;

final class PlayerScreen {
    private static final int INK = Color.rgb(25, 30, 33);
    private static final int DETAIL = Color.rgb(50, 58, 60);
    private static final int DIAL = Color.rgb(20, 84, 80);
    private static final String[] MODES = {"auto", "nextcloud", "bluetooth", "air"};
    private final MainActivity activity;
    private final LinearLayout root,times;
    private final LevelPanel levels;
    private AmbientScreen ambient;
    private final ImageView cover;
    private final TextView coverPlaceholder;
    private final TextView album, total;
    private final TextView title;
    private final TextView artist;
    private final TextView fileInfo;
    private final TextView notice;
    private final TextView position;
    private final TextView loudness;
    private final SeekBar seek;
    private final SeekBar volume;
    private final Button[] modeButtons = new Button[MODES.length];
    private final Button library,configure,air;
    private final Button previous;
    private final Button play;
    private final Button next;
    private final Button shuffle;
    private final Button repeat;
    private final Button mute;
    private final Button resume;
    private boolean bluetooth, external;
    private boolean playing;
    private boolean muted;
    private boolean shuffled;
    private boolean seeking;
    private boolean draggingVolume;
    private String repeatMode = "off";
    private double duration;

    PlayerScreen(MainActivity activity) {
        this.activity = activity;
        root = activity.column();
        int width = activity.getResources().getConfiguration().screenWidthDp;
        int height = activity.getResources().getConfiguration().screenHeightDp;
        boolean wide = height <= 500;
        boolean small = height < 660 || activity.getResources().getDisplayMetrics().heightPixels < dp(681);
        root.setPadding(dp(7),dp(5),dp(7),dp(7));
        LinearLayout face = new LinearLayout(activity) {
            private final android.graphics.Paint grain = new android.graphics.Paint();
            private android.graphics.Shader brushed;
            @Override protected void onSizeChanged(int w,int h,int oldW,int oldH) {
                super.onSizeChanged(w,h,oldW,oldH);
                float length=.94f*w+.342f*h;
                brushed=new android.graphics.LinearGradient(0,0,.94f*length,.342f*length,
                        new int[]{0xffb3b9bc,0xffe8ebeb,0xffbec3c5,0xffd1d6d7,0xffa7acaf},
                        new float[]{0,.23f,.54f,.73f,1},android.graphics.Shader.TileMode.CLAMP);
            }
            @Override protected void onDraw(android.graphics.Canvas c) {
                super.onDraw(c);
                grain.setShader(brushed);
                grain.setAlpha(255);
                c.drawRoundRect(dp(1),dp(2),getWidth()-dp(1),getHeight()-dp(2),dp(3),dp(3),grain);
                grain.setShader(null);
                grain.setColor(0x07000000);
                for (int y=dp(4);y<getHeight();y+=dp(4)) c.drawLine(1,y,getWidth()-1,y,grain);
            }
        };
        face.setWillNotDraw(false);
        face.setOrientation(wide ? LinearLayout.HORIZONTAL : LinearLayout.VERTICAL);
        face.setPadding(dp(14),dp(13),dp(14),dp(13));
        face.setBackground(RemoteChrome.round(activity,0xffdfe0de,4,0));
        root.addView(face,new LinearLayout.LayoutParams(-1,-1));

        LinearLayout left = activity.column();
        LinearLayout.LayoutParams leftSize = wide ? new LinearLayout.LayoutParams(0,-1,2f/3f)
                : new LinearLayout.LayoutParams(-1,0,1);
        if (wide) leftSize.rightMargin = dp(12);
        face.addView(left,leftSize);
        LinearLayout strip=activity.row();
        View rule=new View(activity);
        TextView mark = activity.text("Vega",24,true);
        mark.setTypeface(activity.engraving);
        mark.setLetterSpacing(-.075f);
        mark.setTextColor(INK);
        mark.setSingleLine(true);
        strip.addView(mark);
        TextView model = text("",11,false,INK);
        android.text.SpannableString captionText=new android.text.SpannableString("Stereo Network Player   109");
        captionText.setSpan(new android.text.style.StyleSpan(Typeface.BOLD),captionText.length()-3,captionText.length(),0);
        model.setText(captionText);
        model.setPadding(dp(8),0,0,0);
        model.setSingleLine(true);
        strip.addView(model,new LinearLayout.LayoutParams(0,-2,1));
        Button expand = activity.button("",activity::toggleFullscreen);
        expand.setContentDescription("Полноэкранный режим");
        expand.setBackgroundColor(Color.TRANSPARENT);
        RemoteChrome.icon(activity,expand,"expand",18,INK);
        strip.addView(expand,new LinearLayout.LayoutParams(dp(31),dp(34)));
        strip.setPadding(0,0,0,dp(6));
        left.addView(strip);
        rule.setBackgroundColor(0xff636766);
        LinearLayout.LayoutParams line = new LinearLayout.LayoutParams(-1,dp(1));
        line.bottomMargin=dp(9);
        left.addView(rule,line);
        if(wide && height<440) { strip.setVisibility(View.GONE); rule.setVisibility(View.GONE); }
        FrameLayout slot = new FrameLayout(activity);
        left.addView(slot,new LinearLayout.LayoutParams(-1,0,1));
        left.setClipChildren(false);
        FrameLayout artwork = new FrameLayout(activity) {
            @Override protected void onMeasure(int w, int h) {
                int side = Math.min(MeasureSpec.getSize(w), MeasureSpec.getSize(h));
                int exact = MeasureSpec.makeMeasureSpec(side, MeasureSpec.EXACTLY);
                super.onMeasure(exact,exact);
            }
        };
        artwork.setBackground(RemoteChrome.round(activity,0xff33393b,4,0xfff0f3f3));
        artwork.setPadding(dp(3),dp(3),dp(3),dp(3));
        artwork.setClipToOutline(true);
        artwork.setElevation(dp(6));
        slot.setClipChildren(false);
        slot.addView(artwork,new FrameLayout.LayoutParams(-1,-1,Gravity.CENTER));
        slot.setOnClickListener(v -> activity.fullscreen(false));
        coverPlaceholder = activity.text("ВЕГА  ·  109", 16, true);
        coverPlaceholder.setGravity(Gravity.CENTER);
        coverPlaceholder.setLetterSpacing(0.18f);
        coverPlaceholder.setTextColor(Color.TRANSPARENT);
        coverPlaceholder.setBackground(new RecordSleeve());
        artwork.addView(coverPlaceholder, new FrameLayout.LayoutParams(-1, -1));
        cover = new ImageView(activity);
        cover.setScaleType(ImageView.ScaleType.CENTER_CROP);
        artwork.addView(cover, new FrameLayout.LayoutParams(-1, -1));

        LinearLayout controls = activity.column();
        LinearLayout.LayoutParams controlSize=wide?new LinearLayout.LayoutParams(0,-2,1):new LinearLayout.LayoutParams(-1,-2);
        controlSize.gravity=Gravity.CENTER_VERTICAL;
        face.addView(controls,controlSize);
        LinearLayout instrument = activity.row();
        levels = new LevelPanel(activity);
        instrument.addView(levels,new LinearLayout.LayoutParams(0,-1,1));
        LinearLayout scale=activity.column();
        scale.setGravity(Gravity.CENTER);
        TextView factor=text("×1",10,false,INK);
        Button range=activity.button("",()->{});
        range.setContentDescription("Чувствительность индикатора ×1");
        range.setPadding(0,0,0,0);
        scale.setOnClickListener(v -> {
            boolean sensitive=!range.isSelected();
            metal(range,sensitive);
            factor.setText(sensitive?"×0.01":"×1");
            range.setContentDescription("Чувствительность индикатора "+factor.getText());
            levels.setSensitive(sensitive);
        });
        range.setOnClickListener(v -> scale.performClick());
        if(!small || wide) {
            TextView caption=text("range",10,false,INK);
            caption.setGravity(Gravity.CENTER);
            scale.addView(caption);
        }
        scale.addView(range,new LinearLayout.LayoutParams(dp(21),dp(26)));
        factor.setGravity(Gravity.CENTER);
        scale.addView(factor);
        LinearLayout.LayoutParams scaleSize=new LinearLayout.LayoutParams(dp(36),-1);
        scaleSize.leftMargin=dp(5);
        instrument.addView(scale,scaleSize);
        LinearLayout.LayoutParams instrumentSize = new LinearLayout.LayoutParams(-1,dp(small?44:62));
        instrumentSize.topMargin=dp(6);
        left.addView(instrument,instrumentSize);
        LinearLayout modes = activity.row();
        modes.setPadding(dp(4),dp(4),dp(4),dp(4));
        modes.setBackgroundColor(0xff464b4b);
        instrumentSize.bottomMargin=dp(small?4:9);
        String[] labels = {"Авто", "Медиатека", "Bluetooth", "Эфир"};
        for (int i = 0; i < labels.length; i++) {
            String mode = MODES[i];
            modeButtons[i] = activity.button(labels[i], () -> {
                if ("air".equals(mode)) new ConsolePanel(activity).music();
                else if ("nextcloud".equals(mode)) new ConsolePanel(activity).library();
                else activity.command("/api/source/mode", json("mode", mode));
            });
            modeButtons[i].setAllCaps(false);
            modeButtons[i].setTextSize(activity.getResources().getConfiguration().screenWidthDp<360?10:12);
            modeButtons[i].setSingleLine(true);
            modeButtons[i].setPadding(0,0,0,0);
            addButton(modes, modeButtons[i], i==1 || i==2 ? 1.35f : .85f);
            modeButtons[i].getLayoutParams().height=dp(31);
        }
        controls.addView(modes);

        notice = text("", 14, true, 0xff693229);
        notice.setSingleLine(true);
        notice.setEllipsize(TextUtils.TruncateAt.END);
        controls.addView(notice);
        resume = activity.button("Продолжить Nextcloud",
                () -> activity.command("/api/player/resume-nextcloud", json()));
        activity.style(resume, true);
        controls.addView(resume);
        title = text("", small?18:25, true, INK);

        title.setLetterSpacing(-.04f);
        title.setMaxLines(1);
        title.setEllipsize(TextUtils.TruncateAt.END);
        title.setPadding(0,dp(8),0,0);
        controls.addView(title);
        artist = text("", 15, false, DETAIL);
        artist.setMaxLines(1);
        artist.setEllipsize(TextUtils.TruncateAt.END);
        controls.addView(artist);
        album = text("",13,false,DETAIL);
        album.setSingleLine(true);
        album.setEllipsize(TextUtils.TruncateAt.END);
        controls.addView(album,-1,dp(20));
        fileInfo = text("", small?11:12, true, DETAIL);
        fileInfo.setSingleLine(true);
        fileInfo.setEllipsize(TextUtils.TruncateAt.END);
        fileInfo.setPadding(0,0,0,0);
        fileInfo.setVisibility(View.GONE);
        controls.addView(fileInfo,-1,dp(18));

        seek = slider("Позиция трека", 1000);
        LinearLayout.LayoutParams trackSize=new LinearLayout.LayoutParams(-1,dp(24));
        trackSize.topMargin=dp(8);
        controls.addView(seek,trackSize);
        times=activity.row();
        position = text("0:00", 10.56f, false, DETAIL);
        total = text("0:00", 10.56f, false, DETAIL);
        times.addView(position,new LinearLayout.LayoutParams(0,-2,1));
        times.addView(total);
        controls.addView(times,-1,dp(15));
        seek.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override public void onStartTrackingTouch(SeekBar bar) { seeking = true; }
            @Override public void onStopTrackingTouch(SeekBar bar) {
                seeking = false;
                seekTo(bar.getProgress());
            }
            @Override public void onProgressChanged(SeekBar bar, int progress, boolean fromUser) {
                if (!fromUser) return;
                showPosition(duration * progress / seek.getMax());
                if (!seeking) seekTo(progress);
            }
        });

        LinearLayout transport = new LinearLayout(activity) {
            @Override protected void onMeasure(int w,int h) {
                int width=MeasureSpec.getSize(w);
                int gap=dp(5);
                boolean first=true;
                for(int i=0;i<getChildCount();i++) {
                    View key=getChildAt(i);
                    if(key.getVisibility()==GONE) continue;
                    LayoutParams p=(LayoutParams)key.getLayoutParams();
                    p.leftMargin=first?0:gap;
                    first=false;
                    p.weight=(key==library || key==configure)?1:0;
                    p.width=p.weight>0?0:external?dp(key==air?71:109):
                            Math.round(width*(key==play?.25f:.16f));
                }
                super.onMeasure(w,h);
            }
        };
        transport.setGravity(Gravity.CENTER);
        library=activity.button("Открыть библиотеку",activity::libraryPage);
        configure=activity.button("Подключить источники",activity::settingsPage);
        air=activity.button("Эфир",()->new ConsolePanel(activity).music());
        for(Button b:new Button[]{library,configure,air}) {
            b.setTextSize(12);
            b.setPadding(dp(3),0,dp(3),0);
            addButton(transport,b,1);
            metal(b,false);
            b.setVisibility(View.GONE);
        }
        shuffle = activity.button("⤨", () -> activity.command("/api/player/shuffle", json("enabled", !shuffled)));
        previous = activity.button("⏮", () -> transport("previous"));
        play = activity.button("▶", () -> transport(playing ? "pause" : "play"));
        next = activity.button("⏭", () -> transport("next"));
        repeat = activity.button("↻", () -> activity.command("/api/player/repeat", json("mode",
                "off".equals(repeatMode) ? "all" : ("all".equals(repeatMode) ? "one" : "off"))));
        for (Button button : new Button[]{shuffle, previous, play, next, repeat}) {
            button.setTextSize(21);
            addButton(transport, button, button == play ? 1.4f : 1);
        }
        RemoteChrome.icon(activity,previous,"prev",21,INK);
        RemoteChrome.icon(activity,next,"next",21,INK);
        previous.setContentDescription("Предыдущий трек");
        next.setContentDescription("Следующий трек");
        activity.style(play, true);
        transport.setPadding(0,dp(small?2:6),0,dp(small?2:5));
        controls.addView(transport);

        LinearLayout volumeRow = activity.row();
        mute = activity.button("Звук", () -> activity.command("/api/volume", json("muted", !muted)));
        volumeRow.addView(mute, new LinearLayout.LayoutParams(dp(38),dp(38)));
        volume = slider("Громкость", 100);
        LinearLayout.LayoutParams volumeSize=new LinearLayout.LayoutParams(0,dp(38),1);
        volumeSize.setMargins(dp(12),0,dp(12),0);
        volumeRow.addView(volume,volumeSize);
        loudness = text("0%",11.2f,false, INK);
        loudness.setGravity(Gravity.END|Gravity.CENTER_VERTICAL);
        volumeRow.addView(loudness, new LinearLayout.LayoutParams(dp(38),dp(38)));
        controls.addView(volumeRow);
        volume.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override public void onStartTrackingTouch(SeekBar bar) { draggingVolume = true; }
            @Override public void onStopTrackingTouch(SeekBar bar) {
                draggingVolume = false;
                setVolume(bar.getProgress());
            }
            @Override public void onProgressChanged(SeekBar bar, int progress, boolean fromUser) {
                if (!fromUser) return;
                loudness.setText(progress + "%");
                if (!draggingVolume) setVolume(progress);
            }
        });
        // Use the available content height, including when system bars change.
        root.addOnLayoutChangeListener((v,l,t,r,b,ol,ot,or,ob)->{
            if(b-t==ob-ot && r-l==or-ol) return;
            int usable=wide?b-t:b-t+dp(103);
            boolean compact=wide || usable<=dp(700);
            album.setVisibility(compact || album.length()==0?View.GONE:View.VISIBLE);
            strip.setVisibility(compact?View.GONE:View.VISIBLE);
            rule.setVisibility(strip.getVisibility());
            int inset=wide?dp(8):Math.max(dp(8),Math.min(dp(17),Math.round(usable*.014f)+dp(1)));
            int side=dp(wide?8:14);
            face.setPadding(side,inset,side,inset);
            instrumentSize.height=Math.max(dp(52),Math.min(dp(90),Math.round(usable*.066f)+dp(6)));
            instrumentSize.bottomMargin=dp(wide?0:compact?12:8);
            instrumentSize.topMargin=dp(wide?5:compact?14:9);
            trackSize.topMargin=dp(compact?3:8);
            transport.setPadding(0,dp(wide?2:4),0,dp(wide?2:6));
            mute.getLayoutParams().height=volumeSize.height=loudness.getLayoutParams().height=dp(wide?30:38);
            for(Button button:new Button[]{previous,play,next,shuffle,repeat,air,library,configure})
                button.getLayoutParams().height=dp(compact?37:44);
            int size=Math.min(27,Math.max(18,Math.round(usable*.032f/activity.getResources().getDisplayMetrics().density)));
            title.setTextSize(size);
            title.setPadding(0,dp(wide?2:8),0,0);
            title.getLayoutParams().height=dp(Math.round(size*1.2f)+(wide?2:8));
            artist.setTextSize(compact?14:16);
            artist.getLayoutParams().height=dp(compact?21:24);
            root.requestLayout();
        });
        for (Button b : new Button[]{previous,next,resume,range}) metal(b,false);
        metal(play,true);
        for (Button mode : modeButtons) mode.setEnabled(false);
        for (View view : new View[]{seek, volume, mute, shuffle, repeat, previous, play, next}) {
            view.setEnabled(false);
        }
        resume.setVisibility(View.GONE);
        notice.setVisibility(View.GONE);
    }

    private void metal(Button button, boolean selected) {
        metal(activity,button,selected);
    }

    static void metal(MainActivity activity,Button button, boolean selected) {
        if (button.isSelected() == selected && button.getTag() == Boolean.TRUE) return;
        button.setTag(Boolean.TRUE);
        button.setSelected(selected);
        GradientDrawable surface = new GradientDrawable(GradientDrawable.Orientation.TOP_BOTTOM,
            selected ? new int[]{0xff171b1c,0xff363d3e} :
                       new int[]{0xfff6f7f7,0xffd1d5d6,0xffbbc1c3,0xff989d9e});
        surface.setStroke(activity.dp(1),0xff62686a);
        surface.setCornerRadius(activity.dp(2));
        if(!selected) button.setElevation(activity.dp(2));
        else button.setElevation(0);
        button.setBackground(new android.graphics.drawable.RippleDrawable(
            ColorStateList.valueOf(0x44558991),surface,null));
        button.setTextColor(new ColorStateList(new int[][]{{-android.R.attr.state_enabled},{}},
                new int[]{0xff697071,selected ? 0xffb7fff8 : INK}));
    }

    static final class RecordSleeve extends android.graphics.drawable.Drawable {
        private final android.graphics.Paint ink = new android.graphics.Paint(1);
        public void draw(android.graphics.Canvas c) {
            float x=getBounds().exactCenterX(), y=getBounds().exactCenterY(), r=Math.min(x,y);
            c.drawColor(0xff181c1e);
            ink.setColor(0xff050707);
            c.drawCircle(x,y,r*.93f,ink);
            ink.setColor(0xff131718);
            c.drawCircle(x,y,r*.88f,ink);
            ink.setStyle(android.graphics.Paint.Style.STROKE);
            ink.setColor(0xff303435);
            float unit=android.content.res.Resources.getSystem().getDisplayMetrics().density;
            ink.setStrokeWidth(Math.max(.5f,unit));
            for(float i=r*.26f;i<r*.88f;i+=Math.max(1,unit*4)) c.drawCircle(x,y,i,ink);
            ink.setStyle(android.graphics.Paint.Style.FILL);
            ink.setColor(0xff162b29);
            c.drawCircle(x,y,r*.25f,ink);
            ink.setColor(0xff51aa9f);
            c.drawCircle(x,y,r*.23f,ink);
            ink.setColor(0xff111617);
            c.drawCircle(x,y,r*.05f,ink);
            ink.setColor(0xffbec3c5);
            c.drawCircle(x,y,r*.02f,ink);
        }
        public void setAlpha(int a) { ink.setAlpha(a); }
        public void setColorFilter(android.graphics.ColorFilter f) { ink.setColorFilter(f); }
        public int getOpacity() { return android.graphics.PixelFormat.OPAQUE; }
    }

    void updateLevels(JSONObject frame) {
        levels.update(frame);
        if(ambient!=null) ambient.levels.update(frame);
    }

    void showAmbient() {
        if(ambient!=null) return;
        root.setPadding(0,0,0,0);
        ambient=new AmbientScreen(activity);
        ambient.levels.update(levels.currentFrame());
        root.getChildAt(0).setVisibility(View.GONE);
        root.addView(ambient,-1,-1);
        updateAmbient();
    }

    void hideAmbient() {
        if(ambient==null) return;
        root.removeView(ambient);
        root.setPadding(dp(7),dp(5),dp(7),dp(7));
        root.getChildAt(0).setVisibility(View.VISIBLE);
        ambient=null;
    }

    private void updateAmbient() {
        if(ambient!=null) {
            ambient.title.setText(title.getText());
            ambient.artist.setText(artist.getText());
            String path=cover.getTag() instanceof String?(String)cover.getTag():"";
            activity.cover(path,ambient.cover,ambient.placeholder);
        }
    }

    View view() {
        levels.configure(activity);
        root.setForeground(activity.nightPlayer()?new android.graphics.drawable.ColorDrawable(0x6b000000):null);
        return root;
    }

    void update(JSONObject snapshot, long snapshotAt) {
        JSONObject player = object(snapshot, "player");
        JSONObject phone = object(snapshot, "bluetooth");
        JSONObject avrcp = object(phone, "avrcp");
        JSONObject output = object(snapshot, "output");
        JSONObject selected = output.optJSONObject("active");
        JSONObject sources = object(snapshot, "source");
        String active = sources.optString("active");
        JSONObject music = object(snapshot,"music");
        external = !music.optString("active","").isEmpty();
        bluetooth = !external && "bluetooth".equals(active);
        JSONObject track = (bluetooth ? avrcp : player).optJSONObject("track");
        if (external) track = null;
        boolean connected = phone.optBoolean("connected");
        boolean streaming = phone.optBoolean("streaming");
        boolean hasTrack = track != null && !value(track, "title", "").isEmpty();
        boolean avrcpAvailable = avrcp.optBoolean("available");
        boolean canPlay = bluetooth ? avrcpAvailable : selected != null && hasTrack;
        String sourceLabel = external ? ("radio".equals(music.optString("active"))?"Радио":music.optString("label")) : bluetooth ? "Bluetooth"
                : "nextcloud".equals(active) ? sourceName(track) : "Источник не активен";
        if (connected && !bluetooth && !external) sourceLabel += " · BT";
        // Codec details remain in the player information panel.
        if (snapshot.optLong("sleep_until")>0) sourceLabel += " · Сон " +
                Math.max(1,(snapshot.optLong("sleep_until")-snapshot.optLong("server_time")+59)/60) + " мин";
        if(activity.getResources().getConfiguration().screenWidthDp<380)
            sourceLabel=sourceLabel.replace("Bluetooth","BT");
        activity.inputStatus("●  "+sourceLabel);
        for (int i = 0; i < MODES.length; i++) {
            modeButtons[i].setVisibility(activity.moduleEnabled(MODES[i]) ? View.VISIBLE : View.GONE);
            modeButtons[i].setEnabled(true);
            metal(modeButtons[i], MODES[i].equals(external?"air":sources.optString("mode")));
        }
        playing = bluetooth ? "playing".equals(avrcp.optString("status")) : player.optBoolean("playing");
        title.setText(external ? value(music,"label",music.optString("active")) : hasTrack ? value(track, "title", "Без названия")
                : bluetooth ? (streaming ? "Bluetooth-поток" : "Ожидание телефона") : "Тишина");
        String subtitle = external ? ("radio".equals(music.optString("active"))?"Интернет-радио":"Управление на отправителе")
                : hasTrack ? subtitle(track) : bluetooth
                ? (avrcpAvailable ? (streaming?"Телефон передаёт":"Телефон подключён") : "Управление на телефоне")
                : "";
        String record = hasTrack ? value(track,"album","") : "";
        album.setText(record);
        if (!record.isEmpty()) {
            subtitle = value(track,"artist","");
            album.setVisibility(activity.getResources().getConfiguration().screenHeightDp>700?View.VISIBLE:View.GONE);
        } else album.setVisibility(View.GONE);
        artist.setText(subtitle);
        artist.setVisibility(subtitle.isEmpty() ? View.GONE : View.VISIBLE);
        String metadata = !bluetooth && hasTrack ? fileMetadata(player, track) : "";
        fileInfo.setText(metadata.isEmpty() ? "" : "Файл · " + metadata);
        boolean shortWindow=activity.getResources().getConfiguration().screenHeightDp<=350;
        fileInfo.setVisibility(metadata.isEmpty() || shortWindow?View.GONE:View.VISIBLE);
        String id = track == null ? "" : value(track, "cover_art", "");
        String path = id.isEmpty() ? "" : "/api/cover/" + Uri.encode(id) + "?size=700";
        activity.cover(path, cover, coverPlaceholder);
        updateAmbient();
        String message = selected == null ? "Подключите USB-ЦАП"
                : value(output, "route_error", "");
        if (message.isEmpty() && output.optBoolean("preferred_missing")) {
            message = "Закреплённый USB-ЦАП недоступен";
        }
        if (message.isEmpty() && !external && !bluetooth) message = value(player, "error", "");
        if (message.isEmpty() && phone.optBoolean("fault")) message="Нет входящего звука PipeWire";
        if (message.isEmpty() && object(snapshot,"volume").optBoolean("muted")) message="Звук выключен";
        if (message.isEmpty() && !playing && !streaming) message=value(music,"error","");
        org.json.JSONArray notices=snapshot.optJSONArray("notices");
        for (int i=0;message.isEmpty() && !external && notices!=null && i<notices.length();i++) {
            if ("bluetooth_idle".equals(notices.optString(i))) message="Телефон подключён, но не передаёт звук";
            if ("nextcloud_offline".equals(notices.optString(i)) && !bluetooth && track!=null
                    && "nextcloud".equals(track.optString("source"))) message="Nextcloud недоступен";
        }
        notice.setText(message);
        notice.setVisibility(message.isEmpty() ? View.GONE : View.VISIBLE);
        resume.setText("Продолжить "+sourceName(track));
        resume.setVisibility(!external && object(snapshot, "interruption").optBoolean("available")
                ? View.VISIBLE : View.GONE);

        duration = external ? 0 : bluetooth ? (track != null ? track.optDouble("duration", 0) : 0)
                : player.optDouble("duration", hasTrack?track.optDouble("duration",0):0);
        reportedPosition = bluetooth ? avrcp.optLong("position", -1) / 1000d : player.optDouble("position", 0);
        positionAt = snapshotAt;
        boolean showProgress = bluetooth ? reportedPosition >= 0 || duration > 0 : hasTrack;
        if (bluetooth || external) seeking = false;
        seek.setEnabled(!bluetooth && selected != null && duration > 0);
        seek.setContentDescription(bluetooth ? "Bluetooth. Перемотка на устройстве-источнике" : "Позиция трека");
        seek.setVisibility(showProgress ? View.VISIBLE : View.GONE);
        times.setVisibility(shortWindow ? View.GONE : seek.getVisibility());
        stopProgress();
        if (showProgress) updateProgress();
        boolean empty=!external && !bluetooth && !hasTrack;
        library.setVisibility(empty?View.VISIBLE:View.GONE);
        configure.setVisibility(library.getVisibility());
        air.setVisibility(external?View.VISIBLE:View.GONE);
        shuffle.setVisibility(!bluetooth && hasTrack?View.VISIBLE:View.GONE);
        repeat.setVisibility(shuffle.getVisibility());
        shuffled = player.optBoolean("shuffle");
        repeatMode = player.optString("repeat", "off");
        shuffle.setEnabled(hasTrack);
        repeat.setEnabled(hasTrack);
        RemoteChrome.icon(activity,repeat,"one".equals(repeatMode)?"repeat_one":"repeat",20,
                "off".equals(repeatMode)?INK:MainActivity.BLUE);
        RemoteChrome.icon(activity,shuffle,"shuffle",20,shuffled?MainActivity.BLUE:INK);
        metal(shuffle, shuffled);
        metal(repeat, !"off".equals(repeatMode));
        shuffle.setContentDescription(shuffled ? "Перемешивание включено" : "Перемешивание выключено");
        repeat.setContentDescription("Повтор " + ("one".equals(repeatMode) ? "трека"
                : ("all".equals(repeatMode) ? "очереди" : "выключен")));
        previous.setEnabled(canPlay);
        previous.setVisibility(!external && (hasTrack || bluetooth && avrcpAvailable)?View.VISIBLE:View.GONE);
        next.setVisibility(previous.getVisibility());
        play.setVisibility(external?View.VISIBLE:previous.getVisibility());
        play.setEnabled(external || canPlay);
        next.setEnabled(canPlay);
        if(external) {
            play.setCompoundDrawables(null,null,null,null);
            play.setText("Остановить");
            play.setTextSize(12);
            play.setGravity(Gravity.CENTER);
            play.setPadding(0,0,0,0);
        } else {
            RemoteChrome.icon(activity,play,playing?"pause":"play",26,0xffa4fff2);
        }
        play.setContentDescription(external ? "Остановить эфир" : playing ? "Пауза" : "Воспроизвести");

        JSONObject level = object(snapshot, "volume");
        volume.setMax(level.optInt("max",100));
        muted = level.optBoolean("muted");
        volume.setEnabled(true);
        mute.setEnabled(true);
        RemoteChrome.icon(activity,mute,muted?"mute":"volume",19,INK);
        mute.setContentDescription(muted ? "Включить звук" : "Выключить звук");
        mute.setBackgroundColor(Color.TRANSPARENT);
        if (!draggingVolume) {
            int amount = level.optInt("percent", 0);
            volume.setProgress(amount);
            loudness.setText(amount + "%");
        }
    }

    private String sourceName(JSONObject track) {
        return RemoteChrome.libraryName(track!=null?track.optString("source"):"");
    }

    private String subtitle(JSONObject track) {
        String performer = value(track, "artist", "");
        String album = value(track, "album", "");
        return performer.isEmpty() ? album : album.isEmpty() ? performer : performer + " · " + album;
    }

    private static String fileMetadata(JSONObject player, JSONObject track) {
        boolean legacy = !player.has("audio_info");
        JSONObject audio = object(player, "audio_info");
        List<String> parts = new ArrayList<>(4);
        String format = legacy ? value(track, "suffix", "").trim().toUpperCase(Locale.ROOT)
                : value(audio, "format", "").trim();
        if (!format.isEmpty()) parts.add(format);
        int depth = audio.optInt("bit_depth");
        if (depth > 0) parts.add(depth + " бит");
        int bitrate = legacy ? track.optInt("bitrate") : audio.optInt("bitrate");
        if (bitrate > 0) parts.add(bitrate + " кбит/с");
        int sampleRate = audio.optInt("sample_rate");
        if (sampleRate > 0) {
            String rate = sampleRate % 1000 == 0 ? Integer.toString(sampleRate / 1000)
                    : Double.toString(sampleRate / 1000.0).replace('.', ',');
            parts.add(rate + " кГц");
        }
        return TextUtils.join(" · ", parts);
    }

    private void transport(String action) {
        if (external) activity.command("/api/music", json("action","stop"));
        else if (bluetooth) activity.command("/api/bluetooth/action", json("action", action));
        else activity.command("/api/player/" + action, json());
    }

    private void seekTo(int progress) {
        if (!bluetooth && !external && seek.isEnabled()) {
            reportedPosition=duration*progress/seek.getMax();
            positionAt=android.os.SystemClock.elapsedRealtime();
            activity.command("/api/player/seek",json("position",reportedPosition));
        }
    }

    void changeVolume(int delta) {
        if (!volume.isEnabled()) return;
        volume.setProgress(volume.getProgress()+delta);
        setVolume(volume.getProgress());
    }

    private void setVolume(int amount) {
        activity.command("/api/volume", json("volume", amount));
    }

    private long positionAt;
    private double reportedPosition;
    private final Runnable tick = this::tickProgress;

    private void tickProgress() {
        if (seek.isShown()) updateProgress();
    }

    private void updateProgress() {
        boolean advance = playing && reportedPosition >= 0 && (bluetooth || duration > 0);
        double seconds = reportedPosition;
        if (advance) seconds += (android.os.SystemClock.elapsedRealtime() - positionAt) / 1000d;
        if (duration > 0) seconds = Math.min(seconds, duration);
        if (!seeking) {
            seek.setProgress(duration > 0 && seconds >= 0 ? (int) Math.round(seconds / duration * seek.getMax()) : 0);
            showPosition(seconds);
        }
        if (advance && (duration <= 0 || seconds < duration)) seek.postDelayed(tick, 500);
    }

    void stopProgress() { seek.removeCallbacks(tick); }

    private void showPosition(double elapsed) {
        position.setText(elapsed >= 0 ? formatTime(elapsed) : "—:——");
        total.setText(duration > 0 ? formatTime(duration) : "—:——");
    }

    static String formatTime(double seconds) {
        long length = Math.max(0, (long) seconds);
        if (length >= 3600) return String.format(Locale.ROOT, "%d:%02d:%02d", length / 3600, length / 60 % 60, length % 60);
        return String.format(Locale.ROOT, "%d:%02d", length / 60, length % 60);
    }

    private int dp(int value) {
        return activity.dp(value);
    }

    private TextView text(String value, float size, boolean bold, int color) {
        TextView view = activity.text(value, size, bold);
        view.setTextColor(color);
        return view;
    }

    private SeekBar slider(String name, int maximum) {
        SeekBar bar = new SeekBar(activity);
        bar.setContentDescription(name);
        bar.setMax(maximum);
        bar.setMinimumHeight(dp(40));
        GradientDrawable grip = new GradientDrawable(GradientDrawable.Orientation.LEFT_RIGHT,
                new int[]{0xff111819,0xff556064,0xff202324});
        grip.setSize(dp(12),dp(18));
        bar.setPadding(0,0,0,0);
        
        grip.setCornerRadius(dp(2));
        bar.setThumb(grip);
        bar.setThumbOffset(0);
        bar.setSplitTrack(false);
        bar.setThumbTintList(null);
        RemoteChrome.track(activity,bar,4,DIAL,0xff747b7c);
        return bar;
    }

    private void addButton(LinearLayout row, Button button, float weight) {
        LinearLayout.LayoutParams size = new LinearLayout.LayoutParams(0, -2, weight);
        if(row.getChildCount()>0) size.leftMargin=dp(3);
        row.addView(button, size);
    }
}
