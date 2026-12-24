"""只读识别工程元数据及编译产物，扫描过程不执行工程脚本。"""

from dataclasses import dataclass, field
import json
import os
import platform
from pathlib import Path
import re
import xml.etree.ElementTree as ET


SKIP_DIRS = {'.git', '.svn', '.venv', 'venv', 'node_modules', '__pycache__',
             'drivers', 'middlewares', 'packs', 'chipview', 'host_app', 'tmp',
             'documents', 'examples', 'documentation'}


@dataclass
class ProjectTarget:
    name: str
    device: str = ''
    target: str = ''
    source: Path | None = None
    symbols: list = field(default_factory=list)
    firmware: list = field(default_factory=list)
    build_target: str = ''
    build_system: str = 'keil'
    build_preset: str = ''
    build_directory: Path | None = None
    configure_preset: str = ''


def target_name(device):
    name = device.lower().replace(' ', '')
    for family in ('h723', 'h743', 'h750', 'h7b0'):
        if name.startswith('stm32' + family):
            return 'stm32' + family + 'xx'
    match = re.match(r'(stm32f103[a-z][468bcdefg]|stm32f407[a-z][eg])', name)
    if match:
        return match[1]
    if name.startswith('stm32g4'):
        match = re.match(r'(stm32g4\d\d[a-z][a-z0-9])', name)
        if match:
            return match[1] + 'tx'
    return ''


def _files(root, depth=6):
    root = Path(root)
    for current, dirs, files in os.walk(root, followlinks=False):
        folder = Path(current)
        dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS and not d.startswith('.')
                   and not (folder / d).is_symlink()
                   and not (hasattr(os.path, 'isjunction') and os.path.isjunction(folder / d))]
        if len(folder.relative_to(root).parts) >= depth:
            dirs[:] = []
        for name in files:
            yield folder / name


def _mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return 0


def _artifacts(files, stem='', output=None):
    eligible = [p for p in files if p.suffix.lower() in ('.axf', '.elf', '.hex', '.bin')]
    if output is not None:
        local = [p for p in eligible if p.is_relative_to(output)]
        if local:
            eligible = local
    if stem:
        matching = [p for p in eligible if p.stem.lower() == stem.lower()]
        if matching:
            eligible = matching
    symbols = sorted((p for p in eligible if p.suffix.lower() in ('.axf', '.elf')), key=_mtime, reverse=True)
    # 先取匹配符号文件的HEX/BIN，再按时间选同类产物。
    selected_stem = symbols[0].stem.lower() if symbols else stem.lower()
    firmware = sorted((p for p in eligible if p.suffix.lower() in ('.hex', '.bin')),
                      key=lambda p: (p.stem.lower() != selected_stem, p.suffix.lower() != '.hex', -_mtime(p)))
    if not firmware:
        firmware = symbols.copy()
    return symbols, firmware


def _cmake_preset_path(value, root, preset_name):
    """Resolve the path variables used by configure presets without invoking CMake."""
    if not isinstance(value, str) or not value:
        return None
    replacements = {
        '${sourceDir}': str(root),
        '${sourceDirName}': root.name,
        '${presetName}': preset_name,
        '${hostSystemName}': platform.system(),
    }
    for token, replacement in replacements.items():
        value = value.replace(token, replacement)
    value = re.sub(r'\$env\{([^}]+)\}', lambda match: os.environ.get(match.group(1), ''), value)
    if not value or '${' in value or '$env{' in value or '$penv{' in value:
        return None
    try:
        return (root / value).resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def _cmake_targets(root, files, keil_targets):
    preset_file = root / 'CMakePresets.json'
    cmake_file = root / 'CMakeLists.txt'
    if not preset_file.is_file() or not cmake_file.is_file():
        return []
    try:
        presets = json.loads(preset_file.read_text(encoding='utf-8-sig'))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return []
    if not isinstance(presets, dict):
        return []

    def named_presets(key):
        entries = presets.get(key)
        return [item for item in entries if isinstance(item, dict) and isinstance(item.get('name'), str)
                and item['name'] and not item.get('hidden')] if isinstance(entries, list) else []

    configure_presets = {item['name']: item for item in named_presets('configurePresets')}
    build_presets = named_presets('buildPresets')
    if not build_presets:
        return []

    try:
        cmake_text = cmake_file.read_text(encoding='utf-8', errors='replace')
    except OSError:
        cmake_text = ''
    project_match = re.search(r'(?im)^\s*project\s*\(\s*["\']?([^\s"\')]+)', cmake_text)
    project_name = project_match.group(1) if project_match else root.name
    ioc_device = ''
    for config_file in files:
        if config_file.suffix.lower() != '.ioc':
            continue
        try:
            config_text = config_file.read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        match = re.search(r'(?im)^Mcu\.(?:Name|CPN)=(STM32\w+)', config_text)
        if match:
            ioc_device = match.group(1)
            break

    results = []
    for build in build_presets:
        configure_name = build.get('configurePreset') or build['name']
        if not isinstance(configure_name, str):
            continue
        configure = configure_presets.get(configure_name)
        if configure is None:
            continue
        output = _cmake_preset_path(configure.get('binaryDir'), root, configure_name)
        stem = project_name
        matching_keil = next((item for item in keil_targets
                              if item.build_target.lower() == stem.lower()
                              or item.source.stem.lower() == stem.lower()), None)
        if matching_keil is None and len(keil_targets) == 1:
            matching_keil = keil_targets[0]
        # 工程根目录可能同时包含 Keil 产物，无法按目录区分。
        if output == root:
            output = None
        symbols, firmware = cmake_artifacts(output, stem)
        results.append(ProjectTarget(
            name=f'{project_name} / CMake {build["name"]}',
            device=matching_keil.device if matching_keil else ioc_device,
            target=matching_keil.target if matching_keil else target_name(ioc_device),
            source=cmake_file,
            symbols=symbols,
            firmware=firmware,
            build_target=stem,
            build_system='cmake',
            build_preset=build['name'],
            build_directory=output,
            configure_preset=configure_name,
        ))
    return results


