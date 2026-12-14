package eu.vega109.app;

import android.graphics.Canvas;
import android.graphics.Paint;
import android.text.Editable;
import android.text.TextWatcher;
import android.view.View;
import android.widget.AdapterView;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.Spinner;
import android.widget.TextView;
import org.json.JSONArray;
import org.json.JSONObject;
import static eu.vega109.app.MainActivity.*;

/** Draft PEQ preview. The server computes the curve without changing playback. */
final class PeqPlot extends View {
    private final MainActivity a;
    private final Paint pen=new Paint(Paint.ANTI_ALIAS_FLAG);
    private final TextView legend;
    private final EditText[][] editors;
    private static final String[] TYPES={"PK","LS","HS"};
    private final Spinner[] selectors;
    private String plottedTypes="";
    private JSONArray curve;
    private float span;
    private int revision;

    PeqPlot(MainActivity activity, LinearLayout host, EditText[][] fields, Spinner mode, Spinner[] filters) {
        super(activity);
        selectors=filters;
        a=activity;
        editors=fields;
        legend=a.text("",12,false);
        legend.setTextColor(MUTED);
        setBackground(RemoteChrome.round(a,BG,6,0));
        setVisibility(GONE);
        setContentDescription("АЧХ параметрических фильтров");
        String allowed=filters.length>0?"PK, LS, HS, LSC и HSC с Q":"PK";
        EditText paste=a.field("ParametricEQ.txt · "+allowed);
        paste.setSingleLine(false);
        paste.setMinLines(2);
        paste.setMaxLines(5);
        paste.setFilters(new android.text.InputFilter[]{new android.text.InputFilter.LengthFilter(8192)});
        host.addView(a.button("Показать АЧХ",()->preview(mode,null)));
        host.addView(this,-1,a.dp(140));
        host.addView(legend);
        LinearLayout form=a.column();
        host.addView(a.button("Импорт AutoEQ",()->
                form.setVisibility(form.getVisibility()==GONE?VISIBLE:GONE)));
        host.addView(form);
        form.addView(paste);
        TextView hint=a.text("Вставьте фильтры "+allowed+". Запас уровня Vega рассчитывает сама. Импорт заменит поля без изменения звука.",12,false);
        hint.setTextColor(MUTED);
        form.addView(hint);
        form.addView(a.button("Заполнить полосы",()->preview(mode,paste.getText().toString())));
        form.setVisibility(GONE);
        TextWatcher invalidateDraft=new TextWatcher(){
            public void beforeTextChanged(CharSequence text,int start,int count,int after){}
            public void onTextChanged(CharSequence text,int start,int before,int count){}
            public void afterTextChanged(Editable text){
                revision++;
                setVisibility(GONE);
                legend.setText("");
            }
        };
        for(EditText[] row:fields) for(EditText e:row) e.addTextChangedListener(invalidateDraft);
        paste.addTextChangedListener(invalidateDraft);
        for(Spinner selector:selectors) selector.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener(){
            public void onNothingSelected(AdapterView<?> parent){}
            public void onItemSelected(AdapterView<?> parent,View view,int position,long id){
                if(!plottedTypes.equals(types(selectors).toString())){
                    setVisibility(GONE);
                    legend.setText("");
                }
            }
        });
    }

    static int index(String type) {
        return Math.max(0,java.util.Arrays.asList(TYPES).indexOf(type));
    }

    private static JSONArray types(Spinner[] filters) {
        JSONArray values=new JSONArray();
        for(Spinner filter:filters) values.put(TYPES[Math.max(0,filter.getSelectedItemPosition())]);
        return values;
    }

    static void addTypes(JSONObject body,Spinner[] filters) {
        if(filters.length==0) return;
        try { body.put("filter_types",types(filters)); }
        catch(org.json.JSONException error) { throw new IllegalStateException(error); }
    }

    static JSONArray values(EditText[][] fields) {
        JSONArray bands=new JSONArray();
        for(EditText[] row:fields) {
            JSONArray band=new JSONArray();
            for(EditText e:row) {
                double v=Double.parseDouble(e.getText().toString().replace(',','.'));
                if(Double.isNaN(v)||Double.isInfinite(v)) throw new NumberFormatException();
                band.put(Double.valueOf(v));
            }
            bands.put(band);
        }
        return bands;
    }

    private void preview(Spinner mode,String text) {
        final JSONObject body;
        try { body=text==null?json("bands",values(editors)):json("text",text); }
        catch(NumberFormatException e) { a.notifyError("Проверьте значения полос"); return; }
        if(text==null) addTypes(body,selectors);
        String requestedTypes=types(selectors).toString();
        int requested=++revision;
        a.post("/api/output/hifi/preview",body,result->{
            if(requested!=revision || !isAttachedToWindow() || !requestedTypes.equals(types(selectors).toString())) return;
            JSONArray rows=result.optJSONArray("bands");
            curve=result.optJSONArray("curve");
            if(rows==null || rows.length()!=editors.length || curve==null || curve.length()!=151) {
                a.notifyError("Нет данных АЧХ");
                return;
            }
            if(text!=null) {
                for(int i=0;i<rows.length();i++) for(int j=0;j<3;j++)
                    editors[i][j].setText(rows.optJSONArray(i).optString(j));
                JSONArray kinds=result.optJSONArray("filter_types");
                if(kinds!=null) for(int i=0;i<selectors.length;i++)
                    selectors[i].setSelection(index(kinds.optString(i)));
                mode.setSelection(1);
            }
            plottedTypes=types(selectors).toString();
            span=12;
            for(int i=0;i<curve.length();i++) span=Math.max(span,(float)Math.ceil(Math.abs(curve.optDouble(i))));
            legend.setText("Расчёт при 48 кГц · ±"+(int)span+" дБ · запас "+
                    String.format(java.util.Locale.ROOT,"%.1f",result.optDouble("headroom"))+
                    " дБ. Без тонкомпенсации."+(text==null?"":" Проверьте полосы и нажмите «Применить Hi-Fi»."));
            setVisibility(VISIBLE);
            invalidate();
        },a::notifyError);
    }

    @Override protected void onDraw(Canvas c) {
        if(curve==null) return;
        float w=getWidth()-a.dp(28),h=getHeight()-a.dp(40);
        c.translate(a.dp(14),a.dp(12));
        pen.setTextSize(a.dp(11));
        pen.setStrokeWidth(a.dp(1));
        pen.setColor(0xff384449);
        for(int i=0;i<3;i++) c.drawLine(0,h*i/2,w,h*i/2,pen);
        for(int i=1;i<3;i++) c.drawLine(w*i/3,0,w*i/3,h,pen);
        pen.setColor(MUTED);
        c.drawText("20 Гц",0,h+a.dp(17),pen);
        c.drawText("200",w/3-a.dp(9),h+a.dp(17),pen);
        c.drawText("2k",2*w/3-a.dp(5),h+a.dp(17),pen);
        c.drawText("20 кГц",w-a.dp(34),h+a.dp(17),pen);
        pen.setColor(BLUE);
        pen.setStrokeWidth(a.dp(2));
        float last=0;
        for(int i=0;i<=150;i++) {
            float y=h*(.5f-(float)curve.optDouble(i)/(2*span));
            if(i>0)c.drawLine(w*(i-1)/150,last,w*i/150,y,pen);
            last=y;
        }
    }
}
