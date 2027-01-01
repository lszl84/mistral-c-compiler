struct Bound { int value; };

int main(void) {
    struct Bound bound;
    unsigned char id;
    int negative = -1;
    int count = 0;

    bound.value = -1;
    for (id = 0; id <= bound.value; id++) {
        count++;
        if (count > 2) return 1;
    }
    if (count != 0) return 2;

    id = 255;
    if (id <= negative) return 3;
    id = 0;
    if (!(id > negative)) return 4;

    bound.value = 2;
    count = 0;
    for (id = 0; id <= bound.value; id++) count++;
    if (count != 3) return 5;
    return 0;
}
