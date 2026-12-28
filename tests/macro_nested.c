#include <stdio.h>
#define ADD(a,b) ((a)+(b))
#define TWICE(x) ADD(x,x)
#define SUM(...) sum(__VA_ARGS__)
#define sum(...) ((__VA_ARGS__))
#define STR2(x) STR1(x)
#define STR1(x) #x
#define EMPTY()
int main(void) {
    int x = TWICE(3) + ADD(2, 4);
    int y = SUM(1, 2, 3);
    printf("%d %d %s\n", x, y, STR2(abc));
    return EMPTY() 0;
}
