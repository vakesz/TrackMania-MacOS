/* Add, change and remove a menu bar icon. With an argument, keep the icon for that many
 * seconds and print the clicks it gets: a right click opens a menu whose Quit ends the
 * program with success, and a run that is never quit from the menu fails. */
#include <windows.h>
#include <shellapi.h>
#include <stdio.h>
#include <stdlib.h>

#define TRAY_MESSAGE (WM_APP + 1)
#define QUIT_ITEM 1

static int quit_chosen;

static LRESULT CALLBACK window_proc(HWND window, UINT message, WPARAM wparam, LPARAM lparam)
{
    if (message == TRAY_MESSAGE)
    {
        POINT at;

        if (lparam == WM_MOUSEMOVE) return 0;
        GetCursorPos(&at);
        printf("tray message %#lx, pointer %ld,%ld\n", (long)lparam, at.x, at.y);
        if (lparam == WM_RBUTTONUP)
        {
            HMENU menu = CreatePopupMenu();

            AppendMenuA(menu, MF_STRING, 2, "Tray icon test");
            AppendMenuA(menu, MF_STRING, QUIT_ITEM, "Quit");
            SetForegroundWindow(window);
            if (TrackPopupMenu(menu, TPM_RETURNCMD | TPM_RIGHTBUTTON, at.x, at.y, 0, window, NULL) == QUIT_ITEM)
            {
                quit_chosen = 1;
                PostQuitMessage(0);
            }
            DestroyMenu(menu);
        }
        return 0;
    }
    if (message == WM_TIMER) PostQuitMessage(0);
    return DefWindowProcA(window, message, wparam, lparam);
}

int main(int argc, char **argv)
{
    WNDCLASSA class = {.lpfnWndProc = window_proc, .hInstance = GetModuleHandleA(NULL),
                       .lpszClassName = "TrayIconTest"};
    int seconds = argc > 1 ? atoi(argv[1]) : 0;
    NOTIFYICONDATAA icon = {.cbSize = sizeof(icon), .uID = 1, .uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP,
                            .uCallbackMessage = TRAY_MESSAGE, .szTip = "Tray icon test"};
    HWND window;
    MSG message;

    setvbuf(stdout, NULL, _IONBF, 0);
    if (!RegisterClassA(&class) ||
        !(window = CreateWindowA("TrayIconTest", "", WS_POPUP, 0, 0, 1, 1, NULL, NULL, class.hInstance, NULL)))
    {
        fprintf(stderr, "no window (error %lu)\n", GetLastError());
        return 1;
    }
    icon.hWnd = window;
    icon.hIcon = LoadIconA(NULL, (LPCSTR)IDI_WARNING);
    if (!Shell_NotifyIconA(NIM_ADD, &icon))
    {
        fprintf(stderr, "the icon was not added\n");
        return 1;
    }
    icon.hIcon = LoadIconA(NULL, (LPCSTR)IDI_INFORMATION);
    if (!Shell_NotifyIconA(NIM_MODIFY, &icon))
    {
        fprintf(stderr, "the icon was not changed\n");
        return 1;
    }
    if (seconds)
    {
        SetTimer(window, 1, seconds * 1000, NULL);
        while (GetMessageA(&message, NULL, 0, 0) > 0)
        {
            TranslateMessage(&message);
            DispatchMessageA(&message);
        }
    }
    if (!Shell_NotifyIconA(NIM_DELETE, &icon))
    {
        fprintf(stderr, "the icon was not removed\n");
        return 1;
    }
    if (seconds && !quit_chosen)
    {
        fprintf(stderr, "nobody chose Quit in the icon's menu\n");
        return 1;
    }
    printf("tray icon: %s\n", seconds ? "quit from its menu" : "added, changed and removed");
    return 0;
}
