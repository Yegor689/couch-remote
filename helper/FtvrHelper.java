// Couch Remote screen reader. Runs on the TV through app_process, like scrcpy's
// server, with /system/framework/uiautomator.jar on the classpath.
//
// It connects to the accessibility service once (the same way `uiautomator dump`
// does) and then answers "dump" on stdin with one JSON line on stdout listing the
// focusable items on screen. Unlike `uiautomator dump` it stays connected and does
// not wait for the screen to go idle, so each read is fast.
//
// Protocol (one line each way):
//   in:  dump   ->  out: {"pkg":"...","w":1920,"ms":12,"n":[[l,t,r,b,focused,"label","class"],...]}
//   in:  click X Y VW  ->  out: {"found":1,"label":"...","focus":1,"click":1,...}
//   in:  focus X Y VW  ->  the same, but it only moves the highlight (never clicks)
//   in:  xray          ->  System X-Ray's figures (display, memory, network): see Xray.java
//   in:  health        ->  the TV tab's Status (Wi-Fi, memory, storage, uptime): see Xray.java
//   in:  pkg    ->  out: {"pkg":"...","ap":"...","act":"...","awake":true}  (awake: false while the TV sleeps,
//                   null if unknown; ap: the activity's package, which is ahead of pkg while a screen opens)
//   unasked:        {"ev":1}  another screen came up, or the TV went to sleep or woke: ask pkg
//   in:  lit VW X Y [X Y ...]  ->  out: {"lit":[0-255,...],"ms":40}  brightness at points (VW = width they are given in)
//   in:  shot [MAXW] [Q]  ->  out: {"img":"<base64 jpeg>","w":1920,"h":1080,"ms":180}
//   in:  texts  ->  out: {"pkg":"...","w":1920,"t":[[l,t,r,b,inFocused,"text"],...]}  every visible text
//   in:  pw     ->  out: {"pw":1}  while the box that takes the typing is a password box
//   in:  put BASE64 ->  out: {"put":1}  adds the text (UTF-8) at the cursor of the box that takes the typing; 0: it can't
//   in:  quit   ->  exits
// All Android classes are reached by reflection, so this compiles with plain javac.

import java.io.BufferedReader;
import java.io.FileDescriptor;
import java.io.FileOutputStream;
import java.io.InputStreamReader;
import java.io.PrintStream;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.util.ArrayDeque;
import java.util.List;

public final class FtvrHelper {
    private static Object uiAutomation;
    private static Method mRoot, mChildCount, mChild, mBounds, mFocusable, mFocused,
            mVisible, mText, mDesc, mClass, mViewId, mPkg, mRefresh;
    // UiAutomation keeps a node cache that Fire OS's launcher does not keep up to date
    // (reads lag one key press behind), so it is cleared before every read.
    private static Method mClearCache;
    private static Method mClickable, mEnabled, mParent, mPerform;
    private static final int ACTION_FOCUS = 0x1, ACTION_CLICK = 0x10;
    private static Class<?> rectClass;
    private static Field fLeft, fTop, fRight, fBottom;

    /**
     * What the wrapper's connect() does, but with FLAG_DONT_SUPPRESS_ACCESSIBILITY_SERVICES (1):
     * without it Android turns every other accessibility service off while this runs (TalkBack,
     * or the one of another launcher). The wrapper has no way to pass it on this Android.
     */
    private static void connect(Class<?> wrapperClass, Object wrapper) throws Exception {
        Field thread = wrapperClass.getDeclaredField("mHandlerThread");
        Field held = wrapperClass.getDeclaredField("mUiAutomation");
        thread.setAccessible(true);
        held.setAccessible(true);
        Class<?> automation = Class.forName("android.app.UiAutomation");
        Class<?> looper = Class.forName("android.os.Looper");
        java.lang.reflect.Constructor<?> make = automation.getDeclaredConstructor(looper,
                Class.forName("android.app.IUiAutomationConnection"));
        Method connect = automation.getMethod("connect", int.class);
        Object link = Class.forName("android.app.UiAutomationConnection").getDeclaredConstructor().newInstance();
        Object handlerThread = thread.get(wrapper);
        make.setAccessible(true);
        ((Thread) handlerThread).start();
        Object ui = make.newInstance(handlerThread.getClass().getMethod("getLooper").invoke(handlerThread), link);
        connect.invoke(ui, 1);
        held.set(wrapper, ui);
    }

