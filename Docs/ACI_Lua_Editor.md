# ACI Lua Editor

在 ACI File Tools 的 **Scripts → Lua Editor** 中选择解包后的 `.lua` 文件。**Open / Decompile** 会打开 UTF-8 源码，或将 ACI Lua 5.1 字节码还原为可编辑的源码。**Save source as** 保存源码，**Compile ACI Lua** 输出可交给 PAC/TSS 打包器的单个 `.lua` 字节码文件。要替换解包目录中的脚本，可将编译输出指定到原资源路径。

游戏的字节码省略了局部变量名等调试信息。反编译会生成变量名，而且部分脚本会产生不能直接重编译的控制流。对这些脚本，或只需要调整原有常量和指令时，用 **Open as assembly** 打开字节码。汇编文本可以保存成 `.lasm` 再打开，使用 **Assemble ACI Lua** 输出 `.lua`。

反编译和汇编使用 unluac 1.3.0，需要 Java 8 或更新版本。工具会依次查找 `Tools/ACI-File-Tools/config/lua-java/bin/java.exe`、`JAVA_HOME` 和 `PATH`。从 Lua 源码编译只需要随工具附带的 Windows x64 编译器。

## 字节码格式和依赖

- ACI 资源头为 `1B 4C 75 61 51 00 01 04 04 04 08 00`，对应 Lua 5.1、标准格式、小端、四字节整数、字符串长度及指令、八字节浮点数。工具重新读取生成的字节码以检查格式和指令结构。
- [unluac 1.3.0](https://github.com/Jeong-Min-Cho/unluac/releases/tag/v1.3.0) 的 JAR 和许可证位于 `app/thirdparty/aci-lua`。
- `luac-aci.exe` 基于 [Lua 5.1.5](https://www.lua.org/ftp/lua-5.1.5.tar.gz)。同目录的 `luac-aci.patch` 固定字节码字符串长度字段为四字节，并为反编译源码提供 `goto` 和 `::label::` 支持。跳转使用 Lua 5.1 已有的 `JMP` 和 `CLOSE` 指令。

在解压后的 Lua 5.1.5 目录内应用补丁，用 Windows x64 MinGW GCC 构建编译器。

```powershell
git apply <path-to-luac-aci.patch>
Set-Location src
$luaCompilerSources = Get-ChildItem -Filter '*.c' |
    Where-Object Name -ne 'lua.c' |
    Select-Object -ExpandProperty Name
gcc -O2 -s -static -o luac-aci.exe @luaCompilerSources
```
