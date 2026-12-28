int putchar(int character);

int main(void) {
    int (*fp)(int) = putchar;
    return fp(65);
}
