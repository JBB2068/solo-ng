# Native build (for previews/tests):   make
# Controller build (static, armhf):    make arm
CFLAGS ?= -O2 -Wall -Wextra -Wno-misleading-indentation
all: hdmi_osd
font_atlas.h: bake_font.py
	python3 bake_font.py $@
hdmi_osd: hdmi_osd.c font_atlas.h
	$(CC) $(CFLAGS) -o $@ hdmi_osd.c -lm
arm: hdmi_osd.c font_atlas.h
	arm-linux-gnueabihf-gcc $(CFLAGS) -mcpu=cortex-a9 -mfpu=neon -mfloat-abi=hard -static -s -o hdmi_osd.arm hdmi_osd.c -lm
clean:
	rm -f hdmi_osd hdmi_osd.arm
