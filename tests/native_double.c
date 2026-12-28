double half(double x) {
    return x * 0.5;
}

int main(void) {
    double x = 3.0;
    double y = half(x);
    return (int)(y + 0.25);
}
