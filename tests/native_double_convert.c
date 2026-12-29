static double calculate(void) {
    double d = 1;
    double m = 10;
    return d * m + 1;
}

int main(void) {
    if (calculate() != 11.0) return 1;
    return 0;
}
