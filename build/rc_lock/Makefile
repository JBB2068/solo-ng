CFLAGS ?= -O2 -Wall -Wextra

all: rc_lock

rc_lock: rc_lock.c
	$(CC) $(CFLAGS) -o $@ rc_lock.c

# OpenIPC cameras (SigmaStar ssc338q / ssc30kq, Cortex-A7). Static, so the camera's libc
# does not matter.
arm: rc_lock.c
	arm-linux-gnueabihf-gcc $(CFLAGS) -march=armv7-a -mfloat-abi=hard -mfpu=vfpv3-d16 -static -s -o rc_lock.arm rc_lock.c

test: rc_lock
	python3 test_rc_lock.py ./rc_lock

clean:
	rm -f rc_lock rc_lock.arm
