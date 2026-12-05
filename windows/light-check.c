#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <setupapi.h>
#include <hidsdi.h>
#include <hidpi.h>
#include <stdio.h>
#include <stdarg.h>
#include <string.h>
#include <wchar.h>

static FILE *log_file;
static ULONGLONG started;
static volatile LONG interrupted;
static WCHAR log_path[32768];
static int probe_result = 6;

static void record(const char *format, ...) {
    SYSTEMTIME utc;
    char message[1024];
    char line[1200];
    va_list args;

    GetSystemTime(&utc);
    va_start(args, format);
    vsnprintf(message, sizeof(message), format, args);
    va_end(args);
    snprintf(line, sizeof(line), "%04u-%02u-%02uT%02u:%02u:%02u.%03uZ [+%.3fs] %s\n",
             utc.wYear, utc.wMonth, utc.wDay, utc.wHour, utc.wMinute,
             utc.wSecond, utc.wMilliseconds, (GetTickCount64() - started) / 1000.0, message);
    fputs(line, stdout);
    fflush(stdout);
    if (log_file) {
        fputs(line, log_file);
        fflush(log_file);
    }
}

static void inspect_usb(void) {
    HDEVINFO devices = SetupDiGetClassDevsW(NULL, L"USB", NULL, DIGCF_PRESENT | DIGCF_ALLCLASSES);
    if (devices == INVALID_HANDLE_VALUE) {
        record("USB PnP 枚举失败，Win32=%lu", GetLastError());
        return;
    }
    unsigned found = 0;
    for (DWORD index = 0; ; ++index) {
        SP_DEVINFO_DATA device = {.cbSize = sizeof(device)};
        if (!SetupDiEnumDeviceInfo(devices, index, &device)) {
            DWORD error = GetLastError();
            if (error != ERROR_NO_MORE_ITEMS) record("USB PnP 读取中断，Win32=%lu", error);
            break;
        }
        WCHAR id[512];
        if (!SetupDiGetDeviceInstanceIdW(devices, &device, id, ARRAYSIZE(id), NULL)) continue;
        if (_wcsnicmp(id, L"USB\\VID_17EF&PID_60DE", 21) &&
            _wcsnicmp(id, L"USB\\VID_17EF&PID_A025", 21)) continue;

        ++found;
        WCHAR service[128];
        if (!SetupDiGetDeviceRegistryPropertyW(devices, &device, SPDRP_SERVICE, NULL,
                                              (BYTE *)service, sizeof(service), NULL)) {
            swprintf(service, ARRAYSIZE(service), L"(Win32=%lu)", GetLastError());
        }
        WCHAR *instance = wcsrchr(id, L'\\');
        if (instance && instance != wcschr(id, L'\\')) *instance = L'\0';
        record("USB PnP %ls driver_service=%ls", id, service);
    }
    if (!found) record("当前 USB PnP 未发现 Lenovo 17EF:A025 或 17EF:60DE。");
    SetupDiDestroyDeviceInfoList(devices);
}

static BOOL supported_report(HANDLE device) {
    HIDD_ATTRIBUTES attributes = {.Size = sizeof(attributes)};
    PHIDP_PREPARSED_DATA parsed = NULL;
    if (!HidD_GetAttributes(device, &attributes) || attributes.VendorID != 0x17ef ||
        attributes.ProductID != 0xa025 || !HidD_GetPreparsedData(device, &parsed)) {
        record("无法确认 HID 标识或描述符，跳过该接口。");
        return FALSE;
    }
    HIDP_CAPS caps = {0};
    NTSTATUS status = HidP_GetCaps(parsed, &caps);
    char report[3];
    BOOL match = status == HIDP_STATUS_SUCCESS && caps.UsagePage == 0x0b &&
                 caps.Usage == 0x01 && caps.OutputReportByteLength == sizeof(report) &&
                 HidP_InitializeReportForID(HidP_Output, 0x02, parsed, report,
                                            sizeof(report)) == HIDP_STATUS_SUCCESS;
    record("HID A025 MI_05 usage=%04X/%04X input=%u output=%u feature=%u caps=0x%08lX report_02=%s",
           caps.UsagePage, caps.Usage, caps.InputReportByteLength, caps.OutputReportByteLength,
           caps.FeatureReportByteLength, (unsigned long)(ULONG)status, match ? "match" : "skip");
    HidD_FreePreparsedData(parsed);
    return match;
}

