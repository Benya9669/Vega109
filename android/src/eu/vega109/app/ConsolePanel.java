package eu.vega109.app;

import android.app.AlertDialog;
import android.content.Intent;
import android.text.InputType;
import android.view.View;
import android.widget.*;
import org.json.JSONArray;
import org.json.JSONObject;
import java.util.ArrayList;
import java.util.List;

import static eu.vega109.app.MainActivity.*;

/** Native editors. Keep the form intact on network or validation errors. */
final class ConsolePanel {
    private final MainActivity a;
    private LinearLayout box;
    private AlertDialog dialog;
    private boolean busy;

    private final LinearLayout host;

    ConsolePanel(MainActivity activity) { this(activity,null); }
    ConsolePanel(MainActivity activity,LinearLayout host) { a=activity; this.host=host; }

    private void begin(String title) {
        if(host!=null) {
            box=host;
            return;
        }
        box=a.column();
        info="Плеер".equals(title);
        box.setBackground(RemoteChrome.round(a,info?PANEL:0xff1c2124,info?14:4,info?0xff444d52:0xff697276));
        int pad=a.dp(info?12:21);
        box.setPadding(pad,pad,pad,pad);
        Button close=RemoteChrome.small(a,a.button("Закрыть",()->dialog.dismiss()));
        TextView heading=a.text(title,info?20:21.6f,true);
        heading.setLetterSpacing(-.04f);
        LinearLayout header=a.row();
        header.addView(heading,new LinearLayout.LayoutParams(0,-2,1));
        if(info) {
            close.setText("×");
            close.setContentDescription("Закрыть");
            close.setTextSize(20);
            close.setPadding(0,0,0,0);
            header.addView(close,a.dp(40),a.dp(40));
            header.setPadding(0,0,0,a.dp(8));
            fixedHeader=header;
        } else {
            header.addView(close);
            box.addView(header);
        }
    }

    private LinearLayout fixedHeader;
    private boolean info;
    private void show() {
        if(host!=null) return;
        ScrollView scroll=new ScrollView(a);
        scroll.addView(box);
        View content=scroll;
        if(fixedHeader!=null) {
            LinearLayout panel=a.column();
            panel.setBackground(box.getBackground());
            box.setBackground(null);
            box.setPadding(0,0,0,0);
            panel.setPadding(a.dp(12),a.dp(8),a.dp(12),a.dp(12));
            panel.addView(fixedHeader);
            panel.addView(scroll);
            content=panel;
        }
        dialog=new AlertDialog.Builder(a).setView(content).create();
        dialog.getWindow().setBackgroundDrawable(new android.graphics.drawable.ColorDrawable(0));
        dialog.show();
        int width=Math.min(a.dp(info?440:480),a.getResources().getDisplayMetrics().widthPixels-a.dp(info?22:38));
        dialog.getWindow().setLayout(width,-2);
    }

    private boolean finishEditor() {
        if(host!=null) {
            if(!host.isAttachedToWindow()) return false;
            Toast.makeText(a,"Сохранено",Toast.LENGTH_SHORT).show();
            return true;
        }
        if(!dialog.isShowing()) return false;
        dialog.dismiss();
        return true;
    }

    private void note(String label) {
        if (label.isEmpty()) return;
        TextView t=a.text(label,info?16:11.2f,false);
        t.setTextColor(info?METAL:MUTED);
        t.setLineSpacing(a.dp(info?5:3),1);
        t.setPadding(0,a.dp(info?20:4),0,0);
        box.addView(t);
    }

    private void section(String title) {
        TextView text=a.text(title,16,true);
        text.setPadding(0,a.dp(20),0,a.dp(15));
        box.addView(text);
    }

    private void label(String title) {
        TextView text=a.text(title,12.8f,false);
        text.setTextColor(MUTED);
        text.setPadding(0,box.getChildCount()>1?a.dp(12):0,0,a.dp(10));
        box.addView(text);
    }

    private Button key(String title,Runnable run) {
        Button b=RemoteChrome.small(a,a.button(title,run));
        LinearLayout.LayoutParams lp=new LinearLayout.LayoutParams(-1,-2);
        lp.topMargin=a.dp(10);
        box.addView(b,lp);
        return b;
    }

    private void disclose(String title,LinearLayout content) {
        Button b=key("▶  "+title,()->{});
        b.setTypeface(a.regular);
        b.setTextSize(16);
        b.setPadding(0,0,0,0);
        b.setGravity(android.view.Gravity.START|android.view.Gravity.CENTER_VERTICAL);
        b.setBackgroundColor(0);
        b.setOnClickListener(v->{
            boolean open=content.getVisibility()!=View.VISIBLE;
            content.setVisibility(open?View.VISIBLE:View.GONE);
            b.setText((open?"▼  ":"▶  ")+title);
        });
    }

    private EditText field(String label,String initial) {
        label(label);
        EditText e=a.field("");
        e.setContentDescription(label);
        e.setTextSize(12.8f);
        e.setSingleLine(true);
        e.setText(initial);
        box.addView(e);
        return e;
    }

    private CheckBox option(String label, boolean checked) {
        CheckBox b=new CheckBox(a);
        b.setText(label);
        b.setChecked(checked);
        b.setTextColor(METAL);
        RemoteChrome.check(a,b);
        box.addView(b);
        return b;
    }

    private Spinner choice(String label,String[] names,int index) {
        label(label);
        Spinner s=new Spinner(a);
        s.setAdapter(RemoteChrome.options(a,names));
        s.setSelection(Math.max(0,index));
        RemoteChrome.styleSpinner(a,s);
        box.addView(s,new LinearLayout.LayoutParams(-1,a.dp(46)));
        return s;
    }

    private void send(String path,JSONObject body,Runnable done) {
        if (busy) return;
        busy=true;
        a.post(path,body,result->{
            busy=false;
            if(!finishEditor()) return;
            a.refreshRemote(done);
        },message->{ busy=false; a.notifyError(message); });
    }

    void library() {
        begin("Медиатека");
        if(a.state().has("yandex") && a.moduleEnabled("yandex"))
            key("Яндекс Музыка",()->{dialog.dismiss(); a.openYandex();});
        String[] icons={"queue","cloud","folder","folder","cloud"};
        String[] choices={"Текущая очередь","Nextcloud Music","SMB / NAS","USB-накопитель","WebDAV"};
        for(int i=0;i<choices.length;i++) {
            if(i==1 && !a.moduleEnabled("nextcloud")) continue;
            if(i==3 && !a.moduleEnabled("usb")) continue;
            if(i==4 && !a.moduleEnabled("webdav")) continue;
            if(i==2 && !a.moduleEnabled("smb")) continue;
            if(i==3 && !a.state().has("usb")) continue;
            if(i==4 && !object(a.state(),"webdav").optBoolean("configured")) continue;
            int choice=i;
            Button b=key(choices[i],()->{
                dialog.dismiss();
                if(choice==0) a.command("/api/source/mode",json("mode","nextcloud"));
                else a.libraryPage(choice);
            });
            b.setCompoundDrawables(RemoteChrome.drawable(a,icons[i],21,BLUE),null,
                    RemoteChrome.drawable(a,"chevron",17,MUTED),null);
            b.setCompoundDrawablePadding(a.dp(12));
            b.setMinHeight(a.dp(54));
            b.setGravity(android.view.Gravity.START|android.view.Gravity.CENTER_VERTICAL);
        }
        show();
    }

