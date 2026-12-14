package eu.vega109.app;

import android.app.AlertDialog;
import android.content.Context;
import android.graphics.Color;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.text.InputFilter;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputMethodManager;
import android.widget.AbsListView;
import android.widget.BaseAdapter;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;

import android.widget.HorizontalScrollView;
import static eu.vega109.app.MainActivity.object;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.PopupMenu;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Deque;
import java.util.EnumMap;
import java.util.List;
import java.util.Map;

/** Native catalog and queue views. Data lives in memory for the current connection. */
final class LibraryScreen {
    private static final int PAGE_SIZE = 100;
    private static final int MAX_TRACKS = 5000;
    private static final int WRAP = ViewGroup.LayoutParams.WRAP_CONTENT;
    private static final int MATCH = ViewGroup.LayoutParams.MATCH_PARENT;

    private enum Kind { TRACK, ALBUM, ARTIST, PLAYLIST, FOLDER }

    private enum Catalog {
        ALL("Все в индексе", "/api/collection?view=all", "items", Kind.TRACK, true),
        HISTORY("Недавние", "/api/collection?view=history", "items", Kind.TRACK, true),
        STARS("Избранное", "/api/collection?view=favorites", "items", Kind.TRACK, true),
        TOP("Часто слушаю", "/api/collection?view=top", "items", Kind.TRACK, true),
        TRACKS("Все треки", "/api/library/tracks", "items", Kind.TRACK, true),
        ALBUMS("Альбомы", "/api/library/albums", "items", Kind.ALBUM, true),
        ARTISTS("Исполнители", "/api/library/artists", "items", Kind.ARTIST, true),
        PLAYLISTS("Плейлисты", "/api/library/playlists", "items", Kind.PLAYLIST, false),
        DAV_TRACKS("Все треки", "/api/webdav/tracks", "items", Kind.TRACK, true),
        DAV_FOLDER("Папки", "/api/webdav/browse?path=", "tracks", Kind.TRACK, false),
        USB_TRACKS("Все треки", "/api/usb/tracks", "items", Kind.TRACK, true),
        USB_FOLDER("Папки", "/api/usb/browse?path=", "tracks", Kind.TRACK, false),
        SMB_TRACKS("Все треки", "/api/smb/tracks", "items", Kind.TRACK, true),
        SMB_FOLDER("Папки", "/api/smb/browse?path=", "tracks", Kind.TRACK, false),
        SEARCH("Поиск", "/api/library/search?q=", "tracks", Kind.TRACK, false),
        ALBUM("Альбом", "/api/library/albums/", "tracks", Kind.TRACK, false),
        ARTIST("Исполнитель", "/api/library/artists/", "albums", Kind.ALBUM, false),
        PLAYLIST("Плейлист", "/api/library/playlists/", "tracks", Kind.TRACK, false);

        final String label;
        final String endpoint;
        final String key;
        final Kind kind;
        final boolean paged;

        Catalog(String label, String endpoint, String key, Kind kind, boolean paged) {
            this.label = label;
            this.endpoint = endpoint;
            this.key = key;
            this.kind = kind;
            this.paged = paged;
        }
    }

    private static final class Entry {
        final Kind kind;
        final JSONObject data;

        Entry(Kind kind, JSONObject data) {
            this.kind = kind;
            this.data = data;
        }

        String title() {
            return data.optString(kind == Kind.TRACK ? "title" : "name", "Без названия");
        }
    }

    private static final class Page {
        final Catalog catalog;
        final String argument;
        final String title;
        final List<Entry> rows = new ArrayList<>();
        int offset;
        int folderCount;
        boolean loaded;
        boolean loading;
        boolean more;
        String error;
        JSONObject metadata;
        final List<Integer> searchRows=new ArrayList<>();
        int firstVisible;
        int top;

        Page(Catalog catalog, String argument, String title) {
            this.catalog = catalog;
            this.argument = argument;
            this.title = title;
        }

        String endpoint() {
            String path = catalog.endpoint + (catalog.endpoint.startsWith("/api/collection")?"&q=":"") + Uri.encode(argument);
            return catalog.paged ? path + (path.contains("?") ? "&offset=" : "?offset=") + offset + "&limit=" + PAGE_SIZE : path;
        }
    }

    private final MainActivity activity;
    private final boolean queue;
    private final LinearLayout root;
    private final ListView list;
    private final RowAdapter adapter = new RowAdapter();
    private HorizontalScrollView localTabs;
    private TextView mount;
    private final TextView status;
    private final Button retry;
    private final Button more;
    private final Deque<Page> history = new ArrayDeque<>();
    private final List<Entry> queueRows = new ArrayList<>();

    private Page page = new Page(Catalog.TRACKS, "", Catalog.TRACKS.label);
    private boolean files, usb, dav, hasDav;
    private String davRevision="";
    private Button davButton,davIndex,airButton,ymButton;
    private String usbRevision="";
    private Button usbButton, usbIndex, smbIndex, cloudIndex;
    private boolean opened;
    private boolean libraryBusy;
    private Button nextcloudButton;
    private Button smbButton;
    private Button backButton;
    private Button collectionButton;
    private LinearLayout searchRow;
    private LinearLayout catalogTabs, sources, indexActions, detailBox, recovery;
    private Button localButton, find, settings, reconnect, clearSearch;
    private TextView eyebrow,indexStatus,queueCount;
    private boolean local,changingQuery,disconnected;
    private final boolean compact;
    private String currentKey="";
    private Page displayedDetail;
    private final Runnable liveSearch=this::searchNextcloud;
    private final EnumMap<Catalog, Button> categoryButtons = new EnumMap<>(Catalog.class);
    private EditText searchField;
    private TextView heading;
    private Button clearButton;

    private boolean queueLoading;
    private boolean queueBusy;
    private boolean queueDirty;
    private long queueRevision = -1;
    private long observedRevision = -1;
    private int queueIndex = -1;
    private String queueError;

    LibraryScreen(MainActivity activity, boolean queue) {
        this.activity = activity;
        this.queue = queue;
        compact=activity.getResources().getConfiguration().screenHeightDp<540;
        root = activity.column();
        root.setPadding(activity.dp(9), activity.dp(9), activity.dp(9), 0);
        root.setBackground(RemoteChrome.backdrop(activity,false));

        if (queue) {
            LinearLayout header = activity.row();
            header.setGravity(Gravity.CENTER_VERTICAL);
            LinearLayout copy=activity.column();
            copy.addView(RemoteChrome.eyebrow(activity,"Следующее"),MATCH,activity.dp(16));
            heading=RemoteChrome.heading(activity,"Очередь");
            copy.addView(heading,MATCH,activity.dp(38));
            copy.setPadding(0,0,0,activity.dp(6));
            header.addView(copy,new LinearLayout.LayoutParams(0,WRAP,1));
            queueCount=activity.text("",16,false);
            queueCount.setTextColor(MainActivity.MUTED);
            header.addView(queueCount);
            header.setPadding(0,0,0,activity.dp(20));
            clearButton = activity.button("Очистить", this::confirmClear);
            RemoteChrome.small(activity,clearButton);
            header.addView(clearButton, new LinearLayout.LayoutParams(WRAP, WRAP));
            root.addView(header);
        } else {
            buildCatalogControls();
        }

        status = activity.text("", 14, false);
        status.setTextColor(MainActivity.MUTED);
        status.setPadding(0, activity.dp(8), 0, activity.dp(8));
        status.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        root.addView(status);

        retry = activity.button("Повторить", () -> {
            if (queue) loadQueue();
            else loadPage(page);
        });
        root.addView(retry);

        list = new ListView(activity);
        list.setDivider(new android.graphics.drawable.ColorDrawable(0xff30363a));
        list.setDividerHeight(activity.dp(1));
        if (queue) {
            enableQueueDrag();
        } else {
            // The toolbar and detail panel scroll with the results like the Web document.
            LinearLayout controls=activity.column();
            while(root.getChildCount()>0) {
                View item=root.getChildAt(0);
                root.removeViewAt(0);
                controls.addView(item);
            }
            list.addHeaderView(controls,null,true);
            list.setVerticalScrollBarEnabled(false);
            list.setHeaderDividersEnabled(false);
            list.setItemsCanFocus(true);
            AbsListView.OnScrollListener paging = new AbsListView.OnScrollListener() {
                public void onScrollStateChanged(AbsListView v, int state) {}
                public void onScroll(AbsListView v,int first,int visible,int count) {
                    if (page != null && page.more && !page.loading && page.error == null &&
                        visible > 0 && v == resultsView() && count > 0 && first + visible >= count-3) {
                        Page target = page;
                        v.post(() -> {
                            if (page == target && target.error == null && target.more &&
                                    v.getLastVisiblePosition() >= v.getCount()-4) loadPage(target);
                        });
                    }
                }
            };
            list.setOnScrollListener(paging);
        }
        list.setClipToPadding(false);
        more = activity.button("Показать ещё", () -> loadPage(page));
        if(!queue) {
            FrameLayout footer=new FrameLayout(activity);
            footer.addView(more,new FrameLayout.LayoutParams(MATCH,WRAP));
            list.addFooterView(footer,null,false);
            list.setFooterDividersEnabled(false);
        }
        list.setAdapter(adapter);
        list.setOnItemClickListener((parent, view, position, id) -> {
            if(position>=list.getHeaderViewsCount() && id>=0 && id<rows().size()) openRow((int)id);
        });
        root.addView(list,new LinearLayout.LayoutParams(MATCH,0,1));
    }

