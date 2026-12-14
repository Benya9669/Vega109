package eu.vega109.app;

import android.app.AlertDialog;
import android.content.Intent;
import android.graphics.*;
import android.net.Uri;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.View;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputMethodManager;
import android.widget.*;
import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayDeque;
import java.util.HashSet;

import static eu.vega109.app.MainActivity.*;

/** Full library screen. The board owns the account, queue and station. */
final class YandexPanel {
    private static final String API="/api/yandex";
    private static final String[] TABS={"home","likes","playlists","albums","artists","chart","history"};
    private static final String[] NAMES={"Главная","Мне нравится","Плейлисты","Альбомы","Исполнители","Чарт","Недавние"};
    private final MainActivity a;
    private final ScrollView scroll;
    private final LinearLayout body,results,tabs;
    private final TextView message;
    private final HashSet<String> liked=new HashSet<>();
    private final ArrayDeque<Page> stack=new ArrayDeque<>();
    private Page page=new Page("home","Главная");
    private boolean busy,connected,loadingAccount;
    private JSONObject connect;
    private TextView connectStatus;
    private Button connectButton;
    private int generation;
    private String wave="",current="";

    private static final class Page {
        String action,title,id="",kind="track",query="",art="";
        int number,offset;
        JSONObject pick;
        Page(String op,String name) { action=op; title=name; }
        Page(String op,String name,String key) { this(op,name); id=key; }
    }

    YandexPanel(MainActivity activity) {
        a=activity;
        scroll=new ScrollView(a);
        scroll.setFillViewport(true);
        body=a.column();
        body.setPadding(a.dp(13),a.dp(10),a.dp(13),a.dp(20));
        scroll.addView(body);
        results=a.column();
        tabs=a.row();
        message=a.text("",14,false);
        message.setTextColor(0xffffdaa4);
        message.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
    }

    View view() {
        loadAccount();
        return scroll;
    }

    void update(JSONObject state,boolean mini) {
        int pad=mini?a.dp(70):0;
        if(scroll.getPaddingBottom()!=pad) scroll.setPadding(0,0,0,pad);
        JSONObject music=object(state,"yandex");
        if(!a.moduleEnabled("yandex")) { a.leaveYandex(); return; }
        if(!music.has("wave")) return;
        if(!loadingAccount && music.optBoolean("configured")!=connected) { loadAccount(); return; }
        if(music.has("connect")) syncConnect(music.optJSONObject("connect"));
        String next=music.optString("wave","");
        if(!next.equals(wave)) {
            wave=next;
            if(connected && "home".equals(page.action) && results.getChildCount()>0 && results.getChildAt(0) instanceof Banner) {
                results.removeViewAt(0);
                results.addView(new Banner(),0);
            }
        }
        String track=object(object(state,"player"),"track").optString("id","");
        if(!track.equals(current)) {
            current=track;
            for(int i=0;i<results.getChildCount();i++) {
                View row=results.getChildAt(i);
                if(row.getTag() instanceof String) {
                    TextView title=row.findViewWithTag("song-title");
                    if(title!=null) title.setTextColor(current.equals(row.getTag())?BLUE:METAL);
                }
            }
        }
    }

