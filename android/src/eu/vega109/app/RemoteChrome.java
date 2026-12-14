package eu.vega109.app;

import android.graphics.Color;
import android.view.ViewGroup;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.view.Gravity;
import android.view.View;
import android.widget.*;
import org.json.JSONObject;
import static eu.vega109.app.MainActivity.*;

/** Mobile Web navigation and compact player, driven by the same snapshot. */
final class RemoteChrome {
    private final MainActivity a;
    final LinearLayout mini;
    final TextView badge;
    private final TextView title, artist;
    private final ImageView cover;
    private final View sleeve;
    private final Button toggle;
    private String command="";
    private boolean bluetooth;

    RemoteChrome(MainActivity a) {
        this.a=a;
        badge=a.text("",10,true);
        badge.setTextColor(BLUE);
        badge.setPadding(a.dp(5),0,a.dp(5),0);
        badge.setBackground(round(a,0xff1d403e,9,0));
        badge.setVisibility(View.GONE);
        mini=a.row();
        mini.setBackground(round(a,0xff121618,15,0xff485257));
        mini.setPadding(a.dp(11),a.dp(9),a.dp(11),a.dp(9));
        mini.setVisibility(View.GONE);
        mini.setOnClickListener(v->a.goPlayer());
        FrameLayout tile=new FrameLayout(a);
        sleeve=new View(a);
        sleeve.setBackground(new PlayerScreen.RecordSleeve());
        tile.addView(sleeve);
        cover=new ImageView(a);
        cover.setScaleType(ImageView.ScaleType.CENTER_CROP);
        tile.addView(cover);
        mini.addView(tile,new LinearLayout.LayoutParams(a.dp(40),a.dp(40)));
        LinearLayout labels=a.column();
        labels.setPadding(a.dp(10),0,a.dp(10),0);
        title=a.text("",12.32f,true);
        title.setLetterSpacing(-.02f);
        artist=a.text("",10.56f,false);
        artist.setTextColor(MUTED);
        for(TextView t:new TextView[]{title,artist}) {
            t.setSingleLine(true);
            t.setEllipsize(android.text.TextUtils.TruncateAt.END);
            labels.addView(t,-1,a.dp(t==title?18:15));
        }
        mini.addView(labels,new LinearLayout.LayoutParams(0,-2,1));
        toggle=a.button("",()->{
            if(command.isEmpty()) return;
            if(bluetooth) a.command("/api/bluetooth/action",json("action",command));
            else a.command("/api/player/toggle",json());
        });
        GradientDrawable key=round(a,BLUE,24,0xffb5fff6);
        key.setColors(new int[]{0xffc0f6ee,0xff74c9bc});
        toggle.setBackground(key);
        mini.addView(toggle,new LinearLayout.LayoutParams(a.dp(42),a.dp(42)));
    }

    void update(JSONObject s,int tab) {
        int count=s.optInt("queue_length");
        badge.setText(count>999?"999+":String.valueOf(count));
        badge.setVisibility(count>0?View.VISIBLE:View.GONE);
        JSONObject music=object(s,"music"), bt=object(s,"bluetooth"), phone=object(bt,"avrcp");
        boolean external=!music.optString("active","").isEmpty();
        bluetooth=!external && "bluetooth".equals(object(s,"source").optString("active"));
        JSONObject p=bluetooth?phone:object(s,"player");
        JSONObject t=external?json("title",music.optString("label"),"artist",
                "radio".equals(music.optString("active"))?"Интернет-радио":"Управление на отправителе")
                :p.optJSONObject("track");
        if(tab!=0) a.inputStatus("●  "+(external?music.optString("label"):bluetooth?"Bluetooth":
                libraryName(object(p,"track").optString("source"))));
        if((tab!=1 && tab!=2) || (t==null && !(bluetooth && bt.optBoolean("streaming")))) {
            mini.setVisibility(View.GONE);
            return;
        }
        mini.setVisibility(View.VISIBLE);
        title.setText(t==null?"Bluetooth-поток":value(t,"title","Без названия"));
        artist.setText(t==null?"Звук идёт с телефона":value(t,"artist",value(t,"album","")));
        String id=t==null?"":value(t,"cover_art","");
        a.cover(id.isEmpty()?"":"/api/cover/"+android.net.Uri.encode(id)+"?size=96",cover,sleeve);
        boolean play=bluetooth?"playing".equals(phone.optString("status")):p.optBoolean("playing");
        command=play?"pause":"play";
        boolean available=!external && (bluetooth?phone.optBoolean("available"):
                t!=null && object(s,"output").optJSONObject("active")!=null);
        toggle.setEnabled(available);
        toggle.setAlpha(available?1f:.45f);
        toggle.setContentDescription(play?"Пауза":"Играть");
        icon(a,toggle,command,20,0xff121617);
    }

