// SPDX-License-Identifier: MIT
package vexriscv

// The VexRiscv configurations of cores/manifest.json, one Verilog file each:
//   sbt "runMain vexriscv.GenCores OUTDIR name:option=value,option=value ..."
// The defaults of `Options` are the reference point, LiteX's "IMACDebug" (its GenCoreDefault with --csrPluginConfig all
// --atomics true --compressedGen true -d --hardwareBreakpointCount 2). cores/cores.py runs this and gives the result its final names.

import spinal.core._
import spinal.core.internals.{Phase, PhaseAllocateNames, PhaseContext}
import spinal.lib._
import vexriscv.ip.{DataCacheConfig, InstructionCacheConfig}
import vexriscv.plugin._
import scala.collection.mutable.ArrayBuffer

case class Options(caches : Boolean = true,            // 4 KiB each for instructions and data; false: plain buses
                   stages : Int = 4,                   // decode, execute[, memory[, writeback]]; fetch comes on top
                   bypass : Boolean = true,
                   barrel : Boolean = true,            // false: a shift moves one place a clock
                   fastMul : Boolean = true,           // false: multiply and divide one place a clock
                   staticPrediction : Boolean = true,
                   full : Boolean = true,              // the debug plugin, LR/SC and AMO, the interrupt array, every CSR; false: mstatus, mie, mip,
                                                       // mtvec, mepc and mcause only
                   strict : Boolean = false)           // with full = false: what the privileged manual asks of a machine mode. mcause can be written, an
                                                       // illegal CSR access traps, ecall and ebreak have their own causes, no interrupt comes after the
                                                       // instruction that turned it off; the identity registers, misa, mscratch, mcycle, minstret, and
                                                       // ZeroCsrs below

object GenCores {
  def parse(text : String) : (String, Options) = {
    val Array(name, rest) = text.split(":", 2)
    val o = rest.split(",").filter(_.nonEmpty).map(_.split("=")).foldLeft(Options())((o, kv) => kv match {
      case Array("caches", v) => o.copy(caches = v.toBoolean)
      case Array("stages", v) => o.copy(stages = v.toInt)
      case Array("bypass", v) => o.copy(bypass = v.toBoolean)
      case Array("barrel", v) => o.copy(barrel = v.toBoolean)
      case Array("fastMul", v) => o.copy(fastMul = v.toBoolean)
      case Array("staticPrediction", v) => o.copy(staticPrediction = v.toBoolean)
      case Array("full", v) => o.copy(full = v.toBoolean)
      case Array("strict", v) => o.copy(strict = v.toBoolean)
      case _ => throw new IllegalArgumentException(kv.mkString("="))
    })
    require(!(o.full && o.strict), "strict is for full = false")
    (name, o)
  }

  // what a small firmware touches: mstatus, mie, mtvec, mepc, mcause, wfi, mret
  def minCsr = CsrPluginConfig.small(mtvecInit = null).copy(
    mtvecAccess = CsrAccess.READ_WRITE, mbadaddrAccess = CsrAccess.NONE, wfiGenAsWait = true)
  def strictCsr = minCsr.copy(
    mcauseAccess = CsrAccess.READ_WRITE, catchIllegalAccess = true, ecallGen = true, ebreakGen = true, pipelinedInterrupt = false,
    mvendorid = 0, marchid = 0, mimpid = 0, mhartid = 0, misaAccess = CsrAccess.READ_ONLY, misaExtensionsInit = 0x1104 /* I, M, C */,
    mscratchGen = true, mcycleAccess = CsrAccess.READ_WRITE, minstretAccess = CsrAccess.READ_WRITE)

