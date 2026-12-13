// SPDX-License-Identifier: GPL-2.0 OR BSD-3-Clause

#include <linux/iopoll.h>
#include <linux/module.h>
#include "debug.h"
#include "sdio.h"
#include "txrx.h"

static struct sdio_func *rtw89_sdio_func(struct rtw89_dev *rtwdev)
{
	struct rtw89_sdio *rtwsdio = (struct rtw89_sdio *)rtwdev->priv;

	return rtwsdio->func;
}

static bool rtw89_sdio_is_local(u32 addr)
{
	return addr >= RTW89_SDIO_LOCAL_START && addr < RTW89_SDIO_LOCAL_END;
}

static void rtw89_sdio_read_bytes(struct sdio_func *func, u32 addr, u8 *buf,
				  int len, int *err)
{
	int i;

	for (i = 0; i < len && !*err; i++)
		buf[i] = sdio_readb(func, addr + i, err);
}

static void rtw89_sdio_write_bytes(struct sdio_func *func, u32 addr,
				   const u8 *buf, int len, int *err)
{
	int i;

	for (i = 0; i < len && !*err; i++)
		sdio_writeb(func, buf[i], addr + i, err);
}

static int rtw89_sdio_indirect_xfer(struct sdio_func *func, u32 addr, u8 ctrl)
{
	__le32 cmd = cpu_to_le32(addr | B_AX_INDIRECT_RDY);
	int ret, err = 0;
	u8 status;

	rtw89_sdio_write_bytes(func, R_AX_SDIO_INDIRECT_ADDR, (u8 *)&cmd,
			       sizeof(cmd), &err);
	if (!err)
		sdio_writeb(func, ctrl, R_AX_SDIO_INDIRECT_CTRL, &err);
	if (err)
		return err;

	ret = read_poll_timeout(sdio_readb, status,
				err || (status & (B_AX_INDIRECT_RDY >> 24)),
				10, 10000, false,
				func, R_AX_SDIO_INDIRECT_ADDR + 3, &err);

	return err ?: ret;
}

/*
 * The indirect window works whether the MAC is powered or not, which plain
 * access to registers outside the SDIO block does not.
 */
static void rtw89_sdio_indirect_read(struct sdio_func *func, u32 addr, u8 *buf,
				     int len, int *err)
{
	int step = IS_ALIGNED(addr, len) ? len : 1;
	int i;

	for (i = 0; i < len && !*err; i += step) {
		*err = rtw89_sdio_indirect_xfer(func, addr + i,
						B_AX_INDIRECT_REG_R);
		if (!*err)
			rtw89_sdio_read_bytes(func, R_AX_SDIO_INDIRECT_DATA,
					      buf + i, step, err);
	}
}

static void rtw89_sdio_indirect_write(struct sdio_func *func, u32 addr,
				      const u8 *buf, int len, int *err)
{
	int step = IS_ALIGNED(addr, len) ? len : 1;
	u8 ctrl = B_AX_INDIRECT_REG_W |
		  FIELD_PREP(B_AX_INDIRECT_REG_SIZE, ilog2(step));
	int i;

	for (i = 0; i < len && !*err; i += step) {
		rtw89_sdio_write_bytes(func, R_AX_SDIO_INDIRECT_DATA, buf + i,
				       step, err);
		if (!*err)
			*err = rtw89_sdio_indirect_xfer(func, addr + i, ctrl);
	}
}

static u32 rtw89_sdio_read(struct rtw89_dev *rtwdev, u32 addr, int len)
{
	struct sdio_func *func = rtw89_sdio_func(rtwdev);
	__le32 data = 0;
	int err = 0;

	sdio_claim_host(func);
	if (rtw89_sdio_is_local(addr))
		rtw89_sdio_read_bytes(func, addr, (u8 *)&data, len, &err);
	else
		rtw89_sdio_indirect_read(func, addr, (u8 *)&data, len, &err);
	sdio_release_host(func);

	if (err) {
		dev_warn_ratelimited(&func->dev, "read%d 0x%x failed: %d\n",
				     len * 8, addr, err);
		return RTW89_R32_DEAD;
	}

	return le32_to_cpu(data);
}