    static String libraryName(String source) {
        return "yandex".equals(source)?"Яндекс Музыка":"webdav".equals(source)?"WebDAV":"podcast".equals(source)?"Подкасты":"usb".equals(source)?"USB":"smb".equals(source)?"SMB":"Nextcloud";
    }

    static LinearLayout card(MainActivity a, LinearLayout host, String title, String subtitle, String icon) {
        LinearLayout form=a.column();
        form.setBackground(surface(a));
        int pad=a.dp(19);
        form.setPadding(pad,pad,pad,pad);
        LinearLayout header=a.row();
        LinearLayout names=a.column();
        TextView name=a.text(title,21.6f,true);
        name.setLetterSpacing(-.04f);
        names.addView(name,-1,a.dp(30));
        if(!subtitle.isEmpty()) {
            TextView desc=a.text(subtitle,12.48f,false);
            desc.setTextColor(MUTED);
            desc.setPadding(0,a.dp(3),a.dp(4),0);
            desc.setLineSpacing(a.dp(4),1);
            names.addView(desc);
        }
        header.addView(names,new LinearLayout.LayoutParams(0,-2,1));
        if(!icon.isEmpty()) {
            ImageView glyph=new ImageView(a);
            glyph.setImageDrawable(drawable(a,icon,18,BLUE));
            glyph.setBackground(round(a,0xff1c3c39,12,0));
            glyph.setScaleType(ImageView.ScaleType.CENTER);
            header.addView(glyph,new LinearLayout.LayoutParams(a.dp(40),a.dp(40)));
        }
        header.setGravity(Gravity.TOP);
        header.setPadding(0,0,0,a.dp(20));
        form.addView(header);
        LinearLayout.LayoutParams size=new LinearLayout.LayoutParams(-1,-2);
        size.topMargin=a.dp(20);
        host.addView(form,size);
        return form;
    }

    static GradientDrawable backdrop(MainActivity a,boolean auth) {
        GradientDrawable bg=new GradientDrawable(GradientDrawable.Orientation.TOP_BOTTOM,
                auth?new int[]{0xff192526,BG,BG}:new int[]{0xff30363a,0xff15191c,0xff0e1012});
        bg.setGradientType(GradientDrawable.RADIAL_GRADIENT);
        bg.setGradientCenter(auth?.75f:.5f,auth?.25f:.12f);
        bg.setGradientRadius(a.dp(auth?300:520));
        return bg;
    }

    static GradientDrawable surface(MainActivity a) {
        GradientDrawable bg=round(a,PANEL,4,0xff444d52);
        bg.setColors(new int[]{0xff23282c,0xff171b1e});
        return bg;
    }

    static Button small(MainActivity a,Button b) {
        a.skin(b,9);
        b.setTextSize(12.48f);
        b.setMinHeight(a.dp(34));
        b.setMinimumHeight(a.dp(34));
        b.setPadding(a.dp(14),0,a.dp(14),0);
        return b;
    }

    // Same wrapping order as a flex container, including font scaling.
    static final class Flow extends ViewGroup {
        private final int gap;
        Flow(MainActivity a,int gap) { super(a); this.gap=a.dp(gap); }
        @Override protected void onMeasure(int w,int h) {
            measureChildren(w,h);
            int width=MeasureSpec.getSize(w);
            setMeasuredDimension(width,resolveSize(place(width,false),h));
        }
        @Override protected void onLayout(boolean changed,int l,int t,int r,int b) {
            place(r-l,true);
        }
        private int place(int width,boolean layout) {
            int x=0,y=0,line=0;
            for(int i=0;i<getChildCount();i++) {
                View v=getChildAt(i);
                if(v.getVisibility()==GONE) continue;
                int w=v.getMeasuredWidth(),h=v.getMeasuredHeight();
                if(x>0 && x+w>width) { x=0; y+=line+gap; line=0; }
                if(layout) v.layout(x,y,x+w,y+h);
                line=Math.max(line,h);
                x+=w+gap;
            }
            return y+line;
        }
    }

