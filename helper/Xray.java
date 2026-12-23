// System X-Ray's figures, read from the same sources Amazon's System Status Monitor
// (com.amazon.ssm) uses, so the remote can show them with X-Ray switched off on the TV.
// Part of FtvrHelper ("xray" command); runs as the shell user, hidden APIs by reflection.
//
//   out: {"w","h","hz"            display mode of the built-in screen
//         "pkg","pid","app"       the app in front, and its PSS in kB (X-Ray's "App", shown in decimal MB)
//         "total","avail"         memory in kB, as ActivityManager.getMemoryInfo reports it
//         "rx"                    bytes received by the TV so far (every interface but lo)
//         "rssi","freq","ssid"    Wi-Fi, from `cmd wifi status` (absent when not on Wi-Fi)
//         "mbps"                  its link speed
//         "cpu","idle"            processor time so far, all and idle (ticks): the PC turns them into a load
//         "temp","hot"            the processor's temperature (°C), and Android's thermal status
//                                 (0 fine; from 1 on the TV slows itself down)
//         "ms"}
//
// The "health" command (the TV tab's Status, every 5 s) is here too: Wi-Fi as above, and
//   {"memtotal","memavail" (kB, /proc/meminfo), "disktotal","diskfree" (bytes, /data),
//    "up" (seconds since the TV started)}: what the shell command it replaces read, ~50 ms
//   on the TV instead of a new adb shell (~0.8 s) each time.
//
// Not here, because Android keeps them from the shell user:
//   - the app in front's own traffic (X-Ray's "Visible"): NetworkStatsService answers other
//     apps' counters only to the system or the app itself (getUidStats -> UNSUPPORTED);
//   - HDCP: MediaDrm needs the calling app's package name, which a shell process lacks.
//     (On a TV the built-in screen has no digital output, so X-Ray shows that.)
//
// Test on its own (no screen reader needed):
//   CLASSPATH=/data/local/tmp/ftvr-helper.jar app_process / Xray 3
import java.io.BufferedReader;
import java.io.FileReader;
import java.io.InputStreamReader;
import java.util.List;

public final class Xray {
    private Xray() {}

    /** app_process / Xray [N]: prints N readings, 1.5 s apart; Xray health: one health reading. */
    public static void main(String[] args) throws Exception {
        if (args.length > 0 && args[0].equals("health")) {
            System.out.println(health());
            return;
        }
        int n = args.length > 0 ? Integer.parseInt(args[0]) : 1;
        for (int i = 0; i < n; i++) {
            if (i > 0) {
                Thread.sleep(1500);
            }
            System.out.println(read());
        }
    }

    static String read() {
        long start = System.nanoTime();
        StringBuilder sb = new StringBuilder("{");
        display(sb);
        memory(sb);
        network(sb);
        wifi(sb);
        cpu(sb);
        heat(sb);
        return sb.append("\"ms\":").append((System.nanoTime() - start) / 1000000).append('}').toString();
    }

    /** First line of /proc/stat: ticks spent in user, nice, system, idle, iowait, ... since the start. */
    private static void cpu(StringBuilder sb) {
        try (BufferedReader r = new BufferedReader(new FileReader("/proc/stat"))) {
            String[] f = r.readLine().trim().split("\\s+");
            long all = 0;
            for (int i = 1; i <= 8 && i < f.length; i++) {
                all += Long.parseLong(f[i]);
            }
            sb.append("\"cpu\":").append(all).append(",\"idle\":")
              .append(Long.parseLong(f[4]) + Long.parseLong(f[5])).append(',');
        } catch (Throwable t) {
            // no load
        }
    }

