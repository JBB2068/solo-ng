// Render UiTopBar (the build's ui_topbar.cpp) into a 320x240 PPM; see topbar.sh.
#include "ili9341parallel.h"
#include "ui_topbar.h"
#include "ui.h"
#include "battery.h"
#include <stdio.h>
#include <stdlib.h>

SysTime::Ticks SysTime::fakeNow = 1000000;
ILI9341Parallel ILI9341Parallel::lcd;
Ui Ui::instance;
Battery Battery::instance;
FlightManager FlightManager::instance;
bool Telemetry::isEkfGpsOk(uint16_t) { return true; }

int main(int argc, char **argv)
{
    Telemetry &tv = FlightManager::instance.tv;
    tv.clear();
    tv.numSatellites = atoi(argv[2]);
    tv.battMillivolts = atoi(argv[3]);
    tv.battLevel = atoi(argv[4]);
    tv.ekfFlags = 0;

    UiTopBar bar;
    bar.init();
    bar.onShotChanged(argc > 5 ? argv[5] : "");
    bar.update();

    FILE *f = fopen(argv[1], "wb");
    fprintf(f, "P6 320 240 255\n");
    for (unsigned i = 0; i < 320 * 240; i++) {
        uint16_t c = ILI9341Parallel::lcd.fb[i];
        unsigned char rgb[3] = { (unsigned char)((c & 0x1f) << 3), (unsigned char)(((c >> 5) & 0x3f) << 2),
                                 (unsigned char)(((c >> 11) & 0x1f) << 3) };
        fwrite(rgb, 1, 3, f);
    }
    fclose(f);
    return 0;
}