    private void airTab(int index, Button[] tabs, LinearLayout[] pages) {
        String[] icons={"radio","inputs","clock","podcast"};
        for (int i=0;i<tabs.length;i++) {
            boolean active=i==index;
            pages[i].setVisibility(active?View.VISIBLE:View.GONE);
            tabs[i].setSelected(active);
            tabs[i].setTextColor(active?BLUE:MUTED);
            tabs[i].setBackground(RemoteChrome.round(a,active?0xff244740:0,5,0));
            tabs[i].setCompoundDrawables(null,RemoteChrome.drawable(a,icons[i],20,active?BLUE:MUTED),null,null);
        }
    }

    private void stationDirectory() {
        LinearLayout shell=box, form=a.column(), results=a.column();
        form.setVisibility(View.GONE);
        disclose("Каталог Radio Browser", form);
        shell.addView(form);
        box=form;
        note("При поиске Vega отправит запрос в Radio Browser. Воспроизведение продолжится.");
        Spinner field=choice("Искать по",new String[]{"Названию","Жанру"},0);
        EditText query=field("Название или жанр","");
        query.setHint("Например, jazz");
        query.setFilters(new android.text.InputFilter[]{new android.text.InputFilter.LengthFilter(64)});
        Button find=key("Найти",()->{});
        find.setOnClickListener(v->{
            results.removeAllViews();
            results.addView(a.text("Ищем станции…",14,false));
            find.setEnabled(false);
            JSONObject body=json("action","find_station","field",field.getSelectedItemPosition()==0?"name":"tag",
                    "query",query.getText().toString().trim());
            a.post("/api/music",body,response->{
                find.setEnabled(true);
                results.removeAllViews();
                JSONArray entries=response.optJSONArray("items");
                if(entries==null || entries.length()==0) {
                    results.addView(a.text("Нет подходящих прямых потоков",14,false));
                    return;
                }
                for(int i=0;i<entries.length();i++) {
                    JSONObject station=entries.optJSONObject(i);
                    if(station==null) continue;
                    LinearLayout row=a.row();
                    row.setPadding(0,a.dp(8),0,a.dp(8));
                    row.addView(a.text(station.optString("name")+"\n"+station.optString("details"),13,false),
                            new LinearLayout.LayoutParams(0,-2,1));
                    boolean saved=station.optBoolean("saved");
                    Button add=RemoteChrome.small(a,a.button(saved?"Сохранено":"Сохранить",()->
                            musicPost(json("action","save_station","id",station.optString("id")),false)));
                    add.setEnabled(!saved);
                    row.addView(add);
                    results.addView(row);
                }
            },message->{
                find.setEnabled(true);
                results.removeAllViews();
                results.addView(a.text(message,14,false));
            });
        });
        form.addView(results);
        box=shell;
    }

    void manage(String page) {
        boolean updates="Обновления".equals(page);
        a.get(updates?"/api/update":"/api/modules",data->{
            begin(page);
            if(updates) updates(data);
            else if("Модули".equals(page)) modules(data);
            else system(data);
            show();
        },a::notifyError);
    }

    private void confirm(String text,String path,JSONObject request) {
        new AlertDialog.Builder(a).setMessage(text).setNegativeButton("Отмена",null)
            .setPositiveButton("Применить",(d,n)->a.post(path,request,r->{
                if(dialog!=null) dialog.dismiss();
                Toast.makeText(a,path.equals("/api/update")?"Проверяйте статус в разделе «Обновления»":"Команда принята",Toast.LENGTH_LONG).show();
            },a::notifyError)).show();
    }

    private void pollInstall(TextView status) {
        status.postDelayed(()->{
            if(!status.isAttachedToWindow()) return;
            a.get("/api/modules",data->{
                if(!status.isAttachedToWindow()) return;
                JSONObject job=object(data,"job");
                if(job.optBoolean("busy")) {
                    status.setText(job.optString("message"));
                    pollInstall(status);
                } else {
                    dialog.dismiss();
                    begin("Модули");
                    modules(data);
                    show();
                }
            },message->{
                if(!status.isAttachedToWindow()) return;
                status.setText("Ждём подключения к Vega…");
                pollInstall(status);
            });
        },3000);
    }

    private void installPlan(String id,String title) {
        AlertDialog owner=dialog;
        a.post("/api/modules",json("action","plan","module",id),plan->{
            if(!owner.isShowing() || a.isFinishing()) return;
            owner.dismiss();
            begin(title);
            note(plan.optString("note"));
            section("Пакеты APT");
            JSONArray packages=plan.optJSONArray("packages");
            if(packages!=null) for(int i=0;i<packages.length();i++) note("• "+packages.optString(i));
            note("APT добавит также необходимые зависимости. Потребуется интернет. Остановите музыку. После установки Vega перезапустится.");
            EditText password=field("Пароль Vega","");
            password.setInputType(InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_VARIATION_PASSWORD);
            password.setSaveEnabled(false);
            Button install=key("Установить и включить",()->{});
            install.setOnClickListener(v->{
                if(password.length()==0) { password.setError("Введите пароль Vega"); return; }
                install.setEnabled(false);
                JSONObject request=json("action","install","module",id,"ticket",plan.optString("ticket"),
                        "password",password.getText().toString());
                password.setText("");
                a.post("/api/modules",request,r->{
                    if(!install.isAttachedToWindow()) return;
                    dialog.dismiss();
                    manage("Модули");
                },error->{ install.setEnabled(true); a.notifyError(error); });
            });
            key("Отмена",()->{ dialog.dismiss(); manage("Модули"); });
            show();
        },a::notifyError);
    }

    private void modules(JSONObject data) {
        JSONObject job=object(data,"job");
        boolean busy=job.optBoolean("busy");
        if(job.has("message")) {
            TextView status=a.text(job.optString("message"),14,true);
            status.setTextColor(BLUE);
            status.setPadding(0,a.dp(12),0,a.dp(12));
            box.addView(status);
            if(busy) pollInstall(status);
        }
        boolean managed=data.optBoolean("managed");
        note(managed?"Остановите воспроизведение перед применением. Vega перезапустится. Настройки и очередь сохранятся.":"Для управления выполните полную установку RC18 на плате.");
        JSONArray list=data.optJSONArray("items");
        if(list==null) return;
        JSONObject changes=json();
        String last="";
        for(int i=0;i<list.length();i++) {
            JSONObject item=list.optJSONObject(i);
            if(item==null) continue;
            String id=item.optString("id"), reason=item.optString("reason");
            boolean enabled=item.optBoolean("enabled"), installed=item.optBoolean("installed");
            String group=item.optString("group","Источники");
            if(!last.equals(group)) { section(group); last=group; }
            String status=item.optBoolean("pending")?"Недоступен":!installed?"Не установлен":enabled?"Включён":"Выключен";
            LinearLayout row=a.row(), caption=a.column();
            row.setGravity(android.view.Gravity.CENTER_VERTICAL);
            row.setPadding(0,a.dp(12),0,a.dp(12));
            caption.addView(a.text(item.optString("title"),16,true));
            String saved=status+(reason.isEmpty()?"":" · "+reason);
            TextView detail=a.text(saved,14,false);
            detail.setTextColor(MUTED);
            caption.addView(detail);
            row.addView(caption,new LinearLayout.LayoutParams(0,-2,1));
            if(item.optBoolean("installable")) {
                Button add=RemoteChrome.small(a,a.button("Установить",()->{
                    if(changes.length()!=0) { a.notifyError("Сначала примените или отмените изменения переключателей"); return; }
                    installPlan(id,item.optString("title"));
                }));
                add.setContentDescription("Установить "+item.optString("title"));
                add.setEnabled(!busy);
                row.addView(add,-2,a.dp(42));
                box.addView(row);
                continue;
            }
            Switch toggle=new Switch(a);
            toggle.setContentDescription(item.optString("title"));
            toggle.setChecked(enabled);
            toggle.setEnabled(!busy && managed && installed && !item.optBoolean("locked"));
            row.addView(toggle);
            row.setOnClickListener(v->{ if(toggle.isEnabled()) toggle.toggle(); });
            box.addView(row);
            toggle.setOnCheckedChangeListener((v,on)->{
                detail.setText(on==enabled?saved:on?"Включится после применения":"Выключится после применения");
                if(on==enabled) changes.remove(id);
                else try { changes.put(id,on); } catch(org.json.JSONException e) { a.notifyError("Проверьте модуль"); }
            });
        }
        if(managed && !busy) key("Применить и перезапустить",()->{
            if(changes.length()==0) { a.notifyError("Выберите изменения"); return; }
            confirm("Сохранить выбор и перезапустить Vega?","/api/modules",
                    json("action","modules","changes",changes,"previous",data.optJSONArray("disabled")));
        });
    }

