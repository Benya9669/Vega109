package eu.vega109.app;

import android.app.PendingIntent;
import android.os.Build;
import android.service.quicksettings.Tile;
import android.service.quicksettings.TileService;

/** Visible only while the system listens. Reuses the existing remote session. */
public final class RemoteTile extends TileService {
    private final Runnable refresh=this::render;
    private PendingIntent command;

    @Override public void onStartListening() {
        super.onStartListening();
        RemoteService.tileRefresh=refresh;
        render();
    }

    @Override public void onStopListening() {
        if(RemoteService.tileRefresh==refresh) RemoteService.tileRefresh=null;
        command=null;
        super.onStopListening();
    }

    private void render() {
        Tile tile=getQsTile();
        if(tile==null) return;
        String action=RemoteService.widgetAction;
        command=action.isEmpty()?null:RemoteWidget.send(this,action);
        String label=action.isEmpty()?"Открыть пульт":"stop".equals(action)?"Остановить":
                "pause".equals(action)?"Пауза":"Играть";
        tile.setLabel("Вега 109");
        if(Build.VERSION.SDK_INT>=29) tile.setSubtitle(label);
        tile.setContentDescription("Вега 109 · "+label);
        tile.setState("pause".equals(action)||"stop".equals(action)?Tile.STATE_ACTIVE:Tile.STATE_INACTIVE);
        tile.updateTile();
    }

    @SuppressWarnings("deprecation")
    @Override public void onClick() {
        super.onClick();
        PendingIntent selected=command;
        if(selected!=null) {
            try { selected.send(); }
            catch(PendingIntent.CanceledException unavailable) { render(); }
            return;
        }
        if(Build.VERSION.SDK_INT>=34) startActivityAndCollapse(RemoteWidget.open(this));
        else startActivityAndCollapse(RemoteWidget.activity(this));
    }
}
