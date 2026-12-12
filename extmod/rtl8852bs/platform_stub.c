// SPDX-License-Identifier: GPL-2.0
/* Replaces the SpacemiT vendor hooks: power comes from mmc-pwrseq in the DT. */
#include <drv_types.h>

void platform_wifi_get_oob_irq(int *oob_irq) { }
void platform_wifi_mac_addr(u8 *mac_addr) { }
int platform_wifi_power_on(void) { return 0; }
void platform_wifi_power_off(void) { }
