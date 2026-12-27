/* SPDX-License-Identifier: MIT */
#ifndef SOC_AES_MODEL_H
#define SOC_AES_MODEL_H
#include <stdint.h>
int soc_aes_owns(uint32_t off);
uint32_t soc_aes_rd(uint32_t off);
void soc_aes_wr(uint32_t off, uint32_t v);
/* 1: the page is AesCcm (CAPS "CCM1", the SOC_CCM_* engine modelled); 0: Aes128 only (CAPS and the rest read 0).
 * Default: the environment variable SOC_SIM_AESCCM (set = AesCcm), read on the first access. */
void soc_aes_model_ccm(int on);
/* operations the CCM engine model has run (tests check the path taken) */
extern unsigned soc_aes_model_ccm_runs;
/* the CPU-time cost model (arch/native/sim.c, SOC_SIM_COST): virtual time each operation takes on the core.
 * soc_sim_spend_ns advances the air-mode clock; a build without sim.c (enc_test) links a no-op. */
void soc_sim_spend_ns(uint64_t ns);
extern uint64_t soc_sim_cost_aes_next_ns, soc_sim_cost_ccm_base_ns, soc_sim_cost_ccm_byte_ns;
#endif
