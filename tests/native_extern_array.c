extern int values[4];
int values[] = {1, 2};

int main(void) {
    if (values[0] != 1 || values[1] != 2) return 1;
    if (values[2] != 0 || values[3] != 0) return 2;
    return 0;
}