    void reserveMini(boolean visible) {
        int pad=visible?activity.dp(68):0;
        if(list.getPaddingBottom()!=pad) list.setPadding(0,0,0,pad);
    }

    View view() {
        if (!opened) {
            opened = true;
            if (queue) loadQueue();
            else loadPage(page);
        }
        return root;
    }

    void update(JSONObject state) {
        if (!queue) {
            JSONObject t=object(object(state,"player"),"track");
            String key=t.optString("source")+"/"+t.optString("id");
            if(!key.equals(currentKey)) { currentKey=key; adapter.notifyDataSetChanged(); }
            indexStatus.setText(state.optString("index_status",""));
            indexStatus.setVisibility(local && indexStatus.length()>0?View.VISIBLE:View.GONE);
            JSONObject remote=object(state,"webdav");
            boolean cloud=activity.moduleEnabled("nextcloud");
            nextcloudButton.setVisibility(cloud?View.VISIBLE:View.GONE);
            cloudIndex.setVisibility(cloud?View.VISIBLE:View.GONE);
            boolean configured=activity.moduleEnabled("webdav") && remote.optBoolean("configured");
            if(configured!=hasDav) layoutSources(configured);
            boolean hasSmb=activity.moduleEnabled("smb");
            smbButton.setVisibility(hasSmb?View.VISIBLE:View.GONE);
            smbIndex.setVisibility(hasSmb?View.VISIBLE:View.GONE);
            if((!hasSmb && files && !usb && !dav) || (!cloud && !files && !local) ||
               (usb && !activity.moduleEnabled("usb")) || (dav && !configured)) {
                openCatalog(Catalog.HISTORY);
                return;
            }
            davIndex.setVisibility(configured?View.VISIBLE:View.GONE);
            if(!davRevision.equals(remote.optString("revision"))) {
                davRevision=remote.optString("revision");
                if(dav) openCatalog(configured?Catalog.DAV_FOLDER:Catalog.TRACKS);
                else if(local && opened) showPage(new Page(page.catalog,page.argument,page.title));
            }
            JSONObject drive=object(state,"usb");
            usbButton.setVisibility(activity.moduleEnabled("usb") && state.has("usb")?View.VISIBLE:View.GONE);
            usbIndex.setVisibility(activity.moduleEnabled("usb") && drive.optBoolean("mounted")?View.VISIBLE:View.GONE);
            String revision=drive.optString("revision");
            if(!usbRevision.equals(revision)) {
                usbRevision=revision;
                if(usb) openCatalog(Catalog.USB_FOLDER);
                else if(local && opened) showPage(new Page(page.catalog,page.argument,page.title));
            }
            if(opened) availability();
            return;
        }
        long revision = state.optLong("queue_revision", -1);
        if (revision < 0) return;
        boolean changed = revision != observedRevision;
        observedRevision = revision;
        JSONObject player = state.optJSONObject("player");
        boolean indexChanged = false;
        if (revision == queueRevision && player != null) {
            int index = player.optInt("index", -1);
            indexChanged = index != queueIndex;
            queueIndex = index;
        }
        if (changed) queueDirty = revision != queueRevision;
        if (opened && changed && queueDirty) loadQueue();
        else if (opened && (changed || indexChanged)) render();
    }

    private void enableQueueDrag() {
        Object marker = new Object();
        list.setOnItemLongClickListener((parent,view,from,id) -> {
            if (!queueReady()) return false;
            long revision = queueRevision;
            list.setOnDragListener((v,e) -> {
                if (e.getLocalState() != marker) return false;
                int y = (int)e.getY();
                if (e.getAction() == android.view.DragEvent.ACTION_DRAG_LOCATION) {
                    int edge = activity.dp(32);
                    if (y < edge || y > v.getHeight()-edge)
                        list.smoothScrollBy(y < edge ? -edge : edge,90);
                } else if (e.getAction() == android.view.DragEvent.ACTION_DROP) {
                    int to = list.pointToPosition((int)e.getX(), y);
                    if (to >= 0 && to != from)
                        editRow(revision,"/api/queue/move",MainActivity.json("from",from,"to",to));
                }
                return true;
            });
            return view.startDrag(android.content.ClipData.newPlainText("queue",""),
                    new View.DragShadowBuilder(view), marker, 0);
        });
    }

    boolean goBack() {
        if (queue || history.isEmpty()) return false;
        boolean wasSearch=page.catalog==Catalog.SEARCH;
        page = history.pop();
        if(wasSearch) setQuery("");
        if (page.loaded || page.loading || page.error != null) render();
        else loadPage(page);
        resultsView().setSelectionFromTop(page.firstVisible, page.top);
        return true;
    }

