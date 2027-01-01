#include <pthread.h>

int value = 0;

static void *worker(void *arg) {
    for (int i = 0; i < 10000; i++) __atomic_fetch_add(&value, 1, __ATOMIC_SEQ_CST);
    return 0;
}

int main(void) {
    pthread_t a, b;
    if (pthread_create(&a, 0, worker, 0) != 0) return 1;
    if (pthread_create(&b, 0, worker, 0) != 0) return 2;
    if (pthread_join(a, 0) != 0 || pthread_join(b, 0) != 0) return 3;
    return value == 20000 ? 0 : 4;
}