def cmake_artifacts(directory, stem):
    """在该预设的输出目录内查找固件，避免选中其他目标的同类产物。"""
    if directory is None or not directory.is_dir():
        return [], []
    candidates = [path for path in _files(directory, 5)
                  if path.suffix.lower() in ('.elf', '.hex', '.bin')]
    matching = [path for path in candidates if path.stem.casefold() == stem.casefold()]
    if matching:
        return _artifacts(matching, stem)
    elf_stems = {path.stem.casefold() for path in candidates if path.suffix.lower() == '.elf'}
    if len(elf_stems) == 1:
        return _artifacts([path for path in candidates if path.stem.casefold() in elf_stems])
    return [], []


def scan_project(root):
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError('请选择有效工程目录')
    files = list(_files(root))
    projects = sorted((p for p in files if p.suffix.lower() in ('.uvprojx', '.uvproj')),
                      key=lambda p: (len(p.relative_to(root).parts), p.name.lower()))
    results = []
    keil_outputs = []
    for project in projects:
        try:
            tree = ET.parse(project)
        except (OSError, ET.ParseError):
            continue
        for node in tree.findall('.//Targets/Target'):
            common = node.find('./TargetOption/TargetCommonOption')
            if common is None:
                continue
            device = common.findtext('Device', '')
            name = node.findtext('TargetName', project.stem)
            stem = Path(common.findtext('OutputName', name).replace('\\', '/')).stem
            output = (project.parent / common.findtext('OutputDirectory', '.').replace('\\', '/')).resolve()
            results.append(ProjectTarget(f'{project.stem} / {name}', device, target_name(device),
                                         project, build_target=name))
            keil_outputs.append((stem, output))
    cmake_targets = _cmake_targets(root, files, results)
    cmake_directories = {target.build_directory for target in cmake_targets if target.build_directory}

    def outside_cmake(path):
        return not any(path.is_relative_to(folder) for folder in cmake_directories)

    keil_files = [path for path in files if outside_cmake(path)] if results else []
    for keil, (stem, output) in zip(results, keil_outputs):
        candidates = keil_files
        if output.is_dir() and not output.is_relative_to(root):
            candidates = keil_files + [path for path in _files(output, 3) if outside_cmake(path)]
        symbols, firmware = _artifacts(candidates, stem, output)
        # 编译产物只从该目标输出目录或同名文件中挑选。
        keil.symbols = [p for p in symbols if p.is_relative_to(output) or p.stem.lower() == stem.lower()]
        keil.firmware = [p for p in firmware if p.is_relative_to(output) or p.stem.lower() == stem.lower()]
    # Prefer the GCC/CMake preset when both build definitions are available.
    # Keil-only projects keep their original MDK target as the default.
    results = cmake_targets + results
    if results:
        return results
    # CubeMX元数据优先读取根目录附近的IOC，忽略库源码中的芯片宏。
    configs = sorted((p for p in files if p.suffix.lower() in ('.ioc', '.cproject') or p.name in ('platformio.ini', 'CMakeLists.txt', 'CMakePresets.json')),
                     key=lambda p: (p.suffix.lower() != '.ioc', len(p.relative_to(root).parts), p.name))
    for config in configs:
        try:
            text = config.read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        devices = re.findall(r'(?im)^(?:Mcu\.Name|Mcu\.CPN)=(STM32\w+)', text) if config.suffix.lower() == '.ioc' else []
        if not devices:
            devices = re.findall(r'\bSTM32(?:F103|F407|G4\d\d|H723|H743|H750|H7B0)[A-Za-z0-9]+', text, re.I)
        for device in devices:
            target = target_name(device)
            if target:
                symbols, firmware = _artifacts(files)
                return [ProjectTarget(root.name, device, target, config, symbols, firmware)]
    symbols, firmware = _artifacts(files)
    return [ProjectTarget(root.name, symbols=symbols, firmware=firmware)]