    public static void main(String[] args) throws Exception {
        PrintStream out = new PrintStream(new FileOutputStream(FileDescriptor.out), false, "UTF-8");
        Object wrapper;
        Class<?> wrapperClass;
        try {
            wrapperClass = Class.forName("com.android.uiautomator.core.UiAutomationShellWrapper");
            wrapper = wrapperClass.getConstructor().newInstance();
            try {
                connect(wrapperClass, wrapper);
            } catch (ReflectiveOperationException other) {   // another Android: the plain way
                wrapper = wrapperClass.getConstructor().newInstance();
                wrapperClass.getMethod("connect").invoke(wrapper);
            }
            try {
                wrapperClass.getMethod("setCompressedLayoutHierarchy", boolean.class).invoke(wrapper, true);
            } catch (NoSuchMethodException ignored) {
                // older/newer framework without the option: full hierarchy is fine
            }
            uiAutomation = wrapperClass.getMethod("getUiAutomation").invoke(wrapper);
            bindReflection();
            quietEvents();
        } catch (Throwable t) {
            out.println("{\"err\":" + quote("startup: " + rootCause(t)) + "}");
            out.flush();
            System.exit(1);
            return;
        }
        say(out, "READY");
        watch(out);

        BufferedReader in = new BufferedReader(new InputStreamReader(System.in, "UTF-8"));
        String line;
        while ((line = in.readLine()) != null) {
            line = line.trim();
            if (line.equals("quit")) {
                break;
            }
            String cmd = line.split("\\s+", 2)[0];
            String json;
            try {
                switch (cmd) {
                    case "dump": json = dump(); break;
                    case "texts": json = texts(); break;
                    case "pkg": json = pkg(); break;
                    case "lit": json = lit(line); break;
                    case "click": json = click(line, true); break;
                    case "focus": json = click(line, false); break;
                    case "ime": json = ime(); break;
                    case "pw": json = password(); break;
                    case "put": json = put(line.substring(3).trim()); break;
                    case "shot": json = shot(line); break;
                    case "xray": json = Xray.read(); break;
                    case "health": json = Xray.health(); break;
                    default: continue; // unknown or empty line: no reply
                }
            } catch (Throwable t) {
                json = "{\"err\":" + quote(rootCause(t)) + "}";
            }
            say(out, json);
        }
        try {
            wrapperClass.getMethod("disconnect").invoke(wrapper);
        } catch (Throwable ignored) {
            // exiting anyway
        }
        System.exit(0);
    }

    private static void say(PrintStream out, String line) {
        synchronized (FtvrHelper.class) {   // (two threads write)
            out.println(line);
            out.flush();
        }
    }

    private static volatile boolean windowEvent;

    /**
     * Tells the PC at once when another screen comes up or the TV sleeps or wakes, so that it needn't
     * ask often. Two small questions to Android five times a second (twice while asleep); windows
     * that are no activity of their own (a panel over an app) are told by accessibility events.
     */
    private static void watch(final PrintStream out) {
        try {
            Class<?> listener = Class.forName("android.app.UiAutomation$OnAccessibilityEventListener");
            Object proxy = java.lang.reflect.Proxy.newProxyInstance(listener.getClassLoader(), new Class<?>[] {listener},
                    (self, method, args) -> {
                        switch (method.getName()) {
                            case "onAccessibilityEvent": windowEvent = true; return null;
                            case "hashCode": return System.identityHashCode(self);
                            case "equals": return self == args[0];
                            default: return method.getReturnType() == String.class ? "listener" : null;
                        }
                    });
            uiAutomation.getClass().getMethod("setOnAccessibilityEventListener", listener).invoke(uiAutomation, proxy);
        } catch (Throwable ignored) {
            // the questions below still tell most
        }
        Thread t = new Thread(() -> {
            String was = null;
            while (true) {
                Boolean on = awake();
                boolean asleep = Boolean.FALSE.equals(on);
                String now = asleep ? "asleep" : on + topActivity()[1];
                if (was != null && !now.equals(was) || windowEvent && !asleep) {
                    windowEvent = false;
                    say(out, "{\"ev\":1}");
                }
                was = now;
                try {
                    Thread.sleep(asleep ? 500 : 200);
                } catch (InterruptedException e) {
                    return;
                }
            }
        }, "watch");
        t.setDaemon(true);
        t.start();
    }

