// Couch Remote's picture: mirrors the TV's screen and compresses it with x264 (the program
// ftvr-x264, source in helper/encoder), which is several times faster on this TV than Android's
// own encoder. Runs through app_process with scrcpy's server on the classpath (for its Workarounds).
//
//   app_process / FtvrVideo scid=HEX WIDTH HEIGHT BITS_PER_SECOND ENCODER
//
// It takes scrcpy's place for the picture, so it speaks scrcpy's protocol: the abstract socket
// scrcpy_HEX takes two connections, video (a 0 byte, a 64-byte name, "h264", the size, then
// packets of flags+time, length, data) and control, of which only "reset video" (17) means
// something here: a key frame. It exits when either closes. One message is ours: STATS (18) prints
// "STATS {json}", what happened since the last one (see Stats), for the server's journal.
//
// Frames never queue: two buffers are shared with the encoder, and while both are in use new
// pictures only replace the one that waits. The buffers are memory only: a file would be
// written to the TV's flash again and again.
//
// When the screen stops moving, the last picture is sent twice more: the Mac's decoder shows a
// picture only once the next one has come.

import android.media.Image;
import android.media.ImageReader;
import android.net.LocalServerSocket;
import android.net.LocalSocket;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.SharedMemory;
import android.view.Surface;
import java.io.BufferedReader;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.EOFException;
import java.io.FileDescriptor;
import java.io.FileReader;
import java.io.IOException;
import java.io.InputStream;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.nio.ByteBuffer;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.Semaphore;
import java.util.concurrent.TimeUnit;

public class FtvrVideo {
    static final int SLOTS = 2, REPEAT = 255, KEY = 0x100, RESET_VIDEO = 17, STATS = 18;
    static final int REPEATS = 2, REPEAT_AFTER = 100;   // ms
    static volatile int repeated = REPEATS;   // how often the last picture has been sent again
    static final long CONFIG = 1L << 62, KEY_FRAME = 1L << 61;

    public static void main(String[] a) {
        try {
            run(a[0].substring("scid=".length()), Integer.parseInt(a[1]), Integer.parseInt(a[2]), Integer.parseInt(a[3]), a[4]);
        } catch (Throwable e) {
            end("ERROR: " + e);
        }
    }

    static void end(String why) {
        System.out.println(why);
        System.out.flush();
        Runtime.getRuntime().halt(0);   // (the encoder ends with its input)
    }

    static void run(String scid, int w, int h, int bps, String encoder) throws Exception {
        Class.forName("android.os.Looper").getMethod("prepareMainLooper").invoke(null);
        Method apply = Class.forName("com.genymobile.scrcpy.Workarounds").getDeclaredMethod("apply");
        apply.setAccessible(true);
        apply.invoke(null);

        LocalServerSocket server = new LocalServerSocket("scrcpy_" + scid);
        LocalSocket video = server.accept();   // waits here, without work, until the picture is wanted
        DataOutputStream out = new DataOutputStream(new java.io.BufferedOutputStream(video.getOutputStream(), 1 << 16));
        out.writeByte(0);
        out.flush();
        LocalSocket control = server.accept();
        server.close();

        int stride = w * 4, size = stride * h;
        SharedMemory mem = SharedMemory.create("ftvr-frames", size * SLOTS);
        ByteBuffer all = mem.mapReadWrite();
        ByteBuffer[] slots = new ByteBuffer[SLOTS];
        ArrayBlockingQueue<Integer> free = new ArrayBlockingQueue<>(SLOTS);
        for (int i = 0; i < SLOTS; i++) {
            all.limit((i + 1) * size);
            all.position(i * size);
            slots[i] = all.slice();
            free.add(i);
        }
        // Android lets another program have the memory only if it is handed over through a socket.
        String name = "ftvr_frames_" + scid;
        LocalServerSocket handover = new LocalServerSocket(name);
        Process p = new ProcessBuilder(encoder, name, "" + w, "" + h, "" + bps)
                .redirectError(ProcessBuilder.Redirect.INHERIT).start();
        spawn("handover", () -> {
            LocalSocket s = handover.accept();
            s.setFileDescriptorsForSend(new FileDescriptor[] {
                (FileDescriptor) SharedMemory.class.getMethod("getFileDescriptor").invoke(mem)});
            s.getOutputStream().write(1);
            handover.close();
        });
        DataOutputStream to = new DataOutputStream(p.getOutputStream());
        DataInputStream from = new DataInputStream(new java.io.BufferedInputStream(p.getInputStream(), 1 << 16));

        // The stream's settings come first: with them the encoder is known to work.
        from.readInt();
        from.readLong();
        byte[] config = new byte[from.readInt()];
        from.readFully(config);
        out.write(new byte[64]);
        out.writeInt(0x68323634);   // "h264"
        out.writeInt(0x80000000);
        out.writeInt(w);
        out.writeInt(h);
        out.writeLong(CONFIG);
        out.writeInt(config.length);
        out.write(config);
        out.flush();

        Semaphore news = new Semaphore(0);

        Stats stats = new Stats(p);
        long[] ordered = new long[SLOTS];   // when each buffer went to the encoder

        spawn("control", () -> {
            InputStream in = control.getInputStream();
            for (int c; (c = in.read()) >= 0; ) {
                if (c == RESET_VIDEO) {
                    order(to, REPEAT | KEY, System.nanoTime());   // the last picture again: a still screen brings no new one
                    repeated = 0;
                    news.release();
                } else if (c == STATS) {
                    System.out.println("STATS " + stats.read());
                    System.out.flush();
                }
            }
            end("control closed");
        });
        spawn("frames", () -> {
            while (true) {
                int slot;
                try {
                    slot = from.readInt();
                } catch (EOFException e) {
                    int code = p.waitFor();
                    end("the encoder stopped (" + (code > 128 ? "signal " + (code - 128) : "code " + code) + ")");
                    return;
                }
                long time = from.readLong();
                byte[] data = new byte[from.readInt()];
                from.readFully(data);
                long now = System.nanoTime();
                if ((slot & 0xff) < SLOTS) {
                    stats.add(Stats.ENCODE, now - ordered[slot & 0xff]);
                    free.add(slot & 0xff);
                }
                if (data.length > 0) {
                    out.writeLong(time / 1000 | ((slot & KEY) != 0 ? KEY_FRAME : 0));
                    out.writeInt(data.length);
                    out.write(data);
                    out.flush();
                    stats.add(Stats.SEND, System.nanoTime() - now);
                }
            }
        });

        ImageReader reader = ImageReader.newInstance(w, h, 1 /* RGBA_8888 */, 3, 3L /* CPU_READ_OFTEN */);
        HandlerThread thread = new HandlerThread("capture");
        thread.start();
        reader.setOnImageAvailableListener(r -> {
            stats.add(Stats.OFFERED, 0);
            news.release();
        }, new Handler(thread.getLooper()));
        Object display = Class.forName("android.hardware.display.DisplayManager")
                .getMethod("createVirtualDisplay", String.class, int.class, int.class, int.class, Surface.class)
                .invoke(null, "ftvr-video", w, h, 0, reader.getSurface());
        if (display == null) {
            throw new IOException("the TV gave no mirror of its screen");
        }
        while (true) {
            int slot = free.take();
            Image image = null;
            while (image == null) {
                if (repeated >= REPEATS) {
                    news.acquire();
                } else if (!news.tryAcquire(REPEAT_AFTER, TimeUnit.MILLISECONDS)) {
                    repeated++;
                    order(to, REPEAT, System.nanoTime());
                    continue;
                }
                news.drainPermits();
                image = reader.acquireLatestImage();
            }
            repeated = 0;
            long time = image.getTimestamp(), start = System.nanoTime();
            stats.add(Stats.WAIT, start - time);
            Image.Plane plane = image.getPlanes()[0];
            ByteBuffer src = plane.getBuffer(), dst = slots[slot];
            int row = plane.getRowStride();
            dst.clear();
            if (row == stride) {
                src.limit(size);
                dst.put(src);
            } else {
                for (int y = 0; y < h; y++) {
                    src.limit(y * row + stride);
                    src.position(y * row);
                    dst.put(src);
                }
            }
            image.close();
            ordered[slot] = System.nanoTime();
            stats.add(Stats.COPY, ordered[slot] - start);
            order(to, slot, time);
        }
    }