    private LinearLayout.LayoutParams flex() { return new LinearLayout.LayoutParams(0,-2,1); }
    private void gap(LinearLayout host,int dp) { host.addView(new Space(a),1,a.dp(dp)); }
    private Button key(String title,Runnable run) {
        Button b=a.button(title,run);
        b.setTextSize(13);
        b.setPadding(a.dp(11),a.dp(6),a.dp(11),a.dp(6));
        b.setBackground(RemoteChrome.round(a,0xff242b2e,5,0xff495154));
        b.setTextColor(METAL);
        return b;
    }
    private Button glyph(String label,String name,Runnable run) {
        Button b=key("",run);
        b.setContentDescription(label);
        b.setBackgroundColor(Color.TRANSPARENT);
        RemoteChrome.icon(a,b,name,21,0xffc6d2d3);
        b.setLayoutParams(new LinearLayout.LayoutParams(a.dp(42),a.dp(42)));
        return b;
    }
    private Button playKey(String title,Runnable run) {
        Button b=key(title,run);
        b.setBackground(RemoteChrome.round(a,0xffffd477,5,0xffffe69d));
        b.setTextColor(0xff201b13);
        b.setCompoundDrawables(RemoteChrome.drawable(a,"play",18,0xff201b13),null,null,null);
        b.setCompoundDrawablePadding(a.dp(6));
        return b;
    }
    private void select(Button b,boolean selected) {
        b.setBackground(RemoteChrome.round(a,selected?0xff2a4140:0xff242b2e,5,selected?0xff5c968f:0xff495154));
        b.setTextColor(selected?0xffa6fff1:METAL);
        b.setSelected(selected);
    }
    private HorizontalScrollView rail(LinearLayout row) {
        HorizontalScrollView box=new HorizontalScrollView(a);
        box.setHorizontalScrollBarEnabled(false);
        box.setHorizontalFadingEdgeEnabled(true);
        box.setFadingEdgeLength(a.dp(12));
        box.addView(row);
        return box;
    }
    private void option(LinearLayout row,Button button) {
        if(row.getChildCount()>0) row.addView(new Space(a),a.dp(6),1);
        row.addView(button);
    }
    private LinearLayout actions(LinearLayout host) {
        gap(host,10);
        LinearLayout row=a.row();
        host.addView(rail(row));
        gap(host,6);
        return row;
    }
    private void info(String text) {
        message.setText(text);
        message.setVisibility(text.isEmpty()?View.GONE:View.VISIBLE);
    }
    private void error(String text) {
        busy=false;
        info(text);
        scroll.smoothScrollTo(0,0);
    }
    private void notice(String text) { Toast.makeText(a,text,Toast.LENGTH_SHORT).show(); }
    private void confirm(String text,Runnable run) {
        new AlertDialog.Builder(a).setMessage(text).setNegativeButton("Отмена",null)
            .setPositiveButton("Подтвердить",(d,i)->run.run()).show();
    }
    private void loadAccount() {
        loadingAccount=true;
        int ticket=++generation;
        a.get(API,r->{ if(ticket==generation) account(r); },err->{
            if(ticket!=generation) return;
            loadingAccount=false;
            body.removeAllViews();
            body.addView(key("Назад",this::back));
            body.addView(a.text(err,14,false));
            body.addView(key("Повторить",this::loadAccount));
        });
    }
    private void account(JSONObject data) {
        loadingAccount=false;
        connected=data.optBoolean("configured");
        connect=data.optJSONObject("connect");
        stack.clear();
        liked.clear();
        wave=data.optString("wave","");
        body.removeAllViews();
        results.removeAllViews();
        if(tabs.getParent() instanceof HorizontalScrollView) ((HorizontalScrollView)tabs.getParent()).removeView(tabs);
        tabs.removeAllViews();
        LinearLayout bar=a.row();
        bar.addView(glyph("Назад","back",this::back));
        bar.addView(a.text("Яндекс Музыка",20,true),flex());
        if(connected && data.has("wave")) bar.addView(key("Аккаунт",()->open(new Page("account","Аккаунт Яндекса"))));
        body.addView(bar);
        gap(body,10);
        if(connected && data.has("wave")) {
            input(body,"Поиск музыки","Найти",value->{
                Page p=new Page("search","Поиск · "+value);
                p.query=value;
                open(p);
            });
            gap(body,10);
            for(int i=0;i<TABS.length;i++) {
                int k=i;
                option(tabs,key(NAMES[k],()->{ stack.clear(); visit(new Page(TABS[k],NAMES[k])); }));
            }
            body.addView(rail(tabs));
            gap(body,12);
        }
        body.addView(message);
        body.addView(results);
        info(data.optString("error",""));
        if(connected && !data.has("wave")) {
            connected=false;
            info("Для волны и плейлистов обновите Vega на плате до 1.1.0.");
            return;
        }
        if(!connected) {
            results.addView(a.text("Подключите Яндекс Музыку",21,true));
            gap(results,12);
            results.addView(a.text("Подтвердите вход на сайте Яндекса. Для полных треков нужна подписка. Vega использует неофициальный клиент.",14,false));
            gap(results,16);
            if(!data.has("code")) results.addView(key("Получить код",()->authorize("begin")));
            else {
                results.addView(a.text(data.optString("code"),26,true));
                Uri url=Uri.parse(data.optString("url"));
                if("https".equals(url.getScheme()) && url.getHost()!=null &&
                        url.getHost().matches("ya\\.ru|((passport|oauth)\\.)?yandex\\.(ru|com)")) {
                    results.addView(key("Открыть Яндекс",()->{
                        try { a.startActivity(new Intent(Intent.ACTION_VIEW,url)); }
                        catch(android.content.ActivityNotFoundException ex) { error("Откройте "+url.getHost()+" в браузере"); }
                    }));
                }
                gap(results,8);
                results.addView(key("Проверить вход",()->authorize("finish")));
            }
            return;
        }
        visit(new Page("home","Главная"));
        a.post(API,json("action","liked"),r->{
            JSONArray ids=r.optJSONArray("ids");
            if(ids!=null && connected) {
                for(int i=0;i<ids.length();i++) liked.add(ids.optString(i));
                for(int i=0;i<results.getChildCount();i++) {
                    View row=results.getChildAt(i);
                    Button heart=row.findViewWithTag("like");
                    if(heart!=null) heartIcon(heart,(String)row.getTag());
                }
            }
        },err->notice("Не удалось загрузить отметки"));
    }
    private void authorize(String action) {
        send(API,json("action",action),r->{
            if(r.optBoolean("configured")) loadAccount(); else account(r);
            if("finish".equals(action)&&r.has("code")) info("Повторите проверку через "+r.optInt("interval")+" с.");
            a.refreshRemote(null);
        });
    }
    private void send(String url,JSONObject query,VegaClient.Callback<JSONObject> done) {
        if(busy) return;
        busy=true;
        int ticket=generation;
        a.post(url,query,r->{
            busy=false;
            if(ticket==generation && scroll.isAttachedToWindow()) done.accept(r);
        },err->{busy=false; if(ticket==generation) error(err);});
    }
    private void input(LinearLayout host,String hint,String label,VegaClient.Callback<String> submit) {
        EditText field=a.field(hint);
        field.setTextSize(14);
        field.setSingleLine(true);
        field.setImeOptions(EditorInfo.IME_ACTION_SEARCH);
        field.setFilters(new android.text.InputFilter[]{new android.text.InputFilter.LengthFilter(host==body?200:100)});
        Runnable apply=()->{
            String value=field.getText().toString().trim();
            if(value.isEmpty()) return;
            ((InputMethodManager)a.getSystemService(android.content.Context.INPUT_METHOD_SERVICE))
                .hideSoftInputFromWindow(field.getWindowToken(),0);
            field.clearFocus();
            submit.accept(value);
        };
        field.setOnEditorActionListener((v,id,e)->{ apply.run(); return true; });
        LinearLayout line=a.row();
        line.addView(field,flex());
        option(line,key(label,apply));
        host.addView(line);
    }
    void back() {
        if(!stack.isEmpty()) visit(stack.pop());
        else if(connected && !"home".equals(page.action)) visit(new Page("home","Главная"));
        else a.leaveYandex();
    }
    private void open(Page next) {
        page.offset=scroll.getScrollY();
        if(stack.size()>=20) stack.removeLast();
        stack.push(page);
        visit(next);
    }
    private void syncConnect(JSONObject state) {
        connect=state;
        if(state==null || connectButton==null) return;
        boolean on=state.optBoolean("enabled");
        String label=state.optString("message");
        if(label.contentEquals(connectStatus.getText()) && connectButton.isSelected()==on) return;
        connectStatus.setText(label);
        String status=state.optString("state");
        connectStatus.setTextColor(("retry".equals(status)||"waiting".equals(status)||"auth".equals(status))
                ?0xffffdaa4:on?0xffa6fff1:0xffb9c9cc);
        connectButton.setText(on?"Выключить Connect":"Включить Connect");
        connectButton.setSelected(on);
        connectButton.setTextColor(on?METAL:0xff231d14);
        connectButton.setBackground(RemoteChrome.round(a,on?0xff242b2e:0xffffda8c,5,on?0xff495154:0xffffe8b7));
    }
    private void connectCard() {
        LinearLayout card=a.column();
        card.setBackground(RemoteChrome.round(a,0xff203032,10,0xff455655));
        int pad=a.dp(16);
        card.setPadding(pad,pad,pad,pad);
        TextView tag=a.text("ВЕГА-109 · CONNECT",11,true);
        tag.setTextColor(0xffa0e3db);
        tag.setLetterSpacing(0.13f);
        card.addView(tag);
        gap(card,10);
        card.addView(a.text("Яндекс Музыка Connect",21,true));
        gap(card,10);
        card.addView(a.text("В приложении Яндекс Музыки откройте список устройств и выберите «Вега-109». Нужен тот же аккаунт. Звук идёт напрямую на ЦАП.",14,false));
        gap(card,14);
        connectButton=key("Connect",()->send(API,json("action","connect","enabled",!connect.optBoolean("enabled")),
                r->syncConnect(r.optJSONObject("connect"))));
        card.addView(connectButton);
        gap(card,10);
        connectStatus=a.text("",14,false);
        connectStatus.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        card.addView(connectStatus);
        results.addView(card);
        gap(results,20);
        syncConnect(connect);
    }
    private void visit(Page next) {
        connectButton=null;
        connectStatus=null;
        int ticket=++generation;
        page=next;
        for(int i=0;i<TABS.length;i++) select((Button)tabs.getChildAt(i*2),TABS[i].equals(page.action));
        results.removeAllViews();
        scroll.scrollTo(0,0);
        info("Загрузка…");
        if("home".equals(page.action)) {
            results.addView(new Banner());
            a.post(API,json("action","playlists"),r->{if(ticket==generation) home(r,ticket,"");},
                err->{if(ticket==generation) home(json(),ticket,err);});
        } else if("account".equals(page.action)) {
            info("");
            if(connect!=null) connectCard();
            heading(page.title,null);
            results.addView(a.text("Музыка доступна всем авторизованным пультам этой Vega.",14,false));
            gap(results,12);
            results.addView(key("Выйти из Яндекс Музыки",()->confirm("Выйти на Vega и остановить треки?",()->authorize("logout"))));
        } else {
            a.post(API,json("action",page.action,"page",page.number,"kind",page.kind,"query",page.query,"id",page.id),
                r->{ if(ticket==generation) render(r); },
                err->{ if(ticket==generation) { error(err); results.addView(key("Повторить",()->visit(page))); } });
        }
    }
    private void home(JSONObject r,int ticket,String warning) {
        info(warning);
        heading("Мои плейлисты",()->open(new Page("playlists","Плейлисты")));
        JSONArray lists=r.optJSONArray("playlists");
        if(lists!=null && lists.length()>0) cards(lists,true);
        else results.addView(key("Создать плейлист",()->open(new Page("playlists","Плейлисты"))));
        heading("Недавно слушали",()->open(new Page("history","Недавние")));
        a.post(API,json("action","history"),history->{
            if(ticket!=generation) return;
            JSONArray items=history.optJSONArray("items");
            if(items==null||items.length()==0) results.addView(a.text("Здесь появятся треки, которые вы слушали на Vega.",14,false));
            else {
                JSONArray recent=new JSONArray();
                for(int i=0;i<Math.min(6,items.length());i++) recent.put(items.optJSONObject(i));
                songs(recent,0,false);
            }
            restore();
        },err->{if(ticket==generation) info(err);});
    }
    private void restore() {
        Page shown=page;
        scroll.post(()->{if(shown==page) scroll.scrollTo(0,shown.offset);});
    }
    private void heading(String title,Runnable all) {
        gap(results,16);
        LinearLayout row=a.row();
        row.addView(a.text(title,20,true),flex());
        if(all!=null) row.addView(key("Все",all));
        results.addView(row);
        gap(results,10);
    }

