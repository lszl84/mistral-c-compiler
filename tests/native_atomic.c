struct Pair {
    char bytes[4];
};

int main(void) {
    int value = 100;
    int expected = 100;
    if (!__atomic_compare_exchange_n(&value, &expected, 200, 0,
                                     __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST)) return 1;
    if (value != 200 || expected != 100) return 2;
    expected = 0;
    if (__atomic_compare_exchange_n(&value, &expected, 300, 0,
                                    __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST)) return 3;
    if (value != 200 || expected != 200) return 4;
    int old = __atomic_fetch_add(&value, 5, __ATOMIC_RELAXED);
    if (old != 200 || value != 205) return 5;
    value = 5;
    old = __atomic_fetch_nand(&value, 1, __ATOMIC_RELAXED);
    if (old != 5 || value != -2) return 6;
    if (__atomic_add_fetch(&value, 2, __ATOMIC_RELAXED) != 0) return 7;
    value = 5;
    old = __atomic_fetch_or(&value, 2, __ATOMIC_RELAXED);
    if (old != 5 || value != 7) return 10;
    long long value64 = 10;
    long long expected64 = 10;
    if (!__atomic_compare_exchange_n(&value64, &expected64, 20, 0,
                                     __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST)) return 11;
    old = __atomic_fetch_or(&value64, 5, __ATOMIC_RELAXED);
    if (old != 20 || value64 != 21) return 12;
    if (__atomic_exchange_n(&value64, 7, __ATOMIC_RELAXED) != 21 || value64 != 7) return 13;

    struct Pair destination = {0, 0, 0, 0};
    struct Pair source = {1, 2, 3, 4};
    atomic_store(&destination, source);
    if (destination.bytes[0] != 1 || destination.bytes[3] != 4) return 8;

    signed char narrow = -2;
    short shorter = -2;
    if (narrow != -2 || shorter != -2) return 9;

    void (*fence)(memory_order) = &atomic_signal_fence;
    fence(memory_order_seq_cst);
    __atomic_thread_fence(__ATOMIC_SEQ_CST);
    return 0;
}