    private void buildCatalogControls() {
        LinearLayout tools=activity.row(), labels=activity.column();
        eyebrow=RemoteChrome.eyebrow(activity,"Nextcloud Music");
        labels.addView(eyebrow,MATCH,activity.dp(16));
        heading=RemoteChrome.heading(activity,"Библиотека");
        labels.addView(heading,MATCH,activity.dp(38));
        labels.setPadding(0,0,0,activity.dp(6));
        tools.addView(labels,new LinearLayout.LayoutParams(0,WRAP,1));
        backButton=activity.button("‹ Назад",this::goBack);
        backButton.setBackgroundColor(Color.TRANSPARENT);
        backButton.setTypeface(activity.regular);
        backButton.setPadding(activity.dp(4),0,0,0);
        backButton.setTextSize(12.48f);
        backButton.setTextColor(MainActivity.MUTED);
        backButton.setGravity(Gravity.START|Gravity.TOP);
        backButton.setMinHeight(activity.dp(40));
        backButton.setMinimumHeight(activity.dp(40));
        Button refresh=activity.button("",()->showPage(new Page(page.catalog,page.argument,page.title)));
        refresh.setBackground(RemoteChrome.round(activity,0xff191e20,23,0xff444d50));
        refresh.setContentDescription("Обновить библиотеку");
        RemoteChrome.icon(activity,refresh,"refresh",19,MainActivity.MUTED);
        tools.addView(refresh,new LinearLayout.LayoutParams(activity.dp(44),activity.dp(44)));
        tools.setPadding(0,0,0,activity.dp(20));
        root.addView(tools);
        sources=activity.column();
        nextcloudButton=activity.button("NEXTCLOUD",()->openCatalog(Catalog.TRACKS));
        usbButton=activity.button("USB",()->openCatalog(Catalog.USB_FOLDER));
        smbButton=activity.button("SMB",()->openCatalog(Catalog.SMB_FOLDER));
        localButton=activity.button("МОЯ\nМУЗЫКА",()->openCatalog(Catalog.HISTORY));
        davButton=activity.button("WEBDAV",()->openCatalog(Catalog.DAV_FOLDER));
        ymButton=activity.button("Я.МУЗЫКА",()->new YandexPanel(activity).show());
        airButton=activity.button("ЭФИР",()->new ConsolePanel(activity).music());
        layoutSources(object(activity.state(),"webdav").optBoolean("configured"));
        sources.setPadding(0,0,0,activity.dp(14));
        root.addView(sources);
        searchRow=activity.row();
        searchRow.setPadding(0,activity.dp(10),0,activity.dp(6));
        searchField=activity.field("Треки, альбомы, исполнители");
        searchField.setCompoundDrawables(RemoteChrome.drawable(activity,"search",18,MainActivity.MUTED),null,null,null);
        searchField.setCompoundDrawablePadding(activity.dp(10));
        searchField.setHintTextColor(MainActivity.MUTED);
        searchField.setPadding(activity.dp(15),0,activity.dp(55),0);
        searchField.setFilters(new InputFilter[]{new InputFilter.LengthFilter(200)});
        searchField.setImeOptions(EditorInfo.IME_ACTION_SEARCH);
        searchField.setOnEditorActionListener((view,actionId,event)->{
            if(actionId!=EditorInfo.IME_ACTION_SEARCH) return false;
            search(); return true;
        });
        searchField.addTextChangedListener(new android.text.TextWatcher(){
            public void beforeTextChanged(CharSequence t,int i,int count,int after) {}
            public void onTextChanged(CharSequence t,int start,int before,int count) {}
            public void afterTextChanged(android.text.Editable t) {
                searchField.removeCallbacks(liveSearch);
                clearSearch.setVisibility(t.length()==0?View.GONE:View.VISIBLE);
                if(!files && !local && !changingQuery) searchField.postDelayed(liveSearch,350);
            }
        });
        FrameLayout searchBox=new FrameLayout(activity);
        searchBox.addView(searchField,new FrameLayout.LayoutParams(MATCH,WRAP));
        searchRow.addView(searchBox,new LinearLayout.LayoutParams(0,WRAP,1));
        find=activity.button("Найти",this::search);
        find.setTextSize(14.4f);
        clearSearch=activity.button("×",()->{
            setQuery("");
            search();
        });
        clearSearch.setContentDescription("Очистить поиск");
        clearSearch.setBackgroundColor(Color.TRANSPARENT);
        clearSearch.setTextSize(22);
        clearSearch.setPadding(0,0,0,0);
        clearSearch.setVisibility(View.GONE);
        FrameLayout.LayoutParams cross=new FrameLayout.LayoutParams(activity.dp(44),activity.dp(44),Gravity.CENTER_VERTICAL|Gravity.END);
        cross.rightMargin=activity.dp(14);
        searchBox.addView(clearSearch,cross);
        root.addView(searchRow);
        catalogTabs=activity.column();
        LinearLayout categories=null;
        int cell=0;
        for(Catalog c:new Catalog[]{Catalog.TRACKS,Catalog.ALBUMS,Catalog.ARTISTS,Catalog.PLAYLISTS,
                Catalog.SMB_FOLDER,Catalog.SMB_TRACKS,Catalog.USB_FOLDER,Catalog.USB_TRACKS,Catalog.DAV_FOLDER,Catalog.DAV_TRACKS,Catalog.HISTORY,Catalog.STARS,Catalog.TOP,Catalog.ALL}) {
            boolean personal=c.endpoint.startsWith("/api/collection");
            if(cell++%2==0 && (!personal || c==Catalog.HISTORY)) {
                categories=activity.row();
                if(personal) {
                    localTabs=new HorizontalScrollView(activity);
                    localTabs.setHorizontalScrollBarEnabled(false);
                    localTabs.addView(categories);
                    catalogTabs.addView(localTabs);
                } else catalogTabs.addView(categories);
            }
            Button b=activity.button(c.label,()->openCatalog(c));
            b.setSingleLine(true);
            b.setTextSize(13.12f);
            int pad=activity.dp(personal?14:0);
            b.setPadding(pad,0,pad,0);
            LinearLayout.LayoutParams cellSize=new LinearLayout.LayoutParams(personal?WRAP:0,activity.dp(37),personal?0:1);
            if(categories.getChildCount()>0) cellSize.leftMargin=activity.dp(3);
            if(c==Catalog.ARTISTS || c==Catalog.PLAYLISTS) cellSize.topMargin=activity.dp(2);
            categories.addView(b,cellSize);
            categoryButtons.put(c,b);
            if(c==Catalog.SMB_TRACKS) {
                mount=activity.text("/mnt/vega-smb",11.2f,false);
                mount.setTextColor(0xffa89684);
                mount.setPadding(activity.dp(18),0,0,0);
                categories.addView(mount);
            }
        }
        root.addView(catalogTabs);
        root.addView(find);
        root.addView(backButton,new LinearLayout.LayoutParams(WRAP,WRAP));
        indexActions=activity.row();
        for(String source:new String[]{"nextcloud","smb","usb","webdav"}) {
            Button b=activity.button("Обновить индекс "+RemoteChrome.libraryName(source),
                ()->libraryAction("/api/collection/index",MainActivity.json("source",source),"Индексация запущена"));
            RemoteChrome.small(activity,b);
            LinearLayout.LayoutParams size=new LinearLayout.LayoutParams(0,WRAP,1);
            if(indexActions.getChildCount()>0) size.leftMargin=activity.dp(6);
            b.setPadding(activity.dp(5),0,activity.dp(5),0);
            if("nextcloud".equals(source)) cloudIndex=b;
            if("smb".equals(source)) smbIndex=b;
            if("usb".equals(source)) usbIndex=b;
            if("webdav".equals(source)) davIndex=b;
            indexActions.addView(b,size);
        }
        indexActions.setPadding(0,activity.dp(12),0,activity.dp(12));
        root.addView(indexActions);
        indexStatus=activity.text("",12,false);
        root.addView(indexStatus);
        detailBox=activity.column();
        root.addView(detailBox);
        collectionButton=refresh;
        refresh.setOnLongClickListener(v->{
            if(!hasTracks()) return false;
            showCollectionMenu();
            return true;
        });
        recovery=activity.row();
        settings=activity.button("Настроить",activity::settingsPage);
        reconnect=activity.button("Подключить заново",()->activity.post("/api/smb/reconnect",
                MainActivity.json(),result->activity.refreshRemote(()->openCatalog(Catalog.SMB_FOLDER)),activity::notifyError));
        recovery.addView(settings);
        recovery.addView(reconnect);
        root.addView(recovery);
    }

    private void layoutSources(boolean configured) {
        hasDav=configured;
        boolean ym=activity.state().has("yandex") && activity.moduleEnabled("yandex");
        boolean split=(configured||ym) && activity.getResources().getConfiguration().screenWidthDp<640;
        localButton.setText(configured?"МОЯ МУЗЫКА":"МОЯ\nМУЗЫКА");
        sources.removeAllViews();
        LinearLayout row=activity.row();
        sources.addView(row);
        for(Button b:new Button[]{nextcloudButton,smbButton,usbButton,davButton,ymButton,localButton,airButton}) {
            if(b.getParent()!=null) ((LinearLayout)b.getParent()).removeView(b);
            if((b==davButton && !configured)||(b==ymButton && !ym)) continue;
            if(split && row.getChildCount()==3 && sources.getChildCount()==1) {
                row=activity.row();
                row.setPadding(0,activity.dp(6),0,0);
                sources.addView(row);
            }
            b.setTextSize(10.56f);
            b.setPadding(0,0,0,0);
            b.setLetterSpacing(.08f);
            float weight=split?1:b==nextcloudButton?1.55f:b==localButton?1.2f:1f;
            LinearLayout.LayoutParams size=new LinearLayout.LayoutParams(0,activity.dp(46),weight);
            if(row.getChildCount()>0) size.leftMargin=activity.dp(6);
            row.addView(b,size);
        }
    }

    private static boolean isFolder(Catalog catalog) {
        return catalog==Catalog.SMB_FOLDER || catalog==Catalog.USB_FOLDER || catalog==Catalog.DAV_FOLDER;
    }

    private Catalog folderCatalog() {
        return dav?Catalog.DAV_FOLDER:usb?Catalog.USB_FOLDER:Catalog.SMB_FOLDER;
    }

    void browse(int choice) { openCatalog(choice==4 ? Catalog.DAV_FOLDER : choice==3 ? Catalog.USB_FOLDER : choice==2 ? Catalog.SMB_FOLDER : Catalog.TRACKS); }

    private void openCatalog(Catalog catalog) {
        usb=catalog==Catalog.USB_FOLDER || catalog==Catalog.USB_TRACKS;
        dav=catalog==Catalog.DAV_FOLDER || catalog==Catalog.DAV_TRACKS;
        files=dav || usb || catalog==Catalog.SMB_FOLDER || catalog==Catalog.SMB_TRACKS;
        local=catalog.endpoint.startsWith("/api/collection");
        history.clear();
        setQuery("");
        showPage(new Page(catalog,"",catalog.label));
    }

