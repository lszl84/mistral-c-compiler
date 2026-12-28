int main(void) {
    int i = 0;
    int sum = 0;
    for (i = 0; i < 5; i++) {
        if (i == 2) {
            continue;
        }
        sum = sum + i;
    }
    return sum;
}