    private void watchUpdate(TextView hint,String stage) {
        hint.postDelayed(()->{
            if(!hint.isAttachedToWindow() || a.isFinishing()) return;
            a.get("/api/update",r->{
                if(!hint.isAttachedToWindow()) return;
                JSONObject job=r.optJSONObject("job");
                if(job!=null && stage.equals(job.optString("stage"))) {
                    hint.setText("Проверяем статус каждые 4 секунды");
                    watchUpdate(hint,stage);
                } else {
                    if(dialog!=null) dialog.dismiss();
                    manage("Обновления");
                }
            },error->{
                if(!hint.isAttachedToWindow()) return;
                hint.setText("Ожидаем подключения к Vega…");
                watchUpdate(hint,stage);
            });
        },4000);
    }

    private void updates(JSONObject data) {
        section("Проигрыватель");
        note("Установлена Vega "+data.optString("current"));
        if(data.optBoolean("system")) note("Обновляются сервер, Web и системные службы Vega. Остановите музыку перед установкой.");
        JSONObject job=data.optJSONObject("job");
        if(job!=null) {
            String[] stages={"pending","download","verify","trial","installed","failed","rollback","packages","rollback-running"};
            String[] names={"В очереди","Загрузка","Проверка подписи","Проверка запуска","Установлено","Ошибка обновления","Возврат к предыдущей версии","Проверка зависимостей","Восстановление файлов"};
            for(int i=0;i<stages.length;i++) if(stages[i].equals(job.optString("stage"))) {
                note(names[i]+" "+job.optString("target"));
                if(job.optBoolean("system") && (i<4 || i>=7)) {
                    android.widget.ProgressBar bar=new android.widget.ProgressBar(a,null,android.R.attr.progressBarStyleHorizontal);
                    bar.setIndeterminate(true);
                    box.addView(bar);
                    TextView hint=a.text("Проверяем статус каждые 4 секунды",13,false);
                    box.addView(hint);
                    watchUpdate(hint,job.optString("stage"));
                }
            }
        }
        if(!data.optBoolean("trusted")) note("Для установки нужен доверенный ключ на плате.");
        CheckBox rc=option("Включая тестовые версии RC",false);
        key("Проверить на GitHub",()->a.post("/api/update",json("action","check","testing",rc.isChecked()),r->{
            String latest=r.optString("latest","");
            if(latest.isEmpty() || !r.optBoolean("trusted"))
                Toast.makeText(a,latest.isEmpty()?"Новых подписанных версий нет":"Доступна Vega "+latest,Toast.LENGTH_LONG).show();
            else if(r.optBoolean("system")) {
                EditText password=a.field("Пароль Vega");
                password.setInputType(InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_VARIATION_PASSWORD);
                password.setSaveEnabled(false);
                new AlertDialog.Builder(a).setTitle("Обновить Vega до "+latest+"?")
                    .setMessage("Плата проверит подпись, обновит компоненты Vega и перезапустит службы.")
                    .setView(password).setNegativeButton("Отмена",null)
                    .setPositiveButton("Установить",(d,k)->{
                        JSONObject req=json("action","system","version",latest,"password",password.getText().toString());
                        password.setText("");
                        a.post("/api/update",req,reply->{dialog.dismiss();manage("Обновления");},a::notifyError);
                    }).show();
            }
            else confirm("Установить Vega "+latest+" и перезапустить службу?","/api/update",json("action","install","version",latest));
        },a::notifyError));
        if(data.optBoolean("local")) key("Установить локальный пакет",()->confirm("Проверить подпись и обновить Vega?","/api/update",json()));
        key("Обновить статус",()->{ if(dialog!=null) dialog.dismiss(); manage("Обновления"); });
        JSONArray history=data.optJSONArray("history");
        if(history!=null && history.length()>0) {
            section("История обновлений");
            for(int i=0;i<history.length();i++) {
                JSONObject row=history.optJSONObject(i);
                if(row!=null) note(row.optString("previous")+" → "+row.optString("target")+" · "+
                    java.text.DateFormat.getDateTimeInstance().format(new java.util.Date(row.optLong("time")*1000)));
            }
        }
        String previous=data.optString("rollback","");
        if(!previous.isEmpty()) key("Вернуть "+previous,()->{
            EditText password=a.field("Пароль Vega для отката");
            password.setInputType(InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_VARIATION_PASSWORD);
            password.setSaveEnabled(false);
            new AlertDialog.Builder(a).setTitle("Вернуть "+previous+" и перезапустить Vega?")
                .setView(password).setNegativeButton("Отмена",null).setPositiveButton("Вернуть",(d,k)->{
                    JSONObject req=json("action","rollback","version",previous,"password",password.getText().toString());
                    password.setText("");
                    a.post("/api/update",req,r->{dialog.dismiss();manage("Обновления");},a::notifyError);
                }).show();
        });
        AppUpdate android=new AppUpdate(a);
        section("Android");
        note("Пульт "+android.version()+" · "+a.getPackageName());
        key("Проверить обновления пульта",()->android.check(rc.isChecked()));
        if(data.optBoolean("android")) key("Обновить пульт с Vega",()->android.check(rc.isChecked(),true));
    }

    private void system(JSONObject data) {
        note("Копия настроек звука включает эквалайзер и профили ЦАП. Пароли, очередь и текущая громкость в неё не входят.");
        key("Скачать настройки звука",()->a.get("/api/preferences",r->a.saveJson("vega-audio.json",r.toString()),a::notifyError));
        if(!data.optBoolean("managed")) return;
        key("Восстановить из JSON",a::chooseAudioSettings);
        key("Перезапустить Vega",()->confirm("Перезапустить службу Vega?","/api/modules",json("action","restart")));
        if(!data.optBoolean("power")) return;
        EditText password=field("Пароль Vega","");
        password.setInputType(InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_VARIATION_PASSWORD);
        key("Перезагрузить плату",()->confirm("Перезагрузить плату?","/api/modules",json("action","reboot","password",password.getText().toString())));
        key("Выключить плату",()->confirm("Выключить плату?","/api/modules",json("action","poweroff","password",password.getText().toString())));
    }

