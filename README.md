# ACI-FileSystem-Research
File system research of Ace Combat: Infinity

## ACI File Tools

The NiceGUI desktop app includes PAC, TSS and FHM explorers and packers, PAC Diff, and the font and text tools from ACI-Localization-Research. The explorers support nested FHM navigation, resource searches and exports with JSON metadata.

In **PAC/TSS Explorer**, choose a PAC folder, a TSS folder, or both to browse one merged list of FHM roots. The PAC folder contains `DATA*.PAC` archives. The TSS folder contains numbered `NPWR04428_00-<slot>.tss` files. TSS defaults to the full-slot profile and also supports regional load profiles. Browsing, search and export use the newest FHM date for each hash, then source priority and registration order to break ties. A winning deletion marker masks the other versions and remains available as metadata. [FHM override rules](Docs/Game_Event_Configuration.md#同哈希资源的覆盖)

Set up the app on Windows with Python 3.11 and Microsoft Edge WebView2.

```powershell
cd Tools/ACI-File-Tools
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\run_gui.bat
```

Use `run_with_console.bat` to see startup and operation logs. To open the same interface in your browser, run `run_with_console.bat --browser`. The server listens on `127.0.0.1` in either mode and reads and writes local paths.

Run the tests from `Tools/ACI-File-Tools` with `.\.venv\Scripts\python.exe -m unittest discover -s app/tests -t . -v`. See [AGENTS.md](AGENTS.md) for the source layout and development commands.

For PAC and TSS rebuilds, keep the exported `*.metadata.json` files alongside their folders and payloads. FHM Packer takes a regular folder tree and builds files and nested folders into a standalone FHM.

**PAC/TSS Packer** previews one exported archive folder. Enter a file path in **Output path**, then click **Pack PAC** or **Pack TSS** to write one file with the selected extension. For example, `C:\output\custom.pac` produces `custom.tss` in the same location when you click **Pack TSS**. To rebuild a package from a group of exported TSS packages, select that package's source folder.

For output named `NPWR04428_00-15.tss`, **Preload slot 15 before startup resources (RPCS3 patch, NPUB31347 02.11)** also writes `NPWR04428_00-15.rpcs3.patch.yml`. Place the TSS in `portable/tss`, import the YAML in RPCS3's Patch Manager, and enable **ACI File Tools - Preload TSS slot 15 before startup resources**. Disable the previous ACI File Tools slot 15 patches. With the early preload successful, North America mounts `15 → 0 → 5 → 6`. [Slot 15 patch and verification](Docs/Game_Event_Configuration.md#启动阶段追加槽-15)

The optional **PAC reference folder** and **TSS reference folder** both contribute to either output. The packer scans DPL-format `.pac` and `.tss` files in those folders and their subfolders. Each output root uses one calendar day after the newest dated reference with the same `HashID`, or the local build date when no dated match exists. The preview shows the date that will be written.

To build a smaller overlay, enable **Compact TSS diff (use original reference archives)** and point the reference fields at the original archives. The preview lists the changed and new FHM roots. The packer writes those roots in full, preserves explicit deletion markers where they differ from the original, and places compressed data directly after the new DPL directory. [Comparison rules and slot 15 test results](Docs/Game_Event_Configuration.md#紧凑差分-tss)

**Fonts** includes UIFONT View for inspecting glyphs and NUT atlases, and UIFONT Create for standalone atlas generation and template-based UIFONT, UITX and NUT rebuilds. Keep the template's sibling assets in their exported directory tree. The app bundles Microsoft DirectXTex's `texconv.exe` for DXT5 conversion. [DirectXTex license](Tools/ACI-File-Tools/app/thirdparty/DirectXTex-LICENSE.txt)

In **UIFont Create**, load a template, select an unpacked PAC/TSS tree such as `FullGame` in **ACEText reference folder**, and click **Import Codepoint by ACEText**. The importer matches ACT and UIFONT groups using the big-endian value at header offset `0x08` and the extracted paths. Mission dialogue uses `R20_radio` and movie subtitles use `R30_radio`. For menu groups with multiple candidate fonts, each candidate receives the group's text characters because the final font is chosen by the UI layout at runtime.

The importer reads every language in the folder, replaces CJK and Cyrillic codepoints in matching editable blocks, and keeps the other existing glyphs. Newly imported codepoints exclude private-use and control codes. The completion dialog lists fonts that have no editable block and ACT files with no matching group. The reference folder is saved with the preset.

Enable **Set priority above reference UIFonts** to scan either reference folder or both when generating a preview. The **ACEText reference folder** supplies unpacked UIFonts, including those in subfolders. The scan skips an existing UIFont at the output path. In the optional **TSS reference folder**, put the original `NPWR04428_00-0.tss` through `NPWR04428_00-14.tss` files directly in the folder. The scan checks the effective FHM roots across the regional startup and full-slot profiles. The preview shows the highest priority found plus one, written at ACF header offset `0x08`. Both folders and the checkbox are saved with the preset.

**Text** includes ACT viewing, JSON and ParaTranz conversion, batch translation with UTF-16BE charset exports, and ACETable viewing, editing and LVST export. ACT strings that use the game's `E020` XOR protection are decoded for viewing, event text and exports.

**Game Events** reads unpacked TSS folders and resolves effective activity roots using the selected runtime load profile. Switch views to compare schedules, ranking rules, challenges, drop rewards and reward catalogs across packages. Edit schedule windows and export modified LVST files with their relative paths. [Game event configuration](Docs/Game_Event_Configuration.md)

Import an existing `uifont_creation_config.json` from UIFont Create or `ace_text_translation_config.json` from ACEText Translate. The app saves local copies in `Tools/ACI-File-Tools/config`. These configs can contain absolute paths to fonts, templates and translations, so Git ignores them.
