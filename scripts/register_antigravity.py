#!/usr/bin/env python3
"""Register real skill directories in Antigravity's global discovery manifest."""

import argparse
import json
import os
from pathlib import Path
import tempfile


def normalized_path(value):
    return os.path.normcase(str(Path(value).expanduser().resolve()))


def register(config_root, project_root, skill_name=None):
    config_root = Path(config_root).resolve()
    project_root = Path(project_root).resolve()
    if not config_root.is_dir():
        print(f'Skipping Antigravity: {config_root} not found')
        return

    skills = sorted(path for path in project_root.iterdir()
                    if path.is_dir() and (path / 'SKILL.md').is_file())
    if skill_name:
        skills = [path for path in skills if path.name == skill_name]
    if not skills:
        raise ValueError('No matching project skills found')

    manifest = config_root / 'skills.json'
    payload = json.loads(manifest.read_text(encoding='utf-8-sig')) if manifest.exists() else {}
    if not isinstance(payload, dict):
        raise ValueError('skills.json must contain a JSON object')
    entries = payload.get('entries', [])
    if not isinstance(entries, list) or not all(
        isinstance(entry, dict) and isinstance(entry.get('path'), str)
        for entry in entries
    ):
        raise ValueError('skills.json entries must be objects containing a path string')

    # Only compare absolute or home-relative paths. Relative paths use the
    # declaring application's workspace rules and must be preserved verbatim.
    matching = [entry for entry in entries
                if (Path(entry['path']).is_absolute() or entry['path'].startswith('~/'))
                and normalized_path(entry['path']) == normalized_path(project_root)]
    covered = any(not entry.get('include_only') and not entry.get('exclude')
                  and 'include_only' not in entry for entry in matching)
    if skill_name:
        covered = covered or any(
            skill_name in entry.get('include_only', []) and not entry.get('exclude')
            for entry in matching
        )

    if not covered:
        entry = {'path': project_root.as_posix()}
        if skill_name:
            entry['include_only'] = [skill_name]
        payload['entries'] = [*entries, entry]
        # Validate before writing and replace atomically in the same directory.
        content = json.dumps(payload, ensure_ascii=False, indent=2) + '\n'
        descriptor, temporary = tempfile.mkstemp(prefix='.skills-', suffix='.json', dir=config_root)
        try:
            with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as stream:
                stream.write(content)
            os.replace(temporary, manifest)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    # Remove only old installer links with the exact expected source. Never
    # recurse through junctions or remove independently maintained skill copies.
    legacy_root = config_root / 'skills'
    if legacy_root.is_symlink() or getattr(legacy_root, 'is_junction', lambda: False)():
        raise ValueError(f'Refusing link cleanup under redirected skills root: {legacy_root}')
    for source in skills:
        target = legacy_root / source.name
        junction = getattr(target, 'is_junction', lambda: False)()
        if not (target.is_symlink() or junction):
            continue
        if target.resolve() != source.resolve():
            print(f'Preserved unrelated link: {target}')
            continue
        if junction:
            os.rmdir(target)
        else:
            target.unlink()
        print(f'Removed legacy link: {target}')

    print(f'Antigravity manifest: {manifest}')
    print(f'Registered real project directory: {project_root}')
    print(f'Selected skills: {", ".join(path.name for path in skills)}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config-root', type=Path, required=True)
    parser.add_argument('--project-root', type=Path, required=True)
    parser.add_argument('--skill')
    args = parser.parse_args()
    try:
        register(args.config_root, args.project_root, args.skill)
    except (OSError, ValueError) as exc:
        parser.exit(1, f'Antigravity registration failed: {exc}\n')


if __name__ == '__main__':
    main()
