#include <stdio.h>

static int add(int a, int b) { return a + b; }

int main(void) {
    int values[4] = {1, 2, 3, 4};
    int sum = 0;
    for (int i = 0; i < 4; i++) {
        sum += values[i];
    }
    printf("%d %d\n", sum, add(sum, 5));
    return 0;
}
