/* Hand-written C reference for the fib(24) benchmark (gcc -O2). */
#include <stdio.h>

static long long fib(long long n) {
    if (n < 2) return n;
    return fib(n - 1) + fib(n - 2);
}

int main(void) {
    printf("%lld\n", fib(24));
    return 0;
}
