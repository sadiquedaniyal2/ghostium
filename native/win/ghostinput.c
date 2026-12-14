/*
 * ghostinput: native OS-level input playback for Windows.
 *
 * Python computes human trajectories; this module replays them through the
 * real OS input path (SendInput) with microsecond-accurate timing on a
 * high-resolution clock (QueryPerformanceCounter), so event cadence is not
 * flattened by interpreter/timer jitter.
 *
 * Plain C ABI (no Python headers): loaded with ctypes.
 * Build: python -m ziglang cc -shared -O2 -o ghostinput.dll ghostinput.c -luser32 -lwinmm
 */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <timeapi.h>
#include <stdlib.h>

#define GI_EXPORT __declspec(dllexport)

typedef struct {
    int x;      /* physical screen pixels */
    int y;
    double t;   /* seconds from start of playback */
} gi_point;

static double g_freq = 0.0;

static double now_s(void) {
    LARGE_INTEGER c;
    QueryPerformanceCounter(&c);
    return (double)c.QuadPart / g_freq;
}

/* Sleep coarsely, then spin for the last ~1.5 ms: accurate without burning a core. */
static void wait_until(double target) {
    for (;;) {
        double rem = target - now_s();
        if (rem <= 0.0) return;
        if (rem > 0.002) Sleep((DWORD)((rem - 0.0015) * 1000.0));
        else YieldProcessor();
    }
}

static void to_absolute(int x, int y, LONG *ox, LONG *oy) {
    int vx = GetSystemMetrics(SM_XVIRTUALSCREEN);
    int vy = GetSystemMetrics(SM_YVIRTUALSCREEN);
    int vw = GetSystemMetrics(SM_CXVIRTUALSCREEN);
    int vh = GetSystemMetrics(SM_CYVIRTUALSCREEN);
    if (vw < 2) vw = 2;
    if (vh < 2) vh = 2;
    *ox = (LONG)(((double)(x - vx) * 65535.0) / (double)(vw - 1) + 0.5);
    *oy = (LONG)(((double)(y - vy) * 65535.0) / (double)(vh - 1) + 0.5);
}

static int send_move(int x, int y) {
    INPUT in;
    ZeroMemory(&in, sizeof(in));
    in.type = INPUT_MOUSE;
    to_absolute(x, y, &in.mi.dx, &in.mi.dy);
    in.mi.dwFlags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK;
    return SendInput(1, &in, sizeof(INPUT)) == 1;
}

typedef BOOL (WINAPI *SetDpiCtxFn)(HANDLE);

/* Call once per process: per-monitor DPI awareness + 1 ms scheduler granularity. */
GI_EXPORT int gi_init(void) {
    LARGE_INTEGER f;
    QueryPerformanceFrequency(&f);
    g_freq = (double)f.QuadPart;
    HMODULE u32 = GetModuleHandleA("user32.dll");
    if (u32) {
        SetDpiCtxFn fn = (SetDpiCtxFn)GetProcAddress(u32, "SetProcessDpiAwarenessContext");
        if (fn) fn((HANDLE)-4); /* DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 */
    }
    timeBeginPeriod(1);
    return 1;
}

GI_EXPORT int gi_version(void) { return 1; }

/*
 * Replay a pointer path. Returns the number of events sent, or -1 if the
 * user moved the real mouse during playback (we stop at once and yield).
 * `abort_flag` (may be NULL) is polled between events to cancel playback.
 */
GI_EXPORT int gi_mouse_path(const gi_point *pts, int n, volatile int *abort_flag) {
    if (g_freq == 0.0) gi_init();
    double start = now_s();
    int sent = 0;
    POINT expect = {0, 0};
    int have_expect = 0;
    for (int i = 0; i < n; i++) {
        if (abort_flag && *abort_flag) break;
        wait_until(start + pts[i].t);
        if (have_expect) {
            POINT now;
            /* cursor moved away from where we left it: a person is using the mouse */
            if (GetCursorPos(&now) && (abs(now.x - expect.x) > 3 || abs(now.y - expect.y) > 3)) return -1;
        }
        sent += send_move(pts[i].x, pts[i].y);
        expect.x = pts[i].x;
        expect.y = pts[i].y;
        have_expect = 1;
    }
    return sent;
}

/* Milliseconds since the last real (or injected) input on this machine. */
GI_EXPORT unsigned int gi_idle_ms(void) {
    LASTINPUTINFO li;
    li.cbSize = sizeof(li);
    if (!GetLastInputInfo(&li)) return 0;
    return GetTickCount() - li.dwTime;
}

/* button: 0 left, 1 right, 2 middle */
GI_EXPORT int gi_mouse_button(int button, int down) {
    static const DWORD flags[3][2] = {
        {MOUSEEVENTF_LEFTUP, MOUSEEVENTF_LEFTDOWN},
        {MOUSEEVENTF_RIGHTUP, MOUSEEVENTF_RIGHTDOWN},
        {MOUSEEVENTF_MIDDLEUP, MOUSEEVENTF_MIDDLEDOWN},
    };
    if (button < 0 || button > 2) return 0;
    INPUT in;
    ZeroMemory(&in, sizeof(in));
    in.type = INPUT_MOUSE;
    in.mi.dwFlags = flags[button][down ? 1 : 0];
    return SendInput(1, &in, sizeof(INPUT)) == 1;
}

/* delta in WHEEL_DELTA units (120 = one notch). Positive = away from user. */
GI_EXPORT int gi_wheel(int delta, int horizontal) {
    INPUT in;
    ZeroMemory(&in, sizeof(in));
    in.type = INPUT_MOUSE;
    in.mi.mouseData = (DWORD)delta;
    in.mi.dwFlags = horizontal ? MOUSEEVENTF_HWHEEL : MOUSEEVENTF_WHEEL;
    return SendInput(1, &in, sizeof(INPUT)) == 1;
}

/* Key by virtual-key + scan code so the page sees a real `code` (e.g. "KeyA"). */
GI_EXPORT int gi_key(unsigned short vk, int extended, int down) {
    INPUT in;
    ZeroMemory(&in, sizeof(in));
    in.type = INPUT_KEYBOARD;
    in.ki.wVk = vk;
    in.ki.wScan = (WORD)MapVirtualKeyW(vk, MAPVK_VK_TO_VSC);
    in.ki.dwFlags = (extended ? KEYEVENTF_EXTENDEDKEY : 0) | (down ? 0 : KEYEVENTF_KEYUP);
    return SendInput(1, &in, sizeof(INPUT)) == 1;
}

/* Fallback for characters not on the active keyboard layout. */
GI_EXPORT int gi_unicode(unsigned short ch, int down) {
    INPUT in;
    ZeroMemory(&in, sizeof(in));
    in.type = INPUT_KEYBOARD;
    in.ki.wScan = ch;
    in.ki.dwFlags = KEYEVENTF_UNICODE | (down ? 0 : KEYEVENTF_KEYUP);
    return SendInput(1, &in, sizeof(INPUT)) == 1;
}

/* Returns VkKeyScanW result: low byte VK, high byte shift state; -1 if unmapped. */
GI_EXPORT short gi_vk_for_char(unsigned short ch) {
    return VkKeyScanW((WCHAR)ch);
}

GI_EXPORT int gi_cursor_pos(int *x, int *y) {
    POINT p;
    if (!GetCursorPos(&p)) return 0;
    *x = p.x;
    *y = p.y;
    return 1;
}