    private void pair(LinearLayout host,Button left,Button right) {
        LinearLayout row=a.row();
        row.addView(left,flex());
        if(right!=null) {
            row.addView(new Space(a),a.dp(6),1);
            row.addView(right,flex());
        }
        host.addView(row);
        gap(host,6);
    }
    private void render(JSONObject r) {
        info("");
        results.removeAllViews();
        String action=page.action;
        if(page.art.isEmpty()) heading(page.title,null);
        else {
            LinearLayout row=a.row();
            row.addView(art(json("cover_art",page.art),76,"artist".equals(action)),a.dp(76),a.dp(76));
            row.addView(new Space(a),a.dp(12),1);
            row.addView(a.text(page.title,20,true),flex());
            results.addView(row);
            gap(results,10);
        }
        if("search".equals(action)) {
            String[] kinds={"track","artist","album","playlist"},labels={"Треки","Исполнители","Альбомы","Плейлисты"};
            Button[] filters=new Button[4];
            for(int i=0;i<kinds.length;i++) {
                String kind=kinds[i];
                Button b=key(labels[i],()->{page.kind=kind;paginate(0);});
                select(b,kind.equals(page.kind));
                filters[i]=b;
            }
            pair(results,filters[0],filters[1]);
            pair(results,filters[2],filters[3]);
        }
        if("stations".equals(action)) {
            JSONArray stations=r.optJSONArray("stations");
            if(stations==null || stations.length()==0) { info("Нет доступных станций"); return; }
            java.util.LinkedHashMap<String,LinearLayout> groups=new java.util.LinkedHashMap<>();
            for(int i=0;i<stations.length();i++) {
                JSONObject s=stations.optJSONObject(i);
                String group=s.optString("group");
                if(!groups.containsKey(group)) {
                    heading(group,null);
                    groups.put(group,actions(results));
                }
                option(groups.get(group),key(s.optString("title"),()->play(API,json("action","wave","station",s.optString("id")))));
            }
            return;
        }
        if("playlists".equals(action)||"saved".equals(action)) {
            if(page.pick==null) {
                LinearLayout row=actions(results);
                Button own=key("Мои",()->visit(new Page("playlists","Плейлисты")));
                Button saved=key("Сохранённые",()->visit(new Page("saved","Плейлисты")));
                select(own,"playlists".equals(action));
                select(saved,"saved".equals(action));
                option(row,own); option(row,saved);
            }
            if("playlists".equals(action)) {
                input(results,"Новый плейлист","Создать",title->send(API,json("action","create","title",title),this::choose));
                gap(results,12);
            }
        }
        if("artist".equals(action)||"discography".equals(action)) {
            LinearLayout row=actions(results);
            option(row,key("Волна исполнителя",()->play(API,json("action","wave","artist",page.id))));
            boolean artist="artist".equals(action);
            option(row,key(artist?"Альбомы":"Треки",()->{page.action=artist?"discography":"artist";paginate(0);}));
        }
        JSONArray lists=r.optJSONArray(r.has("playlists")?"playlists":"cards"),items=r.optJSONArray("items");
        if(lists!=null&&lists.length()>0) cards(lists,false);
        else if(items!=null && items.length()>0) {
            LinearLayout row=actions(results);
            option(row,playKey("Слушать",()->playSongs(items,0,r.optBoolean("more"))));
            option(row,key("+ В очередь · "+items.length(),()->queue(items,"append")));
            songs(items,r.optInt("revision"),r.optBoolean("more"));
        } else results.addView(a.text("Здесь пока нет доступных записей.",14,false));
        if(page.number>0||r.optBoolean("more")) {
            LinearLayout row=actions(results);
            if(page.number>0) option(row,key("Назад",()->paginate(page.number-1)));
            row.addView(a.text("   Стр. "+(page.number+1),14,false));
            if(r.optBoolean("more")) option(row,key("Далее",()->paginate(page.number+1)));
        }
        restore();
    }
    private void paginate(int number) {
        page.number=number;
        page.offset=0;
        visit(page);
    }
    private FrameLayout art(JSONObject data,int size,boolean round) {
        FrameLayout tile=new FrameLayout(a);
        tile.setBackground(RemoteChrome.round(a,0xff121619,round?120:5,0));
        tile.setClipToOutline(true);
        View fallback=new View(a);
        fallback.setBackground(new PlayerScreen.RecordSleeve());
        tile.addView(fallback);
        ImageView image=new ImageView(a);
        image.setScaleType(ImageView.ScaleType.CENTER_CROP);
        tile.addView(image);
        String id=value(data,"cover_art","");
        if(!id.isEmpty()) a.cover("/api/cover/"+Uri.encode(id)+"?size="+(size<60?100:300),image,fallback);
        return tile;
    }
    private TextView label(String name,boolean bold) {
        TextView t=a.text(name,bold?15:13,bold);
        t.setSingleLine(true);
        t.setEllipsize(TextUtils.TruncateAt.END);
        t.setTextColor(bold?METAL:MUTED);
        return t;
    }
    private void cards(JSONArray data,boolean horizontal) {
        int width=scroll.getWidth()-a.dp(26);
        if(width<=0) width=a.getResources().getDisplayMetrics().widthPixels-a.dp(26);
        int columns=Math.max(1,(width+a.dp(12))/a.dp(142));
        int size=horizontal?a.dp(134):(width+a.dp(12))/columns-a.dp(12);
        LinearLayout row=a.row();
        if(horizontal) results.addView(rail(row));
        for(int i=0;i<(horizontal?Math.min(data.length(),10):data.length());i++) {
            JSONObject obj=data.optJSONObject(i);
            if(!horizontal && i%columns==0) {
                row=a.row();
                row.setGravity(Gravity.TOP);
                results.addView(row);
                gap(results,16);
            }
            if(row.getChildCount()>0) row.addView(new Space(a),a.dp(12),1);
            LinearLayout card=a.column();
            boolean artist="artist".equals(obj.optString("kind"));
            card.addView(art(obj,134,artist),size,size);
            gap(card,8);
            TextView title=label(obj.optString("title"),true);
            TextView subtitle=label(value(obj,"subtitle",""),false);
            if(artist) {title.setGravity(Gravity.CENTER); subtitle.setGravity(Gravity.CENTER);}
            card.addView(title);
            gap(card,3);
            card.addView(subtitle);
            card.setOnClickListener(v->choose(obj));
            card.setFocusable(true);
            row.addView(card,size,-2);
        }
    }
    private void choose(JSONObject c) {
        if(page.pick!=null) {
            send(API,json("action","insert","id",c.optString("id"),"song",page.pick.optString("id"),
                    "album",page.pick.optString("album_id")),r->{notice("Добавлено в «"+c.optString("title")+"»");back();});
        } else {
            Page p=new Page(c.optString("kind","playlist"),c.optString("title"),c.optString("id"));
            p.art=value(c,"cover_art","");
            open(p);
        }
    }
    private void heartIcon(Button b,String id) {
        boolean on=liked.contains(id);
        b.setContentDescription(on?"Убрать из «Мне нравится»":"Мне нравится");
        b.setSelected(on);
        RemoteChrome.icon(a,b,"heart",20,on?0xffff9087:0xffc6d2d3);
    }
    private void songs(JSONArray items,int revision,boolean more) {
        for(int i=0;i<items.length();i++) {
            JSONObject song=items.optJSONObject(i);
            String id=song.optString("id");
            int index=i;
            LinearLayout row=a.row(),main=a.row(),names=a.column();
            row.setPadding(0,a.dp(8),0,a.dp(8));
            row.setTag(id);
            main.setOnClickListener(v->playSongs(items,index,more));
            main.setFocusable(true);
            main.addView(art(song,42,false),a.dp(42),a.dp(42));
            TextView title=label(song.optString("title"),true);
            title.setTag("song-title");
            title.setTextColor(current.equals(id)?BLUE:METAL);
            names.addView(title);
            gap(names,3);
            names.addView(label(song.optString("artist"),false));
            names.setPadding(a.dp(9),0,0,0);
            main.addView(names,flex());
            row.addView(main,flex());
            Button heart=glyph("Мне нравится","heart",()->{});
            heart.setTag("like");
            heartIcon(heart,id);
            heart.setOnClickListener(v->{
                boolean on=liked.contains(id);
                send(API,json("action",on?"unlike":"like","song",id),r->{
                    if(on) liked.remove(id); else liked.add(id);
                    heartIcon(heart,id);
                    if("likes".equals(page.action)&&on) {page.offset=scroll.getScrollY();visit(page);}
                });
            });
            row.addView(heart);
            row.addView(glyph("В очередь","plus",()->queue(new JSONArray().put(song),"append")));
            LinearLayout options=a.column();
            options.setVisibility(View.GONE);
            row.addView(glyph("Действия с треком","more",()->{
                if(options.getChildCount()==0) options(options,song,revision);
                boolean show=options.getVisibility()==View.GONE;
                options.setVisibility(show?View.VISIBLE:View.GONE);
                if(show) options.post(()->options.requestRectangleOnScreen(
                    new Rect(0,0,options.getWidth(),options.getHeight()),false));
            }));
            results.addView(row);
            results.addView(options);
            View separator=new View(a);
            separator.setBackgroundColor(0x24ffffff);
            results.addView(separator,-1,1);
        }
    }
    private void options(LinearLayout host,JSONObject song,int revision) {
        String id=song.optString("id");
        gap(host,6);
        pair(host,key("Волна по треку",()->play(API,json("action","wave","song",id))),
            key("Слушать следующим",()->queue(new JSONArray().put(song),"next")));
        Button artist=song.isNull("artist_id")?null:key("Исполнитель",()->open(
                new Page("artist",song.optString("artist"),song.optString("artist_id"))));
        Button album=song.isNull("album_id")?null:key("Альбом",()->{
            Page p=new Page("album",song.optString("album"),song.optString("album_id"));
            p.art=value(song,"cover_art","");
            open(p);
        });
        if(artist!=null) pair(host,artist,album);
        else if(album!=null) pair(host,album,null);
        if(!song.isNull("album_id")) {
            Button insert=key("В плейлист",()->{
                Page p=new Page("playlists","В плейлист · "+song.optString("title"));
                p.pick=song;
                open(p);
            });
            pair(host,insert,removeButton(song,revision));
        } else if(song.has("playlist_index")) pair(host,removeButton(song,revision),null);
    }
    private Button removeButton(JSONObject song,int revision) {
        if(!song.has("playlist_index")) return null;
        String id=song.optString("id");
        Button button=key("Из плейлиста",()->confirm(
                "Убрать трек из плейлиста Яндекс Музыки?",()->send(API,json("action","remove","id",page.id,
                "song",id,"index",song.optInt("playlist_index"),"revision",revision),r->{
                    page.offset=scroll.getScrollY();visit(page);
                })));
        button.setTextColor(0xffffaba4);
        return button;
    }
    private void queue(JSONArray songs,String mode) {
        send("/api/queue/add",json("tracks",songs,"mode",mode),r->notice(
            "next".equals(mode)?"Трек будет следующим":"В очередь добавлено треков · "+songs.length()));
    }
    private void playSongs(JSONArray items,int index,boolean more) {
        if(more && java.util.Arrays.asList("artist","album","likes","playlist","chart").contains(page.action))
            play(API,json("action","play","list",page.action,"page",page.number,"id",page.id,"index",index,
                "song",items.optJSONObject(index).optString("id")));
        else play("/api/queue/play",json("tracks",items,"index",index));
    }
    private void play(String url,JSONObject query) {
        send(url,query,r->{a.goPlayer(); a.refreshRemote(null);});
    }

