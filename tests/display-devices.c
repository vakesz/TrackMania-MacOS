/* Print the display devices Wine lists, then check that OpenGL starts and draws. */
#include <windows.h>
#include <GL/gl.h>
#include <stdio.h>

static int print_devices(void)
{
    DISPLAY_DEVICEA adapter = {.cb = sizeof(adapter)};
    int primary = 0;

    for (DWORD i = 0; EnumDisplayDevicesA(NULL, i, &adapter, 0); i++)
    {
        DEVMODEA mode = {.dmSize = sizeof(mode)};
        DISPLAY_DEVICEA monitor = {.cb = sizeof(monitor)};
        DWORD modes = 0;

        while (EnumDisplaySettingsA(adapter.DeviceName, modes, &mode)) modes++;
        printf("%s, %s, %s, flags %#lx, %lu modes\n", adapter.DeviceName, adapter.DeviceString,
               adapter.DeviceID, adapter.StateFlags, modes);
        for (DWORD j = 0; EnumDisplayDevicesA(adapter.DeviceName, j, &monitor, 0); j++)
            printf("  %s, %s\n", monitor.DeviceString, monitor.DeviceID);
        if (modes && (adapter.StateFlags & DISPLAY_DEVICE_PRIMARY_DEVICE)) primary = 1;
    }
    return primary;
}

int main(void)
{
    PIXELFORMATDESCRIPTOR format = {.nSize = sizeof(format), .nVersion = 1, .cColorBits = 32,
                                    .dwFlags = PFD_DRAW_TO_WINDOW | PFD_SUPPORT_OPENGL | PFD_DOUBLEBUFFER};
    HWND window = CreateWindowA("STATIC", "", WS_POPUP | WS_VISIBLE, 0, 0, 64, 64, NULL, NULL, NULL, NULL);
    HDC dc = GetDC(window);
    unsigned char pixel[4] = {0};
    HGLRC context;
    GLenum error;
    int index;

    if (!print_devices())
    {
        fprintf(stderr, "no primary display device with a mode\n");
        return 1;
    }
    index = ChoosePixelFormat(dc, &format);
    if (!index || !SetPixelFormat(dc, index, &format) || !(context = wglCreateContext(dc)) ||
        !wglMakeCurrent(dc, context))
    {
        fprintf(stderr, "OpenGL did not start (error %lu)\n", GetLastError());
        return 1;
    }
    printf("%s, %s, %d pixel formats\n", (const char *)glGetString(GL_RENDERER),
           (const char *)glGetString(GL_VERSION), DescribePixelFormat(dc, 1, 0, NULL));
    glClearColor(1, 0, 1, 1);
    glClear(GL_COLOR_BUFFER_BIT);
    glReadPixels(32, 32, 1, 1, GL_RGBA, GL_UNSIGNED_BYTE, pixel);
    error = glGetError();
    wglMakeCurrent(NULL, NULL);
    wglDeleteContext(context);
    if (error || pixel[0] != 255 || pixel[1] || pixel[2] != 255)
    {
        fprintf(stderr, "OpenGL drew %u %u %u (error %#x)\n", pixel[0], pixel[1], pixel[2], error);
        return 1;
    }
    return 0;
}
