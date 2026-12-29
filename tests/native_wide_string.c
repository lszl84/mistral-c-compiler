#include <wchar.h>

int main(void) {
    wchar_t text[] = L"hello$$你好¢¢世界€€world";
    wchar_t *p = text;
    int count = 0;
    while (*p) {
        count++;
        p++;
    }
    if (count != 20) return 1;
    if (sizeof(text) != 84) return 2;
    if (text[7] != 0x4f60 || text[8] != 0x597d || text[13] != 0x20ac) return 3;
    return 0;
}
