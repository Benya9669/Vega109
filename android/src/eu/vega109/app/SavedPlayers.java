package eu.vega109.app;

import android.content.SharedPreferences;

import java.net.URI;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashSet;
import java.util.Set;

/** Device-local names and sessions, keyed by the exact canonical API origin. */
final class SavedPlayers {
    static final String ACTIVE="server_url";
    private static final String PLAYERS="saved_players";
    private final SharedPreferences prefs;

    SavedPlayers(SharedPreferences preferences) {
        prefs=preferences;
        migrate();
    }

    private Set<String> copy() {
        return new HashSet<>(prefs.getStringSet(PLAYERS,Collections.emptySet()));
    }

    private void migrate() {
        String old=prefs.getString("session_origin","");
        String active=prefs.getString(ACTIVE,"");
        if(old.isEmpty() && (active.isEmpty() || prefs.contains(PLAYERS))) return;
        SharedPreferences.Editor edit=prefs.edit();
        Set<String> players=copy();
        if(!active.isEmpty()) players.add(active);
        if(!old.isEmpty()) {
            players.add(old);
            edit.putString(tokenKey(old),prefs.getString("vega_session",""))
                    .putLong(expiryKey(old),prefs.getLong("session_expires",0))
                    .remove("vega_session").remove("session_origin").remove("session_expires");
        }
        edit.putStringSet(PLAYERS,players).apply();
    }

    static String sealedKey(String origin) { return "biometric/"+origin; }
    static String tokenKey(String origin) { return "session/"+origin; }
    static String expiryKey(String origin) { return "expires/"+origin; }

    // normalize() accepts a missing HTTP port as Vega's 8080. Restore an
    // explicitly requested 80 when round-tripping a canonical HTTP origin.
    static String address(String origin) {
        return origin.startsWith("http://") && URI.create(origin).getPort()==-1 ? origin+":80" : origin;
    }

    String active() { return prefs.getString(ACTIVE,""); }
    String alias(String origin) { return prefs.getString("name/"+origin,""); }

    ArrayList<String> ordered() {
        ArrayList<String> players=new ArrayList<>(copy());
        Collections.sort(players);
        String selected=active();
        if(players.remove(selected)) players.add(0,selected);
        return players;
    }

    void select(String origin) {
        Set<String> players=copy();
        players.add(origin);
        prefs.edit().putStringSet(PLAYERS,players).putString(ACTIVE,origin).apply();
    }

    boolean wifiRetry(String origin) {
        return prefs.getBoolean("wifi/"+origin,origin.startsWith("https://"));
    }

    void edit(String origin,String name,boolean wifi) {
        prefs.edit().putString("name/"+origin,name.trim()).putBoolean("wifi/"+origin,wifi).apply();
    }

    void forget(String origin) {
        Set<String> players=copy();
        players.remove(origin);
        SharedPreferences.Editor edit=prefs.edit().putStringSet(PLAYERS,players)
                .remove("name/"+origin).remove("wifi/"+origin).remove(tokenKey(origin)).remove(expiryKey(origin));
        edit.remove(sealedKey(origin));
        if(origin.equals(active())) edit.remove(ACTIVE);
        edit.apply();
    }
}