    /**
     * While any accessibility client is connected, apps build and send events for every
     * change they draw. We clear the cache and read on demand, so we only subscribe to
     * window changes; apps then skip the rest (Android 9+), leaving more CPU for video.
     */
    private static void quietEvents() {
        try {
            Method get = uiAutomation.getClass().getMethod("getServiceInfo");
            Object info = get.invoke(uiAutomation);
            if (info == null) {
                return;
            }
            info.getClass().getField("eventTypes").setInt(info, 0x20); // TYPE_WINDOW_STATE_CHANGED
            java.lang.reflect.Field flags = info.getClass().getField("flags");
            flags.setInt(info, flags.getInt(info) | 0x40); // FLAG_RETRIEVE_INTERACTIVE_WINDOWS: the keyboard too
            Method set = uiAutomation.getClass().getMethod("setServiceInfo", info.getClass());
            set.invoke(uiAutomation, info);
        } catch (Throwable ignored) {
            // keep the defaults
        }
    }

    /**
     * "shot [MAXW] [QUALITY]": full-resolution screenshot as JPEG, base64 in one JSON line.
     * Taken in-process through the UiAutomation connection we already hold, so it costs
     * one capture plus a JPEG encode (much lighter than `screencap -p`, which makes a PNG).
     */
    private static String shot(String line) throws Exception {
        // Background priority: the video encoder always gets the CPU before a still does.
        Method setPrio = Class.forName("android.os.Process").getMethod("setThreadPriority", int.class);
        setPrio.invoke(null, 10); // THREAD_PRIORITY_BACKGROUND
        try {
            return shotAtLowPriority(line);
        } finally {
            setPrio.invoke(null, 0);
        }
    }

    private static String shotAtLowPriority(String line) throws Exception {
        long start = System.nanoTime();
        String[] parts = line.trim().split("\\s+");
        int maxW = parts.length > 1 ? Integer.parseInt(parts[1]) : 1920;
        int quality = parts.length > 2 ? Integer.parseInt(parts[2]) : 85;
        Object bmp = uiAutomation.getClass().getMethod("takeScreenshot").invoke(uiAutomation);
        if (bmp == null) {
            return "{\"err\":\"screenshot refused\"}";
        }
        Class<?> bc = Class.forName("android.graphics.Bitmap");
        int w = (Integer) bc.getMethod("getWidth").invoke(bmp);
        int h = (Integer) bc.getMethod("getHeight").invoke(bmp);
        Class<?> cfgClass = Class.forName("android.graphics.Bitmap$Config");
        Object argb = cfgClass.getField("ARGB_8888").get(null);
        Object cfg = bc.getMethod("getConfig").invoke(bmp);
        if (cfg == null || !"ARGB_8888".equals(cfg.toString())) {
            // Screenshots come back as hardware bitmaps; copy to memory before encoding.
            Object copy = bc.getMethod("copy", cfgClass, boolean.class).invoke(bmp, argb, false);
            bc.getMethod("recycle").invoke(bmp);
            bmp = copy;
        }
        if (w > maxW) {
            int nh = Math.round((float) h * maxW / w);
            Object scaled = bc.getMethod("createScaledBitmap", bc, int.class, int.class, boolean.class)
                    .invoke(null, bmp, maxW, nh, true);
            bc.getMethod("recycle").invoke(bmp);
            bmp = scaled;
            w = maxW;
            h = nh;
        }
        java.io.ByteArrayOutputStream jpg = new java.io.ByteArrayOutputStream(512 * 1024);
        Class<?> fmtClass = Class.forName("android.graphics.Bitmap$CompressFormat");
        Object jpeg = fmtClass.getField("JPEG").get(null);
        bc.getMethod("compress", fmtClass, int.class, java.io.OutputStream.class).invoke(bmp, jpeg, quality, jpg);
        bc.getMethod("recycle").invoke(bmp);
        String b64 = java.util.Base64.getEncoder().encodeToString(jpg.toByteArray());
        return "{\"img\":\"" + b64 + "\",\"w\":" + w + ",\"h\":" + h
                + ",\"ms\":" + (System.nanoTime() - start) / 1000000 + "}";
    }

