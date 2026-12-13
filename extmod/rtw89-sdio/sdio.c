// SPDX-License-Identifier: GPL-2.0 OR BSD-3-Clause

#include <linux/iopoll.h>
#include <linux/module.h>
#include "debug.h"
#include "reg.h"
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

/*
 * The indirect window can stall on PHY registers, so reach those directly
 * whenever the chip is powered.
 */
static bool rtw89_sdio_is_direct(struct rtw89_dev *rtwdev, u32 addr, int len)
{
	return addr >= RTW89_SDIO_PHY_START && addr <= RTW89_SDIO_ADDR_MAX &&
	       IS_ALIGNED(addr, len) &&
	       test_bit(RTW89_FLAG_POWERON, rtwdev->flags);
}

static u32 rtw89_sdio_direct_read_once(struct sdio_func *func, u32 addr,
				       int len, int *err)
{
	switch (len) {
	case 1:
		return sdio_readb(func, addr, err);
	case 2:
		return sdio_readw(func, addr, err);
	default:
		return sdio_readl(func, addr, err);
	}
}

static u32 rtw89_sdio_direct_read(struct sdio_func *func, u32 addr, int len,
				  int *err)
{
	u32 val = 0;
	int i;

	for (i = 0; i < RTW89_SDIO_IO_TRIES; i++) {
		*err = 0;
		val = rtw89_sdio_direct_read_once(func, addr, len, err);
		if (!*err)
			break;
		dev_warn(&func->dev, "retry read 0x%x: %d\n", addr, *err);
	}

	return val;
}

