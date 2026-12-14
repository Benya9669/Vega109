package eu.vega109.app;

import android.app.AlertDialog;
import android.content.Intent;
import android.net.Uri;
import android.view.Gravity;
import android.view.View;
import android.widget.*;
import org.json.JSONArray;
import org.json.JSONObject;

import static eu.vega109.app.MainActivity.*;

/** The board owns the Yandex session, API calls and audio. */
final class YandexPanel {
    private final MainActivity a;
    private final LinearLayout tools,results,content;
    private final TextView message;
    private final ScrollView scroll;
    private AlertDialog dialog;
    private boolean busy;

    YandexPanel(MainActivity activity) {
        a=activity;
        scroll=new ScrollView(a);
        content=a.column();
        tools=a.column();
        results=a.column();
        message=a.text("",13,false);
        int p=a.dp(18);
        content.setBackground(RemoteChrome.round(a,0xff1c2124,4,0xff697276));
        content.setPadding(p,p,p,p);
        scroll.addView(content);
        LinearLayout row=a.row();
        row.setGravity(Gravity.CENTER_VERTICAL);
        row.addView(a.text("Яндекс Музыка",19,true),new LinearLayout.LayoutParams(0,-2,1));
        row.addView(key("Закрыть",()->dialog.dismiss()));
        content.addView(row);
        content.addView(tools);
        content.addView(message);
        content.addView(results);
    }

    private Button key(String title,Runnable run) {
        return RemoteChrome.small(a,a.button(title,run));
    }

    void show() {
        dialog=new AlertDialog.Builder(a).setView(scroll).create();
        dialog.show();
        dialog.getWindow().setLayout(Math.min(a.dp(490),a.getResources().getDisplayMetrics().widthPixels-a.dp(24)),-2);
        a.get("/api/yandex",this::account,this::error);
    }

    private void error(String text) {
        busy=false;
        message.setText(text);
        scroll.scrollTo(0,0);
    }

    private void account(JSONObject data) {
        if(!dialog.isShowing()) return;
        tools.removeAllViews();
        results.removeAllViews();
        message.setText(data.optString("error",""));
        if(!data.optBoolean("configured")) {
            tools.addView(a.text("Войдите на сайте Яндекса. Для полных треков нужна подписка. Используется неофициальный клиент.",14,false));
            tools.addView(key("Получить код",()->load("begin","",0)));
            if(data.has("code")) {
                results.addView(a.text("Код входа · "+data.optString("code"),22,true));
                Uri url=Uri.parse(data.optString("url"));
                if("https".equals(url.getScheme()) && url.getHost()!=null &&
                        url.getHost().matches("ya\\.ru|((passport|oauth)\\.)?yandex\\.(ru|com)")) {
                    results.addView(key("Открыть Яндекс",()->{
                        try { a.startActivity(new Intent(Intent.ACTION_VIEW,url)); }
                        catch(android.content.ActivityNotFoundException ex) { error("Откройте "+url.getHost()+" в браузере"); }
                    }));
                }
                results.addView(key("Проверить вход",()->load("finish","",0)));
            }
            return;
        }
        EditText search=a.field("Трек или исполнитель");
        search.setSingleLine(true);
        LinearLayout line=a.row();
        line.addView(search,new LinearLayout.LayoutParams(0,-2,1));
        line.addView(key("Найти",()->load("search",search.getText().toString().trim(),0)));
        tools.addView(line);
        LinearLayout tabs=a.row();
        tabs.addView(key("Мне нравится",()->load("likes","",0)),new LinearLayout.LayoutParams(0,-2,1));
        tabs.addView(key("Плейлисты",()->load("playlists","",0)),new LinearLayout.LayoutParams(0,-2,1));
        tools.addView(tabs);
        tools.addView(key("Выйти из Яндекс Музыки",()->new AlertDialog.Builder(a)
            .setMessage("Выйти на Vega и остановить треки Яндекс Музыки?")
            .setNegativeButton("Отмена",null).setPositiveButton("Выйти",(d,i)->load("logout","",0)).show()));
    }

    private void load(String action,String value,int page) {
        if(busy) return;
        busy=true;
        message.setText("Загрузка…");
        a.post("/api/yandex",json("action",action,"search".equals(action)?"query":"id",value,"page",page),r->{
            busy=false;
            if(!dialog.isShowing()) return;
            message.setText("");
            if(r.has("configured")) {
                account(r);
                if("finish".equals(action)&&r.has("code")) message.setText("Ожидаем подтверждения. Повторите проверку через "+r.optInt("interval")+" с.");
                a.refreshRemote(null);
                return;
            }
            results.removeAllViews();
            scroll.scrollTo(0,0);
            JSONArray lists=r.optJSONArray("playlists"),items=r.optJSONArray("items");
            for(int i=0;lists!=null && i<lists.length();i++) {
                JSONObject list=lists.optJSONObject(i);
                results.addView(key(list.optString("title"),()->load("playlist",list.optString("id"),0)));
            }
            if(items!=null && items.length()>0) results.addView(key("Воспроизвести страницу",()->play(items,0)));
            for(int i=0;items!=null && i<items.length();i++) {
                int index=i;
                JSONObject t=items.optJSONObject(i);
                LinearLayout line=a.row();
                line.setGravity(Gravity.CENTER_VERTICAL);
                line.setPadding(0,a.dp(12),0,a.dp(4));
                ImageView image=new ImageView(a);
                image.setScaleType(ImageView.ScaleType.CENTER_CROP);
                line.addView(image,a.dp(46),a.dp(46));
                if(!t.isNull("cover_art")) a.cover("/api/cover/"+Uri.encode(t.optString("cover_art"))+"?size=100",image,new View(a));
                Button title=key(t.optString("title")+"\n"+t.optString("artist"),()->play(items,index));
                title.setSingleLine(false);
                title.setGravity(Gravity.START|Gravity.CENTER_VERTICAL);
                line.addView(title,new LinearLayout.LayoutParams(0,-2,1));
                results.addView(line);
                LinearLayout buttons=a.row();
                if(!t.isNull("album_id")) buttons.addView(key("Альбом",()->load("album",t.optString("album_id"),0)));
                buttons.addView(key("+ Очередь",()->a.post("/api/queue/add",json("tracks",new JSONArray().put(t),"mode","append"),
                    ignored->Toast.makeText(a,"Трек добавлен в очередь",Toast.LENGTH_SHORT).show(),this::error)));
                results.addView(buttons);
            }
            if(results.getChildCount()==0) message.setText("Нет доступных записей");
            if(page>0) results.addView(key("Назад",()->load(action,value,page-1)));
            if(r.optBoolean("more")) results.addView(key("Далее",()->load(action,value,page+1)));
        },this::error);
    }

    private void play(JSONArray items,int index) {
        if(busy) return;
        busy=true;
        a.post("/api/queue/play",json("tracks",items,"index",index),r->{
            busy=false;
            dialog.dismiss();
            a.goPlayer();
            a.refreshRemote(null);
        },this::error);
    }
}
