package eu.vega109.app;

import android.text.TextUtils;
import android.view.Gravity;
import android.view.View;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.TextView;

/** Full-window passive player, using the existing output-meter subscription. */
final class AmbientScreen extends LinearLayout {
    final LevelPanel levels;
    final TextView title,artist;
    final ImageView cover;
    final View placeholder;

    AmbientScreen(MainActivity a) {
        super(a);
        int width=getResources().getConfiguration().screenWidthDp;
        int height=getResources().getConfiguration().screenHeightDp;
        int edge=Math.min(width,height);
        boolean wide=width>height;
        int pad=a.dp(Math.round(edge*.06f));
        setPadding(pad,pad,pad,pad);
        setBackgroundColor(0xff0b0e10);
        setOrientation(wide?HORIZONTAL:VERTICAL);
        setGravity(Gravity.CENTER);
        setContentDescription("Закрыть заставку");
        setOnClickListener(v->a.fullscreen(false));

        FrameLayout artwork=new FrameLayout(a) {
            @Override protected void onMeasure(int w,int h) {
                int side=Math.min(MeasureSpec.getSize(w),MeasureSpec.getSize(h));
                int exact=MeasureSpec.makeMeasureSpec(side,MeasureSpec.EXACTLY);
                super.onMeasure(exact,exact);
            }
        };
        FrameLayout slot=new FrameLayout(a);
        slot.addView(artwork,new FrameLayout.LayoutParams(-1,-1,Gravity.CENTER));
        placeholder=new View(a);
        placeholder.setBackground(new PlayerScreen.RecordSleeve());
        artwork.addView(placeholder);
        cover=new ImageView(a);
        cover.setScaleType(ImageView.ScaleType.CENTER_CROP);
        artwork.addView(cover);
        int artHeight=Math.min(a.dp(width)-2*pad,a.dp(Math.round(height*.64f)));
        addView(slot,wide?new LayoutParams(0,-1,2):new LayoutParams(-1,artHeight));

        LinearLayout caption=a.column();
        title=a.text("",Math.max(20,Math.min(44,edge*.05f)),true);
        artist=a.text("",Math.max(15,Math.min(28,edge*.03f)),false);
        artist.setTextColor(0xffaab8bb);
        for(TextView label:new TextView[]{title,artist}) {
            label.setSingleLine(true);
            label.setEllipsize(TextUtils.TruncateAt.END);
            label.setGravity(Gravity.CENTER);
            caption.addView(label,-1,-2);
        }
        artist.setPadding(0,pad/4,0,2*pad/3);
        levels=new LevelPanel(a);
        levels.setClickable(false);
        levels.setImportantForAccessibility(IMPORTANT_FOR_ACCESSIBILITY_NO);
        caption.addView(levels,-1,a.dp(Math.max(54,Math.min((int)(edge*.33f),
                (int)((width-edge*.12f)*(wide?.58f:1)*.215f)))));
        LayoutParams size=wide?new LayoutParams(0,-2,3):new LayoutParams(-1,-2);
        if(wide) size.leftMargin=2*pad/3;
        else size.topMargin=2*pad/3;
        addView(caption,size);
    }
}