    void music() {
        JSONObject m=object(a.state(),"music");
        if (!m.has("available")) { a.notifyError("Обновите сервер Vega до 0.6.0 или новее"); return; }
        begin("Эфир");
        JSONObject available=object(m,"available");
        if (!m.optString("active").isEmpty())
            key("Остановить · "+m.optString("label"),()->musicPost(json("action","stop"),false));
        note(m.optString("error"));
        LinearLayout shell=box, rail=a.row();
        rail.setPadding(a.dp(4),a.dp(4),a.dp(4),a.dp(4));
        rail.setBackground(RemoteChrome.round(a,0xff101416,8,0xff40494d));
        LinearLayout.LayoutParams railSize=new LinearLayout.LayoutParams(-1,-2);
        railSize.topMargin=a.dp(16);
        shell.addView(rail,railSize);
        Button[] tabs=new Button[m.has("podcasts")?4:3];
        LinearLayout[] pages={a.column(),a.column(),a.column(),a.column()};
        PodcastsPanel podcasts=new PodcastsPanel(a,pages[3],()->{
            if(host==null && dialog!=null) dialog.dismiss();
            a.goPlayer();
            a.refreshRemote(null);
        });
        String[] labels={"Радио","Входы","Будильник","Подкасты"};
        for(int i=0;i<tabs.length;i++) {
            int index=i;
            Button b=a.button(labels[i],()->{
                airTab(index,tabs,pages);
                if(index==3) podcasts.open();
            });
            b.setTextSize(tabs.length==4 && a.getResources().getConfiguration().screenWidthDp<400?10:12);
            b.setPadding(0,a.dp(9),0,a.dp(9));
            b.setCompoundDrawablePadding(a.dp(5));
            b.setMinimumWidth(0);
            if(i==1 && !a.moduleEnabled("airplay") && !a.moduleEnabled("dlna") && !a.moduleEnabled("spotify"))
                b.setVisibility(View.GONE);
            if(i==0 && !a.moduleEnabled("radio")) b.setVisibility(View.GONE);
            tabs[i]=b;
            rail.addView(b,new LinearLayout.LayoutParams(0,-2,1));
            shell.addView(pages[i]);
        }
        box=pages[0];
        section("Интернет-радио");
        if(m.optBoolean("directory")) stationDirectory();
        JSONArray stations=m.optJSONArray("stations");
        for (int i=0; stations!=null && i<stations.length(); i++) {
            JSONObject station=stations.optJSONObject(i);
            String id=station.optString("id"), name=station.optString("name");
            LinearLayout row=a.row();
            Button start=a.button(name,()->musicPost(json("action","start","kind","radio","id",id),true));
            start.setCompoundDrawables(RemoteChrome.drawable(a,"play",16,BLUE),null,null,null);
            start.setCompoundDrawablePadding(a.dp(8));
            start.setEnabled(available.optBoolean("radio"));
            row.addView(start,new LinearLayout.LayoutParams(0,-2,1));
            Button remove=a.button("Убрать",()->new AlertDialog.Builder(a).setMessage("Убрать "+name+"?")
                    .setPositiveButton("Убрать",(d,n)->musicPost(json("action","remove","id",id),false))
                    .setNegativeButton("Отмена",null).show());
            remove.setEnabled(!id.equals(m.optString("station_id")));
            row.addView(new View(a),a.dp(8),1);
            row.addView(RemoteChrome.small(a,remove));
            row.setPadding(0,0,0,a.dp(2));
            box.addView(row);
        }
        LinearLayout stationForm=a.column();
        boolean empty=stations==null || stations.length()==0;
        if (empty) note("Сохраните станцию для быстрого запуска.");
        stationForm.setVisibility(empty?View.VISIBLE:View.GONE);
        disclose("Добавить станцию",stationForm);
        box.addView(stationForm);
        EditText name=a.field("Название"), url=a.field("Прямая ссылка · MP3, AAC или Ogg");
        url.setInputType(InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_VARIATION_URI);
        stationForm.addView(name);
        stationForm.addView(url);
        stationForm.addView(a.button("Сохранить станцию",()->musicPost(json("action","add",
                "name",name.getText().toString(),"url",url.getText().toString()),false)));
        box=pages[1];
        section("Сетевые входы");
        note("Выберите один вход. Очередь встанет на паузу. Приёмник доступен устройствам домашней сети до отключения.");
        for (String[] row:new String[][]{{"airplay","AirPlay","shairport-sync"},{"dlna","DLNA","gmediarender"},
                {"spotify","Spotify Connect","librespot"}}) {
            if (!a.moduleEnabled(row[0])) continue;
            boolean ok=available.optBoolean(row[0]);
            key(row[1]+(ok?"":" · нет "+row[2]),()->musicPost(json("action","start","kind",row[0]),true))
                .setEnabled(ok);
        }
        box=pages[2];
        section("Будильник и история");
        EditText alarm=field("Ежедневно по времени платы · "+m.optString("timezone"),m.optString("alarm"));
        alarm.setHint("ЧЧ:ММ");
        alarm.setInputType(InputType.TYPE_CLASS_DATETIME|InputType.TYPE_DATETIME_VARIATION_TIME);
        note("Включить текущий трек с сохранённой громкостью, если выход свободен. Пустое время отключает будильник.");
        key("Очистить время",()->alarm.setText("")).getLayoutParams().width=-2;
        CheckBox send=option("Отправлять прослушивания в Nextcloud",m.optBoolean("scrobble"));
        note(m.optString("alarm_status"));
        note(m.optString("scrobble_status"));
        Button apply=a.button("Применить",()->send("/api/music",json("action","settings","alarm",alarm.getText().toString().trim(),
                "scrobble",send.isChecked()),null));
        a.style(apply,true);
        box.addView(apply,-2,-2);
        box=shell;
        String active=m.optString("active");
        int initial=active.isEmpty()||active.equals("radio")?0:1;
        if(tabs[initial].getVisibility()==View.GONE) initial=tabs[1].getVisibility()==View.VISIBLE?1:2;
        airTab(initial,tabs,pages);
        show();
    }

    private void musicPost(JSONObject body,boolean playback) {
        send("/api/music",body,playback?a::goPlayer:this::music);
    }