static HANDLE find_lamp(void) {
    static const WCHAR prefix[] = L"\\\\?\\hid#vid_17ef&pid_a025&mi_05";
    GUID hid_guid;
    HidD_GetHidGuid(&hid_guid);
    HDEVINFO devices = SetupDiGetClassDevsW(&hid_guid, NULL, NULL, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE);
    if (devices == INVALID_HANDLE_VALUE) {
        record("HID 枚举失败，Win32=%lu", GetLastError());
        return INVALID_HANDLE_VALUE;
    }
    WCHAR path[512] = {0};
    unsigned matches = 0;
    BOOL incomplete = FALSE;
    BOOL found_interface = FALSE;
    for (DWORD index = 0; ; ++index) {
        SP_DEVICE_INTERFACE_DATA interface = {.cbSize = sizeof(interface)};
        if (!SetupDiEnumDeviceInterfaces(devices, NULL, &hid_guid, index, &interface)) {
            DWORD error = GetLastError();
            if (error != ERROR_NO_MORE_ITEMS) {
                record("HID 枚举中断，Win32=%lu", error);
                incomplete = TRUE;
            }
            break;
        }
        union {
            SP_DEVICE_INTERFACE_DETAIL_DATA_W detail;
            BYTE storage[sizeof(DWORD) + 1024 * sizeof(WCHAR)];
        } result = {0};
        result.detail.cbSize = sizeof(result.detail);
        if (!SetupDiGetDeviceInterfaceDetailW(devices, &interface, &result.detail,
                                              sizeof(result.storage), NULL, NULL)) {
            record("HID 路径读取失败，Win32=%lu", GetLastError());
            incomplete = TRUE;
            continue;
        }
        const WCHAR *candidate = result.detail.DevicePath;
        if (_wcsnicmp(candidate, prefix, ARRAYSIZE(prefix) - 1)) continue;
        WCHAR separator = candidate[ARRAYSIZE(prefix) - 1];
        if (separator != L'&' && separator != L'#') continue;
        found_interface = TRUE;
        HANDLE probe = CreateFileW(candidate, 0, FILE_SHARE_READ | FILE_SHARE_WRITE,
                                   NULL, OPEN_EXISTING, 0, NULL);
        if (probe == INVALID_HANDLE_VALUE) {
            record("A025 MI_05 无法打开检查句柄，Win32=%lu", GetLastError());
            incomplete = TRUE;
            continue;
        }
        if (supported_report(probe)) {
            ++matches;
            if (wcslen(candidate) < ARRAYSIZE(path)) wcscpy(path, candidate);
        }
        CloseHandle(probe);
    }
    SetupDiDestroyDeviceInfoList(devices);
    record("符合预期的电话 HID 灯效报告接口数=%u", matches);
    if (incomplete || matches != 1 || !*path) {
        if (!incomplete) probe_result = found_interface ? 2 : 4;
        return INVALID_HANDLE_VALUE;
    }
    HANDLE device = CreateFileW(path, GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
                                NULL, OPEN_EXISTING, FILE_FLAG_OVERLAPPED, NULL);
    if (device == INVALID_HANDLE_VALUE) {
        DWORD error = GetLastError();
        if (error == ERROR_ACCESS_DENIED) probe_result = 5;
        if (error == ERROR_SHARING_VIOLATION) probe_result = 7;
        record("打开灯效写句柄失败，Win32=%lu (5=访问被拒绝，32=共享冲突)", error);
    } else {
        probe_result = 0;
        record("当前账户已打开灯效写句柄。");
    }
    return device;
}