    /**
     * "lit VW X Y ...": brightness (0-255) of the screen at each point. Some apps draw
     * their highlight without reporting it to accessibility; the picture always shows it.
     */
    private static String lit(String line) throws Exception {
        long start = System.nanoTime();
        String[] parts = line.trim().split("\\s+");
        int vw = Integer.parseInt(parts[1]);
        Object bmp = uiAutomation.getClass().getMethod("takeScreenshot").invoke(uiAutomation);
        if (bmp == null) {
            return "{\"err\":\"screenshot refused\"}";
        }
        Class<?> bc = Class.forName("android.graphics.Bitmap");
        int w = (Integer) bc.getMethod("getWidth").invoke(bmp);
        int h = (Integer) bc.getMethod("getHeight").invoke(bmp);
        Class<?> cfgClass = Class.forName("android.graphics.Bitmap$Config");
        Object cfg = bc.getMethod("getConfig").invoke(bmp);
        if (cfg == null || !"ARGB_8888".equals(cfg.toString())) {
            // Hardware bitmaps can't be read pixel by pixel; copy to memory first.
            Object copy = bc.getMethod("copy", cfgClass, boolean.class)
                    .invoke(bmp, cfgClass.getField("ARGB_8888").get(null), false);
            bc.getMethod("recycle").invoke(bmp);
            bmp = copy;
        }
        Method getPixel = bc.getMethod("getPixel", int.class, int.class);
        float scale = vw > 0 ? (float) w / vw : 1f;
        StringBuilder sb = new StringBuilder("{\"lit\":[");
        for (int i = 2; i + 1 < parts.length; i += 2) {
            int x = Math.min(w - 1, Math.max(0, Math.round(Integer.parseInt(parts[i]) * scale)));
            int y = Math.min(h - 1, Math.max(0, Math.round(Integer.parseInt(parts[i + 1]) * scale)));
            int c = (Integer) getPixel.invoke(bmp, x, y);
            int luma = (((c >> 16) & 0xff) * 3 + ((c >> 8) & 0xff) * 6 + (c & 0xff)) / 10;
            sb.append(i > 2 ? "," : "").append(luma);
        }
        bc.getMethod("recycle").invoke(bmp);
        return sb.append("],\"ms\":").append((System.nanoTime() - start) / 1000000).append('}').toString();
    }

    private static final long BUSY = 400;   // ms: an app that is starting can take seconds to answer
    private static final java.util.concurrent.ExecutorService asker =
            java.util.concurrent.Executors.newSingleThreadExecutor(r -> {
                Thread t = new Thread(r, "front");
                t.setDaemon(true);
                return t;
            });
    private static java.util.concurrent.Future<String> asked;

    /** The package of the window in front, from the app itself; null: it is too busy to say. */
    private static String window() throws Exception {
        if (asked == null || asked.isDone()) {   // (never more than one question under way)
            asked = asker.submit(() -> {
                for (int i = 0; i < 20; i++) {
                    if (mClearCache != null) {
                        mClearCache.invoke(uiAutomation);
                    }
                    Object root = mRoot.invoke(uiAutomation);
                    if (root != null) {
                        return str(mPkg.invoke(root));
                    }
                    Thread.sleep(25);
                }
                return "";
            });
        }
        try {
            String p = asked.get(BUSY, java.util.concurrent.TimeUnit.MILLISECONDS);
            asked = null;
            return p;
        } catch (java.util.concurrent.TimeoutException busy) {
            return null;
        }
    }

    /**
     * Package of the app in front: one lookup, no tree walk. Also says whether the TV
     * is awake (false while it sleeps; null if unknown). When the app is too busy to answer,
     * Android's own word for it (the activity in front) does, so other questions needn't wait.
     */
    private static String pkg() throws Exception {
        Boolean on = awake();
        String p = Boolean.FALSE.equals(on) ? "" : window();   // a sleeping TV has no window to read
        String[] top = p != null && p.isEmpty() ? NONE : topActivity();
        if (p == null) {
            p = top[0];
        }
        return "{\"pkg\":" + quote(p) + ",\"ap\":" + quote(top[0]) + ",\"act\":" + quote(top[1]) + ",\"awake\":" + on + "}";
    }

    private static final String[] NONE = {"", ""};
    private static Object taskManager;
    private static Method mFocusedTask;

    /**
     * The activity in front: its package, and its class name ("com.amazon.tv.launcher.ui.MainSettingsActivity"):
     * one package can hold several screens (Fire TV's Home and Settings). Empty if Android says no.
     */
    private static synchronized String[] topActivity() {
        try {
            if (mFocusedTask == null) {
                taskManager = Class.forName("android.app.ActivityTaskManager").getMethod("getService").invoke(null);
                mFocusedTask = taskManager.getClass().getMethod("getFocusedRootTaskInfo");
            }
            Object info = mFocusedTask.invoke(taskManager);
            Object top = info == null ? null : info.getClass().getField("topActivity").get(info);
            return top == null ? NONE : new String[] {str(top.getClass().getMethod("getPackageName").invoke(top)),
                    str(top.getClass().getMethod("getClassName").invoke(top))};
        } catch (Throwable t) {
            return NONE;
        }
    }

    private static Object powerManager;
    private static Method mInteractive;