    static void order(DataOutputStream to, int what, long time) throws IOException {
        synchronized (to) {
            to.writeInt(what);
            to.writeLong(time);
            to.flush();
        }
    }

    /** Where the frames' time goes, and how busy the TV is, since the last read(). */
    static class Stats {
        static final int OFFERED = 0, WAIT = 1, COPY = 2, ENCODE = 3, SEND = 4;
        final long[] count = new long[5], ns = new long[5];
        String encoder = "";
        long[] before;

        Stats(Process p) {
            try {
                Field pid = p.getClass().getDeclaredField("pid");
                pid.setAccessible(true);
                encoder = "" + pid.getInt(p);
            } catch (Exception e) {
                // (its share of the processor is then left out)
            }
            before = ticks();
        }

        synchronized void add(int what, long time) {
            count[what]++;
            ns[what] += time;
        }

        /** Processor time so far, of the whole TV, idle, and our two programs'. */
        long[] ticks() {
            long[] t = new long[3];
            try {
                String[] all = line("/proc/stat").trim().split("\\s+");
                for (int i = 1; i <= 8; i++) {
                    t[0] += Long.parseLong(all[i]);
                }
                t[1] = Long.parseLong(all[4]) + Long.parseLong(all[5]);
                for (String who : new String[] {"self", encoder}) {
                    String own = line("/proc/" + who + "/stat");
                    String[] f = own.substring(own.lastIndexOf(')') + 2).split(" ");
                    t[2] += Long.parseLong(f[11]) + Long.parseLong(f[12]);
                }
            } catch (Exception e) {
                t[2] = -1;
            }
            return t;
        }

        static String line(String file) throws IOException {
            try (BufferedReader r = new BufferedReader(new FileReader(file))) {
                return r.readLine();
            }
        }

        synchronized String read() {
            long[] now = ticks();
            StringBuilder sb = new StringBuilder("{");
            Xray.memory(sb);
            Xray.heat(sb);
            long all = now[0] - before[0];
            if (all > 0) {
                sb.append("\"busy\":").append(100 - 100 * (now[1] - before[1]) / all).append(',');
                if (now[2] >= 0 && before[2] >= 0) {
                    sb.append("\"ours\":").append(100 * (now[2] - before[2]) / all).append(',');
                }
            }
            String[] names = {"offered", "wait", "copy", "encode", "send"};
            for (int i = 1; i < names.length; i++) {
                sb.append('"').append(names[i]).append("\":").append(count[i] == 0 ? 0 : ns[i] / count[i] / 1000000).append(',');
            }
            sb.append("\"offered\":").append(count[OFFERED]).append(",\"taken\":").append(count[WAIT]).append('}');
            before = now;
            java.util.Arrays.fill(count, 0);
            java.util.Arrays.fill(ns, 0);
            return sb.toString();
        }
    }

    interface Work {
        void run() throws Exception;
    }

    static void spawn(String name, Work work) {
        new Thread(() -> {
            try {
                work.run();
            } catch (Throwable e) {
                end(name + " ended: " + e);
            }
        }, name).start();
    }
}