static void rtw89_sdio_write(struct rtw89_dev *rtwdev, u32 addr, u32 val,
			     int len)
{
	struct sdio_func *func = rtw89_sdio_func(rtwdev);
	__le32 data = cpu_to_le32(val);
	int err = 0;

	sdio_claim_host(func);
	if (rtw89_sdio_is_local(addr))
		rtw89_sdio_write_bytes(func, addr, (u8 *)&data, len, &err);
	else
		rtw89_sdio_indirect_write(func, addr, (u8 *)&data, len, &err);
	sdio_release_host(func);

	if (err)
		dev_warn_ratelimited(&func->dev, "write%d 0x%x failed: %d\n",
				     len * 8, addr, err);
}

static u8 rtw89_sdio_ops_read8(struct rtw89_dev *rtwdev, u32 addr)
{
	return rtw89_sdio_read(rtwdev, addr, 1);
}

static u16 rtw89_sdio_ops_read16(struct rtw89_dev *rtwdev, u32 addr)
{
	return rtw89_sdio_read(rtwdev, addr, 2);
}

static u32 rtw89_sdio_ops_read32(struct rtw89_dev *rtwdev, u32 addr)
{
	return rtw89_sdio_read(rtwdev, addr, 4);
}

static void rtw89_sdio_ops_write8(struct rtw89_dev *rtwdev, u32 addr, u8 val)
{
	rtw89_sdio_write(rtwdev, addr, val, 1);
}

static void rtw89_sdio_ops_write16(struct rtw89_dev *rtwdev, u32 addr, u16 val)
{
	rtw89_sdio_write(rtwdev, addr, val, 2);
}

static void rtw89_sdio_ops_write32(struct rtw89_dev *rtwdev, u32 addr, u32 val)
{
	rtw89_sdio_write(rtwdev, addr, val, 4);
}

static int rtw89_sdio_ops_mac_pre_init(struct rtw89_dev *rtwdev)
{
	u32 val;

	rtw89_write32_set(rtwdev, R_AX_HCI_OPT_CTRL, B_AX_SDIO_DATA_PAD_SMT);

	val = rtw89_read32(rtwdev, R_AX_SDIO_TX_CTRL);
	val &= ~B_AX_CMD53_TX_FORMAT;
	val |= B_AX_RXINT_READ_MASK_DIS;
	rtw89_write32(rtwdev, R_AX_SDIO_TX_CTRL, val);

	rtw89_write16_set(rtwdev, R_AX_SDIO_BUS_CTRL, B_AX_EN_RPT_TXCRC);

	return 0;
}

static int rtw89_sdio_ops_mac_pre_deinit(struct rtw89_dev *rtwdev)
{
	return 0;
}

static int rtw89_sdio_write_port(struct rtw89_dev *rtwdev, u8 ch_dma,
				 const void *data, unsigned int len)
{
	struct sdio_func *func = rtw89_sdio_func(rtwdev);
	u32 addr = RTW89_SDIO_TX_BASE |
		   FIELD_PREP(RTW89_SDIO_TX_CH, ch_dma) |
		   FIELD_PREP(RTW89_SDIO_TX_LEN, DIV_ROUND_UP(len, 8));
	unsigned int size;
	u8 *buf;
	int ret;

	size = sdio_align_size(func, ALIGN(len, 8));
	buf = kzalloc(size, GFP_KERNEL);
	if (!buf)
		return -ENOMEM;

	memcpy(buf, data, len);

	sdio_claim_host(func);
	ret = sdio_memcpy_toio(func, addr, buf, size);
	sdio_release_host(func);

	kfree(buf);

	return ret;
}

static int rtw89_sdio_ops_tx_write(struct rtw89_dev *rtwdev,
				   struct rtw89_core_tx_request *tx_req)
{
	struct rtw89_sdio *rtwsdio = (struct rtw89_sdio *)rtwdev->priv;
	struct rtw89_tx_desc_info *desc_info = &tx_req->desc_info;
	u32 txdesc_size = rtwdev->chip->h2c_desc_size;
	struct sk_buff *skb = tx_req->skb;
	void *txdesc;
	int ret;

	if (tx_req->tx_type != RTW89_CORE_TX_TYPE_FWCMD)
		return -EOPNOTSUPP;

	txdesc = skb_push(skb, txdesc_size);
	memset(txdesc, 0, txdesc_size);
	rtw89_chip_fill_txdesc_fwcmd(rtwdev, desc_info, txdesc);

	ret = rtw89_sdio_write_port(rtwdev, desc_info->ch_dma, skb->data,
				    skb->len);
	if (ret) {
		rtw89_err(rtwdev, "failed to write %u bytes: %d\n", skb->len,
			  ret);
		return ret;
	}

	rtwsdio->h2c_count++;
	dev_kfree_skb_any(skb);

