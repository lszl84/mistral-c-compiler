#include <stdio.h>
#define A 3
#define B (A * 2)
#if defined A && B == 6 && !0
#define PICK 11
#elif 1
#define PICK 22
#else
#define PICK 33
#endif
#ifdef NOPE
int bad = 1;
#else
int good = PICK;
#endif
#ifndef NOPE
int also_good = 4;
#endif
int main(void) { printf("%d %d\n", good, also_good); return 0; }