    /** What `dumpsys thermalservice` shows, asked directly: the hottest CPU sensor, and the status. */
    static void heat(StringBuilder sb) {
        try {
            Object b = Class.forName("android.os.ServiceManager").getMethod("getService", String.class)
                    .invoke(null, "thermalservice");
            Object ts = Class.forName("android.os.IThermalService$Stub")
                    .getMethod("asInterface", Class.forName("android.os.IBinder")).invoke(null, b);
            sb.append("\"hot\":").append(ts.getClass().getMethod("getCurrentThermalStatus").invoke(ts)).append(',');
            Object list = ts.getClass().getMethod("getCurrentTemperaturesWithType", int.class).invoke(ts, 0); // CPU
            float max = 0;
            for (Object t : (Object[]) list) {
                max = Math.max(max, (Float) t.getClass().getMethod("getValue").invoke(t));
            }
            if (max > 0) {
                sb.append("\"temp\":").append(Math.round(max)).append(',');
            }
        } catch (Throwable t) {
            // no temperature
        }
    }

    static String health() {
        long start = System.nanoTime();
        StringBuilder sb = new StringBuilder("{");
        wifi(sb);
        try (BufferedReader r = new BufferedReader(new FileReader("/proc/meminfo"))) {
            String ln;
            while ((ln = r.readLine()) != null) {
                String[] f = ln.trim().split("\\s+");
                if (f[0].equals("MemTotal:")) {
                    sb.append("\"memtotal\":").append(Long.parseLong(f[1])).append(',');
                } else if (f[0].equals("MemAvailable:")) {
                    sb.append("\"memavail\":").append(Long.parseLong(f[1])).append(',');
                }
            }
        } catch (Throwable t) {
            // no memory figures
        }
        try {
            java.io.File data = new java.io.File("/data");   // statvfs, as df: total, and free for apps
            sb.append("\"disktotal\":").append(data.getTotalSpace())
              .append(",\"diskfree\":").append(data.getUsableSpace()).append(',');
        } catch (Throwable t) {
            // no storage figures
        }
        try (BufferedReader r = new BufferedReader(new FileReader("/proc/uptime"))) {
            sb.append("\"up\":").append((long) Double.parseDouble(r.readLine().split(" ")[0])).append(',');
        } catch (Throwable t) {
            // no uptime
        }
        return sb.append("\"ms\":").append((System.nanoTime() - start) / 1000000).append('}').toString();
    }

    /** Mode of display 0 (DisplayManagerGlobal.getDisplayInfo(0).getMode()). */
    private static void display(StringBuilder sb) {
        try {
            Class<?> dmg = Class.forName("android.hardware.display.DisplayManagerGlobal");
            Object g = dmg.getMethod("getInstance").invoke(null);
            Object info = dmg.getMethod("getDisplayInfo", int.class).invoke(g, 0);
            Object mode = info.getClass().getMethod("getMode").invoke(info);
            Class<?> mc = mode.getClass();
            sb.append("\"w\":").append(mc.getMethod("getPhysicalWidth").invoke(mode))
              .append(",\"h\":").append(mc.getMethod("getPhysicalHeight").invoke(mode))
              .append(",\"hz\":").append(mc.getMethod("getRefreshRate").invoke(mode)).append(',');
        } catch (Throwable t) {
            // no display figures
        }
    }