    /** IPowerManager.isInteractive(): true while awake or showing the screensaver. */
    private static synchronized Boolean awake() {
        try {
            if (mInteractive == null) {
                Object binder = Class.forName("android.os.ServiceManager")
                        .getMethod("getService", String.class).invoke(null, "power");
                powerManager = Class.forName("android.os.IPowerManager$Stub")
                        .getMethod("asInterface", Class.forName("android.os.IBinder")).invoke(null, binder);
                mInteractive = powerManager.getClass().getMethod("isInteractive");
            }
            return (Boolean) mInteractive.invoke(powerManager);
        } catch (Throwable t) {
            return null;
        }
    }

    private static void bindReflection() throws Exception {
        mRoot = uiAutomation.getClass().getMethod("getRootInActiveWindow");
        Class<?> node = Class.forName("android.view.accessibility.AccessibilityNodeInfo");
        rectClass = Class.forName("android.graphics.Rect");
        mChildCount = node.getMethod("getChildCount");
        mChild = node.getMethod("getChild", int.class);
        mBounds = node.getMethod("getBoundsInScreen", rectClass);
        mFocusable = node.getMethod("isFocusable");
        mFocused = node.getMethod("isFocused");
        mVisible = node.getMethod("isVisibleToUser");
        mText = node.getMethod("getText");
        mDesc = node.getMethod("getContentDescription");
        mClass = node.getMethod("getClassName");
        mViewId = node.getMethod("getViewIdResourceName");
        mPkg = node.getMethod("getPackageName");
        mRefresh = node.getMethod("refresh");
        mClickable = node.getMethod("isClickable");
        mEnabled = node.getMethod("isEnabled");
        mParent = node.getMethod("getParent");
        mPerform = node.getMethod("performAction", int.class);
        try {
            mClearCache = uiAutomation.getClass().getMethod("clearCache"); // Android 14+
        } catch (NoSuchMethodException e) {
            mClearCache = null; // fall back to refreshing every node we read
        }
        fLeft = rectClass.getField("left");
        fTop = rectClass.getField("top");
        fRight = rectClass.getField("right");
        fBottom = rectClass.getField("bottom");
    }

    /** Fresh root of the active window (cache cleared first), or null. */
    private static Object freshRoot() throws Exception {
        cleared = false;
        if (mClearCache != null) {
            try {
                Object r = mClearCache.invoke(uiAutomation);
                cleared = !(r instanceof Boolean) || (Boolean) r;
            } catch (Throwable ignored) {
                cleared = false;
            }
        }
        Object root = null;
        for (int i = 0; i < 20 && root == null; i++) {
            root = mRoot.invoke(uiAutomation);
            if (root == null) {
                Thread.sleep(25);
            }
        }
        if (root != null && !cleared) {
            mRefresh.invoke(root);
        }
        return root;
    }

    private static boolean cleared;

    private static int[] bounds(Object n, Object rect) throws Exception {
        mBounds.invoke(n, rect);
        return new int[] {fLeft.getInt(rect), fTop.getInt(rect), fRight.getInt(rect), fBottom.getInt(rect)};
    }

    private static String label(Object n) throws Exception {
        String label = str(mText.invoke(n));
        if (label.isEmpty()) {
            label = str(mDesc.invoke(n));
        }
        if (label.isEmpty()) {
            label = str(mViewId.invoke(n));
        }
        return label;
    }

    /** Label of the node, or of the first descendant that has text (tiles often keep it in a child). */
    private static String deepLabel(Object n) throws Exception {
        String own = str(mText.invoke(n));
        if (own.isEmpty()) {
            own = str(mDesc.invoke(n));
        }
        if (!own.isEmpty()) {
            return own;
        }
        ArrayDeque<Object> q = new ArrayDeque<Object>();
        q.add(n);
        for (int seen = 0; !q.isEmpty() && seen < 60; seen++) {
            Object c = q.poll();
            String t = str(mText.invoke(c));
            if (t.isEmpty()) {
                t = str(mDesc.invoke(c));
            }
            if (!t.isEmpty()) {
                return t;
            }
            int count = (Integer) mChildCount.invoke(c);
            for (int i = 0; i < count; i++) {
                Object ch = mChild.invoke(c, i);
                if (ch != null) {
                    q.add(ch);
                }
            }
        }
        return label(n);
    }

