extern unsigned long strlen(const char *);

static int target(void) { return 42; }

int main(void) {
    {
        int target = 7;
        int strlen = 9;
        if (target != 7 || strlen != 9) return 1;
    }
    if (target() != 42) return 2;
    if (strlen("pycc") != 4) return 3;
    return 0;
}