static void rtw89_sdio_direct_write_once(struct sdio_func *func, u32 addr,
					 u32 val, int len, int *err)
{
	switch (len) {
	case 1:
		sdio_writeb(func, val, addr, err);
		break;
	case 2:
		sdio_writew(func, val, addr, err);
		break;
	default:
		sdio_writel(func, val, addr, err);
		break;
	}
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

static void rtw89_sdio_direct_write(struct sdio_func *func, u32 addr, u32 val,
				    int len, int *err)
{
	int i;

	for (i = 0; i < RTW89_SDIO_IO_TRIES; i++) {
		*err = 0;
		rtw89_sdio_direct_write_once(func, addr, val, len, err);
		if (!*err)
			break;
		dev_warn(&func->dev, "retry write 0x%x: %d\n", addr, *err);
	}
}

/* CMAC registers read as dead while their clock is gated. */
static u32 rtw89_sdio_read_cmac(struct sdio_func *func, u32 addr, int *err)
{
	__le32 data = 0, ck_en = cpu_to_le32(U32_MAX);
	int i;

	for (i = 0; i < RTW89_SDIO_CMAC_RETRY && !*err; i++) {
		rtw89_sdio_indirect_read(func, addr & ~3, (u8 *)&data, 4, err);
		if (le32_to_cpu(data) != RTW89_R32_DEAD)
			break;
		rtw89_sdio_indirect_write(func, R_AX_CK_EN, (u8 *)&ck_en, 4,
					  err);
	}

	return le32_to_cpu(data) >> ((addr & 3) * 8);
}

static u32 rtw89_sdio_read(struct rtw89_dev *rtwdev, u32 addr, int len)
{
	struct sdio_func *func = rtw89_sdio_func(rtwdev);
	__le32 data = 0;
	u32 val = 0;
	int err = 0;

	sdio_claim_host(func);
	if (addr >= RTW89_SDIO_CMAC_START && addr <= RTW89_SDIO_CMAC_END) {
		val = rtw89_sdio_read_cmac(func, addr, &err);
	} else if (rtw89_sdio_is_direct(rtwdev, addr, len)) {
		val = rtw89_sdio_direct_read(func, addr, len, &err);
	} else {
		if (rtw89_sdio_is_local(addr))
			rtw89_sdio_read_bytes(func, addr, (u8 *)&data, len,
					      &err);
		else
			rtw89_sdio_indirect_read(func, addr, (u8 *)&data, len,
						 &err);
		val = le32_to_cpu(data);
	}
	sdio_release_host(func);

	if (err) {
		dev_warn_ratelimited(&func->dev, "read%d 0x%x failed: %d\n",
				     len * 8, addr, err);
		return RTW89_R32_DEAD;
	}

	return val;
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
	else if (rtw89_sdio_is_direct(rtwdev, addr, len))
		rtw89_sdio_direct_write(func, addr, val, len, &err);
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
	rtw89_write32(rtwdev, R_AX_SDIO_HIMR, 0);

	return 0;
}

static void rtw89_sdio_set_intr(struct rtw89_dev *rtwdev, bool enable)
{
	rtw89_write32(rtwdev, R_AX_SDIO_HIMR,
		      enable ? B_AX_SDIO_RX_REQUEST_INT_EN : 0);
}

static int rtw89_sdio_ops_mac_post_init(struct rtw89_dev *rtwdev)
{
	rtw89_write32_clr(rtwdev, R_AX_RXDMA_SETTING, B_AX_PLE_BURST_READ);
	rtw89_sdio_set_intr(rtwdev, true);

	return 0;
}

static void rtw89_sdio_rx_parse(struct rtw89_dev *rtwdev, u8 *ptr, u32 len)
{
	struct rtw89_rx_desc_info desc_info;
	struct sk_buff *skb;
	u32 offset, next;

	while (len >= sizeof(struct rtw89_rxdesc_short)) {
		memset(&desc_info, 0, sizeof(desc_info));
		rtw89_chip_query_rxdesc(rtwdev, &desc_info, ptr, 0);

		offset = desc_info.offset + desc_info.rxd_len;
		if (len < offset + desc_info.pkt_size) {
			rtw89_debug(rtwdev, RTW89_DBG_HCI,
				    "truncated RX packet %u > %u\n",
				    offset + desc_info.pkt_size, len);
			return;
		}

		skb = rtw89_alloc_skb_for_rx(rtwdev, desc_info.pkt_size);
		if (!skb)
			return;

		skb_put_data(skb, ptr + offset, desc_info.pkt_size);
		rtw89_core_rx(rtwdev, &desc_info, skb);

		next = ALIGN(offset + desc_info.pkt_size, RTW89_SDIO_RX_ALIGN);
		if (next >= len)
			return;

		ptr += next;
		len -= next;
	}
}

/*
 * A failed read is repeated to drain the chip's FIFO, but what the repeat
 * returns can't be trusted, so the caller drops it and gets -EAGAIN.
 */
static int rtw89_sdio_read_fifo(struct rtw89_dev *rtwdev, u32 len)
{
	struct rtw89_sdio *rtwsdio = (struct rtw89_sdio *)rtwdev->priv;
	struct sdio_func *func = rtwsdio->func;
	int size = sdio_align_size(func, len);
	int err, i;

	for (i = 0; i < RTW89_SDIO_RX_TRIES; i++) {
		err = sdio_memcpy_fromio(func, rtwsdio->rx_buf,
					 RTW89_SDIO_RX_FIFO, size);
		if (!err)
			return i ? -EAGAIN : 0;

		rtw89_warn(rtwdev, "RX read of %u (%d) bytes failed: %d\n",
			   len, size, err);
	}

	return err;
}

static void rtw89_sdio_interrupt(struct sdio_func *func)
{
	struct rtw89_dev *rtwdev = sdio_get_drvdata(func);
	struct rtw89_sdio *rtwsdio = (struct rtw89_sdio *)rtwdev->priv;
	u32 len, total = 0;
	int err = 0;

	while (total < RTW89_SDIO_RX_BUF_SIZE) {
		len = sdio_readl(func, R_AX_SDIO_RX_REQ_LEN, &err);
		if (err) {
			rtw89_warn(rtwdev, "failed to read RX length: %d\n",
				   err);
			break;
		}

		len = FIELD_GET(B_AX_SDIO_RX_REQ_LEN, len);
		if (!len)
			break;

		if (len > RTW89_SDIO_RX_BUF_SIZE) {
			err = -EMSGSIZE;
			break;
		}

		err = rtw89_sdio_read_fifo(rtwdev, len);
		if (!err)
			rtw89_sdio_rx_parse(rtwdev, rtwsdio->rx_buf, len);
		else if (err == -EAGAIN)
			err = 0;
		else
			break;

		total += len;
	}

	/* The line stays asserted while data is pending, so mask it. */
	if (err) {
		rtw89_err(rtwdev, "RX failed, interrupt disabled: %d\n", err);
		rtw89_sdio_set_intr(rtwdev, false);
	}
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

static void rtw89_sdio_ops_nothing(struct rtw89_dev *rtwdev)
{
}

static int rtw89_sdio_ops_start(struct rtw89_dev *rtwdev)
{
	return 0;
}

static void rtw89_sdio_ops_stop(struct rtw89_dev *rtwdev)
{
	rtw89_write32(rtwdev, R_AX_SDIO_HIMR, 0);
}

static void rtw89_sdio_ops_pause(struct rtw89_dev *rtwdev, bool pause)
{
}

static void rtw89_sdio_ops_switch_mode(struct rtw89_dev *rtwdev, bool low_power)
{
}

static int rtw89_sdio_ops_deinit(struct rtw89_dev *rtwdev)
{
	return 0;
}

static int rtw89_sdio_ops_mac_lv1_rcvy(struct rtw89_dev *rtwdev,
				       enum rtw89_lv1_rcvy_step step)
{
	return -EOPNOTSUPP;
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
	.mac_post_init	= rtw89_sdio_ops_mac_post_init,
	.deinit		= rtw89_sdio_ops_deinit,

	.start		= rtw89_sdio_ops_start,
	.stop		= rtw89_sdio_ops_stop,
	.reset		= rtw89_sdio_ops_nothing,
	.pause		= rtw89_sdio_ops_pause,
	.switch_mode	= rtw89_sdio_ops_switch_mode,
	.recalc_int_mit	= rtw89_sdio_ops_nothing,
	.mac_lv1_rcvy	= rtw89_sdio_ops_mac_lv1_rcvy,
	.dump_err_status = rtw89_sdio_ops_nothing,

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

	rtwsdio->rx_buf = kmalloc(RTW89_SDIO_RX_BUF_SIZE, GFP_KERNEL);
	if (!rtwsdio->rx_buf) {
		ret = -ENOMEM;
		goto err_free_hw;
	}

	sdio_set_drvdata(func, rtwdev);
	SET_IEEE80211_DEV(rtwdev->hw, &func->dev);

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
		goto err_free_buf;
	}

	ret = rtw89_core_init(rtwdev);
	if (ret) {
		rtw89_err(rtwdev, "failed to initialise core: %d\n", ret);
		goto err_disable_func;
	}

	ret = rtw89_chip_info_setup(rtwdev);
	if (ret) {
		rtw89_err(rtwdev, "failed to setup chip information: %d\n",
			  ret);
		goto err_core_deinit;
	}

	sdio_claim_host(func);
	ret = sdio_claim_irq(func, rtw89_sdio_interrupt);
	sdio_release_host(func);
	if (ret) {
		rtw89_err(rtwdev, "failed to claim interrupt: %d\n", ret);
		goto err_core_deinit;
	}

	ret = rtw89_core_register(rtwdev);
	if (ret) {
		rtw89_err(rtwdev, "failed to register core: %d\n", ret);
		goto err_release_irq;
	}

	set_bit(RTW89_FLAG_PROBE_DONE, rtwdev->flags);

	return 0;

err_release_irq:
	sdio_claim_host(func);
	sdio_release_irq(func);
	sdio_release_host(func);
err_core_deinit:
	rtw89_core_deinit(rtwdev);
err_disable_func:
	sdio_claim_host(func);
	sdio_disable_func(func);
	sdio_release_host(func);
err_free_buf:
	kfree(rtwsdio->rx_buf);
err_free_hw:
	rtw89_free_ieee80211_hw(rtwdev);

	return ret;
}
EXPORT_SYMBOL(rtw89_sdio_probe);

void rtw89_sdio_remove(struct sdio_func *func)
{
	struct rtw89_dev *rtwdev = sdio_get_drvdata(func);
	struct rtw89_sdio *rtwsdio = (struct rtw89_sdio *)rtwdev->priv;

	rtw89_core_unregister(rtwdev);
	sdio_claim_host(func);
	sdio_release_irq(func);
	sdio_release_host(func);
	rtw89_core_deinit(rtwdev);
	sdio_claim_host(func);
	sdio_disable_func(func);
	sdio_release_host(func);
	kfree(rtwsdio->rx_buf);
	rtw89_free_ieee80211_hw(rtwdev);
}
EXPORT_SYMBOL(rtw89_sdio_remove);

MODULE_DESCRIPTION("Realtek 802.11ax SDIO driver");
MODULE_LICENSE("Dual BSD/GPL");
