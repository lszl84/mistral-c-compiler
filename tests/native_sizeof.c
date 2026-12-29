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
    return 0;
}
