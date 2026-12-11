// Host-side stand-ins for the STM32 pieces gfx.cpp and ui_updater.cpp use.
// Included (as stm32/common.h, ili9341parallel.h, ...) by sim.sh's copies.
#ifndef SIM_STUBS_H
#define SIM_STUBS_H
#include <stdint.h>
#include <string.h>
#include <assert.h>

#define ALWAYS_INLINE inline __attribute__ ((always_inline))
#define ASSERT(_x) assert(_x)
#define MIN(a,b) ((a)<(b)?(a):(b))
#define MAX(a,b) ((a)>(b)?(a):(b))
#define DBG(x)
#ifndef arraysize
#define arraysize(a) (sizeof(a) / sizeof((a)[0]))
#endif

template <typename T> ALWAYS_INLINE T scale(T value, T minIn, T maxIn, T minOut, T maxOut)
{
    ASSERT(minIn <= value && value <= maxIn);
    T rangeIn = (maxIn - minIn);
    ASSERT(rangeIn);
    T rangeOut = (maxOut - minOut);
    return (((value - minIn) * rangeOut) / rangeIn) + minOut;
}

namespace SysTime {
typedef uint64_t Ticks;
extern Ticks fakeNow;
inline Ticks now() { return fakeNow; }
inline Ticks sTicks(unsigned s) { return Ticks(s) * 1000000; }
inline Ticks msTicks(unsigned ms) { return Ticks(ms) * 1000; }
}
#endif