    private final class Banner extends LinearLayout {
        final Paint paint=new Paint(Paint.ANTI_ALIAS_FLAG);
        final Path path=new Path();

        Banner() {
            super(a);
            setOrientation(VERTICAL);
            setPadding(a.dp(18),a.dp(24),a.dp(18),a.dp(24));
            setBackground(RemoteChrome.round(a,0xff152628,8,0xff586163));
            setWillNotDraw(false);
            TextView label=a.text(wave.isEmpty()?"ПЕРСОНАЛЬНО ДЛЯ ВАС":"АВТОПОДБОР ВКЛЮЧЁН",10,true);
            label.setLetterSpacing(.15f);
            label.setTextColor(0xffa0e3db);
            addView(label);
            gap(this,8);
            addView(a.text(wave.isEmpty()?"Моя волна":wave,30,true));
            gap(this,20);
            LinearLayout row=a.row();
            option(row,playKey(wave.isEmpty()?"Слушать":"Новая волна",()->play(API,json("action","wave"))));
            option(row,key("Станции",()->open(new Page("stations","Станции"))));
            addView(rail(row));
            if(!wave.isEmpty()) {
                gap(this,8);
                addView(key("Без автоподбора",()->send(API,json("action","stopWave"),
                    r->{notice("Треки остались в очереди");a.refreshRemote(null);})));
            }
        }
        @Override protected void onDraw(Canvas canvas) {
            super.onDraw(canvas);
            canvas.save();
            canvas.translate(getWidth()*.29f,0);
            canvas.scale(getWidth()*.91f/900,getHeight()/252f);
            paint.setStyle(Paint.Style.STROKE);
            paint.setStrokeWidth(1.35f);
            paint.setShader(new LinearGradient(0,0,900,0,new int[]{0x0065c6ca,0x8062ead4,0xffffdc79,0xffff8758},
                new float[]{0,.35f,.63f,1},Shader.TileMode.CLAMP));
            for(int i=0;i<=30;i++) {
                float f=i/30f;
                path.reset();
                path.moveTo(0,126);
                path.cubicTo(130,60+165*f,190,250-320*f,304,120);
                path.cubicTo(418,-10+320*f,490,20+325*f,600,112);
                path.cubicTo(710,204-325*f,740,-70+360*f,900,133);
                canvas.drawPath(path,paint);
            }
            canvas.restore();
        }
    }
}