    private void sourceLevels(JSONObject levels) {
        if(levels==null) return;
        LinearLayout outer=box, panel=a.column();
        panel.setVisibility(View.GONE);
        disclose("Уровни источников",panel);
        outer.addView(panel);
        box=panel;
        note("Процент от общей громкости. При громкости 40% и уровне 75% выход составит 30%. Ноль отключает звук источника.");
        String[] sources={"nextcloud","smb","usb","bluetooth","radio","airplay","dlna","spotify","podcast","webdav","yandex"};
        String[] names={"Nextcloud","SMB","USB","Bluetooth","Интернет-радио","AirPlay","DLNA","Spotify Connect","Подкасты","WebDAV","Яндекс Музыка"};
        EditText[] fields=new EditText[levels.has("yandex")?sources.length:levels.has("webdav")?10:levels.has("podcast")?9:8];
        for(int i=0;i<fields.length;i++) {
            if (!a.moduleEnabled(sources[i])) continue;
            fields[i]=field(names[i]+" · %",String.valueOf(levels.optInt(sources[i],100)));
            fields[i].setInputType(InputType.TYPE_CLASS_NUMBER);
        }
        key("Применить уровни",()->{
            JSONObject values=new JSONObject();
            for(int i=0;i<fields.length;i++) {
                try {
                    if(fields[i]==null) continue;
                    int value=Integer.parseInt(fields[i].getText().toString());
                    if(value<0 || value>100) throw new NumberFormatException();
                    values.put(sources[i],value);
                } catch(NumberFormatException | org.json.JSONException ex) {
                    fields[i].setError("От 0 до 100%");
                    fields[i].requestFocus();
                    return;
                }
            }
            send("/api/output/hifi",json("action","levels","levels",values),null);
        });
        box=outer;
    }

    void hifi() {
        JSONObject out=object(a.state(),"output"), h=object(out,"hifi");
        if (!h.has("bands")) { a.notifyError("Обновите сервер Vega до 0.5.0 или новее"); return; }
        begin("Hi-Fi");
        List<String> modes=java.util.Arrays.asList("graphic","parametric","direct");
        Spinner mode=choice("Обработка",new String[]{"8 полос","Параметрический","Прямой"},modes.indexOf(h.optString("mode")));
        EditText balance=field("Баланс · −100 Л / +100 П",h.optString("balance","0"));
        balance.setInputType(InputType.TYPE_CLASS_NUMBER|InputType.TYPE_NUMBER_FLAG_SIGNED);
        CheckBox loud=option(h.has("crossfeed")?"Тонкомпенсация · уменьшается от 20 до 80% громкости":
                "Тонкомпенсация для тихого прослушивания",h.optBoolean("loudness"));
        CheckBox crossfeed=h.has("crossfeed")?option("Crossfeed для наушников · только в параметрическом режиме",h.optBoolean("crossfeed")):null;
        CheckBox rate=option("Частота по файлу · приоритет над ручной частотой",h.optBoolean("match_rate"));
        CheckBox gap=option("Предзагрузка · непрерывное воспроизведение",h.optBoolean("gapless"));
        note("В прямом режиме отключены EQ, баланс, тонкомпенсация и ReplayGain. Громкость и mute сохраняются. Побитовое совпадение не проверено.");
        LinearLayout bandsForm=a.column();
        bandsForm.setVisibility(View.GONE);
        disclose("Параметрические полосы",bandsForm);
        box.addView(bandsForm);
        EditText[][] editors=new EditText[h.optJSONArray("bands").length()][3];
        JSONArray types=h.optJSONArray("filter_types");
        Spinner[] selectors=new Spinner[types==null?0:editors.length];
        for (int i=0;i<editors.length;i++) {
            if(types!=null) {
                LinearLayout header=a.row();
                header.setPadding(0,a.dp(14),0,0);
                header.addView(a.text("Полоса "+(i+1),12,false),new LinearLayout.LayoutParams(0,-2,1));
                Spinner filter=new Spinner(a);
                filter.setContentDescription("Полоса "+(i+1)+", тип фильтра");
                filter.setAdapter(RemoteChrome.options(a,new String[]{"Пик · PK","Полка НЧ · LS","Полка ВЧ · HS"}));
                RemoteChrome.styleSpinner(a,filter);
                filter.setSelection(PeqPlot.index(types.optString(i)));
                selectors[i]=filter;
                header.addView(filter,new LinearLayout.LayoutParams(0,a.dp(46),2));
                bandsForm.addView(header);
            }
            LinearLayout row=a.row();
            JSONArray values=h.optJSONArray("bands").optJSONArray(i);
            for (int j=0;j<3;j++) {
                String hint=new String[]{"Гц","Q","дБ"}[j];
                EditText e=a.field(hint);
                e.setContentDescription("Полоса "+(i+1)+" "+hint);
                e.setInputType(InputType.TYPE_CLASS_NUMBER|InputType.TYPE_NUMBER_FLAG_DECIMAL|InputType.TYPE_NUMBER_FLAG_SIGNED);
                e.setText(values==null?"0":values.optString(j));
                editors[i][j]=e;
                LinearLayout column=a.column();
                TextView caption=a.text(new String[]{"Частота, Гц","Q","Усиление, дБ"}[j],12,false);
                caption.setTextColor(MUTED);
                caption.setPadding(0,a.dp(8),0,a.dp(6));
                column.addView(caption);
                column.addView(e,-1,a.dp(46));
                LinearLayout.LayoutParams size=new LinearLayout.LayoutParams(0,-2,1);
                if(j>0) size.leftMargin=a.dp(8);
                row.addView(column,size);
            }
            bandsForm.addView(row);
        }
        bandsForm.addView(new View(a),-1,a.dp(10));
        if(editors.length==10) new PeqPlot(a,bandsForm,editors,mode,selectors);
        key("Применить Hi-Fi",()->{
            try {
                JSONArray bands=PeqPlot.values(editors);
                JSONObject options=json("mode",modes.get(mode.getSelectedItemPosition()),"bands",bands,
                    "balance",Integer.parseInt(balance.getText().toString()),"match_rate",rate.isChecked(),
                    "gapless",gap.isChecked(),"loudness",loud.isChecked());
                if(crossfeed!=null) {
                    try { options.put("crossfeed",crossfeed.isChecked()); }
                    catch(org.json.JSONException error) { a.notifyError("Проверьте параметры"); return; }
                }
                PeqPlot.addTypes(options,selectors);
                send("/api/output/hifi",json("action","apply","options",options),null);
            } catch (NumberFormatException ex) { a.notifyError("Проверьте баланс и значения полос"); }
        });
        String uid=object(out,"active").optString("uid");
        sourceLevels(out.optJSONObject("source_levels"));
        if(out.has("profiles")) {
            label("Сравнение профилей ЦАПа");
            for(String slot:new String[]{"A","B"}) {
                JSONObject saved=object(out,"profiles").optJSONObject(slot);
                String modeLabel=saved==null?"Свободно":"direct".equals(saved.optString("mode"))?"Прямой":
                        "parametric".equals(saved.optString("mode"))?"Параметрический":"8 полос";
                boolean matches=saved!=null && saved.optBoolean("matches");
                note(slot+" · "+modeLabel+(matches?" · совпадает":""));
                LinearLayout row=a.row();
                Runnable write=()->send("/api/output/hifi",json("action","save","uid",uid,"slot",slot),null);
                Button save=RemoteChrome.small(a,a.button("Сохранить "+slot,()->{
                    if(saved==null) write.run();
                    else new AlertDialog.Builder(a).setTitle("Заменить профиль "+slot+"?")
                            .setMessage("Сохранятся уже применённые настройки этого ЦАПа.")
                            .setNegativeButton("Отмена",null).setPositiveButton("Заменить",(d,i)->write.run()).show();
                }));
                save.setEnabled(!uid.isEmpty());
                row.addView(save,new LinearLayout.LayoutParams(0,-2,1));
                row.addView(new View(a),a.dp(8),1);
                Button load=RemoteChrome.small(a,a.button("Включить "+slot,()->send("/api/output/hifi",
                        json("action","restore","uid",uid,"slot",slot),null)));
                load.setEnabled(saved!=null && !matches);
                row.addView(load,new LinearLayout.LayoutParams(0,-2,1));
                box.addView(row);
            }
        } else {
            key("Сохранить текущий профиль ЦАП",()->send("/api/output/hifi",json("action","save","uid",uid),null))
                    .setEnabled(!uid.isEmpty());
            key("Загрузить профиль",()->send("/api/output/hifi",json("action","restore","uid",uid),null))
                    .setEnabled(out.optBoolean("profile"));
        }
        note("Профиль сохраняет уже применённые настройки. Предзагрузка работает при последовательном воспроизведении с выключенным ReplayGain или в прямом режиме.");
        show();
    }

