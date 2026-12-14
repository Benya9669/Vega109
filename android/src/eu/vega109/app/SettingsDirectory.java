package eu.vega109.app;

import android.text.TextUtils;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import java.util.ArrayList;
import java.util.List;
import org.json.JSONObject;

import static eu.vega109.app.MainActivity.*;

final class SettingsDirectory {
    private final MainActivity a;
    private final ScrollView scroll;
    private final LinearLayout index;
    private final Button back;
    private final List<View> panels = new ArrayList<>();
    private final TextView dac, hifi, eq, bt, cloud, smb, music, dav;
    private final View cloudRow, cloudPanel, davPanel, davRow, btRow, smbRow, btPanel, smbPanel;
    private int lastScroll;

    SettingsDirectory(MainActivity activity, LinearLayout host, ScrollView scroll, LinearLayout output,
                      LinearLayout processing, LinearLayout equalizer, LinearLayout receiver,
                      LinearLayout nextcloud, LinearLayout nas, LinearLayout webdav, LinearLayout display, LinearLayout access,
                      LinearLayout integrations, LinearLayout diagnostics) {
        this.a = activity;
        this.scroll = scroll;
        index = a.column();
        host.addView(index);
        back = RemoteChrome.small(a,a.button("Все настройки",this::goBack));
        back.setCompoundDrawables(RemoteChrome.drawable(a,"back",18,BLUE),null,null,null);
        back.setCompoundDrawablePadding(a.dp(8));
        back.setVisibility(View.GONE);
        host.addView(back,3,new LinearLayout.LayoutParams(-2,a.dp(42)));
        row(group("Первый запуск"),"diagnostic","Быстрая настройка","Выход, источник и проверка звука",null);
        LinearLayout sound = group("Звук");
        dac = row(sound,"usb","USB-ЦАП","Подключите USB-ЦАП",output);
        hifi = row(sound,"hifi","Hi-Fi","Обработка звука",processing);
        eq = row(sound,"eq","Эквалайзер","8 полос и пресеты",equalizer);
        LinearLayout inputs = group("Источники");
        bt = row(inputs,"bt","Bluetooth","Сопряжение и кодеки",receiver);
        btPanel=receiver;
        btRow=inputs.getChildAt(inputs.getChildCount()-1);
        music = row(inputs,"radio","Эфир","Радио, подкасты, входы и будильник",null);
        cloud = row(inputs,"cloud","Nextcloud Music","Настроить подключение",nextcloud);
        cloudRow=inputs.getChildAt(inputs.getChildCount()-1);
        cloudPanel=nextcloud;
        davPanel=webdav;
        smb = row(inputs,"folder","SMB / NAS","Сетевая папка",nas);
        smbPanel=nas;
        smbRow=inputs.getChildAt(inputs.getChildCount()-1);
        dav = row(inputs,"cloud","WebDAV","Облачная папка",webdav);
        davRow = inputs.getChildAt(inputs.getChildCount()-1);
        if(a.state().has("yandex") && a.moduleEnabled("yandex"))
            row(inputs,"cloud","Яндекс Музыка","Вход, поиск и плейлисты",null);
        row(group("Интерфейс"),"display","Экран плеера","Подсветка, затухание и ночной режим",display);
        LinearLayout system = group("Система");
        row(system,"inputs","Модули","Выбор источников и служб",null);
        row(system,"link","Обновления","Версия и выпуски GitHub",null);
        row(system,"diagnostic","Система и копии","Настройки звука и перезапуск",null);
        row(system,"lock","Доступ","Пароль и выход",access);
        row(system,"link","Интеграции","Home Assistant и индексация",integrations);
        row(system,"diagnostic","Диагностика","Состояние и отчёт",diagnostics);
    }

    private LinearLayout group(String name) {
        TextView title=RemoteChrome.eyebrow(a,name.toUpperCase(java.util.Locale.ROOT));
        title.setPadding(a.dp(4),a.dp(18),0,a.dp(10));
        index.addView(title);
        LinearLayout list=a.column();
        list.setBackground(RemoteChrome.round(a,0xff1d2427,12,0xff3e484a));
        index.addView(list);
        return list;
    }

