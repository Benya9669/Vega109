package eu.vega109.app;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.SharedPreferences;
import android.content.res.ColorStateList;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.RippleDrawable;
import android.graphics.drawable.StateListDrawable;
import android.net.nsd.NsdManager;
import android.net.nsd.NsdServiceInfo;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.util.LruCache;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.view.inputmethod.InputMethodManager;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.PopupMenu;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.IOException;
import java.lang.ref.WeakReference;
import java.net.URISyntaxException;
import java.util.Collections;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;

public final class MainActivity extends Activity {
    static final int BG = 0xff101315;
    static final int PANEL = 0xff1a1e21;
    static final int METAL = 0xfff2f5f6;
    static final int MUTED = 0xffa6b0b4;
    static final int BLUE = 0xff82e8da;
    private static final int INK = 0xff101b1c;
    private BiometricLogin biometric;
    private SavedPlayers saved;
    private final SharePanel share=new SharePanel(this);
    private WifiRetry wifiRetry;
    private String room="";
    private static final String DEFAULT_URL = "http://vega.local:8080";
    private static final String[] TABS = {"Сейчас", "Музыка", "Очередь", "Настройки"};

    private final ExecutorService reads = Executors.newFixedThreadPool(3);
    private final ExecutorService writes = Executors.newSingleThreadExecutor();
    private final ExecutorService images = Executors.newFixedThreadPool(2);
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final LruCache<String, Bitmap> artwork = new LruCache<String, Bitmap>(8 * 1024 * 1024) {
        @Override protected int sizeOf(String key, Bitmap value) {
            return value.getByteCount();
        }
    };
    private SharedPreferences prefs;
    private VegaClient client;
    VegaClient updateClient() { return client; }
    private VegaClient.EventStream events;
    private VegaClient.EventStream meters;
    private boolean foreground;
    private boolean authorized;
    private FrameLayout content;
    private TextView connectionStatus;
    private Button[] navButtons;
    private PlayerScreen player;
    private LibraryScreen library;
    private YandexPanel yandex;
    private int beforeYandex;

    void openYandex() {
        beforeYandex = tab;
        selectTab(4);
    }

    void leaveYandex() {
        if (tab == 4) selectTab(beforeYandex == 3 ? 3 : 1);
    }
    private LibraryScreen queue;
    private DeviceScreen settings;
    private JSONObject snapshot;
    private LinearLayout header, navigation;
    private RemoteChrome chrome;
    private String pendingReport;
    void libraryPage() { selectTab(1); }
    void libraryPage(int choice) { selectTab(1); library.browse(choice); }
    boolean owns(DeviceScreen screen) { return authorized && settings==screen; }
    void settingsPage() { selectTab(3); }
    void openOptions() { showMenu(brand); }
    void logout() { post("/api/auth/logout",json(),ignored->showAuth(false,""),this::notifyError); }
    void changePassword(String current,String next,Runnable success) {
        changePassword(current,next,success,this::notifyError);
    }
    private void changePassword(String current,String next,Runnable success,VegaClient.Callback<String> failure) {
        post("/api/auth/password",json("current",current,"new",next),result->{
            boolean restart=RemoteService.running;
            stopControls();
            stopEvents();
            startEvents();
            if (restart) enableControls();
            if(client.protectedLogin()) protectLogin(success); else success.run();
            Toast.makeText(this,"Пароль изменён",Toast.LENGTH_SHORT).show();
        },failure);
    }

    void chooseAudioSettings() {
        android.content.Intent i=new android.content.Intent(android.content.Intent.ACTION_OPEN_DOCUMENT)
                .addCategory(android.content.Intent.CATEGORY_OPENABLE).setType("application/json");
        try { startActivityForResult(i,110); }
        catch(android.content.ActivityNotFoundException ex) { notifyError("Не найден системный выбор файла"); }
    }

    private void readAudioSettings(android.net.Uri uri) {
        writes.execute(()->{
            try(java.io.InputStream stream=getContentResolver().openInputStream(uri)) {
                if(stream==null) throw new IOException();
                java.io.ByteArrayOutputStream bytes=new java.io.ByteArrayOutputStream();
                byte[] buffer=new byte[4096];
                int n;
                while((n=stream.read(buffer))!=-1) {
                    if(bytes.size()+n>262144) throw new IOException();
                    bytes.write(buffer,0,n);
                }
                JSONObject copy=new JSONObject(bytes.toString("UTF-8"));
                if(!"vega-audio-1".equals(copy.optString("schema"))) throw new IOException();
                runOnUiThread(()->{
                    if(isFinishing()||isDestroyed()) return;
                    new android.app.AlertDialog.Builder(this).setMessage("Восстановить настройки звука и перезапустить Vega?")
                        .setNegativeButton("Отмена",null).setPositiveButton("Восстановить",(d,k)->
                            post("/api/preferences",copy,r->Toast.makeText(this,"Vega перезапускается",Toast.LENGTH_LONG).show(),this::notifyError)).show();
                });
            } catch(IOException | SecurityException | org.json.JSONException ex) {
                runOnUiThread(()->notifyError("Выберите копию настроек звука Vega до 256 КБ"));
            }
        });
    }

    void saveDiagnostics(String report) { saveJson("vega-diagnostics.json",report); }

    void saveJson(String filename,String report) {
        android.content.Intent i=new android.content.Intent(android.content.Intent.ACTION_CREATE_DOCUMENT)
                .addCategory(android.content.Intent.CATEGORY_OPENABLE).setType("application/json")
                .putExtra(android.content.Intent.EXTRA_TITLE,filename);
        pendingReport=report;
        try { startActivityForResult(i,109); }
        catch(android.content.ActivityNotFoundException e) {
            pendingReport=null;
            notifyError("Не найден системный выбор файла");
        }
    }

