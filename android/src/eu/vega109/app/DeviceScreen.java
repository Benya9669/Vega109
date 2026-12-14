package eu.vega109.app;

import android.app.AlertDialog;
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.drawable.GradientDrawable;
import android.os.Build;
import android.os.SystemClock;
import android.text.InputType;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.View;
import android.widget.ArrayAdapter;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.SeekBar;
import android.widget.Spinner;
import android.widget.TextView;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

import eu.vega109.app.VegaClient.Callback;

import static eu.vega109.app.MainActivity.json;

/** Native controls for the board's output, receiver, and library configuration. */
final class DeviceScreen {
    private final SettingsDirectory directory;
    private static final String[] SOURCE_MODES = {"auto", "nextcloud", "bluetooth"};
    private static final String[] SOURCE_LABELS = {"Авто", "Медиатека", "Bluetooth"};
    private static final String[] REPLAYGAIN_MODES = {"off", "track", "album"};
    private static final String[] REPLAYGAIN_LABELS = {"Выключен", "По треку", "По альбому"};
    private static final String[] DAC_FORMATS = {"auto", "S16_LE", "S24_3LE", "S24_LE", "S32_LE", "F32_LE"};
    private static final String[] DAC_LABELS = {"Авто", "16 бит", "24 бит", "24 бит в 32", "32 бит", "Float 32 бит"};
    private static final int[] DAC_RATES = {0, 44100, 48000, 88200, 96000, 176400, 192000};
    private static final int[] EQ_BANDS = {63, 160, 400, 1000, 2500, 6300, 12000, 16000};
    private static final int EQ_ZERO = 24;
    private static final String[] SMB_VERSIONS = {"", "3.1.1", "3.0", "2.1", "2.0", "1.0"};
    private static final String[] SMB_LABELS = {"Авто", "SMB 3.1.1", "SMB 3.0", "SMB 2.1", "SMB 2.0", "SMB 1.0"};
    private static final int LED_ON = Color.rgb(120, 236, 218);
    private static final int LED_ERROR = Color.rgb(212, 110, 95);
    private static final int LED_OFF = Color.rgb(110, 120, 125);

    private final MainActivity activity;
    private final LinearLayout root;
    private final ScrollView scroll;
    private final TextView outputStatus;
    private final TextView formatStatus;
    private final TextView equalizerStatus;

    private final Button testLeft;
    private final Button testRight;
    private final Button replaygain;
    private final CheckBox autoResume;
    private final TextView bluetoothStatus;
    private final TextView pairingStatus;
    private final Button stopPairing;
    private final LinearLayout pairedDevices;
    private final TextView nextcloudStatus;
    private final TextView smbStatus;
    private final Button reconnectSmb;
    private final Button clearSmb;
    private final Runnable pairingTick = this::renderPairing;
    private JSONObject output = new JSONObject();
    private JSONObject bluetooth = new JSONObject();
    private JSONObject playbackSettings;
    private String pairedDevicesKey;
    private long observedServerTime;
    private long observedDeviceTime;

    private int selectedSource;
    private int visibilityRevision;
    private boolean shown;
    private AlertDialog activeDialog;

    private final LinearLayout dacForm,formatForm,hifiForm,eqForm,btForm,integrations,cloudForm,smbForm,davForm;
    private EditText davSecret;
    private final EditText currentPassword,newPassword;
    private String dacKey,formatKey,hifiKey,eqKey,btKey,integrationKey;
    private Button startPairing,resetEq;
    private boolean submitting;

    private LinearLayout group(LinearLayout parent) {
        LinearLayout form=activity.column();
        parent.addView(form);
        return form;
    }

