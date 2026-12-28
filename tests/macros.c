#include <stdio.h>
#define SQUARE(x) ((x) * (x))
#define STR(x) #x
#define CAT(a,b) a##b
#define VALUE 7
#if VALUE > 5 && defined(VALUE)
int enabled = 1;
#else
int enabled = 0;
#endif
int main(void) {
    int ab = 3;
    int CAT(c,d) = 9;
    printf("%d %d %s %d %d\n", SQUARE(4), ab, STR(hello), enabled, cd);
    return 0;
}