    @Override protected void onActivityResult(int request,int result,android.content.Intent data) {
        super.onActivityResult(request,result,data);
        if(request==110 && result==RESULT_OK && data!=null && data.getData()!=null) readAudioSettings(data.getData());
        if(request!=109) return;
        String report=pendingReport;
        pendingReport=null;
        if(result!=RESULT_OK || data==null || data.getData()==null) return;
        if(report==null) { notifyError("Повторите сохранение отчёта"); return; }
        writes.execute(()->{
            try(java.io.OutputStream stream=getContentResolver().openOutputStream(data.getData(),"wt")) {
                if(stream==null) throw new IOException();
                stream.write(report.getBytes(java.nio.charset.StandardCharsets.UTF_8));
            } catch(IOException | SecurityException ex) {
                runOnUiThread(()->notifyError("Не удалось записать файл")); return;
            }
            runOnUiThread(()->Toast.makeText(this,"Файл сохранён",Toast.LENGTH_SHORT).show());
        });
    }
    private boolean full;
    private TextView inputStatus;
    private Button menuButton;
    private TextView brand;
    Typeface regular, boldFace, engraving;
    void inputStatus(String label) {
        if(!room.isEmpty() && label.startsWith("●")) label="●  "+room+"  ·  "+label.substring(1).trim();
        android.text.SpannableString line=new android.text.SpannableString(label);
        if(label.startsWith("●")) {
            int color=state().optBoolean("ready")?BLUE:0xffea7861;
            line.setSpan(new android.text.style.ForegroundColorSpan(color),0,1,0);
        }
        inputStatus.setText(line);
    }
    int meterLight() { return Math.max(0,Math.min(2,prefs.getInt("meter_light",0))); }
    int meterFall() { return Math.max(0,Math.min(2,prefs.getInt("meter_fall",0))); }
    boolean nightPlayer() { return prefs.getBoolean("night_player",false); }
    void saveDisplay(int light,int fall,boolean night) {
        prefs.edit().putInt("meter_light",light).putInt("meter_fall",fall)
                .putBoolean("night_player",night).apply();
        android.widget.Toast.makeText(this,"Настройки экрана сохранены",android.widget.Toast.LENGTH_SHORT).show();
    }
    void showAmbient() {
        goPlayer();
        fullscreen(true);
        player.showAmbient();
    }
    void toggleFullscreen() { fullscreen(!full); }

    boolean moduleEnabled(String key) {
        if ("spotify".equals(key)) return object(object(state(),"music"),"available").optBoolean(key);
        return object(state(),"modules").optBoolean(key,true) && object(state(),key).optBoolean("enabled",true);
    }