    DeviceScreen(MainActivity activity) {
        this.activity=activity;
        root=activity.column();
        root.setBackground(RemoteChrome.backdrop(activity,false));
        scroll=new ScrollView(activity);
        LinearLayout host=activity.column();
        host.setPadding(activity.dp(9),activity.dp(9),activity.dp(9),activity.dp(106));
        host.addView(RemoteChrome.eyebrow(activity,"Вега-109"),-1,activity.dp(16));
        TextView pageTitle=RemoteChrome.heading(activity,"Устройства и настройки");
        pageTitle.setMinHeight(activity.dp(38));
        host.addView(pageTitle);
        host.addView(new View(activity),-1,activity.dp(6));
        scroll.addView(host);
        root.addView(scroll,new LinearLayout.LayoutParams(-1,0,1));

        LinearLayout dac=RemoteChrome.card(activity,host,"Выход и USB-ЦАП",
                "Один физический выход для Nextcloud и Bluetooth","usb");
        dacForm=group(dac);
        Button refresh=action(dac,"Обновить список",()->post("/api/output/refresh",json(),this::updateOutput));
        refresh.setTextColor(MainActivity.MUTED);
        refresh.setCompoundDrawables(RemoteChrome.drawable(activity,"refresh",20,MainActivity.MUTED),null,null,null);
        refresh.setCompoundDrawablePadding(activity.dp(9));
        refresh.setMinHeight(activity.dp(36));
        refresh.setGravity(Gravity.CENTER_VERTICAL);
        refresh.addOnLayoutChangeListener((v,l,t,r,b,ol,ot,or,ob)->{
            if(r-l!=or-ol) refresh.setPadding(Math.max(0,(r-l-activity.dp(29)-(int)refresh.getPaint().measureText(refresh.getText().toString()))/2),0,0,0);
        });
        outputStatus=status(dac);
        RemoteChrome.rule(activity,dac,31,18);
        formatForm=group(dac);
        formatStatus=status(dac);
        status(dac).setText("Формат применяется к USB-ЦАПу для обоих источников. Если режим недоступен, Вега вернётся в Авто.");
        RemoteChrome.rule(activity,dac,31,31);
        RemoteChrome.Flow test=new RemoteChrome.Flow(activity,8);
        test.addView(activity.text("Проверка каналов",12.48f,false),-2,activity.dp(34));
        testLeft=RemoteChrome.small(activity,activity.button("Левый",()->testChannel("left")));
        testRight=RemoteChrome.small(activity,activity.button("Правый",()->testChannel("right")));
        test.addView(testLeft,-2,-2);
        test.addView(testRight,-2,-2);
        dac.addView(test);
        status(dac).setText("Тихо? Проверьте громкость Веги.");

        hifiForm=RemoteChrome.card(activity,host,"Hi-Fi","Обработка звука для всех источников","hifi");
        LinearLayout eq=RemoteChrome.card(activity,host,"Эквалайзер","8 полос · для всех источников","eq");
        eqForm=group(eq);
        equalizerStatus=status(eq);
        LinearLayout receiver=RemoteChrome.card(activity,host,"Bluetooth","Приёмник A2DP: VEGA-109 BT","bt");
        bluetoothStatus=status(receiver);
        btForm=group(receiver);
        pairingStatus=status(receiver);
        startPairing=action(receiver,"Подключить телефон",()->
                post("/api/bluetooth/pairing",json("seconds",120),this::updateBluetooth));
        activity.style(startPairing,true);
        stopPairing=action(receiver,"Закрыть окно сопряжения",()->bluetoothAction("end_pairing",""));
        RemoteChrome.rule(activity,receiver,18,0);
        pairedDevices=group(receiver);
        LinearLayout cloud=RemoteChrome.card(activity,host,"Nextcloud Music","Subsonic/OpenSubsonic API","cloud");
        nextcloudStatus=status(cloud);
        cloudForm=group(cloud);
        RemoteChrome.rule(activity,cloud,31,18);
        TextView gainLabel=activity.text("ReplayGain",12.8f,false);
        gainLabel.setTextColor(MainActivity.MUTED);
        cloud.addView(gainLabel);
        replaygain=action(cloud,"ReplayGain",this::chooseReplaygain);
        replaygain.setBackground(RemoteChrome.round(activity,MainActivity.BG,3,0xff42494f));
        replaygain.setGravity(Gravity.START|Gravity.CENTER_VERTICAL);
        replaygain.setCompoundDrawables(null,null,RemoteChrome.drawable(activity,"down",16,MainActivity.METAL),null);
        replaygain.setMinHeight(activity.dp(46));
        replaygain.setTypeface(activity.regular);
        replaygain.setContentDescription("ReplayGain");
        autoResume=new CheckBox(activity);
        autoResume.setText("Автоматически возвращаться к Nextcloud после Bluetooth");
        RemoteChrome.check(activity,autoResume);
        autoResume.setMinHeight(activity.dp(48));
        autoResume.setTextColor(MainActivity.METAL);
        autoResume.setButtonTintList(ColorStateList.valueOf(MainActivity.BLUE));
        togglePlaybackSettings(false);
        autoResume.setOnClickListener(v->savePlayback(json("auto_resume_nextcloud",autoResume.isChecked())));
        cloud.addView(autoResume);

        LinearLayout smb=RemoteChrome.card(activity,host,"SMB-библиотека","Вторая библиотека на сетевой шаре","folder");
        smbStatus=status(smb);
        smbForm=group(smb);
        reconnectSmb=action(smb,"Подключить заново",()->post("/api/smb/reconnect",json(),this::updateSmb));
        clearSmb=action(smb,"Отключить SMB",this::confirmClearSmb);
        LinearLayout webdav=RemoteChrome.card(activity,host,"WebDAV","Облачная папка · только чтение","cloud");
        davForm=group(webdav);
        LinearLayout display=RemoteChrome.card(activity,host,"Экран плеера","Только для этого пульта","display");
        Spinner light=spinner(display,"Цвет подсветки",new String[]{"Белый","Янтарный","Бирюзовый"},activity.meterLight());
        Spinner fall=spinner(display,"Затухание индикаторов",
                new String[]{"Без сглаживания","Быстрое","Медленное"},activity.meterFall());
        CheckBox night=new CheckBox(activity);
        RemoteChrome.check(activity,night);
        night.setText("Ночной режим");
        night.setTextColor(MainActivity.METAL);
        night.setMinHeight(activity.dp(52));
        night.setChecked(activity.nightPlayer());
        display.addView(night);
        action(display,"Применить",()->activity.saveDisplay(light.getSelectedItemPosition(),
                fall.getSelectedItemPosition(),night.isChecked()));
        TextView tip=activity.text("В меню «•••» плеера выберите «Заставка». Коснитесь экрана, чтобы вернуться.",12,false);
        tip.setTextColor(MainActivity.MUTED);
        tip.setPadding(0,activity.dp(12),0,0);
        display.addView(tip);
        LinearLayout access=RemoteChrome.card(activity,host,"Доступ","Пароль пульта Vega","lock");
        currentPassword=secret(access,"Текущий пароль");
        newPassword=secret(access,"Новый пароль");
        action(access,"Сменить пароль",()->{
            if(newPassword.length()<6) { newPassword.setError("Нужно минимум 6 символов"); return; }
            activity.changePassword(currentPassword.getText().toString(),newPassword.getText().toString(),this::clearPasswords);
        });
        action(access,"Выйти на этом устройстве",activity::logout);
        integrations=RemoteChrome.card(activity,host,"Интеграции","","link");
        LinearLayout diagnostics=RemoteChrome.card(activity,host,"Диагностика","Без API-ключей и паролей","diagnostic");
        new ConsolePanel(activity,diagnostics).diagnostics();
        action(dac,"Режим источника",this::chooseSource);
        directory=new SettingsDirectory(activity,host,scroll,dac,hifiForm,eq,receiver,cloud,smb,webdav,display,access,integrations,diagnostics);

    }

