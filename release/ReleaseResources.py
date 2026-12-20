"""The sole 50-level formal-server resource set used by both build entries."""

from pathlib import Path, PureWindowsPath


# openpyxl accepts ordinary Python numbers without its optional NumPy adapter.
# The client uses PNG/ICO icons; the automatic AVIF plugin adds an unused codec.
EXCLUDED_MODULES = ("numpy", "PIL.AvifImagePlugin", "PIL._avif")
OBSOLETE_MODULES = ("replayer.NameCangsheng", "replayer.NameCangshengTest", "equip.AttributeData")

CANGSHENG_FILES = tuple(
    "equip/resources/cangshengtf/" + filename
    for filename in (
        "Custom_Trinket.tab", "Custom_Armor.tab", "Custom_Weapon.tab",
        "attrib.tab", "enchant.tab", "item.txt", "other.tab", "Set.tab",
        "StrengthableAttrib.tab", "xinfa50.json", "global_parameters.json",
        "luoyang_npc_defense.json", "luoyang_heroic_npc_defense.json", "luoyang_ten_npc_defense.json",
        "futu_npc_defense.json", "luoyang_10121_delta.json", "average_equipment.json", "equipment_effects.json", "luoyang_loot.json",
    )
)


def desktop_binaries(binaries):
    """Omit Qt's optional OpenGL rasterizer only for the tested Widgets build."""
    # The current desktop uses raster QWidget/QPainter surfaces. PyInstaller
    # collects opengl32sw.dll even when no OpenGL context is ever created.
    # Keep the renderer if a future build adds Qt Quick, OpenGL or other Qt DLLs.
    names = [PureWindowsPath(entry[0]) for entry in binaries]
    qt = {name.name.lower() for name in names if name.match("Qt6*.dll")}
    if "qt6widgets.dll" not in qt or qt - {
        "qt6core.dll", "qt6gui.dll", "qt6widgets.dll", "qt6network.dll", "qt6svg.dll", "qt6test.dll"
    }:
        return binaries
    renderer = PureWindowsPath("PySide6/opengl32sw.dll")
    return [entry for entry, name in zip(binaries, names) if name != renderer]


def bundle_datas(root):
    """Bundle the current tables and GUI images without mutable icon caches."""
    root = Path(root)
    assets = [(str(root / name), str(Path(name).parent)) for name in (*CANGSHENG_FILES, "jx3bla.ico")]
    assets.extend((str(path), "icons") for path in sorted((root / "icons").iterdir())
                  if path.is_file() and path.suffix.lower() in (".png", ".ico"))
    return assets
