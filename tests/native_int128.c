typedef unsigned __int128 uint128;

static uint128 global_value = 5;
static uint128 global_array[2] = {3, 7};
struct int128_pair {
    uint128 value;
    int number;
};
static struct int128_pair global_pair = {9, 4};

static uint128 make128(unsigned long long high, unsigned long long low)
{
    return ((uint128)high << 64) | (uint128)low;
}

static __int128 identity(__int128 value)
{
    return value;
}

static long long low64(__int128 value)
{
    return (long long)value;
}

int main(void)
{
    __int128 signed_value = -100;
    uint128 value = make128(0x0100000000000000ULL, 0x0000000000003039ULL);
    uint128 divisor = 10000;
    uint128 quotient = value / divisor;
    uint128 remainder = value % divisor;
    uint128 sum = value + 0;
    uint128 difference = value - 0;
    uint128 product = value * divisor;
    uint128 braced = {5};
    uint128 braced_array[2] = {3, 7};
    struct int128_pair local_pair = {9, 4};
    unsigned short digit = remainder;
    unsigned char bytes[2] = {1, 2};
    unsigned char *byte_pointer = bytes;
    unsigned char byte_value = 4;
    int iterations = 0;
    int failures = 0;

#define CHECK(condition) do { if (!(condition)) failures++; } while (0)

    CHECK(sizeof(signed_value) == 16);
    CHECK(_Alignof(__int128) == 8);
    *byte_pointer++ |= byte_value;
    CHECK(bytes[0] == 5 && bytes[1] == 2 && byte_pointer == bytes + 1);
    CHECK(global_value == 5 && global_array[0] == 3 && global_array[1] == 7);
    CHECK(global_pair.value == 9 && global_pair.number == 4);
    CHECK(braced == 5 && braced_array[0] == 3 && braced_array[1] == 7);
    CHECK(local_pair.value == 9 && local_pair.number == 4);
    CHECK((long long)(signed_value / 7) == -14);
    CHECK((long long)(signed_value % 7) == -2);
    CHECK(signed_value < 0 && signed_value < 7);
    CHECK((long long)(-signed_value) == 100);
    CHECK(low64(identity(signed_value)) == -100);
    CHECK(low64(identity(-100)) == -100);

    signed_value++;
    CHECK(signed_value == -99);
    signed_value--;
    CHECK(signed_value == -100);

    CHECK(quotient == make128(0x00068db8bac710ULL, 0xcb295e9e1b089a03ULL));
    CHECK(remainder == 6921);
    CHECK(sum == value);
    CHECK(difference == value);
    CHECK(product == make128(0x1000000000000000ULL, 0x0000000075bb290ULL));
    CHECK((value >> 64) == make128(0, 0x0100000000000000ULL));
    CHECK(digit == 6921);

    signed_value = make128(0xf123456789abcdefULL, 0xfedcba9876543210ULL);
    CHECK(signed_value < 0);
    CHECK(signed_value < identity(1));

    value = 100;
    while (value) {
        value = value / 10;
        iterations++;
    }
    CHECK(iterations == 3);
    CHECK(!value);
    CHECK(_Generic((__int128)0, __int128: 1, unsigned __int128: 2) == 1);
    CHECK(_Generic((unsigned __int128)0, __int128: 1, unsigned __int128: 2) == 2);

#undef CHECK
    return failures;
}
