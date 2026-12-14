package eu.vega109.app;

import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.view.View;
import org.json.JSONArray;
import org.json.JSONObject;

/** Display only the board's monitor readings, never audio from the microphone. */
final class LevelPanel extends View {
    private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private JSONObject frame;
    private boolean spectrum;
    private boolean sensitive;
    private static final int[] LIGHTS={0xfffffefa,0xffffbd66,0xff91ecde};
    private static final int[] SPEEDS={0,60,24};
    private int light, speed;
    private long previous;
    private final double[] peaks=new double[2], bands=new double[13];
    private static final String[] HZ={"63","100","160","250","400","630","1k","1.6k","2.5k","4k","6.3k","10k","14k"};
    private static final float[] MARKS = {.1f,.5f,1,3,5,10,20,50,100};
    private static final int[] POS = {4,10,16,24,28,34,38,44,50};

    LevelPanel(MainActivity activity) {
        super(activity);
        configure(activity);
        paint.setTypeface(activity.regular);
        setContentDescription("Левый и правый каналы. Коснитесь для переключения спектра");
        setOnClickListener(v -> { spectrum = !spectrum; invalidate(); });
    }

    void configure(MainActivity activity) {
        light=LIGHTS[activity.meterLight()];
        speed=SPEEDS[activity.meterFall()];
        previous=0;
    }

    private void read(double[] values,String key,long elapsed) {
        JSONArray raw=frame==null?null:frame.optJSONArray(key);
        for(int i=0;i<values.length;i++) {
            double db=raw==null?-72:raw.optDouble(i,-72);
            values[i]=raw!=null && previous>0 && elapsed>0 && elapsed<800 && speed>0
                    ? Math.max(db,values[i]-speed*elapsed/1000.) : db;
        }
    }

    JSONObject currentFrame() { return frame; }

    void update(JSONObject value) {
        frame=value;
        long now=android.os.SystemClock.elapsedRealtime();
        read(peaks,"peaks",now-previous);
        read(bands,"bands",now-previous);
        previous=value==null?0:now;
        invalidate();
    }
    void setSensitive(boolean value) {
        sensitive = value;
        spectrum = false;
        invalidate();
    }

    @Override protected void onDraw(Canvas canvas) {
        canvas.drawColor(0xff23272a);
        float edge=getResources().getDisplayMetrics().density*3;
        paint.setColor(Color.rgb(17,18,21));
        canvas.drawRect(edge,edge,getWidth()-edge,getHeight()-edge,paint);
        canvas.save();
        canvas.translate(edge,edge);
        canvas.scale((getWidth()-2*edge)/360f,(getHeight()-2*edge)/100f);
        paint.setTextSize(10);
        paint.setColor(0xffc7c9ca);
        JSONArray levels = frame == null ? null : frame.optJSONArray(spectrum ? "bands" : "peaks");
        if (spectrum) {
            paint.setTextAlign(Paint.Align.CENTER);
            canvas.drawText("Hz",180,13,paint);
            for (int i=0; i<HZ.length; i++) {
                paint.setColor(0xffdedede);
                canvas.drawText(HZ[i],21+i*26.5f,92,paint);
                double level = levels == null ? -72 : bands[i];
                for (int j=0; j<12; j++) {
                    paint.setColor(level > -60+j*5 ? light : 0xff203031);
                    canvas.drawRect(11+i*26.5f,74-j*4.65f,31+i*26.5f,77.5f-j*4.65f,paint);
                }
            }
            paint.setTextAlign(Paint.Align.LEFT);
        } else {
            canvas.drawText("left channel", 6, 32, paint);
            canvas.drawText("right channel", 6, 72, paint);
            canvas.drawText("peak level", 306, 32, paint);
            canvas.drawText(frame != null && "unavailable".equals(frame.optString("status"))
                    ? "N/A" : "% FS²", 306, 72, paint);
            canvas.drawRect(69, 13, 71, 87, paint);
            paint.setColor(light);
            paint.setShadowLayer(3,0,0,light==LIGHTS[0]?0xffd5ecff:light);
            paint.setTextAlign(Paint.Align.CENTER);
            for (int j=0; j<MARKS.length; j++) {
                String label = j<2 ? Float.toString(MARKS[j]) : Integer.toString((int)MARKS[j]);
                canvas.drawText(label, 80+POS[j]*4.25f,54,paint);
            }
            paint.setTextAlign(Paint.Align.LEFT);
            for (int i=0;i<2;i++) {
                double db = levels == null ? -72 : peaks[i];
                double power = 100*Math.pow(10,(db+(sensitive?20:0))/10);
                JSONArray held=frame==null?null:frame.optJSONArray("held");
                double peakDb=held==null?db:held.optDouble(i,db);
                double peak=100*Math.pow(10,(Math.max(db,peakDb)+(sensitive?20:0))/10);
                int last=-1;
                paint.setColor(light);
                for (int j=0,n=0;n<=50;n++) {
                    if (n>POS[j]) j++;
                    int start = j==0 ? 0 : POS[j-1];
                    double low = j==0 ? .01 : MARKS[j-1];
                    double ratio = (double)(n-start)/(POS[j]-start);
                    double threshold=low*Math.pow(MARKS[j]/low,ratio);
                    if (peak<threshold) break;
                    last=n;
                    if (power<threshold) continue;
                    canvas.drawRect(79+n*4.25f,22+i*40,81+n*4.25f,37+i*40,paint);
                }
                if (peakDb>=-.1) paint.setColor(0xffff846b);
                if(last>=0) canvas.drawRect(79+last*4.25f,22+i*40,81+last*4.25f,37+i*40,paint);
            }
            paint.clearShadowLayer();
        }
        canvas.restore();
    }
}
