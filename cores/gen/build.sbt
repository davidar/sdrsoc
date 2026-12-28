// SPDX-License-Identifier: MIT
// VexRiscv is a source dependency: the checkout beside this file, which ../cores.py puts there at the commit that manifest.json names.
val spinalVersion = "1.9.4"

lazy val root = (project in file(".")).
  settings(
    name := "cores",
    scalaVersion := "2.11.12",
    libraryDependencies += compilerPlugin("com.github.spinalhdl" % "spinalhdl-idsl-plugin_2.11" % spinalVersion),
    fork := true,
    run / javaOptions += s"-Dsbt.used=${sbtVersion.value}"        // for GenCores to report
  ).dependsOn(vexRiscv)

lazy val vexRiscv = RootProject(file("VexRiscv"))
