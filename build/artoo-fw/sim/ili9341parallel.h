// Host stand-in for the LCD driver: a 320x240 framebuffer with the same
// window/cursor behaviour gfx.cpp relies on.
#ifndef ILI9341_PARALLEL_H
#define ILI9341_PARALLEL_H
#include "stm32/common.h"
#include "gfx.h"

class ILI9341Parallel
{
public:
    static const unsigned HEIGHT = 240;
    static const unsigned WIDTH = 320;
    static ILI9341Parallel lcd;

    uint16_t fb[WIDTH * HEIGHT];
    unsigned wx, wy, ww, wh, cx, cy, written;

    ILI9341Parallel() : fb(), wx(0), wy(0), ww(WIDTH), wh(HEIGHT), cx(0), cy(0), written(0) {}

    void init() {}
    void setRect(const Gfx::Rect & r) { wx = r.x; wy = r.y; ww = r.width; wh = r.height; cx = cy = 0; }
    void beginDrawingRegion(const Gfx::Rect & r) { setRect(r); }
    void advance() { if (++cx >= ww) { cx = 0; cy++; } }
    void drawPixelAtCursor(uint16_t c) {
        unsigned x = wx + cx, y = wy + cy;
        if (x < WIDTH && y < HEIGHT && cy < wh) { fb[y * WIDTH + x] = c; written++; }
        advance();
    }
    void skipPixel() { advance(); }
    void fill(uint16_t c, unsigned n) { while (n--) drawPixelAtCursor(c); }
};
#endif
