"""Fingerprint the packaged ML input sources with its training lineage definition."""

import ast
from functools import lru_cache
from hashlib import sha256
from importlib.util import find_spec
import json
from pathlib import Path
import sys


@lru_cache(maxsize=1)
def runtime_input_code_version():
    """Read source only: offline adapters must not import training dependencies."""
    spec = find_spec('ml.rec_model.inference')
    if spec is None or spec.origin is None:
        raise ValueError('Packaged recommendation input code is unavailable')
    root = Path(spec.origin).resolve().parents[2]
    lineage = ast.parse((root / 'ml/rec_model/lineage.py').read_text(encoding='utf-8-sig'))
    assignment = next((node for node in lineage.body if isinstance(node, ast.Assign)
                       and any(isinstance(target, ast.Name) and target.id == 'INPUT_MODULES'
                               for target in node.targets)), None)
    if assignment is None:
        raise ValueError('Packaged ML lineage lacks its input source definition')
    modules = ast.literal_eval(assignment.value)
    if not isinstance(modules, dict) or not modules:
        raise ValueError('Invalid packaged ML input source definition')
    sources = {}
    dump_options = {'include_attributes': False}
    if sys.version_info >= (3, 13):
        # Preserve Python3.12's explicit empty-list representation.
        dump_options['show_empty'] = True
    for name, definitions in modules.items():
        base = root / 'data-pipeline' if name.startswith('reco.') else root
        path = base.joinpath(*name.split('.')).with_suffix('.py')
        tree = ast.parse(path.read_text(encoding='utf-8-sig'))
        if definitions:
            selected = [node for node in tree.body
                        if isinstance(node, (ast.Import, ast.ImportFrom, ast.Assign, ast.AnnAssign))
                        or isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in definitions]
            found = {node.name for node in selected if isinstance(node, (ast.FunctionDef, ast.ClassDef))}
            if found != set(definitions):
                raise ValueError(f'Missing packaged input definition in {name}')
            tree = ast.Module(body=selected, type_ignores=[])
        sources[name] = sha256(ast.dump(tree, **dump_options).encode()).hexdigest()
    return sha256(json.dumps(sources, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
