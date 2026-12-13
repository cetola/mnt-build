// SPDX-License-Identifier: GPL-2.0 OR BSD-3-Clause

#include <linux/mmc/sdio_ids.h>
#include <linux/module.h>
#include "mac.h"
#include "rtw8852b.h"
#include "sdio.h"

static const struct rtw89_hfc_ch_cfg rtw8852bs_hfc_chcfg[] = {
	{2, 102, grp_0}, /* ACH 0 */
	{2, 102, grp_0}, /* ACH 1 */
	{2, 102, grp_0}, /* ACH 2 */
	{2, 102, grp_0}, /* ACH 3 */
	{0, 0, grp_1}, /* ACH 4 */
	{0, 0, grp_1}, /* ACH 5 */
	{0, 0, grp_1}, /* ACH 6 */
	{0, 0, grp_1}, /* ACH 7 */
	{2, 102, grp_0}, /* B0MGQ */
	{2, 102, grp_0}, /* B0HIQ */
	{0, 0, grp_1}, /* B1MGQ */
	{0, 0, grp_1}, /* B1HIQ */
	{40, 0, 0} /* FWCMDQ */
};

static const struct rtw89_hfc_pub_cfg rtw8852bs_hfc_pubcfg = {
	.grp0 = 112,
	.pub_max = 112,
};

static const struct rtw89_hfc_prec_cfg rtw8852bs_hfc_preccfg = {
	.ch011_prec = 1,
	.h2c_prec = 40,
};

static const struct rtw89_hfc_param_ini rtw8852bs_hfc_param_ini[] = {
	[RTW89_QTA_SCC] = {rtw8852bs_hfc_chcfg, &rtw8852bs_hfc_pubcfg,
			   &rtw8852bs_hfc_preccfg, RTW89_HCIFC_SDIO},
	[RTW89_QTA_DLFW] = {NULL, NULL, &rtw8852bs_hfc_preccfg,
			    RTW89_HCIFC_SDIO},
	[RTW89_QTA_INVALID] = {NULL},
};

static const struct rtw89_dle_size rtw8852bs_wde_size_scc = {
	.pge_size = RTW89_WDE_PG_64,
	.lnk_pge_num = 126,
	.unlnk_pge_num = 2,
};

static const struct rtw89_dle_size rtw8852bs_ple_size_scc = {
	.pge_size = RTW89_PLE_PG_128,
	.lnk_pge_num = 688,
	.unlnk_pge_num = 16,
};

static const struct rtw89_wde_quota rtw8852bs_wde_qt_scc = {
	.hif = 112,
	.wcpu = 8,
	.cpu_io = 6,
};

static const struct rtw89_ple_quota rtw8852bs_ple_min_qt_scc = {
	.cma0_tx = 320,
	.c2h = 16,
	.h2c = 16,
	.wcpu = 26,
	.cma0_dma = 178,
	.bb_rpt = 16,
	.wd_rel = 1,
	.cpu_io = 8,
};

static const struct rtw89_ple_quota rtw8852bs_ple_max_qt_scc = {
	.cma0_tx = 320,
	.c2h = 123,
	.h2c = 16,
	.wcpu = 133,
	.cma0_dma = 285,
	.bb_rpt = 123,
	.wd_rel = 1,
	.cpu_io = 24,
};

static const struct rtw89_dle_mem rtw8852bs_dle_mem[] = {
	[RTW89_QTA_SCC] = {
		.mode = RTW89_QTA_SCC,
		.wde_size = &rtw8852bs_wde_size_scc,
		.ple_size = &rtw8852bs_ple_size_scc,
		.wde_min_qt = &rtw8852bs_wde_qt_scc,
		.wde_max_qt = &rtw8852bs_wde_qt_scc,
		.ple_min_qt = &rtw8852bs_ple_min_qt_scc,
		.ple_max_qt = &rtw8852bs_ple_max_qt_scc,
	},
	[RTW89_QTA_DLFW] = {
		.mode = RTW89_QTA_DLFW,
		.wde_size = &rtw89_mac_size.wde_size9,
		.ple_size = &rtw89_mac_size.ple_size8,
		.wde_min_qt = &rtw89_mac_size.wde_qt4,
		.wde_max_qt = &rtw89_mac_size.wde_qt4,
		.ple_min_qt = &rtw89_mac_size.ple_qt13,
		.ple_max_qt = &rtw89_mac_size.ple_qt13,
	},
	[RTW89_QTA_INVALID] = {.mode = RTW89_QTA_INVALID},
};

/* rtw8852b.c has no SDIO tables, so add them to a copy of its chip info. */
static struct rtw89_chip_info rtw8852bs_chip_info;

static const struct rtw89_driver_info rtw89_8852bs_info = {
	.chip = &rtw8852bs_chip_info,
};

static const struct sdio_device_id rtw89_8852bs_id_table[] = {
	{ SDIO_DEVICE(SDIO_VENDOR_ID_REALTEK, 0xb852),
	  .driver_data = (kernel_ulong_t)&rtw89_8852bs_info },
	{}
};
MODULE_DEVICE_TABLE(sdio, rtw89_8852bs_id_table);

static int rtw8852bs_probe(struct sdio_func *func,
			   const struct sdio_device_id *id)
{
	return rtw89_sdio_probe(func,
				(const struct rtw89_driver_info *)id->driver_data);
}

static struct sdio_driver rtw89_8852bs_driver = {
	.name = KBUILD_MODNAME,
	.id_table = rtw89_8852bs_id_table,
	.probe = rtw8852bs_probe,
	.remove = rtw89_sdio_remove,
};

static struct rtw89_chip_ops rtw8852bs_chip_ops;

static int __init rtw8852bs_init(void)
{
	struct rtw89_qta_def *qta_def = &rtw8852bs_chip_info.qta_def;

	rtw8852bs_chip_info = rtw8852b_chip_info;
	rtw8852bs_chip_ops = *rtw8852b_chip_info.ops;
	rtw8852bs_chip_ops.get_ch_dma[RTW89_HCI_TYPE_SDIO] =
		rtw89_core_get_ch_dma;
	rtw8852bs_chip_info.ops = &rtw8852bs_chip_ops;
	qta_def->hfc_param_ini[RTW89_HCI_DLE_TYPE_SDIO] =
		rtw8852bs_hfc_param_ini;
	qta_def->dle_mem[RTW89_HCI_DLE_TYPE_SDIO] = rtw8852bs_dle_mem;

	return sdio_register_driver(&rtw89_8852bs_driver);
}
module_init(rtw8852bs_init);

static void __exit rtw8852bs_exit(void)
{
	sdio_unregister_driver(&rtw89_8852bs_driver);
}
module_exit(rtw8852bs_exit);

MODULE_DESCRIPTION("Realtek 802.11ax wireless 8852BS driver");
MODULE_LICENSE("Dual BSD/GPL");