    private void setQuery(String text) {
        searchField.removeCallbacks(liveSearch);
        changingQuery=true;
        searchField.setText(text);
        changingQuery=false;
    }

    private void search() {
        InputMethodManager keyboard=(InputMethodManager)activity.getSystemService(Context.INPUT_METHOD_SERVICE);
        if(keyboard!=null) keyboard.hideSoftInputFromWindow(searchField.getWindowToken(),0);
        searchField.clearFocus();
        searchField.removeCallbacks(liveSearch);
        if(local) showPage(new Page(page.catalog,searchField.getText().toString().trim(),page.title));
        else searchNextcloud();
    }

    private void searchNextcloud() {
        if(files||local) return;
        String q=searchField.getText().toString().trim();
        boolean searching=page.catalog==Catalog.SEARCH;
        if(q.length()<2) {
            if(searching) {
                goBack();
                setQuery(q);
                searchField.setSelection(q.length());
            }
            return;
        }
        Page result=new Page(Catalog.SEARCH,q,"Поиск");
        if(searching) showPage(result);
        else pushPage(result);
    }

    private void pushPage(Page next) {
        searchField.removeCallbacks(liveSearch);
        AbsListView current = resultsView();
        page.firstVisible = current.getFirstVisiblePosition();
        View first = current.getChildAt(0);
        page.top = first == null ? 0 : first.getTop();
        history.push(page);
        showPage(next);
    }

    private void showPage(Page next) {
        page = next;
        loadPage(next);
        list.setSelectionFromTop(0,0);
    }

    private boolean showsAlbums() {
        return !queue && (page.catalog == Catalog.ALBUMS || page.catalog == Catalog.ARTIST);
    }

    private AbsListView resultsView() {
        return list;
    }

    private void loadPage(Page target) {
        if (target.loading) return;
        if (usb && !object(activity.state(),"usb").optBoolean("mounted")) {
            if(page==target) render();
            return;
        }
        target.loading = true;
        target.error = null;
        if (page == target) render();
        activity.get(target.endpoint(), data -> {
            Catalog catalog = target.catalog;
            target.metadata=data;
            JSONArray items = data.optJSONArray(catalog.key);
            if (items == null) {
                failPage(target, "Вега вернула некорректный список");
                return;
            }
            if (isFolder(catalog)) append(target.rows, data.optJSONArray("dirs"), Kind.FOLDER);
            if(isFolder(catalog)) target.folderCount=target.rows.size();
            append(target.rows, items, catalog.kind);
            if (catalog == Catalog.SEARCH) {
                append(target.rows, data.optJSONArray("albums"), Kind.ALBUM);
                append(target.rows, data.optJSONArray("artists"), Kind.ARTIST);
                // Only search mixes track rows and two-column album rows.
                for(int i=0;i<target.rows.size();i++) {
                    target.searchRows.add(i);
                    if(target.rows.get(i).kind==Kind.ALBUM && i+1<target.rows.size()
                            && target.rows.get(i+1).kind==Kind.ALBUM) i++;
                }
            }
            target.loaded = true;
            target.loading = false;
            int count = items.length();
            target.offset += count;
            target.more = catalog.paged && count > 0 && data.optBoolean("has_more");
            if (page == target) render();
        }, error -> failPage(target, error));
    }

    private void failPage(Page target, String error) {
        target.loading = false;
        target.error = error;
        if (page == target) render();
    }

    private static void append(List<Entry> rows, JSONArray data, Kind kind) {
        if (data == null) return;
        for (int i = 0; i < data.length(); i++) {
            JSONObject item = data.optJSONObject(i);
            String key = kind == Kind.FOLDER ? "path" : "id";
            if (item != null && !item.optString(key, "").isEmpty()) rows.add(new Entry(kind, item));
        }
    }

    private List<Entry> rows() {
        return queue ? queueRows : page.rows;
    }

    private void render() {
        String error = queue ? queueError : page.error;
        boolean loading = queue ? queueLoading : page.loading;
        boolean isEmpty = rows().isEmpty();
        String empty = queue ? "Очередь пуста" : "Ничего не найдено";
        String message = error != null ? error : loading ? "Загрузка…" : isEmpty ? empty : "";
        status.setText(message);
        status.setVisibility(message.isEmpty() ? View.GONE : View.VISIBLE);
        retry.setVisibility(error == null ? View.GONE : View.VISIBLE);
        more.setVisibility(!queue && page.more && !page.loading && page.error == null
                ? View.VISIBLE : View.GONE);
        if (queue) {
            queueCount.setText(countLabel(queueRows.size(),"трек")+"  ");
            clearButton.setEnabled(!isEmpty && queueReady());
        } else {
            boolean searching=page.catalog==Catalog.SEARCH;
            boolean detail=!history.isEmpty() && !searching;
            activity.style(nextcloudButton,!files && !local);
            activity.style(usbButton,usb);
            activity.style(smbButton,files && !usb && !dav);
            activity.style(davButton,dav);
            activity.style(localButton,local);
            eyebrow.setText(local?"Моя музыка":dav?"WebDAV":usb?"USB-накопитель":files?"SMB / NAS":"Nextcloud Music");
            searchField.setHint(local?"Поиск по коллекции":"Треки, альбомы, исполнители");
            searchRow.setVisibility(!files?View.VISIBLE:View.GONE);
            find.setVisibility(local?View.VISIBLE:View.GONE);
            sources.setVisibility(View.VISIBLE);
            backButton.setVisibility(detail && !files?View.VISIBLE:View.GONE);
            LinearLayout toolbar=(LinearLayout)searchRow.getParent();
            boolean searchFirst=toolbar.indexOfChild(searchRow)<toolbar.indexOfChild(catalogTabs);
            if(local==searchFirst) {
                toolbar.removeView(searchRow);
                toolbar.addView(searchRow,toolbar.indexOfChild(catalogTabs)+(local?1:0));
            }
            indexActions.setVisibility(local?View.VISIBLE:View.GONE);
            indexStatus.setVisibility(local && indexStatus.length()>0?View.VISIBLE:View.GONE);
            catalogTabs.setVisibility(detail && compact?View.GONE:View.VISIBLE);
            Catalog selected=history.isEmpty()?page.catalog:history.peekLast().catalog;
            for(Map.Entry<Catalog, Button> item:categoryButtons.entrySet()) {
                Catalog c=item.getKey();
                Button b=item.getValue();
                boolean visible=local?c.endpoint.startsWith("/api/collection"):
                        dav?(c==Catalog.DAV_FOLDER||c==Catalog.DAV_TRACKS):
                        usb?(c==Catalog.USB_FOLDER||c==Catalog.USB_TRACKS):
                        files?(c==Catalog.SMB_FOLDER||c==Catalog.SMB_TRACKS):
                        c.endpoint.startsWith("/api/library");
                b.setVisibility(visible?View.VISIBLE:View.GONE);
                activity.style(b,selected==c);
                if(selected==c) activity.skin(b);
                else { b.setBackgroundColor(Color.TRANSPARENT); b.setTextColor(MainActivity.MUTED); }
            }
            mount.setText(dav?"WebDAV · только чтение":"/mnt/vega-smb");
            mount.setVisibility(files && !usb?View.VISIBLE:View.GONE);
            localTabs.setVisibility(local?View.VISIBLE:View.GONE);
            catalogTabs.setPadding(0,0,0,activity.dp(local?14:files?17:35));
            searchField.setCompoundDrawables(local?null:RemoteChrome.drawable(activity,"search",18,MainActivity.MUTED),null,null,null);
            searchField.getLayoutParams().height=activity.dp(local?46:48);
            searchRow.setPadding(0,0,0,activity.dp(local?10:11));
            renderDetail();
            availability();
            list.setDividerHeight(showsAlbums()?0:activity.dp(1));
        }
        adapter.notifyDataSetChanged();
    }

