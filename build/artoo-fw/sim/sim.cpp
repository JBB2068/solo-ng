// Render UiUpdater's host text page on the PC with the firmware's own gfx.cpp,
// ui_updater.cpp and (stock) font assets, into a 320x240 PPM.
//   sim <out.ppm> <text with \n escapes> [<second text: repaint over the first>]
#include "ili9341parallel.h"
#include "ui_updater.h"
#include "flightmanager.h"
#include <stdio.h>
#include <stdlib.h>
#include <string>

SysTime::Ticks SysTime::fakeNow = 1000000;
FlightManager FlightManager::instance;
ILI9341Parallel ILI9341Parallel::lcd;

static std::string unescape(const char *s)
{
    std::string o;
    for (; *s; s++) {
        if (s[0] == '\\' && s[1] == 'n') { o += '\n'; s++; }
        else o += *s;
    }
    return o;
}

int main(int argc, char **argv)
{
    UiUpdater u;
    std::string t = unescape(argv[2]);
    u.setHostText(reinterpret_cast<const uint8_t*>(t.c_str()), t.size());
    u.init(Event::HostTextChanged);
    unsigned fullPixels = ILI9341Parallel::lcd.written;
    if (argc > 3) {
        ILI9341Parallel::lcd.written = 0;
        std::string t2 = unescape(argv[3]);
        u.setHostText(reinterpret_cast<const uint8_t*>(t2.c_str()), t2.size());
        u.update();
        fprintf(stderr, "repaint wrote %u pixels (full page %u)\n", ILI9341Parallel::lcd.written, fullPixels);
    }
    SysTime::fakeNow += SysTime::sTicks(UiUpdater::TextTimeoutS + 1);
    fprintf(stderr, "after timeout update() -> %d (1 = page left)\n", u.update());

    FILE *f = fopen(argv[1], "wb");
    fprintf(f, "P6 320 240 255\n");
    for (unsigned i = 0; i < 320 * 240; i++) {
        uint16_t c = ILI9341Parallel::lcd.fb[i];
        // ILI9341 format as in assetgen: blue bits 15-11, green 10-5, red 4-0
        unsigned char rgb[3] = { (unsigned char)((c & 0x1f) << 3), (unsigned char)(((c >> 5) & 0x3f) << 2),
                                 (unsigned char)(((c >> 11) & 0x1f) << 3) };
        fwrite(rgb, 1, 3, f);
    }
    fclose(f);
    return 0;
}