    private static String dump() throws Exception {
        long start = System.nanoTime();
        Object root = freshRoot();
        if (root == null) {
            return "{\"err\":\"no active window\"}";
        }
        Object rect = rectClass.getConstructor().newInstance();
        int width = bounds(root, rect)[2];
        StringBuilder sb = new StringBuilder(4096);
        sb.append("{\"pkg\":").append(quote(str(mPkg.invoke(root)))).append(",\"w\":").append(width).append(",\"n\":[");
        boolean first = true;
        ArrayDeque<Object> stack = new ArrayDeque<Object>();
        stack.push(root);
        int visited = 0;
        while (!stack.isEmpty() && visited < 3000) {
            Object n = stack.pop();
            visited++;
            if (!cleared) {
                mRefresh.invoke(n); // re-fetch from the app instead of trusting the cache
            }
            if (!(Boolean) mVisible.invoke(n)) {
                continue; // nothing under an off-screen item is on screen either
            }
            int count = (Integer) mChildCount.invoke(n);
            for (int i = count - 1; i >= 0; i--) {
                Object child = mChild.invoke(n, i);
                if (child != null) {
                    stack.push(child);
                }
            }
            if (!(Boolean) mFocusable.invoke(n)) {
                continue;
            }
            int[] r = bounds(n, rect);
            if (r[2] <= r[0] || r[3] <= r[1]) {
                continue;
            }
            if (!first) {
                sb.append(',');
            }
            first = false;
            sb.append('[').append(r[0]).append(',').append(r[1]).append(',').append(r[2]).append(',').append(r[3])
                    .append(',').append((Boolean) mFocused.invoke(n) ? 1 : 0)
                    .append(',').append(quote(deepLabel(n))).append(',').append(quote(str(mClass.invoke(n)))).append(']');
        }
        sb.append("],\"ms\":").append((System.nanoTime() - start) / 1000000).append('}');
        return sb.toString();
    }

    /**
     * "texts": every visible piece of text or description on screen, in reading order of the
     * tree, with whether it sits inside the highlighted (focused) item. Scripts use it to
     * find things by name and to wait for them.
     */
    private static String texts() throws Exception {
        Object root = freshRoot();
        if (root == null) {
            return "{\"err\":\"no active window\"}";
        }
        Object rect = rectClass.getConstructor().newInstance();
        int width = bounds(root, rect)[2];
        StringBuilder sb = new StringBuilder(4096);
        sb.append("{\"pkg\":").append(quote(str(mPkg.invoke(root)))).append(",\"w\":").append(width).append(",\"t\":[");
        boolean first = true;
        ArrayDeque<Object[]> stack = new ArrayDeque<Object[]>();
        stack.push(new Object[] {root, Boolean.FALSE});
        int visited = 0;
        while (!stack.isEmpty() && visited < 3000) {
            Object[] e = stack.pop();
            Object n = e[0];
            visited++;
            if (!cleared) {
                mRefresh.invoke(n);
            }
            if (!(Boolean) mVisible.invoke(n)) {
                continue;
            }
            boolean inFocus = (Boolean) e[1] || (Boolean) mFocused.invoke(n);
            int count = (Integer) mChildCount.invoke(n);
            for (int i = count - 1; i >= 0; i--) {
                Object child = mChild.invoke(n, i);
                if (child != null) {
                    stack.push(new Object[] {child, inFocus});
                }
            }
            String t = str(mText.invoke(n));
            if (t.isEmpty()) {
                t = str(mDesc.invoke(n));
            }
            if (t.trim().isEmpty()) {
                continue;
            }
            int[] r = bounds(n, rect);
            if (r[2] <= r[0] || r[3] <= r[1]) {
                continue;
            }
            if (!first) {
                sb.append(',');
            }
            first = false;
            sb.append('[').append(r[0]).append(',').append(r[1]).append(',').append(r[2]).append(',').append(r[3])
                    .append(',').append(inFocus ? 1 : 0).append(',').append(quote(t)).append(']');
        }
        return sb.append("]}").toString();
    }

