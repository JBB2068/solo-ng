# PC build (tests):                  make
# Controller build (static, armhf):   make arm
# Tests (Linux, root, ffmpeg):        make test
CFLAGS ?= -O2 -Wall -Wextra

all: cockpit_video

cockpit_video: cockpit_video.c
	$(CC) $(CFLAGS) -o $@ cockpit_video.c

arm: cockpit_video.c
	arm-linux-gnueabihf-gcc $(CFLAGS) -mcpu=cortex-a9 -mfpu=neon -mfloat-abi=hard -static -s -o cockpit_video.arm cockpit_video.c

test: cockpit_video.c
	$(CC) -O1 -g -Wall -Wextra -fsanitize=address,undefined -o cockpit_video.test cockpit_video.c
	python3 test_cockpit_video.py ./cockpit_video.test

clean:
	rm -f cockpit_video cockpit_video.arm cockpit_video.test
