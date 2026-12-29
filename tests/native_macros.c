#define CAT2(a, b) a##b
#define CAT(a, b) CAT2(a, b)
#define AB(x) CAT(x, y)
#define P(A, B) A ## B ; bob
#define Q(A, B) A ## B+

#define PUSH_VALUE 111
#pragma push_macro("PUSH_VALUE")
#undef PUSH_VALUE
#define PUSH_VALUE 222
#pragma push_macro("PUSH_VALUE")
#undef PUSH_VALUE
#define PUSH_VALUE 333
#pragma pop_macro("PUSH_VALUE")
#pragma pop_macro("PUSH_VALUE")
_Static_assert(PUSH_VALUE == 111, "macro stack restoration");

int main(void) {
    int xy = 42;
    int bob, jim = 21;
    if (CAT(A, B)(x) != xy) return 1;
    bob = P(jim,) *= 2;
    if (bob != 42) return 2;
    jim = 60 Q(+,) 3;
    if (jim != 63) return 3;
    return 0;
}
