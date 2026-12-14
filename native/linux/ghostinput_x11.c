/*
 * ghostinput_x11: OS-level input for Linux via the XTest extension.
 *
 * Each browser session runs on its own X display (usually a private Xvfb),
 * so injected input goes through the real X server input path of *that*
 * display only: sessions scale in parallel and never touch the user's cursor.
 *
 * Build: gcc -O2 -shared -fPIC -o libghostinput_x11.so ghostinput_x11.c -lX11 -lXtst
 */
#define _GNU_SOURCE
#include <X11/Xlib.h>
#include <X11/extensions/XTest.h>
#include <X11/keysym.h>
#include <time.h>
#include <stdint.h>

typedef struct { int x; int y; double t; } gi_point;

static double now_s(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

/* Sleep coarsely, spin the last ~0.5 ms: accurate up to multi-kHz report rates. */
static void wait_until(double target) {
    for (;;) {
        double rem = target - now_s();
        if (rem <= 0.0) return;
        if (rem > 0.0007) {
            struct timespec ts;
            double s = rem - 0.0005;
            ts.tv_sec = (time_t)s;
            ts.tv_nsec = (long)((s - (double)ts.tv_sec) * 1e9);
            nanosleep(&ts, NULL);
        }
    }
}

/* Returns an opaque display handle (NULL on failure). name = ":99" etc. */
void *gi_open(const char *name) {
    Display *d = XOpenDisplay(name);
    if (!d) return NULL;
    int ev, er, maj, min;
    if (!XTestQueryExtension(d, &ev, &er, &maj, &min)) {
        XCloseDisplay(d);
        return NULL;
    }
    return d;
}

void gi_close(void *h) {
    if (h) XCloseDisplay((Display *)h);
}

int gi_mouse_path(void *h, const gi_point *pts, int n, volatile int *abort_flag) {
    Display *d = (Display *)h;
    double start = now_s();
    int sent = 0;
    for (int i = 0; i < n; i++) {
        if (abort_flag && *abort_flag) break;
        wait_until(start + pts[i].t);
        XTestFakeMotionEvent(d, -1, pts[i].x, pts[i].y, CurrentTime);
        XFlush(d);
        sent++;
    }
    return sent;
}

/* button: 1 left, 2 middle, 3 right, 4/5 wheel up/down, 6/7 wheel left/right */
int gi_button(void *h, unsigned int button, int down) {
    Display *d = (Display *)h;
    int ok = XTestFakeButtonEvent(d, button, down ? True : False, CurrentTime);
    XFlush(d);
    return ok;
}

int gi_keysym(void *h, unsigned long keysym, int down) {
    Display *d = (Display *)h;
    KeyCode kc = XKeysymToKeycode(d, (KeySym)keysym);
    if (!kc) return 0;
    int ok = XTestFakeKeyEvent(d, kc, down ? True : False, CurrentTime);
    XFlush(d);
    return ok;
}

int gi_cursor_pos(void *h, int *x, int *y) {
    Display *d = (Display *)h;
    Window root, child;
    int wx, wy;
    unsigned int mask;
    return XQueryPointer(d, DefaultRootWindow(d), &root, &child, x, y, &wx, &wy, &mask);
}
