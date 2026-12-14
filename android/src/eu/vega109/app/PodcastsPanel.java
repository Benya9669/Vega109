package eu.vega109.app;

import android.app.AlertDialog;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;
import org.json.JSONArray;
import org.json.JSONObject;

import static eu.vega109.app.MainActivity.*;

/** One RSS page at a time. Media and the per-episode position belong to Vega. */
final class PodcastsPanel {
    private static final String API="/api/podcasts";
    private final MainActivity a;
    private final LinearLayout box;
    private final Runnable nowPlaying;
    private boolean loading;

    PodcastsPanel(MainActivity activity,LinearLayout host,Runnable play) {
        a=activity;
        box=host;
        nowPlaying=play;
    }

    void open() {
        if(box.getChildCount()==0) fetch("",0);
    }

    private void error(String message) {
        loading=false;
        if(!box.isAttachedToWindow()) return;
        a.notifyError(message);
        if(box.getChildCount()==0) box.addView(key("Повторить",this::open));
    }

    private void fetch(String id,int offset) {
        if(loading) return;
        loading=true;
        a.get(API+"?id="+android.net.Uri.encode(id)+"&offset="+offset,this::render,this::error);
    }

    private void update(JSONObject data) {
        if(loading) return;
        loading=true;
        Toast.makeText(a,"Обновляем подписки…",Toast.LENGTH_SHORT).show();
        a.post(API,data,this::render,this::error);
    }

    private Button key(String title,Runnable run) {
        Button b=RemoteChrome.small(a,a.button(title,run));
        b.setMinHeight(a.dp(44));
        return b;
    }

    private void heading(String name) {
        TextView header=a.text(name,16,true);
        header.setPadding(0,a.dp(16),0,a.dp(12));
        box.addView(header);
    }

    private void item(String title,String detail,Runnable run,Button action) {
        View divider=new View(a);
        divider.setBackgroundColor(0xff384449);
        box.addView(divider,-1,a.dp(1));
        LinearLayout row=a.row(), labels=a.column();
        row.setGravity(Gravity.CENTER_VERTICAL);
        labels.setPadding(0,a.dp(14),a.dp(8),a.dp(14));
        labels.addView(a.text(title,14,true));
        TextView subtitle=a.text(detail,12,false);
        subtitle.setTextColor(BLUE);
        subtitle.setPadding(0,a.dp(5),0,0);
        labels.addView(subtitle);
        labels.setFocusable(true);
        labels.setOnClickListener(v->run.run());
        row.addView(labels,new LinearLayout.LayoutParams(0,-2,1));
        if(action!=null) row.addView(action);
        else {
            android.widget.ImageView arrow=new android.widget.ImageView(a);
            arrow.setImageDrawable(RemoteChrome.drawable(a,"chevron",17,MUTED));
            row.addView(arrow);
            row.setOnClickListener(v->run.run());
        }
        box.addView(row);
    }

    private void feeds(JSONArray feeds) {
        heading("Мои подкасты");
        for(int i=0;i<feeds.length();i++) {
            JSONObject feed=feeds.optJSONObject(i);
            item(feed.optString("title"),"Выпусков · "+feed.optInt("total"),
                    ()->fetch(feed.optString("id"),0),null);
        }
        LinearLayout form=a.column();
        EditText url=a.field("https://…/feed.xml");
        url.setInputType(InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_VARIATION_URI);
        url.setFilters(new android.text.InputFilter[]{new android.text.InputFilter.LengthFilter(2048)});
        form.addView(a.text("Публичная ссылка на RSS",13,false));
        form.addView(url);
        Button add=key("Подписаться",()->update(json("action","subscribe","url",url.getText().toString().trim())));
        a.style(add,true);
        form.addView(add);
        if(feeds.length()>0) {
            form.setVisibility(View.GONE);
            box.addView(key("Добавить подписку",()->form.setVisibility(form.getVisibility()==View.GONE?View.VISIBLE:View.GONE)));
        }
        box.addView(form);
    }

    private void enqueue(JSONObject track,boolean play) {
        if(loading) return;
        loading=true;
        a.post("/api/queue/"+(play?"play":"add"),json("tracks",new JSONArray().put(track),"index",0,"mode","append"),result->{
            loading=false;
            if(!box.isAttachedToWindow()) return;
            if(play) nowPlaying.run();
            else Toast.makeText(a,"Выпуск добавлен в очередь",Toast.LENGTH_SHORT).show();
        },this::error);
    }

    private void episodes(JSONObject page) {
        String id=page.optString("id");
        LinearLayout bar=a.row();
        bar.addView(key("Все подписки",()->fetch("",0)));
        bar.addView(new View(a),new LinearLayout.LayoutParams(0,1,1));
        bar.addView(key("Обновить",()->update(json("action","refresh","id",id))));
        box.addView(bar);
        heading(page.optString("title"));
        JSONArray tracks=page.optJSONArray("tracks");
        for(int i=0;tracks!=null && i<tracks.length();i++) {
            JSONObject track=tracks.optJSONObject(i);
            double pos=track.optDouble("resume",0), duration=track.optDouble("duration",0);
            String detail=pos>0?"Продолжить с "+PlayerScreen.formatTime(pos):"Слушать";
            if(duration>0) detail+=" · "+PlayerScreen.formatTime(duration);
            Button add=key("+ В очередь",()->enqueue(track,false));
            add.setContentDescription("В очередь · "+track.optString("title"));
            item(track.optString("title"),detail,()->enqueue(track,true),add);
        }
        int offset=page.optInt("offset"), limit=page.optInt("limit");
        if(offset>0) box.addView(key("Назад",()->fetch(id,offset-limit)));
        if(page.optBoolean("more")) box.addView(key("Дальше",()->fetch(id,offset+limit)));
        Button remove=key("Отписаться",()->new AlertDialog.Builder(a).setTitle("Отписаться?")
                .setMessage("Ссылки на выпуски в очереди станут недоступны.")
                .setNegativeButton("Отмена",null)
                .setPositiveButton("Отписаться",(d,w)->update(json("action","remove","id",id))).show());
        remove.setVisibility(View.GONE);
        Button options=key("▶  Подписка",()->remove.setVisibility(remove.getVisibility()==View.VISIBLE?View.GONE:View.VISIBLE));
        options.setTextColor(BLUE);
        options.setBackgroundColor(0);
        options.setGravity(Gravity.START|Gravity.CENTER_VERTICAL);
        box.addView(options);
        box.addView(remove);
    }

    private void render(JSONObject page) {
        loading=false;
        if(!box.isAttachedToWindow()) return;
        box.removeAllViews();
        box.setPadding(0,a.dp(12),0,0);
        if(page.has("feeds")) feeds(page.optJSONArray("feeds"));
        else episodes(page);
        box.post(()->box.requestRectangleOnScreen(new android.graphics.Rect(0,0,1,a.dp(36)),true));
    }
}
