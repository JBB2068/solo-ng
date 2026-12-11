CFLAGS ?= -O2 -Wall -Wextra

all: dvr_rec

dvr_rec: dvr_rec.c
	$(CC) $(CFLAGS) -o $@ dvr_rec.c

arm: dvr_rec.c
	arm-linux-gnueabihf-gcc $(CFLAGS) -mcpu=cortex-a9 -mfpu=neon -mfloat-abi=hard -static -s -o dvr_rec.arm dvr_rec.c

clean:
	rm -f dvr_rec dvr_rec.arm