    JSONObject state() { return snapshot == null ? json() : snapshot; }
    void refreshRemote(Runnable done) {
        get("/api/state", s -> { update(s); if (done != null) done.run(); }, this::notifyError);
    }
    void goPlayer() { selectTab(0); }
    void fullscreen(boolean on) {
        full = on;
        if(!on && player!=null) player.hideAmbient();
        header.setVisibility(on || tab==0 && getResources().getConfiguration().screenHeightDp<=500 ? View.GONE : View.VISIBLE);
        navigation.setVisibility(on ? View.GONE : View.VISIBLE);
        getWindow().getDecorView().setSystemUiVisibility(on ?
                View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION |
                View.SYSTEM_UI_FLAG_FULLSCREEN : View.SYSTEM_UI_FLAG_VISIBLE);
    }
    private void stopControls() {
        stopService(new android.content.Intent(this, RemoteService.class));
    }
    private void enableControls() {
        RemoteService.authorize(client);
        android.content.Intent i = new android.content.Intent(this, RemoteService.class);
        if (android.os.Build.VERSION.SDK_INT >= 33 &&
                checkSelfPermission("android.permission.POST_NOTIFICATIONS") != 0)
            requestPermissions(new String[]{"android.permission.POST_NOTIFICATIONS"}, 27);
        if (android.os.Build.VERSION.SDK_INT >= 26) startForegroundService(i);
        else startService(i);
    }
    private int tab = -1;
    private int initialTab;
    private int screenGeneration;
    private NsdManager nsd;
    private volatile NsdManager.DiscoveryListener discovery;
    private Runnable discoveryTimeout;

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        regular = Typeface.createFromAsset(getAssets(),"arimo-400.ttf");
        boldFace = Typeface.createFromAsset(getAssets(),"arimo-700.ttf");
        engraving = Typeface.createFromAsset(getAssets(),"gelasio-700.ttf");
        prefs = getSharedPreferences("vega", MODE_PRIVATE);
        initialTab = state != null ? state.getInt("tab", 0) : 0;
        getWindow().setStatusBarColor(BG);
        getWindow().setNavigationBarColor(BG);
        setKeepScreenOn(prefs.getBoolean("keep_screen_on", false));
        if(state==null) share.receive(getIntent());
        else share.restore(getLastNonConfigurationInstance());
        if(android.os.Build.VERSION.SDK_INT>=30) biometric=new BiometricLogin();
        saved=new SavedPlayers(prefs);
        wifiRetry=new WifiRetry(getSystemService(android.net.ConnectivityManager.class),handler);
        if (saved.active().isEmpty()) showSetup(DEFAULT_URL, "");
        else connect(SavedPlayers.address(saved.active()));
    }

    @Override public Object onRetainNonConfigurationInstance() { return share.pending(); }

    @Override protected void onNewIntent(android.content.Intent intent) {
        super.onNewIntent(intent);
        share.receive(intent);
        presentShare();
    }

    private void presentShare() {
        if(!authorized || client==null || !foreground) return;
        String address=client.address();
        share.present(address,room,()->showSetup(address,""));
    }

    int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    LinearLayout column() {
        LinearLayout layout = new LinearLayout(this);
        layout.setOrientation(LinearLayout.VERTICAL);
        return layout;
    }

    LinearLayout row() {
        LinearLayout layout = new LinearLayout(this);
        layout.setGravity(Gravity.CENTER_VERTICAL);
        return layout;
    }

    TextView text(String value, float size, boolean bold) {
        TextView view = new TextView(this);
        view.setText(value);
        view.setTextSize(size);
        view.setTextColor(METAL);
        view.setTypeface(bold ? boldFace : regular);
        view.setIncludeFontPadding(false);
        view.setGravity(Gravity.CENTER_VERTICAL);
        return view;
    }

    Button button(String label, Runnable action) {
        Button button = new Button(this);
        button.setText(label);
        button.setAllCaps(false);
        button.setTypeface(boldFace);
        button.setStateListAnimator(null);
        button.setIncludeFontPadding(false);
        button.setLetterSpacing(0);
        button.setTextSize(14.4f);
        button.setMinHeight(dp(42));
        button.setMinimumHeight(dp(42));
        button.setMinWidth(0);
        button.setMinimumWidth(0);
        button.setPadding(dp(16), 0, dp(16), 0);
        skin(button);
        button.setOnClickListener(v -> action.run());
        return button;
    }

    void style(Button button, boolean selected) {
        button.setSelected(selected);
        button.setActivated(selected);
    }

    void skin(Button button) {
        skin(button,3);
    }

    void skin(Button button,int radius) {
        StateListDrawable backgrounds = new StateListDrawable();
        int[] selected = {android.R.attr.state_activated};
        int[] disabled = {-android.R.attr.state_enabled};
        backgrounds.addState(selected, buttonSurface(true,radius));
        backgrounds.addState(new int[0], buttonSurface(false,radius));
        button.setTextColor(new ColorStateList(
                new int[][]{{-android.R.attr.state_enabled, android.R.attr.state_activated},
                        disabled, selected, {}},
                new int[]{0xff536c76, MUTED, INK, METAL}));
        button.setBackgroundTintList(null);
        button.setBackground(backgrounds);
    }

    private RippleDrawable buttonSurface(boolean selected,int radius) {
        GradientDrawable surface = new GradientDrawable(GradientDrawable.Orientation.TOP_BOTTOM,
                selected ? new int[]{0xffc0f6ee, 0xff74c9bc}
                        : new int[]{0xff23282c, 0xff23282c});
        surface.setCornerRadius(dp(radius));
        surface.setStroke(dp(1), selected ? 0xffb5fff6 : 0xff42494f);
        return new RippleDrawable(ColorStateList.valueOf(0x2989b4c8), surface, null);
    }

    EditText field(String hint) {
        EditText field = new EditText(this);
        field.setTextColor(METAL);
        field.setHintTextColor(MUTED);
        field.setTextSize(16);
        field.setTypeface(regular);
        field.setIncludeFontPadding(false);
        field.setBackground(RemoteChrome.round(this,0xff111517,3,0xff42494f));
        field.setPadding(dp(12),0,dp(12),0);
        field.setMinimumHeight(dp(46));
        field.setGravity(Gravity.CENTER_VERTICAL);
        field.setHint(hint);
        field.setSingleLine(true);
        field.setSaveEnabled(false);
        return field;
    }

    private EditText password(String hint) {
        EditText field = field(hint);
        field.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        field.setTypeface(regular);
        return field;
    }

    GradientDrawable panel(int color) {
        GradientDrawable background = new GradientDrawable();
        background.setColor(color);
        background.setCornerRadius(dp(6));
        background.setStroke(dp(1), 0xff434a4e);
        return background;
    }

    private void logo(TextView label,float size) {
        android.text.SpannableString logo=new android.text.SpannableString("ВЕГА 109");
        logo.setSpan(new android.text.style.ForegroundColorSpan(BLUE),5,8,0);
        logo.setSpan(new android.text.style.RelativeSizeSpan(.67f),5,8,0);
        logo.setSpan(new android.text.style.SuperscriptSpan(),5,8,0);
        label.setTextSize(size);
        label.setLetterSpacing(-.035f);
        label.setText(logo);
    }

    private LinearLayout form(String title, String detail) {
        ScrollView root = new ScrollView(this);
        root.setBackground(RemoteChrome.backdrop(this,true));
        root.setFillViewport(true);
        FrameLayout center = new FrameLayout(this);
        root.addView(center);
        LinearLayout form = column();
        int width=Math.min(dp(440),getResources().getDisplayMetrics().widthPixels-dp(48));
        FrameLayout.LayoutParams placement=new FrameLayout.LayoutParams(width,-2,Gravity.CENTER);
        placement.setMargins(0,dp(46),0,dp(46));
        center.addView(form,placement);
        form.setPadding(dp(29),dp(30),dp(29),dp(30));
        GradientDrawable surface=RemoteChrome.surface(this);
        GradientDrawable stripe=RemoteChrome.round(this,0xffb3bcbe,3,0);
        android.graphics.drawable.LayerDrawable panel=new android.graphics.drawable.LayerDrawable(
                new android.graphics.drawable.Drawable[]{surface,stripe});
        panel.setLayerHeight(1,dp(5));
        panel.setLayerGravity(1,Gravity.TOP|Gravity.FILL_HORIZONTAL);
        form.setBackground(panel);
        form.setFocusableInTouchMode(true);
        TextView mark=text("",26.4f,true);
        logo(mark,26.4f);
        form.addView(mark,-1,dp(38));
        TextView over=RemoteChrome.eyebrow(this,"Домашний сетевой проигрыватель");
        over.setTextColor(MUTED);
        over.setTypeface(regular);
        over.setTextSize(10.24f);
        over.setLetterSpacing(.19f);
        over.setPadding(0,dp(25),0,dp(11));
        form.addView(over);
        TextView heading=RemoteChrome.heading(this,title);
        heading.setTextSize(28.8f);
        form.addView(heading,-1,dp(35));
        TextView description=text(detail,16,false);
        description.setTextColor(MUTED);
        description.setLineSpacing(dp(5),1);
        description.setPadding(0,dp(13),0,dp(31));
        form.addView(description);
        setContentView(root);
        form.requestFocus();
        return form;
    }

    private void showSetup(String initial, String message) {
        stopControls();
        resetConnection();
        LinearLayout form = form("Подключение", "Введите адрес Orange Pi или найдите проигрыватель в локальной сети.");
        EditText url = field(DEFAULT_URL);
        url.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        url.setText(initial);
        url.setOnFocusChangeListener((v,focused)->{ if(focused) wifiRetry.cancel(); });
        form.addView(url);
        url.setContentDescription("Адрес Vega");
        form.addView(new View(this),-1,dp(12));
        Button connect = button("Подключить", () -> {
            stopDiscovery();
            hideKeyboard(url);
            connect(url.getText().toString());
        });
        style(connect, true);
        form.addView(connect);
        TextView status = text(message, 14, false);
        status.setTextColor(BLUE);
        form.addView(new View(this),-1,dp(10));
        form.addView(button("Найти Вегу в сети", () -> discover(url, status)));
        form.addView(new View(this),-1,dp(10));
        AppUpdate update=new AppUpdate(this);
        form.addView(button("Обновить пульт · "+update.version(),()->update.check(update.version().contains("-rc"))));
        form.addView(new View(this), -1, dp(10));
        form.addView(status);
        savedPlayers(form,url);
    }

    private void savedPlayers(LinearLayout form,EditText url) {
        java.util.List<String> players=saved.ordered();
        if(players.isEmpty()) return;
        TextView title=RemoteChrome.eyebrow(this,"Мои проигрыватели");
        title.setPadding(0,dp(16),0,dp(4));
        form.addView(title);
        for(String origin:players) {
            String address=SavedPlayers.address(origin);
            String name=saved.alias(origin);
            String label=name.isEmpty()?address:name;
            LinearLayout row=row();
            row.setPadding(0,dp(8),0,0);
            Button choose=button(label,()->{
                hideKeyboard(url);
                connect(address);
            });
            choose.setGravity(Gravity.START|Gravity.CENTER_VERTICAL);
            choose.setPadding(dp(10),0,dp(10),0);
            choose.setSingleLine(true);
            choose.setEllipsize(android.text.TextUtils.TruncateAt.END);
            choose.setTextSize(13);
            if(origin.equals(saved.active())) choose.setTextColor(BLUE);
            row.addView(choose,new LinearLayout.LayoutParams(0,dp(48),1));
            Button more=button("•••",()->editSaved(origin,url.getText().toString()));
            more.setContentDescription("Изменить · "+label);
            more.setPadding(0,0,0,0);
            row.addView(new View(this),dp(6),1);
            row.addView(more,dp(48),dp(48));
            form.addView(row);
            if(!name.isEmpty()) {
                TextView hint=text(address,12,false);
                hint.setTextColor(MUTED);
                hint.setPadding(dp(2),dp(5),0,dp(3));
                form.addView(hint);
            }
        }
    }

    private void editSaved(String origin,String initial) {
        wifiRetry.cancel();
        stopDiscovery();
        String address=SavedPlayers.address(origin);
        EditText name=field("Например, Гостиная");
        name.setContentDescription("Название проигрывателя");
        name.setFilters(new android.text.InputFilter[]{new android.text.InputFilter.LengthFilter(40)});
        name.setText(saved.alias(origin));
        LinearLayout host=column();
        host.setPadding(dp(22),dp(12),dp(22),0);
        host.addView(name);
        android.widget.CheckBox retry=new android.widget.CheckBox(this);
        retry.setText("Повторять подключение при смене Wi-Fi");
        retry.setChecked(saved.wifiRetry(origin));
        host.addView(retry);
        if(origin.startsWith("http://")) {
            TextView note=text("HTTP не шифрует сессию. Включайте только для доверенных сетей.",12,false);
            note.setTextColor(MUTED);
            host.addView(note);
        }
        new AlertDialog.Builder(this).setTitle("Название проигрывателя")
                .setMessage(address).setView(host)
                .setPositiveButton("Сохранить",(dialog,id)->{
                    saved.edit(origin,name.getText().toString(),retry.isChecked());
                    showSetup(initial,"");
                })
                .setNegativeButton("Отмена",null)
                .setNeutralButton("Забыть",(dialog,id)->new AlertDialog.Builder(this)
                        .setTitle("Забыть проигрыватель?")
                        .setMessage(address+"\n\nАдрес и сессия будут удалены с этого телефона. Настройки на плате сохранятся.")
                        .setNegativeButton("Отмена",null)
                        .setPositiveButton("Забыть",(confirm,choice)->{
                            saved.forget(origin);
                            showSetup(initial.equals(address)?DEFAULT_URL:initial,"");
                        }).show()).show();
    }

    private void connect(String raw) {
        final String origin;
        try {
            origin = VegaClient.normalize(raw);
        } catch (URISyntaxException invalid) {
            showSetup(raw, "Проверьте адрес. Пример: http://192.168.1.50:8080");
            return;
        }
        resetConnection();
        client = new VegaClient(origin, prefs);
        checkLogin(origin,true);
    }

    private void checkLogin(String origin,boolean unlock) {
        String address=client.address();
        LinearLayout form=form("Подключение",address);
        if(unlock && client.canUnlock() && biometric!=null) {
            VegaClient target=client;
            TextView status=text("Подтвердите вход в Android или используйте пароль Vega.",14,false);
            status.setTextColor(MUTED);
            Runnable verify=()->biometric.request(this,reads,target,false,()->{
                if(client==target) checkLogin(origin,false);
            },status::setText);
            Button enter=button("Войти по биометрии",verify);
            style(enter,true);
            form.addView(enter);
            form.addView(new View(this),-1,dp(8));
            form.addView(button("Ввести пароль Vega",()->{
                biometric.cancel();
                checkLogin(origin,false);
            }));
            form.addView(button("Сменить сервер",()->showSetup(address,"")));
            form.addView(status);
            form.post(()->{
                if(client==target && foreground && enter.isAttachedToWindow()
                        && BiometricLogin.available(this)) verify.run();
            });
            return;
        }
        form.addView(text("Проверяем доступ…",16,false));
        form.addView(button("Изменить адрес",()->showSetup(address,"")));
        android.net.Network attempt=wifiRetry.current();
        get("/api/auth/status", response -> {
            if (!response.has("setup") || !response.has("authenticated") || !response.has("version")) {
                showSetup(address, "По этому адресу нет API Vega.");
                return;
            }
            if (response.optBoolean("authenticated")) openRemote(null);
            else showAuth(!response.optBoolean("setup"), "");
        }, message -> {
            showSetup(address,message);
            if(origin.equals(saved.active()) && saved.wifiRetry(origin)) {
                wifiRetry.arm(attempt,()->connect(address));
                if(foreground) wifiRetry.listen();
            }
        });
    }

    private void showAuth(boolean create, String message) {
        stopControls();
        clearRemote();
        LinearLayout form = form(create ? "Первый запуск" : "Вход",create ? "Задайте пароль для управления Вегой из домашней сети." : "Введите пароль, чтобы управлять проигрывателем.");
        EditText password = password(create ? "Пароль, минимум 6 символов" : "Пароль Vega");
        password.setContentDescription("Пароль");
        password.setHint("");
        form.addView(text("Пароль",12.48f,false),-1,dp(18));
        form.addView(new View(this),-1,dp(7));
        form.addView(password);
        EditText repeat = create ? password("Повторите пароль") : null;
        if (repeat != null) {
            form.addView(new View(this),-1,dp(15));
            form.addView(text("Повторите пароль",12.48f,false),-1,dp(18));
            form.addView(new View(this),-1,dp(7));
            form.addView(repeat);
        }
        form.addView(new View(this),-1,dp(15));
        TextView status = text(message, 14, false);
        status.setTextColor(BLUE);
        Button submit = button(create ? "Настроить Вегу" : "Войти", () -> {});
        style(submit, true);
        submit.setOnClickListener(v -> {
            String value = password.getText().toString();
            if (value.isEmpty() || (create && value.length() < 6)) {
                status.setText(create ? "Пароль должен быть не короче 6 символов." : "Введите пароль.");
                return;
            }
            if (repeat != null && !value.contentEquals(repeat.getText())) {
                status.setText("Пароли не совпадают.");
                return;
            }
            hideKeyboard(password);
            status.setText("");
            submit.setEnabled(false);
            post(create ? "/api/auth/setup" : "/api/auth/login", json("password", value), response -> {
                password.setText("");
                if (repeat != null) repeat.setText("");
                Runnable open=()->openRemote(response.optJSONObject("state"));
                if(client.protectedLogin()) protectLogin(open); else open.run();
            }, error -> {
                submit.setEnabled(true);
                status.setText(error);
            });
        });
        form.addView(submit);
        TextView foot=text("ВЕГА-109 · Orange Pi Zero 2W",10.88f,false);
        foot.setGravity(Gravity.CENTER);
        foot.setTextColor(MUTED);
        foot.setLetterSpacing(.05f);
        foot.setPadding(0,dp(26),0,0);
        form.addView(foot);
        Button server=button("Сменить сервер  ·  "+client.address(),()->showSetup(client.address(),""));
        server.setTextColor(MUTED);
        server.setBackgroundColor(Color.TRANSPARENT);
        server.setTextSize(12);
        // Keep the address switch accessible without resizing the shared login card.
        FrameLayout host=(FrameLayout)form.getParent();
        host.addView(server,new FrameLayout.LayoutParams(-1,-2,Gravity.TOP));
        form.addOnLayoutChangeListener((v,l,t,r,b,ol,ot,or,ob)->server.setTranslationY(b));
        status.setMinLines(0);
        status.setVisibility(message.isEmpty()?View.GONE:View.VISIBLE);
        status.addTextChangedListener(new android.text.TextWatcher() {
            public void beforeTextChanged(CharSequence s,int start,int count,int after) {}
            public void onTextChanged(CharSequence s,int start,int before,int count) {
                status.setVisibility(s.length()==0?View.GONE:View.VISIBLE);
            }
            public void afterTextChanged(android.text.Editable s) {}
        });
        form.addView(status);
    }

    private void openRemote(JSONObject initial) {
        clearRemote();
        saved.select(client.origin());
        room=saved.alias(client.origin());
        authorized = true;
        LinearLayout root = column();
        root.setBackgroundColor(BG);
        header = row();
        header.setBackgroundColor(0xff121619);
        brand = text("",21,true);
        brand.setContentDescription("ВЕГА 109. Меню подключения");
        brand.setOnClickListener(v -> openOptions());
        header.addView(brand);
        inputStatus = text("",10.88f,false);
        inputStatus.setTextColor(MUTED);
        inputStatus.setSingleLine(true);
        inputStatus.setEllipsize(android.text.TextUtils.TruncateAt.END);
        inputStatus.setGravity(Gravity.END);
        inputStatus.setPadding(dp(6),0,dp(9),0);
        inputStatus.setOnClickListener(v -> new ConsolePanel(this).details());
        header.addView(inputStatus,new LinearLayout.LayoutParams(0,-2,1));
        Button menu = button("•••", () -> {});
        menuButton=menu;
        menu.setTextSize(11);
        menu.setPadding(0,0,0,0);
        menu.setContentDescription("Меню подключения");
        menu.setOnClickListener(v -> {
            if(tab==0) new ConsolePanel(this).details();
            else showMenu(menu);
        });
        header.addView(menu, new LinearLayout.LayoutParams(dp(35), dp(26)));
        root.addView(header);
        connectionStatus = text("Подключение…", 13, false);
        connectionStatus.setTextColor(BLUE);
        connectionStatus.setPadding(dp(16), dp(6), dp(16), dp(6));
        connectionStatus.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        root.addView(connectionStatus);
        content = new FrameLayout(this);
        root.addView(content, new LinearLayout.LayoutParams(-1, 0, 1));
        chrome=new RemoteChrome(this);
        FrameLayout.LayoutParams placement=new FrameLayout.LayoutParams(-1,-2,Gravity.BOTTOM);
        placement.setMargins(dp(12),0,dp(12),dp(1));
        chrome.mini.setLayoutParams(placement);
        navigation = row();
        navigation.setBackgroundColor(0xff121619);
        boolean shortScreen=getResources().getConfiguration().screenHeightDp<=700;
        navigation.setPadding(dp(8),dp(shortScreen?2:8),dp(8),dp(shortScreen?2:7));
        navButtons = new Button[TABS.length];
        for (int i = 0; i < TABS.length; i++) {
            int page = i;
            Button button = button(TABS[i], () -> selectTab(page));
            button.setTextSize(10.88f);
            button.setTypeface(boldFace);
            button.setCompoundDrawablePadding(dp(3));
            button.setAllCaps(false);
            button.setPadding(dp(2), 0, dp(2), 0);
            String resource = new String[]{"nav_home","nav_library","nav_queue","nav_settings"}[i];
            android.graphics.drawable.Drawable icon=getDrawable(
                    getResources().getIdentifier(resource,"drawable",getPackageName())).mutate();
            icon.setBounds(0,0,dp(21),dp(21));
            button.setCompoundDrawables(null,icon,null,null);
            button.setGravity(Gravity.CENTER);
            button.setSingleLine(true);
            button.addOnLayoutChangeListener((v,l,t,r,b,ol,ot,or,ob)->{
                if(button.getCompoundDrawables()[0]==null) return;
                int edge=Math.max(0,(r-l-dp(26)-(int)button.getPaint().measureText(button.getText().toString()))/2);
                button.setPadding(edge,0,edge,0);
            });
            navButtons[i] = button;
            FrameLayout cell=new FrameLayout(this);
            cell.addView(button,new FrameLayout.LayoutParams(-1,-1));
            if(page==2) {
                FrameLayout.LayoutParams badge=new FrameLayout.LayoutParams(-2,-2,Gravity.TOP|Gravity.CENTER_HORIZONTAL);
                badge.topMargin=dp(1);
                badge.leftMargin=dp(16);
                chrome.badge.setElevation(dp(10));
                cell.addView(chrome.badge,badge);
            }
            navigation.addView(cell,new LinearLayout.LayoutParams(0,dp(50),1));
        }
        root.addView(navigation);
        root.addOnLayoutChangeListener((v,l,t,r,b,ol,ot,or,ob)->{
            if(b-t==ob-ot) return;
            boolean compact=b-t<=dp(700);
            navigation.setPadding(dp(8),dp(compact?2:8),dp(8),dp(compact?2:7));
        });
        setContentView(root);
        player = new PlayerScreen(this);
        selectTab(initialTab >= 0 && initialTab < TABS.length ? initialTab : 0);
        initialTab = 0;
        if (initial != null) update(initial);
        startEvents();
        presentShare();
    }

    private void selectTab(int page) {
        if (tab == page) {
            if (page == 3 && settings != null) settings.goBack();
            return;
        }
        if(tab==0 && player!=null) player.stopProgress();
        if (tab == 3 && settings != null) settings.onHidden();
        View view;
        switch (page) {
            case 4:
                if (yandex == null) yandex = new YandexPanel(this);
                view = yandex.view();
                break;
            case 1:
                if (library == null) library = new LibraryScreen(this, false);
                view = library.view();
                break;
            case 2:
                if (queue == null) queue = new LibraryScreen(this, true);
                view = queue.view();
                break;
            case 3:
                if (settings == null) settings = new DeviceScreen(this);
                view = settings.view();
                break;
            default:
                view = player.view();
        }
        if (page != 0 && full) fullscreen(false);
        tab = page;
        int inset=dp(page==0?14:16);
        header.setPadding(inset,0,inset,0);
        boolean horizontal=page==0 && getResources().getConfiguration().screenHeightDp<=500;
        header.setVisibility(horizontal?View.GONE:View.VISIBLE);
        if(menuButton.getParent()!= (horizontal?navigation:header)) {
            ((LinearLayout)menuButton.getParent()).removeView(menuButton);
            (horizontal?navigation:header).addView(menuButton,dp(35),dp(26));
        }
        header.setMinimumHeight(dp(page==0?38:56));
        logo(brand,page==0?20.48f:26.4f);
        menuButton.setVisibility(page==0?View.VISIBLE:View.GONE);
        inputStatus.setPadding(dp(6),0,page==0?dp(9):0,0);
        content.removeAllViews();
        content.addView(view, new FrameLayout.LayoutParams(-1, -1));
        if(page==1 || page==2 || page==4) content.addView(chrome.mini);
        for (int i = 0; i < navButtons.length; i++) {
            Button nav=navButtons[i];
            nav.getLayoutParams().height=horizontal?dp(32):-1;
            ((View)nav.getParent()).getLayoutParams().height=dp(horizontal?32:50);
            android.graphics.drawable.Drawable[] icons=nav.getCompoundDrawables();
            android.graphics.drawable.Drawable glyph=icons[0]!=null?icons[0]:icons[1];
            nav.setCompoundDrawables(horizontal?glyph:null,horizontal?null:glyph,null,null);
            if(!horizontal) nav.setPadding(dp(2),0,dp(2),0);
            boolean active = i == page || (page == 4 && i == 1);
            navButtons[i].setSelected(active);
            navButtons[i].setBackgroundColor(Color.TRANSPARENT);
            navButtons[i].setTextColor(active ? BLUE : MUTED);
            navButtons[i].setCompoundDrawableTintList(ColorStateList.valueOf(active ? BLUE : MUTED));
        }
        if (snapshot != null) renderTab();
        connectionStatus.setVisibility(snapshot!=null && snapshot.optBoolean("ready")?View.GONE:View.VISIBLE);
        menuButton.setContentDescription(page==0?"Таймер и сведения о плеере":"Меню подключения");
        if (page == 3) settings.onShown();
        syncMeters();
    }

    private void protectLogin(Runnable done) {
        if(biometric==null) { done.run(); return; }
        biometric.request(this,reads,client,true,()->{
            Toast.makeText(this,"Сессия защищена биометрией",Toast.LENGTH_SHORT).show();
            done.run();
        },error->{
            String reason=client.protectedLogin()?error+" В следующий раз понадобится пароль.":error;
            Toast.makeText(this,reason,Toast.LENGTH_LONG).show();
            done.run();
        });
    }

    private void biometricOptions() {
        boolean enabled=client.protectedLogin();
        String message=enabled?
                "Пульт завершит сессию. После следующего входа Android будет хранить обычную сессию для этой платы.":
                "При новом подключении к "+client.address()+" Android запросит биометрию. Пароль Vega останется доступен. Уже открытый пульт и включённые медиакнопки продолжат работать.";
        new AlertDialog.Builder(this).setTitle(enabled?"Отключить биометрию?":"Вход по биометрии")
                .setMessage(message).setNegativeButton("Отмена",null)
                .setPositiveButton(enabled?"Отключить и выйти":"Включить",(d,id)->{
                    if(!enabled) { protectLogin(()->{}); return; }
                    post("/api/auth/logout",json(),ignored->{
                        String origin=client.origin();
                        prefs.edit().remove(SavedPlayers.sealedKey(origin)).remove(SavedPlayers.tokenKey(origin))
                                .remove(SavedPlayers.expiryKey(origin)).apply();
                        connect(SavedPlayers.address(origin));
                    },this::notifyError);
                }).show();
    }

    private void showMenu(View anchor) {
        PopupMenu menu = new PopupMenu(this, anchor);
        if(saved.ordered().size()>1) menu.getMenu().add(client.address()).setEnabled(false);
        menu.getMenu().add("Эфир").setOnMenuItemClickListener(item -> {
            new ConsolePanel(this).music(); return true;
        });
        menu.getMenu().add("Сменить сервер").setOnMenuItemClickListener(item -> {
            showSetup(client.address(), "");
            return true;
        });
        if(biometric!=null) menu.getMenu().add("Вход по биометрии").setCheckable(true)
                .setChecked(client.protectedLogin()).setOnMenuItemClickListener(item->{
                    biometricOptions();
                    return true;
                });
        menu.getMenu().add("Сведения о плеере").setOnMenuItemClickListener(item -> {
            new ConsolePanel(this).details(); return true;
        });
        menu.getMenu().add("На весь экран").setOnMenuItemClickListener(item -> {
            goPlayer(); fullscreen(true); return true;
        });
        menu.getMenu().add("Уведомление и виджет").setCheckable(true).setChecked(RemoteService.running)
            .setOnMenuItemClickListener(item -> {
                if (RemoteService.running) stopControls(); else enableControls();
                return true;
            });
        boolean keys = prefs.getBoolean("volume_keys", false);
        menu.getMenu().add("Кнопки громкости управляют Vega").setCheckable(true).setChecked(keys)
                .setOnMenuItemClickListener(item -> {
                    prefs.edit().putBoolean("volume_keys", !keys).apply();
                    return true;
                });
        for (int minutes : new int[]{15,30,60,0}) {
            menu.getMenu().add(minutes == 0 ? "Отключить таймер сна" : "Сон через " + minutes + " мин")
                    .setOnMenuItemClickListener(item -> {
                        command("/api/timer", json("minutes", minutes));
                        return true;
                    });
        }
        JSONObject device = snapshot == null ? json() : object(object(snapshot,"bluetooth"),"connected_device");
        if (device.optBoolean("paired")) {
            menu.getMenu().add("Переподключить Bluetooth").setOnMenuItemClickListener(item -> {
                command("/api/bluetooth/action", json("action","reconnect","address",device.optString("address")));
                return true;
            });
        }
        boolean keep = prefs.getBoolean("keep_screen_on", false);
        menu.getMenu().add("Не выключать экран").setCheckable(true).setChecked(keep)
                .setOnMenuItemClickListener(item -> {
                    setKeepScreenOn(!keep);
                    return true;
                });
        menu.getMenu().add("Сменить пароль").setOnMenuItemClickListener(item -> {
            changePassword();
            return true;
        });
        menu.getMenu().add("Выйти").setOnMenuItemClickListener(item -> {
            logout();
            return true;
        });
        menu.show();
    }

    private void changePassword() {
        LinearLayout form = column();
        form.setPadding(dp(20), 0, dp(20), 0);
        EditText current = password("Текущий пароль");
        EditText next = password("Новый пароль");
        form.addView(current);
        form.addView(next);
        AlertDialog dialog = new AlertDialog.Builder(this).setTitle("Смена пароля")
                .setView(form).setNegativeButton("Отмена", null)
                .setPositiveButton("Сохранить", null).create();
        dialog.setOnShowListener(ignored -> {
            Button save = dialog.getButton(AlertDialog.BUTTON_POSITIVE);
            save.setOnClickListener(v -> {
                if (next.length() < 6) {
                    next.setError("Нужно минимум 6 символов");
                    return;
                }
                save.setEnabled(false);
                changePassword(current.getText().toString(),next.getText().toString(),dialog::dismiss,message->{
                    save.setEnabled(true);
                    notifyError(message);
                });
            });
        });
        dialog.show();
    }

    private void setKeepScreenOn(boolean keep) {
        if (keep) getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        else getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        prefs.edit().putBoolean("keep_screen_on", keep).apply();
    }

    void hideKeyboard(View view) {
        InputMethodManager keyboard = (InputMethodManager) getSystemService(INPUT_METHOD_SERVICE);
        if (keyboard != null) keyboard.hideSoftInputFromWindow(view.getWindowToken(), 0);
    }

    void notifyError(String message) {
        new AlertDialog.Builder(this).setMessage(message).setPositiveButton("ОК", null).show();
    }

    static JSONObject json(Object... pairs) {
        JSONObject body = new JSONObject();
        try {
            for (int i = 0; i < pairs.length; i += 2) body.put((String) pairs[i], pairs[i + 1]);
        } catch (JSONException invalid) {
            throw new IllegalArgumentException(invalid);
        }
        return body;
    }

    static JSONObject object(JSONObject parent, String key) {
        JSONObject nested = parent.optJSONObject(key);
        return nested == null ? json() : nested;
    }

    static String value(JSONObject object, String key, String fallback) {
        return object.isNull(key) ? fallback : object.optString(key, fallback);
    }

    void get(String path, VegaClient.Callback<JSONObject> success, VegaClient.Callback<String> failure) {
        request(path, null, success, failure);
    }

    void post(String path, JSONObject body, VegaClient.Callback<JSONObject> success,
              VegaClient.Callback<String> failure) {
        request(path, body == null ? json() : body, success, failure);
    }

    void command(String path, JSONObject body) {
        post(path, body, result -> {}, this::notifyError);
    }

    private void request(String path, JSONObject body, VegaClient.Callback<JSONObject> success,
                         VegaClient.Callback<String> failure) {
        VegaClient target = client;
        if (target == null) return;
        int generation = screenGeneration;
        (body == null ? reads : writes).execute(() -> {
            try {
                JSONObject result = target.request(path, body);
                runOnUiThread(() -> {
                    if (client == target && generation == screenGeneration && !isFinishing()) {
                        success.accept(result);
                    }
                });
            } catch (IOException | JSONException error) {
                runOnUiThread(() -> {
                    if (client != target || generation != screenGeneration || isFinishing()) return;
                    if (authorized && error instanceof VegaClient.HttpError
                            && target.expired((VegaClient.HttpError) error)) {
                        connect(target.address());
                    } else {
                        String message = error instanceof VegaClient.HttpError ? error.getMessage()
                                : "Нет ответа от Vega. Проверьте адрес и подключение к сети.";
                        failure.accept(message);
                    }
                });
            }
        });
    }

    void cover(String path, ImageView view, View placeholder) {
        cover(path, view, placeholder, path.startsWith("/api/cover/ym-art-") && path.endsWith("?size=700"));
    }

    private void cover(String path, ImageView view, View placeholder, boolean retry) {
        if (path.equals(view.getTag())) return;
        view.setTag(path);
        view.setImageDrawable(null);
        placeholder.setVisibility(View.VISIBLE);
        VegaClient target = client;
        if (path.isEmpty() || target == null) return;
        int generation = screenGeneration;
        Bitmap cached = artwork.get(path);
        if (cached != null) {
            view.setImageBitmap(cached);
            placeholder.setVisibility(View.INVISIBLE);
            return;
        }
        WeakReference<ImageView> image = new WeakReference<>(view);
        WeakReference<View> fallback = new WeakReference<>(placeholder);
        images.execute(() -> {
            if (image.get() == null) return;
            try {
                Bitmap bitmap = target.cover(path);
                if (bitmap == null) throw new IOException("Обложка недоступна");
                runOnUiThread(() -> {
                    if (client != target || generation != screenGeneration || !authorized) return;
                    artwork.put(path, bitmap);
                    ImageView bound = image.get();
                    if (bound != null && path.equals(bound.getTag())) {
                        bound.setImageBitmap(bitmap);
                        View label = fallback.get();
                        if (label != null) label.setVisibility(View.INVISIBLE);
                    }
                });
            } catch (IOException ignored) {
                // Retry the current player once, only while still bound to this track.
                if (retry) runOnUiThread(() -> {
                    ImageView bound = image.get();
                    if (bound == null) return;
                    bound.postDelayed(() -> {
                        View label = fallback.get();
                        if (client != target || generation != screenGeneration || !authorized
                                || !bound.isAttachedToWindow() || label == null || !path.equals(bound.getTag())) return;
                        bound.setTag(null);
                        cover(path, bound, label, false);
                    }, 2500);
                });
            }
        });
    }

    private void startEvents() {
        if (!foreground || !authorized || events != null) return;
        VegaClient.EventStream stream = client.new EventStream();
        events = stream;
        stream.start(state -> runOnUiThread(() -> {
            if (events == stream) update(state);
        }), () -> runOnUiThread(() -> {
            if (events == stream) {
                if(player!=null) player.stopProgress();
                connectionStatus.setText("Связь потеряна · переподключаемся…");
                connectionStatus.setVisibility(View.VISIBLE);
                inputStatus("Связь потеряна");
            }
        }), () -> runOnUiThread(() -> {
            if (events == stream) connect(client.address());
        }));
    }

    private void syncMeters() {
        boolean enabled = foreground && authorized && tab == 0 && snapshot != null
                && object(snapshot,"output").optJSONObject("active") != null
                && !object(snapshot,"volume").optBoolean("muted")
                && (!object(snapshot,"music").optString("active","").isEmpty() || object(snapshot,"player").optBoolean("playing")
                    || ("bluetooth".equals(object(snapshot,"source").optString("active"))
                        && object(snapshot,"bluetooth").optBoolean("streaming")));
        if (!enabled) {
            stopMeters();
        } else if (meters == null) {
            VegaClient.EventStream meter = client.new EventStream("/api/meters");
            meters = meter;
            meter.start(frame -> runOnUiThread(() -> {
                if (meters == meter) player.updateLevels(frame);
            }), () -> runOnUiThread(() -> {
                if (meters == meter) player.updateLevels(null);
            }), () -> runOnUiThread(() -> {
                if (meters == meter) connect(client.address());
            }));
        }
    }

    private void stopMeters() {
        if (meters == null) return;
        meters.stop();
        meters = null;
        if (player != null) player.updateLevels(null);
    }

    @Override public boolean onKeyDown(int code, android.view.KeyEvent event) {
        if (foreground && authorized && tab == 0 && snapshot != null && prefs.getBoolean("volume_keys",false)
                && (code == android.view.KeyEvent.KEYCODE_VOLUME_UP || code == android.view.KeyEvent.KEYCODE_VOLUME_DOWN)) {
            if (event.getRepeatCount() == 0 || event.getRepeatCount() % 3 == 0)
                player.changeVolume(code == android.view.KeyEvent.KEYCODE_VOLUME_UP ? 2 : -2);
            return true;
        }
        return super.onKeyDown(code,event);
    }

    private void stopEvents() {
        if(player!=null) player.stopProgress();
        stopMeters();
        if (events == null) return;
        events.stop();
        events = null;
    }

    long playerMillis() {
        JSONObject p=object(state(),"player");
        long position=Math.round(p.optDouble("position",0)*1000);
        return position+(p.optBoolean("playing")?android.os.SystemClock.elapsedRealtime()-snapshotAt:0);
    }

    private long snapshotAt;

    private void update(JSONObject state) {
        snapshot = state;
        snapshotAt = android.os.SystemClock.elapsedRealtime();
        connectionStatus.setVisibility(state.optBoolean("ready")?View.GONE:View.VISIBLE);
        syncMeters();
        String version = value(state, "version", "");
        connectionStatus.setText(state.optBoolean("ready")
                ? (version.isEmpty() ? "Подключено" : "Подключено · Vega " + version)
                : "Сервисы Vega запускаются…");
        renderTab();
    }

    ConsolePanel detailsPanel;

    private void renderTab() {
        if(detailsPanel!=null) detailsPanel.refreshDetails(snapshot);
        chrome.update(snapshot,tab==4?1:tab);
        if(tab==4) yandex.update(snapshot,chrome.mini.getVisibility()==View.VISIBLE);
        if(tab==1 || tab==2) (tab==1?library:queue).reserveMini(chrome.mini.getVisibility()==View.VISIBLE);
        switch (tab) {
            case 0: player.update(snapshot, snapshotAt); break;
            case 1: library.update(snapshot); break;
            case 2: queue.update(snapshot); break;
            case 3: settings.update(snapshot); break;
            default: break;
        }
    }

    private void clearRemote() {
        if(biometric!=null) biometric.cancel();
        share.close();
        pendingReport=null;
        if (full) fullscreen(false);
        screenGeneration++;
        stopEvents();
        authorized = false;
        if (settings != null) settings.onHidden();
        tab = -1;
        snapshot = null;
        player = null;
        library = null;
        yandex = null;
        queue = null;
        settings = null;
        artwork.evictAll();
    }

    private void resetConnection() {
        wifiRetry.cancel();
        stopDiscovery();
        clearRemote();
        if (client != null) client.close();
        client = null;
    }

    @SuppressWarnings("deprecation")
    private void discover(EditText url, TextView status) {
        wifiRetry.cancel();
        if (discovery != null) return;
        nsd = (NsdManager) getSystemService(NSD_SERVICE);
        if (nsd == null) {
            status.setText("Поиск недоступен. Введите IP-адрес вручную.");
            return;
        }
        AtomicBoolean resolving = new AtomicBoolean();
        String initial = url.getText().toString();
        final String serviceType = "_http._tcp.";
        NsdManager.DiscoveryListener listener = new NsdManager.DiscoveryListener() {
            @Override public void onDiscoveryStarted(String type) {}
            @Override public void onDiscoveryStopped(String type) {}
            @Override public void onStopDiscoveryFailed(String type, int error) {}
            @Override public void onServiceLost(NsdServiceInfo service) {}
            @Override public void onStartDiscoveryFailed(String type, int error) {
                runOnUiThread(() -> {
                    if (discovery != this) return;
                    stopDiscovery();
                    status.setText("Поиск недоступен. Введите IP-адрес вручную.");
                });
            }
            @Override public void onServiceFound(NsdServiceInfo service) {
                if (discovery != this || !service.getServiceName().toLowerCase(Locale.ROOT).contains("vega")
                        || !resolving.compareAndSet(false, true)) return;
                NsdManager.DiscoveryListener search = this;
                try {
                    nsd.resolveService(service, new NsdManager.ResolveListener() {
                        @Override public void onResolveFailed(NsdServiceInfo info, int error) {
                            resolving.set(false);
                        }
                        @Override public void onServiceResolved(NsdServiceInfo info) {
                            boolean allAddresses = android.os.Build.VERSION.SDK_INT >= 34
                                    || (android.os.Build.VERSION.SDK_INT == 33
                                    && android.os.ext.SdkExtensions.getExtensionVersion(33) >= 7);
                            String found = DiscoveryAddress.url(allAddresses ? info.getHostAddresses()
                                    : Collections.singletonList(info.getHost()), info.getPort());
                            runOnUiThread(() -> {
                                if (discovery != search) return;
                                stopDiscovery();
                                if (found == null) {
                                    status.setText("Vega найдена, но нет подходящего адреса. Введите IPv4 платы вручную.");
                                    return;
                                }
                                if (!initial.equals(url.getText().toString())) {
                                    status.setText("Адрес Vega в сети — " + found + ". Сохранён ваш ввод.");
                                    return;
                                }
                                url.setText(found);
                                status.setText("Найден «" + info.getServiceName() + "». Нажмите «Подключить».");
                            });
                        }
                    });
                } catch (IllegalArgumentException | IllegalStateException ignored) {
                    resolving.set(false);
                }
            }
        };
        discovery = listener;
        discoveryTimeout = () -> {
            stopDiscovery();
            status.setText("Vega не найдена. Проверьте Wi-Fi или введите IP-адрес вручную.");
        };
        status.setText("Ищем Вегу в локальной сети…");
        try {
            nsd.discoverServices(serviceType, NsdManager.PROTOCOL_DNS_SD, listener);
            handler.postDelayed(discoveryTimeout, 12000);
        } catch (IllegalArgumentException | IllegalStateException error) {
            stopDiscovery();
            status.setText("Поиск недоступен. Введите IP-адрес вручную.");
        }
    }

    private void stopDiscovery() {
        NsdManager.DiscoveryListener listener = discovery;
        discovery = null;
        if (discoveryTimeout != null) handler.removeCallbacks(discoveryTimeout);
        discoveryTimeout = null;
        if (listener == null) return;
        try {
            nsd.stopServiceDiscovery(listener);
        } catch (IllegalArgumentException | IllegalStateException ignored) {
            // The discovery manager already stopped this listener.
        }
    }

    @Override protected void onStart() {
        super.onStart();
        foreground = true;
        wifiRetry.listen();
        startEvents();
        presentShare();
    }

    @Override protected void onSaveInstanceState(Bundle out) {
        out.putInt("tab", tab);
        super.onSaveInstanceState(out);
    }

    @Override protected void onStop() {
        foreground = false;
        wifiRetry.pause();
        stopEvents();
        stopDiscovery();
        super.onStop();
    }

    @Override public void onBackPressed() {
        if (full) { fullscreen(false); return; }
        if (tab == 4) { yandex.back(); return; }
        if (tab == 1 && library.goBack()) return;
        if (tab == 3 && settings != null && settings.goBack()) return;
        if (authorized && tab > 0) {
            selectTab(0);
            return;
        }
        super.onBackPressed();
    }

    @Override protected void onDestroy() {
        resetConnection();
        reads.shutdownNow();
        writes.shutdownNow();
        images.shutdownNow();
        super.onDestroy();
    }
}
