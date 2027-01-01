/* Keep all data and callee symbols. Only the claim decision is executed. */
SECTIONS {
  .claim 0 : { KEEP(*(.text.tx_try_claim)) }
  .owner 0x1000 : { KEEP(*(.sbss.ext_owner)) }
  .text : { *(.text*) }
}