    static ArrayAdapter<String> options(MainActivity a,String[] names) {
        ArrayAdapter<String> items=new ArrayAdapter<String>(a,android.R.layout.simple_spinner_item,names) {
            @Override public View getView(int index,View recycled,ViewGroup parent) {
                TextView text=(TextView)super.getView(index,recycled,parent);
                text.setTypeface(a.regular);
                text.setTextSize(12.8f);
                text.setTextColor(METAL);
                return text;
            }
        };
        items.setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item);
        return items;
    }

    static void check(MainActivity a,CompoundButton b) {
        b.setTypeface(a.regular);
        b.setTextSize(12.8f);
        b.setTextColor(METAL);
        b.setIncludeFontPadding(false);
        b.setMinHeight(a.dp(32));
        b.setButtonTintList(new android.content.res.ColorStateList(
                new int[][]{{android.R.attr.state_checked},{}},new int[]{BLUE,0xff8d9496}));
    }

    static void track(MainActivity a,SeekBar bar,int height,int fill,int base) {
        android.graphics.drawable.LayerDrawable track=new android.graphics.drawable.LayerDrawable(
                new Drawable[]{round(a,base,2,0),new android.graphics.drawable.ClipDrawable(
                        round(a,fill,2,0),Gravity.LEFT,android.graphics.drawable.ClipDrawable.HORIZONTAL)});
        track.setId(0,android.R.id.background);
        track.setId(1,android.R.id.progress);
        for(int i=0;i<2;i++) {
            track.setLayerHeight(i,a.dp(height));
            track.setLayerGravity(i,Gravity.FILL_HORIZONTAL|Gravity.CENTER_VERTICAL);
        }
        bar.setProgressDrawable(track);
        bar.setSplitTrack(false);
    }

    static void rule(MainActivity a,LinearLayout host,int before,int after) {
        View line=new View(a);
        line.setBackgroundColor(0xff30363a);
        LinearLayout.LayoutParams size=new LinearLayout.LayoutParams(-1,a.dp(1));
        size.setMargins(0,a.dp(before),0,a.dp(after));
        host.addView(line,size);
    }

    static void styleSpinner(MainActivity a,Spinner spinner) {
        Drawable arrow=drawable(a,"down",18,MUTED);
        android.graphics.drawable.LayerDrawable frame=new android.graphics.drawable.LayerDrawable(
                new Drawable[]{round(a,BG,4,0xff445056),arrow});
        frame.setLayerGravity(1,Gravity.END|Gravity.CENTER_VERTICAL);
        frame.setLayerInset(1,0,0,a.dp(9),0);
        spinner.setBackground(frame);
        spinner.setPadding(a.dp(6),0,a.dp(27),0);
        spinner.setMinimumHeight(a.dp(46));
    }

    static GradientDrawable round(MainActivity a,int color,int radius,int border) {
        GradientDrawable bg=new GradientDrawable();
        bg.setColor(color);
        bg.setCornerRadius(a.dp(radius));
        if(border!=0) bg.setStroke(a.dp(1),border);
        return bg;
    }

    static Drawable drawable(MainActivity a,String name,int size,int tint) {
        Drawable icon=a.getDrawable(a.getResources().getIdentifier("vega_"+name,"drawable",a.getPackageName())).mutate();
        icon.setBounds(0,0,a.dp(size),a.dp(size));
        icon.setTint(tint);
        return icon;
    }

    static void icon(MainActivity a,Button b,String name,int size,int tint) {
        // Center the vector regardless of the allocated button width.
        int iconKey=a.getResources().getIdentifier("vega_"+name,"drawable",a.getPackageName());
        String key=name+":"+tint;
        // Use an application resource ID. Framework IDs are reserved by View.
        int storage=a.getResources().getIdentifier("vega_play","drawable",a.getPackageName());
        if(key.equals(b.getTag(storage)) && b.getText().length()==0) return;
        boolean first=b.getTag(storage)==null;
        b.setTag(storage,key);
        b.setText("");
        Drawable glyph=drawable(a,name,size,tint);
        b.setCompoundDrawables(glyph,null,null,null);
        b.setGravity(Gravity.CENTER_VERTICAL);
        b.setPadding(Math.max(0,(b.getWidth()-a.dp(size))/2),0,0,0);
        if(first) b.addOnLayoutChangeListener(new View.OnLayoutChangeListener() {
            @Override public void onLayoutChange(View v,int l,int t,int r,int d,int ol,int ot,int or,int od) {
                if(r-l!=or-ol && b.getText().length()==0) b.setPadding(Math.max(0,(r-l-a.dp(size))/2),0,0,0);
            }
        });
    }

    static TextView eyebrow(MainActivity a,String label) {
        TextView t=a.text(label,11.2f,true);
        t.setTextColor(BLUE);
        t.setLetterSpacing(.14f);
        t.setAllCaps(true);
        return t;
    }

    static TextView heading(MainActivity a,String label) {
        TextView t=a.text(label,27.2f,true);
        t.setLetterSpacing(-.04f);

        return t;
    }
}
