/* SPDX-License-Identifier: GPL-2.0 OR BSD-3-Clause */
#ifndef __RTW89_SDIO_H__
#define __RTW89_SDIO_H__

#include <linux/mmc/sdio_func.h>
#include "core.h"
#include "txrx.h"

#define RTW89_SDIO_LOCAL_START		0x1000
#define RTW89_SDIO_LOCAL_END		0x1F00

#define R_AX_SDIO_INDIRECT_ADDR		0x1040
#define B_AX_INDIRECT_RDY		BIT(31)
#define R_AX_SDIO_INDIRECT_DATA		0x1044
#define R_AX_SDIO_INDIRECT_CTRL		0x1048
#define B_AX_INDIRECT_REG_SIZE		GENMASK(1, 0)
#define B_AX_INDIRECT_REG_W		BIT(2)
#define B_AX_INDIRECT_REG_R		BIT(3)

#define R_AX_HCI_OPT_CTRL		0x0074
#define R_AX_SDIO_TX_CTRL		0x1000
#define B_AX_CMD53_TX_FORMAT		BIT(13)
#define B_AX_RXINT_READ_MASK_DIS	BIT(3)
#define R_AX_SDIO_BUS_CTRL		0x1084
#define B_AX_EN_RPT_TXCRC		BIT(9)
#define R_AX_SDIO_TXPG_WP		0x1110
#define B_AX_SDIO_WP_AVAL_PG		GENMASK(12, 0)
/* Pages in use, two channels to a register */
#define R_AX_SDIO_TXPG_0		0x1114
#define B_AX_SDIO_USE_PG		GENMASK(12, 0)
#define B_AX_SDIO_ACH12_AVAL_PG		GENMASK(28, 16)
#define R_AX_SDIO_HIMR			0x1100
#define B_AX_SDIO_RX_REQUEST_INT_EN	BIT(0)
#define R_AX_SDIO_RX_REQ_LEN		0x1108
#define B_AX_SDIO_RX_REQ_LEN		GENMASK(17, 0)
#define B_AX_PLE_BURST_READ		BIT(24)
#define B_AX_SDIO_DATA_PAD_SMT		BIT(19)

#define RTW89_SDIO_TX_BASE		0x10000
#define RTW89_SDIO_TX_CH		GENMASK(15, 12)
#define RTW89_SDIO_TX_LEN		GENMASK(11, 0)
/* The largest firmware packet takes this many buffer pages. */
#define RTW89_SDIO_H2C_PAGES		32

#define RTW89_SDIO_BLOCK_SIZE		512

#define RTW89_SDIO_TX_QUEUE_LEN		64
/* Firmware download queues a few hundred packets at once */
#define RTW89_SDIO_H2C_QUEUE_LEN	1024
#define RTW89_SDIO_PLE_PAGE		128
/* Room the chip adds to every frame: reserved space and payload descriptor */
#define RTW89_SDIO_PLE_OVERHEAD		(32 + 24)

#define RTW89_SDIO_RX_FIFO		0x1F00
#define RTW89_SDIO_RX_BUF_SIZE		SZ_64K
#define RTW89_SDIO_RX_ALIGN		8
#define RTW89_SDIO_RX_TRIES		3

#define RTW89_SDIO_PHY_START		0x10000
/* The largest address a CMD53 can carry */
#define RTW89_SDIO_ADDR_MAX		0x1FFFF
#define RTW89_SDIO_IO_TRIES		3

#define RTW89_SDIO_CMAC_START		0xC000
#define RTW89_SDIO_CMAC_END		0xFFFF
#define RTW89_SDIO_CMAC_RETRY		10

struct rtw89_sdio {
	struct rtw89_dev *rtwdev;
	struct sdio_func *func;
	u8 *rx_buf;
	bool intr_enabled; /* protected by the SDIO host claim */
	struct workqueue_struct *tx_wq;
	struct delayed_work tx_work;
	struct sk_buff_head tx_queue[RTW89_TXCH_NUM];
};

int rtw89_sdio_probe(struct sdio_func *func,
		     const struct rtw89_driver_info *info);
void rtw89_sdio_remove(struct sdio_func *func);

#endif