	return 0;
}

static void rtw89_sdio_ops_tx_kick_off(struct rtw89_dev *rtwdev, u8 txch)
{
}

static u32
rtw89_sdio_ops_check_and_reclaim_tx_resource(struct rtw89_dev *rtwdev, u8 txch)
{
	u32 val;
	int ret;

	if (txch != RTW89_TXCH_CH12)
		return 0;

	ret = read_poll_timeout(rtw89_read32, val,
				FIELD_GET(B_AX_SDIO_ACH12_AVAL_PG, val) >=
				RTW89_SDIO_H2C_PAGES,
				100, 100000, false, rtwdev, R_AX_SDIO_TXPG_WP);
	if (ret) {
		rtw89_err(rtwdev, "no room for firmware packet: 0x%08x\n", val);
		return 0;
	}

	return FIELD_GET(B_AX_SDIO_ACH12_AVAL_PG, val);
}

static const struct rtw89_hci_ops rtw89_sdio_ops = {
	.read8		= rtw89_sdio_ops_read8,
	.read16		= rtw89_sdio_ops_read16,
	.read32		= rtw89_sdio_ops_read32,
	.write8		= rtw89_sdio_ops_write8,
	.write16	= rtw89_sdio_ops_write16,
	.write32	= rtw89_sdio_ops_write32,

	.mac_pre_init	= rtw89_sdio_ops_mac_pre_init,
	.mac_pre_deinit	= rtw89_sdio_ops_mac_pre_deinit,

	.tx_write	= rtw89_sdio_ops_tx_write,
	.tx_kick_off	= rtw89_sdio_ops_tx_kick_off,
	.check_and_reclaim_tx_resource =
		rtw89_sdio_ops_check_and_reclaim_tx_resource,
};

int rtw89_sdio_probe(struct sdio_func *func,
		     const struct rtw89_driver_info *info)
{
	struct rtw89_sdio *rtwsdio;
	struct rtw89_dev *rtwdev;
	int ret;

	rtwdev = rtw89_alloc_ieee80211_hw(&func->dev, sizeof(*rtwsdio), info);
	if (!rtwdev)
		return -ENOMEM;

	rtwsdio = (struct rtw89_sdio *)rtwdev->priv;
	rtwsdio->func = func;

	rtwdev->hci.ops = &rtw89_sdio_ops;
	rtwdev->hci.type = RTW89_HCI_TYPE_SDIO;
	rtwdev->hci.dle_type = RTW89_HCI_DLE_TYPE_SDIO;

	sdio_claim_host(func);
	ret = sdio_enable_func(func);
	if (!ret) {
		ret = sdio_set_block_size(func, RTW89_SDIO_BLOCK_SIZE);
		if (ret)
			sdio_disable_func(func);
	}
	sdio_release_host(func);
	if (ret) {
		rtw89_err(rtwdev, "failed to set up SDIO function: %d\n", ret);
		goto err_free_hw;
	}

	ret = rtw89_core_init(rtwdev);
	if (ret) {
		rtw89_err(rtwdev, "failed to initialise core: %d\n", ret);
		goto err_disable_func;
	}

	ret = rtw89_chip_info_setup(rtwdev);
	rtw89_info(rtwdev, "chip cut %u, %u firmware packets sent, setup returned %d\n",
		   rtwdev->hal.cv, rtwsdio->h2c_count, ret);
	if (ret)
		goto err_core_deinit;

	rtw89_info(rtwdev, "MAC address %pM\n", rtwdev->efuse.addr);

	sdio_set_drvdata(func, rtwdev);

	return 0;

err_core_deinit:
	rtw89_core_deinit(rtwdev);
err_disable_func:
	sdio_claim_host(func);
	sdio_disable_func(func);
	sdio_release_host(func);
err_free_hw:
	rtw89_free_ieee80211_hw(rtwdev);

	return ret;
}
EXPORT_SYMBOL(rtw89_sdio_probe);

void rtw89_sdio_remove(struct sdio_func *func)
{
	struct rtw89_dev *rtwdev = sdio_get_drvdata(func);

	rtw89_core_deinit(rtwdev);
	sdio_claim_host(func);
	sdio_disable_func(func);
	sdio_release_host(func);
	rtw89_free_ieee80211_hw(rtwdev);
}
EXPORT_SYMBOL(rtw89_sdio_remove);

MODULE_DESCRIPTION("Realtek 802.11ax SDIO driver");
MODULE_LICENSE("Dual BSD/GPL");
