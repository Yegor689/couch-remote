/* The encoder behind FtvrVideo.java: turns RGBA pictures in shared memory into H.264 with x264.

     ftvr-x264 SOCKET WIDTH HEIGHT BITS_PER_SECOND

   SOCKET: the abstract socket that hands over the memory (two pictures, one after the other)
   stdin:  what (int32: buffer 0 or 1, or 255 = the last picture again; +256 = as a key frame),
           capture time in ns (int64)
   stdout: the same two (+256 = is a key frame), length (int32), data. First, with what = -1, the
           stream's settings (SPS and PPS).
   Everything is big-endian. A thread converts one picture's colours while the last one is encoded.

   x264 is under the GNU GPL (version 2 or later), and so is this program, which contains it. */
#include <arm_neon.h>
#include <pthread.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>
#include "x264.h"

enum { REPEAT = 255, KEY = 256 };
static int W, H;
static const uint8_t *mem;
static x264_picture_t pic[2];
static struct { int ready, what; int64_t time; } job[2];
static int finished;
static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t cv = PTHREAD_COND_INITIALIZER;

/* BT.709, limited range, in 1/256ths */
static void row_y(const uint8_t *s, uint8_t *y, int w) {
    uint8x8_t cr = vdup_n_u8(47), cg = vdup_n_u8(157), cb = vdup_n_u8(16), o = vdup_n_u8(16);
    for (int x = 0; x < w; x += 16) {
        __builtin_prefetch(s + 4 * x + 256);
        uint8x16x4_t p = vld4q_u8(s + 4 * x);
        uint16x8_t l = vmull_u8(vget_low_u8(p.val[0]), cr), h = vmull_u8(vget_high_u8(p.val[0]), cr);
        l = vmlal_u8(l, vget_low_u8(p.val[1]), cg);
        h = vmlal_u8(h, vget_high_u8(p.val[1]), cg);
        l = vmlal_u8(l, vget_low_u8(p.val[2]), cb);
        h = vmlal_u8(h, vget_high_u8(p.val[2]), cb);
        vst1q_u8(y + x, vcombine_u8(vadd_u8(vrshrn_n_u16(l, 8), o), vadd_u8(vrshrn_n_u16(h, 8), o)));
    }
}

static void row_uv(const uint8_t *s, uint8_t *u, uint8_t *v, int cw) {
    uint16x8_t bias = vdupq_n_u16(32896), m = vdupq_n_u16(255);
    for (int x = 0; x < cw; x += 8) {
        uint8x16x4_t p = vld4q_u8(s + 8 * x);
        uint16x8_t r = vandq_u16(vreinterpretq_u16_u8(p.val[0]), m), g = vandq_u16(vreinterpretq_u16_u8(p.val[1]), m),
                   b = vandq_u16(vreinterpretq_u16_u8(p.val[2]), m);
        uint16x8_t U = vmlaq_n_u16(bias, b, 112), V = vmlaq_n_u16(bias, r, 112);
        U = vmlsq_n_u16(vmlsq_n_u16(U, r, 26), g, 87);
        V = vmlsq_n_u16(vmlsq_n_u16(V, g, 102), b, 10);
        vst1_u8(u + x, vshrn_n_u16(U, 8));
        vst1_u8(v + x, vshrn_n_u16(V, 8));
    }
}

static int get(uint8_t *b, int n) {
    for (int k; n > 0; b += k, n -= k)
        if ((k = read(0, b, n)) <= 0) return 0;
    return 1;
}

static int put(const uint8_t *b, int n) {
    for (int k; n > 0; b += k, n -= k)
        if ((k = write(1, b, n)) <= 0) return 0;
    return 1;
}

static int send_packet(int what, int64_t time, const uint8_t *data, int n) {
    uint8_t h[16];
    for (int i = 0; i < 4; i++) h[i] = what >> (24 - 8 * i), h[12 + i] = n >> (24 - 8 * i);
    for (int i = 0; i < 8; i++) h[4 + i] = time >> (56 - 8 * i);
    return put(h, 16) && put(data, n);
}

static void *convert(void *unused) {
    uint8_t q[12];
    int any = 0;
    for (int k = 0;;) {
        pthread_mutex_lock(&mu);
        while (job[k].ready) pthread_cond_wait(&cv, &mu);
        pthread_mutex_unlock(&mu);
        int ok = get(q, 12), what = q[2] << 8 | q[3];
        if (ok) {
            int64_t t = 0;
            for (int i = 4; i < 12; i++) t = t << 8 | q[i];
            x264_image_t *d = &pic[k].img, *last = &pic[k ^ 1].img;
            if ((what & 255) == REPEAT) {
                if (!any) continue;   /* (the first picture is a key frame anyway) */
                for (int i = 0; i < 3; i++) memcpy(d->plane[i], last->plane[i], (size_t)d->i_stride[i] * (i ? H / 2 : H));
            } else {
                const uint8_t *s = mem + (size_t)(what & 255) * W * H * 4;
                for (int y = 0; y < H; y += 2) {
                    const uint8_t *r = s + (size_t)y * W * 4;
                    row_y(r, d->plane[0] + y * d->i_stride[0], W);
                    row_uv(r, d->plane[1] + y / 2 * d->i_stride[1], d->plane[2] + y / 2 * d->i_stride[2], W / 2);
                    row_y(r + W * 4, d->plane[0] + (y + 1) * d->i_stride[0], W);
                }
            }
            any = 1;
            job[k].what = what;
            job[k].time = t;
        }
        pthread_mutex_lock(&mu);
        if (ok) job[k].ready = 1; else finished = 1;
        pthread_cond_broadcast(&cv);
        pthread_mutex_unlock(&mu);
        if (!ok) return 0;
        k ^= 1;
    }
}

