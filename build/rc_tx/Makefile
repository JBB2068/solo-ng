CFLAGS ?= -O2 -Wall -Wextra

all: rc_tx

rc_tx: rc_tx.c
	$(CC) $(CFLAGS) -o $@ rc_tx.c -lm

# Controller (i.MX6, Cortex-A9). Static, so Artoo's old glibc does not matter.
arm: rc_tx.c
	arm-linux-gnueabihf-gcc $(CFLAGS) -mcpu=cortex-a9 -mfpu=neon -mfloat-abi=hard -static -s -o rc_tx.arm rc_tx.c -lm

test: rc_tx
	python3 test_rc_tx.py ./rc_tx

clean:
	rm -f rc_tx rc_tx.arm