  def plugins(o : Options) = {
    val p = ArrayBuffer[Plugin[VexRiscv]]()
    val pred = if (o.staticPrediction) STATIC else NONE
    if (o.caches) {
      p += new IBusCachedPlugin(
        resetVector = null, relaxedPcCalculation = false, prediction = pred, compressedGen = true,
        memoryTranslatorPortConfig = null,
        config = InstructionCacheConfig(cacheSize = 4096, bytePerLine = 32, wayCount = 1, addressWidth = 32,
          cpuDataWidth = 32, memDataWidth = 32, catchIllegalAccess = true, catchAccessFault = true,
          asyncTagMemory = false, twoCycleRam = false, twoCycleCache = false))
      p += new DBusCachedPlugin(
        dBusCmdMasterPipe = true, dBusCmdSlavePipe = true, dBusRspSlavePipe = false,
        relaxedMemoryTranslationRegister = false,
        config = new DataCacheConfig(cacheSize = 4096, bytePerLine = 32, wayCount = 1, addressWidth = 32,
          cpuDataWidth = 32, memDataWidth = 32, catchAccessError = true, catchIllegal = true, catchUnaligned = true,
          withLrSc = true, withAmo = true, earlyWaysHits = true),
        memoryTranslatorPortConfig = null, csrInfo = true)
      p += new StaticMemoryTranslatorPlugin(ioRange = _.msb)
    } else {
      p += new IBusSimplePlugin(resetVector = null, prediction = pred, cmdForkOnSecondStage = false,
        cmdForkPersistence = false, compressedGen = true, memoryTranslatorPortConfig = null)
      p += new DBusSimplePlugin(catchAddressMisaligned = true, catchAccessFault = true, withLrSc = o.full,
        memoryTranslatorPortConfig = null)
    }
    p += new DecoderSimplePlugin(catchIllegalInstruction = true)
    p += new RegFilePlugin(regFileReadyKind = plugin.SYNC, readInExecute = o.stages == 2, zeroBoot = false)
    p += new IntAluPlugin
    p += new SrcPlugin(separatedAddSub = false, executeInsertion = true)
    p += (if (o.barrel) new FullBarrelShifterPlugin(earlyInjection = o.stages == 2) else new LightShifterPlugin)
    p += new HazardSimplePlugin(bypassExecute = o.bypass, bypassMemory = o.bypass, bypassWriteBack = o.bypass,
      bypassWriteBackBuffer = o.bypass, pessimisticUseSrc = false, pessimisticWriteRegFile = false,
      pessimisticAddressMatch = false)
    p += new BranchPlugin(earlyBranch = o.stages == 2, catchAddressMisaligned = true)
    p += new CsrPlugin(if (o.full) CsrPluginConfig.all(mtvecInit = null) else if (o.strict) strictCsr else minCsr)
    if (o.strict) p += new ZeroCsrs
    if (o.fastMul) { p += (if (o.stages == 4) new MulPlugin else new MulSimplePlugin); p += new DivPlugin }
    else p += new MulDivIterativePlugin(genMul = true, genDiv = true, mulUnrollFactor = 1, divUnrollFactor = 1)
    if (o.full) {
      p += new ExternalInterruptArrayPlugin(machineMaskCsrId = 0xBC0, machinePendingsCsrId = 0xFC0,
        supervisorMaskCsrId = 0x9C0, supervisorPendingsCsrId = 0xDC0)
      p += new DebugPlugin(debugClockDomain = ClockDomain.current.clone(reset = Bool().setName("debugReset")),
        hardwareBreakpointCount = 2)
    }
    p
  }

  // synchronous resets, and memories marked as block RAM, as LiteX generates its cores
  def config(dir : String, file : String) = {
    val c = SpinalConfig(targetDirectory = dir, netlistFileName = file, defaultConfigForClockDomains = ClockDomainConfig(resetKind = spinal.core.SYNC))
    c.phasesInserters += (ps => ps.insert(ps.indexWhere(_.isInstanceOf[PhaseAllocateNames]) + 1, new MemoryAttributes))
    c
  }

  def main(args : Array[String]) : Unit = {
    // cores.py shows these when a hash is wrong
    for ((k, v) <- Seq("sbt" -> sys.props("sbt.used"), "scala" -> scala.util.Properties.versionNumberString, "spinalhdl" -> Spinal.version.stripPrefix("v"),
                       "java" -> sys.props("java.version"))) println(s"TOOL $k $v")
    for ((name, o) <- args.drop(1).map(parse)) generate(args(0), name, o)
  }

  def generate(dir : String, name : String, o : Options) : Unit =
    config(dir, s"$name.v").generateVerilog {
      val cfg = VexRiscvConfig(withMemoryStage = o.stages >= 3, withWriteBackStage = o.stages >= 4, plugins = plugins(o))
      val cpu = new VexRiscv(cfg)
      cpu.rework {
        for (p <- cfg.plugins) p match {
          case p : IBusSimplePlugin => p.iBus.setAsDirectionLess(); master(p.iBus.toWishbone()).setName("iBusWishbone")
          case p : IBusCachedPlugin => p.iBus.setAsDirectionLess(); master(p.iBus.toWishbone()).setName("iBusWishbone")
          case p : DBusSimplePlugin => p.dBus.setAsDirectionLess(); master(p.dBus.toWishbone()).setName("dBusWishbone")
          case p : DBusCachedPlugin => p.dBus.setAsDirectionLess(); master(p.dBus.toWishbone()).setName("dBusWishbone")
          case p : DebugPlugin => out(CombInit(cpu.reflectBaseType("DebugPlugin_haltIt"))).setName("halted")
          case _ =>
        }
      }
      cpu
    }
}

// (* no_rw_check, ram_style = "block" *) on every memory that is only read synchronously, the first where no port says what a read of an
// address being written gives
class MemoryAttributes extends Phase {
  override def hasNetlistImpact = false
  override def impl(pc : PhaseContext) : Unit = pc.walkBaseNodes {
    case mem : Mem[_] =>
      val ports = ArrayBuffer[MemPortStatement]()
      mem.dlcForeach[MemPortStatement](ports += _)
      val sync = ports.collect { case p : MemReadSync => p }
      if (sync.nonEmpty && sync.forall(_.readUnderWrite == dontCare)) mem.addAttribute("no_rw_check")
      if (!ports.exists(_.isInstanceOf[MemReadAsync])) mem.addAttribute("ram_style", "block")
    case _ =>
  }
}

// The registers a machine mode must have and may leave at 0: mconfigptr (read-only), mstatush and mtval (writes are accepted and change
// nothing). CsrPlugin has no option for them.
class ZeroCsrs extends Plugin[VexRiscv] {
  override def build(pipeline : VexRiscv) : Unit = {
    val csr = pipeline.service(classOf[CsrInterface])
    for (k <- Seq(0xF15, 0x310, 0x343)) csr.r(k, 0, U(0, 32 bits))
    for (k <- Seq(0x310, 0x343)) csr.onWrite(k){}
  }
}