    private void clearPasswords() {
        currentPassword.getText().clear();
        newPassword.getText().clear();
        if(davSecret!=null) davSecret.getText().clear();
    }

    View view() {
        return root;
    }

    void onShown() {
        shown = true;
        togglePlaybackSettings(false);
        int revision = ++visibilityRevision;
        activity.get("/api/settings", value -> {
            if(revision!=visibilityRevision) return;
            updatePlayback(value);
            editNextcloud(object(value,"nextcloud"));
            editSmb(object(value,"smb"));
            if(value.has("webdav")) editDav(object(value,"webdav"));
        }, message -> {
            if (revision == visibilityRevision) activity.notifyError(message);
        });
        renderPairing();
    }

    boolean goBack() {
        if (!directory.goBack()) return false;
        clearPasswords();
        activity.hideKeyboard(root);
        return true;
    }

    void onHidden() {
        directory.goBack();
        shown = false;
        clearPasswords();
        cloudForm.removeAllViews();
        smbForm.removeAllViews();
        davForm.removeAllViews();
        davSecret=null;
        visibilityRevision++;
        pairingStatus.removeCallbacks(pairingTick);
        if (activeDialog != null) activeDialog.dismiss();
    }

    void update(JSONObject snapshot) {
        directory.update(snapshot);
        observedServerTime = snapshot.optLong("server_time", System.currentTimeMillis() / 1000);
        observedDeviceTime = SystemClock.elapsedRealtime();
        String integration=snapshot.optString("controller_scope")+"/"+snapshot.optInt("index_hours")
                +"/"+object(snapshot,"player").optInt("cache_seconds");
        if(!integration.equals(integrationKey)) {
            integrationKey=integration;
            integrations.removeViews(1,integrations.getChildCount()-1);
            new ConsolePanel(activity,integrations).integrations();
        }
        updateOutput(object(snapshot, "output"));
        updateBluetooth(object(snapshot, "bluetooth"));
        JSONObject nextcloud = object(snapshot, "nextcloud");
        String state = value(nextcloud, "status", "unconfigured");
        String label = "unconfigured".equals(state) ? "Не настроен" : "Проверяем подключение…";
        if ("online".equals(state)) label = "Подключён";
        if ("offline".equals(state)) label = "Нет связи";
        nextcloudStatus.setText(withDetail(label, value(nextcloud, "error", "")));
        indicator(nextcloudStatus, "online".equals(state) ? LED_ON : "offline".equals(state) ? LED_ERROR : LED_OFF);
        updateSmb(object(snapshot, "smb"));
        selectedSource = indexOf(SOURCE_MODES, value(object(snapshot, "source"), "mode", "auto"));
    }

    private void updateOutput(JSONObject data) {
        output = data;
        JSONObject active = data.optJSONObject("active");
        String label=active==null?"Подключите USB-ЦАП": "Сейчас: "+value(active,"description","USB-ЦАП")+
                ("pinned".equals(data.optString("mode")) && !data.optBoolean("preferred_missing")?" · закреплён":" · выбран автоматически");
        if (data.optBoolean("preferred_missing")) label += "\nЗакреплённый ЦАП отсутствует";
        String routeError = value(data, "route_error", "");
        outputStatus.setText(withDetail(label, routeError));
        outputStatus.setTextColor(routeError.isEmpty()?MainActivity.MUTED:LED_ERROR);
        String mode=value(data,"mode","auto");
        String devices=mode+value(data,"preferred_uid","")+array(data,"devices");
        if(!devices.equals(dacKey)) { dacKey=devices; chooseDac(); }
        String requested=object(data,"format").optString("requested_format")+"/"+object(data,"format").optInt("requested_rate");
        if(!requested.equals(formatKey)) { formatKey=requested; chooseFormat(); }
        String profile=object(data,"active").optString("uid")+data.optBoolean("profile")+object(data,"profiles")+object(data,"source_levels")+object(data,"hifi");
        if(data.has("hifi") && !profile.equals(hifiKey)) {
            hifiKey=profile;
            hifiForm.removeViews(1,hifiForm.getChildCount()-1);
            new ConsolePanel(activity,hifiForm).hifi();
        }
        String gains=array(object(data,"equalizer"),"gains")+"/"+object(activity.state(),"volume").optInt("max");
        if(!gains.equals(eqKey)) { eqKey=gains; editEqualizer(); }
        testLeft.setEnabled(active != null);
        testRight.setEnabled(active != null);
        JSONObject format = object(data, "format");
        List<String> actual = new ArrayList<>();
        String actualFormat = value(format, "actual_format", "");
        int actualRate = format.optInt("actual_rate");
        if (!actualFormat.isEmpty()) actual.add(actualFormat);
        if (actualRate > 0) actual.add(frequency(actualRate));
        String fallback = actual.isEmpty() ? "Текущий режим ЦАПа недоступен" : TextUtils.join(" · ", actual);
        formatStatus.setText(withDetail(value(format, "actual_label", fallback), value(format, "error", "")));
        JSONObject eq = object(data, "equalizer");
        String eqLabel = active == null ? "Настройки применятся при подключении ЦАПа" :
                eq.optBoolean("active") ? "Эквалайзер работает" : "Эквалайзер не загружен — звук идёт напрямую";
        equalizerStatus.setText(withDetail(eqLabel, value(eq, "error", "")));
    }

