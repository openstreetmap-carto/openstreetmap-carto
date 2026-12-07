#!/usr/bin/env python3
"""Recolor SVG path, rect, circle, ellipse and polygon elements using a YAML configuration.

Run from the openstreetmap_carto directory, where the symbols and style directories are located.

Requires Python 3.9+ (for Path.is_relative_to)
Requires PyYAML: pip install pyyaml
"""

import argparse
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import yaml

configfilename = 'colorize-svgs.yml'

SYMBOLS_DIR = Path('symbols')
SOURCE_DIR = SYMBOLS_DIR / 'uncolored'
STYLE_DIR = Path("style")
SVG_NS = 'http://www.w3.org/2000/svg'
ET.register_namespace('', SVG_NS)  # Note only registering standard namespace (not Inkscape etc.)
HEX_COLOR = re.compile(r'#[0-9a-f]{3}(?:[0-9a-f]{3})?')
COLORIZED_ELEMENTS = ('path', 'rect', 'circle', 'ellipse', 'polygon')
MSS_VARIABLE = re.compile(r'^\s*(@[\w-]+)\s*:\s*([^;]+)\s*;')
WARN_ELEMENTS = {
    'style': 'its rules are ignored by this script',
    'use': 'referenced content is not recolored',
    'g': 'inherited fills are not handled',
}

ELEMENTS_TO_COLORIZE = frozenset(f'{{{SVG_NS}}}{name}' for name in COLORIZED_ELEMENTS)

def normalize_color(color):
    """Leave MSS variables such as @MyColor unchanged, otherwise normalize to lower case"""
    if not isinstance(color, str):
        raise ValueError(f'Color must be a string: {color!r}')
    color = color.strip()
    return color if color.startswith("@") else color.lower()


def validate_relative_path(value, label):
    """Keep YAML paths within their designated source/output directory."""
    path = Path(value)
    if path.is_absolute() or not path.parts or any(p == '..' for p in path.parts):
        raise ValueError(f'{label} must be a relative path without ..: {value!r}')
    return path


def read_mss_colors(file_names):
    """Collect @name: #rgb; or @name: #rrggbb; definitions, last match wins.
    
    Exits with error if a variable with a hex definition is later redefined
    with a non-hex value (e.g. lighten(@x, 10%) or @other)"""
 
    variables = {}
    for filename in file_names:
        path = STYLE_DIR / validate_relative_path(filename, 'mss_files entry')
        with path.open(encoding='utf-8') as stream:
            for line in stream:
                match = MSS_VARIABLE.match(line)
                if not match:
                    continue
                name, orig_value = match.groups()
                value = normalize_color(orig_value)
                if HEX_COLOR.fullmatch(value):
                    variables[name] = value
                elif name in variables:
                    sys.exit(f'{filename}: {name} is redefined as {orig_value!r}, which is not a hex color')
    return variables


def resolve_color(color, variables):
    """Replace an @variable with its MSS hex value, leaving literals unchanged."""
    color = normalize_color(color)
    if color.startswith('@'):
        try:
            return variables[color]
        except KeyError:
            raise ValueError(f'No hex color definition found for {color} in mss_files') from None
    return color


def get_style_fill(element):
    """Return (declarations, index, property name, value), if fill is specified in style element."""
    style = element.get('style')
    if style is None:
        return None
    declarations = style.split(';')
    match = None
    for index, declaration in enumerate(declarations):
        if ":" not in declaration:
            continue
        name, value = declaration.split(":", 1)
        if name.strip().lower() == "fill":
            if match is not None:
                raise ValueError("Multiple inline fill declarations are unsupported")
            match = (declarations, index, name, normalize_color(value))

    return match

