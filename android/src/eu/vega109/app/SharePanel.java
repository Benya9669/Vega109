package eu.vega109.app;

import android.app.AlertDialog;
import android.content.Intent;
import android.text.InputFilter;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import static eu.vega109.app.MainActivity.json;

/** An external intent supplies text only. The user chooses the destination and confirms. */
final class SharePanel {
    private final MainActivity a;
    private SharedUrl link;
    private AlertDialog dialog;

    SharePanel(MainActivity activity) { a=activity; }

    void receive(Intent intent) {
        if(intent==null || !Intent.ACTION_SEND.equals(intent.getAction())) return;
        a.setIntent(new Intent(a,MainActivity.class));
        if(dialog!=null) dialog.dismiss();
        link=null;
        if("text/plain".equals(intent.getType())) {
            try {
                CharSequence raw=intent.getCharSequenceExtra(Intent.EXTRA_TEXT);
                if(raw!=null && raw.length()<=8192) link=SharedUrl.parse(raw.toString());
            } catch(android.os.BadParcelableException | ClassCastException malformed) {
                // Invalid input is reported below, without logging the shared data.
            }
        }
        if(link==null) Toast.makeText(a,"Нужна одна публичная HTTP(S)-ссылка на поток радио или RSS.",
                Toast.LENGTH_LONG).show();
    }

    SharedUrl pending() { return link; }
    void restore(Object retained) { if(retained instanceof SharedUrl) link=(SharedUrl)retained; }

    void close() {
        if(dialog!=null) dialog.dismiss();
        dialog=null;
    }

    void present(String address,String room,Runnable switchServer) {
        if(link==null || dialog!=null || a.isFinishing()) return;
        SharedUrl current=link;
        LinearLayout form=a.column();
        form.setBackgroundColor(MainActivity.PANEL);
        form.setPadding(a.dp(20),a.dp(18),a.dp(20),a.dp(18));
        form.addView(RemoteChrome.eyebrow(a,"Вега 109  ·  Эфир"));
        TextView title=a.text("Добавить ссылку",23,true);
        title.setPadding(0,a.dp(8),0,a.dp(12));
        form.addView(title);
        TextView dest=a.text(room.isEmpty()?address:room+"  ·  "+address,14,true);
        dest.setTextColor(MainActivity.BLUE);
        form.addView(dest);
        Button change=a.button("Сменить сервер",()->{
            close();
            switchServer.run();
        });
        form.addView(change);
        TextView path=a.text(current.url,13,false);
        path.setPadding(0,a.dp(14),0,a.dp(14));
        form.addView(path);
        EditText name=a.field("Название станции");
        name.setFilters(new InputFilter[]{new InputFilter.LengthFilter(80)});
        name.setText(current.host);
        TextView status=a.text("",13,false);
        status.setTextColor(MainActivity.MUTED);
        status.setPadding(0,a.dp(10),0,a.dp(10));
        Button save=a.button("",()->{});
        a.style(save,true);
        LinearLayout tabs=a.row();
        Button radio=a.button("Радио",()->{});
        Button rss=a.button("Подкаст",()->{});
        tabs.addView(radio,new LinearLayout.LayoutParams(0,a.dp(44),1));
        tabs.addView(new android.view.View(a),a.dp(6),1);
        tabs.addView(rss,new LinearLayout.LayoutParams(0,a.dp(44),1));
        form.addView(tabs);
        form.addView(status);
        form.addView(name);
        form.addView(new android.view.View(a),-1,a.dp(10));
        form.addView(save);
        form.addView(new android.view.View(a),-1,a.dp(6));
        Button cancel=a.button("Отмена",()->{ link=null; close(); });
        form.addView(cancel);
        Runnable choose=()->{
            boolean feed=rss.isActivated();
            name.setVisibility(feed?android.view.View.GONE:android.view.View.VISIBLE);
            status.setText(feed?"Нужна публичная RSS-лента. Выпуски появятся в «Эфире».":
                    "Укажите название для прямой ссылки на поток MP3, AAC или Ogg.");
            save.setText(feed?"Подписаться":"Сохранить станцию");
        };
        radio.setOnClickListener(v->{ a.style(radio,true); a.style(rss,false); choose.run(); });
        rss.setOnClickListener(v->{ a.style(radio,false); a.style(rss,true); choose.run(); });
        radio.performClick();
        ScrollView scroll=new ScrollView(a);
        scroll.addView(form);
        AlertDialog shown=new AlertDialog.Builder(a).setView(scroll).create();
        dialog=shown;
        shown.setOnCancelListener(d->{ if(dialog==shown) { link=null; dialog=null; } });
        save.setOnClickListener(v->{
            if(dialog!=shown || link!=current) return;
            boolean feed=rss.isActivated();
            String label=name.getText().toString().trim();
            if(!feed && label.isEmpty()) { name.setError("Введите название"); return; }
            Button[] actions={change,radio,rss,save,cancel};
            for(Button b:actions) b.setEnabled(false);
            shown.setCancelable(false);
            status.setText("Отправляем на проигрыватель…");
            link=null;
            a.post(feed?"/api/podcasts":"/api/music",feed?json("action","subscribe","url",current.url):
                    json("action","add","name",label,"url",current.url),result->{
                if(dialog!=shown) return;
                close();
                Toast.makeText(a,feed?"Подписка добавлена":"Станция сохранена",Toast.LENGTH_SHORT).show();
            },error->{
                if(dialog!=shown) return;
                link=current;
                for(Button b:actions) b.setEnabled(true);
                shown.setCancelable(true);
                status.setText(error);
            });
        });
        shown.show();
    }
}