    void bluetooth() {
        begin("Восстановление Bluetooth");
        JSONObject bt=object(a.state(),"bluetooth");
        JSONArray options=bt.optJSONArray("codec_options");
        if(options!=null) {
            List<String> codes=new ArrayList<>(),labels=new ArrayList<>();
            codes.add("auto"); labels.add("Авто");
            for(int i=0;i<options.length();i++) {
                String code=options.optString(i);
                codes.add(code); labels.add(DeviceScreen.codecName(code));
            }
            String current=bt.optString("codec_policy","auto");
            Spinner codec=choice("Кодек при подключении",labels.toArray(new String[0]),codes.indexOf(current));
            key("Применить кодек",()->{
                String selected=codes.get(codec.getSelectedItemPosition());
                if(current.equals(selected)) { Toast.makeText(a,"Этот режим уже выбран",Toast.LENGTH_SHORT).show(); return; }
                new AlertDialog.Builder(a).setTitle("Изменить кодек?")
                    .setMessage("WirePlumber перезапустится. Звук ненадолго прервётся.")
                    .setPositiveButton("Применить",(d,n)->send("/api/bluetooth/codec",json("codec",selected),null))
                    .setNegativeButton("Отмена",null).show();
            });
            note("В режиме «Авто» выбор делает источник. При ручном выборе остаётся резервный SBC. Может понадобиться переподключение.");
        }
        CheckBox recover=option("Восстанавливать BT при сбое входа или выхода",bt.optBoolean("auto_reconnect"));
        List<String> names=new ArrayList<>(), addresses=new ArrayList<>();
        names.add("Не подключать"); addresses.add("");
        JSONArray devices=bt.optJSONArray("devices");
        for(int i=0;devices!=null && i<devices.length();i++) {
            JSONObject device=devices.optJSONObject(i);
            if(!device.optBoolean("trusted")||!device.optBoolean("paired")) continue;
            addresses.add(device.optString("address"));
            names.add(value(device,"name",device.optString("address")));
        }
        Spinner startup=choice("Подключить при запуске",names.toArray(new String[0]),addresses.indexOf(bt.optString("startup")));
        key("Сохранить Bluetooth",()->send("/api/settings/playback",json("bt_recovery",recover.isChecked(),
            "bt_startup",addresses.get(startup.getSelectedItemPosition())),null)).getLayoutParams().width=-2;
        show();
    }

    void levels() {
        begin("Громкость и пресеты");
        EditText limit=field("Предел громкости, %",object(a.state(),"volume").optString("max","100"));
        limit.setInputType(InputType.TYPE_CLASS_NUMBER);
        key("Применить предел",()->{
            try { send("/api/settings/playback",json("max_volume",Integer.parseInt(limit.getText().toString())),null); }
            catch (NumberFormatException e) { limit.setError("От 1 до 100"); }
        }).getLayoutParams().width=-2;
        show();
    }

    void integrations() {
        JSONObject s=a.state();
        begin("Интеграции и обновление");
        List<Integer> hours=java.util.Arrays.asList(0,1,6,12,24);
        String endpoint="/api/settings/integrations";
        String scope=s.optString("controller_scope");
        note("Home Assistant · "+("read".equals(scope)?"чтение":"control".equals(scope)?"управление":"отключён"));
        RemoteChrome.Flow tokens=new RemoteChrome.Flow(a,8);
        box.addView(new View(a),-1,a.dp(16));
        box.addView(tokens);
        for(String[] pair:new String[][]{{"read","Ключ для чтения"},{"control","Ключ управления"},{"off","Отозвать"}})
            tokens.addView(RemoteChrome.small(a,a.button(pair[1],()->new AlertDialog.Builder(a).setMessage("Прежний ключ перестанет действовать.")
                .setNegativeButton("Отмена",null).setPositiveButton("Продолжить",(d,n)->{
                    if (busy) return;
                    busy=true;
                    a.post(endpoint,json("scope",pair[0]),response->{
                        busy=false;
                        if(!finishEditor()) return;
                        a.refreshRemote(null);
                        if (!response.optString("token").isEmpty()) {
                            TextView token=a.text(response.optString("token"),16,false);
                            token.setPadding(a.dp(20),a.dp(12),a.dp(20),a.dp(12));
                            token.setTextIsSelectable(true);
                            AlertDialog once=new AlertDialog.Builder(a).setTitle("Сохраните ключ сейчас")
                                .setView(token).setPositiveButton("Закрыть",null).create();
                            once.getWindow().addFlags(android.view.WindowManager.LayoutParams.FLAG_SECURE);
                            once.show();
                        }
                    },error->{busy=false; a.notifyError(error);});
                }).show())),-2,a.dp(34));
        LinearLayout schedule=a.row();
        schedule.setPadding(0,a.dp(13),0,0);
        schedule.addView(a.text("Обновление индекса в простое",16,false),new LinearLayout.LayoutParams(0,-2,1));
        Spinner interval=new Spinner(a);
        interval.setAdapter(RemoteChrome.options(a,new String[]{"Вручную","1 ч","6 ч","12 ч","24 ч"}));
        interval.setSelection(Math.max(0,hours.indexOf(s.optInt("index_hours"))));
        interval.setContentDescription("Обновление индекса в простое");
        schedule.addView(interval);
        box.addView(schedule);
        RemoteChrome.Flow updates=new RemoteChrome.Flow(a,5);
        box.addView(updates);
        updates.addView(RemoteChrome.small(a,a.button("Сохранить",()->send(endpoint,
                json("hours",hours.get(interval.getSelectedItemPosition())),null))),-2,a.dp(34));
        note("Буфер mpv · до "+object(s,"player").optInt("cache_seconds",60)+" с");
        show();
    }

    static String btStatus(JSONObject bt) {
        if(!bt.optBoolean("connected")) return "recovering".equals(bt.optString("health"))
                ?"Восстановление соединения…":"Нет подключения";
        JSONObject phone=object(bt,"connected_device");
        return (phone.isNull("rssi")?"":phone.optInt("rssi")+" дБм · ")+
            (bt.optBoolean("transport_active")?"A2DP активен":"Транспорт ожидает")+" · "+
            (bt.optBoolean("node_running")?"PipeWire работает":"Нет активного узла")+
            (bt.optBoolean("fault")?" · Проверьте маршрут звука":"");
    }

    private Button tool(String label,String icon,Runnable run) {
        Button b=RemoteChrome.small(a,a.button(label,run));
        b.setPadding(a.dp(5),a.dp(4),a.dp(5),a.dp(4));
        b.setMinHeight(a.dp(40));
        if(icon!=null) {
            b.setCompoundDrawablePadding(a.dp(3));
            b.setCompoundDrawables(null,RemoteChrome.drawable(a,icon,17,METAL),null,null);
        }
        return b;
    }