    private void availability() {
        JSONObject data=object(activity.state(),dav?"webdav":usb?"usb":files?"smb":"nextcloud");
        boolean missing=!local && data.has("configured") && !data.optBoolean("configured");
        boolean offline=files && !dav && !missing && data.has("status") && !"online".equals(data.optString("status"));
        boolean restored=disconnected && !missing && !offline;
        disconnected=missing||offline;
        recovery.setVisibility(disconnected && !usb?View.VISIBLE:View.GONE);
        if(restored && !page.loading && page.error==null) {
            status.setVisibility(page.rows.isEmpty()?View.VISIBLE:View.GONE);
            status.setText(page.rows.isEmpty()?"Ничего не найдено":"");
        }
        settings.setText(dav?"Настроить WebDAV":files?"Настроить SMB":"Настроить Nextcloud");
        reconnect.setVisibility(offline?View.VISIBLE:View.GONE);
        if(missing||offline) {
            status.setVisibility(View.VISIBLE);
            if(usb) status.setText(offline?"Подключите выбранный USB-накопитель. Папки появятся автоматически.":
                    "USB-библиотека не настроена. На плате выберите раздел через sudo vega-usb enable UUID. Доступ только для чтения.");
            else status.setText(dav?"Подключите WebDAV":offline?"SMB-шара не смонтирована":files?"SMB-библиотека не подключена":"Подключите Nextcloud Music");
        }
    }

    private static String countLabel(int n,String noun) {
        int d=n%100;
        String suffix=d>=11&&d<=14?"ов":n%10==1?"":n%10>=2&&n%10<=4?"а":"ов";
        return n+" "+noun+suffix;
    }

    private void renderDetail() {
        if(displayedDetail==page) return;
        detailBox.removeAllViews();
        displayedDetail=null;
        if(page.metadata==null) return;
        displayedDetail=page;
        if(page.catalog==folderCatalog()) {
            LinearLayout row=activity.row();
            HorizontalScrollView path=new HorizontalScrollView(activity);
            LinearLayout crumbs=activity.row();
            path.addView(crumbs);
            Button home=RemoteChrome.small(activity,activity.button(dav?"WebDAV":usb?"USB":"SMB",()->openCatalog(folderCatalog())));
            home.setPadding(activity.dp(3),0,activity.dp(3),0);
            home.setBackgroundColor(Color.TRANSPARENT);
            home.setTextColor(0xff91d0de);
            crumbs.addView(home);
            JSONArray trail=page.metadata.optJSONArray("breadcrumbs");
            for(int i=0;trail!=null&&i<trail.length();i++) {
                JSONObject dir=trail.optJSONObject(i);
                if(dir==null) continue;
                String uri=dir.optString("path");
                crumbs.addView(activity.button("/ "+dir.optString("name"),()->{
                    while(!history.isEmpty() && !page.argument.equals(uri)) goBack();
                }));
            }
            row.addView(path,new LinearLayout.LayoutParams(0,WRAP,1));
            if(hasTracks()) row.addView(RemoteChrome.small(activity,activity.button("▶   Играть папку",()->playCollection(-1))));
            Button refresh=activity.button("",()->collectionButton.performClick());
            refresh.setContentDescription("Обновить папку");
            RemoteChrome.icon(activity,refresh,"refresh",19,MainActivity.MUTED);
            LinearLayout.LayoutParams size=new LinearLayout.LayoutParams(activity.dp(50),activity.dp(36));
            size.leftMargin=activity.dp(6);
            row.addView(refresh,size);
            row.setPadding(0,0,0,activity.dp(20));
            detailBox.addView(row);
            return;
        }
        boolean artist=page.catalog==Catalog.ARTIST, album=page.catalog==Catalog.ALBUM;
        if(!artist&&!album&&page.catalog!=Catalog.PLAYLIST) return;
        JSONObject data=artist?page.metadata:object(page.metadata,album?"album":"playlist");
        LinearLayout row=activity.row();
        row.setPadding(0,0,0,activity.dp(30));
        FrameLayout tile=new FrameLayout(activity);
        View fallback=new View(activity);
        fallback.setBackground(new PlayerScreen.RecordSleeve());
        tile.addView(fallback);
        ImageView cover=new ImageView(activity);
        cover.setScaleType(ImageView.ScaleType.CENTER_CROP);
        tile.addView(cover);
        int size=activity.dp(compact?60:108);
        row.addView(tile,new LinearLayout.LayoutParams(size,size));
        bindCover(cover,fallback,new Entry(Kind.ALBUM,data),400);
        LinearLayout copy=activity.column();
        copy.setPadding(activity.dp(24),0,0,0);
        TextView kind=RemoteChrome.eyebrow(activity,artist?"Исполнитель":album?"Альбом":"Плейлист");
        kind.setTextColor(MainActivity.MUTED);
        kind.setTextSize(12.8f);
        copy.addView(kind,MATCH,activity.dp(19));
        copy.addView(new View(activity),MATCH,activity.dp(12));
        TextView name=activity.text(data.optString("name",page.title),25.6f,true);
        name.setLetterSpacing(-.04f);
        name.setLineSpacing(activity.dp(8),1);
        name.setPadding(0,activity.dp(4),0,activity.dp(4));
        name.setMaxLines(2);
        name.setEllipsize(TextUtils.TruncateAt.END);
        copy.addView(name);
        String who=data.optString(album?"artist":"owner","");
        if(data.optInt("year")>0) who+=" · "+data.optInt("year");
        TextView stats=activity.text((who.isEmpty()?"":who+" · ")+countLabel(page.rows.size(),artist?"альбом":"трек"),13,false);
        stats.setTextColor(MainActivity.MUTED);
        stats.setPadding(0,activity.dp(8),0,activity.dp(16));
        copy.addView(stats);
        if(!artist && hasTracks()) {
            Button play=activity.button(album?"▶  Играть альбом":"▶  Играть плейлист",()->playCollection(-1));
            activity.style(play,true);
            play.setText(album?"Играть альбом":"Играть плейлист");
            Button append=activity.button("В очередь",this::appendCollection);
            RemoteChrome.Flow actions=new RemoteChrome.Flow(activity,10);
            for(Button b:new Button[]{play,append}) {
                b.setCompoundDrawables(RemoteChrome.drawable(activity,b==play?"play":"plus",22,
                        b==play?0xff101b1c:MainActivity.MUTED),null,null,null);
                b.setCompoundDrawablePadding(activity.dp(9));
                b.setPadding(activity.dp(20),0,activity.dp(20),0);
                actions.addView(b,WRAP,activity.dp(44));
            }
            copy.addView(actions);
        }
        row.addView(copy,new LinearLayout.LayoutParams(0,WRAP,1));
        detailBox.addView(row);
    }

    private void appendCollection() {
        List<JSONObject> tracks=collectionTracks();
        if(tracks.size()>MAX_TRACKS) activity.notifyError("Можно добавить до 5000 треков за раз");
        else if(!tracks.isEmpty()) addTracks(new JSONArray(tracks),"append");
    }

    private void favorite(Entry entry) {
        Page submitted=page;
        activity.post("/api/collection/favorite",MainActivity.json("track",entry.data),result->{
            if(page==submitted && local) showPage(new Page(page.catalog,page.argument,page.title));
            Toast.makeText(activity,"Избранное обновлено",Toast.LENGTH_SHORT).show();
        },activity::notifyError);
    }

    private boolean hasTracks() {
        // All pages put tracks before search matches or after SMB folders.
        return !page.rows.isEmpty() && (page.rows.get(0).kind == Kind.TRACK
                || page.rows.get(page.rows.size() - 1).kind == Kind.TRACK);
    }

    private void openRow(int position) {
        if (position < 0 || position >= rows().size()) return;
        if (queue) {
            queueAction("/api/queue/play-index", MainActivity.json("index", position));
            return;
        }
        Entry entry = page.rows.get(position);
        String id = entry.data.optString("id", "");
        switch (entry.kind) {
            case TRACK:
                playCollection(position);
                break;
            case ALBUM:
                pushPage(new Page(Catalog.ALBUM, id, entry.title()));
                break;
            case ARTIST:
                pushPage(new Page(Catalog.ARTIST, id, entry.title()));
                break;
            case PLAYLIST:
                pushPage(new Page(Catalog.PLAYLIST, id, entry.title()));
                break;
            case FOLDER:
                pushPage(new Page(folderCatalog(), entry.data.optString("path"), entry.title()));
                break;
        }
    }

    private List<JSONObject> collectionTracks() {
        List<JSONObject> tracks = new ArrayList<>();
        for (Entry entry : page.rows) {
            if (entry.kind == Kind.TRACK) tracks.add(entry.data);
        }
        return tracks;
    }