static BOOL WINAPI on_console(DWORD type) {
    if (type != CTRL_C_EVENT && type != CTRL_BREAK_EVENT) return FALSE;
    InterlockedExchange(&interrupted, 1);
    return TRUE;
}

static BOOL wait_phase(unsigned seconds) {
    for (unsigned elapsed = 0; elapsed < seconds * 10; ++elapsed) {
        if (InterlockedCompareExchange(&interrupted, 0, 0)) return FALSE;
        Sleep(100);
    }
    return !InterlockedCompareExchange(&interrupted, 0, 0);
}

// These objects have process lifetime if a timed-out driver never acknowledges cancellation.
static OVERLAPPED io;
static BYTE packet[3];
static BOOL stranded;

static BOOL write_report(HANDLE device, unsigned state, BOOL simulate) {
    if (simulate) {
        record("模拟发送 report=02 %02X %02X", state & 0xff, state >> 8);
        return TRUE;
    }
    if (stranded) {
        record("先前写入仍未结束，无法发送恢复报告。");
        return FALSE;
    }
    ResetEvent(io.hEvent);
    packet[0] = 0x02;
    packet[1] = (BYTE)state;
    packet[2] = (BYTE)(state >> 8);
    DWORD written = 0;
    if (!WriteFile(device, packet, sizeof(packet), &written, &io)) {
        DWORD error = GetLastError();
        if (error == ERROR_IO_PENDING) {
            DWORD wait = WaitForSingleObject(io.hEvent, 2000);
            if (wait == WAIT_OBJECT_0) {
                error = GetOverlappedResult(device, &io, &written, FALSE) ? 0 : GetLastError();
            } else {
                error = wait == WAIT_TIMEOUT ? ERROR_TIMEOUT : GetLastError();
                CancelIoEx(device, &io);
                stranded = WaitForSingleObject(io.hEvent, 1000) != WAIT_OBJECT_0;
            }
        }
        if (error) {
            record("报告发送失败 report=02 %02X %02X Win32=%lu", state & 0xff, state >> 8, error);
            return FALSE;
        }
    }
    record("报告写入字节数=%lu/%zu report=02 %02X %02X，实际灯效待录像核对。",
           written, sizeof(packet), state & 0xff, state >> 8);
    return written == sizeof(packet);
}

static int light_test(HANDLE device, BOOL simulate) {
    static const struct { const char *name; unsigned flags; unsigned seconds; } phases[] = {
        {"空闲基准", 0x0000, 7},
        {"来电预设", 0x0002, 11},
        {"空闲对照", 0x0000, 7},
        {"常亮候选", 0x0080, 10},
        {"慢闪候选", 0x0100, 12},
        {"休眠候选", 0x0200, 18},
    };
    io.hEvent = CreateEventW(NULL, TRUE, FALSE, NULL);
    if (!io.hEvent) {
        record("无法创建报告写入事件，Win32=%lu", GetLastError());
        return 3;
    }
    record("录像同步倒计时 10 秒。");
    int result = 0;
    BOOL sent = FALSE;
    if (wait_phase(simulate ? 0 : 10)) {
        for (unsigned i = 0; i < ARRAYSIZE(phases); ++i) {
            record("阶段 %u/%zu %s，计划观察 %u 秒", i + 1, ARRAYSIZE(phases) + 1,
                   phases[i].name, phases[i].seconds);
            sent = TRUE;
            if (!write_report(device, phases[i].flags, simulate)) {
                result = 3;
                break;
            }
            if (!wait_phase(simulate ? 0 : phases[i].seconds)) break;
        }
    }
    if (sent) {
        record("恢复阶段 7/7 发送空闲状态");
        if (!write_report(device, 0, simulate)) result = 3;
        if (!result) wait_phase(simulate ? 0 : 7);
    }
    if (InterlockedCompareExchange(&interrupted, 0, 0)) {
        record("用户中止本次验收。");
        if (!result) result = 4;
    }
    if (!stranded) CloseHandle(io.hEvent);
    return result;
}