def colorize_svg(input_file, output_file, colors=None, fill=None, variables={}):
    """Replace colors in input_file SVG either using colors mapping
    (SVG uses explicit colors) or a single fill color
    if SVG does not specify fill colors"""
 
    if (colors is None) == (fill is None):
        raise ValueError('Must specify exactly one of colors or fill')
    if colors is not None:
        if not isinstance(colors, dict) or not colors:
            raise ValueError('colors must be a nonempty mapping')
        replacements = {}
        for key, value in colors.items():
            normalized = normalize_color(key)
            if normalized in replacements:
                raise ValueError(f'duplicate color mapping for {key!r} ')
            replacements[normalized] = resolve_color(value, variables)
        used_colors = set()
    else:
        fill = resolve_color(fill, variables)

    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
    try:
        tree = ET.parse(input_file, parser=parser)  # Note ET.parse will skip comments/content above <svg> 
    except FileNotFoundError:
        sys.exit(f"Failed to open {input_file}")

    root = tree.getroot()
    for tag, message in WARN_ELEMENTS.items():
        full_tag = f'{{{SVG_NS}}}{tag}'
        if any(element.tag == full_tag for element in root.iter()):
            print(f'Warning: {input_file}: <{tag}> element(s) found: {message}', file=sys.stderr)

    modified = False

    for element in root.iter():
        if element.tag not in ELEMENTS_TO_COLORIZE:
            continue
        kind = element.tag.rsplit('}', 1)[-1]
        try:
            inline_fill = get_style_fill(element)
            attribute_fill = element.get('fill')
            if attribute_fill is not None:
                attribute_fill = normalize_color(attribute_fill)
            if colors is not None:
                if inline_fill is None and attribute_fill is None:
                    raise ValueError(f'{kind} has no explicit fill')                
                if inline_fill is not None and attribute_fill is not None:
                    raise ValueError("Both inline style and attribute specify a fill")
                source = inline_fill[3] if inline_fill is not None else attribute_fill
                replacement = replacements.get(source)
                if replacement is None:
                    if source != 'none':
                        print(f"Warning: {input_file}: unreplaced fill color {source}", file=sys.stderr)
                    continue
                used_colors.add(source)
                if inline_fill is not None:
                    declarations, index, name, _ = inline_fill
                    declarations[index] = f'{name}:{replacement}'
                    element.set('style', ';'.join(declarations))
                else:
                    element.set('fill', replacement)
                modified = True
            else:
                if inline_fill is not None or attribute_fill is not None:
                    raise ValueError('unexpected explicit fill in fill mode')
                element.set('fill', fill)
                modified = True
        except ValueError as exc:
            path_id = element.get('id')
            identifier = f'{kind} id={path_id!r}' if path_id else f'{kind}'
            raise ValueError(f'{input_file}: {identifier}: {exc}') from exc

    root.insert(0, ET.Comment("Auto-generated by colorize_svgs.py. Do not edit by hand."))
    with output_file.open('wb') as f:
        tree.write(f, encoding='utf-8', xml_declaration=True)
        f.write(b'\n')
    if colors is not None:
        for color in replacements.keys() - used_colors:
            print(f"Warning: {input_file} -> {output_file}: unused color mapping {color}", file=sys.stderr)
    if not modified:
        print(f"Warning: {input_file} -> {output_file}: no elements modified", file=sys.stderr)
    else:
        print(f"{input_file} -> {output_file}")


def get_optional(item, key, label):
    """Return item[key], or None if absent. Exit if present but empty."""
    if key not in item:
        return None
    value = item[key]
    if value is None:
        sys.exit(f"{label}: '{key}' value is empty. Forgotten quotes around a # color?")
    return value


def main():
    parser = argparse.ArgumentParser(description='Colorizes SVGs contained in symbols/uncolored')
    _ = parser.parse_args()

    with open(configfilename, encoding='utf-8') as config_file:
        config = yaml.safe_load(config_file)

    if not isinstance(config, dict) or not isinstance(config.get('svgs'), list):
        parser.error('Configuration must contain an svgs list')

    mss_files = config.get('mss_files')
    if not isinstance(mss_files, list):
        parser.error('Configuration must contain an mss_files list')
    variables = read_mss_colors(mss_files)

    seen_destinations = set()
    for item in config['svgs']:           
        inputname = Path(item['source'])
        if inputname.name != str(inputname) or inputname.name in (".", ".."):    
            sys.exit(f"source must be a simple filename: {inputname!r}")
        source = SOURCE_DIR / inputname
        raw_destination = (SYMBOLS_DIR / validate_relative_path(item['destination'], 'destination'))
        destination = raw_destination.resolve()
        if destination.is_relative_to(SOURCE_DIR.resolve()):
            sys.exit(f'destination must not be inside {SOURCE_DIR}: {raw_destination}')
        if destination in seen_destinations:
            sys.exit(f'Duplicate destination: {raw_destination}')
        seen_destinations.add(destination)

        colors = get_optional(item, 'colors', source)
        fill = get_optional(item, 'fill', source)
        colorize_svg(source, raw_destination, colors=colors, fill=fill, variables=variables)

if __name__ == '__main__':
    main()
