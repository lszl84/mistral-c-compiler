int main(void) {
    int x = 0;
    switch (2) {
        case 1:
            x = 1;
            break;
        case 2:
            x = 4;
            break;
        default:
            x = 9;
    }
    if (x == 4) {
        goto done;
    }
    x = 0;
done:
    return x;
}
