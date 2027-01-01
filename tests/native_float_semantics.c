#include <math.h>

static float update(float res, float curw)
{
    return (res < 0) ? curw : 1.0 - (1.0 - res) * (1.0 - curw);
}

int main(void)
{
    double nan_value = 0.0 / 0.0;
    float nan_float = 0.0f / 0.0f;

    if (nan_value == nan_value || nan_value < 1.0 || nan_value <= 1.0 ||
        nan_value > 1.0 || nan_value >= 1.0 || !(nan_value != nan_value))
        return 1;
    if (nan_float == nan_float || nan_float < 1.0f || nan_float <= 1.0f ||
        nan_float > 1.0f || nan_float >= 1.0f || !(nan_float != nan_float))
        return 2;
    if (NAN < 0.0 || !(NAN != NAN))
        return 3;
    if (update(-1.0f, 0.5f) != 0.5f || update(0.5f, 0.5f) != 0.75f)
        return 4;
    return 0;
}
