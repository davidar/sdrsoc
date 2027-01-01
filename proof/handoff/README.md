# Can Thread claim after RfCat finishes?

Run `sh proof/handoff/run.sh [radio-fixture-directory]` from the repository root.
Use the tool environment from ../progress, plus native GCC and Yosys. This local
integration check needs the private radio fixtures. The default is the existing
ignored directory proof/build/residue (old.il, current.il and cut.ys). To refresh
the two snapshots there, run its run.sh without --cached in the private workspace.
The runner does not regenerate them automatically. Logs, linked code, native
write traces and the failing hardware waveform go under proof/build/handoff.

The same observation ends each scenario. Does tx_try_claim reach offset 0x60
(success) or 0x14 (retry)?

1. trace.c executes the native endpoint and radio.c hooks for one queued frame.
   The first RfCat claim is granted. Command space and timer callbacks are supplied.
   The before case uses rfcat_ep.c from 5375392. The after case uses the working
   tree. With LO away the old endpoint keeps ext_owner set. With LO home a one-byte
   frame is pushed. The timeout and done paths must have identical write traces
   for this check to group them. A future change to recovery must revisit that.
2. Decision.antt checks the compiled RV32IMC decision in the ISA model with the
   proved kernel. The input to the byte load at 0x1000 is 0 or 1. The status load
   gets an arbitrary word. With ext_owner set, even a positive status leads to
   retry without a claim write. Otherwise the code writes one to 0x800090c0 and
   tests status bit zero. The linker places the function at zero and ext_owner
   at 0x1000. Unrelated external calls are left unresolved. No such call is in
   the checked prefix. The ELF is only a proof fixture, never a board image.
3. handoff.py replays the writes in order in the small SoC/MegaPhy circuit.
   It compares today's radio fixture with the pre-fix MegaPhy file from 842d35ae7.
   After eight quiet clocks with no host traffic, the probe requires no active
   transmission or pending MAC work. It does not assume an empty buffer.
   Yosys checks feasibility, ownership clear before Thread's write and then
   ownership set on the next clock. A refusal on the old radio is expected.

This is a mixed regression check. The native trace, ISA proof and SAT checks
are joined by the harness. It assumes the status read reflects the owner bit,
no intervening owner change, and ordered command delivery. CPU time, FIFO delays
and the firmware timer are compressed into a fixed schedule. RF blocks are cut,
so a failing trace need not describe physically possible traffic. A retry is
evidence about one handoff, not proof the board will stay stuck forever.