    private TextView row(LinearLayout list,String icon,String title,String hint,View panel) {
        if(panel!=null) {
            panels.add(panel);
            panel.setVisibility(View.GONE);
        }
        if(list.getChildCount()>0) {
            View line = new View(a);
            line.setBackgroundColor(0x15ffffff);
            list.addView(line,-1,1);
        }
        LinearLayout row=a.row();
        row.setGravity(Gravity.CENTER_VERTICAL);
        row.setPadding(a.dp(14),a.dp(12),a.dp(14),a.dp(12));
        row.setMinimumHeight(a.dp(68));
        row.setFocusable(true);
        android.util.TypedValue ripple=new android.util.TypedValue();
        a.getTheme().resolveAttribute(android.R.attr.selectableItemBackground,ripple,true);
        row.setBackgroundResource(ripple.resourceId);
        ImageView glyph=new ImageView(a);
        glyph.setBackground(RemoteChrome.round(a,0xff1b3c39,10,0));
        glyph.setImageDrawable(RemoteChrome.drawable(a,icon,22,BLUE));
        glyph.setScaleType(ImageView.ScaleType.CENTER);
        row.addView(glyph,a.dp(40),a.dp(40));
        LinearLayout copy=a.column();
        copy.setPadding(a.dp(13),0,a.dp(10),0);
        copy.addView(a.text(title,16,true));
        TextView detail=a.text(hint,12,false);
        detail.setSingleLine(true);
        detail.setEllipsize(TextUtils.TruncateAt.END);
        detail.setTextColor(0xffaab8bb);
        detail.setPadding(0,a.dp(4),0,0);
        copy.addView(detail);
        row.addView(copy,new LinearLayout.LayoutParams(0,-2,1));
        ImageView arrow=new ImageView(a);
        arrow.setImageDrawable(RemoteChrome.drawable(a,"chevron",17,MUTED));
        row.addView(arrow,a.dp(17),a.dp(17));
        row.setOnClickListener(v->{
            if("Яндекс Музыка".equals(title)) { new YandexPanel(a).show(); return; }
            if("Быстрая настройка".equals(title)) {
                String[] steps={"1. Подключите USB-ЦАП","2. Выберите источники","3. Проверьте звук"};
                new android.app.AlertDialog.Builder(a).setTitle(title).setItems(steps,(d,i)->{
                    if(i==1) new ConsolePanel(a).manage("Модули");
                    else {
                        lastScroll=scroll.getScrollY();
                        index.setVisibility(View.GONE);
                        back.setVisibility(View.VISIBLE);
                        panels.get(i==0?0:panels.size()-1).setVisibility(View.VISIBLE);
                        scroll.post(()->scroll.scrollTo(0,0));
                    }
                }).setNegativeButton("Закрыть",null).show();
                return;
            }
            if(panel==null) {
                ConsolePanel console=new ConsolePanel(a);
                if("Эфир".equals(title)) console.music(); else console.manage(title);
                return;
            }
            lastScroll=scroll.getScrollY();
            index.setVisibility(View.GONE);
            back.setVisibility(View.VISIBLE);
            panel.setVisibility(View.VISIBLE);
            scroll.post(()->scroll.scrollTo(0,0));
        });
        list.addView(row);
        return detail;
    }

    boolean goBack() {
        if(index.getVisibility()==View.VISIBLE) return false;
        for(View panel:panels) panel.setVisibility(View.GONE);
        back.setVisibility(View.GONE);
        index.setVisibility(View.VISIBLE);
        scroll.post(()->scroll.scrollTo(0,lastScroll));
        return true;
    }

    void update(JSONObject s) {
        cloudRow.setVisibility(a.moduleEnabled("nextcloud")?View.VISIBLE:View.GONE);
        if((!a.moduleEnabled("nextcloud") && cloudPanel.getVisibility()==View.VISIBLE) ||
           (!a.moduleEnabled("webdav") && davPanel.getVisibility()==View.VISIBLE)) goBack();
        btRow.setVisibility(a.moduleEnabled("bluetooth")?View.VISIBLE:View.GONE);
        smbRow.setVisibility(a.moduleEnabled("smb")?View.VISIBLE:View.GONE);
        if ((btRow.getVisibility()==View.GONE && btPanel.getVisibility()==View.VISIBLE) ||
            (smbRow.getVisibility()==View.GONE && smbPanel.getVisibility()==View.VISIBLE)) goBack();
        JSONObject out=object(s,"output"), phone=object(s,"bluetooth"), nc=object(s,"nextcloud");
        dac.setText(value(object(out,"active"),"description","Подключите USB-ЦАП"));
        String mode=object(out,"hifi").optString("mode");
        hifi.setText("direct".equals(mode)?"Прямой выход":"parametric".equals(mode)?
                "Параметрический эквалайзер":"Графический эквалайзер");
        eq.setText(object(out,"equalizer").optBoolean("active")?"8 полос · включён":"8 полос и пресеты");
        String codec=value(phone,"codec","");
        bt.setText(value(object(phone,"connected_device"),"name",phone.optBoolean("connected")?
                "Подключено":"Сопряжение и кодеки")+(codec.isEmpty()?"":" · "+DeviceScreen.codecName(codec)));
        String station=value(object(s,"music"),"label","");
        music.setText(station.isEmpty()?"Радио, подкасты, входы и будильник":station);
        cloud.setText(!nc.optBoolean("configured")?"Настроить подключение":
                "online".equals(nc.optString("status"))?"Подключено":"Проверить подключение");
        davRow.setVisibility(a.moduleEnabled("webdav") && s.has("webdav")?View.VISIBLE:View.GONE);
        JSONObject remote=object(s,"webdav");
        String status=remote.optString("status");
        dav.setText(!remote.optBoolean("configured")?"Облачная папка":"online".equals(status)?"Подключено":
                "error".equals(status)?"Проверить подключение":"Папка сохранена");
        smb.setText(object(s,"smb").optBoolean("mounted")?"Подключено":"Сетевая папка");
    }
}
