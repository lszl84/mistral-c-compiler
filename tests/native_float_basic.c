float f = 1.5f;
float g = 2.25f;

int main(void) {
    float h = f + g;
    if (h != 3.75f) return 1;
    if ((double)h != 3.75) return 2;
    float negative = -f;
    if (negative != -1.5f) return 3;
    return 0;
}
