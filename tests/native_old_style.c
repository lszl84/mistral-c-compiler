static float seen;

float old_float(x)
float x;
{
    return 2.0 * x;
}

float later();
void old_void(float);

int main(void) {
    float later();

    if (old_float(2.0) != 4.0) return 1;
    if (later(10.0) != 30.0) return 2;
    if (old_float(2.0f) != 4.0f) return 3;
    if (later(10.0f) != 30.0f) return 4;
    old_void(1);
    if (seen != 1.0f) return 5;
    return 0;
}

float later(x)
float x;
{
    return 3.0 * x;
}

void old_void(a)
float a;
{
    seen = a;
}
