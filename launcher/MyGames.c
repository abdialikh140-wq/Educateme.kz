/* Маленький MyGames.exe: запускает приложение встроенным Python без консоли. */
#include <windows.h>
#include <wchar.h>

int WINAPI wWinMain(HINSTANCE a, HINSTANCE b, PWSTR args, int show) {
    static wchar_t dir[32768], exe[32768], cmd[32768];
    DWORD n = GetModuleFileNameW(NULL, dir, 32000);
    wchar_t *slash = n && n < 32000 ? wcsrchr(dir, L'\\') : NULL;
    if (!slash) return 1;
    *slash = 0;
    _snwprintf(exe, 32767, L"%ls\\python\\pythonw.exe", dir);
    if (GetFileAttributesW(exe) == INVALID_FILE_ATTRIBUTES) {
        MessageBoxW(NULL, L"Сначала распакуй весь архив: правый клик по нему, «Извлечь все». "
                          L"Потом запусти MyGames.exe из распакованной папки.", L"Мои игры", MB_ICONINFORMATION);
        return 1;
    }
    _snwprintf(cmd, 32767, L"\"%ls\" \"%ls\\app\\app.py\" %ls", exe, dir, args);
    STARTUPINFOW si = {sizeof si};
    PROCESS_INFORMATION pi;
    if (!CreateProcessW(exe, cmd, NULL, NULL, FALSE, 0, NULL, dir, &si, &pi)) {
        MessageBoxW(NULL, L"Не удалось запустить программу. Возможно, её заблокировал антивирус.",
                    L"Мои игры", MB_ICONERROR);
        return 1;
    }
    AllowSetForegroundWindow(pi.dwProcessId);
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return 0;
}