    /** Total and available memory as Android reports them (ActivityManager.getMemoryInfo), and the
     *  app in front's PSS (getProcessMemoryInfo): the figures X-Ray shows. */
    static void memory(StringBuilder sb) {
        try {
            Object am = Class.forName("android.app.ActivityManager").getMethod("getService").invoke(null);
            Class<?> mic = Class.forName("android.app.ActivityManager$MemoryInfo");
            Object info = mic.getConstructor().newInstance();
            am.getClass().getMethod("getMemoryInfo", mic).invoke(am, info);
            sb.append("\"total\":").append(mic.getField("totalMem").getLong(info) / 1024)
              .append(",\"avail\":").append(mic.getField("availMem").getLong(info) / 1024).append(',');
        } catch (Throwable t) {
            // no totals
        }
        try {
            Object am = Class.forName("android.app.ActivityManager").getMethod("getService").invoke(null);
            Object atm = Class.forName("android.app.ActivityTaskManager").getMethod("getService").invoke(null);
            Object task = atm.getClass().getMethod("getFocusedRootTaskInfo").invoke(atm);
            Object top = task == null ? null : task.getClass().getField("topActivity").get(task);
            String pkg = top == null ? "" : (String) top.getClass().getMethod("getPackageName").invoke(top);
            sb.append("\"pkg\":").append(FtvrHelper.quote(pkg)).append(',');
            List<?> procs = (List<?>) am.getClass().getMethod("getRunningAppProcesses").invoke(am);
            int pid = -1;
            for (Object p : procs) {
                if (pkg.equals(p.getClass().getField("processName").get(p))) {
                    pid = p.getClass().getField("pid").getInt(p);
                    break;
                }
            }
            if (pid > 0) {
                Object[] mi = (Object[]) am.getClass().getMethod("getProcessMemoryInfo", int[].class)
                        .invoke(am, (Object) new int[] {pid});
                int pss = (Integer) mi[0].getClass().getMethod("getTotalPss").invoke(mi[0]);
                sb.append("\"pid\":").append(pid).append(",\"app\":").append(pss).append(',');
            }
        } catch (Throwable t) {
            // no app figure
        }
    }

    /** Bytes received so far by the whole TV (every interface but lo); the PC turns it into a speed. */
    private static void network(StringBuilder sb) {
        long rx = 0;
        try (BufferedReader r = new BufferedReader(new FileReader("/proc/net/dev"))) {
            String ln;
            while ((ln = r.readLine()) != null) {
                int c = ln.indexOf(':');
                if (c < 0 || ln.substring(0, c).trim().equals("lo")) {
                    continue;
                }
                rx += Long.parseLong(ln.substring(c + 1).trim().split("\\s+")[0]);
            }
        } catch (Throwable t) {
            rx = -1;
        }
        sb.append("\"rx\":").append(rx).append(',');
    }

    /** `cmd wifi status`: its WifiInfo line has SSID, RSSI, Frequency and Link speed. */
    private static void wifi(StringBuilder sb) {
        try {
            Process p = Runtime.getRuntime().exec(new String[] {"cmd", "wifi", "status"});
            String info = null;
            try (BufferedReader r = new BufferedReader(new InputStreamReader(p.getInputStream(), "UTF-8"))) {
                String ln;
                while ((ln = r.readLine()) != null) {
                    if (ln.startsWith("WifiInfo:")) {
                        info = ln;
                    }
                }
            }
            p.waitFor();
            if (info == null) {
                return;
            }
            String ssid = field(info, "SSID: ");
            if (ssid.length() >= 2 && ssid.startsWith("\"") && ssid.endsWith("\"")) {
                ssid = ssid.substring(1, ssid.length() - 1);
            }
            String rssi = field(info, "RSSI: ");
            String freq = field(info, "Frequency: ").replace("MHz", "");
            String mbps = field(info, "Link speed: ").replace("Mbps", "");
            if (!rssi.isEmpty()) {
                sb.append("\"rssi\":").append(Integer.parseInt(rssi)).append(',');
            }
            if (!freq.isEmpty()) {
                sb.append("\"freq\":").append(Integer.parseInt(freq)).append(',');
            }
            if (mbps.matches("\\d+")) {
                sb.append("\"mbps\":").append(Integer.parseInt(mbps)).append(',');
            }
            sb.append("\"ssid\":").append(FtvrHelper.quote(ssid)).append(',');
        } catch (Throwable t) {
            // not on Wi-Fi, or no answer
        }
    }

    /** The value after "NAME" up to the next ", " in a WifiInfo line. */
    private static String field(String info, String name) {
        int i = info.indexOf(name);
        if (i < 0) {
            return "";
        }
        i += name.length();
        int j = info.indexOf(", ", i);
        return (j < 0 ? info.substring(i) : info.substring(i, j)).trim();
    }
}
