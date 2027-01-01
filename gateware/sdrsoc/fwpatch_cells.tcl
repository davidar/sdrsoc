# SPDX-License-Identifier: MIT
# The SoC RAM's block RAMs in an open (placed or routed) design -> a text file fwpatch.py turns into an .mmi
# (updatemem's memory map). One line per RAMB cell of the soft core's RAM:
#   CELL <path> LOC <site> PRIMITIVE_TYPE <t> bram_addr_begin <n> bram_addr_end <n> bram_slice_begin <n> ...
# The bram_* / ram_* properties are the ones Vivado synthesis puts on every block RAM it infers from an HDL memory
# (which address range and which data bits of the HDL array the primitive holds); LOC is the placement.
#   source fwpatch_cells.tcl; socram_cells <out.txt> [cell pattern]         in a build script, after route_design
#   vivado -mode batch -source fwpatch_cells.tcl -tclargs <routed.dcp> <out.txt> [cell pattern]
proc socram_cells {out {pat */soc/ram*}} {
  set props {LOC PRIMITIVE_TYPE RTL_RAM_NAME ram_addr_begin ram_addr_end ram_slice_begin ram_slice_end
             bram_addr_begin bram_addr_end bram_slice_begin bram_slice_end ram_offset
             READ_WIDTH_A READ_WIDTH_B WRITE_WIDTH_A WRITE_WIDTH_B RAM_EXTENSION_A RAM_EXTENSION_B RAM_MODE}
  set cells [get_cells -quiet -hierarchical -filter "REF_NAME =~ RAMB* && NAME =~ $pat"]
  set fo [open $out w]
  puts $fo "# fwpatch_cells.tcl [version -short] part [get_property PART [current_design]] cells [llength $cells]"
  foreach c [lsort $cells] {
    set l [list CELL $c]
    foreach p $props { lappend l $p [get_property -quiet $p $c] }
    puts $fo $l
  }
  close $fo
  return [llength $cells]
}
if {[info exists argv] && [llength $argv] >= 2 && [lindex $argv 0] ne "" && [string match *.dcp [lindex $argv 0]]} {
  open_checkpoint [lindex $argv 0]
  set n [socram_cells [lindex $argv 1] {*}[lrange $argv 2 end]]
  puts "fwpatch_cells: $n cells -> [lindex $argv 1]"
}
