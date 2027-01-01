typedef struct Bounded Bounded;
static const int bound_values[] = {[4] = 20};
struct Bounded {
    int values[sizeof(bound_values) / sizeof(bound_values[0])];
};

struct Node {
    struct Node *next;
};

int main(void) {
    char buffer[sizeof(long)];
    long seed = 1;
    buffer[0] = 3;
    if (sizeof(buffer) != 8) return 1;
    if (seed != 1) return 2;
    if (buffer[0] != 3) return 3;
    {
        struct Bounded bounded;
        if (sizeof(bounded.values) != 5 * sizeof(int)) return 4;
        if (sizeof(bounded) != 5 * sizeof(int)) return 5;
    }
    return 0;
}
