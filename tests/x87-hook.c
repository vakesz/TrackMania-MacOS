/* Exits 0 only if x87sidecar translated this program's x87 code.
 * At 64-bit precision the sidecar computes in binary64, so the low 11 bits of
 * each 80-bit result below are zero. Rosetta's own x87 code computes all 64
 * significand bits and sets some of them, whether it was translated now or
 * saved earlier. If the sidecar ever gains 80-bit arithmetic, this needs
 * another sign of the hook. */
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define X87_CASE(name, code)                                                      \
    static __attribute__((noinline)) uint64_t name(void)                         \
    {                                                                             \
        unsigned char value[10];                                                  \
        unsigned short saved, extended = 0x037f;                                  \
        uint64_t significand;                                                     \
        __asm__ volatile("fnstcw %0; fldcw %2; " code "; fstpt %1; fldcw %0"      \
                         : "=m"(saved), "=m"(value)                               \
                         : "m"(extended), "m"(three), "m"(tiny)                   \
                         : "st", "st(1)", "memory");                              \
        memcpy(&significand, value, 8);                                           \
        return significand;                                                       \
    }

static const float three = 3.0f;
static const float tiny = 0x1p-60f;

X87_CASE(divide, "fld1; fdivs %3")
X87_CASE(square_root, "flds %3; fsqrt")
X87_CASE(add, "fld1; fadds %4")

int main(void)
{
    static const struct {
        const char *name;
        uint64_t (*run)(void);
    } cases[] = {{"1/3", divide}, {"sqrt(3)", square_root}, {"1+2^-60", add}};
    unsigned missed = 0;

    for (unsigned i = 0; i < sizeof(cases) / sizeof(cases[0]); ++i) {
        uint64_t significand = cases[i].run();
        int hooked = (significand & 0x7ff) == 0;
        printf("%s = %016llx: %s\n", cases[i].name, (unsigned long long)significand,
               hooked ? "hooked" : "NOT hooked");
        missed += !hooked;
    }
    return missed != 0;
}
