typedef const volatile int Array2x3[2][3];
volatile int *const restrict crpvi;

int const_return(void);
_Static_assert(__builtin_types_compatible_p(__typeof__(const_return()) *, int *),
               "function return qualifiers are ignored");
_Static_assert(__builtin_types_compatible_p(typeof_unqual(crpvi) *, volatile int **),
               "typeof_unqual preserves the pointee qualifier");
_Static_assert(__builtin_types_compatible_p(typeof_unqual(Array2x3) *, int (*)[2][3]),
               "typeof_unqual removes array element qualifiers");

void pointer_parameters(int *const cp, int *volatile vp, int *restrict rp) {
    _Static_assert(_Generic(&cp, int *const *: 1, default: 0), "const pointer");
    _Static_assert(_Generic(&vp, int *volatile *: 1, default: 0), "volatile pointer");
    _Static_assert(_Generic(&rp, int *restrict *: 1, default: 0), "restrict pointer");
}

void array_parameters(int ca[const 2], int va[volatile 2], int ra[restrict 2]) {
    _Static_assert(_Generic(&ca, int *const *: 1, default: 0), "const array parameter");
    _Static_assert(_Generic(&va, int *volatile *: 1, default: 0), "volatile array parameter");
    _Static_assert(_Generic(&ra, int *restrict *: 1, default: 0), "restrict array parameter");
}

void bounds(int n) {
    _Static_assert(__builtin_types_compatible_p(int[n], int[4]), "VLA compatibility");
}

int const_return(void) {
    return 0;
}

int main(void) {
    int value = 0;
    int *pointer = 0;
    if (_Generic(value, int: 1, default: 0) != 1) return 1;
    if (_Generic(pointer, int *: 1, default: 0) != 1) return 2;
    if (const_return() != 0) return 3;
    return 0;
}