static int fail(const char *what) {
    perror(what);
    return 1;
}

/* The file descriptor that the socket's other side sends, or -1. */
static int receive_fd(const char *name) {
    struct sockaddr_un a = {.sun_family = AF_UNIX};
    size_t n = strlen(name);
    if (n > sizeof a.sun_path - 1) return -1;
    memcpy(a.sun_path + 1, name, n);
    int s = socket(AF_UNIX, SOCK_STREAM, 0), fd = -1;
    if (s < 0 || connect(s, (struct sockaddr *)&a, offsetof(struct sockaddr_un, sun_path) + 1 + n)) return -1;
    char byte, room[CMSG_SPACE(sizeof fd)];
    struct iovec v = {&byte, 1};
    struct msghdr m = {.msg_iov = &v, .msg_iovlen = 1, .msg_control = room, .msg_controllen = sizeof room};
    if (recvmsg(s, &m, 0) == 1) {
        struct cmsghdr *c = CMSG_FIRSTHDR(&m);
        if (c && c->cmsg_type == SCM_RIGHTS) memcpy(&fd, CMSG_DATA(c), sizeof fd);
    }
    close(s);
    return fd;
}

int main(int argc, char **a) {
    if (argc != 5) return fprintf(stderr, "ftvr-x264 SOCKET WIDTH HEIGHT BITS_PER_SECOND\n"), 2;
    W = atoi(a[2]), H = atoi(a[3]);
    int rate = atoi(a[4]) / 1000, fd = receive_fd(a[1]);
    if (fd < 0) return fail("shared memory");
    mem = mmap(0, (size_t)W * H * 8, PROT_READ, MAP_SHARED, fd, 0);
    if (mem == MAP_FAILED) return fail("mmap");

    x264_param_t p;
    x264_param_default_preset(&p, "ultrafast", "zerolatency");
    p.i_width = W, p.i_height = H, p.i_csp = X264_CSP_I420;
    p.i_threads = 4;
    /* Not b_vfr_input: to know a picture's duration x264 would hold it back until the next one
       comes, and on a still screen none does. The bit rate is then shared out for this many a second. */
    p.i_fps_num = 30, p.i_fps_den = 1;
    p.i_keyint_max = X264_KEYINT_MAX_INFINITE;   /* the server asks for the ones it needs */
    p.b_repeat_headers = 0;
    p.vui.i_colorprim = p.vui.i_transfer = p.vui.i_colmatrix = 1;
    /* Even quality, up to the bit rate: small changes stay small (the server tells movement by size). */
    p.rc.i_rc_method = X264_RC_CRF;
    p.rc.f_rf_constant = 23;
    p.rc.i_vbv_max_bitrate = rate;
    p.rc.i_vbv_buffer_size = rate;
    p.i_log_level = X264_LOG_ERROR;
    x264_param_apply_profile(&p, "baseline");
    x264_t *e = x264_encoder_open(&p);
    if (!e) return 3;
    for (int k = 0; k < 2; k++)
        if (x264_picture_alloc(&pic[k], X264_CSP_I420, W, H)) return 3;

    x264_nal_t *nal;
    int n, len = 0;
    if (x264_encoder_headers(e, &nal, &n) < 0) return 3;
    for (int i = 0; i < n; i++)
        if (nal[i].i_type == NAL_SPS || nal[i].i_type == NAL_PPS) len += nal[i].i_payload;   /* (they come first) */
    if (!send_packet(-1, 0, nal[0].p_payload, len)) return 0;

    pthread_t thread;
    pthread_create(&thread, 0, convert, 0);
    int64_t n_pics = 0, last = 0;
    for (int k = 0;; k ^= 1) {
        pthread_mutex_lock(&mu);
        while (!job[k].ready && !finished) pthread_cond_wait(&cv, &mu);
        int ready = job[k].ready;
        pthread_mutex_unlock(&mu);
        if (!ready) return 0;
        x264_picture_t out;
        last = job[k].time > last ? job[k].time : last + 1000;   /* (a repeat may come between) */
        pic[k].i_pts = n_pics++;
        pic[k].i_type = job[k].what & KEY ? X264_TYPE_IDR : X264_TYPE_AUTO;
        int size = x264_encoder_encode(e, &nal, &n, &pic[k], &out);
        if (size < 0) return 3;
        int what = (job[k].what & 255) | (size && out.b_keyframe ? KEY : 0);
        if (!send_packet(what, last, size ? nal[0].p_payload : mem, size)) return 0;
        pthread_mutex_lock(&mu);
        job[k].ready = 0;
        pthread_cond_broadcast(&cv);
        pthread_mutex_unlock(&mu);
    }
}