    private void chooseDac() {
        List<String> labels = new ArrayList<>();
        List<String> ids = new ArrayList<>();
        JSONArray devices = array(output, "devices");
        for (int i = 0; i < devices.length(); i++) {
            JSONObject device = devices.optJSONObject(i);
            if (device == null || value(device, "uid", "").isEmpty()) continue;
            ids.add(value(device, "uid", ""));
            String serial = value(device, "serial", "");
            String name = value(device, "description", "USB-ЦАП");
            labels.add(serial.isEmpty() ? name : name + " · " + serial);
        }
        dacForm.removeAllViews();
        android.widget.RadioButton auto=new android.widget.RadioButton(activity);
        android.widget.RadioButton pin=new android.widget.RadioButton(activity);
        LinearLayout pinned=activity.column();
        for(android.widget.RadioButton b:new android.widget.RadioButton[]{auto,pin}) {
            RemoteChrome.check(activity,b);
            b.setId(View.generateViewId());
            b.setPadding(activity.dp(6),0,activity.dp(8),0);
            b.setOnClickListener(v->{
                auto.setChecked(v==auto);
                pin.setChecked(v==pin);
            });
        }
        auto.setText("Авто — новый подключённый USB-ЦАП становится активным");
        auto.setMinHeight(activity.dp(59));
        auto.setBackground(RemoteChrome.round(activity,0x22000000,3,0xff42494f));
        auto.setTextSize(12);
        auto.setLineSpacing(activity.dp(4),1);
        pin.setText("Закрепить ЦАП");
        pin.setChecked("pinned".equals(output.optString("mode")));
        auto.setChecked(!pin.isChecked());
        dacForm.addView(auto);
        dacForm.addView(new View(activity),-1,activity.dp(13));
        pinned.setBackground(RemoteChrome.round(activity,0x22000000,3,0xff42494f));
        pinned.setPadding(activity.dp(6),activity.dp(4),activity.dp(12),activity.dp(11));
        pinned.addView(pin);
        pinned.addView(new View(activity),-1,activity.dp(5));
        dacForm.addView(pinned);
        int selected=ids.indexOf(value(output,"preferred_uid",""));
        if(selected<0 && pin.isChecked()) {
            ids.add(0,"");
            labels.add(0,"Закреплённый ЦАП отсутствует");
        }
        if(labels.isEmpty()) labels.add("Подключите USB-ЦАП");
        Spinner device=spinner(pinned,"",labels.toArray(new String[0]),Math.max(0,selected));
        device.setContentDescription("USB-ЦАП");
        action(dacForm,"Применить",()->{
            int i=device.getSelectedItemPosition();
            String uid=pin.isChecked() && i>=0 && i<ids.size()?ids.get(i):"";
            if(pin.isChecked() && uid.isEmpty()) { activity.notifyError("Выберите USB-ЦАП"); return; }
            post("/api/output/mode",json("mode",pin.isChecked()?"pinned":"auto","uid",uid),this::updateOutput);
        });
    }

    private void chooseFormat() {
        JSONObject format = object(output, "format");
        LinearLayout form=formatForm;
        form.removeAllViews();
        String[] rates = new String[DAC_RATES.length];
        int rateIndex = 0;
        for (int i = 0; i < rates.length; i++) {
            rates[i] = DAC_RATES[i] == 0 ? "Авто" : frequency(DAC_RATES[i]);
            if (DAC_RATES[i] == format.optInt("requested_rate")) rateIndex = i;
        }
        Spinner depth = spinner(form, "Битность ЦАПа", DAC_LABELS,
                indexOf(DAC_FORMATS, value(format, "requested_format", "auto")));
        Spinner rate = spinner(form, "Дискретизация ЦАПа", rates, rateIndex);
        action(form,"Применить формат",()->post("/api/output/format",
                json("format",DAC_FORMATS[depth.getSelectedItemPosition()],
                     "rate",DAC_RATES[rate.getSelectedItemPosition()]),this::updateOutput));
    }

    private void testChannel(String channel) {
        activity.command("/api/output/test", json("channel", channel));
    }