    private void option(LinearLayout row,Button b) {
        LinearLayout.LayoutParams lp=new LinearLayout.LayoutParams(0,-1,1);
        if(row.getChildCount()>0) lp.leftMargin=a.dp(6);
        row.addView(b,lp);
    }

    private void heading(String label) {
        TextView t=RemoteChrome.eyebrow(a,label);
        t.setTextColor(0xffb6c4c6);
        t.setPadding(0,a.dp(16),0,a.dp(9));
        box.addView(t);
    }

    private void drawFlow(LinearLayout path,JSONArray flow) {
        path.removeAllViews();
        for(int i=0;i<flow.length();i++) {
            JSONObject stage=flow.optJSONObject(i);
            String kind=value(stage,"icon","inputs");
            boolean change="change".equals(kind);
            if(!java.util.Arrays.asList("bt","library","usb","hifi","radio","diagnostic","eq").contains(kind))
                kind=change?"refresh":"inputs";
            LinearLayout row=a.row(),copy=a.column();
            row.setGravity(android.view.Gravity.TOP);
            FrameLayout rail=new FrameLayout(a);
            if(i+1<flow.length()) {
                View line=new View(a);
                line.setBackgroundColor(0xff365854);
                rail.addView(line,new FrameLayout.LayoutParams(a.dp(1),-1,android.view.Gravity.CENTER_HORIZONTAL));
                copy.setPadding(0,0,0,a.dp(13));
            }
            int orange=0xfff3c58b;
            ImageView glyph=new ImageView(a);
            glyph.setBackground(RemoteChrome.round(a,change?0xff392e22:0xff1c3130,15,0));
            glyph.setImageDrawable(RemoteChrome.drawable(a,kind,17,change?orange:BLUE));
            glyph.setScaleType(ImageView.ScaleType.CENTER);
            rail.addView(glyph,a.dp(30),a.dp(30));
            row.addView(rail,a.dp(30),-1);
            row.addView(new View(a),a.dp(11),1);
            String detail=value(stage,"detail",""),note=value(stage,"note","");
            TextView title=a.text(value(stage,"title","")+(change?"   "+detail:""),change?13:14,true);
            if(change) title.setTextColor(orange);
            copy.addView(title);
            if(!change && !detail.isEmpty()) {
                TextView text=a.text(detail,13,false);
                text.setTextColor(0xffced9db);
                text.setPadding(0,a.dp(3),0,0);
                copy.addView(text);
            }
            if(!note.isEmpty()) {
                TextView text=a.text(note,12,false);
                text.setTextColor(MUTED);
                text.setPadding(0,a.dp(4),0,0);
                copy.addView(text);
            }
            copy.setMinimumHeight(a.dp(30));
            copy.setGravity(android.view.Gravity.CENTER_VERTICAL);
            row.addView(copy,new LinearLayout.LayoutParams(0,-2,1));
            path.addView(row);
        }
    }

    private LinearLayout path;
    private String previousPath, previousTrack;

    void refreshDetails(JSONObject s) {
        if(dialog==null || !dialog.isShowing() || busy) return;
        String current=detailKey(s);
        if(!current.equals(previousTrack)) {
            box.removeAllViews();
            populateDetails(s);
        } else if(s.has("signal_flow") && !s.optString("signal_flow").equals(previousPath)) {
            drawFlow(path,s.optJSONArray("signal_flow"));
            previousPath=s.optString("signal_flow");
        }
    }

    private String detailKey(JSONObject s) {
        JSONObject bt=object(s,"bluetooth");
        return object(s,"source").optString("active")+"|"+object(s,"player").optString("track")
                +"|"+object(bt,"avrcp").optString("track")+"|"+object(s,"music").optString("label")
                +"|"+object(s,"output").isNull("active")+"|"+btStatus(bt)+"|"+s.optLong("sleep_until");
    }

    void details() {
        begin("Плеер");
        populateDetails(a.state());
        show();
        a.detailsPanel=this;
        dialog.setOnDismissListener(d->{ if(a.detailsPanel==this) a.detailsPanel=null; });
    }

    private void populateDetails(JSONObject s) {
        previousTrack=detailKey(s);
        previousPath=s.optString("signal_flow");
        JSONObject out=object(s,"output"),bt=object(s,"bluetooth"),device=object(bt,"connected_device"),music=object(s,"music");
        boolean bluetooth="bluetooth".equals(object(s,"source").optString("active"));
        boolean external=!value(music,"active","").isEmpty();
        JSONObject track=external?null:(bluetooth?object(bt,"avrcp"):object(s,"player")).optJSONObject("track");
        LinearLayout song=a.row(),text=a.column();
        FrameLayout art=new FrameLayout(a);
        View sleeve=new View(a);
        sleeve.setBackground(new PlayerScreen.RecordSleeve());
        ImageView image=new ImageView(a);
        image.setScaleType(ImageView.ScaleType.CENTER_CROP);
        art.addView(sleeve,-1,-1);
        art.addView(image,-1,-1);
        song.addView(art,a.dp(52),a.dp(52));
        String id=track==null?"":value(track,"cover_art","");
        if(!id.isEmpty()) a.cover("/api/cover/"+android.net.Uri.encode(id)+"?size=120",image,sleeve);
        String title=external?music.optString("label"):track!=null?value(track,"title",""):
                bluetooth?"Bluetooth":"Нет источника";
        TextView name=a.text(title,17,true);
        name.setSingleLine();
        name.setEllipsize(android.text.TextUtils.TruncateAt.END);
        text.addView(name);
        if(track!=null) {
            TextView artist=a.text(value(track,"artist",value(track,"album","")),14,false);
            artist.setTextColor(MUTED);
            artist.setSingleLine();
            artist.setEllipsize(android.text.TextUtils.TruncateAt.END);
            artist.setPadding(0,a.dp(3),0,0);
            text.addView(artist);
        }
        text.setPadding(a.dp(12),0,a.dp(8),0);
        song.addView(text,new LinearLayout.LayoutParams(0,-2,1));
        boolean library=track!=null && "nextcloud".equals(object(s,"source").optString("active"));
        if(library) {
            Button star=tool("",null,()->send("/api/collection/favorite",json("track",track),null));
            star.setContentDescription("Изменить избранное Vega");
            RemoteChrome.icon(a,star,"heart",17,METAL);
            song.addView(star,a.dp(40),a.dp(40));
        }
        box.addView(song);
        LinearLayout shortcuts=a.row();
        shortcuts.setPadding(0,a.dp(12),0,0);
        option(shortcuts,tool("Заставка","display",()->{dialog.dismiss(); a.showAmbient();}));
        if(library && s.optBoolean("lyrics") && !"yandex".equals(track.optString("source"))
                && !"podcast".equals(track.optString("source")))
            option(shortcuts,tool("Текст песни","queue",()->{dialog.dismiss(); new LyricsPanel(a,track);}));
        option(shortcuts,tool("Эфир","radio",()->{dialog.dismiss(); music();}));
        box.addView(shortcuts);
        heading("Путь сигнала");
        path=a.column();
        path.setBackground(RemoteChrome.round(a,0xff111618,10,0xff30393c));
        path.setPadding(a.dp(10),a.dp(10),a.dp(10),a.dp(10));
        JSONArray flow=s.optJSONArray("signal_flow");
        if(flow==null) {
            flow=new JSONArray();
            JSONArray old=s.optJSONArray("signal_details");
            if(old!=null) for(int i=0;i<old.length();i++) flow.put(json("title",old.optString(i)));
            flow.put(json("icon","usb","title",value(object(out,"active"),"description","Подключите USB-ЦАП")));
        }
        drawFlow(path,flow);
        box.addView(path);
        signalCheck(null,null);
        long remaining=s.optLong("sleep_until")-s.optLong("server_time");
        heading("Таймер сна"+(remaining>0?" · "+((remaining+59)/60)+" мин":""));
        LinearLayout timers=a.row();
        for(int n:new int[]{15,30,60,0}) {
            Button b=tool(n==0?"Выкл":n+" мин",null,()->send("/api/timer",json("minutes",n),null));
            b.setContentDescription(n==0?"Отключить таймер сна":"Сон через "+n+" мин");
            option(timers,b);
        }
        box.addView(timers);
        if(a.moduleEnabled("bluetooth")) {
            TextView status=a.text("Bluetooth · "+btStatus(bt),13,false);
            status.setTextColor(MUTED);
            status.setCompoundDrawables(RemoteChrome.drawable(a,"bt",17,MUTED),null,null,null);
            status.setCompoundDrawablePadding(a.dp(8));
            status.setPadding(0,a.dp(14),0,0);
            box.addView(status);
            if(device.optBoolean("paired")) {
                box.addView(new View(a),-1,a.dp(10));
                box.addView(tool("Переподключить Bluetooth",null,()->send("/api/bluetooth/action",
                        json("action","reconnect","address",device.optString("address")),null)),-1,-2);
            }
        }
        if(!out.isNull("active")) {
            box.addView(new View(a),-1,a.dp(10));
            box.addView(tool("Восстановить звук",null,()->send("/api/output/repair",json(),null)),-1,-2);
        }
    }

