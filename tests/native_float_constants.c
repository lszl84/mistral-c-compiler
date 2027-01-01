#include <float.h>

int main(void) {
    double maximum = DBL_MAX;
    double minimum = DBL_MIN;
    float float_maximum = FLT_MAX;

    if (!(maximum > 1.0e308)) return 1;
    if (!(minimum > 0.0)) return 2;
    if (!(float_maximum > 3.0e38F)) return 3;
    if (!(DBL_EPSILON > 0.0)) return 4;
    if (!(DBL_MAX > DBL_MIN)) return 5;
    return 0;
}