    private void editEqualizer() {
        eqForm.removeAllViews();
        LinearLayout rack=activity.row();
        rack.setPadding(0,activity.dp(14),0,activity.dp(18));
        eqForm.addView(rack);
        JSONArray values=array(object(output,"equalizer"),"gains");
        SeekBar[] levels=new SeekBar[EQ_BANDS.length];
        Runnable apply=()->{
            if(!activity.owns(this)) return;
            JSONArray gains=new JSONArray();
            for(SeekBar s:levels) gains.put((Object)((s.getProgress()-EQ_ZERO)/2.0));
            activity.post("/api/equalizer",json("gains",gains),data->{
                String error=value(data,"error","");
                if(!error.isEmpty()) activity.notifyError(error);
                activity.refreshRemote(null);
            },error->{ eqKey=null; activity.notifyError(error); activity.refreshRemote(null); });
        };
        for(int i=0;i<levels.length;i++) {
            LinearLayout column=activity.column();
            column.setGravity(Gravity.CENTER_HORIZONTAL);
            rack.addView(column,new LinearLayout.LayoutParams(0,-2,1));
            String label=frequency(EQ_BANDS[i]);
            SeekBar slider=new SeekBar(activity);
            levels[i]=slider;
            slider.setMax(EQ_ZERO*2);
            slider.setContentDescription(label);
            slider.setProgress(Math.round((float)values.optDouble(i,0)*2)+EQ_ZERO);
            slider.setThumbTintList(ColorStateList.valueOf(MainActivity.BLUE));
            slider.setProgressTintList(ColorStateList.valueOf(MainActivity.BLUE));
            slider.setPadding(activity.dp(12),0,activity.dp(12),0);
            GradientDrawable grip=RemoteChrome.round(activity,MainActivity.BLUE,8,0);
            grip.setSize(activity.dp(15),activity.dp(15));
            slider.setThumb(grip);
            slider.setThumbOffset(activity.dp(7));
            RemoteChrome.track(activity,slider,7,MainActivity.BLUE,0xff4a4b4c);
            slider.setRotation(-90);
            TextView db=activity.text(eqValue(slider.getProgress()),10.24f,true);
            db.setTextColor(MainActivity.BLUE);
            db.setGravity(Gravity.CENTER);
            column.addView(db,-1,activity.dp(15));
            android.widget.FrameLayout slot=new android.widget.FrameLayout(activity);
            slot.setClipChildren(false);
            slot.addView(slider,new android.widget.FrameLayout.LayoutParams(
                    activity.dp(144),activity.dp(32),Gravity.CENTER));
            column.addView(slot,new LinearLayout.LayoutParams(-1,activity.dp(144)));
            TextView freq=activity.text(EQ_BANDS[i]+"\nГц",9.6f,false);
            freq.setTextColor(MainActivity.MUTED);
            freq.setGravity(Gravity.CENTER);
            column.addView(freq);
            if(Build.VERSION.SDK_INT>=30) slider.setStateDescription(gain(slider.getProgress()));
            slider.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener(){
                private boolean dragging;
                @Override public void onProgressChanged(SeekBar bar,int progress,boolean user) {
                    db.setText(eqValue(progress));
                    if(Build.VERSION.SDK_INT>=30) bar.setStateDescription(gain(progress));
                    if(user && !dragging) { eqForm.removeCallbacks(apply); eqForm.postDelayed(apply,400); }
                }
                @Override public void onStartTrackingTouch(SeekBar bar) {
                    dragging=true;
                    eqForm.removeCallbacks(apply);
                    scroll.requestDisallowInterceptTouchEvent(true);
                }
                @Override public void onStopTrackingTouch(SeekBar bar) {
                    dragging=false;
                    scroll.requestDisallowInterceptTouchEvent(false);
                    eqForm.removeCallbacks(apply);
                    apply.run();
                }
            });
        }
        LinearLayout presets=activity.row();
        presets.setPadding(0,activity.dp(12),0,0);
        eqForm.addView(presets);
        int[][] curves={{0,-1,-3,-4,-4,-3,-2,-1},{-5,-4,-2,0,0,-1,-3,-4},{-6,-4,-2,0,-1,-3,-5,-6},new int[8]};
        for(int i=0;i<4;i++) {
            int[] curve=curves[i];
            Button preset=activity.button(new String[]{"Бас","Вокал","Ночь","Сбросить в 0"}[i],()->{
                eqForm.removeCallbacks(apply);
                for(int j=0;j<levels.length;j++) levels[j].setProgress(EQ_ZERO+2*curve[j]);
                apply.run();
            });
            RemoteChrome.small(activity,preset);
            if(i==3) {
                if(resetEq!=null) ((LinearLayout)resetEq.getParent()).removeView(resetEq);
                resetEq=preset;
                LinearLayout parent=(LinearLayout)eqForm.getParent();
                LinearLayout.LayoutParams size=new LinearLayout.LayoutParams(-1,-2);
                size.topMargin=activity.dp(13);
                parent.addView(preset,size);
            } else {
                PlayerScreen.metal(activity,preset,false);
                preset.setTypeface(activity.regular);
                preset.setTextSize(12);
                preset.setPadding(activity.dp(11),0,activity.dp(11),0);
                LinearLayout.LayoutParams size=new LinearLayout.LayoutParams(-2,activity.dp(31));
                size.rightMargin=activity.dp(6);
                presets.addView(preset,size);
            }
        }
        new ConsolePanel(activity,eqForm).levels();
    }

    private void chooseSource() {
        choices("Режим источника", activity.moduleEnabled("bluetooth") ? SOURCE_LABELS : java.util.Arrays.copyOf(SOURCE_LABELS,2), selectedSource, index ->
                activity.command("/api/source/mode", json("mode", SOURCE_MODES[index])));
    }

    private void chooseReplaygain() {
        choices("ReplayGain", REPLAYGAIN_LABELS, indexOf(REPLAYGAIN_MODES,
                value(playbackSettings, "replaygain", "off")), index ->
                savePlayback(json("replaygain", REPLAYGAIN_MODES[index])));
    }

    private void updatePlayback(JSONObject data) {
        playbackSettings = data;
        int mode = indexOf(REPLAYGAIN_MODES, value(data, "replaygain", "off"));
        replaygain.setText(REPLAYGAIN_LABELS[mode]);
        autoResume.setChecked(data.optBoolean("auto_resume_nextcloud", true));
        togglePlaybackSettings(true);
    }

    private void togglePlaybackSettings(boolean enabled) {
        autoResume.setEnabled(enabled);
        replaygain.setEnabled(enabled);
    }

    private void savePlayback(JSONObject body) {
        togglePlaybackSettings(false);
        activity.post("/api/settings/playback", body, this::updatePlayback, message -> {
            if (playbackSettings != null) updatePlayback(playbackSettings);
            activity.notifyError(message);
        });
    }

    private void updateBluetooth(JSONObject data) {
        bluetooth = data;
        String label = data.optBoolean("streaming") ? "Телефон передаёт звук" :
                data.optBoolean("connected") ? "Телефон подключён" : "Телефон не подключён";
        JSONObject avrcp=object(data,"avrcp");
        if(avrcp.optBoolean("available")) {
            String title=value(object(avrcp,"track"),"title","");
            label+=" · AVRCP"+(title.isEmpty()?"":" · "+title);
        }
        String codec = value(data, "codec", "");
        label+="\n"+(!codec.isEmpty()?"Кодек входящего потока · "+codecName(codec):
                data.optBoolean("streaming")?"Кодек входящего потока пока не определён":
                data.optBoolean("connected")?"Запустите музыку на телефоне, чтобы увидеть кодек":
                "Подключите телефон для проверки кодека");
        String art=avrcp.optString("artwork");
        label+="\nОбложка · "+("ready".equals(art)?"получена по Bluetooth":"waiting".equals(art)?
                "ожидаем данные от плеера":"unavailable".equals(art)?"не удалось получить":
                data.optBoolean("connected")?"источник не сообщил о поддержке":"нужно подключение");
        label+="\n"+ConsolePanel.btStatus(data);
        String error = value(data, "error", "");
        bluetoothStatus.setText(withDetail(label,error));
        indicator(bluetoothStatus, !error.isEmpty() ? LED_ERROR : data.optBoolean("connected") ? LED_ON : LED_OFF);
        renderPairing();
        JSONArray devices = array(data, "devices");
        StringBuilder trusted=new StringBuilder();
        for(int i=0;i<devices.length();i++) {
            JSONObject d=devices.optJSONObject(i);
            if(d!=null && d.optBoolean("trusted") && d.optBoolean("paired"))
                trusted.append(d.optString("address")).append(d.optString("name"));
        }
        String options=trusted.toString()+data.optString("startup")+data.optBoolean("auto_reconnect")
                +data.optString("codec_policy")+data.optString("codec_options");
        if(!options.equals(btKey)) {
            btKey=options;
            btForm.removeAllViews();
            new ConsolePanel(activity,btForm).bluetooth();
        }
        String key = devices.toString();
        if (key.equals(pairedDevicesKey)) return;
        pairedDevicesKey = key;
        pairedDevices.removeAllViews();
        for (int i = 0; i < devices.length(); i++) {
            JSONObject device = devices.optJSONObject(i);
            if (device == null) continue;
            String address = value(device, "address", "");
            if (address.isEmpty()) continue;
            String name = value(device, "name", address);
            boolean connected = device.optBoolean("connected");
            String description = connected ? "подключён" : device.optBoolean("paired")?"сопряжён":"отключён";
            int battery = device.optInt("battery", -1);
            if (battery >= 0) description += " · " + battery + "%";
            LinearLayout actions=activity.row();
            actions.setPadding(0,activity.dp(20),0,activity.dp(10));
            android.widget.ImageView logo=new android.widget.ImageView(activity);
            logo.setImageDrawable(RemoteChrome.drawable(activity,"bt",17,MainActivity.BLUE));
            logo.setScaleType(android.widget.ImageView.ScaleType.CENTER);
            logo.setBackground(RemoteChrome.round(activity,0xff252e33,18,0));
            actions.addView(logo,activity.dp(36),activity.dp(36));
            LinearLayout info=activity.column();
            info.setPadding(activity.dp(12),0,activity.dp(4),0);
            info.addView(activity.text(name,13,false));
            info.setMinimumWidth(activity.dp(60));
            status(info).setText(address+" · "+description);
            actions.addView(info,new LinearLayout.LayoutParams(0,-2,1));
            Button connect=RemoteChrome.small(activity,activity.button(connected?"Отключить":"Подключить",
                    ()->bluetoothAction(connected?"disconnect":"connect",address)));
            Button forget=RemoteChrome.small(activity,activity.button("Забыть",()->forgetPhone(address,name)));
            connect.setTextColor(MainActivity.MUTED);
            forget.setTextColor(0xffea7861);
            actions.addView(connect);
            actions.addView(new View(activity),activity.dp(4),1);
            actions.addView(forget);
            pairedDevices.addView(actions);
        }
        if (pairedDevices.getChildCount() == 0) status(pairedDevices).setText("Сопряжённых телефонов пока нет");
    }

    private void renderPairing() {
        pairingStatus.removeCallbacks(pairingTick);
        double now = observedServerTime + (SystemClock.elapsedRealtime() - observedDeviceTime) / 1000.0;
        int seconds = (int) Math.max(0, Math.ceil(bluetooth.optDouble("pairing_until", 0) - now));
        if (shown && seconds > 0) pairingStatus.postDelayed(pairingTick, 1000);
        startPairing.setVisibility(seconds>0?View.GONE:View.VISIBLE);
        stopPairing.setVisibility(seconds > 0 ? View.VISIBLE : View.GONE);
        pairingStatus.setText(seconds > 0 ? "Выберите приёмник в настройках Bluetooth телефона · "
                + seconds + " с" : "Сопряжение выключено");
    }

    private void forgetPhone(String address,String name) {
        show(new AlertDialog.Builder(activity).setTitle("Забыть «"+name+"»?")
                .setMessage("Для подключения потребуется новое сопряжение.")
                .setNegativeButton("Отмена",null)
                .setPositiveButton("Забыть",(d,w)->bluetoothAction("forget",address)).create(),null);
    }

    private void bluetoothAction(String action, String address) {
        post("/api/bluetooth/action", json("action", action, "address", address), this::updateBluetooth);
    }

    private void updateSmb(JSONObject data) {
        String state = value(data, "status", "unconfigured");
        String version = value(data, "active_version", "");
        boolean configured = data.optBoolean("configured");
        String label = configured ? "Шара отключена" : "Шара не настроена";
        if ("online".equals(state)) label = version.isEmpty() ? "Шара подключена" : "Шара подключена · SMB " + version;
        if ("mounting".equals(state)) label = "Шара монтируется…";
        if ("error".equals(state)) label = "Ошибка подключения";
        smbStatus.setText(withDetail(label, value(data, "error", "")));
        indicator(smbStatus, "online".equals(state) ? LED_ON : "error".equals(state) ? LED_ERROR : LED_OFF);
        reconnectSmb.setVisibility(configured ? View.VISIBLE : View.GONE);
        clearSmb.setVisibility(configured ? View.VISIBLE : View.GONE);
    }

    private void editNextcloud(JSONObject data) {
        LinearLayout form=cloudForm;
        form.removeAllViews();
        EditText url = input(form, "URL Subsonic", value(data, "url", ""), InputType.TYPE_TEXT_VARIATION_URI);
        url.setHint("https://cloud.example.ru/index.php/apps/music/subsonic");
        EditText key=secret(form,"API-ключ Music");
        key.setHint(data.optBoolean("has_key")?"Сохранён — оставьте пустым":"API-ключ из Music → Настройки");
        EditText user=input(form,"Имя пользователя (для старых версий Music)",value(data,"username",""),
                InputType.TYPE_TEXT_VARIATION_NORMAL);
        user.setHint("Необязательно");
        TextView result = status(form);
        result.setVisibility(View.GONE);
        status(form).setText("Основной пароль Nextcloud не нужен. Ключ хранится только на Веге.");
        action(form,"Проверить подключение",()->submit("/api/settings/nextcloud/test",nextcloudBody(url,user,key),
                response->{result.setVisibility(View.VISIBLE);result.setText("Подключение работает · "+value(response,"server","Nextcloud"));}));
        activity.style(action(form,"Сохранить",()->submit("/api/settings/nextcloud",nextcloudBody(url,user,key),
                response->{ key.getText().clear(); result.setVisibility(View.VISIBLE); result.setText("Сохранено"); })),true);
    }

    private JSONObject nextcloudBody(EditText url, EditText user, EditText key) {
        String secret = key.getText().toString().trim();
        return json("url", url.getText().toString().trim(), "username", user.getText().toString().trim(),
                "api_key", secret, "keep_key", secret.isEmpty() ? "1" : "0");
    }

    private void editDav(JSONObject data) {
        LinearLayout form=davForm;
        form.removeAllViews();
        EditText url=input(form,"Адрес папки",value(data,"url",""),InputType.TYPE_TEXT_VARIATION_URI);
        url.setHint("https://cloud.example.org/dav/Music/");
        EditText user=input(form,"Пользователь",value(data,"username",""),InputType.TYPE_TEXT_VARIATION_NORMAL);
        EditText password=secret(form,"Пароль приложения");
        davSecret=password;
        password.setHint(data.optBoolean("has_password")?"Сохранён · оставьте пустым":"Для гостевого доступа не требуется");
        status(form).setText("Укажите конечный адрес WebDAV. Используйте HTTPS. При смене адреса или пользователя введите пароль заново.");
        if(data.optBoolean("configured")) status(form).setText("Папка сохранена");
        Callback<JSONObject> updated=result->{
            password.getText().clear();
            if(shown) editDav(result);
            activity.refreshRemote(null);
        };
        activity.style(action(form,"Проверить и сохранить",()->submit("/api/settings/webdav",
                json("url",url.getText().toString().trim(),"username",user.getText().toString().trim(),
                        "password",password.getText().toString()),updated)),true);
        if(data.optBoolean("configured")) action(form,"Отключить WebDAV",()->show(new AlertDialog.Builder(activity)
                .setTitle("Отключить WebDAV?")
                .setMessage("Адрес и пароль будут удалены с платы. Записи в очереди сохранятся.")
                .setNegativeButton("Отмена",null).setPositiveButton("Отключить",(d,w)->
                        submit("/api/settings/webdav/clear",json(),updated)).create(),null));
    }

    private void editSmb(JSONObject data) {
        LinearLayout form=smbForm;
        form.removeAllViews();
        EditText url = input(form, "SMB-ссылка", value(data, "url", ""), InputType.TYPE_TEXT_VARIATION_URI);
        url.setHint("smb://nas.local/music");
        Spinner version=spinner(form,"Версия SMB",SMB_LABELS,indexOf(SMB_VERSIONS,value(data,"version","")));
        EditText user = input(form, "Пользователь", value(data, "username", ""), InputType.TYPE_TEXT_VARIATION_NORMAL);
        EditText domain = input(form, "Домен", value(data, "domain", ""), InputType.TYPE_TEXT_VARIATION_NORMAL);
        EditText password = secret(form, data.optBoolean("has_password") ? "Пароль SMB сохранён" : "Пароль SMB");
        user.setHint("Необязательно");
        domain.setHint("Необязательно");
        password.setHint(data.optBoolean("has_password")?"Сохранён — оставьте пустым":"Пароль или пусто для guest");
        status(form).setText("Пароль хранится только на Веге. Шара монтируется read-only в /mnt/vega-smb. «Авто» перебирает SMB 3.1.1 → 1.0; если NAS старый и появляется ошибка 22, выберите SMB 1.0 вручную.");
        activity.style(action(form,"ПОДКЛЮЧИТЬ SMB",()->submit("/api/settings/smb",
                json("url",url.getText().toString().trim(),"username",user.getText().toString().trim(),
                        "domain",domain.getText().toString().trim(),"password",password.getText().toString(),
                        "version",SMB_VERSIONS[version.getSelectedItemPosition()]),
                result->{ password.getText().clear(); updateSmb(result); })),true);
    }

    private void confirmClearSmb() {
        show(new AlertDialog.Builder(activity).setTitle("Отключить SMB?")
                .setMessage("Вега размонтирует шару и очистит параметры подключения SMB.")
                .setNegativeButton("Отмена", null).setPositiveButton("Отключить", (d, w) ->
                        post("/api/settings/smb/clear", json(), data->{ updateSmb(data); if(shown) editSmb(data); })).create(), null);
    }

    private void post(String path, JSONObject data, Callback<JSONObject> onSuccess) {
        activity.post(path, data, onSuccess, activity::notifyError);
    }

    private void submit(String path,JSONObject body,Callback<JSONObject> onSuccess) {
        if(submitting) return;
        submitting=true;
        int revision=visibilityRevision;
        activity.post(path,body,data->{
            submitting=false;
            if(revision==visibilityRevision) onSuccess.accept(data);
        },error->{ submitting=false; activity.notifyError(error); });
    }

    private void choices(String title, String[] options, int checked, Callback<Integer> choose) {
        show(new AlertDialog.Builder(activity).setTitle(title).setSingleChoiceItems(options, checked, (dialog, index) -> {
            dialog.dismiss();
            choose.accept(index);
        }).setNegativeButton("Отмена", null).create(), null);
    }

    private AlertDialog show(AlertDialog dialog, EditText secret) {
        if (activeDialog != null) activeDialog.dismiss();
        activeDialog = dialog;
        dialog.setOnDismissListener(ignored -> {
            if (secret != null) secret.getText().clear();
            if (activeDialog == dialog) activeDialog = null;
        });
        dialog.show();
        return dialog;
    }

    private EditText input(LinearLayout form, String label, String initial, int variation) {
        TextView fieldLabel = activity.text(label,12.8f,false);
        EditText field = activity.field("");
        field.setContentDescription(label);
        field.setId(View.generateViewId());
        fieldLabel.setLabelFor(field.getId());
        field.setInputType(InputType.TYPE_CLASS_TEXT | variation);
        field.setTypeface(activity.regular);
        field.setTextSize(12.8f);
        field.setHintTextColor(0xff82786b);
        field.setText(initial);
        field.setSingleLine(true);
        fieldLabel.setTextColor(MainActivity.MUTED);
        fieldLabel.setPadding(activity.dp(2),activity.dp(14),0,activity.dp(9));
        if(!label.isEmpty()) form.addView(fieldLabel);
        form.addView(field);
        return field;
    }

    private EditText secret(LinearLayout form, String label) {
        EditText field = input(form, label, "", InputType.TYPE_TEXT_VARIATION_PASSWORD);
        field.setSaveEnabled(false);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            field.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS);
        }
        return field;
    }

    private Spinner spinner(LinearLayout form, String label, String[] labels, int selected) {
        TextView fieldLabel = activity.text(label,12.8f,false);
        Spinner spinner = new Spinner(activity);
        spinner.setId(View.generateViewId());
        fieldLabel.setLabelFor(spinner.getId());
        spinner.setMinimumHeight(activity.dp(46));
        ArrayAdapter<String> adapter = RemoteChrome.options(activity,labels);
        adapter.setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item);
        spinner.setAdapter(adapter);
        spinner.setSelection(selected);
        fieldLabel.setTextColor(MainActivity.MUTED);
        fieldLabel.setPadding(activity.dp(2),activity.dp(14),0,activity.dp(9));
        if(!label.isEmpty()) form.addView(fieldLabel);
        RemoteChrome.styleSpinner(activity,spinner);
        form.addView(spinner);
        return spinner;
    }

    private TextView status(LinearLayout section) {
        TextView status = activity.text("",11.2f,false);
        status.setLineSpacing(activity.dp(3),1);
        status.setTextColor(MainActivity.MUTED);
        status.setPadding(0,activity.dp(12),0,activity.dp(3));
        section.addView(status);
        return status;
    }

    private void indicator(TextView label, int color) {
        Integer previous = (Integer) label.getTag();
        if (previous != null && previous == color) return;
        label.setTag(color);
        GradientDrawable led = new GradientDrawable();
        led.setShape(GradientDrawable.OVAL);
        led.setColor(color);
        led.setBounds(0, 0, activity.dp(8), activity.dp(8));
        label.setCompoundDrawablePadding(activity.dp(8));
        label.setCompoundDrawablesRelative(led, null, null, null);
    }

    private Button action(LinearLayout section, String label, Runnable onClick) {
        Button button = RemoteChrome.small(activity,activity.button(label,onClick));
        LinearLayout.LayoutParams lp=new LinearLayout.LayoutParams(-1,-2);
        lp.topMargin=activity.dp(section==dacForm || section==formatForm?13:10);
        section.addView(button,lp);
        return button;
    }

    private static JSONObject object(JSONObject data, String key) {
        JSONObject value = data.optJSONObject(key);
        return value == null ? new JSONObject() : value;
    }

    private static JSONArray array(JSONObject data, String key) {
        JSONArray value = data.optJSONArray(key);
        return value == null ? new JSONArray() : value;
    }

    private static String value(JSONObject data, String key, String fallback) {
        return data == null || data.isNull(key) ? fallback : data.optString(key, fallback);
    }

    private static int indexOf(String[] values, String value) {
        for (int i = 0; i < values.length; i++) {
            if (values[i].equals(value)) return i;
        }
        return 0;
    }

    private static String withDetail(String label, String detail) {
        return detail.isEmpty() ? label : label + "\n" + detail;
    }

    private static String eqValue(int progress) {
        return String.format(Locale.ROOT, "%.1f", (progress-EQ_ZERO)/2.0);
    }

    private static String gain(int progress) {
        return String.format(Locale.ROOT, "%+.1f дБ", (progress - EQ_ZERO) / 2.0).replace('.', ',');
    }

    private static String frequency(int hertz) {
        if (hertz < 1000) return hertz + " Гц";
        if (hertz % 1000 == 0) return (hertz / 1000) + " кГц";
        return (hertz / 1000.0 + " кГц").replace('.', ',');
    }

    static String codecName(String codec) {
        switch (codec) {
            case "aptx_hd": return "aptX HD";
            case "ldac": return "LDAC";
            case "aptx": return "aptX";
            case "sbc_xq": return "SBC-XQ";
            default: return codec.toUpperCase(Locale.ROOT);
        }
    }
}
