static int answer(void) {
    return 42;
}

static int (*answer_pointer)(void) = answer;

int main(void) {
    if (answer_pointer() != 42) return 1;
    return 0;
}
