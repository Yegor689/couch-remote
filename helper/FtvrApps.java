// Couch Remote app list. Runs once on the TV through app_process (same jar as
// FtvrHelper) and prints one JSON line per app that can be opened:
//   {"p":"com.example","l":"Example","i":"<base64 png icon>"}
// Usage: app_process / FtvrApps [ICON_SIZE]
//        app_process / FtvrApps name PACKAGE     (prints name=..., also for apps without an icon)
//
// Names and icons need a Context. A shell process has none, so this borrows the
// system context from an ActivityThread made by hand (the way scrcpy's server does).
// All Android classes are reached by reflection, so this compiles with plain javac.

import java.io.ByteArrayOutputStream;
import java.io.FileDescriptor;
import java.io.FileOutputStream;
import java.io.OutputStream;
import java.io.PrintStream;
import java.lang.reflect.Constructor;
import java.lang.reflect.Field;
import java.util.Base64;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

public final class FtvrApps {
    public static void main(String[] args) throws Exception {
        PrintStream out = new PrintStream(new FileOutputStream(FileDescriptor.out), false, "UTF-8");
        String named = args.length > 1 && args[0].equals("name") ? args[1] : null;
        int size = named == null && args.length > 0 ? Integer.parseInt(args[0]) : 64;

        Class.forName("android.os.Looper").getMethod("prepareMainLooper").invoke(null);
        Class<?> atClass = Class.forName("android.app.ActivityThread");
        Constructor<?> ctor = atClass.getDeclaredConstructor();
        ctor.setAccessible(true);
        Object thread = ctor.newInstance();
        Field current = atClass.getDeclaredField("sCurrentActivityThread");
        current.setAccessible(true);
        current.set(null, thread);
        Field system = atClass.getDeclaredField("mSystemThread");
        system.setAccessible(true);
        system.setBoolean(thread, true);
        Object context = atClass.getMethod("getSystemContext").invoke(thread);
        Object pm = context.getClass().getMethod("getPackageManager").invoke(context);
        if (named != null) {
            Class<?> pmc = Class.forName("android.content.pm.PackageManager");
            Object info = pmc.getMethod("getApplicationInfo", String.class, int.class).invoke(pm, named, 0);
            Object label = pmc.getMethod("getApplicationLabel", Class.forName("android.content.pm.ApplicationInfo"))
                    .invoke(pm, info);
            out.println("name=" + String.valueOf(label).replaceAll("\\s+", " "));
            out.flush();
            System.exit(0);
        }
        // Adaptive icons read their mask from the current Application, so give the thread one.
        Class<?> ctxClass = Class.forName("android.content.Context");
        Object app = Class.forName("android.app.Instrumentation").getMethod("newApplication", Class.class, ctxClass)
                .invoke(null, Class.forName("android.app.Application"), context);
        Field initial = atClass.getDeclaredField("mInitialApplication");
        initial.setAccessible(true);
        initial.set(thread, app);

        Class<?> pmClass = Class.forName("android.content.pm.PackageManager");
        Class<?> intentClass = Class.forName("android.content.Intent");
        Class<?> riClass = Class.forName("android.content.pm.ResolveInfo");
        Set<String> seen = new HashSet<>();
        // TV apps first, then phone apps (which Fire OS hides from its own app list).
        for (String category : new String[] {"LEANBACK_LAUNCHER", "LAUNCHER"}) {
            Object intent = intentClass.getConstructor(String.class).newInstance("android.intent.action.MAIN");
            intentClass.getMethod("addCategory", String.class).invoke(intent, "android.intent.category." + category);
            List<?> found = (List<?>) pmClass.getMethod("queryIntentActivities", intentClass, int.class)
                    .invoke(pm, intent, 0);
            for (Object ri : found) {
                Object ai = riClass.getField("activityInfo").get(ri);
                String pkg = (String) ai.getClass().getField("packageName").get(ai);
                if (!seen.add(pkg)) {
                    continue;
                }
                String label = String.valueOf(riClass.getMethod("loadLabel", pmClass).invoke(ri, pm));
                String icon = "";
                try {
                    icon = png(riClass.getMethod("loadIcon", pmClass).invoke(ri, pm), size);
                } catch (Throwable ignored) {
                    // no icon: the page shows the first letter instead
                }
                out.println("{\"p\":" + quote(pkg) + ",\"l\":" + quote(label) + ",\"i\":" + quote(icon) + "}");
            }
        }
        out.flush();
        System.exit(0);
    }

    private static String png(Object drawable, int size) throws Exception {
        Class<?> bmpClass = Class.forName("android.graphics.Bitmap");
        Class<?> cfgClass = Class.forName("android.graphics.Bitmap$Config");
        Object bmp = bmpClass.getMethod("createBitmap", int.class, int.class, cfgClass)
                .invoke(null, size, size, cfgClass.getField("ARGB_8888").get(null));
        Class<?> canvasClass = Class.forName("android.graphics.Canvas");
        Object canvas = canvasClass.getConstructor(bmpClass).newInstance(bmp);
        Class<?> drClass = Class.forName("android.graphics.drawable.Drawable");
        drClass.getMethod("setBounds", int.class, int.class, int.class, int.class).invoke(drawable, 0, 0, size, size);
        drClass.getMethod("draw", canvasClass).invoke(drawable, canvas);
        Class<?> fmtClass = Class.forName("android.graphics.Bitmap$CompressFormat");
        ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        bmpClass.getMethod("compress", fmtClass, int.class, OutputStream.class)
                .invoke(bmp, fmtClass.getField("PNG").get(null), 100, bytes);
        return Base64.getEncoder().encodeToString(bytes.toByteArray());
    }

    private static String quote(String s) {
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
