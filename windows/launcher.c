#include <windows.h>
#include <wchar.h>

static int show_error(const wchar_t *message) {
    MessageBoxW(NULL, message, L"ThinkSmart 灯带管理", MB_OK | MB_ICONERROR);
    return 1;
}

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE previous, PWSTR args, int show) {
    (void)instance;
    (void)previous;
    (void)show;
    wchar_t folder[8192], python[8192], command[16384];
    DWORD count = GetModuleFileNameW(NULL, folder, ARRAYSIZE(folder));
    if (!count || count >= ARRAYSIZE(folder))
        return show_error(L"无法获取程序目录。");
    wchar_t *slash = wcsrchr(folder, L'\\');
    if (!slash)
        return show_error(L"无法获取程序目录。");
    *slash = L'\0';
    if (*args && wcscmp(args, L"--demo ready") && wcscmp(args, L"--demo missing")
              && wcscmp(args, L"--demo denied") && wcscmp(args, L"--demo unsupported"))
        return show_error(L"启动参数无效。");

    int result = swprintf(python, ARRAYSIZE(python), L"%ls\\runtime\\pythonw.exe", folder);
    if (result < 0 || result >= ARRAYSIZE(python))
        return show_error(L"程序路径过长。");
    result = swprintf(command, ARRAYSIZE(command), L"\"%ls\" -I -B -X utf8 \"%ls\\app\\start.py\" %ls", python, folder, args);
    if (result < 0 || result >= ARRAYSIZE(command))
        return show_error(L"程序路径过长。");

    STARTUPINFOW startup = {.cb = sizeof(startup)};
    PROCESS_INFORMATION process;
    if (!CreateProcessW(python, command, NULL, NULL, FALSE, 0, NULL, folder, &startup, &process))
        return show_error(L"无法启动。请完整解压程序包，并保留 runtime 与 app 目录。");
    CloseHandle(process.hThread);
    CloseHandle(process.hProcess);
    return 0;
}