    private void playCollection(int rowIndex) {
        List<JSONObject> tracks = collectionTracks();
        if (tracks.isEmpty()) return;
        int index = rowIndex < 0 ? 0 : tracks.indexOf(page.rows.get(rowIndex).data);
        if (index < 0) return;
        int start = tracks.size() > MAX_TRACKS ? Math.max(0, index - MAX_TRACKS / 2) : 0;
        List<JSONObject> selection = tracks.subList(start, Math.min(tracks.size(), start + MAX_TRACKS));
        libraryAction("/api/queue/play", MainActivity.json("tracks", new JSONArray(selection),
                "index", index - start), null);
    }

    private void selectTracks(Entry first) {
        // Preserve playlist duplicates and freeze ordering while more pages load.
        List<Entry> tracks=new ArrayList<>();
        for(Entry entry:page.rows) if(entry.kind==Kind.TRACK) tracks.add(entry);
        if(!tracks.contains(first)) return;
        List<Integer> positions=new ArrayList<>();
        for(int i=0;i<tracks.size();i++) positions.add(i);
        java.util.Set<Integer> chosen=new java.util.HashSet<>();
        chosen.add(tracks.indexOf(first));
        LinearLayout panel=activity.column();
        int pad=activity.dp(16);
        panel.setPadding(pad,pad,pad,pad);
        TextView heading=activity.text("Выбрать несколько",18,true);
        android.app.Dialog dialog=new android.app.Dialog(activity);
        dialog.requestWindowFeature(android.view.Window.FEATURE_NO_TITLE);
        dialog.setContentView(panel);
        panel.setBackground(RemoteChrome.surface(activity));
        LinearLayout top=activity.row();
        top.addView(heading,new LinearLayout.LayoutParams(0,-2,1));
        top.addView(RemoteChrome.small(activity,activity.button("Закрыть",dialog::dismiss)));
        panel.addView(top);
        TextView label=activity.text("Порядок загруженных треков",13,false);
        label.setTextColor(MainActivity.MUTED);
        label.setPadding(0,activity.dp(12),0,activity.dp(8));
        panel.addView(label);
        android.widget.Spinner order=new android.widget.Spinner(activity);
        order.setAdapter(RemoteChrome.options(activity,new String[]{"Как в списке","По названию","По исполнителю","По альбому"}));
        RemoteChrome.styleSpinner(activity,order);
        panel.addView(order,new LinearLayout.LayoutParams(-1,activity.dp(46)));
        ListView picks=new ListView(activity);
        picks.setChoiceMode(ListView.CHOICE_MODE_MULTIPLE);
        panel.addView(picks,new LinearLayout.LayoutParams(-1,0,1));
        TextView count=activity.text("",14,false);
        panel.addView(count);
        count.setPadding(0,activity.dp(8),0,activity.dp(8));
        count.setTextColor(MainActivity.MUTED);
        Button add=activity.button("В конец очереди",()->{
            if(libraryBusy || chosen.isEmpty() || chosen.size()>MAX_TRACKS) return;
            JSONArray batch=new JSONArray();
            for(int i:positions) if(chosen.contains(i)) batch.put(tracks.get(i).data);
            dialog.dismiss();
            addTracks(batch,"append");
        });
        activity.style(add,true);
        panel.addView(add,new LinearLayout.LayoutParams(-1,-2));
        Runnable update=()->{
            add.setEnabled(!chosen.isEmpty() && chosen.size()<=MAX_TRACKS);
            count.setText(chosen.size()>MAX_TRACKS ? "За раз можно добавить до 5000 треков" :
                    "Выбрано "+chosen.size()+" из "+tracks.size());
        };
        picks.setAdapter(new android.widget.ArrayAdapter<Integer>(activity,
                android.R.layout.simple_list_item_multiple_choice,positions){
            @Override public View getView(int pos,View recycled,android.view.ViewGroup parent){
                android.widget.CheckedTextView row=(android.widget.CheckedTextView)super.getView(pos,recycled,parent);
                Entry entry=tracks.get(positions.get(pos));
                String artist=entry.data.optString("artist","");
                String album=entry.data.optString("album","");
                String title=entry.title();
                android.text.SpannableString caption=new android.text.SpannableString(
                        title+"\n"+artist+(!artist.isEmpty() && !album.isEmpty()?" · ":"")+album);
                caption.setSpan(new android.text.style.ForegroundColorSpan(MainActivity.MUTED),title.length(),
                        caption.length(),android.text.Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
                caption.setSpan(new android.text.style.RelativeSizeSpan(.86f),title.length(),
                        caption.length(),android.text.Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
                row.setText(caption);
                row.setLayoutDirection(View.LAYOUT_DIRECTION_RTL);
                row.setTextDirection(View.TEXT_DIRECTION_FIRST_STRONG_LTR);
                row.setTextAlignment(View.TEXT_ALIGNMENT_TEXT_START);
                row.setGravity(android.view.Gravity.LEFT|android.view.Gravity.CENTER_VERTICAL);
                row.setTextColor(Color.WHITE);
                row.setTypeface(activity.regular);
                row.setTextSize(14);
                row.setSingleLine(false);
                row.setMaxLines(3);
                row.setEllipsize(android.text.TextUtils.TruncateAt.END);
                row.setMinHeight(activity.dp(54));
                return row;
            }
        });
        picks.setOnItemClickListener((parent,view,pos,id)->{
            int i=positions.get(pos);
            if(picks.isItemChecked(pos)) chosen.add(i); else chosen.remove(i);
            update.run();
        });
        java.text.Collator collator=java.text.Collator.getInstance(new java.util.Locale("ru"));
        collator.setStrength(java.text.Collator.PRIMARY);
        order.setOnItemSelectedListener(new android.widget.AdapterView.OnItemSelectedListener(){
            @Override public void onNothingSelected(android.widget.AdapterView<?> parent){}
            @Override public void onItemSelected(android.widget.AdapterView<?> parent,View view,int pos,long id){
                String field=new String[]{"","title","artist","album"}[pos];
                java.util.Collections.sort(positions,(i,j)->{
                    int cmp=field.isEmpty()?0:collator.compare(tracks.get(i).data.optString(field,""),
                            tracks.get(j).data.optString(field,""));
                    return cmp==0?Integer.compare(i,j):cmp;
                });
                picks.clearChoices();
                for(int i=0;i<positions.size();i++) if(chosen.contains(positions.get(i))) picks.setItemChecked(i,true);
                picks.invalidateViews();
                picks.setSelection(0);
            }
        });
        update.run();
        dialog.show();
        android.view.Window window=dialog.getWindow();
        if(window!=null) {
            window.setBackgroundDrawable(new android.graphics.drawable.ColorDrawable(Color.TRANSPARENT));
            window.setLayout(Math.min(activity.dp(490),(int)(activity.getResources().getDisplayMetrics().widthPixels*.94)),
                    Math.min(activity.dp(620),(int)(activity.getResources().getDisplayMetrics().heightPixels*.90)));
        }
    }

    private void showCollectionMenu() {
        PopupMenu menu = new PopupMenu(activity, collectionButton);
        menu.getMenu().add("Играть загруженные треки").setOnMenuItemClickListener(item -> {
            playCollection(-1);
            return true;
        });
        menu.getMenu().add("Добавить загруженные в очередь").setOnMenuItemClickListener(item -> {
            appendCollection();
            return true;
        });
        menu.show();
    }

    private void addTracks(JSONArray tracks, String mode) {
        libraryAction("/api/queue/add", MainActivity.json("tracks", tracks, "mode", mode),
                mode.equals("next") ? "Трек будет следующим" : "Добавлено в очередь");
    }

    private void libraryAction(String path, JSONObject body, String success) {
        if (libraryBusy) return;
        libraryBusy = true;
        activity.post(path, body, data -> {
            libraryBusy = false;
            if ("/api/queue/play".equals(path)) activity.goPlayer();
            if (success != null) Toast.makeText(activity, success, Toast.LENGTH_SHORT).show();
        }, error -> {
            libraryBusy = false;
            activity.notifyError(error);
        });
    }

    private void loadQueue() {
        if (queueLoading || queueBusy) return;
        long requestedRevision = observedRevision;
        queueLoading = true;
        queueError = null;
        render();
        activity.get("/api/queue", data -> {
            queueLoading = false;
            applyQueue(data);
            queueDirty = observedRevision != requestedRevision && observedRevision != queueRevision;
            if (queueDirty && queueError == null) loadQueue();
            else render();
        }, error -> {
            queueLoading = false;
            queueError = error;
            render();
        });
    }

    private void applyQueue(JSONObject data) {
        JSONArray tracks = data.optJSONArray("tracks");
        long revision = data.optLong("revision", -1);
        List<Entry> next = new ArrayList<>();
        append(next, tracks, Kind.TRACK);
        if (revision < 0 || tracks == null || next.size() != tracks.length()) {
            queueError = "Вега вернула некорректную очередь";
            return;
        }
        queueRows.clear();
        queueRows.addAll(next);
        queueRevision = revision;
        queueIndex = data.optInt("index", -1);
    }

    private boolean queueReady() {
        return queueRevision >= 0 && !queueLoading && !queueBusy && !queueDirty && queueError == null;
    }

    private void queueAction(String path, JSONObject body) {
        if (!queueReady()) return;
        long before = observedRevision;
        queueBusy = true;
        render();
        activity.post(path, body, data -> {
            queueBusy = false;
            if (data.has("tracks")) applyQueue(data);
            else queueIndex = data.optInt("index", queueIndex);
            queueDirty = observedRevision != before && observedRevision != queueRevision;
            if (queueDirty && queueError == null) loadQueue();
            else render();
        }, error -> {
            queueBusy = false;
            activity.notifyError(error);
            loadQueue();
        });
    }

    private void confirmClear() {
        long revision = queueRevision;
        new AlertDialog.Builder(activity)
                .setTitle("Очистить очередь?")
                .setNegativeButton("Отмена", null)
                .setPositiveButton("Очистить", (dialog, which) -> {
                    if (revision != queueRevision) {
                        activity.notifyError("Очередь изменилась. Проверьте её перед очисткой.");
                        return;
                    }
                    queueAction("/api/queue/clear", MainActivity.json());
                }).show();
    }

    private void showRowMenu(View anchor, Entry entry, int position) {
        PopupMenu menu = new PopupMenu(activity, anchor);
        if (queue) {
            if (!queueReady()) return;
            long revision = queueRevision;
            menu.getMenu().add("Выше").setEnabled(position > 0).setOnMenuItemClickListener(item ->
                    editRow(revision, "/api/queue/move", MainActivity.json("from", position, "to", position - 1)));
            menu.getMenu().add("Ниже").setEnabled(position + 1 < queueRows.size()).setOnMenuItemClickListener(item ->
                    editRow(revision, "/api/queue/move", MainActivity.json("from", position, "to", position + 1)));
            menu.getMenu().add("Удалить").setOnMenuItemClickListener(item ->
                    editRow(revision, "/api/queue/remove", MainActivity.json("index", position)));
        } else {
            menu.getMenu().add("Играть").setOnMenuItemClickListener(item -> {
                openRow(position);
                return true;
            });
            menu.getMenu().add(entry.data.optBoolean("starred")?"Убрать из избранного":"Изменить избранное").setOnMenuItemClickListener(item -> {
                favorite(entry);
                return true;
            });
            menu.getMenu().add("Выбрать несколько").setOnMenuItemClickListener(item -> {
                selectTracks(entry);
                return true;
            });
            JSONArray track = new JSONArray().put(entry.data);
            menu.getMenu().add("Следующим").setOnMenuItemClickListener(item -> {
                addTracks(track, "next");
                return true;
            });
            menu.getMenu().add("В конец очереди").setOnMenuItemClickListener(item -> {
                addTracks(track, "append");
                return true;
            });
        }
        menu.show();
    }

    private boolean editRow(long revision, String path, JSONObject body) {
        if (revision != queueRevision || !queueReady()) activity.notifyError("Очередь изменилась");
        else queueAction(path, body);
        return true;
    }

    private final class RowAdapter extends BaseAdapter {
        private boolean search() { return !queue && page.catalog==Catalog.SEARCH; }
        int index(int position) { return showsAlbums()?position*2:search()?page.searchRows.get(position):position; }
        @Override public int getCount() { return showsAlbums()?(page.rows.size()+1)/2:search()?page.searchRows.size():rows().size(); }
        @Override public Entry getItem(int position) { return rows().get(index(position)); }
        @Override public long getItemId(int position) { return index(position); }
        @Override public int getViewTypeCount() { return 2; }
        @Override public int getItemViewType(int position) { return showsAlbums()?1:search()?IGNORE_ITEM_VIEW_TYPE:0; }

        @Override public View getView(int position, View recycled, ViewGroup parent) {
            Entry item=getItem(position);
            int i=index(position);
            if(showsAlbums()) {
                AlbumPair pair=recycled==null?new AlbumPair():(AlbumPair)recycled.getTag();
                pair.bind(i);
                return pair.row;
            }
            if(!search()) {
                Row row=recycled==null?new Row():(Row)recycled.getTag();
                row.bind(item,i);
                return row.view;
            }
            LinearLayout block=activity.column();
            if(i==0 || page.rows.get(i-1).kind!=item.kind) {
                String heading=item.kind==Kind.ALBUM?"Альбомы":item.kind==Kind.ARTIST?"Исполнители":"Треки";
                TextView label=activity.text(heading,20,true);
                label.setLetterSpacing(-.04f);
                label.setPadding(0,activity.dp(i==0?4:30),0,activity.dp(15));
                block.addView(label);
            }
            if(item.kind==Kind.ALBUM) {
                AlbumPair albums=new AlbumPair();
                albums.bind(i);
                LinearLayout pair=albums.row;
                block.addView(pair);
            } else {
                Row row=new Row();
                row.bind(item,i);
                block.addView(row.view);
            }
            return block;
        }
    }

    private final class AlbumPair {
        final LinearLayout row=activity.row();
        final AlbumTile[] tiles={new AlbumTile(),new AlbumTile()};
        AlbumPair() {
            row.setTag(this);
            for(AlbumTile tile:tiles) {
                LinearLayout.LayoutParams size=new LinearLayout.LayoutParams(0,WRAP,1);
                if(tile==tiles[0]) size.rightMargin=activity.dp(12);
                row.addView(tile.view,size);
            }
            row.setPadding(0,0,0,activity.dp(15));
        }
        void bind(int start) {
            for(int j=0;j<2;j++) {
                int index=start+j;
                AlbumTile tile=tiles[j];
                boolean present=index<page.rows.size() && page.rows.get(index).kind==Kind.ALBUM;
                tile.view.setVisibility(present?View.VISIBLE:View.INVISIBLE);
                if(present) {
                    tile.bind(page.rows.get(index));
                    tile.view.setOnClickListener(v->openRow(index));
                }
            }
        }
    }

    private void bindCover(ImageView cover, View placeholder, Entry entry, int size) {
        String id = entry.data.isNull("cover_art") ? "" : entry.data.optString("cover_art", "");
        String path = id.isEmpty() ? "" : "/api/cover/" + Uri.encode(id) + "?size=" + size;
        activity.cover(path, cover, placeholder);
    }

    private final class AlbumTile {
        final LinearLayout view = activity.column();
        final TextView title = activity.text("",13.76f,true);
        final TextView subtitle = activity.text("",11.2f,false);
        final TextView placeholder = activity.text("◉", 42, false);
        final ImageView cover = new ImageView(activity);

        AlbumTile() {
            view.setTag(this);
            FrameLayout square = new FrameLayout(activity) {
                @Override
                protected void onMeasure(int widthSpec, int heightSpec) {
                    int height = View.MeasureSpec.getSize(widthSpec);
                    super.onMeasure(widthSpec, View.MeasureSpec.makeMeasureSpec(height, View.MeasureSpec.EXACTLY));
                }
            };
            GradientDrawable edge = new GradientDrawable();
            edge.setColor(MainActivity.PANEL);
            edge.setCornerRadius(activity.dp(3));
            edge.setStroke(activity.dp(1), Color.rgb(81, 89, 92));
            square.setBackground(edge);
            square.setClipToOutline(true);
            square.setPadding(activity.dp(1), activity.dp(1), activity.dp(1), activity.dp(1));
            placeholder.setGravity(Gravity.CENTER);
            placeholder.setTextColor(Color.TRANSPARENT);
            placeholder.setBackground(new PlayerScreen.RecordSleeve());
            placeholder.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
            square.addView(placeholder, new FrameLayout.LayoutParams(MATCH, MATCH));
            cover.setScaleType(ImageView.ScaleType.CENTER_CROP);
            cover.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
            square.addView(cover, new FrameLayout.LayoutParams(MATCH, MATCH));
            view.addView(square, new LinearLayout.LayoutParams(MATCH, WRAP));
            title.setLetterSpacing(-.025f);
            title.setSingleLine();
            title.setEllipsize(TextUtils.TruncateAt.END);
            title.setPadding(activity.dp(2), activity.dp(6), activity.dp(2), 0);
            view.addView(title,MATCH,activity.dp(27));
            subtitle.setLetterSpacing(-.025f);
            title.setSingleLine();
            subtitle.setEllipsize(TextUtils.TruncateAt.END);
            subtitle.setTextColor(MainActivity.MUTED);
            subtitle.setPadding(activity.dp(2), 0, activity.dp(2), 0);
            view.addView(subtitle,MATCH,activity.dp(18));
        }

        void bind(Entry entry) {
            title.setText(entry.title());
            String artist = entry.data.optString("artist", "");
            int year = entry.data.optInt("year");
            subtitle.setText(year <= 0 ? artist : artist.isEmpty() ? String.valueOf(year) : artist + " · " + year);
            bindCover(cover, placeholder, entry, 400);
        }
    }

    private final class Row {
        final LinearLayout view = activity.column();
        final LinearLayout line=activity.row(),keys=activity.row();
        final TextView title = activity.text("",13.76f,true);
        final TextView subtitle = activity.text("",11.2f,false);
        final TextView number = activity.text("",11,false);
        final TextView time = activity.text("",11,false);
        final TextView fallback = activity.text("", 18, true);
        final ImageView cover = new ImageView(activity);
        final Button up,down,actions;
        final boolean narrow=activity.getResources().getConfiguration().screenWidthDp<370;

        private Button control(String label,String glyph) {
            Button b=activity.button("",()->{});
            b.setFocusable(false);
            b.setBackgroundColor(Color.TRANSPARENT);
            b.setContentDescription(label);
            if(!glyph.isEmpty()) RemoteChrome.icon(activity,b,glyph,17,MainActivity.MUTED);
            b.setPadding(0,0,0,0);
            keys.addView(b,new LinearLayout.LayoutParams(activity.dp(narrow?34:40),activity.dp(46)));
            return b;
        }

        Row() {
            view.setTag(this);
            view.addView(line,MATCH,activity.dp(queue?58:54));
            view.setPadding(activity.dp(8),0,activity.dp(8),0);
            number.setGravity(Gravity.CENTER);
            title.setLetterSpacing(-.025f);
            line.addView(number,new LinearLayout.LayoutParams(activity.dp(queue?24:27),WRAP));
            FrameLayout thumb = new FrameLayout(activity);
            fallback.setTextColor(MainActivity.MUTED);
            fallback.setGravity(Gravity.CENTER);
            fallback.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
            thumb.addView(fallback, new FrameLayout.LayoutParams(MATCH, MATCH));
            cover.setScaleType(ImageView.ScaleType.CENTER_CROP);
            cover.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
            thumb.addView(cover, new FrameLayout.LayoutParams(MATCH, MATCH));
            line.addView(thumb, new LinearLayout.LayoutParams(activity.dp(34), activity.dp(34)));
            LinearLayout labels = activity.column();
            labels.setPadding(activity.dp(queue?8:11), 0, activity.dp(4), 0);
            for(TextView t:new TextView[]{title,subtitle}) {
                t.setSingleLine(true);
                t.setEllipsize(TextUtils.TruncateAt.END);
                labels.addView(t,MATCH,activity.dp(t==title?20:17));
            }
            subtitle.setTextColor(MainActivity.MUTED);
            time.setTextColor(MainActivity.MUTED);
            line.addView(labels,new LinearLayout.LayoutParams(0,WRAP,1));
            line.addView(time);
            up=queue?control("Выше","up"):null;
            down=control(queue?"Ниже":"Действия с треком",queue?"down":"more");
            actions=control(queue?"Удалить":"Действия",queue?"trash":"");
            if(queue) line.addView(keys);
            else {
                keys.removeView(actions);
                line.addView(actions);
                line.addView(keys);
                // Keep the entire row tappable even with focusable search controls in the header.
                line.setOnClickListener(v->openRow((Integer)line.getTag()));
            }
        }

        void bind(Entry entry, int position) {
            boolean track=entry.kind==Kind.TRACK;
            boolean current=queue ? position==queueIndex : track && !entry.data.isNull("id")
                    && currentKey.equals(entry.data.optString("source")+"/"+entry.data.optString("id"));
            view.setBackgroundColor(current?0xff1d3535:Color.TRANSPARENT);
            if(!queue) {
                line.setTag(position);
                line.getLayoutParams().height=activity.dp(track?54:63);
                if(track && position>0 && page.rows.get(position-1).kind==Kind.FOLDER) {
                    line.getLayoutParams().height+=activity.dp(16);
                    line.setPadding(0,activity.dp(16),0,0);
                } else line.setPadding(0,0,0,0);
                keys.setVisibility(track?View.VISIBLE:View.GONE);

                line.setOnLongClickListener(track?v->{showRowMenu(v,entry,position);return true;}:null);
            }
            title.setText(entry.title());
            title.setTextColor(current?MainActivity.BLUE:MainActivity.METAL);
            number.setVisibility(track?View.VISIBLE:View.GONE);
            number.setTextColor(current?MainActivity.BLUE:MainActivity.MUTED);
            int num=entry.data.optInt("track");
            number.setText(current?"▶":String.valueOf(queue?position+1:num>0?num:position+1-page.folderCount));
            int duration=entry.data.optInt("duration");
            time.setText(!queue&&track?String.format(java.util.Locale.ROOT,"%d:%02d",duration/60,duration%60):"");
            String description;
            switch (entry.kind) {
                case TRACK:
                    String artist = entry.data.optString("artist", "");
                    String album = entry.data.optString("album", "");
                    description = artist.isEmpty()?album:artist;
                    String source=entry.data.optString("source");
                    if (queue && ("yandex".equals(source) || "smb".equals(source) || "usb".equals(source) || "podcast".equals(source) || "webdav".equals(source))) {
                        description = (description.isEmpty() ? "" : description + " · ") + RemoteChrome.libraryName(source);
                    }
                    break;
                case ALBUM:
                    description = entry.data.optString("artist", "Альбом");
                    break;
                case PLAYLIST:
                    description=countLabel(entry.data.optInt("song_count"),"трек");
                    String owner=entry.data.optString("owner","");
                    if(!owner.isEmpty()) description+=" · "+owner;
                    break;
                case ARTIST:
                    description=countLabel(entry.data.optInt("album_count"),"альбом");
                    break;
                default:
                    description = "Папка";
            }
            subtitle.setText(description);
            subtitle.setVisibility(description.isEmpty() ? View.GONE : View.VISIBLE);
            boolean folder=entry.kind==Kind.FOLDER;
            fallback.setBackground(folder?RemoteChrome.round(activity,0xff29251f,3,0xff483a29):new PlayerScreen.RecordSleeve());
            fallback.setText("");
            fallback.setCompoundDrawables(null,folder?RemoteChrome.drawable(activity,"folder",17,0xffe6c591):null,null,null);
            fallback.setPadding(0,folder?activity.dp(8):0,0,0);
            bindCover(cover,fallback,entry,128);
            down.setVisibility(queue||track?View.VISIBLE:View.GONE);
            if(queue) {
                long rev=queueRevision;
                up.setEnabled(queueReady()&&position>0);
                down.setEnabled(queueReady()&&position+1<queueRows.size());
                actions.setEnabled(queueReady());
                for(Button b:new Button[]{up,down,actions}) b.setAlpha(b.isEnabled()?1f:.3f);
                up.setOnClickListener(v->editRow(rev,"/api/queue/move",MainActivity.json("from",position,"to",position-1)));
                down.setOnClickListener(v->editRow(rev,"/api/queue/move",MainActivity.json("from",position,"to",position+1)));
                actions.setOnClickListener(v->editRow(rev,"/api/queue/remove",MainActivity.json("index",position)));
                actions.setOnLongClickListener(v->{showRowMenu(v,entry,position);return true;});
            } else {
                down.setContentDescription("Действия · "+entry.title());
                down.setOnClickListener(v->showRowMenu(v,entry,position));
                actions.setVisibility(track?View.GONE:View.VISIBLE);
                if(!track) RemoteChrome.icon(activity,actions,"chevron",17,MainActivity.MUTED);
                actions.setContentDescription("Открыть · "+entry.title());
                actions.setOnClickListener(v->openRow(position));
            }
        }
    }
}