static int run_app_command(const char *state) {
    started = GetTickCount64();
    unsigned flags = 0;
    if (state) {
        if (!strcmp(state, "ringing")) flags = 0x0002;
        else if (!strcmp(state, "steady")) flags = 0x0080;
        else if (strcmp(state, "idle")) return 64;
    }
    HANDLE device = find_lamp();
    if (device == INVALID_HANDLE_VALUE) return probe_result;
    int result = 0;
    if (state) {
        io.hEvent = CreateEventW(NULL, TRUE, FALSE, NULL);
        if (!io.hEvent) result = 3;
        else {
            if (!write_report(device, flags, FALSE)) result = 3;
            if (!stranded) CloseHandle(io.hEvent);
        }
    }
    CloseHandle(device);
    return result;
}

int main(int argc, char **argv) {
    if (argc == 2 && !strcmp(argv[1], "--app-probe")) return run_app_command(NULL);
    if (argc == 3 && !strcmp(argv[1], "--app-state")) return run_app_command(argv[2]);
    BOOL simulate = argc == 2 && !strcmp(argv[1], "--simulate");
    BOOL inspect = argc == 2 && !strcmp(argv[1], "--inspect");
    if (argc > 1 && !simulate && !inspect) return 64;

    WCHAR filename[100];
    SYSTEMTIME utc;
    GetSystemTime(&utc);
    swprintf(filename, ARRAYSIZE(filename), L"ThinkSmart-Light-Check-%04u%02u%02u-%02u%02u%02u-%lu.log",
             utc.wYear, utc.wMonth, utc.wDay, utc.wHour, utc.wMinute, utc.wSecond, GetCurrentProcessId());
    DWORD path_size = GetModuleFileNameW(NULL, log_path, ARRAYSIZE(log_path));
    WCHAR *basename = wcsrchr(log_path, L'\\');
    if (!path_size || path_size >= ARRAYSIZE(log_path) || !basename ||
        (size_t)(basename + 1 - log_path) + wcslen(filename) >= ARRAYSIZE(log_path)) {
        fprintf(stderr, "Cannot resolve the test log location.\n");
        return 5;
    }
    wcscpy(basename + 1, filename);
    log_file = _wfopen(log_path, L"wb");
    if (!log_file) {
        fprintf(stderr, "Cannot write the test log. Extract the ZIP to a writable folder.\n");
        return 5;
    }
    started = GetTickCount64();
    SetConsoleCtrlHandler(on_console, TRUE);
    SetConsoleOutputCP(CP_UTF8);
    record("ThinkSmart 11H0 Windows 灯效验收 v0.1，日志 %ls", filename);
    if (simulate) {
        record("模拟模式，无硬件 I/O。");
        int result = light_test(NULL, TRUE);
        record("模拟流程完成，exit=%d", result);
        fclose(log_file);
        return result;
    }

    HANDLE lock = CreateMutexW(NULL, TRUE, L"Local\\ThinkSmartHub11H0LightCheck");
    DWORD lock_error = GetLastError();
    if (!lock || lock_error == ERROR_ALREADY_EXISTS) {
        record("验收程序正在运行或无法取得运行锁，Win32=%lu", lock_error);
        if (lock) CloseHandle(lock);
        fclose(log_file);
        return 5;
    }
    inspect_usb();
    HANDLE device = find_lamp();
    int result = 0;
    if (device == INVALID_HANDLE_VALUE) {
        record("当前未取得可用灯效写接口，本轮只完成诊断。");
        result = 2;
    } else {
        if (!inspect) result = light_test(device, FALSE);
        CloseHandle(device);
    }
    record("流程结束 exit=%d。独立熄灯、亮度和音频联动仍待 Windows 控制接口验证。", result);
    ReleaseMutex(lock);
    CloseHandle(lock);
    fclose(log_file);
    return result;
}
