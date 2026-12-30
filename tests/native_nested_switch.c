static int choose(int value) {
    switch (value) {
    case 1: {
        case 2:
            return 7;
    }
    default:
        return 0;
    }
}

int main(void) {
    if (choose(2) != 7) return 1;
    if (choose(1) != 7) return 2;
    if (choose(3) != 0) return 3;
    return 0;
}
