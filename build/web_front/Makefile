# PC build (tests):                  make
# Controller build (static, armhf):   make arm
# Tests (Linux):                      make test
CFLAGS ?= -O2 -Wall -Wextra

all: web_front

web_front: web_front.c
	$(CC) $(CFLAGS) -o $@ web_front.c

arm: web_front.c
	arm-linux-gnueabihf-gcc $(CFLAGS) -mcpu=cortex-a9 -mfpu=neon -mfloat-abi=hard -static -s -o web_front.arm web_front.c

test: web_front.c
	$(CC) -O1 -g -Wall -Wextra -fsanitize=address,undefined -o web_front.test web_front.c
	python3 test_web_front.py ./web_front.test

clean:
	rm -f web_front web_front.arm web_front.test
