/* A fake libgpiod 2.x, just large enough to drive bind_linux_gpios() past a
 * real GPIO device. LD_PRELOADed, so these five symbols win over the system
 * libgpiod and every other libgpiod symbol still resolves to the real library.
 *
 * Why this exists: patches/0001-pinmap-libgpiod-2.x.patch replaced the removed
 * gpiod_chip_label() with the 2.x chip-info pair. It compiled, but the patched
 * lines had never once executed, because /dev/gpiochip0 on the bench laptop is
 * root-owned at mode 600 with no group, so bind_linux_gpios() returns at the
 * open call. Interposing here runs the real compiled code path with no root and
 * no hardware. See tools/gpio_label_check.sh.
 *
 * What this does NOT prove: that the system libgpiod returns a sensible label
 * for a real chip. That is the library's own contract. What it proves is that
 * our code calls the 2.x API in the right order, carries the label out, frees
 * the info object before closing the chip, and closes the chip on the error
 * path too.
 *
 * FAKE_LABEL=<text>   the label to hand back (default pinctrl-fake-2711)
 * FAKE_INFO_NULL=1    make gpiod_chip_get_info fail, to exercise the error path
 * FAKE_SCAN_MISMATCH=1  hand back a DIFFERENT label from the second call on, so
 *                     the probe and the chip scan disagree -- which is the one
 *                     condition that makes portduino's getLine() abort, and so
 *                     the condition bind_linux_gpios() now pre-flights
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct gpiod_chip { int tag; };
struct gpiod_chip_info { char label[64]; };

static struct gpiod_chip g_chip = { 0x6368 };
static struct gpiod_chip_info g_info;
static int g_info_calls = 0;

struct gpiod_chip *gpiod_chip_open(const char *path) {
	fprintf(stderr, "[fake] gpiod_chip_open(\"%s\") -> chip\n", path ? path : "(null)");
	return &g_chip;
}

struct gpiod_chip_info *gpiod_chip_get_info(struct gpiod_chip *c) {
	(void)c;
	if (getenv("FAKE_INFO_NULL")) {
		fprintf(stderr, "[fake] gpiod_chip_get_info -> NULL\n");
		return NULL;
	}
	const char *l = getenv("FAKE_LABEL");
	const int nth = g_info_calls++;
	if (getenv("FAKE_SCAN_MISMATCH") && nth > 0) {
		/* The probe (the first call) got the real label; every chip the scan
		 * then opens claims a different one, so nothing matches. */
		snprintf(g_info.label, sizeof(g_info.label), "some-other-chip");
	} else {
		snprintf(g_info.label, sizeof(g_info.label), "%s",
		         l ? l : "pinctrl-fake-2711");
	}
	fprintf(stderr, "[fake] gpiod_chip_get_info -> info\n");
	return &g_info;
}

const char *gpiod_chip_info_get_label(struct gpiod_chip_info *i) {
	fprintf(stderr, "[fake] gpiod_chip_info_get_label -> \"%s\"\n", i->label);
	return i->label;
}

/* Both of these report whether they were handed OUR object. A "FOREIGN
 * POINTER" line would mean the code under test mixed up the chip and the info
 * handle, which is the mistake the 1.x-to-2.x change invites. */
void gpiod_chip_info_free(struct gpiod_chip_info *i) {
	fprintf(stderr, "[fake] gpiod_chip_info_free(%s)\n",
	        i == &g_info ? "ours" : "FOREIGN POINTER");
}

void gpiod_chip_close(struct gpiod_chip *c) {
	fprintf(stderr, "[fake] gpiod_chip_close(%s)\n",
	        c == &g_chip ? "ours" : "FOREIGN POINTER");
}
