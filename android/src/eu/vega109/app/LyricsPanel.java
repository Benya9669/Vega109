package eu.vega109.app;

import android.app.AlertDialog;
import android.os.SystemClock;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.*;
import org.json.JSONArray;
import org.json.JSONObject;

import static eu.vega109.app.MainActivity.*;

/** One authenticated request per opening. Only visible rows are materialized. */
final class LyricsPanel extends BaseAdapter implements Runnable {
    private final MainActivity a;
    private final String id, source;
    private final ListView list;
    private final TextView message;
    private final AlertDialog dialog;
    private JSONArray rows = new JSONArray();
    private int current = -1;
    private long hold;

    LyricsPanel(MainActivity activity, JSONObject track) {
        a = activity;
        id = track.optString("id");
        source = track.optString("source");
        LinearLayout box = a.column(), header = a.row();
        box.setBackgroundColor(PANEL);
        int pad = a.dp(16);
        box.setPadding(pad,pad,pad,pad);
        header.addView(a.text("Текст песни",20,true),new LinearLayout.LayoutParams(0,-2,1));
        dialog = new AlertDialog.Builder(a).setView(box).create();
        header.addView(RemoteChrome.small(a,a.button("Закрыть",dialog::dismiss)));
        box.addView(header);
        TextView title = a.text(track.optString("title"),14,false);
        title.setMaxLines(2);
        title.setPadding(0,pad,0,pad);
        box.addView(title);
        message = a.text("Загрузка…",14,false);
        box.addView(message);
        list = new ListView(a);
        list.setDivider(null);
        list.setVisibility(View.GONE);
        list.setAdapter(this);
        list.setOnTouchListener((v,e)->{hold=SystemClock.elapsedRealtime()+4000; return false;});
        list.setOnItemClickListener((v,item,index,key)->a.command("/api/player/seek",
                json("position",getItem(index).optLong("ms")/1000d,"expected",json("id",id,"source",source))));
        box.addView(list,-1,(int)(a.getResources().getDisplayMetrics().heightPixels*.56));
        dialog.setOnDismissListener(d->message.removeCallbacks(this));
        dialog.getWindow().setBackgroundDrawable(new android.graphics.drawable.ColorDrawable(0));
        dialog.show();
        dialog.getWindow().setLayout(Math.min(a.dp(480),a.getResources().getDisplayMetrics().widthPixels-a.dp(38)),-2);
        a.get("/api/player/lyrics",data->{
            if (!dialog.isShowing()) return;
            if (!matches(data)) { dialog.dismiss(); return; }
            JSONArray lines=data.optJSONArray("lines");
            if (lines==null || lines.length()==0) {
                message.setText("Синхронизированный текст не найден");
                return;
            }
            rows=lines;
            message.setVisibility(View.GONE);
            list.setVisibility(View.VISIBLE);
            notifyDataSetChanged();
        },error->message.setText(error));
        run();
    }

    private boolean matches(JSONObject track) {
        return track!=null && id.equals(track.optString("id")) && source.equals(track.optString("source"));
    }

    public void run() {
        if (!dialog.isShowing()) return;
        JSONObject s=a.state(), player=object(s,"player");
        if (a.isFinishing() || a.isDestroyed() || !matches(player.optJSONObject("track"))
                || !"nextcloud".equals(object(s,"source").optString("active"))
                || !value(object(s,"music"),"active","").isEmpty()) {
            dialog.dismiss();
            return;
        }
        long ms=a.playerMillis();
        int index=-1;
        while(index+1<getCount() && getItem(index+1).optLong("ms")<=ms) index++;
        if (current!=index) {
            current=index;
            notifyDataSetChanged();
            if (index>=0 && SystemClock.elapsedRealtime()>hold)
                list.setSelectionFromTop(index,Math.max(0,(list.getHeight()-a.dp(44))/2));
        }
        message.postDelayed(this,350);
    }

    public int getCount() { return rows.length(); }
    public JSONObject getItem(int i) { return rows.optJSONObject(i); }
    public long getItemId(int i) { return i; }

    public View getView(int i, View convert, ViewGroup parent) {
        TextView row=convert==null?a.text("",16,false):(TextView)convert;
        String line=getItem(i).optString("text");
        row.setText(line.isEmpty()?"♪":line);
        row.setGravity(Gravity.CENTER);
        row.setMinHeight(a.dp(44));
        int pad=a.dp(10);
        row.setPadding(pad,pad,pad,pad);
        row.setTextColor(i==current?0xffbdeafa:MUTED);
        row.setBackgroundColor(i==current?0xff253940:0);
        row.setTypeface(null,i==current?1:0);
        return row;
    }
}