    private void signalCheck(TextView report, Button share) {
        if(!object(a.state(),"output").optBoolean("signal_check")) return;
        TextView result=a.text("",14,false);
        result.setLineSpacing(a.dp(6),1);
        result.setPadding(a.dp(15),a.dp(12),a.dp(12),a.dp(12));
        android.graphics.drawable.LayerDrawable bg=new android.graphics.drawable.LayerDrawable(
                new android.graphics.drawable.Drawable[]{new android.graphics.drawable.ColorDrawable(0xff91ecde),
                        new android.graphics.drawable.ColorDrawable(0xff101315)});
        bg.setLayerInset(1,a.dp(3),0,0,0);
        result.setBackground(bg);
        result.setVisibility(View.GONE);
        Button check=RemoteChrome.small(a,a.button("Проверить сигнал · 2 с",()->{}));
        check.setOnClickListener(v->{
            check.setEnabled(false);
            result.setVisibility(View.VISIBLE);
            result.setText("Измеряем уровни во время воспроизведения…");
            a.post("/api/diagnostics/signal",new JSONObject(),data->{
                check.setEnabled(true);
                JSONArray lines=data.optJSONArray("summary");
                StringBuilder info=new StringBuilder();
                if(lines!=null) for(int i=0;i<lines.length();i++) info.append(lines.optString(i)).append("\n");
                result.setText(info);
                if(report!=null && share.getVisibility()==View.VISIBLE) {
                    try {
                        JSONObject saved=new JSONObject(report.getText().toString());
                        report.setText(saved.put("last_signal_check",data).toString(2));
                    } catch(org.json.JSONException error) {
                        share.setVisibility(View.GONE);
                        report.setText("Обновите отчёт");
                    }
                }
            },message->{
                check.setEnabled(true);
                result.setText(message);
            });
        });
        LinearLayout.LayoutParams lp=new LinearLayout.LayoutParams(-1,a.dp(38));
        lp.topMargin=a.dp(12);
        box.addView(check,lp);
        LinearLayout.LayoutParams feedback=new LinearLayout.LayoutParams(-1,-2);
        feedback.topMargin=a.dp(10);
        box.addView(result,feedback);
    }

    void diagnostics() {
        begin("Диагностика");
        TextView summary=a.text("Нажмите «Показать состояние», чтобы собрать отчёт.",14,false);
        summary.setLineSpacing(a.dp(6),1);
        summary.setPadding(0,a.dp(14),0,a.dp(14));
        TextView text=a.text("",10.88f,false);
        text.setVisibility(View.GONE);
        text.setTextIsSelectable(true);
        text.setTypeface(android.graphics.Typeface.MONOSPACE);
        text.setTextColor(MUTED);
        text.setPadding(a.dp(12),a.dp(12),a.dp(12),a.dp(12));
        text.setBackground(RemoteChrome.round(a,BG,8,0xff374044));
        Button share=a.button("Поделиться",()->a.startActivity(Intent.createChooser(
                new Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT,text.getText().toString()),
                "Диагностика Vega")));
        share.setVisibility(View.GONE);
        RemoteChrome.Flow actions=new RemoteChrome.Flow(a,8);
        Button oled=RemoteChrome.small(a,a.button("Проверить окно OLED · 20 с",()->
                a.post("/api/diagnostics/oled",new JSONObject(),ok->
                        android.widget.Toast.makeText(a,"Проверьте четыре края рамки. Треугольник должен быть сверху.",
                                android.widget.Toast.LENGTH_LONG).show(),a::notifyError)));
        oled.setVisibility(View.GONE);
        actions.addView(RemoteChrome.small(a,a.button("Показать состояние",()->{
            oled.setVisibility(View.GONE);
            share.setVisibility(View.GONE);
            summary.setText("Загрузка…");
            text.setText("");
            a.get("/api/diagnostics",result->{
                oled.setVisibility(result.optBoolean("oled_test")?View.VISIBLE:View.GONE);
                JSONArray lines=result.optJSONArray("summary");
                StringBuilder info=new StringBuilder();
                if(lines!=null) for(int i=0;i<lines.length();i++) info.append(lines.optString(i)).append("\n");
                summary.setText(info.length()>0?info.toString():"Отчёт собран");
                try { text.setText(result.toString(2)); }
                catch(org.json.JSONException error) { text.setText(result.toString()); }
                share.setVisibility(View.VISIBLE);
            },summary::setText);
        })),-2,a.dp(36));
        actions.addView(RemoteChrome.small(a,a.button("↓    Скачать JSON",()->{
            if(share.getVisibility()==View.VISIBLE) a.saveDiagnostics(text.getText().toString());
            else a.get("/api/diagnostics",result->a.saveDiagnostics(result.toString()),a::notifyError);
        })),-2,a.dp(36));
        box.addView(actions);
        signalCheck(text,share);
        box.addView(oled);
        box.addView(summary);
        box.addView(share);
        box.addView(new View(a),-1,a.dp(8));
        box.addView(a.button("Подробный отчёт",()->text.setVisibility(text.getVisibility()==View.GONE?View.VISIBLE:View.GONE)));
        LinearLayout.LayoutParams lp=new LinearLayout.LayoutParams(-1,-2);
        lp.topMargin=a.dp(10);
        box.addView(text,lp);
        show();
    }
}