    /**
     * "click X Y VW": press whatever is under (X, Y) of a VW-wide picture of the screen,
     * the way Switch Access and Voice Access do: give the item input focus (so the TV's
     * highlight moves there) and send it ACTION_CLICK. Reports what happened, so the PC can
     * press OK itself when the item only took focus.
     * "focus X Y VW" does the same without any click: it only moves the highlight.
     */
    private static String click(String line, boolean press) throws Exception {
        long start = System.nanoTime();
        String[] parts = line.trim().split("\\s+");
        double x = Double.parseDouble(parts[1]), y = Double.parseDouble(parts[2]);
        double vw = parts.length > 3 ? Double.parseDouble(parts[3]) : 0;
        Object root = freshRoot();
        if (root == null) {
            return "{\"err\":\"no active window\"}";
        }
        Object rect = rectClass.getConstructor().newInstance();
        int width = bounds(root, rect)[2];
        if (vw > 0 && width > 0) {
            x = x * width / vw;
            y = y * width / vw;
        }
        // Smallest visible item under the point that can be clicked or focused.
        Object best = null;
        long bestArea = Long.MAX_VALUE;
        ArrayDeque<Object> stack = new ArrayDeque<Object>();
        stack.push(root);
        int visited = 0;
        while (!stack.isEmpty() && visited < 3000) {
            Object n = stack.pop();
            visited++;
            if (!cleared) {
                mRefresh.invoke(n);
            }
            if (!(Boolean) mVisible.invoke(n)) {
                continue;
            }
            int count = (Integer) mChildCount.invoke(n);
            for (int i = count - 1; i >= 0; i--) {
                Object child = mChild.invoke(n, i);
                if (child != null) {
                    stack.push(child);
                }
            }
            int[] r = bounds(n, rect);
            if (x < r[0] || x >= r[2] || y < r[1] || y >= r[3]) {
                continue;
            }
            if (!(Boolean) mEnabled.invoke(n)) {
                continue;
            }
            if (!(Boolean) mClickable.invoke(n) && !(Boolean) mFocusable.invoke(n)) {
                continue;
            }
            long area = (long) (r[2] - r[0]) * (r[3] - r[1]);
            if (area > 0 && area <= bestArea) {
                best = n;
                bestArea = area;
            }
        }
        if (best == null) {
            return "{\"found\":0,\"ms\":" + (System.nanoTime() - start) / 1000000 + "}";
        }
        int[] r = bounds(best, rect);
        String name = deepLabel(best);
        boolean focusable = (Boolean) mFocusable.invoke(best);
        boolean wasFocused = (Boolean) mFocused.invoke(best);
        boolean focusOk = wasFocused;
        if (focusable && !wasFocused && (Boolean) mPerform.invoke(best, ACTION_FOCUS)) {
            mRefresh.invoke(best);   // check the highlight really landed: some lists accept and ignore it
            focusOk = (Boolean) mFocused.invoke(best);
        }
        boolean clickOk = false;
        // With the highlight on the item the caller presses OK, as the remote would: Fire OS lists
        // (Settings, for one) report an accessibility click as done and then ignore it.
        // Items that can't take the highlight get a real click, or a clickable parent does.
        // "focus" (press false) only moves the highlight: never a click.
        Object target = focusOk || !press ? null : best;
        for (int up = 0; up < 4 && target != null; up++) {
            if ((Boolean) mClickable.invoke(target)) {
                clickOk = (Boolean) mPerform.invoke(target, ACTION_CLICK);
                if (clickOk) {
                    break;
                }
            }
            target = mParent.invoke(target);
        }
        return "{\"found\":1,\"label\":" + quote(name) + ",\"r\":[" + r[0] + "," + r[1] + "," + r[2] + "," + r[3]
                + "],\"w\":" + width + ",\"focus\":" + (focusOk ? 1 : 0) + ",\"click\":" + (clickOk ? 1 : 0)
                + ",\"ms\":" + (System.nanoTime() - start) / 1000000 + "}";
    }

    /** Action keys of the TV's on-screen keyboard, most wanted first. */
    private static final String[] IME_ACTIONS = {"Next", "Go", "Search", "Done", "Send"};

    /**
     * The on-screen keyboard's action key ("Next"), if a keyboard is up: {"up":1,"x","y","w"} in
     * screen pixels of a screen w wide, {"up":1} with no key found, or {"up":0}. The keyboard
     * takes every Enter key as "type the highlighted letter", so the caller taps this instead.
     */
    private static String ime() throws Exception {
        List<?> windows = (List<?>) uiAutomation.getClass().getMethod("getWindows").invoke(uiAutomation);
        Object rect = rectClass.getConstructor().newInstance();
        for (Object w : windows) {
            if ((Integer) w.getClass().getMethod("getType").invoke(w) != 2) { // TYPE_INPUT_METHOD
                continue;
            }
            Object root = w.getClass().getMethod("getRoot").invoke(w);
            if (root == null) {
                return "{\"up\":1}";
            }
            Object[] best = new Object[IME_ACTIONS.length];
            ArrayDeque<Object> stack = new ArrayDeque<Object>();
            stack.push(root);
            int visited = 0;
            while (!stack.isEmpty() && visited < 2000) {
                Object n = stack.pop();
                visited++;
                int count = (Integer) mChildCount.invoke(n);
                for (int i = 0; i < count; i++) {
                    Object c = mChild.invoke(n, i);
                    if (c != null) {
                        stack.push(c);
                    }
                }
                String label = str(mText.invoke(n)).trim();
                if (label.isEmpty()) {
                    label = str(mDesc.invoke(n)).trim();
                }
                for (int k = 0; k < IME_ACTIONS.length; k++) {
                    if (best[k] == null && label.equalsIgnoreCase(IME_ACTIONS[k])) {
                        best[k] = n;
                    }
                }
            }
            for (Object n : best) {
                if (n != null) {
                    int[] r = bounds(n, rect);
                    Object app = mRoot.invoke(uiAutomation);   // full screen: its width is the screen's
                    int sw = app == null ? 0 : bounds(app, rect)[2];
                    return "{\"up\":1,\"x\":" + (r[0] + r[2]) / 2 + ",\"y\":" + (r[1] + r[3]) / 2
                            + ",\"w\":" + sw + "}";
                }
            }
            return "{\"up\":1}";
        }
        return "{\"up\":0}";
    }

