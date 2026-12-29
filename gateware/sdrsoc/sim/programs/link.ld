/* SPDX-License-Identifier: MIT */
/* One 256 KB RAM at 0 holds code, data, bss, stack. .bss is word aligned: crt0 clears it with sw. */
MEMORY { RAM (rwx) : ORIGIN = 0, LENGTH = 256K }
ENTRY(_start)
SECTIONS {
  .text : { KEEP(*(.text.start)) *(.text .text.*) } > RAM
  .rodata : { *(.rodata .rodata.* .srodata .srodata.*) } > RAM
  .data : { *(.data .data.* .sdata .sdata.*) } > RAM
  .bss (NOLOAD) : { . = ALIGN(4); __bss_start = .; *(.bss .bss.* .sbss .sbss.* COMMON) . = ALIGN(4); __bss_end = .; } > RAM
  __stack_top = ORIGIN(RAM) + LENGTH(RAM);
}
