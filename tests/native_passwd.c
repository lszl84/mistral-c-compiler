#include <pwd.h>
#include <unistd.h>
#include <string.h>

int main(void) {
    struct passwd pwbuf;
    struct passwd *pw = 0;
    struct passwd *direct;
    char buf[1024];
    int rc = getpwuid_r(geteuid(), &pwbuf, buf, sizeof buf, &pw);
    if (rc != 0 || pw == 0 || pw->pw_name == 0) return 1;
    direct = getpwuid(geteuid());
    if (direct == 0 || direct->pw_name == 0) return 2;
    if (strcmp(pw->pw_name, direct->pw_name) != 0) return 3;
    if (sizeof(struct passwd) != 72) return 4;
    if (offsetof(struct passwd, pw_dir) != 48) return 5;
    return 0;
}