    /** {"pw":1} while the box that takes the typing is a password box (Record never writes those down). */
    private static String password() throws Exception {
        List<?> windows = (List<?>) uiAutomation.getClass().getMethod("getWindows").invoke(uiAutomation);
        for (Object w : windows) {
            Object root = w.getClass().getMethod("getRoot").invoke(w);
            Object box = root == null ? null
                    : root.getClass().getMethod("findFocus", int.class).invoke(root, 1); // FOCUS_INPUT
            if (box != null && (Boolean) box.getClass().getMethod("isPassword").invoke(box)) {
                return "{\"pw\":1}";
            }
        }
        return "{\"pw\":0}";
    }

    /**
     * "put BASE64": adds text at the cursor of the box that takes the typing, with the accessibility
     * action screen readers use. For letters that no key of the TV's keyboard map types (Cyrillic,
     * emoji); the clipboard is not involved. {"put":0} when no box has the focus or it refuses.
     */
    private static String put(String b64) throws Exception {
        String add = new String(java.util.Base64.getDecoder().decode(b64), "UTF-8");
        freshRoot();   // (clears the cache of old texts)
        Object box = uiAutomation.getClass().getMethod("findFocus", int.class).invoke(uiAutomation, 1); // FOCUS_INPUT
        if (box == null) {
            return "{\"put\":0}";
        }
        mRefresh.invoke(box);
        Class<?> node = box.getClass();
        boolean hint = (Boolean) node.getMethod("isShowingHintText").invoke(box);
        String had = hint ? "" : str(mText.invoke(box));
        if (!(Boolean) node.getMethod("isEditable").invoke(box)
                || (Boolean) node.getMethod("isPassword").invoke(box) && !had.isEmpty()) {
            return "{\"put\":0}";   // (a password reads as dots: they would replace it)
        }
        int from = (Integer) node.getMethod("getTextSelectionStart").invoke(box);
        int to = (Integer) node.getMethod("getTextSelectionEnd").invoke(box);
        if (hint || from < 0 || to < from || to > had.length()) {
            from = to = had.length();
        }
        String want = had.substring(0, from) + add + had.substring(to);
        Class<?> bundle = Class.forName("android.os.Bundle");
        Method perform = node.getMethod("performAction", int.class, bundle);
        Object args = bundle.getConstructor().newInstance();
        bundle.getMethod("putCharSequence", String.class, CharSequence.class)
                .invoke(args, "ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE", want);
        if (!(Boolean) perform.invoke(box, 0x200000, args)) { // ACTION_SET_TEXT
            return "{\"put\":0}";
        }
        for (int i = 0; i < 20 && !want.equals(str(mText.invoke(box))); i++) {   // until the box shows it
            Thread.sleep(25);
            mRefresh.invoke(box);
        }
        Object cursor = bundle.getConstructor().newInstance();
        Method putInt = bundle.getMethod("putInt", String.class, int.class);
        putInt.invoke(cursor, "ACTION_ARGUMENT_SELECTION_START_INT", from + add.length());
        putInt.invoke(cursor, "ACTION_ARGUMENT_SELECTION_END_INT", from + add.length());
        perform.invoke(box, 0x20000, cursor); // ACTION_SET_SELECTION: after the new text
        return "{\"put\":1}";
    }

    private static String str(Object o) {
        return o == null ? "" : o.toString();
    }

    private static String rootCause(Throwable t) {
        while (t.getCause() != null) {
            t = t.getCause();
        }
        return t.toString();
    }

    static String quote(String s) {   // (Xray uses it too)
        StringBuilder sb = new StringBuilder(s.length() + 2);
        sb.append('"');
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c == '"' || c == '\\') {
                sb.append('\\').append(c);
            } else if (c < 0x20) {
                sb.append(String.format("\\u%04x", (int) c));
            } else {
                sb.append(c);
            }
        }
        return sb.append('"').toString();
    }
}
