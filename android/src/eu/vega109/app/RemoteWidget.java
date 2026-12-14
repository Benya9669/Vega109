package eu.vega109.app;

import android.app.PendingIntent;
import android.appwidget.AppWidgetManager;
import android.appwidget.AppWidgetProvider;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.widget.RemoteViews;

/** Both widgets show the active remote session, never an independent music client. */
public final class RemoteWidget extends AppWidgetProvider {
    public static final class Expanded extends AppWidgetProvider {
        @Override public void onUpdate(Context c, AppWidgetManager manager, int[] ids) {
            render(c,manager,ids,true);
        }
    }

    @Override public void onUpdate(Context c, AppWidgetManager manager, int[] ids) {
        render(c,manager,ids,false);
    }

    static Intent activity(Context c) {
        return new Intent(c,MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK
                | Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
    }

    static PendingIntent open(Context c) {
        return PendingIntent.getActivity(c,0,activity(c),PendingIntent.FLAG_IMMUTABLE);
    }

    static PendingIntent send(Context c,String action) {
        return PendingIntent.getService(c,0,new Intent(c,RemoteService.class).setAction(action)
                .setData(android.net.Uri.parse("vega-control:"+RemoteService.controlId)),
                PendingIntent.FLAG_IMMUTABLE);
    }

    static void update(Context c) {
        AppWidgetManager manager=AppWidgetManager.getInstance(c);
        render(c,manager,manager.getAppWidgetIds(new ComponentName(c,RemoteWidget.class)),false);
        render(c,manager,manager.getAppWidgetIds(new ComponentName(c,Expanded.class)),true);
    }

    private static int id(Context c,String name) {
        return c.getResources().getIdentifier(name,"id",c.getPackageName());
    }

    private static void render(Context c,AppWidgetManager manager,int[] ids,boolean expanded) {
        if(ids.length!=0) manager.updateAppWidget(ids,views(c,expanded));
    }

    static RemoteViews views(Context c,boolean expanded) {
        String action=RemoteService.widgetAction;
        boolean external="stop".equals(action);
        int layout=c.getResources().getIdentifier(expanded?"widget_large":"widget","layout",c.getPackageName());
        RemoteViews v=new RemoteViews(c.getPackageName(),layout);
        int name=id(c,"song");
        v.setTextViewText(name,RemoteService.widgetTitle);
        v.setOnClickPendingIntent(name,open(c));
        for(String key:new String[]{"previous","toggle","next"}) {
            int target=id(c,key);
            boolean center="toggle".equals(key);
            if(center) {
                String icon=external?"stop":"pause".equals(action)?"pause":"play";
                v.setImageViewResource(target,c.getResources().getIdentifier("vega_"+icon,"drawable",c.getPackageName()));
                v.setContentDescription(target,action.isEmpty()?"Открыть Vega":external?
                        "Остановить":"pause".equals(action)?"Пауза":"Играть");
            }
            v.setBoolean(target,"setEnabled",center || !external);
            v.setOnClickPendingIntent(target,action.isEmpty()?open(c):send(c,center?action:key));
        }
        if(expanded) {
            int source=id(c,"input_name");
            v.setTextViewText(source,RemoteService.widgetInput);
            v.setOnClickPendingIntent(source,open(c));
            boolean muted=RemoteService.widgetMuted;
            int volume=RemoteService.widgetVolume;
            v.setTextViewText(id(c,"mute"),volume<0?"Звук":muted?"Без звука":volume+" %");
            v.setContentDescription(id(c,"mute"),muted?"Включить звук":"Выключить звук");
            for(String key:new String[]{"quieter","mute","louder"}) {
                String command=muted && "mute".equals(key)?"unmute":key;
                v.setOnClickPendingIntent(id(c,key),volume<0?open(c):send(c,command));
            }
        }
        return v;
    }
}
