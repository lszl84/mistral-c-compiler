int main(void) {
    int i = 0;
    int s = 0;
    while (i < 4) {
        s = s + i * i;
        i++;
    }
    do {
        s = s - 1;
    } while (s > 10);
    return s + ((i == 4 && s > 0) ? 1 : 0);
}
